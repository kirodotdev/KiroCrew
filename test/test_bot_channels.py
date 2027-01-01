"""A Bot's channel connections from the Bots page (``/api/members/{slug}/channels``).

The catalog builds a ``channel_servers.servers`` entry the host's own parser accepts,
tokens go to the vault and never come back, and the gateway gives a Bot-named entry
to that Bot's chat (``channel_host.bot_grant``). Spec: channel-host.md, "The Bots page".
"""

from __future__ import annotations

import json
import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import bot_channels
from kiro_crew.channel_host import bot_grant
from kiro_crew.channel_host.host import server_dir
from kiro_crew.channel_host.settings import BotSpec, ServerSpec, entry_fingerprint, parse_server
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig, config_path

MOMO = "momo"
BOT_TOKEN = "xoxb-test-bot"
APP_TOKEN = "xapp-test-app"
OWNER = "W0177LYHHB9"
#: An absolute interpreter path on every OS: an entry's command[0] must be one.
PY = sys.executable


def _request(**over):
    body = {
        "tokens": {"bot_token": BOT_TOKEN, "app_token": APP_TOKEN},
        "allow_senders": [OWNER],
    }
    body.update(over)
    return body


def _entry(*, now=5.0, rev="r1", current=None, python="", **over):
    creating = current is None
    parsed = bot_channels.parse_request("slack", _request(**over), creating=creating)
    return bot_channels.build_entry(
        "slack", MOMO, MOMO, parsed, now=now, rev=rev, current=current, python=python
    )


def _relay_entry(*, rev="r1", current=None, **over):
    """An entry saved with ``slack.transport: relay``: no token, one channel."""
    body = {"tokens": {}, "allow_senders": [OWNER], "allow_conversations": ["C0MOMO"], **over}
    if "allow_conversations" in over and over["allow_conversations"] is None:
        body.pop("allow_conversations")
    parsed = bot_channels.parse_request("slack", body, creating=current is None, relay=True)
    return bot_channels.build_entry(
        "slack", MOMO, MOMO, parsed, now=5.0, rev=rev, current=current, relay=True
    )


def _key_file(root, server="slack-momo", bot=MOMO):
    path = root / "keys" / server / f"{bot}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"url": "http://127.0.0.1:1", "key": "k"}), encoding="utf-8")


