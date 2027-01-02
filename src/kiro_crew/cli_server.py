"""CLI server lifecycle commands (update, stop, logout, gateway, run) and their facade."""

from __future__ import annotations

import argparse
import asyncio
import codecs
import enum
import http.client
import importlib as _importlib
import io
import json
import logging
import math
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

if TYPE_CHECKING:
    import concurrent.futures

    import kiro_crew.dashboard.first_stage

import kiro_crew._facade_mirror as _facade_mirror
from kiro_crew import __version__, dep_sync, platform_compat
from kiro_crew.beacon import distribution, is_default_home
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import (
    _session_work_dir,
    build_provider_factory,
    config_dir,
    config_path,
    read_local_secret,
)
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import tailnet_serve
from kiro_crew.dashboard.origin import (
    dashboard_origin,
    resolve_dashboard_host,
)
from kiro_crew.dashboard.tailnet import is_governance_pinned_off, tailnet_origin
from kiro_crew.dashboard.token_auth import parse_duration
from kiro_crew.dashboard.urls import DASHBOARD_HTML_NOT_FOUND_MARKER, dashboard_socket_path
from kiro_crew.embeddings import (
    make_sync_embed_fn,
    model_file_present,
    store_embedding_space_is_stale,
)
from kiro_crew.env import activate_mise, resolved_command_casing
from kiro_crew.frontend import build_frontend_sync, ensure_dev_dist_symlink
from kiro_crew.gateway_lock import LockProbeError, lock_holder
from kiro_crew.git_divergence import (
    UNREADABLE_UNPARSEABLE,
    DivergenceUnreadable,
    count_divergence_sync,
)
from kiro_crew.history import ConversationLog, HistoryConsolidator
from kiro_crew.hooks import HookManager, hooks_config_from_config_dict
from kiro_crew.instances import run_marker
from kiro_crew.kiro_cli import PATH_ONLY_INSTALL_NOTE, is_bundled_kiro_cli, pin_kiro_cli
from kiro_crew.learn import LessonStore
from kiro_crew.loopback_http import loopback_urlopen, tcp_verified_urlopen, unix_socket_urlopen
from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self, get_peer_pid
from kiro_crew.memory import MemoryStore
from kiro_crew.owner_only_files import owner_only_opener
from kiro_crew.platform.update_capability import (
    EXTERNALLY_MANAGED_MESSAGES,
    MANAGED_BY_GIT,
    derive_capability,
)

# Client-side port resolution lives in kiro_crew.port_resolution, a light leaf
# module the MCP stdio server can import without paying for this module's
# import graph. Re-exported here (not merely used) because this namespace is
# the historical public surface: external callers and a large body of tests
# import and patch these names as ``kiro_crew.cli_server.<name>``, and the
# chain's internal calls deliberately resolve through this namespace whenever
# it is loaded (see port_resolution._patchable) so those patches keep
# intercepting.
from kiro_crew.port_resolution import (  # noqa: F401
    _KIROCREW_SERVER_SUBCOMMANDS,
    _args_look_like_kirocrew,
    _basename_stem,
    _config_url_port,
    _gateway_owns_port,
    _is_kirocrew_process,
    _marker_port,
    resolve_client_port,
    resolve_client_port_ex,
    resolve_client_port_src,
)
from kiro_crew.preflight import run_preflight_checks
from kiro_crew.sel import sel
from kiro_crew.service import controller as service_controller
from kiro_crew.service import linux as svc_linux
from kiro_crew.service import macos as svc_macos
from kiro_crew.service.common import (
    RESTART_NOT_UP,
    RESTART_REFUSED,
    RESTART_UNCONFIRMED,
    SERVICE_NAME,
    Platform,
    current_platform,
)
from kiro_crew.session import SessionManager
from kiro_crew.skill_usage import register_skill_read_observer
from kiro_crew.skills import SkillsLoader
from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.taskrunner import TaskRunner
from kiro_crew.vector_memory import VectorMemoryStore

# NOTE: wheel_engine is imported lazily inside _update_wheel(), not here — it
# pulls the manifest-verify / crypto path, and `kirocrew gateway` imports this
# module on the boot path before the dashboard socket binds
# (no-new-work-on-gateway-boot-path).


