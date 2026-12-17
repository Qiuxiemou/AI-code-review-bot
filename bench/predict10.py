"""Run V10 without any grades, labels or additional model requests."""

from io_data import ROOT, added_lines, write
from predict4 import data, inputs
from predict5 import load_notes, read
from predict6 import previous
from review_core.deep_review import deep_review

OUT = ROOT / "v10"


def generate():
    more = data("context6")
    extra = load_notes("checks/extra.txt")
    removed = set(read("v4/dedup.json"))
    out = []
    for (r, o), four, five, six, seven, eight, nine in zip(
        inputs(),
        read("v4/predictions.json"),
        read("v5/predictions.json"),
        read("v6/predictions.json"),
        read("v7/predictions.json"),
        read("v8/predictions.json"),
        read("v9/predictions.json"),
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
        assert k == nine["id"] and r["sha"] == nine["sha"]
        for item in nine["changes"]:
            assert not item.get("replaces")
            prior.append(item["comment"])
        assert len(prior) == nine["count"]
        results, changes = deep_review(
            files,
            prior,
            sources=src,
            standards=o.get("standards"),
            swiftlint=o.get("swiftlint"),
        )
        compact, events = deep_review(
            files,
            prior,
            sources=src,
            standards=o.get("standards"),
            swiftlint=o.get("swiftlint"),
            expanded=False,
        )
        assert events == [item for item in changes if item["layer"] == "review"]
        assert results[: len(compact)] == compact
        index = {(p, n): s for p, n, s in added_lines(files)}
        assert len(index) == six["positions"] and len(results) == len(prior) + sum(
            not item.get("replaces") for item in changes
        )
        for i, x in enumerate(changes, 1):
            c = x["comment"]
            x.update(uid=f"{k}-G{i:03}", excerpt=index[c["path"], c["line"]][:220])
        out.append(
            {
                **nine,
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
