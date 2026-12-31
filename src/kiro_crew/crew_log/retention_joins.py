"""Which ``superseded`` unit another slot's ledger read still folds, for retention to keep.

A ``superseded`` close proves the unit's OWN slot moved past it: that slot's newer unit
carries every fold the slot reads over it (``store_retention._TERMINAL_CLOSE_REASONS``).
The work ledger is also read from ANOTHER slot. A caller whose turns run in slot T under a
session key whose ledger spelling is S reads under S, and that read folds the units headed
S first, then T's own (``session_ledger.crew_log_units``), applying T's carries and,
inside the leading run of S's units, S's own (``projection_slot_memo._leading_run``). A T
whose S is another conversation (a workflow's fallback tab and its chat) holds no carry
(``emit_session._joins_another_conversation``); a T named from S, a raw caller key, carries
over S's units. Until T holds a ledger carry of its own, its read takes S's records from
S's units themselves, so the sweep keeps one that holds a record while T reads it. From T's
first ledger carry on, the read replaces at that carry everything S's units folded before
it (they always fold first), so nothing in them reaches it.

:class:`LedgerJoins` is built once per sweep, on its first ``superseded`` candidate, and
reads the crew log tree alone, like the rest of the sweep. The slots that join S are the
ones whose units' openings state a session key with S as its ``ledger_key`` (line 2 of each
unit, and the newest ``session/opened`` of a unit whose line 2 states none, which is an older
build's unit resumed by this one: read from the tail window, and searched across the unit's
segments when the window holds none, only once a candidate's answer depends on it), and the
slots the gateway names
from a header S that is a raw caller key (``session_ledger._slots_named_for``). The slot's
``aliases`` control file is outside the tree and is not read: a ledger caller's spelling is
the ``ledger_key`` of the session key its request names, the one its unit's opening states.

A candidate is KEPT when its slot has such a joiner, it holds a ``ledger/recorded`` entry,
and some joiner holds no ledger ``session/carried`` for its own slot on disk. So is any
unit, a chain root or a link between a kept unit and its carrier, whose removal orders the
slot's remaining units differently by the readers' own rule
(:meth:`LedgerJoins._reorders_the_slot`): roots are ordered by the header clock, and a
backward step can sort the carrier before the kept unit. A unit with no
ledger record changes no ledger read, so it is collected whoever joins it, and so is a unit
the slot index does not list, since no spelling's listing names it. The listing is strict:
it leaves out only a unit whose header read and does not prove, or a link at its name,
and a unit whose header or directory did not read refuses it, since that unit may be any
slot's joiner. Anything else that cannot be read keeps the unit too, an opening (line 2)
or a unit directory lookup among them.
A slot that starts joining S after the sweep collected one of S's units reads its records
from S's own carry inside S's units, which its ledger read applies, and so does its first
ledger carry when it carries (``projection_readers.fold_joined_checkpoint``).
"""

from __future__ import annotations

import logging
import stat
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.crew_log import store
from kiro_crew.crew_log.errors import CrewLogError
from kiro_crew.crew_log.schema import KIND_SESSION, MAX_ENTRY_BYTES, Entry
from kiro_crew.jsonl_util import UnreadableRecord, strict_raw_records

if TYPE_CHECKING:
    from kiro_crew.crew_log.session_tree import OpenedRecord

_OPENED = frozenset({"session/opened"})
#: Byte markers a raw record must contain before it is parsed, so the scans below skip
#: every message body without a JSON parse, the way ``find_spawned_entries`` does.
_RECORD_NEEDLE = b'"ledger/recorded"'
_CARRY_NEEDLE = b'"session/carried"'
_OPENED_NEEDLE = b'"session/opened"'