class TestCatalog:
    def test_the_entry_passes_the_hosts_parser_and_names_the_bot(self):
        spec = parse_server("slack-momo", _entry(python=PY))
        assert spec is not None
        assert spec.channel_type == "slack"
        assert spec.bots == (BotSpec(MOMO, "", (OWNER,), MOMO),)
        assert spec.command == (PY, "-P", "-m", "kirocrew_channel_slack")

    def test_the_entry_holds_this_saves_references_never_a_token(self):
        entry = _entry()
        text = json.dumps(entry)
        assert BOT_TOKEN not in text and APP_TOKEN not in text
        assert entry["env"]["SLACK_BOT_TOKEN"] == "secret://channel-slack-momo-bot_token-r1"
        assert entry["env"]["SLACK_APP_TOKEN"] == "secret://channel-slack-momo-app_token-r1"
        # The server reads the bot's own user id from auth.test.
        assert "SLACK_BOT_USER_ID" not in entry["env"]

    def test_an_edit_keeps_the_reference_of_a_token_left_out(self):
        first = _entry(rev="r1")
        edit = _entry(rev="r2", current=first, tokens={"app_token": "xapp-new"})
        assert edit["env"]["SLACK_BOT_TOKEN"] == "secret://channel-slack-momo-bot_token-r1"
        assert edit["env"]["SLACK_APP_TOKEN"] == "secret://channel-slack-momo-app_token-r2"

    def test_an_edit_with_no_stored_token_to_keep_is_refused(self):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _entry(current={"env": {}}, tokens={})
        assert caught.value.code == "missing_bot_token"

    @pytest.mark.parametrize(
        ("over", "code"),
        [
            ({"tokens": {"bot_token": BOT_TOKEN}}, "missing_app_token"),
            ({"tokens": {"bot_token": "xapp-wrong", "app_token": APP_TOKEN}}, "invalid_bot_token"),
            ({"tokens": {"bot_token": "xoxb-a b", "app_token": APP_TOKEN}}, "invalid_bot_token"),
            ({"tokens": "x"}, "invalid_tokens"),
            ({"allow_senders": []}, "missing_allow_senders"),
            ({"allow_senders": ["not an id"]}, "invalid_allow_senders"),
        ],
    )
    def test_a_bad_request_is_refused_by_field(self, over, code):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.parse_request("slack", _request(**over), creating=True)
        assert caught.value.code == code
        assert BOT_TOKEN not in str(caught.value)

    @pytest.mark.parametrize(
        "bad", ["B0177", "T0177", "C0177", "u0177", "U", "U0177 W0188", 5, None, ["U0177"]]
    )
    def test_an_owner_id_that_is_not_a_member_id_is_refused(self, bad):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.parse_request("slack", _request(owner_id=bad), creating=True)
        assert caught.value.code == "invalid_owner_id"

    def test_the_owner_id_is_written_kept_and_cleared(self, tmp_path):
        first = _entry(owner_id=" U0OWNER1 ")
        assert first["bots"][MOMO]["owner_id"] == "U0OWNER1"
        spec = parse_server("slack-momo", first)
        assert spec is not None and spec.bots[0].owner_id == "U0OWNER1"
        # Left out of the body: the stored one is kept.
        kept = bot_channels.build_entry(
            "slack",
            MOMO,
            MOMO,
            bot_channels.parse_request("slack", _request(tokens={}), creating=False),
            now=6.0,
            rev="r2",
            current=first,
        )
        assert kept["bots"][MOMO]["owner_id"] == "U0OWNER1"
        # An empty string clears it.
        cleared = _entry(rev="r3", current=first, tokens={}, owner_id="")
        assert "owner_id" not in cleared["bots"][MOMO]
        rows = bot_channels.connections_for({"slack-momo": first}, MOMO, MOMO, tmp_path, {})
        assert rows[0]["owner_id"] == "U0OWNER1"

    def test_an_omitted_owner_id_under_a_key_edited_by_hand_is_dropped(self):
        first = _entry(owner_id="U0OWNER1")
        first["bots"]["renamed"] = first["bots"].pop(MOMO)
        edit = _entry(rev="r2", current=first, tokens={}, allow_conversations=[])
        assert "owner_id" not in edit["bots"][MOMO]

    def test_an_unreadable_owner_id_keeps_the_bot_and_names_nobody(self):
        entry = _entry()
        entry["bots"][MOMO]["owner_id"] = ["U0OWNER1"]
        spec = parse_server("slack-momo", entry)
        assert spec is not None and spec.bots[0].owner_id == ""

    def test_the_wildcard_is_saved_beside_a_channel(self):
        entry = _entry(allow_senders=[OWNER, " * ", "*"], allow_conversations=["C0TEAM"])
        assert entry["bots"][MOMO]["allow_senders"] == [OWNER, "*"]
        assert entry["bots"][MOMO]["allow_conversations"] == ["C0TEAM"]

    @pytest.mark.parametrize(
        "conversations",
        [None, [], ["D0DIRECT"]],
        ids=["no list sent", "an empty list", "only a one-to-one direct message"],
    )
    def test_the_wildcard_with_no_channel_is_refused(self, conversations):
        over = {} if conversations is None else {"allow_conversations": conversations}
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _entry(allow_senders=[OWNER, "*"], **over)
        assert caught.value.code == "everyone_needs_channel"

    def test_the_wildcard_is_checked_against_the_channels_an_edit_keeps(self):
        first = _entry(allow_conversations=["C0TEAM"])
        # The edit sends no list: the stored channel is the one "*" stands on.
        kept = _entry(rev="r2", current=first, tokens={}, allow_senders=["*"])
        assert kept["bots"][MOMO]["allow_conversations"] == ["C0TEAM"]
        # Clearing the list under a saved "*" is refused too.
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _entry(rev="r3", current=kept, tokens={}, allow_senders=["*"], allow_conversations=[])
        assert caught.value.code == "everyone_needs_channel"

    @pytest.mark.parametrize("bad", ["**", "*U0177", "U0177*", "?"])
    def test_only_the_wildcard_itself_is_taken_beside_the_ids(self, bad):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _entry(allow_senders=[bad], allow_conversations=["C0TEAM"])
        assert caught.value.code == "invalid_allow_senders"

    def test_the_wildcard_is_no_conversation(self):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _entry(allow_conversations=["*"])
        assert caught.value.code == "invalid_allow_conversations"

    def test_an_edit_may_leave_the_tokens_out(self):
        parsed = bot_channels.parse_request("slack", _request(tokens={}), creating=False)
        assert parsed["tokens"] == {}

    def test_an_unknown_channel_type_is_refused(self):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.parse_request("telegram", _request(), creating=True)
        assert caught.value.code == "unknown_channel_type"

    def test_the_read_says_whether_a_token_is_stored_and_never_returns_one(self, tmp_path):
        rows = bot_channels.connections_for({"slack-momo": _entry()}, MOMO, MOMO, tmp_path, {})
        assert rows == [
            {
                "entry": "slack-momo",
                "server": "slack-momo",
                "channel_type": "slack",
                "managed": True,
                "valid": True,
                "real": True,
                "allow_senders": [OWNER],
                "allow_conversations": [],
                "owner_id": "",
                "denied": False,
                "held": "",
                "restart_needed": True,
                "taken_over": False,
                "credentials_rejected": False,
                "unreachable": False,
                "connecting": False,
                "inbox_unreadable": False,
                "bot_id_changed": False,
                "has_bot_token": True,
                "has_app_token": True,
                "needs_tokens": False,
            }
        ]

    def test_restart_needed_follows_the_entry_the_host_runs(self, tmp_path):
        running = _entry(now=10.0)
        _key_file(tmp_path)
        applied = {"slack-momo": entry_fingerprint(running)}
        row = bot_channels.connections_for({"slack-momo": running}, MOMO, MOMO, tmp_path, applied)[
            0
        ]
        assert row["restart_needed"] is False
        # Edited since the host started (a save while the gateway was starting
        # included): a respawn rewrites the key file, but the host still runs the
        # entry it started with, so the restart is still needed.
        edited = _entry(now=5.0, current=running, tokens={}, allow_senders=[OWNER, "U0ABC"])
        row = bot_channels.connections_for({"slack-momo": edited}, MOMO, MOMO, tmp_path, applied)[0]
        assert row["restart_needed"] is True

    def test_issue_56763_a_key_file_of_a_server_that_does_not_listen_needs_a_restart(
        self, tmp_path
    ):
        # The key file of an earlier start, and a host that says the server is down.
        entry = _entry()
        _key_file(tmp_path)
        applied = {"slack-momo": entry_fingerprint(entry)}
        asked: list[str] = []

        def down(server):
            asked.append(server)
            return False

        row = bot_channels.connections_for(
            {"slack-momo": entry}, MOMO, MOMO, tmp_path, applied, listening=down
        )[0]
        assert row["restart_needed"] is True and asked == ["slack-momo"]

    def test_issue_59370_a_running_slack_row_says_its_server_cannot_reach_slack(self, tmp_path):
        # The server listens and the Bot's key file exists, but the server has not
        # reached Slack for a minute: the row says so instead of "Connected".
        entry = _entry()
        _key_file(tmp_path)
        applied = {"slack-momo": entry_fingerprint(entry)}
        status = server_dir(tmp_path, "slack-momo") / "status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"state": "unreachable", "at": 1.0}), encoding="utf-8")
        row = bot_channels.connections_for({"slack-momo": entry}, MOMO, MOMO, tmp_path, applied)[0]
        assert row["unreachable"] is True and row["restart_needed"] is False
        # The next good connection writes no state: the row reads "Connected" again.
        status.write_text(json.dumps({"state": "", "at": 2.0}), encoding="utf-8")
        row = bot_channels.connections_for({"slack-momo": entry}, MOMO, MOMO, tmp_path, applied)[0]
        assert row["unreachable"] is False and row["restart_needed"] is False

    @pytest.mark.parametrize("written", [None, {"state": "connecting"}, {"state": ["x"]}])
    def test_a_running_slack_row_reads_connected_without_a_slack_state(self, tmp_path, written):
        # The Rust build writes no status.json: no file is no word on Slack, never
        # WeCom's "connecting"; nor is a state no Slack server writes.
        entry = _entry()
        _key_file(tmp_path)
        if written is not None:
            status = server_dir(tmp_path, "slack-momo") / "status.json"
            status.parent.mkdir(parents=True)
            status.write_text(json.dumps(written), encoding="utf-8")
        applied = {"slack-momo": entry_fingerprint(entry)}
        row = bot_channels.connections_for({"slack-momo": entry}, MOMO, MOMO, tmp_path, applied)[0]
        # Every state flag a row carries: WeCom's server writes them all.
        states = bot_channels.CHANNEL_TYPES["wecom"].statuses
        assert not any(row[s] for s in states) and row["restart_needed"] is False

    def test_a_slack_status_an_earlier_run_left_is_not_read_while_none_runs(self, tmp_path):
        entry = _entry()
        applied = {"slack-momo": entry_fingerprint(entry)}
        status = server_dir(tmp_path, "slack-momo") / "status.json"
        status.parent.mkdir(parents=True)
        status.write_text(json.dumps({"state": "unreachable", "at": 1.0}), encoding="utf-8")
        row = bot_channels.connections_for({"slack-momo": entry}, MOMO, MOMO, tmp_path, applied)[0]
        assert row["unreachable"] is False and row["restart_needed"] is True

    def test_an_entry_the_policy_denied_never_asks_for_a_restart(self, tmp_path):
        # No restart starts it while the channels policy denies it, so the row
        # says it is denied instead of asking for one.
        servers = {"slack-momo": _entry()}
        row = bot_channels.connections_for(
            servers, MOMO, MOMO, tmp_path, {}, frozenset({"slack-momo"})
        )[0]
        assert row["denied"] is True and row["restart_needed"] is False

    def test_needs_tokens_follows_the_hosts_socket_mode_skip(self, tmp_path):
        # A Bots-page entry with no token and no credentials file is the one the host
        # skips on Socket Mode; tokens or a file mean it starts.
        bare = _relay_entry()
        row = bot_channels.connections_for({"slack-momo": bare}, MOMO, MOMO, tmp_path, {})[0]
        assert row["needs_tokens"] is True
        with_file = {**bare, "env": {**bare["env"], "SLACK_ENV_FILE": "/owner/slack.env"}}
        row = bot_channels.connections_for({"slack-momo": with_file}, MOMO, MOMO, tmp_path, {})[0]
        assert row["needs_tokens"] is False
        row = bot_channels.connections_for({"slack-momo": _entry()}, MOMO, MOMO, tmp_path, {})[0]
        assert row["needs_tokens"] is False

    def test_restart_needed_while_no_key_file_exists(self, tmp_path):
        entry = _entry()
        applied = {"slack-momo": entry_fingerprint(entry)}
        row = bot_channels.connections_for({"slack-momo": entry}, MOMO, MOMO, tmp_path, applied)[0]
        assert row["restart_needed"] is True

    def test_a_hand_written_grant_with_a_bad_sender_list_is_still_listed(self, tmp_path):
        hand = {"command": [PY], "bots": {"b": {"bot": MOMO, "allow_senders": None}}}
        row = bot_channels.connections_for({"mine": hand}, MOMO, MOMO, tmp_path, {})[0]
        assert row["allow_senders"] == [] and row["valid"] is False

    def test_a_hand_written_entry_is_listed_as_not_managed(self, tmp_path):
        hand = {"command": [PY], "bots": {"b": {"bot": MOMO, "allow_senders": []}}}
        row = bot_channels.connections_for({"mine": hand}, MOMO, MOMO, tmp_path, {})[0]
        assert row["managed"] is False


