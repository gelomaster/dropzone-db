#!/usr/bin/env bash
# Rebuild docs/report.docx and docs/report.pdf from docs/report.md (needs pandoc + LibreOffice)
set -euo pipefail
cd "$(dirname "$0")/../docs"
pandoc report.md -o report.docx --resource-path=.:.. --reference-doc=../scripts/report_style.docx
soffice --headless --convert-to pdf report.docx >/dev/null
echo "built docs/report.docx and docs/report.pdf"
