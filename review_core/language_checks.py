"""Position-aware checks. Only File.flag can turn evidence into an inline finding."""

import ast
import itertools
import re
from functools import lru_cache
from importlib import import_module

from tree_sitter import Language, Parser

GRAMMARS = {
    ".cs": "c_sharp",
    ".swift": "swift",
    ".rs": "rust",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".c": "c",
    ".h": "c",
}


@lru_cache
def language(ext):
    package = import_module("tree_sitter_" + GRAMMARS[ext])
    return Language(
        getattr(
            package,
            {".ts": "language_typescript", ".tsx": "language_tsx"}.get(ext, "language"),
        )()
    )


def walk(root):
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type == "ERROR":
            continue
        yield node
        stack.extend(reversed(node.named_children))


def start(node):
    return node.start_point.row + 1


def val(node):
    return node.text.decode() if node else ""


def field(node, key="name"):
    return val(node.child_by_field_name(key))


def docs(f, n, marker):
    depth = 0
    for s in reversed(f.before(n, 40).splitlines()):
        # Rust attributes can span many lines between a doc comment and the item.
        if f.ext == ".rs" and (depth or s.rstrip().endswith("]")):
            depth += s.count("]") - s.count("[")
            if depth > 0 or s.strip().startswith("#["):
                continue
        s = s.strip()
        if s.startswith(marker):
            return True
        if not s.startswith(("#[", "[", "@", "//")):
            break
    return False


