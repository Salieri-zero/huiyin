@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==========================================
echo   回声表决器 · 共享链接表决版
echo ==========================================
echo.
echo 正在启动本地服务，稍后会自动打开浏览器。
echo 关闭这个窗口即可停止服务。
echo.
start "" cmd /c "timeout /t 2 >nul & start http://127.0.0.1:8765/"
python server.py 8765
pause
