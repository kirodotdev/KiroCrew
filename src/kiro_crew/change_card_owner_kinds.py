"""The change-card kinds of owner actions, in one place the catalog reads through.

Three kinds: ``owner.action`` (the owner's yes to one app tool's owner action, raised by
the gateway only, :mod:`kiro_crew.change_card_owner_action`) and ``owner.grant`` /
``owner.revoke`` (a standing grant made or ended, proposed by an agent when the owner asks,
:mod:`kiro_crew.change_card_owner_action_grant`). The catalog's kind table, parameter
check, preview builder and state reader each ask this module once (:data:`ROWS`,
:func:`clean`, :func:`build_preview`, :func:`snapshot`), so a further owner action card
never grows those files.

Pure and import-light: the two kind modules import the catalog lazily inside functions.
"""

from __future__ import annotations

from typing import Any

from kiro_crew import change_card_owner_action as _action
from kiro_crew import change_card_owner_action_grant as _grant

KIND_OWNER_ACTION = _action.KIND_OWNER_ACTION
KIND_GRANT = _grant.KIND_GRANT
KIND_REVOKE = _grant.KIND_REVOKE

#: Every owner action card kind.
KINDS = frozenset({KIND_OWNER_ACTION, KIND_GRANT, KIND_REVOKE})
#: The kinds only the gateway raises: ``propose_change`` refuses them.
GATEWAY_ONLY = frozenset({KIND_OWNER_ACTION})


def rows() -> tuple[tuple[str, str, dict[str, Any], tuple[str, ...]], ...]:
    """``(id, summary, params_schema, editable)`` for each kind, in the catalog's order."""
    return (
        (
            KIND_GRANT,
            "Let an app do one kind of owner action without asking each time (host.attach "
            "with scope {destination: glob}, host.detach with {destination, clean}, "
            "pod_sign_in.set_mode with {modes}); days 1-90 (default 30), uses optional. "
            "Propose it only when the user asked for exactly that grant.",
            _grant.grant_schema(),
            (),
        ),
        (
            KIND_REVOKE,
            "End an app's standing grants of one owner action kind.",
            _grant.revoke_schema(),
            (),
        ),
        (
            KIND_OWNER_ACTION,
            "The owner's yes to an app tool's owner action. Raised by the gateway only.",
            _action.params_schema(),
            (),
        ),
    )


def clean(kind: str, p: dict[str, Any]) -> dict[str, Any]:
    """Normalize the parameters of owner action card *kind*. Raises ``CardCatalogError``."""
    if kind == KIND_OWNER_ACTION:
        return _action.clean_params(p)
    if kind == KIND_GRANT:
        return _grant.clean_grant(p)
    return _grant.clean_revoke(p)


def build_preview(kind: str, p: dict[str, Any], snap: dict[str, Any], out: dict[str, Any]) -> None:
    """Fill *out* (title, changes, risk, apply) for owner action card *kind*."""
    if kind == KIND_OWNER_ACTION:
        _action.build_preview(p, snap, out)
    elif kind == KIND_GRANT:
        _grant.build_grant_preview(p, snap, out)
    else:
        _grant.build_revoke_preview(p, snap, out)


def snapshot(kind: str, p: dict[str, Any]) -> dict[str, Any]:
    """The gateway's read of what owner action card *kind* replaces. Blocking."""
    if kind == KIND_OWNER_ACTION:
        # The perform route resolves the facts again itself, as the action reads them.
        return {}
    return _grant.snapshot(p)


__all__ = [
    "GATEWAY_ONLY",
    "KINDS",
    "KIND_GRANT",
    "KIND_OWNER_ACTION",
    "KIND_REVOKE",
    "build_preview",
    "clean",
    "rows",
    "snapshot",
]
