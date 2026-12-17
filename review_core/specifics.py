"""Subject-level diagnostics for a local, opt-in review. Never post a per-site dump."""

import ast
import re
from pathlib import PurePosixPath

from .language_checks import field, start, val, walk
from .standards import scan


def functions(text):
    try:
        return {
            f.lineno: f
            for f in ast.walk(ast.parse(text))
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
    except (ValueError, RecursionError, SyntaxError):
        return {}


def missing(f):
    args = f.args
    plain = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    names = [
        a.arg
        for a in [*plain, args.vararg, args.kwarg]
        if a and a.arg not in ("self", "cls") and a.annotation is None
    ]
    if any(isinstance(d, ast.Name) and d.id == "overload" for d in f.decorator_list):
        return
    message = []
    if names:
        message.append("参数 " + "、".join(names) + " 缺少类型")
    if f.returns is None:
        has_return = any(
            isinstance(x, (ast.Return, ast.Yield, ast.YieldFrom))
            and x.value is not None
            for x in ast.walk(f)
        )
        message.append(
            "请给返回值标注类型"
            if has_return
            or any(isinstance(x, (ast.Yield, ast.YieldFrom)) for x in ast.walk(f))
            else "若只执行操作，请将返回类型标为 -> None"
        )
    if message:
        return f"函数 {f.name} 的签名需要补全。" + "。".join(message) + "。"


def details(files, sources, units, swiftlint):
    """Policy findings stay grounded in a declaration, a path, or a single expression.
    Native lints are not assumed to be present. Each reported site needs its own evidence.
    """
    if not units:
        return
    rules = next(iter(units.values())).rules
    if not rules:
        return
    policy = {
        k: v
        for k, v in rules.items()
        if k in {"py1", "cs8", "web1", "web4", "flow10", "rs7", "rs6", "ios2", "ios11"}
    }
    for item in scan(files, sources, policy, swiftlint=swiftlint):
        code = item["rule"]
        p = item["comment"]["path"]
        u = units.get(p)
        if not u:
            continue
        path = PurePosixPath(p)
        lines = item["lines"]
        if code == "cs8":
            for t in walk(u.tree):
                if t.type != "method_declaration":
                    continue
                name = t.child_by_field_name("name")
                if (
                    name
                    and start(name) in lines
                    and not t.has_error
                    and not t.child_by_field_name("explicit_interface_specifier")
                ):
                    key = val(name)
                    yield (
                        p,
                        code,
                        start(name),
                        "格式",
                        f"{key} 返回 {field(t, 'returns')}。按项目约定将方法名改成 {key}Async，并检查调用方与按名筛选的测试。",
                    )
        elif code == "py1":
            defs = functions(u.text)
            for n in lines:
                if n in defs and (msg := missing(defs[n])):
                    yield p, code, n, "格式", msg
        elif code == "web1":
            for n in lines:
                m = re.search(
                    r"\bexport (?:abstract )?class ([A-Za-z]\w*Repository)\b",
                    u.edits[n],
                )
                if not m:
                    continue
                current = m[1]
                target = current if current.startswith("Prisma") else "Prisma" + current
                if path.stem != target or current != target:
                    yield (
                        p,
                        code,
                        n,
                        "格式",
                        f"导出类 {current} 位于 {path.name}。项目要求仓储类和文件同名并带 Prisma 前缀，请统一为 {target} 和 {target}.ts，同步修改导入。",
                    )
                    break
        elif code == "web4":
            n = lines[0]
            yield (
                p,
                code,
                n,
                "格式",
                f"{path.name} 是普通模块，按项目约定使用具名导出。请把默认导出及其导入方一起迁移，保留页面和布局入口的例外。",
            )
        elif code == "flow10":
            n = lines[0]
            if m := re.search(
                r"(?m)^export (?:default )?(?:const|function) ([A-Z]\w*)\b", u.text
            ):
                yield (
                    p,
                    code,
                    n,
                    "格式",
                    f"新增组件 {m[1]}，改动里没有同目录的 {path.stem}.test.tsx。请核对仓库中是否已有对应测试，缺少时覆盖该组件的输入和交互。",
                )
        elif code == "rs7":
            symbols = []
            for n in lines:
                m = re.match(
                    r"\s*pub (?:async )?(?:struct|enum|fn|type|trait|mod) (\w+)",
                    u.edits[n],
                )
                if (
                    m
                    and m[1] not in symbols
                    and not re.search(
                        r"(?m)^\s*pub (?:async )?(?:struct|enum|fn|type|trait|mod) "
                        + re.escape(m[1])
                        + r"\b",
                        u.old,
                    )
                ):
                    symbols.append(m[1])
            if symbols:
                n = next(n for n in lines if symbols[0] in u.edits[n])
                yield (
                    p,
                    code,
                    n,
                    "注释",
                    f"{path.name} 中新增的公开声明 {'、'.join(symbols)} 缺少 /// 文档。请描述用途、调用限制和返回约定。",
                )
        elif code == "rs6" and path.suffix == ".sh" and not u.old:
            n = lines[0]
            if re.match(r"    \S", u.edits[n]):
                yield (
                    p,
                    code,
                    n,
                    "格式",
                    f"{path.name} 的首层命令用了四空格缩进。按 EditorConfig 将层级调整为两个空格，保留多行文本内容。",
                )
        elif code == "ios2":
            for n in lines:
                line = u.edits[n]
                if len(line) > 125 and (
                    m := re.search(r"\blet (\w+)\s*=\s*\w*LocalizedString\(", line)
                ):
                    yield (
                        p,
                        code,
                        n,
                        "格式",
                        f"常量 {m[1]} 的声明共 {len(line)} 个字符，超过 125 字符。将本地化键、文案、译者说明分行，保留字符串本身不变。",
                    )
        elif code == "ios11":
            for n in lines:
                if m := re.match(r"\s*(?:static |class )func (\w+)\(", u.edits[n]):
                    yield (
                        p,
                        code,
                        n,
                        "格式",
                        f"方法 {m[1]} 省略了访问修饰符。请依调用范围明确标记 private 或 internal，公开接口再用 public。",
                    )


def individual(u):
    if u.path.endswith(".cs") and "cs8" in u.rules and "QuarantinedTest" in u.text:
        for t in walk(u.tree):
            if t.type != "method_declaration" or t.has_error:
                continue
            n = start(t)
            name = field(t)
            child = t.child_by_field_name("name")
            if not name or not child or start(child) in u.edits:
                continue
            a = next(
                (
                    j
                    for j in range(n, start(child))
                    if "[QuarantinedTest(" in u.edits.get(j, "")
                ),
                None,
            )
            if not a or not re.search(r"\[(?:\w*Fact|\w*Theory)\b", val(t)):
                continue
            if field(t, "returns") == "Task" and not name.endswith("Async"):
                yield (
                    "cs8",
                    a,
                    "格式",
                    f"本次标记隔离的 {name} 返回 Task。按测试项目规范改为 {name}Async，同时更新按名称筛选的配置。",
                )
            if (
                "cs6" in u.rules
                and "Assert." in val(t)
                and not re.search(r"//\s*(?:Arrange|Act|Assert)\b", val(t))
            ):
                yield (
                    "cs6",
                    a,
                    "注释",
                    f"本次隔离的测试 {name} 没有 Arrange、Act、Assert 分段。请标出准备数据、触发被测行为和检查结果的界限，便于排查测试不稳定的原因。",
                )
    if u.path.endswith(".py") and "json.loads" in u.text:
        for n, s in u.edits.items():
            if s.strip() != "except Exception:":
                continue
            prev = u.edits.get(n - 1, "")
            if m := re.fullmatch(r"\s*(\w+)\s*=\s*json.loads\((\w+)\)\s*", prev):
                if re.match(r"\s*" + m[1] + r"\s*=", u.edits.get(n + 1, "")):
                    yield (
                        "py.parse",
                        n,
                        "功能",
                        f"解析 {m[2]} 时捕获全部异常，并给 {m[1]} 赋回退值。请仅处理预期的 JSON 解码失败，其余运行错误应保留堆栈。",
                    )
    if u.path.endswith(".swift") and "XCTest" in u.text:
        functions_by_line = {}
        for t in walk(u.tree):
            if t.type == "function_declaration" and field(t).startswith("test"):
                for n in range(start(t), t.end_point.row + 2):
                    functions_by_line[n] = field(t)
        for n, s in u.edits.items():
            if n in functions_by_line and re.search(r'URL\(string:\s*"[^"\n]+"\)!', s):
                yield (
                    "swift.unwrap",
                    n,
                    "格式",
                    f"{functions_by_line[n]} 对 URL(string:) 的结果强制解包。请用 XCTUnwrap 或 guard 报告无效的测试 URL，避免中止整个测试进程。",
                )


COMMON = {
    "c.unused": "未使用|未引用",
    "swift.unused_wait": "waiter|未检查等待|等待结果",
    "cs8": r"Async.*(?:结尾|后缀)",
    "cs6": "Arrange",
    "py1": "类型标注|补全|返回类型",
    "web1": "文件名|仓储|类名",
    "web4": "默认导出|具名导出",
    "flow10": "同目录|同级测试",
    "ios2": "125 字符|行宽|该行有",
    "ios11": "访问级别|可见性|访问修饰",
    "rs7": "文档注释|///",
    "rs6": "缩进",
    "py.parse": "JSON|json.loads",
    "swift.unwrap": "强制解包|XCTUnwrap",
    "js.parameter": "noUnusedFunctionParameters|未使用.*参数",
}
