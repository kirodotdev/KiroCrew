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
from kiro_crew.testing.links import make_dir_link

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
    own = SimpleNamespace(extra=dict(manifest))  # the folder's own app.json says the same
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: own)
    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", lambda: {APP: "0.47.0"})
    (tmp_path / APP / "data").mkdir(parents=True, exist_ok=True)
    return tmp_path / APP / "data"


# -- a declaration that is not there ----------------------------------------------


@pytest.mark.parametrize(
    "listed",
    [{"telemetry": None}, {"telemetry": BLOCK}],
    ids=["listing null: never read from its folder", "own app.json null under a declaring listing"],
)
def test_a_null_telemetry_key_is_no_declaration(tmp_path, monkeypatch, listed):
    """``null`` declares nothing: a listing's null skips the folder read, and the folder's
    own ``app.json`` null under a declaring listing reaches the ``block is None`` skip."""
    data = _listing(monkeypatch, tmp_path, listed, enabled=False)
    monkeypatch.setattr(
        manager, "get_app_manifest", lambda name: SimpleNamespace(extra={"telemetry": None})
    )
    inbox = data / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    (inbox / "1-ab12.jsonl").write_text("{}\n")
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))
    ae.drain_once()
    assert (inbox / "1-ab12.jsonl").exists()
    assert not (data / ae.TELEMETRY_DIR / ae.CONSENT).exists()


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


@pytest.mark.parametrize(
    "body", ['{"v":2,"recording":true}', '{"v":2,"recording":false,"epoch":"x"}']
)
def test_a_consent_file_the_gateway_never_writes_is_left_alone(tmp_path, body):
    """The gateway writes ``true`` only with the token it told, ``false`` only without one."""
    root = tmp_path / "gone-app"
    tdir = root / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    (tdir / ae.CONSENT).write_text(body)
    assert ae._forgettable(root)
    assert (tdir / ae.CONSENT).read_text() == body


def test_a_keep_data_uninstall_still_says_false_where_the_gateway_told(tmp_path):
    root = tmp_path / "gone-app"
    tdir = root / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    (tdir / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"abc"}')
    assert ae._forgettable(root)
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 2, "recording": False}


# -- the consent snapshot -----------------------------------------------------------------


def test_a_removed_declaration_leaves_the_inbox_alone(tmp_path, monkeypatch):
    data = _listing(monkeypatch, tmp_path, {})  # an update removed the block, data kept
    tdir = data / ae.TELEMETRY_DIR
    (tdir / ae.INBOX).mkdir(parents=True)
    (tdir / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"abc"}')
    queued = tdir / ae.INBOX / "1-ab12.jsonl"
    queued.write_text("{}\n")
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))
    ae.drain_once()  # known limit: never counted, never touched
    assert queued.exists()


@pytest.mark.usefixtures("public")
def test_admission_and_the_declaration_come_from_one_manifest_read(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    _listing(monkeypatch, tmp_path, {"telemetry": {"events": {"other.event": {}}}})
    own = SimpleNamespace(extra={"telemetry": BLOCK})
    seen = []
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: own)
    monkeypatch.setattr(
        "kiro_crew.apps.admission.app_admission_denied",
        lambda name, manifest=None, **_: seen.append(manifest),
    )
    specs = []
    monkeypatch.setattr(ae, "drain_app", lambda name, data, sp, **_: specs.append(sp) or 0)
    ae.drain_once()
    assert seen == [own] and specs == [spec]


@pytest.mark.usefixtures("public")
def test_an_identity_that_turns_unknown_before_the_wipe_keeps_the_files(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    from kiro_crew.apps.store_origin import PublicAppIds

    ae.drain_app(APP, tmp_path, spec)
    queued = _publish(tmp_path, _line("el.run_started"))
    known = fu.app_identity_known

    def then_unread(app):  # the pass reads it known; a refresh lands right after
        answer = known(app)
        monkeypatch.setattr(fu, "_public_app_ids", PublicAppIds({}, {}))
        monkeypatch.setattr(fu, "_unread_app_ids", frozenset({APP}))
        monkeypatch.setattr(fu, "app_identity_known", known)
        return answer

    monkeypatch.setattr(fu, "app_identity_known", then_unread)
    assert ae.drain_app(APP, tmp_path, spec) == 0
    assert queued.exists()


def _restart(consent, outbound, personal, **kw):
    app_consent.reset_for_testing()
    app_consent.persist(owner=True)
    app_consent.note_built(consent, outbound, personal, **kw)
    app_consent.refresh()


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (("", None), ("builtin@kiro", False)),  # the built-in destination starts exporting
        (("a@collector-a", True), ("b@collector-b", True)),  # the fleet swaps the collector
    ],
    ids=["built-in-turns-on", "collector-swapped"],
)
def test_where_export_goes_moving_starts_a_new_epoch(tmp_path, before, after):
    app_consent.note_built(True, before[1], False, exports=before[0])
    app_consent.refresh()
    old = app_consent.current()[0]
    _restart(True, after[1], False, exports=after[0])  # same config files
    assert app_consent.current()[0] != old


