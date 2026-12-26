"""The Teams and WhatsApp settings saves for a key ``config.local.json`` sets.

``config.local.json`` deep-merges over ``config.json``, so a save that writes the
base file for a key the overlay sets to another value changes nothing in force.
Both saves answer the Settings save's ``409 config_overlay_owned`` for it and
write nothing; a save of the overlay's own value, of a key the overlay does not
set, or with no usable overlay saves as before. Under an overlay
``whatsapp.session_folder`` a WhatsApp save makes the folder the overlay names,
the one new conversations file into.

Requests run over aiohttp's ``TestServer`` against the real handlers; the folder
store is the real channel-folder code over a small in-memory store.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.loader import KiroCrewConfig, config_dir, config_local_path, config_path
from kiro_crew.dashboard import channel_folders
from kiro_crew.dashboard.handlers import messaging, whatsapp_setup


class _FolderState:
    """The gateway state's folder-store surface, plus what the WhatsApp save reads."""

    channel_transports: dict = {}
    whatsapp_connected = False

    def __init__(self) -> None:
        self.folders: list[dict] = []

    async def mutate_folders(self, fn: Any) -> Any:
        return fn(self.folders)[1]

    async def read_folders(self, fn: Any) -> Any:
        return fn(self.folders)

    def push_slots_update(self) -> None:
        pass


def _write(section: str, base: dict, overlay: Any = None) -> None:
    """*base* and *overlay* as the *section* of each file; raw bytes are written as is."""
    config_dir().mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps({section: base}), encoding="utf-8")
    if isinstance(overlay, bytes):
        config_local_path().write_bytes(overlay)
    elif overlay is not None:
        config_local_path().write_text(json.dumps({section: overlay}), encoding="utf-8")


async def _put(section: str, body: dict, state: _FolderState) -> tuple[int, dict]:
    app = web.Application()
    app["state"] = state
    app.router.add_put("/api/teams/config", messaging.api_teams_config_save)
    whatsapp_setup.setup_whatsapp_routes(app)
    async with TestClient(TestServer(app)) as client:
        resp = await client.put(f"/api/{section}/config", json=body)
        return resp.status, await resp.json()


def _table(rows: dict[str, tuple]) -> dict[str, Any]:
    return {"argvalues": list(rows.values()), "ids": list(rows)}


# Key names, short so each row fits one line.
E, F, H, S = "enabled", "session_folder", "hard_threshold_pct", "soft_threshold_pct"
_FAMILY = [{"jid": "120363000000000002@g.us", "name": "Family", "mode": "mention"}]
_PAIR = {S: 80, H: 95}

