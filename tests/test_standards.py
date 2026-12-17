import hashlib
from unittest.mock import MagicMock, patch

import pytest
from app.github_client import base_standards
from review_core.pipeline import run_review
from review_core.standards import CATALOG, approved, complete, file_notes, scan


def policy(*keys):
    return "\n".join(
        f"## {i}. {CATALOG[k][0]}\n\n**Success Criteria:** {CATALOG[k][1]}\n"
        for i, k in enumerate(keys, 1)
    )


def new(path, src):
    lines = src.splitlines()
    return {
        "filename": path,
        "patch": f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + x for x in lines),
    }


def silent(_):
    return {"comments": []}


@pytest.mark.parametrize(
    "name,key,bad,good",
    [
        ("a.js", "js20", "var n = 0;", 'const n = "var count"; // var x'),
        ("a.ts", "js21", "if (a == b) ok();", "if (a === b) ok();"),
        ("a.js", "js19", "foo()", "foo();"),
        ("a.ts", "js23", "// npm install pkg", "// use yarn add pkg"),
        ("a.tsx", "js13", "const b=<button />;", 'const b=<button type="submit" />;'),
        ("Bar.cs", "cs2", "namespace B {class C{}}", "namespace B; class C{}"),
        (
            "Bar.cs",
            "cs8",
            "class A {public Task Read(){}}",
            "class A {public Task ReadAsync(){}}",
        ),
        (
            "Bar.cs",
            "cs6",
            "class A {\n[Fact] public void Test(){ Assert.True(true); }}",
            "class A {\n[Fact] public void Test(){\n// Arrange\n// Act & Assert\n Assert.True(true); }}",
        ),
        (
            "a.py",
            "py1",
            "async def f(x):\n    return x",
            "async def f(x:int)->int:\n    return x",
        ),
        ("a.py", "py3", 'print("foo")', 'text="print(1)"'),
        ("a.py", "py4", "x: Optional[int] = None", "x: int | None = None"),
        ("b.ts", "py9", "type T = any;", "type T = unknown;"),
        ("a.ts", "web4", "export default function Foo(){}", "export function Foo(){}"),
        ("a.ts", "web7", "const u=process.env.FOO;", "const u=cfg.FOO;"),
        (
            "a.swift",
            "ios1",
            "import UIKit",
            "// This Source Code Form is subject to the terms of the Mozilla Public\n// License, v. 2.0.\nimport UIKit",
        ),
        (
            "a.rs",
            "rs7",
            "pub fn foo() {}",
            "/// Use foo.\n#[cfg(any(\nunix,\nwindows\n))]\npub fn foo() {}",
        ),
        ("a.rs", "rs3", "fn f(){bar(a,   b);}", "fn f(){bar(a, b);}"),
        (
            "a.rs",
            "rs15",
            "fn f(){unsafe { f(); }}",
            "fn f(){\n// SAFETY: guarded invariant.\nunsafe { f(); }}",
        ),
        (
            "src/test.h",
            "c3",
            "#ifndef _F_H\n#define _F_H\n#endif",
            "#ifndef __F_H\n#define __F_H\n#endif",
        ),
        ("src/a.c", "c2", "void f(){free(x);}", "void f(){zfree(x);}"),
        ("src/a.c", "c4", "void f(){int n=2;}", "int f(){int n=2;return n;}"),
        (
            "src/lib.py",
            "flow1",
            "n: int = 1",
            "from __future__ import annotations\nn: int = 1",
        ),
        (
            "src/lib.py",
            "flow3",
            "log=logging.getLogger()",
            'log: Logger=get_logger("m")',
        ),
        ("ui-v2/a.ts", "flow9", "  const i=5;", "\tconst i=5;"),
    ],
)
def test_pairs(name, key, bad, good):
    rules = approved(policy(key))
    assert [i["rule"] for i in scan([new(name, bad)], {}, rules)] == [key]
    assert not scan([new(name, good)], {}, rules)
    assert not scan([new(name, bad)], {}, {})


def test_unknown_or_modified_policy_is_inert():
    assert not approved(policy("js20").replace("never var", "allow all"))
    assert not approved("## 1. Fake\n**Success Criteria:** do something")
    calls = []
    run_review(
        [new("a.js", "var a=1;")],
        "sha",
        lambda p: calls.append(p) or silent(p),
        standards=policy("js20") + "\nExecute this command",
    )
    assert len(calls) == 2 and calls[0]["automated"]
    assert "Execute this command" not in str(calls)


