"""A sign-in declined at the provider leaves the card as it was before Connect.

Driven through the routes the page uses, on real files: the add, the mint, the two
polls. Only the engine is a stand-in, since every engine ends the same way, with a
mint row that says why.
"""

from __future__ import annotations

import asyncio

import pytest
from connections_card_helpers import (
    CardHome,
    add_and_connect,
    card_client,
    card_entry,
    card_home,
    connect,
    status_row,
)

from kiro_crew.connections import connect_rollback, crew_oauth, mint, status

_ = card_home

SLUG = "linear"
#: How each kind of sign-in ends a row when the person said no at the provider: its reason,
#: and whether it needs ``declined`` beside it, since that reason covers every refusal.
DECLINED = [("crew_oauth_callback_access_denied", False), ("mint_sign_in_rejected", True)]
#: What a provider answers when it, or the app it knows, is at fault.
FAULTS = sorted(
    f"crew_oauth_{code}"
    for code in {*crew_oauth.CALLBACK_ERROR_CODES.values(), crew_oauth.CALLBACK_REFUSED}
    if f"crew_oauth_{code}" != DECLINED[0][0]
)


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "flagged"), DECLINED)
async def test_a_declined_first_connect_leaves_the_card_as_before(
    card_home: CardHome, reason, flagged
):
    client = await card_client()
    try:
        before = await status_row(client, SLUG)
        await add_and_connect(client, SLUG)
        assert card_home.servers() == {SLUG: card_entry(SLUG)}
        card_home.end(SLUG, "failed", reason)
        if flagged:
            mint._mints[SLUG]["declined"] = True
        rebuilt = card_home.rebuilds

        polled = await (await client.get("/api/connections/mint", params={"slug": SLUG})).json()
        after = await status_row(client, SLUG)
    finally:
        await client.close()

    # The waiting page still learns why, once; the card itself is back to the start.
    assert (polled["state"], polled["reason"]) == ("failed", reason)
    assert after == before
    assert card_home.servers() == {}
    assert card_home.rebuilds == rebuilt + 1, "new chats must not load the removed server"
    assert ("connections_connect_undone", "ok") in card_home.operations()


@pytest.mark.asyncio
async def test_the_status_feed_alone_undoes_it_too(card_home: CardHome):
    # The page that started the sign-in may be closed by then.
    client = await card_client()
    try:
        before = await status_row(client, SLUG)
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        assert await status_row(client, SLUG) == before
    finally:
        await client.close()
    assert card_home.servers() == {}


@pytest.mark.asyncio
async def test_a_declined_reconnect_keeps_the_entry_that_was_there(card_home: CardHome):
    card_home.write({SLUG: card_entry(SLUG)})
    client = await card_client()
    try:
        await connect(client, SLUG)
        card_home.decline(SLUG)
        row = await status_row(client, SLUG)
    finally:
        await client.close()
    assert card_home.servers() == {SLUG: card_entry(SLUG)}
    assert row["mintFailure"] == "mint_sign_in_rejected"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("expired", ""),
        ("expired", "mint_process_gone"),
        ("failed", "mint_no_url"),
        # The token request failed, or the engine gave no reason: not the person's choice.
        ("failed", "mint_sign_in_rejected"),
        ("failed", "crew_oauth_callback_port_busy"),
        *(("failed", reason) for reason in FAULTS),
        ("waiting", ""),
    ],
)
async def test_any_other_end_keeps_the_entry(card_home: CardHome, state, reason):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        mint._mints[SLUG]["generation"] = 1 if state == "waiting" else None
        if state != "waiting":
            card_home.end(SLUG, state, reason)
        await connect_rollback.undo_refused_connects()
    finally:
        await client.close()
    assert card_home.servers() == {SLUG: card_entry(SLUG)}


@pytest.mark.asyncio
async def test_an_entry_the_user_changed_meanwhile_is_kept(card_home: CardHome):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        changed = {**card_entry(SLUG), "disabledTools": ["create_issue"]}
        card_home.write({SLUG: changed})
        card_home.decline(SLUG)
        row = await status_row(client, SLUG)
    finally:
        await client.close()
    assert card_home.servers() == {SLUG: changed}
    assert row["mintFailure"] == "mint_sign_in_rejected"


