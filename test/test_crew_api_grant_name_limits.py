"""A grant's name and client id at the limits the gateway takes them.

The gateway takes a name of 1 to 80 printable ASCII characters, from space to tilde,
and an ``owner_remote`` name must also hold one that is not a space. The published
schema states that rule in words and checks only the length: the client generators
drop a ``not`` keyword, and a ``$`` anchor lets a trailing newline through Python's
``re``, so a character rule there would be half right. An audit row writes a valid
name and client id whole.
"""

from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml
from aiohttp.test_utils import make_mocked_request

from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_owner_remote as owner_remote
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry

_SPEC = Path(__file__).resolve().parents[1] / "docs/request-for-change/assets/crew-api"
_SCHEMAS = yaml.safe_load((_SPEC / "crew-owner.yaml").read_text(encoding="utf-8"))["components"][
    "schemas"
]
_KINDS = {
    la.KIND_ENTRY: "CreateEntryGrantRequest",
    la.KIND_OWNER_REMOTE: "CreateOwnerRemoteGrantRequest",
}
_MAX = la.CLIENT_NAME_MAX

#: name, taken as an ``entry`` name, taken as an ``owner_remote`` name.
NAMES = [
    ("Night runner", True, True),
    (" x ", True, True),
    ("x" * _MAX, True, True),
    ("x" * (_MAX + 1), False, False),
    ("", False, False),
    (" ", True, False),
    ("   ", True, False),
    ("Night\n", False, False),
    ("\nNight", False, False),
    ("Ni\nght", False, False),
    ("Night\r", False, False),
    ("Ni\tght", False, False),
    ("Ni\x7fght", False, False),
    ("caf\u00e9", False, False),
]


def _gateway_takes(kind: str, name: str) -> bool:
    scopes = [owner_remote.SCOPES[0]] if kind == la.KIND_OWNER_REMOTE else [entry.SCOPES[0]]
    terms = entry.EntryTerms(client_name=name, scopes=scopes, bots=[], identities={}, kind=kind)
    try:
        entry._checked(terms)
    except entry.TermsRefused:
        return False
    return True


def _rule(kind: str) -> dict:
    return _SCHEMAS[_KINDS[kind]]["properties"]["client_name"]


@pytest.mark.parametrize("kind", sorted(_KINDS))
@pytest.mark.parametrize(("name", "as_entry", "as_remote"), NAMES, ids=repr)
def test_the_gateway_takes_exactly_these_names(kind, name, as_entry, as_remote) -> None:
    assert _gateway_takes(kind, name) is (as_remote if kind == la.KIND_OWNER_REMOTE else as_entry)


@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_the_schema_checks_the_length_and_states_the_character_rule_in_words(kind) -> None:
    rule = _rule(kind)
    assert set(rule) == {"type", "minLength", "maxLength", "description"}
    assert (rule["minLength"], rule["maxLength"]) == (1, _MAX)
    assert "printable ASCII" in rule["description"]
    assert ("not a space" in rule["description"]) is (kind == la.KIND_OWNER_REMOTE)


@pytest.mark.parametrize("kind", sorted(_KINDS))
@pytest.mark.parametrize(("name", "as_entry", "as_remote"), NAMES, ids=repr)
def test_the_schema_refuses_no_name_the_gateway_takes(kind, name, as_entry, as_remote) -> None:
    takes = jsonschema.Draft202012Validator(_rule(kind)).is_valid(name)
    assert takes or not _gateway_takes(kind, name)
    assert takes is (1 <= len(name) <= _MAX)


def test_an_audit_row_holds_a_valid_name_and_client_id_whole() -> None:
    name = "n" * _MAX
    client_id = "c" * la.CLIENT_ID_MAX
    found = la.LocalCredential(
        grant_id="grt_remote0000000001",
        client_id=client_id,
        scopes=frozenset(owner_remote.SCOPES),
        namespace=la.NAMESPACE,
        kind=la.KIND_OWNER_REMOTE,
        client_name=name,
        expires_at=4_102_444_800.0,
    )
    _, resources = crew_api_auth.remote_audit(make_mocked_request("GET", "/v1/crew/info"), found)
    assert resources == f"client_id={client_id} name={name} GET /v1/crew/info"
    # The row is clipped, so a long path must not push the name out.
    long = make_mocked_request("GET", "/v1/" + "x" * 2000)
    _, resources = crew_api_auth.remote_audit(long, found)
    assert f"name={name}" in resources[:500]
