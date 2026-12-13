"""Session-scoped MCP client used by the Kiro BYO harness.

0.1.3 keeps Crew MCP's broker security boundary but removes MCP discovery
from the synchronous ``session/new``/``session/load`` critical path.

The design intentionally follows the patterns used by Kiro Crew's pooled MCP
projection and modern agent runtimes:

* session creation schedules MCP warm-up and returns immediately;
* the first prompt waits only when a tool catalogue is genuinely still unknown;
* stable Crew-owned catalogues are remembered process-wide as "last known" tool
  schemas, while each session still owns its own authenticated stdio processes;
* actual calls never reuse another session's process or HTTP session identity;
* stdio and Streamable HTTP auto-negotiate modern/legacy MCP; deprecated SSE fails closed;
* failed/stale connections may retry on the call path instead of silently
  turning a cached schema into ambient host access.

Kiro BYO exposes native read/glob/grep separately; Crew MCP still does not grant native shell/write authority.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Collection

from .. import __version__
from ..config import home_dir
from .mcp_transports import (
    HttpMcpServer,
    MCP_LATEST_HANDSHAKE_VERSION,
    MCP_MODERN_VERSION,
    McpError,
    McpAdmissionError,
    McpInputRequired,
    McpJsonRpcError,
    McpProtocolError,
    McpTransportError,
    StdioMcpServer,
)


from .mcp_schema_validation import DEFERRED_TOOL_ACTIVE_LIMIT, DEFERRED_TOOL_SEARCH_NAME

# Wire revision constants are owned by mcp_transports.  Re-exporting the imported
# names here preserves the historical public surface without creating a second
# source of truth.


_DEFERRED_TOOL_SEARCH_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": DEFERRED_TOOL_SEARCH_NAME,
        "description": (
            "Load relevant deferred tool definitions. For BYO specialists use server "
            "'kiro-byo-native' and a tool name or capability, e.g. 'analyze_image', 'consult_text' or 'transcription'. "
            "For Crew MCP use keywords such as 'chat history' or 'schedule reminder'. Without a server filter, search both catalogues. "
            "Discovery does not execute tools or grant permission."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Short capability keywords or exact tool name; Unicode supported. For server kiro-byo-native, query * loads the bounded specialist catalogue. English keywords help English-only Crew MCP catalogues.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 12,
                    "description": "Maximum number of tool definitions to load. Default 8.",
                },
                "server": {
                    "type": "string",
                    "description": (
                        "Optional catalogue filter, e.g. kiro-byo-native for BYO specialists "
                        "or kirocrew-core for host MCP tools."
                    ),
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class ToolBinding:
    public_name: str
    server_name: str
    tool_name: str
    description: str
    input_schema: dict[str, Any]
    # MCP annotations are untrusted behavior hints. They are forwarded for UI
    # context only and never used to auto-approve or lower policy.
    annotations: dict[str, bool] = field(default_factory=dict)
    output_schema: Any = None



def _safe_component(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9_-]+", "_", value).strip("_")
    return value or "tool"


# These are Crew-owned broker surfaces. Their *process/session identity* must
# remain per-session, but their tool schemas are stable for a running Crew build.
# Ignoring session-token env values only for these names gives useful process-wide
# schema reuse without making a third-party server's env-dependent catalogue lie.
_CREW_STABLE_CATALOG_SERVERS = frozenset({
    "kirocrew-core",
    "kirocrew-cron",
    "kirocrew-computer",
})
# Crew's member DM control servers carry a different identity per session.
# Unlike an arbitrary third-party MCP they MUST complete a live handshake
# before their cached tool schemas can become executable or visible.
_CREW_MEMBER_MOUNT_SERVERS = frozenset({"kirocrew-dashboard", "kirocrew-panel"})
# Work ledger has a session-specific identity, like the dashboard, but is
# NOT a member-mount exception to Saved Agent visibility.
_CREW_LIVE_REQUIRED_SERVERS = _CREW_STABLE_CATALOG_SERVERS | _CREW_MEMBER_MOUNT_SERVERS | {"kirocrew-work"}
_CREW_WORK_ENTRY_TOOLS = {
    "kirocrew-work": frozenset({"work_brief", "work_report", "work_ledger_read", "work_ledger_record", "accept_eval"}),
    "kirocrew-dashboard": frozenset({"work_dispatch"}),
}


def _crew_build_fingerprint() -> str | None:
    """Reuse the host's code identity, not a BYO security or trust verdict.

    Older hosts or standalone ACP installations may not expose this API.
    In that case stable Crew schema reuse is disabled; live discovery remains.
    Do not synthesize a weaker identity from the version or __init__.py mtime.
    """
    try:
        from kiro_crew.code_fingerprint import code_fingerprint
        value = code_fingerprint()
    except Exception:
        # Optional host API; missing dependencies or an incompatible host must
        # not prevent live MCP discovery. No value is an authorization token.
        return None
    return value if isinstance(value, str) and 0 < len(value) <= 256 and value.strip() else None


@dataclass(frozen=True)
class McpCallOutcome:
    """Protocol-level outcome separate from model-readable tool text.

    ``dispatched`` records that the remote invocation was attempted. A failed
    dispatched call may have committed side effects, even if a server reports
    ``isError``. Text is never used as the source of failure status.
    """

    text: str
    is_error: bool = False
    dispatched: bool = False
    images: tuple[tuple[str, str], ...] = field(default=(), repr=False)


class McpManager:
    """Own the MCP subprocesses for one ACP session.

    Processes are never shared between ACP sessions.  Only immutable tool schema
    catalogues may be reused process-wide, mirroring the "last known tools"
    behavior common in long-lived MCP clients while preserving Crew's per-session
    broker identity and permission boundary.
    """

    _catalog_cache_lock = threading.RLock()
    _catalog_cache: dict[tuple[Path, str], list[dict[str, Any]]] = {}
    _persistent_cache_loaded: set[Path] = set()

    def __init__(self, entries: list[dict[str, Any]], *, share_catalog: bool = True,
                 require_live_catalog: bool = False) -> None:
        self._share_catalog = share_catalog
        self._require_live_catalog = require_live_catalog
        # Capture the app scope before starting worker threads. ContextVars do
        # not automatically follow ThreadPoolExecutor work.
        self._cache_home = home_dir().absolute() if share_catalog else None
        self.servers: dict[str, StdioMcpServer | HttpMcpServer] = {}
        self.bindings: dict[str, ToolBinding] = {}
        # Per-session identity pins; None permanently quarantines an ambiguous alias.
        self._binding_identities: dict[str, tuple[str, str] | None] = {}
        self.startup_durations_ms: dict[str, float] = {}
        self.startup_failures: dict[str, str] = {}
        self.catalog_cache_hits: set[str] = set()
        # A persisted schema is only a display hint, never proof that this
        # session's Crew broker has granted the tool. Authenticated handshakes
        # establish live verification separately for every session.
        self._live_verified_servers: set[str] = set()
        self._last_host_refresh: float = 0.0
        self._host_refresh_lock = threading.Lock()
        self._binding_lock = threading.RLock()
        self._start_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._server_ready_events: dict[str, threading.Event] = {}
        self._start_scheduled = False
        self._closed = False
        self._raw_entries: list[dict[str, Any]] = []

        for entry in entries:
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("type") or "stdio").lower()
            name = str(entry.get("name") or "").strip()
            if not name:
                continue
            if name in self.servers:
                raise McpError(f"duplicate MCP server name {name!r} in session projection")
            if kind in {"", "stdio"}:
                command = str(entry.get("command") or "").strip()
                args_raw = entry.get("args") or []
                if not command or not isinstance(args_raw, list):
                    raise McpError(f"invalid stdio MCP server {name!r}: command/args are required")
                env: dict[str, str] = {}
                raw_env = entry.get("env", [])
                if not isinstance(raw_env, list):
                    raise McpError("invalid MCP environment projection")
                seen_env = set()
                for pair in raw_env:
                    if (not isinstance(pair, dict) or not isinstance(pair.get("name"), str)
                            or not isinstance(pair.get("value"), str)):
                        raise McpError("invalid MCP environment projection")
                    key = pair["name"]
                    canonical = key.upper() if os.name == "nt" else key
                    if canonical in seen_env or not key or "=" in key or "\x00" in key or "\x00" in pair["value"]:
                        raise McpError("invalid or duplicate MCP environment projection")
                    seen_env.add(canonical)
                    env[key] = pair["value"]
                args = [str(v) for v in args_raw]
                self.servers[name] = StdioMcpServer(name, command, args, env)
                self._raw_entries.append({
                    "type": "stdio",
                    "name": name,
                    "command": command,
                    "args": args,
                    "env": dict(env),
                })
                continue
            if kind == "http":
                url = str(entry.get("url") or "").strip()
                if not url.lower().startswith(("http://", "https://")):
                    raise McpError(f"invalid HTTP MCP server {name!r}: absolute http(s) url is required")
                headers: dict[str, str] = {}
                raw_headers = entry.get("headers") or []
                if isinstance(raw_headers, list):
                    for pair in raw_headers:
                        if isinstance(pair, dict) and isinstance(pair.get("name"), str):
                            headers[str(pair["name"])] = str(pair.get("value") or "")
                self.servers[name] = HttpMcpServer(name, url, headers)
                self._raw_entries.append({"type": "http", "name": name, "url": url, "headers": dict(headers)})
                continue
            raise McpError(
                f"unsupported MCP transport {kind!r} for server {name!r}; "
                f"Kiro BYO {__version__} supports stdio and Streamable HTTP. Deprecated SSE fails closed."
            )

        if self.servers and self._cache_home is not None:
            self._load_persistent_cache_once(self._cache_home)
            self._seed_cached_catalogues()
        if not self.servers:
            self._ready_event.set()

    @classmethod
    def clear_process_catalog_cache(cls) -> None:
        """Test/debug hook. Does not affect any already-created manager."""
        with cls._catalog_cache_lock:
            cls._catalog_cache.clear()
            cls._persistent_cache_loaded.clear()

    @staticmethod
    def _persistent_cache_path(home: Path) -> Path:
        # Retain the existing path; schema v2 invalidates legacy cache rows.
        return home / "data" / "mcp_catalog_cache_v1.json"

    @staticmethod
    def _read_catalog_file(path: Path) -> dict[str, list[dict[str, Any]]]:
        # A schema cache is optional and untrusted. Never follow an explicitly
        # redirected cache file or directory, and bound its read size.
        for entry in (path.parent.parent, path.parent, path):
            if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                raise PermissionError("redirected MCP catalogue cache")
        try:
            with path.open("rb") as stream:
                data = stream.read(4 * 1024 * 1024 + 1)
            if len(data) > 4 * 1024 * 1024:
                return {}
            payload = json.loads(data)
        except (FileNotFoundError, ValueError, RecursionError):
            return {}
        if not isinstance(payload, dict) or payload.get("schema_version") != 2:
            return {}
        raw = payload.get("catalogues")
        if not isinstance(raw, dict):
            return {}
        return {key: tools for key, tools in list(raw.items())[-256:]
                if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{64}", key)
                and isinstance(tools, list) and all(isinstance(tool, dict) for tool in tools)}

    @classmethod
    def _load_persistent_cache_once(cls, home: Path) -> None:
        with cls._catalog_cache_lock:
            if home in cls._persistent_cache_loaded:
                return
            cls._persistent_cache_loaded.add(home)
            try:
                rows = cls._read_catalog_file(cls._persistent_cache_path(home))
            except OSError:
                return
            for key, tools in rows.items():
                scoped_key = (home, key)
                cls._catalog_cache[scoped_key] = tools

    @classmethod
    def _persist_catalog_cache(cls, home: Path, key: str) -> None:
        # Public schema hints only. Use the existing BYO state transaction
        # helpers, rather than a second cross-process write protocol.
        from ..state_io import _atomic_json_write, _file_transaction_lock
        path = cls._persistent_cache_path(home)
        try:
            # Refuse redirection before opening the sidecar lock.
            for entry in (home, path.parent, path):
                if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                    return
            with cls._catalog_cache_lock:
                current = cls._catalog_cache.get((home, key))
            if current is None:
                return
            with _file_transaction_lock(path, timeout=0.2):
                rows = cls._read_catalog_file(path)
                rows.pop(key, None)
                rows[key] = current
                rows = dict(list(rows.items())[-256:])
                payload = {"schema_version": 2, "updated_at": time.time(), "catalogues": rows}
                if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) <= 4 * 1024 * 1024:
                    _atomic_json_write(path, payload)
        except (OSError, ValueError, TypeError, RecursionError):
            pass  # A cache failure must not block live tool discovery.

    @staticmethod
    def _catalog_key(server: StdioMcpServer | HttpMcpServer) -> str | None:
        if isinstance(server, StdioMcpServer):
            env: list[tuple[str, str]]
            if server.name in _CREW_STABLE_CATALOG_SERVERS:
                # Crew's broker/session token changes per session, but does not change
                # the public schema of these three built-in servers. Include the Crew
                # build fingerprint so an app update cannot inherit stale schemas.
                env = []
                build = _crew_build_fingerprint()
                if build is None:
                    return None
                build = "crew-native:" + build
            else:
                env = sorted(server.env.items())
                build = "session-sensitive"
            identity: Any = ["stdio", server.name, server.command, server.args, env, build]
        else:
            # Header values can contain OAuth/API secrets. Hashing the complete
            # identity is useful for in-memory cache invalidation, but HTTP
            # catalogues are never added to the durable cache below.
            identity = ["http", server.name, server.url, sorted(server.headers.items())]
        payload = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def is_crew_member_mount(self, server_name: str) -> bool:
        """Identify Crew's per-session member control mounts (never cached).

        A same-named arbitrary MCP server is not sufficient. Crew itself
        supplies a session-scoped stdio invocation and member identity in
        session/new; the Crew dashboard MCP still validates that identity on
        each request. This is a VISIBILITY hint, not a permission grant.
        """
        invocation = {"kirocrew-dashboard": "mcp-dashboard", "kirocrew-panel": "mcp-panel"}.get(server_name)
        if invocation is None:
            return False
        for entry in self._raw_entries:
            if entry.get("name") != server_name or entry.get("type") != "stdio":
                continue
            args = entry.get("args") or []
            env = entry.get("env") or {}
            key = str(env.get("KIROCREW_SESSION_KEY") or "")
            for prefix in ("dashboard_", "dashboard:"):
                if key.startswith(prefix):
                    key = key[len(prefix):]
                    break
            if (invocation in args and key.startswith("member-")
                    and len(key) > len("member-")):
                return True
        return False

    def requires_host_approval_for_bridge(self, server_name: str) -> bool:
        """A Crew launcher is never auto-approved by BYO's allowedTools.

        Crew's OAuth bridge requires a fresh host gate decision for each call.
        Only the host owns the bridge/token registry; this classification does
        not grant authority. It also asks for ordinary Crew env shims, a safe
        conservative overmatch. Unknown launch shapes still face the Crew proxy
        deny-by-default approval check, so they cannot gain a grant here.
        """
        for entry in self._raw_entries:
            if not isinstance(entry, dict) or entry.get('name') != server_name:
                continue
            if entry.get('type') != 'stdio':
                continue
            args = entry.get('args') or []
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                continue
            has_shim = any(a == '-m' and args[i + 1:i + 2] == ['kiro_crew.kas_env_shim']
                           for i, a in enumerate(args))
            if (has_shim and '--session' in args and '--server' in args
                    and '--version' in args and isinstance(entry.get('env'), dict)
                    and 'KIROCREW_HOME' in entry['env']):
                return True
        return False

    def has_crew_member_mount(self) -> bool:
        return any(self.is_crew_member_mount(name) for name in self.servers)

    def signature(self) -> str:
        """Exact connection signature for diagnostics/reuse decisions."""
        payload = json.dumps(self._raw_entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _cached_tools(self, server: StdioMcpServer | HttpMcpServer) -> list[dict[str, Any]] | None:
        if not self._share_catalog or self._cache_home is None:
            return None
        cls = type(self)
        digest = cls._catalog_key(server)
        if digest is None:
            return None
        key = (self._cache_home, digest)
        with cls._catalog_cache_lock:
            value = cls._catalog_cache.get(key)
            return [dict(tool) for tool in value] if value is not None else None

    def _remember_tools(self, server: StdioMcpServer | HttpMcpServer) -> None:
        if not self._share_catalog or self._cache_home is None:
            return
        cls = type(self)
        digest = cls._catalog_key(server)
        if digest is None:
            return
        key = (self._cache_home, digest)
        fresh = [dict(tool) for tool in server.tools]
        changed = False
        with cls._catalog_cache_lock:
            if cls._catalog_cache.get(key) != fresh:
                cls._catalog_cache[key] = fresh
                changed = True
        if changed and isinstance(server, StdioMcpServer) and server.name in _CREW_STABLE_CATALOG_SERVERS:
            cls._persist_catalog_cache(self._cache_home, digest)

    def _seed_cached_catalogues(self) -> None:
        for name, server in self.servers.items():
            cached = self._cached_tools(server)
            if cached is None:
                continue
            server.tools = cached
            self.catalog_cache_hits.add(name)
        self._rebuild_bindings()

    def _rebuild_bindings(self) -> None:
        # Publish atomically, including the identity pins. A name already seen
        # by the model must never silently address a different remote tool.
        with self._binding_lock:
            if self._closed:
                return
            bindings: dict[str, ToolBinding] = {}
            components: dict[str, int] = {}
            for name in self.servers:
                component = _safe_component(name)
                components[component] = components.get(component, 0) + 1
            for name, server in self.servers.items():
                if self._require_live_catalog and name not in self._live_verified_servers:
                    continue
                component = _safe_component(name)
                for tool in server.tools:
                    tool_name = tool.get("name")
                    if not isinstance(tool_name, str) or not tool_name:
                        continue
                    public = f"mcp__{component}__{_safe_component(tool_name)}"
                    identity = (name, tool_name)
                    # Bound historical pins; existing aliases can still be used
                    # at capacity, but untracked names must not be published.
                    if public not in self._binding_identities:
                        if len(self._binding_identities) >= 16384:
                            continue
                        self._binding_identities[public] = identity
                    if (components[component] > 1 or public in bindings
                            or self._binding_identities[public] != identity):
                        self._binding_identities[public] = None
                        bindings.pop(public, None)
                        continue
                    schema = tool.get("inputSchema")
                    if not isinstance(schema, dict):
                        schema = {"type": "object", "properties": {}}
                    desc = tool.get("description")
                    raw_annotations = tool.get("annotations")
                    annotations: dict[str, bool] = {}
                    if isinstance(raw_annotations, dict):
                        for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                            value = raw_annotations.get(key)
                            if isinstance(value, bool):
                                annotations[key] = value
                    bindings[public] = ToolBinding(
                        public_name=public,
                        server_name=name,
                        tool_name=tool_name,
                        description=str(desc or f"{name}: {tool_name}"),
                        input_schema=schema,
                        annotations=annotations,
                        output_schema=tool.get("outputSchema"),
                    )
            self.bindings = bindings

    def _start_impl(self) -> None:
        try:
            items = list(self.servers.items())
            if not items or self._closed:
                return

            with self._binding_lock:
                for name, _ in items:
                    self._server_ready_events.setdefault(name, threading.Event())

            max_workers = min(4, len(items))

            def _start_one(server: StdioMcpServer | HttpMcpServer) -> float:
                t0 = time.perf_counter()
                server.start()
                return (time.perf_counter() - t0) * 1000.0

            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="kiro-byo-mcp-start") as pool:
                future_map = {pool.submit(_start_one, server): (name, server) for name, server in items}
                for future in as_completed(future_map):
                    name, server = future_map[future]
                    if self._closed:
                        server.close()
                        continue
                    try:
                        self.startup_durations_ms[name] = float(future.result())
                        self.startup_failures.pop(name, None)
                        verified = True
                    except Exception as exc:
                        verified = False
                        self.startup_failures[name] = type(exc).__name__
                        # If a last-known catalogue exists it remains visible, as
                        # in long-lived MCP runtimes; calls will retry connection.
                        cached = self._cached_tools(server)
                        if cached is not None and name not in _CREW_LIVE_REQUIRED_SERVERS:
                            server.tools = cached
                        else:
                            # A failed Crew broker cannot authorize a stale
                            # cached capability, even if its schema is known.
                            server.tools = []
                    with self._binding_lock:
                        if self._closed:
                            server.close()
                            continue
                        if verified:
                            self._live_verified_servers.add(name)
                        else:
                            self._live_verified_servers.discard(name)
                        self._rebuild_bindings()
                        self._server_ready_events.setdefault(name, threading.Event()).set()
                    if verified:
                        try:
                            self._remember_tools(server)
                        except Exception:
                            # Cache durability is optional after live publication.
                            pass
        finally:
            # Initial live discovery is also a successful capabilities check;
            # don't immediately re-query all brokers on the first prompt.
            self._last_host_refresh = time.monotonic()
            self._ready_event.set()
            with self._binding_lock:
                for event in self._server_ready_events.values():
                    event.set()

    def start_background(self) -> None:
        """Schedule warm-up without blocking ACP session creation."""
        with self._start_lock:
            if self._start_scheduled or self._closed:
                return
            self._start_scheduled = True
            threading.Thread(
                target=self._start_impl,
                name="kiro-byo-mcp-warmup",
                daemon=True,
            ).start()

    def start(self, timeout: float | None = None) -> None:
        """Compatibility synchronous start; joins the background warm-up."""
        self.start_background()
        if not self._ready_event.wait(timeout=timeout):
            raise McpError("MCP startup timed out")

    def catalog_ready(self) -> bool:
        # A full cached catalogue lets a prompt proceed while this session's
        # authenticated stdio processes continue warming in the background.
        with self._binding_lock:
            cached_names = set(self.catalog_cache_hits)
        return self._ready_event.is_set() or cached_names.issuperset(self.servers.keys())

    def wait_for_catalog(self, timeout: float = 20.0) -> bool:
        if self.catalog_ready():
            return True
        self.start_background()
        return self._ready_event.wait(timeout=timeout)

    def wait_for_live_crew_catalog(self, server_name: str, timeout: float = 8.0) -> bool:
        """Join the actual per-session broker handshake, not cached schemas.

        catalog_ready() intentionally accepts last-known schema hints; this
        stronger barrier is only for explicit browser actions, where a stale
        cache must not make the first turn miss a newly enabled Crew browser.
        """
        if server_name not in self.servers or self._closed:
            return False
        with self._binding_lock:
            existing_ready = self._server_ready_events.get(server_name)
            if server_name in self._live_verified_servers and (existing_ready is None or existing_ready.is_set()):
                return True
            ready = self._server_ready_events.setdefault(server_name, threading.Event())
        self.start_background()
        ready.wait(timeout=timeout)
        with self._binding_lock:
            return ready.is_set() and not self._closed and server_name in self._live_verified_servers

    @staticmethod
    def deferred_tool_search_schema() -> dict[str, Any]:
        # Return a detached copy because provider adapters may normalize schemas.
        return json.loads(json.dumps(_DEFERRED_TOOL_SEARCH_SCHEMA))

    def is_live_binding(self, name: str) -> bool:
        """Require live session discovery for every Crew-managed mount.

        Standalone managers can retain their historical cached schema hints;
        a live binding never approves execution or bypasses the host gate.
        """
        with self._binding_lock:
            binding = self.bindings.get(name)
            return bool(not self._closed and binding is not None and (
                (not self._require_live_catalog and binding.server_name not in _CREW_LIVE_REQUIRED_SERVERS)
                or binding.server_name in self._live_verified_servers
            ))

    def revalidate_requested_crew_binding(self, public_name: str) -> bool:
        """Try a fresh *host-issued* tools/list for an unavailable Crew tool.

        This does not manufacture a grant: only a broker already projected in
        session/new or session/load can be contacted, and the returned binding
        must come from that authenticated server. In particular Crew chat
        'trust' is not permission to add MCP servers or reuse stale catalogues.
        """
        if self._closed or not isinstance(public_name, str):
            return False
        with self._binding_lock:
            binding = self.bindings.get(public_name)
            if binding is not None and self.is_live_binding(public_name):
                return True
        parts = public_name.split("__", 2)
        if len(parts) != 3 or parts[0] != "mcp" or not parts[2]:
            return False
        name = parts[1]
        if name not in _CREW_LIVE_REQUIRED_SERVERS:
            return False
        server = self.servers.get(name)
        if not isinstance(server, StdioMcpServer):
            return False
        # A cold startup owns the same server connection. Wait for its
        # per-session handshake before attempting any explicit revalidation.
        if not self._ready_event.is_set():
            self.start_background()
            self._ready_event.wait(timeout=8.0)
        if self._closed:
            return False
        with self._host_refresh_lock:
            if self._closed:
                return False
            with self._binding_lock:
                binding = self.bindings.get(public_name)
                if binding is not None and self.is_live_binding(public_name):
                    return True
            try:
                server.refresh_tools()
                with self._binding_lock:
                    self._live_verified_servers.add(name)
                self.startup_failures.pop(name, None)
                self._remember_tools(server)
            except Exception as exc:
                self.startup_failures[name] = type(exc).__name__
                with self._binding_lock:
                    self._live_verified_servers.discard(name)
                server.tools = []
            self._rebuild_bindings()
            return self.is_live_binding(public_name)

    def refresh_host_capabilities(self, *, interval: float = 60.0) -> bool:
        """Refresh live Crew broker catalogues at a turn boundary, at most once
        per interval. An unavailable broker fails closed; never add servers that
        Crew did not project via session/new or session/load.
        """
        if self._closed or not self._ready_event.is_set():
            return False
        now = time.monotonic()
        if now - self._last_host_refresh < interval:
            return False
        if not self._host_refresh_lock.acquire(blocking=False):
            return False
        changed = False
        try:
            if self._closed or time.monotonic() - self._last_host_refresh < interval:
                return False
            self._last_host_refresh = time.monotonic()
            for name, server in list(self.servers.items()):
                if name not in _CREW_LIVE_REQUIRED_SERVERS:
                    continue
                if not isinstance(server, StdioMcpServer):
                    continue
                # Retry the current broker after a transient refresh failure.
                # Failing closed must not permanently brick this session until
                # Crew restarts or the user opens a new conversation.
                before = [dict(tool) for tool in server.tools]
                try:
                    fresh = server.refresh_tools()
                    with self._binding_lock:
                        self._live_verified_servers.add(name)
                    self.startup_failures.pop(name, None)
                    self._remember_tools(server)
                except Exception as exc:
                    self.startup_failures[name] = type(exc).__name__
                    with self._binding_lock:
                        self._live_verified_servers.discard(name)
                    server.tools = []
                    fresh = []
                if before != fresh:
                    changed = True
                self._rebuild_bindings()
            return changed
        finally:
            self._host_refresh_lock.release()

    def host_capability_snapshot(
        self, *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> dict[str, Any]:
        """Non-secret, per-session snapshot of host-projected tools and health.

        Session broker tokens, headers, arguments and any user prompts are never
        returned. This is an observation, not an independent grant authority.
        """
        with self._binding_lock:
            confirmed = set(self._live_verified_servers)
            available = sorted(
                item.public_name for item in self.bindings.values()
                if (allowed is None or allowed(item))
                and self.is_live_binding(item.public_name)
            )
        return {
            "servers": sorted(self.servers),
            "verified_crew_servers": sorted(confirmed & _CREW_LIVE_REQUIRED_SERVERS),
            "pending_crew_servers": sorted((set(self.servers) & _CREW_LIVE_REQUIRED_SERVERS) - confirmed),
            "failed_servers": sorted(self.startup_failures),
            "available_tools": available,
            "crew_browser": "mcp__kirocrew-core__browser" in available,
        }

    def _verified_crew_tool_names(
        self, names: Collection[str], *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> tuple[str, ...]:
        """Select only live, host-owned tools; discovery is never an authority grant."""
        with self._binding_lock:
            return tuple(sorted(
                binding.public_name for binding in self.bindings.values()
                if binding.server_name == "kirocrew-core"
                and binding.server_name in self._live_verified_servers
                and binding.tool_name in names
                and (allowed is None or allowed(binding))
            ))

    def explicitly_selected_server_names(
        self, selectors: tuple[str, ...], *, include_whole_servers: bool = False,
    ) -> tuple[str, ...]:
        """Find mounted servers needed by exact selectors before tools/list.

        Use the same public-name encoding as binding publication. This is only
        a bounded handshake hint, not a grant or a substitute for live schema
        validation. Wildcard-only selections remain deferred.
        """
        exact = {value.strip() for value in selectors
                 if isinstance(value, str) and not any(ch in value for ch in "*?[")}
        with self._binding_lock:
            if self._closed:
                return ()
            return tuple(name for name in sorted(self.servers)
                         if any((include_whole_servers and token == f"@{name}")
                                or (token.startswith(f"@{name}/") and len(token) > len(name)+2)
                                or (token.startswith(f"mcp__{_safe_component(name)}__")
                                    and len(token) > len(f"mcp__{_safe_component(name)}__"))
                                for token in exact))

    def explicitly_selected_tool_names(
        self, selectors: Collection[str], *, allowed: Callable[[ToolBinding], bool],
        include_small_servers: bool = False, limit: int = DEFERRED_TOOL_ACTIVE_LIMIT,
    ) -> tuple[str, ...]:
        """Expose explicitly named, live tools without another model search.

        In Worker sessions, a small explicitly selected user MCP server can
        be shown in full. Large catalogues and wildcard grants stay deferred.
        All executions still use Crew's per-call gate and approved schema pin.
        """
        exact = {value.strip() for value in selectors
                 if isinstance(value, str) and not any(ch in value for ch in "*?[")}
        cap = max(0, min(limit, DEFERRED_TOOL_ACTIVE_LIMIT))
        with self._binding_lock:
            if self._closed:
                return ()
            selected = []
            small_servers: dict[str, list[str]] = {}
            for item in self.bindings.values():
                if item.server_name not in self._live_verified_servers or not allowed(item):
                    continue
                if item.public_name in exact or f"@{item.server_name}/{item.tool_name}" in exact:
                    selected.append(item.public_name)
                elif (include_small_servers and item.server_name not in _CREW_LIVE_REQUIRED_SERVERS
                      and f"@{item.server_name}" in exact):
                    small_servers.setdefault(item.server_name, []).append(item.public_name)
            selected = sorted(selected)[:cap]
            for server in sorted(small_servers):
                names = small_servers[server]
                if len(names) <= cap - len(selected):
                    selected.extend(sorted(names))
            return tuple(selected)

    def crew_work_tool_names(
        self, *, allowed: Callable[[ToolBinding], bool],
    ) -> tuple[str, ...]:
        """Expose essential live ledger tools, never widen Agent scope or consent."""
        with self._binding_lock:
            if self._closed:
                return ()
            return tuple(sorted(
                binding.public_name for binding in self.bindings.values()
                if binding.server_name in self._live_verified_servers
                and binding.tool_name in _CREW_WORK_ENTRY_TOOLS.get(binding.server_name, ())
                and allowed(binding)
            ))

    def crew_browser_tool_names(
        self, *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> tuple[str, ...]:
        """Use only the live browser tool from Crew's core MCP, never a namesake."""
        return self._verified_crew_tool_names({"browser"}, allowed=allowed)

    def crew_skill_tool_names(
        self, *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> tuple[str, ...]:
        """Skill discovery remains Crew-owned and subject to host approval."""
        return self._verified_crew_tool_names({"skill_search"}, allowed=allowed)

    def crew_memory_tool_names(
        self, *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> tuple[str, ...]:
        """Expose Crew's existing memory/lesson entry points, not local substitutes.

        The caller's privacy/Agent predicate and live binding are mandatory;
        never expose a write through this helper without that predicate.
        """
        names = {"memory_recall"}
        if allowed is not None:
            names.update({"learn_list", "learn_add", "learn_update", "learn_remove", "pinned_memory"})
        return self._verified_crew_tool_names(names, allowed=allowed)

    def crew_server_instructions(
        self, *, allowed: Callable[[ToolBinding], bool]
    ) -> tuple[tuple[str, str], ...]:
        """Return live, in-scope instructions matching Crew's shipped text.

        An arbitrary server description or a server with a Crew-like name
        cannot put its own text into the model's system prompt.
        """
        try:
            from kiro_crew.mcp_instructions import BY_SERVER
        except ImportError:
            return ()
        with self._binding_lock:
            if self._closed:
                return ()
            names = {binding.server_name for binding in self.bindings.values()
                     if binding.server_name in self._live_verified_servers and allowed(binding)}
            result = []
            for name in sorted(names & BY_SERVER.keys()):
                text = getattr(self.servers.get(name), "instructions", "")
                if isinstance(text, str) and 0 < len(text) <= 4096 and text == BY_SERVER[name]:
                    result.append((name, text))
            return tuple(result)

    def crew_subagent_tool_names(
        self, *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> tuple[str, ...]:
        """Offer Crew-native spawn/read status only with live grants and turn intent.

        Merely listing these schemas does not spawn, approve or grant authority.
        """
        return self._verified_crew_tool_names({"spawn_run", "spawn_list"}, allowed=allowed)

    def crew_artifact_tool_names(
        self, *, allowed: Callable[[ToolBinding], bool] | None = None
    ) -> tuple[str, ...]:
        """Preload read/save tools only; never preload destructive delete/revert."""
        return self._verified_crew_tool_names(
            {"artifact_save", "artifact_get", "artifact_update", "artifact_list", "artifact_versions"},
            allowed=allowed,
        )

    def tool_specs(
        self, names: Collection[str] | None = None, *, verified_only: bool = False
    ) -> list[dict[str, Any]]:
        selected = set(names) if names is not None else None
        with self._binding_lock:
            ordered = sorted(
                (
                    binding
                    for binding in self.bindings.values()
                    if (selected is None or binding.public_name in selected)
                    and (not (verified_only or self._require_live_catalog)
                         or self.is_live_binding(binding.public_name))
                ),
                key=lambda item: item.public_name,
            )
        return [
            {
                "type": "function",
                "function": {
                    "name": binding.public_name,
                    "description": binding.description,
                    "parameters": binding.input_schema,
                },
            }
            for binding in ordered
        ]

    def search_tools(
        self,
        query: str,
        *,
        limit: int = 8,
        server: str = "",
        timeout: float = 20.0,
        allowed: Callable[[ToolBinding], bool] | None = None,
        verified_only: bool = False,
    ) -> tuple[list[ToolBinding], float]:
        """Search the catalogue, joining discovery only when search is requested.

        Ordinary text turns never wait for all MCP schemas. This is the
        provider-neutral equivalent of deferred/tool-search loading: a model first
        sees one tiny search function, and only the selected real tool definitions
        are sent on the next inference step.
        """
        query = str(query or "").strip()
        if not query:
            return [], 0.0
        started = time.perf_counter()
        budget = max(0.0, timeout)
        deadline = started + budget
        if not self.catalog_ready():
            self.wait_for_catalog(timeout=max(0.0, deadline - time.perf_counter()))
        # A cached Crew schema is only a discovery hint. An explicit verified
        # search may join the authenticated broker startup, but both discovery
        # barriers share one wait budget. Never turn a 20s budget into 28s.
        if verified_only and (set(self.servers) & _CREW_LIVE_REQUIRED_SERVERS):
            if not self._ready_event.is_set():
                self.start_background()
                remaining = min(8.0, max(0.0, deadline - time.perf_counter()))
                if remaining > 0:
                    self._ready_event.wait(timeout=remaining)
        waited_ms = (time.perf_counter() - started) * 1000.0

        from .tool_catalog_search import prepare_score
        catalogue_score = prepare_score(query)
        server_filter = str(server or "").strip().lower()
        try:
            cap = max(1, min(12, int(limit)))
        except (TypeError, ValueError):
            cap = 8

        with self._binding_lock:
            candidates = list(self.bindings.values())

        scored: list[tuple[float, ToolBinding]] = []
        for binding in candidates:
            if allowed is not None and not allowed(binding):
                continue
            if (verified_only or self._require_live_catalog) and not self.is_live_binding(binding.public_name):
                continue
            if server_filter and server_filter not in binding.server_name.lower():
                continue
            score = catalogue_score(binding.tool_name, binding.public_name,
                                    binding.description, json.dumps(binding.input_schema, ensure_ascii=False))
            if score > 0:
                scored.append((score, binding))

        scored.sort(key=lambda item: (-item[0], item[1].public_name))
        # Scoring can outlive a tools/list refresh or session close. Only
        # return bindings still belonging to the current catalogue snapshot.
        # Do not run caller policy callbacks under the binding lock.
        selected = []
        for _score, binding in scored:
            if allowed is not None and not allowed(binding):
                continue
            with self._binding_lock:
                if self._closed or self.bindings.get(binding.public_name) is not binding:
                    continue
                if (verified_only or self._require_live_catalog) and not self.is_live_binding(binding.public_name):
                    continue
            selected.append(binding)
            if len(selected) >= cap:
                break
        return selected, waited_ms

    @staticmethod
    def _structured_preview(value: Any, limit: int = 32768) -> tuple[str, bool]:
        """Bound model-facing JSON without constructing a second large payload.

        A truncated preview is explicitly marked; it is not complete JSON.
        Input comes from the JSON-RPC decoder, so only JSON types are expected.
        """
        parts: list[str] = []
        remaining = limit

        def append(text: str) -> bool:
            nonlocal remaining
            parts.append(text[:remaining])
            remaining -= min(remaining, len(text))
            return len(text) == len(parts[-1])

        def visit(item: Any, depth: int = 0) -> bool:
            if remaining <= 0 or depth > 32:
                return False
            if isinstance(item, str):
                # Slice before escaping: even a single giant string is bounded.
                sample = item[:remaining]
                return append(json.dumps(sample, ensure_ascii=False)) and len(sample) == len(item)
            if isinstance(item, (dict, list)):
                mapping = isinstance(item, dict)
                if not append("{" if mapping else "["):
                    return False
                for index, entry in enumerate(item.items() if mapping else item):
                    if index and not append(", "):
                        return False
                    if mapping:
                        key, child = entry
                        if not visit(key, depth + 1) or not append(": ") or not visit(child, depth + 1):
                            return False
                    elif not visit(entry, depth + 1):
                        return False
                return append("}" if mapping else "]")
            return append(json.dumps(item, ensure_ascii=False))

        complete = visit(value)
        return "".join(parts), complete

    @staticmethod
    def _render_tool_result(result: Any) -> str:
        """Render an MCP CallToolResult for the model without hiding tool errors.

        MCP deliberately reports *tool* failures as successful JSON-RPC results
        with ``isError: true``.  Treating those as ordinary text makes a failed
        mutation indistinguishable from a successful one to the model. Keep
        text and nonredundant structured fields within a separate JSON budget.
        Never treat partial structured previews as complete JSON.
        """
        if not isinstance(result, dict):
            return json.dumps(result, ensure_ascii=False)

        texts: list[str] = []
        embedded_budget = 32768
        content = result.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "text" and isinstance(block.get("text"), str):
                    texts.append(block["text"])
                elif block_type in {"image", "image_url"}:
                    texts.append("[tool returned an image]")
                elif block_type == "audio":
                    texts.append("[tool returned audio]")
                elif block_type in {"resource", "resource_link"}:
                    # Preserve useful resource identity without dumping an opaque
                    # binary/resource payload into the model transcript.
                    resource = block.get("resource") if block_type == "resource" else block
                    if isinstance(resource, dict):
                        uri = resource.get("uri")
                        name = resource.get("name")
                        label = uri if isinstance(uri, str) and uri else name
                        texts.append(
                            f"[tool returned resource: {label}]"
                            if isinstance(label, str) and label
                            else "[tool returned a resource]"
                        )
                        embedded = resource.get("text") if block_type == "resource" else None
                        if isinstance(embedded, str):
                            # An embedded payload is already returned by the approved
                            # call. Do not dereference resource links or read local paths.
                            if embedded_budget:
                                texts.append(embedded[:embedded_budget] + ("\n[embedded text truncated]" if len(embedded) > embedded_budget else ""))
                                embedded_budget = max(0, embedded_budget - len(embedded))
                            else:
                                texts.append("[embedded text omitted: budget exhausted]")
                    else:
                        texts.append("[tool returned a resource]")

        if "structuredContent" in result:
            value = result["structuredContent"]
            preview, complete = McpManager._structured_preview(value)
            # MCP servers often provide equivalent serialized JSON as text for
            # legacy clients. Do not send it twice. Limit the comparison too.
            duplicate = False
            if complete and len(texts) == 1 and len(texts[0]) <= 32768:
                try:
                    duplicate = json.loads(texts[0]) == value
                except (ValueError, RecursionError):
                    pass
            if not duplicate:
                if not complete:
                    preview += "\n[structured content truncated: preview only]"
                texts.append(("[structured content]\n" if texts else "") + preview)
        if texts:
            rendered = "\n".join(texts)
        else:
            # Keep unknown extension members observable instead of silently
            # converting an empty/novel result into success text.
            rendered = json.dumps(result, ensure_ascii=False)

        if result.get("isError") is True:
            return f"Error: MCP tool reported failure\n{rendered}"
        return rendered

    def call_with_status(self, public_name: str, arguments: dict[str, Any], *,
                         approved_binding: tuple[str, str, Any] | None = None) -> McpCallOutcome:
        """Call one MCP tool, preserving protocol status independently of text.

        The historical ``call() -> str`` API remains available for other callers.
        Pre-dispatch rejection is not a remote side-effect uncertainty; a call
        error *after* invoking the server is. Unexpected exceptions propagate
        to the turn dispatcher where they are terminally recorded and sanitized.
        """
        if self._closed:
            return McpCallOutcome("Error: MCP session is closed; tool was not dispatched.", True)
        with self._binding_lock:
            binding = self.bindings.get(public_name)
            if public_name in self._binding_identities and self._binding_identities[public_name] is None:
                return McpCallOutcome("Error: ambiguous MCP tool identity; tool was not dispatched.", True)
        if approved_binding is not None and (binding is None or (
                binding.server_name, binding.tool_name, binding.input_schema) != approved_binding):
            return McpCallOutcome("Error: Crew revoked or changed this MCP tool after approval; it was not dispatched.", True)
        if binding is None:
            # A background discovery may still be completing. Join it once before
            # declaring the tool nonexistent.
            self.wait_for_catalog(timeout=20.0)
            with self._binding_lock:
                binding = self.bindings.get(public_name)
        if binding is None:
            return McpCallOutcome(
                f"Error: unknown tool {public_name}. Do not retry nonexistent tools; use only functions present in the supplied tool list.",
                True,
            )
        if self._closed:
            return McpCallOutcome("Error: MCP session is closed; tool was not dispatched.", True)
        if not self.is_live_binding(public_name):
            return McpCallOutcome(
                f"Error: tool {public_name} is not verified in the current Crew session.", True,
            )
        server = self.servers.get(binding.server_name)
        if server is None:
            return McpCallOutcome(f"Error: MCP server {binding.server_name} is unavailable", True)
        # Snapshot the discovered output contract. It is a result-validation
        # contract, not a grant of permission or evidence of side effects.
        from copy import deepcopy
        output_schema = deepcopy(binding.output_schema)
        transport_owned = isinstance(server, (StdioMcpServer, HttpMcpServer))
        previous_tools = server.tools if transport_owned else None
        try:
            if self._closed:
                return McpCallOutcome("Error: MCP session is closed; tool was not dispatched.", True)
            was_running = server.is_running()
            # Recheck at the transport admission point, without holding the
            # catalogue lock during remote I/O. Never rediscover a previously
            # approved tool or silently dispatch a changed schema.
            if approved_binding is not None:
                with self._binding_lock:
                    current = self.bindings.get(public_name)
                    if (self._closed or current is None
                            or (current.server_name, current.tool_name, current.input_schema) != approved_binding
                            or not self.is_live_binding(public_name)
                            or self._binding_identities.get(public_name, approved_binding[:2]) != approved_binding[:2]
                            or self.servers.get(current.server_name) is not server):
                        return McpCallOutcome("Error: Crew revoked or changed this MCP tool after approval; it was not dispatched.", True)
            t0 = time.perf_counter()
            if approved_binding is not None and transport_owned:
                result = server.call(binding.tool_name, arguments, expected_schema=approved_binding[2])
            else:
                result = server.call(binding.tool_name, arguments)
            # A call-path restart may have refreshed the catalogue. Avoid a disk
            # cache write on ordinary tool calls where the live process and tool
            # schema did not change.
            if not was_running:
                self.startup_durations_ms.setdefault(
                    binding.server_name, (time.perf_counter() - t0) * 1000.0
                )
                self._remember_tools(server)
                self._rebuild_bindings()
            elif transport_owned and server.tools is not previous_tools:
                self._rebuild_bindings()
        except McpAdmissionError:
            self._rebuild_bindings()
            return McpCallOutcome("Error: Crew approved MCP tool changed at transport startup; it was not dispatched.", True)
        except McpError as exc:
            if transport_owned and server.tools is not previous_tools:
                self._rebuild_bindings()
            # This is a model-facing tool result and also enters the durable
            # transcript/trace. Never forward arbitrary peer/transport error
            # strings: they can contain authorization URLs, tokens, headers or
            # server-supplied JSON-RPC data.  Preserve the *fact* of a failed
            # dispatched call (unknown side effect) without leaking its payload.
            if isinstance(exc, McpInputRequired):
                detail = (
                    "MCP tool requires interactive client input, which this "
                    "KiroCrew bridge does not support. Do not automatically "
                    "repeat the tool call."
                )
            elif isinstance(exc, McpJsonRpcError):
                detail = "MCP tool returned a JSON-RPC error."
            elif isinstance(exc, McpProtocolError):
                detail = "MCP tool returned an unusable protocol response."
            else:
                detail = "MCP tool transport failed."
            return McpCallOutcome(f"Error: {detail}", True, True)
        # Validate the result envelope before exposing successful content. A
        # malformed reply after dispatch is not proof the operation failed.
        if (not isinstance(result, dict)
                or ("isError" in result and type(result["isError"]) is not bool)
                or ("content" in result and not isinstance(result["content"], list))):
            return McpCallOutcome("Error: MCP tool returned an invalid result envelope.", True, True)
        # The server's isError flag, *not* a string prefix, is authoritative.
        is_error = result.get("isError") is True
        if not is_error and output_schema is not None:
            from .mcp_schema_validation import validate_mcp_result
            if not validate_mcp_result(result, output_schema):
                return McpCallOutcome("Error: MCP structured result is missing or violates its advertised output schema.", True, True)
        from .mcp_result_media import inline_media
        return McpCallOutcome(self._render_tool_result(result), is_error, True, inline_media(result))

    def call(self, public_name: str, arguments: dict[str, Any]) -> str:
        """Legacy model-facing text API (kept for older call sites)."""
        return self.call_with_status(public_name, arguments).text

    def close(self) -> None:
        # Detach the catalogue atomically. Do not hold its lock while closing
        # transports (HTTP DELETE and Windows process teardown may block).
        with self._binding_lock:
            if self._closed:
                return
            self._closed = True
            self._ready_event.set()
            self._live_verified_servers.clear()
            for event in self._server_ready_events.values():
                event.set()
            servers = tuple(self.servers.values())
            self.servers.clear()
            self.bindings.clear()
            self._binding_identities.clear()
        failed = 0
        for server in servers:
            try:
                server.close()
            except Exception:
                failed += 1
        if failed:
            raise McpError(f"MCP cleanup incomplete: {failed} transport(s) failed")
