"""Conservative local regressions. Require a specific change and source-level corroboration."""

import ast
import re
from itertools import chain
from pathlib import PurePosixPath

from tree_sitter import Parser

from .diff_parser import added_lines, get_allowed_positions
from .evidence import preimage
from .language_checks import field, language, start, val, walk
from .standards import approved, complete
from .validator import validate_comments


def ts_checks(source, original, edits, ext):
    root = Parser(language(ext)).parse(source.encode()).root_node
    yield from forwarding(root, edits)
    yield from pending_ui(root, edits)
    yield from object_history(root, edits)
    for node in walk(root):
        n = start(node)
        if node.has_error or n not in edits:
            continue
        if node.type == "variable_declarator":
            text = val(node)
            state = re.fullmatch(
                r"""\[\s*(\w+)\s*,\s*(\w+)\s*\]\s*=\s*(?:React\.)?useState(?:<[^>]+>)?\(\s*(?:""|'')\s*\)""",
                text,
            )
            if not state:
                continue
            key, setter = state.groups()
            scope = node.parent
            while scope and scope.type not in ("statement_block", "program"):
                scope = scope.parent
            if not scope:
                continue
            statements = val(scope)
            if len(re.findall(r"\b" + setter + r"\b", statements)) != 1:
                continue
            if len(re.findall(r"\b" + key + r"\b", statements)) < 3:
                continue
            if not re.search(
                r"if\s*\(\s*!" + key + r"\s*\)\s*\{[^{}]*\breturn\b", statements
            ):
                continue
            if re.search(r"\b(?:const|let|var)\s+" + key + r"\b", statements):
                continue
            if setter in original:
                continue
            yield (
                "state.unwritten",
                n,
                "功能",
                f"{key} 初始为空字符串，当前作用域从未使用 {setter}。依赖它的非空检查每次都会提前返回，后面的操作无法执行。请从已加载的记录计算该值，或在加载后写入状态。",
            )
        if node.type == "return_statement":
            ident = re.fullmatch(r"return\s+(\w+);?", val(node))
            if not ident:
                continue
            key = ident[1]
            scope = node.parent
            if not scope or scope.type != "statement_block":
                continue
            assign = re.search(
                r"\bconst\s+" + key + r"\s*=\s*(\w+)\(\);?\s*return\s+" + key + r"\b",
                val(scope),
            )
            if not assign or not re.search(
                r"if\s*\(\s*" + key + r"\s*\)\s*\{\s*return\s+" + key + r"\s*;?\s*\}",
                original,
            ):
                continue
            fn = next(
                (
                    t
                    for t in root.named_children
                    for t in (
                        [t] if t.type == "function_declaration" else t.named_children
                    )
                    if t.type == "function_declaration" and field(t) == assign[1]
                ),
                None,
            )
            if not fn or fn.has_error:
                continue
            body = fn.child_by_field_name("body")
            stmts = [t for t in body.named_children if t.type != "comment"]
            if not stmts or stmts[-1].type != "try_statement":
                continue
            catch = stmts[-1].child_by_field_name("handler")
            if not catch or re.search(r"\b(?:throw|return)\b", val(catch)):
                continue
            container = node.parent
            while container and container.type != "function_declaration":
                container = container.parent
            if not container:
                continue
            result_type = field(container, "return_type")
            if not result_type or re.search(r"undefined|void|unknown|any", result_type):
                continue
            yield (
                "return.guard",
                n,
                "功能",
                f"{assign[1]}() 捕获异常后可直接结束并返回 undefined。删除 {key} 的判断后，这条路径提前返回，跳过后面的兜底逻辑，与声明的返回类型不符。请恢复非空判断。",
            )


