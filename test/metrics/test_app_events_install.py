"""The app-event token is bound to the install it is told to.

An update or a reinstall moves the token, so a line queued before it is dropped as
``old_epoch`` and never counted under the new version; a record that does not read leaves
the files and the token alone.
"""

from __future__ import annotations

import errno
from types import SimpleNamespace

import pytest

from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu

from .test_app_events import (  # noqa: F401 -- the fixtures are found by name
    BLOCK,
    _fresh_drain_state,
    _inbox,
    _line,
    _publish,
    _scan,
    _told,
    rec,
    spec,
)


def test_a_line_queued_before_an_update_is_dropped_not_labelled_new(
    tmp_path, spec, rec, monkeypatch, caplog  # noqa: F811 -- the imported fixtures
):
    """The token is bound to the version: a line v1 queued is dropped as ``old_epoch`` after an
    update to v2, never counted under v2's ``entity_version``."""
    _scan(monkeypatch, {"app-a": "1.0.0"})
    ae.drain_app("app-a", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))  # queued by v1
    _scan(monkeypatch, {"app-a": "2.0.0"})  # updated, data kept, same name
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0
    assert rec.counters == [] and _inbox(tmp_path) == []
    assert any("old_epoch=1" in r.getMessage() for r in caplog.records)
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))  # queued by v2
    assert ae.drain_app("app-a", tmp_path, spec) == 1
    assert rec.counters[0]["attrs"]["entity_version"] == "2.0.0"


def test_an_update_counts_its_series_against_the_cap(
    tmp_path, spec, rec, monkeypatch, caplog  # noqa: F811 -- the imported fixtures
):
    """A point's series carries its version: the same event after an update is a new series,
    so it is held to the cap, not admitted as one already seen."""
    monkeypatch.setattr(ae, "MAX_SERIES_PER_APP", 1)
    _scan(monkeypatch, {"app-a": "1.0.0"})
    ae.drain_app("app-a", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))
    assert ae.drain_app("app-a", tmp_path, spec) == 1
    _scan(monkeypatch, {"app-a": "2.0.0"})
    ae.drain_app("app-a", tmp_path, spec)  # told the new install's token
    _publish(tmp_path, _line("el.run_started", {"kind": "search"}))
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0
    assert any("series_over_cap=1" in r.getMessage() for r in caplog.records)
    assert len(rec.counters) == 1


def test_a_given_up_file_counts_toward_the_queue_cap(
    tmp_path, spec, rec, monkeypatch, caplog  # noqa: F811 -- the imported fixtures
):
    """A file skipped as unreadable is kept, so it holds a place under the queue cap: files
    that never read cannot pile up past it."""
    monkeypatch.setattr(ae, "MAX_FILE_ATTEMPTS", 1)
    monkeypatch.setattr(ae, "MAX_QUEUED_FILES", 2)
    _scan(monkeypatch, {"app-a": "1.0.0"})
    ae.drain_app("app-a", tmp_path, spec)
    stuck = _publish(tmp_path, _line("el.run_started"), seq=1)
    real = ae._read

    def read(folder, name, *args):
        if name == stuck.name:
            raise OSError(errno.EIO, "Input/output error")
        return real(folder, name, *args)

    monkeypatch.setattr(ae, "_read", read)
    ae.drain_app("app-a", tmp_path, spec)  # gives up on it, keeps it
    _publish(tmp_path, _line("el.run_started"), seq=2)
    _publish(tmp_path, _line("el.run_started"), seq=3)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 1  # seq 2; seq 3 is past the cap
    assert any("inbox_full=1" in r.getMessage() for r in caplog.records)
    assert _inbox(tmp_path) == [stuck.name]


@pytest.fixture
def record(monkeypatch):
    """The app's install record as ``_read_installed`` reads it; ``None``: there, unread."""
    box = {"meta": _meta()}
    monkeypatch.setattr("kiro_crew.apps.manager._read_installed", lambda app, **k: box["meta"])
    monkeypatch.setattr(ae, "_record_present", lambda app: True)
    _scan(monkeypatch, {"app-a": "1.0.0"})
    return box


def _meta(version="1.0.0", at="t1"):
    return SimpleNamespace(origin="registry", version=version, installedAt=at)


