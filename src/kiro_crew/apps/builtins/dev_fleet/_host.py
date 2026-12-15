"""The one place this app reaches Kiro Crew through a public surface.

Dev Fleet's Python runs in two processes: inside the gateway (its hook routes and
agent verbs) and as the backend the gateway spawns. The built-in it was ported from
imported private ``kiro_crew`` modules, and a private name moves with the wheel, so
the app is moving off them one row at a time (its repository's PORTING.md). What it already takes from
a public surface comes through this module, from two of them:

1. **The backend SDK**, ``kiro_crew.apps.backend_sdk`` (:data:`SDK`), the one host
   module this file names, read by name through ``importlib`` so a missing one never
   breaks the load of this file. Every name in :data:`SDK_NAMES` is the gateway's own
   object or a call-time delegate to the private function the gateway itself
   enforces, so a check tightened later reaches the app with the wheel. A module
   takes one with ``from ._host import <name>``, as the built-in took it from the
   private module, so a test that patches ``<module>.<name>`` still reaches that
   module's call sites. :func:`sdk` answers ``None`` for a name the gateway does not
   publish at :data:`REQUIRED_SDK_LEVEL`; :func:`require_sdk` and the import raise
   :class:`HostUnavailable` instead, so a module whose host control is missing fails
   to load, as its private import did, and never runs with a check skipped.

2. **The App Kit context** the gateway builds for this app from its own record and
   hands every hook call (``ctx``), read with ``getattr`` by :func:`seam`.
   ``gateway_hooks`` binds it (:func:`bind`) at the routes hook, the startup hook
   and each route call, so the app's gateway-side code reads its owner gate, its
   local-caller gate, its enable state, its audit writer, its scrubber, its hold
   of a checkout against removal leases, the data home and its sealed record from it,
   and asks the owner for a missing host-exec grant through it (the functions after
   :func:`seam`, each at its level in :data:`SEAM_LEVELS`).
   Nothing in the spawned backend binds one, and a gate with no context refuses.
"""

from __future__ import annotations

import contextlib
import importlib
from pathlib import Path
from typing import Any, AsyncIterator

#: The public backend SDK package, the one host module this app names.
SDK = "kiro_crew.apps.backend_sdk"

#: The App Kit seam level that publishes every name in :data:`SDK_NAMES`, every
#: keyword in :data:`SDK_KEYWORD_LEVELS`, every pod CLI form in :data:`CLI_LEVELS`,
#: every route field in :data:`ROUTE_LEVELS` and every context seam in
#: :data:`SEAM_LEVELS`. The newest is ``ctx.pods`` (79), the gateway's reads of a
#: pinned pod and the owner's sign-in mint; below it the ``service`` object of
#: ``GET /api/gateway/live-target`` (78), the route's strict git runner
#: ``run_git_isolated`` (77), ``pod down --json --expect-checkout
#: --expect-missing`` and ``pod ls --json --usage`` (76), ``pod ls --json --orphans`` and
#: ``pod up --checkout`` (73), the install's own package folder and frontend build argv
#: (``running_package_dir``, ``frontend_build_argv``) and the ``refresh=`` keyword of
#: ``node_bin_dirs`` (72), the ``git=`` keyword of the git hook-name scans (70), the
#: install's own sandbox tier (``INSTALL_SANDBOX_MODE``, 69), the app's own thread pool
#: (``blocking_pool``, 68), the
#: pull-and-build reads (``dep_sync_module_path``, ``edition_configured``,
#: ``installed_package_origin``, ``locked_console_scripts``, ``venv_not_mapped_to``, 55),
#: the backend's read of the app's sealed record (``read_sealed_record``,
#: ``SealedRecordUnreadable``, 54), the sandbox tier clamp (``stricter_sandbox_mode``,
#: 48), ``pid_identity_alive`` (27), the file, git, Node, Python child argv and sandbox
#: tier lookups (22), the no-reparse open (21), the fixed-folder git and system tool
#: lookups (``trusted_git_bin``, ``trusted_system_bin``, 18), the git hook-name scans
#: and their refusal (17), and the rest of the SDK, the sandbox preparation among it (7).
REQUIRED_SDK_LEVEL = 79

#: Keywords this app passes that the SDK published after the name they belong to, with
#: the level of each. The SDK's own ``_KEYWORD_LEVELS`` leaves out ``git`` (every tree
#: that runs git names the word) and ``refresh`` (nearly every tree names it), so they
#: are stated here.
SDK_KEYWORD_LEVELS: dict[str, int] = {"git": 70, "refresh": 72}

