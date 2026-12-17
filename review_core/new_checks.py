"""Opt-in diagnostics for verified snapshots and aligned JSON patches."""

import json
import posixpath
import re

from .backend_review import python
from .change_semantics import JS_EXT
from .evidence import changes
from .frontend_review import modules, test_contracts, transferred
from .linked_review import moved_import, render_state
from .runtime_review import core, managed, orphaned_cfg, swift
from .standards import approved


def packaging(u, units, files):
    if (
        "rs14" in u.rules
        and u.path.endswith(("/src/config.rs", "/src/config_v1/mod.rs"))
        and not any(f["filename"].endswith("schema.json") for f in files)
    ):
        for n, line in u.edits.items():
            if (
                line.strip() == "#[default]"
                and "impl Default for " in u.old
                and "pub enum " in u.text
            ):
                yield (
                    "rust.schema",
                    n,
                    "格式",
                    "配置枚举从手写 Default 改为派生默认值，补丁中未包含生成的 schema。请执行对应版本的生成检查，确认序列化默认值未变，若有差异一并提交。",
                )
                break
    if "rs13" not in u.rules or not u.path.endswith("Cargo.toml"):
        return
    name = re.search(r'(?m)^name = "([^"]+)"', u.text)
    if not name:
        return
    for n, s in u.edits.items():
        if not re.match(r'^version = "[\d.]+"', s) or not re.search(
            r'(?m)^version = "[\d.]+"', u.old
        ):
            continue
        notes = [
            f
            for f in files
            if f["filename"].startswith(".changes/") and f["filename"].endswith(".md")
        ]
        if (
            notes
            and any(
                p.startswith(posixpath.dirname(u.path) + "/src/") and p.endswith(".rs")
                for p in units
            )
            and all(" +0,0 @@" in (f.get("patch") or "") for f in notes)
            and any("\n-" + name[1] + ":" in f["patch"] for f in notes)
        ):
            yield (
                "rust.release",
                n,
                "格式",
                f"{name[1]} 递增了版本，.changes 中只删除了条目。请确认这是消费变更记录的发布提交并核对 CHANGELOG。若是普通功能提交，请按项目规则附上新的变更文件。",
            )
        for dep, version, path in re.findall(
            r'(?m)^([\w-]+) = \{ version = "(\d+\.\d+\.\d+)", [^{}\n]*path = "([^"]+)"',
            u.text,
        ):
            other = units.get(
                posixpath.normpath(
                    posixpath.join(posixpath.dirname(u.path), path, "Cargo.toml")
                )
            )
            if not other or f'name = "{dep}"' not in other.text:
                continue
            ver = next(
                (
                    v[1]
                    for t in other.edits.values()
                    if (v := re.fullmatch(r'version = "(\d+\.\d+\.\d+)"', t))
                ),
                None,
            )
            if ver and ver != version and f'version = "{version}"' in other.old:
                yield (
                    "rust.local_version",
                    n,
                    "格式",
                    f"{name[1]} 版本更新时，对同批修改的 {dep} 仍声明 {version}，本地路径实际使用 {ver}。兼容范围可能允许两者，若依赖新修复，请同步最低版本并验证发布包。",
                )


def dispatch(u, f, paths, files, units):
    p = u.path
    if p.endswith(JS_EXT):
        yield from modules(u, f, paths)
        yield from transferred(u)
        yield from test_contracts(u, units)
        yield from render_state(u, units)
        yield from moved_import(u, units, files)
    elif p.endswith(".py"):
        yield from python(u)
    elif p.endswith(".cs"):
        yield from managed(u, f)
    elif p.endswith(".swift"):
        yield from swift(u, f)
    elif p.endswith((".c", ".tcl", ".rs")):
        yield from core(u, f, units)
    if p.endswith(".rs"):
        yield from orphaned_cfg(u)
    if p.endswith((".rs", "Cargo.toml")):
        yield from packaging(u, units, files)


def json_layout(f, rules):
    for b in changes(f):
        for n, s in b.new:
            if (
                "js17" in rules
                and "/locales/" in f["filename"]
                and re.match(r'^    "[^"]+": "', s)
            ):
                yield (
                    "json.locale",
                    n,
                    "格式",
                    "语言包键值行使用四空格。项目对 JSON 和 YAML 有单独的两空格规则，请按实际嵌套层级格式化，保持翻译字符串不变。",
                )
                return
            if (
                "web3" in rules
                and re.match(r'^"[^"]+": \[', s)
                and any(a.strip() == s and a.startswith("    ") for _, a in b.old)
            ):
                yield (
                    "json.layout",
                    n,
                    "格式",
                    "嵌套数组的键被移到了第一列，与相邻属性不对齐。请在不改变数组内容和层级的前提下恢复缩进，并检查生成工具的格式选项。",
                )
                return


def terms(u):
    if "/locales/" not in u.path:
        return
    try:
        now = json.loads(u.text)
        old = json.loads(u.old)
    except (ValueError, RecursionError):
        return
    if type(now) is not dict or type(old) is not dict:
        return
    for n, s in u.edits.items():
        if not (m := re.match(r'\s*"([A-Za-z]{3,})": "', s)):
            continue
        key = m[1]
        v = old.get(key)
        if (
            not isinstance(v, str)
            or len(v) < 2
            or v == now.get(key)
            or not isinstance(now.get(key), str)
        ):
            continue
        for sentence, translated in now.items():
            if not isinstance(translated, str) or not re.fullmatch(
                r"(?:enter|change|edit|update) (?:your )?" + key, sentence, re.I
            ):
                continue
            if v in translated and now[key] not in translated:
                yield (
                    "json.term",
                    n,
                    "格式",
                    f"修改了 {key} 的译法，但同一语言包中 {sentence} 仍使用原词。若对应同一个字段，请统一标签和输入提示的用语。",
                )
                return


def extra(files, units, standards):
    paths = {f["filename"] for f in files}
    rules = approved(standards)
    for f in files:
        p = f["filename"]
        if p.endswith(".json") and f.get("patch"):
            if p in units:
                for args in terms(units[p]):
                    yield p, *args
            gen = json_layout(f, rules)
        elif p in units and units[p].edits:
            gen = dispatch(units[p], f, paths, files, units)
        else:
            continue
        reported = set()
        for rule, n, category, msg in gen:
            if rule != "js.union_width" and rule in reported:
                continue
            reported.add(rule)
            yield p, rule, n, category, msg
