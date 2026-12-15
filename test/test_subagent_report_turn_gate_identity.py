"""The tool gate judges a sub-agent's report turn as a turn of its parent's session.

A child's report into a channel or cron parent runs as the next turn of that
parent's session (``_inject_with_retry``). Each permission request it raises is
judged under the parent's session key, so a governance profile bound to the
parent's surface decides it, as it decides that turn's spawns, and the held
limits of the Bot the parent session runs as hold it. No agent name is guessed
for the turn. With no profile, or a profile bound to another surface or to the
agent the parent session was started with, the call runs as before.
"""

from __future__ import annotations

import dataclasses
import json
from types import SimpleNamespace

import pytest
from slack_gateway_coverage_helpers import _slack_nudge_orchestrator

from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.governance import parse_policy
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST

#: Each parent kind the report path serves, and the surface its key names.
_PARENTS = [
    ("slack:111.222", "slack"),
    ("111.222", "slack"),
    ("cron:j1", "cron"),
    ("telegram:kirocrew:direct:U1", "telegram"),
]


class _Parent:
    """The parent's live session; its turn asks to run one tool."""

    def __init__(self) -> None:
        self.capabilities = capabilities_for(ACP_BACKEND_KIRO)
        self._agent = "a1"
        self.session_id = "acp-1"
        self.cwd = "/w"
        self.approved: list[str] = []
        self.rejected: list[str] = []

    async def stream(self, message, **_kw):
        yield AcpEvent(kind=EVENT_PERMISSION_REQUEST, request_id="rq1", title="List files")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def approve_tool(self, request_id, **_kw):
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id, **_kw):
        self.rejected.append(request_id)


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    """An isolated profile store under a policy ceiling that permits everything."""
    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    base = build_default_context(KiroCrewConfig.load())
    ctx_mod.set_context(
        dataclasses.replace(
            base, governance=parse_policy({"version": 1, "boot": {"fail_closed": True}})
        )
    )
    yield d
    gp.reset_store()
    ctx_mod.reset_context()


def _bind_read_only(d, kind: str, ident: str) -> None:
    """A profile bound to *ident* whose tools allow-set is ``read`` alone."""
    (d / "p.json").write_text(
        json.dumps(
            {
                "name": "p",
                "bind": {"type": kind, "id": ident},
                "tools": {"mode": "allow", "allow": ["read"]},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


async def _report(parent_key: str) -> _Parent:
    parent = _Parent()
    orch = _slack_nudge_orchestrator()
    label = parent_key.split(":", 1)[0]
    await orch._inject_with_retry(SimpleNamespace(id="sa-1"), parent, "report", parent_key, label)
    return parent


@pytest.mark.asyncio
@pytest.mark.parametrize(("parent_key", "surface"), _PARENTS)
@pytest.mark.parametrize(
    ("bound", "refused"),
    [("own", True), ("none", False), ("other", False), ("template", False)],
)
async def test_the_profile_bound_to_the_parents_surface_judges_its_report_turn(
    profiles, parent_key, surface, bound, refused
):
    if bound == "own":
        _bind_read_only(profiles, "surface", surface)
    elif bound == "other":
        _bind_read_only(profiles, "surface", "discord")
    elif bound == "template":
        # The agent the parent session was started with is not the name its own
        # turns hand the gate on every surface, so it judges nothing here.
        _bind_read_only(profiles, "task", _Parent()._agent)
    parent = await _report(parent_key)
    # The parent's surface profile refuses the call its allow-set leaves out;
    # with no profile for that surface the call runs, as on a default install.
    assert (parent.rejected, parent.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))


@pytest.mark.asyncio
@pytest.mark.parametrize(("member", "refused"), [("m1", True), ("m2", False)])
async def test_the_held_limits_of_the_parent_sessions_bot_hold_its_report_turn(
    profiles, tmp_path, monkeypatch, member, refused
):
    from kiro_crew import execution_context, mate_held_rules
    from kiro_crew.config import paths as paths_mod

    gp.reset_store()
    bots = tmp_path / "bots"
    bots.mkdir()
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: bots / "mates")
    rules = {"ava": {"member_id": "m1", "rules": [{"text": "ask first", "capability": "*"}]}}
    (bots / "migrated.json").write_text(
        json.dumps({mate_held_rules.HELD_KEY: rules}), encoding="utf-8"
    )
    execution = SimpleNamespace(member_id=member)
    for name in ("read_session_execution", "read_vouched_session_execution"):
        monkeypatch.setattr(
            execution_context, name, lambda key, *_a, **_k: execution if key == "cron:j1" else None
        )
    parent = await _report("cron:j1")
    # A turn with nobody to ask refuses what the parent's Bot holds for a person;
    # a session that runs as another Bot is not held by it.
    assert (parent.rejected, parent.approved) == ((["rq1"], []) if refused else ([], ["rq1"]))
