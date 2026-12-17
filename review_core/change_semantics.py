"""Checks requiring relationships between removed code, declarations and remaining uses."""

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from tree_sitter import Parser

from .evidence import changes
from .js_diagnostics import check as js_check
from .language_checks import field, language, start, val, walk

JS_EXT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")


def moved_fields(files):
    """Index whole deleted aliases only. Ambiguous origins are rejected."""
    out = defaultdict(list)
    for f in files:
        if not f["filename"].endswith((".ts", ".tsx")):
            continue
        for pair in changes(f):
            if not pair.old:
                continue
            src = "\n".join(s for _, s in pair.old)
            if "type " not in src:
                continue
            root = Parser(language(".ts")).parse(src.encode()).root_node
            for node in walk(root):
                if node.type != "type_alias_declaration" or node.has_error:
                    continue
                props = properties(node)
                if len(props) >= 2:
                    out[field(node)].append((f["filename"], props))
    return out


def properties(node):
    body = node.child_by_field_name("value")
    if not body or body.type != "object_type":
        return {}
    return {
        field(p): (re.sub(r"\s+", "", field(p, "type")).removeprefix(":"), start(p))
        for p in body.named_children
        if p.type == "property_signature"
    }


def moved_alias(u, node, old_defs):
    name = field(node)
    if len(old_defs.get(name, ())) != 1:
        return
    source, old = old_defs[name][0]
    if source == u.path or start(node) not in u.edits:
        return
    if not re.search(
        r"import\s+(?:type\s+)?\{[^}]*\b" + re.escape(name) + r"\b[^}]*\}\s+from", u.old
    ):
        return
    current = properties(node)
    if set(current) != set(old):
        return
    scalar = re.compile(r"(?:number|string|boolean)(?:\[\])?")
    for key, (new, n) in current.items():
        prior = old[key][0]
        if (
            n in u.edits
            and prior != new
            and scalar.fullmatch(new)
            and scalar.fullmatch(prior)
        ):
            yield (
                "ts.moved_field",
                n,
                "功能",
                f"{name}.{key} 在删除的 {source} 声明中是 {prior}，迁移后变成 {new}。原调用方传入的数据不再符合声明。请保留原类型或同时转换数据并验证调用方。",
            )


def removed_binding(u, patch, nodes, names):
    if not u.old or "import " not in u.old:
        return
    removed = "\n".join(s[1:] for s in patch.splitlines() if s.startswith("-"))
    for m in re.finditer(
        r"(?m)^\s*(?:const|let)\s+(\w+)\s*=\s*(use[A-Z]\w*)\s*\(", removed
    ):
        key, hook = m.groups()
        if not re.search(r"\b" + hook + r"\b", u.old) or not names[key]:
            continue
        if re.search(
            r"\b(?:const|let|var|import|class|function)\s+" + key + r"\b", u.text
        ):
            continue
        if any(
            t.type
            in (
                "formal_parameters",
                "object_pattern",
                "array_pattern",
                "import_clause",
                "catch_clause",
                "required_parameter",
                "optional_parameter",
            )
            and re.search(r"\b" + key + r"\b", val(t))
            for t in nodes
        ):
            continue
        use = next(
            (
                t
                for t in nodes
                if t.type == "member_expression" and field(t, "object") == key
            ),
            None,
        )
        if use is None:
            continue
        for pair in changes({"filename": u.path, "patch": patch}):
            if not any(re.search(r"\b" + hook + r"\b", line) for _, line in pair.old):
                continue
            anchor = next(
                (n for n, s in pair.new if s.lstrip().startswith("import ")), None
            )
            if anchor:
                yield (
                    "react.lost_binding",
                    anchor,
                    "功能",
                    f"移除了 {hook} 和局部变量 {key}，但第 {start(use)} 行仍引用 {val(use)[:65]}，该文件中已经没有对应声明。请恢复绑定或将所有使用点一起迁移。",
                )
                break


