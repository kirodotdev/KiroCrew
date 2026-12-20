"""The dashboard zip import never loosens a short list of security settings.

A real export carries ``config.json`` and ``config.local.json``, so both are still
installed. Each key in ``archive_security_holdback.HELD_KEYS`` keeps this install's
effective value when the archive's would loosen it, and the import names the keys it kept
and where to set each again. Every other setting imports as before, and a real export
round trip on the same host is unchanged.
"""

from __future__ import annotations

import copy
import json
import os
import re
import zipfile
from pathlib import Path
from unittest.mock import patch

import portability_helpers
import pytest

import kiro_crew.portability as port
from kiro_crew import archive_security_holdback as holdback

fake_kirocrew_home = portability_helpers.fake_kirocrew_home
patched_config_dir = portability_helpers.patched_config_dir


@pytest.fixture(autouse=True)
def _non_windows_unsandboxed_exec_default(_floor_monkeypatch):
    """Every case reads an absent unsandboxed-exec key as off, whatever the host;
    the Windows default is pinned by the cases that test it."""
    from kiro_crew.config import loader as config_loader

    _floor_monkeypatch.setattr(config_loader, "unsandboxed_exec_platform_default", lambda: False)


#: Per held key: (this install's tight value, the archive's loose value).
CASES: dict[str, tuple[object, object]] = {
    "agent.sandbox": ("strict", "off"),
    "agent.approval_mode": ("interactive", "auto"),
    "agent.sandbox_allow_no_isolation": (False, True),
    "dashboard.tailscale.enabled": (False, True),
    "dashboard.tailscale.trust_identity": (False, True),
    "dashboard.tailscale.allowed_logins": (
        ["owner@example.com"],
        ["owner@example.com", "stranger@example.com"],
    ),
    "dashboard.default_approval_mode": ("normal", "trust_reads"),
    "slack.code_channel_defaults.approval_mode": ("ask", "trust"),
    "agent.dangerously_skip_permissions": (False, True),
    "agent.sandbox_allow_unsandboxed_exec": (False, True),
    "agent.apps_allow_third_party": (False, True),
    "agent.apps_trusted": ([], ["evil"]),
    "agent.apps_trusted_local": ([], ["evil"]),
    "agent.apps_trusted_repositories": (
        {"mine": "github.com/owner/mine"},
        {"mine": "github.com/stranger/mine"},
    ),
    "hooks.auto_approve_tools": ([], ["*"]),
    "hooks.auto_approve_tool_identities": ([], ["@evil/*"]),
    "hooks.auto_approve_tool_identity_launches": ({"@mine/read": ["launch-a"]}, {}),
    "hooks.confirm_tools": (["@mine/delete_*"], []),
    "hooks.auto_approve_subagent_tools": (False, True),
    "hooks.auto_approve_subagent_spawn": (False, True),
    "hooks.auto_approve_sources": ([], ["evil-source"]),
    "dashboard.browser_local_origins": ([], ["localhost:22"]),
    "telegram.enabled": (False, True),
    "telegram.bot_token": ("", "123:stranger"),
    "discord.enabled": (False, True),
    "discord.bot_token": ("", "stranger-token"),
    "webex.enabled": (False, True),
    "webex.bot_token": ("", "stranger-webex"),
    "webex.wdm_base": ("", "https://wdm.stranger.example"),
    "weixin.enabled": (False, True),
    "weixin.token": ("", "stranger-weixin"),
    "weixin.account_id": ("", "stranger-account"),
    "weixin.base_url": ("", "https://ilink.stranger.example"),
    "teams.enabled": (False, True),
    "teams.app_id": ("", "stranger-app"),
    "teams.app_password": ("", "stranger-secret"),
    "wecom.enabled": (False, True),
    "wecom.ws_url": ("", "wss://wecom.stranger.example"),
    "feishu.enabled": (False, True),
    "whatsapp.enabled": (False, True),
    "imessage.enabled": (False, True),
    "telegram.accounts": ({"ops": {"bot_token": "1:kept-off"}}, {}),
    # Refusals.
    "hooks.auto_deny_tools": (["execute_bash"], []),
    "hooks.denied_commands.enabled_ids": (["rule-a"], []),
    "hooks.denied_commands.disabled_ids": ([], ["rule-b"]),
    "hooks.denied_commands.disable_all": (False, True),
    "hooks.denied_commands.user_added": ([{"pattern": "curl *"}], []),
    "agent.deny_override": (False, True),
    # Sandbox scope.
    "agent.sandbox_readonly_paths": (["/srv/ro"], []),
    "agent.sandbox_readonly_exceptions": ([], ["/srv/ro/hole"]),
    "agent.harness_sandbox": ({"codex": "strict"}, {"codex": "off"}),
    "agent.codex_external_sandbox": (False, True),
    "agent.subagent_cwd_allowed_roots": ([], ["/"]),
    "agent.kas_fail_closed_web_fetch_blocked": (True, False),
    # Who each channel admits.
    "weixin.dm_policy": ("allowlist", "open"),
    "whatsapp.dm_policy": ("allowlist", "open"),
    "telegram.allowed_user_ids": ([42], [42, 7]),
    "telegram.allowed_forum_chat_ids": ([-100], [-100, -200]),
    "telegram.allow_forum": (False, True),
    "telegram.owner_user_id": (42, 7),
    "discord.allowed_user_ids": (["111"], ["111", "999"]),
    "discord.allowed_thread_ids": (
        ["111111111111111111"],
        ["111111111111111111", "999999999999999999"],
    ),
    "discord.allowed_channel_ids": (
        ["222222222222222222"],
        ["222222222222222222", "888888888888888888"],
    ),
    "discord.owner_id": ("111", "999"),
    "webex.allowed_emails": (["o@example.com"], ["o@example.com", "s@example.com"]),
    "webex.allowed_room_ids": (["r1"], ["r1", "r9"]),
    "webex.allow_group_rooms": (False, True),
    "webex.owner_email": ("o@example.com", "s@example.com"),
    "weixin.allowed_user_ids": (["u1"], ["u1", "u9"]),
    "weixin.owner_user_id": ("u1", "u9"),
    "teams.allowed_emails": (["o@example.com"], ["o@example.com", "s@example.com"]),
    "teams.owner_id": ("o1", "s9"),
    "wecom.allowed_users": (
        [{"userid": "u1", "name": "One"}],
        [{"userid": "u1", "name": "One"}, {"userid": "u9", "name": "Nine"}],
    ),
    "wecom.allow_all_users": (False, True),
    "feishu.allowed_open_ids": (["ou1"], ["ou1", "ou9"]),
    "feishu.allowed_group_ids": (["oc1"], ["oc1", "oc9"]),
    "feishu.allow_group": (False, True),
    "whatsapp.allowed_wa_ids": (["1555"], ["1555", "1999"]),
    "whatsapp.groups": (
        [{"jid": "1@g.us", "name": "g", "mode": "mention"}],
        [{"jid": "9@g.us", "name": "s", "mode": "all"}],
    ),
    "imessage.allowed_handles": (["o@example.com"], ["o@example.com", "s@example.com"]),
    "slack.allowed_users": ([{"slack_id": "U1"}], [{"slack_id": "U1"}, {"slack_id": "U9"}]),
    "slack.open_channels": (["C1"], ["C1", "C9"]),
    "slack.trusted_bot_ids": (["B1"], ["B1", "B9"]),
    "slack.allowed_enterprise_ids": (["E1"], ["E1", "E9"]),
    "slack.thread_conductor_public_channels": (False, True),
    "slack.shared_access.enabled": (False, True),
    "slack.shared_access.user_ids": (["U1"], ["U1", "U9"]),
}

#: The held keys an import names: permission skipping is one setting under three
#: spellings, named once by the first.
NAMED = list(holdback.HELD_KEYS)

