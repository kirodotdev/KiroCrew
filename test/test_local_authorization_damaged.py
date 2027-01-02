"""One damaged row of the grant record costs the owner only that grant: the others are listed
and revoked as before, and the damaged one is listed, named as such, and can be revoked."""

from __future__ import annotations

import json
from typing import Any

import pytest
import test_crew_api_grant_requests as harness

from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard import local_authorization_installed as installed

client = harness.client
clock = harness.clock
AS_OWNER, GRANTS = harness.AS_OWNER, harness.GRANTS

ABSENT = object()
#: What a row is changed to: the row itself, or some of its fields.
WHOLE: dict[str, Any] = {"text": "no object", "null": None, "empty": {}, "a list": []}
FIELDS: dict[str, dict[str, Any]] = {
    "no expiry": {"expires_at": ABSENT},
    "expiry is text": {"expires_at": "soon"},
    "expiry is true": {"expires_at": True},
    "expiry is no number": {"expires_at": float("nan")},
    "expiry is infinite": {"expires_at": float("inf")},
    "no refresh expiry": {"refresh_expires_at": ABSENT},
    "refresh expiry is text": {"refresh_expires_at": "soon"},
    "refresh expiry is no number": {"refresh_expires_at": float("nan")},
    "no namespace": {"namespace": ABSENT},
    "no client": {"client_id": ABSENT},
    "bots is a list": {"bots": ["alpha"]},
    "scopes is a number": {"scopes": 3},
    "no status": {"status": ABSENT},
    "status is a number": {"status": 1},
    "an owner's own, no expiry": {"kind": la.KIND_OWNER_REMOTE, "expires_at": ABSENT},
}
DAMAGE = [*WHOLE, *FIELDS]


def _damage(store: la.LocalAuthorization, grant_id: str, how: str) -> None:
    record = json.loads(store._path.read_text(encoding="utf-8"))
    if how in WHOLE:
        record["grants"][grant_id] = WHOLE[how]
    else:
        row = record["grants"][grant_id]
        row.update(FIELDS[how])
        record["grants"][grant_id] = {k: v for k, v in row.items() if v is not ABSENT}
    store._path.write_text(json.dumps(record), encoding="utf-8")


async def _two(client, clock) -> tuple[str, str]:
    """Two apps' grants, the older one first."""
    first = (await harness._approved_tokens(client, clock))[1]["grant_id"]
    clock.now += 1
    return first, (await harness._approved_tokens(client, clock))[1]["grant_id"]


async def _list(client, query: str = "") -> list[dict[str, Any]]:
    answer = await client.get(GRANTS + query, headers=AS_OWNER)
    body = await answer.json()
    assert answer.status == 200, body
    # The contract does not describe a row of kind ``owner_remote`` yet, whole or damaged.
    known = [row for row in body["data"] if row["kind"] != la.KIND_OWNER_REMOTE]
    harness._valid("GrantList", {**body, "data": known})
    return body["data"]


async def _revoke(client, grant_id: str) -> int:
    return (await client.delete(harness._grant(grant_id), headers=AS_OWNER)).status


@pytest.mark.asyncio
@pytest.mark.parametrize("how", DAMAGE)
async def test_the_owner_sees_both_and_revokes_both(client, clock, how) -> None:
    good, bad = await _two(client, clock)
    whole = {row["id"]: row for row in await _list(client)}
    _damage(client.store, bad, how)

    rows = {row["id"]: row for row in await _list(client)}
    assert set(rows) == {good, bad}
    assert rows[good] == whole[good]
    assert "damaged" in rows[bad]["app"]["name"]

    assert await _revoke(client, good) == 200
    kept = json.loads(client.store._path.read_text(encoding="utf-8"))["grants"]
    assert kept[good]["status"] == "revoked"
    # Still there for the owner to see: another grant's change takes no damaged one away.
    assert [row["id"] for row in await _list(client)] == [bad]

    assert await _revoke(client, bad) == 200
    kept = json.loads(client.store._path.read_text(encoding="utf-8"))["grants"]
    assert kept[bad]["status"] == "revoked"
    assert kept[bad]["expires_at"] > clock.now
    assert await _list(client) == []
    # Asked again, the answer is the same.
    assert await _revoke(client, bad) == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["text", "no expiry", "refresh expiry is text"])
async def test_a_damaged_grant_revoked_first_leaves_the_other_working(client, clock, how) -> None:
    good, bad = await _two(client, clock)
    whole = client.store.grant(good)
    _damage(client.store, bad, how)
    assert await _revoke(client, bad) == 200
    assert client.store.grant(good) == whole
    if how == "refresh expiry is text":
        return  # its own expiry can be read, and the refusal is kept until then
    # The revoked row goes from the record in its turn, as any other does.
    clock.now = whole["expires_at"] - la.REFRESH_MAX_SECS + la.REFRESH_IDLE_SECS - 1
    client.store.update(good, pause=True, bots=None, caller=harness.OWNER)
    assert set(json.loads(client.store._path.read_text(encoding="utf-8"))["grants"]) == {good}


