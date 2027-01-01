"""``POST`` and ``DELETE /api/connections/{slug}/access-token``, end to end on real files.

The provider's verdict is set per test; asking it is covered in
``test_connections_access_token.py``.
"""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import connections_card_helpers
import pytest
from connections_card_helpers import (
    NON_OWNER,
    CardHome,
    add_and_connect,
    card_client,
    card_entry,
    card_home,
    status_row,
)

from kiro_crew.connections import access_token as tokens
from kiro_crew.connections import mint
from kiro_crew.dashboard.handlers import connections_access_token as routes

_ = card_home

PATH = "/api/connections/github/access-token"
TOKEN = "test_access_token_0123456789"
NAME = "CONNECTIONS_GITHUB_ACCESS_TOKEN"
URL = card_entry("github")["url"]
ENTRY = {"url": URL, "headers": {"Authorization": f"Bearer secret://{NAME}"}}


@pytest.fixture(autouse=True)
def verdict(_floor_monkeypatch) -> dict:
    """What the provider says, and every token it was asked about."""
    state: dict = {"answer": "ok", "asked": []}

    async def _check(provider, token: str) -> str:
        state["asked"].append((provider["slug"], token))
        return state["answer"]

    _floor_monkeypatch.setattr(tokens, "check_access_token", _check)
    return state


async def _send(method: str, path: str = PATH, **kwargs):
    client = await card_client()
    try:
        resp = await client.request(method, path, **kwargs)
        return resp.status, await resp.text()
    finally:
        await client.close()


async def _post(token: object = TOKEN, **kwargs):
    status, text = await _send("POST", json={"token": token}, **kwargs)
    return status, json.loads(text)


def _open_chat(monkeypatch, *, takes_changes_live: bool = True) -> list[str]:
    """One open chat, and what each request did to it: ``marked`` or ``restarted``."""
    from kiro_crew.dashboard.handlers import sessions

    done: list[str] = []
    chat = SimpleNamespace(
        mcp_config_hot_reload=False,
        mcp_config_wire_reinject=takes_changes_live,
        mark_mcp_config_changed=lambda: done.append("marked"),
    )
    manager = SimpleNamespace(active_providers=lambda: [chat], warm_providers=lambda: [])

    async def _restart(request) -> int:
        done.append("restarted")
        return 1

    monkeypatch.setattr(sessions, "_reset_all_sessions", _restart)
    monkeypatch.setattr(connections_card_helpers, "OPEN_SESSIONS", manager)
    return done


def _stored() -> str | None:
    held = tokens.open_vault().get(NAME)
    return held.reveal() if held is not None else None


@pytest.mark.asyncio
async def test_an_accepted_token_is_saved_once_and_shown_nowhere(card_home: CardHome, caplog):
    with caplog.at_level(logging.DEBUG):
        client = await card_client()
        try:
            before = await status_row(client, "github")
            resp = await client.post(PATH, json={"token": f" {TOKEN}\n"})
            text = await resp.text()
            row = await status_row(client, "github")
        finally:
            await client.close()
    assert resp.status == 200 and json.loads(text)["ok"] is True
    assert _stored() == TOKEN
    assert card_home.servers() == {"github": ENTRY}
    assert card_home.rebuilds == 1
    for place in (text, caplog.text, repr(card_home.audits), card_home.store.read_text()):
        assert TOKEN not in place
    assert (before["authKind"], before["accessTokenSupported"]) == ("oauth", True)
    assert row.pop("connectedSince")
    assert row == {
        "slug": "github",
        "status": "connected",
        "reason": "access_token",
        "grantPresent": True,
        "authKind": "token",
        "accessTokenSupported": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("answer", "status"), [("invalid_token", 400), ("unreachable", 502)])
async def test_a_token_the_provider_does_not_confirm_changes_nothing(
    card_home: CardHome, verdict, answer, status
):
    verdict["answer"] = answer
    code, body = await _post()
    assert (code, body["code"]) == (status, answer)
    assert TOKEN not in json.dumps(body)
    assert card_home.vault() == [] and card_home.servers() == {} and card_home.rebuilds == 0


@pytest.mark.asyncio
async def test_a_refused_replacement_keeps_the_token_in_use(card_home: CardHome, verdict):
    assert (await _post())[0] == 200
    verdict["answer"] = "invalid_token"
    assert (await _post("another_token"))[0] == 400
    assert _stored() == TOKEN and card_home.servers() == {"github": ENTRY}


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "", "two words", "https://github.com", 5])
async def test_what_cannot_be_a_token_is_not_sent_to_the_provider(card_home, verdict, token):
    status, body = await _post(token)
    assert (status, body["code"]) == (400, "invalid_token")
    assert verdict["asked"] == []


