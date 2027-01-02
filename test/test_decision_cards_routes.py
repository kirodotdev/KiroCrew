"""Decision cards: the Bot's routes and the owner's reads.

A Bot opens, reads back and withdraws its own cards from its attested thread; failed
writes and the file limit on those routes; the owner-only reads; how the gateway binds the
routes; and that none of them skips authentication.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env`` and ``bot_session`` are fixtures
    OPEN,
    _answer,
    _bot,
    _locked,
    _open,
    bot_session,
    env,
)

from kiro_crew.dashboard import decision_card_picture, decision_cards
from kiro_crew.dashboard.handlers import command_pictures
from kiro_crew.dashboard.handlers import decision_cards as routes
from kiro_crew.dashboard_page_image import PageImage
from kiro_crew.testing.wait import await_until


@pytest.mark.asyncio
async def test_a_bot_opens_reads_back_and_withdraws_its_own_card(env, bot_session):  # noqa: F811
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert opened.status == 200
        card_id = (await opened.json())["card_id"]
        assert frames[-1][1]["cards"][0]["card_id"] == card_id
        listed = await (await client.get("/api/decision-cards")).json()
        (card,) = listed["cards"]
        assert (
            card["owner_kind"] == "bot"
            and card["owner_name"] == "ada"
            and card["slot"] == slot.key
            and card["has_body"] is True
        )
        frame = await client.get(f"/api/decision-cards/{card_id}/frame?open={card['open_id']}")
        page = await frame.json()
        assert page == {"html": "<p>green</p>"}
        # Another Bot cannot take it back.
        other = await client.post(
            f"/api/agent-decision/{card_id}/withdraw", headers=_bot("dashboard:member-bob")
        )
        assert (await other.json())["withdrawn"] is False
        mine = await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        assert (await mine.json())["withdrawn"] is True
        assert (await (await client.get("/api/decision-cards")).json())["cards"] == []


@pytest.mark.asyncio
async def test_the_read_and_the_frame_name_their_list_with_one_rising_version(
    env, bot_session  # noqa: F811
):
    _, _, _, _, frames, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        before = await (await client.get("/api/decision-cards")).json()
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        card_id = (await opened.json())["card_id"]
        after_open = await (await client.get("/api/decision-cards")).json()
        assert {k: frames[-1][1][k] for k in ("epoch", "seq")} == {
            k: after_open[k] for k in ("epoch", "seq")
        }
        await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        after_withdraw = await (await client.get("/api/decision-cards")).json()
    assert before["epoch"] == after_open["epoch"] == after_withdraw["epoch"]
    assert before["seq"] < after_open["seq"] < after_withdraw["seq"]
    assert frames[-1][1]["seq"] == after_withdraw["seq"]


@pytest.mark.asyncio
async def test_an_open_from_anything_but_a_bots_attested_thread_is_refused(
    env, bot_session  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        no_internal = await client.post(
            "/api/agent-decision/open", json=OPEN, headers={"X-Session-Key": "dashboard:member-ada"}
        )
        assert no_internal.status == 403
        unattested = await client.post(
            "/api/agent-decision/open", json=OPEN, headers=_bot("slack:123")
        )
        assert unattested.status == 403
        plain = state.get_or_create_slot("chat-1")
        not_a_bot = await client.post(
            "/api/agent-decision/open", json=OPEN, headers=_bot(f"dashboard:{plain.key}")
        )
        assert not_a_bot.status == 403
        assert (await not_a_bot.json())["code"] == "not_a_bot_thread"
    assert decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_an_open_that_cannot_be_saved_is_refused_and_not_listed(
    env, bot_session, monkeypatch  # noqa: F811
):
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)

    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(decision_cards, "_write_locked", boom)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert resp.status == 503
        assert (await resp.json())["code"] == "checkpoint_failed"
    assert decision_cards.open_cards(state) == []
    assert frames == []


@pytest.mark.asyncio
async def test_an_open_is_not_readable_until_it_is_saved(
    env, bot_session, monkeypatch  # noqa: F811
):
    state, slot, _, turns, frames, app = env
    app.middlewares.append(bot_session)
    cid = "e" * 32
    store = decision_cards.store_for(state)
    real_flush = store.flush
    started, finish = asyncio.Event(), asyncio.Event()

    async def held_flush(*, strict=False):
        # The open's write is held here; no read path flushes.
        started.set()
        await finish.wait()
        return await real_flush(strict=strict)

    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr(decision_cards, "_write_locked", boom)
    monkeypatch.setattr(store, "flush", held_flush)
    async with TestClient(TestServer(app)) as client:
        opening = asyncio.ensure_future(
            client.post("/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot())
        )
        try:
            await await_until(started)
            # Bounded: an answer that reserved the held card would wait on its write.
            listed = await await_until(asyncio.ensure_future(client.get("/api/decision-cards")))
            listed = await listed.json()
            frame = await await_until(
                asyncio.ensure_future(client.get(f"/api/decision-cards/{cid}/frame"))
            )
            answer = await await_until(
                asyncio.ensure_future(
                    client.post(
                        "/api/chat?ws=1", json=_answer(slot, {"card_id": cid}, answer_id="yes")
                    )
                )
            )
        finally:
            finish.set()
        resp = await await_until(opening)
        assert resp.status == 503
    assert listed["cards"] == [] and frame.status == 404 and answer.status == 404
    assert turns == [] and frames == [] and decision_cards.open_cards(state) == []


@pytest.mark.asyncio
async def test_no_open_takes_the_room_of_a_withdrawal_still_being_written(
    env, bot_session, monkeypatch  # noqa: F811
):
    """A failed withdrawal puts its card back, so its write holds the lock an open takes."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    store = decision_cards.store_for(state)
    held: list[bool] = []
    real_write = decision_cards._write_locked

    def write(path, payload):
        held.append(store.open_lock.locked())
        real_write(path, payload)

    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        card_id = (await opened.json())["card_id"]
        monkeypatch.setattr(decision_cards, "_write_locked", write)
        resp = await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        assert resp.status == 200
    assert held and held[0] is True


