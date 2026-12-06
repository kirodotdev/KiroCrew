"""Google Antigravity's ACP runtime, one process per session.

Google Antigravity 1.5.25 ships as the standalone ``agy`` CLI (launched as
``agy acp --stdio``). Earlier ACP Registry archives shipped two executables that
had to stay in the same directory: ``agy_acp_server`` (the process Crew
launches) and ``localharness_external`` (the helper that server locates through
``ANTIGRAVITY_HARNESS_PATH``). Resolution checks for ``agy`` first and falls
back to the two-file pair (or follows ``ANTIGRAVITY_ACP_BIN`` explicitly),
requiring the sibling helper only for the two-file distribution.

Antigravity advertises the per-tool ``session/request_permission`` flow in its
default mode. Crew writes that mode after ``session/new`` and ``session/load``
through the shared ``Routing.SESSION_CONFIG`` path. The harness also offers
``accept-edits`` and ``auto``; both suppress permission requests in the harness
itself, so Crew refuses either as a mid-session configuration change. Signed-in
turns show that file reads run without a permission request in the default flow,
so the adapter does not claim a zero-tool contract. Any other call that
completes without one stops the harness (``AcpClient._tripwire_pi_gate``, armed
at spawn); the read-only built-ins are listed in ``HARNESS_UNASKED_TOOL_IDS``,
and the step that writes an allowed new file under an id of its own is carried
from its ask by ``acp.antigravity_new_file_ask``.
"""

from __future__ import annotations

import asyncio
import os
import platform
import shutil
import threading
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew import acp_tool_gate, platform_compat
from kiro_crew.acp import launch as launch_mod
from kiro_crew.acp.harness.base import ProcessAdapter, ProcessSession, SpawnContext, SpawnPlan
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY
from kiro_crew.env import describe_search_path

__all__ = [
    "ANTIGRAVITY_ACP_BIN_ENV",
    "ANTIGRAVITY_HARNESS_PATH_ENV",
    "ANTIGRAVITY_PROTOCOL_VERSION",
    "ANTIGRAVITY_VERIFIED_VERSION",
    "AntigravityLaunch",
    "AntigravityResolution",
    "antigravity_cached_resolution",
    "antigravity_install_hint",
    "antigravity_not_found_message",
    "forget_antigravity_resolution",
    "probe_antigravity_runtime",
    "resolve_antigravity_runtime",
]

# The ACP protocol and release verified against Google's published runtime.
ANTIGRAVITY_PROTOCOL_VERSION = 1
ANTIGRAVITY_VERIFIED_VERSION = "1.5.25"

# Standalone CLI executable (1.5.25+, launched as ``agy acp --stdio``).
ANTIGRAVITY_CLI_BIN = "agy.exe" if platform_compat.IS_WINDOWS else "agy"
ANTIGRAVITY_CLI_ARGS: tuple[str, ...] = ("acp", "--stdio")

# Legacy two-file archive members. Windows adds ``.exe`` to both
# (``agy_acp_server.exe`` and ``localharness_external.exe``).
ANTIGRAVITY_ACP_BIN = "agy_acp_server.exe" if platform_compat.IS_WINDOWS else "agy_acp_server.par"
ANTIGRAVITY_HARNESS_BIN = (
    "localharness_external.exe" if platform_compat.IS_WINDOWS else "localharness_external"
)

#: Operator override for the main executable. The sibling helper is discovered
#: beside it unless ``ANTIGRAVITY_HARNESS_PATH`` names one explicitly.
ANTIGRAVITY_ACP_BIN_ENV = "ANTIGRAVITY_ACP_BIN"

#: The helper variable Antigravity's executable reads. Crew always sets it for the
#: child to the exact sibling it resolved, rather than relying on ambient state.
ANTIGRAVITY_HARNESS_PATH_ENV = "ANTIGRAVITY_HARNESS_PATH"

ANTIGRAVITY_INSTALL_HINT = (
    f"Kiro Crew verifies Google Antigravity ACP {ANTIGRAVITY_VERIFIED_VERSION} only and "
    "refuses other versions until they are verified, so install that one: install the "
    f"agy {ANTIGRAVITY_VERIFIED_VERSION} CLI on PATH (runs `agy acp --stdio`), or download "
    f"agy-acp-server-{ANTIGRAVITY_VERIFIED_VERSION}-PLATFORM.zip from "
    "https://dl.google.com/agy-extensions/releases/OS/ (OS is macos, linux or windows; "
    "PLATFORM is darwin-arm64, darwin-x86_64, linux-x86_64, linux-arm64, windows-x86_64 "
    "or windows-arm64), or set ANTIGRAVITY_ACP_BIN to your agy or agy_acp_server executable."
)

