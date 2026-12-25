"""A built-in's held entries stored before the hold wait for the owner after an upgrade.

A build before the hold stored a built-in's ``permissions.pods`` entry and every ``api``
entry with the rest of what its copy shipped, so the set it left holds both with no
approval of the owner's. ``builtin_owner_held`` reads each such entry as waiting until the
owner approves it on the app's page, which records it beside the set. These tests store
that base-shaped set, run the start's rewrite (``register_builtin_apps``'s own line), and
check the app token and ``ctx.pods`` refuse both until the owner's approval admits them; a
record that cannot be read holds them again, and a third-party app's install approval is
left as it is. A fresh install whose trust card listed both asks the owner once, on that
card, and an update records no approval of its own. A rollback puts the record back as
it found it, its absence included.
"""

from __future__ import annotations

import json
import types

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import (
    builtin_host_grants,
    builtin_owner_held,
    manager,
    official_catalog,
    pods_grant,
    protected_app_state,
)
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.dashboard import token_auth

APP = "fixture-builtin"
SHIPPED_API = f"=/api/apps/{APP}/read"
HELD_API = f"=/api/apps/{APP}/run"
#: Both entries a declaration of ``permissions.pods`` declares (reads, lifecycle).
POD = list(pods_grant.GRANT_ENTRIES)
CONSENT = {"api": [SHIPPED_API, HELD_API], "events": [], pods_grant.GRANT_FAMILY: POD}


def _source(tmp_path, version: str = "1.0.0"):
    src = tmp_path / f"v{version}" / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Fixture Builtin",
        "description": "a pods grant and an api entry its host-grants row holds",
        "author": "tester",
        "permissions": {"api": [SHIPPED_API, HELD_API], "events": [], "pods": True},
    }
    (src / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


def _empty_home(tmp_path, monkeypatch):
    """A fresh data home with no app installed."""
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
    return root


@pytest.fixture
def home(tmp_path, monkeypatch):
    """APP installed under a fresh data home, its stored set approving all it declares."""
    root = _empty_home(tmp_path, monkeypatch)
    # The trust card listed both pods entries and the owner's click sent them back.
    assert manager.install_app(_source(tmp_path), held_consent={pods_grant.GRANT_FAMILY: POD}).ok
    assert manager.enable_app(APP).ok
    return root


def _record_path():
    return protected_app_state.grants_path(APP).with_name(f"{APP}.owner-held.json")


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
    assert HELD_API in stored["api"] and stored[pods_grant.GRANT_FAMILY] == POD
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
    again = {**_stored(), "api": [SHIPPED_API, HELD_API], pods_grant.GRANT_FAMILY: POD}
    protected_app_state.write_grants_text(APP, json.dumps(again))

    _waiting()


def test_a_record_of_the_approval_that_cannot_be_read_holds_them_again(home, monkeypatch) -> None:
    _ship_as_built_in(monkeypatch)
    assert manager.enable_app(APP, grants_consent=CONSENT).ok
    assert pods_grant.PODS.approved(APP) is True

    path = _record_path()
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "api": [HELD_API],
        pods_grant.GRANT_FAMILY: sorted(POD),
    }
    path.write_text("{not json", encoding="utf-8")

    _waiting()


def test_a_third_party_app_keeps_what_its_install_approved(home, monkeypatch) -> None:
    monkeypatch.setattr(builtin_host_grants, "builtin_host_grants", lambda: ())
    monkeypatch.setattr(builtin_host_grants, "_frozen_or_none", lambda: ())

    approved = manager._read_approved_grants(APP)

    assert approved["api"] == [SHIPPED_API, HELD_API]
    assert approved[pods_grant.GRANT_FAMILY] == POD
    assert pods_grant.PODS.approved(APP) is True


def test_a_fresh_install_whose_card_listed_them_asks_the_owner_once(tmp_path, monkeypatch) -> None:
    """The trust card is the one ask: after it, nothing waits on the app's page."""
    _empty_home(tmp_path, monkeypatch)
    _ship_as_built_in(monkeypatch)
    # The registry row the card rendered; the click sends back what the card listed.
    row = {"manifest": {"permissions": {"api": [SHIPPED_API, HELD_API], "pods": True}}}
    sent = {"api": [SHIPPED_API, HELD_API, "=/api/apps/other/run"], pods_grant.GRANT_FAMILY: POD}
    shown = builtin_owner_held.card_consent(APP, row, sent)
    assert shown == {pods_grant.GRANT_FAMILY: POD, "api": [SHIPPED_API, HELD_API]}
    # A record an earlier install under the name left does not count for this one.
    stale = f"=/api/apps/{APP}/stale"
    protected_app_state.add_owner_held_consent(APP, {"api": frozenset({stale})})

    assert manager.install_app(_source(tmp_path), held_consent=shown).ok
    assert manager.enable_app(APP).ok

    assert json.loads(_record_path().read_text(encoding="utf-8")) == {
        "api": [HELD_API],
        pods_grant.GRANT_FAMILY: sorted(POD),
    }

    approved = manager._read_approved_grants(APP)
    assert approved["api"] == [SHIPPED_API, HELD_API]
    assert approved[pods_grant.GRANT_FAMILY] == POD
    held_back = manager._held_back_entries(approved, grant_source(manager.get_app_manifest(APP)))
    assert not any(held_back.values())
    assert _scope(HELD_API.removeprefix("=")) is None
    assert pods_grant.PODS.approved(APP) is True


