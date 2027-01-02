"""A background-agent turn on the KAS process its chat is on (``person_background_turns``).

Which turns go there (the background agent, a tool-less spec, a private V2 member
store), and that the turn's session is destroyed and its spend recorded once, with a
failed teardown or a failed record kept from the caller.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_interaction_request_ids import _StubTelemetry, _TurnClient, _TurnSessions

from kiro_crew import fabric_person_background_turns as pbt
from kiro_crew import memory_stores
from kiro_crew.acp.types import TurnUsage
from kiro_crew.agent_sdk import agent_specs
from kiro_crew.agent_sdk import person_background as person_background_mod
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers import usage as usage_handlers
from kiro_crew.llm_helpers import _TURN_BILLED_ATTR, background_turn
from kiro_crew.platform import build_default_context
from kiro_crew.platform.context import reset_context, set_context
from kiro_crew.session import BACKGROUND_AGENT
from kiro_crew.start_priority import StartPriority

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's path


def _verdict(monkeypatch: pytest.MonkeyPatch, answer: bool | None) -> list[tuple[Any, Any]]:
    asked: list[tuple[Any, Any]] = []

    def verdict(agent: str, backend: str | None = None) -> bool | None:
        asked.append((agent, backend))
        return answer

    monkeypatch.setattr(agent_specs, "authored_spec_toolless_verdict", verdict)
    return asked


async def _for_turn(**kw: Any) -> Any:
    args: dict[str, Any] = {
        "agent": None,
        "memory_store": "",
        "spawn_backend": "kas",
        "sessions": "cfg",
        "open_person": AsyncMock(return_value="person"),
    }
    args.update(kw)
    return await pbt.person_background_for_turn("dashboard:chat-1", **args)


@pytest.mark.asyncio
async def test_no_owner_or_another_agent_keeps_the_shared_session(monkeypatch) -> None:
    asked = _verdict(monkeypatch, True)
    opener = AsyncMock(return_value="person")
    assert (
        await pbt.person_background_for_turn(
            "",
            agent=None,
            memory_store="",
            spawn_backend=None,
            sessions=None,
            open_person=opener,
        )
        is None
    )
    assert await _for_turn(agent="someone-else", open_person=opener) is None
    opener.assert_not_awaited()
    assert asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [False, None])
async def test_a_spec_not_read_tool_less_keeps_the_shared_session(monkeypatch, answer) -> None:
    asked = _verdict(monkeypatch, answer)
    opener = AsyncMock(return_value="person")
    assert await _for_turn(open_person=opener) is None
    opener.assert_not_awaited()
    assert asked == [(BACKGROUND_AGENT, "kas")]


@pytest.mark.asyncio
@pytest.mark.parametrize(("agent", "model"), [(BACKGROUND_AGENT, "background-model"), (None, None)])
async def test_a_tool_less_background_agent_opens_the_owners_person_session(
    monkeypatch, agent, model
) -> None:
    """A caller that names the agent gets the model main's own start names for it."""
    _verdict(monkeypatch, True)
    monkeypatch.setattr(pbt, "background_session_model", lambda: "background-model")
    opener = AsyncMock(return_value="person")
    assert await _for_turn(agent=agent, open_person=opener) == "person"
    opener.assert_awaited_once_with(
        "dashboard:chat-1", StartPriority.BACKGROUND, "kas", "cfg", model
    )


@pytest.mark.asyncio
async def test_a_member_store_must_be_private_v2(monkeypatch) -> None:
    _verdict(monkeypatch, True)
    required: list[str] = []
    monkeypatch.setattr(memory_stores, "require_memory_store", required.append)
    monkeypatch.setattr(memory_stores, "memory_store_version", lambda store: 1)
    opener = AsyncMock(return_value="person")
    with pytest.raises(ValueError, match="private V2 memory"):
        await _for_turn(memory_store="team", open_person=opener)
    assert required == ["team"]
    opener.assert_not_awaited()
    monkeypatch.setattr(memory_stores, "memory_store_version", lambda store: 2)
    assert await _for_turn(memory_store="team", open_person=opener) == "person"


class _Provider:
    def __init__(self, handle: Any, runtime: Any, agent: str) -> None:
        self.handle, self.runtime, self.agent = handle, runtime, agent
        self.served_model = " model-x "


