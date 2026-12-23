"""Settings acknowledges a new-chat default only after syncing its file and name."""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_dashboard_files_coverage import (  # noqa: F401 -- fixtures requested by name
    cfg_file,
    config_client_app,
    mock_sel,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("default_mode", [True, False])
async def test_only_a_default_mode_save_syncs_the_file_then_its_resolved_directory(
    config_client_app, cfg_file, mock_sel, monkeypatch, tmp_path, default_mode  # noqa: F811
):
    from kiro_crew.config import loader
    from kiro_crew.dashboard import yolo_migration
    from kiro_crew.dashboard.handlers import files as files_facade

    # The handler imports the config helpers from the loader facade at call time
    # and reads fsync_dir from the file API facade: each is patched where it is read.
    # `cfg_file` already points `loader.config_path` at the temp file; patching it
    # again here would outlive the fixture's own patch on teardown.
    monkeypatch.setattr(yolo_migration, "cancel", lambda: True)
    write = MagicMock(wraps=loader.update_config_locked)
    monkeypatch.setattr(loader, "update_config_locked", write)
    # A resolved config can live outside its nominal directory (a symlink).
    target = tmp_path / "resolved" / "config.json"
    resolve = MagicMock(return_value=target)
    monkeypatch.setattr(loader, "_lock_target", resolve)
    body = {"default_approval_mode": "off"} if default_mode else {"session_grid": True}

    def _sync(directory):
        assert directory == target.parent
        assert json.loads(cfg_file.read_text(encoding="utf-8"))["dashboard"] == body
        assert write.call_args.kwargs["fsync"] is True

    sync = MagicMock(side_effect=_sync)
    monkeypatch.setattr(files_facade, "fsync_dir", sync)
    async with TestClient(TestServer(config_client_app)) as client:
        response = await client.put("/api/dashboard/config", json=body)
        assert response.status == 200
        assert await response.json() == {"ok": True}
    assert write.call_count == 1
    assert write.call_args.kwargs["fsync"] is default_mode
    if default_mode:
        # The directory synced is the resolved config's, not the nominal one's.
        resolve.assert_any_call(cfg_file)
        sync.assert_called_once_with(target.parent)
    else:
        sync.assert_not_called()
    mock_sel.log_tool_invocation.assert_called_once_with(
        session_key="dashboard", tool_name="dashboard_config_write", outcome="success"
    )


@pytest.mark.asyncio
async def test_a_directory_sync_failure_is_audited_and_changes_no_open_chat(
    config_client_app, cfg_file, mock_sel, monkeypatch, caplog  # noqa: F811
):
    from kiro_crew.dashboard import mode_scope, yolo_migration
    from kiro_crew.dashboard.handlers import files as files_facade

    monkeypatch.setattr(yolo_migration, "cancel", lambda: True)
    sync = MagicMock(side_effect=OSError("sync refused"))
    monkeypatch.setattr(files_facade, "fsync_dir", sync)
    apply = AsyncMock()
    monkeypatch.setattr(mode_scope, "apply_all_chats", apply)
    slot = {"mode": "trust"}
    config_client_app["state"]._slots = {"open": slot}

    with caplog.at_level(logging.WARNING):
        async with TestClient(TestServer(config_client_app)) as client:
            response = await client.put(
                "/api/dashboard/config", json={"default_approval_mode": "off"}
            )
            assert response.status == 500
            assert await response.json() == {
                "error": "failed to save dashboard config",
                "code": "dashboard_config_write_failed",
            }
    sync.assert_called_once_with(cfg_file.resolve().parent)
    assert (
        json.loads(cfg_file.read_text(encoding="utf-8"))["dashboard"]["default_approval_mode"]
        == "off"
    )
    assert config_client_app["state"]._slots == {"open": {"mode": "trust"}}
    apply.assert_not_awaited()
    mock_sel.log_tool_invocation.assert_called_once_with(
        session_key="dashboard", tool_name="dashboard_config_write", outcome="failure"
    )
    assert any(
        record.levelno == logging.WARNING and "Could not sync" in record.getMessage()
        for record in caplog.records
    )
