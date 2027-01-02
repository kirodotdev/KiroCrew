"""A step on a decision card costs its own size, not every card's and not the chat's.

The store appends each change to a log beside its file, and a look for an answer stops at
the row that was newest when the owner pressed.
"""

from __future__ import annotations

import base64
import json
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from decision_cards_helpers import (  # noqa: F401 - ``env``, ``bot_session`` are fixtures
    KEY,
    _answer,
    _bot,
    _fields,
    _filed_cards,
    _locked,
    _open,
    _store,
    bot_session,
    env,
)

from kiro_crew.dashboard import decision_cards, decision_cards_delivery, decision_cards_log
from kiro_crew.dashboard.chat_utils_slots import slot_history_key

#: Long in bytes and low on the card: a tall page is refused.
PAGE = '<svg role="img" aria-label="' + "Checked on Monday. " * 1500 + '"></svg>'


async def _add(store, n, page=PAGE, **over):
    rec, _ = await store.open_saved(
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(title=f"Page {n}?", body_html=page),
        **over,
    )
    return rec


def _writes():
    """Every write of the store while the block runs: ``(file name, bytes)``."""
    sizes: list[tuple[str, int]] = []
    real = decision_cards._write_locked

    def counted(path, payload):
        sizes.append((path.suffix, len(payload.encode("utf-8"))))
        return real(path, payload)

    return patch.object(decision_cards, "_write_locked", counted), sizes


def _same(tmp_path, store):
    """A restart reads back exactly the cards in memory, pages included, in their order."""
    filed = _filed_cards(tmp_path / "decision_cards.json")
    assert list(filed.items()) == list(store._cards.items())
    assert store._shown_cards == store._cards


@pytest.mark.asyncio
async def test_a_change_writes_its_own_card_and_a_page_only_once(tmp_path):
    store = _store(tmp_path)
    cards = [await _add(store, n) for n in range(12)]
    patched, sizes = _writes()
    with patched:
        await _add(store, 12)
        assert await store.reserve_saved(cards[3]["card_id"], after="m-1")
        assert await store.withdraw_saved(cards[5]["card_id"], "member-ada")
    assert [kind for kind, _ in sizes] == [".log"] * 3
    opened, reserved, withdrawn = (size for _, size in sizes)
    assert opened < len(PAGE) + 2000
    assert reserved < 2000 and withdrawn < 500
    _same(tmp_path, store)
    after = _store(tmp_path)
    await after.warm()
    assert after.get(cards[3]["card_id"])["body_html"] == PAGE
    assert after.get(cards[3]["card_id"])["status"] == decision_cards.STATUS_SENDING


@pytest.mark.asyncio
async def test_an_answer_to_a_drawn_card_costs_its_words_with_a_large_file(tmp_path):
    """Twenty megabytes of open cards, and one with a page, a backdrop and four pictures: its
    answer writes about a kilobyte, and a restart in between has every picture."""
    store = _store(tmp_path)
    filler = _fields(body_html=PAGE)
    for n in range(160):
        await _locked(
            store,
            store.open_card,
            slot_key=f"member-{n // 40}",
            owner_kind="bot",
            owner_name="bo",
            session_key="s",
            fields={**filler, "body_html": f"<pre>{n}{'x' * 125_000}</pre>"},
        )
    assert await store.flush()
    assert (tmp_path / "decision_cards.json").stat().st_size > 19_000_000
    picture = "data:image/png;base64," + base64.b64encode(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR\x00\x00\x00\x04\x00\x00\x00\x03" + b"\x00" * 33_000
    ).decode("ascii")
    fields = _fields(
        title="今晚的部署挪到 02:00？",
        big=None,
        look={
            "surface": "#121417",
            "ink": "#f4efe2",
            "muted": "#b3ac9b",
            "accent": "#f6c343",
            "art": "<svg>" + "<path d='M0 0h9'/>" * 500 + "</svg>",
        },
        body_html="<style>p{margin:0}</style>"
        + "<p><b></b></p>" * 1000
        + "<svg><text>1</text></svg>",
        answers=[{"id": c, "label": f"选 {c}", "picture": picture} for c in "abcd"],
    )
    rec, _ = await store.open_saved(
        slot_key="member-ada", owner_kind="bot", owner_name="ada", session_key="s", fields=fields
    )
    patched, sizes = _writes()
    with patched:
        assert await store.reserve_saved(rec["card_id"], after="m-1")
        again = _store(tmp_path)
        await again.warm()
        await _locked(store, store.finish, rec["card_id"])
        assert await store.flush()
    assert [kind for kind, _ in sizes] == [".log"] * 2
    assert sum(size for _, size in sizes) < 1200
    held = again.get(rec["card_id"])
    assert held["status"] == decision_cards.STATUS_SENDING
    assert held["media"] == fields["media"] and held["body_html"] == fields["body_html"]
    _same(tmp_path, store)


@pytest.mark.asyncio
async def test_the_file_is_written_whole_once_the_log_has_outgrown_it(tmp_path, monkeypatch):
    monkeypatch.setattr(decision_cards_log, "LOG_MIN_BYTES", 4096)
    store = _store(tmp_path)
    rec = await _add(store, 0)
    patched, sizes = _writes()
    with patched:
        for _ in range(200):
            assert await store.reserve_saved(rec["card_id"])
            await _locked(store, store.release, rec["card_id"])
            assert await store.flush()
    whole = [n for n, (kind, _) in enumerate(sizes) if kind == ".json"]
    assert whole
    # Whole only after about as many bytes of changes as the file has.
    changes = sum(size for kind, size in sizes if kind == ".log")
    assert sum(size for kind, size in sizes if kind == ".json") <= changes + 2 * len(PAGE)
    assert (tmp_path / "decision_cards.log").stat().st_size <= 2 * len(PAGE)
    _same(tmp_path, store)


