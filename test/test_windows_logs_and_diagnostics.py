"""Windows log reads and config-only diagnostics must not promise runtime health."""

import argparse
import codecs
import io
import logging.handlers
import os
import random
import sys
from collections import deque
from types import SimpleNamespace

import pytest
from _clock_isolation import assert_clock_is_private

from kiro_crew import cli_doctor, cli_server, platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.service.common import Platform
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def windows_log(monkeypatch, tmp_path):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(cli_server, "current_platform", lambda: Platform.UNSUPPORTED)
    monkeypatch.setattr(cli_server, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        cli_server, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: None)
    )

    def forbidden(*args):
        raise AssertionError("Windows logs must not exec tail")

    monkeypatch.setattr(cli_server.os, "execvp", forbidden)
    return tmp_path / "gateway.log"


def test_windows_logs_read_utf8_tail_without_external_binary(windows_log, capsys):
    windows_log.write_text("first\nsecond\n日本語 👻\nlast\n", encoding="utf-8")
    cli_server._logs_cmd(argparse.Namespace(lines=2, follow=False))
    assert capsys.readouterr().out == "日本語 👻\nlast\n"


def test_windows_empty_log_succeeds(windows_log, capsys):
    windows_log.write_text("", encoding="utf-8")
    cli_server._logs_cmd(argparse.Namespace(lines=2, follow=False))
    assert capsys.readouterr().out == ""


def _pin_sleep(monkeypatch, tick) -> ManualClock:
    """Give only the ``cli_server`` family a clock whose sleep is ``tick``.

    The clock is installed on the facade's own ``time`` binding, which the mirror
    passes to every owner, and ``tick`` replaces the sleep of that private stand-in.
    The binding IS the stdlib module, so patching ``cli_server.time.sleep`` would
    hand ``tick`` (and the ``KeyboardInterrupt`` it raises) to every other thread
    that sleeps in the worker.
    """
    clock = ManualClock(monotonic_start=0.0)
    clock.install(monkeypatch, cli_server)
    monkeypatch.setattr(clock.as_time_module(), "sleep", tick)
    return clock


def test_another_thread_keeps_the_real_sleep_and_clock(monkeypatch):
    def tick(_seconds):
        raise KeyboardInterrupt

    clock = _pin_sleep(monkeypatch, tick)
    assert cli_server.time.sleep is tick
    assert_clock_is_private(clock, cli_server)


def test_windows_follow_reads_appended_lines_and_stops(windows_log, monkeypatch, capsys):
    # The first poll can transiently fail to open the log (a Windows
    # CreateFileW window or a rotation rename both raise FileNotFoundError and
    # are swallowed while following), so the tick must wait until follow has
    # observably consumed the pre-existing content before appending. Appending
    # on a fixed tick count races that window and loses the pre-existing line.
    windows_log.write_text("initial\n", encoding="utf-8")
    # Read what follow has emitted through capsys instead of swapping
    # sys.stdout: monkeypatch's undo can outlive capsys's buffer, leaving a
    # closed CaptureIO in sys.stdout for every later writer in the process.
    emitted = ""
    state = {"ticks": 0, "appended": False}

    def tick(_seconds):
        nonlocal emitted
        state["ticks"] += 1
        if state["ticks"] > 1000:  # monkeypatched sleep: zero wall-clock cost
            raise AssertionError("follow never emitted the pre-existing content")
        emitted += capsys.readouterr().out
        if "initial" not in emitted:
            return
        if not state["appended"]:
            state["appended"] = True
            with windows_log.open("a", encoding="utf-8") as log:
                log.write("appended\n")
            return
        raise KeyboardInterrupt

    _pin_sleep(monkeypatch, tick)
    cli_server._logs_cmd(argparse.Namespace(lines=1, follow=True))
    emitted += capsys.readouterr().out
    assert emitted == "initial\nappended\n"


@pytest.mark.parametrize("system", ["Windows", "Darwin"])
def test_doctor_routing_config_is_not_a_verified_session(system, monkeypatch, capsys):
    monkeypatch.setattr(cli_doctor._plat, "system", lambda: system)
    cfg = SimpleNamespace(
        mcp_gateway=SimpleNamespace(stub_servers=cli_doctor._STRICT_IDENTITY_SERVERS)
    )
    cli_doctor._doctor_strict_identity(cfg)
    output = capsys.readouterr().out
    assert "configured" in output
    assert "not verified" in output
    assert "✅" not in output


