"""A summary's on, off and answer state against each event that can write.

One test per cell of the table in ``docs/system-specs/modules/dashboard-instances.md``
("States and events") that writes something: a record on the page or the owner's
turned-on list. Cells that write nothing are named there, not here.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_dashboard_page_summaries import SUMMARY, _booked, _tick, wired  # noqa: F401

from kiro_crew.artifact_store import dashboard_summaries
from kiro_crew.dashboard import page_summaries


def _NO_AUDIT(_summary: Any, _on: bool) -> None:
    """The security log, which these tests do not look at."""


SLUG = "ada-bot"
DIGEST = page_summaries.definition_digest(SUMMARY)


def _shared() -> Any:
    """A backend whose background model runs in one shared session."""
    return SimpleNamespace(sessions=SimpleNamespace(_bg_backend_supports_runtime=lambda: False))


def _run(state: Any) -> int:
    return asyncio.run(page_summaries.run_due(state, SLUG, "ada", "slot-1"))


def _off(world: dict[str, Any]) -> None:
    """The owner turns it off: the real list, which holds nothing."""
    world["yes"] = "file"


def _refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dashboard_summaries, "refused_by_policy", lambda _s: True)


# ── off ──


def test_off_then_turn_on_writes_an_answer_on_the_next_tick(wired) -> None:  # noqa: F811
    _off(wired)
    assert _tick() == 0 and "records" not in wired
    assert page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT) is not None
    assert _tick() == 1 and wired["records"] == ["CI is green."]


# ── on ──


def test_on_then_turn_off_blanks_the_answer_once(wired) -> None:  # noqa: F811
    assert _tick() == 1
    _off(wired)
    assert _tick() == 1 and wired["records"] == ["CI is green.", ""]
    assert _tick() == 0 and len(wired["records"]) == 2


def test_on_a_reply_is_marked_as_shown_before_it_is_written(
    wired, monkeypatch  # noqa: F811
) -> None:
    """Mark first, then write: a stop between the two leaves a mark, never an
    unmarked answer the clean-up cannot see."""
    real = page_summaries._record
    seen: list[Any] = []

    def record(*args: Any) -> bool:
        seen.append((page_summaries._read_book().get(SLUG) or {}).get(SUMMARY["name"]))
        return real(*args)

    monkeypatch.setattr(page_summaries, "_record", record)
    assert _tick() == 1
    assert seen and seen[0] and seen[0].get("shown") is True


def test_on_a_gateway_stop_after_the_write_still_clears_once_off(
    wired, monkeypatch  # noqa: F811
) -> None:
    """The gateway stops after the answer lands, before anything else is noted: once the
    summary is off, the answer is still cleared."""

    real_mark = page_summaries._mark

    def stop(*_a: Any) -> None:
        raise SystemExit("the gateway stops")

    monkeypatch.setattr(page_summaries, "_mark", stop)
    with pytest.raises(SystemExit):
        _tick()
    assert wired["records"] == ["CI is green."]
    monkeypatch.setattr(page_summaries, "_mark", real_mark)  # a new start
    page_summaries._RUNNING.clear()
    _off(wired)
    assert _tick() == 1 and wired["records"][-1] == ""


# ── refused by today's policy ──


def test_refused_then_turn_on_saves_the_yes_and_runs_nothing(
    wired, monkeypatch  # noqa: F811
) -> None:
    _off(wired)
    _refused(monkeypatch)
    assert page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT) is not None
    assert page_summaries.turned_on(SLUG) == {DIGEST}
    assert _tick() == 0 and wired["calls"] == [] and "records" not in wired


def test_refused_then_turn_off_takes_the_yes_back_and_blanks_the_answer(
    wired, monkeypatch  # noqa: F811
) -> None:
    assert _tick() == 1
    wired["yes"] = "file"
    page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT)
    _refused(monkeypatch)
    assert _tick() == 1 and wired["records"][-1] == ""  # refused is off: blanked
    assert page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT) is not None
    assert page_summaries.turned_on(SLUG) == frozenset()


# ── a reply in flight ──


def _in_flight(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, during: Any) -> None:
    async def summarize(_state, summary, inputs, slot, slug="", digest=""):
        from test_dashboard_page_summaries import _sent

        await _sent(slug, summary, slot, digest)  # sent: the reply is on its way
        during()
        world["calls"].append(inputs)
        return "CI is green."

    monkeypatch.setattr(page_summaries, "_summarize", summarize)


def test_in_flight_then_turn_off_the_reply_is_not_written(wired, monkeypatch) -> None:  # noqa: F811
    _in_flight(wired, monkeypatch, lambda: _off(wired))
    assert _tick() == 0 and len(wired["calls"]) == 1
    assert "records" not in wired


def test_in_flight_then_the_policy_refuses_it_the_reply_is_not_written(
    wired, monkeypatch  # noqa: F811
) -> None:
    _in_flight(wired, monkeypatch, lambda: _refused(monkeypatch))
    assert _tick() == 0 and len(wired["calls"]) == 1
    assert "records" not in wired


# ── the shared-session notice ──


def test_a_shared_notice_is_blanked_once_turned_off(wired) -> None:  # noqa: F811
    assert _run(_shared()) == 1
    assert wired["records"] == [page_summaries.SHARED_SESSION_TEXT]
    _off(wired)
    assert _run(_shared()) == 1 and wired["records"][-1] == ""
    assert _booked() == []  # no model call, no place


def test_a_shared_notice_is_blanked_once_the_policy_refuses_it(
    wired, monkeypatch  # noqa: F811
) -> None:
    assert _run(_shared()) == 1
    _refused(monkeypatch)
    assert _run(_shared()) == 1 and wired["records"][-1] == ""


# ── a name reused by a new definition ──


def test_a_reused_name_turned_on_replaces_the_old_answer(wired, monkeypatch) -> None:  # noqa: F811
    assert _tick() == 1
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    wired["yes"] = "file"
    assert page_summaries.turn_on(SLUG, page_summaries.definition_digest(shorter), audit=_NO_AUDIT)
    assert _tick() == 2 and len(wired["calls"]) == 2
    assert wired["records"][-2:] == ["", "CI is green."]  # the old one blanked, then its own


def test_refused_with_a_saved_yes_runs_once_the_policy_allows_it(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    _off(wired)
    page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT)
    _refused(monkeypatch)
    assert _tick() == 0 and wired["calls"] == []
    monkeypatch.setattr(dashboard_summaries, "refused_by_policy", lambda _s: False)
    assert _tick() == 1 and wired["records"] == ["CI is green."]


def test_the_mark_stays_until_the_page_shows_the_field_blank(
    wired, monkeypatch  # noqa: F811
) -> None:
    """A blank the log took is not yet a blank the page shows: the mark goes only once
    a later read finds the field blank."""
    assert _tick() == 1
    appended: list[str] = []

    def record(_slot, _slug, _member, name, text, digest="", _blank=False):
        appended.append(text)  # taken by the log, not yet in the fold
        return True

    monkeypatch.setattr(page_summaries, "_record", record)
    _off(wired)
    assert _tick() == 1 and appended == [""]
    shown = page_summaries._read_book()[SLUG][SUMMARY["name"]].get("shown")
    assert shown is True
    wired["latest"][SUMMARY["name"]]["data"] = {"text": "", "inputs_digest": ""}
    assert _tick() == 0 and appended == [""]  # seen blank: nothing more to write
    assert page_summaries._read_book()[SLUG][SUMMARY["name"]].get("shown") is False


def test_a_mark_is_never_pruned_from_the_book(wired) -> None:  # noqa: F811
    """The book keeps 16 rows a Bot; a name that may still show text keeps its row
    however many other names come and go."""
    assert _tick() == 1
    for i in range(page_summaries.MAX_BOOK_ROWS + 4):
        wired["clock"].advance(1)
        page_summaries._mark(SLUG, f"other_{i}", "h", wired["clock"].time())
    assert page_summaries._read_book()[SLUG][SUMMARY["name"]].get("shown") is True


def test_a_policy_change_while_the_session_is_had_stops_the_send(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """The check once the session is had asks for both the owner's yes and today's
    policy, so a prompt refused meanwhile is not sent."""
    page_summaries._still_wanted(SLUG, SUMMARY, "slot-1")
    _refused(monkeypatch)  # the policy changes while the session is had
    with pytest.raises(page_summaries._NotSent, match="policy"):
        page_summaries._still_wanted(SLUG, SUMMARY, "slot-1")


def test_a_turn_on_needs_its_audit() -> None:
    with pytest.raises(TypeError):
        page_summaries.turn_on(SLUG, DIGEST)  # type: ignore[call-arg]


def test_a_failed_second_turn_off_keeps_the_first_ones_stop(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    from kiro_crew import atomic_write as atomic_write_module

    with page_summaries._pending_send(SLUG, DIGEST):
        page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT)
        assert (SLUG, DIGEST) in page_summaries._REVOKED

        def broken(*_a: Any, **_k: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(atomic_write_module, "atomic_write", broken)
        with pytest.raises(OSError):
            page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT)
        assert (SLUG, DIGEST) in page_summaries._REVOKED


def test_a_yes_dropped_with_an_old_definition_stops_its_queued_prompt(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """A toggle keeps only the page in force's definitions: one it drops is a
    withdrawn yes, so a prompt of it still waiting is not sent."""
    wired["yes"] = "file"
    page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT)
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    with page_summaries._pending_send(SLUG, DIGEST):
        page_summaries.turn_on(SLUG, page_summaries.definition_digest(shorter), audit=_NO_AUDIT)
        assert (SLUG, DIGEST) in page_summaries._REVOKED


def test_deleting_a_bot_stops_its_queued_prompts(wired) -> None:  # noqa: F811
    wired["yes"] = "file"
    page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT)
    with page_summaries._pending_send(SLUG, DIGEST):
        page_summaries.forget(SLUG)
        assert (SLUG, DIGEST) in page_summaries._REVOKED


def test_a_stop_is_held_only_while_its_prompt_waits(wired) -> None:  # noqa: F811
    """The send gate's stops are bounded by the prompts waiting, not by every
    definition ever turned off: none is kept with nothing waiting, and each goes
    when its prompt is sent or given up."""
    page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT)
    assert page_summaries._REVOKED == set()
    with page_summaries._pending_send(SLUG, DIGEST):
        with page_summaries._pending_send(SLUG, DIGEST):
            page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT)
        assert (SLUG, DIGEST) in page_summaries._REVOKED  # one still waits
    assert page_summaries._REVOKED == set() and page_summaries._PENDING == {}


# ── a name kept with a new definition ──

NEW_DEF = {**SUMMARY, "from": ["deploys"], "prompt": "Say whether deploys are healthy."}


def _reuse(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, on: bool) -> None:
    """The page keeps the name and gives it NEW_DEF, whose source has no record."""
    assert _tick() == 1 and world["records"] == ["CI is green."]
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [NEW_DEF])
    world["yes"] = "file"
    if on:
        page_summaries.turn_on(SLUG, page_summaries.definition_digest(NEW_DEF), audit=_NO_AUDIT)


def test_a_reused_name_on_with_no_record_yet_blanks_the_old_answer_once(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """The new question has no data to answer from: the old answer is not left under
    it, though the new definition is on."""
    _reuse(wired, monkeypatch, on=True)
    assert _tick() == 1 and wired["records"] == ["CI is green.", ""]
    assert _tick() == 0 and len(wired["records"]) == 2 and len(wired["calls"]) == 1


def test_a_reused_name_off_with_no_record_yet_blanks_the_old_answer_once(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    _reuse(wired, monkeypatch, on=False)
    assert _tick() == 1 and wired["records"] == ["CI is green.", ""]
    assert _tick() == 0 and len(wired["records"]) == 2


def test_a_reused_name_on_whose_source_lands_writes_its_own_answer(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    _reuse(wired, monkeypatch, on=True)
    assert _tick() == 1  # blanked
    wired["latest"]["deploys"] = {"data": {"state": "green"}}
    monkeypatch.setattr(
        page_summaries,
        "_summarize",
        _answering("Deploys are green."),
    )
    assert _tick() == 1 and wired["records"][-1] == "Deploys are green."
    assert _tick() == 0  # its own answer stays


def test_an_answer_with_no_noted_definition_is_blanked_once_then_rewritten(  # noqa: F811
    wired,  # noqa: F811
) -> None:
    """A book written before the definition was noted: the shown text's definition is
    unknown, so it is blanked once, and the summary, on, writes its own again."""
    assert _tick() == 1
    book = page_summaries._read_book()
    book[SLUG][SUMMARY["name"]] = {"shown": True, "hash": "old", "at": 1.0}  # no note
    page_summaries._write_book(book)
    assert _tick() >= 1 and wired["records"][-2:] == ["", "CI is green."]
    row = page_summaries._read_book()[SLUG][SUMMARY["name"]]
    assert row.get("definition") == DIGEST
    assert _tick() == 0


def _answering(text: str) -> Any:
    from test_dashboard_page_summaries import _sent

    async def summarize(_state, summary, inputs, slot, slug="", digest=""):
        await _sent(slug, summary, slot, digest)
        return text

    return summarize


def test_the_consent_check_at_the_session_is_serialized_with_a_toggle(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """The yes is read under the toggle's own lock: a prompt that confirms during a
    turn-off either confirms first, and is waiting so the off stops it, or reads the
    saved off."""
    import contextlib

    held: list[bool] = []
    inside = [False]
    real = page_summaries._yes_locked

    @contextlib.contextmanager
    def recording(slug: str) -> Any:
        with real(slug):
            inside[0] = True
            try:
                yield
            finally:
                inside[0] = False

    def effectively_on(_slug: str, _summary: Any) -> bool:
        held.append(inside[0])
        return True

    monkeypatch.setattr(page_summaries, "_yes_locked", recording)
    monkeypatch.setattr(page_summaries, "_effectively_on", effectively_on)
    page_summaries._still_wanted(SLUG, SUMMARY, "slot-1")
    assert held == [True]


def test_a_failed_write_never_claims_the_old_text_for_the_new_definition(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    _reuse(wired, monkeypatch, on=True)
    wired["latest"]["deploys"] = {"data": {"state": "green"}}
    monkeypatch.setattr(page_summaries, "_summarize", _answering("Deploys are green."))
    monkeypatch.setattr(page_summaries, "_record", lambda *_a: False)  # every append fails
    _tick()
    row = page_summaries._read_book()[SLUG][SUMMARY["name"]]
    assert row.get("shown") is True
    assert row.get("definition") != page_summaries.definition_digest(NEW_DEF)


def test_a_blank_the_fold_has_not_caught_up_with_is_not_written_again(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    assert _tick() == 1
    appended: list[str] = []

    def record(_slot, _slug, _member, name, text, digest="", _blank=False):
        appended.append(text)  # taken by the log; the fold still shows the old text
        return True

    monkeypatch.setattr(page_summaries, "_record", record)
    _off(wired)
    _tick()
    _tick()
    assert appended == [""]


def test_a_reused_name_off_whose_source_has_a_record_is_blanked_once(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    assert _tick() == 1
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    _off(wired)
    assert _tick() == 1 and wired["records"] == ["CI is green.", ""]
    assert _tick() == 0 and len(wired["calls"]) == 1


def test_an_unnoted_mark_with_no_record_yet_is_blanked_once(
    wired, monkeypatch  # noqa: F811
) -> None:
    _reuse(wired, monkeypatch, on=True)
    book = page_summaries._read_book()
    book[SLUG][SUMMARY["name"]] = {"shown": True, "at": 1.0}  # an older book: no note
    page_summaries._write_book(book)
    assert _tick() == 1 and wired["records"][-1] == ""
    assert _tick() == 0 and len(wired["calls"]) == 1


def _unreadable_list(world: dict[str, Any]) -> None:
    world["yes"] = "file"
    page_summaries._yes_path(SLUG).write_text("{not json", encoding="utf-8")


def test_a_pass_that_cannot_read_the_yes_sends_nothing_and_blanks_nothing(  # noqa: F811
    wired,  # noqa: F811
) -> None:
    assert _tick() == 1
    _unreadable_list(wired)
    wired["latest"]["ci"] = {"data": {"state": "red"}}  # changed data, so it would run
    assert _tick() == 0
    assert len(wired["calls"]) == 1 and wired["records"] == ["CI is green."]


def test_a_write_that_cannot_read_the_yes_is_not_made(wired) -> None:  # noqa: F811
    assert _tick() == 1
    _unreadable_list(wired)
    assert not page_summaries._record_if_current("slot-1", SLUG, "ada", SUMMARY, "", "", True)
    assert not page_summaries._record_if_current("slot-1", SLUG, "ada", SUMMARY, "x", "d")
    assert wired["records"] == ["CI is green."]


def test_a_bots_delete_drops_a_yes_list_it_cannot_read(wired) -> None:  # noqa: F811
    _unreadable_list(wired)
    page_summaries.forget(SLUG)
    assert not page_summaries._yes_path(SLUG).exists()


def test_a_bots_delete_stops_its_waiting_prompts_whatever_its_list_says(  # noqa: F811
    wired,  # noqa: F811
) -> None:
    _unreadable_list(wired)
    with page_summaries._pending_send(SLUG, DIGEST):
        page_summaries.forget(SLUG)
        assert (SLUG, DIGEST) in page_summaries._REVOKED
    assert not page_summaries._yes_path(SLUG).exists()
