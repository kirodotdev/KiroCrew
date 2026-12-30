"""Each app stores its approved ``permissions.api`` / ``events`` set on disk.

The set lives in ``approved-grants.json`` beside ``installed.json``. Every
enforcement point (the app-token API allowlist, the WebSocket event scope, the
hook context's event bus) grants an entry only when the live manifest declares
it AND that file holds it. An update that adds entries keeps the app enabled
without them until the owner approves them through
``enable_app(grants_consent=<the entries shown>)``. An install without the file
approves what its manifest declares.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import pytest

from kiro_crew.apps import manager as manager_mod
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    INSTALLED_META_FILENAME,
    app_dir,
    approved_manifest_permissions,
    enable_app,
    get_app,
    install_app,
    register_external_app,
    staged_app_grants,
    update_app,
)
from kiro_crew.apps.manager_records import UPDATE_STAGING_DIRNAME
from kiro_crew.dashboard import token_auth, ws_event_scope

APP = "test-app"
OLD_API = "/api/sessions"
NEW_API = "/api/memory"


def _source(tmp_path, sub, version="1.0.0", api=(), events=()):
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Test App",
        "description": "approved grants",
        "author": "tester",
        "permissions": {"api": list(api), "events": list(events)},
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture()
def app_home(tmp_path, monkeypatch):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    return home


def _allowlist():
    token_auth._app_perms_cache.clear()
    return token_auth._app_api_allowlist(APP)


def _events():
    return ws_event_scope._read_declared_events(APP)


def _record_path(name=APP):
    return app_dir(name) / INSTALLED_META_FILENAME


def _edit_record(edit, name=APP):
    data = json.loads(_record_path(name).read_text(encoding="utf-8"))
    edit(data)
    _record_path(name).write_text(json.dumps(data), encoding="utf-8")


def _grants_path(name=APP):
    """The approved set, in the gateway-only store outside the app's tree."""
    return manager_mod._approved_grants_path(name)


def _make_legacy(name=APP):
    """An install from before approved sets were stored, as the one-time import
    leaves it: the store approves what the manifest declares."""
    manager_mod._write_approve_declared(name)
    _edit_record(lambda data: data.pop("approvedGrantsStored", None), name)


def _installed_v1(tmp_path):
    assert install_app(_source(tmp_path, "v1", api=[OLD_API], events=["slots:own"])).ok
    assert enable_app(APP).ok


def _widen(tmp_path, sub="v2", version="2.0.0"):
    return update_app(_source(tmp_path, sub, version, api=[OLD_API, NEW_API], events=["slots:own"]))


def test_install_stores_the_declared_set_as_approved(tmp_path, app_home):
    _installed_v1(tmp_path)
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API,)


def test_update_adding_api_and_event_entries_stays_enabled_on_old_grants(tmp_path, app_home):
    _installed_v1(tmp_path)

    result = update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API, NEW_API], events=["slots:own", "log"])
    )

    assert result.ok, result.error
    assert "requests new permissions" in result.message
    info = get_app(APP)
    assert info["enabled"] is True
    assert info["version"] == "2.0.0"
    assert info["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API,)
    assert _events() == (True, ws_event_scope.build_allowed_event_set(["slots:own"]))
    assert approved_manifest_permissions(info)["events"] == ["slots:own"]
    assert approved_manifest_permissions(info)["api"] == [OLD_API]


def test_grants_consent_approves_the_held_back_entries(tmp_path, app_home):
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok

    # A plain enable of an enabled app is not an approval.
    assert enable_app(APP).ok
    assert _allowlist() == (OLD_API,)

    result = enable_app(APP, grants_consent={"api": [NEW_API], "events": []})
    assert result.ok
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API, NEW_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API, NEW_API)


def test_a_stale_record_write_cannot_grant_a_held_back_entry(tmp_path, app_home):
    # A writer (dev-mode toggle, a racing registration) read the record before
    # the update, then writes it back after. The set is not in the record, so
    # the write cannot touch it.
    _installed_v1(tmp_path)
    stale = manager_mod._read_installed(APP)
    assert _widen(tmp_path).ok

    manager_mod._write_installed(APP, stale)

    assert _allowlist() == (OLD_API,)


def test_a_stale_pre_set_record_does_not_write_the_approved_set_away(tmp_path, app_home):
    # The same race on an upgraded install: the writer's snapshot predates the
    # set, the update stored one, and the write-back must leave it.
    _installed_v1(tmp_path)
    _make_legacy()
    stale = manager_mod._read_installed(APP)
    assert _widen(tmp_path).ok

    manager_mod._write_installed(APP, stale)

    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API,)


def test_a_stale_save_cannot_restore_an_entry_a_re_registration_dropped(app_home):
    # {A, B} approved -> a re-registration drops B -> the next one re-adds B,
    # which is held back -> a dev-mode save of a record read while {A, B} was
    # approved lands. With the set in installed.json that save carried {A, B}
    # back and granted B unapproved; in its own file the save cannot reach it.
    name = "ext-keypad"
    a, b = "/api/sessions", "/api/memory"

    def _register(version, api):
        manifest = {"name": name, "version": version, "permissions": {"api": api}}
        return register_external_app(name, version, "Keypad", manifest_data=manifest)

    def _allowed():
        token_auth._app_perms_cache.clear()
        return token_auth._app_api_allowlist(name)

    assert _register("1.0.0", [a, b]).ok
    assert _allowed() == (a, b)
    stale = manager_mod._read_installed(name)

    assert _register("1.1.0", [a]).ok
    assert _register("1.2.0", [a, b]).ok
    assert _allowed() == (a,)

    stale.dev = True
    manager_mod._write_installed(name, stale)

    assert _allowed() == (a,)
    assert get_app(name)["approvedGrants"] == {"api": [a], "events": []}


