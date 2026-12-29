"""Contract tests: the Slack manifest grants every scope/event the code uses.

The structural tests elsewhere (deep-link signature, alias substitution) check
that the manifest template renders and validates consistently — they say nothing
about whether the granted surface matches what ``slack/client.py`` and
``slack/handler.py`` actually call. That gap is how the manifest drifted: code
grew ``users.info`` lookups and private-channel thread reads while the template
kept the original scope list, leaving tracked private channels silently dead.

These tests parse the packaged template and pin the API-surface contract in
both directions: every Slack Web API method the runtime calls must have its
required bot scope granted (under-grant), and the full grant set must equal the
reviewed list (over-grant) — a scope no code path calls widens the OAuth
consent screen for every future install, so widening must be a deliberate,
visible edit to this file rather than a one-line YAML addition.
"""

from __future__ import annotations

import yaml

from kiro_crew import slack_manifest


def _manifest(features: frozenset[str] = frozenset()) -> dict:
    parsed = yaml.safe_load(slack_manifest.template(features))
    assert isinstance(parsed, dict)
    return parsed


_BASE_BOT_SCOPES = [
    "app_mentions:read",
    "channels:history",
    "channels:read",
    "chat:write",
    "commands",
    "files:read",
    "files:write",
    "groups:read",
    "im:history",
    "im:read",
    "im:write",
    "reactions:write",
    "users:read",
    "users:read.email",
]
#: Granted only with ``slack.code_channels``: agents.conversations.* plus the
#: session identity override and the channel canvas. A code channel can be
#: private and answers every message, so it also reads private channels.
_CODE_CHANNEL_SCOPES = [
    "canvases:write",
    "channels:write.invites",
    "chat:write.customize",
    "code_channels:manage",
    "groups:history",
    "groups:write.invites",
    "pins:write",
]

#: No ``file_change`` (no handler) and no ``member_joined_channel`` (its handler
#: only returns); no ``message.groups`` unless code channels need it.
_BASE_BOT_EVENTS = [
    "app_home_opened",
    "app_mention",
    "message.channels",
    "message.im",
]
#: A code channel shows Slack's Stop button only when the app subscribes to it,
#: and its dashboard badge follows the channel's archive state and name.
_CODE_CHANNEL_EVENTS = [
    "agent_session_stopped",
    "message.groups",
    "channel_archive",
    "channel_rename",
    "channel_unarchive",
    "group_archive",
    "group_rename",
    "group_unarchive",
]

_AGENT_SESSION_SCOPES = ["assistant:write"]

_AGENT_SESSION_EVENTS = ["agent_session_stopped", "agent_session_title_changed"]

_COMBOS = slack_manifest.feature_sets()


def _bot_scopes(manifest: dict) -> list[str]:
    return manifest["oauth_config"]["scopes"]["bot"]


def _bot_events(manifest: dict) -> list[str]:
    return manifest["settings"]["event_subscriptions"]["bot_events"]


class TestManifestGrantsWhatTheCodeUses:
    def test_private_channel_history_only_with_code_channels(self) -> None:
        # An @mention in a private channel arrives as app_mention without it.
        # A code channel can be private and answers with no @mention, so that
        # switch asks for the scope and the event together.
        for combo in _COMBOS:
            on = slack_manifest.CODE_CHANNELS in combo
            assert ("groups:history" in _bot_scopes(_manifest(combo))) is on, combo
            assert ("message.groups" in _bot_events(_manifest(combo))) is on, combo

    def test_private_channel_history_is_offered_on_a_commented_line(self) -> None:
        # The owner who wants the bot to read private channels uncomments both.
        text = slack_manifest.template()
        # Settings says to remove the #, so that alone must leave a valid manifest.
        edited = text
        for name in ("groups:history", "message.groups"):
            assert text.count(f"#- {name}\n") == 1, name
            edited = edited.replace(f"#- {name}", f"- {name}")
        parsed = yaml.safe_load(edited)
        assert "groups:history" in _bot_scopes(parsed) and "message.groups" in _bot_events(parsed)
        assert "#- groups:history" not in slack_manifest.template({slack_manifest.CODE_CHANNELS})
        # An existing app that has both loses them unless its owner uncomments them.
        assert "An app that already has both loses them" in text
        assert "unless you uncomment both lines first" in text

    def test_mention_scope_and_event_granted_everywhere(self) -> None:
        for combo in _COMBOS:
            assert "app_mentions:read" in _bot_scopes(_manifest(combo)), combo
            assert "app_mention" in _bot_events(_manifest(combo)), combo

    def test_users_read_scope_granted(self) -> None:
        # users.info is called from get_user_info and get_user_profile in
        # slack/client.py.
        assert "users:read" in _bot_scopes(_manifest())

    def test_users_read_email_scope_granted(self) -> None:
        # users.lookupByEmail is called from slack/shared_access.py find_by_email,
        # when the owner adds a person to Share Slack access by their email.
        assert "users:read.email" in _bot_scopes(_manifest())

    def test_public_and_dm_message_events_still_subscribed(self) -> None:
        events = _bot_events(_manifest())
        assert "message.channels" in events
        assert "message.im" in events

    def test_stripped_template_carries_the_same_grants(self) -> None:
        # security.py validates deep links against stripped_template(), so the
        # comment-stripped variant must carry the identical grant surface —
        # otherwise the deep-link import path would create a narrower app than
        # the documented manifest.
        for combo in _COMBOS:
            stripped = yaml.safe_load(slack_manifest.stripped_template(combo))
            full = _manifest(combo)
            assert _bot_scopes(stripped) == _bot_scopes(full), combo
            assert _bot_events(stripped) == _bot_events(full), combo
            assert stripped.get("features") == full.get("features"), combo
            assert stripped["oauth_config"] == full["oauth_config"], combo
            assert stripped["settings"] == full["settings"], combo

    def test_raw_template_parses_with_every_switch_on(self) -> None:
        # The gates are YAML comments, so the raw file is a valid manifest that
        # reads as "everything on"; a reader of the file sees the whole surface.
        raw = yaml.safe_load(slack_manifest.raw_template())
        assert _bot_scopes(raw) == _bot_scopes(_manifest(frozenset(slack_manifest.FEATURES)))


