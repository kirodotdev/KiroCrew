"""The Fork offer on a cron tab's refused call (``_cron_fork_offer_meta``): a person who
typed a reply in a cron job's chat and hit the cron surface profile is pointed at the
fork, whose child runs as a normal dashboard chat (RFC ``rfc-cron-tab-refusal-fork-hint``)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_turn.turn_locals import _ChatTurn
    from kiro_crew.hooks import ToolHookResult


def _cron_fork_offer_meta(
    turn: _ChatTurn, result: ToolHookResult, meta: dict[str, str] | None
) -> dict[str, str] | None:
    """*meta* of the refused call's pill, with ``fork_offer`` set on the turn's first
    refusal that a fork would lift.

    That is a profile refusal selected by the cron surface binding, in a cron tab, on
    a turn the person typed in the composer (not text software sent through the
    composer route, ``launch_origin="software"``). A task or app binding refuses again in
    the child, which keeps the agent, and a policy-layer refusal binds every chat.
    """
    if meta is None or turn._cron_fork_offered:
        return meta
    fork_lifts_it = (
        (turn.slot.linked_session_key or "").startswith("cron:")
        and result.governance_layer == "profile"
        and result.governance_bind == "surface"
        and turn._from_composer
        and not turn._card_origin
        and not turn._text_injected
    )
    if not fork_lifts_it:
        return meta
    turn._cron_fork_offered = True
    return {**meta, "fork_offer": "cron"}
