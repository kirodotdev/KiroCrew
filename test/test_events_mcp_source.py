"""The MCP source of the Event service: rows, cursor, repeats, limits, rights and health.

The holders are doubles here; ``test_mcp_event_holder.py`` runs the real one against a
real gatewayd. A real ``events.db`` holds the rows.
"""

from __future__ import annotations

import asyncio
import json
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
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.down = False

    def send(self, *, address: str, event: dict) -> dict:
        if self.down:
            raise ConnectionError("the inbox is down")
        self.events.append(event)
        return {"delivery_id": event["id"]}


class _Holder:
    def __init__(self, listed: list[dict[str, Any]], *, fail: str = "", first: bool = True) -> None:
        self.listed = listed
        self.fail = fail
        self.first = first
        self.polls: dict[str, tuple[str, dict[str, Any], Optional[str]]] = {}

    @property
    def rows(self) -> list[str]:
        return list(self.polls)

    async def wait_live(self, timeout: float) -> None:
        if self.fail:
            raise RuntimeError(self.fail)

    async def list_events(self) -> list[dict[str, Any]]:
        return self.listed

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

    async def attached(self, session_key: str, server: str) -> bool:
        return session_key == SESSION and server in self.servers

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
async def test_each_occurrence_is_sent_once_and_the_cursor_moves_after(tmp_path: Path) -> None:
    inbox, holder = _Inbox(), _Holder(LISTED)
    holders = _Holders({"fake": holder})
    source = _source(tmp_path, inbox, holders)
    row_id = await _subscribe(source)
    assert row_id.startswith(ID_PREFIX)
    assert holder.polls[row_id] == ("thing.happened", {"topic": "a"}, None)
    assert holders.held == {"fake": 0}

    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    # The server replays from an older cursor: nothing is sent twice.
    assert await source.on_page(row_id, _page("e2", "e3"), "c3", False) == STORED
    assert [e["id"] for e in inbox.events] == [
        f"evt_{row_id}_{occurrence_of(i)}" for i in ("e1", "e2", "e3")
    ]
    row = source._events.get(row_id)
    assert row is not None and row["state"]["cursor"] == "c3"
    assert inbox.events[0]["data"]["source"] == "mcp:fake"
    # The row's own instruction comes first, before the outside data.
    assert inbox.events[0]["data"]["text"].startswith(f"[Subscription {row_id}: your instruction")


@pytest.mark.asyncio
async def test_two_calls_at_once_hold_one_row(tmp_path: Path) -> None:
    holder = _Holder(LISTED)
    source = _source(tmp_path, _Inbox(), _Holders({"fake": holder}))
    first, second = await asyncio.gather(_subscribe(source), _subscribe(source))
    assert first == second
    assert list(holder.polls) == [first]
    assert len((await source.rows(SESSION, ADDRESS))["rows"]) == 1


