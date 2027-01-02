"""``POST /api/browser/op`` -- run one ``browser`` MCP tool op on the Harness.

The ``browser`` tool lives in the ``kirocrew-core`` stdio shim, a separate
process, so it cannot call ``HarnessSupervisor.call`` in-process: it posts the
op here and this handler runs :func:`kiro_crew.browser_harness.ops.run_op`
against the gateway's one supervisor. MACHINE-only: the route is in
``_STRICT_INTERNAL_API_PATHS`` and the handler re-asserts
``request["internal_auth"] is True`` (set only on a verified
``X-Internal-Secret``), mirroring ``api_computer_use_invoke``. It does NOT also
require a loopback ``request.remote``: the shim reaches the gateway over the
AF_UNIX internal-API socket, where ``remote`` is empty.

Body: ``{"session_key": str, "op": str, "args": object}``. ``session_key`` is the
caller's chat slot, which the live card and the input lock are keyed by.

Responses (always HTTP 200 once authorised, so the shim reads one shape):

* ``{"ok": true, "result": {...}}`` -- the op ran;
* ``{"ok": false, "code": str, "error": str}`` -- the op answered a refusal
  (``password_field``, ``ref_stale``, ...), or this handler's own:
  ``not_installed`` (no Harness on this host), ``browser_repairing`` (an install
  job is running, such as the reinstall of an install that broke after an update),
  ``browser_error`` (the daemon or
  browser failed), ``timeout`` (the op ran past its budget), ``browser_busy``
  (every chat window the cap allows stayed open, or this chat's own earlier op
  held its window, past the bounded wait), ``user_in_control`` (the person held
  the browser for the whole ``HOLD_TIMEOUT_S``), ``interrupted`` (the person
  took over mid-op and has handed back; the op may not have finished),
  ``isolation_unknown`` (``browser.isolation`` was ``per_session`` and cannot be
  read now), ``browser_restarted`` (the browser restarted during an isolated op;
  the chat's context is gone, the next op makes a new one).

While the person is in control an op is not lost: the route answers at once with
``user_in_control`` and ``"hold": true``, and the ``browser`` tool in the shim
parks itself (a ``DeferredTool``) polling ``POST /api/browser/handback`` until
they hand the browser back (Esc, "Hand back", the turn's end, or the idle
bound on a takeover that outlived its turn, ``TAKEOVER_IDLE_S``), bounded by
``HOLD_TIMEOUT_S`` (10 minutes), then posts the op again, which runs. That is
what lets the agent resume on its own after a sign-in the person did for it. The
hold is sliced because the shim runs one worker thread and the ACP tool-stall
watchdog kills a tool call silent for 600 s; each slice pings the session
keepalive. ``/api/browser/handback`` itself waits at most ``HANDBACK_WAIT_S`` on
the hub's release signal.

The URL gate (``url_gate``) and the ``capabilities.browse`` check run in the shim
BEFORE the post, and again in :func:`run_browser_op`, the one door every browser op goes
through (this route and an app's ``PagePort``): the requested address is
refused there before the browser starts, so a caller inside the gateway cannot
skip it. The route asks ``capabilities.browse`` again itself, fail-closed (403
``policy_denied``, ``handlers/browser_policy.py``), and so does every helper the
op runs (``HarnessSupervisor.call``), so a deny that lands mid-op ends it with the
same code. Beyond that it enforces what only the gateway can see: who holds the
browser, which tabs the agent owns, and the origins it trusts as itself (a tunnel,
a tailnet name, ``dashboard.url``), refused like its loopback port on the address
asked for and on every landing (:func:`committed_url_allowed`).

The live card (``browser_harness.live_hub``) is driven from here too, because
this is the one place that knows both the session and the browser: the FIRST
op of a turn opens the hub's turn (a fresh ``turn_id``; the chat runner closes
it from ``_end_turn_tail``), every op is a step, and after each op the card
follows the daemon's current tab -- a stream is started on it, or restarted
when the agent moved to another tab, else only the address pill is updated.
While the owner's Chrome shows its Allow sheet the card reads ``waiting_allow``.

One daemon, many chats, at the same time: each chat browses in a window of its own
(``browser_harness.windows``, ``handlers/browser_windows.py``), with its own daemon
owner, helper worker and lock, so ops of different chats run in parallel and ops of
one chat run one at a time, in order. Before an op runs, :func:`_bind_target` makes
the CALLING session's own tab its window's current tab (opening the chat's first tab
in a new window). So chat B's ``click`` never lands on chat A's page, ``tabs`` sees
only the caller's tabs, and a takeover in chat A holds only A's ops while B keeps
browsing its own.

Under ``browser.isolation: per_session`` the bind goes one step further: each
session's tabs open in its own browser context (``browser_harness.session_contexts``),
so chats do not share cookies either.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import importlib
import logging
import uuid
from collections.abc import Callable, Iterable
from typing import Any

from aiohttp import web

from kiro_crew import browser_host_trust
from kiro_crew.apps import browser_sites
from kiro_crew.apps.browser_sites import app_browser_sites, browser_call_url, url_matches
from kiro_crew.browser_harness import host_vet
from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import run_budget, session_contexts
from kiro_crew.browser_harness import sign_in as browser_sign_in
from kiro_crew.browser_harness import url_gate, windows
from kiro_crew.browser_harness.budgets import (
    CHANGE_REPORT_S,
    DECISION_HEADROOM_S,
    ENSURE_TIMEOUT_S,
    HANDBACK_WAIT_S,
    HOLD_TIMEOUT_S,
    OP_TIMEOUT_S,
    SIGN_IN_WORST_S,
    SLOW_OP_TIMEOUT_S,
)
from kiro_crew.browser_harness.decide import BrowserDecisions
from kiro_crew.browser_harness.governance import (
    DASHBOARD_SURFACE_KEY,
    DENIED_CODE,
    DENIED_TEXT,
    HOST_KEY,
    BrowsingDenied,
    agents_deny_browse,
    browse_denied_async,
    stop_running_harness,
)
from kiro_crew.browser_harness.live_hub import (
    STATE_DONE,
    STATE_ERROR,
    STATE_LIVE,
    STATE_WAITING_ALLOW,
    LiveHub,
    get_live_hub,
)
from kiro_crew.browser_harness.relay import CdpError, RelayClosed
from kiro_crew.browser_harness.supervisor import (
    IPC_LEAF,
    LOOPBACK_MAP_ADDRESS,
    BrowserRestarted,
    HelperError,
)
from kiro_crew.browser_harness.upload_copy import COPY_ARG
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import browser_continue
from kiro_crew.dashboard.handlers import browser_windows
from kiro_crew.dashboard.handlers.browser_op_pin import other_contexts, pin_to_judged_browser
from kiro_crew.dashboard.handlers.browser_own_origins import _own_origins
from kiro_crew.dashboard.handlers.browser_policy import browse_refusal
from kiro_crew.dashboard.handlers.browser_session_app import child_apps as _child_apps
from kiro_crew.dashboard.handlers.browser_session_app import prefix_app
from kiro_crew.dashboard.handlers.browser_session_key import session_key_refusal
from kiro_crew.dashboard.handlers.browser_tab_move import (  # noqa: F401 -- re-exported
    _PAGE_TARGETED_OPS,
    _TAB_MOVE_HINTS,
    POPUP_TITLE_CAP,
    POPUP_URL_CAP,
    _refused_for_tab_move,
    _with_tab_move,
)
from kiro_crew.dashboard.handlers.governance_reads import read_permitted
from kiro_crew.dashboard.named_addresses import chat_origins, how_to_open
from kiro_crew.dashboard.state import _normalize_slot_key

logger = logging.getLogger(__name__)

# The budgets live in ``browser_harness.budgets``, shared with the shim that posts
# here, so the shim's HTTP timeout is always longer than this route's worst case.
#: How often the ensure wait re-reads the supervisor's connection for the card.
_ENSURE_POLL_S = 0.25


def _sel():
    """Late-binding ``sel()``: this module is imported BY ``handlers/__init__``."""
    from kiro_crew.dashboard import handlers

    return handlers.sel()


def _audit(request: web.Request, outcome: str, error: str = "") -> None:
    try:
        _sel().log_api_access(
            caller=str(request.get("user") or request.remote or ""),
            operation="browser_op",
            outcome=outcome,
            source="browser",
            resources=request.path,
            error=error or None,
        )
    except Exception:  # noqa: BLE001 - auditing never fails the request
        logger.debug("browser op audit failed", exc_info=True)


def _live_handlers() -> Any:
    """Late-binding import of the card's handler module (imported BY ``handlers/__init__``)."""
    from kiro_crew.dashboard.handlers import browser_live

    return browser_live


def live_session_key(session_key: str) -> str:
    """The hub key for a caller's session: the dashboard slot key the card is keyed by.

    The shim resolves its session as ``dashboard:<slot>`` or the bare slot; the card
    posts ``activeSlot``. Folding both through the slot directory's normaliser is
    what makes the frame, the event and the input lock meet on one key.
    """
    return _normalize_slot_key(session_key) or session_key


def _ledgered_targets(supervisor: Any) -> list[str]:
    relay = getattr(supervisor, "relay", None)
    return list(relay.agent_targets()) if relay is not None else []


async def _browser_has_target(relay: Any, target_id: str) -> bool | None:
    """Whether the browser itself lists *target_id* (``Target.getTargets``).

    ``None`` when the browser cannot be asked: a relay with no ``send``, a closed
    one, a CDP error or a reply past the relay's deadline. The caller treats that
    as no proof the tab is gone.
    """
    send = getattr(relay, "send", None)
    if not callable(send):
        return None
    try:
        got = await send("Target.getTargets", {})
    except (CdpError, RelayClosed, asyncio.TimeoutError):
        return None
    infos = got.get("targetInfos") if isinstance(got, dict) else None
    if not isinstance(infos, list):
        return None
    return any(isinstance(t, dict) and t.get("targetId") == target_id for t in infos)


def _own_targets(hub: LiveHub, supervisor: Any, key: str, targets: list[str]) -> list[str]:
    """Those of *targets* in the browser context the op's bind put *key* in.

    The setting was read once, at the bind; the op reads the bind's answer, so a
    flip mid-op cannot show ``tabs list`` a different mode than the bind used.
    """
    relay = getattr(supervisor, "relay", None)
    if relay is None:
        return targets
    return session_contexts.in_context(relay, targets, hub.context_of(key))


