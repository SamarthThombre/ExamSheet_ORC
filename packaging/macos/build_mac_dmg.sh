#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT_DIR"

VERSION="${1:-$(tr -d '[:space:]' < VERSION)}"
if [ -n "${TARGET_ARCH:-}" ]; then
  ARCH="$TARGET_ARCH"
else
  ARCH_RAW="$(uname -m)"
  if [ "$ARCH_RAW" = "arm64" ] || [ "$ARCH_RAW" = "aarch64" ]; then
    ARCH="arm64"
  else
    ARCH="x86_64"
  fi
fi

echo "=== Building ExamScan OCR v${VERSION} for macOS (${ARCH}) ==="

python3 -c "import tkinter; print('Tkinter OK:', tkinter.TkVersion)"

rm -rf build dist/examscan_ocr "dist/ExamScan OCR.app" dist/dmg_stage
mkdir -p dist/installer dist/dmg_stage

pyinstaller --noconfirm packaging/examscan.spec

APP_BUNDLE="dist/ExamScan OCR.app"
APP_BIN="${APP_BUNDLE}/Contents/MacOS/examscan_ocr"
if [ ! -x "$APP_BIN" ]; then
  echo "ERROR: Expected executable missing at $APP_BIN"
  exit 1
fi

if find "$APP_BUNDLE" -name "win_tray.py" | grep -q .; then
  echo "ERROR: Windows-only win_tray.py should not be bundled in macOS .app"
  exit 1
fi

echo "=== Isolating Python OpenSSL dylibs inside ${APP_BUNDLE} ==="
python3 scripts/fix_macos_python_openssl.py "$APP_BUNDLE"

echo "=== Ad-hoc code signing ${APP_BUNDLE} ==="
codesign --force --deep --sign - "$APP_BUNDLE"
codesign --verify --deep --strict --verbose=2 "$APP_BUNDLE"

if [ "${RUN_APP_SMOKE:-${RUN_DMG_SMOKE:-0}}" = "1" ]; then
  echo "=== Running Layer 2 smoke suite against signed .app bundle ==="
  python3 scripts/smoke_test_packaged_app.py --binary "$APP_BIN" --version "$VERSION"
fi

echo "=== Staging .dmg layout ==="
cp -R "$APP_BUNDLE" dist/dmg_stage/
ln -s /Applications dist/dmg_stage/Applications
cp "packaging/macos/Start ExamScan.command" dist/dmg_stage/
cp "packaging/macos/Stop ExamScan.command" dist/dmg_stage/
chmod +x "dist/dmg_stage/Start ExamScan.command" "dist/dmg_stage/Stop ExamScan.command"

DMG_PATH="dist/installer/ExamScan-${VERSION}-mac-${ARCH}.dmg"
rm -f "$DMG_PATH"
hdiutil create \
  -volname "ExamScan OCR ${VERSION}" \
  -srcfolder dist/dmg_stage \
  -ov \
  -format UDZO \
  "$DMG_PATH"

echo "=== Verifying built .dmg contents ==="
MOUNT_DIR="$(mktemp -d /tmp/examscan_dmg_mount.XXXXXX)"
cleanup_mount() {
  hdiutil detach "$MOUNT_DIR" -quiet || hdiutil detach "$MOUNT_DIR" -force -quiet || true
  rmdir "$MOUNT_DIR" >/dev/null 2>&1 || true
}
trap cleanup_mount EXIT

hdiutil attach "$DMG_PATH" -nobrowse -readonly -mountpoint "$MOUNT_DIR"
test -d "${MOUNT_DIR}/ExamScan OCR.app"
test -L "${MOUNT_DIR}/Applications"
test -x "${MOUNT_DIR}/ExamScan OCR.app/Contents/MacOS/examscan_ocr"

if [ "${RUN_DMG_SMOKE:-0}" = "1" ]; then
  echo "=== Running Layer 2 smoke suite directly from mounted .dmg ==="
  python3 scripts/smoke_test_packaged_app.py \
    --binary "${MOUNT_DIR}/ExamScan OCR.app/Contents/MacOS/examscan_ocr" \
    --version "$VERSION"
fi

if [ "${SKIP_METADATA:-0}" != "1" ]; then
  echo "=== Generating single-arch latest-macos.json and SHA256SUMS-macos.txt ==="
  python3 scripts/generate_release_metadata.py \
    --version "$VERSION" \
    --installer "$DMG_PATH" \
    --platform "darwin-${ARCH}" \
    --out-prefix "macos"
fi

ls -lh "$DMG_PATH"
