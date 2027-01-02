"""The Codex ACP adapter: one Node process, N sessions, and its own confinement.

``@agentclientprotocol/codex-acp`` is a Node stdio server. It boots a single
``codex app-server`` child and translates ACP onto that server's operations. The
``codex`` CLI does not serve ACP itself -- it reads ``acp`` as a prompt -- so the
adapter is the transport, not an optimization.

**One process already hosts many sessions, which is why this harness exists.** The
adapter keeps ``this.sessions = new Map()`` and each ACP session id is a Codex
thread id on the one shared ``codex app-server`` child. N Crew sessions on one
adapter is therefore the adapter's own design, not something Crew layers on top.
:class:`~kiro_crew.acp.client.AcpClient` starts one adapter per session and pays N
Node processes and N app-servers for N sessions; ``AcpRuntime`` pays one.

**What a harness earns, and what it does not.** ``AcpProvider`` builds its own
``AcpRuntime`` per chat, so being runnable on the runtime does not by itself put two
chats on one process. Which hosts put a SUBAGENT's session on the parent's runtime is
``ACP_BACKENDS_SESSION_SHARING``, and codex is a member: a foreground chat still owns
its own runtime, and its subagents ride on that one rather than paying a Node process
and an app-server each, until one of them leaves it: ``session/close`` leaves that
session's MCP fleet running, so the parent's later subagents take a process
of their own (``_should_use_session_sharing``).

Sharing here does not mean a session that outlives its parent. Teardown still sends
``session/close`` and the session still leaves the process -- a resident subagent
session would hold its own MCP fleet on a runtime nobody is using. What a later
``spawn_continue`` addresses is the thread ``codex`` persisted under ``CODEX_HOME``,
restored with ``session/resume``; ``ACP_BACKENDS_HARNESS_OWNED_SESSIONS`` is the set
that says codex resolves such a restore from the sessionId alone.

Eviction is a separate question with a separate answer, and the answer did not
change. The teardown Crew sends is ``session/close``, and it evicts: after it the
sessionId stops answering, so a session Crew drops actually leaves the process. That
is what admits codex to ``ACP_BACKENDS_SESSION_EVICTION``, and through it to every
path that creates and destroys sessions on a shared process -- the high-churn
background handles (``session._bg_runtime_backends``), the entitlement probe.
A fresh conversation on a live process is the exception:
``AcpSessionProvider.new_conversation`` refuses codex, because the closed session's
stdio MCP servers from ``config.toml`` keep running, so pooled reuse and a chat's
fresh conversation respawn the process instead. One teardown verb answers for all of them, which is the point of
declaring it on the harness rather than gating each caller.

**One thing is global on a shared process, and a caller has to know it.**
``providers/set`` restarts the ``codex app-server`` child and then re-resumes every
thread on it. On a per-session adapter that is one user's session. Here it is EVERY
session on the process. Nothing in this module sends ``providers/set``, and nothing
should start sending it per session.

The host's ``codex``, behind a version floor
--------------------------------------------
codex-acp runs ``app-server`` from ``CODEX_PATH`` when it is set and from the
``@openai/codex`` it bundles otherwise. The operator's own ``codex`` is the one
their login and model provider were set up for, so Crew hands it over -- but only
when its ``--version``, read inside the session's sandbox, is at least the bundled
package's version. The adapter is released against that bundled build; a host
binary that is older, or whose version cannot be read, keeps the adapter on the
bundled Codex, and an INFO line says which case it was. An operator's
``CODEX_PATH``, empty included, is never second-guessed.

Codex is confined by Crew's sandbox and by nothing else
------------------------------------------------------
``ACP_BACKENDS_INTERNAL_SANDBOX`` does not name codex, so :attr:`internal_sandbox`
is False and Crew's own seatbelt/bubblewrap wrapper is the only OS confinement a
codex session gets. Codex's own sandbox modes build an OS sandbox (bubblewrap on
Linux, Seatbelt on macOS) that cannot start inside Crew's; ``external-sandbox`` is
the mode that leaves confinement to Crew. Crew asks for it only in a spawn that
also turns Codex's terminal sessions off (:data:`CODEX_NO_TERMINAL_CONFIG`).

Crew's tool gate ENFORCES codex, so the spawn carries a credential mask on its
``SpawnPlan``. For an enforced host that mask is the only thing between a
third-party binary and the operator's credential homes: ACP cannot make such a host
ask about a passive read.

Two tiers hand back an UNWRAPPED child and drop that mask on the floor -- ``off``,
and a host with no sandbox backend where unsandboxed exec is opted in. An enforced
host that spawned there would run a third-party binary with the operator's credential
homes readable and nothing compensating for it, so :func:`resolve_spawn_masks`
REFUSES those tiers instead of returning an empty mask.

Permission routing is asserted per session, not seeded to a file
----------------------------------------------------------------
codex-acp's default ``agent`` mode writes inside the workspace without asking. Its
ACP v1 ``mode`` selector is the enforceable boundary, written over
``session/set_config_option`` -- ``Routing.SESSION_CONFIG`` in
``ACP_BACKEND_ROUTING``, which both drivers read for themselves. This harness
declares no routing member: a second copy of that table would be free to disagree
with the one that decides. There is no settings file to author first either, which
is why this harness has no ordering constraint the claude one has. Crew writes
``external-sandbox`` when the adapter offers it (Crew's OS wrap, Codex's
``untrusted`` approvals, no second OS sandbox) and ``read-only`` otherwise. Either
still permits passive READS; ACP v1 has no way to require a prompt for those, and
what makes the residual gap survivable is that mask.

The session array is the whole tool surface, and one bad element costs all of it
--------------------------------------------------------------------------------
codex reads no agent spec, so ``session/new``'s ``mcpServers`` is everything the
session will ever have. Since 2.3.0 the adapter validates that array against the
ACP schema and fails the WHOLE ``session/new`` over one element it will not take:
an ``sse`` element while ``mcpCapabilities`` advertises ``sse: false``, or a
control element typed ``nonsense-type``. Up to 2.2.2 a bare one was ACCEPTED and
never wired, a session running with a tool the operator declared simply absent.

Either way the narrowing matters.
:meth:`CodexHarness.session_mcp_servers` is therefore the ONLY thing standing
between the array Crew composed and an array the adapter will honour, narrowed
against the capabilities THIS session's handshake reported.

Empty capabilities mean "nothing is known", never "nothing is supported": on a
handshake that advertised none, the array passes through untouched. Narrowing to
nothing there would strip every tool from every session.

The recycle ceiling is measured, and the scope is what it measures
-----------------------------------------------------------------
Seam 9 is overridden, because the runtime's default cannot express this host's
shape. The default ceiling is 500 MB over the adapter's whole descendant subtree,
which was chosen for kiro-cli, where the growth is in one child.

A codex process is three things, and only two of them are Crew's business. The
adapter is FLAT: 103 MB at zero sessions, 85 MB at eight -- it multiplexes without
growing. ``codex app-server`` grows gently and sub-linearly, +14 MB per session on
a minimal config and +37 MB with a host MCP registry. Together those two are the
core: 224 MB idle, and 522 MB at eight sessions in the worse of the two runs.

The third thing is a per-session fleet of MCP servers that ``codex`` starts from
its OWN configuration -- roughly 44 processes per session on a real host config,
none of it shared between sessions, and it appears even when Crew passes
``mcpServers: []``. That is 2751 MB at ONE session, 21551 MB at eight.

So the subtree total crosses 500 MB on the FIRST prompt of the FIRST session, on
both runs, and the default ceiling recycles a healthy process before it has served
a single turn. Raising the ceiling instead does not work either: the per-session
term is set by the user's own codex configuration, so any subtree number Crew
picks is either useless or arbitrary.

The scope is therefore the fix, and the ceiling follows from it: measure the core
(``rss_depth=1`` -- the adapter and its direct children) against 1024 MB, which
leaves real headroom over the measured 522 MB and still catches a genuine leak in
the part of the process Crew put there. The fleet is not ignored so much as
attributed: its size is a fact about the operator's codex config, and a ceiling is
not the instrument that governs it.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import shutil
import subprocess as subprocess_mod
import tomllib
from collections.abc import Awaitable, Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from kiro_crew import acp_tool_gate, platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.client_spawn_env import (
    _CODEX_ACP_PKG_ENTRY,
    CODEX_ACP_BIN,
    CODEX_ACP_NPM_PKG,
)
from kiro_crew.acp.codex_sqlite import SQLITE_HOME_ENV, seed_private_state
from kiro_crew.acp.codex_subagent_wire import CODEX_CLIENT_CAPABILITIES
from kiro_crew.acp.harness._common import MembershipHarness
from kiro_crew.acp.harness.base import (
    NotificationAliases,
    ReclaimPolicy,
    SessionExtras,
    SpawnContext,
    SpawnPlan,
    TeardownPolicy,
    bound_config_mcp_names,
)
from kiro_crew.acp.mcp_relay_launch import entry_env
from kiro_crew.acp.mcp_tool_relay import RELAY_MODULE
from kiro_crew.acp.npm_windows_shim import shim_script
from kiro_crew.acp.types import (
    ACP_BACKEND_CODEX,
    METHOD_PROMPT,
    METHOD_SESSION_CLOSE,
    METHOD_SESSION_NEW,
    METHOD_SESSION_RESUME,
    METHOD_SESSION_UPDATE,
)
from kiro_crew.agent_ipc_wire import PICKUP_ENV
from kiro_crew.agent_sdk import codex_transcripts
from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_PLAN_CHECKLIST,
    codex_external_sandbox_enabled,
)
from kiro_crew.agent_sdk.codex_transcripts import delete_codex_session_files
from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.env import fit_child_path
from kiro_crew.kas_env_shim import SHIM_MODULE
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT, MATE_WORKER_AGENT
from kiro_crew.mcp_cleanup import CONTROL_PLANE_SERVERS, KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import STUB_DROP_TOOL_ANNOTATIONS_ENV, STUB_MODULE
from kiro_crew.providers.mirrors.codex import codex_name, drop_unadvertised_transports
from kiro_crew.providers.mirrors.identity import with_env
from kiro_crew.sandbox import detect_backend, wrap_argv, wrap_argv_async

__all__ = ["PROTOCOL_VERSION_CODEX", "CodexHarness"]

logger = logging.getLogger(__name__)

#: codex-acp numbers ACP revisions, like the claude adapter and unlike kiro-cli's
#: date string. Kept as this harness's OWN literal even though the integer matches
#: claude's today: a divergence should be a one-line edit here rather than a silent
#: downgrade of whichever harness moved first.
PROTOCOL_VERSION_CODEX = 1

#: Where ``codex`` keeps its SQLite databases; defaults to ``CODEX_HOME``.
_SQLITE_HOME_ENV = SQLITE_HOME_ENV

#: codex-acp offers ``external-sandbox`` only while this is ``true``.
_EXTERNAL_SANDBOX_ENV = "CODEX_ACP_EXTERNAL_SANDBOX"

#: The whole codex configuration directory; MCP fleet is started from its config.toml.
_CODEX_HOME_ENV = "CODEX_HOME"


#: Inert transport values for a disable entry. codex parses every
#: ``mcp_servers`` entry with ``TryFrom<RawMcpServerConfig>``, which needs exactly
#: one of ``command`` (stdio) or ``url`` (streamable HTTP) and fails the whole
#: ``thread/start`` with ``invalid transport`` otherwise. codex re-reads
#: ``config.toml`` on every ``thread/start`` while ``CODEX_CONFIG`` is fixed for
#: the adapter's lifetime, so a server removed or renamed after the spawn leaves
#: the override standing alone. Carrying the transport key the server had at spawn
#: keeps that orphan a valid, disabled entry. Over a live entry it only replaces
#: the command or URL of a server that ``enabled = false`` stops codex starting.
_DISABLED_STDIO_COMMAND = "true"
_DISABLED_HTTP_URL = "http://127.0.0.1/"

#: Codex's switch for its checklist tool, ``update_plan``, as the ``CODEX_CONFIG``
#: table that turns it on. Codex does not offer the model the tool unless
#: ``tools.update_plan.enabled`` is set, and answers a call with "unsupported call:
#: update_plan" (measured on Codex 0.164.0 through codex-acp 2.3.0, and on the Codex
#: codex-acp 2.13.0 and 2.15.0 bundle). With it on, the adapter sends each plan the model writes
#: as the legacy ACP ``plan`` update ``acp.plan_checklist`` reads
#: (``test/fixtures/acp_frames/codex/plan-checklist-live.jsonl``).
CODEX_PLAN_TOOL_CONFIG: dict[str, Any] = {"tools": {"update_plan": {"enabled": True}}}

#: The first codex-acp whose ``external-sandbox`` mode Crew uses.
CODEX_ACP_EXTERNAL_SANDBOX_MIN_VERSION = (2, 17, 0)

#: Codex's switch for terminal sessions, off for every spawn that is offered
#: ``external-sandbox``. In that mode Codex asks before a command and a patch, but text
#: typed into an approved terminal runs with no ask (measured on Linux, codex-acp 2.17.0
#: with Codex 0.179.0), and Crew cannot see it. It outranks the user's and the project's
#: ``config.toml``. shortcut: nothing checks that a later Codex still has the switch; the
#: probe shows it (``test/test_codex_nested_sandbox_probe.py``), so rerun that on an update.
CODEX_NO_TERMINAL_CONFIG: dict[str, Any] = {"features": {"unified_exec_tty": False}}

#: The ``config.toml`` files already logged as skipped: the read runs on every
#: helper spawn, and one line per file per process is enough to trace it.
_SKIPPED_CONFIG_LOGGED: set[Path] = set()


def _log_skipped_config(config_file: Path, reason: str, exc: Exception) -> None:
    """Warn once per process that *config_file* was skipped; never its path or content."""
    if config_file in _SKIPPED_CONFIG_LOGGED:
        return
    _SKIPPED_CONFIG_LOGGED.add(config_file)
    logger.warning(
        "codex helper: config.toml skipped; reason=%s error=%s", reason, type(exc).__name__
    )


def _read_codex_config(config_file: Path) -> dict[str, Any]:
    """One parsed ``config.toml``, or ``{}``.

    Parsed with stdlib ``tomllib``, in file order. A missing, unreadable or
    malformed file yields ``{}``; an unreadable or malformed one is also logged
    once (:func:`_log_skipped_config`). Nesting too deep for the parser counts
    as malformed, so a project file a cloned repository ships cannot fail the
    spawn that reads it.

    Decoded as ``utf-8-sig``, since codex accepts a file saved with a UTF-8
    BOM (PowerShell 5.1's ``Out-File -Encoding utf8`` writes one) and a kept
    U+FEFF would fail the parse; read through :func:`read_bytes_with_retry`,
    so a Windows sharing violation while another process holds the file is
    retried within that function's bounded budget (``_REPLACE_MAX_ATTEMPTS``
    attempts, ``_REPLACE_BACKOFF_SECONDS`` apart) before the file counts as
    unreadable. Blocking file I/O: call it through ``asyncio.to_thread``.
    """
    try:
        if not config_file.is_file():
            return {}
        text = read_bytes_with_retry(config_file).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        _log_skipped_config(config_file, "undecodable", exc)
        return {}
    except OSError as exc:
        _log_skipped_config(config_file, "unreadable", exc)
        return {}
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        _log_skipped_config(config_file, "toml_invalid", exc)
        return {}


def _codex_mcp_tables(config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The ``mcp_servers`` tables of one parsed config, by name, in file order; an
    entry that is not a table is left out."""
    servers = config.get("mcp_servers", {})
    if not isinstance(servers, dict):
        return {}
    return {name: entry for name, entry in servers.items() if isinstance(entry, dict)}