def _opener_of(relay: Any, target_id: str) -> str:
    """The agent tab that opened popup *target_id* (``CdpRelay.opener_of``), or ``""``."""
    opener_of = getattr(relay, "opener_of", None)
    if not callable(opener_of):
        return ""
    opener = opener_of(target_id)
    return opener if isinstance(opener, str) else ""


def claim_popups(hub: LiveHub, key: str, relay: Any) -> list[str]:
    """Give *key* the popups its own tabs opened; return the ones newly claimed.

    The relay ledgers a popup by its opener (``CdpRelay.opener_of``) but knows no
    chat; the chat that owns the opener owns the popup, so ``tabs`` lists it, a
    switch may move onto it and the chat's end closes it. A popup of a popup is
    claimed on the same call, in ledger order.
    """
    if relay is None:
        return []
    claimed: list[str] = []
    mine = hub.targets_of(key)
    for target in list(relay.agent_targets()):
        if target in mine or hub.owner_of_target(target) is not None:
            continue
        if _owning_ancestor_is(hub, key, relay, target, mine):
            hub.add_target(key, target)
            mine.add(target)
            claimed.append(target)
    return claimed


def _owning_ancestor_is(hub: LiveHub, key: str, relay: Any, target: str, mine: set[str]) -> bool:
    """Whether *target*'s nearest owned ancestor, by opener links, is one of *key*'s.

    The links outlive a closed popup, so a popup whose own opener popup already
    closed still reaches the chat's tab. The walk stops at a tab another chat owns.
    """
    seen = {target}
    opener = _opener_of(relay, target)
    while opener and opener not in seen:
        if opener in mine:
            return True
        if hub.owner_of_target(opener) not in (None, key):
            return False
        seen.add(opener)
        opener = _opener_of(relay, opener)
    return False


def close_chat_tabs(state: Any, session_key: str) -> None:
    """Close, in the background, the agent tabs an ended chat session owned.

    Every other chat keeps its own, and nothing is started: a chat that never
    browsed, or a browser that is not up, has no tab to close. The close queues on
    the chat's window lock behind its ops already holding or awaiting it, so a tab
    one of them opens for this chat closes too, and the window's slot is freed.
    """
    key = live_session_key(session_key)
    if get_live_hub().get(key) is None:
        return
    task = asyncio.create_task(_close_tabs_of(state, key))
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)


async def _close_tabs_of(state: Any, key: str) -> None:
    hub = get_live_hub()
    try:
        async with windows.window_lock(key):
            if key in state._slots:
                # A chat reopened on this key (a resume) since the close: the tabs
                # under the key are its own now.
                return
            await browser_windows.close_window(key)
            # The chat ended: its ``browser.run`` budget starts again. An idle or
            # ended-run close keeps it.
            hub.reset_run(key)
            if key not in state._slots:
                # Not reopened during the awaits above: a resumed chat's turn opens
                # its session before it waits for the lock, so keep that one.
                hub.forget(key)
    except Exception:  # noqa: BLE001 - best effort beside a close that already committed
        logger.debug("browser: closing the tabs of %s failed", key, exc_info=True)


def caller_checked_call(
    supervisor: Any, caller_key: str, hub: LiveHub | None = None, session_key: str = ""
) -> Any:
    """The window call of *session_key* that first asks the ceiling for *caller_key*.

    ``HarnessSupervisor.call`` asks it with the engine's own empty key, so a profile
    bound to the caller's surface is not consulted there. This asks it before every
    helper the op runs, so a deny in that profile stops the op at its next step even
    when it landed while the op waited for its window. The rest, the window's own
    worker and the pin to the bound relay, is :func:`browser_windows.window_call`.
    """

    async def _gate() -> None:
        if await browse_denied_async(caller_key, audit=False):
            # The same stop every other refusal of this deny schedules.
            stop_running_harness()
            raise BrowsingDenied()

    return browser_windows.window_call(supervisor, session_key, hub, gate=_gate, tag=caller_key)


class _GatedRelay:
    """The stream's relay as :class:`FrameOps` sees it: each CDP send asks the ceiling.

    Frame reads and writes go straight to the relay rather than through a helper, so
    without this a click inside a cross-origin frame would run under a deny until
    the op's next helper. Both keys are asked: the engine's own and the caller's.
    """

    def __init__(self, relay: Any, caller_key: str) -> None:
        self._relay = relay
        self._caller_key = caller_key

    async def _check(self) -> None:
        if await browse_denied_async(HOST_KEY, audit=False) or await browse_denied_async(
            self._caller_key, audit=False
        ):
            stop_running_harness()
            raise BrowsingDenied()

    async def send(self, method: str, params: dict[str, Any], sid: str) -> Any:
        await self._check()
        return await self._relay.send(method, params, sid)

    async def emulate(self, target_id: str, method: str, params: dict[str, Any]) -> None:
        await self._check()
        await self._relay.emulate(target_id, method, params)


def build_context(
    session_key: str,
    supervisor: Any,
    hub: LiveHub | None = None,
    *,
    caller_key: str | None = None,
    sites: tuple[str, ...] = (),
    own_origins: tuple[str, ...] = (),
) -> harness_ops.OpContext:
    """Bind the gateway's supervisor, relay and live hub to one caller's session.

    *caller_key* is the caller's own runtime session key, which governance binds on;
    *session_key* is the card's normalized key. With it, every helper re-asks the
    ceiling for that caller (:func:`caller_checked_call`). *sites* are the approved
    ``browserSites`` of the app that owns the session (:func:`session_sites`): when
    there are any, a page is allowed only if it is one of them as well, so a landing
    off the list is refused and blanked like any other refused landing.
    *own_origins* are the gateway's own (:func:`committed_url_allowed`).
    """
    hub = hub if hub is not None else get_live_hub()
    call = (
        browser_windows.window_call(supervisor, session_key, hub)
        if caller_key is None
        else caller_checked_call(supervisor, caller_key, hub, session_key)
    )
    # Pinned to the browser whose mapped hostnames the op's gate judged.
    _names, helper = pin_to_judged_browser(supervisor, call)

    def _step(label: str) -> Any:
        return hub.step(session_key, label)

    def _in_control() -> Any:
        return hub.in_control(session_key)

    def _agent_targets() -> list[str]:
        # The tabs THIS session owns, the browser still has, and that sit in the
        # context it browses in now: ``tabs list`` shows them and ``tabs switch``
        # moves only among them, never onto another chat's, and never onto a tab
        # from the other side of a flip of ``browser.isolation``. A popup one of
        # them opened since the last op counts as its own.
        claim_popups(hub, session_key, getattr(supervisor, "relay", None))
        mine = hub.targets_of(session_key)
        held = [t for t in _ledgered_targets(supervisor) if t in mine]
        return _own_targets(hub, supervisor, session_key, held)

    def _loop(info: Any) -> Any:
        return hub.loop(session_key, info)

    def _mark() -> Any:
        return hub.inner_mark(session_key)

    def _record(op: str, args: Any, result: Any, mark: Any) -> Any:
        if mark is None:
            return None
        return hub.record_op(session_key, op, args, result, mark, loop=True)

    def _frames() -> Any:
        return frame_ops(hub, session_key, caller_key=caller_key)

    async def _emulate(target_id: str, method: str, params: dict[str, Any]) -> None:
        # The relay the session's bind pinned (per-chat isolation), else the live one.
        relay = hub.bound_relay(session_key) or getattr(supervisor, "relay", None)
        if relay is None:
            raise HelperError("the browser is not running")
        await _GatedRelay(relay, caller_key or session_key).emulate(target_id, method, params)

    async def _document_remote(host: str) -> Any:
        # The tab the daemon is on now: the one whose landing is being judged.
        relay = hub.bound_relay(session_key) or getattr(supervisor, "relay", None)
        read = getattr(relay, "document_remote", None)
        if not callable(read):
            return None
        tab = await helper("current_tab")
        target = (tab.get("targetId") or tab.get("target_id")) if isinstance(tab, dict) else None
        return read(target, host) if isinstance(target, str) and target else None

    url_allowed = (
        _site_gate(sites, own_origins)
        if sites
        else lambda url: committed_url_allowed(url, own_origins)
    )

    return harness_ops.OpContext(
        helper=helper,
        step=_step,
        in_control=_in_control,
        agent_targets=_agent_targets,
        other_contexts=functools.partial(other_contexts, hub, supervisor, session_key),
        screenshot_dir=harness_ops.screenshot_dir(config_dir()),
        staging_dir=config_dir() / IPC_LEAF / "shots",
        upload_dir=config_dir() / IPC_LEAF / "uploads",
        sleep=asyncio.sleep,
        sites=tuple(sites),
        url_allowed=url_allowed,
        check_host=lambda url: check_listed_host(url, _names()),
        landing_inward=lambda url: listed_landing_inward(url, _document_remote, _names()),
        loop=_loop,
        mark=_mark,
        record=_record,
        frames=_frames,
        report_changes=_report_changes(),
        emulate=_emulate,
    )


def _op_budget(op: str, ctx: harness_ops.OpContext) -> float:
    """The route's budget for *op*: its own, the hooks', the change report's, a sign-in's."""
    own = SLOW_OP_TIMEOUT_S if op in harness_ops.SLOW_OPS else OP_TIMEOUT_S
    report = CHANGE_REPORT_S if ctx.report_changes and op in harness_ops.REPORT_OPS else 0.0
    # A navigate may go on to sign a site in (``browser_harness.sign_in_guard``).
    sign_in = SIGN_IN_WORST_S if op == "navigate" else 0.0
    return own + DECISION_HEADROOM_S + report + sign_in


def _report_changes() -> bool:
    """``browser.report_changes``, read fresh for each op. Off when it cannot be read."""
    try:
        from kiro_crew.config import KiroCrewConfig

        return KiroCrewConfig.load().browser.report_changes is True
    except Exception:  # noqa: BLE001 - an unreadable setting leaves every result as it was
        return False


