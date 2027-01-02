"""post_signoff.py builds an agent sign-off the repository's own reader accepts."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT / "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/post_signoff.py"
)
READER = ROOT / ".github/scripts/agent_signoff.py"

LOGIN = "owner"
ASKED = "May I override the GPT lane on this head? The finding is a false positive."
HEAD = "a" * 40


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


post_signoff = _load("post_signoff_under_test", SCRIPT)
agent_signoff = _load("agent_signoff_for_post_signoff", READER)


def _args(**kind: str) -> argparse.Namespace:
    base = {
        "override": None,
        "pr_size": None,
        "sensitive_file": None,
        "waiver_label": None,
        "waiver_body": None,
    }
    base.update(kind)
    return argparse.Namespace(**base)


def _labels() -> str:
    return post_signoff.label_lines(LOGIN, post_signoff.permission_text("yes", ASKED))


@pytest.mark.parametrize(
    ("kind", "first_line"),
    [
        (
            {"override": f"gpt {HEAD} false-positive: the finding is wrong here"},
            "/ai-review override gpt",
        ),
        ({"pr_size": "one feature that touches many generated files"}, "/pr-size approve:"),
        ({"waiver_label": "no-screenshots"}, "<!-- agent-signoff"),
        ({"waiver_body": "<!-- no-visual-delta -->"}, "<!-- agent-signoff"),
    ],
)
def test_each_record_is_accepted_by_the_repository_reader(kind, first_line):
    body = post_signoff.build_body(_args(**kind), _labels())
    assert body.startswith(first_line)
    verdict = agent_signoff.parse_marker(body, LOGIN)
    assert verdict["ok"], verdict["notice"]
    assert verdict["permission"] == f'"yes" (answer to: "{ASKED}")'


def test_the_sensitive_template_follows_the_label(tmp_path):
    template = tmp_path / "t.md"
    template.write_text(f"## Sensitive change review\n\nHead commit: {HEAD}\n", encoding="utf-8")
    body = post_signoff.build_body(_args(sensitive_file=str(template)), _labels())
    assert body.index("Human permission:") < body.index("## Sensitive change review")
    assert agent_signoff.parse_marker(body, LOGIN)["ok"]


def test_lane_all_is_refused():
    with pytest.raises(post_signoff.Refused):
        post_signoff.build_body(_args(override=f"all {HEAD} false-positive: x y z"), _labels())


@pytest.mark.parametrize(
    "pr",
    [
        {"isCrossRepository": True},
        {"autoMergeRequest": {"mergeMethod": "SQUASH"}},
        {"reviews": [{"state": "APPROVED", "author": {"login": "r"}}]},
        {
            "reviews": [
                {"state": "CHANGES_REQUESTED", "author": {"login": "r"}},
                {"state": "APPROVED", "author": {"login": "r"}},
            ]
        },
    ],
)
def test_a_fork_an_armed_merge_or_an_approval_is_refused(pr):
    with pytest.raises(post_signoff.Refused):
        post_signoff.guard_pr(pr)


def test_a_one_word_yes_is_enough_with_the_question():
    text = post_signoff.permission_text("yes", ASKED)
    assert text.startswith('"yes" (answer to: ') and ASKED in text


def test_an_overlong_permission_line_is_refused_not_cut(capsys):
    code = post_signoff.main(
        ["--pr", "1", "--answer", "yes", "--asked", "q" * 600, "--pr-size", "x" * 20]
    )
    assert code == 2
    assert "shorter question" in capsys.readouterr().err


def test_a_bare_short_answer_is_a_usage_error(capsys):
    code = post_signoff.main(["--pr", "1", "--answer", "ok", "--pr-size", "x" * 20])
    assert code == 2
    assert "--asked" in capsys.readouterr().err


def test_a_superseded_approval_does_not_block():
    post_signoff.guard_pr(
        {
            "reviews": [
                {"state": "APPROVED", "author": {"login": "r"}},
                {"state": "COMMENTED", "author": {"login": "r"}},
                {"state": "CHANGES_REQUESTED", "author": {"login": "r"}},
            ]
        }
    )


def test_an_empty_answer_is_a_usage_error(capsys):
    code = post_signoff.main(
        ["--pr", "1", "--answer", "  ", "--asked", ASKED, "--pr-size", "x" * 20]
    )
    assert code == 2
    assert "--answer is empty" in capsys.readouterr().err


def test_a_legacy_grant_link_still_passes_the_reader():
    labels = post_signoff.label_lines(
        LOGIN,
        post_signoff.permission_text("yes", ASKED),
        "https://github.com/o/r/blob/main/" + "/".join(["docs", "decisions", "g.md"]),
    )
    assert agent_signoff.parse_marker(labels, LOGIN)["ok"]


def test_an_approval_that_lands_while_posting_is_exit_4(monkeypatch, capsys):
    """The record is already live, so the exit is not 'refused before posting'."""
    views = iter(
        [
            {"isCrossRepository": False, "reviews": []},
            {
                "isCrossRepository": False,
                "reviews": [{"state": "APPROVED", "author": {"login": "r"}}],
            },
        ]
    )

    def gh_json(*args):
        return {"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}}

    monkeypatch.setattr(post_signoff, "pr_state", lambda repo, pr: next(views))

    posted = {}

    def run(argv, stdin=None):
        if argv[:3] == ["gh", "api", "user"]:
            return LOGIN + "\n"
        if "-F" in argv:
            posted["body"] = Path(argv[argv.index("-F") + 1].split("@", 1)[1]).read_text(
                encoding="utf-8"
            )
            return "77\n"
        if argv[:2] == ["gh", "api"] and argv[2].startswith("repos/o/r/issues/comments/"):
            return posted["body"]
        return ""

    monkeypatch.setattr(post_signoff, "_gh_json", gh_json)
    monkeypatch.setattr(post_signoff, "_run", run)
    monkeypatch.setattr(post_signoff, "check_with_gate_reader", lambda *a: None)
    monkeypatch.setattr(post_signoff, "legacy_grant_url", lambda *a: "")
    code = post_signoff.main(
        ["--pr", "1", "--answer", "yes", "--asked", ASKED, "--pr-size", "x" * 20]
    )
    assert code == 4
    assert "posted, but" in capsys.readouterr().err


def test_a_blank_action_is_a_usage_error(capsys):
    code = post_signoff.main(["--pr", "1", "--answer", "yes", "--asked", ASKED, "--pr-size", ""])
    assert code == 2
    assert "--pr-size is empty" in capsys.readouterr().err


def test_every_review_page_is_read(monkeypatch):
    """`gh pr view` lists only the first 100 reviews; an approval after them still counts."""
    pages = "\n".join(
        [json.dumps({"state": "COMMENTED", "author": {"login": f"u{i}"}}) for i in range(100)]
        + [json.dumps({"state": "APPROVED", "author": {"login": "late"}})]
    )
    monkeypatch.setattr(post_signoff, "_gh_json", lambda *a: {"isCrossRepository": False})
    monkeypatch.setattr(post_signoff, "_run", lambda argv, stdin=None: pages)
    state = post_signoff.pr_state("o/r", 1)
    assert len(state["reviews"]) == 101
    with pytest.raises(post_signoff.Refused):
        post_signoff.guard_pr(state)


def test_lane_all_with_leading_space_is_refused():
    with pytest.raises(post_signoff.Refused):
        post_signoff.build_body(_args(override=f"  all {HEAD} false-positive: x y z"), _labels())


def test_a_failed_read_back_says_posted_and_applies_no_label(monkeypatch, capsys):
    calls = []

    def run(argv, stdin=None):
        calls.append(argv)
        if argv[:3] == ["gh", "api", "user"]:
            return LOGIN + "\n"
        if "-F" in argv:
            return "77\n"
        if argv[:2] == ["gh", "api"] and argv[2].startswith("repos/o/r/issues/comments/"):
            raise RuntimeError("HTTP 503")
        return ""

    monkeypatch.setattr(
        post_signoff,
        "_gh_json",
        lambda *a: {"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}},
    )
    monkeypatch.setattr(post_signoff, "_run", run)
    monkeypatch.setattr(post_signoff, "pr_state", lambda repo, pr: {"reviews": []})
    monkeypatch.setattr(post_signoff, "check_with_gate_reader", lambda *a: None)
    monkeypatch.setattr(post_signoff, "legacy_grant_url", lambda *a: "")
    code = post_signoff.main(
        ["--pr", "1", "--answer", "yes", "--asked", ASKED, "--waiver-label", "no-screenshots"]
    )
    out = capsys.readouterr()
    assert code == 4
    assert "issuecomment-77" in out.out
    assert "do not repost" in out.err
    assert not any("--add-label" in argv for argv in calls)


def test_a_failed_review_lookup_after_posting_is_exit_4(monkeypatch, capsys):
    states = iter([{"reviews": []}])

    def state(repo, pr):
        try:
            return next(states)
        except StopIteration:
            raise RuntimeError("HTTP 503") from None

    posted = {}

    def run(argv, stdin=None):
        if argv[:3] == ["gh", "api", "user"]:
            return LOGIN + "\n"
        if "-F" in argv:
            posted["body"] = Path(argv[argv.index("-F") + 1].split("@", 1)[1]).read_text(
                encoding="utf-8"
            )
            return "77\n"
        if argv[:2] == ["gh", "api"] and argv[2].startswith("repos/o/r/issues/comments/"):
            return posted["body"]
        return ""

    monkeypatch.setattr(
        post_signoff,
        "_gh_json",
        lambda *a: {"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}},
    )
    monkeypatch.setattr(post_signoff, "_run", run)
    monkeypatch.setattr(post_signoff, "pr_state", state)
    monkeypatch.setattr(post_signoff, "check_with_gate_reader", lambda *a: None)
    monkeypatch.setattr(post_signoff, "legacy_grant_url", lambda *a: "")
    code = post_signoff.main(
        ["--pr", "1", "--answer", "yes", "--asked", ASKED, "--pr-size", "x" * 20]
    )
    assert code == 4
    assert "posted, but" in capsys.readouterr().err


def test_a_timeout_is_a_runtime_error(monkeypatch):
    """Every handler catches RuntimeError, so a timeout after the POST is exit 4, not a crash."""

    def slow(*args, **kwargs):
        raise post_signoff.subprocess.TimeoutExpired("gh", 0)

    monkeypatch.setattr(post_signoff.subprocess, "run", slow)
    with pytest.raises(RuntimeError):
        post_signoff._run(["gh", "api", "x"])


def test_a_lost_post_answer_is_exit_4(monkeypatch, capsys):
    def run(argv, stdin=None):
        if argv[:3] == ["gh", "api", "user"]:
            return LOGIN + "\n"
        if "-F" in argv:
            raise RuntimeError("connection reset")
        return ""

    monkeypatch.setattr(
        post_signoff,
        "_gh_json",
        lambda *a: {"nameWithOwner": "o/r", "defaultBranchRef": {"name": "main"}},
    )
    monkeypatch.setattr(post_signoff, "_run", run)
    monkeypatch.setattr(post_signoff, "pr_state", lambda repo, pr: {"reviews": []})
    monkeypatch.setattr(post_signoff, "check_with_gate_reader", lambda *a: None)
    monkeypatch.setattr(post_signoff, "legacy_grant_url", lambda *a: "")
    code = post_signoff.main(
        ["--pr", "1", "--answer", "yes", "--asked", ASKED, "--pr-size", "x" * 20]
    )
    assert code == 4
    assert "check the PR before any retry" in capsys.readouterr().err