#: The ``kirocrew pod`` forms this app runs that an App Kit level published, with the
#: level of each. A gateway older than that answers argparse's exit 2, so the level is
#: how this app says it needs them; the SDK's tables name no CLI flag, so they are
#: stated here, as the keywords above are.
#: ``backend_present`` in ``pod status --json``, which removal reads, is level 73 too.
CLI_LEVELS: dict[str, int] = {
    "pod down --json --expect-checkout --expect-missing": 76,
    "pod ls --json --orphans": 73,
    "pod ls --json --usage": 76,
    "pod up --checkout": 73,
}

#: The fields of Kiro Crew's own routes this app reads that an App Kit level added, with
#: the level of each. A gateway older than that answers without them, so the level is how
#: this app says it needs them; like the CLI forms, they are stated here.
ROUTE_LEVELS: dict[str, int] = {"GET /api/gateway/live-target service": 78}

#: The name the gateway knows this app by, which its audit rows are attributed to.
APP_NAME = "dev-fleet"

#: The backend SDK names this app uses, each the gateway's own spelling.
SDK_NAMES: tuple[str, ...] = (
    "GitHookScanError",
    "INSTALL_SANDBOX_MODE",
    "IS_POSIX",
    "IS_WINDOWS",
    "SandboxUnavailableError",
    "SealedRecordUnreadable",
    "audit_log",
    "blocking_pool",
    "checkout_filter_reason",
    "configured_sandbox_mode",
    "dep_sync_module_path",
    "edition_configured",
    "effective_sandbox_mode",
    "find_node_tool",
    "frontend_build_argv",
    "git_hook_disable_args",
    "git_hook_disable_args_async",
    "installed_package_origin",
    "is_link_or_junction",
    "isolated_python_argv",
    "kill_and_reap",
    "locked_console_scripts",
    "node_bin_dirs",
    "open_file_no_reparse",
    "pid_identity_alive",
    "read_bytes_nofollow",
    "read_json_or",
    "read_sealed_record",
    "reap_stale_tmp_packs",
    "run_git_isolated",
    "running_package_dir",
    "sandboxed_argv_async",
    "scrub_outbound",
    "stricter_sandbox_mode",
    "trusted_git_bin",
    "trusted_system_bin",
    "venv_not_mapped_to",
)


class HostUnavailable(RuntimeError):
    """The running gateway does not provide a host control this work needs."""


# ── the backend SDK ──