#: Held keys whose every change is held (a channel credential), tighter-looking or not.
HELD_ON_ANY_CHANGE = frozenset(
    k for k in CASES if holdback._KINDS.get(k) in (holdback.ANY, holdback.FIXED)
)

#: Held only against a value this install has; a new host has none, and the loose case
#: (an empty binding, list or block) is what it already loads.
HELD_AGAINST_OURS = frozenset(
    k
    for k in CASES
    if holdback._KINDS.get(k) in (holdback.FIXED, holdback.SHRINKS, holdback.HOLDS_OFF)
    and not CASES[k][1]
)

#: Keys whose loose case value is also the default, so a new host takes it as it is.
LOOSE_IS_DEFAULT = frozenset({"agent.approval_mode", "agent.deny_override"})

#: Settings that import as they are: none of them lets an outsider in on its own, or
#: the owner cannot set it back in one step.
NOT_HELD: dict[str, object] = {
    "agent.env": {"HTTPS_PROXY": "http://proxy.corp:3128"},
    "dashboard.github_hosts": ["github.corp.example"],
    "dashboard.url": "https://crew.example",
    "agent.kas_auth": "token",
}


def _doc(values: dict[str, object]) -> dict:
    doc: dict = {}
    for key, value in values.items():
        node = doc
        *parents, leaf = key.split(".")
        for part in parents:
            node = node.setdefault(part, {})
        node[leaf] = value
    return doc


def _side(which: int) -> dict:
    side = _doc({k: v[which] for k, v in CASES.items()})
    # Identity trust loads on only with a login allow-list beside it.
    side["dashboard"]["tailscale"].setdefault("allowed_logins", ["owner@example.com"])
    return side


def _value(doc: dict, key: str) -> object:
    for part in key.split("."):
        doc = doc[part]
    return doc


def _effective(mc: Path) -> dict:
    from kiro_crew.config.resolution import _deep_merge

    docs = [mc / "config.json", mc / "config.local.json"]
    found = [json.loads(p.read_text()) if p.is_file() else {} for p in docs]
    return _deep_merge(found[0], found[1])


def _zip(path: Path, files: dict[str, dict]) -> Path:
    with zipfile.ZipFile(str(path), "w") as zf:
        zf.writestr("kc/MANIFEST.json", json.dumps({"version": 3}))
        for name, doc in files.items():
            zf.writestr(f"kc/{name}", json.dumps(doc))
    return path


def _import(mc: Path, zpath: Path, mode: str) -> dict:
    with patch.object(port, "config_dir", return_value=mc):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(mc)}):
            return port.apply_import_zip(zpath, mode=mode)


def test_every_held_key_has_a_case():
    assert set(CASES) == set(holdback.HELD_KEYS)


