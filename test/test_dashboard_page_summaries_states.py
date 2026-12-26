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
from test_dashboard_page_summaries import (  # noqa: F401
    _REAL_SUMMARIZE,
    SUMMARY,
    _booked,
    _tick,
    wired,
)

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

    with page_summaries._pending_send(SLUG, DIGEST) as permit:
        page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT)
        assert permit.void

        def broken(*_a: Any, **_k: Any) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(atomic_write_module, "atomic_write", broken)
        with pytest.raises(OSError):
            page_summaries.turn_on(SLUG, DIGEST, on=False, audit=_NO_AUDIT)
        assert permit.void


def test_a_yes_dropped_with_an_old_definition_stops_its_queued_prompt(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """A toggle keeps only the page in force's definitions: one it drops is a
    withdrawn yes, so a prompt of it still waiting is not sent."""
    wired["yes"] = "file"
    page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT)
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    with page_summaries._pending_send(SLUG, DIGEST) as permit:
        page_summaries.turn_on(SLUG, page_summaries.definition_digest(shorter), audit=_NO_AUDIT)
        assert permit.void


def test_deleting_a_bot_stops_its_queued_prompts(wired) -> None:  # noqa: F811
    wired["yes"] = "file"
    page_summaries.turn_on(SLUG, DIGEST, audit=_NO_AUDIT)
    with page_summaries._pending_send(SLUG, DIGEST) as permit:
        page_summaries.forget(SLUG)
        assert permit.void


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
    """A record written before the definition was noted in it: whose answer it is is
    unknown, so it is blanked once, and the summary, on, writes its own again."""
    wired["latest"][SUMMARY["name"]] = {
        "data": {"text": "Old words.", "inputs_digest": "x"},
        "writer": page_summaries.WRITER,
    }
    assert _tick() == 2 and wired["records"] == ["", "CI is green."]
    assert wired["latest"][SUMMARY["name"]]["data"]["definition"] == DIGEST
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
    """The record itself says which definition wrote it: an answer of the new one that
    was never written leaves the old text marked as the old one's, so it is cleared."""
    _reuse(wired, monkeypatch, on=True)
    wired["latest"]["deploys"] = {"data": {"state": "green"}}
    monkeypatch.setattr(page_summaries, "_summarize", _answering("Deploys are green."))
    real_record = page_summaries._record
    tried: list[str] = []

    def failing(*args: Any) -> bool:
        tried.append(args[4])
        return False  # every append fails

    monkeypatch.setattr(page_summaries, "_record", failing)
    _tick()
    assert "Deploys are green." in tried  # its own answer was tried, and not written
    shown = wired["latest"][SUMMARY["name"]]["data"]
    assert shown["text"] == "CI is green." and shown["definition"] == DIGEST
    monkeypatch.setattr(page_summaries, "_record", real_record)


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
    wired["latest"][SUMMARY["name"]]["data"].pop("definition")  # an older record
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
    with page_summaries._pending_send(SLUG, DIGEST) as permit:
        page_summaries.forget(SLUG)
        assert permit.void
    assert not page_summaries._yes_path(SLUG).exists()


# ── what the send gate holds a waiting prompt to ──


def test_a_config_reload_while_a_prompt_waits_voids_it(wired, monkeypatch) -> None:  # noqa: F811
    """A Bot deleted from the CLI reaches the gateway as a config reload: the prompt
    checked under the config before it is not sent."""
    from types import SimpleNamespace

    from kiro_crew.config import live

    snap = SimpleNamespace(degraded_sections=set(), agent=SimpleNamespace(crew_panel=True))
    monkeypatch.setattr(live, "snapshot", lambda: snap)
    with page_summaries._pending_send(SLUG, DIGEST) as permit:
        page_summaries._send_gate("", permit)
        reloaded = SimpleNamespace(degraded_sections=set(), agent=SimpleNamespace(crew_panel=True))
        monkeypatch.setattr(live, "snapshot", lambda: reloaded)
        with pytest.raises(page_summaries._NotSent, match="changed"):
            page_summaries._send_gate("", permit)


