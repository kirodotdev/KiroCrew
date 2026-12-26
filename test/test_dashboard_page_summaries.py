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


def _NO_AUDIT(_summary: Any, _on: bool) -> None:
    """The security log, which these tests do not look at."""


#: The real model step, before ``wired`` stubs it.
_REAL_SUMMARIZE = page_summaries._summarize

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
    # Through the write gate, with today's policy, as a save is.
    return pkg.validate_package(package)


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


async def _sent(slug, summary, slot, digest):
    """What the real call does before the prompt goes out: the session's check, which
    takes the call's place, then the memory-only send gate after the permit. The
    pause key is the slot here (``_pause_key`` is patched to it)."""
    await page_summaries._confirm_still_wanted(slug, summary, slot, digest, slot)
    page_summaries._send_gate(slot)


def _booked(slug: str = "ada-bot") -> list[Any]:
    """The Bot's call places in the book."""
    rows = page_summaries._read_book().get(slug) or {}
    return list(rows.get(page_summaries.CALLS_KEY) or [])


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
    monkeypatch.setattr(page_summaries, "_REVOKED", set())
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    monkeypatch.setattr(page_summaries, "latest_records", lambda _slot, **_k: world["latest"])
    # The Bot's pause is held on its DM binding's slot: here, the page's own.
    monkeypatch.setattr(page_summaries, "_pause_key", lambda _slug: "slot-1")
    # The owner turned every summary on: the tests below are about what happens then
    # (``test_no_call_is_sent_before_the_owner_turns_a_summary_on`` is about before).
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "summaries-on.json")
    world["yes"] = "all"
    real_turned_on = page_summaries.turned_on

    def turned_on(slug: str) -> frozenset[str]:
        if world["yes"] == "all":
            return frozenset(
                page_summaries.definition_digest(s) for s in page_summaries.applied_summaries(slug)
            )
        return real_turned_on(slug)

    monkeypatch.setattr(page_summaries, "turned_on", turned_on)
    from kiro_crew.crew_log import emit as crew_log_emit

    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)

    async def summarize(_state, summary, inputs, slot, slug="", digest=""):
        # As the real call does: the pre-send check takes the place, then the prompt.
        await _sent(slug, summary, slot, digest)
        world["calls"].append(inputs)
        return f"CI is {inputs['ci']['state']}."

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    world["summarize"] = summarize

    def record(_slot, _slug, _member, name, text, digest="", _blank=False):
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


def test_no_call_is_sent_before_the_owner_turns_a_summary_on(wired, monkeypatch) -> None:
    """Off until the machine owner turns it on, as a refresh script is: no model call,
    no note and no place taken before the yes; a changed prompt needs a new one."""
    wired["yes"] = "file"  # the real turned-on list, empty
    wired["latest"]["ci"] = {"data": {"log": "x" * page_summaries.MAX_INPUT_CHARS}}
    assert _tick() == 0  # not even the over-budget note
    wired["latest"]["ci"] = {"data": {"state": "green"}}
    assert _tick() == 0 and wired["calls"] == [] and _booked() == []
    assert "records" not in wired
    page_summaries.turn_on("ada-bot", page_summaries.definition_digest(SUMMARY), audit=_NO_AUDIT)
    assert _tick() == 1 and len(wired["calls"]) == 1
    # A new prompt is another summary: off until it is turned on in its turn.
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    wired["latest"]["ci"] = {"data": {"state": "red"}}
    # No call for it; the earlier definition's answer is cleared, not left as its own.
    assert _tick() == 1 and len(wired["calls"]) == 1 and wired["records"][-1] == ""
    page_summaries.turn_on("ada-bot", page_summaries.definition_digest(shorter), audit=_NO_AUDIT)
    assert _tick() == 1 and len(wired["calls"]) == 2
    # Only the page in force's definitions are kept.
    assert page_summaries.turned_on("ada-bot") == {page_summaries.definition_digest(shorter)}


def test_a_turned_on_list_that_cannot_be_read_is_an_error_never_off(monkeypatch, tmp_path) -> None:
    """One reader, strict: only a missing list is empty, so an unreadable one is never
    taken for "off"."""
    path = tmp_path / "on.json"
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: path)
    assert page_summaries.turned_on("ada-bot") == frozenset()
    deep = "[" * 100_000 + "]" * 100_000  # the decoder's own recursion limit
    for body in ("{not json", '{"a": 1}', "", '["d1", 2]', deep):
        path.write_text(body, encoding="utf-8")
        with pytest.raises(page_summaries.TurnedOnUnreadable):
            page_summaries.turned_on("ada-bot")
    assert not hasattr(page_summaries, "_turned_on_strict")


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
        wired["clock"].advance(page_summaries.WINDOW_S)
    assert started == [] and wired["calls"] == []
    assert book.read_text(encoding="utf-8") == body


