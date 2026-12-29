"""Synthetic CSA-iEM regressions. No mounts, images, privileged tools or disk writes."""
import dataclasses
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("csa_clone", Path(__file__).resolve().parents[1] / "csa_clone.py")
c = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = c
spec.loader.exec_module(c)

GB = 1024**3
SRC = c.Volume("11111111-0000-4000-8000-000000000001", "11111111-0000-4000-8000-000000000002",
               "disk81", "disk82s1", "bus-a", "/Volumes/Original", 101, 2, 10*GB, GB, True, True)
DST = c.Volume("22222222-0000-4000-8000-000000000001", "22222222-0000-4000-8000-000000000002",
               "disk83", "disk84s1", "bus-b", "/Volumes/Empty", 102, 3, 16*GB, 15*GB, False, True)
RESTORED = dataclasses.replace(DST, node="disk85s1", volume="22222222-0000-4000-8000-000000000003",
                               mount="/Volumes/Restored", inode=8)
PROOF = c.Proof("abc", 7177, 7, 0, 449236911, 0)
PLAN = c.Plan(c.APFS, SRC, DST, PROOF, ".", SRC.inode, DST.inode)


class Synthetic(unittest.TestCase):
    def setUp(self):
        for attribute in ("Popen", "run"):
            block = patch.object(c.subprocess, attribute, side_effect=AssertionError("No OS commands"))
            block.start()
            self.addCleanup(block.stop)
        self.send = []
        self.job = c.Job(self.send.append)

    def run_plan(self, backend, plan=PLAN, phrase=None):
        self.job.execute(backend, plan.mode, SRC.mount, DST.mount, plan.fingerprint(),
                         phrase if phrase is not None else plan.confirmation())
        return self.send[-1]


class Identity(Synthetic):
    def setUp(self):
        super().setUp()
        self.member = dict(APFSVolumeUUID=DST.volume, Roles=[], DeviceIdentifier=DST.node)
        self.containers = [dict(Volumes=[self.member], CapacityCeiling=DST.capacity,
            CapacityFree=DST.free, ContainerReference="disk84",
            PhysicalStores=[dict(DeviceIdentifier="disk83s2", DiskUUID=DST.store)])]
        self.info = dict(FilesystemType="apfs", VolumeUUID=DST.volume, MountPoint=DST.mount,
            DeviceIdentifier=DST.node, WritableVolume=True, TotalSize=DST.capacity, FreeSpace=DST.free)
        self.records = {"disk83s2": dict(ParentWholeDisk=DST.whole, DiskUUID=DST.store),
            DST.whole: dict(DeviceIdentifier=DST.whole, WholeDisk=True, DeviceTreePath=DST.hardware,
                             Internal=False, VirtualOrPhysical="Physical", Writable=True)}

    def resolve(self, protected=()):
        return c.physical_volume(self.info, self.containers, self.records.__getitem__, protected,
                                 SimpleNamespace(st_dev=102, st_ino=3))

    def test_identity_maps(self):
        self.assertEqual(self.resolve(), DST)
        self.info["ReadOnlyVolume"] = True
        with self.assertRaises(c.Blocked):
            self.resolve()
        self.info["WritableVolume"] = False
        self.assertTrue(self.resolve().readonly)

    def test_system_store_blocked_even_external_boot(self):
        self.records.update({k: dict(APFSContainerReference="disk84") for k in ("/", "/System/Volumes/Data")})
        boot = c.protected_disks(self.containers, self.records.__getitem__)
        with self.assertRaises(c.Blocked):
            self.resolve(boot)
        self.records["/"] = {}
        with self.assertRaises(c.Blocked):
            c.protected_disks(self.containers, self.records.__getitem__)

    def test_ambiguous_and_unsupported_topologies(self):
        for record, key, value in (
            (self.member, "Roles", ["System"]), (self.member, "Roles", ["Data"]),
            (self.member, "Roles", None), (self.member, "APFSVolumeGroupUUID", SRC.volume),
            (self.info, "FilesystemType", "exfat"), (self.info, "VolumeUUID", "invalid"),
            (self.info, "VolumeUUID", SRC.volume), (self.records[DST.whole], "Internal", True),
            (self.records[DST.whole], "VirtualOrPhysical", "Virtual"),
            (self.records[DST.whole], "DeviceTreePath", ""),
            (self.records["disk83s2"], "DiskUUID", SRC.store),
            (self.containers[0], "PhysicalStores", self.containers[0]["PhysicalStores"] * 2)):
            with self.subTest(key=key, value=value), patch.dict(record, {key: value}), self.assertRaises(c.Blocked):
                self.resolve()

    def test_physical_separation_capacity_and_roles(self):
        for field in ("hardware", "whole", "store", "volume", "device", "node", "mount"):
            with self.subTest(field=field), self.assertRaises(c.Blocked):
                c.check_pair(SRC, dataclasses.replace(DST, **{field: getattr(SRC, field)}), c.TREE, 1)
        for changed in (dict(free=GB), dict(capacity=9*GB), dict(readonly=True), dict(dedicated=False)):
            with self.subTest(changed=changed), self.assertRaises(c.Blocked):
                c.check_pair(SRC, dataclasses.replace(DST, **changed), c.APFS, PROOF.size)
        with self.assertRaises(c.Blocked):
            c.check_pair(dataclasses.replace(SRC, readonly=False), DST, c.APFS, 0)

    def test_stale_destination_identity_and_snapshots(self):
        b = c.MacBackend()
        b.inventory = Mock(side_effect=[(SRC, 2), (RESTORED, 3)])
        with self.assertRaises(c.Blocked):
            b.revalidate(PLAN, SRC.mount, DST.mount)
        with patch.object(c, "plist", return_value={"Snapshots": [{"Name": "saved"}]}):
            with self.assertRaises(c.Blocked):
                b.no_snapshots(DST)

    def test_target_rediscovered_by_store_not_volume_name(self):
        b = c.MacBackend()
        self.member.update(MountPoint=RESTORED.mount)
        b.inventory = Mock(return_value=(RESTORED, 8))
        with patch.object(c, "plist", return_value={"Containers": self.containers}):
            self.assertEqual(b.rediscover(PLAN), RESTORED)
            b.inventory.return_value = (dataclasses.replace(RESTORED, hardware="swapped"), 8)
            with self.assertRaises(c.Blocked):
                b.rediscover(PLAN)
            self.containers *= 2
            with self.assertRaises(c.Blocked):
                b.rediscover(PLAN)