def test_the_install_row_the_catalog_builds_lists_what_the_card_shows() -> None:
    """The row ``card_consent`` reads is the catalog's own projection, not a hand-built one.

    A Dev Fleet shaped catalog entry goes through ``official_catalog.inventory``, the
    projection the install resolves through. Its own plain paths stay off the card and
    out of the record; the exact relay entry, the host paths and ``pods`` are listed.
    """
    relay = "=/api/apps/dev-fleet/pod-relay"
    own = ["/apps/dev-fleet/api", "/apps/dev-fleet/api/*", "/api/apps/dev-fleet/pod-token"]
    host = ["=/api/gateway/live-target", "/api/pods/host-sign-in/*", "=/api/apps"]
    entry = {
        "name": "dev-fleet",
        "source": {"type": "git", "url": "https://github.com/org/dev-fleet", "ref": "a" * 40},
        "version": "1.1.4",
        "permissions": {"pods": True, "api": [*own, relay, *host]},
    }
    (row,) = official_catalog.inventory([entry])
    assert row["manifest"]["permissions"]["pods"] is True

    sent = {"api": [*own, relay, *host], pods_grant.GRANT_FAMILY: POD}
    assert builtin_owner_held.card_consent("dev-fleet", row, sent) == {
        pods_grant.GRANT_FAMILY: POD,
        "api": [relay, *host],
    }
    # The request only narrows: an entry the click did not send is not recorded.
    assert builtin_owner_held.card_consent("dev-fleet", row, {"api": [relay]}) == {
        pods_grant.GRANT_FAMILY: [],
        "api": [relay],
    }


def test_an_update_leaves_an_entry_no_approval_recorded_waiting(
    home, tmp_path, monkeypatch
) -> None:
    """An update is no approval of the owner's, so it records none."""
    _ship_as_built_in(monkeypatch)
    assert not _record_path().exists()

    assert manager.update_app(_source(tmp_path, "1.1.0")).ok

    _waiting()
    assert not _record_path().exists()


def _fail(*_args, **_kwargs):
    raise OSError("disk full")


def test_a_failed_uninstall_keeps_the_owners_approval(home, monkeypatch) -> None:
    """The removal's rollback puts the owner-held record back with the set."""
    _ship_as_built_in(monkeypatch)
    assert manager.enable_app(APP, grants_consent=CONSENT).ok
    record = _record_path().read_text(encoding="utf-8")
    # A step after the set is forgotten fails, so the app stays installed.
    monkeypatch.setattr(manager, "revoke_host_exec", lambda _name: False)

    assert not manager.uninstall_app(APP).ok

    assert _record_path().read_text(encoding="utf-8") == record
    assert _scope(HELD_API.removeprefix("=")) is None
    assert pods_grant.PODS.approved(APP) is True


def test_restoring_an_absent_record_removes_one_written_since(home) -> None:
    snapshot = protected_app_state.snapshot_app(APP)
    assert not _record_path().exists()
    protected_app_state.add_owner_held_consent(APP, {"api": frozenset({HELD_API})})

    protected_app_state.restore_app(APP, snapshot)

    assert not _record_path().exists()


def test_an_approval_that_is_not_saved_leaves_no_record(home, monkeypatch) -> None:
    _ship_as_built_in(monkeypatch)
    monkeypatch.setattr(manager, "_write_approved_grants", _fail)

    result = manager.enable_app(APP, grants_consent=CONSENT)

    assert not result.ok and result.error_code == "agent_tools_not_saved"
    assert not _record_path().exists()
    _waiting()


def test_a_fresh_install_that_fails_leaves_no_record(tmp_path, monkeypatch) -> None:
    _empty_home(tmp_path, monkeypatch)
    _ship_as_built_in(monkeypatch)
    monkeypatch.setattr(manager, "_write_approved_grants", _fail)
    consent = {pods_grant.GRANT_FAMILY: POD, "api": [HELD_API]}

    assert not manager.install_app(_source(tmp_path), held_consent=consent).ok

    assert not _record_path().exists()
