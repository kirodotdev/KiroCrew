"""``.github/scripts/pr_evidence_check.py``: the body's evidence names this head.

Pinned here: the three body checks (real-machine content, screenshot placeholders and
captions, RFC status), the sha rule against a real repository (this head, a head
followed only by test or docs commits, an older head with a code change after it, a
head from before a rebase), the warn-then-enforce date, and the workflow wiring.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "pr_evidence_check.py"
WORKFLOW = ROOT / ".github" / "workflows" / "pr-hygiene.yml"

mod = load_skill_script("pr_evidence_check_under_test", SCRIPT)

CODE = ["src/kiro_crew/gateway.py"]
UI = ["website/src/components/Panel.tsx"]
HEAD = "abcdef123456"


def _ok(sha: str) -> str | None:
    return None if HEAD.startswith(sha) else f"names {sha}, an older head"


def _rmv(text: str) -> str:
    return f"## Tests\n\nx\n\n## Real-machine verification\n\n{text}\n\n## Screenshots / video\n\nnone\n"


GOOD_RMV = (
    "Machine: my laptop, Ubuntu 24.04 x86_64, 8 vCPU / 32 GiB\n"
    "Before (main 0123456789ab): `kirocrew status` -> crash\n"
    f"After (head {HEAD}): `kirocrew status` -> ok, 3 pending approvals\n"
    "Cleanup: own computer"
)


# ------------------------------------------------------------ real-machine


def test_a_filled_section_for_this_head_passes() -> None:
    assert mod.real_machine_problems(_rmv(GOOD_RMV), CODE, _ok) == []


@pytest.mark.parametrize(
    "text",
    [
        "N/A -- docs only",
        "N/A",
        "Not yet run",
        "Machine: EC2\nBefore (main 0123456789ab): pending\nAfter (head abcdef123456): pending\nCleanup: x",
        "Machine: <EC2 type>\nBefore (main <sha12>): `<command>`\nAfter (head <sha12>): x\nCleanup: x",
    ],
)
def test_na_and_placeholders_are_findings_when_code_changes(text: str) -> None:
    assert mod.real_machine_problems(_rmv(text), CODE, _ok)


def test_na_is_fine_when_nothing_that_runs_changes() -> None:
    changed = ["docs/x.md", "src/kiro_crew/docs/y.md", "test/test_x.py", "website/src/a.test.ts"]
    assert mod.real_machine_problems(_rmv("N/A -- docs and tests only"), changed, _ok) == []


def test_na_with_a_listed_reason_passes_on_a_code_diff() -> None:
    assert mod.real_machine_problems(_rmv("N/A -- comments only: two docstrings"), CODE, _ok) == []


def test_an_after_for_an_older_head_is_a_finding() -> None:
    text = GOOD_RMV.replace(f"head {HEAD}", "head 999999999999")
    problems = mod.real_machine_problems(_rmv(text), CODE, _ok)
    assert problems and "older head" in problems[0]


def test_an_empty_section_is_a_finding_when_code_changes() -> None:
    body = "## Real-machine verification\n\n<!-- template comment -->\n\n## Screenshots / video\n"
    assert mod.real_machine_problems(body, CODE, _ok) == [
        "the section is empty, but the diff changes src/kiro_crew/gateway.py"
    ]


def test_run_output_holding_a_placeholder_word_is_not_a_note() -> None:
    text = GOOD_RMV.replace("ok, 3 pending approvals", "pending approvals now render")
    assert mod.real_machine_problems(_rmv(text), CODE, _ok) == []


def test_missing_before_and_after_lines_are_named() -> None:
    problems = mod.real_machine_problems(
        _rmv("Machine: x\nRan it, it works.\nCleanup: x"), CODE, _ok
    )
    assert any("Before" in p for p in problems) and any("After" in p for p in problems)


def test_the_template_comment_is_not_read_as_the_record() -> None:
    body = _rmv("<!--\nBefore (main <sha12>): `<command>`\n-->\n" + GOOD_RMV)
    assert mod.real_machine_problems(body, CODE, _ok) == []


# ------------------------------------------------------------ screenshots


def _shots(text: str) -> str:
    return f"## Real-machine verification\n\nN/A -- x\n\n## Screenshots / video\n\n{text}\n\n## Related Issues\n"


def test_to_follow_is_a_finding_even_without_ui_changes() -> None:
    assert mod.screenshot_problems(_shots("Screenshots to follow."), CODE, _ok)
    assert mod.screenshot_problems(_shots("TBD"), CODE, _ok)


def test_a_caption_that_says_to_follow_is_not_a_placeholder() -> None:
    caption = "The pointer now moves to follow the cursor across the whole canvas."
    assert mod.screenshot_problems(_shots(caption), CODE, _ok) == []


def test_first_frame_needs_this_heads_caption_on_a_ui_diff() -> None:
    frame = "![after](https://github.com/user-attachments/assets/1)"
    assert mod.screenshot_problems(_shots(frame), UI, _ok)
    assert mod.screenshot_problems(_shots(f"head 999999999999\n\n{frame}"), UI, _ok)
    assert mod.screenshot_problems(_shots(f"**head `{HEAD}`**, light\n\n{frame}"), UI, _ok) == []


def test_the_no_visual_delta_waiver_skips_the_caption() -> None:
    body = "<!-- no-visual-delta -->\n**Why no screenshot:** types only\n" + _shots("![a](x.png)")
    assert mod.screenshot_problems(body, UI, _ok) == []


# ------------------------------------------------------------ RFC status


def test_a_draft_rfc_needs_accepted_or_a_draft_line() -> None:
    rfcs = {"docs/request-for-change/rfc-x.md": "---\ntitle: X\nstatus: draft\n---\n"}
    assert mod.rfc_problems("## Tests\n", rfcs)
    assert mod.rfc_problems("RFC status: draft -- acceptance requested on this PR\n", rfcs) == []
    accepted = {"docs/request-for-change/rfc-x.md": "---\nstatus: accepted\n---\n"}
    assert mod.rfc_problems("## Tests\n", accepted) == []


def test_an_rfc_needs_a_one_line_summary_in_its_front_matter() -> None:
    def problems(text: str) -> list[str]:
        return mod.rfc_summary_problems({"docs/request-for-change/rfc-x.md": text})

    plain = 'summary: "Chats get a colour."'
    for summary in (plain, r'summary: "Chats get a \"colour\"."'):
        assert problems(f"---\n{summary}\n---\n") == []
    for front in (
        "title: X",
        "summary:",
        'summary: ""',
        'summary: "   "',
        'summary: "Chats get\n  a colour."',
        "summary: >-\n  Chats get a colour.",
        "summary: Chats get a colour.",
        f"{plain}\n{plain}",
    ):
        assert len(problems(f"---\n{front}\n---\n\n{plain}\n")) == 1, front
    assert len(problems(f"# Body\n{plain}\n")) == 1
    assert len(problems(f"---\n{plain}\n")) == 1


# ------------------------------------------------------------ mode


def test_warn_before_the_date_and_enforce_from_it() -> None:
    assert not mod.enforced("2027-01-17T23:00:00Z", "2027-01-18")
    assert mod.enforced("2027-01-18T00:00:00Z", "2027-01-18")


# ------------------------------------------------------------ end to end


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARS}
    env.update(
        {
            "GIT_TEMPLATE_DIR": "",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_SYSTEM": os.devnull,
        }
    )
    env.update(git_maintenance_off_entries(env))
    return env


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_git_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return out.stdout.strip()


def _commit(repo: Path, path: str, text: str, msg: str) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(repo, "add", path)
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> dict[str, str | Path]:
    """main: base, then main2. Branch: fix (code), then tests (test only).

    ``rebased`` replays fix and tests onto main2.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    base = _commit(repo, "src/kiro_crew/a.py", "x = 1\n", "base")
    _git(repo, "checkout", "-q", "-b", "pr")
    fix = _commit(repo, "src/kiro_crew/a.py", "x = 2\n", "fix")
    tests = _commit(repo, "test/test_a.py", "def test(): pass\n", "tests")
    _git(repo, "checkout", "-q", "main")
    main2 = _commit(repo, "docs/b.md", "b\n", "main moves")
    _git(repo, "checkout", "-q", "-b", "rebased", main2)
    _git(repo, "cherry-pick", fix, tests)
    rebased = _git(repo, "rev-parse", "HEAD")
    return {
        "path": repo,
        "base": base,
        "fix": fix,
        "tests": tests,
        "main2": main2,
        "rebased": rebased,
    }


