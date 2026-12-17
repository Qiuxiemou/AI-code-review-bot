"""Apply V7 checks after V6, filtering duplicates and separating touched-file advice."""

import re
from pathlib import PurePosixPath

from .change_semantics import (
    JS_EXT,
    ci_notes,
    js_changes,
    moved_fields,
    other_changes,
    swift_changes,
    ts_implementations,
)
from .context_checks import eligible
from .diff_parser import added_lines, get_allowed_positions
from .language_checks import field, start, walk
from .validator import validate_comments


def conventions(u, f):
    if u.path.endswith(JS_EXT) and "web3" in u.rules:
        last = len(u.text.split("\n"))
        if (
            u.old
            and not u.text.endswith("\n")
            and last in u.edits
            and re.search(r"(?m)^\+[^\n]*\n\\ No newline at end of file", f["patch"])
            and not re.search(r"(?m)^-[^\n]*\n\\ No newline at end of file", f["patch"])
        ):
            yield (
                "web.eof",
                last,
                "格式",
                "本次改动去掉了文件末尾的换行符。请恢复一个 LF，避免下次格式化再次改动末行。",
            )
    if "web1" in u.rules and u.path.endswith(".ts") and u.old:
        for node in walk(u.tree):
            if (
                node.type != "class_declaration"
                or node.parent.type != "export_statement"
            ):
                continue
            if (
                start(node) in u.edits
            ):  # Already covered by the ordinary class declaration check.
                continue
            name = field(node)
            if not name.endswith(("Service", "Repository")) and not re.search(
                r"\.service\.ts$", u.path
            ):
                continue
            dest = (
                "Prisma"
                if name.endswith("Repository") and not name.startswith("Prisma")
                else ""
            ) + name
            if PurePosixPath(u.path).name == dest + ".ts":
                continue
            if not re.search(r"\bclass\s+" + re.escape(name) + r"\b", u.old):
                continue
            n = next(
                (
                    line
                    for line in u.edits
                    if start(node) <= line <= node.end_point.row + 1
                    and u.edits[line].strip()
                ),
                None,
            )
            if n:
                yield (
                    "policy.class_file",
                    n,
                    "格式",
                    f"本次修改的 {name} 沿用了已有的文件名 {PurePosixPath(u.path).name}。按仓库规范，类名和文件名应匹配，仓储还需要 Prisma 前缀。建议另行统一为 {dest}.ts 并更新引用。",
                )


def candidates(files, sources, standards):
    origins = moved_fields(files)
    units = eligible(files, sources, standards)
    yield from ts_implementations(units)
    for f in files:
        path = f["filename"]
        if path.endswith((".yaml", ".yml")):
            for issue in ci_notes(f):
                yield path, issue
        u = units.get(path)
        if not u:
            continue
        if path.endswith(JS_EXT):
            for issue in js_changes(u, f, origins):
                yield path, issue
        if path.endswith(".swift"):
            for issue in swift_changes(u):
                yield path, issue
        for issue in other_changes(u):
            yield path, issue
        for issue in conventions(u, f):
            yield path, issue


def redundant(path, rule, n, body, existing):
    for prior in existing:
        if prior["path"] != path:
            continue
        msg = prior["body"]
        if msg.startswith(body):
            return True
        if (
            rule == "js.unused_local"
            and n == prior["line"]
            and re.search(r"未使用|没有.{0,6}(引用|读)|未被|[Uu]nused|未参与", msg)
        ):
            return True
        if rule == "di.per_call" and ("容器" in msg or "createContainer" in msg):
            return True
        if rule == "policy.class_file" and re.search(
            r"Prisma<Entity>|文件名和导出类", msg
        ):
            return True
        if rule == "radix" and "parseInt" in msg and n == prior["line"]:
            return True
    return False


def extend_review(files, prior, *, sources=None, standards=None, include_advice=False):
    allowed = get_allowed_positions(files)
    keys = {(p["path"], p["line"]) for p in allowed}
    edits = {(p, n): s for p, n, s in added_lines(files)}
    results = list(prior)
    log = []
    seen = {}
    for path, (rule, n, kind, msg) in candidates(files, sources, standards):
        advice = rule.startswith("policy.")
        if (advice and not include_advice) or (path, n) not in keys:
            continue
        body = "【" + kind + "】" + msg
        if redundant(path, rule, n, body, prior):
            continue
        key = (path, rule, body)
        if key in seen:
            seen[key]["related"].append(n)
            continue
        c = {"path": path, "line": n, "body": body, "side": "RIGHT"}
        item = {"comment": c, "rule": rule, "advice": advice, "related": []}
        if rule == "swift.wait_order":
            conflicts = [
                x
                for x in results
                if x["path"] == path
                and 0 < n - x["line"] <= 5
                # Only withdraw a previous diagnosis about the same named callback.
                and any(
                    name in x["body"]
                    for name in re.findall(
                        r"\b(\w*(?:Handler|Callback|Completion)|completion|callback)\b",
                        edits.get((path, x["line"]), ""),
                    )
                )
                and re.search(r"(取消了|删除了|移除了).{0,32}等待", x["body"])
            ]
            if len(conflicts) == 1:
                item["replaces"] = conflicts[0]
                results.remove(conflicts[0])
        seen[key] = item
        log.append(item)
        results.append(c)
    for x in log:
        if x["related"]:
            x["comment"]["body"] += (
                " 同文件另见第 " + "、".join(map(str, x["related"][:5])) + " 行。"
            )
    return validate_comments({"comments": results}, allowed), log
