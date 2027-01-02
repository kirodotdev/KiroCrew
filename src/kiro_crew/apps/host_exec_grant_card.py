"""``ctx.lifecycle.request_host_exec_grant``: an app's missing grant, written on the owner's yes.

An app's host-exec grant (``host_exec_grants``) is the sandbox-sealed marker the
owner's enable writes, and every reader of the owner's enable reads it, never the
agent-writable ``installed.json``. An install that turned an app on before the marker
existed has ``enabled: true`` in its record and no marker, so each of those readers
refuses the app until the owner turns it off and on again. This card gives that owner
a direct path, for any app, bound to the asking app's own name (App Kit seam level
74), with the power the owner's re-enable has and no more.

When an app asks, the gateway raises ONE person-only approval card per app
(``DashboardState.request_approval``, ``person_only``) in the dashboard tab of the
calling session, and only an approval the owner gave writes the grant:

* the app is the context's own: no argument names an app, so no app asks for, or
  writes, another app's grant;
* a card is raised only while the record says the app is on and governance permits
  activating it (``_app_activation_denied``, the check ``enable_app`` applies), and
  both are read again under the record lock ``disable_app`` holds while it writes the
  record and revokes the grant, right before the grant is written, so a disable or a
  denying policy that lands while the card is open wins;
* the card is person-only, so a Trust or YOLO sweep leaves it open, and an app token
  never resolves a state-level approval (``_resolve_app_approval``);
* the answer must be the owner's own: the card's shared-decision record must name a
  responder ``is_owner_principal`` accepts. An answer no person gave (a channel button,
  an expiry, any path with no verified responder) or a teammate's answer writes
  nothing;
* every decision is a Security Event Log row attributed ``app:<app>`` as ``ctx.audit``
  writes its rows, and the ``allowed`` row is written fail-closed before the grant, so
  a grant whose row could not land is not written.

The record is only the reason to ask, never the authority: a forged record raises the
card at most. The app writes the card's question and detail line; the gateway writes
the title, which names the access (a chat's approval bar shows the title alone), and
appends to the detail line the sentence that tells the owner to reject when they never
turned the app on, so no app's wording can drop it from the surfaces that show the
detail (the Command Center card, the notification feed). The owner's "no" is remembered for that
app until the gateway restarts, so a looping caller cannot raise the card again; an
unanswered card can be asked again on a later call.

Every import of the gateway's own modules is made at call time, so the lifecycle SDK
that publishes this stays cheap to import.
"""

from __future__ import annotations

import asyncio
import logging
import math
import uuid
from typing import Any

logger = logging.getLogger(__name__)

#: The answers. ``""`` is the third: nobody was asked, or the owner did not allow it.
GRANTED = "granted"
ASKED = "asked"

#: How long a call waits for the owner's answer when the app names no wait, and the
#: longest it may name. Past the wait the call answers ``"asked"`` and the card stays
#: open. The default sits below an agent tool's usual 30s timeout, so the agent that
#: called the app's route hears the answer.
DEFAULT_GRANT_WAIT_SECS = 20.0
MAX_GRANT_WAIT_SECS = 30.0

#: The longest card question and detail line an app may write, in characters.
MAX_CARD_TEXT_CHARS = 2000

#: The audit operation, prefixed with the app's name as ``ctx.audit`` prefixes it.
OPERATION = "host_exec_grant"
APPROVAL_ID_PREFIX = "host-exec-grant-"

#: The card's title and the sentence closing its detail line, written by the gateway
#: for every app.
CARD_TITLE = "{app}: allow it to run its work on this machine"
CARD_GUARD = (
    "Allow does the same as turning {app} on in the App Store. "
    "If you never turned {app} on, reject."
)

