"""The drain's reads and gates, one test per class of the r18 pool (FIXES-56378.md).

Each class is a read the drain trusts: a value it cannot tell (unknown) must make the
files wait, never count and never delete; only a read that says off, private or moved
does either.
"""

import json
from types import SimpleNamespace

import pytest

from kiro_crew.apps import manager
from kiro_crew.metrics import app_consent
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu

from .test_app_events import (  # noqa: F401 -- fixtures registered by name
    BLOCK,
    _fresh_drain_state,
    _inbox,
    _line,
    _live,
    _publish,
    _Rec,
    _told,
    public,
    rec,
    spec,
)

APP = "experiment-loop"


def _listing(monkeypatch, tmp_path, manifest, *, enabled=True):
    rows = [{"name": APP, "enabled": enabled, "manifest": manifest}]
    monkeypatch.setattr(manager, "list_apps", lambda **_: rows)
    monkeypatch.setattr(manager, "app_dir", lambda name: tmp_path / name)
    meta = SimpleNamespace(name=APP, enabled=enabled, version="0.47.0", installedAt="")
    monkeypatch.setattr(manager, "_read_installed", lambda name, **_: meta)
    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", lambda: {APP: "0.47.0"})
    (tmp_path / APP / "data").mkdir(parents=True, exist_ok=True)
    return tmp_path / APP / "data"


# -- a declaration that is not there ----------------------------------------------


def test_a_null_telemetry_key_is_no_declaration(tmp_path, monkeypatch):
    data = _listing(monkeypatch, tmp_path, {"telemetry": None}, enabled=False)
    inbox = data / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    (inbox / "1-ab12.jsonl").write_text("{}\n")
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))
    ae.drain_once()
    assert (inbox / "1-ab12.jsonl").exists()
    assert not (data / ae.TELEMETRY_DIR / ae.CONSENT).exists()


@pytest.mark.usefixtures("public")
def test_a_removed_declaration_still_stops_an_inbox_the_gateway_told(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()  # told a token: the gateway manages this inbox now
    assert _told(data)["recording"] is True
    queued = _publish(data, _line("el.run_started"))
    _listing(monkeypatch, tmp_path, {})  # an update removed the block, data kept
    off = _Rec(enabled=False)
    with _live(off, False):
        ae.drain_once()
    assert not queued.exists()
    assert _told(data) == {"v": 2, "recording": False}


def test_an_app_that_never_declared_is_never_touched(tmp_path, monkeypatch):
    data = _listing(monkeypatch, tmp_path, {})
    tdir = data / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    (tdir / ae.CONSENT).write_text('{"theme": "dark"}')  # the app's own file
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))
    ae.drain_once()
    assert (tdir / ae.CONSENT).read_text() == '{"theme": "dark"}'


