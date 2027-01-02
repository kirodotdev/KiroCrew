"""``dashboard.feature_previews``: the Feature previews switches, kept by the gateway.

The dashboard holds a browser copy of each switch as a cache
(``website/src/utils/previewFlags.ts``) and writes it here through the owner-only
config PATCH, so a switch holds on every browser and dashboard address.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import requires_symlinks
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.loader_builders import _feature_previews
from kiro_crew.config.sections import FEATURE_PREVIEW_DEFAULT_ON, FEATURE_PREVIEW_FLAGS

REPO = Path(__file__).resolve().parents[1]
PREVIEW_FLAGS_TS = REPO / "website/src/utils/previewFlags.ts"


@web.middleware
async def _owner_identity(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    state = request.app.get("state")
    if state is not None:
        state.owner_id = ""
    return await handler(request)


def _make_app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_config_patch

    app = web.Application(middlewares=[_owner_identity])
    app["state"] = MagicMock()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    return app


@pytest.fixture
def tmp_config(tmp_path):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"dashboard": {"folder_sort": "name"}}), encoding="utf-8")
    with (
        patch("kiro_crew.config.loader.config_path", return_value=cfg_path),
        patch(
            "kiro_crew.config.loader.config_local_path",
            return_value=tmp_path / "config.local.json",
        ),
    ):
        yield cfg_path


def _frontend_flag_names() -> set[str]:
    """The config names of the flags in ``previewFlags.ts``'s ``PREVIEW_FLAGS`` array."""
    text = PREVIEW_FLAGS_TS.read_text(encoding="utf-8")
    consts = dict(
        re.findall(
            r"export const (PREVIEW_[A-Z_0-9]+) = `\$\{PREVIEW_FLAG_PREFIX\}([a-z0-9-]+)`", text
        )
    )
    body = re.search(r"export const PREVIEW_FLAGS: readonly string\[\] = \[(.*?)\]", text, re.S)
    assert body, "PREVIEW_FLAGS array not found in previewFlags.ts"
    members = re.findall(r"PREVIEW_[A-Z_0-9]+", body.group(1))
    return {consts[m].replace("-", "_") for m in members}


def test_the_gateway_list_equals_the_dashboard_flags():
    names = _frontend_flag_names()
    assert names, "no preview flag constants found in previewFlags.ts"
    assert names == set(FEATURE_PREVIEW_FLAGS)


def _frontend_requires() -> dict[str, tuple[str, ...]]:
    """``previewFlags.ts``'s ``PREVIEW_REQUIRES``, by config name."""
    text = PREVIEW_FLAGS_TS.read_text(encoding="utf-8")
    consts = dict(
        re.findall(
            r"export const (PREVIEW_[A-Z_0-9]+) = `\$\{PREVIEW_FLAG_PREFIX\}([a-z0-9-]+)`", text
        )
    )
    body = re.search(r"export const PREVIEW_REQUIRES[^=]*= \{(.*?)\n\}", text, re.S)
    assert body, "PREVIEW_REQUIRES not found in previewFlags.ts"
    out = {}
    for dep, reqs in re.findall(r"\[(PREVIEW_[A-Z_0-9]+)\]: \[([^\]]*)\]", body.group(1)):
        names = re.findall(r"PREVIEW_[A-Z_0-9]+", reqs)
        out[consts[dep].replace("-", "_")] = tuple(consts[n].replace("-", "_") for n in names)
    return out


def test_the_gateway_requires_table_equals_the_dashboard_one():
    from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_REQUIRES

    assert _frontend_requires() == FEATURE_PREVIEW_REQUIRES


#: What a config that names no preview loads as: only the default-on previews on.
DEFAULTS = dict.fromkeys(FEATURE_PREVIEW_DEFAULT_ON, True)
#: What a ``feature_previews`` that is not an object loads as: every default-on one off.
OFF = dict.fromkeys(FEATURE_PREVIEW_DEFAULT_ON, False)


def test_only_the_default_on_previews_are_on_by_default():
    assert KiroCrewConfig().dashboard.feature_previews == DEFAULTS