# id: (section, base, overlay, body, pinned key)
_REFUSED = {
    "teams-hard": ("teams", _PAIR, {H: 60}, {**_PAIR, S: 90}, H),
    "teams-soft": ("teams", {}, {S: 40}, {S: 70}, S),
    "teams-enabled-base-off": ("teams", {}, {E: False}, {E: True}, E),
    "teams-enabled-base-on": ("teams", {E: True}, {E: False}, {E: True}, E),
    "teams-session-folder": ("teams", {}, {F: "Work"}, {F: "Teams"}, F),
    "whatsapp-enabled": ("whatsapp", {E: True}, {E: True}, {E: False}, E),
    "whatsapp-session-folder": ("whatsapp", {F: "WhatsApp"}, {F: "Family chats"}, {F: "Work"}, F),
    "whatsapp-groups": ("whatsapp", {}, {"groups": _FAMILY}, {"groups": []}, "groups"),
    # The load drops a quoted boolean, so False is in force, not "true".
    "teams-enabled-the-overlay-quotes": ("teams", {}, {E: "true"}, {E: True}, E),
    "whatsapp-enabled-the-overlay-sets-as-1": ("whatsapp", {}, {E: 1}, {E: True}, E),
    "whatsapp-pinned-beside-unpinned": ("whatsapp", {}, {E: True}, {E: False, F: "Work"}, E),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("section, base, overlay, body, pinned", **_table(_REFUSED))
async def test_a_change_to_a_key_the_overlay_sets_is_refused_and_nothing_is_written(
    section: str, base: dict, overlay: dict, body: dict, pinned: str
) -> None:
    _write(section, base, overlay)
    raw_before = config_path().read_bytes()
    state = _FolderState()

    status, answer = await _put(section, body, state)

    # Not a 200 "Saved" that the next load undoes.
    assert status == 409, (status, answer)
    assert answer["code"] == "config_overlay_owned" and answer["overlay_override"] is True
    assert answer["error"].startswith(f"{section}.{pinned} is set in config.local.json")
    assert config_path().read_bytes() == raw_before
    assert state.folders == []


# id: (section, base, overlay, body, what loads after the save)
_KEPT = {
    "teams-echo-of-the-pinned-value": ("teams", {H: 70}, {H: 99}, {S: 85, H: 99}, {S: 85, H: 99}),
    # The loader pulls the overlay's soft 90 down to its hard 85: the panel echoes 85.
    "teams-echo-soft-clamped": ("teams", {}, {S: 90, H: 85}, {S: 85, H: 85}, {S: 85, H: 85}),
    "teams-unpinned-key-beside-a-pinned-one": ("teams", {}, {F: "Work"}, {E: True}, {E: True}),
    "teams-no-overlay": ("teams", {}, None, {E: True, S: 70, F: "T"}, {E: True, S: 70, F: "T"}),
    "whatsapp-folder-commit-of-pinned": ("whatsapp", {}, {F: "Fam"}, {F: "Fam"}, {F: "Fam"}),
    "whatsapp-no-overlay": ("whatsapp", {}, None, {E: False, "groups": _FAMILY}, {E: False}),
    "teams-echo-of-quoted-enabled": ("teams", {E: True}, {E: "false"}, {E: False}, {E: False}),
    "whatsapp-groups-raw-echo": ("whatsapp", {}, {"groups": _FAMILY}, {"groups": _FAMILY}, {}),
    # Access settings are not checked: saved as before, and the overlay still wins.
    "whatsapp-dm-policy": (
        "whatsapp",
        {},
        {"dm_policy": "self"},
        {"dm_policy": "allowlist"},
        {"dm_policy": "self"},
    ),
    "whatsapp-allowed-wa-ids": (
        "whatsapp",
        {},
        {"allowed_wa_ids": ["447700900111"]},
        {"allowed_wa_ids": ["447700900222"]},
        {"allowed_wa_ids": ["447700900111"]},
    ),
    # An overlay that cannot be read as an object pins nothing, as the loader drops it.
    "overlay-not-utf-8": ("whatsapp", {E: True}, b"\xff\xfe", {E: False}, {E: False}),
    "overlay-malformed-json": ("teams", {}, b'{"teams": {"enabled": false', {E: True}, {E: True}),
    "overlay-nested-too-deep": (
        "whatsapp",
        {F: "WhatsApp"},
        b'{"x": ' + b"[" * 20000 + b"]" * 20000 + b"}",
        {E: True, "dm_policy": "allowlist"},
        None,
    ),
    "overlay-not-an-object": ("whatsapp", {E: True}, b"[]", {E: False}, {E: False}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("section, base, overlay, body, loads", **_table(_KEPT))
async def test_a_save_main_takes_is_still_taken(
    section: str, base: dict, overlay: Any, body: dict, loads: dict | None
) -> None:
    _write(section, base, overlay)

    status, answer = await _put(section, body, _FolderState())

    assert status == 200 and answer["ok"] is True, answer
    stored = json.loads(config_path().read_text(encoding="utf-8"))[section]
    assert {key: stored[key] for key in body} == body
    if loads is not None:  # None: an overlay the load cannot read
        loaded = getattr(KiroCrewConfig.load(), section)
        assert {key: getattr(loaded, key) for key in loads} == loads


@pytest.mark.asyncio
async def test_a_whatsapp_echo_of_the_groups_the_get_shows_is_taken() -> None:
    _write("whatsapp", {}, {"groups": _FAMILY})
    shown = KiroCrewConfig.load().whatsapp.groups
    assert shown != _FAMILY  # the loader gives each group its defaults

    status, answer = await _put("whatsapp", {"groups": shown}, _FolderState())

    assert status == 200 and answer["ok"] is True, answer


# id: (base folder, overlay, body, folders after the save)
_FOLDERS = {
    "pinned-base-names-another-enable": ("WhatsApp", "Fam", {"enabled": True}, ["Fam"]),
    "pinned-base-names-none-enable": (None, "Fam", {"enabled": True}, ["Fam"]),
    "pinned-folder-commit-of-the-pinned-name": ("WhatsApp", "Fam", {F: "Fam"}, ["Fam"]),
    "no-overlay": ("WhatsApp", None, {"enabled": True}, ["WhatsApp"]),
    "overlay-of-another-key": ("WhatsApp", {"dm_policy": "self"}, {"enabled": True}, ["WhatsApp"]),
    "no-overlay-cleared-name": ("WhatsApp", None, {"session_folder": ""}, []),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("base_folder, overlay, body, folders", **_table(_FOLDERS))
async def test_a_whatsapp_save_files_into_the_folder_the_merged_config_names(
    base_folder: Any, overlay: Any, body: dict, folders: list[str]
) -> None:
    # A bare string overlay is a pinned session_folder; main makes the base's
    # folder (or none) there, and a new conversation files into ''.
    if isinstance(overlay, str):
        overlay = {"session_folder": overlay}
    _write("whatsapp", {} if base_folder is None else {"session_folder": base_folder}, overlay)
    state = _FolderState()

    status, _answer = await _put("whatsapp", body, state)

    assert status == 200
    assert [f["name"] for f in state.folders] == folders
    filed = await channel_folders.lookup_channel_folder(state, "whatsapp")
    assert filed == (state.folders[0]["id"] if folders else "")


# id: (base folder, stamp, the stamped folder's name, its name after the save, filed into)
_RELABEL = {
    "made-under-the-base-name": ("WhatsApp", "whatsapp", "WhatsApp", "Fam", "abc"),
    "made-under-the-base-name-stamp-cased": ("WhatsApp", "WhatsApp", "WhatsApp", "Fam", "abc"),
    "renamed-in-the-sidebar": ("WhatsApp", "whatsapp", "Family", "Family", ""),
    "renamed-in-the-sidebar-by-case": ("WhatsApp", "whatsapp", "FAM", "FAM", "abc"),
    "base-names-the-overlay-folder-by-case": ("fam", "whatsapp", "fam", "fam", "abc"),
    # Filing already finds the unstamped "Fam" beside it: no second folder of that name.
    "overlay-folder-exists-unstamped": ("WhatsApp", "whatsapp", "WhatsApp", "WhatsApp", "own"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("base, stamp, before, after, filed", **_table(_RELABEL))
async def test_an_access_only_save_under_an_overlay_folder_relabels_only_a_base_name_folder(
    base: str, stamp: str, before: str, after: str, filed: str
) -> None:
    _write("whatsapp", {F: base}, {F: "Fam"})
    state = _FolderState()
    state.folders = [{"id": "abc", "name": before, "channel": stamp}]
    if filed == "own":
        state.folders.append({"id": "own", "name": "Fam"})

    status, _answer = await _put("whatsapp", {"dm_policy": "self"}, state)

    assert status == 200
    assert state.folders[0]["name"] == after
    assert await channel_folders.lookup_channel_folder(state, "whatsapp") == filed
