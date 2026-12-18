"""The backend SDK's ``write_tier_home_paths`` and ``harness_permission_leaves`` (seam level 89).

What is pinned: both names are exported at level 89 and bound lazily; each is the
gateway's own list looked up at call time, so nothing is a copy; the tier is the write
gate's own answer, an installed app's rows included, and every row is a path that gate
already refuses; the harness leaves stay the same whether or not the rule-leaf fence is
on, while the tier gains or loses exactly the rule leaves; each answer is a new tuple of
``str`` from a call that takes no parameter; the module offers nothing else and keeps no
state; and no SDK name is a private spelling the adoption pin tool would count.
"""

from __future__ import annotations

import inspect
import json
import sys
from pathlib import Path, PurePosixPath

import pytest

from kiro_crew import security
from kiro_crew.agent_sdk import native_allow_stores
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import credential_masks
from kiro_crew.apps.backend_sdk import write_tier
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_lists

_LEVEL = 89
_NAMES = ("harness_permission_leaves", "write_tier_home_paths")
_PREFIXES = (".kiro/crew", ".kirocrew")
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


def _pin_fence(monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    """Pin ``mcp.protect_kiro_permission_rules`` through the live read the gate makes."""
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.mcp.protect_kiro_permission_rules = on
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


@pytest.fixture(name="data_home")
def data_home_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A throwaway ``$HOME`` with the data home at its default spelling.

    No harness home override is set, so every row anchors under this ``$HOME`` alone, and
    the declaration reader lists this data home's ``apps/``.
    """
    home = tmp_path / "home"
    crew = home / ".kiro" / "crew"
    (crew / "apps").mkdir(parents=True)
    # Path.home() reads HOME on POSIX and USERPROFILE on Windows.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    for env in native_allow_stores.override_env_vars():
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(credential_masks, "config_dir", lambda: crew)
    monkeypatch.setattr(security_paths, "_home_targets_cache", {})
    return crew


def _install(crew: Path, name: str, **declarations: list[str]) -> None:
    """Write ``apps/<name>/app.json`` carrying *declarations*, with its data folder."""
    app = crew / "apps" / name
    (app / "data").mkdir(parents=True)
    manifest = {"name": name, "version": "1.0.0", **declarations}
    (app / "app.json").write_text(json.dumps(manifest), encoding="utf-8")


def _install_fixture_apps(crew: Path) -> None:
    _install(crew, "fx-notes", agentReadOnlyDirs=["notes"])
    _install(crew, "fx-masks", credentialMasks=["secret.json"])


# ── the names and their level ───────────────────────────────────────────────


@pytest.mark.parametrize("name", _NAMES)
def test_both_names_are_exported_at_level_eighty_nine(name: str) -> None:
    assert name in sdk.__all__ and name in dir(sdk)
    assert sdk._LAZY_EXPORTS[name] == "write_tier"
    assert sdk._EXPORT_LEVELS[name] == _LEVEL <= sdk.SDK_LEVEL
    assert getattr(sdk, name) is getattr(write_tier, name)


@pytest.mark.parametrize("name", _NAMES)
def test_the_names_take_no_parameter(name: str) -> None:
    assert list(inspect.signature(getattr(sdk, name)).parameters) == []


def test_no_sdk_name_is_a_private_spelling_the_pin_tool_would_count() -> None:
    # The adoption pin tool (scripts/adoption_pin.py, ``_seam_level_uses`` and
    # ``_sdk_level_refusal``) counts every ``_EXPORT_LEVELS`` and ``_KEYWORD_LEVELS`` name
    # as a whole word in a pinned tree that names the package, and refuses a row pinned
    # below that name's level. Shipped pinned trees already hold these private spellings,
    # so publishing any of them under that spelling would refuse their rows.
    for private in (
        "write_protected_home_paths",
        "validate_mcp_tool_arguments",
        "redact_log_via_context",
        "config_hook_disable_args",
        "nested_repo_exec_driver_reason",
        "has_venv",
        "has_dist",
        "prov",
    ):
        assert private not in sdk._EXPORT_LEVELS
        assert private not in sdk._KEYWORD_LEVELS
        assert private not in sdk._LAZY_EXPORTS


# ── each list is the gateway's own, read at call time ───────────────────────


def test_the_tier_is_the_gateways_list_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    owner = "kiro_crew.security.write_protected_home_paths"
    monkeypatch.setattr(owner, lambda: (".a/one",))
    assert sdk.write_tier_home_paths() == (".a/one",)

    monkeypatch.setattr(owner, lambda: [".b/two", ".b/two", ".c/three"])
    answer = sdk.write_tier_home_paths()
    assert type(answer) is tuple
    assert answer == (".b/two", ".b/two", ".c/three"), "the owner's order and repeats are kept"


def test_the_leaves_are_both_lists_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_allow_stores, "home_leaves", lambda: (".h/one.json", ".h/two/"))
    monkeypatch.setattr(
        security_paths, "_KIRO_PERMISSION_RULE_LEAVES", (".h/two/", ".k/rules.yaml")
    )
    assert sdk.harness_permission_leaves() == (".h/one.json", ".h/two/", ".k/rules.yaml")

    monkeypatch.setattr(native_allow_stores, "home_leaves", lambda: ())
    assert sdk.harness_permission_leaves() == (".h/two/", ".k/rules.yaml")


def test_the_leaves_do_not_follow_the_fence_and_the_tier_does(
    data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rule_leaves = paths_lists._KIRO_PERMISSION_RULE_LEAVES
    assert rule_leaves
    _pin_fence(monkeypatch, True)
    tier_on, leaves_on = sdk.write_tier_home_paths(), sdk.harness_permission_leaves()
    _pin_fence(monkeypatch, False)
    tier_off, leaves_off = sdk.write_tier_home_paths(), sdk.harness_permission_leaves()

    assert leaves_on == leaves_off
    assert leaves_on == tuple(dict.fromkeys((*native_allow_stores.home_leaves(), *rule_leaves)))
    assert set(tier_on) - set(tier_off) == set(rule_leaves)
    assert tuple(row for row in tier_on if row not in rule_leaves) == tier_off
    assert set(leaves_on) <= set(tier_on)
    assert set(native_allow_stores.home_leaves()) <= set(tier_off)


# ── the tier is the write gate's answer ─────────────────────────────────────


def test_an_installed_apps_rows_reach_the_tier(data_home: Path) -> None:
    _install_fixture_apps(data_home)
    tier = sdk.write_tier_home_paths()

    assert tier == tuple(security.write_protected_home_paths())
    for prefix in _PREFIXES:
        for row in (
            "apps/fx-notes/data/notes",
            "apps/.fx-notes-data-tmp/notes",
            "apps/fx-notes/app.json",
            "apps/fx-masks/app.json",
        ):
            assert f"{prefix}/{row}" in tier, (prefix, row)


@_POSIX_ONLY
@pytest.mark.parametrize("on", (False, True))
def test_every_row_is_a_path_the_write_gate_already_refuses(
    on: bool, data_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list names nothing the level-60 write gate does not already refuse."""
    _install_fixture_apps(data_home)
    _pin_fence(monkeypatch, on)
    home = Path.home()
    tier = sdk.write_tier_home_paths()
    assert any("/apps/fx-notes/" in row for row in tier)
    assert all(leaf in tier for leaf in paths_lists._KIRO_PERMISSION_RULE_LEAVES) is on

    writable = [
        row
        for row in tier
        if not security.is_sensitive_write_path(str(home.joinpath(*PurePosixPath(row).parts)))
    ]
    assert writable == []


def test_the_module_offers_only_the_two_reads() -> None:
    assert write_tier.__all__ == sorted(_NAMES)
    defined = sorted(
        name
        for name, value in vars(write_tier).items()
        if inspect.isfunction(value) and value.__module__ == write_tier.__name__
    )
    assert defined == sorted(_NAMES)


# ── the answers ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", _NAMES)
def test_each_answer_is_a_new_tuple_of_str(name: str, data_home: Path) -> None:
    call = getattr(sdk, name)
    first, second = call(), call()
    assert type(first) is tuple and first
    assert all(type(row) is str for row in first)
    assert first == second and first is not second


def test_the_module_holds_no_state(data_home: Path) -> None:
    _install_fixture_apps(data_home)
    before = dict(vars(write_tier))
    sdk.write_tier_home_paths()
    sdk.harness_permission_leaves()
    after = vars(write_tier)

    assert set(after) == set(before)
    assert all(after[name] is value for name, value in before.items())
    containers = [
        name
        for name, value in after.items()
        if not name.startswith("__") and isinstance(value, (dict, list, set))
    ]
    assert containers == []
