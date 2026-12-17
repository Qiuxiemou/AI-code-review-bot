"""Verified same-file checks for divergent code paths and initialization order."""

import re
from collections import defaultdict

from .language_checks import field, start, val, walk


def swift(u):
    lines = u.text.splitlines()
    for n, line in u.edits.items():
        # Time elapsed since an assignment to Date() is effectively zero.
        guard = re.search(
            r"guard (\w+) <= 0 \|\| (\w+)\.timeIntervalSinceNow < -\1 else \{ return \}",
            line,
        )
        if guard and n > 1:
            stamp = guard[2] + " = Date()"
            if lines[n - 2].strip() == stamp and (
                not u.old
                or line.strip() not in u.old
                or u.old.find(line.strip()) < u.old.rfind(stamp)
            ):
                yield (
                    "swift.elapsed",
                    n,
                    "功能",
                    f"前一行刚把 {guard[2]} 设为当前时间，时间差几乎为零。{guard[1]} 为正时连续调用都会重置计时，回调很可能永远不执行。请先判断上次时间，在允许执行后再更新时间戳。",
                )
        if "ios11" in u.rules and (m := re.fullmatch(r"\s*let (\w+): (\w+)\s*", line)):
            name, typ = m.groups()
            # Only injected dependencies of a value type, not general stored properties.
            if re.search(
                r"\bstruct\s+\w+\s*\{\s*$", "\n".join(lines[max(0, n - 5) : n - 1])
            ) and re.search(
                r"\binit\(\s*"
                + name
                + ": "
                + typ
                + r"\s*=\s*\w+\(\)\)\s*\{\s*self\."
                + name
                + r"\s*=\s*"
                + name
                + r"\b",
                "\n".join(lines[n : n + 6]),
            ):
                yield (
                    "opt.swift_dependency",
                    n,
                    "格式",
                    f"注入的依赖 {name} 未声明访问级别，默认会暴露给整个模块。如仅供本类型使用，建议改为 private let 并保留初始化器注入。",
                )
        if (
            "ios11" in u.rules
            and re.match(r"^\s*typealias \w+\s*=\s*@\w+\s*\(", line)
            and not re.search(
                r"\bprotocol \w+\s*\{[^}]*$", "\n".join(lines[max(0, n - 60) : n - 1])
            )
        ):
            yield (
                "swift.alias_visibility",
                n,
                "格式",
                "新增或修改的闭包类型别名未显式标明访问级别。请按模块边界选择 internal 或更窄的可见性。",
            )
    if "setUp" not in u.text and "tearDown" not in u.text:
        return
    for t in walk(u.tree):
        if (
            t.type != "function_declaration"
            or field(t) not in ("setUp", "tearDown")
            or not u.touched(t)
        ):
            continue
        first = start(t)
        code = val(t)
        if field(t) == "tearDown":
            if "super.tearDown()" not in code:
                continue
            for n in range(first, t.end_point.row + 2):
                text = u.edits.get(n, "").strip()
                m = re.fullmatch(
                    r"(\w+(?:Mock|Container|Registry))\(\)\.reset\(\)", text
                )
                if not m or "super.tearDown()" in "\n".join(lines[first - 1 : n - 1]):
                    continue
                tail = lines[n : t.end_point.row]
                cleared = [
                    q[1] for s in tail if (q := re.match(r"\s*(\w+) = nil\s*$", s))
                ]
                if len(cleared) >= 2:
                    yield (
                        "swift.reset_order",
                        n,
                        "功能",
                        f"在释放 {cleared[0]}、{cleared[1]} 等测试对象之前重置了 {m[1]}。如果析构逻辑访问该容器，会读到已清空的依赖。请先释放对象，再重置共享状态，并验证清理顺序。",
                    )
        else:
            for n in range(first, t.end_point.row + 2):
                call = u.edits.get(n, "").strip()
                if not re.fullmatch(r"setUp\w+Variables\(\)", call) or n < 2:
                    continue
                previous = lines[n - 2].strip()
                if not re.fullmatch(r"setUp\w+\(\)", previous):
                    continue
                if not re.search(re.escape(call) + r"\s+" + re.escape(previous), u.old):
                    continue
                if call not in "\n".join(
                    s for s in lines if s.strip().startswith("//")
                ):
                    continue
                body = re.findall(
                    "func " + re.escape(previous) + r"\s*\{([^{}]*)\}", u.text
                )
                names = re.findall(r"\bvar\s+(\w+)\s*:\s*\w+!", u.text)
                reads = [
                    v
                    for v in names
                    if any(re.search(r"\b" + v + r"\b", b) for b in body)
                ]
                if reads:
                    yield (
                        "swift.init_order",
                        n,
                        "功能",
                        f"{previous} 使用隐式解包的 {reads[0]}，本次却把负责初始化的 {call} 移到了它后面。首次启动测试时可能解包 nil。请先设置变量，再组装启动参数。",
                    )


