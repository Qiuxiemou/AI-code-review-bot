"""Recreate the previous review set and add live deterministic checks, without labels."""

from io_data import ROOT, added_lines, write
from predict4 import data, inputs
from predict5 import read
from review_core.context_checks import augment
from review_core.diff_parser import get_allowed_positions
from review_core.evidence import preimage
from review_core.standards import complete
from review_core.validator import validate_comments

OUT = ROOT / "v6"


def previous(r, v4, v5, extra, removed):
    from predict5 import baseline

    prior = baseline(r, extra, v4, removed)
    assert v5["sha"] == r["sha"] and v5["id"] == r["id"]
    for item in v5["changes"]:
        if item["replaces"]:
            prior.remove(item["replaces"])
        prior.append(item["comment"])
    assert len(prior) == v5["count"]
    assert (
        validate_comments({"comments": prior}, get_allowed_positions(r["files"]))
        == prior
    )
    return prior


def generate():
    from predict5 import load_notes

    new = data("context6")
    extra = load_notes("checks/extra.txt")
    removed = set(read("v4/dedup.json"))
    v4 = read("v4/predictions.json")
    v5 = read("v5/predictions.json")
    out = []
    for (r, o), four, five in zip(inputs(), v4, v5, strict=True):
        k = r["id"]
        files = r["files"]
        prior = previous(r, four, five, extra, removed)
        src = o.get("sources", {}).copy()
        additional = new.pop(k, None)
        if additional:
            assert additional["sha"] == r["sha"]
            added = additional["sources"]
            assert not (src.keys() & added.keys())
            assert added.items() <= complete(files, added).items()
            for f in files:
                if f["filename"] in added:
                    assert preimage(f, added[f["filename"]]) is not None
            src.update(added)
        else:
            added = {}
        stats = {}
        comments, changes = augment(
            files, prior, sources=src, standards=o.get("standards"), stats=stats
        )
        index = {(p, n): s for p, n, s in added_lines(files)}
        assert len(index) == five["positions"]
        for i, item in enumerate(changes, 1):
            c = item["comment"]
            item.update(
                uid=f"{k}-C{i:02}",
                excerpt=index[c["path"], c["line"]][:220],
                extra_source=c["path"] in added,
            )
        out.append(
            {
                "id": k,
                "repo": r["repo"],
                "url": r["url"],
                "sha": r["sha"],
                "prior": len(prior),
                "count": len(comments),
                "positions": len(index),
                "more_files": len(added),
                "more_lines": sum(p in added for p, n in index),
                "stats": stats,
                "changes": changes,
            }
        )
    assert not new
    OUT.mkdir(exist_ok=True)
    write(OUT / "predictions.json", out)
    print(
        "PRs",
        len(out),
        "eligible",
        sum(bool(r["positions"]) for r in out),
        "new files",
        sum(r["more_files"] for r in out),
        "findings",
        sum(len(r["changes"]) for r in out),
    )


if __name__ == "__main__":
    generate()
