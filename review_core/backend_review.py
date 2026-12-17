"""Small Python regressions. Only use syntax and declared or nearby context."""

import ast
import re


def python(u):
    try:
        root = ast.parse(u.text)
    except (ValueError, SyntaxError, RecursionError):
        return
    lines = u.text.split("\n")
    for t in ast.walk(root):
        if isinstance(t, ast.ClassDef):
            names = {x.name: x for x in t.body if isinstance(x, ast.FunctionDef)}
            if (
                "__str__" in names
                and "__repr__" not in names
                and any(getattr(b, "id", None) == "TypedDict" for b in t.bases)
            ):
                n = names["__str__"].lineno
                if n in u.edits and "py21" in u.rules:
                    yield (
                        "py.repr",
                        n,
                        "格式",
                        f"在 {t.name} 中只定义了 __str__ 而没有 __repr__。TypedDict 实例不会分派自定义显示方法，请移到显式格式化函数，若改用普通类再考虑配套实现两种表示。",
                    )
        if isinstance(t, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in t.decorator_list:
                if (
                    "flow8" not in u.rules
                    or not isinstance(d, ast.Call)
                    or getattr(d.func, "id", "") != "field_validator"
                ):
                    continue
                fields = {
                    v.value
                    for v in d.args
                    if isinstance(v, ast.Constant) and type(v.value) is str
                }
                for call in ast.walk(t):
                    if (
                        not isinstance(call, ast.Call)
                        or call.lineno not in u.edits
                        or not call.args
                        or not isinstance(call.args[0], ast.Constant)
                    ):
                        continue
                    if (
                        ast.unparse(call.func).endswith(".data.get")
                        and isinstance(call.args[0].value, str)
                        and call.args[0].value not in fields
                    ):
                        yield (
                            "py.cross_field",
                            call.lineno,
                            "功能",
                            f"{t.name} 通过已验证数据读取另一字段 {call.args[0].value}，结果依赖声明顺序和该字段是否成功校验。建议在 model_validator(mode='after') 里检查字段组合。",
                        )
                        break
        if (
            isinstance(t, ast.Compare)
            and t.lineno in u.edits
            and len(t.ops) == 1
            and isinstance(t.ops[0], ast.Eq)
            and isinstance(t.left, ast.Attribute)
            and t.left.attr in {"selector", "path", "keys", "segments"}
            and isinstance(t.comparators[0], ast.List)
            and "test" in u.path
        ):
            expr = ast.unparse(t.left)
            yield (
                "py.sequence",
                t.lineno,
                "功能",
                f"{expr} 与列表字面量直接比较。即便元素相同，元组也不会等于列表。如果契约允许不同序列类型，请在断言两侧统一成 tuple，并覆盖元组输入。",
            )
        if (
            isinstance(t, ast.AnnAssign)
            and isinstance(t.value, ast.Call)
            and getattr(t.value.func, "id", "") == "Field"
            and getattr(t.annotation, "id", "") == "bool"
        ):
            kw = {k.arg: k.value for k in t.value.keywords}
            if (
                getattr(kw.get("default"), "value", None) is True
                and kw["default"].lineno in u.edits
                and "experimental"
                in str(getattr(kw.get("description"), "value", "")).lower()
            ):
                yield (
                    "py.rollout",
                    kw["default"].lineno,
                    "功能",
                    f"实验选项 {ast.unparse(t.target)} 默认打开，升级时没有显式配置的现有部署也会切换行为。请确认发布计划，考虑默认关闭并增加未配置时的启动测试。",
                )
    for n, s in u.edits.items():
        row = s.strip()
        before = "\n".join(lines[max(0, n - 16) : n - 1])
        after = "\n".join(lines[n : n + 14])
        if (m := re.match(r"(\w+) = (updated_\w+)\.to_object\(\)", row)) and re.search(
            r"if [^\n]+\.CLEAR:\s*$", before
        ):
            if re.search(
                r"else:\s*" + m[1] + r" = (?!" + m[2] + r"\b)\w+\.to_object\(\)", after
            ) and re.search(r"inputs=\{[^}]+\b" + m[1] + r"\b", after):
                yield (
                    "py.cleared_input",
                    n,
                    "功能",
                    f"清空分支把更新后的 {m[2]} 当作输入记录，其他模式却记录来源值。请明确清空操作的输入约定，避免日志把清空后的状态当作用户输入。",
                )
        if m := re.fullmatch(r"([\w.]+)\.layer\((\w+)\)", row):
            nxt = re.match(r"\s*" + re.escape(m[1]) + r"\.layer\((\w+)\)", after)
            if (
                nxt
                and m[2] != nxt[1]
                and nxt[1].endswith("persistence_layer")
                and re.search(r"\b" + m[2] + r"\s*=\s*\w+PersistenceLayer\(", before)
            ):
                yield (
                    "py.persistence_order",
                    n,
                    "功能",
                    f"{m[2]} 先于 {nxt[1]} 注册。若各层按注册顺序处理同一事件，主记录持久化失败前附属数据可能已经写入。请明确执行顺序并覆盖中途失败。",
                )
        if m := re.match(r"len\((\w+)\),?$", row):
            gate = re.search(r"\bif (\w+):\s*try:\s*[^\n]+\.pipeline\(\)", before)
            if (
                gate
                and gate[1] != m[1]
                and re.search(r"\bin " + m[1] + r"\.items\(\)", before)
                and ".execute()" in before
                and re.search("cache[d]? %s new", before, re.I)
            ):
                yield (
                    "py.log_count",
                    n,
                    "功能",
                    f"日志把 {m[1]} 的总数写成新增缓存数，和候选子集 {gate[1]} 的口径不同。请按实际提交成功的新增条目计数，并覆盖部分命中的情况。",
                )
        if re.search(r"\b\w*price_unit=Decimal\(0\),", row):
            if re.match(r"\s*(?:\w+=\w+,\s*)?total_price=0,", after):
                yield (
                    "py.money_unit",
                    n,
                    "格式",
                    "相关单价已经改为 Decimal，合计仍用整数 0 初始化。虽然整数零可以与 Decimal 相加，但直接序列化时字段类型可能不同，请统一初始化方式。",
                )
        if "Session(" in row and re.search(r"\bselect\((\w+)\)\.where\(", before):
            model = re.findall(r"\bselect\((\w+)\)\.where\(", before)[-1]
            if (
                model + ".conversation_id" in before
                and model + ".id" in before
                and "tenant_id" not in before
                and "tenant_id" not in after
            ):
                yield (
                    "py.scope",
                    n,
                    "功能",
                    f"此处 {model} 的查询仅按记录和会话标识选择。请核实上层已限制租户范围，若存储层要求显式租户条件，应在同一查询中补齐并覆盖跨租户隔离测试。",
                )
        if (
            "flow6" in u.rules
            and row.startswith("class Test")
            and u.path.startswith("tests/")
        ):
            for module in re.findall(
                r"(?m)^from prefect\.([\w.]+) import ([\w, ]+)", u.text
            ):
                suffix = module[0].split(".")
                current = u.path.split("/")[1:-1]
                if (
                    len(current) < 2
                    or current == suffix
                    or sorted(current[: len(suffix)]) != sorted(suffix)
                ):
                    continue
                if any(
                    m.strip() in current and m.strip() in u.path.split("/")[-1]
                    for m in module[1].split(",")
                ):
                    yield (
                        "py.test_layout",
                        n,
                        "格式",
                        f"此处扩展的是 prefect.{module[0]} 的测试，目录 {('/'.join(current))} 未按源模块顺序排列。请按项目镜像路径规则核实应放在 tests/{'/'.join(suffix)}/ 下的测试。",
                    )
                    break
    if "py1" in u.rules:
        for cls in (t for t in ast.walk(root) if isinstance(t, ast.ClassDef)):
            methods = [x for x in cls.body if isinstance(x, ast.FunctionDef)]
            init = next(
                (
                    x
                    for x in methods
                    if x.name == "__init__"
                    and x.returns is None
                    and x.lineno not in u.edits
                ),
                None,
            )
            if not init:
                continue
            attrs = {
                x.attr
                for x in ast.walk(init)
                if isinstance(x, ast.Attribute)
                and isinstance(x.ctx, ast.Store)
                and getattr(x.value, "id", None) == "self"
            }
            for method in methods:
                if method.lineno not in u.edits or method.returns is None:
                    continue
                used = attrs & {
                    x.attr
                    for x in ast.walk(method)
                    if isinstance(x, ast.Attribute)
                    and x.lineno in u.edits
                    and getattr(x.value, "id", None) == "self"
                }
                if used:
                    yield (
                        "py.constructor",
                        method.lineno,
                        "格式",
                        f"{cls.name}.{method.name} 对 {sorted(used)[0]} 的读取已标注返回类型，但初始化该字段的第 {init.lineno} 行 __init__ 仍缺少 -> None。请同步补齐这一对签名。",
                    )
                    break