def _turn_deps(monkeypatch: pytest.MonkeyPatch, usage: Any, billed: bool) -> AsyncMock:
    monkeypatch.setattr(person_background_mod, "AcpSessionProvider", _Provider)
    # Names the llm_helpers family shares: patched through its facade, which reaches
    # every owner that binds them (test_facade_mirror_guards).
    monkeypatch.setattr(pbt, "_billing_stats", lambda client: "before")
    monkeypatch.setattr(pbt, "provider_last_turn_usage", lambda client, since: usage)
    monkeypatch.setattr(pbt, "usage_has_billing", lambda u: billed)
    monkeypatch.setattr(pbt, "_provider_label", lambda client: "kas")
    persist = AsyncMock()
    monkeypatch.setattr(usage_handlers, "persist_token_record_async", persist)
    return persist


async def _run_turn(person: Any, record: Any) -> Any:
    async with pbt.person_background_turn(
        person,
        "sessions",
        task="consolidation",
        agent=None,
        crew_log_owner="owner",
        crew_log_kind="memory_consolidation",
        crew_log_session_key="dashboard:chat-1",
        usage_key="usage-key",
        record_crew_log=record,
    ) as client:
        return client


def _person(destroy: AsyncMock) -> SimpleNamespace:
    return SimpleNamespace(handle="handle", runtime="runtime", destroy=destroy)


@pytest.mark.asyncio
async def test_a_billed_turn_is_destroyed_and_recorded_once(monkeypatch) -> None:
    usage = {"credits": 1}
    persist = _turn_deps(monkeypatch, usage, billed=True)
    record = MagicMock()
    destroy = AsyncMock()
    client = await _run_turn(_person(destroy), record)
    assert (client.handle, client.runtime, client.agent) == ("handle", "runtime", BACKGROUND_AGENT)
    destroy.assert_awaited_once()
    record.assert_called_once()
    args, kwargs = record.call_args
    assert args == ("owner", "memory_consolidation", usage)
    assert kwargs["model"] == "model-x" and kwargs["provider"] == "kas"
    assert kwargs["sessions"] == "sessions"
    assert kwargs["crew_log_session_key"] == "dashboard:chat-1"
    assert isinstance(kwargs["elapsed_ms"], int) and kwargs["elapsed_ms"] >= 0
    persist.assert_awaited_once()
    p_args, p_kwargs = persist.call_args
    assert p_args == ("usage-key", "", usage, "kas")
    assert p_kwargs["surface"] == "bg:consolidation"
    assert p_kwargs["agent"] == BACKGROUND_AGENT
    assert p_kwargs["model_source"] is client


@pytest.mark.asyncio
async def test_an_unbilled_turn_records_nothing(monkeypatch) -> None:
    persist = _turn_deps(monkeypatch, None, billed=False)
    record = MagicMock()
    destroy = AsyncMock()
    await _run_turn(_person(destroy), record)
    destroy.assert_awaited_once()
    record.assert_not_called()
    persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_teardown_still_records_and_raises_nothing(monkeypatch) -> None:
    persist = _turn_deps(monkeypatch, {"credits": 1}, billed=True)
    record = MagicMock()
    destroy = AsyncMock(side_effect=RuntimeError("teardown failed"))
    await _run_turn(_person(destroy), record)
    destroy.assert_awaited_once()
    record.assert_called_once()
    persist.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_record_raises_nothing(monkeypatch) -> None:
    persist = _turn_deps(monkeypatch, {"credits": 1}, billed=True)
    record = MagicMock(side_effect=RuntimeError("crew log unwritable"))
    destroy = AsyncMock()
    await _run_turn(_person(destroy), record)
    destroy.assert_awaited_once()
    record.assert_called_once()
    persist.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("billed", "fails", "events"),
    [(True, False, 1), (False, False, 0), (True, True, 0)],
    ids=["billed", "unbilled", "failed"],
)
async def test_a_completed_billed_turn_reports_one_interaction_event(
    monkeypatch, billed, fails, events
) -> None:
    usage = {"credits": 1} if billed else None
    _turn_deps(monkeypatch, usage, billed=billed)
    seen: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        pbt, "record_interaction_event", lambda *a, **k: seen.append((*a, k.get("usage")))
    )
    person = _person(AsyncMock())
    if fails:
        with pytest.raises(RuntimeError):
            async with pbt.person_background_turn(
                person,
                "sessions",
                task="consolidation",
                agent=None,
                crew_log_owner="owner",
                crew_log_kind="memory_consolidation",
                crew_log_session_key="dashboard:chat-1",
                usage_key="usage-key",
                record_crew_log=MagicMock(),
            ):
                raise RuntimeError("the turn failed")
    else:
        client = await _run_turn(person, MagicMock())
        # The usage the turn accounted, as main's ``background_turn`` passes it.
        assert seen == [(client, "usage-key", "background", usage)] * events
    assert len(seen) == events