def test_an_app_source_cannot_ship_its_own_approved_set(tmp_path, app_home):
    # The set is the owner's record, never the app's: a file of that name in
    # the source tree is not copied on install or update.
    v1 = _source(tmp_path, "v1", api=[OLD_API])
    (v1 / manager_mod.APPROVED_GRANTS_FILENAME).write_text(
        json.dumps({"api": [OLD_API, NEW_API], "events": []}), encoding="utf-8"
    )
    assert install_app(v1).ok
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": []}
    assert enable_app(APP).ok  # an app token's grants need the owner's enable

    v2 = _source(tmp_path, "v2", "2.0.0", api=[OLD_API, NEW_API])
    (v2 / manager_mod.APPROVED_GRANTS_FILENAME).write_text(
        json.dumps({"api": [OLD_API, NEW_API], "events": []}), encoding="utf-8"
    )
    assert update_app(v2).ok
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": []}
    assert _allowlist() == (OLD_API,)


def test_pre_field_record_approves_what_its_manifest_declares(tmp_path, app_home):
    # Backfill: an upgrade must not cut any app off.
    _installed_v1(tmp_path)
    _make_legacy()
    assert _allowlist() == (OLD_API,)
    assert _events() == (True, ws_event_scope.build_allowed_event_set(["slots:own"]))

    # Its first widening update holds back only what the update adds.
    result = _widen(tmp_path)
    assert "requests new permissions" in result.message
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API,)


def test_an_update_landing_between_the_reads_grants_nothing(tmp_path, app_home):
    # A widening update that runs between the manifest read and the record
    # read leaves reads from two different trees; the read grants nothing
    # rather than the declared entries the update held back.
    _installed_v1(tmp_path)
    _make_legacy()

    def _update_then_declare():
        assert _widen(tmp_path).ok
        return [OLD_API, NEW_API]

    assert staged_app_grants(APP, "api", _update_then_declare) == []
    assert _allowlist() == (OLD_API,)


def test_a_read_during_an_update_swap_grants_nothing(tmp_path, app_home):
    _installed_v1(tmp_path)
    with manager_mod._tree_swap(APP):
        assert _allowlist() == ()
    assert _allowlist() == (OLD_API,)


def test_a_pre_set_record_is_fixed_once_and_its_record_cannot_widen_it(
    tmp_path, app_home, monkeypatch
):
    # The first read stores what the manifest declares then; a record rewritten
    # between reads, and a manifest widened afterwards, add nothing to it.
    _installed_v1(tmp_path)
    _make_legacy()
    real_read = manager_mod._read_installed
    calls = []

    def _read_then_swap(name, **kwargs):
        meta = real_read(name, **kwargs)
        calls.append(meta)
        if len(calls) == 1:
            _edit_record(lambda data: data.update(approvedGrantsStored=True))
        return meta

    monkeypatch.setattr(manager_mod, "_read_installed", _read_then_swap)
    assert staged_app_grants(APP, "api", lambda: [OLD_API, NEW_API]) == [OLD_API]
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API]


def test_entries_are_held_back_while_the_new_tree_lands(tmp_path, app_home, monkeypatch):
    # Between the old tree moving aside and the new record landing, the new
    # manifest is on disk with no record beside it: that grants nothing.
    _installed_v1(tmp_path)
    real_copy = manager_mod._copy_app_tree
    seen = []

    def _copy_then_probe(source, dest):
        real_copy(source, dest)
        seen.append(_allowlist())

    monkeypatch.setattr(manager_mod, "_copy_app_tree", _copy_then_probe)
    assert _widen(tmp_path).ok
    assert seen == [()]
    assert _allowlist() == (OLD_API,)


def test_failed_widening_update_restores_the_old_record(tmp_path, app_home, monkeypatch):
    _installed_v1(tmp_path)

    def _fail(source, dest):
        raise OSError("simulated copy failure")

    monkeypatch.setattr(manager_mod, "_copy_app_tree", _fail)
    assert not _widen(tmp_path).ok
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API,)


def test_update_within_the_approved_set_holds_nothing_back(tmp_path, app_home):
    _installed_v1(tmp_path)
    result = update_app(_source(tmp_path, "v2", "2.0.0", api=[]))
    assert result.ok
    assert "requests new permissions" not in result.message
    assert get_app(APP)["approvedGrants"] == {"api": [], "events": []}


def test_a_dropped_entry_must_be_approved_again(tmp_path, app_home):
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    assert _widen(tmp_path, "v3", "3.0.0").ok
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API]

    # v4 drops /api/sessions; v5 brings it back, which is a new request.
    assert update_app(_source(tmp_path, "v4", "4.0.0", api=[])).ok
    result = update_app(_source(tmp_path, "v5", "5.0.0", api=[OLD_API]))
    assert "requests new permissions" in result.message
    assert _allowlist() == ()


def test_unreadable_old_manifest_on_a_pre_field_record_fails_closed(tmp_path, app_home):
    _installed_v1(tmp_path)
    _make_legacy()
    (app_dir(APP) / APP_MANIFEST_FILENAME).write_text("{ corrupt", encoding="utf-8")

    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API])).ok

    assert get_app(APP)["approvedGrants"] == {"api": [], "events": []}
    assert _allowlist() == ()


def test_unreadable_old_manifest_keeps_a_stored_approval(tmp_path, app_home):
    _installed_v1(tmp_path)
    (app_dir(APP) / APP_MANIFEST_FILENAME).write_text("{ corrupt", encoding="utf-8")

    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API])).ok

    assert _allowlist() == (OLD_API,)


@pytest.mark.parametrize("value", ["not-a-record", [], False, 0, "", None, {}])
def test_present_but_malformed_approved_set_fails_closed(tmp_path, app_home, value):
    _installed_v1(tmp_path)
    _grants_path().write_text(json.dumps(value), encoding="utf-8")

    assert _allowlist() == ()
    assert _events() == (True, frozenset())


def test_unreadable_install_record_grants_nothing(tmp_path, app_home):
    _installed_v1(tmp_path)
    _record_path().write_text("{ corrupt", encoding="utf-8")
    assert _allowlist() == ()


def test_self_registration_adding_events_is_held_back(app_home):
    name = "ext-keypad"

    def _manifest(events):
        return {"name": name, "version": "1.0.0", "permissions": {"events": events}}

    assert register_external_app(name, "1.0.0", "Keypad", manifest_data=_manifest(["log"])).ok
    assert get_app(name)["approvedGrants"] == {"api": [], "events": ["log"]}
    result = register_external_app(
        name, "1.1.0", "Keypad", manifest_data=_manifest(["log", "slots:all"])
    )

    assert result.ok, result.error
    info = get_app(name)
    assert info["enabled"] is True
    assert info["approvedGrants"] == {"api": [], "events": ["log"]}
    assert ws_event_scope._read_declared_events(name) == (
        True,
        ws_event_scope.build_allowed_event_set(["log"]),
    )
    assert enable_app(name, grants_consent={"api": [], "events": ["slots:all"]}).ok
    assert get_app(name)["approvedGrants"] == {"api": [], "events": ["log", "slots:all"]}


