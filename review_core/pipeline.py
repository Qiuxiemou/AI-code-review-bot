"""Line-bounded review units shared by preview, CI and offline benchmarking."""

import re
from collections import defaultdict

from .diff_parser import HUNK_PATTERN, added_lines, reviewable
from .policy import for_chunk, hints
from .standards import CATALOG, approved, complete, consolidate, needs_context, scan
from .validator import validate_comments

CHUNK_CHARS = 48_000
CONTEXT_CHARS = 32_000
STAGES = ("behavior", "omissions")


def numbered(file):
    line = None
    for raw in file["patch"].split("\n"):
        h = HUNK_PATTERN.match(raw)
        if h:
            line = int(h[1])
            yield None, raw
        elif raw.startswith("@@"):
            line = None
        elif line is not None and raw.startswith(("+", " ")):
            n = line if line > 0 and raw.startswith("+") else None
            yield n, f"{'+' if n else '='}{line} {raw[1:]}"
            line += 1
        elif line is not None and raw.startswith("-"):
            yield None, raw


def chunks(files, limit=CHUNK_CHARS):
    """Split at file boundaries when possible. Oversize lines use explicit excerpts."""
    group, allowed, size = [], [], 0
    for f in files:
        if not reviewable(f):
            continue
        path = f["filename"]
        if size and size + len(f["patch"]) + len(path) > limit and allowed:
            yield group, allowed
            group, allowed, size = [], [], 0
        block = None
        last_lines = []
        for n, text in numbered(f):
            if len(text) > limit // 2:
                half = limit // 5
                text = (
                    text[:half]
                    + f" …[省略 {len(text) - 2 * half} 字符]… "
                    + text[-half:]
                )
            if size + len(text) + len(path) + 1 > limit:
                if allowed:
                    yield group, allowed
                group, allowed, size, block = [], [], 0, None
            if block is None:
                block = {"path": path, "lines": []}
                if last_lines and not text.startswith("@@"):
                    block["preceding_context"] = list(last_lines)
                group.append(block)
                size += len(path)
            if text.startswith("@@"):
                last_lines = []
            block["lines"].append(text)
            size += len(text) + 1
            if n:
                allowed.append({"path": path, "line": n, "side": "RIGHT"})
            last_lines = (last_lines + [re.sub(r"^\+", "=", text)[:300]])[-6:]
    if allowed:
        yield group, allowed


def verified_files(files, sources):
    """Only include text matching the patch at every added line."""
    out = {}
    for file in files:
        path = file["filename"]
        src = sources.get(path)
        if not isinstance(src, str) or "\x00" in src or not reviewable(file):
            continue
        lines = src.split("\n")
        edits = list(added_lines([file]))
        if edits and all(
            n <= len(lines) and lines[n - 1].removesuffix("\r") == s
            for _, n, s in edits
        ):
            out[path] = lines
    return out


def context_for(files, allowed, sources, budget=CONTEXT_CHARS):
    by_path = defaultdict(list)
    for p in allowed:
        by_path[p["path"]].append(p["line"])
    data = []
    # Reserve some room for calls, tests and interface changes outside this chunk.
    remaining = budget
    for path, nums in by_path.items():
        lines = sources.get(path)
        if not lines:
            continue
        room = remaining * 3 // 4
        if sum(map(len, lines)) + len(lines) <= room:
            parts = [(1, "\n".join(lines))]
        else:
            parts = []
            end = 0
            for n in nums:
                start = max(end + 1, n - 24)
                if n <= end or room < 100:
                    continue
                end = min(len(lines), n + 24)
                snippet = "\n".join(lines[start - 1 : end])[:room]
                parts.append((start, snippet))
                room -= len(snippet)
        for start, text in parts:
            data.append(
                {
                    "path": path,
                    "start": start,
                    "text": text,
                    "complete": start == 1 and text == "\n".join(lines),
                }
            )
            remaining -= len(text)
        if remaining < 100:
            break
    # Prioritize evidence sharing a changed identifier; never treat it as a target.
    if len(files) > len(by_path) and remaining > 200:
        names = set()
        for f in files:
            if f["filename"] in by_path:
                names.update(re.findall(r"\b[A-Za-z_]\w{5,}\b", f["patch"][:12000]))
        windows = []
        for f in files:
            if f["filename"] in by_path or not reviewable(f):
                continue
            lines = f["patch"][:24000].split("\n")
            scores = [
                len(names.intersection(re.findall(r"\b[A-Za-z_]\w{5,}\b", v)))
                for v in lines
            ]
            best = max(scores)
            if best:
                i = scores.index(best)
                windows.append(
                    (
                        best,
                        f["filename"],
                        "\n".join(lines[max(i - 5, 0) : i + 6])[:1800],
                    )
                )
        for _, path, excerpt in sorted(windows, reverse=True):
            if remaining < 200:
                break
            data.append({"path": path, "related_patch": excerpt[:remaining]})
            remaining -= len(excerpt)
    return data


