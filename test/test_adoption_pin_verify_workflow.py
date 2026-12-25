"""Contract tests for .github/workflows/adoption-pin-verify.yml.

The workflow runs ``scripts/adoption_pin.py verify`` on a pull request that touches
the pin table or what the tool compares it with, and daily on ``main``. Three
properties are pinned:

* ADVISORY -- the lane is in neither of ``pr-readiness.yml``'s lists, so a red run
  holds no merge and readiness never waits for it.
* PRIVILEGE -- no ``pull_request_target``, no secret, ``contents: read`` by default,
  and ``issues: write`` only on the job that never runs for a pull request.
* TRACKING -- the issue step executed for real with ``gh`` stubbed: a red ``main``
  opens one issue with the failing rows or comments on the open one, a green
  ``main`` closes it, a failed lookup files nothing, and a run on any other ref
  writes nothing and logs what it would have done.

Skipped where there is no POSIX bash to run the step under.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
WORKFLOW = WORKFLOWS / "adoption-pin-verify.yml"
TITLE = "adoption_pin.py verify is failing on main"
RUN_URL = "https://example.invalid/actions/runs/1"
_RECORD_SEPARATOR = "\x1e"


def _load() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(document: dict) -> dict:
    # PyYAML reads a bare ``on:`` key as the boolean True.
    return document.get("on") or document.get(True) or {}


# ── Advisory and least privilege ─────────────────────────────────────────────


def test_the_lane_stays_out_of_readiness() -> None:
    readiness = (WORKFLOWS / "pr-readiness.yml").read_text(encoding="utf-8")
    assert WORKFLOW.name not in readiness
    assert _load()["name"] not in readiness


def test_the_triggers_hold_no_pull_request_target_and_no_secret() -> None:
    triggers = _triggers(_load())
    assert "pull_request_target" not in triggers
    assert {"pull_request", "schedule", "workflow_dispatch"} <= set(triggers)
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")


def test_only_the_tracking_job_can_write_and_it_never_runs_for_a_pull_request() -> None:
    document = _load()
    assert document["permissions"] == {"contents": "read"}
    jobs = document["jobs"]
    for job_id, job in jobs.items():
        if job_id != "track":
            assert "write" not in (job.get("permissions") or {}).values(), job_id
    assert jobs["track"]["permissions"] == {"contents": "read", "issues": "write"}
    assert jobs["track"]["needs"] == "verify"
    assert "always()" in jobs["track"]["if"]
    assert "github.event_name != 'pull_request'" in jobs["track"]["if"]


def test_the_verify_checkout_has_the_history_the_tool_reads() -> None:
    checkout = next(
        step
        for step in _load()["jobs"]["verify"]["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout["with"]["fetch-depth"] == 0
    assert checkout["with"]["persist-credentials"] is False


@pytest.mark.parametrize("pattern", _triggers(_load())["pull_request"]["paths"])
def test_every_path_filter_names_a_file_on_disk(pattern: str) -> None:
    """A filter whose file moved stops matching without a word."""
    assert sorted(ROOT.glob(pattern)), f"{pattern} matches no file"


def _module_file(module: str) -> Path:
    path = ROOT.joinpath("src", *module.split("."))
    return path / "__init__.py" if path.is_dir() else path.with_suffix(".py")


def test_every_level_table_the_tool_reads_is_a_path_filter() -> None:
    """A level table moves the level a row needs without the pin file changing."""
    tool = ast.parse((ROOT / "scripts" / "adoption_pin.py").read_text(encoding="utf-8"))
    imports = [
        node
        for node in ast.walk(tool)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("kiro_crew.apps")
    ]
    bound = {
        alias.asname or alias.name: f"{node.module}.{alias.name}"
        for node in imports
        for alias in node.names
    }
    tables = {
        str(node.module)
        for node in imports
        for alias in node.names
        if alias.name.endswith(("LEVEL", "LEVELS"))
    } | {
        bound[node.value.id]
        for node in ast.walk(tool)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in bound
        and node.attr.endswith(("LEVEL", "LEVELS"))
    }
    filtered = {
        path
        for pattern in _triggers(_load())["pull_request"]["paths"]
        for path in ROOT.glob(pattern)
    }
    assert {"kiro_crew.apps.agent_mcp_policy_entry", "kiro_crew.apps.audit_sdk"} <= tables
    assert sorted(module for module in tables if _module_file(module) not in filtered) == []


# ── Tracking, executed for real ──────────────────────────────────────────────

pytestmark_posix = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="requires a POSIX bash to execute the step script",
)

#: The open-issue selector the step hands ``gh api --jq``.
_SELECTOR = ".[] | select(.pull_request == null and .title == env.TITLE) | .number"

# A ``gh`` that records each call, answers the lookup from a canned issue list with
# the step's own ``--jq`` selector, and keeps a copy of any ``--body-file``. The
# selector runs through the host's ``jq``; a host with none gets a stand-in for
# that one selector, so the tests run instead of skipping, and any other filter
# exits 2.
_GH_STUB = """
import json
import os
import shutil
import subprocess
import sys