@pytest.mark.asyncio
async def test_bodies_and_providers_that_do_not_fit(card_home: CardHome, verdict):
    status, text = await _send("POST", data="{not json")
    assert (status, json.loads(text)["code"]) == (400, "invalid_body")
    for method in ("POST", "DELETE"):
        for slug, code in (("notion", "not_supported"), ("no-such", "unknown_provider")):
            status, text = await _send(
                method, f"/api/connections/{slug}/access-token", json={"token": TOKEN}
            )
            assert (status, json.loads(text)["code"]) == (400, code)
    assert verdict["asked"] == [] and card_home.vault() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "DELETE"])
@pytest.mark.parametrize("headers", [NON_OWNER, {"X-Test-App": "some-app"}])
async def test_only_the_owner_may_change_it(card_home: CardHome, verdict, method, headers):
    assert (await _post())[0] == 200
    status, _text = await _send(method, json={"token": "another_token"}, headers=headers)
    assert status == 403
    assert len(verdict["asked"]) == 1 and _stored() == TOKEN
    assert card_home.servers() == {"github": ENTRY}


@pytest.mark.asyncio
async def test_a_server_the_policy_refuses_is_not_connected(card_home, verdict, monkeypatch):
    monkeypatch.setattr(routes, "extension_install_denied", lambda kind, name: "not on the list")
    status, body = await _post()
    assert (status, body["code"]) == (403, "blocked_by_policy")
    assert "not on the list" in body["error"]
    assert verdict["asked"] == [] and card_home.vault() == []


@pytest.mark.asyncio
async def test_a_server_the_policy_refuses_by_address_is_not_connected(
    card_home, verdict, monkeypatch
):
    asked: list[dict] = []

    def _refusals(servers, *, audit_as="", new=False):
        asked.append({"servers": servers, "new": new})
        return {"github": "Your organization's policy does not allow this MCP server."}

    monkeypatch.setattr(routes, "refusals", _refusals)
    status, body = await _post()
    assert (status, body["code"]) == (403, "blocked_by_policy")
    assert asked == [{"servers": {"github": {"url": ENTRY["url"]}}, "new": True}]
    assert verdict["asked"] == [] and card_home.vault() == []


@pytest.mark.asyncio
async def test_removing_a_token_still_works_under_that_policy(card_home, monkeypatch):
    assert (await _post())[0] == 200
    monkeypatch.setattr(routes, "extension_install_denied", lambda kind, name: "not on the list")
    assert (await _send("DELETE"))[0] == 200
    assert card_home.vault() == [] and card_home.servers() == {}


@pytest.mark.asyncio
async def test_a_server_of_the_same_name_at_another_address_is_left_alone(card_home, verdict):
    own = {"github": {"url": "https://ghe.example.com/mcp", "headers": {"Authorization": "x"}}}
    card_home.write(own)
    status, body = await _post()
    assert (status, body["code"]) == (409, "entry_conflict")
    assert card_home.servers() == own and card_home.vault() == [] and verdict["asked"] == []


@pytest.mark.asyncio
async def test_a_card_waiting_on_a_sign_in_can_switch_to_a_token(card_home: CardHome, monkeypatch):
    from kiro_crew.dashboard.handlers import connections

    monkeypatch.setattr(connections, "_oauth_client_configured", lambda _p: True)
    client = await card_client()
    try:
        await add_and_connect(client, "github")
        assert mint._mints["github"]["state"] == "waiting"
        assert (await client.post(PATH, json={"token": TOKEN})).status == 200
        row = await status_row(client, "github")
    finally:
        await client.close()
    assert mint._mints.get("github", {}).get("state") != "waiting"
    assert card_home.servers() == {"github": ENTRY}
    assert row["authKind"] == "token" and "mintFailure" not in row


@pytest.mark.asyncio
@pytest.mark.parametrize("had_one", [False, True])
async def test_a_failed_entry_write_puts_the_vault_back(card_home, monkeypatch, had_one):
    if had_one:
        assert (await _post())[0] == 200
    servers = card_home.servers()

    def _refuse(*_a: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(routes, "_write_token_entry", _refuse)
    status, body = await _post("another_token")
    assert (status, body["code"]) == (500, "save_failed")
    assert _stored() == (TOKEN if had_one else None)
    assert card_home.servers() == servers


@pytest.mark.asyncio
async def test_delete_removes_token_and_entry_and_can_be_repeated(card_home: CardHome):
    assert (await _post())[0] == 200
    for _n in range(2):
        status, text = await _send("DELETE")
        assert status == 200 and json.loads(text)["ok"] is True
        assert card_home.vault() == [] and card_home.servers() == {}
    assert card_home.rebuilds == 2, "one for the save, one for the removal that did something"


#: A chat that takes a change at its next message, then one that cannot (Claude Code).
_CHATS = pytest.mark.parametrize(("live", "done"), [(True, ["marked"]), (False, ["restarted"])])


@_CHATS
@pytest.mark.asyncio
async def test_delete_ends_the_server_in_open_chats(card_home: CardHome, monkeypatch, live, done):
    chat = _open_chat(monkeypatch, takes_changes_live=live)
    assert (await _post())[0] == 200
    chat.clear()
    assert (await _send("DELETE"))[0] == 200
    assert chat == done
    assert (await _send("DELETE"))[0] == 200
    assert chat == done, "a repeat changes nothing, so it leaves the chats alone"


@pytest.mark.asyncio
async def test_delete_over_an_unreadable_config_changes_nothing(card_home: CardHome):
    from kiro_crew.config import config_dir

    assert (await _post())[0] == 200
    (config_dir() / "mcp.json").write_text("{not json", encoding="utf-8")
    status, text = await _send("DELETE")
    assert (status, json.loads(text)["code"]) == (500, "save_failed")
    assert _stored() == TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["failed", "ambiguous", "absent"])
