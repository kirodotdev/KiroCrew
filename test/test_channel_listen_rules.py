"""Slack listening rules: the model and evaluator, how an entry is read, shared routing,
the rights a delivered message gets, and the save carry.

``kiro_crew.channel_host.listening`` is the one answer; these tests pin it without a
server. ``test/channel_slack/test_channel_slack_listen.py`` runs it in the real Slack
server against the fake Slack.
"""

from __future__ import annotations

import copy
import time
from typing import Any

import pytest

from kiro_crew.channel_host import listen_rights, listening
from kiro_crew.channel_host.listening import DELIVER, DROP, KNOCK
from kiro_crew.channel_host.settings import ServerSpec, claim_conflict, parse_server

T0 = 1_800_000_000.0


def _rules(dms: Any = "nobody", channels: Any = "none") -> dict[str, Any]:
    return {"v": 1, "direct_messages": dms, "channels": channels}


def _data(
    conversation: str = "C1",
    user: str = "U_ANA",
    *,
    kind: str = "message",
    mention: bool = False,
    thread: str = "",
    bot: bool = False,
    channel_kind: str = "channel",
    at: float = T0,
) -> dict[str, Any]:
    return {
        "kind": kind,
        "conversation_id": conversation,
        "user_id": user,
        "thread_id": thread,
        "message_id": "1.0",
        "is_mention": "true" if mention else "false",
        "sender_is_bot": "true" if bot else "false",
        "channel_kind": "im" if conversation.startswith("D") else channel_kind,
        "raw_ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
    }


# --- parse: refused, never read as "all" -------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {},
        "all",
        {"direct_messages": "everyone", "channels": "none"},  # no version
        {**_rules(), "v": 2},
        {**_rules(), "v": True},
        {**_rules(), "extra": 1},
        _rules(dms="all"),
        _rules(dms=[]),
        _rules(dms=["U1", "U1"]),
        _rules(dms=[" U1"]),
        _rules(channels="all"),
        _rules(channels=[]),
        _rules(channels=[{"channel": "C1"}]),
        _rules(channels=[{"channel": "C1", "hear": "everything"}]),
        _rules(channels=[{"channel": "C1", "hear": "mentions", "expires_at": 1}]),
        _rules(channels=[{"channel": "D1", "hear": "mentions"}]),
        _rules(channels=[{"channel": "C1", "hear": "mentions"}] * 2),
        _rules(
            channels=[{"channel": "all", "hear": "mentions"}, {"channel": "C1", "hear": "mentions"}]
        ),
        _rules(channels=[{"channel": "listen:x", "hear": "mentions"}]),
    ],
)
def test_a_missing_or_invalid_value_is_refused(raw: Any) -> None:
    with pytest.raises(listening.ListenError):
        listening.parse(raw)


def test_the_stored_shape_reads_back_to_the_same_rules() -> None:
    raw = _rules(["U_B", "U_A"], [{"channel": "C1", "hear": "mentions"}])
    rules = listening.parse(raw)
    assert listening.parse(rules.as_json()) == rules
    assert listening.parse(_rules()).as_json() == _rules()


# --- decide ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dms", "user", "bot", "verdict"),
    [
        ("everyone", "U_ANA", False, DELIVER),
        ("everyone", "U_OTHERBOT", True, DELIVER),  # other bots count as everyone
        (["U_ANA"], "U_ANA", False, DELIVER),
        (["U_ANA"], "U_BO", False, KNOCK),
        (["U_ANA"], "U_OTHERBOT", True, DROP),  # a bot never knocks
        ("nobody", "U_ANA", False, KNOCK),
    ],
)
def test_direct_messages_follow_the_dm_rule(dms: Any, user: str, bot: bool, verdict: str) -> None:
    rules = listening.parse(_rules(dms))
    assert listening.decide(rules, _data("D1", user, bot=bot)) == verdict


