"""Exercise rules on tiny, paired regressions without benchmark-specific labels."""

import difflib

import pytest
from review_core.context_checks import augment
from review_core.recheck import enhanced_review
from review_core.standards import CATALOG


def patch(path, old, current):
    diff = list(
        difflib.unified_diff(old.splitlines(), current.splitlines(), lineterm="")
    )
    return {"filename": path, "patch": "\n".join(diff[2:])}


def policy(rule):
    if not rule:
        return None
    name, criterion = CATALOG[rule]
    return f"## 1. {name}\n\n**Success Criteria:** {criterion}\n"


def check(rows, rule=None, previous=()):
    files = [patch(p, a, b) for p, a, b in rows]
    src = {p: b for p, a, b in rows}
    out, log = augment(files, previous, sources=src, standards=policy(rule))
    return [i["rule"] for i in log], out


zero = 'const item = <span>{job.data?.rate %s ? job.data.rate.toString() : "unavailable"}</span>;'
old_cleanup = """class Example: XCTestCase {
 override func tearDown() {
 %s
 }
}"""
before = old_cleanup % "item = nil\n super.tearDown()"
after = old_cleanup.replace("tearDown() {", "tearDown() async throws {")
c_key = """void find(void *ptr) {
 /* key is in storage */
 const void *key = mapStoredKey2Key(m, ptr);
 target = mapFindLink(m, %s, NULL);
}"""
stored = """void update(Map *m, void *obj __stored_key) {
 void *copy = m->type->keyDup ? m->type->keyDup(m, obj) : obj;
 if (insert) mapFindLink(m, mapStoredKey2Key(m, obj), NULL);
 link = mapFindLink(m, %s, NULL);
}
void *mapFindLink(Map *m, void *key, void *out);
"""
pre = "# config\n" * 805
factory = "client = (pkg.A if enabled and secure else pkg.B)(options)"
fallback = 'def use(config):\n    value = config.name or ""\n    connect(name=value%s)'
meta = "[package]\nname='lib'\n"
decl = '/// <param name="x">Parameter.</param>\n/// <returns>%s</returns>\npublic int Apply(int x) { return x; }'
pub = "pub fn new_agent(id: u32) -> Self {\n Self { id }\n}"
mode = """impl Display for Mode {
 fn fmt(&self) {
 write!(f, "{}", match self {
 Self::On => "on",
 Self::Off => "off",
 Self::Quiet => "quiet",
 Self::Verbose => "%s",
 })
 }
}"""
reborrow = "fn build() {\n let h = make();\n let temp = &h;\n consume(*temp);\n}"
schema = """fn load() { merge(&mut value, patch); schema().iter_errors(&value); }
fn update(){ merge(&mut value, patch); %s target = serde_json::from_value(value)?; }"""
watch = """import XCTest
func run() {
 let pending = XCTWaiter.wait(for: [job], timeout: 1)
 %s
}"""
header = "/* settings */\n#define A 1\n#define B 2"
changed = header.replace("1", "3").replace("2", "4")
actor = "class Store {\n func populate() {}\n func reset() {}\n}"
updated = actor.replace("class", "final class").replace(
    " func populate", " @MainActor\n func populate"
)
call = "class Runner {\n func start() async {\n Store().populate()\n }\n}"
cases = [
    ("ui.zero", "A.tsx", None, "", zero % "", zero % "!= null"),
    ("python.fallback", "m.py", None, "", fallback % " or None", fallback % ""),
    ("python.dispatch", "m.py", "py23", "", factory, "client = pkg.A(options)"),
    (
        "python.size",
        "api/conf.py",
        "py5",
        pre,
        pre + "value: str = Field()",
        pre + "value: int = 2",
    ),
    ("swift.actor", "Store.swift", None, "", updated, actor),
    (
        "swift.sections",
        "Store.swift",
        "ios3",
        actor,
        updated,
        updated.replace(" @MainActor", " // MARK: Setup\n @MainActor"),
    ),
    (
        "swift.cleanup",
        "A.swift",
        None,
        before,
        after % "try await super.tearDown()\n item = nil",
        after % "item = nil\n try await super.tearDown()",
    ),
    (
        "swift.throwing_cleanup",
        "A.swift",
        None,
        old_cleanup % "super.tearDown()\n item = nil",
        after % "try await super.tearDown()\n item = nil",
        after % "item = nil\n try await super.tearDown()",
    ),
    (
        "swift.wait",
        "A.swift",
        None,
        "",
        watch % "",
        watch % "XCTAssertEqual(pending, .completed)",
    ),
    (
        "c.unused",
        "m.c",
        "c4",
        "",
        "void f(void){ int size = data->size; }",
        "void f(void){ int size = data->size; log(size); }",
    ),
    ("c.lookup", "m.c", None, "", c_key % "ptr", c_key % "key"),
    (
        "c.stored",
        "m.c",
        None,
        "",
        stored % "copy",
        stored % "mapStoredKey2Key(m, copy)",
    ),
    (
        "rust.reborrow",
        "lib.rs",
        "rs2",
        "",
        reborrow,
        reborrow.replace("let temp = &h;\n consume(*temp);", "consume(h);"),
    ),
    (
        "rust.return",
        "lib.rs",
        "rs2",
        "",
        "fn age()->u32{\n return age;\n}",
        "fn age()->u32{\n age\n}",
    ),
    ("rust.must_use", "lib.rs", "rs10", "", pub, "#[must_use]\n" + pub),
    (
        "rust.parent",
        "lib.rs",
        "rs16",
        "",
        "fn get()->Path{\n root.parent().unwrap()\n}",
        "fn get()->Path{\n root.parent().unwrap_or(default)\n}",
    ),
    ("rust.case", "lib.rs", None, "", mode % "Verbose", mode % "verbose"),
    ("rust.schema", "lib.rs", None, "", schema % "", schema % "validate(&value)?;"),
    (
        "rust.schema_file",
        "crates/tauri-utils/src/config.rs",
        "rs14",
        "",
        "pub enum Kind {\n Flat,\n}",
        "pub enum Kind {}",
    ),
    (
        "rust.changes",
        "crates/ui/src/lib.rs",
        "rs13",
        "",
        "pub fn click(&self) {}",
        "fn click(&self) {}",
    ),
    (
        "rust.reexport",
        "crates/ui/src/lib.rs",
        "rs7",
        "",
        "pub use other::Item;",
        "/// Use this item.\npub use other::Item;",
    ),
    (
        "cargo.metadata",
        "crates/ui/Cargo.toml",
        "rs17",
        meta,
        meta + 'homepage = "http://example.org"',
        meta + "homepage.workspace = true",
    ),
    (
        "header.license",
        "v.h",
        "c1",
        header,
        changed,
        "/* SPDX-License-Identifier: MIT */\n" + changed,
    ),
    (
        "header.guard",
        "v.h",
        "c3",
        header,
        changed,
        "#ifndef __V_H\n#define __V_H\n" + changed + "\n#endif",
    ),
    ("xml.empty", "a.cs", "cs7", "", decl % "", decl % "The updated value."),
]


