"""``ctx.slack`` (seam level 50): an app's own messages in a configured Slack channel.

What is pinned, per ruling D7 A ("Slack: an app may only post and edit in a configured
channel; declared, shown at install"): the capability exists only for a manifest that
declares ``permissions.slack`` as the literal ``true``, a staged flag grant an install
approves and an update that adds it holds for the owner; every call re-reads that grant;
a post goes only into a key of the gateway's ``slack.channels``; an edit and a reply in a
thread name only a message the gateway posted for this app; everything posted goes
through the outbound redaction and the Slack display sink; every write, allowed or
refused, writes one
Security Event Log row under ``app:<name>``; and the grant is shown at install, disclosed
before a store install and held to the wheel copy at adoption.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import app_slack_posts
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import flag_grant, host_exec_grants, manager, point_grants, slack_grant
from kiro_crew.apps import slack_sdk as slack
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "board-app"
CHANNEL = "C0123456789"
OTHER_CHANNEL = "C0999999999"
TS = "1700000000.000100"
FOREIGN_TS = "1700000000.000999"
INSTALLED_AT = "2026-12-04T00:00:00Z"
#: A credential-shaped value a provider alarm could carry into the text.
_SECRET = github_classic(seed=21)


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


class _Client:
    """The gateway's Slack client at the network edge: records every call, posts nothing."""

    def __init__(self, ts: str = TS) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self._ts = ts

    async def post_message(self, channel: str, text: str, thread_ts: str | None = None) -> str:
        self.calls.append(("post_message", (channel, text), {"thread_ts": thread_ts}))
        return self._ts

    async def post_blocks(
        self, channel: str, blocks: list[dict], text: str, thread_ts: str | None = None
    ) -> str:
        self.calls.append(("post_blocks", (channel, blocks, text), {"thread_ts": thread_ts}))
        return self._ts

    async def update_message(
        self, channel: str, ts: str, text: str = "", blocks: list[dict] | None = None
    ) -> None:
        self.calls.append(("update_message", (channel, ts), {"text": text, "blocks": blocks}))