@pytest.mark.asyncio
async def test_a_damaged_row_keeps_what_can_be_read(client, clock) -> None:
    _good, bad = await _two(client, clock)
    (before,) = [row for row in await _list(client) if row["id"] == bad]
    _damage(client.store, bad, "refresh expiry is text")
    (row,) = [row for row in await _list(client) if row["id"] == bad]
    assert row["app"]["name"].startswith(before["app"]["name"])
    for field in ("client_id", "scopes", "status", "created_at", "expires_at", "kind"):
        assert row[field] == before[field], field
    # The mark is the owner's list's alone: the record keeps the name as it was, and the
    # app reads nothing of its own grant (``LocalAuthorization.grant``).
    kept = json.loads(client.store._path.read_text(encoding="utf-8"))["grants"][bad]
    assert kept["client_name"] == before["app"]["name"]
    with pytest.raises(ValueError):
        client.store.grant(bad)


@pytest.mark.asyncio
async def test_a_change_of_a_damaged_grant_says_to_revoke_it(client, clock) -> None:
    _good, bad = await _two(client, clock)
    _damage(client.store, bad, "scopes is a number")
    path = harness._grant(bad)
    for answer in (
        await client.patch(path, json={"status": "paused"}, headers=AS_OWNER),
        await client.post(path + "/resume", headers=AS_OWNER),
    ):
        error = (await answer.json())["error"]
        assert (answer.status, error["code"]) == (503, "instance_unavailable")
        assert "revoke it" in error["message"]


@pytest.mark.asyncio
async def test_the_list_pages_over_a_damaged_row(client, clock) -> None:
    good, bad = await _two(client, clock)
    _damage(client.store, bad, "text")
    seen, after = [], ""
    while True:
        page = await _list(client, "?limit=1" + after)
        if not page:
            break
        seen.append(page[0]["id"])
        after = f"&after={page[0]['id']}"
    assert sorted(seen) == sorted([good, bad])


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["expiry is text", "refresh expiry is text"])
async def test_a_damaged_row_that_was_revoked_or_has_expired_is_not_listed(
    client, clock, how
) -> None:
    good, bad = await _two(client, clock)
    record = json.loads(client.store._path.read_text(encoding="utf-8"))
    if how == "expiry is text":
        record["grants"][bad] = {"status": "revoked", "expires_at": "soon"}
    else:
        record["grants"][bad].update(refresh_expires_at="soon", expires_at=clock.now - 1)
    client.store._path.write_text(json.dumps(record), encoding="utf-8")
    assert [row["id"] for row in await _list(client)] == [good]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rec", ["no object", None, {}, {"expires_at": "soon", "status": "pending"}]
)
async def test_a_damaged_request_keeps_no_grant_from_its_revoke(client, clock, rec) -> None:
    good, _other = await _two(client, clock)
    record = json.loads(client.store._path.read_text(encoding="utf-8"))
    record["requests"]["greq_broken"] = rec
    client.store._path.write_text(json.dumps(record), encoding="utf-8")
    listed = await client.get(harness.LIST, headers=AS_OWNER)
    assert (listed.status, (await listed.json())["data"]) == (200, [])
    assert await _revoke(client, good) == 200
    kept = json.loads(client.store._path.read_text(encoding="utf-8"))
    assert kept["grants"][good]["status"] == "revoked"
    # Nobody can answer or redeem it: it goes, and the app asks again.
    assert "greq_broken" not in kept["requests"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["text", "no expiry"])
