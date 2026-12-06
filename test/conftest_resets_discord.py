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
def _forget_discord_option_selects():
    """Start and end each test with no live Discord [OPTIONS:] select.

    ``renderer_components._OPTION_SELECTS`` keeps each posted select by nonce until
    its session's next turn, so a select one test posted could answer another
    test's component click.
    """

    def clear():
        module = sys.modules.get("kiro_crew.discord.renderer_components")
        if module is not None:
            with module._OPTION_SELECTS_LOCK:
                module._OPTION_SELECTS.clear()

    clear()
    try:
        yield
    finally:
        clear()