def test_detail_read_does_not_write_back_over_an_approval(tmp_path, app_home, monkeypatch):
    # get_app read the record, the owner approved, then get_app read the
    # manifest: writing its stale record back would drop the approval.
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    _edit_record(lambda d: d.__setitem__("version", "1.9.0"))
    _edit_record(lambda d: d.__setitem__("lifecycle", "app"))
    real_read = manager_mod._read_installed
    raced = []

    def _read_then_approve(app, **kwargs):
        meta = real_read(app, **kwargs)
        if not raced:
            raced.append(True)
            assert enable_app(APP, grants_consent={"api": [NEW_API], "events": []}).ok
        return meta

    monkeypatch.setattr(manager_mod, "_read_installed", _read_then_approve)
    row = get_app(APP)
    monkeypatch.setattr(manager_mod, "_read_installed", real_read)
    assert row["version"] == "2.0.0"
    assert _allowlist() == (OLD_API, NEW_API)


def test_approving_held_back_events_changes_the_hook_signature(tmp_path, app_home):
    # The hook context's EventBus is built once per load; the reconciler reloads
    # on a signature change, so approval must change it.
    from kiro_crew.apps.hooks_integration import hook_signature

    _installed_v1(tmp_path)
    assert update_app(
        _source(tmp_path, "v2", "2.0.0", api=[OLD_API], events=["slots:own", "log"])
    ).ok
    held = hook_signature(get_app(APP))
    assert enable_app(APP, grants_consent={"api": [], "events": ["log"]}).ok
    approved = hook_signature(get_app(APP))
    assert held != approved
    assert approved_manifest_permissions(get_app(APP))["events"] == ["slots:own", "log"]


def test_approval_covers_only_the_entries_the_owner_was_shown(tmp_path, app_home):
    # The owner saw /api/memory; an update then added /api/projects before the
    # click. Approving what was shown must leave the newer entry held back.
    later = "/api/projects"
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    assert update_app(_source(tmp_path, "v3", "3.0.0", api=[OLD_API, NEW_API, later])).ok

    result = enable_app(APP, grants_consent={"api": [NEW_API], "events": []})

    assert result.ok
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API, NEW_API]
    assert _allowlist() == (OLD_API, NEW_API)


def test_approval_of_an_entry_no_longer_declared_adds_nothing(tmp_path, app_home):
    # An entry shown then dropped from the manifest must not join the approved
    # set, or a later update re-adding it would be granted unseen.
    _installed_v1(tmp_path)
    assert update_app(_source(tmp_path, "v2", "2.0.0", api=[OLD_API, NEW_API, "/api/x"])).ok
    assert update_app(_source(tmp_path, "v3", "3.0.0", api=[OLD_API, "/api/x"])).ok

    assert enable_app(APP, grants_consent={"api": [NEW_API], "events": []}).ok

    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API]


def test_approval_against_an_unreadable_manifest_is_refused(tmp_path, app_home):
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    good = manifest_path.read_text(encoding="utf-8")
    manifest_path.write_text("{ corrupt", encoding="utf-8")

    result = enable_app(APP, grants_consent={"api": [NEW_API], "events": []})

    assert not result.ok
    assert result.error_code == "grants_manifest_unreadable"
    manifest_path.write_text(good, encoding="utf-8")
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API]
    assert _allowlist() == (OLD_API,)


@pytest.mark.parametrize("how", ["unreadable", "unparsable"])
def test_approval_against_a_set_that_cannot_be_read_keeps_what_was_approved(
    tmp_path, app_home, monkeypatch, how
):
    # The approval is merged into the stored set, so a set read as empty would be
    # stored back as the new entry alone.
    from kiro_crew.apps import protected_app_state

    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    good = protected_app_state.read_grants_text(APP)
    real_read = protected_app_state.read_grants_text
    writes: list[str] = []

    def _broken(name):
        if how == "unreadable":
            raise OSError("cannot read")
        return "{ corrupt"

    with monkeypatch.context() as patch:
        patch.setattr(protected_app_state, "read_grants_text", _broken)
        patch.setattr(protected_app_state, "write_grants_text", lambda n, *_a: writes.append(n))
        result = enable_app(APP, grants_consent={"api": [NEW_API], "events": []})

    assert not result.ok
    assert result.error_code == "agent_tools_not_saved"
    assert writes == []
    assert real_read(APP) == good
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API]
    assert enable_app(APP, grants_consent={"api": [NEW_API], "events": []}).ok
    assert get_app(APP)["approvedGrants"]["api"] == [OLD_API, NEW_API]