def _after_read(monkeypatch, n, change) -> list:
    """Run *change* right after the pass's *n*-th install read (1: the pass's start, 2: the
    first taken file's re-read); the reads made, so a test can tell it ran."""
    real, reads = ae._install_of, []

    def install_of(app):
        reads.append(1)
        result = real(app)
        if len(reads) == n:
            change()
        return result

    monkeypatch.setattr(ae, "_install_of", install_of)
    return reads


def _dropped_old(caplog) -> bool:
    return any("old_epoch=1" in r.getMessage() for r in caplog.records)


def _told_and_queued(tmp_path, spec) -> str:  # noqa: F811 -- the imported fixture
    ae.drain_app("app-a", tmp_path, spec)
    _publish(tmp_path, _line("el.run_started"))
    return _told(tmp_path)["epoch"]


def test_an_unread_record_leaves_the_files_and_the_token(
    tmp_path, spec, rec, record  # noqa: F811 -- the imported fixtures
):
    told = _told_and_queued(tmp_path, spec)
    record["meta"] = None
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert _told(tmp_path)["epoch"] == told and rec.counters == []


def test_a_record_unread_at_a_files_reread_puts_it_back(
    tmp_path, spec, rec, record, monkeypatch  # noqa: F811 -- the imported fixtures
):
    _told_and_queued(tmp_path, spec)
    reads = _after_read(monkeypatch, 1, lambda: record.update(meta=None))
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert len(reads) == 2 and rec.counters == []


def test_a_disable_at_a_files_reread_puts_it_back(
    tmp_path, spec, rec, record, monkeypatch  # noqa: F811 -- the imported fixtures
):
    told = _told_and_queued(tmp_path, spec)
    reads = _after_read(monkeypatch, 1, lambda: setattr(record["meta"], "enabled", False))
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert len(reads) == 2 and rec.counters == []
    assert _told(tmp_path)["epoch"] == told


def test_an_install_read_that_raises_is_unknown_and_strands_no_file(
    tmp_path, spec, rec, record, monkeypatch  # noqa: F811 -- the imported fixtures
):
    _told_and_queued(tmp_path, spec)

    def broken():
        raise OSError(errno.EIO, "built-ins not read")

    monkeypatch.setattr("kiro_crew.apps.store_origin._shipped_builtin_ids", broken)
    assert ae._install_of("app-a") is None
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1


def test_a_reinstall_at_the_same_version_drops_the_old_installs_lines(
    tmp_path, spec, rec, record, caplog  # noqa: F811 -- the imported fixtures
):
    told = _told_and_queued(tmp_path, spec)
    record["meta"] = _meta(at="t2")
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0 and _inbox(tmp_path) == []
    assert _dropped_old(caplog) and rec.counters == [] and _told(tmp_path)["epoch"] != told


def test_an_update_on_disk_after_the_token_was_told_voids_the_file(
    tmp_path, spec, rec, record, monkeypatch, caplog  # noqa: F811 -- the imported fixtures
):
    _told_and_queued(tmp_path, spec)
    reads = _after_read(monkeypatch, 1, lambda: record.update(meta=_meta(at="t3")))
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0 and _inbox(tmp_path) == []
    assert len(reads) == 2 and _dropped_old(caplog) and rec.counters == []


def test_a_version_published_after_the_files_reread_stops_it(
    tmp_path, spec, rec, record, monkeypatch, caplog  # noqa: F811 -- the imported fixtures
):
    """The held check alone catches it: the re-read still matched the token."""
    _told_and_queued(tmp_path, spec)
    publish = lambda: monkeypatch.setattr(fu, "_public_app_ids", {"app-a": "2.0.0"})  # noqa
    reads = _after_read(monkeypatch, 2, publish)
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0
    assert len(reads) == 2 and _dropped_old(caplog) and rec.counters == []


@pytest.mark.parametrize("why", ["dev", "built-in"])
def test_a_record_the_published_version_does_not_come_from_is_no_pending_update(
    record, monkeypatch, why
):
    """A dev record, or a built-in's name over a registry record: the published version is
    not this record's, so a mismatch is not an update waiting for a scan."""
    record["meta"] = _meta("9.9.9")
    if why == "dev":
        record["meta"].dev = True
    else:
        monkeypatch.setattr(
            "kiro_crew.apps.store_origin._shipped_builtin_ids", lambda: (("app-a", "1.0.0"),)
        )
    assert ae._install_of("app-a") == ("1.0.0", "9.9.9", "t1", "", "")