def _run_limits() -> tuple[int, int, int]:
    """``browser.run`` ``max_ops``, ``max_repeats`` and ``max_minutes``, read fresh for each op.

    Off (0) when unreadable.
    """
    try:
        from kiro_crew.config import KiroCrewConfig

        run = KiroCrewConfig.load().browser.run
        return run.max_ops, run.max_repeats, run.max_minutes
    except Exception:  # noqa: BLE001 - an unreadable setting leaves every op as it was
        return 0, 0, 0


def frame_ops(hub: LiveHub, key: str, *, caller_key: str | None = None) -> Any:
    """The cross-origin frames of *key*'s tab, through its live stream's session.

    ``None`` unless a stream runs on the tab the session is bound to: the frames'
    child sessions hang off that stream (``browser_harness.frames``). With
    *caller_key*, every CDP send asks the ceiling first (:class:`_GatedRelay`).
    """
    from kiro_crew.browser_harness.frames import FrameOps

    sess = hub.get(key)
    stream = sess.stream if sess is not None else None
    registry = getattr(stream, "frames", None)
    if stream is None or registry is None or not stream.session_id:
        return None
    if stream.target_id != hub.target_of(key):
        return None
    relay = stream.relay if caller_key is None else _GatedRelay(stream.relay, caller_key)
    return FrameOps(relay, stream.session_id, registry, harness_ops.WALKER_SOURCE)


def committed_url_allowed(url: str, own_origins: Iterable[str] = ()) -> bool:
    """The navigate gate, judged in the gateway: the URL asked for and where it LANDED.

    The predicate the shim applies to the requested URL (``browser_harness.url_gate``),
    with the operator's loopback allowlist read fresh and the gateway's own port
    refused, plus what only the gateway knows: *own_origins*, the origins it trusts
    as itself, refused too, and the ones the owner named in this chat (``chat_origins``).
    Fail-CLOSED: a config read failure admits only public targets, an unknown port no local one.
    """
    allowed, port = _local_origins_and_port()
    try:
        return url_gate.url_allowed(url, allowed, port, own_origins)
    except ValueError:  # an address the URL parser cannot read is no page to open
        return False


def _local_origins_and_port() -> tuple[frozenset[str], int | None]:
    """The operator's ``dashboard.browser_local_origins``, read fresh, and the gateway's port.

    Fail-CLOSED: a config read failure gives no origins, an unknown port ``None``.
    """
    try:
        from kiro_crew.config import KiroCrewConfig

        raw = getattr(KiroCrewConfig.load().dashboard, "browser_local_origins", [])
        allowed = (
            frozenset(e for e in raw if isinstance(e, str))
            if isinstance(raw, list)
            else frozenset()
        )
    except Exception:  # noqa: BLE001 - a config read failure must not widen the gate
        allowed = frozenset()
    try:
        from kiro_crew import mcp_core

        port: int | None = mcp_core._api_port()
    except Exception:  # noqa: BLE001 - unknowable port -> no local target is provably safe
        port = None
    return allowed, port


def _is_listed_origin(url: str) -> bool:
    allowed, port = _local_origins_and_port()
    try:
        return url_gate.target_is_allowed_local(url, allowed, port)
    except ValueError:
        return False


async def check_listed_host(url: str, mapped: frozenset[str] = frozenset()) -> Any:
    """``host_vet.check_url``, except for an origin the operator listed (``None``: no name to judge).

    A listed name (``myapp.test:80``) answers loopback by design, so resolving it
    would refuse the very origin the operator added.

    *mapped* are the names the running browser resolves to loopback itself
    (``HarnessSupervisor.loopback_names``). Such a name is never looked up: its listed
    origin is pinned to :data:`LOOPBACK_MAP_ADDRESS`, the address the browser dials
    and ``http_get`` is pinned to, and any other port on it (the gateway's own
    included), or a name taken off the list since the browser started, reaches this
    computer and is refused.
    """
    name_is_mapped = _mapped_name(url, mapped)
    if await _listed_name(url):
        return host_vet.HostCheck(False, (LOOPBACK_MAP_ADDRESS,)) if name_is_mapped else None
    if name_is_mapped:
        return host_vet.HostCheck(True, ())
    return await host_vet.check_url(url)


async def listed_landing_inward(
    url: str, remote_of: Callable[[str], Any], mapped: frozenset[str] = frozenset()
) -> bool:
    """``host_vet.landing_inward``, never inward for a listed origin, always for an unlisted
    one on a name the browser maps (:func:`check_listed_host`)."""
    if await _listed_name(url):
        return False
    if _mapped_name(url, mapped):
        return True
    return await host_vet.landing_inward(url, remote_of)


def _mapped_name(url: str, mapped: frozenset[str]) -> bool:
    name = url_gate.public_dns_name(url) if mapped else None
    return name is not None and name in mapped


async def _listed_name(url: str) -> bool:
    # Only a URL host_vet would resolve needs the list; it is read off the loop.
    if url_gate.public_dns_name(url) is None:
        return False
    return await asyncio.to_thread(_is_listed_origin, url)


def _site_gate(sites: tuple[str, ...], own_origins: tuple[str, ...] = ()) -> Any:
    """:func:`committed_url_allowed`, narrowed to the pages *sites* name."""

    def _allowed(url: str) -> bool:
        return committed_url_allowed(url, own_origins) and url_matches(sites, url)

    return _allowed


#: The shared governance read check, kept under this name as the browser's patch seam.
_read_permitted = read_permitted


def session_app(request: web.Request, key: str) -> str:
    """The app that owns the dashboard slot *key*, or ``""`` (no slot, or a person's)."""
    return slot_app(_request_state(request), key)


def slot_app(state: Any, key: str) -> str:
    """:func:`session_app`, read off the dashboard *state* itself."""
    slots = getattr(state, "_slots", None) or {}
    slot = slots.get(key) if isinstance(slots, dict) else None
    return str(getattr(slot, "_app", "") or "")


async def session_sites(request: web.Request, key: str, *aliases: str) -> tuple[str, ...]:
    """:func:`slot_sites` for the dashboard state *request* carries."""
    return await slot_sites(_request_state(request), key, *aliases)


async def slot_sites(
    state: Any, key: str, *aliases: str, app: str | None = None
) -> tuple[str, ...]:
    """The approved ``browserSites`` of the app that owns slot *key*; empty for any other.

    The tool gate approves such a session's ``browser`` calls without a card
    (``hooks._tier_app_browser_sites``), so its ops are held to these pages
    whoever approved them. Read fresh per op, off the loop: a revoke lands at the
    next op. A slot the gate approved a call for in this process (*key* or one of
    *aliases*, the caller's own spelling) stays held once its sites are gone:
    :data:`browser_sites.NO_PAGES`, which admits no page, so a call approved before
    the revoke never runs unconfined. *app* names the owner when the caller resolved
    it already (a session under the app's prefix that is no slot).
    """
    app = slot_app(state, key) if app is None else app
    sites = await asyncio.to_thread(app_browser_sites, app) if app else ()
    if not sites and browser_sites.session_was_granted(
        key, *(a.removeprefix("dashboard:") for a in aliases)
    ):
        return browser_sites.NO_PAGES
    return sites


#: The refusal a held slot (:data:`browser_sites.NO_PAGES`) answers with: what happened
#: and how it ends. The hold lasts only while the app has no approved site.
SITES_REVOKED_TEXT = (
    "this app's approved browsing sites were withdrawn (the app was disabled or "
    "uninstalled, its trust was removed, or its site approval was dropped), so this "
    "chat opens no page; enable the app and approve its sites again on the app's page, "
    "and this chat browses those pages again"
)


def _off_site_url(op: str, args: dict[str, Any], sites: tuple[str, ...]) -> str | None:
    """The URL *op* would open that *sites* do not name, or None (the tool gate's reading)."""
    _readable, url = browser_call_url({"op": op, "args": args})
    if url is None or url_matches(sites, url.strip()):
        return None
    return url[:120]


async def _supervisor(hub: LiveHub, key: str) -> Any:
    """The gateway's supervisor with the daemon running, or None when not installed.

    The wait for ``ensure()`` is bounded and watched: while the supervisor reports
    ``waiting_allow`` the card is told so, which is how the person learns that
    Chrome is asking for a click.
    """
    home = config_dir()
    if not harness_ops.browsing_available(home):
        return None
    sup = importlib.import_module("kiro_crew.browser_harness.supervisor")
    instance = sup.get_supervisor(home)
    task = instance.ensure_in_background()
    deadline = asyncio.get_running_loop().time() + ENSURE_TIMEOUT_S
    told_allow = False
    while True:
        done, _pending = await asyncio.wait({task}, timeout=_ENSURE_POLL_S)
        if done:
            if task.cancelled():
                # Someone else stopped the start (Disconnect, or a policy stop).
                raise _StartStopped("the browser start was stopped")
            if task.exception() is not None:  # no browser came up: end the Allow step or page
                _end_allow_wait(hub, key, live=True)
            task.result()  # raises what ensure() raised
            return instance
        # ``status()`` stats the install marker and, before the first start settles
        # the browser choice, runs the discovery probes: off the loop, like ``_start``.
        status = await asyncio.to_thread(instance.status)
        if status.get("connection") == sup.WAITING_ALLOW and not told_allow:
            told_allow = True
            browser = status.get("browser") or {}
            hub.set_state(
                key,
                STATE_WAITING_ALLOW,
                browser=browser.get("kind"),
                headless=browser.get("headless"),
            )
        if asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError(str(status.get("detail") or "the browser did not come up in time"))


class _StartStopped(RuntimeError):
    """The background start this op waited on was cancelled by another caller."""


def _end_allow_wait(hub: LiveHub, key: str, *, live: bool = False) -> None:
    """A start parked on Chrome's Allow sheet put the card in waiting_allow: end it.
    ``live``: the start failed, so a page an earlier op left live ends too."""
    sess = hub.get(key)
    ended = {STATE_WAITING_ALLOW, STATE_LIVE} if live else {STATE_WAITING_ALLOW}
    if sess is not None and ended & {sess.state, sess.queued_state}:
        hub.set_state(key, STATE_ERROR)


