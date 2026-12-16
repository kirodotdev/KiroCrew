"""Mark a saved channel attachment as coming from the internet (Windows only).

Windows records where a file came from in a ``Zone.Identifier`` alternate data
stream (the "mark of the web"). Explorer, SmartScreen and Office read it to warn
before opening a file, or to open it in Protected View. A browser writes it on
every download; an attachment a channel saved for the agent must carry it too,
or a sender's ``.docm`` / ``.exe`` / ``.hta`` opens with no origin record.

Best-effort: a volume without alternate streams (FAT, exFAT, some network
shares) refuses the write, which is logged and ignored so the file is still
handed over. The module's own readers open the main stream and never see it.
"""

from __future__ import annotations

import logging

from kiro_crew.platform_compat_native import IS_WINDOWS

logger = logging.getLogger(__name__)

# ZoneId=3 is URLZONE_INTERNET, the zone a browser download carries.
_ZONE_IDENTIFIER = "[ZoneTransfer]\r\nZoneId=3\r\n"


def mark_from_internet(path: str) -> None:
    """Write the internet-zone stream onto *path*; a no-op off Windows."""
    if not IS_WINDOWS:
        return
    try:
        with open(f"{path}:Zone.Identifier", "w", encoding="ascii", newline="") as fh:
            fh.write(_ZONE_IDENTIFIER)
    except OSError:
        logger.debug("could not write Zone.Identifier on %s", path, exc_info=True)
