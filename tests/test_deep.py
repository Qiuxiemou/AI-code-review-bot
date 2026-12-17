"""Regression checks for local review. Test inputs do not need the benchmark."""

from unittest.mock import Mock

import pytest
from review_core.deep_review import deep_review
from review_core.diff_parser import get_allowed_positions
from review_core.recheck import enhanced_review
from test_context_checks import patch, policy
from worker import publish_review as worker


def run(rows, rule=None, previous=(), expanded=True):
    fs = [patch(p, a, b) for p, a, b in rows]
    comments, events = deep_review(
        fs,
        list(previous),
        sources={p: b for p, a, b in rows},
        standards=policy(rule),
        expanded=expanded,
    )
    allowed = {(x["path"], x["line"]) for x in get_allowed_positions(fs)}
    assert all(
        c["side"] == "RIGHT" and (c["path"], c["line"]) in allowed for c in comments
    )
    return comments, [x["rule"] for x in events]


def test_py_separate_and_idempotent():
    src = "def transfer(amount):\n    return amount\n\ndef store(ledger):\n    ledger.flush()"
    rows = [("batch.py", "", src)]
    assert not run(rows, "py1", expanded=False)[1]
    assert not run(rows)[1]
    notes, rules = run(rows, "py1")
    assert rules == ["py1", "py1"]
    assert "transfer" in notes[0]["body"] and "ledger" in notes[1]["body"]
    assert run(rows, "py1", notes) == (notes, [])
    assert run(rows, "py1", notes[:1]) == (notes, ["py1"])
    assert run([("clean.py", "", "def use(n:int) -> int:\n    return n")], "py1") == (
        [],
        [],
    )


def test_overloads_and_bad_syntax():
    for text in [
        "def broken(",
        "from typing import overload\n@overload\ndef demo(x): ...",
    ]:
        assert not run([("a.py", "", text)], "py1")[1]


@pytest.mark.parametrize(
    "ext,bad,good,rule,standard",
    [
        (
            "tcl",
            "proc wait_every {idx n} {\n if {$idx % $n != 0} {\n read $s 1\n }\n}",
            "!= 0",
            "tcl.frequency",
            None,
        ),
        (
            "swift",
            "class MockStore: Loading, @unchecked Sendable {\n}",
            "class MockStore",
            "swift.sendable_subclass",
            "ios12",
        ),
        (
            "cs",
            "using Microsoft.VisualStudio.TestTools.UnitTesting;\nclass C { [Fact] void Ok() {} }",
            "Microsoft.VisualStudio.TestTools.UnitTesting",
            "cs.mixed_runner",
            "cs19",
        ),
        (
            "tsx",
            'const x = <div className="px-4 my-1"/>;',
            "px-4 my-1",
            "js.utilities",
            "js15",
        ),
        ("tsx", "const d = task?.count ?? '0';", "'0'", "js.numeric_default", None),
        (
            "swift",
            "let frame = event.targetFrame\nlet origin = frame?.securityOrigin",
            "targetFrame",
            "swift.frame_source",
            None,
        ),
        (
            "c",
            "void f(struct state s) {\n int save = s.number;\n}",
            "int save = s.number;",
            "c.unused",
            "c4",
        ),
        (
            "py",
            "def make():\n    return Cart(\n        item_price_unit=Decimal(0),\n        total_price=0,\n    )",
            "total_price=0",
            "py.money_unit",
            None,
        ),
    ],
)
def test_pairs(ext, bad, good, rule, standard):
    replacement = {
        "!= 0": "== 0",
        "class MockStore": "final class MockStore",
        "Microsoft.VisualStudio.TestTools.UnitTesting": "Xunit",
        "px-4 my-1": "my-1 px-4",
        "'0'": "0",
        "targetFrame": "sourceFrame",
        "int save = s.number;": "int save = s.number;\n use(save);",
        "total_price=0": "total_price=Decimal(0)",
    }[good]
    assert rule in run([("x." + ext, "", bad)], standard)[1]
    assert (
        rule not in run([("x." + ext, "", bad.replace(good, replacement))], standard)[1]
    )


def test_guard_must_move():
    head = '#[cfg(feature = "extra")]\n'
    ty = "pub enum Mode {\n A,\n}\n"
    rest = "#[derive(Clone)]\npub struct Options {}"
    old = (
        ty
        + head
        + "impl Default for Mode {\n fn default() -> Self {Self::A}\n}\n"
        + rest
    )
    new = "#[derive(Default)]\n" + ty.replace(" A,", " #[default]\n A,")
    assert run([("opts.rs", old, new + head + rest)])[1] == ["rust.orphan_cfg"]
    assert not run([("opts.rs", old, new + rest)])[1]


