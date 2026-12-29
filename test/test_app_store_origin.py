"""``app_public_id``: which installs keep a public id, read from the install record.

The store origin is decided by the record the install path writes, so these tests go
through ``install_app`` / ``set_app_provenance`` and, end to end, through
``install_from_registry`` itself. No real git or network.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from app_store_origin_helpers import STORE_URL, _install, _manifest, _source

from kiro_crew.apps import manager, registry, store_origin
from kiro_crew.metrics import feature_usage as fu


@pytest.fixture
def labels(monkeypatch):
    """Start from an empty label set; calling it fills the set from disk, as the gateway does."""
    monkeypatch.setattr(fu, "_public_app_ids", {})
    return fu.refresh_public_app_ids


def test_a_store_install_is_its_id(tmp_path, labels):
    _install(tmp_path, "weather-app", registry_id="")
    labels()
    assert fu.app_public_id("weather-app") == "weather-app"


@pytest.mark.parametrize(
    "registry_id",
    [None, "acme-index"],
    ids=["local install", "owner-configured registry"],
)
def test_an_install_from_anywhere_else_is_private(tmp_path, labels, registry_id):
    _install(tmp_path, "weather-app", registry_id=registry_id)
    labels()
    assert fu.app_public_id("weather-app") == "private"


def test_a_registry_record_without_a_source_url_is_private(tmp_path, labels):
    """A record from before provenance was captured cannot show it came from the store."""
    _install(tmp_path, "old-app", registry_id="", url="")
    labels()
    assert fu.app_public_id("old-app") == "private"


def test_a_store_install_in_dev_mode_is_private(tmp_path, labels):
    from dataclasses import replace

    from kiro_crew.apps.manager_records import _read_installed, _write_installed

    _install(tmp_path, "weather-app", registry_id="")
    meta = _read_installed("weather-app")
    assert meta is not None
    _write_installed("weather-app", replace(meta, dev=True))
    labels()
    assert fu.app_public_id("weather-app") == "private"


def test_unknown_names_are_private_and_non_strings_are_other(labels):
    labels()
    assert fu.app_public_id("never-installed") == "private"
    assert fu.app_public_id(None) == "other"
    assert fu.app_public_id(42) == "other"


def test_shipped_builtins_are_their_app_json_name(labels):
    from kiro_crew.apps.discovery import discover_builtin_apps

    labels()
    names = {a["name"] for a in discover_builtin_apps()}
    assert "workflows" in names
    for name in names:
        assert fu.app_public_id(name) == name


def test_a_delisted_app_keeps_its_id(tmp_path, labels, monkeypatch):
    """The id is fixed at install: the catalog is never asked, so a delist changes nothing."""
    _install(tmp_path, "weather-app", registry_id="")

    def _no_catalog(*_a, **_k):
        raise AssertionError("the public id must not read the store catalog")

    monkeypatch.setattr(registry, "get_registry_app", _no_catalog)
    monkeypatch.setattr("kiro_crew.apps.official_catalog.inventory_for_install", _no_catalog)
    labels()
    assert fu.app_public_id("weather-app") == "weather-app"


def test_a_forged_record_only_names_its_own_app(tmp_path, labels, monkeypatch):
    """An edited record can make its own app look like a store install, nothing more.

    The record of a local install is rewritten to the store shape and to point at
    another app. Only the edited app's own directory name becomes public; the name it
    points at stays private, and no catalog is read to decide either.
    """
    from dataclasses import replace

    from kiro_crew.apps import official_catalog
    from kiro_crew.apps.manager_records import _read_installed, _write_installed

    _install(tmp_path, "notes-app", registry_id=None)
    meta = _read_installed("notes-app")
    assert meta is not None
    _write_installed(
        "notes-app",
        replace(
            meta,
            origin="registry",
            source="registry:weather-app",
            sourceUrl=STORE_URL,
            sourceRegistry="",
            dev=False,
        ),
    )

    def _no_catalog(*_a, **_k):
        raise AssertionError("the public id must not read the store catalog")

    monkeypatch.setattr(registry, "get_registry_app", _no_catalog)
    monkeypatch.setattr(official_catalog, "inventory_for_install", _no_catalog)
    monkeypatch.setattr(official_catalog, "cached_entries", _no_catalog)
    labels()
    assert fu.app_public_id("notes-app") == "notes-app"
    assert fu.app_public_id("weather-app") == "private"


def test_a_reinstall_from_a_local_tree_is_private(tmp_path, labels):
    """A new install from elsewhere rewrites the record, so that install is private."""
    _install(tmp_path, "weather-app", registry_id="")
    assert manager.update_app(_source(tmp_path / "local", "weather-app", "2.0.0")).ok
    labels()
    assert fu.app_public_id("weather-app") == "private"


def test_an_unreadable_install_record_is_unread_not_removed(tmp_path, labels):
    """A record there that does not read says nothing about the app's id: the scan names it
    unread, so its last name is kept rather than taken for an uninstall."""
    from kiro_crew.apps.manager import INSTALLED_META_FILENAME
    from kiro_crew.apps.store_origin import public_app_ids

    _install(tmp_path, "weather-app", registry_id="")
    _install(tmp_path, "other-app", registry_id="")
    (manager.app_dir("weather-app") / INSTALLED_META_FILENAME).write_text("{torn", encoding="utf-8")
    ids = public_app_ids()
    assert "weather-app" not in ids and "other-app" in ids
    assert ids.unread == frozenset({"weather-app"})


def _stat_fails_at(monkeypatch, target: Path) -> None:
    """``stat`` and ``lstat`` of *target* fail as a lock or an access fault does."""
    import errno
    import os

    for fn in ("stat", "lstat"):
        real = getattr(os, fn)

        def fails(path, *args, _real=real, **kwargs):
            if str(path) == str(target):
                raise PermissionError(errno.EACCES, "held")
            return _real(path, *args, **kwargs)

        monkeypatch.setattr(os, fn, fails)


@pytest.mark.parametrize("at", ["folder", "record"])
def test_an_app_the_scan_cannot_stat_is_unread_not_gone(tmp_path, labels, monkeypatch, at):
    """A stat that fails says nothing: the app is read on, or named unread, never left out
    (left out, it reads private, and a private app's inbox is deleted unread)."""
    from kiro_crew.apps.manager import INSTALLED_META_FILENAME
    from kiro_crew.apps.store_origin import public_app_ids

    _install(tmp_path, "weather-app", registry_id="")
    folder = manager.app_dir("weather-app")
    if at == "record":
        real = manager._read_installed
        monkeypatch.setattr(
            manager,
            "_read_installed",
            lambda name, **kw: None if name == "weather-app" else real(name, **kw),
        )
    _stat_fails_at(monkeypatch, folder if at == "folder" else folder / INSTALLED_META_FILENAME)
    ids = public_app_ids()
    assert "weather-app" in ids or "weather-app" in ids.unread


def test_a_folder_check_reads_the_disk_each_time(tmp_path):
    """Never cached: an app folder made after a check is seen by the next one."""
    from kiro_crew.apps.store_origin import _maybe_app_folder

    folder = tmp_path / "late-app"
    assert not _maybe_app_folder(folder)
    folder.mkdir()
    assert _maybe_app_folder(folder)


def test_a_folder_named_like_a_record_is_no_record(tmp_path):
    """Only a file (or a link) can be an install record: a folder at its name never reads,
    so it would hold the app unread for good."""
    from kiro_crew.apps.store_origin import _record_there

    (tmp_path / "installed.json").mkdir()
    assert not _record_there(tmp_path / "installed.json")


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="POSIX links")
def test_a_dangling_link_at_a_records_name_is_no_record(tmp_path):
    """A link to nothing never reads either: the app is not held unread for good."""
    from kiro_crew.apps.store_origin import _record_there

    (tmp_path / "installed.json").symlink_to(tmp_path / "gone.json")
    assert not _record_there(tmp_path / "installed.json")
    (tmp_path / "gone.json").write_text("{}", encoding="utf-8")
    assert _record_there(tmp_path / "installed.json")