@pytest.mark.parametrize(
    ("channels", "conversation", "mention", "verdict"),
    [
        ("none", "C1", False, DROP),
        ("none", "C1", True, KNOCK),
        ([{"channel": "C1", "hear": "mentions"}], "C1", False, DROP),
        ([{"channel": "C1", "hear": "mentions"}], "C1", True, DELIVER),
        ([{"channel": "C1", "hear": "mentions"}], "C2", True, KNOCK),
        ([{"channel": "C1", "hear": "mentions"}], "C2", False, DROP),
        ([{"channel": "C1", "hear": "all_messages"}], "C1", False, DELIVER),
        ([{"channel": "all", "hear": "all_messages"}], "C9", False, DELIVER),
        ([{"channel": "all", "hear": "mentions"}], "C9", False, DROP),
        ([{"channel": "all", "hear": "mentions"}], "C9", True, DELIVER),
    ],
)
def test_channels_follow_each_channel_s_rule(
    channels: Any, conversation: str, mention: bool, verdict: str
) -> None:
    rules = listening.parse(_rules(channels=channels))
    assert listening.decide(rules, _data(conversation, mention=mention)) == verdict


def test_a_channel_hears_everyone_in_it_with_no_choice_of_senders() -> None:
    rules = listening.parse(_rules(channels=[{"channel": "C1", "hear": "all_messages"}]))
    for user, bot in (("U_ANA", False), ("U_STRANGER", False), ("U_OTHERBOT", True)):
        assert listening.decide(rules, _data("C1", user, bot=bot)) == DELIVER


def test_a_reply_in_a_followed_thread_is_heard_for_seven_days() -> None:
    rules = listening.parse(_rules(channels=[{"channel": "C1", "hear": "mentions"}]))
    marked = T0

    def followed(conversation: str, thread: str, at: float) -> bool:
        return (conversation, thread) == ("C1", "1.0") and marked <= at <= marked + 7 * 86400

    def reply(at: float) -> str:
        return listening.decide(rules, _data("C1", thread="1.0", at=at), followed)

    assert reply(T0 + 60) == DELIVER
    assert reply(T0 + 7 * 86400 - 60) == DELIVER
    assert reply(T0 + 7 * 86400 + 60) == DROP
    assert listening.decide(rules, _data("C1", thread="2.0", at=T0 + 60), followed) == DROP


def test_a_group_dm_follows_the_dm_rule_by_speaker() -> None:
    rules = listening.parse(_rules(["U_ANA"], [{"channel": "all", "hear": "all_messages"}]))

    def group(user: str, **kw: Any) -> str:
        return listening.decide(rules, _data("G1", user, channel_kind="mpim", **kw))

    assert group("U_ANA", mention=True) == DELIVER
    assert group("U_ANA") == DROP  # "all" channels never reaches a group DM
    assert group("U_BO", mention=True) == KNOCK
    assert group("U_BO") == DROP
    followed = lambda c, t, at: True  # noqa: E731
    assert (
        listening.decide(rules, _data("G1", "U_ANA", channel_kind="mpim", thread="1.0"), followed)
        == DELIVER
    )
    assert (
        listening.decide(rules, _data("G1", "U_BO", channel_kind="mpim", thread="1.0"), followed)
        == DROP
    )


def test_a_conversation_slack_named_no_kind_for_is_not_heard() -> None:
    rules = listening.parse(_rules("everyone", [{"channel": "all", "hear": "all_messages"}]))
    assert listening.decide(rules, _data("G1", channel_kind="")) == DROP
    assert listening.decide(rules, _data("C1", channel_kind="unknown")) == DROP


def test_stop_reaches_a_participant_after_the_channel_left_the_list() -> None:
    rules = listening.parse(_rules())
    stop = _data("C1", "U_ANA", kind="stop", thread="1.0", channel_kind="")
    assert listening.decide(rules, stop) == DROP
    wrote = lambda c, t, u: (c, t, u) == ("C1", "1.0", "U_ANA")  # noqa: E731
    assert listening.decide(rules, stop, participant=wrote) == DELIVER
    listed = listening.parse(_rules(channels=[{"channel": "C1", "hear": "mentions"}]))
    assert listening.decide(listed, {**stop, "user_id": "U_BO"}) == DELIVER


def test_the_legacy_shape_keeps_today_s_sender_check() -> None:
    for allowed, user, verdict in (
        (frozenset({"U_ANA"}), "U_ANA", DELIVER),
        (frozenset({"U_ANA"}), "U_BO", DROP),
        (frozenset({"*"}), "U_BO", DELIVER),
        (frozenset(), "U_ANA", DROP),
    ):
        assert listening.hears(allowed, None, _data(user=user)) == verdict


