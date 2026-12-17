#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
out="$(mktemp -d "$PWD/.review-replay.XXXXXXXX")/run"
printf 'Offline replay directory: %s\n' "$out"
python bench/prepare.py "$out"
bash "$out/reproduce.sh"
for report in summary.json matches.csv; do
    cmp "$out/v10/$report" "bench/reports/$report"
done
printf 'Verified V10 reports in %s/v10\n' "$out"