async def run_gateway(*args, node_check: asyncio.Task[None] | None = None, **kwargs):
    """``slack.gateway.run_gateway``, imported when the gateway starts.

    ``slack.gateway`` pulls the dashboard handlers, numpy and the channel adapters, which
    ``kirocrew stop``, ``logs`` and the other commands that share this module never use.
    The name stays a patch seam of this module.

    *node_check* (:func:`_ensure_supported_node`) runs beside that import and is waited for
    right after it, before anything the gateway starts.
    """
    from kiro_crew.slack.gateway import run_gateway as _run_gateway

    if node_check is not None:
        await node_check
    return await _run_gateway(*args, **kwargs)


def _should_reconcile_launchd_launcher() -> bool:
    """Whether this gateway may repair the shared launchd launcher.

    Only a production instance may. On the desktop bundle's interpreter the
    repair is narrower (:func:`_launchd_launcher_restore_allowed`).

    ``LIVE_PROGRAM`` is a per-user path under Application Support that
    ``KIROCREW_HOME`` does not scope, so a dev, pod, or worktree gateway
    repairing it would repoint the user's REAL agent at its own venv —
    recreating the serving-vs-managed mismatch the reconcile exists to prevent,
    and doing it without the operator ever acting on the production instance.
    ``is_default_home`` is reused rather than re-derived so the two cannot drift
    on what counts as the real home.

    """
    return sys.platform == "darwin" and is_default_home()


def _launchd_launcher_restore_allowed() -> bool:
    """Whether the repair may write a launcher that names this install.

    Not on the desktop bundle's interpreter. The packaged app supplies
    environment its interpreter needs, notably ``PYTHONPYCACHEPREFIX``, which
    keeps bytecode out of the signed bundle. A launcher naming the bundled
    executable would be run by launchd WITHOUT that environment, so the
    interpreter would write ``__pycache__`` inside the app and invalidate its
    signature. The bundle is identified by its interpreter's location
    (:func:`platform_compat.is_bundled_interpreter`), which is the one runtime
    reading of the packaging layout.

    The bundle may still move a launcher off a Toolbox version folder onto the
    Toolbox launcher, or add, switch or drop the app step of an existing
    launcher: none of these names the bundled Python interpreter, and a Toolbox
    install on macOS runs this bundle, so it is the only gateway that can heal
    its own service after an update removed the folder.
    """
    return not platform_compat.is_bundled_interpreter()


async def _ensure_supported_node() -> None:
    """Find or install the Node that MCP servers, app backends and frontend builds run on.

    Done before the gateway starts anything (:func:`run_gateway` waits for it): the specs,
    the MCP probe and the app backends each resolve Node once, so one made during an install
    would stay without it. Off the event loop: a timed-out probe also waits for the tree it
    started to stop.
    """
    import threading  # here, not at module level: this facade's runtime imports are frozen

    from kiro_crew import env
    from kiro_crew.cli_gateway_boot import _ensure_node, _node_ok  # read here: a patch seam

    stop = threading.Event()

    def check() -> None:
        if _node_ok(stop=stop) or stop.is_set():
            return
        _ensure_node(stop=stop)
        # Both lookups are cached for the process: one made meanwhile missed this Node.
        env.node_bin_dirs.cache_clear()
        env._node_all_bin_dirs.cache_clear()

    worker = asyncio.ensure_future(asyncio.to_thread(check))
    try:
        await asyncio.shield(worker)
    finally:
        # A cancelled await (a Ctrl-C) leaves its thread waiting; this ends the probe, and
        # the wait lets it stop what it started before the process goes.
        stop.set()
        await asyncio.wait({worker})


async def _repair_launchd_launcher() -> None:
    """Restore the launchd agent's launcher script; runs once every saved chat is back.

    It sits under Application Support, so a "reset the app" gesture that clears that
    directory leaves the agent loaded with nothing to execute and no in-product way
    back. Self-healing here rather than in the service installer keeps a
    hand-customized plist intact.
    """
    if not _should_reconcile_launchd_launcher():
        return
    try:
        await asyncio.to_thread(
            svc_macos.ensure_live_program, restore_missing=_launchd_launcher_restore_allowed()
        )
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "Could not restore the launchd live-gateway launcher: %s", exc
        )
    await _adopt_app_launch_under_cutover_lock()


def _adopt_app_launch() -> None:
    try:
        svc_macos.adopt_app_launch()
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "Could not rewrite the launchd live-gateway launcher for the app: %s", exc
        )


