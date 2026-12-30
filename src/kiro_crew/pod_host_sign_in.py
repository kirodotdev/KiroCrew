"""A pod's bundled KAS engine borrows the host's Kiro Crew sign-in.

On while the ``pod_host_sign_in`` feature preview is on, or while the machine owner
chose ``host_login`` for pods (``pods.host_login_allowed``, :func:`owner_lend_allowed`).
Both are off by default and always off in an LTS build. The preview lends to every
pod; the owner's choice lends to a pod whose sign-in is ``host_login``
(:func:`host_socket_for_pod`). It covers the bundle route only.

* **Pod side** (this module). A pod's gateway is told the host's dashboard unix
  socket in :data:`SOCKET_ENV`. When its KAS engine runs on the bundle route and
  asks for a token while the pod's own vault holds no sign-in, the gateway asks
  the host over that socket (:func:`fetch_answer`) and nowhere else: there is no
  TCP path, and the listener must be this same user. It also asks whether a
  token it was served has been refused (:func:`ask_refused`).
* **Host side** (``dashboard.handlers.pod_host_sign_in``). The host answers only
  on its own dashboard socket, and only when the connecting process is the named
  pod's running gateway itself: its kernel-reported pid is the pod unit's main
  process (for a detached pod, the verified process its run record names), it runs
  as this user, and it shares the host gateway's namespaces, so
  a sandboxed shell inside the pod is refused. Each request re-checks that, the
  owner's grant to an enabled pod app and the preview. The answer comes from the
  host's own Crew vault only (never a workload identity, kiro-cli's sign-in or an
  API key) and carries :data:`ANSWER_KEYS` and :data:`IDENTITY_KEY` alone: the
  access token, its expiry, the account metadata sent with it and the vault's
  identity digest, never a refresh token or client secret.
  Renewal stays on the host, under its vault's refresh lock.

No secret is written into the pod: the pod is recognised by its process, so
``pod down`` (which stops the unit) ends its access with nothing to revoke.

Stdlib only at import: the pod side is read on the KAS spawn path, which must not
load ``cryptography`` (see :mod:`kiro_crew.acp.kas_host_auth`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

#: The ``dashboard.feature_previews`` name, and ``mc-preview-pod-host-sign-in`` in
#: ``website/src/utils/previewFlags.ts``.
PREVIEW_NAME = "pod_host_sign_in"

#: The host routes a pod's gateway asks. POST only, on the host's dashboard socket.
TOKEN_ROUTE = "/api/pods/host-sign-in/token"
REFUSED_ROUTE = "/api/pods/host-sign-in/refused"

#: The routes' namespace for :func:`kiro_crew.apps.core_route_grants.core_route_grant`.
GRANT_NAMESPACE = "/api/pods/host-sign-in"

#: The pod gateway's environment variable naming the host's dashboard socket.
SOCKET_ENV = "KIROCREW_POD_HOST_SIGN_IN_SOCKET"

#: The pod env-file key naming the data home of the host that ran ``pod up``.
HOST_HOME_KEY = "HOST_HOME"

#: The only keys an answer may carry, on both sides of the socket: the access token,
#: its expiry, and the account metadata the engine sends with it (KAS refuses a
#: request with no ``profileArn``). No refresh token, client secret or other field
#: is among them, so no change to the answer's builder widens what leaves.
ANSWER_KEYS = ("accessToken", "expiresAt", "profileArn", "provider", "authMethod")

#: The answer key naming which account the host lent: its vault identity fingerprint
#: (``auth.bridge.vault_identity_fingerprint``), a SHA-256 hex digest. Kept by the pod
#: as its model-catalog key and not handed to the engine, so it is not in
#: :data:`ANSWER_KEYS`.
IDENTITY_KEY = "vaultIdentity"

#: The keys an answer must carry to be used.
REQUIRED_KEYS = ("accessToken", "expiresAt")

#: The pod-side message when the host holds no Crew sign-in. The engine shows it
#: in its sign-in prompt, so it names where to sign in.
HOST_NOT_SIGNED_IN = "the host is not signed in to Kiro Crew; run `kirocrew kas login` on the host"

#: Seconds the pod waits for the host, which may refresh first under its own
#: retry window (``kas_host_auth.REFRESH_RETRY_WINDOW_SECS``).
REQUEST_TIMEOUT_SECS = 20.0
#: Longest a lend answers :func:`ready` without asking the host again: a turn gate
#: asked every turn then spends at most five of the host's 30 per window.
#: Only a turn that rewrites no history is answered from it (``ready(fresh=False)``).
READY_CACHE_SECS = 60.0
#: Never answer from a lend whose token is this close to expiry.
_EXPIRY_MARGIN_SECS = 180.0
#: ``time.monotonic()`` until which :func:`ready` is answered from the last lend.
_ready_until = 0.0
#: How long a refusal is repeated without asking the host: at most 20 requests per
#: host window from a pod whose engine retries, under the host's 30, so a refused
#: pod is never rate-limited and a fixed host sign-in is seen within this long.
#: A transient "unavailable" is repeated too; that only delays, never lends.
REFUSAL_BACKOFF_SECS = 15.0
#: ``time.monotonic()`` until which the last refusal (:data:`_refusal`) is repeated.
_refused_until = 0.0
_refusal = ""
#: The first hold of a refusal that was the organization's own rule: short, so a try
#: right after connecting reaches the host. Each further one in a row doubles it, up to
#: :data:`REFUSAL_BACKOFF_SECS`, so a pod that keeps asking stays under the host's limit.
BLOCKED_BACKOFF_SECS = 2.0
#: The hold of the last refusal when it was that rule, else 0.
_blocked_hold = 0.0
#: The :data:`IDENTITY_KEY` of the last lend, or ``""`` when none carried one.
_lent_identity = ""
#: Serialises host token requests and the cache they set, so a refusal that lands
#: after an overlapping lend still clears it, and concurrent ready() misses ask once.
_lend_lock = threading.Lock()

_ANSWER_MAX_BYTES = 64 * 1024
_SOCKET_NAME_RE = re.compile(r"dashboard-(\d{1,5})\.sock\Z")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


class HostSignInError(Exception):
    """The host did not answer with a token. ``str(exc)`` is token-free."""


class HostOrganizationBlocked(HostSignInError):
    """The organization's own rule refused the host's renewal; its sign-in is good."""


def preview_on(cfg: Any = None) -> bool:
    """Whether the preview is on in *cfg* (``None``: the live or on-disk config).

    Read through ``edition_locks``, so an LTS build reads it off. Never raises.
    """
    from kiro_crew.edition_locks import preview_on as _preview_on

    return _preview_on(PREVIEW_NAME, cfg)


def owner_lend_allowed(cfg: Any = None) -> bool:
    """Whether the machine owner chose to lend this computer's sign-in to pods.

    ``pods.host_login_allowed`` exactly ``True`` in *cfg* (``None``: the live snapshot,
    else the config file), and never in an LTS build: there no local setting may turn
    a control on (RFC ``rfc-crew-lts-edition`` D3). Never raises.
    """
    try:
        from kiro_crew.edition import is_lts

        if is_lts():
            return False
        if cfg is None:
            from kiro_crew.config import live

            cfg = live.snapshot()
        if cfg is None:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        return getattr(getattr(cfg, "pods", None), "host_login_allowed", False) is True
    except Exception:  # noqa: BLE001 -- unread means off
        return False


def live_lend_on() -> bool:
    """Whether the host routes answer: the preview, or the owner's choice, in the live
    snapshot only. Off until one is loaded. For the request path."""
    if live_preview_on():
        return True
    try:
        from kiro_crew.config import live

        snap = live.snapshot()
    except Exception:  # noqa: BLE001 -- unread means off
        return False
    return snap is not None and owner_lend_allowed(snap)


def host_can_lend() -> bool:
    """Whether this data home holds a Kiro Crew sign-in the lend may hand a pod.

    Signed in as ``kas login`` reads it (``whoami.resolve_signed_in``: one whose refresh
    the issuer refused does not count), able to renew when it is due
    (``KasToken.refresh_blocker``: a lapsed sign-in missing what its refresh needs does
    not count), and not on a start URL an edition registers (``stored_sign_in_registered``, which the
    host route refuses).
    Host side; blocking (vault reads); never raises.
    """
    try:
        from kiro_crew.auth.bridge import default_token_store
        from kiro_crew.auth.login.endpoints import stored_sign_in_registered
        from kiro_crew.auth.whoami import resolve_signed_in

        token = resolve_signed_in(default_token_store())
        if token is None:
            return False
        if token.is_expired():
            # Due for a refresh: it must be able to make one, as ``kirocrew doctor``
            # reads it (the inputs its kind needs; a lapsed client registration is
            # already signed out, ``KasToken.is_usable``).
            if token.refresh_blocker():
                return False
        return not stored_sign_in_registered()
    except Exception:  # noqa: BLE001 -- an unread vault lends nothing
        return False


def lend_grant_held() -> bool:
    """Whether an enabled app holds the owner's grant for the lend routes. Never raises."""
    try:
        from kiro_crew.apps.core_route_grants import core_route_grant

        return bool(core_route_grant(TOKEN_ROUTE, GRANT_NAMESPACE).holder)
    except Exception:  # noqa: BLE001
        return False