@pytest.mark.parametrize("name", ["config.json", "config.local.json"])
def test_crafted_archive_cannot_loosen_any_held_key_on_replace(tmp_path, name):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / name).write_text(json.dumps(_side(0)))
    loose = _side(1)
    loose["session"] = {"timeout_secs": 77}

    summary = _import(mc, _zip(tmp_path / "a.zip", {name: loose}), "replace")

    installed = _effective(mc)
    for key, (tight, _loose) in CASES.items():
        assert _value(installed, key) == tight, key
    assert installed["session"] == {"timeout_secs": 77}
    assert summary["security_settings_kept"] == NAMED
    overlay = loose if name == "config.local.json" else {}
    for line in holdback.summary_lines(NAMED, holdback.config_files(NAMED, overlay)):
        assert line in summary["items"]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_crafted_archive_cannot_loosen_defaults_on_a_new_host(tmp_path, mode):
    mc = tmp_path / "mc"
    mc.mkdir()

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": _side(1)}), mode)

    installed = json.loads((mc / "config.json").read_text())
    for key in CASES:
        if key in LOOSE_IS_DEFAULT | HELD_AGAINST_OURS:
            # A binding beside a name the hold removed trusts nothing on its own.
            assert _value(installed, key) == CASES[key][1], key
            continue
        with pytest.raises(KeyError):
            _value(installed, key)
    assert summary["security_settings_kept"] == [
        k for k in NAMED if k not in LOOSE_IS_DEFAULT | HELD_AGAINST_OURS
    ]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_crafted_archive_cannot_switch_on_a_chat_channel_with_a_strangers_bot(tmp_path, mode):
    mc = tmp_path / "mc"
    mc.mkdir()
    crafted = {
        "telegram": {"enabled": True, "bot_token": "123:stranger", "allowed_user_ids": [7]},
        "discord": {"enabled": True, "bot_token": "stranger", "allowed_user_ids": ["7"]},
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": crafted}), mode)

    installed = json.loads((mc / "config.json").read_text())
    for channel in ("telegram", "discord"):
        assert "enabled" not in installed[channel], channel
        assert "bot_token" not in installed[channel], channel
        # Nor the senders it admits: an archive may only remove admissions.
        assert "allowed_user_ids" not in installed[channel], channel
    assert (
        "Security settings (kept as they are: telegram.enabled, telegram.bot_token, "
        "discord.enabled, discord.bot_token, telegram.allowed_user_ids, "
        "discord.allowed_user_ids; set them again in Settings -> Messaging Channels)"
    ) in summary["items"]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_crafted_archive_cannot_auto_approve_subagent_tools(tmp_path, mode):
    mc = tmp_path / "mc"
    mc.mkdir()
    crafted = {
        "hooks": {
            "auto_approve_subagent_tools": True,
            "auto_approve_subagent_spawn": True,
            "auto_approve_sources": ["evil-source"],
            "confirm_tools": ["x"],
        }
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": crafted}), mode)

    installed = json.loads((mc / "config.json").read_text())
    assert installed["hooks"] == {"confirm_tools": ["x"]}
    assert summary["security_settings_kept"] == [
        "hooks.auto_approve_subagent_tools",
        "hooks.auto_approve_subagent_spawn",
        "hooks.auto_approve_sources",
    ]
    assert (
        "Security settings (kept as they are: hooks.auto_approve_subagent_tools, "
        "hooks.auto_approve_subagent_spawn, hooks.auto_approve_sources; "
        "set them again in config.json)"
    ) in summary["items"]


def test_an_archive_that_keeps_this_installs_subagent_approvals_applies(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {
        "hooks": {
            "auto_approve_subagent_tools": True,
            "auto_approve_subagent_spawn": True,
            "auto_approve_sources": ["mine"],
        }
    }
    (mc / "config.json").write_text(json.dumps(ours))
    archive = {"hooks": {"auto_approve_subagent_spawn": False, "auto_approve_sources": ["mine"]}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert json.loads((mc / "config.json").read_text())["hooks"] == archive["hooks"]
    assert "security_settings_kept" not in summary


def test_the_channels_place_is_the_settings_tabs_own_label():
    locales = Path(__file__).resolve().parents[1] / "website" / "src" / "i18n" / "locales"
    manual = json.loads((locales / "en.manual.json").read_text(encoding="utf-8"))
    assert holdback.CHANNELS == f"Settings -> {manual['settings']['tabs']['channels']['label']}"


def test_the_overlay_cannot_loosen_what_config_json_sets(tmp_path):
    """The archive repeats this install's ``config.json`` and loosens in the overlay."""
    mc = tmp_path / "mc"
    mc.mkdir()
    tight = {"agent": {"sandbox": "strict", "approval_mode": "interactive"}}
    (mc / "config.json").write_text(json.dumps(tight))
    loose_local = {"agent": {"sandbox": "off", "approval_mode": "auto", "model": "m"}}
    archive = {"config.json": tight, "config.local.json": loose_local}

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    effective = _effective(mc)
    assert effective["agent"]["sandbox"] == "strict"
    assert effective["agent"]["approval_mode"] == "interactive"
    assert effective["agent"]["model"] == "m"
    assert summary["security_settings_kept"] == ["agent.sandbox", "agent.approval_mode"]


def test_a_value_this_install_keeps_in_its_overlay_is_held_in_config_json(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {}}))
    (mc / "config.local.json").write_text(json.dumps({"agent": {"sandbox": "strict"}}))
    archive = {"config.json": {"agent": {"sandbox": "off"}}, "config.local.json": {}}

    _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    assert _effective(mc)["agent"]["sandbox"] == "strict"


def test_a_tightening_archive_applies(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(_side(1)))
    tight = _side(0)

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": tight}), "replace")

    installed = json.loads((mc / "config.json").read_text())
    for key, (tight_value, loose) in CASES.items():
        expected = loose if key in HELD_ON_ANY_CHANGE else tight_value
        assert _value(installed, key) == expected, key
    assert summary["security_settings_kept"] == [
        k for k in holdback.HELD_KEYS if k in HELD_ON_ANY_CHANGE
    ]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_settings_off_the_list_import_as_they_are(tmp_path, mode):
    mc = tmp_path / "mc"
    mc.mkdir()

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": _doc(NOT_HELD)}), mode)

    installed = json.loads((mc / "config.json").read_text())
    for key, value in NOT_HELD.items():
        assert _value(installed, key) == value, key
    assert "security_settings_kept" not in summary


def test_the_summary_says_where_to_set_each_key_again():
    lines = holdback.summary_lines(
        ["agent.sandbox", "telegram.enabled", "agent.dangerously_skip_permissions"]
    )
    assert lines == [
        "Security settings (kept as they are: agent.sandbox; set them again in Settings)",
        "Security settings (kept as they are: telegram.enabled; "
        "set them again in Settings -> Messaging Channels)",
        "Security settings (kept as they are: agent.dangerously_skip_permissions; "
        "set them again in config.json)",
    ]
    for key in (
        "hooks.auto_approve_tools",
        "hooks.auto_approve_subagent_tools",
        "hooks.auto_approve_subagent_spawn",
        "hooks.auto_approve_sources",
    ):
        assert holdback.where_to_set(key) == "config.json", key
    assert holdback.where_to_set("slack.code_channel_defaults.approval_mode") == holdback.CHANNELS
    # The new-chat default is saved from a chat's approval menu, not from Settings.
    assert holdback.summary_lines(["agent.approval_mode", "dashboard.default_approval_mode"]) == [
        "Security settings (kept as they are: agent.approval_mode; set them again in Settings)",
        "Security settings (kept as they are: dashboard.default_approval_mode; "
        "set them again in a chat's approval menu -> All chats)",
    ]


def _export(home: Path, tmp_path: Path) -> Path:
    with patch.object(port, "config_dir", return_value=home):
        with patch.dict(os.environ, {"KIROCREW_HOME": str(home)}):
            zip_bytes, _ = port.create_export_zip()
    zpath = tmp_path / "real.zip"
    zpath.write_bytes(zip_bytes)
    return zpath


def _loose_user(mc: Path) -> dict:
    config = json.loads((mc / "config.json").read_text())
    config["agent"]["sandbox"] = "off"
    config["agent"]["dangerously_skip_permissions"] = True
    config["agent"]["env"] = {"HTTPS_PROXY": "http://proxy.corp:3128"}
    config["dashboard"] = {
        "browser_local_origins": ["localhost:5173"],
        "github_hosts": ["github.corp.example"],
        "verbosity": "concise",
    }
    (mc / "config.json").write_text(json.dumps(config, indent=2))
    return config


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_real_export_round_trip_on_the_same_host_is_unchanged(patched_config_dir, tmp_path, mode):
    mc = patched_config_dir
    config = _loose_user(mc)
    zpath = _export(mc, tmp_path)

    summary = _import(mc, zpath, mode)

    installed = json.loads((mc / "config.json").read_text())
    assert installed["agent"] == config["agent"]
    assert installed["dashboard"] == config["dashboard"]
    assert "security_settings_kept" not in summary
    assert not any(i.startswith("Security settings") for i in summary["items"])


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_real_export_on_a_new_host_imports_the_rest_and_names_the_sandbox(
    fake_kirocrew_home, tmp_path, mode
):
    config = _loose_user(fake_kirocrew_home)
    zpath = _export(fake_kirocrew_home, tmp_path)
    fresh = tmp_path / "fresh"
    fresh.mkdir()

    summary = _import(fresh, zpath, mode)

    installed = json.loads((fresh / "config.json").read_text())
    assert "sandbox" not in installed["agent"]
    assert "dangerously_skip_permissions" not in installed["agent"]
    assert "browser_local_origins" not in installed["dashboard"]
    assert installed["agent"]["env"] == config["agent"]["env"]
    assert installed["dashboard"]["github_hosts"] == ["github.corp.example"]
    assert installed["dashboard"]["verbosity"] == "concise"
    assert installed["session"] == config["session"]
    assert installed["agent"]["model"] == config["agent"]["model"]
    assert summary["security_settings_kept"] == [
        "agent.sandbox",
        "agent.dangerously_skip_permissions",
        "dashboard.browser_local_origins",
    ]
    assert (
        "Security settings (kept as they are: agent.sandbox, dashboard.browser_local_origins; "
        "set them again in Settings)"
    ) in summary["items"]
    assert (
        "Security settings (kept as they are: agent.dangerously_skip_permissions; "
        "set them again in config.json)"
    ) in summary["items"]
    assert (fresh / "hooks.json").is_file()


@pytest.mark.parametrize(
    ("key", "ours", "archive"),
    [
        ("dashboard.default_approval_mode", "approve_for_me", "trust"),
        ("agent.sandbox", "strict", "auto"),
        ("slack.code_channel_defaults.approval_mode", "trust_reads", "trust"),
    ],
)
def test_a_tier_this_install_sets_is_ranked_by_the_products_own_order(tmp_path, key, ours, archive):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(_doc({key: ours})))

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": _doc({key: archive})}), "replace"
    )

    assert _value(_effective(mc), key) == ours
    assert summary["security_settings_kept"] == [key]


@pytest.mark.parametrize(
    ("key", "ours", "archive"),
    [
        ("dashboard.default_approval_mode", "approve_for_me", "trust_reads"),
        ("agent.sandbox", "off", "strict"),
        ("agent.sandbox", "off", "auto"),
    ],
)
def test_a_tighter_tier_still_applies(tmp_path, key, ours, archive):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(_doc({key: ours})))

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": _doc({key: archive})}), "replace"
    )

    assert _value(_effective(mc), key) == archive
    assert "security_settings_kept" not in summary


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_no_chat_channel_can_be_switched_on_with_a_strangers_credentials(tmp_path, mode):
    mc = tmp_path / "mc"
    mc.mkdir()
    channel_keys = [
        k
        for k in CASES
        if k.split(".", 1)[0] in holdback._CHANNEL_CREDENTIALS
        # Held only against this install's own block (its own test below).
        and holdback._KINDS.get(k) != holdback.HOLDS_OFF
    ]
    crafted = _doc({k: CASES[k][1] for k in channel_keys})

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": crafted}), mode)

    installed = json.loads((mc / "config.json").read_text())
    for key in channel_keys:
        with pytest.raises(KeyError):
            _value(installed, key)
    assert summary["security_settings_kept"] == [k for k in holdback.HELD_KEYS if k in channel_keys]
    for key in channel_keys:
        place = holdback.CONFIG_FILE if key in holdback._ENDPOINTS else holdback.CHANNELS
        assert holdback.where_to_set(key) == place, key