async def _adopt_app_launch_under_cutover_lock() -> None:
    cutover = await asyncio.to_thread(_importlib.import_module, "kiro_crew.gateway_cutover.cutover")
    async with cutover._MAKE_LIVE_LOCK:
        work = asyncio.get_running_loop().run_in_executor(None, _adopt_app_launch)
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            while not work.done():
                try:
                    await asyncio.wait([work])
                except asyncio.CancelledError:
                    pass
            work.exception()
            raise


async def _gateway(
    *,
    no_dashboard: bool = False,
    headless: bool = False,
    no_crons: bool = False,
    no_tunnel: bool = False,
    no_open: bool = False,
    port_override: str | None = None,
    json_ready: bool = False,
    approval_mode: str | None = None,
    test_mode: bool = False,
    mise_env: concurrent.futures.Future[dict[str, str]] | None = None,
    listener: kiro_crew.dashboard.first_stage.FirstStage | None = None,
) -> None:
    """Load config and start the gateway (dashboard + configured messaging channels).

    *mise_env* is the answer ``gateway_early_start`` asked for before this module was
    imported; without it mise is asked here. *listener* is what a staged start opened
    already (``dashboard/first_stage.py``).
    """
    # Activate mise first, before any other child of this process, so every subprocess we
    # later spawn — MCP servers, script crons, kiro-cli — inherits the user's
    # mise-managed toolchain. Without this, Node-based MCP servers spawn against
    # the system /usr/bin/node (v18 on AL2) and die during `initialize` with a
    # stderr-only "Node version 18 detected" error. No-op when mise is absent.
    # Nothing between the question and here writes to this environment.
    if mise_env is None:
        _mise_changed = activate_mise()
    else:
        changes = await asyncio.wrap_future(mise_env)
        os.environ.update(changes)
        _mise_changed = sorted(changes)
    if _mise_changed:
        logging.getLogger(__name__).info(
            "Activated mise at gateway start (updated %s)", ", ".join(_mise_changed)
        )

    # The path gate's first check needs a resolver child, and it is made on the loop
    # (``LessonStore``). Building the pool returns at once and starts the children from
    # its own thread, so they come up while ``slack.gateway`` is imported.
    from kiro_crew.executors import path_resolve_executor

    path_resolve_executor()

    # Nothing waits for this look, which a dead network home can hold up for good; so a
    # daemon thread, which does not hold up the exit either. Deliberate: started here, not
    # after ready, as the MCP broker fixes its search path during the start. ``start()``
    # waits only until the thread runs, never for the disk.
    import threading  # here, not at module level: this facade's runtime imports are frozen

    from kiro_crew import env

    threading.Thread(target=env.look_for_node_trees, name="kc-node-trees", daemon=True).start()

    # On the PATH mise just set. It takes a child, so it overlaps the config load and the
    # ``slack.gateway`` import; ``run_gateway`` waits for it.
    node_check = asyncio.create_task(_ensure_supported_node())

    # Developer switch, off unless its variable is set on an isolated home.
    from kiro_crew.usage_limit_dev_fakes import install_usage_fake

    install_usage_fake()

    # Resolve the dashboard's React build. Skipped in slack-only mode since no
    # dashboard will be served. When the prebuilt dist/ is missing the gateway
    # has no dashboard shell to serve and returns the "not found" guidance page;
    # build the frontend to restore the full dashboard. Off the event loop: under
    # an edition it waits for the staging lock and copies the whole bundle, and
    # a lock acquire on the loop thread never waits at all.
    if not no_dashboard and await asyncio.to_thread(ensure_dev_dist_symlink) is None:
        logging.getLogger(__name__).warning(
            "Dashboard dist/ not found — the dashboard will show the "
            "'not built' guidance page until the SPA is bundled. "
            "Run `npm ci`, then `npm run build`, in the website/ directory to build "
            "the full dashboard."
        )

    # Not deferrable: a save the last run left half done refuses the default save below and
    # feeds the load its unpublished values. Bound: four small files, whatever the profile.
    from kiro_crew.config import loosening_provenance

    await asyncio.to_thread(loosening_provenance.adopt_interrupted_save)
    # Not deferrable either: every session start reads these two files, and a sandbox holds
    # only a note folder that exists. Bound: two folders; two small files, only after a stop.
    from kiro_crew import mcp_file_save

    await asyncio.to_thread(mcp_file_save.finish_interrupted)
    # A link whose target is gone reads as absent, but it is the owner's file: a
    # default saved through it would replace the owner's settings.
    cfg_file = config_path()
    if not await asyncio.to_thread(lambda: cfg_file.exists() or cfg_file.is_symlink()):
        cfg = KiroCrewConfig()
        # Boot has installed the context, so an edition's default STT provider is
        # known here; seeding the field default would persist ``local`` as a choice.
        from kiro_crew import speech_providers

        if speech_providers.edition_default_stt() is not None:
            from kiro_crew.config.sections_stt import default_stt_provider

            cfg.stt.provider = default_stt_provider()
        # _gateway is a coroutine, so this runs on the event loop: save() takes
        # the sidecar advisory flock and a contended wait (another
        # process writing config at boot) must block a worker thread, not the
        # loop. run_config_write does not fit here — the dashboard's asyncio
        # config lock guards loop-side handler writers, none of which exist
        # before run_gateway starts serving.
        # Imported here: this module's import list is a frozen facade inventory.
        from kiro_crew.config.loader import ConfigWriteRefused

        try:
            await asyncio.to_thread(cfg.save)
            print(f"👻 Created default config: {config_path()}")
        except ConfigWriteRefused as exc:
            # Another process wrote the file after the check above, or a deleted file
            # still has its endorsed copy. Either way the load below reads the owner's.
            logging.getLogger(__name__).warning("Default config not created: %s", exc)

    # In a thread, and waited for: a load on the loop does not write an upgrade down.
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    # Local recording is on by default; the start says so in one stderr line,
    # once per notice version. On a daemon thread, so it neither runs on
    # the loop nor holds the boot back. Imported here: this module's import list
    # is a frozen facade inventory.
    from kiro_crew.metrics import notice as usage_notice

    usage_notice.print_notice_in_background(cfg)
    await run_gateway(
        cfg,
        no_dashboard=no_dashboard,
        headless=headless,
        no_crons=no_crons,
        no_tunnel=no_tunnel,
        no_open=no_open,
        port_override=port_override,
        json_ready=json_ready,
        approval_mode=approval_mode,
        test_mode=test_mode,
        node_check=node_check,
        after_ready=(_repair_launchd_launcher,),
        listener=listener,
    )