class TestRelayTransport:
    def test_a_relay_entry_holds_no_token_and_passes_the_hosts_parser(self):
        entry = _relay_entry()
        assert "SLACK_BOT_TOKEN" not in entry["env"] and "SLACK_APP_TOKEN" not in entry["env"]
        assert entry["env"]["CHANNEL_REAL"] == "1"
        spec = parse_server("slack-momo", entry)
        assert spec is not None and spec.bots[0].allow_conversations == ("C0MOMO",)

    def test_a_typed_token_is_still_referenced_over_the_relay(self):
        entry = _relay_entry(tokens={"bot_token": BOT_TOKEN})
        assert entry["env"]["SLACK_BOT_TOKEN"] == "secret://channel-slack-momo-bot_token-r1"
        assert "SLACK_APP_TOKEN" not in entry["env"]

    @pytest.mark.parametrize("conversations", [None, [], ["D0DM"], ["D0DM", "D0OTHER"]])
    def test_a_create_without_a_channel_id_is_refused(self, conversations):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _relay_entry(allow_conversations=conversations)
        assert caught.value.code == "relay_needs_channel"

    def test_a_channel_beside_a_dm_is_enough(self):
        entry = _relay_entry(allow_conversations=["D0DM", "G0PRIV"])
        assert entry["bots"][MOMO]["allow_conversations"] == ["D0DM", "G0PRIV"]

    def test_an_edit_keeps_the_stored_channel_list(self):
        first = _relay_entry()
        edit = _relay_entry(rev="r2", current=first, allow_conversations=None)
        assert edit["bots"][MOMO]["allow_conversations"] == ["C0MOMO"]

    def test_a_relay_edit_keeps_the_entrys_credentials_file(self, tmp_path):
        # Socket Mode reads the tokens from this file once the transport goes back.
        first = _relay_entry()
        first["env"]["SLACK_ENV_FILE"] = "/owner/slack.env"
        edit = _relay_entry(rev="r2", current=first, allow_conversations=["C0OTHER"])
        assert edit["env"]["SLACK_ENV_FILE"] == "/owner/slack.env"
        row = bot_channels.connections_for({"slack-momo": edit}, MOMO, MOMO, tmp_path, {})[0]
        assert row["needs_tokens"] is False

    def test_an_edit_keeping_a_padded_dm_only_list_is_refused(self):
        # The host strips a hand-edited " D01 " to a DM id, which the relay never carries.
        first = _relay_entry()
        first["bots"][MOMO]["allow_conversations"] = [" D01 "]
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _relay_entry(rev="r2", current=first, allow_conversations=None)
        assert caught.value.code == "relay_needs_channel"

    def test_an_edit_over_a_socket_entry_with_no_channel_is_refused(self):
        # A Socket Mode entry listening everywhere has no channel the relay carries.
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _relay_entry(rev="r2", current=_entry(), allow_conversations=None)
        assert caught.value.code == "relay_needs_channel"

    def test_socket_mode_still_needs_both_tokens(self):
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            bot_channels.parse_request(
                "slack", _request(tokens={}, allow_conversations=["C0MOMO"]), creating=True
            )
        assert caught.value.code == "missing_bot_token"
        # A relay entry edited after the transport went back to socket needs them too.
        with pytest.raises(bot_channels.ChannelRequestError) as caught:
            _entry(current=_relay_entry(), tokens={})
        assert caught.value.code == "missing_bot_token"


class TestSettings:
    def test_a_bot_entry_may_name_a_bot_instead_of_a_session(self):
        spec = parse_server("s", {"command": [PY], "bots": {"b": {"bot": MOMO}}})
        assert spec is not None and spec.bots[0].crew_bot == MOMO

    def test_a_bot_entry_naming_both_is_skipped(self):
        spec = parse_server(
            "s", {"command": [PY], "bots": {"b": {"bot": MOMO, "session": "dashboard:x"}}}
        )
        assert spec is not None and spec.bots == ()

    def test_a_bot_entry_naming_neither_is_skipped(self):
        spec = parse_server("s", {"command": [PY], "bots": {"b": {}}})
        assert spec is not None and spec.bots == ()


def _cfg(previews: dict | None = None, servers: dict | None = None):
    return SimpleNamespace(
        agents={MOMO: object()},
        channel_servers=SimpleNamespace(servers=servers or {}),
        dashboard=SimpleNamespace(feature_previews=previews or {}),
    )