@pytest.mark.parametrize("key,path,code,old,bad,good", cases, ids=[r[0] for r in cases])
def test_paired(key, path, code, old, bad, good):
    other = [("runner.swift", "", call)] if key == "swift.actor" else []
    rows = [(path, old, bad), *other]
    assert check(rows, code)[0] == [key]
    assert not check([(path, old, good), *other], code)[0]
    if code:
        assert key not in check(rows)[0]


@pytest.mark.parametrize(
    "good",
    [
        call.replace("Store().", "await Store()."),
        call.replace("func start", "@MainActor func start"),
        call.replace("class Runner", "@MainActor class Runner"),
        call.replace("Store()", "Other()"),
    ],
)
def test_isolation_exceptions(good):
    assert not check([("r.swift", "", good), ("dep.swift", actor, updated)])[0]


def test_actors_are_unique_and_source_verified():
    f = patch("r.swift", "", call)
    d = patch("dep.swift", actor, updated)
    assert not augment([f, d], [], sources={"dep.swift": actor})[0]
    assert not check(
        [
            ("r.swift", "", call),
            ("first.swift", actor, updated),
            ("second.swift", actor, updated),
        ]
    )[0]


def test_counterpart_generated_files():
    for name, rule in [("schema.json", "rs14"), (".changes/add.md", "rs13")]:
        rows = [
            ("crates/tauri-utils/src/config.rs", "", "pub enum Kind {\n Flat,\n}"),
            (name, "", "{}"),
        ]
        assert not check(rows, rule)[0]


def test_respect_existing_content():
    rows = [("A.swift", "", watch % "")]
    old = {
        "path": "A.swift",
        "side": "RIGHT",
        "line": 3,
        "body": "【功能】请检查 XCTWaiter 超时。",
    }
    assert check(rows, previous=[old]) == ([], [old])
    hint = dict(old, body="【格式】XCTWaiter 的结果没有用。")
    keys, comments = check(rows, previous=[hint])
    assert (
        keys == ["swift.wait"] and len(comments) == 1 and "超时" in comments[0]["body"]
    )
    assert check(rows, previous=comments) == ([], comments)


def test_worker_opt_out_and_calls():
    stages = []

    def model(payload):
        stages.append(payload["stage"])
        return {"comments": []}

    f = patch("ui.tsx", "", zero % "")
    assert not enhanced_review([f], "sha", model, enabled=False)
    output = enhanced_review([f], "sha", model)
    assert len(output) == 1 and "0" in output[0]["body"]
    assert stages == ["behavior", "omissions"] * 2
