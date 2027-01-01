"""A reply still running when ``/new`` is sent keeps its context notices to itself.

``/new`` (``!new`` on Discord) moves the chat to a fresh conversation while the
old reply keeps running. That reply then ends on the OLD conversation: its
end-of-turn context check reads the old session's usage, while the chat it would
post to and the once-per-conversation warning flag (``ConversationState``'s
awaiting flag, also the recycle warning's latch) belong to the fresh one.

Each channel is driven through its real dispatcher: ``handle_message``, its turn
path, the real turn driver and ``_maybe_notice``, with the dispatcher's own
``ConversationState``. The wire (the channel client), the session manager (its
ACP provider and its usage reading) and the message builder are this suite's
fakes. The provider holds
the old reply (or its hard-threshold compaction) until the scenario releases
it, and usage is read per session key, so the old and the fresh conversation
can be told apart.

* ``soft``: the old reply, past the soft threshold, posts nothing after the
  new-session reply; the fresh conversation, equally full, is warned once.
* ``recycle``: the same for a recycle backend inside its warning band.
* ``hard`` (the six channels with their own hard-threshold compaction): no
  "compacted automatically" for the old session, which is still compacted; the
  fresh conversation's own hard turn is announced once.
* ``new-during-hard-compaction``: ``/new`` while the old compaction runs; no
  notice once it ends, and the old session was compacted once.
* ``fresh-warned-first-then-old-ends-hard``: the fresh conversation is warned
  first; the old reply ending past hard leaves that warning spent, so the fresh
  conversation is not warned again.

* ``no-new`` (the control, the same with or without the fix): two turns past
  the soft threshold and no ``/new``; one warning.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import pytest

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.config.sections import CONTEXT_WARN_MARGIN_PCT
from kiro_crew.messaging.queue_drain import reset_drains

#: Bound, in seconds, on every wait the scenario releases itself.
BOUND = 30.0
#: The recycle backend's restart threshold (``session.autocompact_pct``).
RECYCLE_AT = 70.0
SOFT_PCT = 85.0
HARD_PCT = 96.0
RECYCLE_PCT = RECYCLE_AT - CONTEXT_WARN_MARGIN_PCT / 2
#: A backend Crew recycles at the threshold instead of compacting.
RECYCLE_BACKEND = "deepseek"

WITH_HARD = ("feishu", "imessage", "teams", "webex", "wecom", "weixin")
CASES = (
    "soft",
    "recycle",
    "hard",
    "new-during-hard-compaction",
    "fresh-warned-first-then-old-ends-hard",
)
HARD_CASES = ("hard", "new-during-hard-compaction", "fresh-warned-first-then-old-ends-hard")

# ---------------------------------------------------------------------------
# The provider, the usage readings and the held reply
# ---------------------------------------------------------------------------


@dataclass
class Backend:
    """What the fake ACP side knows: the held gates, the usage per key, the compactions."""

    old_pct: float = 0.0
    fresh_pct: float = 0.0
    recycle: bool = False
    hold_reply: bool = False
    hold_compact: bool = False
    #: Session keys in the order their first turn asked for a provider.
    keys: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    compactions: list[str] = field(default_factory=list)
    providers: dict[str, Any] = field(default_factory=dict)
    replying: asyncio.Event = field(default_factory=asyncio.Event)
    release_reply: asyncio.Event = field(default_factory=asyncio.Event)
    compacting: asyncio.Event = field(default_factory=asyncio.Event)
    release_compact: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def old(self) -> str:
        return self.keys[0]

    def usage(self, key: str) -> float:
        self.reads.append(key)
        if not self.keys or key == self.keys[0]:
            return self.old_pct
        return self.fresh_pct

    def provider(self, key: str, inner: Any) -> "HeldProvider":
        if key not in self.providers:
            if key not in self.keys:
                self.keys.append(key)
            self.providers[key] = HeldProvider(self, key, inner)
        return self.providers[key]


class HeldProvider:
    """A provider whose first reply and first compaction can be held by the scenario.

    Anything the scenario does not model is answered by the channel's own fake
    (*inner*), so each channel's turn path sees the provider surface it expects.
    """

    supports_steer = True

    def __init__(self, backend: Backend, key: str, inner: Any) -> None:
        self._backend = backend
        self._key = key
        self._inner = inner
        self.manual_compact_unsupported_backend = RECYCLE_BACKEND if backend.recycle else None
        self.steered: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def has_active_turn(self) -> bool:
        return True

    async def steer(self, text: str, **_kw: Any) -> bool:
        self.steered.append(text)
        return True

    async def stream(self, *_a: Any, **_kw: Any) -> Any:
        backend = self._backend
        if backend.hold_reply and self._key == backend.old and not backend.replying.is_set():
            backend.replying.set()
            await asyncio.wait_for(backend.release_reply.wait(), BOUND)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="answer")
        yield AcpEvent(kind=EVENT_COMPLETE)

    async def compact(self, *_focus: str) -> None:
        backend = self._backend
        backend.compactions.append(self._key)
        if backend.hold_compact and self._key == backend.old and not backend.compacting.is_set():
            backend.compacting.set()
            await asyncio.wait_for(backend.release_compact.wait(), BOUND)

    async def wait_for_compaction(self, timeout: float = 0.0) -> dict:
        return {"type": "completed", "summary": ""}

    async def cancel(self, *_a: Any, **_kw: Any) -> str:
        return "acked"


def _per_key(base: type, backend: Backend, inner: Callable[[], Any]) -> type:
    """*base* (a channel's session fake) with its provider and usage read per session key."""

    class _PerKey(base):  # type: ignore[valid-type,misc]
        async def get_or_create(self, key: str, *_a: Any, **_kw: Any) -> Any:
            is_new = key not in backend.providers
            return backend.provider(key, inner()), is_new, False

        def get_provider(self, key: str) -> Any:
            return backend.providers.get(key)

        def has_session(self, key: str) -> bool:
            return key in backend.providers

        def check_context_usage(self, key: str, provider: Any) -> float:
            return backend.usage(key)

        def effective_autocompact_pct(self, key: str) -> float:
            return RECYCLE_AT

        def compact_wait_budget_secs(self) -> float:
            return 1.0

        def get_agent_selection(self, key: str) -> tuple[str, str]:
            return "template", ""

        def reserve_generation(self, key: str) -> None:
            return None

    return _PerKey


def _turn_sessions(backend: Backend) -> Any:
    """The session manager the shared turn pipeline drives, for the channels that use it."""
    from webex_dispatch_helpers import FakeProvider, FakeSessions

    class _Sessions(_per_key(FakeSessions, backend, lambda: FakeProvider([]))):  # type: ignore[misc]
        def find_mirror_sessions(self, link: Any, *, inbound_only: bool = False) -> list:
            return []

        def inbound_mirror_owners(self, link: Any) -> dict[str, bool]:
            return dict.fromkeys(self.find_mirror_sessions(link, inbound_only=True), False)

        def is_mirror_paused(self, key: str, *, origin: bool = False) -> bool:
            return False

        def list_sessions(self) -> list[str]:
            return sorted(backend.providers)

    return _Sessions(FakeProvider([]))


class _Ctx:
    """The context builder: the message goes to the provider as written."""

    def __init__(self) -> None:
        from webex_dispatch_helpers import FakeHooks

        self.hooks = FakeHooks()

    def build_message(self, text: str, *_a: Any, **_kw: Any) -> Any:
        return (text, None)


# ---------------------------------------------------------------------------
# One chat per channel: its real dispatcher, and every text its wire carried
# ---------------------------------------------------------------------------


@dataclass
class Chat:
    send: Callable[[str], Awaitable[Any]]
    texts: Callable[[], list[str]]
    new: str = "/new"


def _discord(backend: Backend, tmp: Path) -> Chat:
    from discord_helpers import FakeProvider, FakeSessions, _dispatcher, _inbound

    d, client, _ = _dispatcher({"u1"})
    d.sessions = _per_key(FakeSessions, backend, FakeProvider)()
    return Chat(
        lambda text: d.handle_message(_inbound(text)),
        lambda: [str(text) for text, _components in client.sent],
        new="!new",
    )


def _feishu(backend: Backend, tmp: Path) -> Chat:
    from test_feishu_dispatch import FakeClient, _dispatcher, _inbound

    client = FakeClient()
    d = _dispatcher(_turn_sessions(backend), _Ctx(), client)
    return Chat(
        lambda text: d.handle_message(_inbound(text)), lambda: [c for _m, c in client.replies]
    )


def _imessage(backend: Backend, tmp: Path) -> Chat:
    from test_imessage_dispatch import HANDLE, FakeClient, _cfg, _inbound

    from kiro_crew.imessage.transport import IMessageTransport
    from kiro_crew.imessage.transport_dispatch import IMessageDispatcher

    d = IMessageDispatcher(
        sessions=_turn_sessions(backend), ctx_builder=_Ctx(), cfg=_cfg(), conv_log=None
    )
    client = FakeClient()
    d.client = client
    # The live roster the turn's admission re-check reads.
    d.transport = IMessageTransport(client, allowed_handles=[HANDLE])
    return Chat(lambda text: d.handle_message(_inbound(text)), lambda: list(client.sent))


def _teams(backend: Backend, tmp: Path) -> Chat:
    from test_teams_midturn import _EMAIL, _cfg, _Client, _inbound

    from kiro_crew.teams.transport_dispatch import TeamsDispatcher

    d = TeamsDispatcher(
        sessions=_turn_sessions(backend), ctx_builder=_Ctx(), cfg=_cfg(), allowed_emails={_EMAIL}
    )
    client = _Client()
    d.client = client
    return Chat(
        lambda text: d.handle_message(_inbound(text)), lambda: [c for _v, c, _u in client.sent]
    )


def _telegram(backend: Backend, tmp: Path) -> Chat:
    from telegram_helpers import FakeProvider, FakeSessions, _dispatcher, _dm

    d, client, _ = _dispatcher({7})
    d.sessions = _per_key(FakeSessions, backend, FakeProvider)()
    return Chat(
        lambda text: d.handle_message(_dm(text)),
        lambda: [str(sent[0]) for sent in client.sent] + [str(r[0]) for r in client.rich_sent],
    )


def _webex(backend: Backend, tmp: Path) -> Chat:
    from webex_dispatch_helpers import FakeClient, _dispatcher, _inbound

    client = FakeClient()
    d = _dispatcher(_turn_sessions(backend), _Ctx(), client)
    return Chat(lambda text: d.handle_message(_inbound(text)), lambda: [m for _r, m in client.sent])


def _wecom(backend: Backend, tmp: Path) -> Chat:
    from test_wecom_dispatch import FakeClient, _dispatcher, _inbound

    client = FakeClient()
    d = _dispatcher(_turn_sessions(backend), _Ctx(), client)
    return Chat(
        lambda text: d.handle_message(_inbound(text)),
        lambda: [c for _u, c in client.pushed] + [f["content"] for f in client.frames],
    )


def _weixin(backend: Backend, tmp: Path) -> Chat:
    from test_weixin_dispatch import FakeCfg, FakeClient, _msg

    from kiro_crew.messaging.driver import APPROVAL_AUTO
    from kiro_crew.weixin.client import ContextTokenStore, TypingTicketCache
    from kiro_crew.weixin.transport_dispatch import WeixinDispatcher

    d = WeixinDispatcher(
        sessions=_turn_sessions(backend),
        ctx_builder=_Ctx(),
        cfg=FakeCfg(),
        account_id="acct1",
        ctx_store=ContextTokenStore(str(tmp)),
        typing_cache=TypingTicketCache(),
        approval_mode=APPROVAL_AUTO,
    )
    client = FakeClient()
    d.client = client
    return Chat(lambda text: d.handle_message(_msg(text)), lambda: [m["text"] for m in client.sent])


CHANNELS: dict[str, Callable[[Backend, Path], Chat]] = {
    "discord": _discord,
    "feishu": _feishu,
    "imessage": _imessage,
    "teams": _teams,
    "telegram": _telegram,
    "webex": _webex,
    "wecom": _wecom,
    "weixin": _weixin,
}


def _notice(text: str) -> str | None:
    """The name of the context notice *text* is, or of the new-session reply."""
    lowered = text.lower()
    if "this backend can't compact" in lowered or "当前后端无法压缩" in text:
        return "recycle"
    if "compacted automatically" in lowered or "已自动压缩" in text:
        return "compacted"
    if "context is getting long" in lowered or "对话上下文已较长" in text:
        return "soft"
    if "new conversation started" in lowered or "started a fresh conversation" in lowered:
        return "new"
    if "已开始新对话" in text:
        return "new"
    return None


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------


def _backend(case: str) -> Backend:
    if case == "recycle":
        return Backend(old_pct=RECYCLE_PCT, fresh_pct=RECYCLE_PCT, recycle=True, hold_reply=True)
    if case == "hard":
        return Backend(old_pct=HARD_PCT, fresh_pct=HARD_PCT, hold_reply=True)
    if case == "new-during-hard-compaction":
        return Backend(old_pct=HARD_PCT, fresh_pct=SOFT_PCT, hold_compact=True)
    if case == "fresh-warned-first-then-old-ends-hard":
        return Backend(old_pct=HARD_PCT, fresh_pct=SOFT_PCT, hold_reply=True)
    return Backend(old_pct=SOFT_PCT, fresh_pct=SOFT_PCT, hold_reply=case != "no-new")


async def _within(awaitable: Any) -> Any:
    return await asyncio.wait_for(awaitable, BOUND)


async def run_scenario(channel: str, case: str, tmp: Path) -> dict:
    """Drive *case* on *channel*: the notices the chat got after each step, by name."""
    backend = _backend(case)
    chat = CHANNELS[channel](backend, tmp)
    steps: dict[str, list[str]] = {}
    before: Counter[str] = Counter()

    def _step(name: str) -> None:
        nonlocal before
        counts = Counter(n for n in map(_notice, chat.texts()) if n is not None)
        steps[name] = sorted((counts - before).elements())
        before = counts

    if case == "no-new":
        await _within(chat.send("hello"))
        _step("first-turn")
        await _within(chat.send("again"))
        _step("second-turn")
        return _timeline(backend, steps)

    held = backend.compacting if backend.hold_compact else backend.replying
    old = asyncio.ensure_future(chat.send("hello"))
    waiting = asyncio.ensure_future(held.wait())
    try:
        await _within(asyncio.wait({old, waiting}, return_when=asyncio.FIRST_COMPLETED))
        assert held.is_set(), f"{channel}: the old reply never reached its held step"
        _step("before-new")
        await _within(chat.send(chat.new))
        _step("new")
        if case == "fresh-warned-first-then-old-ends-hard":
            await _within(chat.send("fresh first"))
            _step("fresh-first")
        backend.release_reply.set()
        backend.release_compact.set()
        await _within(asyncio.shield(old))
        _step("old-ends")
        await _within(chat.send("on the fresh conversation"))
        _step("fresh-turn")
    finally:
        backend.release_reply.set()
        backend.release_compact.set()
        for task in (old, waiting):
            if not task.done():
                task.cancel()
        await asyncio.gather(old, waiting, return_exceptions=True)
    return _timeline(backend, steps)


def _timeline(backend: Backend, steps: dict[str, list[str]]) -> dict:
    old = backend.keys[0] if backend.keys else ""
    return {
        "steps": steps,
        "compactions": len(backend.compactions),
        "old_compactions": backend.compactions.count(old),
        "old_usage_read": bool(old) and old in backend.reads,
    }


def _cases(*, control: bool) -> list[tuple[str, str]]:
    return [
        (channel, case)
        for channel in sorted(CHANNELS)
        for case in (("no-new",) if control else CASES)
        if case not in HARD_CASES or channel in WITH_HARD
    ]


# ---------------------------------------------------------------------------
# The matrix
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_drains() -> Any:
    """A pending drain retry is process-wide; never inherit or leave one."""
    reset_drains()
    yield
    reset_drains()


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize(("channel", "case"), _cases(control=False))
async def test_context_notices_stay_with_their_conversation(
    channel: str, case: str, tmp_path: Path
) -> None:
    got = await run_scenario(channel, case, tmp_path)
    steps = got["steps"]
    assert got["old_usage_read"], f"{channel}: the old turn never read its usage: {got}"
    assert steps["new"] == ["new"], got
    assert steps["old-ends"] == [], f"{channel}: the old reply spoke to the fresh chat: {got}"
    if case == "fresh-warned-first-then-old-ends-hard":
        assert steps["fresh-first"] == ["soft"], got
        assert steps["fresh-turn"] == [], f"{channel}: the fresh chat was warned twice: {got}"
        return
    expected = {"recycle": "recycle", "hard": "compacted"}.get(case, "soft")
    assert steps["fresh-turn"] == [expected], f"{channel}: the fresh chat's own notice: {got}"
    if case in ("hard", "new-during-hard-compaction"):
        assert got["old_compactions"] == 1, f"{channel}: the old session was not compacted: {got}"


@pytest.mark.asyncio
@pytest.mark.timeout(60)
@pytest.mark.parametrize(("channel", "case"), _cases(control=True))
async def test_a_chat_without_new_is_warned_once(channel: str, case: str, tmp_path: Path) -> None:
    got = await run_scenario(channel, case, tmp_path)
    assert got["steps"] == {"first-turn": ["soft"], "second-turn": []}, f"{channel}: {got}"
