"""A replayed claude compaction leaves none of its notices in the channel's reply.

The shared pipeline replays a turn that a throttled automatic compaction
abandoned INTO THE SAME renderer, and that attempt has already written the
claude adapter's notices ("Compacting...", "Compacting failed: <reason>") as
text. Right before the replay the pipeline asks the renderer to take that text
back (``Renderer.retract_text``), so the reply is the replay's answer alone.

Driven through the real ``ChannelTurns`` into renderers that buffer the whole
reply (iMessage, Weixin, Feishu, Teams) and ones that show it live (WhatsApp's
edited bubble, WeCom's stream frames, Webex's status frame). Each asserts what
the person ends up reading, that the notices still show while the compaction
runs, and that they stay when nothing is replayed. A last check reads the
source: every renderer of a channel that replays defines its own take-back.
"""

from __future__ import annotations

import asyncio
import importlib
import re
import time
from pathlib import Path
from typing import Any, Callable

import pytest
from channel_turn_fakes import (
    FakeSessions,
    RecordingRenderer,
    ScriptedProvider,
    answer,
    compaction_status,
    complete,
    text,
    tool_call,
)
from channel_turns_helpers import governance_fixture  # noqa: F401
from channel_turns_helpers import published_fixture  # noqa: F401
from channel_turns_helpers import spooled_fixture  # noqa: F401
from channel_turns_helpers import _answer, _asker, _turns
from source_corpus import src_root
from test_feishu_renderer import FakeClient as FeishuClient
from test_feishu_renderer import _renderer as feishu_renderer
from test_imessage_renderer import FakeClient as IMessageClient
from test_imessage_renderer import _renderer as imessage_renderer
from test_signal_renderer import FakeClient as SignalClient
from test_signal_renderer import _renderer as signal_renderer
from test_teams_renderer import _FakeClient as TeamsClient
from test_teams_renderer import _renderer as teams_renderer
from test_webex_renderer import FakeClient as WebexClient
from test_wecom_renderer import FakeClient as WeComClient
from test_weixin_dispatch import FakeClient as WeixinClient
from test_whatsapp_turn_renderer import CAPS as WHATSAPP_CAPS
from test_whatsapp_turn_renderer import _pair as whatsapp_pair
from test_whatsapp_turn_renderer import settle

from kiro_crew.acp.types import EVENT_TEXT_CHUNK, STOP_REASON_COMPACTION_FAILED, AcpEvent
from kiro_crew.messaging.dispatch import (
    _COMPACTION_FAILED_RETRIES,
    DISCORD_DRIFT,
    Drift,
    Verdict,
)
from kiro_crew.messaging.renderer import Renderer
from kiro_crew.webex.renderer import WebexRenderer
from kiro_crew.webex.transport import WEBEX_CAPABILITIES
from kiro_crew.wecom.renderer import _STREAM_MAX_AGE_S, WeComRenderer
from kiro_crew.wecom.transport import WECOM_CAPABILITIES
from kiro_crew.weixin.client import ContextTokenStore
from kiro_crew.weixin.transport import WEIXIN_CAPABILITIES
from kiro_crew.weixin.turn_renderer import WeixinRenderer
from kiro_crew.whatsapp.turn_renderer import WhatsAppRenderer

_FAILED = "Compacting failed: rate limit exceeded"


def _notice(chunk: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TEXT_CHUNK, text=chunk, control_notice=True)


def _abandoned(*after: Any, transient: bool = True) -> ScriptedProvider:
    """A claude attempt whose automatic compaction fails (throttled when *transient*)."""
    return ScriptedProvider(
        [
            compaction_status("started"),
            _notice("Compacting...\n\n"),
            compaction_status("failed"),
            _notice(f"{_FAILED}\n\n"),
            *after,
            complete(STOP_REASON_COMPACTION_FAILED),
        ],
        transient=transient,
    )


class _LiveWhatsApp(WhatsAppRenderer):
    """WhatsApp's renderer with each live flush run to the end before the next event.

    The flush is throttled and single-flight; settling it after every chunk (and
    opening the throttle, as the streaming tests do) makes what the bubble showed
    mid-turn a fact of the test rather than of the scheduler.
    """

    async def on_text_chunk(self, text: str) -> None:
        self._last_edit_at = 0.0
        await super().on_text_chunk(text)
        await settle(self)


class _IMessage:
    def __init__(self, tmp_path: Path) -> None:
        self.client = IMessageClient()
        self.renderer = imessage_renderer(self.client)

    def screen(self) -> list[str]:
        return list(self.client.sent)


