@echo off
setlocal
set "APP_DIR=%~dp0"
set "EXE_PATH=%APP_DIR%examscan_ocr.exe"

if not exist "%EXE_PATH%" (
    echo [ERROR] examscan_ocr.exe not found in "%APP_DIR%".
    pause
    exit /b 1
)

rem If already running, let desktop_launcher discover the active ExamScan port (8000-8010) and open /ui/
tasklist /FI "IMAGENAME eq examscan_ocr.exe" 2>NUL | find /I "examscan_ocr.exe" >NUL
if "%ERRORLEVEL%"=="0" (
    start "ExamScan OCR Browser" /MIN "%EXE_PATH%"
    exit /b 0
)

echo Starting ExamScan OCR Server... (Loading AI/OCR models, browser opens automatically)
start "ExamScan OCR Server" /MIN "%EXE_PATH%"
exit /b 0
