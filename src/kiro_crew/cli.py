"""Kiro Crew CLI — personal AI agent.

Commands:
    kirocrew chat -m "message"    Send a single message
    kirocrew chat                 Interactive chat mode
    kirocrew gateway              Start the Kiro Crew server (dashboard + messaging channels)
    kirocrew gateway --seed NAME  Populate $KIROCREW_HOME from fixture NAME, then start the gateway
    kirocrew status               Show runtime stats
    kirocrew run TASK.md          Run an autonomous task from a spec file
    kirocrew update               Update Kiro Crew via git fetch + rebuild
    kirocrew cron list|add|remove Manage scheduled jobs
    kirocrew spawn run "task"     Spawn a background subagent
    kirocrew spawn list           List subagents that no session started
    kirocrew learn add|list|remove Save and manage learned corrections
    kirocrew skills list|show        Inspect skills without changing them
    kirocrew setup                Interactive setup wizard
    kirocrew doctor               Verify setup
"""

from __future__ import annotations

# Ensure SSL certs are found before any library caches its SSL context.
# The ``kirocrew`` entry-point (console_scripts) bypasses ``__main__.py``,
# so we must run this here as well. The inherited llama.cpp path is removed
# before any thread or child process exists because a concurrent environment
# snapshot can observe a removal between enumerating and reading the key.
from kiro_crew._llama_lib_path import drop_inherited_lib_path
from kiro_crew._ssl_compat import _ensure_ssl_certs

_ensure_ssl_certs()
drop_inherited_lib_path()

import argparse
import asyncio
import functools
import importlib
import importlib.machinery
import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

# An import marked ``noqa: F401`` binds names only the modules split out of this one read
# (other names on it may still be read here). The facade keeps binding them, so
# ``kiro_crew.cli.<name>`` stays the object callers import, type checkers see and patches
# replace (the mirror at the end of this file sends such a patch to every owner holding it).
from kiro_crew import (
    _facade_mirror,
    cli_help,
    console_ascii,
    platform_compat,
    sandbox_launch_mark,
    version_line,
)
from kiro_crew.apps import builtins as _builtins_pkg
from kiro_crew.apps.builtins import BUILTIN_NAMES as _BUILTIN_NAMES
from kiro_crew.cli_log_files import (  # noqa: F401 -- re-exported for existing callers
    BOOT_LOG_GENERATIONS,
    BOOT_LOG_GENERATIONS_MAX_BYTES,
    _AppendOnlyLogFileHandler,
    _open_owner_only,
    _OwnerOnlyRotatingFileHandler,
    boot_log_dir,
    boot_log_dir_is_linked,
    older_boot_logs,
)
from kiro_crew.config import KiroCrewConfig, config_dir, ensure_data_home
from kiro_crew.config.loader import (  # noqa: F401
    DASHBOARD_PORT,
    PendingEditBlocksSave,
    build_provider_factory,
)
from kiro_crew.config.paths import _default_home, _legacy_home  # noqa: F401
from kiro_crew.config.superseded_defaults import hold_auto_adoption
from kiro_crew.console_streams import move_console_off_loop, restore_console
from kiro_crew.constants import (  # noqa: F401
    BANNER,
    MIN_NODE_VERSION,
    env_flag_enabled,
    node_too_old_message,
    node_version_meets_floor,
    parse_node_version,
)
from kiro_crew.crash_guard import enable_faulthandler
from kiro_crew.crash_guard import install as _install_crash_guard
from kiro_crew.dashboard.loop_watchdog import disarm_inherited_alarm
from kiro_crew.env import git_build_info
from kiro_crew.gateway_lock import LIVE_HOLDER_EXIT_CODE, GatewayLock, GatewayLockError
from kiro_crew.log_redaction import install_log_redaction  # noqa: F401
from kiro_crew.platform import (  # noqa: F401
    PlatformCompositionError,
    boot_platform,
    current_context,
)
from kiro_crew.platform_compat_offloop_spawn import gateway_loop_factory
from kiro_crew.port_env import refuse_unusable_port
from kiro_crew.preflight import run_preflight_checks
from kiro_crew.project_dir import PROJECT_MARKERS, detect_project_dir
from kiro_crew.seed import seed_cmd
from kiro_crew.service.live_target import maybe_reexec
from kiro_crew.subprocess_utf8 import UTF8_TEXT

# The owners bind this same logger by name; ``__name__`` is ``__main__`` under
# ``python -m kiro_crew.cli``, where one object per name must still hold.
logger = logging.getLogger("kiro_crew.cli")

# The project-root signature lives in kiro_crew.project_dir; kept here by name.
_PROJECT_MARKERS = PROJECT_MARKERS


#: The ``kas`` verbs that only read or write the Kiro sign-in in Crew's vault, plus
#: ``route``, the read-only config lookup a remote sign-in runs before ``login``.
_SIGN_IN_ACTIONS = frozenset({"login", "whoami", "logout", "route"})


def _is_sign_in_command(args: argparse.Namespace) -> bool:
    """Is *args* an LTS build's sign-in verb, which must run before policy loads?

    An LTS build's policy fetch authenticates as the vault's sign-in, so with no
    sign-in the fetch fails; the verb that creates one must not need it. An oss build
    keeps the fail-closed rule for every command.
    """
    from kiro_crew import edition

    return (
        edition.is_lts()
        and args.command == "kas"
        and getattr(args, "kas_action", None) in _SIGN_IN_ACTIONS
    )


def _serve_sign_in_first(args: argparse.Namespace, exc: BaseException | None) -> None:
    """Show the sign-in screen when nobody is signed in or the sign-in has lapsed.

    *exc* is the gateway boot failure, or ``None`` when the boot passed.

    Returns, having done nothing, for any other failure and in an ``oss`` build.
    Otherwise it exits: 0 once a sign-in landed (start again to load the rules),
    as before on any failure (``kiro_crew.lts_signin_gateway``).
    """
    from kiro_crew import lts_signin_gateway as signin

    # A scripted or headless start cannot use the browser-only sign-in server.
    if (
        getattr(args, "test_mode", False)
        or getattr(args, "json_ready", False)
        or getattr(args, "headless", False)
    ):
        return
    if not signin.applies(exc):
        return
    from kiro_crew.cli_gateway_boot import _resolve_gateway_args
    from kiro_crew.config.loader_credentials import CRED_OWNER_ID
    from kiro_crew.dashboard.urls import parse_dashboard_url

    # The same checked flags the gateway itself starts with: a bad `--port`
    # exits 2 with its usual message here too, before anything binds.
    gw = _resolve_gateway_args(args)
    cfg = KiroCrewConfig.load()
    # Not with `--no-open` or `dashboard.auto_open_browser` off; the sign-in app
    # also skips a headless remote shell when it opens the browser.
    no_open = bool(gw["no_open"]) or not cfg.dashboard.auto_open_browser
    _host, port = parse_dashboard_url(cfg.dashboard.url)
    override = gw["port_override"]
    if override is not None:
        port = 0 if override == "auto" else int(override)
    try:
        owner_id = str(cfg.load_credentials(propagate=False).get(CRED_OWNER_ID, "") or "")
    except Exception:
        owner_id = ""
    # One gateway per data home, the sign-in screen included: the same lock the
    # gateway takes, held until this process exits.
    try:
        lock = GatewayLock(
            config_dir(), port=port or None, bind_address=signin.BIND_HOST, signed_out=True
        ).acquire()
    except GatewayLockError as lock_err:
        print(f"👻 {lock_err}", file=sys.stderr)
        # The same refusal as the gateway's own lock below, and the same notice.
        from kiro_crew.data_home_owner import print_if_data_home_not_owned

        print_if_data_home_not_owned(config_dir())
        sys.exit(LIVE_HOLDER_EXIT_CODE if lock_err.live_holder else 1)
    try:
        _start_gateway_log_after_lock()
        signin.sign_in_then_exit(
            exc, port=port, owner_id=owner_id, no_open=no_open, start_args=_restart_args(args)
        )
    finally:
        lock.release()


def _sign_in_after_refusal(args: argparse.Namespace, refused: SystemExit | None) -> None:
    """After a gateway its own sign-in check *refused*, the sign-in screen if it applies.

    An LTS gateway whose rules loaded (from the cache, say) can still be refused
    by its sign-in check before the bind (``lts_boot.SignInRefused``). Called once
    the gateway has unwound and released its lock: nobody signed in or a lapsed
    sign-in gets the sign-in screen, which exits; any other refusal is re-raised.
    Returns when nothing was refused.
    """
    if refused is None:
        return
    _serve_sign_in_first(args, None)
    raise refused


def _restart_args(args: argparse.Namespace) -> tuple[str, ...]:
    """The `gateway` flags of this start that the restart must repeat.

    The launch options only: one-shot ones (`--seed`, `--seed-replace`) are left out.
    """
    flags: list[str] = []
    for flag in ("slack_only", "no_crons", "no_tunnel", "no_open"):
        if getattr(args, flag, False):
            flags.append("--" + flag.replace("_", "-"))
    for flag in ("port", "approval"):
        value = getattr(args, flag, None)
        if value is not None:
            flags += ["--" + flag, str(value)]
    return tuple(flags)


def _project_dir_file() -> Path:
    """Return the path to the saved project_dir file, respecting KIROCREW_HOME."""
    return config_dir() / "project_dir"


