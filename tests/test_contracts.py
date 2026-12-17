import difflib
import hashlib
from unittest.mock import patch

import pytest
from review_core.contracts import detect
from review_core.evidence import events, preimage
from review_core.recheck import enhanced_review, evidence, strengthen, targeted
from review_core.standards import CATALOG


def policy(code):
    if not code:
        return None
    name, rule = CATALOG[code]
    return f"## 1. {name}\n\n**Success Criteria:** {rule}\n"


def fixture(path, old, new):
    diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm=""))
    return {"filename": path, "patch": "\n".join(diff[2:])}


read = """function lookup() { try { return [1]; } catch(e) { log(e); } }
function get(): number[] {
 const result = lookup();
 %s
 return [];
}"""
send = """class Api {
 list({area}: {area?: string}) {
   return this.query({%s});
 }
 query({area}: {area?:string}) {return db.find(area);}
}"""
bulk = """async function store(){
 const orig = await db.jobs.findMany({select: {phase: true}});
 await db.jobs.updateMany({where: {id:{in:orig.map(x=>x.id)}}, data: {phase: 2}});
 const saved = await db.jobs.findMany({where:{id:{in:orig.map(x=>x.id)}},select:{phase: true}});
 const report = %s.map((item)=>({oldPhase:item.phase}));
}"""
state = """function Page() {
 const [draft, writeDraft] = useState<string>("");
 %s
 function save(){ if (!draft) { return; } store(draft); }
 return <Form onSave={save}/>;
}"""
pending = """function View() {
 const { rows, isLoading } = useRows();
 %s
 return <>{rows.map(render)}<Button onClick={handleSave}/></>;
}"""
wait = """class Example: XCTestCase {
 func testDownload() %s{
 %s
 download(url) { result in
 XCTAssertEqual(result, "ok")
 %s
 }
 %s
 }
}"""
life = """class Example: XCTestCase {
 override func tearDown() async throws {
 if skipTheme {
 %s
 }
 try await super.tearDown()
 }
}"""
error = """enum Err { Read {error: std::io::Error}, Setup {error: std::io::Error} }
impl std::error::Error for Err {
 fn source(&self)->Option<&(dyn std::error::Error + 'static)> {
 match self {
 Self::Read {error}=>Some(error),
 %s
 _=>None,
 }
 }
}"""
model = """class Request(BaseModel):
    class Config:
        extra = "%s"
"""
fallback = """def load(s):
    try:
        decoded = json.loads(s)
    except %s:
        decoded = {}
    return decoded"""
CASES = [
    (
        "return.guard",
        "a.ts",
        None,
        read % "if (result) { return result; }",
        read % "return result;",
        read % "if (result != null) return result;",
    ),
    ("delegate.argument", "a.ts", None, "", send % "", send % "area"),
    (
        "state.unwritten",
        "v.tsx",
        None,
        "",
        state % "",
        state % "useEffect(()=>writeDraft(value), [value]);",
    ),
    (
        "ui.loading",
        "v.tsx",
        None,
        "",
        pending % "",
        pending % "if (isLoading) return <Waiting/>;",
    ),
    ("history.after_write", "jobs.ts", None, "", bulk % "saved", bulk % "orig"),
    (
        "test.wait",
        "A.swift",
        None,
        wait
        % (
            "async ",
            'let exp = expectation(description: "load")',
            "exp.fulfill()",
            "await fulfillment(of: [exp], timeout: 1)",
        ),
        wait % ("", "", "", ""),
        wait
        % (
            "",
            'let exp=expectation(description:"load")',
            "exp.fulfill()",
            "wait(for: [exp], timeout: 2)",
        ),
    ),
    ("test.cleanup", "A.swift", None, "", life % "return", life % "reset()"),
    (
        "test.visibility",
        "A.swift",
        "ios11",
        "class T: XCTestCase {\n func help() {}\n}",
        "class T: XCTestCase {\n public func help() {}\n}",
        "class T: XCTestCase {\n private func help() {}\n}",
    ),
    (
        "error.source",
        "a.rs",
        None,
        "",
        error % "",
        error % "Self::Setup {error}=>Some(error),",
    ),
    (
        "enum.compat",
        "a.rs",
        "rs9",
        "",
        "#[derive(Debug)]\npub enum MyError { Failed }",
        "#[non_exhaustive]\n#[derive(Debug)]\npub enum MyError { Failed }",
    ),
    (
        "path.utf8",
        "a.rs",
        "rs16",
        "",
        'fn f(){path.to_str().expect("path");}',
        "fn f(){path.to_string_lossy();}",
    ),
    (
        "rust.width",
        "a.rs",
        "rs3",
        "",
        'let x = read(input).expect("' + "a" * 90 + '");',
        'let x = read(input)\n  .expect("invalid");',
    ),
    ("pydantic.config", "a.py", "py14", "", model % "allow", model % "forbid"),
    (
        "json.fallback",
        "a.py",
        None,
        "",
        fallback % "Exception",
        fallback % "json.JSONDecodeError",
    ),
    (
        "types.logic",
        "types.ts",
        "web5",
        "",
        "export function parse(o: string){ return o.trim(); }",
        "export type Name = string;",
    ),
    (
        "jsx.quotes",
        "v.tsx",
        "js18",
        "const a=<b id='q'/>;",
        'const a=<b title="r"/>;',
        "const a=<b title='r'/>;",
    ),
]