def js_changes(u, f, old_defs):
    root = u.tree
    if root.has_error:
        return
    # Suppress matching diagnostics present before this PR, even if reformatted.
    prev = Counter()
    if u.old:
        old = (
            Parser(language(PurePosixPath(u.path).suffix))
            .parse(u.old.encode())
            .root_node
        )
        lines = u.old.split("\n")
        prev = Counter((rule, lines[n - 1].strip()) for rule, n, _, _ in js_check(old))
    # Reserve unchanged occurrences before matching moved lines. For example,
    # adding a second copy of an existing parseInt call still needs a warning.
    diagnostics = list(js_check(root))
    current_lines = u.text.split("\n")
    for rule, n, _, _ in diagnostics:
        if n not in u.edits:
            key = rule, current_lines[n - 1].strip()
            if prev[key]:
                prev[key] -= 1
    for issue in diagnostics:
        rule, n, _, _ = issue
        if n in u.edits:
            # Guard idioms in numeric libraries deliberately reject NaN by self-comparison.
            if (
                rule == "no-self-compare"
                and re.search(r"(?i)\bNaN\b", u.text)
                and re.search(
                    r"\b(\w+)\s*[!=]=+?\s*null\s*(?:\|\||&&)\s*\(?\1\s*(?:!==|>=|<=|===)\s*\1\b",
                    u.edits[n],
                )
            ):
                continue
            key = rule, u.edits[n].strip()
            if prev[key]:
                prev[key] -= 1
            else:
                yield issue
    nodes = list(walk(root))
    names = Counter(
        val(t)
        for t in nodes
        if t.type in ("identifier", "shorthand_property_identifier", "type_identifier")
    )
    yield from removed_binding(u, f["patch"], nodes, names)
    src_lines = u.text.split("\n")
    for t in nodes:
        n = start(t)
        if t.type == "type_alias_declaration":
            yield from moved_alias(u, t, old_defs)
            last = t.end_point.row + 1
            if (
                "js19" in u.rules
                and last in u.edits
                and not val(t).rstrip().endswith(";")
            ):
                yield (
                    "ts.semicolon",
                    last,
                    "格式",
                    f"类型别名 {field(t)} 的末尾缺少项目要求的显式分号，请在声明后补齐。",
                )
        if n not in u.edits:
            continue
        if t.type == "variable_declarator":
            name = field(t)
            value = t.child_by_field_name("value")
            if (
                re.fullmatch(r"[a-zA-Z]\w*", name)
                and value
                and names[name] == 1
                and t.parent.type == "lexical_declaration"
                and t.parent.parent.type == "statement_block"
                and value.type
                in (
                    "ternary_expression",
                    "binary_expression",
                    "array",
                    "object",
                    "number",
                    "string",
                    "member_expression",
                    "template_string",
                )
                and name not in ("exports", "module", "require")
            ):
                yield (
                    "js.unused_local",
                    n,
                    "格式",
                    f"局部变量 {name} 在整个文件中只有这处声明，没有参与后续计算。请确认是否漏用了它，再移除不需要的计算，保留有副作用的表达式。",
                )
        if t.type == "pair" and field(t, "key") in (
            "oldStatus",
            "previousStatus",
            "priorStatus",
        ):
            rhs = field(t, "value")
            if re.fullmatch(r"\w+\.[A-Z][A-Z0-9_]+", rhs):
                before = "\n".join(src_lines[max(n - 85, 0) : n - 1])
                if re.search(
                    r"\.update\(\{[\s\S]{0,500}\bstatus:\s*" + re.escape(rhs) + r"\b",
                    before,
                ):
                    yield (
                        "audit.literal",
                        n,
                        "功能",
                        f"上方更新将 status 写为 {rhs}，这里又把同一常量写入 {field(t, 'key')}。状态真正改变时审计记录会显示前后相同。请从写入前的记录读取旧值。",
                    )
        if (
            t.type == "binary_expression"
            and field(t, "operator") in (">", ">=", "<", "<=")
            and field(t, "left").endswith(".length")
        ):
            rhs = field(t, "right")
            if not re.fullmatch(r"\w+\.\w+", rhs):
                continue
            for m in re.finditer(
                r"(?:const|let)\s+(\w+)\s*=\s*"
                + re.escape(rhs)
                + r"\s*(?:\|\||\?\?)\s*(\w+)",
                u.old,
            ):
                if re.search(
                    r"\.length\s*[<>]=?\s*" + m[1] + r"\b", u.old
                ) and not re.search(r"\b" + m[1] + r"\b", u.text):
                    if any(
                        rhs in x and ("if (" in x or "??" in x)
                        for x in src_lines[max(n - 7, 0) : n - 1]
                    ):
                        break
                    yield (
                        "js.lost_limit",
                        n,
                        "功能",
                        f"旧实现为 {rhs} 提供了 {m[2]}。直接比较时，缺省值 undefined 会让长度判断为假，超长输入也会通过。请用空值合并恢复上限，并覆盖未配置和零值场景。",
                    )
                    break
        if t.type == "object_type" and not t.has_error:
            fields = {
                field(p): p for p in t.named_children if p.type == "property_signature"
            }
            for name, prop in fields.items():
                if not name.startswith("from") or len(name) < 5:
                    continue
                other = fields.get("to" + name[4:])
                if other is None:
                    continue
                types = []
                for entry in (prop, other):
                    types.append(
                        next(
                            (
                                j
                                for j in walk(entry)
                                if j.type == "property_signature" and field(j) == "id"
                            ),
                            None,
                        )
                    )
                if (
                    all(types)
                    and {re.sub(r"\s+", "", field(j, "type")) for j in types}
                    == {":string", ":number"}
                    and "displayName" in val(prop)
                    and "displayName" in val(other)
                ):
                    yield (
                        "ts.paired_id",
                        start(types[0]),
                        "功能",
                        f"{name}.id 与 {field(other)}.id 分别声明为 {field(types[0], 'type')[1:].strip()} 和 {field(types[1], 'type')[1:].strip()}。同一个对象交换两侧时会出现类型不兼容。请核对接口并统一 ID 类型，或在边界显式转换。",
                    )
        if t.type == "template_string" and len(t.named_children) == 3:
            left, space, right = t.named_children
            if (
                left.type == "template_substitution"
                and right.type == "template_substitution"
                and val(space) == " "
            ):
                suffix = val(right)[2:-1]
                if not re.fullmatch(r"\w+", suffix):
                    continue
                before = "\n".join(src_lines[max(n - 15, 0) : n - 1])
                if re.search(
                    r"""let\s+"""
                    + suffix
                    + r"""\s*=\s*(?:""|'');?\s*if\s*\([^)]*\)\s*\{?\s*"""
                    + suffix
                    + r"\s*=",
                    before,
                ):
                    yield (
                        "js.optional_space",
                        n,
                        "格式",
                        f"{suffix} 只在条件成立时有内容。当前模板始终插入空格，因此关闭选项后仍有多余空格。请把分隔符放到非空分支中。",
                    )


