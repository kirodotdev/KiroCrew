"""``footprint_probe``'s line reader and frame parser, the two reads every probe step makes.

- ``_read_line`` hands back one newline-terminated line and keeps the rest for the
  next read; a closed pipe or a passed deadline is None, never a partial line. With
  the fabric on it waits through ``platform_compat_fdwait.wait_readable`` (no
  ``select`` fd ceiling), off through ``select`` as on main: both read the same.
- ``_object`` is a frame only when the line is a JSON object.
- With no ``true`` on PATH the probe has no target and builds no argv.
"""

from __future__ import annotations

import os
import time

import pytest

from kiro_crew.mcp_gateway import footprint_probe


@pytest.fixture(params=["off", "on"])
def fabric(request, monkeypatch) -> str:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if request.param == "on" else "0")
    return request.param


@pytest.fixture
def pipe():
    """The read end's descriptor and the write end as a file: a test may close that one,
    and closing it again here never touches a descriptor number reused since."""
    r, w = os.pipe()
    with os.fdopen(w, "wb", buffering=0) as writer:
        yield r, writer
    os.close(r)


def _far() -> float:
    return time.monotonic() + 30  # flake-ok: a deadline no read here reaches


_PIPE_WAIT_LINUX_ONLY = pytest.mark.skipif(
    os.name == "nt",
    reason="pipes are not selectable on Windows; the probe itself runs on Linux only",
)


@_PIPE_WAIT_LINUX_ONLY
def test_two_lines_in_one_write_are_read_one_at_a_time(fabric, pipe) -> None:
    r, w = pipe
    w.write(b'{"a":1}\n{"b":2}\n')
    buf = bytearray()
    assert footprint_probe._read_line(r, _far(), buf) == b'{"a":1}'
    assert footprint_probe._read_line(r, _far(), buf) == b'{"b":2}'
    assert buf == bytearray()


@_PIPE_WAIT_LINUX_ONLY
def test_a_closed_pipe_before_the_newline_is_no_line(fabric, pipe) -> None:
    r, w = pipe
    w.write(b'{"partial":')
    w.close()
    assert footprint_probe._read_line(r, _far(), bytearray()) is None


def test_a_passed_deadline_reads_nothing(fabric, pipe) -> None:
    r, w = pipe
    w.write(b"ready\n")
    buf = bytearray()
    assert footprint_probe._read_line(r, time.monotonic() - 1, buf) is None
    assert buf == bytearray(), "a read ran past its deadline"


@pytest.mark.parametrize(
    ("line", "frame"),
    [
        (None, None),
        (b"not json", None),
        (b"[1, 2]", None),
        (b'"text"', None),
        (b'{"type":"register"}', {"type": "register"}),
    ],
)
def test_only_a_json_object_is_a_frame(line, frame) -> None:
    assert footprint_probe._object(line) == frame


def test_no_true_on_path_means_no_probe_argv(monkeypatch) -> None:
    monkeypatch.setattr(footprint_probe.shutil, "which", lambda name: None)
    assert footprint_probe._probe_argv("/run/kc-test/gatewayd.sock") is None


@_PIPE_WAIT_LINUX_ONLY
def test_a_closed_pipe_is_read_once_not_polled_until_the_deadline(
    fabric, pipe, monkeypatch
) -> None:
    """EOF ends the read at once. Without that, the loop would read b"" over and over
    until the deadline, which a bounded read count shows without waiting for it."""
    r, w = pipe
    w.close()
    reads: list[int] = []
    real_read = os.read

    def counting_read(fd, n):
        if fd == r:  # only this pipe: another thread's read is not the loop's
            reads.append(fd)
            assert len(reads) <= 2, "the read loop kept reading a closed pipe"
        return real_read(fd, n)

    monkeypatch.setattr(footprint_probe.os, "read", counting_read)
    assert footprint_probe._read_line(r, _far(), bytearray()) is None
    assert reads == [r]


@_PIPE_WAIT_LINUX_ONLY
def test_the_wait_is_select_off_and_wait_readable_on(fabric, pipe, monkeypatch) -> None:
    from kiro_crew import platform_compat_fdwait

    r, w = pipe
    w.write(b"x\n")
    waited: list[str] = []
    real_wait, real_select = platform_compat_fdwait.wait_readable, footprint_probe.select.select

    def spy_wait(fds, timeout):
        waited.append("wait_readable")
        return real_wait(fds, timeout)

    def spy_select(rl, wl, xl, timeout):
        waited.append("select")
        return real_select(rl, wl, xl, timeout)

    monkeypatch.setattr(platform_compat_fdwait, "wait_readable", spy_wait)
    monkeypatch.setattr(footprint_probe.select, "select", spy_select)
    assert footprint_probe._read_line(r, _far(), bytearray()) == b"x"
    # On, ``wait_readable`` is first (below 1024 it hands on to ``select`` itself).
    assert waited[0] == ("wait_readable" if fabric == "on" else "select")
    assert ("wait_readable" in waited) == (fabric == "on")
