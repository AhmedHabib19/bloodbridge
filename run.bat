@echo off
cd /d %~dp0
echo Starting BloodBridge... open http://127.0.0.1:8000 in your browser
echo Press Ctrl+C to stop.
py app.py --seed || python app.py --seed
pause
