"""Slim start for the stdio MCP servers: skip importing :mod:`kiro_crew.cli`.

Importing the whole CLI before dispatch would pull aiohttp, boto3/botocore,
awscrt and slack_sdk, none of which a stdio MCP server uses, and every agent
session runs several of these servers. This entry runs the same start-up steps
``cli.main`` runs for an ``mcp-*`` command, then the server, without that import.

It only takes the common case: the bare ``kirocrew mcp-<name>`` argv the
gateway launches, a valid (or unset) ``KIROCREW_PORT``, and a stderr that is not
the gateway log. Anything else returns ``False`` and the caller runs the full
CLI, which owns every other shape (``--help``, ``-v``, a bad port, a detached
process).

A server in :data:`EARLY_ANSWERS` answers ``initialize`` and ``tools/list`` here,
before its tool handlers are imported: an agent engine starts every MCP server of
a session at session start and holds the first prompt until each has listed its
tools, so everything loaded before that answer is paid on every session start. It
first asks its gateway for both answers, before it loads its configuration or the
platform (``kiro_crew.mcp_listing_relay``), and relays them. With no such answers
it builds both itself once the platform has booted (``kiro_crew.mcp_shared_listing``).
A server that relayed its list boots on the client's first request instead of at
once, so a session's servers that are never called stay at the size they listed at.
"""

from __future__ import annotations

import gc
import importlib
import logging
import os
import sys
from collections.abc import Sequence
from typing import Any, Callable

# command -> (module, entry function). Same targets ``cli.main`` dispatches to.
SLIM_SERVERS: dict[str, tuple[str, str]] = {
    "mcp-core": ("kiro_crew.mcp_core", "run_mcp_core_server"),
    "mcp-cron": ("kiro_crew.mcp_cron", "run_mcp_server"),
    "mcp-guide": ("kiro_crew.mcp_guide", "run_mcp_server"),
    "mcp-mate": ("kiro_crew.mcp_mate", "run_mcp_server"),
    "mcp-panel": ("kiro_crew.mcp_panel", "run_mcp_server"),
    "mcp-dashboard": ("kiro_crew.mcp_dashboard", "run_mcp_server"),
    # The same dispatch in cli.main, and the same light import (no aiohttp,
    # boto3 or slack_sdk; test_mcp_slim_entry checks each module).
    "mcp-work": ("kiro_crew.mcp_work", "run_mcp_server"),
    "mcp-computer": ("kiro_crew.mcp_computer", "run_mcp_server"),
    "mcp-crew-log": ("kiro_crew.mcp_crew_log", "run_mcp_server"),
    "mcp-debug": ("kiro_crew.mcp_debug", "run_mcp_server"),
    "mcp-secrets": ("kiro_crew.mcp_secrets", "run_mcp_server"),
}

#: command -> (module, attribute) of the server's ``StdioServer`` declaration, for the
#: servers that answer ``initialize`` and ``tools/list`` before their handlers load.
#: The module must import no tool handler; ``test_mcp_listing_import_budget`` holds
#: what each one loads by the time it has listed.
EARLY_ANSWERS: dict[str, tuple[str, str]] = {
    "mcp-core": ("kiro_crew.mcp_core_tool_list", "SERVER"),
    "mcp-cron": ("kiro_crew.mcp_cron_tool_list", "SERVER"),
    "mcp-guide": ("kiro_crew.mcp_guide_tool_list", "SERVER"),
    "mcp-mate": ("kiro_crew.mcp_mate_tool_list", "SERVER"),
    "mcp-work": ("kiro_crew.mcp_work_tool_list", "SERVER"),
    "mcp-panel": ("kiro_crew.mcp_panel_tool_list", "SERVER"),
    "mcp-dashboard": ("kiro_crew.mcp_dashboard_tool_list", "SERVER"),
}


