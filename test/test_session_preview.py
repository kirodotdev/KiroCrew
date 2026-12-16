"""``GET /api/sessions/{key}/preview`` reads a closed session without reopening it.

``POST /api/chat/slots/{slot}/resume`` clears the transcript's ``closed`` flag and
publishes a live tab, so the Older Sessions preview reads this route instead.
Pinned here:

* the answer is ``{key, title, messages, has_more}``: the newest page, rendered
  through ``_prepare_messages``, with the title display-redacted;
* the read writes nothing: the ``closed`` flag, the transcript bytes and the slot
  table are as they were;
* the page is the newest rows of the live chain, read as one indexed page: rows
  size rotation archived are never read, so a rotated transcript shows its live
  rows and ``has_more`` is true while the archive holds older ones. When a later
  member of a compaction chain rotated, the page is cut at that member's first
  live row, so the live rows before it, which precede its archived rows, are not
  shown as if nothing sat between them;
* a ``cron_<job>`` transcript's display floor hides the rows at or before it, as
  Resume does, and ``has_more`` is false once the page meets the floor, which a
  page with no hidden row decides from the one row before it;
* no whole-transcript or rotate-segment read happens on any of those paths;
* a row the indexed reader cannot frame answers the corpus 503 ``history_corpus_unreadable``;
* metadata and rows come from one transcript revision: a write between the probe
  and the page read answers the retryable 503
  ``transcript_changed``, with no retry inside the request;
* a delete during the read answers a retryable 503 and the next read 404;
* no conversation log is 400 ``no_conversation_log``, a missing key is 404;
* ``GET /api/sessions/{key}`` keeps its bare message array.

The owner-only and app-token refusals are pinned with the real token middleware
in ``test_dashboard_owner_gate_history_kb_tasks`` and ``test_app_route_trust_gate``.
"""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from off_loop_helpers import off_loop

from kiro_crew import history
from kiro_crew.dashboard.display_floor import DISPLAY_FLOOR_KEY
from kiro_crew.dashboard.handlers import sessions as sessions_handlers
from kiro_crew.dashboard.handlers.sessions_parts import history_reads
from kiro_crew.history_projection import TranscriptRevisionChanged
from kiro_crew.history_projection_reads import TranscriptReadProjection
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

KEY = "dashboard:old-review"
URL = f"/api/sessions/{KEY}/preview"


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


def _preview_app(state) -> web.Application:
    """The guarded handlers behind a middleware that marks the caller as the owner's dashboard."""

    @web.middleware
    async def _owner(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        return await handler(request)

    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_get("/api/sessions/{key}", sessions_handlers.api_session_detail)
    app.router.add_get("/api/sessions/{key}/preview", sessions_handlers.api_session_preview)
    return app


async def _get(state, url: str = URL) -> tuple[int, object]:
    async with TestClient(TestServer(_preview_app(state))) as client:
        resp = await client.get(url)
        return resp.status, await resp.json()


def _closed_session(state, *, rows: int = 2) -> None:
    log = state.conversation_log
    for i in range(rows):
        log.append(KEY, "user" if i % 2 == 0 else "assistant", f"row-{i}")
    log.update_metadata(KEY, {"closed": True, "title": "Old review"})


def _archive(state, contents: list[str], reason: str = "rotate", *, key: str = KEY) -> None:
    """Archive *contents* as a segment of *key*'s transcript with *reason*."""
    lines = [
        json.dumps(
            {
                "role": "user" if i % 2 == 0 else "assistant",
                "content": c,
                "ts": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}",
            }
        )
        + "\n"
        for i, c in enumerate(contents)
    ]
    history._archive_lines(key, lines, reason, state.conversation_log._dir)


def _contents(body) -> list[str]:
    return [m["content"] for m in body["messages"]]


@pytest.mark.asyncio
async def test_preview_returns_the_page_and_writes_nothing(state):
    off_loop(_closed_session, state)
    log = state.conversation_log
    before = log._path(KEY).read_bytes()

    status, body = await _get(state)

    assert status == 200
    assert body["key"] == KEY
    assert body["title"] == "Old review"
    assert _contents(body) == ["row-0", "row-1"]
    assert body["has_more"] is False
    assert log.get_metadata(KEY).get("closed") is True
    assert log._path(KEY).read_bytes() == before
    assert state._slots == {}


