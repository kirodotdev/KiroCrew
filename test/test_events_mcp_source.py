"""The MCP source of the Event service: rows, cursor, repeats, limits, rights and health.

The holders are doubles here; ``test_mcp_event_holder.py`` runs the real one against a
real gatewayd. A real ``events.db`` holds the rows.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

import pytest

from kiro_crew.events.api import Refused
from kiro_crew.events.local import LocalEvents
from kiro_crew.events.mcp_source import (
    ID_PREFIX,
    McpSource,
    occurrence_of,
)
from kiro_crew.mcp_gateway.event_holder import (
    AGAIN,
    ENDING,
    REFUSED,
    STOP,
    STORED,
    TEMPORARY,
    NotAttached,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

SESSION = "dashboard:s1"
ADDRESS = "inbox:chat"
SCHEMA = {
    "type": "object",
    "properties": {"topic": {"type": "string"}},
    "required": ["topic"],
    "additionalProperties": False,
}
LISTED = [{"name": "thing.happened", "delivery": ["poll"], "inputSchema": SCHEMA}]
DAY = 1_798_243_200.0  # 2026-12-26T00:00:00Z


class _Inbox:
    """The chat's inbox: one delivery per event id, as the real one keeps it."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.down = False
        #: Store the event, then lose the answer (the gateway died after the send).
        self.lose_answer = False

    def send(self, *, address: str, event: dict) -> dict:
        if self.down:
            raise ConnectionError("the inbox is down")
        if all(e["id"] != event["id"] for e in self.events):
            self.events.append(event)
        if self.lose_answer:
            raise ConnectionError("the answer was lost")
        return {"delivery_id": event["id"]}


async def _halt(secs: float) -> None:
    """A sender's wait ends the sender here: the test runs it again when it wants."""
    raise asyncio.CancelledError


async def _sent(source: McpSource) -> None:
    """Wait for every running sender of *source* to empty its outbox or stop."""
    await asyncio.wait_for(
        asyncio.gather(*list(source._senders.values()), return_exceptions=True),
        FALLBACK_TIMEOUT_SECS,
    )


class _Holder:
    def __init__(self, listed: list[dict[str, Any]], *, fail: str = "", first: bool = True) -> None:
        self.listed = listed
        self.whole = True
        self.fail = fail
        self.first = first
        self.polls: dict[str, tuple[str, dict[str, Any], Optional[str]]] = {}

    @property
    def rows(self) -> list[str]:
        return list(self.polls)

    async def wait_live(self, timeout: float) -> None:
        if self.fail:
            raise RuntimeError(self.fail)

    async def list_events(
        self, *, find: Any = None, before_page: Any = None
    ) -> tuple[list[dict[str, Any]], bool]:
        return self.listed, self.whole

    def add(self, row_id: str, name: str, arguments: dict[str, Any], cursor: Optional[str]):
        self.polls[row_id] = (name, arguments, cursor)
        first = asyncio.Event()
        if self.first:
            first.set()
        return first


class _Holders:
    def __init__(self, servers: dict[str, _Holder]) -> None:
        self.servers = servers
        self.held: dict[str, int] = {}
        self.kept: set[tuple[str, str]] = set()
        self.ensured: list[str] = []

    async def ensure(
        self,
        session_key: str,
        server: str,
        *,
        fresh: bool = False,
        hold: bool = False,
        check: Any = None,
    ) -> _Holder:
        self.ensured.append(server)
        if session_key != SESSION or server not in self.servers:
            raise NotAttached(f"{server!r} is not attached")
        if hold:
            self.held[server] = self.held.get(server, 0) + 1
        return self.servers[server]

    async def release(
        self, session_key: str, server: str, *, held: bool = False, check: Any = None
    ) -> None:
        if held:
            self.held[server] -= 1

    def remove(self, row_id: str) -> None:
        for holder in self.servers.values():
            holder.polls.pop(row_id, None)

    async def keep(self, session_key: str, server: str) -> None:
        self.kept.add((session_key, server))

    async def reconcile(self, live: set[tuple[str, str]]) -> None:
        self.kept &= live


def _source(tmp_path: Path, inbox: _Inbox, holders: _Holders, **kwargs: Any) -> McpSource:
    wall = kwargs.pop("wall", [DAY + 3600])
    source = McpSource(LocalEvents(tmp_path / "events.db", inbox), now=lambda: wall[0], **kwargs)
    source.bind(holders)
    return source


def _page(*ids: str) -> list[dict[str, Any]]:
    return [{"name": "thing.happened", "eventId": i, "data": {"n": i}} for i in ids]


async def _subscribe(source: McpSource, server: str = "fake", text: str = "Check it.") -> str:
    held = await source.subscribe(SESSION, ADDRESS, server, "thing.happened", {"topic": "a"}, text)
    return str(held["id"])


