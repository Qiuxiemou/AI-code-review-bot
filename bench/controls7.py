"""Apply one local source counterexample to a selection of newly matched PRs in memory."""

import difflib

from io_data import write
from predict4 import data, inputs
from predict7 import OUT
from review_core.context_checks import eligible
from review_core.evidence import preimage
from review_core.review_delta import extend_review
from review_core.standards import complete

# This file is run after prediction. No edits are applied to the input snapshots.
handler = """        let decisionHandler = { (decision: WKPermissionDecision) in
            XCTAssertEqual(decision, .prompt)
        }

        let expectation = expectation(description: "Wait for the decision handler to be called")
        subject.webView(MockWKWebView(),
                        requestMediaCapturePermissionFor: origin,
                        initiatedByFrame: frame,
                        type: .cameraAndMicrophone,
                        decisionHandler: decisionHandler)
        wait(for: [expectation])
        expectation.fulfill()"""
corrected = """        let expectation = expectation(description: "Wait for the decision handler to be called")
        let decisionHandler = { (decision: WKPermissionDecision) in
            XCTAssertEqual(decision, .prompt)
            expectation.fulfill()
        }

        subject.webView(MockWKWebView(),
                        requestMediaCapturePermissionFor: origin,
                        initiatedByFrame: frame,
                        type: .cameraAndMicrophone,
                        decisionHandler: decisionHandler)
        wait(for: [expectation], timeout: 2)"""
CASES = {
    "Q026": (
        "ts.dropped_result",
        [
            (
                "    await this.prismaClient.booking.updateMany({\n      where: where,",
                "    return await this.prismaClient.booking.updateMany({\n      where: where,",
            )
        ],
    ),
    "Q038": ("ts.moved_field", [("  userIds?: string[];", "  userIds?: number[];")]),
    "Q041": (
        "js.unused_local",
        [
            (
                "    const normalizedJsonSchema = isSchemaEmpty ? undefined : jsonSchemaValue\n",
                "",
            )
        ],
    ),
    "Q044": (
        "js.lost_limit",
        [
            (
                "item[varIndex].length > varItem.max_length)",
                "item[varIndex].length > (varItem.max_length ?? DEFAULT_VALUE_MAX_LEN))",
            )
        ],
    ),
    "Q049": (
        "py.cache_subset",
        [
            (
                "                        for tenant_id, subscription_plan in bulk_plans.items():",
                "                        for tenant_id, subscription_plan in plans_to_cache.items():",
            )
        ],
    ),
    "Q059": (
        "swift.generic_docs",
        [
            (
                "public func ensureMainThread<T>",
                "/// Executes work immediately on the main thread and returns its value, or nil when dispatched asynchronously.\npublic func ensureMainThread<T>",
            )
        ],
    ),
    "Q064": ("swift.wait_order", [(handler, corrected)]),
    "Q072": (
        "py.id_sets",
        [("if len(deleted_ids) != len(firing_ids):", "if deleted_ids != firing_ids:")],
    ),
    "Q075": (
        "radix",
        [
            (
                "field.onChange(parseInt(e.target.value))",
                "field.onChange(parseInt(e.target.value, 10))",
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
            _, changes = extend_review(fs, [], standards=standards, sources=sources)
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