def lists_before_handlers(argv: Sequence[str]) -> bool:
    """Whether the server *argv* starts lists its tools before it has loaded its handlers.

    *argv* is what follows the command, as a spec's ``args`` holds it. Such a server's
    ``tools/list`` answer does not show that its handlers load: a caller that needs to
    know the server can run a tool (the discovery probe) asks for one more answer, which
    only its dispatch loop gives.
    """
    return bool(argv) and argv[-1] in EARLY_ANSWERS


def _relay_before_boot(command: str) -> Any:
    """Answer the client's first two requests with the gateway's answers, if it has them.

    For a server that declares itself, after the root-run refusal and before anything
    heavier is imported. A server whose stderr is the gateway log is left alone: the
    full CLI owns that shape and this entry is about to hand it over. Returns the
    frames read (``mcp_listing_relay.RelayedFrames``), or ``None`` when the gateway
    gave no answers, which leaves every later step as it was.

    A gateway answers only where the list it builds is the one this server would
    build. It does not on a platform that composes an overlay, so a server that fails
    closed on its platform still ends before it has answered anything.
    """
    if command not in EARLY_ANSWERS:
        return None
    from kiro_crew.config import paths as config_paths

    if _stderr_is(config_paths.config_dir() / "gateway.log"):
        return None
    from kiro_crew.mcp_listing_relay import relay_before_boot

    return relay_before_boot(command)


def _answer_before_handlers(command: str, relayed: Any = None) -> None:
    """Answer the client's first two requests now, for a server that declares itself.

    Runs last of the start-up steps, so a server that builds its own answers and may
    not serve (a platform that failed to compose) has ended before it answered
    anything. Only the handler import comes after it: a failure there ends the process
    once the client already holds the tool list, and the client then sees a server
    that listed its tools and exited.

    *relayed* is what :func:`_relay_before_boot` returned. With it the answers are
    already out and nothing more is read here; its frames are handed to the loop.
    """
    declared = EARLY_ANSWERS.get(command)
    if declared is None:
        return
    from kiro_crew.mcp_shared_listing import serve_before_handlers

    module, attribute = declared
    serve_before_handlers(getattr(importlib.import_module(module), attribute), relayed=relayed)


def _port_env_ok() -> bool:
    raw = os.environ.get("KIROCREW_PORT")
    if raw is None:
        return True
    try:
        return 1 <= int(raw) <= 65535
    except ValueError:
        return False


def _stderr_is(path: os.PathLike[str] | str) -> bool:
    try:
        a = os.fstat(2)
        b = os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _setup_logging(log_dir: os.PathLike[str] | str) -> None:
    """The ``cli._setup_cli_logging`` shape for a short-lived, foreground ``mcp-*``."""
    from pathlib import Path

    from kiro_crew.cli_log_files import _AppendOnlyLogFileHandler
    from kiro_crew.config import KiroCrewConfig

    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    level = logging.WARNING
    try:
        level = getattr(logging, KiroCrewConfig.load().agent.log_level.upper(), logging.WARNING)
    except Exception:
        pass  # config missing or corrupt: keep WARNING
    kc_logger = logging.getLogger("kiro_crew")
    kc_logger.setLevel(level)
    log_file = Path(log_dir) / "gateway.log"
    if any(
        isinstance(h, logging.FileHandler) and Path(h.baseFilename) == log_file.absolute()
        for h in kc_logger.handlers
    ):
        return  # a heal-and-retry runs this twice: one handler, not two
    try:
        fh = _AppendOnlyLogFileHandler(log_file, encoding="utf-8")
    except OSError as exc:
        kc_logger.warning(
            "persistent log file %s unavailable (%s); continuing with console logging only",
            log_file,
            exc,
        )
        return
    fh.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s [PID %(process)d]: %(message)s",
            datefmt="%H:%M:%S",
        )
    )
    kc_logger.addHandler(fh)


