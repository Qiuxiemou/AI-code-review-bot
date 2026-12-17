"""Run all local checks and replay the focused response fixtures. No reference input."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

from io_data import ROOT, added_lines, write
from predict4 import inputs
from review_core.contracts import detect
from review_core.diff_parser import get_allowed_positions
from review_core.llm_client import review_diff
from review_core.recheck import strengthen, targeted
from review_core.validator import validate_comments

OUT = ROOT / "v5"


def read(name):
    return json.loads((ROOT / name).read_text())


def load_notes(path):
    groups = defaultdict(list)
    for line in (ROOT / path).read_text().splitlines():
        k, i, n, tag, body = line.split(" ", 4)
        groups[f"Q{int(k):03}"].append((int(i), int(n), f"【{tag}】{body}"))
    return groups


def materialize(r, notes):
    return [
        {"path": r["files"][i]["filename"], "line": line, "side": "RIGHT", "body": body}
        for i, line, body in notes[r["id"]]
    ]


def baseline(r, extra, frozen, removed):
    k = r["id"]
    name = f"baseline/reviews/{k}.json"
    old = read(name)["comments"] if (ROOT / name).exists() else []
    old += materialize(r, extra)
    assert len(old) == frozen["v3"] and r["sha"] == frozen["sha"]
    old += [
        x["comment"]
        for x in frozen["audit"]
        if not x["duplicate"] and x["id"] not in removed
    ]
    assert (
        validate_comments({"comments": old}, get_allowed_positions(r["files"])) == old
    )
    return old


def replay_model(expected):
    def answer(payload):
        assert (
            payload["stage"] == "omissions"
            and payload["review_scope"] == "behavior_followup"
        )
        anchors = {
            (f["path"], int(line.split(" ", 1)[0][1:]))
            for f in payload["diff"]
            for line in f["lines"]
            if line.startswith("+") and line.split(" ", 1)[0][1:].isdigit()
        }
        return {"comments": [c for c in expected if (c["path"], c["line"]) in anchors]}

    return answer


def generate(destination=None, ids=()):
    out = destination or OUT
    extra = load_notes("checks/extra.txt")
    notes = {} if destination else load_notes("checks/review5.txt")
    raw = read("v4/predictions.json")
    removed = set(read("v4/dedup.json"))
    tools = read("bench/native5.json")
    if ids and (not destination or set(ids) - {x["id"] for x in raw}):
        raise ValueError("Specify valid IDs with --generate")
    out.mkdir(exist_ok=not destination, parents=True)
    output = []
    for original, (r, o) in zip(raw, inputs(), strict=True):
        k = r["id"]
        if ids and k not in ids:
            continue
        assert k == original["id"]
        prior = baseline(r, extra, original, removed)
        files = r["files"]
        verified = detect(files, o.get("sources"), o.get("standards"))
        current, audit = strengthen(prior, verified)
        stats = {}
        expected = materialize(r, notes) if not destination else []
        model = review_diff if destination else replay_model(expected)
        more = targeted(
            files,
            r["sha"],
            current,
            model,
            sources=o.get("sources"),
            standards=o.get("standards"),
            native=tools.get(k),
            stats=stats,
        )
        if not destination:
            assert more == expected
        assert stats["chunks"] * 2 == original["mock_calls"]
        index = {(p, n): t for p, n, t in added_lines(files)}
        comments = validate_comments(
            {"comments": current + more}, get_allowed_positions(files)
        )
        assert len(comments) == len(current) + len(more)
        for c in more:
            audit.append(
                {
                    "comment": c,
                    "replaces": None,
                    "rule": "provider" if destination else "codex",
                }
            )
        for j, item in enumerate(audit, 1):
            c = item["comment"]
            item["uid"] = f"{k}-B{j:02}"
            item["excerpt"] = index[c["path"], c["line"]][:200]
        result = {
            "id": k,
            "repo": r["repo"],
            "url": r["url"],
            "sha": r["sha"],
            "prior": len(prior),
            "positions": len(index),
            "stats": stats,
            "checked_files": len(tools.get(k, {})),
            "changes": audit,
            "count": len(comments),
        }
        if destination:
            write(out / (k + ".json"), result)
        output.append(result)
    write(out / "predictions.json", output)
    print(
        "PRs",
        len(output),
        "with positions",
        sum(bool(x["positions"]) for x in output),
        "changes",
        sum(len(x["changes"]) for x in output),
        "replaced",
        sum(bool(c["replaces"]) for x in output for c in x["changes"]),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--generate",
        type=Path,
        help="Explicit opt-in. Send a fresh follow-up to the configured Gemini model in a new directory.",
    )
    ap.add_argument("--ids", nargs="+")
    args = ap.parse_args()
    generate(args.generate, args.ids or ())
