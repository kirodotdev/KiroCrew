"""Per-test resets of ``kiro_crew.slack.thread_replies``' per-thread state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys
from collections import OrderedDict

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_thread_reply_watermarks(_floor_monkeypatch):
    """Give every test no remembered Slack thread turn or steered message.

    ``thread_replies`` keeps, per (session, thread), the message the last landed
    turn answered and the messages steered into a turn, for the life of the
    gateway. A test that lands a turn or a steer in a thread would otherwise move
    the watermark, or hide a reply, for a later test of the worker that reuses the
    same thread ts. Read through ``sys.modules``: a test that never loads the
    module has nothing to leave; ``raising=False`` keeps a tree without the steer
    maps (prove.py's reverted run) working.
    """
    mod = sys.modules.get("kiro_crew.slack.thread_replies")
    if mod is not None:
        _floor_monkeypatch.setattr(mod, "_last_turn", OrderedDict())
        _floor_monkeypatch.setattr(mod, "_steered", {}, raising=False)
        _floor_monkeypatch.setattr(mod, "_read_steers", OrderedDict(), raising=False)