# ``platform.system()`` -> (release directory, archive OS), and ``platform.machine()``
# -> archive architecture, for the archives Google publishes.
_ARCHIVE_OS = {
    "darwin": ("macos", "darwin"),
    "linux": ("linux", "linux"),
    "windows": ("windows", "windows"),
}
_ARCHIVE_ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}


def antigravity_install_hint(system: str | None = None, machine: str | None = None) -> str:
    """The install steps for this host's archive; the generic hint on a host none matches."""
    os_names = _ARCHIVE_OS.get((system or platform.system()).lower())
    arch = _ARCHIVE_ARCH.get((machine or platform.machine()).lower())
    if os_names is None or arch is None:
        return ANTIGRAVITY_INSTALL_HINT
    release_dir, archive_os = os_names
    return (
        f"Install the agy {ANTIGRAVITY_VERIFIED_VERSION} CLI on PATH (`agy acp --stdio`), "
        f"or download https://dl.google.com/agy-extensions/releases/{release_dir}/"
        f"agy-acp-server-{ANTIGRAVITY_VERIFIED_VERSION}-{archive_os}-{arch}.zip and unpack "
        f"{ANTIGRAVITY_ACP_BIN} and {ANTIGRAVITY_HARNESS_BIN} into one directory on PATH, "
        "or set ANTIGRAVITY_ACP_BIN to your agy or agy_acp_server executable. Kiro Crew "
        f"verifies Google Antigravity ACP {ANTIGRAVITY_VERIFIED_VERSION} only and refuses "
        "other versions until they are verified."
    )


@dataclass(frozen=True)
class AntigravityResolution:
    """Resolved Antigravity executables (single-binary ``agy`` CLI or two-file pair)."""

    server: str | None
    helper: str | None
    search_path: str
    cli: bool = False

    @property
    def is_ready(self) -> bool:
        """Whether this resolution can spawn Antigravity ACP."""
        return bool(self.server and (self.cli or self.helper))


_cache: AntigravityResolution | None = None
_cache_lock = threading.Lock()
_cache_generation = 0


def _normalize_executable(path: str | None) -> str | None:
    """Return *path* as an absolute executable path, or ``None`` when it is not executable.

    A relative override is made absolute against the gateway's directory here, before
    the pair is cached or spawned: the child starts in the chat's workspace, where a
    relative path would name some other file.
    """
    if not path or not platform_compat.is_executable_file(path):
        return None
    return os.path.realpath(path) if platform_compat.IS_WINDOWS else os.path.abspath(path)


def _is_cli_binary(path: str | None) -> bool:
    """Whether *path* names the single-binary ``agy`` CLI rather than ``agy_acp_server``."""
    return bool(path) and Path(path).name.lower() in ("agy", "agy.exe")


def _find_main_executable(env: Mapping[str, str], search_path: str) -> tuple[str | None, bool]:
    override = env.get(ANTIGRAVITY_ACP_BIN_ENV, "")
    if override:
        resolved = _normalize_executable(os.path.expanduser(override))
        return resolved, _is_cli_binary(resolved)

    # Prefer the single-binary ``agy`` CLI (1.5.25+), then fall back to the
    # legacy two-file ``agy_acp_server`` archive member.
    from kiro_crew.acp.client import _mise_which

    for candidate, is_cli in ((ANTIGRAVITY_CLI_BIN, True), (ANTIGRAVITY_ACP_BIN, False)):
        mise_resolved = _mise_which(candidate)
        if mise_resolved:
            normalized = _normalize_executable(mise_resolved)
            if normalized:
                return normalized, is_cli
        which_resolved = _normalize_executable(shutil.which(candidate, path=search_path))
        if which_resolved:
            return which_resolved, is_cli
    return None, False


def _find_helper(env: Mapping[str, str], server: str | None, search_path: str) -> str | None:
    explicit = env.get(ANTIGRAVITY_HARNESS_PATH_ENV, "")
    if explicit:
        return _normalize_executable(os.path.expanduser(explicit))

    if server:
        sibling = _normalize_executable(str(Path(server).with_name(ANTIGRAVITY_HARNESS_BIN)))
        if sibling:
            return sibling
    return _normalize_executable(shutil.which(ANTIGRAVITY_HARNESS_BIN, path=search_path))


def _resolve_antigravity_runtime() -> AntigravityResolution:
    """Resolve the Antigravity CLI or two-file pair against one environment snapshot. Blocking."""
    from kiro_crew.acp.client import augmented_path

    env = dict(os.environ)
    search_path = augmented_path(env.get("PATH", ""))
    server, is_cli = _find_main_executable(env, search_path)
    helper = None if is_cli else _find_helper(env, server, search_path)
    return AntigravityResolution(server=server, helper=helper, search_path=search_path, cli=is_cli)


