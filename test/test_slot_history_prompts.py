"""``/api/chat/slots/{slot}/history/prompts``: the last sent prompts, for the
composer's ↑/↓ recall."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import chat_history_prompts as chp
from kiro_crew.dashboard.chat_utils_display import _prepare_messages
from kiro_crew.history import ConversationLog
from kiro_crew.history_projection_contract import TranscriptPage, TranscriptRevisionChanged

PROMPTS = "/api/chat/slots/{slot}/history/prompts"


class _PagedRows:
    """A stand-in log over fixed rows that counts the rows each page decodes.

    None of its rows is archived: it has no chain, and its archive folder does not
    exist, so the archive count recall asks for is 0.
    """

    _dir = Path(__file__).with_name("no-such-sessions-dir")

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.decoded = 0

    def read_messages_chained_page(self, key, *, limit, before=None, expected_revision=None):
        total = len(self.rows)
        end = total if before is None else max(0, min(before, total))
        start = max(0, end - limit)
        self.decoded += end - start
        return TranscriptPage(self.rows[start:end], total, start, start > 0, ())

    def chained_keys(self, key):
        return []

    def chain_mid_rotation(self, key):
        return False

    def _path(self, key):
        return self._dir / f"{key}.jsonl"


def _user(i: int, content: str, **meta) -> dict:
    return {
        "role": "user",
        "content": content,
        "ts": f"2026-11-01T10:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
        "meta": {"mid": f"m{i}", **meta},
    }


def _agent(i: int) -> dict:
    return {"role": "assistant", "content": f"step {i}", "ts": "2026-11-01T11:00:00+00:00"}


def _app(log, slots: dict, request_app: str = "") -> web.Application:
    @web.middleware
    async def _caller(request, handler):
        if request_app:
            request["app"] = request_app
        return await handler(request)

    app = web.Application(middlewares=[_caller])
    app["state"] = SimpleNamespace(conversation_log=log, _slots=slots)
    app.router.add_get(PROMPTS, chp.api_chat_slot_history_prompts)
    return app


def _slot(key: str) -> SimpleNamespace:
    return SimpleNamespace(key=key, _app="", workspace=None, _history_key=key)


async def _get(app: web.Application, path: str) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(path)
        return resp.status, await resp.json()


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setattr(chp, "slot_history_key", lambda slot: slot.key)


@pytest.mark.asyncio
async def test_prompts_behind_many_agent_rows_are_returned_oldest_first(keyed):
    rows = [_user(0, "first"), _user(1, "second")] + [_agent(i) for i in range(2, 500)]
    app = _app(_PagedRows(rows), {"chat-1": _slot("chat-1")})

    status, body = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == 200
    assert body["prompts"] == [{"text": "first", "id": "m0"}, {"text": "second", "id": "m1"}]


@pytest.mark.asyncio
async def test_a_stored_transcript_answers_its_prompt_with_the_row_ts_id(keyed, tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat-1", "user", "hello", extra_meta={"sendId": "send-1"})
    for i in range(150):
        log.append("chat-1", "assistant", f"step {i}")
    log.append("chat-1", "user", "again")
    stored = log.read_messages("chat-1")[-1]
    app = _app(log, {"chat-1": _slot("chat-1")})

    status, body = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == 200
    assert body["prompts"] == [
        {"text": "hello", "id": "send-1"},
        {"text": "again", "id": f"ts:{stored['ts']}"},
    ]


def test_the_default_limit_keeps_the_newest_prompts():
    log = _PagedRows([_user(i, f"p{i}") for i in range(30)])

    prompts = chp.read_prompts(log, "k", limit=chp.DEFAULT_PROMPTS)

    assert [p["text"] for p in prompts] == [f"p{i}" for i in range(10, 30)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query, count", [("limit=3", 3), ("limit=0", 1), ("limit=9999", chp.MAX_PROMPTS)]
)
async def test_the_limit_is_clamped(keyed, query, count):
    rows = [_user(i, f"p{i}") for i in range(80)]
    app = _app(_PagedRows(rows), {"chat-1": _slot("chat-1")})

    status, body = await _get(app, f"/api/chat/slots/chat-1/history/prompts?{query}")

    assert status == 200
    assert len(body["prompts"]) == count
    assert body["prompts"][-1]["text"] == "p79"


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["-1", "abc"])
async def test_an_unreadable_limit_is_refused(keyed, limit):
    app = _app(_PagedRows([]), {"chat-1": _slot("chat-1")})

    status, body = await _get(app, f"/api/chat/slots/chat-1/history/prompts?limit={limit}")

    assert status == 400
    assert body["code"] == "invalid_query_params"


def test_consecutive_identical_prompts_are_one_entry_with_the_oldest_id():
    log = _PagedRows(
        [_user(0, "a"), _user(1, "go"), _agent(2), _user(3, "go"), _user(4, "go"), _user(5, "b")]
    )

    prompts = chp.read_prompts(log, "k", limit=20)

    assert prompts == [
        {"text": "a", "id": "m0"},
        {"text": "go", "id": "m1"},
        {"text": "b", "id": "m5"},
    ]


def test_a_run_cut_by_the_limit_still_carries_its_oldest_id(monkeypatch):
    monkeypatch.setattr(chp, "SCAN_PAGE_ROWS", 2)
    log = _PagedRows([_user(0, "x"), _user(1, "go"), _user(2, "go"), _user(3, "go")])

    prompts = chp.read_prompts(log, "k", limit=1)

    assert prompts == [{"text": "go", "id": "m1"}]


def test_reading_stops_once_the_prompts_are_found(monkeypatch):
    monkeypatch.setattr(chp, "SCAN_PAGE_ROWS", 10)
    log = _PagedRows([_user(i, f"p{i}") for i in range(1000)])

    chp.read_prompts(log, "k", limit=5)

    assert log.decoded == 10


_ID_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "prompt_history_ids.json").read_text()
)["cases"]


@pytest.mark.parametrize("case", _ID_CASES, ids=[c["name"] for c in _ID_CASES])
def test_the_id_follows_the_composer_meta_id_rules(case):
    # The composer's half of this pin reads the same file
    # (website/src/test/composerPromptHistory.test.ts).
    row = {"meta": case["meta"], **({"ts": case["ts"]} if "ts" in case else {})}
    assert chp.prompt_id(row) == case["id"]


def test_a_prompt_keeps_its_paste_blocks():
    pastes = [{"id": 1, "text": "long paste"}]
    log = _PagedRows([_user(0, "see [ Paste #1 · 1 lines ]", pastes=pastes)])

    prompts = chp.read_prompts(log, "k", limit=20)

    assert prompts == [{"text": "see [ Paste #1 · 1 lines ]", "id": "m0", "pastes": pastes}]


@pytest.mark.asyncio
async def test_an_unknown_slot_is_not_found(keyed):
    app = _app(_PagedRows([]), {})

    status, _ = await _get(app, "/api/chat/slots/nope/history/prompts")

    assert status == 404


@pytest.mark.asyncio
async def test_an_app_that_does_not_own_the_slot_is_refused(keyed):
    app = _app(_PagedRows([_user(0, "hi")]), {"chat-1": _slot("chat-1")}, request_app="other")

    status, _ = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == 404


class _Moving(_PagedRows):
    """Raises ``TranscriptRevisionChanged`` on the first *fails* page reads."""

    def __init__(self, rows: list[dict], fails: int) -> None:
        super().__init__(rows)
        self.fails = fails

    def read_messages_chained_page(self, key, *, limit, before=None, expected_revision=None):
        if limit and self.fails:
            self.fails -= 1
            raise TranscriptRevisionChanged("appended")
        return super().read_messages_chained_page(key, limit=limit, before=before)


@pytest.mark.asyncio
@pytest.mark.parametrize("fails, expected", [(1, 200), (99, 503)])
async def test_a_moved_transcript_is_read_again_then_refused(keyed, fails, expected):
    app = _app(_Moving([_user(0, "hi")], fails), {"chat-1": _slot("chat-1")})

    status, body = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == expected
    if expected == 200:
        assert body["prompts"] == [{"text": "hi", "id": "m0"}]
    else:
        assert body["code"] == "history_unreadable"


class _Unreadable(_PagedRows):
    def read_messages_chained_page(self, key, *, limit, before=None, expected_revision=None):
        raise OSError("disk gone")


@pytest.mark.asyncio
async def test_an_unreadable_transcript_answers_503(keyed):
    app = _app(_Unreadable([]), {"chat-1": _slot("chat-1")})

    status, body = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == 503
    assert body["code"] == "history_unreadable"


def test_a_write_between_page_reads_does_not_void_the_read(monkeypatch, tmp_path):
    monkeypatch.setattr(chp, "SCAN_PAGE_ROWS", 5)
    log = ConversationLog(base_dir=tmp_path)
    log.append("k", "user", "first")
    for i in range(12):
        log.append("k", "assistant", f"step {i}")
    read_page = log.read_messages_chained_page
    pages = 0

    def _read_then_write(key, **kwargs):
        nonlocal pages
        page = read_page(key, **kwargs)
        if kwargs.get("limit"):
            pages += 1
            if pages == 1:
                log.append("k", "assistant", "written mid-read")
        return page

    monkeypatch.setattr(log, "read_messages_chained_page", _read_then_write)

    prompts = chp.read_prompts(log, "k", limit=20)

    assert pages > 1
    assert [p["text"] for p in prompts] == ["first"]


def test_nothing_behind_a_cron_floor_is_recalled():
    rows = [_user(0, "old"), _user(1, "older still"), _user(5, "new")]

    prompts = chp.read_prompts(_PagedRows(rows), "k", limit=20, floor=rows[1]["ts"])

    assert [p["text"] for p in prompts] == ["new"]


def test_the_row_budget_bounds_the_walk(monkeypatch, caplog):
    monkeypatch.setattr(chp, "SCAN_PAGE_ROWS", 4)
    monkeypatch.setattr(chp, "PROMPT_ABOVE_SCAN_ROWS", 10)
    log = _PagedRows(
        [_user(0, "far back")] + [_agent(i) for i in range(1, 20)] + [_user(20, "near")]
    )

    with caplog.at_level(logging.DEBUG, logger=chp.__name__):
        prompts = chp.read_prompts(log, "k", limit=20)

    assert [p["text"] for p in prompts] == ["near"]
    assert log.decoded <= 10
    assert "stopped at the row budget: 10 rows scanned" in caplog.text


_ENVELOPE = "[Subagent completion event]\nAgent `w-triage-3` \u2705\nTask: sweep\n\nSwept 2 issues."


@pytest.mark.asyncio
@pytest.mark.parametrize("member, expected", [(False, ["hi", _ENVELOPE]), (True, ["hi"])])
async def test_a_bot_chat_recalls_only_speech(keyed, monkeypatch, member, expected):
    monkeypatch.setattr(chp, "is_member_thread", lambda slot: member)
    app = _app(_PagedRows([_user(0, "hi"), _user(1, _ENVELOPE)]), {"chat-1": _slot("chat-1")})

    status, body = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == 200
    assert [p["text"] for p in body["prompts"]] == expected


def test_a_structured_prompt_reads_as_the_row_shows_it():
    row = _user(0, "")
    row["content"] = [{"type": "text", "text": "look"}, {"type": "image", "source": "x"}]
    shown = _prepare_messages([dict(row)], False, live_child="", workspace=None)[0]["content"]

    prompts = chp.read_prompts(_PagedRows([row]), "k", limit=20)

    assert prompts == [{"text": shown, "id": "m0"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner", "caller", "expected"),
    [("", "other", 404), ("notes", "other", 404), ("notes", "notes", 200), ("notes", "", 200)],
)
async def test_prompts_admit_exactly_the_callers_search_admits(keyed, owner, caller, expected):
    # Same four callers as test_slot_history_search's counts/search matrix.
    log = _PagedRows([_user(0, "hi")])
    slot = _slot("chat-1")
    slot._app = owner
    app = _app(log, {"chat-1": slot}, request_app=caller)

    status, body = await _get(app, "/api/chat/slots/chat-1/history/prompts")

    assert status == expected
    if expected == 404:
        assert log.decoded == 0
        assert "prompts" not in body
    else:
        assert body["prompts"] == [{"text": "hi", "id": "m0"}]