@pytest.mark.asyncio
async def test_a_send_the_inbox_did_not_take_goes_first_and_the_cursor_stays(
    tmp_path: Path,
) -> None:
    inbox, holder = _Inbox(), _Holder(LISTED)
    source = _source(tmp_path, inbox, _Holders({"fake": holder}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED

    inbox.down = True
    assert await source.on_page(row_id, _page("e2", "e3"), "c3", False) == AGAIN
    row = source._events.get(row_id)
    assert row is not None and row["state"]["cursor"] == "c1" and row["pending"]

    # After a restart (the old source is gone): a new one on the same file sends what it
    # owes, once.
    await source.close()
    inbox.down = False
    again = _source(tmp_path, inbox, _Holders({"fake": holder}))
    await again.start()
    await _drained(again)
    assert await again.on_page(row_id, _page("e2", "e3"), "c3", False) == STORED
    assert [e["id"] for e in inbox.events] == [
        f"evt_{row_id}_{occurrence_of(i)}" for i in ("e1", "e2", "e3")
    ]
    await again.close()


async def _drained(source: McpSource) -> None:
    """Wait for the start's resend of what the inbox had not confirmed."""
    if source._draining is not None:
        await asyncio.wait_for(source._draining, FALLBACK_TIMEOUT_SECS)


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
async def test_the_daily_limit_pauses_the_row_and_keeps_its_cursor(tmp_path: Path) -> None:
    inbox, holder = _Inbox(), _Holder(LISTED)
    source = _source(tmp_path, inbox, _Holders({"fake": holder}), wakes_per_day=2)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e2", "e3"), "c3", False) == STOP
    row = source._events.get(row_id)
    assert row is not None
    assert len(inbox.events) == 2
    assert row["health"] == "paused" and row["state"].get("cursor") is None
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
    assert await source.on_page(good_id, _page("e1"), "c1", False) == STORED

    assert await source.on_error(bad_id, "the server ended it", ENDING) is True
    ended = source._events.get(bad_id)
    assert ended is not None and ended["health"] == "gone"
    assert "ended" in inbox.events[-1]["data"]["text"]
    assert bad_id not in bad.polls
    rows = {r["id"]: r["health"] for r in (await source.rows(SESSION, ADDRESS))["rows"]}
    assert rows == {good_id: "ok", bad_id: "gone"}


@pytest.mark.asyncio
async def test_an_ended_row_stays_ended_and_its_notice_goes_behind_an_owed_event(
    tmp_path: Path,
) -> None:
    inbox, holder = _Inbox(), _Holder(LISTED)
    source = _source(tmp_path, inbox, _Holders({"fake": holder}))
    row_id = await _subscribe(source)
    inbox.down = True
    assert await source.on_page(row_id, _page("e1"), "c1", False) == AGAIN
    assert await source.on_error(row_id, "the server ended it", ENDING) is True
    assert inbox.events == []

    # The restart sends the owed event, then the notice, and polls nothing.
    await source.close()
    inbox.down = False
    fresh = _Holder(LISTED)
    again = _source(tmp_path, inbox, _Holders({"fake": fresh}))
    await again.start()
    await _drained(again)
    assert [e["id"] for e in inbox.events][0] == f"evt_{row_id}_{occurrence_of('e1')}"
    assert "ended" in inbox.events[1]["data"]["text"]
    assert "the server ended it" in inbox.events[1]["data"]["text"]
    assert len(inbox.events) == 2
    assert fresh.polls == {}
    assert again._events.get(row_id)["health"] == "gone"  # type: ignore[index]
    assert again._events.get(row_id)["reason"] == "the server ended it"  # type: ignore[index]
    assert await again.on_page(row_id, _page("e2"), "c2", False) == STOP
    await again.close()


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
    # Unknown (the chat is not loaded): nothing is sent, nothing ends.
    answer[0], tick[0] = None, 100.0
    assert await source.may_poll(row_id) is False
    assert source._events.get(row_id)["health"] == "ok"  # type: ignore[index]
    answer[0], tick[0] = False, 200.0
    assert await source.may_poll(row_id) is False
    assert source._events.get(row_id)["health"] == "denied"  # type: ignore[index]
    assert row_id not in holder.polls
    assert "stopped by the policy" in inbox.events[-1]["data"]["text"]
    with pytest.raises(Refused) as refused:
        await _subscribe(source, text="Again.")
    assert refused.value.code == "denied"
    # Discovery asks first too: a denied server is not listed.
    assert (await source.sources(SESSION, {"fake"}))["servers"] == []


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
    webhook_only = [{"name": "thing.happened", "delivery": ["webhook"]}]
    holders = _Holders(
        {"fake": _Holder(LISTED), "hook": _Holder(webhook_only), "down": _Holder([], fail="x")}
    )
    source = _source(tmp_path, _Inbox(), holders)
    cases = {
        "nobody": "server_not_attached",
        "hook": "unsupported_delivery",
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


@pytest.mark.asyncio
async def test_sources_page_through_servers_and_mark_a_broken_one(tmp_path: Path) -> None:
    many = [{"name": f"e{i:03}"} for i in range(60)] + [{"name": "bad name!"}]
    holders = _Holders({"fake": _Holder(many), "down": _Holder([], fail="no backend")})
    source = _source(tmp_path, _Inbox(), holders)
    page = await source.sources(SESSION, {"fake", "down", "elsewhere"})
    assert page["next"] is None
    by_name = {entry["server"]: entry for entry in page["servers"]}
    assert set(by_name) == {"fake", "down"}
    assert len(by_name["fake"]["events"]) == 50 and by_name["fake"]["more_events"] == 10
    assert by_name["down"]["health"] == "unreachable"
    assert all(count == 0 for count in holders.held.values())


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
async def test_a_stored_event_whose_answer_was_lost_is_sent_again(tmp_path: Path) -> None:
    """The inbox has the event but this source does not know it: it stays owed and goes
    again, the same bytes, so the inbox's own reader starts on that answer."""
    inbox = _LosingInbox(lose=1)
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_no_wait)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == AGAIN
    await _drained(source)
    one = f"evt_{row_id}_{occurrence_of('e1')}"
    assert inbox.sends == [one, one]
    assert [e["id"] for e in inbox.events] == [one]
    row = source._events.get(row_id)
    assert row is not None and not row["pending"]
    await source.close()


@pytest.mark.asyncio
async def test_a_page_counts_as_read_only_once_all_of_it_is_stored(tmp_path: Path) -> None:
    class _SecondFails(_Inbox):
        failed = False

        def send(self, *, address: str, event: dict) -> dict:
            if len(self.events) == 1 and not self.failed:
                self.failed = True
                raise ConnectionError("the inbox went away")
            return super().send(address=address, event=event)

    inbox = _SecondFails()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_no_wait)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == AGAIN
    row = source._events.get(row_id)
    assert row is not None and row["state"]["cursor"] is None
    await _drained(source)
    # The server replays the page from the old cursor: each event comes once.
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STORED
    assert [e["id"] for e in inbox.events] == [
        f"evt_{row_id}_{occurrence_of(i)}" for i in ("e1", "e2")
    ]
    assert source._events.get(row_id)["state"]["cursor"] == "c2"  # type: ignore[index]
    await source.close()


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
async def test_a_restart_keeps_a_row_paused_at_its_limit_paused(tmp_path: Path) -> None:
    asked: list[str] = []

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        asked.append(server)
        return None  # The maker's binding cannot be read yet.

    source = _source(tmp_path, _Inbox(), _Holders({"fake": _Holder(LISTED)}), wakes_per_day=1)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STOP
    await source.close()
    holders = _Holders({"fake": _Holder(LISTED)})
    again = _source(tmp_path, _Inbox(), holders, permitted=permitted, wakes_per_day=1)
    await again.start()
    await async_wait_until(lambda: row_id in again._tomorrow)
    # Paused for today: no holder is started for it, and nothing asks before tomorrow.
    assert holders.ensured == [] and asked == []
    await again.close()
    assert again._events.get(row_id)["health"] == "paused"  # type: ignore[index]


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


@pytest.mark.asyncio
async def test_a_delivered_resend_leaves_an_ended_row_ended(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_no_wait)
    row_id = await _subscribe(source)
    inbox.down = True
    assert await source.on_error(row_id, "gone", ENDING) is True
    inbox.down = False
    source._drain_soon()
    await _drained(source)
    row = source._events.get(row_id)
    assert row is not None and row["health"] == "gone" and row["state"]["notice"] == "sent"
    assert sum("ended" in e["data"]["text"] for e in inbox.events) == 1
    await source.close()


def test_a_wake_fits_the_inbox_and_keeps_its_instruction_first() -> None:
    from kiro_crew.events.mcp_source import TEXT_MAX_BYTES, wake_text

    row = {"id": "evs_1", "source": {"event": "e", "instruction": "Do the thing."}}
    event = {"eventId": "x", "data": {"text": "\U0001f600" * 8000}}
    text = wake_text("srv", row, event, False)
    assert len(text.encode("utf-8")) <= TEXT_MAX_BYTES
    assert "Do the thing." in text.split("\n", 1)[0]


@pytest.mark.asyncio
async def test_an_awaited_inbox_takes_every_send_and_a_failure_stays_owed(tmp_path: Path) -> None:
    """The chat inbox is awaited on the loop; its blocking sender is never used."""
    inbox, took = _Inbox(), _Inbox()

    async def async_send(address: str, event: dict[str, Any]) -> dict[str, Any]:
        return took.send(address=address, event=event)

    inbox.down = True  # The blocking sender would fail every send.
    holders = _Holders({"fake": _Holder(LISTED)})
    source = McpSource(
        LocalEvents(tmp_path / "events.db", inbox), now=lambda: DAY + 3600, async_send=async_send
    )
    source.bind(holders)
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    took.down = True
    assert await source.on_page(row_id, _page("e2"), "c2", False) == AGAIN
    assert source._events.get(row_id)["pending"]  # type: ignore[index]
    took.down = False
    assert await source.on_page(row_id, _page("e2"), "c2", False) == STORED
    assert [e["id"] for e in took.events] == [
        f"evt_{row_id}_{occurrence_of(i)}" for i in ("e1", "e2")
    ]
    assert inbox.events == []
    await source.close()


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


@pytest.mark.asyncio
async def test_a_quiet_truncated_page_keeps_the_gap_for_the_next_wake(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, [], "c1", False) == STORED
    assert await source.on_page(row_id, [], "c1", True) == STORED
    assert await source.on_page(row_id, _page("e1"), "c2", False) == STORED
    assert "earlier events may have been skipped" in inbox.events[-1]["data"]["text"]
    await source.close()


@pytest.mark.asyncio
async def test_an_occurrence_the_inbox_refuses_for_good_is_said_on_the_row(tmp_path: Path) -> None:
    from kiro_crew.portable_events.api import Fault

    class _Full(_Inbox):
        def send(self, *, address: str, event: dict) -> dict:
            raise Fault("too_large")

    source = _source(tmp_path, _Full(), _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    row = source._events.get(row_id)
    assert row is not None and not row["pending"]
    assert row["health"] == "retrying" and "too_large" in row["reason"]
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
async def test_an_inbox_that_refuses_the_address_keeps_the_wake_owed(tmp_path: Path) -> None:
    """A forgotten empty inbox answers forbidden until the next send makes it again."""
    from kiro_crew.portable_events.api import Fault

    class _Forgot(_Inbox):
        forgot = True

        def send(self, *, address: str, event: dict) -> dict:
            if self.forgot:
                raise Fault("forbidden")
            return super().send(address=address, event=event)

    inbox = _Forgot()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}))
    row_id = await _subscribe(source)
    assert await source.on_page(row_id, _page("e1"), "c1", False) == AGAIN
    assert source._events.get(row_id)["pending"]  # type: ignore[index]
    inbox.forgot = False
    assert await source.on_page(row_id, _page("e1"), "c1", False) == STORED
    assert [e["id"] for e in inbox.events] == [f"evt_{row_id}_{occurrence_of('e1')}"]
    await source.close()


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


