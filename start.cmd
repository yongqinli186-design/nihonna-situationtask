@echo off
setlocal
cd /d "%~dp0"
set HOST=0.0.0.0
set PORT=8768
set PYTHONIOENCODING=utf-8
echo.
echo   ことばの間 · 日语情境课堂
echo   本机打开：http://127.0.0.1:8768
echo   手机同 WiFi：http://本机IPv4地址:8768
echo   关闭此窗口即停止服务
echo.
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8768'"
set "BUNDLED=%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if exist "%BUNDLED%" (
  "%BUNDLED%" -B server.py
) else (
  python -B server.py
)
pause
