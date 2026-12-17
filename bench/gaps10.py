"""Break down unpaired references by available location evidence. Never affects scores."""

import re
from collections import Counter, defaultdict

from io_data import added_lines, write
from predict4 import data, inputs
from predict10 import OUT, read
from review_core.context_checks import eligible
from score5 import records
from score10 import export


def identify():
    pending = defaultdict(list)
    for row in records("v10/labels.csv"):
        if not row["意见ID"]:
            pending[row["编号"]].append(row)
    details = []
    grouped = defaultdict(list)
    for row in records("v10/comments.csv"):
        for x in re.findall(r"同文件另见第 ([0-9、]+) 行", row["中文意见"]):
            for line in x.split("、"):
                if line:
                    grouped[row["编号"], row["文件"]].append((int(line), row["意见ID"]))
    extra = data("context6")
    for r, o in inputs():
        k = r["id"]
        if k not in pending:
            continue
        units = eligible(
            r["files"],
            o["sources"] | extra.get(k, {}).get("sources", {}),
            o["standards"],
        )
        locations = defaultdict(set)
        for p, n, _ in added_lines(r["files"]):
            locations[p].add(n)
        for a in pending.pop(k):
            p = a["文件"]
            lo = int(a["起始行"] or 0)
            hi = int(a["结束行"] or lo)
            overlap = sorted(n for n in locations[p] if lo <= n <= hi)
            related = sorted({uid for n, uid in grouped[k, p] if lo <= n <= hi})
            if not p:
                label = "无文件路径"
            elif not locations[p]:
                label = "该文件无可定位新增行"
            elif not overlap:
                label = "标注范围未覆盖新增行"
            elif p not in units:
                label = "范围内有新增行但缺完整源码"
            else:
                label = "范围内有新增行和完整源码"
            details.append(
                [
                    k,
                    a["标注序号"],
                    r["repo"],
                    r["url"],
                    a["问题标题"],
                    p,
                    a["起始行"],
                    a["结束行"],
                    label,
                    len(overlap),
                    " ".join(related),
                ]
            )
    score = read("v10/summary.json")["v10"]
    assert not pending and len(details) == score["reference"] - score["hits"]
    export(
        "unmatched.csv",
        "编号 标注序号 仓库 PR 问题标题 文件 起始行 结束行 定位条件 范围内新增行数 范围内提到其他位置的意见ID",
        details,
    )
    stats = {
        "unmatched": len(details),
        "by_location": dict(Counter(x[-3] for x in details)),
        "grouped_line_overlaps": sum(bool(x[-1]) for x in details),
    }
    write(OUT / "gaps.json", stats)
    print(stats)


if __name__ == "__main__":
    identify()