# The ``error`` of each refusal row.
NOT_AN_APP_NAME = "not an app name"
NOT_ENABLED = "the app is not turned on"
GOVERNANCE_DENIED = "governance does not permit activating the app"
CHECK_FAILED = "the app's record or policy could not be read"
NO_DASHBOARD = "no dashboard to ask"
ALREADY_DECLINED = "the owner already declined"
OWNER_DECLINED = "the owner declined"
NO_OWNER_ANSWER = "no answer from the owner"
NOT_THE_OWNERS_ANSWER = "the answer was not the owner's own"
UNRECORDED = "the grant could not be recorded in the security event log"
WRITE_FAILED = "the grant could not be written"
CARD_FAILED = "the card failed"

#: The one open card's task per app, and the apps whose owner said no, for the
#: gateway's life. ``reset`` clears both (a test starts clean).
_pending: dict[str, asyncio.Task[bool]] = {}
_declined: set[str] = set()


def reset() -> None:
    """Forget every open card and every remembered "no"."""
    for task in list(_pending.values()):
        if not task.done():
            try:
                task.cancel()
            except RuntimeError:  # its loop is already closed
                pass
    _pending.clear()
    _declined.clear()


def card_text(value: object, field: str) -> str:
    """*value* as one of the app's two card lines, or the refusal it raises."""
    if not isinstance(value, str):
        raise TypeError(f"{field} must be a str")
    text = value.strip()
    if not text:
        raise ValueError(f"{field} must not be empty")
    if len(text) > MAX_CARD_TEXT_CHARS:
        raise ValueError(f"{field} is longer than {MAX_CARD_TEXT_CHARS} characters")
    return text


def bounded_wait(wait_secs: object) -> float:
    """*wait_secs* clamped into ``[0, MAX_GRANT_WAIT_SECS]``; a non-number is the default."""
    if isinstance(wait_secs, bool) or not isinstance(wait_secs, (int, float)):
        return DEFAULT_GRANT_WAIT_SECS
    if math.isnan(wait_secs) or wait_secs < 0:
        return DEFAULT_GRANT_WAIT_SECS
    return min(float(wait_secs), MAX_GRANT_WAIT_SECS)


def _audit(app: str, outcome: str, *, resources: str = "", error: str = "") -> None:
    """One best-effort row under ``<app>.host_exec_grant``, as ``ctx.audit.record`` writes it."""
    from kiro_crew.apps.audit_sdk import AuditSDK

    AuditSDK(app, named_by_gateway=True).record(
        OPERATION, outcome, resources=resources, error=error
    )


def _refusal(app: str) -> str:
    """``""`` while *app*'s record says on and governance permits activating it, else why not."""
    from kiro_crew.apps import manager

    if not manager.is_app_enabled(app):
        return NOT_ENABLED
    if manager._app_activation_denied(app) is not None:
        return GOVERNANCE_DENIED
    return ""


def _grant_if_still_allowed(app: str, resources: str) -> tuple[str, str]:
    """Write *app*'s grant unless the record or governance now refuses it.

    ``disable_app`` holds the same record lock while it writes the record and revokes
    the grant, so a disable cannot land between this check and the write and leave a
    disabled app holding a grant. The ``allowed`` row is written first and fail-closed.
    Returns the outcome and error of the row the caller still owes, ``("allowed", "")``
    once the grant is written (its row is already written).
    """
    from kiro_crew.apps import host_exec_grants, manager
    from kiro_crew.apps.audit_sdk import AuditSDK

    with manager.app_record_lock(app):
        refusal = _refusal(app)
        if refusal:
            return "denied", refusal
        try:
            AuditSDK(app, named_by_gateway=True).record_or_raise(
                OPERATION, "allowed", resources=resources
            )
        except Exception:  # noqa: BLE001 - an unrecorded grant is not written
            logger.warning("app %s: the grant's audit row did not land; not granted", app)
            return "failed", UNRECORDED
        if not host_exec_grants.grant_host_exec(app):
            return "failed", WRITE_FAILED
        return "allowed", ""