def other_changes(u):
    if u.path.endswith(".swift") and ".arrangedSubviews" in u.text:
        for t in walk(u.tree):
            if (
                t.type != "additive_expression"
                or t.parent.type == "additive_expression"
            ):
                continue
            operands = [
                a
                for a in walk(t)
                if a.type == "navigation_expression"
                and val(a).endswith(".arrangedSubviews")
            ]
            seen = {}
            for node in operands:
                name = val(node)
                if (
                    name in seen
                    and start(node) in u.edits
                    and len(operands) >= 3
                    and val(t) not in u.old
                ):
                    yield (
                        "swift.repeated_stack",
                        start(node),
                        "功能",
                        f"这里再次拼接了第 {seen[name]} 行已有的 {name}，后续遍历会重复处理同一组视图。请核对漏掉的另一组控件，确保每组只加入一次。",
                    )
                seen[name] = start(node)
    if u.path.endswith(".py"):
        import ast

        try:
            tree = ast.parse(u.text)
        except (SyntaxError, ValueError, RecursionError):
            return
        for t in ast.walk(tree):
            if (
                isinstance(t, ast.If)
                and t.lineno in u.edits
                and isinstance(t.test, ast.Compare)
                and len(t.test.ops) == 1
                and isinstance(t.test.ops[0], ast.NotEq)
            ):
                names = []
                for side in (t.test.left, t.test.comparators[0]):
                    if (
                        isinstance(side, ast.Call)
                        and isinstance(side.func, ast.Name)
                        and side.func.id == "len"
                        and len(side.args) == 1
                        and isinstance(side.args[0], ast.Name)
                    ):
                        names.append(side.args[0].id)
                if (
                    len(names) == 2
                    and names[0] != names[1]
                    and all(s.endswith("_ids") for s in names)
                    and any(isinstance(v, ast.Return) for v in t.body)
                ):
                    before = "\n".join(
                        u.text.splitlines()[max(0, t.lineno - 55) : t.lineno - 1]
                    )
                    if re.search(
                        r"\b" + names[1] + r"\s*:\s*set\[", before
                    ) and re.search(r"\b" + names[0] + r"\s*=\s*await\b", before):
                        yield (
                            "py.id_sets",
                            t.lineno,
                            "功能",
                            f"这里用数量判定 {names[0]} 与 {names[1]} 是否一致。两个不同的 ID 集合可以等长，若需要确认本次处理的正是预期的记录，请直接比较集合并覆盖等长不同值。",
                        )
            if (
                isinstance(t, ast.If)
                and isinstance(t.test, ast.Name)
                and t.lineno in u.edits
            ):
                key = t.test.id
                for loop in ast.walk(t):
                    if not isinstance(loop, ast.For) or loop.lineno not in u.edits:
                        continue
                    src = ast.unparse(loop.iter)
                    if (
                        not re.fullmatch(r"\w+\.items\(\)", src)
                        or src == key + ".items()"
                    ):
                        continue
                    before = "\n".join(
                        u.text.splitlines()[max(0, t.lineno - 18) : t.lineno - 1]
                    )
                    if (
                        re.search(r"\b" + key + r"\[.+?\]\s*=", before)
                        and src in before
                        and "cache" in key.lower()
                        and not re.search(r"\b" + key + r"\b", ast.unparse(loop))
                    ):
                        yield (
                            "py.cache_subset",
                            loop.lineno,
                            "格式",
                            f"条件检查了待缓存的 {key}，循环却重新遍历 {src}。当前两份数据可能相同，但新增过滤条件后会写入被排除的项。请让判断、写入和计数使用同一份数据。",
                        )
    if u.path.endswith((".ts", ".tsx")):
        for n, s in u.edits.items():
            if not re.search(r"\bconst \w+ = createContainer\(\);?", s):
                continue
            body = "\n".join(u.text.splitlines()[max(n - 4, 0) : n + 4])
            if (
                re.search(r"export function get\w+\(\)", body)
                and ".loadModule(" in body
                and ".get<" in body
                and "singleton" not in body.lower()
            ):
                yield (
                    "di.per_call",
                    n,
                    "功能",
                    "每次调用这个无参数的获取函数都会重新创建并加载一个依赖容器，无法跨调用复用相同作用域的实例。若期望共享实例，请复用模块级容器并用连续两次调用验证。",
                )


