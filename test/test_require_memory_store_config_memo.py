"""``require_memory_store`` checks a named store against the config memo.

With no ``config`` argument the check reads the whole-tree entry the context builders
share, so repeated checks of one unchanged config rebuild it once. Every refusal it
makes keeps its type and message, cold and with that entry warm. Rebuilds are counted
on ``KiroCrewConfig._load_resolved``; replacing ``KiroCrewConfig.load`` itself would
switch the memo off by design.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home

from kiro_crew import memory_stores
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.config import load_memo, paths
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.memory_stores import MEMORY_DB_FILE, UnknownMemoryStore, require_memory_store


@pytest.fixture
def data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    home = tmp_path / "data-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    load_memo.forget()
    forget_declared_stores(monkeypatch)
    yield home
    load_memo.forget()


@pytest.fixture
def rebuilds(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Full config rebuilds by the file that asked for the load; the real ``load`` stays bound."""
    seen: Counter[str] = Counter()
    real = KiroCrewConfig._load_resolved.__func__

    def counting(cls):
        frame = sys._getframe(1)
        while frame is not None and frame.f_code.co_name != "load":
            frame = frame.f_back
        asker = frame.f_back if frame is not None else None
        seen[Path(asker.f_code.co_filename).name if asker else "?"] += 1
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(counting))
    return seen


def _rewrite(home: Path, document: dict[str, Any]) -> None:
    """Replace the config as an editor does: stage a sibling, then rename it over."""
    staged = home / "config.json.tmp"
    staged.write_text(json.dumps(document), encoding="utf-8")
    replace_with_retry(staged, home / "config.json")


def _document(home: Path) -> dict[str, Any]:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def _declare(home: Path, *members: str) -> dict[str, Any]:
    write_member_home(home, *members)
    return _document(home)


def _settle() -> None:
    """Let the first load write its normalized config back; start from a cold memo."""
    KiroCrewConfig.load()
    KiroCrewConfig.load()
    load_memo.forget()


def _warm() -> None:
    load_memo.memoized("context.config", KiroCrewConfig.load, lambda c: c)


def _outcome(store: str, **kwargs: Any) -> tuple[str, str]:
    try:
        return ("ok", require_memory_store(store, **kwargs))
    except UnknownMemoryStore as exc:
        return (type(exc).__name__, str(exc))


# ── every refusal, pinned the same cold and with the memo warm ────────────────────


def _db(home: Path, name: str) -> Path:
    return home / "memory_stores" / name / MEMORY_DB_FILE


def _v1(home: Path, document: dict[str, Any], **record: Any) -> None:
    document["memory_stores"]["legacy"] = {"memory_version": 1, "owner_member": "", **record}
    (home / "memory_stores" / "legacy").mkdir(parents=True)


def _no_directory(home: Path, document: dict[str, Any]) -> None:
    _db(home, "member-alice").unlink()
    _db(home, "member-alice").parent.rmdir()


def _alice(document: dict[str, Any], **record: Any) -> None:
    document["memory_stores"]["member-alice"].update(record)


def _v1_member_database(home: Path, document: dict[str, Any]) -> None:
    _v1(home, document)
    _db(home, "legacy").write_bytes(_db(home, "member-alice").read_bytes())