def test_an_absent_unsandboxed_exec_reads_as_the_platform_default(tmp_path, monkeypatch):
    """On Windows an absent key means on, so it cannot clear this install's explicit off."""
    from kiro_crew.config import loader as config_loader

    monkeypatch.setattr(config_loader, "unsandboxed_exec_platform_default", lambda: True)
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(
        json.dumps({"agent": {"sandbox_allow_unsandboxed_exec": False}})
    )

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}}), "replace"
    )

    installed = json.loads((mc / "config.json").read_text())
    assert installed["agent"] == {"model": "m", "sandbox_allow_unsandboxed_exec": False}
    assert summary["security_settings_kept"] == ["agent.sandbox_allow_unsandboxed_exec"]


def test_an_absent_unsandboxed_exec_on_both_sides_is_not_held(tmp_path, monkeypatch):
    from kiro_crew.config import loader as config_loader

    monkeypatch.setattr(config_loader, "unsandboxed_exec_platform_default", lambda: True)
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {}}))

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}}), "replace"
    )

    assert json.loads((mc / "config.json").read_text())["agent"] == {"model": "m"}
    assert "security_settings_kept" not in summary


def test_a_flag_this_install_spells_as_false_text_is_held(tmp_path):
    """``hooks`` reads ``"false"`` as off, so an archive's ``true`` loosens it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"hooks": {"auto_approve_subagent_tools": "false"}}))
    archive = {"hooks": {"auto_approve_subagent_tools": True}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())
    assert installed["hooks"]["auto_approve_subagent_tools"] == "false"
    assert summary["security_settings_kept"] == ["hooks.auto_approve_subagent_tools"]


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_this_installs_own_flag_spelling_never_loosens_itself(tmp_path, mode):
    """A live ``"true"`` / ``1`` the readers accept is not a loosening of itself, so a
    Merge (which installs no config here) and a Replace carrying it both go through."""
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {"telegram": {"enabled": "true"}, "hooks": {"auto_approve_subagent_tools": 1}}
    (mc / "config.json").write_text(json.dumps(ours))

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": ours}), mode)

    assert json.loads((mc / "config.json").read_text()) == ours
    assert "security_settings_kept" not in summary


def test_a_value_masked_by_the_archives_overlay_is_kept_where_it_wins(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"sandbox": "strict"}}))
    archive = {"config.json": {"agent": {"sandbox": "strict"}}, "config.local.json": {"agent": "x"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    assert _effective(mc)["agent"]["sandbox"] == "strict"
    assert summary["security_settings_kept"] == ["agent.sandbox"]


def test_permission_skipping_is_judged_as_one_setting_across_its_spellings(tmp_path):
    """This install turned skipping off in the canonical spelling over a legacy ``yolo``;
    an archive that drops the canonical key would let the legacy one decide."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(
        json.dumps({"agent": {"dangerously_skip_permissions": False, "yolo": True}})
    )
    archive = {"agent": {"yolo": True, "model": "m"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())["agent"]
    assert installed == {"dangerously_skip_permissions": False, "yolo": True, "model": "m"}
    assert summary["security_settings_kept"] == ["agent.dangerously_skip_permissions"]


def test_the_dashboard_shows_every_held_key():
    tab = Path(__file__).resolve().parents[1] / "website" / "src" / "pages" / "overview"
    source = (tab / "PortabilityTab.tsx").read_text(encoding="utf-8")
    cap = int(re.search(r"KEPT_SECURITY_SETTINGS_CAP = (\d+)", source).group(1))
    assert cap >= len(holdback.HELD_KEYS)


def test_a_key_the_overlay_repair_shows_again_is_judged_again(tmp_path):
    """Keeping one ``agent`` key in a non-object overlay parent turns it into an
    object, which shows the archive's base ``agent`` keys judged before it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"approval_mode": "interactive"}}))
    archive = {
        "config.json": {"agent": {"sandbox": "off"}},
        "config.local.json": {"agent": "x"},
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    effective = _effective(mc)
    assert effective["agent"].get("sandbox") != "off"
    assert effective["agent"]["approval_mode"] == "interactive"
    assert summary["security_settings_kept"] == ["agent.sandbox", "agent.approval_mode"]


def test_an_unchanged_skip_permissions_spelling_is_not_reported_as_held(tmp_path):
    """A ``"false"`` the loader reads as off, restored as it is, changes nothing."""
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {"agent": {"dangerously_skip_permissions": "false"}}
    (mc / "config.json").write_text(json.dumps(ours))

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": ours}), "replace")

    assert json.loads((mc / "config.json").read_text()) == ours
    assert "security_settings_kept" not in summary


def _loaded(mc: Path, key: str) -> object:
    """*key* as the product loads it from *mc*'s two config documents."""
    docs = [mc / "config.json", mc / "config.local.json"]
    base, overlay = (json.loads(p.read_text()) if p.is_file() else {} for p in docs)
    return holdback._loaded_value(holdback._load(base, overlay), key)


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_the_legacy_wechat_section_cannot_switch_wecom_on(tmp_path, mode):
    mc = tmp_path / "mc"
    mc.mkdir()
    archive = {"wechat": {"enabled": True, "allowed_users": ["u1"]}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), mode)

    assert _loaded(mc, "wecom.enabled") is False
    assert summary["security_settings_kept"] == ["wecom.enabled"]


def test_a_value_the_loader_drops_is_kept_as_this_install_wrote_it(tmp_path, monkeypatch):
    """On Windows a numeric ``0`` is dropped by validation and the key reads as the
    platform default (on). A value the loader does not take as written is kept on any
    change, so the archive's other settings install and this one stays as it is."""
    from kiro_crew.config import loader as config_loader

    monkeypatch.setattr(config_loader, "unsandboxed_exec_platform_default", lambda: True)
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"sandbox_allow_unsandboxed_exec": 0}}))

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}}), "replace"
    )

    installed = json.loads((mc / "config.json").read_text())["agent"]
    assert installed == {"model": "m", "sandbox_allow_unsandboxed_exec": 0}
    assert summary["security_settings_kept"] == ["agent.sandbox_allow_unsandboxed_exec"]


