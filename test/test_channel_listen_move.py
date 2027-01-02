"""A legacy Slack entry read by the listening rules its lists say, while
``channel_servers.slack_listen_rules`` is on (``listening.from_legacy``).

Each row of the move has a hearing test and a Trust test. The read writes nothing,
an older build reads the untouched entry as before, and with the switch off every
entry reads as on main.
"""

from __future__ import annotations

import copy
import itertools
import json
from typing import Any

import pytest

from kiro_crew.channel_host import listen_rights, listening
from kiro_crew.channel_host.listening import DELIVER, DROP, KNOCK
from kiro_crew.channel_host.settings import ServerSpec, claim_conflict, parse_server


def _entry(bot: str = "momo", channel_type: str = "slack", **grant: Any) -> dict[str, Any]:
    return {
        "command": ["/usr/bin/python3", "-m", "kirocrew_channel_slack"],
        "env": {"SLACK_BOT_TOKEN": "secret://t"},
        "channel_type": channel_type,
        "bots": {bot: {"session": "s", **grant}},
    }


def _legacy(senders: list[str], conversations: list[str], bot: str = "momo") -> dict[str, Any]:
    return _entry(bot, allow_senders=senders, allow_conversations=conversations)


def _bot(raw: dict[str, Any], on: bool = True) -> Any:
    spec = parse_server("slack-a", raw)
    assert spec is not None
    return listen_rights.switched(spec, on).bots[0]


def _shared(*raws: dict[str, Any], on: bool = True) -> ServerSpec:
    bots = []
    for n, raw in enumerate(raws):
        spec = parse_server(f"slack-{n}", raw)
        assert spec is not None
        bots.extend(listen_rights.switched(spec, on).bots)
    return ServerSpec("slack-shared", (), {}, "main", tuple(bots), "slack", shared=True)


def _data(
    conversation: str, user: str = "U_X", *, mention: bool = False, bot: bool = False
) -> dict[str, Any]:
    kind = "im" if conversation.startswith("D") else "mpim" if conversation[0] == "G" else "channel"
    return {
        "kind": "message",
        "conversation_id": conversation,
        "user_id": user,
        "thread_id": "",
        "message_id": "1.0",
        "is_mention": "true" if mention else "false",
        "sender_is_bot": "true" if bot else "false",
        "channel_kind": kind,
        "raw_ts": "2027-01-01T00:00:00Z",
    }


def _hears(bot: Any, data: dict[str, Any]) -> str:
    return listening.hears(frozenset(bot.allow_senders), bot.listen, data)


def _trusted(bot: Any, data: dict[str, Any]) -> bool:
    """The gateway's Trust question (``boot.proven_listed``) short of the live proof."""
    admits = listen_rights.sender_admits(bot, frozenset(bot.allow_senders), "slack", data)
    return listen_rights.trusts(bot) and admits(str(data["user_id"]))


def _rules(dms: Any, channels: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"v": 1, "direct_messages": dms, "channels": channels}
    # Rules read from an old list keep each listed id heard as a channel, a group DM too.
    listed = (
        sorted(c["channel"] for c in channels if c["channel"] != "all")
        if channels != "none"
        else []
    )
    # A non-empty list closes every other group DM: the key is there, empty or not.
    if channels != _all("all"):
        out["listed_group_dms"] = listed
    return out


def _all(*ids: str) -> list[dict[str, str]]:
    return [{"channel": c, "hear": "all_messages"} for c in ids]


# --- the rows: what each old setup is read as ------------------------------------------


@pytest.mark.parametrize(
    ("senders", "conversations", "rules"),
    [
        (["*"], ["C1", "C2"], _rules("everyone", _all("C1", "C2"))),
        (["*"], [], _rules("everyone", _all("all"))),
        (["*", "U_ANA"], [], _rules("everyone", _all("all"))),
        (["*", "U_ANA"], ["C1"], _rules("everyone", _all("C1"))),
        (["U_ANA", "U_BOB"], ["C1"], _rules(["U_ANA", "U_BOB"], _all("C1"))),
        (["U_ANA"], ["D1"], _rules(["U_ANA"], "none")),  # a listed DM is the DM rule's
    ],
)
def test_each_old_setup_is_read_as_its_rules(
    senders: list[str], conversations: list[str], rules: dict[str, Any]
) -> None:
    bot = _bot(_legacy(senders, conversations))
    assert bot.moved and bot.listen is not None and bot.listen_refused == ""
    assert bot.listen.as_json() == rules
    assert listening.parse(rules) == bot.listen  # what the server reads back
    assert (bot.allow_senders, bot.allow_conversations) == (tuple(senders), tuple(conversations))