@pytest.mark.asyncio
async def test_detail_route_keeps_its_bare_message_array(state):
    """The hub's crew read and an owning app depend on the array, so it does not change."""
    off_loop(_closed_session, state)

    status, body = await _get(state, f"/api/sessions/{KEY}")

    assert status == 200
    assert isinstance(body, list)
    assert [m["content"] for m in body] == ["row-0", "row-1"]


@pytest.mark.asyncio
async def test_preview_pages_to_the_newest_rows(state, monkeypatch):
    monkeypatch.setattr(history_reads, "SESSION_PREVIEW_LIMIT", 3)
    off_loop(_closed_session, state, rows=5)

    status, body = await _get(state)

    assert status == 200
    assert _contents(body) == ["row-2", "row-3", "row-4"]
    assert body["has_more"] is True


@pytest.mark.asyncio
async def test_a_rotated_transcript_shows_its_live_rows_and_offers_the_archive(state):
    """Archived rows are not read: the page is the live rows, and older rows are left."""
    off_loop(_closed_session, state)
    off_loop(_archive, state, ["archived-0", "archived-1", "archived-2"])

    status, body = await _get(state)

    assert status == 200
    assert _contents(body) == ["row-0", "row-1"]
    assert body["has_more"] is True


CHAIN_HEAD = "dashboard:chat-1-100"
CHAIN_TAIL = "dashboard:chat-2-200"


def _chain_with_a_rotated_later_member(state) -> None:
    """Two keys under one ``tab_id``; the later one has rows size rotation archived."""
    log = state.conversation_log
    for key, prefix in ((CHAIN_HEAD, "A"), (CHAIN_TAIL, "B")):
        log.append(key, "user", f"{prefix}-live-0", tab_id="tab-mid")
        log.append(key, "assistant", f"{prefix}-live-1", tab_id="tab-mid")
    _archive(state, ["B-arch-0", "B-arch-1"], key=CHAIN_TAIL)


@pytest.mark.asyncio
async def test_a_rotated_later_chain_member_cuts_the_page_at_its_first_live_row(state):
    """``A-live`` sits before ``B-arch`` in the corpus, so a live page must not show it as adjacent."""
    off_loop(_chain_with_a_rotated_later_member, state)
    assert off_loop(state.conversation_log.chain_mid_rotation, CHAIN_TAIL) is True

    status, body = await _get(state, f"/api/sessions/{CHAIN_TAIL}/preview")

    assert status == 200
    assert _contents(body) == ["B-live-0", "B-live-1"]
    assert body["has_more"] is True


@pytest.mark.asyncio
async def test_a_chain_whose_later_member_did_not_rotate_keeps_the_whole_live_page(state):
    """Only the first member rotated, so its archive is a prefix and nothing is cut."""
    log = state.conversation_log
    for key, prefix in ((CHAIN_HEAD, "A"), (CHAIN_TAIL, "B")):
        off_loop(log.append, key, "user", f"{prefix}-live-0", tab_id="tab-mid")
    off_loop(_archive, state, ["A-arch-0"], key=CHAIN_HEAD)

    status, body = await _get(state, f"/api/sessions/{CHAIN_TAIL}/preview")

    assert status == 200
    assert _contents(body) == ["A-live-0", "B-live-0"]
    assert body["has_more"] is True


CRON_JOB = "report1"
#: The file stem of ``cron:<job>``, which the Older Sessions row and its preview carry.
CRON_STEM = f"cron_{CRON_JOB}"


def _cron_ts(i: int) -> str:
    return f"2026-11-01T00:00:{i:02d}.000000+00:00"