@pytest.mark.parametrize("damage", [{"events": "slots:own"}, {"api": [OLD_API, 7]}])
def test_no_read_of_a_damaged_set_changes_it_or_approves_more(tmp_path, app_home, damage):
    # A set from before a family existed is fixed to the manifest at its first read. With
    # a value that parsing drops, that write would erase it before any approval checks it.
    _installed_v1(tmp_path)
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["contributes"] = {
        "linkPreviews": [{"id": "cards", "entry": "dist/lp.mjs", "hosts": ["example.com"]}]
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    stored = {"api": [OLD_API], "events": ["slots:own"], **damage}
    _grants_path().write_text(json.dumps(stored), encoding="utf-8")
    before = _grants_path().read_bytes()

    row = get_app(APP)
    assert _grants_path().read_bytes() == before
    listed = next(app for app in manager_mod.list_apps() if app["name"] == APP)

    kept = [OLD_API]
    kept_events = [] if "events" in damage else ["slots:own"]
    for shown in (row, listed):
        assert shown["approvedGrants"] == {"api": kept, "events": kept_events}
    assert _allowlist() == (OLD_API,)
    assert _events() == (True, frozenset(kept_events))
    approved = manager_mod._read_approved_grants(APP)
    assert {family for family, entries in approved.items() if entries} == (
        {"api"} | ({"events"} if kept_events else set())
    )
    assert staged_app_grants(APP, "linkPreviewHosts", lambda: ["example.com"]) == []
    result = enable_app(APP, grants_consent={"api": [], "events": ["slots:own"]})
    assert not result.ok
    assert result.error_code == "agent_tools_not_saved"
    assert _grants_path().read_bytes() == before


def test_a_record_that_stored_a_set_reads_a_missing_file_as_nothing_approved(
    tmp_path, app_home, monkeypatch
):
    # An update moves the tree holding the file aside before the new set is
    # written. A grant read whose record read lands on the old tree and whose
    # file read lands after the move finds no file; that must not grant the
    # declared entries the owner has not approved.
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    assert _allowlist() == (OLD_API,)
    real_read = manager_mod._read_installed

    def _read_then_swap(name, **kwargs):
        meta = real_read(name, **kwargs)
        _grants_path(name).unlink(missing_ok=True)
        return meta

    monkeypatch.setattr(manager_mod, "_read_installed", _read_then_swap)
    assert _allowlist() == ()
    assert _events() == (True, frozenset())


def test_a_lost_file_shows_nothing_approved_and_can_be_approved_again(tmp_path, app_home):
    _installed_v1(tmp_path)
    _grants_path().unlink()

    assert get_app(APP)["approvedGrants"] == {"api": [], "events": []}
    assert _allowlist() == ()

    result = enable_app(APP, grants_consent={"api": [OLD_API], "events": ["slots:own"]})
    assert result.ok
    assert get_app(APP)["approvedGrants"] == {"api": [OLD_API], "events": ["slots:own"]}
    assert _allowlist() == (OLD_API,)


def test_an_update_records_that_the_set_is_stored(tmp_path, app_home):
    _installed_v1(tmp_path)
    _make_legacy()
    assert manager_mod._read_installed(APP).approvedGrantsStored is False

    assert _widen(tmp_path).ok

    assert manager_mod._read_installed(APP).approvedGrantsStored is True


def test_self_registration_records_that_the_set_is_stored(app_home):
    name = "ext-recorder"
    manifest = {"name": name, "version": "1.0.0", "permissions": {"api": ["/api/sessions"]}}
    assert register_external_app(name, "1.0.0", "Recorder", manifest_data=manifest).ok
    assert manager_mod._read_installed(name).approvedGrantsStored is True

    _grants_path(name).unlink()
    token_auth._app_perms_cache.clear()
    assert token_auth._app_api_allowlist(name) == ()


@pytest.mark.parametrize("value", ["true", 1, None])
def test_only_a_literal_true_marks_the_set_as_stored(value):
    meta = manager_mod.InstalledApp.from_dict({"name": APP, "approvedGrantsStored": value})
    assert meta.approvedGrantsStored is False


def test_a_record_retired_between_the_manifest_and_record_reads_grants_nothing(
    tmp_path, app_home, monkeypatch
):
    # The swap moves the record and manifest together. A reader that read the
    # old manifest and then finds no tree at all must not grant what it read.
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    retired = app_dir(APP).parent / f".{APP}-update-old-1-abcd"

    def _declare_then_retire():
        declared = [OLD_API, NEW_API]
        # Another process's update: it holds its marker, then moves the tree.
        marker = manager_mod._UpdateMarker.hold(APP)
        app_dir(APP).rename(retired)
        markers.append(marker)
        return declared

    markers: list = []
    try:
        assert staged_app_grants(APP, "api", _declare_then_retire) == []
    finally:
        retired.rename(app_dir(APP))
        for marker in markers:
            marker.__exit__(None, None, None)
    assert not manager_mod._update_marker_dir(APP).exists()
    assert _allowlist() == (OLD_API,)


def test_a_moved_aside_tree_without_the_marker_reads_as_uninstalled(tmp_path, app_home):
    # Pins what the marker is for: with the tree gone and no marker, the read
    # is the "nothing on disk" case and passes the declared entries through.
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    retired = app_dir(APP).parent / f".{APP}-update-old-1-abcd"

    def _declare_then_retire():
        app_dir(APP).rename(retired)
        return [OLD_API, NEW_API]

    try:
        assert staged_app_grants(APP, "api", _declare_then_retire) == [OLD_API, NEW_API]
    finally:
        retired.rename(app_dir(APP))


def test_an_update_marker_is_held_across_the_swap_and_removed_after(
    tmp_path, app_home, monkeypatch
):
    _installed_v1(tmp_path)
    seen: list[bool] = []
    real_copy = manager_mod._copy_app_tree

    def _copy(src, dest):
        seen.append(manager_mod._update_in_progress(APP))
        return real_copy(src, dest)

    monkeypatch.setattr(manager_mod, "_copy_app_tree", _copy)
    assert _widen(tmp_path).ok
    assert seen == [True]
    assert not manager_mod._update_in_progress(APP)


def test_a_second_update_token_keeps_the_marker_until_both_finish(tmp_path, app_home):
    _installed_v1(tmp_path)
    first = manager_mod._UpdateMarker.hold(APP)
    second = manager_mod._UpdateMarker.hold(APP)
    first.__exit__(None, None, None)
    assert manager_mod._update_in_progress(APP)
    second.__exit__(None, None, None)
    assert not manager_mod._update_in_progress(APP)


def test_the_marker_check_does_not_list_the_apps_directory(tmp_path, app_home, monkeypatch):
    # The check runs on async request paths; it must be a single stat.
    _installed_v1(tmp_path)

    def _no_listing(self):
        raise AssertionError("listed a directory")

    monkeypatch.setattr(type(app_dir(APP)), "iterdir", _no_listing)
    assert manager_mod._update_in_progress(APP) is False


def test_a_stale_pre_flag_record_write_keeps_the_set_marked_stored(tmp_path, app_home):
    _installed_v1(tmp_path)
    _make_legacy()
    stale = manager_mod._read_installed(APP)
    assert _widen(tmp_path).ok

    manager_mod._write_installed(APP, stale)

    assert manager_mod._read_installed(APP).approvedGrantsStored is True


def test_the_set_stays_in_the_store_while_the_tree_moves(tmp_path, app_home, monkeypatch):
    # The set lives outside the app's tree, so the swap never takes it away and
    # the record's flag cannot widen it: dropping the flag changes nothing.
    _installed_v1(tmp_path)
    assert _widen(tmp_path).ok
    _edit_record(lambda data: data.pop("approvedGrantsStored", None))
    seen = []
    real_move_in = manager_mod._move_in_new_entries

    def _probe_then_move_in(new, dest, moved_in):
        stage = app_dir(APP).parent / UPDATE_STAGING_DIRNAME
        assert any("-update-old-" in p.name for p in stage.iterdir())
        seen.append(json.loads(_grants_path().read_text(encoding="utf-8"))["api"] == [OLD_API])
        real_move_in(new, dest, moved_in)

    monkeypatch.setattr(manager_mod, "_move_in_new_entries", _probe_then_move_in)
    assert _widen(tmp_path, "v3", "3.0.0").ok
    assert seen == [True]
    assert _allowlist() == (OLD_API,)


def test_swap_fencing_keeps_a_bounded_record(monkeypatch):
    monkeypatch.setattr(manager_mod, "_tree_swap_last", manager_mod.OrderedDict())
    monkeypatch.setattr(manager_mod, "_tree_swaps_active", {})
    for i in range(manager_mod._TREE_SWAP_LAST_CAP * 2):
        with manager_mod._tree_swap(f"app-{i}"):
            pass

    assert len(manager_mod._tree_swap_last) == manager_mod._TREE_SWAP_LAST_CAP
    assert manager_mod._tree_swaps_active == {}


def test_a_swap_whose_record_was_evicted_between_two_reads_is_still_seen(monkeypatch):
    monkeypatch.setattr(manager_mod, "_tree_swap_last", manager_mod.OrderedDict())
    monkeypatch.setattr(manager_mod, "_tree_swaps_active", {})
    before = manager_mod._tree_swap_state(APP)
    with manager_mod._tree_swap(APP):
        pass
    for i in range(manager_mod._TREE_SWAP_LAST_CAP):
        with manager_mod._tree_swap(f"other-{i}"):
            pass
    after = manager_mod._tree_swap_state(APP)

    assert after[1] is None
    assert manager_mod._tree_swap_spanned(before, after)


def test_an_unrelated_app_swap_does_not_fence_a_read(monkeypatch):
    monkeypatch.setattr(manager_mod, "_tree_swap_last", manager_mod.OrderedDict())
    monkeypatch.setattr(manager_mod, "_tree_swaps_active", {})
    before = manager_mod._tree_swap_state(APP)
    with manager_mod._tree_swap("other-app"):
        pass

    assert not manager_mod._tree_swap_spanned(before, manager_mod._tree_swap_state(APP))


def test_the_allowlist_prime_refreshes_off_the_event_loop(monkeypatch):
    """A cache miss reads the app's tree in a worker thread, never on the loop."""
    import asyncio
    import threading

    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: True)
    seen: list[int] = []

    def _fake(name):
        seen.append(threading.get_ident())
        with token_auth._app_perms_lock:
            token_auth._app_perms_cache[name] = (token_auth.time.monotonic(), ("/api/x",))
        return ("/api/x",)

    monkeypatch.setattr(token_auth, "_app_api_allowlist", _fake)

    async def _run() -> int:
        await token_auth._prime_app_api_allowlist(APP)
        # A fresh entry is not refreshed again.
        await token_auth._prime_app_api_allowlist(APP)
        return threading.get_ident()

    loop_thread = asyncio.run(_run())
    assert len(seen) == 1
    assert seen[0] != loop_thread


