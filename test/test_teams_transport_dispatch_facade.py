"""A patch through ``kiro_crew.teams.transport_dispatch`` reaches the code in its owners.

The waiting line and the ``/yolo`` and ``/dashboard`` handlers live in sibling modules.
Each holds its own binding of a name it imports, so a patch on the dispatcher's path
reaches them only through the mirror (:mod:`kiro_crew._facade_mirror`).
"""

from __future__ import annotations

import sys

import pytest
from test_teams_commands_dispatch import _Client, _dispatcher, _inbound

from kiro_crew import _facade_mirror
from kiro_crew.teams import transport_dispatch


@pytest.mark.asyncio
async def test_a_patched_grant_helper_answers_yolo(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _grant(arg: str, **_kw: object) -> str:
        return f"patched {arg}"

    monkeypatch.setattr(transport_dispatch, "run_yolo_command", _grant)
    client = _Client()
    await _dispatcher(client).handle_message(_inbound("/yolo on"))
    assert client.sent == ["patched on"]


@pytest.mark.asyncio
async def test_a_patched_ttl_helper_answers_dashboard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport_dispatch, "format_ttl", lambda _secs: "a patched while")
    client = _Client()
    await _dispatcher(client).handle_message(_inbound("/dashboard"))
    assert "(valid a patched while)" in client.sent[0]


def test_a_patch_of_every_shared_name_reaches_every_holder() -> None:
    index = vars(transport_dispatch)[_facade_mirror.INDEX_ATTRIBUTE]
    assert {"run_yolo_command", "sel", "format_ttl", "_MAX_WAITING"} <= set(index.holders)
    missed = []
    for name, holders in index.holders.items():
        owners = [sys.modules[holder] for holder in holders]
        before = [vars(owner)[name] for owner in owners]
        with pytest.MonkeyPatch.context() as patch:
            fake = object()
            patch.setattr(transport_dispatch, name, fake)
            seen = [getattr(transport_dispatch, name), *(vars(owner)[name] for owner in owners)]
            missed += [name for value in seen if value is not fake]
        missed += [name for owner, was in zip(owners, before) if vars(owner)[name] is not was]
    assert missed == []


def test_the_family_logs_under_the_dispatchers_name() -> None:
    commands = sys.modules["kiro_crew.teams.transport_dispatch_commands"]
    assert commands.logger is transport_dispatch.logger
    assert transport_dispatch.logger.name == "kiro_crew.teams.transport_dispatch"