@pytest.mark.asyncio
async def test_a_cancel_still_delivers_the_event_it_owed(tmp_path: Path) -> None:
    inbox = _Inbox()
    source = _source(tmp_path, inbox, _Holders({"fake": _Holder(LISTED)}), sleep=_no_wait)
    row_id = await _subscribe(source)
    inbox.down = True
    assert await source.on_page(row_id, _page("e1"), "c1", False) == AGAIN
    assert await source.cancel(SESSION, ADDRESS, row_id) is True
    row = source._events.get(row_id)
    assert row is not None and row["pending"]  # Kept until what it owes is delivered.
    assert (await source.rows(SESSION, ADDRESS))["rows"] == []
    assert await source.on_page(row_id, _page("e2"), "c2", False) == STOP
    inbox.down = False
    source._drain_soon()
    await _drained(source)
    assert source._events.get(row_id) is None
    assert [e["id"] for e in inbox.events] == [f"evt_{row_id}_{occurrence_of('e1')}"]
    await source.close()


def test_server_words_in_a_wake_pass_the_redactors() -> None:
    from kiro_crew.events.mcp_source import wake_text

    secret = "abcdefghijklmnopqrstuvwxyz123456"
    row = {"id": "evs_1", "source": {"event": "e", "instruction": "Do it."}}
    said = {"eventId": "x", "data": {"text": f"Authorization: Bearer {secret}"}}
    text = wake_text("srv", row, said, False)
    assert secret not in text and "[REDACTED" in text


