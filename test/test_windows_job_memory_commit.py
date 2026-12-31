"""``max_memory_mb`` on Windows counts COMMITTED memory, not resident.

On Linux the key is the cgroup ``MemoryMax``, which charges pages a tree has
touched. On Windows ``apply_job_limits`` sets the Job object
``JobMemoryLimit``, which counts commit charge: an untouched commit past the
limit is refused with ``ERROR_COMMITMENT_LIMIT`` while the working set stays
small, and a reserve-only allocation is not charged at all. The help text is
what an operator sizes the key from, so it must say so.

The help-text test is not Windows-gated, so every runner checks the wording.
The enforcement test is real: one child under the real ``apply_job_limits``
calls ``VirtualAlloc`` itself, the same probe the bug report used.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
import textwrap

import pytest

from kiro_crew import platform_compat
from kiro_crew.config.sections_limits import ResourceLimitsConfig
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_WINDOWS_ONLY = pytest.mark.skipif(
    not platform_compat.IS_WINDOWS, reason="Job objects are Windows-only"
)

_LIMIT_MB = 200
_UNDER_MB = 64
_OVER_MB = 300
_ERROR_COMMITMENT_LIMIT = 1455

# Runs every probe in ONE interpreter, each allocation released before the
# next: a reserve of _OVER_MB, a commit of _UNDER_MB (the control: committing
# works under the job), then an untouched commit of _OVER_MB, with the working
# set read right after it.
_CHILD_SRC = textwrap.dedent("""
    import ctypes, json
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.VirtualAlloc.restype = ctypes.c_void_p
    k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    k.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (n, ctypes.c_size_t)
            for n in ("PeakWorkingSetSize", "WorkingSetSize", "a", "b", "c", "d", "e", "f")
        ]
    def alloc(flags, mb):
        p = k.VirtualAlloc(None, mb << 20, flags, 4)
        err = 0 if p else ctypes.get_last_error()
        m = PMC()
        m.cb = ctypes.sizeof(m)
        k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.addressof(m), m.cb)
        if p:
            k.VirtualFree(p, 0, 0x8000)  # MEM_RELEASE
        return {"ok": bool(p), "error": err, "working_set_mb": m.WorkingSetSize >> 20}
    print(json.dumps({
        "reserve": alloc(0x2000, %d),
        "commit_under": alloc(0x3000, %d),
        "commit_over": alloc(0x3000, %d),
    }))
    """ % (_OVER_MB, _UNDER_MB, _OVER_MB))


def _max_memory_help() -> str:
    for f in dataclasses.fields(ResourceLimitsConfig):
        if f.name == "max_memory_mb":
            return f.metadata["help"]
    raise AssertionError("max_memory_mb field is missing")


def test_help_text_says_windows_counts_committed_memory() -> None:
    text = _max_memory_help()
    assert "RESIDENT memory ceiling" not in text
    windows = text[text.index("On Windows") :]
    assert "JobMemoryLimit" in windows
    assert "COMMITTED" in windows


@_WINDOWS_ONLY
def test_job_memory_limit_counts_commit_not_working_set() -> None:
    # Created suspended, bounded, then resumed, as the production spawn does:
    # a venv redirector's interpreter is then born inside the job.
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD_SRC],
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        creationflags=platform_compat._SUBPROCESS_NO_WINDOW | platform_compat.CREATE_SUSPENDED,
    )
    try:
        assert platform_compat.apply_job_limits(
            child.pid, max_procs=4, max_memory_bytes=_LIMIT_MB << 20
        )
        assert platform_compat.resume_process_main_thread(child.pid)
        out, _ = child.communicate(timeout=FALLBACK_TIMEOUT_SECS)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=FALLBACK_TIMEOUT_SECS)
    r = json.loads(out)
    # A reserve-only allocation is not charged.
    assert r["reserve"]["ok"] is True
    # Committing works under the job while it fits.
    assert r["commit_under"]["ok"] is True
    # An untouched commit past the limit is refused, with far less than the
    # limit in RAM.
    assert r["commit_over"]["ok"] is False
    assert r["commit_over"]["error"] == _ERROR_COMMITMENT_LIMIT
    assert r["commit_over"]["working_set_mb"] < _LIMIT_MB
