"""``GET /api/apps`` leaves a ``desktop`` block out for a caller too old to serve it."""

from __future__ import annotations

import importlib.util
import json
import re
from collections.abc import Mapping
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_app_routes import _make_app, _make_app_source, _setup_env

import kiro_crew.apps.manager as manager_mod
from kiro_crew.apps import desktop_manifest as dm
from kiro_crew.apps.manifest import AppManifest

_ROOT = Path(__file__).resolve().parents[1]
FIELD = dm.LEFT_OUT_FIELD


def _block(count: int) -> dict:
    return {
        "windows": [
            {"id": f"w{i}", "entry": "w.mjs", "kind": "panel" if i else "overlay"}
            for i in range(count)
        ]
    }


@pytest.fixture
def source(tmp_path, monkeypatch):
    """An installable app whose manifest declares *count* desktop windows."""
    _setup_env(tmp_path, monkeypatch)

    def make(count: int) -> Path:
        src = _make_app_source(tmp_path)
        path = src / "app.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["desktop"] = _block(count)
        (src / "ui").mkdir(exist_ok=True)
        (src / "ui" / "w.mjs").write_text("export default () => null\n", encoding="utf-8")
        path.write_text(json.dumps(manifest), encoding="utf-8")
        return src

    return make


async def _row(client: TestClient, level: str | None) -> tuple[dict, Mapping[str, str]]:
    query = "" if level is None else f"?{dm.WINDOW_LEVEL_PARAM}={level}"
    resp = await client.get(f"/api/apps{query}")
    assert resp.status == 200
    (row,) = await resp.json()
    return row, resp.headers


@pytest.mark.asyncio
async def test_callers_of_two_levels_in_turn_each_get_their_own_answer(source):
    async with TestClient(TestServer(_make_app())) as client:
        assert (
            await client.post("/api/apps/install", json={"source": str(source(5))})
        ).status == 201
        whole = (await _row(client, "2"))[0]["manifest"]["desktop"]
        assert [w["id"] for w in whole["windows"]] == ["w0", "w1", "w2", "w3", "w4"]
        tags = {}
        for level in (None, "2", None, "2"):
            row, headers = await _row(client, level)
            if level == "2":
                assert row["manifest"]["desktop"] == whole
                assert FIELD not in row
            else:
                # What a desktop app that knows no level relies on: no key at all.
                assert "desktop" not in row["manifest"]
                assert row[FIELD] == {"needsWindowLevel": dm.WINDOW_LEVEL, "desktop": whole}
            tags.setdefault(level, set()).add(headers["ETag"])
        assert all(len(t) == 1 for t in tags.values()) and tags[None] != tags["2"]
        # A caller that holds the short answer is not told it is still current.
        resp = await client.get(
            f"/api/apps?{dm.WINDOW_LEVEL_PARAM}=2", headers={"If-None-Match": tags[None].pop()}
        )
        assert resp.status == 200


@pytest.mark.asyncio
async def test_a_block_every_shell_serves_is_never_left_out(source, monkeypatch):
    async with TestClient(TestServer(_make_app())) as client:
        assert (
            await client.post("/api/apps/install", json={"source": str(source(4))})
        ).status == 201
        row, _headers = await _row(client, None)
        assert len(row["manifest"]["desktop"]["windows"]) == 4
        assert FIELD not in row
        # Byte for byte what the list answers without this step, whoever asks.
        answers = [
            await (await client.get(f"/api/apps{q}")).read() for q in ("", "?window_level=2")
        ]
        monkeypatch.setattr(dm, "leave_out_newer_desktop", lambda rows, level: None)
        assert answers == [await (await client.get("/api/apps")).read()] * 2


@pytest.mark.asyncio
async def test_the_record_and_its_other_reads_keep_the_block(source):
    """Consent and grants read the stored manifest, which the list never touches."""
    async with TestClient(TestServer(_make_app())) as client:
        assert (
            await client.post("/api/apps/install", json={"source": str(source(5))})
        ).status == 201
        row, _headers = await _row(client, None)
        assert "desktop" not in row["manifest"]
        name = row["name"]
        detail = await (await client.get(f"/api/apps/{name}")).json()
        manifest = await (await client.get(f"/api/apps/{name}/manifest")).json()
        assert len(detail["manifest"]["desktop"]["windows"]) == 5
        assert len(manifest["desktop"]["windows"]) == 5
        stored = manager_mod.get_app(name)["manifest"]
        assert len(AppManifest.from_dict(stored).desktop.windows) == 5


@pytest.mark.parametrize(
    ("values", "level"),
    [
        ([], dm.BASE_WINDOW_LEVEL),
        (["2", "2"], dm.BASE_WINDOW_LEVEL),
        ("", dm.BASE_WINDOW_LEVEL),
        ("0", dm.BASE_WINDOW_LEVEL),
        ("-2", dm.BASE_WINDOW_LEVEL),
        ("two", dm.BASE_WINDOW_LEVEL),
        ("2.5", dm.BASE_WINDOW_LEVEL),
        ("\u0662", dm.BASE_WINDOW_LEVEL),
        ("9" * 50, dm.BASE_WINDOW_LEVEL),
        (" 2 ", 2),
        ("9999", dm.WINDOW_LEVEL),
    ],
)
def test_what_a_caller_announces(values, level):
    given = [values] if isinstance(values, str) else values
    assert dm.announced_window_level(given) == level


@pytest.mark.parametrize("block", [None, [], "x", {}, {"windows": None}, {"windows": "wwwwwwww"}])
def test_a_block_that_is_none_needs_the_base_level(block):
    assert dm.window_level_of(block) == dm.BASE_WINDOW_LEVEL


@pytest.mark.parametrize(("count", "level"), [(4, None), (5, 119)])
def test_the_pin_tool_asks_for_the_level_of_a_fifth_window(tmp_path, count, level):
    spec = importlib.util.spec_from_file_location("adoption_pin", _ROOT / "scripts/adoption_pin.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    (tmp_path / "app.json").write_text(json.dumps({"name": "pets", "desktop": _block(count)}))
    assert tool._seam_level_uses(tmp_path).get("app.json desktop.windows fifth window") == level


def test_the_desktop_app_announces_this_gateways_level():
    text = (_ROOT / "website/electron/app-window-host-rules.js").read_text(encoding="utf-8")
    assert re.findall(r"const WINDOW_LEVEL = (\d+)", text) == [str(dm.WINDOW_LEVEL)]
    assert f"/api/apps?{dm.WINDOW_LEVEL_PARAM}=${{WINDOW_LEVEL}}" in text
