"""The Runtime Fabric's memo over ``manager_lookup._declared_agents`` (on only).

``manager_lookup.owning_app_for_agent`` reads each app's declared agents through
``_declared_agents``; with the switch on it reads them through
:func:`remembered_declared_agents` instead, which keeps an answer while every file it
was read from stats the same. The files are those :func:`_noted_declared_agents`
notes: main's ``_declared_agents`` and ``_app_agent_names`` line for line, plus one
note per read, so main's two readers stay main's (``test_declared_agents_fabric.py``
pins the copy to them).
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Callable, Iterable

# The facade, not its owner: only the manager family imports an owner module.
from kiro_crew.apps import manager

#: ``str(entry)`` -> (the stamps of every file ``_declared_agents`` read for it,
#: its answer). Each chat start asks who owns its agent, and reading every app's
#: manifest and agent files through the screened reader took 70-90 ms on an idle
#: 20-app home, far more in a burst. An answer is reused only while every file it was
#: read from stats the same at the same resolved path (a folder above it moved out of the
#: app behind a link keeps the file's stat); any change, a file gone or a stat that fails
#: reads the app again, through the same screens. A row over
#: ``_DECLARED_ROW_MAX`` characters, stamps and answer together, is not kept.
_DECLARED_MEMO: dict[str, tuple[tuple[Any, ...], Any]] = {}
_DECLARED_MEMO_MAX = 512
_DECLARED_ROW_MAX = 65536
_RACY_WINDOW_NS = 2_000_000_000


def _stamps(paths: Iterable[Path | None]) -> tuple[Any, ...] | None:
    out = []
    for path in paths:
        if path is None:
            return None
        try:
            st = path.stat()
            real = os.path.realpath(path)
        except OSError:
            return None
        ident = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        out.append((str(path), *ident, real))
    return tuple(out)


def remembered_declared_agents(entry: Path) -> tuple[str, bool, frozenset[str]] | None:
    """``_declared_agents``, reused while the files it read are unchanged.

    Every call on Windows reads the app again, where ``st_ctime_ns`` is creation time:
    an old file edited during the read would pass the racy window below.
    """
    from kiro_crew import platform_compat

    if platform_compat.IS_WINDOWS:
        return manager._declared_agents(entry)
    key = str(entry)
    held = _DECLARED_MEMO.get(key)
    if held is not None:
        paths: list[Path | None] = [Path(row[0]) for row in held[0]]
        if _stamps(paths) == held[0]:
            return held[1]  # type: ignore[no-any-return]
    # Kept only when no file it read changed within the racy window before the read
    # began: a file edited while it was being read stats newer than that, so it is
    # read again next time instead of serving the answer read before the edit.
    # shortcut: compares the file's ctime with this host's wall clock, so a data home
    # on a server whose clock runs more than the window behind could keep such an
    # answer; compare against a stamp taken from the filesystem if that ever matters.
    started_ns = time.time_ns()
    value, stamped = _read_and_stamp(entry)
    if (
        stamped
        and _row_size(stamped, value) <= _DECLARED_ROW_MAX
        and all(row[4] < started_ns - _RACY_WINDOW_NS for row in stamped)
    ):
        # Read once more between two equal stamps, so the row names the files its answer
        # was read from: a folder swapped in after the first read keeps old times.
        value, again = _read_and_stamp(entry)
        if again == stamped:
            if len(_DECLARED_MEMO) >= _DECLARED_MEMO_MAX:
                _DECLARED_MEMO.clear()
            _DECLARED_MEMO[key] = (stamped, value)
    return value


def _read_and_stamp(entry: Path) -> tuple[Any, tuple[Any, ...] | None]:
    """The answer for *entry*, and the stamps after it of each file read, once each."""
    read: dict[Path | None, None] = {}

    def note(path: Path, data: object) -> None:
        # Stamp *path* only once ``_owner_json`` accepted it; a refusal is never kept.
        read[path if data is not None else None] = None

    value = _noted_declared_agents(entry, note)
    return value, _stamps(read)


def _row_size(stamped: tuple[Any, ...], value: Any) -> int:
    """The characters one memo row holds, each stamp's numbers counted as a flat 100."""
    label, _enabled, names = value or ("", False, ())
    return (
        len(label) + sum(map(len, names)) + sum(100 + len(row[0]) + len(row[-1]) for row in stamped)
    )


_Note = Callable[[Path, object], None]


def _noted_declared_agents(entry: Path, note: _Note) -> tuple[str, bool, frozenset[str]] | None:
    """``manager_lookup._declared_agents``, noting each file it reads."""
    raw_meta = manager._owner_json(entry / manager.INSTALLED_META_FILENAME)
    note(entry / manager.INSTALLED_META_FILENAME, raw_meta)
    if raw_meta is None:
        return None
    shipped_root = manager.shipped_builtin_app_root(entry.name)
    root = shipped_root or entry
    shipped = shipped_root is not None
    admit = None
    if shipped:
        from kiro_crew.skills_discovery import _builtin_app_file_admission

        admit = _builtin_app_file_admission(root, [manager.APP_MANIFEST_FILENAME])
    raw_manifest = manager._owner_json(root / manager.APP_MANIFEST_FILENAME, admit_hardlinked=admit)
    note(root / manager.APP_MANIFEST_FILENAME, raw_manifest)
    if raw_manifest is None:
        return None
    manifest = manager.AppManifest.from_dict(raw_manifest)
    if not manifest.agents:
        return "", False, frozenset()
    names = frozenset(_noted_app_agent_names(entry.name, manifest, root, note, shipped=shipped))
    if not names:
        return "", False, names
    label = manifest.displayName.strip() or entry.name
    return label, bool(manager.InstalledApp.from_dict(raw_meta).enabled), names


def _noted_app_agent_names(
    app_name: str, manifest: Any, app_root: Path, note: _Note, *, shipped: bool = False
) -> set[str]:
    """``manager_lookup._app_agent_names``, noting each file it reads or refuses."""
    from kiro_crew.apps import bridges  # bridges imports this module
    from kiro_crew.apps.manifest import _app_path_refusal, screen_app_path

    names: set[str] = set()
    screened_root = screen_app_path(app_root) if manifest.agents else None
    accepted = [
        rel
        for rel in map(str, manifest.agents)
        if rel and not _app_path_refusal(rel, app_root, screened_root)
    ]
    # A refused path is a refused read (an unchecked root refuses every path): noted
    # without a stat, so an answer that rests on it is never remembered.
    for rel in {rel for rel in map(str, manifest.agents) if rel}.difference(accepted):
        note(app_root / rel, None)
    admit = None
    if shipped:
        from kiro_crew.skills_discovery import _builtin_app_file_admission

        admit = _builtin_app_file_admission(app_root, [manager.APP_MANIFEST_FILENAME, *accepted])
    for rel in accepted:
        data = manager._owner_json(app_root / rel, admit_hardlinked=admit)
        note(app_root / rel, data)
        if data is None:
            continue
        name = data.get("name", Path(rel.replace("\\", "/")).stem)
        if isinstance(name, str) and name:
            names.add(name)
            names.add(bridges._safe_link_name(bridges._namespace(app_name, name)))
    return names
