"""Check release output against the original run. No references as inputs."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from io_data import ROOT, write
from predict4 import OUT, inputs
from review_core.finalize import review
from review_core.llm_client import review_diff
from review_core.standards import approved, file_notes


def release():
    extra = defaultdict(list)
    for line in (ROOT / "checks/extra.txt").read_text().splitlines():
        k, i, n, tag, body = line.split(" ", 4)
        extra[f"Q{int(k):03}"].append((int(i), int(n), f"【{tag}】" + body))
    raw = json.loads((OUT / "predictions.json").read_text())
    removed = []
    for original, (r, options) in zip(raw, inputs(), strict=True):
        k = r["id"]
        assert original["id"] == k
        if not options:
            continue
        prev = json.loads((ROOT / f"baseline/reviews/{k}.json").read_text())["comments"]
        prev.extend(
            {
                "path": r["files"][i]["filename"],
                "line": n,
                "side": "RIGHT",
                "body": body,
            }
            for i, n, body in extra[k]
        )

        def replay(payload, prev=prev):
            if payload["stage"] == "omissions":
                return {"comments": []}
            keys = {
                (f["path"], int(t.split(" ", 1)[0][1:]))
                for f in payload["diff"]
                for t in f["lines"]
                if t.startswith("+") and t.split(" ", 1)[0][1:].isdigit()
            }
            return {"comments": [c for c in prev if (c["path"], c["line"]) in keys]}

        all_items = []
        comments = review(
            r["files"],
            r["sha"],
            replay,
            audit=all_items,
            include_advisory=True,
            **options,
        )
        for item, prior in zip(all_items, original["audit"], strict=True):
            assert item["comment"] == prior["comment"] and item["rule"] == prior["rule"]
            if item["disposition"] == "same_repair":
                assert not prior["duplicate"]
                removed.append(prior["id"])
            else:
                assert item["disposition"] == prior["disposition"]
        assert len(comments) == len(prev) + sum(not a["duplicate"] for a in all_items)
    write(OUT / "dedup.json", removed)
    print("Repeated repairs:", len(removed))


def fresh(out, ids):
    candidates = [(r, o) for r, o in inputs() if o and (not ids or r["id"] in ids)]
    if set(ids) - {r["id"] for r, _ in candidates}:
        raise ValueError("Unknown ID")
    out.mkdir(exist_ok=False, parents=True)
    for r, o in candidates:
        calls = []

        def ask(payload, calls=calls):
            response = review_diff(payload)
            calls.append(
                {
                    "input_hash": hashlib.sha256(
                        json.dumps(payload, ensure_ascii=False).encode()
                    ).hexdigest(),
                    "stage": payload["stage"],
                    "chunk": payload["chunk"],
                    "response": response,
                }
            )
            return response

        audit = []
        output = review(r["files"], r["sha"], ask, audit=audit, **o)
        write(
            out / (r["id"] + ".json"),
            {
                "id": r["id"],
                "sha": r["sha"],
                "comments": output,
                "audit": audit,
                "file_notes": file_notes(r["files"], approved(o["standards"])),
                "calls": calls,
            },
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--generate",
        type=Path,
        help="New output directory. This option sends PR data to the configured Gemini model.",
    )
    parser.add_argument("--ids", nargs="+", default=[])
    args = parser.parse_args()
    if args.generate:
        fresh(args.generate, args.ids)
    elif args.ids:
        parser.error("--ids requires --generate")
    else:
        release()
