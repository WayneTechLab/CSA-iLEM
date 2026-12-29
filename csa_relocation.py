"""Codex relocation rehearsal. Only synthetic in-memory namespaces exist here.

No filesystem adapter, environment discovery, subprocess, SQLite connection,
authentication, persistent mapping or cutover command. A plan binds one
scenario to the modeled inputs, never authorizes an operation on storage.
"""
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
import json
import posixpath
import re
import sys
import unicodedata


PROJECTS = "/fixture/original/Projects"
HOME = "/fixture/original/Codex"
SQLITE = "/fixture/separate/Database"
FRESH = "/fixture/candidate"
SCOPES = {"projects": (PROJECTS,), "home": (HOME,), "both": (PROJECTS, HOME)}
COMMON = ("complete", "stopped", "partial", "capacity", "replaced", "stale", "changed", "mismatch", "damaged",
          "unknown-settings", "relative-unknown", "state-overlap")
GIT = ("external", "renamed", "backlink", "alternates", "collision")
STATE = ("writer", "wal", "index", "missing", "unknown", "separate", "relative", "separate-wal")
# Synthetic, deliberately small schema. Never infer a real Codex database
# format or parse credentials, conversation bodies or local configuration.
SESSION = "sessions/2026/01/01/rollout-one.jsonl"
ARCHIVED = "archived_sessions/rollout-two.jsonl"
INDEX = "session_index.jsonl"
HISTORY = "history.jsonl"
DATABASE = "state_5.sqlite"
REGISTRY = ".codex-global-state.json"
ADMIN = "main/.git/worktrees/review"
GITFILE = "review/.git"


