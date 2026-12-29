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
GUI_TARGET="CSAiEMMacApp"
APP_VERSION="$(sed -n '1p' "$SCRIPT_DIR/VERSION" 2>/dev/null || printf '0.0.0')"
DIST_DIR="${CSA_IEM_DIST_DIR:-$SCRIPT_DIR/dist}"
DIST_APP_DIR="$DIST_DIR/$APP_NAME.app"
FIREBASE_NOTICES_SHA256="58f4e26863cad96b7879783d031f767298cb2a9e15cfe0c56e06f4a8626bbdf0"

CLI_FILES=(
  "VERSION"
  "CSA-iLEM.sh"
  "stage2-workspace.sh"
  "stage3-cleanup.sh"
  "repo-consolidation-recovery.py"
  "repo-consolidation-local-cleanup.py"
  "csa_clone.py"
  "csa_image.py"
  "csa_relocation.py"
  "csa_paths.py"
  "csa_build_env.sh"
  "csa_live.py"
  "CSA-iLEM-Open.sh"
  "csa-ilem"
  "csa-ilem-open"
  "csa-iem"
  "csa-iem-open"
  "csa-iem-gui"
  "csa-iem-build-gui"
  "openproj"
  "csa-ilem-gui"
  "csa-ilem-build-gui"
  "SHA256SUMS"
  "install-remote.sh"
  "CSA-iEM.ps1"
  "stage2-workspace.ps1"
  "stage3-cleanup.ps1"
  "install.ps1"
  "csa-iem-tray.ps1"
  "install-remote.ps1"
  "update-win.ps1"
  "uninstall.ps1"
  "install.sh"
  "uninstall.sh"
)

RESOURCE_FILES=(
  "GoogleService-Info.plist"
  "README.md"
  "LICENSE.txt"
  "NOTICE.md"
  "TERMS-OF-SERVICE.md"
  "PRIVACY-NOTICE.md"
  "DISCLAIMER.md"
  "CHANGELOG.md"
  "STATUS.md"
  "SECURITY.md"
  "PROJECT-INFO.md"
  "SHA256SUMS"
)

HELP_FILES=(
  "docs/Help-Center.md"
  "docs/Drive-Cloning.md"
  "docs/Brand-System.md"
  "docs/macOS-App-Notes.md"
  "docs/Windows-11-Notes.md"
  "docs/wiki/CSA-iLEM-Dashboard-and-Module-Matrix.md"
)

print_help() {
  cat <<EOF
$APP_NAME GUI bundle builder
Version: $APP_VERSION

Usage:
  ./build-gui-app.sh
  ./build-gui-app.sh --version
  ./build-gui-app.sh --help

Environment:
  CSA_IEM_SCRATCH_PATH   Override the SwiftPM scratch directory.
  CSA_IEM_GUI_BUILD_DIR  Parent for a fresh, private staging folder.
  CSA_IEM_DIST_DIR       Output directory. Existing bundles are preserved.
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
    *)
      printf 'Unknown argument: %s\n' "$1" >&2
      exit 1
      ;;
  esac
done

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "$APP_NAME GUI builds are supported only on macOS." >&2
  exit 1
fi

if [[ -e "$DIST_APP_DIR" || -L "$DIST_APP_DIR" || -L "$DIST_DIR" ]]; then
  echo "Existing app or linked output directory. Select fresh build and distribution paths." >&2
  exit 1
fi

if ! command -v swift >/dev/null 2>&1; then
  echo "Swift is required to build the $APP_NAME GUI." >&2
  echo "Install Xcode Command Line Tools or Xcode, then try again." >&2
  exit 1
fi

if ! command -v shasum >/dev/null 2>&1; then
  echo "shasum is required to verify the GUI build payload." >&2
  exit 1
fi
if ! bash "$SCRIPT_DIR/.SYSTEMX/scripts/verify-firebase-apple-config.sh"; then
  echo "Firebase Apple configuration verification failed; refusing to package a mismatched native app." >&2
  exit 1
fi
if ! (cd "$SCRIPT_DIR" && shasum -a 256 -c --strict SHA256SUMS >/dev/null); then
  echo "Source checksum verification failed; refresh SHA256SUMS only after reviewing every payload change." >&2
  exit 1
fi

