"""Small regression pairs for the V7 live path. No label or PR data needed."""

import pytest
from review_core.recheck import enhanced_review
from review_core.review_delta import extend_review
from test_context_checks import patch, policy


def scan(*rows, rule=None, prior=(), advice=False):
    files = [patch(p, a, b) for p, a, b in rows]
    comments, log = extend_review(
        files,
        prior,
        sources={p: b for p, a, b in rows},
        standards=policy(rule),
        include_advice=advice,
    )
    return [i["rule"] for i in log], comments


@pytest.mark.parametrize(
    "rule,bad,ok",
    [
        (
            "no-duplicate-case",
            "switch(x){case a: f();case a: h();}",
            "switch(x){case a: f();case b: h();}",
        ),
        (
            "no-dupe-keys",
            "let x={16:1,0x10:2};",
            "let x={__proto__:null,['__proto__']:1};",
        ),
        (
            "no-self-compare",
            "if (count >= count) done();",
            "if (count >= size) done();",
        ),
        (
            "valid-typeof",
            'const b = typeof item === "bool";',
            'const b = typeof item === "boolean";',
        ),
        ("no-compare-neg-zero", "if (x === -0) f();", "if(Object.is(x,-0)) f();"),
        ("use-isnan", "if (x !== Number.NaN) f();", "if(!Number.isNaN(x)) f();"),
        (
            "no-sparse-arrays",
            "const xs = [x, /* reserved */ ,z];",
            "const xs = [x, undefined,z,];",
        ),
        ("radix", "const x=Number.parseInt(v);", "const x=Number.parseInt(v, 16);"),
        (
            "js.unused_local",
            "function f() { const x = 3; }",
            "function f() { const x = 3; return x; }",
        ),
        (
            "audit.literal",
            "db.update({status: State.OK});\nlog({oldStatus: State.OK});",
            "db.update({status: State.OK});\nlog({oldStatus: last.status});",
        ),
    ],
)
def test_js_pairs(rule, bad, ok):
    assert rule in scan(("a.js", "", bad))[0]
    assert rule not in scan(("a.js", "", ok))[0]


@pytest.mark.parametrize(
    "code",
    [
        "const f = parseInt => parseInt(s);",
        "const { parseInt } = helpers; parseInt(s);",
        "function g(parseInt) {return parseInt(s);}",
        "parseInt(...arr);",
        "/* exclude NaN */ if (x != null && x === x) run();",
        "const text='Number.parseInt(s)';",
        "const broken = { + ; parseInt(s);",
    ],
)
def test_suppressions(code):
    assert not scan(("x.js", "", code))[0]


def test_identical_calls_and_replay():
    old = "parseInt(x);"
    row = ("new.ts", old, old + "\n" + old + "\n" + old)
    names, issues = scan(row)
    assert names == ["radix"] and issues[0]["line"] == 2 and "第 3" in issues[0]["body"]
    assert scan(row, prior=issues) == ([], issues)
    assert not scan(("x.ts", old, "  " + old))[0]


def test_changed_declaration():
    row = ("old.ts", "export type Range = { ids: number[]; total: number; };", "")
    target = (
        "new.ts",
        'import type { Range } from "./old";',
        "export type Range = { ids: string[]; total: number; };",
    )
    assert "ts.moved_field" in scan(row, target)[0]
    assert not scan(row, ("also.ts", *row[1:]), target)[0]
    assert not scan(row, ("new.ts", target[1], row[1]))[0]


def test_explicit_promise():
    contract = ("api.ts", "", "interface API { save(): Promise<number>; }")
    impl = (
        "use.ts",
        "",
        "class Job implements API { async save() { await store(); } }",
    )
    assert "ts.dropped_result" in scan(contract, impl)[0]
    assert not scan(contract, ("use.ts", "", impl[2].replace("await", "return await")))[
        0
    ]
    assert not scan(("api.ts", "", contract[2].replace("number", "void")), impl)[0]
    assert not scan(impl)[0]


def test_hook_removed_but_use_remains():
    old = 'import { useApp } from "m";\nfunction f() {\n const app = useApp();\n app.go();\n}'
    new = 'import { run } from "m";\nfunction f() {\n app.go();\n}'
    assert scan(("ui.tsx", old, new))[0] == ["react.lost_binding"]
    assert not scan(("ui.tsx", old, new.replace("f()", "f(app)")))[0]


def test_default_removed():
    old = "const upper = x.limit ?? 50;\nif (text.length > upper) fail();"
    new = "if (text.length > x.limit) fail();"
    assert "js.lost_limit" in scan(("a.ts", old, new))[0]
    assert not scan(("a.ts", old, new.replace("x.limit", "(x.limit ?? 50)")))[0]


def test_controlled_advice():
    old = "export class StoreService {\n x = 1;\n}"
    row = ("store.service.ts", old, old.replace("1", "2"))
    assert not scan(row, rule="web1")[0]
    assert not scan(row, advice=True)[0]
    assert scan(row, rule="web1", advice=True)[0] == ["policy.class_file"]


def test_require_eof_marker_and_policy():
    diff = patch("a.ts", "f();", "g();")

    def names():
        return [
            i["rule"]
            for i in extend_review(
                [diff], [], sources={"a.ts": "g();"}, standards=policy("web3")
            )[1]
        ]

    assert not names()
    diff["patch"] += "\n\\ No newline at end of file"
    assert names() == ["web.eof"]


def test_display_name_only_in_same_hunk():
    script = "- script: xcode-select -s /Applications/Xcode_15.4.app/Contents/Developer\n  displayName: Run Xcode 16.1"
    assert scan(("build.yml", "", script))[0] == ["ci.version"]
    assert not scan(("build.yml", "", script.replace("16.1", "15.4")))[0]


def test_wait_replacement_is_specific():
    code = """class A: XCTestCase {
 func testLoad() {
  let e = expectation(description: "loaded")
  load(callback: callback)
  wait(for: [e])
  e.fulfill()
 }
}"""
    row = ("a.swift", "", code)
    c = {
        "path": "a.swift",
        "line": 4,
        "body": "【功能】取消了 callback 的等待。",
        "side": "RIGHT",
    }
    unrelated = dict(c, body="【功能】移除了第二项等待。")
    checks, out = scan(row, prior=[c, unrelated])
    assert (
        checks == ["swift.wait_order"]
        and len(out) == 2
        and unrelated in out
        and c not in out
    )
    assert not scan(
        (
            "a.swift",
            "",
            code.replace(
                "wait(for: [e])\n  e.fulfill()", "e.fulfill()\n  wait(for: [e])"
            ),
        )
    )[0]


def test_python_sets():
    before = "async def match(expected_ids: set[int]):\n    fetched_ids = await fetch()\n    if %s:\n        return False"
    assert scan(("a.py", "", before % "len(fetched_ids) != len(expected_ids)"))[0] == [
        "py.id_sets"
    ]
    assert not scan(("a.py", "", before % "fetched_ids != expected_ids"))[0]


def test_no_extra_model_call():
    calls = []

    def fake(payload):
        calls.append(payload["stage"])
        return {"comments": []}

    changes = [patch("val.js", "", "const x = parseInt(value);")]
    off = enhanced_review(changes, "test", fake, enabled=False)
    on = enhanced_review(changes, "test", fake)
    assert not off and any("parseInt" in x["body"] for x in on)
    assert calls == ["behavior", "omissions"] * 2