def _owner_outcome(state: Any, approval_id: str) -> str | None:
    """The outcome the owner, as a verified person, gave *approval_id*, or ``None``."""
    from kiro_crew.shared_crew.collab import DecisionState
    from kiro_crew.shared_crew.decisions import decisions_for, state_approval_decision_id
    from kiro_crew.shared_crew.owner import is_owner_principal

    decision = decisions_for(state).get(state_approval_decision_id(approval_id))
    if (
        decision is None
        or decision.state is not DecisionState.RESOLVED
        or decision.responder is None
        or not is_owner_principal(decision.responder)
    ):
        return None
    return str(decision.outcome)


def _dashboard_state(request: Any) -> Any | None:
    """The dashboard state *request*'s gateway holds, or ``None`` when there is none."""
    getter = getattr(getattr(request, "app", None), "get", None)
    if not callable(getter):
        return None
    try:
        state = getter("state")
    except Exception:  # noqa: BLE001 - no readable state is no dashboard
        return None
    return state if callable(getattr(state, "request_approval", None)) else None


def _session_of(request: Any) -> str:
    """The calling session's key (``X-Session-Key``), or ``""``."""
    headers = getattr(request, "headers", None)
    try:
        key = headers.get("X-Session-Key", "") if headers is not None else ""
    except Exception:  # noqa: BLE001 - an unreadable header names no session
        return ""
    return key.strip() if isinstance(key, str) else ""


async def _attested_session_of(request: Any) -> str:
    """The calling session's key when the transport vouches for it, else ``""``.

    Only such a key may tell a Slack thread about the card
    (``channel_host.card_notice``): a bare header is the caller's own word.
    """
    key = _session_of(request)
    get = getattr(request, "get", None)
    if not key or not callable(get) or get("internal_auth") is not True:
        return ""
    from kiro_crew.member_memory_auth import session_key_is_attested

    try:
        # Attestation reads key files, so it runs off the event loop.
        attested = await asyncio.to_thread(session_key_is_attested, request, key)
    except Exception:  # noqa: BLE001 - an unreadable attestation vouches for nothing
        return ""
    return key if attested is True else ""


def _slot_of(request: Any) -> str:
    """The dashboard tab of the calling session, or ``""``. Where the card shows, nothing more.

    The tab running a turn on the key comes first (``_displaying_slot``), so two
    result tabs on one closed chat show the card in the one the owner is using.
    Otherwise the published tab name comes first (``dashboard_tab_name``), so a
    Task Runner result chat and a workflow result tab are found; the key's fold
    answers when no published name names one.
    """
    from kiro_crew.dashboard.chat_utils_slots import dashboard_slot_key
    from kiro_crew.session_surface import dashboard_tab_name

    key = _session_of(request)
    if not key:
        return ""
    state = _dashboard_state(request)
    if state is not None:
        try:
            from kiro_crew.dashboard.state import _displaying_slot

            slot = _displaying_slot(state, key)
        except Exception:  # noqa: BLE001 -- an unreadable state keeps the published name
            slot = None
        name = getattr(slot, "key", "") if slot is not None else ""
        if isinstance(name, str) and name:
            return name
    return dashboard_tab_name(key) or dashboard_slot_key(key)


async def _ask(
    app: str, state: Any, slot: str, text: str, purpose: str, session_key: str = ""
) -> bool:
    """:func:`_ask_once`, with a failure read as no grant (it runs on after the call returns)."""
    try:
        return await _ask_once(app, state, slot, text, purpose, session_key)
    except Exception:  # noqa: BLE001 - nothing is written on a failure
        logger.warning("app %s: the host-exec grant card failed", app, exc_info=True)
        _audit(app, "failed", error=CARD_FAILED)
        return False


