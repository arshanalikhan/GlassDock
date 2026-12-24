@echo off
rem Stops GlassDock (either version) and brings back the normal Windows taskbar.
rem Works even if the dock crashed or froze.
if exist "%~dp0GlassDock.exe" (
  start "" /wait "%~dp0GlassDock.exe" --restore
) else (
  python "%~dp0glassdock.py" --restore
)
if errorlevel 1 (
  echo That didn't work. Restarting Explorer instead, which also brings the taskbar back...
  taskkill /f /im explorer.exe >nul 2>&1
  start explorer.exe
)
timeout /t 2 >nul
