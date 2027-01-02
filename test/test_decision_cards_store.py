"""Decision cards: the gateway's store of open cards.

Opens and retries, what survives a restart, records the gateway did not write, the file
size limit and each chat's share of it, expiry, withdrawal, failed writes, and the
store's directory that sandboxed code cannot reach.
"""

from __future__ import annotations

import json

import pytest
from decision_cards_helpers import KEY, _fields, _locked, _store, _tamper_with_malformed_records

from kiro_crew.dashboard import decision_cards
from kiro_crew.testing.clock import ManualClock


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 7, 121, 200])
async def test_no_count_of_open_cards_is_refused_and_a_restart_reads_them_all(tmp_path, count):
    """No cap per chat or per gateway: the file's size is the only bound on the total."""
    store = _store(tmp_path)
    for i in range(count):
        # Half in one Bot's chat, the rest one per Bot.
        name = "ada" if i % 2 == 0 else f"b{i}"
        await _locked(
            store,
            store.open_card,
            slot_key=f"member-{name}",
            owner_kind="bot",
            owner_name=name,
            session_key="s",
            fields=_fields(),
        )
    assert len(store.list_open()) == count
    assert await store.flush() is True
    after = _store(tmp_path)
    await after.warm()
    assert len(after.list_open()) == count


@pytest.mark.asyncio
async def test_a_retried_open_with_the_same_id_is_one_card(tmp_path):
    store = _store(tmp_path)
    cid = "c" * 32
    first, created = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
        card_id=cid,
    )
    again, again_created = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
        card_id=cid,
    )
    assert first is again and len(store.list_open()) == 1
    assert created is True and again_created is False
    with pytest.raises(decision_cards.CardError):
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
            card_id=cid,
        )


@pytest.mark.asyncio
async def test_unanswered_cards_survive_a_restart_and_a_sending_one_stays_sending(tmp_path):
    store = _store(tmp_path)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    sent = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
        )
    )[0]
    await _locked(store, store.reserve, sent["card_id"])
    await store.flush()
    after = _store(tmp_path)
    await after.warm()
    # The card being answered stays ``sending``: not listed, not answerable.
    assert [r["card_id"] for r in after.sending()] == [sent["card_id"]]
    assert after.get_open(sent["card_id"]) is None
    (card,) = after.list_open()
    assert card["card_id"] == rec["card_id"]
    assert card["title"] == "Which page?"
    # The list never carries the Bot's page or the session key.
    assert "body_html" not in card and "session_key" not in card


@pytest.mark.asyncio
async def test_a_record_the_gateway_did_not_write_is_dropped_on_load(tmp_path):
    store = _store(tmp_path)
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
        )
    )[0]
    await store.flush()
    path = tmp_path / "decision_cards.json"
    raw = json.loads(path.read_text())
    raw["cards"][0]["owner_name"] = "mallory"
    path.write_text(json.dumps(raw))
    after = _store(tmp_path)
    await after.warm()
    assert [c["owner_name"] for c in after.list_open()] == ["bob"]


@pytest.mark.asyncio
async def test_a_malformed_mac_or_unencodable_record_is_dropped_and_the_rest_load(tmp_path):
    store = _store(tmp_path)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    await store.flush()
    _tamper_with_malformed_records(tmp_path)
    after = _store(tmp_path)
    await after.warm()
    assert [c["card_id"] for c in after.list_open()] == [rec["card_id"]]


