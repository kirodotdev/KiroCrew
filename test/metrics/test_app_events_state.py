"""What the app-event drain and the app-identity refresh keep between passes.

The names and move counts the consent epoch keeps are bounded by the apps there are, two
refreshes publish in the order they read, a failed personal-app scan leaves each kept
personal id unknown, and the per-test reset forgets the drain's recorded series.
"""

from __future__ import annotations

import errno
import json
import os
from types import SimpleNamespace

import pytest
from own_thread_patch_helpers import patch_on_this_thread

from kiro_crew.apps.store_origin import PublicAppIds
from kiro_crew.metrics import app_consent
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics.personal_app_ids import PersonalInstalls
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _no_public_ids(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Start with no public ids, and put back what was there: a refresh here writes the map
    the per-test reset does not clear (the personal ids and the unread set it does)."""
    _floor_monkeypatch.setattr(fu, "_public_app_ids", {})


def _scan(monkeypatch, ids: dict, names: dict | None = None) -> None:
    """The install records name *ids* now (app -> version), as the gateway's refresh reads.
    A recorder build has said whether personal apps are named (off here)."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(
        "kiro_crew.apps.store_origin.public_app_ids", lambda: PublicAppIds(dict(ids), names or {})
    )
    fu.refresh_public_app_ids()


def _live_epoch() -> None:
    """A live recorder and a pass that issued and wrote its epoch, so the file is valid."""
    from kiro_crew.metrics import provider

    with provider._lock:
        app_consent.note_built(True, True, True)
    app_consent.refresh()


def _saved_names() -> dict:
    from kiro_crew.config.paths import data_home

    return json.loads((data_home() / app_consent.EPOCH_FILE).read_text())["named"]


def test_an_uninstalled_apps_name_is_forgotten_once_its_rows_are_gone(tmp_path, monkeypatch):
    _live_epoch()
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})  # uninstalled, its data kept: its name moved to private
    assert "app-a" in _saved_names() and app_consent.name_moves("app-a") == 1
    tdir = tmp_path / "app-a" / "data" / ae.TELEMETRY_DIR
    (tdir / ae.INBOX).mkdir(parents=True)
    (tdir / ae.INBOX / "1-ab12.jsonl").write_text("{}\n")
    (tdir / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"0123456789abcdef"}')

    def app_root(app):
        return tmp_path / app

    ae._forget_removed(app_root)
    assert "app-a" in app_consent._named  # a queued row still names the old install
    (tdir / ae.INBOX / "1-ab12.jsonl").unlink()
    ae._forget_removed(app_root)
    assert "app-a" not in app_consent._named and app_consent.name_moves("app-a") == 0
    assert "app-a" not in _saved_names()  # a restart reads it forgotten too
    # The kept data folder now says recording false, so a later install there writes nothing
    # under the old token and is told its own first.
    assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 2, "recording": False}


def test_a_name_published_while_forgetting_is_kept(monkeypatch):
    _scan(monkeypatch, {"app-a": "1.0.0"})
    assert not app_consent.forget(["app-a"], lambda app: False)  # installed again meanwhile
    assert "app-a" in app_consent._named


def test_a_pass_whose_scan_fails_forgets_nothing(tmp_path, monkeypatch):
    """Without a scan of the install records the pass cannot tell a shipped built-in (named,
    no folder) from a removed app: it forgets nothing."""
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})

    scans, forgets = [], []

    def unreadable():
        scans.append(1)
        raise OSError(errno.EIO, "apps folder not listed")

    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", unreadable)
    monkeypatch.setattr(ae, "_forget_removed", lambda app_root: forgets.append(1))
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **kw: [])
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda app: tmp_path / app)
    ae.drain_once()
    assert scans == [1] and forgets == []  # the scan was tried, and failed
    assert "app-a" in app_consent._named


def test_a_removed_app_is_forgotten_with_no_app_declaring_telemetry(tmp_path, monkeypatch):
    """The last app that declared telemetry was removed: the pass still scans, and forgets."""
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **kw: [])
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda app: tmp_path / app)
    ae.drain_once()
    assert "app-a" not in app_consent._named


