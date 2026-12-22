"""A conductor brought back by a restart still vouches for the workers it mints after it.

A restored chat reads as marked (``_wake_foreign_wrote``), because nobody knows who
wrote in it before the restart. Its job wakes keep asking. The workers it creates
in this boot start clean, and its live sends into them leave them clean while
nobody but the owner wrote in it since this boot (``deny_override.foreign_since_boot``) and it
runs on a mode the owner set.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import deny_override
from kiro_crew.dashboard.slot_persistence.metadata_codec import _read_participants


def _chat(key: str, **attrs: Any) -> Any:
    base = {
        "key": key,
        "agent": "kirocrew",
        "linked_session_key": "",
        "mode": "",
        "_others_wrote": False,
        "_wake_foreign_wrote": False,
        "_trust": True,
        "_trust_owner_set": True,
        "_participants": [],
        "_participants_dropped": {},
    }
    return SimpleNamespace(**{**base, **attrs})


class _State(SimpleNamespace):
    yolo = False

    def is_yolo_active(self) -> bool:
        return self.yolo

    def yolo_reaches(self, _slot: Any, **_kw: Any) -> bool:
        return self.yolo


@pytest.fixture
def crew(monkeypatch):
    from kiro_crew.crew_log import session_tree_projection

    monkeypatch.setattr(session_tree_projection, "creator_of", lambda _key: None)
    monkeypatch.setattr("kiro_crew.shared_crew.preview.preview_enabled", lambda: False)
    monkeypatch.setattr(deny_override, "_crew_is_owners_alone", lambda: True)
    monkeypatch.setattr(dash_bt, "wake_asks_nobody", lambda _t, _s: False)
    # This process's marks start empty for each test.
    monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT", set(), raising=False)
    conductor = _chat("chat-c")
    # Restored by a restart: the session file never says who wrote before it.
    _read_participants(SimpleNamespace(slot=conductor, meta={}))
    worker = _chat("chat-w", agent="kirocrew-worker", _lineage_minted=True, _created_by="chat-c")
    state = _State(_slots={s.key: s for s in (conductor, worker)})
    return state, conductor, worker


def _wake_takes_grant(state: Any, conductor: Any, worker: Any) -> bool:
    vouched = dash_bt.creator_vouches(state, worker, conductor.key, restored_send=True)
    deny_override.note_turn_opener(worker, "user", False, creator_sent=vouched)
    deny_override.note_turn_opener(worker, "agent", False, background=True)
    return dash_bt.wake_takes_no_grant(SimpleNamespace(_kas_wake=True), worker) is False


def test_a_restored_conductor_on_owner_trust_vouches_for_a_worker_minted_this_boot(crew):
    state, conductor, worker = crew
    assert conductor._wake_foreign_wrote is True
    assert deny_override.foreign_since_boot("chat-c") is False
    assert _wake_takes_grant(state, conductor, worker) is True
    # The conductor's own job wakes still ask: who wrote before the restart is unknown.
    assert dash_bt.wake_follows_chat_mode(conductor) is False


def test_a_restored_conductor_under_gateway_yolo_vouches_too(crew, monkeypatch):
    from kiro_crew import safety_override

    state, conductor, worker = crew
    conductor._trust = False
    state.yolo = True
    monkeypatch.setattr(
        safety_override,
        "safety_override",
        lambda: SimpleNamespace(has_grant=lambda: True, is_active=lambda: True),
    )
    assert _wake_takes_grant(state, conductor, worker) is True


def test_a_lapsed_gateway_grant_with_a_chat_yolo_does_not_vouch(crew, monkeypatch):
    """A gateway grant whose time ran out still exists until it is retired; the
    conductor's own per-chat YOLO must not stand in for it."""
    from kiro_crew import safety_override

    state, conductor, worker = crew
    conductor._trust = False
    state.yolo = True  # is_yolo_active and yolo_reaches pass on the chat's own YOLO
    monkeypatch.setattr(
        safety_override,
        "safety_override",
        lambda: SimpleNamespace(has_grant=lambda: True, is_active=lambda: False),
    )
    assert dash_bt.creator_vouches(state, worker, conductor.key, restored_send=True) is False
    assert _wake_takes_grant(state, conductor, worker) is False


@pytest.mark.parametrize(
    "has_grant,reaches",
    [(False, True), (True, False)],
    ids=["no-gateway-grant", "grant-does-not-reach-the-chat"],
)
def test_an_active_override_vouches_only_with_a_grant_that_reaches_the_conductor(
    crew, monkeypatch, has_grant, reaches
):
    from kiro_crew import safety_override

    state, conductor, worker = crew
    conductor._trust = False
    state.yolo = reaches
    monkeypatch.setattr(
        safety_override,
        "safety_override",
        lambda: SimpleNamespace(has_grant=lambda: has_grant, is_active=lambda: True),
    )
    assert dash_bt.creator_vouches(state, worker, conductor.key, restored_send=True) is False


