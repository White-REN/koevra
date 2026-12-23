@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYW=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if exist "%PYW%" (
    start "" "%PYW%" app.py
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        start "" py -3 app.py
    ) else (
        start "" python app.py
    )
)
