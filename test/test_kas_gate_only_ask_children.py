"""Crew's own shell ask for a gate-only limit leaves a native child's granted call answered.

The session agent grants the shell, denies ``make clean`` and asks about ``sudo *``,
so its entry gets Crew's unscoped shell ``ask`` (``kas_gate_only_asks``). KAS then
names that ask as the matched rule on every command, the helper's and a person's
agent's included. Their parent's grants answer such a command as they answer the
parent's own, as before the ask, unless an authored unscoped ask is among the rules
KAS judged it by. The requests are the ones a real engine sent
(``kas_engine_child_helpers``), with the consent KAS writes under that ask.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from kas_engine_child_helpers import (
    _DIRECT_HELPER,
    _DIRECT_OWN,
    _RECORDED,
    _agents_dir,
    _batch,
    _default_spec,
    _handle,
    _own,
    _own_request,
    _replay,
    _setting,
    _sid,
    _verdict,
    _write,
)

from kiro_crew.hooks import TOOL_AUTO_APPROVE

agents_dir = pytest.fixture(_agents_dir)
setting = pytest.fixture(_setting)

_CREW_ASK = {"capability": "shell", "effect": "ask"}
_SUDO_ASK = {"capability": "shell", "match": ["sudo *"], "effect": "ask"}


def _limited_parent() -> dict[str, Any]:
    return _default_spec(
        toolsSettings={"shell": {"deniedCommands": ["make clean"]}},
        permissions={"rules": [_SUDO_ASK]},
    )


def _under_crews_ask(label: str, scope: str = "agent") -> dict[str, Any]:
    request = copy.deepcopy(_RECORDED[label]["request"])
    consent = request["_meta"]["kiro"]["consent"]
    consent.update(askType="explicit", matchedRule=dict(_CREW_ASK), scope=scope)
    return request


async def _session(agents_dir, setting, tmp_path, label: str, own: dict[str, Any] | None = None):
    _write(agents_dir, _limited_parent())
    _write(agents_dir, own or _own("own-model"))
    setting("on")
    batch = await _batch()
    return _handle(batch, tmp_path, sid=_sid(label))


@pytest.mark.asyncio
@pytest.mark.parametrize("label", [_DIRECT_HELPER, _DIRECT_OWN])
async def test_a_native_childs_granted_command_stays_answered(agents_dir, setting, tmp_path, label):
    handle = await _session(agents_dir, setting, tmp_path, label)
    child = _replay(handle, label, _under_crews_ask(label))
    assert child.native_child_call
    assert _verdict(child) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


@pytest.mark.asyncio
async def test_an_own_agents_authored_unscoped_ask_keeps_its_prompt(agents_dir, setting, tmp_path):
    own = _own("own-model", permissions={"rules": [dict(_CREW_ASK)]})
    handle = await _session(agents_dir, setting, tmp_path, _DIRECT_OWN, own)
    child = _replay(handle, _DIRECT_OWN, _under_crews_ask(_DIRECT_OWN))
    assert _verdict(child)[0] != TOOL_AUTO_APPROVE


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["user", "organization"])
async def test_a_users_or_organisations_unscoped_ask_keeps_its_prompt(
    agents_dir, setting, tmp_path, scope
):
    """KAS names the user's rule file ``scope: user`` (live, kiro-cli 3.12.1) and an
    organisation's rule by its own scope; only the agent entry's ask is Crew's."""
    handle = await _session(agents_dir, setting, tmp_path, _DIRECT_HELPER)
    child = _replay(handle, _DIRECT_HELPER, _under_crews_ask(_DIRECT_HELPER, scope))
    assert _verdict(child)[0] != TOOL_AUTO_APPROVE
    own = _own_request(handle, _DIRECT_HELPER)
    assert _verdict(own)[0] == TOOL_AUTO_APPROVE


@pytest.mark.asyncio
async def test_a_childs_denied_commands_kas_holds_add_no_ask(agents_dir, setting, tmp_path):
    """The parent asks only about ``sudo *``; the child's own ``deniedCommands`` travel
    as KAS deny rules, so no entry records a gate-only shell limit and none gets
    Crew's shell ask: the child's granted command stays answered as before."""
    from kiro_crew.acp._dispatch import attach_kas_custom_agents

    _write(agents_dir, _default_spec(permissions={"rules": [_SUDO_ASK]}))
    _write(
        agents_dir,
        _own("own-model", toolsSettings={"shell": {"deniedCommands": ["mkdir .*"]}}),
    )
    setting("on")
    batch = await _batch()
    params: dict[str, Any] = {}
    attach_kas_custom_agents(params, list(batch))
    for wire in params["_meta"]["kiro"]["customAgents"]:
        assert _CREW_ASK not in ((wire.get("permissions") or {}).get("rules") or [])
    handle = _handle(batch, tmp_path, sid=_sid(_DIRECT_OWN))
    child = _replay(handle, _DIRECT_OWN)
    assert child.native_child_call
    assert _verdict(child) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