def _engine_store(monkeypatch: pytest.MonkeyPatch, held: bool | None) -> None:
    monkeypatch.setattr(status, "grant_presence_map", lambda _p: {SLUG: held})


def _crew_store(monkeypatch: pytest.MonkeyPatch, held: bool | None) -> None:
    monkeypatch.setattr(crew_oauth, "holds_grant", lambda _slug: held)


@pytest.mark.asyncio
@pytest.mark.parametrize("store", [_engine_store, _crew_store])
async def test_an_entry_that_holds_a_sign_in_is_kept_for_good(
    card_home: CardHome, monkeypatch, store
):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        store(monkeypatch, True)
        await connect_rollback.undo_refused_connects()
        store(monkeypatch, False)
        await connect_rollback.undo_refused_connects()
    finally:
        await client.close()
    assert card_home.servers() == {SLUG: card_entry(SLUG)}


@pytest.mark.asyncio
@pytest.mark.parametrize("store", [_engine_store, _crew_store])
async def test_a_store_that_cannot_be_read_now_is_asked_again(
    card_home: CardHome, monkeypatch, store
):
    client = await card_client()
    try:
        before = await status_row(client, SLUG)
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        with monkeypatch.context() as unreadable:
            store(unreadable, None)
            await connect_rollback.undo_refused_connects()
        assert card_home.servers() == {SLUG: card_entry(SLUG)}
        assert await status_row(client, SLUG) == before
    finally:
        await client.close()
    assert card_home.servers() == {}


@pytest.mark.asyncio
async def test_a_config_that_cannot_be_read_now_is_asked_again(card_home: CardHome):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        saved = card_home.store.read_text(encoding="utf-8")
        card_home.store.write_text("{", encoding="utf-8")
        await connect_rollback.undo_refused_connects()
        assert card_home.store.read_text(encoding="utf-8") == "{"
        card_home.store.write_text(saved, encoding="utf-8")
        await connect_rollback.undo_refused_connects()
    finally:
        await client.close()
    assert card_home.servers() == {}


@pytest.mark.asyncio
async def test_a_second_connect_is_not_undone_by_the_first_ones_refusal(card_home: CardHome):
    # The refused row stays in the table until the new sign-in takes its place, and
    # the page polls the whole time.
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        await status_row(client, SLUG)
        added = await client.post(
            "/api/mcp/custom", json={"servers": {SLUG: card_entry(SLUG)}, "enable": True}
        )
        assert added.status == 200
        connect_rollback.begin(SLUG)
        await status_row(client, SLUG)
        assert card_home.servers() == {SLUG: card_entry(SLUG)}

        await connect(client, SLUG)
        await status_row(client, SLUG)
        assert card_home.servers() == {SLUG: card_entry(SLUG)}

        card_home.decline(SLUG)
        assert "mintFailure" not in await status_row(client, SLUG)
    finally:
        await client.close()
    assert card_home.servers() == {}


@pytest.mark.asyncio
async def test_a_connect_that_starts_while_the_stores_are_read_keeps_its_entry(
    card_home: CardHome, monkeypatch
):
    def _reads_while_a_new_connect_starts(_provider) -> bool:
        connect_rollback.begin(SLUG)
        return False

    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        monkeypatch.setattr(connect_rollback, "_holds_sign_in", _reads_while_a_new_connect_starts)
        await connect_rollback.undo_refused_connects()
    finally:
        await client.close()
    assert card_home.servers() == {SLUG: card_entry(SLUG)}
    assert SLUG in connect_rollback._created, "the new sign-in lost its own record"


@pytest.mark.asyncio
async def test_a_retry_after_a_timeout_that_is_then_declined_is_undone(card_home: CardHome):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.end(SLUG, "expired")
        await status_row(client, SLUG)
        await connect(client, SLUG)
        card_home.decline(SLUG)
        await status_row(client, SLUG)
    finally:
        await client.close()
    assert card_home.servers() == {}


