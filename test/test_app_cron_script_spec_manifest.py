"""An app cron's ``script`` must be a ``"path.py:func"`` spec, checked at validate.

Registration runs an app's script cron only from a ``.py`` file in its bundle and
refuses any other spec with a gateway-log warning alone, so a manifest naming a
shell script installed, enabled and synced with success while no job existed.
The shape is now a manifest validation error, which install and update report.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew.apps.manifest import AppManifest, CronEntry
from kiro_crew.apps.scaffold import scaffold_app

APP = "spec-app"


def _manifest(script: str) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Spec App",
            "description": "x",
            "author": "t",
            "permissions": {"cron": True},
            "crons": [{"name": "tick", "every": 600, "script": script}],
        }
    )


def _spec_errors(errors: list[str]) -> list[str]:
    return [e for e in errors if "must be 'path.py:func'" in e]


@pytest.mark.parametrize(
    "script",
    [
        "scripts/tick.sh",
        "scripts/tick.sh:run",
        "scripts/tick.py",
        "scripts/tick.py:",
        "scripts/tick.py:not-a-name",
        "C:\\crons\\job.py",
    ],
)
def test_a_spec_registration_would_refuse_is_a_validation_error(script):
    (error,) = _spec_errors(_manifest(script).validate())
    assert "cron entry 'tick'" in error
    assert repr(script) in error
    assert "'command'" in error


@pytest.mark.parametrize(
    "script", ["tick.py:run", "scripts/tick.py:main", "scripts/Tick.PY:run", "C:\\c\\job.py:run"]
)
def test_a_python_callable_spec_passes(script):
    assert _spec_errors(_manifest(script).validate()) == []


def test_an_entry_without_a_script_has_no_spec_error():
    entry = CronEntry.from_dict({"name": "t", "every": 60, "command": "true"})
    assert entry.script_spec_error() == ""


def _scaffold_with_script(tmp_path, monkeypatch, script: str):
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    app_dir = scaffold_app(tmp_path / "output", APP)
    manifest_path = app_dir / "app.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["permissions"] = {**data.get("permissions", {}), "cron": True}
    data["crons"] = [{"name": "tick", "every": 600, "script": script}]
    manifest_path.write_text(json.dumps(data), encoding="utf-8")
    return app_dir


def test_install_names_the_entry_and_the_fix(tmp_path, monkeypatch):
    """The reported path: install said success and the cron never existed."""
    from kiro_crew.apps.manager import install_app

    result = install_app(_scaffold_with_script(tmp_path, monkeypatch, "scripts/tick.sh"))

    assert not result.ok
    assert "cron entry 'tick'" in result.error
    assert "'path.py:func'" in result.error


def test_update_refuses_the_same_spec(tmp_path, monkeypatch):
    """Sync on the app's page re-installs through update_app."""
    from kiro_crew.apps.manager import install_app, update_app

    app_dir = _scaffold_with_script(tmp_path, monkeypatch, "scripts/tick.py:run")
    (app_dir / "scripts").mkdir()
    (app_dir / "scripts" / "tick.py").write_text("def run():\n    return 0\n", encoding="utf-8")
    assert install_app(app_dir).ok

    manifest_path = app_dir / "app.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    data["crons"][0]["script"] = "scripts/tick.sh"
    manifest_path.write_text(json.dumps(data), encoding="utf-8")
    result = update_app(app_dir)

    assert not result.ok
    assert "cron entry 'tick'" in result.error


def test_the_scaffold_readme_describes_the_script_spec(tmp_path):
    readme = (scaffold_app(tmp_path, "readme-app") / "README.md").read_text(encoding="utf-8")
    assert '"path.py:func"' in readme
