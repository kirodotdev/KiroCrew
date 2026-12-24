"""Summary fields: a model runs only when a summary's inputs changed."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from kiro_crew.artifact_store import dashboard_package as pkg
from kiro_crew.artifact_store.model import ArtifactValidationError
from kiro_crew.dashboard import page_summaries
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SRC = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'state': 'green'})\n"
SUMMARY = {"name": "ci_summary", "from": ["ci"], "prompt": "Say whether CI is healthy."}


def _canon(summaries: Any, refresh: Any = None) -> dict[str, Any]:
    package = {
        "kind": pkg.DASHBOARD_KIND,
        "bound_to": "crewmate:ada",
        "model": {
            "types": {"ci": {"type": "object", "source": {"fold": "custom", "path": "latest.ci"}}}
        },
        "view": {"html": "<p>ci</p>"},
        "theme": {"tokens": {}},
        "refresh": (
            refresh if refresh is not None else [{"type": "ci", "every_min": 10, "script": SRC}]
        ),
        "summaries": summaries,
    }
    return pkg.parse_package(json.dumps(package))


def test_a_summary_is_stored_and_versioned_with_the_page():
    stored = _canon([SUMMARY])
    assert stored["summaries"] == [SUMMARY]
    other = _canon([{**SUMMARY, "prompt": "Say it shorter."}])
    assert pkg.layout_changed(pkg.dump_package(stored), pkg.dump_package(other))


@pytest.mark.parametrize(
    ("summary", "says"),
    [
        ({**SUMMARY, "from": ["tickets"]}, "not refresh types"),
        ({**SUMMARY, "from": []}, "1 to 4"),
        ({**SUMMARY, "name": "ci"}, "already a refresh type"),
        ({**SUMMARY, "prompt": "x" * 401}, "1 to 400"),
        ({**SUMMARY, "extra": 1}, "unknown key"),
        ({**SUMMARY, "from": [{}]}, "1 to 4 distinct"),
        ({**SUMMARY, "name": "app__ci"}, "reserved for app records"),
        ({**SUMMARY, "name": github_classic()}, "credential"),
    ],
)
def test_a_bad_summary_is_refused(summary: dict[str, Any], says: str):
    with pytest.raises(ArtifactValidationError, match=says):
        _canon([summary])


# ── when a model runs ──


async def _sent(slug, summary, slot, names, digest):
    """What the real call does before the prompt goes out: the session's check, then
    which books the floor, then the memory-only send gate after the permit."""
    await page_summaries._confirm_still_wanted(slug, summary, slot, names, digest)
    page_summaries._send_gate(slot)


@pytest.fixture
def wired(monkeypatch, tmp_path):
    """Bot ada's page has one summary over ``ci``; the model and the log are fakes."""
    clock = ManualClock(start=1000.0)
    clock.install(monkeypatch, page_summaries)
    world: dict[str, Any] = {
        "latest": {"ci": {"data": {"state": "green"}}},
        "calls": [],
        "clock": clock,
    }
    monkeypatch.setattr(page_summaries, "_book_path", lambda: tmp_path / page_summaries.BOOK_NAME)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    monkeypatch.setattr(page_summaries, "latest_records", lambda _slot: world["latest"])
    from kiro_crew.crew_log import emit as crew_log_emit

    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)

    async def summarize(_state, summary, inputs, slot, slug="", names=frozenset(), digest=""):
        # As the real call does: the pre-send check books the floor, then the prompt.
        await _sent(slug, summary, slot, names, digest)
        world["calls"].append(inputs)
        return f"CI is {inputs['ci']['state']}."

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    world["summarize"] = summarize

    def record(_slot, _slug, _member, name, text, digest=""):
        world.setdefault("records", []).append(text)
        world["latest"][name] = {
            "data": {"text": text, "inputs_digest": digest},
            "writer": page_summaries.WRITER,
        }
        return True

    monkeypatch.setattr(page_summaries, "_record", record)
    return world


def _tick() -> int:
    return asyncio.run(page_summaries.run_due(None, "ada-bot", "ada", "slot-1"))


def test_unchanged_inputs_run_no_model(wired) -> None:
    assert _tick() == 1
    wired["clock"].advance(3600)
    for _ in range(3):
        assert _tick() == 0
    assert len(wired["calls"]) == 1 and wired["records"] == ["CI is green."]