@pytest.mark.asyncio
async def test_a_withdrawal_that_cannot_be_saved_tells_the_tabs_the_card_is_back(
    env, bot_session, monkeypatch  # noqa: F811
):
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)

    def boom(*_a):
        raise OSError("disk full")

    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        card_id = (await opened.json())["card_id"]
        monkeypatch.setattr(decision_cards, "_write_locked", boom)
        sent = len(frames)
        resp = await client.post(f"/api/agent-decision/{card_id}/withdraw", headers=_bot())
        assert resp.status == 503
    # A tab that listed the cards during the failed write saw it gone: it is told again.
    assert len(frames) == sent + 1
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == [card_id]


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1, 2])
async def test_a_withdrawal_that_cannot_be_saved_puts_the_card_back_in_its_place(
    env, bot_session, monkeypatch, which  # noqa: F811
):
    """The list stays oldest first: the card goes back where it stood, not to the end."""
    state, slot, _, _, frames, app = env
    app.middlewares.append(bot_session)
    ids = [c * 32 for c in "abc"]

    def boom(*_a):
        raise OSError("disk full")

    async with TestClient(TestServer(app)) as client:
        for cid in ids:
            opened = await client.post(
                "/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot()
            )
            assert opened.status == 200
        monkeypatch.setattr(decision_cards, "_write_locked", boom)
        resp = await client.post(f"/api/agent-decision/{ids[which]}/withdraw", headers=_bot())
        assert resp.status == 503
    assert [c["card_id"] for c in frames[-1][1]["cards"]] == ids
    assert list(decision_cards.store_for(state)._cards) == ids


