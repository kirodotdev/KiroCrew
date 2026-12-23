"""A mode picked while the chats come back never ends wider than the same pick made later.

The session list shows the chats before their kept approval modes are back, so a person
or an app can pick a mode in that window. Each case here plays the picks twice: in the
window, and after the restore has ended.
"""

from __future__ import annotations

import itertools

import pytest
from chat_test_helpers import _make_state

from kiro_crew.crew_log import session_tree_projection
from kiro_crew.dashboard import chat_trust_restart as kept
from kiro_crew.dashboard import mode_scope
from kiro_crew.dashboard.approve_for_me import approve_for_me_keys
from kiro_crew.dashboard.chat_handlers import apply_approval_mode
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state import _ChatSlot

#: Each chat created the next one.
CHAIN = ("lead", "worker", "helper")
CREATOR = dict(zip(CHAIN[1:], CHAIN))
RANK = {"normal": 0, "approve_for_me": 1, "trust_reads": 2, "trust": 3}
#: What the record holds for a chat; "" is a chat that follows its creator.
KEPT = ("", "normal", "approve_for_me", "trust_reads", "trust")
PICKS = tuple(
    itertools.product(("person", "app"), CHAIN, ("normal", "trust_reads", "trust")),
)


@pytest.fixture
def play(tmp_path, monkeypatch):
    monkeypatch.setattr(session_tree_projection, "creator_of", lambda key: CREATOR.get(key, ""))
    monkeypatch.setattr(kept.kept_grants, "remove_record", lambda _name: True)
    state = _make_state(tmp_path)
    state.push_slots_update = lambda *_a, **_k: None
    policies: dict[str, str] = {}
    state.sessions.set_approval_policy = policies.__setitem__

    async def _no_restart(*_a) -> None:
        return None

    monkeypatch.setattr(kept, "_restart_for_approve_for_me", _no_restart)

    def _shown() -> dict[str, str]:
        shown = {}
        for key, slot in state._slots.items():
            mode = kept._held_mode(slot)
            if not mode and effective_session_key(slot) in approve_for_me_keys(state):
                mode = "approve_for_me"
            shown[key] = mode or "normal"
            # What the chat's sub-agents run under.
            auto = policies.get(effective_session_key(slot)) == "auto"
            shown[f"{key}'s agents"] = "trust" if auto else "normal"
        return shown

    async def _pick(who: str, key: str, mode: str) -> None:
        slot = state._slots[key]
        answer = await apply_approval_mode(
            state,
            mode=mode,
            slot=slot,
            slot_key=key,
            request_app="" if who == "person" else "an-app",
            cron_creator="",
            audit_caller=lambda label: label,
            owner_set=who == "person",
        )
        assert answer.status == 200
        if who == "person":
            mode_scope.note_own_pick(state, slot, True)

    async def _play(modes, order, picks, *, built=None) -> list[dict[str, str]]:
        """The modes after each pick and at the end. *built*: how many chats are back when
        each pick comes; None: all come after the restore."""
        for name in (kept._PICKS_ATTR, kept._RESTORED_ATTR, "_chat_trust_restored_early"):
            if hasattr(state, name):
                delattr(state, name)
        state._slots.clear()
        policies.clear()
        approve_for_me_keys(state).clear()
        held = tuple(
            kept.HeldMode(key, modes[key], f"dashboard:{key}", keep=True, own_pick=True)
            for key in order
            if modes[key]
        )
        state._chat_trust_held = held
        seen: list[dict[str, str]] = []

        async def _make_picks(count: int | None) -> None:
            for pick, when in zip(picks, built or itertools.repeat(None)):
                if when == count:
                    await _pick(*pick)
                    seen.append(_shown())

        for count, key in enumerate(CHAIN, 1):
            slot = state._slots[key] = _ChatSlot(key)
            if key in CREATOR:
                slot._created_by = CREATOR[key]
                slot._posture_inherited = True
            await _came_back(state, held, key)
            await _make_picks(count)
        await kept._restore(state, held)
        setattr(state, kept._RESTORED_ATTR, True)
        await _make_picks(None)
        seen.append(_shown())
        return seen

    return _play


async def _came_back(state, held, key: str) -> None:
    early = getattr(kept, "restore_chat", None)
    if early is not None:
        await early(state, held, key)


def _wider(window: list[dict[str, str]], later: list[dict[str, str]]) -> list[tuple]:
    return [
        (step, key, mode, after[key])
        for step, (now, after) in enumerate(zip(window, later))
        for key, mode in now.items()
        if key in after and RANK[mode] > RANK[after[key]]
    ]


@pytest.mark.asyncio
async def test_kept_modes_come_back_the_same_in_every_record_order(play) -> None:
    [end] = await play({"lead": "trust", "worker": "trust_reads", "helper": ""}, CHAIN, ())
    assert [end[key] for key in CHAIN] == ["trust", "trust_reads", "trust_reads"]
    for modes in itertools.product(KEPT, repeat=3):
        case = dict(zip(CHAIN, modes))
        first = await play(case, CHAIN, ())
        for order in itertools.permutations(CHAIN):
            assert await play(case, order, ()) == first, (case, order)


@pytest.mark.asyncio
@pytest.mark.parametrize("built", [1, 2, 3])
@pytest.mark.parametrize("who", ["person", "app"])
async def test_one_pick_in_the_window_ends_no_wider_than_after_it(play, who, built) -> None:
    for modes in itertools.product(("", "trust_reads", "trust"), repeat=3):
        case = dict(zip(CHAIN, modes))
        for pick in PICKS:
            if pick[0] == who and CHAIN.index(pick[1]) < built:
                window = await play(case, CHAIN, (pick,), built=(built,))
                assert _wider(window, await play(case, CHAIN, (pick,))) == [], (case, pick)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "modes, picks",
    [
        # The helper's app pick would outlast the lead's lower one.
        (("trust", "", ""), (("app", "helper", "trust"), ("app", "lead", "trust_reads"))),
        # The lead's kept Trust would lift both again.
        (("trust", "", ""), (("app", "helper", "normal"), ("app", "worker", "normal"))),
        # The person's Trust on the lead would lift a helper with its own kept Reads.
        (
            ("normal", "", "trust_reads"),
            (("person", "lead", "trust"), ("person", "helper", "trust_reads")),
        ),
        (("trust", "trust_reads", "trust"), (("app", "worker", "normal"),) * 2),
    ],
)
async def test_two_picks_in_the_window_end_no_wider_than_after_it(play, modes, picks) -> None:
    case = dict(zip(CHAIN, modes))
    for order in itertools.permutations(CHAIN):
        window = await play(case, order, picks, built=(3, 3))
        assert _wider(window, await play(case, order, picks)) == [], order