def test_a_change_runs_the_model_once(wired) -> None:
    _tick()
    wired["clock"].advance(3600)
    wired["latest"] = {"ci": {"data": {"state": "red"}}}
    assert _tick() == 1
    assert _tick() == 0
    assert wired["records"] == ["CI is green.", "CI is red."]


def test_a_bot_makes_at_most_its_hourly_calls_whatever_its_summaries_are_named(
    wired, monkeypatch
) -> None:
    """Counted for the Bot, not per summary name: flapping data and a summary renamed
    on every apply still make at most CALLS_PER_HOUR calls in the window."""
    for i in range(page_summaries.CALLS_PER_HOUR + 10):
        name = f"ci_summary_{i}"
        monkeypatch.setattr(
            page_summaries, "applied_summaries", lambda _s, n=name: [{**SUMMARY, "name": n}]
        )
        wired["latest"]["ci"] = {"data": {"state": "red" if i % 2 else "green"}}
        _tick()
        wired["clock"].advance(60)
    assert len(wired["calls"]) == page_summaries.CALLS_PER_HOUR
    wired["clock"].advance(page_summaries.WINDOW_S)
    wired["latest"]["ci"] = {"data": {"state": "amber"}}
    assert _tick() == 1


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
    # The old answer is blanked first, as another definition's, then the new one lands.
    assert _tick() == 2
    assert len(wired["calls"]) == 2 and wired["records"][-2:] == ["", "CI is green."]


def test_a_failed_call_counts_against_the_limit(wired, monkeypatch) -> None:
    async def fails(_state, summary, inputs, slot, slug, digest):
        # The prompt goes out (its pre-send check takes the place), then the call fails.
        await _sent(slug, summary, slot, digest)
        wired["calls"].append(inputs)
        return ""

    monkeypatch.setattr(page_summaries, "_summarize", fails)
    for _ in range(page_summaries.CALLS_PER_HOUR + 5):
        assert _tick() == 0
        wired["clock"].advance(30)
    assert len(wired["calls"]) == page_summaries.CALLS_PER_HOUR  # not one per tick past it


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


def test_a_summary_that_left_the_fold_runs_again(wired) -> None:
    _tick()
    del wired["latest"]["ci_summary"]  # evicted, or overwritten by another writer
    wired["clock"].advance(60)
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


def test_a_bots_book_rows_are_bounded_and_the_written_one_stays(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(page_summaries, "_book_path", lambda: tmp_path / "book.json")
    page_summaries._write_book(
        {"ada-bot": {f"old_{i}": {"hash": "h", "at": float(i)} for i in range(40)}}
    )
    page_summaries._mark("ada-bot", "ci_summary", "h2", 1000.0)
    rows = page_summaries._read_book()["ada-bot"]
    assert len(rows) == page_summaries.MAX_BOOK_ROWS and rows["ci_summary"]["hash"] == "h2"
    # The rows touched longest ago went first.
    assert "old_0" not in rows and "old_39" in rows


def test_a_bots_delete_drops_its_book_rows(wired, monkeypatch) -> None:
    _tick()
    renamed = {**SUMMARY, "name": "ci_status"}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [renamed])
    wired["clock"].advance(3600)
    _tick()
    # A renamed summary's old row stays (hashes and times only) until the Bot goes.
    assert set(page_summaries._read_book()["ada-bot"]) == {
        SUMMARY["name"],
        "ci_status",
        page_summaries.CALLS_KEY,
    }
    page_summaries.forget("ada-bot")
    assert "ada-bot" not in page_summaries._read_book()


def test_a_result_for_a_definition_replaced_during_the_call_is_dropped(wired, monkeypatch) -> None:
    applied = [[SUMMARY]]
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: applied[0])

    async def summarize(_state, summary, inputs, slot, slug, digest):
        await _sent(slug, summary, slot, digest)  # sent
        wired["calls"].append(inputs)
        applied[0] = [{**SUMMARY, "prompt": "Say it shorter."}]  # a new page lands meanwhile
        return "stale answer"

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    assert _tick() == 0
    assert "records" not in wired  # nothing written over the new page
    assert "ci_summary" not in page_summaries._read_book()["ada-bot"]


