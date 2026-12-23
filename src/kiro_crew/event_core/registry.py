"""Ordered bindings per source (open for extension, closed for modification).

A source registers its bindings here; the router reads them. Adding a source or
a handler is a :meth:`BindingRegistry.register` call, never a router edit.

The registry answers every matching binding, in order (:meth:`BindingRegistry.matching`);
which of them run is the router's dispatch policy. First match
(:class:`~kiro_crew.event_core.policies.FirstMatch`, :meth:`BindingRegistry.resolve`)
is the current default policy, not a constraint of the registry.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass

from kiro_crew.event_core.envelope import Event
from kiro_crew.event_core.ports import Handler


@dataclass(frozen=True)
class Binding:
    """One receiver a source may hand an event to."""

    name: str
    matches: Callable[[Event], bool]
    handler: Handler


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

    def iter_matching(self, event: Event) -> Iterator[Binding]:
        """Each binding whose ``matches`` holds, in order, asking each predicate
        only when the previous match has been taken; runs nothing."""
        for binding in tuple(self._bindings):
            if binding.matches(event):
                yield binding

    def matching(self, event: Event) -> tuple[Binding, ...]:
        """Every binding whose ``matches`` holds, in order; runs nothing."""
        return tuple(self.iter_matching(event))

    def resolve(self, event: Event) -> Binding | None:
        """The first of :meth:`matching` (the first-match policy's pick); runs nothing.

        Asks no predicate past the first match.
        """
        return next(self.iter_matching(event), None)

    def names(self) -> tuple[str, ...]:
        return tuple(b.name for b in self._bindings)

    def __iter__(self) -> Iterator[Binding]:
        return iter(tuple(self._bindings))

    def __len__(self) -> int:
        return len(self._bindings)