def _ensure_node(proj_dir: str = "", *, stop: threading.Event | None = None) -> bool:
    """Run ensure-node.sh to guarantee a supported Node. Returns True if node is OK.

    On POSIX a set *stop* ends the script's tree and answers False with no second
    probe: the gateway start waiting on this thread was cancelled.

    Skipped on Windows: ``bash`` there resolves to WSL's launcher
    (``C:\\Windows\\System32\\bash.exe``), which installs nothing and prints a
    UTF-16 "no installed distributions" banner into the inherited stdout, such as
    a pod's log. ``env.ensure_node`` skips it for the same reason. A Windows host
    gets Node from an installer or version manager, which ``_node_ok`` sees.
    """
    if platform_compat.IS_WINDOWS:
        return _node_ok()
    script = None
    env_dir = os.environ.get("KIROCREW_PROJECT_DIR")
    for candidate in [
        Path(proj_dir) / "ensure-node.sh" if proj_dir else None,
        Path(env_dir) / "ensure-node.sh" if env_dir else None,
        Path(__file__).resolve().parent.parent.parent / "ensure-node.sh",
    ]:
        if candidate and candidate.is_file():
            script = candidate
            break
    if not script:
        return _node_ok(stop=stop)
    try:
        # In the caller's process group, so a Ctrl-C or hang-up still reaches the
        # script; a timeout or a set ``stop`` also ends what it started.
        result = platform_compat.run_stopping_own_tree_on_timeout(
            ["bash", str(script)],
            timeout=120,
            capture_output=False,
            stop=stop,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False if stop is not None and stop.is_set() else _node_ok(stop=stop)


def _node_ok(*, stop: threading.Event | None = None) -> bool:
    """Check that a node of the supported MAJOR is on PATH.

    The answer gates the ensure-node repair at gateway boot and stays major-only,
    so the full floor adds no boot-time install. A node of that major but below
    the full ``MIN_NODE_VERSION`` still passes and logs a warning naming the exact
    required version and how to update. A set *stop* ends ``node -v`` as its
    timeout does.
    """
    node = shutil.which("node")
    if not node:
        return False
    try:
        # A timeout or a set ``stop`` also ends what a shim started, not only the shim.
        node_ver = platform_compat.run_stopping_own_tree_on_timeout(
            # The RESOLVED path, not the bare name: ``shutil.which`` can answer a
            # ``node.CMD`` shim on Windows (nvm-windows, volta, corepack), while
            # ``CreateProcess`` extends a bare name with ``.exe`` only and would
            # raise ``FileNotFoundError``.
            [node, "-v"],
            capture_output=True,
            # node writes UTF-8 to a pipe on every OS, whatever the locale.
            **UTF8_TEXT,
            timeout=5,
            stop=stop,
        )
        version = parse_node_version(node_ver.stdout)
        if version is None:
            return False
        if not node_version_meets_floor(version, MIN_NODE_VERSION):
            logging.getLogger(__name__).warning(node_too_old_message(version, MIN_NODE_VERSION))
        return version[0] >= MIN_NODE_VERSION[0]
    except Exception:
        return False


def _detect_project_dir() -> str | None:
    """Find the project root containing agents/ and skills/.

    Search order:
    1. Walk up from CWD
    2. Read saved path from config_dir()/project_dir (respects KIROCREW_HOME)
    """
    return detect_project_dir(_project_dir_file)


def _builtin_mcp_server_available(name: str) -> bool:
    """True when ``kiro_crew.apps.builtins.<name>.mcp_server`` resolves.

    Every builtin gets HTTP routes, but only one that ships an ``mcp_server``
    module gets an ``mcp-<name>`` verb, so no verb dies with a raw
    ``ModuleNotFoundError``.

    Uses ``PathFinder``, not ``importlib.util.find_spec``: ``find_spec`` IMPORTS
    the parent package, and every builtin's ``__init__`` pulls in its whole
    ``backend.routes`` chain. ``PathFinder`` executes nothing; the cost is one
    directory listing per builtin package.
    """
    finder = importlib.machinery.PathFinder
    pkg_spec = finder.find_spec(name, list(_builtins_pkg.__path__))
    if pkg_spec is None or not pkg_spec.submodule_search_locations:
        return False
    return finder.find_spec("mcp_server", list(pkg_spec.submodule_search_locations)) is not None


def _exit_on_pending_save(entry: Callable[[], None]) -> Callable[[], None]:
    """Turn a save refused for a pending outside change into one line and exit 1.

    Any subcommand can save a protected file; the refusal is expected, so it gets
    its own sentence instead of a traceback. ``functools.wraps`` keeps
    ``inspect.getsource(main)`` reading ``main``'s own body.
    """

    @functools.wraps(entry)
    def run() -> None:
        try:
            entry()
        except PendingEditBlocksSave as exc:
            print(f"❌ {exc}", file=sys.stderr)
            raise SystemExit(1) from None
        finally:
            hold_auto_adoption(False)  # ``config defaults`` holds it for its own run

    return run


def add_gateway_arguments(gw_parser: argparse.ArgumentParser) -> None:
    """Add the ``gateway`` command's arguments to *gw_parser*.

    The one definition of them: ``main()`` registers the command with it, and the
    restart reads the running gateway's command line with it
    (``cli_restart_headless.gateway_parser``), so the two cannot disagree on a flag.
    """
    gw_parser.add_argument(
        "--slack-only",
        action="store_true",
        help="Slack-only mode — skip dashboard web server and SSH tunnel instructions",
    )
    gw_parser.add_argument(
        "--headless",
        action="store_true",
        help=(
            "Serve the gateway's HTTP services with no dashboard: no dashboard pages or "
            "assets, no browser opened, no sign-in link printed. Listens on loopback "
            "only. Cannot be combined with --slack-only. "
            "Get a credential for a Crew API client with `kirocrew token --bearer`."
        ),
    )
    gw_parser.add_argument(
        "--no-crons",
        action="store_true",
        help="Skip cron scheduler — use when another instance handles cron execution",
    )
    gw_parser.add_argument(
        "--no-tunnel",
        action="store_true",
        help=(
            "Never publish a tunnel — this process refuses to start or provision "
            "one for its whole life, whatever tunnel.enabled says. Scoped to "
            "TUNNELS: it does not change where the dashboard binds, so a config "
            "that widens dashboard.url off loopback still does. Use for an "
            "instance that must not publish a tunnel (a Dev Fleet pod passes "
            "this); reach it with `ssh -L` instead."
        ),
    )
    gw_parser.add_argument(
        "--seed",
        metavar="FIXTURE",
        help=(
            "Seed $KIROCREW_HOME from the named fixture BEFORE starting the "
            "gateway (dev tool). Fixture must exist under "
            "src/kiro_crew/tests_fixtures/. The gateway then runs normally "
            "against the populated $KIROCREW_HOME, with --no-tunnel forced "
            "on. Refuses when "
            "$KIROCREW_HOME is the main gateway home (~/.kiro/crew) or "
            "when the target is non-empty (use --seed-replace to wipe + re-seed)."
        ),
    )
    gw_parser.add_argument(
        "--seed-replace",
        action="store_true",
        help=(
            "When used with --seed, wipe $KIROCREW_HOME (rmtree) before "
            "copying the fixture. Ignored without --seed. Does NOT "
            "override the main-gateway-home rail — ~/.kiro/crew is refused "
            "regardless."
        ),
    )
    gw_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not auto-open the dashboard URL in the default browser on startup",
    )
    gw_parser.add_argument(
        "--port",
        metavar="PORT",
        help=(
            "Override the dashboard port. Pass an integer (e.g. --port 9999) "
            "for a fixed port, or --port auto to bind to an ephemeral port "
            "(OS-assigned). When omitted, falls back to the value in config "
            "(dashboard.url)."
        ),
    )
    gw_parser.add_argument(
        "--json-ready",
        action="store_true",
        help=(
            "Print a single line `KIROCREW_READY:{...}` to stdout once the "
            "dashboard is bound. Payload includes port, token, pid, and "
            "KIROCREW_HOME. Used by test harnesses to discover the bound "
            "ephemeral port and authenticate without polling. NOTE: the "
            "token grants gateway access for up to 20 hours — treat the "
            "READY line as sensitive and do not commit captured stdout to "
            "shared logs."
        ),
    )
    gw_parser.add_argument(
        "--approval",
        choices=["reads", "yolo", "interactive"],
        help=(
            "Default approval mode for tool invocations. 'reads' auto-approves "
            "read-only tools (read/list/get/search/* prefixes) on background "
            "turns (cron jobs, the task runner, subagents); a channel turn "
            "under 'reads' asks about every tool, as under 'interactive'. "
            "'yolo' auto-approves all tools (refused unless KIROCREW_HOME is "
            "explicitly set to a non-default location); 'interactive' uses "
            "the standard Slack/dashboard prompt flow. When omitted, config "
            "agent.approval_mode (default: auto) decides; 'auto' approves "
            "every channel tool call the tool gate allows, without asking. "
            "Whatever the mode, a dynamic workflow's agent steps (workflow_run) "
            "approve every tool call the tool gate allows, without asking."
        ),
    )
    gw_parser.add_argument(
        "--test-mode",
        action="store_true",
        help=(
            "Convenience alias for --port auto --no-open --json-ready "
            "--no-tunnel --approval reads. An explicit --port or --approval value "
            "overrides the bundle's default (e.g. --test-mode --approval "
            "yolo uses yolo). The boolean flags --no-open, --json-ready and "
            "--no-tunnel are forced on by --test-mode and cannot be opted out of."
        ),
    )


