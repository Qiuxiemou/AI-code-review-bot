"""Recompute trusted tool diagnostics. No checkout, repository config or plugin executes."""

import argparse
import gzip
import hashlib
import json
import shutil
import subprocess
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

from io_data import ROOT, rows, write
from review_core.standards import complete


def changed(text, formatted):
    left = text.splitlines()
    for kind, i, j, k, h in SequenceMatcher(
        None, left, formatted.splitlines(), autojunk=False
    ).get_opcodes():
        if kind == "replace":
            for p in range(i, j):
                if left[p].strip():
                    yield p + 1, left[p], h - k > j - i


def run(exe, *args, stdin=None):
    p = subprocess.run(
        [str(exe), *args],
        input=stdin,
        capture_output=True,
        encoding="utf8",
        timeout=30,
        check=False,
    )
    if p.returncode not in (0, 1) or not p.stdout:
        raise ValueError((args, p.stderr[-250:]))
    return p.stdout


def js_lint(tmp, exe, src, ext, info):
    path = tmp / ("input" + ext)
    path.write_text(src)
    config = tmp / "biome.json"
    config.write_text(
        json.dumps(
            {
                "formatter": info.get("biome", {}),
                "javascript": {
                    "parser": {"unsafeParameterDecoratorsEnabled": True},
                    "formatter": info.get("biome_js", {}),
                },
            }
        )
    )
    args = ["--config-path=" + str(config)]
    checks = ["noUnusedImports"]
    if "biome" in info:
        checks.extend(["noUnusedVariables", "noUnusedFunctionParameters"])
    report = json.loads(
        run(
            exe,
            "lint",
            "--max-diagnostics=none",
            "--reporter=json",
            *args,
            *("--only=correctness/" + k for k in checks),
            str(path),
        )
    )
    if any(d["category"] == "parse" for d in report["diagnostics"]):
        return
    for d in report["diagnostics"]:
        category = d["category"].split("/")[-1]
        if category not in checks:
            continue
        offset = d["location"]["span"][0]
        n = src.encode().count(b"\n", 0, offset) + 1
        what = {
            "noUnusedImports": "导入",
            "noUnusedVariables": "变量",
            "noUnusedFunctionParameters": "形参",
        }[category]
        yield [
            "web6" if "biome" in info else "flow12",
            n,
            f"Biome 的 {category} 检查发现未使用的{what}，请移除或修正相应引用。",
            category,
        ]
    if "biome" in info:
        formatted = run(
            exe, "format", *args, "--stdin-file-path=" + str(path), stdin=src
        )
        for n, line, wrap in changed(src, formatted):
            if len(line) > 110 and wrap:
                yield [
                    "web3",
                    n,
                    f"该行有 {len(line)} 个字符，Biome 按 110 列设置会拆行，请按格式化结果调整。",
                    "wrap",
                ]
            elif line.startswith("\t"):
                yield [
                    "web3",
                    n,
                    "此处使用了制表符，请按 Biome 配置使用两个空格缩进。",
                    "indent",
                ]


def py_lint(exe, src):
    args = [
        "--isolated",
        "--no-cache",
        "--target-version",
        "py312",
        "--line-length",
        "120",
        "--stdin-filename",
        "input.py",
    ]
    checks = json.loads(
        run(
            exe,
            "check",
            *args,
            "--select",
            "F401,F811,F841,I001",
            "--output-format",
            "json",
            "-",
            stdin=src,
        )
    )
    for d in checks:
        reason = {
            "F401": "移除未使用的导入",
            "F811": "消除重复定义",
            "F841": "移除未使用的赋值并保留必要的副作用",
            "I001": "将导入按标准库、第三方库和本地模块分组排序",
        }.get(d["code"])
        if reason:
            yield [
                "py2",
                d["location"]["row"],
                f"Ruff 报告 {d['code']}，请{reason}。",
                d["code"],
            ]
    formatted = run(exe, "format", *args, "-", stdin=src)
    for n, line, wrap in changed(src, formatted):
        if len(line) > 120 and wrap:
            yield [
                "py2",
                n,
                "该行超过 120 列，Ruff 会将表达式拆成多行，请按格式化结果调整。",
                "wrap",
            ]


def build(exe, ruff):
    assert "2.3.10" in run(exe, "--version")
    assert "0.17.7" in run(ruff, "--version")
    meta = json.loads(gzip.decompress((ROOT / "bench/standards.json.gz").read_bytes()))[
        "index"
    ]
    context = json.loads(
        gzip.decompress((ROOT / "bench/context4.json.gz").read_bytes())
    )
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        for r in rows():
            k = r["id"]
            if k not in meta:
                continue
            for p, src in complete(r["files"], context[k]["sources"]).items():
                if (
                    r["repo"] in ("cal.com", "prefect")
                    and p.endswith((".ts", ".tsx", ".js", ".jsx"))
                    and not p.endswith(".d.ts")
                    and not p.startswith(
                        (
                            "apps/api/v1/tests/",
                            "apps/api/v1/templates/",
                            "packages/prisma/zod/",
                            "packages/prisma/enums/",
                        )
                    )
                ):
                    items = list(js_lint(Path(tmp), exe, src, Path(p).suffix, meta[k]))
                elif r["repo"] == "dify" and p.endswith(".py"):
                    items = list(py_lint(ruff, src))
                else:
                    continue
                out.setdefault(k, {})[p] = {
                    "sha256": hashlib.sha256(src.encode()).hexdigest(),
                    "items": items,
                }
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--biome", type=Path, default=ROOT / "tooling/node_modules/.bin/biome"
    )
    parser.add_argument("--out", type=Path, default=ROOT / "bench/diagnostics.json")
    args = parser.parse_args()
    data = build(args.biome.absolute(), shutil.which("ruff"))
    print("linted", sum(map(len, data.values())))
    write(args.out, data)
