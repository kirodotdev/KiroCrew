"""Tests for the Stop-hook block-decision continuation.

A Stop hook that exits 0 and prints ``{"decision": "block", "reason": ...}`` on
stdout asks the harness to continue the turn with ``reason`` as the next
message. These cover the parse, the suppression guard, and the provenance the
queued entry must carry so the transcript renders it as machine orchestration
rather than user speech.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND, is_synthetic_recovery_item
from kiro_crew.dashboard.state import (
    HOOK_CONTINUATION_RECOVERY_PREFIX,
    HOOK_HALTED_RECOVERY_PREFIX,
    _ChatSlot,
    parse_hook_continuations,
    should_queue_hook_continuation,
)
from kiro_crew.hooks import HOOK_EVENT_STOP, ScriptHookStore
from kiro_crew.shell_quoting import shell_quoted


class TestParseHookContinuations:
    def test_block_decision_yields_its_reason(self) -> None:
        out = parse_hook_continuations(['{"decision": "block", "reason": "keep reading"}'])

        assert out == ["keep reading"]

    def test_firing_order_is_preserved_across_hooks(self) -> None:
        out = parse_hook_continuations(
            [
                '{"decision": "block", "reason": "first"}',
                '{"decision": "block", "reason": "second"}',
            ]
        )

        assert out == ["first", "second"]

    def test_plain_logging_output_is_ignored(self) -> None:
        """An ordinary Stop hook prints diagnostics and must still stop the turn."""
        assert parse_hook_continuations(["checked 3 files, all clean"]) == []

    def test_non_block_decision_is_ignored(self) -> None:
        assert parse_hook_continuations(['{"decision": "approve"}']) == []

    def test_block_without_a_reason_is_ignored(self) -> None:
        """``reason`` IS the continuation, so a block with none has nothing to inject."""
        assert parse_hook_continuations(['{"decision": "block"}']) == []

    def test_blank_reason_is_ignored(self) -> None:
        assert parse_hook_continuations(['{"decision": "block", "reason": "   "}']) == []

    def test_non_object_json_is_ignored(self) -> None:
        assert parse_hook_continuations(["[1, 2, 3]", '"a string"', "42"]) == []

    def test_blocked_marker_from_an_exit_2_hook_is_ignored(self) -> None:
        """``_fire`` mixes ``BLOCKED:...`` denial markers into the same list."""
        assert parse_hook_continuations(["BLOCKED:system:hook store not initialized"]) == []

    def test_deeply_nested_json_does_not_error_the_turn(self) -> None:
        """``json.loads`` raises RecursionError -- a RuntimeError, not a ValueError."""
        assert parse_hook_continuations(
            ["[" * 20000] + ['{"decision": "block", "reason": "ok"}']
        ) == ["ok"]

    def test_a_valid_decision_survives_a_malformed_sibling(self) -> None:
        out = parse_hook_continuations(
            ["not json at all", '{"decision": "block", "reason": "go on"}']
        )

        assert out == ["go on"]


class TestShouldQueueHookContinuation:
    def test_normal_turn_end_allows_a_continuation(self) -> None:
        assert should_queue_hook_continuation(False, user_stopped=False) is True

    def test_user_stop_suppresses_it(self) -> None:
        """A hook must never be able to override the Stop button."""
        assert should_queue_hook_continuation(False, user_stopped=True) is False

    def test_pending_session_reset_suppresses_it(self) -> None:
        assert should_queue_hook_continuation(True, user_stopped=False) is False

    def test_the_gate_takes_one_stop_input(self) -> None:
        # The in-flight stop and the resolved-during-the-turn stop are ONE
        # signal (`user_stopped`, read live at the gate), so a caller cannot
        # pass a stale in-flight read beside a live one.
        import inspect

        params = inspect.signature(should_queue_hook_continuation).parameters
        assert list(params) == ["needs_reset", "user_stopped"]
        assert params["user_stopped"].kind is inspect.Parameter.KEYWORD_ONLY
        assert params["user_stopped"].default is inspect.Parameter.empty

    def test_a_backend_abort_alone_does_not_suppress_it(self) -> None:
        # No wire stop reason is consulted: a backend that aborts a policy-denied
        # turn (codex) reports "cancelled" with no Stop pressed, and the hook's
        # continuation is still owed. The gate has no parameter for the stop
        # reason at all, so this cannot regress by omission.
        import inspect

        assert "stop_reason" not in inspect.signature(should_queue_hook_continuation).parameters
        assert should_queue_hook_continuation(False, user_stopped=False) is True


class TestQueuedContinuationProvenance:
    """The entry must be classifiable BOTH ways: structurally and by content.

    The ``kind`` tag survives queue transformations and drives dequeue routing;
    the content prefix is what remains once the entry is flattened to a string
    for the render and Slack-mirror paths, where the metadata is gone.
    """

    def test_entry_carries_the_synthetic_recovery_kind(self) -> None:
        slot = _ChatSlot("test-slot")

        slot.queue_insert(
            0,
            f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nkeep reading",
            kind=SYNTHETIC_RECOVERY_KIND,
        )

        assert is_synthetic_recovery_item(slot._queue[0])

    def test_entry_content_opens_with_the_marker(self) -> None:
        slot = _ChatSlot("test-slot")

        slot.queue_insert(
            0,
            f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nkeep reading",
            kind=SYNTHETIC_RECOVERY_KIND,
        )

        assert slot._queue[0]["content"].startswith(HOOK_CONTINUATION_RECOVERY_PREFIX)

    def test_marker_does_not_claim_a_recovery(self) -> None:
        """The turn COMPLETED and a hook asked for another; nothing was recovered.

        The constant is named into the ``*_RECOVERY_PREFIX`` family so the
        cross-language drift guard in test_recovery_card_prefixes.py sees it, but
        the VALUE is what reaches the user.
        """
        assert "recovery" not in HOOK_CONTINUATION_RECOVERY_PREFIX.lower()
        assert HOOK_CONTINUATION_RECOVERY_PREFIX.startswith("[")
        assert HOOK_CONTINUATION_RECOVERY_PREFIX.endswith("]")


def _hook_result(stdout: str) -> SimpleNamespace:
    """A hook-store result as ``_fire`` reads it: exit 0 with stdout."""
    return SimpleNamespace(exit_code=0, stdout=stdout, stderr="", hook_name="stop-gate")


def _harness(tmp_path, hook_stdout: str | None):
    """A slot whose turn completes normally, with a Stop hook that prints ``hook_stdout``.

    The stub answers EVERY hook event with the same result rather than keying on
    the Stop event: only the Stop handler parses continuations, so a single
    queued entry also proves no other event path queues one.
    """
    from kiro_crew.dashboard.chat_runner import _run_chat
    from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

    state = _make_state(tmp_path)
    state.sessions.get_or_create = AsyncMock(return_value=(MagicMock(), False, False))
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    state.conversation_log = None

    state._hook_store = MagicMock()
    results = [_hook_result(hook_stdout)] if hook_stdout is not None else []
    state._hook_store.fire = AsyncMock(return_value=results)

    slot = state.get_or_create_slot("stop-hook-slot")
    slot._titled = True
    slot.append("user", "hello", "msg msg-u")

    client = state.sessions.get_or_create.return_value[0]
    client.shutdown = AsyncMock()

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="all done")

    client.stream = _stream
    client.stream_command = _stream
    return state, slot, _run_chat


async def _run_turn(state, slot, run_chat) -> None:
    """Run one turn without letting the dequeue loop dispatch what it queued."""
    with patch(
        "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
        new_callable=AsyncMock,
        return_value=False,
    ):
        await run_chat(state, slot, "do the thing")


class TestRunnerWiring:
    @pytest.mark.asyncio
    async def test_block_decision_queues_the_reason_as_the_next_turn(self, tmp_path) -> None:
        state, slot, run_chat = _harness(
            tmp_path, '{"decision": "block", "reason": "Read the log first."}'
        )

        await _run_turn(state, slot, run_chat)

        assert slot._queue == [
            {
                "id": slot._queue[0]["id"],
                "content": f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nRead the log first.",
                "kind": SYNTHETIC_RECOVERY_KIND,
                "payload": "",
                # Admission stamp: recovery requeues record the containment
                # that held at requeue so the drain can re-validate the retry.
                "meta": slot._queue[0]["meta"],
            }
        ]
        assert is_synthetic_recovery_item(slot._queue[0])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("blocks", [True, False], ids=["hook-continues", "hook-ends"])
    async def test_a_held_marker_waits_for_a_stop_hook_continuation(self, tmp_path, blocks) -> None:
        """A Stop hook that blocks queues the reply that finishes the item, so a held
        section marker must not be released ahead of it. A hook that lets the turn end
        releases it."""
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.session_directive import SECTION_MARKER_ROLE

        stdout = '{"decision": "block", "reason": "Read the log first."}' if blocks else "ok"
        state, slot, run_chat = _harness(tmp_path, stdout)
        slot._deferred_notes.append(
            {
                "content": "— End of section: item-42 —",
                "cls": "",
                "context": None,
                "session": effective_session_key(slot),
                "role": SECTION_MARKER_ROLE,
                "meta": {"label": "item-42"},
            }
        )

        # Read at the dispatch point: the stub declines to start the next turn, so the
        # cycle would then end and flush everything, which no real continuation allows.
        seen: dict[str, object] = {}

        async def _dispatch(_state, s, *a, **k):
            if "drawn" not in seen:
                seen["drawn"] = [m for m in s.messages if m.get("role") == SECTION_MARKER_ROLE]
                seen["held"] = [
                    n for n in s._deferred_notes if n.get("role") == SECTION_MARKER_ROLE
                ]
                seen["queued"] = bool(s._queue)
            return False

        with patch("kiro_crew.dashboard.chat_runner._start_next_queued_turn", new=_dispatch):
            await run_chat(state, slot, "do the thing")

        if blocks:
            assert "drawn" in seen, "fixture: the turn never reached its dispatch point"
            assert seen["queued"], "fixture: the hook continuation was not queued"
            assert not seen["drawn"], "the marker was released ahead of the hook's continuation"
            assert seen["held"], "the marker was lost instead of held"
        else:
            assert any(
                m.get("role") == SECTION_MARKER_ROLE for m in slot.messages
            ), "a turn the hook let end never drew its marker"

    @pytest.mark.asyncio
    async def test_a_held_marker_waits_while_an_earlier_continuation_is_queued(
        self, tmp_path
    ) -> None:
        """Two blocking hooks queue two continuations. The first one runs and queues
        nothing itself, but the second still owes the reply the marker closes."""
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.session_directive import SECTION_MARKER_ROLE

        state, slot, run_chat = _harness(tmp_path, "ok")
        slot.queue_insert(
            0, f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nsecond reason", kind=SYNTHETIC_RECOVERY_KIND
        )
        slot._deferred_notes.append(
            {
                "content": "— End of section: item-42 —",
                "cls": "",
                "context": None,
                "session": effective_session_key(slot),
                "role": SECTION_MARKER_ROLE,
                "meta": {"label": "item-42"},
            }
        )
        seen: dict[str, object] = {}

        async def _dispatch(_state, s, *a, **k):
            if "drawn" not in seen:
                seen["drawn"] = [m for m in s.messages if m.get("role") == SECTION_MARKER_ROLE]
            return False

        with patch("kiro_crew.dashboard.chat_runner._start_next_queued_turn", new=_dispatch):
            await run_chat(state, slot, "first reason")

        assert "drawn" in seen, "fixture: the turn never reached its dispatch point"
        assert not seen["drawn"], "the marker was released ahead of the queued continuation"

    @pytest.mark.asyncio
    async def test_an_ordinary_stop_hook_ends_the_turn(self, tmp_path) -> None:
        """Exit 0 with plain output is the common case and must not continue."""
        state, slot, run_chat = _harness(tmp_path, "checked 3 files, all clean")

        await _run_turn(state, slot, run_chat)

        assert slot._queue == []

    @pytest.mark.asyncio
    async def test_no_hook_output_ends_the_turn(self, tmp_path) -> None:
        state, slot, run_chat = _harness(tmp_path, None)

        await _run_turn(state, slot, run_chat)

        assert slot._queue == []

    @pytest.mark.asyncio
    async def test_a_stop_during_the_hook_fire_suppresses_the_continuation(self, tmp_path) -> None:
        """A user Stop that lands WHILE the Stop hook runs must cancel the
        continuation. The stop handler bumps the stop-request counter, and
        stop_turn() reporting "idle" (no active provider turn during the hook)
        resets _stop_state to idle before the guard reads _stopping — so
        _stopping alone misses it and the counter is the durable signal.
        """
        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "go on"}')
        real_fire = state._hook_store.fire

        async def _fire_with_concurrent_stop(event, *args, **kwargs):
            if event == HOOK_EVENT_STOP:
                # A real stop initiation bumps _stop_generation via the setter's
                # idle->active edge; stop_turn() then reports "idle" and resets
                # _stop_state, but the generation counter never rewinds.
                slot._stop_state = "soft_pending"
                slot._stop_state = "idle"
            return await real_fire(event, *args, **kwargs)

        state._hook_store.fire = _fire_with_concurrent_stop

        await _run_turn(state, slot, run_chat)

        assert slot._queue == []

    @pytest.mark.asyncio
    async def test_a_stop_during_pre_turn_await_suppresses_the_continuation(self, tmp_path) -> None:
        """The generation snapshot must precede the first await in _run_chat."""
        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "go on"}')

        async def _expire_options_then_stop(*args, **kwargs):
            slot._stop_state = "soft_pending"
            slot._stop_state = "idle"

        with patch(
            "kiro_crew.dashboard.chat_runner.expire_slack_options",
            side_effect=_expire_options_then_stop,
        ):
            await _run_turn(state, slot, run_chat)

        assert slot._queue == []

    @pytest.mark.asyncio
    async def test_a_stop_during_turn_body_suppresses_the_continuation(self, tmp_path) -> None:
        """A stop initiated mid-turn (during streaming / completion persistence,
        before the Stop hook fires) must also cancel the continuation. Snapshot-
        ting the stop generation just before the hook _fire misses it — the
        generation must be captured at turn entry.
        """
        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "go on"}')
        from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

        client = state.sessions.get_or_create.return_value[0]

        async def _stream_then_stop(msg):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="all done")
            # A user Stop lands while the turn is still wrapping up; the
            # idle->active edge bumps _stop_generation, then stop_turn()->idle
            # resets _stop_state before the continuation guard runs.
            slot._stop_state = "soft_pending"
            slot._stop_state = "idle"

        client.stream = _stream_then_stop
        client.stream_command = _stream_then_stop

        await _run_turn(state, slot, run_chat)

        assert slot._queue == []


def _sandbox_backend_available() -> bool:
    """Whether this host can actually execute a hook subprocess.

    Hook execution goes through the OS sandbox, and ``wrap_argv`` fails closed
    when no backend exists (a pen-test finding) unless the operator opts into
    ``agent.sandbox_allow_unsandboxed_exec``. A host without user namespaces —
    ``unshare(CLONE_NEWUSER)`` returning EPERM, common on locked-down dev
    machines — therefore returns exit_code -1 for every hook. Skip rather than
    fail there: the assertions below are about the hook's stdout reaching the
    parser, not about sandbox enforcement.
    """
    try:
        from kiro_crew.sandbox import detect_backend

        return detect_backend() not in ("", "none", None)
    except Exception:
        return False


@pytest.mark.skipif(
    not _sandbox_backend_available(),
    reason="no OS sandbox backend on this host; hook subprocesses cannot be spawned",
)
class TestRealHookProcess:
    """The parser against a REAL hook process, not a stubbed store.

    Everything else in this file stubs the hook store: it proves the runner
    queues what the parser returns, given some stdout. These tests close the
    other half — that an executable Stop hook on disk, run as a real subprocess
    by the real ``ScriptHookStore``, produces stdout the parser accepts. The
    seam they share is the exit-0-stdout list, so together they cover the path
    from hook process to queued turn.
    """

    @staticmethod
    def _write_hook(tmp_path: Path, sentinel: Path) -> str:
        """A real Stop hook: block on first run, silent after.

        Silence on the second run is the terminating condition a gate hook
        relies on, so it is exercised here rather than assumed. Invoked through
        ``sys.executable`` so the test holds on Windows too. Each word is quoted for
        the shell the hook runs under: ``sh``, or ``cmd`` on Windows.
        """
        script = tmp_path / "stop_gate.py"
        script.write_text(
            "import json, pathlib, sys\n"
            "json.load(sys.stdin)\n"  # a real hook consumes the event payload
            f"sentinel = pathlib.Path({str(sentinel)!r})\n"
            "if not sentinel.exists():\n"
            "    sentinel.touch()\n"
            '    print(json.dumps({"decision": "block", "reason": "Read the log first."}))\n',
            encoding="utf-8",
        )
        return f"{shell_quoted(sys.executable)} {shell_quoted(script)}"

    @pytest.mark.asyncio
    async def test_a_real_hook_process_yields_a_continuation_then_stops(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        store = ScriptHookStore(tmp_path)
        sentinel = tmp_path / "fired.once"
        store.create(
            {
                "name": "stop-gate",
                "event": HOOK_EVENT_STOP,
                "command": self._write_hook(tmp_path, sentinel),
                "timeout": 30,
            }
        )

        first = await store.fire(HOOK_EVENT_STOP, "the final assistant segment")
        assert [r.exit_code for r in first] == [0]
        # The parser consumes exactly what chat_runner's _fire collects: the
        # stdout of exit-0 hooks.
        assert parse_hook_continuations([r.stdout for r in first if r.exit_code == 0]) == [
            "Read the log first."
        ]
        assert sentinel.exists()

        second = await store.fire(HOOK_EVENT_STOP, "the next final segment")
        assert [r.exit_code for r in second] == [0]
        assert parse_hook_continuations([r.stdout for r in second if r.exit_code == 0]) == []

    @pytest.mark.asyncio
    async def test_a_real_hook_that_only_logs_yields_no_continuation(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        store = ScriptHookStore(tmp_path)
        script = tmp_path / "noisy.py"
        script.write_text(
            "import json, sys\njson.load(sys.stdin)\nprint('gate: tests passed, allowing stop')\n",
            encoding="utf-8",
        )
        store.create(
            {
                "name": "noisy-gate",
                "event": HOOK_EVENT_STOP,
                "command": f"{shell_quoted(sys.executable)} {shell_quoted(script)}",
                "timeout": 30,
            }
        )

        results = await store.fire(HOOK_EVENT_STOP, "done")
        assert [r.exit_code for r in results] == [0]
        assert results[0].stdout.strip() == "gate: tests passed, allowing stop"
        assert parse_hook_continuations([r.stdout for r in results]) == []


class TestStopHookContinuationCount:
    """The Stop stdin payload reports how deep an unbroken hook-continuation run is.

    Kiro's Stop contract defines no cap, while the harness supplies a configurable
    backstop for faulty always-block hooks. ``hook_continuation_count`` is the number
    of consecutive hook continuations
    that produced the turn that just ended (0 for a normal turn); the hook may use
    it however it likes — self-limit, diagnose, or surface to the model.
    ``stop_hook_active`` is the derived convenience boolean (``count > 0``). The
    contract defines neither field, so both are additive advisory signals, not
    conformance requirements.
    """

    @staticmethod
    async def _fire_capturing_event(tmp_path, event: str, **fire_kwargs) -> dict:
        """Fire one hook for ``event`` and return the stdin payload it was given.

        ``run_script_hook`` is patched so no subprocess runs (host-independent):
        it records the event dict ``fire()`` built and returns a benign result.
        """
        store = ScriptHookStore(tmp_path)
        store.create({"name": "probe", "event": event, "command": "true", "timeout": 30})
        seen: dict = {}

        async def _capture(hook, context, hook_event):
            seen.clear()
            seen.update(hook_event)
            return SimpleNamespace(
                exit_code=0, stdout="", stderr="", hook_name=hook.name, duration_ms=0
            )

        with patch("kiro_crew.hooks.run_script_hook", side_effect=_capture):
            await store.fire(event, "the final assistant segment", **fire_kwargs)
        return seen

    @pytest.mark.asyncio
    async def test_stop_payload_reports_the_iteration_count(self, tmp_path) -> None:
        seen = await self._fire_capturing_event(
            tmp_path, HOOK_EVENT_STOP, hook_continuation_count=2
        )

        assert seen["hook_continuation_count"] == 2
        assert seen["stop_hook_active"] is True

    @pytest.mark.asyncio
    async def test_stop_payload_zero_count_is_inactive(self, tmp_path) -> None:
        """A first, human-initiated turn ending is iteration 0."""
        seen = await self._fire_capturing_event(tmp_path, HOOK_EVENT_STOP)

        assert seen["hook_continuation_count"] == 0
        assert seen["stop_hook_active"] is False

    @pytest.mark.asyncio
    async def test_non_stop_events_carry_no_continuation_fields(self, tmp_path) -> None:
        """The fields are meaningful only for Stop; other events must not gain them."""
        from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT

        seen = await self._fire_capturing_event(tmp_path, HOOK_EVENT_USER_PROMPT_SUBMIT)

        assert "hook_continuation_count" not in seen
        assert "stop_hook_active" not in seen

    @staticmethod
    def _stop_counts(state) -> list:
        """The hook_continuation_count each Stop fire was given, in order."""
        return [
            c.kwargs.get("hook_continuation_count")
            for c in state._hook_store.fire.call_args_list
            if c.args and c.args[0] == HOOK_EVENT_STOP
        ]

    @pytest.mark.asyncio
    async def test_count_increments_across_consecutive_continuations(self, tmp_path) -> None:
        """A human turn is 0; each consecutive hook continuation is one deeper."""
        state, slot, run_chat = _harness(tmp_path, "checked 3 files, all clean")
        cont = f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nkeep going"

        with patch(
            "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
            new_callable=AsyncMock,
            return_value=False,
        ):
            await run_chat(state, slot, "an ordinary user turn")
            await run_chat(state, slot, cont, _synthetic_payload=True)
            await run_chat(state, slot, cont, _synthetic_payload=True)

        assert self._stop_counts(state) == [0, 1, 2]

    @pytest.mark.asyncio
    async def test_count_resets_after_a_non_continuation_turn(self, tmp_path) -> None:
        """A real user turn breaks the run, so the next depth starts from 0 again."""
        state, slot, run_chat = _harness(tmp_path, "checked 3 files, all clean")
        cont = f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nkeep going"

        with patch(
            "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
            new_callable=AsyncMock,
            return_value=False,
        ):
            await run_chat(state, slot, cont, _synthetic_payload=True)
            await run_chat(state, slot, "a fresh user message")

        assert self._stop_counts(state) == [1, 0]

    @pytest.mark.asyncio
    async def test_a_user_typed_marker_is_not_counted_as_a_continuation(self, tmp_path) -> None:
        """A user whose message literally starts with the marker is ordinary
        user speech (``_synthetic_payload`` False), not a runner-injected
        continuation: it must not inflate the depth the Stop hook is told, or a
        spoofed message would drive a gate hook's self-limit.
        """
        state, slot, run_chat = _harness(tmp_path, "checked, all clean")
        spoof = f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nI typed this line myself"

        with patch(
            "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
            new_callable=AsyncMock,
            return_value=False,
        ):
            await run_chat(state, slot, spoof)  # _synthetic_payload defaults False

        assert self._stop_counts(state) == [0]


class TestStopHookNudgeCap:
    """`max_stop_hook_nudges` bounds an unattended Stop-hook loop.

    The depth is how many consecutive hook continuations produced the turn that
    just ended. When it reaches the cap, the next block decision is refused: no
    turn is dispatched and a halt card is surfaced instead. 0 = uncapped (the
    deliberate opt-in for genuinely unbounded tasks).
    """

    CONT = f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\ngo on"

    @staticmethod
    def _capped_load(cap: int):
        """A KiroCrewConfig.load replacement pinning the cap, fresh per call.

        ``dataclasses.replace`` returns a new object each time, so no config
        cache is mutated across tests.
        """
        import dataclasses

        from kiro_crew.config.loader import KiroCrewConfig

        base = KiroCrewConfig.load()

        def _load():
            return dataclasses.replace(
                base, agent=dataclasses.replace(base.agent, max_stop_hook_nudges=cap)
            )

        return _load

    async def _run_blocking_turn(self, tmp_path, cap: int, start_depth: int):
        """One turn whose Stop hook blocks, at ``start_depth`` under ``cap``."""
        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "go on"}')
        slot._hook_continuation_depth = start_depth
        with (
            patch(
                "kiro_crew.dashboard.chat_runner.KiroCrewConfig.load",
                side_effect=self._capped_load(cap),
            ),
            patch(
                "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            await run_chat(state, slot, self.CONT, _synthetic_payload=True)
        return slot

    def _halt_rows(self, slot) -> list:
        return [m for m in slot.messages if m["content"].startswith(HOOK_HALTED_RECOVERY_PREFIX)]

    @pytest.mark.asyncio
    async def test_below_cap_queues_the_continuation(self, tmp_path) -> None:
        slot = await self._run_blocking_turn(tmp_path, cap=5, start_depth=0)  # depth -> 1

        assert len(slot._queue) == 1
        assert is_synthetic_recovery_item(slot._queue[0])
        assert self._halt_rows(slot) == []

    @pytest.mark.asyncio
    async def test_stop_during_cap_load_suppresses_the_continuation(self, tmp_path) -> None:
        """The off-thread config load must not reopen a checked Stop boundary."""
        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "go on"}')
        capped_load = self._capped_load(5)

        def _load_then_stop():
            slot._stop_state = "soft_pending"
            slot._stop_state = "idle"
            return capped_load()

        with (
            patch(
                "kiro_crew.dashboard.chat_runner.KiroCrewConfig.load",
                side_effect=_load_then_stop,
            ),
            patch(
                "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            await run_chat(state, slot, self.CONT, _synthetic_payload=True)

        assert slot._queue == []
        assert self._halt_rows(slot) == []

    @pytest.mark.asyncio
    async def test_at_cap_halts_and_cards_the_depth(self, tmp_path) -> None:
        slot = await self._run_blocking_turn(tmp_path, cap=2, start_depth=1)  # depth -> 2 == cap

        assert slot._queue == []
        halts = self._halt_rows(slot)
        assert len(halts) == 1
        assert halts[0]["cls"] == "msg msg-inject"
        assert "#2" in halts[0]["content"].splitlines()[0]

    @pytest.mark.asyncio
    async def test_uncapped_never_halts(self, tmp_path) -> None:
        slot = await self._run_blocking_turn(tmp_path, cap=0, start_depth=500)  # depth -> 501

        assert len(slot._queue) == 1
        assert self._halt_rows(slot) == []

    @pytest.mark.asyncio
    async def test_multiple_block_reasons_do_not_exceed_the_cap(self, tmp_path) -> None:
        """One Stop event can carry several block reasons; queueing them all
        would overrun the cap. With room for one, exactly one queues and the
        overflow surfaces a halt card.
        """
        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "first"}')
        state._hook_store.fire = AsyncMock(
            return_value=[
                _hook_result('{"decision": "block", "reason": "first"}'),
                _hook_result('{"decision": "block", "reason": "second"}'),
            ]
        )
        slot._hook_continuation_depth = 0  # + CONT increment -> depth 1; cap 2 -> room 1
        with (
            patch(
                "kiro_crew.dashboard.chat_runner.KiroCrewConfig.load",
                side_effect=self._capped_load(2),
            ),
            patch(
                "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            await run_chat(state, slot, self.CONT, _synthetic_payload=True)

        assert len(slot._queue) == 1
        assert len(self._halt_rows(slot)) == 1

    @pytest.mark.asyncio
    async def test_pending_queued_continuations_count_against_the_cap(self, tmp_path) -> None:
        """The cap bounds the whole in-flight run, so continuations already
        queued from an earlier multi-reason event must be subtracted from the
        budget. Otherwise each event recomputes room from depth alone (which
        only counts turns that have RUN) and the run overshoots the cap.
        """
        from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

        state, slot, run_chat = _harness(tmp_path, '{"decision": "block", "reason": "a"}')
        state._hook_store.fire = AsyncMock(
            return_value=[
                _hook_result('{"decision": "block", "reason": "a"}'),
                _hook_result('{"decision": "block", "reason": "b"}'),
                _hook_result('{"decision": "block", "reason": "c"}'),
            ]
        )
        # Two continuations already queued from an earlier event: they will run
        # and add depth 2. With cap 3 and this turn at depth 1, there is no room
        # for any of the three new reasons.
        for _ in range(2):
            slot.queue_insert(
                0,
                f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\npending",
                kind=SYNTHETIC_RECOVERY_KIND,
            )
        slot._hook_continuation_depth = 0  # + CONT increment -> depth 1
        with (
            patch(
                "kiro_crew.dashboard.chat_runner.KiroCrewConfig.load",
                side_effect=self._capped_load(3),
            ),
            patch(
                "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            await run_chat(state, slot, self.CONT, _synthetic_payload=True)

        # room = cap(3) - depth(1) - pending(2) = 0: only the two pre-existing
        # entries remain, and the dropped reasons surface a halt card.
        assert len(slot._queue) == 2
        assert len(self._halt_rows(slot)) == 1

    @pytest.mark.asyncio
    async def test_user_marker_in_queue_does_not_count_against_the_cap(self, tmp_path) -> None:
        """Only machine-authored continuation entries consume the cap budget."""
        state, slot, run_chat = _harness(
            tmp_path, '{"decision": "block", "reason": "new continuation"}'
        )
        user_marker = f"{HOOK_CONTINUATION_RECOVERY_PREFIX}\nuser-authored text"
        slot.queue_insert(0, user_marker)
        slot._hook_continuation_depth = 0  # + CONT increment -> depth 1

        with (
            patch(
                "kiro_crew.dashboard.chat_runner.KiroCrewConfig.load",
                side_effect=self._capped_load(2),
            ),
            patch(
                "kiro_crew.dashboard.chat_runner._start_next_queued_turn",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            await run_chat(state, slot, self.CONT, _synthetic_payload=True)

        assert len(slot._queue) == 2
        assert slot._queue[1]["content"] == user_marker
        assert not is_synthetic_recovery_item(slot._queue[1])
        assert self._halt_rows(slot) == []