@pytest.mark.parametrize(
    "body", ["{not json", "[1]", ""], ids=["invalid-json", "not-an-object", "empty"]
)
def test_an_unreadable_book_runs_no_model_and_is_left_alone(
    wired, tmp_path, monkeypatch, body
) -> None:
    book = tmp_path / page_summaries.BOOK_NAME
    book.write_text(body, encoding="utf-8")
    started: list[str] = []

    async def summarize(*args, **kwargs):
        started.append("x")  # where the real call would start a background session
        return await wired["summarize"](*args, **kwargs)

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    for _ in range(3):
        assert _tick() == 0
        wired["clock"].advance(page_summaries.FLOOR_S)
    assert started == [] and wired["calls"] == []
    assert book.read_text(encoding="utf-8") == body


def test_a_change_runs_the_model_once(wired) -> None:
    _tick()
    wired["clock"].advance(3600)
    wired["latest"] = {"ci": {"data": {"state": "red"}}}
    assert _tick() == 1
    assert _tick() == 0
    assert wired["records"] == ["CI is green.", "CI is red."]


def test_flapping_inputs_cost_one_run_per_window(wired) -> None:
    _tick()
    for i in range(6):  # green/red every minute, inside the floor
        wired["clock"].advance(60)
        wired["latest"] = {"ci": {"data": {"state": "red" if i % 2 == 0 else "green"}}}
        _tick()
    assert len(wired["calls"]) == 1
    wired["clock"].advance(page_summaries.FLOOR_S)
    wired["latest"] = {"ci": {"data": {"state": "red"}}}
    assert _tick() == 1 and wired["records"][-1] == "CI is red."


def test_no_data_yet_runs_nothing(wired) -> None:
    wired["latest"] = {}
    assert _tick() == 0 and wired["calls"] == []


def test_a_new_prompt_over_the_same_data_is_a_new_summary(wired, monkeypatch) -> None:
    _tick()
    wired["clock"].advance(3600)
    monkeypatch.setattr(
        page_summaries,
        "applied_summaries",
        lambda _slug: [{**SUMMARY, "prompt": "Say it shorter."}],
    )
    assert _tick() == 1
    assert len(wired["calls"]) == 2


def test_a_failed_attempt_waits_out_the_floor(wired, monkeypatch) -> None:
    async def fails(_state, summary, inputs, slot, slug, names, digest):
        # The prompt goes out (its pre-send check books the floor), then the call fails.
        await _sent(slug, summary, slot, names, digest)
        wired["calls"].append(inputs)
        return ""

    monkeypatch.setattr(page_summaries, "_summarize", fails)
    assert _tick() == 0
    wired["clock"].advance(60)
    assert _tick() == 0
    assert len(wired["calls"]) == 1  # not retried on every tick
    wired["clock"].advance(page_summaries.FLOOR_S)
    _tick()
    assert len(wired["calls"]) == 2


def test_a_summary_waits_for_every_source_it_reads(wired, monkeypatch) -> None:
    two = {**SUMMARY, "from": ["ci", "deploys"]}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [two])
    assert _tick() == 0 and wired["calls"] == []
    wired["latest"] = {"ci": {"data": {"state": "green"}}, "deploys": {"data": {"ok": 3}}}
    assert _tick() == 1


def test_inputs_too_large_for_one_prompt_are_not_cut() -> None:
    big = {"ci": {"log": "x" * (page_summaries.MAX_INPUT_CHARS + 1)}}
    assert page_summaries._prompt(SUMMARY, big) is None
    assert page_summaries._prompt(SUMMARY, {"ci": {"state": "red"}}) is not None


def test_every_summary_record_is_scrubbed_at_its_one_door(monkeypatch) -> None:
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import member_dashboard
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(member_dashboard, "_newest_unit", lambda _slot: "unit-1")
    monkeypatch.setattr(
        crew_log_emit, "on_dashboard_custom", lambda _unit, entry, **_kw: sent.append(entry) or True
    )
    long = f"CI is green, token {token} " + "x" * 2000
    assert page_summaries._record("slot-1", "ada-bot", "ada", "ci_summary", long)
    (entry,) = sent
    text = entry["data"]["text"]
    assert text.startswith("CI is green") and token not in text
    assert len(text) <= page_summaries.MAX_TEXT_CHARS


