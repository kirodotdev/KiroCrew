"""A bench report's provider usage equals what the fixture provider billed (one call per
answer with a ``usage`` block): past the client's cap (``_USAGE_KEPT``, lowered here), across
a resume after a failure, a pause or a cancelled unit write, and on the isolation suite."""

from __future__ import annotations

import asyncio

import pytest
from memory_provider_helpers import FIXTURE_ID, fixture_provider  # noqa: F401

from kiro_crew.eval.bench import provider_run, report
from kiro_crew.eval.bench.item_corpus import BenchItem, ItemCorpus, ItemQuery, ItemUnit
from kiro_crew.eval.bench.suites import get, isolation
from kiro_crew.eval.bench.target_provider import ProviderTarget
from kiro_crew.memory_provider import app_client
from kiro_crew.memory_provider.contract import Usage

T0 = 1_690_000_000.0
SUITE = get("longmemeval")


def _corpus(units: int) -> ItemCorpus:
    def unit(name: str) -> ItemUnit:
        items = tuple(
            BenchItem(f"t{n}", f"Fact number {n} about the {name} garden shed.", at=T0 + n)
            for n in range(4)
        )
        queries = tuple(
            ItemQuery(f"{name}:q{n}", f"What is fact number {n}?", "single_hop", (f"t{n}",))
            for n in range(3)
        )
        return ItemUnit(name, items, queries)

    return ItemCorpus("tiny", "v", tuple(unit(f"u{n}") for n in range(units)))


def _run(suite: str = "longmemeval") -> provider_run.BenchRun:
    options = provider_run.RunOptions.from_request(
        {"suite": suite, "providers": [FIXTURE_ID], "k": [1, 5], "limit_instances": None}
    )
    return provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")


def _billed_client(served, monkeypatch):
    """A fresh run client; from here every answer with a usage block bills one LLM call."""
    client = served.fixture.run_copy()
    client.capabilities()
    billed: list[int] = []

    def one_call(data):
        billed.extend([1] if isinstance(data, dict) else [])
        return Usage(server_ms=1, llm_calls=1) if isinstance(data, dict) else None

    monkeypatch.setattr(app_client, "usage_from_wire", one_call)
    return client, billed


def _bench(run, corpus, target):
    return asyncio.run(provider_run.run_bench(run, corpus, SUITE, {FIXTURE_ID: target}))


class _StopsOnce(ProviderTarget):
    """Stops the run once at ``u2``: ``prepare`` fails, or ``write`` pauses after writing."""

    stage, stopped = "", False

    async def prepare(self, unit):  # type: ignore[override]
        if self.stage == "prepare" and unit.unit_id == "u2" and not self.stopped:
            self.stopped = True
            raise RuntimeError("provider went away")
        await super().prepare(unit)

    async def write(self, unit, items):  # type: ignore[override]
        written = await super().write(unit, items)
        if self.stage == "write" and unit.unit_id == "u2" and not self.stopped:
            self.stopped = True
            raise asyncio.CancelledError
        return written


def _cancel_first_write_of(unit_id: str, monkeypatch) -> list[str]:
    """The first worker job given ``unit_id``'s rows raises unrun, as a pause leaves it."""
    real_to_thread, cancelled = asyncio.to_thread, []

    async def to_thread(func, /, *args, **kwargs):
        rows = [r for a in args if isinstance(a, list) for r in a if isinstance(r, dict)]
        if not cancelled and any(r.get("unit") == unit_id for r in rows):
            cancelled.append(unit_id)
            raise asyncio.CancelledError
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    return cancelled


@pytest.mark.parametrize(
    ("stage", "units", "state", "unit"),
    [
        ("", 8, "done", None),  # 30 stands in for 10,000 (a LongMemEval_s replay: ~24,000)
        ("prepare", 4, "failed", 2),
        ("write", 4, "paused", 2),  # the gateway stopping the run's task
        ("results", 3, "paused", 1),  # ...while the unit's results write waits for a worker
    ],
    ids=["past-the-cap", "failure", "pause", "pause-cancels-the-write"],
)
def test_the_report_counts_every_billed_call(monkeypatch, tmp_path, stage, units, state, unit):
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as served:
        if not stage:
            monkeypatch.setattr(app_client, "_USAGE_KEPT", 30)
        client, billed = _billed_client(served, monkeypatch)
        run, corpus = _run(), _corpus(units)
        target = _StopsOnce(client, run.id, suite="longmemeval")
        target.stage = stage
        run.plan = provider_run.plan(run, corpus, SUITE, {FIXTURE_ID: target})
        cancelled = _cancel_first_write_of("u1", monkeypatch) if stage == "results" else []
        if state == "paused":
            with pytest.raises(asyncio.CancelledError):
                _bench(run, corpus, target)
        else:
            run = _bench(run, corpus, target)
        assert (not stage or target.stopped or cancelled) and run.state == state, run.error
        if stage:
            assert run.checkpoint == {"provider": 0, "unit": unit}
            # A resume builds its targets again (``_targets``), on a fresh run client.
            again_target = ProviderTarget(served.fixture.run_copy(), run.id, suite="longmemeval")
            run = _bench(run, corpus, again_target)
            assert run.state == "done", run.error
        else:
            assert len(billed) > 30
        built = report.build(run, provider_run.read_results(run.id), suite=SUITE.to_dict())
        (section,) = built["providers"]
        reported = section["efficiency"]["provider_usage"].get("llm_calls")
        assert reported == len(billed), f"report says {reported} calls; {len(billed)} billed"