@pytest.fixture
def run_check(monkeypatch, capsys):
    """Run the script's ``main`` in process (no child interpreter) inside ``repo``."""

    def run(repo, merge_base: str, head: str, after: str) -> tuple[int, str]:
        monkeypatch.chdir(repo["path"])
        for key, value in _git_env().items():
            monkeypatch.setenv(key, value)
        body = _rmv(GOOD_RMV.replace(f"head {HEAD}", f"head {after[:12]}"))
        monkeypatch.setenv("PR_BODY", body)
        monkeypatch.setenv("MERGE_BASE", merge_base)
        monkeypatch.setenv("HEAD_SHA", head)
        monkeypatch.setenv("PR_CREATED_AT", "2026-12-17T00:00:00Z")
        monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
        rc = mod.main()
        captured = capsys.readouterr()
        return rc, captured.out + captured.err

    return run


def test_after_on_this_head_passes(repo, run_check) -> None:
    rc, out = run_check(repo, repo["base"], repo["tests"], repo["tests"])
    assert rc == 0 and "names this head" in out, out


def test_after_followed_only_by_a_test_commit_passes(repo, run_check) -> None:
    rc, out = run_check(repo, repo["base"], repo["tests"], repo["fix"])
    assert rc == 0 and "names this head" in out, out


