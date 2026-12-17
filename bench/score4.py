"""Score locked V4 outputs against one-to-one manual decisions, preserving V3 assignments."""

import csv
import hashlib
import json
import random
from collections import Counter, defaultdict

from io_data import ROOT, rows, write
from predict4 import OUT
from review_core.standards import CATALOG
from run import metric


def csv_in(name):
    with (ROOT / "results" / name).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def export(name, header, lines):
    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header.split())
        for line in lines:
            assert len(line) == len(header.split())
            w.writerow(
                [
                    (
                        "'" + v
                        if isinstance(v, str)
                        and v.lstrip().startswith(("=", "+", "-", "@"))
                        else v
                    )
                    for v in line
                ]
            )


def bootstrap(pr):
    rng = random.Random(2404)
    changes = defaultdict(list)
    for _ in range(10000):
        selection = rng.choices(pr, k=len(pr))
        refs, old, hits, new, gains = map(sum, zip(*selection, strict=True))
        for key, value in [
            ("recall", 100 * gains / refs),
            ("matched", 100 * ((hits + gains) / (old + new) - hits / old)),
            ("f1", 200 * ((hits + gains) / (refs + old + new) - hits / (refs + old))),
        ]:
            changes[key].append(value)
    return {
        k: [round(sorted(v)[i], 2) for i in (249, 9749)] for k, v in changes.items()
    }


