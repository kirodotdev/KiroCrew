"""The eleven computer-use tools and the single in-gateway dispatch chokepoint.

**Everything in this module runs in the GATEWAY process**, never in the stdio MCP
sidecar. :mod:`kiro_crew.mcp_computer` is a thin shim that resolves the caller's
identity strictly and forwards over loopback; all authorization, all accessibility
and capture work, and all audit happen here. That split is not stylistic:

* ``hooks._governance_denial`` — the PreToolUse gate — is fail-**OPEN** by
  deliberate repo policy, because it gates every tool call on every surface and a
  transient profile-store glitch must not wedge the product. Nothing in this
  module relies on it: it can be skipped entirely (a pre-authorized tool, a
  fail-open evaluation) without weakening anything below.
* The refusals that DO hold for computer use are enforced HERE, in band, on the
  dispatch path every caller goes through — the keystone enable, the
  KiroCrew's-own-window denylist, the secure-field and sensitive-text checks. They
  only work where the OS-resolved app identity and the addressed element's role are
  known, i.e. in this process.

**Ordering inside :func:`_dispatch` is a security property.** Read it as:

1. the keystone primary enable (a refusal that can only deny, and the cheapest —
   a disabled feature must not even enumerate the operator's windows);
1b. the desktop-session refusal (``service.session_refusal_for_call``): the native macOS
   driver, in a process the window server gives no session (a gateway started over
   SSH), the native Windows driver, in a session with no desktop (Session 0, or a
   session id it cannot read), and the private desktop's offer on a Linux gateway
   with none, or its start under the native Linux driver, refuse every tool but
   ``computer_end_turn`` here, before step 2 lists a single window. A backend with no
   refusal here refuses a session it cannot drive inside its own calls, before it
   lists a window. After step 1, so the disabled refusal still wins;
1c. the desktop agent's hold (:mod:`kiro_crew.computer_use.desktop_agent`), for a
   desktop agent caller's mutating verb only: it runs only while the person's run is
   going, and only for that run's own desktop chat and its sub-agents. The person's
   Stop refuses it ("Stopped by the person."), their Pause refuses it ("Paused by the
   person."), and no run at all, another chat's run, or a caller whose key no
   transport attested refuses it ("The desktop request has ended …"), before a window
   is listed: an unattested key is a desktop caller while a desktop turn is live, and
   has no root in any state. One reading (``desktop_agent.desktop_caller``) of the
   key and whether it was attested serves this step and step 3e. Reads still answer;
2. OS identity resolution — the on-screen window list ONLY. The audit record's
   ``app_bundle_id`` / ``app_display_name`` MUST be what the driver resolved, never
   the agent's ``app`` argument, so this precedes step 5. No accessibility tree is
   walked and no pixels are captured in this step;
3. the cached element lookup — an in-memory read of a tree the model was already
   shown. Its own refusals ("call computer_get_state first") are DEFERRED until
   after step 5 so nothing is disclosed before the target policy has run;
3d. the pointer-request shape — one-of(``element_index`` | ``x``+``y``), the
   method/target match and the button enum, resolved into a frozen request whose
   ``click_method`` is CONCRETE. ``auto`` is resolved HERE, upstream of the driver,
   and **never** onto the pointer-moving method: the model must NAME ``global`` for
   the operator's cursor to move at all;
3e. the desktop agent's pointer rule: a desktop agent caller's request whose method
   moves the pointer is refused while the person's input, mouse moves included, is
   under a second old;
4. ``gate.require_computer_use`` — now audit-only, and unconditionally permits.
   Retained as the one place a future edition can reintroduce a decision without
   touching every call site; see :mod:`gate`;
4b. ``gate.require_pointer_move`` — reached only when the resolved method actually
   warps the operator's physical cursor. Also permits by default; an
   ``accessibility`` or ``app_post`` click never reaches it at all;
5. **the always-on target policy (``policy.check_app``) — the real refusal.** The
   built-in denylist floor, which an operator's allow-list can narrow but never
   widen. This is what stops the agent driving Kiro Crew's own window.
   ``computer_launch_app`` is the one verb whose target is not resolved in step 2 —
   it has no window yet, which is the point of it — so it runs the SAME
   ``check_app`` inside its own branch, against an ``AppRef`` synthesized from the
   requested name, BEFORE creating a process. It must be ``check_app`` and not the
   built-in floor alone: the spawn is detached, so a refusal afterwards does not
   un-launch anything, and calling only the floor exempted the operator's own
   ``extra_denied_apps`` / ``allowed_apps`` from the only verb that starts programs;
6. the deferred snapshot-freshness refusal (TTL / missing state), with the window
   read again for an expired snapshot this session held (:func:`_refusal_with_state`);
6b. a coordinate ``auto`` click resolved, on a backend that names
   ``point_click_roles``, to the control its live hit test finds on top at the point,
   confirmed against the cached snapshot by role, title and frame (:mod:`point_click`),
   or refused, or left to the backend that posts such a point (``posts_points``); for a
   desktop agent caller, first the wait for the person (``desktop_agent.person_wait``), and
   what they may have changed, or a point whose snapshot expired meanwhile, is looked at again;
6c. a coordinate gesture on a ``binds_points_to_snapshot`` backend refused when its window
   has no cached snapshot or left its recorded rect (``service.check_point_frame``);
7. fingerprint drift verification against a fresh walk;
8. the input-target policy (secure-field refusal + the sensitive-text scan);
9. the driver call, made by ``service`` once it holds the pointer lane and has run step
   6c and the bounds floor again (``service._aimed``), so no wait splits check and send;
10. the post-action re-walk, made again for a moment while nothing shows yet
   (:mod:`what_changed`), and what it shows in the Effect line;
11. ``gate.apply_observation_ceiling`` + ``policy.redact_result`` on the way out.

**Step 11 applies to REFUSALS too, not only to results.** A refusal is prose about
the operator's desktop: a fingerprint-drift message names the element that moved
(its verbatim accessibility title), a driver failure names the action that failed,
a denied-app refusal names the resolved bundle id. Surfacing any of those verbatim
would make the one path that skips the egress pass the easiest way to read a token
out of a status bar. :func:`_refusal` is therefore the single exit for every
model-facing refusal string, and it applies the SAME two controls in the same
order; the tree a drift or stale refusal carries is rendered after that sentence by
:func:`_render_snapshot`, as any tree is. Refusals that are 100% this package's own
static prose (the primary-enable
refusal, the generic governance denials, the "pass an element_index" hint) are
excluded by construction — they carry no desktop text, and running them through
redaction could only mangle the instruction the model needs.

**No blocking call touches the event loop.** :func:`dispatch_tool` is deliberately
SYNCHRONOUS and blocking (accessibility round-trips to another process, an
in-process JPEG encode, one keystone file read), and it is the caller's job to keep
it off the loop:

* the gateway handler (``dashboard/handlers/computer_use.py``) offloads it once per
  request, so one tool call costs exactly ONE thread hop rather than one per
  native step;
* an async caller with no offload machinery of its own uses :func:`dispatch`,
  which offloads onto the same pool as the handler, through the same
  :func:`~kiro_crew.computer_use.dispatch_pool.run_dispatch`. A hung target
  application can hold only that pool's workers, never the ones the gateway's
  teardown needs, and a call that has not started when the gateway begins to stop
  is refused with :func:`refuse_while_stopping` instead of started.

Verified safe under concurrency: four simultaneous accessibility walks on worker
threads kept the loop responsive for 40/40 heartbeat ticks, because ctypes
releases the GIL around the C call.

Every result is TEXT ONLY. ``validation.build_tool_response`` is the transport's
single exit and cannot express an image content block, so "tree first, relay the
screenshot as a path" is a property of the transport rather than a policy someone
can regress.

The argument vocabulary and the readers that turn a payload into values and pointer
requests live in :mod:`kiro_crew.computer_use.tools_args`, and the response shaping (the
observation ceiling, the redaction and the render of a sentence, the application list and
a window's tree) in :mod:`kiro_crew.computer_use.tools_shape`. This module is their import
path and patch surface (a :mod:`kiro_crew._facade_mirror` facade).
"""

from __future__ import annotations

import functools
import importlib as _importlib
import logging
import sys as _sys
import time
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Collection, Mapping

from kiro_crew import _facade_mirror
from kiro_crew.computer_use import (
    app_identity,
    card_control,
    desktop_agent,
    display_awake,
    effect,
    enable_state,
    gate,
    keymap,
    overlay,
    point_click,
    policy,
    refresh_diff,
    render,
    served_call,
    service,
    structured,
    what_changed,
    window_change,
)
from kiro_crew.computer_use.backend import AlreadyRunning
from kiro_crew.computer_use.dispatch_pool import run_dispatch
from kiro_crew.computer_use.index import ReadAgain
from kiro_crew.computer_use.screencast import active_turn
from kiro_crew.computer_use.tools_args import (
    ARG_ACTION,
    ARG_APP,
    ARG_DIRECTION,
    ARG_ELEMENT_INDEX,
    ARG_KEY,
    ARG_MAX_TREE_DEPTH,
    ARG_MAX_TREE_NODES,
    ARG_PAGES,
    ARG_SCREENSHOT,
    ARG_TEXT,
    ARG_TEXT_LIMIT,
    ARG_VALUE,
    _build_click_request,
    _build_drag_request,
    _opt_bool,
    _opt_int,
)
from kiro_crew.computer_use.tools_shape import (
    _render_apps,
    _render_snapshot,
    _shape_desktop_sentence,
)
from kiro_crew.computer_use.types import (
    ANCHOR_LAUNCH_TARGET,
    AX_PRESS_ACTION,
    AX_RAISE_ACTION,
    CLICK_METHOD_SKY_CLICK,
    DEFAULT_SCROLL_PAGES,
    ERR_UNKNOWN_KEY,
    ERROR_PREFIX,
    MOUSE_BUTTON_LEFT,
    MUTATING_TOOLS,
    OBS_A11Y_TREE,
    OBS_SCREENSHOT,
    OBS_WINDOW_TITLES,
    POST_ACTION_SETTLE_SECS,
    REFUSAL_DISABLED,
    TOOL_CLICK,
    TOOL_DRAG,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TOOL_LAUNCH_APP,
    TOOL_LIST_APPS,
    TOOL_PERFORM_ACTION,
    TOOL_PRESS_KEY,
    TOOL_SCROLL,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    ElementRec,
    KeyParseError,
    LaunchIdentity,
    PolicyConfig,
    PolicyStateError,
    Snapshot,
    SnapshotRequest,
    StaleIndex,
    with_resend_note,
)
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.sel import sel
from kiro_crew.validation import (
    MCP_COMPUTER_SCHEMAS,
    ValidationError,
    coerce_mcp_tool_args,
    validate_tool_args,
)

logger = logging.getLogger(__name__)

