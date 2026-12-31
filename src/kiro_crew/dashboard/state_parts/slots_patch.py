"""The per-slot patch frames: a slot's changed fields, its lineage, a sub-agent and a removal.

Each push sends one small frame for one slot to the clients that read patches, instead
of a whole slot-list pass, and stamps the crew a row belongs to.

Instance fields of ``DashboardState`` this module reads and writes:

Writes: ``_lineage_sent``.
Reads only: ``_dynamic_cards``, ``_slots``.

A function whose first parameter is ``self`` is a ``DashboardState`` method: the
class binds it under the same name (``state_parts/dashboard_state.py``), so it reads
and writes the state's own fields and calls its siblings through ``self``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew.dashboard import crew_api_chat_list_events
from kiro_crew.dashboard.ready_worker import unlisted as unlisted_ready_workers
from kiro_crew.dashboard.state_parts.slots_frame import (
    _attach_slot_parents,
    _published_queued_by_slot,
    _running_by_slot,
    _subagent_row_fields,
)
from kiro_crew.edition_locks import runtime_fabric_on

if TYPE_CHECKING:
    from kiro_crew.dashboard.state_parts.dashboard_state import DashboardState

logger = logging.getLogger("kiro_crew.dashboard.state")


#: Fields a ``push_slot_patch`` row may carry. Each reads the same in a one-row
#: patch as in the full frame because its projection is identical for every
#: audience; per-audience fields such as ``source_links`` require a full frame.
#: The sub-agent counts (``subagents_running`` / ``subagents_running_routed`` /
#: ``subagents_queued``)
#: are deliberately NOT here: they are derived from the sub-agent manager rather
#: than the slot row, so ``push_subagent_patch`` re-states them on lifecycle flushes.
_SLOT_PATCH_FIELDS = frozenset(
    {"pinned", "mutes_opened", "muted", "title", "folder_id", "work_aggregate"}
)


def push_slot_patch(self: DashboardState, key: str, fields: Iterable[str]) -> None:
    """Publish a metadata edit to one slot without re-sending the slot list.

    Sockets that declared the ``slot_patch`` capability receive
    ``{"type": "slot_patch", "data": {"slots": [{"key", <field>: ...}]}}``,
    a row carrying only the named fields, and merge it into their copy of
    the row. Every other consumer gets the full list through
    ``push_slots_update(legacy_only=True)``, so an old tab kept open across
    a gateway restart sees the same thing it always did.

    The values come from the slot's bare projection, which differs from every
    other audience's only in ``source_links``, so a patched field reads exactly
    as it would in the full frame (the title is redacted the same way). The bare
    projection decides no chip status, so a patch writes no public-status SEL
    row. Only fields in :data:`_SLOT_PATCH_FIELDS` are
    accepted because ``source_links`` and other per-audience fields require a
    full frame, and the sub-agent counts are derived off the slot row
    (``push_subagent_patch`` owns those). A slot that is gone or still under
    construction falls back to an ordinary full push.
    """
    field_names = tuple(fields)
    unsupported = sorted(set(field_names) - _SLOT_PATCH_FIELDS)
    if unsupported:
        raise ValueError(f"unsupported slot patch fields: {', '.join(unsupported)}")
    slot = self._slots.get(key)
    under_construction = getattr(self, "_slots_under_construction", None) or ()
    if slot is None or key in under_construction or key in unlisted_ready_workers(self):
        self.push_slots_update()
        return
    if "title" in field_names:
        # A rename can reach every socket as a patch, with no slots pass after it.
        crew_api_chat_list_events.observe_soon(self)
    row: dict[str, Any] | None = None
    if "title" in field_names:
        # A renamed title must also be the name a closed-creator label reads once this
        # slot closes, and that registry is otherwise fed only by full frames. Taken
        # from the same projection the patch sends, so it is redacted the same
        # way, and BEFORE the audience checks: a rename nobody is watching
        # still names the creator for whoever opens the sidebar after it closes.
        row = self.serialize_slot(slot)
        try:
            from kiro_crew.dashboard.session_memory import remember_slot_title

            resolve = getattr(self, "spend_slot_by_session", None)
            remember_slot_title(key, row.get("title"), resolve() if callable(resolve) else None)
        except Exception:
            # The rename itself must still publish; a closed-creator label then
            # keeps the last title a full frame recorded.
            logger.debug("could not remember the patched title of %s", key, exc_info=True)
    if runtime_fabric_on():  # a sliced pass in flight builds this row again
        from kiro_crew.fabric_slots_push import (  # noqa: PLC0415 -- on only
            note_restated,
        )

        note_restated(self, (key,))
        if "title" in field_names:
            from kiro_crew.dashboard.chat_list_edits_fabric import (  # noqa: PLC0415 -- on only
                tell_rows,
            )

            tell_rows(self, ({"key": key},))
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if not self._has_slot_patch_clients():
        return
    if row is None:
        row = self.serialize_slot(slot)
    patch: dict[str, Any] = {"key": key}
    for field in field_names:
        if field in row:
            patch[field] = row[field]
    self._send_slot_patch({"slots": [patch]})


def push_lineage_patch(self: DashboardState) -> None:
    """Push every live slot whose ``parent`` moved, as one ``slot_patch`` frame.

    The session tree's change event lands here (see ``CrewLogPublisher``), so the
    sidebar nests a worker the moment its crew log says who opened it -- and un-nests
    it the moment that creator closes or releases it -- without re-reading the slot
    list. Each row carries ``parent`` and ``lineage_pending`` and nothing else, the
    same two values a full frame computes for it through
    :func:`_attach_slot_parents`, so a patch and a full frame never disagree.

    Rows whose two values match what this method last sent are left out, which is
    what makes an idle tree -- or a burst that moved nothing visible -- cost no
    frame. The memory is pruned to the live keys on each pass.
    """
    rows = self._lineage_rows()
    if not rows:
        return
    _attach_slot_parents(rows, getattr(self, "spend_slot_by_session", None))
    sent = getattr(self, "_lineage_sent", None)
    if sent is None:
        sent = {}
        self._lineage_sent = sent
    live = {row["key"] for row in rows}
    for key in [k for k in sent if k not in live]:
        del sent[key]
    stamps, mate_stamps = _crew_stamps(self, rows)
    changed: list[dict[str, Any]] = []
    for row in rows:
        crew = stamps.get(row["key"], _NO_CREW)
        mate = mate_stamps.get(row["key"], _NO_MATE)
        value = _LineageSent(
            parent=row.get("parent"),
            lineage_pending=bool(row.get("lineage_pending")),
            crew_stamps=crew,
            mate_stamps=mate,
        )
        before = sent.get(row["key"])
        if before == value:
            continue
        sent[row["key"]] = value
        patch = {
            "key": row["key"],
            "parent": value.parent,
            "lineage_pending": value.lineage_pending,
        }
        # An adoption or a release can move a row into or out of a Crew Mode tree;
        # its two stamps ride along only when they moved.
        if crew != (before.crew_stamps if before is not None else _NO_CREW):
            patch["crew_root"], patch["crew_mode_root"] = crew
        # The same for a mate tree's two stamps (inert: no client reads them yet).
        if mate != (before.mate_stamps if before is not None else _NO_MATE):
            patch["mate_root"], patch["mate_dispatched_by"] = mate
        changed.append(patch)
    if not changed:
        return
    # A moved parent is a chat row's ``parent_id``; no slots pass may follow.
    crew_api_chat_list_events.observe_soon(self)
    if runtime_fabric_on():
        from kiro_crew.dashboard.chat_list_edits_fabric import (  # noqa: PLC0415 -- on only
            tell_rows,
        )

        tell_rows(self, changed)
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if self._has_slot_patch_clients():
        self._send_slot_patch({"slots": changed})


def push_subagent_patch(self: DashboardState) -> None:
    """Re-state every live slot's sub-agent counts in one ``slot_patch`` frame.

    The debounced lifecycle flush is the only caller; idle ticks do not call
    this method. Counts are derived exactly as in ``serialize_slots``: running
    agents by effective session and published queued depths by slot.

    Every flush sends all live rows, even when the counts have not moved.
    Idempotent re-statements correct intermediate per-client snapshots without
    assuming any earlier broadcast reached every tab. Legacy consumers receive
    the full list on every flush, so a dropped SSE list is retried on the next
    lifecycle event rather than remembered as delivered.
    """
    # circular import: chat_utils imports this module at load time.
    from kiro_crew.dashboard.chat_utils import effective_session_key

    subs = getattr(self, "subagents", None)
    under_construction = getattr(self, "_slots_under_construction", None) or ()
    queued_by_slot = _published_queued_by_slot(subs)
    running_by_slot = _running_by_slot(subs)
    ready = unlisted_ready_workers(self)
    rows: list[dict[str, Any]] = []
    for s in self._slots.values():
        if s.key in under_construction or s.key in ready:
            continue
        rows.append(
            {
                "key": s.key,
                **_subagent_row_fields(
                    s, subs, running_by_slot, queued_by_slot, effective_session_key(s)
                ),
            }
        )
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if self._has_slot_patch_clients():
        if runtime_fabric_on():  # a sliced pass in flight copies them onto its rows
            from kiro_crew.fabric_slots_push import (  # noqa: PLC0415 -- on only
                note_subagent_rows,
            )

            note_subagent_rows(self, rows)
        self._send_slot_patch({"slots": rows})


def push_slot_removed(self: DashboardState, key: str) -> None:
    """Publish that slot *key* left the registry without re-sending the list.

    Patch-capable sockets receive ``{"slots": [...], "removed": [key]}``.
    The ``slots`` rows re-state the ``parent`` of every row the removal MOVED,
    because a removed conductor changes its workers' ``parent`` in the full
    frame; carrying those rows keeps the sidebar's nesting identical to what a
    full list would have produced. Everyone else gets the full list, as with
    :meth:`push_slot_patch`.

    Two shapes qualify, and the second is why the test is not ``key is None``.
    A worker with no open ancestor loses its key outright. A worker that HAS one
    is re-parented onto it and carries ``ancestor``, so its key is a live string
    -- the lead's -- and a null test would leave the client holding the closed
    conductor's key, a row the same frame just removed. Every one of those
    workers would then render top-level with the orphan glyph until a full frame
    happened along, which is the behaviour this method exists to prevent.

    A key that is registered again (a same-name replacement landed while the
    close was tearing down) is not removed: the full push describes it. The
    closed slot's dashboard card is still evicted, so the replacement never
    presents a card generated for another transcript.
    """
    if key in self._slots:
        # The replacement's own card, if it has one, is its own; a card whose
        # owner is not the live slot's identity was generated for the closed
        # transcript and goes with it, so a replacement never presents its
        # predecessor's card while it has none of its own.
        if self._dynamic_cards is not None:
            entry = self._dynamic_cards.publisher.entries.get(key)
            live = getattr(self._slots[key], "_dashboard_card_identity", None)
            if entry is not None and entry.owner != live:
                self._dynamic_cards.publisher.forget(key)
            # A DERIVED card is retired on exactly the same rule and for exactly the
            # same reason: it was built for the closed transcript, so it goes with it
            # rather than being presented by the replacement as its own.
            held = self._dynamic_cards.derived.get(key)
            if held is not None and held["owner"] != live:
                self._dynamic_cards.forget_derived(key)
        self.push_slots_update()
        return
    if self._dynamic_cards is not None:
        self._dynamic_cards.publisher.forget(key)
        self._dynamic_cards.forget_derived(key)
        # The retirement STAMP goes with the slot too. It is kept so a write arriving after a
        # removal can still be ordered against it, and a slot that is definitively gone has
        # no later write to order -- so keeping it past this point retains one string per
        # slot the gateway ever hosted, for nothing. This is the only place that knows the
        # removal is definitive rather than a replacement.
        self._dynamic_cards.forget_retired(key)
    if self._has_legacy_slots_audience():
        self.push_slots_update(legacy_only=True)
    if self._has_slot_patch_clients():
        rows = self._lineage_rows()
        _attach_slot_parents(rows, getattr(self, "spend_slot_by_session", None))
        restated = [
            {"key": row["key"], "parent": row["parent"]}
            for row in rows
            if isinstance(row.get("parent"), dict)
            and (row["parent"].get("key") is None or row["parent"].get("ancestor") is True)
            and not row.get("lineage_pending")
        ]
        self._send_slot_patch({"slots": restated, "removed": [key]})
    self._emit_member_slot_transitions()
    # A close can reach every socket as a patch, with no slots pass after it.
    crew_api_chat_list_events.observe_soon(self)
    if runtime_fabric_on():
        from kiro_crew.dashboard.chat_list_edits_fabric import (  # noqa: PLC0415 -- on only
            tell_closed,
        )

        tell_closed(self)


#: A row outside every Crew Mode tree: no root to name, not a root itself.
_NO_CREW: tuple[str, bool] = ("", False)


#: A row outside every mate tree: no ``mate_root``, no ``mate_dispatched_by``.
_NO_MATE: tuple[str, str] = ("", "")


class _LineageSent(NamedTuple):
    """What :func:`push_lineage_patch` last sent for one row."""

    parent: Any
    lineage_pending: bool
    crew_stamps: tuple[str, bool]
    mate_stamps: tuple[str, str]


def _crew_stamps(
    self: DashboardState, rows: list[dict[str, Any]]
) -> tuple[dict[str, tuple[str, bool]], dict[str, tuple[str, str]]]:
    """Each live row's Crew Mode and mate stamps (``crew_mode.live_stamp_rows``).

    *rows* are :meth:`_lineage_rows` with their ``parent`` attached, so the stamps
    read the same edges the full frame reads. A fault costs the stamps only, as it
    does in the full frame.
    """
    from kiro_crew import crew_mode

    keys = {row["key"] for row in rows}
    try:
        stamped = crew_mode.live_stamp_rows(
            {k: s for k, s in list(self._slots.items()) if k in keys},
            {row["key"]: row.get("parent") for row in rows},
            settled=crew_mode.lineage_is_settled(),
        )
    except Exception:  # pragma: no cover - a stamp fault must cost the stamp only
        logger.warning("Crew Mode stamps not restated", exc_info=True)
        return {}, {}
    crew = {
        key: (str(row.get(crew_mode.WORKER_FIELD) or ""), bool(row.get(crew_mode.ROOT_FIELD)))
        for key, row in stamped.items()
    }
    return crew, {key: crew_mode.mate_stamps_of(row) for key, row in stamped.items()}