@pytest.fixture
def telemetry():
    stub = _StubTelemetry()
    set_context(dataclasses.replace(build_default_context(KiroCrewConfig()), telemetry=stub))
    yield stub
    reset_context()


def _retried(client: _TurnClient) -> None:
    """Three attempts of one turn: the live stats hold the last attempt only, and the
    turn's total (what ``stream_and_collect`` publishes) holds all three."""
    client.begin_turn(("bg-3",))
    total = TurnUsage(credits=6.0, request_ids=("bg-1", "bg-2", "bg-3"))
    setattr(client, _TURN_BILLED_ATTR, (client.last_prompt_stats, total))


def _no_effort() -> SimpleNamespace:
    return SimpleNamespace(resolve_session_effort=lambda _agent: None)


@pytest.mark.asyncio
async def test_a_retried_turn_reports_every_attempts_request_ids(monkeypatch, telemetry) -> None:
    """The consuming read takes the turn's total, so the event is handed that usage;
    re-read, the event would see only the last attempt's live stats."""
    client = _TurnClient()
    monkeypatch.setattr(person_background_mod, "AcpSessionProvider", lambda *a, **k: client)
    monkeypatch.setattr(usage_handlers, "persist_token_record_async", AsyncMock())
    async with pbt.person_background_turn(
        _person(AsyncMock()),
        SimpleNamespace(_cfg=_no_effort()),
        task="consolidation",
        agent=None,
        crew_log_owner="owner",
        crew_log_kind="memory_consolidation",
        crew_log_session_key="dashboard:chat-1",
        usage_key="usage-key",
        record_crew_log=MagicMock(),
    ) as turn_client:
        _retried(turn_client)

    (event,) = telemetry.interactions()
    assert event["request_ids"] == ["bg-1", "bg-2", "bg-3"]
    assert event["credits"] == 6.0


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
async def test_a_chats_retried_background_turn_reports_every_attempts_request_ids(
    monkeypatch, telemetry
) -> None:
    """``background_turn`` for one chat, on the process that chat is on, reports the
    event main's shared-session turn reports."""
    client = _TurnClient()
    monkeypatch.setattr(person_background_mod, "AcpSessionProvider", lambda *a, **k: client)
    monkeypatch.setattr(usage_handlers, "persist_token_record_async", AsyncMock())
    person = _person(AsyncMock())
    monkeypatch.setattr(pbt, "person_background_for_turn", AsyncMock(return_value=person))
    sessions = _TurnSessions(client)
    sessions._cfg = _no_effort()  # type: ignore[attr-defined]
    async with background_turn(
        sessions, task="consolidation", crew_log_session_key="dashboard:chat-1"
    ) as turn_client:
        _retried(turn_client)

    person.destroy.assert_awaited_once()
    (event,) = telemetry.interactions()
    assert event["request_ids"] == ["bg-1", "bg-2", "bg-3"]
    assert event["credits"] == 6.0


class _CutHandle:
    """A handle whose turn the caller's timeout cut: closing it adds the bill."""

    def __init__(self, cancel: bool = False) -> None:
        self.billed = False
        self._cancel = cancel

    async def close_abandoned_turn(self) -> None:
        self.billed = True
        if self._cancel:
            raise asyncio.CancelledError


class _WrappingProvider(_Provider):
    """As ``AcpSessionProvider``: the handle sits on ``_handle``, where the close is found."""

    def __init__(self, handle: Any, runtime: Any, agent: str) -> None:
        super().__init__(handle, runtime, agent)
        self._handle = handle


