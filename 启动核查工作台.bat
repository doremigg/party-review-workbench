@echo off
cd /d "%~dp0"
where pyw >nul 2>nul
if %errorlevel%==0 (
  start "" pyw run.py
) else (
  start "" powershell -NoProfile -WindowStyle Hidden -Command "py run.py"
)
exit /b
