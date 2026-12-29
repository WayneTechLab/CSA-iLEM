"""CSA-iEM drive workflows and MCP stdio adapter. Python 3.9+."""
from __future__ import annotations

import ctypes
import dataclasses
import functools
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import signal
import stat
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass

# Isolated Python (-I -S) omits the script directory. Load only the adjacent
# packaged adapter, never a module found in an operator's working directory.
_spec = importlib.util.spec_from_file_location("csa_live", os.path.join(os.path.dirname(__file__), "csa_live.py"))
live = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(live)
_image_spec = importlib.util.spec_from_file_location("csa_image", os.path.join(os.path.dirname(__file__), "csa_image.py"))
image = importlib.util.module_from_spec(_image_spec)
_image_spec.loader.exec_module(image)

TREE = "files"
APFS = "apfs"
IMAGE = "image"
SCOPES = {
    TREE: "File clone into a new folder on a separate external APFS drive",
    APFS: "External APFS data-volume replication",
}
BOUNDARY = ("No partition map, other volumes, startup disks, volume groups or bootability. "
            "No automatic cleanup, repair, resume or source removal.")
# No runtime opt-in. A tested privileged, exclusive device binding is required
# before destructive ASR can be offered in the distributed app.
HARDWARE_HOLD = ("Physical ASR writes unavailable. Exclusive device binding, privileged "
                 "launch and post-restore volume rediscovery need isolated validation.")
SYSTEM_NAMES = frozenset((".fseventsd", ".Spotlight-V100", ".Trashes",
                          ".TemporaryItems", ".DocumentRevisions-V100"))
MIN_HEADROOM = 1024 ** 3
MAX_LINE = 65536
BINARY = "/usr/sbin/diskutil"


class Blocked(Exception):
    """Only operator-safe messages. Never include file contents or tool stderr."""


