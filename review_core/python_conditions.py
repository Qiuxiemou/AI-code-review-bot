"""Python conditions checked locally with no dependency on a project linter."""

import ast
from collections import Counter


def _literal(t):
    return isinstance(t, ast.Constant) and type(t.value) in (
        str,
        bytes,
        int,
        float,
        complex,
    )


def _checks(text):
    root = ast.parse(text)
    for t in ast.walk(root):
        if isinstance(t, (ast.If, ast.Assert)) and isinstance(t.test, ast.Tuple):
            # An unpacking-only tuple can still be empty.
            if not any(not isinstance(v, ast.Starred) for v in t.test.elts):
                continue
            if isinstance(t, ast.Assert):
                yield (
                    "F631",
                    t.test,
                    "assert 的条件是非空元组，求值成功后始终通过。请用 assert 条件, 消息，去掉把两者组合成元组的括号。",
                )
            else:
                yield (
                    "F634",
                    t.test,
                    "if 判断的是非空元组，内部条件即使为假也会进入分支。请移除多余的逗号，或显式组合各项条件。",
                )
        if isinstance(t, ast.Compare):
            for left, op, right in zip(
                [t.left, *t.comparators[:-1]], t.ops, t.comparators, strict=True
            ):
                if not isinstance(op, (ast.Is, ast.IsNot)) or not (
                    _literal(left) or _literal(right)
                ):
                    continue
                new = "!=" if isinstance(op, ast.IsNot) else "=="
                yield (
                    "F632",
                    t,
                    f"这里对数字或字符串字面量做对象身份比较。值相同的对象可能有不同身份，请用 {new} 比较内容。",
                )
                break


def conditions(u):
    try:
        before = Counter((rule, ast.dump(t)) for rule, t, _ in _checks(u.old))
        current = list(_checks(u.text))
        for rule, t, msg in current:
            key = rule, ast.dump(t)
            touched = next(
                (
                    n
                    for n in range(t.lineno, t.end_lineno + 1)
                    if n in u.edits
                    and u.edits[n].strip()
                    and not u.edits[n].lstrip().startswith("#")
                ),
                None,
            )
            if before[key]:
                before[key] -= 1
            elif touched:
                yield "py." + rule, touched, "功能", msg
    except (SyntaxError, ValueError, RecursionError):
        return