class TestGrant:
    def _servers(self):
        return {"slack-momo": _entry(now=1.0)}

    def test_nothing_is_mounted_while_no_host_runs(self):
        # The live config's grant is not enough: no host runs to answer the facade.
        with patch("kiro_crew.channel_host.boot.host_grants", {}):
            assert bot_grant.granted_servers(MOMO) == {}

    def test_the_facade_is_mounted_from_the_running_hosts_grants_for_that_bot_only(self):
        spec = parse_server("slack-momo", self._servers()["slack-momo"])
        assert spec is not None
        grants = bot_grant.grant_facades([spec], "/h")
        assert list(grants) == [MOMO]
        with patch("kiro_crew.channel_host.boot.host_grants", grants):
            mounted = bot_grant.granted_servers(MOMO)
            # Matched by the exact Bot name, never a slug two names may share.
            other = bot_grant.granted_servers("Momo")
        assert list(mounted) == ["slack"]
        assert mounted["slack"]["args"][-4:] == ["--server", "slack-momo", "--bot", MOMO]
        assert BOT_TOKEN not in json.dumps(mounted)
        assert other == {}

    @pytest.mark.parametrize("later", [False, True])
    def test_three_grants_on_one_server_keep_three_facades_and_existing_aliases(self, later):
        spec = ServerSpec(
            "slack-shared",
            (PY,),
            {},
            "",
            tuple(BotSpec(name, "", (), crew_bot=MOMO) for name in ("first", "second", "third")),
            channel_type="slack",
            shared=True,
        )
        specs = [spec]
        if later:
            specs.append(
                ServerSpec(
                    "slack-shared-third", (PY,), {}, "", (spec.bots[0],), channel_type="slack"
                )
            )
        grants = bot_grant.grant_facades(specs, "/h")[MOMO]
        if later:
            assert grants.pop("slack-shared-third")["args"][-4:] == [
                "--server",
                "slack-shared-third",
                "--bot",
                "first",
            ]
        assert len(grants) == 3
        assert grants["slack"]["args"][-1] == "first"
        assert grants["slack-shared"]["args"][-1] == "second"
        assert {tuple(g["args"][-4:]) for g in grants.values()} == {
            ("--server", spec.name, "--bot", name) for name in ("first", "second", "third")
        }

    def test_a_slug_bound_to_another_bot_gives_no_chat(self):
        cfg = _cfg()
        cfg.agents["Other"] = object()
        with (
            patch("kiro_crew.members.member_slug", return_value=MOMO),
            patch(
                "kiro_crew.members.read_dm_binding",
                return_value={"member": "Other", "slot_key": "member-momo"},
            ),
        ):
            assert bot_grant._bot_chat_session(cfg, MOMO) is None
            assert bot_grant._bot_chat_session(cfg, "Other") == "dashboard:member-momo"

    def test_the_grant_is_added_after_the_app_servers_and_a_same_name_server_wins(self):
        facade = bot_grant.facade_entry("slack-momo", MOMO, "/h")
        spec = {"mcpServers": {"kiro": {"command": "k"}}, "tools": ["@kiro"]}
        with (
            patch(
                "kiro_crew.members.member_identity_for_session",
                return_value={"slug": MOMO, "name": MOMO},
            ),
            patch.object(bot_grant, "granted_servers", return_value={"slack": facade}),
        ):
            out = bot_grant.with_granted_servers(spec, "dashboard:member-momo")
            taken = bot_grant.with_granted_servers(
                {"mcpServers": {"slack": {"command": "mine"}}}, "dashboard:member-momo"
            )
        assert out["mcpServers"]["slack"] == facade and out["tools"] == ["@kiro", "@slack"]
        assert spec["mcpServers"] == {"kiro": {"command": "k"}}
        assert taken["mcpServers"]["slack"] == {"command": "mine"}

    def test_an_app_change_does_not_see_the_grant(self):
        # The grant never enters the app-server record, so a reconcile after an
        # app change cannot read it as taken away and reset the Bot's chat.
        from kiro_crew import bot_chat_app_tools as tools_mod

        facade = bot_grant.facade_entry("slack-momo", MOMO, "/h")
        with (
            patch(
                "kiro_crew.members.member_identity_for_session",
                return_value={"slug": MOMO, "name": MOMO},
            ),
            patch.object(bot_grant, "granted_servers", return_value={"slack": facade}),
            patch.object(tools_mod, "bot_servers", return_value={}),
        ):
            key = "dashboard:member-momo"
            try:
                out = bot_grant.bot_chat_spec({"mcpServers": {}, "tools": ["*"]}, key)
                offered = tools_mod._OFFERED.get(MOMO, ({}, {}))[0]
            finally:
                tools_mod._OFFERED.pop(MOMO, None)
                tools_mod._PROJECTION_EPOCH.pop(key, None)
                tools_mod._PROJECTION_SLUGS.pop(key, None)
        assert "slack" in out["mcpServers"] and "slack" not in offered

    @pytest.mark.parametrize(
        ("agent", "key", "mounted"),
        [
            ("kirocrew", "dashboard:member-momo", True),  # the reserved default member
            ("my-own-agent", "dashboard:member-momo", True),  # a Bot bound to its own agent
            ("kirocrew-mate-worker", "dashboard:member-momo", False),
            ("kirocrew", "dashboard:plain-chat", False),  # not a Bot's own chat
        ],
    )
    def test_a_bot_chat_on_any_agent_gets_its_grant(self, agent, key, mounted):
        from kiro_crew.acp.session_mcp_crewmate import _crewmate_conductor_spec

        facade = bot_grant.facade_entry("slack-momo", MOMO, "/h")
        with (
            patch(
                "kiro_crew.members.member_identity_for_session",
                return_value={"slug": MOMO, "name": MOMO},
            ),
            patch.object(bot_grant, "granted_servers", return_value={"slack": facade}),
        ):
            out = _crewmate_conductor_spec(agent, {"mcpServers": {}, "tools": ["*"]}, key)
        assert ("slack" in out["mcpServers"]) is mounted
        assert out["tools"] == ["*"]

    @pytest.mark.parametrize(
        ("spec", "mounted", "tools"),
        [
            ({"tools": ["fs_read"]}, True, ["fs_read", "@slack"]),
            ({"tools": "*"}, True, ["*"]),  # the scalar wildcard grants every tool
            (
                {
                    "tools": ["*"],
                    "permissions": {
                        "rules": [
                            {
                                "effect": "deny",
                                "capability": "mcp",
                                "match": ["slack/reply_in_thread"],
                            }
                        ]
                    },
                },
                False,
                ["*"],
            ),
            ({"tools": ["*"], "excludedTools": ["@slack/reply_in_thread"]}, False, ["*"]),
            ({"tools": ["*"], "excludedTools": ["@*"]}, False, ["*"]),  # every server out
            ({"tools": ["@slack/*"]}, True, ["@slack/*", "@slack"]),  # the whole server
            ({"tools": ["*", "@slack/read_history"]}, True, ["*", "@slack/read_history"]),
            ({}, False, None),  # no tools list grants nothing
            ({"tools": []}, False, []),  # a toolless agent stays toolless
            ({"tools": ["*"], "excludedTools": ["@slack"]}, False, ["*"]),
            # Not every harness holds a facade to single tools: no grant, not all of it.
            ({"tools": ["@slack/read_history"]}, False, ["@slack/read_history"]),
            ({"tools": ["*"], "mcpServers": {"slack": {"disabled": True}}}, False, ["*"]),
        ],
    )
    def test_the_grant_keeps_the_specs_own_choices(self, spec, mounted, tools):
        facade = bot_grant.facade_entry("slack-momo", MOMO, "/h")
        with (
            patch(
                "kiro_crew.members.member_identity_for_session",
                return_value={"slug": MOMO, "name": MOMO},
            ),
            patch.object(bot_grant, "granted_servers", return_value={"slack": facade}),
        ):
            out = bot_grant.with_granted_servers(spec, "dashboard:member-momo")
        assert ((out.get("mcpServers") or {}).get("slack") == facade) is mounted
        assert out.get("tools") == tools

    @pytest.mark.parametrize("limit", ["server", "selection", "exclusion"])
    def test_the_home_facade_keeps_an_owners_choice(self, limit):
        from kiro_crew.channel_host import bot_messaging, bot_messaging_session

        name = bot_messaging.SERVER
        spec = {
            "server": {"tools": ["*"], "mcpServers": {name: {"command": "mine"}}},
            "selection": {"tools": [f"@{name}/read_history"]},
            "exclusion": {"tools": ["*"], "excludedTools": [f"@{name}/send_message"]},
        }[limit]
        with (
            patch("kiro_crew.members.member_identity_for_session", return_value=None),
            patch.object(bot_messaging_session, "home_chat_spec") as home,
        ):
            out = bot_grant.granted_chat_spec(spec, "dashboard:member-momo")
        home.assert_not_called()
        assert out == spec

    def test_a_granted_server_under_the_home_facades_name_keeps_its_tools(self, caplog):
        # An outside channel server granted to the Bot under the alias the home
        # facade uses keeps its name and its tools for that Bot; the log says so.
        from kiro_crew.channel_host import bot_messaging, bot_messaging_session

        name = bot_messaging.SERVER
        facade = bot_grant.facade_entry("outside", MOMO, "/h")
        with (
            patch(
                "kiro_crew.members.member_identity_for_session",
                return_value={"slug": MOMO, "name": MOMO},
            ),
            patch.object(bot_grant, "granted_servers", return_value={name: facade}),
            patch.object(bot_messaging_session, "home_chat_spec") as home,
            caplog.at_level(logging.WARNING, logger=bot_grant.__name__),
        ):
            out = bot_grant.granted_chat_spec({"tools": ["*"]}, "dashboard:member-momo")
        home.assert_not_called()
        assert out["mcpServers"][name] == facade
        assert [r for r in caplog.records if name in r.getMessage()]

    def test_a_start_under_a_granted_name_records_no_home_tools(self):
        # The chat that starts with the outside server under the name holds no
        # home-channel tools, so a home post after the grant goes waits for its
        # reload instead of reaching that old process.
        from pathlib import Path

        from kiro_crew.channel_host import bot_messaging

        name = bot_messaging.SERVER
        chat = bot_messaging.BotMessaging(Path("/nonexistent-root"), bot_messaging.Install())
        chat.mounted["dashboard:member-momo"] = True
        bot_messaging.set_running(chat)
        try:
            with (
                patch(
                    "kiro_crew.members.member_identity_for_session",
                    return_value={"slug": MOMO, "name": MOMO},
                ),
                patch.object(
                    bot_grant,
                    "granted_servers",
                    return_value={name: bot_grant.facade_entry("outside", MOMO, "/h")},
                ),
            ):
                bot_grant.granted_chat_spec({"tools": ["*"]}, "dashboard:member-momo")
            assert chat.mounted["dashboard:member-momo"] is False
        finally:
            bot_messaging.set_running(None)

    def test_only_a_harness_a_save_accepts_is_offered_to_reply(self):
        from kiro_crew import crewmate_harness

        with (
            patch.object(
                crewmate_harness, "worker_harnesses", return_value=["claude", "codex", "kas"]
            ),
            patch.object(
                crewmate_harness, "crewmate_harnesses", return_value=["claude", "codex", "kas"]
            ),
            patch.object(
                crewmate_harness,
                "harness_pin_rejected",
                side_effect=lambda h, _cfg: "no sandbox" if h == "codex" else None,
            ),
        ):
            labels = bot_grant.reply_harness_labels(_cfg())
        assert labels == sorted(crewmate_harness.harness_label(h) for h in ("claude", "kas"))

    def test_the_kas_projection_mounts_the_grant_on_any_agent(self):
        import inspect

        from kiro_crew.acp.harness import kas_projection

        src = inspect.getsource(kas_projection.project)
        assert "spec = granted_chat_spec(spec, session_key)" in src

    @pytest.mark.parametrize(
        ("backend", "without"), [("kas", ""), ("claude", ""), ("opencode", "opencode")]
    )
    def test_a_harness_that_mounts_no_grant_is_named(self, backend, without):
        from kiro_crew.dashboard import chat_handlers

        with (
            patch.object(bot_grant, "_bot_chat_session", return_value="dashboard:member-momo"),
            patch.object(chat_handlers, "configured_backend_for_session", return_value=backend),
        ):
            assert bot_grant.chat_harness_without_tools(_cfg(), MOMO) == without

    @pytest.mark.parametrize(("without", "brief"), [("", True), ("opencode", False)])
    def test_the_slack_brief_names_only_tools_the_chat_mounts(self, without, brief):
        facade = bot_grant.facade_entry("slack-momo", MOMO, "/h")
        with (
            patch.object(bot_grant, "granted_servers", return_value={"slack": facade}),
            patch.object(bot_grant, "chat_harness_without_tools", return_value=without),
            patch("kiro_crew.config.loader.KiroCrewConfig.load", return_value=_cfg()),
        ):
            assert (bot_grant.slack_chat_brief(MOMO) == bot_grant.SLACK_BRIEF) is brief

    def test_a_grant_resolves_to_the_bots_own_chat(self):
        spec = ServerSpec("s", (PY,), {}, "a", (BotSpec(MOMO, "", (), MOMO),))
        with patch.object(bot_grant, "_bot_chat_session", return_value="dashboard:member-momo"):
            out = bot_grant.resolve_grants([spec], _cfg())
        assert out[0].bots[0].session == "dashboard:member-momo"

    def test_a_grant_naming_no_bot_is_dropped(self):
        spec = ServerSpec("s", (PY,), {}, "a", (BotSpec(MOMO, "", (), "ghost"),))
        out = bot_grant.resolve_grants([spec], _cfg())
        assert out[0].bots == ()


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import bot_channels as route

    @web.middleware
    async def _auth(request: web.Request, handler):
        if "app" not in request:
            request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[_auth])
    route.register(app)
    return app