def test_an_apps_folder_the_scan_cannot_stat_fails_the_scan(tmp_path, labels, monkeypatch):
    """Not an empty scan: every app would read private. A failed scan keeps the last names."""
    from kiro_crew.apps.store_origin import public_app_ids

    _install(tmp_path, "weather-app", registry_id="")
    root = manager.apps_dir()
    # Python 3.13+: Path.is_dir answers false for any error, so a return to it must fail here.
    real_is_dir, real = type(root).is_dir, type(root).iterdir
    monkeypatch.setattr(
        type(root), "is_dir", lambda self: False if self == root else real_is_dir(self)
    )

    def unlisted(self):
        if self == root:
            raise PermissionError(13, "held")
        return real(self)

    monkeypatch.setattr(type(root), "iterdir", unlisted)
    _stat_fails_at(monkeypatch, root)
    with pytest.raises(OSError):
        public_app_ids()


def test_an_uninstalled_store_app_drops_out(tmp_path, labels):
    _install(tmp_path, "weather-app", registry_id="")
    labels()
    assert fu.app_public_id("weather-app") == "weather-app"
    assert manager.uninstall_app("weather-app").ok
    labels()
    assert fu.app_public_id("weather-app") == "private"


def test_a_failed_refresh_keeps_the_last_set(monkeypatch):
    monkeypatch.setattr(fu, "_public_app_ids", {"weather-app": "1.0.0"})

    def _boom() -> dict[str, str]:
        raise OSError("unreadable")

    monkeypatch.setattr(store_origin, "public_app_ids", _boom)
    fu.refresh_public_app_ids()
    assert fu.app_public_id("weather-app") == "weather-app"