def test_a_summary_that_left_the_fold_runs_again_under_the_floor(wired) -> None:
    _tick()
    del wired["latest"]["ci_summary"]  # evicted, or overwritten by another writer
    wired["clock"].advance(60)
    assert _tick() == 0  # inside the floor
    wired["clock"].advance(page_summaries.FLOOR_S)
    assert _tick() == 1 and len(wired["calls"]) == 2
    assert "text" not in page_summaries._read_book()["ada-bot"]["ci_summary"]


def test_a_tick_during_a_run_is_run_after_it(wired, monkeypatch) -> None:
    two = {**SUMMARY, "name": "deploys_summary", "from": ["deploys"]}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY, two])

    async def summarize(_state, summary, inputs, _slot, *_rest):
        wired["calls"].append(summary["name"])
        if summary["name"] == "ci_summary":
            # The second source lands while this call is in flight, and its tick comes.
            wired["latest"]["deploys"] = {"data": {"ok": 3}}
            assert await page_summaries.run_due(None, "ada-bot", "ada", "slot-1") == 0
        return "ok"

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    assert _tick() == 2
    assert wired["calls"] == ["ci_summary", "deploys_summary"]


def test_inputs_over_the_budget_say_so_on_the_page(wired) -> None:
    wired["latest"] = {"ci": {"data": {"log": "x" * page_summaries.MAX_INPUT_CHARS}}}
    assert _tick() == 1
    assert wired["calls"] == []  # no model call
    assert wired["records"][-1].startswith("Not summarized: its data is ")
    assert _tick() == 0


def test_an_over_budget_note_starts_no_cooldown(wired) -> None:
    wired["latest"] = {"ci": {"data": {"log": "x" * page_summaries.MAX_INPUT_CHARS}}}
    assert _tick() == 1 and wired["calls"] == []
    wired["clock"].advance(60)
    wired["latest"] = {"ci": {"data": {"state": "green"}}}
    assert _tick() == 1 and len(wired["calls"]) == 1  # not held by the note


def test_the_book_holds_only_the_applied_summaries_and_live_bots(wired, monkeypatch) -> None:
    _tick()
    renamed = {**SUMMARY, "name": "ci_status"}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [renamed])
    wired["clock"].advance(3600)
    _tick()
    assert set(page_summaries._read_book()["ada-bot"]) == {"ci_status"}
    page_summaries.forget("ada-bot")
    assert "ada-bot" not in page_summaries._read_book()


def test_a_result_for_a_definition_replaced_during_the_call_is_dropped(wired, monkeypatch) -> None:
    applied = [[SUMMARY]]
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: applied[0])

    async def summarize(_state, summary, inputs, slot, slug, names, digest):
        await _sent(slug, summary, slot, names, digest)  # sent
        wired["calls"].append(inputs)
        applied[0] = [{**SUMMARY, "prompt": "Say it shorter."}]  # a new page lands meanwhile
        return "stale answer"

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    assert _tick() == 0
    assert "records" not in wired  # nothing written over the new page
    assert "hash" not in page_summaries._read_book()["ada-bot"]["ci_summary"]


@pytest.mark.skipif(__import__("os").name == "nt", reason="flock: POSIX file-description locks")
def test_the_book_is_locked_against_another_process(wired) -> None:
    from kiro_crew import platform_compat

    path = f"{page_summaries._book_path()}.lock"
    with page_summaries._book_locked():
        # Another open of the lock file stands in for another process's.
        with platform_compat.open_lock_file(path) as other, pytest.raises(OSError):
            with platform_compat.file_lock(other, exclusive=True, wait=False):
                pass


def test_an_over_budget_note_is_not_held_by_the_floor(wired) -> None:
    assert _tick() == 1  # a summary, which starts the floor
    wired["clock"].advance(60)
    wired["latest"]["ci"] = {"data": {"log": "x" * page_summaries.MAX_INPUT_CHARS}}
    assert _tick() == 1
    assert wired["records"][-1].startswith("Not summarized: its data is ")


