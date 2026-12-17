"""Source-only Python checks. A finding must be traceable to a changed statement."""

import ast
from collections import Counter, defaultdict


def parse(text):
    try:
        return ast.parse(text)
    except (ValueError, SyntaxError, RecursionError):
        return None


def collisions(root):
    """Also detect edits to the *first* occurrence of a duplicate name."""
    for t in ast.walk(root):
        if isinstance(t, ast.Dict):
            kind = "key"
            entries = [
                (x.value, x.lineno)
                for x in t.keys
                if isinstance(x, ast.Constant)
                and isinstance(x.value, (str, bytes, int, float, bool, type(None)))
            ]
        elif isinstance(t, ast.Call):
            kind = "keyword"
            entries = [(x.arg, x.lineno) for x in t.keywords if x.arg is not None]
        elif isinstance(t, ast.arguments):
            kind = "parameter"
            entries = [
                (x.arg, x.lineno)
                for x in [*t.posonlyargs, *t.args, t.vararg, *t.kwonlyargs, t.kwarg]
                if x
            ]
        else:
            continue
        groups = defaultdict(list)
        for name, line in entries:
            groups[name].append(line)
        for name, lines in groups.items():
            if len(lines) > 1:
                yield kind, name, lines


def duplicate_checks(root, old, edits):
    prev = (
        Counter((kind, name) for kind, name, _ in collisions(old)) if old else Counter()
    )
    pending = []
    for kind, name, lines in collisions(root):
        n = next((line for line in lines if line in edits), None)
        if n:
            pending.append((kind, name, n, lines))
        elif prev[kind, name]:
            prev[kind, name] -= 1
    for kind, name, n, lines in pending:
        if prev[kind, name]:
            prev[kind, name] -= 1
            continue
        label, problem = {
            "keyword": (
                "调用中的关键字参数",
                "Python 编译时会拒绝这次调用。请核对参数名，只传一次。",
            ),
            "parameter": (
                "函数签名中的参数",
                "函数无法通过编译。请区分参数名并同步调用方。",
            ),
            "key": ("字典中的键", "后一项会覆盖前一项。请核对这两个键和对应的值。"),
        }[kind]
        yield (
            "py.duplicate_" + kind,
            n,
            "功能",
            f"{label} {repr(name)[:55]} 重复出现（第 {lines[0]}、{lines[-1]} 行）。{problem}",
        )


def imports(root):
    for top in root.body:
        if (
            not isinstance(top, ast.ImportFrom)
            or top.level
            or not top.module
            or top.module == "__future__"
        ):
            continue
        for alias in top.names:
            if alias.name == "*" or alias.asname:
                continue
            key = alias.name
            relevant = False
            other = False
            for stmt in root.body:
                if stmt is top:
                    continue
                # An explicit identical import in the same local scope must
                # dominate its uses. Skip closures, annotations and decorators.
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    local = next(
                        (
                            i
                            for scope in [
                                stmt,
                                *(s for s in stmt.body if isinstance(s, ast.If)),
                            ]
                            for i in scope.body
                            if isinstance(i, ast.ImportFrom)
                            and i.module == top.module
                            and not i.level
                            and any(a.name == key and not a.asname for a in i.names)
                        ),
                        None,
                    )
                    if local and local.lineno > top.lineno:
                        reads = [
                            v
                            for v in ast.walk(stmt)
                            if isinstance(v, ast.Name) and v.id == key
                        ]
                        if reads and all(v.lineno > local.lineno for v in reads):
                            relevant = True
                            continue
                if any(isinstance(x, ast.Name) and x.id == key for x in ast.walk(stmt)):
                    other = True
                    break
            if relevant and not other:
                yield alias.lineno, key


def constructor_defaults(units):
    """Index defaults of unambiguous constructors whose definitions we can inspect."""
    found = {}
    for path, u in units.items():
        if not path.endswith(".py") or "class " not in u.text:
            continue
        tree = parse(u.text)
        for cls in tree.body if tree else ():
            if not isinstance(cls, ast.ClassDef):
                continue
            if cls.name in found:
                found[cls.name] = {}
                continue
            known = found[cls.name] = {}
            for init in cls.body:
                if not isinstance(init, ast.FunctionDef) or init.name != "__init__":
                    continue
                for node in init.body:
                    if not isinstance(node, (ast.AnnAssign, ast.Assign)):
                        continue
                    value = node.value
                    if (
                        isinstance(value, ast.BoolOp)
                        and isinstance(value.op, ast.Or)
                        and len(value.values) == 2
                        and isinstance(value.values[0], ast.Name)
                    ):
                        for i, param in enumerate(init.args.args[1:]):
                            if param.arg == value.values[0].id:
                                known[i] = (param.arg, ast.unparse(value.values[1]))
    return found