async def _run_task(args: argparse.Namespace) -> None:
    """Execute a spec file autonomously via TaskRunner."""

    spec_path = Path(args.spec).resolve()
    if not spec_path.exists():
        print(f"❌ Spec file not found: {spec_path}", file=sys.stderr)
        sys.exit(1)

    cfg = KiroCrewConfig.load()
    from kiro_crew.metrics import notice as usage_notice

    usage_notice.print_notice_in_background(cfg)
    factory = build_provider_factory(cfg)
    sessions = SessionManager(cfg, provider_factory=factory)  # type: ignore[arg-type]

    auto_test = not getattr(args, "no_test", False)
    fresh = getattr(args, "fresh", False)
    timeout = float(getattr(args, "timeout", 0))

    # Initialize history + lessons for learning and memory formation
    memory = MemoryStore()
    memory.init()

    # Vector memory (structured semantic store)

    vector_memory = VectorMemoryStore(embedding_dim=cfg.memory.embedding_dim, config=cfg)
    # CALLER CONTRACT (vector_memory_lifecycle.py): async callers offload init() — it is
    # blocking file IO end to end (sqlite connect, migrations, lockdown pass)
    # and would stall the loop.
    try:
        await asyncio.to_thread(vector_memory.init)
    except Exception as exc:
        # A damaged memory.db is one error line and the repair advice, exit 1.
        from kiro_crew.memory_startup import exit_if_memory_db_damaged

        exit_if_memory_db_damaged(vector_memory._db_path, exc)
        raise
    # Embeddings are always-on: wire the factory; bind embed_fn when the model
    # is already present, or when an Ollama server makes the vectors (no model
    # file). Deliberately NO download kick here — `kirocrew run` is a one-shot
    # CLI and must not start a 610MB download it will abandon at exit; the
    # long-lived gateway owns the background download.
    # Imported here so the facade keeps its frozen import inventory.
    from kiro_crew.embeddings import ollama_backend_selected

    vector_memory.embed_fn_factory = make_sync_embed_fn
    if model_file_present() or ollama_backend_selected():
        vector_memory.embed_fn = make_sync_embed_fn()
    else:
        print(
            "Embedding model not downloaded yet — keyword search for this run "
            "(the gateway downloads it in the background)",
            file=sys.stderr,
        )
    # A stale vector space means the loaded FAISS index was built by a different
    # model, so a new-model query vector would be scored against incomparable
    # vectors. Degrade THIS run to keyword search rather than reconciling:
    # clearing is destructive, a one-shot CLI cannot re-embed a corpus, and with a
    # rejected custom path nothing could ever regenerate what it cleared. The
    # gateway reconciles and re-embeds on its next boot.
    if vector_memory.embed_fn is not None and store_embedding_space_is_stale(vector_memory):
        vector_memory.embed_fn = None
        vector_memory.embed_fn_factory = None
        print(
            "Embedding model changed — keyword search for this run "
            "(the gateway re-embeds in the background)",
            file=sys.stderr,
        )
    memory.vector_store = vector_memory

    conv_log = ConversationLog()
    conv_log.init()
    lessons = LessonStore()
    # Built in a worker thread (the constructor resolves every
    # `skills.extra_paths` root, which blocks on a slow or network mount) and
    # without the builtin sync: standalone `kirocrew run` has no gateway to own
    # it, so run the explicit seam in a worker thread too (mirrors gateway
    # startup). A failed sync must not gate the task: continue with the skills
    # already on disk.
    skills = await asyncio.to_thread(lambda: SkillsLoader(install_builtins=False))
    try:
        await asyncio.to_thread(skills.sync_builtins)
    except Exception:
        logging.getLogger(__name__).warning(
            "builtin-skill sync failed; continuing with the skills already " "on disk",
            exc_info=True,
        )
    consolidator = HistoryConsolidator(
        log=conv_log,
        memory=memory,
        sessions=sessions,
        lesson_store=lessons,
        history_idle_secs=cfg.memory.history_idle_hours * 3600,
        vector_store=vector_memory,
        migrated=cfg.memory.migrated,
        skills_loader=skills,
        auto_skills_enabled=cfg.skills.auto_create_from_sessions,
        auto_refine_enabled=cfg.skills.auto_refine_on_deviation,
        auto_min_tool_calls=cfg.skills.auto_min_tool_calls,
        auto_similarity_threshold=cfg.skills.auto_similarity_threshold,
        approval_required=cfg.skills.approval_required,
        max_auto_skills=cfg.skills.max_auto_skills,
        stale_after_days=cfg.skills.stale_after_days,
        archive_after_days=cfg.skills.archive_after_days,
        generate_scripts=cfg.skills.generate_scripts,
        judge_model=cfg.skills.judge_model,
    )

    # Local: this module's top-level imports are a frozen facade inventory.
    from kiro_crew.terminal_safe import safe_terminal_line

    def _plain(text: str) -> str:
        """*text* line by line with no terminal control codes: a model wrote its parts."""
        return "\n".join(safe_terminal_line(line) for line in text.split("\n"))

    async def _cli_notify(title: str, body: str, task_id: str = "") -> None:
        print(f"\n{_plain(title)}")
        if body:
            print(f"  {_plain(body)}")

    # Opt-out state is sourced from the keystone denied_commands.json, not
    # config.json's hooks section (the agent cannot write the keystone file).
    hooks = HookManager(hooks_config_from_config_dict(cfg.hooks))
    ctx = ContextBuilder(
        memory=memory, skills=skills, hooks=hooks, lessons=lessons, bot_name=cfg.agent.bot_name
    )
    register_skill_read_observer(ctx)
    runner = TaskRunner(
        sessions=sessions,
        context_builder=ctx,
        auto_test=auto_test,
        on_notify=_cli_notify,
        work_dir=_session_work_dir("taskrunner:main"),
        conversation_log=conv_log,
        consolidator=consolidator,
        lesson_store=lessons,
        fresh=fresh,
        global_timeout=timeout,
        workspace_dir=cfg.taskrunner.workspace_dir,
        max_parallel_steps=cfg.taskrunner.max_parallel_steps,
        test_cmd=cfg.taskrunner.test_command,
        require_verification=cfg.taskrunner.require_verification,
    )

    # Pre-warm session pool (background session for lesson extraction)
    await sessions.start_pool()

    if fresh:
        print(f"👻 Running spec (fresh): {spec_path}")
    else:
        print(f"👻 Running spec: {spec_path}")
    task_name = getattr(args, "name", "")
    # Local: this module's top-level imports are a frozen facade inventory.
    from kiro_crew.hooks import FileTooLargeError
    from kiro_crew.taskrunner_parts.run_reporting import live_error

    try:
        try:
            result = await runner.run(spec_path, name=task_name)
        except (ValueError, OSError, FileTooLargeError) as exc:
            # The runner's own spec checks (an empty spec, one the file gate
            # refuses, one that is not UTF-8 or too large) and its workspace
            # writes. Reported like the missing-spec case above, not as a
            # traceback; the reason names which.
            print(f"❌ Could not run {spec_path}: {exc}", file=sys.stderr)
            sys.exit(1)

        label = result.name or result.task_id
        if result.status == "completed":
            print(f"\n✅ Task completed — {label} ({len(result.tasks)} steps)")
        elif result.status == "failed":
            print(f"\n❌ Task failed ({label}): {_plain(live_error(result))}", file=sys.stderr)
            sys.exit(1)
        elif result.status == "cancelled":
            print("\n⚠️  Task cancelled")
            sys.exit(1)
        elif result.status == "paused":
            # A step ended by asking the user to choose; nothing here can answer it.
            print(f"\n⏸️  Task paused ({label}): {_plain(live_error(result))}", file=sys.stderr)
            sys.exit(1)
    finally:
        await sessions.close_all()