def test_an_app_lifecycle_refresh_rebuilds_the_ids(monkeypatch):
    """Boot and every app install, update or uninstall run ``refresh_app_state``."""
    from kiro_crew.apps import builtin_adoption_gate, hidden_sessions
    from kiro_crew.dashboard.state_parts import slots_push

    calls: list[int] = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: calls.append(1))
    monkeypatch.setattr(hidden_sessions, "refresh_hiding_apps", lambda: None)
    monkeypatch.setattr(builtin_adoption_gate, "refresh_gate_app_trust", lambda: None)
    slots_push.refresh_app_state()
    assert calls == [1]


def test_the_reconciler_tick_does_not_rescan_the_ids(monkeypatch):
    """The tick re-runs the tool gate's publish; that publish leaves the ids alone."""
    from kiro_crew.apps import builtin_adoption_gate

    calls: list[int] = []
    monkeypatch.setattr(fu, "refresh_public_app_ids", lambda: calls.append(1))
    monkeypatch.setattr(store_origin, "public_app_ids", lambda: calls.append(2) or {})
    monkeypatch.setattr("kiro_crew.hooks.set_builtin_app_names", lambda _v: None)
    monkeypatch.setattr("kiro_crew.hooks.set_builtin_app_mcp_servers", lambda _v: None)
    monkeypatch.setattr("kiro_crew.hooks.set_builtin_app_agents", lambda _v: None)
    builtin_adoption_gate._publish()
    assert calls == []


def test_the_installed_counter_closes_via(monkeypatch):
    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        "kiro_crew.metrics.events.emit_counter", lambda n, a: seen.append((n, dict(a)))
    )
    monkeypatch.setattr(fu, "_public_app_ids", {"weather-app": "1.2.3"})
    fu.record_app_installed("weather-app", "store")
    fu.record_app_installed("weather-app", "default")
    fu.record_app_installed("mine", "a-url")
    v = "entity_version"
    assert seen == [
        (fu.APP_INSTALLED, {"app": "weather-app", "via": "store", v: "1.2.3"}),
        (fu.APP_INSTALLED, {"app": "weather-app", "via": "default", v: "1.2.3"}),
        (fu.APP_INSTALLED, {"app": "private", "via": "other", v: "private"}),
    ]


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("1.2.3", "1.2.3"),
        ("2026.11.20", "2026.11.20"),
        ("12345.1.1", "other"),
        ("1.2.3-beta", "other"),
        ("1.2.3+build.7", "other"),
        ("1.2", "other"),
        ("", "other"),
    ],
)
def test_the_public_version_keeps_only_plain_numbers(monkeypatch, version, expected):
    monkeypatch.setattr(fu, "_public_app_ids", {"weather-app": version})
    assert fu.app_public_version("weather-app") == expected


def test_a_private_app_version_is_private(monkeypatch):
    monkeypatch.setattr(fu, "_public_app_ids", {"weather-app": "1.2.3"})
    assert fu.app_public_version("mine") == "private"
    assert fu.app_public_version(None) == "other"


def test_the_version_is_read_from_the_install_record(tmp_path, labels):
    _install(tmp_path, "weather-app", registry_id="")
    labels()
    assert fu.app_public_version("weather-app") == "1.0.0"
    from kiro_crew.apps.discovery import discover_builtin_apps

    shipped = {a["name"]: a["version"] for a in discover_builtin_apps()}
    assert fu._public_app_ids["workflows"] == shipped["workflows"]


# -- end to end through install_from_registry ---------------------------------


