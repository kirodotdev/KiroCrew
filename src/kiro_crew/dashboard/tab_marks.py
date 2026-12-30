"""What a new tab of a closed chat takes from that chat's saved line as its own.

The metadata line holds the pin, the tags, the colour, the row mute, "mute sessions
it opens" and the auto-compact threshold as the tab's own settings, not the
conversation's: across live tabs on one conversation they stay per tab. The snooze
pair is the conversation's: every live tab on the transcript holds the line's pair
(``snooze_siblings``), so a new tab must start from the line's pair too. A binder
that mints a tab for a closed chat and reads its line by hand, instead of through
the codec's restore (the workflow result tab, a re-minted cron tab, a re-surfaced
channel tab), seeds them here, or the tab's first full save writes the line without
them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kiro_crew.dashboard.chat_utils import effective_session_key
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

#: The codec readers of the tab's own marks, which validate each value as a restore does.
_MARK_READERS = (
    codec._read_pinned,
    codec._read_snoozed_until,
    codec._read_snooze_woke_at,
    codec._read_tags,
    codec._read_color_index,
    codec._read_color_hex,
    codec._read_muted,
    codec._read_mutes_opened,
    codec._read_autocompact_pct,
)

#: A re-surfaced channel tab's marks. Its surfacing reads two settings itself, so they
#: are not read here: the tags, merged with the channel folder's first-filing tags, and
#: the auto-compact threshold, where a live alias's newer value stays.
CHANNEL_MARK_READERS = (
    codec._read_pinned,
    codec._read_snoozed_until,
    codec._read_snooze_woke_at,
    codec._read_color_index,
    codec._read_color_hex,
    codec._read_muted,
    codec._read_mutes_opened,
)

#: The pair a live tab takes when the cron binder links it to the job's transcript. The
#: tab keeps its own settings, but the snooze is the transcript's, as for a sibling tab.
SNOOZE_MARK_READERS = (codec._read_snoozed_until, codec._read_snooze_woke_at)


def seed_tab_marks(
    state: Any, slot: Any, meta: Mapping[str, Any], readers: tuple[Any, ...] = _MARK_READERS
) -> None:
    """Give the just-minted *slot* the tab settings *readers* take from the READABLE line *meta*."""
    purpose = codec.Restore(name=slot.key)
    line = dict(meta)
    read = codec._Read(
        state=state,
        slot=slot,
        meta=line,
        purpose=purpose,
        applied=codec.AppliedMeta(state=state, slot=slot, purpose=purpose, meta=line),
    )
    for reader in readers:
        reader(read)
    # The SessionManager's override map is process-local, as at the end of the
    # codec's restore: without this the session compacts at the global threshold.
    # Only for a threshold read here: the channel surfacing syncs the one it reads.
    if (
        codec._read_autocompact_pct in readers
        and slot.autocompact_pct is not None
        and state.sessions
    ):
        state.sessions.set_autocompact_pct(effective_session_key(slot), slot.autocompact_pct)
