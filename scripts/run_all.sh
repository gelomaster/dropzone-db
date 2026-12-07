#!/usr/bin/env bash
# Reproduce every experiment and chart in this repository.
# Assumes: docker compose up -d   and   pip install -r requirements.txt
set -euo pipefail
cd "$(dirname "$0")/.."

python data/generate_data.py --sample-dir data/sample
rm -f results/*.csv results/crash_*.json

python -m dropzone.anomalies
python -m dropzone.loadtest drop --all --buyers 100 250 500 1000 2000 --trials 3
python -m dropzone.loadtest throughput --all --clients 4 8 16 32 64 128 --seconds 5 --trials 3
python -m dropzone.loadtest deadlock --clients 4 8 16 32 64 --seconds 5 --trials 3
python -m dropzone.index_bench
python -m dropzone.crash_test --mode autocommit
python -m dropzone.crash_test --mode txn
python -m dropzone.charts
python -m dropzone.stats_tests
echo "done. see results/ and results/charts/"