@pytest.fixture
def _registry_install(monkeypatch, tmp_path):
    """Admit a registry install whose clone 'produces' a local tree."""
    monkeypatch.setattr("kiro_crew.apps.execution.third_party_execution_allowed", lambda: True)
    monkeypatch.setattr(registry, "app_admission_denied", lambda *a, **k: None)
    # No real git runs here, so a runner without git must not refuse the install.
    monkeypatch.setattr(registry, "git_unavailable_refusal", lambda _n: None)
    monkeypatch.setattr(
        "kiro_crew.apps.registry_pipeline.install.git_unavailable_refusal", lambda _n: None
    )
    monkeypatch.setattr("kiro_crew.apps.official_catalog.inventory_for_install", lambda n: None)
    clone = _source(tmp_path / "clone", "weather-app")

    async def _fake_clone_build(git_url, app_name, log_lines, branch="main", **kwargs):
        return {"ok": True, "pkg_dir": clone}

    monkeypatch.setattr(registry, "_clone_build_app", _fake_clone_build)
    monkeypatch.setattr(
        registry, "_fetch_app_manifest", AsyncMock(return_value=_manifest("weather-app"))
    )

    def _use(entry: dict) -> None:
        monkeypatch.setattr(registry, "get_registry_app", lambda n: entry)

    return _use


@pytest.fixture
def installed_counts(monkeypatch):
    """Every ``kirocrew.app.installed`` point recorded, as ``(app, via)``."""
    seen: list[tuple[object, object]] = []

    def _emit(name, attrs):
        if name == fu.APP_INSTALLED:
            seen.append((attrs.get("app"), attrs.get("via")))

    monkeypatch.setattr("kiro_crew.metrics.events.emit_counter", _emit)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("extra", "expected"),
    [({}, "weather-app"), ({"_registry": "acme-index"}, "private")],
    ids=["store catalog row", "owner-configured registry row"],
)
async def test_install_from_registry_end_to_end(
    _registry_install, labels, installed_counts, extra, expected
):
    entry = {"name": "weather-app", "gitUrl": STORE_URL, "repo": STORE_URL, "branch": "main"}
    _registry_install({**entry, **extra})
    result = await registry.install_from_registry("weather-app")
    assert result["ok"] is True, result.get("error")
    assert installed_counts == [(expected, "store")]
    labels()
    assert fu.app_public_id("weather-app") == expected


@pytest.mark.asyncio
async def test_a_default_install_counts_once_and_an_update_does_not(
    _registry_install, labels, installed_counts, monkeypatch
):
    entry = {"name": "weather-app", "gitUrl": STORE_URL, "repo": STORE_URL, "branch": "main"}
    _registry_install(entry)
    first = await registry.install_from_registry("weather-app", via="default")
    assert first["ok"] is True, first.get("error")
    # The update resolves the same row (its pin check is not under test here).
    monkeypatch.setattr(
        "kiro_crew.apps.registry_pipeline.install._resolve_install_entry",
        lambda _n: (dict(entry), ""),
    )
    again = await registry.install_from_registry("weather-app")
    assert again["ok"] is True, again.get("error")
    assert installed_counts == [("weather-app", "default")]


@pytest.fixture
def lifecycle_counts(monkeypatch):
    """Every ``kirocrew.app.*`` lifecycle point recorded, as ``(name, attrs)``."""
    seen: list[tuple[str, dict]] = []
    names = (fu.APP_INSTALLED, fu.APP_UPDATED, fu.APP_UNINSTALLED)

    def _emit(name, attrs):
        if name in names:
            seen.append((name, dict(attrs)))

    monkeypatch.setattr("kiro_crew.metrics.events.emit_counter", _emit)
    return seen


@pytest.mark.asyncio
async def test_an_update_counts_one_updated_with_the_new_version(
    _registry_install, labels, lifecycle_counts, monkeypatch, tmp_path
):
    entry = {"name": "weather-app", "gitUrl": STORE_URL, "repo": STORE_URL, "branch": "main"}
    _registry_install(entry)
    assert (await registry.install_from_registry("weather-app"))["ok"] is True
    monkeypatch.setattr(
        "kiro_crew.apps.registry_pipeline.install._resolve_install_entry",
        lambda _n: (dict(entry), ""),
    )
    _source(tmp_path / "clone", "weather-app", "1.1.0")
    again = await registry.install_from_registry("weather-app")
    assert again["ok"] is True, again.get("error")
    app = {"app": "weather-app", "via": "store"}
    assert lifecycle_counts == [
        (fu.APP_INSTALLED, {**app, "entity_version": "1.0.0"}),
        (fu.APP_UPDATED, {**app, "entity_version": "1.1.0"}),
    ]


