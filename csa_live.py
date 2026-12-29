"""Ephemeral macOS bridge. No socket, files, saved ACL, or caller credentials.

The operator starts the responder as a child of the GUI. Only its private pipes
can supply a response. CFMessagePort cannot identify a caller. Treat *every*
message as anonymous and ask the window to approve that particular reply.
"""
import ctypes as C
import json
import os
import re
import select
import sys
import time


class Unavailable(Exception):
    pass


PREFIX = "com.waynetechlab.csa-iem.mcp."
OPERATIONS = {
    "csa_live_status": (1, "Request current workflow and busy flags from the running Mac window."),
    "csa_live_verification": (2, "Request separate verification outcomes and counts. Requires evidence sharing."),
    "csa_live_inventory": (3, "Count loaded local and Codex projects, bounded snapshots and incidents. Requires counts."),
    "csa_live_coverage": (4, "Match loaded Codex roots against Code and Runtime by exact path. Counts only. Requires counts."),
}
PHASES = {"idle", "preflight", "review", "copy", "integrity", "compare", "recheck", "blocked",
          "stopped", "unverified", "copy-incomplete", "comparison-failed", "filesystem-failed",
          "selected-content-matched", "content-matched-review-links", "volume-content-matched",
          "image-bytes-matched"}
FLAGS = {"running", "stopping", "workspaceBusy"}
MEASURES = {"files", "copied", "checked", "dependencies", "verifiedFiles"}
INVENTORY = {"localProjects", "codexProjects", "splitProjects", "boundedSnapshots", "incidents"}
COVERAGE = {"codexRoots", "matchesCode", "matchesRuntime", "unmatched"}
LIMIT = 2048
LIFETIME = 600
PROMPT = 30


def check(value):
    if not value:
        raise Unavailable()


def address(label):
    check(type(label) is str and re.fullmatch(r"[1-9][0-9]{0,9}\.[1-9][0-9]{0,19}", label))
    return (PREFIX + label).encode("ascii")


def checked_summary(op, value):
    """Apply the same allowlist on both sides, including replies from impostor ports."""
    check(type(value) is dict)
    keys = set(value)
    counts = set()
    if op == 1:
        check(keys == FLAGS | {"workflow", "physicalReplicationAvailable"})
        check(value["workflow"] in ("files", "apfs") and value["physicalReplicationAvailable"] is False)
        check(all(type(value[k]) is bool for k in FLAGS))
    elif op == 2:
        required = {"phase", "integrity", "verifiedFiles", "gitIndependence", "cleanupAllowed"}
        check(required <= keys <= required | MEASURES | {"copyExit", "compareExit", "digestMatched", "sourceStable"})
        check(type(value["phase"]) is str and value["phase"] in PHASES)
        check(value["integrity"] in ("unchecked", "passed", "failed"))
        check(value["gitIndependence"] == "unverified" and value["cleanupAllowed"] is False)
        for key in keys & {"copyExit", "compareExit"}:
            check(type(value[key]) is int and -1 <= value[key] <= 65535)
        for key in keys & {"digestMatched", "sourceStable"}:
            check(type(value[key]) is bool)
        counts = MEASURES & keys
    elif op in (3, 4):
        counts = INVENTORY if op == 3 else COVERAGE
        check(keys == counts)
    else:
        raise Unavailable()
    check(all(type(value[k]) is int and 0 <= value[k] < 2**63 for k in counts))
    return value


def unique_fields(pairs):
    obj = dict(pairs)
    check(len(pairs) == len(obj))
    return obj


def parse(data):
    check(data and len(data) <= LIMIT)
    return json.loads(data, object_pairs_hook=unique_fields)


class Session:
    """No reusable approval. The app can answer only the in-flight request."""
    def __init__(self, ask, *, evidence=False, counts=False, clock=time.monotonic, wall=time.time):
        self.ask = ask
        self.allow = {1}
        if evidence:
            self.allow.add(2)
        if counts:
            self.allow.update((3, 4))
        self.clock, self.wall = clock, wall
        self.end, self.wall_end = clock() + LIFETIME, wall() + LIFETIME
        self.serial = 0
        self.busy = False
        self.closed = False

    def active(self):
        if self.clock() >= self.end or self.wall() >= self.wall_end:
            self.close()
        return not self.closed

    def close(self):
        self.closed = True

    def receive(self, op, size):
        # An empty payload, correct opcode and port name provide NO authorization.
        if (not self.active() or self.busy or type(op) is not int or op not in self.allow
                or type(size) is not int or size != 0):
            return None
        self.busy = True
        self.serial += 1
        request = {"id": self.serial, "op": op}
        limit = min(self.end, self.clock() + PROMPT)
        wall_limit = min(self.wall_end, self.wall() + PROMPT)
        try:
            decision = self.ask(request, max(0, min(limit - self.clock(), wall_limit - self.wall())))
            check(self.active() and self.clock() < limit and self.wall() < wall_limit)
            check(type(decision) is dict and set(decision) == {"id", "op", "approved", "summary"})
            check(type(decision["op"]) is int and decision["op"] == op)
            check(type(decision["id"]) is int and decision["id"] == self.serial)
            check(decision["approved"] is True)
            return json.dumps(checked_summary(op, decision["summary"]), separators=(",", ":")).encode("ascii")
        except (Unavailable, ValueError, RecursionError, TypeError, OSError):
            return None
        finally:
            self.busy = False


