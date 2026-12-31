"""Per-test resets of the process-global state an app turn leaves: pool bounds, bindings, pins.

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
def _fresh_app_agent_bindings():
    """Start and end each test with no session bound to an app's spec and no skill pin.

    An app turn binds its session key to the app's registered spec
    (``agent_launch._KAS_BINDINGS``), a scheduled run binds its key to the app whose
    agent it runs (``agent_launch._SCHEDULED_APPS``), and an app turn pins its skill
    scope to that file (``skill_scope_pin._PINNED``), all process-global, so a key one
    test turned on would keep another test's projection, app or skill scope on that file.
    """

    def clear():
        launch = sys.modules.get("kiro_crew.apps.agent_launch")
        if launch is not None:
            with launch._KAS_BINDING_LOCK:
                launch._KAS_BINDINGS.clear()
                launch._SCHEDULED_APPS.clear()
        pins = sys.modules.get("kiro_crew.skill_scope_pin")
        if pins is not None:
            with pins._PINNED_LOCK:
                pins._PINNED.clear()

    clear()
    try:
        yield
    finally:
        clear()
