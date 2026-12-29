"""Tests for the Teams transport dispatch (turn bookkeeping, commands,
threshold notices) against the shared TurnDriver, with fully mocked
sessions/provider/context."""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from image_destination_helpers import md_image_dest
from tapped_option_helpers import quick_prompt_cr  # noqa: F401
from tapped_option_helpers import BODY, LABEL, recording_builder

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.messaging.link import legacy_dashboard_mirror_key
from kiro_crew.messaging.session_resume import RoutingDecision
from kiro_crew.session_allocation import SessionClosingError
from kiro_crew.teams.client import TeamsInbound
from kiro_crew.teams.transport_dispatch import TeamsDispatcher


class FakeProvider:
    supports_steer = True

    def __init__(self, events: list) -> None:
        self._events = events
        self.compacted = False
        self.compact_result: dict = {"type": "completed", "summary": ""}
        self.steered: list = []
        self.active_turn = True

    def has_active_turn(self) -> bool:
        return self.active_turn

    async def steer(self, text: str, *, origin: str = "user") -> bool:
        self.steered.append(text)
        return True

    async def stream(self, message: str):
        for ev in self._events:
            yield ev

    async def approve_tool(self, rid) -> None:
        pass

    async def reject_tool(self, rid) -> None:
        pass

    async def compact(self) -> None:
        self.compacted = True

    async def wait_for_compaction(self, timeout: float = 0.0) -> dict:
        return self.compact_result


class FakeSessions:
    def __init__(self, provider, *, is_new=True, raise_on_get=None, ctx_pct=0.0, acquire=True):
        self._p = provider
        self._is_new = is_new
        self._raise = raise_on_get
        self._ctx_pct = ctx_pct
        self._acquire = acquire
        self.released: list = []
        self.successes: list = []
        self.failures: list = []
        self.acquired: list = []
        self.channels: list = []
        self.last_agent = None
        self._busy = False
        # `closing` mirrors SessionManager._closing so begin_turn refuses the
        # dispatch the way the real gate does after close_all.
        self.closing = False
        self.begin_turns = 0
        # Mid-turn queue + dashboard-mirror surface the dispatcher now uses.
        self.queues: dict[str, list] = {}
        self.cleared: list = []
        self.mirror_links: dict = {}
        self.opt_outs: dict = {}
        self.locked = False
        self.reserved_generations: list[str] = []

    # -- dashboard mirror -------------------------------------------------
    def mirror_opt_out(self, key) -> bool:
        return bool(self.opt_outs.get(key))

    def set_mirror_opt_out(self, key, value) -> None:
        self.opt_outs[key] = value

    def get_mirror_link(self, key):
        return self.mirror_links.get(key)

    def set_mirror_link(self, key, link, *, reason="") -> None:
        self.mirror_links[key] = link

    def clear_mirror_link(self, key, *, reason="") -> bool:
        return self.mirror_links.pop(key, None) is not None

    def clear_older_mirror_spelling(self, key, *, reason="") -> bool:
        return self.clear_mirror_link(legacy_dashboard_mirror_key(key), reason=reason)

    def is_mirror_paused(self, key, *, origin=False) -> bool:
        return False

    def batched_save(self):
        return contextlib.nullcontext()

    # -- mid-turn queue ---------------------------------------------------
    def enqueue(self, key, msg_ts, text, *, force=False, **kwargs) -> bool:
        if not force and not self._busy:
            return False
        self.queues.setdefault(key, []).append((msg_ts, text, kwargs))
        return True

    def dequeue(self, key):
        queue = self.queues.get(key) or []
        return queue.pop(0) if queue else None

    def clear_queue(self, key, owned_by=None) -> None:
        self.cleared.append(key)
        self.queues.pop(key, None)

    async def get_or_create(self, key, *, agent, channel_id, start_priority=None):
        self.last_agent = agent
        if self._raise is not None:
            raise self._raise
        return self._p, self._is_new, False

    def begin_turn(self, key):
        """The real manager's synchronous pre-dispatch closing gate."""
        self.begin_turns += 1
        if self.closing:
            raise SessionClosingError("SessionManager is closing")

    async def set_channel(self, key, cid) -> None:
        self.channels.append((key, cid))

    def release(self, key) -> None:
        self.released.append(key)

    def record_success(self, key) -> None:
        self.successes.append(key)

    async def record_failure(self, key) -> None:
        self.failures.append(key)

    def check_context_usage(self, key, provider) -> float:
        return self._ctx_pct

    def get_provider(self, key):
        return self._p

    async def try_acquire(self, key) -> bool:
        self.acquired.append(key)
        return self._acquire

    #: True models a session the Kiro account check flagged: ``try_acquire``
    #: refuses it while it stays registered.
    retiring = False

    def is_retiring(self, key) -> bool:
        return self.retiring

    def has_session(self, key) -> bool:
        return self._p is not None

    async def aflush(self) -> None:
        # The resume release flushes the session map before it reports success; a
        # double without this correctly surfaces as a release FAILURE.
        return None

    def clear_mirror_links_at(self, link, *, reason: str = "") -> list:
        return []

    def find_mirror_sessions(self, link, *, inbound_only: bool = False) -> list:
        # No resumed dashboard session in these tests, so routing is a no-op. Present
        # because Teams routes EVERY message through the resume resolver.
        return []

    def inbound_mirror_owners(self, link) -> dict[str, bool]:
        return dict.fromkeys(self.find_mirror_sessions(link, inbound_only=True), False)

    def is_busy(self, key) -> bool:
        return self._busy

    def reserve_generation(self, session_key: str) -> None:
        self.reserved_generations.append(session_key)

    def max_generation(self, bucket: str) -> int:
        return -1

    def compact_wait_budget_secs(self) -> float:
        """The real manager's resolved ``session.compact_wait_secs`` (unset: 300 s)."""
        return 300.0


