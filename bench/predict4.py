"""Generate findings using only PR inputs, repository policy, native diagnostics and V3 replies."""

import gzip
import hashlib
import json
from collections import Counter, defaultdict

from io_data import ROOT, added_lines, rows, write
from review_core.pipeline import run_review
from review_core.standards import approved, complete, file_notes

OUT = ROOT / "v4"


def data(name):
    path = ROOT / "bench" / (name + ".json.gz")
    return json.loads(gzip.decompress(path.read_bytes()))


def inputs():
    policy = data("standards")
    sources = data("context4")
    lint = json.loads((ROOT / "bench/diagnostics.json").read_text())
    for r in rows():
        k = r["id"]
        if k not in policy["index"]:
            assert r["dataset"] != "Qodo"
            yield r, {}
            continue
        meta = policy["index"][k]
        assert r["sha"] == meta["sha"] == sources[k]["sha"]
        assert r["repo"] == meta["repo"]
        doc = policy["docs"][r["repo"]]
        assert hashlib.sha256(doc.encode()).hexdigest() == meta["policy_sha256"]
        assert all(f["filename"] != "AGENTS.md" for f in r["files"])
        assert len(approved(doc)) == doc.count("## ")
        yield (
            r,
            {
                "sources": sources[k]["sources"],
                "standards": doc,
                "diagnostics": lint.get(k, {}),
                "swiftlint": meta.get("swiftlint"),
            },
        )


def replay(r, options, extra):
    k = r["id"]
    files = r["files"]
    path = ROOT / f"baseline/reviews/{k}.json"
    prev = json.loads(path.read_text())["comments"] if path.exists() else []
    plus = [
        {"path": files[i]["filename"], "line": n, "side": "RIGHT", "body": body}
        for i, n, body in extra
    ]
    positions = list(added_lines(files))
    assert bool(positions) == path.exists()
    index = {(p, n): s for p, n, s in positions}
    seen = []

    def saved(payload):
        seen.append(payload["stage"])
        if options:
            assert payload["project_rules"]
        keys = {
            (f["path"], int(t.split(" ", 1)[0][1:]))
            for f in payload["diff"]
            for t in f["lines"]
            if t.startswith("+") and t.split(" ", 1)[0][1:].isdigit()
        }
        return {
            "comments": [
                c
                for c in (prev if payload["stage"] == "behavior" else plus)
                if (c["path"], c["line"]) in keys
            ]
        }

    audit = []
    output = run_review(
        files, r["sha"], saved, audit=audit, include_advisory=True, **options
    )
    assert len(output) == len(prev) + len(plus) + sum(not x["duplicate"] for x in audit)
    assert seen == ["behavior", "omissions"] * (len(seen) // 2)
    for i, x in enumerate(audit, 1):
        c = x["comment"]
        x["id"] = k + f"-R{i:03}"
        x["excerpt"] = index[c["path"], c["line"]][:180]
    full = complete(files, options["sources"]) if options else {}
    return {
        "id": k,
        "sha": r["sha"],
        "positions": len(index),
        "reviewed": bool(seen),
        "mock_calls": len(seen),
        "v3": len(prev) + len(plus),
        "rules": len(approved(options.get("standards"))),
        "full": len(full),
        "checked_lines": sum(p in full for p, n in index),
        "linted": len(options.get("diagnostics", {})),
        "audit": audit,
        "file_notes": file_notes(files, approved(options.get("standards"))),
    }


def predict():
    extra = defaultdict(list)
    for line in (ROOT / "checks/extra.txt").read_text().splitlines():
        k, i, n, tag, body = line.split(" ", 4)
        extra[f"Q{int(k):03}"].append((int(i), int(n), f"【{tag}】" + body))
    results = [replay(r, options, extra[r["id"]]) for r, options in inputs()]
    OUT.mkdir(exist_ok=True)
    write(OUT / "predictions.json", results)
    hist = Counter(
        x["rule"] for rec in results for x in rec["audit"] if not x["duplicate"]
    )
    print(
        "PRs",
        len(results),
        "reviewable",
        sum(r["reviewed"] for r in results),
        "automatic",
        sum(hist.values()),
        "duplicates",
        sum(x["duplicate"] for r in results for x in r["audit"]),
    )
    print(hist)


if __name__ == "__main__":
    predict()