def ci_notes(f):
    if not f["filename"].endswith((".yml", ".yaml")):
        return
    current = 0
    command = None
    for s in (f.get("patch") or "").splitlines():
        h = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", s)
        if h:
            current = int(h[1])
            command = None
            continue
        if not current or not s.startswith((" ", "+")):
            continue
        m = re.search(
            r"\bxcode-select\b.*?/Xcode_(\d+(?:\.\d+)*)\.app/", s, re.IGNORECASE
        )
        if m:
            command = (current, m[1])
        x = re.match(
            r"\+\s*displayName:\s*.*?\bXcode\s+(\d+(?:\.\d+)*)\b", s, re.IGNORECASE
        )
        if x and command and current == command[0] + 1 and x[1] != command[1]:
            yield (
                "ci.version",
                current,
                "注释",
                f"步骤名称写的是 Xcode {x[1]}，但前一行 xcode-select 仍选择 {command[1]}。请统一实际工具链和界面显示的版本。",
            )
        current += 1


def ts_implementations(units):
    """Require a unique, explicit class/contract relation and a value-bearing promise."""
    declarations = defaultdict(list)
    for u in units.values():
        if not u.path.endswith((".ts", ".tsx")) or "interface " not in u.text:
            continue
        for t in walk(u.tree):
            if t.type != "interface_declaration":
                continue
            body = t.child_by_field_name("body")
            if not body:
                continue
            for m in body.named_children:
                if m.type == "method_signature":
                    declarations[field(t), field(m)].append(
                        (u.path, start(m), field(m, "return_type"))
                    )
    for u in units.values():
        if not u.path.endswith((".ts", ".tsx")) or "implements " not in u.text:
            continue
        for t in walk(u.tree):
            if t.type != "class_declaration":
                continue
            heritage = next(
                (c for c in t.named_children if c.type == "class_heritage"), None
            )
            bound = re.search(r"\bimplements\s+(\w+)\s*$", val(heritage))
            if not bound:
                continue
            body = t.child_by_field_name("body")
            if not body:
                continue
            for m in body.named_children:
                if m.type != "method_definition" or not u.touched(m) or m.has_error:
                    continue
                sigs = declarations.get((bound[1], field(m)), ())
                if len(sigs) != 1:
                    continue
                path, ref, typ = sigs[0]
                result = re.fullmatch(r":\s*Promise<(.+)>", typ)
                if not result or re.search(
                    r"\b(void|any|unknown|never|undefined)\b", result[1]
                ):
                    continue
                block = m.child_by_field_name("body")
                if not block:
                    continue
                statements = [s for s in block.named_children if s.type != "comment"]
                if not statements:
                    continue
                tail = statements[-1]
                if (
                    start(tail) not in u.edits
                    or not val(tail).startswith("await ")
                    or "return " in val(block)
                ):
                    continue
                anchor = start(m) if start(m) in u.edits else start(tail)
                yield (
                    u.path,
                    (
                        "ts.dropped_result",
                        anchor,
                        "功能",
                        f"{bound[1]}.{field(m)} 在 {PurePosixPath(path).name} 第 {ref} 行要求返回 {result[1][:80]}。实现只等待调用，正常结束时会返回 undefined。请把结果返回，并测试调用方能读取约定的字段。",
                    ),
                )


