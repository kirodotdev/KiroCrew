"""The App's name on the owner's slot rows (``crew_api_app_chat_labels``)."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import crew_api_app_chat_labels as labels


class _Loop:
    """Records what would run on the loop; runs nothing."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def is_closed(self) -> bool:
        return False

    def call_soon_threadsafe(self, *args) -> None:
        self.calls.append(args)

    def run_in_executor(self, *args) -> None:
        raise AssertionError("the test loop runs nothing")


class _State:
    def __init__(self) -> None:
        self.serving_loop = _Loop()
        self.pushes = 0

    def push_slots_update(self) -> None:
        self.pushes += 1


@pytest.fixture(autouse=True)
def _fresh_names():
    labels.forget_all()
    yield
    labels.forget_all()


def _row(app: object) -> dict:
    return {"key": "k", "app": app}


def test_a_pass_never_reads_the_grant_and_asks_once(monkeypatch):
    monkeypatch.setattr(labels, "_read_name", lambda _gid: pytest.fail("read on the pass"))
    state = _State()
    rows = [_row("local-grant:g1"), _row("local-grant:g1")]
    labels.stamp(state, rows)
    labels.stamp(state, [_row("local-grant:g1")])
    assert all(labels.FIELD not in r for r in rows)
    assert len(state.serving_loop.calls) == 1
    assert state.serving_loop.calls[0][2:] == (labels._fill, state, "g1")


def test_the_name_read_off_the_loop_is_stamped_and_pushed(monkeypatch):
    monkeypatch.setattr(labels, "_read_name", lambda gid: "Notes Helper" if gid == "g1" else "")
    state = _State()
    labels._fill(state, "g1")
    assert state.pushes == 1
    rows = labels.stamped(state, [_row("local-grant:g1")])
    assert rows[0][labels.FIELD] == "Notes Helper"
    assert state.serving_loop.calls == []


def test_a_grant_that_names_nothing_gets_no_label_and_no_push(monkeypatch):
    monkeypatch.setattr(labels, "_read_name", lambda _gid: "")
    state = _State()
    labels._fill(state, "gone")
    assert state.pushes == 0
    rows = labels.stamped(state, [_row("local-grant:gone")])
    assert labels.FIELD not in rows[0]
    assert state.serving_loop.calls == []


@pytest.mark.parametrize("app", [None, "", "notes-helper", 7, "local-grant:"])
def test_a_row_no_local_grant_opened_is_left_alone(app):
    state = _State()
    rows = labels.stamped(state, [_row(app)])
    assert labels.FIELD not in rows[0]
    assert state.serving_loop.calls == []


def test_no_serving_loop_means_no_read():
    state = _State()
    state.serving_loop = None
    rows = labels.stamped(state, [_row("local-grant:g1")])
    assert labels.FIELD not in rows[0]


def test_the_read_name_is_stripped_and_capped(monkeypatch):
    from kiro_crew.dashboard import local_authorization as la

    class _Records:
        def grant(self, _gid):
            return {"client_name": "  " + "n" * (la.CLIENT_NAME_MAX + 10) + "  "}

    monkeypatch.setattr(la, "gateway_local_authorization", lambda: _Records())
    assert labels._read_name("g1") == "n" * la.CLIENT_NAME_MAX


def test_an_unreadable_grant_is_not_kept_and_is_read_again(monkeypatch):
    from kiro_crew.dashboard import local_authorization as la

    class _Records:
        def grant(self, _gid):
            raise OSError("damaged")

    monkeypatch.setattr(la, "gateway_local_authorization", lambda: _Records())
    state = _State()
    labels._fill(state, "g1")
    assert state.pushes == 0
    rows = labels.stamped(state, [_row("local-grant:g1")])
    assert labels.FIELD not in rows[0]
    assert len(state.serving_loop.calls) == 1


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_rename_or_revocation_shows_once_the_name_is_stale(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(labels, "_clock", clock)
    names = {"g1": "Notes Helper"}
    monkeypatch.setattr(labels, "_read_name", lambda gid: names.get(gid, ""))
    state = _State()
    labels._fill(state, "g1")
    names["g1"] = "Notes"
    clock.now += labels._FRESH_FOR - 1
    rows = labels.stamped(state, [_row("local-grant:g1")])
    assert rows[0][labels.FIELD] == "Notes Helper"
    assert state.serving_loop.calls == []

    clock.now += 1
    rows = labels.stamped(state, [_row("local-grant:g1")])
    assert rows[0][labels.FIELD] == "Notes Helper"
    assert len(state.serving_loop.calls) == 1
    labels._fill(state, "g1")
    assert state.pushes == 2
    assert labels.stamped(state, [_row("local-grant:g1")])[0][labels.FIELD] == "Notes"

    del names["g1"]
    clock.now += labels._FRESH_FOR
    labels._fill(state, "g1")
    assert state.pushes == 3
    assert labels.FIELD not in labels.stamped(state, [_row("local-grant:g1")])[0]


def test_reading_an_unchanged_name_again_asks_no_push(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(labels, "_clock", clock)
    monkeypatch.setattr(labels, "_read_name", lambda _gid: "Notes Helper")
    state = _State()
    labels._fill(state, "g1")
    clock.now += labels._FRESH_FOR
    labels._fill(state, "g1")
    assert state.pushes == 1


def test_a_name_kept_by_dropping_another_asks_no_push(monkeypatch):
    monkeypatch.setattr(labels, "_MAX_NAMES", 2)
    monkeypatch.setattr(labels, "_read_name", lambda gid: "App " + gid)
    state = _State()
    labels._fill(state, "g1")
    labels._fill(state, "g2")
    assert state.pushes == 2
    labels._fill(state, "g3")
    labels._fill(state, "g1")
    assert state.pushes == 2
    rows = labels.stamped(state, [_row("local-grant:g1"), _row("local-grant:g3")])
    assert [r[labels.FIELD] for r in rows] == ["App g1", "App g3"]
