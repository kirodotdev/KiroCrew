"""An app goes in place with the ``app.json`` its checks read, or not at all.

``install_app`` decides everything (the name, the admission checks, a change card's
listed grants, the owner's yes) on one read of the source's ``app.json``, and a process
still writing in that folder can change it before the copy. Every path that copies an
app into place compares the copy with the bytes it checked: ``install_app`` (the App
Store, a change card, a local folder, the CLI, a marketplace zip, a plugin import) and
``update_app``, through ``checked_manifest``. A self-managed registration copies
nothing; it records the manifest the pipeline checked.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from apps_registry_helpers import (  # noqa: F401 -- the registry suites' autouse pins
    _catalog_absent,
    _explicit_registry_execution_admission,
    _identity_harness,
    _install_script_runs_on_this_host,
    unsandboxed_spawn,
)
from apps_routes_coverage_helpers import APP, _install, _setup_env
from test_app_card_install_shown_grants import (
    FETCHED,
    _card,
    _install_through_the_pipeline,
    _manifest,
)

from kiro_crew.apps import manager

#: What the swap writes: one event more than the checks read.
WIDER = {**FETCHED, "events": ["probe:thing", "probe:other"]}


def _swap_before_the_copy(monkeypatch: pytest.MonkeyPatch, swapped: dict[str, Any]) -> list[Path]:
    """Rewrite the source's ``app.json`` just before the copy that puts the app in place.

    The desktop gate's preview copy (into a ``.partial-`` holder) is left alone: it runs
    before the install reads the manifest, so a swap there is a change the checks see.
    """
    real = manager._copy_app_tree
    swapped_in: list[Path] = []

    def _copy(source: Path, dest: Path) -> None:
        if ".partial-" not in Path(dest).parent.name:
            (Path(source) / "app.json").write_text(json.dumps(swapped), encoding="utf-8")
            swapped_in.append(Path(dest))
        real(source, dest)

    monkeypatch.setattr(manager, "_copy_app_tree", _copy)
    return swapped_in


def _source(tmp_path: Path, permissions: dict[str, Any]) -> Path:
    source = tmp_path / "source" / APP
    source.mkdir(parents=True, exist_ok=True)
    (source / "app.json").write_text(json.dumps(_manifest(permissions)), encoding="utf-8")
    return source


@pytest.mark.parametrize("shown", [None, _card(FETCHED)], ids=["folder", "card"])
def test_a_manifest_changed_during_the_install_copy_installs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: Any
) -> None:
    """The local-folder route, the CLI, a marketplace zip and a plugin import call this."""
    _setup_env(tmp_path, monkeypatch)
    source = _source(tmp_path, FETCHED)
    swapped_in = _swap_before_the_copy(monkeypatch, _manifest(WIDER))

    result = manager.install_app(str(source), shown_grants=shown)

    assert swapped_in == [manager.app_dir(APP)]
    assert result.ok is False
    assert "app.json changed while the app was being copied" in (result.error or "")
    assert "nothing was installed" in (result.error or "")
    assert manager.get_app(APP) is None
    assert not (manager.app_dir(APP) / "app.json").exists()


def test_a_refused_reinstall_puts_the_kept_data_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    source = _source(tmp_path, FETCHED)
    assert manager.install_app(str(source)).ok
    (manager.app_dir(APP) / "data" / "notes.txt").write_text("kept", encoding="utf-8")
    assert manager.uninstall_app(APP, keep_data=True).ok
    _swap_before_the_copy(monkeypatch, _manifest(WIDER))

    assert manager.install_app(str(source)).ok is False

    assert manager.get_app(APP) is None
    assert (manager.app_dir(APP) / "data" / "notes.txt").read_text(encoding="utf-8") == "kept"


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [None, _card(FETCHED)], ids=["store", "card"])
async def test_a_manifest_changed_during_the_store_install_copy_installs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: Any
) -> None:
    swapped_in = _swap_before_the_copy(monkeypatch, _manifest(WIDER))

    result, _ = await _install_through_the_pipeline(
        tmp_path, monkeypatch, managed=True, shown_grants=shown
    )

    assert swapped_in, "the install never copied the app"
    assert result["ok"] is False, result
    assert "changed while the app was being copied" in result["error"]
    assert manager.get_app(APP) is None


def test_a_manifest_changed_during_the_update_copy_updates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path, permissions=FETCHED)
    installed = (manager.app_dir(APP) / "app.json").read_bytes()
    source = _source(tmp_path, FETCHED)
    _swap_before_the_copy(monkeypatch, _manifest(WIDER, version="2.0.0"))

    result = manager.update_app(str(source))

    assert result.ok is False
    assert result.error is not None
    assert result.error.endswith(
        "app.json changed while the app was being copied; nothing was updated. Update it again"
    )
    assert (manager.app_dir(APP) / "app.json").read_bytes() == installed


@pytest.mark.parametrize("shown", [None, _card(FETCHED)], ids=["folder", "card"])
def test_an_unchanged_manifest_still_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: Any
) -> None:
    _setup_env(tmp_path, monkeypatch)
    source = _source(tmp_path, FETCHED)
    checked = (source / "app.json").read_bytes()

    assert manager.install_app(str(source), shown_grants=shown).ok

    assert (manager.app_dir(APP) / "app.json").read_bytes() == checked
    assert manager.get_app(APP)["approvedGrants"]["events"] == ["probe:thing"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [None, _card(FETCHED)], ids=["store", "card"])
async def test_a_registration_records_the_manifest_it_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shown: Any
) -> None:
    """A self-managed app is not copied: a change in its checkout never reaches the record.

    This holds without ``checked_manifest`` (it pins the path the class leaves alone).
    """
    real = manager.register_external_app
    changed: list[Path] = []

    def _register(**kwargs: Any) -> Any:
        for manifest in (tmp_path / "checkout").rglob("app.json"):
            manifest.write_text(json.dumps(_manifest(WIDER)), encoding="utf-8")
            changed.append(manifest)
        return real(**kwargs)

    monkeypatch.setattr(manager, "register_external_app", _register)

    result, _ = await _install_through_the_pipeline(
        tmp_path, monkeypatch, managed=False, shown_grants=shown
    )

    assert result["ok"], result
    assert changed, "the registration read no checkout"
    recorded = json.loads((manager.app_dir(APP) / "app.json").read_text(encoding="utf-8"))
    assert recorded["permissions"]["events"] == ["probe:thing"]


#: A manifest the validation refuses: it needs a Kiro Crew no one runs yet.
TOO_NEW = {"minKiroCrewVersion": "999.0.0"}


def _swap_during_validation(monkeypatch: pytest.MonkeyPatch, swapped: dict[str, Any]) -> list[str]:
    """Rewrite the source's ``app.json`` while the validation runs on what it read."""
    from kiro_crew.apps.manifest import AppManifest

    real = AppManifest.validate
    swapped_at: list[str] = []

    def _validate(self: Any, app_root: Path | None = None, **kwargs: Any) -> list[str]:
        if app_root is not None and not swapped_at:
            (Path(app_root) / "app.json").write_text(json.dumps(swapped), encoding="utf-8")
            swapped_at.append(str(app_root))
        return real(self, app_root=app_root, **kwargs)

    monkeypatch.setattr(AppManifest, "validate", _validate)
    return swapped_at


