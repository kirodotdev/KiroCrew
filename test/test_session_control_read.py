"""Reading another session's transcript through ``session_control.read_messages``.

Covers the cursor contract (positions count the durable prefix; an unservable
``since`` gets a 409 ``cursor_unavailable``), the ``limit`` tail read, redaction
before truncation at ``MAX_READ_CONTENT_CHARS``, a reply that fits the tool cut, and a
watched reply that reaches the wake judge with its key replaced and its other words kept
with the redaction setting off inside a chat turn's seam.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _peer_target,
    _slot,
)
from test_decisions_redaction_seam import (
    ADDRESS,
    ASSIGNMENT,
    BEARER,
    IN_ADDRESS,
    PASSWORD,
    TOKEN,
    chat_turn_with_redaction_off,
)
from test_gateway_nudge_wiring import _loop, _orchestrator, _wire

from kiro_crew.dashboard import session_control as sc
from kiro_crew.decisions.points import nudge_wake
from kiro_crew.mcp_dashboard_session_runs import _run_session_read_message
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.validation import MAX_RESPONSE_LEN, sanitize_response, sanitize_string

# ── Reading: cursor semantics ────────────────────────────────────────────────


def test_completion_markers_never_advance_the_cursor(tmp_path):
    """``done`` rows are appended but never persisted, so counting them drifts.

    Rehydration cannot reproduce such a position, so ``since=total`` would skip real
    messages after a restart.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("assistant", "the answer", "msg msg-a")
    target.append("done", "", "done")

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert out["total"] == 1, "a done marker must not count toward the cursor"
    assert [m["role"] for m in out["messages"]] == ["assistant"]


def test_a_cursor_past_the_end_is_refused_rather_than_clamped(tmp_path):
    """A shrunk transcript must not silently drop the rows that replaced the old tail.

    Rewind and regenerate move ``total`` backwards; clamping the old cursor to it
    would silently skip every replacement row.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for n in range(4):
        target.append("user", f"m{n}", "msg msg-u")

    with pytest.raises(sc.SessionControlError) as exc:
        sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", since=99)

    assert exc.value.code == "cursor_unavailable"
    assert exc.value.status == 409


def test_a_credential_at_the_truncation_boundary_is_still_redacted(tmp_path):
    """Redaction runs over the whole message, then the slice happens.

    Truncating first would cut the secret into a prefix the scanner does not match.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    secret = github_classic(seed=140)  # a ghp_ without a valid checksum is no token
    # Straddle the boundary: only the first 10 chars of the secret survive a
    # naive slice, and a 10-char fragment does not match the credential
    # scanner — so it is exactly what leaks when the order is wrong.
    filler = (
        "x" * (sc.MAX_READ_CONTENT_CHARS - 11) + " "
    )  # a blank: a token glued to a letter is no token by its format
    surviving_fragment = secret[:10]
    target.append("assistant", filler + secret, "msg msg-a")

    row = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")["messages"][0]

    assert (
        surviving_fragment not in row["content"]
    ), "a truncated credential prefix escaped redaction"
    assert row["truncated"] is True


#: A watched reply holding a value the reader replaces, and the words around it.
_WATCHED_HEAD = "DONE: the deploy finished, signed in with"
_WATCHED_TAIL = "and every check is green"
_WATCHED_VALUES = pytest.mark.parametrize(
    "value",
    [BEARER, ASSIGNMENT, ADDRESS],
    ids=["bearer-jwt", "password-assignment", "key-in-an-address"],
)


