"""Dashboard URL / host / origin-set helpers — stdlib-only leaf module.

Split out of :mod:`kiro_crew.dashboard.origin` so callers that only need URL
and host arithmetic can import them WITHOUT pulling ``aiohttp``. The helpers
here take plain strings and ints; everything that inspects a live
``web.Request`` (CSRF, Host barrier, direct-local and HTTPS detection) stays in
``origin``, which re-exports every name below so existing import paths keep
working.

Why it matters: ``kirocrew`` CLI invocations and every MCP stdio subprocess
import ``parse_dashboard_url`` on the way to resolving the dashboard port.
Reaching it through ``origin`` cost ~605ms and 1124 modules — the ``aiohttp``
stack plus (before ``dashboard/__init__`` went lazy) the entire handler tree —
for two lines of URL parsing. Keep this module stdlib-only.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import socket
import string
import sys
import threading
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse, urlsplit

logger = logging.getLogger(__name__)

# Marker phrase in the dashboard's "static files not found" fallback page. It lives in
# this stdlib-only leaf so the CLI's stale-dashboard probe can read it without importing
# the handler tree; ``handlers.core`` builds the page from it and re-exports the name.
DASHBOARD_HTML_NOT_FOUND_MARKER = "Dashboard HTML not found"

_DEFAULT_PORT = 5476

#: The Session Manager document that forwards a port. Here because a start names it in the
#: lines it prints before the rest of the gateway is loaded; ``cloud.ssm`` runs it.
SSM_PORT_FORWARD_DOC = "AWS-StartPortForwardingSession"

_BIND_LOCAL = "127.0.0.1"
_BIND_ALL = "0.0.0.0"

# Loopback host NAMES that all resolve to the same machine but are *distinct
# browser origins* (origin = scheme://host:port). The dashboard SPA stores user
# settings (theme, zoom, layout, ...) in per-origin localStorage, so a user who
# reaches the dashboard on more than one of these names gets a separate, empty
# settings bucket each time — settings appear to "reset". We canonicalize
# navigations among this set onto a single host (see should_canonicalize_host).
#
# The literal addresses are here because this gateway holds BOTH loopback
# families on its port (see _start_secondary_loopback_site): every name and
# literal in this set therefore reaches the same listener, so converging them is
# a spelling change and nothing more. The credential question is handled where it
# actually arises -- a request CARRYING one is never redirected at all, whatever
# it names, because a 302 preserves the query (see should_canonicalize_host). That
# gate does not depend on which families are bound, which matters because the
# second bind is best-effort and degrades.
_CANONICALIZABLE_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "kirocrew.localhost"})


# ---------------------------------------------------------------------------
# Hostname / IP helpers
# ---------------------------------------------------------------------------


def machine_hostname() -> str | None:
    """Return the machine hostname, or ``None`` on failure."""
    try:
        return socket.gethostname()
    except Exception:
        return None


def ssh_server_address() -> str | None:
    """Return the address the SSH client connected to, or ``None``.

    ``SSH_CONNECTION`` is ``client_ip client_port server_ip server_port``. The
    third field is the address the client reached this box on, which is the host
    a laptop can actually resolve -- unlike ``gethostname()``, which on a cloud
    VM is a private ``ip-<addr>`` name the laptop cannot resolve.

    Returns the value only when it parses as a *globally routable* IP address. A
    box behind NAT (an EC2 instance reached on its public IP) sees the server
    field as its own PRIVATE address, which a laptop outside the VPC can no more
    reach than the private hostname; falling back to the placeholder is the
    honest answer there. A malformed or non-global value yields ``None``.
    """
    conn = os.environ.get("SSH_CONNECTION", "")
    parts = conn.split()
    if len(parts) < 3:
        return None
    server = parts[2]
    try:
        if not ipaddress.ip_address(server).is_global:
            return None
    except ValueError:
        return None
    return server


#: Bound on the ancestry walk. A shell is a handful of hops below the SSM worker
#: even after a sudo/su switch; the cap stops a cycle or a long chain from
#: stalling boot.
SSM_ANCESTRY_MAX_DEPTH = 20

#: The kernel caps a process ``comm`` at ``TASK_COMM_LEN`` (16 bytes including
#: the NUL), so ``/proc/<pid>/comm`` reports at most 15 characters. The SSM
#: worker's name is ``ssm-session-worker`` (18), which the kernel shows as its
#: 15-char prefix; matching the full name would never fire on a real host.
_SSM_WORKER_COMM = "ssm-session-worker"[:15]


def is_ssm_session() -> bool:
    """Return ``True`` when this process descends from an SSM Session Manager shell.

    SSM sets no environment variable the shell can read, and no env hint
    survives ``sudo -iu <user>``. The reliable signal is process ancestry: an
    interactive Session Manager shell runs under ``ssm-session-worker``. Walking
    the ancestor chain (not just the direct parent) keeps the signal after a
    ``sudo``/``su`` user switch, which reparents the shell but leaves the worker
    higher in the chain.

    Linux and Windows. An unreadable process table means "not detected", never
    an exception on the boot path.
    """
    from kiro_crew.platform_compat import (
        IS_WINDOWS,
        _windows_process_parent_map,
        linux_process_name,
        parent_pid,
        process_image_name,
    )

    try:
        pid: int | None = os.getpid()
        parents = _windows_process_parent_map() if IS_WINDOWS else {}
        for _ in range(SSM_ANCESTRY_MAX_DEPTH):
            if pid is None or pid <= 1:
                break
            if IS_WINDOWS:
                if process_image_name(pid).lower() == "ssm-session-worker.exe":
                    return True
                pid = parents.get(pid)
                continue
            comm = linux_process_name(pid)
            if comm is not None and comm == _SSM_WORKER_COMM:
                return True
            pid = parent_pid(pid)
    except Exception:
        return False
    return False


def is_ssh_session() -> bool:
    """Return ``True`` when this shell was reached over SSH."""
    return bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT"))


def is_remote_session() -> bool:
    """Return ``True`` for an SSH or a Session Manager shell, whose user's browser is elsewhere.

    The SSH variables alone are not enough: a Session Manager shell sets neither.
    """
    return is_ssh_session() or is_ssm_session()


#: Ceiling on the startup hostname lookup. The hint it feeds is cosmetic; the
#: gateway's event loop is not.
HOSTNAME_RESOLVE_TIMEOUT_SECS = 2.0


def _resolve_hostname_bounded(host: str, timeout: float | None = None) -> str | None:
    """Resolve *host* with a bounded wait.

    ``gethostbyname`` has no timeout, and an unresolved mDNS hostname can stall
    for 15+ seconds. Gateway startup reaches this helper through
    ``format_dashboard_urls`` inside ``asyncio.to_thread``, while synchronous
    CLI setup calls it directly. The bound keeps both startup paths responsive.

    The lookup runs on a daemon thread and is abandoned, not cancelled, on
    timeout: the resolver call cannot be interrupted, and a leaked daemon thread
    that ends a few seconds later costs nothing, while a leaked block on the
    loop costs the gateway.
    """
    if timeout is None:
        timeout = HOSTNAME_RESOLVE_TIMEOUT_SECS
    result: list[str] = []

    def _lookup() -> None:
        try:
            result.append(socket.gethostbyname(host))
        except Exception:
            # No address: the empty result reads as unresolved.
            pass

    worker = threading.Thread(target=_lookup, name="kc-hostname-resolve", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        # Thread exhaustion. This function's whole contract is a BEST-EFFORT
        # answer -- its one caller uses it only to decide whether to print an
        # extra `ssh -N` hint line -- so an unstarted resolver means "unresolved",
        # not an exception thrown through the code that prints the dashboard's
        # URLs. Losing a hint line beats losing the banner.
        return None
    worker.join(timeout)
    return result[0] if result else None


def is_loopback(host: str) -> bool:
    """Return ``True`` if *host* is a loopback address (127.0.0.1, ::1, etc.)."""
    if host in ("localhost", "127.0.0.1", "::1", "kirocrew.localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def dashboard_socket_name(port: int) -> str:
    """File name of the dashboard internal-API unix socket for *port*.

    Split out of :func:`dashboard_socket_path` for the one caller that needs the
    name WITHOUT this process's data home: ``pod api`` talks to a pod gateway
    whose ``KIROCREW_HOME`` is the pod's isolated home, so it must join this name
    onto that home rather than the host's. Composing it from
    ``dashboard_socket_path(port).name`` would work today and read like a
    simplification waiting to happen -- the directory is the part that is wrong,
    and a reader who "cleaned up" the ``.name`` would silently point the pod at
    the host's socket.
    """
    return f"dashboard-{int(port)}.sock"


def dashboard_socket_path(port: int) -> Path:
    """Path of the dashboard internal-API unix socket for *port*.

    Both the server (``dashboard/server`` binds a ``web.UnixSite`` here) and
    the client (``mcp_core`` prefers this transport when the file exists) must
    agree on the path, so it is computed in exactly one place. The name is
    port-suffixed because the data home can be shared by multiple gateway
    instances on different ports (the instances feature): each instance binds
    its own socket, and a client resolving its port from ``dashboard.url``
    reaches the same logical endpoint it would have reached over TCP.

    The ``config`` import is deliberately lazy: this module is a stdlib-only
    leaf on the hot CLI / MCP-stdio import path (see the module docstring),
    and only callers that actually use the unix transport should pay for
    config resolution.
    """
    from kiro_crew.config.loader import config_dir

    return config_dir() / dashboard_socket_name(port)


# ---------------------------------------------------------------------------
# Dashboard URL parsing
# ---------------------------------------------------------------------------


def parse_dashboard_url(url: str) -> tuple[str, int]:
    """Parse ``dashboard.url`` into ``(hostname, port)``.

    Returns ``("", _DEFAULT_PORT)`` when *url* is empty.
    ``KIROCREW_PORT`` env var always overrides the port (dev mode).
    """
    if not url:
        host, port = "", _DEFAULT_PORT
    else:
        url = _ensure_scheme(url)
        # urlparse raises ValueError on a malformed IPv6 literal
        # ("http://[::1"), and .port raises ValueError on a non-integer port
        # ("http://host:notaport"). dashboard.url is a user-editable config
        # field parsed unguarded during gateway startup (SlackGateway.
        # _init_dashboard, cli_server, cli_doctor, mcp_core), so one typo aborted
        # the whole boot. Degrade to defaults instead — mirrors dashboard_origin().
        try:
            parsed = urlparse(url)
            host = parsed.hostname or ""
            port = parsed.port or _DEFAULT_PORT
        except ValueError:
            logger.warning("Ignoring malformed dashboard_url: %s", url)
            host, port = "", _DEFAULT_PORT
    env_port = os.environ.get("KIROCREW_PORT")
    if env_port:
        try:
            port = int(env_port)
        except ValueError:
            logger.warning(
                "KIROCREW_PORT=%r is not a valid integer; using port %d from config",
                env_port,
                port,
            )
    return host, port


def _ensure_scheme(url: str) -> str:
    """Prepend ``http://`` if *url* has no scheme."""
    return url if "://" in url else f"http://{url}"