def plan(
    files,
    head_sha,
    *,
    sources=None,
    ci=None,
    contracts=None,
    policy=None,
    limit=CHUNK_CHARS,
    standards=None,
    automated=None,
):
    if ci is not None and ci.get("head_sha") != head_sha:
        raise ValueError("CI head SHA mismatch")
    diagnostic = hints(files, policy) if policy else []
    rules = approved(standards)
    if rules:
        sources = complete(files, sources)
    checked = verified_files(files, sources or {})
    for i, (diff, allowed) in enumerate(chunks(files, limit), 1):
        payload = {
            "head_sha": head_sha,
            "chunk": i,
            "diff": diff,
            "context": context_for(files, allowed, checked),
            "contracts": contracts,
            "ci_results": ci,
        }
        if rules:
            payload["project_rules"] = [
                {
                    "number": number,
                    "name": CATALOG[code][0],
                    "criterion": CATALOG[code][1],
                }
                for code, number in rules.items()
            ]
            positions = {(pos["path"], pos["line"]) for pos in allowed}
            payload["automated"] = [
                x["comment"]
                for x in automated or []
                if (x["comment"]["path"], x["comment"]["line"]) in positions
            ]
        if policy:
            payload["policy_guidance"] = (
                "规则由项目方配置。review_hints 仅供复查，需核实实际约定和反例，不能自动转成意见。"
            )
            payload["policy"] = policy
            payload["review_hints"] = for_chunk(diagnostic, allowed)
        yield payload, allowed


def run_review(
    files,
    head_sha,
    model,
    *,
    standards=None,
    diagnostics=None,
    swiftlint=None,
    audit=None,
    include_advisory=False,
    **kwargs,
):
    findings = scan(
        files, kwargs.get("sources"), approved(standards), diagnostics, swiftlint
    )
    comments = []
    all_allowed = []
    for payload, allowed in plan(
        files,
        head_sha,
        standards=standards,
        automated=[x for x in findings if include_advisory or not needs_context(x)],
        **kwargs,
    ):
        all_allowed.extend(allowed)
        previous = []
        for stage in STAGES:
            result = model(dict(payload, stage=stage, previous=previous.copy()))
            previous.extend(validate_comments(result, allowed))
        comments.extend(previous)
    merged = list(consolidate(findings, comments))
    if audit is not None:
        audit.extend(merged)
    comments.extend(
        item["comment"]
        for item in merged
        if not item["duplicate"] and (include_advisory or not item["needs_context"])
    )
    return validate_comments({"comments": comments}, all_allowed)


def inline_comments(comments):
    """Keep independent issues in evaluation. Group only at the GitHub boundary."""
    out = {}
    for c in comments:
        key = c["path"], c["line"], c["side"]
        if key in out:
            out[key]["body"] += "\n\n" + c["body"]
        else:
            out[key] = dict(c)
    return list(out.values())
