"""Fresh Qodo generation. Never imports references, saved reviews or adjudications."""

import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path

from io_data import ROOT, rows
from review_core.llm_client import PROMPT_PATH, review_diff
from review_core.pipeline import STAGES, plan, run_review


def generate(destination=None, use_profiles=False, subset=()):
    with gzip.open(ROOT / "bench/sources.json.gz", "rt") as f:
        context = json.load(f)
    profiles = (
        json.loads((ROOT / "checks/profiles.json").read_text()) if use_profiles else {}
    )
    records = {r["id"]: r for r in rows() if r["dataset"] == "Qodo"}
    if set(subset) - records.keys():
        raise ValueError("Unknown Qodo ID")
    if destination is not None:
        if not (os.getenv("GEMINI_API_KEY") and os.getenv("GEMINI_MODEL")):
            raise RuntimeError(
                "Set GEMINI_API_KEY and GEMINI_MODEL before fresh generation"
            )
        destination.mkdir(parents=True, exist_ok=False)
    count = 0
    samples = 0
    prompt = hashlib.sha256(PROMPT_PATH.read_bytes()).hexdigest()
    for k, r in records.items():
        if subset and k not in subset:
            continue
        if k in context and r["sha"] != context[k]["sha"]:
            raise RuntimeError(f"Source SHA mismatch: {k}")
        options = {
            "sources": context.get(k, {}).get("sources", {}),
            "policy": profiles.get(r["repo"], {}),
        }
        expected = sum(len(STAGES) for _ in plan(r["files"], r["sha"], **options))
        count += expected
        samples += 1
        if destination is None:
            continue
        calls = []

        def ask(payload, calls=calls):
            result = review_diff(payload)
            raw = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode()
            calls.append(
                {
                    "chunk": payload["chunk"],
                    "stage": payload["stage"],
                    "input_sha256": hashlib.sha256(raw).hexdigest(),
                    "response": result,
                }
            )
            return result

        comments = run_review(r["files"], r["sha"], ask, **options)
        if len(calls) != expected:
            raise RuntimeError(f"Missing stages: {k}")
        record = {
            "id": k,
            "url": r["url"],
            "sha": r["sha"],
            "requested_model": os.environ["GEMINI_MODEL"],
            "prompt_sha256": prompt,
            "policy": options["policy"],
            "calls": calls,
            "comments": comments,
        }
        with (destination / f"{k}.json").open("x", encoding="utf8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)
        print(k, len(comments), "comments", flush=True)
    return {
        "samples": samples,
        "planned_calls": count,
        "generated": destination is not None,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--generate",
        type=Path,
        metavar="NEW_OUTPUT_DIRECTORY",
        help="Contact Gemini and write fresh replies. Default only counts requests.",
    )
    parser.add_argument(
        "--profiles", action="store_true", help="Enable optional post-analysis policies"
    )
    parser.add_argument("--ids", nargs="+", help="Optional subset, e.g. Q001 Q068")
    args = parser.parse_args()
    print(generate(args.generate, args.profiles, args.ids or ()))
