"""Who may press a change card: a widen card's Apply is the machine owner's, and so is a
card whose plan writes a config key the machine owner alone may write.

rfc-agent-self-change, "Who may ask, and who presses": a Shared Crew teammate has the
owner's rights, so a teammate presses an ordinary card, the restart card included. A
card the catalog marks widen (its risk, or its ``widen`` flag for a capabilities card
that also runs code) loosens what an agent may do here, a security setting, so only the
machine owner applies it. That exception is the ``OWNER_RULES`` row
:data:`WIDEN_PRESS`, held here because no route path decides it: the press rides the
settings routes every card uses. Removing the row opens the press again.

A config key the settings route keeps for the machine owner
(``teammate_access.owner_only_config_key_refusal``) is asked here too, for every step
of the plan, so a joined card does not write its first setting and then stop at a
later one. It adds no rule: the route refuses that key on its own step all the same.

``handlers.change_cards._run_card_step`` asks :func:`press_refusal` once, before the
step is admitted, so a refused press leaves the card waiting for the owner.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

#: The ``OWNER_RULES`` action, and what ``useOwnerOnlyAction`` reads on the card.
WIDEN_PRESS: Final = "change_card.widen_press"

WIDEN_PRESS_REFUSAL: Final = (
    "only the owner of this Crew can apply a change that widens what an agent may do"
)


def widens(card: Mapping[str, Any]) -> bool:
    """Whether *card* loosens what an agent may do (its risk, or its widen flag)."""
    from kiro_crew.change_card_catalog import RISK_WIDEN

    return card.get("risk") == RISK_WIDEN or card.get("widen") is True


def press_refusal(request: Any, card: Mapping[str, Any], op: str) -> str | None:
    """Why *request* may not take *op* on *card*, or ``None`` when it may.

    An Apply of a widen card is held while :data:`WIDEN_PRESS` is a row (an Undo
    narrows back), and any *op* whose plan writes an owner-only config key
    (:func:`_owner_key_refusal`). The machine owner (``_is_host_owner_browser``, the
    config route's own test less an internal call) always may.
    """
    from kiro_crew.change_card_catalog import OP_APPLY
    from kiro_crew.dashboard.handlers import change_cards as routes
    from kiro_crew.shared_crew.teammate_rules import owner_only_actions

    plan = (card.get("plan") or {}).get(op)
    widen = op == OP_APPLY and widens(card) and WIDEN_PRESS in owner_only_actions()
    why = WIDEN_PRESS_REFUSAL if widen else _owner_key_refusal(plan)
    if why is None or routes._is_host_owner_browser(request):
        return None
    return why


#: The settings route a card writes one config key through (``core_config_patch``).
_CONFIG_PATCH: Final = ("PATCH", "/api/config/kirocrew")


def _owner_key_refusal(plan: Any) -> str | None:
    """Why a step of *plan* writes a config key the machine owner alone may write."""
    from kiro_crew.shared_crew.teammate_access import owner_only_config_key_refusal

    for step in plan if isinstance(plan, list) else ():
        if not isinstance(step, Mapping):
            continue
        if (str(step.get("method") or "").upper(), step.get("path")) != _CONFIG_PATCH:
            continue
        body = step.get("body")
        key = body.get("path") if isinstance(body, Mapping) else None
        if isinstance(key, str) and (why := owner_only_config_key_refusal(key)) is not None:
            return why
    return None
