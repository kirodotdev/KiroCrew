"""A Disconnect clears the bell notes that asked for an approval of its tools.

Beside ``test_connections_disconnect.py``, whose request helpers it uses.
"""

from __future__ import annotations

import pytest
from test_connections_disconnect import _SLUG, _disconnect, _entry, _provider_url, _wire


@pytest.mark.asyncio
async def test_disconnect_settles_the_bell_notes_that_asked_for_an_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.apps import permissions_waiting_note

    settled: list[object] = []

    async def _settle(state: object) -> None:
        settled.append(state)

    monkeypatch.setattr(permissions_waiting_note, "settle", _settle)
    _wire(
        monkeypatch,
        removed=["token"],
        surviving=[],
        inventory=[_entry(_SLUG, _provider_url(_SLUG))],
        purged=[],
    )
    await _disconnect()
    assert len(settled) == 1
