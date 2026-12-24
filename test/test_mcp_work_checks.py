"""The ``kirocrew-work`` ``accept_eval`` tool.

It runs goal-conductor's bundled evaluator in-process so a conductor's verify
cycle needs no ``execute_bash`` approval. Pinned here:

* **Same logic, imported.** The tool calls the packaged script's own functions,
  and agrees with the script run by stdin.
* **Fixed argv.** No argument names a command; the only argv that reaches
  ``subprocess`` is the evaluator's own template, and ``cmd`` stays refused.
* **Typed input.** A malformed document is refused by the schema, not run.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import agent, channel, mcp_core, mcp_work
from kiro_crew.skills import _BUILTIN_SKILLS_DIR
from kiro_crew.validation import ValidationError

SCRIPTS = Path(_BUILTIN_SKILLS_DIR) / "goal-conductor" / "scripts"


class _Proc:
    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def caller(monkeypatch):
    """A strict caller the gateway's ledger gate admits."""
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "chat-x")
    seen: list[str] = []

    def _admit(path, **kwargs):
        seen.append(path)
        return {"conductor": {}, "items": []}

    monkeypatch.setattr(mcp_work, "_get", _admit)
    return seen


@pytest.fixture
def argvs(monkeypatch):
    """Record every argv the evaluator runs; answer each as green."""
    seen: list[list[str]] = []

    def _fake_run(argv, **kwargs):
        assert kwargs.get("shell", False) is False
        seen.append(list(argv))
        return _Proc(0, "all checks passed")

    mod = mcp_work._skill_script("accept_eval")
    monkeypatch.setattr(mod.subprocess, "run", _fake_run)
    return seen


def _call(name: str, args: dict) -> str:
    return mcp_work._call_tool_inner(name, mcp_work._validate_args(name, args))


def test_the_check_is_advertised_and_granted_to_the_conductor_and_team_lead():
    names = [t["name"] for t in mcp_work._list_tools()]
    assert names[-1] == "accept_eval"
    assert mcp_work.CHECK_TOOLS == ("accept_eval",)
    # One tuple serves kirocrew-conductor and kirocrew-team-lead.
    for tool in mcp_work.CHECK_TOOLS:
        assert f"@kirocrew-work/{tool}" in agent._LEDGER_CONDUCTOR_WORK_GRANTS
        assert tool in channel.CHANNEL_AGENT_BLOCKED_TOOLS


def test_no_advertised_field_carries_a_command_or_path_to_run(fabric_off_and_on):
    """``items`` is a document to judge and ``item_id`` names one ledger item.
    Neither is a command, an argv or a path to run."""
    defs = {t["name"]: t for t in mcp_work._list_tools()}
    on_only = {"settle", "close_workers"} if fabric_off_and_on else set()
    fields = set(defs["accept_eval"]["inputSchema"]["properties"])
    assert fields == {"items", "item_id"} | on_only


def test_the_tool_loads_the_packaged_script():
    assert Path(mcp_work._skill_script("accept_eval").__file__) == SCRIPTS / "accept_eval.py"


def test_the_retired_patrol_budget_tool_is_gone(caller):
    """rfc-permanent-patrol.md: a work-ledger patrol has no bound to check."""
    assert "patrol_budget" not in {t["name"] for t in mcp_work._list_tools()}
    assert not (SCRIPTS / "patrol_budget.py").exists()
    out = mcp_work._call_tool_inner("patrol_budget", {"mode": "check"})
    assert out == "Error: unknown tool 'patrol_budget'"
    assert caller == []


def test_a_pr_checks_batch_runs_only_the_fixed_gh_argv(caller, argvs):
    out = json.loads(
        _call(
            "accept_eval",
            {
                "items": [
                    {
                        "id": "it_00000001",
                        "accept": {"kind": "pr_checks", "pr": 42, "repo": "owner/name"},
                        "status": "done",
                        # Extra spec text never reaches argv.
                        "argv": ["rm", "-rf", "/"],
                    }
                ]
            },
        )
    )
    assert out["results"][0]["id"] == "it_00000001"
    assert out["results"][0]["verdict"] == "pass"
    head = ["gh", "pr", "view", "42", "--repo", "owner/name", "--json", "headRefOid"]
    head += ["-q", ".headRefOid"]
    assert argvs == [head, ["gh", "pr", "checks", "42", "--repo", "owner/name"], head]