def test_an_apply_holding_the_page_lock_is_waited_for_and_rechecked(monkeypatch) -> None:
    import threading

    from kiro_crew.dashboard_templates import instance as instance_store

    applied = [[SUMMARY]]
    written: list[str] = []
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: applied[0])
    monkeypatch.setattr(page_summaries, "_record", lambda *a: written.append(a[-1]) or True)
    result: list[bool] = []
    # Set the first time the append finds the lock taken: it is then waiting on the apply.
    refused = threading.Event()
    real_try = instance_store.try_acquire_lock

    def try_acquire(fd, **kw):
        got = real_try(fd, **kw)
        if not got:
            refused.set()
        return got

    monkeypatch.setattr(instance_store, "try_acquire_lock", try_acquire)
    append = threading.Thread(
        target=lambda: result.append(
            page_summaries._record_if_current(
                "slot-1", "ada-bot", "ada", SUMMARY, "old answer", "any"
            )
        )
    )
    with instance_store.write_lock("ada-bot"):  # an apply in flight
        append.start()
        assert refused.wait(FALLBACK_TIMEOUT_SECS)  # the append waits for the apply
        applied[0] = [{**SUMMARY, "name": "ci_status"}]  # the apply commits a new page
    append.join()
    assert result == [False] and written == []  # re-checked under the lock: dropped


def test_a_row_a_summary_wrote_is_never_read_as_source_data(wired) -> None:
    wired["latest"] = {"ci": {"data": {"text": "old answer"}, "writer": page_summaries.WRITER}}
    assert _tick() == 0 and wired["calls"] == []


def test_a_later_summary_reads_the_fold_as_it_stands_after_an_earlier_call(
    wired, monkeypatch
) -> None:
    two = {**SUMMARY, "name": "deploys_summary", "from": ["deploys"]}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY, two])
    wired["latest"]["deploys"] = {"data": {"state": "green"}}

    async def summarize(_state, summary, inputs, _slot, *_rest):
        wired["calls"].append(inputs)
        if summary["name"] == "ci_summary":
            wired["latest"]["deploys"] = {"data": {"state": "red"}}  # lands during the call
        return "ok"

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    _tick()
    assert wired["calls"][-1] == {"deploys": {"state": "red"}}


def test_a_multi_line_key_in_the_model_reply_is_masked_before_its_lines_are_joined(
    monkeypatch,
) -> None:
    from types import SimpleNamespace

    from kiro_crew import llm_helpers
    from kiro_crew.config import loader
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import member_dashboard

    body = "MIIEow" + "Qx7Kp2Lm9Rt4Vw8Zs3Nb" * 3
    # Split so this file carries no whole key header (the internal-content scan).
    header = "-----BEGIN " + "RSA PRIVATE KEY-----"
    reply = "CI is green.\n" + header + "\n" + body + "\n" + body[::-1] + "\n"
    cfg = SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda _role: "auto"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))

    async def model(*_a, **_k):
        return reply

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(member_dashboard, "_newest_unit", lambda _slot: "unit-1")
    monkeypatch.setattr(
        crew_log_emit, "on_dashboard_custom", lambda _unit, entry, **_kw: sent.append(entry) or True
    )
    text = asyncio.run(page_summaries._summarize(None, SUMMARY, {"ci": {"state": "green"}}, "s1"))
    assert page_summaries._record("s1", "ada-bot", "ada", "ci_summary", text)
    shown = sent[0]["data"]["text"]
    assert shown.startswith("CI is green.") and body not in shown and "\n" not in shown


def test_an_answer_for_data_that_changed_during_the_call_is_dropped(wired, monkeypatch) -> None:
    async def summarize(_state, _summary, inputs, _slot, *_rest):
        wired["calls"].append(inputs)
        wired["latest"]["ci"] = {"data": {"state": "red"}}  # a refresh lands meanwhile
        return "CI is green."

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    assert _tick() == 0 and "records" not in wired


def test_a_blank_reply_replaces_nothing(monkeypatch) -> None:
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import member_dashboard

    sent: list[Any] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(member_dashboard, "_newest_unit", lambda _slot: "unit-1")
    monkeypatch.setattr(
        crew_log_emit, "on_dashboard_custom", lambda *a, **k: sent.append(a) or True
    )
    assert page_summaries._record("s1", "ada-bot", "ada", "ci_summary", " \n\t ") is False
    assert sent == []


def test_no_page_data_goes_to_a_model_with_the_crew_dashboard_off(wired, monkeypatch) -> None:
    from kiro_crew import members

    monkeypatch.setattr(members, "crew_panel_enabled", lambda: False)
    assert _tick() == 0 and wired["calls"] == []