# ── Result prose ──
END_TURN_TEXT = "Released every cached window state. Call {tool} again before acting."
#: ``detail`` is the call's own line with its notes and, on a mutation, the Effect line
#: ``service._act`` added; a launch has no Effect line.
ACTION_RESULT_HEADER = "{detail}\n\nRefreshed state:"
#: Stands in for the refreshed tree when the walk after a call that already acted
#: fails. The call's own line, with any pointer or focus note and its Effect line,
#: stays above it: an ``Error:`` reply would tell the model that an action which
#: happened did not, and a retried ``global`` click is a second real click.
REFRESH_UNAVAILABLE = (
    "unavailable. The action above did happen, so call computer_get_state to see its "
    "result before acting again; repeating it would do it twice. The refresh walk "
    "failed: {reason}"
)
#: Ends a drift or stale refusal that carries the window read again, in place of the
#: instruction to read it, and heads the tree under it.
REFUSAL_READ_AGAIN = "Nothing was done. The window as it is now follows; act on its indices."
REFUSAL_STATE_HEADER = "{refusal}\n\nCurrent state:"
ERR_UNKNOWN_TOOL = "unknown computer-use tool '{tool}'."
ERR_INTERNAL = "computer use failed unexpectedly; see the gateway log for details."
#: A call that had not started when the gateway began to stop. It reached no driver,
#: so the model can tell the user plainly that nothing happened.
ERR_STOPPING = (
    "Kiro Crew is stopping, so this call was not started and nothing was sent to the "
    "app. Try it again once Kiro Crew is running."
)

# Tools that address one application and therefore need a resolved OS identity
# before the gate can bound them. ``computer_list_apps`` enumerates every app (it
# has no single target) and ``computer_end_turn`` touches KiroCrew's own cache, so
# both are queried with ``requires_app_identity=False``.
_APP_SCOPED_TOOLS: frozenset[str] = frozenset(
    {
        TOOL_GET_STATE,
        TOOL_CLICK,
        TOOL_DRAG,
        TOOL_TYPE_TEXT,
        TOOL_PRESS_KEY,
        TOOL_SET_VALUE,
        TOOL_SCROLL,
        TOOL_PERFORM_ACTION,
    }
)

# Tools that address ONE element by index, and therefore have a resolved
# ``ElementRec`` for ``policy.check_input_target`` to apply the secure-field
# refusal to. ``computer_click`` is here even though its index is OPTIONAL: when
# one is supplied the resolved element is checked, and when it is not the target
# is a raw coordinate instead (the one-of enforced by
# ``policy.check_click_target``). Every OTHER member requires its index — see
# ``_ELEMENT_REQUIRED_TOOLS`` below — so there is always an element to check.
# ``computer_drag`` is NOT here — it has no element form at all.
_ELEMENT_SCOPED_TOOLS: frozenset[str] = frozenset(
    {
        TOOL_CLICK,
        TOOL_TYPE_TEXT,
        TOOL_PRESS_KEY,
        TOOL_SET_VALUE,
        TOOL_SCROLL,
        TOOL_PERFORM_ACTION,
    }
)
# Element index REQUIRED. Every element-scoped tool now requires it, keyboard tools
# included: an unnamed target has no role or subrole, so the always-on secure-field
# refusal in ``policy.check_input_target`` cannot inspect it and an indexless call
# would type into a focused password box on any ungoverned host. (``computer_click``
# is the one exception — it accepts EITHER an index or x/y coordinates, enforced as
# a one-of by ``policy.check_click_target``.)
_ELEMENT_REQUIRED_TOOLS: frozenset[str] = frozenset(
    {
        TOOL_TYPE_TEXT,
        TOOL_PRESS_KEY,
        TOOL_SET_VALUE,
        TOOL_SCROLL,
        TOOL_PERFORM_ACTION,
    }
)

# Tools that run ``policy.check_input_target``'s SECURE-FIELD refusal.
#
# Wider than "the tools that write text", and the reason is platform-specific.
# ``computer_perform_action`` takes a NAMED action, and on Windows the UIA analogue
# of an arbitrary action is a pattern method: ``LegacyIAccessiblePattern`` exposes
# ``SetValue`` and sits on nearly every node of a real Win32 tree, so an
# un-gated perform-action route could write a password field ``set_value`` is
# refused on. ``computer_scroll`` is included for the weaker reason that scrolling a
# secure field can reveal masked content the tree redacted.
#
# The Windows driver closes the same hole a second way — it accepts only a CLOSED
# set of action names, each mapped to one specific pattern, and never binds the
# Legacy ``SetValue`` slot at all — but defence in depth belongs at the chokepoint
# too: this set governs every backend, including one added later.
_SECURE_TARGET_TOOLS: frozenset[str] = frozenset(
    {
        TOOL_TYPE_TEXT,
        TOOL_SET_VALUE,
        TOOL_PRESS_KEY,
        TOOL_PERFORM_ACTION,
        TOOL_SCROLL,
    }
)


def dispatch_tool(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    session_key: str,
    agent: str = "",
    app: str = "",
    approval_recorded: bool = False,
    attested: bool = False,
    allowed: "card_control.NamedControl | card_control.Judged | None" = None,
) -> str:
    """Run one computer-use tool and return its final, already-shaped text.

    **BLOCKING.** The single entry point the gateway handler calls, from a worker
    thread. Returns prose on success and an ``"Error: ..."`` string on every
    refusal or failure — the prefix is load-bearing, not cosmetic:
    ``mcp_shared.call_tool_with_logging`` classifies it as a failed SEL outcome, so
    a refusal that omitted it would be audited as a success.

    *session_key* is the identity the shim resolved with
    ``mcp_core._resolve_session_key_strict`` (env var, or ``KIROCREW_HOST_PID``
    plus the HMAC sidecar signed with ``sel_hmac.key``, VISIBLE in-sandbox). It
    is used for the AUDIT RECORD and, with *attested*, for the desktop agent's
    treatment, and for no other authorization: an empty value does not refuse,
    because a cron job driving the desktop is a supported flow. It is still never inferred here — the lenient
    resolver walks a file mcp_core itself documents as "agent-writable and therefore
    forgeable", so a guess would put a forgeable identity in the audit trail.

    *attested* is whether the transport attested *session_key* (the gateway handler
    passes the Unix-socket peer check's answer). It decides the desktop agent's
    treatment only (:func:`kiro_crew.computer_use.desktop_agent.desktop_caller`): a key
    no transport attested never has a root, and is a desktop caller while a desktop
    turn is live. ``False`` for every caller that cannot attest the key it names.

    *approval_recorded* is accepted and ignored. The interactive-approval floor was
    removed with the rest of the governance model; the parameter is kept so the
    gateway handler and the tests keep one signature.

    *allowed* is what the yes to this call is for, or what a press that asked nobody was judged
    by (:func:`~kiro_crew.computer_use.card_control.release`), ``None`` for neither.

    Contracted NEVER TO RAISE except for ``PlatformCompositionError``, which
    PROPAGATES: a host that cannot compose its platform context must not have a
    computer-use call quietly degrade to a text refusal. Every other exception
    becomes a generic error string, so a driver or rendering bug cannot escape into
    the caller's request handler.
    """
    # The refusals below render through the observation ceiling too, so they run
    # inside the call's record as well.
    with desktop_agent.calling(session_key, attested=attested):
        try:
            return _dispatch(
                tool_name,
                args,
                session_key=session_key,
                agent=agent,
                app=app,
                approval_recorded=approval_recorded,
                attested=attested,
                allowed=allowed,
            )
        except PlatformCompositionError:
            raise
        except ValidationError as exc:
            detail = f"{exc.field}: {with_resend_note(tool_name, exc.field, exc.message)}"
            return _refusal(
                detail, session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )
        except (StaleIndex, KeyParseError, PolicyStateError, ComputerUseError) as exc:
            # The package's own typed failures are already model-facing PROSE (a stale
            # index names the age, a drift names both identities) — but prose ABOUT the
            # desktop, so it goes through the same exit as every rendered result rather
            # than being surfaced verbatim. See :func:`_refusal`.
            return _refusal(
                str(exc), session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )
        except Exception:
            # Never leak an internal traceback or an arbitrary exception string to
            # the model: it can carry filesystem paths and, from a driver, raw
            # accessibility values.
            logger.exception("computer-use tool %s failed", tool_name)
            return _refusal(
                ERR_INTERNAL, session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )


async def dispatch(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    session_key: str,
    agent: str = "",
    app: str = "",
    approval_recorded: bool = False,
    attested: bool = False,
) -> str:
    """Async wrapper: :func:`dispatch_tool` offloaded off the event loop.

    For an async caller with no offload machinery of its own (an app backend, a
    future in-process surface). The gateway handler does NOT use this — it owns its
    own executor hop, so routing through here would just add a second one.

    On computer use's own pool, not the default executor or the teardown pool: a
    hung target application holds its worker until it answers, and on a shared pool
    a few of those would stall unrelated work. See
    :mod:`kiro_crew.computer_use.dispatch_pool`.
    """
    return await run_dispatch(
        functools.partial(
            dispatch_tool,
            tool_name,
            args,
            session_key=session_key,
            agent=agent,
            app=app,
            approval_recorded=approval_recorded,
            attested=attested,
        ),
        functools.partial(refuse_while_stopping, tool_name, session_key=session_key, agent=agent),
    )


def control_at_point(
    args: Mapping[str, Any], *, session_key: str
) -> "card_control.NamedControl | None":
    """BLOCKING. The control that a click with the validated *args* would press by its point now,
    for the card that asks for it. One with no name, for the reading alone, when it would press
    none, and ``None`` when this session has no reading of the window.

    The click's own lookup (:func:`point_click.resolve`) in that reading, behind the same switch
    and target policy. It asks the app what is there and sends it nothing. May raise.
    """
    request = _build_click_request(args)
    state = enable_state.load_state()
    if isinstance(request, str) or not enable_state.is_enabled(state):
        return None
    svc = service.get_shared_service()
    if not svc.point_click_roles():
        return None
    target = svc.resolve_app(str(args.get(ARG_APP) or ""))
    cfg = enable_state.load_policy_config(state)
    if policy.check_app(target, cfg, verify_anchor=svc.anchor_verifier()):
        return None
    snap = svc.index.held(target.window_key, session_key=session_key)
    if snap is None or not svc.index.live(snap):
        return None
    try:
        picked = point_click.resolve(
            svc, target, request, session_key=session_key, snap=snap, again=True
        )
    except ComputerUseError:
        picked = None  # The click is refused with that, or sent another way.
    if picked is None or picked[0] is None or picked[1].resolved_to is None:
        # One that the system does not tell from others is not what a yes can be for.
        return card_control.in_window(snap)
    return card_control.name_at(snap, picked[0], picked[1])


