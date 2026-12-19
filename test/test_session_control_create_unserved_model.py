"""``session_create`` judges a named model as ``session_set_model`` judges a pick.

The child's first turn leaves a pin its harness does not serve unsent and runs
the harness's default, so a create that stored such an id would answer with a
model the child never runs. An explicit id is refused before anything is
allocated; with no model list cached there is no evidence and it is pinned.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state

from kiro_crew import model_registry
from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key

#: The kiro-cli catalog the tests cache for the default harness.
_KIRO_IDS = ["claude-sonnet-4.5", "claude-opus-4.8", "deepseek-3.2"]


@pytest.fixture(autouse=True)
def _enabled(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    create_rate_limit.reset_for_tests()
    yield
    create_rate_limit.reset_for_tests()


def _cache(monkeypatch, lists: dict[str, list[str]]) -> None:
    """Cache *lists* as the ids each registry namespace last advertised."""
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", dict(lists))


def _create(state, caller, model: str) -> dict:
    return asyncio.run(
        sc.create_session(state, caller_session_key=slot_history_key(caller), model=model)
    )


@pytest.mark.parametrize("model", ["no-such-model", "gpt-6-astra"])
def test_a_model_the_harness_does_not_serve_is_refused_before_allocation(
    tmp_path, monkeypatch, model
):
    """An unknown id, and one only another harness's list holds."""
    _cache(monkeypatch, {"acp": _KIRO_IDS, "codex": ["gpt-6-astra"]})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    before = state.live_slot_count()

    with pytest.raises(sc.SessionControlError) as exc:
        _create(state, caller, model)

    assert exc.value.code == "model_rejected"
    assert repr(model) in str(exc.value)
    assert state.live_slot_count() == before


def test_a_model_the_harness_serves_is_pinned(tmp_path, monkeypatch):
    _cache(monkeypatch, {"acp": _KIRO_IDS})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    created = _create(state, caller, "deepseek-3.2")

    assert created["model"] == "deepseek-3.2"
    assert state.get_slot(created["target"]).model == "deepseek-3.2"


def test_with_no_cached_list_a_well_formed_id_is_pinned(tmp_path, monkeypatch):
    _cache(monkeypatch, {})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    created = _create(state, caller, "no-such-model")

    assert state.get_slot(created["target"]).model == "no-such-model"


def test_a_kiro_cli_alias_is_pinned_as_the_harness_id(tmp_path, monkeypatch):
    """Stored as written, the alias would be withheld at the first turn."""
    _cache(monkeypatch, {"acp": _KIRO_IDS})
    wire = model_registry.acp_id_correction("sonnet")
    assert wire and wire != "sonnet", "the registry names a kiro-cli id for the alias"
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")

    created = _create(state, caller, "sonnet")

    assert created["model"] == wire
    assert state.get_slot(created["target"]).model == wire
