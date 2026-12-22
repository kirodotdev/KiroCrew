"""Ordered bindings per source (open for extension, closed for modification).

A source registers its bindings here; the router reads them. Adding a source or
a handler is a :meth:`BindingRegistry.register` call, never a router edit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from kiro_crew.event_core.envelope import Event
from kiro_crew.event_core.ports import Handler


@dataclass(frozen=True)
class Binding:
    """One receiver a source may hand an event to.

    ``authorize`` returns a refusal reason, or ``""`` / ``None`` to admit.
    """

    name: str
    matches: Callable[[Event], bool]
    handler: Handler
    authorize: Callable[[Event], str | None] | None = None


class BindingRegistry:
    """The bindings of one source, in the order they are tried."""

    def __init__(self, source: str) -> None:
        self.source = source
        self._bindings: list[Binding] = []

    def register(self, binding: Binding, *, before: str = "") -> Binding:
        """Add *binding*, last or ahead of the binding named *before*."""
        if any(b.name == binding.name for b in self._bindings):
            raise ValueError(f"{self.source}: binding {binding.name!r} already registered")
        if before:
            for index, existing in enumerate(self._bindings):
                if existing.name == before:
                    self._bindings.insert(index, binding)
                    return binding
            raise ValueError(f"{self.source}: no binding {before!r} to insert before")
        self._bindings.append(binding)
        return binding

    def resolve(self, event: Event) -> Binding | None:
        """The first binding whose ``matches`` holds; runs nothing."""
        for binding in self._bindings:
            if binding.matches(event):
                return binding
        return None

    def names(self) -> tuple[str, ...]:
        return tuple(b.name for b in self._bindings)

    def __iter__(self) -> Iterator[Binding]:
        return iter(tuple(self._bindings))

    def __len__(self) -> int:
        return len(self._bindings)
