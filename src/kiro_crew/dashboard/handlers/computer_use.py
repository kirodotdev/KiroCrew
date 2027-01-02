"""Computer-use REST API — Settings → Computer Use, plus the loopback legs.

Four endpoints, two very different trust models:

``GET  /api/computer-use/config``  browser-called, cookie-authed
``PUT  /api/computer-use/config``  browser-called, cookie-authed
``POST /api/computer-use/invoke``  MACHINE-only (loopback + ``X-Internal-Secret``)
``POST /api/computer-use/frame``   MACHINE-only (loopback), live-view frame ingress

The config pair is the operator's own out-of-band control surface. It reports the
keystone primary enable, the ``config.json`` budget knobs, the ADVISORY macOS
permission rows, the read-only built-in denylist, and a governance summary; the
PUT writes the enable to the KEYSTONE and the budgets to ``config.json``. Because
this handler is the ONLY writer of the primary enable, and because it does not
route through the agent tool gate, it is what makes "the agent cannot turn its own
desktop automation on" true.

``POST /api/computer-use/invoke`` is the other half of the thin-shim architecture:
the ``kirocrew-computer`` stdio MCP process does no accessibility work and no
governance evaluation — it resolves its session identity strictly and forwards
here, so the authoritative fail-CLOSED gate, all native work and all SEL auditing
happen in the gateway. It is registered in ``server._STRICT_INTERNAL_API_PATHS``
(loopback + secret, no cookie fall-through) because no browser ever calls it.

``POST /api/computer-use/frame`` is the live-view frame ingress. It carries
NO new capture: the capture layer relays the JPEG it already encoded for the
model, and this handler only rebroadcasts it over the existing websocket. The
three suppressions that make a pixel egress path acceptable (an unattributable
capture, a window holding a secure field, and a withheld screenshot channel) are
all enforced BEFORE the POST, in
``computer_use/screencast.py`` — this handler's own job is the loopback gate, the
field bounds, and the OWNER-only rebroadcast. See :func:`api_computer_use_frame`.

Blocking work is offloaded: the keystone/config reads and the governance profile
walk touch the filesystem, the permission probe SPAWNS
``python -m kiro_crew.computer_use.permission_probe`` rather than calling ctypes
in-process (a ctypes fault is not catchable in Python and would take the whole
gateway down with it: every chat session, the cron scheduler, the Slack socket),
and the dispatch itself performs accessibility calls that block for tens of
milliseconds.
None of it may run on the event loop.

Two DIFFERENT pools, and the split matters: the config reads/writes use the default
executor (short, bounded filesystem work), while the dispatch uses computer use's own
bounded pool, because a hung target application holds a worker until it answers. See
:func:`_dispatch_off_loop`.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.computer_use import enable_state
from kiro_crew.computer_use import overlay as cursor_overlay
from kiro_crew.computer_use.dispatch_pool import run_dispatch
from kiro_crew.computer_use.live_source import driving
from kiro_crew.computer_use.responsible import KEY_RESPONSIBLE, ResponsibleApp, from_wire
from kiro_crew.computer_use.screencast import (
    COMPUTER_USE_FRAME_EVENT,
    build_frame_payload,
    frame_scope,
)
from kiro_crew.computer_use.types import (
    MAX_SCREENSHOT_MAX_PX,
    MAX_TEXT_LIMIT,
    MAX_TREE_DEPTH_LIMIT,
    MAX_TREE_NODES_LIMIT,
    MIN_SCREENSHOT_MAX_PX,
    PERMISSION_UNKNOWN,
    PERMISSION_UNSUPPORTED,
    PLATFORM_FAKE,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    STATE_KEY_ALLOWED_APPS,
    STATE_KEY_DESKTOP_AGENT_SCREENSHOTS,
    STATE_KEY_ENABLED,
    STATE_KEY_EXTRA_DENIED_APPS,
    STATE_KEY_KEEP_SCREEN_AWAKE,
    STATE_KEY_VIRTUAL_DESKTOP,
    PolicyConfig,
    PolicyStateError,
)
from kiro_crew.config import loosening_provenance
from kiro_crew.config.loader import (
    PendingEditBlocksSave,
    computer_use_state_path,
    overlay_pins,
    read_endorsed_config_text,
)
from kiro_crew.config.sections import COMPUTER_USE_LIVE_MAX_FPS_CHOICES
from kiro_crew.dashboard import computer_use_live_runs
from kiro_crew.dashboard.session_key_match import session_key_mismatch
from kiro_crew.edition_locks import LOCKED_BY_POLICY
from kiro_crew.subagent_persistence import SUBAGENT_CONVERSATION_PREFIX

logger = logging.getLogger(__name__)

# ── SEL operation names ──
# One prefix so the audit trail can be filtered to this surface with one glob.
OP_CONFIG_SAVE = "computer_use.config_save"
OP_INVOKE = "computer_use.invoke"
OP_FRAME = "computer_use.frame"

# The permission probe is a short-lived child running the module named below under
# the gateway's own interpreter. Fixed argv, no shell, no agent-steerable input. Not
# ``kirocrew computer doctor --json``: starting the whole CLI alone can outlast the
# timeout below. See the module's docstring.
PERMISSION_PROBE_MODULE = "kiro_crew.computer_use.permission_probe"
# Seconds to wait for it. The child imports the driver seam and makes two framework
# calls; anything slower means a stalled TCC daemon, and the Settings page must
# render regardless: the rows are advisory, so "unknown" is a fine answer and far
# better than a hung request.
PROBE_TIMEOUT_SECS = 5.0

#: Platforms whose driver has a permission probe worth spawning a child for.
#: Membership rather than an inequality, so a platform that gains a driver opts IN
#: explicitly: an ``!= PLATFORM_MACOS`` test silently answered "unsupported" for
#: Windows after its driver shipped, making ``WindowsBackend.probe_permissions``
#: unreachable while the CLI's own ``doctor`` reported it fine. ``PLATFORM_FAKE`` is
#: included so the suite's fake backend exercises this path rather than the
#: short-circuit.
_PROBEABLE_PLATFORMS: frozenset[str] = frozenset({PLATFORM_MACOS, PLATFORM_WINDOWS, PLATFORM_FAKE})

# Body caps for the PUT. The app lists are operator-authored patterns; the caps
# exist so a malformed or hostile request cannot make the keystone unbounded.
MAX_APP_PATTERNS = 64
MAX_APP_PATTERN_LEN = 256

# Keystone keys the PUT accepts as pattern lists.
_APP_LIST_KEYS = (STATE_KEY_ALLOWED_APPS, STATE_KEY_EXTRA_DENIED_APPS)

# Budget knobs the PUT accepts, with their ``(min, max)`` bound. Mirrors the
# ceilings in ``computer_use.types`` (which the config loader re-clamps at load,
# so this is defense in depth rather than the only bound).
_INT_LIMITS: dict[str, tuple[int, int]] = {
    "max_tree_nodes": (1, MAX_TREE_NODES_LIMIT),
    "max_tree_depth": (1, MAX_TREE_DEPTH_LIMIT),
    "text_limit": (1, MAX_TEXT_LIMIT),
    "screenshot_max_px": (MIN_SCREENSHOT_MAX_PX, MAX_SCREENSHOT_MAX_PX),
    "screenshot_jpeg_quality": (1, 100),
}
_BOOL_KEYS = ("attach_screenshot", "cursor_motion")
#: The nested ``live`` object the PUT accepts, and the keys it may hold.
_LIVE_KEY = "live"
_LIVE_KEYS = frozenset({"enabled", "max_fps"})


ERR_STATE_CORRUPT = "computer-use settings could not be updated because a settings file is corrupt"
ERR_DISPATCH_FAILED = "Error: computer use failed unexpectedly"


class StateCorruptError(Exception):
    """A settings file exists but is unreadable/not-a-dict — refuse to mutate it.

    Mirrors ``handlers/security_audit.py::ConfigCorruptError``, for the same reason: a
    mutation that read a corrupt keystone as ``{}`` and wrote it back would
    silently reset the operator's allow-list and blocked-app additions, and one
    that read a corrupt ``config.json`` as ``{}`` would replace the user's entire
    configuration with six computer-use keys. The READ path stays fail-soft (a
    corrupt keystone renders as disabled, which is the safe interpretation); only
    the WRITE path refuses.
    """


def _sel():
    """Late-binding ``sel()`` for test monkeypatch compatibility.

    The function-local import is the deliberate circular-import exception every sibling
    handler uses (``core_security.py``, ``sessions_parts/app_scope.py``, ``files.py``,
    ``cron_shared.py``, ``memory.py``, ``agents.py``, ``hooks_scripts.py``,
    ``prompts_caller_gates.py``): this module is
    imported BY ``handlers/__init__``, so a top-level ``from .. import sel`` would
    be a cycle. Resolving the package attribute per call is also what lets a test
    monkeypatch ``handlers.sel`` and have it take effect here.
    """
    import kiro_crew.dashboard.handlers as _pkg  # noqa: F811 — circular import

    return _pkg.sel()


def _audit(
    request: web.Request,
    *,
    operation: str,
    outcome: str,
    resources: str = "",
    error: str = "",
) -> None:
    """Best-effort SEL audit; a logging failure never breaks the request."""
    try:
        _sel().log_api_access(
            caller=request.get("user", "dashboard"),
            operation=operation,
            outcome=outcome,
            source="dashboard",
            resources=resources,
            error=error,
        )
    except Exception:
        logger.warning("SEL logging failed for %s", operation, exc_info=True)


async def _off_loop(fn):
    """Run a blocking (filesystem / governance-resolution) callable in a thread.

    Same rationale as ``handlers/security_audit.py::_run_off_loop``: reading the
    keystone and resolving governance profiles both walk the filesystem, and a
    slow or stalled FS must not freeze the gateway's sole event loop.

    The DEFAULT executor is correct for these: they are short, bounded filesystem
    reads and atomic writes. The dispatch leg is NOT one of them — see
    :func:`_dispatch_off_loop`.
    """
    return await asyncio.get_running_loop().run_in_executor(None, fn)


async def _dispatch_off_loop(fn, refuse):
    """Run the blocking computer-use dispatch on computer use's own bounded pool.

    Deliberately NOT :func:`_off_loop`. A dispatch calls into ANOTHER process, and
    a hung target application holds the worker until it answers. On the default
    pool a few wedged desktop calls would starve every other
    ``run_in_executor(None, ...)`` user in the gateway and the event loop's own
    ``getaddrinfo``. On ``executors.subprocess_executor`` they would starve the
    gateway's teardown: the last chat save, the audit and log flushes before exit,
    and every process kill on Windows. See
    :mod:`kiro_crew.computer_use.dispatch_pool`.

    Matches ``computer_use.tools.dispatch``, which offloads onto the same pool for
    the same reason; this handler cannot simply call that coroutine because it
    would then pay two executor hops per request. Both go through
    :func:`~kiro_crew.computer_use.dispatch_pool.run_dispatch`, so a call that has
    not started when the gateway begins to stop answers ``refuse()`` instead, and the
    stop waits only for the calls already running.
    """
    return await run_dispatch(fn, refuse)


# ── Permission probe (out-of-process, ADVISORY) ──


def _permission_block(state: str) -> dict[str, Any]:
    """A uniform permission block with both grants reported as *state*.

    ``unknown`` (rather than ``missing``) is the degrade value: the rows are
    advisory, and telling a user a grant is missing when we merely failed to ask
    would send them to System Settings for nothing. ``responsible_hint`` stays in
    the block, always empty: the responsible app is ``responsible``, a kind and a
    name the page renders in the reader's language.
    """
    return {
        "accessibility": state,
        "screen_recording": state,
        KEY_RESPONSIBLE: ResponsibleApp().as_dict(),
        "responsible_hint": "",
    }


def _normalize_permissions(raw: object) -> dict[str, Any]:
    """Coerce the probe child's JSON into the payload's permission block.

    Tolerant by construction: the probe is a separate process whose exact output
    shape must not be a hard dependency of the Settings page rendering. Accepts
    either a top-level object or one nested under ``permissions``; anything
    unexpected degrades to ``unknown``. The responsible app is re-checked against
    the closed kind set and its name cleaned and capped here too, because this is
    where the child's output becomes the page's.
    """
    if not isinstance(raw, dict):
        return _permission_block(PERMISSION_UNKNOWN)
    nested = raw.get("permissions")
    block = nested if isinstance(nested, dict) else raw
    out = _permission_block(PERMISSION_UNKNOWN)
    for key in ("accessibility", "screen_recording"):
        value = block.get(key)
        if isinstance(value, str) and value:
            out[key] = value
    out[KEY_RESPONSIBLE] = from_wire(block.get(KEY_RESPONSIBLE)).as_dict()
    return out


async def _probe_permissions(platform_id: str) -> dict[str, Any]:
    """Probe the platform's capture/automation permissions OUT OF PROCESS.

    Spawns ``python -m kiro_crew.computer_use.permission_probe`` instead of calling
    the frameworks here, and that is the whole point: a missing ctypes ``argtypes``
    is a SIGSEGV, not an exception, and in the gateway that
    would take down every chat session, the cron scheduler, the Slack socket and
    the dashboard WebSocket at once. In a short-lived child the blast radius is a
    permission row that reads ``unknown``. The argument applies with MORE force to
    the Windows driver, whose whole surface is manual COM vtable dispatch.

    The child is that module and not ``kirocrew computer doctor --json``, although
    both ask the same ``probe_permissions``: the CLI's own start-up, plus the
    doctor's agent-spec projection, can take longer than :data:`PROBE_TIMEOUT_SECS`
    on a busy host, and a timed-out probe reads ``unknown`` on a host that holds
    both grants.

    Runs for every platform that has a DRIVER, asking the backend rather than naming
    an OS — the same seam ``_payload`` reads. Gating this on macOS made
    ``WindowsBackend.probe_permissions`` unreachable from the surface it was written
    for, so ``kirocrew computer doctor --json`` reported ``accessibility=granted``
    while the API reported ``unsupported`` for the same host. A platform with no
    driver still short-circuits: there is nothing to probe and nothing to spawn.

    Never raises — every failure degrades to ``unknown``, because these rows are
    ADVISORY and must never gate the feature: macOS attributes a TCC grant to the
    RESPONSIBLE PARENT of the process tree, so a probe can honestly report
    ``missing`` while a full-fidelity capture succeeds.
    """
    if platform_id not in _PROBEABLE_PLATFORMS:
        return _permission_block(PERMISSION_UNSUPPORTED)

    # The gateway's own interpreter, so the probe runs the SAME install as the
    # gateway with no PATH lookup; ``-P`` keeps the spawn directory off
    # ``sys.path`` so nothing there can shadow the module.
    argv = platform_compat.isolated_python_argv("-P", "-m", PERMISSION_PROBE_MODULE)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=PROBE_TIMEOUT_SECS)
    except asyncio.CancelledError:
        # A torn-down request must not leave the probe running with no owner.
        if proc is not None:
            await platform_compat.kill_and_reap(proc)
        raise
    except (asyncio.TimeoutError, TimeoutError):
        # BOTH, deliberately. On Python 3.11+ these are the same class, but on 3.10
        # — which CI still gates on — ``asyncio.TimeoutError`` is a distinct class
        # that does NOT inherit from the builtin. Catching only one let a timeout
        # fall through to the generic ``except Exception`` below, which returns the
        # same degraded block but SKIPS THE KILL, leaking one stalled child per
        # Settings poll.
        # Kill the child before giving up: leaving a stalled probe running would
        # accumulate one process per Settings poll (on a supported Mac the panel
        # polls every 5s while a grant is missing or unknown, and a timeout is
        # exactly what reads unknown).
        logger.debug("computer-use permission probe timed out after %ss", PROBE_TIMEOUT_SECS)
        if proc is not None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
        return _permission_block(PERMISSION_UNKNOWN)
    except Exception:
        logger.debug("computer-use permission probe could not run", exc_info=True)
        return _permission_block(PERMISSION_UNKNOWN)
    if proc.returncode != 0:
        return _permission_block(PERMISSION_UNKNOWN)
    try:
        return _normalize_permissions(json.loads(stdout.decode("utf-8", errors="replace")))
    except Exception:
        logger.debug("computer-use permission probe returned unparseable JSON", exc_info=True)
        return _permission_block(PERMISSION_UNKNOWN)


def _read_state_strict() -> dict:
    """Read the keystone for a MUTATION: raise on corrupt, ``{}`` when absent."""
    try:
        # Mutate what load_state enforces, not a tampered file: where the namespace
        # sandbox seals this keystone, a direct in-sandbox rewrite or delete reads as
        # the gateway-endorsed copy, so this save cannot re-endorse it.
        raw = loosening_provenance.reconciled_bytes(
            loosening_provenance.LEAF_COMPUTER_USE, computer_use_state_path()
        )
    except OSError as exc:
        raise StateCorruptError(str(exc)) from exc
    if raw is None:
        return {}
    try:
        loaded = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise StateCorruptError(f"computer_use.json is not valid JSON: {exc}") from exc
    if not isinstance(loaded, dict):
        raise StateCorruptError("computer_use.json top level is not a JSON object")
    return loaded


def _snapshot() -> dict[str, Any]:
    """Build everything in the GET payload except the permission block.

    Synchronous (keystone read + config load + governance profile walk) — callers
    offload it. The permission block is spliced in by the handler because it needs
    an out-of-process probe.
    """
    from kiro_crew.computer_use.backend import get_shared_backend, platform_id_for_current_os
    from kiro_crew.config.loader import KiroCrewConfig

    state = enable_state.load_state()
    locked = enable_state.locked_by_policy()
    # A malformed ``allowed_apps`` raises by DESIGN on the action path — refusing is
    # the safe direction for a value that was clearly meant to narrow something.
    # Here, on the READ path, it must not: letting it escape turned the Settings GET
    # into an HTTP 500, so a hand-edited keystone made the only UI that can repair it
    # unreachable. The page has to render precisely BECAUSE the file is broken.
    #
    # The empty allow-list this falls back to is not a silent widening: it is what
    # the panel DISPLAYS, never what a check consults. Every dispatch still calls
    # ``load_policy_config`` itself and still refuses on the same malformed value, so
    # the ceiling is unchanged — only its rendering degrades. ``policy_error`` is
    # published so the panel can say so rather than showing a confidently empty list.
    policy_error = ""
    try:
        policy_cfg = enable_state.load_policy_config(state)
    except PolicyStateError as exc:
        policy_cfg = PolicyConfig()
        policy_error = str(exc)
        logger.warning("computer-use keystone policy is malformed: %s", exc)
    limits = KiroCrewConfig.load().computer_use
    platform_id = platform_id_for_current_os()

    # ``status()`` is the driver's own answer, which is strictly better than the
    # platform id: a macOS host whose frameworks failed to load reports
    # unsupported WITH the reason. Never fatal — a driver that cannot even be
    # constructed still has to render a Settings row explaining why.
    supported = False
    reason = ""
    try:
        status = get_shared_backend().status()
        supported = bool(status.supported)
        reason = status.reason
        platform_id = status.platform_id or platform_id
    except Exception:
        logger.debug("computer-use backend status unavailable", exc_info=True)
        reason = "the computer-use driver could not be loaded on this host"

    return {
        "enabled": enable_state.is_enabled(state),
        "locked_by_policy": locked,
        # No policy term can lift the lock, so the page names the edition instead.
        "locked_by_edition": locked and enable_state.locked_by_edition(),
        "supported": supported,
        "platform": platform_id,
        "reason": reason,
        "max_tree_nodes": limits.max_tree_nodes,
        "max_tree_depth": limits.max_tree_depth,
        "text_limit": limits.text_limit,
        "attach_screenshot": limits.attach_screenshot,
        "screenshot_max_px": limits.screenshot_max_px,
        "screenshot_jpeg_quality": limits.screenshot_jpeg_quality,
        # Cursor Motion: purely visual, drawn on macOS and Windows, and reported
        # with ``cursor_motion_supported`` so the panel can hide the row rather than
        # offer a toggle that draws nothing on this platform.
        "cursor_motion": limits.cursor_motion,
        "cursor_motion_supported": platform_id in (PLATFORM_MACOS, PLATFORM_WINDOWS),
        # The owner's live view of the driven window: a display preference in
        # ``config.json``, never an enable (``ComputerUseLiveConfig``).
        "live": {
            "enabled": limits.live.enabled,
            "max_fps": limits.live.max_fps,
            "max_fps_choices": list(COMPUTER_USE_LIVE_MAX_FPS_CHOICES),
        },
        "keep_screen_awake": enable_state.keep_screen_awake(state),
        # A policy that pins ``capabilities.keep_screen_awake`` off: the toggle is
        # shown locked and the PUT refuses turning it on.
        "keep_screen_awake_locked_by_policy": enable_state.keep_screen_awake_locked_by_policy(),
        # The desktop agent's screenshot switch: off unless the keystone holds a
        # literal ``true``.
        "desktop_agent_screenshots": enable_state.desktop_agent_screenshots(state),
        "allowed_apps": list(policy_cfg.allowed_apps),
        "extra_denied_apps": list(policy_cfg.extra_denied_apps),
        # Non-empty ONLY when the keystone's policy could not be parsed. The lists
        # above are then empty because they could not be read — not because the
        # operator set no restriction — and the panel must be able to tell the two
        # apart rather than presenting a confidently empty allow-list.
        "policy_error": policy_error,
        # ``locked_by_policy`` and ``keep_screen_awake_locked_by_policy`` above are
        # the only governance fields: the on/off ``capabilities.computer_use`` and
        # ``capabilities.keep_screen_awake`` rows. Nothing finer is governed, so
        # there is nothing else to grey out.
        # The write boundary that DOES hold is the app-token gate on the PUT (an app
        # token can never write the keystone); see ``api_computer_use_config_save``.
        # Ceilings, so the panel's number inputs bound themselves from the server
        # rather than re-spelling the limits in TypeScript.
        "limits": {key: [low, high] for key, (low, high) in _INT_LIMITS.items()},
    }


# ── Writes ──


def _coerce_app_patterns(raw: object) -> "list[str] | None":
    """Validate an operator-supplied app pattern list, or ``None`` when invalid.

    Patterns are lowercased and de-duplicated (the policy matcher casefolds
    anyway, so storing mixed case would only make the file's meaning less
    obvious). A non-list, an over-long list, a non-string entry or an over-long
    entry is REJECTED rather than silently filtered: this list narrows a security
    decision, and a request whose meaning we had to guess at should fail loudly.
    """
    if not isinstance(raw, list) or len(raw) > MAX_APP_PATTERNS:
        return None
    out: list[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            return None
        cleaned = entry.strip().lower()
        if len(cleaned) > MAX_APP_PATTERN_LEN:
            return None
        if cleaned and cleaned not in out:
            out.append(cleaned)
    return out


#: Why the PUT and a reviewed hand edit refuse the private desktop's switch.
ERR_VIRTUAL_DESKTOP_READ_ONLY = (
    "virtual_desktop is set only by Start and Stop for the private desktop "
    "in Settings > Computer Use"
)


class KeystoneFieldRefused(Exception):
    """A keystone field the PUT would refuse: ``(resource, error, code, status)``."""

    def __init__(self, resource: str, error: str, code: str, status: int = 400) -> None:
        super().__init__(error)
        self.resource, self.error, self.code, self.status = resource, error, code, status


def keystone_patch(body: dict) -> dict[str, Any]:
    """The keystone fields of *body*, validated as the PUT stores them. Synchronous.

    The one validation of ``enabled`` / ``keep_screen_awake`` /
    ``desktop_agent_screenshots`` / ``allowed_apps`` / ``extra_denied_apps``:
    the PUT runs it on its body, and the Settings review of a hand-edited
    ``computer_use.json`` (Settings > Security) runs it on the edited keys, so an
    edit cannot store what the PUT refuses. Raises :class:`KeystoneFieldRefused`.

    ``virtual_desktop`` is refused in any value: the private desktop's Start and Stop
    setup actions are its only writers, and the read-modify-write keeps it.
    """
    if STATE_KEY_VIRTUAL_DESKTOP in body:
        raise KeystoneFieldRefused(
            f"{STATE_KEY_VIRTUAL_DESKTOP}=read_only",
            ERR_VIRTUAL_DESKTOP_READ_ONLY,
            "virtual_desktop_read_only",
        )
    patch: dict[str, Any] = {}
    if "enabled" in body:
        if not isinstance(body["enabled"], bool):
            raise KeystoneFieldRefused(
                "enabled=bad_type", "enabled must be a boolean", "invalid_field_type"
            )
        if body["enabled"] and enable_state.locked_by_policy(audit_tool="computer_use_enable"):
            raise KeystoneFieldRefused("enabled=locked", LOCKED_BY_POLICY, "locked_by_policy", 409)
        patch[STATE_KEY_ENABLED] = body["enabled"]
    if STATE_KEY_KEEP_SCREEN_AWAKE in body:
        if not isinstance(body[STATE_KEY_KEEP_SCREEN_AWAKE], bool):
            raise KeystoneFieldRefused(
                f"{STATE_KEY_KEEP_SCREEN_AWAKE}=bad_type",
                f"{STATE_KEY_KEEP_SCREEN_AWAKE} must be a boolean",
                "invalid_field_type",
            )
        if body[STATE_KEY_KEEP_SCREEN_AWAKE] and enable_state.keep_screen_awake_locked_by_policy(
            audit_tool="computer_use_keep_screen_awake"
        ):
            raise KeystoneFieldRefused(
                f"{STATE_KEY_KEEP_SCREEN_AWAKE}=locked", LOCKED_BY_POLICY, "locked_by_policy", 409
            )
        patch[STATE_KEY_KEEP_SCREEN_AWAKE] = body[STATE_KEY_KEEP_SCREEN_AWAKE]
    if STATE_KEY_DESKTOP_AGENT_SCREENSHOTS in body:
        # A JSON bool only: the reader honours a literal ``true``, so a string or a
        # number stored here would read as off while the panel showed it on.
        if not isinstance(body[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS], bool):
            raise KeystoneFieldRefused(
                f"{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS}=bad_type",
                f"{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS} must be a boolean",
                "invalid_field_type",
            )
        patch[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS] = body[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS]
    for key in _APP_LIST_KEYS:
        if key not in body:
            continue
        patterns = _coerce_app_patterns(body[key])
        if patterns is None:
            raise KeystoneFieldRefused(
                f"{key}=invalid",
                f"{key} must be a list of at most {MAX_APP_PATTERNS} strings, "
                f"each at most {MAX_APP_PATTERN_LEN} characters",
                "invalid_app_patterns",
            )
        patch[key] = patterns
    return patch


def _read_config_strict() -> dict:
    """Read ``config.json`` for a MUTATION: raise on corrupt, ``{}`` when absent.

    Factored out of :func:`_write_limits` so the preflight and the write share ONE
    definition of "usable". A second, hand-copied validation would be free to drift
    and would then either block a good save or let a bad one through.
    """
    from kiro_crew.config.loader import config_path

    path: Path = config_path()
    try:
        # The precheck sees what update_config_locked's read will: the load's view,
        # with no exists() check first, so a deleted file serves its endorsed copy.
        data = json.loads(read_endorsed_config_text(path))
    except FileNotFoundError:
        return {}  # neither the file nor an endorsed copy
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise StateCorruptError(f"config.json is not readable as a JSON object: {exc}") from exc
    if not isinstance(data, dict):
        raise StateCorruptError("config.json top level is not a JSON object")
    return data


def _assert_writable() -> None:
    """Raise ``StateCorruptError`` if either settings file is unusable. Synchronous.

    A read-only precheck used when one request mutates BOTH the keystone and
    ``config.json``: it reproduces exactly the validation the two writers perform,
    so the pair either both proceed or neither does. Called with the config lock
    held, so nothing can corrupt a file between this check and the writes.

    It is not a transaction — two separate files cannot be updated atomically
    without a rewrite of both writers — but it removes the only failure the writes
    realistically have, which is a file that cannot be parsed.

    A file pending owner review refuses here too, before either writer runs, so a
    refused mixed save never leaves the limits half applied.
    """
    from kiro_crew.config.loader import config_path

    for path in (computer_use_state_path(), config_path()):
        loosening_provenance.refuse_save_if_pending(loosening_provenance.leaf_for(path))
    _read_state_strict()
    _read_config_strict()


def _write_state(patch: dict[str, Any]) -> None:
    """Read-modify-write the keystone atomically, owner-only. Synchronous.

    Raises :class:`StateCorruptError` rather than clobbering a
    populated-but-unparseable ceiling file — resetting an operator's allow-list to
    defaults because we could not parse it would be a silent security downgrade.
    """
    # Before the read: a stale endorsed copy must not be published over an Apply.
    loosening_provenance.refuse_save_if_pending(loosening_provenance.LEAF_COMPUTER_USE)
    state = _read_state_strict()
    state.update(patch)
    enable_state.save_state(state)


def _write_limits(patch: dict[str, Any]) -> None:
    """Merge *patch* into ``config.json``'s ``computer_use`` section. Synchronous.

    Read-modify-write on the raw JSON (not ``KiroCrewConfig.to_dict()``) so an
    unrelated hand-edited or edition-contributed section is never rewritten by a
    limits change. The caller holds the in-process config lock; the write itself
    goes through ``update_config_locked``, which holds the ``config.json.lock``
    sidecar across the whole read-modify-write, so another process's locked
    config write can neither land inside this one nor be reverted by it.
    An unreadable file still raises :class:`StateCorruptError`.
    """
    from kiro_crew.config.loader import ConfigReadError, config_path, update_config_locked

    def _merge(data: dict) -> dict:
        section = data.get("computer_use")
        if not isinstance(section, dict):
            section = {}
        flat = {key: value for key, value in patch.items() if key != _LIVE_KEY}
        section.update(flat)
        if _LIVE_KEY in patch:
            # Merged key by key, so saving the frame rate keeps the stored switch.
            live = section.get(_LIVE_KEY)
            section[_LIVE_KEY] = {**(live if isinstance(live, dict) else {}), **patch[_LIVE_KEY]}
        data["computer_use"] = section
        return data

    try:
        update_config_locked(config_path(), mutate=_merge)
    except ConfigReadError as exc:
        raise StateCorruptError(f"config.json is not readable as a JSON object: {exc}") from exc


def _live_patch(raw: object) -> "tuple[dict[str, Any], str | None]":
    """The ``computer_use.live`` keys *raw* sets, or the audit resource that refuses it.

    Strict like the flat keys: ``enabled`` must be a real bool and ``max_fps`` one of
    the choices, never a bool. An unknown key or an empty object is refused rather
    than ignored, so a typo cannot read as a save.
    """
    if not isinstance(raw, dict) or not raw or not set(raw) <= _LIVE_KEYS:
        return {}, "live=bad_shape"
    if "enabled" in raw and not isinstance(raw["enabled"], bool):
        return {}, "live.enabled=bad_type"
    if "max_fps" in raw:
        value = raw["max_fps"]
        if not isinstance(value, int) or isinstance(value, bool):
            return {}, "live.max_fps=bad_type"
        if value not in COMPUTER_USE_LIVE_MAX_FPS_CHOICES:
            return {}, "live.max_fps=bad_value"
    return dict(raw), None


async def _full_payload() -> dict[str, Any]:
    """The GET payload: the offloaded snapshot plus the out-of-process probe."""
    payload = await _off_loop(_snapshot)
    payload["permissions"] = await _probe_permissions(str(payload.get("platform", "")))
    return payload


# ── GET ──


async def api_computer_use_config_get(request: web.Request) -> web.Response:
    """GET /api/computer-use/config — full Settings snapshot (read, no audit)."""
    return web.json_response(await _full_payload())


# ── PUT ──


async def _refresh_app_agents(state: Any) -> None:
    """Rewrite every enabled app's agent configs after an enable flip. Never raises.

    App agents copy the same gated ``kirocrew-computer`` entry as the host spec. Each
    app is rewritten under its ``app_lifecycle_lock``, so an update, disable or
    uninstall in flight is never interleaved, and outside the config lock, which is
    taken inside that lock elsewhere. The keystone is read live under each app's lock
    and every enable flip runs its own pass, so overlapping saves still end on the
    final setting. A failure leaves that app on its old server set until the next
    gateway start. An app the gateway is still starting holds its lock until it is up, which
    can take a minute: it is rewritten then, and this does not wait for it.
    """
    from kiro_crew.apps import boot_start, bridges
    from kiro_crew.apps.manager import app_lifecycle_lock

    async def _refresh(name: str) -> None:
        try:
            async with app_lifecycle_lock(name):
                await asyncio.to_thread(bridges.refresh_app_agents_if_enabled, name)
        except Exception:
            logger.warning("app agent refresh failed for %s", name, exc_info=True)

    try:
        apps = await asyncio.to_thread(bridges.list_apps)
    except Exception:
        logger.warning("app agent refresh skipped: cannot list apps", exc_info=True)
        return
    for info in apps:
        name = info.get("name") or ""
        if not name or not info.get("enabled"):
            continue
        if boot_start.is_starting(name, backend=False):
            late = asyncio.create_task(_refresh(name))
            state._background_tasks.add(late)
            late.add_done_callback(state._background_tasks.discard)
        else:
            await _refresh(name)


async def api_computer_use_config_save(request: web.Request) -> web.Response:
    """PUT /api/computer-use/config — write the enable (keystone) + limits (config).

    Accepts any subset of ``{enabled, keep_screen_awake, desktop_agent_screenshots,
    allowed_apps, extra_denied_apps}`` (keystone)
    and ``{max_tree_nodes, max_tree_depth, text_limit, attach_screenshot,
    screenshot_max_px, screenshot_jpeg_quality, cursor_motion}`` plus the nested
    ``live`` object ``{enabled, max_fps}`` (``config.json``). Returns the
    refreshed GET payload so the panel re-renders from server truth rather than
    from its own optimistic guess. A body naming ``virtual_desktop`` is refused with
    400 (:func:`keystone_patch`).

    **Dashboard-browser callers only.** An App-Kit-scoped token is refused with 403
    before the body is even read: ``request["user"]`` is truthy for an app token too,
    so the cookie check alone does not separate the two, and an app that declares
    ``permissions.api: ["/api/computer-use"]`` in its manifest passes
    ``app_token_path_allowed``. This is the ONE write the keystone design exists to
    prevent — ``enable_state.save_state`` deliberately bypasses ``is_sensitive_path``
    (that is what lets the operator's own Settings panel write a file the agent
    cannot), so without this gate an agent that can author an app manifest could read
    its own ``.app_secret``, mint an app token and flip ``enabled: true`` on its own
    desktop automation. Same guard as ``handlers/kiro_prerequisite.py`` and
    ``messaging_api/agent_push.py``'s notification push.

    **The governance refusal is ``409 locked_by_policy``**, for ``enabled: true``
    while the ``capabilities.computer_use`` row keeps the feature off
    (``enable_state.locked_by_policy``) and for ``keep_screen_awake: true`` while
    the ``capabilities.keep_screen_awake`` row keeps it off
    (``enable_state.keep_screen_awake_locked_by_policy``); nothing finer is governed — see
    ``docs/system-specs/modules/governance.md``. Other outcomes: ``400`` for a malformed body or an
    out-of-range value, ``403`` for an app token (above), ``409 config_overlay_owned``
    for a limit config.local.json sets (nothing written, the keystone half of the same
    body included), and ``500`` for a corrupt keystone or ``config.json``, which is left
    byte-identical rather than clobbered (``StateCorruptError``, the
    ``ConfigCorruptError`` precedent).
    """
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    if request.get("app"):
        # Audited as a security-boundary denial before responding
        # (backend-security-controls: every denial emits SEL).
        _audit(
            request,
            operation=OP_CONFIG_SAVE,
            outcome="denied",
            resources=request.path,
            error="app tokens may not write the computer-use keystone",
        )
        return web.json_response(
            {"error": "dashboard user required", "code": "dashboard_user_required"},
            status=403,
        )
    # After the app-token refusal above, so an app token keeps its own
    # ``dashboard_user_required`` answer: the keystone is the owner's switch,
    # and a dashboard user who is not the owner may not flip it either.
    # Body-scope import, like the sibling gates in this package
    # (``connections.py``, ``mcp_apps.py``, ``files.py``): ``source_providers``
    # reaches back into sibling handler modules, so importing the helper at
    # module scope from here would close a cycle.
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    owner_denied = await require_owner_dashboard_request(request, "computer_use.config_save")
    if owner_denied is not None:
        return owner_denied

    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources="invalid_json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources="body_not_object")
        return web.json_response(
            {"error": "request body must be a JSON object", "code": "body_not_object"},
            status=400,
        )

    # ── Validate EVERYTHING before writing anything ──
    try:
        # Off the loop: the enable check resolves the governance ceiling from disk.
        state_patch = await _off_loop(lambda: keystone_patch(body))
    except KeystoneFieldRefused as exc:
        _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources=exc.resource)
        return web.json_response({"error": exc.error, "code": exc.code}, status=exc.status)

    limits_patch: dict[str, Any] = {}
    for key, (low, high) in _INT_LIMITS.items():
        if key not in body:
            continue
        value = body[key]
        # ``isinstance(True, int)`` is True in Python, so bools are rejected
        # explicitly — a JSON ``true`` must not become the integer 1 for a budget.
        if isinstance(value, bool) or not isinstance(value, int):
            _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources=f"{key}=bad_type")
            return web.json_response(
                {"error": f"{key} must be an integer", "code": "invalid_field_type"},
                status=400,
            )
        if value < low or value > high:
            _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources=f"{key}={value}")
            return web.json_response(
                {
                    "error": f"{key} must be between {low} and {high}",
                    "code": "value_out_of_range",
                },
                status=400,
            )
        limits_patch[key] = value
    for key in _BOOL_KEYS:
        if key not in body:
            continue
        if not isinstance(body[key], bool):
            _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources=f"{key}=bad_type")
            return web.json_response(
                {"error": f"{key} must be a boolean", "code": "invalid_field_type"},
                status=400,
            )
        limits_patch[key] = body[key]
    if _LIVE_KEY in body:
        live_patch, live_refusal = _live_patch(body[_LIVE_KEY])
        if live_refusal is not None:
            _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources=live_refusal)
            return web.json_response(
                {
                    "error": "live must be an object with a boolean enabled and a max_fps "
                    f"of {', '.join(str(n) for n in COMPUTER_USE_LIVE_MAX_FPS_CHOICES)}",
                    "code": "invalid_field_type",
                },
                status=400,
            )
        limits_patch[_LIVE_KEY] = live_patch

    if not state_patch and not limits_patch:
        _audit(request, operation=OP_CONFIG_SAVE, outcome="denied", resources="empty_patch")
        return web.json_response(
            {"error": "no known computer-use fields in body", "code": "no_known_fields"},
            status=400,
        )

    # The only governance steps are the ``locked_by_policy`` 409s in the validation
    # above. The write boundary that also holds is the app-token gate at the top.

    # 409, nothing written, when config.local.json sets a limit this save names: it
    # merges over config.json, so the write would change nothing in force. The
    # Settings save's answer (``core_config_patch``); ``live`` merges key by key.
    def _overlay_owned() -> str | None:
        paths = [[key] for key in limits_patch if key != _LIVE_KEY]
        paths += [[_LIVE_KEY, sub] for sub in limits_patch.get(_LIVE_KEY, {})]
        for path in paths:
            if overlay_pins("computer_use", *path):
                return ".".join(["computer_use", *path])
        return None

    owned = await _off_loop(_overlay_owned)
    if owned is not None:
        _audit(
            request, operation=OP_CONFIG_SAVE, outcome="denied", resources=f"{owned}=overlay_owned"
        )
        return web.json_response(
            {
                "error": f"{owned} is set in config.local.json, which overrides this "
                "setting. Change or remove it there.",
                "code": "config_overlay_owned",
                "overlay_override": True,
            },
            status=409,
        )

    # ── Write ──
    # Read the CURRENT enable before mutating, so the session reset below fires only
    # on a real transition. Inside the lock, so it cannot race the write it guards.
    async with _get_config_lock():
        enabled_before = await _off_loop(enable_state.is_enabled)
        try:
            # PREFLIGHT both targets before mutating either. Both writers reject
            # the same way on an unreadable/non-object file, so asking them first
            # makes the pair all-or-nothing against the failure they realistically
            # have, which is a file that cannot be parsed.
            #
            # Deliberately NOT "reject requests that mix the two": the Settings
            # panel legitimately saves both at once, so refusing the shape would
            # break the normal path to fix an error path.
            if state_patch and limits_patch:
                await _off_loop(_assert_writable)
            # ORDER MATTERS, and it is the security-relevant half of this block.
            # The preflight cannot rule out a write-time ``OSError`` (a full disk,
            # a mode change between the check and the write), so one of the two
            # files can still fail after the other landed. Two files cannot be
            # updated atomically here, but the *direction* of a partial apply is
            # ours to choose — so the keystone goes LAST.
            #
            # Limits are budget knobs (tree size, JPEG quality); the keystone is
            # the ceiling (feature enable, real-pointer opt-in, app allow/block
            # lists). With this order a 500 can never mean "we told the operator
            # the save failed while the ceiling actually moved": the only state
            # reachable after a failure is limits-applied/ceiling-untouched. The
            # reverse order made the security half the one that could survive a
            # reported failure.
            if limits_patch:
                await _off_loop(lambda: _write_limits(limits_patch))
            if state_patch:
                await _off_loop(lambda: _write_state(state_patch))
        except PendingEditBlocksSave as exc:
            _audit(
                request,
                operation=OP_CONFIG_SAVE,
                outcome="denied",
                resources="file_pending_review",
                error=exc.leaf,
            )
            return web.json_response({"error": str(exc), "code": exc.code}, status=409)
        except StateCorruptError as exc:
            _audit(
                request,
                operation=OP_CONFIG_SAVE,
                outcome="denied",
                resources="state_corrupt",
                error=str(exc),
            )
            logger.error("refusing computer-use mutation: %s", exc)
            return web.json_response(
                {"error": ERR_STATE_CORRUPT, "code": "config_corrupt"}, status=500
            )
        except OSError as exc:
            _audit(
                request,
                operation=OP_CONFIG_SAVE,
                outcome="error",
                resources="write_failed",
                error=str(exc),
            )
            logger.error("computer-use settings write failed: %s", exc)
            return web.json_response(
                {
                    "error": "failed to write computer-use settings",
                    "code": "config_write_failed",
                },
                status=500,
            )

    # Audit the DECISION, not the payload: the enable is the security-relevant
    # bit, and the app patterns can name applications the operator would rather
    # not have echoed into an audit line beyond their count.
    fields = ",".join(sorted({*state_patch, *limits_patch}))
    resources = f"fields={fields}"
    if STATE_KEY_ENABLED in state_patch:
        resources = f"enabled={state_patch[STATE_KEY_ENABLED]} {resources}"
    if STATE_KEY_KEEP_SCREEN_AWAKE in state_patch:
        resources = f"keep_screen_awake={state_patch[STATE_KEY_KEEP_SCREEN_AWAKE]} {resources}"
    if STATE_KEY_DESKTOP_AGENT_SCREENSHOTS in state_patch:
        shots = state_patch[STATE_KEY_DESKTOP_AGENT_SCREENSHOTS]
        resources = f"desktop_agent_screenshots={shots} {resources}"
    _audit(request, operation=OP_CONFIG_SAVE, outcome="ok", resources=resources)

    # Only on the ENABLE key, and only when it actually changed: the budget knobs
    # are read per call and need no restart, and re-saving the same value must not
    # tear down the user's session.
    sessions_reset = 0
    # None when the enable did not change, so no rebuild ran to report on.
    spec_rewritten: bool | None = None
    if STATE_KEY_ENABLED in state_patch and state_patch[STATE_KEY_ENABLED] != enabled_before:
        spec_rewritten, sessions_reset = await apply_enable_change(request)

    payload = await _full_payload()
    payload["sessions_reset"] = sessions_reset
    if spec_rewritten is not None:
        payload["agent_spec_rewritten"] = spec_rewritten
    return web.json_response(payload)


async def apply_enable_change(request: web.Request) -> tuple[bool, int]:
    """Rebuild the agent spec, then reset sessions, after the enable changed.

    ``(spec_rewritten, sessions_reset)``. Call it after the write's own config-lock
    hold has ended: it takes that lock again. Every writer of the enable calls it on
    a real transition: this PUT and the Settings Apply of a pending
    ``computer_use.json`` edit.

    Flipping the ENABLE changes the shim's tool surface, and kiro-cli caches
    ``tools/list`` for the LIFETIME of a session — ACP has no
    ``tools/list_changed`` notification to push the new set. Without this, a user
    who enables computer use sees "0 tools" in the chat they are sitting in and
    concludes the feature is broken; the tools only appear in some later session.
    So reset sessions exactly the way ``POST /api/mcp/sync`` does when MCP
    routing changes — same primitive, same reason.
    """
    # REBUILD THE AGENT SPEC FIRST. The enable is also a spec-emission gate
    # (``agent._computer_use_spec_gate``): while it is off the server is not in
    # ``mcpServers`` at all, so no backend is spawned. A reset alone would
    # therefore restart every session into the SAME spec that omits the server
    # — the tools would not appear until the next gateway start. Rebuilding
    # here holds the user-visible contract: enable, sessions restart, tools
    # are there.
    #
    # UNDER THE CONFIG LOCK, reacquired: the rebuild READS the keystone and
    # WRITES the spec, so leaving it outside would let two overlapping PUTs
    # interleave — an enable's slower rebuild could land its spec after a
    # later disable's, leaving a spec that mounts (and spawns) the server the
    # keystone now forbids. Holding the lock makes read-decide-write atomic
    # against every keystone writer, so the rebuild that finishes last is the
    # one that read the final state. The caller's write has already exited
    # its own acquisition, and ``rebuild_agent_config`` never takes this lock,
    # so this cannot self-deadlock.
    #
    # A rebuild that fails or declines to write must not fail the SAVE: the
    # write already landed and was audited. The response says the spec was
    # not rewritten; the tool surface then appears on the next gateway start.
    #
    # ``rebuild_agent_spec`` resolves ``kiro_crew.agent`` at CALL time, so that
    # module is the single place a test can substitute the rebuild, and the
    # test guard that keeps the suite from rewriting the operator's real
    # ``~/.kiro/agents`` reaches this call site.
    # Pinned by ``test_patching_the_agent_module_REACHES_the_handler``.
    from kiro_crew.dashboard.handlers._shared import rebuild_agent_spec
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    # Off the loop: the enable check resolves the governance ceiling from disk.
    if not await _off_loop(enable_state.is_enabled):
        # Turning Computer Use off stops a desktop agent run that is going or paused.
        from kiro_crew.dashboard.handlers.computer_use_desktop_agent import (
            computer_use_turned_off,
        )

        computer_use_turned_off(request.app.get("state"))

    async with _get_config_lock():
        spec_rewritten = await asyncio.to_thread(rebuild_agent_spec, "computer-use enable change")
    await _refresh_app_agents(request.app.get("state"))

    from kiro_crew.dashboard.handlers.sessions import _reset_all_sessions

    sessions_reset = 0
    try:
        sessions_reset = await _reset_all_sessions(request)
    except Exception:
        # The write already landed and was audited; a restart failure must not
        # report the SAVE as failed. Worst case: the new tool surface appears
        # on the next cold session.
        logger.exception("computer-use enable saved, but session reset failed")
    return spec_rewritten, sessions_reset


# ── POST /api/computer-use/invoke — the thin shim's loopback leg ──


# NOTE: do NOT infer from ``~/.kiro/agents/*.json`` and ``hooks.auto_approve_tools``
# whether the PreToolUse gate would still prompt and pass the answer as
# ``approval_recorded``. That inference reads mutable state at the wrong time
# (kiro-cli loads its agent config at session start, so a grant removed from disk
# afterwards inverts the answer in the granting direction), and an ``interactive``
# floor is satisfiable only by per-call proof. See the ``approval_recorded=False``
# comment in :func:`api_computer_use_invoke`.


async def api_computer_use_invoke(request: web.Request) -> web.Response:
    """POST /api/computer-use/invoke — run one computer-use tool IN THE GATEWAY.

    MACHINE endpoint: the ``kirocrew-computer`` stdio MCP shim is the only caller,
    authenticated by loopback + ``X-Internal-Secret``. No browser calls it.

    The middleware listing (``server._STRICT_INTERNAL_API_PATHS``) is NOT sufficient
    on its own, so this handler re-asserts the machine grant itself. Being on the
    strict list does not mean "secret required": when the ``X-Internal-Secret``
    header is ABSENT, ``token_auth_middleware`` deliberately falls through to
    normal cookie auth so dashboard pages can call internal routes — and on a
    ``local_only=False`` deployment it reclassifies every strict path as "mixed"
    outright. Either way a caller holding only a valid dashboard cookie or an
    app-scoped token would reach this handler AND choose its own ``session_key``,
    which selects the governance profile — e.g. claiming ``dashboard:main`` to
    escape a ``cu-off-subagent`` profile. Requiring ``request["internal_auth"]``
    (set by the middleware ONLY after a constant-time ``X-Internal-Secret`` match)
    closes the cookie, app-token and non-local_only variants in one place,
    independent of how the route happens to be classified.

    Body: ``{"tool": "computer_click", "args": {...}, "session_key": "…",
    "agent": "…", "app": "…"}``. The reply is ``{"text": "…"}`` — the exact string
    the shim relays to the model, already gated, already shaped by the observation
    ceiling, already redacted. Failures are returned as that same ``Error: …``
    text with a 200 rather than a 5xx, because the shim's job is to relay a TOOL
    RESULT: a non-200 surfaces as a transport failure the model cannot reason
    about, whereas ``Error: …`` is what ``mcp_shared.call_tool_with_logging``
    classifies as a failed SEL outcome. Malformed requests (not from the real
    shim) still get 4xx.

    ONE caller identity per request. The ``session_key`` is resolved STRICTLY on the
    shim side (the gateway-injected caller block, else ``KIROCREW_SESSION_KEY``, else
    ``KIROCREW_HOST_PID`` + the HMAC sidecar) and sent in the body, and in the
    ``X-Session-Key`` header the middleware's kernel peer check verifies whenever it is
    a real identity. An unresolvable key is NOT refused there: the shim substitutes its
    ``unresolved:<pid>[#<nonce>]`` placeholder in the body and sends no header at all
    (``mcp_computer._declares_identity``). So this handler refuses, with 403
    ``session_key_mismatch``, a body key that differs from the header, and a body key
    other than that placeholder with no header; the key the call runs under is the
    header's, else the body's. The key is attested when the header carried it and the
    peer check verified it (``request["peer_verified"]``). Only the desktop agent's
    treatment reads that (:func:`kiro_crew.computer_use.desktop_agent.desktop_caller`):
    a key no transport attested never has a root, and is a desktop caller while a
    desktop turn is live. For everything else the key is the AUDIT identity and the
    ``SnapshotIndex`` namespace, not a permit.

    ``approval_recorded`` is passed as ``False`` and does not change any outcome:
    nothing reads it. It is not minted from the request body, because a body field
    would be a claim the shim issues to itself.

    The dispatch is offloaded: accessibility and capture calls block for tens of
    milliseconds each and must not land on the event loop.
    """
    # Imported lazily, not at module scope: the dispatcher pulls in the whole
    # computer-use service and (on macOS) the native driver, and this handler
    # module is imported by the handlers package at gateway boot. Keeping the boot
    # path free of that graph matters for a feature that is off by default.
    from kiro_crew.computer_use import card_control
    from kiro_crew.computer_use.desktop_agent.identity import UNRESOLVED_PREFIX
    from kiro_crew.computer_use.tools import dispatch_tool, refuse_while_stopping

    # AUTHORIZATION, before anything else is parsed: only the loopback machine
    # caller that presented the local secret may dispatch. ``internal_auth`` is
    # set by token_auth_middleware exclusively on a verified X-Internal-Secret
    # match; a cookie- or app-token-authenticated request never carries it. See the
    # docstring for why the strict-path listing alone does not guarantee this.
    if request.get("internal_auth") is not True:
        _audit(
            request,
            operation="computer_use_invoke",
            outcome="denied",
            resources=request.path,
            error="internal secret required",
        )
        return web.json_response(
            {"error": "forbidden", "code": "internal_secret_required"}, status=403
        )

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response(
            {"error": "request body must be a JSON object", "code": "body_not_object"},
            status=400,
        )

    tool = body.get("tool")
    if not isinstance(tool, str) or not tool:
        return web.json_response(
            {"error": "tool must be a non-empty string", "code": "tool_required"},
            status=400,
        )
    args = body.get("args") or {}
    if not isinstance(args, dict):
        return web.json_response(
            {"error": "args must be a JSON object", "code": "invalid_args"}, status=400
        )
    session_key = body.get("session_key")
    agent = body.get("agent")
    app = body.get("app")

    # The header is the key the middleware's peer check read; the body names the same
    # caller or none.
    declared = request.headers.get("X-Session-Key", "")
    named = session_key if isinstance(session_key, str) else ""
    mismatch = session_key_mismatch(declared, named, unresolved_prefix=UNRESOLVED_PREFIX)
    if mismatch:
        _audit(request, operation=OP_INVOKE, outcome="denied", resources=tool, error=mismatch)
        return web.json_response({"error": mismatch, "code": "session_key_mismatch"}, status=403)
    resolved_session = declared or named
    attested = bool(declared) and request.get("peer_verified") is True
    resolved_agent = agent if isinstance(agent, str) else ""
    resolved_app = app if isinstance(app, str) else ""

    # Record THIS loop as the one Cursor Motion schedules its animation onto. Done
    # here, on the loop, rather than from a startup hook: the dispatch runs on a
    # worker thread where ``get_running_loop`` raises, and binding per request keeps
    # the reference from going stale across a gateway restart without adding
    # lifecycle wiring for a feature that ships off by default. A no-op unless the
    # operator enabled ``computer_use.cursor_motion`` on macOS or Windows.
    cursor_overlay.bind_gateway_loop()

    # Read here, on the loop: a stop and a new prompt may pass a call that waits for a worker.
    turn = driving().turn_of(resolved_session)
    # So is what a person's yes to it is for, which after its turn is no reading at all.
    allowed = card_control.release(resolved_session, tool, args, turn)
    # A chat's own call belongs to no run, and needs nothing of the app to dispatch.
    run = ""
    if resolved_session.startswith(SUBAGENT_CONVERSATION_PREFIX):
        run = computer_use_live_runs.active_run(request.app.get("state"), resolved_session)

    def _run() -> str:
        # ``frame_scope`` publishes the calling surface for the duration of this
        # one dispatch so the capture layer's live-view relay can be GOVERNED for
        # the same identity as the tool result. It is thread-local and restored on
        # exit, so a pooled worker never carries one surface's identity into the
        # next call — and a capture that happens with no scope (a CLI probe, or a
        # future caller that bypassed this handler) emits no frame at all.
        #
        # A desktop agent caller with its screenshot switch off gets none, so no
        # capture of the call reaches a live view either. The check runs here, on the
        # pool, because it can read the keystone.
        from kiro_crew.computer_use import desktop_agent

        with frame_scope(
            session_key=resolved_session,
            agent=resolved_agent,
            app=resolved_app,
            attested=attested,
            withheld=desktop_agent.screenshots_withheld(resolved_session, attested=attested),
            turn=turn,
            run=run,
        ):
            return dispatch_tool(
                tool,
                args,
                session_key=resolved_session,
                agent=resolved_agent,
                app=resolved_app,
                attested=attested,
                allowed=allowed,
                # ALWAYS False, and deliberately so. No inference from this process
                # can establish that a human approved THIS call:
                #
                # * the internal secret proves kiro-cli is upstream, not that it
                #   prompted;
                # * inspecting ``allowedTools`` / ``autoApprove`` / the
                #   ``auto_approve_tools`` patterns is a read of MUTABLE state at the
                #   wrong time. kiro-cli loads its agent config at SESSION START, so a
                #   grant removed from disk afterwards leaves the live session
                #   auto-approving while a fresh read says a prompt would happen —
                #   exactly inverted, and the direction that grants.
                #
                # Nothing READS this flag, so it costs no behaviour. It stays False
                # rather than being deleted because the reasoning above is what any
                # future per-call-approval feature has to satisfy, and it would need a
                # signed per-call token from kiro-cli (an upstream protocol change),
                # not another inference from disk.
                approval_recorded=False,
            )

    lock_notice = False

    def _run_and_take_lock_notice() -> str:
        # The note about a locked Mac is owed to the thread of the refused call. A
        # notice an earlier call left owed to this thread's id is dropped before the
        # call, so the one taken right after it is this call's own.
        nonlocal lock_notice
        from kiro_crew.computer_use import session_macos

        session_macos.take_lock_notice()
        try:
            return _run()
        finally:
            lock_notice = session_macos.take_lock_notice()

    refuse = functools.partial(
        refuse_while_stopping, tool, session_key=resolved_session, agent=resolved_agent
    )
    began = time.time()
    try:
        text = await _dispatch_off_loop(_run_and_take_lock_notice, refuse)
    except Exception as exc:
        # The dispatcher is contracted never to raise, so reaching here is a bug —
        # but it must not become a 5xx the shim cannot relay, and the reason must
        # not leak into the model's context beyond a generic failure.
        logger.exception("computer-use dispatch raised")
        _audit(
            request,
            operation=OP_INVOKE,
            outcome="error",
            resources=tool,
            error=type(exc).__name__,
        )
        return web.json_response({"text": ERR_DISPATCH_FAILED})
    finally:
        if lock_notice:
            _notify_locked_spell(request, resolved_session if attested else None)
    if run:
        computer_use_live_runs.note_driven(request.app["state"], resolved_session, run, began)
    return web.json_response({"text": text})


def _notify_locked_spell(request: web.Request, session: "str | None") -> None:
    """Tell the owner that this request's call was refused on a locked Mac.

    Never raises: it runs in the invoke handler's ``finally``, where an exception would
    replace the call's reply. A note that cannot be sent is logged and not sent again.
    """
    try:
        request.app["state"].notify(
            "agent",
            "The Mac is locked",
            "Computer Use refused a call because the Mac's screen is locked. "
            "Unlock the Mac so the agent can go on.",
            publisher_session=session,
        )
    except Exception:
        logger.warning("could not show the locked-Mac notice", exc_info=True)


# ── POST /api/computer-use/frame — the live-view frame ingress ──


async def api_computer_use_frame(request: web.Request) -> web.Response:
    """POST /api/computer-use/frame — rebroadcast one already-captured frame.

    MACHINE endpoint, LOOPBACK-gated exactly like ``api_browser_frame``: the only
    caller is this same gateway's capture thread (``computer_use/screencast.py``),
    and the body is a live view of the operator's own desktop, so an off-host POST
    is refused outright. The route is additionally in
    ``server._STRICT_INTERNAL_API_PATHS``, so the middleware requires the
    ``X-Internal-Secret``; the loopback check here is re-asserted rather than
    inherited, because a ``local_only=False`` deployment reclassifies strict paths
    as mixed and would otherwise admit a cookie-authenticated caller.

    **What this handler does NOT decide.** It is not the security boundary for the
    pixels. Every suppression is evaluated before the POST, next to the capture:

    * a snapshot whose window holds any secure (password) field is never mirrored
      — ``Snapshot.has_secure``, the driver's own predicate;
    * a withheld ``screenshot`` channel emits no frame — resolved through
      ``gate.permitted_observation_channels``, the same evaluator the tool path and
      the Settings snapshot use. It withholds the screenshot channel from a desktop
      agent session while the keystone ``desktop_agent_screenshots`` leaf is not
      literally ``true``, and narrows nothing else;
    * a capture with no published surface scope emits no frame, because a frame
      that cannot be attributed to a surface cannot be governed for one.

    Frames are the already-downscaled JPEGs the model itself received (1280px/q55
    by default); ``build_frame_payload`` refuses any other encoding, so a
    full-resolution PNG cannot travel this path.

    The rebroadcast is OWNER-only (``deliver_ws_owners``), not
    ``broadcast_ws``: an App Kit credential can open ``/api/ws`` and land in the
    all-clients set, and a live view of the operator's desktop must not cross that
    boundary. Awaited rather than fire-and-forget so the reply reflects delivery.
    """
    from kiro_crew.dashboard.origin import is_loopback, is_ssm_request

    if is_ssm_request(request) or not is_loopback(request.remote or ""):
        _audit(
            request,
            operation=OP_FRAME,
            outcome="denied",
            resources="non-loopback",
            error="loopback only",
        )
        return web.json_response({"error": "loopback only", "code": "loopback_only"}, status=403)

    # And the machine grant, for exactly the reason ``api_computer_use_invoke``
    # re-asserts it: being listed in ``_STRICT_INTERNAL_API_PATHS`` does NOT prove
    # the secret was checked. With the header ABSENT the middleware deliberately
    # falls through to cookie auth, and on a ``local_only=False`` deployment it
    # reclassifies every strict path as "mixed" — either way a caller holding only
    # a dashboard cookie or an app-scoped token would reach this handler and could
    # inject arbitrary frames into every owner window's live view. Requiring
    # ``internal_auth`` (set only after a constant-time ``X-Internal-Secret``
    # match) closes all of those in one place.
    if request.get("internal_auth") is not True:
        _audit(
            request,
            operation=OP_FRAME,
            outcome="denied",
            resources=request.path,
            error="internal secret required",
        )
        return web.json_response(
            {"error": "forbidden", "code": "internal_secret_required"}, status=403
        )

    try:
        body = await request.json()
    except Exception:
        _audit(request, operation=OP_FRAME, outcome="invalid_input", resources="invalid-json")
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    payload = build_frame_payload(body if isinstance(body, dict) else {})
    if payload is None:
        _audit(request, operation=OP_FRAME, outcome="invalid_input", resources="no-frame-data")
        return web.json_response({"error": "no frame data", "code": "no_frame_data"}, status=400)

    # A turn that is over by now shows no picture on the next one's card, which would take
    # it for its own by the time below. An older sender names no turn.
    turn = body.get("turn")
    if type(turn) is int and not driving().in_turn(payload.get("session_key", ""), turn):
        _audit(request, operation=OP_FRAME, outcome="ok", resources="delivered=0")
        return web.json_response({"ok": True, "subscribers": 0})

    # The clock that stamps the transcript rows, so the card can tell a screenshot of
    # its own turn from an earlier one without asking the browser's clock.
    payload["ts"] = time.time()
    state = request.app["state"]
    delivered = await state.deliver_ws_owners(COMPUTER_USE_FRAME_EVENT, payload)
    # Audit the RELAY, never the pixels or the mirrored app: one line per frame
    # with the delivery count is what makes the egress path reviewable without the
    # audit log itself becoming a record of which applications were on screen.
    _audit(request, operation=OP_FRAME, outcome="ok", resources=f"delivered={delivered}")
    return web.json_response({"ok": True, "subscribers": delivered})


__all__ = [
    "KeystoneFieldRefused",
    "StateCorruptError",
    "api_computer_use_config_get",
    "api_computer_use_config_save",
    "api_computer_use_frame",
    "api_computer_use_invoke",
    "keystone_patch",
]
