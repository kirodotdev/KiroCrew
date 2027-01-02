"""A ``.kiroignore`` that exists but whose guarded read is refused is named in one warning.

The refusal still means "no extra exclusions" (what the walk indexes does not
change); before, it was silent, so the owner could not tell their rules were off.
"""

from __future__ import annotations

import codecs
import logging

import pytest

from kiro_crew.knowledge import kiroignore


def _warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == kiroignore.logger.name and r.levelno >= logging.WARNING
    ]


def test_a_refused_read_warns_once_naming_the_file(tmp_path, monkeypatch, caplog) -> None:
    (tmp_path / ".kiroignore").write_text("build/\n")
    monkeypatch.setattr(kiroignore, "_read_rule_file", lambda path, root: None)
    with caplog.at_level(logging.WARNING, logger=kiroignore.logger.name):
        assert kiroignore.load(tmp_path) is None
        assert kiroignore.load(tmp_path) is None
    (message,) = _warnings(caplog)
    # The path is logged with %r, whose separators differ by platform.
    assert tmp_path.name in message and ".kiroignore" in message and "not applied" in message


def test_a_root_with_no_rule_file_logs_nothing(tmp_path, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger=kiroignore.logger.name):
        assert kiroignore.load(tmp_path) is None
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    "raw",
    [b"build/\n", codecs.BOM_UTF16_LE + "build/\n".encode("utf-16-le")],
    ids=["utf8", "utf16-bom"],
)
def test_a_readable_rule_file_loads_with_no_warning(tmp_path, caplog, raw: bytes) -> None:
    (tmp_path / ".kiroignore").write_bytes(raw)
    with caplog.at_level(logging.WARNING, logger=kiroignore.logger.name):
        rules = kiroignore.load(tmp_path)
    assert rules is not None and rules.is_ignored("build", is_dir=True)
    assert _warnings(caplog) == []


def test_an_oversized_file_keeps_its_one_warning(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(kiroignore, "MAX_FILE_BYTES", 8)
    (tmp_path / ".kiroignore").write_text("build/\n" * 10)
    with caplog.at_level(logging.WARNING, logger=kiroignore.logger.name):
        assert kiroignore.load(tmp_path) is None
    (message,) = _warnings(caplog)
    assert "larger than 8 bytes" in message


def test_the_warned_set_stays_bounded(monkeypatch, tmp_path) -> None:
    from kiro_crew.knowledge import kiroignore

    monkeypatch.setattr(kiroignore, "_REFUSAL_REPORTED_MAX", 3)
    for i in range(10):
        kiroignore._report_refused(tmp_path / f"f{i}" / ".kiroignore")
    assert len(kiroignore._REFUSAL_REPORTED) <= 3
    assert all(isinstance(key, bytes) and len(key) == 16 for key in kiroignore._REFUSAL_REPORTED)


def test_a_size_warning_does_not_silence_a_later_refusal(tmp_path, monkeypatch, caplog) -> None:
    from kiro_crew import hooks

    (tmp_path / ".kiroignore").write_text("build/\n")

    def too_large(*_args, **_kwargs):
        raise hooks.FileTooLargeError("too large")

    with caplog.at_level(logging.WARNING, logger=kiroignore.logger.name):
        monkeypatch.setattr(hooks, "safe_read_file_bytes_nolink", too_large)
        assert kiroignore.load(tmp_path) is None
        # The owner replaces it with a link the guarded read refuses.
        monkeypatch.setattr(kiroignore, "_read_rule_file", lambda path, root: None)
        assert kiroignore.load(tmp_path) is None
    messages = _warnings(caplog)
    assert any("larger than" in m for m in messages)
    assert any("not applied" in m for m in messages)