_UNAVAILABLE = "Memory store {!r} is unavailable; Global was not used"
_UNREADABLE = "Member database is missing or unreadable; Global was not used"
_V1_OWNER = "A V1 store cannot carry a member identity"
_REFUSED = "UnknownMemoryStore"
#: name -> (edit of the config and the home, store asked for, keyword arguments, outcome)
_CASES: dict[str, tuple[Callable[..., Any], str, dict[str, Any], tuple[str, str]]] = {
    "unknown name": (
        lambda h, d: None,
        "member-nobody",
        {},
        (_REFUSED, _UNAVAILABLE.format("member-nobody")),
    ),
    "version is a string": (
        lambda h, d: _alice(d, memory_version="2"),
        "member-alice",
        {},
        (_REFUSED, _UNAVAILABLE.format("member-alice")),
    ),
    "directory missing": (
        _no_directory,
        "member-alice",
        {},
        (_REFUSED, "Memory store 'member-alice' is missing; Global was not used"),
    ),
    "directory missing and not required": (
        _no_directory,
        "member-alice",
        {"require_directory": False},
        ("ok", "member-alice"),
    ),
    "member declaration disagrees": (
        lambda h, d: d["agents"]["alice"].update(memory_store="member-bob"),
        "member-alice",
        {},
        (_REFUSED, "Member and store declarations disagree"),
    ),
    "owner is not a member": (
        lambda h, d: _alice(d, owner_member_id="ghost"),
        "member-alice",
        {},
        (
            _REFUSED,
            "Execution memory is unavailable: member identity is missing or ambiguous;"
            " Global was not used",
        ),
    ),
    "store shared by two members": (
        lambda h, d: d["agents"].update(
            carol={"memory_store": "member-alice", "member_id": "carol"}
        ),
        "member-alice",
        {},
        (_REFUSED, "A member store cannot be shared"),
    ),
    "database missing": (
        lambda h, d: _db(h, "member-alice").unlink(),
        "member-alice",
        {},
        (_REFUSED, _UNREADABLE),
    ),
    "database unreadable": (
        lambda h, d: _db(h, "member-alice").write_bytes(b"not a database" * 40),
        "member-alice",
        {},
        (_REFUSED, _UNREADABLE),
    ),
    "database identity mismatched": (
        lambda h, d: _db(h, "member-alice").write_bytes(_db(h, "member-bob").read_bytes()),
        "member-alice",
        {},
        (_REFUSED, "Member database identity does not match its declaration"),
    ),
    "v1 store with an owner": (
        lambda h, d: _v1(h, d, owner_member="alice"),
        "legacy",
        {},
        (_REFUSED, _V1_OWNER),
    ),
    "v1 store with an owner id": (
        lambda h, d: _v1(h, d, owner_member_id="alice"),
        "legacy",
        {},
        (_REFUSED, _V1_OWNER),
    ),
    "v1 store holding a member database": (
        _v1_member_database,
        "legacy",
        {},
        (_REFUSED, "memory store 'legacy' is a member database; V1 was not used"),
    ),
    "v1 database path is a directory": (
        lambda h, d: (_v1(h, d), _db(h, "legacy").mkdir()),
        "legacy",
        {},
        (_REFUSED, "memory store 'legacy' is unreadable"),
    ),
    "v1 store accepted": (_v1, "legacy", {}, ("ok", "legacy")),
    "v2 store accepted": (lambda h, d: None, "member-alice", {}, ("ok", "member-alice")),
    "default store accepted": (
        lambda h, d: None,
        memory_stores.DEFAULT_MEMORY_STORE,
        {},
        ("ok", memory_stores.DEFAULT_MEMORY_STORE),
    ),
}


@pytest.mark.parametrize("case", list(_CASES))
def test_a_refusal_is_the_same_cold_and_with_the_memo_warm(data_home, case):
    edit, store, kwargs, expected = _CASES[case]
    document = _declare(data_home, "alice", "bob")
    edit(data_home, document)
    _rewrite(data_home, document)
    _settle()
    cold = _outcome(store, **kwargs)
    _warm()
    warm = [_outcome(store, **kwargs) for _ in range(3)]
    assert cold == expected
    assert warm == [cold] * 3


@pytest.mark.parametrize("name", ["../escape", "a b", "member-.x", "x" * 300, ""])
def test_an_invalid_name_is_refused_before_any_config_read(data_home, rebuilds, name):
    _rewrite(data_home, _declare(data_home, "alice"))
    _settle()
    rebuilds.clear()
    for _ in range(2):
        kind, message = _outcome(name)
        assert kind == "UnknownMemoryStore"
        assert message.startswith("invalid memory store name")
    assert sum(rebuilds.values()) == 0


# ── a config edit reaches the next call ───────────────────────────────────────────


def test_an_added_store_is_accepted_by_the_next_call(data_home):
    _rewrite(data_home, _declare(data_home, "alice"))
    _settle()
    _warm()
    assert _outcome("member-bob")[1] == _UNAVAILABLE.format("member-bob")
    _rewrite(data_home, _declare(data_home, "alice", "bob"))
    assert _outcome("member-bob") == ("ok", "member-bob")


def test_a_removed_store_is_refused_by_the_next_call(data_home):
    _rewrite(data_home, _declare(data_home, "alice", "bob"))
    _settle()
    _warm()
    assert _outcome("member-bob") == ("ok", "member-bob")
    document = _document(data_home)
    del document["memory_stores"]["member-bob"]
    del document["agents"]["bob"]
    _rewrite(data_home, document)
    assert _outcome("member-bob")[1] == _UNAVAILABLE.format("member-bob")