def slim_server(argv: list[str]) -> Callable[[], None] | None:
    """Run the start-up steps for the MCP server *argv* names and return its
    entry function, imported but not yet called; or return ``None``.

    ``None`` means no server was imported and nothing irreversible happened:
    the caller runs the full CLI, which repeats only idempotent steps. Every
    import happens here, before the server starts, so a caller can heal a
    ``ModuleNotFoundError`` and retry without a half-served stdin.
    """
    if len(argv) != 1 or argv[0] not in SLIM_SERVERS:
        return None
    if not _port_env_ok():
        return None  # the full CLI prints the port error

    from kiro_crew import platform_compat
    from kiro_crew._llama_lib_path import drop_inherited_lib_path
    from kiro_crew._ssl_compat import _ensure_ssl_certs

    # Module-scope steps of kiro_crew.cli, in its order.
    _ensure_ssl_certs()
    drop_inherited_lib_path()
    # cli.main, in its order, for an ``mcp-*`` command.
    platform_compat.ensure_utf8_console()
    from kiro_crew import sandbox_launch_mark

    sandbox_launch_mark.note()  # the governance tier reads it after the pop below
    os.environ.pop("KIROCREW_SANDBOX_ACTIVE", None)
    os.environ.pop("KIROCREW_SANDBOX_LEVEL", None)
    # As cli.main: an entrypoint is never the app backend that owns the audit client.
    os.environ.setdefault("KIROCREW_SEL_CLIENT_PID", "0")
    # A root run aimed at a person's data home is refused before anything can
    # write into it, project detection included; the full CLI prints the refusal.
    from kiro_crew.config import paths as config_paths
    from kiro_crew.data_home_owner import root_run_refusal

    if root_run_refusal(config_paths.peek_data_home(), argv[0], argv):
        return None
    relayed = _relay_before_boot(argv[0])
    if relayed is None or not relayed.listed:
        return _boot(argv, relayed)
    # The client holds the list: boot when it first asks for something the handlers
    # serve, not now. A session's servers that are never called stay this small.
    from kiro_crew.mcp_listing_relay import wait_for_a_request, wait_lightly
    from kiro_crew.platform.tree_liveness import hold_running_tree_lock

    hold_running_tree_lock()  # before the wait: an update must not prune the tree under it
    # Where it can, the process waits as a fresh, light interpreter, which runs this
    # entry again on the first request; it returns here only where it cannot.
    wait_lightly(argv[0], relayed)
    if not wait_for_a_request(relayed):
        return _ended  # the client left before asking for anything
    try:
        server = _boot(argv, relayed)
    except ModuleNotFoundError as exc:
        if not relayed.missing_module_seen:
            # The console script heals a missing module and calls this again once
            # (``_bootstrap._load_healing``): the waiting request stays for that boot.
            relayed.missing_module_seen = True
            raise
        _refuse_waiting_requests(argv[0], relayed, exc)
        raise
    except Exception as exc:
        _refuse_waiting_requests(argv[0], relayed, exc)
        raise
    if server is None:
        # The full CLI runs the server: its loop must still get the request read here.
        _answer_before_handlers(argv[0], relayed)
    return server


def _ended() -> None:
    """The server of a client that ended its stream before its first request."""


def _refuse_waiting_requests(command: str, relayed: Any, exc: Exception) -> None:
    """Answer every request *relayed* holds with an error: the boot it waited on failed.

    A server that boots on its first request has already listed its tools, so a boot
    that fails then (a platform that failed to compose, a handler that cannot import)
    still ends the process, as at start; the waiting request gets an answer first
    instead of none. Only a failure no retry follows calls this, so the requests leave
    ``relayed.pending`` answered once.
    """
    from kiro_crew.mcp_shared_wire import respond
    from kiro_crew.validation_parts import field_engine, wire_envelopes

    kept = []
    for frame in relayed.pending:
        try:
            req_id = wire_envelopes.validate_jsonrpc_request(frame)[1] if frame else None
        except field_engine.ValidationError as bad:
            req_id = getattr(bad, "req_id", None)  # the id the loop would answer it under
        if req_id is None:
            kept.append(frame)
            continue
        respond(
            req_id,
            None,
            error={"code": -32603, "message": f"{command} could not start: {type(exc).__name__}"},
        )
    relayed.pending.clear()
    relayed.pending.extend(kept)


