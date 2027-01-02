"""The imports of a staged start: in the order of the last start, a step at a time."""

from __future__ import annotations

import asyncio
import builtins
import importlib
import sys
import threading
import time

import pytest

from kiro_crew import boot_image, gateway_imports

NAMES = [f"staged_import_probe_{at}" for at in range(6)]


async def _nobody_waits(_limit: float) -> float:
    return 0.0


def _never() -> bool:
    return False


@pytest.fixture
def modules(tmp_path, monkeypatch):
    """Six modules that note themselves, the thread they ran on and how often the loop had
    run by then, as the order of the last start."""
    ran: list[tuple[str, int, int]] = []
    turns = [0]
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "staged_import_probe", (ran, turns), raising=False)
    body = (
        "import sys, threading\n"
        "ran, turns = sys.staged_import_probe\n"
        "ran.append((__name__, threading.get_ident(), turns[0]))\n"
    )
    for name in NAMES:
        (tmp_path / f"{name}.py").write_text(body, encoding="utf-8")
    monkeypatch.setattr(boot_image, "modules_until_ready", lambda: iter(NAMES))
    yield ran, turns
    for name in NAMES:
        sys.modules.pop(name, None)  # flake-ok: this fixture's own modules


@pytest.mark.asyncio
async def test_every_module_is_imported_in_order_on_the_loops_thread(modules):
    ran, _turns = modules
    await gateway_imports.import_the_rest(_nobody_waits, _never)
    assert [name for name, *_ in ran] == NAMES
    assert {thread for _name, thread, _turn in ran} == {threading.get_ident()}


@pytest.mark.asyncio
async def test_the_loop_runs_between_two_steps(modules, monkeypatch):
    ran, turns = modules
    monkeypatch.setattr(gateway_imports, "STEP_SECS", 0.0)

    async def _others() -> None:
        while True:
            turns[0] += 1
            await asyncio.sleep(0)

    others = asyncio.create_task(_others())
    await asyncio.sleep(0)
    await gateway_imports.import_the_rest(_nobody_waits, _never)
    others.cancel()
    seen = [turn for *_, turn in ran]
    assert seen == sorted(set(seen))  # one turn of the loop at least before each


@pytest.mark.asyncio
async def test_short_steps_are_taken_together(modules, monkeypatch):
    ran, turns = modules
    monkeypatch.setattr(gateway_imports, "STEP_SECS", 3600.0)  # flake-ok: never reached
    asked = []

    async def _give_way(limit: float) -> float:
        asked.append(limit)
        return 0.0

    await gateway_imports.import_the_rest(_give_way, _never)
    assert len(ran) == len(NAMES) and asked == []


@pytest.mark.asyncio
async def test_an_answer_being_made_gets_the_interpreter_but_not_for_ever(modules, monkeypatch):
    ran, _turns = modules
    monkeypatch.setattr(gateway_imports, "STEP_SECS", 0.0)
    asked = []

    async def _always_busy(limit: float) -> float:
        asked.append(round(limit, 6))
        return limit

    left = await gateway_imports.import_the_rest(_always_busy, _never, left=0.12)
    assert asked == [0.05, 0.05, 0.02]
    assert len(ran) == len(NAMES) and round(left, 6) == 0.0


@pytest.mark.asyncio
async def test_they_stop_after_the_module_they_are_asked_for_and_go_on_from_there(
    modules, monkeypatch
):
    """What a start opens in between needs that one, and no more waiting than one start may."""
    ran, _turns = modules
    monkeypatch.setattr(gateway_imports, "STEP_SECS", 0.0)

    async def _busy(limit: float) -> float:
        return limit

    left = await gateway_imports.import_the_rest(_busy, _never, until=NAMES[2])
    assert [name for name, *_ in ran] == NAMES[:3]
    assert left == pytest.approx(gateway_imports.GIVE_WAY_TOTAL_SECS - 2 * 0.05)
    left = await gateway_imports.import_the_rest(_busy, _never, left=0.0)
    assert [name for name, *_ in ran] == NAMES and left == 0.0


@pytest.mark.asyncio
async def test_an_order_that_does_not_name_it_is_imported_whole(modules):
    ran, _turns = modules
    await gateway_imports.import_the_rest(_nobody_waits, _never, until="a_module_of_a_newer_build")
    assert [name for name, *_ in ran] == NAMES


@pytest.mark.asyncio
async def test_a_stop_ends_them(modules, monkeypatch):
    ran, _turns = modules
    monkeypatch.setattr(gateway_imports, "STEP_SECS", 0.0)
    await gateway_imports.import_the_rest(_nobody_waits, lambda: len(ran) == 2)
    assert [name for name, *_ in ran] == NAMES[:2]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", ["ImportError", "RuntimeError"])
async def test_a_module_that_does_not_import_is_left_to_the_statement_that_needs_it(
    modules, tmp_path, error
):
    """An installed library whose own dependency is gone. The module that uses it guards its
    import, so the start goes on; a statement with no guard still ends it."""
    ran, _turns = modules
    body = f"raise {error}('its dependency is gone')\n"
    (tmp_path / f"{NAMES[2]}.py").write_text(body, encoding="utf-8")
    await gateway_imports.import_the_rest(_nobody_waits, _never, until=NAMES[2])
    assert [name for name, *_ in ran] == NAMES[:2]
    await gateway_imports.import_the_rest(_nobody_waits, _never)
    assert [name for name, *_ in ran] == [*NAMES[:2], *NAMES[3:]]
    with pytest.raises(getattr(builtins, error), match="its dependency is gone"):
        importlib.import_module(NAMES[2])


def test_a_step_is_shorter_than_a_frame():
    assert 0 < gateway_imports.STEP_SECS <= 1 / 60
    assert gateway_imports.GIVE_WAY_SECS <= gateway_imports.GIVE_WAY_TOTAL_SECS <= 1.0
    assert time.get_clock_info("perf_counter").resolution < gateway_imports.STEP_SECS
