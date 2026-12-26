"""Which grants a built-in's copy approves by shipping, and which only its owner approves.

``manager.builtin_approved_grants`` stores everything a built-in's copy declares, but for
three kinds of entry: a family in ``builtin_adoption_checks.OWNER_HELD_FAMILIES``
(``unattended``, ``pods``), a ``hostData`` entry in
``host_data_grants.OWNER_ONLY_ENTRIES`` and an ``api`` entry the copy's own
``host_grants`` row holds (``builtin_host_grants.owner_held_api_entries``). Each of those
keeps only the owner's stored approval. The adoption swap carries every family in
``ADOPTION_CARRIED_FAMILIES`` as it stands, so an owner-held family must be one of them,
or a held entry would refuse the adoption instead of riding it held; a held ``api`` entry
rides it by name (``held_outside_carried``). These tests pin both tuples, the union of
the holds in one approved set, and the ``api`` hold on the record path and the frozen one.

A held ``api`` entry is an exact path in the app's own namespace, which an app token
reaches with no entry at all, so the scope check refuses it to the app's token first
(``token_auth_app_scope.app_token_path_allowed``) until the allowlist read shows the
owner's approval. The last tests pin that refusal for a live row and a frozen one, and
for a frozen read that fails.
"""

from __future__ import annotations

import json
import types

import pytest
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import builtin_host_grants, host_data_grants, manager
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline
from kiro_crew.apps.builtin_adoption_pins import HOST_GRANTS_KEY
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.dashboard import token_auth

ORDINARY_HOST_DATA = host_data_grants.ARTIFACTS_READ
OWNER_ONLY_HOST_DATA = host_data_grants.EXPORT_SESSIONS_ATTACHMENTS
#: Two exact entries of the fixture copy's own namespace: one its row holds, one it ships.
SHIPPED_API = "=/api/apps/fixture-builtin/read"
HELD_API = "=/api/apps/fixture-builtin/run"


def _copy() -> dict:
    """A built-in's ``app.json`` declaring both owner-held families and two hostData entries."""
    return {
        "name": "fixture-builtin",
        "version": "1.0.0",
        "permissions": {
            "members": True,
            "unattended": True,
            "pods": True,
            "hostData": [ORDINARY_HOST_DATA, OWNER_ONLY_HOST_DATA],
        },
    }


def test_the_adoption_carries_exactly_its_nine_families_in_order() -> None:
    assert checks.ADOPTION_CARRIED_FAMILIES == (  # flake-ok: the order is this test's contract
        "agentTools",
        "workflows",
        "members",
        "unattended",
        "slack",
        "pods",
        "pullRequests",
        "hosts",
        "webhookConnections",
    )


def test_only_unattended_pods_and_hosts_are_held_for_the_owner_and_ride_the_adoption() -> None:
    # Which families wait for the owner is a security decision, so a new one edits this line.
    held = checks.OWNER_HELD_FAMILIES
    assert held == ("unattended", "pods", "hosts")  # flake-ok: a reviewed security decision
    assert set(checks.OWNER_HELD_FAMILIES) <= set(checks.ADOPTION_CARRIED_FAMILIES)
    # hostData is held entry by entry, never as a family, and the swap does not carry it.
    assert host_data_grants.GRANT_KEY not in checks.OWNER_HELD_FAMILIES
    assert host_data_grants.OWNER_ONLY_ENTRIES == (OWNER_ONLY_HOST_DATA,)


def test_a_built_in_holds_both_families_and_the_owner_only_entry_for_the_owner() -> None:
    source = grant_source(_copy())
    ships = manager._declared_grant_entries(source)
    assert ships["unattended"] and ships["pods"]
    assert ships[host_data_grants.GRANT_KEY] == [ORDINARY_HOST_DATA, OWNER_ONLY_HOST_DATA]
    held = {
        **ships,
        "unattended": [],
        "pods": [],
        host_data_grants.GRANT_KEY: [ORDINARY_HOST_DATA],
    }
    # A first record, an unreadable set and a set without the entries approve none of them.
    for stored in (None, {}, {"members": ships["members"]}, {"pods": "all"}, {"pods": [7]}):
        assert manager.builtin_approved_grants(source, stored) == held, stored
    # The owner's stored approval keeps each, and keeps nothing beyond what it names.
    owner = {
        "unattended": ships["unattended"],
        "pods": ships["pods"],
        host_data_grants.GRANT_KEY: [OWNER_ONLY_HOST_DATA],
    }
    assert manager.builtin_approved_grants(source, owner) == ships
    only_pods = manager.builtin_approved_grants(source, {"pods": ships["pods"]})
    assert only_pods == {**held, "pods": ships["pods"]}


