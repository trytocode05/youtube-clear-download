@echo off
title CleanTube - YouTube to MP3 / MP4
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [CleanTube] Lan dau chay: dang tao moi truong Python va cai thu vien...
    python -m venv .venv
    ".venv\Scripts\pip.exe" install -q -r requirements.txt
)

echo ========================================================
echo   CleanTube dang chay!
echo   - Tren may tinh:  http://localhost:8000
for /f "tokens=*" %%i in ('powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 | Where-Object {$_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*'} | Select-Object -First 1 -ExpandProperty IPAddress)"') do (
    echo   - Tren dien thoai (cung Wi-Fi): http://%%i:8000
)
echo   Nhan Ctrl+C de tat server.
echo ========================================================

start "" powershell -NoProfile -Command "Start-Sleep -Seconds 2; Start-Process 'http://localhost:8000'"
".venv\Scripts\uvicorn.exe" app.main:app --host 0.0.0.0 --port 8000
pause
