"""What a scan over every installed app may leave unread, and what it may not."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from app_bridges_helpers import _stub_venv_probe  # noqa: F401
from app_bridges_helpers import app_env_fixture  # noqa: F401

from kiro_crew.apps import execution, manager_records
from kiro_crew.apps.app_file_reads import may_declare
from kiro_crew.apps.hidden_sessions import may_hide_sessions
from kiro_crew.apps.manager import (
    app_dir,
    apps_dir,
    disable_app,
    enable_app,
    install_app,
    list_apps,
)


def _install(tmp_path: Path, name: str, **declared: Any) -> Path:
    source = tmp_path / "source" / name
    source.mkdir(parents=True)
    manifest = {
        "name": name,
        "version": "1.0.0",
        "displayName": name,
        "description": "An app",
        "author": "tester",
        **declared,
    }
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    installed = install_app(source)
    assert installed.ok, installed.error
    return app_dir(name) / "app.json"


def test_only_a_manifest_that_cannot_hold_the_name_is_ruled_out(
    app_env: dict[str, Path], tmp_path: Path
) -> None:
    plain = _install(tmp_path, "plain")
    _install(tmp_path, "declares", config_keys=["declares_settings"])
    assert not may_declare("plain", "config_keys")
    assert may_declare("declares", "config_keys")
    plain.write_text('{"config\\u005fkeys": ["spelled"]}', encoding="utf-8")
    assert may_declare("plain", "config_keys"), "an escape can spell the name"
    plain.write_text('{"description": "a \\u2014 b"}', encoding="utf-8")
    assert not may_declare("plain", "config_keys"), "a non-ASCII escape spells no ASCII name"
    plain.unlink()
    assert may_declare("plain", "config_keys"), "a file that cannot be read may hold it"


def test_the_config_key_scan_finds_a_key_however_it_is_spelled(
    app_env: dict[str, Path], tmp_path: Path
) -> None:
    _install(tmp_path, "plain")
    _install(tmp_path, "declares", config_keys=["declares_settings"])
    escaped = _install(tmp_path, "escaped", config_keys=["escaped_settings"])
    text = escaped.read_text(encoding="utf-8")
    assert '"config_keys"' in text
    escaped.write_text(text.replace('"config_keys"', '"config\\u005fkeys"'), encoding="utf-8")
    found = manager_records._scan_installed_app_config_keys(apps_dir())
    assert found == {"declares_settings", "escaped_settings"}


def test_an_installed_app_that_declares_it_hides_its_sessions(
    app_env: dict[str, Path], tmp_path: Path
) -> None:
    _install(tmp_path, "plain")
    _install(tmp_path, "hides", permissions={"hiddenSessions": True})
    for name in ("plain", "hides"):
        assert enable_app(name).ok
    assert [may_hide_sessions(name) for name in ("plain", "hides")] == [False, True]
    assert disable_app("hides").ok
    assert not may_hide_sessions("hides")


def test_the_listing_from_the_records_names_the_same_apps(
    app_env: dict[str, Path], tmp_path: Path
) -> None:
    for name in ("one", "two", "three"):
        _install(tmp_path, name)
    assert disable_app("two").ok
    (app_dir("three") / "app.json").unlink()
    full = [(row["name"], row["enabled"]) for row in list_apps()]
    assert [(row["name"], row["enabled"]) for row in list_apps(manifests=False)] == full


def test_a_pass_records_its_admissions_as_one_count_and_each_refusal_as_a_row(
    app_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    rows: list[dict[str, Any]] = []

    class Sel:
        def log_api_access(self, **row: Any) -> None:
            rows.append(row)

    monkeypatch.setattr(execution, "sel", Sel)
    monkeypatch.setattr(
        execution,
        "_execution_admission",
        lambda name, **_asked: ("not trusted" if name == "bad" else None, "provenance=x"),
    )
    admitted: dict[str, int] = {}
    asked = {"action": "settle", "admitted": admitted}
    assert [execution.app_execution_denied(n, **asked) for n in ("a", "bad", "b")] == [  # type: ignore[arg-type]
        None,
        "not trusted",
        None,
    ]
    assert [row["outcome"] for row in rows] == ["denied"]
    execution.audit_admitted_apps(admitted, action="settle")
    assert (rows[1]["outcome"], rows[1]["resources"]) == (
        "allowed",
        "action='settle' provenance=x apps=2",
    )
