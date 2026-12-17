"""Run V9 without any grades, labels or additional model requests."""

from io_data import ROOT, added_lines, write
from predict4 import data, inputs
from predict5 import load_notes, read
from predict6 import previous
from review_core.additional import additional as inspect_changes
from review_core.additional import grouped_locations

OUT = ROOT / "v9"


def generate():
    more = data("context6")
    extra = load_notes("checks/extra.txt")
    removed = set(read("v4/dedup.json"))
    out = []
    for (r, o), four, five, six, seven, eight in zip(
        inputs(),
        read("v4/predictions.json"),
        read("v5/predictions.json"),
        read("v6/predictions.json"),
        read("v7/predictions.json"),
        read("v8/predictions.json"),
        strict=True,
    ):
        k = r["id"]
        assert k == six["id"] and r["sha"] == six["sha"]
        prior = previous(r, four, five, extra, removed)
        for item in six["changes"]:
            if item.get("replaces"):
                prior.remove(item["replaces"])
            prior.append(item["comment"])
        assert len(prior) == six["count"]
        assert k == seven["id"] and r["sha"] == seven["sha"]
        for item in seven["changes"]:
            if item.get("replaces"):
                prior.remove(item["replaces"])
            prior.append(item["comment"])
        assert len(prior) == seven["count"]
        assert k == eight["id"] and r["sha"] == eight["sha"]
        for item in eight["changes"]:
            assert not item.get("replaces")
            prior.append(item["comment"])
        assert len(prior) == eight["count"]
        files = r["files"]
        src = o.get("sources", {}) | more.get(k, {}).get("sources", {})
        before_advice = [
            i["comment"] for v in (seven, eight) for i in v["changes"] if i["advice"]
        ]
        results, changes = inspect_changes(
            files, prior, sources=src, standards=o.get("standards"), include_advice=True
        )
        ordinary, log = inspect_changes(
            files, prior, sources=src, standards=o.get("standards")
        )
        assert log == [i for i in changes if not i["advice"]]
        optional = [i["comment"] for i in changes if i["advice"]]
        assert not any(i.get("replaces") for i in changes if i["advice"])
        assert ordinary == [c for c in results if c not in optional]
        if before_advice:
            primary, primary_log = inspect_changes(
                files,
                [c for c in prior if c not in before_advice],
                sources=src,
                standards=o.get("standards"),
            )
            assert primary_log == log and primary == [
                c for c in ordinary if c not in before_advice
            ]
        index = {(p, n): s for p, n, s in added_lines(files)}
        assert len(index) == six["positions"] and len(results) == len(prior) + sum(
            not item.get("replaces") for item in changes
        )
        for i, x in enumerate(changes, 1):
            c = x["comment"]
            x.update(uid=f"{k}-F{i:02}", excerpt=index[c["path"], c["line"]][:220])
        out.append(
            {
                **eight,
                "groups": grouped_locations(four["audit"], files, changes),
                "prior": len(prior),
                "count": len(results),
                "changes": changes,
            }
        )
    OUT.mkdir(exist_ok=True)
    write(OUT / "predictions.json", out)
    print(
        "Processed",
        len(out),
        "with added lines",
        sum(bool(r["positions"]) for r in out),
        "changes",
        sum(len(r["changes"]) for r in out),
    )


if __name__ == "__main__":
    generate()
