"""One rebuild of the shared indexes for a pass that registers many apps.

Registering an app ends by rebuilding two indexes that cover EVERY app: the
materialized-agent snapshot (a scan of the whole agents directory,
``config.loader_snapshots``) and the skills root's link index
(``bridges_skills._write_app_skill_links``). A pass over N apps would build each of
them N times or more, and only the last build is ever read. Inside
:func:`registration_batch` the thread running the pass queues those rebuilds instead,
and each runs once when the block ends, also when the pass raised.

The queue belongs to the thread, so a registration that runs on another thread
meanwhile rebuilds at once, as every registration outside a batch does.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Callable, Iterator

logger = logging.getLogger(__name__)

#: ``queued``: this thread's rebuilds, in first-asked order, while a batch is open.
_batch = threading.local()


@contextlib.contextmanager
def registration_batch() -> Iterator[None]:
    """Run every rebuild asked for in the block once, when the block ends.

    A nested block leaves its rebuilds to the outer one. A rebuild that raises is
    logged and does not stop the others.
    """
    if getattr(_batch, "queued", None) is not None:
        yield
        return
    queued: dict[Callable[[], None], None] = {}
    _batch.queued = queued
    try:
        yield
    finally:
        _batch.queued = None
        for rebuild in queued:
            try:
                rebuild()
            except Exception:  # noqa: BLE001 - one index must not cost the other
                logger.warning("App registration: a shared index rebuild failed", exc_info=True)


def rebuild_once(rebuild: Callable[[], None]) -> None:
    """Run *rebuild* now, or once at the end of this thread's open batch."""
    queued = getattr(_batch, "queued", None)
    if queued is None:
        rebuild()
    else:
        queued[rebuild] = None
