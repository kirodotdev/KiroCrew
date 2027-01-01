"""``fixed_pin_check.py``: a BLOCKING finding marked `fixed in <sha>` comes with a test.

Pinned here: which test files reach a flagged module (file name, dotted import, a
frontend import), which dispositions are in scope (a `fixed in` outcome for a
file-level span, recovered by hashing the fix tree's paths, not a rebuttal), the end-to-end verdict against a real repository
(a code-only fix is unpinned, a fix with a test is pinned), and the workflow job
that runs it on every fixed disposition.
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = (
    ROOT
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
)
SCRIPT = SCRIPTS / "fixed_pin_check.py"
WORKFLOW = ROOT / ".github" / "workflows" / "disposition-deferral-check.yml"

mod = load_skill_script("fixed_pin_check_under_test", SCRIPT)
contract = load_skill_script("review_contract_for_fixed_pin", SCRIPTS / "_review_contract.py")

FLAGGED = "src/kiro_crew/monitoring/watch_loop.py"


@pytest.mark.parametrize(
    ("test_path", "text"),
    [
        ("test/test_watch_loop.py", ""),
        ("test/test_monitor_stop.py", "from kiro_crew.monitoring.watch_loop import run\n"),
        ("test/test_monitor_stop.py", "from kiro_crew.monitoring import watch_loop\n"),
        ("test/test_monitor_stop.py", "import kiro_crew.monitoring.watch_loop as wl\n"),
    ],
)
def test_a_test_reaches_the_flagged_module(test_path: str, text: str) -> None:
    assert mod.reaches(FLAGGED, test_path, text)


def test_an_unrelated_test_does_not_reach_it() -> None:
    assert not mod.reaches(FLAGGED, "test/test_cron.py", "from kiro_crew.cron import loop\n")


def test_a_frontend_test_reaches_a_component_by_file_name_only() -> None:
    flagged = "website/src/components/chat/ToolCard.tsx"
    assert mod.reaches(flagged, "website/src/components/chat/ToolCard.test.tsx", "")
    assert not mod.reaches(
        flagged, "website/src/components/chat/cards.test.tsx", "import { X } from './ToolCard';\n"
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("test/test_a.py", True),
        ("website/src/a.test.tsx", True),
        ("src/kiro_crew/testing/wait.py", False),
        ("src/kiro_crew/a.py", False),
    ],
)
def test_is_test(path: str, expected: bool) -> None:
    assert mod.is_test(path) is expected


# ------------------------------------------------------------ dispositions


def _disposition(head: str, span: str, outcome: str) -> str:
    return f"<!-- ai-review-disposition target=gpt head={head} -->\n- **loop never stops** span={span}\n> {outcome}\n"


def _span(path: str) -> str:
    return contract.span_hash(path, "gpt/BLOCKING")


CANDIDATES = [FLAGGED, "src/kiro_crew/other.py", "test/test_other.py"]


def _found(body: str):
    parsed = mod.parse_fix(body, contract)
    if parsed is None:
        return None
    head, fix, spans, reviewers = parsed
    return head, fix, mod.flagged_paths(CANDIDATES, spans, reviewers, contract)


def test_a_fixed_disposition_names_its_flagged_path() -> None:
    head = "a" * 40
    body = _disposition(head, _span(FLAGGED), "fixed in bbbbbbbbbbbb: stop on cancel")
    assert _found(body) == (head, "bbbbbbbbbbbb", [FLAGGED])


def test_an_opus_span_maps_through_its_own_reviewer_name() -> None:
    head = "a" * 40
    span = contract.span_hash(FLAGGED, "opus/BLOCKING")
    body = _disposition(head, span, "fixed in bbbbbbbbbbbb: x").replace("target=gpt", "target=opus")
    assert _found(body) == (head, "bbbbbbbbbbbb", [FLAGGED])


def test_an_outcome_prefixed_fix_is_in_scope() -> None:
    head = "a" * 40
    body = _disposition(head, _span(FLAGGED), "Outcome: fixed in bbbbbbbbbbbb: stop on cancel")
    assert _found(body) == (head, "bbbbbbbbbbbb", [FLAGGED])


@pytest.mark.parametrize(
    "line",
    [
        f"BLOCKING -- `{FLAGGED}:60` -- The loop never stops",
        f"BLOCKING -- **`{FLAGGED}:60`** -- The loop never stops",
        f"**BLOCKING** \u2014 `{FLAGGED}:60` \u2014 The loop never stops",
    ],
)
def test_a_span_hashed_from_a_backticked_location_names_the_bare_path(line: str) -> None:
    head = "a" * 40
    lane = {"body": f"<!-- codex-ai-review -->\n{line}\n[GPT-REVIEWED] {head}"}
    bindings = dict(contract.DEFAULT_MARKER_BINDINGS)
    [finding] = contract.extract_findings([lane], head, bindings)
    assert finding["span"] == _span("`" + FLAGGED)
    body = _disposition(head, finding["span"], "fixed in bbbbbbbbbbbb: stop on cancel")
    assert _found(body) == (head, "bbbbbbbbbbbb", [FLAGGED])


def test_a_rebuttal_is_out_of_scope() -> None:
    head = "a" * 40
    body = _disposition(head, _span(FLAGGED), "Rebutted: the loop stops on cancel already")
    assert _found(body) is None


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


def _commit(repo: Path, files: dict[str, str], msg: str) -> str:
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        _git(repo, "add", path)
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _run(
    tmp_path: Path,
    monkeypatch,
    capsys,
    with_test: bool,
    delete_test: bool = False,
    delete_module: bool = False,
) -> tuple[int, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    head = _commit(
        repo, {FLAGGED: "x = 1\n", "test/test_watch_loop.py": "def test(): pass\n"}, "judged head"
    )
    files = {FLAGGED: "x = 2\n"}
    if with_test:
        files["test/test_monitor_stop.py"] = "from kiro_crew.monitoring.watch_loop import x\n"
    if delete_test:
        _git(repo, "rm", "-q", "test/test_watch_loop.py")
    if delete_module:
        _git(repo, "rm", "-q", FLAGGED)
        files = {"src/kiro_crew/monitoring/loop.py": "x = 2\n"}
    fix = _commit(repo, files, "fix")
    disposition = tmp_path / "disposition.md"
    disposition.write_text(
        _disposition(head, _span(FLAGGED), f"fixed in {fix[:12]}: x"), encoding="utf-8"
    )
    # In process, not a child interpreter: the script's git calls run in the cwd.
    monkeypatch.chdir(repo)
    for key, value in _git_env().items():
        monkeypatch.setenv(key, value)
    rc = mod.main(["fixed_pin_check.py", "--disposition-file", str(disposition)])
    captured = capsys.readouterr()
    return rc, captured.out + captured.err


def test_a_code_only_fix_is_fixed_but_not_pinned(tmp_path: Path, monkeypatch, capsys) -> None:
    rc, out = _run(tmp_path, monkeypatch, capsys, with_test=False)
    assert rc == mod.NOT_PINNED, out
    assert f"FIXED BUT NOT PINNED: {FLAGGED}" in out


def test_deleting_the_modules_test_does_not_pin_it(tmp_path: Path, monkeypatch, capsys) -> None:
    rc, out = _run(tmp_path, monkeypatch, capsys, with_test=False, delete_test=True)
    assert rc == mod.NOT_PINNED, out


def test_a_fix_that_deletes_the_flagged_module_is_still_checked(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    rc, out = _run(tmp_path, monkeypatch, capsys, with_test=False, delete_module=True)
    assert rc == mod.NOT_PINNED, out
    assert f"FIXED BUT NOT PINNED: {FLAGGED}" in out


def test_a_fix_with_a_test_of_the_module_is_pinned(tmp_path: Path, monkeypatch, capsys) -> None:
    rc, out = _run(tmp_path, monkeypatch, capsys, with_test=True)
    assert rc == 0, out
    assert "Pinned:" in out


# ------------------------------------------------------------ GitHub API backend


def _fake_api(
    files: list,
    blobs: dict,
    text: bytes,
    calls: list,
    fail_contents: bool = False,
    pr_files: list | None = None,
    dirs: frozenset = frozenset(),
):
    """A `gh api` stand-in: compare lists ``files``, the PR ``pr_files``; contents serves ``blobs[(ref, path)]``."""

    def fake_run(args: list[str]) -> tuple[int, str, str]:
        calls.append(args)
        route = args[-1]
        if "/compare/" in route:
            return 0, json.dumps({"files": files}), ""
        if "/pulls/" in route:
            return 0, json.dumps(pr_files or []), ""
        if "/contents/" in route:
            if fail_contents:
                return 1, "", "gh: HTTP 503"
            path, ref = route.split("/contents/")[1].split("?ref=")
            if (ref, path) in dirs:
                return 0, json.dumps([{"name": "x.py", "type": "file", "sha": "d1"}]), ""
            blob = blobs.get((ref, path))
            if blob is None:
                return 1, "", "gh: Not Found (HTTP 404)"
            return 0, json.dumps({"sha": blob, "content": base64.b64encode(text).decode()}), ""
        return 1, "", "unexpected"

    return fake_run


def test_the_api_backend_never_lists_a_whole_tree(monkeypatch) -> None:
    calls: list[list[str]] = []
    files = [
        {"filename": FLAGGED, "status": "modified"},
        {"filename": "test/test_monitor_stop.py", "status": "added"},
        {"filename": "test/test_gone.py", "status": "removed"},
    ]
    blobs = {("f", "test/test_monitor_stop.py"): "t2"}
    text = b"from kiro_crew.monitoring.watch_loop import x\n"
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, text, calls))
    repo = mod.GitHubRepo("o/r", "7")
    assert FLAGGED in repo.candidates("h", "f")
    assert mod.unpinned(repo, "h", "f", [FLAGGED]) == []
    assert all(c[:2] == ["gh", "api"] for c in calls)
    assert not any("/git/trees/" in c[-1] for c in calls)


def test_an_unchanged_branch_test_does_not_pin_a_rebased_fix(monkeypatch) -> None:
    # After a rebase, compare (from the merge base) lists the branch's own old test.
    files = [
        {"filename": FLAGGED, "status": "modified"},
        {"filename": "test/test_watch_loop.py", "status": "added"},
    ]
    blobs = {("h", "test/test_watch_loop.py"): "t1", ("f", "test/test_watch_loop.py"): "t1"}
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, b"", []))
    assert mod.unpinned(mod.GitHubRepo("o/r"), "h", "f", [FLAGGED]) == [FLAGGED]


def test_a_renamed_flagged_module_is_a_candidate(monkeypatch) -> None:
    files = [{"filename": "src/kiro_crew/x.py", "previous_filename": FLAGGED, "status": "renamed"}]
    monkeypatch.setattr(mod, "_run", _fake_api(files, {}, b"", []))
    assert FLAGGED in mod.GitHubRepo("o/r").candidates("h", "f")


def _capped_compare() -> list:
    return [{"filename": FLAGGED, "status": "modified"}] + [
        {"filename": f"src/kiro_crew/main_{i}.py", "status": "modified"} for i in range(299)
    ]


def test_a_test_past_the_compare_cap_is_read_from_the_pr_file_list(monkeypatch) -> None:
    pr_files = [{"filename": "test/test_monitor_stop.py", "status": "modified"}]
    blobs = {("h", "test/test_monitor_stop.py"): "t1", ("f", "test/test_monitor_stop.py"): "t2"}
    text = b"from kiro_crew.monitoring.watch_loop import x\n"
    monkeypatch.setattr(
        mod, "_run", _fake_api(_capped_compare(), blobs, text, [], pr_files=pr_files)
    )
    assert mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED]) == []


def test_a_test_the_pr_removed_does_not_pin(monkeypatch) -> None:
    pr_files = [{"filename": "test/test_watch_loop.py", "status": "removed"}]
    files = [{"filename": FLAGGED, "status": "modified"}]
    blobs = {("h", "test/test_watch_loop.py"): "t1", ("f", "test/test_watch_loop.py"): "t2"}
    text = b"from kiro_crew.monitoring.watch_loop import x\n"
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, text, [], pr_files=pr_files))
    assert mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED]) == [FLAGGED]


def test_a_pr_listed_test_unchanged_in_the_fix_range_does_not_pin(monkeypatch) -> None:
    pr_files = [{"filename": "test/test_watch_loop.py", "status": "modified"}]
    files = [{"filename": FLAGGED, "status": "modified"}]
    blobs = {("h", "test/test_watch_loop.py"): "t1", ("f", "test/test_watch_loop.py"): "t1"}
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, b"", [], pr_files=pr_files))
    assert mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED]) == [FLAGGED]


def test_a_pr_listed_test_gone_at_the_fix_does_not_abort_the_check(monkeypatch) -> None:
    pr_files = [
        {"filename": "test/test_watch_loop.py", "status": "modified"},
        {"filename": "test/test_monitor_stop.py", "status": "added"},
    ]
    files = [{"filename": FLAGGED, "status": "modified"}]
    blobs = {("h", "test/test_watch_loop.py"): "t1", ("f", "test/test_monitor_stop.py"): "t2"}
    text = b"from kiro_crew.monitoring.watch_loop import x\n"
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, text, [], pr_files=pr_files))
    assert mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED]) == []


def test_a_pr_listed_test_that_was_a_directory_at_the_fix_does_not_crash(monkeypatch) -> None:
    pr_files = [
        {"filename": "test/test_watch_loop.py", "status": "added"},
        {"filename": "test/test_monitor_stop.py", "status": "added"},
    ]
    files = [{"filename": FLAGGED, "status": "modified"}]
    blobs = {("f", "test/test_monitor_stop.py"): "t2"}
    dirs = frozenset({("f", "test/test_watch_loop.py")})
    text = b"from kiro_crew.monitoring.watch_loop import x\n"
    monkeypatch.setattr(
        mod, "_run", _fake_api(files, blobs, text, [], pr_files=pr_files, dirs=dirs)
    )
    assert mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED]) == []


def test_a_pr_listed_test_that_was_a_directory_at_the_judged_head_pins(monkeypatch) -> None:
    pr_files = [{"filename": "test/test_watch_loop.py", "status": "added"}]
    files = [{"filename": FLAGGED, "status": "modified"}]
    blobs = {("f", "test/test_watch_loop.py"): "t2"}
    dirs = frozenset({("h", "test/test_watch_loop.py")})
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, b"", [], pr_files=pr_files, dirs=dirs))
    assert mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED]) == []


def test_a_compared_test_missing_at_the_fix_is_a_read_failure(monkeypatch) -> None:
    files = [
        {"filename": FLAGGED, "status": "modified"},
        {"filename": "test/test_watch_loop.py", "status": "modified"},
    ]
    blobs = {("h", "test/test_watch_loop.py"): "t1"}
    monkeypatch.setattr(mod, "_run", _fake_api(files, blobs, b"", []))
    with pytest.raises(RuntimeError, match="missing at f"):
        mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED])


@pytest.mark.parametrize("cap", ["compare", "pr"])
def test_a_capped_file_list_with_no_test_is_a_read_failure(monkeypatch, cap: str) -> None:
    files = [{"filename": FLAGGED, "status": "modified"}]
    pr_files: list = []
    if cap == "compare":
        files = _capped_compare()
    else:
        pr_files = [
            {"filename": f"src/kiro_crew/pr_{i}.py", "status": "modified"} for i in range(3000)
        ]
    monkeypatch.setattr(mod, "_run", _fake_api(files, {}, b"", [], pr_files=pr_files))
    with pytest.raises(RuntimeError, match="at its cap"):
        mod.unpinned(mod.GitHubRepo("o/r", "7"), "h", "f", [FLAGGED])


def test_a_read_failure_is_an_environment_error_not_a_finding(monkeypatch) -> None:
    files = [{"filename": "test/test_monitor_stop.py", "status": "added"}]
    monkeypatch.setattr(mod, "_run", _fake_api(files, {}, b"", [], fail_contents=True))
    with pytest.raises(RuntimeError):
        mod.unpinned(mod.GitHubRepo("o/r"), "h", "f", [FLAGGED])


# ------------------------------------------------------------ wiring


def test_the_workflow_runs_the_check_on_fixed_dispositions_without_an_expression_body() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    job = yaml.safe_load(text)["jobs"]["validate-fixed-pin"]
    assert "contains(github.event.comment.body, 'fixed')" in job["if"]
    run = "\n".join(s.get("run", "") for s in job["steps"])
    assert "fixed_pin_check.py" in run and "issues/comments/$COMMENT_ID" in run
    # The PR's commits are read through the API, never fetched into this job.
    assert '--github "$REPO" --pr "$PR_NUMBER"' in run and "git fetch" not in run
    # Exit 3 is the finding: the runner's `bash -e` must not abort before the reply.
    assert "|| rc=$?" in run
    assert "<!-- fixed-pin-check -->" in run
    # The body expression stays in the deferral job's env only (shell-injection guard).
    assert text.count("${{ github.event.comment.body }}") == 1
