@echo off
setlocal
tasklist /FI "IMAGENAME eq examscan_ocr.exe" 2>NUL | find /I "examscan_ocr.exe" >NUL
if not "%ERRORLEVEL%"=="0" (
    echo ExamScan OCR is not currently running.
    exit /b 0
)

echo Draining ExamScan OCR Server...
powershell -NoProfile -Command "foreach ($p in 8000..8010) { try { $h = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $p + '/health') -TimeoutSec 1 -ErrorAction Stop; if ($h.engine_name -eq 'v2') { Invoke-RestMethod -Method Post -Uri ('http://127.0.0.1:' + $p + '/v2/jobs/drain-shutdown') -Headers @{'X-API-Key'='ep_admin_master_secret_key_deploy2'} -TimeoutSec 2 -ErrorAction SilentlyContinue | Out-Null; break } } catch {} }" >NUL 2>&1
timeout /t 1 /nobreak >NUL

echo Stopping ExamScan OCR Server...
taskkill /IM examscan_ocr.exe /T /F >NUL 2>&1
echo ExamScan OCR Server stopped.
exit /b 0
