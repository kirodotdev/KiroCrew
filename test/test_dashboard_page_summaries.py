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
    ],
)
def test_a_bad_summary_is_refused(summary: dict[str, Any], says: str):
    with pytest.raises(ArtifactValidationError, match=says):
        _canon([summary])


# ── when a model runs ──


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

    async def summarize(_state, summary, inputs, _slot):
        world["calls"].append(inputs)
        return f"CI is {inputs['ci']['state']}."

    monkeypatch.setattr(page_summaries, "_summarize", summarize)

    def record(_slot, _slug, _member, name, text):
        world.setdefault("records", []).append(text)
        world["latest"][name] = {"data": {"text": text}, "writer": page_summaries.WRITER}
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
    async def fails(_state, _summary, inputs, _slot):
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


def test_the_model_text_is_redacted_before_it_is_shown(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew import llm_helpers
    from kiro_crew.config import loader
    from kiro_crew.testing.synthetic_credentials import github_classic

    token = github_classic()
    cfg = SimpleNamespace(agent=SimpleNamespace(resolve_model=lambda _role: "auto"))
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _cls: cfg))

    async def model(*_a, **_k):
        return f"CI is green, token {token}"

    monkeypatch.setattr(llm_helpers, "run_bg_oneliner", model)
    text = asyncio.run(
        page_summaries._summarize(None, SUMMARY, {"ci": {"state": "green"}}, "slot-1")
    )
    assert text.startswith("CI is green") and token not in text


def test_a_summary_that_left_the_fold_is_written_back_with_no_model_call(wired) -> None:
    _tick()
    del wired["latest"]["ci_summary"]  # evicted, or overwritten by another writer
    wired["clock"].advance(60)
    assert _tick() == 1
    assert len(wired["calls"]) == 1 and wired["records"] == ["CI is green."] * 2
    assert _tick() == 0


def test_a_tick_during_a_run_is_run_after_it(wired, monkeypatch) -> None:
    two = {**SUMMARY, "name": "deploys_summary", "from": ["deploys"]}
    monkeypatch.setattr(page_summaries, "applied_summaries", lambda _slug: [SUMMARY, two])

    async def summarize(_state, summary, inputs, _slot):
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
