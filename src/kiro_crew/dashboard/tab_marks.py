"""What a new tab of a closed chat takes from that chat's saved line as its own.

The metadata line holds the pin, the tags and the colour as the tab's own settings,
not the conversation's: across live tabs on one conversation they stay per tab. A
binder that mints a tab for a closed chat and reads its line by hand, instead of
through the codec's restore (the workflow result tab, a re-minted cron tab, a
re-surfaced channel tab), seeds them here, or the tab's first full save writes the
line without them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

#: The codec readers of the tab's own marks, which validate each value as a restore does.
_MARK_READERS = (
    codec._read_pinned,
    codec._read_tags,
    codec._read_color_index,
    codec._read_color_hex,
)

#: A re-surfaced channel tab's marks: its surfacing applies the tags itself, with the
#: channel folder's first-filing tags, so the line's tags are not read over them here.
CHANNEL_MARK_READERS = (
    codec._read_pinned,
    codec._read_color_index,
    codec._read_color_hex,
    codec._read_muted,
    codec._read_mutes_opened,
)


def seed_tab_marks(
    state: Any, slot: Any, meta: Mapping[str, Any], readers: tuple[Any, ...] = _MARK_READERS
) -> None:
    """Give the just-minted *slot* the marks *readers* take from the READABLE line *meta*.

    The default takes the pin, tags and colour.
    """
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