CSA_PATH_HELPER="$SCRIPT_DIR/csa_paths.py"
source "$SCRIPT_DIR/csa_build_env.sh"
csa_session "$DIST_DIR" "${CSA_IEM_GUI_BUILD_DIR:-$DIST_DIR}" "${CSA_IEM_SCRATCH_PATH:-$DIST_DIR}"
csa_swift_paths
BUILD_ROOT="${CSA_IEM_GUI_BUILD_DIR:-$CSA_SESSION/bundles}"
csa_path ensure "$DIST_DIR" "$BUILD_ROOT"
DIST_KEY="$(csa_path pin "$DIST_DIR")"
BUILD_KEY="$(csa_path pin "$BUILD_ROOT")"
echo "Building $GUI_TARGET..."
csa_swift_recheck
swift build "${CSA_SWIFT_FLAGS[@]}" -c release --package-path "$SCRIPT_DIR" --product "$GUI_TARGET"

csa_swift_recheck
BIN_DIR="$(swift build "${CSA_SWIFT_FLAGS[@]}" -c release --package-path "$SCRIPT_DIR" --product "$GUI_TARGET" --show-bin-path)"
csa_swift_recheck
[[ "$BIN_DIR" == "$SCRATCH_PATH/"* ]] || { echo 'Swift product directory escaped scratch.' >&2; exit 1; }
csa_path check "$BIN_DIR"
BIN_PATH="$BIN_DIR/$GUI_TARGET"

if [[ ! -x "$BIN_PATH" ]]; then
  echo "Built GUI binary not found: $BIN_PATH" >&2
  exit 1
fi

