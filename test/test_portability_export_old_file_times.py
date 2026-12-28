"""A whole-install export of a home whose settings files are dated outside ZIP's range.

A home seeded from an image or archive built with ``SOURCE_DATE_EPOCH=0`` carries files
dated 1970, and a ZIP header's date starts at 1980 local time. The settings files and the
crew teams document are stamped with the nearest date ZIP holds, as the workspace and chat
members are (`portability_export._zip_date_time`), instead of failing the download.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import time
import zipfile
from pathlib import Path

import pytest
from aiohttp import ClientPayloadError
from aiohttp.test_utils import TestClient, TestServer
from test_api_portability import _AuditLog, _handler_module, _make_app

from kiro_crew import portability
from kiro_crew.portability import apply_import_zip, create_export_zip

#: The members the export writes by name: settings files and the crew teams document.
_NAMED = ("config.json", "hooks.json", "folders.json", "crew-teams/teams.json")


def _home(tmp_path: Path, monkeypatch, epoch: float) -> Path:
    mc = tmp_path / "source"
    (mc / "workspace").mkdir(parents=True)
    (mc / "crew-teams").mkdir()
    (mc / "config.json").write_text(json.dumps({"agent": {"model": "kept"}}))
    (mc / "hooks.json").write_text(json.dumps({"hooks": []}))
    (mc / "folders.json").write_text("[]")
    (mc / "crew-teams" / "teams.json").write_text(json.dumps({"version": 1, "teams": []}))
    (mc / "workspace" / "notes.md").write_text("notes")
    for rel in (*_NAMED, "workspace/notes.md"):
        os.utime(mc / rel, (epoch, epoch))
    monkeypatch.setenv("KIROCREW_HOME", str(mc))
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    return mc


def _dates(archive: bytes) -> dict[str, tuple[int, ...]]:
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        return {info.filename.split("/", 1)[1]: info.date_time for info in zf.infolist()}


@pytest.mark.asyncio
async def test_the_export_route_sends_and_imports_settings_dated_1975(tmp_path, monkeypatch):
    mc = _home(tmp_path, monkeypatch, 157_766_400)  # 1975-01-01, before 1980 in every zone
    module = _handler_module()
    audit = _AuditLog()
    monkeypatch.setattr(module, "_sel", lambda: audit)

    async with TestClient(TestServer(_make_app(module))) as client:
        response = await client.get("/api/portability/export", headers={"X-Test-User": "owner"})
        assert response.status == 200
        try:
            body = await response.read()
        except ClientPayloadError as exc:
            pytest.fail(f"the download was cut off: {exc!r}; audit: {audit.events}")

    assert [event["outcome"] for event in audit.events] == ["ok"]
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        prefix = zf.namelist()[0].split("/")[0]
        for rel in _NAMED:
            assert zf.read(f"{prefix}/{rel}") == (mc / rel).read_bytes()
            assert zf.getinfo(f"{prefix}/{rel}").date_time == (1980, 1, 1, 0, 0, 0)
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "import.zip").write_bytes(body)
    monkeypatch.setenv("KIROCREW_HOME", str(target))
    await asyncio.to_thread(apply_import_zip, tmp_path / "import.zip", mode="merge")
    assert json.loads((target / "config.json").read_text())["agent"]["model"] == "kept"
    assert (target / "crew-teams" / "teams.json").read_bytes() == (
        mc / "crew-teams" / "teams.json"
    ).read_bytes()


@pytest.mark.parametrize(
    ("zone", "epoch", "expected"),
    [
        ("UTC", 0, (1980, 1, 1, 0, 0, 0)),
        ("Pacific/Kiritimati", 0, (1980, 1, 1, 0, 0, 0)),
        ("America/St_Johns", 0, (1980, 1, 1, 0, 0, 0)),
        # The ZIP epoch itself is still 1979 in local time west of UTC, where
        # Kiritimati was in 1980 (-10:00); east of UTC it is in range and kept.
        ("UTC", 315_532_800, (1980, 1, 1, 0, 0, 0)),
        ("Pacific/Kiritimati", 315_532_800, (1980, 1, 1, 0, 0, 0)),
        ("America/St_Johns", 315_532_800, (1980, 1, 1, 0, 0, 0)),
        ("Asia/Tokyo", 315_532_800, (1980, 1, 1, 9, 0, 0)),
        ("UTC", 4_400_000_000, (2107, 12, 31, 23, 59, 58)),
    ],
)
def test_named_members_are_clamped_to_zip_range(
    tmp_path, monkeypatch, local_tz, zone, epoch, expected
):
    _home(tmp_path, monkeypatch, epoch)
    local_tz(zone)

    dates = _dates(create_export_zip()[0])

    assert {rel: dates[rel] for rel in _NAMED} == dict.fromkeys(_NAMED, expected)


class _WindowsTime:
    """``time`` as Windows' C library converts: a time before 1970 is refused, not converted."""

    def __getattr__(self, name: str):
        return getattr(time, name)

    @staticmethod
    def localtime(secs=None):
        if secs is not None and secs < 0:
            raise OSError(22, "Invalid argument")
        return time.localtime(secs)


def test_a_time_the_platform_cannot_convert_is_clamped(tmp_path, monkeypatch):
    _home(tmp_path, monkeypatch, -86_400)  # 1969-12-31
    # The portability modules' own binding, set through their facade, so no other reader
    # in the worker sees this clock.
    monkeypatch.setattr(portability, "time", _WindowsTime())

    dates = _dates(create_export_zip()[0])

    assert {rel: dates[rel] for rel in _NAMED} == dict.fromkeys(_NAMED, (1980, 1, 1, 0, 0, 0))


def test_ordinary_dated_members_are_archived_as_zip_write_archives_them(tmp_path, monkeypatch):
    mc = _home(tmp_path, monkeypatch, 1_700_000_000)
    reference = io.BytesIO()
    with zipfile.ZipFile(reference, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for rel in _NAMED:
            zf.write(mc / rel, rel)

    with (
        zipfile.ZipFile(io.BytesIO(create_export_zip()[0])) as got,
        zipfile.ZipFile(reference) as want,
    ):
        prefix = got.namelist()[0].split("/")[0]
        for rel in _NAMED:
            a, b = got.getinfo(f"{prefix}/{rel}"), want.getinfo(rel)
            fields = ("date_time", "compress_type", "external_attr", "file_size", "CRC")
            assert [getattr(a, f) for f in fields] == [getattr(b, f) for f in fields]
            assert got.read(a) == want.read(b)
