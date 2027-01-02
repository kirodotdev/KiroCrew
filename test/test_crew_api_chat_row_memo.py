"""The rows the chat list events compare are built again only for a chat that changed
(``crew_api_chat_row_memo``).

What is pinned: a list taken through the memo holds the rows, and their order, that a build
from nothing gives, whatever changed since the last list; an unchanged chat costs no build
and comes back as the same object; and the rule and the builder read no field the memo does
not watch.
"""

from __future__ import annotations

import random
from types import SimpleNamespace
from typing import Any

import pytest
from test_crew_api_chats import _row, _slot

from kiro_crew import redaction_seams
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_row_memo as memo_mod
from kiro_crew.dashboard import crew_api_chat_rows as rows_mod
from kiro_crew.dashboard.crew_api_chat_row_memo import RowMemo, Scope
from kiro_crew.dashboard.crew_api_chats import owner_test
from kiro_crew.dashboard.nest_parent import NEST_VIA
from kiro_crew.shared_crew.contracts import (
    AttributionAvailability,
    Principal,
    PrincipalKind,
    SessionAttribution,
)
from kiro_crew.testing.synthetic_credentials import github_classic

TOKEN = github_classic()
ME = Principal(id="p_" + "a" * 32, kind=PrincipalKind.HUMAN)
TEAMMATE = Principal(id="p_" + "b" * 32, kind=PrincipalKind.HUMAN)
SCOPE = Scope(
    id_key=rows_mod.id_key(b"s" * 32),
    models=frozenset({"kirocrew", "Ada"}),
    owner_ids=frozenset({ME.id}),
    shared=False,
    instance="crew-1",
)


def _from_nothing(
    rows: list[dict[str, Any]], slots: dict[str, Any], scope: Scope
) -> dict[str, dict[str, Any]]:
    built = rows_mod.build(
        rows,
        slots,
        id_key_bytes=scope.id_key,
        instance=scope.instance,
        titles=True,
        models=scope.models,
        is_owner=owner_test(scope.owner_ids),
        shared=scope.shared,
    )
    return {row["id"]: list_events._kept(row) for row in built}


def _recorded(creator: Principal) -> SessionAttribution:
    return SessionAttribution(creator=creator, availability=AttributionAvailability.RECORDED)


#: For each field the rule or the builder reads, values that send it down each of its ways.
_ROW_VALUES: dict[str, tuple[Any, ...]] = {
    "history_key": ("", None),
    "memory_mode": ("persistent", "incognito", "temporary", None),
    "app": ("", None, "local-grant:lg_1"),
    "slack_origin_channel": ("", "C1", None),
    "slack_origin_thread_ts": ("", "1700000000.000100"),
    "agent": ("kirocrew", "Ada", "gone", None, 7),
    "title": (
        "Plan",
        "",
        "   ",
        "New Session",
        None,
        "x" * 300,
        f"send {TOKEN} to the build",
        "see https://example.com/?token=abcdef0123456789abcdef0123456789",
    ),
    "created": ("2026-12-01T10:00:00", "2026-12-01T09:00:00+00:00", "", "soon", None, "9" * 80),
    "last_turn_ts": ("2026-12-02T10:00:00+00:00", "2026-12-02T10:00:01+00:00", None),
    "last_activity_ts": ("2026-12-02T10:00:05+00:00", "", None),
    "last_conv_role": ("user", "assistant", "tool", "", None),
    "crew_mode_root": (True, False, None, 1),
    "pending_approval": (True, False, None, 1),
    "needs_input": (True, False, "yes"),
    "has_options": (True, False, 1),
    "running": (True, False, 1),
}
_SLOT_VALUES: dict[str, tuple[Any, ...]] = {
    "_pending_memory_mode": (None, "persistent", "incognito"),
    "linked_session_key": ("", "dashboard:other", "slack:1700000000.000100", None),
    "_attribution": (None, _recorded(ME), _recorded(TEAMMATE), SessionAttribution.legacy()),
    "_disk_meta_created_at": ("", "2026-11-01T10:00:00+00:00", None, 5),
    "_dashboard_card_exempt": (False, True, None, 1),
    "channel_origin": (False, True, None, 1),
}


