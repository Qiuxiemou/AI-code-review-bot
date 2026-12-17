"""Local review. Keep diagnostic identity separate from the presentation of a thread."""

import re
from collections import defaultdict

from .change_semantics import JS_EXT
from .context_checks import eligible
from .diff_parser import get_allowed_positions
from .new_checks import extra
from .specifics import COMMON, details, individual
from .ui_checks import parameters
from .validator import validate_comments


def specific(files, src, units, swiftlint):
    yield from details(files, src, units, swiftlint)
    for p, u in units.items():
        if not u.edits:
            continue
        for rule, n, category, msg in individual(u):
            yield p, rule, n, category, msg
        if p.endswith(JS_EXT) and ".map(" in u.text:
            for _, n, category, msg in parameters(u):
                subject = re.search(r"([\w.]+)\.map\(", u.edits[n])
                if subject:
                    yield p, "js.parameter", n, category, f"{subject[1]} 的" + msg


def deep_review(
    files, prior, *, sources=None, standards=None, swiftlint=None, expanded=True
):
    allowed = get_allowed_positions(files)
    by_path = defaultdict(list)
    for c in validate_comments({"comments": prior}, allowed):
        by_path[c["path"]].append(c)
    anchors = {(a["path"], a["line"]) for a in allowed}
    units = eligible(files, sources, standards)
    output = []
    seen = set()

    def add(p, rule, n, category, msg, layer):
        if (p, n) not in anchors:
            return
        body = f"【{category}】" + msg
        if (p, rule, n) in seen:
            return
        pat = COMMON.get(rule)
        for c in by_path[p]:
            if body == c["body"] or (
                pat
                and (c["line"] == n or rule in {"web1", "web4", "flow10", "rs6", "rs7"})
                and re.search(pat, c["body"])
            ):
                return
        seen.add((p, rule, n))
        output.append(
            dict(
                rule=rule,
                comment={"path": p, "line": n, "side": "RIGHT", "body": body},
                layer=layer,
                advice=True,
                related=[],
            )
        )

    for args in extra(files, units, standards):
        add(*args, "review")
    if expanded:
        for args in specific(files, sources, units, swiftlint):
            add(*args, "site")
    return validate_comments(
        {"comments": [*prior, *(i["comment"] for i in output)]}, allowed
    ), output