def test_a_private_app_still_installed_does_not_make_each_pass_scan(tmp_path, monkeypatch):
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})  # dev mode: private, still installed
    (tmp_path / "app-a").mkdir()
    (tmp_path / "app-a" / "app.json").write_text("{}")
    scans = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: scans.append(1))
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **kw: [])
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda app: tmp_path / app)
    ae.drain_once()
    assert scans == [] and app_consent.name_moves("app-a") == 1


def test_a_removed_app_whose_identity_is_unknown_does_not_make_each_pass_scan(
    tmp_path, monkeypatch
):
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})  # removed: no folder here
    # The published scan could not read it (its sets travel with its map).
    monkeypatch.setattr(fu._public_app_ids, "scan_unread", frozenset({"app-a"}))
    monkeypatch.setattr(fu, "_unread_app_ids", frozenset({"app-a"}))
    scans = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: scans.append(1))
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **kw: [])
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda app: tmp_path / app)
    ae.drain_once()
    assert scans == [] and "app-a" in app_consent._named


def test_an_installed_or_named_app_keeps_its_name(tmp_path, monkeypatch):
    _live_epoch()
    _scan(monkeypatch, {"app-a": "1.0.0", "app-b": "1.0.0"})
    _scan(monkeypatch, {"app-b": "1.0.0"})  # app-a to dev mode: private, still installed
    (tmp_path / "app-a").mkdir()
    (tmp_path / "app-a" / "app.json").write_text("{}")
    ae._forget_removed(lambda app: tmp_path / app)  # app-b has a name and no folder here
    assert app_consent.name_moves("app-a") == 1 and "app-b" in app_consent._named


def test_the_install_records_are_read_under_the_publish_lock(monkeypatch):
    """The install records are read under the lock the names are published under, so a scan
    read before an app moved never lands after the scan that saw it move (and counts a move
    back): a second refresh waits for the first to publish before it reads."""
    held = []

    def public_app_ids():
        held.append(fu._personal_app_ids_refresh_lock.locked())
        return PublicAppIds({"app-a": "1.0.0"}, {"app-a": "acme.app-a"})

    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", public_app_ids)
    fu.refresh_public_app_ids()
    assert held == [True] and fu.app_public_id("app-a") == "acme.app-a"


def test_a_failed_personal_scan_leaves_each_kept_personal_id_unknown(monkeypatch):
    """A kept personal id may be another install's now (a reinstall under the same name):
    that app is told no token and counted under no id until a scan reads it."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    when = "2026-12-01T00:00:00Z"
    monkeypatch.setattr(
        "kiro_crew.metrics.personal_app_ids.personal_installs",
        lambda public: PersonalInstalls({"notes": when, "moved": when}),
    )
    monkeypatch.setattr(
        "kiro_crew.metrics.personal_app_ids.ids_for",
        lambda installs: {
            "notes": "personal.0123456789abcdef",
            "moved": "personal.fedcba9876543210",
        },
    )
    _scan(monkeypatch, {"weather": "1.0.0"})
    assert fu.app_identity_known("notes") and ae._label("notes") == "personal.0123456789abcdef"

    def unlisted(public):
        raise OSError(errno.EIO, "apps folder not listed")

    monkeypatch.setattr("kiro_crew.metrics.personal_app_ids.personal_installs", unlisted)
    _scan(monkeypatch, {"weather": "1.0.0", "moved": "1.0.0"})  # moved: now a store install
    assert not fu.app_identity_known("notes") and not fu.app_record_read("notes")
    assert fu.app_public_id("notes") == "private"  # every metric, not only the drain's
    assert fu.app_record_read("moved") and ae._label("moved") == "moved"  # this scan says so
    # A public id the scan confirmed still names its app, so the drain still counts it.
    assert fu.app_record_read("weather") and ae._label("weather") == "weather"


def test_a_failed_personal_scan_leaves_an_app_an_earlier_scan_did_not_read_unknown(monkeypatch):
    """An app whose record did not read has no kept id in the map (``ids_for`` keeps it on
    disk only). When its record reads again but the personal scan fails, it is unknown, not
    private: a private app's inbox is deleted unread."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(
        "kiro_crew.metrics.personal_app_ids.personal_installs",
        lambda public: PersonalInstalls({}, frozenset({"notes"})),
    )
    monkeypatch.setattr("kiro_crew.metrics.personal_app_ids.ids_for", lambda installs: {})
    monkeypatch.setattr(
        "kiro_crew.apps.store_origin.public_app_ids",
        lambda: PublicAppIds({"weather": "1.0.0"}, {}, frozenset({"notes"})),
    )
    fu.refresh_public_app_ids()
    assert not fu.app_identity_known("notes")

    def unlisted(public):
        raise OSError(errno.EIO, "apps folder not listed")

    monkeypatch.setattr("kiro_crew.metrics.personal_app_ids.personal_installs", unlisted)
    _scan(monkeypatch, {"weather": "1.0.0"})  # its record reads now; the personal scan fails
    assert not fu.app_identity_known("notes") and not fu.app_record_read("notes")
    assert fu.app_public_id("notes") == "private" and ae._label("notes") is None
    assert fu.app_identity_known("weather") and ae._label("weather") == "weather"