@pytest.mark.asyncio
async def test_an_older_concurrent_refresh_does_not_relabel_the_update(
    labels, lifecycle_counts, monkeypatch
):
    """Another app's older scan lands on the shared map while this count waits."""
    monkeypatch.setattr(store_origin, "public_app_ids", lambda: {"weather-app": "1.1.0"})
    real_to_thread = asyncio.to_thread

    async def _to_thread_then_stale_refresh(func, *args, **kwargs):
        result = await real_to_thread(func, *args, **kwargs)
        monkeypatch.setattr(fu, "_public_app_ids", {"weather-app": "1.0.0"})
        return result

    monkeypatch.setattr(store_origin.asyncio, "to_thread", _to_thread_then_stale_refresh)
    await store_origin.count_install("weather-app", "store", was_installed=True)
    assert lifecycle_counts == [
        (fu.APP_UPDATED, {"app": "weather-app", "via": "store", "entity_version": "1.1.0"})
    ]


@pytest.mark.parametrize("keep_data", [True, False])
def test_an_uninstall_counts_once_with_the_removed_version(
    tmp_path, labels, lifecycle_counts, keep_data
):
    _install(tmp_path, "weather-app", registry_id="")
    labels()
    assert manager.uninstall_app("weather-app", keep_data=keep_data).ok
    assert lifecycle_counts == [
        (
            fu.APP_UNINSTALLED,
            {"app": "weather-app", "entity_version": "1.0.0", "keep_data": str(keep_data).lower()},
        )
    ]


def test_an_uninstall_in_a_process_that_never_filled_the_map_names_the_app(
    tmp_path, labels, lifecycle_counts
):
    """A CLI uninstall: nothing filled the map, so the uninstall reads the record itself."""
    _install(tmp_path, "weather-app", registry_id="")
    assert fu._public_app_ids == {}
    assert manager.uninstall_app("weather-app").ok
    assert lifecycle_counts == [
        (
            fu.APP_UNINSTALLED,
            {"app": "weather-app", "entity_version": "1.0.0", "keep_data": "true"},
        )
    ]


def test_a_failed_uninstall_is_not_counted(labels, lifecycle_counts):
    labels()
    assert not manager.uninstall_app("never-installed").ok
    assert lifecycle_counts == []


@pytest.mark.asyncio
async def test_a_raising_recorder_leaves_install_and_uninstall_results_unchanged(
    _registry_install, labels, monkeypatch, tmp_path
):
    def _boom(*_a, **_k):
        raise RuntimeError("recorder down")

    for name in ("record_app_installed", "record_app_updated", "record_app_uninstalled"):
        monkeypatch.setattr(fu, name, _boom)
    entry = {"name": "weather-app", "gitUrl": STORE_URL, "repo": STORE_URL, "branch": "main"}
    _registry_install(entry)
    first = await registry.install_from_registry("weather-app")
    assert first["ok"] is True, first.get("error")
    monkeypatch.setattr(
        "kiro_crew.apps.registry_pipeline.install._resolve_install_entry",
        lambda _n: (dict(entry), ""),
    )
    again = await registry.install_from_registry("weather-app")
    assert again["ok"] is True, again.get("error")
    gone = manager.uninstall_app("weather-app")
    assert gone.ok, gone.error
    assert manager.get_app("weather-app") is None


def test_a_local_install_is_not_counted_and_is_private(tmp_path, labels, installed_counts):
    """A local folder never goes through the registry install, and its label is private."""
    _install(tmp_path, "weather-app", registry_id=None)
    labels()
    assert installed_counts == []
    fu.record_app_installed("weather-app", "store")
    assert installed_counts == [("private", "store")]


# -- registries an edition names -------------------------------------------------

REGISTRY_REPO = "https://forge.example.com/org/app-registry.git"


def _edition(rows, listed: "tuple[str, ...]" = ("weather-app", "notes-app"), url=STORE_URL):
    """Run with an edition whose ``AppsLoader.default_registries()`` returns *rows*.

    Each pinned registry's index cache then lists *listed* at clone target *url*.
    """
    import dataclasses

    from kiro_crew.apps.registry_pipeline.caches import (
        _external_registry_cache_identity,
        _write_external_registry_cache,
    )
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.defaults import DefaultAppsLoader

    class _Loader(DefaultAppsLoader):
        def default_registries(self):
            if isinstance(rows, Exception):
                raise rows
            return rows

    base = build_default_context(KiroCrewConfig())
    ctx_mod.set_context(dataclasses.replace(base, apps_loader=_Loader()))
    if isinstance(rows, Exception):
        return
    for reg in registry._pinned_registries():
        _write_external_registry_cache(
            _external_registry_cache_identity(reg),
            [{"name": name, "gitUrl": url} for name in listed],
        )