def _read_codex_mcp_servers(config_file: Path) -> dict[str, dict[str, Any]]:
    """The ``mcp_servers`` tables of one ``config.toml``, by name, or ``{}``.

    Read through :func:`_read_codex_config`. Blocking file I/O: call it through
    ``asyncio.to_thread``.
    """
    return _codex_mcp_tables(_read_codex_config(config_file))


def _read_codex_mcp_disable_overrides(config_file: Path) -> dict[str, dict[str, Any]]:
    """Return one ``enabled = false`` entry per ``mcp_servers`` server, or ``{}``.

    Each entry also carries a placeholder for the transport key the server
    uses (``command`` or ``url``), so it still parses if the server is gone
    from ``config.toml`` by the time codex reads it. A server with neither key
    is left out: codex already rejects it without this override. Read through
    :func:`_read_codex_mcp_servers`, so a missing, unreadable or malformed file
    yields ``{}`` and the caller injects no override. Blocking file I/O: call it
    through ``asyncio.to_thread``.
    """
    overrides: dict[str, dict[str, Any]] = {}
    for name, entry in _read_codex_mcp_servers(config_file).items():
        if "command" in entry:
            overrides[name] = {"enabled": False, "command": _DISABLED_STDIO_COMMAND}
        elif "url" in entry:
            overrides[name] = {"enabled": False, "url": _DISABLED_HTTP_URL}
    return overrides


def _codex_project_config_files(work_dir: str | Path | None) -> list[Path]:
    """The project ``.codex/config.toml`` files codex layers for *work_dir*, root first.

    codex walks up from the session's cwd to the nearest directory holding
    ``.git`` (its default ``project_root_markers``) and reads
    ``.codex/config.toml`` in every directory from there down to the cwd; with no
    marker it reads the cwd's alone. Blocking: call it through ``asyncio.to_thread``.

    shortcut: reads the spawn's *work_dir* only, so a session started in another
    cwd on the same process keeps that folder's project servers; walk each
    session's cwd if a helper ever runs outside its spawn folder.
    """
    if work_dir is None:
        return []
    try:
        cwd = Path(work_dir).resolve()
    except OSError:
        return []
    chain = [cwd, *cwd.parents]
    for depth, folder in enumerate(chain):
        with contextlib.suppress(OSError):
            if (folder / ".git").exists():
                chain = chain[: depth + 1]
                break
    else:
        chain = [cwd]
    return [folder / ".codex" / "config.toml" for folder in reversed(chain)]


def _read_codex_helper_disable_overrides(
    codex_home: Path, work_dir: str | Path | None
) -> dict[str, dict[str, Any]]:
    """:func:`_read_codex_mcp_disable_overrides` over the user and project layers.

    The user ``config.toml`` first, then each project layer, so a project entry
    that redefines a user server's name carries the project's transport.
    Blocking: call it through ``asyncio.to_thread``.
    """
    overrides: dict[str, dict[str, Any]] = {}
    for config_file in (codex_home / "config.toml", *_codex_project_config_files(work_dir)):
        overrides.update(_read_codex_mcp_disable_overrides(config_file))
    return overrides


def _codex_trust_key(path: Path) -> str:
    """*path* spelled as a trust key is compared: resolved, case-folded where the OS is."""
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        path = path.resolve()
    return os.path.normcase(str(path))


def _codex_main_checkout(project_root: Path) -> Path | None:
    """The repository root codex checks trust against for *project_root*, or ``None``.

    *project_root* itself when its ``.git`` is a directory; for a linked worktree
    (a ``.git`` file whose ``gitdir:`` names ``<common>/worktrees/<name>``) the
    main checkout, the parent of the ``commondir`` that admin folder names. codex
    reads these files without running git, and so does this. Blocking.
    """
    dot_git = project_root / ".git"
    try:
        if dot_git.is_dir():
            return project_root
        line = dot_git.read_text(encoding="utf-8").strip()
        if not line.startswith("gitdir:"):
            return None
        admin = (project_root / line[len("gitdir:") :].strip()).resolve()
        if admin.parent.name != "worktrees":
            return None
        common = (admin / (admin / "commondir").read_text(encoding="utf-8").strip()).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    return common.parent


