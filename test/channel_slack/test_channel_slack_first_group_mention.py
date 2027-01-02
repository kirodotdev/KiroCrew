"""The first mention in a new group DM on a Slack app two Bots share, in both orders
Slack may send its two copies (``app_mention``, then the typed ``message.mpim``; or the
typed copy first).

Each half runs the real code: the Socket Mode feed's journal and key check
(``SocketFeed.take_envelope``), the Slack server's queue (``create_server``'s inbox,
with its hearing and routing) and the gateway's delivery step (``boot``'s ``prepare``,
reached through the host's ``deliver`` gate).
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from kiro_crew.testing.wait import async_wait_until

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import BOT_USER, FakeSlack, serve  # noqa: E402

pytestmark = pytest.mark.xdist_group("slack_listen_server")

GROUP = "G0NEWGRP"
TS = "1800000000.000100"
TEXT = f"<@{BOT_USER}> hello from the group"
#: momo takes direct messages (group DMs go to it); lego takes every channel.
MOMO = {"v": 1, "direct_messages": "everyone", "channels": "none"}
LEGO = {
    "v": 1,
    "direct_messages": "nobody",
    "channels": [{"channel": "all", "hear": "all_messages"}],
}
ORDERS = {
    "mention-first": ("app_mention", "message"),
    "typed-first": ("message", "app_mention"),
}


def _envelope(kind: str) -> dict[str, Any]:
    event: dict[str, Any] = {
        "type": kind,
        "channel": GROUP,
        "ts": TS,
        "user": "U_ANA",
        "text": TEXT,
    }
    if kind == "message":
        event["channel_type"] = "mpim"  # ``app_mention`` names no kind
    return {"event": event}


def _journal(
    tmp_path: Path, order: tuple[str, str]
) -> tuple[Any, list[bool], list[dict[str, Any]]]:
    """The real feed after Slack's two copies arrive in *order*: the feed, whether each
    copy was taken as new, and the rows it journaled."""
    from slack_sdk.web import WebClient

    from kirocrew_channel_slack.socket_feed import SocketFeed

    seen: list[bool] = []
    feed = SocketFeed(
        "xapp-test",
        WebClient(token="xoxb-test"),
        BOT_USER,
        tmp_path / "j.jsonl",
        0,
        lambda event, /, **kw: seen.append(kw["new"]) if event == "socket_event" else None,
    )
    feed.web = SimpleNamespace()  # type: ignore[assignment]
    for kind in order:
        feed.take_envelope("events_api", _envelope(kind), "socket")
    rows = [json.loads(line) for line in (tmp_path / "j.jsonl").read_text().splitlines()]
    return feed, seen, rows


@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS.keys())
def test_the_later_copy_is_dropped_as_the_same_message(
    order: tuple[str, str], tmp_path: Path
) -> None:
    feed, seen, rows = _journal(tmp_path, order)
    assert seen == [True, False]  # one message: the second copy has the first's key
    assert len(rows) == 1
    # The typed copy teaches the feed the kind either way; only a row journaled from
    # the typed copy carries it.
    assert feed.conv_types[GROUP] == "mpim"
    stored = rows[0]["message"].get("channel_type", "")
    assert stored == ("" if order[0] == "app_mention" else "mpim")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    slack = FakeSlack("xoxb-fake")
    monkeypatch.setattr(slack, "poll", lambda offset, timeout: FakeSlack.poll(slack, offset, 0.1))
    srv = serve(slack)
    try:
        yield slack
    finally:
        srv.shutdown()
        srv.server_close()


def _shared_server(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, feed: Any
) -> Any:
    """The Slack server for momo and lego on one app, reading *feed*'s learned kinds.

    The queue reads the fake's ``events.poll``: the real feed runs only against
    slack.com, so its journal rows are handed over through the fake, and the server's
    own ``feed`` is pointed at it, as on real Slack."""
    from kirocrew_channel_slack import server as slack_server

    built: list[Any] = []

    class Seen(slack_server.Inbox):  # type: ignore[name-defined]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(slack_server, "Inbox", Seen)
    slack_server.create_server(
        {
            "SLACK_API_BASE": fake.base + "/api/",
            "SLACK_BOT_TOKEN": "xoxb-fake",
            "SLACK_BOT_USER_ID": BOT_USER,
            "CHANNEL_STATE_DIR": str(tmp_path / "server"),
            "CHANNEL_ACTION_KEYS": json.dumps({"a1": "momo", "a2": "lego"}),
            "CHANNEL_EVENT_KEYS": json.dumps({"e1": "momo", "e2": "lego"}),
            "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": [], "lego": []}),
            "CHANNEL_CONVERSATIONS": json.dumps({"momo": ["listen:momo"], "lego": ["listen:lego"]}),
            "CHANNEL_LISTEN": json.dumps({"momo": MOMO, "lego": LEGO}),
        }
    )
    inbox = built[0]
    fetch = inbox.fetch
    cells = dict(zip(fetch.__code__.co_freevars, fetch.__closure__ or ()))
    cells["feed"].cell_contents = feed
    return inbox


def _read(
    inbox: Any, fake: FakeSlack, rows: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    with fake.cv:
        for row in rows:
            fake.updates.append({"update_id": len(fake.updates) + 1, "message": row["message"]})
    want = len(fake.updates)

    async def go() -> None:
        async with anyio.create_task_group() as tg:
            tg.start_soon(inbox.run)
            await async_wait_until(lambda: inbox.fetched >= want)
            tg.cancel_scope.cancel()

    anyio.run(go)
    return {bot: inbox.visible(bot, 0)[0] for bot in ("momo", "lego")}


@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS.keys())
def test_the_server_queue_shows_the_first_mention_to_the_bot_that_takes_dms(
    order: tuple[str, str], fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed, _, rows = _journal(tmp_path, order)
    shown = _read(_shared_server(fake, tmp_path, monkeypatch, feed), fake, rows)
    assert [e["data"]["text"] for e in shown["momo"]] == [TEXT]
    assert shown["lego"] == []  # a group DM never goes through "all"
    # What the gateway is handed: the kind the server settled on, one answer for both.
    assert shown["momo"][0]["data"]["channel_kind"] == "mpim"


SESSIONS = {"momo": "dashboard:chat-1-momo", "lego": "dashboard:chat-1-lego"}


def _pair() -> dict[str, Any]:
    bots = {
        bot: {
            "session": SESSIONS[bot],
            "allow_senders": [],
            "allow_conversations": [f"listen:{bot}"],
            "listen": rules,
        }
        for bot, rules in (("momo", MOMO), ("lego", LEGO))
    }
    return {
        "command": [sys.executable, "-m", "kirocrew_channel_slack"],
        "env": {"CHANNEL_REAL": "1"},
        "account": "pair",
        "channel_type": "slack",
        "bots": bots,
    }


@asynccontextmanager
async def _gates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[SimpleNamespace]:
    """The gateway's delivery gate for one entry holding momo and lego, switch on."""
    from kiro_crew.channel_host import boot, deliver, listen_rights
    from kiro_crew.config.loader_config import KiroCrewConfig

    captured: dict[str, Any] = {}
    release = asyncio.Event()

    class FakeHost:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["args"] = args

        async def run(self) -> None:
            await release.wait()

    delivered: list[str] = []

    async def deliver_to_session(
        get_state: Any, session_key: str, *args: Any, **kwargs: Any
    ) -> bool:
        delivered.append(session_key)
        return True

    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", FakeHost)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.mcp_gateway.secret_uri.resolve_secret_uris", lambda env, home, subject: (env, [])
    )
    monkeypatch.setattr(
        "kiro_crew.channel_host.posture_gate.conversation_permitted", lambda member, conv: True
    )
    monkeypatch.setattr(deliver, "deliver_to_session", deliver_to_session)
    monkeypatch.setattr(listen_rights, "switch_on", lambda: True)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {boot.PREVIEW_NAME: True, "mcp_events": True}
    cfg.channel_servers.servers = {"slack-pair": _pair()}
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, dashboard_state=None)
    await boot.start_channel_host(orch, lambda member: True)
    try:
        yield SimpleNamespace(deliver=captured["args"][2], may_stop=None, delivered=delivered)
    finally:
        release.set()
        await asyncio.wait_for(orch._channel_host_task, 30)