def dashboard_origin(url: str) -> str:
    """Return the browser-facing origin for *url*, or ``""`` if invalid.

    Reuses the same scheme-defaulting logic as :func:`parse_dashboard_url`
    so that bare hostnames (``myhost:8080``) are normalised to ``http://``.
    Default ports (80 for http, 443 for https) are stripped to match
    browser ``Origin`` header behaviour.
    """
    if not url:
        return ""
    url = _ensure_scheme(url)
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme
        host = parsed.hostname or ""
        port = parsed.port
    except ValueError:
        logger.warning("Ignoring malformed dashboard_url: %s", url)
        return ""
    if not host:
        return ""
    if scheme not in ("http", "https"):
        logger.warning("Ignoring non-HTTP dashboard_url scheme: %s", scheme)
        return ""
    # urlparse strips [] from IPv6 — re-wrap to match browser Origin header
    if ":" in host:
        host = f"[{host}]"
    default_port = {"http": 80, "https": 443}.get(scheme)
    if port == default_port:
        port = None
    return f"{scheme}://{host}:{port}" if port else f"{scheme}://{host}"


#: What one segment of a sub-path may hold: RFC 3986's unreserved characters, so a
#: prefix can never end a cookie's ``Path`` attribute early or name another path.
_PATH_SEGMENT_CHARS = frozenset(string.ascii_letters + string.digits + "-._~")