def _cron_transcript_with_a_floor(state, *, rows: int, floor: int) -> None:
    """A closed ``cron:<job>`` transcript of *rows* rows whose floor is row *floor*'s ``ts``.

    A fresh reopen (``cron_inject.start_fresh_cron_tab``) writes the floor on the
    metadata line, so Resume hides rows ``0`` to *floor* and keeps the rows on disk.
    """
    meta = {"_type": "metadata", "closed": True, DISPLAY_FLOOR_KEY: _cron_ts(floor)}
    lines = [json.dumps(meta)]
    lines += [
        json.dumps(
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}", "ts": _cron_ts(i)}
        )
        for i in range(rows)
    ]
    path = state.conversation_log._path(f"cron:{CRON_JOB}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.asyncio
async def test_a_display_floor_inside_the_page_hides_the_rows_at_or_before_it(state, monkeypatch):
    """Earlier runs' rows that Resume hides do not show, and nothing older is offered."""
    monkeypatch.setattr(history_reads, "SESSION_PREVIEW_LIMIT", 4)
    off_loop(_cron_transcript_with_a_floor, state, rows=6, floor=3)

    status, body = await _get(state, f"/api/sessions/{CRON_STEM}/preview")

    assert status == 200
    assert _contents(body) == ["m4", "m5"]
    assert body["has_more"] is False


@pytest.mark.asyncio
async def test_a_floor_written_after_the_page_read_does_not_clip_that_page(state, monkeypatch):
    """A fresh run that moves the floor after the page read leaves that page as read.

    The floor comes from the metadata read at the probe, so the page and the floor
    describe one moment. Re-reading it after the page would clip the old page with
    the new floor and answer 200 with no rows.
    """
    monkeypatch.setattr(history_reads, "SESSION_PREVIEW_LIMIT", 4)
    off_loop(_cron_transcript_with_a_floor, state, rows=6, floor=3)
    log = state.conversation_log
    key = f"cron:{CRON_JOB}"
    real_read = log.read_messages_chained_page

    def move_the_floor_after_the_page(read_key, **kwargs):
        page = real_read(read_key, **kwargs)
        if kwargs.get("limit") == 4:
            log.update_metadata(key, {DISPLAY_FLOOR_KEY: _cron_ts(5)})
            log.append(key, "assistant", "row-after-race")
        return page

    monkeypatch.setattr(log, "read_messages_chained_page", move_the_floor_after_the_page)

    status, body = await _get(state, f"/api/sessions/{CRON_STEM}/preview")

    assert status == 200
    assert _contents(body) == ["m4", "m5"]
    assert body["has_more"] is False


@pytest.mark.asyncio
async def test_a_page_that_starts_at_the_display_floor_offers_nothing_older(state, monkeypatch):
    """The floor hides every row before the page and none on it, so ``has_more`` is false."""
    monkeypatch.setattr(history_reads, "SESSION_PREVIEW_LIMIT", 3)
    off_loop(_cron_transcript_with_a_floor, state, rows=6, floor=2)

    status, body = await _get(state, f"/api/sessions/{CRON_STEM}/preview")

    assert status == 200
    assert _contents(body) == ["m3", "m4", "m5"]
    assert body["has_more"] is False


@pytest.mark.asyncio
async def test_a_page_whose_previous_row_is_not_hidden_offers_older_rows(state, monkeypatch):
    """The floor hides row 0 only, so the row before the page shows and older rows exist."""
    monkeypatch.setattr(history_reads, "SESSION_PREVIEW_LIMIT", 3)
    off_loop(_cron_transcript_with_a_floor, state, rows=6, floor=0)
    calls = _forbid_whole_reads(monkeypatch)

    status, body = await _get(state, f"/api/sessions/{CRON_STEM}/preview")

    assert calls == []
    assert status == 200
    assert _contents(body) == ["m3", "m4", "m5"]
    assert body["has_more"] is True


@pytest.mark.asyncio
async def test_an_unlistable_archive_says_retry(state, monkeypatch):
    """Whether older rows exist is unknown, so no page is served as if it were whole."""
    off_loop(_closed_session, state)

    def unlistable(*_a, **_kw):
        raise OSError("archive directory could not be enumerated")

    monkeypatch.setattr("kiro_crew.history_archive_text.rotated_segment_paths", unlistable)

    status, body = await _get(state)

    assert status == 503
    assert body["code"] == "history_corpus_unreadable"


def _append_raw_line_separator_row(state) -> None:
    """Append a row whose JSON string holds a raw U+2028.

    ``json.dumps(ensure_ascii=False)`` leaves U+2028 unescaped, so the line is one
    record to a newline-framed reader and two fragments to the full reader's
    ``str.splitlines()``. The indexed page reader, its ``limit=0`` probe included,
    refuses it with ``SplitlinesBoundaryRecord``.
    """
    row = {"role": "assistant", "content": "imported\u2028text", "ts": "2026-01-01T00:00:09"}
    with open(state.conversation_log._path(KEY), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


@pytest.mark.asyncio
async def test_an_unframeable_row_says_the_corpus_is_unreadable(state):
    """The indexed reader refuses the row on every read, so no page is served.

    The preview has no full-reader fallback: the refusal answers the corpus 503,
    and the dialog keeps Resume, whose slot detail read has one.
    """
    off_loop(_closed_session, state)
    _append_raw_line_separator_row(state)
    off_loop(state.conversation_log.append, KEY, "user", "after")

    status, body = await _get(state)

    assert status == 503
    assert body["code"] == "history_corpus_unreadable"
    assert state.conversation_log.get_metadata(KEY)["closed"] is True


@pytest.mark.asyncio
async def test_rows_go_through_the_display_render(state, monkeypatch):
    """Rows reach the client through ``_prepare_messages``, as a resumed tab's do."""
    off_loop(_closed_session, state)
    off_loop(state.conversation_log.update_metadata, KEY, {"workspace": "/work"})
    seen: dict = {}

    def fake_prepare(messages, running, *, live_child, workspace=None):
        seen.update(running=running, live_child=live_child, rows=len(messages), workspace=workspace)
        return [{"role": m["role"], "content": "rendered"} for m in messages]

    monkeypatch.setattr("kiro_crew.dashboard.chat_utils._prepare_messages", fake_prepare)

    status, body = await _get(state)

    assert status == 200
    assert _contents(body) == ["rendered", "rendered"]
    assert seen == {"running": False, "live_child": "", "rows": 2, "workspace": "/work"}


@pytest.mark.asyncio
async def test_the_title_carries_the_display_redaction(state):
    off_loop(_closed_session, state)
    off_loop(
        state.conversation_log.update_metadata, KEY, {"title": f"debug {SAMPLE_SLACK_BOT_TOKEN}"}
    )

    status, body = await _get(state)

    assert status == 200
    assert SAMPLE_SLACK_BOT_TOKEN not in body["title"]
    assert body["title"].startswith("debug ")


@pytest.mark.asyncio
async def test_a_write_between_the_probe_and_the_page_says_retry(state, monkeypatch):
    """The page read carries the probe's revision, so a write after the probe is refused.

    The write renames the session and appends a row after the metadata read. A page
    read without ``expected_revision`` would answer 200 with the new row under the
    old title; with it the request answers the retryable 503 and does not read again.
    """
    off_loop(_closed_session, state)
    log = state.conversation_log
    real_read = log.read_messages_chained_page
    page_reads: list[int] = []

    def write_before_the_page(key, **kwargs):
        if kwargs.get("limit"):
            page_reads.append(kwargs["limit"])
            log.update_metadata(KEY, {"title": "Renamed review"})
            log.append(KEY, "assistant", "row-after-race")
        return real_read(key, **kwargs)

    monkeypatch.setattr(log, "read_messages_chained_page", write_before_the_page)

    status, body = await _get(state)

    assert page_reads == [history_reads.SESSION_PREVIEW_LIMIT]
    assert status == 503
    assert body == {"error": "transcript changed while reading", "code": "transcript_changed"}


@pytest.mark.asyncio
async def test_a_torn_page_read_says_retry(state, monkeypatch):
    off_loop(_closed_session, state)

    def torn(*_a, **_kw):
        raise TranscriptRevisionChanged("changed")

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_page", torn)

    status, body = await _get(state)

    assert status == 503
    assert body["code"] == "transcript_changed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    ["invalid-utf8", "json-depth", "value-error"],
)
async def test_an_undecodable_row_says_retry(state, monkeypatch, failure):
    off_loop(_closed_session, state)
    errors = {
        "invalid-utf8": lambda: UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"),
        "json-depth": lambda: RecursionError("maximum recursion depth exceeded"),
        "value-error": lambda: ValueError("integer string conversion limit exceeded"),
    }

    def undecodable(*_a, **_kw):
        raise errors[failure]()

    monkeypatch.setattr(state.conversation_log, "read_messages_chained_page", undecodable)

    status, body = await _get(state)

    assert status == 503
    assert body["code"] == "history_corpus_unreadable"


@pytest.mark.asyncio
async def test_a_missing_session_is_404_and_creates_nothing(state):
    status, body = await _get(state, "/api/sessions/dashboard:nope/preview")

    assert status == 404
    assert body["code"] == "session_not_found"
    assert not state.conversation_log.has_log("dashboard:nope")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "how, code",
    [("unlink-then-read", "transcript_changed"), ("reader-raises", "history_corpus_unreadable")],
)
async def test_a_delete_during_the_read_says_retry_and_the_retry_is_404(
    state, monkeypatch, how, code
):
    """A delete during the read is a retryable 503; Try again then finds no transcript."""
    off_loop(_closed_session, state)
    log = state.conversation_log
    real_read = log.read_messages_chained_page

    def deleted_during_the_read(key, **kwargs):
        if kwargs.get("limit"):
            log._path(KEY).unlink()
            if how == "reader-raises":
                raise FileNotFoundError(KEY)
        return real_read(key, **kwargs)

    monkeypatch.setattr(log, "read_messages_chained_page", deleted_during_the_read)

    status, body = await _get(state)
    assert (status, body["code"]) == (503, code)

    status, body = await _get(state)
    assert (status, body["code"]) == (404, "session_not_found")