def _start_denied(request: Any, hub: LiveHub, key: str) -> tuple[dict[str, Any], int]:
    """The op's answer when a deny stopped the browser before it came up."""
    _end_allow_wait(hub, key)
    _audit(request, "denied", DENIED_CODE)
    return {"ok": False, "code": DENIED_CODE, "error": DENIED_TEXT}, 403


def _open_turn(hub: LiveHub, key: str) -> None:
    """The first browser op of a turn opens the card's turn; later ops join it.

    A session whose turn is over but still streams (the person reopened the
    finished card, or held the browser past the turn's end) is NOT a turn to join:
    the op opens a new one, and the running stream carries over to it.
    """
    sess = hub.get(key)
    if sess is None or not sess.turn_id or sess.state == STATE_DONE or sess.turn_over:
        hub.turn_started(key, uuid.uuid4().hex)


async def _bind_target(
    hub: LiveHub, key: str, supervisor: Any, call: Any = None, *, read_only: bool = False
) -> str:
    """Make THIS session's own tab its window's current tab before an op runs.

    Each chat's window has its own daemon owner (``browser_harness.windows``), so a
    helper acts on that window's current tab and no other chat's. The rule: a session
    keeps the tab it was bound to while the browser still has it; a session with no
    live tab adopts its window's current tab if that is an agent tab no other session
    owns, else opens its own in a new window (``windows.open_tab``). A fresh window
    has no current tab (the relay refuses the blank tab the daemon would open for a
    new owner), so a new chat always gets a new window, and never the person's tab.
    Called under the window's lock, so the switch and the op that follows are one step
    of this chat, while other chats run beside it.

    Under ``browser.isolation: per_session`` a session binds only a tab of its own
    browser context, created on its first isolated op and seeded with the edition's
    credentials; every tab it opens, ``tabs new`` included, opens in that context
    (``LiveHub.context_of``, read by ``browser_windows.window_call``). A session keeps
    a tab only in the context it browses in now, so after a flip of the setting either
    way the first op opens a new tab rather than keep one from the other side. An
    unreadable setting refuses the op (:class:`session_contexts.IsolationUnknown`).

    A read-only app's session (*read_only*) always binds in a context of its own,
    whatever the setting says, and that context is bare: marked on the relay before
    any await, so no seed and no credential refresh fills it, set up once with
    downloads denied and dialogs dismissed (``session_contexts.prepare_bare``), and its
    tabs and storage discarded at the start of each new card turn.

    The context and its seed live on one relay, and a helper call restarts a dead
    daemon onto a fresh relay (``supervisor.call`` goes through ``ensure()``), on
    which neither exists: the tab would then open in the shared default context with
    isolation still on. So the browser is brought up BEFORE the relay is read, and
    that relay is recorded on the session (``LiveHub.bind_context``) as the pin every
    helper of the op, the bind's own included, is checked against
    (``caller_checked_call``): a restart in between refuses the op
    (``BrowserRestarted``).
    """
    call = browser_windows.window_call(supervisor, key, hub) if call is None else call
    if not read_only and not session_contexts.per_session():
        relay = getattr(supervisor, "relay", None)
        if relay is not None and relay.session_context(key) in relay.bare_contexts:
            await relay.dispose_session_context(key, require_success=True)
        hub.bind_context(key, "")
        return await _bind(hub, key, supervisor, call, context="")
    relay = (await supervisor.ensure()).relay
    turn = str(getattr(hub.get(key), "turn_id", "") or "") if read_only else ""
    if old := relay.session_context(key):
        was_bare = old in relay.bare_contexts
        if was_bare != read_only or (read_only and turn and relay.bare_contexts[old] != turn):
            await relay.dispose_session_context(key, require_success=True)
    context, fresh_context = await relay.ensure_session_context(key)
    if read_only and fresh_context:
        # No await since the context was named: a refresh cannot fill it first.
        relay.bare_contexts[context] = turn
    hub.bind_context(key, context, relay)
    try:
        if fresh_context:
            if read_only:
                await session_contexts.prepare_bare(relay, context)
            await supervisor.seed_context(relay, context)
        return await _bind(hub, key, supervisor, call, context=context)
    except BaseException:
        if fresh_context:
            # A context that never got its seed and its first tab is not kept, so
            # the next op starts it over rather than read it as settled.
            await relay.dispose_session_context(key)
        raise


async def _bind(hub: LiveHub, key: str, supervisor: Any, call: Any, *, context: str) -> str:
    """Bind *key* to a tab in *context*: ``""`` is the shared default context.

    Only in the default context may a session adopt its window's current tab.
    """
    relay = getattr(supervisor, "relay", None)
    ledgered = set(_ledgered_targets(supervisor))
    if relay is not None:
        ledgered = set(session_contexts.in_context(relay, ledgered, context))
    try:
        tab = await call("current_tab")
    except HelperError:
        # The window has no current tab (a fresh window: the relay refuses the blank
        # tab the daemon would open; or the person closed it), so this session binds
        # another of its own or opens one.
        tab = None
    current = ""
    if isinstance(tab, dict):
        current = str(tab.get("targetId") or tab.get("target_id") or "")
    mine = hub.target_of(key)
    if mine and mine in ledgered:
        if current == mine or await _switch_to_bound(key, relay, call, mine, ledgered):
            return mine
    opener = _live_opener(hub, key, relay, mine, ledgered)
    if opener:
        # The session was on a popup that closed (a sign-in window that finished):
        # it goes back to the tab that opened it, not to a fresh blank one.
        if current != opener:
            await call("switch_tab", target=opener, activate=False)
        hub.bind_target(key, opener)
        hub.note_tab_moved(key, {"popup_closed": {"target_id": mine, "returned_to": opener}})
        return opener
    owner = hub.owner_of_target(current) if current else None
    if not context and current and current in ledgered and owner in (None, key):
        # The window's own current tab, an agent tab no other session holds.
        hub.bind_target(key, current)
        return current
    created = await call("new_tab", url="about:blank")
    target = str(created or "")
    if not target:
        raise RuntimeError("the browser opened no tab for this session")
    hub.bind_target(key, target)
    return target


async def _switch_to_bound(key: str, relay: Any, call: Any, mine: str, ledgered: set[str]) -> bool:
    """Switch the daemon to *key*'s bound tab *mine*; ``False`` when the browser lost it.

    The ledger drops a tab on ``Target.targetDestroyed``; a close that event never
    reported leaves a tab the browser does not have, and a switch to it fails on
    every op of this chat until the ledger is rebuilt. Only the browser's own
    target list says the tab is gone: then the ledger forgets it, *ledgered* too,
    and the caller binds the way an observed close does. Any other failure, and
    one the browser cannot be asked about, is re-raised.
    """
    try:
        await call("switch_tab", target=mine, activate=False)
    except HelperError:
        if relay is None or await _browser_has_target(relay, mine) is not False:
            raise
        logger.info("browser: %s's tab %s is gone from the browser; rebinding", key, mine)
        relay.forget_target(mine)
        ledgered.discard(mine)
        return False
    return True


def _restarted() -> dict[str, Any]:
    return harness_ops.refusal(
        "browser_restarted", "the browser restarted during the op; its context is gone"
    )


def _live_opener(hub: LiveHub, key: str, relay: Any, target: str, ledgered: set[str]) -> str:
    """The nearest still-open tab of *key*'s that opened *target*, or ``""``."""
    seen: set[str] = set()
    opener = _opener_of(relay, target) if relay is not None and target else ""
    while opener and opener not in seen:
        if opener in ledgered and hub.owner_of_target(opener) in (None, key):
            return opener
        seen.add(opener)
        opener = _opener_of(relay, opener)
    return ""


async def follow_popup(
    hub: LiveHub,
    key: str,
    supervisor: Any,
    call: Any,
    url_allowed: Callable[[str], bool] = committed_url_allowed,
) -> dict[str, Any] | None:
    """Move *key* onto a popup its tab opened since the last look; describe it.

    A sign-in button that opens its own window leaves the agent on the page behind
    it, where nothing happens, so the newest popup becomes the session's tab, as a
    person's browser would bring it to the front. Returns what the op's answer
    carries (``target_id``, plus ``url`` and ``title`` when the navigate gate admits
    the address), or ``None`` when no popup opened. The gate is still applied to the
    page itself when the stream follows the tab (:func:`follow_current_tab`).

    Only a popup in the context the op's bind put *key* in is followed: after a
    flip of ``browser.isolation``, a popup the chat's tab from the other side opens
    is still the chat's (its end closes it), but the chat never moves onto it.
    """
    relay = getattr(supervisor, "relay", None)
    claimed = claim_popups(hub, key, relay)
    if relay is None or not claimed:
        return None
    followable = session_contexts.in_context(relay, claimed, hub.context_of(key))
    if not followable:
        return None
    popup = followable[-1]
    await call("switch_tab", target=popup, activate=False)
    hub.bind_target(key, popup)
    view: dict[str, Any] = {"target_id": popup}
    try:
        tab = await call("current_tab")
    except HelperError:
        hub.note_tab_moved(key, {"popup": view})
        return view
    url = str(tab.get("url") or "") if isinstance(tab, dict) else ""
    allowed = await asyncio.to_thread(url_allowed, url)
    if url and allowed:
        view["url"] = url[:POPUP_URL_CAP]
        view["title"] = str(tab.get("title") or "")[:POPUP_TITLE_CAP]
    hub.note_tab_moved(key, {"popup": view})
    return view


#: How long a failed op waits for the browser to report its popup gone. Chrome's
#: ``targetDestroyed`` can trail the daemon's lost session by a few frames.
POPUP_CLOSE_GRACE_S = 1.0
_POPUP_CLOSE_POLL_S = 0.05


async def _bound_popup_gone(
    hub: LiveHub, key: str, supervisor: Any, *, sleep: Any = asyncio.sleep
) -> str:
    """*key*'s bound tab, when it is a popup that left the ledger, else ``""``.

    Waits up to :data:`POPUP_CLOSE_GRACE_S` for the browser to report it gone.
    """
    relay = getattr(supervisor, "relay", None)
    popup = hub.target_of(key)
    if relay is None or not popup or not _opener_of(relay, popup):
        return ""
    waited = 0.0
    while popup in set(_ledgered_targets(supervisor)):
        if waited >= POPUP_CLOSE_GRACE_S:
            return ""
        await sleep(_POPUP_CLOSE_POLL_S)
        waited += _POPUP_CLOSE_POLL_S
    return popup


