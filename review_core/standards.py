"""opt-in repository checks. Policy data cannot add checks or instructions."""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path, PurePosixPath

from .diff_parser import added_lines, get_allowed_positions
from .validator import validate_comments

CATALOG = json.loads(Path(__file__).with_name("criteria.json").read_text())
LOOKUP = {tuple(pair): code for code, pair in CATALOG.items()}


def approved(doc):
    """Read only exact pairs in the local catalog. Unknown sections are inert."""
    rules = {}
    for part in re.split(r"(?m)^## ", doc or "")[1:]:
        m = re.match(r"(\d{1,3})\. ([^\n]+)", part)
        criteria = re.findall(r"(?m)^\*\*Success Criteria:\*\* (.+)$", part)
        if not m or len(criteria) != 1:
            continue
        code = LOOKUP.get((m[2].strip(), criteria[0].strip()))
        if code:
            rules[code] = int(m[1])
    return rules


def complete(files, sources):
    from .pipeline import verified_files

    out = {k: "\n".join(v) for k, v in verified_files(files, sources or {}).items()}
    for f in files:
        path = f["filename"]
        m = re.match(r"^@@ -0,0 \+1(?:,(\d+))? @@", f.get("patch") or "")
        if path in out or not m:
            continue
        changes = list(added_lines([f]))
        if not changes or len(changes) != int(m[1] or 1):
            continue
        if any(n != i for i, (_, n, _) in enumerate(changes, 1)):
            continue
        text = "\n".join(s for p, n, s in changes)
        out[path] = text + (
            "" if "\\ No newline at end of file" in f["patch"] else "\n"
        )
    return out


class File:
    def __init__(self, f, src, rules, paths):
        self.path = f["filename"]
        self.base = PurePosixPath(self.path).name
        self.ext = PurePosixPath(self.path).suffix
        self.add = {n: s for _, n, s in added_lines([f])}
        self.first = next(iter(self.add), None)
        self.new = (f.get("patch") or "").startswith("@@ -0,0 ")
        self.src = src
        self.lines = src.split("\n") if src else []
        self.rules = rules
        self.paths = paths
        self.patch = f.get("patch") or ""
        self.groups = defaultdict(dict)

    def flag(self, code, line, msg, kind="格式", topic=""):
        if code in self.rules and line in self.add:
            self.groups[code, topic, kind].setdefault(line, msg)

    def before(self, n, count=10):
        return "\n".join(self.lines[max(0, n - 1 - count) : n - 1])

    def report(self):
        for (code, topic, kind), matches in sorted(self.groups.items()):
            lines = sorted(matches)
            pos = lines[0]
            body = f"【{kind}】{matches[pos]}（项目规范第 {self.rules[code]} 条）"
            if len(lines) > 1:
                body += (
                    " 同文件另见第 "
                    + "、".join(map(str, lines[1:6]))
                    + " 行"
                    + ("等" if len(lines) > 6 else "")
                    + "。"
                )
            yield {
                "rule": code,
                "topic": topic,
                "lines": lines,
                "comment": {
                    "path": self.path,
                    "line": pos,
                    "side": "RIGHT",
                    "body": body,
                },
            }


def scan(files, sources, rules, diagnostics=None, swiftlint=None):
    if not rules:
        return []
    from .language_checks import inspect_file

    texts = complete(files, sources)
    paths = {f["filename"] for f in files}
    issues = []
    for f in files:
        path = f["filename"]
        item = File(f, texts.get(path), rules, paths)
        if not item.add:
            continue
        inspect_file(item, swiftlint)
        diagnostic = (diagnostics or {}).get(path)
        if diagnostic:
            if (
                not item.src
                or hashlib.sha256(item.src.encode()).hexdigest() != diagnostic["sha256"]
            ):
                raise ValueError("Source does not match diagnostic")
            for code, n, msg, topic in diagnostic["items"]:
                item.flag(code, n, msg, topic=topic)
        issues.extend(item.report())
    validate_comments(
        {"comments": [x["comment"] for x in issues]}, get_allowed_positions(files)
    )
    return issues