shopt -s nullglob
SWIFTPM_RESOURCE_BUNDLES=("$BIN_DIR"/*.bundle)
shopt -u nullglob
for required_bundle in Firebase_FirebaseCore.bundle Firebase_FirebaseCoreInternal.bundle; do
  if [[ ! -d "$BIN_DIR/$required_bundle" ]]; then
    echo "Missing required Firebase SwiftPM resource bundle: $required_bundle" >&2
    exit 1
  fi
done
FIREBASE_NOTICES_PATH="$SCRATCH_PATH/checkouts/firebase-ios-sdk/CoreOnly/NOTICES"
if [[ ! -f "$FIREBASE_NOTICES_PATH" ]]; then
  echo "Missing Firebase Apple SDK third-party notices." >&2
  exit 1
fi
firebase_notices_hash="$(shasum -a 256 "$FIREBASE_NOTICES_PATH" | awk '{print $1}')"
if [[ "$firebase_notices_hash" != "$FIREBASE_NOTICES_SHA256" ]]; then
  echo "Firebase Apple SDK third-party notices do not match the pinned 12.18.0 payload." >&2
  exit 1
fi

APP_DIR="$(csa_path reserve "$BUILD_ROOT" "$BUILD_KEY" stage)/$APP_NAME.app"
mkdir -p \
  "$APP_DIR/Contents/MacOS" \
  "$APP_DIR/Contents/Resources/CLI" \
  "$APP_DIR/Contents/Resources/Help" \
  "$APP_DIR/Contents/Resources/assets"

cp "$BIN_PATH" "$APP_DIR/Contents/MacOS/$APP_NAME"
chmod +x "$APP_DIR/Contents/MacOS/$APP_NAME"

# FirebaseCore's current SwiftPM bundles contain the Apple privacy manifests.
# Keep them in the signed macOS Resources envelope; placing nested bundles in
# the .app root makes strict code signing reject unsealed root content.
for bundle_path in "${SWIFTPM_RESOURCE_BUNDLES[@]}"; do
  cp -R "$bundle_path" "$APP_DIR/Contents/Resources/$(basename "$bundle_path")"
done

for file_name in "${CLI_FILES[@]}"; do
  if [[ ! -f "$SCRIPT_DIR/$file_name" ]]; then
    echo "Missing CLI resource: $file_name" >&2
    exit 1
  fi
  cp -f "$SCRIPT_DIR/$file_name" "$APP_DIR/Contents/Resources/CLI/$file_name"
done

for file_name in "${RESOURCE_FILES[@]}"; do
  if [[ ! -f "$SCRIPT_DIR/$file_name" ]]; then
    echo "Missing bundle resource: $file_name" >&2
    exit 1
  fi
  cp -f "$SCRIPT_DIR/$file_name" "$APP_DIR/Contents/Resources/$(basename "$file_name")"
done
cp -f "$FIREBASE_NOTICES_PATH" "$APP_DIR/Contents/Resources/Firebase-Apple-SDK-NOTICES.txt"
# SwiftPM checkouts can make SDK license files read-only. Only the staged
# bundle copy needs to be writable for xattr cleanup before code signing.
chmod u+w "$APP_DIR/Contents/Resources/Firebase-Apple-SDK-NOTICES.txt"

for file_name in "${HELP_FILES[@]}"; do
  if [[ ! -f "$SCRIPT_DIR/$file_name" ]]; then
    echo "Missing help resource: $file_name" >&2
    exit 1
  fi
  cp -f "$SCRIPT_DIR/$file_name" "$APP_DIR/Contents/Resources/Help/$(basename "$file_name")"
done

cp -R "$SCRIPT_DIR/assets/." "$APP_DIR/Contents/Resources/assets/"

if command -v iconutil >/dev/null 2>&1; then
  tmp_iconset_dir="$(csa_path reserve "$CSA_SESSION" "$CSA_SESSION_KEY" stage)"
  mkdir -p "$tmp_iconset_dir/AppIcon.iconset"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-16x16@1x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_16x16.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-16x16@2x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_16x16@2x.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-32x32@1x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_32x32.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-32x32@2x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_32x32@2x.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-128x128@1x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_128x128.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-128x128@2x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_128x128@2x.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-256x256@1x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_256x256.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-256x256@2x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_256x256@2x.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-512x512@1x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_512x512.png"
  cp "$SCRIPT_DIR/assets/AppIcon.appiconset/appicon-512x512@2x.png" "$tmp_iconset_dir/AppIcon.iconset/icon_512x512@2x.png"
  if ! iconutil -c icns "$tmp_iconset_dir/AppIcon.iconset" -o "$APP_DIR/Contents/Resources/AppIcon.icns" >/dev/null 2>&1; then
    echo "Warning: failed to generate AppIcon.icns with iconutil." >&2
  fi
fi

chmod +x \
  "$APP_DIR/Contents/Resources/CLI/CSA-iLEM.sh" \
  "$APP_DIR/Contents/Resources/CLI/stage2-workspace.sh" \
  "$APP_DIR/Contents/Resources/CLI/stage3-cleanup.sh" \
  "$APP_DIR/Contents/Resources/CLI/repo-consolidation-recovery.py" \
  "$APP_DIR/Contents/Resources/CLI/repo-consolidation-local-cleanup.py" \
  "$APP_DIR/Contents/Resources/CLI/CSA-iLEM-Open.sh" \
  "$APP_DIR/Contents/Resources/CLI/csa-iem" \
  "$APP_DIR/Contents/Resources/CLI/csa-iem-open" \
  "$APP_DIR/Contents/Resources/CLI/csa-iem-gui" \
  "$APP_DIR/Contents/Resources/CLI/csa-iem-build-gui" \
  "$APP_DIR/Contents/Resources/CLI/csa-ilem" \
  "$APP_DIR/Contents/Resources/CLI/csa-ilem-open" \
  "$APP_DIR/Contents/Resources/CLI/csa-ilem-gui" \
  "$APP_DIR/Contents/Resources/CLI/csa-ilem-build-gui" \
  "$APP_DIR/Contents/Resources/CLI/openproj" \
  "$APP_DIR/Contents/Resources/CLI/install-remote.sh" \
  "$APP_DIR/Contents/Resources/CLI/CSA-iEM.ps1" \
  "$APP_DIR/Contents/Resources/CLI/stage2-workspace.ps1" \
  "$APP_DIR/Contents/Resources/CLI/stage3-cleanup.ps1" \
  "$APP_DIR/Contents/Resources/CLI/install.ps1" \
  "$APP_DIR/Contents/Resources/CLI/csa-iem-tray.ps1" \
  "$APP_DIR/Contents/Resources/CLI/install-remote.ps1" \
  "$APP_DIR/Contents/Resources/CLI/update-win.ps1" \
  "$APP_DIR/Contents/Resources/CLI/uninstall.ps1" \
  "$APP_DIR/Contents/Resources/CLI/install.sh" \
  "$APP_DIR/Contents/Resources/CLI/uninstall.sh"

cat > "$APP_DIR/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "https://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>en</string>
  <key>CFBundleDisplayName</key>
  <string>$APP_NAME</string>
  <key>CFBundleExecutable</key>
  <string>$APP_NAME</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>com.waynetechlab.csa-iem</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>$APP_NAME</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSApplicationCategoryType</key>
  <string>public.app-category.developer-tools</string>
  <key>CFBundleShortVersionString</key>
  <string>$APP_VERSION</string>
  <key>CFBundleVersion</key>
  <string>$APP_VERSION</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
EOF

if command -v codesign >/dev/null 2>&1; then
  signed_bundle=0
  for _ in 1 2 3; do
    if command -v xattr >/dev/null 2>&1; then
      xattr -cr "$APP_DIR"
      xattr -d com.apple.FinderInfo "$APP_DIR" >/dev/null 2>&1 || true
      xattr -d 'com.apple.fileprovider.fpfs#P' "$APP_DIR" >/dev/null 2>&1 || true
    fi
    if codesign --force --deep --sign - --timestamp=none "$APP_DIR" >/dev/null 2>&1 \
      && codesign --verify --deep --strict "$APP_DIR" >/dev/null 2>&1; then
      signed_bundle=1
      break
    fi
    sleep 0.2
  done
  if [[ "$signed_bundle" -ne 1 ]]; then
    echo "Failed to create a valid ad-hoc signature for $APP_DIR." >&2
    exit 1
  fi
fi

# Never clean a caller-supplied directory or reuse a previous bundle. Verify
# the final copy before making it available under the canonical app name.
FINAL_APP_DIR="$DIST_APP_DIR"
PENDING_DIR="$(csa_path reserve "$DIST_DIR" "$DIST_KEY" pending)"
PENDING_KEY="$(csa_path pin "$PENDING_DIR")"
DIST_APP_DIR="$PENDING_DIR/$APP_NAME.app"
ditto --norsrc "$APP_DIR" "$DIST_APP_DIR"
csa_path match "$PENDING_DIR" "$PENDING_KEY"
APP_KEY="$(csa_path pin "$DIST_APP_DIR")"
xattr -rc "$DIST_APP_DIR" >/dev/null 2>&1 || true
if command -v codesign >/dev/null 2>&1; then
  if ! codesign --force --deep --sign - --timestamp=none "$DIST_APP_DIR" >/dev/null 2>&1 \
    || ! codesign --verify --deep --strict "$DIST_APP_DIR" >/dev/null 2>&1; then
    echo "Published GUI bundle signature verification failed: $DIST_APP_DIR" >&2
    exit 1
  fi
fi

for required_bundle in Firebase_FirebaseCore.bundle Firebase_FirebaseCoreInternal.bundle; do
  if [[ ! -d "$DIST_APP_DIR/Contents/Resources/$required_bundle" ]]; then
    echo "Published GUI bundle is missing Firebase resource bundle: $required_bundle" >&2
    exit 1
  fi
done
for bundle_path in "${SWIFTPM_RESOURCE_BUNDLES[@]}"; do
  bundle_name="$(basename "$bundle_path")"
  if [[ ! -d "$DIST_APP_DIR/Contents/Resources/$bundle_name" ]]; then
    echo "Published GUI bundle is missing SwiftPM resource bundle: $bundle_name" >&2
    exit 1
  fi
done
if [[ ! -f "$DIST_APP_DIR/Contents/Resources/GoogleService-Info.plist" ]]; then
  echo "Published GUI bundle is missing GoogleService-Info.plist." >&2
  exit 1
fi
if [[ ! -f "$DIST_APP_DIR/Contents/Resources/Firebase-Apple-SDK-NOTICES.txt" ]]; then
  echo "Published GUI bundle is missing Firebase Apple SDK third-party notices." >&2
  exit 1
fi
if [[ "$(shasum -a 256 "$DIST_APP_DIR/Contents/Resources/Firebase-Apple-SDK-NOTICES.txt" | awk '{print $1}')" != "$FIREBASE_NOTICES_SHA256" ]]; then
  echo "Published Firebase Apple SDK notices failed checksum verification." >&2
  exit 1
fi

echo
for helper in csa_clone.py csa_image.py csa_relocation.py csa_live.py csa_paths.py csa_build_env.sh csa-iem SHA256SUMS; do
  cmp -s "$SCRIPT_DIR/$helper" "$DIST_APP_DIR/Contents/Resources/CLI/$helper" || {
    echo "GUI helper differs from the reviewed payload. Preserved staged bundle at $DIST_APP_DIR" >&2
    exit 1
  }
done
# Only the final rename uses two bound descriptors with Darwin RENAME_EXCL.
csa_path promote "$PENDING_DIR" "$PENDING_KEY" "$DIST_DIR" "$DIST_KEY" "$APP_KEY"
echo "$APP_NAME GUI bundle created:"
echo "  $FINAL_APP_DIR"
echo "SwiftPM scratch path:"
echo "  $SCRATCH_PATH"
echo
echo "Open it with:"
echo "  open '$FINAL_APP_DIR'"