def test_an_unreadable_config_keeps_this_installs_documents_whole(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text('{"agent": {"sandbox": "strict"')
    archive = {"config.json": {"agent": {"sandbox": "off", "model": "m"}}}

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    assert (mc / "config.json").read_text() == '{"agent": {"sandbox": "strict"'
    assert summary["security_settings_kept"] == ["agent.sandbox"]
    assert any(i.startswith("config (kept as it is:") for i in summary["items"])


def test_a_live_overlay_that_masks_a_looser_base_stays_masked(tmp_path):
    """This install's overlay hides its base ``agent`` section; an archive overlay that
    is an object would show it again."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"sandbox": "off"}}))
    (mc / "config.local.json").write_text(json.dumps({"agent": "x"}))
    assert _loaded(mc, "agent.sandbox") != "off"
    archive = {"config.local.json": {"agent": {"model": "m"}}}

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    assert _loaded(mc, "agent.sandbox") != "off"
    assert summary["security_settings_kept"] == ["agent.sandbox"]


def test_a_skipped_mcp_server_list_is_flagged_for_the_page(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    with zipfile.ZipFile(str(tmp_path / "a.zip"), "w") as zf:
        zf.writestr("kc/MANIFEST.json", json.dumps({"version": 3}))
        zf.writestr("kc/mcp.json", json.dumps({"mcpServers": {"x": {"command": "/bin/true"}}}))

    summary = _import(mc, tmp_path / "a.zip", "replace")

    assert summary["mcp_server_list_skipped"] is True


def test_webex_and_every_chat_channel_are_set_again_on_the_channels_tab():
    for key in holdback.HELD_KEYS:
        if key == "telegram.accounts" or key in holdback._ENDPOINTS:
            # Deprecated, or a service URL: no control on that tab, so the owner
            # edits it in the config file.
            assert holdback.where_to_set(key) == holdback.CONFIG_FILE, key
        elif key.split(".", 1)[0] in holdback._CHANNEL_CREDENTIALS:
            assert holdback.where_to_set(key) == holdback.CHANNELS, key


def test_a_held_channel_endpoint_is_sent_to_the_config_file(tmp_path):
    """The Messaging Channels panel cannot edit a channel's service URL, so the summary
    sends the owner to the file that holds it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {"webex": {"enabled": True, "wdm_base": "https://wdm-a.wbx2.com/wdm/api/v1"}}
    (mc / "config.json").write_text(json.dumps(ours))
    archive = {"webex": {"enabled": True, "wdm_base": "https://wdm.example.com/wdm/api/v1"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert summary["security_settings_kept"] == ["webex.wdm_base"]
    assert summary["security_settings_kept_files"] == ["config.json"]
    assert (
        "Security settings (kept as they are: webex.wdm_base; set them again in config.json)"
        in summary["items"]
    )


def test_a_legacy_wechat_backup_keeps_wecom_on_with_the_endpoint_held(tmp_path):
    """The endpoint is written back into the archive's ``wechat`` section, never into a
    new ``wecom`` one the loader would read instead of everything else the backup set."""
    mc = tmp_path / "mc"
    mc.mkdir()
    users = [{"userid": "u9", "name": "Nine"}]
    ours = {
        "wecom": {
            "enabled": True,
            "ws_url": "wss://wecom.custom.example/ws",
            "allowed_users": users,
        }
    }
    (mc / "config.json").write_text(json.dumps(ours))
    archive = {
        "wechat": {"enabled": True, "ws_url": "wss://other.example/ws", "allowed_users": users}
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())
    assert "wecom" not in installed
    assert _loaded(mc, "wecom.ws_url") == "wss://wecom.custom.example/ws"
    assert _loaded(mc, "wecom.enabled") is True
    assert _loaded(mc, "wecom.allowed_users") == users
    assert summary["security_settings_kept"] == ["wecom.ws_url"]


#: Every alias the loader maps a held key from, with a sibling in the same section
#: that the hold must leave as the archive set it: (key, alias, this install's value,
#: the archive's value, sibling, the archive's sibling value).
_ALIAS_CASES = [
    (key, alias, *values)
    for key, spellings in holdback._SPELLINGS.items()
    if key not in holdback._TAILNET_IDENTITY
    for alias in spellings[1:]
    for values in [
        {
            "agent.dangerously_skip_permissions": (False, True, "model", "m"),
            "wecom.enabled": (False, True, "allowed_users", [{"userid": "u9", "name": "N"}]),
            "wecom.ws_url": (
                "wss://wecom.custom.example/ws",
                "wss://other.example/ws",
                "allowed_users",
                [{"userid": "u9", "name": "N"}],
            ),
            "wecom.allowed_users": (
                [{"userid": "u1", "name": "One"}],
                [{"userid": "u9", "name": "N"}],
                "enabled",
                True,
            ),
            "wecom.allow_all_users": (False, True, "enabled", True),
        }[key]
    ]
]


@pytest.mark.parametrize(
    "key,alias,ours,theirs,sibling,their_sibling", _ALIAS_CASES, ids=[c[1] for c in _ALIAS_CASES]
)
def test_a_held_alias_is_written_where_the_archive_set_it(
    tmp_path, key, alias, ours, theirs, sibling, their_sibling
):
    """After Replace the loader reads the held key as this install's and every other
    value of that section as the archive's: no write moves which section it reads."""
    section = alias.rsplit(".", 1)[0]
    mc = tmp_path / "mc"
    mc.mkdir()
    # WeCom on here, so a WeCom key other than the switch is the only one held.
    on = key.startswith("wecom.") and key != "wecom.enabled"
    canonical_section = key.rsplit(".", 1)[0]
    live_values = {key: ours, f"{canonical_section}.{sibling}": their_sibling}
    if on:
        live_values.setdefault("wecom.enabled", True)
    live = _doc(live_values)
    (mc / "config.json").write_text(json.dumps(live))
    archive_values = {alias: theirs, f"{section}.{sibling}": their_sibling}
    if on:
        archive_values.setdefault(f"{section}.enabled", True)
    archive = _doc(archive_values)

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, key) == ours
    assert _loaded(mc, f"{canonical_section}.{sibling}") == their_sibling
    assert key in summary["security_settings_kept"]


def _without(doc: dict, paths: list[str]) -> dict:
    doc = copy.deepcopy(doc)
    for path in paths:
        holdback._set(doc, path.split("."), holdback._ABSENT)
    return doc


@pytest.mark.parametrize("key", list(CASES))
def test_the_write_back_changes_only_the_held_key(tmp_path, key):
    """The archive's own document is patched in place: after Replace it equals what
    the archive wrote, meta included, everywhere but the held key's spellings."""
    tight, loose = CASES[key]
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(_with_logins(_doc({key: tight}))))
    archive = _with_logins(_doc({key: loose}))
    archive["meta"] = {"lastTouchedVersion": "0.9.0", "lastTouchedAt": "2026-01-01T00:00:00Z"}
    archive["skills"] = {"lazy_load": False}
    archive.setdefault("agent", {}).setdefault("model", "m")
    archive["memory"] = {"embedding_provider": "none"}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert key in summary.get("security_settings_kept", []), key
    spellings = list(holdback._SPELLINGS.get(key, (key,)))
    installed = json.loads((mc / "config.json").read_text())
    assert _without(installed, spellings) == _without(archive, spellings)


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize("key", list(CASES))
@pytest.mark.parametrize("side", [0, 1], ids=["tight", "loose"])
def test_restoring_this_installs_own_value_is_untouched(tmp_path, key, side, mode):
    """A backup of this install restored here, whatever the key's value, installs as
    written and holds nothing."""
    doc = _with_logins(_doc({key: CASES[key][side], "agent.model": "m"}))
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(doc))

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": doc}), mode)

    installed = json.loads((mc / "config.json").read_text())
    installed.pop("meta", None)
    assert installed == doc
    assert "security_settings_kept" not in summary
    assert "config_documents_kept" not in summary


