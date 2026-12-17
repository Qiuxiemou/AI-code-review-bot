"""Compare related statements without loading the reviewed project's plugins or code."""

import json
import re
from collections import defaultdict
from pathlib import PurePosixPath

from .behavior_checks import csharp, javascript, swift
from .change_semantics import JS_EXT
from .context_checks import eligible
from .diff_parser import added_lines, get_allowed_positions
from .evidence import changes
from .language_checks import field, start, walk
from .python_review import constructor_defaults, inspect_python
from .standards import approved
from .validator import validate_comments


def translations(files):
    entries = defaultdict(list)
    for f in files:
        p = PurePosixPath(f["filename"])
        if p.suffix != ".json" or "locales" not in p.parts:
            continue
        for _, n, line in added_lines([f]):
            if not line.strip().startswith('"'):
                continue
            try:
                obj = json.loads("{" + line.strip().removesuffix(",") + "}")
            except (ValueError, RecursionError):
                continue
            if len(obj) != 1:
                continue
            key, value = next(iter(obj.items()))
            if (
                isinstance(value, str)
                and re.fullmatch(r"[A-Z][a-z]+(?: [a-z]+){0,2}", key)
                and len(value) <= 24
            ):
                entries[p.parent, key].append((p, n, value))
    for (_, key), values in entries.items():
        if (
            len({path for path, _, _ in values}) < 2
            or len({s for _, _, s in values}) < 2
        ):
            continue
        for p, n, s in values:
            other = next(((q, y) for q, _, y in values if q != p and y != s), None)
            if other and str(p) > str(other[0]):
                yield (
                    str(p),
                    (
                        "opt.translation",
                        n,
                        "注释",
                        f"同一语言下，{key} 在 {other[0].name} 译作“{other[1]}”，这里译作“{s}”。请确认是否指同一字段，语义相同时统一译法。",
                    ),
                )
                break


def c_checks(u, f, units, files):
    # Require a direct replacement of a client error reply with a deallocation.
    for block in changes(f):
        for _, s in block.old:
            m = re.fullmatch(r"\s*(addReplyError\w*)\((\w+),\s*(\w+)\);\s*", s)
            if not m:
                continue
            for n, new in block.new:
                if not re.fullmatch(r"\s*\w*free\(" + m[3] + r"\);\s*", new):
                    continue
                after = u.text.splitlines()[n : n + 4]
                if any("return NULL;" in ln for ln in after) and not any(
                    "addReply" in ln for ln in after
                ):
                    yield (
                        "c.error_reply",
                        n,
                        "功能",
                        f"原来的 {m[1]} 会把错误发给客户端。现在只释放 {m[3]} 后返回 NULL，若上层依赖此处回复，调用方会等不到错误。请保证失败路径只回复一次，并按回复函数的约定处理所有权。",
                    )
    if "c7" not in u.rules:
        return
    for t in walk(u.tree):
        if t.type != "function_definition" or start(t) not in u.edits:
            continue
        name = field(t, "declarator").split("(")[0].strip()
        if (
            not re.fullmatch(r"[a-z]\w{4,}", name)
            or re.search(r"\b(static|extern|inline)\b", u.edits[start(t)])
            or name in u.old
        ):
            continue
        rx = re.compile(r"\b" + name + r"\b")
        if not any(
            z.type == "call_expression"
            and field(z, "function") == name
            and start(z) > t.end_point.row + 1
            for z in walk(u.tree)
        ):
            continue
        if any(
            rx.search(units[p].text if p in units else (g.get("patch") or ""))
            for g in files
            if (p := g["filename"]) != u.path
            and p.endswith((".c", ".h", ".cpp", ".hpp"))
        ):
            continue
        yield (
            "opt.c_linkage",
            start(t),
            "格式",
            f"新增函数 {name} 在本文件内使用，所提供的其他源文件与头文件未发现引用或声明。请核对全仓调用方，若仅供本文件使用请按项目规范加 static，避免导出不必要的符号。",
        )


def rust(u):
    lines = u.text.splitlines()
    for n, line in u.edits.items():
        if m := re.search(r"\bif\s+([\w.]+\.auto_increment_\w+)\s*\{", line):
            scope = "\n".join(lines[max(0, n - 20) : n - 1]).rsplit("fn ", 1)[-1]
            after = "\n".join(lines[n : n + 45])
            if (
                re.search(r"\bdev:\s*bool\b", scope)
                and re.search(r"\bif dev\s*\{", after)
                and "saturating_add(1)" in after
                and not re.search(r"\bif\s+!?dev\b", scope)
            ):
                yield (
                    "opt.rust_dev",
                    n,
                    "功能",
                    f"{m[1]} 分支没有检查 dev，开发构建也会执行版本自增。下方的 dev 条件只影响另一分支。若仅发布时应递增，请在进入自增分支前检查构建模式。",
                )
        if not re.search(r"\.lock\(\)\.unwrap\(\)\.as_ref\(\)\.unwrap\(\)", line):
            continue
        fn = next(
            (
                t
                for t in walk(u.tree)
                if t.type == "function_item" and start(t) <= n <= t.end_point.row + 1
            ),
            None,
        )
        if fn and "Result<" in field(fn, "return_type"):
            yield (
                "rust.lock_chain",
                n,
                "功能",
                "这里连续解包锁结果与内部选项，锁被污染或状态尚未初始化时会直接 panic。当前函数返回 Result，请分别转换锁错误与空值，再用 ? 传播。",
            )


