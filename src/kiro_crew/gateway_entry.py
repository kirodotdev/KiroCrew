"""``kirocrew gateway``: every step of a gateway start, ahead of its event loop.

:func:`start` is the one list of those steps. ``kiro_crew.cli.main`` calls it once it has
read the command line. The two entry points (``kiro_crew._bootstrap``,
``kiro_crew/__main__.py``) skip that module for a plain gateway command line
(:func:`slim_gateway`), because it loads every other command and builds each one's
parser before it can read ``gateway``. A distribution that wraps the start and calls
``cli.main`` itself takes the same steps in the same order.

What only some starts need loads where they need it: the service package for a live
target, the stall watchdog for an inherited alarm, the sign-in screen for an LTS build.

Split out of ``kiro_crew.cli``, which stays the import path and the patch target: every
name here is reached as ``kiro_crew.cli.<name>``, and a patch through that facade reaches
this module (``kiro_crew._facade_mirror``). Nothing here imports the facade.
"""

from __future__ import annotations

# Ensure SSL certs are found before any library caches its SSL context, and drop the
# inherited llama.cpp path before any thread or child process exists: a concurrent
# environment snapshot can observe a removal between enumerating and reading the key.
# The console script reaches this module with neither done.
from kiro_crew import _llama_lib_path, _ssl_compat

_ssl_compat._ensure_ssl_certs()
_llama_lib_path.drop_inherited_lib_path()

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from collections.abc import Callable

from kiro_crew import platform_compat
from kiro_crew.cli_gateway_arguments import NotAGatewayStart, gateway_parser
from kiro_crew.cli_gateway_boot import (
    _diagnostic_bind_address,
    _diagnostic_port,
    _drop_backend_identity,
    _install_child_watcher,
    _isolate_test_mode_kiro_home,
    _refuse_unpersistable_data_home,
    _resolve_gateway_args,
)
from kiro_crew.cli_logging import _setup_cli_logging, _start_gateway_log_after_lock
from kiro_crew.cli_prologue import (
    _exit_on_pending_save,
    after_arguments,
    before_arguments,
    refuse_failed_composition,
)
from kiro_crew.config import KiroCrewConfig, config_dir, ensure_data_home
from kiro_crew.console_streams import move_console_off_loop, restore_console
from kiro_crew.crash_guard import enable_faulthandler
from kiro_crew.crash_guard import install as _install_crash_guard
from kiro_crew.env import git_build_info
from kiro_crew.executors import size_path_resolver_for_gateway
from kiro_crew.gateway_lock import LIVE_HOLDER_EXIT_CODE, GatewayLock, GatewayLockError
from kiro_crew.platform import PlatformCompositionError, boot_platform
from kiro_crew.platform_compat_offloop_spawn import gateway_loop_factory
from kiro_crew.preflight import run_preflight_checks
from kiro_crew.seed import seed_cmd

# The facade's logger, by name: records from here carry ``kiro_crew.cli``.
logger = logging.getLogger("kiro_crew.cli")

#: ``service.live_target``'s pointer file, what it holds with no target set, and the
#: variable its hand-over sets, spelled here so a start with none of them does not load
#: the service package to find out. The Linux sandbox leaves the empty pointer in every
#: home. ``test_gateway_entry`` pins each to that module.
_LIVE_TARGET_FILE = "live_target.json"
_NO_LIVE_TARGET = {"checkout": None}
_LIVE_TARGET_HANDED_OVER = "KIROCREW_LIVE_EXECED"

#: The same for the record of a Windows desktop installer
#: (``desktop_installer_update.RESULT_FILE``), the stamp of that install
#: (``NSIS_DISTRIBUTION`` there) and the variable the desktop app sets on its
#: own gateway (``update_boot_apply.DESKTOP_HOSTED_ENV``).
_INSTALL_RECORD = "desktop_update_result.json"
_LEFT_STOPPED = "desktop_start_left_stopped"
_WINDOWS_INSTALLER_DIST = "nsis"
_DESKTOP_HOSTED = "KIROCREW_DESKTOP_GATEWAY"


def slim_gateway(argv: list[str]) -> Callable[[], None] | None:
    """The start for ``kirocrew <argv>``, or ``None`` when ``kiro_crew.cli`` must read it.

    Taken: ``gateway`` and options of its own that parse. Anything else, a mistyped option
    and ``--help`` included, is the full parser's, so its answer is the one the person gets.
    """
    if argv[:1] != ["gateway"]:
        return None
    began = time.monotonic()
    try:
        args = gateway_parser().parse_args(argv[1:])
    except NotAGatewayStart:
        return None
    args.command, args.verbose = "gateway", 0

    @_exit_on_pending_save
    def run() -> None:
        before_arguments()
        after_arguments(args)
        start(args, began=began)

    return run