class _GateResult:
    def __init__(self, action: str = "") -> None:
        self.action = action


class FakeHooks:
    auto_approve_subagent_spawn = False

    def on_tool_call(self, title, **kw):
        return _GateResult("")


class FakeCtx:
    def __init__(self) -> None:
        self.hooks = FakeHooks()

    # Names only the kwargs it asserts on and takes ``**kw`` for the rest: the
    # shared pipeline owns the call shape, so a fake that pins every kwarg
    # breaks on any field the pipeline later forwards, without that field
    # having anything to do with this channel. Mirrors the pipeline's own fake.
    def build_message(self, text, is_new, key, *, channel_id, agent, resumed, runtime_source, **kw):
        assert runtime_source == "teams"
        return (text, None)


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.typing: list[tuple[str, str]] = []
        self._n = 0

    async def send_message(self, conversation_id: str, content: str, service_url: str) -> str:
        self.sent.append((conversation_id, content, service_url))
        self._n += 1
        return f"MSG{self._n}"

    async def send_typing(self, conversation_id: str, service_url: str) -> None:
        self.typing.append((conversation_id, service_url))


class FakeConvLog:
    def __init__(self) -> None:
        self.appended: list[tuple[str, str, str]] = []
        self.titles: dict[str, str] = {}

    def append(self, key, role, text, agent=None, mid=None, ingested_images=()) -> None:
        self.appended.append((key, role, text))

    def set_title(self, key, title) -> None:
        self.titles[key] = title


def _cfg(default_agent: str = "", approval_mode: str = "interactive"):
    return SimpleNamespace(
        agent=SimpleNamespace(default_agent=default_agent, approval_mode=approval_mode),
        teams=SimpleNamespace(hard_threshold_pct=95.0, soft_threshold_pct=80.0),
        messaging=SimpleNamespace(
            dm_scope="per-channel-peer",
            idle_reset_minutes=0,
            daily_reset_hour=-1,
            queue_mode="steer",
        ),
    )


def _dispatcher(sessions, ctx, client, *, conv_log=None, agent=None, cfg=None):
    d = TeamsDispatcher(
        sessions=sessions,
        ctx_builder=ctx,
        cfg=cfg or _cfg(),
        agent=agent,
        conv_log=conv_log,
        approval_mode="interactive",
    )
    d.client = client
    return d


_EMAIL = "kyle@example.com"
_SVC = "https://smba.trafficmanager.net/"


#: What the Teams client attaches to EVERY rich-text message: a ``text/html`` copy
#: of the body. It carries no file, and the ingest skips it as a duplicate of
#: ``text`` -- so it must not make the message look like an upload either.
_BODY_ECHO = {"contentType": "text/html", "content": "<p>/help</p>"}

#: A one-pixel PNG: real leading bytes, so the ingest's signature check accepts it.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)

#: A genuine personal-chat upload, which the ingest fetches.
_FILE_UPLOAD = {
    "contentType": "application/vnd.microsoft.teams.file.download.info",
    "name": "log.txt",
    "content": {"downloadUrl": "https://contoso.sharepoint.com/dl", "fileType": "txt"},
}


