"""Per-test resets of the channel host's start-time state and the auto events probe cache.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_channel_host_start():
    """Each test starts as a gateway that has not started the channel host yet.

    ``start_channel_host`` and ``start_auto_events`` record the switch they read at
    start for ``/api/status``, so one test's start would otherwise be what a later
    test's status reports. The auto events probe cache starts and ends empty too.
    """

    def clear():
        boot = sys.modules.get("kiro_crew.channel_host.boot")
        if boot is not None:
            boot.started_with_preview = False
            boot.started_previews = frozenset()
            boot.host_entries = {}
            boot.host_denied = frozenset()
            boot.host_grants = {}
            boot.host_shared = {}
            boot.host_held = {}
            boot.host_held_by = {}
            boot._apply = None
            boot._listens = None
            boot._ui_call = None
            boot._servers = None
        auto_boot = sys.modules.get("kiro_crew.channel_host.auto_boot")
        if auto_boot is not None:
            auto_boot.started_with_preview = False
        bm_boot = sys.modules.get("kiro_crew.channel_host.bot_messaging_boot")
        if bm_boot is not None:
            bm_boot.started_with_preview = False
        bm = sys.modules.get("kiro_crew.channel_host.bot_messaging")
        if bm is not None:
            # ``delivered_chats.delivers_to`` reads the running Bot Messaging's host.
            bm._RUNNING = None
        card_notice = sys.modules.get("kiro_crew.channel_host.card_notice")
        if card_notice is not None:
            # A turn one test left running must not take another test's card lines.
            card_notice._origins.clear()
            card_notice._posting.clear()
        auto_detect = sys.modules.get("kiro_crew.channel_host.auto_detect")
        if auto_detect is not None:
            # Keyed by the server entry alone: one test's injected client or clock
            # would otherwise answer another test's probe.
            auto_detect._CACHE.clear()
        bot_id = sys.modules.get("kiro_crew.channel_host.bot_id")
        if bot_id is not None:
            # A fault one test logged must not keep another test's first one quiet.
            bot_id._FAULTS.clear()

    clear()
    try:
        yield
    finally:
        clear()