@_exit_on_pending_save
def main() -> None:
    """Entry point — parse args and dispatch to the appropriate subcommand."""
    # On Windows, force stdout/stderr to UTF-8 BEFORE anything prints — KiroCrew's
    # non-ASCII output otherwise raises UnicodeEncodeError under the cp1252
    # default when stdout is a pipe (detached gateway, KiroCrewHub client). On
    # POSIX, an ASCII-only stdout replaces glyphs instead of raising. Must be the
    # first statement: the KIROCREW_PORT error below prints non-ASCII glyphs.
    platform_compat.ensure_utf8_console()

    # Clear any INHERITED sandbox-active marker before any argv-wrapping path
    # can run. KIROCREW_SANDBOX_ACTIVE tells the sandbox layer that OS isolation
    # is already active, so it skips re-wrapping (nested-sandbox passthrough).
    # Its ONLY legitimate setter is the namespace launcher's in-sandbox main()
    # — a separate process. A real sandboxed child never runs this CLI
    # entrypoint, so a value present here can only be forged/inherited from the
    # gateway's own environment; trusting it would let an operator env-inject a
    # full sandbox bypass for every agent/tool spawn. Drop it so only the
    # launcher's in-namespace set is ever honored. Its companion tier record
    # KIROCREW_SANDBOX_LEVEL gets the same treatment: a stale inherited value
    # would be read as the ACTIVE tier by a descendant's passthrough and
    # corrupt its downgrade audit.
    #
    # Noted first, because the governance tier asks later where this process takes its
    # ceiling from (``sandbox_launch_mark``). That answer picks a source, not a looser one.
    sandbox_launch_mark.note()
    os.environ.pop("KIROCREW_SANDBOX_ACTIVE", None)
    os.environ.pop("KIROCREW_SANDBOX_LEVEL", None)
    # This entrypoint is never the app backend that owns the audit client, so a CLI child
    # of a backend must not claim it (``apps/sel_client.py``, ``_owns_client``): it keeps the
    # real writer. An id that is no process id makes the claim someone else's; a claim a
    # backend already made stays. Not imported from there: that module claims on import.
    os.environ.setdefault("KIROCREW_SEL_CLIENT_PID", "0")

    # Validate KIROCREW_PORT early — fail fast before anything else loads.
    # Range as well as type: an in-range check that lives only in the binder
    # would let `KIROCREW_PORT=70000 kirocrew service install` bake an
    # unbindable port into a service definition and report success, leaving a
    # gateway that dies on every start. Rejecting here keeps ONE policy for
    # every entry point rather than a second one per consumer.
    refuse_unusable_port()

    parser = argparse.ArgumentParser(
        prog="kirocrew",
        description="Kiro Crew — personal AI agent",
        usage=cli_help.TOP_USAGE,
        epilog=cli_help.render_epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=version_line())
    parser.add_argument(
        "--verbose",
        "-v",
        action="count",
        default=0,
        help="Increase log verbosity (-v INFO, -vv DEBUG)",
    )
    # ``--no-jail`` is shared between the top-level parser and the jailed
    # subparsers (every command in ``_JAILED_COMMANDS`` —
    # chat/run/consolidate/eval — gets ``parents=[_jail_opts]``) via a parent
    # parser, so BOTH ``kirocrew --no-jail <cmd>`` and ``kirocrew <cmd> --no-jail``
    # are accepted (argparse only matches a flag on the parser that declares it).
    # The PARENT copy uses ``default=argparse.SUPPRESS`` so that when the flag is
    # given only at the top level, the subparser does not reset ``no_jail`` back to
    # False (the classic argparse parent/subparser default-override trap).
    _jail_opts = argparse.ArgumentParser(add_help=False)
    _jail_opts.add_argument(
        "--no-jail",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable the process-isolation jail for this invocation (no-op on "
        "the public edition, which has no jail backend).",
    )
    parser.add_argument(
        "--no-jail",
        action="store_true",
        help="Disable the process-isolation jail for this invocation (no-op on "
        "the public edition, which has no jail backend).",
    )

    # ``help=SUPPRESS`` drops argparse's own flat subcommand block — ~40 commands
    # in registration order, with the three anybody needs first buried in the
    # middle — in favour of the grouped listing rendered into ``epilog`` above.
    # It also drops the placeholder from the usage line, hence the explicit
    # ``usage=``. ``metavar`` is what an "invalid choice" error names, and
    # ``prog`` must be pinned because argparse otherwise derives each
    # subcommand's prog from the parent's ``usage=`` string, which would prefix
    # every ``kirocrew <cmd> --help`` with the whole top-level usage line.
    sub = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        help=argparse.SUPPRESS,
        prog="kirocrew",
    )

    # Each command's arguments come from a registrar, called here in registration order: a
    # ``cli_parser_*`` module's, or for ``perf``, ``bench`` and ``desktop`` their own module's.
    # The ``gateway`` arguments stay in this file (``add_gateway_arguments``;
    # ``pod.runtime_boot.target_supports_flag`` reads its flags from this file's text),
    # and so do the internal ``mcp-*`` servers.
    cli_parser_agent.register_chat_parser(sub, _jail_opts)
    cli_parser_gateway.register_doctor_parser(sub)
    cli_parser_gateway.register_ledger_sweep_parser(sub)
    cli_parser_gateway.register_tmp_parser(sub)

    # gateway
    add_gateway_arguments(cli_help.add_command(sub, "gateway"))

    cli_parser_gateway.register_setup_parser(sub)
    cli_parser_gateway.register_manifest_parser(sub)
    cli_parser_agent.register_cron_parser(sub)
    cli_parser_agent.register_resource_subs_parser(sub)
    cli_parser_agent.register_spawn_parser(sub)
    cli_parser_agent.register_models_parser(sub)
    cli_parser_agent.register_run_parser(sub, _jail_opts)
    cli_parser_admin.register_snapshot_parser(sub)
    cli_parser_admin.register_restore_parser(sub)
    cli_parser_admin.register_security_parser(sub)
    cli_parser_admin.register_eval_parser(sub, _jail_opts)
    cli_parser_admin.register_tailnet_parser(sub)
    from kiro_crew.remote_control.cli import register_parser as _register_remote_control

    _register_remote_control(sub)
    cli_parser_admin.register_telemetry_parser(sub)
    from kiro_crew.project_settings_cli import register_parser as _register_project_settings

    _register_project_settings(sub)
    cli_parser_admin.register_policy_parser(sub)

    register_perf_parser(sub)
    register_bench_parser(sub)
    register_desktop_parser(sub)

    cli_parser_agent.register_knowledge_parser(sub)
    cli_parser_admin.register_secrets_parser(sub)
    from kiro_crew.connected_computers.cli import register_parser as register_connected_computer

    register_connected_computer(sub)
    cli_parser_admin.register_pod_parser(sub)
    cli_parser_gateway.register_update_parser(sub)
    cli_parser_gateway.register_stop_parser(sub)
    cli_parser_gateway.register_restart_parser(sub)
    cli_parser_gateway.register_resume_parser(sub)
    cli_parser_gateway.register_gateway_pid_parser(sub)
    cli_parser_gateway.register_mcp_parser(sub)
    cli_parser_gateway.register_service_parser(sub)
    cli_parser_gateway.register_sandbox_parser(sub)
    cli_parser_gateway.register_kas_parser(sub)
    cli_parser_admin.register_cloud_parser(sub)
    cli_parser_admin.register_crew_bundle_parser(sub)
    cli_parser_gateway.register_logs_parser(sub)
    cli_parser_gateway.register_token_parser(sub)
    cli_parser_gateway.register_grants_parser(sub)
    cli_parser_gateway.register_open_parser(sub)
    cli_parser_gateway.register_logout_parser(sub)
    cli_parser_gateway.register_status_parser(sub)
    cli_parser_gateway.register_usage_parser(sub)

    # mcp-cron (MCP server — spawned by the agent backend, not user-facing)
    sub.add_parser("mcp-cron")

    cli_parser_agent.register_consolidate_parser(sub, _jail_opts)

    # mcp-core (MCP server — spawned by the agent backend, not user-facing)
    sub.add_parser("mcp-core")

    # mcp-computer (MCP server — spawned by the agent backend, not user-facing).
    # A THIN SHIM: it forwards to the gateway over loopback, where the
    # fail-closed governance gate and all accessibility work live.
    sub.add_parser("mcp-computer")

    # mcp-dashboard (MCP server — spawned by the agent backend, not user-facing).
    # Mounted only for an agent whose spec grants it, so an unassigned set costs
    # a session nothing: kiro-cli loads a server only when `tools` names it.
    sub.add_parser("mcp-dashboard")
    # mcp-work (MCP server — the conductor work ledger's four tools). Opt-in
    # like mcp-dashboard: mounted only for an agent whose spec grants it, so a
    # session that is neither a conductor nor a worker spends nothing on it.
    sub.add_parser("mcp-work")
    # mcp-crew-log (MCP server — the three read-only crew-log tools). Opt-in like
    # the two above: the crew log is an optional subsystem behind a flag, so a
    # session that never verifies or audits it spends nothing on the set.
    sub.add_parser("mcp-crew-log")
    # mcp-debug (MCP server — the five read-only debug tools). Opt-in for the same
    # reason: debugging a gateway is something a person asks for on purpose, so a
    # session that never does it should not carry the schemas.
    sub.add_parser("mcp-debug")
    # mcp-panel (MCP server -- an agent publishes its own dashboard panel).
    # Mounted only for an agent whose spec grants the opt-in set.
    sub.add_parser("mcp-panel")
    # mcp-guide (MCP server -- the always-on platform guide server).
    sub.add_parser("mcp-guide")
    # mcp-mate (MCP server -- a crewmate changing its own record from its own
    # chat: ``update_self`` and the card-backed asks).
    sub.add_parser("mcp-mate")

    # mcp-secrets (MCP server -- the opt-in mediated-secret request tool: an agent
    # granted ``@kirocrew-secrets`` may send a write to an owner-authorized origin
    # with a Custom secret whose value never reaches the model).
    sub.add_parser("mcp-secrets")

    # Builtin app MCP servers (spawned by the agent backend, not user-facing);
    # see _builtin_mcp_server_available. The probe runs only when argv names an
    # ``mcp-*`` command: the verbs are hidden from help otherwise, so every other
    # command, the gateway boot included, pays nothing for it.
    _probe_mcp_verbs = any(_a.startswith("mcp-") for _a in sys.argv[1:])
    for _bname in _BUILTIN_NAMES:
        if not _probe_mcp_verbs or _builtin_mcp_server_available(_bname):
            sub.add_parser(f"mcp-{_bname}")

    cli_parser_agent.register_computer_parser(sub)
    cli_parser_agent.register_trace_parser(sub)
    cli_parser_agent.register_learn_parser(sub)
    cli_parser_agent.register_skills_parser(sub)
    cli_parser_agent.register_artifact_parser(sub)
    cli_parser_agent.register_memory_parser(sub)
    cli_parser_agent.register_agent_parser(sub)
    cli_parser_agent.register_workspace_parser(sub)
    cli_parser_agent.register_app_parser(sub)
    cli_parser_agent.register_acceptance_check_parser(sub)
    cli_parser_gateway.register_config_parser(sub)

    # Last registration done: stop argparse from answering an unknown command
    # with the internal mcp-* server names. Must come after every add_parser,
    # and before parse_args.
    cli_help.hide_internal_commands(sub)

    args = parser.parse_args()
    # A PowerShell capture decodes with the OEM code page, so off a Windows terminal
    # the symbols are spelled in ASCII instead (no-op on POSIX and on a console).
    # After parsing, so an abbreviated ``--js`` counts as the ``--json`` it resolves to.
    console_ascii.use_ascii_symbols_off_windows_terminal(args, sys.argv[1:])

    # Before anything can write into the data home, project detection included
    # (its saved-path lookup creates the home): a root run aimed at a person's
    # own home would leave files that person cannot read.
    from kiro_crew.config import paths as _config_paths
    from kiro_crew.data_home_owner import root_run_refusal

    _refusal = root_run_refusal(_config_paths.peek_data_home(), args.command, sys.argv[1:])
    if _refusal:
        print(_refusal, file=sys.stderr)
        sys.exit(1)

    if not os.environ.get("KIROCREW_PROJECT_DIR"):
        detected = _detect_project_dir()
        if detected:
            os.environ["KIROCREW_PROJECT_DIR"] = detected

    # Cap glibc malloc arenas before the gateway starts any thread pool: an
    # uncapped glibc gives a busy thread its own 64 MiB arena heaps, and on a
    # many-core host those idle heaps were most of the gateway's RSS. In-process
    # so every launcher (service unit, pod, detached, live re-exec) gets it; an
    # operator's MALLOC_ARENA_MAX wins. No-op off Linux/glibc. The cap only
    # holds while this process is still single-threaded, so nothing that can
    # start a thread may run above this call; test_malloc_arena_limit pins it.
    # The outcome is logged once logging is configured below.
    arena_cap = platform_compat.MallocArenaCap()
    if args.command == "gateway":
        arena_cap = platform_compat.limit_malloc_arenas()
        # Only the gateway keeps the full path-resolver pool, and before anything
        # below can build it. A module setting, not an environment variable, so
        # the processes the gateway starts keep the floor.
        from kiro_crew.executors import size_path_resolver_for_gateway

        size_path_resolver_for_gateway()
        # One Runtime Fabric value per gateway: one this start inherited (a shell, the
        # image an in-place restart replaced) is dropped before the first config load,
        # which then reads the stored switch, and the freeze sets it again.
        from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

        os.environ.pop(RUNTIME_FABRIC_ENV, None)
    else:
        # A command no gateway started reads the stored switch once, from the raw
        # files and silently, so the whole process and its children give one answer;
        # any failure leaves it unset (off). Between a stored change and the gateway's
        # restart it follows the stored value, the gateway its frozen one.
        from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV, runtime_fabric_on

        if os.environ.get(RUNTIME_FABRIC_ENV) is None:
            from kiro_crew.config import loader_locations as _loc

            try:
                stored = _loc.read_merged_config_files(_loc.config_path(), _loc.config_local_path())
                if runtime_fabric_on(stored):
                    os.environ[RUNTIME_FABRIC_ENV] = "1"
            except Exception:  # noqa: BLE001 - unreadable reads off, silently
                pass

    # A gateway restarted from inside an app backend (the Dev Fleet detached restart
    # passes no environment) inherits that backend's identity. With the per-app secret
    # set, ``sel()`` returns the backend's route client, so the gateway would post its
    # own security rows to its own route. Only the gateway command drops them: an app
    # backend runs other commands through this entry point and keeps its own.
    if args.command == "gateway":
        for _backend_var in (
            "KIROCREW_SPAWNED",
            "KIROCREW_APP_NAME",
            "KIROCREW_GATEWAY_ORIGIN",
            "KIROCREW_PROXY_SECRET",
            "KIROCREW_SEL_ROUTE",
        ):
            os.environ.pop(_backend_var, None)

    # The mcp-* stdio servers run one per agent session, so a gateway hosts
    # dozens. If any import reaches numpy, OpenBLAS/OpenMP start one spinning
    # thread per core. Cap both at one before anything below imports the
    # server; an operator's own value wins. Set in-process rather than in the
    # managed MCP spec env so every spec writer and builtin app server gets it.
    #
    # The gateway's own servers (bare ``kirocrew mcp-<name>``, valid port,
    # stderr not gateway.log) start through kiro_crew.mcp_entry.slim_server,
    # not here. A start-up step added to this function for mcp-* commands must
    # be added there too. test_mcp_slim_entry compares the two paths' steps it
    # spies on and the environment each leaves; a new step that is neither of
    # those needs a spy added there.
    if (args.command or "").startswith("mcp-"):
        for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"):
            os.environ.setdefault(_var, "1")

    # MCP servers and CLI commands hold their managed-venv tree for the process
    # lifetime, so another process's update cannot prune it underneath them.
    # The gateway takes the same hold off-loop AFTER readiness, before updates;
    # even the no-op stat must stay off its boot path.
    if args.command != "gateway":
        from kiro_crew.platform.tree_liveness import hold_running_tree_lock

        hold_running_tree_lock()

    # Direct agent-bearing CLI commands do not construct the long-lived
    # prerequisite service. Pin an explicit override before the jail gate or
    # provider factory can launch it, preserving the same process-start trust
    # boundary as the gateway.
    if args.command in _JAILED_COMMANDS:
        from kiro_crew.kiro_prerequisite import register_process_start_override_attestation

        register_process_start_override_attestation()

    # The live target (Dev Fleet "Make live") is a pointer file, not an edit to
    # this process's service definition — so it is resolved HERE, by the process
    # itself. This must stay the FIRST thing the gateway does after argv is
    # known, bar the persistence preflight, which holds no lock and binds nothing:
    # the gateway lock is not held yet and no socket is bound, so exec'ing
    # away leaves nothing half-done. It returns (and we boot the installed build)
    # whenever there is no usable target, so a bad pointer can never leave the
    # host with no gateway. Gateway only: a plain CLI invocation must keep running
    # the install the user typed, not a worktree someone made live.
    live_target_exec = False
    if args.command == "gateway":
        _refuse_unpersistable_data_home()
        live_target_exec = maybe_reexec(sys.argv[1:])
        # numpy sizes its BLAS pool when it loads: one thread per core, each
        # spinning after every product the gateway's vector scoring runs. Load
        # it here with a one-thread pool, in the image that will serve, before
        # the dispatch below imports it and before this process has a second
        # thread or a child. Not an environment default like the mcp-* one
        # above: the gateway's children would inherit it.
        from kiro_crew.numpy_blas_pool import load_numpy_single_threaded

        load_numpy_single_threaded()

    # ``gateway --seed <fixture>`` runs BEFORE ``KiroCrewConfig.load()`` and the
    # file-log handler: both call ``config_dir()``, which ``mkdir``s $KIROCREW_HOME
    # and would break ``shutil.copytree``'s empty-target contract. A failed seed
    # exits with its own code rather than start a gateway on a half-seeded home.
    #
    # ``is not None``, not truthiness: ``--seed ""`` must reach
    # ``_resolve_fixture("")``, which refuses it, instead of silently skipping.
    if args.command == "gateway" and getattr(args, "seed", None) is not None:
        _rc = seed_cmd(args)
        if _rc != 0:
            sys.exit(_rc)

    # Resolve (and on an upgraded install, MIGRATE) the data home now, on the main
    # thread before any asyncio loop: the legacy→~/.kiro/crew migration blocks
    # (copytree under a file lock) and would stall the loop if a lazy first
    # config_dir() ran it there. Process-cached, so later calls are cheap. After
    # the --seed guard (seeding needs an empty target).
    ensure_data_home()
    # Registry discovery reads installed app files and distribution metadata.
    # Prime ordinary CLI commands before their first config load. Gateway startup
    # keeps this growing work off its socket-readiness path and refreshes apps on
    # the dashboard executor plus plugins from companion admission.
    if args.command != "gateway":
        from kiro_crew.config.validation import prime_extension_config_keys

        prime_extension_config_keys()
    if args.command == "config" and args.config_action == "defaults" and not args.adopt:
        # Where the auto-adopting superseded defaults are answered by name: no load
        # before ``--keep`` or the listing may adopt one, or restamp the file
        # (released by ``run``). ``--adopt`` writes, and its write restamps the file,
        # so its boot load adopts every row first, as any other command's does.
        hold_auto_adoption()
    _setup_cli_logging(args.command, args.verbose)
    platform_compat.log_malloc_arena_cap(arena_cap)

    # No subcommand: show banner + help. Later ``args.command.startswith`` calls
    # would raise on None.
    if args.command is None:
        print(BANNER)
        parser.print_help()
        return

    if args.command == "gateway":  # before companion code can repoint SSH_AUTH_SOCK
        from kiro_crew.mcp_gateway.agent_socket import record_boot_agent_socket

        record_boot_agent_socket()
        # Before the platform boot below can resolve the Kiro home.
        _isolate_test_mode_kiro_home(args)

    # ── Platform context boot (CPP seam) ──
    # Resolve + install the PlatformContext ONCE, before any subcommand spins up
    # services. Standalone (no companion, no KIROCREW_PROFILE) composes the
    # all-defaults context; ``boot_platform`` is idempotent so a later
    # ``run_gateway`` boot is a no-op. A non-standalone profile that fails to
    # compose is fail-closed (raises); a standalone boot must not break the CLI
    # on a corrupt config.
    #
    # ``doctor`` is exempt from the fail-closed re-raise: it is the read-only
    # triage command whose whole job is to diagnose a broken setup (including a
    # failed composition), so it must RUN rather than abort with a traceback —
    # otherwise the one command that could explain the failure is also bricked
    # by it.  It does no agent/credential work, so running it without an
    # installed context is safe; _doctor() reports the composition failure.
    try:
        boot_platform(KiroCrewConfig.load())
    except Exception as exc:
        # Fail-closed: a non-standalone profile that cannot compose (companion
        # missing/rejected/version-mismatched) MUST NOT silently downgrade to
        # open-source defaults — re-raise so the CLI aborts instead of running
        # mcp-core/mcp-cron/etc. with no security overlay or credential
        # redaction. PluginAdmissionError subclasses PlatformCompositionError.
        if isinstance(exc, PlatformCompositionError):
            sign_in = _is_sign_in_command(args)
            if args.command == "gateway":
                # LTS build, nobody signed in: the sign-in screen runs and
                # this exits (0 once signed in). Returns for any other failure.
                _serve_sign_in_first(args, exc)
            if args.command != "doctor" and not sign_in:
                # LTS build: governance rules that did not load stop Crew
                # here, before any server binds, with what failed and the fix.
                from kiro_crew.lts_boot import refuse_policy_boot

                refuse_policy_boot(exc)
            if args.command == "doctor" or sign_in:
                # The sign-in verbs are what an LTS build's policy fetch needs
                # first, so a missing sign-in must not lock them out. They touch only
                # the Kiro sign-in in Crew's vault and run no agent.
                logging.getLogger("kiro_crew").debug(
                    "platform composition failed; %s runs without it", args.command, exc_info=True
                )
                _platform_boot_error = exc
            else:
                # Still fail-closed: the command never runs. The error already
                # names what failed and how (e.g. "unknown governed key
                # 'sandbox.enabeld' (fail-closed)"), so print it on one line
                # and exit 1 instead of a traceback; doctor shows the detail.
                logging.getLogger("kiro_crew").debug("platform composition failed", exc_info=True)
                print(f"❌ {exc}", file=sys.stderr)
                print("   Run `kirocrew doctor` for details.", file=sys.stderr)
                raise SystemExit(1) from None
        else:
            # Standalone boot never raises; only genuinely-unexpected errors
            # reach here, and the standalone edition must not break on a corrupt
            # config.
            logging.getLogger("kiro_crew").debug("platform boot deferred", exc_info=True)
            _platform_boot_error = None
    else:
        _platform_boot_error = None

    # ── Member memory upgrade (CLI commands only) ──
    # A member store written before member identities existed cannot be resolved
    # until its identity is published, and no command can do it later: the
    # resolvers refuse the store outright. So every CLI command runs it here, in
    # the sync prologue, BEFORE it resolves a member. Four commands are exempt:
    # `gateway`, whose boot path admits no new work (the dashboard socket must
    # accept requests first) and which runs the same repair in its post-readiness
    # memory worker instead; `doctor`, the read-only triage command, which
    # reports the same stores; `security report`, which writes only its own
    # evidence file and so must not rewrite the config first; and the mcp-*
    # stdio servers, children of a gateway that already ran it. A no-op scan of
    # the loaded config when there is nothing to repair; never raises.
    is_security_report = args.command == "security" and args.sec_action == "report"
    if args.command not in ("gateway", "doctor") and not (
        args.command.startswith("mcp-") or is_security_report
    ):
        from kiro_crew.memory_stores import repair_legacy_member_stores

        repair_legacy_member_stores()

    # ── Process-isolation jail gate (CPP JailProvider seam) ──
    # For agent-bearing commands, give the active edition a chance to re-exec this
    # process into an isolation jail BEFORE any agent/credential work starts.  The
    # public DefaultJailProvider has no backend → pure fall-through (the command
    # runs in-process exactly as today).  See ``_jail_reexec_gate``.
    if args.command in _JAILED_COMMANDS:
        _jail_reexec_gate(args.command, getattr(args, "no_jail", False))

    if args.command == "chat":
        from kiro_crew import cli_chat_runs
        from kiro_crew.cli_chat_headless import EXIT_USAGE as _headless_usage
        from kiro_crew.cli_chat_headless import main as _headless_main
        from kiro_crew.cli_chat_headless import (
            refuse_headless_flags_without_headless as _headless_stray,
        )

        reopen = args.continue_chat or args.resume is not None
        if getattr(args, "headless", False):
            if args.list_chats or reopen or args.or_new:
                print(
                    "Error: --list, --continue, --resume and --or-new are not --headless flags",
                    file=sys.stderr,
                )
                sys.exit(_headless_usage)
            sys.exit(_headless_main(args))
        if args.json and not args.message:
            print("Error: --json needs -m with a message (or --headless)", file=sys.stderr)
            sys.exit(_headless_usage)
        stray = _headless_stray(argparse.Namespace(**{**vars(args), "json": False}))
        if stray:
            print(f"Error: {stray} needs --headless", file=sys.stderr)
            sys.exit(_headless_usage)
        if args.or_new and not reopen:
            print("Error: --or-new needs --continue or --resume", file=sys.stderr)
            sys.exit(_headless_usage)
        if args.list_chats:
            cli_chat_runs.print_runs()
            return
        try:
            message = resolve_chat_message(args.message)
        except StdinMessageError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        run = cli_chat_runs.ChatRun(agent=args.agent or "", or_new=args.or_new)
        try:
            if reopen:
                cli_chat_runs.pick_resume(run, args.resume)
            # The runner keeps its own name at its call: the source scans that list
            # every turn start find this one by that name.
            _run_chat = _lazy_command("_run_chat")
            json_kw = {"json_result": True} if args.json else {}
            _run_chat(message, args.model, agent=args.agent, run=run, **json_kw)
        except cli_chat_runs.CannotContinue as exc:
            print(f"\nError: {exc}", file=sys.stderr)
            sys.exit(1)
    elif args.command == "gateway":
        # The gateway's status lines are plain print() calls. Off a terminal
        # (systemd journal, launchd file, the Desktop supervisor's log fd, a
        # detached gateway's own gateway.log) CPython block-buffers stdout, so
        # they surface at exit, stamped with the stop time, or never after a
        # kill or an in-app os.execv. One reconfigure here, before the first
        # status print, covers every launcher; a terminal is already
        # line-buffered and is left alone. The gateway and `doctor` are the
        # only subcommands that take it (doctor's reason is at its branch).
        platform_compat.ensure_line_buffered_stdout()
        # Seam-supplied pre-launch checks (CPP IdentityProvider seam). Runs
        # HERE in the gateway dispatch — not in boot_platform (which runs for
        # every subcommand incl. the mcp-core/mcp-cron stdio servers, where an
        # interactive prompt would corrupt the JSON-RPC stream) and not in
        # DashboardContributor.start_services (which never fires for `token`
        # and only inside gateway async startup). Public default = no checks.
        run_preflight_checks()
        # Under the desktop shell this process inherited Electron's Crashpad
        # exception port, and so would every child it spawns (kiro-cli, MCP
        # servers, and whatever THEY run). Their crashes would then land in
        # OUR Crashpad database as foreign dumps nobody prunes. Cleared here,
        # before the first child, so children fall back to the OS default.
        from kiro_crew.crashpad_inherit import detach_inherited_crash_handler

        detach_inherited_crash_handler()
        # Enable faulthandler for the long-lived gateway process: it makes
        # `kill -ABRT <pid>` dump every thread's stack to stderr (the gateway
        # log) on demand, and it is the signal the dashboard's stall watchdog
        # keys off to decide whether to arm itself (see start_dashboard). Cheap
        # and gateway-only — other CLI subcommands are short-lived and skip it.
        enable_faulthandler()
        # Count crew-log records this process decodes per read (report mode by
        # default; see crew_log/read_budget.py). Gateway-only for the same reason as
        # faulthandler: a child or another subcommand never marks itself, so its
        # reads are not counted. A stdlib-only module and one flag.
        from kiro_crew.crew_log.read_budget import mark_gateway_process

        mark_gateway_process()
        # An in-app restart reaches this image through os.execv, and execve
        # preserves ITIMER_REAL while resetting a caught SIGALRM to its default
        # disposition: the predecessor cancels its stall alarm before it execs,
        # and this clears any deadline that still arrived -- one this image
        # never armed -- before boot spends the seconds the watchdog is not yet
        # running. Only while SIGALRM is at its default disposition, the same
        # ownership rule the watchdog applies when it arms.
        disarm_inherited_alarm()
        # The same rule for children: the ones the predecessor started are still
        # this pid's after the exec, but nothing in this image owns them, so
        # each would stay a zombie for the gateway's lifetime. Collect only the
        # pids the predecessor named (reexec_children).
        from kiro_crew.reexec_children import adopt_inherited_children

        adopt_inherited_children()
        # Install crash breadcrumbs (atexit + excepthook) before asyncio.run
        # so any fatal exception writes to crash.log.
        # The asyncio loop handler is installed later inside run().
        _install_crash_guard()
        gw_kwargs = _resolve_gateway_args(args)
        # Deferred imports: ``dashboard.state`` pulls
        # vector_memory → numpy (~56 MB) and ``cli_server`` pulls
        # slack.gateway (~549 ms) — only the gateway command needs either,
        # so no other subcommand (and no MCP stdio server) pays for them.
        from kiro_crew.cli_server import _gateway
        from kiro_crew.dashboard.state import set_build_info

        # Resolve the build's git branch+commit here: AFTER KIROCREW_PROJECT_DIR
        # detection (top of main()) and BEFORE the loop starts. At state.py import
        # time the project dir is not known yet under systemd, and lru_cache
        # would pin the empty result.
        set_build_info(git_build_info())
        _install_child_watcher()
        # Single-writer guard: refuse a second gateway bound to this
        # KIROCREW_HOME so two ConversationLog writers can never clobber the same
        # session file. Held for the process lifetime; released by the kernel on
        # death (POSIX record lock — see kiro_crew.gateway_lock). The port is
        # passed for diagnosis only: on refusal it lets the error say whether the
        # holder is answering on that port or is a wedged orphan squatting on it.
        try:
            _gw_lock = GatewayLock(
                config_dir(),
                port=_diagnostic_port(gw_kwargs),
                bind_address=_diagnostic_bind_address(),
            ).acquire()
        except GatewayLockError as exc:
            print(f"👻 {exc}", file=sys.stderr)
            # Files an earlier root run left are named here: this start ends before
            # the after-ready notice that would name them.
            from kiro_crew.data_home_owner import print_if_data_home_not_owned

            print_if_data_home_not_owned(config_dir())
            # A live holder is a sibling gateway already serving this home, so
            # retrying can only meet the same refusal: exit the code the systemd
            # unit's RestartPreventExitStatus= names (service/linux_unit.py) and let
            # the supervisor stand down. Every other refusal is one a later
            # attempt may find cleared, so it keeps the restartable exit 1.
            sys.exit(LIVE_HOLDER_EXIT_CODE if exc.live_holder else 1)
        from kiro_crew.lts_boot import SignInRefused

        sign_in_refused: SignInRefused | None = None
        try:
            # Only now, holding the lock, move the previous run's log aside: a
            # start refused above must never rotate a running gateway's log.
            _start_gateway_log_after_lock()
            if live_target_exec:
                logger.info("live target in use; handed over by exec")
            # From here a print() that waits on a paused terminal would stall the loop.
            move_console_off_loop()
            # Windows: every spawn on this loop builds its child off-loop.
            asyncio.run(_gateway(**gw_kwargs), loop_factory=gateway_loop_factory())
        except SignInRefused as refused:
            sign_in_refused = refused
        finally:
            try:
                _gw_lock.release()
            finally:
                restore_console()
        # Once the lock is released: the sign-in screen takes its own.
        _sign_in_after_refusal(args, sign_in_refused)
    elif args.command == "setup":
        _lazy_command("_setup")(
            agent_only=getattr(args, "agent_only", False),
            electron_only=getattr(args, "electron_only", False),
            clean=getattr(args, "clean", False),
            slack=getattr(args, "slack", False),
            whatsapp=getattr(args, "whatsapp", False),
        )
    elif args.command == "doctor":
        # Doctor's rows are print() calls and its probes log WARNING records to
        # stderr, which CPython writes at once. Captured (a pipe or a file),
        # stdout is block-buffered, so a record lands inside a half-written
        # row; written line by line, a record can fall only between rows.
        platform_compat.ensure_line_buffered_stdout()
        try:
            _lazy_command("_doctor")(
                platform_boot_error=_platform_boot_error,
                bundle=getattr(args, "bundle", False),
                reconcile_memory=getattr(args, "reconcile_memory", False),
            )
        finally:  # doctor ends in sys.exit(1) when it found an issue
            print_doctor_held_back_line()
    elif args.command == "ledger-sweep":
        # Lazy on purpose, through ``importlib``: the store modules behind the
        # sweep are not part of the CLI's start-up cost.
        importlib.import_module("kiro_crew.ledger_sweep").run_command(
            purge=args.purge,
            older_than_days=args.older_than_days,
            purge_unreadable=args.purge_unreadable,
        )
    elif args.command == "tmp":
        importlib.import_module("kiro_crew.temp_reclaim").run_command(
            args.paths, dry_run=args.dry_run
        )
    elif args.command == "manifest":
        _lazy_command("_manifest")(
            alias=getattr(args, "alias", None),
            output=getattr(args, "output", None),
            url=getattr(args, "url", False),
        )
    elif args.command == "cron":
        from kiro_crew.cli_commands_cron import _cron

        _cron(args)
    elif args.command == "resource-subs":
        from kiro_crew.cli_resource_subs import resource_subs

        resource_subs(args)
    elif args.command == "spawn":
        from kiro_crew.cli_commands_gateway_api import _spawn

        _spawn(args)
    elif args.command == "models":
        from kiro_crew.cli_models import _models

        sys.exit(_models(args))
    elif args.command == "run":
        from kiro_crew.cli_server import _run_task

        asyncio.run(_run_task(args))
    elif args.command == "learn":
        from kiro_crew.cli_commands_learn import _learn

        _learn(args)
    elif args.command == "trace":
        if args.trace_action == "list":
            from kiro_crew.tracing.render import trace_list

            trace_list(args)
        else:
            from kiro_crew.tracing.render import trace_show

            trace_show(args)
    elif args.command == "skills":
        from kiro_crew.cli_skills import _skills

        _skills(args)
    elif args.command == "artifact":
        from kiro_crew.cli_commands_gateway_api import _artifact

        _artifact(args)
    elif args.command == "memory":
        from kiro_crew.cli_commands_memory import _memory_cmd

        _memory_cmd(args)
    elif args.command == "mcp-cron":
        from kiro_crew.mcp_cron import run_mcp_server as run_mcp_cron_server

        run_mcp_cron_server()
    elif args.command == "mcp-core":
        from kiro_crew.mcp_core import run_mcp_core_server

        run_mcp_core_server()
    elif args.command == "mcp-computer":
        from kiro_crew.mcp_computer import run_mcp_server as run_mcp_computer_server

        run_mcp_computer_server()
    elif args.command == "mcp-dashboard":
        # This and the opt-in servers below load through importlib in the branch:
        # `kirocrew gateway` boots through this module, and a default-off
        # optional subsystem must not be imported to start it.
        importlib.import_module("kiro_crew.mcp_dashboard").run_mcp_server()
    elif args.command == "mcp-work":
        importlib.import_module("kiro_crew.mcp_work").run_mcp_server()
    elif args.command == "mcp-crew-log":
        importlib.import_module("kiro_crew.mcp_crew_log").run_mcp_server()
    elif args.command == "mcp-debug":
        # Matters most here: kiro_crew.diag may be absent from the build, so an
        # eager import would let a diagnostics gap break `kirocrew gateway`.
        importlib.import_module("kiro_crew.mcp_debug").run_mcp_server()
    elif args.command == "mcp-panel":
        importlib.import_module("kiro_crew.mcp_panel").run_mcp_server()
    elif args.command == "mcp-guide":
        importlib.import_module("kiro_crew.mcp_guide").run_mcp_server()
    elif args.command == "mcp-mate":
        importlib.import_module("kiro_crew.mcp_mate").run_mcp_server()
    elif args.command == "mcp-secrets":
        # Lazily imported like the other opt-in servers, so the gateway boot path
        # never loads the sandboxed forwarder just to exist. It does NOT import
        # the vault -- the vault read happens host-side in the dashboard handler.
        importlib.import_module("kiro_crew.mcp_secrets").run_mcp_server()
    elif args.command.startswith("mcp-") and args.command[4:] in _BUILTIN_NAMES:
        # _run_app_mcp_server is the same helper `kirocrew app mcp <name>` uses:
        # a clean stderr line + exit 1 on ImportError, never a raw traceback.
        from kiro_crew.apps.builtin_adoption import builtin_package_released
        from kiro_crew.cli_commands_app import _run_app_mcp_server

        if builtin_package_released(args.command[4:]):
            # The app now runs from its own repository; the wheel copy's server
            # must not answer for it.
            print(
                "This app is installed from its repository; use `kirocrew app mcp <name>`.",
                file=sys.stderr,
            )
            sys.exit(1)
        _run_app_mcp_server(args.command[4:])
    elif args.command == "computer":
        # Deferred import: ``computer_use.cli`` reaches the driver seam, and the
        # macOS driver loads native frameworks on first use. Keeping it out of
        # cli.py's module imports means every OTHER command — and the whole CI
        # fleet — pays nothing for it.
        from kiro_crew.computer_use.cli import run_computer

        run_computer(getattr(args, "computer_args", []))
    elif args.command == "eval":
        from kiro_crew.agent_sdk.drivers.acp_vocab import AcpError, AcpRuntimeError
        from kiro_crew.agent_sdk.host_auth import for_terminal
        from kiro_crew.cli_commands_eval import _eval_run_flag_refusal, _run_eval, _run_eval_tasks
        from kiro_crew.sandbox import SandboxCeilingUnsealable, SandboxUnavailableError
        from kiro_crew.terminal_safe import safe_terminal_line

        _eval_refusal = _eval_run_flag_refusal(args)
        if _eval_refusal:
            print(f"Error: {_eval_refusal}", file=sys.stderr)
            sys.exit(2)
        if args.scenarios[:1] == ["run"]:
            sys.exit(_run_eval_tasks(args))
        try:
            asyncio.run(_run_eval(args))
        except (
            AcpError,
            AcpRuntimeError,
            SandboxCeilingUnsealable,
            SandboxUnavailableError,
        ) as exc:
            # A scenario or judge session could not start: the backend refused it (a
            # signed-out kiro-cli, a KAS engine that cannot be installed) or the host
            # cannot sandbox it. Its text names what failed, so that one line is the
            # output; the traceback is logged at DEBUG.
            logger.debug("eval: a session could not start", exc_info=True)
            print(f"Error: {safe_terminal_line(for_terminal(str(exc)))}", file=sys.stderr)
            sys.exit(1)
    elif args.command == "security":
        from kiro_crew.cli_commands_security import _security

        _security(args)
    elif args.command == "tailnet":
        from kiro_crew.cli_commands_tailnet import _tailnet

        _tailnet(args)
    elif args.command == "project-settings":
        from kiro_crew.project_settings_cli import run as _project_settings

        _project_settings(args)
    elif args.command == "remote-control":
        from kiro_crew.remote_control.cli import run as _remote_control

        _remote_control(args)
    elif args.command == "telemetry":
        from kiro_crew.cli_commands_telemetry import _telemetry

        _telemetry(args)
    elif args.command == "policy":
        from kiro_crew.cli_commands_security import _policy

        _policy(args)
    elif args.command == "knowledge":
        from kiro_crew.cli_knowledge import _knowledge as knowledge_command

        sys.exit(knowledge_command(args))
    elif args.command == "secrets":
        from kiro_crew.cli_commands_secrets import _handle_secrets

        _handle_secrets(args)
    elif args.command == "pod":
        from kiro_crew.cli_commands_pod import _pod

        _pod(args)
    elif args.command == "update":
        if getattr(args, "action", None) == "approve":
            from kiro_crew.cli_server_requests import _update_approve

            _update_approve()
        else:
            from kiro_crew.cli_server_update import _update

            _update(force=args.force, release=args.release)
            # A manual update that finished is the fix for a failed boot apply.
            from kiro_crew import update_next_start

            try:
                update_next_start.clear_error()
            except OSError:
                pass  # the notice stays; the update itself succeeded
    elif args.command == "stop":
        from kiro_crew import kept_grants
        from kiro_crew.cli_server_stop import _stop

        if args.expect_pid is not None or getattr(args, "keeps_grants", False):
            # The desktop app's pid-pinned stop, which it runs before an update and to
            # restart a stuck gateway, and its "Stop and restart" of an older gateway
            # (``--keeps-grants``): not a stop the user chose, so grants are kept.
            keeps = bool(getattr(args, "keeps_grants", False))
            _stop(args.port, expect_pid=args.expect_pid, keeps_grants=keeps)
        else:
            # The mark always lands in this data home: a spurious one ends only this
            # home's kept grants, the safe direction. A --port gateway this home
            # cannot prove is its own may use another home, so the user is told.
            if args.port is not None and not kept_grants.port_in_this_home(args.port):
                print(
                    f"Note: could not confirm the gateway on port {args.port} uses this "
                    "data home. If it uses another one, its kept YOLO and chat trust stay "
                    "on: run kirocrew stop with its KIROCREW_HOME set to end them."
                )
            kept_grants.run_user_stop(
                lambda: _stop(args.port, expect_pid=args.expect_pid), via="cli"
            )
            # A headless Windows desktop install installs an update armed for it
            # once a person stops the gateway; on every other install this is a no-op.
            from kiro_crew.cli_desktop_update import apply_after_stop

            apply_after_stop()
    elif args.command == "restart":
        if args.max_wait is not None and not args.when_idle:
            print("❌ --max-wait applies only with --when-idle.", file=sys.stderr)
            sys.exit(2)
        if args.when_idle:
            from kiro_crew.cli_restart_idle import _restart_when_idle

            _restart_when_idle(args.port, max_wait_secs=args.max_wait)
        else:
            from kiro_crew.cli_server_restart import _restart

            _restart(args.port)
    elif args.command == "resume":
        from kiro_crew.cli_resume import resume_cmd

        resume_cmd(args)
    elif args.command == "gateway-pid":
        from kiro_crew.cli_server_stop import _gateway_pid

        _gateway_pid(args.port)
    elif args.command == "mcp":
        from kiro_crew.cli_commands_mcp import mcp_cmd

        rc = mcp_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "service":
        from kiro_crew.cli_server_service import _service_cmd

        sys.exit(_service_cmd(args))
    elif args.command == "sandbox":
        from kiro_crew.cli_server_service import _sandbox_cmd

        sys.exit(_sandbox_cmd(args))
    elif args.command == "kas":
        from kiro_crew.cli_kas import kas_cmd

        sys.exit(kas_cmd(args))
    elif args.command == "cloud":
        try:
            sys.exit(handle_cloud(args))
        finally:  # a verb can also end in sys.exit(1)
            print_cloud_held_back_line()
    elif args.command == "crew-bundle":
        from kiro_crew.crew_packaging.build import main as crew_bundle_main

        sys.exit(crew_bundle_main(args.crew_bundle_args, prog="kirocrew crew-bundle"))
    elif args.command == "logs":
        from kiro_crew.cli_server_service import _logs_cmd

        _logs_cmd(args)
    elif args.command == "token":
        # From the owner, not the ``cli_server`` facade: the facade's own imports
        # (session, context, vector memory) cost ~1,200 modules ``token`` never uses.
        from kiro_crew.cli_server_requests import _token

        _token(args)
    elif args.command == "grants":
        from kiro_crew.cli_server_requests import _grants

        _grants(args)
    elif args.command == "connected-computer":
        from kiro_crew.connected_computers.cli import run as connected_computer_cmd

        sys.exit(connected_computer_cmd(args))
    elif args.command == "open":
        from kiro_crew.cli_open import cmd_open

        sys.exit(cmd_open(args))
    elif args.command == "logout":
        from kiro_crew.cli_server_requests import _logout, resolve_client_port

        # An omitted --link (None) revokes everything and a given one, blank
        # included, is passed on for `_logout` to judge, so the two stay apart.
        link = getattr(args, "link", None)
        port = resolve_client_port(args.port)
        if link is None:
            _logout(port)
        else:
            _logout(port, link)
    elif args.command == "status":
        # From the owner, as ``token`` above.
        from kiro_crew.cli_server_status import _status

        _status(args)
    elif args.command == "usage":
        from kiro_crew.cli_commands_usage import _usage_report

        _usage_report(args)
    elif args.command == "consolidate":
        from kiro_crew.cli_knowledge import _consolidate_cmd as consolidate_command

        consolidate_command(args)
    elif args.command == "config":
        _config_cmd(args)
    elif args.command == "perf":
        rc = perf_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "bench":
        rc = bench_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "desktop":
        rc = desktop_cmd(args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "snapshot":
        from kiro_crew.snapshot import snapshot_main

        rc = snapshot_main(parsed=args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "restore":
        from kiro_crew.snapshot import restore_main

        rc = restore_main(parsed=args)
        if rc:
            raise SystemExit(rc)
    elif args.command == "agent":
        from kiro_crew.cli_commands_agent import _handle_agent

        _handle_agent(args)
    elif args.command == "workspace":
        from kiro_crew.cli_commands_workspace import _handle_workspace

        _handle_workspace(args)
    elif args.command == "app":
        from kiro_crew.cli_commands_app import _handle_app

        _handle_app(args)
    elif args.command == "acceptance-check":
        sys.exit(current_context().acceptance_checks.run_acceptance_check(args.check, args.ref))
    else:
        print(BANNER)
        parser.print_help()


# NOTE: ``cli_commands`` and ``cli_server`` are deliberately NOT
# imported at module scope. ``cli_commands`` costs ~556 ms and ``cli_server``
# ~549 ms (it pulls ``slack.gateway``), and the MCP stdio servers
# (``kirocrew mcp-core`` / ``mcp-cron`` / ``mcp-computer``) — which dispatch
# through this module and hold its imports RESIDENT for their whole lifetime —
# need neither. Every name from ``cli_server`` or a ``cli_commands_*`` owner is
# imported inside the one ``main()`` dispatch branch that uses it, and no branch
# imports the ``cli_commands`` facade. ``test_cli_lazy_imports.py`` ratchets
# this: a new module-scope import that reaches them fails the suite.
from kiro_crew import cli_parser_admin, cli_parser_agent, cli_parser_gateway  # noqa: E402
from kiro_crew.cli_bench import bench_cmd, register_bench_parser  # noqa: E402
from kiro_crew.cli_chat_stdin import StdinMessageError, resolve_chat_message  # noqa: E402
from kiro_crew.cli_cloud import add_size_choices as _cloud_size_choices  # noqa: E402, F401
from kiro_crew.cli_cloud import handle_cloud  # noqa: E402
from kiro_crew.cli_config import _config_cmd  # noqa: E402
from kiro_crew.cli_desktop import desktop_cmd, register_desktop_parser  # noqa: E402
from kiro_crew.cli_gateway_boot import (  # noqa: E402
    _diagnostic_bind_address,
    _diagnostic_port,
    _install_child_watcher,
    _isolate_test_mode_kiro_home,
    _refuse_unpersistable_data_home,
    _resolve_gateway_args,
)
from kiro_crew.cli_jail import _JAILED_COMMANDS, _jail_reexec_gate  # noqa: E402
from kiro_crew.cli_logging import (  # noqa: E402
    _setup_cli_logging,
    _start_gateway_log_after_lock,
    print_cloud_held_back_line,
    print_doctor_held_back_line,
)
from kiro_crew.cli_perf import perf_cmd, register_perf_parser  # noqa: E402

# ── The split-out owners ──
# This module is the ``kirocrew`` entry point and the facade of the code split out of it:
# ``main`` keeps the prologue, the top-level parser with the ``gateway`` command and the
# internal ``mcp-*`` servers, the boot steps and the dispatch chain; every other command's
# arguments come from a registrar (a ``cli_parser_*`` module's, or ``perf``, ``bench`` and
# ``desktop`` from their own modules), and the helpers live in the owners
# below. Every name this module held still resolves as ``kiro_crew.cli.<name>``: an owner's
# name is served from the owner that binds it, and a write through this module
# (``monkeypatch.setattr``, ``mock.patch``) reaches every owner holding the name
# (``kiro_crew._facade_mirror``). Owners never import this module, nor each other.
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.cli_logging",
    "kiro_crew.cli_jail",
    "kiro_crew.cli_gateway_boot",
    "kiro_crew.cli_knowledge",
)
#: Lazy owner -> every name it binds. Only ``knowledge`` and ``consolidate`` run its code,
#: and its imports (history, session, memory, the knowledge store) cost about 240 ms, so
#: it loads on the first read or write of one of these names instead of on every start.
_LAZY_OWNERS = {
    "kiro_crew.cli_knowledge": (
        "ConversationLog HistoryConsolidator KiroCrewConfig KnowledgeStore MemoryStore"
        " SessionManager SkillsLoader _PEER_LEASE_POLL_SECS _consolidate_cmd _knowledge"
        " _knowledge_stats _lease_holder_is_live asyncio build_provider_factory config_dir"
        " dedup_sweep display_width json knowledge_store logger logging sel sys time"
    ).split(),
}
for _owner in _OWNERS:
    if _owner not in _LAZY_OWNERS:
        importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
#: Command function -> the module that defines it. This module runs those modules only
#: for ``chat``, ``setup``, ``doctor`` and ``manifest``, so each one loads on the first
#: read of one of its names (``__getattr__`` below) instead of on every start, and
#: ``main()`` reads each function through this module, so a patch set on it is what runs.
_LAZY_COMMANDS = {
    "_run_chat": "kiro_crew.cli_chat",
    "_doctor": "kiro_crew.cli_doctor",
    "_setup": "kiro_crew.cli_setup",
    "_manifest": "kiro_crew.cli_setup",
    "_fix_shell_profiles": "kiro_crew.cli_setup",
}


def __getattr__(name: str) -> object:
    """Load a function of :data:`_LAZY_COMMANDS` from its module on its first read.

    The function is then bound here, as an import at module scope binds it, so a later
    write (a patch) stays on this module. Every other name is declined, and the mirror
    answers the ones it holds; the install below refuses a resolver that answers one.
    """
    module = _LAZY_COMMANDS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """This module's names, the functions of :data:`_LAZY_COMMANDS` not read yet included."""
    return sorted(set(globals()) | set(_LAZY_COMMANDS))


def _lazy_command(name: str) -> Callable[..., object]:
    """Command function *name*, read through this module: a patch set on it wins."""
    return getattr(sys.modules[__name__], name)


_EXPORTS.update(
    _facade_mirror.install(sys.modules[__name__], _OWNERS, excluded=(), lazy=_LAZY_OWNERS).served
)
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew import console_streams  # noqa: F401
    from kiro_crew.cli_jail import (  # noqa: F401
        _JAILED_ENV_MARKER,
        _already_jailed,
        _child_argv,
        _refuse_unjailed,
    )
    from kiro_crew.cli_knowledge import (  # noqa: F401
        _PEER_LEASE_POLL_SECS,
        _consolidate_cmd,
        _knowledge,
        _knowledge_stats,
    )
    from kiro_crew.cli_logging import (  # noqa: F401
        _CONSOLE_DRAIN_TIMEOUT,
        _CONSOLE_FORMAT,
        _CONSOLE_OFF_LOOP_COMMANDS,
        _CONSOLE_QUEUE_LISTENER,
        _CONSOLE_QUEUE_MAX,
        _GATEWAY_LOG_DETACHED,
        _GATEWAY_LOG_HANDLER,
        _GATEWAY_LOG_MAX_BYTES,
        _LOG_ERROR_STREAK_LIMIT,
        _LOG_FATAL_ERRNOS,
        _LOG_QUEUE_LISTENER,
        _LONG_LIVED_COMMANDS,
        _OWN_STREAM_ATTR,
        _chat_console_filter,
        _CliLogQueueHandler,
        _ConsoleQueueHandler,
        _ConsoleQueueListener,
        _CountingConsoleFilter,
        _fd_is_regular_file,
        _fd_targets_file,
        _FdTrackingRotatingFileHandler,
        _FileLogQueueListener,
        _flush_file_log_queue,
        _forget_at_shutdown,
        _GatewayConsoleFormatter,
        _held_back_by,
        _kept_on_console,
        _move_console_echo_off_loop,
        _not_a_terminal_notice,
        _own_stream,
        _prune_older_boot_logs,
        _redirect_fds_to,
        _release_own_streams,
        _rotate_boot_logs,
        _stop_console_queue_listener,
        _stop_file_log_listener,
        _stop_log_queue_listener,
        _under_kiro_crew,
        drain_log_queue_before_hard_exit,
        flush_log_queue_before_exec,
    )
    from kiro_crew.config.migration import GATEWAY_LOG_ONLY  # noqa: F401
    from kiro_crew.config.paths import peek_data_home  # noqa: F401
    from kiro_crew.config.resolution import NOT_UTF8_AT, NOT_UTF8_NOTICE  # noqa: F401
    from kiro_crew.history import ConversationLog, HistoryConsolidator  # noqa: F401
    from kiro_crew.history_consolidation import _lease_holder_is_live  # noqa: F401
    from kiro_crew.knowledge import store as knowledge_store  # noqa: F401
    from kiro_crew.knowledge.dedup import dedup_sweep  # noqa: F401
    from kiro_crew.knowledge.store import KnowledgeStore  # noqa: F401
    from kiro_crew.memory import MemoryStore  # noqa: F401
    from kiro_crew.messaging.tables import display_width  # noqa: F401
    from kiro_crew.sel import sel  # noqa: F401
    from kiro_crew.session import SessionManager  # noqa: F401
    from kiro_crew.skills import SkillsLoader  # noqa: F401