# Never discard another opinion merely for sharing a line or category.
EQUIV = {
    "cs19": r"TestMethod|MSTest|xUnit",
    "flow7": r"同步兼容|同步.*协程|同步.*coroutine",
    "rs3": r"分隔符.*空格|逗号.*空格|rustfmt",
    "js20": r"\bvar\b",
    "js21": r"===|!==|宽松相等",
    "js22": r"console\.",
    "js23": r"\byarn\b",
    "js18": "单引号",
    "js19": "分号",
    "js17": r"缩进",
    "js12": "属性顺序|属性排序",
    "cs6": "Arrange|Act.*Assert",
    "cs8": r"Async.*后缀|以.*Async.*结尾",
    "cs2": "文件范围|文件作用域",
    "cs7": "XML.*(文档|注释)|<summary>",
    "cs9": "ConfigureAwait",
    "cs1": "许可|MIT",
    "web1": r"命名|类名|文件名",
    "web3": r"行宽|110 (?:列|字符)|Biome.*格式",
    "web6": "未使用|未引用|没有使用|无用",
    "web4": "默认导出",
    "py1": "类型标注|类型注解|返回类型",
    "py3": r"print\(",
    "py9": "\\bany\\b",
    "py10": r"interface",
    "py2": "Ruff|未使用|未引用|导入排序",
    "py4": r"Optional\[|Union\[|List\[|Dict\[",
    "py25": "console",
    "ios1": "许可|Mozilla",
    "ios2": "行宽|125 (?:列|字符)|超长",
    "ios3": "MARK",
    "ios11": "访问级别|访问控制|可见性",
    "ios12": r"\bfinal\b",
    "ios14": "文档注释",
    "flow1": "__future__",
    "flow3": "get_logger",
    "flow8": "model_validator",
    "flow10": r"同目录|同级测试|配套测试",
    "flow12": "未使用|未引用",
    "rs1": "版权|许可",
    "rs7": "文档注释",
    "rs9": "non_exhaustive",
    "rs15": "SAFETY",
    "rs16": "unwrap|expect\\(",
}


def redundant(issue, comments):
    p = issue["comment"]["path"]
    pat = EQUIV.get(issue["rule"])
    return any(
        c["path"] == p
        and (
            c["body"] == issue["comment"]["body"]
            or (
                pat
                and re.search(pat, c["body"], re.IGNORECASE)
                and (
                    issue["rule"] in ("flow8", "flow7", "cs19")
                    or any(abs(c["line"] - n) <= 2 for n in issue["lines"])
                )
            )
        )
        for c in comments
    )


def file_notes(files, rules):
    """File-level audit of removed headers. Never borrow an unrelated RIGHT anchor."""
    out = []
    for f in files:
        path = f["filename"]
        patch = f.get("patch") or ""
        if (
            f.get("status") == "removed"
            or not patch.startswith("@@ -1,")
            or re.match(r"@@ -1,\d+ \+0,0 @@", patch)
        ):
            continue
        for ext, code, token, title in [
            (".cs", "cs1", "Licensed to the .NET Foundation", "MIT"),
            (".swift", "ios1", "This Source Code Form is subject", "MPL 2.0"),
        ]:
            if code not in rules or not path.endswith(ext):
                continue
            if "-// " + token not in patch or "+// " + token in patch:
                continue
            if not re.search(r"(?m)^ [^\s]", patch):
                continue
            out.append(
                {
                    "path": path,
                    "rule": code,
                    "old_line": 1,
                    "body": f"【注释】文件仍存在，补丁移除了开头的 {title} 许可声明。请按项目规范第 {rules[code]} 条恢复文件头。",
                }
            )
    return out


def needs_context(issue):
    """These decisions depend on project intent, non-local defaults or extra files."""
    code = issue["rule"]
    if code in {
        "cs11",
        "cs14",
        "ios12",
        "rs10",
        "flow10",
        "web10",
        "py15",
        "rs16",
        "ios3",
        "js12",
    }:
        return True
    return bool(code == "py2" and issue["topic"] == "I001")


def consolidate(findings, previous):
    """Keep per-file evidence. Send one representative per identical repair in a PR."""
    chosen = {}
    for issue in findings:
        if redundant(issue, previous):
            yield dict(issue, duplicate=True, disposition="prior")
            continue
        # One cluster per rule / mechanical correction. Do not merge independent tools.
        key = (issue["rule"], issue["topic"])
        if key in chosen:
            first = chosen[key]
            first["related"].append(
                {"path": issue["comment"]["path"], "line": issue["comment"]["line"]}
            )
            yield dict(issue, duplicate=True, disposition="grouped")
        else:
            chosen[key] = dict(
                issue,
                comment=dict(issue["comment"]),
                related=[],
                duplicate=False,
                disposition="new",
            )
    for item in chosen.values():
        more = item["related"]
        if more:
            item["comment"]["body"] += (
                " 另有 " + str(len(more)) + " 个文件存在同类问题。"
            )
        item["needs_context"] = needs_context(item)
        yield item
