"""What the app-event drain and the app-identity refresh keep between passes.

The names and move counts the consent epoch keeps are bounded by the apps there are, two
refreshes publish in the order they read, a failed personal-app scan leaves each kept
personal id unknown, and the per-test reset forgets the drain's recorded series.
"""

from __future__ import annotations

import errno
import threading

from kiro_crew.apps.store_origin import PublicAppIds
from kiro_crew.metrics import app_consent
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu
from kiro_crew.metrics.personal_app_ids import PersonalInstalls


def _scan(monkeypatch, ids: dict, names: dict | None = None) -> None:
    """The install records name *ids* now (app -> version), as the gateway's refresh reads.
    A recorder build has said whether personal apps are named (off here)."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(
        "kiro_crew.apps.store_origin.public_app_ids", lambda: PublicAppIds(dict(ids), names or {})
    )
    fu.refresh_public_app_ids()


def test_an_uninstalled_apps_name_is_forgotten_once_its_rows_are_gone(tmp_path, monkeypatch):
    monkeypatch.setattr(app_consent, "_owner", True)  # the gateway, which writes the file
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})  # uninstalled, its data kept: its name moved to private
    assert "app-a" in app_consent._named and app_consent.name_moves("app-a") == 1
    inbox = tmp_path / "app-a" / "data" / ae.TELEMETRY_DIR / ae.INBOX
    inbox.mkdir(parents=True)
    (inbox / "1-ab12.jsonl").write_text("{}\n")

    def data_dir(app):
        return tmp_path / app / "data"

    ae._forget_removed(set(), data_dir)
    assert "app-a" in app_consent._named  # a queued row still names the old install
    (inbox / "1-ab12.jsonl").unlink()
    ae._forget_removed(set(), data_dir)
    assert "app-a" not in app_consent._named and app_consent.name_moves("app-a") == 0
    app_consent.reset_for_testing()  # a restart reads the file: forgotten there too
    assert app_consent._load() and "app-a" not in app_consent._named


def test_an_installed_app_keeps_its_name_whatever_its_inbox_holds(tmp_path, monkeypatch):
    _scan(monkeypatch, {"app-a": "1.0.0"})
    _scan(monkeypatch, {})  # dev mode: private, still installed
    ae._forget_removed({"app-a"}, lambda app: tmp_path / app / "data")
    assert "app-a" in app_consent._named and app_consent.name_moves("app-a") == 1


def test_two_refreshes_publish_in_the_order_they_read(monkeypatch):
    """A scan read before an app moved never lands after the scan that saw it move."""
    _scan(monkeypatch, {"app-a": "1.0.0"})
    old = PublicAppIds({"app-a": "1.0.0"}, {})
    new = PublicAppIds({"app-a": "1.0.0"}, {"app-a": "acme.app-a"})
    reads = iter([old, new])
    started, go = threading.Event(), threading.Event()

    def public_app_ids():
        ids = next(reads)
        if ids is old:
            started.set()
            go.wait(10)  # the older scan is slow to come back
        return ids

    monkeypatch.setattr("kiro_crew.apps.store_origin.public_app_ids", public_app_ids)
    slow = threading.Thread(target=fu.refresh_public_app_ids)
    slow.start()
    assert started.wait(10)
    fast = threading.Thread(target=fu.refresh_public_app_ids)
    fast.start()
    fast.join(0.5)
    go.set()
    slow.join(10)
    fast.join(10)
    assert fu.app_public_id("app-a") == "acme.app-a"
    assert app_consent.name_moves("app-a") == 1  # one real move, none back and forth


def test_a_failed_personal_scan_leaves_each_kept_personal_id_unknown(monkeypatch):
    """A kept personal id may be another install's now (a reinstall under the same name):
    that app is told no token and counted under no id until a scan reads it."""
    monkeypatch.setattr(fu, "_personal_ids_decided", True)
    monkeypatch.setattr(fu, "_personal_ids_wanted", True)
    monkeypatch.setattr(
        "kiro_crew.metrics.personal_app_ids.personal_installs",
        lambda public: PersonalInstalls({"notes": "2026-12-01T00:00:00Z"}),
    )
    monkeypatch.setattr(
        "kiro_crew.metrics.personal_app_ids.ids_for",
        lambda installs: {"notes": "personal.0123456789abcdef"},
    )
    _scan(monkeypatch, {"weather": "1.0.0"})
    assert fu.app_identity_known("notes") and ae._label("notes") == "personal.0123456789abcdef"

    def unlisted(public):
        raise OSError(errno.EIO, "apps folder not listed")

    monkeypatch.setattr("kiro_crew.metrics.personal_app_ids.personal_installs", unlisted)
    _scan(monkeypatch, {"weather": "1.0.0"})
    assert not fu.app_identity_known("notes") and not fu.app_record_read("notes")
    # A public id the scan confirmed still names its app, so the drain still counts it.
    assert fu.app_record_read("weather") and ae._label("weather") == "weather"


def test_the_per_test_reset_forgets_the_recorded_series():
    from conftest_resets_decisions import _reset_app_event_consent_counts

    ae._SHAPES["inbox"] = {"shape"}
    guard = _reset_app_event_consent_counts()
    next(guard)
    assert ae._SHAPES == {}
    next(guard, None)
