"""The Runtime Fabric's one more reason to retire the KAS background runtime: it is empty.

Reached from ``BackgroundSessionRuntime.reap_idle_stale_bg_runtime``. Off, that sweep keeps
main's age and memory ceilings alone and never loads this module.
"""

from __future__ import annotations

import time
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

#: Seconds a KAS background runtime may hold no session before it is parked.
BG_EMPTY_RETIRE_SECS = 120.0


def empty_long_enough(background: Any, runtime: Any) -> str | None:
    """``"empty"`` once *background*'s KAS runtime has held no session for
    :data:`BG_EMPTY_RETIRE_SECS`, else ``None``.

    An empty engine process still holds about 224 MB, and one that served many
    sessions keeps the V8 heap they grew (measured on KAS 0.66.117), so it is
    parked like a stale one and the next background session starts a fresh
    process. Measured from the first sweep that found it empty. KAS only
    (positive identity); every other host keeps the staleness ceilings alone.
    """
    if getattr(runtime, "acp_backend", None) != ACP_BACKEND_KAS:  # harness-ok: KAS only
        return None
    now = time.monotonic()
    since = getattr(background, "_bg_empty_since", None)
    if since is None or background._bg_empty_runtime is not runtime:
        background._bg_empty_since = now
        background._bg_empty_runtime = runtime
        return None
    return "empty" if now - since >= BG_EMPTY_RETIRE_SECS else None