def _row(name: str = "acme-index", namespace: object = "acme", repo: str = REGISTRY_REPO) -> dict:
    return {
        "name": name,
        "repo": repo,
        "branch": "main",
        "trust": "owner",
        "appNamespace": namespace,
    }


def test_an_app_from_a_registry_the_edition_named_gets_the_namespace(tmp_path, labels, monkeypatch):
    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    _install(tmp_path, "notes-app", registry_id="other-index")
    ids = labels()
    assert fu.app_public_id("weather-app") == "acme.weather-app"
    assert fu.app_public_version("weather-app") == "1.0.0"
    assert fu.app_public_id("notes-app") == "private"
    assert ids is not None and ids.names == {"weather-app": "acme.weather-app"}


def test_a_registry_reread_that_would_fail_is_never_taken(tmp_path, labels, monkeypatch):
    """The rows read once are the rows judged: a second read of them, which answers ``[]``
    on its own failure, never decides, so their apps keep their names (never private)."""
    from kiro_crew.apps.registry_pipeline import sources

    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    judged = sources._pinned_registries

    def reread_fails(rows=None):
        return [] if rows is None else judged(rows)

    monkeypatch.setattr(registry, "_pinned_registries", reread_fails)
    monkeypatch.setattr(sources, "_pinned_registries", reread_fails)
    ids = labels()
    assert ids is not None and ids.names == {"weather-app": "acme.weather-app"}
    assert fu.app_public_id("weather-app") == "acme.weather-app"


def test_edition_rows_a_generator_yields_are_judged_whole(tmp_path, labels, monkeypatch):
    """A one-shot iterable of rows is read once and judged whole: its apps keep their names."""
    from kiro_crew.platform import current_context

    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    loader = current_context().apps_loader
    monkeypatch.setattr(loader, "default_registries", lambda: (r for r in [_row()]))
    ids = labels()
    assert ids is not None and ids.names == {"weather-app": "acme.weather-app"}


def test_the_registry_id_matches_like_the_build_pins_it(tmp_path, labels, monkeypatch):
    """The comparison key is the registry identity key, so case does not split one registry."""
    _edition([_row(name="Acme-Index")])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "acme.weather-app"


@pytest.mark.parametrize(
    "namespace",
    ["Acme", "acme!", "", 7, None, "a" * 60],
    ids=["upper case", "bad char", "empty", "not a string", "missing", "id over 64"],
)
def test_a_namespaced_id_a_sink_would_refuse_stays_private(
    tmp_path, labels, monkeypatch, namespace
):
    _edition([_row(namespace=namespace)])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "private"
    assert fu.app_public_version("weather-app") == "private"


def test_a_row_the_build_could_not_pin_names_nothing(tmp_path, labels, monkeypatch):
    """A plaintext repo is not pinned (``_pinned_registries``), so its namespace is ignored."""
    _edition([_row(repo="http://forge.example.com/org/app-registry.git")])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "private"


def test_a_dev_mode_app_from_a_named_registry_is_private(tmp_path, labels, monkeypatch):
    from dataclasses import replace

    from kiro_crew.apps.manager_records import _read_installed, _write_installed

    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    meta = _read_installed("weather-app")
    assert meta is not None
    _write_installed("weather-app", replace(meta, dev=True))
    labels()
    assert fu.app_public_id("weather-app") == "private"


@pytest.mark.parametrize("broken", ["rows", "pinned list"])
def test_a_raising_edition_leaves_every_other_id_as_it_was(tmp_path, labels, monkeypatch, broken):
    if broken == "rows":
        _edition(RuntimeError("edition down"))
    else:
        _edition([_row()])
        monkeypatch.setattr(
            "kiro_crew.apps.registry._pinned_registries",
            lambda: (_ for _ in ()).throw(RuntimeError("pinned list down")),
        )
    _install(tmp_path, "weather-app", registry_id="")
    _install(tmp_path, "notes-app", registry_id="acme-index")
    ids = labels()
    assert ids is not None
    assert fu.app_public_id("weather-app") == "weather-app"
    assert fu.app_public_id("notes-app") == "private"
    assert "workflows" in ids
    # The registry app's name is unknown, not private: a lookup that failed is no answer.
    assert ids.unread == {"notes-app"}