@pytest.mark.skipif(__import__("os").name == "nt", reason="flock: POSIX file-description locks")
def test_the_book_is_locked_against_another_process(wired) -> None:
    from kiro_crew import platform_compat

    path = f"{page_summaries._book_path()}.lock"
    with page_summaries._book_locked():
        # Another open of the lock file stands in for another process's.
        with platform_compat.open_lock_file(path) as other, pytest.raises(OSError):
            with platform_compat.file_lock(other, exclusive=True, wait=False):
                pass


def test_an_over_budget_note_is_not_held_by_the_limit(wired) -> None:
    assert _tick() == 1  # a summary, which takes a place
    wired["clock"].advance(60)
    wired["latest"]["ci"] = {"data": {"log": "x" * page_summaries.MAX_INPUT_CHARS}}
    assert _tick() == 1
    assert wired["records"][-1].startswith("Not summarized: its data is ")


def test_an_apply_holding_the_page_lock_is_waited_for_and_rechecked(monkeypatch) -> None:
    import threading

    from kiro_crew.dashboard_templates import instance as instance_store

    applied = [[SUMMARY]]
    written: list[str] = []
    seen: list[list[dict[str, Any]]] = []

    def applied_now(_slug: str) -> list[dict[str, Any]]:
        seen.append(applied[0])
        return applied[0]

    monkeypatch.setattr(page_summaries, "applied_summaries", applied_now)
    monkeypatch.setattr(page_summaries, "_record", lambda *a: written.append(a[-1]) or True)
    # The append must get the lock, not run out its wait: a timed-out wait answers False
    # too, which would pass without the recheck under the lock ever running.
    monkeypatch.setattr(instance_store, "_LOCK_TIMEOUT_SECS", FALLBACK_TIMEOUT_SECS)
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
    try:
        with instance_store.write_lock("ada-bot"):  # an apply in flight
            append.start()
            assert refused.wait(FALLBACK_TIMEOUT_SECS)  # the append waits for the apply
            applied[0] = [{**SUMMARY, "name": "ci_status"}]  # the apply commits a new page
    finally:
        # Reaped whatever the assertion above did: the lock is released by now.
        append.join(FALLBACK_TIMEOUT_SECS)
    assert not append.is_alive()
    assert result == [False] and written == []  # re-checked under the lock: dropped
    assert seen[-1] == [{**SUMMARY, "name": "ci_status"}]  # it read the new page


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


def test_an_answer_for_data_that_changed_during_the_call_is_kept_and_redone(
    wired, monkeypatch
) -> None:
    """Kept with its own time and the inputs it was made from: the page shows it, and
    the next run finds it behind and redoes it."""
    real = wired["summarize"]

    async def summarize(state, summary, inputs, slot, slug="", digest=""):
        text = await real(state, summary, inputs, slot, slug, digest)
        wired["latest"]["ci"] = {"data": {"state": "red"}}  # a refresh lands meanwhile
        return text

    monkeypatch.setattr(page_summaries, "_summarize", summarize)
    assert _tick() == 1 and wired["records"] == ["CI is green."]
    monkeypatch.setattr(page_summaries, "_summarize", real)
    assert _tick() == 1 and wired["records"] == ["CI is green.", "CI is red."]
    assert _tick() == 0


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
    assert _booked() == []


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
    monkeypatch.setattr(page_summaries, "_pause_key", lambda _slug: "s1")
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


def test_a_cold_fold_is_never_built_or_waited_for_nothing_is_due(monkeypatch) -> None:
    """A summary reads only what is already folded, as the refresh bar does: a cold
    fold starts no build (the page's own read builds it) and nothing is due."""
    from kiro_crew.crew_log import projection, slot_prime
    from kiro_crew.crew_log.projection_slot_memo import SlotFoldNotReady

    reads: list[bool] = []

    def cold(_slot: str, _name: str, *, cold: bool = True, **_kw: Any) -> Any:
        reads.append(cold)
        raise SlotFoldNotReady(_slot)

    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("a summary asked for the fold to be built")

    monkeypatch.setattr(projection, "read_slot_projection", cold)
    monkeypatch.setattr(slot_prime, "schedule", never)
    monkeypatch.setattr(slot_prime, "wait", never)
    assert page_summaries.latest_records("s1") == {} and reads == [False]