def javascript(u):
    if u.tree.has_error:
        return
    nodes = list(walk(u.tree))
    versions = defaultdict(list)
    for node in nodes:
        n = start(node)
        if node.type == "variable_declarator" and field(node).lower().endswith("url"):
            expr = node.child_by_field_name("value")
            if not expr:
                continue
            left = ""
            if expr.type == "binary_expression" and field(expr, "operator") in (
                "||",
                "??",
            ):
                left = field(expr, "left")
                expr = expr.child_by_field_name("right")
            if (
                not expr
                or expr.type != "template_string"
                or not re.match(r"\x60https?://", val(expr))
                or "$" not in val(expr)
            ):
                continue
            versions[field(node), val(expr)].append((n, left))
        if n not in u.edits:
            continue
        if (
            node.type == "call_expression"
            and field(node, "function").endswith(".sign")
            and "jsonwebtoken" in u.text
        ):
            args = node.child_by_field_name("arguments")
            if not args or args.named_child_count != 2:
                continue
            prefix = val(node)[:-1]
            if (
                re.search(
                    re.escape(prefix) + r",\s*\{\s*noTimestamp:\s*true\s*,?\s*\}\s*\)",
                    u.old,
                )
                and "noTimestamp" not in u.text
            ):
                yield (
                    "js.timestamp_option",
                    n,
                    "功能",
                    "移除了 jsonwebtoken 的 noTimestamp 选项，对象载荷现在默认包含 iat。即使业务字段没变，跨秒重新签发的内容也会变化。请确认下游对时间声明的约定，并测试缓存与重新签发。",
                )
        if node.type == "ternary_expression" and re.fullmatch(
            r"is\w+Empty", field(node, "condition")
        ):
            condition = field(node, "condition")
            cleared = re.fullmatch(
                r"\{\s*\.\.\.(\w+)\s*,\s*(\w+):\s*undefined\s*,?\s*\}",
                field(node, "consequence"),
            )
            if not cleared or field(node, "alternative") != cleared[1]:
                continue
            lines = u.text.splitlines()
            note = " ".join(
                s.strip()
                for s in lines[max(0, n - 4) : n - 1]
                if s.strip().startswith("//")
            )
            named = re.search(
                r"\bif the (?:input )?type is (\w+) and\b", note, re.IGNORECASE
            )
            if (
                named
                and cleared[2] in note
                and re.search(r"\btype\s*===\s*\w+\." + named[1] + r"\b", u.text)
            ):
                yield (
                    "js.clear_condition",
                    n,
                    "功能",
                    f"注释要求仅在 {named[1]} 类型且内容为空时清除 {cleared[2]}，但三元表达式只检查 {condition}。其他类型也可能把已有字段改成 undefined。请补上类型条件并覆盖切换类型后保存的场景。",
                )
        if (
            node.type == "method_definition"
            and field(node).startswith("get")
            and "Object.keys(" in val(node)
        ):
            m = re.search(
                r"Object\.keys\((\w+)\)\.flatMap\(\s*\((\w+)\)\s*=>\s*\1\[", val(node)
            )
            if not m:
                continue
            entries = re.search(
                r"\bconst " + m[1] + r"(?:\s*:[^{=]+)?\s*=\s*\{([^}]+)\}", u.text
            )
            fn = "get" + m[2].capitalize() + "s"
            allowed = next(
                (t for t in nodes if t.type == "method_definition" and field(t) == fn),
                None,
            )
            if (
                entries
                and allowed
                and (arr := re.search(r"=\s*\[([^\]]+)\]", val(allowed)))
            ):
                keys = re.findall(r"(?m)^\s*(\w+):\s*\[", entries[1])
                missing = [
                    k
                    for k in keys
                    if not re.search(r"""["']""" + k + r"""["']""", arr[1])
                ]
                if missing and re.search(
                    r"\b" + missing[0] + r":\s*\[\s*\]", entries[1]
                ):
                    yield (
                        "opt.js.provider_set",
                        n,
                        "功能",
                        f"遍历 {m[1]} 的全部键会纳入 {fn}() 没有启用的 {missing[0]}。当前空数组不会改变结果，但以后填入配置就会影响筛选。建议从启用列表生成结果并测试未启用项。",
                    )
    for (name, template), variants in versions.items():
        alternatives = {
            left for _, left in variants if re.fullmatch(r"\w+\." + name, left)
        }
        if len(alternatives) != 1:
            continue
        source = next(iter(alternatives))
        for n, left in variants:
            if left or n not in u.edits:
                continue
            after = "\n".join(u.text.splitlines()[n - 1 : n + 11])
            if re.search(r"\.writeText\(\s*" + name + r"\s*\)", after) and re.search(
                r"\bwindow.open\(\s*" + name + r"\b", u.text
            ):
                yield (
                    "js.url_divergence",
                    n,
                    "功能",
                    f"预览会优先使用 {source}，但复制链接时只使用同一套回退模板。服务端返回自定义域名时，复制的地址就与打开的不同。请共用链接生成函数，覆盖有无服务端链接两种情况。",
                )
    # Detect a common close handler being bypassed after a refactor.
    if "handleClose();" in u.old:
        for node in nodes:
            if node.type != "if_statement" or not u.touched(node):
                continue
            other = field(node, "alternative")
            branch = node.child_by_field_name("consequence")
            if not branch or "setOpen(false);" not in other or "handleClose" in other:
                continue
            if not re.search(r"setOpen\(false\);\s*handleClose\(\);", u.old):
                continue
            m = re.search(
                r'const handleClose\s*=\s*\(\)\s*=>\s*\{\s*setOpen\(false\);\s*(set\w+)\([\'"]{2}\);',
                u.text,
            )
            if not m or "onChange(" not in other:
                continue
            n = next(
                (
                    n
                    for n, line in u.edits.items()
                    if start(branch) <= n <= branch.end_point.row + 1
                    and line.strip() == "handleClose();"
                ),
                None,
            )
            if n:
                yield (
                    "js.bypass_close",
                    n,
                    "功能",
                    f"这个分支用 handleClose() 关闭弹层，但旁边的单选分支移除了相同调用，只执行 setOpen(false)，不会再触发 {m[1]} 清空输入。请统一关闭路径，并测试重新打开后搜索词是否被清空。",
                )
    if "web3" in u.rules and "typeof " in u.text:
        quotes = [
            t
            for t in nodes
            if t.type == "string"
            and start(t) in u.edits
            and t.parent.type != "literal_type"
        ]
        comparisons = [
            t
            for t in quotes
            if val(t).startswith("'")
            and t.parent.type == "binary_expression"
            and field(t.parent, "left").startswith("typeof ")
        ]
        if (
            len(comparisons) >= 2
            and len(quotes) >= 4
            and all(val(t).startswith("'") for t in quotes)
        ):
            yield (
                "opt.js.quotes",
                start(comparisons[0]),
                "格式",
                "本文件多处 typeof 比较及错误消息统一使用了单引号。请用仓库的 Biome 配置核对普通字符串的引号风格，与同目录代码保持一致。",
            )


