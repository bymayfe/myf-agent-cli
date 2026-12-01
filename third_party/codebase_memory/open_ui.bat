@echo off
setlocal
title Codebase Memory Web UI
echo ======================================================
echo   Codebase Memory - Web UI
echo ======================================================
echo.

set "DIR=%~dp0"
set "BINARY_PATH=%DIR%codebase-memory-mcp.exe"

:: 1. Port 9749 zaten acik mi?
netstat -ano | findstr ":9749" >nul 2>&1
if %errorlevel% equ 0 (
    echo [BILGI] Sunucu zaten calisiyor!
    echo [ACILIYOR] Tarayicida aciliyor: http://localhost:9749 ...
    start "" "http://localhost:9749"
    ping 127.0.0.1 -n 2 >nul
    exit /b 0
)

echo [1/2] Web Arayuzu Tarayicida Aciliyor (http://localhost:9749)...
start "" "http://localhost:9749"

echo [2/2] Sunucu Baslatiliyor...
"%BINARY_PATH%"
pause