def _int_level(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _sdk_module() -> Any | None:
    try:
        return importlib.import_module(SDK)
    except Exception:  # noqa: BLE001 - any import failure means "not provided"
        return None


def sdk(name: str) -> Any | None:
    """The backend SDK's *name*, or ``None`` when the gateway does not provide it.

    ``None`` also for an SDK older than :data:`REQUIRED_SDK_LEVEL`, so a name is never
    taken from a build whose other names this app cannot use. A name whose binding
    fails is not provided.
    """
    module = _sdk_module()
    if module is None or _int_level(getattr(module, "SDK_LEVEL", 0)) < REQUIRED_SDK_LEVEL:
        return None
    try:
        return getattr(module, name, None)
    except Exception:  # noqa: BLE001 - a failed lazy binding means "not provided"
        return None


def require_sdk(name: str) -> Any:
    """The backend SDK's *name*; raise :class:`HostUnavailable` when it is absent."""
    value = sdk(name)
    if value is None:
        raise HostUnavailable(
            f"this Kiro Crew does not provide {SDK}.{name} (App Kit level "
            f"{REQUIRED_SDK_LEVEL} or later is needed)"
        )
    return value


def __getattr__(attr: str) -> Any:
    if attr in SDK_NAMES:
        return require_sdk(attr)
    raise AttributeError(f"module {__name__!r} has no attribute {attr!r}")


# ── the bound hook context ──

#: The App Kit seam level that publishes each context seam this app reads, as Kiro
#: Crew's ``scripts/adoption_pin.py`` lists them (``audit``, ``scrub`` and
#: ``require_owner`` came before that list starts, and ``host_exec_granted`` and
#: ``request_host_exec_grant`` after the ``lifecycle`` seam they are read off).
SEAM_LEVELS: dict[str, int] = {
    "audit": 0,
    "scrub": 0,
    "require_owner": 1,
    "lifecycle": 2,
    "lifecycle.host_exec_granted": 26,
    "lifecycle.request_host_exec_grant": 74,
    "is_local_internal_caller": 31,
    "checkout_start_reservation": 57,
    "data_home": 26,
    "sealed_record": 54,
    "pods": 79,
}

_ctx: Any = None


def bind(ctx: Any) -> None:
    """Make *ctx* the context :func:`seam` reads, when it is this app's own.

    ``gateway_hooks`` calls it with the context the gateway hands each hook and route
    call, built from this app's record. A context named for another app, or none,
    binds nothing: every seam then answers ``None`` and each gate below refuses.
    """
    global _ctx
    try:
        own = getattr(ctx, "name", None) == APP_NAME
    except Exception:  # noqa: BLE001 - a context that cannot name its app is not this one
        own = False
    _ctx = ctx if own else None


def sdk_level(ctx: Any = None) -> int:
    """The seam level the gateway reports; 0 for a gateway that predates the field."""
    return _int_level(getattr(ctx if ctx is not None else _ctx, "sdk_level", 0))


def seam(name: str, *, level: int = REQUIRED_SDK_LEVEL) -> Any | None:
    """``ctx.<name>`` of the bound context, or ``None`` below *level*."""
    if _ctx is None or sdk_level(_ctx) < level:
        return None
    try:
        return getattr(_ctx, name, None)
    except Exception:  # noqa: BLE001 - a property that raises is a seam not provided
        return None


# ── the gateway-side seams ──


def _lifecycle_answer(method: str, level: int) -> bool:
    read = getattr(seam("lifecycle", level=level), method, None)
    if not callable(read):
        return False
    try:
        return read() is True
    except Exception:  # noqa: BLE001 - an unknown answer is not an enable
        return False


def is_enabled() -> bool:
    """``ctx.lifecycle.is_enabled()``: whether this app is installed and switched on.

    A blocking read of the app's own install record; call it through
    ``asyncio.to_thread``. ``False`` with no context bound, or when it cannot be read.
    """
    return _lifecycle_answer("is_enabled", SEAM_LEVELS["lifecycle"])


def host_exec_granted() -> bool:
    """``ctx.lifecycle.host_exec_granted()``: whether the owner's enable of this app stands.

    Read from the marker the gateway alone writes under the sealed ``host-exec-grants/``
    folder, for this app's own name and no other. A blocking stat; call it through
    ``asyncio.to_thread``. ``False`` with no context bound, or when it cannot be read.
    """
    return _lifecycle_answer("host_exec_granted", SEAM_LEVELS["lifecycle.host_exec_granted"])


async def request_host_exec_grant(
    request: Any, *, text: str, purpose: str, wait_secs: float
) -> str:
    """``ctx.lifecycle.request_host_exec_grant``: ask the owner for this app's missing grant.

    For an install that turned this app on before its host-exec grant existed. The
    gateway asks for this app's own name and no other, on one person-only card in the
    dashboard tab of *request*'s session, while the record says on and governance
    permits activating the app. It writes the grant only on an answer the card's
    shared-decision record names the owner as giving, after reading both again under
    the record lock, and writes one Security Event Log row per decision
    (``dev-fleet.host_exec_grant``). *text* is the card's question and *purpose* the
    first half of its detail line; the gateway writes the title and the rest.

    ``"granted"`` when the grant stands now; ``"asked"`` while the card waits past
    *wait_secs*; ``""`` when nobody is asked or the owner did not allow it, and with no
    context bound, below level 74 or when the seam raises. GATEWAY ONLY: awaited on the
    gateway's event loop, with the request the gateway handed this app's route.
    """
    ask = getattr(
        seam("lifecycle", level=SEAM_LEVELS["lifecycle.request_host_exec_grant"]),
        "request_host_exec_grant",
        None,
    )
    if not callable(ask):
        return ""
    try:
        answer = await ask(request, text=text, purpose=purpose, wait_secs=wait_secs)
    except Exception:  # noqa: BLE001 - an unanswered ask is no grant
        return ""
    return answer if answer in ("granted", "asked") else ""


async def require_owner(request: Any, operation: str) -> Any | None:
    """``ctx.require_owner(request, operation)``: ``None`` for the dashboard owner.

    Otherwise the host's own refusal, the one its owner-only routes answer, with the
    denial audited as ``dev-fleet.<operation>``. It refuses every app token, this app's
    own included. With no context bound everyone is refused.
    """
    gate = seam("require_owner", level=SEAM_LEVELS["require_owner"])
    if not callable(gate):
        from aiohttp import web

        return web.json_response(
            {"error": "owner authorization required", "code": "owner_only"}, status=403
        )
    return await gate(request, operation)


def is_local_internal_caller(request: Any) -> bool:
    """``ctx.is_local_internal_caller(request)``: a local Kiro Crew process, verified.

    The token middleware's own verdict (the internal secret or an agent-socket
    capability, on the unix socket or a loopback peer, never the SSM listener); the
    seam writes the denial row itself. ``False`` with no context bound.
    """
    check = seam("is_local_internal_caller", level=SEAM_LEVELS["is_local_internal_caller"])
    if not callable(check):
        return False
    try:
        return check(request) is True
    except Exception:  # noqa: BLE001 - an unanswered check is no verified caller
        return False


def audit(operation: str, outcome: str, *, resources: str = "", error: str = "") -> None:
    """One security event log row, ``ctx.audit.record``'s: never raises.

    The writer attributes the row itself: caller ``app:dev-fleet``, operation
    ``dev-fleet.<operation>``, source ``app``. With no context bound, the backend SDK's
    ``audit_log`` for this app writes the same row.
    """
    record = getattr(seam("audit", level=SEAM_LEVELS["audit"]), "record", None)
    try:
        if not callable(record):
            record = require_sdk("audit_log")(APP_NAME).record
        record(operation, outcome, resources=resources, error=error)
    except Exception:  # noqa: BLE001 - auditing must not change the outcome it records
        pass


def scrub(text: str) -> str:
    """*text* through the gateway's outbound pass, ``ctx.scrub.outbound(text).text``.

    The two baseline passes (credentials, exfiltration URLs), then the active policy's
    own patterns (an edition companion's included), then each link the dashboard would
    hold back replaced whole. With no context bound, the backend SDK's
    ``scrub_outbound``, the same pass. A host whose policy cannot compose raises, so
    nothing unscrubbed is answered.
    """
    outbound = getattr(seam("scrub", level=SEAM_LEVELS["scrub"]), "outbound", None)
    if not callable(outbound):
        outbound = require_sdk("scrub_outbound")
    return outbound(text).text


@contextlib.asynccontextmanager
async def checkout_start_reservation(path: str) -> AsyncIterator[bool]:
    """``ctx.checkout_start_reservation(path)``: hold *path* against removal leases.

    Yields whether a start from the checkout may go ahead. The gateway reads this app's
    approved exact entry ``=/api/gateway/live-target/removal-lease`` on each call,
    refuses while a removal lease names *path*, and otherwise records the start in its
    lease registry until the block exits, so a removal lease on the checkout is refused
    meanwhile; it writes one Security Event Log row per call. Yields ``False`` with no
    context bound.
    """
    hold = seam("checkout_start_reservation", level=SEAM_LEVELS["checkout_start_reservation"])
    if not callable(hold):
        yield False
        return
    async with hold(path) as reserved:
        yield reserved is True


def data_home() -> Path:
    """Kiro Crew's data home: ``ctx.data_home``, read at each call.

    In the spawned backend, which binds no context, the ``KIROCREW_HOME`` the gateway's
    spawn sets to that same folder (``_vendored._data_home``, Kiro Crew's own
    ``config_dir``). Resolving the home can
    raise; callers that must not, catch it.
    """
    home = seam("data_home", level=SEAM_LEVELS["data_home"])
    if home is not None:
        return Path(home)
    from kiro_crew.apps.builtins.dev_fleet._vendored import _data_home

    return _data_home()


def read_record() -> dict[str, Any] | None:
    """This app's sealed record: ``ctx.sealed_record.read()``, or ``None`` when it has none.

    In the spawned backend, which binds no context, the backend SDK's
    ``read_sealed_record()``, for the app the gateway named when it spawned it. A record
    that exists and cannot be read as one (a link, a hardlinked or non-regular file,
    over 64 KiB, not a JSON object) raises the SDK's ``SealedRecordUnreadable``; a
    process no gateway named raises ``LookupError``. Blocking: call it off the loop.
    """
    read = getattr(seam("sealed_record", level=SEAM_LEVELS["sealed_record"]), "read", None)
    if not callable(read):
        read = require_sdk("read_sealed_record")
    return read()


def write_record(record: dict[str, Any]) -> None:
    """Replace this app's sealed record with *record*: ``ctx.sealed_record.write(record)``.

    GATEWAY ONLY. The gateway names the record after this app, writes it whole without
    following a link and writes one Security Event Log row per call
    (``dev-fleet.sealed_record.write``), the ``allowed`` one before the record is
    published, so a write whose row cannot be recorded raises ``OSError`` and does not
    land. With no context bound, as in the spawned backend, whose sandbox seals the
    folder read-only, it raises ``PermissionError`` and writes nothing. Blocking: call
    it off the loop.
    """
    write = getattr(seam("sealed_record", level=SEAM_LEVELS["sealed_record"]), "write", None)
    if not callable(write):
        raise PermissionError("only the gateway writes this app's sealed record")
    write(record)


def pods() -> Any | None:
    """``ctx.pods``: the gateway's reads of a pinned pod and the owner's sign-in mint.

    ``None`` with no context bound (the spawned backend), on a gateway below level 79,
    or when the manifest does not declare ``permissions.pods``. The seam checks the
    declaration, the owner's approval and the enable on every call, and raises its
    ``Refused`` or ``Failed`` class (``pods_seam`` reads them).
    """
    return seam("pods", level=SEAM_LEVELS["pods"])