async def _popup_closed_under_op(
    hub: LiveHub, key: str, supervisor: Any, call: Any, *, sleep: Any = asyncio.sleep
) -> dict[str, Any] | None:
    """The answer for an op whose own action closed its popup, or ``None``.

    Only a failure of the op itself reaches here, never one of the bind before it.
    Only a popup counts (:func:`_bound_popup_gone`). Then the session returns to
    its opener and the op answers ``ok`` with ``popup_closed``; any other failure
    stays the error it was.
    """
    relay = getattr(supervisor, "relay", None)
    popup = await _bound_popup_gone(hub, key, supervisor, sleep=sleep)
    if not popup:
        return None
    ledgered = set(_ledgered_targets(supervisor))
    opener = _live_opener(hub, key, relay, popup, ledgered)
    if not opener:
        return None
    try:
        await call("switch_tab", target=opener, activate=False)
    except Exception:  # noqa: BLE001 - the next op's bind retries the switch
        logger.debug("browser: returning to the opener of a closed popup failed", exc_info=True)
    hub.bind_target(key, opener)
    return {
        "ok": True,
        "popup_closed": {
            "target_id": popup,
            "returned_to": opener,
            "hint": "the popup window closed during this action (for example a "
            "finished sign-in); ops now run on the tab that opened it. Snapshot it.",
        },
    }


async def follow_current_tab(
    hub: LiveHub,
    key: str,
    supervisor: Any,
    *,
    caller_key: str | None = None,
    sites: tuple[str, ...] = (),
    own_origins: tuple[str, ...] = (),
) -> dict[str, Any] | None:
    """Point the session's stream at the daemon's current tab; update the address pill.

    One cheap IPC call (``current_tab``) per op. A new target (first op, ``tabs
    new``/``switch``) starts or restarts the screencast on it; the same target only
    refreshes url and title. Failures are logged, never surfaced: the op itself
    already answered. The one exception is a browser restarted since the session's
    bind pinned a relay (``LiveHub.bound_relay``): the follow refuses with
    ``browser_restarted`` instead of streaming the new browser's default context.
    """
    relay = getattr(supervisor, "relay", None)
    if relay is None:
        return None
    bound = hub.bound_relay(key)
    if bound is not None and bound is not relay:
        # The browser restarted after the bind: the tab on the new relay is the
        # default context's, not this chat's to stream, and the op's own answer
        # may have read the restart as a failed step rather than named it.
        return _restarted()
    call = (
        browser_windows.window_call(supervisor, key, hub)
        if caller_key is None
        else caller_checked_call(supervisor, caller_key, hub, key)
    )
    try:
        tab = await call("current_tab")
    except BrowserRestarted:
        return _restarted()
    except Exception:  # noqa: BLE001 - the card is best-effort beside the op
        logger.debug("browser live: current_tab failed", exc_info=True)
        return None
    if not isinstance(tab, dict):
        return None
    target = str(tab.get("targetId") or tab.get("target_id") or "")
    if not target:
        return None
    url = str(tab.get("url") or "")
    title = str(tab.get("title") or "")
    sess = hub.get(key)
    # The op may have moved the daemon (``tabs new``, ``tabs switch``): the tab it
    # is on now is this session's, unless another session already owns it -- and
    # then it is NOT this card's to show either: streaming it would put chat A's
    # page on chat B's card and route B's takeover input onto A's tab, around the
    # fence ``_bind_target`` built. The next op re-binds B to its own tab.
    owner = hub.owner_of_target(target)
    if owner not in (None, key):
        logger.debug("browser live: current tab %s belongs to %s, not streamed", target, owner)
        return None
    # A popup that has not committed its first document reports url "": it is left
    # to load (not sent to about:blank) but not streamed either, so no frame of the
    # page it lands on is published before a later follow judges that URL. Only the
    # exact string passes: a missing or non-string url is still judged.
    if tab.get("url") == "":
        if target in set(_ledgered_targets(supervisor)):
            hub.bind_target(key, target)
        await hub.stop_stream(key)
        return None
    if tab.get("url") != "about:blank":
        try:
            refused = await harness_ops._refuse_committed_url(
                build_context(
                    key,
                    supervisor,
                    hub,
                    caller_key=caller_key,
                    sites=sites,
                    own_origins=own_origins,
                ),
                url,
            )
        except BrowserRestarted:
            # The browser stopped as the tab was read: its gate cannot judge the page.
            return _restarted()
        if refused is not None:
            await hub.stop_stream(key)
            hub.page_changed(key, url="about:blank", title="")
            return refused
    if target in set(_ledgered_targets(supervisor)):
        hub.bind_target(key, target)
    stream = sess.stream if sess is not None else None
    if stream is not None and getattr(stream, "target_id", None) == target:
        hub.page_changed(key, url=url, title=title)
        return None
    browser: dict[str, Any] = {}
    if hasattr(supervisor, "status"):
        browser = (await asyncio.to_thread(supervisor.status)).get("browser") or {}
    _live_handlers().refresh_live_config(hub)
    try:
        await hub.start_stream(
            key,
            relay,
            target,
            browser=str(browser.get("kind") or "kiro_chromium"),
            headless=bool(browser.get("headless", True)),
            url=url,
            title=title,
        )
    except Exception:  # noqa: BLE001 - a screencast that will not start leaves the op intact
        logger.debug("browser live: start_stream failed", exc_info=True)
    return None


async def api_browser_op(request: web.Request) -> web.Response:
    """POST /api/browser/op -- see the module docstring."""
    if request.get("internal_auth") is not True:
        _audit(request, "denied", "internal-secret authentication required")
        return web.json_response({"error": "loopback only", "code": "loopback_only"}, status=403)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    op = body.get("op")
    args = body.get("args")
    session_key = body.get("session_key")
    if not isinstance(op, str) or op not in harness_ops.OPS:
        return web.json_response({"error": "unknown op", "code": "bad_op"}, status=400)
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return web.json_response(
            {"error": "args must be an object", "code": "args_must_be_object"}, status=400
        )
    if not isinstance(session_key, str) or not session_key:
        return web.json_response(
            {"error": "session_key required", "code": "session_key_required"}, status=400
        )
    if (mismatched := await session_key_refusal(request, session_key)) is not None:
        return mismatched
    approval = body.get("approval")
    answer, status = await run_browser_op(
        session_key,
        op,
        args,
        state=_request_state(request),
        caller=request,
        approval=approval if isinstance(approval, str) else "",
    )
    if status == 403:
        # The one answer that is not 200: a browse deny before the op started.
        return web.json_response(
            {"ok": False, "code": DENIED_CODE, "error": DENIED_TEXT}, status=403
        )
    return web.json_response(answer)


class GatewayCaller:
    """The audit identity of a caller inside the gateway (an app's ``PagePort``).

    :func:`_audit` reads a request's ``user``, ``remote`` and ``path``; this answers
    the same three, so an SDK op writes the same audit row a Bot op does.
    """

    remote = ""

    def __init__(self, user: str, path: str = "app.browser", *, http_app: Any = None) -> None:
        self._user = user
        self.path = path
        #: The gateway's Application, when the caller knows it: read for the trusted
        #: front's origins and nothing else (:func:`_own_origins`).
        self.http_app = http_app

    def get(self, key: str, default: Any = None) -> Any:
        return self._user if key == "user" else default


def _request_state(request: web.Request) -> Any:
    app: Any = getattr(request, "app", None)  # a GatewayCaller has none
    return app.get("state") if hasattr(app, "get") else None


#: Refused before the op reaches the browser: the address it asked to open is not
#: one the navigate gate admits (:func:`committed_url_allowed`).
URL_BLOCKED_TEXT = (
    "the browser only opens public http(s) pages other than this dashboard, plus the "
    "local origins the user listed under Settings -> Browser -> More -> Local "
    "addresses (exact host:port, such as localhost:5173 or myapp.test:80); this "
    "address is refused"
)