async def _ask_once(
    app: str, state: Any, slot: str, text: str, purpose: str, session_key: str = ""
) -> bool:
    """Raise the card, wait for it, and write the grant on the owner's yes.

    *session_key* is the asking session: its own Slack-started turn tells its thread.
    """
    from kiro_crew.apps import host_exec_grants

    # An earlier card may have written the grant while this call awaited its checks.
    if await asyncio.to_thread(host_exec_grants.host_exec_granted, app):
        return True
    approval_id = f"{APPROVAL_ID_PREFIX}{app}-{uuid.uuid4().hex}"
    resources = f"approval={approval_id}"
    _audit(app, "asked", resources=f"{resources} slot={slot}" if slot else resources)
    if session_key:
        # By the app's name alone: the question and detail are the app's words.
        from kiro_crew.channel_host import card_notice

        card_notice.note_card(
            slot,
            approval_id,
            card_notice.APPROVAL,
            f"{app} host access",
            session_key=session_key,
        )
    approved = await state.request_approval(
        approval_id,
        app,
        CARD_TITLE.format(app=app),
        tool_input=text,
        tool_purpose=f"{purpose} {CARD_GUARD.format(app=app)}",
        slot=slot,
        person_only=True,
    )
    outcome = _owner_outcome(state, approval_id)
    if not approved:
        if outcome is not None and outcome != "approved":
            _declined.add(app)
            _audit(app, "denied", resources=resources, error=OWNER_DECLINED)
        else:
            _audit(app, "denied", resources=resources, error=NO_OWNER_ANSWER)
        return False
    if outcome != "approved":
        _audit(app, "denied", resources=resources, error=NOT_THE_OWNERS_ANSWER)
        return False
    result, error = await asyncio.to_thread(_grant_if_still_allowed, app, resources)
    if result != "allowed":
        _audit(app, result, resources=resources, error=error)
        return False
    return True


async def request_grant(
    app: str, request: Any, *, text: str, purpose: str, wait_secs: float
) -> str:
    """Try to get *app*'s missing grant from the owner, for one call.

    Reached only through ``AppLifecycleSDK.request_host_exec_grant``, which passes the
    context's own name. ``"granted"`` when the grant is there now; ``"asked"`` while
    the card waits for the owner past *wait_secs*; ``""`` when nobody is asked (the
    record says off, governance refuses, the owner already said no, there is no
    dashboard to ask) or the owner did not allow it. *text* and *purpose* are checked
    before anything is read.
    """
    from kiro_crew.apps import host_exec_grants

    question = card_text(text, "text")
    detail = card_text(purpose, "purpose")
    wait = bounded_wait(wait_secs)
    if not host_exec_grants._is_app_name(app):
        _audit(app, "denied", error=NOT_AN_APP_NAME)
        return ""
    if await asyncio.to_thread(host_exec_grants.host_exec_granted, app):
        return GRANTED
    if app in _declined:
        _audit(app, "denied", error=ALREADY_DECLINED)
        return ""
    try:
        refusal = await asyncio.to_thread(_refusal, app)
    except Exception:  # noqa: BLE001 - an unread record or policy asks nobody
        logger.warning("app %s: could not check the record before a grant card", app)
        refusal = CHECK_FAILED
    if refusal:
        _audit(app, "denied", error=refusal)
        return ""
    state = _dashboard_state(request)
    if state is None:
        _audit(app, "denied", error=NO_DASHBOARD)
        return ""
    # Awaited before the checks below, which run with no await up to the card's
    # registration: two calls may not both find no card and raise two.
    attested = await _attested_session_of(request)
    # Read again after the awaits above: the owner may have said no meanwhile.
    if app in _declined:
        _audit(app, "denied", error=ALREADY_DECLINED)
        return ""
    task = _pending.get(app)
    if task is None or task.done():
        task = asyncio.ensure_future(
            _ask(app, state, _slot_of(request), question, detail, attested)
        )
        _pending[app] = task
    try:
        granted = await asyncio.wait_for(asyncio.shield(task), wait)
    except asyncio.TimeoutError:
        return ASKED
    return GRANTED if granted else ""