class TestManifestGrantsNothingMore:
    """Over-grant ratchet: widening the consent surface must edit THIS list.

    A membership check cannot fail when a scope is *added*, so presence tests
    alone would let a scope no code path calls ship silently. Equality pins
    the reviewed set: any widening shows up in review as a deliberate change
    to this file, with a justification alongside it.
    """

    def test_bot_scopes_are_exactly_the_reviewed_set(self) -> None:
        for combo in _COMBOS:
            want = set(_BASE_BOT_SCOPES)
            if slack_manifest.CODE_CHANNELS in combo:
                want |= set(_CODE_CHANNEL_SCOPES)
            if slack_manifest.AGENT_SESSIONS in combo:
                want |= set(_AGENT_SESSION_SCOPES)
            assert sorted(_bot_scopes(_manifest(combo))) == sorted(want), combo

    def test_bot_events_are_exactly_the_reviewed_set(self) -> None:
        for combo in _COMBOS:
            want = set(_BASE_BOT_EVENTS)
            if slack_manifest.CODE_CHANNELS in combo:
                want |= set(_CODE_CHANNEL_EVENTS)
            if slack_manifest.AGENT_SESSIONS in combo:
                want |= set(_AGENT_SESSION_EVENTS)
            events = _bot_events(_manifest(combo))
            assert len(events) == len(set(events)), combo  # no duplicate subscription
            assert sorted(events) == sorted(want), combo

    def test_feature_blocks_follow_the_switches(self) -> None:
        for combo in _COMBOS:
            feats = _manifest(combo)["features"]
            # Only the Agent sessions switch declares the app a Slack agent
            # (one-way in Slack), and nothing ever declares assistant_view.
            if slack_manifest.AGENT_SESSIONS in combo:
                assert set(feats["agent_view"]) == {"agent_description"}, combo
            else:
                assert "agent_view" not in feats, combo
            assert "assistant_view" not in feats, combo
            if slack_manifest.CODE_CHANNELS in combo:
                # Socket Mode delivers channel commands: no slash_command_url.
                assert feats["code_channels"] == {"enabled": True}, combo
            else:
                assert "code_channels" not in feats, combo

    def test_user_token_scopes_are_exactly_the_reviewed_set(self) -> None:
        # The gateway itself runs on the bot token and calls nothing with a
        # user token, so without the Slack MCP switch the app asks for no user
        # scope. The switch (``slack.slack_mcp``) adds the read-only set Slack's
        # MCP server needs for each person's own sign-in, pinned exactly.
        for combo in _COMBOS:
            scopes = _manifest(combo)["oauth_config"]["scopes"]
            if slack_manifest.SLACK_MCP not in combo:
                assert "user" not in scopes, combo
                continue
            assert sorted(scopes["user"]) == [
                "canvases:read",
                "channels:history",
                "channels:read",
                "files:read",
                "groups:history",
                "groups:read",
                "im:history",
                "im:read",
                "lists:read",
                "mpim:history",
                "mpim:read",
                "search:read.files",
                "search:read.im",
                "search:read.mpim",
                "search:read.private",
                "search:read.public",
                "search:read.users",
                "users:read",
            ], combo


class TestCodeChannelMessageDelivery:
    """Docs: https://docs.slack.dev/ai/slack-code/#scopes and #enabling-code-channels."""

    def test_message_session_is_not_added_because_channels_and_groups_already_cover_it(
        self,
    ) -> None:
        # message.channels / message.groups deliver code-channel messages too, and
        # the other channel features (tracked channels, threads) need them, so
        # they are not dropped for message.session: adding it would widen the
        # subscription list for no message it does not already deliver.
        on = [combo for combo in _COMBOS if slack_manifest.CODE_CHANNELS in combo]
        for combo in on:
            events = set(_bot_events(_manifest(combo)))
            assert {"message.channels", "message.groups"} <= events, combo
        for combo in _COMBOS:
            assert "message.session" not in set(_bot_events(_manifest(combo))), combo

    def test_context_bar_click_is_not_a_bot_event_subscription(self) -> None:
        # Slack's App Manifest editor refuses the whole manifest over it: "Scopes
        # could not be verified for `code_channel_action` as it is not a valid bot
        # user event type". Slack's events reference lists no such event.
        on = [combo for combo in _COMBOS if slack_manifest.CODE_CHANNELS in combo]
        assert on
        for combo in on:
            assert "code_channel_action" not in _bot_events(_manifest(combo)), combo

    def test_no_slash_command_url_because_socket_mode_routes_agent_commands(self) -> None:
        # Socket Mode delivers runtime-registered agent commands without a URL, and
        # Kiro Crew runs no HTTP events endpoint to point one at.
        for combo in _COMBOS:
            manifest = _manifest(combo)
            assert manifest["settings"]["socket_mode_enabled"] is True, combo
            code = (manifest.get("features") or {}).get("code_channels")
            if code is not None:
                assert code == {"enabled": True}, combo
