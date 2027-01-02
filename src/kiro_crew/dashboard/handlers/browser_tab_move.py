"""The tab move an op reports: a popup opened or closed under the agent's last answer.

Split out of ``browser_ops`` (which re-exports every name), unchanged.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness.governance import DENIED_CODE
from kiro_crew.browser_harness.live_hub import LiveHub
from kiro_crew.browser_harness.recording import clean_url_cut

#: Longest popup ``url`` and ``title`` an answer carries (the live hub's caps).
POPUP_URL_CAP = 2048
POPUP_TITLE_CAP = 300


#: Ops that act on an element or a point of the current page. A ref or a coordinate
#: is per document (``e1`` exists on every page), so after the bind moved the chat
#: onto a different page such an op would hit an unrelated element.
_PAGE_TARGETED_OPS = frozenset(
    {
        "click",
        "drag",
        "scroll",
        "type",
        "fill",
        "paste",
        "press_key",
        "dispatch_key",
        "hover",
        "select_option",
        "upload",
        "dialog",
        "reflex",
    }
)


#: What each kind of unreported tab move tells the agent.
_TAB_MOVE_HINTS = {
    "popup": "a popup window opened and is now the current tab; snapshot it. "
    "When it closes, ops return to the tab that opened it.",
    "popup_closed": "the popup window closed; ops now run on the tab that opened it. "
    "Snapshot it.",
}


def _refused_for_tab_move(
    hub: LiveHub, key: str, op: str, args: dict[str, Any], *, app: bool = False
) -> dict[str, Any] | None:
    """The refusal for a page-targeted op while a tab move is unreported, or ``None``.

    The ref or point the agent sent was read off the page it was on before a popup
    moved its tab, so it would land on an unrelated element. Ops that do not point
    into the page (``navigate``, ``snapshot``, unscoped ``read``, ...) run. The Bot
    and the slot's *app* each have their own pending move, so each is told once and
    telling one never lifts the other's refusal.
    """
    pending = hub.pending_app_tab_move(key) if app else hub.pending_tab_move(key)
    page_targeted = op in _PAGE_TARGETED_OPS or (op == "read" and args.get("ref") is not None)
    if not page_targeted or not pending:
        return None
    if "popup" in pending:
        return harness_ops.refusal(
            "popup_opened",
            "a popup window opened and is now the current tab; snapshot it before acting",
        )
    return harness_ops.refusal(
        "popup_closed",
        "the popup closed and ops now run on the tab that opened it; snapshot it before acting",
    )


def _with_tab_move(
    hub: LiveHub, key: str, answer: Any, *, take: bool = True, html: bool = False
) -> Any:
    """Report the unreported tab move on *answer*, success or refusal alike.

    Taking it clears it, so the agent is told exactly once. A non-answer (the
    person holds the browser, or a claim cut the op short) leaves it pending. With
    *take* false (an app's op) the app's own pending move is reported and cleared,
    and the Bot's stays pending, since its next ref would otherwise land on the page
    it left; the Bot taking its own leaves the app's in place the same way. With
    *html* (an html ``read``) a notice drops its ``title``, which is page text, and
    its ``url`` is cut by :func:`~kiro_crew.browser_harness.recording.clean_url_cut`,
    or dropped at :data:`POPUP_URL_CAP`, where the cut may end inside its user part.
    """
    if not isinstance(answer, dict) or answer.get("code") == DENIED_CODE:
        # A governance deny is shown as fixed text, so the move waits for the next answer.
        return answer
    notice = hub.take_tab_move(key) if take else hub.take_app_tab_move(key)
    if not notice:
        return answer
    out = dict(answer)
    for kind, view in notice.items():
        if html:
            view = {
                k: clean_url_cut(v) if k == "url" else v
                for k, v in view.items()
                if k != "title" and (k != "url" or len(v) < POPUP_URL_CAP)
            }
        if kind not in out:
            out[kind] = {**view, "hint": _TAB_MOVE_HINTS[kind]}
    return out