class CoreFoundation:
    """Explicit pointer widths and ownership for the macOS Core Foundation C ABI."""
    def __init__(self):
        check(sys.platform == "darwin")
        lib = self.lib = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ptr, number, index, seconds = C.c_void_p, C.c_int32, C.c_long, C.c_double
        self.mode = ptr.in_dll(lib, "kCFRunLoopDefaultMode")

        def bind(name, result, *args):
            fn = getattr(lib, name)
            fn.argtypes, fn.restype = args, result

        bind("CFStringCreateWithCString", ptr, ptr, C.c_char_p, C.c_uint32)
        bind("CFMessagePortCreateRemote", ptr, ptr, ptr)
        bind("CFMessagePortCreateLocal", ptr, ptr, ptr, ptr, ptr, C.POINTER(C.c_ubyte))
        bind("CFMessagePortCreateRunLoopSource", ptr, ptr, ptr, index)
        bind("CFMessagePortSendRequest", number, ptr, number, ptr, seconds, seconds, ptr, C.POINTER(ptr))
        bind("CFMessagePortInvalidate", None, ptr)
        bind("CFMessagePortIsValid", C.c_ubyte, ptr)
        bind("CFRunLoopGetCurrent", ptr)
        bind("CFRunLoopAddSource", None, ptr, ptr, ptr)
        bind("CFRunLoopRunInMode", number, ptr, seconds, C.c_ubyte)
        bind("CFDataCreate", ptr, ptr, C.c_char_p, index)
        bind("CFDataGetBytePtr", ptr, ptr)
        bind("CFDataGetLength", index, ptr)
        bind("CFRelease", None, ptr)

    def port(self, label, callback=None):
        lib = self.lib
        name = lib.CFStringCreateWithCString(None, address(label), 0x08000100)
        check(name)
        try:
            if callback is None:
                port = lib.CFMessagePortCreateRemote(None, name)
            else:
                reused = C.c_ubyte(0)
                port = lib.CFMessagePortCreateLocal(None, name, callback, None, C.byref(reused))
                if reused.value:
                    if port:
                        lib.CFRelease(port)
                    raise Unavailable()
            check(port)
            return port
        finally:
            lib.CFRelease(name)


class LiveClient:
    """Bind once. Never silently reconnect or substitute a standalone result."""
    def __init__(self, label):
        address(label)
        self.cf = CoreFoundation()
        self.port = self.cf.port(label)

    def read(self, op):
        check(type(op) is int and op in (1, 2, 3, 4) and self.port)
        lib = self.cf.lib
        response = C.c_void_p()
        try:
            code = lib.CFMessagePortSendRequest(self.port, op, None, 1, PROMPT + 3,
                                                self.cf.mode, C.byref(response))
            check(code == 0 and response.value)
            size = lib.CFDataGetLength(response)
            check(0 < size <= LIMIT)
            data = lib.CFDataGetBytePtr(response)
            check(data)
            return checked_summary(op, parse(C.string_at(data, size)))
        except (ValueError, RecursionError, TypeError) as exc:
            raise Unavailable() from exc
        finally:
            if response.value:
                lib.CFRelease(response)

    def close(self):
        if self.port:
            self.cf.lib.CFMessagePortInvalidate(self.port)
            self.cf.lib.CFRelease(self.port)
            self.port = None


def run_responder(evidence, counts):
    """Started only by the window. The parent sends approval over its stdin pipe."""
    parent = os.getppid()
    check(parent > 1)
    cf = CoreFoundation()
    lib = cf.lib

    def ask(request, timeout):
        print(json.dumps(request), flush=True)
        if not select.select([0], [], [], timeout)[0]:
            session.close()  # A late decision can never answer a later request.
            return None
        line = sys.stdin.buffer.readline(LIMIT + 1)
        if not line or not line.endswith(b"\n") or os.getppid() != parent:
            session.close()
            return None
        return parse(line)

    session = Session(ask, evidence=evidence, counts=counts)

    @C.CFUNCTYPE(C.c_void_p, C.c_void_p, C.c_int32, C.c_void_p, C.c_void_p)
    def respond(_port, op, data, _context):
        try:
            if os.getppid() != parent:
                session.close()
                return None
            result = session.receive(op, lib.CFDataGetLength(data) if data else 0)
            if result and session.active() and os.getppid() == parent:
                return lib.CFDataCreate(None, result, len(result))  # CF releases the reply.
        except Exception:
            session.close()  # Never let an exception cross the C callback boundary.
        return None

    label = f"{os.getpid()}.{time.monotonic_ns()}"
    port = cf.port(label, respond)
    source = None
    try:
        source = lib.CFMessagePortCreateRunLoopSource(None, port, 0)
        check(source)
        lib.CFRunLoopAddSource(lib.CFRunLoopGetCurrent(), source, cf.mode)
        print(json.dumps({"address": label}), flush=True)
        while session.active() and os.getppid() == parent and lib.CFMessagePortIsValid(port):
            if select.select([0], [], [], 0)[0]:  # EOF or unsolicited reply
                break
            lib.CFRunLoopRunInMode(cf.mode, 0.2, True)
    finally:
        session.close()
        lib.CFMessagePortInvalidate(port)
        if source:
            lib.CFRelease(source)
        lib.CFRelease(port)


if __name__ == "__main__":
    if (len(sys.argv) != 4 or sys.argv[1] != "--app-port" or
            any(x not in ("0", "1") for x in sys.argv[2:]) or sys.stdin.isatty()):
        raise SystemExit("Launch a read session from the CSA-iEM window.")
    try:
        run_responder(sys.argv[2] == "1", sys.argv[3] == "1")
    except (OSError, Unavailable, AttributeError):
        raise SystemExit("Local app session unavailable.")
