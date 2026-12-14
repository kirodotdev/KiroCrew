"""Shared staging for the Windows program-file checks, on any test host.

The checks read six things from Windows: the type of a reported path's drive, the long
form and the strict resolution of that path, the system folder, whether a file can be
changed, and whether a file sits under a protected install root. A test replaces those seams so a ``C:\\...`` layout is
judged the same way on a macOS or Linux shard.

The protected-root answer is staged here rather than computed, because the real one
resolves paths with the host's own ``os.path``; it is tested on its own against real
directories in ``test_computer_use_installed_program_verdict.py``.
"""

from __future__ import annotations

import ntpath
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from kiro_crew.computer_use import launch_windows, windows_program_identity

WINDOWS = "C:\\Windows"
SYSTEM32 = WINDOWS + "\\System32"
PROGRAM_FILES = "C:\\Program Files"
PROGRAM_FILES_X86 = "C:\\Program Files (x86)"
FRAME_HOST = SYSTEM32 + "\\ApplicationFrameHost.exe"
INSTALLED_EDGE = PROGRAM_FILES_X86 + "\\Microsoft\\Edge\\Application\\msedge.exe"
DOWNLOADED_EDGE = "C:\\Users\\u\\Downloads\\msedge.exe"
DOWNLOADED_FRAME_HOST = "C:\\Users\\u\\Downloads\\ApplicationFrameHost.exe"

#: The install roots a staged layout treats as protected, like ``_protected_roots``.
ROOTS = (SYSTEM32, PROGRAM_FILES, PROGRAM_FILES_X86)


@dataclass
class StagedFiles:
    """What the staged seams were asked, in order, for a test to count."""

    resolved: list[str] = field(default_factory=list)
    judged: list[str] = field(default_factory=list)
    drives: list[str] = field(default_factory=list)


def stage_program_files(
    monkeypatch,
    *,
    system: str = SYSTEM32,
    windows: str = WINDOWS,
    roots: Iterable[str] = ROOTS,
    replaceable: Iterable[str] = (),
    writable_dirs: Iterable[str] = (),
    links: "Mapping[str, str] | None" = None,
    unresolvable: Iterable[str] = (),
    remote_drives: Iterable[str] = (),
    wow64: "bool | None" = False,
    elevated: "bool | None" = False,
) -> StagedFiles:
    """Stage the Windows reads the identity checks make, and return a call record.

    *links* maps a reported path to where it resolves now; any other path resolves to
    itself. A path in *unresolvable* fails to resolve. A drive letter in *remote_drives*
    is a network drive; every other drive is a fixed disk. A file in *replaceable*, or under
    a directory in *writable_dirs*, can be changed by this account; every other file
    cannot. A file is installed when it sits under one of *roots*, or (for the identity
    check only) directly in *windows*. The gateway is a 64-bit standard user unless
    *wow64* or *elevated* says otherwise (``None`` is an unreadable answer).
    """
    staged = StagedFiles()
    moved = dict(links or {})
    failing = set(unresolvable)
    changeable = {p.casefold() for p in replaceable}
    open_dirs = [d.casefold() for d in writable_dirs]
    protected = [r.casefold() for r in roots]
    remote = {d.upper() for d in remote_drives}

    def drive_type(path: str) -> int:
        staged.drives.append(path[:2])
        return 4 if path[:1].upper() in remote else 3

    def long_path(path: str) -> "str | None":
        return None if path in failing else path

    def final_path(path: str) -> "str | None":
        staged.resolved.append(path)
        return None if path in failing else moved.get(path, path)

    def verdict(path: str, *, identity: bool = False) -> "launch_windows.ProgramVerdict | None":
        staged.judged.append(path)
        folded = path.casefold()
        under = next((r for r in protected if folded.startswith(r + "\\")), None)
        if under is None and identity and ntpath.dirname(folded) == windows.casefold():
            under = windows.casefold()
        if under is None:
            return launch_windows.ProgramVerdict(launch_windows.VERDICT_OUTSIDE_ROOTS)
        for directory in open_dirs:
            if folded.startswith(directory + "\\") and directory.startswith(under):
                return launch_windows.ProgramVerdict(launch_windows.VERDICT_CHANGEABLE, directory)
        if folded in changeable:
            return launch_windows.ProgramVerdict(launch_windows.VERDICT_CHANGEABLE, path)
        return None

    monkeypatch.setattr(windows_program_identity, "_drive_type", drive_type)
    monkeypatch.setattr(windows_program_identity, "_long_path", long_path)
    monkeypatch.setattr(windows_program_identity, "_final_path", final_path)
    monkeypatch.setattr(windows_program_identity, "_system_folder", lambda: system)
    monkeypatch.setattr(
        launch_windows, "_file_is_replaceable", lambda p: p.casefold() in changeable
    )
    monkeypatch.setattr(launch_windows, "installed_program_verdict", verdict)
    monkeypatch.setattr(windows_program_identity, "is_wow64_gateway", lambda: wow64)
    monkeypatch.setattr(windows_program_identity, "is_elevated_gateway", lambda: elevated)
    return staged
