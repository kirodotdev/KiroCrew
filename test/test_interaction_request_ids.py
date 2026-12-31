"""The KAS backend request ids of a turn reach its ``interaction`` telemetry event.

KAS ends every turn with a ``session_info_update`` whose ``_meta.kiro.kind`` is
``turn_completion``; next to the credit summaries it lists ``requestIds``, the
backend's id for each model request whose response opened during the turn (the
turn's own and its native sub-agents'). An edition telemetry provider that keeps
one row per backend request needs those ids, so the per-turn stats keep them, a
turn's attempts union them, and ``record_interaction_event`` adds them, with the
turn's credits, to the event. A backend that sends no ids (kiro-cli, Claude)
keeps the event it had: ``session_key``, ``surface`` and ``model`` only.

The frames come from recorded live captures under ``test/fixtures``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.timed_out_continuation import _add_usage
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    MAX_TURN_REQUEST_IDS,
    AcpPromptStats,
    JsonRpcMessage,
    TurnUsage,
)
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.llm_helpers import (
    _TURN_BILLED_ATTR,
    _sum_usage,
    background_turn,
    provider_last_turn_usage,
    record_interaction_event,
    run_bg_oneliner,
)
from kiro_crew.platform import build_default_context
from kiro_crew.platform.context import reset_context, set_context

_FIXTURES = Path(__file__).parent / "fixtures"
_USAGE_TARGET = "kiro_crew.dashboard.handlers.usage.persist_token_record_async"


class _StubTelemetry:
    """Recording TelemetryProvider stub."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def record_event(self, event_type: str, data: dict) -> None:
        self.events.append((event_type, data))

    def frontend_rum_config(self):
        return None

    def interactions(self) -> list[dict]:
        return [data for (etype, data) in self.events if etype == "interaction"]


async def _noop_persist(*_args, **_kwargs) -> None:
    return None


@pytest.fixture
def telemetry(monkeypatch: pytest.MonkeyPatch):
    stub = _StubTelemetry()
    ctx = dataclasses.replace(build_default_context(KiroCrewConfig()), telemetry=stub)
    set_context(ctx)
    # The usage row is not under test; keep it off the data home.
    monkeypatch.setattr(_USAGE_TARGET, _noop_persist)
    yield stub
    reset_context()


def _handle(backend: str) -> AcpSessionHandle:
    """A handle over a fake runtime pinned to *backend*."""
    rt = MagicMock()
    rt.acp_backend = backend
    rt.pid = None
    rt.is_alive = MagicMock(return_value=True)
    rt.send_notification = AsyncMock()
    return AcpSessionHandle("sA", asyncio.Queue(), rt)


def _update(handle: AcpSessionHandle, update: dict) -> list:
    return handle._handle_update(JsonRpcMessage(method="session/update", params={"update": update}))


def _capture_updates(rel: str) -> list[dict]:
    """Every ``session/update`` payload of the capture *rel*, in order."""
    out = []
    for line in (_FIXTURES / rel).read_text(encoding="utf-8").splitlines():
        msg = json.loads(line)
        # The acp_frames captures keep whole JSON-RPC lines; the native
        # sub-agent captures keep only each session/update's params.
        params = msg.get("params")
        if isinstance(params, dict) and isinstance(params.get("update"), dict):
            out.append(params["update"])
    return out


def _completion(rel: str) -> dict:
    """The one ``turn_completion`` frame of the capture *rel*."""
    (frame,) = [
        u
        for u in _capture_updates(rel)
        if u.get("sessionUpdate") == "session_info_update"
        and u["_meta"]["kiro"].get("kind") == "turn_completion"
    ]
    return frame


def _stats_after(rel: str, backend: str = ACP_BACKEND_KAS) -> AcpPromptStats:
    handle = _handle(backend)
    for update in _capture_updates(rel):
        _update(handle, update)
    return handle.last_prompt_stats


def _provider(stats: object, model: str = "kas-model") -> SimpleNamespace:
    return SimpleNamespace(last_prompt_stats=stats, model=model)


# ── the frame reaches the per-turn stats ─────────────────────────────────


@pytest.mark.parametrize(
    "rel",
    [
        "acp_frames/kas/turn-usage-live.jsonl",
        "acp_frames/kas/auto-compaction-live.jsonl",
        "kas_native_subagents/two-helpers-turn.jsonl",
        "kas_native_subagents/dispatch-agent-not-found.jsonl",
    ],
)
def test_a_recorded_turn_completion_lands_its_request_ids_on_the_turn(rel):
    expected = tuple(_completion(rel)["_meta"]["kiro"]["requestIds"])

    stats = _stats_after(rel)

    assert expected and stats.request_ids == expected
    assert stats.to_turn_usage().request_ids == expected


