@echo off
cd /d "%~dp0"
py -3 -X utf8 operation_replay.py --launch-sample
if errorlevel 1 pause