def refuse_while_stopping(tool_name: str, *, session_key: str, agent: str = "") -> str:
    """The audited refusal for a call the gateway's stop kept from starting.

    What :func:`~kiro_crew.computer_use.dispatch_pool.run_dispatch` answers in place
    of the call. Static prose with its SEL outcome row, and no blocking work, because
    it runs on the event loop.
    """
    return _static_refusal(ERR_STOPPING, session_key=session_key, agent=agent, tool_name=tool_name)


def _is_for(
    allowed: "card_control.NamedControl | card_control.Judged | None",
    window: str,
    read: "Snapshot | None",
    tool_name: str,
    clean: Mapping[str, Any],
) -> bool:
    """Whether what let this call through lets it act on *read*, the last reading of its *window*.
    The one judge of that. A reading that is gone counts as another one: it was dropped after a call
    that may have changed the window. One that only expired is still itself."""
    if isinstance(allowed, card_control.Judged):
        from kiro_crew.computer_use import commit_rule

        return commit_rule.passes_in(allowed, window, read, tool_name, clean)
    if allowed is None:
        return True
    return card_control.same_reading(allowed.readings, read)


def _another_reading(target: AppRef, now: "Snapshot | None") -> ReadAgain:
    """The refusal of a call that was let through for another reading than *now*, the last one."""
    why = card_control.READING_GONE if now is None else card_control.READ_AGAIN
    budget = None if now is None else now.walk_budget
    return ReadAgain(why.format(app=target.name), budget=budget)