@pytest.mark.asyncio
async def test_two_calls_at_once_hold_one_row(tmp_path: Path) -> None:
    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _Holders({"fake": holder}))
    first, second = await asyncio.gather(_subscribe(source), _subscribe(source))
    assert first == second
    assert list(holder.polls) == [first]
    assert len((await source.rows(SESSION, ADDRESS))["rows"]) == 1


@pytest.mark.asyncio
async def test_a_restart_polls_every_live_row_from_its_stored_cursor(tmp_path: Path) -> None:
    inbox, holder = _Inbox(), _Holder(LISTED)
    source = _source(tmp_path, inbox, _Holders({"fake": holder}))
    row_id = await _subscribe(source)
    await source.on_page(row_id, _page("e1"), "c1", False)

    fresh = _Holder(LISTED)
    restarted = _source(tmp_path, inbox, _Holders({"fake": fresh}))
    await restarted.start()
    await async_wait_until(lambda: row_id in fresh.polls, describe=lambda: fresh.polls)
    assert fresh.polls[row_id] == ("thing.happened", {"topic": "a"}, "c1")
    await restarted.close()


@pytest.mark.asyncio
async def test_a_gone_chat_ends_its_rows(tmp_path: Path) -> None:
    gone = [False]

    async def is_gone(address: str) -> bool:
        return gone[0]

    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _Holders({"fake": holder}), gone=is_gone)
    row_id = await _subscribe(source)
    gone[0] = True
    assert await source.may_poll(row_id) is False
    assert source._events.get(row_id) is None
    assert row_id not in holder.polls


@pytest.mark.asyncio
async def test_subscribe_refusals_name_the_cause(tmp_path: Path) -> None:
    push_only = [{"name": "thing.happened", "delivery": ["push"]}]
    holders = _Holders(
        {"fake": _Holder(LISTED), "push": _Holder(push_only), "down": _Holder([], fail="x")}
    )
    source = _source(tmp_path, _Inbox(), holders)
    cases = {
        "nobody": "server_not_attached",
        "push": "unsupported_delivery",
        "down": "unavailable",
    }
    for server, code in cases.items():
        with pytest.raises(Refused) as refused:
            await _subscribe(source, server)
        assert refused.value.code == code, server
    # Every hold a call took is given back, refused or not.
    assert all(count == 0 for count in holders.held.values()), holders.held


@pytest.mark.asyncio
async def test_a_row_with_no_first_page_yet_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.events.mcp_source as module

    monkeypatch.setattr(module, "LIVE_WAIT_SECS", 0.01)  # flake-ok: the first page never comes here
    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED, first=False)}))
    held = await source.subscribe(SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a"}, "x")
    assert held["started"] is False


@pytest.mark.asyncio
async def test_the_instruction_is_redacted_before_it_is_stored(tmp_path: Path) -> None:
    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source, text="Log in with password=hunter2xyz to check.")
    row = source._events.get(row_id)
    assert row is not None and "hunter2xyz" not in row["source"]["instruction"]


@pytest.mark.asyncio
async def test_the_same_subscription_again_keeps_its_row_and_cancel_is_per_chat(
    tmp_path: Path,
) -> None:
    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _Holders({"fake": holder}))
    first = await _subscribe(source)
    await source.on_page(first, _page("e1"), "c1", False)
    assert await _subscribe(source) == first
    assert holder.polls[first][2] == "c1"

    assert await source.cancel("dashboard:other", ADDRESS, first) is False
    assert await source.cancel(SESSION, "inbox:another-tab", first) is False
    assert (await source.rows(SESSION, "inbox:another-tab"))["rows"] == []
    assert await source.cancel(SESSION, ADDRESS, first) is True
    assert first not in holder.polls
    assert (await source.rows(SESSION, ADDRESS))["rows"] == []


def test_the_name_bound_is_the_shims() -> None:
    from kiro_crew.channel_host.auto_detect import EVENT_NAME_MAX_CHARS
    from kiro_crew.events.mcp_source import NAME_MAX_CHARS

    # Restated so the Event service imports no channel host module at load time.
    assert NAME_MAX_CHARS == EVENT_NAME_MAX_CHARS


class _LosingInbox(_Inbox):
    """Stores the event, then loses its answer the first *lose* times."""

    def __init__(self, lose: int) -> None:
        super().__init__()
        self.lose = lose
        self.sends: list[str] = []

    def send(self, *, address: str, event: dict) -> dict:
        self.sends.append(event["id"])
        if event["id"] not in {e["id"] for e in self.events}:
            self.events.append(event)
        if self.lose:
            self.lose -= 1
            raise ConnectionError("the answer was lost")
        return {"delivery_id": event["id"]}


