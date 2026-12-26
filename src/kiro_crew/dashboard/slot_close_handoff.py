# SPDX-License-Identifier: Apache-2.0
"""What a chat's close leaves to run once a turn it cancelled has ended."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot


def _hand_off_cards_when_the_turn_ends(
    state: DashboardState, closed: "_ChatSlot", task: asyncio.Task
) -> None:
    """Hand *closed*'s merge cards to an open twin again once its turn *task* ends.

    The close waits for the cancelled turn only so long, and a turn that outlives
    the wait can put a card it took back on the popped slot when it ends
    (``_restore_consumed_merge_contexts``). Nothing visits a popped slot again, so
    that card would wait for a hydration an open twin never gets. Nothing is done
    when the turn already ended, or when a failed archive save put the slot back
    in the table, where its own next turn takes the card.
    """
    if task.done():
        return
    from kiro_crew.dashboard.chat_runner import hand_merge_cards_to_open_twin

    def after_the_turn(_finished: asyncio.Task) -> None:
        if state._slots.get(closed.key) is closed:
            return
        follow_up = asyncio.create_task(hand_merge_cards_to_open_twin(state, closed))
        state._background_tasks.add(follow_up)
        follow_up.add_done_callback(state._background_tasks.discard)

    task.add_done_callback(after_the_turn)