def test_a_raising_edition_hides_names_from_every_other_destination():
    """A reader is built once: one built while the rows did not read must still hide a name
    a later refresh publishes, so a failed read counts as "names may exist"."""
    from kiro_crew.metrics.destination_filter import hides_entity_names

    _edition(RuntimeError("edition down"))
    assert store_origin.edition_names_apps()
    assert hides_entity_names(object())
    assert not hides_entity_names(object(), operator_owned=True)
    _edition([])
    assert not store_origin.edition_names_apps()  # rows that read and name none


def test_with_no_record_naming_a_registry_the_edition_is_never_asked(tmp_path, labels, monkeypatch):
    """The default build: the scan is today's, and its names are empty."""

    def _never():
        raise AssertionError("no record names a registry; the edition must not be read")

    monkeypatch.setattr(store_origin, "_registry_namespaces", _never)
    _install(tmp_path, "weather-app", registry_id="")
    _install(tmp_path, "notes-app", registry_id=None)
    ids = labels()
    assert ids is not None and ids.names == {}
    assert fu.app_public_id("weather-app") == "weather-app"
    assert fu.app_public_id("notes-app") == "private"


def test_an_uninstall_counts_the_namespaced_id(tmp_path, labels, lifecycle_counts, monkeypatch):
    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert manager.uninstall_app("weather-app").ok
    assert lifecycle_counts == [
        (
            fu.APP_UNINSTALLED,
            {"app": "acme.weather-app", "entity_version": "1.0.0", "keep_data": "true"},
        )
    ]


def test_a_name_an_operator_registry_also_claims_stays_private(tmp_path, labels, monkeypatch):
    """The operator's own ``acme-index`` predates the pin: neither is served, nothing named."""
    from kiro_crew.config.integration_sections import ExternalRegistryConfig
    from kiro_crew.config.loader import KiroCrewConfig

    real_load = KiroCrewConfig.load

    def _load(cls, *a, **k):
        cfg = real_load(*a, **k)
        cfg.registries = [
            ExternalRegistryConfig(name="acme-index", repo="https://forge.example.com/me/mine.git")
        ]
        return cfg

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_load))
    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "private"
    assert fu.app_public_version("weather-app") == "private"


@pytest.mark.parametrize(
    ("listed", "url"),
    [((), STORE_URL), (("weather-app",), "https://forge.example.com/me/other.git")],
    ids=["app not listed", "listed at another repository"],
)
def test_an_app_the_pinned_index_does_not_list_at_its_source_stays_private(
    tmp_path, labels, listed, url
):
    """A record left from an earlier registry of that name names another repository."""
    _edition([_row()], listed=listed, url=url)
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "private"


def test_a_row_the_build_rejected_cannot_lend_its_namespace(tmp_path, labels):
    """A same-named plaintext row is dropped by the pipeline, and so is its namespace."""
    _edition(
        [_row(), _row(namespace="other", repo="http://forge.example.com/org/app-registry.git")]
    )
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "acme.weather-app"


def test_a_repo_only_row_names_its_apps(tmp_path, labels):
    """A row with no ``name`` is identified by its repo, as the pipeline does."""
    row = _row()
    del row["name"]
    _edition([row])
    _install(tmp_path, "weather-app", registry_id=REGISTRY_REPO)
    labels()
    assert fu.app_public_id("weather-app") == "acme.weather-app"