def maybe_reexec(argv: list[str]) -> bool:
    """``service.live_target.maybe_reexec``, for a start that has a live target or that one
    handed over. No other start is one, so for it the answer is ``False``."""
    if _LIVE_TARGET_HANDED_OVER not in os.environ:
        try:
            if json.loads((config_dir() / _LIVE_TARGET_FILE).read_bytes()) == _NO_LIVE_TARGET:
                return False
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            pass  # it says what is wrong with the pointer
    from kiro_crew.service.live_target import maybe_reexec as hand_over

    return hand_over(argv)


def end_start_during_install(args: argparse.Namespace) -> None:
    """``desktop_start_after_install.end_start_during_install``, for a start of the
    Windows desktop install without its app that finds an installer's record, or the
    marker of a start that waited for one in vain. No other start loads the updater.

    Every Windows start takes that marker, the app's own included: a gateway starts now,
    so the marker is stale for ``kirocrew status``. The start whose removal of it worked
    is the one that says so, so two starts at once do not both.
    """
    if not platform_compat.IS_WINDOWS:
        return
    home = config_dir()
    try:
        (home / _LEFT_STOPPED).unlink()
        left_stopped = True
    except OSError:
        left_stopped = False
    if os.environ.get(_DESKTOP_HOSTED):
        return
    if not (left_stopped or (home / _INSTALL_RECORD).exists()):
        return
    from kiro_crew.beacon import distribution

    if distribution() != _WINDOWS_INSTALLER_DIST:
        return  # another Kiro Crew on this data home
    from kiro_crew.platform.desktop_start_after_install import end_start_during_install as end

    end(args, left_stopped=left_stopped)


def disarm_inherited_alarm() -> bool:
    """``loop_watchdog.disarm_inherited_alarm``, for a start that inherited a deadline."""
    pending = getattr(signal, "getitimer", None)  # Windows has no process alarm
    if pending is None or pending(signal.ITIMER_REAL)[0] == 0.0:
        return False
    from kiro_crew.dashboard.loop_watchdog import disarm_inherited_alarm as disarm

    return disarm()


