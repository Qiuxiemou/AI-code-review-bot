#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$PWD/bench:$PWD/source"
python -m pytest -p no:cacheprovider tests -q
python bench/generate.py
python bench/run.py
sha256sum -c results.sha256
if [ "${RECOMPUTE_LINT:-0}" = "1" ]; then
  python bench/lint4.py --out v4/diagnostics-fresh.json
  cmp bench/diagnostics.json v4/diagnostics-fresh.json
fi
python bench/predict4.py
sha256sum -c checks/locked4.sha256
python bench/release4.py
python bench/score4.py
sha256sum -c v4.sha256
if [ "${RECOMPUTE_LINT:-0}" = "1" ]; then
  python bench/native5.py v5/native-fresh.json
  cmp bench/native5.json v5/native-fresh.json
fi
python bench/predict5.py
sha256sum -c checks/frozen5.sha256
python bench/score5.py
sha256sum -c v5.sha256
python bench/predict6.py
sha256sum -c checks/frozen6.sha256
python bench/score6.py
python bench/controls6.py
sha256sum -c v6.sha256
sha256sum -c checks/external7.sha256
python bench/external7.py
python bench/predict7.py
sha256sum -c checks/frozen7.sha256
python bench/score7.py
python bench/controls7.py
sha256sum -c v7.sha256
sha256sum -c checks/python8.sha256
python bench/mutations8.py
python bench/predict8.py
sha256sum -c checks/frozen8.sha256
python bench/score8.py
python bench/controls8.py
python bench/gaps8.py
sha256sum -c v8.sha256
sha256sum -c checks/python9.sha256
python bench/mutations9.py
python bench/predict9.py
sha256sum -c checks/frozen9.sha256
python bench/score9.py
python bench/controls9.py
python bench/gaps9.py
sha256sum -c v9.sha256
python bench/predict10.py
sha256sum -c checks/frozen10.sha256
sha256sum -c checks/scoring10.sha256
python bench/score10.py
python bench/controls10.py
python bench/gaps10.py
python bench/locations10.py
sha256sum -c v10.sha256