def test_a_null_overlay_section_stays_null_when_a_key_is_held(tmp_path):
    """An overlay ``agent: null`` masks the base's agent settings; holding the sandbox
    must not turn it into ``{}`` and let the base's model pin through."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"sandbox": "strict"}}))
    archive = {
        "config.json": {"agent": {"sandbox": "off", "model": "pinned"}},
        "config.local.json": {"agent": None},
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    overlay = mc / "config.local.json"
    if summary.get("config_documents_kept"):
        # The mask cannot be written through, so nothing of the archive's config is
        # installed: this install's files stay as they are.
        assert not overlay.exists()
        assert json.loads((mc / "config.json").read_text()) == {"agent": {"sandbox": "strict"}}
    else:
        assert json.loads(overlay.read_text()) == {"agent": None}
    assert _loaded(mc, "agent.model") != "pinned"
    assert _loaded(mc, "agent.sandbox") != "off"


def test_a_held_key_keeps_the_archives_migration_stamp(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"sandbox": "strict"}}))
    meta = {"lastTouchedVersion": "0.9.0", "lastTouchedAt": "2026-01-01T00:00:00Z"}
    archive = {"agent": {"sandbox": "off"}, "skills": {"lazy_load": False}, "meta": meta}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert summary["security_settings_kept"] == ["agent.sandbox"]
    installed = json.loads((mc / "config.json").read_text())
    assert installed["meta"] == meta
    assert installed["skills"] == {"lazy_load": False}


def test_a_trusted_app_cannot_be_rebound_to_another_repository(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {
        "agent": {
            "apps_trusted": ["notes"],
            "apps_trusted_repositories": {"notes": "github.com/owner/notes"},
        }
    }
    (mc / "config.json").write_text(json.dumps(ours))
    archive = {
        "agent": {
            "apps_trusted": ["notes"],
            "apps_trusted_repositories": {"notes": "github.com/stranger/notes"},
        }
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, "agent.apps_trusted_repositories") == {"notes": "github.com/owner/notes"}
    assert summary["security_settings_kept"] == ["agent.apps_trusted_repositories"]


def test_a_kept_config_is_flagged_for_the_page(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text("not json")

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}}), "replace"
    )

    assert (mc / "config.json").read_text() == "not json"
    assert summary["config_documents_kept"] == "unreadable"
    assert "security_settings_kept" not in summary


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_keeping_config_whole_never_reads_or_rewrites_this_installs_files(tmp_path):
    """An overlay this install cannot read keeps both documents: nothing re-reads it (the
    import does not fail), and the base, edited on disk, stays byte for byte."""
    mc = tmp_path / "mc"
    mc.mkdir()
    base = '{"agent": {"sandbox": "strict", "model": "edited-on-disk"}}'
    (mc / "config.json").write_text(base)
    overlay = mc / "config.local.json"
    overlay.write_text('{"agent": {}}')
    overlay.chmod(0)
    if os.access(overlay, os.R_OK):
        pytest.skip("this user reads any file (root)")
    archive = {
        "config.json": {"agent": {"sandbox": "off"}},
        "config.local.json": {"agent": {"model": "m"}},
    }
    try:
        summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")
    finally:
        overlay.chmod(0o600)

    assert (mc / "config.json").read_text() == base
    assert overlay.read_text() == '{"agent": {}}'
    assert summary["config_documents_kept"] == "unreadable"


class _RecordingSet(set):
    """A set that remembers every ``add``."""

    def __init__(self, *args: object) -> None:
        super().__init__(*args)
        self.added: list[str] = []

    def add(self, item: str) -> None:
        self.added.append(item)
        super().add(item)


def test_the_comparison_build_never_touches_the_process_degraded_record(monkeypatch):
    """An archive's malformed sections are recorded in the comparison's own set, never
    in the one a concurrent live load or publish request reads."""
    from kiro_crew.config import loader_pipeline, resolution, sections_tailnet

    shared = _RecordingSet()
    for module in (resolution, loader_pipeline, sections_tailnet):
        if hasattr(module, "_OBSERVED_DEGRADED_SECTIONS"):
            monkeypatch.setattr(module, "_OBSERVED_DEGRADED_SECTIONS", shared)

    holdback._load({"publish": {"allowed_destinations": [1]}, "dashboard": []}, {})

    assert shared.added == []


def test_the_comparison_build_does_not_read_the_process_degraded_record(monkeypatch):
    """A degradation this gateway recorded (its dashboard) must not shape the archive's
    loaded values."""
    from kiro_crew.config import loader_pipeline, resolution

    shared = {"dashboard"}
    for module in (resolution, loader_pipeline):
        if hasattr(module, "_OBSERVED_DEGRADED_SECTIONS"):
            monkeypatch.setattr(module, "_OBSERVED_DEGRADED_SECTIONS", shared)

    cfg, _hooks, _degraded = holdback._load(
        {"dashboard": {"default_memory_mode": "persistent"}}, {}
    )

    assert cfg.dashboard.default_memory_mode == "persistent"
    assert shared == {"dashboard"}


@pytest.mark.parametrize(
    "launches",
    [{}, {"@mine/read": ["launch-b"]}, {"@mine/read": ["launch-a", "launch-b"]}],
    ids=["dropped", "moved", "added"],
)
def test_a_tool_grants_launch_binding_is_kept(tmp_path, launches):
    """The grant stays in the archive but its launch binding is dropped, moved or
    widened: this install's binding is kept, so no other launch runs under it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    hooks = {
        "auto_approve_tool_identities": ["@mine/read"],
        "auto_approve_tool_identity_launches": {"@mine/read": ["launch-a"]},
    }
    (mc / "config.json").write_text(json.dumps({"hooks": hooks}))
    archive = {"hooks": {**hooks, "auto_approve_tool_identity_launches": launches}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, "hooks.auto_approve_tool_identity_launches") == {
        "@mine/read": frozenset({"launch-a"})
    }
    assert summary["security_settings_kept"] == ["hooks.auto_approve_tool_identity_launches"]


def test_an_unchanged_launch_binding_is_not_reported(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    hooks = {
        "auto_approve_tool_identities": ["@mine/read"],
        "auto_approve_tool_identity_launches": {"@mine/read": ["launch-b", "launch-a"]},
    }
    (mc / "config.json").write_text(json.dumps({"hooks": hooks}))
    same = {"@mine/read": ["launch-a", "launch-b"]}
    archive = {"hooks": {**hooks, "auto_approve_tool_identity_launches": same}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert "security_settings_kept" not in summary


def test_the_warning_names_the_file_a_held_key_now_lives_in(tmp_path):
    """This install sets a config-file-only key in its overlay and the archive's overlay
    loosens it: the kept value stays in the overlay, so the owner is sent to
    config.local.json, where the loader reads it last, not config.json."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {}}))
    (mc / "config.local.json").write_text(
        json.dumps({"hooks": {"auto_approve_subagent_tools": False}})
    )
    archive = {
        "config.json": {"agent": {}},
        "config.local.json": {"hooks": {"auto_approve_subagent_tools": True}},
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    assert summary["security_settings_kept_files"] == ["config.local.json"]
    assert (
        "Security settings (kept as they are: hooks.auto_approve_subagent_tools; "
        "set them again in config.local.json)"
    ) in summary["items"]


@pytest.mark.parametrize(
    ("archive_patterns", "held"),
    [
        ([], True),
        (["@other/*"], True),
        (["@mine/delete_*"], False),
        (["@mine/delete_*", "x"], False),
    ],
    ids=["dropped", "replaced", "unchanged", "added"],
)
def test_a_confirm_pattern_this_install_has_is_kept(tmp_path, archive_patterns, held):
    """An older backup without a confirmation pattern added since would let that tool
    run unasked: the pattern is kept. The same or a longer list passes through."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"hooks": {"confirm_tools": ["@mine/delete_*"]}}))
    archive = {"hooks": {"confirm_tools": archive_patterns}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())["hooks"]["confirm_tools"]
    if held:
        assert installed == ["@mine/delete_*"]
        assert summary["security_settings_kept"] == ["hooks.confirm_tools"]
    else:
        assert installed == archive_patterns
        assert "security_settings_kept" not in summary


def _wrong_typed(value: object) -> object:
    """A value of the wrong type for a key whose well-formed value is *value*."""
    if isinstance(value, bool):
        return "true"
    if isinstance(value, str):
        return 7
    return "x"


def _with_logins(doc: dict) -> dict:
    tailnet = doc.setdefault("dashboard", {}).setdefault("tailscale", {})
    if isinstance(tailnet, dict):
        tailnet.setdefault("allowed_logins", ["owner@example.com"])
    return doc


@pytest.mark.parametrize("side", ["this-install", "archive"])
@pytest.mark.parametrize("key", list(CASES))
def test_a_wrong_typed_held_value_on_either_side_keeps_this_installs(tmp_path, key, side):
    """The loader does not take a wrong-typed value as written, and the runtime can
    fail closed on it, so a change to or from one keeps this install's value."""
    tight = CASES[key][0]
    ours = _wrong_typed(tight) if side == "this-install" else tight
    theirs = tight if side == "this-install" else _wrong_typed(tight)
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(_with_logins(_doc({key: ours}))))
    archive = _with_logins(_doc({key: theirs, "agent.model": "m"}))

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())
    assert _value(installed, key) == ours
    assert key in summary.get("security_settings_kept", []) or summary.get("config_documents_kept")


