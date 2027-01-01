"""The gateway's default temp directory, re-resolved when the cached one has vanished.

``tempfile`` resolves ``dir=None`` from a process-wide cache seeded ONCE from
``TMPDIR``/``TEMP``/``TMP``. When that directory is deleted under a running gateway (a
reclaimed agent scratch dir inherited at start, a ``TEMP`` on a drive that went away, a
folder deleted by hand), every ``tempfile`` call that passes no directory raises
``FileNotFoundError`` until a restart.

:func:`live_temp_dir` checks the cached directory and, when it is gone, clears the cache
and re-resolves through ``tempfile``'s own candidate chain: a ``None`` cache re-probes
each candidate by creating a file in it, so the dead one is skipped and the next live
one, or the platform default, wins. It then re-points every present
``TMPDIR``/``TMP``/``TEMP`` key of this process's environment at the result, so the
gateway and every child it starts afterwards agree on one directory: native Windows
code reads ``TMP`` first, ``tempfile`` reads ``TMPDIR`` and then ``TEMP``. Absent keys
stay absent.

The vanished directory is never recreated: a drive that went away cannot be, and a bare
``makedirs`` under the managed scratch root would put back a directory with no owner
record, which the sweep leaves in place for a week and then moves into its quarantine.

The re-resolve is process-wide, as ``tempfile``'s cache is: until a restart every caller
uses the new directory, which can move a user's ``TEMP`` from another drive to the
platform default. Nothing in this process can be using a directory that does not exist,
so the move takes nothing from another caller.

shortcut: only the entry points that make a temp file or folder for a request call this
(attachment ingest, the registry pipeline's scratch dirs, theme install, deploy staging
and script cron); any other ``dir=None`` caller still raises until one of them has run
or the gateway restarts. Upgrade to one lower-level hook if a vanished temp dir is seen
failing outside them.

Blocking (a ``stat``, and on a re-resolve a file create per candidate): call it off the
event loop.
"""

from __future__ import annotations

import logging
import os
import tempfile

from kiro_crew.sandbox_workspace import CANONICAL_TEMP_KEYS

logger = logging.getLogger(__name__)


def live_temp_dir() -> str:
    """``tempfile``'s default directory, re-resolved and exported if the cached one has vanished."""
    current = tempfile.gettempdir()
    if os.path.isdir(current):
        return current
    tempfile.tempdir = None
    resolved = tempfile.gettempdir()
    logger.warning("temp dir %r has vanished; using %r until restart", current, resolved)
    for key in CANONICAL_TEMP_KEYS:
        if key in os.environ:
            os.environ[key] = resolved
    return resolved