def test_everyone_with_listed_channels_hears_dms_from_all_and_all_of_each_channel() -> None:
    bot = _bot(_legacy(["*"], ["C1"]))
    assert _hears(bot, _data("D1")) == DELIVER
    assert _hears(bot, _data("D1", "B_OTHER", bot=True)) == DELIVER  # * includes bots
    assert _hears(bot, _data("C1")) == DELIVER
    assert _hears(bot, _data("C2")) == DROP
    assert _hears(bot, _data("C2", mention=True)) == KNOCK


def test_everyone_with_no_list_hears_dms_and_every_channel() -> None:
    bot = _bot(_legacy(["*"], []))
    assert _hears(bot, _data("D1")) == DELIVER
    assert _hears(bot, _data("C_ANY")) == DELIVER
    # A group DM follows the DM rule: a mention, narrower than today.
    assert _hears(bot, _data("G1")) == DROP
    assert _hears(bot, _data("G1", mention=True)) == DELIVER


def test_everyone_beside_named_people_is_everyone() -> None:
    assert _bot(_legacy(["*", "U_ANA"], [])).listen == _bot(_legacy(["*"], [])).listen


def test_named_people_with_channels_may_dm_and_everyone_is_heard_in_the_channels() -> None:
    bot = _bot(_legacy(["U_ANA"], ["C1"]))
    assert _hears(bot, _data("D1", "U_ANA")) == DELIVER
    assert _hears(bot, _data("D1", "U_BOB")) == KNOCK
    assert _hears(bot, _data("C1", "U_BOB")) == DELIVER
    assert _hears(bot, _data("C2", "U_ANA")) == DROP


def test_named_people_with_no_list_stay_on_their_lists_and_are_heard_as_today() -> None:
    """The rules would hear them in no channel, and nothing yet tells the owner who
    knocked there: the lists stay, heard in every conversation as today."""
    bot = _bot(_legacy(["U_ANA"], []))
    assert not bot.moved and bot.listen is None
    assert _hears(bot, _data("D1", "U_ANA")) == DELIVER
    assert _hears(bot, _data("C_ANY", "U_ANA")) == DELIVER
    assert _hears(bot, _data("C_ANY", "U_BO")) == DROP


def test_a_shared_app_with_a_moved_bot_and_one_on_named_people_routes_as_today() -> None:
    """One moved Bot (it lists a channel) beside one left on named people with no
    list: the one left on its lists takes what no Bot names, as on main."""
    from kiro_crew.channel_host.settings import ServerSpec

    moved = _bot(_legacy(["U_ANA"], ["C1"], bot="mate"))
    kept = _bot(_legacy(["U_BO"], [], bot="nova"))
    assert moved.moved and not kept.moved
    spec = ServerSpec("slack-shared", (), {}, "main", (moved, kept), "slack", shared=True)
    takers = lambda c, k="channel": [b.name for b in spec.bots if spec.takes(b, c, k)]  # noqa: E731
    assert takers("C1") == ["mate"] and takers("C9") == ["nova"] and takers("D1", "im") == ["nova"]


@pytest.mark.parametrize("conversations", [[], ["C1"]])
def test_an_empty_sender_list_hears_nobody(conversations: list[str]) -> None:
    bot = _bot(_legacy([], conversations))
    assert not bot.moved and bot.listen is None  # its lists already say nobody
    for data in (_data("D1"), _data("C1"), _data("C1", mention=True), _data("G1", mention=True)):
        assert _hears(bot, data) == DROP
        assert not _trusted(bot, data)


@pytest.mark.parametrize(
    "grant",
    [
        {"allow_senders": ["*"], "allow_conversations": ["all"]},
        {"allow_senders": ["U:ANA"], "allow_conversations": []},
    ],
)
def test_a_list_the_rules_cannot_name_stays_on_its_lists(grant: dict[str, Any]) -> None:
    bot = _bot(_entry(**grant))
    assert (bot.moved, bot.listen, bot.listen_refused) == (False, None, "")


def test_another_chat_app_is_not_moved() -> None:
    bot = _bot(_entry(channel_type="wecom", allow_senders=["*"]))
    assert (bot.moved, bot.listen) == (False, None)


# --- Trust: never wider ----------------------------------------------------------------


def test_trust_from_everyone_stays_only_in_the_listed_channels() -> None:
    bot = _bot(_legacy(["*"], ["C1", "G1"]))
    assert _trusted(bot, _data("C1"))
    assert not _trusted(bot, _data("D1"))  # never in a DM
    assert _trusted(bot, _data("G1", mention=True))  # and a group DM it listed, as today
    assert not _trusted(bot, _data("C2", mention=True))


