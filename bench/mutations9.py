"""Counterexamples sampled by source order. Compare with isolated Ruff on each full file."""

import ast
import csv
import hashlib
import json
import subprocess
import sys
import warnings

from io_data import ROOT, write
from predict4 import inputs
from review_core.context_checks import eligible
from review_core.python_conditions import conditions

OUT = ROOT / "v9"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def oracle(text):
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--isolated",
            "--no-cache",
            "--select",
            "F631,F634,F632",
            "--output-format",
            "json",
            "-",
        ],
        input=text.encode(),
        check=False,
        capture_output=True,
    )
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr)
    return {(x["code"], x["location"]["row"]) for x in json.loads(proc.stdout)}


def propose(text):
    lines = text.encode().split(b"\n")
    for t in sorted(
        ast.walk(ast.parse(text)),
        key=lambda t: (getattr(t, "lineno", 0), getattr(t, "col_offset", 0)),
    ):
        if isinstance(t, (ast.If, ast.Assert)) and not isinstance(t.test, ast.Tuple):
            code = "F631" if isinstance(t, ast.Assert) else "F634"
            e = t.test
            if t.lineno != e.lineno or e.lineno != e.end_lineno:
                continue
            x, y = e.col_offset, e.end_col_offset
            rep = b"(" + lines[e.lineno - 1][x:y] + b",)"
        elif (
            isinstance(t, ast.Compare)
            and len(t.ops) == 1
            and isinstance(t.ops[0], (ast.Eq, ast.NotEq))
            and t.lineno == t.end_lineno
        ):
            if not any(
                isinstance(v, ast.Constant)
                and type(v.value) in (int, float, str, bytes)
                for v in [t.left, *t.comparators]
            ):
                continue
            code = "F632"
            x, y = t.left.end_col_offset, t.comparators[0].col_offset
            if lines[t.lineno - 1][x:y].strip() not in (b"==", b"!="):
                continue
            rep = b" is " if isinstance(t.ops[0], ast.Eq) else b" is not "
        else:
            continue
        n = t.lineno
        bad = lines.copy()
        bad[n - 1] = bad[n - 1][:x] + rep + bad[n - 1][y:]
        out = b"\n".join(bad).decode()
        try:
            compile(out, "<mutation>", "exec", dont_inherit=True)
        except SyntaxError:
            continue
        yield code, n, out


def detect(p, old, new, n, code):
    patch = (
        f"@@ -{n} +{n} @@\n-" + old.split("\n")[n - 1] + "\n+" + new.split("\n")[n - 1]
    )
    u = eligible([{"filename": p, "patch": patch}], {p: new}, None)[p]
    return int(
        any(rule == "py." + code and line == n for rule, line, *_ in conditions(u))
    )


def run():
    seen = set()
    rows = []
    for r, _ in inputs():
        if not r["id"].startswith("S"):
            continue
        for p, u in eligible(r["files"], {}, None).items():
            if not p.endswith(".py") or digest(u.text) in seen:
                continue
            try:
                compile(u.text, "<input>", "exec", dont_inherit=True)
            except SyntaxError:
                continue
            seen.add(digest(u.text))
            base = oracle(u.text)
            selected = set()
            for code, n, other in propose(u.text):
                if code in selected or (code, n) in base:
                    continue
                if oracle(other) - base != {(code, n)}:
                    continue
                selected.add(code)
                yes = detect(p, u.text, other, n, code)
                no = detect(p, other, u.text, n, code)
                rows.append(
                    [
                        r["id"],
                        r["repo"],
                        p,
                        n,
                        code,
                        yes,
                        no,
                        digest(u.text),
                        digest(other),
                    ]
                )
                if len(selected) == 3:
                    break
    with (OUT / "mutations.csv").open("w", encoding="utf-8-sig", newline="") as fp:
        wr = csv.writer(fp)
        wr.writerow(
            [
                "编号",
                "仓库",
                "文件",
                "行号",
                "Ruff规则",
                "引入后命中",
                "还原后报警",
                "原始SHA256",
                "变异SHA256",
            ]
        )
        wr.writerows(rows)
    report = {
        "files_seen": len(seen),
        "files": len({r[-2] for r in rows}),
        "repos": len({r[1] for r in rows}),
        "prs": len({r[0] for r in rows}),
        "pairs": len(rows),
    }
    for category in ("F631", "F632", "F634"):
        part = [r for r in rows if r[4] == category]
        report[category] = [len(part), sum(r[5] for r in part), sum(r[6] for r in part)]
    print(report)
    write(OUT / "mutations.json", report)


if __name__ == "__main__":
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        run()