def test_turning_personal_ids_off_ends_a_failed_scans_unknown(monkeypatch):
    """Off, a personal app is plainly private again: an old failure says nothing of it."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(fu, "_personal_scan_failed", True)
    assert not fu.app_record_read("notes")
    fu.set_personal_ids_wanted(False)
    assert fu.app_record_read("notes") and fu.app_identity_known("notes")


def test_personal_ids_turned_on_mid_refresh_are_no_failed_scan(monkeypatch):
    """The flag is the scan's own outcome: a scan that skipped personal ids (they were off
    when it read) has not failed, though they are on by the time it publishes."""
    real = fu._read_personal_app_ids

    def then_turned_on(public):
        read = real(public)
        monkeypatch.setattr(fu, "_personal_ids_wanted", True)
        return read

    monkeypatch.setattr(fu, "_read_personal_app_ids", then_turned_on)
    _scan(monkeypatch, {"weather": "1.0.0"})
    assert not fu._personal_scan_failed


def test_personal_ids_turned_off_after_a_failed_read_are_no_failed_scan(monkeypatch):
    """Off by the time the failed scan publishes: no personal id is wanted, so nothing waits."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    real = fu._read_personal_app_ids

    def then_turned_off(public):
        read = real(public)
        fu.set_personal_ids_wanted(False)
        return read

    def unlisted(public):
        raise OSError(errno.EIO, "apps folder not listed")

    monkeypatch.setattr("kiro_crew.metrics.personal_app_ids.personal_installs", unlisted)
    monkeypatch.setattr(fu, "_read_personal_app_ids", then_turned_off)
    _scan(monkeypatch, {"weather": "1.0.0"})
    assert not fu._personal_scan_failed and fu.app_record_read("notes")


def _stat_fails_at(monkeypatch, target) -> None:
    """``lstat`` of *target*, and of anything under it, fails as a lock or an access fault
    does; every other path reads as it is."""
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path) == str(target) or str(path).startswith(str(target) + os.sep):
            raise PermissionError(errno.EACCES, "held")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)


def test_an_inbox_that_cannot_be_told_may_still_hold_rows(tmp_path, monkeypatch):
    root = tmp_path / "app-a"
    root.mkdir()
    _stat_fails_at(monkeypatch, root / "data" / ae.TELEMETRY_DIR / ae.INBOX)
    assert ae._holds_rows(root)


@pytest.mark.parametrize("at", ["root", "manifest", "telemetry"])
def test_a_folder_that_cannot_be_told_keeps_its_apps_name(tmp_path, monkeypatch, at):
    """A stat that fails is not a name that is gone: the kept name waits for the next pass."""
    root = tmp_path / "app-a"
    root.mkdir()
    target = {
        "root": root,
        "manifest": root / "app.json",
        "telemetry": root / "data" / ae.TELEMETRY_DIR,
    }[at]
    _stat_fails_at(monkeypatch, target)
    assert not ae._forgettable(root)


def test_an_install_that_cannot_be_told_is_not_taken_for_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    root = tmp_path / "app-a"
    root.mkdir()
    _stat_fails_at(monkeypatch, root / "app.json")
    assert not ae._maybe_removed(["app-a"], lambda app: root)


