from unittest.mock import patch

import httpx
import pytest
from app import github_client as github
from review_core.diff_parser import added_lines
from review_core.llm_client import review_diff
from review_core.pipeline import inline_comments, plan, run_review
from review_core.policy import hints, parse_policy
from worker import publish_review as worker


def sample(name, lines):
    return {
        "filename": name,
        "patch": f"@@ -1 +1,{len(lines)} @@\n" + "\n".join("+" + x for x in lines),
    }


def comment(path, n, b):
    return {"path": path, "line": n, "body": b, "side": "RIGHT"}


def test_split_big_patch_once_per_line():
    files = [sample("abc.py", ["v = 1"] * 95), sample("b.md", ["Doc"] * 6)]
    expected = [(p, n) for p, n, _ in added_lines(files)]
    parts = list(plan(files, "x", limit=180))
    assert len(parts) > 4
    assert [(p["path"], p["line"]) for _, allowed in parts for p in allowed] == expected
    assert "preceding_context" in parts[1][0]["diff"][0]
    assert all("+" not in s[:1] for s in parts[1][0]["diff"][0]["preceding_context"])


def test_long_line_is_explicit():
    data, allowed = next(plan([sample("spec.json", ["a" * 100000 + "b"])], "x"))
    s = data["diff"][0]["lines"][-1]
    assert (
        "省略" in s and s.endswith("b") and len(s) < 24000 and allowed[0]["line"] == 1
    )


def test_no_cross_chunk_anchor():
    fs = [sample("a.py", ["x = 1"] * 24)]
    with pytest.raises(ValueError, match="not allowed"):
        run_review(
            fs,
            "sha",
            lambda _: {"comments": [comment("a.py", 24, "【功能】越界")]},
            limit=85,
        )


def test_full_sources_and_commit():
    f = {"filename": "a.py", "patch": "@@ -2 +2 @@\n-old\n+updated"}
    body = "caller\nupdated\nafter"
    x, _ = next(plan([f], "x", sources={"a.py": body, "unrelated.env": "ignore"}))
    assert x["context"] == [
        {"path": "a.py", "start": 1, "text": body, "complete": True}
    ]
    x, _ = next(plan([f], "x", sources={"a.py": "outdated"}))
    assert not x["context"]
    with pytest.raises(ValueError, match="SHA"):
        list(plan([f], "x", ci={"head_sha": "other"}))


def test_related_patch_is_read_only():
    fs = [
        sample("a.py", ["def fetch_user():", "    return 1"] * 18),
        sample("x.py", ["fetch_user()"]),
    ]
    x, p = next(plan(fs, "x", limit=110))
    assert any("fetch_user()" in y.get("related_patch", "") for y in x["context"])
    assert all(c["path"] == "a.py" for c in p)


def test_exact_repeat_and_independent_root():
    x = comment("a.py", 1, "【功能】输入为零")
    y = comment("a.py", 1, "【注释】单位不符")
    out = run_review(
        [sample("a.py", ["x"])],
        "x",
        lambda p: {"comments": [x, y] if p["previous"] else [x]},
    )
    assert out == [x, y]
    assert inline_comments(out) == [dict(x, body=x["body"] + "\n\n" + y["body"])]
    assert out == [x, y] and "单位" not in x["body"]


def test_stage_failure_stops_publish(monkeypatch):
    monkeypatch.setattr(worker, "get_pr_details", lambda *a: {"head": {"sha": "x"}})
    monkeypatch.setattr(worker, "get_pr_files", lambda *a: [sample("x.py", ["foo"])])
    monkeypatch.setattr(worker, "get_ci_results", lambda *a: None)
    with (
        patch.object(
            worker,
            "review_diff",
            side_effect=[
                {"comments": [comment("x.py", 1, "【功能】问题")]},
                {"comments": [{}]},
            ],
        ),
        patch.object(worker, "publish_pr_review") as publish,
        pytest.raises(ValueError),
    ):
        worker.run_ai_review(1, True)
    publish.assert_not_called()


def test_commit_change_aborts(monkeypatch):
    monkeypatch.setattr(worker, "get_pr_files", lambda *a: [sample("x.py", ["foo"])])
    monkeypatch.setattr(worker, "get_ci_results", lambda *a: None)
    with (
        patch.object(
            worker,
            "get_pr_details",
            side_effect=[{"head": {"sha": "x"}}, {"head": {"sha": "y"}}],
        ),
        patch.object(
            worker,
            "review_diff",
            return_value={"comments": [comment("x.py", 1, "【功能】问题")]},
        ),
        patch.object(worker, "publish_pr_review") as publish,
        pytest.raises(RuntimeError, match="SHA changed"),
    ):
        worker.run_ai_review(1, True)
    publish.assert_not_called()


