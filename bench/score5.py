"""Join locked offline reviews to adjudicated reference IDs. Never label by proximity."""

import csv
import hashlib
from collections import Counter

from io_data import ROOT, write
from predict5 import OUT, read
from run import metric
from score4 import bootstrap


def records(name):
    with (ROOT / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def save(name, header, rows):
    def safe(v):
        return (
            "'" + v
            if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
            else v
        )

    with (OUT / name).open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header.split())
        for row in rows:
            assert len(row) == len(header.split()), (name, row)
            w.writerow(list(map(safe, row)))


def score():
    if not __debug__:
        raise ValueError("Checks require Python without -O")
    for file in ["results.sha256", "v4.sha256", "checks/frozen5.sha256"]:
        for line in (ROOT / file).read_text().splitlines():
            sha, path = line.split()
            assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha, path
    inputs = read("v5/predictions.json")
    data = {a["id"]: a for a in inputs}
    q = {r["编号"]: r for r in records("v4/per_pr.csv")}
    refs = {(r["编号"], r["标注序号"]): r for r in records("v4/labels.csv")}
    hits = {k for k, r in refs.items() if r["结果"] != "未命中"}
    assert (len(data), len(q), len(refs), len(hits)) == (450, 100, 580, 224)
    decisions = {}
    for line in (ROOT / "checks/decisions5.txt").read_text().splitlines():
        uid, ordinal, reason = line.split(" ", 2)
        assert uid not in decisions and reason
        decisions[uid] = ("" if ordinal == "0" else ordinal, reason)

    # Keep all previous assignments. Rewrites may only replace an unmatched note.
    comments = {}
    for row in records("results/comments.csv") + records("v4/new.csv"):
        if row.get("处理") == "重复":
            continue
        k = row["编号"]
        uid = row.get("意见ID") or f"{k}-A{int(row['PR 内序号']):03}"
        stage = "四版" + row["处理"] if "处理" in row else "三版" + row["来源"]
        assert uid not in comments
        comments[uid] = (
            k,
            stage,
            row["类别"],
            row["文件"],
            int(row["新行"]),
            row.get("证据", row.get("代码节选")),
            row["中文意见"],
            row["标注序号"],
        )
    assert len(comments) == 329
    assert {(r[0], r[-1]) for r in comments.values() if r[-1]} == hits
    changes = []
    coverage = []
    updates = {}
    kinds = Counter()
    sources = Counter()
    repos = Counter()
    automatic_gain = automatic_net = replaced = 0
    for k, r in data.items():
        stats = r["stats"]
        coverage.append(
            [
                k,
                r["repo"],
                r["url"],
                r["sha"],
                "Qodo 计分"
                if k in q
                else ("仅验证流程" if r["positions"] else "无新增行"),
                r["positions"],
                r["checked_files"],
                stats["comparisons"],
                stats["shown"],
                stats["native"],
                stats["chunks"],
                len(r["changes"]),
            ]
        )
        for item in r["changes"]:
            assert k in q
            uid, rule, c, old = (
                item["uid"],
                item["rule"],
                item["comment"],
                item["replaces"],
            )
            assert uid.startswith(k + "-") and uid not in comments
            ordinal, reason = decisions.pop(uid)
            category = c["body"].split("】", 1)[0].strip("【")
            auto = rule != "codex"
            stage = "五版自动" if auto else "五版Codex复核"
            automatic_net += int(auto and not old)
            sources[stage] += 1
            previous = ""
            if old:
                assert auto and (old["path"], old["line"]) == (c["path"], c["line"])
                (previous,) = [
                    key
                    for key, v in comments.items()
                    if "-R" in key
                    and v[0] == k
                    and (v[3], v[4], v[6], v[7])
                    == (old["path"], old["line"], old["body"], "")
                ]
                del comments[previous]
                replaced += 1
            title = ""
            if ordinal:
                key = (k, ordinal)
                assert key in refs and key not in hits and key not in updates
                assert refs[key]["文件"] == c["path"]
                updates[key] = (uid, stage)
                kinds[category] += 1
                repos[r["repo"]] += 1
                title = refs[key]["问题标题"]
                automatic_gain += int(auto)
            comments[uid] = (
                k,
                stage,
                category,
                c["path"],
                c["line"],
                item["excerpt"],
                c["body"],
                ordinal,
            )
            changes.append(
                [
                    uid,
                    k,
                    r["repo"],
                    r["url"],
                    stage,
                    "深化" if old else "新增",
                    category,
                    rule,
                    c["path"],
                    c["line"],
                    item["excerpt"],
                    c["body"],
                    previous,
                    old["body"] if old else "",
                    ordinal,
                    title,
                    reason,
                ]
            )
    assert not decisions
    assert len(comments) == len({(v[0], v[3], v[4], v[6]) for v in comments.values()})
    paired = [(v[0], v[7]) for v in comments.values() if v[7]]
    assert len(paired) == len(set(paired)) and set(paired) == hits | updates.keys()
    full = []
    for uid, v in sorted(comments.items()):
        k, stage, category, path, n, excerpt, body, ordinal = v
        title = refs[k, ordinal]["问题标题"] if ordinal else ""
        full.append(
            [
                uid,
                k,
                data[k]["repo"],
                data[k]["url"],
                stage,
                category,
                path,
                n,
                excerpt,
                body,
                ordinal,
                title,
            ]
        )
    labels = []
    for key, r in refs.items():
        uid, stage = updates.get(key, (r["意见ID"], r["结果"]))
        if uid.isdigit():
            uid = f"{key[0]}-A{int(uid):03}"
        if uid:
            assert (comments[uid][0], comments[uid][-1]) == key
        else:
            assert key not in hits and key not in updates
        labels.append(
            [
                *key,
                r["问题标题"],
                r["参考规则"],
                r["文件"],
                r["起始行"],
                r["结束行"],
                r["结果"],
                stage,
                uid,
            ]
        )
    per_pr = []
    sample = []
    for k, r in q.items():
        total = int(r["标注"])
        prior = int(r["V3意见"]) + int(r["新增意见"])
        n = data[k]["count"]
        correct = int(r["V4命中"])
        final = sum(code == k for code, num in paired)
        assert (prior, n) == (
            data[k]["prior"],
            sum(v[0] == k for v in comments.values()),
        )
        assert correct == sum(code == k for code, num in hits)
        sample.append((total, prior, correct, n - prior, final - correct))
        per_pr.append(
            [
                k,
                r["仓库"],
                r["PR"],
                total,
                prior,
                correct,
                n - prior,
                final - correct,
                n,
                final,
                round(100 * final / total, 2),
            ]
        )
    refs_count = len(refs)
    old = sum(i[1] for i in sample)
    assert old == 329 and sum(i[0] for i in sample) == refs_count
    summary = {
        "v4_full": metric(old, len(hits), refs_count),
        "v4_full_plus_automatic": metric(
            old + automatic_net, len(hits) + automatic_gain, refs_count
        ),
        "v5_full": metric(len(comments), len(paired), refs_count),
        "changes": dict(sources),
        "rewrites": replaced,
        "net_new": len(comments) - old,
        "added_hits": dict(kinds),
        "by_repository": dict(repos),
        "by_rule_name": dict(Counter(refs[key]["参考规则"] for key in updates)),
        "prs_improved": sum(i[-1] > 0 for i in sample),
        "prs_hit_before_after": [
            sum(i[2] > 0 for i in sample),
            sum(i[2] + i[4] > 0 for i in sample),
        ],
        "coverage": {
            "all": len(data),
            "eligible": sum(bool(a["positions"]) for a in inputs),
            "positions": sum(a["positions"] for a in inputs),
            "checked_files": sum(a["checked_files"] for a in inputs),
            **{
                t: sum(a["stats"][t] for a in inputs)
                for t in ("comparisons", "shown", "native", "chunks")
            },
        },
        "paired_pr_delta_pp_95": bootstrap(sample),
    }
    save(
        "changes.csv",
        "意见ID 编号 仓库 PR 来源 处理 类别 规则码 文件 新行 证据 中文意见 被替换ID 原意见 标注序号 参考标题 判定",
        changes,
    )
    save(
        "coverage.csv",
        "编号 仓库 PR SHA 范围 新增位置 工具检查文件 前后对照 展示对照 工具线索 模拟分块 变动意见",
        coverage,
    )
    save(
        "comments.csv",
        "意见ID 编号 仓库 PR 来源 类别 文件 新行 代码节选 中文意见 标注序号 命中标题",
        full,
    )
    save(
        "labels.csv",
        "编号 标注序号 问题标题 参考规则 文件 起始行 结束行 原结果 结果 意见ID",
        labels,
    )
    save(
        "per_pr.csv",
        "编号 仓库 PR 标注 V4意见 V4命中 净增意见 新增命中 V5意见 V5命中 V5召回率",
        per_pr,
    )
    write(OUT / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    score()
