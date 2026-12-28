"""Gateway boot leaves a cron store at the pre-directory location where it is.

``_init_cron`` runs before the dashboard socket binds, so it does no filesystem
migration. The first writer moves the store through ``writable_store_path`` and
readers resolve it through ``store_path``.
"""

from __future__ import annotations

import pytest
from slack_gateway_cron_exec_coverage_helpers import _cron_cb, _make_orchestrator

from kiro_crew.cron_service import store_location


@pytest.mark.asyncio
async def test_init_cron_does_not_move_the_store(monkeypatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(store_location, "migrate_legacy_store", calls.append)

    async with _cron_cb(_make_orchestrator()):
        pass

    assert calls == []