def test_everyone_with_no_list_gives_no_trust_anywhere() -> None:
    bot = _bot(_legacy(["*"], []))
    for data in (_data("D1"), _data("C_ANY"), _data("G1", mention=True)):
        assert _hears(bot, data) == DELIVER
        assert not _trusted(bot, data)


def test_named_people_keep_their_trust_beside_everyone() -> None:
    bot = _bot(_legacy(["*", "U_ANA"], []))
    assert _trusted(bot, _data("D1", "U_ANA"))
    assert _trusted(bot, _data("C_ANY", "U_ANA"))
    assert not _trusted(bot, _data("D1", "U_BOB"))


def test_named_people_keep_trust_and_someone_newly_heard_gets_none() -> None:
    bot = _bot(_legacy(["U_ANA"], ["C1"]))
    assert _trusted(bot, _data("D1", "U_ANA")) and _trusted(bot, _data("C1", "U_ANA"))
    assert _hears(bot, _data("C1", "U_BOB")) == DELIVER
    assert not _trusted(bot, _data("C1", "U_BOB"))


def test_named_people_with_no_list_keep_their_dm_trust() -> None:
    bot = _bot(_legacy(["U_ANA"], []))
    assert _trusted(bot, _data("D1", "U_ANA"))
    assert not _trusted(bot, _data("D1", "U_BOB"))


def test_stored_rules_still_give_no_trust() -> None:
    raw = _entry(
        allow_senders=[],
        allow_conversations=[listening.placeholder("momo")],
        listen=_rules("everyone", _all("C1")),
    )
    bot = _bot(raw)
    assert not bot.moved and not _trusted(bot, _data("C1"))


# --- the read writes nothing, an older build and the switch off ---------------------


SETUPS = [
    (["*"], ["C1"]),
    (["*"], []),
    (["*", "U_ANA"], ["C1"]),
    (["U_ANA"], ["C1"]),
    (["U_ANA"], []),
    ([], []),
]


@pytest.mark.parametrize(("senders", "conversations"), SETUPS)
def test_a_read_writes_nothing(senders: list[str], conversations: list[str], tmp_path: Any) -> None:
    raw = _legacy(senders, conversations)
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"channel_servers": {"servers": {"slack-a": raw}}}))
    before = path.read_bytes()
    stored = json.loads(before)["channel_servers"]["servers"]["slack-a"]
    kept = copy.deepcopy(stored)
    _bot(stored, on=True)
    _shared(stored, _legacy(["*"], [], "other"))
    assert stored == kept and "listen" not in stored["bots"]["momo"]
    assert path.read_bytes() == before


