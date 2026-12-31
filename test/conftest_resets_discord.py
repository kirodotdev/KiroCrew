"""Per-test resets of process-global ``kiro_crew.discord`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_discord_intent_answers():
    """Start and end each test with no cached Discord Message Content answer.

    ``intent_probe.cached_intent_grants`` keeps the last answer per token digest
    for 10 seconds, and tests reuse the same fake token, so an answer one test's
    stub gave could be served to the next test's settings read.
    """

    def clear():
        module = sys.modules.get("kiro_crew.discord.intent_probe")
        if module is not None:
            module._cache.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_discord_component_registries():
    """Start and end each test with empty Discord button, select and Stop registries.

    ``renderer_components`` keeps what a posted message's components may still
    answer: ``_FULL_CHOICES`` (a cut button's full text), ``_OPTION_SELECTS`` (a
    select prompt's choices) and ``_STOP_TURNS`` (the task holding a turn). Any
    test that posts ``[OPTIONS:]`` or streams a reply fills them, and a later test
    on the worker that counts or lists one (``(entry,) =
    rc._OPTION_SELECTS.values()``) reads the earlier test's entries. Cleared in
    place, so every name bound to a map sees it empty.
    """

    def clear():
        module = sys.modules.get("kiro_crew.discord.renderer_components")
        if module is not None:
            module._FULL_CHOICES.clear()
            module._OPTION_SELECTS.clear()
            module._STOP_TURNS.clear()

    clear()
    try:
        yield
    finally:
        clear()
