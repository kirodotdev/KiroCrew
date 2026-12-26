"""The host-grants seam (``kiro_crew.apps.builtin_host_grants``).

The core names no built-in app; what a shipped built-in asks of the host is data in its
own ``host_grants`` submodule. These tests pin three things: the seam is empty when no
built-in ships grants, a row can grant only its own app inside its own namespace, and
the answers the core reads from Dev Fleet's frozen pin row are exactly the ones the
gateway applies to a record adopted under pin trust.
"""

from __future__ import annotations

import types

import pytest
from pin_table_helpers import pin_nothing

from kiro_crew.apps import builtin_host_grants as seam

_DEV_FLEET_STRICT = frozenset(
    {
        "/api/apps/dev-fleet/pod/up",
        "/api/apps/dev-fleet/pod/restart",
        "/api/apps/dev-fleet/pod/down",
        "/api/apps/dev-fleet/pod/status",
        "/api/apps/dev-fleet/pod/list",
    }
)
_DEV_FLEET_RELAY = frozenset({"/api/apps/dev-fleet/pod-token", "/apps/dev-fleet/api/pod/token"})
_DEV_FLEET_OWNER_HELD_API = frozenset({"=/api/apps/dev-fleet/pod-relay"})


@pytest.fixture
def fresh_cache():
    """The loader caches once per process; a case that changes its inputs re-reads."""
    seam.builtin_host_grants.cache_clear()
    yield
    seam.builtin_host_grants.cache_clear()


def test_empty_when_no_builtin_ships_grants(monkeypatch, tmp_path, fresh_cache) -> None:
    """No shipped copy and no pin row grants anything, so every reader answers empty. The
    shipped table's Dev Fleet row froze grants, so an empty table stands in for it."""
    from kiro_crew.apps import builtins

    monkeypatch.setattr(builtins, "BUILTIN_NAMES", ["workflows", "ops_mission_control"])
    pin_nothing(monkeypatch, tmp_path)
    seam._read_frozen_host_grants.cache_clear()
    assert seam.frozen_host_grants() == ()
    assert seam.builtin_host_grants() == ()
    assert seam.build_rlimit_apps() == frozenset()
    assert seam.backend_env_names() == ()
    assert seam.backend_env_prefixes() == ()
    assert seam.config_top_keys() == frozenset()
    assert seam.strict_internal_paths() == frozenset()
    assert seam.relay_credential_paths() == frozenset()
    assert seam.owner_held_api_entries("dev-fleet") == frozenset()


def test_a_listed_package_absent_from_the_build_grants_nothing(monkeypatch, fresh_cache) -> None:
    from kiro_crew.apps import builtins

    monkeypatch.setattr(builtins, "BUILTIN_NAMES", ["no_such_builtin"])
    assert seam.builtin_host_grants() == ()


def _dev_fleet_adopted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the adoption gate as a host that adopted Dev Fleet from its pin row."""
    from kiro_crew.apps import builtin_adoption_gate

    monkeypatch.setattr(
        builtin_adoption_gate, "adopted_under_pin_trust", lambda name: name == "dev-fleet"
    )


def test_dev_fleet_grants_are_what_the_gateway_applies(monkeypatch, fresh_cache) -> None:
    _dev_fleet_adopted(monkeypatch)
    assert seam.build_rlimit_apps() == frozenset({"dev-fleet"})
    assert seam.backend_env_names() == ("KIROCREW_DEVFLEET_REPO",)
    assert seam.backend_env_prefixes() == ("KIROCREW_DEVFLEET_BIN_",)
    assert seam.config_top_keys() == frozenset({"dev_fleet"})
    assert seam.strict_internal_paths() == _DEV_FLEET_STRICT
    assert seam.relay_credential_paths() == _DEV_FLEET_RELAY
    assert seam.held_api_entries("dev-fleet") == _DEV_FLEET_OWNER_HELD_API
    assert seam.owner_held_api_entries("issue-radar") == frozenset()


def test_the_exact_entry_mark_is_the_app_scopes() -> None:
    from kiro_crew.dashboard import token_auth_app_scope

    assert seam._EXACT_API_ENTRY_MARK == token_auth_app_scope.EXACT_API_ENTRY_MARK


def test_the_core_tables_carry_the_grants(monkeypatch, fresh_cache) -> None:
    """The core tables a grant feeds hold it: the strict set the middleware chains build
    once the boot adopts the record, and the relay's refusal on each call."""
    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.kiro_relay import limits

    _dev_fleet_adopted(monkeypatch)
    assert _DEV_FLEET_STRICT <= server._strict_internal_api_paths()
    assert "/api/apps/dev-fleet/pod" not in server._strict_internal_api_paths()
    assert all(limits.is_local_credential_path(path) for path in _DEV_FLEET_RELAY)