def _route_cfg(preview: bool = True, transport: str = "socket") -> KiroCrewConfig:
    cfg = KiroCrewConfig.load()
    cfg.slack.transport = transport
    cfg.agents = {MOMO: KiroCrewAgentConfig(kiro_agent="kirocrew", description="Momo")}
    cfg.dashboard.feature_previews = {"slack_v2": preview, "mcp_events": True}
    return cfg


class _Vault:
    def __init__(self, _home):
        pass

    store: dict[str, str] = {}

    async def set_item_with_revision(self, name, _type, fields):
        _Vault.store[name] = fields["value"]
        return "r"

    def list_names(self):
        return list(_Vault.store)

    async def delete(self, name):
        _Vault.store.pop(name, None)


def _patches(
    *, owner: bool = True, local: bool = True, preview: bool = True, transport: str = "socket"
):
    def answer(*_args):
        return None if owner else web.json_response({"error": "owner only"}, status=403)

    mod = "kiro_crew.dashboard.handlers.bot_channels"
    cfg = _route_cfg(preview, transport)

    def load():
        # Re-read the servers section from disk, as the real load would.
        data = json.loads(config_path().read_text()) if config_path().exists() else {}
        cfg.channel_servers.servers = (data.get("channel_servers") or {}).get("servers") or {}
        return cfg

    return [
        patch(f"{mod}.require_owner_dashboard_request", new=AsyncMock(side_effect=answer)),
        patch(f"{mod}.is_direct_local_request", return_value=local),
        patch(f"{mod}.KiroCrewConfig.load", side_effect=load),
        patch("kiro_crew.secrets.SecretVault", _Vault),
    ]


class _Patched:
    def __init__(self, **kw):
        self._ps = _patches(**kw)

    def __enter__(self):
        for p in self._ps:
            p.start()
        _Vault.store = {}
        return self

    def __exit__(self, *exc):
        for p in reversed(self._ps):
            p.stop()


@pytest.mark.parametrize(
    ("env", "real"), [({"CHANNEL_REAL": "1"}, True), ({"CHANNEL_REAL": "0"}, False), ({}, False)]
)
def test_a_row_says_whether_its_entry_talks_to_the_chat_app_itself(tmp_path, env, real):
    """``boot`` gives no Trust to an entry without ``CHANNEL_REAL=1``, so the page must know."""
    entry = {**_entry(), "channel_type": "wecom", "env": env}
    (row,) = bot_channels.connections_for({"wecom-hand": entry}, MOMO, MOMO, tmp_path, {})
    assert (row["valid"], row["real"]) == (True, real)


