"""V6. Use verified full files and same-PR declarations. No project code is executed."""

import ast
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property
from itertools import chain
from pathlib import PurePosixPath

from tree_sitter import Parser

from .diff_parser import added_lines, get_allowed_positions
from .evidence import preimage
from .language_checks import field, language, start, val, walk
from .standards import approved, complete
from .validator import validate_comments


@dataclass
class Unit:
    path: str
    text: str
    old: str
    edits: dict
    rules: dict

    @cached_property
    def tree(self):
        return (
            Parser(language(PurePosixPath(self.path).suffix))
            .parse(self.text.encode())
            .root_node
        )

    def touched(self, node):
        return any(start(node) <= n <= node.end_point.row + 1 for n in self.edits)


def ancestor(node, kind):
    current = node.parent
    while current and current.type != kind:
        current = current.parent
    return current


def header(node):
    return val(node).split("{", 1)[0] if node else ""


def swift_methods(root):
    for fn in walk(root):
        if fn.type == "function_declaration":
            owner = ancestor(fn, "class_declaration")
            if owner:
                yield owner, fn


def actor_index(roots, units):
    """Resolve only unique concrete declarations that gained an actor annotation."""
    methods = defaultdict(list)
    for path, root in roots.items():
        for owner, fn in swift_methods(root):
            methods[field(owner), field(fn)].append((units[path], owner, fn))
    out = {}
    for name, declarations in methods.items():
        if len(declarations) != 1:
            continue
        u, owner, fn = declarations[0]
        if "@MainActor" not in header(fn) or "@MainActor" in header(owner):
            continue
        if any(
            "@MainActor" in line and start(fn) <= n <= start(fn) + 2
            for n, line in u.edits.items()
        ):
            out[name] = (u.path, start(fn))
    return out


def swift_checks(u, root, actors):
    has_actor = any(path == u.path for path, _ in actors.values())
    if "ios3" in u.rules and has_actor and "MARK:" not in u.text and u.old:
        for owner in walk(root):
            if owner.type != "class_declaration" or start(owner) not in u.edits:
                continue
            heads = [header(fn) for cls, fn in swift_methods(root) if cls == owner]
            if any("@MainActor" in h for h in heads) and any(
                "@MainActor" not in h for h in heads
            ):
                yield (
                    "swift.sections",
                    start(owner),
                    "注释",
                    "该类型同时包含主执行器隔离的方法和普通方法，文件中没有 // MARK: 分组。请按项目规范标明两组方法的职责和隔离范围。",
                )
    for owner, fn in swift_methods(root):
        if not u.touched(fn):
            continue
        h = header(fn)
        code = val(fn)
        if re.search(r"\basync\b", h) and "@MainActor" not in h + header(owner):
            for node in walk(fn):
                if node.type != "call_expression" or not node.named_children:
                    continue
                call = re.fullmatch(r"(\w+)\(\)\.(\w+)", val(node.named_children[0]))
                if not call or call.groups() not in actors:
                    continue
                if (
                    ancestor(node, "function_declaration") != fn
                    or ancestor(node, "lambda_literal")
                    or ancestor(node, "await_expression")
                ):
                    continue
                # The call may be unchanged. Anchor the comment to the changed signature.
                n = start(node) if start(node) in u.edits else start(fn)
                if n not in u.edits:
                    continue
                path, line = actors[call.groups()]
                yield (
                    "swift.actor",
                    n,
                    "功能",
                    f"{call[1]}.{call[2]} 已标记 @MainActor（{PurePosixPath(path).name} 第 {line} 行），当前异步方法没有同样的隔离声明。第 {start(node)} 行跨执行器调用缺少 await，请显式等待或让调用方也在主执行器上运行。",
                )
        if field(fn) == "tearDown" and "XCTestCase" in header(owner):
            for line, text in u.edits.items():
                if not start(fn) <= line <= fn.end_point.row + 1:
                    continue
                if not re.fullmatch(r"\s*try await super\.tearDown\(\)\s*", text):
                    continue
                tail = "\n".join(code.splitlines()[line - start(fn) + 1 :])
                if re.search(r"(?m)^\s*(?:\w+\s*=\s*nil|\w+\.clearAll\(\))", tail):
                    yield (
                        "swift.cleanup",
                        line,
                        "功能",
                        "在释放测试对象之前就调用了可能抛错的 super.tearDown()。一旦它失败，后续清理会被跳过。请先清理子类状态，再调用父类清理方法。",
                    )
    if "XCTWaiter.wait(" not in u.text:
        return
    for fn in walk(root):
        if fn.type != "function_declaration" or not u.touched(fn):
            continue
        code = val(fn)
        for n, s in u.edits.items():
            if not start(fn) <= n <= fn.end_point.row + 1:
                continue
            m = re.fullmatch(r"\s*let (\w+) = XCTWaiter\.wait\(.*\)\s*", s)
            if (
                m
                and "XCTest" in u.text
                and len(re.findall(r"\b" + m[1] + r"\b", code)) == 1
            ):
                yield (
                    "swift.wait",
                    n,
                    "功能",
                    f"XCTWaiter.wait 返回的 {m[1]} 未被检查，超时后仍会继续执行。请显式判断结果为 .completed，否则报告测试失败并停止读取回调数据。",
                )


