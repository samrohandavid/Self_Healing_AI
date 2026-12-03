#!/bin/bash
# One-time setup: creates a virtual environment and installs everything.
set -e
cd "$(dirname "$0")"
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
chmod +x run.command build_app.sh
echo ""
echo "Setup complete. Start the app with:  ./run.command"