def test_a_kept_inbox_with_more_names_than_a_pass_scans_counts_as_queued(tmp_path, monkeypatch):
    inbox = tmp_path / "data" / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    monkeypatch.setattr(ae, "MAX_NAMES_SCANNED", 2)
    for name in ("a", "b", "c"):
        (inbox / name).write_text("")
    assert ae._holds_rows(tmp_path)
    (inbox / "c").unlink()
    assert not ae._holds_rows(tmp_path)


def test_a_link_at_a_kept_inbox_is_not_followed(tmp_path):
    """The inbox is listed through the held folders: a link the app planted at its name is
    never followed, so a published file in the folder it points at is not read. The drain
    never counts a row behind a link either, so the kept name can go."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "1-ab12.jsonl").write_text("{}\n")
    tdir = tmp_path / "app" / "data" / ae.TELEMETRY_DIR
    tdir.mkdir(parents=True)
    make_dir_link(tdir / ae.INBOX, elsewhere)
    assert not ae._holds_rows(tmp_path / "app")
    assert ae._forgettable(tmp_path / "app")
    assert (elsewhere / "1-ab12.jsonl").exists()


def test_a_kept_folder_that_does_not_open_keeps_the_name(tmp_path, monkeypatch):
    """A folder that fails to open for another reason (a transient error) is not taken for
    a refused link: whether rows are there cannot be told, so the name stays a pass."""
    from kiro_crew import platform_compat

    tdir = tmp_path / "app" / "data" / ae.TELEMETRY_DIR
    (tdir / ae.INBOX).mkdir(parents=True)

    def busy(path):
        raise OSError(errno.EMFILE, "Too many open files")

    (tdir / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"0123456789abcdef"}')
    monkeypatch.setattr(platform_compat, "pin_directory", busy)
    assert ae._holds_rows(tmp_path / "app")
    assert not ae._forgettable(tmp_path / "app")
    # The consent write's own open fails the same way: the name still stays, and the file
    # is not touched.
    monkeypatch.setattr(ae, "_holds_rows", lambda root: False)
    assert not ae._forgettable(tmp_path / "app")
    assert json.loads((tdir / ae.CONSENT).read_text())["recording"] is True


def test_a_link_at_a_kept_telemetry_folder_is_not_followed(tmp_path):
    """The same one folder up: nothing is read or written through the link, and the name
    can go, since the drain never counts a row behind it."""
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / ae.INBOX).mkdir(parents=True)
    (elsewhere / ae.INBOX / "1-ab12.jsonl").write_text("{}\n")
    (elsewhere / ae.CONSENT).write_text('{"v":2,"recording":true,"epoch":"0123456789abcdef"}')
    data = tmp_path / "app" / "data"
    data.mkdir(parents=True)
    make_dir_link(data / ae.TELEMETRY_DIR, elsewhere)
    assert not ae._holds_rows(tmp_path / "app")
    assert ae._forgettable(tmp_path / "app")
    assert (elsewhere / ae.INBOX / "1-ab12.jsonl").exists()
    assert json.loads((elsewhere / ae.CONSENT).read_text())["recording"] is True


def test_a_store_app_named_like_a_sentinel_keeps_its_label(monkeypatch):
    """``private`` and ``other`` are valid app names: a store install so named is public by
    its lookup, not mistaken for an app with no public name."""
    _scan(monkeypatch, {"private": "1.0.0", "other": "1.0.0"})
    assert ae._label("private") == "private" and ae._label("other") == "other"
    assert ae._label("notes") is None and ae._label(7) is None
    _scan(monkeypatch, {"other": "1.0.0"})  # ``private`` to dev mode: its name moved
    assert app_consent.name_moves("private") == 1


def test_an_installed_apps_series_survive_a_listing_that_skips_it(tmp_path):
    """An install record that does not read for one pass leaves the app out of the listing:
    its recorded series stay while its folder still holds an install, so the per-app limit
    does not start again."""
    root = tmp_path / "app-a"
    root.mkdir()
    (root / "installed.json").write_text("{not json")
    key = ae.inbox_key(root / "data")
    ae._SHAPES[key] = {"shape"}
    ae._prune(set(), set())
    assert ae._SHAPES[key] == {"shape"}
    (root / "installed.json").unlink()
    real_lstat = os.lstat

    def busy(path, *a, **k):
        if os.fspath(path).startswith(os.fspath(root)):
            raise OSError(errno.EIO, "stat failed")
        return real_lstat(path, *a, **k)

    with patch_on_this_thread("os.lstat", side_effect=busy):
        ae._prune(set(), set())  # whether it is still installed cannot be told: kept
    assert ae._SHAPES[key] == {"shape"}
    ae._prune(set(), set())  # uninstalled: forgotten
    assert key not in ae._SHAPES


@pytest.mark.parametrize(
    "state, kept",
    [((False, "", 0, object()), False), ((True, "e", 1, object()), True), (None, True)],
)
def test_a_disabled_apps_inbox_is_deleted_while_recording_is_off(
    tmp_path, monkeypatch, state, kept
):
    """While recording is off a pass deletes the whole inbox unread, a disabled app's too.
    While it is on, or not known, a disabled app's files wait for it to be enabled."""
    inbox = tmp_path / "data" / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    (inbox / "1-ab12.jsonl").write_text("{}\n")
    monkeypatch.setattr(ae, "_recording_state", lambda: state)
    ae.stop_app(tmp_path / "data", tmp_path)
    assert (inbox / "1-ab12.jsonl").exists() is kept
    consent = json.loads((tmp_path / "data" / ae.TELEMETRY_DIR / ae.CONSENT).read_text())
    assert consent == {"v": 2, "recording": False}


