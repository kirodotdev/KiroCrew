"""The computer-use enable check, and the audit of what it allowed.

Deliberately small. An earlier revision of this module carried a full governance
model for computer use — eight ``SCOPE_CATALOG`` rows (capability, actions, apps,
app_names, observations, targets, approval, pointer), an unattended-surface
refusal, an interactive-approval floor, and a per-app disclosure filter. All of it
is gone: the product decision is that computer use is one operator opt-in, and
after that the agent drives the desktop the way the operator would.

What remains here is the one question worth asking on every call — *is the feature
on?* — plus the SEL audit trail, so the operator has a record of what the agent did
to their desktop.

Where the real protections live now, none of which is in this file:

* the **primary enable** is on the keystone ``computer_use.json``
  (``enable_state``), which ``security._SENSITIVE_HOME_DIRS`` fences the agent away
  from. That is what keeps "the agent cannot turn on its own desktop automation"
  true, and it is checked at the dispatch chokepoint in :mod:`tools`;
* **KiroCrew's own window** is refused by :mod:`policy`, because driving our own
  Settings UI would route around the keystone above;
* **password fields** are never read and never photographed (``ElementRec.secure``
  → the renderer emits a placeholder, and a window holding one gets no screenshot
  at all). That is a privacy floor, not a policy knob;
* **credential redaction** on the way out is the repo-wide control every other
  egress path already runs.

One observation channel is withheld here: the ``screenshot`` channel, from a desktop
agent session while the owner's screenshot switch (the keystone
``desktop_agent_screenshots`` leaf) is off. :func:`permitted_observation_channels`
answers it, and every capture path (the tool replies, the live view, the frame relay)
asks that one function, so a desktop session's pixels are never captured;
:func:`apply_observation_ceiling` drops any image that reaches it anyway.

Nothing here touches ctypes or a platform framework, and the one file it reads is the
keystone, for a desktop agent session only, so this module imports and tests
identically on macOS, Linux, Windows and in CI.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

from kiro_crew.computer_use import focus_guard
from kiro_crew.computer_use.types import (
    ALL_OBSERVATION_CHANNELS,
    AUDIT_POINTER_ITEM,
    AUDIT_TOOL_PREFIX,
    OBS_SCREENSHOT,
    OBS_SUPPRESSED_DESKTOP_NOTE,
    OBS_SUPPRESSED_NOTE,
    OBS_UNCHECKED_DESKTOP_NOTE,
    REFUSAL_POINTER_NOT_ENABLED,
)
from kiro_crew.platform.governance import (
    CU_CLASS_MUTATE,
    computer_use_action_classes,
)

logger = logging.getLogger(__name__)

# Payload keys the renderers hand to :func:`apply_observation_ceiling`, and read
# back out of it. Named constants because ``tools`` and ``render`` both build and
# destructure these dicts, and a typo would silently drop a field rather than fail.
PAYLOAD_SCREENSHOT = "screenshot"
PAYLOAD_SCREENSHOT_META = ("screenshot_width", "screenshot_height", "screenshot_bytes")
PAYLOAD_WINDOW_TITLE = "window_title"
PAYLOAD_ELEMENTS = "elements"
PAYLOAD_APPS = "apps"
PAYLOAD_NOTES = "notes"
PAYLOAD_TEXT = "text"
ELEMENT_VALUE_KEY = "value"
ELEMENT_TITLE_KEY = "title"
APP_WINDOW_TITLE_KEY = "window_title"

# The SEL ``resources`` item a keyboard focus take is recorded with, and its values: the
# driver moved the user's keyboard focus, or it may have, or it borrowed the target's own
# window for the keys, which leaves the user's focus where it is.
AUDIT_FOCUS_ITEM = "focus={take} cause={cause} outcome={outcome}"
AUDIT_FOCUS_TAKEN = "taken"
AUDIT_FOCUS_POSSIBLE = "possible"
AUDIT_FOCUS_BORROWED = "borrowed"


def require_computer_use(
    action: str,
    *,
    session_key: str,
    agent: str = "",
    app: str = "",
    app_bundle_id: str = "",
    app_display_name: str = "",
    observations: "Any" = (),
    target_roles: "Any" = (),
    requires_app_identity: bool = True,
    approval_recorded: bool = False,
) -> "str | None":
    """Always returns ``None`` (proceed). Audits the call.

    The signature is preserved so ``tools.py``'s ordered chokepoint reads the same
    and so a future edition can reintroduce a decision here without touching every
    call site — but there is no governance decision to make here. The keystone
    primary enable, checked upstream in :mod:`tools`, is the whole gate.

    Every parameter after ``action`` is accepted and ignored on purpose rather than
    deleted: they are the identity the SEL audit records, and dropping them from the
    signature would make the audit line poorer for no gain.
    """
    _audit_allowed(session_key, agent, action, app_bundle_id or app_display_name)
    return None


def require_pointer_move(
    action: str,
    *,
    method: str,
    session_key: str,
    agent: str = "",
    app: str = "",
    pointer_enabled: bool = True,
) -> "str | None":
    """Always returns ``None`` when the feature is on.

    The real-pointer path needs no second opt-in (``allow_pointer_move``) and
    no governance permit of its own: one enable covers the feature,
    and ``policy.resolve_click_method`` still requires the model to NAME
    ``click_method: "global"`` explicitly — ``auto`` never resolves to it, so the
    pointer is never warped by accident.

    ``pointer_enabled`` is retained (defaulting to True) only so an in-process
    caller can still refuse locally if it wants to.
    """
    if not pointer_enabled:
        return REFUSAL_POINTER_NOT_ENABLED
    return None


def audit_pointer_move(
    action: str,
    *,
    method: str,
    session_key: str,
    agent: str = "",
    app_label: str = "",
) -> None:
    """SEL-audit a real-pointer gesture. Best-effort; never raises.

    Retained after the governance removal because it is the one record that says
    the operator's physical cursor was moved — the thing they would most want to
    find in a log afterwards.

    ``tool_kind`` is deliberately its OWN value rather than the plain
    ``computer_use`` every other call uses: it is what makes "did the agent ever
    take control of my mouse?" answerable with one filter over the trail, instead of
    requiring the reader to parse ``resources`` on every computer-use row.
    """
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            source="mcp",
            tool_name=f"{AUDIT_TOOL_PREFIX}{action}",
            tool_kind="computer_use_pointer",
            outcome="ok",
            resources=(
                AUDIT_POINTER_ITEM.format(method=method)
                + (f" app={app_label}" if app_label else "")
            ),
        )
    except Exception:
        logger.debug("pointer-move audit failed", exc_info=True)


def audit_focus_take(
    action: str,
    *,
    taken: "bool | None",
    session_key: str,
    agent: str = "",
    app_label: str = "",
    cause: str = focus_guard.CAUSE_ACTION,
) -> None:
    """SEL-audit a keyboard focus take. Best-effort; never raises.

    *taken* is the result's report (``DriverResult.took_focus``, or the target
    coming to the front during the call): ``True`` is recorded as ``focus=taken``,
    ``None`` as ``focus=possible``, and ``False`` records nothing. *cause* is the
    ``focus_guard`` word for what the call was doing (``action`` or ``launch``), and
    the outcome is ``left``: nothing gives the focus back, so the user's next
    keystrokes go to the target app until they click elsewhere. The model reads
    the same take in the result's note; this is the operator's record of it.

    Its own ``tool_kind``, as :func:`audit_pointer_move` has for the mouse, so "did
    the agent ever take my keyboard?" is one filter over the trail. A refused call
    is recorded too: keystrokes a verb did not send did not give the focus back.
    """
    if taken is False:
        return
    _audit_focus(
        action,
        AUDIT_FOCUS_ITEM.format(
            take=AUDIT_FOCUS_TAKEN if taken is True else AUDIT_FOCUS_POSSIBLE,
            cause=cause,
            outcome=focus_guard.OUTCOME_LEFT,
        ),
        session_key=session_key,
        agent=agent,
        app_label=app_label,
    )


def audit_focus_borrow(
    action: str, *, session_key: str, agent: str = "", app_label: str = ""
) -> None:
    """SEL-audit a keyboard call that borrowed its target's window. Best-effort; never raises.

    In the trail of :func:`audit_focus_take`, written before the first key is sent. It
    names the verb and the app, never what was typed.
    """
    _audit_focus(
        action,
        AUDIT_FOCUS_ITEM.format(
            take=AUDIT_FOCUS_BORROWED,
            cause=focus_guard.CAUSE_ACTION,
            outcome=focus_guard.OUTCOME_IN_CALL,
        ),
        session_key=session_key,
        agent=agent,
        app_label=app_label,
    )


def _audit_focus(action: str, item: str, *, session_key: str, agent: str, app_label: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            source="mcp",
            tool_name=f"{AUDIT_TOOL_PREFIX}{action}",
            tool_kind="computer_use_focus",
            outcome="ok",
            resources=item + (f" app={app_label}" if app_label else ""),
        )
    except Exception:
        logger.debug("focus audit failed", exc_info=True)


def is_mutating_action(action: str) -> bool:
    """Whether *action* synthesizes input into another application.

    Reads the code-owned class table in ``platform/governance.py`` rather than a
    private copy, so "which verbs are mutating" has one definition.
    """
    return CU_CLASS_MUTATE in computer_use_action_classes(action)


def permitted_observation_channels(
    *, session_key: str = "", agent: str = "", app: str = ""
) -> frozenset[str]:
    """Every observation channel, less ``screenshot`` for a desktop agent caller.

    A desktop agent caller (:func:`kiro_crew.computer_use.desktop_agent.desktop_caller`,
    with whether the call running on this thread came with an attested key) gets no
    screenshot while the owner's switch (the keystone ``desktop_agent_screenshots`` leaf) is
    off, or on by default with no Run check passed yet on a Mac; every other caller gets every
    channel. A check that cannot be made withholds the screenshot.

    Kept as the one function the screenshot relay, the live view and the renderers ask,
    so they keep one shared answer.
    """
    if _desktop_screenshots_withheld(session_key):
        return frozenset(ALL_OBSERVATION_CHANNELS) - {OBS_SCREENSHOT}
    return frozenset(ALL_OBSERVATION_CHANNELS)


def withheld_screenshot_note(*, session_key: str = "") -> str:
    """The note a ``computer_get_state`` carries when its screenshot was withheld."""
    if _desktop_screenshots_withheld(session_key):
        return (
            OBS_UNCHECKED_DESKTOP_NOTE
            if screenshots_wait_for_check()
            else OBS_SUPPRESSED_DESKTOP_NOTE
        )
    return OBS_SUPPRESSED_NOTE


def screenshots_wait_for_check() -> bool:
    """Whether a desktop agent's screenshots wait for the owner's Run check. Never raises."""
    try:
        from kiro_crew.computer_use import desktop_agent, enable_state

        choice = enable_state.desktop_agent_screenshots_choice()
        return desktop_agent.screenshots_need_check(choice)
    except Exception:
        logger.debug("desktop agent screenshot check failed", exc_info=True)
        return False


def _desktop_screenshots_withheld(session_key: str) -> bool:
    try:
        from kiro_crew.computer_use import desktop_agent

        return desktop_agent.screenshots_withheld(
            session_key, attested=desktop_agent.call_attested(session_key)
        )
    except Exception:
        logger.debug("desktop agent screenshot check failed", exc_info=True)
        return True


def apply_observation_ceiling(
    payload: Mapping[str, Any], *, session_key: str = "", agent: str = "", app: str = ""
) -> dict[str, Any]:
    """*payload*, with any screenshot dropped when the ``screenshot`` channel is withheld.

    The capture paths already ask :func:`permitted_observation_channels` before they
    capture, so a withheld screenshot is normally never taken; this drops one that
    reached a reply anyway. Nothing else is narrowed: the renderers' own secure-field
    suppression and the package-wide credential redaction are what protect the rest.
    """
    shaped = dict(payload)
    if shaped.get(PAYLOAD_SCREENSHOT) and OBS_SCREENSHOT not in permitted_observation_channels(
        session_key=session_key, agent=agent, app=app
    ):
        shaped[PAYLOAD_SCREENSHOT] = ""
        for key in PAYLOAD_SCREENSHOT_META:
            if key in shaped:
                shaped[key] = 0
    return shaped


def app_is_disclosable(
    *,
    bundle_id: str,
    display_name: str,
    session_key: str = "",
    agent: str = "",
    app: str = "",
) -> bool:
    """Whether ``computer_list_apps`` may name this application.

    Only "does it have an identity at all" — an app with neither a bundle id
    nor a display name is dropped because there is nothing to show, not because a
    policy forbids it.
    """
    return bool(bundle_id or display_name)


def _audit_allowed(session_key: str, agent: str, action: str, target: str) -> None:
    """SEL-audit an allowed computer-use call. Best-effort; never raises.

    Every call is audited, not only the interesting ones: with the governance layer
    removed, this trail is the operator's primary record of what the agent did to
    their desktop.
    """
    try:
        from kiro_crew.sel import sel

        sel().log_tool_invocation(
            session_key=session_key,
            agent=agent or "kirocrew",
            source="mcp",
            tool_name=f"{AUDIT_TOOL_PREFIX}{action}",
            tool_kind="computer_use",
            outcome="ok",
            resources=f"app={target}" if target else "",
        )
    except Exception:
        logger.debug("computer-use audit failed", exc_info=True)


__all__ = [
    "APP_WINDOW_TITLE_KEY",
    "ELEMENT_TITLE_KEY",
    "ELEMENT_VALUE_KEY",
    "PAYLOAD_ELEMENTS",
    "PAYLOAD_SCREENSHOT",
    "PAYLOAD_SCREENSHOT_META",
    "PAYLOAD_WINDOW_TITLE",
    "PAYLOAD_APPS",
    "PAYLOAD_NOTES",
    "PAYLOAD_TEXT",
    "app_is_disclosable",
    "apply_observation_ceiling",
    "audit_focus_take",
    "audit_pointer_move",
    "is_mutating_action",
    "permitted_observation_channels",
    "require_computer_use",
    "require_pointer_move",
    "withheld_screenshot_note",
]
