# AI Self-Healing System

A macOS desktop app that monitors your computer in real time, detects problems, and fixes them automatically.

## Features
- Live CPU, memory, disk, network and process monitoring
- Anomaly detection and threshold rules
- Auto-healing: stops runaway processes, restarts failed services, cleans old temp files
- Incident timeline: Detection, Analysis, Containment, Resolution
- Dashboard in a native window

## Run
1. Install Python 3 from https://www.python.org/downloads/macos/
2. Run `setup.sh` once to install the requirements
3. Double-click `run.command` (right-click, Open the first time)

Or from Terminal:
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python app.py
```

## Build a macOS app
Run `build_app.sh`. The app appears in `dist/`.

## Requirements
Python 3.9+, macOS (developed on an Intel MacBook Pro).