def swift_checks(source, old, edits):
    # A callback-based test lost all of its waits in the same function.
    def cases(text):
        root = Parser(language(".swift")).parse(text.encode()).root_node
        return {
            field(t): t
            for t in walk(root)
            if t.type == "function_declaration"
            and field(t).startswith("test")
            and not t.has_error
        }

    prior = cases(old)
    for name, fn in cases(source).items():
        if name not in prior or start(fn) not in edits:
            continue
        before = val(prior[name])
        body = val(fn)
        if (
            not re.search(r"\bfulfillment\s*\(|\bwait\s*\(", before)
            or ".fulfill()" not in before
        ):
            continue
        if re.search(
            r"\b(?:async|await|fulfillment|expectation|wait|waitForExpectations)\b|\.fulfill\(",
            body,
        ):
            continue
        if not re.search(r"\)\s*\{\s*\w+\s+in\b[\s\S]*?\bXC(?:TAssert|TFail)", body):
            continue
        yield (
            "test.wait",
            start(fn),
            "功能",
            f"{name} 删除了对异步结果的等待，断言仍在回调内。回调延迟时，测试可能在校验结果前通过。请恢复期望并在成功和失败分支完成它，或等待异步接口返回。",
        )


def py_checks(source, edits, rules):
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError, ValueError):
        return
    for node in ast.walk(tree):
        if not getattr(node, "lineno", None) in edits:
            continue
        if (
            isinstance(node, ast.ClassDef)
            and "py14" in rules
            and any(ast.unparse(b).split(".")[-1] == "BaseModel" for b in node.bases)
        ):
            for inner in node.body:
                if (
                    isinstance(inner, ast.ClassDef)
                    and inner.name == "Config"
                    and inner.lineno in edits
                    and any(
                        isinstance(a, ast.Assign)
                        and ast.unparse(a.targets[0]) == "extra"
                        and isinstance(a.value, ast.Constant)
                        and a.value.value == "allow"
                        for a in inner.body
                    )
                ):
                    yield (
                        "pydantic.config",
                        inner.lineno,
                        "格式",
                        f'{node.name} 仍用旧式 Config 并允许未知字段。按本项目的 Pydantic v2 规范，请改为 model_config = ConfigDict(extra="forbid")，如需额外字段请显式声明。',
                    )
        if (
            isinstance(node, ast.Try)
            and len(node.body) == 1
            and len(node.handlers) == 1
        ):
            clause = node.handlers[0]
            statement = node.body[0]
            if (
                not isinstance(statement, ast.Assign)
                or not isinstance(statement.value, ast.Call)
                or ast.unparse(statement.value.func) != "json.loads"
            ):
                continue
            if (
                not isinstance(clause.type, ast.Name)
                or clause.type.id != "Exception"
                or clause.lineno not in edits
            ):
                continue
            if not all(isinstance(st, ast.Assign) for st in clause.body):
                continue
            if ast.unparse(statement.targets[0]) != ast.unparse(
                clause.body[0].targets[0]
            ):
                continue
            yield (
                "json.fallback",
                clause.lineno,
                "功能",
                "这里把 json.loads 抛出的所有异常都当成普通解析失败。层级过深引发的 RecursionError 等运行错误也会静默改用默认数据。请仅捕获预期的解码异常，其他异常按原路径上报。",
            )


