"""Differential hints from isolated Python and TS tools. No model invocations or labels."""

import hashlib
import json
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from io_data import ROOT, added_lines, write
from predict4 import inputs
from review_core.evidence import preimage
from review_core.standards import complete

TS_CODES = {
    "1005",
    "1009",
    "1109",
    "1117",
    "1128",
    "1136",
    "1146",
    "1155",
    "1162",
    "1184",
    "1200",
    "1308",
    "1345",
    "18047",
    "18048",
    "2300",
    "2322",
    "2345",
    "2349",
    "2355",
    "2365",
    "2366",
    "2367",
    "2393",
    "2448",
    "2454",
    "2451",
    "2488",
    "2531",
    "2532",
    "2533",
    "2538",
    "2540",
    "2554",
    "2558",
    "2588",
    "2695",
    "2722",
    "2774",
    "2783",
    "2801",
    "2814",
    "2870",
    "2871",
    "2872",
    "2873",
    "7027",
}


def python_lint(paths):
    if not paths:
        return {}
    with tempfile.TemporaryDirectory() as tmp:
        for name, src in paths:
            (Path(tmp) / name).write_text(src)
        proc = subprocess.run(
            [
                "ruff",
                "check",
                "--no-cache",
                "--isolated",
                "--target-version",
                "py312",
                "--select",
                "F404,F601,F602,F621,F622,F631,F632,F634,F701,F702,F704,F706,F707,F811,F821,F822,F823,B012,B014,B015,B016,B018,B020,B023,B025,B030,B031,B032,B033,B909,SIM101,PLE",
                "--output-format",
                "json",
                ".",
            ],
            cwd=tmp,
            capture_output=True,
            timeout=90,
            check=False,
        )
        if proc.returncode not in (0, 1):
            raise RuntimeError(proc.stderr)
        out = {name: [] for name, _ in paths}
        for d in json.loads(proc.stdout):
            out[Path(d["filename"]).name].append(
                [d["location"]["row"], d["code"], d["message"][:200]]
            )
        return out


def run():
    assert subprocess.check_output(["ruff", "--version"]).strip() == b"ruff 0.17.7"
    py, js, manifest = [], [], []
    for r, o in inputs():
        texts = complete(r["files"], o.get("sources"))
        for i, f in enumerate(r["files"]):
            p = f["filename"]
            if p not in texts:
                continue
            ext = Path(p).suffix
            if ext not in (
                ".py",
                ".ts",
                ".tsx",
                ".js",
                ".jsx",
                ".mjs",
                ".cjs",
            ) or p.endswith(".d.ts"):
                continue
            body = texts[p]
            old = preimage(f, body)
            if old is None:
                continue
            names = [f"{r['id']}_{i}_{s}{ext}" for s in ("old", "new")]
            dest = py if ext == ".py" else js
            if old:
                dest.append((names[0], old))
            dest.append((names[1], body))
            manifest.append(
                (r["id"], p, body, {n for _, n, _ in added_lines([f])}, *names)
            )
    ts = subprocess.run(
        ["node", str(ROOT / "tooling/typescript.cjs")],
        input=json.dumps(js).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=180,
    )
    raw = python_lint(py) | json.loads(ts.stdout)
    result = {}
    for k, p, body, allowed, a, b in manifest:
        known = Counter((code, msg) for _, code, msg in raw.get(a, []))
        diags = []
        for n, code, msg in raw[b]:
            if code.startswith("TS") and code[2:] not in TS_CODES:
                continue
            if known[code, msg]:
                known[code, msg] -= 1
            elif n in allowed:
                diags.append([n, code, msg])
        result.setdefault(k, {})[p] = {
            "sha256": hashlib.sha256(body.encode()).hexdigest(),
            "before": a in raw,
            "items": sorted(diags),
        }
    return result


if __name__ == "__main__":
    import sys

    data = run()
    write(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "bench/native5.json", data)
    print(
        "Files checked",
        sum(len(v) for v in data.values()),
        "diagnostics",
        sum(len(f["items"]) for files in data.values() for f in files.values()),
    )
