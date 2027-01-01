"""A config file that is not UTF-8 is reported once, by line and with a fix."""

from __future__ import annotations

import codecs
import logging
from pathlib import Path

import pytest

from kiro_crew import history_index_worker
from kiro_crew.agent import CrewConfigUnreadable, _load_crew_config, _load_json
from kiro_crew.cli_logging import _setup_cli_logging, _stop_log_queue_listener
from kiro_crew.config import live, loosening_provenance, syntax_report
from kiro_crew.config.loader import (
    ConfigReadError,
    KiroCrewConfig,
    config_local_path,
    config_path,
    read_config_for_update,
)
from kiro_crew.notifications import config_syntax_note

NOT_UTF8 = b'{\n  "agent": {},\n  "secret": "caf\xe9"\n}\n'
AT = "is not UTF-8 text at line 3, column 17."
RAW = ("codec", "0xe9", "UnicodeDecodeError", "caf", "secret")


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    # The host's sandbox verdict decides whether an endorsed copy is served; pin it off.
    _floor_monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: False)


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["plain", "bom"])
@pytest.mark.parametrize("line_end", [b"\n", b"\r\n", b"\r"], ids=["lf", "crlf", "cr"])
def test_the_report_names_the_line_and_the_fix_and_quotes_nothing(
    bom: bytes, line_end: bytes
) -> None:
    config_path().write_bytes(bom + NOT_UTF8.replace(b"\n", line_end))

    (err,) = syntax_report.find_config_syntax_errors()

    text = err.explain()
    assert f"{config_path()} {AT}" in text
    assert "running on default settings" in text
    assert "choose UTF-8 as the encoding" in text
    assert not [word for word in RAW if word in text]
    # The refused save's fields describe a JSON position, which this file has none of.
    assert syntax_report.config_unreadable_fields() == {"path": str(config_path())}


def test_the_note_title_says_which_files_are_not_utf8() -> None:
    config_path().write_bytes(NOT_UTF8)
    config_local_path().write_bytes(NOT_UTF8)
    base, local = syntax_report.find_config_syntax_errors()
    config_local_path().write_text("{", encoding="utf-8")
    _, broken = syntax_report.find_config_syntax_errors()

    title = config_syntax_note._title
    assert title([base]) == "config.json is not UTF-8 text and is ignored"
    assert title([base, local]) == (
        "config.json and config.local.json are not UTF-8 text and are ignored"
    )
    assert title([base, broken]) == (
        "config.json and config.local.json cannot be read and are ignored"
    )


def test_all_readers_together_log_each_file_once(caplog: pytest.LogCaptureFixture) -> None:
    config_path().write_bytes(NOT_UTF8)
    config_local_path().write_bytes(NOT_UTF8)

    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            KiroCrewConfig.load()
            assert _load_json(config_path()) == {}
            # A spec is never built from a file it could not read.
            with pytest.raises(CrewConfigUnreadable):
                _load_crew_config(config_path())

    readers = ("kiro_crew.config.loader", "kiro_crew.agent")
    logged = [r.getMessage() for r in caplog.records if r.name in readers]
    (base,) = [text for text in logged if str(config_path()) in text]
    (local,) = [text for text in logged if str(config_local_path()) in text]
    assert f"{config_path()} {AT}" in base and f"{config_local_path()} {AT}" in local
    assert "default" not in base + local, "the loader cannot know which settings are in effect"
    assert not [word for word in RAW if word in base + local]


def test_a_refused_save_and_the_live_watcher_name_the_line() -> None:
    config_path().write_bytes(NOT_UTF8)

    with pytest.raises(ConfigReadError) as refused:
        read_config_for_update()
    (tear,) = live.ConfigWatch._document_tear()

    for text in (str(refused.value), tear):
        assert f"{config_path()} {AT} To fix it: " in text
        assert not [word for word in RAW if word in text]


WIDE = '{\n  "secret": "café"\n}\n'


@pytest.mark.parametrize(
    "raw",
    [
        codecs.BOM_UTF16_LE + WIDE.encode("utf-16-le"),
        codecs.BOM_UTF16_BE + WIDE.encode("utf-16-be"),
    ],
    ids=["utf16le", "utf16be"],
)
@pytest.mark.parametrize("overlay", [False, True], ids=["config", "local"])
def test_a_file_saved_as_utf16_is_named_as_utf16_everywhere(
    caplog: pytest.LogCaptureFixture, raw: bytes, overlay: bool
) -> None:
    path = config_local_path() if overlay else config_path()
    path.write_bytes(raw)

    with caplog.at_level(logging.WARNING):
        KiroCrewConfig.load()
    (logged,) = [r.getMessage() for r in caplog.records if str(path) in r.getMessage()]
    (found,) = syntax_report.find_config_syntax_errors()
    texts = [logged, found.explain()]
    if not overlay:
        with pytest.raises(ConfigReadError) as refused:
            read_config_for_update()
        texts += [str(refused.value), *live.ConfigWatch._document_tear()]

    for text in texts:
        assert f"{path} is not UTF-8 text at line 1, column 1: it is saved as UTF-16." in text
        assert "choose UTF-8 as the encoding" in text
        assert "check the character there" not in text
        assert not [word for word in (*RAW, "0xff", "0xfe") if word in text]
    assert path.read_bytes() == raw


