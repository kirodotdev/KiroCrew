"""Coverage for :mod:`kiro_crew.slack.events`: ``_route_message`` past its guards.

``!stop``, queueing, attachments, the transport path, the native drain, enterprise
and observe channels, temp-file cleanup, and the queued dispatch; then ``/status``
and the blocks a slash handler's reply carries.

Conventions follow ``test_slack_events_coverage.py``: a ``MagicMock`` stand-in for
``GatewayOrchestrator``, ``AsyncMock`` for the Slack client, and
``kiro_crew.slack.events.sel`` patched by the autouse fixtures from
``slack_events_coverage_helpers.py`` so no audit file is written.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from slack_events_coverage_helpers import _fresh_trusted_bot_turn_ledger  # noqa: F401
from slack_events_coverage_helpers import _isolated_home_fixture  # noqa: F401
from slack_events_coverage_helpers import _mock_sel_fixture  # noqa: F401
from slack_events_coverage_helpers import _capture_respond, _drain, _event, _make_orch

from kiro_crew.channel_history import ChannelHistory
from kiro_crew.config.loader import ACTIVATION_OBSERVE, KiroCrewConfig
from kiro_crew.slack import events as ev
from kiro_crew.slack import stream_window


@pytest.fixture(name="_real_sel")
def _real_sel_fixture(_mock_sel, tmp_path, monkeypatch):
    """Back the in-memory SEL fake with a real synchronous log under tmp_path.

    The fake keeps recording, and every write also lands as a row the test reads back.
    """
    from kiro_crew import sel as sel_mod

    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    (tmp_path / "sel").mkdir()
    log = sel_mod.SecurityEventLog(base_dir=tmp_path / "sel", sync=True)
    # Leave the process singleton unset so no other caller is handed this log.
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_instance", None)
    monkeypatch.setattr(sel_mod.SecurityEventLog, "_initialized", False)
    _mock_sel.log_api_access.side_effect = log.log_api_access
    _mock_sel.log_tool_invocation.side_effect = log.log_tool_invocation
    return log


def _audit_rows(log, operation: str) -> list[tuple[str, str, str]]:
    """``(caller, outcome, error)`` of every *operation* row, oldest first."""
    rows = [r for r in reversed(log.recent()) if r["operation"] == operation]
    return [(r["caller_identity"], r["outcome"], r["error"]) for r in rows]


def _history_orch(**kw) -> MagicMock:
    """An orchestrator whose channel history is a real buffer the fake also records."""
    orch = _make_orch(**kw)
    orch.real_history = ChannelHistory()
    orch.channel_history = MagicMock(wraps=orch.real_history)
    return orch


def _history_texts(orch: MagicMock, channel: str = "D1") -> list[str]:
    return [e.text for e in orch.real_history._channels.get(channel, ())]


class TestRouteMessageStopCommand:
    @pytest.mark.asyncio
    async def test_unauthorized_stop_denied(self, _mock_sel, _real_sel):
        orch = _make_orch()
        with patch("kiro_crew.slack.events.is_allowed_user", side_effect=[True, False]):
            with patch("kiro_crew.slack.events.is_owner", return_value=False):
                await ev._route_message(orch, _event(text="!stop"), ev.SeenCache())
        orch.slack.post_message.assert_awaited_with("D1", "⛔ Not authorized.", "100.0")
        assert _mock_sel.log_api_access.call_args.kwargs["error"] == "unauthorized sender"
        assert _audit_rows(_real_sel, "slack.stop_command") == [
            ("U_OWNER", "denied", "unauthorized sender")
        ]
        assert _audit_rows(_real_sel, "!stop") == []

    @pytest.mark.asyncio
    async def test_no_session_manager_reports_nothing_running(self, _mock_sel, _real_sel):
        orch = _make_orch()
        orch.sessions = None
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.is_owner", return_value=True):
                await ev._route_message(orch, _event(text="!stop"), ev.SeenCache())
        orch.slack.post_message.assert_awaited_with("D1", "Nothing running.", "100.0")
        assert _mock_sel.log_tool_invocation.call_args.kwargs["outcome"] == "no_session"
        assert _audit_rows(_real_sel, "!stop") == [("100.0", "no_session", "")]

    @pytest.mark.asyncio
    async def test_active_session_stopped_and_callbacks_post(self, _mock_sel):
        orch = _make_orch()
        orch.sessions.has_session = MagicMock(return_value=True)

        async def _stop_turn(key, on_soft=None, on_hard=None, **_kw):
            await on_soft()
            await on_hard()
            return "soft"

        orch.sessions.stop_turn = AsyncMock(side_effect=_stop_turn)
        active = asyncio.get_running_loop().create_future()
        orch._session_tasks = {"100.0": active}
        orch._pending_queue = {"100.0": []}
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.is_owner", return_value=True):
                await ev._route_message(orch, _event(text="!stop"), ev.SeenCache())
        posted = [c[0][1] for c in orch.slack.post_message.await_args_list]
        assert "⏹ Execution stopped." in posted
        assert "⛔ Execution stopped — session reset." in posted
        assert active.cancelled()
        assert _mock_sel.log_tool_invocation.call_args.kwargs["outcome"] == "soft"

    @pytest.mark.asyncio
    async def test_idle_stop_dismisses_stale_ephemeral(self, _real_sel):
        orch = _make_orch()
        orch.sessions.has_session = MagicMock(return_value=True)
        orch.sessions.stop_turn = AsyncMock(return_value="idle")
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.is_owner", return_value=True):
                await ev._route_message(orch, _event(text="!stop"), ev.SeenCache())
        orch.slack.post_message.assert_awaited_with("D1", "Nothing running.", "100.0")
        assert _audit_rows(_real_sel, "!stop") == [("100.0", "idle", "")]

    @pytest.mark.asyncio
    async def test_idle_stop_on_a_still_held_session_reads_as_stopped(self, _real_sel):
        """A turn still building its prompt holds the session with no provider turn;
        the Stop recorded before ``stop_turn`` ends it before the prompt goes out."""
        orch = _make_orch()
        orch.sessions.has_session = MagicMock(return_value=True)
        orch.sessions.is_busy = MagicMock(return_value=True)
        orch.sessions.stop_turn = AsyncMock(return_value="idle")
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.is_owner", return_value=True):
                await ev._route_message(orch, _event(text="!stop"), ev.SeenCache())
        orch.slack.post_message.assert_awaited_with("D1", "⏹ Execution stopped.", "100.0")
        orch.sessions.is_busy.assert_any_call("100.0")
        assert _audit_rows(_real_sel, "!stop") == [("100.0", "idle", "")]

    @pytest.mark.asyncio
    async def test_bang_restart_delegates_to_restart_handler(self):
        orch = _make_orch()
        captured: list[str] = []

        async def _fake_restart(o, caller, args, respond):
            captured.append(caller)
            await respond("♻️ Restarting gateway…")

        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events._handle_restart", new=_fake_restart):
                await ev._route_message(orch, _event(text="!restart"), ev.SeenCache())
        assert captured == ["U_OWNER"]
        orch.slack.post_message.assert_awaited_with("D1", "♻️ Restarting gateway…", "100.0")


class TestRouteMessageNotesTheThread:
    """A message the route takes in is recorded for the thread it landed in, so a
    turn running there draws its next step below it (``slack/stream_window.py``)."""

    async def _route(self, seen=None, allowed=True, **event):
        orch = _make_orch()
        orch._session_tasks = {"90.0": MagicMock()}
        orch.sessions.enqueue = MagicMock(return_value=True)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=allowed):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock):
                await ev._route_message(orch, _event(**event), seen or ev.SeenCache())
        return orch

    @pytest.mark.asyncio
    async def test_a_message_queued_behind_a_running_turn_is_noted(self):
        opened = stream_window.messages_noted()
        orch = await self._route(thread_ts="90.0")
        orch.slack.add_reaction.assert_awaited_once_with("D1", "100.0", "hourglass_flowing_sand")
        assert stream_window.message_landed_since("D1", "90.0", opened)

    @pytest.mark.asyncio
    async def test_a_redelivered_message_is_noted_once(self):
        seen = ev.SeenCache()
        await self._route(seen, thread_ts="90.0")
        opened = stream_window.messages_noted()
        await self._route(seen, thread_ts="90.0")
        assert not stream_window.message_landed_since("D1", "90.0", opened)

    @pytest.mark.asyncio
    async def test_a_message_outside_a_thread_is_not_noted(self):
        opened = stream_window.messages_noted()
        await self._route()
        assert stream_window.messages_noted() == opened

    @pytest.mark.asyncio
    async def test_an_unauthorized_senders_message_is_not_noted(self):
        opened = stream_window.messages_noted()
        await self._route(allowed=False, thread_ts="90.0", user="U_STRANGER")
        assert stream_window.messages_noted() == opened


class TestRouteMessageQueueing:
    @pytest.mark.asyncio
    async def test_busy_session_enqueues_and_reacts(self):
        orch = _make_orch()
        orch._session_tasks = {"100.0": MagicMock()}
        orch.sessions.enqueue = MagicMock(return_value=True)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, _event(), ev.SeenCache())
        hm.assert_not_called()
        orch.slack.add_reaction.assert_awaited_once_with("D1", "100.0", "hourglass_flowing_sand")
        # The session accepted it, so nothing waits in the orchestrator-level queue.
        assert orch._pending_queue == {}

    @pytest.mark.asyncio
    async def test_busy_session_without_session_object_uses_pending_queue(self):
        orch = _make_orch()
        orch._session_tasks = {"100.0": MagicMock()}
        orch.sessions.enqueue = MagicMock(return_value=False)
        orch.slack.add_reaction = AsyncMock(side_effect=RuntimeError("rate limited"))
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            await ev._route_message(orch, _event(), ev.SeenCache())
        assert orch._pending_queue["100.0"][0][0] == "100.0"

    @pytest.mark.asyncio
    async def test_session_level_enqueue_short_circuits(self):
        orch = _make_orch()
        orch.sessions.enqueue = MagicMock(return_value=True)
        orch.slack.add_reaction = AsyncMock(side_effect=RuntimeError("rate limited"))
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, _event(), ev.SeenCache())
        hm.assert_not_called()
        assert orch.sessions.enqueue.call_args.args == ("100.0", "100.0", "hello")
        # The idle-session enqueue is not the busy-task one, which forces.
        assert "force" not in orch.sessions.enqueue.call_args.kwargs
        # The reaction failure is swallowed, and nothing falls back to the
        # orchestrator-level queue.
        orch.slack.add_reaction.assert_awaited_once_with("D1", "100.0", "hourglass_flowing_sand")
        assert "100.0" not in orch._pending_queue
        assert "100.0" not in orch._session_tasks


async def _tick_until(flag) -> None:
    """Set *flag* once the loop has demonstrably run, then keep yielding.

    The loop making progress is the whole assertion in
    `test_the_availability_probe_runs_off_the_event_loop`: if a synchronous probe is
    holding the loop, this coroutine never runs and the probe's own wait times out.
    """
    for _ in range(500):
        await asyncio.sleep(0.01)  # flake-ok: progress probe; the 10 ms yield is the measurement
        flag.set()


class TestRouteMessageAttachments:
    @pytest.mark.asyncio
    async def test_the_availability_probe_runs_off_the_event_loop(self):
        """On the `local` provider this probe dlopens a native library.

        Importing the recogniser binding takes about 209 ms cold, which inline would
        stall the gateway loop and its liveness heartbeat. The stub returns True only
        if the loop made progress while it ran, so the check does not depend on timing.
        """
        orch = _history_orch()
        files = [{"mimetype": "audio/webm", "url_private": "https://x.invalid/a.webm"}]
        loop_ran = threading.Event()

        def _probe_watching_the_loop():
            return loop_ran.wait(timeout=5.0)

        async def _let_the_loop_breathe(*a, **kw):
            # Runs only if the loop was free while the probe was in flight.
            loop_ran.set()
            return ["spoken"]

        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch(
                "kiro_crew.slack.events.stt_available", side_effect=_probe_watching_the_loop
            ):
                with patch(
                    "kiro_crew.slack.events._transcribe_with_reaction",
                    side_effect=_let_the_loop_breathe,
                ):
                    with patch(
                        "kiro_crew.slack.events.process_slack_files",
                        new_callable=AsyncMock,
                        return_value=([], []),
                    ):
                        with patch(
                            "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                        ) as hm:
                            ticker = asyncio.create_task(_tick_until(loop_ran))
                            try:
                                await ev._route_message(
                                    orch, _event(text="", files=files), ev.SeenCache()
                                )
                                await _drain(orch)
                            finally:
                                loop_ran.set()
                                ticker.cancel()
                                with contextlib.suppress(asyncio.CancelledError):
                                    await ticker
        assert hm.await_args is not None, "the message never routed"
        assert "[Voice memo transcription]" in hm.await_args[0][3]
        (recorded,) = _history_texts(orch)
        assert recorded.startswith("[Voice memo transcription]\nspoken\n[End of transcription]")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_transport", [False, True])
    async def test_voice_transcript_is_prefixed(self, use_transport):
        """Both routes learn the message was a voice memo, which
        ``voice_reply.auto_reply_to_voice`` answers in kind."""
        orch = _make_orch(use_transport=use_transport)
        files = [{"mimetype": "audio/webm", "url_private": "https://x.invalid/a.webm"}]
        target = "handle_message_transport" if use_transport else "handle_message"
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=True):
                with patch(
                    "kiro_crew.slack.events._transcribe_with_reaction",
                    new_callable=AsyncMock,
                    return_value=["spoken"],
                ):
                    with patch(
                        "kiro_crew.slack.events.process_slack_files",
                        new_callable=AsyncMock,
                        return_value=([], []),
                    ):
                        with patch(
                            f"kiro_crew.slack.events.{target}", new_callable=AsyncMock
                        ) as hm:
                            with patch.object(
                                KiroCrewConfig, "load", return_value=KiroCrewConfig()
                            ):
                                await ev._route_message(
                                    orch, _event(text="", files=files), ev.SeenCache()
                                )
                                await _drain(orch)
        body = hm.await_args[0][3]
        assert "[Voice memo transcription]" in body
        assert hm.await_args.kwargs["had_voice_input"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("task_busy", "session_accepts"),
        [
            pytest.param(True, True, id="test_the_busy_task_session_queue"),
            pytest.param(True, False, id="test_the_pre_session_queue"),
            pytest.param(False, True, id="test_the_busy_session_queue"),
        ],
    )
    async def test_a_queued_voice_memo_keeps_its_signal(self, task_busy, session_accepts):
        """A voice memo that waits behind a running turn is still answered in kind."""
        orch = _make_orch()
        if task_busy:
            orch._session_tasks = {"100.0": MagicMock()}
        orch.sessions.enqueue = MagicMock(return_value=session_accepts)
        files = [{"mimetype": "audio/webm", "url_private": "https://x.invalid/a.webm"}]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=True):
                with patch(
                    "kiro_crew.slack.events._transcribe_with_reaction",
                    new_callable=AsyncMock,
                    return_value=["spoken"],
                ):
                    with patch(
                        "kiro_crew.slack.events.process_slack_files",
                        new_callable=AsyncMock,
                        return_value=([], []),
                    ):
                        await ev._route_message(orch, _event(text="", files=files), ev.SeenCache())
        if session_accepts:
            queued = orch.sessions.enqueue.call_args.kwargs
        else:
            queued = orch._pending_queue["100.0"][0][2]
        assert queued["had_voice_input"] is True

    @pytest.mark.asyncio
    async def test_image_and_text_blocks_are_appended(self, tmp_path):
        orch = _make_orch()
        img = tmp_path / "shot.png"
        img.write_bytes(b"\x89PNG")
        files = [{"mimetype": "image/png", "url_private": "https://x.invalid/a.png"}]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([str(img)], ["file body"]),
                ):
                    with patch(
                        "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                    ) as hm:
                        await ev._route_message(
                            orch, _event(text="look", files=files), ev.SeenCache()
                        )
                        await _drain(orch)
        body = hm.await_args[0][3]
        assert str(img) in body
        assert "file body" in body
        # The temp image is unlinked by the done-callback once the turn finishes.
        assert not img.exists()

    @pytest.mark.asyncio
    async def test_a_fence_opened_on_the_mention_line_ends_before_the_image(self, tmp_path):
        # The fence is judged on the text the agent receives, past the mention,
        # so an attached file's delimiter line cannot close it after the path.
        orch = _make_orch()
        img = tmp_path / "shot.png"
        img.write_bytes(b"\x89PNG")
        files = [{"mimetype": "image/png", "url_private": "https://x.invalid/a.png"}]
        text = "<@UBOT> ```python\nprint(1)"
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([str(img)], ["[File: n.md]\n```\nx\n```\n[End of file]"]),
                ):
                    with patch(
                        "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                    ) as hm:
                        await ev._route_message(
                            orch, _event(text=text, files=files), ev.SeenCache(), is_mention=True
                        )
                        await _drain(orch)
        body = hm.await_args[0][3]
        assert body.startswith(f"```python\nprint(1)\n```\n{img}\n\n[File: n.md]")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_transport", [False, True])
    async def test_spool_gets_the_pre_ingestion_message(self, tmp_path, use_transport):
        """The shutdown spool must not quote temp paths or file bodies.

        The turn's text is the ingested form; the spool gets what the user typed
        (mention stripped, before transcription), how many files it carried and
        Slack's name for each ("" for the one Slack did not name).
        """
        orch = _make_orch(use_transport=use_transport)
        img = tmp_path / "shot.png"
        img.write_bytes(b"\x89PNG")
        files = [
            {"name": "shot.png", "mimetype": "image/png", "url_private": "https://x.invalid/a.png"},
            {"mimetype": "text/plain", "url_private": "https://x.invalid/b.txt"},
        ]
        target = "handle_message_transport" if use_transport else "handle_message"
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([str(img)], ["[File: b.txt]\nfile body"]),
                ):
                    with patch(f"kiro_crew.slack.events.{target}", new_callable=AsyncMock) as hm:
                        with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                            await ev._route_message(
                                orch,
                                _event(text="<@UBOT> look", files=files),
                                ev.SeenCache(),
                                is_mention=True,
                            )
                            await _drain(orch)
        assert str(img) in hm.await_args[0][3]
        assert hm.await_args.kwargs["spool_text"] == "look"
        assert hm.await_args.kwargs["spool_attachments"] == 2
        assert hm.await_args.kwargs["spool_attachment_names"] == ("shot.png", "")

    @pytest.mark.asyncio
    async def test_busy_session_queues_the_pre_ingestion_message(self, tmp_path):
        orch = _make_orch()
        orch._session_tasks = {"100.0": MagicMock()}
        orch.sessions.enqueue = MagicMock(return_value=True)
        img = tmp_path / "shot.png"
        img.write_bytes(b"\x89PNG")
        files = [
            {"name": "shot.png", "mimetype": "image/png", "url_private": "https://x.invalid/a.png"}
        ]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([str(img)], []),
                ):
                    await ev._route_message(orch, _event(text="look", files=files), ev.SeenCache())
        kw = orch.sessions.enqueue.call_args.kwargs
        assert kw["spool_text"] == "look"
        assert kw["spool_attachments"] == 1
        assert kw["spool_attachment_names"] == ("shot.png",)

    @pytest.mark.asyncio
    async def test_no_recoverable_text_cleans_up_temp_images(self, tmp_path):
        orch = _make_orch()
        img = tmp_path / "empty.png"
        img.write_bytes(b"\x89PNG")
        files = [{"mimetype": "image/png", "url_private": "https://x.invalid/a.png"}]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([], []),
                ) as process:
                    with patch(
                        "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                    ) as hm:
                        # A missing temp path must not raise from the cleanup loop.
                        img.unlink()
                        await ev._route_message(orch, _event(text="", files=files), ev.SeenCache())
        process.assert_awaited_once_with(orch, files, slack=orch.slack)
        hm.assert_not_called()
        # Bailed before the history push and before any turn was scheduled.
        orch.channel_history.push.assert_not_called()
        assert "100.0" not in orch._session_tasks

    @pytest.mark.asyncio
    async def test_forwarded_attachment_text_is_recovered(self):
        # A note-less forward's third-party body is recovered from the share
        # attachment AND quarantined in the untrusted-content fence (XPIA
        # guard). It must NOT be routed as bare text as if the owner wrote it.
        orch = _make_orch()
        event = _event(
            text="This message contains interactive elements.",
            attachments=[{"is_share": True, "text": "the real body"}],
        )
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, event, ev.SeenCache())
                await _drain(orch)
        routed = hm.await_args[0][3]
        assert "the real body" in routed
        assert "UNTRUSTED FORWARDED CONTENT BEGIN" in routed
        assert "UNTRUSTED FORWARDED CONTENT END" in routed
        assert routed != "the real body"


class TestRouteMessageTransportPath:
    @pytest.mark.asyncio
    async def test_transport_path_dispatches_and_drains_queue(self):
        orch = _make_orch(use_transport=True)
        queued = [("101.0", "next up", {"channel": "C1"})]
        orch.sessions.dequeue = MagicMock(side_effect=lambda _k: queued.pop(0) if queued else None)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch(
                "kiro_crew.slack.events.handle_message_transport", new_callable=AsyncMock
            ) as transport:
                with patch(
                    "kiro_crew.slack.events._dispatch_queued", new_callable=AsyncMock
                ) as dispatch:
                    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                        await ev._route_message(orch, _event(), ev.SeenCache())
                        await _drain(orch)
                        await _drain(orch)
        transport.assert_awaited_once()
        dispatch.assert_awaited_once_with(
            orch, "100.0", "101.0", "next up", {"channel": "C1"}, slack=orch.slack
        )
        assert orch._session_tasks == {}

    @pytest.mark.asyncio
    async def test_transport_drain_falls_back_to_pending_queue(self):
        orch = _make_orch(use_transport=True)
        orch.sessions.dequeue = MagicMock(return_value=None)
        orch._pending_queue = {"100.0": [("101.0", "pending", {"channel": "C1"})]}
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message_transport", new_callable=AsyncMock):
                with patch(
                    "kiro_crew.slack.events._dispatch_queued", new_callable=AsyncMock
                ) as dispatch:
                    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                        await ev._route_message(orch, _event(), ev.SeenCache())
                        await _drain(orch)
                        await _drain(orch)
        dispatch.assert_awaited_once()
        assert "100.0" not in orch._pending_queue

    @pytest.mark.asyncio
    async def test_transport_drain_failure_is_logged(self, caplog):
        orch = _make_orch(use_transport=True)
        orch.sessions.dequeue = MagicMock(side_effect=RuntimeError("queue corrupt"))
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message_transport", new_callable=AsyncMock):
                with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                    with caplog.at_level("ERROR", logger="kiro_crew.slack.events"):
                        await ev._route_message(orch, _event(), ev.SeenCache())
                        await _drain(orch)
        assert any("_on_transport_done drain failed" in r.message for r in caplog.records)


class TestRouteMessageSlackDown:
    @pytest.mark.parametrize("use_transport", [False, True])
    @pytest.mark.asyncio
    async def test_no_published_client_holds_the_message_for_the_reconnect(self, use_transport):
        # A reconnect clears orch.slack while the route runs: the message waits
        # in the pre-session queue instead of starting a turn with no client.
        from kiro_crew.slack import events_queue as eq

        orch = _make_orch(use_transport=use_transport)
        orch.slack = None
        orch._slack_reconnecting = True
        try:
            with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
                with patch(
                    "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                ) as native:
                    with patch(
                        "kiro_crew.slack.events.handle_message_transport",
                        new_callable=AsyncMock,
                    ) as transport:
                        with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                            await ev._route_message(orch, _event(), ev.SeenCache())
                            await _drain(orch)
            native.assert_not_called()
            transport.assert_not_called()
            ((ts, _text, kw),) = orch._pending_queue["100.0"]
            assert ts == "100.0"
            assert kw["channel"] == "D1"
            assert kw["image_temp_paths"] == []
            assert eq._held_while_slack_down[orch] == {"100.0"}
        finally:
            eq._held_while_slack_down.pop(orch, None)

    @pytest.mark.asyncio
    async def test_a_voice_memo_held_for_the_reconnect_keeps_its_signal(self):
        """A reconnect that starts while a voice memo is transcribed holds the
        message, and the held entry still asks for a spoken answer."""
        from kiro_crew.slack import events_queue as eq

        orch = _make_orch()

        async def _transcribe_then_reconnect(*_a, **_k) -> list[str]:
            orch.slack = None
            orch._slack_reconnecting = True
            return ["spoken"]

        files = [{"mimetype": "audio/webm", "url_private": "https://x.invalid/a.webm"}]
        try:
            with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
                with patch("kiro_crew.slack.events.stt_available", return_value=True):
                    with patch(
                        "kiro_crew.slack.events._transcribe_with_reaction",
                        side_effect=_transcribe_then_reconnect,
                    ):
                        with patch(
                            "kiro_crew.slack.events.process_slack_files",
                            new_callable=AsyncMock,
                            return_value=([], []),
                        ):
                            await ev._route_message(
                                orch, _event(text="", files=files), ev.SeenCache()
                            )
            ((_ts, _text, kw),) = orch._pending_queue["100.0"]
            assert kw.get("had_voice_input") is True
        finally:
            eq._held_while_slack_down.pop(orch, None)

    @pytest.mark.asyncio
    async def test_attachments_wait_for_the_reconnect_and_use_its_client(self, tmp_path):
        # The message is already marked seen when routing reaches its files, so
        # skipping them during a reconnect would lose them for good. The route
        # waits for the attempt and fetches with the client it publishes.
        orch = _make_orch()
        new_client = AsyncMock()

        async def _attempt() -> dict:
            await asyncio.sleep(0)
            orch.slack = new_client
            orch._slack_reconnecting = False
            return {"connected": True, "connect_error": ""}

        async def _reconnect_during_lookup(_sender: str) -> dict:
            # The operator clicks Reconnect while the sender lookup is in flight.
            orch.slack = None
            orch._slack_reconnecting = True
            orch._slack_reconnect_task = asyncio.create_task(_attempt())
            return {}

        orch.slack.get_user_info = AsyncMock(side_effect=_reconnect_during_lookup)
        img = tmp_path / "shot.png"
        img.write_bytes(b"\x89PNG")
        files = [{"mimetype": "image/png", "url_private": "https://x.invalid/a.png"}]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([str(img)], []),
                ) as process:
                    with patch(
                        "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                    ) as hm:
                        with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                            await ev._route_message(
                                orch, _event(text="look", files=files), ev.SeenCache()
                            )
                            await _drain(orch)
        process.assert_awaited_once_with(orch, files, slack=new_client)
        hm.assert_awaited_once()
        assert hm.await_args[0][0] is new_client
        assert str(img) in hm.await_args[0][3]
        # The handled turn's attachment is removed once the turn is done.
        assert not img.exists()

    @pytest.mark.parametrize("caption", ["look", ""])
    @pytest.mark.asyncio
    async def test_attachments_a_failed_reconnect_cannot_fetch_are_noticed(self, caption):
        # The attempt fails, so no client can fetch the files. The message is
        # already marked seen: it is neither delivered without its files nor
        # dropped silently. The owner gets the undelivered notice.
        orch = _make_orch()
        orch.dashboard_state = MagicMock()

        async def _attempt() -> dict:
            orch._slack_reconnecting = False
            orch._slack_client_lost = True
            return {"connected": False, "connect_error": "handshake failed"}

        async def _reconnect_during_lookup(_sender: str) -> dict:
            orch.slack = None
            orch._slack_reconnecting = True
            orch._slack_reconnect_task = asyncio.create_task(_attempt())
            return {}

        orch.slack.get_user_info = AsyncMock(side_effect=_reconnect_during_lookup)
        files = [{"mimetype": "image/png", "url_private": "https://x.invalid/a.png"}]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch(
                "kiro_crew.slack.events.process_slack_files", new_callable=AsyncMock
            ) as process:
                with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                        await ev._route_message(
                            orch, _event(text=caption, files=files), ev.SeenCache()
                        )
                        await _drain(orch)
        process.assert_not_awaited()
        hm.assert_not_called()
        assert orch._pending_queue == {}
        ((args, kwargs),) = [(c.args, c.kwargs) for c in orch.dashboard_state.notify.call_args_list]
        assert args[1] == "Slack: message not delivered"
        expected = 'your message "look"' if caption else "an attachment"
        assert f"so {expected} in a direct message was not delivered" in args[2]
        assert kwargs["meta"]["msg_ts"] == "100.0"

    @staticmethod
    async def _route_code_channel_message(orch):
        from kiro_crew.slack.code_channels.routing import Gate, InboundResult

        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch(
                "kiro_crew.slack.events.code_channel_gate",
                new_callable=AsyncMock,
                return_value=InboundResult(Gate.DIRECTED),
            ) as gate:
                with patch(
                    "kiro_crew.slack.events.code_channel_dispatch",
                    new_callable=AsyncMock,
                    return_value=True,
                ) as dispatch:
                    with patch("kiro_crew.slack.events.is_bound_code_channel", return_value=True):
                        with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                            await ev._route_message(orch, _event(text="go"), ev.SeenCache())
                            await _drain(orch)
        return gate, dispatch

    @pytest.mark.parametrize("connects", [True, False])
    @pytest.mark.asyncio
    async def test_a_code_channel_message_waits_for_the_reconnect_or_is_noticed(self, connects):
        # A code channel has no held queue: a message that arrives while a
        # reconnect has no client waits for the attempt before the code-channel
        # gate, and the gate and the dispatch use the client it publishes; in a
        # bound code channel it is reported undelivered when there is none.
        orch = _make_orch()
        orch.dashboard_state = MagicMock()
        new_client = AsyncMock()
        new_client.get_user_info = AsyncMock(return_value={})

        async def _attempt() -> dict:
            await asyncio.sleep(0)
            orch.slack = new_client if connects else None
            orch._slack_reconnecting = False
            orch._slack_client_lost = not connects
            return {"connected": connects, "connect_error": ""}

        orch.slack = None
        orch._slack_reconnecting = True
        orch._slack_reconnect_task = asyncio.create_task(_attempt())
        gate, dispatch = await self._route_code_channel_message(orch)
        if connects:
            assert gate.await_args.kwargs["slack"] is new_client
            assert dispatch.await_args.kwargs["slack"] is new_client
            orch.dashboard_state.notify.assert_not_called()
        else:
            gate.assert_not_called()
            dispatch.assert_not_called()
            ((args, _kw),) = [
                (c.args, c.kwargs) for c in orch.dashboard_state.notify.call_args_list
            ]
            assert args[1] == "Slack: message not delivered"

    @pytest.mark.asyncio
    async def test_a_failed_reconnect_notices_a_twice_delivered_message_once(self):
        # Slack delivers a mention as message and app_mention: the owner gets one
        # undelivered notice for it, not one per delivery.
        orch = _make_orch()
        orch.dashboard_state = MagicMock()
        orch.slack = None
        orch._slack_client_lost = True
        seen = ev.SeenCache()
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.code_channel_gate", new_callable=AsyncMock) as gate:
                with patch("kiro_crew.slack.events.is_bound_code_channel", return_value=True):
                    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                        for _delivery in range(2):
                            await ev._route_message(orch, _event(text="go"), seen)
                        await _drain(orch)
        gate.assert_not_called()
        assert orch.dashboard_state.notify.call_count == 1

    @pytest.mark.parametrize(
        ("text", "thread_ts"),
        [("!stop", None), ("<@UBOT123> !stop", None), ("!stop", "99.0")],
        ids=["plain", "mention-copy-first", "in-a-thread"],
    )
    @pytest.mark.asyncio
    async def test_a_failed_reconnect_still_stops_a_bound_code_channel(self, text, thread_ts):
        # !stop needs no Slack client: with none after a failed reconnect it
        # still stops the bound session (the Stop button's own rules), and is
        # not turned into an undelivered notice -- whether the plain message
        # copy of a mention arrives first, or it was typed in a thread.
        orch = _make_orch()
        orch.dashboard_state = MagicMock()
        orch.slack = None
        orch._slack_client_lost = True
        event = _event(text=text)
        if thread_ts:
            event["thread_ts"] = thread_ts
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch(
                "kiro_crew.slack.code_channels.routing.stop_from_channel",
                new_callable=AsyncMock,
            ) as stop:
                with patch("kiro_crew.slack.events.is_bound_code_channel", return_value=True):
                    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                        await ev._route_message(orch, event, ev.SeenCache())
                        await _drain(orch)
        stop.assert_awaited_once()
        assert stop.await_args.args[2] == "U_OWNER"
        orch.dashboard_state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_failed_reconnect_never_quotes_an_unauthorized_sender(self):
        # The undelivered notice quotes the message to the owner: a sender the
        # route did not admit goes on to the code-channel gate instead.
        from kiro_crew.slack.code_channels.routing import DROP

        orch = _make_orch()
        orch.dashboard_state = MagicMock()
        orch.slack = None
        orch._slack_client_lost = True
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=False):
            with patch(
                "kiro_crew.slack.events.code_channel_gate",
                new_callable=AsyncMock,
                return_value=DROP,
            ) as gate:
                with patch("kiro_crew.slack.events.is_bound_code_channel", return_value=True):
                    with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                        await ev._route_message(orch, _event(text="leak this text"), ev.SeenCache())
                        await _drain(orch)
        gate.assert_awaited_once()
        orch.dashboard_state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_reconnect_mid_route_keeps_the_code_channel_on_its_client(self):
        # Reconnect clears orch.slack while the route awaits the sender lookup:
        # the code-channel gate and dispatch still use the client the route
        # started with, so the gate cannot misread the channel and drop it.
        orch = _make_orch()
        read_with = orch.slack

        async def _reconnect_during_lookup(_sender: str) -> dict:
            orch.slack = None
            orch._slack_reconnecting = True
            return {}

        orch.slack.get_user_info = AsyncMock(side_effect=_reconnect_during_lookup)
        gate, dispatch = await self._route_code_channel_message(orch)
        assert gate.await_args.kwargs["slack"] is read_with
        assert dispatch.await_args.kwargs["slack"] is read_with

    @pytest.mark.asyncio
    async def test_no_client_outside_a_reconnect_dispatches_as_before(self):
        # Without a reconnect in progress, a missing client holds nothing.
        from kiro_crew.slack import events_queue as eq

        orch = _make_orch()
        orch.slack = None
        orch._slack_reconnecting = False
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                    await ev._route_message(orch, _event(), ev.SeenCache())
                    await _drain(orch)
        hm.assert_awaited_once()
        assert orch not in eq._held_while_slack_down


class TestRouteMessageNativeDrain:
    @pytest.mark.asyncio
    async def test_native_done_callback_drains_session_queue(self):
        orch = _make_orch()
        queued = [("101.0", "next up", {"channel": "C1"})]
        orch.sessions.dequeue = MagicMock(side_effect=lambda _k: queued.pop(0) if queued else None)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock):
                with patch(
                    "kiro_crew.slack.events._dispatch_queued", new_callable=AsyncMock
                ) as dispatch:
                    await ev._route_message(orch, _event(), ev.SeenCache())
                    await _drain(orch)
                    await _drain(orch)
        dispatch.assert_awaited_once_with(
            orch, "100.0", "101.0", "next up", {"channel": "C1"}, slack=orch.slack
        )
        assert queued == []

    @pytest.mark.asyncio
    async def test_native_done_callback_drain_failure_is_logged(self, caplog):
        orch = _make_orch()
        orch.sessions.dequeue = MagicMock(side_effect=RuntimeError("queue corrupt"))
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock):
                with caplog.at_level("ERROR", logger="kiro_crew.slack.events"):
                    await ev._route_message(orch, _event(), ev.SeenCache())
                    await _drain(orch)
        assert any("_on_done drain failed" in r.message for r in caplog.records)

    @pytest.mark.asyncio
    async def test_native_drain_falls_back_to_pending_queue(self):
        orch = _make_orch()
        orch.sessions.dequeue = MagicMock(return_value=None)
        orch._pending_queue = {"100.0": [("101.0", "pending", {"channel": "D1"})]}
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock):
                with patch(
                    "kiro_crew.slack.events._dispatch_queued", new_callable=AsyncMock
                ) as dispatch:
                    await ev._route_message(orch, _event(), ev.SeenCache())
                    await _drain(orch)
                    await _drain(orch)
        dispatch.assert_awaited_once()
        assert "100.0" not in orch._pending_queue


class TestRouteMessageEnterpriseAndObserve:
    @pytest.mark.asyncio
    async def test_enterprise_origin_mismatch_rejects(self, _mock_sel, _real_sel):
        orch = _history_orch()
        ctx = MagicMock()
        ctx.return_value.slack_gate.check_message_origin.return_value = False
        with patch("kiro_crew.slack.events.current_context", ctx):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, _event(), ev.SeenCache())
        hm.assert_not_called()
        assert _mock_sel.log_api_access.call_args.kwargs["error"] == "enterprise_origin_mismatch"
        assert _audit_rows(_real_sel, "slack.message") == [
            ("U_OWNER", "denied", "enterprise_origin_mismatch")
        ]
        assert _history_texts(orch) == []

    @pytest.mark.asyncio
    async def test_observe_records_history_then_drops_plain_message(self, _mock_sel, _real_sel):
        orch = _history_orch(dm_activation=ACTIVATION_OBSERVE)
        seen = ev.SeenCache()
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, _event(), seen)
        hm.assert_not_called()
        orch.channel_history.push.assert_called_once()
        assert "activation=observe" in _mock_sel.log_api_access.call_args.kwargs["error"]
        assert _history_texts(orch) == ["hello"]
        assert "activation=observe" in _audit_rows(_real_sel, "slack.message")[-1][2]
        # Dropped before the dedup, so a later mention of the same ts still runs.
        assert seen.check("100.0") is False

    @pytest.mark.asyncio
    async def test_observe_processes_mention(self):
        orch = _history_orch(dm_activation=ACTIVATION_OBSERVE)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(
                    orch, _event(text="<@BOT1> hi"), ev.SeenCache(), is_mention=True
                )
                await _drain(orch)
        hm.assert_awaited_once()
        # Observe mode pushed history up-front, so the post-activation push is skipped.
        assert orch.channel_history.push.call_count == 1
        assert _history_texts(orch) == ["<@BOT1> hi"]

    @pytest.mark.asyncio
    async def test_observe_follows_active_thread(self):
        orch = _make_orch(dm_activation=ACTIVATION_OBSERVE)
        orch.sessions.has_session = MagicMock(return_value=True)
        seen = ev.SeenCache()
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, _event(thread_ts="99.0"), seen)
                await _drain(orch)
        orch.sessions.has_session.assert_any_call("99.0")
        hm.assert_awaited_once()
        assert hm.await_args[0][3] == "hello"
        # Followed past the activation gate, so the dedup cache now holds its ts.
        assert seen.check("100.0") is True

    @pytest.mark.asyncio
    async def test_observe_skips_history_for_unauthorized_sender(self):
        orch = _make_orch(dm_activation=ACTIVATION_OBSERVE)
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=False) as allowed:
            with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
                await ev._route_message(orch, _event(), ev.SeenCache())
        allowed.assert_any_call("U_OWNER")
        orch.channel_history.push.assert_not_called()
        hm.assert_not_called()


class TestRouteMessageTempCleanup:
    @pytest.mark.asyncio
    async def test_missing_temp_image_does_not_raise_on_cleanup(self, tmp_path):
        orch = _make_orch()
        ghost = tmp_path / "already-gone.png"
        # The cleanup walks past the missing file and still removes the one on disk.
        present = tmp_path / "still-here.png"
        present.write_bytes(b"\x89PNG")
        files = [{"mimetype": "image/png", "url_private": "https://x.invalid/a.png"}]
        with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
            with patch("kiro_crew.slack.events.stt_available", return_value=False):
                with patch(
                    "kiro_crew.slack.events.process_slack_files",
                    new_callable=AsyncMock,
                    return_value=([str(ghost), str(present)], []),
                ):
                    with patch(
                        "kiro_crew.slack.events.handle_message", new_callable=AsyncMock
                    ) as hm:
                        await ev._route_message(
                            orch, _event(text="see", files=files), ev.SeenCache()
                        )
                        await _drain(orch)
        hm.assert_awaited_once()
        assert str(ghost) in hm.await_args[0][3]
        assert not present.exists()


class TestDispatchQueued:
    @pytest.mark.asyncio
    async def test_temp_paths_are_unlinked_after_the_turn(self, tmp_path):
        orch = _make_orch()
        img = tmp_path / "queued.png"
        img.write_bytes(b"\x89PNG")
        kwargs = {"channel": "D1", "thread_ts": None, "image_temp_paths": [str(img)]}
        with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
            await ev._dispatch_queued(orch, "100.0", "101.0", "queued text", kwargs)
        hm.assert_awaited_once()
        assert not img.exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_transport", [False, True])
    async def test_pre_ingestion_message_travels_to_the_handler(self, use_transport):
        orch = _make_orch(use_transport=use_transport)
        kwargs = {
            "channel": "D1",
            "spool_text": "look",
            "spool_attachments": 1,
            "spool_attachment_names": ("shot.png",),
        }
        target = "handle_message_transport" if use_transport else "handle_message"
        with patch(f"kiro_crew.slack.events.{target}", new_callable=AsyncMock) as hm:
            with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                await ev._dispatch_queued(orch, "100.0", "101.0", "look\n/tmp/x.png", kwargs)
        assert hm.await_args.kwargs["spool_text"] == "look"
        assert hm.await_args.kwargs["spool_attachments"] == 1
        assert hm.await_args.kwargs["spool_attachment_names"] == ("shot.png",)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("use_transport", [False, True])
    async def test_the_voice_memo_signal_travels_to_the_handler(self, use_transport):
        orch = _make_orch(use_transport=use_transport)
        kwargs = {"channel": "D1", "had_voice_input": True}
        target = "handle_message_transport" if use_transport else "handle_message"
        with patch(f"kiro_crew.slack.events.{target}", new_callable=AsyncMock) as hm:
            with patch.object(KiroCrewConfig, "load", return_value=KiroCrewConfig()):
                await ev._dispatch_queued(orch, "100.0", "101.0", "spoken", kwargs)
        assert hm.await_args.kwargs["had_voice_input"] is True

    @pytest.mark.asyncio
    async def test_missing_temp_path_is_tolerated(self, tmp_path):
        orch = _make_orch()
        # A missing path must not stop the cleanup of the ones still on disk.
        present = tmp_path / "still-here.png"
        present.write_bytes(b"\x89PNG")
        kwargs = {
            "channel": "D1",
            "image_temp_paths": [str(tmp_path / "nope.png"), str(present)],
        }
        with patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as hm:
            await ev._dispatch_queued(orch, "100.0", "101.0", "queued text", kwargs)
        hm.assert_awaited_once()
        assert hm.await_args[0][3] == "queued text"
        assert not present.exists()
        orch.slack.remove_reaction.assert_awaited_once_with("D1", "101.0", "hourglass_flowing_sand")


class TestHandleStatus:
    @pytest.mark.asyncio
    async def test_reports_stats_summary_with_identity_line(self):
        respond = AsyncMock()
        with patch("kiro_crew.slack.events.Stats") as stats:
            stats.return_value.summary.return_value = "turns: 3"
            await ev._handle_status(_make_orch(), "U_OWNER", "", respond)
        assert respond.call_args[0][0].startswith("turns: 3")


class TestHandleSlashRespondBlocks:
    @pytest.mark.asyncio
    async def test_blocks_are_forwarded_in_the_response_body(self):
        orch = _make_orch()
        posted: list[dict] = []
        blocks = [{"type": "divider"}]

        async def _handler(o, caller, args, respond):
            await respond("with blocks", blocks=blocks)

        ev.register_slash_command("zzcovblocks", _handler, "coverage probe")
        try:
            payload = {
                "command": "/kirocrew",
                "user_id": "U_OWNER",
                "text": "zzcovblocks",
                "response_url": "https://hooks.example.invalid/x",
            }
            with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
                with _capture_respond(posted):
                    await ev._handle_slash(orch, payload)
                    await _drain(orch)
        finally:
            ev.SLASH_REGISTRY.pop("zzcovblocks", None)
        assert posted[0]["blocks"] == blocks
        assert posted[0]["response_type"] == "ephemeral"

    @pytest.mark.asyncio
    async def test_without_response_url_nothing_is_posted(self):
        orch = _make_orch()
        posted: list[dict] = []

        async def _handler(o, caller, args, respond):
            await respond("dropped")

        ev.register_slash_command("zzcovnourl", _handler, "coverage probe")
        try:
            payload = {"command": "/kirocrew", "user_id": "U_OWNER", "text": "zzcovnourl"}
            with patch("kiro_crew.slack.events.is_allowed_user", return_value=True):
                with _capture_respond(posted, response_url=""):
                    await ev._handle_slash(orch, payload)
                    await _drain(orch)
        finally:
            ev.SLASH_REGISTRY.pop("zzcovnourl", None)
        assert posted == []