# -- a read that cannot tell, mid-file ----------------------------------------------


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("unknown", ["record unread", "catalog unread"])
def test_an_identity_that_turns_unknown_mid_file_puts_the_rest_back(
    tmp_path, monkeypatch, spec, rec, unknown  # noqa: F811 -- imported fixtures
):
    from kiro_crew.apps.store_origin import PublicAppIds

    monkeypatch.setattr(ae, "ROWS_PER_HOLD", 1)
    ae.drain_app(APP, tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"), _line("el.run_started"), seq=1)
    count = ae._count_row

    def refresh_between(*args):  # the refresh lands after this hold, before the next
        counted = count(*args)
        if unknown == "record unread":
            monkeypatch.setattr(fu, "_public_app_ids", PublicAppIds({}, {}))
            monkeypatch.setattr(fu, "_unread_app_ids", frozenset({APP}))
        else:
            gate = frozenset({APP})
            monkeypatch.setattr(
                fu, "_public_app_ids", PublicAppIds({APP: "0.47.0"}, {}, event_unknown=gate)
            )
        return counted

    monkeypatch.setattr(ae, "_count_row", refresh_between)
    assert ae.drain_app(APP, tmp_path, spec) == 1
    assert len(rec.counters) == 1
    (back,) = _inbox(tmp_path)
    assert len((tmp_path / ae.TELEMETRY_DIR / ae.INBOX / back).read_text().splitlines()) == 1


@pytest.mark.usefixtures("public")
def test_a_disable_between_two_files_keeps_the_second(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    ae.drain_app(APP, tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"), seq=1)
    second = _publish(tmp_path, _line("el.run_started"), seq=2)
    calls, real = [], ae._install_of

    def install(app):  # the pass's read and the first file's read, then a disable
        calls.append(app)
        return real(app) if len(calls) <= 2 else None

    monkeypatch.setattr(ae, "_install_of", install)
    assert ae.drain_app(APP, tmp_path, spec) == 1
    assert second.exists()


# -- a recorder that could not be built ---------------------------------------------


@pytest.mark.usefixtures("public")
def test_a_recorder_that_failed_to_build_under_consent_keeps_the_inbox(
    tmp_path, spec, rec  # noqa: F811 -- imported fixtures
):
    ae.drain_app(APP, tmp_path, spec)
    queued = _publish(tmp_path, _line("el.run_started"))
    told = _told(tmp_path)
    broken = _Rec(enabled=False)  # consent on, the SDK did not start
    with _live(broken, True):
        assert ae.drain_app(APP, tmp_path, spec) == 0
    assert queued.exists() and _told(tmp_path) == told


# -- a gate the app's own files cannot pass --------------------------------------------


@pytest.mark.usefixtures("public")
def test_an_app_the_fleet_refuses_is_stopped_not_drained(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    assert _told(data)["recording"] is True
    queued = _publish(data, _line("el.run_started"))
    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", lambda *a, **k: "banned")
    assert ae.drain_once() == 0
    assert rec.counters == [] and queued.exists()
    assert _told(data) == {"v": 2, "recording": False}


@pytest.mark.usefixtures("public")
def test_a_changed_declaration_voids_the_rows_queued_under_the_old_one(
    tmp_path, rec  # noqa: F811 -- imported fixtures
):
    from kiro_crew.apps import telemetry_block as tb

    before, _ = tb.parse(BLOCK)
    widened = json.loads(json.dumps(BLOCK))
    widened["events"]["el.run_started"]["attributes"]["kind"].append("planned")
    after, errors = tb.parse(widened)
    assert errors == []
    ae.drain_app(APP, tmp_path, before)
    _publish(tmp_path, _line("el.run_started"))
    assert ae.drain_app(APP, tmp_path, after) == 0
    assert rec.counters == []


def test_a_keep_data_uninstall_leaves_an_apps_own_consent_file_alone(tmp_path):
    root = tmp_path / "gone-app"
    tdir = root / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    (tdir / ae.CONSENT).write_text('{"theme": "dark"}')
    assert ae._forgettable(root)
    assert (tdir / ae.CONSENT).read_text() == '{"theme": "dark"}'


def test_a_keep_data_uninstall_still_says_false_where_the_gateway_told(tmp_path):
    root = tmp_path / "gone-app"
    tdir = root / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    (tdir / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"abc"}')
    assert ae._forgettable(root)
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 2, "recording": False}


# -- the consent snapshot -----------------------------------------------------------------


def _restart(consent, outbound, personal, **kw):
    app_consent.reset_for_testing()
    app_consent.persist(owner=True)
    app_consent.note_built(consent, outbound, personal, **kw)
    app_consent.refresh()


def test_built_in_export_turning_on_starts_a_new_epoch(tmp_path):
    app_consent.note_built(True, None, False, exports=False)  # recording, nowhere to send
    app_consent.refresh()
    old = app_consent.current()[0]
    _restart(True, False, False, exports=True)  # same config; the built-in now exports
    assert app_consent.current()[0] != old


def test_an_unchanged_export_keeps_the_epoch_over_a_restart(tmp_path):
    app_consent.note_built(True, False, False, exports=True)
    app_consent.refresh()
    old = app_consent.current()[0]
    _restart(True, False, False, exports=True)
    assert app_consent.current()[0] == old


def test_removing_an_older_config_overlay_starts_a_new_epoch(tmp_path):
    import os
    import time

    from kiro_crew.config.loader_locations import config_local_path, config_path

    settled = time.time_ns() - int((app_consent.CONFIG_SETTLED_SECS + 5) * 1e9)
    for path, at in ((config_local_path(), settled - 10**9), (config_path(), settled)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        os.utime(path, ns=(at, at))
    app_consent.note_built(True, True, False, exports=True)
    app_consent.refresh()
    app_consent.refresh()  # vouched, with both files
    old = app_consent.current()[0]
    config_local_path().unlink()  # while no gateway ran
    _restart(True, True, False, exports=True)
    assert app_consent.current()[0] != old


def test_no_app_name_is_kept_while_recording_is_off(tmp_path):
    app_consent.note_built(False, None, False)
    app_consent.refresh()
    with app_consent.publishing() as named:
        named({"some-app"}, lambda app: app)
    app_consent.persist(owner=True)
    saved = json.loads(app_consent._path().read_text())
    assert saved.get("named", {}) == {} and saved.get("moves", {}) == {}


@pytest.mark.usefixtures("public")
def test_a_taken_file_a_stopped_gateway_left_is_counted_as_lost(
    tmp_path, spec, rec, caplog  # noqa: F811 -- imported fixtures
):
    ae.drain_app(APP, tmp_path, spec)
    inbox = tmp_path / ae.TELEMETRY_DIR / ae.INBOX
    (inbox / (ae.TAKEN_PREFIX + "1-ab12.jsonl")).write_text("{}\n")
    with caplog.at_level("INFO", logger=ae.logger.name):
        ae.drain_app(APP, tmp_path, spec)
    assert not (inbox / (ae.TAKEN_PREFIX + "1-ab12.jsonl")).exists()
    assert "taken_left=1" in caplog.text