def live_preview_on() -> bool:
    """:func:`preview_on` from the live snapshot only: off until one is loaded.

    For the request path, which runs on the event loop and never reads the file.
    """
    try:
        from kiro_crew.config import live

        snap = live.snapshot()
    except Exception:  # noqa: BLE001 -- unread means off
        return False
    return snap is not None and preview_on(snap)


def filter_answer(answer: Mapping[str, Any]) -> dict[str, str]:
    """*answer* cut to :data:`ANSWER_KEYS`, non-empty strings only."""
    return {k: v for k in ANSWER_KEYS if isinstance(v := answer.get(k), str) and v}


def is_digest(value: Any) -> bool:
    """Whether *value* is a ``kas_host_auth.token_digest`` (lower-case SHA-256 hex)."""
    return isinstance(value, str) and _DIGEST_RE.match(value) is not None


# --------------------------------------------------------------------------- #
# Pod side.
# --------------------------------------------------------------------------- #


def _socket() -> tuple[str, int] | None:
    """The host socket this pod gateway was given, and its port, or ``None``."""
    if os.environ.get("KIROCREW_POD") != "1":
        return None
    path = (os.environ.get(SOCKET_ENV) or "").strip()
    # A dashboard socket's own name only: the port is read from it for the Host
    # header, and anything else is not the host's dashboard socket.
    match = _SOCKET_NAME_RE.search(path) if os.path.isabs(path) else None
    if match is None:
        return None
    return path, int(match.group(1))