@pytest.mark.parametrize("at", [ae.TELEMETRY_DIR, ae.INBOX])
def test_a_disabled_apps_wipe_never_follows_a_link(tmp_path, monkeypatch, at):
    """Recording off, a link the app planted at its telemetry folder or inbox: nothing
    behind it is deleted."""
    decoy = tmp_path / "decoy"
    (decoy / ae.INBOX).mkdir(parents=True)
    (decoy / ae.INBOX / "1-ab12.jsonl").write_text("{}\n")
    (decoy / "1-ab12.jsonl").write_text("{}\n")
    data = tmp_path / "app" / "data"
    if at == ae.TELEMETRY_DIR:
        data.mkdir(parents=True)
        make_dir_link(data / ae.TELEMETRY_DIR, decoy)
    else:
        (data / ae.TELEMETRY_DIR).mkdir(parents=True)
        make_dir_link(data / ae.TELEMETRY_DIR / ae.INBOX, decoy)
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))
    ae.stop_app(data, tmp_path / "app")
    assert (decoy / ae.INBOX / "1-ab12.jsonl").exists() and (decoy / "1-ab12.jsonl").exists()
    assert not (decoy / ae.CONSENT).exists()  # nothing written through it either


def test_a_failed_consent_write_still_wipes_a_disabled_apps_inbox(tmp_path, monkeypatch):
    inbox = tmp_path / "data" / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    (inbox / "1-ab12.jsonl").write_text("{}\n")
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))

    def full_disk(folder, epoch):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(ae, "_write_consent", full_disk)
    ae.stop_app(tmp_path / "data", tmp_path)
    assert list(inbox.iterdir()) == []


def test_a_cached_off_is_read_again_before_a_wipe(tmp_path, monkeypatch):
    """A pass read ``off`` at its first stopped app; recording came back on meanwhile."""
    inbox = tmp_path / "data" / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    (inbox / "1-ab12.jsonl").write_text("{}\n")
    monkeypatch.setattr(ae, "_recording_state", lambda: (True, "e", 1, object()))
    ae.stop_app(tmp_path / "data", tmp_path, off=True)
    assert (inbox / "1-ab12.jsonl").exists()
    # A pass that read ``off`` as False skips the read and the wipe, whatever it says now.
    monkeypatch.setattr(ae, "_recording_state", lambda: (False, "", 0, object()))
    ae.stop_app(tmp_path / "data", tmp_path, off=False)
    assert (inbox / "1-ab12.jsonl").exists()


