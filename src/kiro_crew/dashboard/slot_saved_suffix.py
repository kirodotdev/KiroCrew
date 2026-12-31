"""A slot-detail page's transcript suffix, from the window while the file is the slot's own save.

Slot detail composes a page from the durable prefix and the rows after it: the
disk suffix (``_disk_older_count`` on) merged with the slot's window by
``_append_unflushed_tail_from_offset``. Reading that suffix decodes every row of
it, and for a chat whose window was never trimmed the suffix is every row it has.

:func:`window_suffix` gives the merge a suffix without reading it while the
transcript is still exactly what the slot's last save wrote. That save left an
append basis (``slot._append_basis``, written only when the file holds the
metadata line, the frozen prefix and the window's rows and nothing else). When
the basis names this file at the revision the page reads, the same frozen
prefix and every window row unchanged, with at most transient rows after them
(a turn's ``done``, which no save writes), the suffix holds the window's durable
rows in window order. When each of those rows carries its own ``meta.mid``, no
two the same, the merge takes its id arm and serves the window's copy of every
suffix row, so it gives the same rows from the window's durable rows as from
the decoded suffix. :func:`suffix_rows` reads the suffix only when it cannot.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.dashboard.slot_persistence.transcript_merge import row_digests
from kiro_crew.dashboard.state import _TRANSIENT_ROLES

if TYPE_CHECKING:
    from kiro_crew.history_projection import ChainRevision, TranscriptPage


def suffix_rows(
    conversation_log: Any,
    slot: Any,
    history_key: str,
    snapshot: tuple[int, list[dict]],
    probe: TranscriptPage,
    prefix_total: int,
    *,
    rotated: bool,
) -> list[dict]:
    """The rows after the frozen prefix that slot detail merges with the window.

    *probe* is the page's ``limit=0`` read of *history_key*. The window's rows
    while :func:`window_suffix` vouches for them (never for a *rotated*
    transcript), else the on-disk rows read at the probe's revision. Either way
    the read is pinned to that revision, so a write that lands after the probe
    raises ``TranscriptRevisionChanged`` for the caller's retry; the window's
    rows take a ``limit=0`` pinned read, which decodes no row.
    """
    count = probe.total - prefix_total
    if count <= 0:
        return []
    rows = (
        None if rotated else window_suffix(slot, history_key, snapshot, probe.revision, probe.total)
    )
    page = conversation_log.read_messages_chained_page(
        history_key,
        limit=count if rows is None else 0,
        before=probe.total,
        expected_revision=probe.revision,
    )
    return page.messages if rows is None else rows


def window_suffix(
    slot: Any,
    history_key: str,
    snapshot: tuple[int, list[dict]],
    revision: ChainRevision,
    durable_total: int,
) -> list[dict] | None:
    """The transcript's rows after the frozen prefix as the window holds them, or ``None``.

    *revision* and *durable_total* are the page's ``limit=0`` probe of
    *history_key*. ``None`` whenever the conditions in the module docstring do
    not all hold: the caller then reads the suffix.
    """
    disk_older_count, window = snapshot
    basis = getattr(slot, "_append_basis", None)
    if basis is None or len(revision) != 1:
        return None
    member, stamp, _generation = revision[0]
    _where, identity, older, _meta_line, digests, _first_file_change = basis
    if member != history_key or stamp is None or older != disk_older_count:
        return None
    # The file the save wrote, unchanged since: same inode, device, mtime and size.
    mtime_ns, _ctime_ns, size, inode, device = stamp
    if identity != (inode, device, mtime_ns, size):
        return None
    # A transient row the window gained after the save (a turn's ``done``) is never
    # written, so the file is still that save's.
    saved = len(digests)
    if len(window) < saved or any(
        m.get("role", "assistant") not in _TRANSIENT_ROLES for m in window[saved:]
    ):
        return None
    durable = [m for m in window if m.get("role", "assistant") not in _TRANSIENT_ROLES]
    # A repeated or missing id sends the merge to the disk copy or to its id-less
    # arm, and those read the decoded row, not the window's.
    mids: set[str] = set()
    for m in durable:
        meta = m.get("meta")
        mid = meta.get("mid") if isinstance(meta, dict) else None
        if not isinstance(mid, str) or not mid or mid in mids:
            return None
        mids.add(mid)
    if durable_total - disk_older_count != len(durable):
        return None
    # Last, as the one check that hashes every saved row. A row that cannot be
    # marshalled digests to b"" both times, so it proves nothing.
    if b"" in digests or row_digests(window[:saved]) != digests:
        return None
    return durable
