#!/bin/sh
cd "$(dirname "$0")"
echo "Starting BloodBridge... open http://127.0.0.1:8000 in your browser"
echo "Press Ctrl+C to stop."
python3 app.py --seed