def rust_checks(source, edits, rules):
    for n, s in edits.items():
        if re.search(r"\.expect\s*\(", s) and "rs16" in rules:
            lines = source.split("\n")
            if re.search(
                r"\.to_str\(\)\s*\.expect\(",
                "".join(x.strip() for x in lines[max(0, n - 3) : n]),
            ):
                yield (
                    "path.utf8",
                    n,
                    "功能",
                    "文件路径可能不是 UTF-8。此时 to_str() 返回 None，expect 会直接中止操作。请将原路径传给支持 OsStr 的接口，或返回可处理的转换错误。",
                )
        if "rs9" in rules and s.strip().startswith("#[derive("):
            lines = source.split("\n")
            if (
                n < len(lines)
                and re.match(r"pub enum \w*Error\b", lines[n].strip())
                and not any("non_exhaustive" in x for x in lines[max(n - 6, 0) : n])
            ):
                yield (
                    "enum.compat",
                    n,
                    "格式",
                    "修改的公开错误枚举缺少 #[non_exhaustive] 标记。按项目的兼容性约定，请保留将来新增错误变体的空间。",
                )
    if "impl std::error::Error for " not in source:
        return
    root = Parser(language(".rs")).parse(source.encode()).root_node
    for impl in root.named_children:
        if (
            impl.type != "impl_item"
            or field(impl, "trait") != "std::error::Error"
            or start(impl) not in edits
        ):
            continue
        typ = field(impl, "type")
        enum = next(
            (
                x
                for x in root.named_children
                if x.type == "enum_item" and field(x) == typ
            ),
            None,
        )
        if not enum:
            continue
        for method in walk(impl):
            if method.type != "function_item" or field(method) != "source":
                continue
            text = val(method)
            if not re.search(r"_\s*=>\s*None", text):
                continue
            covered = set(
                re.findall(r"\b(?:Self|" + re.escape(typ) + r")::(\w+)", text)
            )
            if not covered:
                continue
            for variant in walk(enum):
                if variant.type != "enum_variant" or field(variant) in covered:
                    continue
                if not re.search(r"\berror:\s*(?:std::)?io::Error\b", val(variant)):
                    continue
                yield (
                    "error.source",
                    start(method),
                    "功能",
                    f"{field(variant)} 保存了底层 I/O 错误，却会命中 source() 的默认 None 分支。遍历错误链时会丢掉原因，请像其他 I/O 变体一样返回 Some(error)。",
                )


def detect(files, sources=None, standards=None):
    texts = complete(files, sources or {})
    rules = approved(standards)
    out = []
    for f in files:
        p = f["filename"]
        ext = PurePosixPath(p).suffix
        src = texts.get(p)
        if not src or len(src) > 1_000_000:
            continue
        old = preimage(f, src)
        if old is None:
            continue
        edits = {n: s for _, n, s in added_lines([f])}
        if ext in (".js", ".jsx", ".ts", ".tsx"):
            items = ts_checks(src, old, edits, ext)
        elif ext == ".swift":
            items = swift_checks(src, old, edits)
        elif ext == ".py":
            items = py_checks(src, edits, rules)
        elif ext == ".rs":
            items = rust_checks(src, edits, rules)
        else:
            continue
        items = chain(items, repository_conventions(f, src, old, edits, rules))
        if ext == ".swift":
            items = chain(items, swift_lifecycle(src, old, edits, rules))
        seen = {}
        for code, n, kind, message in items:
            if n not in edits:
                continue
            if code in seen:
                seen[code]["more"].append(n)
                continue
            seen[code] = {
                "rule": code,
                "more": [],
                "comment": {
                    "path": p,
                    "line": n,
                    "side": "RIGHT",
                    "body": f"【{kind}】{message}",
                },
            }
        for item in seen.values():
            if item["more"]:
                item["comment"]["body"] += (
                    " 同文件另见第 " + "、".join(map(str, item["more"][:4])) + " 行。"
                )
            out.append(item)
    validate_comments(
        {"comments": [i["comment"] for i in out]}, get_allowed_positions(files)
    )
    return out


def object_parameters(method):
    params = method.child_by_field_name("parameters")
    if not params or len(params.named_children) != 1:
        return {}
    pattern = params.named_children[0].child_by_field_name("pattern")
    if not pattern or pattern.type != "object_pattern":
        return {}
    return {
        val(c): start(c)
        for c in pattern.named_children
        if c.type == "shorthand_property_identifier_pattern"
    }