def test_a_prompt_refused_before_it_is_sent_takes_no_place(wired, monkeypatch) -> None:
    """A pause that lands while the session is had stops the prompt; the Resume's next
    tick runs at once."""
    from kiro_crew import crew_pause

    paused = [False]
    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: paused[0])

    async def refused(_state, summary, _inputs, slot, slug, digest):
        paused[0] = True  # the owner pauses while the session is had
        try:
            await _sent(slug, summary, slot, digest)
        except page_summaries._NotSent:
            return ""
        raise AssertionError("the prompt went out for a paused Bot")

    monkeypatch.setattr(page_summaries, "_summarize", refused)
    assert _tick() == 0
    assert _booked() == []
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
    not sent, takes no place, and the next tick summarizes the newer record."""

    async def superseded(_state, summary, _inputs, slot, slug, digest):
        wired["latest"]["ci"] = {"data": {"state": "red"}}  # a refresh lands meanwhile
        try:
            await _sent(slug, summary, slot, digest)
        except page_summaries._NotSent:
            return ""
        raise AssertionError("the prompt went out over superseded data")

    monkeypatch.setattr(page_summaries, "_summarize", superseded)
    assert _tick() == 0
    assert _booked() == []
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
    send gate refuses, and no place is taken."""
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
    monkeypatch.setattr(page_summaries, "_pause_key", lambda _slug: "s1")
    # Turned on, so the session check passes and the send gate is what refuses.
    monkeypatch.setattr(
        page_summaries,
        "turned_on",
        lambda _slug: frozenset({page_summaries.definition_digest(SUMMARY)}),
    )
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
    assert seen["retry_rejected_model"] is False  # no second prompt on the one place
    assert paused[0] is True  # it was the send gate, after the session check, that refused
    assert _booked() == []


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

    for name in (
        "applied_summaries",
        "latest_records",
        "_may_reach_model",
        "_book_call",
        "_pause_key",
    ):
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

    async def summarize(_state, summary, inputs, slot, slug, digest):
        page_summaries._AGAIN.add(slug)  # another type's record lands meanwhile
        wired["latest"]["tickets"] = {"data": {"open": 3}}
        await _sent(slug, summary, slot, digest)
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
    book = page_summaries._read_book()
    green_row = dict(book["ada-bot"]["ci_summary"])
    assert _tick() == 1  # red summarized
    # The stop: the red record landed, the book still holds the green row.
    book = page_summaries._read_book()
    book["ada-bot"]["ci_summary"] = green_row
    page_summaries._write_book(book)
    wired["latest"]["ci"] = {"data": {"state": "green"}}  # CI back to green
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


def _model_world(monkeypatch, tmp_path) -> None:
    """The real ``_summarize`` up to the model call: config, switch, book and pause."""
    from types import SimpleNamespace

    from kiro_crew import crew_pause, members
    from kiro_crew.config import loader
    from kiro_crew.crew_log import emit as crew_log_emit

    cfg = SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda _role: "auto"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(page_summaries, "_book_path", lambda: tmp_path / page_summaries.BOOK_NAME)
    monkeypatch.setattr(members, "crew_panel_enabled", lambda: True)
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: False)
    monkeypatch.setattr(page_summaries, "_pause_key", lambda _slug: "")
    monkeypatch.setattr(page_summaries, "latest_records", lambda _slot, **_k: {})
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    monkeypatch.setattr(
        page_summaries,
        "turned_on",
        lambda _slug: frozenset({page_summaries.definition_digest(SUMMARY)}),
    )


class _Session:
    """A background session: its own conversation, or the ONE shared ``_bg`` one."""

    def __init__(self, history: list[str], shared: bool) -> None:
        self.history = history
        if shared:
            self.shares_background_conversation = True


def test_each_summary_call_has_a_conversation_of_its_own(monkeypatch, tmp_path) -> None:
    """Two Bots summarize at once: each prompt goes into a conversation nobody else's
    prompt is in, and a shared background conversation gets no prompt at all."""
    from kiro_crew import llm_helpers

    _model_world(monkeypatch, tmp_path)
    shared: list[str] = []
    mode = ["own"]
    conversations: list[list[str]] = []

    async def model(_sessions, prompt, *, confirm_session=None, prompt_gate=None, **_kw):
        history: list[str] = shared if mode[0] == "shared" else []
        session = _Session(history, shared=mode[0] == "shared")
        await confirm_session(session)
        await asyncio.sleep(0)  # the other Bot's call runs in between
        prompt_gate()
        history.append(prompt)
        conversations.append(history)
        await asyncio.sleep(0)
        return "ok"

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    a = {"ci": {"state": "ada-only-green"}}
    b = {"ci": {"state": "bea-only-red"}}

    async def both() -> list[str]:
        return list(
            await asyncio.gather(
                page_summaries._summarize(None, SUMMARY, a, "slot-a", "ada-bot"),
                page_summaries._summarize(None, SUMMARY, b, "slot-b", "bea-bot"),
            )
        )

    assert asyncio.run(both()) == ["ok", "ok"]
    assert len(conversations) == 2
    for history in conversations:
        assert len(history) == 1  # nothing before it, nothing of the other Bot's
    text = {("ada" if "ada-only" in h[0] else "bea"): h[0] for h in conversations}
    assert "bea-only" not in text["ada"] and "ada-only" not in text["bea"]
    mode[0] = "shared"
    # Said in the field, as an over-budget note is: nothing sent, no place taken.
    assert asyncio.run(both()) == [page_summaries.SHARED_SESSION_TEXT] * 2
    assert shared == []  # no page data into a conversation other callers share
    # A refusal at the shared session keeps its place, so such refusals (each one
    # recycles the shared session) are held to the hourly limit too.
    assert all(len(_booked(slug)) == 2 for slug in ("ada-bot", "bea-bot"))


