#!/usr/bin/env bash
set -euo pipefail
API_KEY="${ADMIN_API_KEY:-ep_admin_master_secret_key_deploy2}"
stopped=0
for port in $(seq 8000 8010); do
  if curl -fsS -m 1 "http://127.0.0.1:${port}/health" >/dev/null 2>&1; then
    echo "Stopping ExamScan OCR on port ${port}..."
    curl -fsS -m 3 -X POST "http://127.0.0.1:${port}/v2/system/exit" \
      -H "Content-Type: application/json" \
      -H "X-API-Key: ${API_KEY}" \
      -d '{"force": false}' >/dev/null 2>&1 || true
    stopped=1
  fi
done
sleep 1
pkill -TERM -f "examscan_ocr" >/dev/null 2>&1 || true
if [ "$stopped" -eq 1 ]; then
  echo "ExamScan OCR stopped."
else
  echo "No running ExamScan OCR instance responded cleanly; sent stop signal."
fi