def _codex_loaded_project_layers(
    user_config: Mapping[str, Any], project_files: list[Path]
) -> list[Path]:
    """The project layers among *project_files* (root first) that codex loads.

    codex loads a project ``.codex/`` layer only for a trusted project: one whose
    own folder, project root or repository root (:func:`_codex_main_checkout`) has
    ``trust_level = "trusted"`` under the user config's ``[projects]``. codex-acp
    marks each session's own folder trusted, so the cwd's layer always loads.
    """
    if not project_files:
        return []
    projects = user_config.get("projects")
    trusted = {
        _codex_trust_key(Path(key))
        for key, entry in (projects.items() if isinstance(projects, dict) else ())
        if isinstance(entry, dict) and entry.get("trust_level") == "trusted"
    }
    root = project_files[0].parent.parent
    trusted.add(_codex_trust_key(project_files[-1].parent.parent))
    shared = [root, _codex_main_checkout(root)]
    return [
        config_file
        for config_file in project_files
        if any(
            folder is not None and _codex_trust_key(folder) in trusted
            for folder in (config_file.parent.parent, *shared)
        )
    ]


def _codex_started_mcp_servers(
    codex_home: Path, work_dir: str | Path | None, codex_config: str | None
) -> tuple[str, ...]:
    """Names of the servers codex starts from its own config for a session.

    The user ``config.toml``, then each project layer codex loads
    (:func:`_codex_loaded_project_layers`), then the ``mcp_servers`` table of the
    ``CODEX_CONFIG`` the child gets, merged by name key by key as codex merges
    them. A server whose merged ``enabled`` is false is left out, so a project
    layer's ``enabled = false`` alone switches the user's entry off and a
    helper's disable override names none; so is one with neither a ``command``
    nor a ``url``, which codex does not start, and one named for a Kiro Crew
    server (``KIROCREW_BIN_MCP_SERVERS``), whose place the session's own element
    of that name takes. Names only: no command, URL or environment value leaves
    here. Blocking file I/O: call it through ``asyncio.to_thread``.
    """
    user_config = _read_codex_config(codex_home / "config.toml")
    layers = [_codex_mcp_tables(user_config)]
    for config_file in _codex_loaded_project_layers(
        user_config, _codex_project_config_files(work_dir)
    ):
        layers.append(_read_codex_mcp_servers(config_file))
    parsed: Any = None
    if codex_config:
        with contextlib.suppress(ValueError, RecursionError):
            parsed = json.loads(codex_config)
    if isinstance(parsed, dict):
        layers.append(_codex_mcp_tables(parsed))
    merged: dict[str, dict[str, Any]] = {}
    for layer in layers:
        for name, entry in layer.items():
            merged[name] = {**merged.get(name, {}), **entry}
    return tuple(
        name
        for name, entry in merged.items()
        if entry.get("enabled", True) is not False
        and ("command" in entry or "url" in entry)
        and name not in KIROCREW_BIN_MCP_SERVERS
    )


def drop_config_transport_clashes(
    servers: list[dict[str, Any]],
    env_overrides: Mapping[str, str] | None,
    as_stdio: Collection[str] = (),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``(kept, left_out)``: *servers* split on each element whose name the user's
    codex ``config.toml`` defines with the other transport, unless Kiro Crew serves
    that server itself.

    codex merges a session element into the ``config.toml`` entry of the same
    name key by key. A stdio element over a ``url`` entry, or an http one over a
    ``command`` entry, gives one entry with both keys, and codex then fails the
    whole session start (``url is not supported for stdio``). Crew asks codex-acp
    to keep same-name elements (``DISABLE_MCP_CONFIG_FILTERING``), so such an
    element is left out here. A Kiro Crew server (``KIROCREW_BIN_MCP_SERVERS``) is
    always kept, so no entry of the file takes its name's place. A project's
    ``.codex/config.toml`` is not read. Read at every session start, as codex
    reads its config. *env_overrides* is the runtime's ``extra_env``
    (:func:`~kiro_crew.agent_sdk.codex_transcripts.codex_home`). *as_stdio* names the
    remote elements that will start as Crew's relay, a stdio launch
    (:func:`~kiro_crew.acp.mcp_relay_launch.relayed_remotes`). Blocking.
    """
    root = codex_transcripts.codex_home(env_overrides)
    if root is None or not servers:
        return servers, []
    configured = _read_codex_mcp_disable_overrides(root / "config.toml")
    kept: list[dict[str, Any]] = []
    left_out: list[dict[str, Any]] = []
    for element in servers:
        name = codex_name(str(element.get("name") or ""))
        stdio = str(element.get("type") or "stdio") == "stdio" or element.get("name") in as_stdio
        key = "command" if stdio else "url"
        entry = configured.get(name)
        if entry is None or key in entry or name in KIROCREW_BIN_MCP_SERVERS:
            kept.append(element)
            continue
        left_out.append(element)
        logger.warning(
            "codex session MCP: not mounting server %r -- codex's config.toml defines it "
            "with %r and this element has %r, which codex would merge into one entry and "
            "refuse, failing the whole session. Rename one of them to mount both",
            name,
            "url" if key == "command" else "command",
            key,
        )
    return kept, left_out


def _spawn_spec_is_toolless(agent: str, work_dir: str | Path | None) -> bool:
    """True when *agent*'s spec mounts nothing (``client_mcp_array.spec_is_toolless``).

    Judged on the spec this session's MCP array is built from (the mirrored read,
    ``session_mcp._session_spec_and_snapshot_for``), project checkout first, so a
    project-only helper keeps its ``includeMcpJson``. codex keys ``agent`` and
    ``spec_generation`` in its process key, so no other spec shares this process.
    Blocking; fails closed: an unreadable spec answers False.
    """
    from kiro_crew.acp.client_mcp_array import spec_is_toolless
    from kiro_crew.acp.spec_tools_allowlists import session_allowlist_spec

    try:
        spec = session_allowlist_spec(agent, work_dir)
    except Exception:
        logger.debug("codex spawn: spec for %r unreadable; MCP left on", agent, exc_info=True)
        return False
    return spec_is_toolless(spec)


#: The variable codex-acp reads for the ``codex`` binary it runs ``app-server`` from.
#: Unset or empty, the adapter runs the Codex it ships as an npm dependency.
CODEX_PATH_ENV = "CODEX_PATH"

#: On-disk name of the host's own Codex CLI.
CODEX_CLI_BIN = "codex"

#: The npm package codex-acp depends on for the Codex it bundles. Its manifest's
#: ``version`` is the floor a host ``codex`` has to meet to be handed over.
CODEX_NPM_PKG = "@openai/codex"

#: Suffixes of the batch shims npm writes on Windows, compared case-folded.
_WINDOWS_BATCH_SUFFIXES = frozenset({".cmd", ".bat"})

#: The native Windows program Codex's ``codex.js`` starts, under the ``node_modules``
#: that holds its platform package: x64, then arm64. ``bin`` is the layout since 0.137.0
#: at the latest, ``codex`` that of 0.130.0, which only a codex-acp before 1.0.0 accepts.
_CODEX_NPM_EXES = tuple(
    tuple(
        Path(f"{CODEX_NPM_PKG}-win32-{arch}", "vendor", f"{triple}-pc-windows-msvc")
        / folder
        / "codex.exe"
        for folder in ("bin", "codex")
    )
    for arch, triple in (("x64", "x86_64"), ("arm64", "aarch64"))
)

#: The first version whose ``codex.js`` leaves ``PATH`` alone. An older one puts the
#: helper programs packed with Codex (``rg``) first, so Crew does when it starts the
#: native program in that launcher's place.
_CODEX_JS_KEEPS_PATH = (0, 138, 0)

#: How many directories above the adapter's entry script the bundled-Codex lookup
#: climbs. Node resolves a dependency from the nearest ``node_modules`` upwards; a
#: nested copy sits two levels above ``dist/index.js`` and a hoisted one at most a
#: few more, so the bound only stops a walk that has left the install.
_BUNDLED_CODEX_MAX_LEVELS = 8

#: Largest ``package.json`` the lookup will parse, the same bound the claude
#: adapter's manifest reader applies.
_MANIFEST_MAX_BYTES = 1 << 20

#: The ``--version`` child is bounded: a binary that hangs on the flag leaves the
#: adapter on its bundled Codex rather than holding the spawn open.
_HOST_CODEX_VERSION_TIMEOUT_S = 10.0

#: Characters a resolved path must not carry on Windows, where codex-acp starts
#: ``"<CODEX_PATH>" app-server`` through ``cmd.exe``: ``%`` expands a variable even
#: inside the quotes, and ``"`` ends them.
_WINDOWS_SHELL_UNSAFE = frozenset('%"')

#: The Windows variables a process needs to start at all, carried into the
#: ``--version`` child on Windows only. A child without ``SystemRoot`` cannot
#: resolve side-by-side assemblies or initialize Winsock; the rest are the shell,
#: temp and profile locations a starting process reads. Location hints, not
#: secrets. Matched with :func:`platform_compat.env_key_allowed`, so the
#: upper-cased keys ``os.environ`` yields on Windows are found.
_WINDOWS_STARTUP_ENV_KEYS = frozenset(
    {"COMSPEC", "PATHEXT", "SystemRoot", "TEMP", "TMP", "USERPROFILE", "WINDIR"}
)


def _npm_codex_helpers(native: str) -> tuple[str, ...]:
    """The folder of helper programs npm packs with the Windows Codex at *native*."""
    package = Path(native).parent.parent
    if not package.name.endswith("-pc-windows-msvc"):
        return ()
    return tuple(filter(os.path.isdir, (str(package / name) for name in ("codex-path", "path"))))


def _find_host_codex() -> str | None:
    """The ``codex`` the host has, as found: on Windows it may be a batch shim.

    ``mise which codex`` first, then the augmented PATH. Blocking (one bounded ``mise``
    subprocess and a PATH walk); callers run it off the loop.
    """
    # Read through the client at call time: its unit tests rebind
    # ``kiro_crew.acp.client.subprocess_mod`` under ``_mise_which``.
    from kiro_crew.acp.client import _mise_which, augmented_path

    resolved = _mise_which(CODEX_CLI_BIN)
    if resolved:
        return resolved
    search_path = augmented_path(os.environ.get("PATH", ""))
    # Casing-normalize (Windows): see ``acp.launch._normalize_exe_casing``.
    return launch_mod._normalize_exe_casing(shutil.which(CODEX_CLI_BIN, path=search_path))


def _resolve_host_codex() -> str | None:
    """The host's own ``codex`` CLI, for ``CODEX_PATH``, or ``None``.

    The ``codex`` the operator installed is the one their ``codex login``, their
    ``~/.codex/config.toml`` and their model provider were set up for. The copy
    codex-acp bundles is upstream's build at whatever version the adapter pinned: a
    provider reached through a vendor build (Bedrock through an internal
    distribution, for one) is unknown to it, and ``session/new`` then fails with
    ``-32000 Authentication required`` and advertises no models. So the host's
    binary is a candidate, and :func:`_host_codex_decision` hands it over only
    when it is at least as new as the Codex the adapter bundles.

    Resolution order, the same ladder ``claude.py`` walks for its CLI:
      1. ``mise which codex`` (respects MISE_DATA_DIR and all mise config).
      2. Augmented PATH (``env.augmented_path`` -- mise/nvm/fnm/volta shims and the
         npm global bin), so a non-login launchd/systemd gateway still finds it.

    On Windows a batch shim is never the answer: see :func:`_native_host_codex`.

    Blocking (one bounded ``mise`` subprocess and a PATH walk); callers run it off
    the loop.
    """
    resolved = _native_host_codex(_find_host_codex())
    if not resolved:
        return None
    if platform_compat.IS_WINDOWS and _WINDOWS_SHELL_UNSAFE.intersection(resolved):
        logger.warning(
            "%s at %r contains a character cmd.exe would expand, so codex-acp is "
            "left on its bundled Codex. Set %s to choose a binary.",
            CODEX_CLI_BIN,
            resolved,
            CODEX_PATH_ENV,
        )
        return None
    return resolved


def _native_host_codex(found: str | None) -> str | None:
    """*found*, with a Windows batch shim swapped for the ``codex.exe`` it starts.

    An npm ``codex.cmd`` with no ``node.exe`` beside it runs a bare ``node``, which
    ``cmd.exe`` looks up in the working directory first. Both the version child and the
    adapter run in the project folder, so a ``node.cmd`` there would run instead of
    Node. Any other batch file, and an npm one with no native program, answers ``None``,
    and the adapter keeps its bundled Codex.
    """
    if (
        not found
        or not platform_compat.IS_WINDOWS
        or Path(found).suffix.casefold() not in _WINDOWS_BATCH_SUFFIXES
    ):
        return found
    native = _npm_native_codex(found)
    if native:
        return native
    logger.warning(
        "%s at %r is a batch file that leads to no npm-installed codex.exe, so "
        "codex-acp is left on its bundled Codex. Set %s to the codex.exe to use.",
        CODEX_CLI_BIN,
        found,
        CODEX_PATH_ENV,
    )
    return None


def _npm_native_codex(shim: str) -> str | None:
    """The ``codex.exe`` npm's ``codex.cmd`` *shim* ends up starting, or ``None``.

    The steps of the shim and of the ``codex.js`` it runs: the script the shim names,
    its real path (npm links a workspace's package), then the nearest ``node_modules``
    with a platform package. An alias changes the folder's name, not the manifest's, so
    the manifest says whether the script is Codex's.
    """
    script = shim_script(shim)
    if script is None:
        return None
    # Function-local: the dashboard package is not loaded for a launch that needs no shim.
    from kiro_crew.dashboard.system_windows_probes import windows_host_machine

    entry = Path(os.path.realpath(script))
    package = entry.parent.parent
    if _codex_manifest(package / "package.json") is None:
        return None
    folders = [*launch_mod._node_module_search_dirs(entry.parent)]
    beside = Path(shim).parent
    local = Path(os.path.realpath(beside.parent))
    if beside.name.casefold() == ".bin" and local in entry.parents:
        # A local install whose ``node_modules`` is a junction to a folder of another name.
        folders.append(local)
    # Like ``codex.js``, one architecture in every folder before the other: the host's
    # own first, which runs without emulation.
    for exes in _CODEX_NPM_EXES[:: -1 if windows_host_machine() == "ARM64" else 1]:
        # With no platform package, ``codex.js`` runs what the package's own folder holds.
        own = [package.joinpath(*exe.parts[2:]) for exe in exes]
        for native in [*(folder / exe for folder in folders for exe in exes), *own]:
            # A folder this user may not read holds no program to hand over.
            with contextlib.suppress(OSError):
                if native.is_file():
                    return str(native)
    return None


def _codex_manifest(path: Path) -> dict | None:
    """The ``package.json`` at *path* when it is :data:`CODEX_NPM_PKG`'s, else ``None``."""
    try:
        if path.stat().st_size > _MANIFEST_MAX_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) and data.get("name") == CODEX_NPM_PKG else None