@pytest.mark.asyncio
async def test_an_open_that_would_outgrow_the_file_a_restart_reads_is_refused(
    tmp_path, monkeypatch
):
    """Escaped backslashes double a page's size on disk; the open that would pass the
    read limit is refused, so the gateway always reads back the file it wrote."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 64 * 1024)
    store = _store(tmp_path)
    # Set past the checks, which refuse so long a page: only its size matters here.
    fields = {**_fields(), "body_html": "<p>" + "\\" * 8000 + "</p>"}
    opened = 0
    # Each card is about 16 KB on disk, so the 64 KiB limit is met within a few opens;
    # the bound only stops the loop if the refusal never comes.
    attempts = 64
    with pytest.raises(decision_cards.CardError) as err:
        for i in range(attempts):
            await _locked(
                store,
                store.open_card,
                slot_key=f"member-b{i}",
                owner_kind="bot",
                owner_name=f"b{i}",
                session_key="s",
                fields=fields,
            )
            opened += 1
    assert err.value.code == "decision_card_limit"
    assert 0 < opened < attempts
    assert "withdraw one or shrink body_html" in err.value.message
    assert len(store.list_open()) == opened
    assert await store.flush() is True
    path = tmp_path / "decision_cards.json"
    assert path.stat().st_size <= decision_cards.STORE_FILE_MAX
    after = _store(tmp_path)
    await after.warm()
    assert len(after.list_open()) == opened


@pytest.mark.asyncio
async def test_one_chat_cannot_take_the_whole_store(tmp_path, monkeypatch):
    """One Bot's cards stop at its share; another Bot can still open, and a chat's first
    card always fits."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 256 * 1024)
    monkeypatch.setattr(decision_cards, "BOT_SHARE_MAX", 48 * 1024)
    store = _store(tmp_path)
    fields = {**_fields(), "body_html": "<pre>" + "x" * 15000 + "</pre>"}

    async def open_in(slot: str) -> None:
        await _locked(
            store,
            store.open_card,
            slot_key=slot,
            owner_kind="bot",
            owner_name=slot,
            session_key="s",
            fields=fields,
        )

    opened = 0
    with pytest.raises(decision_cards.CardError) as err:
        for _ in range(16):
            await open_in("member-ada")
            opened += 1
    assert err.value.code == "decision_card_bot_limit"
    assert 1 < opened < 16
    await open_in("member-bob")
    assert {c["slot"] for c in store.list_open()} == {"member-ada", "member-bob"}


