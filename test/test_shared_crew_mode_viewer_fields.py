"""The viewer fields of the Shared Crew mode body: ``viewer_via`` and
``owner_label``."""

from __future__ import annotations

import dataclasses

import pytest
from shared_crew_host_isolation import host_isolation  # noqa: F401

from kiro_crew.shared_crew import crew_mode
from kiro_crew.shared_crew.contracts import Principal, Provenance
from kiro_crew.shared_crew.identity import local_operator_principal, tailnet_principal

pytestmark = pytest.mark.usefixtures("host_isolation")

ALICE = tailnet_principal("alice@example.com", "alice-laptop", Provenance.TAILSCALE_SERVE)

_EXPECTED_VIA = {
    Provenance.KIRO_RELAY: "kiro_login",
    Provenance.TAILSCALE_SERVE: "tailscale",
    Provenance.TAILSCALE_DIRECT: "tailscale",
    Provenance.TAILSCALE_LISTENER: "tailscale",
    Provenance.SSM_INVITE: "ssm",
    Provenance.LOCAL_OPERATOR: "local",
    Provenance.INTERNAL: "unknown",
    Provenance.NONE: "unknown",
}


def test_every_provenance_has_an_expected_via():
    assert set(_EXPECTED_VIA) == set(Provenance)


@pytest.mark.parametrize("provenance", list(Provenance), ids=lambda p: p.value)
def test_viewer_via_names_the_path_for_each_provenance(provenance: Provenance):
    viewer = dataclasses.replace(ALICE, provenance=provenance)
    assert crew_mode.viewer_via(viewer) == _EXPECTED_VIA[provenance]


def test_an_unknown_viewer_came_in_on_no_known_path():
    assert crew_mode.viewer_via(Principal.unknown()) == "unknown"


_OFF = {"state": "unavailable"}
_ON = {"state": "available"}


def _view(viewer: Principal, **kw):
    return crew_mode.mode_view(
        viewer,
        [],
        setup_paths={"tailscale": _OFF, "ssm": _ON},
        crew_id="crew-1",
        network_identity_unreadable=False,
        **kw,
    )


def test_the_mode_body_passes_the_owner_fields_through():
    owner = local_operator_principal("local-app")
    body = _view(owner, owner_label="bo@kiro.example")
    assert body["viewer_via"] == "local"
    assert body["owner_label"] == "bo@kiro.example"


def test_the_mode_body_for_a_teammate_names_their_path_and_the_owner():
    teammate = dataclasses.replace(ALICE, provenance=Provenance.KIRO_RELAY)
    body = _view(teammate, owner_label="Studio Mac")
    assert body["viewer_via"] == "kiro_login"
    assert body["owner_label"] == "Studio Mac"


def test_the_mode_body_defaults_name_no_owner():
    body = _view(ALICE)
    assert "viewer_is_owner" not in body
    assert body["owner_label"] == ""
    assert body["owner_ids"] == []
    assert body["owner_named_by_machine"] is False


def test_the_mode_body_says_which_ids_are_the_owners_and_whether_a_machine_named_them():
    """The surfaces that label a stamped principal apply People's "Crew owner"
    rule by id, so an owner a crew-key host can only name by its host name reads
    as the owner on every row, the rows stamped before this field existed too."""
    owner = local_operator_principal("local-app")
    teammate = dataclasses.replace(ALICE, provenance=Provenance.KIRO_RELAY)
    ids = frozenset({owner.id, local_operator_principal("local-startup").id})
    body = _view(
        teammate,
        owner_label="ip-172-31-4-9.ec2.internal",
        owner_ids=ids,
        owner_named_by_machine=True,
    )
    assert body["owner_ids"] == sorted(ids)
    assert body["owner_named_by_machine"] is True
    assert ALICE.id not in body["owner_ids"]
    # A principal id is public already (``viewer_ids`` lists the owner's); the
    # body adds no name, login or subject beyond ``owner_label``.
    assert (
        set(body)
        - {
            "schema_version",
            "mode",
            "crew_id",
            "viewer",
            "viewer_ids",
            "team_config",
            "console",
            "adapters",
            "sources",
            "workload_identity_ref",
            "viewer_via",
            "owner_label",
            "owner_ids",
            "owner_named_by_machine",
        }
        == set()
    )


def test_an_owner_named_by_a_person_is_not_named_by_the_machine():
    owner = local_operator_principal("local-app")
    body = _view(
        owner, owner_label="bo@kiro.example", owner_ids={owner.id}, owner_named_by_machine=False
    )
    assert body["owner_ids"] == [owner.id]
    assert body["owner_named_by_machine"] is False