def ui_checks(u):
    if ".toString(" not in u.text:
        return
    for node in walk(u.tree):
        if (
            node.type != "ternary_expression"
            or start(node) not in u.edits
            or len(node.named_children) != 3
        ):
            continue
        test, yes, no = node.named_children
        expr = val(test).replace("?.", ".")
        if not re.fullmatch(
            r"\w+(?:\.\w+)*\.\w*(?:factor|count|amount|percent|duration|price|rate|size|total)",
            expr,
            re.IGNORECASE,
        ):
            continue
        if (
            val(yes).replace("?.", ".") != expr + ".toString()"
            or no.type != "string"
            or val(no)[1:-1] == "0"
        ):
            continue
        yield (
            "ui.zero",
            start(node),
            "功能",
            f"这里用真值判断 {expr}。合法数值 0 也会走到 {val(no)} 分支，界面丢失实际数值。请只在 null 或 undefined 时显示占位符，并补上零值用例。",
        )


def python_checks(u):
    try:
        tree = ast.parse(u.text)
    except (SyntaxError, ValueError, RecursionError):
        return
    if (
        "py5" in u.rules
        and u.path.startswith("api/")
        and len(u.text.splitlines()) > len(u.old.splitlines()) > 800
    ):
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.AnnAssign)
                and node.lineno in u.edits
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Name)
                and node.value.func.id == "Field"
            ):
                yield (
                    "python.size",
                    node.lineno,
                    "格式",
                    f"本次继续向已经超出 800 行限制的配置模块添加字段，文件从 {len(u.old.splitlines())} 行增至 {len(u.text.splitlines())} 行。请将本组配置提取到独立模块，保留原导入路径。",
                )
                break
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or node.lineno not in u.edits:
            continue
        if (
            "py23" in u.rules
            and isinstance(node.func, ast.IfExp)
            and isinstance(node.func.test, ast.BoolOp)
            and all(
                isinstance(v, ast.Attribute) and v.attr[:1].isupper()
                for v in (node.func.body, node.func.orelse)
            )
        ):
            yield (
                "python.dispatch",
                node.lineno,
                "格式",
                "这一行把多条件判断、类选择和实例化叠在同一个表达式里。请先用有意义的变量标明分支条件，再选择构造器并传参，方便核对每条路径。",
            )
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for stmt in fn.body:
            if (
                not isinstance(stmt, ast.Assign)
                or stmt.lineno not in u.edits
                or len(stmt.targets) != 1
                or not isinstance(stmt.targets[0], ast.Name)
            ):
                continue
            key = stmt.targets[0].id
            if not isinstance(stmt.value, ast.BoolOp) or not isinstance(
                stmt.value.op, ast.Or
            ):
                continue
            fallback = stmt.value.values[-1]
            if not isinstance(fallback, ast.Constant) or fallback.value != "":
                continue
            uses = [
                x
                for x in ast.walk(fn)
                if isinstance(x, ast.Name)
                and x.id == key
                and isinstance(x.ctx, ast.Store)
            ]
            if len(uses) != 1:
                continue
            for x in ast.walk(fn):
                if (
                    not isinstance(x, ast.keyword)
                    or x.lineno not in u.edits
                    or x.lineno <= stmt.lineno
                ):
                    continue
                v = x.value
                if (
                    isinstance(v, ast.BoolOp)
                    and isinstance(v.op, ast.Or)
                    and len(v.values) == 2
                    and isinstance(v.values[0], ast.Name)
                    and v.values[0].id == key
                    and isinstance(v.values[1], ast.Constant)
                    and v.values[1].value is None
                ):
                    yield (
                        "python.fallback",
                        x.lineno,
                        "格式",
                        f"{key} 刚用空字符串兜底，传给 {x.arg} 时又通过 or None 把它转回 None。请在读取配置时统一归一化，明确需要空字符串的调用点，避免来回转换。",
                    )