@pytest.mark.asyncio
async def test_two_bots_with_many_small_cards_leave_room_for_a_third(tmp_path, monkeypatch):
    """The room kept for each card counts toward its Bot's share as it does toward the file."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 96 * 1024)
    monkeypatch.setattr(decision_cards, "BOT_SHARE_MAX", 24 * 1024)
    store = _store(tmp_path)

    async def open_in(slot: str) -> None:
        await _locked(
            store,
            store.open_card,
            slot_key=slot,
            owner_kind="bot",
            owner_name=slot,
            session_key="s",
            fields=_fields(),
        )

    for slot in ("member-ada", "member-bob"):
        with pytest.raises(decision_cards.CardError) as err:
            for _ in range(200):
                await open_in(slot)
        assert err.value.code == "decision_card_bot_limit"
    await open_in("member-cyd")
    assert {c["slot"] for c in store.list_open()} == {"member-ada", "member-bob", "member-cyd"}


@pytest.mark.asyncio
async def test_a_chat_that_writes_chinese_gets_the_same_share(tmp_path, monkeypatch):
    """The share is measured in the bytes the file stores, not in escaped JSON."""
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 512 * 1024)
    monkeypatch.setattr(decision_cards, "BOT_SHARE_MAX", 96 * 1024)

    async def fill(text: str) -> int:
        store = _store(tmp_path / str(len(text)))
        fields = {**_fields(), "body_html": f"<pre>{text}</pre>"}
        opened = 0
        with pytest.raises(decision_cards.CardError):
            for _ in range(32):
                await _locked(
                    store,
                    store.open_card,
                    slot_key="member-ada",
                    owner_kind="bot",
                    owner_name="ada",
                    session_key="s",
                    fields=fields,
                )
                opened += 1
        return opened

    # 15,000 UTF-8 bytes each: 15,000 Latin letters or 5,000 Chinese characters.
    assert await fill("选" * 5000) == await fill("x" * 15000)


@pytest.mark.asyncio
async def test_an_open_leaves_room_for_every_card_to_be_answered(tmp_path, monkeypatch):
    """An answer writes ``sending`` (three bytes longer than ``open``), and a dropped one
    the chat its card waits for, with no size check of their own: the open measures the
    file as if both had happened to every card."""
    probe = _store(tmp_path / "probe")
    await _locked(
        probe,
        probe.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    open_size = len(probe._serialize(decision_cards._SIZE_KEY).encode("utf-8"))
    growth = len(decision_cards.STATUS_SENDING) - len(decision_cards.STATUS_OPEN)
    growth += decision_cards._REOPEN_ROOM + decision_cards._AFTER_ROOM

    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", open_size + growth - 1)
    tight = _store(tmp_path / "tight")
    with pytest.raises(decision_cards.CardError) as err:
        await _locked(
            tight,
            tight.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    assert err.value.code == "decision_card_limit"

    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", open_size + growth)
    store = _store(tmp_path)
    rec, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    await _locked(store, store.reserve, rec["card_id"])
    # The longest chat key that is recorded takes the whole room; one byte more is not.
    longest = "k" * (decision_cards._REOPEN_ROOM - len(json.dumps({"reopen": ""})))
    await _locked(store, store.mark_dropped, rec["card_id"], rec["open_id"], longest + "k")
    assert "reopen" not in store.get(rec["card_id"])
    await _locked(store, store.mark_dropped, rec["card_id"], rec["open_id"], longest)
    assert await store.flush() is True
    assert (tmp_path / "decision_cards.json").stat().st_size <= decision_cards.STORE_FILE_MAX
    after = _store(tmp_path)
    await after.warm()
    assert after.get(rec["card_id"])["status"] == decision_cards.STATUS_SENDING
    assert after.get(rec["card_id"])["reopen"] == longest


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["open", "reserve", "finish", "withdraw", "restore", "expire"])
async def test_no_change_writes_a_file_a_restart_cannot_read(tmp_path, monkeypatch, change):
    """The writer refuses a payload over the read limit, whatever change made it: the file
    on disk stays as it was and still loads, and a strict flush reports checkpoint_failed."""
    clock = ManualClock()
    store = _store(tmp_path, clock)
    kept, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    other, _ = await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    assert await store.flush() is True
    path = tmp_path / "decision_cards.json"
    before = path.read_bytes()
    if change == "open":
        await _locked(
            store,
            store.open_card,
            slot_key="member-bob",
            owner_kind="bot",
            owner_name="bob",
            session_key="t",
            fields=_fields(),
        )
    elif change == "reserve":
        await _locked(store, store.reserve, kept["card_id"])
    elif change == "finish":
        await _locked(store, store.reserve, kept["card_id"])
        await _locked(store, store.finish, kept["card_id"])
    elif change == "withdraw":
        await _locked(store, store.withdraw, kept["card_id"], "member-ada")
    elif change == "restore":
        await _locked(
            store,
            store._put_back,
            kept["card_id"],
            await _locked(store, store.withdraw, kept["card_id"], "member-ada"),
            0,
        )
        await _locked(store, store.withdraw, other["card_id"], "member-ada")
    else:
        clock.advance(decision_cards.CARD_TTL_SECS + 1)
        assert await _locked(store, store._sweep) is True
    real_max = decision_cards.STORE_FILE_MAX
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", 16)
    with pytest.raises(decision_cards.CardError) as err:
        await store.flush(strict=True)
    assert err.value.code == "checkpoint_failed"
    assert await store.flush() is False
    assert path.read_bytes() == before
    monkeypatch.setattr(decision_cards, "STORE_FILE_MAX", real_max)
    after = _store(tmp_path, clock)
    await after.warm()
    assert set(after._cards) == {kept["card_id"], other["card_id"]}
    # The change is still pending, and lands once a write may succeed again.
    assert await store.flush() is True
    assert path.read_bytes() != before


@pytest.mark.asyncio
async def test_a_card_expires_after_its_ttl(tmp_path):
    clock = ManualClock()
    store = _store(tmp_path, clock)
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    clock.advance(decision_cards.CARD_TTL_SECS - 1)
    assert len(store.list_open()) == 1
    clock.advance(1)
    assert store.list_open() == []


@pytest.mark.asyncio
async def test_a_bot_withdraws_only_its_own_card(tmp_path):
    store = _store(tmp_path)
    rec = (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]
    assert await _locked(store, store.withdraw, rec["card_id"], "member-bob") is None
    assert await _locked(store, store.withdraw, rec["card_id"], "member-ada") is rec
    assert store.list_open() == []


@pytest.mark.asyncio
async def test_a_failed_write_is_kept_dirty_and_strict_raises(tmp_path, monkeypatch):
    store = _store(tmp_path)
    (
        await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
    )[0]

    def boom(*_a):
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(decision_cards, "_write_locked", boom)
        assert await store.flush() is False
        with pytest.raises(decision_cards.CardError) as err:
            await store.flush(strict=True)
        assert err.value.status == 503
    assert await store.flush() is True
    after = _store(tmp_path)
    await after.warm()
    assert len(after.list_open()) == 1


class TestSandboxedCodeCannotReachTheStore:
    """The store's directory is hidden from sandboxed code at the operator's request."""

    def test_the_directory_is_masked_precreated_and_unaliasable(self) -> None:
        from kiro_crew import sandbox

        leaf = decision_cards.STORE_DIR_LEAF
        assert leaf in sandbox._CREW_HIDDEN_LEAVES
        assert leaf in sandbox._CREW_PRECREATE_HIDDEN_DIR_LEAVES
        assert leaf in sandbox._CREW_NO_ALIAS_LEAVES
        assert leaf not in sandbox._CREW_READONLY_LEAVES
        assert leaf not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES

    def test_the_file_tools_refuse_it(self) -> None:
        from pathlib import Path

        from kiro_crew import security

        crew = Path.home() / ".kiro" / "crew" / decision_cards.STORE_DIR_LEAF
        assert security.is_sensitive_path(str(crew / decision_cards.STORE_FILENAME))
        assert security.is_sensitive_path(str(crew / (decision_cards.STORE_FILENAME + ".lock")))

    @pytest.mark.asyncio
    async def test_the_gateway_writes_and_reads_its_store_in_that_directory(
        self, tmp_path, monkeypatch
    ) -> None:
        import types

        monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
        state = types.SimpleNamespace()
        store = decision_cards.store_for(state)
        assert store._path == tmp_path / decision_cards.STORE_DIR_LEAF / "decision_cards.json"
        # The MAC key comes from the data home's own vault, not one beside the file.
        assert store._vault_dir == tmp_path
        store._key_source = lambda: KEY
        await store.warm()
        rec, _ = await _locked(
            store,
            store.open_card,
            slot_key="member-ada",
            owner_kind="bot",
            owner_name="ada",
            session_key="s",
            fields=_fields(),
        )
        assert await store.flush(strict=True) is True
        await _locked(store, store.reserve, rec["card_id"])
        assert await store.flush(strict=True) is True
        again = decision_cards.DecisionCardStore(store._path, key=lambda: KEY)
        await again.warm()
        assert again.get(rec["card_id"])["status"] == decision_cards.STATUS_SENDING


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["truncated", "empty", "not_a_store"])
async def test_a_store_file_it_cannot_parse_is_refused_and_left_as_it_is(tmp_path, damage):
    """Only a missing file is a new store: a damaged one is a read error, and nothing
    the gateway does next replaces the records it may still hold."""
    store = _store(tmp_path)
    await _locked(
        store,
        store.open_card,
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="s",
        fields=_fields(),
    )
    await store.flush()
    path = tmp_path / "decision_cards.json"
    whole = path.read_text()
    damaged = {"truncated": whole[:-2], "empty": "", "not_a_store": '{"cards": {}}'}[damage]
    path.write_text(damaged)
    after = _store(tmp_path)
    for _ in range(2):
        with pytest.raises(decision_cards.CardError) as err:
            await after.warm()
        assert err.value.code == "store_unavailable"
    assert path.read_text() == damaged
