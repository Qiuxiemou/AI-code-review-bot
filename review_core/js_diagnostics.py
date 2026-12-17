"""Local checks for JS/TS. Source-only analysis with no Node runtime or plugins."""

import ast
import re

from .language_checks import field, start, val, walk

RULES = (
    "no-duplicate-case",
    "no-dupe-keys",
    "no-self-compare",
    "valid-typeof",
    "no-compare-neg-zero",
    "use-isnan",
    "no-sparse-arrays",
    "radix",
)
COMPARISONS = {"==", "===", "!=", "!==", "<", "<=", ">", ">="}
TYPE_NAMES = {
    "number",
    "string",
    "object",
    "undefined",
    "boolean",
    "bigint",
    "symbol",
    "function",
}


def inner(n):
    while n and n.type == "parenthesized_expression" and n.named_child_count == 1:
        n = n.named_children[0]
    return n


def canonical(n):
    """Compare tokens, ignoring comments and trivia but retaining operators."""
    if not n:
        return ()
    stack = [inner(n)]
    tokens = []
    while stack:
        part = stack.pop()
        if part.type == "comment":
            continue
        if part.child_count:
            stack.extend(reversed(part.children))
        else:
            tokens.append(val(part))
    return tuple(tokens)


def literal(n):
    n = inner(n)
    if not n:
        return
    s = val(n)
    if n.type == "number":
        try:
            raw = s.replace("_", "").lower().removesuffix("n")
            if re.fullmatch("0[0-7]+", raw):
                return str(int(raw, 8))
            v = (
                int(raw, 0)
                if raw.startswith(("0x", "0b", "0o")) or raw.isdigit()
                else float(raw)
            )
            return str(int(v)) if int(v) == v else str(v)
        except (ValueError, OverflowError):
            return
    if n.type in ("string", "template_string") and not any(
        c.type == "template_substitution" for c in n.named_children
    ):
        if n.type == "template_string":
            return s[1:-1]
        try:
            return ast.literal_eval(s)
        except (ValueError, SyntaxError):
            return
    if n.type in ("null", "true", "false", "regex"):
        return s


def name_of(n):
    if not n:
        return
    if n.type in ("property_identifier", "shorthand_property_identifier", "identifier"):
        return val(n)
    if n.type == "computed_property_name" and n.named_child_count == 1:
        n = n.named_children[0]
    return literal(n)


def dupe_keys(node):
    used = {}
    for t in node.named_children:
        if t.type not in ("pair", "method_definition", "shorthand_property_identifier"):
            continue
        k = (
            t
            if t.type.startswith("shorthand")
            else t.child_by_field_name("key") or t.child_by_field_name("name")
        )
        key = name_of(k)
        # A literal prototype setter does not define an own property.
        if (
            key == "__proto__"
            and t.type == "pair"
            and k.type != "computed_property_name"
        ):
            continue
        if key is None:
            continue
        kind = t.children[0].type if t.type == "method_definition" else "value"
        slots = {kind} if kind in ("get", "set") else {"get", "set"}
        current = used.setdefault(key, {})
        if slots.intersection(current):
            n = min(current[slot] for slot in slots if slot in current)
            yield (
                "no-dupe-keys",
                start(t),
                "功能",
                f"对象属性 {key[:55]!r} 在第 {n} 行已经定义，后面的定义会覆盖它。请确认要保留的值，或给两个属性使用不同的名称。",
            )
        for slot in slots:
            current[slot] = start(t)


def numeric_zero(n):
    return (
        n
        and n.type == "unary_expression"
        and field(n, "operator") == "-"
        and literal(n.child_by_field_name("argument")) == "0"
        and not val(n).endswith("n")
    )


def builtin_ref(t):
    t = inner(t)
    while t and t.type == "sequence_expression" and t.named_children:
        t = inner(t.named_children[-1])
    if t and t.type == "member_expression" and field(t, "object") == "Number":
        return "Number." + field(t, "property")
    return val(t)


def comparisons(t, shadowed):
    op = field(t, "operator")
    if op not in COMPARISONS:
        return
    left = inner(t.child_by_field_name("left"))
    right = inner(t.child_by_field_name("right"))
    if not left or not right:
        return
    if canonical(left) == canonical(right):
        yield (
            "no-self-compare",
            start(t),
            "功能",
            f"比较符 {op} 的两边是相同表达式。请检查是否漏写了另一个比较对象。若要判断 NaN，请显式使用 Number.isNaN。",
        )
    for a, b in ((left, right), (right, left)):
        if numeric_zero(a):
            yield (
                "no-compare-neg-zero",
                start(a),
                "功能",
                "普通比较无法区分 -0 和 +0。若需区分符号，请使用 Object.is(value, -0)，否则直接与 0 比较。",
            )
        if builtin_ref(a) in ("NaN", "Number.NaN", 'Number["NaN"]', "Number['NaN']"):
            yield (
                "use-isnan",
                start(a),
                "功能",
                "与 NaN 直接比较不能判断值是否为 NaN。请使用 Number.isNaN 并按原条件决定是否取反。",
            )
        if a.type != "unary_expression" or field(a, "operator") != "typeof":
            continue
        value = literal(b)
        if (
            value is not None
            and (b.type not in ("string", "template_string") or value not in TYPE_NAMES)
        ) or (val(b) == "undefined" and "undefined" not in shadowed):
            yield (
                "valid-typeof",
                start(b),
                "功能",
                f"typeof 只返回规定的小写字符串，无法得到 {val(b)[:64]}。请检查比较值及其类型，测试缺省输入。",
            )


