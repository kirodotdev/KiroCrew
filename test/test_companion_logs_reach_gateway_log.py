"""An admitted companion's own log records reach ``gateway.log`` at the configured level.

``_setup_cli_logging`` gates and routes records at the ``kiro_crew`` logger: the level
is set there, a foreground process hangs the ``gateway.log`` handler there, and the
runtime ``agent.log_level`` applier moves that logger. A companion logs under its own
package (``kirocrew_amazon``), so discovery makes that package's logger a child of
``kiro_crew``. These tests drive the real discovery path and read the real file.
"""

from __future__ import annotations

import io
import logging
from typing import Any, Iterator

import pytest

import kiro_crew.cli as cli_mod
from kiro_crew.cli import _setup_cli_logging, _stop_log_queue_listener
from kiro_crew.config import KiroCrewConfig, config_dir
from kiro_crew.dashboard.handlers.updates_streams import apply_log_level
from kiro_crew.platform.admission import MODE_OPEN, AdmissionPolicy, PluginManifest
from kiro_crew.platform.context import PROFILE_ENTERPRISE
from kiro_crew.platform.discovery import PLUGIN_GROUP, discover_companion_context

COMPANION = "kc_fake_edition_logs"


class _EntryPoint:
    name = "fake-edition"
    group = PLUGIN_GROUP

    def __init__(self, value: str, on_load: Any = None) -> None:
        self.value = value
        self._on_load = on_load

    def load(self) -> Any:
        if self._on_load is not None:
            self._on_load()
        return lambda _cfg: object()


@pytest.fixture(autouse=True)
def _logging_state(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clear and restore the loggers these tests rewire, the companion's parent included."""
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_is_regular_file", lambda fd: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.platform.admission._read_plugin_manifest",
        lambda ep: PluginManifest(name=ep.name, publisher="p13n", version="1"),
    )
    names = ("", "kiro_crew", COMPANION, "kc_unrelated_lib")
    saved = {
        n: (lg.handlers[:], lg.level, lg.parent) for n in names for lg in [logging.getLogger(n)]
    }
    for n in ("", "kiro_crew"):
        logging.getLogger(n).handlers[:] = []
    yield
    listener = cli_mod._LOG_QUEUE_LISTENER
    _stop_log_queue_listener()
    if listener is not None:
        for handler in listener.handlers:
            handler.close()
    for n, (handlers, level, parent) in saved.items():
        lg = logging.getLogger(n)
        for handler in lg.handlers[:]:
            if handler not in handlers:
                lg.removeHandler(handler)
                handler.close()
        lg.handlers[:] = handlers
        if n:
            lg.parent = parent
        lg.setLevel(level)


def _discover(value: str = f"{COMPANION}.compose:build", on_load: Any = None) -> None:
    discover_companion_context(
        PROFILE_ENTERPRISE,
        None,  # type: ignore[arg-type]
        policy=AdmissionPolicy(mode=MODE_OPEN),
        entry_points=[_EntryPoint(value, on_load)],  # type: ignore[list-item]
    )


def _gateway_log() -> str:
    _stop_log_queue_listener()  # deterministic drain to disk
    return (config_dir() / "gateway.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("detached", [False, True], ids=["foreground", "detached"])
def test_companion_info_lands_once_at_the_configured_level(monkeypatch, detached):
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: detached)
    monkeypatch.setattr("kiro_crew.cli._redirect_fds_to", lambda path: None)
    _setup_cli_logging("gateway", 1)  # -v: INFO
    _discover()
    logging.getLogger(f"{COMPANION}.feature_apps.tunnel").info("edition-info-sentinel")
    logging.getLogger(f"{COMPANION}.feature_apps.tunnel").debug("edition-debug-sentinel")
    logging.getLogger("kc_unrelated_lib").info("unrelated-info-sentinel")
    text = _gateway_log()
    assert text.count("edition-info-sentinel") == 1
    assert "edition-debug-sentinel" not in text
    # A logger outside the entry point's package keeps the root's WARNING.
    assert "unrelated-info-sentinel" not in text


def test_runtime_level_change_reaches_the_companion(monkeypatch):
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    _setup_cli_logging("gateway", 1)
    _discover()
    companion = logging.getLogger(f"{COMPANION}.x")
    assert apply_log_level("WARNING", source="test")
    companion.info("after-warning-sentinel")
    assert apply_log_level("DEBUG", source="test")
    companion.debug("after-debug-sentinel")
    text = _gateway_log()
    assert "after-warning-sentinel" not in text
    assert text.count("after-debug-sentinel") == 1


def test_records_logged_while_the_companion_imports_are_routed(monkeypatch):
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    _setup_cli_logging("gateway", 1)
    _discover(on_load=lambda: logging.getLogger(COMPANION).info("import-time-sentinel"))
    assert _gateway_log().count("import-time-sentinel") == 1


def test_a_level_the_companion_sets_itself_still_wins(monkeypatch):
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    _setup_cli_logging("gateway", 2)  # -vv: DEBUG
    logging.getLogger(COMPANION).setLevel(logging.ERROR)
    _discover()
    logging.getLogger(COMPANION).warning("below-own-level-sentinel")
    assert "below-own-level-sentinel" not in _gateway_log()


def test_an_entry_point_under_kiro_crew_is_left_alone(monkeypatch):
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    _setup_cli_logging("gateway", 1)
    kc = logging.getLogger("kiro_crew")
    parent_before = kc.parent
    _discover("kiro_crew.fake_edition:build")
    assert kc.parent is parent_before
    logging.getLogger("kiro_crew.fake_edition").info("core-child-sentinel")
    assert _gateway_log().count("core-child-sentinel") == 1


@pytest.mark.parametrize("value", ["", ":build", "  "], ids=["empty", "no-module", "blank"])
def test_an_entry_point_with_no_module_touches_no_logger(value):
    root_children_before = {
        name: lg.parent
        for name, lg in logging.Logger.manager.loggerDict.items()
        if isinstance(lg, logging.Logger)
    }
    _discover(value)
    for name, parent in root_children_before.items():
        assert logging.getLogger(name).parent is parent


@pytest.mark.parametrize("command", ["chat", "doctor"])
def test_a_report_terminal_holds_companion_info_back_like_kiro_crew_info(monkeypatch, command):
    """``chat`` and ``doctor`` without ``-v`` keep internal records below ERROR off the
    terminal because ``gateway.log`` has them; a companion record is internal too."""
    monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    console = io.StringIO()
    monkeypatch.setattr(
        logging,
        "basicConfig",
        lambda **_kw: logging.getLogger().addHandler(logging.StreamHandler(console)),
    )
    cfg = KiroCrewConfig()
    cfg.agent.log_level = "INFO"
    monkeypatch.setattr("kiro_crew.cli.KiroCrewConfig.load", staticmethod(lambda: cfg))
    _setup_cli_logging(command, 0)
    _discover()  # discovery's own INFO "admitted" line is held back too
    held_before = _doctor_held_back()
    logging.getLogger(f"{COMPANION}.tunnel").info("companion-info-sentinel")
    logging.getLogger(f"{COMPANION}.tunnel").error("companion-error-sentinel")
    assert "companion-info-sentinel" not in console.getvalue()
    assert "companion-error-sentinel" in console.getvalue()
    assert _gateway_log().count("companion-info-sentinel") == 1
    if command == "doctor":
        assert _doctor_held_back() == held_before + 1


def _doctor_held_back() -> int:
    return sum(
        f.held_back
        for handler in logging.getLogger().handlers
        for f in handler.filters
        if isinstance(f, cli_mod._CountingConsoleFilter)
    )