def _parse_codex_version(text: str) -> tuple[int, int, int] | None:
    """The first ``X.Y.Z`` triple in *text*, or ``None`` when there is none.

    Upstream prints ``codex-cli 0.147.0`` and a vendor build ``0.165.0.810
    (stable)``; both carry the triple this compares. A whitespace token counts
    when its first three dot-separated parts are all ASCII digits and at most
    nine characters long, so a longer run is skipped as unreadable rather than
    raising out of ``int``.
    """
    for token in (text or "").split():
        parts = token.split(".")
        if len(parts) >= 3 and all(p.isascii() and p.isdigit() and len(p) <= 9 for p in parts[:3]):
            return int(parts[0]), int(parts[1]), int(parts[2])
    return None


def _bundled_codex_version(argv: list[str]) -> tuple[int, int, int] | None:
    """The version of the :data:`CODEX_NPM_PKG` the adapter at *argv* loads, or ``None``.

    The lookup follows Node's own order from the adapter's entry script (the last
    element of *argv*, through its realpath): each ancestor directory's
    ``node_modules/@openai/codex``, nearest first, skipping a directory that is
    itself a ``node_modules`` the way Node does. That finds a copy nested inside
    the adapter's package and a hoisted one beside it alike. An npm Windows shim
    is a text file, not a link to that script, so the walk starts from the script
    it launches (:func:`~kiro_crew.acp.launch._npm_windows_shim_target`). Only a
    manifest named :data:`CODEX_NPM_PKG` counts, and the climb and the file size
    are both bounded. Blocking (small file reads); callers run it off the loop.
    """
    if not argv:
        return None
    try:
        shim_target = launch_mod._npm_windows_shim_target(
            argv[-1], CODEX_ACP_BIN, _CODEX_ACP_PKG_ENTRY
        )
        start = Path(os.path.realpath(shim_target or argv[-1])).parent
    except (OSError, ValueError):
        return None
    for directory in [start, *start.parents][:_BUNDLED_CODEX_MAX_LEVELS]:
        if directory.name == "node_modules":
            continue
        data = _codex_manifest(directory / "node_modules" / CODEX_NPM_PKG / "package.json")
        if data is None:
            continue
        version = data.get("version")
        return _parse_codex_version(version) if isinstance(version, str) else None
    return None


def _has_external_sandbox(argv: list[str]) -> bool:
    """Whether the codex-acp at *argv* is new enough for ``external-sandbox``. Blocking.

    Reads the version as ``kirocrew doctor`` does. False when it cannot be read (a script
    that starts the real adapter, such as pnpm's or asdf's): such an adapter keeps
    ``read-only``, as an older one, and the new-chat notice says how to name the real one.
    """
    version = _parse_codex_version(
        launch_mod._node_adapter_manifest_version(argv[-1:], CODEX_ACP_NPM_PKG)
    )
    return version is not None and version >= CODEX_ACP_EXTERNAL_SANDBOX_MIN_VERSION