def _dispatch(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    session_key: str,
    agent: str,
    app: str,
    approval_recorded: bool,
    attested: bool,
    allowed: "card_control.NamedControl | card_control.Judged | None",
) -> str:
    """The ordered chokepoint. See the module docstring for why the order is fixed."""
    if tool_name not in MCP_COMPUTER_SCHEMAS:
        # Refused before anything else: an unregistered tool would pass RAW
        # through validation, and a ValidationError raised deeper inside a
        # handler would escape the stdio loop and kill the server.
        return _static_refusal(
            ERR_UNKNOWN_TOOL.format(tool=tool_name),
            session_key=session_key,
            agent=agent,
            tool_name=tool_name,
        )
    # A remote-bound session's desktop is another machine's, never this one. Not a
    # governance scope; the server is also withheld from such a session entirely.
    from kiro_crew.session_environment import refuse_local_only_tool

    remote_refusal = refuse_local_only_tool(session_key, "kirocrew-computer", tool_name)
    if remote_refusal:
        return _static_refusal(
            remote_refusal, session_key=session_key, agent=agent, tool_name=tool_name
        )
    clean = validate_tool_args(
        coerce_mcp_tool_args(dict(args), MCP_COMPUTER_SCHEMAS[tool_name]),
        MCP_COMPUTER_SCHEMAS[tool_name],
    )

    svc = service.get_shared_service()

    # (1) PRIMARY ENABLE — the keystone. ONE read serves both the enable test and
    #     the operator's target policy, so a hand-edited file cannot be observed in
    #     two different states within a single dispatch.
    state = enable_state.load_state()
    if not enable_state.is_enabled(state, audit_tool="computer_use_dispatch"):
        return _static_refusal(
            REFUSAL_DISABLED, session_key=session_key, agent=agent, tool_name=tool_name
        )
    cfg = enable_state.load_policy_config(state)
    # One identity check for every ``check_app`` this call makes, so a program file is
    # judged once per call and never from an earlier call's answer.
    verify_anchor = svc.anchor_verifier()
    keep_screen_awake = enable_state.keep_screen_awake(
        state, audit_tool="computer_use_keep_screen_awake"
    )

    # (1b) DESKTOP SESSION: "is there a desktop here at all" (Windows Session 0 or a
    #      session id it cannot read, a macOS process the window server gives no
    #      session, the private desktop's offer or start on Linux), asked before step
    #      (2) lists a single window, from this call's one keystone read. The answer
    #      is final prose. ``computer_end_turn`` reaches no desktop, so it runs.
    if tool_name != TOOL_END_TURN:
        session_refusal = svc.session_refusal_for_call(state)
        if session_refusal is not None:
            return _static_refusal(
                session_refusal, session_key=session_key, agent=agent, tool_name=tool_name
            )

    # (1c) THE DESKTOP AGENT'S HOLD: a desktop agent caller's mutating verb runs
    #      only while the person's run is going and the caller is that run's own
    #      desktop chat or a sub-agent of it: it is refused while the run is stopped
    #      or paused, not started from the panel at all, another chat's, or when the
    #      caller's key was not attested while a desktop turn is live. One
    #      reading of the caller serves this step, the pointer rule and the target
    #      note. Static prose, refused in band here because a pre-authorized tool
    #      skips the fail-open hooks gate. Reads still answer.
    caller = desktop_agent.desktop_caller(session_key, attested=attested)
    desktop = tool_name in MUTATING_TOOLS and caller.desktop
    run = desktop_agent.run_generation() if desktop else 0
    if desktop:
        held = desktop_agent.hold_refusal(tool_name, caller)
        if held:
            return _static_refusal(held, session_key=session_key, agent=agent, tool_name=tool_name)

    # (2) OS IDENTITY RESOLUTION — window list only, no tree walk, no pixels.
    target: "AppRef | None" = None
    if tool_name in _APP_SCOPED_TOOLS:
        target = svc.resolve_app(str(clean.get(ARG_APP) or ""))
        structured.require(target)

    # (3) CACHED ELEMENT LOOKUP — in-memory, so the gate can bound the addressed
    #     element's role and subrole. Its refusals are deferred (see below).
    rec: "ElementRec | None" = None
    last: "Snapshot | None" = None
    deferred: "StaleIndex | None" = None
    asked = allowed if isinstance(allowed, card_control.NamedControl) else None
    if target is not None and asked and target.window_key not in dict(asked.readings):
        # The card named the app of another window that the same name can mean, or its turn is over.
        late = allowed is card_control.EARLIER
        why = card_control.EARLIER_TURN if late else card_control.OTHER_WINDOW
        deferred = ReadAgain(why.format(app=target.name), budget=None)
    elif target is not None and (
        tool_name in _ELEMENT_SCOPED_TOOLS or isinstance(allowed, card_control.Judged)
    ):
        raw_index = clean.get(ARG_ELEMENT_INDEX)
        if isinstance(raw_index, int):
            try:
                last = svc.cached(target, session_key=session_key)
                if not _is_for(allowed, target.window_key, last, tool_name, clean):
                    raise _another_reading(target, last)  # a control of that one was allowed
                rec = svc.element(last, raw_index)
            except StaleIndex as exc:
                # DEFERRED, not raised: "no state for 'Finder'" would confirm the
                # app exists and is reachable to a caller governance is about to
                # refuse. Authorization first, diagnostics second.
                deferred = exc
        elif tool_name in _ELEMENT_REQUIRED_TOOLS:
            # The LAST line of defence, and a reachable one — not merely a guard for
            # the in-process entry point. ``MCP_COMPUTER_SCHEMAS`` is the enforcement
            # layer for the MCP path, so this stays even where that schema already
            # demands the field: a spec that relaxed one of these back to optional
            # (as ``computer_type_text`` and ``computer_press_key`` once were) must
            # still be refused here rather than typing into an uninspectable target.
            raise ValidationError(ARG_ELEMENT_INDEX, "required")
        elif isinstance(allowed, card_control.Judged):
            # What is at the point was judged too, and the press goes by that very reading.
            stale: "StaleIndex | None" = None
            try:
                last = svc.cached(target, session_key=session_key)
            except StaleIndex as exc:
                stale = exc
            if not _is_for(allowed, target.window_key, last, tool_name, clean):
                # One that expired says how old it is, as for a number.
                deferred = stale if isinstance(stale, ReadAgain) else _another_reading(target, last)
            elif svc.backend.binds_points_to_snapshot:
                # Such a backend sends no click at a point of a window that was not read.
                deferred = stale

    # (3d) POINTER-REQUEST SHAPE — one-of(element_index | x+y), the method/target
    #      match, and the button enum, all resolved into a frozen request whose
    #      ``method`` is CONCRETE. Resolving here rather than in the driver is what
    #      makes step (4b) possible at all: the pointer permit can only be demanded
    #      once ``auto`` has been turned into a real method, and doing that upstream
    #      of the gate means no backend can re-decide it afterwards.
    #      A shape refusal is about the CALLER'S OWN ARGUMENTS and discloses nothing
    #      about the desktop, which is why it may precede authorization (the schema
    #      validation at the top of this function already does).
    request: "ClickRequest | DragRequest | None" = None
    if tool_name == TOOL_CLICK:
        built = _build_click_request(clean)
        if isinstance(built, str):
            return _static_refusal(built, session_key=session_key, agent=agent, tool_name=tool_name)
        request = built
    elif tool_name == TOOL_DRAG:
        built_drag = _build_drag_request(clean)
        if isinstance(built_drag, str):
            return _static_refusal(
                built_drag, session_key=session_key, agent=agent, tool_name=tool_name
            )
        request = built_drag

    # (3e) THE DESKTOP AGENT'S POINTER RULE: a desktop agent caller's request whose
    #      resolved method moves the pointer waits for the person's hands to leave
    #      the mouse and keyboard.
    if desktop and request is not None and request.moves_pointer:
        busy = desktop_agent.pointer_refusal()
        if busy:
            return _static_refusal(busy, session_key=session_key, agent=agent, tool_name=tool_name)

    # (4) AUDIT — recorded before any accessibility or capture call, so the record
    # exists even when the driver then fails. This step returns no decision: the
    # fail-closed authorization is the keystone primary enable at step (1).
    denial = gate.require_computer_use(
        tool_name,
        session_key=session_key,
        agent=agent,
        app=app,
        app_bundle_id="" if target is None else target.bundle_id,
        app_display_name="" if target is None else target.name,
        observations=_declared_observations(tool_name),
        target_roles=() if rec is None else (rec.role, rec.subrole),
        requires_app_identity=tool_name in _APP_SCOPED_TOOLS,
        approval_recorded=approval_recorded,
    )
    if denial:
        # The gate already audited its own governance decision with the scope and
        # item; this records the tool-invocation outcome so the two views agree.
        return _static_refusal(denial, session_key=session_key, agent=agent, tool_name=tool_name)

    # (4b) THE REAL-POINTER PATH — reached only when the resolved method actually
    #      warps the operator's physical cursor. It needs no permit of its
    #      own: one enable covers the feature. What still protects the cursor is
    #      upstream, in ``policy.resolve_click_method`` — ``auto`` NEVER resolves to
    #      ``global``, so the model has to NAME the pointer-moving method, and an
    #      ``accessibility`` or ``app_post`` click never reaches this branch. The
    #      call is kept for its AUDIT: ``audit_pointer_move`` records the one event
    #      an operator would most want to find afterwards.
    if request is not None and request.moves_pointer:
        pointer_denial = gate.require_pointer_move(
            tool_name,
            method=request.method,
            session_key=session_key,
            agent=agent,
            app=app,
        )
        if pointer_denial:
            return _static_refusal(
                pointer_denial, session_key=session_key, agent=agent, tool_name=tool_name
            )

    # (5) ALWAYS-ON TARGET POLICY — the built-in denylist floor plus the
    #     operator's additions. Runs AFTER governance so a governance denial is
    #     reported as such, and independently of it so the floor holds on an
    #     ungoverned host (where ``resolve(None, None, ...)`` permits everything).
    if target is not None:
        refusal = policy.check_app(target, cfg, verify_anchor=verify_anchor)
        if refusal:
            # Through ``_refusal``, not raw: this sentence names the RESOLVED
            # bundle id / display name, which is desktop-derived text like any
            # other. (The refusal's *reason* half is our own static prose.)
            return _refusal(
                refusal, session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )

    # (5b) THE DESKTOP AGENT'S CLICK BEHIND: a single or double left click with the real
    #      pointer on an app that is not known to be in front waits until the request has
    #      tried ``sky_click`` on that window. Asked once the app is allowed, since the
    #      answer says where it is.
    #      ``sky_click`` has no other form, so no other one asks for it or counts as a try.
    skyable = (
        desktop
        and isinstance(request, ClickRequest)
        and request.button == MOUSE_BUTTON_LEFT
        and request.count <= 2
    )
    behind: "Callable[[], str | None]" = lambda: None
    if skyable and target is not None and request is not None and request.moves_pointer:
        in_front = functools.partial(svc.frontmost, target)
        behind = functools.partial(desktop_agent.click_behind_refusal, target.window_key, in_front)
    refused = behind()
    if refused:
        return _static_refusal(refused, session_key=session_key, agent=agent, tool_name=tool_name)

    # (6) DEFERRED SNAPSHOT-FRESHNESS REFUSAL — now that the call is authorized.
    #     A snapshot this session held that expired is read again, audited as a read.
    key = str(clean.get(ARG_KEY) or "")
    if tool_name == TOOL_PRESS_KEY and target is not None:
        kept = what_changed.of_closed_list(key, rec, last)
        was = kept or what_changed.was_item(key, clean.get(ARG_ELEMENT_INDEX), last)
        if was and last is not None:
            _audit_allowed(session_key, agent, tool_name, target)
            if not kept:  # The same call after it means what has the number now.
                svc.index.invalidate(target.window_key, session_key=session_key, turn=active_turn())
            return _refusal_with_state(
                ReadAgain(was, budget=last.walk_budget),
                svc,
                target,
                session_key=session_key,
                agent=agent,
                app=app,
                tool_name=tool_name,
                answer=lambda _now: was,
            )
    if deferred is not None:
        if isinstance(deferred, ReadAgain) and target is not None:
            _audit_allowed(session_key, agent, tool_name, target)
            return _refusal_with_state(
                deferred,
                svc,
                target,
                session_key=session_key,
                agent=agent,
                app=app,
                tool_name=tool_name,
            )
        raise deferred

    # (6b) THE DESKTOP AGENT'S WAIT FOR THE PERSON: while they type or click in the very app, the
    #      call waits here, before the window is read. The driver asks it all again right before it
    #      acts. What takes neither the keys nor the pointer minds only the window they are in.
    still: "Callable[[], str | None]" = lambda: None
    if desktop:
        still = functools.partial(desktop_agent.admitted_refusal, tool_name, caller, run)
    over = ended = still
    moves = request is not None and request.moves_pointer
    kept_back: "list[str | ReadAgain]" = []  # why the driver's last look let nothing be sent
    read: "Snapshot | None" = None
    served = served_call.ServedCall()
    if desktop and target is not None:
        beside: "Callable[[], bool]" = lambda: False
        if service.handless(tool_name, rec, last, request, clean.get(ARG_ACTION)):
            beside = functools.partial(svc.keys_elsewhere, target)
        points = () if request is None else service.posted_points(request)
        # The read that the call was made from. Another call can read the window during the wait.
        last_read = functools.partial(
            svc.index.held, target.window_key, session_key=session_key, turn=active_turn()
        )
        read = base = last or last_read()  # *base*: what the point, or the number, is held to
        # Its age is asked before the wait, which does not use it up, and a point of it looked at
        # after: what is there can be another thing by then.
        bound = bool(points) and svc.backend.binds_points_to_snapshot
        fresh = bound and read is not None and svc.index.live(read)
        # Its number can be another one's by now. A scroll harms none.
        numbered = rec if tool_name != TOOL_SCROLL else None
        budget = None if read is None else read.walk_budget
        cut = functools.partial(what_changed.read_all, rec, points, tool_name, key)
        changed = ReadAgain(desktop_agent.hold.POINT_OLD + cut(read), budget=budget)
        touched = functools.partial(desktop_agent.point_refusal, target)
        chose = functools.partial(svc.chose_another, target, rec=numbered, tool=tool_name, key=key)
        called = time.monotonic()
        begun = False

        def did_since(at: Snapshot) -> "str | None":
            return touched(at.captured_at, in_front=True, presses=at.presses)

        def since(
            at: float,
            presses: "tuple[int, ...] | None" = None,
            typing: "Callable[[], bool]" = lambda: False,
        ) -> "str | None":
            # They can have come to an app behind and gone again: what is selected there tells, but
            # of what was not read nothing does.
            there = bool(cut(read)) or base is None or base.in_front is not False
            came = functools.partial(chose, base, unsure=base is read)
            return touched(at, in_front=there, presses=presses, beside=typing, came=came)

        def replaced() -> "ReadAgain | None":
            """Why not, if another call read the window since and this one is not the same there."""
            newer, readings = last_read(), () if read is None else (card_control.reading_of(read),)
            if newer is not read and not card_control.same_reading(readings, newer):
                ours = _is_for(allowed, target.window_key, newer, tool_name, clean)
                if not (ours and what_changed.means_the_same(read, newer, rec, points, tool_name)):
                    return _another_reading(target, newer)
            return None

        def another(at: float, presses: "tuple[int, ...] | None", look: bool) -> "str | None":
            """Why the point, or the number, can be another thing's since. A number that its name
            alone tells is looked at again at the act, and only what they do then harms it."""
            nonlocal base
            if points:
                return since(at, presses)
            if numbered is None or read is None or begun or not since(at, presses, beside):
                return None
            if what_changed.only_one(numbered, read, base or read):
                if not look:
                    return None
                base = svc.look_again(target, read, numbered, tool_name, key)
                if base and not (cut(base) or since(base.captured_at, base.presses, beside)):
                    return None
            return say()

        def say(why: ReadAgain = changed) -> str:
            kept_back.append(why)  # the driver says just this, so the window is shown with it
            return str(why)

        def held_to() -> "served_call.Numbered | None":
            # They can have sorted the list of an app behind, and gone again: no look tells that.
            if numbered is None or begun or not (at := base or read) or not did_since(at):
                return None
            return served_call.Numbered(at, tool_name, key, say)

        busy = desktop_agent.person_wait(target, still, beside)
        if not busy and moves:
            busy = desktop_agent.pointer_refusal()  # the wait does not see a mouse that moves
        # The owner can have changed any of it while the call waited.
        state = enable_state.load_state()
        if not enable_state.is_enabled(state, audit_tool="computer_use_dispatch"):
            busy = REFUSAL_DISABLED
        cfg = enable_state.load_policy_config(state)
        keep_screen_awake = enable_state.keep_screen_awake(
            state, audit_tool="computer_use_keep_screen_awake"
        )
        busy = busy or policy.check_app(target, cfg, verify_anchor=verify_anchor)
        if busy:
            return _refusal(
                busy, session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )
        if rec is not None or points:
            try:
                if gone := replaced():  # the reply to each press reads the window
                    raise gone
                # Done in this app: work in another one changes no list here.
                if numbered and read and since(read.captured_at, read.presses):
                    base = None
                    if not cut(read):
                        base = svc.look_again(target, read, numbered, tool_name, key)
                    if base is None or cut(base):
                        raise changed
                aged = fresh and (newer := last_read()) is not None and not svc.index.live(newer)
                if aged and isinstance(request, DragRequest):
                    # Two looks do not tell what is on its way. Refused by its age.
                    svc.cached(target, session_key=session_key)
                if points and read is not None and (aged or did_since(read)):
                    # They did something since the read, if only a scroll over this window behind
                    # their own, or it ran out. The call goes on when the point has what it had.
                    looked = svc.look_again(target, read)
                    # Was it surely in this app? A count that is not there tells nothing.
                    both = read.presses if looked is not None and looked.presses else None
                    sure = aged or bool(since(read.captured_at, both or None))
                    if looked is None or not what_changed.same_at(
                        read, looked, points, tool_name, sure=sure, theirs=True
                    ):
                        if aged:
                            svc.cached(target, session_key=session_key)
                        raise changed
                    base = looked
                    served = replace(served, looked_in=read if aged else None)
            except ReadAgain as exc:
                # Another call replaced the read, or the point or the number is another one's.
                _audit_allowed(session_key, agent, tool_name, target)
                return _refusal_with_state(
                    exc,
                    svc,
                    target,
                    session_key=session_key,
                    agent=agent,
                    app=app,
                    tool_name=tool_name,
                )
        hands = functools.partial(desktop_agent.person_refusal, target, still, beside)
        looked_at = time.monotonic()
        counted: "tuple[int, ...] | None" = None

        def last_look() -> "str | None":
            # The driver asks this once more after its own look at the app, which can take a
            # moment. The app is asked again only when the person did something since.
            why = desktop_agent.pointer_refusal(mine=True) if moves else None
            if not why and touched(looked_at, in_front=True, presses=counted):
                why = another(looked_at, counted, look=False) or hands()
            if not why and (numbered or points) and not begun and (gone := replaced()):
                why = say(gone)
            why = why or ended()
            if why:
                kept_back.append(why)
            return why

        def at_the_act() -> "str | None":
            nonlocal looked_at, counted, begun
            counted = desktop_agent.hold.get_hold().count_presses() or None
            looked_at = time.monotonic()
            # What asks the app comes first, and whether the run goes on comes last again: a
            # Stop can fall into the time an answer takes.
            at, presses = (called, None) if base is None else (base.captured_at, base.presses)
            why = behind() or another(at, presses, look=True) or hands()
            if why:
                kept_back.append(why)
            why = why or last_look()
            # The first yes gives a text its field. A number means nothing to what follows. A key
            # can be a press first and look for its control again, so it is asked each time.
            begun = begun or not why and tool_name == TOOL_TYPE_TEXT
            return why

        still, over, served = at_the_act, last_look, replace(served, numbered=held_to)

    _audit_allowed(session_key, agent, tool_name, target)
    if request is not None and request.moves_pointer:
        # A SECOND audit record, naming the method, on the ALLOW path. The generic
        # invocation log above cannot answer "did the agent ever take control of my
        # mouse?" — a pointer-moving click is indistinguishable from an AXPress in
        # it — and that is the one question this path exists to keep answerable.
        gate.audit_pointer_move(
            tool_name,
            method=request.method,
            session_key=session_key,
            agent=agent,
            app_label="" if target is None else target.label,
        )
    if what_changed.confirms(key):
        rec = what_changed.drawn(rec, last)
    # A drift drops the state, and it tells which menus were open.
    closed = functools.partial(what_changed.menu_closed, key, rec, last)
    if desktop and target is not None:
        desktop_agent.note_target(target.name, target.pid)
    try:
        # Every session's pointer-moving call, the only kind that posts to the HID
        # event tap, lets the hold hear each event it posts, so a ``global`` click is
        # never read as the person's hands on the app. The block claims only
        # the events posted inside it: the person's own clicks while the call checks
        # its target or refreshes the window stay theirs.
        skying: AbstractContextManager[None] = nullcontext()
        if skyable and target is not None:
            skying = desktop_agent.sky_clicking(target.window_key, run, kept_back)
        with desktop_agent.own_input() if moves else nullcontext(), served_call.serving(served):
            return _run(
                tool_name,
                clean,
                svc,
                target,
                rec,
                cfg,
                session_key,
                agent,
                app,
                request,
                verify_anchor,
                keep_screen_awake=keep_screen_awake,
                desktop=desktop,
                judged_in=last if isinstance(allowed, card_control.Judged) else None,
                asked=asked,
                held=still,
                over=over,
                ended=ended,
                skying=skying,
                kept_back=kept_back,
            )
    except ComputerUseError as exc:
        # Refused before anything acted, and the window read again: after a drift, for a yes to an
        # earlier reading, and for what can be another thing since the last look. Of a gesture that
        # went out in part the driver says more than just why, and that stands alone.
        said, reasons = str(exc), (exc, *kept_back)
        gone = next((w for w in reasons if isinstance(w, ReadAgain) and str(w) == said), None)
        if target is None or gone is None:
            raise
        return _refusal_with_state(
            gone,
            svc,
            target,
            session_key=session_key,
            agent=agent,
            app=app,
            tool_name=tool_name,
            answer=closed,
        )


