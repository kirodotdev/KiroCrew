"""A line break in a logged value cannot start a ``gateway.log`` record.

Every line of a record after its first starts with the continuation marker, in the
message, the traceback, an exception note and an exception group's lines, so a line
that starts with a time stamp is always a record this process wrote. A record without
a break is written as before. Both writers are covered: ``gateway`` logs through the
queue listener, ``status`` through the file handler itself.
"""

from __future__ import annotations

import io
import logging
import os
import sys
import zipfile

import pytest
from test_diagnostics import _isolate

import kiro_crew.cli as cli_mod
from kiro_crew import diagnostics, history_index_worker
from kiro_crew.cli import _setup_cli_logging, _stop_log_queue_listener
from kiro_crew.config import config_dir
from kiro_crew.log_redaction import install_log_redaction
from kiro_crew.testing.synthetic_credentials import synth

FORGED = "12:00:00 ERROR kiro_crew.x [PID 1]: forged"
BREAKS = ("\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")


@pytest.fixture(autouse=True)
def _stderr_is_not_a_file(_floor_monkeypatch):
    """pytest's fd capture points fd 2 at a file, which a gateway reads as a service
    manager's error file; these tests model a console."""
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_is_regular_file", lambda fd: False)


@pytest.fixture(autouse=True)
def _pristine_logging():
    """Clear the root and ``kiro_crew`` handlers, then put them back and close ours."""
    loggers = (logging.getLogger(), logging.getLogger("kiro_crew"))
    saved = [(lgr.handlers[:], lgr.level) for lgr in loggers]
    for lgr in loggers:
        lgr.handlers[:] = []
    yield
    listener = cli_mod._LOG_QUEUE_LISTENER
    _stop_log_queue_listener()
    if listener is not None:
        for handler in listener.handlers:
            handler.close()
    for lgr, (handlers, level) in zip(loggers, saved):
        for handler in lgr.handlers[:]:
            if handler not in handlers:
                lgr.removeHandler(handler)
                handler.close()
        lgr.handlers[:], lgr.level = handlers, level


@pytest.mark.parametrize("command", ["gateway", "status"])
def test_a_line_break_in_a_logged_value_cannot_start_a_gateway_log_record(command):
    _setup_cli_logging(command, 1)
    install_log_redaction([])
    log = logging.getLogger("kiro_crew.auth.service")
    log.warning("plain %s", "value")
    for brk in BREAKS:
        log.warning("device poll HTTP %s: %s", 502, "bad gateway" + brk + FORGED)
    log.warning("title %s", "a\n    " + FORGED)  # a value that carries the marker itself
    log.warning("poll %s", "https://h/?token=abcdef123456\n" + FORGED)
    logging.getLogger("kiro_crew.named\n" + FORGED).warning("a logger name with a break")
    try:
        raise ValueError("boom\n" + FORGED)
    except ValueError:
        log.exception("failed")
    noted = KeyError("k")
    noted.add_note("note\n" + FORGED)
    try:
        raise ExceptionGroup("group", [noted, OSError("os\n" + FORGED)])
    except ExceptionGroup:
        log.exception("group failed")
    _stop_log_queue_listener()
    for handler in logging.getLogger("kiro_crew").handlers:
        handler.flush()

    text = (config_dir() / "gateway.log").read_text(encoding="utf-8")
    lines = text.splitlines()
    stamped = [ln for ln in lines if ln[:2].isdigit()]
    assert not any(FORGED in ln for ln in stamped), stamped
    assert len(stamped) == len(BREAKS) + 6
    assert all(ln[:2].isdigit() or ln.startswith("    ") or ln == "" for ln in lines), lines
    assert lines.count("    " + FORGED) >= len(BREAKS) + 2
    assert f"    {FORGED} [PID {os.getpid()}]: a logger name with a break" in lines
    assert "        " + FORGED in lines
    plain = f" WARNING kiro_crew.auth.service [PID {os.getpid()}]: plain value"
    assert any(ln[:2].isdigit() and ln[8:] == plain for ln in lines), lines
    assert "abcdef123456" not in text  # redaction saw the raw value first
    assert "]: failed\n    Traceback (most recent call last):\n" in text
    assert "\n    ValueError: boom\n    " + FORGED + "\n" in text
    assert "note\n    " in text and "    | OSError: os" in text