def defaults(fn, edits, known):
    args = fn.args
    names = {
        arg.arg
        for arg, d in zip([*args.posonlyargs, *args.args][::-1], args.defaults[::-1])
        if isinstance(d, ast.Constant) and d.value is None
    }
    names.update(
        arg.arg
        for arg, d in zip(args.kwonlyargs, args.kw_defaults)
        if isinstance(d, ast.Constant) and d.value is None
    )
    available = {}
    for s in fn.body:
        if not isinstance(s, (ast.Assign, ast.AnnAssign)):
            if isinstance(s, (ast.If, ast.Try, ast.For, ast.While)):
                available.clear()
            continue
        lhs = s.target if isinstance(s, ast.AnnAssign) else s.targets[0]
        if isinstance(lhs, ast.Name):
            available.pop(lhs.id, None)
            continue
        if not (
            isinstance(lhs, ast.Attribute)
            and isinstance(lhs.value, ast.Name)
            and lhs.value.id == "self"
        ):
            continue
        value = s.value
        available = {k: v for k, v in available.items() if v[0] != lhs.attr}
        if (
            not isinstance(value, ast.BoolOp)
            or not isinstance(value.op, ast.Or)
            or len(value.values) != 2
        ):
            continue
        raw, default = value.values
        if not isinstance(raw, ast.Name):
            continue
        if (
            raw.id in names
            and lhs.attr.lstrip("_") == raw.id
            and isinstance(default, (ast.Name, ast.Attribute))
        ):
            available[raw.id] = (lhs.attr, ast.unparse(default))
        if (
            isinstance(default, ast.Call)
            and isinstance(default.func, ast.Name)
            and default.func.id[:1].isupper()
        ):
            for idx, arg in enumerate(default.args):
                if (
                    isinstance(arg, ast.Name)
                    and arg.id in available
                    and arg.lineno in edits
                    and known.get(default.func.id, {}).get(idx)
                    != (arg.id, available[arg.id][1])
                ):
                    yield (
                        "py.default_argument",
                        arg.lineno,
                        "功能",
                        f"构造 {default.func.id} 时传入原始参数 {arg.id}。省略参数时它仍是 None，前面给 self.{available[arg.id][0]} 设置的默认实现没有传进去。请统一使用解析后的依赖，或验证两处缺省行为一致。",
                    )


def inspect_python(u, known=None):
    root = parse(u.text)
    if not root:
        return
    yield from duplicate_checks(root, parse(u.old), u.edits)
    if (
        "flow12" in u.rules
        and not u.path.endswith("__init__.py")
        and "__all__" not in u.text
    ):
        for n, name in imports(root):
            if n in u.edits:
                yield (
                    "py.local_import",
                    n,
                    "格式",
                    f"新增的模块级导入 {name} 已被函数内相同导入遮蔽。现有使用点都读取局部名称，保留一种导入即可，若需延迟加载请去掉顶部导入。",
                )
    for t in ast.walk(root):
        if isinstance(t, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if t.name == "__init__":
                yield from defaults(t, u.edits, known or {})
            if "py1" in u.rules and t.name.startswith("test_"):
                for child in t.body:
                    if (
                        isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and child.lineno in u.edits
                        and child.returns is None
                        and any(not a.annotation for a in child.args.args)
                    ):
                        yield (
                            "py.nested_types",
                            child.lineno,
                            "格式",
                            "测试内部的辅助函数没有完整的参数和返回类型标注。请按模拟对象的调用签名补齐，避免参数或返回结构改变后测试仍然通过。",
                        )
        if (
            isinstance(t, ast.Try)
            and len(t.body) == 1
            and len(t.handlers) == 1
            and "py15" in u.rules
        ):
            h = t.handlers[0]
            if (
                h.lineno not in u.edits
                or not isinstance(h.type, ast.Name)
                or h.type.id != "Exception"
                or h.name
                or len(h.body) != 1
                or not isinstance(h.body[0], ast.Assign)
            ):
                continue
            s = t.body[0]
            if (
                isinstance(s, ast.Assign)
                and isinstance(s.value, ast.Call)
                and ast.unparse(s.value.func) == "json.loads"
                and len(s.value.args) == 1
                and isinstance(s.value.args[0], ast.Name)
                and ast.unparse(s.targets[0]) == ast.unparse(h.body[0].targets[0])
            ):
                yield (
                    "py.json_fallback",
                    h.lineno,
                    "功能",
                    "仅在解析 JSON 时捕获 Exception 会把解码器本身的异常也当作普通格式错误。请只对预期的 JSONDecodeError 等输入异常使用回退值，其他错误应保留堆栈。",
                )
