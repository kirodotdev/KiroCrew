"""The runtime fabric's help for the settings of ``config/sections_limits.py`` whose behaviour
it changes. Imported only with the fabric on; with it off each key shows main's help."""

from __future__ import annotations

#: Settings key -> its help with the runtime fabric on.
HELP: dict[str, str] = {
    "resource_limits.scope_memory_high_pct": (
        "cgroup MemoryHigh for EACH agent runtime scope, as a percent of that "
        "scope's own MemoryMax. A runtime that grows past it reclaims its own "
        "page cache and is throttled alone, before the shared slice ceiling slows"
        " every runtime. Unset or out of range (1-100) uses the default (90); 0 "
        "emits no MemoryHigh at all. Linux only. With the runtime_fabric feature "
        "preview on where this gateway's chats share engines, a Kiro Agent engine"
        " gets no automatic MemoryHigh (a stored value is kept) and the slice has none."
    ),
    "resource_limits.xdist_auto_cap": (
        "Ceiling for auto-computed pytest-xdist worker counts. -1 (the default) "
        "computes it from available memory, 0 disables the injection entirely and"
        " defers to xdist, and N > 0 pins a fixed cap. With the runtime_fabric "
        "feature preview on where chats share engines, -1 injects nothing; 0 "
        "and N keep their meaning."
    ),
}
