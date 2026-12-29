"""macOS build path inspection and separate, write-capable staging operations.

Inspection only: directory, pin, bound, check_prefix and review. CLI commands
check, prefix, pin and match only inspect. A missing prefix is not approval.
Writes: CLI ensure calls create_directories (mkdir), reserve creates a new
directory and promote renames an app. There are no mount or repair operations.

A descriptor keeps referring to the opened object even as it moves. Checking
again can detect a lasting change after a write. It cannot prevent relocation,
detect every move away and back, constrain a later reopen or undo a write.
"""
import ctypes
import hashlib
import os
import stat
import sys
import uuid
from contextlib import contextmanager


class Unsafe(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise Unsafe(reason)


def parts(path):
    require(type(path) is str and path.startswith("/") and len(path) <= 4096 and
           not any(ord(c) < 32 or ord(c) == 127 for c in path), "Expected an absolute path.")
    names = path.split("/")[1:]
    require(len(names) <= 128 and all(name not in ("", ".", "..") for name in names),
           "Root, empty and dot components are not valid workspace paths.")
    return names


def beneath(root, path):
    prefix, target = parts(root), parts(path)
    require(target[:len(prefix)] == prefix and len(target) > len(prefix),
           "The path must be strictly inside the reviewed workspace.")


def identity(st):
    return st.st_dev, st.st_ino


FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@contextmanager
def directory(path, *, anchor=None):
    """Read only. Never create a missing ancestor, even for an empty tree."""
    names = parts(path)
    if anchor is not None:
        beneath(anchor, path)
    depth = len(parts(anchor)) if anchor else None
    fd = os.open("/", FLAGS)
    try:
        key = hashlib.sha256(os.fsencode(path))
        parent_device = None
        for i, name in enumerate(names, 1):
            child = os.open(name, FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            st = os.fstat(fd)
            require(stat.S_ISDIR(st.st_mode), "Non-directory in workspace path.")
            if i == depth:
                parent_device = st.st_dev
            if parent_device is not None:
                require(st.st_dev == parent_device, "Nested filesystem in reviewed workspace.")
            key.update(("/%d:%d" % identity(st)).encode("ascii"))
        yield fd, key.hexdigest()
    finally:
        os.close(fd)


def pin(path, *, anchor=None):
    with directory(path, anchor=anchor) as (_, fingerprint):
        return fingerprint


def check_prefix(path):
    """Read every existing component and stop at the first missing one."""
    try:
        pin(path)
    except FileNotFoundError:
        return


def refuse_review_writes():
    require("CSA_IEM_REVIEW_ROOT" not in os.environ and "CSA_IEM_REVIEW_IDENTITY" not in os.environ,
           "Review only. Native child-process write containment is unvalidated.")


def create_directories(path):
    """WRITE. For ordinary development only. Never part of a review."""
    refuse_review_writes()
    names = parts(path)
    fd = os.open("/", FLAGS)
    try:
        for name in names:
            try:
                child = os.open(name, FLAGS, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(name, 0o700, dir_fd=fd)
                child = os.open(name, FLAGS, dir_fd=fd)
                st = os.fstat(child)
                if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
                    os.close(child)
                    raise Unsafe("Unexpected directory after creation.")
            os.close(fd)
            fd = child
        with directory(path) as (current, _):
            require(identity(os.fstat(current)) == identity(os.fstat(fd)), "Created directory moved.")
    finally:
        os.close(fd)


@contextmanager
def bound(path, expected):
    with directory(path) as (fd, observed):
        require(observed == expected, "Path identity changed. Keep all prior results.")
        yield fd
        require(pin(path) == expected, "Parent changed during operation. Inspect both locations.")


def reserve(parent, expected, prefix):
    """WRITE. Create one exclusive directory and retain it on uncertainty."""
    refuse_review_writes()
    require(prefix in ("stage", "pending", "build", "install", "rebuild", "work", "release"),
           "Invalid workspace purpose.")
    leaf = ".csa-iem-" + prefix + "-" + uuid.uuid4().hex
    with bound(parent, expected) as fd:
        os.mkdir(leaf, 0o700, dir_fd=fd)
        with opened_child(fd, leaf) as child:
            original = os.fstat(child)
            require(original.st_uid == os.geteuid() and stat.S_IMODE(original.st_mode) == 0o700
                   and original.st_dev == os.fstat(fd).st_dev and not os.listdir(child),
                   "Unexpected private staging directory.")
            with directory(parent + "/" + leaf) as (current, _):
                require(identity(original) == identity(os.fstat(current)), "Staging entry changed.")
    return parent + "/" + leaf


@contextmanager
def opened_child(parent, name):
    require(len(parts("/" + name)) == 1, "Expected one directory name.")
    fd = os.open(name, FLAGS, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def rename_exclusive(src, dst, name):
    # Darwin sys/stdio.h RENAME_EXCL. No replacement or cross-device fallback.
    refuse_review_writes()
    require(sys.platform == "darwin", "Exclusive promotion requires Darwin.")
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    raw = os.fsencode(name)
    if rename(src, raw, dst, raw, 0x00000004) != 0:
        raise OSError(ctypes.get_errno(), "Exclusive promotion failed")


def promote(stage, stage_key, output, output_key, app_key):
    """WRITE. Move the reviewed app using pinned parents, never path-based mv or merge."""
    refuse_review_writes()
    name = "CSA-iEM.app"
    require(os.path.dirname(stage) == output, "Stage must be an immediate child of output.")
    with bound(output, output_key) as dst, bound(stage, stage_key) as src:
        with opened_child(src, name) as app:
            original = identity(os.fstat(app))
            require(original[0] == os.fstat(dst).st_dev == os.fstat(src).st_dev,
                   "Cannot promote across volumes.")
            require(pin(stage + "/" + name) == app_key and pin(output) == output_key and
                   pin(stage) == stage_key, "Reviewed bundle or output changed.")
            rename_exclusive(src, dst, name)
            with opened_child(dst, name) as published:
                require(identity(os.fstat(published)) == original, "Promoted bundle changed.")


# Review isolation is explicit. No inferred approval from a mount name, path
# prefix, environment value, existing directory or successful local preflight.
REVIEW_PATHS = (
    "HOME", "CFFIXED_USER_HOME", "TMPDIR", "TMP", "TEMP", "XDG_CACHE_HOME",
    "CLANG_MODULE_CACHE_PATH", "SWIFT_MODULECACHE_PATH", "SWIFTPM_MODULECACHE_OVERRIDE",
    "CSA_IEM_SCRATCH_PATH", "CSA_IEM_GUI_BUILD_DIR", "CSA_IEM_DIST_DIR",
    "CSA_IEM_INSTALL_ROOT", "CSA_IEM_BIN_DIR", "CSA_IEM_APP_INSTALL_DIR", "CSA_IEM_NPM_PREFIX",
)


def review(root, expected, env, explicit):
    require(expected and pin(root) == expected, "The approved workspace identity is missing or changed.")
    paths = [env.get(name, "") for name in REVIEW_PATHS] + list(explicit)
    keys = {}
    for path in paths:
        beneath(root, path)
        keys[path] = pin(path, anchor=root)
    unique = [env[name] for name in REVIEW_PATHS if name.startswith("CSA_IEM_")]
    for left in unique:
        require(sum(os.path.commonpath((left, other)) == left for other in unique) == 1,
               "Build, install and output directories must be disjoint.")
    require(expected == pin(root) and all(pin(path, anchor=root) == key for path, key in keys.items()),
           "Workspace changed during review.")
    return keys


def check_entry(env, paths):
    if "CSA_IEM_REVIEW_ROOT" in env or "CSA_IEM_REVIEW_IDENTITY" in env:
        # Do not create even a temporary folder in the reviewed lane. Native
        # tools reopen paths by name. A preflight cannot constrain those writes.
        review(env.get("CSA_IEM_REVIEW_ROOT", ""), env.get("CSA_IEM_REVIEW_IDENTITY"), env, paths)
        raise Unsafe("Review only. Native child-process write containment is unvalidated.")


def main(args):
    require(args, "Missing path operation.")
    op, paths = args[0], args[1:]
    check_entry(os.environ, paths if op in ("check", "prefix", "ensure") else [])
    if op == "check" and paths:
        for path in paths:
            pin(path)
    elif op == "prefix" and paths:
        for path in paths:
            check_prefix(path)
    elif op == "ensure" and paths:
        for path in paths:
            create_directories(path)
    elif op == "pin" and len(paths) == 1:
        print(pin(paths[0]))
    elif op == "reserve" and len(paths) == 3:
        print(reserve(*paths))
    elif op == "match" and len(paths) == 2:
        require(pin(paths[0]) == paths[1], "Directory identity changed.")
    elif op == "promote" and len(paths) == 5:
        promote(*paths)
    else:
        raise Unsafe("Invalid path operation.")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, Unsafe, AttributeError) as exc:
        reason = str(exc) if isinstance(exc, Unsafe) else "Unsafe or unavailable path or operation."
        sys.exit("Blocked. " + reason + " Preserve existing outputs and staged data.")
