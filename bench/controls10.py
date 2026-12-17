"""Apply one local source counterexample to a selection of newly matched PRs in memory."""

import difflib

from io_data import write
from predict4 import data, inputs
from predict10 import OUT
from review_core.context_checks import eligible
from review_core.deep_review import deep_review as inspect_changes
from review_core.evidence import preimage
from review_core.standards import complete

# This file is run after prediction. No edits are applied to the input snapshots.
CASES = {
    "Q005": (
        "js.stuck_state",
        [
            (
                "setSuccess(true);",
                "setSuccess(true);\n                setLoading(false);",
            )
        ],
    ),
    "Q035": ("js.moved_import", [('import { trpc } from "@calcom/trpc/react";', "")]),
    "Q001": (
        "js.listener_removed",
        [("scheduling.init(),", "slack.listen(),\n        scheduling.init(),")],
    ),
    "Q008": ("json.term", [('"Name": "名称"', '"Name": "名字"')]),
    "Q013": (
        "js.lost_mapping",
        [
            (
                "postType: options.post_type\n",
                "postType: options.post_type,\n            source: options.source\n",
            )
        ],
    ),
    "Q014": (
        "cs.mixed_runner",
        [("using Microsoft.VisualStudio.TestTools.UnitTesting;", "")],
    ),
    "Q018": (
        "cs.generic_marker",
        [
            (
                "typeof(GenericComponent<string>).FullName, preambleMarker.TypeName",
                "typeof(GenericComponent<int>).FullName, preambleMarker.TypeName",
            )
        ],
    ),
    "Q029": ("js.role_contract", [('@Roles("TEAM_MEMBER")', '@Roles("TEAM_ADMIN")')]),
    "Q050": (
        "py.money_unit",
        [
            (
                "total_price=0,\n            position=self.agent_thought_count",
                "total_price=Decimal(0),\n            position=self.agent_thought_count",
            )
        ],
    ),
    "Q055": (
        "swift.forward",
        [
            (
                "func handleSpammedJSAlert(_ callback: @escaping () -> Void)",
                "func handleSpammedJSAlert(_ callback: @escaping @MainActor @Sendable () -> Void)",
            )
        ],
    ),
    "Q058": (
        "swift.sendable_subclass",
        [
            (
                "class MockUserNotificationCenter:",
                "final class MockUserNotificationCenter:",
            )
        ],
    ),
    "Q064": (
        "swift.frame_source",
        [
            (
                "let frame = navigationAction.targetFrame",
                "let frame = navigationAction.sourceFrame",
            )
        ],
    ),
    "Q065": (
        "swift.skip_reset",
        [
            (
                'contains("testSelectBottomPlacement") || iPad()',
                'contains("testSelectBottomPlacement") && iPad()',
            )
        ],
    ),
    "Q084": (
        "tcl.frequency",
        [("if {$count % $frequency != 0} {", "if {$count % $frequency == 0} {")],
    ),
    "Q095": (
        "rust.orphan_cfg",
        [
            (
                '#[cfg(feature = "isolation")]\n#[derive(Template)]\n#[default_template("../scripts/pattern.js")]',
                '#[derive(Template)]\n#[default_template("../scripts/pattern.js")]',
            )
        ],
    ),
    "Q096": (
        "rust.local_version",
        [
            (
                'tauri-bundler = { version = "2.6.0"',
                'tauri-bundler = { version = "2.6.1"',
            )
        ],
    ),
    "Q097": (
        "rust.label",
        [('format!("new-window-{number}")', 'format!("new-{number}")')],
    ),
    "Q099": (
        "rust.string_copy",
        [
            (
                "content_types.iter().map(|s| s.to_string().into())",
                "content_types.iter().cloned().map(Into::into)",
            )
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
            _, changes = inspect_changes(
                fs, [], standards=standards, sources=sources, expanded=False
            )
            return [i["comment"] for i in changes if i["rule"] == rule]

        pre = scan(files, src)
        assert len(pre) == 1, (k, len(pre))
        (issue,) = pre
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