def _cut_deps(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    persist = _turn_deps(monkeypatch, None, billed=False)
    monkeypatch.setattr(person_background_mod, "AcpSessionProvider", _WrappingProvider)
    # The bill is there only once the cut turn was closed.
    monkeypatch.setattr(
        pbt,
        "provider_last_turn_usage",
        lambda client, since: {"credits": 1} if client._handle.billed else None,
    )
    monkeypatch.setattr(pbt, "usage_has_billing", lambda u: u is not None)
    return persist


@pytest.mark.asyncio
async def test_a_cut_turn_is_closed_before_its_bill_is_read(monkeypatch) -> None:
    persist = _cut_deps(monkeypatch)
    record = MagicMock()
    destroy = AsyncMock()
    person = SimpleNamespace(handle=_CutHandle(), runtime="runtime", destroy=destroy)
    await _run_turn(person, record)
    destroy.assert_awaited_once()
    record.assert_called_once()
    assert record.call_args.args[2] == {"credits": 1}
    persist.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_cancel_during_the_close_is_raised_after_destroy_and_accounting(
    monkeypatch,
) -> None:
    persist = _cut_deps(monkeypatch)
    record = MagicMock()
    destroy = AsyncMock()
    person = SimpleNamespace(handle=_CutHandle(cancel=True), runtime="runtime", destroy=destroy)
    with pytest.raises(asyncio.CancelledError):
        await _run_turn(person, record)
    destroy.assert_awaited_once()
    record.assert_called_once()
    persist.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_close_that_raises_still_destroys_the_session_and_raises(monkeypatch) -> None:
    """As main's ``sessions.release`` in a ``finally``: the lease goes back on every exit."""
    _cut_deps(monkeypatch)
    monkeypatch.setattr(pbt, "_close_cut_turn", AsyncMock(side_effect=RuntimeError("holder walk")))
    destroy = AsyncMock()
    person = SimpleNamespace(handle=_CutHandle(), runtime="runtime", destroy=destroy)
    with pytest.raises(RuntimeError, match="holder walk"):
        await _run_turn(person, MagicMock())
    destroy.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_cancel_during_the_destroy_still_records_the_billed_turn(monkeypatch) -> None:
    persist = _cut_deps(monkeypatch)
    record = MagicMock()
    destroy = AsyncMock(side_effect=asyncio.CancelledError)
    person = SimpleNamespace(handle=_CutHandle(), runtime="runtime", destroy=destroy)
    with pytest.raises(asyncio.CancelledError):
        await _run_turn(person, record)
    destroy.assert_awaited_once()
    record.assert_called_once()
    persist.assert_awaited_once()


class _EffortHandle:
    """A session that records each effort write, as a KAS session answers it."""

    _model = "m"

    def __init__(self) -> None:
        self.writes: list[tuple[str, str]] = []
        self.config_options: list[dict[str, Any]] = [{"id": "effortLevel", "currentValue": ""}]

    def supports_config_option(self, config_id: str) -> bool:
        return config_id == "effortLevel"

    def get_valid_effort_levels(self) -> list[str]:
        return ["low", "medium", "high"]

    async def set_config_option(self, config_id: str, value: str) -> None:
        self.writes.append((config_id, value))


def _manager(background: str) -> SimpleNamespace:
    """A session manager whose config gives the chat ``high`` and the background role *background*."""
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agent.reasoning_effort = "high"
    cfg.agent.role_efforts = {"background": background} if background else {}
    return SimpleNamespace(_cfg=cfg)


def _broken_manager() -> SimpleNamespace:
    cfg = SimpleNamespace(resolve_session_effort=MagicMock(side_effect=OSError("unreadable")))
    return SimpleNamespace(_cfg=cfg)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sessions", "writes"),
    [
        (lambda: _manager("low"), [("effortLevel", "low")]),
        (lambda: _manager(""), []),
        (_broken_manager, []),
    ],
    ids=["stored_not_the_chat_s", "not_stored", "unreadable"],
)
async def test_a_person_background_turn_runs_at_the_background_role_s_effort(
    monkeypatch, sessions, writes
) -> None:
    """As main's background provider starts it (``resolve_session_effort`` on the
    manager's config), never at the chat's effort; nothing resolved sends nothing."""
    _turn_deps(monkeypatch, None, billed=False)
    handle, destroy = _EffortHandle(), AsyncMock()
    person = SimpleNamespace(handle=handle, runtime="runtime", destroy=destroy)
    async with pbt.person_background_turn(
        person,
        sessions(),
        task="consolidation",
        agent=None,
        crew_log_owner="owner",
        crew_log_kind="memory_consolidation",
        crew_log_session_key="dashboard:chat-1",
        usage_key="usage-key",
        record_crew_log=MagicMock(),
    ) as client:
        assert client.handle is handle and handle.writes == writes
    destroy.assert_awaited_once()