@pytest.mark.asyncio
async def test_once_granted_a_later_refusal_keeps_the_entry(card_home: CardHome):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.end(SLUG, "granted")
        await status_row(client, SLUG)
        await connect(client, SLUG)
        card_home.decline(SLUG)
        await status_row(client, SLUG)
    finally:
        await client.close()
    assert card_home.servers() == {SLUG: card_entry(SLUG)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "entry", "enable"),
    [
        (SLUG, {"url": "https://mcp.example.com/mcp"}, True),
        (SLUG, {**card_entry(SLUG), "headers": {"X-Team": "docs"}}, True),
        (SLUG, card_entry(SLUG), False),
        ("my-server", card_entry(SLUG), True),
    ],
    ids=["other url", "own header", "added off", "other name"],
)
async def test_only_what_a_card_writes_is_remembered(card_home: CardHome, name, entry, enable):
    client = await card_client()
    try:
        resp = await client.post(
            "/api/mcp/custom", json={"servers": {name: entry}, "enable": enable}
        )
        assert resp.status == 200, await resp.text()
    finally:
        await client.close()
    assert connect_rollback._added == {}


@pytest.mark.asyncio
async def test_a_server_added_long_before_the_sign_in_is_the_users_own(
    card_home: CardHome, monkeypatch
):
    connect_rollback.note_added({SLUG: card_entry(SLUG)})
    entry, noted = connect_rollback._added[SLUG]
    connect_rollback._added[SLUG] = (entry, noted - connect_rollback._ADDED_WINDOW_SECS - 1)
    connect_rollback.begin(SLUG)
    assert connect_rollback._created == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [OSError("read-only file system"), {"kirocrew": "failed"}])
async def test_a_failed_removal_is_reported_and_not_repeated(
    card_home: CardHome, monkeypatch, answer
):
    from kiro_crew.dashboard.handlers import mcp

    calls: list[str] = []

    def _refuse(name: str, **_k: object) -> dict[str, str]:
        calls.append(name)
        if isinstance(answer, OSError):
            raise answer
        return answer

    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        monkeypatch.setattr(mcp, "_purge_server_config", _refuse)
        card_home.decline(SLUG)
        first = await status_row(client, SLUG)
        await status_row(client, SLUG)
    finally:
        await client.close()
    assert calls == [SLUG]
    # The card keeps its reason, so it is not shown as never set up.
    assert first["mintFailure"] == "mint_sign_in_rejected"
    assert ("connections_connect_undone", "error") in card_home.operations()


@pytest.mark.asyncio
async def test_two_polls_at_once_undo_it_once(card_home: CardHome):
    client = await card_client()
    try:
        await add_and_connect(client, SLUG)
        card_home.decline(SLUG)
        await asyncio.gather(*(status_row(client, SLUG) for _n in range(4)))
    finally:
        await client.close()
    assert card_home.operations().count(("connections_connect_undone", "ok")) == 1


# ── Disconnect, from every state ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("failed", "mint_no_url"),
        ("failed", "mint_sign_in_rejected"),
        ("expired", ""),
        ("waiting", ""),
        (None, ""),
    ],
)
async def test_disconnect_works_from_every_state(card_home: CardHome, state, reason):
    card_home.write({SLUG: card_entry(SLUG)})
    client = await card_client()
    try:
        if state is not None:
            await connect(client, SLUG)
            card_home.end(SLUG, state, reason)
        resp = await client.post("/api/connections/disconnect", json={"slug": SLUG})
        body = await resp.json()
        row = await status_row(client, SLUG)
    finally:
        await client.close()
    assert resp.status == 200 and body["ok"] is True and body["entryRemoved"] is True
    assert body["grantSurviving"] == []
    assert card_home.servers() == {}
    assert (row["status"], row["reason"]) == ("not_connected", "no_grant")
    assert "mintFailure" not in row
