"""``dashboard.file_preview_max_kb``: how much of a file the side panel opens.

``GET /api/file-read`` cuts the body at the cap and marks it ``X-Truncated``;
``POST /api/file-write`` refuses a longer body, so a file the panel opens whole
is one it can also save. The default is the panel's old fixed 512,000
characters, and the setting only raises it, up to a bounded ceiling.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import (
    FILE_PREVIEW_MAX_KB_MAX,
    FILE_PREVIEW_MAX_KB_MIN,
    DashboardConfig,
)
from kiro_crew.dashboard import file_preview_limits
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG
from kiro_crew.validation import FILE_WRITE_SCHEMA

pytestmark = pytest.mark.usefixtures("in_process_path_resolution")


@pytest.fixture()
def cfg_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{}", encoding="utf-8")
    with patch("kiro_crew.config.loader.config_path", return_value=p):
        yield p


@pytest.fixture()
def mock_sel():
    with patch("kiro_crew.dashboard.handlers.files._sel") as m:
        m.return_value = MagicMock()
        yield m.return_value


def _set_limit(cfg_file: Path, value: object) -> None:
    cfg_file.write_text(json.dumps({"dashboard": {"file_preview_max_kb": value}}), encoding="utf-8")


def _app() -> web.Application:
    # The dashboard's own body ceiling (server.py), which a raised save fits under.
    app = web.Application(client_max_size=60 * 1024 * 1024)
    app.router.add_get("/api/file-read", files_mod.api_file_read)
    app.router.add_post("/api/file-write", files_mod.api_file_write)
    return as_owner(app)


# ---------- config ----------


def test_the_default_is_the_old_fixed_cap() -> None:
    assert DashboardConfig().file_preview_max_kb == FILE_PREVIEW_MAX_KB_MIN == 500
    assert file_preview_limits.DEFAULT_FILE_PREVIEW_MAX_CHARS == 512_000
    assert files_mod._FILE_READ_CAP == file_preview_limits.DEFAULT_FILE_PREVIEW_MAX_CHARS


@pytest.mark.parametrize(
    ("stored", "loaded"),
    [
        (2048, 2048),
        ("1024", 1024),
        (0, FILE_PREVIEW_MAX_KB_MIN),
        (100, FILE_PREVIEW_MAX_KB_MIN),
        (10**9, FILE_PREVIEW_MAX_KB_MAX),
        ("lots", 500),
        (True, 500),
    ],
)
def test_the_loader_bounds_a_hand_edited_value(cfg_file, stored, loaded) -> None:
    _set_limit(cfg_file, stored)
    assert KiroCrewConfig.load().dashboard.file_preview_max_kb == loaded
    assert file_preview_limits.file_preview_max_chars() == loaded * 1024


def test_the_write_gate_takes_the_loader_bounds() -> None:
    assert _EDITABLE_CONFIG["dashboard.file_preview_max_kb"] == {
        "type": "int",
        "min": FILE_PREVIEW_MAX_KB_MIN,
        "max": FILE_PREVIEW_MAX_KB_MAX,
    }


def test_the_write_schema_admits_exactly_the_ceiling() -> None:
    (content,) = [f for f in FILE_WRITE_SCHEMA.fields if f.name == "content"]
    assert content.max_len == FILE_PREVIEW_MAX_KB_MAX * 1024


def test_the_settings_registry_row_names_the_key() -> None:
    """An agent's find_setting resolves the row to its config path, so it can
    offer a change card for it (the extractor reads only a literal configKey)."""
    registry = Path(__file__).resolve().parents[1] / (
        "src/kiro_crew/docs/settings-registry.generated.json"
    )
    rows = json.loads(registry.read_text(encoding="utf-8"))
    rows = rows if isinstance(rows, list) else rows.get("settings", rows.get("entries", []))
    (row,) = [r for r in rows if r.get("id") == "chat.file-preview-size"]
    assert row.get("configKey") == "dashboard.file_preview_max_kb"


def test_an_unreadable_config_keeps_the_default(monkeypatch) -> None:
    def boom():
        raise OSError("unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(boom))
    assert file_preview_limits.file_preview_max_chars() == 512_000


# ---------- routes ----------

_BIG = 600_000  # over the default cap, under a 1,024 KB one


@pytest.mark.asyncio
async def test_by_default_a_large_file_is_cut_and_cannot_be_saved(
    cfg_file, tmp_path, mock_sel
) -> None:
    f = tmp_path / "deck.html"
    f.write_text("a" * _BIG, encoding="utf-8")
    async with TestClient(TestServer(_app())) as client:
        read = await client.get("/api/file-read", params={"path": str(f)})
        assert read.status == 200
        assert read.headers.get("X-Truncated") == "true"
        assert len(await read.text()) == 512_000
        write = await client.post("/api/file-write", json={"path": str(f), "content": "b" * _BIG})
        assert write.status == 400
    assert f.read_text(encoding="utf-8") == "a" * _BIG


@pytest.mark.asyncio
async def test_a_raised_limit_opens_and_saves_the_whole_file(cfg_file, tmp_path, mock_sel) -> None:
    _set_limit(cfg_file, 1024)
    f = tmp_path / "deck.html"
    f.write_text("a" * _BIG, encoding="utf-8")
    async with TestClient(TestServer(_app())) as client:
        read = await client.get("/api/file-read", params={"path": str(f)})
        assert read.status == 200
        assert "X-Truncated" not in read.headers
        assert len(await read.text()) == _BIG
        write = await client.post("/api/file-write", json={"path": str(f), "content": "b" * _BIG})
        assert write.status == 200
    assert f.read_text(encoding="utf-8") == "b" * _BIG


@pytest.mark.asyncio
async def test_a_raised_limit_still_cuts_past_itself(cfg_file, tmp_path, mock_sel) -> None:
    _set_limit(cfg_file, 1024)
    f = tmp_path / "deck.html"
    f.write_text("a" * (1024 * 1024 + 10), encoding="utf-8")
    async with TestClient(TestServer(_app())) as client:
        read = await client.get("/api/file-read", params={"path": str(f)})
        assert read.headers.get("X-Truncated") == "true"
        assert len(await read.text()) == 1024 * 1024
        write = await client.post(
            "/api/file-write", json={"path": str(f), "content": "b" * (1024 * 1024 + 1)}
        )
        assert write.status == 400