class _State:
    def __init__(self, client: Any) -> None:
        self.slack_client = client


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch, sel_private_root):
    """Every test writes its post records into its own data home."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, str]:
    """The grant holds, ``CHANNEL`` is configured, and posts land in a planted record."""
    state: dict[str, Any] = {
        "refusal": "",
        "denied_scopes": set(),
        "app_denied_scopes": set(),
        "vets": [],
    }
    monkeypatch.setattr(slack, "grant_refusal", lambda _app: state["refusal"])

    def _vet_and_audit(scope: str, value: str, **kwargs: Any) -> Any:
        state["vets"].append((scope, value, kwargs))
        # The ceiling's denials, then the ones only the app's own profile carries: those
        # reach a vet only when it names the app.
        denied = (scope, value) in state["denied_scopes"] or (
            kwargs.get("app") == APP and (scope, value) in state["app_denied_scopes"]
        )
        return SimpleNamespace(permitted=not denied)

    monkeypatch.setattr("kiro_crew.platform.governance_profiles.vet_and_audit", _vet_and_audit)
    monkeypatch.setattr(slack, "configured_channels", lambda: frozenset({CHANNEL}))
    monkeypatch.setattr(app_slack_posts, "_installed_at", lambda _app: INSTALLED_AT)
    return state


def _sdk(state: Any = None) -> slack.AppSlackSDK:
    return slack.AppSlackSDK(APP, http_app={"state": state} if state is not None else {})


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def _refused(coro: Any) -> str:
    with pytest.raises(slack.AppSlackRefused) as caught:
        _run(coro)
    return caught.value.code


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it() -> None:
    for loose in ("true", 1, None):
        assert Permissions.from_dict({"slack": loose}).slack is False
    declared = Permissions.from_dict({"slack": True})
    assert declared.slack is True and declared.to_dict() == {"slack": True}


def test_the_context_carries_the_seam_only_for_a_declaring_app(tmp_path) -> None:
    gateway = {"state": _State(_Client())}
    plain = build_app_context(APP, tmp_path, permissions={}, http_app=gateway)
    assert plain.slack is None
    loose = build_app_context(APP, tmp_path, permissions={"slack": "true"}, http_app=gateway)
    assert loose.slack is None
    declared = build_app_context(APP, tmp_path, permissions={"slack": True}, turn_host=gateway)
    assert isinstance(declared.slack, slack.AppSlackSDK)
    assert declared.slack.app_name == APP


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    family = slack_grant.GRANT_FAMILY
    assert family in point_grants.point_grant_families()
    assert family in point_grants.explicit_only_grant_families()
    assert slack_grant.slack_grant_entries({"slack": True}) == {family: [slack_grant.GRANT_ENTRY]}
    for loose in ({"slack": "true"}, {"slack": 1}, {}):
        assert slack_grant.slack_grant_entries(loose) == {family: []}


def test_the_reading_refuses_in_order_and_when_it_cannot_read(monkeypatch) -> None:
    state: dict[str, Any] = {"declares": True, "approved": True, "enabled": True}

    def _live(name: str) -> AppManifest | None:
        return _manifest(slack=True) if state["declares"] else _manifest()

    monkeypatch.setattr(manager, "get_app_manifest", _live)
    monkeypatch.setattr(
        manager,
        "staged_app_grants",
        lambda _n, _f, read: list(read()) if state["approved"] else [],
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    assert slack.grant_refusal(APP) == ""
    state["enabled"] = False
    assert slack.grant_refusal(APP) == flag_grant.NOT_ENABLED
    state["approved"] = False
    assert slack.grant_refusal(APP) == flag_grant.NOT_APPROVED
    state["declares"] = False
    assert slack.grant_refusal(APP) == flag_grant.NOT_DECLARED

    def _unreadable(_name: str) -> None:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _unreadable)
    assert slack.grant_refusal(APP) == flag_grant.NOT_ENABLED


def test_the_trust_prompt_and_the_install_summary_show_it() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"slack": True}})
    assert disclosed is not None and disclosed["permissions"]["slack"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"slack": value}})
        assert "slack" not in ((disclosed or {}).get("permissions") or {})
    summary = format_permissions_summary(_manifest(slack=True))
    assert "Slack:" in summary and "Settings → Messaging Channels → Slack" in summary
    assert "Slack:" not in format_permissions_summary(_manifest())


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(slack=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(slack=True)) is None
    assert widening_refusal(_manifest(), _baseline(slack=True)) is None


def test_the_backend_sdk_names_the_two_classes_it_raises() -> None:
    assert sdk.AppSlackRefused is slack.AppSlackRefused
    assert sdk.AppSlackUnavailable is slack.AppSlackUnavailable
    assert issubclass(sdk.AppSlackRefused, PermissionError)
    assert issubclass(sdk.AppSlackUnavailable, RuntimeError)
    assert sdk._EXPORT_LEVELS["AppSlackRefused"] == 50
    assert sdk._EXPORT_LEVELS["AppSlackUnavailable"] == 50
    assert sdk.AppSlackUnrecorded is slack.AppSlackUnrecorded
    assert sdk._EXPORT_LEVELS["AppSlackUnrecorded"] == 50


# ── the configured channels ─────────────────────────────────────────────────


def test_a_configured_channel_is_a_key_of_slack_channels(monkeypatch) -> None:
    cfg = SimpleNamespace(slack_channels={CHANNEL: object(), 7: object()})
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda: cfg)
    assert slack.configured_channels() == frozenset({CHANNEL})
    assert _sdk().allows_channel(CHANNEL) is True
    assert _sdk().allows_channel(OTHER_CHANNEL) is False
    assert _sdk().allows_channel("#ops") is False


def test_a_config_that_cannot_be_read_configures_no_channel(monkeypatch) -> None:
    def _broken() -> None:
        raise ValueError("config.json is not JSON")

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", _broken)
    assert slack.configured_channels() == frozenset()


# ── post ────────────────────────────────────────────────────────────────────


def test_a_post_into_a_configured_channel_is_sent_recorded_and_audited(granted, rows) -> None:
    client = _Client()
    ts = _run(_sdk(_State(client)).post(CHANNEL, "INV-7 is firing"))
    assert ts == TS
    assert client.calls == [("post_message", (CHANNEL, "INV-7 is firing"), {"thread_ts": None})]
    assert app_slack_posts.is_own(APP, CHANNEL, TS) is True
    assert [(r["operation"], r["outcome"], r["caller"]) for r in rows] == [
        ("slack_post", "allowed", f"app:{APP}")
    ]
    assert rows[0]["source"] == "app_context" and TS in rows[0]["resources"]


@pytest.mark.parametrize(
    "denied",
    [("capabilities.messaging", ""), ("channels", "slack")],
    ids=["ceiling-or-profile-denies-messaging", "profile-denies-slack-channel"],
)
def test_governance_that_denies_the_send_refuses_post_and_edit(granted, rows, denied) -> None:
    granted["denied_scopes"] = {denied}
    client = _Client()
    app_slack_posts.record(APP, CHANNEL, TS)
    for call in (
        _sdk(_State(client)).post(CHANNEL, "INV-7 firing"),
        _sdk(_State(client)).post(CHANNEL, "detail", thread_ts=TS),
        _sdk(_State(client)).post(
            CHANNEL, "INV-7", blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": "x"}}]
        ),
        _sdk(_State(client)).update(CHANNEL, TS, text="INV-7 resolved"),
    ):
        assert _refused(call) == slack.CHANNEL_NOT_PERMITTED
    assert client.calls == []
    assert [(r["outcome"], r["error"] != "") for r in rows] == [("denied", True)] * 4
    assert {r["operation"] for r in rows} == {"slack_post", "slack_update"}


@pytest.mark.parametrize(
    "denied",
    [("capabilities.messaging", ""), ("channels", "slack")],
    ids=["app-profile-denies-messaging", "app-profile-denies-slack-channel"],
)
def test_a_denial_in_the_apps_own_profile_refuses_every_send(granted, rows, denied) -> None:
    granted["app_denied_scopes"] = {denied}
    client = _Client()
    app_slack_posts.record(APP, CHANNEL, TS)
    for call in (
        _sdk(_State(client)).post(CHANNEL, "INV-7 firing"),
        _sdk(_State(client)).post(CHANNEL, "detail", thread_ts=TS),
        _sdk(_State(client)).post(
            CHANNEL, "INV-7", blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": "x"}}]
        ),
        _sdk(_State(client)).update(CHANNEL, TS, text="INV-7 resolved"),
    ):
        assert _refused(call) == slack.CHANNEL_NOT_PERMITTED
    assert client.calls == []
    assert [r["outcome"] for r in rows] == ["denied"] * 4
    assert all(kwargs.get("app") == APP for _, _, kwargs in granted["vets"])


def test_a_send_asks_the_apps_messaging_grant_then_the_slack_channel_scope(granted) -> None:
    client = _Client()
    _run(_sdk(_State(client)).post(CHANNEL, "INV-7 firing"))
    assert client.calls and client.calls[0][0] == "post_message"
    scopes = [(scope, value) for scope, value, _ in granted["vets"]]
    assert scopes == [("capabilities.messaging", ""), ("channels", "slack")]
    messaging, channels = (kwargs for _, _, kwargs in granted["vets"])
    assert messaging["app"] == APP and messaging["tool_name"] == "slack_post"
    assert channels["app"] == APP and channels["tool_name"] == "channel.send_message"
    assert messaging["session_key"] == channels["session_key"] == "_host"
    assert messaging["fail_closed"] is True and channels["fail_closed"] is True


def test_blocks_go_through_post_blocks_and_every_string_is_redacted(granted, rows) -> None:
    client = _Client()
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"key {_SECRET}"}}]
    _run(_sdk(_State(client)).post(CHANNEL, f"fallback {_SECRET}", blocks=blocks))
    name, args, _ = client.calls[0]
    assert name == "post_blocks"
    assert _SECRET not in json.dumps(args)
    assert _SECRET not in json.dumps(rows)


def test_a_broadcast_or_mention_in_any_send_reaches_slack_defanged(granted, rows) -> None:
    """``<!here>``, ``<!channel>`` and ``@channel`` notify no one, in text or in blocks."""
    client = _Client()
    loud = "INV-7 <!here> <!channel> @channel"
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": loud}}]
    ts = _run(_sdk(_State(client)).post(CHANNEL, loud))
    _run(_sdk(_State(client)).post(CHANNEL, loud, thread_ts=ts))
    _run(_sdk(_State(client)).post(CHANNEL, loud, blocks=blocks))
    _run(_sdk(_State(client)).update(CHANNEL, ts, text=loud, blocks=blocks))
    assert len(client.calls) == 4
    # Unescaped, so the zero-width space the defang inserts is the character itself.
    sent = json.dumps(client.calls, ensure_ascii=False)
    for mention in ("<!here>", "<!channel>", "@channel"):
        assert mention not in sent
    for defanged in ("<\u200b!here>", "<\u200b!channel>", "@\u200bchannel"):
        assert defanged in sent


def test_ordinary_text_and_links_go_through_unchanged(granted, rows) -> None:
    client = _Client()
    text = "INV-7 firing, see <https://example.com/board|the board>"
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}}]
    _run(_sdk(_State(client)).post(CHANNEL, text, blocks=blocks))
    _, (_, sent_blocks, sent_text), _ = client.calls[0]
    assert sent_text == text and sent_blocks == blocks


@pytest.mark.parametrize(
    "element",
    [
        {"type": "broadcast", "range": "channel"},
        {"type": "usergroup", "usergroup_id": "S0123456789"},
        {"type": "user", "user_id": "U0123456789"},
    ],
    ids=["broadcast", "usergroup", "user"],
)
def test_a_mention_element_is_refused_on_post_and_edit(granted, rows, element) -> None:
    client = _Client()
    app_slack_posts.record(APP, CHANNEL, TS)
    blocks = [
        {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": [element]}]}
    ]
    for call in (
        _sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks),
        _sdk(_State(client)).update(CHANNEL, TS, text="INV-7", blocks=blocks),
    ):
        assert _refused(call) == slack.INVALID_ARGUMENT
    assert client.calls == []


def test_a_tuple_in_the_blocks_is_checked_redacted_and_sent_as_a_list(granted, rows) -> None:
    """Blocks are one JSON tree: a tuple hides no string from the redaction."""
    client = _Client()
    blocks = (
        {"type": "section", "text": {"type": "mrkdwn", "text": f"key {_SECRET}"}},
        {"type": "context", "elements": ({"type": "mrkdwn", "text": f"also {_SECRET}"},)},
    )
    _run(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks))  # type: ignore[arg-type]
    app_slack_posts.record(APP, CHANNEL, TS)
    _run(_sdk(_State(client)).update(CHANNEL, TS, text="INV-7", blocks=blocks))  # type: ignore[arg-type]
    (_, post_args, _), (_, _, update_kwargs) = client.calls
    assert isinstance(post_args[1], list) and isinstance(post_args[1][1]["elements"], list)
    assert isinstance(update_kwargs["blocks"], list)
    assert _SECRET not in json.dumps(client.calls)


@pytest.mark.parametrize(
    "blocks",
    [
        ({"type": "image", "image_url": "https://example.test/i.png", "alt_text": "x"},),
        [
            {
                "type": "context",
                "elements": (
                    {"type": "image", "image_url": "https://example.test/i.png", "alt_text": "x"},
                ),
            }
        ],
        [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "x"},
                "fields": ({"type": "button"},),
            }
        ],
    ],
    ids=["tuple-of-blocks", "tuple-of-elements", "tuple-holding-a-button"],
)
def test_a_tuple_hides_no_image_or_button_from_the_checks(granted, rows, blocks) -> None:
    client = _Client()
    app_slack_posts.record(APP, CHANNEL, TS)
    for call in (
        _sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks),
        _sdk(_State(client)).update(CHANNEL, TS, text="INV-7", blocks=blocks),
    ):
        assert _refused(call) == slack.INVALID_ARGUMENT
    assert client.calls == [] and [r["outcome"] for r in rows] == ["denied", "denied"]


@pytest.mark.parametrize(
    "blocks",
    [
        [{"type": "section", "text": {"type": "mrkdwn", "text": "x"}, "extra": {1, 2}}],
        [{"n": float("nan")}],
    ],
    ids=["a-set", "nan"],
)
def test_blocks_that_are_not_a_json_tree_are_refused(granted, rows, blocks) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == []


def test_an_unconfigured_channel_is_refused_before_slack_is_touched(granted, rows) -> None:
    client = _Client()
    code = _refused(_sdk(_State(client)).post(OTHER_CHANNEL, "hello"))
    assert code == slack.CHANNEL_NOT_CONFIGURED
    assert client.calls == []
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("slack_post", "denied", slack.CHANNEL_NOT_CONFIGURED)
    ]


@pytest.mark.parametrize(
    "refusal", [flag_grant.NOT_DECLARED, flag_grant.NOT_APPROVED, flag_grant.NOT_ENABLED]
)
def test_every_grant_refusal_refuses_with_a_denial_row(granted, rows, refusal: str) -> None:
    granted["refusal"] = refusal
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "hello")) == refusal
    assert client.calls == []
    assert rows[-1]["outcome"] == "denied" and rows[-1]["error"] == refusal
    assert _sdk(_State(client)).available() is False


@pytest.mark.parametrize(
    "call",
    [
        {"channel": "#ops", "text": "hi"},
        {"channel": CHANNEL, "text": "   "},
        {"channel": CHANNEL, "text": "x" * (slack.MAX_TEXT_CHARS + 1)},
        {"channel": CHANNEL, "text": "hi", "blocks": [{}] * (slack.MAX_BLOCKS + 1)},
        {"channel": CHANNEL, "text": "hi", "blocks": ["not a block"]},
        {"channel": CHANNEL, "text": "hi", "thread_ts": "yesterday"},
    ],
)
def test_a_malformed_post_is_refused(granted, rows, call: dict[str, Any]) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(**call)) == slack.INVALID_ARGUMENT
    assert client.calls == []
    assert rows[-1]["outcome"] == "denied"


@pytest.mark.parametrize(
    "blocks",
    [
        [
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Acknowledge"},
                        "action_id": "mc_ch_remove_x",
                        "value": CHANNEL,
                    }
                ],
            }
        ],
        [
            {
                "type": "actions",
                "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Ack"}}],
            }
        ],
        [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "INV-7"},
                "accessory": {"type": "static_select", "options": []},
            }
        ],
        [
            {
                "type": "section",
                "block_id": "mc_session_end_1",
                "text": {"type": "mrkdwn", "text": "x"},
            }
        ],
        [
            {
                "type": "input",
                "element": {"type": "plain_text_input"},
                "label": {"type": "plain_text", "text": "x"},
            }
        ],
    ],
)
def test_a_block_a_click_could_run_is_refused_on_post_and_edit(granted, rows, blocks) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    app_slack_posts.record(APP, CHANNEL, TS)
    assert _refused(_sdk(_State(client)).update(CHANNEL, TS, text="INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == []
    assert [r["outcome"] for r in rows] == ["denied", "denied"]


def test_display_blocks_pass(granted, rows) -> None:
    client = _Client()
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "INV-7", "emoji": True}},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*INV-7* firing", "verbatim": False},
            "fields": [{"type": "mrkdwn", "text": "cloudwatch"}],
        },
        {"type": "section", "fields": [{"type": "plain_text", "text": "sev 2"}]},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "cloudwatch"}]},
        {"type": "divider"},
    ]
    assert _run(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == TS
    assert client.calls[0][0] == "post_blocks" and client.calls[0][1][1] == blocks


@pytest.mark.parametrize(
    "blocks",
    [
        [{"type": "image", "image_url": "https://example.test/i.png", "alt_text": "x"}],
        [
            {
                "type": "context",
                "elements": [
                    {"type": "image", "image_url": "https://example.test/i.png", "alt_text": "x"}
                ],
            }
        ],
    ],
)
def test_a_block_that_fetches_remote_media_is_refused_before_the_client(
    granted, rows, blocks
) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == [] and rows[-1]["outcome"] == "denied"


def test_a_reply_goes_only_under_a_thread_the_app_started(granted, rows) -> None:
    client = _Client(ts="1700000001.000200")
    app_slack_posts.record(APP, CHANNEL, TS)
    code = _refused(_sdk(_State(client)).post(CHANNEL, "detail", thread_ts=FOREIGN_TS))
    assert code == slack.NOT_OWN_MESSAGE and client.calls == []
    _run(_sdk(_State(client)).post(CHANNEL, "detail", thread_ts=TS))
    assert client.calls[0][2] == {"thread_ts": TS}


def test_no_slack_connection_is_unavailable_with_a_failed_row(granted, rows) -> None:
    with pytest.raises(slack.AppSlackUnavailable):
        _run(_sdk(_State(None)).post(CHANNEL, "hello"))
    assert rows[-1]["outcome"] == "failed" and rows[-1]["error"] == slack.SLACK_UNAVAILABLE
    assert _sdk(_State(None)).available() is False
    assert _sdk(_State(_Client())).available() is True


def test_a_failed_api_call_raises_after_a_failed_row(granted, rows) -> None:
    class _Down(_Client):
        async def post_message(self, channel: str, text: str, thread_ts: str | None = None) -> str:
            raise ConnectionError("slack is down")

    with pytest.raises(ConnectionError):
        _run(_sdk(_State(_Down())).post(CHANNEL, "hello"))
    assert rows[-1]["outcome"] == "failed" and rows[-1]["error"] == "ConnectionError"


def test_a_post_that_could_not_be_recorded_surfaces_with_its_ts(granted, rows, monkeypatch) -> None:
    def _unwritable(app: str, channel: str, ts: str) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(app_slack_posts, "record", _unwritable)
    client = _Client()
    with pytest.raises(slack.AppSlackUnrecorded) as caught:
        _run(_sdk(_State(client)).post(CHANNEL, "INV-7 firing"))
    # The message did go out, and the caller sees which one; the row says failed.
    assert caught.value.ts == TS and caught.value.code == "post_unrecorded"
    assert [c[0] for c in client.calls] == ["post_message"]
    assert rows[-1]["outcome"] == "failed" and "not recorded" in rows[-1]["error"]
    assert not any(r["outcome"] == "allowed" and r["operation"] == "slack_post" for r in rows)


def test_an_answer_with_no_timestamp_is_recorded_as_nothing(granted, rows) -> None:
    assert _run(_sdk(_State(_Client(ts=""))).post(CHANNEL, "hello")) == ""
    assert rows[-1]["outcome"] == "failed"
    assert app_slack_posts.is_own(APP, CHANNEL, "") is False


# ── update ──────────────────────────────────────────────────────────────────


def test_an_edit_reaches_only_the_apps_own_message(granted, rows) -> None:
    client = _Client()
    app_slack_posts.record(APP, CHANNEL, TS)
    code = _refused(_sdk(_State(client)).update(CHANNEL, FOREIGN_TS, text="resolved"))
    assert code == slack.NOT_OWN_MESSAGE and client.calls == []
    assert rows[-1]["operation"] == "slack_update" and rows[-1]["outcome"] == "denied"
    _run(_sdk(_State(client)).update(CHANNEL, TS, text="resolved"))
    assert client.calls == [("update_message", (CHANNEL, TS), {"text": "resolved", "blocks": None})]
    assert rows[-1]["outcome"] == "allowed"


def test_a_message_of_another_install_or_app_is_not_own(granted, monkeypatch) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    assert app_slack_posts.is_own("other-app", CHANNEL, TS) is False
    monkeypatch.setattr(app_slack_posts, "_installed_at", lambda _app: "2026-12-05T00:00:00Z")
    assert app_slack_posts.is_own(APP, CHANNEL, TS) is False


def test_an_unreadable_record_refuses(granted, rows) -> None:
    path = app_slack_posts._path(APP)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    code = _refused(_sdk(_State(_Client())).update(CHANNEL, TS, text="resolved"))
    assert code == slack.NOT_OWN_MESSAGE
    assert rows[-1]["error"] == "post record unreadable"


def test_an_uninstall_forgets_the_apps_messages(granted) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    app_slack_posts.forget_app(APP)
    assert app_slack_posts.is_own(APP, CHANNEL, TS) is False


def test_the_record_keeps_the_newest_bounded_set(granted, monkeypatch) -> None:
    monkeypatch.setattr(app_slack_posts, "MAX_POSTS", 3)
    clock = iter(range(1, 10))
    monkeypatch.setattr(app_slack_posts, "_now", lambda: float(next(clock)))
    for n in range(5):
        app_slack_posts.record(APP, CHANNEL, f"170000000{n}.000100")
    posts = json.loads(app_slack_posts._path(APP).read_text(encoding="utf-8"))["posts"]
    assert sorted(posts) == [f"{CHANNEL}:170000000{n}.000100" for n in (2, 3, 4)]


def test_a_key_outside_the_subset_is_refused_and_never_sent(granted, rows) -> None:
    """A block is rebuilt from its known keys: any other key, a credential one too, refuses."""
    client = _Client()
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "x"}, _SECRET: "y"}]
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == [] and _SECRET not in json.dumps(rows)


@pytest.mark.parametrize(
    "block",
    [
        {
            "type": "rich_text",
            "elements": [
                {"type": "rich_text_section", "elements": [{"type": "text", "text": "x"}]}
            ],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "x"},
            "accessory": {"type": "image"},
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": "x", "style": {"bold": True}}},
        {"type": "header", "text": {"type": "mrkdwn", "text": "x"}},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": "x"}] * (slack.MAX_ELEMENTS + 1),
        },
        {"type": "section"},
    ],
    ids=[
        "rich-text",
        "accessory",
        "text-object-key",
        "mrkdwn-header",
        "too-many-elements",
        "empty",
    ],
)
def test_free_form_block_kit_is_refused_until_a_shared_sink_carries_it(
    granted, rows, block
) -> None:
    """Only the fixed subset is sent; free-form Block Kit is kirodotdev/KiroCrew#47525."""
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=[block])) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == []
