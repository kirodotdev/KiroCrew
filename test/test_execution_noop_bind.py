"""``bind_session_execution(unless_bound=True)`` skips only a merge that changes nothing.

The skip runs inside the bind's persistent branch, after every check the bind makes,
on the bind's own fields and compare-and-set predicate, so these tests hold a skipping
call to the bind's own answers on the same record.
"""

from __future__ import annotations

import contextlib
import json

import pytest

from kiro_crew import execution_context as execution
from kiro_crew.history import ConversationLog
from kiro_crew.memory_stores import UnknownMemoryStore

KEY = "dashboard:noop-bind"


def _template(template_id: str = "kirocrew", store: str = "default") -> execution.ExecutionContext:
    return execution.ExecutionContext(
        None, execution.MemoryStoreRef(store), "template", template_id
    )


def bind_unless_bound(session_key, published, **kwargs) -> None:
    """A plain chat turn's call: the bind with its skip on."""
    execution.bind_session_execution(session_key, published, unless_bound=True, **kwargs)


@pytest.fixture
def merges(monkeypatch) -> list[dict]:
    """The fields of every metadata merge into this chat, as the bind hands them over."""
    seen: list[dict] = []
    real = ConversationLog.update_metadata_if

    def counted(self, key, fields, guard, **kwargs):
        if key == KEY:
            seen.append(dict(fields))
        return real(self, key, fields, guard, **kwargs)

    monkeypatch.setattr(ConversationLog, "update_metadata_if", counted)
    return seen


def _bound(bound: execution.ExecutionContext) -> execution.ExecutionContext:
    """*bound* published on a chat with a row behind its line, as a turn finds it."""
    ConversationLog().append(KEY, "user", "hello")
    execution.bind_session_execution(KEY, bound)
    return execution.read_session_execution(KEY, required=True)


def _line(path) -> dict:
    return json.loads(path.read_bytes().split(b"\n", 1)[0])


def _rewrite_line(path, change) -> None:
    head, rows = path.read_bytes().split(b"\n", 1)
    line = json.loads(head)
    change(line)
    path.write_bytes(json.dumps(line).encode("utf-8") + b"\n" + rows)


@pytest.mark.parametrize("store", ["default", "work"])
def test_a_binding_the_line_holds_is_not_merged_again(merges, store):
    stored = _bound(_template(store=store))
    path = ConversationLog()._path(KEY)
    # The default store is the bind's empty-store case: its line names no store.
    assert ("memory_store" in _line(path)) == (store != "default")
    before = (path.read_bytes(), path.stat().st_ino)
    merges.clear()

    bind_unless_bound(KEY, stored, expected=stored, replace_existing=True)
    bind_unless_bound(KEY, stored)

    assert merges == []
    assert (path.read_bytes(), path.stat().st_ino) == before


def _reorder_carrier(line: dict) -> None:
    carrier = line[execution.EXECUTION_CONTEXT_KEY]
    line[execution.EXECUTION_CONTEXT_KEY] = dict(reversed(list(carrier.items())))


@pytest.mark.parametrize(
    "drift",
    [
        pytest.param(lambda line: line.pop("memory_mode"), id="mode-missing"),
        pytest.param(lambda line: line.update(memory_store="stale"), id="store-stale"),
        pytest.param(_reorder_carrier, id="carrier-reserialized"),
    ],
)
def test_a_line_that_differs_from_the_binding_is_merged(merges, drift):
    """Each difference the merge would write is written, to the line the bind writes."""
    stored = _bound(_template())
    path = ConversationLog()._path(KEY)
    written = _line(path)
    _rewrite_line(path, drift)
    merges.clear()

    bind_unless_bound(KEY, stored, expected=stored, replace_existing=True)

    assert len(merges) == 1
    line = _line(path)
    # A stale store name is replaced by the default store's "" (the bind's own rule).
    assert line.pop("memory_store", "") == ""
    assert line == written
    carrier = execution.EXECUTION_CONTEXT_KEY
    assert json.dumps(line[carrier]) == json.dumps(written[carrier])


def test_a_line_missing_any_field_the_bind_merges_is_merged(merges):
    """The fields are the ones the bind hands its merge, so one the bind adds is covered."""
    stored = _bound(_template(store="work"))
    path = ConversationLog()._path(KEY)
    merges.clear()
    execution.bind_session_execution(KEY, stored, expected=stored, replace_existing=True)
    (fields,) = merges
    # The carrier is what the checks read: a line without one takes the bind's
    # first-binding branch, which runs the bind (the last test here).
    others = [name for name in fields if name != execution.EXECUTION_CONTEXT_KEY]
    assert "memory_store" in others and "memory_mode" in others

    for name in others:
        _rewrite_line(path, lambda line: line.pop(name))
        merges.clear()

        bind_unless_bound(KEY, stored, expected=stored, replace_existing=True)

        assert len(merges) == 1, f"a line without {name} was not merged"
        assert json.dumps(_line(path)[name]) == json.dumps(fields[name])


