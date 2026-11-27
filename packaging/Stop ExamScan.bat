@echo off
setlocal
tasklist /FI "IMAGENAME eq examscan_ocr.exe" 2>NUL | find /I "examscan_ocr.exe" >NUL
if not "%ERRORLEVEL%"=="0" (
    echo ExamScan OCR is not currently running.
    exit /b 0
)

echo Stopping ExamScan OCR Server...
taskkill /IM examscan_ocr.exe /T /F >NUL 2>&1
echo ExamScan OCR Server stopped.
exit /b 0