@pytest.mark.asyncio
async def test_a_sources_page_ends_in_time_and_marks_a_slow_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.events.mcp_source as module

    monkeypatch.setattr(module, "LIST_DEADLINE_SECS", 0.2)  # flake-ok: the slow one never ends
    never = asyncio.Event()

    class _Slow(_Holder):
        async def wait_live(self, timeout: float) -> None:
            await never.wait()

    holders = _Holders({"a": _Holder(LISTED), "b": _Slow(LISTED), "c": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders)
    page = await source.sources(SESSION, {"a", "b", "c"})
    # Every server read in time is kept; the slow one is said so, and the page moves on.
    assert [(s["server"], s["health"]) for s in page["servers"]] == [
        ("a", "ok"),
        ("b", "unreachable"),
        ("c", "ok"),
    ]
    assert page["next"] is None
    assert all(count == 0 for count in holders.held.values()), holders.held
    # No server on the page (none named, or a cursor past the last): an empty last page.
    assert await source.sources(SESSION, set()) == {"servers": [], "next": None}
    assert await source.sources(SESSION, {"a"}, "z") == {"servers": [], "next": None}
    await source.close()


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
async def test_a_row_paused_at_its_limit_lets_go_and_asks_the_policy_to_resume(
    tmp_path: Path,
) -> None:
    released: list[str] = []
    answer: list[Optional[bool]] = [True]

    async def permitted(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return answer[0]

    class _Seen(_Holders):
        @staticmethod
        def ensured_by(source: McpSource) -> int:
            return len(source.holders.ensured)  # type: ignore[union-attr]

        async def release(
            self, session_key: str, server: str, *, held: bool = False, check: Any = None
        ) -> None:
            if not held:
                released.append(server)
            await super().release(session_key, server, held=held, check=check)

    wall = [DAY + 3600]
    holder = _Holder(LISTED)
    source = _source(
        tmp_path,
        _Inbox(),
        _Seen({"fake": holder}),
        permitted=permitted,
        wakes_per_day=1,
        wall=wall,
        sleep=_no_wait,
    )
    row_id = await _subscribe(source)
    answer[0] = False  # Revoked once the row waits for the next day.
    assert await source.on_page(row_id, _page("e1", "e2"), "c2", False) == STOP
    await async_wait_until(lambda: "fake" in released)
    seen = _Seen.ensured_by(source)
    wall[0] = DAY + 86400 + 60
    await async_wait_until(
        lambda: (source._events.get(row_id) or {}).get("health") == "denied", off_loop=True
    )
    assert _Seen.ensured_by(source) == seen  # Denied before any holder was asked for.
    await source.close()


@pytest.mark.asyncio
async def test_a_revoked_policy_starts_nothing_on_subscribe_or_discovery(tmp_path: Path) -> None:
    """Subscribe and discovery ask the policy before any holder; a hidden server is named
    nowhere, not in the page and not in ``next``."""

    async def denied(
        session_key: str, server: str, binding: Any, *, audit: bool = False
    ) -> Optional[bool]:
        return False

    holders = _Holders({"fake": _Holder(LISTED), "zed": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders, permitted=denied)
    with pytest.raises(Refused) as refused:
        await _subscribe(source)
    assert refused.value.code == "denied"
    page = await source.sources(SESSION, {"fake", "zed", "elsewhere"})
    assert page == {"servers": [], "next": None}
    assert holders.ensured == []
    await source.close()


@pytest.mark.asyncio
async def test_a_page_leaves_servers_not_asked_for_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.events.mcp_source as module

    monkeypatch.setattr(module, "LIST_AT_ONCE", 1)
    monkeypatch.setattr(module, "LIST_DEADLINE_SECS", 0.2)  # flake-ok: the slow one never ends
    never = asyncio.Event()

    class _Slow(_Holder):
        async def wait_live(self, timeout: float) -> None:
            await never.wait()

    holders = _Holders({"a": _Slow(LISTED), "b": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders)
    page = await source.sources(SESSION, {"a", "b", "gone"})
    # "a" was asked and did not answer; "b" never got a slot, so it is not named.
    assert page == {
        "servers": [{"server": "a", "health": "unreachable", "reason": "did not answer in time"}],
        "next": "a",
    }
    await source.close()


def test_only_servers_whose_both_checks_said_yes_are_ever_named() -> None:
    from kiro_crew.events.mcp_source import ASKED, NOT_CHECKED, sources_page

    names = ["a", "b", "c", "d", "e", "f", "g"]
    checks: dict[str, Optional[bool]] = {
        "a": True,  # Answered.
        "b": False,  # The policy, or the attachment, said no.
        "c": None,  # A check gave no answer (an error, a timeout).
        "d": True,  # Asked, and not answered in time.
        "e": True,  # Its listing found it is not this chat's after all.
        "f": True,  # Never asked: the next page.
        "g": True,
    }
    results: dict[str, Any] = {
        "a": {"server": "a", "health": "ok", "events": ["x"]},
        "d": ASKED,
        "e": None,
    }
    page = sources_page(names, checks, results, None)
    assert [s["server"] for s in page["servers"]] == ["a", "d"]
    assert page["servers"][1]["health"] == "unreachable"
    assert page["next"] == "d"
    assert page["note"] == NOT_CHECKED
    text = json.dumps(page)
    for hidden in ("b", "c", "e"):
        assert f'"{hidden}"' not in text
    # Nothing written yet and nothing visible before the cut: the cursor stays the
    # caller's own, never a hidden name.
    assert sources_page(["b", "f"], {"b": False, "f": True}, {}, "a0") == {
        "servers": [],
        "next": "a0",
    }
    assert sources_page(["c"], {"c": None}, {}, None) == {
        "servers": [],
        "next": None,
        "note": NOT_CHECKED,
    }


@pytest.mark.asyncio
async def test_a_daemon_error_in_the_attachment_check_names_nothing(tmp_path: Path) -> None:
    class _Down(_Holders):
        async def attached(self, session_key: str, server: str) -> bool:
            if server == "flaky":
                raise ConnectionError("the daemon went away (describe_session)")
            return await super().attached(session_key, server)

    holders = _Down({"fake": _Holder(LISTED), "flaky": _Holder(LISTED)})
    source = _source(tmp_path, _Inbox(), holders)
    page = await source.sources(SESSION, {"fake", "flaky", "elsewhere"})
    assert [s["server"] for s in page["servers"]] == ["fake"]
    assert "flaky" not in json.dumps(page) and "elsewhere" not in json.dumps(page)
    assert page["note"] == "some servers could not be checked; try again"
    assert "flaky" not in holders.ensured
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
async def test_a_held_call_whose_answer_changed_is_recorded(tmp_path: Path) -> None:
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
    assert await check() is True and audited == []  # The same yes: not recorded again.
    answer[0] = False
    assert await check() is False and audited == [False]
    await source.close()