def test_a_summary_the_current_policy_refuses_is_off_and_its_page_still_opens(
    wired, monkeypatch
) -> None:
    from kiro_crew.artifact_store import dashboard_summaries

    secret = github_classic()
    flagged = {**SUMMARY, "prompt": f"Say whether CI is healthy. {secret}"}
    other = {**SUMMARY, "name": "ci_status"}
    stored = {
        "kind": pkg.DASHBOARD_KIND,
        "bound_to": "crewmate:ada",
        "model": {
            "types": {"ci": {"type": "object", "source": {"fold": "custom", "path": "latest.ci"}}}
        },
        "view": {"html": "<p>ci</p>"},
        "theme": {"tokens": {}},
        "refresh": [{"type": "ci", "every_min": 10, "script": SRC}],
        "summaries": [flagged, other],
    }
    # Saved before the redactor learned this shape: the stored read still opens it.
    page = pkg.parse_package(json.dumps(stored))
    assert [s["name"] for s in page["summaries"]] == ["ci_status", "ci_summary"]
    assert dashboard_summaries.refused_by_policy(flagged)
    assert not dashboard_summaries.refused_by_policy(other)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: page["summaries"])
    assert _tick() == 1  # only the other summary ran
    assert all(secret not in json.dumps(call) for call in wired["calls"])
    assert "ci_status" in wired["latest"] and "ci_summary" not in wired["latest"]


@pytest.mark.parametrize(
    "rows",
    [
        {"ci_summary": [1, 2]},
        {"ci_summary": "x", page_summaries.CALLS_KEY: {"not": "a list"}},
        {page_summaries.CALLS_KEY: ["x", True, None]},
    ],
    ids=["row-is-a-list", "row-and-calls-bad", "bad-call-times"],
)
def test_a_bad_book_row_is_dropped_and_the_summary_runs(wired, rows) -> None:
    page_summaries._write_book({"ada-bot": rows})
    assert _tick() == 1
    book = page_summaries._read_book()["ada-bot"]
    assert isinstance(book["ci_summary"], dict) and len(_booked()) == 1


def test_the_pause_is_read_on_the_bots_dm_binding_not_the_page_slot(wired, monkeypatch) -> None:
    """The page's slot and the DM binding's can differ (a store change before the
    thread is reopened): the pause is held on the binding's, so that one is asked."""
    from kiro_crew import crew_pause

    monkeypatch.setattr(page_summaries, "_pause_key", lambda _slug: "dm-binding-slot")
    monkeypatch.setattr(crew_pause, "root_paused", lambda key: key == "dm-binding-slot")
    assert _tick() == 0 and wired["calls"] == []


def test_a_runtime_that_fell_back_to_the_shared_session_is_said_and_held_to_the_limit(
    wired, monkeypatch
) -> None:
    """The backend has sessions of its own, but this call got the shared one: nothing
    is sent, the note is written, and the place stays taken, so such refusals (each
    one recycles the shared session) are held to the hourly limit."""
    from types import SimpleNamespace

    from kiro_crew import llm_helpers, members
    from kiro_crew.config import loader

    cfg = SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda _role: "auto"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))
    monkeypatch.setattr(members, "crew_panel_enabled", lambda: True)
    prompts: list[str] = []

    async def model(_sessions, prompt, *, confirm_session=None, **_kw):
        await confirm_session(_Session([], shared=True))
        prompts.append(prompt)
        return "never"

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    monkeypatch.setattr(page_summaries, "_summarize", _REAL_SUMMARIZE)
    assert _tick() == 1
    assert prompts == [] and len(_booked()) == 1
    assert wired["records"] == [page_summaries.SHARED_SESSION_TEXT]


