"""Dashboard chat: a paged slot-detail read carries the newest prompt above its page.

The pinned-prompt banner shows the newest prompt the person typed above the fold.
A long transcript's newest page can hold none (a babysit loop writes hundreds of
rows after one prompt), so the read that asks (``prompt_above=1``) returns that
prompt beside the page and the banner needs no older page first.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard.system_notices import is_subagent_completion_row


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


def _resident(state, name, rows):
    """A slot whose whole transcript is on disk and in its window."""
    slot = state.get_or_create_slot(name)
    for role, content in rows:
        state.conversation_log.append(f"dashboard:{name}", role, content)
        slot.append(role, content)
    slot.drain()
    return slot


def _above(data):
    """The response's ``prompt_above`` object, asserted present."""
    above = data.get("prompt_above")
    assert isinstance(above, dict), f"no prompt_above object in {sorted(data)}"
    return above


def _long_turn(prompt, replies):
    return [("user", prompt)] + [("assistant", f"step {i}") for i in range(replies)]


class TestPromptAboveField:
    @pytest.mark.asyncio
    async def test_prompt_older_than_the_page_rides_beside_it(self, tmp_path, monkeypatch):
        """The failing case: the newest prompt sits outside the first page."""
        state = _state(tmp_path, monkeypatch)
        _resident(state, "long", [("user", "first ask")] + _long_turn("the real ask", 120))
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.get("/api/chat/slots/long?limit=50&prompt_above=1")
            assert resp.status == 200, await resp.text()
            data = await resp.json()
        assert data["has_more"] is True
        assert data["next_before"] == 72
        assert all(m["role"] != "user" for m in data["messages"])
        above = _above(data)
        assert above["index"] == 1
        assert above["message"]["role"] == "user"
        assert above["message"]["content"] == "the real ask"

    @pytest.mark.asyncio
    async def test_a_reader_that_does_not_ask_gets_the_same_body_as_before(
        self, tmp_path, monkeypatch
    ):
        state = _state(tmp_path, monkeypatch)
        _resident(state, "plain", _long_turn("ask", 80))
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (await client.get("/api/chat/slots/plain?limit=50")).json()
            whole = await (await client.get("/api/chat/slots/plain?prompt_above=1")).json()
        assert "prompt_above" not in data
        # The unlimited read is the whole transcript: no page, nothing above it.
        assert "prompt_above" not in whole

    @pytest.mark.asyncio
    async def test_the_prompt_above_is_the_one_before_the_page_not_inside_it(
        self, tmp_path, monkeypatch
    ):
        """A prompt inside the page does not answer for the rows above the page."""
        state = _state(tmp_path, monkeypatch)
        rows = _long_turn("older ask", 60) + _long_turn("newest ask", 10)
        _resident(state, "inpage", rows)
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (await client.get("/api/chat/slots/inpage?limit=30&prompt_above=1")).json()
        assert any(m["content"] == "newest ask" for m in data["messages"])
        assert _above(data)["index"] == 0
        assert _above(data)["message"]["content"] == "older ask"

    @pytest.mark.asyncio
    async def test_short_and_empty_sessions_have_nothing_above(self, tmp_path, monkeypatch):
        state = _state(tmp_path, monkeypatch)
        _resident(state, "short", _long_turn("only ask", 3))
        state.get_or_create_slot("empty")
        async with TestClient(TestServer(_make_app(state))) as client:
            short = await (await client.get("/api/chat/slots/short?limit=50&prompt_above=1")).json()
            empty = await (await client.get("/api/chat/slots/empty?limit=50&prompt_above=1")).json()
        assert short["has_more"] is False
        assert "prompt_above" in short and short["prompt_above"] is None
        assert empty["messages"] == []
        assert "prompt_above" in empty and empty["prompt_above"] is None

    @pytest.mark.asyncio
    async def test_machine_rows_are_not_prompts(self, tmp_path, monkeypatch):
        """Nudges and sub-agent completions under ``user`` never take the banner."""
        state = _state(tmp_path, monkeypatch)
        completion = f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `abc123` (kirocrew) completed\n\nok"
        assert is_subagent_completion_row(completion, None), "fixture must parse"
        rows = [("user", "typed ask"), ("nudge", "[auto-nudge cycle 1]"), ("user", completion)]
        rows += [("assistant", f"step {i}") for i in range(60)]
        _resident(state, "machine", rows)
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (
                await client.get("/api/chat/slots/machine?limit=20&prompt_above=1")
            ).json()
        assert _above(data)["index"] == 0
        assert _above(data)["message"]["content"] == "typed ask"

    @pytest.mark.asyncio
    async def test_older_page_reads_carry_their_own_prompt_above(self, tmp_path, monkeypatch):
        state = _state(tmp_path, monkeypatch)
        rows = _long_turn("ask one", 40) + _long_turn("ask two", 40) + [("assistant", "tail")]
        _resident(state, "older", rows)
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (
                await client.get("/api/chat/slots/older?limit=20&before=60&prompt_above=1")
            ).json()
        assert data["next_before"] == 40
        assert _above(data)["index"] == 0
        assert _above(data)["message"]["content"] == "ask one"

    @pytest.mark.asyncio
    async def test_cursor_read_carries_it_too(self, tmp_path, monkeypatch):
        """The store's newest-page read is a cursor read (``cursor=1``)."""
        state = _state(tmp_path, monkeypatch)
        _resident(state, "cursor", _long_turn("cursor ask", 120))
        async with TestClient(TestServer(_make_app(state))) as client:
            data = await (
                await client.get(
                    "/api/chat/slots/cursor?limit=50&cursor=1&page_bytes=1&prompt_above=1"
                )
            ).json()
        assert data["has_more"] is True
        assert _above(data)["message"]["content"] == "cursor ask"

    @pytest.mark.asyncio
    async def test_durable_prefix_is_scanned_on_disk_without_the_full_reader(
        self, tmp_path, monkeypatch
    ):
        """The prompt is older than the resident window: read page by page from disk."""
        state = _state(tmp_path, monkeypatch)
        name, key = "prefix", "dashboard:prefix"
        log = state.conversation_log
        rows = _long_turn("disk ask", 600)
        for role, content in rows:
            log.append(key, role, content)
        slot = state.get_or_create_slot(name)
        for role, content in rows[-100:]:
            slot.append(role, content)
        slot.drain()
        slot._disk_older_count = len(rows) - 100
        slot._disk_older_durable_count = len(rows) - 100

        def full_read_forbidden(_key):
            raise AssertionError("the prompt scan must not read the whole transcript")

        monkeypatch.setattr(log, "read_messages_chained_full", full_read_forbidden)
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.get(f"/api/chat/slots/{name}?limit=50&prompt_above=1")
            assert resp.status == 200, await resp.text()
            data = await resp.json()
        assert data["next_before"] == len(rows) - 50
        assert _above(data)["index"] == 0
        assert _above(data)["message"]["content"] == "disk ask"


class TestScanBudget:
    def test_scan_stops_after_its_budget(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import prompt_above

        state = _state(tmp_path, monkeypatch)
        key = "dashboard:budget"
        log = state.conversation_log
        log.append(key, "user", "far ask")
        for i in range(30):
            log.append(key, "assistant", f"step {i}")
        assert prompt_above.newest_durable_prompt_before(log, key, 31, budget=31) == (
            0,
            log.read_messages_chained_page(key, limit=1, before=1).messages[0],
        )
        assert prompt_above.newest_durable_prompt_before(log, key, 31, budget=20) is None

    def test_an_unreadable_older_row_costs_the_field_not_the_page(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import prompt_above

        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log

        def broken(*_args, **_kwargs):
            raise ValueError("undecodable row")

        monkeypatch.setattr(log, "read_messages_chained_page", broken)
        assert prompt_above.scan_durable(log, "dashboard:x", 10, budget=10) is None
