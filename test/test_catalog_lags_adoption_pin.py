"""A store row for a pinned app offers the pin this build ships when the catalog lags it.

The official catalog lists what the newest STABLE Kiro Crew release pins: its gate
(``validate.py --stable-kiro-crew`` in kirodotdev/KiroCrewApps) refuses a ref whose
``app.json`` needs a newer Kiro Crew. A newer build pins newer first-party versions in
``adoption-pins.json``, so on that build the row can name an older version than the
pin. Dev Fleet on 12-15: the catalog listed 1.0.1, main pinned 1.1.5, and a reinstall
from the store put 1.0.1 back while the pod tools need 1.1.0.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.apps import official_catalog as oc
from kiro_crew.apps.builtin_adoption_pins import AdoptionPin

URL = "https://github.com/KiroCrewCaptain/kirocrew-app-demo"
CATALOG_SHA = "a" * 40
PIN_SHA = "b" * 40


def entry(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "name": "demo-app",
        "source": {"type": "git", "url": URL, "ref": CATALOG_SHA},
        "version": "1.0.1",
        "minKiroCrewVersion": "0.12.0",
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

    def test_an_app_with_no_pin_keeps_the_catalog_row(self, pins):
        (row,) = oc.inventory([entry()])
        assert row["commit"] == CATALOG_SHA
        assert row["version"] == "1.0.1"