class TestRoute:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("system", "proves_live"),
        [("linux", True), ("darwin", True), ("win32", True), ("freebsd14", False)],
    )
    async def test_read_reports_whether_the_host_proves_messages_live(self, system, proves_live):
        """The answer both Trust notes on screen wait for: yes on each system whose
        servers get a channel to prove a message on, with no list of its own."""
        named = SimpleNamespace(platform=system)
        with _Patched(), patch("kiro_crew.channel_host.proof_channel.sys", named):
            async with TestClient(TestServer(_app())) as client:
                response = await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")
                assert response.status == 200
                assert (await response.json())["proves_live"] is proves_live

    @pytest.mark.asyncio
    @pytest.mark.parametrize("server", ["slack-momo", "slack-shared-old"])
    @pytest.mark.parametrize(
        ("outcome", "status", "code"),
        [
            ("listening", 200, None),
            ("removed", 404, "not_found"),
            ("denied", 409, "denied"),
            ("not_listening", 502, "not_listening"),
            ("shared_conversation", 409, "shared_conversation"),
            ("shared_no_list", 409, "shared_no_list"),
            ("same_bot_twice", 409, "same_bot_twice"),
        ],
    )
    async def test_restart_follows_the_entry_when_its_server_changes(
        self, server, outcome, status, code
    ):
        from kiro_crew.dashboard.handlers import bot_channels as route

        before = {"server": server, "entry": "slack-momo", "valid": True}
        after = {
            **before,
            "server": "slack-shared-new",
            "denied": outcome == "denied",
            "restart_needed": outcome == "not_listening",
            "refused": outcome if outcome.startswith("shared_") else "",
            # Held back: the host started nothing, so a restart is no success.
            "held": outcome if outcome == "same_bot_twice" else "",
        }
        payload = {"connections": [] if outcome == "removed" else [after]}
        with (
            _Patched(),
            patch.object(route, "_payload", side_effect=[{"connections": [before]}, payload]),
            patch.object(route, "_apply", new_callable=AsyncMock, return_value=True) as apply,
        ):
            async with TestClient(TestServer(_app())) as client:
                response = await client.post(
                    f"/api/members/{MOMO}/channels/restart",
                    json={"member": MOMO, "server": server},
                )
                body = await response.json()
        assert response.status == status, body
        if code:
            assert body["code"] == code
        else:
            assert body == payload
        apply.assert_awaited_once_with(("slack-momo",))

    @pytest.mark.asyncio
    async def test_a_wecom_save_on_a_bot_id_another_entry_uses_is_refused(self):
        from kiro_crew.dashboard.handlers import bot_channels as route

        with (
            _Patched(),
            patch.object(route, "_preview_on", return_value=True),
            patch(
                "kiro_crew.channel_host.app_previews.wecom_bot_user", return_value="wecom-other"
            ) as users,
        ):
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/wecom",
                    json={
                        "member": MOMO,
                        "create": True,
                        "tokens": {"bot_id": "aib-1", "secret": "s3cret"},
                        "allow_senders": ["zhangsan"],
                    },
                )
                body = await put.json()
        assert put.status == 409, body
        assert body["code"] == "same_bot_twice"
        assert users.call_args.args[1:] == (
            "aib-1",
            bot_channels.entry_name("wecom", MOMO, "aib-1"),
        )
        # Refused before a token or an entry is written.
        assert _Vault.store == {} and not config_path().exists()

    @pytest.mark.asyncio
    async def test_a_bot_on_a_harness_without_the_tools_cannot_connect(self):
        with (
            _Patched(),
            patch.object(bot_grant, "chat_harness_without_tools", return_value="opencode"),
        ):
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                body = await put.json()
                got = await (await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")).json()
        assert put.status == 409, body
        assert body["code"] == "harness_without_channel_tools" and body["harness"] == "OpenCode"
        # Refused before a token or an entry is written.
        assert _Vault.store == {} and not config_path().exists()
        assert got["no_tools_harness"] == "OpenCode" and got["connections"] == []
        assert "Kiro Agent" in got["reply_harnesses"] and "OpenCode" not in got["reply_harnesses"]

    @pytest.mark.asyncio
    async def test_add_read_edit_remove(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                body = await put.json()
                assert put.status == 200, body
                assert sorted(_Vault.store.values()) == sorted([BOT_TOKEN, APP_TOKEN])
                assert all(n.startswith("channel-slack-momo-") for n in _Vault.store)
                first_names = dict(_Vault.store)
                on_disk = config_path().read_text()
                assert BOT_TOKEN not in on_disk and APP_TOKEN not in on_disk
                got = await (await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")).json()
                assert BOT_TOKEN not in json.dumps(got)
                assert got["preview"] is True
                # No owner id is saved in this test's home, so the prefill is empty.
                assert got["saved_owner_id"] == ""
                assert got["connections"][0]["restart_needed"] is True
                # A chat that trusts all tools holds nothing, so the read has no warning.
                assert "trust_holds_messages" not in got
                edit = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={
                        "member": MOMO,
                        "entry": "slack-momo",
                        **_request(tokens={}, allow_senders=[OWNER, "U0ABC"]),
                    },
                )
                assert edit.status == 200
                assert _Vault.store == first_names
                rotate = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={
                        "member": MOMO,
                        "entry": "slack-momo",
                        **_request(tokens={"bot_token": "xoxb-new"}),
                    },
                )
                assert rotate.status == 200
                # The new token is stored under a new name beside the old one.
                assert sorted(_Vault.store.values()) == sorted([BOT_TOKEN, "xoxb-new", APP_TOKEN])
                gone = await client.delete(
                    f"/api/members/{MOMO}/channels/slack?member={MOMO}&entry=slack-momo"
                )
                assert gone.status == 200
                assert (await gone.json())["connections"] == []
        # No token is deleted: a running server or a hand-written entry may still
        # reference one, and the owner removes them under Settings > Secrets.
        assert len(_Vault.store) == 3

    @pytest.mark.asyncio
    async def test_an_edit_or_remove_read_from_a_replaced_connection_is_refused(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                assert put.status == 200, await put.json()
                entry = (await put.json())["connections"][0]["entry"]
                before = config_path().read_text()
                stored = dict(_Vault.store)
                # A dialog opened on a connection another save replaced since.
                stale = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={
                        "member": MOMO,
                        "entry": "slack-gone",
                        **_request(tokens={"bot_token": "xoxb-stale"}),
                    },
                )
                assert stale.status == 409 and (await stale.json())["code"] == "not_found"
                gone = await client.delete(
                    f"/api/members/{MOMO}/channels/slack?member={MOMO}&entry=slack-gone"
                )
                assert gone.status == 409 and (await gone.json())["code"] == "not_found"
                # One naming no connection (a tab from before this rule) is refused too.
                bare = await client.delete(f"/api/members/{MOMO}/channels/slack?member={MOMO}")
                assert bare.status == 409 and (await bare.json())["code"] == "not_found"
                # Neither reached the connection there now, nor kept the stale token.
                assert config_path().read_text() == before and _Vault.store == stored
                fresh = await client.delete(
                    f"/api/members/{MOMO}/channels/slack?member={MOMO}&entry={entry}"
                )
                assert fresh.status == 200 and (await fresh.json())["connections"] == []

    @pytest.mark.asyncio
    async def test_a_save_refused_at_the_config_floor_leaves_no_tokens(self):
        from kiro_crew.config.loader_document import PendingEditBlocksSave

        def refuse(*_args, **_kwargs):
            raise PendingEditBlocksSave("config.json")

        with _Patched(), patch("kiro_crew.config.loader.update_config_locked", refuse):
            async with TestClient(TestServer(_app())) as client:
                resp = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                assert resp.status == 409
                assert (await resp.json())["code"] == PendingEditBlocksSave.code
        assert _Vault.store == {}

    @pytest.mark.asyncio
    async def test_a_second_add_is_refused(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                body = {"member": MOMO, "create": True, **_request()}
                first = await client.put(f"/api/members/{MOMO}/channels/slack", json=body)
                stored = dict(_Vault.store)
                other = {
                    **body,
                    "tokens": {"bot_token": "xoxb-other", "app_token": "xapp-other"},
                }
                second = await client.put(f"/api/members/{MOMO}/channels/slack", json=other)
                assert first.status == 200
                assert second.status == 409 and (await second.json())["code"] == "exists"
        # The refused save neither replaced the working tokens nor left its own.
        assert _Vault.store == stored

    @pytest.mark.asyncio
    async def test_a_hand_written_entry_is_not_overwritten(self):
        config_path().parent.mkdir(parents=True, exist_ok=True)
        hand = {"command": [PY], "bots": {MOMO: {"bot": MOMO}}}
        config_path().write_text(json.dumps({"channel_servers": {"servers": {"slack-momo": hand}}}))
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                # Never this Bot's own entry: an edit or remove of it finds none.
                url = f"/api/members/{MOMO}/channels/slack"
                resp = await client.delete(f"{url}?member={MOMO}&entry=slack-momo")
                assert resp.status == 409 and (await resp.json())["code"] == "not_found"
                edit = await client.put(
                    url, json={"member": MOMO, "entry": "slack-momo", **_request()}
                )
                assert edit.status == 409 and (await edit.json())["code"] == "not_found"
                put = await client.put(url, json={"member": MOMO, "create": True, **_request()})
                assert put.status == 409 and (await put.json())["code"] == "not_managed"
                assert _Vault.store == {}
        stored = json.loads(config_path().read_text())["channel_servers"]["servers"]
        assert stored["slack-momo"] == hand

    @pytest.mark.asyncio
    async def test_another_bots_entry_under_this_bots_name_is_never_taken(self):
        # A page-written entry whose name this Bot's save would write, granted to
        # another Bot (a cut-off long name, say): found by grant, so never this Bot's.
        config_path().parent.mkdir(parents=True, exist_ok=True)
        other = {
            "command": [PY],
            "managed_by": bot_channels.MANAGED_BY,
            "channel_type": "slack",
            "bots": {"nana": {"bot": "nana"}},
        }
        config_path().write_text(
            json.dumps({"channel_servers": {"servers": {"slack-momo": other}}})
        )
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                url = f"/api/members/{MOMO}/channels/slack"
                gone = await client.delete(f"{url}?member={MOMO}&entry=slack-momo")
                edit = await client.put(
                    url, json={"member": MOMO, "entry": "slack-momo", **_request()}
                )
                add = await client.put(url, json={"member": MOMO, "create": True, **_request()})
                for resp in (gone, edit):
                    assert resp.status == 409 and (await resp.json())["code"] == "not_found"
                assert add.status == 409 and (await add.json())["code"] == "exists"
        stored = json.loads(config_path().read_text())["channel_servers"]["servers"]
        assert stored == {"slack-momo": other} and _Vault.store == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("code", "detail"),
        [
            ("shared_conversation", {"refused_bot": "Nana", "refused_conversation": "C0BOTH"}),
            ("shared_no_list", {"refused_bot": "Nana"}),
        ],
    )
    async def test_a_shared_claim_refusal_names_the_other_bot_and_channel(self, code, detail):
        refusal = bot_channels.ChannelRequestError(code, "refused", detail)
        with (
            _Patched(),
            patch("kiro_crew.bot_channels.refuse_shared_claims", side_effect=refusal),
        ):
            async with TestClient(TestServer(_app())) as client:
                resp = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                body = await resp.json()
        assert resp.status == 409
        assert body == {"refused_conversation": "", **detail, "code": code, "error": "refused"}
        assert _Vault.store == {} and not config_path().exists()

    @pytest.mark.asyncio
    async def test_a_remote_write_is_refused_and_nothing_is_stored(self):
        with _Patched(local=False):
            async with TestClient(TestServer(_app())) as client:
                resp = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                assert resp.status == 403 and (await resp.json())["code"] == "local_only"
        assert _Vault.store == {}

    @pytest.mark.asyncio
    async def test_a_non_owner_can_neither_read_nor_write(self):
        with _Patched(owner=False):
            async with TestClient(TestServer(_app())) as client:
                got = await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
        assert got.status == 403 and put.status == 403
        assert _Vault.store == {}

    @pytest.mark.asyncio
    async def test_a_write_with_the_preview_off_is_refused(self):
        with _Patched(preview=False):
            async with TestClient(TestServer(_app())) as client:
                resp = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                assert resp.status == 409 and (await resp.json())["code"] == "preview_off"
        assert _Vault.store == {}

    @pytest.mark.asyncio
    async def test_relay_transport_saves_without_tokens_and_needs_a_channel(self):
        with _Patched(transport="relay"):
            async with TestClient(TestServer(_app())) as client:
                url = f"/api/members/{MOMO}/channels/slack"
                base = {"member": MOMO, "create": True, "tokens": {}, "allow_senders": [OWNER]}
                dm = await client.put(url, json={**base, "allow_conversations": ["D0DM"]})
                assert dm.status == 400
                assert (await dm.json())["code"] == "relay_needs_channel"
                put = await client.put(url, json={**base, "allow_conversations": ["C0MOMO"]})
                body = await put.json()
                assert put.status == 200, body
                assert body["slack_transport"] == "relay"
                [row] = body["connections"]
                assert row["valid"] is True and row["has_bot_token"] is False
                edit = await client.put(url, json={**base, "create": False, "entry": "slack-momo"})
                assert edit.status == 200
        assert _Vault.store == {}
        stored = json.loads(config_path().read_text())["channel_servers"]["servers"]
        assert stored["slack-momo"]["env"].keys() <= {"CHANNEL_REAL", "PYTHONPATH"}

    @pytest.mark.asyncio
    async def test_socket_transport_still_refuses_a_save_without_tokens(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request(tokens={})},
                )
                assert put.status == 400
                assert (await put.json())["code"] == "missing_bot_token"
                got = await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")
                assert (await got.json())["slack_transport"] == "socket"

    @pytest.mark.asyncio
    async def test_an_unknown_bot_is_refused(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                resp = await client.get(f"/api/members/{MOMO}/channels?member=ghost")
                assert resp.status == 404

    @pytest.mark.asyncio
    async def test_a_save_and_a_remove_apply_at_once_and_a_restart_names_one_server(self):
        from kiro_crew.channel_host import boot
        from kiro_crew.config.paths import data_home

        applied: list[tuple[str, ...]] = []
        up = {"listening": False}

        async def apply(restart=()):
            applied.append(tuple(restart))
            servers = json.loads(config_path().read_text())["channel_servers"]["servers"]
            # What a host that took the entries records; the key file only once
            # the server listens.
            boot.host_entries = {n: entry_fingerprint(raw) for n, raw in servers.items()}
            if up["listening"] and servers:
                _key_file(data_home() / boot.STATE_DIRNAME)
            return list(restart)

        with (
            _Patched(),
            patch("kiro_crew.channel_host.boot.apply_config", apply),
            patch("kiro_crew.channel_host.boot._listens", lambda name: up["listening"]),
        ):
            async with TestClient(TestServer(_app())) as client:
                add = {"member": MOMO, "create": True, **_request()}
                assert (await client.put(f"/api/members/{MOMO}/channels/slack", json=add)).ok
                url = f"/api/members/{MOMO}/channels/restart"
                body = {"member": MOMO, "server": "slack-momo"}
                # A server that did not come back is not reported as restarted.
                down = await client.post(url, json=body)
                assert down.status == 502 and (await down.json())["code"] == "not_listening"
                up["listening"] = True
                restart = await client.post(url, json=body)
                assert restart.status == 200
                assert (await restart.json())["connections"][0]["restart_needed"] is False
                other = await client.post(url, json={"member": MOMO, "server": "slack-scout"})
                assert other.status == 404
                gone = await client.delete(
                    f"/api/members/{MOMO}/channels/slack?member={MOMO}&entry=slack-momo"
                )
                assert gone.ok
        assert applied == [(), ("slack-momo",), ("slack-momo",), ()]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("method", ["put", "delete"])
    async def test_a_change_the_running_host_did_not_take_is_not_reported_as_done(self, method):
        refusing = {"on": False}

        async def apply(restart=()):
            if refusing["on"]:
                raise OSError("the config was not read whole; nothing was applied")
            return list(restart)

        with _Patched(), patch("kiro_crew.channel_host.boot.apply_config", apply):
            async with TestClient(TestServer(_app())) as client:
                url = f"/api/members/{MOMO}/channels/slack"
                add = {"member": MOMO, "create": True, **_request()}
                if method == "delete":
                    assert (await client.put(url, json=add)).ok
                refusing["on"] = True
                if method == "put":
                    resp = await client.put(url, json=add)
                else:
                    resp = await client.delete(f"{url}?member={MOMO}&entry=slack-momo")
                assert resp.status == 500 and (await resp.json())["code"] == "not_applied"
                # The write stands: the read shows what is saved, not what runs.
                read = await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")
                assert bool((await read.json())["connections"]) is (method == "put")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("host", ["server_down", "no_host"])
    async def test_issue_56763_a_key_file_left_behind_never_reads_as_connected(self, host):
        # A key file can outlive its server: a child that exited after it listened,
        # a key folder the host could not write (it removes no old file there, and
        # the new child's own cannot be written). The host's word decides.
        from kiro_crew.channel_host import boot
        from kiro_crew.config.paths import data_home

        async def apply(restart=()):
            servers = json.loads(config_path().read_text())["channel_servers"]["servers"]
            boot.host_entries = {n: entry_fingerprint(raw) for n, raw in servers.items()}
            return list(restart)

        listens = {"server_down": lambda name: False, "no_host": None}[host]
        with (
            _Patched(),
            patch("kiro_crew.channel_host.boot.apply_config", apply),
            patch("kiro_crew.channel_host.boot._listens", listens),
        ):
            async with TestClient(TestServer(_app())) as client:
                add = {"member": MOMO, "create": True, **_request()}
                assert (await client.put(f"/api/members/{MOMO}/channels/slack", json=add)).ok
                # The old start's file, with no server behind it.
                _key_file(data_home() / boot.STATE_DIRNAME)
                url = f"/api/members/{MOMO}/channels"
                read = await client.get(f"{url}?member={MOMO}")
                assert (await read.json())["connections"][0]["restart_needed"] is True
                restart = await client.post(
                    f"{url}/restart", json={"member": MOMO, "server": "slack-momo"}
                )
                assert restart.status == 502
                assert (await restart.json())["code"] == "not_listening"

    @pytest.mark.asyncio
    async def test_a_restart_is_gated_as_a_save_is(self):
        url = f"/api/members/{MOMO}/channels/restart"
        body = {"member": MOMO, "server": "slack-momo"}
        with _Patched(local=False):
            async with TestClient(TestServer(_app())) as client:
                remote = await client.post(url, json=body)
                assert remote.status == 403 and (await remote.json())["code"] == "local_only"
        with _Patched(owner=False):
            async with TestClient(TestServer(_app())) as client:
                stranger = await client.post(url, json=body)
                assert stranger.status == 403

    @pytest.mark.asyncio
    async def test_a_restart_with_no_host_running_says_so(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                add = {"member": MOMO, "create": True, **_request()}
                assert (await client.put(f"/api/members/{MOMO}/channels/slack", json=add)).ok
                resp = await client.post(
                    f"/api/members/{MOMO}/channels/restart",
                    json={"member": MOMO, "server": "slack-momo"},
                )
                assert resp.status == 409 and (await resp.json())["code"] == "host_not_running"


class TestSenderViews:
    """Each listed sender as the dialog shows them: the reads a Bot turn makes."""

    ADA = "U0ADA0001"
    BEN = "U0BEN0002"

    @staticmethod
    def _views(ids, *, workspace="T0WORK", listed=(), enabled=True):
        from kiro_crew.dashboard.slack_shared_access import bot_sender_views

        shared = SimpleNamespace(enabled=enabled, user_ids=list(listed))
        cfg = SimpleNamespace(slack=SimpleNamespace(shared_access=shared))
        with (
            patch("kiro_crew.slack.enterprise.validated_workspace", return_value=workspace),
            patch("kiro_crew.config.live.snapshot", return_value=cfg),
            patch(
                "kiro_crew.slack.handler.is_owner",
                side_effect=lambda uid: uid == OWNER,
            ),
        ):
            return {v["id"]: v for v in bot_sender_views(ids)}

    def _store(self):
        from kiro_crew.slack import people

        key = people.person_key(people.CHANNEL_SLACK, self.ADA)
        assert people.set_role(key, people.ROLE_MEMBER) == people.OK
        assert people.set_name(key, "Ada") == people.OK

    def test_a_shared_person_shows_their_name_and_role(self):
        self._store()
        views = self._views([OWNER, self.ADA, self.BEN], listed=[self.ADA])
        assert views[OWNER] == {"id": OWNER, "name": "", "role": "owner", "status": "owner"}
        assert views[self.ADA] == {
            "id": self.ADA,
            "name": "Ada",
            "role": "member",
            "status": "applied",
        }
        assert views[self.BEN] == {
            "id": self.BEN,
            "name": "",
            "role": "guest",
            "status": "not_shared",
        }

    @pytest.mark.parametrize("enabled", [True, False])
    def test_linked_sender_shows_the_listed_persons_name(self, enabled):
        from kiro_crew.slack import people

        zoe = "U0ZOE0004"
        zoe_key = people.person_key(people.CHANNEL_SLACK, zoe)
        ana_key = people.person_key(people.CHANNEL_SLACK, self.ADA)
        assert people.set_role(ana_key, people.ROLE_MEMBER) == people.OK
        assert people.set_name(ana_key, "Ana") == people.OK

        def link(data):
            data["people"][zoe_key] = {"same_as": ana_key}
            return people.OK

        assert people.update_record(people.PEOPLE_RELPATH, link) == people.OK
        view = self._views([zoe], listed=[zoe, self.ADA], enabled=enabled)[zoe]
        assert view["name"] == "Ana"
        assert (view["role"], view["status"]) == (
            ("member", "applied") if enabled else ("guest", "sharing_off")
        )

    def test_off_the_share_list_the_role_is_not_applied_but_the_name_shows(self):
        self._store()
        view = self._views([self.ADA], listed=[])[self.ADA]
        assert (view["name"], view["role"], view["status"]) == ("Ada", "guest", "not_shared")

    def test_a_listed_sender_with_sharing_off_says_so(self):
        self._store()
        view = self._views([self.ADA], listed=[self.ADA], enabled=False)[self.ADA]
        assert (view["name"], view["role"], view["status"]) == ("Ada", "guest", "sharing_off")

    def test_the_wildcard_is_no_one_person_s_row(self):
        assert list(self._views([self.ADA, "*"])) == [self.ADA]

    def test_without_the_built_in_slack_every_sender_is_a_guest(self):
        self._store()
        views = self._views([OWNER, self.ADA], workspace="", listed=[self.ADA])
        assert {v["status"] for v in views.values()} == {"builtin_off"}
        assert {v["role"] for v in views.values()} == {"guest"}
        assert views[self.ADA]["name"] == "Ada"

    @pytest.mark.asyncio
    async def test_the_read_carries_the_senders(self):
        with _Patched():
            async with TestClient(TestServer(_app())) as client:
                put = await client.put(
                    f"/api/members/{MOMO}/channels/slack",
                    json={"member": MOMO, "create": True, **_request()},
                )
                assert put.status == 200
                with patch("kiro_crew.slack.enterprise.validated_workspace", return_value=""):
                    got = await (
                        await client.get(f"/api/members/{MOMO}/channels?member={MOMO}")
                    ).json()
        senders = got["connections"][0]["senders"]
        assert [s["id"] for s in senders] == got["connections"][0]["allow_senders"]
        assert {s["status"] for s in senders} == {"builtin_off"}


class TestSenderViewsWithEntryOwner:
    """With no built-in Slack, the owner id on the Bot's own entry still names the owner."""

    def test_the_entry_owner_is_the_owner_and_the_record_is_read(self):
        from kiro_crew.dashboard.slack_shared_access import bot_sender_views

        shared = SimpleNamespace(enabled=True, user_ids=[])
        cfg = SimpleNamespace(slack=SimpleNamespace(shared_access=shared))
        with (
            patch("kiro_crew.slack.enterprise.validated_workspace", return_value=""),
            patch("kiro_crew.config.live.snapshot", return_value=cfg),
            patch("kiro_crew.slack.handler.is_owner", return_value=False),
        ):
            views = {v["id"]: v for v in bot_sender_views([OWNER, "U0BEN0002"], OWNER)}
        assert views[OWNER]["status"] == "owner"
        assert views["U0BEN0002"]["status"] == "not_shared"