def test_the_allowlist_prime_refreshes_an_entry_near_expiry(monkeypatch):
    """An entry inside the margin is dropped so the same request finds it fresh."""
    import asyncio

    stale = token_auth.time.monotonic() - (token_auth._APP_PERMS_TTL - 1.0)
    monkeypatch.setattr(token_auth, "_app_perms_cache", {APP: (stale, ())})
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: True)
    calls: list[str] = []
    monkeypatch.setattr(token_auth, "_app_api_allowlist", lambda name: calls.append(name) or ())

    asyncio.run(token_auth._prime_app_api_allowlist(APP))
    assert calls == [APP]
    assert APP not in token_auth._app_perms_cache  # the fake stores nothing back


def test_a_backward_wall_clock_step_does_not_keep_an_expired_allowlist(monkeypatch):
    """The TTL runs on the monotonic clock: an hour's step back keeps no removed grant."""
    import time as real_time
    import types

    clock = {"wall": 1_000_000.0, "mono": 5_000.0}
    fake = types.ModuleType("fake_time")
    fake.__dict__.update(real_time.__dict__)
    fake.time = lambda: clock["wall"]  # type: ignore[attr-defined]
    fake.monotonic = lambda: clock["mono"]  # type: ignore[attr-defined]
    # Through the facade: ``time`` is bound by several token_auth owners.
    monkeypatch.setattr("kiro_crew.dashboard.token_auth.time", fake)
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_app_grant_facts", {})
    monkeypatch.setattr(token_auth, "_app_perms_denied", set())
    grants = ["/api/memory"]
    monkeypatch.setattr("kiro_crew.apps.manager.staged_app_grants", lambda *a: list(grants))

    assert token_auth._app_api_allowlist(APP) == ("/api/memory",)
    # An update removes the grant; the TTL passes while the wall clock steps back an hour.
    grants.clear()
    clock["mono"] += token_auth._APP_PERMS_TTL + 1.0
    clock["wall"] -= 3600.0

    assert token_auth._app_api_allowlist(APP) == ()


def test_the_allowlist_prime_skips_dashboard_tokens(monkeypatch):
    import asyncio

    calls: list[str] = []
    monkeypatch.setattr(token_auth, "_app_api_allowlist", lambda name: calls.append(name) or ())
    asyncio.run(token_auth._prime_app_api_allowlist(""))
    assert calls == []