@pytest.mark.skipif(os.name == "nt", reason="the app-event drain is POSIX only")
@pytest.mark.parametrize("broken", ["index missing", "edition raises", "rows raise"])
def test_a_named_registry_that_did_not_read_leaves_its_apps_unknown(
    tmp_path, labels, monkeypatch, broken
):
    """A missing index cache is not an index that lists nothing, and rows that raise are not
    rows that name nothing: the app's name is unknown, not private, so the
    drain leaves its queued rows alone and counts them once the registry reads again."""
    from unittest.mock import patch

    from kiro_crew.apps import telemetry_block
    from kiro_crew.apps.registry_pipeline.caches import (
        _external_registry_cache_identity,
        _external_registry_cache_path,
    )
    from kiro_crew.metrics import app_consent
    from kiro_crew.metrics import app_events as ae
    from kiro_crew.metrics import provider

    class _Rec:
        enabled = True

        def __init__(self) -> None:
            self.counted: list[dict] = []

        def counter(self, name, value=1, **kwargs) -> None:
            self.counted.append(kwargs.get("attrs") or {})

    block = {"events": {"el.run_started": {}}}
    spec, errors = telemetry_block.parse(block)
    assert errors == [] and spec is not None
    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index", telemetry=block)
    meta = manager._read_installed("weather-app", check_consent=False)
    meta.enabled = True
    manager._write_installed("weather-app", meta)
    labels()
    data = manager.app_dir("weather-app") / "data"
    rec = _Rec()
    with (
        patch.object(provider, "get_recorder", return_value=rec),
        patch.object(provider, "_recorder", rec),
        patch.object(provider, "_built_consent", True),
    ):
        with provider._lock:
            app_consent.note_built(True, True)
        ae.drain_app("weather-app", data, spec, app_root=data.parent)
        told = json.loads((data / ae.TELEMETRY_DIR / ae.CONSENT).read_text())
        inbox = data / ae.TELEMETRY_DIR / ae.INBOX
        row = {"v": 2, "epoch": told["epoch"], "event": "el.run_started", "attrs": {}}
        (inbox / "1-ab12.jsonl").write_text(json.dumps(row) + "\n")
        with contextlib.ExitStack() as unread:
            if broken == "index missing":
                for reg in registry._pinned_registries():
                    _external_registry_cache_path(_external_registry_cache_identity(reg)).unlink()
            elif broken == "edition raises":
                _edition(RuntimeError("edition down"))  # default_registries() raises
            else:
                unread.enter_context(
                    patch.object(
                        store_origin, "_registry_namespaces", side_effect=RuntimeError("bad row")
                    )
                )
            ids = labels()
            assert ids is not None and ids.unread == {"weather-app"}
            assert fu.app_public_id("weather-app") == "private"
            assert not fu.app_identity_known("weather-app")
            assert ae.drain_app("weather-app", data, spec, app_root=data.parent) == 0
            assert [p.name for p in inbox.iterdir()] == ["1-ab12.jsonl"]
        _edition([_row()])  # the registry reads again
        labels()
        assert ae.drain_app("weather-app", data, spec, app_root=data.parent) == 1
    assert rec.counted[0]["app"] == "acme.weather-app"


@pytest.mark.parametrize("failure", ["raises", "defaults"])
def test_an_unread_operator_registry_config_leaves_namespace_unknown(
    tmp_path, labels, monkeypatch, failure
):
    from kiro_crew.config import load_memo
    from kiro_crew.config.loader import KiroCrewConfig

    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")

    def unread(*args, **kwargs):
        if failure == "raises":
            raise OSError("operator config unreadable")
        config = KiroCrewConfig()
        config._base_unreadable = True
        return config

    monkeypatch.setattr(KiroCrewConfig, "load", unread)
    monkeypatch.setattr(load_memo, "memoized", lambda key, load, select: select(load()))
    ids = labels()
    assert "weather-app" in ids.unread
    assert "weather-app" not in ids.names
    # Other registry consumers retain their established best-effort fallback.
    assert registry._effective_registries()


@pytest.mark.parametrize(
    "listing", [STORE_URL.removesuffix(".git"), STORE_URL.replace("github.com", "GITHUB.COM")]
)
def test_cosmetic_registry_url_changes_keep_public_id_and_events(tmp_path, labels, listing):
    from kiro_crew.metrics import app_events

    _edition([_row()], url=listing)
    _install(tmp_path, "weather-app", registry_id="acme-index")
    labels()
    assert fu.app_public_id("weather-app") == "acme.weather-app"
    assert app_events._label("weather-app") == "acme.weather-app"


@pytest.mark.parametrize(
    "layer", ["_base_unreadable", "_overlay_unreadable", "_config_layer_unread"]
)
def test_unparsed_registry_config_is_unknown_even_with_a_digest(
    tmp_path, labels, monkeypatch, layer
):
    from kiro_crew.config.loader import KiroCrewConfig

    _edition([_row()])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    config = KiroCrewConfig()
    config._content_digest = "digest-of-malformed-document"
    setattr(config, layer, True)
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: config)
    ids = labels()
    assert "weather-app" in ids.unread
    assert "weather-app" not in ids.names


def test_no_declared_namespace_never_reads_operator_config(tmp_path, labels, monkeypatch):
    from kiro_crew.config.loader import KiroCrewConfig

    _edition([_row(namespace=None)])
    _install(tmp_path, "weather-app", registry_id="acme-index")
    calls = []

    def unread():
        calls.append(True)
        raise OSError("operator config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", unread)
    assert store_origin._registry_namespaces() == {}
    assert calls == []
    ids = labels()
    assert "weather-app" not in ids.unread