def probe_antigravity_runtime() -> AntigravityResolution:
    """Resolve both components without changing what the next spawn will use.

    Blocking. This is the install probe's read: it must notice a component added
    after the gateway started, while the spawn path keeps its process-lifetime
    answer until an owner-gated re-check clears it.
    """
    return _resolve_antigravity_runtime()


def resolve_antigravity_runtime() -> AntigravityResolution:
    """Return both Antigravity executables, cached for this gateway process.

    Blocking. Spawns call it off the event loop. Ordinary reads must not
    invalidate the cache and change what the next spawn will do behind the
    caller's back; :func:`probe_antigravity_runtime` is the side-effect-free
    fresh read for the install probe.
    """
    global _cache
    with _cache_lock:
        cached = _cache
        generation = _cache_generation
    if cached is not None:
        return cached

    resolved = _resolve_antigravity_runtime()
    with _cache_lock:
        if _cache_generation == generation and _cache is None:
            _cache = resolved
        return _cache or resolved


def antigravity_cached_resolution() -> AntigravityResolution | None:
    """The resolution this process has already cached, if any."""
    with _cache_lock:
        return _cache


def forget_antigravity_resolution() -> None:
    """Drop the process-lifetime resolution after an owner-gated re-check."""
    global _cache, _cache_generation
    with _cache_lock:
        _cache = None
        _cache_generation += 1


def antigravity_not_found_message(resolution: AntigravityResolution) -> str:
    """The actionable error for a half-installed or absent Antigravity pair."""
    missing = []
    if not resolution.server:
        missing.append(ANTIGRAVITY_ACP_BIN)
    if not resolution.helper:
        missing.append(ANTIGRAVITY_HARNESS_BIN)
    searched = describe_search_path(resolution.search_path)
    return (
        f"Google Antigravity ACP is not fully installed: missing {', '.join(missing)} "
        f"({searched}). The main executable and its localharness_external helper are "
        f"distributed together and must stay in the same directory. "
        f"{ANTIGRAVITY_INSTALL_HINT}"
    )


class AntigravityLaunch(ProcessAdapter):
    """Launch Google Antigravity's two-file standalone ACP runtime."""

    backend = ACP_BACKEND_ANTIGRAVITY

    def __init__(self) -> None:
        super().__init__()
        self._helper_path = ""

    async def resolve_spawn(self, ctx: SpawnContext) -> SpawnPlan:
        """Apply the enforced-host floor and mask first, then resolve the pair and warm MCP."""
        session = ctx.session
        assert session is not None, "antigravity is launched for one session"
        # The enforced-host floor and mask FIRST, before the binary lookup, so a host
        # that refuses the session never names an install command.
        hidden = await launch_mod._run_preflight_bounded(
            launch_mod._sandbox_preflight, self.backend, ctx.sandbox_mode
        )
        resolution = await asyncio.to_thread(resolve_antigravity_runtime)
        if not resolution.is_ready or not resolution.server:
            raise AcpError(antigravity_not_found_message(resolution))

        # The mirror reads the agent spec into this session's MCP cache. Antigravity
        # reads no Kiro agent file of its own, so this call must precede session/new.
        await session._prepare_session_mcp()
        self._helper_path = "" if resolution.cli else (resolution.helper or "")
        # The mode write proves the asking state; nothing proves the harness then asks
        # before every call. Arm the completed-unasked tripwire
        # (``AcpClient._tripwire_pi_gate``): a call that completes with no permission
        # request ends the session, unless it is one of the read-only built-ins
        # Antigravity runs unasked by design (its ``HARNESS_UNASKED_TOOL_IDS`` row),
        # or the one step an allowed new-file ask vouches for
        # (``acp.antigravity_new_file_ask``). Fail-closed: any other unasked
        # completion, a tool whose name was never recorded included, stops the
        # harness after that call ran. Also, a call Crew allowed may still complete
        # once after Antigravity reported it ``failed``, as it does for every open
        # call after a step error.
        session._unasked_shell_tripwire = True
        argv = [resolution.server, *ANTIGRAVITY_CLI_ARGS] if resolution.cli else [resolution.server]
        label = "agy" if resolution.cli else "agy_acp_server"
        return SpawnPlan(
            argv=argv,
            spawn_label=label,
            stderr_label=label,
            extra_hidden_dirs=hidden,
            extra_expose_files=acp_tool_gate.adapter_expose_files(self.backend, hidden),
        )

    def session_mcp_servers(self, session: ProcessSession) -> list[dict[str, Any]]:
        """The Antigravity session's own ``mcpServers`` entries, warmed by the spawn."""
        return session._antigravity_session_mcp_servers()

    def apply_spawn_env(self, env: dict[str, str], *, spawned_binary: str | None = None) -> None:
        """Point the server at the exact helper resolved for this launch."""
        if self._helper_path:
            env[ANTIGRAVITY_HARNESS_PATH_ENV] = self._helper_path
