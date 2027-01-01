"""Per-test reset of the chat-window registry (``browser_harness.windows``) and the media gates.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_browser_windows(_floor_monkeypatch):
    """Start each test with no chat window open, no window lock and no media gate.

    ``windows._OPEN`` counts open windows against ``browser.windows.max_open`` and
    ``windows._LOCKS`` holds one lock per window, both process-wide; a window a test
    left open would fill the next test's cap and make its op wait the whole bounded
    wait. ``browser_media._MEDIA_GATES`` holds one gate per window, and
    ``browser_windows._IDLE_S`` the config-read idle timeout per window. Rebound only
    when the module is already imported.
    """
    windows = sys.modules.get("kiro_crew.browser_harness.windows")
    if windows is not None:
        _floor_monkeypatch.setattr(windows, "_OPEN", {})
        _floor_monkeypatch.setattr(windows, "_LOCKS", {})
        _floor_monkeypatch.setattr(windows, "_WAITERS", [])
    media = sys.modules.get("kiro_crew.dashboard.handlers.browser_media")
    if media is not None:
        _floor_monkeypatch.setattr(media, "_MEDIA_GATES", {})
    handlers = sys.modules.get("kiro_crew.dashboard.handlers.browser_windows")
    if handlers is not None:
        # The idle timeout each window's ``enter`` read from config, popped by ``leave``.
        handlers._IDLE_S.clear()
        # When the memory was last looked at, on the process's own clock.
        handlers._RELIEVED_AT.clear()
    yield