def test_a_replayed_turn_completion_does_not_repeat_its_ids():
    handle = _handle(ACP_BACKEND_KAS)
    frame = _completion("kas_native_subagents/two-helpers-turn.jsonl")

    _update(handle, frame)
    _update(handle, frame)

    assert handle.last_prompt_stats.request_ids == tuple(frame["_meta"]["kiro"]["requestIds"])


def _frame(request_ids: object) -> dict:
    return {
        "sessionUpdate": "session_info_update",
        "_meta": {"kiro": {"kind": "turn_completion", "requestIds": request_ids}},
    }


def test_malformed_request_ids_are_dropped_and_the_rest_kept():
    handle = _handle(ACP_BACKEND_KAS)

    _update(
        handle,
        _frame(["ok-1", 7, "", None, "x" * 129, "has space", "ok-1", "line\nbreak", "ok-2"]),
    )

    assert handle.last_prompt_stats.request_ids == ("ok-1", "ok-2")
    # Six entries are left out; the repeated "ok-1" is a repeat, not a drop.
    assert handle.last_prompt_stats.request_ids_dropped == 6


def test_request_ids_that_are_not_a_list_leave_the_turn_as_it_was():
    handle = _handle(ACP_BACKEND_KAS)
    _update(handle, _frame(["first"]))

    for bad in ("first", {"id": "x"}, 3, None):
        _update(handle, _frame(bad))

    assert handle.last_prompt_stats.request_ids == ("first",)


def test_a_turn_keeps_at_most_the_cap_of_request_ids():
    handle = _handle(ACP_BACKEND_KAS)

    _update(handle, _frame([f"id-{n}" for n in range(MAX_TURN_REQUEST_IDS + 10)]))

    assert len(handle.last_prompt_stats.request_ids) == MAX_TURN_REQUEST_IDS
    assert handle.last_prompt_stats.request_ids_dropped == 10
    assert handle.last_prompt_stats.to_turn_usage().request_ids_dropped == 10


def test_the_next_turn_starts_with_no_request_ids():
    stats = _stats_after("acp_frames/kas/turn-usage-live.jsonl")

    assert stats.request_ids
    assert stats.carry_over().request_ids == ()


def test_a_kiro_cli_session_never_gets_request_ids():
    handle = _handle(ACP_BACKEND_KIRO)

    _update(handle, _completion("acp_frames/kas/turn-usage-live.jsonl"))

    assert handle.last_prompt_stats.request_ids == ()


# ── attempts of one turn union their ids ─────────────────────────────────


def test_a_retried_turn_carries_the_ids_of_every_attempt_once():
    first = TurnUsage(credits=0.5, request_ids=("a", "b"))
    retry = TurnUsage(credits=0.25, request_ids=("b", "c"))

    total = _sum_usage(first, retry)

    assert total.request_ids == ("a", "b", "c")
    assert total.credits == 0.75


def test_the_timed_out_continuation_unions_ids_like_the_stream_does():
    total = _add_usage(TurnUsage(request_ids=("a",)), TurnUsage(request_ids=("a", "b")))

    assert total is not None and total.request_ids == ("a", "b")


def test_a_union_never_grows_past_the_cap():
    left = TurnUsage(request_ids=tuple(f"l-{n}" for n in range(MAX_TURN_REQUEST_IDS)))

    total = _sum_usage(left, TurnUsage(request_ids=("r-1",)))

    assert len(total.request_ids) == MAX_TURN_REQUEST_IDS
    assert "r-1" not in total.request_ids
    assert total.request_ids_dropped == 1


def test_ids_each_attempt_dropped_are_still_counted_after_the_union():
    first = TurnUsage(request_ids=("a",), request_ids_dropped=2)
    retry = TurnUsage(request_ids=("b",), request_ids_dropped=3)

    assert _sum_usage(first, retry).request_ids_dropped == 5
    total = _add_usage(first, retry)
    assert total is not None and total.request_ids_dropped == 5


# ── the interaction event ────────────────────────────────────────────────


def test_the_event_carries_the_turns_request_ids_and_credits(telemetry):
    rel = "acp_frames/kas/turn-usage-live.jsonl"
    stats = _stats_after(rel)

    record_interaction_event(_provider(stats), "dash:1", "dashboard")

    kiro = _completion(rel)["_meta"]["kiro"]
    assert telemetry.interactions() == [
        {
            "session_key": "dash:1",
            "surface": "dashboard",
            "model": "kas-model",
            "request_ids": kiro["requestIds"],
            "credits": kiro["promptTurnSummaries"][0]["usage"],
        }
    ]


def test_the_event_reads_the_sum_of_every_attempt_without_consuming_it(telemetry):
    stats = AcpPromptStats(credits=0.25, request_ids=("c",))
    provider = _provider(stats)
    total = TurnUsage(credits=0.75, request_ids=("a", "b", "c"))
    setattr(provider, _TURN_BILLED_ATTR, (stats, total))

    record_interaction_event(provider, "slack:1", "slack")

    (event,) = telemetry.interactions()
    assert event["request_ids"] == ["a", "b", "c"]
    assert event["credits"] == 0.75
    # The usage row that bills the turn still finds the whole total.
    assert provider_last_turn_usage(provider) == total