def forwarding(root, edits):
    """Only report local delegates with a matching consumer, never infer an external contract."""
    for cls in walk(root):
        if cls.type != "class_body":
            continue
        methods = {
            field(c): c
            for c in cls.named_children
            if c.type == "method_definition"
            and not c.has_error
            and c.child_by_field_name("body")
        }
        for name, node in methods.items():
            params = object_parameters(node)
            if not params:
                continue
            body = node.child_by_field_name("body")
            statements = [s for s in body.named_children if s.type != "comment"]
            if len(statements) != 1 or statements[0].type != "return_statement":
                continue
            calls = [t for t in walk(body) if t.type == "call_expression"]
            if len(calls) != 1:
                continue
            call = calls[0]
            target = field(call, "function")
            if not target.startswith("this."):
                continue
            other = methods.get(target[5:])
            if not other or other == node:
                continue
            args = call.child_by_field_name("arguments")
            if (
                not args
                or len(args.named_children) != 1
                or args.named_children[0].type != "object"
            ):
                continue
            entries = args.named_children[0].named_children
            if any(
                t.type not in ("pair", "shorthand_property_identifier", "comment")
                for t in entries
            ):
                continue
            possible = object_parameters(other)
            consumer = other.child_by_field_name("body")
            for key, line in params.items():
                if line not in edits or key not in possible:
                    continue
                if re.search(r"\b" + re.escape(key) + r"\b", val(body)):
                    continue
                if not re.search(r"\b" + re.escape(key) + r"\b", val(consumer)):
                    continue
                yield (
                    "delegate.argument",
                    line,
                    "功能",
                    f"{name} 接收 {key}，但调用 {target} 时遗漏了这个参数。调用方即使提供了值，下游也只能按未指定该条件的路径处理。请把 {key} 一并传入，并测试显式传值和省略两种情况。",
                )


def object_history(root, edits):
    """Compare selected state from the same receiver before and after its bulk write."""
    for scope in walk(root):
        if scope.type != "statement_block":
            continue
        rows = scope.named_children
        for i in range(3, len(rows)):
            before, update, after, consume = rows[i - 3 : i + 1]
            if after.type != "lexical_declaration" or start(after) not in edits:
                continue
            match = re.match(
                r"const\s+(\w+)\s*=\s*await\s+([\w.]+)\.findMany\(", val(before)
            )
            if not match:
                continue
            initial, receiver = match.groups()
            second = re.match(
                r"const\s+(\w+)\s*=\s*await\s+" + re.escape(receiver) + r"\.findMany\(",
                val(after),
            )
            if not second or not val(update).startswith(
                f"await {receiver}.updateMany("
            ):
                continue
            mapped = re.search(
                r"\b" + re.escape(second[1]) + r"\.map\(\((\w+)\)\s*=>", val(consume)
            )
            if not mapped:
                continue
            if not all(initial + ".map(" in val(t) for t in (update, after)):
                continue
            for pair in walk(consume):
                if pair.type != "pair" or start(pair) not in edits:
                    continue
                prop = field(pair, "key")
                if not re.fullmatch(r"old[A-Z]\w*", prop):
                    continue
                attr = prop[3].lower() + prop[4:]
                if field(pair, "value") != mapped[1] + "." + attr:
                    continue
                if not all(
                    re.search(r"\b" + attr + r"\s*:\s*true\b", val(t))
                    for t in (before, after)
                ):
                    continue
                if not re.search(
                    r"\bdata\s*:\s*\{[^{}]*\b" + attr + r"\s*:", val(update)
                ):
                    continue
                yield (
                    "history.after_write",
                    start(pair),
                    "功能",
                    f"{prop} 读取了批量写入后重新查询的 {second[1]}。当 {attr} 发生变化时，记录的旧值会变成新值。请从更新前的 {initial} 按记录标识取原值。",
                )


def swift_lifecycle(source, old, edits, rules):
    if "tearDown" in source:
        root = Parser(language(".swift")).parse(source.encode()).root_node
        for t in walk(root):
            if (
                t.type != "function_declaration"
                or field(t) != "tearDown"
                or t.has_error
            ):
                continue
            content = val(t)
            if "super.tearDown(" not in content or "defer" in content:
                continue
            for n, s in edits.items():
                if start(t) <= n <= t.end_point.row and s.strip() == "return":
                    suffix = "\n".join(source.split("\n")[n : t.end_point.row + 1])
                    if "super.tearDown(" in suffix and not re.search(
                        r"\b(?:func|return|super\.tearDown)\b",
                        "\n".join(source.split("\n")[start(t) : n - 1]),
                    ):
                        yield (
                            "test.cleanup",
                            n,
                            "功能",
                            "此分支提前结束 tearDown，导致后续的 super.tearDown() 无法运行，测试间可能残留上次状态。请只跳过分支专属的操作，让所有分支都执行公共清理。",
                        )
    if "ios11" in rules and re.search(r":\s*\w*TestCase\b", source):
        for n, s in edits.items():
            method = re.match(r"\s*public func (\w+)\(", s)
            if not method or method[1].startswith("test"):
                continue
            if re.search(r"(?m)^\s*func " + re.escape(method[1]) + r"\(", old):
                yield (
                    "test.visibility",
                    n,
                    "格式",
                    "这里把 XCTest 内部的辅助方法改成了 public，扩大了测试实现的可见范围。若仅由本测试类调用，请设为 private 或保留原来的模块访问级别。",
                )


