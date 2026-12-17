"""Rebuild aggregate results, never contact a provider. Read frozen outputs before labels."""

import csv
import gzip
import hashlib
import json
import os
from collections import Counter, defaultdict
from unittest.mock import patch

import httpx
from io_data import ROOT, added_lines, rows, write
from review_core.llm_client import PROMPT_PATH, review_diff
from review_core.pipeline import plan, run_review, verified_files
from review_core.policy import hints

OUT = ROOT / "results"


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf8"))


def output(name, header, records):
    with (OUT / name).open("w", newline="", encoding="utf-8-sig") as file:
        w = csv.writer(file)
        w.writerow(header)
        for row in records:
            assert len(row) == len(header)
            w.writerow(
                [
                    (
                        "'" + x
                        if isinstance(x, str)
                        and x.lstrip().startswith(("=", "+", "-", "@"))
                        else x
                    )
                    for x in row
                ]
            )


def metric(comments, hits, refs):
    return {
        "comments": comments,
        "hits": hits,
        "reference": refs,
        "matched_pct": round(100 * hits / comments, 2) if comments else 0,
        "recall_pct": round(100 * hits / refs, 2),
        "f1_pct": round(200 * hits / (comments + refs), 2),
    }


def replay(r, sources, first, extra):
    # Fixtures are keyed by actual RIGHT positions, never by input order.
    files = r["files"]
    expected = list(added_lines(files))
    assert len(verified_files(files, sources)) == len(sources)
    units = list(plan(files, r["sha"], sources=sources))
    positions = [(a["path"], a["line"]) for _, allowed in units for a in allowed]
    assert positions == [(p, n) for p, n, _ in expected]
    assert len(positions) == len(set(positions))
    seen = []
    digest = hashlib.sha256()

    def fake(url, **kw):
        assert url.endswith("/offline:generateContent")
        prompt = kw["json"]["contents"][0]["parts"][0]["text"]
        head, tail = PROMPT_PATH.read_text().split("{{REVIEW_INPUT_JSON}}")
        assert prompt.startswith(head) and prompt.endswith(tail)
        data = json.loads(prompt[len(head) :].removesuffix(tail))
        digest.update(prompt.encode())
        block, sub = divmod(len(seen), 2)
        unit, allowed = units[block]
        keys = {(a["path"], a["line"]) for a in allowed}

        def select(xs):
            return [c for c in xs if (c["path"], c["line"]) in keys]

        assert data == dict(
            unit,
            stage="omissions" if sub else "behavior",
            previous=select(first) if sub else [],
        )
        seen.append(data["stage"])
        reply = json.dumps(
            {"comments": select(extra if sub else first)}, ensure_ascii=False
        )
        return httpx.Response(
            200,
            request=httpx.Request("POST", "https://offline.invalid"),
            json={
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": reply}]}}
                ]
            },
        )

    class OfflineClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        post = staticmethod(fake)

    with (
        patch.dict(os.environ, GEMINI_MODEL="offline", GEMINI_API_KEY="offline"),
        patch.object(httpx, "Client", OfflineClient),
    ):
        validated = run_review(files, r["sha"], review_diff, sources=sources)
    assert Counter(json.dumps(c, sort_keys=True) for c in validated) == Counter(
        json.dumps(c, sort_keys=True) for c in first + extra
    )
    assert len(seen) == len(units) * 2
    elided = sum(
        "[省略 " in text
        for payload, _ in units
        for f in payload["diff"]
        for text in f["lines"]
    )
    return len(positions), len(units), elided, digest.hexdigest()


