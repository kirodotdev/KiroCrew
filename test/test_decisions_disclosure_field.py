"""A yes counts only for the description the page that sent it shows.

A dashboard tab opened before an upgrade keeps its own page: the switch there still has
the earlier description, which left out something the code sends. It sends the scope's own
name, ``memory_text`` or ``nudge_evidence``. The current page sends the field named after
the scope's stored key (``consent.GRANT_FIELDS``). The route stores a yes from the second
alone; a yes from the first is a 409 that writes nothing, and a no is taken from both.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.dashboard.handlers.decisions import (
    api_decisions_consent_get,
    api_decisions_consent_put,
)
from kiro_crew.decisions import consent, gate

ENDPOINT = "https://api.typesafe.ai/v1/systemone"
#: The field a yes goes in, by the scope's name: the keys the record stores them under.
FIELDS = {
    "memory_text": "memory_text_with_site_notes",
    "nudge_evidence": "nudge_evidence_with_comments",
}
SCOPES = sorted(FIELDS)
REFUSED = (409, "decisions_consent_disclosure_changed")


@pytest.fixture
def keystone(tmp_path, monkeypatch, rows):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    path.write_text(json.dumps({"enabled": True, "endpoint": ENDPOINT}), encoding="utf-8")
    return path


@pytest.fixture
def rows(monkeypatch):
    """Pin the address and the policy, and keep the audit rows."""
    import kiro_crew.dashboard.handlers as handlers_pkg

    kept: list[dict] = []
    fake = MagicMock()
    fake.log_api_access = lambda **kw: kept.append(kw)
    monkeypatch.setattr(handlers_pkg, "sel", lambda: fake)
    monkeypatch.setattr(gate, "configured_endpoint", lambda *_a, **_kw: ENDPOINT)
    monkeypatch.setattr(
        "kiro_crew.decisions.capability.is_decisions_denied", lambda *_a, **_kw: False
    )
    return kept


def _request(body=None):
    """A request shaped like a dashboard owner's call to the consent route."""
    request = MagicMock()
    request.path = "/api/decisions/consent"
    store = {"app": "", "user": "owner-1"}
    request.get = lambda key, default=None: store.get(key, default)
    request.__contains__ = lambda _self, key: key in store
    request.__getitem__ = lambda _self, key: store[key]
    state = MagicMock()
    state.owner_id = "owner-1"
    request.app = {"state": state}
    request.query = {}
    request.json = AsyncMock(return_value=body if body is not None else {})
    return request


async def _put(body: dict) -> tuple[int, dict]:
    # The page names the address its switch was shown for.
    response = await api_decisions_consent_put(_request({"endpoint": ENDPOINT, **body}))
    return response.status, json.loads(response.text)


@pytest.mark.asyncio
async def test_a_write_tells_every_dashboard_and_a_refusal_tells_none(keystone):
    """Another window's lines follow the record, and no config frame announces it."""
    for body, told in (
        ({"browser": False}, True),
        ({"enabled": False}, True),
        ({"memory_text": True}, False),
        ({"browser": "no"}, False),
    ):
        request = _request(body)
        await api_decisions_consent_put(request)
        pushed = [call.args for call in request.app["state"].push_refresh.call_args_list]
        assert pushed == ([("decisions",)] if told else []), body


async def _get() -> dict:
    return json.loads((await api_decisions_consent_get(_request())).text)


def test_the_field_is_the_stored_key_of_every_moved_scope():
    assert consent.GRANT_FIELDS == FIELDS
    assert FIELDS == {
        consent.SCOPE_MEMORY_TEXT: consent.STATE_KEY_MEMORY_TEXT,
        consent.SCOPE_NUDGE_EVIDENCE: consent.STATE_KEY_NUDGE_EVIDENCE,
    }
    assert SCOPES == sorted(consent.RETIRED_STATE_KEYS)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", SCOPES)
@pytest.mark.parametrize(
    "beside",
    [
        {},
        {"enabled": True, "endpoint": ENDPOINT},
        {"tool_args": True, "history_budget_chars": 4000},
        {"browser": False},
    ],
    ids=["alone", "with-the-switch", "with-other-grants", "with-a-revoke"],
)
async def test_an_old_page_cannot_grant(keystone, rows, scope, beside):
    before = keystone.read_bytes()
    status, answer = await _put({**beside, scope: True})
    assert (status, answer["code"]) == REFUSED
    assert "reload the page" in answer["error"]
    assert keystone.read_bytes() == before, "nothing of the body is written"
    assert (await _get())[scope] is False
    denied = [row for row in rows if row["outcome"] == "denied"]
    assert [row["error"] for row in denied] == ["disclosure_changed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", SCOPES)
async def test_an_old_page_cannot_grant_after_the_grant_lapsed(keystone, scope):
    """The case an upgrade makes: the owner had it on, the tab is still open."""
    keystone.write_text(
        json.dumps({"enabled": True, "endpoint": ENDPOINT, scope: True}), encoding="utf-8"
    )
    before = keystone.read_bytes()
    assert (await _put({scope: True}))[0] == 409
    assert keystone.read_bytes() == before
    answer = await _get()
    assert (answer[scope], answer["lapsed_scopes"]) == (False, [scope])


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", SCOPES)
async def test_the_current_page_grants_and_either_page_revokes(keystone, scope):
    field = FIELDS[scope]
    for revoking in (scope, field):
        status, answer = await _put({field: True})
        assert (status, answer[scope]) == (200, True)
        assert json.loads(keystone.read_text(encoding="utf-8"))[field] is True
        status, answer = await _put({revoking: False})
        assert (status, answer[scope]) == (200, False)
        assert (await _get())[scope] is False


@pytest.mark.asyncio
async def test_one_old_yes_refuses_a_current_yes_beside_it(keystone):
    before = keystone.read_bytes()
    body = {FIELDS["memory_text"]: True, "nudge_evidence": True}
    assert (await _put(body))[1]["code"] == REFUSED[1]
    assert keystone.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", SCOPES)
async def test_both_names_or_a_stand_in_is_a_bad_body(keystone, scope):
    field = FIELDS[scope]
    before = keystone.read_bytes()
    for body in (
        {scope: False, field: True},
        {scope: True, field: True},
        {field: "true"},
        {field: 1},
        {scope: 1},
        {scope: None},
    ):
        status, answer = await _put(body)
        assert (status, answer["code"]) == (400, "decisions_consent_invalid_body"), body
    assert keystone.read_bytes() == before


@pytest.mark.asyncio
async def test_the_get_never_names_the_field(keystone):
    """The page says which description it shows. A field it could read off the answer
    would let the old page send it, so the answer holds the scopes' own names alone."""
    answer = await _get()
    names = set(answer) | {row["needs_scope"] for row in answer["points"]}
    assert not names & set(FIELDS.values())
    assert set(SCOPES) <= names
