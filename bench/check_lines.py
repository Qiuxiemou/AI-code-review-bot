"""Small offline checks. No model, project checkout, or labels are needed."""

import re
from collections import defaultdict
from importlib.resources import files
from pathlib import PurePosixPath

from io_data import added_lines
from review_core.validator import validate_comments

HASH = {
    ".py",
    ".pyi",
    ".pyx",
    ".sh",
    ".bash",
    ".yaml",
    ".yml",
    ".toml",
    ".ps1",
    ".rb",
    ".tcl",
    ".zsh",
}
SLASH = {
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".go",
    ".kt",
    ".java",
    ".cs",
    ".rs",
    ".swift",
    ".scala",
    ".php",
    ".dart",
}


def spelling():
    words = {}
    with (
        files("codespell_lib")
        .joinpath("data/dictionary.txt")
        .open(encoding="utf-8") as f
    ):
        for line in f:
            key, word = line.strip().split("->", 1)
            if len(key) >= 4 and re.fullmatch("[a-z]+", word):
                words[key] = word
    return words


TYPOS = spelling()


def issues(path, line):
    ext = PurePosixPath(path).suffix.lower()
    trimmed = line.lstrip(" \t")
    prefix = line[: len(line) - len(trimmed)]
    if line.endswith((" ", "\t")) and not (
        ext in {".md", ".mdx", ".rst", ".txt"} and trimmed and line.endswith("  ")
    ):
        if trimmed:
            yield (
                "trailing",
                "【格式】新增行末有多余空白，容易在后续提交中产生无关差异。确认不属于字符串内容后删除行尾空白。",
            )
        else:
            yield (
                "blank",
                "【格式】空白行包含空格或制表符。若并非多行文本的内容，请保留换行并清空缩进。",
            )
    if trimmed and " " in prefix and "\t" in prefix and ext in {".py", ".pyi", ".pyx"}:
        yield (
            "mixed",
            "【格式】同一段 Python 行首缩进混入空格和制表符，编辑器可能显示不同层级。请与同一代码块对齐。",
        )
    if ext in {".md", ".mdx"} and re.fullmatch(r"#{1,6}\s*", trimmed):
        yield (
            "heading",
            "【格式】Markdown 标题只剩标题标记，会生成空标题。请补充标题或移除标记。",
        )
    match = None
    if ext in HASH:
        match = re.match(r"^#(.*)", trimmed)
    elif ext in SLASH:
        match = re.match(r"^(?:/{2,3}|/\*+|\* )(.*)", trimmed)
    elif ext == ".sql":
        match = re.match(r"^--(.*)", trimmed)
    if match:
        text = match[1].strip()
    elif ext in {".md", ".mdx", ".rst"} or trimmed.startswith(('"""', "'" * 3)):
        text = trimmed
    else:
        return
    if re.fullmatch(
        r"(?:TODO|FIXME|XXX)(?:\([^)]*\))?\s*[:：.\-]?\s*", text, re.IGNORECASE
    ):
        yield (
            "empty_note",
            "【注释】待办标记未说明需要做什么，后续维护者无法据此行动。请写明待办事项或删除空标记。",
        )
    if re.fullmatch(r"@(?:param|type|arg)\s+\w+\s*[-:]?\s*", text):
        yield (
            "param",
            "【注释】参数文档只有参数名，未描述用途。请补充含义、单位或适用范围。",
        )
    if re.fullmatch(r"(?:@returns?|:returns?:)\s*", text):
        yield (
            "return",
            "【注释】返回值标签后没有说明。请确认下行是否已有说明，否则补充返回值的含义。",
        )
    if "http" not in text:
        text = re.sub(r"\S*[/_@]\S*|\x60[^\x60]*\x60", " ", text)
        typo = next(
            (m for m in re.finditer(r"\b[a-zA-Z]+\b", text) if m[0].lower() in TYPOS),
            None,
        )
        if typo:
            yield (
                "typo",
                f"【注释】注释中的 “{typo[0]}” 疑似拼写有误，建议核实并改为 “{TYPOS[typo[0].lower()]}”。",
            )


def check(files):
    allowed = []
    group = defaultdict(list)
    for path, n, line in added_lines(files):
        allowed.append({"path": path, "line": n, "side": "RIGHT"})
        for rule, body in issues(path, line):
            group[path, rule].append((n, body))
    out = []
    seen = set()
    for (path, rule), items in sorted(
        group.items(), key=lambda e: e[1][0][1].startswith("【格式】")
    ):
        first = next(((n, body) for n, body in items if (path, n) not in seen), None)
        if first is None:
            continue
        n, body = first
        if len(items) > 1:
            body += f"本文件有 {len(items)} 处同类候选。"
        seen.add((path, n))
        out.append({"path": path, "line": n, "side": "RIGHT", "body": body})
    return validate_comments({"comments": out}, allowed)