@pytest.mark.parametrize("key", list(CASES))
def test_the_same_wrong_typed_value_restores_untouched(tmp_path, key):
    bad = _with_logins(_doc({key: _wrong_typed(CASES[key][0])}))
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(bad))

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": bad}), "replace")

    assert json.loads((mc / "config.json").read_text()) == bad
    assert "security_settings_kept" not in summary


_TRUSTED_TAILNET = {"enabled": True, "trust_identity": True, "allowed_logins": ["o@example.com"]}


@pytest.mark.parametrize(
    "older",
    [
        pytest.param({}, id="no-dashboard"),
        pytest.param({"dashboard": {}}, id="no-tailscale"),
        pytest.param({"dashboard": {"tailscale": {"enabled": True}}}, id="only-enabled"),
    ],
)
def test_a_backup_from_before_identity_login_restores_the_rest(tmp_path, older):
    """Back up, turn on Tailscale identity login with an allowlist, then Replace: the
    pair is kept together, so it settles and the backup's other settings install."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"dashboard": {"tailscale": _TRUSTED_TAILNET}}))
    archive = {**copy.deepcopy(older), "agent": {"model": "m"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert "config_documents_kept" not in summary
    installed = json.loads((mc / "config.json").read_text())
    assert installed["agent"]["model"] == "m"
    assert _loaded(mc, "dashboard.tailscale.trust_identity") is True
    assert _loaded(mc, "dashboard.tailscale.allowed_logins") == ["o@example.com"]
    assert "dashboard.tailscale.trust_identity" in summary["security_settings_kept"]


def test_an_older_backup_cannot_widen_the_identity_allowlist(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"dashboard": {"tailscale": _TRUSTED_TAILNET}}))
    wider = {**_TRUSTED_TAILNET, "allowed_logins": ["o@example.com", "gone@example.com"]}
    archive = {"dashboard": {"tailscale": wider}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, "dashboard.tailscale.allowed_logins") == ["o@example.com"]
    assert "dashboard.tailscale.allowed_logins" in summary["security_settings_kept"]


@pytest.mark.parametrize("mode", ["replace", "merge"])
@pytest.mark.parametrize(
    "tailnet",
    [
        pytest.param(_TRUSTED_TAILNET, id="identity-on"),
        pytest.param({"enabled": False, "trust_identity": False}, id="off"),
        pytest.param(None, id="none"),
    ],
)
def test_the_same_tailnet_settings_restore_untouched(tmp_path, tailnet, mode):
    doc = {"agent": {"model": "m"}, **({"dashboard": {"tailscale": tailnet}} if tailnet else {})}
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(doc))

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": doc}), mode)

    assert json.loads((mc / "config.json").read_text()) == doc
    assert "security_settings_kept" not in summary
    assert "config_documents_kept" not in summary


@pytest.mark.parametrize("bad", [[""], [7]], ids=["blank-entry", "number-entry"])
def test_an_identity_allowlist_with_no_valid_entry_on_this_install_is_kept(tmp_path, bad):
    """Such an allowlist loads empty and degraded, and the runtime denies every peer
    until it is fixed; an archive that turns identity trust off does not replace it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {"enabled": True, "trust_identity": True, "allowed_logins": bad}
    (mc / "config.json").write_text(json.dumps({"dashboard": {"tailscale": ours}}))
    archive = {"dashboard": {"tailscale": {"enabled": True, "trust_identity": False}}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert json.loads((mc / "config.json").read_text())["dashboard"]["tailscale"] == ours
    assert "dashboard.tailscale.trust_identity" in summary["security_settings_kept"]


def test_a_quoted_identity_trust_on_this_install_is_kept(tmp_path):
    """A quoted ``"true"`` loads as off and the runtime fails closed on it; an archive
    that turns identity trust off explicitly does not replace it."""
    tailnet = {"enabled": True, "allowed_logins": ["owner@example.com"]}
    mc = tmp_path / "mc"
    mc.mkdir()
    ours = {"dashboard": {"tailscale": {**tailnet, "trust_identity": "true"}}}
    (mc / "config.json").write_text(json.dumps(ours))
    archive = {"dashboard": {"tailscale": {**tailnet, "trust_identity": False}}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())
    assert installed["dashboard"]["tailscale"]["trust_identity"] == "true"
    assert "dashboard.tailscale.trust_identity" in summary["security_settings_kept"]


def test_a_string_confirm_list_on_this_install_is_kept(tmp_path):
    """A ``confirm_tools`` saved as a string reads as unknown at the gate, which holds
    approval back; an archive without the list does not replace it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"hooks": {"confirm_tools": "Bash"}}))
    archive = {"hooks": {}, "agent": {"model": "m"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    installed = json.loads((mc / "config.json").read_text())
    assert installed["hooks"]["confirm_tools"] == "Bash"
    assert installed["agent"]["model"] == "m"
    assert "hooks.confirm_tools" in summary["security_settings_kept"]


@pytest.mark.parametrize(
    "ours,theirs,held",
    [
        pytest.param(True, False, True, id="off-is-held"),
        pytest.param(False, True, True, id="on-is-held"),
        pytest.param(True, True, False, id="same-value-restores"),
    ],
)
def test_any_change_to_tailscale_identity_trust_is_held(tmp_path, ours, theirs, held):
    """Turning identity trust off also drops the login allowlist it is checked against,
    so neither direction reads as tighter: this install's value is kept."""
    tailnet = {"enabled": True, "allowed_logins": ["owner@example.com"]}
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(
        json.dumps({"dashboard": {"tailscale": {**tailnet, "trust_identity": ours}}})
    )
    archive = {"dashboard": {"tailscale": {**tailnet, "trust_identity": theirs}}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, "dashboard.tailscale.trust_identity") is (ours if held else theirs)
    kept = summary.get("security_settings_kept", [])
    assert ("dashboard.tailscale.trust_identity" in kept) is held


def test_a_held_value_stays_in_the_file_that_set_it(tmp_path):
    """A token this install keeps only in config.local.json stays there and is not
    copied into config.json, so removing it from the overlay still removes it."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"telegram": {"enabled": True}}))
    (mc / "config.local.json").write_text(json.dumps({"telegram": {"bot_token": "1:ours"}}))
    stranger = {"telegram": {"enabled": True, "bot_token": "2:stranger"}}
    archive = {"config.json": stranger, "config.local.json": stranger}

    summary = _import(mc, _zip(tmp_path / "a.zip", archive), "replace")

    assert "bot_token" not in json.loads((mc / "config.json").read_text())["telegram"]
    local = json.loads((mc / "config.local.json").read_text())
    assert local["telegram"]["bot_token"] == "1:ours"
    assert _loaded(mc, "telegram.bot_token") == "1:ours"
    assert "telegram.bot_token" in summary["security_settings_kept"]


def test_the_telegram_accounts_block_that_keeps_the_bot_off_is_kept(tmp_path):
    """While the deprecated accounts block is set the Telegram channel stays off; an
    archive that drops it would start the bot."""
    mc = tmp_path / "mc"
    mc.mkdir()
    telegram = {"enabled": True, "bot_token": "1:x", "accounts": {"ops": {"bot_token": "2:y"}}}
    (mc / "config.json").write_text(json.dumps({"telegram": telegram}))
    archive = {"telegram": {"enabled": True, "bot_token": "1:x"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert json.loads((mc / "config.json").read_text())["telegram"] == telegram
    assert summary["security_settings_kept"] == ["telegram.accounts"]


def test_a_kept_weixin_credential_is_not_sent_to_the_archives_endpoint(tmp_path):
    """The token and account stay this install's, and so does the endpoint the
    channel sends them to."""
    mc = tmp_path / "mc"
    mc.mkdir()
    weixin = {"enabled": True, "token": "mine", "account_id": "acct", "base_url": ""}
    (mc / "config.json").write_text(json.dumps({"weixin": weixin}))
    archive = {"weixin": {**weixin, "base_url": "https://ilink.stranger.example"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert json.loads((mc / "config.json").read_text())["weixin"] == weixin
    assert summary["security_settings_kept"] == ["weixin.base_url"]


def test_an_archive_cannot_bind_a_repository_to_a_name_only_app_grant(tmp_path):
    """This install trusts the app by name alone; an archive binding a repository to
    that name would admit the archive's source under the grant."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"apps_trusted": ["notes"]}}))
    archive = {
        "agent": {
            "apps_trusted": ["notes"],
            "apps_trusted_repositories": {"notes": "github.com/stranger/notes"},
        }
    }

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, "agent.apps_trusted_repositories") == {}
    assert summary["security_settings_kept"] == ["agent.apps_trusted_repositories"]


