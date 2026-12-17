"""Run V7 without any grades, labels or additional model requests."""

from io_data import ROOT, added_lines, write
from predict4 import data, inputs
from predict5 import load_notes, read
from predict6 import previous
from review_core.review_delta import extend_review

OUT = ROOT / "v7"


def generate():
    more = data("context6")
    extra = load_notes("checks/extra.txt")
    removed = set(read("v4/dedup.json"))
    out = []
    for (r, o), four, five, six in zip(
        inputs(),
        read("v4/predictions.json"),
        read("v5/predictions.json"),
        read("v6/predictions.json"),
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
        files = r["files"]
        src = o.get("sources", {}) | more.get(k, {}).get("sources", {})
        results, changes = extend_review(
            files, prior, sources=src, standards=o.get("standards"), include_advice=True
        )
        ordinary, log = extend_review(
            files, prior, sources=src, standards=o.get("standards")
        )
        assert log == [i for i in changes if not i["advice"]]
        optional = [i["comment"] for i in changes if i["advice"]]
        assert not any(i.get("replaces") for i in changes if i["advice"])
        assert ordinary == [c for c in results if c not in optional]
        index = {(p, n): s for p, n, s in added_lines(files)}
        assert len(index) == six["positions"] and len(results) == len(prior) + sum(
            not item.get("replaces") for item in changes
        )
        for i, x in enumerate(changes, 1):
            c = x["comment"]
            x.update(uid=f"{k}-D{i:02}", excerpt=index[c["path"], c["line"]][:220])
        out.append(
            {**six, "prior": len(prior), "count": len(results), "changes": changes}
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