def parse_integer(t, shadowed):
    fn = builtin_ref(t.child_by_field_name("function"))
    if fn not in ("parseInt", "Number.parseInt") or fn.split(".")[0] in shadowed:
        return
    args = t.child_by_field_name("arguments")
    if args is None:
        return
    items = [a for a in args.named_children if a.type != "comment"]
    if any(a.type == "spread_element" for a in items):
        return
    n = start(t)
    if not items:
        yield (
            "radix",
            n,
            "功能",
            "parseInt 没有输入参数，结果会是 NaN。请传入待解析的字符串和进制。",
        )
    elif len(items) == 1:
        yield (
            "radix",
            n,
            "功能",
            "parseInt 没有明确进制。以 0x 开头的字符串会按十六进制解析，空串返回 NaN。请指定期望的进制，十进制填 10，并单独处理空值。",
        )
    else:
        arg = inner(items[1])
        if arg.type in (
            "identifier",
            "call_expression",
            "member_expression",
            "binary_expression",
            "subscript_expression",
            "ternary_expression",
        ) and val(arg) not in ("undefined", "NaN", "Infinity"):
            return
        try:
            num = float((literal(arg) if arg.type == "number" else val(arg)) or "nan")
            ok = num.is_integer() and 2 <= num <= 36
        except ValueError:
            ok = arg.type not in (
                "undefined",
                "string",
                "number",
                "null",
                "true",
                "false",
                "array",
                "object",
                "regex",
                "unary_expression",
            ) and val(arg) not in ("undefined", "NaN", "Infinity")
        if not ok:
            yield (
                "radix",
                n,
                "功能",
                "parseInt 的第二个参数应是 2 至 36 的整数。请显式传入预期进制，避免非法进制或隐式转换。",
            )


def check(root):
    if root.has_error:
        return
    shadowed = set()
    for t in walk(root):
        if t.type in (
            "variable_declarator",
            "function_declaration",
            "class_declaration",
        ):
            shadowed.add(field(t))
        elif t.type == "arrow_function":
            shadowed.add(field(t, "parameter"))
        elif t.type in (
            "formal_parameters",
            "import_clause",
            "catch_clause",
            "object_pattern",
            "array_pattern",
        ):
            shadowed.update(
                re.findall(r"\b(?:Number|parseInt|NaN|undefined)\b", val(t))
            )
    for node in walk(root):
        if node.type == "object":
            yield from dupe_keys(node)
        elif node.type == "switch_body":
            seen = {}
            for case in node.named_children:
                if case.type != "switch_case":
                    continue
                value = case.child_by_field_name("value")
                key = canonical(value)
                if key in seen:
                    yield (
                        "no-duplicate-case",
                        start(case),
                        "功能",
                        f"此 case 与第 {seen[key]} 行的条件相同。相同的固定值会先命中前一项，请检查分支条件或合并重复分支。",
                    )
                seen[key] = start(case)
                if val(value) in ("NaN", "Number.NaN") and not {
                    "NaN",
                    "Number",
                }.intersection(shadowed):
                    yield (
                        "use-isnan",
                        start(case),
                        "功能",
                        "switch 使用严格相等比较，case NaN 不会命中。请先用 Number.isNaN 单独处理。",
                    )
        elif (
            node.type == "switch_statement"
            and val(inner(node.child_by_field_name("value"))) in ("NaN", "Number.NaN")
            and not {"NaN", "Number"}.intersection(shadowed)
        ):
            yield (
                "use-isnan",
                start(node),
                "功能",
                "switch 的值是 NaN，无法用严格相等命中任何 case，请先单独判断。",
            )
        elif node.type == "binary_expression":
            for item in comparisons(node, shadowed):
                if item[0] == "use-isnan" and {"Number", "NaN"}.intersection(shadowed):
                    continue
                yield item
        elif node.type == "array":
            prev = None
            for child in node.children:
                if child.type == "comment":
                    continue
                if child.type == "," and prev in ("[", ","):
                    yield (
                        "no-sparse-arrays",
                        start(child),
                        "功能",
                        "这里的空数组槽会计入 length，却被 map 和 forEach 跳过。请删去多余逗号或显式写出占位值。",
                    )
                    break
                prev = child.type
        elif node.type == "call_expression":
            yield from parse_integer(node, shadowed)