class Replica(Synthetic):
    def setUp(self):
        super().setUp()
        self.backend = Mock(hold="", spec=c.MacBackend)
        self.backend.prepare.return_value = PLAN
        self.backend.transfer.return_value = 0
        self.backend.readback.return_value = PROOF
        self.backend.recheck_source.return_value = PROOF
        self.backend.after_copy.side_effect = lambda p, s, t, job: c.MacBackend.after_copy(self.backend, p, s, t, job)
        self.backend.rediscover.return_value = RESTORED
        command = patch.object(c, "run_apple", return_value=0)
        self.apple = command.start()
        self.addCleanup(command.stop)

    def test_destructive_confirmation_and_stale_plan(self):
        self.assertIn("ERASE " + DST.volume, PLAN.confirmation())
        for phrase in ("", "yes", PLAN.confirmation().lower(), PLAN.confirmation()+" ", "ERASE "+SRC.volume):
            self.assertEqual(self.run_plan(self.backend, phrase=phrase)["phase"], "blocked")
        self.backend.prepare.return_value = dataclasses.replace(PLAN, proof=dataclasses.replace(PROOF, digest="changed"))
        self.assertEqual(self.run_plan(self.backend)["phase"], "blocked")
        self.backend.transfer.assert_not_called()

    def test_command_never_targets_a_container_or_uses_noverify(self):
        args = c.asr_command(PLAN)
        self.assertEqual(args[args.index("--target")+1], "/dev/"+DST.node)
        self.assertIn("--useReplication", args)
        self.assertNotIn("--noverify", args)
        with self.assertRaises(c.Blocked):
            c.asr_command(dataclasses.replace(PLAN, target=dataclasses.replace(DST, node=DST.whole)))

    def test_real_hardware_interlocked_even_with_valid_phrase(self):
        b = c.MacBackend()
        b.prepare = Mock(return_value=PLAN)
        b.revalidate = Mock()
        self.job.execute(b, c.APFS, SRC.mount, DST.mount)
        self.assertTrue(self.send[-1]["hold"])
        self.assertIsNone(self.send[-1]["confirmation"])
        self.assertEqual(self.run_plan(b)["phase"], "blocked")
        self.assertNotIn("plan", self.send[-1])
        b.prepare.assert_called_once()
        with self.assertRaises(c.Blocked):
            b.replicate(PLAN, SRC.mount, DST.mount, self.job)
        self.apple.assert_not_called()

    def test_completed_replication_invalid_object_map(self):
        self.apple.return_value = 8
        report = self.run_plan(self.backend)
        self.assertEqual(report["copyExit"], 0)
        self.assertEqual(report["phase"], "filesystem-failed")
        self.assertEqual(report["integrityExit"], 8)
        self.assertEqual(report["checked"], 0)
        self.assertEqual(report["verifiedFiles"], 0)
        self.assertIn("-n", self.apple.call_args.args[0])
        self.backend.readback.assert_not_called()

    def test_source_mutation_after_full_destination_readback(self):
        self.backend.recheck_source.return_value = dataclasses.replace(PROOF, digest="new")
        result = self.run_plan(self.backend)
        self.assertTrue(result["digestMatched"])
        self.assertFalse(result["sourceStable"])
        self.assertEqual(result["verifiedFiles"], 0)
        self.assertEqual(result["phase"], "unverified")

    def test_comparison_mismatch_despite_equal_counts(self):
        self.backend.readback.return_value = dataclasses.replace(PROOF, digest="mismatch")
        report = self.run_plan(self.backend)
        self.assertEqual(report["phase"], "unverified")
        self.assertFalse(report["digestMatched"])

    def test_user_stop_preserves_partial_and_no_verify(self):
        def transfer(plan, source, target, job):
            job.progress(copied=10)
            job.stop()
            job.check()
        self.backend.transfer.side_effect = transfer
        report = self.run_plan(self.backend)
        self.assertEqual(report["phase"], "stopped")
        self.assertEqual(report["copied"], 10)
        self.backend.after_copy.assert_not_called()

    def test_23_and_100_percent_are_not_evidence(self):
        self.backend.transfer.return_value = 23
        report = self.run_plan(self.backend)
        self.assertEqual(report["phase"], "copy-incomplete")
        self.backend.readback.assert_not_called()
        record = dict(mode=c.TREE, progress=100, files=7988, checked=0, copyExit=23, compareExit=23,
                      truncated=True, staleHandle=True)
        self.assertEqual(c.result_state(record), "copy-incomplete")
        self.assertEqual(c.result_state(dict(record, operatorStopped=True)), "copy-incomplete")
        self.assertEqual(c.result_state(dict(record, copyExit=0)), "comparison-failed")
        self.assertEqual(c.result_state(dict(record, copyExit=0, compareExit=0)), "unverified")

    def test_stale_source_handle_is_not_a_stop_or_a_zero_file_match(self):
        self.backend.readback.side_effect = OSError(errno.ESTALE, "private filename")
        result = self.run_plan(self.backend)
        self.assertEqual((result["checked"],result["phase"]), (0, "comparison-failed"))
        self.assertNotIn("private filename", str(result))

    def test_all_independent_gates_required(self):
        report = self.run_plan(self.backend)
        self.assertEqual(report["phase"], "volume-content-matched")
        self.assertEqual(report["verifiedFiles"], 7177)
        phases = [r["phase"] for r in self.send]
        self.assertEqual(phases, ["preflight", "copy", "integrity", "compare", "recheck",
                                   "volume-content-matched"])
        for key, val in (("sourceStable", False), ("digestMatched", False), ("checked", 0),
                         ("truncated", True), ("integrity", "unchecked"), ("dependencies", None)):
            self.assertEqual(c.result_state(dict(report, **{key:val})), "unverified")
        self.assertEqual(c.result_state(dict(report, dependencies=1)), "content-matched-review-links")
        self.assertEqual(c.result_state(dict(report, dependencies=1, integrity="unchecked")), "unverified")
        self.assertEqual(c.result_state(dict(report, staleHandle=True)), "unverified")

    def test_identity_changed_during_preview(self):
        self.backend.revalidate.side_effect = c.Blocked("Changed identity")
        self.job.execute(self.backend, c.APFS, SRC.mount, DST.mount)
        self.assertEqual(self.send[-1]["phase"], "blocked")
        self.assertNotIn("confirmation", self.send[-1])
        self.backend.transfer.assert_not_called()

    def test_stop_during_readback_is_not_success(self):
        def readback(*args):
            self.job.stop()
            return PROOF
        self.backend.readback.side_effect = readback
        report = self.run_plan(self.backend)
        self.assertEqual(report["phase"], "stopped")
        self.assertEqual(report["copyExit"], 0)
        self.assertEqual(report["verifiedFiles"], 0)
        self.backend.recheck_source.assert_not_called()

    def test_controller_loss_before_transfer_is_not_an_operator_stop(self):
        self.job.parent = 123
        with patch.object(c.os, "getppid", side_effect=(123, 123, 1)):
            report = self.run_plan(self.backend)
        self.assertEqual(report["phase"], "blocked")
        self.assertNotIn("operatorStopped", report)
        self.backend.transfer.assert_not_called()


