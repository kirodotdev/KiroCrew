"""``agent_parts.spec_lookup._scanned_name`` with the runtime fabric on.

The declared name is also kept across builds, in ``spec_lookup._SCANNED_NAMES``:
every start of every chat scanned the same folder again (2.6% of the gateway's held
GIL at 100 chats). The caller judges the path (``_spec_path_is_safe``, which refuses
a link and applies the sensitive-path fence) before every call, so a kept name never
stands in for that check; it stands in only for reading bytes the same inode held.
A file whose times are inside
:mod:`~kiro_crew.agent_discovery_parts.dir_revision`'s racy window (a same-size
rewrite in one clock tick leaves them equal), and any file where that module pins
every entry on its bytes (Windows, whose change time is the creation time), is read
but not kept. Across builds only a JSON object's declared name, outside the racy
window, is kept, and only one short enough to name an agent.

The table and its bound are handed in by the seam, which reads them from the
``kiro_crew.agent`` facade's globals, so a patch of ``kiro_crew.agent._SCANNED_NAMES``
reaches this code. Only ``_scanned_name`` calls here, after reading the switch.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

_Name = tuple[str | None]

#: The longest name an agent can have (``validation.is_registered_agent_name``). A longer
#: one matches no lookup, so it is not kept: a spec may be megabytes of name.
_NAME_MAX = 64


def scanned_name(
    path: Path,
    read: Callable[[], _Name | None],
    table: dict[tuple[str, tuple[int, ...]], _Name],
    table_max: int,
) -> _Name | None:
    """The declared name of *path*, kept in *table* across builds when safe."""
    from kiro_crew import agent_discovery as discovery
    from kiro_crew.build_reuse import reuse

    cutoff = time.time_ns() - discovery._AGENTS_DIR_RACY_WINDOW_NS
    st = path.lstat()
    identity = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    key = (str(path), identity)
    # One read: another thread's full-table clear may land between a check and a read.
    if (kept := table.get(key)) is not None:
        return kept
    name = reuse(
        ("agent-spec-name", str(path), identity),
        read,
        weight=lambda kept: len(str(path)) + len((kept or (None,))[0] or ""),
    )
    if name is None:
        # Not kept across builds: a refusal or a read that lost to another
        # program's hold is asked again next time.
        return None
    if discovery._PIN_EVERY_ENTRY_ON_BYTES or max(st.st_mtime_ns, st.st_ctime_ns) > cutoff:
        return name
    if len(name[0] or "") > _NAME_MAX:
        return name
    if len(table) >= table_max:
        table.clear()
    table[key] = name
    return name
