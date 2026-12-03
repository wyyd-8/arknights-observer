@echo off
cd /d "%~dp0"
if /i "%~x1"==".jsonl" goto summary
py -3 "%~dp0record_match.py" %*
if errorlevel 1 pause
exit /b

:summary
py -3 "%~dp0record_match.py" --summary "%~f1"
pause