def start(args: argparse.Namespace, *, began: float | None = None) -> None:
    """Start the gateway *args* asks for, and return once it has stopped.

    The process has run ``cli_prologue``'s steps and nothing else of its own.
    *began*, about when the process did, is for the entry points' own start
    (:func:`slim_gateway`), which may be a staged one (:mod:`kiro_crew.staged_start`). A
    caller that wraps ``cli.main`` gets every module loaded before anything is answered.
    """
    # Cap glibc malloc arenas before the gateway starts any thread pool: an
    # uncapped glibc gives a busy thread its own 64 MiB arena heaps, and on a
    # many-core host those idle heaps were most of the gateway's RSS. In-process
    # so every launcher (service unit, pod, detached, live re-exec) gets it; an
    # operator's MALLOC_ARENA_MAX wins. No-op off Linux/glibc. The cap only
    # holds while this process is still single-threaded, so nothing that can
    # start a thread may run above this call; test_malloc_arena_limit pins it.
    # The outcome is logged once logging is configured below.
    arena_cap = platform_compat.limit_malloc_arenas()
    # Only the gateway keeps the full path-resolver pool, and before anything
    # below can build it. A module setting, not an environment variable, so
    # the processes the gateway starts keep the floor.
    size_path_resolver_for_gateway()

    # Only the gateway command: an app backend runs other commands through ``cli.main``
    # and keeps its own identity.
    _drop_backend_identity()

    # The live target (Dev Fleet "Make live") is a pointer file, not an edit to
    # this process's service definition — so it is resolved HERE, by the process
    # itself. This must stay the FIRST thing the gateway does after argv is
    # known, bar the persistence preflight, which holds no lock and binds nothing:
    # the gateway lock is not held yet and no socket is bound, so exec'ing
    # away leaves nothing half-done. It returns (and we boot the installed build)
    # whenever there is no usable target, so a bad pointer can never leave the
    # host with no gateway. Gateway only: a plain CLI invocation must keep running
    # the install the user typed, not a worktree someone made live.
    _refuse_unpersistable_data_home()
    live_target_exec = maybe_reexec(sys.argv[1:])
    # As early as this: the installer ends every program that runs from the install.
    end_start_during_install(args)
    staged = False
    if began is not None:
        from kiro_crew import staged_start

        staged = staged_start.wanted(args, live_target=live_target_exec)
    # numpy sizes its BLAS pool when it loads: one thread per core, each
    # spinning after every product the gateway's vector scoring runs. Load
    # it here with a one-thread pool, in the image that will serve, before
    # anything below imports it and before this process has a second
    # thread or a child. Not an environment default like the mcp-* servers'
    # (``cli.main``): the gateway's children would inherit it.
    # A staged start loads it behind its page, before it starts a child.
    from kiro_crew.numpy_blas_pool import load_numpy_single_threaded

    if not staged:
        load_numpy_single_threaded()

    # ``gateway --seed <fixture>`` runs BEFORE ``KiroCrewConfig.load()`` and the
    # file-log handler: both call ``config_dir()``, which ``mkdir``s $KIROCREW_HOME
    # and would break ``shutil.copytree``'s empty-target contract. A failed seed
    # exits with its own code rather than start a gateway on a half-seeded home.
    #
    # ``is not None``, not truthiness: ``--seed ""`` must reach
    # ``_resolve_fixture("")``, which refuses it, instead of silently skipping.
    if getattr(args, "seed", None) is not None:
        rc = seed_cmd(args)
        if rc != 0:
            sys.exit(rc)

    # Resolve (and on an upgraded install, MIGRATE) the data home now, on the main
    # thread before any asyncio loop: the legacy→~/.kiro/crew migration blocks
    # (copytree under a file lock) and would stall the loop if a lazy first
    # config_dir() ran it there. Process-cached, so later calls are cheap. After
    # the --seed guard (seeding needs an empty target).
    ensure_data_home()
    _setup_cli_logging(args.command, args.verbose)
    platform_compat.log_malloc_arena_cap(arena_cap)

    # Before companion code can repoint SSH_AUTH_SOCK.
    from kiro_crew.mcp_gateway.agent_socket import record_boot_agent_socket

    record_boot_agent_socket()
    # Before the platform boot below can resolve the Kiro home.
    _isolate_test_mode_kiro_home(args)

    # Resolve + install the PlatformContext ONCE, before any service. Standalone (no
    # companion, no KIROCREW_PROFILE) composes the all-defaults context;
    # ``boot_platform`` is idempotent so the later ``run_gateway`` boot is a no-op.
    cfg: KiroCrewConfig | None = None
    try:
        cfg = KiroCrewConfig.load()
        boot_platform(cfg)
    except PlatformCompositionError as exc:
        # Fail-closed: a non-standalone profile that cannot compose (companion
        # missing/rejected/version-mismatched) MUST NOT silently downgrade to
        # open-source defaults. PluginAdmissionError is one of these.
        #
        # LTS build, nobody signed in: the sign-in screen runs and this exits (0
        # once signed in). Returns for any other failure.
        _serve_sign_in_first(args, exc)
        refuse_failed_composition(exc)
    except Exception:
        # Standalone boot never raises; only genuinely-unexpected errors reach
        # here, and the standalone edition must not break on a corrupt config.
        logging.getLogger("kiro_crew").debug("platform boot deferred", exc_info=True)

    if staged and not (cfg is not None and staged_start.fits(cfg)):
        staged = False
        load_numpy_single_threaded()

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
    # HERE, for the gateway alone — not in boot_platform (which runs for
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
    if not staged:
        # AFTER KIROCREW_PROJECT_DIR detection (``cli_prologue``): git reads it.
        from kiro_crew.gateway_early_start import start_early

        early = start_early(git_build_info)
        gw_kwargs["mise_env"] = early.mise
        # Deferred imports: ``dashboard.state`` pulls numpy (~56 MB) and ``cli_server``
        # slack.gateway; no other subcommand (and no MCP stdio server) pays for them.
        # First what a staged start needs first: the next one imports in this one's order
        # (``gateway_imports``).
        # isort: split
        import kiro_crew.dashboard.first_stage_chat  # noqa: F401

        # isort: split
        from kiro_crew.cli_server import _gateway
        from kiro_crew.dashboard.state import set_build_info

        set_build_info(early.build_info.result())  # before the loop's first reader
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
        # Windows: every spawn on either loop builds its child off-loop.
        if staged and cfg is not None and began is not None:
            # The home's ``.env``, in the environment before the listener opens: the port,
            # among others, is read from there.
            cfg.load_credentials(resolve=False)
            # The steps left out above run on the loop, behind the page.
            asyncio.run(
                staged_start.run(cfg, gw_kwargs, began=began), loop_factory=gateway_loop_factory()
            )
        else:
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