@_WATCHED_VALUES
@pytest.mark.asyncio
async def test_a_watching_loop_sends_the_reply_with_the_key_replaced_with_redaction_off(
    tmp_path, value
):
    """The wake judge's read of a watched session replaces keys whatever the setting says.

    A tick armed at a chat turn's end runs in that turn's context, inside its ``chat``
    seam, where the reader's credential pass stands down with the redaction setting off.
    The decision model is not the owner, so the loop's own read runs that pass in full:
    the reply reaches the judge with the value replaced and its other words kept, rather
    than holding the raw value the judge's screen then drops, which fires the tick.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("assistant", f"{_WATCHED_HEAD} {value} {_WATCHED_TAIL}", "msg msg-a")
    orch = _orchestrator()
    orch.dashboard_state = state
    wired = await _wire(orch)

    with chat_turn_with_redaction_off():
        evidence, dropped, _cursors = await wired.service_kwargs["collect_judge_evidence"](
            _loop(_key(caller)), ["chat-2"]
        )
        bounds: dict = {}
        sent = nudge_wake.build_state("keep checking", evidence=evidence, trace=bounds)

    assert dropped == 0, "the watched session was not read"
    scrubbed = (bounds["scrubbed"], bounds["scrubbed_fresh"])
    assert scrubbed == (0, 0), "the reply was dropped instead of sent with the value replaced"
    [item] = sent["since_last_tick"]
    assert not [raw for raw in (TOKEN, PASSWORD, IN_ADDRESS) if raw in item["text"]]
    assert item["text"].startswith(_WATCHED_HEAD)
    assert item["text"].endswith(_WATCHED_TAIL)
    assert "REDACTED" in item["text"], "replaced, as the consent copy says, not cut out"


def test_the_cursor_stops_before_the_streaming_tail(tmp_path):
    """Chunk rows are deleted when the segment flushes, so the cursor skips them.

    Counting them inflates ``total``, and after the flush the next ``since=total`` read
    misses the finished reply.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("user", "go", "msg msg-u")
    for piece in ("par", "tial", " reply"):
        target.append("chunk", piece, "")

    mid = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert mid["total"] == 1, "streaming chunks must not advance the cursor"
    assert [m["role"] for m in mid["messages"]] == ["user"]
    assert mid["streaming"] is True

    # Stand in for _flush_segment: drop the trailing chunk run, append the real
    # assistant message in its place.
    del target.messages[1:]
    target.append("assistant", "partial reply", "msg msg-a")

    after = sc.read_messages(
        state, caller_session_key=_key(caller), target="chat-2", since=mid["total"]
    )

    assert [m["content"] for m in after["messages"]] == ["partial reply"]
    assert "streaming" not in after


# ── Reading ──────────────────────────────────────────────────────────────────


