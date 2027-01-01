"""Path checks with the runtime fabric on: main's answers for fewer questions to the disk.

Resolving a path is one ``lstat`` per folder on the way to it, and each one hands the GIL
to another thread. So a folder whose parents are already settled is asked about by
itself here, and an answer outlives one pass (:mod:`kiro_crew.resolved_pass`) only in the
work ledger's memo (``work_ledger_store._contained``). That memo's own text says what
makes an answer stale, and why it keeps none on Windows or for a data home reached
through a link.

Every path whose answer is held here, by that memo or by a pass, lies under ``crew-log``,
``ledger`` or ``work-ledger`` in the data home. Those three are hidden from sandboxed
processes, so whoever can swap something there can write the records themselves.

Every function here is called by a seam that has read the switch. What a seam cannot
settle here goes through main's full check, which words the refusal.
"""

from __future__ import annotations

import os
import stat
import threading
from contextlib import suppress
from pathlib import Path

from kiro_crew.resolved_pass import _live, _Pass, hold


class OneThreadPass(_Pass):
    """A pass that answers on the thread that opened it, and on no other.

    A helper thread started during the pass, in a copy of its context, checks for
    itself: what it does is an operation of its own.
    """

    __slots__ = ("_running", "_thread")

    def __init__(self) -> None:
        self._thread = threading.get_ident()
        super().__init__()

    @property  # type: ignore[override]
    def live(self) -> bool:
        return self._running and self._thread == threading.get_ident()

    @live.setter
    def live(self, running: bool) -> None:
        self._running = running


def is_real_root(root: Path) -> bool:
    """Whether *root*, ``<data home>/crew-log/<kind>``, is there and neither name is a link.

    Main resolves the root and the data home and compares. Both share every folder down
    to the data home, so without a link at the last two names they always agree. ``False``
    decides nothing: a link, an absent root, and Windows, whose ``lstat`` does not report
    a junction, go to the full check. The caller's pass is the longest a yes is held, so
    the next pass sees a swap.
    """
    if os.name == "nt":
        return False
    try:
        return all(stat.S_ISDIR(os.lstat(path).st_mode) for path in (root.parent, root))
    except OSError:
        return False


def within_once(key: tuple[str, ...], base: Path, name: str) -> Path | None:
    """``resolved_within(base, name)``, for a pass that holds no answer under *key*.

    The folders asked about are a unit's, a session ledger's and the ledger's control
    folder. A swap is refused by the next pass, and by the next call outside a pass. The
    pass holds no folder that is not there, so one made during it is checked when it is
    first seen.
    """
    from kiro_crew.work_ledger import _contained, _is_absent  # noqa: PLC0415 -- needed here only

    resolved = _contained(base, name)
    if resolved is not None and _live() is not None and not _is_absent(resolved):
        hold(key, resolved)
    return resolved


def undelivered_record(name: str) -> Path | None:
    """Where the undelivered-call record *name* lies, or ``None`` when it leaves its folder.

    The first lost call makes that folder, so most data homes have none, and the memo keeps
    no file under a folder it cannot identify. Nothing lies in a folder that is not there,
    so *name* is then that name in the folder's own place, which the memo does keep. *name*
    is a store name with its suffix: no separator, no ``..``.
    """
    from kiro_crew import work_ledger as store  # noqa: PLC0415 -- needed here only

    folder = store.undelivered_dir()
    if store._is_absent(folder):
        place = store._contained(folder.parent, folder.name)
        return None if place is None else place / name
    return store._contained(folder, name)


def resolved_in_folder(path: Path, folder: Path) -> tuple[Path, Path]:
    """*path* and *folder* resolved, when the caller found no link at *path* itself.

    A name that is no link, directly in the folder, lies in the folder's real place under
    that same name. So the folder alone is resolved, each time it is asked. The name is
    looked at once more after that, where a resolve of *path* looks at it: a link that
    came since the caller's look is followed and judged as main does it. Windows resolves
    a name to the spelling on the disk, so there both are resolved.
    """
    real = folder.resolve()
    if (
        os.name != "nt"
        and path.parent == folder
        and path.name not in ("", "..")
        and not os.path.islink(path)
    ):
        return real / path.name, real
    return path.resolve(), real


def is_registry(path: Path) -> bool:
    """Whether *path* is in ``mcp_file_save._sealed``, the map of the two MCP registries.

    Building the map resolves every spelling of both files. Three names are always in it,
    so they are compared first, as spelled: the data home's own file, and the user's under
    ``~/.kiro`` and under ``KIRO_HOME``.
    """
    from kiro_crew import mcp_file_save
    from kiro_crew.config.paths import kiro_home, peek_data_home

    if path == peek_data_home() / "mcp.json":
        return True
    for home in (lambda: Path.home() / ".kiro", kiro_home):
        with suppress(Exception):  # a home that cannot be told names no file in the map either
            if path == Path(os.path.normpath(home() / "settings" / "mcp.json")):
                return True
    return path in mcp_file_save._sealed()