def test_a_backend_without_its_own_sessions_is_said_once_and_cleared_when_it_has_them(
    wired, monkeypatch
) -> None:
    """No shared session is had, no place taken, and the note is written once however
    the data moves; once the backend has its own sessions again the summary runs."""
    from types import SimpleNamespace

    runtime = [False]
    state = SimpleNamespace(
        sessions=SimpleNamespace(_bg_backend_supports_runtime=lambda: runtime[0])
    )

    def tick() -> int:
        return asyncio.run(page_summaries.run_due(state, "ada-bot", "ada", "slot-1"))

    assert tick() == 1 and wired["calls"] == [] and _booked() == []
    assert wired["records"] == [page_summaries.SHARED_SESSION_TEXT]
    wired["latest"]["ci"] = {"data": {"state": "red"}}
    assert tick() == 0 and len(wired["records"]) == 1  # not written again
    runtime[0] = True  # the owner switched to a backend with sessions of its own
    assert tick() == 1 and wired["records"][-1] == "CI is red."


def test_a_place_counts_from_the_latest_its_prompt_can_go_out(monkeypatch, tmp_path) -> None:
    """Another turn can hold the send permit up to the drive's bound: the place counts
    from then, so 24 sends never fit one rolling hour, with nothing to settle later."""
    from kiro_crew import llm_helpers

    _model_world(monkeypatch, tmp_path)
    clock = ManualClock(start=1000.0)
    clock.install(monkeypatch, page_summaries)

    async def model(_sessions, prompt, *, confirm_session=None, prompt_gate=None, **_kw):
        await confirm_session(_Session([], shared=False))
        clock.advance(20)  # the send permit is held by another turn
        prompt_gate()
        return "ok"

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    asyncio.run(
        page_summaries._summarize(None, SUMMARY, {"ci": {"state": "green"}}, "s1", "ada-bot")
    )
    assert _booked() == [1000.0 + page_summaries.TIMEOUT_S]


def test_a_summary_the_policy_refuses_writes_no_over_budget_note_either(wired, monkeypatch) -> None:
    secret = github_classic()
    flagged = {**SUMMARY, "prompt": f"Say whether CI is healthy. {secret}"}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [flagged])
    wired["latest"] = {"ci": {"data": {"log": "x" * page_summaries.MAX_INPUT_CHARS}}}
    assert _tick() == 0 and "records" not in wired


def test_a_clock_stepped_back_does_not_lift_the_limit() -> None:
    rows = {page_summaries.CALLS_KEY: [1000.0 + i for i in range(page_summaries.CALLS_PER_HOUR)]}
    assert page_summaries.calls_left(rows, 950.0) == 0  # the clock went back 50 s
    assert page_summaries.calls_left(rows, 1000.0 + page_summaries.WINDOW_S) == 1


def test_a_place_far_in_the_future_holds_the_limit_an_hour_at_most(monkeypatch, tmp_path) -> None:
    """A host whose clock was years ahead booked these: they count as the latest a place
    is ever taken for, and are kept so, so the summaries stop for an hour at most."""
    monkeypatch.setattr(page_summaries, "_book_path", lambda: tmp_path / "book.json")
    far = 10_000_000_000.0
    page_summaries._write_book({"ada-bot": {page_summaries.CALLS_KEY: [far] * 24}})
    assert page_summaries._book_call("ada-bot", 1000.0, 1060.0) is False
    later = 1000.0 + page_summaries.TIMEOUT_S + page_summaries.WINDOW_S
    assert page_summaries._book_call("ada-bot", later, later + 60) is True


def test_a_yes_to_a_definition_the_page_no_longer_holds_turns_nothing_on(
    monkeypatch, tmp_path
) -> None:
    """The owner was shown one prompt; the page now holds another under the same name:
    that yes is to what was shown, so nothing is turned on."""
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    shown = page_summaries.definition_digest(SUMMARY)
    assert page_summaries.turn_on("ada-bot", shown, audit=_NO_AUDIT) is None
    assert page_summaries.turned_on("ada-bot") == frozenset()


def test_the_shared_note_says_nothing_before_every_source_has_a_record(wired) -> None:
    """A cold fold reads as no record: the note is not written, as a summary is not."""
    from types import SimpleNamespace

    state = SimpleNamespace(sessions=SimpleNamespace(_bg_backend_supports_runtime=lambda: False))
    wired["latest"] = {}
    assert asyncio.run(page_summaries.run_due(state, "ada-bot", "ada", "slot-1")) == 0
    assert "records" not in wired