# ── The split-out owners ──
# This module keeps the gateway and run commands; the gateway peer proof, the token, logout
# and update-approve requests, ``status``, ``stop``, ``restart``, ``update``, and the service,
# sandbox and logs commands live in the owners below. Every name an owner defines still resolves as
# ``kiro_crew.cli_server.<name>``, and a write through this module (``monkeypatch.setattr``,
# ``mock.patch``) reaches every owner holding the name (``kiro_crew._facade_mirror``). No owner
# imports this module; a higher owner imports a lower one. The owners log as
# ``kiro_crew.cli_server``.
#: Owner modules, lowest layer first: the first holder of a name answers its reads.
_OWNERS = (
    "kiro_crew.cli_server_peer",
    "kiro_crew.cli_server_requests",
    "kiro_crew.cli_server_status",
    "kiro_crew.cli_server_stop",
    "kiro_crew.cli_server_restart",
    "kiro_crew.cli_server_update",
    "kiro_crew.cli_server_service",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(sys.modules[__name__], _OWNERS, excluded=()).served)
sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
#: What a star import binds: every public name of the unsplit module's namespace.
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew import _process_group_supervisor, update_next_start  # noqa: F401
    from kiro_crew._bootstrap import _source_checkout_root  # noqa: F401
    from kiro_crew.cli_server_peer import (  # noqa: F401
        _PEER_RESOLVE_RETRY_INTERVAL,
        _PEER_RESOLVE_RETRY_SECONDS,
        _REPUBLISH_IDENTITY_HINT,
        _audit_peer_allowed,
        _audit_peer_denied,
        _connected_peer_verdict,
        _connected_tcp_peer_pid,
        _connected_unix_peer_is_recorded_gateway,
        _ConnectedPeerVerdict,
        _existing_dashboard_socket,
        _GatewayPeerRefused,
        _owner_verified_secret_urlopen,
        _recorded_gateway_pid,
    )
    from kiro_crew.cli_server_requests import (  # noqa: F401
        _GATEWAY_NOT_LISTENING_HINT,
        _TOKEN_REFUSAL_REMEDIES,
        _TOKEN_REQUEST_TIMEOUT,
        EMBED_FORWARD_PORT_ENV,
        _embed_query,
        _emit_session_urls,
        _grants,
        _logout,
        _print_gateway_id_line,
        _probe_dashboard_health,
        _token,
        _token_refusal_message,
        _update_approve,
    )
    from kiro_crew.cli_server_restart import (  # noqa: F401
        _POLL_EXITED,
        _POLL_EXPIRED,
        _POLL_HANDED_OFF,
        _POLL_SERVED,
        _READY_DIED,
        _READY_HANDED_OFF,
        _READY_OK,
        _READY_TIMEOUT,
        _READY_UNCONFIRMED,
        _RESTART_AUDIT_KIND,
        _RESTART_LOG_RELAY_BYTES,
        _RESTART_LOG_RELAY_LINE_CHARS,
        _RESTART_LOG_RELAY_LINES,
        _RESTART_READY_POLL_INTERVAL,
        _RESTART_READY_SOFT_CHECKPOINT,
        _RESTART_READY_TIMEOUT_DEFAULT,
        _RESTART_READY_TIMEOUT_MAX,
        _RESTART_READY_TIMEOUT_MIN,
        _RESTART_REMEDY_LABEL,
        _RESTART_STOP_TIMEOUT,
        _RESTART_TOKEN_TTL,
        _RESTART_TOKEN_WAIT,
        _desktop_update_log,
        _died_replacement_message,
        _gateway_log_lines_since,
        _gateway_log_mark,
        _GatewayLogMark,
        _incumbent_from_lock_holder,
        _launcher_in_current_tree,
        _now,
        _own_console_script,
        _parent_pid,
        _poll_until_serving,
        _PollResult,
        _print_applying_update,
        _print_resume_hint,
        _print_running_cron_runs,
        _print_still_starting,
        _print_token_url,
        _probe_gateway_ready,
        _ran_as_module,
        _read_log_tail,
        _replacement_is_serving,
        _resolve_restart_ready_timeout,
        _restart,
        _signing_key_refusal_lines,
        _spawn_detached_gateway,
        _wait_gateway_ready,
        _warn_restart_ready_override,
    )
    from kiro_crew.cli_server_service import (  # noqa: F401
        _logs_cmd,
        _sandbox_cmd,
        _service_cmd,
        _tail_log_file,
    )
    from kiro_crew.cli_server_status import (  # noqa: F401
        _format_count,
        _format_memory_line,
        _format_version_line,
        _owner_get,
        _owner_status,
        _status,
    )
    from kiro_crew.cli_server_stop import (  # noqa: F401
        _HELD_OFF_ASK_TIMEOUT_SECS,
        _MAX_ECHOED_NAME_LEN,
        _SHUTDOWN_RESPONSE_MAX_BYTES,
        _STOP_TREE_TIMEOUT_SECS,
        _SUPERVISOR_SEARCH_DEPTH,
        EXIT_HELD_OFF,
        HELD_OFF_WORK,
        _config_dir_owner,
        _desktop_supervisor_pid,
        _force_stop_command,
        _gateway_pid,
        _manual_stop_command,
        _pid_exited,
        _process_path,
        _refuse_desktop_supervised,
        _refuse_if_gateway_outlived_service_stop,
        _refuse_if_held_off,
        _refuse_if_lock_held,
        _refuse_lock_holder,
        _refuse_service_alias,
        _report_authenticated_shutdown,
        _request_gateway_shutdown,
        _stop,
        _stop_expected_pid,
        _stop_mcp_gateway_daemon,
        _terminal_safe_name,
        _verified_loopback_gateway_pids,
        _wait_for_pids_exit,
        _wait_for_stopping_gateway,
        desktop_app_supervisor,
    )
    from kiro_crew.cli_server_update import (  # noqa: F401
        _DETACHED_BRANCH_ORDER,
        _FEED_TIMEOUT_SECS,
        _build_and_install,
        _detached_upstream_branch,
        _gateway_holds_update_lock,
        _head_oid,
        _is_release_tag,
        _is_shallow_clone,
        _refresh_agent_config,
        _release_tag_checkout,
        _release_update_tag,
        _remote_refs_present,
        _report_already_latest,
        _revalidate_gateway_update_check,
        _snapshot_memory_or_exit,
        _untracked_collisions,
        _update,
        _update_managed_venv,
        _update_wheel,
    )
    from kiro_crew.dashboard.tailnet import POLICY_OFF_DETAIL, policy_off  # noqa: F401
    from kiro_crew.env import node_augmented_path, node_bin_dirs  # noqa: F401
    from kiro_crew.gateway_lock import LockHolder  # noqa: F401
    from kiro_crew.gateway_shutdown_budget import TOTAL_SHUTDOWN_BUDGET_SECS  # noqa: F401
    from kiro_crew.git_tmp_packs import UPDATE_FETCH_TIMEOUT_S, reap_stale_tmp_packs  # noqa: F401
    from kiro_crew.loopback_http import stale_socket_refused  # noqa: F401
    from kiro_crew.loopback_http import loopback_dial_host, loopback_url_host  # noqa: F401
    from kiro_crew.platform import release_apply  # noqa: F401