@pytest.mark.parametrize("name", ["app_browser_sdk", "installed_app_crew_api", "link_peeks"])
@pytest.mark.parametrize("local", [False, True], ids=["base", "overlay"])
def test_default_on_switch_keeps_its_saved_false(tmp_config, name, local):
    from kiro_crew import edition_locks

    assert edition_locks.preview_on(name, KiroCrewConfig.load()) is True
    path = tmp_config.with_name("config.local.json") if local else tmp_config
    if local:
        tmp_config.write_text(
            json.dumps({"dashboard": {"feature_previews": {name: True}}}), encoding="utf-8"
        )
    path.write_text(
        json.dumps({"dashboard": {"feature_previews": {name: False}}}), encoding="utf-8"
    )
    cfg = KiroCrewConfig.load()
    assert not edition_locks.preview_on(name, cfg)
    cfg.save()
    assert (
        json.loads(path.read_text(encoding="utf-8"))["dashboard"]["feature_previews"][name] is False
    )
    assert not edition_locks.preview_on(name, KiroCrewConfig.load())
    if local:
        assert (
            json.loads(tmp_config.read_text(encoding="utf-8"))["dashboard"]["feature_previews"][
                name
            ]
            is True
        )


@pytest.mark.parametrize("saved,on", [({}, False), ({"bot_messaging": True}, True)])
def test_bot_messaging_is_off_until_the_owner_saves_true(tmp_config, saved, on):
    from kiro_crew.channel_host import bot_messaging

    tmp_config.write_text(json.dumps({"dashboard": {"feature_previews": saved}}), encoding="utf-8")
    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.feature_previews.get("bot_messaging", False) is on
    assert bot_messaging.preview_on(cfg) is on


