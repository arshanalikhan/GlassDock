@echo off
rem Stops GlassDock and brings back the normal Windows taskbar.
rem Works even if the dock crashed or froze.
python "%~dp0glassdock.py" --restore
if errorlevel 1 (
  echo Could not run Python. Restarting Explorer instead, which also brings the taskbar back...
  taskkill /f /im explorer.exe >nul 2>&1
  start explorer.exe
)
timeout /t 2 >nul
