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
"""

from __future__ import annotations

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import host_data_grants, manager
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline
from kiro_crew.apps.builtin_adoption_pins import HOST_GRANTS_KEY
from kiro_crew.apps.point_grants import grant_source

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


def test_the_adoption_carries_exactly_its_seven_families_in_order() -> None:
    assert checks.ADOPTION_CARRIED_FAMILIES == (  # flake-ok: the order is this test's contract
        "agentTools",
        "workflows",
        "members",
        "unattended",
        "slack",
        "pods",
        "pullRequests",
    )


def test_only_unattended_and_pods_are_held_for_the_owner_and_both_ride_the_adoption() -> None:
    assert checks.OWNER_HELD_FAMILIES == ("unattended", "pods")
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