async def test_delete_keeps_the_token_while_the_entry_is_still_there(
    card_home: CardHome, monkeypatch, result
):
    from kiro_crew.dashboard.handlers import mcp

    assert (await _post())[0] == 200
    monkeypatch.setattr(mcp, "_purge_server_config", lambda *_a, **_k: {"kirocrew": result})
    status, text = await _send("DELETE")
    assert (status, json.loads(text)["code"]) == (500, "save_failed")
    assert _stored() == TOKEN and set(card_home.servers()) == {"github"}


@pytest.mark.asyncio
async def test_an_unreadable_vault_reads_as_unknown(card_home: CardHome, monkeypatch):
    assert (await _post())[0] == 200

    def _broken() -> None:
        raise OSError("vault unreadable")

    monkeypatch.setattr(tokens, "open_vault", _broken)
    client = await card_client()
    try:
        row = await status_row(client, "github")
    finally:
        await client.close()
    assert row["grantIndeterminate"] is True and row["grantPresent"] is False


@pytest.mark.asyncio
async def test_delete_keeps_an_entry_that_signs_in_another_way(card_home: CardHome):
    assert (await _post())[0] == 200
    card_home.write({"github": card_entry("github")})
    assert (await _send("DELETE"))[0] == 200
    assert card_home.vault() == [] and card_home.servers() == {"github": card_entry("github")}


@pytest.mark.asyncio
async def test_a_token_gone_from_the_vault_reads_as_not_connected(card_home: CardHome):
    assert (await _post())[0] == 200
    await tokens.open_vault().delete(NAME)
    client = await card_client()
    try:
        row = await status_row(client, "github")
    finally:
        await client.close()
    assert (row["status"], row["reason"]) == ("not_connected", "access_token_missing")
    assert row["authKind"] == "token" and row["grantPresent"] is False


@_CHATS
@pytest.mark.asyncio
async def test_disconnect_removes_the_token(card_home: CardHome, monkeypatch, live, done):
    chat = _open_chat(monkeypatch, takes_changes_live=live)
    client = await card_client()
    try:
        before = await status_row(client, "github")
        assert (await client.post(PATH, json={"token": TOKEN})).status == 200
        chat.clear()
        resp = await client.post("/api/connections/disconnect", json={"slug": "github"})
        body = await resp.json()
        after = await status_row(client, "github")
    finally:
        await client.close()
    assert body["ok"] is True and body["entryRemoved"] is True and body["grantRemoved"] is True
    assert body["grantSurviving"] == []
    assert card_home.vault() == [] and card_home.servers() == {}
    assert after == before
    assert chat == done, "an open chat drops the server at its next message"


@pytest.mark.asyncio
async def test_disconnect_says_when_the_token_could_not_be_removed(card_home, monkeypatch):
    chat = _open_chat(monkeypatch)
    client = await card_client()
    try:
        assert (await client.post(PATH, json={"token": TOKEN})).status == 200
        chat.clear()

        async def _refuse(_slug: str) -> bool:
            raise OSError("vault locked")

        monkeypatch.setattr(tokens, "forget_access_token", _refuse)
        resp = await client.post("/api/connections/disconnect", json={"slug": "github"})
        body = await resp.json()
    finally:
        await client.close()
    assert body["grantSurviving"] == ["access_token"]
    assert chat == ["marked"], "the entry is gone, so open chats let go of it all the same"


def test_the_secrets_panel_lists_the_token_and_does_not_edit_it():
    from kiro_crew.dashboard.handlers import secrets

    refused = secrets._connections_client_secret_owned(NAME)
    assert refused is not None and refused.status == 409
    assert json.loads(refused.text or "")["code"] == "managed_by_connections"
    assert secrets._connections_client_secret_owned("MY_OWN_TOKEN") is None
