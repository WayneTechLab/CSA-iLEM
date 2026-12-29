#!/usr/bin/env bash
set -euo pipefail

# Review mode is inspection only. Refuse before any temporary file, tool or
# child process, including when just one of the two inputs is present.
if [[ ${CSA_IEM_REVIEW_ROOT+x} || ${CSA_IEM_REVIEW_IDENTITY+x} ]]; then
  printf '%s\n' 'Review workspace held. Native child-process paths are not contained.' >&2
  exit 2
fi

# Opt-in networked remote-install smoke. It downloads a GitHub archive and
# installs only into temporary roots; it never changes the shell profile,
# login toolbar, /Applications, or a user project.

if [[ "${CSA_IEM_REMOTE_INSTALL_SMOKE:-0}" != "1" ]]; then
  echo "Set CSA_IEM_REMOTE_INSTALL_SMOKE=1 to run the networked remote-install smoke." >&2
  exit 2
fi

ROOT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)"
REPO_SLUG="${CSA_IEM_REMOTE_REPO:-WayneTechLab/CSA-iLEM}"
REF_VALUE="${CSA_IEM_REMOTE_REF:-}"
ARCHIVE_SHA256="${CSA_IEM_REMOTE_ARCHIVE_SHA256:-}"
if [[ ! "$REF_VALUE" =~ ^[0-9a-f]{40}$ || ! "$ARCHIVE_SHA256" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Set CSA_IEM_REMOTE_REF to a full commit SHA and CSA_IEM_REMOTE_ARCHIVE_SHA256 to an independently obtained archive digest." >&2
  exit 2
fi
TEST_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/csa-iem-remote-smoke.XXXXXX")"

cleanup() {
  rm -rf -- "$TEST_ROOT"
}
trap cleanup EXIT

INSTALL_ROOT="$TEST_ROOT/install-root"
BIN_DIR="$TEST_ROOT/bin"
APP_DIR="$TEST_ROOT/apps"

export CSA_IEM_DISABLE_LOGIN_TOOLBAR=1
export CSA_IEM_APP_INSTALL_DIR="$APP_DIR"

echo "Downloading and installing $REPO_SLUG ($REF_VALUE) into a temporary root"
bash "$ROOT_DIR/install-remote.sh" \
  --repo "$REPO_SLUG" \
  --ref "$REF_VALUE" \
  --archive-sha256 "$ARCHIVE_SHA256" \
  --install-root "$INSTALL_ROOT" \
  --bin-dir "$BIN_DIR" \
  --no-shell-profile \
  --no-deps \
  --no-gui-app \
  --no-open \
  --force

test -L "$INSTALL_ROOT/current"
test -x "$BIN_DIR/csa-iem"
test -x "$BIN_DIR/csa-ilem"
test "$(readlink "$INSTALL_ROOT/current")" = "$INSTALL_ROOT/$(sed -n '1p' "$ROOT_DIR/VERSION")"

(cd "$INSTALL_ROOT/current" && shasum -a 256 -c --strict SHA256SUMS >/dev/null)
export CSA_IEM_SCRATCH_PATH="$TEST_ROOT/swiftpm"
export CSA_IEM_GUI_BUILD_DIR="$TEST_ROOT/build"
export CSA_IEM_DIST_DIR="$TEST_ROOT/dist"
"$INSTALL_ROOT/current/build-gui-app.sh"
test -d "$TEST_ROOT/dist/CSA-iEM.app"
test ! -e "$INSTALL_ROOT/current/dist/CSA-iEM.app"
codesign --verify --deep --strict "$TEST_ROOT/dist/CSA-iEM.app"

echo "PASS: networked remote-install, installed-payload, and GUI-build smoke"