def test_a_changed_owner_is_refused_by_the_next_call(data_home):
    _rewrite(data_home, _declare(data_home, "alice", "bob"))
    _settle()
    _warm()
    assert _outcome("member-alice") == ("ok", "member-alice")
    document = _document(data_home)
    document["memory_stores"]["member-alice"]["owner_member_id"] = "bob"
    _rewrite(data_home, document)
    assert _outcome("member-alice") == (
        "UnknownMemoryStore",
        "Member and store declarations disagree",
    )


def test_a_changed_member_binding_is_refused_by_the_next_call(data_home):
    _rewrite(data_home, _declare(data_home, "alice", "bob"))
    _settle()
    _warm()
    assert _outcome("member-alice") == ("ok", "member-alice")
    document = _document(data_home)
    document["agents"]["alice"]["memory_store"] = "member-bob"
    _rewrite(data_home, document)
    assert _outcome("member-alice") == (
        "UnknownMemoryStore",
        "Member and store declarations disagree",
    )
    document["agents"]["alice"]["memory_store"] = "member-alice"
    _rewrite(data_home, document)
    assert _outcome("member-alice") == ("ok", "member-alice")


# ── the loader is asked when it is not the real one, and a failed load is not kept ─


class _Fake:
    """A config with one declared member store, shaped as the check reads it."""

    def __init__(self, version: object) -> None:
        record = type("Record", (), {"memory_version": version, "owner_member": ""})()
        self.memory_stores = {"legacy": record}
        self.agents: dict[str, Any] = {}


def test_a_replaced_loader_is_asked_on_every_call(data_home, monkeypatch):
    (data_home / "memory_stores" / "legacy").mkdir(parents=True)
    asked: list[int] = []
    versions = iter([1, 3, 1])

    def fake_load(cls):
        asked.append(1)
        return _Fake(next(versions))

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(fake_load))
    assert _outcome("legacy") == ("ok", "legacy")
    assert _outcome("legacy") == ("UnknownMemoryStore", _UNAVAILABLE.format("legacy"))
    assert _outcome("legacy") == ("ok", "legacy")
    assert len(asked) == 3


def test_a_load_that_raises_propagates_and_is_asked_again(data_home, monkeypatch):
    _rewrite(data_home, _declare(data_home, "alice"))
    _settle()
    real = KiroCrewConfig._load_resolved.__func__
    failures = [True]

    def flaky(cls):
        if failures:
            failures.pop()
            raise RuntimeError("config could not be built")
        return real(cls)

    monkeypatch.setattr(KiroCrewConfig, "_load_resolved", classmethod(flaky))
    load_memo.forget()
    forget_declared_stores(monkeypatch)
    with pytest.raises(RuntimeError, match="config could not be built"):
        require_memory_store("member-alice")
    assert _outcome("member-alice") == ("ok", "member-alice")


def test_a_caller_supplied_config_is_used_as_given(data_home, rebuilds):
    _rewrite(data_home, _declare(data_home, "alice"))
    _settle()
    document = _document(data_home)
    document["memory_stores"]["member-alice"]["memory_version"] = 7
    _rewrite(data_home, document)
    stale = KiroCrewConfig.load()
    _rewrite(data_home, _declare(data_home, "alice"))
    _warm()
    rebuilds.clear()
    assert _outcome("member-alice", config=stale)[1] == _UNAVAILABLE.format("member-alice")
    assert sum(rebuilds.values()) == 0


# ── the saved work ────────────────────────────────────────────────────────────────


def test_repeated_checks_of_an_unchanged_config_rebuild_it_once(data_home, rebuilds):
    _rewrite(data_home, _declare(data_home, "alice"))
    _settle()
    rebuilds.clear()
    for _ in range(20):
        assert require_memory_store("member-alice") == "member-alice"
    assert rebuilds["memory_stores.py"] == 0
    assert sum(rebuilds.values()) == 1


def test_a_check_after_a_warm_context_read_rebuilds_nothing(data_home, rebuilds):
    _rewrite(data_home, _declare(data_home, "alice"))
    _settle()
    _warm()
    rebuilds.clear()
    for _ in range(5):
        assert require_memory_store("member-alice") == "member-alice"
    assert sum(rebuilds.values()) == 0
