"""Dashboard chat: regenerating a reply and switching between its variants."""

from __future__ import annotations

import asyncio
import copy
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from chat_test_helpers import _make_app, _make_state
from redaction_structured_cases import github_classic

from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
from kiro_crew.dashboard.chat_utils import app_inject_row
from kiro_crew.dashboard.session_deliver import cron, origin_row
from kiro_crew.dashboard.state import SUBAGENT_SYNTHESIS_PROMPT
from kiro_crew.testing.wait import await_until

# A GitHub token with a valid checksum, which the plan redacts (AWS key IDs
# are kept visible as identifiers).
_SECRET = github_classic(seed=13)

CRON_TEXT = '[Cron notification from "daily-report"]\nDisk usage is 91%.'
GATEWAY_PROMPT = "[Workflow `nightly` finished: finished] Its result was just posted above."

# ── Regenerate + variant switching ──


class TestRegenerateAndVariants:
    @pytest.mark.asyncio
    async def test_regenerate_keeps_the_reply_and_stashes_variant(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "hello v1")
        slot.drain()
        captured = []

        async def _capture(*a, **kw):
            captured.extend(list(slot._pending_variants))

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)
        # The previous reply stays until a new one replaces it.
        assert [m["role"] for m in slot.messages] == ["user", "assistant"]
        assert len(captured) == 1
        assert captured[0]["content"] == "hello v1"

    @pytest.mark.asyncio
    async def test_app_regenerate_keeps_its_actor_and_chimes(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.chat_regenerate import api_chat_slot_regenerate

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot._app = "some-app"
        slot.append("user", "hi")
        slot.append("assistant", "hello")
        slot.drain()
        request = make_mocked_request(
            "POST",
            "/api/chat/slots/s1/regenerate",
            match_info={"slot": "s1"},
            app=_make_app(state),
        )
        request["app"] = "some-app"
        run_chat = AsyncMock()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            resp = await api_chat_slot_regenerate(request)
            assert resp.status == 200, resp.text
            await slot.task

        # The app relays a person's Regenerate: the app actor stays, with no quiet mark.
        assert run_chat.await_args.kwargs["_turn_actor"] == "app"
        assert "_sound_automation" not in run_chat.await_args.kwargs

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("marks", "persons", "switched_off"),
        [
            (
                {
                    "textInjected": True,
                    "cardOrigin": True,
                    COMMANDS_OFF_META_KEY: True,
                    EXPANSIONS_OFF_META_KEY: True,
                },
                False,
                True,
            ),
            ({"textInjected": True, "personRequest": True}, True, False),
            ({"textInjected": True}, False, False),
        ],
        ids=["an-apps-row", "the-owners-api-row", "an-injected-row-without-the-switches"],
    )
    async def test_a_reopened_session_refuses_an_apps_row_but_keeps_other_injected_rows(
        self, tmp_path, monkeypatch, marks, persons, switched_off
    ):
        """A marked app row is refused outside a grant's session. On ordinary
        sessions, the owner's API row and other injected rows still regenerate."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        name = "resp-g-1" if switched_off else "ordinary"
        slot = state.get_or_create_slot(name)
        assert slot._app == ""
        slot.append("user", "/clear @notes $deploy", meta=dict(marks))
        slot.append("assistant", "hello")
        slot.drain()
        run_chat = AsyncMock()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(f"/api/chat/slots/{name}/regenerate")
                if switched_off:
                    assert resp.status == 409
                    assert (await resp.json())["code"] == "app_message_replay_refused"
                    run_chat.assert_not_awaited()
                    assert slot.task is None
                    return
                assert resp.status == 200
            await slot.task

        kwargs = run_chat.await_args.kwargs
        assert (kwargs["_text_injected"], kwargs["_directive_user_origin"]) == (True, persons)
        assert kwargs.get("_commands_off", False) is switched_off
        assert kwargs.get("_expansions_off", False) is switched_off
        # The app's rerun takes no auto-approval either, as its first run took none.
        assert kwargs.get("_card_origin", False) is switched_off

    @pytest.mark.asyncio
    async def test_regenerate_rejects_when_running(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "hello")
        release = asyncio.Event()

        async def _noop():
            # The stand-in turn holds the slot busy until the test releases it.
            await release.wait()

        slot.task = asyncio.create_task(_noop())
        try:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 409
        finally:
            release.set()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("inject_kind", "prompt"),
        [
            ("workflow", GATEWAY_PROMPT),
            ("heartbeat", GATEWAY_PROMPT),
            ("synthesis", SUBAGENT_SYNTHESIS_PROMPT),
        ],
        ids=["workflow", "heartbeat", "synthesis"],
    )
    async def test_regenerate_reruns_a_gateway_prompt_and_keeps_the_rows_above_it(
        self, tmp_path, monkeypatch, inject_kind, prompt
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "/workflow nightly")
        slot.append(
            "assistant", "[Workflow completion event] nightly", meta={"kind": "workflow_result"}
        )
        slot.append("inject", prompt, "msg msg-inject", meta={"injectKind": inject_kind})
        slot.append("assistant", "The nightly build is green.")
        slot.drain()
        armed: list[str] = []
        run_chat = AsyncMock(
            side_effect=lambda *_a, **_kw: armed.extend(
                m["content"] for m in slot._regenerate_target.rows
            )
        )

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                body = await resp.json()
                await asyncio.sleep(0)

        assert resp.status == 200, body
        # The gateway's prompt re-runs as the gateway's text, so the request above it
        # is not run again and only the answer is up for replacement.
        assert run_chat.call_args.args[2] == prompt
        assert run_chat.call_args.kwargs["_synthetic_payload"] is True
        # Sent as injected context, so a picture the prompt names stays a path.
        assert run_chat.call_args.kwargs.get("_text_injected") is True
        assert run_chat.call_args.kwargs["_directive_user_origin"] is False
        assert armed == ["The nightly build is green."]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kept_prompt", [True, False], ids=["kept-prompt", "persons-words"])
    async def test_regenerate_reruns_a_kept_gateway_prompt_as_injected_context(
        self, tmp_path, monkeypatch, kept_prompt
    ):
        """A heartbeat prompt a restart handed back drains as a user row that keeps the
        injected mark, so a regenerate of its answer still sends a picture it names as
        a path. The person's own row re-runs as their words."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        # The row meta key the drain writes, spelled out.
        meta = {"textInjected": True} if kept_prompt else None
        slot.append("user", "Heartbeat\n\nTwo CRs have new comments.", meta=meta)
        slot.append("assistant", "Both are answered.")
        slot.drain()
        run_chat = AsyncMock()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                body = await resp.json()
                await asyncio.sleep(0)

        assert resp.status == 200, body
        assert run_chat.call_args.kwargs.get("_text_injected", False) is kept_prompt

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["cron", "mcp_app", "automation_notice"])
    async def test_regenerate_refuses_the_reply_to_an_automated_message(
        self, tmp_path, monkeypatch, kind
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "What is the weather in Paris?")
        slot.append("assistant", "It is sunny in Paris.")
        if kind == "cron":
            _role, cls, meta = origin_row(cron("daily-report"))
        elif kind == "mcp_app":
            _role, cls, meta = app_inject_row("board/notify")
        else:
            cls, meta = "msg msg-inject", {"injectKind": "automation_notice"}
        slot.append("inject", CRON_TEXT, cls, meta=meta)
        slot.append("assistant", "Disk usage is high; consider cleanup.")
        slot.drain()
        before = copy.deepcopy(slot.messages)
        run_chat = AsyncMock()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                body = await resp.json()

        assert resp.status == 400, body
        assert body == {
            "error": "a reply to an automated message cannot be regenerated",
            "code": "automated_turn_reply",
        }
        run_chat.assert_not_called()
        assert slot.messages == before
        assert getattr(slot, "_regenerate_target", None) is None
        assert not getattr(slot, "_pending_variants", None)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("opener", ["workflow", "cron"])
    async def test_regenerate_refuses_a_gateway_prompt_with_no_answer(
        self, tmp_path, monkeypatch, opener
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "/workflow nightly")
        slot.append(
            "assistant", "[Workflow completion event] nightly", meta={"kind": "workflow_result"}
        )
        if opener == "workflow":
            slot.append("inject", GATEWAY_PROMPT, "msg msg-inject", meta={"injectKind": "workflow"})
        else:
            _role, cls, meta = origin_row(cron("daily-report"))
            slot.append("inject", CRON_TEXT, cls, meta=meta)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            body = await resp.json()
        assert resp.status == 400
        assert body["code"] == "no_assistant_message"

    @pytest.mark.asyncio
    async def test_regenerate_requires_prior_assistant(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "only user")
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_switch_variant_updates_content(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "v2")
        slot.messages[-1]["variants"] = [
            {"content": "v1", "ts": "t1"},
            {"content": "v2", "ts": "t2"},
        ]
        slot.messages[-1]["variant_idx"] = 1
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})
            assert resp.status == 200
            assert slot.messages[-1]["content"] == "v1"
            assert slot.messages[-1]["variant_idx"] == 0

    @pytest.mark.asyncio
    async def test_switch_variant_stamps_no_row_its_turn_did_not_stamp(self, tmp_path, monkeypatch):
        """A reply that ran tools keeps its variants on its first row and its stats
        on its last; showing an older variant must not stamp the first row, which
        the page would then read as the end of the turn."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "v2 before the tool")
        slot.messages[-1]["variants"] = [
            {"content": "v1", "ts": "t1", "turn_stats": {"elapsed_ms": 1200}},
            {"content": "v2 before the tool", "ts": "t2"},
        ]
        slot.messages[-1]["variant_idx"] = 1
        slot.append("assistant", "v2 after the tool")
        slot.messages[-1]["meta"] = {"turn_stats": {"elapsed_ms": 4000}}
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})
            assert resp.status == 200
        assert slot.messages[-2]["content"] == "v1"
        assert "turn_stats" not in (slot.messages[-2].get("meta") or {})
        assert slot.messages[-1]["meta"]["turn_stats"] == {"elapsed_ms": 4000}

    @pytest.mark.asyncio
    async def test_switch_variant_index_out_of_range(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = [{"content": "v1"}]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 5})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_regenerate_passes_hint_to_run_chat(self, tmp_path, monkeypatch):
        """_run_chat should receive a non-empty regenerate_hint kwarg."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "reply")
        slot.drain()
        mock_run = AsyncMock()
        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=mock_run):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                # Let the scheduled task actually run so the mock records args
                await asyncio.sleep(0)
        mock_run.assert_called_once()
        _args, kwargs = mock_run.call_args
        assert kwargs.get("regenerate_hint"), "regenerate_hint must be non-empty"

    @pytest.mark.asyncio
    async def test_regenerate_preserves_existing_variants(self, tmp_path, monkeypatch):
        """When assistant already has variants[], regenerate keeps them and adds current."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "v2")
        slot.messages[-1]["variants"] = [
            {"content": "v1", "ts": "t1"},
            {"content": "v2", "ts": "t2"},
        ]
        slot.messages[-1]["variant_idx"] = 1
        slot.drain()
        captured = []

        async def _capture(*a, **kw):
            captured.extend(list(slot._pending_variants))

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)
        assert [v["content"] for v in captured] == ["v1", "v2"]

    @pytest.mark.asyncio
    async def test_regenerate_when_active_is_old_variant_no_dup(self, tmp_path, monkeypatch):
        """If user switched back to v1 then regenerates, v1 should not be appended twice."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = [
            {"content": "v1", "ts": "t1"},
            {"content": "v2", "ts": "t2"},
        ]
        slot.messages[-1]["variant_idx"] = 0
        slot.drain()
        captured = []

        async def _capture(*a, **kw):
            captured.extend(list(slot._pending_variants))

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)
        assert [v["content"] for v in captured] == ["v1", "v2"]

    @pytest.mark.asyncio
    async def test_regenerate_caps_variants(self, tmp_path, monkeypatch):
        """Variant list is capped; oldest entries drop when over _MAX_VARIANTS."""
        from kiro_crew.dashboard.chat import _MAX_VARIANTS

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "newest")
        existing = [{"content": f"v{i}", "ts": f"t{i}"} for i in range(_MAX_VARIANTS)]
        slot.messages[-1]["variants"] = existing
        slot.messages[-1]["variant_idx"] = len(existing) - 1
        slot.drain()
        captured = []

        async def _capture(*a, **kw):
            captured.extend(list(slot._pending_variants))

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)
        assert len(captured) <= _MAX_VARIANTS
        assert captured[-1]["content"] == "newest"

    @pytest.mark.asyncio
    async def test_regenerate_keeps_the_shown_oldest_version_under_the_cap(
        self, tmp_path, monkeypatch
    ):
        """A full list (the flush appends the new reply past the stash) with the
        user reading its oldest version: that version is the reply being
        replaced, so the cap drops the oldest OTHER version, never it."""
        from kiro_crew.dashboard.chat import _MAX_VARIANTS

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "v0")
        existing = [{"content": f"v{i}", "ts": f"t{i}"} for i in range(_MAX_VARIANTS + 1)]
        slot.messages[-1]["variants"] = existing
        slot.messages[-1]["variant_idx"] = 0
        slot.drain()
        captured = []

        async def _capture(*a, **kw):
            captured.extend(list(slot._pending_variants))

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)
        contents = [v["content"] for v in captured]
        assert len(contents) == _MAX_VARIANTS
        assert contents[0] == "v0"
        assert "v1" not in contents
        assert contents[-1] == f"v{_MAX_VARIANTS}"

    def test_cap_keeping_shown_falls_back_to_the_text_when_the_index_is_stale(self):
        """A ``variant_idx`` that does not point at the shown text: the newest
        entry holding that text is the one kept."""
        from kiro_crew.dashboard.chat import _MAX_VARIANTS
        from kiro_crew.dashboard.chat_regenerate import _cap_keeping_shown

        full = [{"content": f"v{i}"} for i in range(_MAX_VARIANTS + 2)]
        kept = [v["content"] for v in _cap_keeping_shown(full, "v1", 5)]
        assert len(kept) == _MAX_VARIANTS
        assert kept[0] == "v1"
        assert "v0" not in kept and "v2" not in kept
        newest = [v["content"] for v in _cap_keeping_shown(full, f"v{_MAX_VARIANTS + 1}", None)]
        assert newest == [f"v{i}" for i in range(2, _MAX_VARIANTS + 2)]

    @pytest.mark.asyncio
    async def test_regenerate_rejects_missing_slot(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/nonexistent/regenerate")
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_regenerate_rejects_empty_user_message(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "")
        slot.append("assistant", "reply")
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_regenerate_empty_turn_keeps_the_previous_reply(self, tmp_path, monkeypatch):
        """A Regenerate whose turn ends before any reply -- refused,
        cancelled, failed -- leaves the previous reply in the window and on disk."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "old")
        slot.drain()
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

        await asyncio.to_thread(_save_slot_to_history, state, slot)

        async def _empty_turn(*a, **kw):
            # The turn's end, as ``_end_turn_tail`` runs it, with no reply.
            await chat_runner.settle_regenerate(state, slot)

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_empty_turn):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await slot.task
        assert [m["content"] for m in slot.messages] == ["hi", "old"]
        persisted = state.conversation_log.read_messages(_history_key_for(slot.key))
        assert [m.get("content") for m in persisted] == ["hi", "old"]
        assert slot._regenerate_target is None
        assert slot._pending_variants == []

    @pytest.mark.asyncio
    async def test_regenerate_replaces_the_reply_once_a_new_one_exists(self, tmp_path, monkeypatch):
        """A turn that produced a reply replaces the previous one in the window and
        on disk, and keeps it as a variant."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "old")
        slot.drain()
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

        await asyncio.to_thread(_save_slot_to_history, state, slot)

        async def _turn(*a, **kw):
            # A reply the turn recorded, then the turn's own append-only save.
            chat_runner._append_command_reply(slot, "new")
            _save_slot_to_history(state, slot)
            await chat_runner.settle_regenerate(state, slot)

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_turn):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await slot.task
        assert [m["content"] for m in slot.messages] == ["hi", "new"]
        assert [v["content"] for v in slot.messages[-1]["variants"]] == ["old", "new"]
        assert slot.messages[-1]["variant_idx"] == 1
        persisted = state.conversation_log.read_messages(_history_key_for(slot.key))
        assert [m.get("content") for m in persisted] == ["hi", "new"]

    @pytest.mark.asyncio
    async def test_a_regenerate_after_a_notice_only_one_re_runs_the_kept_reply(
        self, tmp_path, monkeypatch
    ):
        """A Regenerate that saved only ``Compacting...`` and ended keeps the
        previous reply. The next Regenerate re-runs that reply, not the notice
        row, so a success keeps it as a version instead of dropping it."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "old")
        slot.drain()
        from kiro_crew.dashboard import chat_runner
        from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

        await asyncio.to_thread(_save_slot_to_history, state, slot)

        async def _notice_only_turn(*a, **kw):
            chat_runner.note_regenerate_notice(slot, "Compacting...")
            chat_runner._flush_segment(state, slot, "Compacting...", broadcast=False)
            _save_slot_to_history(state, slot)
            await chat_runner.settle_regenerate(state, slot)

        async def _turn(*a, **kw):
            chat_runner._append_command_reply(slot, "new")
            _save_slot_to_history(state, slot)
            await chat_runner.settle_regenerate(state, slot)

        async with TestClient(TestServer(_make_app(state))) as client:
            with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_notice_only_turn):
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await slot.task
            assert [m["content"] for m in slot.messages] == ["hi", "old", "Compacting..."]
            persisted = state.conversation_log.read_messages(_history_key_for(slot.key))
            assert (persisted[-1].get("meta") or {}).get("kind") == "compaction"
            with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_turn):
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                await slot.task
        assert [m["content"] for m in slot.messages] == ["hi", "new"]
        assert [v["content"] for v in slot.messages[-1]["variants"]] == ["old", "new"]

    @pytest.mark.asyncio
    async def test_save_slot_redacts_variants(self, tmp_path, monkeypatch):
        """Variants written to disk must have credentials/exfil URLs redacted."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "safe content")
        # Plant a fake credential inside a variant
        slot.messages[-1]["variants"] = [
            {"content": f"{_SECRET} secret stuff", "ts": "t1"},
            {"content": "safe content", "ts": "t2"},
        ]
        slot.messages[-1]["variant_idx"] = 1
        slot.drain()
        from kiro_crew.dashboard.chat import _history_key_for, _save_slot_to_history

        await asyncio.to_thread(_save_slot_to_history, state, slot)
        key = _history_key_for(slot.key)
        persisted = state.conversation_log.read_messages(key)
        ai = [m for m in persisted if m.get("role") == "assistant"][0]
        assert "variants" in ai
        # The token must not appear in either variant after redaction
        for v in ai["variants"]:
            assert _SECRET not in v.get("content", "")

    @pytest.mark.asyncio
    async def test_switch_variant_rejects_when_running(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v2")
        slot.messages[-1]["variants"] = [
            {"content": "v1", "ts": "t1"},
            {"content": "v2", "ts": "t2"},
        ]
        release = asyncio.Event()

        async def _noop():
            # The stand-in turn holds the slot busy until the test releases it.
            await release.wait()

        slot.task = asyncio.create_task(_noop())
        try:
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})
                assert resp.status == 409
        finally:
            release.set()

    @pytest.mark.asyncio
    async def test_switch_variant_missing_slot(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/none/switch-variant", json={"index": 0})
            assert resp.status == 404

    @pytest.mark.asyncio
    async def test_switch_variant_no_variants(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "plain")  # no variants[]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_switch_variant_invalid_json_body(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = [{"content": "v1"}]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", data="not-json")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_switch_variant_non_int_index(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = [{"content": "v1"}]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": "abc"})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_edit_resend_non_dict_body_is_400_not_500(self, tmp_path, monkeypatch):
        # api_chat_slot_edit_resend parsed the body but never checked
        # isinstance(dict); a valid-JSON array/scalar reached body.get("index")
        # and raised AttributeError -> 500. Must be 400, like switch_variant.
        from kiro_crew.dashboard.chat import api_chat_slot_edit_resend

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.get_or_create_slot("s1")
        app = web.Application()
        app["state"] = state
        app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
        async with TestClient(TestServer(app)) as client:
            for bad in ("[1, 2]", '"hi"', "42"):
                resp = await client.post(
                    "/api/chat/slots/s1/edit-resend",
                    data=bad,
                    headers={"Content-Type": "application/json"},
                )
                assert resp.status == 400, f"body={bad!r} gave {resp.status}"

    @pytest.mark.asyncio
    async def test_regenerate_clears_pending_on_task_error(self, tmp_path, monkeypatch):
        """If _run_chat raises, _pending_variants must be cleared to prevent leak."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "reply")
        slot.drain()

        async def _boom(*a, **kw):
            raise RuntimeError("llm blew up")

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_boom):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200
                # Let the failing task propagate through done_callback
                for _ in range(5):
                    await asyncio.sleep(0)
        assert slot._pending_variants == [], "pending variants must be cleared when task errors"

    @pytest.mark.asyncio
    async def test_flush_segment_attaches_pending_variants(self, tmp_path, monkeypatch):
        """_flush_segment should attach _pending_variants to the new assistant message."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        # Simulate pending variants from a regenerate
        slot._pending_variants = [
            {"content": "old v1", "ts": "t1"},
            {"content": "old v2", "ts": "t2"},
        ]
        from kiro_crew.dashboard.chat import _flush_segment

        _flush_segment(state, slot, "new reply", broadcast=False)
        last = slot.messages[-1]
        assert last["role"] == "assistant"
        assert last["content"] == "new reply"
        assert len(last["variants"]) == 3  # old v1, old v2, new reply
        assert last["variant_idx"] == 2
        assert slot._pending_variants == []

    @pytest.mark.asyncio
    async def test_switch_variant_negative_index(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = [{"content": "v1"}]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": -1})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_regenerate_only_system_and_assistant(self, tmp_path, monkeypatch):
        """Regenerate should fail if there's no user message (only system + assistant)."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("system", "you are helpful")
        slot.append("assistant", "hello")
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_flush_segment_no_pending_no_variants(self, tmp_path, monkeypatch):
        """Normal flush without pending variants should not add variants field."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        from kiro_crew.dashboard.chat import _flush_segment

        _flush_segment(state, slot, "reply", broadcast=False)
        last = slot.messages[-1]
        assert "variants" not in last

    @pytest.mark.asyncio
    async def test_switch_variant_missing_index_key(self, tmp_path, monkeypatch):
        """Request body without 'index' key should return 400."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = [{"content": "v1"}]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_restore_preserves_variants(self, tmp_path, monkeypatch):
        """Variants written to disk should be restored via production code path."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "v2")
        slot.messages[-1]["variants"] = [
            {"content": "v1", "ts": "t1"},
            {"content": "v2", "ts": "t2"},
        ]
        slot.messages[-1]["variant_idx"] = 1
        slot.drain()
        from kiro_crew.dashboard.chat import _save_slot_to_history, restore_recent_sessions

        await asyncio.to_thread(_save_slot_to_history, state, slot)
        # Clear in-memory state and restore via production path
        state._slots.clear()
        restore_recent_sessions(state, window_minutes=9999)
        restored_slot = state._slots.get("s1")
        assert restored_slot is not None
        ai = [m for m in restored_slot.messages if m.get("role") == "assistant"][0]
        assert "variants" in ai
        assert len(ai["variants"]) == 2
        assert ai["variant_idx"] == 1

    @pytest.mark.asyncio
    async def test_regenerate_clears_pending_on_cancel(self, tmp_path, monkeypatch):
        """If user stops a regeneration (cancel), _pending_variants must be cleared."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "reply")
        slot.drain()
        release = asyncio.Event()

        async def _hang(*a, **kw):
            # The stubbed turn stays in flight until the cancel below ends it,
            # or the cleanup releases it.
            await release.wait()

        try:
            with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_hang):
                async with TestClient(TestServer(_make_app(state))) as client:
                    resp = await client.post("/api/chat/slots/s1/regenerate")
                    assert resp.status == 200
                    assert slot._pending_variants != []
                    # Cancel the task (simulates user clicking Stop)
                    slot.task.cancel()
                    for _ in range(5):
                        await asyncio.sleep(0)
        finally:
            release.set()
        assert (
            slot._pending_variants == []
        ), "pending variants must be cleared when task is cancelled"

    @pytest.mark.asyncio
    async def test_prepare_messages_redacts_variant_content(self, tmp_path, monkeypatch):
        """Variant content exposed via API must have credentials redacted."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "safe")
        slot.messages[-1]["variants"] = [
            {"content": f"{_SECRET} leaked key", "ts": "t1"},
            {"content": "safe", "ts": "t2"},
        ]
        from kiro_crew.dashboard.chat import _prepare_messages

        prepared = _prepare_messages(slot.messages, False, live_child="")
        ai = [m for m in prepared if m.get("role") == "assistant"][0]
        for v in ai["variants"]:
            assert _SECRET not in v.get("content", "")

    @pytest.mark.asyncio
    async def test_switch_variant_corrupt_entry(self, tmp_path, monkeypatch):
        """If a variant entry is not a dict, switch-variant should return 400."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("assistant", "v1")
        slot.messages[-1]["variants"] = ["not-a-dict", {"content": "v1"}]
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/slots/s1/switch-variant", json={"index": 0})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_concurrent_regenerate_one_succeeds_one_409(self, tmp_path, monkeypatch):
        """Two simultaneous regenerate requests: one gets 200, the other gets 409."""
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "reply")
        slot.drain()
        release = asyncio.Event()

        async def _hang(*a, **kw):
            # The stubbed turn stays in flight until the test releases it.
            await release.wait()

        try:
            with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_hang):
                async with TestClient(TestServer(_make_app(state))) as client:
                    r1, r2 = await asyncio.gather(
                        client.post("/api/chat/slots/s1/regenerate"),
                        client.post("/api/chat/slots/s1/regenerate"),
                    )
                    statuses = sorted([r1.status, r2.status])
                    assert statuses == [200, 409], f"Expected one 200 and one 409, got {statuses}"
        finally:
            release.set()


# ── A stored alternation placeholder row ──

PLACEHOLDER = (
    "(No assistant response was recorded for the preceding turn. This "
    "placeholder was inserted automatically to preserve message "
    "alternation — it is not a reply the assistant produced.)"
)


class TestRegenerateWithAStoredPlaceholder:
    @pytest.mark.asyncio
    async def test_regenerate_replaces_the_real_reply_before_a_placeholder_row(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "hi")
        slot.append("assistant", "real reply A")
        slot.append("nudge", "Patrol check: anything new?", "msg msg-nudge", meta={"nudge": {}})
        slot.append("assistant", PLACEHOLDER)
        slot.drain()
        captured: list[dict] = []
        ran = asyncio.Event()

        async def _capture(*a, **kw):
            captured.extend(list(slot._pending_variants))
            ran.set()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200, await resp.json()
                await await_until(ran, what="the regenerated turn's run")
        assert [v["content"] for v in captured] == ["real reply A"]

    @pytest.mark.asyncio
    async def test_regenerate_reruns_a_turn_whose_only_reply_is_a_placeholder_and_keeps_no_variant(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "one")
        slot.append("assistant", "real reply B1")
        slot.append("user", "two")
        slot.append("assistant", PLACEHOLDER)
        slot.drain()
        calls: list[tuple] = []
        captured: list[dict] = []
        ran = asyncio.Event()

        async def _capture(*a, **kw):
            calls.append(a)
            captured.extend(list(slot._pending_variants))
            ran.set()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                assert resp.status == 200, await resp.json()
                await await_until(ran, what="the regenerated turn's run")
        assert [a[2] for a in calls] == ["two"]
        assert captured == []

    @pytest.mark.asyncio
    async def test_regenerate_refuses_automated_turn_reply_when_a_cron_turn_s_only_reply_is_a_placeholder(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        slot = state.get_or_create_slot("s1")
        slot.append("user", "one")
        slot.append("assistant", "real reply B1")
        _role, cls, meta = origin_row(cron("daily-report"))
        slot.append("inject", CRON_TEXT, cls, meta=meta)
        slot.append("assistant", PLACEHOLDER)
        slot.drain()
        before = copy.deepcopy(slot.messages)
        run_chat = AsyncMock()

        with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/slots/s1/regenerate")
                body = await resp.json()

        assert resp.status == 400, body
        assert body["code"] == "automated_turn_reply"
        run_chat.assert_not_called()
        assert slot.messages == before