def test_after_before_the_code_change_is_a_warning(repo, run_check) -> None:
    rc, out = run_check(repo, repo["base"], repo["fix"], repo["base"])
    assert rc == 0 and "a.py changed after it" in out and "(warning)" in out, out


def test_after_on_the_pre_rebase_head_is_a_warning(repo, run_check) -> None:
    rc, out = run_check(repo, repo["main2"], repo["rebased"], repo["tests"])
    assert rc == 0 and "not in this branch's history" in out, out


def test_an_unknown_sha_is_a_warning(repo, run_check) -> None:
    rc, out = run_check(repo, repo["base"], repo["fix"], "0" * 12)
    assert rc == 0 and "not in this branch's history" in out, out


# ------------------------------------------------------------ wiring


def test_the_watched_ui_set_matches_pr_policy() -> None:
    text = (ROOT / ".github" / "workflows" / "pr-policy.yml").read_text(encoding="utf-8")
    start = text.index('if ! changed="$(git diff --name-only HEAD^1 HEAD -- \\')
    specs = re.findall(r"'([^']+)'", text[start : text.index(')"; then', start)])
    assert specs == [
        *(d + "**" for d in mod.WATCHED_UI_DIRS),
        ":(glob)website/src/**/*.css",
        *mod.WATCHED_UI_FILES,
        *(":(exclude)website/src/**/*" + x for x in mod.WATCHED_UI_EXCLUDED_SUFFIXES[:2]),
        *(":(exclude)" + d + "**" for d in mod.WATCHED_UI_EXCLUDED_DIRS),
        ":(exclude)website/src/**/*" + mod.WATCHED_UI_EXCLUDED_SUFFIXES[2],
    ]
    assert mod.watched_ui("website/index.html")
    assert mod.watched_ui("website/src/index.css")
    assert not mod.watched_ui("website/src/test/panel.css")
    assert not mod.watched_ui("website/src/components/Panel.test.tsx")


def test_pr_hygiene_runs_the_script_from_the_base_ref() -> None:
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = wf["jobs"]["pr-hygiene"]["steps"]
    step = next(s for s in steps if s.get("name") == "Check the evidence sections name this head")
    assert 'git show "$BASE_TIP:.github/scripts/pr_evidence_check.py"' in step["run"]
    for key in ("PR_BODY", "PR_CREATED_AT", "MERGE_BASE", "HEAD_SHA"):
        assert key in step["env"]
    names = [s.get("name") for s in steps]
    assert names.index("Resolve diff base (merge-base)") < names.index(step["name"])
