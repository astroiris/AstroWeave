@echo off
setlocal
chcp 65001 >nul
"%~dp0astrow.exe" doctor --camera
set "status=%errorlevel%"
echo.
pause
exit /b %status%
