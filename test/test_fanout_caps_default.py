"""One conductor running 1000 workers is refused nothing by default.

The open-item cap, the per-creator session cap and the global live-session ceiling
only guard memory, so they are lifted where chats share processes
(``limits_off.OFF_BY_DEFAULT``).
"""

from __future__ import annotations

import contextlib
import json
import logging
from types import SimpleNamespace

import pytest
from chat_test_helpers import _make_state

from kiro_crew import limits_off
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard.state import (
    MAX_LIVE_SLOTS,
    creator_slot_cap_refusal,
    live_slot_cap,
)

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CONDUCTOR = "chat-1-conductor"
WORKERS = 1000


@pytest.fixture(autouse=True)
def _shipped_default(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


def test_a_conductor_opens_a_thousand_items_and_none_is_refused():
    wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    for index in range(WORKERS):
        wl.apply_conductor_action(
            CONDUCTOR, "create", title=f"w{index}", acceptance={"kind": "human_approval"}
        )
    open_items = [
        i for i in wl.list_work_items(CONDUCTOR) if i.state not in wl.TERMINAL_ITEM_STATES
    ]
    assert len(open_items) == WORKERS


def test_a_goal_bound_the_user_set_still_holds():
    wl.ensure_conductor(CONDUCTOR, goal="g")
    wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=2)
    for index in range(2):
        wl.apply_conductor_action(
            CONDUCTOR, "create", title=f"w{index}", acceptance={"kind": "human_approval"}
        )
    with pytest.raises(wl.WorkLedgerError) as err:
        wl.apply_conductor_action(
            CONDUCTOR, "create", title="w2", acceptance={"kind": "human_approval"}
        )
    assert err.value.code == wl.CODE_GOAL_CONCURRENCY_CAP_REACHED


def _create(count: int) -> None:
    for index in range(count):
        wl.apply_conductor_action(
            CONDUCTOR, "create", title=f"w{index}", acceptance={"kind": "human_approval"}
        )


def test_a_goal_stored_at_mains_default_is_the_default():
    """A goal header written by main stores its default cap, 32: still the default.
    Main's writer stores no ``concurrency_cap_set`` mark, so none is on this header."""
    wl.ensure_conductor(CONDUCTOR, goal="g")
    wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=32)
    header = wl.conductor_dir(CONDUCTOR) / "conductor.json"
    raw = json.loads(header.read_text(encoding="utf-8"))
    raw.pop("concurrency_cap_set", None)
    header.write_text(json.dumps(raw), encoding="utf-8")
    _create(33)


def test_a_goal_bound_above_the_default_still_holds():
    wl.ensure_conductor(CONDUCTOR, goal="g")
    wl.apply_conductor_action(CONDUCTOR, "goal", concurrency_cap=wl.MAX_ITEMS_PER_CONDUCTOR + 1)
    _create(wl.MAX_ITEMS_PER_CONDUCTOR + 1)
    with pytest.raises(wl.WorkLedgerError) as err:
        _create(1)
    assert err.value.code == wl.CODE_GOAL_CONCURRENCY_CAP_REACHED


def test_a_creator_holding_a_thousand_sessions_may_open_another(tmp_path):
    state = _make_state(tmp_path)
    state.creator_slot_count = lambda _key: WORKERS  # type: ignore[method-assign]
    assert creator_slot_cap_refusal(state, "chat-lead") is None


def test_the_live_session_ceiling_is_lifted_and_comes_back_where_chats_do_not_share(
    _floor_monkeypatch,
):
    assert live_slot_cap(MAX_LIVE_SLOTS) == limits_off.UNLIMITED
    _floor_monkeypatch.setattr(limits_off, "_shares", lambda: False)
    _floor_monkeypatch.setattr(limits_off, "_refused_by_structure", lambda: False)
    assert live_slot_cap(MAX_LIVE_SLOTS) == MAX_LIVE_SLOTS


def test_a_refusal_at_the_lifted_ceiling_names_the_ceiling_in_force(caplog):
    """A create, fork or revive refused at the live-session ceiling, and a workflow
    result held back at it, name the ceiling they were judged against, not main's."""
    from kiro_crew import fabric_session_create as fab
    from kiro_crew.dashboard import workflow_inject

    full = SimpleNamespace(live_slot_count=lambda: limits_off.UNLIMITED)
    refusal = fab.cap_refusal(full, CONDUCTOR, contextlib.nullcontext(), MAX_LIVE_SLOTS)
    assert refusal == (f"slot cap reached ({limits_off.UNLIMITED})", "slot_cap_reached")
    with caplog.at_level(logging.WARNING, logger=workflow_inject.__name__):
        assert workflow_inject._fallback_slot_at_cap(full, "wf_cap") is True
    said = [r.getMessage() for r in caplog.records if r.name == workflow_inject.__name__]
    (warned,) = [line for line in said if "live session ceiling" in line]
    assert f"ceiling ({limits_off.UNLIMITED})" in warned