def test_read_returns_the_tail_with_a_total_to_poll_from(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for i in range(5):
        target.append("assistant", f"line {i}", "msg msg-a")

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", limit=2)

    assert out["total"] == 5
    assert [m["content"] for m in out["messages"]] == ["line 3", "line 4"]
    assert [m["index"] for m in out["messages"]] == [3, 4]
    assert out["running"] is False


def test_read_reports_a_workflow_owned_by_an_idle_target(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target_key = _key(target)
    state.workflow_service = SimpleNamespace(
        registry=SimpleNamespace(has_pending_work_for=lambda key: key == target_key)
    )

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert out["running"] is True
    assert out["activity"] == ["workflow"]


def test_read_since_returns_only_what_arrived_after(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for i in range(3):
        target.append("assistant", f"old {i}", "msg msg-a")
    first = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")
    target.append("assistant", "brand new", "msg msg-a")

    second = sc.read_messages(
        state, caller_session_key=_key(caller), target="chat-2", since=first["total"]
    )

    assert [m["content"] for m in second["messages"]] == ["brand new"]


def test_a_stale_cursor_after_a_shrink_is_recoverable(tmp_path):
    """A compacted transcript shrinks; the poller must be able to SEE what replaced it.

    Clamping would answer "nothing new" and skip the replacement rows for good.
    Refusing sends the caller to a tail read, which returns them.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("assistant", "what replaced the old tail", "msg msg-a")

    with pytest.raises(sc.SessionControlError) as exc:
        sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", since=999)
    assert exc.value.code == "cursor_unavailable"

    # The refusal names the fallback, and the fallback shows the replacement row.
    recovered = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")
    assert [m["content"] for m in recovered["messages"]] == ["what replaced the old tail"]

    # A cursor exactly AT the end is not stale -- it is an up-to-date poller.
    caught_up = sc.read_messages(
        state, caller_session_key=_key(caller), target="chat-2", since=recovered["total"]
    )
    assert caught_up["messages"] == []


def test_read_truncates_a_huge_message_and_says_so(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("assistant", "y" * (sc.MAX_READ_CONTENT_CHARS + 500), "msg msg-a")

    row = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")["messages"][0]

    assert row["truncated"] is True
    assert len(row["content"]) <= sc.MAX_READ_CONTENT_CHARS


def test_read_rejects_an_out_of_range_limit(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    _slot(state, "chat-2")
    with pytest.raises(sc.SessionControlError):
        sc.read_messages(
            state,
            caller_session_key=_key(caller),
            target="chat-2",
            limit=sc.MAX_READ_MESSAGES + 1,
        )


# ── Reading: the reply fits the tool cut ─────────────────────────────────────


_ROW_LINE = re.compile(r"\[(\d+)\] ")
_CURSOR_LINE = re.compile(r"Pass since=(\d+) ")


def _long_rows_target(tmp_path, rows: int, fill: str = "x"):
    """A caller and a target holding *rows* replies, each past the per-row cap."""
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for n in range(rows):
        target.append("assistant", f"r{n} " + fill * sc.MAX_READ_CONTENT_CHARS, "msg msg-a")
    return state, caller


def _tool_reply(resp: dict, **args) -> str:
    """The text ``session_read_message`` renders for *resp*."""
    ctx = SimpleNamespace(client=SimpleNamespace(get=lambda *_a, **_k: resp), caller_key="chat-1")
    return _run_session_read_message({"target": "chat-2", **args}, ctx)


def _as_sent(text: str) -> tuple[list[int], int]:
    """The row positions and the cursor a caller gets once the reply is sanitized and cut."""
    assert len(sanitize_string(text)) <= MAX_RESPONSE_LEN, "the tool-reply cut tore the read"
    lines = sanitize_response(text).splitlines()
    cursor = _CURSOR_LINE.match(lines[-1])
    assert cursor, "the cursor line arrives"
    rows = [int(m.group(1)) for line in lines[1:-1] if (m := _ROW_LINE.match(line))]
    return rows, int(cursor.group(1))


# U+0344 is one character in the transcript and two once the reply is NFC-normalized.
@pytest.mark.parametrize("fill", ["x", "\u0344"], ids=["ascii", "nfc-lengthened"])
def test_an_oversized_tail_read_keeps_the_newest_rows_and_the_cursor(tmp_path, fill):
    """The tool cut keeps the head, so an oversized reply lost its newest rows and cursor."""
    limit = sc.MAX_READ_MESSAGES
    assert limit * sc.MAX_READ_CONTENT_CHARS > MAX_RESPONSE_LEN, "the read must overflow"
    state, caller = _long_rows_target(tmp_path, limit, fill)

    resp = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", limit=limit)
    rows, cursor = _as_sent(_tool_reply(resp, limit=limit))

    assert 0 < len(rows) < limit
    assert rows == list(range(resp["total"] - len(rows), resp["total"])), "the newest rows stay"
    assert cursor == resp["next_since"] == resp["total"]


def test_an_oversized_since_read_pages_on_through_every_row_once(tmp_path):
    """A ``since`` read keeps its oldest rows, and its cursor resumes at the first left out."""
    limit = sc.MAX_READ_MESSAGES
    state, caller = _long_rows_target(tmp_path, limit)

    seen: list[int] = []
    since = 0
    pages = 0
    while pages <= limit:
        resp = sc.read_messages(
            state, caller_session_key=_key(caller), target="chat-2", limit=limit, since=since
        )
        rows, since = _as_sent(_tool_reply(resp, limit=limit, since=since))
        if not rows:
            break
        seen += rows
        pages += 1

    assert seen == list(range(resp["total"])), "every row read once, in order"
    assert pages > 1, "the oversized read was split across pages"


def test_a_default_read_of_full_rows_still_returns_every_row(tmp_path):
    """Only a reply the tool cut would tear loses rows."""
    limit = sc.DEFAULT_READ_MESSAGES
    state, caller = _long_rows_target(tmp_path, limit)

    resp = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", limit=limit)

    assert _as_sent(_tool_reply(resp, limit=limit)) == (list(range(limit)), limit)


def _edge_read(pad: int) -> dict:
    """A read whose rows NFC shortens (``e`` + U+0301) and whose private-use pad does not."""
    rows = [
        {"index": n, "role": "assistant", "content": "e\u0301" * 1000 + "\ue000" * 1000}
        for n in range(45)
    ]
    rows[-1]["content"] += "\ue000" * pad
    return {"target": "chat-2", "title": "edge", "total": 45, "next_since": 45, "messages": rows}


def test_the_fit_is_measured_on_the_sanitized_reply_at_the_cut_edge():
    """Raw length overstates these rows, so only the sanitized size says what the cut keeps."""
    pad = MAX_RESPONSE_LEN - len(sanitize_string(_tool_reply(_edge_read(0))))
    at_edge = _tool_reply(_edge_read(pad))
    assert len(at_edge) > MAX_RESPONSE_LEN, "the raw reply must pass the cap"

    assert _as_sent(at_edge) == (list(range(45)), 45), "a reply the cut keeps whole is unchanged"
    past, cursor = _as_sent(_tool_reply(_edge_read(pad + 1)))
    assert 0 < len(past) < 45 and past[-1] == 44 and cursor == 45


def test_the_read_cursor_is_absolute_across_a_trimmed_window(tmp_path):
    """Window length freezes at the retention cap; `total` and the indexes must not.

    `len(slot.messages)` would freeze at the cap, and `_disk_older_count` would shift
    every position by the trimmed transient rows (here: 20).
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for i in range(3):
        target.append("assistant", f"live {i}", "msg msg-a")
    # Stand in for the trim: 5,000 rows aged into the frozen prefix, of which
    # 20 were transient (never returned by a durable read).
    target._disk_older_count = 5000
    target._disk_older_durable_count = 4980

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert out["total"] == 4983, "total must count the DURABLE frozen prefix + the window"
    assert [m["index"] for m in out["messages"]] == [4980, 4981, 4982]
    # Positions are durable-only on both sides of the trim boundary, so the
    # cursor stays exact and is still offered on a trimmed session.
    assert out["next_since"] == 4983
    assert "cursor_exact" not in out, "an exact cursor needs no caveat"


def test_cursor_pagination_stays_exact_once_rows_have_been_trimmed(tmp_path):
    """Two consecutive `since` pages on a trimmed session never overlap.

    `_disk_older_count` also counts trimmed transient rows, so basing positions on it
    shifts them and a `since` page re-serves rows; the durable-only counter is used.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for i in range(4):
        target.append("assistant", f"live {i}", "msg msg-a")
    # A trim that folded transient rows into the frozen prefix: the all-rows
    # counter and the durable counter disagree by 20.
    target._disk_older_count = 5000
    target._disk_older_durable_count = 4980

    first = sc.read_messages(
        state, caller_session_key=_key(caller), target="chat-2", since=4980, limit=2
    )
    assert [m["content"] for m in first["messages"]] == ["live 0", "live 1"]
    assert first["next_since"] == 4982

    second = sc.read_messages(
        state,
        caller_session_key=_key(caller),
        target="chat-2",
        since=first["next_since"],
        limit=2,
    )
    assert [m["content"] for m in second["messages"]] == ["live 2", "live 3"]

    served_once = {m["index"] for m in first["messages"]}
    assert served_once.isdisjoint(
        {m["index"] for m in second["messages"]}
    ), "consecutive since pages must never re-serve a row"


def test_a_since_read_on_a_trimmed_session_returns_a_cursor_not_a_409(tmp_path):
    """A trimmed session answers `since` reads exactly instead of refusing.

    The old behaviour raised 409 `cursor_unavailable` for ANY `since` read once
    the frozen-prefix base was non-zero, and withheld `next_since`, so pollers
    on exactly the long-lived sessions worth polling fell back to inexact tail
    reads forever. With a durable-only base the positions are exact again.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("assistant", "the reply", "msg msg-a")
    target._disk_older_count = 100
    target._disk_older_durable_count = 90

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", since=90)

    assert [m["content"] for m in out["messages"]] == ["the reply"]
    assert out["next_since"] == 91
    assert out["total"] == 91


def test_a_cursor_under_the_trimmed_prefix_is_refused_not_skipped_over(tmp_path):
    """A `since` below the durable base cannot be served from memory.

    The rows in ``[since, base)`` exist only on disk; starting at the window would
    silently skip them, so the caller is sent to a tail read.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.append("assistant", "newest", "msg msg-a")
    target._disk_older_count = 100
    target._disk_older_durable_count = 90

    with pytest.raises(sc.SessionControlError) as exc:
        sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", since=50)
    assert exc.value.code == "cursor_unavailable"
    assert exc.value.status == 409

    # The tail read is the documented fallback and still works.
    tail = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")
    assert [m["content"] for m in tail["messages"]] == ["newest"]


def test_an_untrimmed_session_still_reports_a_gap_free_cursor(tmp_path):
    """With nothing trimmed the cursor is exact, which is the common case.

    Positions use the durable-only prefix counter, so trimmed sessions get exact
    cursors too and no path reports a gap.
    """
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    for i in range(4):
        target.append("assistant", f"row {i}", "msg msg-a")

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", since=2)

    assert [m["content"] for m in out["messages"]] == ["row 2", "row 3"]
    assert out["next_since"] == 4 == out["total"]
    assert "trimmed" not in out
    assert "cursor_exact" not in out, "an exact cursor needs no caveat"


def test_read_reports_the_targets_queue_depth(tmp_path):
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-1")
    target = _peer_target(state, "chat-2", caller)
    target.queue_append("waiting")

    out = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert out["queue_depth"] == 1


# ── Reading: the reply fits an engine with a smaller cut ──────────────────────

#: KAS saves a tool result of this many characters or more to a file and shows the
#: model only its first and last 500.
_KAS_CUT = 30_000


def _on_kas(resp: dict) -> dict:
    """*resp* as the read route answers a caller whose session runs on KAS."""
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    return {**resp, "read_budget": KAS_SKILL_READ_CAPACITY}


def _as_sent_on_kas(text: str) -> tuple[list[int], int]:
    """The row positions and the cursor of a reply KAS shows whole."""
    assert len(sanitize_string(text)) < _KAS_CUT, "KAS would save this reply to a file"
    return _as_sent(text)


@pytest.mark.parametrize("fill", ["x", "\u0344"], ids=["ascii", "nfc-lengthened"])
def test_a_default_tail_read_on_kas_keeps_the_newest_rows_and_the_cursor(tmp_path, fill):
    """Twenty full rows pass KAS's cut, so on KAS the reply reached the model as a file."""
    limit = sc.DEFAULT_READ_MESSAGES
    state, caller = _long_rows_target(tmp_path, limit, fill)
    resp = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", limit=limit)
    whole = _tool_reply(resp, limit=limit)
    assert len(sanitize_string(whole)) >= _KAS_CUT, "the read must overflow"

    rows, cursor = _as_sent_on_kas(_tool_reply(_on_kas(resp), limit=limit))

    assert 0 < len(rows) < limit
    assert rows == list(range(resp["total"] - len(rows), resp["total"])), "the newest rows stay"
    assert cursor == resp["next_since"] == resp["total"]


def test_a_since_read_on_kas_pages_on_through_every_row_once(tmp_path):
    """On KAS a ``since`` read keeps its oldest rows and resumes at the first left out."""
    limit = sc.DEFAULT_READ_MESSAGES
    state, caller = _long_rows_target(tmp_path, limit)

    seen: list[int] = []
    since = 0
    pages = 0
    while pages <= limit:
        resp = sc.read_messages(
            state, caller_session_key=_key(caller), target="chat-2", limit=limit, since=since
        )
        rows, since = _as_sent_on_kas(_tool_reply(_on_kas(resp), limit=limit, since=since))
        if not rows:
            break
        seen += rows
        pages += 1

    assert seen == list(range(resp["total"])), "every row read once, in order"
    assert pages > 1, "the read was split across pages"


def test_a_read_under_the_kas_cut_is_the_same_reply_on_kas(tmp_path):
    """Only a reply past KAS's cut loses rows."""
    state, caller = _long_rows_target(tmp_path, 5)
    resp = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2")

    assert _tool_reply(_on_kas(resp)) == _tool_reply(resp)
    assert _as_sent_on_kas(_tool_reply(_on_kas(resp))) == (list(range(5)), 5)


@pytest.mark.parametrize("budget", [True, 0, -29_000, "29000", 29_000.0], ids=repr)
def test_a_read_budget_that_is_not_a_smaller_whole_number_is_ignored(tmp_path, budget):
    """Only a positive whole number under the default bound narrows the fit."""
    limit = sc.DEFAULT_READ_MESSAGES
    state, caller = _long_rows_target(tmp_path, limit)
    resp = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", limit=limit)

    assert _tool_reply({**resp, "read_budget": budget}, limit=limit) == _tool_reply(
        resp, limit=limit
    )


def test_a_read_budget_equal_to_the_default_keeps_the_reply_cut_as_the_ceiling(tmp_path):
    """A reply between the default bound and the reply cut is sent whole, as with no budget."""
    from kiro_crew.mcp_session_read_fit import MAX_READ_REPLY_CHARS

    limit = 23
    state, caller = _long_rows_target(tmp_path, limit)
    resp = sc.read_messages(state, caller_session_key=_key(caller), target="chat-2", limit=limit)
    whole = _tool_reply(resp, limit=limit)
    assert MAX_READ_REPLY_CHARS < len(sanitize_string(whole)) <= MAX_RESPONSE_LEN

    assert _tool_reply({**resp, "read_budget": MAX_READ_REPLY_CHARS}, limit=limit) == whole


def test_one_row_past_a_smaller_budget_alone_is_cut_short_under_it():
    """A row that passes the caller's budget by itself is cut to fit that budget."""
    from kiro_crew.mcp_session_read_fit import fit_read_reply
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    text = fit_read_reply(
        "head",
        ["[0] assistant: " + "x" * 40_000],
        [0],
        lambda _resume: "Pass since=1 on your next read.",
        since_read=False,
        budget=KAS_SKILL_READ_CAPACITY,
    )

    assert len(sanitize_string(text)) <= KAS_SKILL_READ_CAPACITY
    _head, row, _cursor = text.splitlines()
    assert row.endswith("…[truncated]")
    assert len(row) > KAS_SKILL_READ_CAPACITY - 200, "the row keeps what the budget holds"