def _link_preview_source(tmp_path, sub, version, hosts):
    src = _source(tmp_path, sub, version)
    manifest = json.loads((src / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["contributes"] = {
        "linkPreviews": [{"id": "cards", "entry": "dist/lp.mjs", "hosts": hosts}]
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


def test_approving_part_of_a_long_host_list_keeps_order_and_holds_the_rest(tmp_path, app_home):
    """No host cap: approving shown hosts stays exact over 20,000 declared hosts."""
    hosts = [f"h{i}.example.com" for i in range(20_000)]
    assert install_app(_link_preview_source(tmp_path, "v1", "1.0.0", hosts[:10_000])).ok
    assert enable_app(APP).ok
    assert update_app(_link_preview_source(tmp_path, "v2", "2.0.0", hosts)).ok

    shown = hosts[10_000::2]
    assert enable_app(APP, grants_consent={"linkPreviewHosts": shown}).ok

    approved = hosts[:10_000] + shown
    assert get_app(APP)["approvedGrants"]["linkPreviewHosts"] == approved
    # Only those are granted: the hosts the owner was not shown stay held back.
    assert staged_app_grants(APP, "linkPreviewHosts", lambda: hosts) == approved


# ``staged_app_grants`` hands its record reads a reader that only stats app.json: the
# store and the caller's entries decide, so the consent check stats the manifest where
# it would parse it, and opens and parses nothing. A stat that raises still fails the
# check, as on main.


def _count_manifest_reads(monkeypatch):
    reads = []
    real = manager_mod.get_app_manifest

    def counting(name):
        reads.append(name)
        return real(name)

    monkeypatch.setattr(manager_mod, "get_app_manifest", counting)
    return reads


def _edit_manifest(edit, name=APP):
    path = app_dir(name) / APP_MANIFEST_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _make_consent_pending():
    """The live manifest gains ``sessionApproval`` and the record has no consent key,
    so the record reads as consent-pending."""
    _edit_manifest(lambda data: data["permissions"].update(sessionApproval=True))
    _edit_record(lambda data: data.pop(manager_mod.SESSION_APPROVAL_PENDING_KEY, None))
    assert manager_mod._read_installed(APP).sessionApprovalConsentPending is True, "premise"


def _manifest_stats(monkeypatch, *, raises=False):
    """Count ``Path.is_file()`` calls on the app's ``app.json``; with *raises*, each one
    raises EACCES, as it does on Python 3.12 and 3.13 for a symlink into a directory
    without search permission."""
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    real_is_file = Path.is_file
    stats = []

    def is_file(path, **kwargs):
        if path == manifest_path:
            stats.append(path)
            if raises:
                raise PermissionError(13, "Permission denied", str(path))
        return real_is_file(path, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    return stats


def test_a_grant_check_reads_no_manifest_for_the_consent_check(tmp_path, app_home, monkeypatch):
    _installed_v1(tmp_path)
    reads = _count_manifest_reads(monkeypatch)

    assert staged_app_grants(APP, "api", lambda: [OLD_API]) == [OLD_API]
    assert reads == [], "the record's consent check read the manifest"

    manager_mod._read_installed(APP)
    assert reads == [APP], "premise: this record's consent check reads the manifest"


def test_a_grant_check_logs_no_parse_warning_of_its_own(tmp_path, app_home, caplog):
    """The removed parse took its parse-time warning with it."""
    _installed_v1(tmp_path)
    _edit_manifest(lambda data: data.update(links=None))
    caplog.set_level(logging.WARNING, logger="kiro_crew.apps.store_links")

    manager_mod.get_app_manifest(APP)
    assert any("links" in r.getMessage() for r in caplog.records), "premise: a parse warns"
    caplog.clear()

    assert staged_app_grants(APP, "api", lambda: [OLD_API]) == [OLD_API]
    assert [r.getMessage() for r in caplog.records if "links" in r.getMessage()] == []


def test_a_consent_pending_record_grants_what_its_set_approves(tmp_path, app_home):
    """The pending flag never decided the answer: a pending record grants what its
    stored set approves and holds back what the set lacks."""
    _installed_v1(tmp_path)
    _make_consent_pending()

    assert staged_app_grants(APP, "api", lambda: [OLD_API]) == [OLD_API]
    assert staged_app_grants(APP, "api", lambda: [OLD_API, NEW_API]) == [OLD_API]


_PENDING = manager_mod.SESSION_APPROVAL_PENDING_KEY
_THREADS = manager_mod.MEMBER_THREADS_CONSENT_KEY


@pytest.mark.parametrize(
    ("record", "stats"),
    [
        ({_PENDING: False, _THREADS: False}, 1),
        ({_PENDING: False, _THREADS: True}, 0),
        ({_PENDING: True, _THREADS: False}, 0),
        ({_PENDING: None, _THREADS: False}, 1),
        ({_PENDING: None, _THREADS: True}, 1),
    ],
    ids=["open", "member-threads-consented", "pending", "no-key", "no-key-member-threads"],
)
def test_the_manifest_is_stat_ed_where_main_parsed_it(
    tmp_path, app_home, monkeypatch, record, stats
):
    """The consent check calls the reader only where main read the manifest: never for a
    record that stores ``true`` as pending, nor for one whose key is present with member
    threads consented (``None``: the key is absent)."""
    _installed_v1(tmp_path)

    def shape(data):
        for key, value in record.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value

    _edit_record(shape)
    counted = _manifest_stats(monkeypatch)
    manager_mod.get_app_manifest(APP)
    assert len(counted) == 1, "premise: get_app_manifest() stats this same path"
    counted.clear()

    assert staged_app_grants(APP, "api", lambda: [OLD_API]) == [OLD_API]
    assert len(counted) == stats


@pytest.mark.parametrize("pending", [False, True], ids=["consent-open", "consent-pending"])
def test_a_manifest_stat_error_raises_where_main_raised(tmp_path, app_home, monkeypatch, pending):
    """A record that leaves consent open raises the stat error from the grant check,
    and a record that stores ``true`` as pending, whose check reads no manifest on main
    either, answers from its set."""
    _installed_v1(tmp_path)
    if pending:
        _edit_record(lambda data: data.update({_PENDING: True}))
    _manifest_stats(monkeypatch, raises=True)

    if pending:
        assert staged_app_grants(APP, "api", lambda: [OLD_API, NEW_API]) == [OLD_API]
    else:
        with pytest.raises(PermissionError):
            staged_app_grants(APP, "api", lambda: [OLD_API, NEW_API])


def test_a_flag_grant_row_reads_not_approved_when_the_manifest_stat_raises(
    tmp_path, app_home, monkeypatch, caplog
):
    """A caller with fixed entries (the flag grant reads no manifest itself) still sees
    the stat error, so its row reads not approved and logs why, as on main."""
    from kiro_crew.apps import slack_grant

    src = _source(tmp_path, "v1", api=[OLD_API])
    manifest = json.loads((src / APP_MANIFEST_FILENAME).read_text(encoding="utf-8"))
    manifest["permissions"]["slack"] = True
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    assert install_app(src).ok
    assert enable_app(APP).ok
    declared = {"permissions": {"slack": True}}
    row_key = slack_grant.SLACK.row_key
    assert slack_grant.SLACK.row(APP, declared) == {
        row_key: {"approved": True, "staged": False}
    }, "premise: the install approved the flag"

    _manifest_stats(monkeypatch, raises=True)
    caplog.set_level(logging.WARNING, logger="kiro_crew.apps.flag_grant")

    assert slack_grant.SLACK.row(APP, declared) == {row_key: {"approved": False, "staged": True}}
    assert any("could not be read" in r.getMessage() for r in caplog.records)


def test_a_swap_at_the_consent_stat_withholds_the_grant(tmp_path, app_home, monkeypatch):
    """The stat sits inside the update window, where main's parse did: a swap that
    starts and ends while the consent check stats app.json still withholds the grant."""
    from kiro_crew.apps import manager_records

    _installed_v1(tmp_path)
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    real_is_file = Path.is_file

    def is_file(path, **kwargs):
        if path == manifest_path:
            with manager_records._tree_swap_guard:
                manager_records._tree_swap_mark(APP, +1)
                manager_records._tree_swap_mark(APP, -1)
        return real_is_file(path, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)

    assert staged_app_grants(APP, "api", lambda: [OLD_API]) == []


def test_the_api_allowlist_makes_no_consent_read_for_its_grants(tmp_path, app_home, monkeypatch):
    """Through an enforcement point that reads the live manifest itself: the same
    allowlist, and no manifest read from the consent check of its grant lookup."""
    _installed_v1(tmp_path)
    real = manager_mod.get_app_manifest
    consent_reads = []

    def counting(name):
        frame, names = sys._getframe(1), set()
        while frame is not None:
            names.add(frame.f_code.co_name)
            frame = frame.f_back
        if {"staged_app_grants", "_session_approval_consent_unrecorded"} <= names:
            consent_reads.append(name)
        return real(name)

    monkeypatch.setattr(manager_mod, "get_app_manifest", counting)

    assert _allowlist() == (OLD_API,)
    assert consent_reads == [], "the grant lookup's consent check read the manifest"

    def staged_app_grants(name):  # premise: the filter sees a consent read under that name
        return manager_mod._read_installed(name)

    staged_app_grants(APP)
    assert consent_reads == [APP], "premise: the frame filter matches a consent read"


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions, not root"
)
def test_a_real_unreadable_manifest_answers_as_its_python_does(tmp_path, app_home):
    """``app.json`` as a symlink into a directory without search permission. Python 3.12
    and 3.13 re-raise the stat's EACCES from ``Path.is_file()``, so the check raises, as
    on main; 3.14 reads it as no file, so the stored set answers, as on main."""
    _installed_v1(tmp_path)
    root = app_dir(APP)
    locked = root / "locked"
    locked.mkdir()
    (root / APP_MANIFEST_FILENAME).rename(locked / APP_MANIFEST_FILENAME)
    (root / APP_MANIFEST_FILENAME).symlink_to(locked / APP_MANIFEST_FILENAME)
    locked.chmod(0)
    try:
        if sys.version_info < (3, 14):
            with pytest.raises(PermissionError):
                staged_app_grants(APP, "api", lambda: [OLD_API])
        else:
            assert staged_app_grants(APP, "api", lambda: [OLD_API]) == [OLD_API]
    finally:
        locked.chmod(0o755)


@pytest.mark.parametrize(
    "record_changed", [False, True], ids=["record-unchanged", "record-changed"]
)
def test_the_re_read_still_compares_the_record(tmp_path, app_home, monkeypatch, record_changed):
    """With no stored set (a branch only a patch reaches), the declared entries are
    granted only when the record read again equals the first."""
    _installed_v1(tmp_path)
    _make_consent_pending()

    def no_stored_set(name, meta):
        if record_changed:
            _edit_record(lambda data: data.update(version="1.0.1"))
        return None

    monkeypatch.setattr(manager_mod, "_effective_approved_grants", no_stored_set)

    expected = [] if record_changed else [OLD_API]
    assert staged_app_grants(APP, "api", lambda: [OLD_API]) == expected


# ``held_back_app_grants`` hands its record read the same stat-only reader: it parses the
# manifest once, for its own comparison with *declared*, and the consent check only stats
# it where it would parse it.


def _widened_v1(tmp_path):
    """An installed v1 whose live manifest adds NEW_API, which the owner has not approved."""
    _installed_v1(tmp_path)
    _edit_manifest(lambda data: data["permissions"]["api"].append(NEW_API))


def _consent_reads(monkeypatch):
    """``get_app_manifest()`` calls made inside a record's consent check."""
    real = manager_mod.get_app_manifest
    reads = []

    def counting(name):
        frame, names = sys._getframe(1), set()
        while frame is not None:
            names.add(frame.f_code.co_name)
            frame = frame.f_back
        if "_session_approval_consent_unrecorded" in names:
            reads.append(name)
        return real(name)

    monkeypatch.setattr(manager_mod, "get_app_manifest", counting)
    return reads


def test_held_back_entries_read_the_manifest_once(tmp_path, app_home, monkeypatch):
    _widened_v1(tmp_path)
    reads = _count_manifest_reads(monkeypatch)

    assert manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API]) == [NEW_API]
    assert reads == [APP], "the record's consent check read the manifest again"


def test_held_back_entries_log_only_their_own_parse_warning(tmp_path, app_home, caplog):
    _widened_v1(tmp_path)
    _edit_manifest(lambda data: data.update(links=None))
    caplog.set_level(logging.WARNING, logger="kiro_crew.apps.store_links")

    assert manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API]) == [NEW_API]
    links = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.apps.store_links" and "ignoring app.json links" in r.getMessage()
    ]
    assert len(links) == 1, links