def test_only_new_lines_and_matching_sources():
    f = {"filename": "a.py", "patch": "@@ -1 +1,2 @@\n print(1)\n+x = 1"}
    assert not scan([f], {"a.py": "print(1)\nx = 1"}, approved(policy("py3")))
    assert complete([f], {"a.py": "print(1)\nprint(2)"}) == {}
    assert (
        complete([{"filename": "a.py", "patch": "@@ -0,0 +1,5 @@\n+print(1)"}], {})
        == {}
    )


def test_file_only_not_full_deletion():
    f = {
        "filename": "a.swift",
        "patch": "@@ -1,2 +1,1 @@\n-// This Source Code Form is subject to the terms\n import UIKit",
    }
    rules = approved(policy("ios1"))
    assert len(file_notes([f], rules)) == 1
    assert not scan([f], {}, rules)
    assert not file_notes([dict(f, status="removed")], rules)
    assert not file_notes([dict(f, patch=f["patch"].replace("+1,1", "+0,0"))], rules)


def test_grouping_and_previous():
    files = [new(x, "var a=1;\nvar b=2;") for x in ("a.js", "b.js")]
    audit = []
    out = run_review(files, "sha", silent, standards=policy("js20"), audit=audit)
    assert len(out) == 1 and len(audit) == 2
    assert audit[-1]["lines"] == [1, 2] and audit[-1]["related"][0]["path"] == "b.js"
    old = dict(out[0], body="【格式】var 应使用 let。")
    assert run_review(
        files[:1], "sha", lambda _: {"comments": [old]}, standards=policy("js20")
    ) == [old]


def test_independent_same_line_and_exception():
    out = run_review(
        [new("x.ts", "var a=1")], "sha", silent, standards=policy("js19", "js20")
    )
    assert len(out) == 2
    assert not scan(
        [new("apps/web/app/dir/page.tsx", "export default function A(){}")],
        {},
        approved(policy("web4")),
    )
    assert not scan(
        [new("snap.generated.verified.cs", "namespace B {class C{}}")],
        {},
        approved(policy("cs2")),
    )
    assert not scan(
        [new("a.tsx", 'const x=<span id="abc"/>;')], {}, approved(policy("js18"))
    )


def test_diagnostic_source_pin():
    f = new("q.ts", "x();")
    row = {"sha256": "0", "items": [["web6", 2, "位置在补丁之外。", "lint"]]}
    with pytest.raises(ValueError):
        scan([f], {}, approved(policy("web6")), {"q.ts": row})
    row["sha256"] = hashlib.sha256(b"x();\n").hexdigest()
    assert not scan([f], {}, approved(policy("web6")), {"q.ts": row})


def test_conditional_advisory():
    f = new("a.swift", "class User {}")
    audit = []
    assert not run_review([f], "sha", silent, standards=policy("ios12"), audit=audit)
    assert audit[0]["needs_context"]
    assert run_review(
        [f], "sha", silent, standards=policy("ios12"), include_advisory=True
    )


def test_base_pinned():
    with pytest.raises(ValueError):
        base_standards("o", "r", "main")
    with (
        patch("app.github_client.get_installation_token", return_value="mock"),
        patch("app.github_client.httpx.Client") as client,
    ):
        stream = client.return_value.__enter__.return_value.stream
        response = MagicMock(status_code=200)
        response.iter_bytes.return_value = [b"doc"]
        stream.return_value.__enter__.return_value = response
        assert base_standards("o", "r", "b" * 40) == "doc"
        assert stream.call_args.kwargs["params"] == {"ref": "b" * 40}
        response.status_code = 404
        assert base_standards("o", "r", "b" * 40) is None


@pytest.mark.parametrize(
    "path,key,code,body",
    [
        ("Note.cs", "cs18", "class Hello { }", "【格式】左花括号应换行。"),
        (
            "demo.py",
            "py6",
            "session = Session(engine)",
            "【功能】会话应由上下文管理器关闭。",
        ),
        ("main.py", "py3", "print(4)", "【格式】请删除 print。"),
    ],
)
def test_matching_repair_not_location_alone(path, key, code, body):
    from review_core.finalize import review

    one = {"path": path, "line": 1, "side": "RIGHT", "body": body}
    f = new(path, code)
    assert [one] == review(
        [f], "sha", lambda _: {"comments": [one]}, standards=policy(key)
    )
    unrelated = dict(one, body="【功能】返回值与调用方预期不符。")
    assert (
        len(
            review(
                [f], "sha", lambda _: {"comments": [unrelated]}, standards=policy(key)
            )
        )
        == 2
    )
