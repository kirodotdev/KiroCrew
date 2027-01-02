"""A built answer, kept and sent again while nothing its build read has changed.

The lists a person reads on every chat switch (skills, agents, Bots, chat folders) almost
always answer what they answered a moment ago. :class:`PreparedView` keeps the last answer of
each key, and the next request asks only whether that answer still stands.

**One round per request.** A round begins after every request it answers has arrived
(``handlers.crew_board_flight``, which also keeps it to one round at a time per key). It asks
each fact the kept answer's build noted (:mod:`kiro_crew.dashboard.read_facts`). All the
same: the kept answer goes out. Anything moved: the answer is dropped and one build makes
the next. So a request sees every write to a noted input that ended before it arrived, whoever
made it: this process, another process, an editor. A busy gateway makes no exception: the kept
answer goes out only once its check has ended.

**What is kept.** A 200 whose facts can be proven (``ReadFacts.provable``), up to *max_bytes*
and :data:`MAX_KEYS` over all keys; the least recently used goes first, and an answer larger
than the limit is built for each request. Keys that hold one and the same answer weigh it
once and share its gzip form. A build that fails keeps nothing and raises to its callers.

**The key** names everything the answer depends on that is no fact: the viewer's scope, the
query, the language. Access checks run BEFORE :meth:`PreparedView.get`, so a kept answer is
never the reason a caller gets one.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Executor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, NamedTuple, TypeVar
from weakref import WeakSet

from kiro_crew.dashboard.conditional_get import JsonForms
from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.executors import discovery_executor
from kiro_crew.history_cache import retained_bytes

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.crew_board_flight import Answer  # noqa: F401

#: Answers one view keeps, however small they are.
MAX_KEYS = 256

_A = TypeVar("_A", bound="Answer")


async def _discovery_pool() -> Executor:
    return discovery_executor()


class JsonBody(NamedTuple):
    """A 200 as the bytes that go out."""

    body: bytes
    status: int = 200


class Prepared(Generic[_A]):
    """One built answer and what its build read."""

    __slots__ = ("answer", "facts", "forms", "owner", "size")

    def __init__(self, answer: _A, facts: ReadFacts, owner: object) -> None:
        self.answer = answer
        self.facts = facts
        #: The ETag and the gzip form of the body, made once.
        self.forms = JsonForms()
        #: Held, so the ``id`` in the key cannot come to name another object.
        self.owner = owner
        #: What the answer holds, and room for the gzip form of its body, which is made when it
        #: is first sent and is never longer. An object in it, such as the config, is the
        #: process's own.
        self.size = retained_bytes(answer) + len(getattr(answer, "body", b""))
        facts.weight(set())  # counted now, on the thread that makes this

    @property
    def status(self) -> int:
        return self.answer.status


class PreparedView(Generic[_A]):
    """The kept answers of one view. See the module docstring for the rules."""

    def __init__(
        self,
        name: str,
        *,
        max_bytes: int,
        pool: Callable[[], Awaitable[Executor]] = _discovery_pool,
    ) -> None:
        self._name = f"prepared.{name}"
        self._max_bytes = max_bytes
        self._pool = pool
        self._kept: OrderedDict[str, Prepared[_A]] = OrderedDict()
        _VIEWS.add(self)

    async def get(
        self,
        owner: object,
        key: str,
        build: Callable[[ReadFacts], Awaitable[_A]],
    ) -> Prepared[_A]:
        """The answer for *key*, as a build that began after this call would make it.

        *owner* is the object the answer is read through (the dashboard state, a skills
        loader); two owners never share. *build* notes what it reads in the facts it is
        given and seals them.
        """
        # Here, not at the top: the handlers package imports the handlers that use this module.
        from kiro_crew.dashboard.handlers.crew_board_flight import shared_board

        slot = repr((id(owner), str(Path.home()), key))
        return await shared_board(self._name, slot, lambda: self._round(slot, owner, build))

    async def _round(
        self, slot: str, owner: object, build: Callable[[ReadFacts], Awaitable[_A]]
    ) -> Prepared[_A]:
        kept = self._kept.get(slot)
        if kept is not None:
            if await self._stands(kept):
                if self._kept.get(slot) is kept:
                    self._kept.move_to_end(slot)
                return kept
            if self._kept.get(slot) is kept:
                del self._kept[slot]
        facts = ReadFacts()
        answer = await build(facts)
        # On a worker thread: a long list takes milliseconds to weigh.
        made = await asyncio.get_running_loop().run_in_executor(
            await self._pool(), Prepared, answer, facts, owner
        )
        if made.status == 200 and facts.provable:
            self._keep(slot, made)
        return made

    async def _stands(self, kept: Prepared[_A]) -> bool:
        """Whether a build that began now would make *kept*'s answer again."""
        if not kept.facts.hold_live():
            return False
        if not await kept.facts.hold_awaited():
            return False
        if kept.facts.count():
            pool = await self._pool()
            if not await asyncio.get_running_loop().run_in_executor(pool, kept.facts.hold):
                return False
        # A write made in this process while the files were asked about.
        return kept.facts.hold_live()

    def _keep(self, slot: str, made: Prepared[_A]) -> None:
        if self._weight({slot: made}) > self._max_bytes:
            return
        for one in self._kept.values():
            if one.answer is made.answer:  # held once under many keys, and so are its forms
                made.forms = one.forms
                break
        self._kept[slot] = made
        self._kept.move_to_end(slot)
        while len(self._kept) > MAX_KEYS or self._weight(self._kept) > self._max_bytes:
            self._kept.popitem(last=False)

    def _weight(self, kept: Mapping[str, Prepared[_A]]) -> int:
        """The bytes *kept* hold together, a shared answer or shared facts once."""
        answers = {id(one.answer): one.size for one in kept.values()}
        counted: set[int] = set()
        notes = sum(one.facts.weight(counted) for one in kept.values())
        return sum(map(len, kept)) + sum(answers.values()) + notes


#: Every view made, so a test starts with none of another test's answers.
_VIEWS: WeakSet[PreparedView[Any]] = WeakSet()