class Refused(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf8")


def digest(data):
    return sha256(data).hexdigest()


def inventory(files):
    return {name: (len(data), digest(data)) for name, data in sorted(files.items())}


def within(path, root):
    return path == root or path.startswith(root + "/")


@dataclass(frozen=True)
class StateLocations:
    """Synthetic launcher evidence. Missing evidence is distinct from a verified unset option."""
    known: bool = False
    sqlite_home: str = None
    environment: str = None
    cwd: str = None

    def roots(self):
        def absolute(value):
            require(type(value) is str and value.startswith("/") and value.strip() == value and
                    len(value.encode()) <= 4096 and not any(ord(c) < 32 for c in value) and
                    all(part not in ("", ".", "..") for part in value[1:].split("/")),
                    "Unresolved Codex state root. Preserve the source.")
            return value
        require(self.known is True, "Effective sqlite_home settings unavailable. Hold retirement and cleanup.")
        if self.sqlite_home is not None:
            # Configuration paths must already be resolved by the owning launcher.
            root = absolute(self.sqlite_home)
        elif self.environment is not None:
            value = self.environment
            require(type(value) is str and value and value.strip() == value and not value.startswith("~"),
                    "Invalid SQLite environment hint.")
            if not value.startswith("/"):
                require(self.cwd is not None, "Relative SQLite location needs the Codex launch directory.")
                value = absolute(self.cwd) + "/" + value
            root = absolute(value)
        else:
            root = HOME
        return (HOME,) if root == HOME else (HOME, root)

    def check_project(self, path):
        for root in self.roots():
            require(not (within(path, root) or within(root, path)),
                    "Project or candidate overlaps protected Codex state. Preserve both roots.")


def project_path(path, before, after):
    """Project a component prefix only. A historical record stays immutable."""
    require(type(path) is str and path.startswith("/") and
            all(part not in ("", ".", "..") for part in path[1:].split("/")) and
            not any(ord(c) < 32 for c in path), "Ambiguous path in project mapping.")
    return after + path[len(before):] if within(path, before) else path


def preflight_names(files):
    seen = set()
    for name, data in files.items():
        require(type(name) is str and type(data) is bytes and len(name) <= 512 and
                all(part not in ("", ".", "..") for part in name.split("/")) and
                not any(ord(c) < 32 for c in name), "Invalid or unsupported fixture entry.")
        key = unicodedata.normalize("NFD", name).casefold()
        require(key not in seen, "Names collide on a case-insensitive or normalizing destination.")
        seen.add(key)
    for name in seen:
        parts = name.split("/")
        require(all("/".join(parts[:i]) not in seen for i in range(1, len(parts))),
                "File and folder collide in the destination.")


def git_links(files, root):
    """Check both directions and common storage for the paired synthetic checkout."""
    pointer = files.get(GITFILE, b"")
    require(pointer.startswith(b"gitdir: ") and pointer.endswith(b"\n") and pointer.count(b"\n") == 1,
            "Missing or malformed linked checkout pointer.")
    location = pointer[8:-1].decode("utf8")
    require(within(location, root), "Git administration is outside the selected projects or uses an old volume name.")
    require(location == root + "/" + ADMIN and files.get(ADMIN + "/HEAD"),
            "Linked Git administration is missing or mismatched.")
    require(files.get(ADMIN + "/gitdir") == (root + "/" + GITFILE + "\n").encode(),
            "Git backlink is stale. Keep both the checkout and its owner.")
    common = files.get(ADMIN + "/commondir", b"").decode("utf8")
    require(common == "../..\n" and posixpath.normpath(posixpath.join(ADMIN, common.rstrip())) == "main/.git"
            and files.get("main/.git/HEAD") and files.get("main/.git/objects/fixture"),
            "Common Git storage is missing or outside the selected group.")
    require(not any(name.endswith(("/objects/info/alternates", "/objects/info/http-alternates"))
                    or (name.endswith("/config") and b"worktree" in data.lower())
                    for name, data in files.items()), "External Git storage or worktree configuration needs review.")
    require({k for k in files if k.endswith("/.git")} == {GITFILE} and
            all(k.startswith(ADMIN + "/") for k in files if "/.git/worktrees/" in k),
            "Additional worktree pointers need separate review.")


def history_links(files, new_projects, separate=None):
    """Model an independent index lookup without rewriting JSONL or opaque database bytes."""
    if separate is not None:
        require(DATABASE not in files and set(separate) == {DATABASE},
                "Separate SQLite root is ambiguous or has sidecars. Preserve the entire set.")
        files = {**files, **separate}
    if any(path.endswith(("-wal", "-shm", "-journal")) for path in files):
        raise Refused("Database sidecars need a consistent offline snapshot. Preserve the entire set.")
    require(set(files) == {SESSION, ARCHIVED, INDEX, HISTORY, DATABASE, REGISTRY},
            "Missing or unclassified Codex state. Preserve the home and review the inventory.")
    require(files[DATABASE] == b"synthetic closed database", "Closed database fixture is missing or changed.")
    records = [json.loads(files[p]) for p in (SESSION, ARCHIVED)]
    require(all(row["type"] == "session_meta" for row in records), "Session metadata is invalid.")
    entries = {row["payload"]["id"]: row["payload"]["cwd"] for row in records}
    index = [json.loads(line)["id"] for line in files[INDEX].splitlines()]
    history = [json.loads(line)["session_id"] for line in files[HISTORY].splitlines()]
    require(len(entries) == len(records) == len(index) and set(entries) == set(index) and
            history and set(history) <= set(entries), "Session index or history does not resolve uniquely.")
    registry = json.loads(files[REGISTRY])
    projects = registry["local-projects"]
    selected = registry["selected-project"]["projectId"]
    require(selected in projects and set(projects) == {"main", "review"} and
            all(value["rootPaths"] == [PROJECTS + "/" + key] for key, value in projects.items()),
            "Selected project or desktop folder links are stale.")
    roots = [project_path(p["rootPaths"][0], PROJECTS, new_projects) for p in projects.values()]
    mapped = {key: project_path(cwd, PROJECTS, new_projects) for key, cwd in entries.items()}
    require(all(sum(within(path, root) for root in roots) == 1 for path in mapped.values()),
            "A historical working folder cannot be mapped to exactly one project.")
    return mapped, len(history)


@dataclass
class Sample:
    scope: str
    scenario: str
    source: dict
    destination: dict = field(default_factory=dict)
    source_id: str = "synthetic-A"
    target_id: str = "synthetic-B"
    free: int = 2**30
    offline: bool = True
    encrypted: bool = True
    locations: StateLocations = field(default_factory=StateLocations)

    @property
    def roots(self):
        roots = SCOPES[self.scope]
        return roots + self.locations.roots()[1:] if HOME in roots else roots

    def snapshot(self):
        return digest(encode([1, self.scope, self.scenario, self.source_id, self.target_id,
                              self.free, self.offline, self.encrypted, asdict(self.locations),
                              {k: inventory(v) for k, v in self.source.items()}]))


def fixture(scope, scenario):
    require(scope in SCOPES and (scenario in COMMON or (scenario in GIT and PROJECTS in SCOPES[scope])
            or (scenario in STATE and HOME in SCOPES[scope])), "Unsupported rehearsal selection.")
    projects = {
        "main/.git/HEAD": b"ref: refs/heads/main\n", "main/.git/objects/fixture": b"object",
        "main/.git/refs/heads/main": b"a" * 40 + b"\n",
        "main/src/example": b"tracked", "review/.hidden": b"local only",
        "review/node_modules/sample/LICENSE 2": b"nested",
        GITFILE: ("gitdir: " + PROJECTS + "/" + ADMIN + "\n").encode(),
        ADMIN + "/HEAD": b"b" * 40 + b"\n", ADMIN + "/commondir": b"../..\n",
        ADMIN + "/gitdir": (PROJECTS + "/" + GITFILE + "\n").encode(),
    }
    if scenario in ("external", "renamed"):
        old = "/fixture/" + ("other" if scenario == "external" else "previous-name")
        projects[GITFILE] = projects[GITFILE].replace(b"/fixture/original", old.encode())
    if scenario == "backlink":
        projects[ADMIN + "/gitdir"] = b"/fixture/previous-name/Projects/review/.git\n"
    if scenario == "alternates":
        projects["main/.git/objects/info/alternates"] = b"/fixture/other/objects\n"
    if scenario == "collision":
        projects["review/.HIDDEN"] = b"different"

    def session(key, subpath):
        return encode({"type": "session_meta", "payload": {"id": key, "cwd": PROJECTS + subpath}}) + b"\n"

    home = {
        SESSION: session("one", "/main/src"), ARCHIVED: session("two", "/review"),
        INDEX: b'{"id":"one"}\n{"id":"two"}\n', HISTORY: b'{"session_id":"one"}\n{"session_id":"two"}\n',
        DATABASE: b"synthetic closed database",
        REGISTRY: encode({"local-projects": {k: {"rootPaths": [PROJECTS + "/" + k]} for k in ("main", "review")},
                          "selected-project": {"projectId": "review"}}),
    }
    if scenario == "wal":
        home[DATABASE + "-wal"] = b"pending transactions"
    if scenario == "index":
        home[INDEX] = b'{"id":"one"}\n{"id":"one"}\n'
    if scenario == "missing":
        del home[ARCHIVED]
    if scenario == "unknown":
        home["unclassified"] = b""
    trees = {PROJECTS: projects, HOME: home}
    sample = Sample(scope, scenario, {k: trees[k] for k in SCOPES[scope]})
    sample.locations = StateLocations(known=True)
    if scenario in ("separate", "relative", "separate-wal"):
        # The override takes precedence over an intentionally conflicting hint.
        sample.locations = (StateLocations(True, environment="Database", cwd="/fixture/separate")
                            if scenario == "relative" else StateLocations(True, SQLITE, PROJECTS))
        sample.source[SQLITE] = {DATABASE: home.pop(DATABASE)}
        if scenario == "separate-wal":
            sample.source[SQLITE][DATABASE + "-wal"] = b"pending"
    elif scenario == "unknown-settings":
        sample.locations = StateLocations(environment=SQLITE)
    elif scenario == "relative-unknown":
        sample.locations = StateLocations(True, environment="Database")
    elif scenario == "state-overlap":
        sample.locations = StateLocations(True, PROJECTS + "/state", SQLITE)
    sample.offline = scenario != "writer"
    if scenario == "partial":
        sample.destination["prior/partial"] = b"retain"
    if scenario == "capacity":
        sample.free = 1
    return sample


def target_name(root, entry):
    return FRESH + "/" + posixpath.basename(root) + "/" + entry


def project_links(staged, sample):
    # A disposable view of the two relocated references. Never change the
    # preserved bytes or claim the copied worktree itself is standalone.
    after = FRESH + "/Projects" if PROJECTS in sample.roots else PROJECTS
    if PROJECTS in sample.roots:
        view = {k: staged[target_name(PROJECTS, k)] for k in sample.source[PROJECTS]}
        git_links(view, PROJECTS)
        for name in (GITFILE, ADMIN + "/gitdir"):
            view[name] = view[name].replace(PROJECTS.encode(), after.encode(), 1)
        git_links(view, after)
    if HOME in sample.roots:
        view = {k: staged[target_name(HOME, k)] for k in sample.source[HOME]}
        separate = None
        if SQLITE in sample.roots:
            separate = {k: staged[target_name(SQLITE, k)] for k in sample.source[SQLITE]}
        mapped, count = history_links(view, after, separate)
        if PROJECTS in sample.roots:
            require(all(any(name.startswith(cwd + "/") for name in staged) for cwd in mapped.values()),
                    "A mapped session folder is absent from the candidate.")
        return mapped, count
    return {}, 0


def run(sample, plan=None):
    result = dict(simulated=True, scope=sample.scope, scenario=sample.scenario,
                  phase="blocked", plan=None, entries=0, staged=0, checked=0, bytes=0,
                  git="out of scope", state="out of scope", sessions=0, history=0,
                  readback="pending", sourceCheck="pending", rollback="not rehearsed",
                  migrationAllowed=False, cleanupAllowed=False, message="")
    try:
        sample.locations.check_project(PROJECTS)
        sample.locations.check_project(FRESH)
        require(set(sample.locations.roots()) <= {HOME, SQLITE}, "Unmodeled SQLite location. Preserve all roots.")
        require(set(sample.source) == set(sample.roots), "Inventory scope changed.")
        require(sample.source_id and sample.target_id and sample.source_id != sample.target_id,
                "Distinct stable source and destination identities are required.")
        require(not sample.destination, "The target contains a partial result. Keep it and select a fresh destination.")
        require(sample.offline, "A writer is active. Quiesce Codex and its database writers before a snapshot.")
        require(sample.encrypted, "An approved encrypted target is required.")
        expected = {}
        for root, files in sample.source.items():
            preflight_names(files)
            expected.update({target_name(root, k): v for k, v in files.items()})
        result.update(entries=len(expected), bytes=sum(map(len, expected.values())))
        require(result["bytes"] + 2**20 <= sample.free, "Insufficient modeled capacity including reserve.")
        if PROJECTS in sample.roots:
            result["git"] = "unresolved"
            git_links(sample.source[PROJECTS], PROJECTS)
            result["git"] = "paired checkout needs two link updates"
        if HOME in sample.roots:
            result["state"] = "unresolved"
            sessions, history = history_links(sample.source[HOME], PROJECTS, sample.source.get(SQLITE))
            result.update(state="separate database fixture reviewed" if SQLITE in sample.roots
                          else "closed fixture and index reviewed", sessions=len(sessions), history=history)

        reviewed = sample.snapshot()
        if plan is None:
            result.update(phase="review", plan=reviewed,
                          message="Keep the originals. Rehearse a separate candidate, readback and rollback in memory.")
            return result
        require(plan == reviewed, "Selection or inventory changed. Review again.")
        before = inventory(expected)
        if sample.scenario == "replaced":
            sample.target_id = "replacement"
        require(sample.snapshot() == reviewed and not sample.destination, "Destination identity changed after review.")
        for name, data in sorted(expected.items()):
            if sample.scenario == "stopped" and result["staged"] == 2:
                result.update(phase="stopped", message="Operator stopped. Partial candidate retained and unverified.")
                return result
            require(name not in sample.destination, "Existing destination entry. Keep both versions.")
            sample.destination[name] = memoryview(data).tobytes()
            result["staged"] += 1

        result["phase"] = "unverified"
        if sample.scenario == "stale":
            result.update(readback="stale handle", message="Exit 23. No independent comparison, even at 100% progress.")
            return result
        if sample.scenario == "mismatch":
            sample.destination[name] = b"!" + data[1:]
        actual = inventory(sample.destination)
        result["checked"] = len(actual)
        result["readback"] = "matched" if actual == before else "mismatch"
        require(actual == before, "Destination contents differ. Preserve both versions.")
        if sample.scenario == "changed":
            # Model a later inventory observation, without mutating the original.
            fresh = dict(sample.source)
            first = sample.roots[0]
            fresh[first] = dict(fresh[first], later=b"concurrent edit")
            current = replace(sample, source=fresh).snapshot()
        else:
            current = sample.snapshot()
        result["sourceCheck"] = "stable" if current == reviewed else "changed"
        require(current == reviewed, "Source or storage identity changed after staging.")
        require(sample.scenario != "damaged", "Destination filesystem check failed. A byte match cannot clear corruption.")

        # Switch only a model of the lookup table. Historical cwd strings,
        # user data, both original trees and staged files remain untouched.
        sessions, count = project_links(sample.destination, sample)
        if PROJECTS in sample.roots:
            result["git"] = "two references resolve in projection only"
        if HOME in sample.roots:
            require(len(sessions) == result["sessions"] and count == result["history"],
                    "Projected session counts changed.")
            result["state"] = ("separate database · " if SQLITE in sample.roots else "") + "session and archive lookups resolved in projection"
        original = {root: root for root in sample.roots}
        active = {root: target_name(root, "").rstrip("/") for root in original}
        require(all(active[k] != k and all(active[k] + "/" + f in sample.destination
                                          for f in sample.source[k]) for k in active),
                "Projected lookup did not resolve the whole selection.")
        active.update(original)
        require(active == original and sample.snapshot() == reviewed and inventory(sample.destination) == before,
                "Rollback evidence incomplete.")
        limit = ("Staged Git links still point to the original." if PROJECTS in sample.roots
                 else "Unmoved project folders are outside this check.")
        result.update(phase="rehearsed", rollback="original lookup restored in memory",
                      message="Simulated checks passed. " + limit + " No real cutover or cleanup.")
    except Refused as exc:
        result["message"] = str(exc)
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
        result["message"] = "Invalid synthetic inventory. Retain originals and all partials."
    return result


def request(args):
    require(len(args) in (2, 3) and all(type(arg) is str and len(arg) <= 64 for arg in args),
            "Expected scope, scenario and optional review fingerprint.")
    if len(args) == 3:
        require(re.fullmatch(r"[a-f0-9]{64}", args[2]), "Invalid rehearsal fingerprint.")
    return run(fixture(*args[:2]), *args[2:])


if __name__ == "__main__":
    try:
        print(encode(request(sys.argv[1:])).decode("ascii"))
    except Refused:
        sys.exit("Only named synthetic relocation scenarios are available.")