def test_doctor_mcp_success_names_its_probe_scope(tmp_path, monkeypatch, capsys):
    import json

    names = cli_doctor._MANAGED_MCPS
    refs = ["@" + name for name in names]
    spec = tmp_path / "agent.json"
    spec.write_text(
        json.dumps(
            {
                "mcpServers": {name: {"command": "probe"} for name in names},
                "tools": refs,
                "allowedTools": refs,
            }
        ),
        encoding="utf-8",
    )

    async def probe(info):
        info.status = "ok"
        info.tools = [{"name": "example"}]
        return info

    monkeypatch.setattr(cli_doctor, "probe_server", probe)
    monkeypatch.setattr(cli_doctor, "warm_backend", lambda: None)
    cli_doctor._doctor_mcp_tools(spec, [], gated_off=frozenset())
    output = capsys.readouterr().out
    assert "host probe" in output
    assert "session tool loading is not verified" in output


def test_windows_follow_handles_truncation(windows_log, monkeypatch, capsys):
    windows_log.write_text("a longer initial line\n", encoding="utf-8")
    waits = []

    def tick(_seconds):
        waits.append(1)
        if len(waits) == 1:
            windows_log.write_text("new\n", encoding="utf-8")
        elif len(waits) == 3:
            raise KeyboardInterrupt

    _pin_sleep(monkeypatch, tick)
    cli_server._logs_cmd(argparse.Namespace(lines=1, follow=True))
    assert capsys.readouterr().out == "a longer initial line\nnew\n"


@pytest.mark.parametrize("during_read", [False, True], ids=["between-polls", "reader-open"])
def test_follow_allows_real_writer_rollover(windows_log, monkeypatch, capsys, during_read):
    """Rotation must persist records even when it races an open read handle."""
    handler = logging.handlers.RotatingFileHandler(
        windows_log, maxBytes=32, backupCount=1, encoding="utf-8"
    )
    logger = logging.Logger("isolated-rotation-test", level=logging.INFO)
    logger.addHandler(handler)
    errors = []
    monkeypatch.setattr(handler, "handleError", errors.append)
    opens = []
    real_open = platform_compat.open_file_for_shared_read

    def rotate():
        # The seed fills the file; these two short records fit in one new file.
        logger.info("after-1")
        logger.info("after-2")

    def read_open(path):
        fd = real_open(path)
        opens.append(fd)
        if during_read and len(opens) == 2:
            rotate()
        return fd

    monkeypatch.setattr(platform_compat, "open_file_for_shared_read", read_open)
    emitted = ""
    ticks = []

    # Stop on what follow has emitted, not on a tick count: an exact count is
    # passed by for good if one tick goes missing, and follow then polls until
    # the per-test timeout. The cap bounds the wait at zero wall-clock cost,
    # because sleep is the monkeypatched tick.
    def tick(_seconds):
        nonlocal emitted
        ticks.append(1)
        if len(ticks) > 1000:
            raise AssertionError(f"follow never emitted the rollover: {emitted!r}")
        if not during_read and len(ticks) == 1:
            rotate()
        emitted += capsys.readouterr().out
        if "after-2\n" in emitted:
            raise KeyboardInterrupt

    _pin_sleep(monkeypatch, tick)
    try:
        logger.info("x" * 30)
        cli_server._tail_log_file(windows_log, 1, True)
    finally:
        handler.close()
    emitted += capsys.readouterr().out
    assert not errors
    assert windows_log.read_text(encoding="utf-8") == "after-1\nafter-2\n"
    assert emitted == "x" * 30 + "\nafter-1\nafter-2\n"


@pytest.mark.parametrize("replacement", ["new\n", "a much longer replacement than the seed\n"])
def test_follow_replacement_identity(windows_log, monkeypatch, capsys, replacement):
    windows_log.write_text("seed\n", encoding="utf-8")
    ticks = []

    def tick(_seconds):
        ticks.append(1)
        if len(ticks) == 1:
            windows_log.rename(windows_log.with_suffix(".log.1"))
            windows_log.write_text(replacement, encoding="utf-8")
        else:
            raise KeyboardInterrupt

    _pin_sleep(monkeypatch, tick)
    cli_server._tail_log_file(windows_log, 1, True)
    assert capsys.readouterr().out == "seed\n" + replacement


