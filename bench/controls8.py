"""Apply one local source counterexample to a selection of newly matched PRs in memory."""

import difflib

from io_data import write
from predict4 import data, inputs
from predict8 import OUT
from review_core.context_checks import eligible
from review_core.evidence import preimage
from review_core.review_consistency import inspect_changes
from review_core.standards import complete

# This file is run after prediction. No edits are applied to the input snapshots.
stamp = "        lastExecutionTime = Date()"
guard = "        guard threshold <= 0 || lastExecutionTime.timeIntervalSinceNow < -threshold else { return }"
CASES = {
    "Q012": (
        "js.timestamp_option",
        [
            (
                "const token = jwt.sign(payload, this.tinybirdConfig.adminToken);",
                "const token = jwt.sign(payload, this.tinybirdConfig.adminToken, {noTimestamp: true});",
            )
        ],
    ),
    "Q017": (
        "opt.cs_invalidation",
        [
            (
                "        _memberInfoCache.Clear();",
                "        _memberInfoCache.Clear();\n        _displayNameCache.Clear();",
            )
        ],
    ),
    "Q028": (
        "js.url_divergence",
        [
            (
                "                    // Copy to clipboard\n                    const bookingUrl =\n                      ",
                "                    // Copy to clipboard\n                    const bookingUrl =\n                      eventType.bookingUrl ||\n                      ",
            )
        ],
    ),
    "Q041": (
        "js.clear_condition",
        [
            (
                "const payloadToSave = isSchemaEmpty",
                "const payloadToSave = isJsonObject && isSchemaEmpty",
            )
        ],
    ),
    "Q054": (
        "swift.init_order",
        [
            (
                "        setUpApp()\n        setUpExperimentVariables()",
                "        setUpExperimentVariables()\n        setUpApp()",
            )
        ],
    ),
    "Q059": ("swift.elapsed", [(stamp + "\n" + guard, guard + "\n" + stamp)]),
    "Q061": (
        "opt.swift_dependency",
        [
            (
                "    let gleanWrapper: GleanWrapper",
                "    private let gleanWrapper: GleanWrapper  // Injected by the initializer.",
            )
        ],
    ),
    "Q071": (
        "py.local_import",
        [
            (
                "from prefect.utilities._engine import dynamic_key_for_task_run\nfrom prefect.utilities.slugify import slugify",
                "from prefect.utilities.slugify import slugify",
            )
        ],
    ),
    "Q078": ("opt.js.minimum", [('type="number"', 'type="number" min={0}')]),
    "Q080": (
        "c.error_reply",
        [("        sdsfree(err);", "        addReplyErrorSds(c, err);")],
    ),
    "Q082": (
        "opt.c_linkage",
        [
            (
                "void clusterDeleteKeysInUnownedSlots(void) {",
                "static void clusterDeleteKeysInUnownedSlots(void) {",
            )
        ],
    ),
    "Q083": (
        "opt.c_linkage",
        [
            (
                "size_t kvobjComputeSize(robj *key,",
                "static size_t kvobjComputeSize(robj *key,",
            )
        ],
    ),
    "Q088": (
        "opt.rust_dev",
        [
            (
                "if tauri_config.bundle.android.auto_increment_version_code {",
                "if tauri_config.bundle.android.auto_increment_version_code && !dev {",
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
                fs, [], standards=standards, sources=sources, include_advice=True
            )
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
