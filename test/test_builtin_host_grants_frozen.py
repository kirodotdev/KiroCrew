"""A deleted copy's host grants, frozen into its pin row, read fail-closed.

app-kit-platform.md § 33 row 6 and § 34. The release that deletes a built-in's wheel copy
freezes the copy's ``HOST_GRANTS`` into ``deletedCopy.hostGrants`` (``adoption_pin.py
freeze``, through ``builtin_adoption_baseline.freeze_deleted_copy``). Once no copy ships,
``builtin_host_grants`` reads the row: the relay refusal whatever the record, everything
else only for a record adopted under pin trust, and nothing from a row it cannot read.
Only the fixture app is pinned here; Dev Fleet's real copy is read for the freeze alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from builtin_adoption_helpers import NAME, pin_row
from pin_table_helpers import install_pins

from kiro_crew.apps import builtin_adoption_gate
from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps import builtin_host_grants as seam
from kiro_crew.apps import builtins
from kiro_crew.apps.builtin_adoption_baseline import freeze_deleted_copy

_BUILTINS = Path(builtins.__file__).resolve().parent

#: What the fixture app's deleted copy granted, as the freeze writes it.
FROZEN = {
    "app": NAME,
    "build_rlimit": True,
    "backend_env_names": ["KIROCREW_FIXTURE_FORMER_REPO"],
    "backend_env_prefixes": ["KIROCREW_FIXTURE_FORMER_BIN_"],
    "config_top_keys": ["fixture_former"],
    "strict_internal_paths": [f"/api/apps/{NAME}/pod/up"],
    "relay_credential_paths": [f"/apps/{NAME}/api/pod/token"],
}


@pytest.fixture(autouse=True)
def _fresh_reads(_floor_monkeypatch: pytest.MonkeyPatch):
    """Each test reads its own pin table. The shared floor (``conftest_floor_restores``'
    ``_clear_adoption_pin_caches``) re-fills the frozen grants from the shipped table
    after the test, so nothing here is cleared on the way out. A failed read's one
    warning is this test's own."""
    seam.builtin_host_grants.cache_clear()
    seam._read_frozen_host_grants.cache_clear()
    _floor_monkeypatch.setattr(seam, "_unreadable_logged", False)


def _pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, frozen: object | None) -> None:
    """Pin the fixture app with *frozen* as its ``deletedCopy.hostGrants`` (or none)."""
    copy: dict[str, object] = {"permissions": {}, "grants": {}}
    if frozen is not None:
        copy[pins_mod.HOST_GRANTS_KEY] = frozen
    row = pin_row("a" * 40, "b" * 64, "c" * 64, deletedCopy=copy)
    install_pins(monkeypatch, tmp_path / "adoption-pins.json", [row])


def _adopted(monkeypatch: pytest.MonkeyPatch, adopted: bool) -> list[str]:
    """Answer the adoption gate for the fixture app; returns the names it was asked."""
    asked: list[str] = []

    def answer(name: str) -> bool:
        asked.append(name)
        return adopted and name == NAME

    monkeypatch.setattr(builtin_adoption_gate, "adopted_under_pin_trust", answer)
    return asked


def test_the_key_and_table_are_the_pin_loaders():
    assert seam._FROZEN_KEY == pins_mod.HOST_GRANTS_KEY
    assert pins_mod.HOST_GRANTS_KEY in pins_mod.DELETED_COPY_LIMIT_KEYS
    assert seam._PIN_LOADER == pins_mod.__name__
    assert seam._PIN_TABLE == pins_mod._PINS_PATH
    assert seam._HARNESS_PIN_TABLE_ENV == pins_mod.HARNESS_PINS_ENV