async def _no_wait(secs: float) -> None:
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_an_unknown_event_name_gives_back_its_hold(tmp_path: Path) -> None:
    holders = _Holders({"fake": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders)
    with pytest.raises(Refused) as refused:
        await source.subscribe(SESSION, ADDRESS, "fake", "no.such", {"topic": "a"}, "x")
    assert refused.value.code == "bad_name"
    assert holders.held == {"fake": 0}


@pytest.mark.asyncio
async def test_a_row_is_named_by_all_of_its_arguments(tmp_path: Path) -> None:
    holder = _Holder([{"name": "thing.happened", "inputSchema": {"type": "object"}}])
    source = _source(tmp_path, _Inbox(), _Holders({"fake": holder}))
    one = await source.subscribe(
        SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a", "scope": "x"}, "t"
    )
    two = await source.subscribe(
        SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a", "scope": "y"}, "t"
    )
    assert one["id"] != two["id"]
    assert holder.polls[two["id"]][1] == {"topic": "a", "scope": "y"}


@pytest.mark.asyncio
async def test_a_refusal_ends_only_a_row_that_never_stored_a_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a restart a row's first poll is no subscribe's answer: a row that stored
    pages keeps polling through a passing error; one that never did hears its refusal."""
    from kiro_crew.events import mcp_source as module

    monkeypatch.setattr(module, "LIVE_WAIT_SECS", 0.01)  # flake-ok: the first page never comes here
    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}))
    known = await _subscribe(source)
    assert await source.on_page(known, [], "c1", False) == STORED
    assert await source.on_error(known, "internal error", REFUSED) is False
    assert source._events.get(known)["health"] == "retrying"  # type: ignore[index]
    assert await source.on_error(known, "rate limited", TEMPORARY) is False
    holder = _Holder(LISTED, first=False)
    other = _source(tmp_path / "b", _Inbox(), _Holders({"fake": holder}))
    (tmp_path / "b").mkdir(exist_ok=True)
    fresh = (
        await other.subscribe(SESSION, ADDRESS, "fake", "thing.happened", {"topic": "z"}, "x")
    )["id"]
    assert await other.on_error(fresh, "already_ended", REFUSED) is True
    assert other._events.get(fresh)["health"] == "gone"  # type: ignore[index]


@pytest.mark.asyncio
async def test_the_policy_is_asked_with_the_makers_own_binding(tmp_path: Path) -> None:
    asked: list[Any] = []

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        asked.append(binding)
        return True

    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}), permitted=permitted)
    held = await source.subscribe(
        SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a"}, "x", binding=("probe", "")
    )
    asked.clear()
    assert await source.may_poll(held["id"]) is True
    # Asked as the maker, not as whichever tab of the session is open now.
    assert asked and set(asked) == {("probe", "")}


@pytest.mark.asyncio
async def test_a_restart_ends_the_rows_of_a_deleted_chat(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)

    async def gone(address: str) -> bool:
        return True

    fresh = _Holder(LISTED)
    again = _source(tmp_path, inbox, _Holders({"fake": fresh}), gone=gone)
    await again.start()
    await async_wait_until(lambda: again._events.get(row_id) is None)
    assert fresh.polls == {}
    await again.close()


def test_a_wake_fits_the_inbox_and_keeps_its_instruction_first() -> None:
    from kiro_crew.events.mcp_source import TEXT_MAX_BYTES, wake_text

    row = {"id": "evs_1", "source": {"event": "e", "instruction": "Do the thing."}}
    event = {"eventId": "x", "data": {"text": "\U0001f600" * 8000}}
    text = wake_text("srv", row, event, False)
    assert len(text.encode("utf-8")) <= TEXT_MAX_BYTES
    assert "Do the thing." in text.split("\n", 1)[0]


@pytest.mark.asyncio
async def test_a_restart_judges_each_row_by_its_own_maker(tmp_path: Path) -> None:
    """One row whose maker cannot be read yet never holds back a permitted sibling, and a
    server whose every row is denied is not started at all."""
    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}))
    known = await source.subscribe(
        SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a"}, "x", binding=("ok", "")
    )
    unread = await source.subscribe(
        SESSION, ADDRESS, "fake", "thing.happened", {"topic": "b"}, "x", binding=("later", "")
    )
    await source.close()
    answers = {"ok": True, "later": None}

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return answers[binding[0]]

    class _Counted(_Holders):
        ensured = 0

        async def ensure(self, *args: Any, **kwargs: Any) -> _Holder:
            _Counted.ensured += 1
            return await super().ensure(*args, **kwargs)

    fresh = _Holder(LISTED)
    again = _source(tmp_path, _Inbox(), _Counted({"fake": fresh}), permitted=permitted)
    await again.start()
    await async_wait_until(lambda: known["id"] in fresh.polls, describe=lambda: fresh.polls)
    assert unread["id"] not in fresh.polls
    assert again._events.get(unread["id"])["health"] == "retrying"  # type: ignore[index]
    await again.close()

    answers.update(ok=False, later=False)
    _Counted.ensured = 0
    denied = _source(tmp_path, _Inbox(), _Counted({"fake": _Holder(LISTED)}), permitted=permitted)
    await denied.start()
    await async_wait_until(
        lambda: all(
            (denied._events.get(i) or {}).get("health") == "denied"
            for i in (known["id"], unread["id"])
        ),
        off_loop=True,
    )
    assert _Counted.ensured == 0
    await denied.close()


@pytest.mark.asyncio
async def test_a_repeated_subscribe_never_ends_an_accepted_row(tmp_path: Path) -> None:
    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    # A server that keeps no position: complete pages with a null cursor.
    assert await source.on_page(row_id, [], None, False) == STORED
    source._awaiting.add(row_id)  # A second subscribe waits on the same row.
    assert await source.on_error(row_id, "internal error", REFUSED) is False
    assert source._events.get(row_id)["health"] == "retrying"  # type: ignore[index]
    await source.close()


def test_a_wake_fits_the_inbox_encoding_and_any_surrogate_is_replaced() -> None:
    import json as _json

    from kiro_crew.events.mcp_source import TEXT_MAX_BYTES, wake_text

    row = {"id": "evs_1", "source": {"event": "e", "instruction": "Do the thing."}}
    escaped = wake_text("srv", row, {"eventId": "x", "data": {"text": "\x00" * 8000}}, False)
    assert len(_json.dumps(escaped, ensure_ascii=False).encode("utf-8")) - 2 <= TEXT_MAX_BYTES
    lone = wake_text("srv", row, {"eventId": "y", "data": {"text": "a\ud800b"}}, False)
    lone.encode("utf-8")  # Encodable: the unpaired surrogate is gone.
    assert "Do the thing." in lone.split("\n", 1)[0]


@pytest.mark.asyncio
async def test_a_register_is_saved_for_a_row_and_reconciled_at_start(tmp_path: Path) -> None:
    holders = _Holders({"fake": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders)
    await _subscribe(source)
    assert holders.kept == {(SESSION, "fake")}
    await source.close()
    stale = _Holders({"fake": _Holder(LISTED)})
    stale.kept = {(SESSION, "fake"), ("other-session", "fake")}
    again = _source(tmp_path, _Inbox(), stale)
    await again.start()
    assert stale.kept == {(SESSION, "fake")}
    await again.close()


@pytest.mark.asyncio
async def test_a_fresh_or_changed_policy_answer_is_recorded(tmp_path: Path) -> None:
    audited: list[Optional[bool]] = []
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        if audit:
            audited.append(answer[0])
        return answer[0]

    tick = [0.0]
    source = _source(
        tmp_path,
        _Inbox(),
        _Holders({"fake": _Holder(LISTED)}),
        permitted=permitted,
        clock=lambda: tick[0],
    )
    # The subscribe's own checks are recorded: before it holds, and before the list.
    row_id = await _subscribe(source)
    assert audited == [True, True]
    assert await source.may_poll(row_id) is True  # First poll check: recorded.
    tick[0] = 100.0
    assert await source.may_poll(row_id) is True  # Same answer: not again.
    assert audited == [True, True, True]
    answer[0], tick[0] = None, 200.0
    assert await source.may_poll(row_id) is False  # Changed: recorded.
    assert audited == [True, True, True, None]
    await source.close()


def test_server_words_in_a_wake_pass_the_redactors() -> None:
    from kiro_crew.events.mcp_source import wake_text

    secret = "abcdefghijklmnopqrstuvwxyz123456"
    row = {"id": "evs_1", "source": {"event": "e", "instruction": "Do it."}}
    said = {"eventId": "x", "data": {"text": f"Authorization: Bearer {secret}"}}
    text = wake_text("srv", row, said, False)
    assert secret not in text and "[REDACTED" in text


@pytest.mark.asyncio
async def test_a_subscribe_whose_register_cannot_be_saved_holds_nothing(tmp_path: Path) -> None:
    class _NoSave(_Holders):
        async def keep(self, session_key: str, server: str) -> None:
            raise OSError("disk full")

    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _NoSave({"fake": holder}))
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "unavailable"
    assert holder.polls == {}
    assert (await source.rows(SESSION, ADDRESS))["rows"] == []
    await source.close()


@pytest.mark.asyncio
async def test_a_revoked_policy_starts_nothing_on_subscribe_or_lookup(tmp_path: Path) -> None:
    """Subscribe and a lookup by name ask the policy before any holder."""

    async def denied(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return False

    holders = _Holders({"fake": _Holder(LISTED), "zed": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders, permitted=denied)
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "denied"
    with pytest.raises(Refused):
        await source.describe(SESSION, "zed", "thing.happened")
    assert holders.ensured == []
    await source.close()


@pytest.mark.asyncio
async def test_a_start_asks_the_policy_fresh_not_the_cached_answer(tmp_path: Path) -> None:
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return answer[0]

    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}), permitted=permitted)
    row_id = await _subscribe(source)
    assert await source.may_poll(row_id) is True  # Cached for CHECK_SECS.
    answer[0] = False  # Revoked just before an outage.
    assert await source.may_poll(row_id) is True  # A poll may reuse the recent yes.
    assert await source.may_poll(row_id, fresh=True) is False  # A start may not.
    assert source._events.get(row_id)["health"] == "denied"  # type: ignore[index]
    await source.close()


@pytest.mark.asyncio
async def test_a_held_calls_answer_is_recorded_each_time(tmp_path: Path) -> None:
    audited: list[Optional[bool]] = []
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        if audit:
            audited.append(answer[0])
        return answer[0]

    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}), permitted=permitted)
    check = source._hold_check(SESSION, "fake", ("probe", ""))
    # Asked only before a start or a reconnect: each answer is recorded.
    assert await check() is True and audited == [True]
    answer[0] = False
    assert await check() is False and audited == [True, False]
    await source.close()


async def _always_true(
    session_key: str, server: str, binding: Any, *, audit: bool = False
) -> Optional[bool]:
    return True


@pytest.mark.asyncio
async def test_a_row_records_one_policy_read_an_hour_and_every_change(tmp_path: Path) -> None:
    audited: list[Optional[bool]] = []
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        if audit:
            audited.append(answer[0])
        return answer[0]

    tick = [0.0]
    source = _source(
        tmp_path,
        _Inbox(),
        _Holders({"fake": _Holder(LISTED)}),
        permitted=permitted,
        clock=lambda: tick[0],
    )
    row_id = await _subscribe(source)
    audited.clear()
    for minute in range(1, 62):  # An hour of cache expiries with the same yes.
        tick[0] = minute * 60.0
        assert await source.may_poll(row_id) is True
    assert audited == [True, True]  # The first read, and the renewal at the hour.
    assert await source.may_poll(row_id, fresh=True) is True  # A start's read.
    assert audited == [True, True, True]
    await source.close()


@pytest.mark.asyncio
async def test_a_first_subscribe_saves_the_register_it_really_polls(tmp_path: Path) -> None:
    """A discovery that replaced the holder between the save and the add: the Register of
    the holder the row polls is saved, or the row is taken back."""

    class _Swapped(_Holders):
        calls = 0
        fail_second = False

        async def ensure(self, session_key: str, server: str, **kwargs: Any) -> _Holder:
            held = await super().ensure(session_key, server, **kwargs)
            if kwargs.get("hold"):
                return held
            _Swapped.calls += 1
            if _Swapped.calls == 2:
                self.servers[server] = _Holder(LISTED)  # Replaced meanwhile.
            return self.servers[server]

        async def keep(self, session_key: str, server: str) -> None:
            if self.fail_second and len(self.kept_calls) == 1:
                self.kept_calls.append(server)
                raise OSError("disk full")
            self.kept_calls.append(server)

    holders = _Swapped({"fake": _Holder(LISTED)})
    holders.kept_calls = []  # type: ignore[attr-defined]
    source = _source(tmp_path, _Inbox(), holders)
    await _subscribe(source)
    assert holders.kept_calls == ["fake", "fake"]  # type: ignore[attr-defined]
    await source.close()

    _Swapped.calls = 0
    failing = _Swapped({"fake": _Holder(LISTED)})
    failing.kept_calls = []  # type: ignore[attr-defined]
    failing.fail_second = True
    other = _source(tmp_path / "b", _Inbox(), failing)
    (tmp_path / "b").mkdir(exist_ok=True)
    with pytest.raises(Refused) as refused:
        await _subscribe(other)
    assert refused.value.code == "unavailable"
    assert (await other.rows(SESSION, ADDRESS))["rows"] == []
    assert failing.servers["fake"].polls == {}
    await other.close()


@pytest.mark.asyncio
async def test_an_event_past_what_was_read_is_not_said_to_be_absent(tmp_path: Path) -> None:
    holder = _Holder(LISTED)
    holder.whole = False
    source = _source(tmp_path, _Inbox(), _Holders({"fake": holder}))
    with pytest.raises(Refused) as refused:
        await source.subscribe(SESSION, ADDRESS, "fake", "far.away", {}, "x")
    assert refused.value.code == "unavailable" and "more events" in refused.value.reason
    await source.close()


@pytest.mark.asyncio
async def test_ended_rows_of_a_deleted_chat_give_their_slots_back(tmp_path: Path) -> None:
    from kiro_crew.events.local import ROWS_PER_MAKER

    deleted = [False]

    async def gone(address: str) -> bool:
        return deleted[0] and address == ADDRESS

    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}), gone=gone)
    for n in range(ROWS_PER_MAKER["mcp"]):
        held = await source.subscribe(
            SESSION, ADDRESS, "fake", "thing.happened", {"topic": f"t{n}"}, "x"
        )
        assert await source.on_error(held["id"], "ended", ENDING) is True
    deleted[0] = True
    other = "chat:other"
    held = await source.subscribe(SESSION, other, "fake", "thing.happened", {"topic": "z"}, "x")
    assert held["id"]
    await source.close()


@pytest.mark.asyncio
async def test_a_lookup_asks_the_policy_again_before_each_further_page(tmp_path: Path) -> None:
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return answer[0]

    class _Paged(_Holder):
        async def list_events(
            self, *, find: Any = None, before_page: Any = None
        ) -> tuple[list[dict[str, Any]], bool]:
            answer[0] = False  # Revoked while page one was read.
            if before_page is not None:
                await before_page()
            return self.listed, True

    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Paged(LISTED)}), permitted=permitted)
    with pytest.raises(Refused) as refused:
        await source.describe(SESSION, "fake", "thing.happened", binding=("probe", ""))
    assert refused.value.code == "denied"
    await source.close()


def _ids(inbox: _Inbox, row_id: str, *names: str) -> list[str]:
    return [f"evt_{row_id}_{occurrence_of(n)}" for n in names]


@pytest.mark.asyncio
async def test_each_occurrence_is_sent_once_and_the_cursor_moves_with_the_page(
    tmp_path: Path,
) -> None:
    inbox, holder = _Inbox(), _Holder(LISTED)
    holders = _Holders({"fake": holder})
    source = _source(tmp_path, inbox, holders)
    row_id = await _subscribe(source)
    assert row_id.startswith(ID_PREFIX)
    assert holder.polls[row_id] == ("thing.happened", {"topic": "a"}, None)
    assert holders.held == {"fake": 0}
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    await _sent(source)
    # The server replays from an older cursor: nothing is sent twice.
    assert await source.on_page(row_id, _page("e2", "e3"), "c3", False) == STORED
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1", "e2", "e3")
    row = source._events.get(row_id)
    assert row is not None and row["state"]["cursor"] == "c3"
    assert inbox.events[0]["data"]["source"] == "mcp:fake"
    assert inbox.events[0]["data"]["text"].startswith(f"[Subscription {row_id}: your instruction")
    await source.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("crash", ["before_take", "after_take", "after_send", "after_done"])
async def test_a_crash_between_any_two_steps_sends_each_event_once(
    tmp_path: Path, crash: str
) -> None:
    """Take the page, send the entry, remove it: kill the gateway between each pair of
    steps and start again. Each event reaches the inbox exactly once."""
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_halt)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, [], "c0", False) == STORED
    if crash == "before_take":
        real = source._events.take

        def broken(*args: Any, **kwargs: Any) -> bool:
            raise OSError("killed before the commit")

        source._events.take = broken  # type: ignore[method-assign]
        assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == AGAIN
        source._events.take = real  # type: ignore[method-assign]
        row = source._events.get(row_id)
        assert row is not None and row["state"]["cursor"] == "c0"  # Nothing changed.
        assert source._events.outbox_size(row_id) == 0
    else:
        if crash == "after_take":
            inbox.down = True
        elif crash == "after_send":
            inbox.lose_answer = True
        assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
        await _sent(source)
    await source.close()
    inbox.down = inbox.lose_answer = False
    again = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    await again.start()
    await _sent(again)
    # The holder polls again from the stored cursor; a replay is dropped by its id.
    cursor = again._events.get(row_id)["state"]["cursor"]  # type: ignore[index]
    assert await again.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    await _sent(again)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1", "e2")
    assert again._events.outbox_size(row_id) == 0
    assert cursor == ("c0" if crash == "before_take" else "c2")
    await again.close()


@pytest.mark.asyncio
async def test_a_row_reads_no_page_while_its_outbox_holds_one(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_halt)
    row_id = await _subscribe(source)
    inbox.down = True
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    await _sent(source)
    assert await source.may_poll(row_id, fresh=True) is False
    inbox.down = False
    source._send_soon(row_id)
    await _sent(source)
    assert await source.may_poll(row_id, fresh=True) is True
    await source.close()


@pytest.mark.asyncio
async def test_the_sender_alone_applies_the_daily_limit_and_lifts_it_next_day(
    tmp_path: Path,
) -> None:
    wall = [DAY + 3600]
    inbox = _Inbox()
    source = _source(
        tmp_path,
        inbox,
        _Holders({"fake": _Holder(LISTED)}),
        wakes_per_day=2,
        wall=wall,
        sleep=_halt,
    )
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e2", "e3"), "c3", False) == STORED
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1", "e2")
    row = source._events.get(row_id)
    assert row is not None and row["health"] == "paused" and row["state"]["cursor"] == "c3"
    assert await source.may_poll(row_id) is False  # Nothing more is read meanwhile.
    wall[0] = DAY + 86400 + 60
    source._send_soon(row_id)
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1", "e2", "e3")
    assert source._events.get(row_id)["health"] == "ok"  # type: ignore[index]
    await source.close()


@pytest.mark.asyncio
async def test_an_end_notice_is_the_last_entry_and_the_limit_holds_after_the_end(
    tmp_path: Path,
) -> None:
    wall = [DAY + 3600]
    inbox = _Inbox()
    source = _source(
        tmp_path,
        inbox,
        _Holders({"fake": _Holder(LISTED)}),
        wakes_per_day=1,
        wall=wall,
        sleep=_halt,
    )
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    assert await source.on_error(row_id, "the server ended it", ENDING) is True
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1")  # Limit holds.
    assert source._events.get(row_id)["health"] == "gone"  # type: ignore[index]
    wall[0] = DAY + 86400 + 60
    source._send_soon(row_id)
    await _sent(source)
    assert [e["id"] for e in inbox.events][:2] == _ids(inbox, row_id, "e1", "e2")
    assert "ended" in inbox.events[2]["data"]["text"]
    assert "the server ended it" in inbox.events[2]["data"]["text"]
    assert source._events.get(row_id)["health"] == "gone"  # type: ignore[index]
    assert await source.on_page(row_id, _page("e3"), "c3", False) == STOP
    await source.close()


@pytest.mark.asyncio
async def test_a_row_made_again_never_reuses_an_earlier_notice_id(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_error(row_id, "ended", ENDING) is True
    await _sent(source)
    assert await _subscribe(source) == row_id
    assert await source.on_error(row_id, "ended", ENDING) is True
    await _sent(source)
    assert len({e["id"] for e in inbox.events}) == 2
    await source.close()


@pytest.mark.asyncio
async def test_a_cancel_drops_what_the_outbox_still_held(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_halt)
    row_id = await _subscribe(source)
    inbox.down = True
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    await _sent(source)
    assert await source.cancel(SESSION, ADDRESS, row_id) is True
    assert source._events.get(row_id) is None and source._events.outbox_size(row_id) == 0
    inbox.down = False
    source._send_soon(row_id)
    await _sent(source)
    assert inbox.events == []  # Nothing from it wakes the chat after the cancel.
    await source.close()


@pytest.mark.asyncio
async def test_a_gap_warning_rides_on_the_first_new_event(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, [], "c1", False) == STORED
    assert await source.on_page(row_id, [], "c1", True) == STORED  # A quiet gap.
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    await _sent(source)
    texts = [e["data"]["text"] for e in inbox.events]
    assert "earlier events may have been skipped" in texts[0]
    assert "earlier events may have been skipped" not in texts[1]
    await source.close()


@pytest.mark.asyncio
async def test_an_entry_the_inbox_refuses_for_good_is_said_and_the_next_goes(
    tmp_path: Path,
) -> None:
    from kiro_crew.portable_events.api import Fault

    class _Picky(_Inbox):
        def send(self, *, address: str, event: dict) -> dict:
            if event["id"].endswith(occurrence_of("big")):
                raise Fault("too_large")
            return super().send(address=address, event=event)

    inbox = _Picky()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("big", "e2"), "c2", False) == STORED
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e2")
    await source.close()


@pytest.mark.asyncio
async def test_a_forgotten_inbox_keeps_the_entry_owed(tmp_path: Path) -> None:
    from kiro_crew.portable_events.api import Fault

    class _Forgot(_Inbox):
        forgot = True

        def send(self, *, address: str, event: dict) -> dict:
            if self.forgot:
                raise Fault("forbidden")
            return super().send(address=address, event=event)

    inbox = _Forgot()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_halt)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    await _sent(source)
    assert source._events.outbox_size(row_id) == 1
    inbox.forgot = False
    source._send_soon(row_id)
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1")
    await source.close()


@pytest.mark.asyncio
async def test_the_policy_is_asked_before_each_request(tmp_path: Path) -> None:
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return answer[0]

    tick = [0.0]
    inbox, holder = _Inbox(), _Holder(LISTED)
    source = _source(
        tmp_path, inbox, _Holders({"fake": holder}), permitted=permitted, clock=lambda: tick[0]
    )
    row_id = await _subscribe(source)
    assert await source.may_poll(row_id) is True
    answer[0], tick[0] = None, 100.0
    assert await source.may_poll(row_id) is False
    assert source._events.get(row_id)["health"] == "ok"  # type: ignore[index]
    answer[0], tick[0] = False, 200.0
    assert await source.may_poll(row_id) is False
    await _sent(source)
    assert source._events.get(row_id)["health"] == "denied"  # type: ignore[index]
    assert row_id not in holder.polls
    assert "stopped by the policy" in inbox.events[-1]["data"]["text"]
    with pytest.raises(Refused) as refused:
        await _subscribe(source, text="Again.")
    assert refused.value.code == "denied"
    await source.close()


@pytest.mark.asyncio
async def test_one_broken_server_marks_only_its_own_rows(tmp_path: Path) -> None:
    inbox = _Inbox()
    good, bad = _Holder(LISTED), _Holder(LISTED)
    source = _source(tmp_path, inbox, _Holders({"good": good, "bad": bad}))
    good_id = await _subscribe(source, "good")
    bad_id = await _subscribe(source, "bad")
    await source.on_trouble([bad_id], "the backend went away")
    assert source._events.get(bad_id)["health"] == "retrying"  # type: ignore[index]
    assert source._events.get(good_id)["health"] == "ok"  # type: ignore[index]
    assert await source.on_error(bad_id, "the server ended it", ENDING) is True
    await _sent(source)
    assert source._events.get(bad_id)["health"] == "gone"  # type: ignore[index]
    assert "ended" in inbox.events[-1]["data"]["text"]
    assert bad_id not in bad.polls and good_id in good.polls
    await source.close()


@pytest.mark.asyncio
async def test_a_cached_grant_still_asks_the_outbox(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(
        tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_halt, clock=lambda: 0.0
    )
    row_id = await _subscribe(source)
    assert await source.may_poll(row_id) is True  # The grant is cached now.
    inbox.down = True
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    await _sent(source)
    assert await source.may_poll(row_id) is False
    await source.close()


@pytest.mark.asyncio
async def test_a_cancel_does_not_reset_the_days_wakes(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(
        tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), wakes_per_day=1, sleep=_halt
    )
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    await _sent(source)
    assert await source.cancel(SESSION, ADDRESS, row_id) is True
    assert await _subscribe(source) == row_id
    assert await source.on_page(row_id, _page("e2"), "c2", False) == STORED
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1")
    listed = await source.rows(SESSION, ADDRESS)
    assert listed["rows"][0]["health"] == "paused" and listed["rows"][0]["wakes_today"] == 1
    await source.close()


@pytest.mark.asyncio
async def test_a_refused_entry_is_no_wake(tmp_path: Path) -> None:
    from kiro_crew.portable_events.api import Fault

    class _Picky(_Inbox):
        def send(self, *, address: str, event: dict) -> dict:
            if event["id"].endswith(occurrence_of("big")):
                raise Fault("too_large")
            return super().send(address=address, event=event)

    inbox = _Picky()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), wakes_per_day=1)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("big", "e2"), "c2", False) == STORED
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e2")
    assert (await source.rows(SESSION, ADDRESS))["rows"][0]["wakes_today"] == 1
    await source.close()


@pytest.mark.asyncio
async def test_a_chats_rows_are_listed_past_another_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.events.local as local

    monkeypatch.setattr(local, "PAGE_ROWS", 1)
    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}))
    for topic in ("a", "b"):
        await source.subscribe(
            SESSION, "inbox:other", "fake", "thing.happened", {"topic": topic}, "X."
        )
    row_id = await _subscribe(source)
    listed = await source.rows(SESSION, ADDRESS)
    assert [r["id"] for r in listed["rows"]] == [row_id] and listed["next"] is None
    await source.close()


@pytest.mark.asyncio
async def test_a_repeated_subscribe_on_a_paused_row_says_until_when(tmp_path: Path) -> None:
    source = _source(
        tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}), wakes_per_day=1, sleep=_halt
    )
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    await _sent(source)
    held = await source.subscribe(SESSION, ADDRESS, "fake", "thing.happened", {"topic": "a"}, "X.")
    assert held["paused"].startswith("until 2026-12-27 00:00 UTC (1 wakes today")
    await source.close()


@pytest.mark.asyncio
async def test_an_id_twice_in_one_page_is_sent_once(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e1", "e2"), "c2", False) == STORED
    await _sent(source)
    assert [e["id"] for e in inbox.events] == _ids(inbox, row_id, "e1", "e2")
    assert source._senders == {}  # A finished sender is not kept.
    await source.close()
