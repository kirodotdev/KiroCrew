"""KAS's folder round, read as a listing, still meets an organisation's ask off the dashboard.

The session handle hands every consumer the listing of the command's folder
(``test_kas_folder_round.py``). The listing keeps KAS's consent marks, so each
surface's own ``person_ask`` check still holds it when the organisation asks: a
surface with a person asks that person, and a surface with nobody refuses it,
never a yes. The dashboard chat is ``test_kas_folder_round_dashboard.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_kas_folder_round import _COMMAND, _folder_round, _turn
from test_messaging_driver import _RecordingRenderer, _ScriptedProvider

from kiro_crew import mate_held_rules, web_ask_rule
from kiro_crew.acp.types import EVENT_COMPLETE, AcpEvent
from kiro_crew.hooks import HookManager, HooksConfig
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission
from kiro_crew.messaging import APPROVAL_AUTO, TurnDriver
from kiro_crew.providers.acp import AcpProvider

_ORG_ASK = {"matchedRule": {"effect": "ask"}, "scope": "organization"}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def lts(monkeypatch: pytest.MonkeyPatch) -> None:
    """An LTS build as ``web_ask_rule`` reads it; the handle that builds the listing is unchanged."""
    monkeypatch.setattr(web_ask_rule, "edition", SimpleNamespace(is_lts=lambda: True))
    monkeypatch.setattr(mate_held_rules, "held_for", lambda *a, **k: [])


async def _listing(project: Path, *, rule: dict | None) -> AcpEvent:
    """The folder round as a real session handle hands it on."""
    asked, _ = await _turn(
        project,
        {"command": _COMMAND, "cwd": str(project)},
        _folder_round(".", str(project), rule=rule),
    )
    listing = asked[1]
    assert listing.title == "List Directory" and not listing.is_shell
    assert listing.kas_managed_ask is (rule is not None)
    return listing


class _Wire:
    supports_steer = True
    supports_refusal_steer = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def steer(self, message: str, *, origin: str = "user") -> bool:
        return True

    async def approve_tool(self, request_id: Any, **_: Any) -> None:
        self.calls.append("approve")

    async def reject_tool(self, request_id: Any, **_: Any) -> None:
        self.calls.append("reject")


@pytest.mark.parametrize("org_ask", [True, False], ids=["org-ask", "no-rule"])
def test_a_channel_turn_asks_its_person_about_an_org_asked_folder(
    lts: None, project: Path, org_ask: bool
) -> None:
    """A linked channel's turn (``TurnDriver``, Slack and the other messaging
    channels) on ``auto``: an organisation's ask on the folder reaches the person
    as a held call and is not approved on its own; with no rule the read runs."""
    listing = asyncio.run(_listing(project, rule=_ORG_ASK if org_ask else None))
    asked: list[tuple[Any, bool]] = []

    async def person(event: Any) -> bool:
        asked.append((event.request_id, mate_held_rules.call_is_held()))
        return False

    wire = _ScriptedProvider([listing, AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")])
    driver = TurnDriver(wire, _RecordingRenderer(), approval_mode=APPROVAL_AUTO, decider=person)
    asyncio.run(driver.run("hello"))

    if org_ask:
        assert asked == [(listing.request_id, True)]
        assert wire.approved == [] and wire.rejected == [listing.request_id]
    else:
        assert asked == [] and wire.approved == [listing.request_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("org_ask", [True, False], ids=["org-ask", "no-rule"])
async def test_a_turn_with_nobody_to_ask_refuses_an_org_asked_folder(
    lts: None, project: Path, org_ask: bool
) -> None:
    """A cron job, task runner or headless sub-agent turn (``_resolve_permission``
    with no approver) under the real gate: an organisation's ask on the folder is
    refused, never a yes; with no rule the read in the project runs."""
    listing = AcpProvider._to_llm_event(await _listing(project, rule=_ORG_ASK if org_ask else None))
    wire = _Wire()
    approved = await _resolve_permission(
        wire,  # type: ignore[arg-type]
        listing,
        ToolApprovalPolicy.HOOK_BASED,
        HookManager(HooksConfig()),
        on_tool_approval=None,
        session_key="cron:folder-round",
    )
    assert approved is (not org_ask)
    assert wire.calls == (["reject"] if org_ask else ["approve"])