# --- how an entry is read ----------------------------------------------------------


def _entry(bot: str = "momo", **grant: Any) -> dict[str, Any]:
    return {
        "command": ["/usr/bin/python3", "-m", "kirocrew_channel_slack"],
        "env": {"SLACK_BOT_TOKEN": "secret://t"},
        "channel_type": "slack",
        "bots": {bot: {"session": "s", **grant}},
    }


def _new_form(bot: str = "momo", **rules: Any) -> dict[str, Any]:
    return _entry(
        bot,
        allow_senders=[],
        allow_conversations=[listening.placeholder(bot)],
        listen=_rules(**rules),
    )


def _bot(raw: dict[str, Any], on: bool = True) -> Any:
    spec = parse_server("slack-a", raw)
    assert spec is not None
    return listen_rights.switched(spec, on).bots[0]


def test_switch_off_reads_a_rules_entry_as_hearing_nobody() -> None:
    bot = _bot(_new_form(dms="everyone"), on=False)
    assert (bot.listen, bot.allow_senders, bot.listen_refused) == (None, (), "listen_off")
    assert listening.hears(frozenset(bot.allow_senders), bot.listen, _data("D1")) == DROP


def test_an_older_build_reads_a_rules_entry_the_same_as_switch_off() -> None:
    raw = _new_form(dms="everyone", channels=[{"channel": "all", "hear": "all_messages"}])
    older = copy.deepcopy(raw)
    del older["bots"]["momo"]["listen"]  # an older build never reads the key
    old, off = _bot(older, on=False), _bot(raw, on=False)
    assert (old.allow_senders, old.allow_conversations) == (
        off.allow_senders,
        off.allow_conversations,
    )
    assert old.allow_senders == ()


def test_switch_on_reads_a_rules_entry_by_its_rules() -> None:
    bot = _bot(_new_form(dms="everyone"))
    assert bot.listen is not None and bot.listen_refused == ""
    assert listening.hears(frozenset(), bot.listen, _data("D1")) == DELIVER


@pytest.mark.parametrize(
    ("grant", "reason"),
    [
        ({"allow_senders": ["U_ANA"]}, "listen_with_senders"),
        ({"allow_senders": ["*"]}, "listen_with_senders"),
        ({"allow_conversations": []}, "listen_with_conversations"),
        ({"allow_conversations": ["C1"]}, "listen_with_conversations"),
        ({"listen": {"v": 1}}, "invalid_listen"),
        ({"listen": None}, "invalid_listen"),
    ],
)
def test_a_rules_entry_beside_other_lists_or_unreadable_hears_nobody(
    grant: dict[str, Any], reason: str
) -> None:
    raw = _new_form(dms="everyone")
    raw["bots"]["momo"].update(grant)
    bot = _bot(raw)
    assert (bot.listen, bot.allow_senders, bot.listen_refused) == (None, (), reason)
    assert bot.allow_conversations == (listening.placeholder("momo"),)


def test_rules_on_another_chat_app_are_unsupported() -> None:
    raw = _new_form(dms="everyone")
    raw["channel_type"] = "wecom"
    assert _bot(raw).listen_refused == "unsupported_filter"


def test_over_the_relay_rules_are_unsupported_and_hear_nobody() -> None:
    spec = listen_rights.switched(parse_server("slack-a", _new_form(dms="everyone")), True)
    bot = listen_rights.off_relay(spec).bots[0]
    assert (bot.listen, bot.allow_senders, bot.listen_refused) == (None, (), "unsupported_filter")


def test_an_entry_without_listen_is_untouched_either_way() -> None:
    raw = _entry(allow_senders=["U_ANA"], allow_conversations=["C1"])
    assert _bot(raw, on=False) == _bot(raw, on=True)
    assert _bot(raw).listen is None and _bot(raw).listen_refused == ""


# --- shared connections ------------------------------------------------------------


def _shared(*raws: dict[str, Any], on: bool = True) -> ServerSpec:
    bots = []
    for n, raw in enumerate(raws):
        spec = parse_server(f"slack-{n}", raw)
        assert spec is not None
        bots.extend(listen_rights.switched(spec, on).bots)
    return ServerSpec("slack-shared", (), {}, "main", tuple(bots), "slack", shared=True)