SELECTOR = {selector!r}
args = sys.argv[1:]
with open(os.environ["STUB_CALLS"], "a", encoding="utf-8") as calls:
    calls.write(" ".join(args) + "\\x1e")
if args[:1] == ["api"]:
    code = int(os.environ["STUB_LOOKUP_EXIT"])
    if code:
        sys.exit(code)
    selector = args[args.index("--jq") + 1]
    with open(os.environ["STUB_ISSUES"], encoding="utf-8") as reply:
        issues = reply.read()
    jq = shutil.which("jq")
    if jq:
        out = subprocess.run(
            [jq, "-r", selector], input=issues, capture_output=True, text=True, encoding="utf-8"
        )
        sys.stdout.write(out.stdout)
        sys.stderr.write(out.stderr)
        sys.exit(out.returncode)
    if selector != SELECTOR:
        sys.stderr.write("jq stand-in: unsupported filter: %r\\n" % selector)
        sys.exit(2)
    for issue in json.loads(issues):
        if issue.get("pull_request") is None and issue.get("title") == os.environ["TITLE"]:
            print(issue["number"])
    sys.exit(0)
if "--body-file" in args:
    shutil.copyfile(args[args.index("--body-file") + 1], os.environ["STUB_BODY"])
""".format(selector=_SELECTOR)

_LOG = (
    "agent-worlds: ok\n"
    "auto-improvement: ok\n"
    "meetings: minAppSdkLevel 21 is below App Kit seam level 22, which the pinned tree uses\n"
)


def _step_script() -> str:
    (step,) = (
        step
        for step in _load()["jobs"]["track"]["steps"]
        if step.get("name") == "Open, update or close the tracking issue"
    )
    return step["run"]


def _run(
    tmp_path: Path,
    *,
    result: str,
    issues: list[dict],
    ref: str = "refs/heads/main",
    log: str | None = _LOG,
    lookup_exit: int = 0,
) -> tuple[subprocess.CompletedProcess, list[str], str]:
    """Run the step with a ``gh`` stub; return its result, every call, and the body posted."""
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    script = stubs / "gh_stub.py"
    script.write_text(_GH_STUB, encoding="utf-8")
    gh = stubs / "gh"
    gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{script}" "$@"\n', encoding="utf-8")
    gh.chmod(0o755)
    runner_temp = tmp_path / "runner-temp"
    (runner_temp / "adoption-pin-verify").mkdir(parents=True)
    if log is not None:
        (runner_temp / "adoption-pin-verify" / "verify.log").write_text(log, encoding="utf-8")
    issues_file = tmp_path / "issues.json"
    issues_file.write_text(json.dumps(issues), encoding="utf-8")
    calls_file = tmp_path / "calls.log"
    body_file = tmp_path / "posted-body.md"
    env = {
        **os.environ,
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "STUB_CALLS": str(calls_file),
        "STUB_ISSUES": str(issues_file),
        "STUB_BODY": str(body_file),
        "STUB_LOOKUP_EXIT": str(lookup_exit),
        "GH_TOKEN": "stub",
        "REPO": "example/repo",
        "REF": ref,
        "SHA": "0123abcd",
        "VERIFY_RESULT": result,
        "RUN_URL": RUN_URL,
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    out = subprocess.run(
        ["bash", "-e", "-c", _step_script()],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    raw = calls_file.read_text(encoding="utf-8") if calls_file.exists() else ""
    calls = [record for record in raw.split(_RECORD_SEPARATOR) if record]
    body = body_file.read_text(encoding="utf-8") if body_file.exists() else ""
    return out, calls, body


def test_the_jq_stand_in_implements_the_selector_the_step_uses() -> None:
    assert f"--jq '{_SELECTOR}'" in _step_script()


def _lookup_is_by_label(call: str) -> bool:
    return call.startswith(
        "api --paginate repos/example/repo/issues?state=open&labels=adoption-pin-verify"
    )


@pytestmark_posix
def test_a_red_main_opens_one_issue_with_the_failing_rows(tmp_path: Path) -> None:
    out, calls, body = _run(tmp_path, result="failure", issues=[])
    assert out.returncode == 0, out.stderr
    assert len(calls) == 3, calls
    assert _lookup_is_by_label(calls[0])
    assert calls[1].startswith("label create adoption-pin-verify --repo example/repo --force")
    assert calls[2].startswith(
        f"issue create --repo example/repo --title {TITLE} --label adoption-pin-verify"
    )
    assert "meetings: minAppSdkLevel 21 is below App Kit seam level 22" in body
    assert "Rows that passed: 2." in body
    assert "agent-worlds: ok" not in body
    assert RUN_URL in body


@pytestmark_posix
def test_a_red_main_comments_on_the_open_issue(tmp_path: Path) -> None:
    out, calls, body = _run(tmp_path, result="failure", issues=[{"number": 5, "title": TITLE}])
    assert out.returncode == 0, out.stderr
    assert len(calls) == 2, calls
    assert calls[1].startswith("issue comment 5 --repo example/repo --body-file")
    assert body.startswith("Still failing.")
    assert "meetings: minAppSdkLevel 21" in body


@pytestmark_posix
def test_an_issue_that_only_shares_the_label_is_not_the_tracking_issue(tmp_path: Path) -> None:
    issues = [{"number": 7, "title": f"{TITLE} on Windows"}]
    out, calls, _ = _run(tmp_path, result="failure", issues=issues)
    assert out.returncode == 0, out.stderr
    assert calls[-1].startswith("issue create --repo example/repo")
    assert not any(call.startswith("issue comment 7") for call in calls)


@pytestmark_posix
def test_a_cut_off_verify_job_with_no_log_still_files(tmp_path: Path) -> None:
    out, calls, body = _run(tmp_path, result="cancelled", issues=[], log=None)
    assert out.returncode == 0, out.stderr
    assert calls[-1].startswith("issue create --repo example/repo")
    assert "no log: the verify job ended before it wrote one" in body
    assert "verify job: `cancelled`" in body


@pytestmark_posix
def test_a_green_main_closes_the_open_issue(tmp_path: Path) -> None:
    out, calls, _ = _run(tmp_path, result="success", issues=[{"number": 5, "title": TITLE}])
    assert out.returncode == 0, out.stderr
    assert len(calls) == 2, calls
    assert calls[1].startswith("issue close 5 --repo example/repo --comment")
    assert RUN_URL in calls[1]


@pytestmark_posix
def test_a_green_main_with_no_open_issue_writes_nothing(tmp_path: Path) -> None:
    out, calls, _ = _run(tmp_path, result="success", issues=[])
    assert out.returncode == 0, out.stderr
    assert len(calls) == 1 and _lookup_is_by_label(calls[0]), calls


@pytestmark_posix
def test_a_run_off_main_writes_nothing_and_logs_what_it_would_post(tmp_path: Path) -> None:
    out, calls, _ = _run(tmp_path, result="failure", issues=[], ref="refs/heads/topic")
    assert out.returncode == 0, out.stderr
    assert len(calls) == 1 and _lookup_is_by_label(calls[0]), calls
    assert "Issue filing is gated to main" in out.stdout
    assert "On main it would: create." in out.stdout
    assert "meetings: minAppSdkLevel 21" in out.stdout


@pytestmark_posix
def test_a_failed_lookup_files_nothing(tmp_path: Path) -> None:
    out, calls, _ = _run(tmp_path, result="failure", issues=[], lookup_exit=1)
    assert out.returncode != 0
    assert len(calls) == 1, calls