@pytest.mark.asyncio
async def test_a_delete_before_the_probe_is_404_not_an_empty_preview(state, monkeypatch):
    """A delete after the existence check reads as an empty, stable chain; it is still 404."""
    off_loop(_closed_session, state)
    log = state.conversation_log
    real_has_log = log.has_log
    calls = []

    def deleted_after_the_check(key):
        found = real_has_log(key)
        if not calls:
            log._path(KEY).unlink()
        calls.append(key)
        return found

    monkeypatch.setattr(log, "has_log", deleted_after_the_check)

    status, body = await _get(state)

    assert (status, body["code"]) == (404, "session_not_found")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_no_conversation_log_is_400(state):
    state.conversation_log = None

    status, body = await _get(state)

    assert status == 400
    assert body == {"error": "no conversation log", "code": "no_conversation_log"}


def _forbid_whole_reads(monkeypatch) -> list[str]:
    """Make every whole-transcript and rotate-segment reader raise; the list records each call.

    A caller may swallow the raise (the display floor's hidden-row count does), so a
    test asserts the list stays empty as well.
    """
    calls: list[str] = []

    def forbidden(*_a, **_kw):
        calls.append("whole read")
        raise AssertionError("the preview opened more than the live page")

    names = ("read_messages_chained_full", "read_messages", "read_rotated_messages")
    for owner in (history.ConversationLog, TranscriptReadProjection):
        for name in names:
            monkeypatch.setattr(owner, name, forbidden)
    monkeypatch.setattr("kiro_crew.history_archive_text._segment_rows", forbidden)
    return calls


@pytest.mark.asyncio
async def test_no_preview_path_reads_the_whole_transcript_or_a_segment(state, monkeypatch):
    """Rotated, mid-chain and floor previews still answer from the live page alone."""
    off_loop(_closed_session, state)
    off_loop(_archive, state, ["archived-0", "archived-1"])
    off_loop(_chain_with_a_rotated_later_member, state)
    off_loop(_cron_transcript_with_a_floor, state, rows=6, floor=2)
    monkeypatch.setattr(history_reads, "SESSION_PREVIEW_LIMIT", 3)
    calls = _forbid_whole_reads(monkeypatch)

    rotated = await _get(state)
    mid_chain = await _get(state, f"/api/sessions/{CHAIN_TAIL}/preview")
    floored = await _get(state, f"/api/sessions/{CRON_STEM}/preview")

    assert calls == []
    assert rotated[0] == mid_chain[0] == floored[0] == 200
    assert _contents(rotated[1]) == ["row-0", "row-1"] and rotated[1]["has_more"] is True
    assert _contents(mid_chain[1]) == ["B-live-0", "B-live-1"] and mid_chain[1]["has_more"] is True
    assert _contents(floored[1]) == ["m3", "m4", "m5"] and floored[1]["has_more"] is False
