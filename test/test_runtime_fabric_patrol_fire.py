"""What a stored patrol fires with, under each Runtime Fabric switch.

A stored patrol keeps the text it was armed with, and a gateway restart can flip the
switch under it. Switch on, a loop that is still the fixed default patrol
(``conductor_patrol.is_fixed_patrol_payload``) is sent the on text. Switch off, every
loop fires its stored text, as main does, and a text only an on run arms is not the
fixed patrol (main's fire-time set holds main's twelve texts). A message the conductor
wrote is sent as it is.
"""

from __future__ import annotations

import pytest
from test_dashboard_nudge_skill_trigger_text import _fire

from kiro_crew import conductor_patrol, fabric_texts, fabric_texts_on
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.conductor_patrol_fabric import _EARLIER_ON_RUN_MESSAGES

ON_TEXT = fabric_texts_on.ON_TEXTS["patrol_message"]
OFF_TEXT = conductor_patrol.PATROL_MESSAGE


@pytest.fixture(params=[False, True], ids=["fired-off", "fired-on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


async def _patrol(base, message: str, *, default_patrol: bool = True) -> NudgeLoop:
    """The loop as the gateway arms it and stores it (``AutoNudgeService.add``)."""
    svc = AutoNudgeService(base_dir=base)
    try:
        loop = await svc.add(
            slot_key="chat-1-1785",
            message=message,
            idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
            max_cycles=conductor_patrol.PATROL_MAX_CYCLES,
            watch=conductor_patrol.PATROL_WATCH,
            gate=True,
            default_patrol=default_patrol,
        )
    finally:
        svc.stop()
    return loop


@pytest.mark.asyncio
@pytest.mark.parametrize("armed", [OFF_TEXT, ON_TEXT], ids=["armed-off", "armed-on"])
async def test_a_fixed_patrol_sends_the_text_of_the_switch_it_fires_under(fabric, armed, tmp_path):
    loop = await _patrol(tmp_path, armed)
    assert conductor_patrol.is_fixed_patrol_payload(loop) == (fabric or armed == OFF_TEXT)
    sent = (await _fire(loop)).await_args
    # Off, main's fire paths send the stored text, whichever run armed it.
    want = ON_TEXT if fabric else armed
    other = ({ON_TEXT, OFF_TEXT} - {want}).pop()
    assert want in sent.args[2] and other not in sent.args[2]
    assert sent.kwargs["_skill_trigger_text"] == want
    # The stored row is not rewritten: the next fire chooses again.
    assert loop.message == armed


MAIN_TEXTS = sorted(conductor_patrol.SHIPPED_PATROL_MESSAGES)
ON_RUN_TEXTS = sorted(_EARLIER_ON_RUN_MESSAGES | {ON_TEXT})


def test_the_shipped_texts_are_mains_twelve_and_four_only_an_on_run_arms(runtime_fabric_on):
    assert len(MAIN_TEXTS) == 12 and OFF_TEXT in MAIN_TEXTS
    assert len(ON_RUN_TEXTS) == 4 and not set(ON_RUN_TEXTS) & set(MAIN_TEXTS)
    from kiro_crew.conductor_patrol_fabric import on_run_messages

    assert on_run_messages() == set(ON_RUN_TEXTS)


async def _fired_text(tmp_path, stored: str, *, fixed: bool = True) -> str:
    loop = await _patrol(tmp_path, stored)
    assert conductor_patrol.is_fixed_patrol_payload(loop) is fixed
    sent = (await _fire(loop)).await_args
    assert sent.kwargs["_skill_trigger_text"] in sent.args[2]
    assert loop.message == stored
    return sent.kwargs["_skill_trigger_text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", MAIN_TEXTS, ids=[f"main-{i}" for i in range(len(MAIN_TEXTS))])
async def test_off_a_patrol_armed_with_one_of_mains_texts_fires_it_as_stored(
    stored, tmp_path, monkeypatch
):
    """Main's fire paths send ``loop.message``, so an older release's patrol fires its own text."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert await _fired_text(tmp_path, stored) == stored


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored", ON_RUN_TEXTS, ids=[f"on-run-{i}" for i in range(len(ON_RUN_TEXTS))]
)
async def test_off_a_patrol_armed_by_an_on_run_fires_its_stored_text(stored, tmp_path, monkeypatch):
    """As on main: the fire paths send ``loop.message``; main's set does not hold it."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert await _fired_text(tmp_path, stored, fixed=False) == stored


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored",
    MAIN_TEXTS + ON_RUN_TEXTS,
    ids=[f"shipped-{i}" for i in range(len(MAIN_TEXTS + ON_RUN_TEXTS))],
)
async def test_on_every_shipped_patrol_fires_the_on_text(runtime_fabric_on, stored, tmp_path):
    assert fabric_texts.runtime_fabric_on()
    assert await _fired_text(tmp_path, stored) == ON_TEXT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message", ["check the PR", OFF_TEXT, ON_TEXT], ids=["custom", "main-text", "on-text"]
)
async def test_a_conductors_own_patrol_message_is_sent_as_written(fabric, message, tmp_path):
    """Not the fixed default patrol (``default_patrol`` unset), so never touched."""
    loop = await _patrol(tmp_path, message, default_patrol=False)
    assert not conductor_patrol.is_fixed_patrol_payload(loop)
    sent = (await _fire(loop)).await_args
    assert sent.kwargs["_skill_trigger_text"] == message
    assert message in sent.args[2]


def _fire_text_call(node) -> bool:
    import ast

    func = getattr(node, "func", None)
    return isinstance(node, ast.Call) and (
        getattr(func, "id", None) == "fire_text" or getattr(func, "attr", None) == "fire_text"
    )


def test_every_nudge_body_is_composed_from_the_one_fire_text():
    """Derived from the source: every ``compose_nudge_body`` call in src takes, as the
    loop's text, ``conductor_patrol.fire_text(loop)`` or a name each assignment of which
    in that function is that call. A fire path that hands the stored ``loop.message`` on
    sends a fixed patrol the text of the switch that armed it. A loop job's wake
    (``channel_host.wake_receiver._loop_turn``) and a gated watch's
    (``mcp_watch_turns.wake_body``) are no such paths: their text comes in the message,
    and no patrol is stored as a loop job or a watch."""
    import ast
    from pathlib import Path

    root = Path(conductor_patrol.__file__).parent
    sites, wrong = [], []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(func):
                if not (
                    isinstance(call, ast.Call)
                    and getattr(call.func, "id", None) == "compose_nudge_body"
                    and call.args
                ):
                    continue
                arg = call.args[0]
                where = f"{path.relative_to(root).as_posix()}:{call.lineno}"
                if (path.name, func.name) in {
                    ("wake_receiver.py", "_loop_turn"),
                    ("mcp_watch_turns.py", "wake_body"),
                }:
                    continue
                sites.append(where)
                if isinstance(arg, ast.Name):
                    values = [
                        node.value
                        for node in ast.walk(func)
                        if isinstance(node, ast.Assign)
                        and any(getattr(t, "id", None) == arg.id for t in node.targets)
                    ]
                    if values and all(map(_fire_text_call, values)):
                        continue
                elif _fire_text_call(arg):
                    continue
                wrong.append(where)
    assert len(sites) >= 3, sites
    assert wrong == []
