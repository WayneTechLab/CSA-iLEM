#!/usr/bin/env bash
set -euo pipefail

# Review mode is inspection only. Refuse before any temporary file, tool or
# child process, including when just one of the two inputs is present.
if [[ ${CSA_IEM_REVIEW_ROOT+x} || ${CSA_IEM_REVIEW_IDENTITY+x} ]]; then
  printf '%s\n' 'Review workspace held. Native child-process paths are not contained.' >&2
  exit 2
fi

# This workflow builds code, launches tests and installs into temporary
# profiles. Do not use it for a source-only review or an unapproved location.

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

CSA_PATH_HELPER="$ROOT_DIR/csa_paths.py"
source "$ROOT_DIR/csa_build_env.sh"
csa_session "${CSA_IEM_SCRATCH_PATH:-$ROOT_DIR}"
csa_swift_paths
echo "[1/15] Synthetic helper regressions and Swift tests"
for suite in test_drive_clone test_codex_live test_image_clone test_build_paths test_codex_relocation; do
  /usr/bin/python3 -I -S -B "Tests/$suite.py"
done
csa_swift_recheck
swift test "${CSA_SWIFT_FLAGS[@]}"

echo "[2/15] Swift release build"
csa_swift_recheck
swift build "${CSA_SWIFT_FLAGS[@]}" -c release

echo "[3/15] SYSTEMX plan validation"
node .SYSTEMX/scripts/validate-10000-task-plan.mjs

echo "[4/15] Shell syntax"
for script in run-gui.sh csa_build_env.sh CSA-iLEM.sh stage2-workspace.sh stage3-cleanup.sh install.sh uninstall.sh build-gui-app.sh install-remote.sh ".SYSTEMX/scripts/release-manifest-smoke.sh" ".SYSTEMX/scripts/github-live-readonly-smoke.sh" ".SYSTEMX/scripts/powershell-parse-smoke.sh" ".SYSTEMX/scripts/remote-install-live-smoke.sh" ".SYSTEMX/scripts/remote-install-trust-smoke.sh" ".SYSTEMX/scripts/validate-macos-release-tag.sh" ".SYSTEMX/scripts/macos-release-tag-smoke.sh" ".SYSTEMX/scripts/verify-firebase-apple-config.sh" ".SYSTEMX/scripts/install-cleanup-safety-smoke.sh" ".SYSTEMX/scripts/install-profile-escape-smoke.sh" ".SYSTEMX/scripts/public-macos-release-readiness.sh" ".SYSTEMX/scripts/package-public-macos-release.sh" ".SYSTEMX/scripts/public-macos-release-smoke.sh" ".SYSTEMX/scripts/stage2-reviewed-scope-smoke.sh"; do
  bash -n "$script"
done

echo "[5/15] PowerShell static syntax"
bash .SYSTEMX/scripts/powershell-parse-smoke.sh
if command -v pwsh >/dev/null 2>&1; then
  pwsh -NoLogo -NoProfile -NonInteractive -File Tests/WindowsInstallerSafety.ps1
  pwsh -NoLogo -NoProfile -NonInteractive -File Tests/WindowsRemoteTrust.ps1
  pwsh -NoLogo -NoProfile -NonInteractive -File Tests/WindowsCleanupVerification.ps1
fi

echo "[6/15] SHA-256 manifest"
shasum -a 256 -c --strict SHA256SUMS

echo "[7/15] Firebase Apple configuration"
bash .SYSTEMX/scripts/verify-firebase-apple-config.sh

echo "[8/15] Git whitespace"
git diff --check

echo "[9/15] Repository boundary"
if git grep -n -i -E 'webapp[-_ ]?stack[-_ ]?g1|webstack[-_ ]?g1|webapp stack' -- ':!.SYSTEMX/scripts/release-preflight.sh'; then
  echo "FAIL: unrelated project boundary reference detected" >&2
  exit 1
fi

echo "[10/15] GitHub Actions exclusion"
if [[ -d .github/workflows ]]; then
  workflow_files="$(find .github/workflows -type f \( -name '*.yml' -o -name '*.yaml' \) -print)"
  if [[ -n "$workflow_files" ]]; then
    echo "FAIL: this Firebase/Google Cloud project must not contain GitHub Actions workflows" >&2
    printf '%s\n' "$workflow_files" >&2
    exit 1
  fi
fi
echo "PASS: no GitHub Actions workflows are configured"

echo "[11/15] Release manifest smoke"
bash .SYSTEMX/scripts/release-manifest-smoke.sh
bash .SYSTEMX/scripts/remote-install-trust-smoke.sh
bash .SYSTEMX/scripts/public-macos-release-smoke.sh

echo "[12/15] macOS release tag smoke"
bash .SYSTEMX/scripts/macos-release-tag-smoke.sh

echo "[13/15] Disposable lifecycle smoke"
bash .SYSTEMX/scripts/install-lifecycle-smoke.sh
bash .SYSTEMX/scripts/install-cleanup-safety-smoke.sh
bash .SYSTEMX/scripts/install-profile-escape-smoke.sh

echo "[14/15] Recovery safety smoke"
bash .SYSTEMX/scripts/recovery-safety-smoke.sh
bash .SYSTEMX/scripts/stage2-reviewed-scope-smoke.sh

echo "[15/15] GitHub identity-scope smoke"
bash .SYSTEMX/scripts/github-identity-scope-smoke.sh

echo "PASS: CSA-iLEM release preflight"