@pytest.mark.asyncio
async def test_a_restart_goes_on_with_the_log_it_finds(tmp_path):
    store = _store(tmp_path)
    first = await _add(store, 0)
    second = await _add(store, 1)
    again = _store(tmp_path)
    await again.warm()
    patched, sizes = _writes()
    with patched:
        assert await again.reserve_saved(second["card_id"])
        assert await again.withdraw_saved(first["card_id"], "member-ada")
        await _add(again, 2, card_id=first["card_id"])
    assert {kind for kind, _ in sizes} == {".log"}
    _same(tmp_path, again)


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["torn", "forged", "another file's", "repeated"])
async def test_a_log_line_that_is_not_the_stores_is_left_out_and_the_next_write_is_whole(
    tmp_path, damage
):
    store = _store(tmp_path)
    await _add(store, 0)
    kept = await _add(store, 1)
    log = tmp_path / "decision_cards.log"
    line = log.read_bytes()
    named = json.loads(line)
    other = decision_cards_log.lines(KEY, "f" * 32, 9, [{"gone": kept["card_id"]}]).encode()
    log.write_bytes(
        {
            "torn": line + line[: len(line) // 2],
            "forged": line
            + json.dumps({**named, "n": 2, "gone": "x", "card": None}).encode()
            + b"\n",
            "another file's": line + other,
            "repeated": line + line,
        }[damage]
    )
    after = _store(tmp_path)
    await after.warm()
    assert after._cards == store._cards
    patched, sizes = _writes()
    with patched:
        await _add(after, 2)
    # A line of an older file is no damage: this file's own lines are whole.
    assert [kind for kind, _ in sizes] == [".log" if damage == "another file's" else ".json"]
    _same(tmp_path, after)


@pytest.mark.asyncio
async def test_a_failed_append_leaves_no_trace_and_the_next_write_is_whole(tmp_path, monkeypatch):
    store = _store(tmp_path)
    await _add(store, 0)
    kept = await _add(store, 1)
    log = tmp_path / "decision_cards.log"
    before = log.read_bytes()

    def full(_fd):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(decision_cards_log.os, "fsync", full)
        with pytest.raises(decision_cards.CardError):
            await store.withdraw_saved(kept["card_id"], "member-ada")
    assert log.read_bytes() == before
    _same(tmp_path, store)
    patched, sizes = _writes()
    with patched:
        await _add(store, 2)
    assert [kind for kind, _ in sizes] == [".json"] and not log.exists()
    _same(tmp_path, store)


@pytest.mark.asyncio
async def test_a_press_reads_none_of_the_chat_and_its_settle_only_the_rows_since(
    env, tmp_path, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    slot.append("user", "Ship it when it is green.")
    assert state.flush_slot_now(slot)
    rec = dict(await _open(state, slot))
    log = state.conversation_log
    reads: list[str] = []
    monkeypatch.setattr(
        type(log), "read_newest_first", lambda *a, **k: reads.append("whole") or None
    )
    looks: list[int] = []
    real = decision_cards_delivery._last_rows

    def looked(path):
        rows = real(path)
        looks.append(len(rows))
        return rows

    monkeypatch.setattr(decision_cards_delivery, "_last_rows", looked)
    async with TestClient(TestServer(app)) as http:
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec))).status == 200
    assert reads == [] and looks == []
    assert await decision_cards.settle_sending(state) is False
    assert reads == [] and len(looks) == 1


@pytest.mark.asyncio
async def test_the_first_press_after_a_restart_looks_back_only_to_the_open(
    env, bot_session, tmp_path, monkeypatch  # noqa: F811
):
    state, slot, _, _, _, app = env
    app.middlewares.append(bot_session)
    slot.append("user", "Ship it when it is green.")
    assert state.flush_slot_now(slot)
    card = {
        "kind": "choose",
        "title": "Which page?",
        "answers": [
            {"id": "a", "label": "Go with A"},
            {"id": "b", "label": "Go with B"},
        ],
        "big": {"name": "Pages a day", "now": "10", "to": "12"},
    }
    whole: list[str] = []
    async with TestClient(TestServer(app)) as http:
        opened = await http.post("/api/agent-decision/open", json=card, headers=_bot())
        assert opened.status == 200, await opened.text()
        card_id = (await opened.json())["card_id"]
        state._decision_card_store = store = _store(tmp_path)
        await store.warm()
        rec = dict(store.get(card_id))
        assert rec["after"] == slot.messages[-1]["meta"]["mid"]
        monkeypatch.setattr(
            type(state.conversation_log),
            "read_newest_first",
            lambda *a, **k: whole.append("whole") or None,
        )
        assert (await http.post("/api/chat?ws=1", json=_answer(slot, rec, "a"))).status == 200
    assert whole == []


@pytest.mark.asyncio
async def test_the_look_stops_at_the_row_before_the_press_and_goes_on_when_it_is_gone(
    env,  # noqa: F811
):
    state, slot, *_ = env
    slot.append("user", "one", meta={"mid": "m-old"})
    slot.append("user", "Go", meta={decision_cards.CARD_ID_META_KEY: "c" * 32, "mid": "m-ans"})
    slot.append("user", "two", meta={"mid": "m-new"})
    assert state.flush_slot_now(slot)

    def found(after):
        return decision_cards_delivery._answer_on_disk(
            state.conversation_log, slot_history_key(slot), "c" * 32, 0.0, after=after
        )

    assert found("m-old") is True
    assert found("m-new") is False
    # An edit took the row away: the whole chat is looked through, as before.
    assert found("m-gone") is True and found("") is True
