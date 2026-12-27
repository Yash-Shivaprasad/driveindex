#!/bin/bash
# Builds dist/driveindex.app and dist/driveindex.dmg for macOS.
# Needs a Python with working tkinter (the Anaconda one here) and macOS's hdiutil.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON_WITH_TK="${PYTHON_WITH_TK:-/opt/anaconda3/bin/python3}"
VENV=".venv-gui"

if [ ! -x "$VENV/bin/python" ]; then
    echo "Creating build environment in $VENV ..."
    "$PYTHON_WITH_TK" -m venv "$VENV"
fi
"$VENV/bin/pip" install -q -e ".[media,dev]" pyinstaller

echo "Building driveindex.app ..."
rm -rf build/pyinstaller dist/driveindex.app dist/dmg-staging dist/driveindex.dmg
"$VENV/bin/pyinstaller" --noconfirm --windowed \
    --name driveindex \
    --osx-bundle-identifier local.driveindex \
    --distpath dist \
    --workpath build/pyinstaller \
    --specpath build \
    packaging/launch_gui.py

echo "Packing driveindex.dmg ..."
STAGE="dist/dmg-staging"
mkdir -p "$STAGE"
cp -R dist/driveindex.app "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -volname "driveindex" -srcfolder "$STAGE" -ov -format UDZO dist/driveindex.dmg
rm -rf "$STAGE"

echo "Done: $(pwd)/dist/driveindex.dmg"