def _require_reading(
    svc: "service.ComputerUseService",
    target: AppRef,
    readings: "Collection[card_control.Reading]",
    *,
    session_key: str,
) -> "SnapshotRequest | None":
    """The budget of the session's reading of the window, which still has to be one of *readings*:
    those that the yes to the call, or the second step of a click, is for."""
    now = svc.index.held(target.window_key, session_key=session_key)
    if now is None or not card_control.same_reading(readings, now):
        raise _another_reading(target, now)
    return now.walk_budget


def _run(
    tool_name: str,
    clean: Mapping[str, Any],
    svc: service.ComputerUseService,
    target: "AppRef | None",
    rec: "ElementRec | None",
    cfg: PolicyConfig,
    session_key: str,
    agent: str,
    app: str,
    request: "ClickRequest | DragRequest | None" = None,
    verify_anchor: "app_identity.AnchorVerifier | None" = None,
    *,
    keep_screen_awake: bool = False,
    desktop: bool = False,
    judged_in: "Snapshot | None" = None,
    asked: "card_control.NamedControl | None" = None,
    held: "Callable[[], str | None]" = lambda: None,
    over: "Callable[[], str | None]" = lambda: None,
    ended: "Callable[[], str | None]" = lambda: None,
    skying: "AbstractContextManager[None]" = nullcontext(),
    kept_back: "list[str | ReadAgain]",
) -> str:
    """Execute an authorized tool. Never reached before the gate has said yes.

    *desktop*: step 1c held this call as a desktop agent session's and let it through.
    *judged_in* is the reading that a click or a drag which asked nobody was judged in.
    *asked*: what the card of the call was about, when a person was asked.
    *held* asks steps 1c and 6b again, for a driver about to reach the app. *kept_back* gets why it
    was to send nothing, where the window is to be read again.
    *skying* is held around a ``sky_click``, named or the second step of ``auto``.
    """
    if tool_name == TOOL_END_TURN:
        # Scoped to the calling session: a model ending ITS turn must not drop
        # another surface's live element indices.
        svc.end_turn(session_key=session_key)
        display_awake.get_shared().release(session_key, turn=active_turn())
        return END_TURN_TEXT.format(tool=TOOL_GET_STATE)

    if keep_screen_awake:
        # The owner asked for the screen to stay on while the agent drives it.
        display_awake.get_shared().hold(session_key, turn=active_turn())

    if tool_name == TOOL_LAUNCH_APP:
        # (5) THE FULL TARGET POLICY, before the process is created — ``policy.check_app``
        # and not just the built-in floor, because for the one verb that CREATES a
        # process the pre-launch decision is the only one that can decide anything: the
        # spawn is detached, so a refusal afterwards does not un-launch it.
        #
        # ``denied_rule_for`` is NOT sufficient here: it is the built-in denylist alone,
        # so it exempts the operator's own two lists from the only verb that starts
        # programs. Measured: with ``extra_denied_apps: ["outlook"]`` the floor answers
        # None and Outlook launches, and with an ``allowed_apps`` allow-list every app
        # outside it launches too. ``check_app`` refuses both on exactly the same
        # ``AppRef``, which is why it is the function to call.
        #
        # The check is still WEAKER than a running app's, and the reason is inherent
        # rather than a shortcut: ``check_app`` matches a bundle id, a process name and
        # a window title, while a not-yet-running app has only the name the caller
        # typed — so the synthesized ref repeats that name into all three fields. Every
        # rule that matches on any of them therefore fires; a rule that could only
        # match a resolved bundle id could not.
        #
        # **And this check alone is not sufficient, because a name RESOLVES.** A prefix
        # query reaches a different application than the string checked here: an
        # operator who denied ``notepad`` was bypassed by a request for ``note``, since
        # no rule matches ``note`` and the resolver then returned Notepad. Verified end
        # to end. So the same predicate is handed to the driver as ``permit`` and
        # re-applied to every RESOLVED identity, still before any process exists — see
        # ``backend.run_launch``. This early check is kept as well: it refuses the
        # obvious case without touching the catalog at all.
        requested = str(clean.get(ARG_APP) or "")
        refusal = policy.check_app(_launch_probe(requested), cfg, verify_anchor=verify_anchor)
        if refusal:
            return _refusal(
                refusal, session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )
        try:
            text, launched = svc.launch_app(
                requested,
                permit=lambda who: (
                    _launch_refusal(who, cfg, verify_anchor=verify_anchor)
                    or structured.launch_refusal(who.display, who.key, requested)
                ),
                refuse_launched=lambda ref: policy.check_app(ref, cfg, verify_anchor=verify_anchor),
            )
        except AlreadyRunning as exc:
            return _already_running(
                exc,
                svc,
                cfg,
                verify_anchor=verify_anchor,
                session_key=session_key,
                agent=agent,
                app=app,
                tool_name=tool_name,
            )
        if launched is None:
            # The process started but has no window yet, so there is nothing to
            # snapshot. Reported as prose rather than as a failure — see the seam
            # contract; a failure here is what makes a model launch a second copy.
            return policy.redact_result(text)
        # Audited with the identity the OS actually reported. ``_audit_allowed`` already
        # ran upstream with no target (there was none yet), so without this the SEL row
        # for the one process-creating verb would carry an empty ``resources`` field —
        # the operator's record of what the agent did to their desktop is the whole
        # point of the trail, and "a launch happened, of something" is not a record.
        _audit_allowed(session_key, agent, tool_name, launched)
        _audit_focus_take(tool_name, text, launched, session_key=session_key, agent=agent)
        if desktop:
            # Launch is the one mutating verb with no target before it runs, so the
            # app it started becomes the run's here. Step 1c's answer, not a second
            # reading: only a caller the hold let through names the run's target.
            desktop_agent.note_target(launched.name, launched.pid)
        # No third ``check_app`` here: ``refuse_launched`` above already applied it to this
        # exact ``AppRef``, inside the driver and before the launch reported success, so a
        # denied window never reaches this line. Re-running it would be a second copy of the
        # same decision — the kind that drifts.
        #
        # A fresh window has no cached indices, so without this the model's only
        # possible next call is ``computer_get_state`` on the app it just launched.
        # Snapshotting here turns "it opened" into "here is what you can click".
        # Budgets come from config: this tool takes none of its own.
        launch_req = service.snapshot_request()
        if launch_req.want_image and (
            structured.guarded()
            or OBS_SCREENSHOT
            not in gate.permitted_observation_channels(
                session_key=session_key, agent=agent, app=app
            )
        ):
            launch_req = replace(launch_req, want_image=False)
        body = _refreshed(svc, launched, launch_req, session_key=session_key, agent=agent, app=app)
        structured.note_said(text)
        detail = render.fit_ahead(policy.redact_result(text))
        return f"{ACTION_RESULT_HEADER.format(detail=detail)}\n{body}"

    if tool_name == TOOL_LIST_APPS:
        # Filtered through the SAME denylist every other verb passes. Listing is not
        # a harmless read: an ``AppRef`` carries the window TITLE, and a terminal can
        # be given an arbitrary title with an OSC escape (so can a browser tab, an
        # editor, a chat window), which is precisely the content the denylist exists
        # to keep out of model context. A denied app is omitted entirely rather than
        # shown with its title blanked — its mere presence is not what matters, and a
        # placeholder row would just invite the model to try it and get refused.
        # TWO filters, and only the first is now a policy decision.
        # ``policy.check_app`` applies the built-in denylist plus the operator's own
        # allow/deny lists, so an app the agent may not touch is not enumerated
        # either. ``gate.app_is_disclosable`` only asks "does this window have an
        # identity at all", dropping rows there is nothing to show for. Both are kept
        # in this
        # order so reintroducing a disclosure ceiling is a one-function change.
        listed, said = svc.list_apps_noted()
        # A driver's sentence, so it passes the egress redaction like any other.
        note = policy.redact_result(said) if said else ""
        visible = tuple(
            ref
            for ref in listed
            if policy.check_app(ref, cfg, verify_anchor=verify_anchor) is None
            and gate.app_is_disclosable(
                bundle_id=ref.bundle_id,
                display_name=ref.name,
                session_key=session_key,
                agent=agent,
                app=app,
            )
        )
        return _render_apps(visible, session_key=session_key, agent=agent, app=app, note=note)

    assert target is not None  # every remaining tool is app-scoped (step 2)

    if tool_name == TOOL_GET_STATE:
        req = service.snapshot_request(
            max_nodes=_opt_int(clean, ARG_MAX_TREE_NODES),
            max_depth=_opt_int(clean, ARG_MAX_TREE_DEPTH),
            text_limit=_opt_int(clean, ARG_TEXT_LIMIT),
            want_image=_opt_bool(clean, ARG_SCREENSHOT),
        )
        # Pixels a policy forbids are never CAPTURED, not merely stripped after
        # the fact — and the omission is announced, because a model that asked for
        # a screenshot and silently got none retries in a loop. The response
        # shaper below is still the enforcement point (it holds even if this
        # pre-check is bypassed); this is the "don't do the work" optimization.
        channels = gate.permitted_observation_channels(
            session_key=session_key, agent=agent, app=app
        )
        notes: list[str] = []
        suppressed = bool(req.want_image and OBS_SCREENSHOT not in channels)
        if suppressed:
            req = replace(req, want_image=False)
            notes.append(gate.withheld_screenshot_note(session_key=session_key))
        notes.extend(window_change.held_notes(svc, target, cfg, verify_anchor))
        return _render_snapshot(
            svc.snapshot(target, req, session_key=session_key),
            req,
            session_key=session_key,
            agent=agent,
            app=app,
            extra_notes=tuple(notes),
            screenshot_suppressed=suppressed,
        )

    # ── Mutating verbs ──
    # A refreshed structural view follows every action, but WITHOUT pixels: a
    # mutator deliberately declares no observation channel at the gate (so a fleet
    # denying screenshots does not lose the ability to click), and capturing a
    # frame a policy might forbid — then discarding it — would be both slower and
    # a needless brush with the ceiling. A model that needs to see the result
    # calls ``computer_get_state``.

    # The readings of the window that the call is for, when not for any. A scroll harms none.
    within: "Collection[card_control.Reading] | None" = None
    if asked is not None and tool_name != TOOL_SCROLL:
        within = asked.readings
    if tool_name == TOOL_CLICK and isinstance(request, ClickRequest):
        # A coordinate ``auto`` click on a backend that names point-click roles presses
        # the control its hit test finds on top at the point, once the cached snapshot
        # confirms it, or refuses or posts it (``point_click``). Before the drift check, so it
        # verifies the matched element.
        why = card_control.CONTROL_GONE
        ours = functools.partial(policy.is_ours, bot_name=cfg.bot_name)
        look = functools.partial(
            point_click.resolve,
            svc,
            target,
            request,
            session_key=session_key,
            snap=judged_in,
            ours=ours,
        )
        # Taken first: one that another call reads during the look is another one.
        read = judged_in or svc.index.held(target.window_key, session_key=session_key)
        try:
            picked = look()
        except (point_click.NoControlThere, point_click.DisabledThere) as miss:
            if asked is None or asked.at is None:
                raise
            if isinstance(miss, point_click.DisabledThere):
                why = card_control.DISABLED_NOW
            picked = None
        if picked is not None:
            rec, request = picked
            if asked is None or asked.at is None:
                # No yes is for that very one, so the press goes by what it is, as it always did.
                request = replace(request, resolved_to=None)
        if asked is not None:
            # Only now: another call of the chat can have read the window while the app was asked.
            budget = _require_reading(svc, target, asked.readings, session_key=session_key)
            there = None if rec is None else (rec.index, request.resolved_to)
            if asked.at is not None:
                if there != (asked.at, asked.itself):
                    if there is not None and there[0] == asked.at:
                        why = card_control.MADE_ANEW
                    raise ReadAgain(why.format(app=target.name), budget=budget)
                request = replace(request, for_it_alone=True)
        if picked is not None and request.method == CLICK_METHOD_SKY_CLICK:
            held = point_click.held_to(look, picked, target, held)
            if within is None:
                # Nobody was asked, so it is for the reading that it was decided in.
                within = () if read is None else (card_control.reading_of(read),)
    if request is not None:
        # A point names a control only while its window stays where this session read
        # it, so refuse before the budget read and the agent cursor; ``service`` checks
        # again once the call holds the pointer lane, right before the driver sends.
        svc.check_point_frame(target, request, session_key=session_key, snap=judged_in)
    # Inherit the TREE BUDGET the cached snapshot was walked at, because a mutating
    # tool takes no budget arguments of its own and the config default would silently
    # shrink the tree: a model shown element 1400 under ``max_tree_nodes=2001`` would
    # have its click refused by the drift check ("no element at that index") and would
    # then be handed a 1200-node refresh, so re-snapshotting reproduced the same
    # refusal forever. Only ``want_image`` is forced off (see below).
    req = replace(_mutation_walk_budget(svc, target, session_key=session_key), want_image=False)

    if rec is not None:
        # Fingerprint drift against a FRESH walk, or in the backend's own lookup inside
        # ``drift_refusal`` below (``lookup_checks_drift``). Unconditional either way.
        svc.verify_fingerprint(target, rec, req, session_key=session_key)

    text = str(clean.get(ARG_TEXT) or "") if tool_name == TOOL_TYPE_TEXT else ""
    if tool_name == TOOL_SET_VALUE:
        text = str(clean.get(ARG_VALUE) or "")
    if tool_name in _SECURE_TARGET_TOOLS:
        # Input-target policy: the secure-field refusal (a macOS password box is
        # ``role='AXTextField'`` with ``subrole='AXSecureTextField'`` and a
        # READABLE value, so ``ElementRec.secure`` is the only reliable signal)
        # plus the sensitive-text scan.
        refusal = policy.check_input_target(
            target, rec, text.strip(), cfg, session_key=session_key, agent=agent, app_context=app
        )
        if refusal:
            # Through ``_refusal``: the secure-target sentence names the app and the
            # element's subrole, and the sensitive-text sentence quotes the deny
            # rule's reason, which can echo the path the agent tried to type.
            return _refusal(
                refusal, session_key=session_key, agent=agent, app=app, tool_name=tool_name
            )

    structured.confirm(
        functools.partial(svc.backend.snapshot, target, req), rec, text_limit=req.text_limit
    )
    front = svc.frontmost(target)
    # What the model was last shown of the window, to say what is different after.
    last = svc.index.get(target.window_key, session_key=session_key, turn=active_turn())
    # The app's windows now, so the reply can say the action closed or opened one.
    before = window_change.read(svc, target)
    perform = functools.partial(_perform, budget=req, session_key=session_key, judged_in=judged_in)
    if within is not None:
        require: "Callable[[], object]" = functools.partial(
            _require_reading, svc, target, within, session_key=session_key
        )
        require()  # Linux and Windows ask no more before a text, a key, a value or an action.
        if tool_name == TOOL_TYPE_TEXT:
            require = functools.cache(require)  # asked until it passes, as in step 6b
        held, over, ended = (
            functools.partial(card_control.still_for, ask, require, kept_back)
            for ask in (held, over, ended)
        )
    served = replace(
        served_call.current(),
        refusal=held,
        over=over,
        ended=ended,
        waits=desktop,
        borrowed=functools.partial(
            gate.audit_focus_borrow,
            tool_name,
            session_key=session_key,
            agent=agent,
            app_label=target.label,
        ),
    )
    sky = isinstance(request, ClickRequest) and request.method == CLICK_METHOD_SKY_CLICK
    with served_call.serving(served), svc.drift_refusal(target, rec, session_key=session_key):
        try:
            with skying if sky else nullcontext():
                detail = perform(tool_name, clean, svc, target, rec, text, request)
        except ComputerUseError as exc:
            refused = svc.refused_take(target, front, exc)
            _audit_focus_take(tool_name, refused, target, session_key=session_key, agent=agent)
            if refused is exc:
                raise
            raise refused from exc
    # LET THE UI REPAINT before re-reading it. Without this the refresh walk can
    # observe the PRE-action tree, so the model is shown a result that looks like
    # the action did nothing and retries an action that already succeeded — a
    # double click, a doubled keystroke, a second row deleted. AppKit and Electron
    # both settle well inside this window; it is the same reason the reference
    # implementation sleeps between an action and its refresh.
    time.sleep(POST_ACTION_SETTLE_SECS)
    detail = svc.front_take(target, front, detail)
    structured.note_said(detail)
    _audit_focus_take(tool_name, detail, target, session_key=session_key, agent=agent)
    after = window_change.read(svc, target) if before is not None else None
    change = window_change.compare(target, before, after)
    if change.closed:
        return _window_closed(svc, target, detail, session_key=session_key)
    # The action changed the UI, so every cached index is now suspect. Re-walking
    # here (rather than invalidating and making the model call get_state again)
    # keeps the cache authoritative and gives the model the post-action tree in the
    # same turn. A failed walk does not undo the action: ``_refreshed`` keeps
    # ``detail`` and says the tree is unavailable instead.
    if clean.get(ARG_ACTION) == AX_RAISE_ACTION and target.off_screen:
        # Read by itself: the window can be up while another one has the keys.
        target = svc.backend.as_shown_now(target)
    watch = None
    if last is not None:
        # A fast run judges each step itself, and a new window is where to look.
        waits = tool_name in what_changed.WAITING_TOOLS and not structured.guarded()
        waits = waits and getattr(svc.backend, "ends_walk_in_time", False) is True
        unread = getattr(detail, "effect_line", "") == effect.line(None)
        waits = waits and unread and not change.opened
        presses = {
            TOOL_CLICK: isinstance(request, ClickRequest) and request.button == MOUSE_BUTTON_LEFT,
            TOOL_PERFORM_ACTION: clean.get(ARG_ACTION) == AX_PRESS_ACTION,
            TOOL_PRESS_KEY: what_changed.confirms(str(clean.get(ARG_KEY))),
        }.get(tool_name, False)
        watch = what_changed.Watch(last, rec, waits=waits, presses=presses)
    body, walked = _refreshed_from(
        svc, target, req, session_key=session_key, agent=agent, app=app, diff=True, watch=watch
    )
    if before is not None and watch is not None and watch.waits and watch.left():
        # A window can close or come up while this one is read again. In the time of the wait:
        # an app that hangs by now holds the reply for as long as one that answers.
        now = window_change.read(svc, target, max_secs=watch.left())
        since = window_change.compare(target, before, now)
        if since.closed:
            return _window_closed(svc, target, detail, session_key=session_key)
        change = since if since.opened else change
    if watch is not None and walked is not None and isinstance(detail, service.ActionDetail):
        kept = svc.index.get(target.window_key, session_key=session_key, turn=active_turn())
        numbers = None if kept is None else frozenset(rec.index for rec in kept.elements)
        detail = _with_seen(detail, watch, walked, numbers, change)
    detail = window_change.with_named(detail, change, svc, target, cfg, verify_anchor)
    # ``detail`` is redacted SEPARATELY, and it has to be. The body was already
    # redacted inside ``render_tree``, but the header was concatenated after that
    # pass — and ``detail`` is not our prose: every driver confirmation interpolates
    # app-supplied text (``_click_text`` embeds ``app.name``, the process name macOS
    # reports), so a process named ``Notes key=AKIA…`` put a raw credential in front
    # of a fully redacted tree. Verified: the string survived end-to-end before this
    # line, and ``redact_credentials`` masks it.
    #
    # Redacting the two parts separately rather than the joined string is deliberate:
    # ``render_tree`` deliberately appends the screenshot note AFTER its own
    # redaction, because its spool path must reach the model byte-exact and the
    # bare-secret-key heuristic reads a path as one base64-alphabet run —
    # re-running redaction over the joined text would expose every screenshot path
    # to it (documented in ``render._render_image_note``). So the header is
    # redacted on its own and the already-redacted body is left untouched.
    head = render.fit_ahead(policy.redact_result(detail))
    return f"{ACTION_RESULT_HEADER.format(detail=head)}\n{body}"