def test_a_paused_bot_starts_no_summary_model_turn(wired, monkeypatch) -> None:
    from kiro_crew import crew_pause

    monkeypatch.setattr(crew_pause, "root_paused", lambda slot: slot == "slot-1")
    assert _tick() == 0 and wired["calls"] == []
    assert "tried" not in (page_summaries._read_book().get("ada-bot") or {}).get("ci_summary", {})


def test_a_definition_removed_during_an_earlier_call_is_not_sent(wired, monkeypatch) -> None:
    two = {**SUMMARY, "name": "deploys_summary", "from": ["deploys"]}
    applied = [[SUMMARY, two]]
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: applied[0])
    wired["latest"]["deploys"] = {"data": {"ok": 3}}

    async def summarize(_state, summary, inputs, _slot, *_rest):
        wired["calls"].append(summary["name"])
        applied[0] = [SUMMARY]  # the owner applies a page without the second one
        return "ok"

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    _tick()
    assert wired["calls"] == ["ci_summary"]


@pytest.mark.parametrize("change", ["switch_off", "paused", "page_replaced"])
def test_nothing_is_sent_when_things_change_while_a_session_is_had(monkeypatch, change) -> None:
    from types import SimpleNamespace

    from kiro_crew import crew_pause, llm_helpers, members
    from kiro_crew.config import loader

    cfg = SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda _role: "auto"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(members, "crew_panel_enabled", lambda: True)
    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: False)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    sent: list[str] = []

    async def model(_sessions, prompt, *, confirm_session=None, **_kw):
        # The session is had; the change lands before the prompt goes out.
        if change == "switch_off":
            monkeypatch.setattr(members, "crew_panel_enabled", lambda: False)
        elif change == "paused":
            monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: True)
        else:
            monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [])
        if confirm_session is not None:
            await confirm_session(object())
        sent.append(prompt)
        return "answer"

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    text = asyncio.run(
        page_summaries._summarize(None, SUMMARY, {"ci": {"state": "green"}}, "s1", "ada-bot")
    )
    assert text == "" and sent == []


def test_a_cold_fold_is_primed_in_the_background_and_read_warm(monkeypatch) -> None:
    """No cold fold on a gateway thread: the prime folds it, the worker waits for it and
    reads the warm cell, so the tick that found it cold still runs."""
    from types import SimpleNamespace

    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady

    reads: list[bool] = []
    primed: list[str] = []
    warm = [False]

    def read(_slot, _name, *, cold=True, **_kw):
        reads.append(cold)
        if not warm[0]:
            raise SlotFoldNotReady(_slot)
        return SimpleNamespace(value={"latest": {"ci": {"data": {"state": "red"}}}})

    def schedule(slot, name, **_kw):
        primed.append(name)
        warm[0] = True  # the background prime publishes the cell
        return True

    monkeypatch.setattr(projection, "read_slot_projection", read)
    monkeypatch.setattr(slot_prime, "schedule", schedule)
    monkeypatch.setattr(slot_prime, "wait", lambda *_a: True)
    assert page_summaries.latest_records("s1") == {"ci": {"data": {"state": "red"}}}
    assert reads == [False, False] and primed == ["custom"]


def test_a_prime_that_does_not_settle_leaves_nothing_due(monkeypatch) -> None:
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady

    def never(_slot, _name, **_kw):
        raise SlotFoldNotReady(_slot)

    monkeypatch.setattr(projection, "read_slot_projection", never)
    monkeypatch.setattr(slot_prime, "schedule", lambda *_a, **_k: True)
    monkeypatch.setattr(slot_prime, "wait", lambda *_a: False)
    assert page_summaries.latest_records("s1") == {}


def test_a_prompt_refused_before_it_is_sent_books_no_floor(wired, monkeypatch) -> None:
    """A pause that lands while the session is had stops the prompt; the Resume's next
    tick runs at once, not after the floor."""
    from kiro_crew import crew_pause

    paused = [False]
    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: paused[0])

    async def refused(_state, summary, _inputs, slot, slug, names, digest):
        paused[0] = True  # the owner pauses while the session is had
        try:
            await _sent(slug, summary, slot, names, digest)
        except page_summaries._NotSent:
            return ""
        raise AssertionError("the prompt went out for a paused Bot")

    monkeypatch.setattr(page_summaries, "_summarize", refused)
    assert _tick() == 0
    assert "tried" not in (page_summaries._read_book().get("ada-bot") or {}).get("ci_summary", {})
    paused[0] = False
    monkeypatch.setattr(page_summaries, "_summarize", wired["summarize"])
    wired["clock"].advance(60)
    assert _tick() == 1