class Stopped(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Blocked(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def valid_uuid(value):
    try:
        parsed = uuid.UUID(str(value))
    except ValueError:
        raise Blocked("Missing or ambiguous volume or physical store UUID.") from None
    require(parsed.int, "Invalid volume or physical store UUID.")
    return str(parsed).upper()


def single(records, name):
    require(len(records) == 1, "Expected one " + name + ". Multiple or unknown matches are unsupported.")
    return records[0]


@dataclass(frozen=True)
class Volume:
    volume: str
    store: str
    whole: str
    node: str
    hardware: str
    mount: str
    device: int
    inode: int
    capacity: int
    free: int
    readonly: bool
    dedicated: bool
    transport: str = "Unknown"

    def identity(self):
        return {k: v for k, v in dataclasses.asdict(self).items() if k != "free"}

    def backing(self):
        # ASR can replace the volume UUID and its BSD number. Never rediscover
        # by name, mount path, or a reused disk number alone.
        return self.store, self.hardware, self.capacity


def physical_volume(info, containers, get_info, protected, root_stat):
    require(info.get("FilesystemType", "").lower() == "apfs", "Only local APFS data volumes are supported.")
    vol = valid_uuid(info.get("VolumeUUID"))
    node = info.get("DeviceIdentifier", "")
    require(re.fullmatch(r"disk\d+s\d+", node), "A mounted APFS volume is required.")
    container, member = single([
        (c, v) for c in containers for v in c.get("Volumes", [])
        if v.get("DeviceIdentifier") == node
    ], "APFS volume")
    require(valid_uuid(member.get("APFSVolumeUUID")) == vol and
            member.get("Roles") == [] and not member.get("VolumeGroupUUID") and
            not member.get("APFSVolumeGroupUUID") and not info.get("APFSVolumeGroupUUID") and
            not info.get("APFSSnapshot") and not member.get("Locked"),
            "System, recovery, backup, grouped, locked and snapshot volumes are unsupported.")
    store = single(container.get("PhysicalStores", []), "physical store")
    store_node = store.get("DeviceIdentifier", "")
    require(re.fullmatch(r"disk\d+s\d+", store_node), "Ambiguous physical store.")
    partition = get_info(store_node)
    store_id = valid_uuid(partition.get("DiskUUID"))
    if store.get("DiskUUID"):
        require(valid_uuid(store["DiskUUID"]) == store_id, "Physical store identity changed.")
    whole = partition.get("ParentWholeDisk", "")
    require(re.fullmatch(r"disk\d+", whole) and whole not in protected,
            "System storage or unknown physical disk.")
    drive = get_info(whole)
    hardware = drive.get("DeviceTreePath")
    require(drive.get("DeviceIdentifier") == whole and drive.get("WholeDisk") is True and
            drive.get("Internal") is False and drive.get("VirtualOrPhysical") == "Physical" and
            isinstance(hardware, str) and hardware and not drive.get("OSInternalMedia"),
            "Both drives must be positively identified external physical media.")
    mount = info.get("MountPoint", "")
    require(re.fullmatch(r"/Volumes/[^/\x00-\x1f]+", mount) and mount not in ("/Volumes/.", "/Volumes/.."),
            "Choose directly mounted external volumes.")
    def write_protected(record, kind):
        values = [record[k] for k in ("ReadOnly" + kind, kind + "ReadOnly") if type(record.get(k)) is bool]
        values.extend(not record[k] for k in ("Writable" + kind, "Writable") if type(record.get(k)) is bool)
        require(values, "Unknown media or volume write protection.")
        require(len(set(values)) == 1, "Conflicting write-protection evidence.")
        return values[0]

    size = min(int(container.get("CapacityCeiling", 0)), int(info.get("TotalSize", info.get("Size", 0))))
    free = min(int(container.get("CapacityFree", 0)), int(info.get("FreeSpace", info.get("APFSContainerFree", 0))))
    require(0 <= free <= size and size > 0, "Unknown APFS capacity.")
    return Volume(vol, store_id, whole, node, hardware, mount, root_stat.st_dev, root_stat.st_ino,
                  size, free, write_protected(info, "Volume") or write_protected(drive, "Media"),
                  len(container.get("Volumes", [])) == 1, classify_transport(drive))


def classify_transport(drive):
    # A bridge describes its exposed bus. Do not infer the hidden media type or
    # use display hints for authorization, startup protection or identity.
    buses = {"usb": "USB", "pci-express": "PCIe", "nvme": "NVMe", "sata": "SATA",
             "serial ata": "SATA", "secure digital": "SD", "sd": "SD",
             "thunderbolt": "Thunderbolt", "firewire": "FireWire"}
    return buses.get(str(drive.get("BusProtocol", "")).casefold(), "Unknown")


def protected_disks(containers, get_info):
    protected = set()
    for path in ("/", "/System/Volumes/Data"):
        info = get_info(path)
        reference = info.get("APFSContainerReference") or info.get("ParentWholeDisk")
        require(reference, "Startup container could not be resolved.")
        container = single([c for c in containers if c.get("ContainerReference") == reference],
                           "startup container")
        stores = container.get("PhysicalStores", [])
        require(stores, "Startup physical stores unavailable.")
        for store in stores:
            whole = get_info(store["DeviceIdentifier"]).get("ParentWholeDisk")
            require(whole, "Startup physical disk unknown.")
            protected.add(whole)
    return protected


def check_pair(src, dst, mode, required):
    require(mode in SCOPES, "Unknown clone scope.")
    for key in ("volume", "store", "whole", "hardware", "device", "node", "mount"):
        require(getattr(src, key) != getattr(dst, key), "Source and destination must be on different physical disks.")
    require(not dst.readonly, "Destination is read-only.")
    if mode == APFS:
        require(src.dedicated and dst.dedicated and src.readonly,
                "Replication requires dedicated single-volume containers and a read-only source.")
        require(dst.capacity >= src.capacity, "Destination container is smaller than the source.")
    require(dst.free >= required + MIN_HEADROOM, "Insufficient free space with 1 GiB reserve.")


@dataclass(frozen=True)
class Proof:
    digest: str
    files: int
    folders: int
    links: int
    size: int
    dependencies: int
    excluded: tuple = ()


@dataclass(frozen=True)
class Plan:
    mode: str
    source: Volume
    target: Volume
    proof: Proof
    relative: str
    source_inode: int
    destination_inode: int

    def fingerprint(self):
        return digest([self.mode, self.source.identity(), self.target.identity(),
                       dataclasses.asdict(self.proof), self.relative, self.source_inode,
                       self.destination_inode])

    def confirmation(self):
        action = "ERASE" if self.mode == APFS else "COPY"
        return f"{action} {self.target.volume} {self.fingerprint()[:12]}"

    def review(self, hold):
        return dict(phase="review", scope="Offline raw image" if self.mode == IMAGE else SCOPES[self.mode],
                    plan=self.fingerprint(),
                    source=self.source.volume, target=self.target.volume,
                    sourceDisk=self.source.whole, targetDisk=self.target.whole,
                    sourceBus=self.source.transport, targetBus=self.target.transport,
                    sourceStore=self.source.store, targetStore=self.target.store,
                    bytes=self.proof.size, files=self.proof.files, links=self.proof.links,
                    folders=self.proof.folders, dependencies=self.proof.dependencies,
                    excluded=list(self.proof.excluded), capacity=self.target.capacity, free=self.target.free,
                    confirmation=None if self.mode == APFS and hold else self.confirmation(),
                    hold=hold if self.mode == APFS else "",
                    message="Review the exact destination and scope. " + BOUNDARY)


def result_state(report):
    """Keep failure, stop and missing evidence distinct. Progress is never evidence."""
    if report.get("integrity") == "failed":
        return "filesystem-failed"
    if report.get("copyExit") not in (None, 0):
        return "copy-incomplete"
    if report.get("compareExit") not in (None, 0):
        return "comparison-failed"
    if report.get("operatorStopped") is True:
        return "stopped"
    if (report.get("copyExit") != 0 or report.get("compareExit") != 0 or
            report.get("truncated") is not False or report.get("staleHandle") or not report.get("sourceStable") or
            not report.get("digestMatched") or report.get("files", 0) <= 0 or
            report.get("checked") != report.get("files") or report.get("dependencies") is None):
        return "unverified"
    if report.get("mode") == APFS and report.get("integrity") != "passed":
        return "unverified"
    if report.get("mode") not in SCOPES:
        return "unverified"
    if report["dependencies"]:
        return "content-matched-review-links"
    if report.get("mode") == APFS:
        return "volume-content-matched"
    return "selected-content-matched"


class Job:
    def __init__(self, send, parent=None):
        self.send = send
        self.parent = parent
        self.cancelled = False
        self.tick = 0
        self.report = self.initial_report()

    @staticmethod
    def initial_report():
        return dict(phase="preflight", checked=0, copied=0, verifiedFiles=0, integrity="unchecked",
                    sourceStable=False, digestMatched=False, truncated=False)

    def stop(self, *_):
        self.cancelled = True

    def check(self):
        if self.parent is not None:
            require(self.parent > 1 and self.parent == os.getppid(), "Controller disconnected.")
        if self.cancelled:
            raise Stopped()

    def update(self, **values):
        self.report.update(values)
        self.send(dict(self.report))

    def progress(self, **values):
        self.check()
        self.report.update(values)
        if time.monotonic() >= self.tick:
            self.tick = time.monotonic() + 0.5
            self.send(dict(self.report))

    def execute(self, backend, mode, source, target, plan_id=None, confirmation=None):
        # An early refusal must not inherit a previous preview or successful receipt.
        self.report = self.initial_report()
        self.report["mode"] = mode
        try:
            self.check()
            if mode == APFS and plan_id is not None:
                require(not backend.hold, backend.hold)
            self.update(phase="preflight", message="Reading identities, scope and source checksums.")
            plan = backend.prepare(mode, source, target, self)
            self.check()
            if plan_id is None:
                backend.revalidate(plan, source, target)
                self.check()
                self.update(**plan.review(backend.hold))
                return
            require(plan.fingerprint() == plan_id and confirmation == plan.confirmation(),
                    "Review is stale or confirmation does not match. Start a fresh preview.")
            self.report.update(files=plan.proof.files, bytes=plan.proof.size, excluded=plan.proof.excluded,
                               dependencies=plan.proof.dependencies, plan=plan_id,
                               source=plan.source.volume, target=plan.target.volume)
            backend.revalidate(plan, source, target)
            self.check()
            self.update(phase="copy", message="Copy in progress. Verification pending.")
            outcome = backend.transfer(plan, source, target, self)
            self.report["copyExit"] = outcome
            require(outcome == 0, f"Transfer exited {outcome}. Preserve the partial copy.")
            self.check()
            self.update(phase="integrity", message="Copy finished. Independent checks pending.")
            destination = backend.after_copy(plan, source, target, self)
            self.check()
            self.update(phase="compare", message="Independently reading destination files and metadata.")
            actual = backend.readback(plan, destination, self)
            self.report.update(checked=actual.files, compareExit=0, digestMatched=actual == plan.proof)
            require(actual == plan.proof, "Destination readback differs from the reviewed source.")
            self.check()
            self.update(phase="recheck", message="Checking source stability and both identities again.")
            fresh = backend.recheck_source(plan, source, destination, self)
            self.check()
            require(fresh == plan.proof, "Source changed. Retain both copies for review.")
            self.report["sourceStable"] = True
            self.report["contentSHA256"] = actual.digest
            self.report["verifiedFiles"] = actual.files
            if mode == IMAGE:
                self.update(phase="image-bytes-matched",
                            message="Selected image bytes matched. Keep the original. Filesystem health and bootability remain unchecked.")
            else:
                self.update(phase=result_state(self.report),
                            message="Selected content matched. Retain originals. Git independence and bootability are not certified.")
        except Stopped:
            self.update(phase="stopped", operatorStopped=True,
                        message="Stopped by request. Preserve the source and any partial result. No automatic resume.")
        except (Blocked, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            phase = self.report["phase"]
            if phase == "copy" and self.report.get("copyExit") is None:
                self.report["copyExit"] = getattr(exc, "errno", None) or -1
            if phase == "compare" and self.report.get("compareExit") is None:
                self.report["compareExit"] = getattr(exc, "errno", None) or -1
            reason = str(exc) if isinstance(exc, (Blocked, image.Invalid)) else "Operation incomplete (" + type(exc).__name__ + ")."
            if isinstance(exc, OSError) and exc.errno:
                reason = f"OS error {exc.errno}: {os.strerror(exc.errno)}."
            state = result_state(self.report)
            if state in ("selected-content-matched", "volume-content-matched", "content-matched-review-links"):
                state = "unverified"
            self.update(phase="blocked" if phase == "preflight" else state,
                        failedAt=phase, message=reason + " Preserve originals and partial copies.")


@contextmanager
def opened(name, flags, parent=None, mode=0o600):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, mode, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY


@contextmanager
def pinned(path, device, inode):
    # No symlink ancestors, including paths substituted after preview.
    fd = os.open("/", DIRECTORY)
    try:
        for name in path.split("/")[1:]:
            require(name not in ("", ".", ".."), "Choose a normalized absolute path.")
            child = os.open(name, DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        st = os.fstat(fd)
        require((st.st_dev, st.st_ino) == (device, inode), "Directory identity changed.")
        yield fd
    finally:
        os.close(fd)


def status(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


@functools.lru_cache(maxsize=1)
def darwin_lib():
    require(sys.platform == "darwin", "macOS metadata APIs unavailable.")
    return ctypes.CDLL(None, use_errno=True)


def mac_metadata(fd):
    """Read via descriptor, bounding attribute memory per item."""
    lib = darwin_lib()
    lib.flistxattr.restype = lib.fgetxattr.restype = ctypes.c_ssize_t
    size = lib.flistxattr(fd, None, 0, 0)
    require(0 <= size <= 1024 ** 2, "Cannot inventory extended attributes.")
    raw = ctypes.create_string_buffer(size)
    require(lib.flistxattr(fd, raw, size, 0) == size, "Attributes changed while reading.")
    metadata = []
    for name in sorted(filter(None, raw.raw.split(b"\0"))):
        n = lib.fgetxattr(fd, name, None, 0, 0, 0)
        require(0 <= n <= 16 * 1024 ** 2, "Unreadable or oversized extended attribute.")
        value = ctypes.create_string_buffer(n)
        require(lib.fgetxattr(fd, name, value, n, 0, 0) == n, "Extended attribute changed.")
        metadata.append((name.hex(), hashlib.sha256(value.raw).hexdigest()))
    return metadata


def copy_metadata(original, new):
    # Darwin copyfile.h COPYFILE_METADATA = ACL | STAT | XATTR. Files were
    # exclusively created; never apply this to a preexisting destination.
    lib = darwin_lib()
    if lib.fcopyfile(original, new, None, 7) != 0:
        raise Blocked("Metadata preservation failed. Retain the partial copy.")
    os.fsync(new)


def dependency(relative, header):
    parts = relative.split("/")
    name = parts[-1]
    if name == ".git":
        return True  # Git pointer (usually a linked worktree or submodule).
    if ".git" not in parts and not any(p.endswith(".git") for p in parts):
        return False
    if name in ("commondir", "gitdir", "alternates", "http-alternates"):
        return True
    if name in ("config", "config.worktree"):
        return len(header) >= 65536 or bool(re.search(
            rb"(?im)^\s*(worktree\s*=|storage\s*=|\[include(?:if)?\b)", header))
    return False


def tree_proof(fd, job, output=None, volume_root=False):
    """All opens below the roots are fd-relative. Never merge, follow or unlink."""
    root_device = os.fstat(fd).st_dev
    output_device = os.fstat(output).st_dev if output is not None else None
    counts = dict(files=0, folders=0, links=0, size=0, dependencies=0)
    excluded = []
    tree = hashlib.sha256(b"CSA-iEM file clone v1\n")

    def append(record):
        tree.update(json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode() + b"\n")

    def read_file(src, dst, before, relative):
        content = hashlib.sha256()
        header = bytearray()
        remaining = before.st_size
        while remaining:
            job.check()
            chunk = os.read(src, min(1024 * 1024, remaining))
            require(chunk, "Short file read.")
            remaining -= len(chunk)
            content.update(chunk)
            if relative.rsplit("/", 1)[-1] in ("config", "config.worktree") and len(header) < 65536:
                header.extend(chunk[:65536-len(header)])
            if dst is not None:
                pending = memoryview(chunk)
                while pending:
                    job.check()
                    written = os.write(dst, pending)
                    require(written > 0, "Short file write.")
                    pending = pending[written:]
            counts["size"] += len(chunk)
            job.progress(scannedBytes=counts["size"])
        require(not os.read(src, 1), "File grew during clone.")
        counts["dependencies"] += int(dependency(relative, header))
        return content.hexdigest()

    def walk(folder, out, prefix, depth):
        require(depth < 160, "Nesting limit reached. Inventory incomplete.")
        before = os.fstat(folder)
        for name in sorted(os.listdir(folder), key=os.fsencode):
            job.check()
            if volume_root and not prefix and name in SYSTEM_NAMES:
                excluded.append(name)
                continue
            rel = prefix + name
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
            require(st.st_dev == root_device, "Nested mount requires separate review.")
            require(not (getattr(st, "st_flags", 0) & 0x40000000), "Offline placeholder in scope.")
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(name, dir_fd=folder)
                resolved = os.path.normpath(os.path.join(prefix, target))
                if os.path.isabs(target) or resolved == ".." or resolved.startswith("../") or name == ".git":
                    counts["dependencies"] += 1
                if out is not None:
                    job.check()
                    os.symlink(target, name, dir_fd=out)
                append([rel, "link", target])
                counts["links"] += 1
            else:
                directory = stat.S_ISDIR(st.st_mode)
                require(directory or stat.S_ISREG(st.st_mode), "Special file in scope. Copy blocked.")
                require(not st.st_mode & (stat.S_ISUID | stat.S_ISGID) or directory,
                        "Privileged executable requires separate review.")
                if not directory and st.st_nlink > 1:
                    counts["dependencies"] += 1  # hard link topology needs review
                flags = DIRECTORY if directory else os.O_RDONLY | os.O_NONBLOCK
                with opened(name, flags, folder) as src:
                    require(status(os.fstat(src)) == status(st), "Entry changed while opening.")
                    attrs = mac_metadata(src)
                    dest = None
                    if out is not None:
                        job.check()
                        if directory:
                            os.mkdir(name, 0o700, dir_fd=out)
                            dest = os.open(name, DIRECTORY | os.O_NOFOLLOW, dir_fd=out)
                        else:
                            dest = os.open(name, os.O_WRONLY | os.O_EXCL | os.O_CREAT |
                                           os.O_NOFOLLOW, 0o600, dir_fd=out)
                    try:
                        if dest is not None:
                            require(os.fstat(dest).st_dev == output_device, "Destination changed during copy.")
                        record = [rel, stat.S_IMODE(st.st_mode), st.st_mtime_ns, attrs]
                        if directory:
                            counts["folders"] += 1
                            append(record + ["directory"])
                            walk(src, dest, rel + "/", depth + 1)
                        else:
                            file_digest = read_file(src, dest, st, rel)
                            append(record + ["file", st.st_size, file_digest])
                            counts["files"] += 1
                        require(status(os.fstat(src)) == status(st), "File changed during read.")
                        if dest is not None:
                            job.check()
                            copy_metadata(src, dest)
                    finally:
                        if dest is not None:
                            os.close(dest)
            require(status(os.stat(name, dir_fd=folder, follow_symlinks=False)) == status(st),
                    "Entry was replaced during scan.")
            key = {"compare": "checked", "copy": "copied"}.get(job.report["phase"], "scanned")
            job.progress(**{key: counts["files"]})
        require(status(os.fstat(folder)) == status(before), "Directory changed during scan.")

    walk(fd, output, "", 0)
    return Proof(tree.hexdigest(), **counts, excluded=tuple(excluded))


def plist(*args):
    result = subprocess.run([BINARY, *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=30, check=False)
    require(result.returncode == 0, "macOS could not identify the storage layout.")
    try:
        parsed = plistlib.loads(result.stdout)
    except (ValueError, plistlib.InvalidFileException) as exc:
        raise Blocked("Unreadable disk inventory.") from exc
    require(isinstance(parsed, dict), "Invalid disk inventory.")
    return parsed


def info(path):
    return plist("info", "-plist", path)


def check_path(path):
    require(isinstance(path, str) and path.startswith("/Volumes/") and
            os.path.normpath(path) == path and os.path.realpath(path) == path and
            not re.search(r"[\x00-\x1f]", path), "Choose a real external folder without aliases.")
    st = os.lstat(path)
    require(stat.S_ISDIR(st.st_mode), "Select a real folder.")
    return st


class MacBackend:
    """Unprivileged file path. Destructive backend hard interlock is repeated at dispatch."""
    hold = HARDWARE_HOLD

    def __init__(self):
        self.output_inode = None
        self.restored = None

    def inventory(self, path):
        require(sys.platform == "darwin", "This backend requires macOS.")
        actual = check_path(path)
        mount = "/".join(path.split("/")[:3])
        root = check_path(mount)
        require(root.st_dev == actual.st_dev, "Nested volumes are not supported.")
        containers = plist("apfs", "list", "-plist")["Containers"]
        vol = physical_volume(info(mount), containers, info, protected_disks(containers, info), root)
        require(vol.mount == mount, "Mount path and volume identity disagree.")
        return vol, actual.st_ino

    def empty(self, vol, path, inode):
        with pinned(path, vol.device, inode) as fd:
            allowed = SYSTEM_NAMES if path == vol.mount else set()
            require(not (set(os.listdir(fd)) - allowed),
                    "Target must be empty. Select a fresh destination and keep every partial copy.")

    def prepare(self, mode, source, target, job):
        src, src_inode = self.inventory(source)
        dst, dst_inode = self.inventory(target)
        check_pair(src, dst, mode, 0)
        self.empty(dst, target, dst_inode)
        if mode == APFS:
            require((source, target) == (src.mount, dst.mount),
                    "Replication requires both APFS volume roots.")
            self.no_snapshots(dst)
        with pinned(source, src.device, src_inode) as fd:
            proof = tree_proof(fd, job, volume_root=source == src.mount)
        require(proof.files > 0, "No regular files found. An empty comparison cannot verify a clone.")
        check_pair(src, dst, mode, proof.size)
        return Plan(mode, src, dst, proof, os.path.relpath(source, src.mount), src_inode, dst_inode)

    def no_snapshots(self, volume):
        result = plist("apfs", "listSnapshots", "-plist", volume.node)
        require(result.get("Snapshots") == [], "Target snapshots present or inventory unknown.")

    def revalidate(self, plan, source, target):
        src, src_inode = self.inventory(source)
        dst, dst_inode = self.inventory(target)
        require(src.identity() == plan.source.identity() and dst.identity() == plan.target.identity()
                and (src_inode, dst_inode) == (plan.source_inode, plan.destination_inode),
                "Media or paths changed. Review again.")
        check_pair(src, dst, plan.mode, plan.proof.size)
        self.empty(dst, target, dst_inode)
        if plan.mode == APFS:
            self.no_snapshots(dst)

    def transfer(self, plan, source, target, job):
        if plan.mode == APFS:
            return self.replicate(plan, source, target, job)
        require(plan.mode == TREE, "Invalid scope.")
        name = "CSA-Clone-" + plan.fingerprint()[:16]
        with pinned(source, plan.source.device, plan.source_inode) as src, \
                pinned(target, plan.target.device, plan.destination_inode) as root:
            require(not (set(os.listdir(root)) - (SYSTEM_NAMES if target == plan.target.mount else set())),
                    "Destination is no longer empty.")
            job.check()
            os.mkdir(name, 0o700, dir_fd=root)
            with opened(name, DIRECTORY, root) as dst:
                out = os.fstat(dst)
                require(out.st_dev == plan.target.device and not os.listdir(dst),
                        "Unexpected output identity or content.")
                self.output_inode = out.st_ino
                job.update(output=name)
                copied = tree_proof(src, job, output=dst, volume_root=source == plan.source.mount)
                require(copied == plan.proof, "Source changed after preview.")
                os.fsync(dst)
        return 0

    def replicate(self, plan, source, target, job):
        # Only the real dispatch adapter owns the hardware gate. Neither CLI,
        # MCP inputs, environment variables nor confirmations can disable it.
        require(not HARDWARE_HOLD, HARDWARE_HOLD)
        require(os.geteuid() == 0, "Privileged launch unavailable.")
        self.revalidate(plan, source, target)
        job.check()
        return run_apple(asr_command(plan), job)

    def after_copy(self, plan, source, target, job):
        if plan.mode == TREE:
            self.confirm_target(plan, target)
            return os.path.join(target, job.report["output"])
        restored = self.rediscover(plan)
        self.restored = restored
        # Even a zero ASR exit is insufficient. No repair mode or retries.
        rc = run_apple(["/sbin/fsck_apfs", "-n", "-l", "-W", "/dev/r" + restored.node], job)
        job.report.update(integrity="passed" if rc == 0 else "failed", integrityExit=rc,
                          restoredVolume=restored.volume)
        require(rc == 0, "Destination APFS integrity failed. Do not use or repair automatically.")
        require(self.rediscover(plan).identity() == restored.identity(), "Restored volume changed.")
        return restored.mount

    def confirm_target(self, plan, target):
        volume, inode = self.inventory(target)
        require(volume.identity() == plan.target.identity() and inode == plan.destination_inode,
                "Target was replaced or disconnected.")

    def rediscover(self, plan):
        containers = plist("apfs", "list", "-plist")["Containers"]
        # Do not assume the old volume UUID, name or BSD device survived ASR.
        c = single([c for c in containers for s in c.get("PhysicalStores", [])
                    if str(s.get("DiskUUID", "")).upper() == plan.target.store], "restored store")
        v = single(c.get("Volumes", []), "restored data volume")
        restored, _ = self.inventory(v.get("MountPoint"))
        require(restored.backing() == plan.target.backing() and restored.dedicated and
                restored.volume != plan.source.volume, "Restored target cannot be identified independently.")
        return restored

    def readback(self, plan, destination, job):
        volume = self.restored or plan.target
        inode = volume.inode if self.restored else self.output_inode
        with pinned(destination, volume.device, inode) as fd:
            proof = tree_proof(fd, job, volume_root=plan.mode == APFS)
        # OS housekeeping at the volume root is explicitly outside user scope.
        # Recreated regular files can have a different link count. Keep the
        # source review warning; hard-link topology is outside the digest.
        return dataclasses.replace(proof, excluded=plan.proof.excluded,
                                   dependencies=plan.proof.dependencies)

    def recheck_source(self, plan, source, destination, job):
        src, inode = self.inventory(source)
        require(src.identity() == plan.source.identity() and inode == plan.source_inode,
                "Source identity changed.")
        with pinned(source, src.device, inode) as fd:
            fresh = tree_proof(fd, job, volume_root=source == src.mount)
        if plan.mode == APFS:
            require(self.rediscover(plan).identity() == self.restored.identity(), "Restored volume changed.")
        else:
            self.confirm_target(plan, os.path.dirname(destination))
            require(check_path(destination).st_ino == self.output_inode, "Output directory changed.")
        return fresh


@dataclass(frozen=True)
class ImagePlan(Plan):
    selection: image.Slice
    original: tuple
    sector: int

    def fingerprint(self):
        return digest([super().fingerprint(), self.original, self.selection, self.sector])

    def review(self, hold):
        # No erase capability. Reuse the external file workflow's evidence.
        fields = super().review(hold)
        fields.update(mode=IMAGE, scope="Offline raw image", plan=self.fingerprint(),
                      confirmation=self.confirmation(), output=self.name,
                      layout=self.selection.layout, slot=self.selection.slot, offset=self.selection.offset,
                      signature=self.selection.signature, sector=self.sector, inputBytes=self.original[3],
                      message="Check the source range and new file name. No device sectors will be written.")
        return fields

    @property
    def name(self):
        return "CSA-Image-" + self.fingerprint()[:16] + ".raw"


@contextmanager
def regular_image(directory, name, device, inode, expected=None):
    """Bind both the directory entry and its open descriptor. No aliases or special files."""
    with pinned(directory, device, inode) as parent:
        def entry():
            st = os.stat(name, dir_fd=parent, follow_symlinks=False)
            require(stat.S_ISREG(st.st_mode) and st.st_dev == device and st.st_nlink == 1 and
                    not getattr(st, "st_flags", 0) & 0x40000000,
                    "Select a local, single-link regular image without placeholders.")
            return status(st)

        identity = entry()
        require(expected is None or expected == identity, "Image identity or metadata changed.")
        with opened(name, os.O_RDONLY | os.O_NONBLOCK, parent) as fd:
            require(status(os.fstat(fd)) == identity, "Image changed while opening.")
            yield fd, identity
            require(status(os.fstat(fd)) == entry() == identity, "Image changed while reading.")


class ImageBackend(MacBackend):
    """Raw input is a regular file only. No mount, conversion or block-device calls."""
    def __init__(self, scope, slot, sector, offline):
        super().__init__()
        require(offline is True and scope in ("disk", "volume", "partition") and
                type(slot) is int and type(sector) is int and sector in (512, 4096) and
                ((scope == "partition" and 1 <= slot <= 32768) or (scope != "partition" and slot == 0)),
                "Confirm the raw image is offline and check scope, sector size and partition.")
        self.scope, self.slot, self.sector = scope, slot, sector
        self.output_status = None

    def original(self, source, volume, inode, job, plan=None, writer=None):
        path, name = os.path.split(source)
        with regular_image(path, name, volume.device, inode, plan.original if plan else None) as (fd, original):
            def read(offset, size):
                job.check()
                return os.pread(fd, size, offset)

            selection = image.inspect(read, original[3], self.scope, self.slot, self.sector)
            require(plan is None or plan.selection == selection, "Image layout changed since review.")
            sha = image.stream(read, selection, lambda n: job.progress(processedBytes=n, bytes=selection.length), writer)
        return selection, original, Proof(sha, 1, 0, 0, selection.length, 0)

    def prepare(self, mode, source, target, job):
        require(mode == IMAGE and source.lower().endswith((".img", ".raw")),
                "Only offline .img and .raw files are accepted.")
        parent = os.path.dirname(source)
        src, inode = self.inventory(parent)
        dst, out = self.inventory(target)
        check_pair(src, dst, TREE, 0)
        self.empty(dst, target, out)
        selection, original, proof = self.original(source, src, inode, job)
        check_pair(src, dst, TREE, proof.size)
        return ImagePlan(mode, src, dst, proof, os.path.relpath(source, src.mount), inode, out,
                         selection, original, self.sector)

    def revalidate(self, plan, source, target):
        require(plan.mode == IMAGE and os.path.relpath(source, plan.source.mount) == plan.relative,
                "The selected image changed.")
        super().revalidate(dataclasses.replace(plan, mode=TREE), os.path.dirname(source), target)
        with regular_image(os.path.dirname(source), os.path.basename(source), plan.source.device,
                           plan.source_inode, plan.original):
            pass

    def transfer(self, plan, source, target, job):
        with pinned(target, plan.target.device, plan.destination_inode) as parent:
            require(not (set(os.listdir(parent)) - (SYSTEM_NAMES if target == plan.target.mount else set())),
                    "Target is no longer empty. Preserve all previous outputs.")
            space = os.fstatvfs(parent)
            require(space.f_bavail * space.f_frsize >= plan.proof.size + MIN_HEADROOM,
                    "Free space changed. Preview again.")
            job.check()
            with opened(plan.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, parent) as fd:
                job.update(output=plan.name, processedBytes=0)
                _, _, proof = self.original(source, plan.source, plan.source_inode, job, plan,
                                            lambda data: os.write(fd, data))
                require(proof == plan.proof, "Image bytes changed during copy.")
                os.fsync(fd)
                end = os.fstat(fd)
                require(stat.S_ISREG(end.st_mode) and end.st_dev == plan.target.device
                        and end.st_nlink == 1 and end.st_size == proof.size, "Unexpected image output.")
                self.output_status = status(end)
            os.fsync(parent)
        job.report.update(copied=1)
        return 0

    def after_copy(self, plan, source, target, job):
        self.confirm_target(plan, target)
        require(self.output_status is not None, "Output identity missing.")
        return target

    def readback(self, plan, destination, job):
        with regular_image(destination, plan.name, plan.target.device,
                           plan.destination_inode, self.output_status) as (fd, _):
            sha = image.stream(lambda pos, n: os.pread(fd, n, pos), plan.selection._replace(offset=0),
                               lambda n: job.progress(processedBytes=n))
        return dataclasses.replace(plan.proof, digest=sha)

    def recheck_source(self, plan, source, destination, job):
        src, inode = self.inventory(os.path.dirname(source))
        require(src.identity() == plan.source.identity() and inode == plan.source_inode,
                "Image source changed.")
        _, _, proof = self.original(source, src, inode, job, plan)
        self.confirm_target(plan, destination)
        with regular_image(destination, plan.name, plan.target.device,
                           plan.destination_inode, self.output_status):
            pass
        return proof


def simulate(scenario):
    """No paths, system discovery, byte sources or commands accepted. All buffers are local."""
    fixtures = {
        "normal": ("NVMe", "USB", "The complete raw image matched in memory."),
        "sector": ("SD", "SATA", "The volume image matched in memory."),
        "alias": ("USB", "USB", "Two names refer to the same physical device."),
        "capacity": ("NVMe", "SD", "The destination has insufficient space for a complete copy."),
        "lost": ("SATA", "USB", "Destination became unavailable during a write. Cause unknown."),
        "stop": ("SD", "USB", "The operator deliberately stopped this copy."),
        "stale": ("USB", "SATA", "The comparison found a stale source handle after 100% progress."),
        "integrity": ("USB", "Thunderbolt", "The transfer finished. The destination filesystem check failed."),
        "dependent": ("USB", "NVMe", "Selected content matched. A Git worktree still needs its original location."),
        "mismatch": ("SD", "NVMe", "The destination digest differs. Preserve both copies."),
    }
    require(type(scenario) is str and scenario in fixtures, "Unknown simulation.")
    a, b, explanation = fixtures[scenario]
    src = Volume("s", "source", "a", "a1", "bus1", "one", 1, 1, 2*MIN_HEADROOM, 0, True, True, a)
    dst = Volume("d", "target", "b", "b1", "bus2", "two", 2, 2, 2*MIN_HEADROOM, 2*MIN_HEADROOM, False, True, b)
    if scenario == "alias":
        dst = dataclasses.replace(dst, hardware=src.hardware)
    if scenario == "capacity":
        dst = dataclasses.replace(dst, free=MIN_HEADROOM)
    r = Job.initial_report()
    r.update(simulated=True, sourceBus=a, targetBus=b, files=1, dependencies=int(scenario == "dependent"),
             message=explanation, mode=APFS if scenario == "integrity" else TREE)
    source = bytearray(8192)
    source[32:36] = b"NXSB"
    selection = image.inspect(lambda i, n: source[i:i+n], len(source), "volume" if scenario == "sector" else "disk",
                              sector=4096 if scenario == "sector" else 512)
    try:
        check_pair(src, dst, r["mode"], selection.length)
    except Blocked as exc:
        r.update(phase="blocked", message=str(exc))
        return r
    target = bytearray()

    def write(chunk):
        target.extend(chunk)
        return len(chunk)

    if scenario in ("lost", "stop"):
        write(source[:512])
        if scenario == "lost":
            r.update(copyExit=11)
        else:
            r.update(operatorStopped=True)
    elif scenario == "stale":
        r.update(copyExit=23, compareExit=23, truncated=True, staleHandle=True)
    else:
        before = image.stream(lambda i, n: source[i:i+n], selection, lambda _: None, write)
        r.update(copied=1, copyExit=0)
        if scenario == "integrity":
            r.update(integrity="failed")
        else:
            if scenario == "mismatch":
                target[0] ^= 1
            observed = image.stream(lambda i, n: target[i:i+n], selection, lambda _: None)
            r.update(checked=1, compareExit=0, digestMatched=before == observed,
                     sourceStable=before == hashlib.sha256(source).hexdigest())
    r["phase"] = result_state(r)
    if r["phase"] in ("selected-content-matched", "content-matched-review-links"):
        r["verifiedFiles"] = 1
    return r


def asr_command(plan):
    require(plan.mode == APFS and all(re.fullmatch(r"disk\d+s\d+", v.node)
                                      for v in (plan.source, plan.target)), "Expected volume nodes only.")
    check_pair(plan.source, plan.target, APFS, plan.proof.size)
    return ["/usr/sbin/asr", "restore", "--source", "/dev/" + plan.source.node,
            "--target", "/dev/" + plan.target.node, "--erase", "--useReplication", "--noprompt"]


def run_apple(argv, job):
    # Never parse percentage output as success or retain arbitrary filenames.
    job.check()
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as process:
        interrupted = False
        while process.poll() is None:
            if job.cancelled and not interrupted:
                process.send_signal(signal.SIGINT)
                interrupted = True
            time.sleep(0.2)
        if interrupted:
            raise Stopped()
        return process.returncode


FIELDS = {
    "mode": {"enum": [TREE, APFS], "type": "string"},
    "copyExit": {"type": "integer"}, "compareExit": {"type": "integer"},
    "files": {"type": "integer", "minimum": 0}, "checked": {"type": "integer", "minimum": 0},
    "dependencies": {"type": "integer", "minimum": 0},
    "integrity": {"enum": ["unchecked", "failed", "passed"], "type": "string"},
    "sourceStable": {"type": "boolean"}, "digestMatched": {"type": "boolean"},
    "operatorStopped": {"type": "boolean"}, "truncated": {"type": "boolean"},
    "staleHandle": {"type": "boolean"},
}
PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def json_line(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def description(name, text, fields=None):
    return dict(name=name, description=text, inputSchema={
        "type": "object", "properties": fields or {}, "additionalProperties": False
    }, annotations=dict(readOnlyHint=True, destructiveHint=False, openWorldHint=False))


class Connector:
    """The session owner chooses live or standalone tools. No fallback or mixing."""
    def __init__(self, scope=None, client=None):
        require(scope is None or client is None, "Cannot mix app access and folder inspection.")
        self.client = client
        self.scope = scope
        self.negotiated = False
        self.ready = False
        if client is not None:
            self.tools = [description(name, help_text + " Approve this one read in Drive Cloning.")
                          for name, (_, help_text) in live.OPERATIONS.items()]
            return
        self.tools = [
            description("csa_app_info", "Standalone engine metadata only. No connection to a running app."),
            description("csa_clone_assess", "Classify supplied clone evidence. No paths. No approval for cleanup.", FIELDS),
        ]
        if scope:
            self.tools.append(description("csa_clone_preview",
                "Read-only file-clone preview of the two operator-selected folders. Counts only."))
            self.tools.append(description("csa_clone_compare",
                "Compare the selected source to an existing copy and recheck source stability. No writes."))

    def call(self, name, args):
        require(type(args) is dict and name in [t["name"] for t in self.tools], "Unavailable tool.")
        if self.client is not None:
            require(not args, "Live tools accept no parameters.")
            try:
                data = self.client.read(live.OPERATIONS[name][0])
            except live.Unavailable:
                raise Blocked("No approved reply. Check the app session, allowed summaries and prompt.") from None
            return dict(transport="macOS local message port", peerAuthenticated=False,
                        basis="Window response, no disk refresh", summary=data)
        if name == "csa_clone_assess":
            for key, value in args.items():
                spec = FIELDS.get(key)
                require(spec and type(value) is {"integer": int, "string": str, "boolean": bool}[spec["type"]]
                        and ("enum" not in spec or value in spec["enum"])
                        and ("minimum" not in spec or value >= spec["minimum"]), "Invalid evidence field.")
            return dict(outcome=result_state(args), basis="Supplied evidence only",
                        cleanupAllowed=False, physicalReplicationAvailable=False)
        require(not args, "Paths and commands are not accepted.")
        if name == "csa_app_info":
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"),
                      encoding="utf8") as f:
                version = f.readline(64).strip()
            return dict(app="CSA-iEM", version=version, scopes=SCOPES,
                        mode="standalone", connectedToRunningApp=False,
                        physicalReplicationAvailable=False, limitation=HARDWARE_HOLD,
                        boundary=BOUNDARY, readOnly=True, selectedPair=bool(self.scope))
        backend = MacBackend()
        source, target, binding = self.scope
        require(scope_identity(backend, source, target) == binding, "Selected identities changed. End this session.")
        job = Job(lambda _: None)
        if name == "csa_clone_preview":
            p = backend.prepare(TREE, source, target, job)
            backend.revalidate(p, source, target)
            return dict(files=p.proof.files, folders=p.proof.folders, bytes=p.proof.size,
                        links=p.proof.links, dependencies=p.proof.dependencies, free=p.target.free,
                        excluded=p.proof.excluded, phase="preview-only", canStartViaMCP=False)
        return compare_existing(backend, source, target, binding, job)

    def handle(self, request):
        require(type(request) is dict and request.get("jsonrpc") == "2.0" and
                type(request.get("method")) is str and
                ("id" not in request or type(request["id"]) in (str, int)), "Invalid request.")
        method = request["method"]
        params = request.get("params", {})
        if "id" not in request:
            if method == "notifications/initialized" and self.negotiated:
                self.ready = True
            return None
        reply = {"jsonrpc": "2.0", "id": request["id"]}
        if type(params) is not dict:
            return dict(reply, error={"code": -32602, "message": "Expected object params"})
        if method == "initialize":
            version = params.get("protocolVersion")
            self.negotiated = True
            self.ready = False
            data = dict(protocolVersion=version if version in PROTOCOLS else PROTOCOLS[0],
                        capabilities={"tools": {"listChanged": False}},
                        serverInfo={"name": "csa-iem", "version": "1.0.0"})
        elif method == "ping":
            data = {}
        elif not self.ready:
            return dict(reply, error={"code": -32002, "message": "Initialization required"})
        elif method == "tools/list":
            data = {"tools": self.tools}
        elif method == "tools/call":
            try:
                value = self.call(params.get("name"), params.get("arguments", {}))
                data = dict(content=[dict(type="text", text=json_line(value))], isError=False)
            except (Blocked, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
                reason = str(err) if isinstance(err, Blocked) else "Inspection incomplete. No paths disclosed."
                data = dict(content=[dict(type="text", text=reason)], isError=True)
        else:
            return dict(reply, error={"code": -32601, "message": "Method not found"})
        return dict(reply, result=data)


def scope_identity(backend, source, target):
    src, a = backend.inventory(source)
    dst, b = backend.inventory(target)
    require(src.whole != dst.whole and src.store != dst.store and src.device != dst.device,
            "Select two separate physical drives.")
    return (src.identity(), a, dst.identity(), b)


def compare_existing(backend, source, target, binding, job):
    def read(index):
        vol, inode = binding[index:index+2]
        path = source if index == 0 else target
        with pinned(path, vol["device"], inode) as fd:
            return tree_proof(fd, job, volume_root=path == vol["mount"])

    first, copy, fresh = read(0), read(2), read(0)
    require(scope_identity(backend, source, target) == binding, "Endpoint identities changed.")
    matched = first.files > 0 and fresh == first and dataclasses.replace(
        copy, excluded=first.excluded, dependencies=first.dependencies) == first
    return dict(sourceFiles=first.files, destinationFiles=copy.files, contentMatched=matched,
                sourceStable=first == fresh, dependencies=first.dependencies, cleanupAllowed=False,
                filesystem="unchecked", gitIndependence="unverified", excluded=first.excluded)


def serve(connector, stream, send):
    while True:
        line = stream.readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = stream.readline(MAX_LINE + 1)
            reply = dict(jsonrpc="2.0", id=None, error=dict(code=-32600, message="Request too large"))
        else:
            try:
                reply = connector.handle(json.loads(line, object_pairs_hook=live.unique_fields))
            except (ValueError, RecursionError, UnicodeError):
                reply = dict(jsonrpc="2.0", id=None, error=dict(code=-32700, message="Parse error"))
            except (Blocked, live.Unavailable):
                reply = dict(jsonrpc="2.0", id=None, error=dict(code=-32600, message="Invalid request"))
        if reply is not None:
            send(reply)


def codex_command(pair, *, app=False):
    args = ["-I", "-S", "-B", os.path.abspath(__file__), "--mcp-app" if app else "--mcp", *pair]
    return ["codex", "-c", "mcp_servers.csa_iem.command=" + json.dumps(sys.executable, ensure_ascii=False),
            "-c", "mcp_servers.csa_iem.args=" + json.dumps(args, ensure_ascii=False),
            "-c", "mcp_servers.csa_iem.tool_timeout_sec=" + ("45" if app else "3600")]


def main(argv):
    def send(value):
        print(json_line(value), flush=True)

    if argv == ["--native"]:
        job = Job(send, parent=os.getppid())
        signal.signal(signal.SIGINT, job.stop)
        signal.signal(signal.SIGTERM, job.stop)
        try:
            data = json.loads(sys.stdin.buffer.readline(MAX_LINE + 1))
            if type(data) is dict and set(data) == {"mode", "scenario"} and data["mode"] == "simulation":
                send(simulate(data["scenario"]))
                return
            require(isinstance(data, dict) and data.get("mode") in (TREE, APFS, IMAGE) and
                    all(isinstance(data.get(k), str) for k in ("source", "target")), "Invalid scope.")
            backend = MacBackend()
            if data["mode"] == IMAGE:
                backend = ImageBackend(data["scope"], int(data["slot"]), int(data["sector"]),
                                       data["offline"] == "yes")
            job.execute(backend, data["mode"], data["source"], data["target"],
                        data.get("plan"), data.get("confirmation"))
        except (Blocked, KeyError, ValueError, TypeError, RecursionError):
            send(dict(phase="blocked", message="Invalid native request."))
        return
    if len(argv) == 2 and argv[0] in ("--codex-app", "--mcp-app"):
        live.address(argv[1])
        if argv[0] == "--codex-app":
            os.execvp("codex", codex_command(argv[1:], app=True))
        client = live.LiveClient(argv[1])
        try:
            serve(Connector(client=client), sys.stdin.buffer, send)
        finally:
            client.close()
        return
    if argv and argv[0] in ("--mcp", "--codex") and len(argv) in (1, 3):
        pair = argv[1:]
        if argv[0] == "--codex":
            os.execvp("codex", codex_command(pair))
        scope = None
        if pair:
            scope = (*pair, scope_identity(MacBackend(), *pair))
        serve(Connector(scope), sys.stdin.buffer, send)
        return
    raise SystemExit("Use --codex-app|--mcp-app ADDRESS or --codex|--mcp [SOURCE TARGET]")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except live.Unavailable:
        raise SystemExit("Running app session unavailable. Open Drive Cloning and allow a new session.")
    except (Blocked, OSError, KeyError, ValueError, subprocess.SubprocessError):
        raise SystemExit("Could not start the selected CSA-iEM session. Check tools, scope and mount identities.")
