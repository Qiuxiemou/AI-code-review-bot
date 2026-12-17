"""Apply one local source counterexample to each formerly zero-hit PR in memory."""

import difflib

from io_data import write
from predict4 import data, inputs
from predict6 import OUT
from review_core.context_checks import augment, eligible
from review_core.evidence import preimage
from review_core.standards import complete

# This file is run after prediction. No edits are applied to the input snapshots.
CASES = {
    "Q045": (
        "python.dispatch",
        [
            (
                "smtp = (smtplib.SMTP_SSL if (self.use_tls and not self.opportunistic_tls) else smtplib.SMTP)(",
                "implicit_tls = self.use_tls and not self.opportunistic_tls\n            client_cls = smtplib.SMTP_SSL if implicit_tls else smtplib.SMTP\n            smtp = client_cls(",
            )
        ],
    ),
    "Q060": (
        "swift.actor",
        [
            (
                "DependencyHelperMock().bootstrapDependencies()",
                "await DependencyHelperMock().bootstrapDependencies()",
            )
        ],
    ),
    "Q077": (
        "ui.zero",
        [
            (
                "{taskRun.empirical_policy?.retry_jitter_factor\n",
                '{typeof taskRun.empirical_policy?.retry_jitter_factor === "number"\n',
            )
        ],
    ),
    "Q079": (
        "c.lookup",
        [("link = dictFindLink(d, ptr, NULL);", "link = dictFindLink(d, key, NULL);")],
    ),
    "Q092": (
        "rust.parent",
        [
            (
                "tauri.parent().unwrap().to_path_buf()",
                "tauri.parent().unwrap_or(tauri).to_path_buf()",
            )
        ],
    ),
    "Q093": (
        "rust.reborrow",
        [
            ("        let handle_ref = &handle;\n", ""),
            ("AppPlugin(*handle_ref)", "AppPlugin(handle)"),
        ],
    ),
}


def check():
    results = []
    context = data("context6")
    for r, options in inputs():
        k = r["id"]
        if k not in CASES:
            continue
        rule, edits = CASES[k]
        files = r["files"]
        src = options["sources"] | context.get(k, {}).get("sources", {})

        def scan(fs, sources, rule=rule, standards=options["standards"]):
            _, changes = augment(fs, [], standards=standards, sources=sources)
            return [i["comment"] for i in changes if i["rule"] == rule]

        (issue,) = scan(files, src)
        path = issue["path"]
        (f,) = [f for f in files if f["filename"] == path]
        modified = complete([f], src)[path]
        before = preimage(f, modified)
        assert before is not None
        for old, new in edits:
            assert modified.count(old) == 1, (k, old)
            modified = modified.replace(old, new)
        patch = "\n".join(
            list(
                difflib.unified_diff(
                    before.splitlines(), modified.splitlines(), lineterm=""
                )
            )[2:]
        )
        changed = dict(f, patch=patch)
        fs = [changed if existing is f else existing for existing in files]
        new_sources = src | {path: modified}
        # Prove that the control did not simply lose the edited file.
        unit = eligible(fs, new_sources, options["standards"])[path]
        assert unit.text == modified and unit.old.splitlines() == before.splitlines()
        after = scan(fs, new_sources)
        assert not after, (k, rule)
        results.append(
            {
                "id": k,
                "rule": rule,
                "path": path,
                "line": issue["line"],
                "before": 1,
                "after": len(after),
                "edits": edits,
            }
        )
    assert {r["id"] for r in results} == CASES.keys()
    write(OUT / "controls.json", results)
    print("Counterexamples passed", len(results))


if __name__ == "__main__":
    check()