def test_an_isolation_run_reports_its_provider_usage(monkeypatch, tmp_path) -> None:
    """The isolation probe holds every store at once and has no per-unit loop of its own."""
    suite = get("isolation")
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as served:
        client, billed = _billed_client(served, monkeypatch)
        run = _run("isolation")
        targets = {FIXTURE_ID: ProviderTarget(client, run.id, suite="isolation")}
        done = asyncio.run(provider_run.run_bench(run, isolation.corpus(), suite, targets))
        assert done.state == "done", done.error
        variant = {**suite.to_dict(), "variant": "pair"}
        built = report.build(done, provider_run.read_results(run.id), suite=variant)
        assert billed
        usage = built["providers"][0]["efficiency"]["provider_usage"]
        assert usage.get("llm_calls") == len(billed), usage


_ROW = {"provider": FIXTURE_ID, "q": "usage", "dims": ["M12"], "cat": "usage"}
_COUNTS = {"reported": True, "llm_input_tokens": None, "embed_tokens": None}
_OLD = {**_COUNTS, "llm_calls": 7, "llm_output_tokens": None}


@pytest.mark.parametrize(
    ("rows", "usage"),
    [
        (  # One row per unit (a unit run again replaces its own), plus a row for the rest.
            [
                {**_ROW, "unit": "u0", **_COUNTS, "llm_calls": 2, "llm_output_tokens": 5},
                {**_ROW, "unit": "u0", **_COUNTS, "llm_calls": 3, "llm_output_tokens": 5},
                {**_ROW, "unit": "u1", **_COUNTS, "llm_calls": 4, "llm_output_tokens": None},
                {**_ROW, "q": "usage:0a1b2c3d", **_COUNTS, "llm_calls": 1, "llm_output_tokens": 1},
            ],
            {**_COUNTS, "llm_calls": 8, "llm_output_tokens": 6},
        ),
        ([{**_ROW, **_OLD}], _OLD),  # a run written before rows were per unit reads as it did
        ([], {"reported": False}),
    ],
    ids=["per-unit-and-rest", "main-shaped", "none"],
)
def test_the_report_adds_the_usage_rows_in_the_shape_main_gave(rows, usage) -> None:
    run = _run()
    provider_run._append(run.id, ".results.jsonl", rows)
    built = report.build(run, provider_run.read_results(run.id), suite=SUITE.to_dict())
    assert built["providers"][0]["efficiency"]["provider_usage"] == usage


def test_a_unit_redone_after_a_pause_and_cut_keeps_its_first_attempt(monkeypatch, tmp_path):
    """A pause after a whole unit's rows landed, before its checkpoint, resumes into it again;
    the budget cuts that redo, which bills its calls but writes no rows over the first."""
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as served:
        client, billed = _billed_client(served, monkeypatch)
        request = {"suite": "longmemeval", "providers": [FIXTURE_ID], "k": [1, 5], "mode": "answer"}
        request |= {"limit_instances": None, "max_llm_calls": 4}  # u0, then one query of its redo
        options = provider_run.RunOptions.from_request(request)
        run = provider_run.BenchRun(id=provider_run.new_run_id(), options=options, caller="owner")
        corpus = _corpus(2)
        real_append_unit, paused, task = provider_run._append_unit, [], []

        def append_unit(*args, **tags):
            real_append_unit(*args, **tags)
            if tags.get("unit") == "u0" and not paused:
                paused.append(tags)  # the write landed; the gateway stops the task
                task[0].get_loop().call_soon_threadsafe(task[0].cancel)

        async def answer(prompt: str) -> str:
            return "yes"

        async def bench(target):
            task[:] = [asyncio.current_task()]
            return await provider_run.run_bench(
                run, corpus, SUITE, {FIXTURE_ID: target}, reader=answer, judge=answer
            )

        monkeypatch.setattr(provider_run, "_append_unit", append_unit)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(bench(ProviderTarget(client, run.id, suite="longmemeval")))
        assert paused and run.state == "paused" and run.checkpoint == {"provider": 0, "unit": 0}
        run = asyncio.run(
            bench(ProviderTarget(served.fixture.run_copy(), run.id, suite="longmemeval"))
        )
        assert run.state == "budget_exhausted", run.error
        built = report.build(run, provider_run.read_results(run.id), suite=SUITE.to_dict())
        reported = built["providers"][0]["efficiency"]["provider_usage"].get("llm_calls")
        assert reported == len(billed), f"report says {reported} calls; {len(billed)} billed"
        rows = [r["q"] for r in provider_run._read_lines(run.id, ".results.jsonl")]
        assert rows.count("u0:q0") == 1 and not [w for w in run.warnings if "budget" in w]