def host_socket_for_pod(live_port: int, cfg: Any = None, *, host_login: bool = False) -> str | None:
    """The host gateway's dashboard socket to give a pod, or ``None``. Host side.

    ``None`` unless this host's preview is on, or *host_login* (the pod's sign-in is
    ``host_login``) and the owner chose to lend (:func:`owner_lend_allowed`); and
    ``None`` in a process that is itself a pod (a pod lends nothing on), while no
    enabled app holds the routes' grant, or when no host dashboard socket exists. *cfg* is the host's loaded
    configuration (``None``: the live or on-disk config). The
    configured live port is tried first, then the ports of this data home's
    gateway run markers. Blocking (config and file reads). Never raises.

    shortcut: read once when the pod's environment is built, so a host gateway
    that moves to a new port is reached after the pod restarts; upgrade by having
    the pod re-read the host's run markers on a failed send.
    """
    try:
        if os.environ.get("KIROCREW_POD") == "1":
            return None
        if not (preview_on(cfg) or (host_login and owner_lend_allowed(cfg))):
            return None
        from kiro_crew.apps.core_route_grants import core_route_grant

        # No app holds the routes' grant: the host would refuse every request, so
        # the pod is not moved onto the bundle route and signs in by itself.
        if not core_route_grant(TOKEN_ROUTE, GRANT_NAMESPACE).holder:
            return None
        from kiro_crew.dashboard.urls import dashboard_socket_path
        from kiro_crew.instances import run_marker

        for port in (live_port, *(p for p in run_marker.marker_ports() if p != live_port)):
            path = dashboard_socket_path(port)
            if path.is_socket():
                return str(path)
    except Exception:  # noqa: BLE001 -- the pod then signs in by itself
        logger.debug("pod host sign-in: no host socket for the pod", exc_info=True)
    return None


def host_home_for_pod() -> str:
    """The data home ``pod up`` records as :data:`HOST_HOME_KEY`, or ``""`` in a pod.

    A pod's boot runs from the service manager with a clean environment, so it
    would otherwise read the default data home, not the home of the host that
    started it. Never raises.
    """
    if os.environ.get("KIROCREW_POD") == "1":
        return ""
    try:
        from kiro_crew.config.paths import config_dir

        return str(config_dir())
    except Exception:  # noqa: BLE001 -- the pod then signs in by itself
        logger.debug("pod host sign-in: no data home to record", exc_info=True)
        return ""


