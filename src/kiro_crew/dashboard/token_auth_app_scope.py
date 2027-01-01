"""What an app token may reach: its own namespace and the API prefixes its manifest declares.

Deny by default. The short-lived cache of each app's declared ``permissions.api``
allowlist, which paths an app owns, the implicit allowances every app token gets, and
the scope check the middleware applies to an app token's request, whose refusal tells
the app what clears it (:mod:`kiro_crew.dashboard.app_scope_refusal`). An entry of its
own namespace that the app's host-grants row holds for its owner
(``apps.builtin_host_grants.held_api_entries``) is refused until the owner approves it.

Served through :mod:`kiro_crew.dashboard.token_auth`, which callers and tests import and
patch; this module never imports it.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time

from aiohttp import web

from kiro_crew.dashboard.app_scope_refusal import GrantFacts, ScopeRefusal, app_label, scope_refusal
from kiro_crew.dashboard.origin import is_proxied_request
from kiro_crew.dashboard.token_auth_paths import _deny, _log_auth
from kiro_crew.sel import sel as _sel_fn

logger = logging.getLogger("kiro_crew.dashboard.token_auth")


# -- App-token scope enforcement (CWE-269, least privilege) -------------------
#
# An app token (payload carries a non-empty ``app`` claim, minted by the
# X-App-Secret exchange at /api/apps/<name>/token) must NOT have the same
# reach as a dashboard-user token. Deny-by-default: an app token may only
# access (1) its own app namespace, less the entries its host-grants row holds
# for the owner until the owner approves them, and (2) the API path prefixes the
# app declared in its manifest ``permissions.api`` allowlist. Everything else is
# rejected. Dashboard-user tokens (empty ``app`` claim) are never subject to
# this — the gate is a no-op for them.

# Short-TTL cache of each app's declared ``permissions.api`` allowlist so the
# hot auth path doesn't read app.json on every request. Permissions change
# rarely; a 30s TTL self-heals after enable/disable/update without any
# invalidation wiring. Entries are stamped on the monotonic clock, so a wall-clock
# step can neither stretch nor cut that TTL.
_APP_PERMS_TTL = 30.0
_app_perms_cache: dict[str, tuple[float, tuple[str, ...]]] = {}
_app_perms_lock = threading.Lock()
# Apps whose cache entry ``_prime_app_api_allowlist`` pinned empty because the
# owner-enable marker was gone; re-read in full once the marker is back.
_app_perms_denied: set[str] = set()

# What a refusal tells the app about its own grant, stored by the same read as its
# allowlist entry and under the same timestamp, so the refusal path reads no disk.
# A refusal uses an entry only while that timestamp matches the allowlist entry's.
_app_grant_facts: dict[str, tuple[float, GrantFacts]] = {}


def _app_api_allowlist(app_name: str) -> tuple[str, ...]:
    """Return the app's declared ``permissions.api`` prefixes (cached, deny-safe).

    On any failure (app not installed, manifest unreadable) returns an empty
    tuple — i.e. deny-by-default: the app is confined to its own namespace only.
    """
    now = time.monotonic()
    with _app_perms_lock:
        # A denial the prime recorded wins over any cached or in-flight grants.
        if app_name in _app_perms_denied:
            return ()
        entry = _app_perms_cache.get(app_name)
        if entry is not None and now - entry[0] < _APP_PERMS_TTL:
            return entry[1]
    allow: tuple[str, ...] = ()
    seen: dict[str, tuple[str, tuple[str, ...]]] = {}
    marker_gone = False
    try:
        # circular import: apps.manager imports generate_app_secret/
        # write_app_secret from token_auth, which loads this module, so a top-level
        # `import` here would form a cycle. Kept function-local deliberately.
        from kiro_crew.apps.host_exec_grants import host_exec_granted
        from kiro_crew.apps.manager import get_app_manifest, staged_app_grants

        def _declared() -> list[str] | None:
            nonlocal marker_gone
            # Grants are honoured only while the sealed owner-enable marker stands
            # (``apps.host_exec_grants``): a token outlives a disable or uninstall until it
            # expires, and the manifest and grant files below are agent-writable.
            if not host_exec_granted(app_name):
                marker_gone = True
                return None
            manifest = get_app_manifest(app_name)
            if manifest is None:
                return None
            declared = [p for p in manifest.permissions.api if p]
            # Only words a refusal, so a missing name must not fail this read.
            seen["manifest"] = (getattr(manifest, "displayName", ""), tuple(declared))
            return declared

        # An update's added entries stay out until the owner approves them.
        allow = tuple(staged_app_grants(app_name, "api", _declared))
    except Exception:
        logger.warning(
            "app scope: could not load permissions for %r; denying by default",
            app_name,
            exc_info=True,
        )
        allow = ()
    facts = None if marker_gone else _read_grant_facts(app_name, seen.get("manifest"))
    with _app_perms_lock:
        # A refresh that read the marker before a disable must not publish its
        # grants over the denial a later request recorded, nor word its refusal.
        if app_name in _app_perms_denied:
            allow = ()
            facts = None
        if facts is None:
            facts = _disabled_facts_locked(app_name)
        _app_perms_cache[app_name] = (now, allow)
        _app_grant_facts[app_name] = (now, facts)
    return allow


def _disabled_facts_locked(app_name: str) -> GrantFacts:
    """The facts of *app_name* while its owner-enable marker is gone; hold the lock.

    The label is the one an earlier read stored, so this reads no disk.
    """
    previous = _app_grant_facts.get(app_name)
    label = previous[1].label if previous is not None else app_name
    return GrantFacts(label=label, declared=None, held_back=(), enabled=False)


def _read_grant_facts(app_name: str, manifest: tuple[str, tuple[str, ...]] | None) -> GrantFacts:
    """The grant facts a refusal of *app_name* words itself from.

    *manifest* is the display name and declared entries the allowlist read saw,
    ``None`` when it read no manifest. Never raises: these facts only word a
    refusal, so a failure here must not change the allowlist beside them.
    """
    if manifest is None:
        return GrantFacts(label=app_name, declared=None, held_back=())
    display_name, declared = manifest
    label = app_label(app_name, display_name)
    try:
        from kiro_crew.apps.manager import held_back_app_grants

        held = held_back_app_grants(app_name, "api", declared)
    except Exception:
        logger.debug("app scope: could not read held-back entries for %r", app_name, exc_info=True)
        held = None
    if held is None:
        # The app moved between the allowlist read and this one, or the read
        # failed: claim no cause rather than pair one manifest with another's grant.
        return GrantFacts(label=label, declared=None, held_back=())
    return GrantFacts(label=label, declared=declared, held_back=tuple(held))


# A primed entry is refreshed this long before it expires, so the synchronous
# read that follows the prime in the same request finds it fresh.
_APP_PERMS_PRIME_MARGIN = 5.0


async def _prime_app_api_allowlist(app_name: str) -> None:
    """Refresh *app_name*'s allowlist cache OFF the event loop when it is stale.

    A refresh reads the manifest, the install record and the app's directory
    (``staged_app_grants``); the async middleware awaits this before the
    synchronous ``_enforce_app_scope`` so that I/O never runs on the loop
    (no-blocking-call-on-event-loop). An entry within the margin of expiry is
    dropped first, so the scope check in the same request still finds it fresh.
    """
    if not app_name:
        return
    # The owner-enable marker is re-read on EVERY request, never cached: a disable
    # or uninstall must end an existing token's grants at once, not when the cache
    # expires. A disabled app's entry is pinned empty for the synchronous check below.
    # Imported here, as the manifest helpers are below, so this module serves no
    # name of the app platform through the token_auth facade.
    from kiro_crew.apps.host_exec_grants import host_exec_granted

    enabled = await asyncio.to_thread(host_exec_granted, app_name)
    with _app_perms_lock:
        if not enabled:
            now = time.monotonic()
            _app_grant_facts[app_name] = (now, _disabled_facts_locked(app_name))
            _app_perms_cache[app_name] = (now, ())
            _app_perms_denied.add(app_name)
            return
        entry = _app_perms_cache.get(app_name)
        if entry is not None:
            fresh = time.monotonic() - entry[0] < _APP_PERMS_TTL - _APP_PERMS_PRIME_MARGIN
            if fresh and app_name not in _app_perms_denied:
                return
            del _app_perms_cache[app_name]
        _app_perms_denied.discard(app_name)
    await asyncio.to_thread(_app_api_allowlist, app_name)


# Literal first path segments registered under ``/api/apps/`` that are NOT the
# ``/api/apps/{name}`` catch-all. Source of truth is the route table in
# ``kiro_crew.apps.routes.setup_routes`` (the ``add_get``/``add_post`` calls for
# ``/api/apps/registry``, ``/api/apps/registries``, ``/api/apps/blob``,
# ``/api/apps/registry/install``, ``/api/apps/install`` and
# ``/api/apps/register`` and ``/api/apps/market/install``), all registered BEFORE
# ``/api/apps/{name}``.
#
# These segments resolve to SHARED literal routes (registry listing, registry
# install, blob proxy, install, self-registration, registry refresh — which
# triggers outbound git fetches of every configured registry). Without this
# carve-out an app that names itself after one of them (e.g. ``registries``)
# would implicitly own that route via ``_app_owns_path`` and could invoke it
# with no ``permissions.api`` grant (CWE-269 authorization bypass). The carve-out
# is the primary security boundary; ``apps.manifest.RESERVED_APP_PATH_SEGMENTS``
# mirrors this set to also refuse such names at manifest validation for NEW apps
# (defense-in-depth). Keep both lists in sync with the routes.py table.
RESERVED_APP_PATH_SEGMENTS: frozenset[str] = frozenset(
    {"registry", "registries", "blob", "install", "register", "market"}
)


def _app_owns_path(app_name: str, path: str) -> bool:
    """True if *path* is within *app_name*'s own namespace.

    Covers the reverse-proxy + UI surface (``/apps/<name>/...``) and the
    per-app management/config surface (``/api/apps/<name>/...``). Membership is
    a path-boundary match so app ``foo`` cannot reach app ``foo-bar``.

    Carve-out: the ``/api/apps/<name>`` branch does NOT match when ``app_name``
    is one of ``RESERVED_APP_PATH_SEGMENTS`` — those segments resolve to shared
    literal routes registered before ``/api/apps/{name}``, so treating them as an
    app's own namespace would hand any app so named implicit ownership of those
    routes without a ``permissions.api`` grant. The ``/apps/<name>`` reverse-proxy
    branch is a separate namespace (its literal-page reservations live in
    ``apps.manifest.RESERVED_ROUTE_APP_NAMES``) and is intentionally left
    unchanged.
    """
    if path == f"/apps/{app_name}" or path.startswith(f"/apps/{app_name}/"):
        return True
    if app_name not in RESERVED_APP_PATH_SEGMENTS:
        api_base = f"/api/apps/{app_name}"
        if path == api_base or path.startswith(api_base + "/"):
            return True
    return False


#: The leading mark of a ``permissions.api`` entry that names one path and no child:
#: ``=/api/apps`` matches ``/api/apps`` and refuses ``/api/apps/install``. A host
#: below App Kit seam level 7 reads such an entry as a literal that matches no path,
#: so declaring one fails closed there.
EXACT_API_ENTRY_MARK = "="


def _api_pattern_matches(pattern: str, path: str, raw_path: str | None = None) -> bool:
    """Match a ``permissions.api`` entry against a request path.

    Supports trailing ``/*`` and ``*`` wildcards; a bare prefix matches the
    exact path or any child under a path boundary (``/api/chat`` matches
    ``/api/chat`` and ``/api/chat/slots`` but NOT ``/api/chatx``). An entry that
    starts with :data:`EXACT_API_ENTRY_MARK` matches the rest of it exactly, and
    no wildcard is read inside it. Any other ``*`` part before the entry's last
    one stands for exactly one non-empty segment of the path (App Kit seam level
    23): ``/api/crons/*/enable`` admits ``/api/crons/j1/enable`` and refuses
    ``/api/crons/j1`` and ``/api/crons/j1/run``. A host below that level reads
    the part as a literal ``*`` segment, which no server-minted id is, so the
    call is refused there.

    *raw_path* is the request's undecoded path, when known. The router splits it
    on its own ``/`` only, so an escaped ``/`` (``%2F``) stays inside one routed
    segment while *path* reads it as a separator: ``/api/crons/j1%2Fenable``
    reads as ``/api/crons/j1/enable`` here and routes as ``/api/crons/{job_id}``
    there. So an entry with an inner ``*`` refuses a path whose raw and decoded
    forms split into different segment counts.
    """
    pattern = pattern.strip()
    if not pattern:
        return False
    if pattern.startswith(EXACT_API_ENTRY_MARK):
        exact = pattern[len(EXACT_API_ENTRY_MARK) :]
        return bool(exact) and path == exact
    parts = pattern.split(_URL_PATH_SEP)
    if "*" in parts[:-1]:
        segments = path.split(_URL_PATH_SEP)
        if raw_path is not None and raw_path.count(_URL_PATH_SEP) != len(segments) - 1:
            return False
        for i, part in enumerate(parts[:-1]):
            if part == "*":
                if i >= len(segments) or not segments[i]:
                    return False
                parts[i] = segments[i]
        pattern = _URL_PATH_SEP.join(parts)
    if pattern.endswith("/*"):
        base = pattern[:-2]
        return path == base or path.startswith(base + "/")
    if pattern.endswith("*"):
        return path.startswith(pattern[:-1])
    return path == pattern or path.startswith(pattern + "/")


# Protocol-layer paths every app token implicitly needs — connection
# infrastructure, not feature-level permissions. Requiring each app to declare
# them in ``permissions.api`` adds no security value and produces silent 403
# regressions whenever a new app forgets to list them.
#
# ``/api/ws`` is safe to allow implicitly ONLY because the WS layer applies
# per-app event scope filtering (``ws_event_scope.py``): a connected app token
# receives just the events matching its ``permissions.events`` declarations, so
# connecting does not grant the full event stream. Contrast with functional
# paths like /api/chat/* or /api/spawn/* — those grant real capabilities and
# MUST stay explicitly declared.
#
# ``/api/status`` is deliberately NOT here. It has no response-level filter to
# match what event scoping does for ``/api/ws``, and ``api_status`` returns far
# more than liveness: ``owner_id_hash``, host specs (os/arch/cpu/memory), cron
# and usage stats, and the live safety-override (``yolo_*``) state. The
# connect/reconnect poll that needs it is the DASHBOARD SPA
# (``useDashboardHealthProbe``), which runs on a dashboard-user token and never
# reaches this list. An app that genuinely wants it declares it in
# ``permissions.api``, as Design Critique's manifest does.
_APP_TOKEN_IMPLICIT_ALLOW: frozenset[str] = frozenset(
    {
        # Connecting grants no events by itself: the socket records the caller's
        # manifest declarations and every frame is filtered per socket, payload AND
        # envelope, in ws_event_scope.py / DashboardState._serialize_for_client.
        "/api/ws",
    }
)


def app_token_path_allowed(app_name: str, path: str, raw_path: str | None = None) -> bool:
    """Return True if an app token for *app_name* may access *path*.

    *raw_path* is the undecoded form of *path*, as :func:`_api_pattern_matches` reads it.

    Deny-by-default (CWE-269). Only call this for app tokens (non-empty
    ``app_name``); dashboard-user tokens must bypass it entirely.
    """
    if not app_name:
        # Defensive: a caller should never pass an empty app_name here, but if
        # it does, do NOT silently grant — that would turn the gate into a
        # no-op allow. Return False; the caller's non-empty guard is primary.
        return False
    if path in _APP_TOKEN_IMPLICIT_ALLOW:
        # Audit implicit grants so every app-token path decision is in the trail.
        try:
            _sel_fn().log_api_access(
                caller=app_name,
                operation="app_scope_check",
                outcome="granted_implicit",
                source="token_auth",
                resources=path,
            )
        except Exception as exc:
            # Security-relevant audit path (CWE-269 implicit grant); a persistent
            # SEL misconfiguration must be observable, so log rather than pass.
            logger.debug(
                # Message deliberately avoids the module-name prefix: Semgrep's
                # logger-credential-disclosure heuristic fires on the substring
                # alone. The logged values are an app name, a path, and an
                # exception -- no secret material.
                "SEL audit for implicit app-scope allow %s -> %s failed: %s",
                app_name,
                path,
                exc,
            )
        return True
    # An entry the app's host-grants row holds for its owner is an exact path in the
    # app's own namespace, which the admit below lets through, so it is refused here
    # until the allowlist read has approved it. A read that fails approves none. While
    # the pin rows cannot be read, any path of that namespace could be held, so only
    # one the allowlist names passes.
    from kiro_crew.apps.builtin_host_grants import held_api_entries, in_own_namespace

    held = held_api_entries(app_name)
    if held is None:
        waiting = in_own_namespace(app_name, path) and not any(
            _api_pattern_matches(e, path, raw_path) for e in _app_api_allowlist(app_name)
        )
    else:
        matched = {e for e in held if _api_pattern_matches(e, path, raw_path)}
        waiting = bool(matched) and not matched <= set(_app_api_allowlist(app_name))
    if waiting:
        return False
    if _app_owns_path(app_name, path):
        return True
    # Notification push (RFC local notification bus, Phase 2): every app may
    # reach this single push-only endpoint — the handler independently
    # enforces app identity (from the verified token), manifest-declared
    # channels, and per-app rate limits, so the grant confers no cross-app
    # authority. Deliberately NOT /api/notifications: that path also serves
    # GET (read history) and DELETE, which app tokens must not reach.
    if path == "/api/notifications/push":
        return True
    return any(_api_pattern_matches(p, path, raw_path) for p in _app_api_allowlist(app_name))


def _scope_refusal(app_name: str, path: str) -> ScopeRefusal:
    """Word the refusal of *app_name*'s token on *path* from the cached grant facts.

    Facts stored by a different read than the allowlist entry that refused the
    path are not used: they could name an entry the owner has since approved.
    """
    with _app_perms_lock:
        allow_entry = _app_perms_cache.get(app_name)
        facts_entry = _app_grant_facts.get(app_name)
    facts = None
    if allow_entry is not None and facts_entry is not None and facts_entry[0] == allow_entry[0]:
        facts = facts_entry[1]
    if facts is None or facts.declared is None:
        pending: tuple[str, ...] = ()
        declared: bool | None = None
    else:
        pending = tuple(e for e in facts.held_back if _api_pattern_matches(e, path))
        declared = any(_api_pattern_matches(e, path) for e in facts.declared)
    return scope_refusal(
        app_name,
        facts.label if facts is not None else app_name,
        path,
        pending_approval=pending,
        declared=declared,
        enabled=facts.enabled if facts is not None else True,
        approval_delay_secs=int(_APP_PERMS_TTL),
    )


#: The separator of a URL path (never a filesystem path), as the router splits it.
_URL_PATH_SEP = "/"

#: The leading URL path segments after which the next segment names an app
#: (``_app_owns_path``).
_APP_ID_PREFIXES = (("api", "apps"), ("apps",))


def _path_names_one_app(request: web.Request) -> bool:
    """Whether the app id the router reads from *request*'s path is the one the scope check reads.

    The scope check reads the decoded path, where an escaped ``/`` is a separator.
    The router splits on the raw ``/`` only, so ``%2F`` stays inside one segment,
    and hands the handler that segment decoded: ``/api/apps/a%2F..%2Fb/config``
    reads as app ``a`` here and joins ``a/../b`` onto the apps folder there. So on
    an app path the router's app segment must be one plain name
    (``is_app_dir_name``), and the decoded path may hold no ``.`` or ``..``
    segment. Any other path is left to the scope check.
    """
    from urllib.parse import unquote

    from kiro_crew.apps.manifest_names import is_app_dir_name

    # The router's segments: the raw path split on its own separators, each decoded
    # as the router decodes ``{name}``. ``rel_url`` drops the query, and the scheme
    # and host of an absolute-form request target, which ``raw_path`` keeps.
    raw = request.rel_url.raw_path
    routed = [unquote(seg) for seg in raw.split(_URL_PATH_SEP)][1:]
    for prefix in _APP_ID_PREFIXES:
        if tuple(routed[: len(prefix)]) == prefix and len(routed) > len(prefix):
            name = routed[len(prefix)]
            if name and not is_app_dir_name(name):
                return False
            break
    else:
        return True
    decoded = request.path.replace("\\", _URL_PATH_SEP)
    return "\x00" not in decoded and not any(
        seg in (".", "..") for seg in decoded.split(_URL_PATH_SEP)
    )


def _enforce_app_scope(request: web.Request, app_name: str, path: str) -> web.Response | None:
    """Return a 403 response if an app token is out of scope, else None.

    No-op for dashboard-user tokens (empty *app_name*). On an ``/api/`` path the
    body names why the path is refused and what clears it (:mod:`app_scope_refusal`);
    any other path keeps ``_deny``'s fixed reason, as ``owner_only`` on an owner-only route.
    Every refusal carries ``Retry-After``. A repeat of the same refusal is counted into a
    summary row instead of writing its two rows (:mod:`app_token_denials`).
    """
    if not app_name:
        return None
    raw_path = request.rel_url.raw_path
    if _path_names_one_app(request) and app_token_path_allowed(app_name, path, raw_path):
        # A page or a process of the app's own uses it, so it starts now if it has not
        # since the gateway did. circular import: apps.manager imports token_auth.
        from kiro_crew.apps import boot_start

        boot_start.ask(app_name)
        return None
    # Function-local, as the imports below: not part of the token_auth facade's surface.
    from kiro_crew.dashboard import app_token_denials

    reason = "app token out of scope"
    forwarded = is_proxied_request(request)
    # An app polls a route its owner has not approved on every poll, so a streak of the
    # same refusal writes its first refusal's rows and a summary row per window counts
    # the rest (``app_token_denials``). The answer below is the same either way.
    if not app_token_denials.scope_refusal_counted(request, app_name, path, reason, forwarded):
        # SEL audit for the permission decision (matches the sibling deny paths in
        # the middleware, which log_api_access in addition to _log_auth).
        _sel_fn().log_api_access(
            caller=app_name,
            forwarded=forwarded,
            operation="app_scope_check",
            outcome="denied",
            source="token_auth",
            resources=path,
            error=reason,
        )
        _log_auth(request, app_name, "denied", f"{reason}: {path}")
    # On every refusal, first or counted, so an app that honours it polls once a minute.
    retry_after = {"Retry-After": str(app_token_denials.RETRY_AFTER_SECS)}
    if not request.path.startswith("/api/"):
        # Function-local: the token_auth facade mirrors every module-level name of its
        # owners, and this is not part of its surface.
        from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
        from kiro_crew.dashboard.crew_api_errors import is_owner_path
        from kiro_crew.dashboard.crew_api_scopes import route_key

        # Use the Public gate's own policy too, so a known caller's permission refusal
        # is never labelled as an invalid credential. The map is keyed by route pattern,
        # so a templated route is found by the pattern the path matched; a path that
        # matched no route has the pattern "" and is judged by the path alone.
        public_owner_only = (
            path in OWNER_ONLY_PUBLIC_ROUTES or route_key(request)[1] in OWNER_ONLY_PUBLIC_ROUTES
        )
        code = "owner_only" if is_owner_path(path) or public_owner_only else ""
        denied = _deny(request, "app token not permitted for this endpoint", code)
        denied.headers.update(retry_after)
        return denied
    # Imported here: ``routes_admission`` reaches the gateway's admission service.
    from kiro_crew.shared_crew.routes_admission import record_checkpoint_refusal

    if record_checkpoint_refusal(request):
        return web.json_response(
            {"error": "apps cannot use this route", "code": "app_token_not_allowed"},
            status=403,
            headers=retry_after,
        )
    refusal = _scope_refusal(app_name, path)
    return web.json_response(
        {
            "error": refusal.message,
            "code": refusal.code,
            "pending_approval": list(refusal.pending_approval),
        },
        status=403,
        # The header every middleware refusal carries (``_deny``).
        headers={"X-Auth-Required": "true", **retry_after},
    )