def _parent(rng: random.Random, keys: list[str]) -> Any:
    key = rng.choice(keys)
    return rng.choice(
        (
            None,
            {"key": key},
            {"key": key, "title": "named"},
            {"key": key, "ancestor": True},
            {"key": key, "ancestor": False},
            {"key": key, "via": NEST_VIA},
            {"key": None},
            {"key": 3},
            "not a mapping",
        )
    )


def _usual(rng: random.Random, value: tuple[Any, ...]) -> Any:
    """Mostly the first value, which leaves a chat listed and plain."""
    return value[0] if rng.random() < 0.9 else rng.choice(value)


class _Chats:
    """A gateway's chats, changed a few at a time between two lists."""

    def __init__(self, rng: random.Random, count: int) -> None:
        self.rng = rng
        self.keys = [f"chat-{n}" for n in range(count)]
        self.keys += ["workflow-1", "slack_1700000000.000100", "1700000000.000200"]
        self.rows = {key: self._new_row(key, n) for n, key in enumerate(self.keys)}
        self.slots: dict[str, Any] = {key: self._new_slot() for key in self.keys}

    def _new_row(self, key: str, minute: int) -> dict[str, Any]:
        row = _row(key, minute % 60)
        row["created"] = f"2026-12-{1 + self.rng.randrange(28):02d}T10:{minute % 60:02d}:00+00:00"
        row["parent"] = _parent(self.rng, self.keys)
        return row

    def _new_slot(self) -> SimpleNamespace:
        return _slot(**{name: _usual(self.rng, v) for name, v in _SLOT_VALUES.items()})

    def change(self) -> None:
        rng = self.rng
        for _ in range(rng.randrange(6)):
            key = rng.choice(self.keys)
            what = rng.randrange(6)
            if what == 0 and key in self.slots:
                del self.slots[key]
            elif what == 1:
                self.rows.pop(key, None)
            elif what == 2:
                self.rows[key] = self._new_row(key, rng.randrange(60))
                self.slots[key] = self._new_slot()
            elif what == 3 and key in self.slots:
                name = rng.choice(list(_SLOT_VALUES))
                setattr(self.slots[key], name, rng.choice(_SLOT_VALUES[name]))
            elif what == 4 and key in self.rows:
                self.rows[key]["parent"] = _parent(rng, self.keys)
            elif key in self.rows:
                name = rng.choice(list(_ROW_VALUES))
                self.rows[key][name] = rng.choice(_ROW_VALUES[name])

    def list(self) -> list[dict[str, Any]]:
        """The rows of one slots pass: new objects, in the order the sidebar has now."""
        rows = [dict(row) for row in self.rows.values()]
        self.rng.shuffle(rows)
        return rows


def _another_scope(rng: random.Random, scope: Scope) -> Scope:
    return rng.choice(
        (
            scope._replace(models=rng.choice((frozenset(), SCOPE.models, frozenset({"gone"})))),
            scope._replace(owner_ids=rng.choice((SCOPE.owner_ids, frozenset({TEAMMATE.id})))),
            scope._replace(shared=not scope.shared),
            scope._replace(id_key=rng.choice((SCOPE.id_key, rows_mod.id_key(b"t" * 32)))),
        )
    )