class MemoryFD:
    """Only fake inode maps, including hidden paths. Never open a backing file."""
    path = os.path
    fsencode = staticmethod(os.fsencode)
    strerror = staticmethod(os.strerror)
    O_NONBLOCK = os.O_NONBLOCK

    def __init__(self):
        self.nodes = {}
        self.files = {}
        self.nextfd = 10
        for name in ("O_RDONLY", "O_CLOEXEC", "O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_EXCL", "O_CREAT", "O_WRONLY"):
            setattr(self, name, getattr(os, name))
        for path in ("/", "/Volumes", SRC.mount, DST.mount, SRC.mount + "/.hidden"):
            self.add(path, None)
        self.add(SRC.mount + "/.hidden/LICENSE 2", b"nested")
        self.add(SRC.mount + "/.git", b"gitdir: /Volumes/OldName/repo/.git/worktrees/tree")
        self.add(SRC.mount + "/link", "./.hidden/LICENSE 2")
        self.add(SRC.mount + "/.Trashes", None)
        self.add(SRC.mount + "/.Trashes/skipped", b"excluded")

    def add(self, p, data):
        kind = stat.S_IFDIR if data is None else stat.S_IFLNK if isinstance(data, str) else stat.S_IFREG
        self.nodes[p] = [kind | 0o700, len(self.nodes), data]

    def key(self, path, dir_fd):
        return os.path.join(self.files[dir_fd][0], path) if dir_fd is not None else path

    def open(self, name, flags, mode=0, dir_fd=None):
        p = self.key(name, dir_fd)
        if flags & os.O_CREAT:
            assert flags & os.O_EXCL and p.startswith(DST.mount + "/")
            if p in self.nodes:
                raise FileExistsError()
            self.add(p, b"")
        assert flags & os.O_NOFOLLOW or name == "/"
        assert p in self.nodes
        self.nextfd += 1
        self.files[self.nextfd] = [p, 0]
        return self.nextfd

    def close(self, fd):
        del self.files[fd]

    def stat(self, name, dir_fd=None, follow_symlinks=False):
        assert not follow_symlinks
        p = self.key(name, dir_fd)
        mode, inode, data = self.nodes[p]
        return SimpleNamespace(st_mode=mode, st_ino=inode, st_dev=102 if p.startswith(DST.mount) else 101,
                               st_mtime_ns=1, st_ctime_ns=1, st_nlink=1, st_size=len(data or b""))

    def fstat(self, fd):
        return self.stat(self.files[fd][0])

    def listdir(self, fd):
        return [os.path.basename(p) for p in self.nodes if os.path.dirname(p) == self.files[fd][0] and p != "/"]

    def mkdir(self, name, mode, dir_fd):
        p = self.key(name, dir_fd)
        assert p.startswith(DST.mount + "/")
        if p in self.nodes:
            raise FileExistsError()
        self.add(p, None)

    def read(self, fd, n):
        path, pos = self.files[fd]
        out = self.nodes[path][2][pos:pos + n]
        self.files[fd][1] += len(out)
        return out

    def write(self, fd, data):
        path = self.files[fd][0]
        assert path.startswith(DST.mount + "/")
        n = min(len(data), 3)  # require partial write handling
        self.nodes[path][2] += bytes(data[:n])
        return n

    def symlink(self, value, name, dir_fd):
        path = self.key(name, dir_fd)
        assert path.startswith(DST.mount + "/") and path not in self.nodes
        self.add(path, value)

    def readlink(self, name, dir_fd):
        return self.nodes[self.key(name, dir_fd)][2]

    def fsync(self, fd):
        assert self.files[fd][0].startswith(DST.mount + "/")