def _taker(spec: ServerSpec, conversation: str, kind: str = "channel") -> list[str]:
    return [b.name for b in spec.bots if spec.takes(b, conversation, kind)]


def test_a_mixed_group_routes_each_bot_by_its_own_shape() -> None:
    legacy = _entry("lego", allow_senders=["U_ANA"], allow_conversations=["C_LEGO"])
    rules = _new_form("rulo", dms="everyone", channels=[{"channel": "C_RULO", "hear": "mentions"}])
    spec = _shared(legacy, rules)
    assert claim_conflict(spec.bots) is None
    assert _taker(spec, "C_LEGO") == ["lego"]
    assert _taker(spec, "C_RULO") == ["rulo"]
    assert _taker(spec, "D1", "im") == ["rulo"]
    assert _taker(spec, "G1", "mpim") == ["rulo"]  # a group DM goes to the DM taker
    assert _taker(spec, "C_OTHER") == []
    assert spec.direct_message_bot() is spec.bots[1]


def test_all_takes_what_no_other_bot_names() -> None:
    legacy = _entry("lego", allow_senders=["U_ANA"], allow_conversations=["C_LEGO"])
    rules = _new_form("rulo", channels=[{"channel": "all", "hear": "all_messages"}])
    spec = _shared(legacy, rules)
    assert _taker(spec, "C_LEGO") == ["lego"]
    assert _taker(spec, "C_ANY") == ["rulo"]
    assert _taker(spec, "D1", "im") == []  # rulo's DMs are "nobody"


def test_a_rules_bot_with_channels_none_claims_nothing() -> None:
    legacy = _entry("lego", allow_senders=["U_ANA"])  # no list: the rest is mine
    spec = _shared(legacy, _new_form("rulo"))
    assert claim_conflict(spec.bots) is None
    assert _taker(spec, "C_ANY") == ["lego"]
    assert _taker(spec, "D1", "im") == ["lego"]


@pytest.mark.parametrize(
    ("second", "code"),
    [
        (_entry("lego", allow_senders=["U_ANA"]), "shared_all"),
        (_new_form("two", channels=[{"channel": "all", "hear": "mentions"}]), "shared_all"),
        (_new_form("two", dms=["U_ANA"]), "shared_direct_messages"),
        (_new_form("two", channels=[{"channel": "C1", "hear": "mentions"}]), "shared_conversation"),
    ],
)
def test_two_bots_that_take_one_thing_are_refused(second: dict[str, Any], code: str) -> None:
    first = _new_form("one", dms="everyone", channels=[{"channel": "all", "hear": "all_messages"}])
    if code == "shared_conversation":
        first = _new_form("one", channels=[{"channel": "C1", "hear": "all_messages"}])
    conflict = claim_conflict(_shared(first, second).bots)
    assert conflict is not None and conflict.code == code


def test_two_legacy_bots_with_no_list_keep_today_s_refusal() -> None:
    spec = _shared(_entry("a", allow_senders=["U1"]), _entry("b", allow_senders=["U2"]))
    conflict = claim_conflict(spec.bots)
    assert conflict is not None and conflict.code == "shared_no_list"


def test_switch_off_rules_entries_neither_take_nor_block_a_legacy_bot() -> None:
    """The reading an older build has: two rules entries and a legacy bot with no list
    group with no conflict, and the legacy bot keeps the rest and its DMs."""
    rich = {"dms": "everyone", "channels": [{"channel": "all", "hear": "all_messages"}]}
    spec = _shared(
        _entry("lego", allow_senders=["U_ANA"]),
        _new_form("one", **rich),
        _new_form("two", **rich),
        on=False,
    )
    assert claim_conflict(spec.bots) is None
    assert _taker(spec, "C_ANY") == ["lego"]
    assert _taker(spec, "D1", "im") == ["lego"]
    assert _taker(spec, "G1", "mpim") == ["lego"]  # a legacy group keeps group DMs with the rest
    alone = _shared(_new_form("one", **rich), _new_form("two", **rich), on=False)
    assert claim_conflict(alone.bots) is None
    assert all(not b.allow_senders for b in alone.bots)


# --- rights ------------------------------------------------------------------------