@pytest.mark.parametrize(("senders", "conversations"), SETUPS)
def test_the_switch_off_and_an_older_build_read_the_entry_as_main(
    senders: list[str], conversations: list[str], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import host

    raw = _legacy(senders, conversations)
    parsed = parse_server("slack-a", raw)
    assert parsed is not None
    off = _bot(raw, on=False)
    # The parser and the switch off add nothing: the bot is the one main's parser makes.
    assert off == parsed.bots[0]
    assert (off.listen, off.listen_read, off.moved, off.listen_refused) == (None, None, False, "")
    assert off.claims() == listening.claims(conversations, None)
    named = frozenset(senders)
    for c, u, m, b in itertools.product(
        ("D1", "C1", "C2", "G1"), ("U_ANA", "U_X"), (False, True), (False, True)
    ):
        data = _data(c, u, mention=m, bot=b)
        # Main's sender check and main's Trust rule (``boot.admits`` before the rules).
        assert (_hears(off, data) == DELIVER) == (u in named or "*" in named)
        assert _trusted(off, data) == (
            u in named or ("*" in named and off.lists_channel(c, "slack"))
        )
    monkeypatch.setattr(host, "_gate_env", lambda: {})
    env = host.ServerProcess(
        ServerSpec("slack-a", (), {}, "main", (off,), "slack"), tmp_path, dict
    )._child_env()
    assert "CHANNEL_LISTEN" not in env
    assert json.loads(env["CHANNEL_ALLOW_SENDERS"]) == {"momo": senders}


# --- shared connections --------------------------------------------------------------


def _takers(spec: ServerSpec, conversation: str, kind: str = "channel") -> list[str]:
    return [b.name for b in spec.bots if spec.takes(b, conversation, kind)]


def test_on_a_shared_connection_dms_stay_with_the_bot_that_gets_them_today() -> None:
    raws = (_legacy(["*"], [], "rest"), _legacy(["*"], ["C1"], "one"), _legacy(["U_ANA"], ["C2"]))
    on, off = _shared(*raws), _shared(*raws, on=False)
    assert claim_conflict(on.bots) is None and claim_conflict(off.bots) is None
    for conversation, kind in (("D1", "im"), ("C1", "channel"), ("C2", "channel"), ("C9", "")):
        assert _takers(on, conversation, kind) == _takers(off, conversation, kind)
    assert _takers(on, "G1", "mpim") == _takers(off, "G1", "mpim") == ["rest"]
    rest, one, named = on.bots
    assert rest.listen.as_json() == _rules("everyone", _all("all"))  # what no other Bot names
    assert one.listen.as_json() == _rules("nobody", _all("C1"))
    assert named.listen.as_json() == _rules("nobody", _all("C2"))


def test_the_server_routes_a_shared_group_as_the_gateway_does(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import host
    from kirocrew_channel_slack.server import _listen_rules, _router

    monkeypatch.setattr(host, "_gate_env", lambda: {})
    spec = _shared(_legacy(["*"], [], "rest"), _legacy(["*"], ["C1"], "one"))
    env = host.ServerProcess(spec, tmp_path, dict)._child_env()
    rules = _listen_rules(env, False, {"rest", "one"})
    route = _router(json.loads(env["CHANNEL_CONVERSATIONS"]), rules)
    assert route is not None
    for data in (_data("D1"), _data("C1"), _data("C9"), _data("G1")):
        kind = data["channel_kind"]
        assert route(data) == _takers(spec, str(data["conversation_id"]), kind)


SHAPES = [(["*"], []), (["*"], ["C1"]), (["U_ANA"], []), (["U_ANA"], ["C1"]), ([], ["C2"])]


@pytest.mark.parametrize(("first", "second"), itertools.product(SHAPES, repeat=2))
def test_a_move_never_makes_a_group_unsaveable(first: Any, second: Any) -> None:
    raws = (_legacy(*first, bot="one"), _legacy(*second, bot="two"))
    if claim_conflict(_shared(*raws, on=False).bots) is None:
        assert claim_conflict(_shared(*raws).bots) is None


def test_a_dm_id_listed_on_a_shared_connection_stays_on_its_lists() -> None:
    spec = _shared(_legacy(["*"], [], "rest"), _legacy(["U_ANA"], ["D1"], "one"))
    one = spec.bots[1]
    assert (one.moved, one.listen) == (False, None)
    assert _takers(spec, "D1", "im") == ["one"]


# --- the relay -------------------------------------------------------------------------


def test_over_the_relay_an_old_entry_is_not_moved() -> None:
    spec = listen_rights.switched(parse_server("slack-a", _legacy(["*"], ["C1"])), True)
    bot = listen_rights.off_relay(spec).bots[0]
    assert (bot.listen, bot.listen_refused) == (None, "")
    assert (bot.allow_senders, bot.allow_conversations) == (("*",), ("C1",))


def test_an_entry_with_two_bots_keeps_each_on_its_own_lists() -> None:
    """Two old-lists Bots in one hand-written entry each hear on their own, as today:
    moving one would change what the other hears, so neither is moved."""
    raw = _legacy(["U_ANA"], [])
    raw["bots"]["other"] = {"session": "s", "allow_senders": ["*"], "allow_conversations": ["C1"]}
    spec = parse_server("slack-a", raw)
    assert spec is not None
    on = listen_rights.switched(spec, True)
    assert on == spec and all(not b.moved and b.listen is None for b in on.bots)
    for bot in on.bots:
        for conversation in ("D1", "C1", "C2"):
            data = _data(conversation, "U_ANA")
            assert on.takes(bot, conversation) == spec.takes(bot, conversation)
            assert _hears(bot, data) == (
                DELIVER if listening.legacy_hears(frozenset(bot.allow_senders), data) else DROP
            )
            assert _trusted(bot, data) == (
                "U_ANA" in bot.allow_senders
                or ("*" in bot.allow_senders and bot.lists_channel(conversation, "slack"))
            )


def test_an_entry_whose_server_does_not_read_the_rules_stays_on_its_lists() -> None:
    """A command that starts the Rust build itself reads only the sender lists, so the
    gateway's own conversation filter stays in force."""
    raw = _legacy(["U_ANA"], ["C1"])
    raw["command"] = ["/opt/kirocrew/bin/kirocrew-channel-slack"]
    bot = _bot(raw)
    assert not bot.moved and bot.listen is None
    assert _bot(_legacy(["U_ANA"], ["C1"])).moved  # the Python launcher reads them
