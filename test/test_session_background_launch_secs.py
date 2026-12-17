"""The background-launch age a stall wake names, read through the dashboard's slots."""

from __future__ import annotations

from types import SimpleNamespace

from kiro_crew.dashboard.chat_utils_slots import session_key_for


def session_background_launch_secs(state, session_key):
    # Imported per call so this file still collects where the reader is missing.
    from kiro_crew.dashboard.session_activity import session_background_launch_secs as read

    return read(state, session_key)


class _Provider:
    def __init__(self, launch):
        self._launch = launch

    def background_launch(self):
        return self._launch


class _Sessions:
    def __init__(self, providers):
        self.providers = providers
        self.asked: list[str] = []

    def get_provider(self, key):
        self.asked.append(key)
        return self.providers.get(key)


class _State:
    def __init__(self, slots, providers):
        self._slots = slots
        self.sessions = _Sessions(providers)

    def get_slot(self, key):
        return self._slots.get(key)


def _slot(key: str):
    return SimpleNamespace(key=key, linked_session_key="")


def test_an_idle_workers_newest_launch_is_read_from_the_session_its_turns_run_on():
    session = session_key_for("chat-1")
    state = _State({"chat-1": _slot("chat-1")}, {session: _Provider((600.0, "pytest"))})
    assert session_background_launch_secs(state, "chat-1") == 600.0
    assert state.sessions.asked == [session]


def test_the_prefixed_slot_spelling_is_tried():
    session = session_key_for("dashboard_chat-1")
    slots = {"dashboard_chat-1": _slot("dashboard_chat-1")}
    state = _State(slots, {session: _Provider((90, "gate"))})
    assert session_background_launch_secs(state, "chat-1") == 90.0


def test_no_slot_no_session_no_launch_or_a_raising_read_answers_none():
    session = session_key_for("chat-1")
    assert session_background_launch_secs(None, "chat-1") is None
    assert session_background_launch_secs(_State({}, {}), "chat-1") is None
    assert session_background_launch_secs(_State({"chat-1": _slot("chat-1")}, {}), "chat-1") is None
    nothing = _State({"chat-1": _slot("chat-1")}, {session: _Provider(None)})
    assert session_background_launch_secs(nothing, "chat-1") is None

    class _Broken(_State):
        def get_slot(self, key):
            raise RuntimeError("table torn")

    assert session_background_launch_secs(_Broken({}, {}), "chat-1") is None