class FileClone(Synthetic):
    def setUp(self):
        super().setUp()
        self.fs = MemoryFD()
        self.backend = c.MacBackend()
        self.backend.inventory = Mock(side_effect=self.inventory)
        for attr, value in (("os", self.fs), ("mac_metadata", lambda fd: []),
                           ("copy_metadata", lambda src, dst: None), ("check_path", self.fs.stat)):
            p = patch.object(c, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.plan = self.backend.prepare(c.TREE, SRC.mount, DST.mount, self.job)

    def inventory(self, path):
        st = self.fs.stat(path)
        return (SRC if st.st_dev == 101 else DST), st.st_ino

    def test_exclusive_clone_and_independent_readback(self):
        orig = {k: v[2] for k, v in self.fs.nodes.items()}
        r = self.run_plan(self.backend, self.plan)
        self.assertEqual(r["phase"], "content-matched-review-links", r)
        self.assertEqual(r["integrity"], "unchecked")
        self.assertTrue(r["digestMatched"] and r["sourceStable"])
        self.assertEqual((r["files"], r["copied"], r["checked"]), (2, 2, 2))
        self.assertEqual(r["verifiedFiles"], 2)
        self.assertEqual(r["excluded"], (".Trashes",))
        out = DST.mount + "/" + r["output"]
        self.assertEqual(self.fs.nodes[out + "/.hidden/LICENSE 2"][2], b"nested")
        self.assertEqual(self.fs.nodes[out + "/link"][2], "./.hidden/LICENSE 2")
        self.assertFalse(out + "/.Trashes" in self.fs.nodes)
        self.assertTrue(all(self.fs.nodes[k][2] == v for k, v in orig.items()))
        self.assertFalse(self.fs.files)

    def test_existing_partial_never_reused_or_overwritten(self):
        self.fs.add(DST.mount + "/partial", b"keep")
        self.assertEqual(self.run_plan(self.backend, self.plan)["phase"], "blocked")
        self.assertEqual(self.fs.nodes[DST.mount + "/partial"][2], b"keep")
        self.assertEqual(sum(k.startswith(DST.mount + "/") for k in self.fs.nodes), 1)

    def test_changed_source_invalidates_confirmation(self):
        self.fs.nodes[SRC.mount + "/.hidden/LICENSE 2"][2] = b"change"
        self.assertEqual(self.run_plan(self.backend, self.plan)["phase"], "blocked")
        self.assertFalse(any(k.startswith(DST.mount + "/") for k in self.fs.nodes))

    def test_metadata_failure_keeps_partial(self):
        with patch.object(c, "copy_metadata", side_effect=c.Blocked("metadata denied")):
            r = self.run_plan(self.backend, self.plan)
        self.assertEqual(r["phase"], "copy-incomplete")
        self.assertIn(DST.mount + "/" + r["output"], self.fs.nodes)
        self.assertEqual(r["checked"], 0)
        self.assertFalse(self.fs.files)

    def test_compare_is_read_only_and_scope_locked(self):
        r = self.run_plan(self.backend, self.plan)
        out = DST.mount + "/" + r["output"]
        binding = c.scope_identity(self.backend, SRC.mount, out)
        rpc = c.Connector((SRC.mount, out, binding))
        with patch.object(c, "MacBackend", return_value=self.backend):
            self.assertTrue(rpc.call("csa_clone_compare", {})["contentMatched"])
            self.fs.nodes[out + "/.hidden/LICENSE 2"][2] = b"change"
            self.assertFalse(rpc.call("csa_clone_compare", {})["contentMatched"])
            self.fs.nodes[out][1] += 1
            with self.assertRaises(c.Blocked):
                rpc.call("csa_clone_compare", {})

    def test_zero_files_and_special_files(self):
        for n in ("/.git", "/.hidden/LICENSE 2"):
            del self.fs.nodes[SRC.mount + n]
        self.assertEqual(self.run_plan(self.backend, self.plan)["phase"], "blocked")
        self.fs.add(SRC.mount + "/pipe", b"")
        self.fs.nodes[SRC.mount + "/pipe"][0] = stat.S_IFIFO
        self.assertEqual(self.run_plan(self.backend, self.plan)["phase"], "blocked")

    def test_linked_worktrees_and_alternate_storage(self):
        for name in (".git", "x/.git", "x/.git/commondir", "x/.git/worktrees/a/gitdir", ".git/objects/info/alternates"):
            self.assertTrue(c.dependency(name, b""))
        self.assertTrue(c.dependency(".git/config", b"[core]\nworktree = /Volumes/Old/foo"))
        self.assertFalse(c.dependency("normal.txt", b""))


class Protocol(Synthetic):
    def rpc(self, method, params=None, id=1):
        value = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if id is not None:
            value["id"] = id
        return value

    def test_stdio_lifecycle_and_minimal_scope(self):
        msgs = [self.rpc("tools/list"), self.rpc("initialize", {"protocolVersion": "2025-06-18"}),
                self.rpc("notifications/initialized", id=None), self.rpc("tools/list"),
                self.rpc("tools/call", {"name": "csa_clone_assess", "arguments": {"integrity": "failed"}}),
                self.rpc("tools/call", {"name": "csa_clone_preview"}),
                self.rpc("tools/call", {"name": "csa_clone_start"}),
                self.rpc("tools/call", {"name": "csa_clone_assess", "arguments": {"checked": True}}),
                self.rpc("tools/call", {"name": "csa_app_info", "arguments": {"source": "/private"}})]
        c.serve(c.Connector(), io.BytesIO(("\n".join(map(json.dumps, msgs)) + "\n").encode()), self.send.append)
        self.assertEqual(len(self.send), len(msgs) - 1)
        self.assertIn("error", self.send[0])
        self.assertEqual(self.send[1]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual([x["name"] for x in self.send[2]["result"]["tools"]], ["csa_app_info", "csa_clone_assess"])
        self.assertIn("filesystem-failed", str(self.send[3]))
        self.assertTrue(all(m["result"]["isError"] for m in self.send[4:]))
        self.assertNotIn("/private", str(self.send))

    def test_malformed_input_limit_and_recovery(self):
        lines = b"{" + b"a" * 70000 + b"\n{\n" + json.dumps(self.rpc("ping")).encode() + b"\n"
        c.serve(c.Connector(), io.BytesIO(lines), self.send.append)
        self.assertEqual([m["error"]["code"] for m in self.send[:2]], [-32600, -32700])
        self.assertEqual(self.send[-1]["result"], {})

    def test_evidence_supplied_does_not_imply_authority_to_clean_up(self):
        engine = c.Connector()
        evidence = dict(mode="files", files=7177, checked=7177, dependencies=1,
                        copyExit=0, compareExit=0, truncated=False, digestMatched=True, sourceStable=True)
        result = engine.call("csa_clone_assess", evidence)
        self.assertEqual(result["outcome"], "content-matched-review-links")
        self.assertFalse(result["cleanupAllowed"])
        for bad in (dict(staleHandle=True), dict(checked=0), dict(truncated=True), dict(sourceStable=False)):
            output = engine.call("csa_clone_assess", dict(evidence, **bad))
            self.assertEqual(output["outcome"], "unverified")
        with self.assertRaises(c.Blocked):
            engine.call("csa_clone_assess", dict(evidence, cleanupAllowed=True))

    def test_no_arbitrary_tools_or_paths_even_when_scoped(self):
        connector = c.Connector(("one", "two", "binding"))
        for t in connector.tools:
            self.assertTrue(t["annotations"]["readOnlyHint"])
            with self.assertRaises(c.Blocked):
                connector.call(t["name"], {"target": "elsewhere"})
        self.assertEqual(len(connector.tools), 4)
        for name in ("shell", "erase", "clone", "csa_clone_start", "repair", "mount"):
            with self.assertRaises(c.Blocked):
                connector.call(name, {})

    def test_codex_session_config_only(self):
        cmd = c.codex_command(["/Volumes/Disk with spaces", '/Volumes/X"q'])
        self.assertEqual(cmd[:2], ["codex", "-c"])
        self.assertNotIn("add", cmd)
        args = json.loads(cmd[4].split("=", 1)[1])
        self.assertIn("--mcp", args)
        self.assertNotIn("--native", args)
        self.assertEqual(args[-1], '/Volumes/X"q')


if __name__ == "__main__":
    unittest.main(verbosity=2)
