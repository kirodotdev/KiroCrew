"""Dashboard chat: transient stream failures in ``_run_chat`` — retry budget, auth, connection drops."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from test_dashboard_chat import TestRunChatTransientRetry as _TransientSuite


class TestRunChatTransientRetryStreamFailure:
    """TestRunChatTransientRetry: pre- and post-token failures, the retry budget, connection drops."""

    _TRANSIENT = _TransientSuite._TRANSIENT
    _AUTH = _TransientSuite._AUTH
    _make_state = staticmethod(_TransientSuite._make_state)
    _wire_sessions = staticmethod(_TransientSuite._wire_sessions)
    _client = staticmethod(_TransientSuite._client)
    _drain_bg = staticmethod(_TransientSuite._drain_bg)
    _err_texts = _TransientSuite._err_texts
    _assistant_texts = _TransientSuite._assistant_texts

    @pytest.mark.asyncio
    async def test_transient_pre_token_retries_then_recovers_no_reset(self, tmp_path, monkeypatch):
        """A transient 5xx before any token streams is retried on the SAME live
        session (no reset); the second attempt succeeds."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise AcpError(self._TRANSIENT)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True  # skip background auto-title

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == 2  # initial transient failure + one retry
        # Recovered: the response is persisted, no ❌ error surfaced.
        assert any("ok-result" in t for t in self._assistant_texts(slot))
        assert not any(t.startswith("Error:") for t in self._err_texts(slot))
        # The transient branch fired (status surfaced) ...
        assert any("Connection unstable" in t for t in self._err_texts(slot))
        # ... and the notice is TAGGED, which is the only thing telling the UI a
        # recovery is pending; without it a stale pill re-runs the queued choice.
        from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND

        _hiccups = [
            m
            for m in slot.messages
            if m.get("role") == "error" and "Connection unstable" in m.get("content", "")
        ]
        assert _hiccups, "no hiccup row to inspect"
        assert all((m.get("meta") or {}).get("kind") == TRANSIENT_RETRY_KIND for m in _hiccups)
        # Negative control: a TERMINAL error row must NOT carry the tag, or the
        # discriminator would classify every failure as a pending retry.
        slot.append("error", "❌ terminal for the control", "msg msg-err")
        assert (slot.messages[-1].get("meta") or {}).get("kind") != TRANSIENT_RETRY_KIND
        # ... and the live session was NOT reset.
        state.sessions.reset.assert_not_awaited()
        # Budget reset to 0 after the successful turn.
        assert slot._transient_5xx_retries == 0

    @staticmethod
    def _recording_hook_store():
        """A hook store that records every fire's event, prompt and keywords."""
        fires: list[tuple[str, str, dict]] = []

        class _Store:
            async def fire(self, event, context="", **kw):
                fires.append((event, context, kw))
                return []

        return _Store(), fires

    @staticmethod
    def _prompt_marks(fires) -> list[tuple[str, bool]]:
        """Each UserPromptSubmit fire's prompt, and whether it was marked a replay."""
        from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT

        return [
            (context, kw.get("replay") is True)
            for event, context, kw in fires
            if event == HOOK_EVENT_USER_PROMPT_SUBMIT
        ]

    @pytest.mark.asyncio
    async def test_the_re_sent_prompt_tells_its_prompt_hooks_it_is_a_replay(
        self, tmp_path, monkeypatch
    ):
        """A transient 5xx before any reply re-sends the prompt; only that re-send's
        UserPromptSubmit fire is marked, the first attempt's is not."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise AcpError(self._TRANSIENT)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        state = self._make_state(tmp_path, monkeypatch)
        state._hook_store, fires = self._recording_hook_store()
        self._wire_sessions(state, self._client(_stream))
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == 2
        assert self._prompt_marks(fires) == [("hello", False), ("hello", True)], fires
        assert not any(
            kw.get("replay") for event, _, kw in fires if event != HOOK_EVENT_USER_PROMPT_SUBMIT
        )

    @staticmethod
    def _sessions_failing_at(state, client, failures: dict[int, BaseException]) -> list[int]:
        """Make the session claim raise ``failures[n]`` on its n-th call (1-based),
        before the turn reaches its prompt hooks; every other call succeeds."""
        calls: list[int] = []

        async def _get_or_create(*_args, **_kwargs):
            calls.append(len(calls) + 1)
            failure = failures.get(len(calls))
            if failure is not None:
                raise failure
            return client, True, False

        state.sessions.get_or_create = AsyncMock(side_effect=_get_or_create)
        return calls

    @staticmethod
    def _answers_after(failures: dict[int, BaseException]):
        """A stream that raises ``failures[n]`` on its n-th prompt, else answers."""
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        prompts: list[str] = []

        async def _stream(msg):
            prompts.append(msg)
            failure = failures.get(len(prompts))
            if failure is not None:
                raise failure
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        return _stream, prompts

    @pytest.mark.parametrize(
        ("misses", "reads_again", "stopped", "ahead", "each", "starts"),
        [
            (1, True, False, 0, 1, 2),
            (9, True, False, 0, 1, 2),
            (9, True, False, 0, 2, 2),
            (1, False, False, 0, 1, 1),
            (1, True, True, 0, 1, 1),
            (9, True, False, 2, 1, 1),
            (9, True, False, 1, 1, 2),
            (9, True, False, 1, 2, 1),
        ],
        ids=["recovers", "misses-again", "misses-again-after-two", "shared-process", "stopped"]
        + ["two-engines-ahead", "one-ahead", "one-ahead-and-two-more"],
    )
    @pytest.mark.asyncio
    async def test_a_start_that_could_not_read_the_organizations_settings_runs_once_more(
        self, tmp_path, monkeypatch, misses, reads_again, stopped, ahead, each, starts
    ):
        """One more start inside the same turn: no second user row, no retrying row, no
        prompt sent twice, and the model's own retries are untouched. A start ahead of the
        message that failed while the claim waited for it takes the engines it spent off the
        three of this message: with two spent one is left; with one spent two, in one start or,
        where that one ends after its first engine, in two."""
        from kiro_crew.acp.session_handle_mcp import KasGovernanceOffError
        from kiro_crew.agent_sdk import start_tries
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat

        stream, prompts = self._answers_after({})
        client = self._client(stream)
        state = self._make_state(tmp_path, monkeypatch)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        missed = {n: KasGovernanceOffError("settings unread") for n in range(1, misses + 1)}
        for exc in missed.values():
            exc.new_start_reads_again = reads_again
        claims = self._sessions_failing_at(state, client, missed)
        claim, one_try = state.sessions.get_or_create.side_effect, []
        slot._crew_log_opened_sid, latched = "the-store-before", []

        async def _claim(*args, **kwargs):
            latched.append(slot._crew_log_previous_sid)
            if not one_try:
                start_tries.note_engines_spent(ahead)
            one_try.append(start_tries.tries_once())
            start_tries.note_engines_spent(each)  # as the provider does when they fail
            return await claim(*args, **kwargs)

        state.sessions.get_or_create.side_effect = _claim
        if stopped:
            monkeypatch.setattr(chat_runner, "_stop_pressed", lambda _turn: bool(claims))
        counts: list[int] = []
        monkeypatch.setattr(
            chat_runner,
            "_pre_token_transient_step",
            AsyncMock(side_effect=lambda *_a: counts.append(1)),
        )

        await _run_chat(state, slot, "hello")
        await self._drain_bg(state)

        recovers = starts > misses
        assert len(claims) == starts
        # A provider starts a hung engine twice by itself; the claim's last start, once.
        assert one_try == [{0: False, 1: None, 2: True}[ahead], True][:starts]
        # Each start finds the crew log it supersedes on record, the second one too.
        assert latched == ["the-store-before"] * starts
        assert len(prompts) == (1 if recovers else 0)
        told = [row["content"] for row in slot.messages if row["role"] == "error"]
        assert len(told) == (0 if recovers else 1)
        assert recovers or "settings unread" in told[0]
        assert (slot._transient_5xx_retries, counts) == (0, [])

    @pytest.mark.asyncio
    async def test_a_message_whose_first_attempt_died_before_its_prompt_hooks_is_not_a_replay(
        self, tmp_path, monkeypatch
    ):
        """The first attempt died claiming its session, before UserPromptSubmit
        fired; the re-send's fire is the message's first and only one, so it is not
        marked: a hook that skips replays would otherwise lose the person's turn.
        The next message's re-send, whose first attempt did fire, still is."""
        from kiro_crew.acp.client import AcpError, AcpProcessDied
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat

        stream, prompts = self._answers_after({2: AcpError(self._TRANSIENT)})
        client = self._client(stream)
        state = self._make_state(tmp_path, monkeypatch)
        state._hook_store, fires = self._recording_hook_store()
        self._wire_sessions(state, client)
        claims = self._sessions_failing_at(state, client, {1: AcpProcessDied("cold start died")})
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)
            assert len(claims) == 2, "the failed claim was never retried -- the test proves nothing"
            assert len(prompts) == 1
            assert self._prompt_marks(fires) == [("hello", False)], fires
            await _run_chat(state, slot, "again")
            await self._drain_bg(state)

        assert len(prompts) == 3
        assert self._prompt_marks(fires) == [
            ("hello", False),
            ("again", False),
            ("again", True),
        ], fires

    @pytest.mark.asyncio
    async def test_a_re_send_that_dies_before_its_prompt_hooks_keeps_the_next_one_a_replay(
        self, tmp_path, monkeypatch
    ):
        """Attempt 1 fires and fails, attempt 2 dies claiming its session before it
        fires, attempt 3 answers: attempt 3 is still a replay to the prompt hooks,
        because the requeue of attempt 2 carries attempt 1's stamp forward."""
        from kiro_crew.acp.client import AcpError, AcpProcessDied
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.slot_queue_repository import PROMPT_HOOKS_RAN_META

        stream, prompts = self._answers_after({1: AcpError(self._TRANSIENT)})
        client = self._client(stream)
        state = self._make_state(tmp_path, monkeypatch)
        state._hook_store, fires = self._recording_hook_store()
        self._wire_sessions(state, client)
        claims = self._sessions_failing_at(state, client, {2: AcpProcessDied("claim died")})
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert len(claims) == 3 and len(prompts) == 2, (claims, prompts)
        assert any("ok-result" in t for t in self._assistant_texts(slot))
        assert self._prompt_marks(fires) == [("hello", False), ("hello", True)], fires
        replays = [m for m in slot.messages if m.get("role") == "inject"]
        assert len(replays) == 2, replays
        assert all((m.get("meta") or {}).get(PROMPT_HOOKS_RAN_META) is True for m in replays)

    @pytest.mark.parametrize("synthetic", [False, True])
    @pytest.mark.asyncio
    async def test_a_sign_in_retry_says_whose_words_it_re_sends(
        self, tmp_path, monkeypatch, synthetic
    ):
        """A re-send that hits a signed-out CLI is queued for after sign-in with the
        payload its siblings use: the person's words ORIGINAL, so the post-sign-in
        fire is still a replay; a continuation CONTINUATION, never marked."""
        from kiro_crew.acp.client import AcpAuthRequired, AcpError
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND, RecoveryPayload

        stream, prompts = self._answers_after({1: AcpError(self._TRANSIENT)})
        client = self._client(stream)
        state = self._make_state(tmp_path, monkeypatch)
        state._hook_store, fires = self._recording_hook_store()
        self._wire_sessions(state, client)
        self._sessions_failing_at(state, client, {2: AcpAuthRequired("login required")})
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        text = "continue" if synthetic else "hello"

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, text, _synthetic_payload=synthetic)
            await self._drain_bg(state)
            held = [q for q in slot._queue if q.get("kind") == SYNTHETIC_RECOVERY_KIND]
            assert len(held) == 1, f"expected the sign-in retry, queue={slot._queue}"
            expected = RecoveryPayload.CONTINUATION if synthetic else RecoveryPayload.ORIGINAL
            assert held[0].get("payload") == expected
            # Signed in again: the held queue drains.
            slot._last_turn_auth_required = False
            await chat_runner._start_next_queued_turn(state, slot)
            await self._drain_bg(state)

        assert len(prompts) == 2
        assert any("ok-result" in t for t in self._assistant_texts(slot))
        assert self._prompt_marks(fires) == [(text, False), (text, not synthetic)], fires

    @pytest.mark.asyncio
    async def test_a_queued_re_send_the_person_edits_is_a_new_prompt(self, tmp_path, monkeypatch):
        """The person rewrites the queued re-send before it runs: no prompt hook ever
        saw the new words, so their fire is not marked. The next message's re-send,
        left as it was, still is."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND

        stream, prompts = self._answers_after(
            {1: AcpError(self._TRANSIENT), 3: AcpError(self._TRANSIENT)}
        )
        state = self._make_state(tmp_path, monkeypatch)
        state._hook_store, fires = self._recording_hook_store()
        self._wire_sessions(state, self._client(stream))
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        repo = slot._queue_repository
        real_insert = repo.queue_insert
        edited: list[str] = []

        def _insert_then_edit(owner, index, content, kind="", *args, **kw):
            qid = real_insert(owner, index, content, kind, *args, **kw)
            if kind == SYNTHETIC_RECOVERY_KIND and not edited:
                assert slot.queue_edit_by_id(qid, "hello, said better")
                edited.append(qid)
            return qid

        monkeypatch.setattr(repo, "queue_insert", _insert_then_edit)
        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)
            await _run_chat(state, slot, "again")
            await self._drain_bg(state)

        assert edited, "no re-send was queued -- the test proves nothing"
        assert len(prompts) == 4
        assert self._prompt_marks(fires) == [
            ("hello", False),
            ("hello, said better", False),
            ("again", False),
            ("again", True),
        ], fires

    @pytest.mark.asyncio
    async def test_an_ordinary_send_does_not_mark_its_prompt_hooks(self, tmp_path, monkeypatch):
        """A message that is answered first time fires UserPromptSubmit once, unmarked."""
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        async def _stream(msg):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        state = self._make_state(tmp_path, monkeypatch)
        state._hook_store, fires = self._recording_hook_store()
        self._wire_sessions(state, self._client(_stream))
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        await _run_chat(state, slot, "hello")
        await self._drain_bg(state)

        assert self._prompt_marks(fires) == [("hello", False)], fires

    @pytest.mark.asyncio
    async def test_transient_post_token_textonly_retries_once(self, tmp_path, monkeypatch):
        """A transient 5xx after streamed text is retried once, append-only.

        The partial is kept, a recovery notice is shown, and a continue instruction (not
        the original prompt) is re-queued; nothing is retracted."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        call_count = 0
        captured: list = []

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            captured.append(msg)
            if call_count == 1:
                # First attempt streams a partial, then hits a transient 5xx.
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial ")
                raise AcpError(self._TRANSIENT)
            # Retry streams a clean, continued answer.
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == 2  # one post-token retry
        # The recovery notice surfaced and no ❌ error was raised.
        assert any("Connection unstable" in t for t in self._err_texts(slot))
        assert not any(t.startswith("Error:") for t in self._err_texts(slot))
        # APPEND-ONLY: the partial is PRESERVED as a finalized assistant message,
        # AND the continued retry answer is appended below it. Both are present;
        # the live chunk placeholders are finalized away.
        assert not any(m.get("role") == "chunk" for m in slot.messages)
        assistant = self._assistant_texts(slot)
        assert any("partial" in t for t in assistant), "partial must be preserved"
        assert any("ok-result" in t for t in assistant), "continued answer must append below"
        # The RE-QUEUED prompt is the CONTINUE instruction, NOT the original.
        assert len(captured) == 2
        assert (
            "Continue from where it stopped" in captured[1]
        ), "the retry must re-queue the continue instruction, not the original prompt"
        assert "hello" not in captured[1], "the original prompt must NOT be re-queued"
        # No chat_stream_reset broadcast — that frontend reconcile event was
        # removed entirely by the append-only rework.
        assert not any(
            c.args and c.args[0] == "chat_stream_reset" for c in state.broadcast_ws.call_args_list
        ), "chat_stream_reset must no longer be broadcast"
        # Live session was NOT reset. The one-shot allowance stays consumed
        # (True) across the synthetic recovery turn — it is refreshed only at the
        # start of the NEXT genuine user turn, never on the recovery turn itself
        # (finding #3, prevents a recovery-turn re-failure from looping).
        state.sessions.reset.assert_not_awaited()
        assert slot._posttoken_retry_used is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "unread, cuts, ran",
        [
            (("wake",), {1}, ["continue", "wake"]),
            # The first wake's own turn is cut too, while the second waits in the queue.
            (("wake", "wake 2"), {1, 3}, ["continue", "wake", "continue", "wake 2"]),
            # A script cron's unread steer is automation too: arrival order, behind it.
            (("wake", "cron"), {1}, ["continue", "wake", "cron"]),
            (("cron", "wake"), {1}, ["continue", "cron", "wake"]),
            (("stop",), {1}, ["stop"]),
        ],
    )
    async def test_an_unread_wake_does_not_drop_the_continue_of_a_cut_turn(
        self, tmp_path, monkeypatch, unread, cuts, ran
    ):
        """A cut turn is continued, then the work-ledger wake it never read runs.

        A person's unread message still takes over from the continue.
        """
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_utils_injected_rows import WIRE_AUTOMATION_META_KEY
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        captured: list = []
        state = self._make_state(tmp_path, monkeypatch)

        async def _stream(msg):
            captured.append(msg)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial ")
            if len(captured) == 1:
                slot._pending_steers.extend(unread)
                slot._steer_automation.update(
                    {w: {"cycle": 1, "loop_id": "l1"} for w in unread if w.startswith("wake")}
                )
                slot._steer_attachment_meta["cron"] = {WIRE_AUTOMATION_META_KEY: True}
            if len(captured) in cuts:
                raise AcpError(self._TRANSIENT)
            yield LLMEvent(kind=EVENT_COMPLETE)

        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch.object(chat_runner, "_recovery_delay", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        def _ran(msg):
            if "Continue from where it stopped" in msg:
                return "continue"
            return next(w for w in unread if msg.rstrip().endswith(w))

        assert [_ran(m) for m in captured[1:]] == ran
        gave_up = any("try again" in t for t in self._err_texts(slot))
        assert gave_up is (unread == ("stop",))

    @pytest.mark.asyncio
    async def test_transient_post_token_suppressed_preserves_partial(self, tmp_path, monkeypatch):
        """When Stop is active (_should_suppress_requeue True) during a post-token
        transient 5xx, the partial assistant text is PRESERVED (persisted as an
        assistant message) and the message is NOT re-queued. Under the
        append-only design the partial + a retry notice are shown regardless of
        eligibility; only the re-queue is gated."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            # Stream a partial, then hit a transient 5xx (post-token, no tool).
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial answer")
            raise AcpError(self._TRANSIENT)

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        # Stop is active → suppress the re-queue for the whole handler.
        monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda s: True)

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        # No re-queue: the stream ran exactly once (Stop is active). Finding #3:
        # a suppressed recovery does NOT consume the one-shot allowance — the
        # flag is only set when a recovery is actually enqueued, so it stays
        # False and a later genuine turn can still recover once.
        assert call_count == 1
        assert slot._posttoken_retry_used is False
        # HIGH: the partial survives as a persisted assistant message.
        assert any("partial answer" in t for t in self._assistant_texts(slot))
        # Chunk placeholders were finalized (not left as role "chunk").
        assert not any(m.get("role") == "chunk" for m in slot.messages)
        # The retry notice is shown (append-only: partial + notice regardless of
        # eligibility); no ❌ terminal error is raised here.
        assert any("Connection unstable" in t for t in self._err_texts(slot))
        assert not any(t.startswith("Error:") for t in self._err_texts(slot))
        # No chat_stream_reset broadcast — that event was removed entirely.
        assert not any(
            c.args and c.args[0] == "chat_stream_reset" for c in state.broadcast_ws.call_args_list
        )
        # Transient path never resets the (still-alive) session.
        state.sessions.reset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_transient_post_toolcall_recovers(self, tmp_path, monkeypatch):
        """A transient 5xx AFTER a TOOL CALL fired RECOVERS instead of failing
        fast. Because the retry re-queues a CONTINUE instruction onto the
        SAME live session — which still holds the completed tool results — the
        model resumes from where it stopped instead of blindly re-running the
        tool. Exactly one post-token recovery fires, the partial is preserved,
        and the continue instruction (not the original prompt) is re-queued."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import (
            EVENT_COMPLETE,
            EVENT_TEXT_CHUNK,
            EVENT_TOOL_CALL,
            LLMEvent,
        )

        call_count = 0
        captured: list = []

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            captured.append(msg)
            if call_count == 1:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="working ")
                yield LLMEvent(
                    kind=EVENT_TOOL_CALL,
                    text="",
                    title="fs_read",
                    tool_kind="read",
                    tool_call_id="tc-1",
                )
                raise AcpError(self._TRANSIENT)
            # Retry continues from the preserved context and finishes cleanly.
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == 2  # post-tool transient now RECOVERS via continue
        # Recovery notice surfaced, no ❌ terminal error.
        assert any("Connection unstable" in t for t in self._err_texts(slot))
        assert not any(t.startswith("Error:") for t in self._err_texts(slot))
        # The partial text is preserved and the continued answer appended below.
        assert any("working" in t for t in self._assistant_texts(slot)), "partial must be preserved"
        assert any(
            "ok-result" in t for t in self._assistant_texts(slot)
        ), "continued answer must append below"
        # The CONTINUE instruction — not the original prompt — was re-queued.
        assert len(captured) == 2
        assert "Continue from where it stopped" in captured[1]
        assert "hello" not in captured[1]
        # The one-shot allowance stays consumed (True) across the recovery turn;
        # it is refreshed only by the next genuine user turn. Live session never
        # reset.
        assert slot._posttoken_retry_used is True
        state.sessions.reset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_posttoken_suppressed_leaves_allowance_for_later_turn(
        self, tmp_path, monkeypatch
    ):
        """Finding #3(a): a Stop-suppressed post-token transient must NOT consume
        the one-shot allowance (the flag is set only when a recovery is actually
        enqueued). A LATER genuine user turn on the same slot can therefore still
        recover once."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        # ── Turn 1: Stop active → suppressed post-token transient. ──
        async def _stream_suppressed(msg):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial-1")
            raise AcpError(self._TRANSIENT)

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream_suppressed)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda s: True)
        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "first question")
            await self._drain_bg(state)

        # Allowance untouched — the suppressed path never enqueued a recovery.
        assert slot._posttoken_retry_used is False
        # And the row says so: nothing resumes, so it is the TERMINAL notice
        # (give-up text + token, no retry kind) — never a pending "resuming…"
        # the dashboard would draw as a soft notice with no way to continue.
        from kiro_crew.dashboard.chat_utils import (
            TRANSIENT_GIVE_UP_TEXT,
            TRANSIENT_NOTICE_GIVE_UP,
            TRANSIENT_RETRY_KIND,
        )

        _terminal = [
            m
            for m in slot.messages
            if m.get("role") == "error" and "Connection unstable" in m.get("content", "")
        ]
        assert len(_terminal) == 1
        assert _terminal[0]["content"] == TRANSIENT_GIVE_UP_TEXT
        assert _terminal[0]["meta"].get("notice") == TRANSIENT_NOTICE_GIVE_UP
        assert _terminal[0]["meta"].get("kind") != TRANSIENT_RETRY_KIND

        # ── Turn 2: Stop cleared → a genuine turn recovers once. ──
        call_count = 0

        async def _stream_recover(msg):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial-2")
                raise AcpError(self._TRANSIENT)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        client.stream = _stream_recover
        client.stream_command = _stream_recover
        monkeypatch.setattr(chat_runner, "_should_suppress_requeue", lambda s: False)
        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "second question")
            await self._drain_bg(state)

        # The later real turn recovered: it re-ran once and produced the answer.
        assert call_count == 2
        assert any("ok-result" in t for t in self._assistant_texts(slot))
        assert not any(t.startswith("Error:") for t in self._err_texts(slot))

    @pytest.mark.asyncio
    async def test_posttoken_recovery_turn_refailure_does_not_loop(self, tmp_path, monkeypatch):
        """Finding #3(b): a post-token transient that re-fires DURING the
        synthetic recovery turn must NOT recover again (no infinite re-queue).
        The recovery turn inherits the already-consumed allowance (it is not
        refreshed for the recover message), so the post-token branch is skipped
        and a clean terminal error surfaces instead of a second recovery."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_runner import _POSTTOKEN_RECOVER_MSG
        from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

        captured: list = []

        async def _stream(msg):
            captured.append(msg)
            # The recovery turn emits a partial then hits ANOTHER transient 5xx.
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="still-failing")
            raise AcpError(self._TRANSIENT)

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True
        # Simulate the state left by the originating turn that enqueued recovery.
        slot._posttoken_retry_used = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            # Drive the recovery turn directly with the continue instruction.
            await _run_chat(state, slot, _POSTTOKEN_RECOVER_MSG)
            await self._drain_bg(state)

        # Ran exactly once — no second recovery was enqueued (no loop).
        assert len(captured) == 1
        # The recover instruction was NOT re-queued a second time.
        assert not any(m == _POSTTOKEN_RECOVER_MSG for m in captured[1:])
        # The flag was NOT refreshed by the recovery turn (stays consumed).
        assert slot._posttoken_retry_used is True
        # A clean terminal error surfaced (branch skipped, fell to else:).
        assert any(t.startswith("Error:") for t in self._err_texts(slot))
        # The partial from the recovery turn is still preserved (append-only).
        assert any("still-failing" in t for t in self._assistant_texts(slot))
        state.sessions.reset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_auth_error_fails_fast_no_retry(self, tmp_path, monkeypatch):
        """An auth failure is excluded from the transient set — it fails fast
        with a clean error and is never retried (a retry can't fix a token)."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat

        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            raise AcpError(self._AUTH)
            yield  # pragma: no cover — makes this an async generator

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == 1  # fail-fast, no retry
        assert slot._transient_5xx_retries == 0
        assert any(t.startswith("Error:") for t in self._err_texts(slot))
        assert not any("Connection unstable" in t for t in self._err_texts(slot))
        state.sessions.reset.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("partial", ["", "Here is the first half"])
    async def test_codex_provider_failure_renders_as_an_error_row(
        self, tmp_path, monkeypatch, partial
    ):
        """codex-acp writes a terminal provider error as message text and answers
        ``end_turn``. The session handle turns that into the turn's AcpError
        (``test_codex_terminal_error_fidelity``); here the error the handle
        actually raises is fed to the chat loop, which must show an error row,
        keep any partial answer, never store the provider error as assistant
        text, and not retry a 400."""
        from test_codex_terminal_error_fidelity import (
            _PROVIDER_MESSAGE,
            END_TURN,
            ERROR_CHUNK_2_0,
            _handle,
            _run,
        )

        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_TEXT_CHUNK, LLMEvent

        _events, failure = await _run(_handle([ERROR_CHUNK_2_0, END_TURN]))
        assert failure is not None
        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            if partial:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=partial)
            raise failure

        state = self._make_state(tmp_path, monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
        self._wire_sessions(state, self._client(_stream))
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == 1, "a deterministic 400 was retried"
        errors = self._err_texts(slot)
        assert any(_PROVIDER_MESSAGE in t for t in errors), errors
        assistant = self._assistant_texts(slot)
        assert not any(_PROVIDER_MESSAGE in t for t in assistant), assistant
        assert not any("invalid_request_error" in t for t in assistant), assistant
        if partial:
            assert any(partial in t for t in assistant), assistant
        state.sessions.reset.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_transient_exhausts_budget_then_clean_error_resumable(
        self, tmp_path, monkeypatch
    ):
        """Persistent transient 5xx is retried up to the budget, then surfaces a
        clean ❌ error while leaving the session resumable (never reset)."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.llm_helpers import TRANSIENT_RETRIES

        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            raise AcpError(self._TRANSIENT)
            yield  # pragma: no cover

        state = self._make_state(tmp_path, monkeypatch)
        # fallback_model="" (disabled): this test pins the PRE-FEATURE ladder
        # (the default is now "auto", which would walk the fallback branch —
        # that branch has its own class, TestRunChatModelFallback).
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        # Initial attempt + TRANSIENT_RETRIES re-prompts, then it gives up.
        assert call_count == TRANSIENT_RETRIES + 1
        # Clean error surfaced; session left resumable (no reset).
        assert any(t.startswith("Error:") for t in self._err_texts(slot))
        state.sessions.reset.assert_not_awaited()
        # The terminal ❌ ENDS the cycle, so the budget is refreshed for the
        # next one — the Continue press the error message invites must get the
        # full ladder again, not inherit an exhausted counter.
        assert slot._transient_5xx_retries == 0

    @staticmethod
    def _connection_drop():
        """A network-path drop raised through the real ACP raise path."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.acp.transport_errors import _raise_acp_error

        try:
            _raise_acp_error(
                {
                    "code": -32603,
                    "message": "Internal error",
                    "data": "dispatch failure: io error: connection reset by peer",
                }
            )
        except AcpError as exc:
            assert exc.connection_failure is True
            return exc
        raise AssertionError("_raise_acp_error did not raise")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("synthetic", [False, True], ids=["user-turn", "recovery-turn"])
    async def test_connection_drop_shorter_than_window_recovers(
        self, tmp_path, monkeypatch, synthetic
    ):
        """A network drop that outlasts the fixed TRANSIENT_RETRIES count but
        ends inside the recovery window resumes the turn on the SAME session,
        with one standing retry notice rather than one per extra attempt. A
        runner recovery turn replays as a different inject kind and gets the
        same single notice."""
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_utils import (
            _SYNTHETIC_RECOVERY_MSGS,
            TRANSIENT_NOTICE_META_KEY,
            TRANSIENT_NOTICE_RETRYING,
        )
        from kiro_crew.llm_helpers import TRANSIENT_RETRIES
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        drop_attempts = TRANSIENT_RETRIES + 3
        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            if call_count <= drop_attempts:
                raise self._connection_drop()
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="back-online")
            yield LLMEvent(kind=EVENT_COMPLETE)

        state = self._make_state(tmp_path, monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        sleeps: list[float] = []

        async def _fake_sleep(secs, *a, **k):
            sleeps.append(secs)

        with patch("asyncio.sleep", side_effect=_fake_sleep):
            if synthetic:
                await _run_chat(
                    state,
                    slot,
                    _SYNTHETIC_RECOVERY_MSGS[0],
                    _synthetic_recovery_turn=True,
                    _synthetic_payload=True,
                )
            else:
                await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == drop_attempts + 1
        assert any("back-online" in t for t in self._assistant_texts(slot))
        assert not any(t.startswith("Error:") for t in self._err_texts(slot))
        state.sessions.reset.assert_not_awaited()
        retrying = [
            m
            for m in slot.messages
            if (m.get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY) == TRANSIENT_NOTICE_RETRYING
        ]
        assert len(retrying) == TRANSIENT_RETRIES
        # The landed turn hands the whole ladder back.
        assert slot._transient_5xx_retries == 0

    @pytest.mark.asyncio
    async def test_connection_drop_longer_than_window_fails_clearly(self, tmp_path, monkeypatch):
        """A drop that outlasts the recovery window ends in the same clean,
        resumable ❌ as an exhausted provider-error ladder. Elapsed time comes
        from one fake monotonic clock that both modules read and each attempt
        advances, so the result does not depend on the host's uptime."""
        import types

        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.llm_helpers import CONNECTION_RECOVERY_WINDOW_SECS, TRANSIENT_RETRIES

        step = CONNECTION_RECOVERY_WINDOW_SECS / 5
        clock = {"now": 10_000.0}
        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            if call_count > 1:
                clock["now"] += step
            raise self._connection_drop()
            yield  # pragma: no cover

        state = self._make_state(tmp_path, monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
        import kiro_crew.dashboard.chat_runner as runner_mod
        import kiro_crew.llm_helpers as helpers_mod

        for mod in (runner_mod, helpers_mod):
            fake = types.SimpleNamespace(
                **{k: getattr(mod.time, k) for k in dir(mod.time) if not k.startswith("__")}
            )
            fake.monotonic = lambda: clock["now"]
            monkeypatch.setattr(mod, "time", fake)
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        # Attempt N sees N-1 steps elapsed; the window closes at five steps,
        # so the sixth attempt is the last, two beyond the fixed count.
        assert call_count == 6
        assert call_count > TRANSIENT_RETRIES + 1
        # The terminal row names the network as the cause, not a retry notice.
        errs = self._err_texts(slot)
        assert errs and "Could not reach the model backend" in errs[-1]
        state.sessions.reset.assert_not_awaited()
        assert slot._transient_5xx_retries == 0

    @pytest.mark.asyncio
    async def test_provider_5xx_keeps_fixed_budget_inside_window(self, tmp_path, monkeypatch):
        """A provider 5xx answer is not a network drop: it keeps the fixed
        TRANSIENT_RETRIES count even while the recovery window is open."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.llm_helpers import TRANSIENT_RETRIES

        call_count = 0

        async def _stream(msg):
            nonlocal call_count
            call_count += 1
            exc = AcpError(self._TRANSIENT, transient=True)
            exc.connection_failure = False
            raise exc
            yield  # pragma: no cover

        state = self._make_state(tmp_path, monkeypatch)
        monkeypatch.setattr("kiro_crew.dashboard.chat_runner._agent_fallback_chain", lambda: ())
        client = self._client(_stream)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "hello")
            await self._drain_bg(state)

        assert call_count == TRANSIENT_RETRIES + 1
        assert any(t.startswith("Error:") for t in self._err_texts(slot))

    @pytest.mark.asyncio
    async def test_transient_budget_refreshed_after_terminal_error(self, tmp_path, monkeypatch):
        """A cycle that exhausts the transient budget refreshes it for the next cycle.

        The happy-path reset runs only on completion, so a leaked counter would fail the
        next 5xx (e.g. after Continue) with zero retries."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        # ── Cycle 1: persistent 5xx exhausts the budget → terminal ❌. ──
        async def _always_fail(msg):
            raise AcpError(self._TRANSIENT)
            yield  # pragma: no cover

        state = self._make_state(tmp_path, monkeypatch)
        client = self._client(_always_fail)
        self._wire_sessions(state, client)
        slot = state.get_or_create_slot("s1")
        slot._titled = True

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "first question")
            await self._drain_bg(state)

        assert any(t.startswith("Error:") for t in self._err_texts(slot))
        assert slot._transient_5xx_retries == 0
        n_before = len(slot.messages)

        # ── Cycle 2: a 5xx on the next turn retries again (fresh budget). ──
        call_count = 0

        async def _fail_once_then_ok(msg):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise AcpError(self._TRANSIENT)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok-result")
            yield LLMEvent(kind=EVENT_COMPLETE)

        client.stream = _fail_once_then_ok
        client.stream_command = _fail_once_then_ok

        with patch("asyncio.sleep", new_callable=AsyncMock):
            await _run_chat(state, slot, "second question")
            await self._drain_bg(state)

        # A leaked counter would end cycle 2 at once (call_count == 1, a second ❌).
        assert call_count == 2
        tail = slot.messages[n_before:]
        tail_errs = [m["content"] for m in tail if m.get("role") == "error"]
        tail_answers = [m["content"] for m in tail if m.get("role") == "assistant"]
        assert any("Connection unstable" in t for t in tail_errs)
        assert not any(t.startswith("Error:") for t in tail_errs)
        assert any("ok-result" in t for t in tail_answers)
        # Completed cycle → budget back to 0 via the happy-path reset.
        assert slot._transient_5xx_retries == 0
        state.sessions.reset.assert_not_awaited()