def apply_to_pod_env(
    env: dict[str, str], live_port: int, host_home: str, *, host_login: bool = False
) -> None:
    """Set or drop :data:`SOCKET_ENV` in a pod's environment. Host side.

    Always drops an inherited value first, so a pod is given the socket only
    by this host, and only while :func:`host_socket_for_pod` names one, read
    with the data home resolved to *host_home* (the value of
    :data:`HOST_HOME_KEY`). An empty or relative *host_home* gives no socket.
    *host_login* says the pod's sign-in is ``host_login``.
    """
    env.pop(SOCKET_ENV, None)
    if not os.path.isabs(host_home):
        return
    from pathlib import Path

    from kiro_crew.config.paths import run_with_data_home

    found: list[str | None] = []

    def _lookup() -> None:
        # Read without the loader's write-back: a pod boot must not migrate the
        # host's config.json as a side effect of reading one switch.
        try:
            from kiro_crew.config.loader_pipeline import build_config, read_config_document

            cfg = build_config(read_config_document())
        except Exception:  # noqa: BLE001 -- unread means off
            logger.debug("pod host sign-in: host config unreadable", exc_info=True)
            return
        found.append(host_socket_for_pod(live_port, cfg, host_login=host_login))

    run_with_data_home(Path(host_home), _lookup)
    if found and found[0]:
        env[SOCKET_ENV] = found[0]


def active() -> bool:
    """Whether this process is a pod's gateway that was given the host's socket.

    A presence check, like ``workload_identity.active``: a host that does not
    answer still counts, so a bundle spawn stays Crew-owned and its first token
    request names the cause. Never raises.
    """
    try:
        return _socket() is not None
    except Exception:  # noqa: BLE001
        return False


def catalog_identity() -> str:
    """The borrowed sign-in's model-catalog key, or ``""``.

    The host account the last lend named (:data:`IDENTITY_KEY`), so a host account
    switch moves the key with the next lend. ``""`` when not active or before a lend
    carried one, which no catalog is recorded or served under.
    """
    if not active() or not _lent_identity:
        return ""
    return "pod-host-sign-in:" + _lent_identity


def ready(*, fresh: bool = True) -> bool:
    """Whether the host lends a token now. Blocking IO. Never raises.

    With ``fresh=False`` (a turn that rewrites no history) it is answered from the
    last lend for :data:`READY_CACHE_SECS`, so a gate asked on every turn costs the
    host one token request per window, not one per turn, and leaves the engine's
    own requests their rate budget. ``fresh`` (the default, and every destructive
    rerun) never reuses a lend; it may repeat a refusal from the last
    :data:`REFUSAL_BACKOFF_SECS`, which answers False. A refusal clears the cache.
    """
    if not fresh and time.monotonic() < _ready_until:
        return True
    with _lend_lock:
        if not fresh and time.monotonic() < _ready_until:
            return True
        try:
            _fetch_answer_locked()
        except Exception:  # noqa: BLE001 -- an answer that does not come is not ready
            return False
    return True


def last_refusal() -> str:
    """The token-free reason of the host's last refusal, for a refused turn's answer."""
    return _refusal or "host sign-in refused"


def _cache_until(expires_at: str) -> float:
    """The monotonic time a lend expiring at *expires_at* may answer ready() until."""
    try:
        expiry = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        left = (expiry - datetime.now(timezone.utc)).total_seconds() - _EXPIRY_MARGIN_SECS
    except (TypeError, ValueError):
        return 0.0
    secs = min(READY_CACHE_SECS, left)
    return time.monotonic() + secs if secs > 0 else 0.0


def _pod_name() -> str:
    """This pod's name: its data home is ``<pod root>/<name>``."""
    from kiro_crew.config.paths import data_home

    return data_home().name


def _verify_host_peer(sock: Any) -> None:
    """Refuse a listener that is not this user: the request goes to no one else."""
    from kiro_crew.mcp_gateway.socketsec import PeerCredResult, check_peer_is_self

    if check_peer_is_self(sock) is not PeerCredResult.MATCH:
        # Not an OSError, so urllib does not fold it into a URLError.
        raise HostSignInError("host sign-in socket is not this user's")


