"""Slack listening rules: the model and evaluator, how an entry is read, shared routing,
the rights a delivered message gets, and the save carry.

``kiro_crew.channel_host.listening`` is the one answer; these tests pin it without a
server. ``test/channel_slack/test_channel_slack_listen.py`` runs it in the real Slack
server against the fake Slack.
"""

from __future__ import annotations

import copy
import sys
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
        "command": [sys.executable, "-m", "kirocrew_channel_slack"],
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


def test_an_entry_without_listen_is_read_by_its_lists_with_the_switch_off() -> None:
    # With the switch on it is read by the rules its lists say: test_channel_listen_move.py.
    raw = _entry(allow_senders=["U_ANA"], allow_conversations=["C1"])
    bot = _bot(raw, on=False)
    assert bot.listen is None and bot.listen_refused == ""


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
    legacy = _entry("lego", allow_senders=["*"])  # no list: the rest is mine
    spec = _shared(legacy, _new_form("rulo"))
    assert claim_conflict(spec.bots) is None
    assert _taker(spec, "C_ANY") == ["lego"]
    assert _taker(spec, "D1", "im") == ["lego"]


@pytest.mark.parametrize(
    ("second", "code"),
    [
        (_entry("lego", allow_senders=["*"]), "shared_all"),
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
    spec = _shared(_entry("a", allow_senders=["U1"]), _entry("b", allow_senders=["U2"]), on=False)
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


# --- two Bots in one entry ---------------------------------------------------------

_ALL = {"channel": "all", "hear": "all_messages"}
_NAMED = {"channel": "C_NAMED", "hear": "all_messages"}


def _one_entry(*raws: dict[str, Any]) -> dict[str, Any]:
    """One ``channel_servers`` entry holding the bots of every *raws*."""
    raw = copy.deepcopy(raws[0])
    for other in raws[1:]:
        raw["bots"].update(copy.deepcopy(other["bots"]))
    for key, bot in raw["bots"].items():
        bot.pop("session")
        bot["bot"] = key.title()
    return raw


def _grouped(raw: dict[str, Any]) -> tuple[list[ServerSpec], dict[str, dict[str, Any]]]:
    from kiro_crew.channel_host.grouping import group_servers

    spec = parse_server("slack-pair", raw)
    assert spec is not None
    return group_servers([listen_rights.switched(spec, True)], lambda env: env)


def test_one_entry_routes_a_named_channel_to_the_bot_that_names_it(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from kiro_crew.channel_host import host

    raw = _one_entry(
        _new_form("momo", channels=[_NAMED]),
        _new_form("lego", dms="everyone", channels=[_ALL]),
    )
    run, state = _grouped(raw)
    (spec,) = run
    assert state == {}
    assert spec.routes and not spec.shared and spec.name == "slack-pair"
    assert _taker(spec, "C_NAMED") == ["momo"]
    assert _taker(spec, "C_B") == ["lego"]
    assert _taker(spec, "D1", "im") == ["lego"]
    monkeypatch.setattr(host, "_gate_env", lambda: {})
    env = host.ServerProcess(spec, tmp_path, dict)._child_env()
    assert set(json.loads(env["CHANNEL_CONVERSATIONS"])) == {"momo", "lego"}


@pytest.mark.parametrize(
    ("momo", "lego", "code", "conversation"),
    [
        ({"channels": [_ALL]}, {"channels": [_ALL]}, "shared_all", ""),
        ({"dms": "everyone"}, {"dms": ["U_ANA"]}, "shared_direct_messages", ""),
        ({"channels": [_NAMED]}, {"channels": [_NAMED]}, "shared_conversation", "C_NAMED"),
    ],
)
def test_one_entry_whose_bots_clash_is_refused_with_the_reason(
    momo: dict[str, Any],
    lego: dict[str, Any],
    code: str,
    conversation: str,
    tmp_path: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from kiro_crew.bot_channels import connections_for
    from kiro_crew.channel_host.settings import entry_fingerprint

    raw = _one_entry(_new_form("momo", **momo), _new_form("lego", **lego))
    with caplog.at_level("WARNING"):
        run, state = _grouped(raw)
    assert run == []
    assert state["slack-pair"]["refused"] == code
    assert "not started" in caplog.text
    applied = {"slack-pair": entry_fingerprint(raw)}
    for bot, mate in (("Momo", "Lego"), ("Lego", "Momo")):
        (row,) = connections_for(
            {"slack-pair": raw}, bot, bot.lower(), tmp_path, applied, shared=state
        )
        assert (row["refused"], row["refused_bot"], row["refused_second"]) == (code, mate, "")
        assert row["refused_conversation"] == conversation
        assert row["server"] == "slack-pair"


def test_one_entry_of_old_lists_keeps_today_s_behaviour(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import host

    raw = _one_entry(
        _entry("momo", allow_senders=["*"], allow_conversations=["C_NAMED"]),
        _entry("lego", allow_senders=["*"]),
    )
    run, state = _grouped(raw)
    (spec,) = run
    assert state == {}
    assert not spec.routes
    # Older than listening rules: both hear the named channel, as on main.
    assert _taker(spec, "C_NAMED") == ["momo", "lego"]
    assert _taker(spec, "C_B") == ["lego"]
    monkeypatch.setattr(host, "_gate_env", lambda: {})
    assert "CHANNEL_CONVERSATIONS" not in host.ServerProcess(spec, tmp_path, dict)._child_env()


# --- rights ------------------------------------------------------------------------


def test_a_rules_bot_gets_no_trust_and_a_reply_for_what_was_delivered() -> None:
    bot = _bot(_new_form(dms="everyone"))
    assert not listen_rights.trusts(bot)
    admits = listen_rights.reply_admits(bot, lambda user_id: False)
    assert admits("U_ANA") and not admits("*") and not admits("")


def test_a_legacy_bot_keeps_its_own_answer() -> None:
    bot = _bot(_entry(allow_senders=["U_ANA"]), on=False)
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


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize(
    "request_",
    [
        {"allow_senders": ["U_ANA"]},
        {"add_senders": ["U_ANA"]},
        {"remove_senders": ["U_ANA"]},
        {"allow_conversations": ["C1"]},
        {"add_conversations": ["C1"]},
        {"remove_conversations": ["listen:momo"]},
    ],
)
def test_a_list_edit_of_a_rules_entry_is_refused_switch_on_or_off(
    on: bool, request_: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.bot_channels import ChannelRequestError

    monkeypatch.setattr(listen_rights, "switch_on", lambda: on)
    with pytest.raises(ChannelRequestError) as err:
        _save(_stored(**RULES_GRANT), request_)
    assert err.value.code == "listen_rules_kept"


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
        # lego, named people with no list, stays on its lists: only rulo has rules.
        assert json.loads(env["CHANNEL_LISTEN"]) == {"rulo": _rules("everyone")}
    else:
        assert "CHANNEL_LISTEN" not in env
    relayed = host.ServerProcess(listen_rights.off_relay(spec), tmp_path, dict)._child_env()
    assert "CHANNEL_LISTEN" not in relayed


def test_the_switch_is_read_as_the_gateway_started(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard import dev_switches_at_start

    monkeypatch.setattr(dev_switches_at_start, "_at_start", None)
    assert listen_rights.switch_on() is False
    on = SimpleNamespace(channel_servers=SimpleNamespace(slack_listen_rules=True))
    dev_switches_at_start.record(on)
    assert listen_rights.switch_on() is True


def test_a_control_in_a_channel_all_covers_reaches_the_bot() -> None:
    rules = listening.parse(_rules(channels=[{"channel": "all", "hear": "all_messages"}]))
    stop = _data("C1", "U_STRANGER", kind="stop", thread="1.0")
    assert listening.decide(rules, stop) == DELIVER
    assert listening.decide(rules, {**stop, "channel_kind": ""}) == DROP


@pytest.mark.parametrize(
    ("channels", "mention", "bot", "verdict"),
    [
        ([{"channel": "G7", "hear": "mentions"}], True, False, DELIVER),
        ([{"channel": "G7", "hear": "all_messages"}], True, False, DELIVER),
        ([{"channel": "G7", "hear": "all_messages"}], False, False, DROP),  # only mentions
        # Both as a channel and as a group DM these rules deliver it: delivered.
        ([{"channel": "all", "hear": "all_messages"}], True, False, DELIVER),
        ([{"channel": "all", "hear": "all_messages"}], False, False, DROP),
        ("none", True, False, KNOCK),
        ("none", True, True, DROP),  # a bot never knocks
    ],
)
def test_a_mention_slack_named_no_kind_for(
    channels: Any, mention: bool, bot: bool, verdict: str
) -> None:
    """An ``app_mention`` in a private channel names no kind: the id the owner named
    hears its mentions; any other is delivered only where the rules would deliver it
    both as a channel and as a group DM, else a person's mention knocks."""
    rules = listening.parse(_rules("everyone", channels))
    data = _data("G7", mention=mention, bot=bot, channel_kind="")
    assert listening.decide(rules, data) == verdict


@pytest.mark.parametrize(
    ("dms", "verdict"),
    [("everyone", DELIVER), (["U_ANA"], DELIVER), (["U_BO"], KNOCK), ("nobody", KNOCK)],
)
def test_an_untyped_mention_under_all_is_delivered_only_where_both_readings_deliver(
    dms: Any, verdict: str
) -> None:
    """A group DM would follow the DM rule, a channel the ``all`` entry: delivered only
    when both let Ana in, so no reading widens what the rules say."""
    rules = listening.parse(_rules(dms, [{"channel": "all", "hear": "mentions"}]))
    assert listening.decide(rules, _data("G7", "U_ANA", mention=True, channel_kind="")) == verdict


def test_a_known_group_dm_follows_the_dm_rule_even_when_its_id_is_named() -> None:
    rules = listening.parse(_rules(["U_ANA"], [{"channel": "G7", "hear": "all_messages"}]))
    group = lambda user: _data("G7", user, mention=True, channel_kind="mpim")  # noqa: E731
    assert listening.decide(rules, group("U_ANA")) == DELIVER
    assert listening.decide(rules, group("U_BO")) == KNOCK
    assert listening.decide(rules, {**group("U_ANA"), "is_mention": "false"}) == DROP


def test_a_named_private_channel_routes_to_the_bot_that_names_it() -> None:
    rules = _new_form("rulo", dms="everyone", channels=[{"channel": "G7", "hear": "mentions"}])
    rest = _new_form("rest", channels=[{"channel": "all", "hear": "all_messages"}])
    spec = _shared(rules, rest)
    assert _taker(spec, "G7", "") == ["rulo"]
    assert _taker(spec, "G8", "") == ["rest"]
    assert _taker(spec, "G7", "mpim") == ["rulo"]  # the DM taker, by the kind


def test_a_legacy_entry_keeps_today_s_list_edit() -> None:
    entry = _save(_stored(allow_senders=["U_BO"]), {"add_senders": ["U_ANA"]})
    assert entry["bots"]["momo"]["allow_senders"] == ["U_BO", "U_ANA"]


def test_the_bots_page_read_says_whether_an_entry_holds_readable_rules(tmp_path: Any) -> None:
    from kiro_crew.bot_channels import connections_for

    rules = _new_form("momo", dms="everyone")
    rules["bots"]["momo"]["bot"] = "Momo"
    broken = copy.deepcopy(rules)
    broken["bots"]["momo"]["listen"] = {"v": 1}
    legacy = _entry("momo", allow_senders=["U_ANA"])
    legacy["bots"]["momo"]["bot"] = "Momo"
    for raw, want in ((rules, True), (broken, True), (legacy, None)):
        raw["bots"]["momo"].pop("session", None)
        rows = connections_for({"slack-momo": raw}, "Momo", "momo", tmp_path, {})
        assert [r.get("listen_rules") for r in rows] == [want]
        # The stand-in is never shown as a conversation.
        assert all("listen:momo" not in r["allow_conversations"] for r in rows)


@pytest.mark.parametrize(
    ("on", "saved_on", "relay", "readable", "state"),
    [
        (True, True, False, True, "active"),
        (False, False, False, True, "off"),
        (False, True, False, True, "waiting"),
        (True, True, True, True, "relay"),
        (True, True, False, False, "unreadable"),
    ],
)
def test_the_bots_page_read_says_whether_the_rules_are_read_now(
    on: bool,
    saved_on: bool,
    relay: bool,
    readable: bool,
    state: str,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.bot_channels import connections_for

    monkeypatch.setattr(listen_rights, "switch_on", lambda: on)
    raw = _new_form("momo", dms="everyone")
    raw["env"]["CHANNEL_REAL"] = "1"
    raw["bots"]["momo"]["bot"] = "Momo"
    raw["bots"]["momo"].pop("session")
    if not readable:
        raw["bots"]["momo"]["listen"] = {"v": 1}
    (row,) = connections_for(
        {"slack-momo": raw}, "Momo", "momo", tmp_path, {}, relay=relay, saved_on=saved_on
    )
    assert (row["listen_rules"], row["listen_state"]) == (True, state)
    assert row["allow_conversations"] == []  # the stand-in shows nowhere
