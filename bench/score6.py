"""Strictly compare a locked V6 run with the unchanged V5 assignments."""

import csv
import hashlib
from collections import Counter

from io_data import ROOT, write
from predict6 import OUT, read
from run import metric
from score4 import bootstrap
from score5 import records


def export(name, fields, rows):
    names = fields.split()
    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as stream:
        wr = csv.writer(stream)
        wr.writerow(names)
        for row in rows:
            assert len(row) == len(names)
            wr.writerow(
                [
                    "'" + v
                    if isinstance(v, str)
                    and v.lstrip().startswith(("=", "+", "-", "@"))
                    else v
                    for v in row
                ]
            )


def score():
    if not __debug__:
        raise ValueError("Run without -O")
    for manifest in ("v5.sha256", "checks/frozen6.sha256"):
        for line in (ROOT / manifest).read_text().splitlines():
            sha, path = line.split()
            assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha, path
    predictions = read("v6/predictions.json")
    by_id = {r["id"]: r for r in predictions}
    prs = records("v5/per_pr.csv")
    active = {p["编号"] for p in prs}
    old = records("v5/comments.csv")
    comments = {c["意见ID"]: list(c.values()) for c in old}
    refs = {(a["编号"], a["标注序号"]): a for a in records("v5/labels.csv")}
    claimed = {k: v["意见ID"] for k, v in refs.items() if v["意见ID"]}
    assert len(by_id) == len(predictions) == 450 and len(active) == len(prs) == 100
    assert (len(comments), len(refs), len(claimed)) == (351, 580, 244)
    assert {(c[1], c[-2]): c[0] for c in comments.values() if c[-2]} == claimed
    decisions = {}
    for line in (ROOT / "checks/decisions6.txt").read_text().splitlines():
        uid, ordinal, reason = line.split(" ", 2)
        assert uid not in decisions and reason
        decisions[uid] = ("" if ordinal == "0" else ordinal, reason)
    added = {}
    lost = {}
    changes = []
    coverage = []
    kinds = Counter()
    all_kinds = Counter()
    replacements = 0
    stock_hits = 0
    new_source = 0
    for r in predictions:
        k = r["id"]
        coverage.append(
            [
                k,
                r["repo"],
                r["url"],
                r["sha"],
                "Qodo 计分"
                if k in active
                else ("仅验证流程" if r["positions"] else "无新增行"),
                r["positions"],
                r["stats"]["files"],
                r["stats"]["lines"],
                r["more_files"],
                r["more_lines"],
                len(r["changes"]),
            ]
        )
        for item in r["changes"]:
            if k not in active:
                continue
            uid, c = item["uid"], item["comment"]
            assert uid.startswith(k + "-") and uid not in comments
            ordinal, reason = decisions.pop(uid)
            kind = c["body"].split("】")[0][1:]
            all_kinds[kind] += 1
            key = (k, ordinal)
            prev = ""
            before = ""
            oldnum = ""
            if item.get("replaces"):
                v = item["replaces"]
                (prev,) = [
                    code
                    for code, x in comments.items()
                    if x[1] == k
                    and (x[6], int(x[7]), x[9]) == (v["path"], v["line"], v["body"])
                ]
                original = comments.pop(prev)
                before = original[9]
                oldnum = original[-2]
                if oldnum:
                    assert claimed[k, oldnum] == prev
                    lost[k, oldnum] = prev
                replacements += 1
            title = ""
            if ordinal:
                assert (
                    key in refs
                    and refs[key]["文件"] == c["path"]
                    and key not in claimed
                    and key not in added
                )
                title = refs[key]["问题标题"]
                added[key] = uid
                kinds[kind] += 1
                stock_hits += int("存量规范" in reason)
                new_source += int(item["extra_source"])
            related = " ".join(f"{p}:{n}" for p, n in item.get("related", []))
            comments[uid] = [
                uid,
                k,
                r["repo"],
                r["url"],
                "六版自动",
                kind,
                c["path"],
                c["line"],
                item["excerpt"],
                c["body"],
                ordinal,
                title,
            ]
            changes.append(
                [
                    uid,
                    k,
                    r["repo"],
                    r["url"],
                    item["rule"],
                    kind,
                    "改写" if prev else "新增",
                    c["path"],
                    c["line"],
                    item["excerpt"],
                    c["body"],
                    related,
                    prev,
                    before,
                    oldnum,
                    ordinal,
                    title,
                    reason,
                    "补充源码" if item["extra_source"] else "已有源码",
                ]
            )
    assert not decisions
    paired = {key: value for key, value in claimed.items() if key not in lost} | added
    assert len(set(paired.values())) == len(paired)
    assert len(comments) == len(
        {(c[1], c[6], int(c[7]), c[9]) for c in comments.values()}
    )
    assert len(paired) == sum(bool(c[-2]) for c in comments.values())
    labels = []
    for key, row in refs.items():
        uid = paired.get(key, "")
        if uid:
            assert (comments[uid][1], comments[uid][-2]) == key
        labels.append(
            [
                *key,
                row["问题标题"],
                row["参考规则"],
                row["文件"],
                row["起始行"],
                row["结束行"],
                row["结果"],
                "六版自动"
                if key in added
                else ("未命中" if key in lost else row["结果"]),
                uid,
            ]
        )
    pr_rows = []
    sample = []
    for a in prs:
        k = a["编号"]
        baseline = by_id[k]["prior"]
        n = by_id[k]["count"]
        hits = int(a["V5命中"])
        gain = sum(pr == k for pr, num in added) - sum(pr == k for pr, num in lost)
        total = int(a["标注"])
        assert baseline == int(a["V5意见"]) and hits == sum(
            pr == k for pr, num in claimed
        )
        assert n == sum(v[1] == k for v in comments.values())
        sample.append((total, baseline, hits, n - baseline, gain))
        pr_rows.append(
            [
                k,
                a["仓库"],
                a["PR"],
                total,
                baseline,
                hits,
                n - baseline,
                gain,
                n,
                hits + gain,
                round(100 * (hits + gain) / total, 2),
            ]
        )
    summary = {
        "v5": metric(len(old), len(claimed), len(refs)),
        "v6": metric(len(comments), len(paired), len(refs)),
        "new_or_rewritten": dict(all_kinds),
        "replaced": replacements,
        "new_matches": len(added),
        "retired_matches": len(lost),
        "net_matches": len(added) - len(lost),
        "hits_by_category": dict(kinds),
        "hits_on_extra_files": new_source,
        "pre_existing_policy_hits": stock_hits,
        "without_pre_existing_policy": metric(
            len(comments) - stock_hits, len(paired) - stock_hits, len(refs)
        ),
        "prs_improved": sum(i[4] > 0 for i in sample),
        "prs_hit_before_after": [
            sum(bool(i[2]) for i in sample),
            sum(bool(i[2] + i[4]) for i in sample),
        ],
        "previously_zero": {r[0]: r[9] for r in pr_rows if r[5] == 0},
        "paired_pr_delta_pp_95": bootstrap(sample),
        "coverage": {
            group: {
                "total": len(rs),
                "eligible": sum(bool(r["positions"]) for r in rs),
                "added": sum(r["positions"] for r in rs),
                "full_files": sum(r["stats"]["files"] for r in rs),
                "covered_lines": sum(r["stats"]["lines"] for r in rs),
                "extra_files": sum(r["more_files"] for r in rs),
                "extra_lines": sum(r["more_lines"] for r in rs),
                "changes": sum(len(r["changes"]) for r in rs),
            }
            for group, rs in [
                (p, [r for r in predictions if r["id"].startswith(p)]) for p in "QS"
            ]
        },
    }
    export(
        "comments.csv", " ".join(old[0]), [comments[uid] for uid in sorted(comments)]
    )
    export(
        "labels.csv",
        "编号 标注序号 问题标题 参考规则 文件 起始行 结束行 原结果 结果 意见ID",
        labels,
    )
    export(
        "changes.csv",
        "意见ID 编号 仓库 PR 规则码 类别 处理 文件 新行 证据 中文意见 同类位置 替换ID 原意见 原标注序号 标注序号 参考标题 判定 上下文",
        changes,
    )
    export(
        "per_pr.csv",
        "编号 仓库 PR 标注 V5意见 V5命中 净增意见 新增命中 V6意见 V6命中 V6召回率",
        pr_rows,
    )
    export(
        "coverage.csv",
        "编号 仓库 PR SHA 范围 新增位置 完整文件 完整文件对应位置 新补文件 新补位置 变动意见",
        coverage,
    )
    write(OUT / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    score()