def test_usage_the_caller_already_read_wins_over_the_live_stats(telemetry):
    provider = _provider(AcpPromptStats(request_ids=("last-only",)))
    usage = TurnUsage(credits=1.5, request_ids=("first", "last-only"))

    record_interaction_event(provider, "k", "background", usage=usage)

    (event,) = telemetry.interactions()
    assert event["request_ids"] == ["first", "last-only"]
    assert event["credits"] == 1.5


def test_a_cut_list_says_how_many_ids_it_left_out(telemetry):
    handle = _handle(ACP_BACKEND_KAS)
    _update(handle, _frame([f"id-{n}" for n in range(MAX_TURN_REQUEST_IDS + 3)]))

    record_interaction_event(_provider(handle.last_prompt_stats), "k", "dashboard")

    (event,) = telemetry.interactions()
    assert len(event["request_ids"]) == MAX_TURN_REQUEST_IDS
    assert event["request_ids_dropped"] == 3


def test_a_frame_whose_ids_were_all_malformed_still_reports_the_drop(telemetry):
    handle = _handle(ACP_BACKEND_KAS)
    _update(handle, _frame(["bad id", 5]))

    record_interaction_event(_provider(handle.last_prompt_stats), "k", "dashboard")

    (event,) = telemetry.interactions()
    assert event["request_ids"] == []
    assert event["request_ids_dropped"] == 2


@pytest.mark.parametrize(
    "stats",
    [
        # kiro-cli: credits from its metadata frames, no request ids.
        AcpPromptStats(credits=2.0, metered_calls=2),
        # Claude: tokens and cost, no credits and no request ids.
        AcpPromptStats(input_tokens=10, output_tokens=5, cost_usd=0.01),
        # A KAS turn whose completion frame listed no id.
        AcpPromptStats(credits=0.1),
    ],
)
def test_a_turn_with_no_request_ids_keeps_the_old_event(telemetry, stats):
    record_interaction_event(_provider(stats, model="m"), "k", "dashboard")

    assert telemetry.interactions() == [{"session_key": "k", "surface": "dashboard", "model": "m"}]


def test_a_provider_with_no_stats_keeps_the_old_event(telemetry):
    record_interaction_event(SimpleNamespace(model="m"), "k", "cron")

    assert telemetry.interactions() == [{"session_key": "k", "surface": "cron", "model": "m"}]


# ── the background channels pass the usage they accounted ───────────────


class _TurnClient:
    """The shared background session; ``begin_turn`` installs fresh stats."""

    def __init__(self) -> None:
        self.last_prompt_stats = AcpPromptStats(credits=1.0, request_ids=("old",))
        self.served_model = "lite-model"
        self.model = "lite-model"

    def begin_turn(self, request_ids: tuple[str, ...]) -> None:
        self.last_prompt_stats = AcpPromptStats(credits=2.0, request_ids=request_ids)


class _TurnSessions:
    def __init__(self, client: _TurnClient) -> None:
        self._client = client

    async def get_or_create(self, key: str, **_kwargs):
        return self._client, False, False

    def release(self, key: str) -> None:
        return None

    async def recycle_background(self, **_kwargs) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
async def test_a_background_turn_reports_its_request_ids(telemetry):
    async with background_turn(_TurnSessions(_TurnClient()), task="consolidation") as client:
        client.begin_turn(("bg-1", "bg-2"))

    (event,) = telemetry.interactions()
    assert event["surface"] == "background"
    assert event["request_ids"] == ["bg-1", "bg-2"]
    assert event["credits"] == 2.0


class _OnelinerSession:
    def __init__(self) -> None:
        self.served_model = ""
        self.model = ""
        self.last_prompt_stats = AcpPromptStats()

    async def set_model(self, model: str) -> None:
        self.model = model
        self.served_model = model

    async def prompt(self, _prompt, *, allow_image: bool = True):
        self.last_prompt_stats = AcpPromptStats(credits=0.25, request_ids=("one-1",))
        yield SimpleNamespace(kind=EVENT_TEXT_CHUNK, text="A title")
        yield SimpleNamespace(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def reject_tool(self, request_id, **_kwargs) -> None:
        return None

    async def destroy(self) -> None:
        return None


class _OnelinerSessions:
    def __init__(self, session: _OnelinerSession) -> None:
        self._session = session

    async def get_bg_session(self, start_priority=None):
        return self._session


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
async def test_a_background_one_liner_reports_its_request_ids(telemetry):
    await run_bg_oneliner(_OnelinerSessions(_OnelinerSession()), "p", model="cheap-model")

    (event,) = telemetry.interactions()
    assert event["request_ids"] == ["one-1"]
    assert event["credits"] == 0.25
