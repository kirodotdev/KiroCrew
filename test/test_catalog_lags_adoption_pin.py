"""A store row for a pinned app offers the pin this build ships when the catalog lags it.

The official catalog lists what the newest STABLE Kiro Crew release pins: its gate
(``validate.py --stable-kiro-crew`` in kirodotdev/KiroCrewApps) refuses a ref whose
``app.json`` needs a newer Kiro Crew. A newer build pins newer first-party versions in
``adoption-pins.json``, so on that build the row can name an older version than the
pin. Dev Fleet on 12-15: the catalog listed 1.0.1, main pinned 1.1.5, and a reinstall
from the store put 1.0.1 back while the pod tools need 1.1.0.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.apps import official_catalog as oc
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin

URL = "https://github.com/KiroCrewCaptain/kirocrew-app-demo"
CATALOG_SHA = "a" * 40
PIN_SHA = "b" * 40
#: The catalog row's disclosure describes 1.0.1; the pinned 1.1.5 adds an api entry.
CATALOG_PERMISSIONS = {"api": ["/api/apps/demo-app"]}
PINNED_APP_JSON: dict[str, Any] = {
    "name": "demo-app",
    "version": "1.1.5",
    "permissions": {
        "api": ["/api/apps/demo-app", "/api/apps/demo-app/pod-up"],
        "events": ["chat_chunk"],
    },
}


def entry(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": "demo-app",
        "source": {"type": "git", "url": URL, "ref": CATALOG_SHA},
        "version": "1.0.1",
        "minKiroCrewVersion": "0.12.0",
        "permissions": CATALOG_PERMISSIONS,
    }
    row.update(over)
    return row


def pin(**over: Any) -> AdoptionPin:
    fields: dict[str, Any] = {
        "name": "demo-app",
        "repository": URL,
        "commit": PIN_SHA,
        "version": "1.1.5",
        "tree_sha256": "c" * 64,
        "archive_sha256": "d" * 64,
        "min_app_sdk_level": 1,
        "legacy_route": "/demo-app",
        "legacy_icon": "Box",
        "disclosure": json.dumps(oc.pin_disclosure(PINNED_APP_JSON), sort_keys=True),
    }
    fields.update(over)
    return AdoptionPin(**fields)


@pytest.fixture
def pins(monkeypatch: pytest.MonkeyPatch):
    table: dict[str, AdoptionPin] = {}
    monkeypatch.setattr(oc, "adoption_pin", table.get, raising=False)
    return table


class TestTheInstallRowTakesANewerPin:
    def test_a_newer_pin_replaces_the_commit_and_the_version(self, pins):
        pins["demo-app"] = pin()
        (row,) = oc.inventory([entry()])
        assert row["commit"] == PIN_SHA
        assert row["version"] == "1.1.5"
        assert row["gitUrl"] == URL

    def test_the_display_row_shows_the_pinned_version(self, pins, monkeypatch):
        pins["demo-app"] = pin()
        monkeypatch.setattr(oc, "load_official_catalog", lambda: [entry()])
        (row,) = oc.list_catalog_rows()
        assert row["version"] == "1.1.5"
        # The catalog's floor belongs to 1.0.1. The install reads the pinned
        # commit's own app.json floor before it builds anything.
        assert "minKiroCrewVersion" not in row

    @pytest.mark.parametrize("pinned", ["1.0.1", "1.0.0"])
    def test_a_pin_that_is_not_newer_leaves_the_catalog_row(self, pins, pinned):
        pins["demo-app"] = pin(version=pinned)
        (row,) = oc.inventory([entry()])
        assert row["commit"] == CATALOG_SHA
        assert row["version"] == "1.0.1"

    def test_a_pin_of_another_repository_leaves_the_catalog_row(self, pins):
        pins["demo-app"] = pin(repository="https://github.com/someone/else")
        (row,) = oc.inventory([entry()])
        assert row["commit"] == CATALOG_SHA
        assert row["version"] == "1.0.1"

    def test_a_pin_this_build_cannot_host_leaves_the_catalog_row(self, pins):
        from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL

        pins["demo-app"] = pin(min_app_sdk_level=APP_SDK_LEVEL + 1)
        (row,) = oc.inventory([entry()])
        assert row["commit"] == CATALOG_SHA

    def test_the_apps_own_update_banner_offers_the_pin(self, pins, monkeypatch):
        """The banner and auto-update read `update_status`, which must agree with the store."""
        from kiro_crew.apps import update_status

        pins["demo-app"] = pin()
        monkeypatch.setattr(oc, "cached_entries", lambda: ([entry()], 1_700_000_000.0))
        monkeypatch.setattr(update_status, "_load_registry_file", lambda: [])
        monkeypatch.setattr(update_status, "_effective_registries", lambda: [])
        record = {"name": "demo-app", "version": "1.0.4"}
        update = update_status.attach_update("demo-app", record).get("update")
        assert update is not None
        assert update["available"] is True
        assert update["latestVersion"] == "1.1.5"

    def test_an_update_of_the_installed_app_resolves_to_the_pinned_commit(self, pins, monkeypatch):
        from kiro_crew.apps.registry_pipeline import catalog

        pins["demo-app"] = pin()
        monkeypatch.setattr(oc, "fetch_inventory_entries", lambda **_kw: [entry()])
        monkeypatch.setattr(catalog, "_seed_row", lambda name: None)
        row = catalog._pinned_registry_entry("demo-app", {"sourceUrl": URL, "sourceRegistry": ""})
        assert row is not None
        assert row["commit"] == PIN_SHA
        assert row["version"] == "1.1.5"

    def test_a_fresh_install_card_discloses_every_api_entry_the_install_approves(
        self, pins, monkeypatch
    ):
        """The trust card reads the row's `manifest`; `install_app` approves the cloned
        (pinned) manifest's api entries. Both must be the same set, the entry the pinned
        version adds included."""
        from kiro_crew.apps.manager_records import _consented_grant_entries

        pins["demo-app"] = pin()
        granted = _consented_grant_entries(PINNED_APP_JSON["permissions"])["api"]
        assert "/api/apps/demo-app/pod-up" in granted
        (install_row,) = oc.inventory([entry()])
        assert install_row["manifest"]["permissions"]["api"] == granted
        monkeypatch.setattr(oc, "load_official_catalog", lambda: [entry()])
        (display_row,) = oc.list_catalog_rows()
        assert display_row["manifest"]["permissions"]["api"] == granted

    def test_a_pin_without_a_disclosure_is_not_taken(self, pins, monkeypatch):
        pins["demo-app"] = pin(disclosure="")
        (row,) = oc.inventory([entry()])
        assert row["commit"] == CATALOG_SHA
        assert row["version"] == "1.0.1"
        assert row["manifest"] == {"permissions": CATALOG_PERMISSIONS}
        monkeypatch.setattr(oc, "load_official_catalog", lambda: [entry()])
        (display_row,) = oc.list_catalog_rows()
        assert display_row["version"] == "1.0.1"
        from kiro_crew.apps import update_status

        monkeypatch.setattr(oc, "cached_entries", lambda: ([entry()], 1_700_000_000.0))
        monkeypatch.setattr(update_status, "_load_registry_file", lambda: [])
        monkeypatch.setattr(update_status, "_effective_registries", lambda: [])
        record = {"name": "demo-app", "version": "1.0.4"}
        update = update_status.attach_update("demo-app", record).get("update")
        assert update is not None
        assert update["available"] is False

    def test_a_pin_that_discloses_nothing_drops_the_catalogs_disclosure(self, pins):
        pins["demo-app"] = pin(disclosure="{}")
        (row,) = oc.inventory([entry()])
        assert row["commit"] == PIN_SHA
        assert "manifest" not in row

    @pytest.mark.parametrize(
        ("value", "kept"),
        [
            ({"permissions": {"api": ["/api/x"]}}, True),
            ({}, True),
            ([], False),
            ({"permissions": ["/api/x"]}, False),
            ({"grants": {}}, False),
        ],
    )
    def test_the_pin_table_reads_a_disclosure_only_of_the_known_shape(self, value, kept):
        from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins

        row = {
            "name": "demo-app",
            "repository": URL,
            "commit": PIN_SHA,
            "version": "1.1.5",
            "treeSha256": "c" * 64,
            "archiveSha256": "d" * 64,
            "minAppSdkLevel": 1,
            "legacyNav": {"route": "/demo-app", "icon": "Box"},
            "disclosure": value,
        }
        table = parse_adoption_pins({"schemaVersion": 1, "pins": [row]})
        assert ("demo-app" in table) is kept
        if kept:
            assert json.loads(table["demo-app"].disclosure) == value

    def test_an_app_with_no_pin_keeps_the_catalog_row(self, pins):
        (row,) = oc.inventory([entry()])
        assert row["commit"] == CATALOG_SHA
        assert row["version"] == "1.0.1"
