"""DIAG, not for merge: record a nested pytest's std and capture handles.

Loaded with ``-p scripts.diag_child_probe`` by ``test/diag_ipv6_children.py``. Each
record is one JSON line appended to ``$DIAG_CHILD_OUT`` with a raw ``os.write``,
so a later crash cannot lose an earlier record to a buffer.
"""

from __future__ import annotations

import atexit
import json
import os
import sys

import pytest


def _fd_info(fd):
    info = {"fd": fd}
    try:
        st = os.fstat(fd)
        info["mode"] = oct(st.st_mode)
        info["size"] = st.st_size
    except OSError as exc:
        info["fstat_err"] = repr(exc)
    if sys.platform == "win32":
        try:
            import _winapi
            import msvcrt

            handle = msvcrt.get_osfhandle(fd)
            info["handle"] = handle
            info["ftype"] = _winapi.GetFileType(handle)
        except Exception as exc:  # noqa: BLE001 - a diagnostic records, never raises
            info["handle_err"] = repr(exc)
    return info


def _std_handles():
    if sys.platform != "win32":
        return {}
    import _winapi

    out = {}
    for name, which in (
        ("in", _winapi.STD_INPUT_HANDLE),
        ("out", _winapi.STD_OUTPUT_HANDLE),
        ("err", _winapi.STD_ERROR_HANDLE),
    ):
        try:
            handle = _winapi.GetStdHandle(which)
            out[name] = {
                "handle": handle,
                "ftype": _winapi.GetFileType(handle) if handle else None,
            }
        except Exception as exc:  # noqa: BLE001
            out[name] = repr(exc)
    return out


def _streams():
    return {
        name: type(getattr(sys, name, None)).__name__ for name in ("stdin", "stdout", "stderr")
    }


def _capture(config):
    capman = config.pluginmanager.getplugin("capturemanager")
    multi = getattr(capman, "_global_capturing", None)
    out = {}
    for name in ("in_", "out", "err"):
        part = getattr(multi, name, None)
        if part is None:
            continue
        entry = {"save": _fd_info(part.targetfd_save)}
        try:
            entry["tmpfile"] = _fd_info(part.tmpfile.fileno())
        except Exception as exc:  # noqa: BLE001
            entry["tmpfile_err"] = repr(exc)
        out[name] = entry
    return out


def record(stage, **extra):
    path = os.environ.get("DIAG_CHILD_OUT")
    if not path:
        return
    line = {
        "stage": stage,
        "pid": os.getpid(),
        "platform": sys.platform,
        "fds": [_fd_info(fd) for fd in (0, 1, 2)],
        "std_handles": _std_handles(),
        "streams": _streams(),
        **extra,
    }
    data = (json.dumps(line, default=repr) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


record("import")
atexit.register(record, "atexit")


def pytest_configure(config):
    record("configure", capture=_capture(config))


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session):
    record("sessionfinish", capture=_capture(session.config))


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    record("unconfigure", capture=_capture(config))