class LedgerJoins:
    """The ledger joins one retention pass reads, listed on first use and then reused."""

    def __init__(self) -> None:
        self._units: "dict[str, tuple[str, ...]] | None" = None
        self._slot_of: dict[str, str] = {}
        self._joiners: dict[str, set[str]] = {}
        self._carried: dict[str, bool] = {}
        #: Units whose line 2 states no key and whose tail window holds no opening: their
        #: newest opening is searched for across their segments, once, the first time a
        #: candidate's answer could depend on it (:meth:`_read_unsettled`).
        self._unsettled: list[str] = []
        #: ``(slot, unit)`` -> the unit's succession read
        #: (``projection_readers.succession_records``), made once per pass.
        self._successions: "dict[tuple[str, str], tuple[list[OpenedRecord], bool]]" = {}

    def keeps(self, unit_id: str, directory: Path) -> bool:
        """Whether the ``superseded`` unit *unit_id* in *directory* must stay this pass.

        ``True`` when another slot's ledger read still folds a record of it (module
        docstring), and whenever any of that cannot be read.
        """
        try:
            reading = self._reading(unit_id, directory)
            if not reading:
                slot = self._slot(unit_id)
                if slot and self._reorders_the_slot(slot, unit_id):
                    reading = [slot]
        except (CrewLogError, OSError, ValueError):
            # Rendered to text: a kept traceback would keep every frame of the pass.
            store.log_exception_text(
                store.logger,
                logging.DEBUG,
                "crew log retention: kept %s, its ledger joins could not be read",
                unit_id,
            )
            return True
        if reading:
            store.logger.debug(
                "crew log retention: kept %s, slot %s's ledger read still folds it",
                unit_id,
                reading[0],
            )
        return bool(reading)

    def _reading(self, unit_id: str, directory: Path) -> "list[str]":
        """The slots whose ledger read still folds *unit_id*'s own records, if any."""
        slot = self._slot(unit_id)
        if not slot:
            # No slot index entry, so no spelling's listing names it and no ledger
            # read, joined or not, folds it.
            return []
        if not self._joiners.get(slot) and not self._unsettled:
            return []
        if _holds(directory, _RECORD_NEEDLE, _is_ledger_record) is None:
            return []
        reading = self._without_a_carry(slot)
        if not reading and self._unsettled:
            # Only now can a unit whose opening was not in its tail window decide this.
            self._read_unsettled()
            reading = self._without_a_carry(slot)
        return reading

    def _without_a_carry(self, slot: str) -> "list[str]":
        """The slots joining *slot* that hold no ledger carry of their own."""
        joiners = self._joiners.get(slot, set())
        return sorted(joiner for joiner in joiners if not self._holds_ledger_carry(joiner))

    def _read_unsettled(self) -> None:
        """Join the slots of the units whose newest opening lies past their tail window.

        Each such unit is read whole, segment by segment, newest first, until an opening
        is found (:func:`_newest_stated_keys`). Taken off the list as it is read, so a
        read that raises keeps this candidate and the next one asks the rest again.
        """
        from kiro_crew.session_ledger import ledger_key

        while self._unsettled:
            unit = self._unsettled[0]
            slot = self._slot_of.get(unit, "")
            for key in _newest_stated_keys(unit):
                spelling = ledger_key(key)
                if spelling and spelling != slot:
                    self._joiners.setdefault(spelling, set()).add(slot)
            self._unsettled.pop(0)

    def _reorders_the_slot(self, slot: str, unit_id: str) -> bool:
        """Whether the units of *slot* that stay are ordered differently without *unit_id*.

        Across chains too: a root removed makes the unit after it a root, and roots are
        ordered by the header clock, so after a backward step that unit can sort before
        another chain's root that carried it. Both orders are the readers' own rule
        (``projection_readers.order_in_succession``), over the units still on disk. Each
        unit's header and opening are read once per pass; a read that did not succeed
        keeps the unit.
        """
        from kiro_crew.crew_log.projection_readers import (
            order_in_succession,
            succession_records,
        )

        listed = (self._units or {}).get(slot, ())
        units = tuple(unit for unit in listed if unit == unit_id or _on_disk(unit) is not None)
        remaining = tuple(unit for unit in units if unit != unit_id)
        if len(remaining) < 2:
            return False
        for unit in units:
            if (slot, unit) not in self._successions:
                self._successions[(slot, unit)] = succession_records(slot, (unit,))
        reads = [self._successions[(slot, unit)] for unit in units]
        if not all(settled for _records, settled in reads):
            return True
        records = [record for unit_records, _settled in reads for record in unit_records]
        with_it = tuple(unit for unit in order_in_succession(units, records) if unit != unit_id)
        return with_it != order_in_succession(remaining, records)

    def _slot(self, unit_id: str) -> str:
        """*unit_id*'s slot, listing the slots and their joiners on the first call."""
        if self._units is None:
            from kiro_crew.session_ledger import _slots_named_for, ledger_key

            # Strict: a unit whose header did not READ may be any slot's joiner, so the
            # listing refuses and the candidate is kept. Only a header that read and
            # does not prove, or a link, is left out: no spelling's listing names it.
            units = store.session_units_by_slot(strict=True, omit_disproved=True)
            joiners: dict[str, set[str]] = {}
            for slot, unit_ids in units.items():
                for unit in unit_ids:
                    self._slot_of[unit] = slot
                    keys, settled = _stated_keys(unit)
                    if not settled:
                        self._unsettled.append(unit)
                    for key in keys:
                        spelling = ledger_key(key)
                        if spelling and spelling != slot:
                            joiners.setdefault(spelling, set()).add(slot)
                if ":" in slot:
                    for named in _slots_named_for(slot):
                        if named != slot and named in units:
                            joiners.setdefault(slot, set()).add(named)
            self._joiners = joiners
            self._units = units
        return self._slot_of.get(unit_id, "")

    def _holds_ledger_carry(self, slot: str) -> bool:
        """Whether a unit of *slot* on disk holds a ledger carry its own read applies."""
        known = self._carried.get(slot)
        if known is not None:
            return known
        from kiro_crew.crew_log.projection_kernel import carried_state
        from kiro_crew.session_ledger import _FOLD_NAME

        def _own_carry(entry: Entry) -> bool:
            return carried_state(entry, _FOLD_NAME, slot) is not None

        found = False
        for unit in reversed((self._units or {}).get(slot, ())):
            directory = store.unit_dir_for(KIND_SESSION, unit)
            if directory is None:
                continue
            try:
                found = _holds(directory, _CARRY_NEEDLE, _own_carry) is not None
            except FileNotFoundError:
                # Collected earlier in this pass, so it holds nothing.
                continue
            if found:
                break
        self._carried[slot] = found
        return found