@pytest.mark.parametrize("seed", range(8))
def test_a_list_through_the_memo_is_the_list_built_from_nothing(seed) -> None:
    rng = random.Random(seed)
    chats, scope = _Chats(rng, 24), SCOPE
    memo = RowMemo(list_events._kept)
    reused = 0
    last: dict[str, dict[str, Any]] = {}
    for _ in range(60):
        chats.change()
        if rng.random() < 0.15:
            scope = _another_scope(rng, scope)
        if rng.random() < 0.15:
            redaction_seams.publish(off=rng.random() < 0.5)
        rows = chats.list()
        # A caller inside a seam the owner's setting covers reads titles as written.
        if rng.random() < 0.3:
            with redaction_seams.output_seam(redaction_seams.CHAT):
                built = memo.build(rows, chats.slots, scope)
                expected = _from_nothing(rows, chats.slots, scope)
        else:
            built = memo.build(rows, chats.slots, scope)
            expected = _from_nothing(rows, chats.slots, scope)
        assert built == expected
        assert list(built) == list(expected)
        reused += sum(1 for chat, row in built.items() if last.get(chat) is row)
        last = built
    assert reused > 50  # Rows were handed out again, so there was a memo to compare.


@pytest.fixture
def built_rows(monkeypatch) -> list[str]:
    """The history keys and titles the rule and the builder were run for."""
    seen: list[str] = []
    row_of, listed = rows_mod.row_of, rows_mod.listed

    def spy_row_of(row: Any, slot: Any, **fields: Any) -> dict[str, Any]:
        seen.append(f"row {row['key']}")
        return row_of(row, slot, **fields)

    def spy_listed(row: Any, slot: Any, is_owner: Any, **rules: Any) -> bool:
        seen.append(f"rule {row['key']}")
        return listed(row, slot, is_owner, **rules)

    monkeypatch.setattr(rows_mod, "row_of", spy_row_of)
    monkeypatch.setattr(rows_mod, "listed", spy_listed)
    return seen


def test_a_list_builds_only_the_chats_that_changed(built_rows) -> None:
    rows = [_row(f"c{n}", n % 60) for n in range(1000)]
    rows[7]["parent"] = {"key": "c6"}
    rows[8]["memory_mode"] = "incognito"
    slots = {row["key"]: _slot() for row in rows}
    memo = RowMemo(list_events._kept)

    first = memo.build(rows, slots, SCOPE)
    assert len(first) == 999
    assert len(built_rows) == 1000 + 999

    built_rows.clear()
    again = memo.build([dict(row) for row in rows], slots, SCOPE)
    assert built_rows == []
    assert all(again[chat] is row for chat, row in first.items())

    rows[3]["title"] = "Another plan"
    slots["c4"]._pending_memory_mode = "incognito"
    after = memo.build([dict(row) for row in rows], slots, SCOPE)
    assert built_rows == ["rule c3", "rule c4", "row c3"]
    assert len(after) == 998

    # A chat whose creator left the list points at no chat.
    built_rows.clear()
    del slots["c6"]
    memo.build([dict(row) for row in rows], slots, SCOPE)
    assert built_rows == ["row c7"]


def test_a_compare_builds_only_the_chats_that_changed(built_rows, monkeypatch) -> None:
    """The whole lists the gateway compares go through the memo of its book."""
    monkeypatch.setattr(list_events, "_context", lambda _owner: SCOPE)
    monkeypatch.setattr(list_events, "_load_book", lambda: None)
    monkeypatch.setattr(list_events, "_write_all", lambda _lines, _keys: None)
    monkeypatch.setattr(list_events, "_write", lambda _kind, _keys, **_data: None)
    monkeypatch.setattr(
        list_events, "_readers", lambda: list_events._Readers(keys=("o",), untitled=set())
    )
    rows = [_row("c1", 1), _row("c2", 2)]
    slots = {"c1": _slot(), "c2": _slot()}
    book = list_events._Book()
    list_events._compare(book, "", rows, slots)
    assert sorted(built_rows) == ["row c1", "row c2", "rule c1", "rule c2"]

    built_rows.clear()
    rows[1]["title"] = "Another plan"
    list_events._compare(book, "", [dict(row) for row in rows], slots)
    assert built_rows == ["rule c2", "row c2"]
    assert book.rows == _from_nothing(rows, slots, SCOPE)


