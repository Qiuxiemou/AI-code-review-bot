"""Report an additional location test. Pairings and primary score stay unchanged."""

import json

from io_data import ROOT, write
from predict10 import OUT
from run import metric
from score5 import records
from score10 import export


def check():
    by_id = {r["意见ID"]: r for r in records("v10/comments.csv")}
    changes = {r["意见ID"]: r for r in records("v10/changes.csv")}
    secondary = {
        (r["编号"], r["关联文件"], int(r["关联行号"]))
        for r in records("v9/grouped.csv")
    }
    pairs = []
    for row in records("v10/labels.csv"):
        uid = row["意见ID"]
        if not uid:
            continue
        c = by_id[uid]
        assert (row["编号"], row["文件"], row["标注序号"]) == (
            c["编号"],
            c["文件"],
            c["标注序号"],
        )
        lo, hi, n = int(row["起始行"] or 0), int(row["结束行"] or 0), int(c["新行"])
        item = changes.get(uid, {})
        mode = item.get("模式", "沿用")
        known = (row["编号"], row["文件"], n) in secondary
        pairs.append(
            [
                uid,
                row["编号"],
                row["标注序号"],
                mode,
                row["文件"],
                lo,
                hi,
                n,
                int(lo <= n <= hi),
                int(known),
                row["问题标题"],
            ]
        )
    assert (
        len(pairs)
        == len({x[0] for x in pairs})
        == sum(bool(r["标注序号"]) for r in by_id.values())
    )
    export(
        "anchors.csv",
        "意见ID 编号 标注序号 来源 文件 参考起行 参考末行 实际新行 新行在区间内 V9关联位置 参考标题",
        pairs,
    )
    snippets = {
        r["uid"]: r for r in json.loads((ROOT / "checks/reference10.json").read_text())
    }
    review = []
    for pair in pairs:
        uid = pair[0]
        if uid not in changes:
            continue
        ref = snippets.pop(uid)
        assert ref["file_path"] == pair[4] and ref["title"] == pair[-1].lstrip("'")
        assert ref["start_line"] == pair[5] and ref["end_line"] == pair[6]
        c = changes[uid]
        review.append(
            pair[:10]
            + [
                c["规则码"],
                pair[-1],
                ref["problematic_code_snippet"],
                c["证据"].lstrip("'")
                if c["证据"].startswith("'")
                and c["证据"][1:].lstrip().startswith(("=", "+", "-", "@"))
                else c["证据"],
                c["中文意见"],
                c["判定"],
            ]
        )
    assert not snippets
    export(
        "matches.csv",
        "意见ID 编号 标注序号 来源 文件 参考起行 参考末行 实际新行 新行在区间内 V9关联位置 规则码 参考标题 原标注片段 评测位置代码 中文意见 判定",
        review,
    )
    stats = {}
    for mode in ("沿用", "新增检查", "逐位置"):
        rows = [r for r in pairs if r[3] == mode]
        stats[mode] = {
            "matched": len(rows),
            "within": sum(r[8] for r in rows),
            "v9_related": sum(r[9] for r in rows),
        }
    stats["v9_strict_lines"] = metric(
        len(by_id) - len(changes), stats["沿用"]["within"], 580
    )
    stats["v10_strict_lines"] = metric(len(by_id), sum(r[8] for r in pairs), 580)
    write(OUT / "locations.json", stats)
    print(stats)


if __name__ == "__main__":
    check()
