"""Backup import: how the security hold writes this install's values back.

Split from ``test_portability_import_security_keys``, whose cases and helpers these
use: the write-back changes only the held key's leaf, in the section and file the
archive already uses, and a backup of this install restored here installs as written.
"""

from __future__ import annotations

import copy
import json

import pytest
from test_portability_import_security_keys import (
    CASES,
    _doc,
    _import,
    _loaded,
    _non_windows_unsandboxed_exec_default,
    _with_logins,
    _zip,
)

from kiro_crew import archive_security_holdback as holdback

# The parent module's autouse fixture, applied here too.
_unsandboxed_exec_default = _non_windows_unsandboxed_exec_default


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
    if key not in holdback._TAILNET_IDENTITY + holdback._READONLY_SCOPE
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


_WSL_RO = {
    "sandbox_readonly_paths": ["/mnt/c"],
    "sandbox_readonly_exceptions": ["/mnt/c/Users/o/Documents"],
}


@pytest.mark.parametrize("mode", ["replace", "merge"])
def test_a_wsl_backup_on_a_new_machine_keeps_paths_and_holes_together(tmp_path, mode):
    """A read-only path and its writable hole are one fence: never one without the
    other. On a new machine both stay this install's, so Documents is not left
    read-only under an imported /mnt/c."""
    mc = tmp_path / "mc"
    mc.mkdir()

    summary = _import(mc, _zip(tmp_path / "a.zip", {"config.json": {"agent": dict(_WSL_RO)}}), mode)

    paths = _loaded(mc, "agent.sandbox_readonly_paths")
    holes = _loaded(mc, "agent.sandbox_readonly_exceptions")
    # This install has neither, so it keeps neither: never /mnt/c without its hole.
    assert (paths, holes) == ([], [])
    assert "agent.sandbox_readonly_paths" in summary["security_settings_kept"]
    assert "agent.sandbox_readonly_exceptions" in summary["security_settings_kept"]


#: Keys held as one pair, with this install's value and another for each member.
_PAIRS = {
    holdback._READONLY_SCOPE: ((["/srv"], ["/srv", "/opt"]), (["/srv/w"], ["/srv/w", "/srv/x"])),
    holdback._TAILNET_IDENTITY: (
        (True, False),
        (["o@example.com"], ["o@example.com", "x@example.com"]),
    ),
}


@pytest.mark.parametrize("which", [0, 1], ids=["first-changed", "second-changed"])
@pytest.mark.parametrize("pair", list(_PAIRS), ids=[p[0] for p in _PAIRS])
def test_a_change_to_one_of_a_pair_keeps_both(tmp_path, pair, which):
    """Neither member of a pair is judged or written back alone: a change to either
    keeps this install's values for both."""
    values = _PAIRS[pair]
    ours = {key: values[i][0] for i, key in enumerate(pair)}
    theirs = {key: values[i][1 if i == which else 0] for i, key in enumerate(pair)}
    on = {"dashboard.tailscale.enabled": True}
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps(_doc({**ours, **on})))

    summary = _import(
        mc, _zip(tmp_path / "a.zip", {"config.json": _doc({**theirs, **on})}), "replace"
    )

    for key in pair:
        assert _loaded(mc, key) == ours[key], key
    assert set(pair) & set(summary["security_settings_kept"])


def test_a_whatsapp_dm_policy_tightened_from_self_imports(tmp_path):
    mc = tmp_path / "mc"
    mc.mkdir()
    (mc / "config.json").write_text(json.dumps({"whatsapp": {"dm_policy": "self"}}))

    summary = _import(
        mc,
        _zip(tmp_path / "a.zip", {"config.json": {"whatsapp": {"dm_policy": "disabled"}}}),
        "replace",
    )

    assert _loaded(mc, "whatsapp.dm_policy") == "disabled"
    assert "whatsapp.dm_policy" not in summary.get("security_settings_kept", [])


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
