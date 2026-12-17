import os
import time
from pathlib import Path

import httpx
import jwt

GITHUB_API = "https://api.github.com"

HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2026-03-10",
}


def create_app_jwt():
    app_id = os.environ["GITHUB_APP_ID"]
    key_path = os.environ["GITHUB_PRIVATE_KEY_PATH"]

    private_key = Path(key_path).read_text(encoding="utf-8")

    now = int(time.time())

    payload = {
        "iat": now - 60,
        "exp": now + 540,
        "iss": app_id,
    }

    return jwt.encode(
        payload,
        private_key,
        algorithm="RS256",
    )


def get_installation_token(owner: str, repo: str):
    app_jwt = create_app_jwt()

    jwt_headers = {
        **HEADERS,
        "Authorization": f"Bearer {app_jwt}",
    }

    with httpx.Client(timeout=20) as client:
        installation_response = client.get(
            f"{GITHUB_API}/repos/{owner}/{repo}/installation",
            headers=jwt_headers,
        )
        installation_response.raise_for_status()

        installation_id = installation_response.json()["id"]

        token_response = client.post(
            f"{GITHUB_API}/app/installations/{installation_id}/access_tokens",
            headers=jwt_headers,
        )
        token_response.raise_for_status()

        return token_response.json()["token"]


def post_pr_comment(
    owner: str,
    repo: str,
    pr_number: int,
    comment: str,
):
    token = get_installation_token(owner, repo)

    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
    }

    with httpx.Client(timeout=20) as client:
        response = client.post(
            f"{GITHUB_API}/repos/{owner}/{repo}/issues/{pr_number}/comments",
            headers=headers,
            json={"body": comment},
        )

        response.raise_for_status()

        return response.json()["id"]


def find_existing_comment(
    owner: str,
    repo: str,
    pr_number: int,
    marker: str,
):
    token = get_installation_token(owner, repo)

    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
    }

    url = f"{GITHUB_API}/repos/{owner}/{repo}/issues/{pr_number}/comments"

    with httpx.Client(timeout=20) as client:
        for page in range(1, 11):
            response = client.get(
                url,
                headers=headers,
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()

            comments = response.json()

            for comment in comments:
                if marker in comment.get("body", ""):
                    return comment["id"]

            if len(comments) < 100:
                return None

    raise RuntimeError("Too many comments to verify safely")


def get_repository_id(owner: str, repo: str) -> int:
    token = get_installation_token(owner, repo)

    with httpx.Client(timeout=20) as client:
        response = client.get(
            f"{GITHUB_API}/repos/{owner}/{repo}",
            headers={
                **HEADERS,
                "Authorization": f"Bearer {token}",
            },
        )
        response.raise_for_status()
        return response.json()["id"]


def get_pr_details(
    owner: str,
    repo: str,
    pr_number: int,
):
    token = get_installation_token(owner, repo)

    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
    }

    url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}"

    with httpx.Client(timeout=30) as client:
        response = client.get(url, headers=headers)
        response.raise_for_status()

        return response.json()


def get_pr_files(
    owner: str,
    repo: str,
    pr_number: int,
):
    token = get_installation_token(owner, repo)

    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
    }

    url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/files"

    all_files = []

    with httpx.Client(timeout=30) as client:
        for page in range(1, 31):
            response = client.get(
                url,
                headers=headers,
                params={
                    "per_page": 100,
                    "page": page,
                },
            )
            response.raise_for_status()

            files = response.json()
            all_files.extend(files)

            if len(files) < 100:
                break

    return all_files


def find_existing_review(
    owner: str,
    repo: str,
    pr_number: int,
    marker: str,
):
    token = get_installation_token(owner, repo)

    url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"

    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
    }

    with httpx.Client(timeout=30) as client:
        for page in range(1, 31):
            response = client.get(
                url,
                headers=headers,
                params={"per_page": 100, "page": page},
            )
            response.raise_for_status()

            reviews = response.json()

            for review in reviews:
                if (
                    marker in (review.get("body") or "")
                    and review.get("state") != "PENDING"
                ):
                    return review["id"]

            if len(reviews) < 100:
                return None

    raise RuntimeError("Unable to check all existing reviews")


def publish_pr_review(
    owner: str,
    repo: str,
    pr_number: int,
    head_sha: str,
    comments: list,
    marker: str,
):
    token = get_installation_token(owner, repo)

    url = f"{GITHUB_API}/repos/{owner}/{repo}/pulls/{pr_number}/reviews"

    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
    }

    data = {
        "commit_id": head_sha,
        "event": "COMMENT",
        "body": ("AI Code Review\n\n" + marker),
        "comments": comments,
    }

    with httpx.Client(timeout=30) as client:
        response = client.post(
            url,
            headers=headers,
            json=data,
        )
        response.raise_for_status()

        return response.json()


def get_review_sources(owner, repo, head_sha, files):
    """Optional same-commit context for supported, changed text files only."""
    import re
    from urllib.parse import quote

    from review_core.diff_parser import added_lines, reviewable

    limit = int(os.getenv("REVIEW_CONTEXT_FILES", "0"))
    if limit <= 0:
        return {}
    if not re.fullmatch(r"[0-9a-fA-F]{40}", head_sha):
        raise ValueError("Expected a full commit SHA")
    targets = []
    for f in files:
        path = f["filename"]
        if (
            not reviewable(f)
            or f.get("status") in ("added", "removed")
            or f["patch"].startswith("@@ -0,0")
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            continue
        count = sum(1 for _ in added_lines([f]))
        if not count:
            continue
        weight = 1 + 3 * bool(
            re.search("test|spec|sample|example|mock|fixture", path, re.IGNORECASE)
        )
        weight += 6 * bool(re.search(r"\.(md|json|xml|toml|txt|yml|yaml)$", path))
        targets.append(((min(count, 80) + 4) / weight, path))
    if not targets:
        return {}
    token = get_installation_token(owner, repo)
    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.raw+json",
    }
    result = {}
    with httpx.Client(timeout=20) as client:
        for _, path in sorted(targets, key=lambda pair: -pair[0])[:limit]:
            url = f"{GITHUB_API}/repos/{owner}/{repo}/contents/{quote(path, safe='/')}"
            try:
                with client.stream(
                    "GET", url, headers=headers, params={"ref": head_sha}
                ) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for piece in response.iter_bytes():
                        data.extend(piece)
                        if len(data) > 1_000_000:
                            break
                    else:
                        result[path] = data.decode("utf-8")
            except (httpx.HTTPError, UnicodeDecodeError):
                print(f"Full source unavailable for {path!r}. Using patch only.")
    return result


def base_standards(owner, repo, sha):
    """Only the base revision can activate known criteria, never the proposed change."""
    import re

    if not re.fullmatch(r"[0-9a-fA-F]{40}", sha or ""):
        raise ValueError("Expected a pinned base SHA")
    token = get_installation_token(owner, repo)
    headers = {
        **HEADERS,
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.raw+json",
    }
    url = f"{GITHUB_API}/repos/{owner}/{repo}/contents/AGENTS.md"
    with (
        httpx.Client(timeout=20) as client,
        client.stream("GET", url, headers=headers, params={"ref": sha}) as response,
    ):
        if response.status_code == 404:
            return None
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_bytes():
            raw.extend(chunk)
            if len(raw) > 128000:
                raise ValueError("Oversize AGENTS.md")
        return raw.decode("utf8")
