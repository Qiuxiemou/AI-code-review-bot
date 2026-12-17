"""Composition layer for version 10. Extra provider calls require explicit opt-in."""

import hashlib
from collections import defaultdict

from .additional import additional
from .context_checks import augment
from .contracts import detect
from .deep_review import deep_review
from .diff_parser import added_lines, get_allowed_positions
from .evidence import events
from .finalize import review
from .pipeline import plan
from .review_consistency import inspect_changes
from .review_delta import extend_review
from .standards import complete
from .validator import validate_comments

# Replace only machine-written unused-binding comments on the identical anchor.
SHALLOW = {
    "delegate.argument": "noUnusedFunctionParameters",
    "state.unwritten": "noUnusedVariables",
    "ui.loading": "noUnusedVariables",
}


def strengthen(previous, findings):
    items = previous.copy()
    audit = []
    for issue in findings:
        c = issue["comment"]
        loc = (c["path"], c["line"])
        token = SHALLOW.get(issue["rule"])
        prior = None
        if token:
            for i, p in enumerate(items):
                if (p["path"], p["line"]) == loc and p["body"].startswith(
                    "【格式】Biome 的 " + token + " 检查发现"
                ):
                    prior = items.pop(i)
                    break
        if c in items:
            continue
        items.append(c)
        audit.append(dict(issue, replaces=prior))
    return items, audit


def evidence(files, sources, native=None):
    """Closed scope, exact path, content hash and changed-line checks for tool output."""
    anchors = {(p, n) for p, n, _ in added_lines(files)}
    paired = list(events(files))
    tools = []
    if native:
        texts = complete(files, sources)
        for path, record in native.items():
            if (
                path not in texts
                or hashlib.sha256(texts[path].encode()).hexdigest() != record["sha256"]
            ):
                raise ValueError("Incorrect source for native diagnostics")
            for n, code, msg in record["items"]:
                if (path, n) not in anchors:
                    raise ValueError("Diagnostic outside diff")
                tools.append(
                    {"path": path, "line": n, "code": code, "message": msg[:240]}
                )
    return paired, tools


def select_evidence(paired, tools, allowed):
    loc = {(a["path"], a["line"]) for a in allowed}

    def selected(items):
        return [e for e in items if (e["path"], e["line"]) in loc]

    priority = {
        "lost_wait": 7,
        "branch": 4,
        "exit": 4,
        "arguments": 3,
        "value": 3,
        "assertion": 2,
        "number": 1,
    }
    choices = sorted(
        selected(paired),
        key=lambda e: (
            -sum(priority.get(s, 0) for s in e["signals"]),
            -e["similarity"],
        ),
    )
    # Round robin across files so a large file cannot monopolize the evidence budget.
    queues = defaultdict(list)
    for event in choices:
        queues[event["path"]].append(event)
    kept = []
    budget = 12000
    for i in range(48):
        for values in queues.values():
            if i >= len(values) or len(kept) >= 48:
                continue
            e = values[i]
            size = len(e["before"]) + len(e["after"]) + len(e["path"]) + 120
            if size > budget:
                continue
            kept.append(e)
            budget -= size
        if len(kept) >= 48 or budget < 130:
            break
    return {
        "comparisons": kept,
        "not_shown": len(choices) - len(kept),
        "isolated_checks": selected(tools)[:32],
    }


def targeted(
    files,
    head_sha,
    prior,
    model,
    *,
    sources=None,
    ci=None,
    contracts=None,
    standards=None,
    limit=48000,
    native=None,
    stats=None,
):
    paired, tools = evidence(files, sources, native)
    options = {
        "sources": sources,
        "ci": ci,
        "contracts": contracts,
        "standards": standards,
        "limit": limit,
    }
    extra = []
    count = shown = 0
    for payload, allowed in plan(files, head_sha, **options):
        loc = {(a["path"], a["line"]) for a in allowed}
        previous = [c for c in prior if (c["path"], c["line"]) in loc]
        bundle = select_evidence(paired, tools, allowed)
        shown += len(bundle["comparisons"])
        payload.update(
            stage="omissions",
            previous=previous,
            review_scope="behavior_followup",
            behavior_evidence=bundle,
        )
        count += 1
        reply = validate_comments(model(payload), allowed)
        extra.extend(c for c in reply if c not in prior)
    if stats is not None:
        stats.update(
            comparisons=len(paired), shown=shown, native=len(tools), chunks=count
        )
    return validate_comments({"comments": extra}, get_allowed_positions(files))


def enhanced_review(
    files,
    head_sha,
    model,
    *,
    followup=False,
    enabled=True,
    exhaustive=False,
    trace=None,
    **options,
):
    """Ordinary V4 model calls plus local inference and optional counterexample pass."""
    if exhaustive:
        options["include_advisory"] = True
        enabled = True
    previous = review(files, head_sha, model, **options)
    if not enabled and not followup:
        return previous
    source = options.get("sources") or {}
    additions = detect(files, source, options.get("standards")) if enabled else []
    result, _ = strengthen(previous, additions)
    if enabled:
        result, _ = augment(
            files, result, sources=source, standards=options.get("standards")
        )
        result, _ = extend_review(
            files,
            result,
            sources=source,
            standards=options.get("standards"),
            include_advice=bool(options.get("include_advisory")),
        )
        result, _ = inspect_changes(
            files,
            result,
            sources=source,
            standards=options.get("standards"),
            include_advice=bool(options.get("include_advisory")),
        )
        result, extra_events = additional(
            files,
            result,
            sources=source,
            standards=options.get("standards"),
            include_advice=bool(options.get("include_advisory")),
        )
        if trace is not None:
            trace.extend(extra_events)
    if exhaustive:
        result, _ = deep_review(
            files,
            result,
            sources=source,
            standards=options.get("standards"),
            swiftlint=options.get("swiftlint"),
        )
    if followup:
        selected = {
            k: options[k]
            for k in ("sources", "ci", "contracts", "standards", "limit")
            if k in options
        }
        result += targeted(files, head_sha, result, model, **selected)
    return validate_comments({"comments": result}, get_allowed_positions(files))