def c_checks(u):
    root = u.tree
    uses = {}
    for node in walk(root):
        if node.type != "init_declarator" or start(node) not in u.edits:
            continue
        block = ancestor(node, "compound_statement")
        if not block:
            continue
        key = field(node, "declarator").lstrip("*").strip()
        if block.id not in uses:
            uses[block.id] = Counter(
                val(t) for t in walk(block) if t.type == "identifier"
            )
        if (
            not re.fullmatch(r"[a-zA-Z]\w*", key)
            or uses[block.id][key] != 1
            or block.has_error
        ):
            continue
        v = field(node, "value")
        m = re.fullmatch(
            r"(\w+)(?:StoredKey2Key|KeyFromStoredKey)\((\w+),\s*(\w+)\)", v
        )
        sibling = node.parent.next_named_sibling
        if (
            m
            and sibling
            and sibling.type == "expression_statement"
            and any(
                sub.type == "call_expression"
                and re.fullmatch(m[1] + r"Find\w*", field(sub, "function"))
                and re.match(
                    r"\(\s*" + m[2] + r",\s*" + m[3] + r"\s*[,)]",
                    field(sub, "arguments"),
                )
                for sub in walk(sibling)
            )
        ):
            yield (
                "c.lookup",
                start(node),
                "功能",
                f"已经将 {m[3]} 转成查找键 {key}，紧接着查询仍传入原始指针。存储键与查找键不同的字典会查找失败，{key} 也会触发未使用警告。请用转换结果查找。",
            )
        elif (
            "c4" in u.rules
            and node.parent.type == "declaration"
            and not re.search(r"\b(?:static|volatile|unused)\b", val(node.parent))
            and re.match(r"^(?:\d+|\w+->\w+|\w+\.\w+)$", v)
        ):
            yield (
                "c.unused",
                start(node),
                "格式",
                f"新增局部变量 {key} 在当前作用域中没有任何读取，启用 -Werror 时未使用变量警告会使构建失败。请删除该声明或在对应计算中使用它。",
            )
    # An explicitly annotated stored key remains a stored key after duplication.
    if "__stored_key" not in u.text:
        return
    for n, s in u.edits.items():
        m = re.search(r"\b(\w+)FindLink\((\w+),\s*(\w+),\s*NULL\)", s)
        if not m:
            continue
        p, d, key = m.groups()
        before = "\n".join(u.text.splitlines()[max(n - 45, 0) : n - 1])
        decl = re.search(
            r"\b" + key + r"\s*=.*->keyDup\(\w+,\s*(\w+)\)\s*:\s*\1;", before
        )
        if not decl:
            continue
        orig = decl[1]
        if not re.search(r"\b" + orig + r"\s+__stored_key", before[: decl.start()]):
            continue
        conversion = p + "StoredKey2Key(" + d + ", " + orig + ")"
        if conversion in before and re.search(
            r"\b" + p + r"FindLink\([^)]*\bkey\b", u.text
        ):
            yield (
                "c.stored",
                n,
                "功能",
                f"{key} 是存储键 {orig} 或它的副本。插入路径已用 {conversion} 取出查找键，这条更新路径却直接把存储键传给查询。请先提取查找键，覆盖自定义键转换的更新场景。",
            )


