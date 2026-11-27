@echo off
setlocal
set "APP_DIR=%~dp0"
set "EXE_PATH=%APP_DIR%examscan_ocr.exe"

if not exist "%EXE_PATH%" (
    echo [ERROR] examscan_ocr.exe not found in "%APP_DIR%".
    pause
    exit /b 1
)

rem If already running, let desktop_launcher open /ui/ in the browser and exit
tasklist /FI "IMAGENAME eq examscan_ocr.exe" 2>NUL | find /I "examscan_ocr.exe" >NUL
if "%ERRORLEVEL%"=="0" (
    start "" "http://127.0.0.1:8000/ui/"
    exit /b 0
)

start "ExamScan OCR Server" /MIN "%EXE_PATH%"
exit /b 0