def test_bot_messaging_requires_a_readable_overlay(tmp_config, monkeypatch):
    from kiro_crew.channel_host import bot_messaging
    from kiro_crew.config import loader

    tmp_config.write_text(
        json.dumps({"dashboard": {"feature_previews": {"bot_messaging": True}}}),
        encoding="utf-8",
    )
    overlay = tmp_config.parent / "config.local.json"
    overlay.write_text(
        json.dumps({"dashboard": {"feature_previews": {"bot_messaging": False}}}),
        encoding="utf-8",
    )
    read = loader.read_config_text

    def unreadable(path, **kwargs):
        if path == overlay:
            raise PermissionError("overlay unreadable")
        return read(path, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(loader, "read_config_text", unreadable)
        cfg = KiroCrewConfig.load()
        assert cfg._overlay_unreadable is True
        assert bot_messaging.preview_on(cfg) is False

    assert bot_messaging.preview_on(KiroCrewConfig.load()) is False
    overlay.write_text("{}", encoding="utf-8")
    cfg = KiroCrewConfig.load()
    assert cfg._overlay_unreadable is False
    assert bot_messaging.preview_on(cfg) is True


def _make_dangling(path):
    path.symlink_to(path.parent / "missing-target.json")


def _make_loop(path):
    path.symlink_to(path)


def _make_directory(path):
    path.mkdir()


def _make_fifo(path):
    os.mkfifo(path)


@pytest.mark.parametrize("filename", ["config.json", "config.local.json"])
@pytest.mark.parametrize(
    "make",
    [
        pytest.param(_make_dangling, id="dangling-link", marks=requires_symlinks),
        pytest.param(_make_loop, id="looping-link", marks=requires_symlinks),
        pytest.param(_make_directory, id="directory"),
        pytest.param(
            _make_fifo,
            id="fifo",
            marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs here"),
        ),
    ],
)
def test_a_config_layer_present_but_not_a_readable_file_reads_a_default_on_preview_as_off(
    tmp_config, filename, make
):
    """Only a layer lstat does not find is absent; any other form the owner's value may
    be in, so the default-on preview reads off, in the gateway and the dashboard view."""
    from kiro_crew import edition_locks
    from kiro_crew.dashboard.handlers.core_config_view import _config_body

    path = tmp_config.parent / filename
    if path.exists():
        path.unlink()
    make(path)

    cfg = KiroCrewConfig.load()
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False
    shown = _config_body(cfg)["dashboard"]["feature_previews"]
    assert shown.get("installed_app_crew_api") is not True


@requires_symlinks
def test_a_dangling_overlay_invalidates_the_loaded_config(tmp_config):
    from kiro_crew import edition_locks
    from kiro_crew.config.loader import _config_fingerprint

    overlay = tmp_config.parent / "config.local.json"
    assert not overlay.exists()
    assert edition_locks.preview_on("installed_app_crew_api", KiroCrewConfig.load()) is True
    before = _config_fingerprint()

    overlay.symlink_to(tmp_config.parent / "missing-target.json")
    assert _config_fingerprint() != before
    cfg = KiroCrewConfig.load()
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False
    # Only the default-on preview reads the dangling layer: every other setting loads
    # as for an absent file, so no other fail-closed reader changes its answer.
    assert cfg._config_layer_unread is True
    assert (cfg._base_unreadable, cfg._overlay_unreadable) == (False, False)
    assert not cfg.degraded_sections

    overlay.unlink()
    assert _config_fingerprint() == before
    cfg = KiroCrewConfig.load()
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is True
    # The dangling read degraded nothing for the process: the repaired load is clean.
    assert not cfg.degraded_sections


@requires_symlinks
@pytest.mark.parametrize("filename", ["config.json", "config.local.json"])
def test_a_dangling_layer_still_names_the_bytes_it_loaded(tmp_config, filename):
    """A reader keyed on the content stamp (the Crew Members roster) still sees an
    edit made while a layer dangles, and no load of it is served from the cache."""
    from kiro_crew import edition_locks
    from kiro_crew.config.loader import config_content_stamp

    other = tmp_config.parent / (
        "config.local.json" if filename == "config.json" else "config.json"
    )
    dangling = tmp_config.parent / filename
    if dangling.exists():
        dangling.unlink()
    dangling.symlink_to(tmp_config.parent / "missing-target.json")
    other.write_text(json.dumps({"dashboard": {"folder_sort": "created"}}), encoding="utf-8")
    KiroCrewConfig.load()  # the first load may write the base file back

    for _ in range(2):
        stamp = config_content_stamp()
        cfg = KiroCrewConfig.load()
        assert stamp is not None
        assert cfg._content_digest == stamp
        assert cfg._config_layer_unread is True
        assert edition_locks.preview_on("installed_app_crew_api", cfg) is False


def test_a_missing_overlay_keeps_a_default_on_preview_on(tmp_config):
    from kiro_crew import edition_locks

    assert not (tmp_config.parent / "config.local.json").exists()
    cfg = KiroCrewConfig.load()
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is True
    assert cfg._overlay_unreadable is False


@pytest.mark.parametrize(
    "stored",
    [
        '{"dashboard": {"feature_previews": {"installed_app_crew_api": false}',
        '{"dashboard": 7}',
        '{"dashboard": {"feature_previews": false}}',
        '{"x": ' + "1" * 5000 + "}",
        "[" * 2000 + "]" * 2000,
        "[" * 10000 + "]" * 10000,
    ],
    ids=[
        "unparseable-file",
        "dashboard-section-discarded",
        "previews-not-an-object",
        "over-long-integer",
        "deeply-nested-list",
        "recursion-limit-list",
    ],
)
def test_a_config_whose_switches_cannot_be_read_reads_a_default_on_preview_as_off(
    tmp_config, stored
):
    """The owner's ``false`` may be in what could not be read, so it is not overridden."""
    from kiro_crew import edition_locks
    from kiro_crew.dashboard.handlers.core_config_view import _config_body

    tmp_config.write_text(stored, encoding="utf-8")
    cfg = KiroCrewConfig.load()
    for name in DEFAULTS:
        assert not edition_locks.preview_on(name, cfg)
    from kiro_crew.apps import browser_sdk

    assert not browser_sdk.preview_on(cfg)
    # The dashboard shows the switch as the gateway acts on it.
    shown = _config_body(cfg)["dashboard"]["feature_previews"]
    assert not any(shown.get(name) for name in DEFAULTS)


def test_an_overlay_with_an_over_long_integer_reads_a_default_on_preview_as_off(tmp_config):
    from kiro_crew import edition_locks

    overlay = tmp_config.parent / "config.local.json"
    overlay.write_text('{"x": ' + "1" * 5000 + "}", encoding="utf-8")
    cfg = KiroCrewConfig.load()
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False
    assert cfg._overlay_unreadable is True


def test_an_lts_build_reads_a_default_on_preview_as_off(tmp_config):
    from kiro_crew import edition_locks

    with patch.object(edition_locks, "local_enable_locked", return_value=True):
        assert not any(edition_locks.preview_on(name, KiroCrewConfig.load()) for name in DEFAULTS)


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, OFF),
        ([], OFF),
        ("explore", OFF),
        ({"installed_app_crew_api": 0}, {**DEFAULTS, "installed_app_crew_api": False}),
        (
            {"explore": True, "decision_cards": False},
            {"explore": True, "decision_cards": False, **DEFAULTS},
        ),
        ({"explore": "yes", "decision_cards": 1, "layout_harness": None}, DEFAULTS),
        ({"layout-harness": True}, DEFAULTS),
        ({"explore": True, "not_a_preview": True}, {"explore": True, **DEFAULTS}),
        ({"installed_app_crew_api": False}, {**DEFAULTS, "installed_app_crew_api": False}),
        ({"installed_app_crew_api": "no"}, {**DEFAULTS, "installed_app_crew_api": False}),
        ({"installed_app_crew_api": None}, {**DEFAULTS, "installed_app_crew_api": False}),
    ],
)
def test_the_loader_keeps_only_known_names_with_boolean_values(raw, expected):
    assert _feature_previews(raw, dict(DEFAULTS)) == expected


