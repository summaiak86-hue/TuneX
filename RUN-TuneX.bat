@echo off
setlocal
cd /d "%~dp0"
title TuneX Music Player

rem --- One-time setup: Desktop shortcut (only on first run) ---
if not exist ".tunex-installed" (
  echo First run: creating Desktop shortcut...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\TuneX.lnk'); $s.TargetPath='%~f0'; $s.WorkingDirectory='%~dp0'; $s.Description='TuneX Music Player'; $s.Save()"
  echo installed > ".tunex-installed"
  echo Shortcut created. Next launches skip this step.
)

rem --- Find Python ---
where py >nul 2>nul
if %errorlevel%==0 (
  set "PY=py -3"
) else (
  where python >nul 2>nul
  if %errorlevel%==0 (
    set "PY=python"
  ) else (
    echo.
    echo Python was not found on this computer.
    echo Install it free from https://www.python.org/downloads/
    echo IMPORTANT: tick "Add python.exe to PATH" during install, then double-click this file again.
    pause
    exit /b 1
  )
)

echo Starting TuneX... your browser will open at http://127.0.0.1:8765
echo Keep this window open while listening. Close it (or press Ctrl+C) to stop.
%PY% app.py
pause
