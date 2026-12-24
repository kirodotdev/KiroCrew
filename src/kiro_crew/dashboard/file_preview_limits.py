"""How much of a file the side panel opens: ``dashboard.file_preview_max_kb``.

One reader for ``GET /api/file-read`` (where the body is cut and marked
``X-Truncated``) and ``POST /api/file-write`` (which refuses a longer body), so
a file the panel opens whole is also one it can save. The figure counts
CHARACTERS, in units of 1,024, because the read is decoded text; the loader
bounds it (``config.sections_limits.FILE_PREVIEW_MAX_KB_MIN`` / ``_MAX``).
"""

from __future__ import annotations

import logging

from kiro_crew.config.sections import DashboardConfig

logger = logging.getLogger(__name__)

#: The field default in characters (500 x 1,024 = 512,000), read from the field
#: itself so the figure has one spelling. Answered when the config cannot be
#: read, so a broken config never widens the cap.
DEFAULT_FILE_PREVIEW_MAX_CHARS = DashboardConfig().file_preview_max_kb * 1024


def file_preview_max_chars() -> int:
    """``dashboard.file_preview_max_kb`` in characters (loader-bounded).

    Read through the mtime-cached config load, so an edit takes effect on the
    next open with no restart. Blocking -- callers run it off the event loop.
    """
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return int(KiroCrewConfig.load().dashboard.file_preview_max_kb) * 1024
    except Exception:
        logger.debug("file_preview_max_kb lookup failed; using the default cap", exc_info=True)
        return DEFAULT_FILE_PREVIEW_MAX_CHARS
