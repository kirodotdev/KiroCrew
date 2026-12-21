"""The prevent-sleep poll keeps the host awake while a shared sub-agent's turn runs.

A person's chat on kiro, codex or kas starts its sub-agents on its own runtime
(``agent.session_sharing``, on by default): such a run keeps its provider on its run
record (``SubagentInfo._shared_provider``), outside ``SessionManager._sessions``, and
its turn goes on in the background after the parent's turn has ended. With
``dashboard.prevent_sleep`` on, ``SessionManager.any_active_turn`` (the poll's turn
signal, ``prevent_sleep._should_prevent_sleep``) must count that turn, as it counts
the turn of a run on a process of its own, which is in the registry.

A real ``SessionManager`` and a real ``SubagentManager`` wired as the gateway wires
them (``set_child_teardown_handler``); the providers are doubles that answer the turn
probe and count how often they are asked. Each poll is one ``_should_prevent_sleep``
call, with no OS backend.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.subagent import SubagentInfo, SubagentManager

pytestmark = pytest.mark.usefixtures("close_subagent_managers")


class _Provider:
    """The turn probe only, counted. Not a ``MagicMock``: an auto attribute is truthy."""

    def __init__(self, active: bool) -> None:
        self.active = active
        self.asked = 0

    def has_active_turn(self) -> bool:
        self.asked += 1
        return self.active


def _wired() -> tuple[SessionManager, SubagentManager]:
    with patch("kiro_crew.session.default_project_dir", return_value="/ws"):
        sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    runs = SubagentManager(sessions=sessions, ctx_builder=MagicMock())
    runs._fire_event = AsyncMock()
    runs._on_done = AsyncMock()
    # The gateway's wiring: the run manager is the parent-end teardown handler.
    sessions.set_child_teardown_handler(runs)
    # The person's chat, whose own turn has ended: it waits for its runs' reports.
    sessions._sessions["dashboard:1"] = SimpleNamespace(provider=_Provider(active=False))
    return sessions, runs


def _run(runs: SubagentManager, run_id: str, provider: object, *, sharing: bool = True):
    info = SubagentInfo(id=run_id, task="build", agent="")
    info._session_sharing = sharing
    info._shared_provider = provider
    runs._agents[info.id] = info
    return info


@pytest.fixture()
def poll(monkeypatch: pytest.MonkeyPatch):
    """One prevent-sleep poll with ``dashboard.prevent_sleep`` on."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import server

    cfg = KiroCrewConfig()
    cfg.dashboard.prevent_sleep = True
    monkeypatch.setattr(live, "snapshot", lambda: cfg)

    async def _poll(sessions: SessionManager) -> bool:
        return await server._should_prevent_sleep(SimpleNamespace(sessions=sessions), 0)

    return _poll


@pytest.mark.asyncio
@pytest.mark.parametrize("turns", [(True,), (False, True)], ids=["one-run", "second-of-two"])
async def test_a_running_shared_sub_agent_keeps_the_host_awake(poll, turns) -> None:
    sessions, runs = _wired()
    children = [_Provider(active=active) for active in turns]
    for i, child in enumerate(children):
        _run(runs, f"agent{i:03d}", child)

    assert await poll(sessions) is True
    # Each run is asked in turn, up to the first whose turn is in flight.
    assert [child.asked for child in children] == [1] * len(children)


@pytest.mark.asyncio
async def test_the_host_is_released_at_the_poll_after_the_last_shared_run_ends(poll) -> None:
    sessions, runs = _wired()
    first, second = _Provider(active=True), _Provider(active=True)
    first_run = _run(runs, "agent-a", first)
    second_run = _run(runs, "agent-b", second)
    assert await poll(sessions) is True

    # The first run ends between two polls; the second still works.
    first.active = False
    first_run.done = True
    assert await poll(sessions) is True

    # The second ends too: its turn is over, and its record is marked done.
    second.active = False
    second_run.done = True
    assert await poll(sessions) is False


@pytest.mark.asyncio
async def test_a_dedicated_run_keeps_it_awake_as_before(poll) -> None:
    # A run on a process of its own is in the registry. A Bot's sub-agents always
    # run there (a member run never shares), so they count as they did.
    sessions, runs = _wired()
    sessions._sessions["subagent:ded"] = SimpleNamespace(provider=_Provider(active=True))
    _run(runs, "ded", None, sharing=False)

    assert await poll(sessions) is True


@pytest.mark.asyncio
async def test_finished_reaped_idle_or_unbound_shared_runs_let_the_host_sleep(poll) -> None:
    sessions, runs = _wired()
    finished, reaped, idle = _Provider(True), _Provider(True), _Provider(False)
    _run(runs, "agent-done", finished).done = True
    _run(runs, "agent-reaped", reaped).reaped = True
    _run(runs, "agent-idle", idle)
    # A sharing run whose provider is not bound yet has no turn to count.
    _run(runs, "unbound", None)

    assert await poll(sessions) is False
    assert (finished.asked, reaped.asked, idle.asked) == (0, 0, 1)


@pytest.mark.asyncio
async def test_a_failed_listing_leaves_the_registry_answer(poll, caplog) -> None:
    sessions, runs = _wired()
    _run(runs, "agent-a", _Provider(active=True))
    with patch.object(SubagentManager, "running_shared_providers", side_effect=RuntimeError):
        with caplog.at_level(logging.DEBUG, logger="kiro_crew.session"):
            assert await poll(sessions) is False
        # A registered turn still keeps the host awake, without the listing.
        sessions._sessions["dashboard:2"] = SimpleNamespace(provider=_Provider(active=True))
        assert await poll(sessions) is True

    failures = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.session" and "shared sub-agent providers" in r.getMessage()
    ]
    assert [r.levelno for r in failures] == [logging.DEBUG]


def test_no_run_manager_wired_reads_the_registry_only() -> None:
    with patch("kiro_crew.session.default_project_dir", return_value="/ws"):
        sessions = SessionManager(KiroCrewConfig(), provider_factory=MagicMock())
    sessions._sessions["dashboard:1"] = SimpleNamespace(provider=_Provider(active=False))
    assert sessions.any_active_turn() is False
    sessions._sessions["dashboard:2"] = SimpleNamespace(provider=_Provider(active=True))
    assert sessions.any_active_turn() is True


def test_the_registry_listing_other_readers_use_is_unchanged() -> None:
    # Turn admission, the shutdown drain and the update census read the registry;
    # only the prevent-sleep signal also asks the shared runs.
    sessions, runs = _wired()
    child = _Provider(active=True)
    _run(runs, "agent-a", child)

    assert child not in sessions.active_providers()
    assert sessions.any_active_turn() is True