def javascript(f, root):
    path = f.path
    for t in walk(root):
        n = start(t)
        if n not in f.add or t.has_error:
            continue
        ty = t.type
        if ty == "variable_declaration" and val(t).startswith("var "):
            f.flag("js20", n, "此处使用了 var，请根据是否重新赋值改为 let 或 const。")
        if ty == "binary_expression" and field(t, "operator") in ("==", "!="):
            f.flag(
                "js21", n, "此处使用宽松相等运算符，请确认操作数类型后改用 === 或 !==。"
            )
        if (
            ty == "string"
            and t.parent.type != "jsx_attribute"
            and val(t).startswith('"')
            and "'" not in val(t)
        ):
            f.flag("js18", n, "请把此处双引号字符串改为项目统一的单引号写法。")
        if (
            ty
            in (
                "expression_statement",
                "variable_declaration",
                "lexical_declaration",
                "import_statement",
                "return_statement",
                "throw_statement",
            )
            and t.parent.type in ("program", "statement_block")
            and not val(t).rstrip().endswith(";")
        ):
            f.flag("js19", t.end_point.row + 1, "这条语句末尾缺少显式分号，请补齐。")
        if ty in ("jsx_opening_element", "jsx_self_closing_element"):
            attr = [a for a in t.named_children if a.type == "jsx_attribute"]
            names = [val(a.named_children[0]) for a in attr if a.named_children]
            if any(a.type == "jsx_expression" for a in t.named_children):
                continue
            if field(t) == "button" and "type" not in names:
                f.flag(
                    "js13",
                    n,
                    "请显式指定 button 的 type，按用途选择 button 或 submit。",
                )
            keys = [
                (
                    0 if a in ("key", "ref") else 2 if re.match("on[A-Z]", a) else 1,
                    a.lower(),
                )
                for a in names
            ]
            if any(
                a > b and not (a[0] == b[0] == 0) for a, b in itertools.pairwise(keys)
            ):
                f.flag(
                    "js12",
                    n,
                    "请将 key 和 ref 前置，普通 JSX 属性按字母排序，回调放到最后。",
                )
        if ty == "jsx_attribute" and re.fullmatch(r"key=\{(?:index|idx|i)\}", val(t)):
            parent = t.parent
            while parent and parent.type != "arrow_function":
                parent = parent.parent
            if parent and re.match(r"\(\w+,\s*(?:index|idx|i)\)", val(parent)):
                f.flag("js14", n, "请用稳定的记录 ID 替换作为 key 的数组下标。")
        if ty == "call_expression":
            fun = field(t, "function")
            if fun.startswith("console.") and not re.search(
                r"(__tests__|\.spec\.|\.test\.)", path
            ):
                for rule in ["js22", "py25"]:
                    f.flag(rule, n, "请移除新增的 console 调用或改用项目日志接口。")
            if fun.startswith("jest."):
                f.flag("web8", n, "测试使用了 Jest API，请改为 Vitest 的 vi 接口。")
        if ty == "predefined_type" and val(t) == "any":
            f.flag("py9", n, "请将显式 any 改为具体类型，或用 unknown 并在使用前收窄。")
        if ty == "interface_declaration" and not path.endswith(".d.ts"):
            f.flag("py10", n, "项目统一使用 type，请把这个 interface 改为类型别名。")
        if (
            ty == "jsx_text"
            and re.search(r"[a-zA-Z]{2,} [a-zA-Z]{2,}", val(t))
            and not re.search(r"(spec|stories|test)\.", path)
        ):
            f.flag(
                "py11",
                n,
                "此处直接渲染英文文案，请在 en-US 语言包定义键并用 useTranslation 读取。",
            )
        if (
            ty == "member_expression"
            and val(t) == "process.env"
            and not re.search(r"config|env|scripts/|test|\.spec\.", path, re.IGNORECASE)
        ):
            f.flag(
                "web7", n, "业务代码直接读取 process.env，请改用统一配置模块导出的值。"
            )
        if (
            ty == "export_statement"
            and re.match(r"export\s+default\b", val(t))
            and not re.match(
                r"apps/web/app/(?:.*/)?(?:page|layout)\.tsx$|apps/web/app/pages/.*\.tsx$",
                path,
            )
        ):
            f.flag(
                "web4",
                n,
                "该文件不在页面和布局文件的豁免范围，请将默认导出改为命名导出。",
            )
        if ty == "import_statement":
            package = path.split("/")[1] if path.startswith("packages/") else ""
            target = (
                field(t, "source").strip("'\"").removeprefix("@calcom/").split("/")[0]
            )
            if target in {
                "lib": ["features", "trpc", "app-store"],
                "app-store": ["features", "trpc"],
                "features": ["trpc"],
                "trpc": ["web"],
            }.get(package, []):
                f.flag(
                    "web2",
                    n,
                    f"禁止从 {package} 直接导入 {target}，请将共享依赖下沉或改用注入。",
                )
        if ty == "class_declaration":
            name = field(t)
            if (
                name.endswith(("Repository", "Service"))
                and (
                    f.base != name + ".ts"
                    or (name.endswith("Repository") and not name.startswith("Prisma"))
                )
                and not re.search(r"\.(test|spec)\.", path)
            ):
                f.flag(
                    "web1",
                    n,
                    "文件名和导出类应同名。仓储使用 Prisma<Entity>Repository.ts，服务使用 <Entity>Service.ts。",
                )
            if re.search(r"class \w+Error extends Error\b", val(t)):
                f.flag(
                    "web10",
                    n,
                    "该异常直接继承 Error，请改用项目错误基类并提供类型化错误码。",
                )
        if (
            ty == "new_expression"
            and field(t, "constructor") == "Error"
            and t.parent.type == "throw_statement"
            and not re.search(r"(spec|test|mock|scripts/)", path, re.IGNORECASE)
        ):
            f.flag("web10", n, "请把直接抛出的 Error 改为带有明确错误码的项目异常。")