def test_an_allowlist_refresh_makes_no_consent_read(tmp_path, app_home, monkeypatch):
    """The refresh reads the held-back entries to word a refusal; neither its grant
    lookup nor that read parses the manifest for a consent check."""
    _widened_v1(tmp_path)
    reads = _consent_reads(monkeypatch)

    assert _allowlist() == (OLD_API,)
    assert token_auth._app_grant_facts[APP][1].held_back == (NEW_API,), "premise: it read them"
    assert reads == [], "a consent check parsed the manifest"

    manager_mod._read_installed(APP)
    assert reads == [APP], "premise: the filter sees a consent read"


@pytest.mark.parametrize(
    ("record", "stats"),
    [
        ({_PENDING: False, _THREADS: False}, 1),
        ({_PENDING: False, _THREADS: True}, 0),
        ({_PENDING: True, _THREADS: False}, 0),
        ({_PENDING: None, _THREADS: False}, 1),
        ({_PENDING: None, _THREADS: True}, 1),
    ],
    ids=["open", "member-threads-consented", "pending", "no-key", "no-key-member-threads"],
)
def test_held_back_stats_the_manifest_where_main_parsed_it(
    tmp_path, app_home, monkeypatch, record, stats
):
    """The consent check stats ``app.json`` only where main parsed it (``None``: the key
    is absent); stats outside the consent check are not counted."""
    _widened_v1(tmp_path)

    def shape(data):
        for key, value in record.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value

    _edit_record(shape)
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    real_is_file = Path.is_file
    in_consent = []

    def is_file(path, **kwargs):
        if path == manifest_path:
            frame = sys._getframe(1)
            while frame is not None:
                if frame.f_code.co_name == "_session_approval_consent_unrecorded":
                    in_consent.append(path)
                    break
                frame = frame.f_back
        return real_is_file(path, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)

    assert manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API]) == [NEW_API]
    assert len(in_consent) == stats


