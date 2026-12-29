"""App-event identity is checked against its own record and the public catalog."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app_store_origin_helpers import STORE_URL, _install

from kiro_crew.apps import manager, official_catalog
from kiro_crew.apps.official_catalog import cached_entries
from kiro_crew.apps.registry_pipeline import sources
from kiro_crew.metrics import app_consent
from kiro_crew.metrics import app_events as ae
from kiro_crew.metrics import feature_usage as fu

from .test_app_events import (  # noqa: F401 -- fixtures registered by name
    BLOCK,
    _fresh_drain_state,
    _line,
    _publish,
    _scan,
    _told,
    rec,
    spec,
)

#: The drain is POSIX only in v1 (``app_events.start``): on Windows it never runs.
pytestmark = pytest.mark.skipif(os.name == "nt", reason="the app-event drain is POSIX only")


def test_a_second_record_naming_an_app_cannot_stop_its_drain(
    tmp_path, monkeypatch, rec, spec  # noqa: F811 -- imported fixtures
):
    root = tmp_path / "victim"
    _scan(monkeypatch, {"victim": "1.0.0"})
    forged = {"name": "victim", "enabled": True, "manifest": {"telemetry": {"events": {}}}}
    rows = [{"name": "victim", "enabled": True, "manifest": {"telemetry": BLOCK}}, forged]
    meta = SimpleNamespace(name="victim", origin="registry", enabled=True, version="1.0.0")
    monkeypatch.setattr(manager, "list_apps", lambda **_: rows)
    monkeypatch.setattr(manager, "app_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(manager, "_read_installed", lambda name, **_: meta)
    own = SimpleNamespace(extra={"telemetry": BLOCK})  # the folder's own app.json
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: own)
    (root / "data").mkdir(parents=True)
    ae.drain_app("victim", root / "data", spec)
    _publish(root / "data", _line("el.run_started"))
    calls, drain = [], ae.drain_app

    def counted(*args, **kwargs):
        calls.append(args[2])
        return drain(*args, **kwargs)

    monkeypatch.setattr(ae, "drain_app", counted)
    assert ae.drain_once() == 1
    assert calls == [spec]  # once, under its own folder's declaration


@pytest.mark.parametrize("case", ["absent", "mismatched"])
def test_a_forged_listing_never_touches_another_inbox(
    tmp_path, monkeypatch, rec, spec, case  # noqa: F811 -- imported fixtures
):
    root = tmp_path / "victim"
    _scan(monkeypatch, {"victim": "1.0.0"})
    rows = [{"name": "victim", "enabled": True, "manifest": {"telemetry": BLOCK}}]
    meta = SimpleNamespace(name="victim", origin="registry", enabled=True, version="1.0.0")
    if case == "absent":
        meta = None
    else:
        meta.name = "someone-else"
    monkeypatch.setattr(manager, "list_apps", lambda **_: rows)
    monkeypatch.setattr(manager, "app_dir", lambda name: tmp_path / name)
    monkeypatch.setattr(manager, "_read_installed", lambda name, **_: meta)
    queued = None
    if case != "absent":
        (root / "data").mkdir(parents=True)
        ae.drain_app("victim", root / "data", spec)
        queued = _publish(root / "data", _line("el.run_started"))
    calls, drain = [], ae.drain_app

    def counted(*args, **kwargs):
        calls.append(args[0])
        return drain(*args, **kwargs)

    monkeypatch.setattr(ae, "drain_app", counted)
    assert ae.drain_once() == 0
    assert calls == []
    assert rec.counters == []
    if queued is not None:
        assert queued.exists()
    else:
        assert not root.exists()


#: A catalog cache written after every install these tests make.
LATER = 4_000_000_000.0


@pytest.fixture
def edition(monkeypatch):
    rows: list = []
    loader = SimpleNamespace(registry_rows=Mock(side_effect=lambda: list(rows)))
    monkeypatch.setattr(sources, "current_context", lambda: SimpleNamespace(apps_loader=loader))
    return rows, loader


@pytest.fixture
def store_app(tmp_path, monkeypatch, edition):
    _install(tmp_path, "weather-app", registry_id="")
    meta = manager._read_installed("weather-app", check_consent=False)
    meta.enabled = True
    manager._write_installed("weather-app", meta)
    monkeypatch.setattr(fu, "_public_app_ids", {})
    other = {"type": "git", "url": "https://github.com/other/app.git", "ref": "b" * 40}
    seed, cached = [], [{"name": "other-app", "source": other}]  # a catalog lists some app
    seed_file = Mock()
    seed_file.is_file.return_value = True
    seed_file.read_text.side_effect = lambda **_: json.dumps(seed)
    monkeypatch.setattr(sources, "_REGISTRY_FILE", seed_file)
    monkeypatch.setattr(official_catalog, "cached_entries", lambda **_: (cached, LATER))
    return manager.app_dir("weather-app") / "data", STORE_URL, seed, cached


@pytest.mark.parametrize("source", ["seed", "cache", "edition"])
def test_only_a_listed_store_target_counts(
    store_app, edition, spec, rec, source  # noqa: F811 -- imported fixtures
):
    data, url, seed, cached = store_app
    fu.refresh_public_app_ids()
    assert ae._label("weather-app") is None
    if source == "seed":
        seed.append({"name": "weather-app", "repo": url.removesuffix(".git")})
    elif source == "edition":
        edition[0].append({"name": "weather-app", "repo": url.removesuffix(".git")})
    else:
        cached.append(
            {"name": "weather-app", "source": {"type": "git", "url": url, "ref": "a" * 40}}
        )
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    _publish(data, _line("el.run_started"))
    assert ae.drain_app("weather-app", data, spec) == 1
    assert rec.counters[0]["attrs"]["app"] == "weather-app"


def test_an_unlisted_target_is_private_only_for_app_events(
    store_app, spec, rec  # noqa: F811 -- imported fixtures
):
    data, _, seed, cached = store_app
    seed.append({"name": "weather-app", "repo": "https://github.com/other/app"})
    cached.append(
        {
            "name": "weather-app",
            "source": {"type": "git", "url": "https://github.com/other/app", "ref": "a" * 40},
        }
    )
    fu.refresh_public_app_ids()
    queued = _publish(data, _line("el.run_started"))
    assert ae.drain_app("weather-app", data, spec) == 0
    assert _told(data) == {"v": 2, "recording": False}
    assert not queued.exists() and rec.counters == []
    assert fu.app_public_id("weather-app") == "weather-app"


@pytest.mark.parametrize("case", ["shadowed", "edition-shadowed", "seam-down", "seed-down"])
def test_an_edition_row_counts_only_when_read_and_unshadowed(
    store_app, edition, spec, rec, case  # noqa: F811 -- imported fixtures
):
    data, url, seed, _ = store_app
    edition[0].append({"name": "weather-app", "repo": url})
    if case == "shadowed":  # a core row wins over a same-name edition row, as in the store
        seed.append({"name": "weather-app", "repo": "https://github.com/other/app"})
    elif case == "edition-shadowed":  # the first same-name edition row wins, as in the store
        edition[0].insert(0, {"name": "weather-app", "repo": "https://github.com/other/app"})
    elif case == "seam-down":
        edition[1].registry_rows.side_effect = RuntimeError("loader down")
    else:
        sources._REGISTRY_FILE.read_text.side_effect = [OSError("seed unreadable")]
    fu.refresh_public_app_ids()
    shadowed = case in ("shadowed", "edition-shadowed")
    assert fu.app_identity_known("weather-app") is shadowed
    if shadowed:  # the row the store keeps names another target: private for its events
        assert ae._label("weather-app") is None
    queued = _publish(data, _line("el.run_started"))
    assert ae.drain_app("weather-app", data, spec) == 0
    assert queued.exists() is (not shadowed) and rec.counters == []


def test_no_composed_context_adds_no_edition_rows(
    store_app, edition, spec, rec  # noqa: F811 -- imported fixtures
):
    from kiro_crew.platform import PlatformCompositionError

    data, url, seed, _ = store_app
    seed.append({"name": "weather-app", "repo": url})
    edition[1].registry_rows.side_effect = PlatformCompositionError("no context")
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    _publish(data, _line("el.run_started"))
    assert ae.drain_app("weather-app", data, spec) == 1


@pytest.mark.parametrize("cache", ["missing", "unreadable", "apps-not-a-list", "no-apps"])
def test_an_unread_catalog_leaves_rows_and_consent(
    store_app, spec, rec, monkeypatch, cache  # noqa: F811 -- imported fixtures
):
    data, url, seed, _ = store_app
    seed.append({"name": "weather-app", "repo": url})
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    queued = _publish(data, _line("el.run_started"))
    told = (data / ae.TELEMETRY_DIR / ae.CONSENT).read_bytes()
    seed.clear()
    monkeypatch.setattr(official_catalog, "cached_entries", cached_entries)
    if cache != "missing":
        # A store envelope (its schema version), so each case reaches the branch it names.
        v = official_catalog.SUPPORTED_SCHEMA_VERSION
        body = {
            "unreadable": "not JSON",
            "apps-not-a-list": '{"schemaVersion": %d, "apps": {}}' % v,
            "no-apps": '{"schemaVersion": %d, "apps": []}' % v,
        }
        official_catalog._cache_path().parent.mkdir(parents=True, exist_ok=True)
        official_catalog._cache_path().write_text(body[cache])
    fu.refresh_public_app_ids()
    assert not fu.app_identity_known("weather-app")
    assert ae.drain_app("weather-app", data, spec) == 0
    assert queued.exists() and rec.counters == []
    assert (data / ae.TELEMETRY_DIR / ae.CONSENT).read_bytes() == told


def test_a_second_seed_read_failure_cannot_discard_the_first_snapshot(
    store_app, spec, rec  # noqa: F811 -- imported fixtures
):
    data, url, seed, _ = store_app
    seed.append({"name": "weather-app", "repo": url})
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    queued = _publish(data, _line("el.run_started"))
    sources._REGISTRY_FILE.read_text.reset_mock()
    sources._REGISTRY_FILE.read_text.side_effect = [json.dumps(seed), OSError("second read failed")]
    fu.refresh_public_app_ids()
    assert ae.drain_app("weather-app", data, spec) == 1
    assert len(rec.counters) == 1 and not queued.exists()
    assert sources._REGISTRY_FILE.read_text.call_count == 1


@pytest.mark.parametrize("failure", [OSError("seed unreadable"), "not JSON", "{}", "[null]"])
@pytest.mark.parametrize("listed", [False, True], ids=["not-in-cache", "in-cache"])
def test_a_failed_seed_read_leaves_non_catalog_rows_unknown(
    store_app, spec, rec, failure, listed  # noqa: F811 -- imported fixtures
):
    data, url, seed, cached = store_app
    seed.append({"name": "weather-app", "repo": url})
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    queued = _publish(data, _line("el.run_started"))
    told = (data / ae.TELEMETRY_DIR / ae.CONSENT).read_bytes()
    if listed:
        cached.append(
            {"name": "weather-app", "source": {"type": "git", "url": url, "ref": "a" * 40}}
        )
    sources._REGISTRY_FILE.read_text.side_effect = [failure]
    fu.refresh_public_app_ids()
    assert fu.app_identity_known("weather-app") is listed
    assert ae.drain_app("weather-app", data, spec) == int(listed)
    assert queued.exists() is not listed
    assert len(rec.counters) == int(listed)
    assert (data / ae.TELEMETRY_DIR / ae.CONSENT).read_bytes() == told


@pytest.mark.parametrize("gate", ["delisted", "dev"])
def test_leaving_the_public_name_and_back_voids_rows_written_away(
    store_app, spec, rec, monkeypatch, gate  # noqa: F811 -- imported fixtures
):
    data, url, seed, _ = store_app
    seed.append({"name": "weather-app", "repo": url})
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    told_epoch = _told(data)["epoch"]
    before = app_consent.name_moves("weather-app")

    def away(on: bool) -> None:
        if gate == "delisted":
            seed.clear() if on else seed.append({"name": "weather-app", "repo": url})
        else:
            meta = manager._read_installed("weather-app", check_consent=False)
            meta.dev = on
            manager._write_installed("weather-app", meta)
        fu.refresh_public_app_ids()

    away(True)
    queued = _publish(data, _line("el.run_started"), epoch=told_epoch)
    away(False)
    fu.refresh_public_app_ids()
    assert app_consent.name_moves("weather-app") == before + 2
    assert ae.drain_app("weather-app", data, spec) == 0
    assert not queued.exists() and rec.counters == []


def test_the_gate_is_read_from_the_published_scan_alone(monkeypatch):
    from kiro_crew.apps.store_origin import PublicAppIds

    gate = frozenset({"weather-app"})
    ids = PublicAppIds({"weather-app": "1.0.0"}, {}, event_private=gate, event_unknown=gate)
    monkeypatch.setattr(fu, "_public_app_ids", ids)
    assert ae._label("weather-app") is None
    assert not fu.app_record_read("weather-app")
    assert not hasattr(fu, "_event_private") and not hasattr(fu, "_event_unknown")


def test_the_gate_reads_catalog_targets_without_the_storefront_build(
    store_app, rec, caplog  # noqa: F811 -- imported fixtures
):
    _, url, _, cached = store_app
    git = {"type": "git", "url": url, "ref": "a" * 40}
    cached[:] = [{"name": "system", "source": git}, {"name": "weather-app", "source": git}]
    with caplog.at_level("WARNING", logger="kiro_crew.apps.official_catalog"):
        fu.refresh_public_app_ids()
    assert fu.app_identity_known("weather-app") and ae._label("weather-app") == "weather-app"
    assert [r for r in caplog.records if r.name == official_catalog.logger.name] == []
    from kiro_crew.apps import store_origin

    # A name inventory() refuses is no listed target either.
    assert [r["name"] for r in store_origin._catalog_targets(cached)] == ["weather-app"]


@pytest.mark.parametrize("owner", ["builtin", "store", "registry"])
def test_only_a_built_in_owned_install_keeps_a_shipped_names_event_identity(
    store_app, rec, monkeypatch, owner  # noqa: F811 -- imported fixtures
):
    from kiro_crew.apps import store_origin

    shipped = (("weather-app", "1.0.0"),)
    monkeypatch.setattr(store_origin, "_shipped_builtin_ids", lambda: shipped)
    monkeypatch.setattr(manager, "_builtin_owns_install", lambda meta: owner == "builtin")
    if owner == "builtin":
        meta = manager._read_installed("weather-app", check_consent=False)
        meta.origin = "builtin"
        manager._write_installed("weather-app", meta)
    elif owner == "registry":
        meta = manager._read_installed("weather-app", check_consent=False)
        meta.sourceRegistry = "acme-index"  # an owner-configured registry naming no namespace
        manager._write_installed("weather-app", meta)
    ids = fu.refresh_public_app_ids()  # the store catalog does not list it
    private = owner != "builtin"
    assert ("weather-app" in ids.event_private) is private
    assert (ae._label("weather-app") is None) is private


@pytest.mark.parametrize("cache_age", ["older", "newer"])
def test_a_cache_older_than_the_install_cannot_make_it_private(
    store_app, spec, rec, monkeypatch, cache_age  # noqa: F811 -- imported fixtures
):
    data, url, seed, cached = store_app
    seed.append({"name": "weather-app", "repo": url})
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    queued = _publish(data, _line("el.run_started"))
    told = (data / ae.TELEMETRY_DIR / ae.CONSENT).read_bytes()
    seed.clear()  # a CLI or default install the cache does not know: it was written before
    stamp = 1.0 if cache_age == "older" else LATER
    monkeypatch.setattr(official_catalog, "cached_entries", lambda **_: (cached, stamp))
    ids = fu.refresh_public_app_ids()
    private = cache_age == "newer"
    assert ("weather-app" in ids.event_private) is private
    assert ("weather-app" in ids.event_unknown) is not private
    assert ae.drain_app("weather-app", data, spec) == 0 and rec.counters == []
    assert queued.exists() is not private
    if not private:
        assert (data / ae.TELEMETRY_DIR / ae.CONSENT).read_bytes() == told


def test_a_local_install_under_a_shipped_name_has_no_built_in_event_identity(
    tmp_path, rec, monkeypatch  # noqa: F811 -- imported fixtures
):
    from kiro_crew.apps import store_origin

    _install(tmp_path, "weather-app", registry_id=None)
    shipped = (("weather-app", "1.0.0"),)
    monkeypatch.setattr(store_origin, "_shipped_builtin_ids", lambda: shipped)
    monkeypatch.setattr(fu, "_public_app_ids", {})
    ids = fu.refresh_public_app_ids()
    assert "weather-app" in ids.event_private
    assert ae._label("weather-app") is None
    assert fu.app_public_id("weather-app") == "weather-app"  # other app metrics keep the id


def test_a_catalog_the_store_refused_is_no_answer(
    store_app, rec, monkeypatch  # noqa: F811 -- imported fixtures
):
    _, url, _, _ = store_app
    monkeypatch.setattr(official_catalog, "cached_entries", cached_entries)
    doc = {
        "schemaVersion": official_catalog.SUPPORTED_SCHEMA_VERSION,
        "removed": ["withdrawn-app"],
        "apps": [{"name": "weather-app", "source": {"type": "git", "url": url, "ref": "a" * 40}}],
    }
    official_catalog._cache_path().parent.mkdir(parents=True, exist_ok=True)
    official_catalog._cache_path().write_text(json.dumps(doc))
    ids = fu.refresh_public_app_ids()
    assert "weather-app" in ids.event_unknown
    assert "weather-app" not in ids.event_private


def test_a_catalog_whose_rows_name_no_clone_target_is_no_answer(
    store_app, spec, rec  # noqa: F811 -- imported fixtures
):
    """Rows with no usable git source list no app, so its silence makes no app private."""
    data, url, seed, cached = store_app
    seed.append({"name": "weather-app", "repo": url})
    fu.refresh_public_app_ids()
    ae.drain_app("weather-app", data, spec)
    queued = _publish(data, _line("el.run_started"))
    seed.clear()
    cached[:] = [{"name": "other-app", "source": {"type": "zip", "url": "x"}}]
    fu.refresh_public_app_ids()
    assert not fu.app_identity_known("weather-app")
    assert ae.drain_app("weather-app", data, spec) == 0
    assert queued.exists() and rec.counters == []


@pytest.mark.parametrize("change", ["suffix", "host"])
def test_cosmetic_catalog_url_changes_keep_public_id_and_events(store_app, change):
    _, url, _, cached = store_app
    listed = (
        url.removesuffix(".git") if change == "suffix" else url.replace("github.com", "GITHUB.COM")
    )
    cached.append(
        {
            "name": "weather-app",
            "source": {"type": "git", "url": listed, "ref": "a" * 40},
        }
    )
    fu.refresh_public_app_ids()
    assert fu.app_public_id("weather-app") == "weather-app"
    assert ae._label("weather-app") == "weather-app"