def python_checks(f):
    try:
        tree = ast.parse(f.src)
    except (SyntaxError, ValueError, RecursionError):
        return
    prod = not re.search(r"(^|/)(tests?/|test_)|_test\.py", f.path)
    annotated = False
    for a in ast.walk(tree):
        n = getattr(a, "lineno", None)
        if isinstance(a, (ast.AnnAssign, ast.arg)) and a.annotation is not None:
            annotated = True
        if isinstance(a, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotated |= a.returns is not None
            args = a.args
            params = (
                args.posonlyargs
                + args.args
                + args.kwonlyargs
                + [args.vararg, args.kwarg]
            )
            missing = [
                v.arg
                for v in params
                if v and v.arg not in ("self", "cls") and v.annotation is None
            ]
            if not a.returns:
                missing.append("返回值")
            changed = [
                i
                for i in range(n, a.body[0].lineno + 1)
                if i in f.add and (i == n or i < a.body[0].lineno)
            ]
            if (
                changed
                and missing
                and (
                    n in f.add
                    or any(v and v.arg in missing and v.lineno in f.add for v in params)
                )
            ):
                f.flag(
                    "py1",
                    changed[0],
                    f"请为 {a.name} 的{'、'.join(missing[:5])}补充类型标注。",
                )
            if any(
                re.match(r"\w*router\.(get|post|patch|put|delete)\(", ast.unparse(d))
                for d in a.decorator_list
            ) and not ast.get_docstring(a):
                f.flag(
                    "flow5",
                    n,
                    "请给新增的路由函数补充描述用途和响应的文档字符串。",
                    "注释",
                )
            if any(
                "field_validator(" in ast.unparse(d) for d in a.decorator_list
            ) and re.search(r"\binfo\.data\b", ast.unparse(a)):
                f.flag(
                    "flow8",
                    n,
                    "这里从 info.data 读取其他字段，请将跨字段校验移到 model_validator。",
                )
            if re.fullmatch(r"[a-z_]\w*[A-Z]\w*", a.name):
                f.flag("py16", n, "函数名包含大写字母，请改用 snake_case。")
        if n not in f.add:
            continue
        if isinstance(a, ast.Subscript) and ast.unparse(a.value).split(".")[-1] in (
            "List",
            "Dict",
            "Set",
            "Tuple",
            "Optional",
            "Union",
            "FrozenSet",
            "Type",
        ):
            f.flag(
                "py4", n, "请把旧式泛型或联合类型改为 Python 3.12 的内建泛型和 | 语法。"
            )
        if isinstance(a, ast.Call) and prod:
            fn = ast.unparse(a.func)
            if fn == "print":
                f.flag("py3", n, "生产代码直接调用了 print，请通过模块级 logger 输出。")
            if fn in ("logging.getLogger", "getLogger"):
                f.flag(
                    "flow3", n, "请通过项目 get_logger 工厂获取带类型标注的 logger。"
                )
            if fn in ("os.getenv", "os.environ.get") and not f.path.startswith(
                "api/configs/"
            ):
                f.flag("py13", n, "请通过 configs 模块获取配置，避免直接读取环境变量。")
        if isinstance(a, ast.Assign) and prod:
            if (
                isinstance(a.value, ast.Call)
                and ast.unparse(a.value.func).endswith("get_logger")
                and ast.unparse(a.targets[0]) == "logger"
            ):
                f.flag(
                    "flow3",
                    n,
                    "请为 get_logger 的返回变量添加 logging.Logger 类型标注。",
                )
            if isinstance(a.value, ast.Call) and ast.unparse(a.value.func) in (
                "Session",
                "db.sessionmaker",
            ):
                f.flag(
                    "py6", n, "请用 with Session(...) as session 管理该会话的生命周期。"
                )
        if (
            isinstance(a, ast.Raise)
            and prod
            and isinstance(a.exc, ast.Call)
            and ast.unparse(a.exc.func) == "Exception"
        ):
            f.flag("py15", n, "请将通用 Exception 替换成业务层可区分的领域异常。")
    if (
        annotated
        and f.path.startswith("src/")
        and (f.new or 1 in f.add)
        and not any(
            isinstance(a, ast.ImportFrom)
            and a.module == "__future__"
            and any(v.name == "annotations" for v in a.names)
            for a in tree.body
        )
    ):
        f.flag(
            "flow1",
            f.first,
            "此模块使用类型注解，请在普通导入前加入 from __future__ import annotations。",
        )
    for fn in tree.body:
        if not isinstance(fn, ast.AsyncFunctionDef) or fn.name.startswith("_"):
            continue
        if "-@sync_compatible" not in f.patch:
            continue
        aliases = [
            v
            for v in tree.body
            if isinstance(v, ast.Assign)
            and isinstance(v.value, ast.Name)
            and v.value.id == fn.name
        ]
        for alias in aliases:
            if not any("sync_compatible" in ast.unparse(a) for a in fn.decorator_list):
                f.flag(
                    "flow7",
                    alias.lineno,
                    "原有同步兼容装饰器已被移除。直接把异步函数赋给旧入口会让同步调用得到协程，请提供同步包装。",
                    "功能",
                )
    length = len(f.src.splitlines())
    previous = (
        length - len(f.add) + sum(l.startswith("-") for l in f.patch.splitlines())
    )
    if f.path.startswith("api/") and previous <= 800 < length:
        f.flag(
            "py5",
            f.first,
            f"本次变更后文件达到 {length} 行，超过 800 行，请按职责拆分模块。",
        )


def csharp(f, root):
    tests = "test" in f.path.lower()
    library = not tests and not re.search(
        r"sample|example|benchmark|template", f.path, re.IGNORECASE
    )
    for t in walk(root):
        n = start(t)
        if t.has_error:
            continue
        ty = t.type
        if ty == "namespace_declaration":
            f.flag("cs2", n, "请用分号结尾的文件作用域 namespace 替换块级声明。")
        if ty == "method_declaration":
            name = t.child_by_field_name("name")
            if not name:
                continue
            n = start(name)
            head = val(t).split("(" + field(t, "parameters").lstrip("("), 1)[0]
            test = re.search(r"\[\s*(?:\w*Fact|\w*Theory)\b", head)
            if test:
                body = t.child_by_field_name("body")
                if body and n in f.add:
                    comments = "\n".join(
                        val(c) for c in walk(body) if c.type == "comment"
                    )
                    missing = [
                        a
                        for a in ["Arrange", "Act", "Assert"]
                        if not re.search(
                            r"(?im)//\s*(?:(?:Act|Arrange)\s*(?:&|and|/)\s*)?"
                            + a
                            + r"\b",
                            comments,
                        )
                    ]
                    if missing:
                        f.flag(
                            "cs6",
                            n,
                            "测试缺少明确的 "
                            + "、".join(missing)
                            + " 分段注释，请在对应步骤前补齐，可合并 Act 与 Assert。",
                            "注释",
                        )
            if (
                re.fullmatch(
                    r"(?:System\.Threading\.Tasks\.)?Task(?:<.+>)?", field(t, "returns")
                )
                and not val(name).endswith("Async")
                and "override " not in head
            ):
                f.flag(
                    "cs8",
                    n,
                    "返回 Task 的方法名应以 Async 结尾，请同步修改声明与调用。",
                )
            if library and "public " in head and "override " not in head:
                if not docs(f, start(t), "///") and not tests:
                    f.flag(
                        "cs7",
                        n,
                        "请给新公开的方法补充 XML 文档，至少说明 summary、参数与返回值。",
                        "注释",
                    )
                if "async " in head and "CancellationToken" not in field(
                    t, "parameters"
                ):
                    f.flag(
                        "cs10",
                        n,
                        "请给公开异步方法增加 CancellationToken 参数并传给下游调用。",
                    )
        if ty == "class_declaration":
            head = val(t).split("{")[0]
            if (
                re.search(r"\binternal\b", head)
                and not re.search(r"\b(?:sealed|abstract|partial|static)\b", head)
                and not re.search(r"\b(?:virtual|protected)\b", val(t))
                and not re.search(r":\s*" + re.escape(field(t)) + r"\b", f.src)
            ):
                f.flag(
                    "cs14",
                    n,
                    "这个 internal 实现类未见继承扩展点，如无需派生请标为 sealed。",
                )
        if (
            ty == "constructor_declaration"
            and library
            and re.fullmatch(
                r"\{\s*(?:(?:this\.)?_?\w+\s*=\s*\w+;\s*)+\}", field(t, "body")
            )
            and len([c for c in t.parent.named_children if c.type == ty]) == 1
        ):
            f.flag(
                "cs11", n, "构造函数只执行字段赋值，请用主构造函数和字段初始化器表达。"
            )
        if (
            ty == "field_declaration"
            and re.match(r"(private|internal) ", val(t))
            and not re.search(r"\b(static|const)\b", val(t))
        ):
            for decl in walk(t):
                if decl.type == "variable_declarator" and not re.match(
                    "^_[a-z]", field(decl)
                ):
                    f.flag(
                        "cs3",
                        start(decl),
                        "请给私有或内部实例字段使用 _camelCase 命名。",
                    )
        if (
            ty == "await_expression"
            and library
            and ".ConfigureAwait(" not in val(t)
            and ".Yield()" not in val(t)
        ):
            f.flag(
                "cs9",
                n,
                "库代码直接等待任务，请根据项目约定使用 ConfigureAwait(false)。",
            )
        if (
            ty == "throw_statement"
            and t.parent
            and re.search(r"throw new ArgumentNullException\(", val(t))
            and "== null" in f.before(n, 3)
        ):
            f.flag(
                "cs4",
                n,
                "请用 ArgumentNullException.ThrowIfNull 简化这里的空参数检查。",
            )
        if ty in (
            "if_statement",
            "for_statement",
            "foreach_statement",
            "while_statement",
        ):
            body = t.child_by_field_name(
                "consequence" if ty == "if_statement" else "body"
            )
            if body and body.type != "block":
                f.flag("cs17", n, "控制流语句的单行分支也要加花括号。")
        if (
            ty in ("block", "declaration_list")
            and t.parent.type
            not in ("lambda_expression", "anonymous_method_expression")
            and f.lines[n - 1][: t.start_point.column].strip()
        ):
            f.flag("cs18", n, "请按 Allman 样式将左花括号移到下一行。")


def swift(f, root):
    for t in walk(root):
        if t.has_error:
            continue
        ty = t.type
        n = start(t)
        if n not in f.add:
            continue
        head = val(t).split("{", 1)[0]
        if ty in (
            "function_declaration",
            "property_declaration",
            "class_declaration",
        ) and (
            re.search(r"\bpublic\b", head)
            and not docs(f, n, "///")
            and "override " not in head
        ):
            f.flag(
                "ios14",
                n,
                "请为公开声明补充 /// 文档注释，说明用途与调用约束。",
                "注释",
            )
        if (
            ty in ("function_declaration", "property_declaration")
            and t.parent.type == "class_body"
            and not re.search(
                r"\b(public|open|internal|private|fileprivate|override|package)\b", head
            )
            and not re.search(
                r"protocol |private (?:final )?(?:class|struct|extension)|final private class",
                val(t.parent.parent).split("{", 1)[0],
            )
        ):
            f.flag(
                "ios11",
                n,
                "该成员依赖默认访问级别，请根据用途显式标明 private、internal 或 public。",
            )
        if (
            ty == "class_declaration"
            and re.search(r"\bclass\s+\w+", head)
            and not re.search(r"\b(final|open|Base\w*)\b", head)
            and not re.search(r":\s*" + re.escape(field(t)) + r"\b", f.src)
        ):
            f.flag("ios12", n, "这个类没有声明继承扩展点，若无需派生请加 final。")
        if ty == "navigation_expression" and val(t) in (
            "FileManager.default",
            "NotificationCenter.default",
            "UIApplication.shared",
            "UserDefaults.standard",
            "UIDevice.current",
            "UIPasteboard.general",
        ):
            f.flag(
                "ios8", n, "请通过可注入的协议访问系统服务，避免在此直接依赖系统单例。"
            )
        if (
            ty == "function_declaration"
            and re.search(r"\bfunc test\w+\(", head)
            and not f.base.endswith(("Tests.swift", "Test.swift"))
            and "XCTestCase" in f.src
        ):
            f.flag(
                "ios10",
                n,
                "包含 XCTest 用例的文件名应以 Test.swift 或 Tests.swift 结尾。",
            )
    if (
        f.new
        and len(f.lines) > 45
        and "MARK:" not in f.src
        and "func " in f.src
        and re.search(r"\b(?:let|var) ", f.src)
    ):
        f.flag(
            "ios3",
            f.first,
            "请用 // MARK: 标出属性、初始化和方法等不同代码段。",
            "注释",
        )


def rust(f, root):
    for t in walk(root):
        n = start(t)
        if n not in f.add or t.has_error:
            continue
        ty = t.type
        if (
            ty
            in (
                "function_item",
                "struct_item",
                "enum_item",
                "mod_item",
                "type_item",
                "trait_item",
                "const_item",
                "field_declaration",
            )
            and val(t).startswith("pub ")
            and not docs(f, n, "///")
            and "#[doc" not in f.before(n, 3)
            and not re.search("examples/|tests/|fixtures/", f.path)
        ):
            f.flag(
                "rs7",
                n,
                "请为新增的公开 API 补充 /// 文档注释，说明用途和使用条件。",
                "注释",
            )
        if ty == "arguments":
            for a, b in itertools.pairwise(t.named_children):
                if a.end_point.row != b.start_point.row:
                    continue
                gap = f.lines[a.end_point.row].encode()[
                    a.end_point.column : b.start_point.column
                ]
                if re.fullmatch(b", *", gap) and gap != b", ":
                    f.flag(
                        "rs3",
                        start(b),
                        "请将调用参数之间的空白统一为逗号后一个空格，与 rustfmt 对齐。",
                    )
        if (
            ty == "function_item"
            and re.search(r"pub fn \w+\(mut self[,)]", val(t))
            and field(t, "return_type") == "Self"
            and "#[must_use" not in f.before(n, 14)
        ):
            f.flag(
                "rs10",
                n,
                "此构建方法消耗 self 并返回新的 Self，请标注 #[must_use] 提醒调用方使用返回值。",
            )
        if (
            ty == "call_expression"
            and field(t, "function").endswith(".expect")
            and re.search(r"(?:parse|from_str|validator_for)\(", val(t))
            and not re.search("tests?/|examples?/", f.path)
        ):
            f.flag(
                "rs16",
                n,
                "解析或校验失败时 expect 会触发 panic，请返回 Result 并传递原始错误。",
            )
        if ty == "enum_item" and "Error" in field(t):
            if val(t).startswith("pub ") and "#[non_exhaustive]" not in f.before(n):
                f.flag(
                    "rs9",
                    n,
                    "请给公开错误枚举加 #[non_exhaustive]，为后续新增变体保留兼容性。",
                )
            if not re.search(r"derive\(.*Error", f.before(n)):
                f.flag(
                    "rs8",
                    n,
                    "请使用 thiserror 的 Error 派生宏和各变体的 error 属性定义错误。",
                )
        if ty == "impl_item" and field(t, "trait") in (
            "std::error::Error",
            "core::error::Error",
        ):
            f.flag("rs8", n, "请改用 thiserror 派生宏统一定义错误及错误消息。")
        if ty == "unsafe_block" and not re.search(
            r"(?i)(//|/\*).*(safety|safe because|safe to|invariant)",
            f.before(n, 4) + "\n" + val(t)[:140],
        ):
            f.flag(
                "rs15",
                n,
                "请在 unsafe 块前写明 SAFETY 依据，说明调用方保证的前提。",
                "注释",
            )
        if (
            ty == "call_expression"
            and re.search(r"\.(?:unwrap|expect)$", field(t, "function"))
            and not re.search(r"/test|/example", f.path)
        ):
            parent = t.parent
            while parent and parent.type != "function_item":
                parent = parent.parent
            if (
                parent
                and "Result<" in field(parent, "return_type")
                and "#[test]" not in f.before(start(parent), 3)
            ):
                f.flag(
                    "rs16",
                    t.end_point.row + 1,
                    "此函数已返回 Result，请通过 ? 或显式错误转换传播失败，避免直接 panic。",
                )
        if (
            ty == "function_item"
            and re.search(r"#\[test\]\s*$", f.before(n, 2))
            and t.parent.type == "source_file"
        ):
            f.flag("rs12", n, "单元测试应放在标有 #[cfg(test)] 的 mod tests 中。")


def inspect_file(f, swiftlint):
    ext = f.ext
    if f.path.endswith((".verified.cs", ".generated.cs")) or (
        f.src and "<auto-generated" in f.src[:512]
    ):
        return
    if ext == ".sh" and f.new and f.src:
        indents = [
            len(s) - len(s.lstrip(" "))
            for s in f.add.values()
            if s.strip() and s.startswith(" ")
        ]
        if len(indents) > 3 and all(n % 4 == 0 for n in indents):
            first = next(
                n for n, s in f.add.items() if s.startswith("    ") and s.strip()
            )
            f.flag(
                "rs6",
                first,
                "新增脚本以四个空格为缩进单位，项目 EditorConfig 规定每级两个空格。",
            )
    if f.new and f.src:
        if ext == ".cs" and not f.src.startswith(
            "// Licensed to the .NET Foundation under one or more agreements.\n// The .NET Foundation licenses this file to you under the MIT license."
        ):
            f.flag(
                "cs1",
                1,
                "请在新 C# 文件顶部补齐规定的两行 .NET Foundation MIT 许可声明。",
                "注释",
            )
        if ext == ".swift" and not re.search(
            r"Mozilla Public\s*(?://\s*)?License", f.src[:300]
        ):
            f.flag(
                "ios1",
                1,
                "请为新的 Swift 文件补充标准 Mozilla Public License 文件头。",
                "注释",
            )
        if (
            ext in (".rs", ".ts", ".js") or f.path.startswith(".github/workflows/")
        ) and (
            "SPDX-License-Identifier" not in f.src[:500]
            or "Copyright" not in f.src[:500]
        ):
            f.flag(
                "rs1", 1, "请在新文件顶部同时声明项目版权和 SPDX 许可证标识。", "注释"
            )
        if (
            ext in (".c", ".h")
            and f.path.startswith("src/")
            and "Licensed under your choice" not in f.src[:1800]
        ):
            f.flag("c1", 1, "请在新文件头部加入 Redis 的三许可证声明。", "注释")
        if ext == ".h" and not re.search(
            r"#ifndef\s+(__\w+_H)\s+#define\s+\1\b", f.src
        ):
            f.flag("c3", 1, "请补上以双下划线开头、_H 结尾的成对头文件保护宏。")
        if (
            ext == ".tsx"
            and "/components/" in f.path
            and "." not in f.base[:-4]
            and f.base != "index.tsx"
            and re.search(r"export (?:default )?(?:const|function) [A-Z]", f.src)
            and f.path[:-4] + ".test.tsx" not in f.paths
        ):
            f.flag(
                "flow10",
                1,
                "本次新增组件未同时提交同目录的 .test.tsx 文件。若该路径还没有对应测试，请补上。",
            )
    if re.search(r"[^a-z0-9.-]", f.base):
        if f.path.startswith("ghost/i18n/"):
            f.flag(
                "js10",
                f.first,
                "国际化文件名只允许小写字母、数字、点和连字符，请改为 kebab-case。",
            )
        if f.path.startswith("apps/admin-x-"):
            f.flag("js11", f.first, "请将此管理端文件改为 kebab-case 文件名。")
    if (
        ext in (".ts", ".tsx")
        and re.search(r"\.(service|repository)\.ts$", f.base)
        and f.new
    ):
        f.flag(
            "web1",
            1,
            "请将服务或仓储文件改为与类名一致的 PascalCase 名称，仓储类还需加 Prisma 前缀。",
        )
    if (
        ext == ".swift"
        and swiftlint
        and not any(
            f.path == p or f.path.startswith(p + "/") for p in swiftlint["exclude"]
        )
    ):
        for n, s in f.add.items():
            if (
                len(s) > 125
                and not re.search(r"https?://|\\\(|swiftlint:", s)
                and not (
                    f.src and "swiftlint:disable" in f.src and "line_length" in f.src
                )
            ):
                f.flag(
                    "ios2",
                    n,
                    f"该行有 {len(s)} 个字符，超过 SwiftLint 的 125 字符阈值，请拆行。",
                )
    for n, s in f.add.items():
        if ext == ".cs" and re.search(
            r"^\s*(?:using Microsoft\.VisualStudio\.TestTools\.UnitTesting;|\[(TestMethod|TestClass|TestFixture)\])",
            s,
        ):
            f.flag(
                "cs19",
                n,
                "测试引入了其他测试框架，请使用项目规定的 xUnit 和 Fact 或 Theory 标记。",
            )
        if (
            ext == ".h"
            and re.match(r"#ifndef\s+_\w+_H\b", s)
            and not s.startswith("#ifndef __")
            and "#define " + s.split()[1] in f.add.get(n + 1, "")
        ):
            f.flag(
                "c3",
                n,
                "头文件保护宏仅以单下划线开头，请同步将 ifndef 和 define 改为双下划线前缀。",
            )
        if (
            ext == ".swift"
            and re.match(r"^\s*(?:public )?class \w+", s)
            and ("-" + s.replace("class ", "final class ", 1)) in f.patch
        ):
            f.flag(
                "ios12",
                n,
                "本次删除了类的 final 限定，若无新增的继承需求，请保留原限定。",
            )
        if (
            ext in (".md", ".mdx", ".sh", ".yml", ".yaml", ".json")
            or (
                ext in (".js", ".jsx", ".ts", ".tsx")
                and s.strip().startswith(("//", "/*", "*"))
                and not re.search(
                    r"(?i)(avoid|instead of|never|do not|don't|not use)", s
                )
            )
        ) and re.search(r"\b(?:npm|pnpm) (?:install|i|run|add|remove|ci)\b", s):
            f.flag(
                "js23",
                n,
                "包管理示例使用了其他包管理器，请按仓库约定改用 Yarn v1 的对应命令。",
                "注释"
                if s.strip().startswith(("//", "/*", "*")) or ext in (".md", ".mdx")
                else "格式",
            )
        if (
            ext in (".ts", ".tsx")
            and f.path.startswith("ui-v2/")
            and s.startswith("  ")
            and s.strip()
        ):
            f.flag(
                "flow9", n, "请将行首缩进改为制表符，保持与 ui-v2 的 Biome 配置一致。"
            )
        if ext in (".sh", ".rs", ".ts", ".toml") and s.rstrip(" \t") != s:
            f.flag("rs6", n, "请按 EditorConfig 约定清除行末的多余空白。")
    if not f.src or len(f.src) > 1_000_000:
        return
    if ext == ".py":
        python_checks(f)
    if ext not in GRAMMARS:
        return
    root = Parser(language(ext)).parse(f.src.encode()).root_node
    if ext in (".c", ".h") and f.path.startswith("src/"):
        for t in walk(root):
            if (
                t.type == "declaration"
                and start(t) in f.add
                and t.parent.type == "compound_statement"
            ):
                match = re.fullmatch(
                    r"(?:int|size_t|long|unsigned|double)\s+([a-zA-Z_]\w*)\s*=\s*[0-9]+;",
                    val(t),
                )
                if (
                    match
                    and len(re.findall(r"\b" + match[1] + r"\b", val(t.parent))) == 1
                ):
                    f.flag(
                        "c4",
                        start(t),
                        "新增局部变量在当前块内没有引用，会触发未使用变量警告。请删除它以符合 -Werror 要求。",
                    )
            if t.type == "call_expression" and field(t, "function") in (
                "malloc",
                "free",
                "realloc",
                "calloc",
            ):
                f.flag(
                    "c2",
                    start(t),
                    "这里直接使用标准库内存管理函数，请改为 Redis 的 z 系列封装。",
                )
    elif ext == ".cs":
        csharp(f, root)
    elif ext == ".swift":
        swift(f, root)
    elif ext == ".rs":
        rust(f, root)
    elif ext not in (".c", ".h"):
        javascript(f, root)
