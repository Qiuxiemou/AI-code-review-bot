"""Compare changed JS boundaries with the code on the other end of the edge."""

import posixpath
import re


def render_state(u, units):
    # A deleted state update is not itself a valid inline location. Only emit
    # at a changed view binding if both sides of the interface are present.
    if "setLoading(false)" not in u.old or "setLoading(true)" not in u.text:
        return
    if u.old.count("setLoading(false)") <= u.text.count("setLoading(false)"):
        return
    if "finally" in u.text or not re.search(
        r"\[\s*loading,\s*setLoading\]\s*=\s*(?:React\.)?useState\(false\)", u.text
    ):
        return
    candidates = re.finditer(
        r"if \((\w+)\) \{[^{}]*\bsetSuccess\(true\);\s*setLoading\(false\);\s*\}", u.old
    )
    for branch in candidates:
        flag = branch[1]
        success = re.search(
            r"if \(" + flag + r"\) \{[^{}]*\bsetSuccess\(true\);\s*\}\s*else\s*\{",
            u.text,
        )
        if not success or "setLoading(true)" not in u.text[: success.start()]:
            continue
        # Decline resets outside the catch path and multiple success paths.
        if (
            not re.search(r"catch\s*\([^)]*\)\s*\{\s*setLoading\(false\)", u.text)
            or u.text.count("setLoading(false)") != 1
        ):
            continue
        for n, s in u.edits.items():
            m = re.fullmatch(
                r"""import \{([A-Z]\w*)\} from ['"](\.[^'"]+)['"];?""", s.strip()
            )
            if not m:
                continue
            jsx = re.search(r"<" + m[1] + r"\b([^<>]*)/>", u.text)
            if not jsx or not all(
                p in jsx[1]
                for p in ["loading={loading}", "success={success}", "={" + flag + "}"]
            ):
                continue
            path = posixpath.normpath(posixpath.join(posixpath.dirname(u.path), m[2]))
            views = [
                units[p] for p in (path, path + ".tsx", path + ".jsx") if p in units
            ]
            if len(views) != 1:
                continue
            view = views[0]
            if not re.search(r"export (?:const|function) " + m[1] + r"\b", view.text):
                continue
            if not re.search(
                r"loading\s*\|\|\s*!success\s*\?\s*['\"][^'\"]*invisible", view.text
            ):
                continue
            if not re.search(r"disabled=\{loading\s*\|\|\s*success\}", view.text):
                continue
            yield (
                "js.stuck_state",
                n,
                "功能",
                f"{m[1]} 在 loading 为真时会隐藏成功提示，并禁用表单。{flag} 分支删掉了 setLoading(false)，成功后仍向该视图传入 loading=true。请恢复重置，并测试无需跳转的成功路径。",
            )
            return


def moved_import(u, units, files):
    """An exported helper was split off but its module kept an obsolete import."""
    if "export const" not in u.text or "import " not in u.text:
        return
    folders = []
    parent = posixpath.dirname(u.path)
    while parent and parent != posixpath.dirname(parent):
        folders.append(parent)
        parent = posixpath.dirname(parent)
    configs = {
        f["filename"]: f.get("patch") or ""
        for f in files
        if f["filename"].endswith("/tsconfig.json")
    }
    cfg = next(
        (
            configs[d + "/tsconfig.json"]
            for d in folders
            if d + "/tsconfig.json" in configs
        ),
        "",
    )
    deleted = "\n".join(
        s[1:] for s in cfg.splitlines() if s.startswith("-") and not s.startswith("---")
    )
    added = "\n".join(s[1:] for s in cfg.splitlines() if s.startswith("+"))
    if not cfg:
        return
    for m in re.finditer(
        r"""(?m)^import \{[ \t]*(\w+)[ \t]*\} from ["'](@[^/]+/[^"']+)["'];?$""", u.text
    ):
        name, dep = m.groups()
        tail = dep.split("/", 1)[1]
        if m[0] not in u.old or not re.search(r"\b" + name + r"\.", u.old):
            continue
        if re.search(r"\b" + name + r"\b", u.text[: m.start()] + u.text[m.end() :]):
            continue
        old_ref = re.search(
            r"""["']((?:\.\./)+""" + re.escape(tail) + r""")["']""", deleted
        )
        if not old_ref or old_ref[1] in added:
            continue
        for n, s in u.edits.items():
            symbol = re.match(r"export const (\w+)\s*=", s.strip())
            if not symbol:
                continue
            remote = next(
                (
                    v
                    for v in units.values()
                    if v.path != u.path
                    and v.path.endswith((".ts", ".tsx"))
                    and m[0] in v.text
                    and posixpath.splitext(posixpath.basename(u.path))[0] in v.text
                    and re.search(r"\b" + symbol[1] + r"\(", v.text)
                    and name + "." in v.text
                ),
                None,
            )
            if remote:
                yield (
                    "js.moved_import",
                    n,
                    "格式",
                    f"把 {symbol[1]} 导出给 {posixpath.basename(remote.path)} 后，{name} 的调用已移出本包，tsconfig.json 也删掉对应引用。本模块仍直接导入 {dep} 且不再使用，请删除残留导入，避免继续依赖上层模块。",
                )
                break