def _inbound(
    text: str = "hello", email: str = _EMAIL, *, attachments: list | None = None
) -> TeamsInbound:
    return TeamsInbound(
        conversation_id="CONV",
        conversation_type="personal",
        service_url=_SVC,
        text=text,
        user_email=email,
        aad_object_id="aad-1",
        activity_id="act-1",
        attachments=list(attachments or []),
    )


class TestTurn:
    @pytest.mark.asyncio
    async def test_text_turn_bookkeeping(self) -> None:
        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="hi there"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        sessions = FakeSessions(provider)
        client = FakeClient()
        conv = FakeConvLog()
        d = _dispatcher(sessions, FakeCtx(), client, conv_log=conv)

        await d.handle_message(_inbound("hello"))

        key = d._session_key(_EMAIL)
        assert any(content == "hi there" for (_, content, _) in client.sent)
        assert client.typing == [("CONV", _SVC)]  # typing indicator at start
        assert sessions.successes == [key]
        assert sessions.released == [key]
        assert (key, "user", "hello") in conv.appended
        assert (key, "assistant", "hi there") in conv.appended

    @pytest.mark.asyncio
    async def test_a_picture_row_names_a_copy_kept_with_the_session(
        self, tmp_path, monkeypatch
    ) -> None:
        """The user row names a stored copy, not the temp file the turn deletes."""
        from kiro_crew.chat_attachments import attachments_dir
        from kiro_crew.history import ConversationLog

        monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
        downloaded: list[str] = []

        class _PictureClient(FakeClient):
            async def download_inbound_file(self, url, dest, *, authenticated=False) -> None:
                downloaded.append(dest)
                with open(dest, "wb") as fh:
                    fh.write(_PNG)

        log = ConversationLog(base_dir=tmp_path / "sessions")
        provider = FakeProvider([AcpEvent(kind=EVENT_COMPLETE)])
        d = _dispatcher(FakeSessions(provider), FakeCtx(), _PictureClient(), conv_log=log)
        picture = {"contentType": "image/png", "contentUrl": f"{_SVC}img/1", "name": "shot.png"}

        await d.handle_message(_inbound("look", attachments=[picture]))

        key = d._session_key(_EMAIL)
        path = log._path(key)
        rows = log.read_messages(key)
        user_text = next(row["content"] for row in rows if row.get("role") == "user")
        store = attachments_dir(path.parent, path.stem)
        assert store.is_dir(), user_text
        (stored,) = store.iterdir()
        stored_dest = str(stored).replace(os.sep, "/")
        assert user_text.splitlines() == ["look", f"![image]({md_image_dest(stored_dest)})"]
        assert downloaded and not os.path.exists(downloaded[0])

    @pytest.mark.asyncio
    async def test_agent_resolves_to_kirocrew_when_unset(self) -> None:
        provider = FakeProvider([AcpEvent(kind=EVENT_COMPLETE)])
        sessions = FakeSessions(provider)
        d = _dispatcher(sessions, FakeCtx(), FakeClient(), cfg=_cfg(default_agent=""))
        await d.handle_message(_inbound("hi"))
        assert sessions.last_agent == "kirocrew"

    @pytest.mark.asyncio
    async def test_cold_start_failure_finalizes_and_skips_release(self) -> None:
        provider = FakeProvider([AcpEvent(kind=EVENT_COMPLETE)])
        sessions = FakeSessions(provider, raise_on_get=RuntimeError("boom"))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("hi"))  # must not raise

        assert sessions.released == []
        assert sessions.failures == []

    @pytest.mark.asyncio
    async def test_soft_threshold_notice_separate_and_unpersisted(self) -> None:
        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        sessions = FakeSessions(provider, ctx_pct=85.0)
        client = FakeClient()
        conv = FakeConvLog()
        d = _dispatcher(sessions, FakeCtx(), client, conv_log=conv)

        await d.handle_message(_inbound("hello"))

        assert any("/compact" in content for (_, content, _) in client.sent)
        assistant_texts = [t for (_, role, t) in conv.appended if role == "assistant"]
        assert assistant_texts == ["answer"]

    @pytest.mark.asyncio
    async def test_hard_threshold_forces_compaction(self) -> None:
        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        sessions = FakeSessions(provider, ctx_pct=96.0)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("hello"))

        assert provider.compacted is True
        assert any("compacted" in content for (_, content, _) in client.sent)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["failed", "timeout"])
    async def test_hard_threshold_unsuccessful_compaction_posts_no_notice(self, kind) -> None:
        # wait_for_compaction() reports these as a returned type, not an
        # exception: announcing "compacted automatically" would be false.
        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        provider.compact_result = {"type": kind, "summary": ""}
        sessions = FakeSessions(provider, ctx_pct=96.0)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("hello"))

        assert provider.compacted is True
        assert not any("compacted" in content for (_, content, _) in client.sent)

    @pytest.mark.asyncio
    async def test_hard_threshold_declines_silently_on_auto_managed_backend(self) -> None:
        # No /compact to dispatch and no notice: the backend compacts on its
        # own as context fills.
        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        provider.manual_compact_unsupported_backend = "kas"
        sessions = FakeSessions(provider, ctx_pct=96.0)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("hello"))

        assert provider.compacted is False
        assert not any("compacted" in content for (_, content, _) in client.sent)

    @pytest.mark.asyncio
    async def test_soft_nudge_suppressed_on_auto_managed_backend(self) -> None:
        # The nudge advises /compact, which this backend refuses — it compacts
        # on its own, so there is nothing for the user to act on.
        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        provider.manual_compact_unsupported_backend = "kas"
        sessions = FakeSessions(provider, ctx_pct=85.0)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("hello"))

        assert not any("/compact" in content for (_, content, _) in client.sent)

    @pytest.mark.asyncio
    @pytest.mark.usefixtures("quick_prompt_cr")
    async def test_an_option_chip_sends_its_quick_prompt_label_as_written(self, tmp_path) -> None:
        """A chip label the model wrote never loads a quick prompt; typed, it does."""
        from kiro_crew.teams.cards import KIND_OPTION
        from kiro_crew.teams.renderer import TeamsRenderer
        from kiro_crew.teams.transport import TEAMS_CAPABILITIES

        class _CardClient(FakeClient):
            async def send_card(self, conversation_id, card, service_url) -> str:
                return "card-1"

            async def update_card(self, conversation_id, activity_id, card, service_url) -> bool:
                return True

        provider = FakeProvider(
            [AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"), AcpEvent(kind=EVENT_COMPLETE)]
        )
        client = _CardClient()
        builder = recording_builder(tmp_path)
        d = _dispatcher(FakeSessions(provider), builder, client)
        key = d._session_key(_EMAIL)
        renderer = TeamsRenderer(client, "CONV", _SVC, TEAMS_CAPABILITIES, session_key=key)
        renderer._option_nonce = "n9"
        renderer._option_labels = [LABEL, "no"]
        d._active_renderers[key] = renderer
        chip = {"kc": KIND_OPTION, "nonce": "n9", "index": 0, "label": "x"}

        await d._handle_card_action(dataclasses.replace(_inbound(""), card_value=chip))
        assert builder.requests() == [LABEL]

        await d.handle_message(_inbound(LABEL))
        assert BODY in builder.built[-1]


class TestCommands:
    @pytest.mark.asyncio
    async def test_closed_admission_spools_new_before_reset(self, monkeypatch) -> None:
        sessions = FakeSessions(FakeProvider([]))
        sessions.reserve_inbound_callback = lambda: None  # type: ignore[attr-defined]
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)
        spool = AsyncMock(return_value=True)
        monkeypatch.setattr("kiro_crew.messaging.dispatch.spool_refused_turn", spool)

        await d.handle_message(_inbound("/new"))

        assert client.sent == []
        assert d._conv.current_gen(_EMAIL) == 0
        route = spool.await_args.kwargs["route"]
        assert spool.await_args.kwargs["channel_type"] == "teams"
        assert route.conversation_id == "CONV"
        assert route.text == "/new"
        assert route.user_id == _EMAIL
        assert route.message_id == "act-1"

    @pytest.mark.asyncio
    async def test_closed_admission_counts_only_files_as_dropped(self, monkeypatch) -> None:
        """The restart notice says "N attachment(s) are not carried over": the body
        echo is not one of them, a real upload is."""
        sessions = FakeSessions(FakeProvider([]))
        sessions.reserve_inbound_callback = lambda: None  # type: ignore[attr-defined]
        d = _dispatcher(sessions, FakeCtx(), FakeClient())
        spool = AsyncMock(return_value=True)
        monkeypatch.setattr("kiro_crew.messaging.dispatch.spool_refused_turn", spool)

        await d.handle_message(_inbound("hello", attachments=[_BODY_ECHO]))
        await d.handle_message(_inbound("hello", attachments=[_BODY_ECHO, _FILE_UPLOAD]))

        dropped = [call.kwargs["route"].attachments_dropped for call in spool.await_args_list]
        assert dropped == [0, 1]
        names = [call.kwargs["route"].attachment_names for call in spool.await_args_list]
        assert names == [(), ("log.txt",)]

    @pytest.mark.asyncio
    async def test_closed_admission_never_spools_a_restricted_resumed_session(
        self, monkeypatch
    ) -> None:
        sessions = FakeSessions(FakeProvider([]))
        sessions.reserve_inbound_callback = lambda: None  # type: ignore[attr-defined]
        d = _dispatcher(sessions, FakeCtx(), FakeClient())
        d._session_resume.route = AsyncMock(
            return_value=RoutingDecision(resumed_key="dashboard:restricted")
        )
        d._session_restricted = AsyncMock(side_effect=lambda key: key == "dashboard:restricted")
        spool = AsyncMock(return_value=True)
        monkeypatch.setattr("kiro_crew.messaging.dispatch.spool_refused_turn", spool)

        await d.handle_message(_inbound("keep this private"))

        spool.assert_not_awaited()
        d._session_restricted.assert_awaited()

    @pytest.mark.asyncio
    async def test_new_bumps_gen_and_acks(self) -> None:
        sessions = FakeSessions(FakeProvider([]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/new"))

        assert client.sent == [("CONV", "✅ Started a fresh conversation.", _SVC)]
        assert d._conv.current_gen(_EMAIL) == 1
        assert sessions.reserved_generations == [d._session_key(_EMAIL)]
        assert sessions.successes == []

    @pytest.mark.asyncio
    async def test_help_command(self) -> None:
        sessions = FakeSessions(FakeProvider([]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/help"))

        assert len(client.sent) == 1
        assert "/compact" in client.sent[0][1]
        assert sessions.successes == []

    @pytest.mark.asyncio
    async def test_help_with_only_the_body_echo_attached_is_a_command(self) -> None:
        """The Teams client attaches a ``text/html`` copy of every rich-text
        message, so a gate deciding on the raw attachment list sees an upload on
        every typed ``/help`` and hands it to the model as a prompt. The echo
        carries no file; the command must be intercepted."""
        sessions = FakeSessions(FakeProvider([]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/help", attachments=[_BODY_ECHO]))

        assert len(client.sent) == 1, "the command list must come back, not a model answer"
        assert "/compact" in client.sent[0][1]
        assert sessions.begin_turns == 0, "a command never starts a turn"
        assert sessions.successes == []

    @pytest.mark.asyncio
    async def test_new_with_only_the_body_echo_attached_rotates(self) -> None:
        """The same echo must not stop ``/new`` from rotating the conversation."""
        sessions = FakeSessions(FakeProvider([]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(
            _inbound("/new", attachments=[{**_BODY_ECHO, "content": "<p>/new</p>"}])
        )

        assert client.sent == [("CONV", "✅ Started a fresh conversation.", _SVC)]
        assert d._conv.current_gen(_EMAIL) == 1
        assert sessions.begin_turns == 0

    @pytest.mark.asyncio
    async def test_help_with_a_real_file_attached_still_reaches_the_agent(
        self, monkeypatch
    ) -> None:
        """A message carrying a FILE is never a command: its text is a caption, and
        "/stop here is the log" must not cancel the turn and drop the file. The body
        echo beside the upload changes nothing about that."""
        sessions = FakeSessions(FakeProvider([]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)
        ingested: list[list] = []

        async def _no_fetch(_client, raw):
            from kiro_crew.messaging.attachments import IngestResult

            ingested.append(list(raw))
            return IngestResult()

        monkeypatch.setattr(
            "kiro_crew.teams.transport_dispatch.process_teams_attachments", _no_fetch
        )

        await d.handle_message(_inbound("/help", attachments=[_BODY_ECHO, _FILE_UPLOAD]))

        assert sessions.begin_turns == 1, "the caption and its file go to the agent"
        assert ingested == [[_BODY_ECHO, _FILE_UPLOAD]]
        assert not any("/compact" in content for (_, content, _) in client.sent)

    @pytest.mark.asyncio
    async def test_compact_command(self) -> None:
        provider = FakeProvider([])
        sessions = FakeSessions(provider)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/compact"))

        key = d._session_key(_EMAIL)
        assert provider.compacted is True
        assert sessions.acquired == [key]
        assert sessions.released == [key]
        assert client.sent == [("CONV", "🗜️ Context compacted.", _SVC)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kind", "reply"),
        [
            ("failed", "⚠️ Compaction failed — please try again."),
            ("timeout", "⚠️ Compaction timed out."),
        ],
    )
    async def test_compact_command_reports_an_unsuccessful_result(self, kind, reply) -> None:
        provider = FakeProvider([])
        provider.compact_result = {"type": kind, "summary": ""}
        sessions = FakeSessions(provider)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/compact"))

        key = d._session_key(_EMAIL)
        assert sessions.released == [key]
        assert client.sent == [("CONV", reply, _SVC)]

    @pytest.mark.asyncio
    async def test_compact_declined_on_auto_managed_backend(self) -> None:
        # A backend that cannot serve /compact gets the informational reply and
        # compact() is NEVER dispatched.
        provider = FakeProvider([])
        provider.manual_compact_unsupported_backend = "kas"
        sessions = FakeSessions(provider)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/compact"))

        key = d._session_key(_EMAIL)
        assert provider.compacted is False
        assert sessions.released == [key]  # the acquired semaphore is handed back
        assert any("manages compaction automatically" in content for (_, content, _) in client.sent)

    @pytest.mark.asyncio
    async def test_compact_none_capability_preserves_dispatch(self) -> None:
        # The ABC's None (supported) default keeps the existing dispatch.
        provider = FakeProvider([])
        provider.manual_compact_unsupported_backend = None
        sessions = FakeSessions(provider)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("/compact"))

        assert provider.compacted is True

    @pytest.mark.asyncio
    async def test_stable_session_key_per_user(self) -> None:
        sessions = FakeSessions(FakeProvider([]))
        d = _dispatcher(sessions, FakeCtx(), FakeClient())
        assert d._session_key(_EMAIL) == d._session_key(_EMAIL)


class TestInboundGovernance:
    @pytest.mark.asyncio
    async def test_inbound_dropped_when_channels_policy_denies(self, monkeypatch) -> None:
        # A host-profile deny of the `channels` member `teams` must drop the
        # message before any session work or reply — the per-message recheck
        # that catches a policy tightened after connect (startup gate only
        # blocks CONNECTING).
        async def _deny(_member: str) -> bool:
            return False

        # Patched on messaging.dispatch: the gate moved into the shared
        # pipeline, and the teams dispatcher's own early check calls the
        # ``inbound_permitted`` wrapper, which resolves
        # ``channel_inbound_permitted`` from ``dispatch_admission``'s globals at call time --
        # so this one patch covers both the channel-side and pipeline gates.
        monkeypatch.setattr("kiro_crew.messaging.dispatch.channel_inbound_permitted", _deny)
        provider = FakeProvider([AcpEvent(kind=EVENT_COMPLETE)])
        sessions = FakeSessions(provider)
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client)

        await d.handle_message(_inbound("hello"))

        assert client.sent == []
        assert sessions.acquired == []
        assert sessions.successes == []
        assert sessions.released == []


# ── /agent (show and switch the conversation's agent) ──


def _agent_roster():
    from kiro_crew.agent_discovery import AgentInfo

    return [
        AgentInfo(name="beta", filename="beta.json", description="", model=""),
        AgentInfo(
            name="kirocrew-worker",
            filename="kirocrew-worker.json",
            description="",
            model="",
            kirocrew_owned=True,
        ),
    ]


class TestAgentCommand:
    @pytest.mark.asyncio
    async def test_agent_name_switches_the_next_turn(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.telegram.transport_dispatch.list_agents", _agent_roster)
        sessions = FakeSessions(FakeProvider([AcpEvent(kind=EVENT_COMPLETE)]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client, cfg=_cfg(default_agent=""))
        await d.handle_message(_inbound("/agent beta"))
        assert any("Agent set to `beta`" in content for _, content, _ in client.sent)
        await d.handle_message(_inbound("hi"))
        assert sessions.last_agent == "beta"

    @pytest.mark.asyncio
    async def test_internal_agent_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr("kiro_crew.telegram.transport_dispatch.list_agents", _agent_roster)
        sessions = FakeSessions(FakeProvider([AcpEvent(kind=EVENT_COMPLETE)]))
        client = FakeClient()
        d = _dispatcher(sessions, FakeCtx(), client, cfg=_cfg(default_agent=""))
        await d.handle_message(_inbound("/agent kirocrew-worker"))
        assert any("No agent named" in content for _, content, _ in client.sent)
        await d.handle_message(_inbound("hi"))
        assert sessions.last_agent == "kirocrew"