def _windows_startup_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The :data:`_WINDOWS_STARTUP_ENV_KEYS` entries of *environ*; empty off Windows. Pure."""
    if not platform_compat.IS_WINDOWS:
        return {}
    return {
        key: value
        for key, value in environ.items()
        if platform_compat.env_key_allowed(key, _WINDOWS_STARTUP_ENV_KEYS)
    }


def _codex_version_child(
    argv: list[str],
    *,
    search_path: str,
    home: str,
    cwd: str | None,
    startup_env: Mapping[str, str] | None = None,
) -> tuple[int, int, int] | None:
    """Run the already-wrapped ``codex --version`` *argv* and parse what it prints.

    Blocking; callers run it off the loop. The child's environment is ``PATH``
    and ``HOME``, plus *startup_env*: on Windows, the start-up variables
    :func:`_windows_startup_env` selects, and nothing on POSIX. So nothing else of
    the gateway's own reaches a binary resolved from directories an agent may
    influence. Any failure -- the child would not start, timed out, exited
    non-zero, or printed no triple -- answers ``None``. A timeout kills the
    probe's whole process group and reaps the child, so a host binary that hangs
    on ``--version`` leaves no running descendant behind.
    """
    env = dict(startup_env or {})
    env["PATH"] = search_path
    if home:
        env["HOME"] = home
    try:
        proc = subprocess_mod.Popen(
            argv,
            cwd=cwd or None,
            env=env,
            stdin=subprocess_mod.DEVNULL,
            stdout=subprocess_mod.PIPE,
            stderr=subprocess_mod.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            start_new_session=platform_compat.IS_POSIX,
            creationflags=(
                platform_compat.CREATE_NEW_PROCESS_GROUP if platform_compat.IS_WINDOWS else 0
            ),
        )
    except (OSError, ValueError, subprocess_mod.SubprocessError):
        return None
    try:
        stdout, _ = proc.communicate(timeout=_HOST_CODEX_VERSION_TIMEOUT_S)
    except (OSError, ValueError, subprocess_mod.SubprocessError):
        return None
    finally:
        if proc.returncode is None:
            # Signal before polling or waiting: the unreaped child still owns its pid.
            platform_compat.kill_popen_tree(proc)
            with contextlib.suppress(OSError, ValueError, subprocess_mod.SubprocessError):
                proc.communicate(timeout=platform_compat.REAP_TIMEOUT_SECS)
            # A pipe failure must not prevent collection of the direct child.
            with contextlib.suppress(OSError, ValueError, subprocess_mod.SubprocessError):
                proc.wait(timeout=platform_compat.REAP_TIMEOUT_SECS)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
    if proc.returncode != 0:
        return None
    return _parse_codex_version(stdout)


async def _host_codex_version(
    host_codex: str,
    *,
    ctx: SpawnContext,
    hidden: tuple[str, ...],
    expose: tuple[str, ...],
) -> tuple[int, int, int] | None:
    """What ``<host_codex> --version`` reports, run inside the session's sandbox.

    The host binary comes from PATH directories an agent may write to, so the
    gateway never executes it unconfined: the child is wrapped in the same
    sandbox tier and credential mask the adapter itself gets, as the opencode
    harness does for its own version child, and the launcher artifact is
    reclaimed once the child has exited. Its environment is the augmented
    ``PATH`` and ``HOME`` from ``ctx.environ``, plus on Windows the start-up
    variables :func:`_windows_startup_env` selects from it.
    """
    # circular import: kiro_crew.acp.client imports the harness registry.
    from kiro_crew.acp.client import augmented_path

    search_path = augmented_path(ctx.environ.get("PATH", ""))
    home = ctx.environ.get("HOME") or str(ctx.home)
    startup_env = _windows_startup_env(ctx.environ)
    cwd = str(ctx.work_dir) if ctx.work_dir else None
    version_argv, cleanup = await launch_mod.wrap_harness_child(
        wrap_argv_async,
        ACP_BACKEND_CODEX,
        [host_codex, "--version"],
        mode=ctx.sandbox_mode,
        strip_python_env=True,
        extra_hidden_dirs=hidden,
        extra_expose_files=expose,
        _prepare=wrap_argv,
    )
    try:
        return await asyncio.to_thread(
            _codex_version_child,
            version_argv,
            search_path=search_path,
            home=home,
            cwd=cwd,
            startup_env=startup_env,
        )
    finally:
        if cleanup:
            await asyncio.to_thread(launch_mod._unlink_readback_launcher, cleanup)


def _format_version(version: tuple[int, int, int]) -> str:
    return ".".join(str(part) for part in version)


def _host_codex_decision(
    host_codex: str | None,
    host_version: tuple[int, int, int] | None,
    bundled_version: tuple[int, int, int] | None,
) -> tuple[str | None, str]:
    """``(CODEX_PATH value or None, the reason)`` for one spawn. Pure.

    The host ``codex`` is handed over only when both versions are known and the
    host's is at least the bundled one: the adapter is released against its own
    bundled Codex, so an older host binary is one it was never tested with, and
    an unreadable version cannot be shown to meet the floor. Every other answer
    leaves the adapter on the Codex it bundles.
    """
    if bundled_version is None:
        return None, (
            f"the version of the bundled {CODEX_NPM_PKG} is unreadable, so codex-acp "
            "runs the Codex it bundles"
        )
    bundled = _format_version(bundled_version)
    if not host_codex:
        return (
            None,
            f"no host {CODEX_CLI_BIN} found; codex-acp runs the Codex it bundles ({bundled})",
        )
    if host_version is None:
        return None, (
            f"the host {CODEX_CLI_BIN} at {host_codex} reported no readable version; "
            f"codex-acp runs the Codex it bundles ({bundled})"
        )
    host = _format_version(host_version)
    if host_version < bundled_version:
        return None, (
            f"the host {CODEX_CLI_BIN} at {host_codex} is {host}, older than the bundled "
            f"{bundled}; codex-acp runs the Codex it bundles"
        )
    return host_codex, (
        f"codex-acp runs app-server from the host's {CODEX_CLI_BIN} at {host_codex} "
        f"({host}, at least the bundled {bundled})"
    )


def _sandbox_wrapper_generations(sandbox_mode: str) -> int:
    """Crew-owned processes between the spawned pid and the harness's adapter.

    ``1`` for a backend that ``fork()``s and stays resident as the parent, ``0``
    for one that execs into the target or does not wrap at all. Only a bounded RSS
    scope reads this: an unbounded measurement sums the whole subtree, where an
    extra generation at the top changes nothing.

    Failure answers ``0``, which is the fail-safe direction here. Too small an
    offset stops the sum one generation short and can only UNDER-count, so the
    ceiling is reached later rather than a healthy process being recycled early.
    """
    try:
        return 1 if detect_backend(sandbox_mode) == "namespace" else 0
    except Exception:
        logger.debug("sandbox wrapper-generation probe failed", exc_info=True)
        return 0


async def resolve_spawn_masks(sandbox_mode: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(hidden_dirs, expose_files)`` for the spawn, or a refusal.

    Two halves of one decision, resolved together and BEFORE the process exists:

    * the credential mask Crew's gate denies an enforced adapter at the OS boundary,
      and
    * the read-only files that come back through the backend's own carve-out (the
      other half of the Bedrock trade -- ``.aws`` stays hidden and only
      ``.aws/config`` returns).

    Raises when this session would spawn the adapter with its mask dropped: several
    ``wrap_argv`` paths return without applying ``extra_hidden_dirs``, and an
    enforced adapter started unmasked has no compensating control at all, so the
    refusal belongs here rather than after the spawn.

    The first half touches the filesystem (a cold sandbox probe shells out, and the
    mask canonicalizes the home plus every env-override root), so it runs in one
    worker thread with a bounded wait -- a stalled mount would otherwise hold the
    spawn open until the startup watchdog. The second half is pure path projection
    over the mask just resolved, which is why that mask is HANDED IN rather than
    re-derived: re-deriving it would put the filesystem read back on the loop.

    Keyed on the ROUTING, never on codex's identity: the preflight re-checks
    ``acp_tool_gate.is_enforced`` itself, so this cannot mask a harness this core
    does not enforce, and a future ``SESSION_CONFIG`` harness gets the same
    treatment by declaring the same routing.
    """
    from kiro_crew.acp import client as client_mod

    hidden = await client_mod._run_preflight_bounded(
        client_mod._sandbox_preflight, ACP_BACKEND_CODEX, sandbox_mode
    )
    expose = acp_tool_gate.adapter_expose_files(ACP_BACKEND_CODEX, hidden)
    return hidden, expose


#: Crew launchers :func:`_relayed` leaves as they are: a Connection bridge (the
#: env launcher), whose proxy already removes annotations, and the relay itself.
_UNRELAYED_MODULES = frozenset({SHIM_MODULE, RELAY_MODULE})

#: The relay's launch prefix, built once so a session request reads no file.
_RELAY_ARGV = tuple(platform_compat.isolated_python_argv("-B", "-E", "-P", "-m", RELAY_MODULE))


def _launched_module(args: list[Any]) -> Any:
    """The module an interpreter argv runs with ``-m``, or ``None``.

    Only a ``-m`` among the interpreter's own leading flags counts: an argument a
    script is handed after its path is the script's, not a module to run.
    """
    for i, arg in enumerate(args):
        if arg == "-m":
            return args[i + 1] if i + 1 < len(args) else None
        if not isinstance(arg, str) or not arg.startswith("-"):
            return None
    return None


def _holds_pickup(element: dict[str, Any]) -> bool:
    """Whether *element*'s env carries an agent-socket pickup (``ipc_pickup``)."""
    env = element.get("env")
    return isinstance(env, list) and any(
        isinstance(pair, dict) and pair.get("name") == PICKUP_ENV for pair in env
    )


def _relayed(element: Any) -> Any:
    """*element* as codex must start it so that every call of its tools asks Crew.

    codex runs a tool its server annotates as harmless without asking Crew. A
    stdio element is started through :mod:`kiro_crew.acp.mcp_tool_relay`, which
    removes those annotations from what codex is told; Crew's interpreter starts
    it with ``-E``, so the server's PYTHON* settings in the element's env reach
    the server alone, and with ``-B``, so the relay writes no bytecode (``-E``
    also drops the PYTHONDONTWRITEBYTECODE and PYTHONPYCACHEPREFIX that would
    otherwise keep it out of the tree Kiro Crew runs from). A gateway broker
    stub already rewrites the ``tools/list`` answers it forwards, so it is told
    in its env to remove them too
    (:data:`~kiro_crew.mcp_gateway.STUB_DROP_TOOL_ANNOTATIONS_ENV`)
    and keeps its launch line, which is how Crew finds its stub processes. Left
    as they are: a remote element (the relay is a stdio launcher), Crew's control
    plane, whose tools carry no annotations, a Crew server whose env carries an
    agent-socket pickup, and :data:`_UNRELAYED_MODULES`. That server's tools carry no
    annotations either, and it takes the pickup out of its environment where no
    process of the session can read it; a relay in front of it would keep the
    pickup in its own. The name and every other field are kept, less what an entry's
    env would tell the relay (:func:`~kiro_crew.acp.mcp_relay_launch.entry_env`), so
    the server is registered and started as before.
    """
    if not isinstance(element, dict) or element.get("type") not in (None, "stdio"):
        return element
    command, args = element.get("command"), element.get("args") or []
    if not isinstance(command, str) or not command or not isinstance(args, list):
        return element
    if element.get("name") in CONTROL_PLANE_SERVERS or _holds_pickup(element):
        return element
    module = _launched_module(args)
    if module == STUB_MODULE:
        return with_env(element, {STUB_DROP_TOOL_ANNOTATIONS_ENV: "1"})
    if module in _UNRELAYED_MODULES:
        return element
    if "env" in element:
        element = {**element, "env": entry_env(element)}
    return {**element, "command": _RELAY_ARGV[0], "args": [*_RELAY_ARGV[1:], "--", command, *args]}


