"""``register_external_app`` says itself whether the record it wrote is on disk.

A registration can fail before its record is written, be rolled back after it, or fail
with the new record in place. The registry install decides by that answer which source
checkout stays, so each of them is driven here through the real writes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import manager
from kiro_crew.apps.crew_api_grant import GRANT_FAMILY

_APP = "demo"
_URL = "https://example.com/demo.git"
_READ, _WRITE, _BOTS = "conversations:read", "responses:write", "bots:read"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))


def _register(
    version: str, scopes: list[str], *, declared: dict[str, Any] | None = None, **source: Any
) -> manager.AppResult:
    return manager.register_external_app(
        name=_APP,
        version=version,
        display_name="Demo",
        manifest_data={
            "name": _APP,
            "version": version,
            "displayName": "Demo",
            "description": "A demo",
            "permissions": {"crewApi": scopes},
            **(declared or {}),
        },
        origin="registry",
        **source,
    )


def _record() -> dict[str, Any]:
    path = manager.app_dir(_APP) / "installed.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _approved() -> set[str]:
    return set((manager._read_approved_grants(_APP) or {}).get(GRANT_FAMILY, ()))


def _failing_writes(monkeypatch: pytest.MonkeyPatch, fails: Any) -> None:
    """Every write for which *fails(path)* is true raises instead."""
    real_write = manager.atomic_write

    def write(path: Path, *args: Any, **kwargs: Any) -> Any:
        if fails(Path(path)):
            raise OSError("disk full")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(manager, "atomic_write", write)


@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_a_written_record_names_its_whole_source(installed: bool) -> None:
    if installed:
        assert _register("1.0.0", [_READ]).ok
    result = _register(
        "1.1.0",
        [_READ],
        source_repository=_URL,
        source_registry="team",
        source_commit="b" * 40,
        source_signer="signer",
    )
    assert result.ok and result.record_written
    record = _record()
    assert [
        record[key]
        for key in ("version", "sourceUrl", "sourceRegistry", "sourceCommit", "sourceSigner")
    ] == ["1.1.0", _URL, "team", "b" * 40, "signer"]


def test_a_source_without_its_repository_is_not_recorded() -> None:
    result = _register("1.0.0", [_READ], source_registry="team", source_commit="b" * 40)
    assert result.ok
    record = _record()
    assert not record.get("sourceRegistry") and not record.get("sourceCommit")


def test_a_refused_registration_wrote_no_record() -> None:
    result = manager.register_external_app(name="../demo", version="1.0.0", display_name="Demo")
    assert not result.ok and result.record_written is False


@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_a_record_that_was_put_back_is_not_written(
    monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    if installed:
        assert _register("1.0.0", [_READ, _WRITE]).ok
    before, approved = _record(), _approved()
    failed: list[Path] = []

    def first_manifest(path: Path) -> bool:
        if path.name != "app.json" or failed or _record().get("version") != "1.1.0":
            return False
        failed.append(path)
        return True

    _failing_writes(monkeypatch, first_manifest)
    # A scope more, so an update writes its record before its manifest.
    result = _register("1.1.0", [_READ, _BOTS])

    assert failed and not result.ok
    assert result.record_written is False
    assert (_record(), _approved()) == (before, approved)


def test_a_record_that_cannot_be_put_back_keeps_its_own_narrower_approvals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A permission that the new version gave up never comes back beside its record."""
    assert _register("1.0.0", [_READ, _WRITE]).ok
    assert _approved() == {_READ, _WRITE}
    _failing_writes(
        monkeypatch,
        lambda path: path.name in ("app.json", "installed.json")
        and _record().get("version") == "1.1.0",
    )
    result = _register("1.1.0", [_READ, _BOTS])

    assert not result.ok and "rollback failed" in result.error
    assert result.record_written is True
    assert _record()["version"] == "1.1.0"
    assert _WRITE not in _approved()


def test_a_first_record_that_cannot_be_removed_brings_no_earlier_approval_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An approved set can outlive the install that it was given to."""
    manager._write_approved_grants(_APP, {GRANT_FAMILY: [_READ, _WRITE]})
    _failing_writes(monkeypatch, lambda path: path.name == "app.json")
    real_unlink = Path.unlink

    def unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "installed.json":
            raise OSError("in use")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    result = _register("1.1.0", [_READ])

    assert not result.ok and "in use" in result.error
    assert result.record_written is True
    assert _approved() == {_READ}


@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
@pytest.mark.parametrize("error", [OSError("late"), RuntimeError("late")], ids=["os", "other"])
def test_whatever_fails_after_the_record_is_reported_with_the_record_in_place(
    monkeypatch: pytest.MonkeyPatch, installed: bool, error: Exception
) -> None:
    if installed:
        assert _register("1.0.0", [_READ]).ok
    real_data_dir = manager.app_data_dir

    def data_dir(name: str) -> Path:
        if _record().get("version") == "1.1.0":
            raise error
        return real_data_dir(name)

    monkeypatch.setattr(manager, "app_data_dir", data_dir)
    result = _register("1.1.0", [_READ])

    assert not result.ok and "late" in result.error
    assert result.record_written is True
    assert _record()["version"] == "1.1.0"


@pytest.mark.parametrize("late", [False, True], ids=["whole", "fails-late"])
@pytest.mark.parametrize("installed", [False, True], ids=["install", "update"])
def test_what_outlives_the_manifest_is_what_the_new_manifest_declares(
    monkeypatch: pytest.MonkeyPatch, installed: bool, late: bool
) -> None:
    """A version that adds a permission writes its record before its manifest."""
    from kiro_crew.apps import agent_readonly_dirs, credential_masks

    if installed:
        declared = {"agentReadOnlyDirs": ["gone"], "credentialMasks": ["gone.json"]}
        assert _register("1.0.0", [_READ], declared=declared).ok
    if late:
        real_data_dir = manager.app_data_dir

        def data_dir(name: str) -> Path:
            if _record().get("version") == "1.1.0":
                raise OSError("late")
            return real_data_dir(name)

        monkeypatch.setattr(manager, "app_data_dir", data_dir)
    declared = {"agentReadOnlyDirs": ["notes"], "credentialMasks": ["key.json"]}
    result = _register("1.1.0", [_READ, _WRITE], declared=declared)

    assert result.record_written and result.ok is not late
    for kind in (agent_readonly_dirs.KIND, credential_masks.CREDENTIAL_MASKS):
        kept = json.loads(credential_masks.record_path(_APP, kind=kind).read_text(encoding="utf-8"))
        assert kept[kind.key] == declared[kind.key]