def _log_a_failed_boot_step() -> None:
    try:
        read_config_for_update()
    except ConfigReadError:
        logging.getLogger("kiro_crew.boot").warning("boot step failed", exc_info=True)


@pytest.fixture
def terminal(_floor_monkeypatch: pytest.MonkeyPatch):
    """A foreground command's logging on stderr, with every handler put back after."""
    loggers = (logging.getLogger(), logging.getLogger("kiro_crew"))
    saved = [(lgr, lgr.level, list(lgr.handlers)) for lgr in loggers]
    factory = logging.getLogRecordFactory()
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    # pytest's own root handlers make the real basicConfig a no-op.
    _floor_monkeypatch.setattr(
        logging, "basicConfig", lambda **_kw: loggers[0].addHandler(logging.StreamHandler())
    )
    try:
        yield
    finally:
        _stop_log_queue_listener()
        for lgr, level, handlers in saved:
            for handler in lgr.handlers:
                if handler not in handlers:
                    handler.close()
            lgr.handlers = handlers
            lgr.setLevel(level)
        logging.setLogRecordFactory(factory)


def _start_report() -> None:
    config_syntax_note.report_to_terminal(syntax_report.find_config_syntax_errors())


@pytest.mark.parametrize(("command", "verbose"), [("gateway", 0), ("gateway", 1), ("cron", 0)])
@pytest.mark.usefixtures("terminal")
def test_the_terminal_gets_one_notice_and_every_other_failure(
    capsys: pytest.CaptureFixture[str], command: str, verbose: int
) -> None:
    config_path().write_bytes(NOT_UTF8)

    _setup_cli_logging(command, verbose)
    KiroCrewConfig.load()
    _log_a_failed_boot_step()
    if command == "gateway":
        _start_report()
    _stop_log_queue_listener()

    console = capsys.readouterr().err
    quiet = (command, verbose) == ("gateway", 0)
    assert console.count("Failed to load config: ") == (not quiet)
    assert "boot step failed" in console
    if quiet:
        assert console.count(f"WARNING: {config_path()} {AT}\n") == 1
        assert console.count(AT) == 1 and "Traceback" not in console
    assert ("then restart Kiro Crew" in console) is (command == "gateway")
    log = (config_path().parent / "gateway.log").read_text(encoding="utf-8")
    assert "boot step failed\n    | Traceback (" in log
    assert log.count("then restart Kiro Crew") == (command == "gateway")


@pytest.mark.asyncio
@pytest.mark.usefixtures("terminal")
async def test_a_file_that_breaks_later_keeps_the_settings_and_the_terminal_says_so_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _setup_cli_logging("gateway", 0)
    watch = live.ConfigWatch()
    watch.prime(KiroCrewConfig.load())
    config_path().write_bytes(NOT_UTF8)
    await watch.refresh_now()
    _stop_log_queue_listener()

    console = capsys.readouterr().err
    assert console.count(AT) == 1 and "keeping the previous settings" in console
    assert "default" not in console


@pytest.mark.asyncio
@pytest.mark.usefixtures("terminal")
async def test_the_watcher_repeats_no_start_report_but_says_what_is_new(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path().write_bytes(NOT_UTF8)
    _setup_cli_logging("gateway", 0)
    watch = live.watch()
    watch.prime(KiroCrewConfig.load())
    _start_report()
    await watch.refresh_now()  # the tear it booted on, already on the terminal
    config_path().write_bytes(b"\n" + NOT_UTF8)
    await watch.refresh_now()  # another place
    config_path().write_text("{}", encoding="utf-8")
    await watch.refresh_now()
    config_path().write_bytes(NOT_UTF8)
    await watch.refresh_now()  # the first place again, with settings in force
    _stop_log_queue_listener()

    console = capsys.readouterr().err
    said = [line for line in console.splitlines() if "is not UTF-8 text at line" in line]
    assert [AT in line for line in said] == [True, False, True]
    assert ["keeping the previous" in line for line in said] == [False, True, True]
    log = (config_path().parent / "gateway.log").read_text(encoding="utf-8")
    assert log.count("keeping the previous settings") == 3


@pytest.mark.usefixtures("terminal")
def test_the_index_child_leaves_the_notice_to_the_gateway(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path().write_bytes(NOT_UTF8)

    logging.getLogger().handlers = []  # a spawned child inherits none
    history_index_worker._configure_child_logging(logging.WARNING)
    KiroCrewConfig.load()
    _log_a_failed_boot_step()

    console = capsys.readouterr().err
    assert "Failed to load config: " not in console
    assert "boot step failed" in console