def repository_conventions(f, src, old, edits, rules):
    path = f["filename"]
    if path.endswith((".ts", ".tsx")):
        if "web5" in rules and (
            path.endswith((".output.ts", ".schema.ts"))
            or path.rsplit("/", 1)[-1] == "types.ts"
        ):
            for n, line in edits.items():
                if re.match(
                    r"^\s*(?:static (?:async )?\w+|export function \w+)\(", line
                ):
                    body = "\n".join(src.split("\n")[n - 1 : n + 16])
                    if re.search(
                        r"return [\w.]+\.(?:replace|trim)\(|throw new Error\(", body
                    ):
                        yield (
                            "types.logic",
                            n,
                            "格式",
                            "类型或输出结构文件中新加入了可执行的转换或校验逻辑，调用者无法只依赖数据声明。请按项目的分层约定，将转换移到处理层，校验交给对应的 schema。",
                        )
        if (
            "js18" in rules
            and path.endswith(".tsx")
            and old.count("='") > old.count('="')
        ):
            root = Parser(language(".tsx")).parse(src.encode()).root_node
            for t in walk(root):
                n = start(t)
                if (
                    t.type == "jsx_attribute"
                    and n in edits
                    and re.match(r'^\w+="[^"\x27]*"$', val(t))
                ):
                    yield (
                        "jsx.quotes",
                        n,
                        "格式",
                        "新增 JSX 属性用了双引号。按项目的单引号约定及此文件原有的主要写法，请把不含单引号的属性值改用单引号。",
                    )
    if path.endswith(".rs") and "rs3" in rules:
        for n, line in edits.items():
            if len(line) > 100 and re.match(r"^\s*let \w+[^=]*=.+\)\.expect\(", line):
                yield (
                    "rust.width",
                    n,
                    "格式",
                    f"这条链式调用有 {len(line)} 列，超过项目规定的 100 列。请将 expect 调用移到续行。",
                )


def pending_ui(root, edits):
    """Require a newly destructured request flag and both list rendering and a submit action."""
    for node in walk(root):
        if node.type != "variable_declarator" or start(node) not in edits:
            continue
        binds = node.child_by_field_name("name")
        rhs = node.child_by_field_name("value")
        if (
            not binds
            or binds.type != "object_pattern"
            or not rhs
            or rhs.type != "call_expression"
            or not field(rhs, "function").startswith("use")
        ):
            continue
        keys = [
            val(t)
            for t in binds.named_children
            if t.type == "shorthand_property_identifier_pattern"
        ]
        scope = node.parent.parent
        if not scope or scope.type != "statement_block":
            continue
        body = val(scope)
        for key in ("isPending", "isLoading"):
            if key not in keys or len(re.findall(r"\b" + key + r"\b", body)) != 1:
                continue
            lists = [name for name in keys if name + ".map(" in body]
            if not lists or not re.search(
                r"<Button\s+onClick=\{handle(?:Save|Submit)\}", body
            ):
                continue
            if re.search(
                r"\b(?:isFetching|isSaving|showLoader)\b|<(?:Skeleton|Spinner)\b", body
            ):
                continue
            yield (
                "ui.loading",
                start(node),
                "功能",
                f"{field(rhs, 'function')} 返回 {key}，但组件没有使用它。请求尚未完成时仍会展示 {lists[0]} 并允许保存，用户可能提交旧列表。请给加载中的列表显示等待状态，并暂时禁用保存。",
            )