def test_follow_missing_path_during_rotation(windows_log, monkeypatch, capsys):
    windows_log.write_text("seed\n", encoding="utf-8")
    ticks = []

    def tick(_seconds):
        ticks.append(1)
        if len(ticks) == 1:
            windows_log.rename(windows_log.with_suffix(".log.1"))
        elif len(ticks) == 2:
            windows_log.write_text("resumed\n", encoding="utf-8")
        else:
            raise KeyboardInterrupt

    _pin_sleep(monkeypatch, tick)
    cli_server._tail_log_file(windows_log, 1, True)
    assert capsys.readouterr().out == "seed\nresumed\n"


@pytest.mark.parametrize("parts", [(b"\xf0\x9f", b"\x91\xbb\n"), (b"line\r", b"\n")])
def test_follow_split_utf8_and_crlf(windows_log, monkeypatch, capsys, parts):
    windows_log.write_bytes(b"")
    writes = iter(parts)

    def tick(_seconds):
        data = next(writes, None)
        if data is None:
            raise KeyboardInterrupt
        with windows_log.open("ab") as log:
            log.write(data)

    _pin_sleep(monkeypatch, tick)
    cli_server._tail_log_file(windows_log, 1, True)
    assert capsys.readouterr().out == b"".join(parts).decode("utf-8").replace("\r\n", "\n")


def test_nonfollow_flushes_incomplete_utf8(windows_log, capsys):
    windows_log.write_bytes(b"line\n\xf0\x9f")
    cli_server._tail_log_file(windows_log, 2, False)
    assert capsys.readouterr().out == "line\n\ufffd"


def test_no_data_polls_close_read_descriptors(windows_log, monkeypatch):
    windows_log.write_bytes(b"")
    real_open = platform_compat.open_file_for_shared_read
    descriptors = []

    def read_open(path):
        fd = real_open(path)
        descriptors.append(fd)
        return fd

    def tick(_seconds):
        with pytest.raises(OSError):
            os.fstat(descriptors[-1])
        if len(descriptors) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(platform_compat, "open_file_for_shared_read", read_open)
    _pin_sleep(monkeypatch, tick)
    cli_server._tail_log_file(windows_log, 1, True)
    assert len(descriptors) == 3


def test_tail_zero_initial_lines(windows_log, capsys):
    windows_log.write_text("a\nb\n", encoding="utf-8")
    cli_server._tail_log_file(windows_log, 0, False)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("error", [FileNotFoundError("rotating"), PermissionError("unreadable")])
def test_logs_read_failure_has_guidance(windows_log, monkeypatch, capsys, error):
    windows_log.write_text("seed\n", encoding="utf-8")

    def cannot_open(_path):
        raise error

    monkeypatch.setattr(platform_compat, "open_file_for_shared_read", cannot_open)
    with pytest.raises(SystemExit) as result:
        cli_server._logs_cmd(argparse.Namespace(lines=1, follow=False))
    assert result.value.code == 1
    output = capsys.readouterr()
    assert "Unable to read gateway log" in output.err
    assert "kirocrew logs" in output.err
    assert "Traceback" not in output.err


# What a log line can quote from another process: a bell, an 8-bit CSI, a window title,
# a backspace, a NUL, a form feed, a DEL and a C1 control, around a bold code that stays.
_QUOTED = "run\x1b[1mBOLD\x1b[0m\x07 and \x9b2J8-bit \x1b]0;title\x07a\x08b\x00\x0c\x7f \x85end\n"


@pytest.mark.parametrize("follow", [False, True])
def test_logs_drop_terminal_codes_other_than_colour(windows_log, monkeypatch, capsys, follow):
    windows_log.write_text(_QUOTED + "\x1b[31mred\x1b[0m\ttab \ufffd\n", encoding="utf-8")

    def tick(_seconds):
        raise KeyboardInterrupt

    _pin_sleep(monkeypatch, tick)
    cli_server._logs_cmd(argparse.Namespace(lines=5, follow=follow))
    assert capsys.readouterr().out == (
        "run\x1b[1mBOLD\x1b[0m and 8-bit b end\n\x1b[31mred\x1b[0m\ttab \ufffd\n"
    )


