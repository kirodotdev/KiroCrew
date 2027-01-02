"""The chat rows the list events compare, built again only for a chat that changed.

The gateway compares its whole chat list with the last one it reported after every list it
sends (``crew_api_chat_list_events``), and almost every chat is as it was. :class:`RowMemo`
keeps the row of each chat with what the row was made from, and hands the same object out
while that is unchanged, so a list of a thousand chats in which one changed costs one row.

**Why a kept row is the row a new build gives.** A row is a function of

* the fields of the sidebar row in :data:`ROW_FACTS` and :data:`ROW_FLAGS` and the
  attributes of the live slot in :data:`SLOT_FACTS` and :data:`SLOT_FLAGS`. The rule
  (``crew_api_chat_rows.listed``) and the builder (``row_of``) are handed these values and
  nothing else of the row or the slot, so neither can use a field this memo does not watch;
* the id of its creator's chat, taken from the same list on every pass;
* what holds for the whole list: :class:`Scope` (who the owner is, whether Shared Crew runs,
  the owner's models, the key the ids are made under), the redaction rules and whether the
  credential pass stands down for this caller, and the local time zone, which a time without
  an offset is read in.

Every one of them is compared by value on every pass. Whether a chat is listed at all is
decided from the same values, so a chat whose readers change has one of them changed.

**Size.** One entry for each chat of the last list: a chat that left the list leaves with
it. An entry holds strings its slot holds too, and a row whose title is a digest.

**Callers.** One at a time, the chain that writes the events. The rows are shared with the
book and never changed in place. They go to no reader.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from types import SimpleNamespace
from typing import Any, Final, NamedTuple

#: The fields of a sidebar row the rule and the builder read.
ROW_FACTS: Final = (
    "key",
    "history_key",
    "memory_mode",
    "app",
    "slack_origin_channel",
    "slack_origin_thread_ts",
    "agent",
    "title",
    "created",
    "last_turn_ts",
    "last_activity_ts",
    "last_conv_role",
)
#: The fields they only ask whether they are ``True``.
ROW_FLAGS: Final = (
    "crew_mode_root",
    "pending_approval",
    "needs_input",
    "has_options",
    "running",
)
#: The attributes of a live slot they read, and those they only ask whether they are ``True``.
SLOT_FACTS: Final = (
    "_pending_memory_mode",
    "linked_session_key",
    "_attribution",
    "_disk_meta_created_at",
)
SLOT_FLAGS: Final = ("_dashboard_card_exempt", "channel_origin")

_ROW_NAMES: Final = ROW_FACTS + ROW_FLAGS
_SLOT_NAMES: Final = SLOT_FACTS + SLOT_FLAGS


class Scope(NamedTuple):
    """What ``crew_api_chat_rows.build`` takes for a whole list."""

    id_key: bytes
    models: frozenset[str]
    owner_ids: frozenset[str]
    shared: bool
    instance: str


class _Entry:
    """One chat of the last list. ``chat`` is ``None`` for a chat that is not listed."""

    __slots__ = ("row_facts", "slot_facts", "chat", "parent_id", "kept", "place")

    def __init__(self, row_facts: tuple[Any, ...], slot_facts: tuple[Any, ...]) -> None:
        self.row_facts = row_facts
        self.slot_facts = slot_facts
        self.chat: str | None = None
        self.parent_id: str | None = None
        self.kept: dict[str, Any] | None = None
        self.place: tuple[int, str] = (0, "")


def _text_rules() -> tuple[object, ...]:
    """What a redacted title depends on besides its text."""
    from kiro_crew.search_shown_text import redaction_epoch
    from kiro_crew.security.redaction_switch import credential_pass_bypassed

    return (*redaction_epoch(), credential_pass_bypassed())


class RowMemo:
    """The last list's rows. See the module docstring for the rules."""

    def __init__(self, keep: Callable[[Mapping[str, Any]], dict[str, Any]]) -> None:
        """*keep* makes what is kept of a built row."""
        self._keep = keep
        self._whole: tuple[object, ...] | None = None
        self._entries: dict[str, _Entry] = {}

    def build(
        self, rows: Iterable[Mapping[str, Any]], slots: Mapping[str, Any], scope: Scope
    ) -> dict[str, dict[str, Any]]:
        """The kept row of each listed chat by id, in the order of ``crew_api_chat_rows.build``.

        *rows* are sidebar rows of the live *slots*. Blocks no more than its rows' CPU.
        """
        from kiro_crew.dashboard import crew_api_chat_rows as chat_rows
        from kiro_crew.dashboard.crew_api_chats import owner_test

        rules = _text_rules()
        whole = (scope, rules, time.tzname, time.timezone, time.altzone)
        last = self._entries if whole == self._whole else {}
        entries: dict[str, _Entry] = {}
        creators: dict[str, str | None] = {}
        is_owner = owner_test(scope.owner_ids)
        for row in rows:
            key = row.get("key")
            if not isinstance(key, str) or (slot := slots.get(key)) is None:
                continue
            row_facts = (*map(row.get, ROW_FACTS), *[row.get(name) is True for name in ROW_FLAGS])
            slot_facts = (
                *[getattr(slot, name, None) for name in SLOT_FACTS],
                *[getattr(slot, name, None) is True for name in SLOT_FLAGS],
            )
            entry = last.get(key)
            if entry is None or entry.row_facts != row_facts or entry.slot_facts != slot_facts:
                entry = _Entry(row_facts, slot_facts)
                seen: dict[str, Any] = dict(zip(_ROW_NAMES, row_facts))
                if chat_rows.listed(
                    seen,
                    SimpleNamespace(**dict(zip(_SLOT_NAMES, slot_facts))),
                    is_owner,
                    shared=scope.shared,
                ):
                    entry.chat = chat_rows.chat_id(scope.id_key, seen["history_key"])
            entries[key] = entry
            creators[key] = chat_rows.creator_key(row)
        listed: list[_Entry] = []
        for key, entry in entries.items():
            if entry.chat is None:
                continue
            listed.append(entry)
            creator = entries.get(creators[key] or "")
            parent_id = creator.chat if creator is not None else None
            if entry.kept is None or entry.parent_id != parent_id:
                built = chat_rows.row_of(
                    dict(zip(_ROW_NAMES, entry.row_facts)),
                    SimpleNamespace(**dict(zip(_SLOT_NAMES, entry.slot_facts))),
                    chat=entry.chat,
                    parent_id=parent_id,
                    instance=scope.instance,
                    titles=True,
                    models=scope.models,
                )
                kept, place = self._keep(built), chat_rows.sort_key(built)
                entry.kept, entry.place, entry.parent_id = kept, place, parent_id
        # Rules that changed while the rows were built describe none of them.
        self._whole = whole if _text_rules() == rules else None
        self._entries = entries
        listed.sort(key=lambda entry: entry.place)
        return {entry.chat: entry.kept for entry in listed if entry.chat and entry.kept}
