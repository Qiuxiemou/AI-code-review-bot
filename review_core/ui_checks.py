"""Review state transitions using verified code in the same component."""

import re

from .language_checks import field, start, val, walk


def parameters(u):
    # Ignore defaulted, destructured, rest or function-valued arguments. Suppress
    # even a possible reference (including shorthand properties and nested uses).
    for t in walk(u.tree):
        if t.type != "call_expression" or t.has_error:
            continue
        fn = t.child_by_field_name("function")
        args = t.child_by_field_name("arguments")
        if (
            fn is None
            or fn.type != "member_expression"
            or field(fn, "property")
            not in {
                "map",
                "filter",
                "forEach",
                "flatMap",
                "some",
                "every",
                "find",
                "findIndex",
            }
            or not args
        ):
            continue
        callback = next(iter(args.named_children), None)
        if not callback or callback.type != "arrow_function":
            continue
        params = callback.child_by_field_name("parameters")
        body = callback.child_by_field_name("body")
        if not params or len(params.named_children) != 2 or not body or body.has_error:
            continue
        last = params.named_children[-1]
        if last.type == "required_parameter" and not last.child_by_field_name("value"):
            last = last.child_by_field_name("pattern")
        if last is None or last.type != "identifier" or start(last) not in u.edits:
            continue
        name = val(last)
        if not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*", name) or re.search(
            r"(?<![\w$])" + name + r"(?![\w$])|\beval\b", val(body)
        ):
            continue
        yield (
            "js.index_parameter",
            start(last),
            "格式",
            f"{field(fn, 'property')} 回调声明了第二个参数 {name}，函数体没有读取它。若无需索引，请移除这个尾参数。",
        )


def closures(u):
    # Require the same state setter, a common reset and a second stateful value
    # passed as a prop to the child with the shorter close callback.
    if "onOpenChange" not in u.text or "onClose" not in u.text:
        return
    template = re.compile(
        r"onOpenChange=\{\((\w+)\)\s*=>\s*\{\s*(set\w+)\(\1\);\s*if\s*\(!\1\)\s*\{\s*(set\w+)\(null\);\s*(set\w+)\(\[\]\);\s*\}\s*\}\}"
    )
    for match in template.finditer(u.text):
        _, setter, clear, reset = match.groups()
        value = reset[3].lower() + reset[4:]
        area = u.text[match.end() : match.end() + 6000]
        short = re.compile(
            r"onClose=\{\(\)\s*=>\s*\{\s*"
            + setter
            + r"\(false\);\s*"
            + clear
            + r"\(null\);\s*\}\}"
        )
        for other in short.finditer(area):
            parent = area[max(0, other.start() - 1200) : other.start()]
            if not re.search(r"=\{" + value + r"\b", parent) or reset + "(" in parent:
                continue
            n = u.text.count("\n", 0, match.end() + other.start()) + 1
            if n in u.edits:
                yield (
                    "js.close_reset",
                    n,
                    "功能",
                    f"外层关闭分支会执行 {reset}([])，这里直接调用 {setter}(false) 只重置了另外一个字段。受控组件可能不会再触发 onOpenChange，临时值 {value} 会留到下次打开。请复用同一个关闭函数。",
                )