def test_a_new_credential_policy_while_a_prompt_waits_voids_it(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """Its inputs were redacted under the policy the gateway held at the check: a
    recomposed one may redact them otherwise, so the prompt is not sent."""
    from types import SimpleNamespace

    from kiro_crew.platform import context

    before = SimpleNamespace(credentials=object())
    monkeypatch.setattr(context, "installed_context", lambda: before)
    with page_summaries._pending_send(SLUG, DIGEST) as permit:
        page_summaries._send_gate("", permit)
        after = SimpleNamespace(credentials=object())
        monkeypatch.setattr(context, "installed_context", lambda: after)
        with pytest.raises(page_summaries._NotSent, match="changed"):
            page_summaries._send_gate("", permit)


def test_an_unreadable_dm_binding_means_no_model_call(wired, monkeypatch) -> None:  # noqa: F811
    """Its pause cannot be read, so it is not known not to be paused: nothing is sent."""
    monkeypatch.setattr(page_summaries, "_pause_key", lambda _slug: None)
    assert _tick() == 0 and wired["calls"] == [] and _booked() == []
    with pytest.raises(page_summaries._NotSent, match="pause"):
        page_summaries._send_gate(None)


def test_the_pause_key_tells_no_binding_from_an_unreadable_one(monkeypatch, tmp_path) -> None:
    from kiro_crew import members

    path = tmp_path / "binding.json"
    monkeypatch.setattr(members, "dm_binding_path", lambda _slug: path)
    assert page_summaries._pause_key(SLUG) == ""  # none: nothing can be paused on it
    path.write_text("{not json", encoding="utf-8")
    assert page_summaries._pause_key(SLUG) is None  # there, but unknown


def test_an_answer_of_its_own_definition_is_never_blanked(wired) -> None:  # noqa: F811
    """The record says which definition wrote it: after a restart the shown answer is
    still known as this one's, and nothing is cleared or sent again."""
    assert _tick() == 1
    assert wired["latest"][SUMMARY["name"]]["data"]["definition"] == DIGEST
    page_summaries._RUNNING.clear()  # a new start
    assert _tick() == 0 and wired["records"] == ["CI is green."]


def test_an_unreadable_book_is_logged_with_no_disk_read_on_the_loop(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    import threading

    page_summaries._book_path().write_text("{not json", encoding="utf-8")
    real = page_summaries._book_path
    on_loop: list[bool] = []

    def book_path() -> Any:
        on_loop.append(threading.current_thread() is threading.main_thread())
        return real()

    monkeypatch.setattr(page_summaries, "_book_path", book_path)
    monkeypatch.setattr(page_summaries, "_UNREADABLE_LOGGED", set())
    assert _tick() == 0
    assert on_loop and not any(on_loop)


def test_the_shared_notice_checks_for_records_without_redacting(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    def no_redaction(*_a: Any) -> Any:
        raise AssertionError("the notice redacted inputs on the loop")

    monkeypatch.setattr(page_summaries, "_inputs_of", no_redaction)
    assert _run(_shared()) == 1
    assert wired["records"] == [page_summaries.SHARED_SESSION_TEXT]


def test_a_policy_change_during_the_session_check_stops_the_send(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """The gate holds the prompt to the state its check began under: one that moved
    during the check is not blessed afterwards."""
    from types import SimpleNamespace

    from kiro_crew.platform import context

    first = SimpleNamespace(credentials=object())
    monkeypatch.setattr(context, "installed_context", lambda: first)
    real_check = page_summaries._confirm_still_wanted

    async def check(*args: Any) -> float:
        placed = await real_check(*args)
        later = SimpleNamespace(credentials=object())
        monkeypatch.setattr(context, "installed_context", lambda: later)
        return placed

    monkeypatch.setattr(page_summaries, "_confirm_still_wanted", check)
    sent: list[str] = []

    async def model(_sessions, prompt, *, confirm_session=None, prompt_gate=None, **_kw):
        await confirm_session(SimpleNamespace())
        prompt_gate()
        sent.append(prompt)
        return "CI is green."

    from kiro_crew import llm_helpers

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    monkeypatch.setattr(page_summaries, "_summarize", _REAL_SUMMARIZE)
    assert _tick() == 0 and sent == [] and _booked() == []


def test_a_binding_that_cannot_be_looked_at_is_unknown(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from kiro_crew import members

    def denied(_path: Any) -> Any:
        raise PermissionError("no access")

    monkeypatch.setattr(members, "dm_binding_path", lambda _slug: tmp_path / "b.json")
    monkeypatch.setattr(page_summaries, "os", SimpleNamespace(lstat=denied))
    assert page_summaries._pause_key(SLUG) is None


def test_a_config_reload_while_a_prompt_waits_queues_a_fresh_pass(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """The stale prompt is still refused, and the run goes round once more under the
    config in force then: an unrelated reload never leaves the only update unsent."""
    from types import SimpleNamespace

    from kiro_crew import llm_helpers
    from kiro_crew.config import live

    def snapshot(model: str = "m1") -> Any:
        agent = SimpleNamespace(crew_panel=True, resolve_model=lambda _role: model)
        return SimpleNamespace(degraded_sections=set(), agent=agent)

    held = {"snap": snapshot()}
    monkeypatch.setattr(live, "snapshot", lambda: held["snap"])
    sent: list[str] = []

    async def model(_sessions, prompt, *, confirm_session=None, prompt_gate=None, **_kw):
        await confirm_session(SimpleNamespace())
        if not held.get("reloaded"):
            held["reloaded"] = True
            held["snap"] = snapshot()  # reloaded while this prompt waits for the send
        prompt_gate()
        sent.append(prompt)
        return "CI is green."

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    monkeypatch.setattr(page_summaries, "_summarize", _REAL_SUMMARIZE)
    assert _tick() == 1
    assert len(sent) == 1 and wired["records"] == ["CI is green."]
    assert len(_booked()) == 1  # the refused prompt's place was given back


def test_a_reload_after_the_model_was_picked_picks_it_again(  # noqa: F811
    wired, monkeypatch  # noqa: F811
) -> None:
    """The model came from the config held before the session was had: a reload while
    the session is had means another model may be meant, so that prompt is not sent and
    the run picks again; an answer cut at a model limit is never a summary."""
    from types import SimpleNamespace

    from kiro_crew import llm_helpers
    from kiro_crew.config import live

    def snapshot(model: str = "m1") -> Any:
        agent = SimpleNamespace(crew_panel=True, resolve_model=lambda _role: model)
        return SimpleNamespace(degraded_sections=set(), agent=agent)

    held = {"snap": snapshot(), "calls": []}
    monkeypatch.setattr(live, "snapshot", lambda: held["snap"])

    async def model(_sessions, prompt, *, confirm_session=None, prompt_gate=None, **kw):
        held["calls"].append(kw)
        if len(held["calls"]) == 1:
            held["snap"] = snapshot("m2")  # reloaded while the session is had
        await confirm_session(SimpleNamespace())
        prompt_gate()
        return "CI is green."

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    monkeypatch.setattr(page_summaries, "_summarize", _REAL_SUMMARIZE)
    assert _tick() == 1
    assert len(held["calls"]) == 2 and wired["records"] == ["CI is green."]
    assert all(kw["limits_fail"] is True for kw in held["calls"])
    # Each pick is the held config's, never a disk read the gate does not compare.
    assert [kw["model"] for kw in held["calls"]] == ["m1", "m2"]
