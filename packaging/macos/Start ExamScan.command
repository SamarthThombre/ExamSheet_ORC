#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -d "$SCRIPT_DIR/ExamScan OCR.app" ]; then
  open "$SCRIPT_DIR/ExamScan OCR.app"
elif [ -d "/Applications/ExamScan OCR.app" ]; then
  open "/Applications/ExamScan OCR.app"
else
  echo "ExamScan OCR.app not found next to this script or in /Applications."
  exit 1
fi
