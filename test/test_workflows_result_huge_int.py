"""A workflow result holding an int past the interpreter's digit limit stays writable.

``json.dumps`` and ``repr`` refuse an int with more decimal digits than
``sys.get_int_max_str_digits()``. A script reaches one with its own arithmetic
(``10 ** 5000``), and ``validate`` accepts such a script. Each test here runs with a
known limit, set and restored by the ``digit_limit`` fixture, so the path is the same
whatever the host's setting is.
"""

import asyncio
import datetime
import json
import re
import sys

import pytest

from kiro_crew import strict_json
from kiro_crew.strict_json import json_plain
from kiro_crew.testing.wait import async_wait_until
from kiro_crew.workflows.registry import RunHandle, RunRegistry
from kiro_crew.workflows.runner import WorkflowRunner, _result_hash
from kiro_crew.workflows.service import WorkflowService
from kiro_crew.workflows.store import WorkflowRunStore
from kiro_crew.workflows.validate import validate

pytestmark = pytest.mark.skipif(
    not hasattr(sys, "get_int_max_str_digits"), reason="the interpreter has no digit limit"
)

NOW = "2026-12-11T00:00:00Z"
LIMIT = 1000
NOTE = "<{} with a number too long to write>"
# _result_hash of each sample value, computed with the code before the change.
SAMPLE_HASHES = {
    "dict": ({"a": 1, "b": [1, 2, {"c": "x"}]}, "28e04050b9797c38"),
    "list": ([1, "two", 3.5, None, True], "65eaeea6c92c0037"),
    "set": ({3, 1, 2}, "7ac364e6ea34bb66"),
    "tuple key": ({(1, 2): "pair", "k": 1}, "0c6d0bb7194e0b31"),
    "mixed keys": ({1: "a", "b": 2}, "2eaf42e74d575ff0"),
    "float": (2.5, "b8736b9999090496"),
}


@pytest.fixture
def digit_limit():
    """Set the interpreter's digit limit to ``LIMIT`` for one test and restore it."""
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(LIMIT)
    try:
        yield LIMIT
    finally:
        sys.set_int_max_str_digits(before)


def _big(limit: int) -> int:
    return 10 ** (limit + 100)


def _attempt(call):
    """The call's value, or ``raised <TypeName>`` when it raises."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001
        return f"raised {type(exc).__name__}"


def test_the_limit_is_what_the_fixture_sets(digit_limit):
    big = _big(digit_limit)
    assert _attempt(lambda: json.dumps(big)) == "raised ValueError"
    assert _attempt(lambda: repr({"n": big})) == "raised ValueError"


def test_a_huge_int_becomes_its_hexadecimal_text(digit_limit):
    big = _big(digit_limit)
    assert _attempt(lambda: json_plain(big)) == hex(big)
    assert _attempt(lambda: json_plain(-big)) == hex(-big)
    assert int(json_plain(big), 16) == big
    assert _attempt(lambda: json_plain({"value": big})) == {"value": hex(big)}


def test_a_huge_int_as_a_dict_key_becomes_its_hexadecimal_text(digit_limit):
    big = _big(digit_limit)
    assert _attempt(lambda: json_plain({big: "v", 2: "w"})) == {hex(big): "v", 2: "w"}


def test_a_huge_int_inside_a_list_and_a_tuple_becomes_its_hexadecimal_text(digit_limit):
    big = _big(digit_limit)
    assert _attempt(lambda: json_plain([1, big, (big, "x")])) == [1, hex(big), [hex(big), "x"]]


def test_a_huge_int_inside_a_set_makes_the_set_a_note(digit_limit):
    big = _big(digit_limit)
    assert _attempt(lambda: json_plain({"tags": {big}, "n": 1})) == {
        "tags": NOTE.format("set"),
        "n": 1,
    }
    assert _attempt(lambda: json_plain({(big,): "pair"})) == {NOTE.format("tuple"): "pair"}


def test_a_mapping_whose_text_keys_collide_becomes_a_note(digit_limit):
    big = _big(digit_limit)
    assert _attempt(lambda: json_plain({big: 1, hex(big): 2})) == NOTE.format("dict")


def test_a_value_json_writes_is_returned_unchanged(digit_limit):
    below = 10 ** (digit_limit - 100)
    clean = {"n": below, "flag": True, "rows": [below, (1, 2)]}
    assert json_plain(clean) is clean
    assert json_plain(below) is below
    assert json_plain(True) is True
    mixed = _attempt(lambda: json_plain({"n": below, "big": _big(digit_limit), "t": True}))
    assert mixed["n"] is below
    assert mixed["t"] is True
    assert json_plain({"tags": {1}}) == {"tags": "{1}"}
    assert json_plain({"day": datetime.date(2026, 12, 11)}) == {"day": "2026-12-11"}


class _CountingJson:
    """Stands in for the module's ``json`` and counts the ``dumps`` calls made through it."""

    loads = staticmethod(json.loads)

    def __init__(self) -> None:
        self.dumps_calls = 0

    def dumps(self, *args, **kwargs):
        self.dumps_calls += 1
        return json.dumps(*args, **kwargs)