def react(u):
    if re.search(
        r"\.(?:map|filter|forEach|flatMap|some|every|find|findIndex)\b", u.text
    ):
        yield from parameters(u)
    yield from closures(u)
    lines = u.text.split("\n")
    for n, s in u.edits.items():
        row = s.strip()
        if not row or row.startswith(("//", "*", "/*")):
            continue
        lo = "\n".join(lines[max(0, n - 41) : n - 1])
        hi = "\n".join(lines[n : n + 32])
        if m := re.fullmatch(
            r"(onSubmit|submit)\(\{\s*(\w+):\s*\2\.trim\(\)\s*\}\);?", row
        ):
            prop = m[2]
            if re.search(
                r"const \[\s*" + prop + r",\s*\w+\s*\]\s*=\s*(React\.)?useState\(", lo
            ) and re.search(r"<input\b[^>]{0,900}\bvalue=\{" + prop + r"\}", hi):
                yield (
                    "opt.js.submit_trim",
                    n,
                    "功能",
                    f"输入框一直显示原始的 {prop}，仅提交时去掉两端空格。粘贴带空格的值后，用户看到的内容与提交值不同。请确认表单校验、显示和提交是否应使用同一个规范化值。",
                )
        if m := re.fullmatch(
            r"const (\w+)\s*=\s*(\w+)\.(\w+)(?:\?\.|\.)trim\(\);?", row
        ):
            if m[3].lower() in {
                "description",
                "note",
                "notes",
                "body",
                "content",
            } and re.search(
                r"\b"
                + m[3]
                + r":\s*"
                + m[1]
                + r"""\s*===?\s*["']{2}\s*\?\s*null\s*:\s*"""
                + m[1]
                + r"\b",
                hi,
            ):
                yield (
                    "opt.js.free_text",
                    n,
                    "功能",
                    f"这里用 trim() 的结果覆盖自由文本 {m[3]}，保存时也会删除非空内容两端的缩进和换行。若只需把空白输入转成 null，请仅用 trim() 判空，非空时保留原文。",
                )
        if (
            ".catch(" in row
            and re.search(
                r"\blazy\(\s*\(\)\s*=>\s*import\([^)]+\)\.then\(",
                (lo + " " + row.split(".catch(", 1)[0])[-450:],
            )
            and re.search(
                r"\.catch\(\s*\(\)\s*=>\s*\{\s*return\s*\{\s*default:\s*\(\)\s*=>\s*null\s*\}\s*;?\s*\}",
                row + "\n" + hi[:230],
            )
        ):
            yield (
                "opt.js.lazy_catch",
                n,
                "功能",
                "动态模块加载失败时，catch 丢弃异常并返回空组件，调用方会把失败当作成功，错误边界也收不到原因。建议保留降级界面，同时用项目日志记录加载失败。",
            )
        if m := re.fullmatch(r"(on\w*Open\w*|set\w*Open)\(false\);?", row):
            next_cb = re.match(r"\s*(on[A-Z]\w+)\((\w+)\.(\w+)\);?", hi)
            if (
                next_cb
                and re.search(
                    r"\bonSuccess:\s*\(" + next_cb[2] + r"\)\s*=>\s*\{[^{}]*$",
                    lo[-300:],
                )
                and re.search(r"\b" + next_cb[1] + r"\s*:\s*\(", u.text)
            ):
                yield (
                    "opt.js.notify_first",
                    n,
                    "功能",
                    f"成功回调先执行 {m[1]}(false)，再用 {next_cb[1]} 传回结果。若父层关闭时清空当前目标，回调会拿不到原来的选择。请验证关闭会同步重置的情况，必要时先传回结果。",
                )
        # Limit width warnings to independently breakable collection pipelines.
        if (
            "web3" in u.rules
            and len(s) > 110
            and re.fullmatch(r"[\w.]+\s*=\s*[\w.]+\.(?:map|filter|flatMap)\(", row)
        ):
            yield (
                "web.chain_width",
                n,
                "格式",
                f"这一行有 {len(s)} 个字符，超过项目的 110 列限制。请在赋值符号后换行，或先给右侧集合取一个局部变量名。",
            )

        if re.fullmatch(r"""set\w*Search\w*\(["']{2}\);?""", row):
            if (
                re.search(r"set\w*Open\(false\);?\s*$", lo)
                and re.match(r"\s*onClose\??\.?\(\)", hi)
                and re.search(r"\b(?:PopoverContent|DialogContent)\b", u.text)
                and re.search(r"animate-out|fade-out|zoom-out|duration-\d+", u.text)
            ):
                yield (
                    "opt.js.exit_transition",
                    n,
                    "功能",
                    "关闭弹层的同一次更新还同步清空了搜索值。若退出动画期间内容仍挂载，用户可能短暂看到未过滤的列表。请验证关闭动画，必要时在动画结束或下次打开时清空。",
                )
        # A direct helper whose entire body strips a mandatory literal prefix.
        # Never interpret or execute a regular expression from a reviewed file.
        if m := re.search(r"""\bthis\.(\w+)\(["']([a-zA-Z0-9_-]+)["']\)""", row):
            helper = re.search(
                r"\bprivate "
                + m[1]
                + r"""\((\w+):\s*string\):\s*string\s*\{\s*return \1\.replace\(/\\([+@#.-])\[[a-zA-Z0-9-]+\]\{\d+\}/g?,\s*["']{2}\);?\s*\}""",
                u.text,
            )
            if helper and helper[2] not in m[2]:
                yield (
                    "opt.js.literal_filter",
                    n,
                    "格式",
                    f"固定值 {m[2]} 不含 {helper[2]}，而 {m[1]} 只删除以该符号开头的匹配段。此调用不会改变输出，可直接使用固定值，避免让读者误以为它还需要额外转换。",
                )