def _follow_polls(windows_log, monkeypatch, capsys, start, steps, lines=1, tails=None):
    """What each reader writes in follow mode, one entry per poll, as *steps* change the log.

    The log holds *start* at the first read. A step is ``(kind, data)``: ``append`` adds
    to the file, ``truncate`` rewrites it in place, ``replace`` rotates to a new file and
    ``remove`` rotates and leaves none. *tails* defaults to ``_tail_log_file`` alone.
    """
    polls: list[str] = []
    todo = iter(steps)

    def tick(_seconds):
        polls.append(capsys.readouterr().out)
        kind, data = next(todo, ("stop", b""))
        if kind == "stop":
            raise KeyboardInterrupt
        if kind in ("replace", "remove") and windows_log.exists():
            replace_with_retry(windows_log, windows_log.with_suffix(f".log.{len(polls)}"))
        if kind != "remove":
            with windows_log.open("wb" if kind == "truncate" else "ab") as log:
                log.write(data)

    _pin_sleep(monkeypatch, tick)
    runs = []
    for tail in tails or [cli_server._tail_log_file]:
        polls, todo = [], iter(steps)
        windows_log.unlink(missing_ok=True)
        windows_log.write_bytes(start)
        tail(windows_log, lines, True)
        runs.append(polls)
    return runs


@pytest.mark.parametrize(
    ("parts", "shown"),
    [
        ((b"a\x1b]0;ti", b"tle\x07b\n"), ["a", "b\n"]),
        ((b"a\x1b", b"[2Jb\n"), ["a", "b\n"]),
        ((b"a\x1b[", b"2", b"Jb\n"), ["a", "", "b\n"]),
        ((b"a\xc2", b"\x9b2Jb\n"), ["a", "b\n"]),
        ((b"a\xc2\x9b2", b"Jb\n"), ["a", "b\n"]),
        ((b"a\x1bP1;2", b"payload\x1b\\b\n"), ["a", "b\n"]),
        ((b"a", b"\x08b\n"), ["a", "b\n"]),
        # A colour code cut by a read is written whole by the read that ends it.
        ((b"a\x1b[3", b"1mred\x1b[0m\n"), ["a", "\x1b[31mred\x1b[0m\n"]),
        # A code ends at its line's end at the latest, so the next line is not held.
        ((b"a\x1b]0;ti", b"\nnext\n"), ["a", "\nnext\n"]),
    ],
)
def test_follow_drops_a_code_split_across_reads(windows_log, monkeypatch, capsys, parts, shown):
    steps = [("append", part) for part in parts[1:]]
    assert _follow_polls(windows_log, monkeypatch, capsys, parts[0], steps) == [shown]


@pytest.mark.parametrize(
    ("kind", "first_line"),
    [("replace", "title new line\n"), ("truncate", "title new line\n"), ("append", "\n")],
    ids=["rotated", "truncated", "same-file"],
)
def test_follow_half_code_stops_at_a_new_file(windows_log, monkeypatch, capsys, kind, first_line):
    """A code the old file never finished takes no text of a new file the reader sees."""
    old, new = b"old line \x1b]0;half", b"title new line\n"
    assert len(new) < len(old)  # the reader sees a rewrite in place only by a shorter file
    steps = [(kind, new), ("append", b"last \x1b[3")]
    polls = _follow_polls(windows_log, monkeypatch, capsys, old, steps)
    assert polls == [["old line ", first_line, "last "]]


def test_nonfollow_drops_a_half_code_at_the_end(windows_log, capsys):
    windows_log.write_bytes(b"line\nlast \x1b[3")
    cli_server._tail_log_file(windows_log, 2, False)
    assert capsys.readouterr().out == "line\nlast "


