"""The two records the agent budget keeps (:mod:`kiro_crew.agent_budget`).

A claim waiting in the line (:class:`_Waiter`) and a slot a key holds (:class:`_Held`). Plain
data: this layer imports nothing from :mod:`kiro_crew.agent_budget`, which serves both names.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from kiro_crew.fabric_engine_capacity import ANYONE, ThrottleKey

if TYPE_CHECKING:
    from kiro_crew.agent_budget_price import OwnEngine


@dataclass(order=True)
class _Waiter:
    priority: int
    seq: int
    key: str = field(compare=False)
    slots: int = field(compare=False)
    parent: str | None = field(compare=False)
    future: "asyncio.Future[None]" = field(compare=False)
    queued_at: float = field(default=0.0, compare=False)
    #: The conductor whose work this is (``turn_class``): within a class, the share
    #: holding the fewest slots goes first.
    share: str | None = field(default=None, compare=False)
    #: What a lean claim weighs (``acquire``'s *lean*), 0 for one that is not; whether it
    #: takes that weight is decided when it is granted.
    lean: float = field(default=0.0, compare=False)
    #: Whether the claim's session runs on an engine of its own (``acquire``'s *own_engine*).
    own_engine: "OwnEngine" = field(default=False, compare=False)
    #: Whose rate limit its turn will run under, as far as the claim knows.
    throttle: ThrottleKey = field(default=ANYONE, compare=False)


@dataclass
class _Held:
    slots: int
    claims: int = 1
    #: What each of its slots weighs: 1, a lean claim's weight, :data:`EVERY_SERVER_WEIGHT`
    #: or :data:`OWN_ENGINE_WEIGHT`.
    weight: float = 1.0
    #: The parent whose slot this key borrows, if any: ``slots == 0``, or one slot
    #: weighing the rest of a price main sets past that seat (:meth:`AgentBudget._lend`).
    lender: str | None = None
    #: A person's turn admitted past a full budget (:data:`PERSON_OVERDRAFT`).
    overdraft: bool = False
    #: An agent turn (a child's or background work's): what the learned cap may count.
    agent: bool = False
    #: Asleep before its own retry (:meth:`AgentBudget.off_cap`).
    retrying: bool = False
    #: In a tool call past :data:`PARK_SECS` (:meth:`AgentBudget.note_in_tool`).
    parked: bool = False
    #: Its last report took it out of a park: a hold may take it (:meth:`AgentBudget.takes_return`).
    returned: bool = False
    held_kind: bool = False  # takes_return took its return: a kind the return gate holds
    #: The price asked at grant that gave it an engine's weight, asked again until it
    #: says shared (:meth:`AgentBudget._reprice`).
    price: "OwnEngine" = False
    #: Whose rate limit its turn runs under (:meth:`AgentBudget.bind_throttle`).
    throttle: ThrottleKey = ANYONE

    @property
    def counts(self) -> bool:
        """Whether the learned cap counts this turn now: an agent turn with a model
        call possibly in flight."""
        return self.agent and not self.retrying and not self.parked