def test_a_stored_switch_loads(tmp_config):
    tmp_config.write_text(
        json.dumps({"dashboard": {"feature_previews": {"explore": True}}}), encoding="utf-8"
    )
    assert KiroCrewConfig.load().dashboard.feature_previews == {"explore": True, **DEFAULTS}
    assert KiroCrewConfig.load().to_dict()["dashboard"]["feature_previews"] == {
        "explore": True,
        **DEFAULTS,
    }


def test_a_stored_switch_for_conductor_mode_is_ignored(tmp_config):
    """Conductor mode left Feature previews, so an old ``crew_mode`` switch reads as nothing."""
    tmp_config.write_text(
        json.dumps(
            {"dashboard": {"feature_previews": {"crew_mode": False, "decision_cards": True}}}
        ),
        encoding="utf-8",
    )
    assert KiroCrewConfig.load().dashboard.feature_previews == {"decision_cards": True, **DEFAULTS}


@pytest.mark.parametrize("name", ["worker_grill", "conductor_worker_guidance"])
def test_a_stored_switch_for_a_graduated_conductor_preview_is_ignored(tmp_config, name):
    """Both left Feature previews and are always on, so an old switch reads as nothing."""
    tmp_config.write_text(
        json.dumps({"dashboard": {"feature_previews": {name: False, "decision_cards": True}}}),
        encoding="utf-8",
    )
    assert KiroCrewConfig.load().dashboard.feature_previews == {"decision_cards": True, **DEFAULTS}


#: Retired switches. ``dashboard_stale_wake`` went into ``dashboard_stale_fields``, which
#: left Feature previews (always on outside LTS); ``webhooks`` left it for its own Settings tab;
#: ``automations`` and ``crew_reply_status`` are always on; ``widgets``, ``visual_refresh``,
#: ``crew_api_data``, ``first_run_cards`` and ``folder_conductor`` were removed.
_RETIRED_SWITCHES = [
    "dashboard_stale_wake",
    "dashboard_stale_fields",
    "webhooks",
    "automations",
    "crew_reply_status",
    "widgets",
    "visual_refresh",
    "crew_api_data",
    "first_run_cards",
    "folder_conductor",
]


@pytest.mark.parametrize("name", _RETIRED_SWITCHES)
def test_a_retired_switch_loads_as_nothing_and_save_drops_it(tmp_config, name):
    """A stored switch loads with no degraded section, turns nothing on or off, and the
    next save drops it."""
    tmp_config.write_text(
        json.dumps({"dashboard": {"feature_previews": {name: True, "decision_cards": True}}}),
        encoding="utf-8",
    )
    cfg = KiroCrewConfig.load()
    assert cfg.degraded_sections == frozenset()
    assert cfg.dashboard.feature_previews == {"decision_cards": True, **DEFAULTS}
    cfg.save()
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert stored["dashboard"]["feature_previews"] == {"decision_cards": True, **DEFAULTS}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", _RETIRED_SWITCHES)
async def test_a_settings_patch_drops_a_retired_switch(tmp_config, name):
    """The Settings PATCH edits the raw document, not through save()."""
    tmp_config.write_text(
        json.dumps({"dashboard": {"feature_previews": {name: False, "decision_cards": True}}}),
        encoding="utf-8",
    )
    async with TestClient(TestServer(_make_app())) as c:
        resp = await c.patch(
            "/api/config/kirocrew",
            json={"path": "dashboard.feature_previews.explore", "value": True},
        )
        assert resp.status == 200, await resp.text()
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert stored["dashboard"]["feature_previews"] == {"decision_cards": True, "explore": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["app_browser_sdk", "installed_app_crew_api", "link_peeks"])
async def test_switch_patch_keeps_false_in_the_key_a_previous_release_reads(tmp_config, name):
    from kiro_crew import edition_locks

    async with TestClient(TestServer(_make_app())) as client:
        for key, on in ((name, False), ("explore", True)):
            resp = await client.patch(
                "/api/config/kirocrew",
                json={"path": f"dashboard.feature_previews.{key}", "value": on},
            )
            assert resp.status == 200, await resp.text()
    saved = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert saved["dashboard"]["feature_previews"] == {name: False, "explore": True}
    assert not edition_locks.preview_on(name, KiroCrewConfig.load())