def test_a_rules_bot_gets_no_trust_and_a_reply_for_what_was_delivered() -> None:
    bot = _bot(_new_form(dms="everyone"))
    assert not listen_rights.trusts(bot)
    admits = listen_rights.reply_admits(bot, lambda user_id: False)
    assert admits("U_ANA") and not admits("*") and not admits("")


def test_a_legacy_bot_keeps_its_own_answer() -> None:
    bot = _bot(_entry(allow_senders=["U_ANA"]))
    assert listen_rights.trusts(bot)
    legacy = lambda user_id: user_id == "U_ANA"  # noqa: E731
    assert listen_rights.reply_admits(bot, legacy) is legacy


# --- the save carry ----------------------------------------------------------------


def _save(current: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    from kiro_crew.bot_channels import build_entry

    base = {
        "tokens": {},
        "owner_id": None,
        "allow_senders": None,
        "add_senders": [],
        "remove_senders": [],
        "allow_conversations": None,
    }
    return build_entry(
        "slack", "momo", "Momo", {**base, **request}, now=1.0, rev="r1", current=current
    )


def _stored(**grant: Any) -> dict[str, Any]:
    return {
        "env": {
            "SLACK_BOT_TOKEN": "secret://old-bot",
            "SLACK_APP_TOKEN": "secret://old-app",
        },
        "bots": {"momo": {"bot": "Momo", **grant}},
    }


RULES_GRANT = {
    "allow_senders": [],
    "allow_conversations": [listening.placeholder("momo")],
    "listen": _rules("everyone"),
}


def test_a_token_only_save_keeps_listen() -> None:
    entry = _save(_stored(**RULES_GRANT), {"tokens": {"bot_token": "xoxb-new"}})
    assert entry["bots"]["momo"]["listen"] == _rules("everyone")
    assert entry["bots"]["momo"]["allow_senders"] == []


def test_a_sender_edit_drops_listen() -> None:
    entry = _save(_stored(**RULES_GRANT), {"allow_senders": ["U_ANA"]})
    grant = entry["bots"]["momo"]
    assert "listen" not in grant and grant["allow_senders"] == ["U_ANA"]
    # The placeholder stays: the edited Bot hears those senders in DMs only, never wider.
    assert grant["allow_conversations"] == [listening.placeholder("momo")]


def test_a_save_refuses_listen_beside_a_sender_list() -> None:
    from kiro_crew.bot_channels import ChannelRequestError

    with pytest.raises(ChannelRequestError) as err:
        _save(_stored(**{**RULES_GRANT, "allow_senders": ["U_ANA"]}), {})
    assert err.value.code == "invalid_listen"


# --- the switch in an older build ---------------------------------------------------


def test_the_section_builder_ignores_a_key_it_does_not_know() -> None:
    """An older build's builder reads named keys only, so a newer switch in the file
    changes nothing there; this build reads its own switch only as a real true."""
    from kiro_crew.config.sections_channels import build_channel_servers_config

    assert build_channel_servers_config({"a_switch_from_a_later_build": True}) == (
        build_channel_servers_config({})
    )
    assert build_channel_servers_config({"slack_listen_rules": "yes"}).slack_listen_rules is False
    assert build_channel_servers_config({"slack_listen_rules": True}).slack_listen_rules is True


# --- what the host hands the server --------------------------------------------------


@pytest.mark.parametrize("on", [True, False])
def test_the_host_hands_the_server_rules_only_for_bots_read_by_them(
    on: bool, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from kiro_crew.channel_host import host

    monkeypatch.setattr(host, "_gate_env", lambda: {})
    spec = _shared(
        _entry("lego", allow_senders=["U_ANA"]), _new_form("rulo", dms="everyone"), on=on
    )
    env = host.ServerProcess(spec, tmp_path, dict)._child_env()
    assert json.loads(env["CHANNEL_ALLOW_SENDERS"]) == {"lego": ["U_ANA"], "rulo": []}
    if on:
        assert json.loads(env["CHANNEL_LISTEN"]) == {"rulo": _rules("everyone")}
    else:
        assert "CHANNEL_LISTEN" not in env
    relayed = host.ServerProcess(listen_rights.off_relay(spec), tmp_path, dict)._child_env()
    assert "CHANNEL_LISTEN" not in relayed