@pytest.mark.parametrize("order", ORDERS.values(), ids=ORDERS.keys())
def test_the_gateway_delivers_the_queued_mention_to_the_bot_that_takes_dms_only(
    order: tuple[str, str], fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import host

    feed, _, rows = _journal(tmp_path, order)
    (event,) = _read(_shared_server(fake, tmp_path, monkeypatch, feed), fake, rows)["momo"]

    async def go() -> None:
        async with _gates(monkeypatch, tmp_path / "gw") as gates:
            # Never lego's: it is not handed it, and asked anyway it does not take it.
            lego = await gates.deliver("slack-pair", "lego", SESSIONS["lego"], event)
            assert lego is host.DROPPED
            assert await gates.deliver("slack-pair", "momo", SESSIONS["momo"], event) is True
            assert gates.delivered == [SESSIONS["momo"]]

    asyncio.run(go())


def test_a_settled_kind_lets_in_no_one_the_rules_do_not(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """momo takes group DMs only from Bo: Ana's first mention, once its kind is known,
    is still nobody's."""
    monkeypatch.setitem(globals(), "MOMO", {**MOMO, "direct_messages": ["U_BO"]})
    feed, _, rows = _journal(tmp_path, ORDERS["mention-first"])
    shown = _read(_shared_server(fake, tmp_path, monkeypatch, feed), fake, rows)
    assert shown == {"momo": [], "lego": []}


def test_a_mention_the_queue_took_before_its_typed_copy_stays_shown(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """momo names the group by id and takes no DMs. The queue takes the mention while
    its kind is unknown; the typed copy then teaches the feed ``mpim``. The poll and
    Stop read the kind the queue kept, so the mention is still momo's."""
    from slack_sdk.web import WebClient

    from kirocrew_channel_slack.socket_feed import SocketFeed

    named = {
        "v": 1,
        "direct_messages": "nobody",
        "channels": [{"channel": GROUP, "hear": "all_messages"}],
    }
    monkeypatch.setitem(globals(), "MOMO", named)
    feed = SocketFeed("xapp-test", WebClient(token="xoxb-test"), BOT_USER, tmp_path / "j.jsonl", 0)
    feed.web = SimpleNamespace()  # type: ignore[assignment]
    feed.take_envelope("events_api", _envelope("app_mention"), "socket")
    rows = [json.loads(line) for line in (tmp_path / "j.jsonl").read_text().splitlines()]
    inbox = _shared_server(fake, tmp_path, monkeypatch, feed)
    assert [e["data"]["text"] for e in _read(inbox, fake, rows)["momo"]] == [TEXT]
    feed.take_envelope("events_api", _envelope("message"), "socket")  # the typed copy, late
    assert feed.conv_types[GROUP] == "mpim"
    assert [e["data"]["text"] for e in inbox.visible("momo", 0)[0]] == [TEXT]