def csharp(u):
    if "test" in u.path.lower():
        for t in walk(u.tree):
            if t.type != "method_declaration" or not u.touched(t):
                continue
            body = t.child_by_field_name("body")
            if not body or not re.search(
                r"\[\s*\w*(?:Theory|Fact)\b", val(t).split("{", 1)[0]
            ):
                continue
            intro = val(t).split("{", 1)[0]
            added = [
                n
                for n, s in u.edits.items()
                if start(t) <= n <= t.end_point.row + 1 and s.strip()
            ]
            if not added:
                continue
            name = t.child_by_field_name("name")
            anchor = start(name) if name and start(name) in added else added[0]
            if (
                "cs8" in u.rules
                and field(t, "returns") == "Task"
                and not field(t).endswith("Async")
                and any("QuarantinedTest" in u.edits[n] for n in added)
                and "override " not in intro
            ):
                yield (
                    "opt.cs_names",
                    anchor,
                    "格式",
                    "此次调整的异步测试原有名称未以 Async 结尾。按项目对 Task 方法的命名要求，建议同步修改测试名和相关筛选配置。",
                )
            if not (
                "cs6" in u.rules
                and ("Browser." in val(body) or "QuarantinedTest" in intro)
            ):
                continue
            comments = [val(c) for c in walk(body) if c.type == "comment"]
            if any(re.search(r"//\s*(Arrange|Act|Assert)\b", s) for s in comments):
                continue
            if not re.search(r"Assert\.|Browser\.(?:Equal|True|False)\(", val(body)):
                continue
            yield (
                "opt.cs_segments",
                anchor,
                "注释",
                "本次涉及的测试包含准备与断言步骤，缺少项目要求的 Arrange、Act、Assert 分段注释。请在各阶段开头标明职责，必要时合并后两段。",
            )
    cache_names = re.findall(
        r"\bstatic readonly (?:Concurrent)?Dictionary<[^;=]+>\s+(\w+Cache)\s*=", u.text
    )
    if len(cache_names) < 2 or "OnDeltaApplied" not in u.text:
        return
    for node in walk(u.tree):
        if (
            node.type != "method_declaration"
            or not u.touched(node)
            or not field(node).startswith("Clear")
        ):
            continue
        if not re.search(r"OnDeltaApplied\s*\+=\s*" + field(node) + r"\s*;", u.text):
            continue
        cleared = [k for k in cache_names if k + ".Clear()" in val(node)]
        forgotten = [k for k in cache_names if k not in cleared]
        if not cleared or len(forgotten) != 1:
            continue
        name = forgotten[0]
        msg = (
            "这份字典尚未用于读取，可直接去掉。若接入缓存，请同步失效。"
            if u.text.count(name) == 1
            else "请一起清空，避免继续返回更新前的值。"
        )
        n = next(
            (
                n
                for n, s in u.edits.items()
                if start(node) <= n <= node.end_point.row + 1
                and cleared[0] + ".Clear()" in s
            ),
            None,
        )
        if n:
            yield (
                "opt.cs_invalidation" if u.text.count(name) == 1 else "cs.invalidation",
                n,
                "功能",
                f"热重载时仅清理了 {cleared[0]}，没有处理同一类型中声明的 {name}。"
                + msg,
            )