def rust_checks(u):
    if not u.rules and "iter_errors" not in u.text and "impl Display" not in u.text:
        return
    root = u.tree
    lines = u.text.splitlines()
    checks = []
    for t in walk(root):
        n = start(t)
        if t.type == "let_declaration" and "rs2" in u.rules and n in u.edits:
            m = re.fullmatch(r"let (\w+) = &(\w+);", val(t))
            if m and t.parent.type == "block":
                alias, original = m.groups()
                sibling = t.next_named_sibling
                if (
                    sibling
                    and start(sibling) in u.edits
                    and re.search(r"\(\s*\*" + alias + r"\s*\)", val(sibling))
                    and len(re.findall(r"\b" + alias + r"\b", val(t.parent))) == 2
                ):
                    yield (
                        "rust.reborrow",
                        n,
                        "格式",
                        f"{original} 的引用 {alias} 只在下一句被立即解引用，既多余又可能导致从共享引用移出非 Copy 值。请将拥有的 {original} 直接传给构造器。",
                    )
        if (
            t.type == "match_expression"
            or (
                t.type == "macro_invocation"
                and field(t, "macro") in ("write", "format")
            )
        ) and u.touched(t):
            branches = re.findall(r'(?m)^\s*Self::(\w+)\s*=>\s*"(\w+)",', val(t))
            if (
                len(branches) >= 4
                and sum(name.lower() == v for name, v in branches) == len(branches) - 1
            ):
                for row, s in u.edits.items():
                    if not n <= row <= t.end_point.row + 1:
                        continue
                    m = re.search(r'Self::(\w+)\s*=>\s*"(\w+)"', s)
                    if m and m[1] == m[2] and m[1].lower() != m[1]:
                        yield (
                            "rust.case",
                            row,
                            "功能",
                            f"其他同类枚举都输出小写标识，这一分支却输出 {m[2]}。按小写标识查找会失配，请核对序列化约定，统一为 {m[2].lower()} 并测试往返转换。",
                        )
        if t.type != "function_item":
            continue
        body = t.child_by_field_name("body")
        if not body:
            continue
        code = val(body)
        if "iter_errors(" in code and "merge(" in code:
            checks.append(field(t))
        if not u.touched(t):
            continue
        if "rs2" in u.rules and body.named_children:
            tail = body.named_children[-1]
            if start(tail) in u.edits and re.fullmatch(r"return \w+;", val(tail)):
                yield (
                    "rust.return",
                    start(tail),
                    "格式",
                    f"{field(t)} 的函数末尾可以直接使用尾表达式。请去掉 return 和分号，避免 Clippy 的 needless_return 告警。",
                )
        if (
            "rs10" in u.rules
            and n in u.edits
            and re.match(r"pub fn new_\w+\([^)]*\)\s*->\s*Self\s*\{", val(t))
            and "must_use" not in "\n".join(lines[max(n - 10, 0) : n - 1])
            and re.match(r"\{\s*(?:Self|\w+::\w+)\s*\{", code)
        ):
            yield (
                "rust.must_use",
                n,
                "格式",
                f"这个公开构造函数 {field(t)} 只返回新值。丢弃返回值时调用没有效果，请按项目规范加 #[must_use] 并说明返回值的用途。",
            )
        if "rs16" in u.rules and "-> Result" not in header(t):
            for row in range(n, t.end_point.row + 2):
                if re.search(r"\.parent\(\)\.unwrap\(\)", u.edits.get(row, "")):
                    yield (
                        "rust.parent",
                        row,
                        "功能",
                        "根目录可能没有父目录，路径回退分支直接对 parent() 调用 unwrap() 会终止命令。请显式处理 None，返回带有路径信息的错误。",
                    )
    if checks:
        for t in walk(root):
            if t.type != "function_item" or start(t) not in u.edits:
                continue
            code = val(t)
            if (
                "merge(" in code
                and "serde_json::from_value(" in code
                and "iter_errors(" not in code
                and "validate" not in code
                and not any(name + "(" in code for name in checks)
            ):
                yield (
                    "rust.schema",
                    start(t),
                    "功能",
                    f"{checks[0]} 合并后会运行 schema 校验，{field(t)} 却直接把反序列化结果写回配置。只受 schema 约束的非法值可能被接受。请在覆盖配置前复用校验，并检查失败时原配置仍然可用。",
                )