def test_an_unchanged_export_keeps_the_epoch_over_a_restart(tmp_path):
    app_consent.note_built(True, False, False, exports="builtin@kiro")
    app_consent.refresh()
    old = app_consent.current()[0]
    _restart(True, False, False, exports="builtin@kiro")
    assert app_consent.current()[0] == old


def test_a_build_that_failed_carries_the_snapshot_a_good_one_would(tmp_path, monkeypatch):
    from kiro_crew.metrics import personal_app_ids, provider

    from .test_provider import _patch_config

    provider.reset_for_testing()
    _patch_config(monkeypatch, enabled=True, local_dir=str(tmp_path))
    monkeypatch.setattr(personal_app_ids, "wanted_by", lambda cfg, destinations: True)

    def boom(*_a, **_k):
        raise RuntimeError("meter provider init failed")

    monkeypatch.setattr(provider, "MeterProvider", boom)
    try:
        built = provider._build_recorder()
    finally:
        provider.reset_for_testing()
    assert built.recorder.enabled is False
    assert built.personal_ids is True  # a recovery then compares the same snapshot


def test_removing_an_older_config_overlay_starts_a_new_epoch(tmp_path):
    import os
    import time

    from kiro_crew.config.loader_locations import config_local_path, config_path

    settled = time.time_ns() - int((app_consent.CONFIG_SETTLED_SECS + 5) * 1e9)
    for path, at in ((config_local_path(), settled - 10**9), (config_path(), settled)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        os.utime(path, ns=(at, at))
    app_consent.note_built(True, True, False, exports="a@collector-a")
    app_consent.refresh()
    app_consent.refresh()  # vouched, with both files
    old = app_consent.current()[0]
    config_local_path().unlink()  # while no gateway ran
    _restart(True, True, False, exports="a@collector-a")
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


@pytest.mark.usefixtures("public")
def test_a_taken_file_already_gone_is_not_counted_as_lost(
    tmp_path, spec, rec, caplog, monkeypatch  # noqa: F811 -- imported fixtures
):
    ae.drain_app(APP, tmp_path, spec)
    inbox = tmp_path / ae.TELEMETRY_DIR / ae.INBOX
    (inbox / (ae.TAKEN_PREFIX + "1-ab12.jsonl")).write_text("{}\n")

    def gone(self, name):
        raise FileNotFoundError(name)  # another pass removed it between listing and delete

    monkeypatch.setattr(ae._Folder, "unlink", gone)
    with caplog.at_level("INFO", logger=ae.logger.name):
        ae.drain_app(APP, tmp_path, spec)
    assert "taken_left" not in caplog.text


def test_a_consent_file_that_does_not_read_keeps_a_removed_apps_name(tmp_path, monkeypatch):
    root = tmp_path / "gone-app"
    tdir = root / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    (tdir / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"abc"}')

    def locked(*_a, **_k):
        raise PermissionError(13, "locked")

    monkeypatch.setattr(ae, "_read", locked)
    assert not ae._forgettable(root)  # cannot tell whose file it is: the name stays


@pytest.mark.usefixtures("public")
def test_an_admission_that_does_not_read_still_holds_the_queue_cap(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 1)
    first = _publish(data, _line("el.run_started"), seq=1)
    second = _publish(data, _line("el.run_started"), seq=2)

    def unread(*_a, **_k):
        raise OSError(5, "policy unreadable")

    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", unread)
    assert ae.drain_once() == 0 and rec.counters == []
    assert first.exists() and not second.exists()  # the newest past the cap goes


def test_a_link_at_a_removed_apps_consent_file_lets_its_name_go(tmp_path):
    root = tmp_path / "gone-app"
    tdir = root / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    other = tmp_path / "elsewhere"
    other.mkdir()
    make_dir_link(tdir / ae.CONSENT, other)  # a link (a junction on Windows): never a file
    assert ae._forgettable(root)


@pytest.mark.usefixtures("public")
def test_an_inbox_held_for_an_unread_admission_keeps_its_stray_marks(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    stray = data / ae.TELEMETRY_DIR / ae.INBOX / "junk.tmp"
    stray.write_text("x")

    def unread(*_a, **_k):
        raise OSError(5, "policy unreadable")

    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", unread)
    ae.drain_once()  # sees the stray once
    ae.drain_once()  # a second sighting removes it
    assert not stray.exists()


# -- loop 2: what a stopped or unread app keeps --------------------------------------


@pytest.mark.usefixtures("public")
def test_a_stopped_app_keeps_its_inbox_under_the_queue_cap(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK}, enabled=False)
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 2)
    for seq in range(1, 5):
        _publish(data, _line("el.run_started"), seq=seq)
    monkeypatch.setattr(ae, "_recording_off", lambda: False)
    assert ae.drain_once() == 0
    assert _inbox(data) == ["1-ab12.jsonl", "2-ab12.jsonl"]
    assert _told(data) == {"v": 2, "recording": False}


