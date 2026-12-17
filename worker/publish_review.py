import argparse
import json
import os
import xml.etree.ElementTree as ET

from app.ci_client import get_ci_results
from app.github_client import (
    base_standards,
    find_existing_review,
    get_pr_details,
    get_pr_files,
    get_review_sources,
    publish_pr_review,
)
from review_core.additional import grouped_locations
from review_core.diff_parser import review_changes
from review_core.llm_client import review_diff
from review_core.pipeline import inline_comments
from review_core.recheck import enhanced_review as run_review
from review_core.standards import approved, file_notes

OWNER = "Qiuxiemou"
REPO = "ai-review-test"


def run_ai_review(
    pr_number: int,
    publish: bool = False,
    expected_sha: str | None = None,
    *,
    preview_advisory: bool = False,
    exhaustive: bool = False,
):
    if (preview_advisory or exhaustive) and publish:
        raise ValueError("Advisory preview cannot publish reviews")
    # 1. Read PR details and code changes
    pr = get_pr_details(OWNER, REPO, pr_number)
    head_sha = pr["head"]["sha"]

    if expected_sha is not None and head_sha != expected_sha:
        raise RuntimeError("PR no longer matches the CI head SHA")

    files = get_pr_files(OWNER, REPO, pr_number)
    diff, allowed_positions = review_changes(files)
    if pr.get("changed_files", len(files)) != len(files):
        raise RuntimeError("Incomplete list of pull request files")

    if not diff or not allowed_positions:
        print("No reviewable added lines.")
        return []

    # 2. Build review input
    ci = get_ci_results(OWNER, REPO, pr_number)

    ci_evidence = None

    if ci is not None:
        if ci["head_sha"] != head_sha:
            raise RuntimeError("CI results do not match reviewed head SHA")

        ruff_results = None
        if ci["ruff"] is not None:
            ruff_results = json.loads(ci["ruff"])

        pytest_results = None
        if ci["pytest"] is not None:
            root = ET.fromstring(ci["pytest"])
            suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
            pytest_results = {
                "tests": sum(int(s.get("tests", 0)) for s in suites),
                "failures": sum(int(s.get("failures", 0)) for s in suites),
                "errors": sum(int(s.get("errors", 0)) for s in suites),
                "skipped": sum(int(s.get("skipped", 0)) for s in suites),
            }

        ci_evidence = {
            "head_sha": ci["head_sha"],
            "workflow_run_id": ci["workflow_run_id"],
            "conclusion": ci["conclusion"],
            "ruff": ruff_results,
            "pytest": pytest_results,
        }

    sources = get_review_sources(OWNER, REPO, head_sha, files)
    standards = None
    if os.getenv("REVIEW_STANDARDS") == "1":
        standards = base_standards(OWNER, REPO, pr["base"]["sha"])
    if standards:
        print(
            json.dumps(
                {"file_notes": file_notes(files, approved(standards))},
                ensure_ascii=False,
            )
        )
    audit = []
    trace = []
    comments = run_review(
        files,
        head_sha,
        review_diff,
        ci=ci_evidence,
        standards=standards,
        enabled=os.getenv("REVIEW_CONTRACTS", "1") == "1",
        followup=os.getenv("REVIEW_FOLLOWUP") == "1",
        audit=audit,
        trace=trace,
        include_advisory=preview_advisory or exhaustive,
        exhaustive=exhaustive,
        sources=sources,
        policy=json.loads(os.getenv("REVIEW_POLICY_JSON") or "{}"),
        contracts={"title": pr.get("title", "")},
    )

    print(
        json.dumps(
            {"comments": comments},
            indent=2,
            ensure_ascii=False,
        )
    )

    if standards:
        print(
            json.dumps(
                {"advisory": [i["comment"] for i in audit if i.get("needs_context")]},
                ensure_ascii=False,
            )
        )
    locations = grouped_locations(audit, files, trace)
    if locations:
        print(json.dumps({"grouped_locations": locations}, ensure_ascii=False))
    if not comments:
        print("No valid findings to publish.")
        return []

    # 5. Recheck current commit
    latest_pr = get_pr_details(OWNER, REPO, pr_number)

    if latest_pr["head"]["sha"] != head_sha:
        raise RuntimeError("PR head SHA changed during review. Review cancelled.")

    # 6. Stable marker for deduplication
    marker = f"<!-- ai-review-bot:llm:{OWNER}/{REPO}:{pr_number}:{head_sha} -->"

    if not publish:
        if exhaustive or preview_advisory:
            print("Preview only. Optional findings cannot be published.")
        else:
            print("DRY RUN: nothing published. Use --publish to submit.")
        return comments

    existing_id = find_existing_review(OWNER, REPO, pr_number, marker)

    if existing_id is not None:
        print(f"Review already exists: {existing_id}")
        return

    # 8. Publish inline comments
    review = publish_pr_review(
        OWNER,
        REPO,
        pr_number,
        head_sha,
        inline_comments(comments),
        marker,
    )

    print(f"Review published! ID: {review['id']}")
    print(review.get("html_url", ""))


def main():
    parser = argparse.ArgumentParser(description="AI Pull Request Code Review")

    parser.add_argument(
        "pr_number",
        type=int,
        help="GitHub Pull Request number",
    )

    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--advisory",
        action="store_true",
        help="Preview optional findings as well. Calls the model and never publishes.",
    )
    group.add_argument(
        "--exhaustive",
        action="store_true",
        help="Preview optional checks and individual diagnostic locations. Never publish.",
    )
    group.add_argument(
        "--publish",
        action="store_true",
        help="Publish review comments to GitHub",
    )

    args = parser.parse_args()

    run_ai_review(
        pr_number=args.pr_number,
        publish=args.publish,
        preview_advisory=args.advisory,
        **({"exhaustive": True} if args.exhaustive else {}),
    )


if __name__ == "__main__":
    main()
