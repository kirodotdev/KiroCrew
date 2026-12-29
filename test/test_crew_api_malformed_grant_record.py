"""A local grant whose record lost a field or holds one of the wrong type is unusable:
the request is refused, never answered as allowed, and never with a 500."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import pytest
import test_crew_api_responses_background_folders as folders_harness
from test_crew_api_grant_turn import ASK, PATH, _hermetic_home  # noqa: F401

app = folders_harness.app
client = folders_harness.client
clock = folders_harness.clock
folders = folders_harness.folders
grants = folders_harness.grants
_real_token_auth = folders_harness._real_token_auth
_owner_or_app = folders_harness._owner_or_app

SENTINEL = "sentinel-record-text-7f3a"
SHAPES = {
    "no_refresh_expiry": lambda g: g.pop("refresh_expires_at"),
    "refresh_expiry_wrong_type": lambda g: g.update(refresh_expires_at=SENTINEL),
    "no_expiry": lambda g: g.pop("expires_at"),
    "expiry_wrong_type": lambda g: g.update(expires_at=SENTINEL),
}


def _malform(monkeypatch, grants, grant_id: str, shape: str) -> None:
    """Every later read of the record finds grant *grant_id* malformed as *shape*."""
    load = grants._load

    def _load() -> Any:
        state = load()
        grant = state["grants"][grant_id]
        grant["client_name"] = SENTINEL
        SHAPES[shape](grant)
        return state

    monkeypatch.setattr(grants, "_load", _load)


def _denied(client) -> list[dict[str, Any]]:
    seen = [call.kwargs for call in client.audit.log_api_access.call_args_list]
    return [row for row in seen if row.get("outcome") == "denied"]


async def _ask(client, app, which: str, folders) -> Any:
    if which == "grant":
        return await client.get("/v1/crew/grant", headers=app.headers)
    if which == "create":
        crew = {"crew": {"workdir": os.path.join(folders[0], "sub")}}
        return await client.post("/v1/conversations", json=crew, headers=app.headers)
    return await client.post(PATH, json={**ASK, "conversation": which}, headers=app.headers)


def _audited(monkeypatch, client) -> None:
    from kiro_crew.dashboard import crew_api_auth, crew_api_conversations, crew_api_grant_self

    for module in (crew_api_auth, crew_api_conversations, crew_api_grant_self):
        monkeypatch.setattr(module, "sel", lambda: client.audit)


async def _answer_to(client, app, grants, folders, monkeypatch, caplog, which, shape) -> Any:
    _audited(monkeypatch, client)
    if which == "turn":
        made = await _ask(client, app, "create", folders)
        assert made.status == 200, await made.text()
        which = (await made.json())["id"]
    _malform(monkeypatch, grants, app.grant_id, shape)
    client.audit.log_api_access.reset_mock()
    caplog.set_level(logging.DEBUG)
    answer = await _ask(client, app, which, folders)
    return answer, await answer.text()


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["no_refresh_expiry", "refresh_expiry_wrong_type"])
@pytest.mark.parametrize(
    "which, status, code",
    [
        ("grant", 503, "instance_unavailable"),
        ("create", 403, "workspace_not_granted"),
    ],
)
async def test_a_malformed_refresh_expiry_refuses_with_one_denied_row_and_no_record_text(
    client, app, grants, folders, monkeypatch, caplog, which, status, code, shape
) -> None:
    answer, text = await _answer_to(client, app, grants, folders, monkeypatch, caplog, which, shape)
    assert (answer.status, json.loads(text)["error"]["code"]) == (status, code), text
    assert [row["error"] for row in _denied(client)] == [code]
    assert SENTINEL not in text
    assert SENTINEL not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["no_expiry", "expiry_wrong_type"])
@pytest.mark.parametrize("which", ["grant", "create", "turn"])
async def test_a_malformed_expiry_is_refused_as_a_token_that_does_not_verify(
    client, app, grants, folders, monkeypatch, caplog, which, shape
) -> None:
    answer, text = await _answer_to(client, app, grants, folders, monkeypatch, caplog, which, shape)
    assert (answer.status, json.loads(text)["error"]["code"]) == (401, "invalid_token"), text
    assert SENTINEL not in text
    assert SENTINEL not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["no_refresh_expiry", "refresh_expiry_wrong_type"])
async def test_a_turn_on_a_malformed_refresh_expiry_is_refused_unavailable(
    client, app, grants, folders, monkeypatch, caplog, shape
) -> None:
    """A route that changes something does not judge its own 5xx again, so the Bot's
    admission writes this refusal's one ``denied`` row where it refuses."""
    answer, text = await _answer_to(
        client, app, grants, folders, monkeypatch, caplog, "turn", shape
    )
    assert (answer.status, json.loads(text)["error"]["code"]) == (503, "instance_unavailable")
    assert [row["error"] for row in _denied(client)] == ["instance_unavailable"]
    assert SENTINEL not in str(client.audit.log_api_access.call_args_list)
    assert SENTINEL not in text
    assert SENTINEL not in caplog.text


#: Times ``int()`` cannot take: too big, infinite, NaN, not a number, none at all.
BAD_TIMES = {
    "too_big": "9" * 5000,
    "infinite": float("inf"),
    "nan": float("nan"),
    "not_a_number": SENTINEL,
    "none": None,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["created_at", "expires_at"])
@pytest.mark.parametrize("bad", sorted(BAD_TIMES))
async def test_a_grant_time_int_cannot_take_refuses_a_bot_list_unavailable(
    client, app, grants, folders, monkeypatch, caplog, field, bad
) -> None:
    """An expiry ``int()`` refuses reads as an unreadable record: 503, one row. A start
    is only shown, so one like that refuses nothing."""
    monkeypatch.setitem(SHAPES, f"bad_{field}_{bad}", lambda g: g.update({field: BAD_TIMES[bad]}))
    _audited(monkeypatch, client)
    _malform(monkeypatch, grants, app.grant_id, f"bad_{field}_{bad}")
    client.audit.log_api_access.reset_mock()
    caplog.set_level(logging.DEBUG)
    answer = await client.get("/v1/models", headers=app.headers)
    text = await answer.text()
    if field == "created_at":
        assert answer.status == 200
    elif bad in ("too_big", "not_a_number", "none"):
        # The token check reads this one first, as for a missing expiry above.
        assert (answer.status, json.loads(text)["error"]["code"]) == (401, "invalid_token")
    else:
        assert (answer.status, json.loads(text)["error"]["code"]) == (503, "instance_unavailable")
        assert [row["error"] for row in _denied(client)] == ["instance_unavailable"]
    assert SENTINEL not in text
    assert SENTINEL not in caplog.text