async def run_browser_op(
    session_key: str,
    op: str,
    args: dict[str, Any],
    *,
    state: Any = None,
    caller: Any = None,
    approval: str = "",
) -> tuple[dict[str, Any], int]:
    """Run one browser op for *session_key* through every gate; ``(answer, http_status)``.

    The one door every browser op goes through: the ``/api/browser/op`` route (the
    Bot's ``browser`` tool) and an app's ``PagePort`` (``apps/browser_page_port.py``)
    both call it, so no gate has two copies. In order: the ``capabilities.browse``
    check for *session_key*, then for each agent it runs as that has a ``task``
    profile; the navigate gate on the address the op asks to open
    (before the browser starts, so a refused address is never requested); an app
    slot's approved ``browserSites``; the takeover hold; the chat's window (a slot
    under the cap, then its lock: :func:`browser_windows.enter`); the second browse
    check after the lock;
    the per-session fence shared with takeover; the tab binding; and the per-caller
    checks of :func:`caller_checked_call` and :class:`_GatedRelay`.

    *session_key* is the caller's runtime session key (``dashboard:<slot>`` for a
    dashboard slot), which governance binds on. *state* is the dashboard state, read
    for the slot's owning app. *caller* is the audit identity: the route's request,
    or a :class:`GatewayCaller`. *approval* is the answered card a ``js``, ``cdp``
    or ``http_get`` call runs under (:mod:`browser_card_ask`). Answers are the
    route's own bodies; the status is 403 only for a browse deny before the op
    started, else 200.
    """
    # The audit identity every helper below reads (``_audit`` takes a request's shape).
    request: Any = caller if caller is not None else GatewayCaller("gateway")
    # ``APP_OPS`` are an app's read ops: an in-gateway caller's only, never the route's.
    known = op in harness_ops.OPS or (
        op in harness_ops.APP_OPS and isinstance(request, GatewayCaller)
    )
    if not known or not isinstance(args, dict):
        return {"error": "unknown op", "code": "bad_op"}, 400
    # Taken out first, so no card, digest or recording holds it.
    copy = args.get(COPY_ARG)
    args = {name: value for name, value in args.items() if name != COPY_ARG}
    from kiro_crew.dashboard.handlers.browser_card_ask import note_arrival

    # Before any await: a Bot's wake stopped while this call waits stays one.
    note_arrival(state, session_key, request)
    # The shim asked (and audited) the same row before posting; this is the
    # gateway's own check, which a direct POST cannot skip and which fails closed.
    denied = await browse_refusal(session_key=session_key, audit=False)
    if denied is not None:
        _audit(request, "denied", DENIED_CODE)
        return {"error": DENIED_TEXT, "code": DENIED_CODE}, denied.status
    from kiro_crew.dashboard.handlers.messaging import _caller_agents

    # The shim knows no agent: an agent's own profile is asked here. A refusal ends
    # only this op; the browser goes on serving every other chat.
    agents = _caller_agents(state, session_key) if state is not None else ()
    if bool(agents) and await asyncio.to_thread(agents_deny_browse, session_key, agents):
        _audit(request, "denied", DENIED_CODE)
        return {"error": DENIED_TEXT, "code": DENIED_CODE}, 403
    key = live_session_key(session_key)
    # A read-only app's session runs read ops only, whoever approved the call: before
    # the card, the hold and the browser start, so no answer and no caller lifts it.
    owner_app = slot_app(state, key) or await asyncio.to_thread(prefix_app, state, key, session_key)
    mode = (
        await asyncio.to_thread(browser_sites.app_browser_mode, owner_app) if owner_app else "act"
    )
    if mode == "unknown":
        _audit(request, "denied", browser_sites.READ_ONLY_CODE)
        return (
            harness_ops.refusal(
                browser_sites.READ_ONLY_CODE, "The app's browser mode could not be read; try again."
            ),
            200,
        )
    read_only = mode == "read_only"
    if owner_app:
        # Before the turn opens, so the card's first event already hides the take-over.
        get_live_hub().set_read_only(key, read_only)
    children = _child_apps(state, session_key)
    for app in children:
        if await asyncio.to_thread(browser_sites.app_browser_read_only, app):
            _audit(request, "denied", browser_sites.READ_ONLY_CODE)
            return (
                harness_ops.refusal(
                    browser_sites.READ_ONLY_CODE, "This app's subagents have no browser."
                ),
                200,
            )
    if read_only and not browser_sites.read_only_op_allowed(
        op, args, app_op=isinstance(request, GatewayCaller)
    ):
        _audit(request, "denied", browser_sites.READ_ONLY_CODE)
        return harness_ops.refusal(browser_sites.READ_ONLY_CODE, browser_sites.READ_ONLY_TEXT), 200
    # The shim gates the requested address too, and answers sooner; this copy is the
    # one an in-gateway caller cannot skip. Without it a request to an internal
    # address leaves before the landing check (``_refuse_committed_url``) can refuse.
    _readable, wanted = browser_call_url({"op": op, "args": args})
    own = chat_origins(_own_origins(request), state, session_key)
    # Off the loop: the gate reads the operator's local-origins setting from disk.
    if isinstance(wanted, str) and (
        not await asyncio.to_thread(committed_url_allowed, wanted.strip(), own)
        or getattr(await check_listed_host(wanted.strip()), "inward", False)
    ):
        _audit(request, "denied", "url_blocked")
        port = (await asyncio.to_thread(_local_origins_and_port))[1]
        how = how_to_open(wanted, own, state, session_key, port)
        return harness_ops.refusal("url_blocked", URL_BLOCKED_TEXT + how), 200
    hub = get_live_hub()
    sites = await slot_sites(state, key, session_key, app=owner_app)
    if read_only and not sites:
        sites = browser_sites.NO_PAGES
    off_site = _off_site_url(op, args, sites) if sites else None
    if off_site is not None:
        _audit(request, "denied", "site_not_allowed")
        return (
            harness_ops.refusal(
                "site_not_allowed",
                (
                    SITES_REVOKED_TEXT
                    if sites == browser_sites.NO_PAGES
                    else f"{off_site} is not one of the pages this app may browse; "
                    f"open one of its approved sites instead: {', '.join(sites)}"
                ),
            ),
            200,
        )
    if not isinstance(request, GatewayCaller):
        # The card's turn is the Bot's: its turn end folds it. An app's op joins a
        # turn the Bot has open and never opens one, since nothing would end it,
        # and opening one would wipe what the person said for the Bot.
        _open_turn(hub, key)
        browser_continue.began(state, key)
    try:
        supervisor = await _supervisor(hub, key)
    except BrowsingDenied:
        return _start_denied(request, hub, key)
    except _StartStopped as exc:
        if await browse_denied_async(session_key, audit=False):
            return _start_denied(request, hub, key)
        _end_allow_wait(hub, key)
        return {"ok": False, "code": "browser_error", "error": str(exc)}, 200
    except Exception as exc:  # noqa: BLE001 - the browser plane failed to come up
        logger.warning("browser op: supervisor unavailable: %s", exc)
        return {"ok": False, "code": "browser_error", "error": _safe(exc)}, 200
    if supervisor is None:
        from kiro_crew.dashboard.handlers.browser_harness_status import (
            _install_active,
            repair_browser_harness,
        )

        # A job already running (a repair an earlier op or Settings started, or an
        # Install press) is a retry too, not "ask the user to install".
        if state is not None and (await repair_browser_harness(state) or _install_active(state)):
            return {
                "ok": False,
                "code": "browser_repairing",
                "error": "the browser engine is being installed; try again in a minute",
            }, 200
        return (
            {
                "ok": False,
                "code": "not_installed",
                "error": "browsing is not set up on this host; install it from Settings -> Browser",
            },
            200,
        )
    ctx = build_context(key, supervisor, hub, caller_key=session_key, sites=sites, own_origins=own)
    ctx.read_only_app = read_only
    # The optional decision-model hooks (``browser.step``), keyed by the caller's own
    # session key -- the identity the gate samples and governance binds on, not the
    # card's slot key. They ask the gate first and run the op exactly as written
    # whenever it answers no.
    # The state resolves the chat's memory mode and store for the site notes.
    ctx.decisions = BrowserDecisions(session_key, state)
    # Plus the decision hooks' and the change report's own ceilings, so neither ever
    # eats into the op's time.
    budget = _op_budget(op, ctx)
    if hub.in_control(key):
        # Answered at once, with ``hold``: the shim parks the tool and polls
        # ``/api/browser/handback`` until the person lets go, then posts the op
        # again. Nothing waits here, so other chats keep browsing meanwhile.
        return _held(request, hub, key, op, interrupted=False)
    from kiro_crew.dashboard.handlers import browser_card_ask

    # An upload or js a person's act grant on this host covers runs with no card; the
    # host goes down to the op, which re-reads the bound tab before the op runs.
    if op == "upload" and (refused := await harness_ops.aim_upload(ctx, args)) is not None:
        browser_host_trust.take_host_approval(key, op, args)  # this call ends here
        _audit(request, "error", str(refused["code"]))
        return refused, 200
    await browser_card_ask.refresh_job_mode(state, session_key, op, approval)
    site = (state, session_key, op, args, request, ctx.upload_frame)
    granted_host = "" if approval else browser_card_ask.site_grant_host(*site)
    ctx.approved_host = granted_host if op in ("upload", "js") else ""
    ctx.upload_copy = copy if isinstance(copy, str) else ""
    # The caller as the tool gate names it: an agent- or app-bound profile narrows too.
    slot = (getattr(state, "_slots", None) or {}).get(key)
    ctx.read_allowed = functools.partial(
        _read_permitted,
        session_key,
        str(getattr(slot, "agent", "") or ""),
        str(getattr(slot, "_app", "") or ""),
    )
    # Read before the gate spends the answer: an Allow sends the files its card listed.
    listed = browser_card_ask.approved_upload(state, approval) if approval else None
    answered = (state, session_key, op, args, approval)
    trusted_host = browser_card_ask.approved_trust_host(*answered)
    allowed_host = trusted_host or browser_card_ask.allowed_page_host(*answered)
    carded = (
        None
        if granted_host
        else await browser_card_ask.gate(
            state, session_key, op, args, approval, ctx, request, supervisor
        )
    )
    if carded is None and allowed_host:
        # The person said yes to this step on the site the tab was on: the op re-reads the
        # bound tab against it first, an upload again after staging and a script again in
        # the page, so a tab that moved while the card waited or later gets nothing.
        granted_host = allowed_host
        ctx.carded_host = allowed_host
    if carded is None and op == "upload" and approval:
        if listed is None:
            carded = harness_ops.refusal("approval_mismatch", "that card listed no files")
        ctx.upload_groups = listed
    # With no card (an act grant, or the chat's trust or YOLO), an upload still sends
    # nothing the strict sandbox hides from the agent: that file goes on the card.
    ctx.upload_strict = op == "upload" and not approval and carded is None
    if carded is not None:
        code = str(carded.get("code") or "")
        _audit(request, "pending" if code == "needs_approval" else "denied", code)
        return carded, 200
    # Bounded so this route always answers inside the shim's budget: an op past the
    # window cap, or queued behind this chat's own slow one, is told so, instead of
    # landing after the tool has already reported it failed.
    busy = await browser_windows.enter(key, supervisor, state)
    if busy is not None:
        _audit(request, "error", "browser_busy")
        return busy, 200
    if state is not None:
        ctx.reporting_tabs = lambda: browser_windows.reporting_tabs(
            state, hub, session_key, getattr(supervisor, "relay", None)
        )
    try:
        # The route's first check may be a whole queued op old by now: ask again for
        # the caller before anything reaches the browser, the credential refresh too.
        late = await _denied_after_op(request, session_key)
        if late is not None:
            return late, 200
        # A retry resolves the site grants and browser context together in the new mode.
        if owner_app and await asyncio.to_thread(browser_sites.app_browser_mode, owner_app) != mode:
            _audit(request, "denied", browser_sites.READ_ONLY_CODE)
            return (
                harness_ops.refusal(
                    browser_sites.READ_ONLY_CODE, "The app's browser mode changed; try again."
                ),
                200,
            )
        for app in children:
            if await asyncio.to_thread(browser_sites.app_browser_read_only, app):
                _audit(request, "denied", browser_sites.READ_ONLY_CODE)
                return (
                    harness_ops.refusal(browser_sites.READ_ONLY_CODE, browser_sites.READ_ONLY_TEXT),
                    200,
                )
        if op in _NAVIGATING_OPS:
            await _refresh_credentials(supervisor)
        # The per-session fence is shared with the person's Take over (LiveHub.claim):
        # a claim waits for this op to leave it (cancelling the op if it is still
        # running), so a takeover never lands inside an op, and the in_control check
        # inside is then the whole story.
        async with hub.op_fence(key):
            mark = hub.op_mark(key)
            result = await _fenced_op(
                request,
                hub,
                key,
                supervisor,
                ctx,
                op,
                args,
                budget,
                caller_key=session_key,
                sites=sites,
                granted_host=granted_host,
            )
    finally:
        browser_windows.leave(key, getattr(supervisor, "relay", None))
    if result is _HELD:
        return _held(request, hub, key, op, interrupted=False)
    if result is _INTERRUPTED:
        hub.record_op(key, op, args, {"ok": False, "code": "interrupted"}, mark)
        return _held(request, hub, key, op, interrupted=True)
    assert isinstance(result, dict)
    if (
        carded is None
        and trusted_host
        and result.get("ok") is True
        # The popup recovery answers ok for an op that never finished in the popup.
        and not result.get("popup_closed")
    ):
        # The step ran on the host the card named, past the tab's re-check (and an
        # upload's second one after staging): only now does the person's site-grant
        # answer become a grant for the session. Any refusal or error stores none.
        browser_card_ask.grant_site(state, session_key, trusted_host)
    if ctx.upload_strict and result.get("code") == "needs_card":
        # The grant does not cover a strict-hidden path: the person's card does.
        carded = await browser_card_ask.open_card(
            state, session_key, op, args, ctx, True, request, supervisor
        )
        _audit(
            request, "pending" if carded.get("code") == "needs_approval" else "denied", "needs_card"
        )
        return carded, 200
    # The turn replay's event for this op: generic, from the step it reported and
    # the result it answered (``browser_harness.recording.agent_event``). An ask
    # records its own ``person`` events instead.
    if op != "ask":
        hub.record_op(key, op, args, result, mark)
    # A note left for a parked poll that never came back to take it reaches this op.
    # The note is the person's word to the Bot: an app's op leaves it for the Bot.
    said = None if isinstance(request, GatewayCaller) else hub.take_handback(key)
    if result.get("ok") and sites and sites != browser_sites.NO_PAGES:
        # An app's own agent browsed: its backend may ask to hear when the media ends.
        from kiro_crew.dashboard.handlers import browser_media_watch  # noqa: PLC0415

        browser_media_watch.ensure_watch(state, key)
    if result.get("ok"):
        answer: dict[str, Any] = {"ok": True, "result": result}
        if said is not None:
            answer["handed_back"] = said
        return answer, 200
    if said is not None:
        result = {**result, "handed_back": said}
    if sites == browser_sites.NO_PAGES and result.get("code") == "redirect_refused":
        # A held slot's page was blanked: say why it is held and how it ends.
        result = {**result, "error": SITES_REVOKED_TEXT}
    return result, 200


