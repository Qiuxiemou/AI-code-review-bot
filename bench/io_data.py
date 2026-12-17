import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "source"))
from review_core.diff_parser import added_lines, review_changes, reviewable

__all__ = [
    "ROOT",
    "added_lines",
    "review_changes",
    "reviewable",
    "rows",
    "size",
    "write",
]


def rows():
    with gzip.open(ROOT / "bench/snapshots.jsonl.gz", "rt", encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def size(row):
    return sum(
        len(v)
        for f in row["files"]
        if reviewable(f)
        for v in f["patch"].split("\n")
        if v.startswith(("+", "-"))
    )


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
