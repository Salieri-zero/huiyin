@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================
echo   回声表决器 · 公网访问
echo ==========================================
echo.
echo 公网地址（发给同学即可）：
echo   https://6bur5qkyiuocxptxuhwoxs2isi.srv.us/
echo.
echo 本机地址：http://127.0.0.1:8765
echo.
echo 注意：关闭这个窗口，公网链接就会断开。
echo.
start "回声表决器-本地服务" /min python server.py 8765
timeout /t 2 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0公网守护.ps1"
echo.
echo 公网守护已退出，按任意键关闭窗口。
pause >nul