class _CancelledEffortHandle(_EffortHandle):
    """A session whose effort write is cancelled, as a caller's timeout cuts it."""

    async def set_config_option(self, config_id: str, value: str) -> None:
        await super().set_config_option(config_id, value)
        raise asyncio.CancelledError


@pytest.mark.asyncio
async def test_a_cancel_during_the_effort_write_still_destroys_the_session(monkeypatch) -> None:
    """The effort write runs inside the turn's ``try``: a cancel there is raised to the
    caller after the session is destroyed, so its lease goes back."""
    _turn_deps(monkeypatch, None, billed=False)
    handle = _CancelledEffortHandle()
    leases: list[str] = []
    destroy = AsyncMock(side_effect=lambda: leases.append("given back"))
    person = SimpleNamespace(handle=handle, runtime="runtime", destroy=destroy)
    with pytest.raises(asyncio.CancelledError):
        async with pbt.person_background_turn(
            person,
            _manager("low"),
            task="consolidation",
            agent=None,
            crew_log_owner="owner",
            crew_log_kind="memory_consolidation",
            crew_log_session_key="dashboard:chat-1",
            usage_key="usage-key",
            record_crew_log=MagicMock(),
        ):
            raise AssertionError("the turn ran past a cancelled effort write")
    assert handle.writes == [("effortLevel", "low")]
    destroy.assert_awaited_once()
    assert leases == ["given back"]


@pytest.mark.asyncio
async def test_a_cancel_during_the_close_and_the_destroy_still_records_the_bill_first(
    monkeypatch,
) -> None:
    """The close and then the destroy are both cancelled: the billed turn's crew log
    and usage row are written once, before the destroy, and the destroy's cancel is
    raised to the caller."""
    persist = _cut_deps(monkeypatch)
    order: list[str] = []
    record = MagicMock(side_effect=lambda *a, **k: order.append("record"))
    persist.side_effect = lambda *a, **k: order.append("persist")

    async def destroy() -> None:
        order.append("destroy")
        raise asyncio.CancelledError

    person = SimpleNamespace(
        handle=_CutHandle(cancel=True), runtime="runtime", destroy=AsyncMock(side_effect=destroy)
    )
    with pytest.raises(asyncio.CancelledError):
        await _run_turn(person, record)
    assert order == ["record", "persist", "destroy"]
    person.destroy.assert_awaited_once()
    record.assert_called_once()
    persist.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError("the turn failed"), asyncio.CancelledError()],
    ids=["raised", "cancelled"],
)
async def test_a_body_that_raises_or_is_cancelled_still_destroys_the_session(
    monkeypatch, failure
) -> None:
    """As main's ``sessions.release`` in a ``finally``: a turn that did not complete
    still destroys its session, so its lease goes back, and the failure reaches the caller."""
    _turn_deps(monkeypatch, None, billed=False)
    leases: list[str] = []
    destroy = AsyncMock(side_effect=lambda: leases.append("given back"))
    with pytest.raises(type(failure)):
        async with pbt.person_background_turn(
            _person(destroy),
            "sessions",
            task="consolidation",
            agent=None,
            crew_log_owner="owner",
            crew_log_kind="memory_consolidation",
            crew_log_session_key="dashboard:chat-1",
            usage_key="usage-key",
            record_crew_log=MagicMock(),
        ):
            raise failure
    destroy.assert_awaited_once()
    assert leases == ["given back"]


@pytest.mark.asyncio
async def test_the_turn_is_marked_as_one_nobody_waits_on(monkeypatch) -> None:
    """As main's ``background_turn``: its turns get no ``slow_first_visible``."""
    from kiro_crew.tracing import turn_anomalies
    from kiro_crew.tracing.turns import _current_task

    _turn_deps(monkeypatch, None, billed=False)
    async with pbt.person_background_turn(
        _person(AsyncMock()),
        "sessions",
        task="consolidation",
        agent=None,
        crew_log_owner="owner",
        crew_log_kind="memory_consolidation",
        crew_log_session_key="dashboard:chat-1",
        usage_key="usage-key",
        record_crew_log=MagicMock(),
    ):
        assert turn_anomalies._NOBODY_WAITS.get() is _current_task()
    assert turn_anomalies._NOBODY_WAITS.get() is None
