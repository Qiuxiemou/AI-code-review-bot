"""Optional, operator-defined style checks. These are leads, never automatic comments."""

import ast
import re
from collections import defaultdict
from pathlib import PurePosixPath

from .diff_parser import added_lines

POLICIES = {
    "yarn",
    "no_var",
    "file_namespace",
    "async_suffix",
    "python_annotations",
    "typescript_width",
    "swift_width",
}


def parse_policy(value):
    if not isinstance(value, dict) or not set(value) <= POLICIES:
        raise ValueError("Unknown review policy")
    for key, v in value.items():
        if key.endswith("_width"):
            if type(v) is not int or v <= 0:
                raise ValueError("Width should be a positive integer")
        elif type(v) is not bool:
            raise ValueError("Expected a policy flag")
    return value


def untyped(s):
    # Only self-contained one-line signatures. Never execute submitted code.
    if len(s) > 2000 or not re.match(r"^(async\s+)?def\s+", s) or not s.endswith(":"):
        return False
    try:
        func = ast.parse(s + "\n    pass").body[0]
    except (SyntaxError, ValueError, RecursionError):
        return False
    if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    a = func.args
    args = [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]
    return func.returns is None or any(
        x and x.arg not in ("self", "cls") and not x.annotation for x in args
    )


def hints(files, policy):
    """One entry per file and rule, with all the actual anchor lines."""
    policy = parse_policy(policy)
    groups = defaultdict(list)
    for path, n, raw in added_lines(files):
        ext = PurePosixPath(path).suffix.lower()
        s = raw.strip()

        def flag(code, reason, path=path, n=n):
            groups[path, code, reason].append(n)

        if ext in (".js", ".jsx", ".ts", ".tsx", ".cjs", ".mjs", ".md", ".mdx"):
            if policy.get("yarn") and re.search(
                r"^(?:/[/\*]+\s*|\*\s*|\x60{1,3})?.*?\bnpm (?:install|i|run|ci)\b",
                s[:600],
            ):
                flag("yarn", "检查依赖安装或脚本示例，按项目约定使用 Yarn。")
            if policy.get("no_var") and re.match(r"^var\s+[\w$]+", s):
                flag("no_var", "检查 var 的使用，按赋值方式改用 let 或 const。")
            if (
                ext in (".ts", ".tsx")
                and (width := policy.get("typescript_width"))
                and len(raw) > width
                and not path.endswith(".d.ts")
                and not s.startswith(("//", "*", "/*"))
            ):
                flag(
                    "typescript_width",
                    f"核查是否可以按 {width} 列换行。长字符串、URL 和无法拆分的语句需单独判断。",
                )
        elif ext == ".cs" and not path.endswith(
            (".verified.cs", ".generated.cs", ".designer.cs")
        ):
            if policy.get("file_namespace") and re.fullmatch(
                r"namespace\s+[\w.]+\s*\{?", s
            ):
                flag("file_namespace", "核对命名空间是否应写成文件范围声明。")
            if policy.get("async_suffix"):
                match = re.search(
                    r"\basync\s+(?:Value)?Task(?:<[^;]+?>)?\s+(\w+)\s*\(", s
                )
                if (
                    match
                    and not match[1].endswith("Async")
                    and not re.search(r"\boverride\b", s)
                ):
                    flag(
                        "async_suffix",
                        "异步方法按规则应以 Async 结尾，重命名前检查是否受既有接口约束。",
                    )
        elif ext == ".py" and policy.get("python_annotations") and untyped(s):
            flag(
                "python_annotations",
                "检查新函数的参数和返回类型，按约定补充缺失的类型标注。",
            )
        elif (
            ext == ".swift"
            and (width := policy.get("swift_width"))
            and len(raw) > width
            and "http" not in s
            and "\\(" not in s
        ):
            flag("swift_width", f"核查超过 {width} 列的 Swift 行，按项目格式配置调整。")
    return [
        {"path": p, "rule": r, "lines": ns, "reason": why}
        for (p, r, why), ns in groups.items()
    ]


def for_chunk(groups, allowed):
    positions = {(p["path"], p["line"]) for p in allowed}
    return [
        dict(g, lines=lines)
        for g in groups
        if (lines := [n for n in g["lines"] if (g["path"], n) in positions])
    ]