def dashboard_path_prefix(url: str) -> str:
    """Return the sub-path *url* serves the dashboard under (``/kirocrew``), or ``""``.

    Behind a proxy that publishes the dashboard at ``https://host/kirocrew`` and strips
    ``/kirocrew`` before forwarding, ``dashboard.url`` is that public URL, sub-path
    included. ``""`` (the root) for an invalid URL, no path or ``/``, and for a path with
    an empty, ``.``/``..`` or other-character segment.
    """
    if not dashboard_origin(url):
        return ""
    path = urlsplit(_ensure_scheme(url)).path.rstrip("/")
    for segment in path.split(sep="/")[1:]:  # URL text, not a filesystem path
        if segment in ("", ".", "..") or not set(segment) <= _PATH_SEGMENT_CHARS:
            return ""
    return path


def dashboard_link_origin(dashboard_url: str, tunnel_url: str = "") -> str:
    """Browser-facing origin for a Slack->dashboard link, or ``""``.

    The one place that decides tunnel-vs-dashboard for an outbound dashboard
    link: the live *tunnel_url* when the caller opted into ``slack.use_tunnel_url``
    and a tunnel is connected, otherwise the configured dashboard origin. Shared
    by :func:`kiro_crew.dashboard.chat_backfill.session_deep_link` and
    :func:`kiro_crew.slack.allowlist.send_dashboard_link` so the two cannot drift
    on which origin a Slack->dashboard link points at.

    *tunnel_url* is used as-is (only a trailing slash trimmed) rather than
    re-parsed, because it is process-internal state set by the tunnel manager.
    Returns ``""`` when neither yields a usable origin (``dashboard_origin``
    already yields ``""`` for an empty, malformed, or non-HTTP URL); a caller
    then omits the link or falls back to a host:port form of its own.
    """
    if tunnel_url:
        return tunnel_url.rstrip("/")
    return dashboard_origin(dashboard_url or "")


