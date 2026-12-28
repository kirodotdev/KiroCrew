# SPDX-License-Identifier: Apache-2.0
"""A Bot's ``Workers at once`` is the same whether or not its workers conduct.

An owner decision in docs/decisions: with the Bot's ``worker_conducts`` switch on
and ``max_workers`` 0, the Bot has no limit of its own, so a ``session_create`` from the Bot's thread or from one of its conducting
workers, a ``session_revive`` and a ``session_fork`` open a fifth worker as they
do with the switch off. A limit the owner set applies as is, switch on or off.
All three verbs ask ``bot_worker_cap.worker_cap_refusal``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

import pytest
from test_mate_worker_dispatch import (  # noqa: F401
    _create,
    _fresh_create_budget,
    _start,
    _write_config,
    crewmate,
)

from kiro_crew import members
from kiro_crew.config.loader import KiroCrewAgentConfig, _invalidate_config_cache
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.session_control import SessionControlError
from kiro_crew.mate_worker import MATE_WORKER_AGENT

#: The removed bound held a Bot whose workers conduct to four with no owner limit;
#: each case below opens past it.
FOUR = 4


def _bot(tmp_path, **fields) -> None:
    """Write pixel's owner-set fields as the Profile's PUT would store them."""
    path = tmp_path / "config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["agents"]["pixel"].update(fields)
    _write_config(path, config)
    _invalidate_config_cache()


def _open_workers(state, caller, count: int) -> list[str]:
    return [_create(state, caller)["target"] for _ in range(count)]


def _refused(call) -> SessionControlError:
    with pytest.raises(SessionControlError) as err:
        call()
    assert err.value.code == "bot_worker_cap_reached"
    assert err.value.status == 409
    return err.value


def _with_history(state, key: str) -> None:
    state.get_slot(key).messages.extend(
        [{"role": "user", "content": "m0"}, {"role": "assistant", "content": "m1"}]
    )


def test_no_fixed_bound_is_left():
    """No constant stands in for the owner's 0 while the switch is on."""
    from kiro_crew.config import sections_session

    assert not hasattr(sections_session, "BOT_MAX_WORKERS_CONDUCTING")


@pytest.mark.parametrize("on", [True, False])
def test_the_threads_fifth_create_opens(crewmate, tmp_path, on):  # noqa: F811
    """Fails on a tree that reads 0 as 4 while the switch is on."""
    state, caller, _execution = crewmate
    _bot(tmp_path, worker_conducts=on)
    _open_workers(state, caller, FOUR)
    assert _create(state, caller)["target"] in state._slots


def _conducting_worker(state, caller, tmp_path):
    """pixel's switch on; the thread's first worker, its session started with the kit."""
    _bot(tmp_path, worker_conducts=True)
    worker = state.get_slot(_create(state, caller)["target"])
    assert members.conducting_worker_session(slot_history_key(worker))
    _start(state, worker)
    return worker


def _template_child(state, worker) -> str:
    return _create(state, worker, agent=MATE_WORKER_AGENT, agent_kind="template")["target"]


def test_a_conducting_workers_fifth_create_opens(crewmate, tmp_path):  # noqa: F811
    state, caller, _execution = crewmate
    worker = _conducting_worker(state, caller, tmp_path)
    _open_workers(state, caller, 2)
    _template_child(state, worker)
    assert _template_child(state, worker) in state._slots


def test_a_conducting_workers_fork_opens_the_fifth(crewmate, tmp_path):  # noqa: F811
    state, caller, _execution = crewmate
    worker = _conducting_worker(state, caller, tmp_path)
    child = _template_child(state, worker)
    _with_history(state, child)
    _open_workers(state, caller, 2)
    forked = asyncio.run(
        sc.fork_session(state, caller_session_key=slot_history_key(worker), source=child)
    )
    assert forked["target"] in state._slots


def test_a_revive_opens_the_fifth_with_the_switch_on(crewmate, tmp_path, monkeypatch):  # noqa: F811
    state, caller, _execution = crewmate
    # The crew log's creation lineage, which a fenced reviver needs, is off here.
    monkeypatch.setattr(sc, "_creation_parent", lambda key: caller.key)
    _bot(tmp_path, worker_conducts=True)
    key = _create(state, caller)["target"]
    _with_history(state, key)
    state.get_slot(key)._dirty = True
    asyncio.run(sc.close_target(state, caller_session_key=slot_history_key(caller), target=key))
    assert key not in state._slots
    meta = state.conversation_log.get_metadata(f"dashboard:{key}")
    # The close is strictly before the revive (the revive helpers explain why).
    state.conversation_log.update_metadata(
        f"dashboard:{key}", {"closed_at": float(meta["closed_at"]) - 60.0}
    )
    _open_workers(state, caller, FOUR)
    asyncio.run(sc.revive_session(state, caller_session_key=slot_history_key(caller), target=key))
    assert key in state._slots


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize("cap", [2, 6])
def test_a_limit_the_owner_set_is_used_as_is(crewmate, tmp_path, cap, on):  # noqa: F811
    state, caller, _execution = crewmate
    _bot(tmp_path, worker_conducts=on, max_workers=cap)
    _open_workers(state, caller, cap)
    assert _refused(lambda: _create(state, caller)).message == (
        f"this Bot already has {cap} sessions open and its owner allows {cap} at once. A "
        "session keeps its seat until it is closed: close one that has finished "
        "(session_close), then try again. Only the owner can change this limit, on "
        "the Bot's settings page."
    )


def test_a_conducting_workers_creates_keep_the_owners_limit(crewmate, tmp_path):  # noqa: F811
    """The owner's number counts the thread's workers and a worker's children together."""
    state, caller, _execution = crewmate
    worker = _conducting_worker(state, caller, tmp_path)
    _bot(tmp_path, max_workers=3)
    _open_workers(state, caller, 1)
    _template_child(state, worker)
    before = set(state._slots)
    _refused(lambda: _template_child(state, worker))
    assert set(state._slots) == before


def test_a_refusal_over_the_limit_names_the_closes_that_free_a_seat(
    crewmate, tmp_path  # noqa: F811
):
    """Six open when the owner lowers the limit to 2: one close frees no seat, so the
    refusal says how many do, and that many do."""
    state, caller, _execution = crewmate
    opened = _open_workers(state, caller, 6)
    _bot(tmp_path, worker_conducts=True, max_workers=2)
    surplus = 6 - 2 + 1

    def close(key: str) -> None:
        asyncio.run(sc.close_target(state, caller_session_key=slot_history_key(caller), target=key))

    assert f"close {surplus} sessions that have finished (session_close), then " in (
        _refused(lambda: _create(state, caller)).message
    )
    for key in opened[: surplus - 1]:
        close(key)
    assert "close one that has finished" in _refused(lambda: _create(state, caller)).message
    close(opened[surplus - 1])
    assert _create(state, caller)["target"] in state._slots


def test_the_texts_name_no_fixed_limit():
    """The settings hints and the Settings page name no number for the switch's 0."""
    help_of = {f.name: f.metadata["help"] for f in dataclasses.fields(KiroCrewAgentConfig)}
    assert "0 (the default) sets no limit, whether or not Workers can conduct is on." in (
        help_of["max_workers"]
    )
    assert "at most" not in help_of["worker_conducts"]
    page = Path(__file__).resolve().parents[1] / "website/src/pages/members/CrewProfileSettings.tsx"
    assert "CONDUCTING_WORKER_LIMIT" not in page.read_text(encoding="utf-8")
