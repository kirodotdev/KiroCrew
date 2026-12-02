"""A refused start of the shared consolidation session waits once for the whole process.

The cause of such a refusal is host-wide, so the passes waiting behind it do not each
start a background session to learn the same thing. Each session still records its
own environment backoff. Shared helpers are in ``history_consolidation_retry_helpers.py``.
"""

import asyncio
import contextlib
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from history_consolidation_retry_helpers import KEY, _FakeRequest, _make_consolidator, _seed_log

from kiro_crew import history as history_mod
from kiro_crew import history_consolidation
from kiro_crew import history_consolidation_pass as consolidation_pass
from kiro_crew.history import _CONSOLIDATION_BACKOFF_BASE_SECS
from kiro_crew.history_consolidation_span import _ConsolidationReplyUnusable

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


def _refusing(calls: list[str]):
    @contextlib.asynccontextmanager
    async def _turn(_sessions, **kw):
        calls.append(kw.get("memory_store", ""))
        await asyncio.sleep(0)  # a real start awaits, so queued passes overlap it
        raise RuntimeError("kirocrew-lite spec mounts a tool; closing the session")
        yield  # pragma: no cover - never reached

    return _turn


#: Lost-run ceiling for one wait: far above what the fakes take, below pytest-timeout.
_DRAIN_CEILING_SECS = 30.0


async def _refused_call(c, **kw) -> None:
    with pytest.raises(history_mod._ConsolidationNotDispatched):
        await asyncio.wait_for(c._call_llm("p", **kw), _DRAIN_CEILING_SECS)


def _starting_during_a_refusal(c, until: float):
    """A start that succeeds while a concurrent refused start begins the wait."""

    @contextlib.asynccontextmanager
    async def _turn(_sessions, **_kw):
        c._shared_session_wait_until = until
        yield object()

    return _turn


async def _drain(c) -> None:
    for _ in range(200):
        if not c._tasks and not c._counting:
            return
        await asyncio.wait_for(
            asyncio.gather(*list(c._tasks), return_exceptions=True), _DRAIN_CEILING_SECS
        )
        await asyncio.sleep(0)
    raise AssertionError(f"drain never emptied: tasks={c._tasks} counting={list(c._counting)}")


async def _answered(c, reply: dict | None, **kw) -> None:
    """Run one turn answered with *reply*; ``None`` stands for unparsable text."""

    async def _stream(_client, _prompt, *, on_chunk, **_kw):
        on_chunk("not json")
        return reply

    with patch.object(consolidation_pass, "_facade_stream_and_collect_json", _stream):
        if reply is None:
            with pytest.raises(_ConsolidationReplyUnusable):
                await asyncio.wait_for(c._call_llm("p", **kw), _DRAIN_CEILING_SECS)
        else:
            assert await asyncio.wait_for(c._call_llm("p", **kw), _DRAIN_CEILING_SECS) == reply


class TestOneRefusalWaitsForTheProcess:
    @pytest.mark.asyncio
    async def test_queued_and_later_passes_do_not_start_the_session(self, tmp_path):
        c = _make_consolidator(_seed_log(tmp_path), sessions=object())
        calls: list[str] = []
        before = time.monotonic()
        with patch.object(history_consolidation, "background_turn", _refusing(calls)):
            await asyncio.wait_for(
                asyncio.gather(*(_refused_call(c, session_key=f"k{i}") for i in range(8))),
                _DRAIN_CEILING_SECS,
            )
            await _refused_call(c, session_key="later")
            await _refused_call(c)  # skill detection and the judges wait too
        after = time.monotonic()
        assert calls == [""]
        # Bounds on the deadline itself, computed with the same float addition the
        # refusal uses, so a clock that does not advance between reads still holds.
        base = _CONSOLIDATION_BACKOFF_BASE_SECS
        assert before + base <= c._shared_session_wait_until <= after + base

    @pytest.mark.asyncio
    async def test_the_session_is_tried_again_once_the_window_ends(self, tmp_path):
        c = _make_consolidator(_seed_log(tmp_path), sessions=object())
        calls: list[str] = []
        with patch.object(history_consolidation, "background_turn", _refusing(calls)):
            await _refused_call(c, session_key="a")
            c._shared_session_wait_until = time.monotonic() - 1
            await _refused_call(c, session_key="b")
        assert calls == ["", ""]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reply", [{"history_entry": "x"}, None], ids=["parsed", "unusable"])
    @pytest.mark.parametrize("member", [False, True], ids=["shared", "member"])
    async def test_only_a_turn_on_the_shared_session_ends_the_wait(self, tmp_path, reply, member):
        c = _make_consolidator(_seed_log(tmp_path), sessions=object())
        until = time.monotonic() + _CONSOLIDATION_BACKOFF_BASE_SECS
        kw = {"memory_store": "member-a"} if member else {}
        with patch.object(
            history_consolidation, "background_turn", _starting_during_a_refusal(c, until)
        ):
            await _answered(c, reply, session_key="a", **kw)
        assert c._shared_session_wait_until == (until if member else 0.0)

    @pytest.mark.asyncio
    async def test_a_member_pass_neither_starts_nor_waits_on_it(self, tmp_path):
        c = _make_consolidator(_seed_log(tmp_path), sessions=object())
        calls: list[str] = []
        with patch.object(history_consolidation, "background_turn", _refusing(calls)):
            await _refused_call(c, memory_store="member-a", session_key="a")
            assert c._shared_session_wait_until == 0.0
            await _refused_call(c, session_key="b")
            await _refused_call(c, memory_store="member-a", session_key="c")
        assert calls == ["member-a", "", "member-a"]


class TestTheIdleSweep:
    @pytest.mark.asyncio
    async def test_waiting_sessions_cost_one_start_and_keep_their_own_backoff(self, tmp_path):
        log = history_mod.ConversationLog(base_dir=tmp_path / "sessions")
        log.init()
        keys = [f"dashboard:chat-{i}" for i in range(12)]
        with history_mod.allow_on_loop_persist():
            for key in keys:
                for j in range(3):
                    log.append(key, "user", f"m{j}")
        c = _make_consolidator(log, sessions=object())
        c._activity_seeded = True
        for key in keys:
            c._last_activity[key] = time.time() - 3600
        calls: list[str] = []
        with patch.object(history_consolidation, "background_turn", _refusing(calls)):
            for _ in range(6):
                c.check_idle_sessions()
                await _drain(c)
        assert calls == [""]
        failures = [log.get_metadata(k).get("consolidation_env_failures") for k in keys]
        assert failures == [1] * len(keys)


class TestSummarizeNow:
    @pytest.mark.asyncio
    async def test_a_press_ends_the_wait(self, tmp_path):
        from kiro_crew.dashboard.handlers.memory import api_memory_consolidate

        log = _seed_log(tmp_path)
        c = _make_consolidator(log)
        c._shared_session_wait_until = time.monotonic() + _CONSOLIDATION_BACKOFF_BASE_SECS
        state = MagicMock()
        state.consolidator = c
        state.conversation_log = log
        state._restricted_keys = set()
        state._slots = {}
        with patch.object(c, "_consolidate", new_callable=AsyncMock):
            resp = await api_memory_consolidate(_FakeRequest(state, {"key": KEY}))  # type: ignore[arg-type]
            assert resp.status == 200
            await _drain(c)
        assert c._shared_session_wait_until == 0.0