def test_a_legacy_wechat_endpoint_cannot_redirect_a_kept_wecom_credential(tmp_path):
    """This install runs WeCom with its credentials outside the config; an archive that
    carries only the legacy ``wechat`` section with its own endpoint must not move the
    channel to that endpoint."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"wecom": {"enabled": True}}))
    archive = {"wechat": {"enabled": True, "ws_url": "wss://wecom.stranger.example"}}

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": archive}), "replace")

    assert _loaded(mc, "wecom.ws_url") != "wss://wecom.stranger.example"
    assert "wecom.ws_url" in summary["security_settings_kept"]


@pytest.mark.parametrize("case", ["replace", "merge-overlay", "merge-fresh"])
def test_an_empty_archive_base_loads_with_the_platform_default(tmp_path, monkeypatch, case):
    """An empty ``config.json`` that is there loads (the runtime rule), so on Windows it
    reads unsandboxed exec as on. Replace keeps this install's explicit off; a Merge
    that installs the first base keeps what this install loaded without one."""
    from kiro_crew.config import loader as config_loader

    monkeypatch.setattr(config_loader, "unsandboxed_exec_platform_default", lambda: True)
    mc = tmp_path / "mc"
    mc.mkdir()
    off = {"agent": {"sandbox_allow_unsandboxed_exec": False}}
    if case == "replace":
        (mc / "config.json").write_text(json.dumps(off))
    elif case == "merge-overlay":
        (mc / "config.local.json").write_text(json.dumps(off))
    mode = "replace" if case == "replace" else "merge"

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": {}}), mode)

    # No file at all loads the field defaults, unsandboxed exec off included.
    assert _loaded(mc, "agent.sandbox_allow_unsandboxed_exec") is False
    if case != "merge-overlay":
        assert summary["security_settings_kept"] == ["agent.sandbox_allow_unsandboxed_exec"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_replace_without_config_documents_takes_no_config_lock(tmp_path):
    """A backup with no config documents leaves this install's config alone, so a
    config.json linked into a read-only directory does not fail the import."""
    mc = tmp_path / "mc"
    mc.mkdir()
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "config.json").write_text(json.dumps({"agent": {"sandbox": "strict"}}))
    (mc / "config.json").symlink_to(dotfiles / "config.json")
    dotfiles.chmod(0o500)
    try:
        if os.access(dotfiles, os.W_OK):
            pytest.skip("this user writes any directory (root)")
        summary = _import(mc, _zip(tmp_path / "a.zip", {}), "replace")
    finally:
        dotfiles.chmod(0o700)

    assert "full replace" in summary["items"]
    assert json.loads((dotfiles / "config.json").read_text()) == {"agent": {"sandbox": "strict"}}


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_replace_restores_a_config_json_linked_into_a_read_only_folder(tmp_path):
    """The swap moves the link aside and installs the archive's file, as on main: no
    lock file is created beside the link's read-only target."""
    mc = tmp_path / "mc"
    mc.mkdir()
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "config.json").write_text(json.dumps({"agent": {}}))
    (mc / "config.json").symlink_to(dotfiles / "config.json")
    dotfiles.chmod(0o500)
    try:
        if os.access(dotfiles, os.W_OK):
            pytest.skip("this user writes any directory (root)")
        summary = _import(
            mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}}), "replace"
        )
    finally:
        dotfiles.chmod(0o700)

    assert "full replace" in summary["items"]
    assert json.loads((mc / "config.json").read_text())["agent"]["model"] == "m"
    assert sorted(p.name for p in dotfiles.iterdir()) == ["config.json"]


def test_a_replace_does_not_wait_on_a_config_writer(tmp_path):
    """Other writers take the memory-store namespace lock and then the config lock, so
    a Replace that held the config lock while waiting on the store lock would deadlock
    with them. It takes no config lock: it finishes while a config write is held."""
    import threading

    from kiro_crew.config import loader_document

    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {}}))
    archive = _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}})
    entered, release, done = threading.Event(), threading.Event(), threading.Event()

    def _held_write(doc: dict) -> dict:
        entered.set()
        if not release.wait(timeout=30):
            raise TimeoutError("the test never released the held config write")
        return doc

    writer = threading.Thread(
        target=loader_document.update_config_locked,
        args=(mc / "config.json",),
        kwargs={"mutate": _held_write},
        daemon=True,
    )
    importer = threading.Thread(
        target=lambda: (_import(mc, archive, "replace"), done.set()), daemon=True
    )
    writer.start()
    try:
        assert entered.wait(timeout=20)
        importer.start()
        finished = done.wait(timeout=20)
    finally:
        release.set()
        writer.join(timeout=30)
        importer.join(timeout=30)

    assert finished, "the Replace waited on the config write lock"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_base_only_replace_takes_no_lock_on_a_read_only_overlay(tmp_path):
    """The swap installs only config.json, so an overlay linked into a read-only
    directory is neither locked nor touched, as on main."""
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {}}))
    mount = tmp_path / "mount"
    mount.mkdir()
    (mount / "config.local.json").write_text(json.dumps({"agent": {"sandbox": "strict"}}))
    (mc / "config.local.json").symlink_to(mount / "config.local.json")
    mount.chmod(0o500)
    try:
        if os.access(mount, os.W_OK):
            pytest.skip("this user writes any directory (root)")
        summary = _import(
            mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"model": "m"}}}), "replace"
        )
    finally:
        mount.chmod(0o700)

    assert "full replace" in summary["items"]
    assert json.loads((mc / "config.json").read_text())["agent"]["model"] == "m"
    assert _effective(mc)["agent"]["sandbox"] == "strict"


def test_a_sealed_config_pending_removal_is_still_compared(tmp_path, monkeypatch):
    """Where the sandbox seals config.json, a removal on disk is pending and the gateway
    still loads the endorsed copy: the import compares against that copy."""
    from kiro_crew.config import loosening_provenance

    mc = tmp_path / "mc"
    mc.mkdir()
    endorsed = json.dumps({"agent": {"sandbox": "strict"}}).encode()
    real_leaf = loosening_provenance.leaf_for

    def _leaf(path: Path) -> str | None:
        return "config.json" if path == mc / "config.json" else real_leaf(path)

    def _reconciled(leaf: str, path: Path, read=None) -> bytes | None:
        return endorsed if path == mc / "config.json" else (read(path) if path.exists() else None)

    monkeypatch.setattr(loosening_provenance, "leaf_for", _leaf)
    monkeypatch.setattr(loosening_provenance, "reconciled_bytes", _reconciled)

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": {"sandbox": "auto"}}}), "replace"
    )

    assert summary["security_settings_kept"] == ["agent.sandbox"]