@pytest.mark.asyncio
@pytest.mark.parametrize("name", FEATURE_PREVIEW_FLAGS)
async def test_each_known_switch_is_writable(tmp_config, name):
    async with TestClient(TestServer(_make_app())) as c:
        resp = await c.patch(
            "/api/config/kirocrew",
            json={"path": f"dashboard.feature_previews.{name}", "value": True},
        )
        assert resp.status == 200, await resp.text()
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert stored["dashboard"]["feature_previews"] == {name: True}
    assert stored["dashboard"]["folder_sort"] == "name"
    assert KiroCrewConfig.load().dashboard.feature_previews == {**DEFAULTS, name: True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,value",
    [
        ("dashboard.feature_previews.not_a_preview", True),
        ("dashboard.feature_previews.layout-harness", True),
        ("dashboard.feature_previews.dashboard_stale_fields", True),
        ("dashboard.feature_previews", {"explore": True}),
        ("dashboard.feature_previews.explore", "true"),
        ("dashboard.feature_previews.explore", 1),
    ],
)
async def test_an_unknown_name_or_non_boolean_writes_nothing(tmp_config, path, value):
    before = tmp_config.read_bytes()
    async with TestClient(TestServer(_make_app())) as c:
        resp = await c.patch("/api/config/kirocrew", json={"path": path, "value": value})
        assert resp.status == 400, await resp.text()
    assert tmp_config.read_bytes() == before


@pytest.mark.asyncio
async def test_the_one_time_carry_up_writes_a_switch_the_gateway_does_not_hold(tmp_config):
    async with TestClient(TestServer(_make_app())) as c:
        resp = await c.patch(
            "/api/config/kirocrew",
            json={"path": "dashboard.feature_previews.explore", "value": True, "if_unset": True},
        )
        assert resp.status == 200, await resp.text()
    stored = json.loads(tmp_config.read_text(encoding="utf-8"))
    assert stored["dashboard"]["feature_previews"] == {"explore": True}
    assert KiroCrewConfig.load().dashboard.feature_previews == {"explore": True, **DEFAULTS}


@pytest.mark.asyncio
async def test_the_one_time_carry_up_never_replaces_a_stored_switch(tmp_config):
    tmp_config.write_text(
        json.dumps({"dashboard": {"feature_previews": {"explore": False}}}), encoding="utf-8"
    )
    before = tmp_config.read_bytes()
    async with TestClient(TestServer(_make_app())) as c:
        resp = await c.patch(
            "/api/config/kirocrew",
            json={"path": "dashboard.feature_previews.explore", "value": True, "if_unset": True},
        )
        assert resp.status == 409, await resp.text()
        assert (await resp.json())["code"] == "already_set"
    assert tmp_config.read_bytes() == before


@pytest.mark.asyncio
async def test_a_non_owner_cannot_write_a_switch(tmp_config):
    before = tmp_config.read_bytes()
    with patch(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        return_value=False,
    ):
        async with TestClient(TestServer(_make_app())) as c:
            resp = await c.patch(
                "/api/config/kirocrew",
                json={"path": "dashboard.feature_previews.explore", "value": True},
            )
            assert resp.status in (401, 403), await resp.text()
    assert tmp_config.read_bytes() == before


@pytest.mark.parametrize("local", [False, True], ids=["config-json", "config-local-json"])
def test_setting_one_preview_over_a_saved_false_keeps_a_default_on_preview_off(tmp_config, local):
    import argparse

    from kiro_crew import edition_locks
    from kiro_crew.cli_config import _config_cmd

    target = tmp_config.parent / ("config.local.json" if local else "config.json")
    target.write_text(json.dumps({"dashboard": {"feature_previews": False}}), encoding="utf-8")
    args = argparse.Namespace(
        config_action="set",
        key="dashboard.feature_previews.explore",
        value="true",
        file=None,
        local=local,
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=tmp_config),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=tmp_config.parent / "config.local.json",
        ),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)

    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.feature_previews["explore"] is True
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False


