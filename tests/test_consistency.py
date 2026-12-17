"""Independent edge cases for new V8 checks and regression tests for suppression."""

import pytest
from review_core.recheck import enhanced_review
from review_core.review_consistency import inspect_changes
from test_context_checks import patch, policy


def scan(*rows, rule=None, advice=False, prior=()):
    fs = [patch(p, a, b) for p, a, b in rows]
    out, events = inspect_changes(
        fs,
        prior,
        sources={p: b for p, a, b in rows},
        standards=policy(rule),
        include_advice=advice,
    )
    return [e["rule"] for e in events], out


@pytest.mark.parametrize(
    "rule,good,bad",
    [
        ("key", "{'size':3, 'length':2}", "{'size':3, 'size':2}"),
        ("key", "{1:'x', False:'y'}", "{1:'x', True:'y'}"),
        ("keyword", "show(width=x, height=y)", "show(height=x, height=y)"),
        ("parameter", "def foo(x,/,*,y): pass", "def foo(x,/,*,x): pass"),
        ("parameter", "g=lambda a,*b: a", "g=lambda a,*a: a"),
    ],
)
def test_python_overwrite(rule, good, bad):
    assert scan(("module.py", good, bad))[0] == ["py.duplicate_" + rule]
    assert not scan(("module.py", bad, good))[0]


def test_first_arg_changed():
    good = "go(\n    width=x,\n    height=y\n)"
    bad = good.replace("width", "height")
    out = scan(("view.py", good, bad))[1]
    assert len(out) == 1 and out[0]["line"] == 2
    assert scan(("view.py", good, bad), prior=out) == ([], out)


@pytest.mark.parametrize(
    "text",
    [
        "f(**items, **kwargs)",
        "a = {x: 1, y: 2}",
        'a={"x":{"x":2}}',
        "f(x=1); g(x=1)",
        "f(x=",
    ],
)
def test_no_local_duplicate(text):
    assert not scan(("file.py", "", text))[0]


def test_preexisting_collision():
    assert not scan(("a.py", 'z={"x":1,"x":2}', 'z = {"x": 1, "x": 2}'))[0]


def test_python_binding_scopes():
    before = "def lookup(use):\n    if use:\n        from local import find\n        return find()"
    after = "from local import find\n" + before
    assert scan(("a.py", before, after), rule="flow12")[0] == ["py.local_import"]
    assert not scan(("a.py", before, after + "\nfind()"), rule="flow12")[0]
    assert not scan(("__init__.py", before, after), rule="flow12")[0]


def test_same_default_in_other_file():
    source = "class Factory:\n    def __init__(self,client=None,view=None):\n        self._client=client or Default\n        self.view=view or Screen(client)"
    other = "class Screen:\n    def __init__(self,client=None):\n        self.client=client or Default"
    assert scan(("a.py", "", source), ("b.py", "", other))[0] == []
    assert scan(
        ("a.py", "", source), ("b.py", "", other.replace("Default", "Special"))
    )[0] == ["py.default_argument"]
    assert not scan(
        ("a.py", "", source.replace("Screen(client)", "Screen(self._client)"))
    )[0]


def test_json_exception_overlap():
    after = "try:\n    value=json.loads(data)\nexcept Exception:\n    value={}"
    assert scan(("decode.py", "", after), rule="py15")[0] == ["py.json_fallback"]
    assert not scan(
        ("decode.py", "", after.replace("Exception", "json.JSONDecodeError")),
        rule="py15",
    )[0]
    prior = {
        "path": "decode.py",
        "line": 3,
        "body": "【功能】json.loads 应只捕获特定异常。",
        "side": "RIGHT",
    }
    assert not scan(("decode.py", "", after), rule="py15", prior=[prior])[0]


def test_grouped_prior():
    source = "def test_call():\n    pass\n\n\n    def f(x):\n        pass"
    row = ("test_one.py", "", source)
    assert scan(row, rule="py1")[0] == ["py.nested_types"]
    prior = {
        "path": row[0],
        "line": 1,
        "side": "RIGHT",
        "body": "【格式】补齐类型标注。 同文件另见第 5、9 行。",
    }
    assert not scan(row, rule="py1", prior=[prior])[0]