def test_the_ownership_check_still_refuses(merges):
    stored = _bound(_template("kirocrew"))
    merges.clear()

    with pytest.raises(UnknownMemoryStore, match="session already belongs to another execution"):
        bind_unless_bound(KEY, _template("other"))
    assert merges == []
    assert execution.read_session_execution(KEY) == stored


def test_a_session_that_changed_during_admission_still_refuses(merges):
    stored = _bound(_template())
    merges.clear()

    with pytest.raises(UnknownMemoryStore, match="session changed during admission"):
        bind_unless_bound(KEY, stored, expected=_template("other"), replace_existing=True)
    assert merges == []


def test_a_binding_committed_before_the_lock_is_granted_refuses(monkeypatch):
    """Line 0 is read under the merge's lock, so a writer that held it commits first."""
    stored = _bound(_template())
    other = _template("other")
    real_locked = ConversationLog._locked
    real_read = execution.read_session_execution
    reads: list[str] = []
    pinned: list[list[str]] = []

    def read(session_key, **kwargs):
        if session_key == KEY:
            reads.append(session_key)
        return real_read(session_key, **kwargs)

    @contextlib.contextmanager
    def granted_after_a_pin(self, key):
        # This chat's first lock is the skip's: another writer holds it and commits.
        # Any other chat's lock is the real one, unchanged.
        if key == KEY and not pinned:
            pinned.append(list(reads))
            execution.bind_session_execution(key, other, expected=stored, replace_existing=True)
        with real_locked(self, key):
            yield

    monkeypatch.setattr(execution, "read_session_execution", read)
    monkeypatch.setattr(ConversationLog, "_locked", granted_after_a_pin)

    with pytest.raises(UnknownMemoryStore, match="session changed during admission"):
        bind_unless_bound(KEY, stored, expected=stored, replace_existing=True)
    # The pin landed after the bind's own read passed its checks, at the skip's lock.
    assert pinned == [[KEY]]
    assert execution.read_session_execution(KEY) == other


def test_a_refusal_the_bind_raises_still_refuses_a_no_op_turn(monkeypatch, merges):
    """A check the bind makes before its persistent branch refuses a skipping call too."""
    stored = _bound(_template())
    real_read = execution.read_session_execution

    def refusing_read(session_key, **kwargs):
        current = real_read(session_key, **kwargs)
        if session_key == KEY:
            raise execution._unavailable("refused by the bind's own check")
        return current

    monkeypatch.setattr(execution, "read_session_execution", refusing_read)
    merges.clear()

    with pytest.raises(UnknownMemoryStore, match="refused by the bind's own check"):
        bind_unless_bound(KEY, stored, expected=stored, replace_existing=True)
    assert merges == []


def test_the_skip_answers_with_the_binds_own_predicate(monkeypatch, merges):
    """A line whose carrier the bind's predicate refuses is not skipped: the call refuses."""
    stored = _bound(_template())
    path = ConversationLog()._path(KEY)
    line = _line(path)
    before = path.read_bytes()
    real_still = execution._carrier_still

    def refusing_this_line(meta, expected):
        # Only this chat's line is refused; any other line gets the real answer.
        if dict(meta) == line:
            return False
        return real_still(meta, expected)

    monkeypatch.setattr(execution, "_carrier_still", refusing_this_line)
    merges.clear()

    with pytest.raises(UnknownMemoryStore, match="session changed during admission"):
        bind_unless_bound(KEY, stored, expected=stored, replace_existing=True)
    # The merge ran its compare-and-set, which the same predicate refused.
    assert len(merges) == 1
    assert path.read_bytes() == before


def test_a_first_binding_and_a_restricted_mode_take_the_binds_own_branches(merges):
    ConversationLog().append(KEY, "user", "hello")
    first = _template()

    # A line with no carrier yet takes the first-binding branch, which merges it.
    bind_unless_bound(KEY, first, expected=None)
    stored = execution.read_session_execution(KEY, required=True)
    assert stored == first
    assert len(merges) == 1
    path = ConversationLog()._path(KEY)
    assert _line(path)[execution.EXECUTION_CONTEXT_KEY] == first.to_record()

    # A restricted mode takes the restricted branch: it tightens the line's mode.
    restricted = stored.with_mode("incognito")
    bind_unless_bound(KEY, restricted, expected=stored, replace_existing=True)
    assert _line(path)["memory_mode"] == "incognito"
    # The line now holds the restricted binding, and the restricted branch still
    # publishes the live carrier, which no line records.
    bind_unless_bound(KEY, restricted, expected=restricted, replace_existing=True)
    assert execution.read_session_execution(KEY, required=True) == restricted