def test_no_model_call_while_the_crew_log_does_not_record(wired, monkeypatch) -> None:
    """An answer the crew log cannot take is not paid for, Heartbeat after Heartbeat."""
    from kiro_crew.crew_log import emit as crew_log_emit

    monkeypatch.setattr(crew_log_emit, "enabled", lambda: False)
    assert _tick() == 0 and wired["calls"] == []


def test_a_newer_source_record_stops_the_prompt_and_runs_at_once(wired, monkeypatch) -> None:
    """A refresh that lands while the session is had makes the prompt's data old: it is
    not sent, books no floor, and the next tick summarizes the newer record."""

    async def superseded(_state, summary, _inputs, slot, slug, names, digest):
        wired["latest"]["ci"] = {"data": {"state": "red"}}  # a refresh lands meanwhile
        try:
            await _sent(slug, summary, slot, names, digest)
        except page_summaries._NotSent:
            return ""
        raise AssertionError("the prompt went out over superseded data")

    monkeypatch.setattr(page_summaries, "_summarize", superseded)
    assert _tick() == 0
    assert "tried" not in (page_summaries._read_book().get("ada-bot") or {}).get("ci_summary", {})
    monkeypatch.setattr(page_summaries, "_summarize", wired["summarize"])
    assert _tick() == 1
    assert wired["calls"] == [{"ci": {"state": "red"}}]


@pytest.mark.parametrize("where", ["from", "key"])
def test_a_refused_summary_never_echoes_a_credential(where: str) -> None:
    """The refusal is the save's HTTP reply: a credential pasted into ``from`` or used
    as a key comes back masked."""
    secret = github_classic()
    summary = {**SUMMARY, "from": [secret]} if where == "from" else {**SUMMARY, secret: 1}
    with pytest.raises(ArtifactValidationError) as info:
        _canon([summary])
    assert secret not in str(info.value)


def test_a_pause_while_the_send_permit_is_awaited_sends_nothing_and_books_nothing(
    monkeypatch, tmp_path
) -> None:
    """The session check passes, another turn holds the permit, the owner pauses: the
    send gate refuses, and no floor is booked."""
    from types import SimpleNamespace

    from kiro_crew import crew_pause, llm_helpers, members
    from kiro_crew.config import loader
    from kiro_crew.crew_log import emit as crew_log_emit

    cfg = SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda _role: "auto"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(page_summaries, "_book_path", lambda: tmp_path / page_summaries.BOOK_NAME)
    monkeypatch.setattr(members, "crew_panel_enabled", lambda: True)
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    paused = [False]
    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: paused[0])
    seen: dict[str, Any] = {}

    async def model(_sessions, prompt, *, confirm_session=None, prompt_gate=None, **kw):
        seen.update(kw)
        await confirm_session(object())
        paused[0] = True  # the owner pauses while the permit is awaited
        prompt_gate()
        seen["sent"] = prompt
        return "answer"

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    text = asyncio.run(
        page_summaries._summarize(None, SUMMARY, {"ci": {"state": "green"}}, "s1", "ada-bot")
    )
    assert text == "" and "sent" not in seen
    assert seen["retry_rejected_model"] is False  # no second prompt inside the floor
    assert "tried" not in (page_summaries._read_book().get("ada-bot") or {}).get("ci_summary", {})


def test_a_prompt_holding_a_credential_is_refused_without_repeating_it() -> None:
    secret = github_classic()
    with pytest.raises(ArtifactValidationError) as info:
        _canon([{**SUMMARY, "prompt": f"Say whether CI is healthy. Token: {secret}"}])
    assert secret not in str(info.value)


def test_the_send_gate_reads_nothing_from_disk(monkeypatch) -> None:
    """The transport calls it on the loop under its write lock: memory only."""
    from kiro_crew import crew_pause

    def no_disk(*_a, **_k):
        raise AssertionError("the send gate read from disk")

    for name in ("applied_summaries", "latest_records", "_may_reach_model", "_mark_attempt"):
        monkeypatch.setattr(page_summaries, name, no_disk)
    from kiro_crew.crew_log import emit as crew_log_emit

    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    paused = [False]
    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: paused[0])
    page_summaries._send_gate("s1")
    paused[0] = True
    with pytest.raises(page_summaries._NotSent):
        page_summaries._send_gate("s1")