@pytest.mark.parametrize("shares_kas", [True, False])
def test_the_count_caps_are_lifted_by_default_only_on_shared_kas(monkeypatch, shares_kas):
    """Only one KAS process serving many chats makes 1000 workers cheap; on any
    other backend the open-item and per-creator caps stay as on main."""
    monkeypatch.setattr(limits_off, "_shares", lambda: shares_kas)

    caps = (limits_off.LEDGER_ITEMS, limits_off.SESSIONS_PER_CREATOR)
    for name in caps:
        assert limits_off.lifted(name) is shares_kas


# -- a gateway whose chats share nothing keeps the counts set before sharing ---------


@pytest.fixture
def unshared(_floor_monkeypatch, request):
    """A default backend outside the sharing set, or KAS with the operator's switch off."""
    from kiro_crew.acp import chat_runtime_sharing as crs
    from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
    from kiro_crew.config.loader import _invalidate_config_cache

    _invalidate_config_cache()
    if request.param == "kiro-cli":
        _floor_monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KIRO)
    else:
        _floor_monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
        _floor_monkeypatch.setattr(crs, "chat_runtime_sharing_enabled", lambda cfg: False)
    yield
    _invalidate_config_cache()


def _open_items(count: int) -> None:
    for index in range(count):
        wl.apply_conductor_action(
            CONDUCTOR, "create", title=f"w{index}", acceptance={"kind": "human_approval"}
        )


@pytest.mark.parametrize("unshared", ["kiro-cli", "switch off"], indirect=True)
def test_per_creator_is_50_where_nothing_is_shared(unshared, tmp_path):
    from kiro_crew.dashboard.state_parts.slot_directory import max_slots_per_creator

    assert max_slots_per_creator() == 50
    state = _make_state(tmp_path)
    state.creator_slot_count = lambda _key: 49  # type: ignore[method-assign]
    assert creator_slot_cap_refusal(state, "chat-lead") is None
    state.creator_slot_count = lambda _key: 50  # type: ignore[method-assign]
    assert creator_slot_cap_refusal(state, "chat-lead") is not None


@pytest.mark.parametrize("unshared", ["kiro-cli", "switch off"], indirect=True)
def test_an_owners_number_wins_where_nothing_is_shared(unshared, tmp_path):
    import json
    import os

    from kiro_crew.config.loader import _invalidate_config_cache
    from kiro_crew.dashboard.state_parts.slot_directory import max_slots_per_creator

    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    assert os.environ["KIROCREW_HOME"] == str(home)
    for stored, cap in ((120, 120), (50, 50)):
        (home / "config.json").write_text(
            json.dumps({"session": {"max_per_creator": stored}}), encoding="utf-8"
        )
        _invalidate_config_cache()
        assert max_slots_per_creator() == cap


@pytest.mark.parametrize("unshared", ["kiro-cli", "switch off"], indirect=True)
@pytest.mark.parametrize("goal", [False, True])
def test_open_items_and_a_default_goal_stop_at_32_where_nothing_is_shared(unshared, goal):
    if goal:
        wl.ensure_conductor(CONDUCTOR, goal="drive the fleet")
    else:
        wl.ensure_conductor(CONDUCTOR)
    _open_items(32)
    with pytest.raises(wl.WorkLedgerError) as err:
        _open_items(1)
    assert err.value.code == wl.CODE_ITEM_CAP_EXCEEDED


def test_switching_sharing_off_closes_nothing_and_caps_only_new_creates(_floor_monkeypatch):
    """100 items open on a sharing gateway, then the operator's switch: all stay open."""
    from kiro_crew.acp import chat_runtime_sharing as crs
    from kiro_crew.acp_backends import ACP_BACKEND_KAS

    _floor_monkeypatch.setattr(limits_off, "_default_backend", lambda: ACP_BACKEND_KAS)
    wl.ensure_conductor(CONDUCTOR, goal="g")
    _open_items(100)
    _floor_monkeypatch.setattr(crs, "chat_runtime_sharing_enabled", lambda cfg: False)
    open_items = [
        i for i in wl.list_work_items(CONDUCTOR) if i.state not in wl.TERMINAL_ITEM_STATES
    ]
    assert len(open_items) == 100
    with pytest.raises(wl.WorkLedgerError) as err:
        _open_items(1)
    assert err.value.code == wl.CODE_ITEM_CAP_EXCEEDED