@pytest.fixture
def own_manifest(record, monkeypatch):
    """A self-managed app (``lifecycle: app``): it bumps its own ``app.json`` with no new
    record. ``None``: the manifest does not read."""
    record["meta"].lifecycle = "app"
    box = {"version": "1.0.0"}
    monkeypatch.setattr(
        "kiro_crew.apps.manager.get_app_manifest",
        lambda app: (
            None
            if box["version"] is None
            else SimpleNamespace(version=box["version"], extra={"telemetry": BLOCK})
        ),
    )
    return box


def test_a_self_managed_apps_own_version_bump_drops_its_old_lines(
    tmp_path, spec, rec, own_manifest, caplog  # noqa: F811 -- the imported fixtures
):
    told = _told_and_queued(tmp_path, spec)
    own_manifest["version"] = "1.1.0"  # its app.json only: the record still says 1.0.0
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0 and _inbox(tmp_path) == []
    assert _dropped_old(caplog) and rec.counters == [] and _told(tmp_path)["epoch"] != told


def test_a_self_managed_apps_unread_manifest_leaves_the_files_and_the_token(
    tmp_path, spec, rec, own_manifest  # noqa: F811 -- the imported fixtures
):
    told = _told_and_queued(tmp_path, spec)
    own_manifest["version"] = None
    assert ae._install_of("app-a") is None
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert _told(tmp_path)["epoch"] == told and rec.counters == []


def test_an_update_no_scan_has_published_tells_false_and_keeps_the_files(
    tmp_path, spec, rec, record  # noqa: F811 -- the imported fixtures
):
    _told_and_queued(tmp_path, spec)
    record["meta"] = _meta("3.0.0", "t2")
    assert ae._install_of("app-a") is ae._UPDATING
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert _told(tmp_path) == {"v": 2, "recording": False}  # the update queues nothing doomed


@pytest.fixture
def declared(monkeypatch):
    """The app's own ``app.json`` as read now: its ``telemetry`` block; ``None``: unread."""
    box = {"block": BLOCK}
    monkeypatch.setattr(
        "kiro_crew.apps.manager.get_app_manifest",
        lambda app: (
            None
            if box["block"] is None
            else SimpleNamespace(version="1.0.0", extra={"telemetry": box["block"]})
        ),
    )
    return box


def _narrowed():
    return {"events": {k: v for k, v in BLOCK["events"].items() if k != "el.run_started"}}


def test_a_same_version_declaration_change_at_a_files_reread_voids_it(
    tmp_path, spec, rec, record, declared, monkeypatch, caplog  # noqa: F811 -- the fixtures
):
    """``el.run_started`` is removed from ``app.json`` after the pass began, at one version:
    the file's rows are never counted under the old declaration."""
    _told_and_queued(tmp_path, spec)
    reads = _after_read(monkeypatch, 1, lambda: declared.update(block=_narrowed()))
    with caplog.at_level("WARNING", logger=ae.logger.name):
        assert ae.drain_app("app-a", tmp_path, spec) == 0 and _inbox(tmp_path) == []
    assert len(reads) == 2 and _dropped_old(caplog) and rec.counters == []


def test_a_declaration_moved_before_the_pass_began_waits(
    tmp_path, spec, rec, record, declared  # noqa: F811 -- the fixtures
):
    """The pass's spec was read before ``app.json`` changed: nothing is told or counted."""
    told = _told_and_queued(tmp_path, spec)
    declared["block"] = _narrowed()
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert rec.counters == [] and _told(tmp_path)["epoch"] == told


def test_a_manifest_unread_at_a_files_reread_puts_it_back(
    tmp_path, spec, rec, record, declared, monkeypatch  # noqa: F811 -- the fixtures
):
    _told_and_queued(tmp_path, spec)
    reads = _after_read(monkeypatch, 1, lambda: declared.update(block=None))
    assert ae.drain_app("app-a", tmp_path, spec) == 0 and len(_inbox(tmp_path)) == 1
    assert len(reads) == 2 and rec.counters == []