def extras(u):
    if u.path.endswith(".swift") and "DispatchQueue.main.async" in u.text:
        for n, s in u.edits.items():
            if s.strip() != "return nil":
                continue
            block = "\n".join(u.text.splitlines()[max(0, n - 14) : n])
            m = re.search(
                r"func (\w+)<(\w+)>\(.*?\(\) -> \2\) -> \2\?\s*\{[^{}]*if Thread.isMainThread[\s\S]*?return (\w+)\(\)[\s\S]*?DispatchQueue\.main\.async\s*\{\s*_ = \3\(\)\s*\}\s*return nil",
                block,
            )
            if m:
                yield (
                    "opt.swift_result",
                    n,
                    "功能",
                    f"{m[1]} 在主线程返回闭包的结果，在后台线程却提交异步任务后立即返回 nil 并丢弃结果。若调用方需要该结果，请提供可等待的版本，或明确约定后台调用只调度、不返回值。",
                )
    if u.path.endswith((".tsx", ".jsx")):
        for n, s in u.edits.items():
            if not re.search(r'\btype=["\']number["\']', s):
                continue
            before = "\n".join(u.text.splitlines()[max(n - 13, 0) : n])
            after = "\n".join(u.text.splitlines()[n - 1 : n + 10])
            m = re.search(r'\bname=["\'](\w*(?:Limit|Count|Capacity))["\']', before)
            if (
                m
                and "<Input" in before
                and "Number(" in after
                and "min=" not in before + after
                and "Math.max" not in after
                and "onChange=" in after
            ):
                yield (
                    "opt.js.minimum",
                    n,
                    "功能",
                    f"{m[1]} 输入框将非空输入直接转成数字，浏览器不会阻止负数。若下限为零，请增加 min={{0}} 并让表单校验与其一致，保留空值表示无限制的处理。",
                )


def candidates(files, sources, standards):
    units = eligible(files, sources, standards)
    if "js10" in approved(standards):
        yield from translations(files)
    known = constructor_defaults(units)
    for p, u in units.items():
        if not u.edits:
            continue
        if p.endswith(".py"):
            gen = inspect_python(u, known)
        elif p.endswith(".swift"):
            gen = swift(u)
        elif p.endswith(".cs"):
            gen = csharp(u)
        elif p.endswith(JS_EXT):
            gen = javascript(u)
        elif p.endswith(".c"):
            gen = c_checks(
                u, next(f for f in files if f["filename"] == p), units, files
            )
        elif p.endswith(".rs"):
            gen = rust(u)
        else:
            continue
        for item in gen:
            yield p, item
        for item in extras(u):
            yield p, item


OVERLAP = {
    "swift.reset_order": r"(?:释放|清理).*(?:重置|reset)|(?:重置|reset).*(?:释放|清理)",
    "swift.alias_visibility": r"访问级别|可见性",
    "opt.swift_dependency": r"访问级别|可见性|private let",
    "py.local_import": r"(?:未使用|移除|删除).{0,8}导入",
    "py.json_fallback": r"json\.loads.*(?:异常|Exception)",
    "opt.cs_segments": r"Arrange|Assert.*分段",
    "opt.cs_names": r"Async.*(?:后缀|结尾)",
    "py.nested_types": r"类型标注|返回类型",
    "rust.lock_chain": r"unwrap|panic",
    "opt.c_linkage": r"加上? static",
    "js.clear_condition": r"清除.*undefined",
    "opt.js.quotes": r"单引号|双引号",
}


def nearby(c, n):
    if abs(c["line"] - n) <= 2:
        return True
    # A prior grouped finding may already name the exact line under review.
    group = re.search(r"同文件另见第 ([0-9、]+) 行", c["body"])
    return bool(group and str(n) in group[1].split("、"))


def inspect_changes(
    files, prior, *, sources=None, standards=None, include_advice=False
):
    allowed = get_allowed_positions(files)
    keys = {(q["path"], q["line"]) for q in allowed}
    log = []
    seen = {}
    for p, (rule, n, kind, msg) in candidates(files, sources, standards):
        advice = rule.startswith("opt.")
        if (advice and not include_advice) or (p, n) not in keys:
            continue
        body = "【" + kind + "】" + msg
        if any(
            c["path"] == p
            and (
                c["body"].startswith(body)
                or (
                    nearby(c, n)
                    and rule in OVERLAP
                    and re.search(OVERLAP[rule], c["body"])
                )
            )
            for c in prior
        ):
            continue
        key = (p, rule, body)
        if key in seen:
            if n != seen[key]["comment"]["line"] and n not in seen[key]["related"]:
                seen[key]["related"].append(n)
            continue
        c = {"path": p, "line": n, "side": "RIGHT", "body": body}
        item = {"comment": c, "rule": rule, "advice": advice, "related": []}
        log.append(item)
        seen[key] = item
    for item in log:
        if item["related"]:
            item["comment"]["body"] += (
                " 同文件另见第 " + "、".join(map(str, item["related"][:5])) + " 行。"
            )
    return validate_comments(
        {"comments": [*prior, *(item["comment"] for item in log)]}, allowed
    ), log