def test_contract_requires_matching_test():
    controller = '@Post("/unarchive")\n@Roles("GROUP_MEMBER")\n'
    spec = (
        'it("reject non-admin", () => client.post("/groups/42/unarchive").expect(403));'
    )
    rows = [("archive.controller.ts", "", controller), ("archive.spec.ts", "", spec)]
    assert run(rows)[1] == ["js.role_contract"]
    assert run(rows[:1])[1] == []
    assert (
        run([rows[0], ("other.spec.ts", "", spec.replace("unarchive", "delete"))])[1]
        == []
    )


def test_no_unrelated_anchor_or_unverified_full_file():
    f = patch("a.py", "def a():\n    return 2", "def a():\n    return 3")
    assert deep_review(
        [f], [], sources={"a.py": "def b():\n    return 999"}, standards=policy("py1")
    ) == ([], [])
    f = patch("a.py", "def a():\n    return 2", "")
    assert deep_review([f], [], standards=policy("py1")) == ([], [])
    f = patch("a.ts", "let x=1;", "let x=2;")
    with pytest.raises(ValueError):
        deep_review([f], [dict(path="a.ts", line=2, body="【注释】test", side="RIGHT")])


def test_no_new_model_calls():
    f = patch(
        "test.swift",
        "",
        "let frame = event.targetFrame\nlet origin = frame?.securityOrigin",
    )
    model = Mock(return_value={"comments": []})
    ordinary = enhanced_review([f], "head", model)
    calls = model.call_count
    model.reset_mock()
    full = enhanced_review([f], "head", model, exhaustive=True)
    assert model.call_count == calls
    assert all("sourceFrame" not in c["body"] for c in ordinary)
    assert any("sourceFrame" in c["body"] for c in full)


def test_cli_must_preview(monkeypatch):
    with pytest.raises(ValueError):
        worker.run_ai_review(1, True, exhaustive=True)
    monkeypatch.setattr(worker, "run_ai_review", Mock())
    monkeypatch.setattr(
        "sys.argv", ["worker.publish_review", "1", "--exhaustive", "--publish"]
    )
    with pytest.raises(SystemExit):
        worker.main()
    worker.run_ai_review.assert_not_called()
    monkeypatch.setattr("sys.argv", ["worker.publish_review", "1", "--exhaustive"])
    worker.main()
    worker.run_ai_review.assert_called_once_with(
        pr_number=1, publish=False, preview_advisory=False, exhaustive=True
    )


def test_view_binding_needs_both_sides():
    page = """import {Card} from './panel';
const [loading,setLoading] = useState(false);
async function submit() {
    setLoading(true);
    try {
        if (inline) {
            setSuccess(true);
        } else { close(); }
    } catch (err) { setLoading(false); }
}
const ui=<Card inline={inline} loading={loading} success={success} />;"""
    earlier = page.replace("./panel", "./Panel").replace(
        "setSuccess(true);", "setSuccess(true);\n setLoading(false);"
    )
    view = """export const Card = ({loading,success}) => (
    <button disabled={loading || success} className={loading || !success ? 'invisible' : 'done'}/>
);"""
    row = ("page.tsx", earlier, page)
    assert run([row])[1] == []
    assert run([row, ("panel.tsx", "", view)])[1] == ["js.stuck_state"]
    assert (
        run([row, ("panel.tsx", "", view.replace("loading || !success", "!success"))])[
            1
        ]
        == []
    )


def test_import_move_needs_config_and_caller():
    line = 'import { db } from "@pkg/db/api";\n'
    row = (
        "base/helper.ts",
        line + "const select = () => 1;\ndb.read();",
        line + "export const select = () => 1;",
    )
    cfg = ("base/tsconfig.json", '[\n  "../db/api"\n]', "[]")
    other = (
        "tools/main.ts",
        "",
        line
        + "import { select } from '../base/helper';\nconst t=select();\ndb.read(t);",
    )
    assert run([row, cfg, other])[1] == ["js.moved_import"]
    assert not run([row, cfg])[1]
    assert not run([row, other])[1]
    assert not run([(row[0], row[1], row[2] + "\ndb.read();"), cfg, other])[1]