def test_a_summary_the_policy_refuses_writes_no_shared_note_either(wired, monkeypatch) -> None:
    from types import SimpleNamespace

    flagged = {**SUMMARY, "prompt": f"Say whether CI is healthy. {github_classic()}"}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [flagged])
    state = SimpleNamespace(sessions=SimpleNamespace(_bg_backend_supports_runtime=lambda: False))
    assert asyncio.run(page_summaries.run_due(state, "ada-bot", "ada", "slot-1")) == 0
    assert "records" not in wired


def test_a_full_book_keeps_its_far_future_times_pulled_in_on_a_tick(wired) -> None:
    """The clock was years ahead when these were booked: a tick with no room keeps them
    as counted, so they end an hour on instead of years on."""
    far = 10_000_000_000.0
    page_summaries._write_book({"ada-bot": {page_summaries.CALLS_KEY: [far] * 24}})
    assert _tick() == 0
    kept = page_summaries._read_book()["ada-bot"][page_summaries.CALLS_KEY]
    assert max(kept) <= wired["clock"].time() + page_summaries.TIMEOUT_S


def test_a_source_name_the_current_policy_refuses_turns_its_summary_off() -> None:
    """A source name is a key of the model's prompt: one today's redactor refuses turns
    the summary off, as a refused name or prompt does."""
    from kiro_crew.artifact_store import dashboard_summaries

    assert not dashboard_summaries.refused_by_policy(SUMMARY)
    assert dashboard_summaries.refused_by_policy({**SUMMARY, "from": ["ci", github_classic()]})


def test_the_book_is_kept_where_no_sandbox_can_write_it(monkeypatch, tmp_path) -> None:
    """Its call times are the hourly limit: in ``crew-panels``, beside the turned-on
    list, which only the gateway writes and every sandbox masks."""
    from kiro_crew import agent_panel, sandbox_leaves, sandbox_precreate

    monkeypatch.setattr(agent_panel, "panel_dir", lambda: tmp_path / "crew-panels")
    assert page_summaries._book_path().parent == tmp_path / "crew-panels"
    assert page_summaries._yes_path("ada").parent == tmp_path / "crew-panels"
    assert "crew-panels" in sandbox_leaves._CREW_HIDDEN_LEAVES
    assert "crew-panels" in sandbox_precreate._CREW_PRECREATE_HIDDEN_DIR_LEAVES


@pytest.mark.parametrize(
    "slug", ["dashboard-summary-inputs", "dashboard-summaries", "ada", "ada-dashboard-summaries-on"]
)
def test_no_crew_slug_names_the_book_or_another_bots_turned_on_list(
    monkeypatch, tmp_path, slug
) -> None:
    """Every Bot's panel record is ``<slug>.json`` in the same directory, and the other
    per-Bot records are ``<slug>.<kind>.json``: no valid slug may name the book, and no
    slug's records may name another Bot's turned-on list."""
    from kiro_crew import agent_panel
    from kiro_crew.dashboard import page_offer

    monkeypatch.setattr(agent_panel, "panel_dir", lambda: tmp_path)
    names = {agent_panel.panel_path(slug).name, page_offer.record_path(slug).name}
    assert page_summaries._book_path().name not in names
    for other in ("ada", "dashboard-summary-inputs", "bot"):
        if other != slug:
            assert page_summaries._yes_path(other).name not in names
    # A slug never starts the book's name, so no ``<slug>...`` record ever reaches it.
    assert not agent_panel._SLUG_RE.match(page_summaries._book_path().name.split(".")[0])


def test_a_turned_on_list_that_cannot_be_read_is_left_alone_by_a_toggle(
    monkeypatch, tmp_path
) -> None:
    """Only a missing list reads as empty for the locked update: an unreadable one
    answers with an error, and the file is not replaced."""
    path = tmp_path / "on.json"
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: path)
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    digest = page_summaries.definition_digest(SUMMARY)
    assert page_summaries.turn_on("ada-bot", digest, audit=_NO_AUDIT) is not None  # missing: empty
    for bad in ("{not json", '{"a": 1}'):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(page_summaries.TurnedOnUnreadable):
            page_summaries.turn_on("ada-bot", digest, on=False, audit=_NO_AUDIT)
        assert path.read_text(encoding="utf-8") == bad


def test_a_summary_is_turned_on_and_off_by_its_definition_alone(monkeypatch, tmp_path) -> None:
    """The name the bar shows is scrubbed for display: the digest alone says which
    definition the yes is to."""
    monkeypatch.setattr(page_summaries, "_yes_path", lambda _slug: tmp_path / "on.json")
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY])
    digest = page_summaries.definition_digest(SUMMARY)
    assert page_summaries.turn_on("ada-bot", digest, audit=_NO_AUDIT) == SUMMARY
    assert page_summaries.turn_on("ada-bot", digest, on=False, audit=_NO_AUDIT) == SUMMARY
    assert page_summaries.turned_on("ada-bot") == frozenset()


