from unittest.mock import patch

import pytest
from check_lines import check
from review_core.diff_parser import added_lines, review_changes
from review_core.llm_client import PROMPT_PATH
from review_core.validator import validate_comments
from worker import publish_review
from worker import test_llm_review as preview


def change(name, *lines):
    return {
        "filename": name,
        "patch": f"@@ -0,0 +1,{len(lines)} @@\n" + "\n".join("+" + x for x in lines),
    }


@pytest.mark.parametrize(
    "name",
    [
        "a.py",
        "x.ts",
        "a.swift",
        "config.rs",
        "z.c",
        "foo.cs",
        "x.java",
        "a.yaml",
        "readme.MD",
        "Makefile",
    ],
)
def test_broader_scope(name):
    f = change(name, "   ", "// TODO:")
    diff, allowed = review_changes([f])
    assert diff == "File: " + name + "\n" + f["patch"]
    assert allowed == [{"path": name, "line": n, "side": "RIGHT"} for n in (1, 2)]


@pytest.mark.parametrize(
    "name",
    [
        ".env",
        "package-lock.json",
        ".env.test.json",
        "video.mov",
        "manifest.lock",
        "x.min.js",
        "a.png",
    ],
)
def test_filtered_files(name):
    assert review_changes([change(name, "some data")]) == ("", [])


def test_hunk_locations_and_deletions():
    f = {
        "filename": "x.py",
        "patch": "@@ -2,3 +7,3 @@\n same\n-old\n+new\n line\n@@ -10 +21,3 @@\n base\n+++x\n+\n\\ No newline at end of file",
    }
    assert list(added_lines([f])) == [
        ("x.py", 8, "new"),
        ("x.py", 22, "++x"),
        ("x.py", 23, ""),
    ]
    assert (
        list(added_lines([{"filename": "a.py", "patch": "@@ -1 +0,0 @@\n-gone"}])) == []
    )
    assert list(added_lines([{"filename": "t.md", "patch": None}])) == []


def test_format_and_comments_are_separate():
    found = check(
        [
            change("foo.ts", "// TODO:", "let v = 0;  ", "let s = 3;  "),
            change("a.py", "# exeucting tests"),
        ]
    )
    assert [a["body"][:4] for a in found] == ["【注释】", "【注释】", "【格式】"]
    assert "2 处" in found[-1]["body"]
    assert (
        check(
            [
                change("readme.md", "Valid line  "),
                change("foo.py", "# TODO: fix cache after migration"),
            ]
        )
        == []
    )


def test_no_cap_and_independent_issues():
    text = PROMPT_PATH.read_text()
    assert text.count("{{REVIEW_INPUT_JSON}}") == 1 and "不限意见总数" in text
    _, allowed = review_changes([change("x.py", *["# test"] * 20)])
    candidates = [dict(p, body="【注释】说明有误") for p in allowed]
    candidates.append(dict(allowed[0], body="【功能】返回值不一致"))
    assert (
        validate_comments({"comments": candidates + candidates[:1]}, allowed)
        == candidates
    )


@pytest.mark.parametrize(
    "modifier",
    [
        {"line": 0},
        {"line": True},
        {"line": 203},
        {"path": "other.md"},
        {"side": "LEFT"},
        {"body": "未分类"},
        {"body": "【格式】   "},
        {"category": "style"},
    ],
)
def test_invalid(modifier):
    _, allowed = review_changes([change("x.py", "# comment")])
    with pytest.raises(ValueError):
        validate_comments(
            {"comments": [{"body": "【注释】说明有误", **allowed[0], **modifier}]},
            allowed,
        )


@pytest.mark.parametrize(
    "sample,body",
    [
        (
            change("doc.ts", "// TODO:"),
            "【注释】待办标记没有内容，请说明要处理的问题。",
        ),
        (change("README.md", "## "), "【格式】Markdown 标题为空，请补充文字。"),
        (change("doc.py", "   "), "【格式】空行包含多余空格，请移除。"),
    ],
)
def test_same_input_in_preview_and_worker(monkeypatch, sample, body):
    seen = []

    def model(payload):
        seen.append(payload)
        return {
            "comments": [
                {"path": sample["filename"], "line": 1, "side": "RIGHT", "body": body}
            ]
        }

    monkeypatch.setattr(
        publish_review, "get_pr_details", lambda *args: {"head": {"sha": "x"}}
    )
    monkeypatch.setattr(
        publish_review,
        "get_pr_files",
        lambda *args: [sample, change("test.png", "ignore")],
    )
    monkeypatch.setattr(publish_review, "review_diff", model)
    monkeypatch.setattr("sys.argv", ["worker.test_llm_review", "5"])
    with (
        patch.object(publish_review, "get_ci_results", return_value=None),
        patch.object(publish_review, "publish_pr_review") as publish,
    ):
        assert preview.main() == publish_review.run_ai_review(5, publish=False)
        publish.assert_not_called()
    assert len(seen) == 4 and seen[:2] == seen[2:]
    assert "ignore" not in str(seen[0]["diff"])
    assert seen[0]["stage"] == "behavior" and seen[1]["stage"] == "omissions"
    assert not seen[0]["previous"] and seen[1]["previous"][0]["body"] == body


def test_deletion_only_skips_model(monkeypatch):
    monkeypatch.setattr(
        publish_review, "get_pr_details", lambda *a: {"head": {"sha": "x"}}
    )
    monkeypatch.setattr(
        publish_review,
        "get_pr_files",
        lambda *a: [{"filename": "x.py", "patch": "@@ -1 +0,0 @@\n-no"}],
    )
    with patch.object(publish_review, "review_diff") as call:
        publish_review.run_ai_review(1)
        call.assert_not_called()
