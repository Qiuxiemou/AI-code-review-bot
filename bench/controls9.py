"""Apply one local source counterexample to a selection of newly matched PRs in memory."""

import difflib

from io_data import write
from predict4 import data, inputs
from predict9 import OUT
from review_core.context_checks import eligible
from review_core.evidence import preimage
from review_core.additional import additional as inspect_changes
from review_core.standards import complete

# This file is run after prediction. No edits are applied to the input snapshots.
CASES = {
    "Q005": (
        "opt.js.submit_trim",
        [("onSubmit({email: email.trim()});", "onSubmit({email});")],
    ),
    "Q011": (
        "js.close_reset",
        [
            (
                "setAddFilterOpen(false);\n                                        setSelectedFieldKeyForOptions(null);",
                "setAddFilterOpen(false);\n                                        setSelectedFieldKeyForOptions(null);\n                                        setTempSelectedValues([]);",
            )
        ],
    ),
    "Q017": (
        "opt.cs.render_change",
        [
            (
                "_renderHandle.Render(BuildRenderTree);",
                "if (changed) _renderHandle.Render(BuildRenderTree);",
            ),
            (
                "_displayName = newDisplayName;",
                "var changed = _displayName != newDisplayName;\n                _displayName = newDisplayName;",
            ),
        ],
    ),
    "Q021": (
        "opt.cs.snapshot_license",
        [
            (
                "//HintName:",
                "// Licensed to the .NET Foundation under one or more agreements.\n// The .NET Foundation licenses this file to you under the MIT license.\n//HintName:",
            )
        ],
    ),
    "Q027": (
        "opt.js.literal_filter",
        [('this.getDisplayEmail("unknown")', '"unknown"')],
    ),
    "Q047": (
        "opt.js.lazy_catch",
        [(".catch(() => {", ".catch((error) => {\n    logger.error(error)")],
    ),
    "Q053": (
        "opt.swift.translation_version",
        [
            (
                "String(format: strings.detailTextStudies, appName)",
                "String(format: strings.detailTextStudiesV2, appName)",
            )
        ],
    ),
    "Q055": (
        "opt.swift.sendable",
        [
            (
                "completionHandler: @escaping @MainActor () -> Void",
                "completionHandler: @escaping @Sendable @MainActor () -> Void",
            )
        ],
    ),
    "Q057": (
        "opt.swift.enclosing_access",
        [("    struct v147 {", "    public struct v147 {")],
    ),
    "Q059": (
        "swift.callback_actor",
        [
            (
                "                completionHandler(.performDefaultHandling, nil)\n                return",
                "                ensureMainThread { completionHandler(.performDefaultHandling, nil) }\n                return",
            )
        ],
    ),
    "Q065": (
        "opt.swift.press_time",
        [
            (
                "pressWithRetry(duration: 0.5, element: contextMenu)",
                "pressWithRetry(duration: 1.0, element: contextMenu)",
            )
        ],
    ),
    "Q069": (
        "opt.js.notify_first",
        [
            (
                "onOpenChange(false);\n\t\t\t\t\t\tonCreated(res.id);",
                "onCreated(res.id);\n\t\t\t\t\t\tonOpenChange(false);",
            )
        ],
    ),
    "Q076": (
        "opt.py.startup",
        [
            (
                "    orchestration_client = await get_client().__aenter__()\n    events_client = await get_events_client().__aenter__()\n    _startup_event_semaphore = asyncio.Semaphore(\n        settings.observer.startup_event_concurrency\n    )",
                "    _startup_event_semaphore = asyncio.Semaphore(\n        settings.observer.startup_event_concurrency\n    )\n    orchestration_client = await get_client().__aenter__()\n    events_client = await get_events_client().__aenter__()",
            )
        ],
    ),
    "Q078": (
        "opt.js.free_text",
        [
            (
                'trimmedDescription === "" ? null : trimmedDescription',
                'trimmedDescription === "" ? null : data.description',
            )
        ],
    ),
    "Q093": (
        "opt.android.finish",
        [
            (
                "activity.finish()\n    invoke.resolve()",
                "invoke.resolve()\n    activity.finish()",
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