def test_a_record_of_another_type_does_not_stop_a_due_summary(wired, monkeypatch) -> None:
    """A Bot-wide tick (another type's record, a Heartbeat) during the session wait
    leaves this summary's own data current, so its prompt still goes out."""

    async def summarize(_state, summary, inputs, slot, slug, names, digest):
        page_summaries._AGAIN.add(slug)  # another type's record lands meanwhile
        wired["latest"]["tickets"] = {"data": {"open": 3}}
        await _sent(slug, summary, slot, names, digest)
        wired["calls"].append(inputs)
        return "CI is green."

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    assert _tick() == 1


def test_a_field_the_page_withholds_never_reaches_the_prompt() -> None:
    latest = {"ci": {"data": {"state": "green", "worker_session_key": "slot-secret-1"}}}
    inputs, _digest = page_summaries._inputs_of(SUMMARY, latest)
    assert "worker_session_key" not in json.dumps(inputs)
    other, digest2 = page_summaries._inputs_of(
        SUMMARY, {"ci": {"data": {"state": "green", "worker_session_key": "slot-secret-2"}}}
    )
    assert digest2 == _digest  # a change to a withheld field alone runs no model


def test_switching_the_crew_dashboard_off_while_a_prompt_waits_stops_the_send(
    monkeypatch,
) -> None:
    """The send gate reads the switch from the live config snapshot, in memory."""
    from types import SimpleNamespace

    from kiro_crew import crew_pause
    from kiro_crew.config import live
    from kiro_crew.crew_log import emit as crew_log_emit

    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: False)
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    snap = SimpleNamespace(degraded_sections=set(), agent=SimpleNamespace(crew_panel=True))
    monkeypatch.setattr(live, "snapshot", lambda: snap)
    page_summaries._send_gate("s1")
    snap.agent.crew_panel = False  # the owner switches it off during the wait
    with pytest.raises(page_summaries._NotSent):
        page_summaries._send_gate("s1")
    snap.agent.crew_panel = True
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: False)
    with pytest.raises(page_summaries._NotSent):
        page_summaries._send_gate("s1")


def test_a_stop_between_the_record_and_the_book_leaves_no_wrong_summary(wired) -> None:
    """The record carries its inputs' digest, so a book that still names the earlier
    digest (the stop came before its write) cannot make the shown summary look current."""
    assert _tick() == 1  # green summarized
    wired["latest"]["ci"] = {"data": {"state": "red"}}
    wired["clock"].advance(page_summaries.FLOOR_S + 1)
    book = page_summaries._read_book()
    green_row = dict(book["ada-bot"]["ci_summary"])
    assert _tick() == 1  # red summarized
    # The stop: the red record landed, the book still holds the green row.
    book = page_summaries._read_book()
    book["ada-bot"]["ci_summary"] = green_row
    page_summaries._write_book(book)
    wired["latest"]["ci"] = {"data": {"state": "green"}}  # CI back to green
    wired["clock"].advance(page_summaries.FLOOR_S + 1)
    assert _tick() == 1  # the red text on the page is replaced
    assert wired["records"][-1] == "CI is green."


def test_summary_text_goes_through_the_platform_redactor(monkeypatch) -> None:
    from kiro_crew.platform import context

    monkeypatch.setattr(context, "redact_via_context", lambda text: text.replace("hush", "[X]"))
    assert page_summaries._clean("CI is green, hush") == "CI is green, [X]"


def test_the_data_change_check_runs_off_the_event_loop(wired, monkeypatch) -> None:
    """``due`` redacts and hashes every source: on the loop, a large record would stall
    every other request, so it runs in a worker thread."""
    import threading

    real_due = page_summaries.due
    threads: list[int] = []
    loop_thread: list[int] = []

    def watched(*args, **kwargs):
        threads.append(threading.get_ident())
        return real_due(*args, **kwargs)

    monkeypatch.setattr(page_summaries, "due", watched)

    async def run() -> int:
        loop_thread.append(threading.get_ident())
        return await page_summaries.run_due(None, "ada-bot", "ada", "slot-1")

    assert asyncio.run(run()) == 1
    assert threads and loop_thread[0] not in threads
