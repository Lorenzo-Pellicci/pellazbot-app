@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Prima apri una volta Avvia.cmd.
  pause
  exit /b 1
)
set PYTHONUTF8=1
".venv\Scripts\python.exe" hud.py --telefono
pause