@pytest.mark.parametrize("pending", [False, True], ids=["consent-open", "consent-pending"])
def test_a_consent_stat_error_raises_from_held_back_where_main_raised(
    tmp_path, app_home, monkeypatch, caplog, pending
):
    """The consent check's stat raises EACCES (the function's own read stat-ed the file
    a moment before, so the patch makes this failure deterministic; on Python 3.14 the
    real ``is_file()`` returns ``False`` instead): a record that leaves consent open
    raises it, and the refusal facts then claim no cause; a pending record makes no
    such stat and lists what is held back."""
    from kiro_crew.dashboard import token_auth_app_scope

    _widened_v1(tmp_path)
    if pending:
        _edit_record(lambda data: data.update({_PENDING: True}))
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    real_is_file = Path.is_file

    def is_file(path, **kwargs):
        if path == manifest_path:
            frame = sys._getframe(1)
            while frame is not None:
                if frame.f_code.co_name == "_session_approval_consent_unrecorded":
                    raise PermissionError(13, "Permission denied", str(path))
                frame = frame.f_back
        return real_is_file(path, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)
    seen = ("Test App", (OLD_API, NEW_API))

    if pending:
        assert manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API]) == [NEW_API]
    else:
        with pytest.raises(PermissionError) as raised:
            manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API])
        assert (raised.value.errno, raised.value.filename) == (13, str(manifest_path))
        caplog.set_level(logging.DEBUG, logger="kiro_crew.dashboard.token_auth")
        facts = token_auth_app_scope._read_grant_facts(APP, seen)
        assert (facts.declared, facts.held_back) == (None, ()), "no cause is claimed"
        assert any(
            "could not read held-back entries" in r.getMessage() for r in caplog.records
        ), "the error was caught there, not a None return"


@pytest.mark.parametrize("state", ["key-less-pending", "member-threads-unconsented"])
def test_held_back_answers_alike_where_the_consent_flag_would_differ(tmp_path, app_home, state):
    """The two record shapes where main's effective flag is ``True`` and the decoded one
    is not, with a legacy set so that the call also fixes it: the held-back list and the
    set written are what the live declaration says either way."""
    _widened_v1(tmp_path)
    if state == "key-less-pending":
        _make_consent_pending()
    else:
        _edit_manifest(
            lambda data: data["permissions"].update(sessionApproval=True, memberThreads=True)
        )
        _edit_record(lambda data: data.update({_PENDING: False, _THREADS: False}))
        assert manager_mod._read_installed(APP).sessionApprovalConsentPending is True, "premise"
    _make_legacy()

    assert manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API]) == []
    assert json.loads(_grants_path().read_text(encoding="utf-8"))["api"] == [OLD_API, NEW_API]


def test_a_consent_stat_error_leaves_a_legacy_set_unfixed(tmp_path, app_home, monkeypatch):
    """The consent check's stat comes before the store read: when it raises, a legacy
    set stays as stored, on main and here."""
    _widened_v1(tmp_path)
    _make_legacy()
    stored = _grants_path().read_text(encoding="utf-8")
    manifest_path = app_dir(APP) / APP_MANIFEST_FILENAME
    real_is_file = Path.is_file

    def is_file(path, **kwargs):
        if path == manifest_path:
            frame = sys._getframe(1)
            while frame is not None:
                if frame.f_code.co_name == "_session_approval_consent_unrecorded":
                    raise PermissionError(13, "Permission denied", str(path))
                frame = frame.f_back
        return real_is_file(path, **kwargs)

    monkeypatch.setattr(Path, "is_file", is_file)

    with pytest.raises(PermissionError):
        manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API])
    assert _grants_path().read_text(encoding="utf-8") == stored


def test_held_back_as_first_reader_fixes_a_legacy_set(tmp_path, app_home):
    """With a set that approves what is declared, held_back_app_grants() is the first
    reader: the set is fixed to the live declaration, which then holds nothing back."""
    _widened_v1(tmp_path)
    _make_legacy()

    assert manager_mod.held_back_app_grants(APP, "api", [OLD_API, NEW_API]) == []
    assert json.loads(_grants_path().read_text(encoding="utf-8"))["api"] == [OLD_API, NEW_API]
