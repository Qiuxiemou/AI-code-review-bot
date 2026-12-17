"""Controlled mutations in other repositories. Never import or execute sample code."""

import ast
import csv
import hashlib
import warnings
from collections import Counter

from io_data import ROOT, write
from predict4 import inputs
from review_core.context_checks import eligible
from review_core.python_review import inspect_python
from review_core.standards import complete

OUT = ROOT / "v8"


def targets(t):
    if isinstance(t, ast.Dict):
        pairs = [
            (x, x.value)
            for x in t.keys
            if isinstance(x, ast.Constant) and type(x.value) is str
        ]
        return "key", pairs
    if isinstance(t, ast.Call):
        return "keyword", [(x, x.arg) for x in t.keywords if x.arg]
    if isinstance(t, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        a = t.args
        return "parameter", [
            (x, x.arg)
            for x in [*a.posonlyargs, *a.args, a.vararg, *a.kwonlyargs, a.kwarg]
            if x
        ]
    return None, []


def candidate(src, digest):
    root = ast.parse(src)
    lines = src.encode().split(b"\n")
    selected = set()
    for t in sorted(
        ast.walk(root),
        key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
    ):
        rule, pairs = targets(t)
        if (
            not rule
            or rule in selected
            or len(pairs) < 2
            or len({v for _, v in pairs}) != len(pairs)
        ):
            continue
        (x, a), (y, b) = pairs[:2]
        if int(digest[-1], 16) % 2:
            x, y, a, b = y, x, b, a
        if rule == "key":
            if x.end_lineno != x.lineno or y.end_lineno != y.lineno:
                continue
            a = lines[x.lineno - 1][x.col_offset : x.end_col_offset]
            b = lines[y.lineno - 1][y.col_offset : y.end_col_offset]
        else:
            a, b = a.encode(), b.encode()
        n = x.lineno
        start = x.col_offset
        line = lines[n - 1]
        if line[start : start + len(a)] != a or a == b:
            continue
        edited = lines[:]
        edited[n - 1] = line[:start] + b + line[start + len(a) :]
        bad = b"\n".join(edited).decode()
        try:
            compile(bad, "<modified>", "exec", dont_inherit=True)
        except SyntaxError as exc:
            if rule == "key" or not any(
                v in str(exc)
                for v in ("duplicate argument", "keyword argument repeated")
            ):
                continue
        else:
            if rule != "key":
                continue
            other = next(
                v
                for v in ast.walk(ast.parse(bad))
                if isinstance(v, ast.Dict)
                and v.lineno == t.lineno
                and v.col_offset == t.col_offset
            )
            values = [
                k.value
                for k in other.keys
                if isinstance(k, ast.Constant) and type(k.value) is str
            ]
            if len(values) == len(set(values)):
                continue
        selected.add(rule)
        yield "py.duplicate_" + rule, n, bad


def scan(path, before, after, kind, n):
    a, b = before.split("\n"), after.split("\n")
    assert len(a) == len(b) and [
        j for j, (x, y) in enumerate(zip(a, b, strict=True), 1) if x != y
    ] == [n]
    patch = f"@@ -{n} +{n} @@\n-{a[n - 1]}\n+{b[n - 1]}"
    fs = [{"filename": path, "patch": patch}]
    u = eligible(fs, {path: after}, None).get(path)
    assert u and n in u.edits, (path, n, patch[:110])
    return any(r == kind and line == n for r, line, _, _ in inspect_python(u))


def run():
    # Confirm the measured code is identical to the implementation fixed before sampling.
    original = (ROOT / "checks/python_first8.py.txt").read_text()
    current = (ROOT / "source/review_core/python_review.py").read_text()
    assert original.split("def imports(")[0] == current.split("def imports(")[0]
    rows = []
    seen = set()
    skipped = 0
    for r, o in inputs():
        if not r["id"].startswith("S"):
            continue
        texts = complete(r["files"], o.get("sources", {}))
        for path, src in sorted(texts.items()):
            if not path.endswith(".py") or not src:
                continue
            digest = hashlib.sha256(src.encode()).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            try:
                compile(src, "<original>", "exec", dont_inherit=True)
            except (ValueError, SyntaxError):
                skipped += 1
                continue
            for kind, n, changed in candidate(src, digest):
                positive = scan(path, src, changed, kind, n)
                negative = scan(path, changed, src, kind, n)
                rows.append(
                    [
                        r["id"],
                        r["repo"],
                        path,
                        digest,
                        kind,
                        n,
                        hashlib.sha256(changed.encode()).hexdigest(),
                        int(positive),
                        int(negative),
                    ]
                )
    OUT.mkdir(exist_ok=True)
    with (OUT / "mutations.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        w = csv.writer(stream)
        w.writerow(
            [
                "编号",
                "仓库",
                "路径",
                "原文哈希",
                "规则",
                "新行",
                "变异哈希",
                "引入时报警",
                "还原后报警",
            ]
        )
        w.writerows(rows)
    counts = Counter(row[4] for row in rows)
    totals = {
        "distinct_files": len(seen),
        "excluded_compile": skipped,
        "tested_files": len({row[3] for row in rows}),
        "prs": len({row[0] for row in rows}),
        "repos": len({row[1] for row in rows}),
        "pairs": len(rows),
        "by_type": dict(counts),
        "TP": sum(row[-2] for row in rows),
        "FP": sum(row[-1] for row in rows),
    }
    write(OUT / "mutations.json", totals)
    print(totals)


if __name__ == "__main__":
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        run()
