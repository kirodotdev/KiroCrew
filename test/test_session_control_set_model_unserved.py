"""``session_set_model`` refuses a model the target's harness does not serve.

The cold start leaves such a pin unsent and runs the harness's default, so a
pick accepted here would report a switch the next turn never makes. The pick is
judged on the harness's cached model list, the vocabulary the session factory
and the composer chip judge a pin by; with no list cached there is no evidence
and the pick is accepted as before.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state

from kiro_crew import model_registry
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_utils import slot_history_key

#: The kiro-cli catalog the tests cache for the default harness.
_KIRO_IDS = ["claude-sonnet-4.5", "claude-opus-4.8", "deepseek-3.2"]


@pytest.fixture(autouse=True)
def _enabled(_floor_monkeypatch):
    _floor_monkeypatch.setattr(sc, "session_control_enabled", lambda: True)


def _cache(monkeypatch, lists: dict[str, list[str]]) -> None:
    """Cache *lists* as the ids each registry namespace last advertised."""
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", dict(lists))


def _set_model(state, caller, target: str, model: str) -> dict:
    return asyncio.run(
        sc.set_model_target(
            state, caller_session_key=slot_history_key(caller), target=target, model=model
        )
    )


def test_a_model_the_harness_does_not_serve_is_refused(tmp_path, monkeypatch):
    _cache(monkeypatch, {"acp": _KIRO_IDS})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")
    before = target.model

    with pytest.raises(sc.SessionControlError) as exc:
        _set_model(state, caller, "chat-2", "no-such-model")

    assert exc.value.code == "model_rejected"
    assert exc.value.status == 400
    assert "'no-such-model'" in str(exc.value)
    assert "model not changed" in str(exc.value)
    assert "claude-sonnet-4.5" in str(exc.value), "the refusal names models it serves"
    assert target._pending_model_pick is None
    assert target.model == before


def test_a_refused_pick_leaves_an_earlier_pending_pick_in_place(tmp_path, monkeypatch):
    """The issue's sequence: set Y, then an unknown id. The refusal changes
    nothing, so the next turn still runs on Y."""
    _cache(monkeypatch, {"acp": _KIRO_IDS})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")
    _set_model(state, caller, "chat-2", "claude-opus-4.8")

    with pytest.raises(sc.SessionControlError):
        _set_model(state, caller, "chat-2", "no-such-model")

    assert sc.apply_pending_model_pick(state, target) is True
    assert target.model == "claude-opus-4.8"


def test_a_model_the_harness_serves_becomes_the_pick(tmp_path, monkeypatch):
    _cache(monkeypatch, {"acp": _KIRO_IDS})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")

    out = _set_model(state, caller, "chat-2", "deepseek-3.2")

    assert out["model"] == "deepseek-3.2"
    assert target._pending_model_pick.model == "deepseek-3.2"


def test_a_spelling_the_cold_start_folds_is_accepted(tmp_path, monkeypatch):
    """A ``<namespace>::`` qualifier on a served id is peeled at session start,
    so it is no refusal here."""
    _cache(monkeypatch, {"acp": _KIRO_IDS})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")

    _set_model(state, caller, "chat-2", "kiro::claude-opus-4.8")

    assert target._pending_model_pick is not None


def test_another_harness_model_id_is_refused(tmp_path, monkeypatch):
    """An id another harness's list owns is withheld by the cold start's scope
    check, so it is refused here with the same reading."""
    _cache(monkeypatch, {"acp": _KIRO_IDS, "codex": ["gpt-6-astra"]})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")

    with pytest.raises(sc.SessionControlError) as exc:
        _set_model(state, caller, "chat-2", "gpt-6-astra")

    assert exc.value.code == "model_rejected"
    assert "another harness" in str(exc.value)
    assert target._pending_model_pick is None


def test_with_no_cached_list_an_unknown_id_is_accepted(tmp_path, monkeypatch):
    """No list means no evidence: refusing would trade a real but unlisted id
    for a false refusal."""
    _cache(monkeypatch, {})
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")

    _set_model(state, caller, "chat-2", "no-such-model")

    assert target._pending_model_pick.model == "no-such-model"


def test_the_list_is_read_for_the_targets_own_harness(tmp_path, monkeypatch):
    """A target on another harness is judged on that harness's list, not kiro's."""
    from types import SimpleNamespace

    _cache(monkeypatch, {"acp": _KIRO_IDS, "codex": ["gpt-6-astra"]})
    monkeypatch.setattr(sc, "select_provider_backend", lambda *_a, **_k: "codex")
    monkeypatch.setattr(
        sc,
        "capabilities_for",
        lambda _backend: SimpleNamespace(model_id_namespace="codex", provider_seam="acp"),
    )
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    target = state.get_or_create_slot("chat-2")

    _set_model(state, caller, "chat-2", "gpt-6-astra")
    assert target._pending_model_pick.model == "gpt-6-astra"

    with pytest.raises(sc.SessionControlError) as exc:
        _set_model(state, caller, "chat-2", "no-such-model")
    assert exc.value.code == "model_rejected"
    assert target._pending_model_pick.model == "gpt-6-astra"