#: Ops that can load a new page. Before each, the gateway asks the edition's
#: credential provider whether its source changed (``browser_harness/credentials.py``),
#: so a sign-in the person just re-ran is in the browser before the page loads.
_NAVIGATING_OPS = frozenset({"navigate", "tabs"})


async def _refresh_credentials(supervisor: Any) -> None:
    """Re-pull credentials whose source changed; never fails the op it precedes."""
    refresh = getattr(supervisor, "refresh_credentials_if_source_changed", None)
    if refresh is None:
        return
    try:
        await refresh()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the page still loads with what the browser holds
        logger.warning("browser op: credential refresh failed", exc_info=True)


#: ``_fenced_op`` outcomes that are not a result: the person claimed before the op
#: touched the page (the shim holds, then re-posts), or cut it short mid-flight
#: (the shim holds, then reports ``interrupted``; the op is never re-run).
_HELD = object()
_INTERRUPTED = object()


def _held(
    request: Any, hub: LiveHub, key: str, op: str, *, interrupted: bool
) -> tuple[dict[str, Any], int]:
    """The person holds the browser: a refusal the shim turns into a parked wait."""
    _audit(request, "allowed")
    if not isinstance(request, GatewayCaller):
        # The shim now polls for the hand-back: a note the person writes goes to it.
        # An app's call does not wait for one, so it parks nothing.
        hub.park(key)
    if interrupted:
        body = harness_ops.refusal(
            "interrupted",
            f"the user took over the browser while `{op}` was running, so it may not "
            "have finished; take a snapshot to see where the page is before repeating it",
        )
    else:
        body = harness_ops.refusal(
            "user_in_control",
            "the user has taken over the browser; the op runs once they hand it back",
        )
    body["hold"] = True
    return body, 200


async def api_browser_handback(request: web.Request) -> web.Response:
    """POST /api/browser/handback -- has the person handed the browser back yet?

    The parked ``browser`` tool's poll while the person is in control. Same trust
    class as ``/api/browser/op`` (internal secret, strict path). Body
    ``{"session_key": str, "options"?: [str]}`` (``options``: up to four short
    hand-back choices the parked op offers the person). Waits at most
    ``HANDBACK_WAIT_S`` on the hub's release signal (a short long-poll, so a release
    lands within a second or two of the Esc) and answers ``{"released": bool}``,
    plus, once released, ``handed_back``: ``{"choice", "note"}`` the person gave as
    they handed back, or ``null``. That is the person's own words from the card's
    hand-back bar; a poll never carries anything read from the page.
    """
    if request.get("internal_auth") is not True:
        _audit(request, "denied", "internal-secret authentication required")
        return web.json_response({"error": "loopback only", "code": "loopback_only"}, status=403)
    try:
        body = await request.json()
    except Exception:
        body = None
    session_key = body.get("session_key") if isinstance(body, dict) else None
    if not isinstance(session_key, str) or not session_key:
        return web.json_response(
            {"error": "session_key required", "code": "session_key_required"}, status=400
        )
    if (mismatched := await session_key_refusal(request, session_key)) is not None:
        return mismatched
    # A deny ends a parked op: the tool reads the code and stops waiting.
    denied = await browse_refusal(session_key=session_key, audit=False)
    if denied is not None:
        return denied
    hub = get_live_hub()
    key = live_session_key(session_key)
    if "options" in body:
        # The parked op's own hand-back choices, shown on the card's hand-back bar.
        hub.set_handback_options(key, body.get("options"))
    released = await hub.wait_for_release(key, HANDBACK_WAIT_S)
    if hub.hold_over(key):
        # The hub's hold ended with no hand-back inside it standing: what the person
        # said since went to chat, so the op stops here instead of running behind
        # it. A note given to this op before it was taken back again still reaches
        # it here. The end is left in place, so every call parked in this session
        # hears it.
        said = hub.take_handback(key)
        return web.json_response(
            {
                "released": False,
                "hold_over": True,
                "hold_timeout_s": HOLD_TIMEOUT_S,
                "handed_back": said,
                "continues": browser_continue.owe(_request_state(request), key),
            }
        )
    answer: dict[str, Any] = {"released": released, "hold_timeout_s": HOLD_TIMEOUT_S}
    if released:
        hub.handback_seen(key)
        # What the person said as they handed back: their own words, never page content.
        answer["handed_back"] = hub.take_handback(key)
    return web.json_response(answer)


async def _fenced_op(
    request: web.Request,
    hub: LiveHub,
    key: str,
    supervisor: Any,
    ctx: harness_ops.OpContext,
    op: str,
    args: dict[str, Any],
    budget: float,
    *,
    caller_key: str = DASHBOARD_SURFACE_KEY,
    sites: tuple[str, ...] = (),
    granted_host: str = "",
) -> dict[str, Any] | object:
    """:func:`_run_fenced_op`, with any unreported popup tab move on its answer.

    Every answer carries it, a refusal or a failure as much as a success: a chat
    moved onto a popup without being told would aim its next ref at a page it
    never saw.
    """
    answer = await _run_fenced_op(
        request,
        hub,
        key,
        supervisor,
        ctx,
        op,
        args,
        budget,
        caller_key=caller_key,
        sites=sites,
        granted_host=granted_host,
    )
    if op == "ask":
        # A quick ask's text is its outcome alone (``mcp_tools.browser._ask_text``),
        # so the move would be cleared without being shown: it waits for the next op.
        return answer
    # From the request, so a refused html read gets the same cut notice.
    html = op == "read" and args.get("format") == "html"
    return _with_tab_move(hub, key, answer, take=not isinstance(request, GatewayCaller), html=html)


async def _run_fenced_op(
    request: web.Request,
    hub: LiveHub,
    key: str,
    supervisor: Any,
    ctx: harness_ops.OpContext,
    op: str,
    args: dict[str, Any],
    budget: float,
    *,
    caller_key: str = DASHBOARD_SURFACE_KEY,
    sites: tuple[str, ...] = (),
    granted_host: str = "",
) -> dict[str, Any] | object:
    """Bind, run, follow -- under both locks.

    Returns the op's result, or :data:`_HELD` (the person claimed before the op
    touched the page) or :data:`_INTERRUPTED` (the claim cut the op short).
    *caller_key* is the caller's runtime session key, which every helper, frame send
    and closing check asks the ceiling for.
    """
    if hub.in_control(key):
        # Before any tab switch: the person holds this session's tab.
        return _HELD
    sess = hub.get(key)
    if op != "ask" and sess is not None and sess.ask is not None and not sess.ask.outcome:
        # A quick ask waits on the person: until it ends the page is theirs, so a
        # parallel tool call (or a reflex loop) cannot press the robot check or the
        # confirm button, type into the asked field, or move the tab. Checked under
        # both locks, where an ask is put on the card, so it cannot race one.
        return harness_ops.refusal(
            "ask_pending", "a quick ask is waiting for the user; wait for its outcome"
        )

    return await _bound_op(
        request, hub, key, supervisor, ctx, op, args, budget, caller_key, sites, granted_host
    )


