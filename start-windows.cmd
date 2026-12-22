@echo off
rem Double-click to start the Observatory on Windows. Leave the window open. Press Ctrl+C to stop.
cd /d "%~dp0"
where uv >nul 2>nul
if errorlevel 1 (
  echo The Observatory needs a free tool called uv. In PowerShell, run:
  echo     winget install astral-sh.uv
  echo Then start this again.
  pause
  exit /b 1
)
if not exist config.toml (
  copy config.example.toml config.toml >nul
  echo First start: a settings file has been made, and it will open now.
  echo Remove the # before latitude and longitude, type your numbers, save, then start this again.
  notepad config.toml
  pause
  exit /b 0
)
uv run --frozen observatory-engine
pause
