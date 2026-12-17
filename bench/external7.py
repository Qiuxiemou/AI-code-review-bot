"""Static, data-only import from ESLint RuleTester suites. No fixture is executed."""

import ast
import csv
import hashlib
import json
from collections import Counter

from io_data import ROOT, write
from review_core.js_diagnostics import RULES, check
from review_core.language_checks import Parser, field, language, val, walk

FIX = ROOT / "bench/eslint"
OUT = ROOT / "v7"


def extract(rule):
    src = (FIX / (rule + ".js.txt")).read_bytes()
    expected = json.loads((FIX / "blobs.json").read_text())[
        "tests/lib/rules/" + rule + ".js"
    ]
    assert (
        hashlib.sha1(b"blob " + str(len(src)).encode() + b"\0" + src).hexdigest()
        == expected
    )
    tree = Parser(language(".js")).parse(src)
    assert not tree.root_node.has_error
    counts = Counter()
    cases = {}
    for t in walk(tree.root_node):
        if t.type != "pair" or field(t, "key") not in ("valid", "invalid"):
            continue
        group = field(t, "key")
        arr = t.child_by_field_name("value")
        assert arr.type == "array"
        for item in arr.named_children:
            if item.type == "comment":
                continue
            code = item
            counts["raw"] += 1
            if item.type == "object":
                pairs = {
                    field(p, "key"): p.child_by_field_name("value")
                    for p in item.named_children
                    if p.type == "pair"
                }
                if "options" in pairs and val(pairs["options"]) not in ("[]", "[{}]"):
                    counts["configured"] += 1
                    continue
                code = pairs.get("code")
            if code and code.type == "string":
                text = ast.literal_eval(val(code))
            elif (
                code
                and code.type == "template_string"
                and not any(
                    s.type == "template_substitution" for s in code.named_children
                )
            ):
                text = ast.literal_eval('"""' + val(code)[1:-1] + '"""')
            else:
                counts["dynamic"] += 1
                continue
            if text in cases:
                assert cases[text][0] == group
                counts["repeated"] += 1
            else:
                cases[text] = (group, item.start_point.row + 1)
    assert (
        cases
        and len(cases) + counts["configured"] + counts["dynamic"] + counts["repeated"]
        == counts["raw"]
    )
    return cases, counts


def run(check=check, name_prefix="external"):
    OUT.mkdir(exist_ok=True)
    rows = []
    stats = {}
    totals = Counter()
    for rule in RULES:
        cases, s = extract(rule)
        for code, (group, n) in cases.items():
            root = Parser(language(".js")).parse(code.encode()).root_node
            alert = any(name == rule for name, *_ in check(root))
            s["parse_error"] += int(root.has_error)
            ref = group == "invalid"
            result = ("TP" if ref else "FP") if alert else ("FN" if ref else "TN")
            s[result] += 1
            rows.append(
                (
                    rule,
                    n,
                    group,
                    int(alert),
                    result,
                    hashlib.sha256(code.encode()).hexdigest(),
                )
            )
        stats[rule] = dict(s)
        totals.update(s)
    with (OUT / (name_prefix + ".csv")).open(
        "w", encoding="utf-8-sig", newline=""
    ) as f:
        writer = csv.writer(f)
        writer.writerow(
            ["规则", "原测试文件行号", "上游预期", "触发", "结果", "代码SHA256"]
        )
        writer.writerows(rows)
    s = totals
    stats["all"] = dict(
        s,
        count=len(rows),
        recall=round(100 * s["TP"] / (s["TP"] + s["FN"]), 2),
        precision=round(100 * s["TP"] / (s["TP"] + s["FP"]), 2),
        f1=round(200 * s["TP"] / (2 * s["TP"] + s["FP"] + s["FN"]), 2),
    )
    write(OUT / (name_prefix + ".json"), stats)
    print(name_prefix, stats["all"])


if __name__ == "__main__":
    import importlib.util

    # Keep the first-pass implementation byte-identical, with its original relative imports.
    spec = importlib.util.spec_from_file_location(
        "review_core.js_first7", ROOT / "bench/js_first7.py"
    )
    first = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(first)
    assert first.RULES == RULES
    run(first.check, "external_first")
    run()