def test_an_overlay_map_over_a_saved_false_keeps_a_default_on_preview_off(tmp_config):
    from kiro_crew import edition_locks

    tmp_config.write_text(json.dumps({"dashboard": {"feature_previews": False}}), encoding="utf-8")
    (tmp_config.parent / "config.local.json").write_text(
        json.dumps({"dashboard": {"feature_previews": {"explore": True}}}), encoding="utf-8"
    )
    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.feature_previews["explore"] is True
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False


@requires_symlinks
def test_config_edit_does_not_seed_defaults_through_a_dangling_link(tmp_path):
    import argparse

    from kiro_crew.cli_config import _config_cmd

    link = tmp_path / "config.json"
    _make_dangling(link)
    args = argparse.Namespace(config_action="edit", key=None, value=None, file=None, local=False)
    with (
        patch("kiro_crew.cli_config.config_path", return_value=link),
        patch("kiro_crew.cli_config._edit_config_endorsed"),
        patch("kiro_crew.cli_config.sel"),
        patch("kiro_crew.cli_config.KiroCrewConfig") as config_cls,
    ):
        _config_cmd(args)

    config_cls.return_value.save.assert_not_called()


@pytest.mark.parametrize("local", [False, True], ids=["config-json", "config-local-json"])
def test_setting_a_key_under_a_saved_false_dashboard_keeps_a_default_on_preview_off(
    tmp_config, local
):
    import argparse

    from kiro_crew import edition_locks
    from kiro_crew.cli_config import _config_cmd

    target = tmp_config.parent / ("config.local.json" if local else "config.json")
    target.write_text(json.dumps({"dashboard": False}), encoding="utf-8")
    args = argparse.Namespace(
        config_action="set", key="dashboard.bot_name", value="x", file=None, local=local
    )
    with (
        patch("kiro_crew.cli_config.config_path", return_value=tmp_config),
        patch(
            "kiro_crew.cli_config.config_local_path",
            return_value=tmp_config.parent / "config.local.json",
        ),
        patch("kiro_crew.cli_config.sel"),
    ):
        _config_cmd(args)

    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.bot_name == "x"
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False


@pytest.mark.parametrize(
    ("key", "value", "previews"),
    [
        ("dashboard.bot_name", "x", OFF),
        ("dashboard.feature_previews", {"explore": True}, {**OFF, "explore": True}),
        (
            "dashboard.feature_previews.installed_app_crew_api",
            True,
            {**OFF, "installed_app_crew_api": True},
        ),
        ("dashboard", {"feature_previews": {"explore": True}}, {**OFF, "explore": True}),
    ],
)
def test_a_map_replacing_a_non_object_dashboard_names_the_default_on_previews(key, value, previews):
    from kiro_crew.cli_config import _dict_set_create

    data: dict = {"dashboard": False}
    _dict_set_create(data, key, value)
    assert data["dashboard"]["feature_previews"] == previews


def test_an_overlay_dashboard_over_a_saved_false_dashboard_keeps_a_default_on_preview_off(
    tmp_config,
):
    from kiro_crew import edition_locks

    tmp_config.write_text(json.dumps({"dashboard": False}), encoding="utf-8")
    (tmp_config.parent / "config.local.json").write_text(
        json.dumps({"dashboard": {"bot_name": "x"}}), encoding="utf-8"
    )
    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.bot_name == "x"
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False


@pytest.mark.asyncio
async def test_the_all_chats_default_over_a_saved_false_dashboard_keeps_previews_off(tmp_config):
    from kiro_crew import edition_locks
    from kiro_crew.dashboard import mode_scope

    tmp_config.write_text(json.dumps({"dashboard": False}), encoding="utf-8")
    await mode_scope._write_default("trust")

    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.default_approval_mode == "trust"
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False


@pytest.mark.asyncio
async def test_a_dashboard_settings_save_over_a_saved_false_dashboard_keeps_previews_off(
    tmp_config,
):
    from dashboard_owner_helpers import as_owner

    from kiro_crew import edition_locks
    from kiro_crew.dashboard.handlers.files import api_dashboard_config

    tmp_config.write_text(json.dumps({"dashboard": False}), encoding="utf-8")
    app = web.Application()
    app.router.add_put("/api/dashboard/config", api_dashboard_config)
    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=MagicMock()):
        async with TestClient(TestServer(as_owner(app))) as client:
            resp = await client.put("/api/dashboard/config", json={"quick_send": True})
            assert resp.status == 200, await resp.text()

    cfg = KiroCrewConfig.load()
    assert cfg.dashboard.quick_send is True
    assert edition_locks.preview_on("installed_app_crew_api", cfg) is False
