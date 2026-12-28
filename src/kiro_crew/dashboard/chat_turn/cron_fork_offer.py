"""The Fork offer on a cron tab's refused call (``_cron_fork_offer_meta``): a person who
typed a reply in a cron job's chat and hit the cron surface profile is pointed at the
fork, whose child runs as a normal dashboard chat (RFC ``rfc-cron-tab-refusal-fork-hint``).

The profile may refuse the call itself (the tool gate's ``ToolHookResult``) or a
PreToolUse hook the call needs (:class:`HookRefusalMarker`, the ``BLOCKED:`` marker
``turn_spec_hooks`` writes for a hook governance refused to run, which blocks the call).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.hooks import ToolHookResult


class HookRefusalMarker(str):
    """A PreToolUse ``BLOCKED:`` marker for a hook governance refused to run, carrying
    who refused it: the evaluator layer and the bind type of the profile, as
    ``ToolHookResult.governance_layer`` / ``governance_bind`` carry them for a call."""

    governance_layer: str
    governance_bind: str

    # Defaults, as ``copy`` and ``pickle`` rebuild a ``str`` subclass from its text alone.
    def __new__(cls, text: str, layer: str = "", bind: str = "") -> HookRefusalMarker:
        self = super().__new__(cls, text)
        self.governance_layer = layer
        self.governance_bind = bind
        return self


def _fork_lifts(turn: _ChatTurn, layer: str, bind: str) -> bool:
    """Whether a refusal by *layer* and a profile bound by *bind* is one a fork lifts.

    That is a profile refusal selected by the cron surface binding, in a cron tab, on
    a turn the person typed in the composer (not text software sent through the
    composer route, ``launch_origin="software"``). A task or app binding refuses again in
    the child, which keeps the agent, and a policy-layer refusal binds every chat.
    """
    return (
        (turn.slot.linked_session_key or "").startswith("cron:")
        and layer == "profile"
        and bind == "surface"
        and turn._from_composer
        and not turn._card_origin
        and not turn._text_injected
    )


def _offered(turn: _ChatTurn, meta: dict[str, str]) -> dict[str, str]:
    turn._cron_fork_offered = True
    return {**meta, "fork_offer": "cron"}


def _cron_fork_offer_meta(
    turn: _ChatTurn, result: ToolHookResult, meta: dict[str, str] | None
) -> dict[str, str] | None:
    """*meta* of the refused call's pill, with ``fork_offer`` set on the turn's first
    refusal that a fork would lift (:func:`_fork_lifts`)."""
    if meta is None or turn._cron_fork_offered:
        return meta
    if not _fork_lifts(turn, result.governance_layer, result.governance_bind):
        return meta
    return _offered(turn, meta)


def _cron_hook_fork_offer_meta(
    turn: _ChatTurn, pre_hook_results: Any, meta: dict[str, str] | None
) -> dict[str, str] | None:
    """:func:`_cron_fork_offer_meta` for a call PreToolUse hooks blocked: offered only
    when every ``BLOCKED:`` marker in *pre_hook_results* is a hook refusal a fork lifts,
    since any other block (a hook's own exit 2, a crash, a policy refusal) blocks the
    same call in the child too."""
    if meta is None or turn._cron_fork_offered or not isinstance(pre_hook_results, list):
        return meta
    blocks = [r for r in pre_hook_results if not isinstance(r, str) or r.startswith("BLOCKED:")]
    if not blocks or not all(
        isinstance(r, HookRefusalMarker)
        and _fork_lifts(turn, r.governance_layer, r.governance_bind)
        for r in blocks
    ):
        return meta
    return _offered(turn, meta)
