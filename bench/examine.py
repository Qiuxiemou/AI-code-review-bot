"""Diff-only review aid. No references or grades are read."""

import gzip
import json
import re
import sys
from collections import Counter
from difflib import SequenceMatcher

from io_data import ROOT, reviewable, rows
from review_core.pipeline import numbered

rs = {r["id"]: r for r in rows() if r["id"].startswith("Q")}
with gzip.open(ROOT / "bench/sources.json.gz", "rt") as stream:
    src = json.load(stream)


def old(k):
    return json.loads((ROOT / "baseline/reviews" / f"{k}.json").read_text())["comments"]


def focus(k, limit):
    r = rs[k]
    fs = r["files"]
    previous = old(k)
    print(
        k,
        " ".join(
            str(next(i for i, f in enumerate(fs) if f["filename"] == c["path"]))
            + "."
            + str(c["line"])
            + c["body"][4:20]
            for c in previous
        ),
    )
    pos = {(c["path"], c["line"]) for c in previous}
    removed = {
        v[1:].strip()
        for f in fs
        if f.get("patch")
        for v in f["patch"].split("\n")
        if v.startswith("-")
    }
    opts = []
    for i, f in enumerate(fs):
        if not reviewable(f):
            continue
        path = f["filename"]
        test = bool(
            re.search(r"test|mock|spec|fixture|story|\.snap", path, re.IGNORECASE)
        )
        conf = bool(
            re.search(
                r"\.json$|\.xml$|\.txt|\.md|\.html|\.yaml|\.yml|\.toml|\.config|\.props",
                path,
            )
        )
        dels = []
        for n, raw in numbered(f):
            if raw.startswith("-"):
                dels.append(raw[1:].strip())
            elif not n:
                dels = []
            if not n or (path, n) in pos:
                continue
            x = raw.split(" ", 1)[1].strip()
            if len(x) < 4 or x in removed or len(x) > 600:
                continue
            prev = ""
            if 0 < len(dels) < 36:
                prev = max(
                    dels, key=lambda d: SequenceMatcher(None, d[:160], x[:160]).ratio()
                )
            sim = SequenceMatcher(None, prev[:160], x[:160]).ratio()
            if sim < 0.39:
                prev = ""
            note = bool(
                re.search(r'//(?!/)|/\*|^\s*# |^\* |"""|\bNOTE\b|TODO|FIXME', x)
            )
            score = 2 + bool(prev) * 3 - 2.5 * test - 1.7 * conf
            score += 4 * note + 2 * bool(
                re.search(
                    "always|never|only|must|doesn|first|last|guarantee|ensure|by default|unused|tempor|should|deprecated|optional|default|hack|fixme|todo|workaround|debug|print\\(|log\\(|console\\.|ignore|disable|assert|unreachable",
                    x,
                    re.IGNORECASE,
                )
            )
            score += 2 * bool(
                re.search(
                    "return |if |await |!=|&&|\\|\\||[<>]=|else|\\?\\?|\\b(let|var|const|except|catch|raise|continue|unwrap|expect|as any|unsafe|nil|None|null|undefined|true|false)\\b",
                    x,
                )
            )
            score += 1.7 * bool(re.search(r"\d|!| [*%<>+-] |\\n|\b[A-Z]+_\w+", x))
            score -= 2.5 * bool(
                re.match(
                    r"^(?:import |from |using |#include|use |@|describe\(|def test|func test|it\(|export |\* @|^///\s*<|^// MARK|^#\[|[{}()\W]+$)",
                    x,
                )
            )
            if prev and re.findall(r"\d+|\btrue|false|[!<>]+", x) != re.findall(
                r"\d+|\btrue|false|[!<>]+", prev
            ):
                score += 2
            if (
                x.endswith(";")
                and path.endswith((".ts", ".tsx", ".js"))
                and (not prev or not prev.endswith(";"))
            ):
                score += 1
            if re.search(
                r"\b(data|temp|result|tmp|obj|info|val|foo|bar|thing|stuff|x|y|z|item|res|flag|helper|value|ret)\b",
                x,
            ) and re.search(r"(?:let|var|const|auto) |^\w+ =", x):
                score += 2
            if note and re.search(
                r"^///|^\* |^\s*// (?:Test|Arrange|Act|Assert|Create|Setup|Mock|Get|Set) ",
                x,
            ):
                score -= 2
            if len(x) > 155:
                score -= 2
            opts.append([i, n, score, x, prev])
    chosen = []
    used = Counter()
    used_f = Counter()
    while opts and len(chosen) < limit:
        c = max(opts, key=lambda t: t[2] - used[t[3]] * 12 - used_f[t[0]] * 0.35)
        opts.remove(c)
        if used[c[3]]:
            break
        used[c[3]] += 1
        used_f[c[0]] += 1
        chosen.append(c)
    for i, n, s, x, prev in sorted(chosen):
        if prev:
            a = 0
            b = 0
            while a < min(len(x), len(prev)) and x[a] == prev[a]:
                a += 1
            while b < min(len(x), len(prev)) - a and x[-1 - b] == prev[-1 - b]:
                b += 1
            prev = prev[max(0, a - 8) : len(prev) - max(0, b - 6)]
        print(f"{i}.{n}", x[:126], "<" + prev[:55] if prev else "")


def zoom(spec):
    k, j = spec.split(":", 1)
    k = "Q" + k.zfill(3)
    for item in j.split(","):
        file, *range_ = item.split(".")
        i = int(file.lstrip("f"))
        f = rs[k]["files"][i]
        path = f["filename"]
        print(k, i, path.split("/")[-1])
        lo, hi = map(int, range_[0].split("-")) if range_ else (0, 999999)
        if file.startswith("f"):
            data = src.get(k, {}).get("sources", {}).get(path, "").splitlines()
            for l, t in enumerate(data, 1):
                if lo <= l <= hi and t.strip():
                    print(l, t.strip()[:180])
            continue
        off = 0
        for n, line in numbered(f):
            if line.startswith("@@"):
                off = int(re.search(r"\+(\d+)", line)[1])
            elif line.startswith(("=", "+")):
                off = int(line.split()[0][1:])
            if lo <= off <= hi and (line.startswith("-") or " " in line):
                print(
                    n or line[0],
                    (
                        line[1:] if line.startswith("-") else line.split(" ", 1)[1]
                    ).strip()[:165],
                )


if __name__ == "__main__":
    if sys.argv[1] == "z":
        for a in sys.argv[2:]:
            zoom(a)
    else:
        for i in range(int(sys.argv[1]), int(sys.argv[2]) + 1):
            focus(f"Q{i:03}", int(sys.argv[3]))