@pytest.mark.parametrize("key,path,code,old,bad,good", CASES, ids=[c[0] for c in CASES])
def test_detect_and_suppress(key, path, code, old, bad, good):
    for text, present in [(bad, True), (good, False)]:
        f = fixture(path, old, text)
        findings = detect([f], {path: text}, policy(code))
        if present:
            assert [i["rule"] for i in findings] == [key]
            if code:
                assert detect([f], {path: text}) == []
        else:
            assert not findings


def test_no_inference_for_unknown_receiver():
    t = send.replace("this.query", "network.query") % ""
    assert not detect([fixture("x.ts", "", t)])


def test_incomplete_and_stale_sources():
    f = fixture("a.ts", "let a=1;\nconst b=2;", "let a=3;\nconst b=2;")
    assert preimage(f, "let a=3;\nconst b=2;") == "let a=1;\nconst b=2;\n"
    assert preimage(f, "let a=3;\nconst b=3;") is None
    assert (
        preimage(dict(f, patch=f["patch"].split("\n const")[0]), "let a=3;\nconst b=2;")
        is None
    )


def test_two_hunks_around_deleted_line():
    s = "".join("v" + str(i) + "\n" for i in range(30))
    t = s.replace("v1\n", "").replace("v24\n", "v24\nx\n")
    f = fixture("code.py", s, t)
    assert preimage(f, t) == s


def test_before_and_after_same_hunk_only():
    f = fixture("a.py", "await send(thing)", "send(thing)")
    assert "lost_wait" in next(iter(events([f])))["signals"]
    assert not list(
        events(
            [
                dict(
                    f,
                    patch="@@ -1 +1,0 @@\n-await send(thing)\n@@ -9,0 +9 @@\n+send(thing)",
                )
            ]
        )
    )


def test_native_evidence_is_pinned():
    source = "value = x\n"
    f = fixture("code.py", "", source)
    record = {
        "code.py": {
            "sha256": hashlib.sha256(source.encode()).hexdigest(),
            "items": [[1, "F821", "name"]],
        }
    }
    assert len(evidence([f], {}, record)[1]) == 1
    record["code.py"]["items"][0][0] = 3
    with pytest.raises(ValueError):
        evidence([f], {}, record)
    record["code.py"]["sha256"] = "bad"
    with pytest.raises(ValueError):
        evidence([f], {}, record)


def test_no_extra_provider_calls_by_default():
    seen = []

    def model(payload):
        seen.append(payload)
        return {"comments": []}

    f = fixture("a.ts", "", send % "")
    before = enhanced_review([f], "sha", model)
    assert len(seen) == 2 and len(before) == 1
    assert enhanced_review([f], "sha", model, followup=True) == before
    assert len(seen) == 5 and seen[-1]["previous"] == before
    assert seen[-1]["review_scope"] == "behavior_followup"


def test_replacement_is_narrow():
    f = fixture("a.ts", "", send % "")
    found = detect([f])
    c = found[0]["comment"]
    stale = dict(
        c, body="【格式】Biome 的 noUnusedFunctionParameters 检查发现未使用的形参。"
    )
    independent = dict(c, body="【注释】方法描述未更新。")
    assert strengthen([stale, independent], found)[0] == [independent, c]
    assert strengthen([dict(stale, path="other.ts")], found)[0][0]["path"] == "other.ts"


def test_only_current_chunk_is_legal():
    f = fixture("x.py", "", "\n".join(f"v{i} = {i}" for i in range(99)))

    def wrong(p):
        return {
            "comments": [
                {
                    "path": "x.py",
                    "line": 99,
                    "body": "【功能】跨分片定位。",
                    "side": "RIGHT",
                }
            ]
        }

    with pytest.raises(ValueError):
        targeted([f], "sha", [], wrong, limit=100)


def test_worker_config_is_explicit(monkeypatch):
    from worker import publish_review as w

    monkeypatch.setenv("REVIEW_FOLLOWUP", "1")
    monkeypatch.setenv("REVIEW_CONTRACTS", "0")
    with (
        patch.object(w, "get_pr_details", return_value={"head": {"sha": "h"}}),
        patch.object(w, "get_pr_files", return_value=[fixture("a.py", "", "print(1)")]),
        patch.object(w, "get_ci_results", return_value=None),
        patch.object(w, "get_review_sources", return_value={}),
        patch.object(w, "run_review", return_value=[]) as review,
    ):
        assert w.run_ai_review(1) == []
        assert (
            review.call_args.kwargs["followup"]
            and not review.call_args.kwargs["enabled"]
        )


def test_followup_uses_trusted_template_only(monkeypatch):
    import json

    from review_core.llm_client import review_diff

    monkeypatch.setenv("GEMINI_API_KEY", "mock")
    monkeypatch.setenv("GEMINI_MODEL", "mock")
    with patch("review_core.llm_client.httpx.Client") as client:
        post = client.return_value.__enter__.return_value.post
        post.return_value.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": '{"comments":[]}'}]}}]
        }
        for stage, scope, expected in [
            ("behavior", "behavior_followup", False),
            ("omissions", "", False),
            ("omissions", "behavior_followup", True),
        ]:
            request = {
                "stage": stage,
                "review_scope": scope,
                "diff": [{"text": "untrusted_value"}],
            }
            assert review_diff(request) == {"comments": []}
            prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
            instructions, encoded = prompt.rstrip().rsplit("\n", 1)
            assert json.loads(encoded) == request
            assert ("功能复核清单" in instructions) == expected
            assert "untrusted_value" not in instructions