def test_a_table_that_names_no_frozen_grants_is_never_loaded(monkeypatch, tmp_path: Path):
    """Before the loader is in the process, only a table whose text names the key loads it."""
    plain, freezing = tmp_path / "plain.json", tmp_path / "freezing.json"
    row = pin_row("a" * 40, "b" * 64, "c" * 64)
    plain.write_text(json.dumps({"schemaVersion": 1, "pins": [row]}), encoding="utf-8")
    copy = {"permissions": {}, "grants": {}, pins_mod.HOST_GRANTS_KEY: FROZEN}
    freezing.write_text(
        json.dumps({"schemaVersion": 1, "pins": [{**row, "deletedCopy": copy}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(seam, "_PIN_LOADER", "kiro_crew.apps._absent_for_this_test")
    monkeypatch.setenv(pins_mod.HARNESS_PINS_ENV, str(plain))
    assert not seam._pin_table_may_freeze()
    monkeypatch.setenv(pins_mod.HARNESS_PINS_ENV, str(freezing))
    assert seam._pin_table_may_freeze()
    monkeypatch.setenv(pins_mod.HARNESS_PINS_ENV, str(tmp_path / "missing.json"))
    assert not seam._pin_table_may_freeze()


# --------------------------------------------------------------------------- #
# The freeze: what the copy granted, read from its source, nothing else
# --------------------------------------------------------------------------- #


def test_the_freeze_carries_a_copys_grants_as_the_seam_reads_them():
    """Dev Fleet's real copy: the frozen object is its shipped row, field for field."""
    (shipped,) = [g for g in seam.builtin_host_grants() if g.app == "dev-fleet"]
    frozen = seam.freeze_copy_host_grants(_BUILTINS / "dev_fleet", "dev-fleet")
    assert seam.frozen_host_grants_error(frozen, "dev-fleet") == ""
    assert seam._parse_row(frozen, "dev-fleet", "test", sequences=(list,)) == shipped
    assert all(isinstance(v, (str, bool, list)) for v in frozen.values())
    assert freeze_deleted_copy(_BUILTINS / "dev_fleet")[pins_mod.HOST_GRANTS_KEY] == frozen


def test_a_copy_with_no_grants_module_freezes_none(tmp_path: Path):
    assert seam.freeze_copy_host_grants(tmp_path, NAME) == {}


def test_the_freeze_keeps_only_the_fields_the_copy_set(tmp_path: Path):
    (tmp_path / "host_grants.py").write_text(
        f'HOST_GRANTS = {{"app": "{NAME}", "build_rlimit": False,'
        f' "relay_credential_paths": ("/apps/{NAME}/api/mint",)}}\n',
        encoding="utf-8",
    )
    assert seam.freeze_copy_host_grants(tmp_path, NAME) == {
        "app": NAME,
        "relay_credential_paths": [f"/apps/{NAME}/api/mint"],
    }


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("GRANTS = {}\n", "no literal HOST_GRANTS"),
        ("HOST_GRANTS = dict(app='x')\n", "malformed node"),
        ('HOST_GRANTS = {"app": "issue-radar"}\n', "may grant only itself"),
        (
            f'HOST_GRANTS = {{"app": "{NAME}", "strict_internal_paths": ("/api/send-message",)}}\n',
            "own namespace",
        ),
    ],
)
def test_a_copy_whose_grants_a_row_could_not_carry_fails_the_freeze(
    tmp_path: Path, source: str, message: str
):
    (tmp_path / "host_grants.py").write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        seam.freeze_copy_host_grants(tmp_path, NAME)


# --------------------------------------------------------------------------- #
# The row: held to the shipped rules for its own name, or dropped
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "frozen",
    [
        [],
        {"app": NAME},
        {"app": "other-app", "build_rlimit": True},
        {**FROZEN, "surprise": True},
        {**FROZEN, "build_rlimit": "yes"},
        {**FROZEN, "config_top_keys": "fixture_former"},
        {**FROZEN, "backend_env_names": ["AWS_SECRET_ACCESS_KEY"]},
        {**FROZEN, "strict_internal_paths": ["/api/token/local"]},
        {**FROZEN, "relay_credential_paths": ["/apps/other-app/api/mint"]},
        {**FROZEN, "strict_internal_paths": [f"/api/apps/{NAME}/"]},
    ],
)
def test_a_row_whose_frozen_grants_break_the_rules_is_dropped(frozen: object):
    copy = {"permissions": {}, "grants": {}, pins_mod.HOST_GRANTS_KEY: frozen}
    row = pin_row("a" * 40, "b" * 64, "c" * 64, deletedCopy=copy)
    assert pins_mod.parse_adoption_pins({"schemaVersion": 1, "pins": [row]}) == {}


def test_a_row_whose_frozen_grants_follow_the_rules_loads():
    copy = {"permissions": {}, "grants": {}, pins_mod.HOST_GRANTS_KEY: FROZEN}
    row = pin_row("a" * 40, "b" * 64, "c" * 64, deletedCopy=copy)
    assert NAME in pins_mod.parse_adoption_pins({"schemaVersion": 1, "pins": [row]})


# --------------------------------------------------------------------------- #
# The reads: relay always, the rest only for an adopted record, nothing unread
# --------------------------------------------------------------------------- #


def test_an_adopted_record_gets_every_frozen_grant(monkeypatch, tmp_path: Path):
    _pin(monkeypatch, tmp_path, FROZEN)
    _adopted(monkeypatch, True)
    assert NAME in seam.build_rlimit_apps()
    assert "KIROCREW_FIXTURE_FORMER_REPO" in seam.backend_env_names()
    assert "KIROCREW_FIXTURE_FORMER_BIN_" in seam.backend_env_prefixes()
    assert "fixture_former" in seam.config_top_keys()
    assert f"/api/apps/{NAME}/pod/up" in seam.strict_internal_paths()
    assert f"/apps/{NAME}/api/pod/token" in seam.relay_credential_paths()


def test_a_record_not_adopted_under_pin_trust_keeps_only_the_refusal(monkeypatch, tmp_path: Path):
    """An app installed under the name from anywhere else is still refused on the relay
    and gets no strict path, rlimit or forwarded variable."""
    _pin(monkeypatch, tmp_path, FROZEN)
    asked = _adopted(monkeypatch, False)
    assert NAME not in seam.build_rlimit_apps()
    assert "KIROCREW_FIXTURE_FORMER_REPO" not in seam.backend_env_names()
    assert "KIROCREW_FIXTURE_FORMER_BIN_" not in seam.backend_env_prefixes()
    assert f"/api/apps/{NAME}/pod/up" not in seam.strict_internal_paths()
    assert f"/apps/{NAME}/api/pod/token" in seam.relay_credential_paths()
    # Only a warning's silence, read before any adoption can be.
    assert "fixture_former" in seam.config_top_keys()
    assert asked and set(asked) == {NAME}


def test_the_adoption_is_read_on_every_call(monkeypatch, tmp_path: Path):
    _pin(monkeypatch, tmp_path, FROZEN)
    _adopted(monkeypatch, False)
    assert NAME not in seam.build_rlimit_apps()
    _adopted(monkeypatch, True)
    assert NAME in seam.build_rlimit_apps()


@pytest.mark.parametrize("frozen", [None, {"app": NAME, "build_rlimit": "yes"}])
def test_a_row_with_no_readable_grants_grants_nothing(monkeypatch, tmp_path: Path, frozen):
    _pin(monkeypatch, tmp_path, frozen)
    _adopted(monkeypatch, True)
    assert seam.frozen_host_grants() == ()
    assert NAME not in seam.build_rlimit_apps()
    assert not any(p.startswith(f"/apps/{NAME}/") for p in seam.relay_credential_paths())


def test_an_unreadable_pin_table_grants_nothing(monkeypatch, tmp_path: Path):
    table = tmp_path / "adoption-pins.json"
    table.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(pins_mod, "_PINS_PATH", table)
    monkeypatch.delenv(pins_mod.HARNESS_PINS_ENV, raising=False)
    pins_mod.load_adoption_pins.cache_clear()
    _adopted(monkeypatch, True)
    assert seam.frozen_host_grants() == ()


def test_a_frozen_read_that_raises_grants_nothing(monkeypatch, tmp_path: Path):
    """Nothing is granted, and the relay refuses the frozen path all the same
    (``test_relay_frozen_host_grants_closed.py`` holds the relay side). Held by
    ``patch.object`` for these calls only, so the shared floor re-fills the real
    loader's cache, not this stand-in, after the test."""
    _pin(monkeypatch, tmp_path, FROZEN)
    _adopted(monkeypatch, True)

    def unreadable() -> dict:
        raise OSError("pin table gone")

    with patch.object(pins_mod, "load_adoption_pins", unreadable):
        assert seam.frozen_host_grants() == ()
        assert NAME not in seam.build_rlimit_apps()
        assert f"/api/apps/{NAME}/pod/up" not in seam.strict_internal_paths()
        assert seam.relay_credential_paths() == frozenset(
            p for g in seam.builtin_host_grants() for p in g.relay_credential_paths
        )
        assert seam.is_relay_credential_path(f"/apps/{NAME}/api/pod/token")


def test_a_frozen_row_beside_a_shipped_copy_is_never_read(monkeypatch, tmp_path: Path):
    """One source of truth: while Dev Fleet's copy ships, its shipped row answers."""
    rows = json.loads((_BUILTINS.parent / "adoption-pins.json").read_text(encoding="utf-8"))
    (row,) = [r for r in rows["pins"] if r["name"] == "dev-fleet"]
    extra = {"app": "dev-fleet", "relay_credential_paths": ["/apps/dev-fleet/api/elsewhere"]}
    row = {
        **row,
        pins_mod.DELETED_COPY_KEY: {
            "permissions": {},
            "grants": {},
            pins_mod.HOST_GRANTS_KEY: extra,
        },
    }
    install_pins(monkeypatch, tmp_path / "adoption-pins.json", [row])
    assert "dev-fleet" in pins_mod.load_adoption_pins()
    assert seam.frozen_host_grants() == ()
    assert "/apps/dev-fleet/api/elsewhere" not in seam.relay_credential_paths()


def test_a_host_with_no_frozen_grants_never_asks_the_adoption_gate(monkeypatch, tmp_path: Path):
    """The config loader and the MCP servers read these; with nothing frozen, the app
    manager stays unloaded on their path."""
    _pin(monkeypatch, tmp_path, None)

    def never(name: str) -> bool:
        raise AssertionError(f"asked the adoption gate for {name}")

    monkeypatch.setattr(builtin_adoption_gate, "adopted_under_pin_trust", never)
    seam.build_rlimit_apps()
    seam.backend_env_names()
    seam.strict_internal_paths()


def test_the_middleware_reads_the_strict_set_after_the_boot_adopts(monkeypatch, tmp_path: Path):
    """The module set is built at import, before ``start_dashboard``'s adoption pass;
    the chains build theirs through ``_strict_internal_api_paths``, after it, so the boot
    that adopts a record already admits its frozen strict paths."""
    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.server_runtime import middleware_chain

    path = f"/api/apps/{NAME}/pod/up"
    _pin(monkeypatch, tmp_path, FROZEN)
    _adopted(monkeypatch, False)
    assert path not in server._strict_internal_api_paths()
    _adopted(monkeypatch, True)
    assert path in server._strict_internal_api_paths()
    assert server._STRICT_INTERNAL_API_PATHS <= server._strict_internal_api_paths()
    source = Path(middleware_chain.__file__).read_text(encoding="utf-8")
    assert "_STRICT_INTERNAL_API_PATHS" not in source
    assert source.count("strict_internal_paths = _strict_internal_api_paths()") == 2