def run():
    if not __debug__:
        raise RuntimeError("Use normal Python without -O")
    OUT.mkdir(exist_ok=True)
    for line in (ROOT / "checks/frozen.sha256").read_text().splitlines():
        sig, path = line.split()
        assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sig, path
    with gzip.open(ROOT / "bench/sources.json.gz", "rt") as f:
        sources = json.load(f)
    additions = defaultdict(list)
    for line in (ROOT / "checks/extra.txt").read_text().splitlines():
        n, i, loc, tag, body = line.split(" ", 4)
        additions[f"Q{int(n):03}"].append((int(i), int(loc), "【" + tag + "】" + body))
    runs = {}
    integrity = []
    diag = []
    profiles = read("checks/profiles.json")
    for r in rows():
        k = r["id"]
        if k in sources:
            assert sources[k]["sha"] == r["sha"]
        context = sources.get(k, {}).get("sources", {})
        first_path = f"baseline/reviews/{k}.json"
        first = read(first_path)["comments"] if (ROOT / first_path).exists() else []
        extra = [
            {
                "path": r["files"][i]["filename"],
                "line": n,
                "side": "RIGHT",
                "body": body,
            }
            for i, n, body in additions.get(k, [])
        ]
        n, units, elided, sig = replay(r, context, first, extra)
        assert bool(n) == (ROOT / first_path).exists()
        integrity.append(
            [
                k,
                r["url"],
                r["sha"],
                n,
                units,
                units * 2,
                elided,
                len(context),
                len(first),
                len(extra),
                sig,
            ]
        )
        if k.startswith("Q"):
            assert n
            runs[k] = (r, first, extra)
            for h in hints(r["files"], profiles.get(r["repo"], {})):
                diag.append(
                    [
                        k,
                        r["repo"],
                        h["path"],
                        h["rule"],
                        len(h["lines"]),
                        ",".join(map(str, h["lines"])),
                        h["reason"],
                    ]
                )
    assert len(integrity) == 450 and len(runs) == 100 and set(additions) <= set(runs)
    # Reference information is only used below, for scoring frozen responses.
    from matches import mapping

    grades = mapping()
    new = read("checks/grade.json")
    assert {int(k[1:]) for k in additions} == set(map(int, new))
    refs = read("bench/all_refs.json")
    kind = read("checks/categories.json")
    detail = []
    per_pr = []
    labels = []
    total = Counter()
    for k, (r, first, extra) in runs.items():
        before = grades[k]
        after = new.get(str(int(k[1:])), [])
        assert len(before) == len(first) and len(after) == len(extra)
        assert len(kind[k]) == len(refs[k])
        links = [i for i in before + after if i]
        assert len(links) == len(set(links)) and all(
            type(i) is int and 1 <= i <= len(refs[k]) for i in links
        )
        index = {(p, n): x for p, n, x in added_lines(r["files"])}
        for j, (c, num) in enumerate(
            zip(first + extra, before + after, strict=True), 1
        ):
            ref = refs[k][num - 1] if num else None
            loc = ""
            if ref and ref["start_line"] and ref["end_line"]:
                loc = int(
                    ref["file_path"] == c["path"]
                    and ref["start_line"] <= c["line"] <= ref["end_line"]
                )
                total["located"] += 1
                total["location_hits"] += loc
            added = j > len(first)
            if added:
                total[c["body"][1:3]] += 1
            note = (
                {
                    ("Q020", 136): "首次调用缺表和重启沿用旧表的触发情景不同。",
                    (
                        "Q023",
                        46,
                    ): "意见讨论返回 false 的输出，标注讨论返回 true 的行为。",
                    ("Q016", 134): "按标注正文中的 LogAlways 放行所有事件计分。",
                    ("Q046", 8): "意见要求改注释，标注要求改实现。",
                }.get((k, c["line"]), "")
                if added
                else ""
            )
            detail.append(
                [
                    k,
                    r["url"],
                    r["sha"],
                    j,
                    "复审" if added else "原记录",
                    c["body"][1:3],
                    c["path"],
                    c["line"],
                    index[c["path"], c["line"]][:260],
                    c["body"],
                    num or "",
                    ref["title"] if ref else "",
                    loc,
                    note,
                ]
            )
        a = sum(map(bool, before))
        b = sum(map(bool, after))
        per_pr.append(
            [
                k,
                r["url"],
                r["sha"],
                len(refs[k]),
                len(first),
                a,
                len(extra),
                b,
                len(first + extra),
                a + b,
            ]
        )
        for j, label in enumerate(refs[k], 1):
            stage = "原记录" if j in before else "复审" if j in after else ""
            labels.append(
                [
                    k,
                    j,
                    label["title"],
                    "有规则名" if kind[k][j - 1] else "无规则名",
                    label["file_path"],
                    label["start_line"],
                    label["end_line"],
                    stage,
                    (before + after).index(j) + 1 if stage else "",
                ]
            )
        total.update(
            {
                "prs_with_extra": bool(extra),
                "prs_with_bonus": b > 0,
                "with_findings": bool(first + extra),
                "prs_with_hits": bool(links),
                "with_first_hits": bool(a),
                "old": len(first),
                "old_hits": a,
                "extra": len(extra),
                "extra_hits": b,
            }
        )
    output(
        "pipeline.csv",
        [
            "编号",
            "PR",
            "SHA",
            "可定位新增行",
            "分块",
            "模拟调用",
            "节选长行",
            "完整文件输入数",
            "原意见",
            "补充意见",
            "回放输入 SHA256",
        ],
        integrity,
    )
    output(
        "per_pr.csv",
        [
            "编号",
            "PR",
            "SHA",
            "标注",
            "原意见",
            "原命中",
            "新增意见",
            "新增命中",
            "总意见",
            "总命中",
        ],
        per_pr,
    )
    hdr = [
        "编号",
        "PR",
        "SHA",
        "PR 内序号",
        "来源",
        "类别",
        "文件",
        "新行",
        "代码节选",
        "中文意见",
        "标注序号",
        "命中标题",
        "位置命中",
        "判定说明",
    ]
    output("comments.csv", hdr, detail)
    output("additional.csv", hdr, [d for d in detail if d[4] == "复审"])
    output(
        "labels.csv",
        [
            "编号",
            "标注序号",
            "问题标题",
            "参考规则",
            "文件",
            "起始行",
            "结束行",
            "命中阶段",
            "意见序号",
        ],
        labels,
    )
    output(
        "advisory.csv",
        ["编号", "仓库", "文件", "规则", "提示行数", "新增行号", "待核查事项"],
        diag,
    )
    summary = {
        "baseline": metric(total["old"], total["old_hits"], len(labels)),
        "expanded": metric(
            len(detail), total["old_hits"] + total["extra_hits"], len(labels)
        ),
        "static": dict(total),
        "groups": {},
        "replay": {},
        "policy_groups": len(diag),
        "policy_lines": sum(d[4] for d in diag),
        "policy_prs": len({d[0] for d in diag}),
    }
    for label in ["有规则名", "无规则名"]:
        ls = [d for d in labels if d[3] == label]
        summary["groups"][label] = {
            "reference": len(ls),
            "before": sum(d[-2] == "原记录" for d in ls),
            "after": sum(bool(d[-2]) for d in ls),
        }
    for prefix in ["Q", "S", ""]:
        ls = [d for d in integrity if d[0].startswith(prefix)]
        summary["replay"][prefix or "all"] = {
            "samples": len(ls),
            "included": sum(bool(d[3]) for d in ls),
            "added": sum(d[3] for d in ls),
            "chunks": sum(d[4] for d in ls),
            "mock_calls": sum(d[5] for d in ls),
            "excerpt_lines": sum(d[6] for d in ls),
            "source_files": sum(d[7] for d in ls),
            "with_context": sum(bool(d[7]) for d in ls),
        }
    write(OUT / "summary.json", summary)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    run()