def _tail_before_filter(path, lines, follow):
    """``_tail_log_file`` as it was before it filtered: what a log with no code must print."""
    identity = None
    offset = 0
    first = True
    decoder = io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder("utf-8")(errors="replace"), translate=True
    )
    try:
        while True:
            try:
                fd = platform_compat.open_file_for_shared_read(path)
            except FileNotFoundError:
                if not follow:
                    raise
            else:
                with os.fdopen(fd, "rb") as log:
                    info = os.fstat(log.fileno())
                    current_identity = (info.st_dev, info.st_ino)
                    if current_identity != identity or info.st_size < offset:
                        offset = 0
                        decoder.reset()
                    if first:
                        data = b"".join(deque(log, maxlen=abs(lines)))
                        first = False
                    else:
                        log.seek(offset)
                        data = log.read()
                    offset = log.tell()
                    identity = current_identity
                sys.stdout.write(decoder.decode(data, final=not follow))
                sys.stdout.flush()
            if not follow:
                return
            cli_server.time.sleep(0.2)
    except KeyboardInterrupt:
        return


# Text with no control code: plain words, a tab, wide, astral, combining and invisible
# characters, every newline form, a byte that is not UTF-8 and no newline at the end.
_PLAIN = (
    "12:00:01 INFO gateway [PID 7]: started\n"
    "tab\there [0m ]0;title 2J ~ \\ ^ _ `\r\n"
    "日本語 👻 e\u0301 \u200b\u00ad\ufeff\u2028 \ufffd\rlone CR above\n"
).encode() + b"bad byte \xff here\n\nno newline at the end"
_COLOUR = b"\x1b[1;31mred\x1b[0m \x1b[38;5;208morange\x1b[m\n"


def _steps(seed):
    """The first read and the steps after it: ``_PLAIN`` cut at seeded byte offsets.

    The cuts split words, CRLF and UTF-8 characters; whole colour codes, a rotation, a
    gap with no file and a truncation come between the pieces.
    """
    rng = random.Random(seed)
    at = sorted(rng.sample(range(1, len(_PLAIN)), rng.randint(2, 7)))
    pieces = [_PLAIN[a:b] for a, b in zip([0, *at], [*at, len(_PLAIN)], strict=True)]
    steps = [("append", piece) for piece in pieces[1:]]
    for extra in (
        ("append", _COLOUR),
        ("replace", b"rotated in\n" + _COLOUR),
        ("remove", b""),
        ("truncate", b"cut\n"),
    ):
        steps.insert(rng.randint(0, len(steps)), extra)
    return pieces[0], steps


@pytest.mark.parametrize("seed", range(24))
def test_follow_prints_text_without_a_code_as_before(windows_log, monkeypatch, capsys, seed):
    """Same text in the same poll as the unfiltered reader, whatever the reads split."""
    start, steps = _steps(seed)
    tails = [_tail_before_filter, cli_server._tail_log_file]
    before, after = _follow_polls(windows_log, monkeypatch, capsys, start, steps, seed % 4, tails)
    assert after == before
    assert len(before) == len(steps) + 1


@pytest.mark.parametrize("lines", [0, 1, 2, 50])
def test_nonfollow_prints_text_without_a_code_as_before(windows_log, capsys, lines):
    windows_log.write_bytes(_PLAIN + _COLOUR)
    _tail_before_filter(windows_log, lines, False)
    before = capsys.readouterr().out
    cli_server._tail_log_file(windows_log, lines, False)
    assert capsys.readouterr().out == before
    assert (before == "") == (lines == 0)


def test_follow_half_code_ends_in_the_first_line_of_an_unseen_rewrite(
    windows_log, monkeypatch, capsys
):
    """A rewrite in place that leaves the file no shorter reads as an append, as before.

    The read goes on from the old offset, so ``NEW`` is lost with and without the filter.
    The held escape then takes its own tail (``T``) and no more: after that line's end
    the filtered reader writes what the unfiltered one writes.
    """
    old, new = b"xy\x1b", b"NEWTEXT line\n"
    assert len(new) >= len(old)
    steps = [("truncate", new), ("append", b"next line\n")]
    tails = [_tail_before_filter, cli_server._tail_log_file]
    before, after = _follow_polls(windows_log, monkeypatch, capsys, old, steps, 1, tails)
    assert before == ["xy\x1b", "TEXT line\n", "next line\n"]
    assert after == ["xy", "EXT line\n", "next line\n"]