_VALID = {"app": "dev-fleet"}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (["not", "a", "mapping"], "must be a mapping"),
        ({**_VALID, "surprise": True}, "unknown keys"),
        ({"app": "issue-radar"}, "may grant only itself"),
        ({**_VALID, "build_rlimit": "yes"}, "must be a bool"),
        ({**_VALID, "config_top_keys": "dev_fleet"}, "sequence of non-empty strings"),
        ({**_VALID, "backend_env_names": ("AWS_SECRET_ACCESS_KEY",)}, "only KIROCREW_"),
        ({**_VALID, "backend_env_prefixes": ("KIROCREW_",)}, "only KIROCREW_"),
        ({**_VALID, "strict_internal_paths": ("/api/send-message",)}, "own namespace"),
        (
            {**_VALID, "strict_internal_paths": ("/api/apps/issue-radar/x",)},
            "own namespace",
        ),
        ({**_VALID, "strict_internal_paths": ("/api/apps/dev-fleet/",)}, "own namespace"),
        ({**_VALID, "relay_credential_paths": ("/api/token/local",)}, "own namespace"),
        (
            {**_VALID, "owner_held_api_entries": ("/api/apps/dev-fleet/pod-relay",)},
            "not an exact entry",
        ),
        ({**_VALID, "owner_held_api_entries": ("=/api/apps/issue-radar/x",)}, "not an exact"),
        ({**_VALID, "owner_held_api_entries": ("=/api/send-message",)}, "not an exact entry"),
        ({**_VALID, "owner_held_api_entries": ("=/api/apps/dev-fleet/",)}, "not an exact entry"),
    ],
)
def test_a_malformed_or_overreaching_row_raises(raw, message) -> None:
    with pytest.raises(ValueError, match=message):
        seam._parse("dev_fleet", raw)


def test_a_grants_module_without_the_mapping_raises(monkeypatch, tmp_path, fresh_cache) -> None:
    """A shipped grants file that stopped defining ``HOST_GRANTS`` is a loud fault, not
    an app silently losing what it asked for."""
    from kiro_crew.apps import builtins

    (tmp_path / "fixture_app").mkdir()
    (tmp_path / "fixture_app" / "host_grants.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(builtins, "__file__", str(tmp_path / "__init__.py"))
    monkeypatch.setattr(builtins, "BUILTIN_NAMES", ["fixture_app"])
    real = seam.importlib.import_module

    def fake(name: str):
        if name.endswith(".fixture_app.host_grants"):
            return types.ModuleType(name)
        return real(name)

    monkeypatch.setattr(seam.importlib, "import_module", fake)
    with pytest.raises(ValueError, match="must be a mapping"):
        seam.builtin_host_grants()


def test_the_boot_wave_spawns_every_app_together(monkeypatch) -> None:
    """One wave: no app is held back from the others."""
    import kiro_crew.apps.backend as bmod

    monkeypatch.setattr(bmod, "_reap_stale_app_backends", lambda: 0)
    monkeypatch.setattr(bmod, "_app_enabled_state", lambda name: True)
    monkeypatch.setattr(bmod, "get_app_manifest", lambda name: None)
    apps = [
        {
            "name": n,
            "enabled": True,
            "origin": "builtin",
            "manifest": {"backend": {"entryPoint": "s.py"}},
        }
        for n in ("app-a", "app-b", "app-c")
    ]
    monkeypatch.setattr(bmod, "list_apps", lambda **_kw: apps)
    started: list[list[str]] = []
    monkeypatch.setattr(
        bmod, "_start_backends", lambda names, **_kw: started.append(names) or names
    )
    bmod.start_enabled_app_backends(bmod.vet_enabled_apps())
    assert started == [["app-a", "app-b", "app-c"]]
