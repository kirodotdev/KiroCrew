"""A fixed default patrol fires with the text of the switch the gateway runs under now.

A stored patrol keeps the text it was armed with, and a gateway restart can flip the
Runtime Fabric switch under it. At fire time a loop that is still the fixed default
patrol (``conductor_patrol.is_fixed_patrol_payload``) is sent the current switch's
text, in both directions; a message the conductor wrote is sent as it is.
"""

from __future__ import annotations

import pytest
from test_dashboard_nudge_skill_trigger_text import _fire

from kiro_crew import conductor_patrol, fabric_texts
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop

ON_TEXT = fabric_texts.ON_TEXTS["patrol_message"]
OFF_TEXT = conductor_patrol.PATROL_MESSAGE


@pytest.fixture(params=[False, True], ids=["fired-off", "fired-on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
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
    assert conductor_patrol.is_fixed_patrol_payload(loop)
    sent = (await _fire(loop)).await_args
    want, other = (ON_TEXT, OFF_TEXT) if fabric else (OFF_TEXT, ON_TEXT)
    assert want in sent.args[2] and other not in sent.args[2]
    assert sent.kwargs["_skill_trigger_text"] == want
    # The stored row is not rewritten: the next fire chooses again.
    assert loop.message == armed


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
    sends a fixed patrol the text of the switch that armed it."""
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
                where = f"{path.relative_to(root)}:{call.lineno}"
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