def test_a_pass_with_recording_off_wipes_each_disabled_apps_inbox(tmp_path, monkeypatch):
    """The pass reads ``off`` once at its first stopped app, and each wipe reads it again."""
    block = {"events": {"e": {}}}
    apps = [{"name": n, "enabled": False, "manifest": {"telemetry": block}} for n in ("a", "b")]
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **_: apps)
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(
        "kiro_crew.apps.manager._read_installed", lambda name, **_: SimpleNamespace(name=name)
    )
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: {})
    reads = []
    monkeypatch.setattr(  # each folder's own app.json says what its listing says
        "kiro_crew.apps.manager.get_app_manifest",
        lambda name: SimpleNamespace(extra=next(a["manifest"] for a in apps if a["name"] == name)),
    )
    monkeypatch.setattr(ae, "_recording_state", lambda: reads.append(1) or (False, "", 0, 1))
    for app in apps:
        inbox = tmp_path / app["name"] / "data" / ae.TELEMETRY_DIR / ae.INBOX
        inbox.mkdir(parents=True)
        (inbox / "1-ab12.jsonl").write_text("{}\n")
    ae.drain_once()
    for app in apps:
        tdir = tmp_path / app["name"] / "data" / ae.TELEMETRY_DIR
        assert list((tdir / ae.INBOX).iterdir()) == []
        assert json.loads((tdir / ae.CONSENT).read_text()) == {"v": 2, "recording": False}
    assert len(reads) == 1 + len(apps)


def test_the_per_test_reset_forgets_the_recorded_series():
    from conftest_resets_decisions import _reset_app_event_consent_counts

    ae._SHAPES["inbox"] = {"shape"}
    guard = _reset_app_event_consent_counts()
    next(guard)
    assert ae._SHAPES == {}
    next(guard, None)


def test_a_build_that_resolved_no_destinations_keeps_the_epoch():
    """The SDK did not load, so where export goes was never read: unknown, not "nowhere".
    Nothing counts meanwhile, and the next good build to the same place keeps the epoch."""
    from kiro_crew.metrics import provider

    with provider._lock:
        app_consent.note_built(True, True, False, exports="abc")
    app_consent.refresh()
    epoch = app_consent.current()[0]
    with provider._lock:
        app_consent.note_built(True, None, False, exports=None)
    app_consent.refresh()
    assert app_consent.current() is None and app_consent.may_count(epoch)
    with provider._lock:
        app_consent.note_built(True, True, False, exports="abc")
    app_consent.refresh()
    assert app_consent.current()[0] == epoch


def test_a_rebuild_after_a_detach_with_the_same_endpoints_keeps_the_epoch(monkeypatch):
    """A config write that moves only retention detaches the recorder; the consent worker
    that rebuilds it must not read the cleared endpoint key as an endpoint move."""
    from kiro_crew.metrics import provider
    from kiro_crew.metrics.provider import MetricsRecorder
    from kiro_crew.metrics.recorder_build import _Build

    for name in (
        "_recorder",
        "_provider",
        "_initialized",
        "_built_consent",
        "_built_outbound",
        "_built_agent_key",
        "_built_endpoints_key",
        "_consent_checked_at",
        "_check_in_flight",
        "_build_generation",
        "_ever_built",
    ):
        monkeypatch.setattr(provider, name, getattr(provider, name))
    with provider._lock:
        app_consent.note_built(True, True, False, exports="abc")
    app_consent.refresh()
    epoch = app_consent.current()[0]
    # What a detach leaves: the built keys cleared, then a no-op recorder served.
    monkeypatch.setattr(provider, "_built_consent", None)
    monkeypatch.setattr(provider, "_built_outbound", None)
    monkeypatch.setattr(provider, "_built_endpoints_key", None)
    cfg = SimpleNamespace(telemetry=SimpleNamespace())
    monkeypatch.setattr(provider, "KiroCrewConfig", SimpleNamespace(load=lambda: cfg))
    monkeypatch.setattr(provider, "_held_consent", lambda full, consent: True)
    monkeypatch.setattr(provider, "_consent_enabled", lambda tel: True)
    monkeypatch.setattr(provider, "_agent_key", lambda cfg: None)
    monkeypatch.setattr(provider, "_endpoints_key", lambda tel: ("same",))
    built = _Build(MetricsRecorder(None), None, True, None, ("same",), True, False, "abc")
    monkeypatch.setattr(provider, "_build_recorder", lambda: built)
    monkeypatch.setattr(app_consent, "persist", lambda **_: None)
    monkeypatch.setattr(fu, "set_personal_ids_wanted", lambda wanted: None)
    provider._consent_worker(provider._build_generation)
    app_consent.refresh()
    assert app_consent.current()[0] == epoch