def metadata(u):
    if "rs17" in u.rules and u.path.endswith("/Cargo.toml"):
        in_package = False
        for n, line in enumerate(u.text.splitlines(), 1):
            if line.strip().startswith("["):
                in_package = line.strip() == "[package]"
            m = re.match(
                r'^\s*(homepage|repository|rust-version|edition|license|authors)\s*=\s*["\[]',
                line,
            )
            if n in u.edits and in_package and m:
                yield (
                    "cargo.metadata",
                    n,
                    "格式",
                    f"成员包直接写入 {m[1]}，可能与工作区元数据不一致。按项目要求在 workspace.package 中统一维护，并使用 {m[1]}.workspace = true 继承。",
                )
    if u.path.endswith(".h") and u.old and len(u.text.splitlines()) <= 30:
        definitions = [
            n for n, line in u.edits.items() if re.match(r"#define\s+\w+\s+\S", line)
        ]
        if len(definitions) < 2 or not all(
            s.startswith(("#define", "/*", " *", "//")) or not s.strip()
            for s in u.text.splitlines()
        ):
            return
        if "c3" in u.rules and not re.search(
            r"#\s*(?:ifndef|pragma once|if\s+!defined)", u.text
        ):
            yield (
                "header.guard",
                definitions[0],
                "格式",
                "这个头文件更新了多项宏定义，文件仍没有防止重复包含的条件。请按项目规范用双下划线开头的 #ifndef / #define / #endif 包住定义。",
            )
        if "c1" in u.rules and not re.search(r"SPDX|[Ll]icense", u.text):
            yield (
                "header.license",
                definitions[0],
                "注释",
                "该头文件更新了多项宏定义，但文件头仍缺少仓库要求的三重许可说明。请沿用项目的标准版权和许可文本。",
            )


def xml_docs(u):
    if "cs7" not in u.rules or "<returns>" not in u.text:
        return
    for block in re.finditer(r"(?m)(?:^[ \t]*///[^\n]*\n)+(?=[ \t]*public\b)", u.text):
        if not re.search(r"<returns>\s*</returns>", block[0]):
            continue
        begin = u.text.count("\n", 0, block.start()) + 1
        end = begin + block[0].count("\n")
        for line in range(begin, end):
            if line in u.edits and (
                "<param " in u.edits[line] or "<returns>" in u.edits[line]
            ):
                yield (
                    "xml.empty",
                    line,
                    "注释",
                    "该公开方法的 XML 文档更新了参数或返回值说明，但 <returns> 仍然为空。请补充返回对象的含义以及它与输入参数的关系。",
                )
                break


def artifacts(u, paths):
    """Check the entire patch, including generated files without reviewable hunks."""
    if not u.path.startswith("crates/") or not {"rs7", "rs13", "rs14"}.intersection(
        u.rules
    ):
        return
    note = any(path.startswith(".changes/") and path.endswith(".md") for path in paths)
    config = u.path.endswith("/src/config.rs") and "tauri-utils/" in u.path
    for t in walk(u.tree):
        n = start(t)
        if n not in u.edits:
            continue
        if (
            config
            and t.type == "enum_variant"
            and "rs14" in u.rules
            and not any(path.endswith("schema.json") for path in paths)
        ):
            yield (
                "rust.schema_file",
                n,
                "格式",
                f"配置枚举新增了 {field(t)}，本次改动未包含生成的 schema 文件。请按仓库规范重新生成并确认枚举取值同步。",
            )
        if (
            "rs13" in u.rules
            and not note
            and (
                (config and t.type == "enum_variant")
                or (
                    t.type == "function_item"
                    and re.match(r"pub fn \w+\(", val(t))
                    and "self" in header(t)
                    and not re.search(r"\bpub fn " + re.escape(field(t)) + r"\(", u.old)
                )
            )
        ):
            yield (
                "rust.changes",
                n,
                "格式",
                "这次改动涉及公开配置值或公开实例方法，但变更列表中没有 .changes/*.md。请按项目规范记录版本增量、兼容性和用户可见的变化。",
            )
            note = True
        if (
            "rs7" in u.rules
            and t.type == "use_declaration"
            and re.match(r"pub use [\w:]+;", val(t))
        ):
            before = "\n".join(u.text.splitlines()[max(0, n - 6) : n - 1])
            if "///" not in before and "#[doc" not in before:
                yield (
                    "rust.reexport",
                    n,
                    "注释",
                    "新增的公开重导出没有本地 rustdoc，普通行注释不会进入公开文档。请说明用途及兼容性。若仅供内部迁移，请限制可见范围。",
                )