def _post(route: str, body: dict[str, Any]) -> tuple[int, Any]:
    """POST *body* to the host over its socket only. Blocking IO."""
    import urllib.error
    import urllib.request

    from kiro_crew.loopback_http import unix_socket_urlopen

    target = _socket()
    if target is None:
        raise HostSignInError("host sign-in unavailable")
    path, port = target
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{route}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with unix_socket_urlopen(  # nosemgrep -- unix socket only, no TCP handler
            request,
            timeout=REQUEST_TIMEOUT_SECS,
            socket_path=path,
            verify_peer=_verify_host_peer,
        ) as response:
            status, raw = response.status, response.read(_ANSWER_MAX_BYTES)
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read(_ANSWER_MAX_BYTES)
    except HostSignInError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the type only: no URL, no body
        logger.info("host sign-in: the host did not answer (%s)", type(exc).__name__)
        raise HostSignInError("host sign-in unavailable") from exc
    try:
        return status, json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return status, None


def fetch_answer() -> dict[str, str]:
    """Ask the host for an access token. Blocking IO -- call off the loop.

    Returns the answer cut to :data:`ANSWER_KEYS`. Raises :class:`HostSignInError`
    with a token-free reason the engine can show.
    """
    with _lend_lock:
        return _fetch_answer_locked()


def _fetch_answer_locked() -> dict[str, str]:
    """:func:`fetch_answer` with :data:`_lend_lock` held; sets or clears the cache.

    A refusal is repeated for :data:`REFUSAL_BACKOFF_SECS` without asking the host,
    so an engine retrying against a signed-out host neither spends the host's rate
    budget nor fills its Security Event Log.
    """
    global _ready_until, _refused_until, _refusal, _blocked_hold, _lent_identity
    if time.monotonic() < _refused_until:
        raise (HostOrganizationBlocked if _blocked_hold else HostSignInError)(_refusal)
    _ready_until = 0.0
    try:
        answer = _ask_host()
    except HostSignInError as exc:
        _lent_identity = ""
        if isinstance(exc, HostOrganizationBlocked):
            _blocked_hold = min(_blocked_hold * 2 or BLOCKED_BACKOFF_SECS, REFUSAL_BACKOFF_SECS)
        else:
            _blocked_hold = 0.0
        _refused_until = time.monotonic() + (_blocked_hold or REFUSAL_BACKOFF_SECS)
        _refusal = str(exc)
        raise
    _blocked_hold = 0.0
    return answer


def _ask_host() -> dict[str, str]:
    """One token request to the host; sets the ready cache on a lend."""
    global _ready_until, _lent_identity
    status, body = _post(TOKEN_ROUTE, {"pod": _pod_name()})
    if status == 200 and isinstance(body, dict):
        answer = filter_answer(body)
        if all(k in answer for k in REQUIRED_KEYS):
            _ready_until = _cache_until(answer["expiresAt"])
            identity = body.get(IDENTITY_KEY)
            _lent_identity = str(identity) if is_digest(identity) else ""
            return answer
        raise HostSignInError("host sign-in answer malformed")
    code = body.get("code") if isinstance(body, dict) else None
    if code == "host_not_signed_in":
        raise HostSignInError(HOST_NOT_SIGNED_IN)
    if code == "organization_blocked":
        from kiro_crew.auth.organization_block import ORGANIZATION_BLOCKED_TEXT

        raise HostOrganizationBlocked(ORGANIZATION_BLOCKED_TEXT)
    raise HostSignInError(
        f"host sign-in refused ({code})"
        if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,40}", code)
        else "host sign-in refused"
    )


def ask_refused(served_digest: str | None) -> bool:
    """Whether the host says its sign-in is refused, renewing the served token.

    The pod's half of ``kas_host_auth.sign_in_refused``. True only on the
    host's word; every failure is False, so a start keeps its retryable error.
    Raises :class:`HostOrganizationBlocked` on the host's word for that, and nothing
    else. Blocking IO.
    """
    try:
        body: dict[str, Any] = {"pod": _pod_name()}
        if is_digest(served_digest):
            body["servedDigest"] = served_digest
        status, answer = _post(REFUSED_ROUTE, body)
    except Exception:  # noqa: BLE001
        return False
    if status != 200 or not isinstance(answer, dict):
        return False
    if answer.get("organization_blocked") is True:
        raise HostOrganizationBlocked("host sign-in blocked by the organization")
    refused = answer.get("refused") is True
    if refused:
        global _ready_until
        with _lend_lock:
            _ready_until = 0.0
    return refused
