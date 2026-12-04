"""Attribute a cron-sent slot and reconcile its gateway witness.

The chat-send handler calls this in the synchronous window after it mints or
resolves the slot for a ``cron:`` caller, once ``cron_creator_admission`` has
admitted the cron. A plain sibling module (not a facade owner): split out of the
send handler only to keep that module under the file-size cap; the behaviour is
identical to the two inline blocks it replaces.
"""

from __future__ import annotations

import asyncio
from typing import Any


async def attribute_cron_send(slot: Any, cron_creator: str, created_in_send: bool) -> None:
    """Stamp the slot's cron creator, then reconcile its witness.

    Stamp ``_created_by`` with *cron_creator* when the slot was minted in this send,
    or when it comes back from a restart HELD (``unverified:creator``) and the cron
    is REOPENING a slot it opened: ``cron_creator_admission`` has already corroborated
    the persisted stamp against the gateway witness before admitting the cron, so the
    cron is the confirmed creator, and a slot attributed to anyone else never reaches
    this call (admission refuses it). Then reconcile the gateway-only witness with the
    slot's live creator -- a cron send or a cron-created slot records it, and a
    non-cron slot reusing the key drops any witness a prior cron left, so a reused key
    cannot inherit it (``cron_slot_witness`` / ``metadata_codec._read_created_by``,
    finding R6-2). The witness write fsyncs, so it runs off the event loop; the slot
    is already stamped.
    """
    from kiro_crew.dashboard.session_control_parts.session_revive import UNVERIFIED_CREATOR

    if cron_creator and (created_in_send or getattr(slot, "_created_by", "") == UNVERIFIED_CREATOR):
        slot._created_by = cron_creator
    if cron_creator or created_in_send:
        from kiro_crew import cron_slot_witness

        await asyncio.to_thread(
            cron_slot_witness.reconcile_slot_witness,
            slot.key,
            str(getattr(slot, "_created_by", "") or ""),
        )
