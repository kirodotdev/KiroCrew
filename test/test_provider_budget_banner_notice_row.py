"""The collapsed notice row a leaked provider-budget banner is demoted to.

These replace the removed echo-evidence tests (recognition moves into the
ACP layer). The behaviour the maintainer approved: a banner-only tail with none
of the keep signals is never deleted and never shown as the answer -- it becomes
a ``notice`` row that holds the text as received, stays in the transcript after a
reload, and lets the one continuation run.
"""

from __future__ import annotations

import pytest
from _provider_budget_banner_helpers import BannerRecoveryHelpers


class TestProviderBudgetBannerNoticeRow(BannerRecoveryHelpers):
    @pytest.mark.asyncio
    async def test_banner_only_tail_with_no_keep_signal_is_a_notice_row_after_reload(
        self, tmp_path, monkeypatch
    ):
        """A banner-only final tail, with no keep signal, is demoted to a notice row.

        Red before the notice-row change (the banner was deleted, so nothing
        carried its text); green after. The human names no topic word and no
        count, and this turn's one tool result carries no count, so neither the
        topic gate nor the count check keeps the tail. It is not the assistant
        answer, it survives a reload (``read_messages``), and the one
        continuation runs and produces the real answer.
        """
        from kiro_crew.acp.types import STOP_REASON_END_TURN
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_turn.turn_settle import (
            PROVIDER_BUDGET_BANNER_NOTICE_KIND,
        )
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key
        from kiro_crew.providers.base import (
            EVENT_COMPLETE,
            EVENT_TEXT_CHUNK,
            EVENT_TOOL_CALL,
            EVENT_TOOL_RESULT,
            LLMEvent,
        )

        banner = "You have 8154 weighted tokens left"
        prompts: list[str] = []

        async def _stream(message):
            prompts.append(message)
            if len(prompts) == 1:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Checking the file.")
                yield LLMEvent(
                    kind=EVENT_TOOL_CALL,
                    title="read_file",
                    tool_kind="read",
                    tool_call_id="tc-notice",
                )
                yield LLMEvent(
                    kind=EVENT_TOOL_RESULT,
                    tool_call_id="tc-notice",
                    tool_output="no figures here",
                    tool_status="completed",
                    tool_final=True,
                )
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=banner)
                yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
                return
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Here is the real answer.")
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

        state = self._state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire(state, client)
        slot = state.get_or_create_slot("banner-notice-row")
        slot._titled = True

        await _run_chat(state, slot, "Read the file and keep working")
        await self._drain_bg(state)

        # The banner never lands as the assistant answer; the continuation ran
        # once and produced the real answer.
        assert self._assistant_texts(slot) == ["Checking the file.", "Here is the real answer."]
        assert len(prompts) == 2
        assert slot._posttoken_retry_used is True

        # A collapsed notice row carries the banner text as received.
        notice_rows = [
            m
            for m in slot.messages
            if m.get("role") == "notice"
            and (m.get("meta") or {}).get("kind") == PROVIDER_BUDGET_BANNER_NOTICE_KIND
        ]
        assert [m.get("content") for m in notice_rows] == [banner]

        # It survives a reload: the row is persisted, read straight back off the
        # conversation log rather than from the in-memory slot.
        reloaded = state.conversation_log.read_messages(effective_session_key(slot))
        assert any(
            m.get("role") == "notice"
            and m.get("content") == banner
            and (m.get("meta") or {}).get("kind") == PROVIDER_BUDGET_BANNER_NOTICE_KIND
            for m in reloaded
        )
        # ...and it is not reloaded as an assistant answer.
        assert banner not in [m.get("content") for m in reloaded if m.get("role") == "assistant"]

    @pytest.mark.asyncio
    async def test_the_notice_row_is_not_mirrored_to_a_linked_channel(self, tmp_path, monkeypatch):
        """A linked channel gets nothing for the collapsed banner notice row.

        A linked channel (and the Crew Members roster, history projection and
        member notes) is fed only a member's speech -- a user or assistant row
        that ``system_notices.is_speech_row`` accepts. The demoted banner is a
        ``notice`` row, so that selector rejects it: the channel mirror never
        draws it as the turn's reply. The reply the channel does get is the
        continuation's answer, which carries no banner text.
        """
        from kiro_crew.acp.types import STOP_REASON_END_TURN
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.system_notices import is_speech_row
        from kiro_crew.providers.base import (
            EVENT_COMPLETE,
            EVENT_TEXT_CHUNK,
            EVENT_TOOL_CALL,
            EVENT_TOOL_RESULT,
            LLMEvent,
        )

        banner = "You have 8154 weighted tokens left"
        prompts: list[str] = []

        async def _stream(message):
            prompts.append(message)
            if len(prompts) == 1:
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Checking the file.")
                yield LLMEvent(
                    kind=EVENT_TOOL_CALL,
                    title="read_file",
                    tool_kind="read",
                    tool_call_id="tc-channel",
                )
                yield LLMEvent(
                    kind=EVENT_TOOL_RESULT,
                    tool_call_id="tc-channel",
                    tool_output="no figures here",
                    tool_status="completed",
                    tool_final=True,
                )
                yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=banner)
                yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)
                return
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Here is the real answer.")
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

        state = self._state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire(state, client)
        slot = state.get_or_create_slot("banner-notice-channel")
        slot._titled = True

        await _run_chat(state, slot, "Read the file and keep working")
        await self._drain_bg(state)

        notice_rows = [m for m in slot.messages if m.get("role") == "notice"]
        assert any(m.get("content") == banner for m in notice_rows)
        # Nothing the channel mirror delivers is the banner: the notice row is
        # not speech, and the answer it does deliver carries no banner text.
        for m in slot.messages:
            if m.get("content") == banner:
                assert is_speech_row(m.get("role"), m.get("content"), m.get("meta")) is False
        assert banner not in self._assistant_texts(slot)

    @pytest.mark.asyncio
    async def test_kept_answer_does_not_strand_the_banner_segment_chunks(
        self, tmp_path, monkeypatch
    ):
        """A provider recovery streaming a banner then a kept answer leaves no
        chunk rows stranded in the window.

        Red before the kept-answer flush-ordering fix: ``_classify_turn_banner``
        appended the notice row before ``_turn_settle_answer`` flushed the kept
        answer, so ``_flush_segment``'s backward chunk scan stopped at that
        notice and left this segment's ``chunk`` rows in ``slot.messages``; a
        slot-detail reload rendered them as a duplicate ``streaming`` bubble that
        re-exposed the banner and repeated the answer. Green after: the notice is
        appended only after the flush, so the flush finalizes and removes every
        segment chunk first.
        """
        from kiro_crew.acp.types import STOP_REASON_END_TURN
        from kiro_crew.dashboard.chat import _run_chat
        from kiro_crew.dashboard.chat_runner import _POSTTOKEN_RECOVER_MSG
        from kiro_crew.dashboard.chat_turn.turn_settle import (
            PROVIDER_BUDGET_BANNER_NOTICE_KIND,
        )
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

        banner = "You have 8154 weighted tokens left"
        answer = "Here is the real answer."

        async def _stream(_message):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=banner)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"\n{answer}")
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

        state = self._state(tmp_path, monkeypatch)
        client = self._client(_stream)
        self._wire(state, client)
        slot = state.get_or_create_slot("kept-no-strand")
        slot._titled = True
        slot._posttoken_retry_used = True

        await _run_chat(
            state,
            slot,
            _POSTTOKEN_RECOVER_MSG,
            _synthetic_payload=True,
            _current_message=self._provider_recovery_row(),
        )
        await self._drain_bg(state)

        # The kept answer is the only assistant reply; the banner is a notice row.
        assert self._assistant_texts(slot) == [answer]
        notice_rows = [
            m
            for m in slot.messages
            if m.get("role") == "notice"
            and (m.get("meta") or {}).get("kind") == PROVIDER_BUDGET_BANNER_NOTICE_KIND
        ]
        assert [m.get("content") for m in notice_rows] == [banner]
        # No segment chunk row survives the flush. A stranded chunk reloads as a
        # duplicate streaming bubble that re-exposes the banner (the defect).
        assert [m for m in slot.messages if m.get("role") == "chunk"] == []