async def test_an_app_is_turned_off_and_removed_beside_a_damaged_row(
    client, clock, monkeypatch, how
) -> None:
    _good, bad = await _two(client, clock)
    terms = installed.InstalledTerms("notes-app", ["responses:write"], "sha256:1")
    own = installed.turn_on(client.store, "notes-app", terms, caller="app_enable")
    _damage(client.store, bad, how)
    assert installed.turn_off(client.store, "notes-app", caller="app_disable") == own
    assert installed.remove(client.store, "notes-app", caller="app_remove") == [own]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ends", [ABSENT, "soon", "9999999999", None, True, float("nan"), float("inf")]
)
async def test_a_token_whose_grant_has_no_readable_expiry_is_refused(client, clock, ends) -> None:
    """The damaged row stays in the record until the owner revokes it; its token works for
    nothing meanwhile."""
    token = (await harness._approved_tokens(client, clock))[1]
    assert client.store.verify(token["access_token"]) is not None
    record = json.loads(client.store._path.read_text(encoding="utf-8"))
    row = record["grants"][token["grant_id"]]
    row["expires_at"] = ends
    if ends is ABSENT:
        del row["expires_at"]
    client.store._path.write_text(json.dumps(record), encoding="utf-8")
    assert client.store.verify(token["access_token"]) is None
    assert client.store.verify(token["access_token"], expired_ok=True) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rec", ["no object", None, {}, {"expires_at": "soon", "status": "pending"}]
)
async def test_an_app_asks_and_is_answered_beside_a_damaged_request(client, clock, rec) -> None:
    client.store._save({"requests": {}, "grants": {}}, clock.now)
    client.store._path.write_text(
        json.dumps({"requests": {"greq_broken": rec}, "grants": {}}), encoding="utf-8"
    )
    grant_id = (await harness._approved_tokens(client, clock))[1]["grant_id"]
    assert [row["id"] for row in await _list(client)] == [grant_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["text", "null", "a list"])
async def test_a_revoked_row_of_unknown_kind_counts_as_a_remote_credential(
    client, clock, how
) -> None:
    """Nothing says it was not one, so what is stricter for one stays so after the revoke."""
    _good, bad = await _two(client, clock)
    _damage(client.store, bad, how)
    assert await _revoke(client, bad) == 200
    assert entry.holds_owner_remote_record(client.store)


@pytest.mark.asyncio
async def test_no_damaged_field_of_one_request_hides_the_others(client, clock) -> None:
    """Every field a waiting request holds, missing or of a wrong type: the owner still
    sees the other request, and the app can still ask."""
    good, bad = await harness._ask(client), await harness._ask(client)
    path = client.store._path
    whole = json.loads(path.read_text(encoding="utf-8"))
    assert {"bots", "workspace_roots", "scopes", "entitlements"} <= set(whole["requests"][bad])
    for field in whole["requests"][bad]:
        for value in (ABSENT, None, 3, "x", [3], [None], {"a": 1}, float("nan")):
            record = json.loads(json.dumps(whole))
            record["requests"][bad][field] = value
            if value is ABSENT:
                del record["requests"][bad][field]
            path.write_text(json.dumps(record), encoding="utf-8")
            answer = await client.get(harness.LIST, headers=AS_OWNER)
            body = await answer.json()
            assert answer.status == 200, (field, value, body)
            seen = [row for row in body["data"] if row["id"] == good]
            assert len(seen) == 1, (field, value)
            harness._valid("GrantRequestList", {**body, "data": seen})
            path.write_text(json.dumps(record), encoding="utf-8")
            assert await harness._ask(client), (field, value)


async def _redeemed(client, clock, monkeypatch) -> tuple[str, dict[str, Any], str]:
    """An app's request, its tokens and the code it redeemed."""
    codes: list[str] = []
    exchange = client.store.exchange_code
    monkeypatch.setattr(
        client.store, "exchange_code", lambda *a, **k: codes.append(a[1]) or exchange(*a, **k)
    )
    request_id, tokens = await harness._approved_tokens(client, clock)
    return request_id, tokens, codes[0]


async def _use_again(client, code: str) -> tuple[int, str]:
    form = {
        "grant_type": "authorization_code",
        "client_id": harness.ASK["client_id"],
        "code": code,
        "redirect_uri": harness.REDIRECT,
        "code_verifier": harness.VERIFIER,
    }
    answer = await client.post("/oauth/token", data=form)
    return answer.status, (await answer.json())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", DAMAGE)
async def test_a_code_used_again_for_a_damaged_grant_is_refused(
    client, clock, monkeypatch, how
) -> None:
    _request, tokens, code = await _redeemed(client, clock, monkeypatch)
    _damage(client.store, tokens["grant_id"], how)
    assert await _use_again(client, code) == (400, "invalid_grant")
    assert client.store.verify(tokens["access_token"]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["bots", "scopes", "user_code", "expires_at", "created_at"])
async def test_a_code_used_again_revokes_its_grant_though_the_request_is_damaged(
    client, clock, monkeypatch, field
) -> None:
    request_id, tokens, code = await _redeemed(client, clock, monkeypatch)
    other = (await harness._approved_tokens(client, clock))[1]["grant_id"]
    record = json.loads(client.store._path.read_text(encoding="utf-8"))
    record["requests"][request_id][field] = None
    client.store._path.write_text(json.dumps(record), encoding="utf-8")
    assert await _revoke(client, other) == 200  # a change of the record keeps the request
    assert client.store.verify(tokens["access_token"]) is not None
    assert await _use_again(client, code) == (400, "invalid_grant")
    assert client.store.verify(tokens["access_token"]) is None
