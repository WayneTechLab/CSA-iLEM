"""Check the Mac review hold from source bytes only. Never invoke a launcher."""
from pathlib import Path
import unittest


ROOT = Path(__file__).parent.parent
READINESS = ".SYSTEMX/scripts/public-macos-release-readiness.sh"
# Pin the inventory independently of guard text so a missing guard cannot hide a script.
LAUNCHERS = (
    "build-gui-app.sh",
    "install-remote.sh",
    "install.sh",
    "run-gui.sh",
    "uninstall.sh",
    ".SYSTEMX/scripts/install-cleanup-safety-smoke.sh",
    ".SYSTEMX/scripts/install-lifecycle-smoke.sh",
    ".SYSTEMX/scripts/install-profile-escape-smoke.sh",
    ".SYSTEMX/scripts/macos-release-tag-smoke.sh",
    ".SYSTEMX/scripts/package-public-macos-release.sh",
    READINESS,
    ".SYSTEMX/scripts/public-macos-release-smoke.sh",
    ".SYSTEMX/scripts/release-manifest-smoke.sh",
    ".SYSTEMX/scripts/release-preflight.sh",
    ".SYSTEMX/scripts/remote-install-live-smoke.sh",
    ".SYSTEMX/scripts/remote-install-trust-smoke.sh",
)
SHEBANG = b"#!/usr/bin/env bash\n"
STRICT = b"set -euo pipefail\n"
AGGREGATE = b"set -uo pipefail\n"
# Bash's +x (without a colon) also catches a variable set to the empty string.
GUARD = br"""if [[ ${CSA_IEM_REVIEW_ROOT+x} || ${CSA_IEM_REVIEW_IDENTITY+x} ]]; then
  printf '%s\n' 'Review workspace held. Native child-process paths are not contained.' >&2
  exit 2
fi
"""


def guarded(name, source):
    # Readiness aggregates failures, so errexit would change its behavior.
    header = SHEBANG + (AGGREGATE if name == READINESS else STRICT)
    if not source.startswith(header):
        return False
    rest = source[len(header):]
    # Only whole comments and blank lines may precede the literal refusal.
    # Splitting on LF alone avoids treating other bytes as shell line endings.
    while rest:
        line, _, tail = rest.partition(b"\n")
        if line.strip(b" \t") and not line.lstrip(b" \t").startswith(b"#"):
            return rest.startswith(GUARD)
        rest = tail
    return False


class ReviewLaunchers(unittest.TestCase):
    def test_mac_launcher_prefixes(self):
        self.assertEqual(len(set(LAUNCHERS)), 16)
        for name in LAUNCHERS:
            with self.subTest(launcher=name):
                path = ROOT / name
                self.assertFalse(path.is_symlink())
                self.assertTrue(path.is_file())
                with path.open("rb") as stream:
                    self.assertTrue(guarded(name, stream.read(4096)), "missing or altered early review hold")

    def test_only_readiness_aggregates_failures(self):
        body = b"\n# inert comment\n" + GUARD + b"next_action\n"
        self.assertTrue(guarded(READINESS, SHEBANG + AGGREGATE + body))
        self.assertFalse(guarded(READINESS, SHEBANG + STRICT + body))
        self.assertTrue(guarded("install.sh", SHEBANG + STRICT + body))
        self.assertFalse(guarded("install.sh", SHEBANG + AGGREGATE + body))
        self.assertFalse(guarded("install.sh", SHEBANG + b"next_action\n" + STRICT + body))

    def test_reject_missing_late_or_weakened_refusal(self):
        prefix = SHEBANG + STRICT
        for reason, body in {
            "missing": b"next_action\n",
            "comment only": b"# " + GUARD,
            "late": b"next_action\n" + GUARD,
            "substitution": b'where="$(next_action)"\n' + GUARD,
            "backticks": b"where=`next_action`\n" + GUARD,
            "inline action": GUARD.replace(b"then\n", b"then next_action\n"),
            "diagnostic substitution": GUARD.replace(b" >&2", b' "$(next_action)" >&2'),
            "both required": GUARD.replace(b" || ", b" && "),
            "empty root": GUARD.replace(b"ROOT+x", b"ROOT:+x"),
            "empty identity": GUARD.replace(b"IDENTITY+x", b"IDENTITY:+x"),
            "no exit": GUARD.replace(b"  exit 2\n", b""),
            "wrong status": GUARD.replace(b"exit 2", b"exit 0"),
        }.items():
            with self.subTest(reason=reason):
                self.assertFalse(guarded("install.sh", prefix + body))


if __name__ == "__main__":
    unittest.main()