def _audit_focus_take(
    tool_name: str, outcome: object, target: AppRef, *, session_key: str, agent: str
) -> None:
    """Record the keyboard focus take a mutation's result or refusal reports."""
    gate.audit_focus_take(
        tool_name,
        taken=service.reported_focus_take(outcome),
        session_key=session_key,
        agent=agent,
        app_label=target.label,
        cause=service.reported_focus_cause(outcome),
    )


def _window_closed(
    svc: service.ComputerUseService, target: AppRef, detail: str, *, session_key: str
) -> str:
    """The reply of an action that closed its window. There is nothing to walk, and the cached
    state of that window goes, as after a failed walk."""
    svc.index.invalidate(target.window_key, session_key=session_key, turn=active_turn())
    head = render.fit_ahead(policy.redact_result(detail))
    return f"{ACTION_RESULT_HEADER.format(detail=head)}\n{window_change.WINDOW_CLOSED}"


def _with_seen(
    detail: service.ActionDetail,
    watch: what_changed.Watch,
    after: Snapshot,
    listed: "frozenset[int] | None",
    change: window_change.WindowChange,
) -> service.ActionDetail:
    """*detail* with what *after* shows in its Effect line, where nothing was read back.

    *listed*: the indices the reply shows of it, which are those the next call may name."""
    changed, words = watch.words(after, listed)
    if watch.unknown(after) or (not changed and (change.opened or watch.unsure(after))):
        return detail  # not known, or said by the line that names a new window
    whole = not any(one.truncated or one.depth_truncated for one in (watch.before, after))
    return detail.with_effect(effect.seen(detail.effect_line, changed, words, whole=whole))


