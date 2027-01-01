"""An app's own log records reach ``gateway.log`` at the configured level.

App modules load under ``_kirocrew_app_<name>`` and ``ctx.logger`` is
``kirocrew.app.<name>``, both siblings of ``kiro_crew``. The loader and the context
builder make those loggers children of ``kiro_crew``, the logger ``_setup_cli_logging``
and ``agent.log_level`` gate, so an app's records follow both. These tests load a real
app module through ``load_app_module``, build a real context, and read the real file.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

import pytest
from skill_script_helpers import no_bytecode

import kiro_crew.cli as cli_mod
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.module_loader import load_app_module, unload_app_modules
from kiro_crew.cli import _setup_cli_logging, _stop_log_queue_listener
from kiro_crew.config import config_dir
from kiro_crew.dashboard.handlers.updates_streams import apply_log_level

APP = "log-route-fixture"
APP_ROOT = f"_kirocrew_app_{APP}"

_HANDLERS = """
import logging

log = logging.getLogger(__name__)
log.info("app-import-info-sentinel")


def run():
    log.info("app-info-sentinel")
    log.debug("app-debug-sentinel")
"""


@pytest.fixture(autouse=True)
def _logging_state(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clear and restore the loggers these tests rewire, the app root's parent included."""
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_is_regular_file", lambda fd: False)
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda fd, path: False)
    _floor_monkeypatch.setattr(
        "kiro_crew.apps.execution.third_party_execution_allowed", lambda: True
    )
    names = ("", "kiro_crew", APP_ROOT, "kirocrew.app")
    saved = {
        n: (lg.handlers[:], lg.level, lg.parent) for n in names for lg in [logging.getLogger(n)]
    }
    for n in ("", "kiro_crew"):
        logging.getLogger(n).handlers[:] = []
    with no_bytecode():
        yield
    unload_app_modules(APP)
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


def _load(tmp_path: Path):
    app_dir = tmp_path / APP
    app_dir.mkdir()
    (app_dir / "handlers.py").write_text(_HANDLERS, encoding="utf-8")
    return load_app_module(APP, app_dir, "handlers:run")


def _gateway_log() -> str:
    _stop_log_queue_listener()  # deterministic drain to disk
    return (config_dir() / "gateway.log").read_text(encoding="utf-8")


def test_app_info_lands_once_at_the_configured_level(tmp_path):
    _setup_cli_logging("gateway", 1)  # -v: INFO
    _load(tmp_path)()
    text = _gateway_log()
    assert text.count("app-import-info-sentinel") == 1
    assert text.count("app-info-sentinel") == 1
    assert "app-debug-sentinel" not in text


def test_runtime_level_change_reaches_the_app(tmp_path):
    _setup_cli_logging("gateway", 1)
    run = _load(tmp_path)
    assert apply_log_level("DEBUG", source="test")
    run()
    assert _gateway_log().count("app-debug-sentinel") == 1


def test_a_level_the_app_sets_itself_still_wins(tmp_path):
    _setup_cli_logging("gateway", 1)
    logging.getLogger(APP_ROOT).setLevel(logging.ERROR)
    _load(tmp_path)()
    assert "app-info-sentinel" not in _gateway_log()


def test_ctx_logger_info_lands_at_the_configured_level(tmp_path):
    _setup_cli_logging("gateway", 1)
    ctx = build_app_context(APP, tmp_path, permissions={})
    ctx.logger.info("ctx-info-sentinel")
    ctx.logger.debug("ctx-debug-sentinel")
    text = _gateway_log()
    assert text.count("ctx-info-sentinel") == 1
    assert "ctx-debug-sentinel" not in text
