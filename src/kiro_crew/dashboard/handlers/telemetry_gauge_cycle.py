"""A gauge's attribute sets from each process's newest export cycle.

Every Kiro Crew gauge is observable: on each collection its callback reports one
observation per attribute set it has a reading for, all stamped with that collection's
one timestamp. A set missing from a process's newest cycle of that gauge has no current
reading (the dictation provider the person switched away from, an MCP gateway backend
class with no backend left or none it could measure), and listing its last sample under
"latest" beside its replacement shows a state no process reports.
"""

from __future__ import annotations

_Samples = dict[tuple[str, str], tuple[int, float]]


def newest_cycle(samples: _Samples) -> _Samples:
    """The ``(pid, attrs) -> (time_unix_nano, value)`` samples of each pid's newest cycle."""
    newest: dict[str, int] = {}
    for (pid, _attrs), (ts, _value) in samples.items():
        newest[pid] = max(ts, newest.get(pid, ts))
    return {key: sample for key, sample in samples.items() if sample[0] == newest[key[0]]}
