@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "config.ini" (
    echo [提示] 未找到 config.ini。
    echo 请先从 V1 或 OneNET_Arduino_USB_Gateway 复制 config.ini 到当前目录。
    pause
    exit /b 1
)
py web_app.py
if errorlevel 1 (
    echo.
    echo 启动失败，请查看上方报错信息。
    pause
)
