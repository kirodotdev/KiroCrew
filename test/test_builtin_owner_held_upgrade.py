"""A built-in's held entries stored before the hold wait for the owner after an upgrade.

A build before the hold stored a built-in's ``permissions.pods`` entry and every ``api``
entry with the rest of what its copy shipped, so the set it left holds both with no
approval of the owner's. ``builtin_owner_held`` reads each such entry as waiting until the
owner approves it on the app's page, which records it beside the set. These tests store
that base-shaped set, run the start's rewrite (``register_builtin_apps``'s own line), and
check the app token and ``ctx.pods`` refuse both until the owner's approval admits them; a
record that cannot be read holds them again, and a third-party app's install approval is
left as it is.
"""

from __future__ import annotations

import json
import types

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import builtin_host_grants, manager, pods_grant, protected_app_state
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.dashboard import token_auth

APP = "fixture-builtin"
SHIPPED_API = f"=/api/apps/{APP}/read"
HELD_API = f"=/api/apps/{APP}/run"
POD = pods_grant.GRANT_ENTRY
CONSENT = {"api": [SHIPPED_API, HELD_API], "events": [], pods_grant.GRANT_FAMILY: [POD]}


def _source(tmp_path):
    src = tmp_path / "v1" / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Fixture Builtin",
        "description": "a pods grant and an api entry its host-grants row holds",
        "author": "tester",
        "permissions": {"api": [SHIPPED_API, HELD_API], "events": [], "pods": True},
    }
    (src / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture
def home(tmp_path, monkeypatch):
    """APP installed under a fresh data home, its stored set approving all it declares."""
    root = tmp_path / "kirocrew-home"
    root.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(root))
    (root / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_app_grant_facts", {})
    monkeypatch.setattr(token_auth, "_app_perms_denied", set())
    sink = types.SimpleNamespace(log_api_access=lambda **_kw: None)
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: sink)
    assert manager.install_app(_source(tmp_path)).ok
    assert manager.enable_app(APP).ok
    return root


def _stored() -> dict:
    """The set as the store holds it, unread by any filter."""
    text = protected_app_state.read_grants_text(APP)
    assert text is not None
    return json.loads(text)


def _ship_as_built_in(monkeypatch) -> None:
    """APP's shipped host-grants row holds HELD_API: from here APP is a built-in's name."""
    row = (builtin_host_grants.HostGrants(app=APP, owner_held_api_entries=(HELD_API,)),)
    monkeypatch.setattr(builtin_host_grants, "builtin_host_grants", lambda: row)
    monkeypatch.setattr(builtin_host_grants, "_frozen_or_none", lambda: ())


def _start() -> None:
    """The rewrite a start makes of a built-in's set (``register_builtin_apps``)."""
    manifest = manager.get_app_manifest(APP)
    manager._write_approved_grants(
        APP,
        manager.builtin_approved_grants(
            grant_source(manifest),
            manager._read_approved_grants(APP),
            builtin_host_grants.owner_held_api_entries(APP),
        ),
    )


def _scope(path: str):
    token_auth._app_perms_cache.clear()
    return token_auth._enforce_app_scope(make_mocked_request("POST", path), APP, path)


def _waiting() -> None:
    """HELD_API and the pods grant both wait for the owner; the shipped entry does not."""
    approved = manager._read_approved_grants(APP)
    assert approved["api"] == [SHIPPED_API]
    assert approved[pods_grant.GRANT_FAMILY] == []
    response = _scope(HELD_API.removeprefix("="))
    assert response is not None and response.status == 403
    body = json.loads(response.body)
    assert body["code"] == "app_permission_not_approved"
    assert body["pending_approval"] == [HELD_API]
    assert _scope(SHIPPED_API.removeprefix("=")) is None
    assert pods_grant.PODS.approved(APP) is False


def test_a_set_stored_before_the_hold_waits_for_the_owner_until_they_approve(
    home, monkeypatch
) -> None:
    stored = _stored()
    assert HELD_API in stored["api"] and stored[pods_grant.GRANT_FAMILY] == [POD]
    _ship_as_built_in(monkeypatch)

    _waiting()
    _start()
    # The start's write leaves both out of the store itself.
    assert _stored()["api"] == [SHIPPED_API]
    assert _stored()[pods_grant.GRANT_FAMILY] == []
    _waiting()

    assert manager.enable_app(APP, grants_consent=CONSENT).ok

    assert _scope(HELD_API.removeprefix("=")) is None
    assert pods_grant.PODS.approved(APP) is True
    # A later start keeps the owner's approval.
    _start()
    assert manager._read_approved_grants(APP)["api"] == [SHIPPED_API, HELD_API]
    assert pods_grant.PODS.approved(APP) is True


def test_a_set_naming_them_again_with_no_approval_still_waits(home, monkeypatch) -> None:
    """A writer other than the owner's approval, as a downgraded build's start."""
    _ship_as_built_in(monkeypatch)
    _start()
    again = {**_stored(), "api": [SHIPPED_API, HELD_API], pods_grant.GRANT_FAMILY: [POD]}
    protected_app_state.write_grants_text(APP, json.dumps(again))

    _waiting()


def test_a_record_of_the_approval_that_cannot_be_read_holds_them_again(home, monkeypatch) -> None:
    _ship_as_built_in(monkeypatch)
    assert manager.enable_app(APP, grants_consent=CONSENT).ok
    assert pods_grant.PODS.approved(APP) is True

    path = protected_app_state.grants_path(APP).with_name(f"{APP}.owner-held.json")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "api": [HELD_API],
        pods_grant.GRANT_FAMILY: [POD],
    }
    path.write_text("{not json", encoding="utf-8")

    _waiting()


def test_a_third_party_app_keeps_what_its_install_approved(home, monkeypatch) -> None:
    monkeypatch.setattr(builtin_host_grants, "builtin_host_grants", lambda: ())
    monkeypatch.setattr(builtin_host_grants, "_frozen_or_none", lambda: ())

    approved = manager._read_approved_grants(APP)

    assert approved["api"] == [SHIPPED_API, HELD_API]
    assert approved[pods_grant.GRANT_FAMILY] == [POD]
    assert pods_grant.PODS.approved(APP) is True
