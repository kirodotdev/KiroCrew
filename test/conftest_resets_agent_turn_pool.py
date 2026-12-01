"""Per-test resets of process-global ``agent_turn_pool`` and ``chat_launch_sdk`` state.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_agent_turn_pool_bounds():
    """Start and end each test with no app's pooled-turn bound.

    ``agent_turn_pool._BOUNDS`` keeps one bound per app name for the process lifetime,
    its width and its places in flight, so a pool one test made under an app name would
    leave a later test on the same worker that width, or a place still held. Read from
    ``sys.modules`` so a test that never imports the pool pays nothing.
    """

    def clear():
        module = sys.modules.get("kiro_crew.apps.agent_turn_pool")
        if module is not None:
            module._BOUNDS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _fresh_chat_launch_seeds():
    """Start and end each test with no chat resume seed in flight.

    ``chat_launch_sdk._SEEDING`` holds one loop future per chat whose seed is being saved,
    so an entry a test left (a cancelled prepare on a stopped loop) would make a later
    prepare of the same key wait on a future no loop will settle.
    """

    def clear():
        module = sys.modules.get("kiro_crew.apps.chat_launch_sdk")
        if module is not None:
            module._SEEDING.clear()

    clear()
    try:
        yield
    finally:
        clear()