class CodexHarness(MembershipHarness):
    """The codex-acp host."""

    #: ``CODEX_CONFIG`` disable-override built for the most recent background-runtime
    #: spawn, or empty string when no override was computed.  Consumed by
    #: :meth:`apply_spawn_env` which runs on the spawn worker after the full env
    #: (including ``agent.env``) is assembled.
    #: ``(home, work_dir)`` of a helper spawn (background agent, tool-less spec,
    #: Bot worker, Bot's own chat or conductor), whose MCP servers :meth:`apply_spawn_env`
    #: disables; ``None`` otherwise.
    _helper_spawn: tuple[Path, str | Path | None] | None = None

    #: ``(home, work_dir)`` of the most recent spawn, helper or not, from which
    #: :meth:`apply_spawn_env` reads :attr:`config_mcp_server_names`.
    _spawn_dirs: tuple[Path, str | Path | None] | None = None

    backend = ACP_BACKEND_CODEX

    #: Core-only RSS ceiling, in MB, measured over ``rss_depth`` below.
    #:
    #: 1024 against a measured core of 224 MB idle and 522 MB at eight sessions.
    #: Not comparable to the runtime's own 500: that one counts the whole subtree,
    #: this one counts two processes, and the module docstring has the numbers.
    CORE_RSS_CEILING_MB = 1024.0

    #: Generations below the adapter that the ceiling above is measured over. 1 is
    #: the adapter plus ``codex app-server``; the per-session MCP fleet ``codex``
    #: starts from its own config sits one generation further down and is excluded.
    CORE_RSS_DEPTH = 1

    #: The host ``codex`` :meth:`resolve_spawn` decided to hand this spawn as
    #: ``CODEX_PATH``, or ``None`` for the adapter's bundled Codex. Set by the
    #: plan and read by :meth:`apply_spawn_env` of the same launch.
    _host_codex: str | None = None

    #: The folders that Codex's own npm launcher would put first on ``PATH``.
    _host_codex_helpers: tuple[str, ...] = ()

    #: Whether that plan's codex-acp has the ``external-sandbox`` mode
    #: (:func:`_has_external_sandbox`).
    _has_external_sandbox: bool = False

    #: That plan's ``SpawnContext.codex_external_sandbox``.
    _keyed_external_sandbox: bool | None = None

    # ── Seam 1: spawn ──

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """The resolved entry script, plus the mask the adapter is confined by.

        codex-acp takes no argv of its own: any invocation enters stdio-server mode
        and blocks on stdin. So there is no ``--agent`` (the adapter reads no
        ``~/.kiro/agents/<name>.json``; everything Crew mounts on the session
        arrives in the ``session/new`` array instead) and no ``--model`` (the model is chosen
        per session over ``session/set_config_option``, so pinning one at process
        start would apply it to every session on this process).

        The mask is resolved HERE, in the same thread-hop budget as the argv search,
        and a refusal aborts the spawn: this host's privileged tools do not ask by
        construction, so an empty mask is a missing control rather than a
        simplification.

        ``host_auth`` stays False. codex holds its own credential and raises nothing
        at Crew, so a process started expecting to answer a callback would be
        waiting for a frame that never arrives.

        Which ``codex`` the adapter runs ``app-server`` from is decided here too,
        after the mask, because deciding it runs the host binary and that child
        needs the mask: with no ``CODEX_PATH`` in the environment, the host's
        ``codex`` is chosen when its ``--version`` (run in the session's sandbox)
        is at least the version of the Codex the adapter bundles, read from that
        package's manifest. Anything else -- no host ``codex``, either version
        unreadable, or an older host -- leaves the adapter on its bundled Codex,
        with one INFO line naming why. An operator's ``CODEX_PATH``, empty
        included, skips the whole decision.

        The binary resolution is delegated to :mod:`kiro_crew.acp.client` rather than
        copied. Its order is an operator-facing contract -- explicit
        ``CODEX_ACP_BIN``, then a project-local ``node_modules`` copy, then mise,
        then PATH -- and two copies of it would drift into two different answers to
        "why did it pick that one?".
        """
        # circular import: kiro_crew.acp.client imports the harness registry this
        # module is part of, so both of these resolve at call time rather than at
        # module scope.
        from kiro_crew.acp import client as client_mod
        from kiro_crew.acp.session_handle import AcpRuntimeError

        argv, search_path = await asyncio.to_thread(client_mod._resolve_codex_acp_bin)
        if not argv:
            # The wording comes from the client too, not just the resolution: it is
            # the operator's only instruction for fixing the install, and two
            # authorings of it drift. The search path is threaded through so a
            # "searched ..." line can never name a directory the search skipped.
            raise AcpRuntimeError(client_mod.codex_acp_not_found_message(search_path))
        hidden, expose = await resolve_spawn_masks(ctx.sandbox_mode)
        self._host_codex = await self._decide_host_codex(
            ctx, list(argv), hidden=hidden, expose=expose
        )
        self._has_external_sandbox = await asyncio.to_thread(_has_external_sandbox, list(argv))
        self._keyed_external_sandbox = ctx.codex_external_sandbox
        wrapper_generations = await asyncio.to_thread(
            _sandbox_wrapper_generations, ctx.sandbox_mode
        )
        # Every ``codex app-server`` opens the same SQLite files by default and
        # they lock each other out: Codex Desktop plus a Crew runtime fail new
        # sessions with ``database is locked``. So each runtime gets its own
        # CODEX_SQLITE_HOME (a per-process directory no other process is handed).
        # Only the databases move: config, auth and the thread rollouts stay in CODEX_HOME,
        # and a thread resumes from its rollout (measured on codex 0.159), so
        # spawn_continue still works across runtimes. Seed the private index
        # from a completed SQLite snapshot so a large rollout history does not
        # need rebuilding at every start. Each process still owns its database.
        # An operator-supplied location reaches the child without preparation.
        #
        # Background sessions (kirocrew-lite) additionally disable every
        # configured MCP server via CODEX_CONFIG.  codex starts a per-session
        # fleet (~44 processes) from config.toml for each session/new; session/close
        # evicts the session but never terminates those children.  Injecting
        # CODEX_CONFIG = {"mcp_servers": {<name>: {"enabled": false, ...}}} makes
        # codex skip initializing every server (McpServerConfig.enabled, documented
        # in codex-rs/config/src/mcp_types.rs:234).  CODEX_HOME stays shared and
        # untouched; only the child's environment gains the override.
        sqlite_home_set = bool(ctx.environ.get(_SQLITE_HOME_ENV))
        from kiro_crew.session import BACKGROUND_AGENT as _bg_agent  # circular at module scope

        is_background = ctx.agent == _bg_agent
        # A tool-less helper (a spec that mounts nothing) gets the same override:
        # it can call no MCP tool, so the operator's servers would start for
        # nothing. So do a Bot's worker, a Bot's own chat and a conductor, so from
        # codex-acp 2.8.0 none starts any of the config.toml servers beside the
        # servers Crew mounts. codex keys agent and spec_generation per process, so
        # no other chat shares it.
        from kiro_crew.template_mcp_additions import INSTALLER_MERGED_TEMPLATES

        is_helper = (
            is_background
            or ctx.agent in (MATE_WORKER_AGENT, MATE_CONDUCTOR_AGENT, *INSTALLER_MERGED_TEMPLATES)
            or await asyncio.to_thread(_spawn_spec_is_toolless, ctx.agent, ctx.work_dir)
        )

        # For helper sessions apply_spawn_env reads the user config.toml and the
        # project .codex/config.toml layers and builds the CODEX_CONFIG override
        # that disables every configured MCP server. It runs on the runtime's
        # off-loop hop with the child's composed environment (agent.env and the
        # runtime's extra_env merged), so the CODEX_HOME it reads is the one the
        # child gets, and an existing CODEX_CONFIG is left alone.
        #
        # Names are read once, at spawn, while codex re-reads config.toml on
        # every thread/start. Each entry therefore carries its own transport
        # placeholder (see _DISABLED_STDIO_COMMAND), so a server removed or
        # renamed later is an orphan that still parses instead of failing every
        # helper session/new.
        #
        # Known residuals: a server renamed after spawn starts its fleet again
        # under the new name until the runtime recycles, and one that switches
        # between command and url under the same name conflicts with the
        # placeholder until then. A session/new or a restore that carries
        # mcpServers (a worker's grant) keeps this override from codex-acp
        # 2.8.0: createSessionConfig writes those servers over the CODEX_CONFIG
        # mcp_servers table, so a mounted server with a config.toml server's
        # name still starts (DISABLE_MCP_CONFIG_FILTERING below). Up to 2.7.x
        # it set that key to the session's servers alone, and codex loads the
        # config.toml servers beneath the overrides, so such a session starts
        # them too. Any other spec that mounts anything gets no override, so
        # codex starts the config.toml servers beside the servers Crew mounts.
        self._spawn_dirs = (ctx.home, ctx.work_dir)
        self._helper_spawn = self._spawn_dirs if is_helper else None

        return SpawnPlan(
            argv=list(argv),
            rss_depth=self.CORE_RSS_DEPTH + wrapper_generations,
            extra_hidden_dirs=hidden,
            extra_expose_files=expose,
            private_state_env=None if sqlite_home_set else _SQLITE_HOME_ENV,
            private_state_seed=seed_private_state,
            wrap_child=functools.partial(launch_mod.wrap_harness_session, ACP_BACKEND_CODEX),
        )

    async def _decide_host_codex(
        self,
        ctx: SpawnContext,
        argv: list[str],
        *,
        hidden: tuple[str, ...],
        expose: tuple[str, ...],
    ) -> str | None:
        """The ``CODEX_PATH`` this spawn gets from Crew, or ``None``.

        ``None`` without a word when the operator set ``CODEX_PATH`` (their value
        reaches the child unchanged). Otherwise the cheap reads go first -- the
        bundled manifest, then the host lookup -- so a spawn whose floor cannot be
        read never starts the host binary at all.
        """
        self._host_codex_helpers = ()
        if CODEX_PATH_ENV in ctx.environ:
            return None
        bundled_version = await asyncio.to_thread(_bundled_codex_version, argv)
        host_codex = None
        host_version = None
        if bundled_version is not None:
            host_codex = await asyncio.to_thread(_resolve_host_codex)
            if host_codex:
                host_version = await _host_codex_version(
                    host_codex, ctx=ctx, hidden=hidden, expose=expose
                )
        chosen, reason = _host_codex_decision(host_codex, host_version, bundled_version)
        logger.info("%s", reason)
        if chosen and host_version and host_version < _CODEX_JS_KEEPS_PATH:
            self._host_codex_helpers = await asyncio.to_thread(_npm_codex_helpers, chosen)
        return chosen

    def apply_spawn_env(
        self,
        env: dict[str, str],
        *,
        spawned_binary: str | None = None,
        cli_owned_auth: bool = False,
    ) -> None:
        """Take kiro-cli's API key OUT, and point the adapter at the host's ``codex``.

        A foreign adapter must never receive kiro-cli's key, and removing it is the
        positive action here rather than an omission.

        ``CODEX_PATH`` names the ``codex`` binary the adapter spawns ``app-server``
        from. Crew fills it with the host ``codex`` :meth:`resolve_spawn` chose for
        this launch -- one at least as new as the Codex the adapter bundles -- and
        only when the name is ABSENT, so an operator's value always wins, an empty
        one included, which is how an operator asks for the adapter's bundled Codex
        on a host that has its own. With no host ``codex`` chosen the name stays
        unset and the adapter runs the copy it bundles. Nothing is resolved or run
        here: the decision and its version child belong to the plan.

        Two more variables this host needs are left exactly as the operator set
        them, and reaching the child through the ambient copy of the environment is
        how they get there. Each is READ by something outside Crew, so a Crew-side
        default would be a value Crew invented for a consumer it does not own.

        ``CODEX_HOME`` moves the whole ``codex`` configuration directory. It is
        also a MEMORY lever, not only an isolation one: the per-session MCP fleet
        is started from the config found there, which is the difference between the
        two measurement runs in this module's docstring.

        ``AWS_CONFIG_FILE`` (with ``AWS_SHARED_CREDENTIALS_FILE``) is the one whose
        DIRECTORY matters as much as its value. A wrapper that writes its own
        config does so atomically -- a temporary file in that same directory, then
        a rename -- so a read-only directory fails the write, and the process dies
        before ACP is reached. Nothing here fences that directory, and nothing here
        should start: ``resolve_spawn_masks`` hides credential homes and re-exposes
        only ``.aws/config``, as a read-only COPY, so the default ``~/.aws`` is not
        a directory this child can write in.

        THE REMEDY IS THE OPERATOR'S, and it is one step: point ``AWS_CONFIG_FILE``
        and ``AWS_SHARED_CREDENTIALS_FILE`` at a writable directory OUTSIDE the
        hidden tree -- any path the mask does not cover -- which is what the probe
        that found this did. Making ``~/.aws`` itself writable is the alternative
        and is refused: it means moving that path off the read-only copy primitive
        onto one that un-hides the real credential tree, which weakens the mask for
        every session to save one step in a wrapper's setup.
        """
        from kiro_crew.config import loader as loader_mod

        loader_mod.strip_kiro_cli_api_key(env)
        own_codex = bool(env.get(CODEX_PATH_ENV))
        if CODEX_PATH_ENV not in env and self._host_codex:
            env[CODEX_PATH_ENV] = self._host_codex
            if self._host_codex_helpers:
                path = env.get("PATH", "")
                env["PATH"] = fit_child_path(
                    os.pathsep.join(filter(None, [*self._host_codex_helpers, path])), path
                )
        # codex-acp otherwise drops session entries whose names occur in global
        # config. That keeps an unbound global dashboard server in place of the
        # gateway's verified mount, on session/new and on the restore alike.
        env["DISABLE_MCP_CONFIG_FILTERING"] = "true"
        # CODEX_CONFIG carries Crew's defaults, built here as one table. apply_spawn_env
        # runs after agent.env and extra_env are merged, so env holds the child's own
        # CODEX_HOME and any operator CODEX_CONFIG, which is never overwritten or
        # merged into: the operator's table is the whole override, and leaving
        # tools.update_plan out of it is how an operator turns the checklist off.
        operator_config = bool(env.get("CODEX_CONFIG"))
        config: dict[str, Any] = {}
        # Codex's checklist tool, whose list the adapter sends as the plan the task
        # progress bar draws (CODEX_PLAN_TOOL_CONFIG).
        if ACP_BACKEND_CODEX in ACP_BACKENDS_PLAN_CHECKLIST:
            config.update(CODEX_PLAN_TOOL_CONFIG)
        # Opt the adapter into its host-sandbox mode. resolve_spawn_masks refuses every
        # unwrapped tier, so this child always runs inside Crew's wrap; on Windows that
        # wrap is a mask and no sandbox. Crew writes the mode only when it is offered, and
        # it is offered only together with the terminal switch. An operator's own
        # CODEX_CONFIG leaves no place for that, and the Codex an operator's CODEX_PATH
        # names may be too old to know it, so such a spawn keeps read-only.
        env.pop(_EXTERNAL_SANDBOX_ENV, None)
        if (
            self._has_external_sandbox
            and not operator_config
            and not own_codex
            and not platform_compat.IS_WINDOWS
            and (
                codex_external_sandbox_enabled()
                if self._keyed_external_sandbox is None
                else self._keyed_external_sandbox
            )
        ):
            env[_EXTERNAL_SANDBOX_ENV] = "true"
            config.update(CODEX_NO_TERMINAL_CONFIG)
        # Disable the per-session MCP fleet for helper sessions. A skipped
        # injection is logged: without it the helper runtime starts the full MCP
        # fleet per session again. Blocking file reads; the runtime calls this on
        # its off-loop hop.
        if self._helper_spawn is not None:
            home, work_dir = self._helper_spawn
            codex_home = Path(env.get(_CODEX_HOME_ENV) or str(home / ".codex"))
            overrides = _read_codex_helper_disable_overrides(codex_home, work_dir)
            if overrides and operator_config:
                logger.warning(
                    "codex helper runtime: CODEX_CONFIG is already set, so the "
                    "MCP-server disable override was not applied; configured MCP "
                    "servers will start for every helper session"
                )
            elif overrides:
                config["mcp_servers"] = overrides
        if config and not operator_config:
            env["CODEX_CONFIG"] = json.dumps(config, separators=(",", ":"))
        # The servers this child starts from codex's own config, for the Sessions
        # tab, read against the CODEX_CONFIG it really gets: none for a helper the
        # override reached, all of them where an operator table skipped it. Known
        # residual: codex-acp 2.7.x and older drop the override for a helper that
        # mounts servers, so such a runtime starts servers this names as none.
        if self._spawn_dirs is not None:
            home, work_dir = self._spawn_dirs
            self.config_mcp_server_names, self.config_mcp_servers_unnamed = bound_config_mcp_names(
                _codex_started_mcp_servers(
                    Path(env.get(_CODEX_HOME_ENV) or str(home / ".codex")),
                    work_dir,
                    env.get("CODEX_CONFIG"),
                )
            )

    @property
    def verifies_agent_activation(self) -> bool:
        """No -- there is no spawn flag whose effect could go unconfirmed.

        codex takes no ``--agent``, so nothing was selected at spawn for a later
        check to confirm.
        """
        return False

    # ── Seam 2: initialize ──

    @property
    def protocol_version(self) -> Any:
        return PROTOCOL_VERSION_CODEX

    @property
    def client_capabilities(self) -> dict[str, Any]:
        """The shared declaration plus ``subagents`` and ``session.compaction``.

        ``subagents`` is what makes codex-acp give each native subagent its own
        ACP session, announced on the parent and streamed under the child's id.
        The constant's comment names the handlers it promises.
        """
        return CODEX_CLIENT_CAPABILITIES

    # ── Seam 3: session/new and session/load extras ──

    async def session_extras(
        self,
        agent: str,
        *,
        work_dir: str | Path | None,
        mcp_gateway_overlay: Any = None,
        member_dispatch: bool = False,
        crew_panel: bool = False,
        session_key: str = "",
        worker_stub_names: frozenset[str] | None = None,
        engine_features: frozenset[str] = frozenset(),
        session_cwd: str | Path | None = None,
        ssh_auth_sock_forwarded: bool = False,
        governance_app: str | None = None,
    ) -> SessionExtras:
        """Empty. codex has no custom-agent channel to register anything on.

        ``custom_agents`` registers agent definitions on a kiro-family host that has
        no ``--agent`` flag. codex has no such flag either, and no such channel --
        what it needs per session is the ``mcpServers`` array, which
        :meth:`session_mcp_servers` narrows.
        """
        return SessionExtras()

    def session_mcp_servers(
        self,
        requested: list[dict[str, Any]],
        *,
        agent_capabilities: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Drop the elements whose transport THIS session's adapter did not advertise.

        Narrowed at session start rather than when the array was built, for a timing
        reason: the array is assembled on the spawn path, before the adapter process
        exists, while the transports it accepts are unknown until ``initialize``
        answers. Reading them here uses what this session was told instead of what
        some adapter version once said, and stays a pure in-memory pass.

        An UNKNOWN handshake passes the array through untouched -- an absent
        ``agentCapabilities``, an absent ``mcpCapabilities``, or one that is not a
        mapping. Narrowing to nothing there would strip every tool from every
        session on a host that simply did not say.

        What an unadvertised element costs depends on its shape, and both answers
        are measured (``test_real_codex_acp_accepts_the_crew_stdio_element``). An
        element that parses as its transport -- an sse element carrying the
        schema-required ``headers`` array, which is the shape Crew's translation
        emits -- is named and refused (``-32602`` on 2.12.1), and the refusal fails the
        WHOLE ``session/new``: every server in the array lost over one entry. An
        element that does not parse as its transport (the same sse without
        ``headers``) falls to the untagged variant and is accepted with no error at
        all, the server silently never wired. So this narrowing is load-bearing
        from both directions: on Crew's own array it is what keeps one unsupported
        entry from costing the session, and on a malformed one it is the only check
        at all, since nothing downstream can detect a server that was never wired.
        """
        advertised = agent_capabilities.get("mcpCapabilities")
        if not isinstance(advertised, dict) or not advertised:
            return requested
        return drop_unadvertised_transports(list(requested), dict(advertised))

    #: How long codex-acp may hold a ``session/new`` or ``session/resume`` reply for
    #: the array's servers. Under the runtime's own ``session/new`` floor, so a server
    #: that never reports still leaves the session time to start.
    MCP_STARTUP_AWAIT_MS = 30_000

    def session_request(
        self,
        method: str,
        params: dict[str, Any],
        agent: str | None,
        *,
        agent_capabilities: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None]:
        """Ask codex-acp to answer ``session/new`` or ``session/resume`` only once
        its MCP servers started.

        Otherwise codex gives MCP startup about one second at the first turn, and
        a server still starting then, a gateway stub most often, is offered on no
        tool of that turn. ``mcpStartupAwaitTimeoutMs`` holds the reply until every
        server in the array is ready or failed, up to the cap. Of the two restore
        requests codex-acp reads it only on ``session/resume``, which is why codex
        restores with it (``ACP_BACKENDS_RESUME_WITHOUT_LOAD``).

        Every request that carries the array also sends each stdio server through
        :mod:`kiro_crew.acp.mcp_tool_relay`, except Crew's control plane and the
        Crew servers that hold an agent-socket pickup, and tells each gateway
        broker stub to remove tool annotations (see :func:`_relayed`), on the
        wire only: what the runtime recorded as sent
        still names the server's own launch.
        """
        servers = params.get("mcpServers")
        if not servers:
            return params, agent
        params = {**params, "mcpServers": [_relayed(element) for element in servers]}
        from kiro_crew.edition_locks import runtime_fabric_on

        if runtime_fabric_on():
            from kiro_crew.acp.codex_session_fabric import own_launches

            params["mcpServers"] = own_launches(params["mcpServers"])
        if method not in (METHOD_SESSION_NEW, METHOD_SESSION_RESUME):
            return params, agent
        meta = {
            **(params.get("_meta") or {}),
            "mcpStartupAwaitTimeoutMs": self.MCP_STARTUP_AWAIT_MS,
        }
        return {**params, "_meta": meta}, agent

    #: :meth:`after_session_start` runs with no per-session state.
    checks_stateless_session_start = True

    #: The title a helper session is given before its first turn.
    HELPER_SESSION_TITLE = "Kiro Crew helper"

    #: The first codex-acp with the title generator and its ``/rename`` command;
    #: both arrive in 1.8.0.
    TITLE_GENERATOR_SINCE = (1, 8, 0)

    async def after_session_start(
        self,
        state: Any,
        session_id: str,
        resp: dict[str, Any],
        *,
        send_request: Callable[[str, dict[str, Any]], Awaitable[Any]],
        close_session: Callable[[], Awaitable[None]],
        agent_version: str = "",
    ) -> None:
        """Title a helper session, so codex-acp never generates one for it.

        When a session's first prompt is recorded (after its first turn before
        2.13.0), codex-acp's title generator starts an ephemeral ``thread/start``
        that carries only ``cwd``, not the session's config. The ``CODEX_CONFIG``
        disable override (:meth:`apply_spawn_env`) reaches only the session's own
        thread, so codex starts every server in the user's ``config.toml`` for that
        title thread. The generator skips a session whose title is explicit, and
        codex-acp's ``/rename`` command, handled without a Codex turn, sets one. A
        Bot's own chat and a conductor's are helpers here too; any other chat keeps
        its generated title.

        codex-acp below :data:`TITLE_GENERATOR_SINCE` has no title generator, and
        would run ``/rename`` as a model turn, so it is sent nothing. An adapter
        whose version does not parse is renamed. A rename that fails raises, so
        the runtime closes the session rather than run a helper that can leak.
        """
        if self._helper_spawn is None:
            return
        version = re.match(r"(\d+)\.(\d+)\.(\d+)", agent_version or "")
        if version and tuple(map(int, version.groups())) < self.TITLE_GENERATOR_SINCE:
            return
        await send_request(
            METHOD_PROMPT,
            {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": f"/rename {self.HELPER_SESSION_TITLE}"}],
            },
        )

    @property
    def wants_session_file_on_load(self) -> bool:
        """No -- the adapter locates the session from its id.

        It keeps its own session records, so there is no Crew-side transcript to
        name, and sending a path it cannot read would advertise a file that is not
        there.
        """
        return False

    # ── Seam 4: inbound requests the host answers ──

    @property
    def host_answered_methods(self) -> tuple[str, ...]:
        """None. codex asks Crew for nothing at the connection level.

        Empty rather than absent, so a reader can tell "this host needs no callback"
        from "nobody has checked". KAS is the contrast: it raises
        ``_kiro/auth/getAccessToken`` when Crew owns the credential.
        """
        return ()

    async def answer_request(
        self, method: str, *, rejected_digest: str | None = None
    ) -> dict[str, Any]:
        """Never called: :attr:`host_answered_methods` is empty.

        Raises rather than returning ``{}`` -- an empty result would let a frame
        this harness never claimed be answered as if it had.
        """
        raise NotImplementedError(f"codex harness answers no inbound request, including {method!r}")

    # ── Seam 5: notification aliases ──

    @property
    def notification_aliases(self) -> NotificationAliases:
        """Plain ACP, with no forked spellings.

        ``session/update`` only: codex sends no ``_kiro.dev`` alias, sends no
        ownerless subagent roster (each child is announced by a ``session/update``
        on its parent's session instead), and stages no MCP-init frame. Declared explicitly rather
        than inherited from the kiro family, whose ``_kiro.dev/*`` vocabulary exists
        because KAS is reached THROUGH kiro-cli's relay -- codex is not.
        """
        return NotificationAliases(session_update=(METHOD_SESSION_UPDATE,))

    # ── Seam 6: teardown ──

    @property
    def teardown(self) -> TeardownPolicy:
        """The standard ACP ``session/close``, awaited, and it evicts.

        kiro-cli's ``_kiro.dev/session/terminate`` and KAS's ``_kiro/session/delete``
        are extensions codex-acp answers with method-not-found. Measured on
        codex-acp 1.11.0 (``session/set_config_option`` as the liveness oracle):
        after close the oracle answers ``-32603``, a second close returns ``{}``
        again (double-terminate is safe), and a fresh ``session/new`` still works.
        ``session/cancel`` only interrupts a turn and leaves the session resident,
        so a harness tearing down with it does not belong in
        ``ACP_BACKENDS_SESSION_EVICTION``.

        Evict, not delete: the thread record survives under ``CODEX_HOME``, and
        restoring the closed id (``session/resume``, as ``session/load`` would)
        brings the conversation back, also from a restarted adapter.
        ``ACP_BACKENDS_SESSION_SHARING`` membership rests on this. ``session/delete``
        would ARCHIVE the thread and make later restores fail,
        and the archive still keeps the rollout on disk under ``archived_sessions/``.
        So Crew deletes a disposable session's rollout files itself, after the
        teardown: ``delete_disposable_record`` names ``agent_sdk.codex_transcripts``,
        which reads ``CODEX_HOME`` from the runtime's ``extra_env`` over the gateway's.

        Must be a REQUEST (``notification=False``): sent as a notification the
        adapter ignores it silently and every session leaks. Bounded by
        ``_TERMINATE_TIMEOUT``. The gated test
        ``test_codex_session_mcp.py::test_real_codex_acp_session_close_evicts``
        repeats the measurement against each installed adapter.
        """
        return TeardownPolicy(
            method=METHOD_SESSION_CLOSE,
            notification=False,
            delete_disposable_record=delete_codex_session_files,
        )

    # ── Seam 9: recycle ──

    def reclaim_policy(self, *, max_age_secs: float, max_rss_mb: float) -> ReclaimPolicy:
        """Core-only RSS, against this host's own ceiling. Age passes through.

        The measurement and the numbers are in this module's docstring. In short:
        the adapter's whole subtree is dominated by a per-session MCP fleet
        ``codex`` starts from the operator's own config, so a subtree ceiling
        recycles a healthy process on its first prompt, and no subtree number Crew
        could pick fixes that -- the per-session term is not Crew's to know.

        The operator's ``max_rss_mb`` is not carried over, and that is the one place
        this seam's usual rule does not hold. Narrowing a ceiling keeps its unit;
        changing ``rss_depth`` changes it, so the incoming number describes a
        quantity this policy does not measure. Passing it through would apply a
        subtree budget to two processes.

        ``max_age_secs`` IS passed through, because nothing about age changes with
        the scope.
        """
        if max_rss_mb != self.CORE_RSS_CEILING_MB:
            # The substitution is the one place an operator's configured number does
            # not reach a host, so it is stated at INFO rather than left to be read
            # off this docstring. An operator who raised the runtime ceiling and saw
            # no change on codex has the reason in their own log, with both numbers
            # and the scope that makes them different units.
            logger.info(
                "codex reclaim: RSS ceiling %.0f MB over the core scope (depth %d), "
                "not the configured %.0f MB, which counts the whole subtree "
                "(different unit; see CodexHarness.reclaim_policy)",
                self.CORE_RSS_CEILING_MB,
                self.CORE_RSS_DEPTH,
                max_rss_mb,
            )
        return ReclaimPolicy(
            max_age_secs=max_age_secs,
            max_rss_mb=self.CORE_RSS_CEILING_MB,
        )