def score():
    if not __debug__:
        raise ValueError("Requires Python without -O")
    for file in ["checks/locked4.sha256", "results.sha256"]:
        for line in (ROOT / file).read_text().splitlines():
            checksum, path = line.split()
            assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == checksum, (
                path
            )
    data = json.loads((OUT / "predictions.json").read_text())
    q = {r["id"]: r for r in rows() if r["dataset"] == "Qodo"}
    old = csv_in("comments.csv")
    labels = {(a["编号"], int(a["标注序号"])): a for a in csv_in("labels.csv")}
    claimed = {key for key, v in labels.items() if v["命中阶段"]}
    assert (len(q), len(labels), len(old), len(claimed)) == (100, 580, 238, 164)
    full = {r["id"]: r for r in data if r["id"] in q}
    proposals = {
        i["id"]: i for r in full.values() for i in r["audit"] if not i["duplicate"]
    }
    removed = set(json.loads((OUT / "dedup.json").read_text()))
    assert removed <= proposals.keys()
    pairs = {}
    for line in (ROOT / "checks/pairs4.txt").read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        a, b, c = map(int, line.split())
        k = f"Q{a:03}"
        uid = f"{k}-R{b:03}"
        key = k, c
        assert uid in proposals and uid not in pairs and uid not in removed
        assert key not in claimed and key not in pairs.values()
        assert proposals[uid]["comment"]["path"] == labels[key]["文件"]
        pairs[uid] = key
    reverse = {v: k for k, v in pairs.items()}
    kept = {uid: v for uid, v in proposals.items() if uid not in removed}
    hist = Counter()
    detail = []
    for uid, item in proposals.items():
        k = uid[:4]
        pair = pairs.get(uid)
        label = labels.get(pair, {})
        matched = bool(pair)
        note = (
            "同一文件、同一具体规则违例或触发条件"
            if matched
            else "未找到尚未配对且根因一致的标注"
        )
        if uid in removed:
            note = "已由旧意见说明相同修复，发布版剔除"
        bucket = (
            "重复" if uid in removed else "复核" if item["needs_context"] else "默认"
        )
        c = item["comment"]
        kind = c["body"][1:3]
        if uid not in removed:
            hist[(kind, "total")] += 1
            hist[(kind, "hits")] += int(matched)
        detail.append(
            [
                uid,
                k,
                q[k]["repo"],
                q[k]["url"],
                bucket,
                kind,
                item["rule"],
                CATALOG[item["rule"]][0],
                item["topic"],
                c["path"],
                c["line"],
                ",".join(map(str, item["lines"])),
                item["excerpt"],
                c["body"],
                label.get("标注序号", ""),
                label.get("问题标题", ""),
                note,
            ]
        )
    export(
        "new.csv",
        "意见ID 编号 仓库 PR 处理 类别 规则码 仓库规范 工具项 文件 新行 同文件涉及行 证据 中文意见 标注序号 参考标题 判定",
        detail,
    )
    files = [
        [r["id"], q[r["id"]]["url"], x["path"], x["old_line"], x["body"]]
        for r in full.values()
        for x in r["file_notes"]
    ]
    export("file_notes.csv", "编号 PR 文件 原始行 文件级建议", files)
    report = []
    for key, a in labels.items():
        uid = reverse.get(key)
        state = (
            "旧版已命中"
            if key in claimed
            else ("四版复核" if kept[uid]["needs_context"] else "四版默认")
            if uid
            else "未命中"
        )
        report.append(
            [
                *key,
                a["问题标题"],
                a["参考规则"],
                a["文件"],
                a["起始行"],
                a["结束行"],
                state,
                uid or a["意见序号"],
            ]
        )
    export(
        "labels.csv",
        "编号 标注序号 问题标题 参考规则 文件 起始行 结束行 结果 意见ID",
        report,
    )
    per = []
    sets = defaultdict(list)
    for k, r in full.items():
        prior = sum(v["编号"] == k for v in old)
        assert prior == r["v3"]
        row = [
            sum(v[0] == k for v in labels),
            prior,
            sum(v[0] == k for v in claimed),
            sum(i[:4] == k for i in kept),
            sum(i[:4] == k for i in pairs),
        ]
        per.append(row)
        sets[q[k]["repo"]].append(row)
    export(
        "per_pr.csv",
        "编号 仓库 PR 标注 V3意见 V3命中 新增意见 新增命中 V4命中 V4召回率",
        [
            [
                k,
                q[k]["repo"],
                q[k]["url"],
                *s,
                s[2] + s[4],
                round(100 * (s[2] + s[4]) / s[0], 2),
            ]
            for k, s in zip(full, per, strict=True)
        ],
    )
    repos = []
    for repo, group in sets.items():
        a, b, c, d, e = map(sum, zip(*group, strict=True))
        repos.append(
            [
                repo,
                len(group),
                a,
                b,
                c,
                d,
                e,
                c + e,
                round(100 * c / a, 2),
                round(100 * (c + e) / a, 2),
            ]
        )
    export(
        "repos.csv",
        "仓库 PR 标注 V3意见 V3命中 新增意见 新增命中 V4命中 V3召回率 V4召回率",
        repos,
    )
    export(
        "coverage.csv",
        "编号 范围 新增位置 完整文件 完整文件可核对行 工具分析文件 已识别规则 模拟调用",
        [
            [
                r["id"],
                "项目规则和旧意见回放"
                if r["rules"]
                else "旧意见回放"
                if r["reviewed"]
                else "无可定位新增行",
                r["positions"],
                r["full"],
                r["checked_lines"],
                r["linted"],
                r["rules"],
                r["mock_calls"],
            ]
            for r in data
        ],
    )

    def merged(selected):
        return metric(
            len(old) + len(selected),
            len(claimed) + len(set(selected) & pairs.keys()),
            len(labels),
        )

    default = [uid for uid, v in kept.items() if not v["needs_context"]]
    groups = {}
    for tag in ["有规则名", "无规则名"]:
        g = {k for k, a in labels.items() if a["参考规则"] == tag}
        groups[tag] = [len(g), len(g & claimed), len(g & reverse.keys())]
    summary = {
        "v3": merged([]),
        "raw": merged(proposals),
        "default": merged(default),
        "full": merged(kept),
        "extra": {
            kind: [hist[kind, "total"], hist[kind, "hits"]]
            for kind in ("功能", "格式", "注释")
        },
        "by_label": groups,
        "prior_hits": sum(c > 0 for a, b, c, d, e in per),
        "final_hits": sum(c + e > 0 for a, b, c, d, e in per),
        "gain_prs": sum(e > 0 for a, b, c, d, e in per),
        "extra_prs": sum(d > 0 for a, b, c, d, e in per),
        "file_notes_unscored": len(files),
        "available_prs": sum(t["reviewed"] for t in data),
        "inputs": len(data),
        "positions": sum(t["positions"] for t in data),
        "mock_calls": sum(t["mock_calls"] for t in data),
        "dedup": dict(Counter(x["disposition"] for t in data for x in t["audit"])),
        "same_repair": len(removed),
        "pr_bootstrap_delta_pp": bootstrap(per),
    }
    print(json.dumps(summary, ensure_ascii=False))
    write(OUT / "summary.json", summary)


if __name__ == "__main__":
    score()
