"""A gateway from before the change log reads and writes only ``decision_cards.json``.

A planned stop leaves every change in that file, and a log the older gateway's file does not
go with is kept aside, never applied over it.
"""

from __future__ import annotations

import json
import logging
import threading

import pytest
from decision_cards_helpers import KEY, _fields, _filed_cards, _store

from kiro_crew import atomic_write, pre_exec_stops
from kiro_crew.dashboard import decision_cards, decision_cards_log, signed_json_store
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


async def _add(store, title):
    rec, _ = await store.open_saved(
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(title=title),
    )
    return rec


async def _used(tmp_path):
    """A store with a card answered, a card withdrawn and two open, most of it in the log."""
    store = _store(tmp_path)
    cards = [await _add(store, f"Page {n}?") for n in range(4)]
    assert await store.reserve_saved(cards[1]["card_id"])
    assert await store.withdraw_saved(cards[2]["card_id"], "member-ada")
    return store, cards


def _only_the_file(tmp_path):
    """The cards an older gateway reads: the signed records of the file, with no log."""
    raw = json.loads((tmp_path / "decision_cards.json").read_text(encoding="utf-8"))
    return {r["card_id"]: r for r in (signed_json_store.verified(KEY, c) for c in raw["cards"])}


def _older_gateway_writes(tmp_path, cards):
    """The file as a gateway from before the log writes it: whole, and with no ``id``."""
    signed = [{**c, "mac": signed_json_store.record_mac(KEY, c)} for c in cards]
    text = json.dumps({"version": 1, "cards": signed}, ensure_ascii=False)
    (tmp_path / "decision_cards.json").write_text(text, encoding="utf-8")


def _kept(tmp_path):
    return list(tmp_path.glob("decision_cards.log.unused-*"))


@pytest.fixture
def stops(monkeypatch):
    monkeypatch.setattr(pre_exec_stops, "_stops", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [False, True])
async def test_a_planned_stop_puts_the_log_into_the_file(tmp_path, stops, damaged):
    store, _cards = await _used(tmp_path)
    log = tmp_path / "decision_cards.log"
    assert _only_the_file(tmp_path) != store._cards
    if damaged:
        with log.open("ab") as fh:
            fh.write(b'{"file": "torn')
    # A gateway that has not read its cards yet still finds the log of the run before.
    again = _store(tmp_path)
    decision_cards_log.fold_at_exit(again)
    await pre_exec_stops.run_pre_exec_stops(occasion="exit")
    assert not log.exists()
    assert _only_the_file(tmp_path) == store._cards
    # What still changes while the process ends goes into the file as well.
    late = await _add(again, "Late?")
    assert late["card_id"] in _only_the_file(tmp_path) and not log.exists()


@pytest.mark.asyncio
async def test_a_stop_with_no_log_writes_nothing(tmp_path, stops, monkeypatch):
    store = _store(tmp_path)
    await _add(store, "Page?")
    before = (tmp_path / "decision_cards.json").read_bytes()
    decision_cards_log.fold_at_exit(store)
    await pre_exec_stops.run_pre_exec_stops(occasion="exit")
    assert (tmp_path / "decision_cards.json").read_bytes() == before


@pytest.mark.asyncio
async def test_a_stop_whose_write_fails_keeps_the_log(tmp_path, stops, monkeypatch, caplog):
    store, _cards = await _used(tmp_path)
    held = {
        p.name: p.read_bytes() for p in tmp_path.glob("decision_cards.*") if p.suffix != ".lock"
    }

    def full(_path, _payload):
        raise OSError("disk full")

    monkeypatch.setattr(signed_json_store, "write_locked", full)
    decision_cards_log.fold_at_exit(store)
    with caplog.at_level(logging.WARNING):
        await pre_exec_stops.run_pre_exec_stops(occasion="exit")
    assert "could not be put into decision_cards.json" in caplog.text
    assert {name: (tmp_path / name).read_bytes() for name in held} == held
    assert _filed_cards(tmp_path / "decision_cards.json") == store._cards


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_longer_than_its_limit(tmp_path, stops, monkeypatch, caplog):
    store, _cards = await _used(tmp_path)
    writing, go, real = threading.Event(), threading.Event(), decision_cards._write_locked

    def slow(path, payload):
        writing.set()
        assert go.wait(FALLBACK_TIMEOUT_SECS), "the test never let the write go on"
        real(path, payload)

    monkeypatch.setattr(decision_cards, "_write_locked", slow)
    # No time at all: the write cannot end before ``go``, so the limit is always what ends the wait.
    monkeypatch.setattr(decision_cards_log, "FOLD_SECS", 0)
    decision_cards_log.fold_at_exit(store)
    try:
        with caplog.at_level(logging.WARNING):
            await pre_exec_stops.run_pre_exec_stops(occasion="exit")
        assert "stopping anyway" in caplog.text
        assert _filed_cards(tmp_path / "decision_cards.json") == store._cards
        # The write goes on with the store's lock held, so nothing newer is overtaken by it.
        await async_wait_until(writing.is_set, describe=lambda: "the write never began")
        assert store._write_lock.locked()
    finally:
        go.set()
    async with store._write_lock:
        assert _only_the_file(tmp_path) == store._cards


@pytest.mark.asyncio
@pytest.mark.parametrize("file_gone", [False, True])
async def test_a_file_an_older_gateway_wrote_wins_over_the_log(tmp_path, caplog, file_gone):
    _new, cards = await _used(tmp_path)
    log = tmp_path / "decision_cards.log"
    changes = log.read_bytes()
    if file_gone:
        (tmp_path / "decision_cards.json").unlink()
    else:
        _older_gateway_writes(tmp_path, [cards[3]])
    after = _store(tmp_path)
    with caplog.at_level(logging.WARNING):
        await after.warm()
    assert list(after._cards) == ([] if file_gone else [cards[3]["card_id"]])
    assert [p.read_bytes() for p in _kept(tmp_path)] == [changes] and not log.exists()
    assert str(_kept(tmp_path)[0]) in caplog.text
    # The next change starts a file and a log of its own; the kept one stays.
    await _add(after, "New one?")
    await _add(after, "New two?")
    assert _filed_cards(tmp_path / "decision_cards.json") == after._cards
    assert [p.read_bytes() for p in _kept(tmp_path)] == [changes]


@pytest.mark.asyncio
async def test_a_log_that_cannot_be_set_aside_is_not_written_over(tmp_path, monkeypatch):
    _new, cards = await _used(tmp_path)
    changes = (tmp_path / "decision_cards.log").read_bytes()
    _older_gateway_writes(tmp_path, [cards[3]])
    after = _store(tmp_path)

    def refused(_src, _dst):
        raise PermissionError("no rename")

    with monkeypatch.context() as broken:
        broken.setattr(atomic_write, "rename_with_retry", refused)
        with pytest.raises(decision_cards.CardError):
            await after.warm()
    assert (tmp_path / "decision_cards.log").read_bytes() == changes
    await after.warm()
    assert list(after._cards) == [cards[3]["card_id"]] and len(_kept(tmp_path)) == 1


@pytest.mark.asyncio
async def test_an_older_gateway_that_changed_nothing_leaves_the_log_in_use(tmp_path):
    store, _cards = await _used(tmp_path)
    after = _store(tmp_path)
    await after.warm()
    assert after._cards == store._cards and not _kept(tmp_path)