def test_a_file_batch_answers_both_ways(caller, argvs, tmp_path):
    present = tmp_path / "out.md"
    present.write_text("x", encoding="utf-8")
    out = json.loads(
        _call(
            "accept_eval",
            {
                "items": [
                    {"id": "a", "accept": {"kind": "file", "path": str(present)}},
                    {"id": "b", "accept": {"kind": "file", "path": str(tmp_path / "nope")}},
                ]
            },
        )
    )
    assert [r["verdict"] for r in out["results"]] == ["pass", "fail"]
    assert argvs == []


def test_a_screened_out_file_path_is_refused_without_a_probe(caller, argvs, monkeypatch):
    """A sensitive path, or a UNC share whose probe would authenticate over SMB on
    Windows, is refused before the evaluator stats anything; siblings keep their
    order and are probed at the screen's canonical path."""
    from kiro_crew import hooks

    unc = "\\\\attacker\\share\\x"
    monkeypatch.setattr(
        hooks, "validate_file_path", lambda raw: None if raw == unc else "/canonical" + raw
    )
    probed: list[str] = []
    mod = mcp_work._skill_script("accept_eval")
    monkeypatch.setattr(mod.Path, "exists", lambda self: probed.append(str(self)) or False)
    out = json.loads(
        _call(
            "accept_eval",
            {
                "items": [
                    {"id": "a", "accept": {"kind": "file", "path": "/x"}},
                    {"id": "unc", "accept": {"kind": "file", "path": unc}},
                    {"id": "h", "accept": {"kind": "human_approval"}},
                ]
            },
        )
    )
    assert [(r["id"], r["verdict"]) for r in out["results"]] == [
        ("a", "fail"),
        ("unc", "refused"),
        ("h", "pending"),
    ]
    # Path.exists is patched process-wide, so config reads are probed too; only
    # the two item paths matter here.
    item_probes = [p for p in probed if "canonical" in p or "attacker" in p]
    assert item_probes == [str(Path("/canonical/x"))]


def test_the_cmd_kind_is_still_refused_and_runs_nothing(caller, argvs):
    out = json.loads(
        _call(
            "accept_eval",
            {"items": [{"id": "c", "accept": {"kind": "cmd", "argv": ["touch", "/tmp/x"]}}]},
        )
    )
    assert out["results"][0]["verdict"] == "refused"
    assert "'cmd' kind was removed" in out["results"][0]["evidence"]
    assert argvs == []


@pytest.mark.parametrize(
    "args",
    [
        {"items": "not a list"},
        {"items": [], "command": "ls"},  # an unknown field
        {"items": [{}] * 257},
        {"item_id": "not-an-item-id"},
    ],
)
def test_a_malformed_document_is_refused_by_the_schema(args):
    with pytest.raises(ValidationError):
        mcp_work._validate_args("accept_eval", args)


def test_a_non_object_item_is_one_error_verdict_not_a_crash(caller, argvs):
    out = json.loads(
        _call("accept_eval", {"items": [1, {"id": "ok", "accept": {"kind": "human_approval"}}]})
    )
    assert [r["verdict"] for r in out["results"]] == ["error", "pending"]


def test_the_tool_and_the_script_agree(caller, tmp_path):
    doc = {"items": [{"id": "a", "accept": {"kind": "file", "path": str(tmp_path)}}, {"id": "b"}]}
    proc = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "accept_eval.py")],
        input=json.dumps(doc),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0
    assert json.loads(_call("accept_eval", doc)) == json.loads(proc.stdout)
    # Malformed JSON on stdin: the script's own refusal is unchanged.
    bad = subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / "accept_eval.py")],
        input="{not json",
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert bad.returncode == 2
    assert json.loads(bad.stdout) == {"error": 'stdin must be JSON: {"items": [...]}'}


def test_each_check_passes_the_ledger_gate_first(caller, argvs):
    _call("accept_eval", {"items": [{"id": "h", "accept": {"kind": "human_approval"}}]})
    assert caller == ["/api/work-ledger?compact=true"]