@pytest.mark.parametrize("restored_send", [True, False], ids=["send", "card"])
def test_a_clean_chat_that_took_a_marked_creators_key_never_vouches(crew, restored_send):
    """A peer marked the creator after it sent; a clean chat now holding its key does not
    vouch at the drain or the turn open. The owner's own Trust on it clears that."""
    state, conductor, worker = crew
    deny_override.mark_wake_foreign(conductor)
    state._slots["chat-c"] = replacement = _chat("chat-c")
    vouched = dash_bt.creator_vouches(state, worker, "chat-c", restored_send=restored_send)
    assert vouched is False
    deny_override.clear_wake_foreign(replacement)
    vouched = dash_bt.creator_vouches(state, worker, "chat-c", restored_send=restored_send)
    assert vouched is True


def test_a_restored_conductor_vouches_only_for_a_send(crew):
    """Only a delivery passes ``restored_send``: a card press reads the creator's mark."""
    state, conductor, worker = crew
    assert dash_bt.creator_vouches(state, worker, conductor.key, restored_send=True) is True
    assert dash_bt.creator_vouches(state, worker, conductor.key) is False


@pytest.mark.parametrize(
    "change",
    [
        # A peer wrote into the conductor since this boot.
        lambda s, c, w: deny_override.note_turn_opener(c, "user", False),
        # The worker came back from disk: its lineage was not minted in this boot.
        lambda s, c, w: setattr(w, "_lineage_minted", False),
        # A Trust inheritance or an app set, not the owner.
        lambda s, c, w: setattr(c, "_trust_owner_set", False),
        # No mode at all.
        lambda s, c, w: setattr(c, "_trust", False),
    ],
    ids=["peer-wrote-since-boot", "worker-not-minted-this-boot", "trust-not-owners", "no-mode"],
)
def test_a_restored_conductor_does_not_vouch_otherwise(crew, change):
    state, conductor, worker = crew
    change(state, conductor, worker)
    assert dash_bt.creator_vouches(state, worker, conductor.key, restored_send=True) is False
    assert _wake_takes_grant(state, conductor, worker) is False


def test_a_mark_is_kept_and_a_full_set_marks_every_chat(monkeypatch, caplog):
    """No path drops a mark, since a chat's transcript can still be resumed. Past the
    cap the set stops growing and every chat reads marked (fail closed)."""
    monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT", set(), raising=False)
    monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT_MAX", 2)
    caplog.set_level("WARNING", logger=deny_override.logger.name)
    deny_override.mark_wake_foreign(SimpleNamespace(key="chat-a"))
    deny_override.mark_wake_foreign(SimpleNamespace(key="chat-b"))
    assert deny_override.foreign_since_boot("chat-c") is False
    deny_override.mark_wake_foreign(SimpleNamespace(key="chat-a"))  # already in: no overflow
    assert deny_override.foreign_since_boot("chat-c") is False
    deny_override.mark_wake_foreign(SimpleNamespace(key="chat-c"))  # one past the cap
    assert len(deny_override._FOREIGN_SINCE_BOOT) == 3  # the two keys and the full entry
    assert deny_override.foreign_since_boot("chat-never-marked") is True
    deny_override.mark_wake_foreign(SimpleNamespace(key="chat-d"))  # still full
    # The owner is told once, when the set fills, and the warning names the limit.
    [warning] = [r for r in caplog.records if r.name == deny_override.logger.name]
    assert warning.levelname == "WARNING" and "2 chats" in warning.getMessage()


@pytest.mark.parametrize(
    "name,history_key,marked",
    [
        ("chat-c", "chat-c", False),
        ("chat-c", "dashboard_chat-c", False),
        ("chat-c", "dashboard:chat-c", False),
        ("chat-n", "chat-c", True),
        (None, "", True),
    ],
    ids=["own-key", "own-filename-stem", "own-session-key", "another-chats-history", "import"],
)
def test_a_transcript_opened_as_another_chat_starts_marked(
    tmp_path, monkeypatch, name, history_key, marked
):
    """An import, or a resume under another chat's name, has no since-boot mark of
    its own to carry, so it starts marked and never vouches for a worker."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_api.resume import _materialise_slot_from_history

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT", set(), raising=False)
    state = _make_state(tmp_path)
    slot = _materialise_slot_from_history(
        state, name=name, history_key=history_key, meta={}, all_messages=[]
    )
    assert deny_override.foreign_since_boot(slot.key) is marked


def test_a_history_delete_keeps_a_closed_chats_mark(tmp_path, monkeypatch):
    """A delete can leave another transcript copy that resumes the chat, so its mark stays."""
    from chat_test_helpers import _make_state

    monkeypatch.setattr(deny_override, "_FOREIGN_SINCE_BOOT", set(), raising=False)
    state = _make_state(tmp_path)
    deny_override.mark_wake_foreign(SimpleNamespace(key="chat-c"))  # closed: no live slot
    state.release_deleted_slot_keys(["dashboard_chat-c", "chat-c"])
    assert deny_override.foreign_since_boot("chat-c") is True


def test_closing_and_resuming_the_conductor_keeps_this_boots_mark(crew):
    """A resume rebuilds the slot from the session file; the mark is the chat's, not the slot's."""
    state, conductor, worker = crew
    deny_override.note_turn_opener(conductor, "user", False)  # a peer wrote into it
    resumed = _chat("chat-c")
    _read_participants(SimpleNamespace(slot=resumed, meta={"_foreign_since_boot": False}))
    state._slots["chat-c"] = resumed
    assert dash_bt.creator_vouches(state, worker, "chat-c", restored_send=True) is False
    assert _wake_takes_grant(state, resumed, worker) is False