def _refreshed(
    svc: service.ComputerUseService,
    target: AppRef,
    req: SnapshotRequest,
    *,
    session_key: str,
    agent: str,
    app: str,
) -> str:
    """:func:`_refreshed_from` for a launch, whose window was not shown before."""
    return _refreshed_from(svc, target, req, session_key=session_key, agent=agent, app=app)[0]


def _refreshed_from(
    svc: service.ComputerUseService,
    target: AppRef,
    req: SnapshotRequest,
    *,
    session_key: str,
    agent: str,
    app: str,
    diff: bool = False,
    watch: "what_changed.Watch | None" = None,
) -> "tuple[str, Snapshot | None]":
    """The rendered walk after a call that already acted, or why there is none, and that walk.

    The call happened, so a failed walk must not turn into a refusal: that would drop
    the call's own line and its pointer and focus notes, and tell the model to retry
    an action that landed (a window a ``global`` click closed has nothing left to
    walk). The pre-call cache is dropped instead, so the next indexed call has to
    follow a fresh ``computer_get_state``. The reason quotes the desktop, so it is
    shaped as a refusal sentence is. With *diff* it may be the changed rows only. With
    *watch* the window is walked again until that has settled.
    """
    before = svc.index.shown(target.window_key, session_key=session_key) if diff else None
    try:
        snap = svc.snapshot(target, req, session_key=session_key, watch=watch)
    except PlatformCompositionError:
        raise
    except ComputerUseError as exc:
        reason = str(exc)
    except Exception:
        # No label in the log: an app name is desktop text and can carry a secret.
        logger.exception("computer-use refresh walk failed")
        reason = ERR_INTERNAL
    else:
        full = _render_snapshot(snap, req, session_key=session_key, agent=agent, app=app)
        return refresh_diff.refreshed(svc, snap, full, before, session_key=session_key), snap
    svc.index.invalidate(target.window_key, session_key=session_key, turn=active_turn())
    shaped = _shape_desktop_sentence(reason, session_key=session_key, agent=agent, app=app)
    return REFRESH_UNAVAILABLE.format(reason=render.fit_ahead(shaped)), None


def _perform(
    tool_name: str,
    clean: Mapping[str, Any],
    svc: service.ComputerUseService,
    target: AppRef,
    rec: "ElementRec | None",
    text: str,
    request: "ClickRequest | DragRequest | None" = None,
    *,
    budget: SnapshotRequest,
    session_key: str,
    judged_in: "Snapshot | None" = None,
) -> str:
    """Call the driver for one mutating verb. Returns its confirmation text.

    *budget* is the walk the drift check just verified *rec* against. Every verb
    that resolves an index gets it, so the driver's own lookup numbers the tree the
    same way and index N stays the node the model was shown. *session_key* is the
    session a click's or a drag's point was aimed from, which the service checks it
    against once the call holds the pointer lane. *judged_in* is that snapshot for one that
    was judged in it and asked nobody.
    """
    if tool_name == TOOL_CLICK:
        assert isinstance(request, ClickRequest)  # built in step 3d
        # Cursor Motion: draw the visible cursor gliding to the target just before a
        # REAL-POINTER click, so the operator watching the desktop can see what the
        # agent is about to do. Only for the pointer-moving method — the app-scoped
        # and accessibility paths never move the physical cursor, so animating one
        # there would show a gesture that is not happening. Off by default, non-blocking,
        # and never a permit (both pointer permits were checked upstream).
        # A window the person does not see refuses one, so none is shown over what is here.
        seen = not (target.other_space or target.off_screen)
        if request.moves_pointer and request.point is not None and seen:
            overlay.show_pointer_motion(
                request.point[0], request.point[1], request.count, window_id=target.window_id
            )
        return svc.click(
            target, rec, request, budget=budget, session_key=session_key, snap=judged_in
        )
    if tool_name == TOOL_DRAG:
        assert isinstance(request, DragRequest)  # built in step 3d
        # The drag's START point: the glide shows the pointer arriving where the
        # sweep begins. The sweep itself is drawn by the real cursor the driver is
        # about to move, so animating the end point too would double it.
        if request.moves_pointer and not (target.other_space or target.off_screen):
            overlay.show_pointer_motion(
                request.start[0], request.start[1], window_id=target.window_id
            )
        return svc.drag(target, request, session_key=session_key, snap=judged_in)
    if tool_name == TOOL_TYPE_TEXT:
        return svc.type_text(target, rec, text, budget=budget)
    if tool_name == TOOL_SET_VALUE:
        assert rec is not None
        return svc.set_value(target, rec, text, budget=budget)
    if tool_name == TOOL_SCROLL:
        assert rec is not None
        direction = str(clean.get(ARG_DIRECTION) or "")
        raw_pages = clean.get(ARG_PAGES)
        pages = (
            float(raw_pages)
            if isinstance(raw_pages, (int, float)) and not isinstance(raw_pages, bool)
            else DEFAULT_SCROLL_PAGES
        )
        return svc.scroll(target, rec, direction, pages, budget=budget)
    if tool_name == TOOL_PERFORM_ACTION:
        assert rec is not None
        return svc.perform_action(target, rec, str(clean.get(ARG_ACTION) or ""), budget=budget)
    if tool_name == TOOL_PRESS_KEY:
        spec = str(clean.get(ARG_KEY) or "")
        # Parsed here, in the platform-free layer, so an unknown key is refused
        # BEFORE a keystroke is synthesized into a live window. ``parse_spec``
        # rather than ``parse_key``: the abstract grammar is what every platform
        # shares, while ``parse_key``'s ``(keycode, flags)`` pair is macOS-shaped
        # and would make this check silently macOS-only. A driver with its own
        # numeric table still resolves through ``keymap``'s vocabulary, so an
        # unsupported spelling cannot reach a real application on any platform.
        try:
            keymap.parse_spec(spec)
        except KeyParseError as exc:
            raise KeyParseError(f"{ERR_UNKNOWN_KEY.format(key=spec)} {exc}") from exc
        return svc.press_key(target, rec, spec, budget=budget)
    raise ComputerUseError(ERR_UNKNOWN_TOOL.format(tool=tool_name))


# ── Response shaping ──


def _launch_probe(name: str) -> AppRef:
    """An :class:`AppRef` standing in for an app that is not running yet.

    ``policy.check_app`` matches a bundle id, a process name and a window title, and a
    not-yet-launched application has only a NAME — so the name is repeated into all
    three fields. Every rule that matches on any of them therefore fires; a rule that
    could only match a resolved bundle id cannot, which is the residue the post-launch
    re-check covers.

    One function rather than two literals because it is built for the caller's raw
    string and again for each RESOLVED identity, and those have to describe the target
    identically. If they diverged, a rule could fire on one and not the other, which is
    exactly the prefix-alias bypass the second check exists to close.

    Anchored as a launch target, so an allowed-apps match on the name also asks the
    driver, exactly as :meth:`LaunchIdentity.as_app_ref` does for the resolved names.
    """
    return AppRef(name=name, pid=0, bundle_id=name, window_title=name, anchor=ANCHOR_LAUNCH_TARGET)


def _launch_refusal(
    who: LaunchIdentity,
    cfg: PolicyConfig,
    *,
    verify_anchor: "app_identity.AnchorVerifier | None",
) -> str | None:
    """Refuse a RESOLVED launch target, or ``None`` to allow it.

    Handed to the driver as ``permit`` so it runs where the resolved identity is known
    and before any process exists. The reason it takes a :class:`LaunchIdentity` rather
    than a name is that the resolution produces two spellings and the policy must see
    both — see :meth:`LaunchIdentity.as_app_ref`, which puts each in the field
    ``check_app`` reads it from. *verify_anchor* is the dispatch's identity check.
    """
    return policy.check_app(who.as_app_ref(), cfg, verify_anchor=verify_anchor)