def test_an_owner_approval_the_copy_no_longer_declares_approves_nothing() -> None:
    copy = _copy()
    del copy["permissions"]["pods"]
    copy["permissions"]["hostData"] = [ORDINARY_HOST_DATA]
    source = grant_source(copy)
    approved = manager.builtin_approved_grants(
        source,
        {"pods": ["pinnedCheckouts"], host_data_grants.GRANT_KEY: [OWNER_ONLY_HOST_DATA]},
    )
    assert approved["pods"] == []
    assert approved[host_data_grants.GRANT_KEY] == [ORDINARY_HOST_DATA]


def test_a_built_in_holds_an_api_entry_its_row_names_for_the_owner() -> None:
    source = grant_source({**_copy(), "permissions": {"api": [SHIPPED_API, HELD_API]}})
    held = frozenset({HELD_API})
    for stored in (None, {}, {"api": [SHIPPED_API]}, {"api": "all"}, {"api": [7]}):
        approved = manager.builtin_approved_grants(source, stored, held)
        assert approved["api"] == [SHIPPED_API], stored
    owner = manager.builtin_approved_grants(source, {"api": [HELD_API]}, held)
    assert owner["api"] == [SHIPPED_API, HELD_API]
    # A row that holds nothing leaves every entry the copy ships approved.
    assert manager.builtin_approved_grants(source)["api"] == [SHIPPED_API, HELD_API]


def test_the_adoption_carries_a_held_api_entry_only_where_the_row_names_it() -> None:
    held = {"api": [HELD_API, SHIPPED_API], "events": []}
    assert checks.held_outside_carried(held, frozenset({HELD_API})) == {
        "api": [SHIPPED_API],
        "events": [],
    }
    assert checks.held_outside_carried(held) == held


def test_a_frozen_copy_holds_the_api_entry_its_row_froze() -> None:
    """With no wheel copy the baseline reads the hold from the pin row's own object."""
    api = [SHIPPED_API, HELD_API]
    frozen = {"app": "fixture-builtin", "owner_held_api_entries": [HELD_API]}
    document = {"permissions": {"api": api}, "grants": {"api": api}, HOST_GRANTS_KEY: frozen}
    baseline = deleted_copy_baseline(document)
    assert baseline.owner_held_api == frozenset({HELD_API})
    assert baseline.approved is not None and baseline.approved["api"] == [SHIPPED_API]
    approved = deleted_copy_baseline(document, {"api": [HELD_API]}).approved
    assert approved is not None and approved["api"] == api
    # A row that froze no hold holds nothing.
    del document[HOST_GRANTS_KEY]
    unheld = deleted_copy_baseline(document)
    assert unheld.owner_held_api == frozenset()
    assert unheld.approved is not None and unheld.approved["api"] == api


APP = "fixture-builtin"
HELD_PATH = HELD_API.removeprefix("=")
SHIPPED_PATH = SHIPPED_API.removeprefix("=")


def _source(tmp_path, sub: str, version: str, api: list[str]):
    src = tmp_path / sub / APP
    src.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Fixture Builtin",
        "description": "an api entry its host-grants row holds",
        "author": "tester",
        "permissions": {"api": api, "events": []},
    }
    (src / manager.APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return src


@pytest.fixture(params=["live", "frozen"])
def held_row(request, tmp_path, monkeypatch) -> list[dict]:
    """APP installed and enabled under a fresh data home, its HELD_API waiting for the owner.

    The copy declares both entries, and an update added HELD_API, so the owner has not
    approved it. A shipped row holds it, or a pin row's once no wheel copy ships. Returns
    the scope check's SEL rows.
    """
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    monkeypatch.setattr(token_auth, "_app_grant_facts", {})
    monkeypatch.setattr(token_auth, "_app_perms_denied", set())
    assert manager.install_app(_source(tmp_path, "v1", "1.0.0", [SHIPPED_API])).ok
    assert manager.enable_app(APP).ok
    updated = manager.update_app(_source(tmp_path, "v2", "2.0.0", [SHIPPED_API, HELD_API]))
    assert updated.ok, updated.error
    row = (builtin_host_grants.HostGrants(app=APP, owner_held_api_entries=(HELD_API,)),)
    live = request.param == "live"
    monkeypatch.setattr(builtin_host_grants, "builtin_host_grants", lambda: row if live else ())
    monkeypatch.setattr(builtin_host_grants, "_frozen_or_none", lambda: () if live else row)
    rows: list[dict] = []
    sink = types.SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: sink)
    return rows