@pytest.mark.parametrize("code", ["channel_session", "restricted_session", "no_ledger"])
@pytest.mark.parametrize("tool", mcp_work.CHECK_TOOLS)
def test_a_caller_the_ledger_gate_refuses_runs_no_check(tool, code, monkeypatch):
    """Auto-approved calls never reach the channel block's permission prompt, so the
    gateway's ledger gate is what keeps a channel or restricted session out."""
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "channel:slack:x")
    monkeypatch.setattr(mcp_work, "_get", lambda *a, **k: {"error": "refused", "code": code})
    monkeypatch.setattr(mcp_work, "_skill_script", lambda name: pytest.fail("ran"))
    out = mcp_work._call_tool_inner(tool, {"items": []})
    assert out.startswith("Error:") and f"[{code}]" in out


@pytest.mark.parametrize("tool", mcp_work.CHECK_TOOLS)
def test_a_subagent_identity_is_refused(tool, monkeypatch):
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "")
    monkeypatch.setattr(mcp_work, "_skill_script", lambda name: pytest.fail("ran"))
    assert mcp_work._call_tool_inner(tool, {}).startswith("Error:")


def _planted_default(tmp_path, monkeypatch) -> Path:
    """A backend folder holding a file named like a chat's own, made the cwd."""
    backend = tmp_path / "_default"
    backend.mkdir()
    (backend / "report.md").write_text("another session's file", encoding="utf-8")
    monkeypatch.chdir(backend)
    return backend


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_relative_file_bar_is_refused_never_judged_against_the_backend_folder(
    caller, argvs, tmp_path, monkeypatch
):
    """A shared backend runs in ``<workspace>/_default``, so a relative path would be
    judged against another session's file there. It is refused before any probe, and
    an absolute path is judged as before."""
    backend = _planted_default(tmp_path, monkeypatch)
    out = json.loads(
        _call(
            "accept_eval",
            {
                "items": [
                    {"id": "rel", "accept": {"kind": "file", "path": "report.md"}},
                    {"id": "abs", "accept": {"kind": "file", "path": str(backend / "report.md")}},
                ]
            },
        )
    )
    rel, absolute = out["results"]
    assert rel["verdict"] == "refused" and "absolute path" in rel["evidence"]
    assert absolute["verdict"] == "pass"


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_stored_relative_file_bar_gets_the_same_refusal(tmp_path, monkeypatch):
    """A bar stored before this refusal, with a relative path, is answered the same way
    when the conductor checks its board: refused, never pass."""
    _planted_default(tmp_path, monkeypatch)
    accept = {"kind": "file", "path": "report.md"}
    board = {
        "items": [{"item_id": "it_1", "state": "open", "status": "done", "acceptance": accept}],
        "accept_batch": {"items": [{"id": "it_1", "accept": accept}]},
    }
    out = json.loads(mcp_work._accept_eval({}, board))
    (only,) = out["results"]
    assert only["id"] == "it_1" and only["verdict"] == "refused"


def test_with_the_fabric_off_a_relative_file_bar_is_judged_as_on_main(
    caller, argvs, tmp_path, monkeypatch
):
    """No Crew server runs on a shared backend with the runtime fabric off: a relative
    bar, given or stored, is judged as main judges it, not refused."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    _planted_default(tmp_path, monkeypatch)
    out = json.loads(
        _call(
            "accept_eval",
            {"items": [{"id": "rel", "accept": {"kind": "file", "path": "report.md"}}]},
        )
    )
    (rel,) = out["results"]
    assert rel["verdict"] != "refused" and "absolute path" not in rel.get("evidence", "")
    accept = {"kind": "file", "path": "report.md"}
    board = {
        "items": [{"item_id": "it_1", "state": "open", "status": "done", "acceptance": accept}],
        "accept_batch": {"items": [{"id": "it_1", "accept": accept}]},
    }
    (only,) = json.loads(mcp_work._accept_eval({}, board))["results"]
    assert only["verdict"] != "refused"


@pytest.mark.parametrize("field", ["path", "repo"])
def test_a_windows_bar_with_no_drive_is_refused_as_relative(monkeypatch, field):
    """It would be judged on the tool server's drive, not the chat's."""
    from pathlib import PureWindowsPath

    from kiro_crew import mcp_work_eval

    monkeypatch.setattr(mcp_work_eval, "Path", PureWindowsPath, raising=False)
    refused = mcp_work_eval.refuse_relative_path({"id": "it_1"}, field, "/reports/result.txt")
    assert refused is not None and refused["verdict"] == "refused"
    assert mcp_work_eval.refuse_relative_path({"id": "it_1"}, field, "D:/r.txt") is None