def configured_link_origin() -> str:
    """The origin a link read outside the dashboard opens from, or ``""``. Blocking.

    :func:`dashboard_link_origin` over the loaded config: the tunnel when
    ``slack.use_tunnel_url`` opts in and one is connected, else the configured
    dashboard origin. Never raises: an unreadable config is no origin, and a caller
    then omits the link. No click token rides on it.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = KiroCrewConfig.load()
        return dashboard_link_origin(
            cfg.dashboard.url, tunnel_origin_if_opted_in(cfg.slack.use_tunnel_url)
        )
    except Exception:  # noqa: BLE001 - no origin: the caller links nothing
        logger.debug("dashboard link origin unavailable", exc_info=True)
        return ""


def tunnel_origin_if_opted_in(use_tunnel_url: bool) -> str:
    """The live tunnel URL when *use_tunnel_url* is set, otherwise ``""``.

    Folds the ``slack.use_tunnel_url ? get_tunnel_url() : ""`` decision that each
    Slack->dashboard link call site otherwise copy-pastes (``chat_mirror``,
    ``chat_slack``, ``send_message``'s ``_resolve_session_link_url``), so the
    "should this link point off-host?" choice lives in ONE place beside
    :func:`dashboard_link_origin` instead of being re-spelled -- and re-risked --
    at every site. The result feeds straight into ``dashboard_link_origin`` /
    ``session_deep_link`` as their *tunnel_url* argument (``""`` there means "use
    the configured dashboard origin"), so an opted-out caller, or an opted-in one
    with no tunnel connected, both correctly fall back to the dashboard origin.

    ``get_tunnel_url`` is imported lazily so this module (loaded at gateway boot)
    does not pull in the tunnel manager, matching the deferred-import style the
    call sites already use.
    """
    if not slack_tunnel_opt_in(use_tunnel_url):
        return ""
    from kiro_crew.tunnel import get_tunnel_url

    return get_tunnel_url()


def slack_tunnel_opt_in(use_tunnel_url: bool) -> bool:
    """``slack.use_tunnel_url`` as read; an LTS build reads it as off.

    The opt-in is a local switch that can point links at, and provision, a public
    tunnel, so it shares the ``tunnel`` lock (RFC D3, ``kiro_crew.edition_locks``).
    """
    from kiro_crew.edition_locks import local_enable_locked

    return use_tunnel_url and not local_enable_locked("tunnel")


# ---------------------------------------------------------------------------
# Remote-proxy detection (OSS: no managed proxy)
# ---------------------------------------------------------------------------


def devspaces_proxy_url(port: int) -> str | None:
    """Return the managed-proxy base URL, or ``None`` (always ``None`` in OSS).

    Symbol preserved for callers (``is_local_only``, ``format_dashboard_urls``,
    ``build_allowed_origins``); there is no managed reverse-proxy in the public
    build, so this always returns ``None``.  Users behind their own proxy add
    its origin via ``dashboard.url`` or ``KIROCREW_CORS_ORIGINS``.
    """
    return None


# ---------------------------------------------------------------------------
# Local-only mode resolution
# ---------------------------------------------------------------------------


def is_local_only(dashboard_host: str, slack_connected: bool) -> bool:
    """Determine whether the dashboard should bind to loopback only.

    Always returns ``True`` (bind ``127.0.0.1``) in the public build.
    To expose the dashboard beyond loopback, run your own reverse proxy
    (e.g. Caddy/nginx with TLS) and add its origin via ``dashboard.url``
    or ``KIROCREW_CORS_ORIGINS``.
    """
    # A managed proxy could require a 0.0.0.0 binding; there is none in OSS
    # (devspaces_proxy_url always returns None), so we always bind loopback.
    # Safety: slack_connected=True guarantees start_dashboard() mounts
    # token_auth_middleware before any non-loopback binding is used.
    if devspaces_proxy_url(0) is not None and slack_connected:
        logger.info("Managed proxy detected: binding 0.0.0.0 (token auth via Slack)")
        return False
    return True


#: Explicit bind-address override for container/orchestrated deployments.
#: See :func:`bind_address_for`.
_ENV_BIND = "KIROCREW_BIND"


def bind_address_for(local_only: bool) -> str:
    """Return the TCP bind address string for aiohttp.

    ``KIROCREW_BIND`` (env) overrides the bind ADDRESS only — nothing else.
    It exists for containers: inside Docker, published ports (``-p``) map to
    the container's bridge interface, so a loopback-bound gateway is
    unreachable from the host even though the operator explicitly asked for
    the port to be exposed. The official image sets ``KIROCREW_BIND=0.0.0.0``;
    binding all interfaces *inside the container's network namespace* exposes
    nothing on the host beyond what ``-p`` explicitly publishes.

    Deliberately narrow:

    * ``local_only`` semantics are UNCHANGED — dashboard URLs, the CSRF
      origin allowlist, host canonicalization, and the strict internal-path
      rules keep their loopback behavior (correct for the common
      ``-p 5476:5476`` + ``http://localhost:5476`` mapping). Only the TCP
      bind widens.
    * Safe by construction: ``token_auth_middleware`` is mounted
      unconditionally in BOTH server paths (``start_dashboard`` and
      ``start_api_server``, which both resolve their bind through this
      function), so a wider bind never exposes an unauthenticated surface
      beyond the three ``PROBE_PATHS`` liveness probes (token-exempt by
      design, secret-free payloads). CSRF ``check_origin`` and the
      DNS-rebinding ``check_host`` barrier apply to every request except
      those same probe paths (orchestrators address pods by IP — see
      ``PROBE_PATHS``), and the ``is_direct_local_request`` gates (secret
      reveal, channel config writes) treat bridge peers as remote —
      fail-closed.
    * The value must parse as an IP address (``0.0.0.0``, ``::``, or a
      specific interface address). Anything else is ignored with a warning
      and the normal local-only resolution applies — a typo can only ever
      *narrow* exposure back to loopback, never widen it.
    """
    override = os.environ.get(_ENV_BIND, "").strip()
    if override:
        try:
            ipaddress.ip_address(override)
        except ValueError:
            logger.warning(
                "Ignoring %s=%r: not a valid IP address; binding loopback",
                _ENV_BIND,
                override,
            )
        else:
            logger.info(
                "%s=%s: binding this address instead of loopback. Every client "
                "must still present a valid dashboard token (token auth is "
                "always mounted); config writes remain restricted to direct "
                "local sessions.",
                _ENV_BIND,
                override,
            )
            return _governed_bind(override)
    return _governed_bind(_BIND_LOCAL if local_only else _BIND_ALL)


def _governed_bind(address: str) -> str:
    """*address*, or loopback when the ``bind_address`` policy refuses it.

    ``127.0.0.1`` is the floor and is never asked. Any other address is asked as its
    canonical IP text (``edition_locks.policy_permits``): in an LTS build only
    a policy that names it can widen the bind (RFC D3), and an ``oss`` build with no
    policy naming the key binds as before. Fail-closed: an error binds loopback.
    """
    if bind_permitted(address, audit_tool="gateway_bind"):
        return address
    logger.warning(
        "bind address %s is not permitted by governance (bind_address); binding %s",
        address,
        _BIND_LOCAL,
    )
    return _BIND_LOCAL


def bind_permitted(address: str, *, audit_tool: str = "") -> bool:
    """Whether the ``bind_address`` policy permits *address*; ``127.0.0.1`` is never asked."""
    if address == _BIND_LOCAL:
        return True
    from kiro_crew.edition_locks import policy_permits

    try:
        item = str(ipaddress.ip_address(address))
    except ValueError:
        item = address
    return policy_permits("bind_address", item, audit_tool=audit_tool)


# ---------------------------------------------------------------------------
# Dashboard host / URL helpers
# ---------------------------------------------------------------------------


def resolve_dashboard_host(local_only: bool, configured_host: str = "") -> str:
    """Return the hostname users should use to reach the dashboard.

    A login link, which carries a credential, passes the result through
    :func:`login_link_host`: ``localhost`` unless the gateway could not hold
    the other loopback family, then the literal it holds.
    """
    if configured_host:
        return configured_host
    if local_only:
        # Canonical loopback host is plain ``localhost``. It resolves in every
        # browser and through SSH port-forwards, so a dev who tunnels into a
        # Linux devdesk and opens the dashboard in Safari can always reach it.
        # ``kirocrew.localhost`` (and other ``*.localhost`` names) are NOT
        # resolved by Safari / the macOS system resolver — RFC 6761's loopback
        # rule is a SHOULD that only Chrome/Firefox and the Linux stub resolver
        # honor — so canonicalizing onto ``kirocrew.localhost`` would 302 those
        # users to a host their browser can't resolve. ``*.localhost`` stays
        # trusted in build_allowed_origins() for the multi-instance embedded-pane
        # iframes; it is just not the single host the emitters + 302 converge on.
        return "localhost"
    return machine_hostname() or "localhost"


def login_link_host(host: str, port: int) -> str:
    """The host a login link for the gateway on *port* names, URL-ready.

    *host* as given, unless it is ``localhost`` and the gateway recorded that
    it could not hold the other loopback family (``run_marker.write_login_host``).
    The name can then reach another process on that family, so the link names
    the literal the gateway holds instead: a
    credential goes to a name only while this gateway holds every family the
    name reaches (``_start_secondary_loopback_site``).
    """
    if host != "localhost":
        return host
    from kiro_crew.instances import run_marker

    held = run_marker.read_login_host(port)
    if held == "::1":
        return "[::1]"
    return held or host


#: Printed under every :func:`ssh_forward_args` line: what to do when ssh refuses it.
SSH_FORWARD_NOTES = (
    "If ssh says a port is in use, do not open the link. Close your earlier ssh forward, or",
    "remove its LocalForward line from your ssh config, and run it again.",
    "No IPv6 on your computer? Leave out the -L that starts with [::1].",
)


def ssh_forward_args(port: int) -> str:
    """The ``ssh`` options forwarding *port* to :func:`login_link_host` on this host.

    The forwarded link names ``localhost`` (or a pod's ``*.localhost``), which the
    browser may try on either loopback family of the user's own computer. So ssh
    must hold both there, or exit: a bare ``-L port:...`` keeps running when it
    binds only one, and another program holding the other receives the link.

    A bracketed spec is double-quoted so the user's local shell never globs it;
    every shell they may paste into, ``cmd.exe`` included, strips the quotes.

    The destination on this host is a literal too. A forward outlives a gateway
    restart, and a name could then resolve to a family another program holds.
    """
    target = login_link_host("localhost", port)
    if target == "localhost":
        target = "127.0.0.1"
    args = ["-o ExitOnForwardFailure=yes"]
    for near in ("127.0.0.1", "[::1]"):
        spec = f"{near}:{port}:{target}:{port}"
        args.append(f'-L "{spec}"' if "[" in spec else f"-L {spec}")
    return " ".join(args)


def printed_link_host(host: str, port: int) -> str:
    """The host a sign-in link printed to this shell names, URL-ready.

    :func:`login_link_host`, except in a Session Manager shell with no SSH: that
    user's browser arrives through a port forward that listens on ``127.0.0.1``
    only, so ``localhost`` could reach another program on their ``[::1]``.
    """
    if is_ssm_session() and not is_ssh_session():
        return "127.0.0.1"
    return login_link_host(host, port)


def _host_without_port(host_header: str) -> str:
    """Return the host from a ``Host`` header value, IPv6-bracket aware.

    Mirrors the rest of this file's IPv6 handling (``is_loopback``,
    ``dashboard_origin``, ``build_allowed_origins`` all treat ``::1`` as
    first-class). A naive ``split(":")[0]`` would yield ``"["`` for an
    ``[::1]:7777`` Host and silently defeat the loopback match.

        ``[::1]:7777`` -> ``::1``   ``localhost:7777`` -> ``localhost``
        ``[::1]``      -> ``::1``   ``127.0.0.1``      -> ``127.0.0.1``
    """
    h = (host_header or "").strip()
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end != -1 else h[1:]
    return h.split(":")[0]


def should_canonicalize_host(
    request_host: str,
    canonical_host: str,
    *,
    method: str,
    sec_fetch_dest: str | None,
    carries_credential: bool = False,
) -> bool:
    """Return True if a request should be 302-redirected to *canonical_host*.

    Converges the loopback names AND literals (localhost / kirocrew.localhost /
    127.0.0.1 / ::1) onto a single origin so the SPA's per-origin localStorage
    settings are not split across spellings. Converging the literals is safe
    because this gateway holds both loopback families on its port, so every
    spelling in that set reaches the same listener (see
    _CANONICALIZABLE_LOOPBACK_HOSTS). Conservative on every axis so it can never
    touch a request that isn't a same-machine top-level page navigation:

    * only GET/HEAD (never a mutating request),
    * only true top-level document navigations (``Sec-Fetch-Dest: document`` —
      absent/empty/websocket/XHR are left alone, so APIs and WebSockets and
      sub-resource fetches are never redirected),
    * only when the request carries no credential: a 302 preserves the query, so
      redirecting a ``?token=`` navigation would hand that bearer to whatever
      answers the canonical name. The caller decides what counts as a credential;
      a request bearing one is served where it was sent, and the settings bucket
      loses a redirect it was never entitled to at that price,
    * only when both the request host and the canonical host are in the
      canonicalizable loopback set (real hostnames / reverse-proxy vhosts are
      never redirected),
    * only when they actually differ.

    The caller passes the port-stripped comparison via *request_host*'s host part;
    this helper strips any ``:port`` itself for safety.
    """
    if method not in ("GET", "HEAD"):
        return False
    if sec_fetch_dest != "document":
        return False
    if carries_credential:
        return False
    host = _host_without_port(request_host or "")
    if host not in _CANONICALIZABLE_LOOPBACK_HOSTS:
        return False
    if canonical_host not in _CANONICALIZABLE_LOOPBACK_HOSTS:
        return False
    return host != canonical_host


def build_dashboard_url(base_url: str, token: str = "", *, local_only: bool = True) -> str:
    """Build the authenticated dashboard URL."""
    if local_only is not True and not token:
        raise ValueError("token is required when dashboard is not local-only")
    return f"{base_url}?token={quote(token, safe='')}" if token else base_url


def login_link_may_print() -> bool:
    """Whether a printed dashboard URL may carry its login link: stdout is a terminal.

    Any other stdout is a log something keeps (the systemd journal, the launchd log
    file, the ``gateway.log`` a detached gateway or ``kirocrew restart`` appends to),
    and whoever reads a ``?token=`` link there inside its click window can redeem it
    for a dashboard session. The gateway's startup lines and ``kirocrew restart`` ask
    this one question; ``kirocrew token`` and the opt-in ``KIROCREW_READY`` line do
    not, because their caller asked for the link. A stdout that is absent
    (``pythonw``) or has no ``isatty`` is not a terminal.
    """
    isatty = getattr(sys.stdout, "isatty", None)
    return bool(isatty and isatty())


def format_dashboard_urls(
    authed_url: str,
    *,
    port: int,
    local_only: bool = True,
    has_custom_host: bool = False,
    with_token: bool = True,
) -> list[str]:
    """Return startup log lines describing how to reach the dashboard.

    With *with_token* false every URL is printed without its query string and a
    line names ``kirocrew token`` instead. The gateway passes that when
    :func:`login_link_may_print` is false.

    The ``http://localhost`` a forwarded link names is the laptop's own end of
    the forward, and the forward holds both loopback families there. Its target is
    resolved on this host, so it names the loopback address this gateway holds
    (:func:`ssh_forward_args`). A Session Manager forward listens on ``127.0.0.1``
    only, so a link that may travel over one names that literal.
    """
    parsed = urlparse(authed_url)
    if local_only is not True and "token" not in parse_qs(parsed.query):
        raise ValueError("token is required when dashboard is not local-only")
    if not with_token:
        authed_url = parsed._replace(query="").geturl()
    _qs = f"?{parsed.query}" if parsed.query and with_token else ""
    _is_ssh = is_ssh_session()
    _is_ssm = is_ssm_session()
    _is_remote = _is_ssh or _is_ssm
    _forward = ssh_forward_args(port)
    _notes = [f"           {note}" for note in SSH_FORWARD_NOTES]

    if _is_ssm and not _is_ssh:
        # No SSH path to the box: an `ssh -N` line would be useless (the SSM
        # user may have no SSH access at all). Point at the forwarded link plus
        # both ways to forward the port.
        # Only a link to the forwarded port itself can be moved onto the forward.
        # has_custom_host first: a URL the gateway rejected may have an unreadable port.
        local_http = (
            has_custom_host
            and (parsed.scheme, parsed.hostname) == ("http", "localhost")
            and (parsed.port or 80) == port
        )
        if has_custom_host and not local_http:
            # A configured dashboard.url or non-loopback host is reachable
            # directly, so keep the working URL main printed; the forward hint
            # still helps a user who reaches the box only over Session Manager.
            lines: list[str] = ["Dashboard:", f"   {authed_url}"]
        else:
            link = f"http://127.0.0.1:{port}{_qs}"
            if has_custom_host:
                link = urlparse(authed_url)._replace(netloc=f"127.0.0.1:{port}").geturl()
            lines = [
                "Dashboard: forward the port to your laptop, then open",
                f"           {link}",
            ]
        lines += [
            f"Forward:   ssh -N {_forward} <the host you reach this box on>",
        ]
        # main's Remote line named the machine; keep it as a hint, not a target.
        mh_ssm = machine_hostname()
        if mh_ssm and mh_ssm != "localhost":
            lines.append(f"           (this machine calls itself {mh_ssm})")
        lines += [
            *_notes,
            (
                f"           or Session Manager: {SSM_PORT_FORWARD_DOC} "
                f"(localPortNumber={port}, portNumber={port})"
            ),
            "           see docs/guides/cloud-instance-ssm-vs-ssh.md",
        ]
    elif _is_ssh:
        # Prefer the address the client actually connected to; the box's own
        # gethostname() is a private name the laptop usually cannot resolve.
        server = ssh_server_address()
        host = server or "<the host you ssh to>"
        lines = [
            f"Dashboard: ssh -N {_forward} {host}",
        ]
        if server is None:
            # The reachable address is unknown (private server address, or only
            # SSH_CLIENT set). The machine's own name is often the one the user
            # typed -- a VPN-reached box with a resolvable FQDN -- so show it as
            # a hint beside the placeholder without offering it as the target.
            mh = machine_hostname()
            if mh:
                lines.append(f"           (this machine calls itself {mh})")
        lines += [*_notes, f"           then open http://localhost:{port}{_qs}"]
    else:
        lines = ["Dashboard:", f"   {authed_url}"]
    if not with_token:
        lines.append("Sign in:   run kirocrew token for a sign-in link")

    if local_only and not has_custom_host and not _is_remote:
        mh_local = machine_hostname()
        if mh_local and mh_local != "localhost":
            ip = _resolve_hostname_bounded(mh_local)
            if ip and ip != "127.0.0.1":
                lines += [f"Remote:    ssh -N {_forward} {mh_local}", *_notes]

    proxy = devspaces_proxy_url(port)
    if proxy and not local_only:
        lines.append(f"Proxy:     {proxy}{_qs}")

    if _is_remote:
        lines.append("Run 24/7:  kirocrew service install")

    return lines


# ---------------------------------------------------------------------------
# Allowed-origin set
# ---------------------------------------------------------------------------


def tailnet_https_origin(host: str, https_port: int = 443) -> str:
    """The origin a browser sends for *host* served by ``tailscale serve`` on *https_port*.

    A browser omits ``:443`` from ``Origin``, so the default port gives the bare name.
    """
    return f"https://{host}" if https_port == 443 else f"https://{host}:{https_port}"


def build_allowed_origins(
    port: int,
    local_only: bool,
    configured_host: str = "",
    dashboard_url: str = "",
    tailnet_host: str = "",
    tailnet_https_port: int = 443,
) -> set[str]:
    """Compute the set of allowed origins for the dashboard.

    When *dashboard_url* is provided, its origin (scheme + host + port)
    is added as-is so that reverse-proxy setups (e.g. Caddy with TLS on
    a custom domain) pass the CSRF check without code changes.

    *tailnet_host* is this machine's MagicDNS name when tailnet access is
    enabled, and adds :func:`tailnet_https_origin` for it on *tailnet_https_port*
    (the port ``tailscale serve`` fronts the dashboard on): ``https://<name>`` at
    443, ``https://<name>:<port>`` otherwise. Kept as a **parameter rather than a lookup** so
    this function stays pure and testable: the caller owns the daemon call and
    the validation (``dashboard/tailnet.py``), and passes "" when Tailscale is
    disabled, absent, or produced nothing trustworthy. Nothing here re-validates
    it, so nothing may pass an unvalidated value in.
    """
    origins: set[str] = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
        f"http://kirocrew.localhost:{port}",
        *_served_pod_link(port),
    }
    # Each also as a browser sends it (``dashboard_origin`` drops port 80).
    origins |= {dashboard_origin(o) for o in origins}
    # No port is trusted because of where the data home lives: KIROCREW_HOME
    # says nothing about who owns another loopback port, and the session
    # cookie reaches every port. The Vite dev server's :3000 is opted in
    # through KIROCREW_ALLOWED_LOOPBACK_PORTS below like any other port.
    if configured_host:
        origins.add(f"http://{configured_host}:{port}")
    if dashboard_url:
        origin = dashboard_origin(dashboard_url)
        if origin:
            origins.add(origin)
    # Tailnet origin (§4). Already validated by dashboard/tailnet.py — see the
    # docstring: this function must not be the place that decides whether a
    # subprocess-derived hostname is trustworthy.
    if tailnet_host:
        origins.add(tailnet_https_origin(tailnet_host, tailnet_https_port))
    if not local_only:
        mh = machine_hostname()
        if mh:
            origins.add(f"http://{mh}:{port}")
    # Managed-proxy origin (None in OSS; see devspaces_proxy_url)
    proxy = devspaces_proxy_url(port)
    if proxy:
        origins.add(proxy)
    # Manual CORS override for future environments
    for _co in os.environ.get("KIROCREW_CORS_ORIGINS", "").split(","):
        if _co.strip():
            origins.add(_co.strip())
    # Extra loopback ports the operator explicitly trusts — typically the
    # local end of an SSH tunnel (``-L 8777:localhost:7777`` makes the browser
    # send Origin ``http://localhost:8777``). Only the bound port and these
    # opted-in ports are accepted, so a malicious local web page on an
    # arbitrary port cannot pass the CSRF origin check.
    for _p in os.environ.get("KIROCREW_ALLOWED_LOOPBACK_PORTS", "").split(","):
        _p = _p.strip()
        if _p.isdigit():
            origins.add(f"http://127.0.0.1:{_p}")
            origins.add(f"http://localhost:{_p}")
            origins.add(f"http://[::1]:{_p}")
            origins.add(f"http://kirocrew.localhost:{_p}")
    return _governed_origins(origins, port, tailnet_host, tailnet_https_port)


def origin_policy_item(origin: str) -> str:
    """The ``dashboard_origins`` item for *origin*: the host it will really trust.

    ``build_allowed_hosts`` trusts ``urlparse(origin).hostname``, so the policy is
    asked about that host, never the raw text: ``https://evil.com/.example.com``
    is asked as ``https://evil.com``, and so is ``https://evil.com:bad``.
    """
    canonical = dashboard_origin(origin)
    if canonical:
        return canonical
    try:
        parsed = urlparse(_ensure_scheme(origin))
        host = parsed.hostname
    except ValueError:
        host = None
    if host:
        return f"{parsed.scheme}://[{host}]" if ":" in host else f"{parsed.scheme}://{host}"
    return origin


def origin_permitted(origin: str, *, audit_tool: str = "") -> bool:
    """Whether the ``dashboard_origins`` policy lets *origin* be trusted.

    Asked about :func:`origin_policy_item`. An item that is not exactly
    ``scheme://host[:port]`` cannot be matched, so while a policy governs the key it
    is refused rather than read as a deny-list miss (fail-closed).
    """
    from kiro_crew.edition_locks import audit_refusal, policy_governs, policy_permits
    from kiro_crew.platform.governance_parts.matching import _ORIGIN_ITEM_RE, _origin_form

    item = origin_policy_item(origin)
    if not _ORIGIN_ITEM_RE.match(_origin_form(item)) and policy_governs("dashboard_origins"):
        if audit_tool:
            audit_refusal(audit_tool, "dashboard_origins", item, "not an origin")
        return False
    return policy_permits("dashboard_origins", item, audit_tool=audit_tool)


def _governed_origins(
    origins: set[str], port: int, tailnet_host: str, tailnet_https_port: int
) -> set[str]:
    """*origins* without the extras the ``dashboard_origins`` policy refuses.

    This machine's loopback origins on the bound *port* are the floor and are never
    asked. The tailnet origin answers to ``capabilities.tailnet_origin``
    (``dashboard/tailnet.py``; off in an LTS build), so it is not asked twice. Every
    other origin is asked by its own text (``edition_locks.policy_permits``): in an
    LTS build none passes unless a policy names it (RFC D3); an ``oss`` build
    with no policy naming the key keeps every origin, as before.
    """
    extras = sorted(origins - origin_floor(port, tailnet_host, tailnet_https_port))
    if not extras:
        return origins
    refused = {o for o in extras if not origin_permitted(o, audit_tool="dashboard_origin")}
    if refused:
        logger.warning(
            "dashboard origins not permitted by governance (dashboard_origins): %s",
            ", ".join(sorted(refused)),
        )
    approved = set(extras) - refused
    return (origins - set(extras)) | {stored_origin(o) for o in approved}


def pod_link_origin(port: int, tag: str = "") -> str:
    """The origin a browser opens the pod on *port* at: ``http://kc-pod-<port>.localhost:<port>``.

    With a *tag* (1 to 16 of ``a-z0-9``), ``http://kc-pod-<port>-<tag>.localhost:<port>``:
    the name an app's host pod opens at, tagged with its host's job id, so a pod of the
    same name, and so the same port, on another host has a cookie jar of its own. A pod
    gateway serves every tag on its own port (:func:`untagged_pod_link_origin`).

    Every pod link a person opens is built from this. Browsers scope cookies by
    host, not port, so a link on ``127.0.0.1`` would send the pod the dashboard's
    ``mc_token_<port>`` session cookie, and the pod's own ``Set-Cookie`` would land
    in the dashboard's jar. A ``*.localhost`` name resolves to loopback in the
    browser, and no dashboard is served on this one, so it is a cookie jar of its
    own: a host-only cookie crosses in neither direction, and the pod cannot set
    one for ``localhost`` (an unlisted top-level name is a public suffix). The
    port in the name keeps each pod apart from every other. A browser that does
    not resolve ``*.localhost`` (Safari) fails to open the link rather than
    sending the cookie.
    """
    name = f"kc-pod-{port}-{tag}" if tag else f"kc-pod-{port}"
    return f"http://{name}.localhost:{port}"


_TAGGED_POD_LINK = re.compile(
    r"http://kc-pod-([1-9][0-9]{0,4})-[a-z0-9]{1,16}\.localhost(?::([0-9]{1,5}))?\Z"
)


def untagged_pod_link_origin(origin: str) -> str:
    """The port-only link origin a tagged one (``kc-pod-<port>-<tag>``) stands for, or ``""``.

    The port written after the name must be the name's own; port 80 may also go
    unwritten, as a browser sends HTTP's default port.
    """
    match = _TAGGED_POD_LINK.match(origin)
    if not match:
        return ""
    port, written = match.group(1), match.group(2)
    if written != port and not (written is None and port == "80"):
        return ""
    return pod_link_origin(int(port))


def served_pod_link_tag(origin: str, port: int) -> bool:
    """Whether *origin* is a tag of the link this gateway serves on *port*.

    Only a pod gateway serves its link (:func:`_served_pod_link`), and it admits every tag
    of it: each name is ``*.localhost`` on the same port, so whatever serves one serves
    them all, and admitting a tag lets no other server in. An extra origin an operator
    added that names a pod link admits no tag of it.
    """
    untagged = untagged_pod_link_origin(origin)
    return bool(untagged) and untagged in _served_pod_link(port)


def _served_pod_link(port: int) -> tuple[str, ...]:
    """The pod's own link origin when this gateway is a pod (``KIROCREW_POD=1``), else none.

    A loopback-only name like ``kirocrew.localhost``, so it is floor: no
    ``dashboard_origins`` policy decides whether a pod serves its own link.
    """
    return (pod_link_origin(port),) if os.environ.get("KIROCREW_POD") == "1" else ()


def origin_floor(port: int, tailnet_host: str, tailnet_https_port: int = 443) -> set[str]:
    """The origins ``dashboard_origins`` is never asked about (:func:`_governed_origins`)."""
    floor = {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
        f"http://kirocrew.localhost:{port}",
        *_served_pod_link(port),
    }
    floor |= {dashboard_origin(o) for o in floor}
    if tailnet_host:
        floor.add(tailnet_https_origin(tailnet_host, tailnet_https_port))
    return floor


def stored_origin(origin: str) -> str:
    """The spelling an approved extra *origin* is kept in ``allowed_origins``.

    In an LTS build that is :func:`origin_policy_item`, the item the policy
    approved and the form a browser sends. ``check_origin`` matches a non-loopback
    Origin exactly there, so a configured ``https://Crew.Example.com:443`` is kept as
    ``https://crew.example.com``. An ``oss`` build keeps the text as configured.
    """
    from kiro_crew import edition

    return origin_policy_item(origin) if edition.is_lts() else origin


def build_allowed_hosts(allowed_origins: set[str]) -> set[str]:
    """Derive the ``Host``-header allowlist from the CSRF origin allowlist.

    DNS-rebinding defense-in-depth: the ``Host`` header must name a
    host we actually serve. We reuse the SAME source of truth as the CSRF Origin
    check (``allowed_origins``) so the two layers can never drift — every origin
    the dashboard trusts contributes its hostname. The comparison is
    port-independent (hostname only), so an SSH-tunnel local port such as
    ``localhost:8777`` still matches ``localhost``. The canonical loopback names
    are always included as a floor so local tooling / doctor / mcp-core are never
    rejected.
    """
    hosts: set[str] = {"localhost", "127.0.0.1", "::1", "kirocrew.localhost"}
    for origin in allowed_origins:
        try:
            parsed_host = urlparse(origin).hostname
        except ValueError:
            parsed_host = None
        if parsed_host:
            hosts.add(parsed_host.lower())
    return hosts