def _boot(argv: list[str], relayed: Any) -> Callable[[], None] | None:
    """The start-up steps after the relay, with the cyclic GC kept off the boot heap.

    Nearly everything boot builds (modules, classes, functions) lives as long as the
    server, yet each full collection walks all of it again: about 40 ms in
    ``mcp-core``, where one landed inside a chat's first ``memory_recall``. So boot
    runs with the collector off and then freezes the heap it built, which later passes
    skip. A full pass then walks only what was made since boot, so it costs little,
    and one runs after every generation-1 pass from here on. The collection right
    after the freeze restarts CPython's count of the long-lived heap at that small
    size, which would otherwise hold full passes back. Full passes also empty the
    object free lists; held back, a burst of work such as ``mcp-guide``'s first
    ``find_ui`` peaks about 0.6 MB higher.
    """
    enabled = gc.isenabled()
    gc.disable()
    try:
        server = _boot_steps(argv, relayed)
        gc.freeze()
        gc.collect()
        young, middle, _old = gc.get_threshold()
        gc.set_threshold(young, middle, 1)
        return server
    finally:
        if enabled:
            gc.enable()


def _boot_steps(argv: list[str], relayed: Any) -> Callable[[], None] | None:
    """Configuration, platform, early answers, handlers."""
    # Before the imports below: under the opt-2 launch their dataclass methods and
    # patterns come compiled from its cache, about a fifth of this boot.
    if sys.pycache_prefix:
        from kiro_crew import helper_codegen

        helper_codegen.install()
    # The configuration loader, which the relay above must not wait for.
    from kiro_crew.config import config_dir, ensure_data_home

    if not os.environ.get("KIROCREW_PROJECT_DIR"):
        from kiro_crew.project_dir import detect_project_dir

        detected = detect_project_dir(lambda: config_dir() / "project_dir")
        if detected:
            os.environ["KIROCREW_PROJECT_DIR"] = detected
    from kiro_crew.edition_locks import adopt_stored_runtime_fabric

    adopt_stored_runtime_fabric()  # before the server lists its tools
    for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
        os.environ.setdefault(var, "1")
    from kiro_crew.platform.tree_liveness import hold_running_tree_lock

    hold_running_tree_lock()  # idempotent, so a fallback below may repeat it
    ensure_data_home()
    if _stderr_is(config_dir() / "gateway.log"):
        return None  # detached: the full CLI owns that logging shape
    from kiro_crew.config.validation import prime_extension_config_keys

    prime_extension_config_keys()
    _setup_logging(config_dir())
    if argv[0] in EARLY_ANSWERS:
        from kiro_crew.mcp_listing_relay import report_outcome

        report_outcome()

    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.platform import PlatformCompositionError, boot_platform

    try:
        boot_platform(KiroCrewConfig.load())
    except PlatformCompositionError:
        # Fail closed, exactly like the CLI: no MCP server without its overlay.
        raise
    except Exception:
        logging.getLogger("kiro_crew").debug("platform boot deferred", exc_info=True)

    if relayed is None:
        _answer_before_handlers(argv[0])
    module, func = SLIM_SERVERS[argv[0]]
    server: Callable[[], None] = getattr(importlib.import_module(module), func)
    if relayed is not None:
        # The answers are out already; this hands the loop the frames read since. After
        # the handler import, so an import that fails leaves them where a retry reads them.
        _answer_before_handlers(argv[0], relayed)
    return server


def run_if_slim(argv: list[str]) -> bool:
    """Run the MCP server *argv* names and return ``True``, or return ``False``
    (see :func:`slim_server`) so the caller runs the full CLI."""
    server = slim_server(argv)
    if server is None:
        return False
    server()
    return True
