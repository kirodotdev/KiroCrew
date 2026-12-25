"""Every small turn shape keeps the reply a Regenerate pressed within reach.

A Regenerate keeps the reply on screen as a version of the re-run's reply, and the
versions must land on a row the page draws (``regenerate_swap._versions_row``).
Which row that is depends on the rows of both turns: a tool-blocked inject hides a
``[STEERING …]`` note, a steer the model read or one taken back stops that walk, and
a blank reply is never drawn. This test builds every old turn of one or two rows
(three rows took about 20 s) against every new turn of one or two rows from those
kinds and two more for the new turn (a reply of only U+200B, and a host approval
decline), presses Regenerate,
runs the real ``settle_regenerate`` with the transcript write stubbed, and checks
what the page would draw afterwards.

The press is a copy of the handler's scan (``chat_regenerate``) for the row kinds
built here: it steps past a taken-back steer, stops at any other ``user`` row and
skips a reply the page draws as nothing. The stash is built as the handler builds
it for a row with no versions. The tests in ``test_regenerate_hidden_reply.py``
drive the real handler over the named shapes.
"""

from __future__ import annotations

import itertools
from unittest.mock import AsyncMock, patch

import pytest
from chat_regenerate_cov80_helpers import state_fixture  # noqa: F401

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.chat_delivery import STEER_RETRACTABLE_META, STEER_STATE_CONSUMED
from kiro_crew.dashboard.chat_turn.regenerate_swap import RegenerateTarget
from kiro_crew.dashboard.chat_utils import HOST_DECLINE_CAUSE_META_KEY, variant_from_row
from kiro_crew.dashboard.hidden_reply import is_hidden_reply_at
from kiro_crew.dashboard.state_parts.injected_turns import REFUSAL_INBAND_RECOVERY_PREFIX
from kiro_crew.dashboard.steer_retract import RETRACT_ACTION_META, RETRACT_UNSEND
from kiro_crew.dashboard.wire_rows import WireRows
from kiro_crew.history_schema import STEER_STATE_RETRACTED, is_retracted_steer_row

_BLOCK = f"{REFUSAL_INBAND_RECOVERY_PREFIX} The command was denied by policy."
_OLD_KINDS = ("text", "note", "block", "blank", "taken_back")
# "invisible" is a reply of only U+200B, which the turn records as a reply (it is
# not blank) and the page hides; "decline" is a row carrying a host approval
# decline's cause, the other way a turn counts as blocked.
_NEW_KINDS = ("text", "note", "block", "blank", "steer", "invisible", "decline")


def _append(slot, kind: str, n: int, *, new: bool) -> None:
    """Append one row of *kind*; *n* keeps every text unique, so a version is
    matched to the row it was written as by its text alone."""
    if kind == "block":
        slot.append("inject", _BLOCK, "msg msg-inject")
    elif kind == "decline":
        slot.append(
            "inject",
            f"approval {n} could not be delivered",
            "msg msg-inject",
            meta={HOST_DECLINE_CAUSE_META_KEY: "approval_undeliverable"},
        )
    elif kind == "taken_back":
        slot.append(
            "user",
            "",
            "msg msg-u",
            meta={
                "steer": True,
                "steerState": STEER_STATE_RETRACTED,
                RETRACT_ACTION_META: RETRACT_UNSEND,
                STEER_RETRACTABLE_META: False,
            },
        )
    elif kind == "steer":
        slot.append(
            "user",
            f"steer {n}",
            "msg msg-u",
            meta={"steer": True, "steerState": STEER_STATE_CONSUMED},
        )
    else:
        text = {
            "text": f"reply {n}",
            "note": f"[STEERING steer-{n:08x}: note {n}]",
            "blank": "",
            "invisible": "\u200b",
        }[kind]
        row = slot.append("assistant", text, "msg msg-a")
        if new:
            # A blank row answers nothing, so it is not recorded as a reply.
            chat_runner._note_reply_row(slot, row)