def _scope(path: str):
    """The scope check's answer for APP's token on *path*, read fresh."""
    token_auth._app_perms_cache.clear()
    return token_auth._enforce_app_scope(make_mocked_request("POST", path), APP, path)


def _refusal(response) -> dict:
    assert response is not None
    assert response.status == 403
    return json.loads(response.body)


def test_an_app_token_is_refused_the_own_namespace_entry_its_row_holds_until_the_owner_approves(
    held_row: list[dict],
) -> None:
    body = _refusal(_scope(HELD_PATH))

    assert body["code"] == "app_permission_not_approved"
    assert body["pending_approval"] == [HELD_API]
    denied = [r for r in held_row if r.get("operation") == "app_scope_check"]
    assert [(r["caller"], r["outcome"], r["resources"]) for r in denied] == [
        (APP, "denied", HELD_PATH)
    ]


def test_the_sibling_entry_the_copy_ships_is_still_admitted(held_row: list[dict]) -> None:
    assert _scope(SHIPPED_PATH) is None
    assert _scope(f"/api/apps/{APP}/config") is None
    assert held_row == []


def test_the_owner_approval_admits_the_held_entry(held_row: list[dict]) -> None:
    assert _scope(HELD_PATH) is not None

    assert manager.enable_app(APP, grants_consent={"api": [HELD_API], "events": []}).ok

    assert _scope(HELD_PATH) is None
    assert _scope(SHIPPED_PATH) is None


@pytest.mark.parametrize("failure", ["the read raises", "no manifest is read"])
def test_a_read_that_cannot_show_the_approval_refuses_the_held_entry(
    held_row: list[dict], monkeypatch, failure: str
) -> None:
    """Fail closed: with no approval the read can show, the row's held entry is refused."""
    assert manager.enable_app(APP, grants_consent={"api": [HELD_API], "events": []}).ok
    assert _scope(HELD_PATH) is None

    def _unreadable(*_args):
        raise OSError("unreadable")

    if failure == "the read raises":
        monkeypatch.setattr(manager, "staged_app_grants", _unreadable)
    else:
        monkeypatch.setattr(manager, "get_app_manifest", lambda _name: None)

    body = _refusal(_scope(HELD_PATH))
    assert body["code"] == "app_permission_unavailable"
    assert body["pending_approval"] == []
    # The rest of the namespace is the app's own whatever the read says.
    assert _scope(SHIPPED_PATH) is None


def test_while_the_pin_rows_cannot_be_read_only_an_approved_own_path_passes(
    held_row: list[dict], monkeypatch, request
) -> None:
    """A failed frozen read cannot say which entries a pin row holds.

    So for an app a pin row could name, every path of its own namespace the owner has
    not approved is refused, as the relay refuses them then; an approved entry still
    passes. A shipped row is read beside no frozen row, so the live copy keeps its own
    row's holds and the rest of its namespace.
    """
    monkeypatch.setattr(builtin_host_grants, "_frozen_or_none", lambda: None)
    unapproved = f"/api/apps/{APP}/config"

    assert _refusal(_scope(HELD_PATH))["code"] == "app_permission_not_approved"
    assert _scope(SHIPPED_PATH) is None
    if request.node.callspec.params["held_row"] == "live":
        assert _scope(unapproved) is None
    else:
        _refusal(_scope(unapproved))

    assert manager.enable_app(APP, grants_consent={"api": [HELD_API], "events": []}).ok

    assert _scope(HELD_PATH) is None
    assert _scope(SHIPPED_PATH) is None