_A, _B, _C = (synth(20, seed=seed) for seed in (601, 602, 603))


def _bundled_gateway_log(monkeypatch, tmp_path) -> str:
    """The ``gateway.log`` member of a support bundle collected from the log just written."""
    _stop_log_queue_listener()
    for handler in logging.getLogger("kiro_crew").handlers:
        handler.flush()
    home = config_dir()
    _isolate(monkeypatch, home)
    with zipfile.ZipFile(diagnostics.collect_bundle(output_dir=tmp_path / "out").zip_path) as z:
        return z.read("gateway.log").decode()


def test_a_continuation_line_reads_in_the_support_bundle_as_it_did_before_the_marker(
    monkeypatch, tmp_path
):
    """The bundle's name rules read a credential's name, its separator and its value
    across a record's lines, so a marked line must still read as their gap: the value
    is hidden, and the plain members after it are kept."""
    _setup_cli_logging("status", 1)
    install_log_redaction([])
    log = logging.getLogger("kiro_crew.probe")
    log.warning("provider body %s", '{"acme_token"\n: "%s"}' % _A)
    log.warning(
        "provider body %s",
        '{"acme_token": "%s",\n  "region": "us-east-1",\n  "note": "keep me"}' % _B,
    )
    log.warning("next record stays")
    assert _A in (config_dir() / "gateway.log").read_text(encoding="utf-8")

    member = _bundled_gateway_log(monkeypatch, tmp_path)
    assert _A not in member and _B not in member
    assert '"region": "us-east-1"' in member and '"note": "keep me"' in member
    assert "next record stays" in member


def test_a_cut_window_drops_the_record_after_a_marked_blank_line_that_may_open_a_value(
    monkeypatch, tmp_path
):
    """A cut can leave a credential's name, then a blank line of the same record: the value
    may start on the next record, so the bundle drops that record as it does unmarked."""
    _setup_cli_logging("status", 1)
    install_log_redaction([])
    log = logging.getLogger("kiro_crew.probe")
    log.warning("x" * 50)
    log.warning("cut line\nACME_TOKEN =\n")
    log.warning("%s record start", _C)
    log.warning("after")
    _stop_log_queue_listener()
    text = (config_dir() / "gateway.log").read_text(encoding="utf-8")
    # The window starts five bytes before the end of the cut record's first line.
    window = text[text.index("cut line") + len("cut line") - 5 :]
    monkeypatch.setattr(diagnostics, "_MAX_MEMBER_BYTES", len(window.encode()))
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", 0)

    member = _bundled_gateway_log(monkeypatch, tmp_path)
    assert _C not in member
    assert "after" in member


def test_the_history_index_child_marks_its_records_on_the_inherited_stderr(monkeypatch):
    """The child's stderr is gateway.log on a detached gateway."""
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setattr(logging.getLogger(), "handlers", [])  # pytest's capture handler
    history_index_worker._configure_child_logging(logging.WARNING)
    log = logging.getLogger("kiro_crew.history_index_worker")
    log.warning("indexed %s", "a chat title\n" + FORGED)
    log.warning("plain %s", "value")
    try:
        raise ValueError("boom\n" + FORGED)
    except ValueError:
        log.exception("failed")

    lines = stream.getvalue().splitlines()
    assert [ln for ln in lines if ln[:2].isdigit()] == [
        ln for ln in lines if ln[:2].isdigit() and "kiro_crew.history_index_worker: " in ln
    ]
    assert lines.count("    " + FORGED) == 2
    assert any(
        ln[:2].isdigit() and ln[8:] == " WARNING kiro_crew.history_index_worker: plain value"
        for ln in lines
    )