def _press(rows: list[dict]) -> tuple[int, int] | None:
    """The handler's target scan for these row kinds: (target, request) or None."""
    wire = WireRows(rows)
    target = -1
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i]
        if is_retracted_steer_row(row):
            continue
        if row.get("role") == "user":
            break
        if row.get("role") == "assistant" and not is_hidden_reply_at(wire, i):
            target = i
            break
    if target < 0:
        return None
    request = next(
        i
        for i in range(target - 1, -1, -1)
        if rows[i].get("role") == "user" and not is_retracted_steer_row(rows[i])
    )
    return target, request


def _drawn(rows: list[dict]) -> list[dict]:
    wire = WireRows(rows)
    return [
        r
        for i, r in enumerate(rows)
        if r.get("role") == "assistant" and not is_hidden_reply_at(wire, i)
    ]


def _shapes(max_old: int):
    for old_len in range(1, max_old + 1):
        for old in itertools.product(_OLD_KINDS, repeat=old_len):
            for new_len in (1, 2):
                for new in itertools.product(_NEW_KINDS, repeat=new_len):
                    yield old, new


_NO_PRESS = "no press"


async def _check(state, name: str, old: tuple, new: tuple) -> str | None:
    """Press and settle one shape: the first broken property, ``_NO_PRESS`` when
    the old turn offers no Regenerate, or None."""
    slot = state.get_or_create_slot(name)
    slot.append("user", "draft the rollout plan")
    for n, kind in enumerate(old):
        _append(slot, kind, n, new=False)
    press = _press(slot.messages)
    if press is None:
        return _NO_PRESS
    target_idx, request_idx = press
    pressed = slot.messages[target_idx]
    pressed_text = pressed["content"]
    slot._pending_variants = [variant_from_row(pressed)]
    target = RegenerateTarget(
        generation=slot._turn_generation,
        rows=list(slot.messages[request_idx + 1 :]),
        history_key=chat_runner.slot_history_key(slot),
        slot_name=name,
    )
    slot._regenerate_target = target
    for n, kind in enumerate(new, start=len(old)):
        _append(slot, kind, n, new=True)
    retired = {id(r) for r in target.rows}
    post = [r for r in slot.messages if id(r) not in retired]
    post_wire = WireRows(post)
    mids = set(target.reply_mids)
    step_one = any(
        chat_runner.row_mid(r) in mids and not is_hidden_reply_at(post_wire, i)
        for i, r in enumerate(post)
    )

    await chat_runner.settle_regenerate(state, slot)

    rows = slot.messages
    drawn = _drawn(rows)
    reachable = any(r is pressed for r in drawn) or any(
        v.get("content") == pressed_text for r in drawn for v in (r.get("variants") or [])
    )
    if not reachable:
        return "the pressed reply is neither drawn nor a version of a drawn row"
    if not drawn:
        return "the turn has no drawn reply"
    if step_one:
        holder = next((r for r in rows if r.get("variants")), None)
        if holder is None:
            return "no row holds the versions"
        index = next(i for i, r in enumerate(rows) if r is holder)
        bare = {k: v for k, v in holder.items() if k not in ("variants", "variant_idx")}
        if is_hidden_reply_at(WireRows([bare if r is holder else r for r in rows]), index):
            return "the row with the versions is drawn only through its list"
        read_steer_after = any(
            r.get("role") == "user" and not is_retracted_steer_row(r) for r in rows[index + 1 :]
        )
        again = _press(rows)
        if not read_steer_after and (again is None or again[0] != index):
            return "the next press does not land on the row with the versions"
    return None


@pytest.mark.asyncio
async def test_every_small_shape_keeps_the_pressed_reply_reachable(state) -> None:
    failures: list[str] = []
    pressed = 0
    with patch.object(chat_runner, "save_slot_off_loop", new=AsyncMock(return_value=True)):
        for n, (old, new) in enumerate(_shapes(2)):
            broken = await _check(state, f"shape-{n}", old, new)
            if broken == _NO_PRESS:
                continue
            pressed += 1
            if broken is not None:
                failures.append(f"old={list(old)} new={list(new)}: {broken}")
    # 17 old turns of one or two rows offer a press, each against 56 new turns.
    assert pressed == 17 * 56
    assert not failures, f"{len(failures)} shapes broke, first ones:\n" + "\n".join(failures[:20])
