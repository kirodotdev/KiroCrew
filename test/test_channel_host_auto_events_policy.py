"""Event polling under the ``mcp_servers`` policy, which judges a server by what it runs.

The shim starts its own copy of a kit server, so the entry it starts is the one judged,
also when only the Bot's kit holds it (``channel_host/auto_boot.py``).
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import kiro_crew.sel as sel_module
from kiro_crew import mcp_server_policy
from kiro_crew.channel_host import auto_boot, auto_detect, deliver, shim
from kiro_crew.config import KiroCrewConfig
from kiro_crew.platform import governance, reset_context, set_context
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.profile import PROFILE_STANDALONE

LOCAL = {"command": "npx", "args": ["-y", "gh-events@1.2.3"]}
REMOTE = {"url": "https://mcp.example.com/mcp"}
ONLY_REMOTE = {"mcp_servers": {"mode": "allow", "allow": ["https://mcp.example.com/*"]}}


@pytest.fixture
def policy():
    def put(scopes: dict[str, Any]) -> None:
        ceiling = governance.parse_policy({"version": 1, "boot": {}, **scopes})
        ctx = build_default_context(KiroCrewConfig(), profile=PROFILE_STANDALONE)
        set_context(dataclasses.replace(ctx, governance=ceiling))

    yield put
    reset_context()


@pytest.fixture
def kit_only(monkeypatch):
    """No config file names the server: only the Bot's kit does."""
    monkeypatch.setattr(mcp_server_policy, "_entry_behind", lambda server, agent: None)


def test_a_server_is_judged_by_what_the_file_runs(monkeypatch, policy) -> None:
    entries = {"gh": LOCAL, "own": REMOTE}
    monkeypatch.setattr(
        mcp_server_policy, "_entry_behind", lambda name, agent: (name, entries[name])
    )
    rows: list[dict[str, Any]] = []
    log = SimpleNamespace(log_governance_decision=lambda **kw: rows.append(kw))
    monkeypatch.setattr(sel_module, "sel", lambda: log)
    policy(ONLY_REMOTE)
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "own") is True
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh") is False
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh", audit=True) is False
    refused = [row for row in rows if row["scope"] == "mcp_servers"]
    assert [(row["session_key"], row["tool_name"], row["outcome"]) for row in refused] == [
        ("dashboard:bot", "auto_events_shim", "denied")
    ]


@pytest.fixture
def supervisor(monkeypatch, tmp_path: Path):
    """One Bot whose kit holds ``gh``; ``probed`` is every entry a probe would start."""
    probed: list[dict[str, Any]] = []

    class Shim:
        def __init__(self, *args: Any, **_kw: Any) -> None:
            self.deliver = args[6]

        async def run(self) -> None:
            await asyncio.Event().wait()

    async def probe(name: str, entry: dict[str, Any], **_kw: Any) -> auto_detect.ServerEvents:
        probed.append(entry)
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    quiet = auto_detect.HarnessEvents(False, "")
    monkeypatch.setattr(shim, "SpecEventsShim", Shim)
    monkeypatch.setattr(auto_detect, "session_harness_events", lambda state, key: quiet)
    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    monkeypatch.setattr(auto_boot, "_work_dir", lambda key, project="": str(tmp_path))
    kit = {"gh": dict(LOCAL)}
    monkeypatch.setattr(auto_boot, "kit_servers", lambda *_a: {k: dict(v) for k, v in kit.items()})
    slot = SimpleNamespace(key="bot", agent="", agent_kind="", project="")
    orch = SimpleNamespace(dashboard_state=SimpleNamespace(_slots={"bot": slot}))
    subs = {"gh": [{"name": "github.changed", "arguments": {}}]}
    sup = auto_boot.AutoEvents(orch, subs, ["dashboard:bot"], tmp_path)
    return SimpleNamespace(sup=sup, probed=probed, kit=kit)


@pytest.mark.asyncio
async def test_a_kit_server_the_policy_refuses_is_never_started(policy, kit_only, supervisor):
    policy(ONLY_REMOTE)
    await supervisor.sup.reconcile()
    assert supervisor.probed == [] and supervisor.sup.tasks == {}
    supervisor.kit["gh"] = dict(REMOTE)
    await supervisor.sup.reconcile()
    assert supervisor.probed == [REMOTE] and len(supervisor.sup.tasks) == 1
    await _stop(supervisor.sup)


@pytest.mark.asyncio
async def test_a_later_policy_stops_the_kit_server_that_runs(
    monkeypatch, policy, kit_only, supervisor
):
    """Its event is refused at once, and the next pass stops the shim before it reads the
    kit again: what runs is judged, not what the kit holds by then."""
    policy({})
    await supervisor.sup.reconcile()
    (task,) = supervisor.sup.tasks.values()
    woke: list[str] = []

    async def wake(get_state: Any, key: str, text: str, **_kw: Any) -> bool:
        woke.append(text)
        return True

    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    sub = auto_boot.Subscription("github.changed", {})
    take = supervisor.sup._shim("dashboard:bot", "gh", dict(LOCAL), sub).deliver
    event = {"eventId": "1", "name": "github.changed", "data": {}}
    assert await take(event) is True and len(woke) == 1
    policy(ONLY_REMOTE)
    assert await take(event) is False and len(woke) == 1

    def unread(*_a: Any) -> dict[str, Any]:
        assert supervisor.sup.tasks == {}
        return {}

    monkeypatch.setattr(auto_boot, "kit_servers", unread)
    await supervisor.sup.reconcile()
    assert task.cancelled() and supervisor.sup.tasks == {}


@pytest.mark.asyncio
async def test_an_entry_is_held_only_while_a_shim_runs_from_it(
    monkeypatch, policy, kit_only, supervisor
):
    """It carries the server's command and environment, and there is one per open thread."""
    policy({})
    sup = supervisor.sup
    silent = AsyncMock(return_value=auto_detect.ServerEvents(True, (), ""))
    with monkeypatch.context() as patched:
        patched.setattr(auto_detect, "probe_server_events", silent)
        await sup.reconcile()
    assert silent.await_count == 1 and sup.tasks == {} and sup._entries == {}
    await sup.reconcile()
    assert len(sup.tasks) == 1 and sup._entries == {("dashboard:bot", "gh"): LOCAL}
    sup.orch.dashboard_state._slots.clear()
    await sup.reconcile()
    assert sup.tasks == {} and sup._entries == {}


async def _stop(sup: Any) -> None:
    for task in sup.tasks.values():
        task.cancel()
    await asyncio.gather(*sup.tasks.values(), return_exceptions=True)
