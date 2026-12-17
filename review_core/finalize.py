"""Merge tool/LLM duplicates that describe the same repair at the same location."""

import re

from .pipeline import run_review

# Match an action as well as its object. Avoid suppressing unrelated comments
# that happen to name an API on the same line.
REPAIRS = {
    "cs18": (r"左[花大]括号|Allman", r"独占一行|换行|下一行"),
    "py6": (r"\bSession\b|会话", r"上下文管理|with\s+Session"),
    "py3": (r"\bprint\b", r"移除|删除|日志|logger"),
}


def repeated(issue, previous):
    checks = REPAIRS.get(issue["rule"])
    if not checks:
        return False
    return any(
        c["path"] == issue["comment"]["path"]
        and c["line"] in issue["lines"]
        and all(re.search(regex, c["body"], re.IGNORECASE) for regex in checks)
        for c in previous
    )


def review(files, head_sha, model, *, audit=None, **options):
    evidence = []
    comments = run_review(files, head_sha, model, audit=evidence, **options)
    appended = [
        x
        for x in evidence
        if not x["duplicate"]
        and (options.get("include_advisory") or not x["needs_context"])
    ]
    if appended:
        n = len(comments) - len(appended)
        if comments[n:] != [x["comment"] for x in appended]:
            raise ValueError("Inconsistent automated comment ordering")
        prior = comments[:n]
        comments = prior.copy()
        for x in appended:
            if repeated(x, prior):
                x.update(duplicate=True, disposition="same_repair")
            else:
                comments.append(x["comment"])
    if audit is not None:
        audit.extend(evidence)
    return comments
