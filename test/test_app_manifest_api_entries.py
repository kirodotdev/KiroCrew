"""``AppManifest.validate()`` refuses a ``permissions.api`` entry that grants the whole API.

``dashboard.token_auth_app_scope._api_pattern_matches`` reads ``*``, ``/*``, ``/api``,
``/api/*``, ``/api*``, ``/a*`` and ``/*/*`` as a grant of every dashboard route. An entry
must name at least two literal path segments before its first ``*``. ``=``-exact entries,
narrow prefixes, an inner one-segment ``*`` and the ``/apps/<app>/api/`` proxy namespace
keep validating.
"""

from __future__ import annotations

import pytest

from kiro_crew.apps.manifest import AppManifest

APP = "demo-app"


def _errors(*entries: str) -> list[str]:
    manifest = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Demo",
            "description": "demo",
            "permissions": {"api": list(entries)},
        }
    )
    return [e for e in manifest.validate() if "permissions.api" in e]


@pytest.mark.parametrize(
    "entry", ["*", "/*", "/", "/api", "/api/", "/api/*", "/api*", "/a*", "/*/*", "..", "foo"]
)
def test_an_entry_that_covers_every_route_is_refused(entry: str) -> None:
    errors = _errors(entry)
    assert len(errors) == 1, errors
    assert repr(entry) in errors[0]
    assert f"/api/apps/{APP}/*" in errors[0]  # names a narrower prefix


@pytest.mark.parametrize(
    "entry",
    [
        "=/api/x",
        "=/api",
        "=/api/artifacts",
        "/api/artifacts",
        "/api/chat/slots/*",
        "/api/crons/*/enable",
        f"/api/apps/{APP}",
        f"/api/apps/{APP}/*",
        f"/apps/{APP}/api",
        f"/apps/{APP}/api/*",
        "/api/ws/stt",
    ],
)
def test_narrow_exact_and_proxy_namespace_entries_still_validate(entry: str) -> None:
    assert _errors(entry) == []


def test_a_blank_entry_beside_a_narrow_one_still_validates() -> None:
    # The runtime matcher grants nothing for a blank pattern, so it is no wide grant.
    assert _errors(" ", "   ", "\t", "", "=/api/usage/turns") == []


def test_one_wide_entry_among_narrow_ones_is_named_alone() -> None:
    errors = _errors(f"/api/apps/{APP}/*", "*", "=/api/usage/turns")
    assert len(errors) == 1
    assert "'*'" in errors[0]


def test_the_install_path_refuses_a_bare_wildcard(tmp_path) -> None:
    import json

    from kiro_crew.apps import manager_tree

    source = tmp_path / APP
    source.mkdir()
    body = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Demo",
        "description": "demo",
        "permissions": {"api": ["/api/*"]},
    }
    (source / "app.json").write_text(json.dumps(body), encoding="utf-8")
    errors = manager_tree._validate_source_path(source)
    assert any("permissions.api entry '/api/*'" in e for e in errors), errors


# -- self-managed registration applies the same rule to entries it adds -------------

from test_app_cron_permission_required import app_home  # noqa: E402,F401


def _reg_manifest(api: list[str]) -> dict:
    return {
        "name": "reg-app",
        "version": "1.0.0",
        "displayName": "Reg App",
        "description": "A self-managed app",
        "author": "tester",
        "permissions": {"api": api},
    }


def _register(api: list[str]):
    from kiro_crew.apps.manager import register_external_app

    return register_external_app("reg-app", "1.0.0", "Reg App", manifest_data=_reg_manifest(api))


@pytest.mark.usefixtures("app_home")
def test_a_first_registration_with_a_bare_wildcard_is_refused() -> None:
    from kiro_crew.apps.manager import _read_installed

    result = _register(["*"])
    assert not result.ok and "covers too wide a prefix" in result.error
    assert _read_installed("reg-app") is None


@pytest.mark.usefixtures("app_home")
def test_a_re_registration_that_adds_a_wide_entry_is_refused() -> None:
    assert _register(["/api/artifacts"]).ok
    result = _register(["/api/artifacts", "/api*"])
    assert not result.ok and "/api*" in result.error


@pytest.mark.usefixtures("app_home")
def test_a_narrow_entry_still_registers() -> None:
    result = _register(["/api/artifacts", "=/api/usage/turns"])
    assert result.ok, result.error


@pytest.mark.usefixtures("app_home")
def test_a_relaunch_with_its_approved_entries_is_unchanged() -> None:
    assert _register(["/api/artifacts", "=/api/usage/turns"]).ok
    result = _register(["/api/artifacts", "=/api/usage/turns"])
    assert result.ok, result.error


@pytest.mark.usefixtures("app_home")
def test_a_wildcard_placed_in_app_json_before_the_first_manifest_is_refused() -> None:
    # The app's own folder is writable by the app; only the sealed approval record
    # says what was approved, and one awaiting its first manifest approved nothing.
    import json
    import os
    from pathlib import Path

    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, register_external_app

    assert register_external_app("reg-app", "1.0.0", "Reg App").ok
    path = Path(os.environ["KIROCREW_HOME"]) / "apps" / "reg-app" / APP_MANIFEST_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_reg_manifest(["*"])), encoding="utf-8")
    result = _register(["*"])
    assert not result.ok and "covers too wide a prefix" in result.error
