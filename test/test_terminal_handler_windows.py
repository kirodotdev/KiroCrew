"""The terminal create route on a real Windows host, with ``IS_WINDOWS`` left unpatched.

``test_terminal_handler.py`` and its topic parts are on
``test/windows-collect-ignore.txt`` because the PTY web terminal they drive is
POSIX-shaped, so a Windows-only class in them is never collected anywhere. This
file is on no ignore list: Windows collects it, and on POSIX every case skips.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from terminal_handler_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _clear_enabled_cache,
    _make_request,
)

from kiro_crew import platform_compat
from kiro_crew.dashboard.handlers import terminal


@pytest.mark.skipif(
    not platform_compat.IS_WINDOWS,
    reason="Real-host Windows-only assertion; the monkeypatched suite in "
    "test_terminal_handler.py covers the same code path on Linux CI.",
)
class TestApiTerminalCreateWindowsUnmocked:
    """Windows-only unmocked coverage: create succeeds (ConPTY-backed)."""

    @pytest.mark.asyncio
    async def test_real_windows_returns_session_id(self):
        req = _make_request()
        with (
            patch.object(terminal, "_get_config", return_value={"enabled": True}),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_create(req)
        assert resp.status == 200
        body = json.loads(resp.body)
        assert "session_id" in body