class _Signal:
    def __init__(self, tmp_path: Path) -> None:
        self.client = SignalClient()
        self.renderer = signal_renderer(self.client)

    def screen(self) -> list[str]:
        return [text for _recipient, text in self.client.sent]


class _WhatsApp:
    def __init__(self, tmp_path: Path) -> None:
        self.transport, self.client = whatsapp_pair()
        self.renderer = _LiveWhatsApp(
            self.transport, self.client, "chat@s.whatsapp.net", WHATSAPP_CAPS
        )

    def screen(self) -> list[str]:
        """Every bubble's text as it stands at the end: its send, then its edits."""
        bubbles = {f"ID{n}": body for n, (_jid, body) in enumerate(self.transport.sent, start=1)}
        for message_id, body in self.client.edits:
            bubbles[message_id] = body
        return list(bubbles.values())

    def shown_mid_turn(self) -> list[str]:
        """Everything put on screen, final or not."""
        return [body for _jid, body in self.transport.sent] + [b for _m, b in self.client.edits]


class _LiveWebex(WebexRenderer):
    """Webex's renderer with its status-frame throttle open for every chunk."""

    async def on_text_chunk(self, text: str) -> None:
        self._last_status = 0.0
        await super().on_text_chunk(text)


class _Webex:
    def __init__(self, tmp_path: Path) -> None:
        self.client = WebexClient()
        self.renderer = _LiveWebex(self.client, "ROOM", WEBEX_CAPABILITIES)

    def screen(self) -> list[str]:
        bubbles = {f"MSG{n}": body for n, (_room, body) in enumerate(self.client.sent, start=1)}
        for message_id, _room, body in self.client.edits:
            bubbles[message_id] = body
        return [b for m, b in bubbles.items() if m not in self.client.deleted]

    def shown_mid_turn(self) -> list[str]:
        return [body for _r, body in self.client.sent] + [b for _m, _r, b in self.client.edits]


class _LiveWeCom(WeComRenderer):
    """WeCom's renderer with its frame throttle open for every chunk."""

    async def on_text_chunk(self, text: str) -> None:
        self._last_send = 0.0
        await super().on_text_chunk(text)


class _WeCom:
    def __init__(self, tmp_path: Path) -> None:
        self.client = WeComClient()
        self.renderer = _LiveWeCom(self.client, "rq1", "https://resp.url", WECOM_CAPABILITIES)

    def screen(self) -> list[str]:
        """Each bubble's last frame (a frame replaces its bubble), then any fallback."""
        bubbles = {frame["stream_id"]: frame["content"] for frame in self.client.frames}
        return list(bubbles.values()) + [body for _url, body in self.client.replies]

    def shown_mid_turn(self) -> list[str]:
        return [frame["content"] for frame in self.client.frames]


class _Feishu:
    def __init__(self, tmp_path: Path) -> None:
        self.client = FeishuClient()
        self.renderer = feishu_renderer(self.client)

    def screen(self) -> list[str]:
        return [body for _mid, body in self.client.replies]


class _TeamsClient(TeamsClient):
    """The Teams fake, plus the in-place rewrite its progress message is finished with."""

    def __init__(self) -> None:
        super().__init__()
        self.updates: list[tuple[str, str]] = []

    async def update_message(self, conversation_id, activity_id, content, service_url) -> bool:
        self.updates.append((activity_id, content))
        return True


class _Teams:
    def __init__(self, tmp_path: Path) -> None:
        self.client = _TeamsClient()
        self.renderer = teams_renderer(self.client)

    def screen(self) -> list[str]:
        """Every message as it stands at the end: its send, then its rewrites."""
        messages = {f"mid-{n}": body for n, body in enumerate(self.client.sent, start=1)}
        for activity_id, body in self.client.updates:
            messages[activity_id] = body
        return list(messages.values())


class _Weixin:
    def __init__(self, tmp_path: Path) -> None:
        self.client = WeixinClient()
        self.renderer = WeixinRenderer(
            self.client,
            "userA",
            WEIXIN_CAPABILITIES,
            ctx_store=ContextTokenStore(str(tmp_path)),
            account_id="acct1",
        )

    def screen(self) -> list[str]:
        return [sent["text"] for sent in self.client.sent]


