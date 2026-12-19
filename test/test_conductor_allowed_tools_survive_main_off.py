"""Main's own tests for ``test_conductor_allowed_tools_survive.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agent
from kiro_crew.agent_files import (
    CONDUCTOR_AGENT_FILENAME,
    PIPELINE_CONDUCTOR_AGENT_FILENAME,
    SECURITY_CONDUCTOR_AGENT_FILENAME,
)
from kiro_crew.agent_materialization import conductor_agents
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.platform import governance

#: (spec name, filename, installer) for the three installers; the ledger alias shares
#: ``_conductor_spec`` with the goal conductor and gets its own test below.
_CONDUCTORS = [
    pytest.param(
        "kirocrew-conductor",
        CONDUCTOR_AGENT_FILENAME,
        "_install_conductor_agent",
        id="conductor",
    ),
    pytest.param(
        "kirocrew-pipeline-conductor",
        PIPELINE_CONDUCTOR_AGENT_FILENAME,
        "_install_pipeline_conductor_agent",
        id="pipeline",
    ),
    pytest.param(
        "kirocrew-security-conductor",
        SECURITY_CONDUCTOR_AGENT_FILENAME,
        "_install_security_conductor_agent",
        id="security",
    ),
]

#: Mounted on every conductor and auto-approved by none of them: the entry a user
#: approves ("stop asking me about web fetches") and expects to stay approved. A
#: network builtin, because the always-on PreToolUse floor refuses ``fs_read`` or
#: ``execute_bash`` on any host, ceiling or not, and the rig below is that host.
_USER_GRANT = "web_fetch"

#: A grant an earlier release shipped on the spec and this one does not -- the bare
#: ``@kirocrew-core`` on the goal conductor. The pipeline and security conductors
#: have retired nothing (the pipeline conductor's one-release work-ledger verbs are
#: shipped again as the conductor base); on them an earlier release's file holds
#: nothing the history can claim.
_RETIRED_GRANT: dict[str, str | None] = {
    "kirocrew-conductor": "@kirocrew-core",
    "kirocrew-pipeline-conductor": None,
    "kirocrew-security-conductor": None,
}

#: An entry every regeneration drops from any conductor spec: a wildcard, which the
#: gate cannot judge and so is never carried forward.
_DROPPED_BY_EVERY_REWRITE = "session_*"

#: Work verbs NO release ever shipped on the spec, though a sibling spec ships or
#: shipped them: ``work_report`` is the worker's verb on every conductor, and
#: ``work_brief`` reached the goal conductor only, never the pipeline conductor. On
#: these specs they are a user's entries and must survive -- a table that named
#: them as Crew's would drop a hand-added approval at every start.
_NEVER_SHIPPED_HERE = [
    pytest.param(
        "_install_conductor_agent",
        CONDUCTOR_AGENT_FILENAME,
        "@kirocrew-work/work_report",
        id="conductor-work_report",
    ),
    pytest.param(
        "_install_pipeline_conductor_agent",
        PIPELINE_CONDUCTOR_AGENT_FILENAME,
        "@kirocrew-work/work_report",
        id="pipeline-work_report",
    ),
    pytest.param(
        "_install_pipeline_conductor_agent",
        PIPELINE_CONDUCTOR_AGENT_FILENAME,
        "@kirocrew-work/work_brief",
        id="pipeline-work_brief",
    ),
]

#: What the history holds BEYOND each spec's current tuple: exactly the grants a
#: release is shown to have shipped there and a later one stopped shipping. Every
#: other entry is shipped today and needs no archaeology; an entry can join this
#: residue only by being added here with its provenance.
#: The folder verbs retired from every conductor when dispatchers stopped managing
#: folders (rfc-crewmate-workers-under-the-crewmate.md, Design 6).
_FOLDER_TREE_AND_CREATE = frozenset(
    {"@kirocrew-dashboard/chat_folder_tree", "@kirocrew-dashboard/chat_folder_create"}
)
_FOLDER_FILE_SELF = frozenset({"@kirocrew-dashboard/chat_folder_file_self"})
#: The patrol budget check, retired once a work-ledger patrol had no bound to
#: check (rfc-permanent-patrol.md).
_PATROL_BUDGET = frozenset({"@kirocrew-work/patrol_budget"})
_VERIFIED_RETIREMENTS: dict[str, frozenset[str]] = {
    "kirocrew-conductor": frozenset({"@kirocrew-core"})
    | _FOLDER_TREE_AND_CREATE
    | _FOLDER_FILE_SELF
    | _PATROL_BUDGET,
    "kirocrew-ledger-conductor": _FOLDER_TREE_AND_CREATE | _FOLDER_FILE_SELF | _PATROL_BUDGET,
    "kirocrew-pipeline-conductor": _FOLDER_TREE_AND_CREATE,
    "kirocrew-security-conductor": _FOLDER_TREE_AND_CREATE | _FOLDER_FILE_SELF,
}


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A private agents directory, an ungoverned ceiling, and an accepting kiro-cli."""
    monkeypatch.setattr(agent, "kiro_agents_dir_path", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    monkeypatch.setattr(
        agent,
        "build_agent_config",
        lambda: {
            "name": "kirocrew",
            "prompt": "file://x",
            "mcpServers": {
                "kirocrew-core": {"command": "/resolved/kirocrew", "args": ["mcp-core"]},
            },
            "tools": ["fs_write", "@kirocrew-core"],
            "allowedTools": ["@kirocrew-core"],
        },
    )
    monkeypatch.setattr(
        agent, "_kirocrew_mcp_invocation", lambda sub: ("/resolved/kirocrew", [sub])
    )
    # An ungoverned host as the gate sees it: no ceiling, the floor still on.
    monkeypatch.setattr(agent, "_may_auto_approve", lambda ref: governance.may_skip_gate(ref, None))
    return tmp_path


def _read(agents_dir: Path, filename: str) -> dict:
    return json.loads((agents_dir / filename).read_text(encoding="utf-8"))


def _edit_allowed(agents_dir: Path, filename: str, mutate) -> None:
    """Edit the spec's ``allowedTools`` on disk the way a user does: by hand."""
    _edit_spec(agents_dir, filename, lambda data: mutate(data["allowedTools"]))


def _edit_spec(agents_dir: Path, filename: str, mutate) -> None:
    """Rewrite the spec on disk after *mutate* -- a hand edit, or another release's write."""
    path = agents_dir / filename
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class _SelRecorder:
    """Stands in for ``sel()``: records each audit call instead of writing it."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log_api_access(self, **fields: Any) -> None:
        self.events.append(fields)


@pytest.fixture
def sel_events(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    recorder = _SelRecorder()
    monkeypatch.setattr(agent, "sel", lambda: recorder)
    return recorder.events


def _warnings(caplog: pytest.LogCaptureFixture, filename: str) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and filename in record.getMessage()
    ]


def _one_line(caplog: pytest.LogCaptureFixture, filename: str) -> str:
    lines = _warnings(caplog, filename)
    assert len(lines) == 1, f"expected ONE warning naming the spec, got {lines!r}"
    return lines[0]


def _events(sel_events: list[dict[str, Any]], operation: str) -> list[dict[str, Any]]:
    return [e for e in sel_events if e.get("operation") == operation]


def _shipped_tuple(monkeypatch: pytest.MonkeyPatch, installer: str) -> tuple[str, ...]:
    """Run *installer* and return the shipped tuple it handed to ``_governed_grants``,
    the grants as the installer ships them and before the ceiling touches them."""
    seen: list[tuple[str, ...]] = []
    real = conductor_agents._governed_grants

    def recording(shipped: tuple[str, ...], **kwargs: Any) -> list[str] | None:
        seen.append(tuple(shipped))
        return real(shipped, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(conductor_agents, "_governed_grants", recording)
        assert getattr(agent, installer)() is True
    assert len(seen) == 1, "one install, one shipped tuple"
    return seen[0]


class TestTheHistoryClaimsOnlyWhatAReleaseShipped:
    """The table decides whose an entry is, so an entry it names that no release
    ever shipped on that spec is a user's approval dropped at every start -- the
    bug this change exists to fix, re-introduced for that one grant."""

    @pytest.mark.parametrize(
        ("name", "installer"),
        [
            pytest.param("kirocrew-conductor", "_install_conductor_agent", id="conductor"),
            pytest.param(
                "kirocrew-ledger-conductor", "_install_ledger_conductor_agent", id="ledger"
            ),
            pytest.param(
                "kirocrew-pipeline-conductor", "_install_pipeline_conductor_agent", id="pipeline"
            ),
            pytest.param(
                "kirocrew-security-conductor", "_install_security_conductor_agent", id="security"
            ),
        ],
    )
    def test_the_history_beyond_the_current_tuple_is_exactly_the_verified_retirements(
        self, agents_dir: Path, monkeypatch: pytest.MonkeyPatch, name: str, installer: str
    ) -> None:
        """Every history entry the spec ships today needs no archaeology; what is
        left is the residue a reader has to take on the table's word, so it is
        pinned to the retirements the installers' commit history shows."""
        shipped = set(_shipped_tuple(monkeypatch, installer))
        residue = conductor_agents._SHIPPED_GRANT_HISTORY[name] - shipped
        assert residue == _VERIFIED_RETIREMENTS[name], (
            f"{name}: the history names {sorted(residue - _VERIFIED_RETIREMENTS[name])} "
            "beyond the current tuple without a verified retirement behind it"
        )