def eligible(files, sources, standards):
    texts = complete(files, sources or {})
    rules = approved(standards)
    units = {}
    for f in files:
        p = f["filename"]
        text = texts.get(p)
        if not text or len(text) > 1_000_000:
            continue
        old = preimage(f, text)
        if old is not None:
            units[p] = Unit(p, text, old, {n: s for _, n, s in added_lines([f])}, rules)
    return units


def findings(units, paths):
    roots = {p: u.tree for p, u in units.items() if p.endswith(".swift")}
    actors = actor_index(roots, units)
    for p, u in units.items():
        if p in roots:
            issues = swift_checks(u, roots[p], actors)
        elif p.endswith(".rs"):
            issues = chain(rust_checks(u), artifacts(u, paths))
        elif p.endswith(".cs"):
            issues = xml_docs(u)
        elif p.endswith(".c"):
            issues = c_checks(u)
        elif p.endswith((".tsx", ".jsx")):
            issues = ui_checks(u)
        elif p.endswith(".py"):
            issues = python_checks(u)
        elif p.endswith((".h", "/Cargo.toml")):
            issues = metadata(u)
        else:
            continue
        for rule, n, kind, msg in issues:
            if n in u.edits:
                yield {
                    "rule": rule,
                    "comment": {
                        "path": p,
                        "line": n,
                        "side": "RIGHT",
                        "body": f"【{kind}】{msg}",
                    },
                }


def augment(files, prior, *, sources=None, standards=None, stats=None):
    units = eligible(files, sources, standards)
    if stats is not None:
        stats.update(files=len(units), lines=sum(len(u.edits) for u in units.values()))
    comments = list(prior)
    audit = []
    grouped = {}
    for item in findings(units, {f["filename"] for f in files}):
        c = item["comment"]
        if c in comments or any(
            x["path"] == c["path"]
            and x["line"] == c["line"]
            and x["body"].startswith(c["body"] + " 同类位置还有 ")
            for x in comments
        ):
            continue
        same = [
            x for x in comments if x["path"] == c["path"] and x["line"] == c["line"]
        ]
        rule = item["rule"]
        if rule == "swift.wait":
            related = [
                x
                for x in same
                if re.search(r"\bwaiter\b|XCTWaiter|等待状态", x["body"], re.IGNORECASE)
            ]
            if related:
                # Preserve a substantive note. Upgrade only a shallow lint observation.
                if (
                    len(related) != 1
                    or not related[0]["body"].startswith("【格式】")
                    or "超时" in related[0]["body"]
                ):
                    continue
                item["replaces"] = related[0]
                comments.remove(related[0])
        if rule == "c.unused":
            variable = c["body"].split("变量 ")[1].split()[0]
            if any(
                x["path"] == c["path"]
                and (
                    re.search(r"\b" + variable + r"\b", x["body"])
                    or (x["line"] == c["line"] and "未使用" in x["body"])
                )
                for x in comments
            ):
                continue
        if rule == "swift.cleanup":
            # A newly introduced order inversion differs from existing order becoming throwable.
            old = units[c["path"]].old
            m = re.search(r"func tearDown\(\)[^{]*\{([^{}]*)\}", old)
            if not m:
                continue
            if re.search(r"super\.tearDown\(\).*?=\s*nil", m[1], re.DOTALL):
                if "try await super.tearDown()" in m[1]:
                    continue
                item["rule"] = "swift.throwing_cleanup"
        if item["rule"] in ("swift.throwing_cleanup", "rust.changes"):
            first = grouped.get(item["rule"])
            if first:
                first.setdefault("related", []).append([c["path"], c["line"]])
                continue
            grouped[item["rule"]] = item
        comments.append(c)
        audit.append(item)
    for item in grouped.values():
        if item.get("related"):
            item["comment"]["body"] += (
                " 同类位置还有 "
                + "、".join(
                    f"{PurePosixPath(p).name}:{n}" for p, n in item["related"][:5]
                )
                + "。"
            )
    return validate_comments(
        {"comments": comments}, get_allowed_positions(files)
    ), audit