async def _bound_op(
    request: web.Request,
    hub: LiveHub,
    key: str,
    supervisor: Any,
    ctx: harness_ops.OpContext,
    op: str,
    args: dict[str, Any],
    budget: float,
    caller_key: str,
    sites: tuple[str, ...],
    granted_host: str = "",
) -> dict[str, Any] | object:
    async def _bind() -> dict[str, Any] | None:
        # The bind comes first: it records the context this op browses in, which
        # decides the popups it may follow. Then a popup that opened after the last
        # op's answer is followed, so this op runs on it.
        try:
            await _bind_target(hub, key, supervisor, ctx.helper, read_only=ctx.read_only_app)
        except (BrowsingDenied, BrowserRestarted, session_contexts.IsolationUnknown):
            raise
        except Exception:
            # The bound popup closed while the bind ran (its ledger snapshot was
            # stale): bind again, now onto its opener, and the op still runs.
            if not await _bound_popup_gone(hub, key, supervisor):
                raise
            await _bind_target(hub, key, supervisor, ctx.helper, read_only=ctx.read_only_app)
        return await follow_popup(hub, key, supervisor, ctx.helper, ctx.url_allowed)

    own = chat_origins(_own_origins(request), _request_state(request), caller_key)
    bound = False
    try:
        await asyncio.wait_for(_bind(), timeout=OP_TIMEOUT_S)
        bound = True
        moved = _refused_for_tab_move(hub, key, op, args, app=isinstance(request, GatewayCaller))
        if hub.in_control(key):
            # A claim landed during the bind; the op has not touched the page yet.
            # Its host-grant note stays for the same call the shim re-posts.
            return _HELD
        # The call's own host-grant note, taken once whatever this op's answer, so a later
        # identical call never inherits it: after the answered card, before a site grant.
        note = browser_host_trust.take_host_approval(key, op, args)
        noted_host = ctx.carded_host or note or granted_host or None
        ctx.approved_host = (noted_host or "") if op in ("upload", "js") else ""
        if op == "ask":
            # A quick ask binds to the card's own stream: make sure one runs on the
            # tab just bound, then put the ask on the card (it never runs ``run_op``).
            refused = await follow_current_tab(
                hub, key, supervisor, caller_key=caller_key, sites=sites, own_origins=own
            )
            if refused is not None:
                _audit(request, "denied", str(refused.get("code") or ""))
                return refused
            from kiro_crew.dashboard.handlers.browser_ask import run_ask
            from kiro_crew.dashboard.handlers.browser_card_ask import asks_nobody

            nobody = asks_nobody(_request_state(request), caller_key, request)
            result = await asyncio.wait_for(
                run_ask(hub, key, args, own_origins=own, asks_nobody=nobody),
                timeout=OP_TIMEOUT_S,
            )
            if result.get("code") == "no_asker":
                # A Bot's job wake: the host refused the card, so the op was not allowed.
                _audit(request, "denied", "no_asker")
                return result
            denied = await _denied_after_op(request, caller_key)
            if denied is not None:
                return denied
            _audit(request, "allowed")
            return result
        if moved is not None:
            # The ref or point the agent sent belongs to the page it left.
            result = moved
        elif off_host := await browser_host_trust.recheck(
            noted_host, op, args, ctx.helper, ctx.upload_frame
        ):
            # Approved for one host, but the tab is on another now (audited below).
            result = off_host
        else:
            # An app's op is not one of the chat's steps: ``browser.run`` counts the Bot's.
            limits = (0, 0, 0) if isinstance(request, GatewayCaller) else _run_limits()
            counted: tuple[Any, run_budget.RunCount] | None = None
            if any(limits):
                sess = hub.get(key)
                if sess is not None:
                    counted = (sess, dataclasses.replace(sess.run))
                    stopped = run_budget.check(
                        sess.run,
                        op,
                        args,
                        max_ops=limits[0],
                        max_repeats=limits[1],
                        max_minutes=limits[2],
                    )
                    if stopped is not None:
                        _audit(request, "denied", run_budget.CODE)
                        return stopped
            hub.page_used(key)
            task = asyncio.ensure_future(
                browser_sign_in.run_op(op, args, ctx, supervisor, caller_key)
            )
            hub.op_started(key, task)
            try:
                result = await asyncio.wait_for(task, timeout=budget)
            except asyncio.CancelledError:
                if hub.op_finished(key):
                    # Cancelled BY a claim, not by our own client leaving: the person
                    # took over mid-op; the op's remaining steps never ran.
                    return _INTERRUPTED
                raise
            finally:
                browser_windows.op_ran(hub, key, op, getattr(supervisor, "relay", None))
            if (
                counted is not None
                and (granted_host or ctx.upload_strict)
                and result.get("code") in ("needs_card", browser_host_trust.SCOPE_CHANGED_CODE)
            ):
                # Turned away before any file went (the card's call, or the tab left the
                # granted host after staging): the run that follows is the one that counts.
                counted[0].run = counted[1]
    except asyncio.TimeoutError:
        _audit(request, "error", "timeout")
        return {"ok": False, "code": "timeout", "error": f"{op} ran past {budget:g}s"}
    except session_contexts.IsolationUnknown as exc:
        _audit(request, "error", "isolation_unknown")
        return harness_ops.refusal("isolation_unknown", _safe(exc))
    except BrowserRestarted as exc:
        # The chat's context went down with the old browser; its next op makes a new one.
        _audit(request, "error", "browser_restarted")
        return harness_ops.refusal("browser_restarted", _safe(exc))
    except BrowsingDenied:
        # A deny landed mid-op: the check that raised it has scheduled the stop
        # (``HarnessSupervisor.call``, ``caller_checked_call``, ``_GatedRelay``).
        _audit(request, "denied", DENIED_CODE)
        return harness_ops.refusal(DENIED_CODE, DENIED_TEXT)
    except Exception as exc:  # noqa: BLE001 - a helper or the daemon raised
        closed = await _popup_closed_under_op(hub, key, supervisor, ctx.helper) if bound else None
        if closed is not None:
            # The op's own click closed its popup (a sign-in window that finished):
            # that is the page working, not the op failing.
            if not hub.in_control(key):
                # The opener may have been sent somewhere the gate refuses as the
                # popup closed: that refusal is the answer, as on the success path.
                refused = await follow_current_tab(
                    hub, key, supervisor, caller_key=caller_key, sites=sites, own_origins=own
                )
                if refused is not None:
                    _audit(request, "denied", str(refused.get("code") or ""))
                    return refused
            denied = await _denied_after_op(request, caller_key)
            if denied is not None:
                return denied
            _audit(request, "allowed")
            return closed
        logger.warning("browser op %s failed: %s", op, exc)
        _audit(request, "error", type(exc).__name__)
        return {"ok": False, "code": "browser_error", "error": _safe(exc)}
    denied = await _denied_after_op(request, caller_key)
    if denied is not None:
        return denied
    if not hub.in_control(key):
        await _follow_popup_after_op(hub, key, supervisor, ctx, op)
    if not hub.in_control(key):
        # Asked again: the person may have taken the tab during the late looks.
        refused = await follow_current_tab(
            hub, key, supervisor, caller_key=caller_key, sites=sites, own_origins=own
        )
        if refused is not None:
            _audit(request, "denied", str(refused.get("code") or ""))
            return refused
    # Once more after the follow's own helpers, so the answer never reports success
    # under a ceiling that denied while it ran.
    denied = await _denied_after_op(request, caller_key)
    if denied is not None:
        return denied
    if result.get("code") == browser_host_trust.SCOPE_CHANGED_CODE:
        _audit(request, "denied", browser_host_trust.SCOPE_CHANGED_CODE)
    else:
        _audit(request, "allowed")
    return result


#: Ops whose page action may open a popup a little after the op answers: a click
#: handler or an Enter that calls ``window.open`` after a fetch. They get
#: :data:`POPUP_LATE_READS` more looks, :data:`POPUP_LATE_POLL_S` apart.
POPUP_LATE_OPS = frozenset({"click", "press_key"})
POPUP_LATE_READS = 3
POPUP_LATE_POLL_S = 0.15


async def _follow_popup_after_op(
    hub: LiveHub,
    key: str,
    supervisor: Any,
    ctx: harness_ops.OpContext,
    op: str,
) -> dict[str, Any] | None:
    """:func:`follow_popup` after the op answered; a failure leaves the answer as it was.

    After a :data:`POPUP_LATE_OPS` op, a popup that is not there on the first look
    is looked for again, a bounded number of times, and never once the person
    holds the tab. A deny that lands here is still caught: the check after it
    reports it.
    """

    async def _look() -> dict[str, Any] | None:
        view = await follow_popup(hub, key, supervisor, ctx.helper, ctx.url_allowed)
        if op not in POPUP_LATE_OPS:
            return view
        for _ in range(POPUP_LATE_READS):
            if view is not None or hub.in_control(key):
                break
            await asyncio.sleep(POPUP_LATE_POLL_S)
            # The op already finished, so a takeover during the wait cancels
            # nothing: it holds the lock and waits on the fence this poll holds.
            if hub.in_control(key):
                break
            view = await follow_popup(hub, key, supervisor, ctx.helper, ctx.url_allowed)
        return view

    try:
        return await asyncio.wait_for(_look(), timeout=OP_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - the op itself already answered
        logger.debug("browser: following a popup after the op failed", exc_info=True)
        return None


async def _denied_after_op(
    request: web.Request, caller_key: str = DASHBOARD_SURFACE_KEY
) -> dict[str, Any] | None:
    """The refusal when a deny landed while an op ran, else ``None``.

    For an op that caught the refusal itself (a reflex loop reads a refused helper as
    an unreadable page) or one whose deny landed after its last helper: the answer
    still says why it stopped, and the browser stops too. It asks for the engine's
    own key and for *caller_key*, the caller's runtime session key, which is the
    only one a surface-bound profile answers to; the route's first check stops the
    browser on that deny as well (``browse_refusal``).
    """
    if not await browse_denied_async(HOST_KEY, audit=False) and not await browse_denied_async(
        caller_key, audit=False
    ):
        return None
    stop_running_harness()
    _audit(request, "denied", DENIED_CODE)
    return harness_ops.refusal(DENIED_CODE, DENIED_TEXT)


def _safe(exc: BaseException) -> str:
    """One line of the failure, bounded, so a daemon traceback never floods the model."""
    text = str(exc).strip().splitlines()
    return (text[0] if text else type(exc).__name__)[:300]
