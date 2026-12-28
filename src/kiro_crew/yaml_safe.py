"""The alias-refusing ``yaml.SafeLoader`` that readers of untrusted YAML build on.

``yaml.safe_load`` constructs no arbitrary objects, but it still expands every
``*alias`` into a shared reference, so a file of a few hundred bytes can compose
a graph exponentially larger than itself (the "billion laughs" shape), and any
consumer that walks or serializes the result pays for the expansion.
:class:`NoAliasSafeLoader` refuses the alias instead. Every loader in this
package that refuses aliases subclasses it, so the refusal has one
implementation to audit and harden. It also refuses a collection nested deeper
than :data:`kiro_crew.user_json.MAX_DOCUMENT_NESTING`, so the recursive composer
never nears the interpreter's recursion limit. A reader that must keep aliases
but not that depth (a task plan) loads with :class:`NestingCappedSafeLoader`,
the base that holds the nesting cap alone.

A leaf on purpose: it imports nothing from ``kiro_crew`` except the leaf
:mod:`kiro_crew.user_json`, so any module can build on it without an import
cycle.
"""

from __future__ import annotations

from typing import Any

import yaml  # type: ignore[import-untyped]

from kiro_crew.user_json import MAX_DOCUMENT_NESTING


class NestingCappedSafeLoader(yaml.SafeLoader):
    """``SafeLoader`` that refuses a collection nested past ``MAX_DOCUMENT_NESTING``.

    PyYAML's composer recurses once per nested collection, flow or block, so a
    collection nested deeper than ``MAX_DOCUMENT_NESTING`` is refused as it
    starts, as a ``yaml.composer.ComposerError`` (a ``yaml.YAMLError``). The
    parse stays far from the recursion limit, where any finalizer the garbage
    collector runs would fail for lack of stack. Aliases load as
    ``SafeLoader`` loads them; :class:`NoAliasSafeLoader` also refuses those.
    """

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._collection_depth = 0

    def compose_node(self, parent: Any, index: Any) -> Any:
        if not self.check_event(yaml.events.SequenceStartEvent, yaml.events.MappingStartEvent):
            return super().compose_node(parent, index)
        if self._collection_depth >= MAX_DOCUMENT_NESTING:
            raise yaml.composer.ComposerError(
                None,
                None,
                f"found a collection nested too deeply (over {MAX_DOCUMENT_NESTING} levels)",
                self.peek_event().start_mark,
            )
        self._collection_depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._collection_depth -= 1


class NoAliasSafeLoader(NestingCappedSafeLoader):
    """``SafeLoader`` that refuses a YAML alias at compose time.

    An alias (``*name``) is refused when the composer reaches it, before any
    node is shared, so the loaded value is a tree whose size is bounded by the
    file's. An anchor (``&name``) that nothing references has nothing to
    amplify and loads as its plain value.

    The refusal is a ``yaml.composer.ComposerError`` (a ``yaml.YAMLError``)
    marked at the alias. A subclass words it for its own readers by overriding
    :meth:`alias_problem`. Nesting is capped as :class:`NestingCappedSafeLoader`
    caps it.
    """

    def alias_problem(self, anchor: str) -> str:
        """The problem text the refusal of an alias to *anchor* carries."""
        return "found alias, which is not allowed"

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            event = self.get_event()
            raise yaml.composer.ComposerError(
                None, None, self.alias_problem(event.anchor), event.start_mark
            )
        return super().compose_node(parent, index)