def test_a_manifest_changed_during_the_validation_installs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The validation reads the bytes the install checks and copies, not a read of its own."""
    _setup_env(tmp_path, monkeypatch)
    source = _source(tmp_path, FETCHED)
    swapped_at = _swap_during_validation(monkeypatch, _manifest(FETCHED, **TOO_NEW))

    result = manager.install_app(str(source))

    assert swapped_at == [str(source)]
    assert result.ok is False
    assert manager.get_app(APP) is None


def test_a_manifest_changed_during_the_validation_updates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    _install(tmp_path, permissions=FETCHED)
    installed = (manager.app_dir(APP) / "app.json").read_bytes()
    source = _source(tmp_path, FETCHED)
    (source / "app.json").write_text(
        json.dumps(_manifest(FETCHED, version="2.0.0")), encoding="utf-8"
    )
    _swap_during_validation(monkeypatch, _manifest(FETCHED, version="2.0.0", **TOO_NEW))

    result = manager.update_app(str(source))

    assert result.ok is False
    assert (manager.app_dir(APP) / "app.json").read_bytes() == installed


def test_a_manifest_validation_refuses_is_refused_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_env(tmp_path, monkeypatch)
    source = tmp_path / "source" / APP
    source.mkdir(parents=True)
    (source / "app.json").write_text(json.dumps(_manifest(FETCHED, **TOO_NEW)), encoding="utf-8")

    result = manager.install_app(str(source))

    assert result.ok is False
    assert "999.0.0" in (result.error or "")
    assert manager.install_app(str(tmp_path / "source")).ok is False  # no app.json there