@pytest.mark.asyncio
async def test_a_retried_open_of_a_card_already_in_the_file_succeeds_when_its_write_fails(
    env, bot_session, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    cid = "d" * 32
    async with TestClient(TestServer(app)) as client:
        first = await client.post(
            "/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot()
        )
        assert first.status == 200

        def boom(*_a):
            raise OSError("disk full")

        monkeypatch.setattr(decision_cards, "_write_locked", boom)
        await _locked(
            decision_cards.store_for(state), decision_cards.store_for(state)._change, "e" * 32
        )
        retry = await client.post(
            "/api/agent-decision/open", json={**OPEN, "card_id": cid}, headers=_bot()
        )
        # The card is in the file: the retry is told it is open, though this write failed.
        assert retry.status == 200
        assert (await retry.json())["card_id"] == cid
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == [cid]


@pytest.mark.asyncio
async def test_a_seventh_card_from_one_bot_opens_on_the_route(env, bot_session):  # noqa: F811
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    async with TestClient(TestServer(app)) as client:
        for _ in range(7):
            assert (
                await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
            ).status == 200
        bob = await client.post(
            "/api/agent-decision/open", json=OPEN, headers=_bot("dashboard:member-bob")
        )
        assert bob.status == 200
    assert len(decision_cards.open_cards(state)) == 8


@pytest.mark.asyncio
async def test_an_open_past_the_file_limit_tells_the_bot_how_to_act(
    env, bot_session, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 4 * 1024)
    # Large on disk and low on the card: a long page of code is refused for its height.
    monkeypatch.setattr(decision_card_picture, "take", lambda *_a: (PageImage(reason="none"), {}))
    page = {**OPEN, "body_html": f'<svg role="img" aria-label="{"x" * 1500}"></svg>'}
    page.pop("big", None)
    async with TestClient(TestServer(app)) as client:
        codes = []
        for _ in range(8):
            resp = await client.post("/api/agent-decision/open", json=page, headers=_bot())
            codes.append(resp.status)
            if resp.status != 200:
                body = await resp.json()
                break
    assert codes[0] == 200 and codes[-1] == 409
    assert body["code"] == "decision_card_limit"
    assert "withdraw one or shrink body_html" in body["error"]
    assert len(decision_cards.open_cards(state)) == codes.count(200)


@pytest.mark.asyncio
async def test_the_reads_are_the_owners_dashboard_only(env):  # noqa: F811
    state, slot, _, _, _, app = env
    rec = await _open(state, slot, body_html="<p>x</p>")
    async with TestClient(TestServer(app)) as client:
        for path in ("/api/decision-cards", f"/api/decision-cards/{rec['card_id']}/frame"):
            stranger = await client.get(path, headers={"X-Test-User": "someone-else"})
            assert stranger.status == 403
            app_token = await client.get(path, headers={"X-Test-App": "some-app"})
            assert app_token.status == 403
            assert (await app_token.json())["code"] == "app_token_forbidden"


def test_gateway_boot_binds_the_routes_without_importing_their_handlers():
    """The gateway's own route table binds them through ``_deferred``: the handler module
    loads on the first request, never on the boot path."""
    from kiro_crew.dashboard import server

    app = web.Application()
    server._register_mcp_routes(app)
    ours = {
        r.resource.canonical: r.handler
        for r in app.router.routes()
        if r.resource is not None
        and r.resource.canonical.startswith(
            ("/api/decision-cards", "/api/agent-decision", "/api/command-cards")
        )
    }
    assert set(ours) == {
        "/api/decision-cards",
        "/api/decision-cards/recent",
        "/api/decision-cards/{card_id}/frame",
        "/api/decision-cards/{card_id}/picture/{name}",
        "/api/agent-decision/open",
        "/api/agent-decision/{card_id}/withdraw",
        "/api/agent-decision/list",
        "/api/agent-decision/command-picture",
        "/api/command-cards/{slot}/face",
    }
    for handler in ours.values():
        # The deferred binder's closure, named after the handler it imports on first use.
        home = command_pictures if hasattr(command_pictures, handler.__name__) else routes
        assert handler is not getattr(home, handler.__name__)
        assert handler.__module__ != home.__name__


def test_the_machine_routes_are_strict_and_the_reads_are_not():
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS

    assert "/api/agent-decision" in _STRICT_INTERNAL_API_PATHS
    assert not any(p.startswith("/api/decision-cards") for p in _STRICT_INTERNAL_API_PATHS)


@pytest.mark.parametrize(
    "path",
    [
        "/api/decision-cards",
        "/api/decision-cards/recent",
        "/api/decision-cards/" + "0" * 32 + "/frame",
        "/api/agent-decision/open",
        "/api/agent-decision/" + "0" * 32 + "/withdraw",
    ],
)
def test_no_route_here_skips_authentication(path):
    """None of them is on the auth middleware's bypass lists, so an anonymous caller gets 401."""
    from kiro_crew.dashboard import token_auth_paths as paths

    assert not any(path.startswith(p) for p in paths._BYPASS_PREFIXES)
    assert path not in paths._BYPASS_EXACT
    assert path not in paths._BYPASS_EXACT_METHODS


@pytest.mark.asyncio
async def test_an_open_checks_its_page_off_the_event_loop(
    env, bot_session, monkeypatch  # noqa: F811
):
    """A page at the size cap takes about half a second to check; the gateway keeps serving."""
    import threading

    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    real, threads = decision_cards.validate_open, []

    def spy(body, files):
        threads.append(threading.get_ident())
        return real(body, files)

    monkeypatch.setattr(decision_cards, "validate_open", spy)
    loop_thread = threading.get_ident()
    async with TestClient(TestServer(app)) as client:
        opened = await client.post("/api/agent-decision/open", json=OPEN, headers=_bot())
        assert opened.status == 200
    assert threads and loop_thread not in threads


@pytest.mark.asyncio
async def test_two_opens_of_one_card_at_once_make_one_card(env, bot_session):  # noqa: F811
    """The check runs off the loop; the open itself is still decided once, under the lock."""
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    body = {**OPEN, "card_id": "c" * 32}
    async with TestClient(TestServer(app)) as client:
        first, second = await asyncio.gather(
            client.post("/api/agent-decision/open", json=body, headers=_bot()),
            client.post("/api/agent-decision/open", json=body, headers=_bot()),
        )
        assert (first.status, second.status) == (200, 200)
        assert (await first.json())["card_id"] == (await second.json())["card_id"] == "c" * 32
    assert [c["card_id"] for c in decision_cards.open_cards(state)] == ["c" * 32]