class _ReadsOf(dict):
    """A sidebar row that says which fields were read."""

    def __init__(self, row: dict[str, Any], reads: set[str]) -> None:
        super().__init__(row)
        self._reads = reads

    def get(self, name: str, default: Any = None) -> Any:
        self._reads.add(name)
        return super().get(name, default)

    def __getitem__(self, name: str) -> Any:
        self._reads.add(name)
        return super().__getitem__(name)


class _SlotReads:
    """A slot that says which attributes were read."""

    def __init__(self, slot: Any, reads: set[str]) -> None:
        self.__dict__.update(slot=slot, reads=reads)

    def __getattr__(self, name: str) -> Any:
        self.__dict__["reads"].add(name)
        return getattr(self.__dict__["slot"], name)


def test_the_rule_and_the_builder_read_no_field_the_memo_does_not_watch() -> None:
    """A field read here and not named there would be missing from every row the memo
    makes: add it to ``ROW_FACTS`` or ``SLOT_FACTS`` with the change that reads it."""
    rng = random.Random(5)
    row_reads: set[str] = set()
    slot_reads: set[str] = set()
    for shared in (False, True):
        chats = _Chats(rng, 40)
        for _ in range(80):
            chats.change()
            rows_mod.build(
                [_ReadsOf(row, row_reads) for row in chats.list()],
                {key: _SlotReads(slot, slot_reads) for key, slot in chats.slots.items()},
                id_key_bytes=SCOPE.id_key,
                instance=SCOPE.instance,
                titles=True,
                models=SCOPE.models,
                is_owner=owner_test(SCOPE.owner_ids),
                shared=shared,
            )
    assert row_reads == {*memo_mod.ROW_FACTS, *memo_mod.ROW_FLAGS, "parent"}
    assert slot_reads == {*memo_mod.SLOT_FACTS, *memo_mod.SLOT_FLAGS}


def test_rows_built_while_the_redaction_setting_changed_are_built_again(monkeypatch) -> None:
    redaction_seams.publish(off=False)
    rows, slots = [_row("c1", 1), _row("c2", 2)], {"c1": _slot(), "c2": _slot()}
    memo = RowMemo(list_events._kept)
    row_of = rows_mod.row_of

    def flips(*args: Any, **fields: Any) -> dict[str, Any]:
        redaction_seams.publish(off=True)
        return row_of(*args, **fields)

    monkeypatch.setattr(rows_mod, "row_of", flips)
    first = memo.build(rows, slots, SCOPE)
    monkeypatch.setattr(rows_mod, "row_of", row_of)
    again = memo.build(rows, slots, SCOPE)
    assert again == first
    assert all(again[chat] is not row for chat, row in first.items())


def test_a_list_that_fails_leaves_no_row_behind_that_a_build_would_not_give(monkeypatch) -> None:
    rows, slots = [_row("c1", 1), _row("c2", 2)], {"c1": _slot(), "c2": _slot()}
    memo = RowMemo(list_events._kept)
    memo.build(rows, slots, SCOPE)
    rows[0]["parent"] = {"key": "c2"}
    rows[1]["title"] = "Another plan"
    row_of = rows_mod.row_of

    def fails_on_c2(row: Any, slot: Any, **fields: Any) -> dict[str, Any]:
        if row["key"] == "c2":
            raise RuntimeError("no row")
        return row_of(row, slot, **fields)

    monkeypatch.setattr(rows_mod, "row_of", fails_on_c2)
    with pytest.raises(RuntimeError, match="no row"):
        memo.build(rows, slots, SCOPE)
    monkeypatch.setattr(rows_mod, "row_of", row_of)
    assert memo.build(rows, slots, SCOPE) == _from_nothing(rows, slots, SCOPE)