def test_optional_github_files(monkeypatch):
    files = [
        sample("a b.py", ["ok"]),
        sample(".env", ["ignore"]),
        sample("a.bin", ["xx"]),
    ]
    sha = "e" * 40
    with patch.object(github, "get_installation_token", return_value="fake") as tok:
        assert github.get_review_sources("a", "b", sha, files) == {}
        tok.assert_not_called()
        monkeypatch.setenv("REVIEW_CONTEXT_FILES", "3")
        with patch.object(
            httpx.Client,
            "stream",
            return_value=httpx.Response(
                200,
                content=b"ok",
                request=httpx.Request("GET", "https://offline.invalid"),
            ),
        ) as m:
            from contextlib import nullcontext

            m.return_value = nullcontext(m.return_value)
            assert github.get_review_sources("a", "b", sha, files) == {"a b.py": "ok"}
            assert m.call_count == 1 and m.call_args.kwargs["params"] == {"ref": sha}
            assert m.call_args.args[1].endswith("/a%20b.py")


def test_truncated_provider_reply(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "demo")
    monkeypatch.setenv("GEMINI_MODEL", "demo")
    response = httpx.Response(
        200,
        request=httpx.Request("POST", "https://offline.invalid"),
        json={"candidates": [{"finishReason": "MAX_TOKENS"}]},
    )
    with (
        patch.object(httpx.Client, "post", return_value=response),
        pytest.raises(ValueError, match="Incomplete"),
    ):
        review_diff({})


@pytest.mark.parametrize(
    "bad",
    [{"bad": True}, {"no_var": "no"}, {"swift_width": 0}, {"swift_width": True}, None],
)
def test_policy_invalid(bad):
    with pytest.raises(ValueError):
        parse_policy(bad)


def test_rules_require_opt_in_and_do_not_publish():
    files = [
        sample("a.py", ["def f(x):", "def g(s: str) -> str:", "def foo(y):"]),
        sample("b.ts", ["var v = 1;", "// npm install pkg"]),
        sample(
            "c.cs",
            ["namespace One", "public async Task A()", "public async Task BAsync()"],
        ),
    ]
    assert not hints(files, {})
    policy = {
        "yarn": True,
        "no_var": True,
        "python_annotations": True,
        "file_namespace": True,
        "async_suffix": True,
    }
    assert [h["lines"] for h in hints(files, policy)] == [[1, 3], [1], [2], [1], [2]]

    def model(p):
        assert p["review_hints"] and p["policy"] == policy
        return {"comments": []}

    assert run_review(files, "x", model, policy=policy) == []


def test_fresh_runner_is_separate(tmp_path, monkeypatch):
    import generate

    monkeypatch.setenv("GEMINI_MODEL", "fixture")
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    seen = []

    def fake(p):
        assert "reference" not in p and "grade" not in p
        if p["stage"] == "behavior":
            assert p["previous"] == []
        seen.append(p)
        return {"comments": []}

    monkeypatch.setattr(generate, "review_diff", fake)
    folder = tmp_path / "new"
    assert generate.generate(subset=["Q068"])["generated"] is False
    assert not seen
    m = generate.generate(folder, subset=["Q068"])
    assert len(seen) == m["planned_calls"] == 2 and (folder / "Q068.json").exists()
    with pytest.raises(FileExistsError):
        generate.generate(folder, subset=["Q068"])


def test_ci_head_changed_before_worker_started():
    with (
        patch.object(worker, "get_pr_details", return_value={"head": {"sha": "new"}}),
        patch.object(worker, "get_pr_files") as files,
        pytest.raises(RuntimeError, match="CI head"),
    ):
        worker.run_ai_review(1, True, expected_sha="previous")
    files.assert_not_called()


def test_positive_publish_groups_same_line():
    f = sample("a.py", ["new"])
    a = comment("a.py", 1, "【功能】空值问题")
    b = comment("a.py", 1, "【格式】缩进")
    with (
        patch.object(worker, "get_pr_details", return_value={"head": {"sha": "x"}}),
        patch.object(worker, "get_pr_files", return_value=[f]),
        patch.object(worker, "get_ci_results", return_value=None),
        patch.object(worker, "find_existing_review", return_value=None),
        patch.object(
            worker, "review_diff", side_effect=[{"comments": [a]}, {"comments": [a, b]}]
        ),
        patch.object(worker, "publish_pr_review", return_value={"id": 111}) as pub,
    ):
        worker.run_ai_review(1, True, expected_sha="x")
    assert pub.call_count == 1 and pub.call_args.args[4] == inline_comments([a, b])