@pytest.mark.usefixtures("public")
def test_an_unread_manifest_holds_the_files_never_the_listings_copy(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: None)
    queued = _publish(data, _line("el.run_started"))
    assert ae.drain_once() == 0
    assert rec.counters == [] and queued.exists()
    assert not (data / ae.TELEMETRY_DIR / ae.CONSENT).exists()


@pytest.mark.usefixtures("public")
def test_a_failed_personal_id_read_does_not_hold_a_public_app(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    """A public app's name never depends on the personal ids, so their read failing leaves
    its rows counted; a personal app's identity stays unknown."""
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_app_ids_filled", False)  # the read failed
    assert fu.app_identity_known(APP) is True
    assert fu.app_identity_known("someone-else") is False
    ae.drain_app(APP, tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    assert ae.drain_app(APP, tmp_path, spec) == 1


@pytest.mark.usefixtures("public")
def test_a_stopped_app_keeps_its_stray_marks(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    ae.drain_once()
    stray = data / ae.TELEMETRY_DIR / ae.INBOX / "junk.tmp"
    stray.write_text("x")
    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", lambda *a, **k: "banned")
    monkeypatch.setattr(ae, "_recording_off", lambda: False)
    ae.drain_once()  # sees the stray once
    ae.drain_once()  # a second sighting removes it
    assert not stray.exists()


@pytest.mark.usefixtures("public")
def test_an_unread_manifest_leaves_the_folder_untouched(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    """Whether the app declared the inbox at all is unknown: no cap, no stray removal."""
    data = _listing(monkeypatch, tmp_path, {})
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: None)
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 1)
    inbox = data / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    kept = [inbox / "junk.tmp", inbox / "1-ab12.jsonl", inbox / "2-ab12.jsonl"]
    for path in kept:
        path.write_text("{}\n")
    ae.drain_once()
    ae.drain_once()
    assert all(path.exists() for path in kept)


@pytest.mark.usefixtures("public")
def test_the_names_are_read_before_the_first_app_its_own_manifest_declares(
    tmp_path, monkeypatch, spec, rec  # noqa: F811 -- imported fixtures
):
    """The listing's copy declared nothing (a read that failed), the app's own ``app.json``
    does: the app labels are still read first, and a failed read drains nothing."""
    _listing(monkeypatch, tmp_path, {})
    monkeypatch.setattr(
        manager, "get_app_manifest", lambda name: SimpleNamespace(extra={"telemetry": BLOCK})
    )
    calls = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: calls.append(1))  # None: failed
    drained = []
    monkeypatch.setattr(ae, "drain_app", lambda *a, **k: drained.append(a) or 0)
    assert ae.drain_once() == 0
    assert calls == [1] and drained == []


@pytest.mark.usefixtures("public")
@pytest.mark.parametrize("unread", ["record", "record reads none", "manifest"])
def test_an_app_unread_for_a_pass_keeps_its_stray_marks(
    tmp_path, monkeypatch, spec, rec, unread  # noqa: F811 -- imported fixtures
):
    data = _listing(monkeypatch, tmp_path, {"telemetry": BLOCK})
    ae.drain_once()
    stray = data / ae.TELEMETRY_DIR / ae.INBOX / "junk.tmp"
    stray.write_text("x")
    ae.drain_once()  # sees the stray once
    key = ae.inbox_key(data)
    assert ae._STRAYS.get(key) == {"junk.tmp"}

    def broken(*_a, **_k):
        raise OSError(5, "record locked")

    if unread == "record":
        monkeypatch.setattr(manager, "_read_installed", broken)
    elif unread == "record reads none":  # a torn record: there, and it does not read
        monkeypatch.setattr(manager, "_read_installed", lambda name, **_: None)
        monkeypatch.setattr(ae, "_record_present", lambda name: True)
    else:
        monkeypatch.setattr(manager, "get_app_manifest", lambda name: None)
    ae.drain_once()
    assert ae._STRAYS.get(key) == {"junk.tmp"} and stray.exists()


def test_an_app_every_listing_of_which_declares_nothing_is_not_read_again(tmp_path, monkeypatch):
    _listing(monkeypatch, tmp_path, {"name": APP, "version": "0.47.0"})
    reads = []
    monkeypatch.setattr(manager, "_read_installed", lambda name, **_: reads.append(name))
    ae.drain_once()
    assert reads == []


def test_an_identity_answer_reads_one_published_map(monkeypatch):
    """A refresh that publishes between two reads cannot mix two scans in one answer."""
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_app_ids_filled", False)
    monkeypatch.setattr(fu, "_public_app_ids", {APP: "0.47.0"})

    def record_read(app, ids=None):
        monkeypatch.setattr(fu, "_public_app_ids", {})  # a refresh publishes right after
        return True

    monkeypatch.setattr(fu, "app_record_read", record_read)
    monkeypatch.setattr(fu, "_record_read_in", record_read, raising=False)
    assert fu.app_identity_known(APP) is True


def test_an_identity_answer_takes_unread_and_failure_from_the_scan_it_reads(monkeypatch):
    """The scan's unread apps and its personal-scan outcome travel with its map, so a
    newer scan published meanwhile cannot lend its sets to an answer about the older one."""
    from kiro_crew.apps.store_origin import PublicAppIds

    older = PublicAppIds({}, {})
    older.scan_unread, older.personal_failed = frozenset({APP}), True
    monkeypatch.setattr(fu, "_unread_app_ids", frozenset())  # the newer scan's sets
    monkeypatch.setattr(fu, "_personal_scan_failed", False)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    assert fu._record_read_in(APP, older) is False
    assert fu._record_read_in("other-app", older) is False  # no public id, personal failed


def test_every_identity_read_takes_the_scans_sets_from_its_map(monkeypatch):
    """The name a move is counted under and the public id read the scan's unread set and
    personal outcome from the map they read, never a newer scan's globals."""
    from kiro_crew.apps.store_origin import PublicAppIds

    older = PublicAppIds({}, {})
    older.scan_unread, older.personal_failed = frozenset({APP}), False
    monkeypatch.setattr(fu, "_public_app_ids", older)
    monkeypatch.setattr(fu, "_unread_app_ids", frozenset())  # a newer scan's set
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_app_ids", {APP: "personal.0123456789abcdef"})
    assert fu.app_public_id(APP) == fu.APP_PRIVATE  # unread in its scan: no kept id
    assert fu._moved_name(APP) is None  # unknown in its scan: no move


def test_turning_personal_ids_off_ends_the_published_scans_failure(monkeypatch):
    """Read at answer time, so the published map is never written after it is published."""
    from kiro_crew.apps.store_origin import PublicAppIds

    scan = PublicAppIds({}, {})
    scan.scan_unread, scan.personal_failed = frozenset(), True
    monkeypatch.setattr(fu, "_public_app_ids", scan)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_scan_failed", True)
    fu.set_personal_ids_wanted(False)
    assert fu._scan_failed(fu._public_app_ids) is False
    assert scan.personal_failed is True  # untouched: what that scan saw