def swift_changes(u):
    for n, s in u.edits.items():
        if "ios11" in u.rules and re.match(
            r"^\s*nonisolated\(unsafe\)\s+static (?:let|var)\b", s
        ):
            yield (
                "swift.static_access",
                n,
                "格式",
                "nonisolated(unsafe) 只标明隔离方式，未说明访问级别。请按项目要求显式声明该静态成员的可见性。",
            )
        if "ios2" in u.rules and re.search(r"\btypealias \w+\s*=\s*@\w+ {2,}\(", s):
            yield (
                "swift.spaces",
                n,
                "格式",
                "类型别名的属性和参数列表之间存在连续空格，请保留一个分隔空格。",
            )
        if (
            "ios14" in u.rules
            and re.match(r"^\s*public func \w+<[^>]+>\(", s)
            and "->" in s
            and "///" not in "\n".join(u.text.split("\n")[max(n - 6, 0) : n - 1])
        ):
            yield (
                "swift.generic_docs",
                n,
                "注释",
                "公开泛型函数的返回契约没有 /// 文档。请说明类型要求、返回值及何时无法返回结果。",
            )
    if "XCTestCase" not in u.text:
        return
    for t in walk(u.tree):
        if (
            t.type != "function_declaration"
            or not field(t).startswith("test")
            or not u.touched(t)
        ):
            continue
        code = val(t)
        for n in range(start(t), t.end_point.row + 2):
            line = u.edits.get(n, "")
            if re.search(r'URL\(string:\s*"[^"]+"\)!', line) and "ios2" in u.rules:
                yield (
                    "policy.test_url",
                    n,
                    "格式",
                    "测试里强制解包 URL。如果后续修改样例导致解析失败，测试进程会直接中止。请改用 XCTUnwrap 或 guard 并给出失败原因。",
                )
            m = re.match(r"^\s*(\w+)\.fulfill\(\)", line)
            if not m:
                continue
            name = m[1]
            prev = "\n".join(code.splitlines()[: n - start(t)])
            if (
                re.search(r"\bwait\(for:\s*\[\s*" + name + r"\s*\]", prev)
                and re.search(r"let " + name + r"\s*=\s*expectation\(", prev)
                and name + ".fulfill(" not in prev
            ):
                yield (
                    "swift.wait_order",
                    n,
                    "功能",
                    f"{field(t)} 先同步等待 {name}，等 wait 返回才调用 fulfill()，在等待期间没有机会完成。请把 fulfill() 放在回调断言之后，并在调用方设置等待超时。",
                )
        if "wait(" in code or "await " in code or ".fulfill(" in code:
            continue
        prior = re.search(
            r"\bfunc\s+"
            + re.escape(field(t))
            + r"\s*\([^\n]*?\{([\s\S]*?)(?=\n\s*func |\Z)",
            u.old,
        )
        if not prior or ".fulfill()" not in prior[1] or "wait(for:" not in prior[1]:
            continue
        for n in range(start(t), t.end_point.row + 2):
            m = re.search(r"\blet (\w+)\s*:\s*@Sendable\b", u.edits.get(n, ""))
            if m and "XCTAssert" in code and code.count(m[1]) >= 2:
                yield (
                    "swift.removed_wait",
                    n,
                    "功能",
                    "断言仍然在回调内部，但旧测试中的 expectation 和 wait 已被移除。异步回调未触发时，测试仍可直接结束。请等待回调完成并验证超时路径。",
                )
