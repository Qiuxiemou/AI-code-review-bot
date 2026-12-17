"""Build paired delta evidence. None of these signals are findings by themselves."""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import PurePosixPath

from .diff_parser import reviewable

HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
TOKEN = re.compile(
    r"[A-Za-z_$]\w*|0x[0-9a-fA-F]+|\d+(?:\.\d+)?|!==|===|==|!=|<=|>=|&&|\|\||\?\?|\?\.|->|=>|\S"
)
SOURCE_EXT = frozenset(
    [".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".go", ".rs", ".c", ".h", ".cpp", ".hpp", ".java", ".kt", ".cs", ".swift", ".rb", ".sh", ".tcl", ".vue", ".sql", ".php", ".scala", ".dart"]
)


@dataclass
class Change:
    old: list
    new: list


def changes(file):
    """A run of removals and additions bounded by hunk or unchanged lines."""
    if not reviewable(file):
        return
    pair = Change([], [])
    a = b = None
    for s in file["patch"].split("\n"):
        h = HEADER.match(s)
        if h or s.startswith((" ", "@@")):
            if pair.old or pair.new:
                yield pair
            pair = Change([], [])
            if h:
                a, b = int(h[1]), int(h[3])
            elif s.startswith("@@"):
                a = b = None
            elif b is not None:
                a += 1
                b += 1
        elif b is not None and s.startswith("+"):
            pair.new.append((b, s[1:].removesuffix("\r")))
            b += 1
        elif a is not None and s.startswith("-"):
            pair.old.append((a, s[1:].removesuffix("\r")))
            a += 1
    if pair.old or pair.new:
        yield pair


def preimage(file, source):
    """Reverse complete, coherent unified hunks only. Decline truncated context."""
    if not reviewable(file) or not source:
        return None
    lines = source.split("\n")
    if lines[-1] == "":
        lines.pop()
    output = []
    pos = 0
    expected = None
    for line in file["patch"].split("\n"):
        h = HEADER.match(line)
        if h:
            if expected is not None and expected != (len(output), pos):
                return None
            start, n, end, m = int(h[1]), int(h[2] or 1), int(h[3]), int(h[4] or 1)
            target = end - 1 if m else end
            if target < pos or target > len(lines):
                return None
            output.extend(lines[pos:target])
            pos = target
            if len(output) != (start - 1 if n else start):
                return None
            expected = len(output) + n, pos + m
        elif not line or line.startswith("\\ No newline"):
            continue
        elif expected is None or line[0] not in " +-":
            return None
        else:
            value = line[1:].removesuffix("\r")
            if line[0] in "+ ":
                if pos >= len(lines) or lines[pos].removesuffix("\r") != value:
                    return None
                pos += 1
            if line[0] in "- ":
                output.append(value)
    if expected != (len(output), pos):
        return None
    output.extend(lines[pos:])
    return "\n".join(output) + ("\n" if output else "")


def clean(text):
    s = text.strip()
    return bool(
        s
        and not s.startswith(("//", "/*", "* ", "# ", "///", "@param"))
        and re.search(r"[\w$]", s)
        and len(s) <= 1500
    )


def classify(before, after):
    prev = TOKEN.findall(before)
    post = TOKEN.findall(after)
    if prev == post:
        return []
    old = set(prev)
    new = set(post)
    diff = old ^ new
    kinds = []
    if "await" in old - new:
        kinds.append("lost_wait")
    if diff & {
        "if",
        "unless",
        "and",
        "or",
        "not",
        "!",
        "&&",
        "||",
        "==",
        "!=",
        "===",
        "!==",
        "<=",
        ">=",
        "<",
        ">",
        "in",
        "is",
        "??",
        "?.",
        "?",
    }:
        kinds.append("branch")
    if diff & {"null", "None", "nil", "undefined", "true", "false", "True", "False"}:
        kinds.append("value")
    if diff & {
        "return",
        "continue",
        "break",
        "throw",
        "raise",
        "yield",
        "catch",
        "except",
        "finally",
        "defer",
        "try",
    }:
        kinds.append("exit")
    if any(t[:1].isdigit() for t in diff):
        kinds.append("number")
    if (
        "(" in prev
        and "(" in post
        and (
            prev.count(",") != post.count(",") or (len(post) < len(prev) and old - new)
        )
    ):
        kinds.append("arguments")
    if re.search(r"(?i)(?:assert|expect\(|should\(|verify\()", after):
        kinds.append("assertion")
    if not kinds and ("." in prev or "(" in prev or "=" in prev) and len(prev) >= 4:
        kinds.append("substitution")
    return kinds


def events(files):
    """Pair close statements within the same edit, never across a hunk."""
    for f in files:
        if PurePosixPath(f["filename"]).suffix.lower() not in SOURCE_EXT:
            continue
        for block in changes(f):
            old = [(n, s.strip()) for n, s in block.old if clean(s)]
            new = [(n, s.strip()) for n, s in block.new if clean(s)]
            if not old or not new:
                continue
            # Bound pathological generated edits. The ordinary review still gets all lines.
            seen = {a for _, a in old}
            for i, (line, after) in enumerate(new):
                if after in seen:
                    continue
                middle = i * len(old) // len(new)
                best = None
                for n, before in old[max(middle - 6, 0) : middle + 7]:
                    if len(after) > len(before) * 4 or len(before) > len(after) * 4:
                        continue
                    sm = SequenceMatcher(None, before[:360], after[:360])
                    if sm.quick_ratio() < 0.46:
                        continue
                    ratio = sm.ratio()
                    if ratio < 0.46 or (best and ratio <= best[0]):
                        continue
                    best = ratio, n, before
                if not best:
                    continue
                sim, n, before = best
                kinds = classify(before, after)
                if not kinds:
                    continue
                yield {
                    "path": f["filename"],
                    "line": line,
                    "old_line": n,
                    "before": before[:440],
                    "after": after[:440],
                    "signals": kinds,
                    "similarity": round(sim, 3),
                }
