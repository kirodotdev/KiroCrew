"""The real Slack server reads a Bot's listening rules (``CHANNEL_LISTEN``) against the
fake Slack: what its queue shows the Bot, followed threads across a restart, Stop, and
the same entry with the switch off.

The server is built with ``create_server`` and its inbox run directly; the fake Slack
(``scripts/channel_slack/fake_slack.py``) stands in for Socket Mode.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from kiro_crew.testing.wait import async_wait_until

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "channel_slack"))
from fake_slack import BOT_USER, FakeSlack, serve  # noqa: E402

pytestmark = pytest.mark.xdist_group("slack_listen_server")

MENTION = f"<@{BOT_USER}> hi"


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    slack = FakeSlack("xoxb-fake")
    # A short hold on the fake's stand-in for Socket Mode, so a read returns at once.
    monkeypatch.setattr(slack, "poll", lambda offset, timeout: FakeSlack.poll(slack, offset, 0.1))
    srv = serve(slack)
    try:
        yield slack
    finally:
        srv.shutdown()
        srv.server_close()


class Server:
    def __init__(self, mcp: Any, inbox: Any) -> None:
        self.mcp, self.inbox = mcp, inbox

    def read(self, fake: FakeSlack, bot: str = "momo") -> list[str]:
        """Read every update the fake holds; the texts *bot* is shown."""
        want = len(fake.updates)

        async def go() -> None:
            async with anyio.create_task_group() as tg:
                tg.start_soon(self.inbox.run)
                await async_wait_until(lambda: self.inbox.fetched >= want)
                tg.cancel_scope.cancel()

        anyio.run(go)
        events, _ = self.inbox.visible(bot, 0)
        return [e["data"]["text"] for e in events]

    def use(self, tool: str, **args: Any) -> Any:
        ctx = SimpleNamespace(headers={"authorization": "Bearer act"})
        return anyio.run(lambda: self.mcp._tool_manager.get_tool(tool).fn(ctx, **args))


def _start(
    fake: FakeSlack,
    state: Path,
    monkeypatch: pytest.MonkeyPatch,
    listen: dict[str, Any] | None,
    senders: list[str] | None = None,
    **extra: str,
) -> Server:
    from kirocrew_channel_slack import server as slack_server
    from kirocrew_channel_slack.server import create_server

    built: list[Any] = []

    class Seen(slack_server.Inbox):  # type: ignore[name-defined]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(slack_server, "Inbox", Seen)
    env = {
        "SLACK_API_BASE": fake.base + "/api/",
        "SLACK_BOT_TOKEN": "xoxb-fake",
        "SLACK_BOT_USER_ID": BOT_USER,
        "CHANNEL_STATE_DIR": str(state),
        "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
        "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        "CHANNEL_ALLOW_SENDERS": json.dumps({"momo": senders or []}),
    }
    if listen is not None:
        env["CHANNEL_LISTEN"] = json.dumps({"momo": listen})
    env.update(extra)
    mcp = create_server(env)
    ctx = SimpleNamespace(headers={"authorization": "Bearer ev"})
    anyio.run(lambda: mcp._tool_manager.get_tool("set_posting").fn(ctx, allowed=True))
    return Server(mcp, built[0])


def _rules(dms: Any = "nobody", channels: Any = "none") -> dict[str, Any]:
    return {"v": 1, "direct_messages": dms, "channels": channels}


def _post(fake: FakeSlack, conv: str, user: str, text: str, **kw: Any) -> dict[str, Any]:
    kind = kw.pop("channel_type", "im" if conv.startswith("D") else "channel")
    return fake.post(conv, user, text, kw.pop("thread", None), channel_type=kind)


def test_a_new_bot_hears_nothing(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _start(fake, tmp_path, monkeypatch, _rules())
    _post(fake, "D1", "U_ANA", "dm")
    _post(fake, "C1", "U_ANA", "post")
    _post(fake, "C1", "U_ANA", MENTION)
    assert server.read(fake) == []


@pytest.mark.parametrize(
    ("dms", "heard"),
    [("everyone", ["from ana", "from bo"]), (["U_ANA"], ["from ana"]), ("nobody", [])],
)
def test_direct_messages_follow_the_dm_rule(
    dms: Any, heard: list[str], fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _start(fake, tmp_path, monkeypatch, _rules(dms))
    _post(fake, "D1", "U_ANA", "from ana")
    _post(fake, "D2", "U_BO", "from bo")
    assert server.read(fake) == heard


@pytest.mark.parametrize(
    ("channels", "heard"),
    [
        ("none", []),
        ([{"channel": "C1", "hear": "mentions"}], [MENTION]),
        ([{"channel": "C1", "hear": "all_messages"}], ["plain", MENTION, "@here look"]),
        ([{"channel": "all", "hear": "all_messages"}], ["plain", MENTION, "@here look", "b plain"]),
    ],
)
def test_channels_follow_each_channel_s_rule(
    channels: Any,
    heard: list[str],
    fake: FakeSlack,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _start(fake, tmp_path, monkeypatch, _rules(channels=channels))
    _post(fake, "C1", "U_ANA", "plain")
    _post(fake, "C1", "U_ANA", MENTION)
    _post(fake, "C1", "U_ANA", "@here look")  # @here is no mention of the Bot
    _post(fake, "C2", "U_ANA", "b plain")
    assert server.read(fake) == heard


def test_a_group_dm_is_heard_by_speaker_and_never_through_all(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _rules(["U_ANA"], [{"channel": "all", "hear": "all_messages"}])
    server = _start(fake, tmp_path, monkeypatch, rules)
    _post(fake, "G1", "U_ANA", "plain", channel_type="mpim")
    _post(fake, "G1", "U_ANA", MENTION, channel_type="mpim")
    _post(fake, "G1", "U_BO", f"bo {MENTION}", channel_type="mpim")
    _post(fake, "G2", "U_ANA", "no kind", channel_type="")
    assert server.read(fake) == [MENTION]


def test_a_followed_thread_survives_a_restart_and_a_bot_post_opens_one(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _rules(channels=[{"channel": "C1", "hear": "mentions"}])
    server = _start(fake, tmp_path, monkeypatch, rules)
    root = _post(fake, "C1", "U_ANA", MENTION)
    _post(fake, "C1", "U_BO", "reply in the thread", thread=root["ts"])
    _post(fake, "C1", "U_BO", "reply elsewhere", thread="9.9")
    assert server.read(fake) == [MENTION, "reply in the thread"]
    posted = server.use("send_message", conversation="C1", text="the bot speaks")
    assert (tmp_path / "follows.json").is_file()

    again = _start(fake, tmp_path, monkeypatch, rules)
    _post(fake, "C1", "U_CY", "after the restart", thread=root["ts"])
    _post(fake, "C1", "U_CY", "under the bot's post", thread=posted["message_id"])
    assert again.read(fake)[-2:] == ["after the restart", "under the bot's post"]


def test_a_participant_can_stop_after_the_channel_left_the_list(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _start(
        fake, tmp_path, monkeypatch, _rules(channels=[{"channel": "C1", "hear": "mentions"}])
    )
    root = _post(fake, "C1", "U_ANA", MENTION)
    server.read(fake)
    # The owner takes C1 off the list: the server restarts with the new rules.
    again = _start(fake, tmp_path, monkeypatch, _rules())
    fake.stop("C1", "U_ANA", root["ts"])
    fake.stop("C1", "U_STRANGER", root["ts"])
    again.read(fake)
    stops = again.inbox.stops("momo", 0)
    assert [e["data"]["user_id"] for e in stops] == ["U_ANA"]


def test_switch_off_the_same_entry_hears_nobody(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No CHANNEL_LISTEN: what the host sends with the switch off or over the relay.
    server = _start(fake, tmp_path, monkeypatch, None)
    _post(fake, "D1", "U_ANA", "dm")
    _post(fake, "C1", "U_ANA", MENTION)
    assert server.read(fake) == []


def test_unreadable_rules_hear_nobody(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _start(fake, tmp_path, monkeypatch, {"v": 1, "direct_messages": "all"})
    _post(fake, "D1", "U_ANA", "dm")
    assert server.read(fake) == []


def test_a_legacy_bot_beside_is_read_as_before(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = _start(fake, tmp_path, monkeypatch, None, senders=["U_ANA"])
    _post(fake, "D1", "U_ANA", "dm")
    _post(fake, "C1", "U_ANA", "post")
    _post(fake, "C1", "U_BO", "other")
    assert server.read(fake) == ["dm", "post"]


def test_a_shared_bot_is_shown_only_the_conversations_routed_to_it(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _rules(channels=[{"channel": "all", "hear": "all_messages"}])
    server = _start(
        fake,
        tmp_path,
        monkeypatch,
        None,
        CHANNEL_ACTION_KEYS=json.dumps({"act": "momo", "act2": "lego"}),
        CHANNEL_EVENT_KEYS=json.dumps({"ev": "momo", "ev2": "lego"}),
        CHANNEL_ALLOW_SENDERS=json.dumps({"momo": [], "lego": ["U_ANA"]}),
        CHANNEL_CONVERSATIONS=json.dumps({"momo": ["listen:momo"], "lego": ["C_LEGO"]}),
        CHANNEL_LISTEN=json.dumps({"momo": rules}),
    )
    _post(fake, "C_LEGO", "U_ANA", "for lego")
    _post(fake, "C_REST", "U_ANA", "for momo")
    assert server.read(fake) == ["for momo"]
    assert server.read(fake, "lego") == ["for lego"]


def test_the_author_of_a_plain_post_can_stop_after_the_channel_left_the_list(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = _rules(channels=[{"channel": "all", "hear": "all_messages"}])
    server = _start(fake, tmp_path, monkeypatch, rules)
    root = _post(fake, "C1", "U_ANA", "do the thing")
    assert server.read(fake) == ["do the thing"]
    again = _start(fake, tmp_path, monkeypatch, _rules())
    fake.stop("C1", "U_ANA", root["ts"])
    fake.stop("C1", "U_STRANGER", root["ts"])
    again.read(fake)
    assert [e["data"]["user_id"] for e in again.inbox.stops("momo", 0)] == ["U_ANA"]


def test_the_rust_build_is_not_run_for_listening_rules() -> None:
    from kirocrew_channel_slack import __main__ as launcher

    env = {"SLACK_RUST_SERVER": "1", "CHANNEL_LISTEN": json.dumps({"momo": _rules()})}
    assert launcher.bundled_binary(env) is None


def test_every_row_kind_carries_the_conversation_kind_the_feed_learned(tmp_path: Path) -> None:
    from slack_sdk.web import WebClient

    from kirocrew_channel_slack.socket_feed import SocketFeed

    feed = SocketFeed("xapp-test", WebClient(token="xoxb-test"), "UBOT", tmp_path / "j.jsonl", 0)
    feed.web = SimpleNamespace()  # type: ignore[assignment]
    feed.conv_types = {"C1": "channel", "G1": "mpim"}
    for key, kind, conversation in (
        ("stop:1", "stop", "C1"),
        ("interactive:1", "interactive", "G1"),
        ("message:C1:1.0", "message", "C1"),
        ("message:C9:1.0", "message", "C9"),
    ):
        feed.take(key, {"kind": kind, "conversation": conversation, "user": "U1", "ts": 1.0})
    rows = [json.loads(line) for line in (tmp_path / "j.jsonl").read_text().splitlines()]
    assert [r["message"].get("channel_type", "") for r in rows] == [
        "channel",
        "mpim",
        "channel",
        "",
    ]


def test_a_private_channel_the_owner_named_hears_its_mentions(
    fake: FakeSlack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slack's docs: only ``app_mention`` arrives there, with no ``channel_type``
    (the app hears no ``message.groups``); not tried on real Slack."""
    rules = _rules(channels=[{"channel": "G7", "hear": "all_messages"}])
    server = _start(fake, tmp_path, monkeypatch, rules)
    _post(fake, "G7", "U_ANA", MENTION, channel_type="")
    _post(fake, "G7", "U_ANA", "plain, no kind", channel_type="")
    _post(fake, "G8", "U_ANA", f"unnamed {MENTION}", channel_type="")
    assert server.read(fake) == [MENTION]


def test_a_participant_s_later_writes_reach_the_file_at_least_hourly(tmp_path: Path) -> None:
    from kirocrew_channel_slack.follows import Follows

    follows = Follows(tmp_path / "follows.json", clock=lambda: 1_800_000_000.0)
    start = 1_800_000_000.0 - 3 * 86400
    follows.wrote("momo", "C1", "1.0", "U_ANA", start)
    for minutes in range(0, 24 * 60, 50):  # replies less than an hour apart, for a day
        follows.wrote("momo", "C1", "1.0", "U_ANA", start + minutes * 60)
    saved = json.loads((tmp_path / "follows.json").read_text())
    seen = saved["bots"]["momo"]["C1\t1.0"]["seen"]
    assert seen >= start + 23 * 3600