def test_an_answer_of_an_earlier_definition_is_cleared_never_shown_as_this_ones(
    wired, monkeypatch
) -> None:
    """A page gives the name a new prompt, or the owner turns it off: the shown answer is
    blanked on the next tick, with no model call and no place taken."""
    assert _tick() == 1 and wired["records"] == ["CI is green."]
    shorter = {**SUMMARY, "prompt": "Say it shorter."}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [shorter])
    wired["yes"] = "file"  # the new definition is not turned on
    assert _tick() == 1 and wired["records"] == ["CI is green.", ""]
    assert len(wired["calls"]) == 1 and len(_booked()) == 1
    assert _tick() == 0 and len(wired["records"]) == 2  # cleared once


def test_a_summary_turned_on_again_before_the_blank_keeps_its_answer(wired) -> None:
    """The tick read it as off; the owner turned it on before the blank took the page
    lock: the blank is checked under that lock and not written."""
    assert not page_summaries._record_if_current("slot-1", "ada-bot", "ada", SUMMARY, "", "", True)
    assert "records" not in wired
    wired["yes"] = "file"  # off: the blank is written
    assert page_summaries._record_if_current("slot-1", "ada-bot", "ada", SUMMARY, "", "", True)
    assert wired["records"] == [""]


def test_a_turn_off_while_a_prompt_waits_for_the_send_stops_it(wired, monkeypatch) -> None:
    """The prompt passed its checks; the owner turns the summary off while it waits for
    the send permit: the memory-only gate refuses it, and it is sent later only after a
    new turn-on."""
    from kiro_crew import crew_pause

    monkeypatch.setattr(crew_pause, "root_paused", lambda _slot: False)
    digest = page_summaries.definition_digest(SUMMARY)
    page_summaries._send_gate("s1", "ada-bot", digest)
    with page_summaries._pending_send("ada-bot", digest):  # the prompt waits
        page_summaries.turn_on("ada-bot", digest, on=False, audit=_NO_AUDIT)
        with pytest.raises(page_summaries._NotSent, match="turned the summary off"):
            page_summaries._send_gate("s1", "ada-bot", digest)
    page_summaries.turn_on("ada-bot", digest, audit=_NO_AUDIT)
    page_summaries._send_gate("s1", "ada-bot", digest)


def test_a_page_whose_summaries_are_all_off_and_blank_reads_no_log(wired, monkeypatch) -> None:
    """Only a name the book marks as maybe showing text can show it: once a read finds
    it blank, an all-off page's ticks read nothing of the log."""
    reads: list[str] = []
    monkeypatch.setattr(
        page_summaries, "latest_records", lambda slot, **_k: reads.append(slot) or wired["latest"]
    )
    wired["yes"] = "file"
    assert _tick() == 0 and reads == []  # never answered: nothing read
    wired["yes"] = "all"
    assert _tick() == 1 and reads
    wired["yes"] = "file"  # turned off
    before = len(reads)
    assert _tick() == 1 and wired["records"][-1] == "" and len(reads) == before + 1
    assert _tick() == 0 and len(reads) == before + 2  # seen blank: the mark goes
    assert _tick() == 0 and len(reads) == before + 2  # no mark: no read


def test_a_blank_is_written_as_an_empty_answer(monkeypatch) -> None:
    """The real write: a blank passes the empty-text guard a model reply does not."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import member_dashboard

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(member_dashboard, "_newest_unit", lambda _slot: "unit-1")
    monkeypatch.setattr(
        crew_log_emit, "on_dashboard_custom", lambda _u, entry, timeout: sent.append(entry) or True
    )
    assert not page_summaries._record("slot-1", "ada-bot", "ada", "ci_summary", "  ")
    assert page_summaries._record("slot-1", "ada-bot", "ada", "ci_summary", "", "", True)
    assert [e["data"] for e in sent] == [{"text": "", "inputs_digest": ""}]


def test_a_summary_the_policy_refuses_has_its_answer_cleared(wired, monkeypatch) -> None:
    """Turned on, then refused by today's policy: it is off, so its answer is blanked."""
    from kiro_crew.artifact_store import dashboard_summaries

    assert _tick() == 1 and wired["records"] == ["CI is green."]
    monkeypatch.setattr(dashboard_summaries, "refused_by_policy", lambda _s: True)
    assert _tick() == 1 and wired["records"][-1] == "" and len(wired["calls"]) == 1
