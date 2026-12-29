#!/usr/bin/env bash
set -euo pipefail

# Review mode is inspection only. Refuse before any temporary file, tool or
# child process, including when just one of the two inputs is present.
if [[ ${CSA_IEM_REVIEW_ROOT+x} || ${CSA_IEM_REVIEW_IDENTITY+x} ]]; then
  printf '%s\n' 'Review workspace held. Native child-process paths are not contained.' >&2
  exit 2
fi

SOURCE_PATH="${BASH_SOURCE[0]}"
while [[ -h "$SOURCE_PATH" ]]; do
  SOURCE_DIR="$(cd -P -- "$(dirname -- "$SOURCE_PATH")" && pwd)"
  SOURCE_PATH="$(readlink "$SOURCE_PATH")"
  [[ "$SOURCE_PATH" != /* ]] && SOURCE_PATH="$SOURCE_DIR/$SOURCE_PATH"
done
SCRIPT_DIR="$(cd -P -- "$(dirname -- "$SOURCE_PATH")" && pwd)"
APP_NAME="CSA-iEM"
APP_VERSION="$(sed -n '1p' "$SCRIPT_DIR/VERSION" 2>/dev/null || printf '0.0.0')"
DIST_DIR="${CSA_IEM_DIST_DIR:-$SCRIPT_DIR/dist}"
APP_DIR="$DIST_DIR/$APP_NAME.app"
SYSTEM_APP_DIR="/Applications/$APP_NAME.app"
USER_APP_DIR="$HOME/Applications/$APP_NAME.app"
BUILD_GUI_SCRIPT="$SCRIPT_DIR/build-gui-app.sh"
FORCE_REBUILD=0
SOURCE_RUN=0

print_help() {
  cat <<EOF
$APP_NAME GUI runner
Version: $APP_VERSION

Usage:
  ./run-gui.sh
  ./run-gui.sh --rebuild
  ./run-gui.sh --source-run
  ./run-gui.sh --version
  ./run-gui.sh --help

Environment:
  CSA_IEM_ROOT           Override the source or install root used by the GUI.
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --help|-h)
      print_help
      exit 0
      ;;
    --version)
      printf '%s %s\n' "$APP_NAME" "$APP_VERSION"
      exit 0
      ;;
    --rebuild)
      FORCE_REBUILD=1
      ;;
    --source-run)
      SOURCE_RUN=1
      ;;
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      exit 1
      ;;
  esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "$APP_NAME GUI runs are supported only on macOS." >&2
  exit 1
fi

export CSA_IEM_ROOT="${CSA_IEM_ROOT:-$SCRIPT_DIR}"

if [[ "$SOURCE_RUN" -eq 1 ]]; then
  CSA_PATH_HELPER="$SCRIPT_DIR/csa_paths.py"
  source "$SCRIPT_DIR/csa_build_env.sh"
  csa_session "${CSA_IEM_SCRATCH_PATH:-$DIST_DIR}"
  csa_swift_paths
  csa_swift_recheck

  if ! command -v swift >/dev/null 2>&1; then
    echo "Swift is required to run the $APP_NAME GUI from source." >&2
    echo "Install Xcode Command Line Tools or Xcode, then try again." >&2
    exit 1
  fi

  exec swift run "${CSA_SWIFT_FLAGS[@]}" --package-path "$SCRIPT_DIR" CSAiEMMacApp
fi

if [[ "$FORCE_REBUILD" -eq 0 && -z "${CSA_IEM_DIST_DIR:-}" ]]; then
  if [[ -d "$SYSTEM_APP_DIR" ]]; then
    exec open "$SYSTEM_APP_DIR"
  fi
  if [[ -d "$USER_APP_DIR" ]]; then
    exec open "$USER_APP_DIR"
  fi
fi

if [[ "$FORCE_REBUILD" -eq 1 || ! -d "$APP_DIR" ]]; then
  if [[ ! -x "$BUILD_GUI_SCRIPT" ]]; then
    echo "GUI builder not found: $BUILD_GUI_SCRIPT" >&2
    exit 1
  fi
  echo "Preparing native $APP_NAME app bundle..."
  CSA_PATH_HELPER="$SCRIPT_DIR/csa_paths.py"
  source "$SCRIPT_DIR/csa_build_env.sh"
  csa_session "$DIST_DIR" "${CSA_IEM_GUI_BUILD_DIR:-$DIST_DIR}" "${CSA_IEM_SCRATCH_PATH:-$DIST_DIR}"
  BUILD_LOG="$CSA_SESSION/build.log"
  if [[ -e "$APP_DIR" || -L "$APP_DIR" ]]; then
    [[ -d "$DIST_DIR" && ! -L "$DIST_DIR" ]] || exit 1
    DIST_DIR="$(csa_fresh_child "$DIST_DIR" rebuild)"
    APP_DIR="$DIST_DIR/$APP_NAME.app"
  fi
  if ! (set -C; CSA_IEM_DIST_DIR="$DIST_DIR" "$BUILD_GUI_SCRIPT" >"$BUILD_LOG" 2>&1); then
    echo "GUI bundle build failed. See log: $BUILD_LOG" >&2
    tail -n 40 "$BUILD_LOG" >&2 || true
    exit 1
  fi
fi

if [[ ! -d "$APP_DIR" ]]; then
  echo "Native app bundle was not created: $APP_DIR" >&2
  exit 1
fi

exec open "$APP_DIR"