def _on_disk(unit_id: str) -> "Path | None":
    """*unit_id*'s directory, None only when it does not exist; a failed lookup raises."""
    named = store._checked_crew_log_root(KIND_SESSION) / store._store_name(unit_id)
    if store.is_link(named):
        raise OSError(f"{named} is a link")
    try:
        mode = named.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(mode):
        raise OSError(f"{named} is not a directory")
    return named


def _stated_keys(unit_id: str) -> "tuple[tuple[str, ...], bool]":
    """The session keys *unit_id*'s openings state its turns run under, and whether that
    is settled.

    Line 2, the opening that created the unit, is this build's record of it. A unit whose
    line 2 states none is an older build's, or a keyless opener's, so its NEWEST opening is
    read too: a resume by this build states the key there. The newest segment's tail window
    answers the usual case. When it holds no opening, the unit grew past that window since
    its last opening, and the answer is NOT settled: :func:`_newest_stated_keys` searches the
    segments, which :class:`LedgerJoins` asks only once a candidate's answer depends on it.
    A line 2 that has not landed yet names no key: that unit's slot carries over S's own
    carry when it does. A line 2 that cannot be read raises, so the candidate is kept.
    """
    landed, data = store._read_opening(KIND_SESSION, unit_id, strict=True)
    if not landed:
        return (), True
    key = data.get("session_key") if isinstance(data, dict) else None
    if isinstance(key, str) and key:
        return (key,), True
    directory = _on_disk(unit_id)
    if directory is None:
        return (), True
    try:
        segments = [
            (first, child)
            for child in directory.iterdir()
            if (first := store._segment_first_seq(child)) is not None
        ]
        if not segments:
            return (), True
        tail = store._scan_tail(max(segments, key=lambda pair: pair[0])[1])
    except FileNotFoundError:
        # Removed since the slots were listed, by this pass or another remover.
        return (), True
    opened = None if tail.empty else store._last_entry_of_types(tail, _OPENED)
    if opened is None:
        return (), False
    return _session_key_of(opened), True


def _newest_stated_keys(unit_id: str) -> "tuple[str, ...]":
    """The session key *unit_id*'s newest opening states, searched across its segments.

    Every segment, newest first, a raw record without the type's bytes skipped unparsed
    (:func:`_holds`). Raises what the reads raise, so the caller keeps its candidate.
    """
    directory = _on_disk(unit_id)
    if directory is None:
        return ()
    try:
        opened = _holds(directory, _OPENED_NEEDLE, _is_opening, newest=True)
    except FileNotFoundError:
        # Removed since the slots were listed, by this pass or another remover.
        return ()
    return _session_key_of(opened) if opened is not None else ()


def _session_key_of(opened: Entry) -> "tuple[str, ...]":
    data = opened.data
    key = data.get("session_key") if isinstance(data, dict) else None
    return (key,) if isinstance(key, str) and key else ()


def _is_ledger_record(entry: Entry) -> bool:
    from kiro_crew.session_ledger_layout import LEDGER_ENTRY_TYPE

    return entry.type == LEDGER_ENTRY_TYPE


def _is_opening(entry: Entry) -> bool:
    return entry.type in _OPENED


def _holds(
    directory: Path, needle: bytes, wanted: "Callable[[Entry], bool]", *, newest: bool = False
) -> "Entry | None":
    """An entry of the unit in *directory* that *wanted* accepts, or ``None`` for none.

    The whole log, every segment, because these entries can sit anywhere in it. A raw
    record without *needle* is skipped unparsed. The first match answers, or with
    *newest* the newest one: the segments are then read newest first, and the first
    segment holding a match answers with its last. Raises what the reads raise, as
    ``OSError`` or ``ValueError``, so a caller tells "holds none" from "was not read".
    """
    segments = sorted(
        (
            (first, child)
            for child in directory.iterdir()
            if (first := store._segment_first_seq(child)) is not None
        ),
        key=lambda pair: pair[0],
        reverse=newest,
    )
    for _first, child in segments:
        if child.stat().st_size == 0:
            continue
        found: "Entry | None" = None
        with open(child, "rb") as handle:
            try:
                for raw in strict_raw_records(handle, child, cap=MAX_ENTRY_BYTES):
                    if needle not in raw:
                        continue
                    parsed = store._parses_to_object(raw.strip())
                    entry = Entry.from_dict(parsed) if parsed is not None else None
                    if entry is not None and wanted(entry):
                        if not newest:
                            return entry
                        found = entry
            except UnreadableRecord as exc:
                raise ValueError(
                    f"crew log segment {child.name} holds an unreadable record"
                ) from exc
        if found is not None:
            return found
    return None