_SURFACES = [
    pytest.param(_IMessage, id="buffered-imessage"),
    pytest.param(_Signal, id="buffered-signal"),
    pytest.param(_Weixin, id="buffered-weixin"),
    pytest.param(_Feishu, id="buffered-feishu"),
    pytest.param(_Teams, id="buffered-teams"),
    pytest.param(_WhatsApp, id="live-whatsapp"),
    pytest.param(_Webex, id="live-webex-status"),
    pytest.param(_WeCom, id="live-wecom-stream"),
]
_LIVE = [s for s in _SURFACES if str(s.id).startswith("live-")]


def _run(surface: Any, *providers: ScriptedProvider) -> Any:
    sessions = FakeSessions(*providers)
    return _answer(_turns(sessions), renderer=surface.renderer)


@pytest.mark.parametrize("make", _SURFACES)
def test_a_replayed_compaction_shows_only_the_answer(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    outcome = _run(surface, _abandoned(), ScriptedProvider(answer("the reply")))

    assert outcome.verdict is Verdict.ANSWERED
    assert surface.screen() == ["the reply"]


@pytest.mark.parametrize("make", _LIVE)
def test_a_live_surface_still_shows_the_notices_while_the_compaction_runs(
    make, tmp_path: Path
) -> None:
    surface = make(tmp_path)

    _run(surface, _abandoned(), ScriptedProvider(answer("the reply")))

    assert any(_FAILED in body for body in surface.shown_mid_turn()), surface.shown_mid_turn()
    assert surface.screen() == ["the reply"]


@pytest.mark.parametrize("make", _SURFACES)
def test_a_failure_that_is_not_replayed_keeps_its_notices(make, tmp_path: Path) -> None:
    surface = make(tmp_path)
    replay = ScriptedProvider(answer("must not run"))

    _run(surface, _abandoned(transient=False), replay)

    assert replay.prompts == []
    assert any(_FAILED in body for body in surface.screen()), surface.screen()


@pytest.mark.parametrize("make", _SURFACES)
def test_every_retry_used_leaves_one_set_of_notices(make, tmp_path: Path) -> None:
    surface = make(tmp_path)
    attempts = [_abandoned() for _ in range(_COMPACTION_FAILED_RETRIES + 1)]

    _run(surface, *attempts)

    assert all(a.prompts == ["hi"] for a in attempts)
    assert sum(body.count(_FAILED) for body in surface.screen()) == 1, surface.screen()


@pytest.mark.parametrize("make", _SURFACES)
def test_notices_then_a_tool_call_are_not_replayed_and_stay(make, tmp_path: Path) -> None:
    surface = make(tmp_path)
    replay = ScriptedProvider(answer("must not run"))

    _run(surface, _abandoned(tool_call()), replay)

    assert replay.prompts == []
    assert any(_FAILED in body for body in surface.screen()), surface.screen()


@pytest.mark.parametrize("make", _SURFACES)
def test_a_replay_that_writes_no_text_shows_none_of_the_notices(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    _run(surface, _abandoned(), ScriptedProvider([complete()]))

    assert not any("Compacting" in body for body in surface.screen()), surface.screen()


@pytest.mark.parametrize("make", _SURFACES)
def test_a_turn_with_no_compaction_is_unchanged(make, tmp_path: Path) -> None:
    surface = make(tmp_path)

    outcome = _run(surface, ScriptedProvider([text("the "), text("reply"), complete()]))

    assert outcome.verdict is Verdict.ANSWERED
    assert surface.screen() == ["the reply"]


class _AgingWeCom(_LiveWeCom):
    """WeCom's renderer whose bubble ages out as the failure notice arrives."""

    async def on_text_chunk(self, text: str) -> None:
        if text.startswith("Compacting failed"):
            self._stream_opened_at = time.monotonic() - _STREAM_MAX_AGE_S - 1.0
        await super().on_text_chunk(text)


def test_a_notice_a_rotation_carried_stays_and_the_answer_arrives_whole(tmp_path: Path) -> None:
    """Text in a bubble a rotation sealed cannot be taken back, and its offsets stay."""
    surface = _WeCom(tmp_path)
    surface.client = WeComClient()
    surface.renderer = _AgingWeCom(surface.client, "rq1", "https://resp.url", WECOM_CAPABILITIES)

    _run(surface, _abandoned(), ScriptedProvider(answer("the reply")))

    bubbles = surface.screen()
    assert len(bubbles) == 2, bubbles
    assert bubbles[0].startswith("Compacting..."), bubbles
    assert bubbles[-1].endswith("the reply"), bubbles


def _replaying_channels() -> list[str]:
    """The channels whose dispatcher runs the shared pipeline WITH its replay.

    Read from each ``transport_dispatch.py``: a dispatcher that calls
    ``drive_turn`` or ``ChannelTurns`` replays unless the drift it passes holds
    ``NO_COMPACTION_RECOVERY``. The only named drift is Discord's.
    """
    channels = []
    for path in sorted(src_root().glob("*/transport_dispatch.py")):
        source = path.read_text(encoding="utf-8")
        if "drive_turn(" not in source and "ChannelTurns(" not in source:
            continue
        drifts = set(re.findall(r"\bdrift=([A-Za-z_]+)", source))
        assert drifts <= {"DISCORD_DRIFT"}, (path, drifts)
        if drifts and Drift.NO_COMPACTION_RECOVERY in DISCORD_DRIFT:
            continue
        channels.append(path.parent.name)
    return channels


def _renderers_of(channel: str) -> list[type]:
    importlib.import_module(f"kiro_crew.{channel}.transport_dispatch")
    found, todo = [], list(Renderer.__subclasses__())
    while todo:
        cls = todo.pop()
        todo.extend(cls.__subclasses__())
        if cls.__module__.startswith(f"kiro_crew.{channel}."):
            found.append(cls)
    return found


@pytest.mark.parametrize("channel", _replaying_channels())
def test_every_renderer_of_a_replaying_channel_takes_its_text_back(channel: str) -> None:
    renderers = _renderers_of(channel)

    assert renderers, f"no renderer found for {channel}"
    assert all("retract_text" in cls.__dict__ for cls in renderers), renderers


def test_a_take_back_that_fails_still_lets_the_replay_answer(tmp_path: Path) -> None:
    """Taking the notices back is display only: its failure costs the notices, not the turn."""
    surface = _IMessage(tmp_path)

    async def _fails() -> None:
        raise RuntimeError("display step failed")

    surface.renderer.retract_text = _fails  # type: ignore[method-assign]

    outcome = _run(surface, _abandoned(), ScriptedProvider(answer("the reply")))

    assert outcome.verdict is Verdict.ANSWERED
    assert surface.screen()[-1].endswith("the reply"), surface.screen()


class _BlockingTakeBack(RecordingRenderer):
    """A renderer whose take-back waits on the network: an event the test opens."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.retracted = 0

    async def retract_text(self) -> None:
        self.retracted += 1
        self.entered.set()
        await self.release.wait()


def _replay_around_a_blocked_take_back(
    during: Callable[[FakeSessions], None],
) -> tuple[Any, _BlockingTakeBack, ScriptedProvider]:
    """One abandoned attempt and its replay; *during* runs while the take-back waits."""
    replay = ScriptedProvider(answer("the reply"))
    sessions = FakeSessions(_abandoned(), replay)
    renderer = _BlockingTakeBack()

    async def _arrive() -> None:
        await renderer.entered.wait()
        during(sessions)
        renderer.release.set()

    async def _main() -> Any:
        arrival = asyncio.create_task(_arrive())
        try:
            return await asyncio.wait_for(
                _turns(sessions).answer(_asker(), "hi", renderer), timeout=30
            )
        except asyncio.TimeoutError as exc:
            raise AssertionError(
                "the turn never finished after the take-back was released"
            ) from exc
        finally:
            arrival.cancel()

    return asyncio.run(_main()), renderer, replay


def _stop(sessions: FakeSessions) -> None:
    sessions.stop_gen += 1


def _new_conversation(sessions: FakeSessions) -> None:
    sessions.max_gen += 1


@pytest.mark.parametrize("arrives", [_stop, _new_conversation], ids=["stop", "new"])
def test_a_stop_or_new_during_the_take_back_leaves_the_replay_unstarted(arrives) -> None:
    outcome, renderer, replay = _replay_around_a_blocked_take_back(arrives)

    assert renderer.retracted == 1
    assert replay.prompts == [], "the stopped message was sent to the model"
    assert outcome.verdict is Verdict.ABANDONED
    assert [d.stop_reason for d in renderer.done] == [STOP_REASON_COMPACTION_FAILED]


def test_a_take_back_with_no_stop_still_replays_and_answers() -> None:
    outcome, renderer, replay = _replay_around_a_blocked_take_back(lambda _sessions: None)

    assert renderer.retracted == 1
    assert replay.prompts == ["hi"]
    assert outcome.verdict is Verdict.ANSWERED
