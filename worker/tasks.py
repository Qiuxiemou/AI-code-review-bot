import os
from app.github_client import get_pr_details
from sqlalchemy import select
from worker.publish_review import run_ai_review

from app.database import (
    Comment,
    ReviewRun,
    SessionLocal,
)
from app.github_client import (
    find_existing_comment,
    post_pr_comment,
    get_repository_id,
)

def process_pull_request(run_id: int):
    print(f"Processing run {run_id}", flush=True)

    owner = "Qiuxiemou"
    repo = "ai-review-test"

    with SessionLocal.begin() as session:
        run = session.execute(
            select(ReviewRun)
            .where(ReviewRun.id == run_id)
            .with_for_update()
        ).scalar_one_or_none()

        if run is None:
            raise ValueError(f"Run {run_id} not found")

        if run.status == "completed":
            print("Already completed, skipping", flush=True)
            return

        if run.status not in ("pending", "failed"):
            print(
                f"Unexpected status: {run.status}",
                flush=True,
            )
            return

        existing_record = session.execute(
            select(Comment).where(
                Comment.review_run_id == run_id
            )
        ).scalar_one_or_none()

        if existing_record is not None:
            run.status = "completed"
            return


        pr_number = run.pr_number


        if run.repository_id != get_repository_id(owner, repo):
            raise ValueError(
                "Task repository does not match target repository"
            )

        marker = f"<!-- ai-review-bot:run:{run_id} -->"

        existing_comment_id = find_existing_comment(
            owner,
            repo,
            pr_number,
            marker,
        )


        if existing_comment_id is not None:
            comment_id = existing_comment_id
        else:
            message = (
                f"已收到 PR #{pr_number}，"
                f"已记录本次提交。\n\n{marker}"
            )

            comment_id = post_pr_comment(
                owner,
                repo,
                pr_number,
                message,
            )

        session.add(
            Comment(
                review_run_id=run_id,
                github_comment_id=comment_id,
            )
        )

        run.status = "completed"

    print(
        f"Run {run_id} completed, "
        f"comment ID: {comment_id}",
        flush=True,
    )



def process_ci_completed(
    pr_number: int,
    expected_sha: str,
    workflow_run_id: int,
):
    """Verify that a completed CI run belongs to the current PR."""

    owner = "Qiuxiemou"
    repo = "ai-review-test"

    print(
        f"CI completed: run={workflow_run_id}, "
        f"PR=#{pr_number}",
        flush=True,
    )

    pr = get_pr_details(owner, repo, pr_number)
    current_sha = pr["head"]["sha"]

    if current_sha != expected_sha:
        print(
            "Skipping outdated CI run: "
            f"expected={expected_sha}, "
            f"current={current_sha}",
            flush=True,
        )
        return

    if pr["state"] != "open":
        print("PR is not open, skipping", flush=True)
        return

    print(
        f"CI event verified for PR #{pr_number}. "
        "Ready for AI review.",
        flush=True,
    )

    run_ai_review(
        pr_number=pr_number,
        publish=True,
        expected_sha=expected_sha,
    )