def test_prefer_service_url():
    source = """function show(){
 const shareUrl = doc.shareUrl || PLACEHOLDER;
 window.open(shareUrl);
}
function copy(){
 const shareUrl = PLACEHOLDER;
 clipboard.writeText(shareUrl);
}""".replace("PLACEHOLDER", chr(96) + "https://example.org/$" + "{doc.slug}" + chr(96))
    assert scan(("links.ts", "", source))[0] == ["js.url_divergence"]
    assert not scan(
        (
            "links.ts",
            "",
            source.replace(
                "shareUrl = " + chr(96), "shareUrl = doc.shareUrl || " + chr(96)
            ),
        )
    )[0]


def test_missing_close_call():
    old = """const handleClose = () => {
 setOpen(false);
 setText("");
};
if (many) {
 select(items);
} else {
 onChange(one);
 setOpen(false);
 handleClose();
}"""
    changed = old.replace("select(items);", "select(items);\n handleClose();")
    assert scan(("filter.tsx", old, changed.rsplit(" handleClose();", 1)[0] + "}"))[
        0
    ] == ["js.bypass_close"]
    assert not scan(("filter.tsx", old, changed))[0]


def test_stamp_order():
    assign = "last = Date()"
    guard = (
        "guard threshold <= 0 || last.timeIntervalSinceNow < -threshold else { return }"
    )
    assert scan(("limit.swift", "", assign + "\n" + guard))[0] == ["swift.elapsed"]
    assert not scan(("limit.swift", "", guard + "\n" + assign))[0]


def test_reset_before_disposal():
    old = "class Spec: XCTestCase {\n override func tearDown() {\n %s\n super.tearDown()\n }\n}"
    early = old % "StoreMock().reset()\n a = nil\n b = nil"
    late = old % "a = nil\n b = nil\n StoreMock().reset()"
    assert scan(("Store.swift", late, early))[0] == ["swift.reset_order"]
    assert not scan(("Store.swift", early, late))[0]


def test_testcase_rules_do_not_run_by_default():
    src = """class BrowserTest {
 [Fact]
 public void Example() {
    Browser.Equal(a,b);
 }
}"""
    row = ("Tests.cs", "", src)
    assert scan(row, rule="cs6", advice=True)[0] == ["opt.cs_segments"]
    assert not scan(row, rule="cs6")[0]
    assert not scan(row, advice=True)[0]


def test_private_helpers_require_corroboration():
    src = "void helperName(void) {}\nint run(void) { helperName(); return 0; }"
    row = ("part.c", "", src)
    assert scan(row, rule="c7", advice=True)[0] == ["opt.c_linkage"]
    assert not scan(
        row, ("api.h", "", "void helperName(void);"), rule="c7", advice=True
    )[0]
    assert not scan(("part.c", "", "static " + src), rule="c7", advice=True)[0]


def test_unwrap_inside_result_only():
    src = "fn exec() -> Result<()> {\n let t = shared.lock().unwrap().as_ref().unwrap();\n Ok(())\n}"
    assert scan(("state.rs", "", src))[0] == ["rust.lock_chain"]
    assert not scan(("state.rs", "", src.replace("Result<()>", "()")))[0]


def test_cross_translation():
    one = ("locales/zh/app.json", "", '"Title": "标题"')
    two = ("locales/zh/page.json", "", '"Title": "称谓"')
    assert scan(one, two, rule="js10", advice=True)[0] == ["opt.translation"]
    assert not scan(
        one, ("locales/en/page.json", "", two[-1]), rule="js10", advice=True
    )[0]


def test_no_extra_model_calls():
    calls = []

    def fake(payload):
        calls.append(payload["stage"])
        return {"comments": []}

    files = [patch("client.py", "", "run(size=1,size=2)")]
    active = enhanced_review(files, "sha", fake)
    assert len(active) == 1 and "重复" in active[0]["body"]
    assert not enhanced_review(files, "sha", fake, enabled=False)
    assert calls == ["behavior", "omissions"] * 2


def test_omitted_and_bad_context_not_trusted():
    fs = [patch("code.py", "x = 1", "f(x=1,x=2)")]
    for sources in (None, {"code.py": "x = 2"}):
        assert inspect_changes(fs, [], sources=sources) == ([], [])
