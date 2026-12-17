"""Compare frozen runs. Show legacy matches separately when no path is provided."""

import csv
import hashlib
from collections import Counter

from io_data import ROOT, write
from predict10 import OUT, read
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
    for manifest in ("v9.sha256", "checks/frozen10.sha256"):
        for line in (ROOT / manifest).read_text().splitlines():
            sha, path = line.split()
            assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha, path
    predictions = read("v10/predictions.json")
    by_id = {r["id"]: r for r in predictions}
    prs = records("v9/per_pr.csv")
    active = {p["编号"] for p in prs}
    old = records("v9/comments.csv")
    comments = {c["意见ID"]: list(c.values()) for c in old}
    refs = {(a["编号"], a["标注序号"]): a for a in records("v9/labels.csv")}
    claimed = {k: v["意见ID"] for k, v in refs.items() if v["意见ID"]}
    assert len(by_id) == len(predictions) == 450 and len(active) == len(prs) == 100
    assert (len(comments), len(refs), len(claimed)) == (468, 580, 350)
    assert {(c[1], c[-2]): c[0] for c in comments.values() if c[-2]} == claimed
    # V3 allowed pathless root-cause matches. Audit all prior assignments before
    # comparison, retaining the original 580 labels and all comments in both runs.
    excluded = {}
    for key, uid in list(claimed.items()):
        assert not refs[key]["文件"] or refs[key]["文件"] == comments[uid][6]
        if not refs[key]["文件"]:
            excluded[key] = claimed.pop(key)
            comments[uid][-2:] = ["", ""]
    assert len(excluded) == 4
    export(
        "prior_pathless.csv",
        "编号 标注序号 旧意见ID 旧意见文件 参考标题",
        [
            [*key, uid, comments[uid][6], refs[key]["问题标题"]]
            for key, uid in excluded.items()
        ],
    )
    decisions = {}
    for line in (ROOT / "checks/decisions10.txt").read_text().splitlines():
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
    advice = set()
    sites = set()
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
                len(r["changes"]),
            ]
        )
        for item in r["changes"]:
            if k not in active:
                continue
            uid, c = item["uid"], item["comment"]
            assert uid.startswith(k + "-") and uid not in comments
            ordinal, reason = decisions.pop(uid)
            assert item["layer"] in {"review", "site"} and item["advice"]
            if item["layer"] == "site":
                sites.add(uid)
            if item["advice"]:
                assert not item.get("replaces")
                advice.add(uid)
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
            related = " ".join(map(str, item.get("related", [])))
            comments[uid] = [
                uid,
                k,
                r["repo"],
                r["url"],
                "十版自动",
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
                    "逐位置" if uid in sites else "新增检查",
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
                "十版自动"
                if key in added
                else ("未命中" if key in lost or key in excluded else row["结果"]),
                uid,
            ]
        )
    pr_rows = []
    sample = []
    for a in prs:
        k = a["编号"]
        baseline = by_id[k]["prior"]
        n = by_id[k]["count"]
        hits = int(a["V9命中"]) - sum(pr == k for pr, num in excluded)
        gain = sum(pr == k for pr, num in added) - sum(pr == k for pr, num in lost)
        total = int(a["标注"])
        assert baseline == int(a["V9意见"]) and hits == sum(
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
    primary9 = records("v9/primary_both.csv")
    advisory9 = {c["意见ID"] for c in old} - {c["意见ID"] for c in primary9}
    assert len(advisory9) == 45 and not replacements
    both_off = [comments[k] for k in sorted(comments) if k not in (advisory9 | advice)]
    export("primary_both.csv", " ".join(old[0]), both_off)
    summary = {
        "v9_primary": metric(
            len(primary9),
            sum(bool(comments[r["意见ID"]][-2]) for r in primary9),
            len(refs),
        ),
        "v10_primary_both": metric(
            len(both_off), sum(bool(row[-2]) for row in both_off), len(refs)
        ),
        "v9_original": metric(len(old), len(claimed) + len(excluded), len(refs)),
        "v10_legacy": metric(len(comments), len(paired) + len(excluded), len(refs)),
        "inherited_pathless": len(excluded),
        "v9": metric(len(old), len(claimed), len(refs)),
        "v10_compact": metric(
            len(comments) - len(sites),
            len(paired) - len(set(paired.values()) & sites),
            len(refs),
        ),
        "site": {"comments": len(sites), "hits": len(set(paired.values()) & sites)},
        "target": {
            "hits": (4 * len(refs) + 4) // 5,
            "difference": len(paired) - (4 * len(refs) + 4) // 5,
        },
        "v10": metric(len(comments), len(paired), len(refs)),
        "new_or_rewritten": dict(all_kinds),
        "replaced": replacements,
        "new_matches": len(added),
        "retired_matches": len(lost),
        "net_matches": len(added) - len(lost),
        "hits_by_category": dict(kinds),
        "advisory": {
            "comments": len(advice),
            "hits": len(advice & set(paired.values())),
        },
        "v9_plus_primary": metric(
            len(comments) - len(advice),
            len(paired) - len(advice & set(paired.values())),
            len(refs),
        ),
        "prs_improved": sum(i[4] > 0 for i in sample),
        "prs_hit_before_after": [
            sum(bool(i[2]) for i in sample),
            sum(bool(i[2] + i[4]) for i in sample),
        ],
        "prs_declined": sum(i[4] < 0 for i in sample),
        "gains_by_repo": dict(Counter(comments[uid][2] for uid in added.values())),
        "paired_pr_delta_pp_95": bootstrap(sample),
        "coverage": {
            group: {
                "total": len(rs),
                "eligible": sum(bool(r["positions"]) for r in rs),
                "added": sum(r["positions"] for r in rs),
                "full_files": sum(r["stats"]["files"] for r in rs),
                "covered_lines": sum(r["stats"]["lines"] for r in rs),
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
        "compact.csv",
        " ".join(old[0]),
        [comments[uid] for uid in sorted(comments) if uid not in sites],
    )
    export(
        "primary.csv",
        " ".join(old[0]),
        [comments[uid] for uid in sorted(comments) if uid not in advice],
    )
    export(
        "labels.csv",
        "编号 标注序号 问题标题 参考规则 文件 起始行 结束行 原结果 结果 意见ID",
        labels,
    )
    export(
        "changes.csv",
        "意见ID 编号 仓库 PR 规则码 类别 处理 文件 新行 证据 中文意见 同类位置 替换ID 原意见 原标注序号 标注序号 参考标题 判定 模式",
        changes,
    )
    export(
        "per_pr.csv",
        "编号 仓库 PR 标注 V9意见 V9命中 净增意见 新增命中 V10意见 V10命中 V10召回率",
        pr_rows,
    )
    export(
        "coverage.csv",
        "编号 仓库 PR SHA 范围 新增位置 完整文件 完整文件对应位置 变动意见",
        coverage,
    )
    # Sensitivity only. All rules and pairings stay frozen as each project is omitted.
    sensitivity = []
    for skipped in sorted({row[1] for row in pr_rows}):
        rows = [r for r in pr_rows if r[1] != skipped]
        refs_in_scope = sum(r[3] for r in rows)
        before = metric(sum(r[4] for r in rows), sum(r[5] for r in rows), refs_in_scope)
        after = metric(sum(r[8] for r in rows), sum(r[9] for r in rows), refs_in_scope)
        delta = 200 * (
            after["hits"] / (after["comments"] + refs_in_scope)
            - before["hits"] / (before["comments"] + refs_in_scope)
        )
        sensitivity.append(
            [
                skipped,
                len(rows),
                refs_in_scope,
                before["comments"],
                before["hits"],
                after["comments"],
                after["hits"],
                after["hits"] - before["hits"],
                before["f1_pct"],
                after["f1_pct"],
                round(delta, 2),
            ]
        )
    export(
        "exclude_repo.csv",
        "排除仓库 剩余PR 剩余标注 V9意见 V9命中 V10意见 V10命中 新增命中 V9_F1 V10_F1 F1变化百分点",
        sensitivity,
    )
    write(OUT / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    score()