def _refusal(
    detail: str,
    *,
    session_key: str,
    agent: str,
    app: str,
    tool_name: str = "",
) -> str:
    """The single exit for a refusal whose text can quote the operator's desktop.

    Also the single place a PRE-GATE refusal is audited. The gate
    audits its own denials and ``_audit_allowed`` records permitted calls, which left
    a hole between them: a schema ``ValidationError``, an unknown tool, a bad
    ``click_method``, a stale index, an unparseable key or the paste refusal all
    return through here WITHOUT ever reaching the gate, so nothing was recorded. An
    audit trail with a gap at "malformed or refused attempts" is the wrong shape for
    this surface — a burst of them is exactly the signal an investigation wants.

    ``tool_name`` is optional only because a handful of call sites refuse before the
    tool name is known to be meaningful; when it is empty the event still records the
    surface and the outcome.

    Refusal prose is not exempt from egress control just because the call failed.
    ``StaleIndex`` from a fingerprint drift embeds ``render.describe_record`` for
    BOTH the cached and the fresh element, i.e. two verbatim accessibility titles;
    a ``ComputerUseError`` from the driver quotes the app label; a
    ``ValidationError`` echoes an argument. So this applies the same two controls
    :func:`_render_snapshot` applies, in the same order:

    1. **the observation ceiling** — a policy that denies ``element_values`` or
       ``file_paths`` must not be readable around by provoking a drift, so the
       refusal's text is put THROUGH ``apply_observation_ceiling`` as the
       ``PAYLOAD_TEXT`` field (the channel ``_scrub_paths`` already understands),
       and the element-values deny — which has no per-field meaning in a flat
       sentence — drops the desktop detail entirely in favour of the ordinary
       "call ``computer_get_state`` again" instruction. Dropping rather than
       narrowing is the honest reading: a drift message IS an element value.
    2. **the redaction pass** — ``policy.redact_result``, the same call every
       renderer in :mod:`render` ends with.

    The ceiling's suppression notes are deliberately NOT appended here: a refusal
    is one sentence the model must act on, and "screenshot suppressed" alongside
    "call get_state again" would only be noise (nothing in a refusal carries
    pixels or a tree in the first place).

    A sentence quoting a very long title is cut to ``render.AHEAD_LIMIT``, so a reply
    with a tree under it still fits.

    Fail-closed on a ceiling that cannot be evaluated: ``permitted_observation_
    channels`` already returns the empty set on an error, which lands on the
    detail-dropping branch below.
    """
    _audit_refused(session_key, agent, tool_name)
    shaped = _shape_desktop_sentence(detail, session_key=session_key, agent=agent, app=app)
    return render.fit_ahead(f"{ERROR_PREFIX}{shaped}")


def _already_running(
    exc: AlreadyRunning,
    svc: service.ComputerUseService,
    cfg: PolicyConfig,
    *,
    verify_anchor: "app_identity.AnchorVerifier | None",
    session_key: str,
    agent: str,
    app: str,
    tool_name: str,
) -> str:
    """Refuse a second launch, then show the window that is already on screen.

    The window is read as ``computer_get_state`` reads it for this session: the target
    policy on the window the launch found, then :func:`_refusal_with_state`. A window
    the policy refuses is not reported as the app's: it gets the refusal any verb gives
    for it, and no read. The read is audited with the window it reads, as a launch is
    with the one it started: the call's row had none.
    """
    refusal = policy.check_app(exc.running, cfg, verify_anchor=verify_anchor)
    if refusal:
        return _refusal(refusal, session_key=session_key, agent=agent, app=app, tool_name=tool_name)
    _audit_allowed(session_key, agent, tool_name, exc.running)
    return _refusal_with_state(
        exc, svc, exc.running, session_key=session_key, agent=agent, app=app, tool_name=tool_name
    )


def _refusal_with_state(
    exc: "ReadAgain | AlreadyRunning",
    svc: service.ComputerUseService,
    target: AppRef,
    *,
    session_key: str,
    agent: str,
    app: str,
    tool_name: str,
    answer: "Callable[[Snapshot], str]" = lambda _now: "",
) -> str:
    """Refuse a drift, an expired snapshot or a second launch, then show the window now.

    Nothing acted. The window is walked in full, at the budget of the snapshot the call
    was refused against (the configured budgets when there is none) and without pixels,
    as an action's refresh is, and cached for this session, so the model's next call can
    act on an index shown here. The tree goes through :func:`_render_snapshot` (the
    ceiling, the floors and the redaction of any tree), never through the sentence, which
    takes :func:`_refusal`'s egress pass and length cut. The caller ran the
    target policy on *target* and audited the read. A failed walk leaves the plain refusal.

    *answer* says of the window as it is now why this is no error: the call was to pick an item
    of a menu that has closed by then.
    """
    budget = exc.budget if exc.budget is not None else service.snapshot_request()
    req = replace(budget, want_image=False)
    try:
        snap = svc.snapshot(target, req, session_key=session_key)
    except ComputerUseError:
        return _refusal(
            str(exc), session_key=session_key, agent=agent, app=app, tool_name=tool_name
        )
    picked = answer(snap)
    if picked:
        head = render.fit_ahead(policy.redact_result(picked))
        tree = _render_snapshot(snap, req, session_key=session_key, agent=agent, app=app)
        return f"{ACTION_RESULT_HEADER.format(detail=head)}\n{tree}"
    sentence = f"{exc.fact} {REFUSAL_READ_AGAIN}"
    refusal = _refusal(sentence, session_key=session_key, agent=agent, app=app, tool_name=tool_name)
    tree = _render_snapshot(snap, req, session_key=session_key, agent=agent, app=app)
    return f"{REFUSAL_STATE_HEADER.format(refusal=refusal)}\n{tree}"


def _declared_observations(tool_name: str) -> tuple[str, ...]:
    """The observation channels a tool's reply would carry, for the gate.

    Only the MANDATORY channel of each observation tool is declared, and only for
    the observation tools:

    * ``computer_get_state`` declares ``a11y_tree``. Denying it denies the call —
      correct, because "no accessibility tree" has no partial form. ``screenshot``
      is deliberately NOT declared: a fleet that denies pixels must still be able
      to read a tree, so that channel is enforced by response shaping (the call
      succeeds with the image omitted and annotated) rather than by a gate denial.
    * ``computer_list_apps`` declares ``window_titles`` — the only user data it
      can disclose.
    * A mutator declares nothing. Its refreshed tree is narrowed by the response
      shaper; declaring a channel here would let "deny screenshots" silently
      become "deny clicking".
    """
    if tool_name == TOOL_GET_STATE:
        return (OBS_A11Y_TREE,)
    if tool_name == TOOL_LIST_APPS:
        return (OBS_WINDOW_TITLES,)
    return ()


# ── Helpers ──


def _mutation_walk_budget(
    svc: "service.ComputerUseService", target: AppRef, *, session_key: str
) -> SnapshotRequest:
    """The tree budget a mutating action's walks must use.

    A mutating tool accepts no ``max_tree_nodes`` / ``max_tree_depth`` /
    ``text_limit`` arguments — the model set those on the ``computer_get_state`` that
    produced the indices it is now acting on. So the drift-verification walk and the
    post-action refresh both have to reproduce THAT walk, not the config default:
    with the default, an index above it resolves to "no element at that index", and
    the refresh the model is handed next is truncated the same way, so calling
    ``computer_get_state`` again cannot break the loop.

    Falls back to the config default when the cache holds no stamped budget (a
    snapshot a backend built directly, or an action on an app with no cached state —
    which the freshness check refuses moments later anyway).
    """
    # Also of a snapshot that ran out since the freshness check: its indices are what the
    # action goes by.
    cached = svc.index.held(target.window_key, session_key=session_key, turn=active_turn())
    if cached is not None and cached.walk_budget is not None:
        return cached.walk_budget
    return service.snapshot_request()


def _static_refusal(detail: str, *, session_key: str, agent: str, tool_name: str) -> str:
    """An audited exit for a refusal made of this package's OWN static prose.

    Distinct from :func:`_refusal`, and the difference is the point. ``_refusal``
    handles text that can quote the operator's desktop and therefore has to traverse
    the observation ceiling and the redaction pass. These refusals are static
    sentences about the CALLER'S OWN request — an unregistered tool name, the feature
    being disabled, a missing ``element_index``, a coordinate form under a targets
    ceiling, a malformed pointer request, a governance denial — so shaping them would
    be pointless work on a string that contains nothing to shape. The backend's
    desktop-session refusal is the one about the host rather than the request, and it
    carries no desktop text either: it is final prose the backend wrote.

    What they DID share with ``_refusal`` and were missing is the audit: six sites
    returned ``f"{ERROR_PREFIX}{…}"`` inline, so
    a malformed CLI click produced no SEL record at all. Routing them through one
    helper is what makes that structural rather than a rule to remember — a future
    seventh refusal cannot be added without either using this or being obviously
    inconsistent with the five beside it.
    """
    _audit_refused(session_key, agent, tool_name)
    return f"{ERROR_PREFIX}{detail}"


def _audit_refused(session_key: str, agent: str, tool_name: str) -> None:
    """SEL-audit a PRE-GATE refusal (validation, unknown tool, stale index, paste …).

    Deliberately records NO resources: the refusal text can quote a window title or
    an accessibility value, and this event fires before the observation ceiling has
    been applied to it — so the audit line carries the fact and the tool name, never
    the desktop detail. ``log_tool_invocation`` redacts its own fields, but "redacted
    credentials" is a weaker guarantee than "never included".

    Best-effort and logged, matching :func:`_audit_allowed`: an audit failure must not
    turn a refusal into a crash.
    """
    try:
        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            source="mcp",
            tool_name=tool_name or "computer_use",
            tool_kind="computer_use",
            outcome="refused",
            resources="",
        )
    except Exception:
        logger.debug("computer-use refusal audit failed", exc_info=True)


def _audit_allowed(session_key: str, agent: str, tool_name: str, target: "AppRef | None") -> None:
    """SEL-audit an ALLOWED computer-use call.

    Every call is audited, not only refusals: the operator's record of what the
    agent did to their desktop is the whole point of an audit trail for this
    surface, and a permitted ``set_value`` in an authenticated app is exactly the
    event a later investigation needs. Denials are audited inside the gate.

    Best-effort — an audit failure must not wedge an authorized call — but logged,
    never swallowed silently.
    """
    try:
        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            source="mcp",
            tool_name=tool_name,
            tool_kind="computer_use",
            outcome="allowed",
            # The resolved identity, not the agent's claim — the same value the
            # gate authorized. ``log_tool_invocation`` redacts its own fields.
            resources="" if target is None else target.label,
        )
    except Exception:
        logger.debug("computer-use allow audit failed", exc_info=True)


__all__ = ["dispatch", "dispatch_tool", "refuse_while_stopping"]

#: The owner modules, lowest layer first.
_OWNERS = ("kiro_crew.computer_use.tools_args", "kiro_crew.computer_use.tools_shape")
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name this module serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule

if TYPE_CHECKING:  # every owner-defined name in _EXPORTS, for type checkers and IDEs
    from kiro_crew.computer_use.tools_args import (  # noqa: F401
        ARG_CLICK_COUNT,
        ARG_CLICK_METHOD,
        ARG_DRAG_PATH,
        ARG_DRAG_STEPS,
        ARG_FROM_X,
        ARG_FROM_Y,
        ARG_MOUSE_BUTTON,
        ARG_TO_X,
        ARG_TO_Y,
        ARG_X,
        ARG_Y,
        _opt_point,
    )
    from kiro_crew.computer_use.tools_shape import (  # noqa: F401
        _QUOTED_RUN_RE,
        _element_from_payload,
        _element_payload,
        _frame_from_payload,
        _strip_desktop_detail,
        _with_notes,
    )