def test_a_small_int_costs_no_json_write_of_its_own(monkeypatch):
    counts = []
    for size in (100, 200):
        recorder = _CountingJson()
        monkeypatch.setattr(strict_json, "json", recorder)
        value = {"tags": {1}, "rows": list(range(size))}
        assert json_plain(value) == {"tags": "{1}", "rows": list(range(size))}
        counts.append(recorder.dumps_calls)
    assert counts[0] == counts[1], counts


@pytest.mark.parametrize("name", sorted(SAMPLE_HASHES))
def test_result_hash_of_a_sample_value_is_unchanged(name):
    value, expected = SAMPLE_HASHES[name]
    assert _attempt(lambda: _result_hash(value)) == expected


def test_result_hash_is_defined_for_a_result_holding_a_huge_int(digit_limit):
    big = _big(digit_limit)
    first = _attempt(lambda: _result_hash({"value": big}))
    assert re.fullmatch(r"[0-9a-f]{16}", str(first)), first
    assert _attempt(lambda: _result_hash({"value": big})) == first
    assert _attempt(lambda: _result_hash({"value": big + 1})) != first
    assert re.fullmatch(r"[0-9a-f]{16}", str(_attempt(lambda: _result_hash(big))))


def _script(power_of_ten: int) -> str:
    return (
        'META = {"name": "big-int", "description": "d"}\n'
        "async def workflow(ctx):\n"
        f'    return {{"value": 10 ** {power_of_ten}}}\n'
    )


async def _echo(prompt, opts):
    return f"echo:{prompt}"


@pytest.mark.asyncio
async def test_the_runner_finishes_a_run_whose_result_holds_a_huge_int(digit_limit):
    big = _big(digit_limit)
    source = _script(digit_limit + 100)
    assert validate(source).ok
    runner = WorkflowRunner(agent_fn=_echo)
    outcome = await asyncio.wait_for(runner.run(source, run_id="wf_big", now=NOW), timeout=30)
    assert outcome.ok, outcome
    assert [e.type for e in outcome.events] == ["run_started", "run_finished"]
    finished = outcome.events[-1].to_json()
    assert _attempt(lambda: json.dumps(finished)) == json.dumps(finished)
    assert finished["data"]["result"] == {"value": hex(big)}
    assert outcome.result == {"value": big}


@pytest.mark.asyncio
async def test_a_huge_int_result_reaches_every_reader_and_the_store(digit_limit, tmp_path):
    big = _big(digit_limit)
    expected = {"value": hex(big)}
    store = WorkflowRunStore(base_dir=tmp_path)
    svc = WorkflowService(sessions=None, store=store)
    rid = (await svc.start(_script(digit_limit + 100)))["run_id"]

    def _terminal():
        snap = svc.status(rid)
        return snap if snap and snap["status"] != "running" else None

    snap = await async_wait_until(_terminal, describe=lambda: f"status: {svc.status(rid)}")
    assert snap["status"] == "finished", snap
    assert snap.get("error_code") is None, snap
    task = svc.registry.get(rid).task
    await async_wait_until(task.done, describe=lambda: f"status: {svc.status(rid)}")

    detail = svc.result(rid)
    assert _attempt(lambda: json.dumps(detail)) == json.dumps(detail)
    assert detail["result"] == expected
    finished = [e for e in detail["events"] if e["type"] == "run_finished"]
    assert finished[0]["data"]["result"] == expected
    assert int(detail["result"]["value"], 16) == big

    (written,) = tmp_path.rglob("*.json")
    assert json.loads(written.read_text(encoding="utf-8"))["status"] == "finished"

    reloaded = WorkflowService(sessions=None, store=WorkflowRunStore(base_dir=tmp_path))
    after = reloaded.result(rid)
    assert after["status"] == "finished", after
    assert after["result"] == expected


def test_a_second_registry_on_the_same_store_reads_the_run_as_finished(digit_limit, tmp_path):
    big = _big(digit_limit)
    store = WorkflowRunStore(base_dir=tmp_path)
    registry = RunRegistry(store=store)
    handle = RunHandle("wf_big_store", "big-int")
    registry.register(handle, persist=False)
    registry.mark_terminal("wf_big_store", "finished", result={"value": big})
    assert _attempt(lambda: store.save("wf_big_store", handle.to_store_json())) is None
    second = RunRegistry(store=WorkflowRunStore(base_dir=tmp_path))
    second.load_persisted()
    loaded = second.get("wf_big_store")
    assert loaded is not None
    assert (loaded.status, loaded.result) == ("finished", {"value": hex(big)})


@pytest.mark.asyncio
async def test_the_ceiling_names_an_agent_call_whose_label_is_a_huge_int(digit_limit):
    gate = asyncio.Event()

    async def _never_returns(prompt, opts):
        await gate.wait()

    source = (
        'META = {"name": "big-label", "description": "d"}\n'
        "async def workflow(ctx):\n"
        f"    return await ctx.agent('p', label=10 ** {digit_limit + 100})\n"
    )
    runner = WorkflowRunner(agent_fn=_never_returns, timeout_secs=0)
    try:
        outcome = await asyncio.wait_for(
            runner.run(source, run_id="wf_big_label", now=NOW), timeout=30
        )
    finally:
        gate.set()
    (failed,) = [e for e in outcome.events if e.type == "run_failed"]
    assert failed.data["where"] == "ceiling", failed.data
    assert 'agent a0 "0x' in failed.data["error"], failed.data
