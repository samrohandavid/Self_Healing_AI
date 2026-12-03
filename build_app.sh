#!/bin/bash
# Builds a real macOS app: dist/AI Self-Healing.app
set -e
cd "$(dirname "$0")"
source venv/bin/activate
pyinstaller --noconfirm --clean --windowed \
  --name "AI Self-Healing" \
  --add-data "static:static" \
  --collect-submodules sklearn \
  app.py
echo ""
echo "Done. Open the app:  open 'dist/AI Self-Healing.app'"
echo "Drag it into your Applications folder to keep it."
