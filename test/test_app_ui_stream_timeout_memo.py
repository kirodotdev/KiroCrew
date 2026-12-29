"""Streaming an app's UI files does not rebuild the config to read the stream deadline.

Every 200 answer of ``/apps/{name}/ui/{path}`` reads
``agent.apps_ui_stream_timeout_secs``. While the config files are unchanged the
value is the same, so the config's section dataclasses need not be rebuilt for
each file. An edit to the config still reaches the next file.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.apps import routes as app_routes
from kiro_crew.config import load_memo
from kiro_crew.config import loader_pipeline as pipeline
from kiro_crew.config.loader import KiroCrewConfig

APP = "demo-app"


def _install(root: Path, count: int) -> list[str]:
    ui = root / APP / "ui" / "assets"
    ui.mkdir(parents=True)
    # Stylesheets, not scripts: a script also reads the protected-copy switch.
    names = [f"assets/part-{i:02d}.css" for i in range(count)]
    for name in names:
        (root / APP / "ui" / name).write_text("a{}" * 400, encoding="utf-8")
    (root / APP / "installed.json").write_text('{"name": "demo-app"}', encoding="utf-8")
    return names


def _count_builds(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    builds: list[int] = []
    real = pipeline.build_config

    def counting(*args: Any, **kwargs: Any) -> Any:
        builds.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(pipeline, "build_config", counting)
    return builds


def _server() -> TestServer:
    app = web.Application()
    app.router.add_get("/apps/{name}/ui/{path:.*}", app_routes.handle_app_ui_file)
    return TestServer(app)


async def _stream(client: TestClient, names: list[str]) -> None:
    for name in names:
        resp = await client.get(f"/apps/{APP}/ui/{name}")
        assert resp.status == 200
        await resp.read()


@pytest.mark.asyncio
@pytest.mark.parametrize("files", [1, 10, 30])
async def test_streaming_ui_files_does_not_rebuild_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: int
) -> None:
    root = tmp_path / "apps"
    names = _install(root, files)
    monkeypatch.setattr(app_routes, "apps_dir", lambda: root)
    config = KiroCrewConfig()
    config.agent.apps_ui_stream_timeout_secs = 45
    config.save()
    load_memo.forget()
    builds = _count_builds(monkeypatch)
    try:
        async with TestClient(_server()) as client:
            # The first load after a save writes config.json back, which moves the
            # memo's signature, so the memo holds the value from the second read on.
            await _stream(client, names[:1] * 2)
            builds.clear()
            await _stream(client, names)
    finally:
        load_memo.forget()
    assert len(builds) == 0, (
        f"{files} UI files streamed with an unchanged config rebuilt the config "
        f"{len(builds)} times to read one deadline"
    )


def test_a_saved_edit_reaches_the_next_read() -> None:
    config = KiroCrewConfig()
    config.agent.apps_ui_stream_timeout_secs = 45
    config.save()
    load_memo.forget()
    try:
        assert [app_routes._ui_stream_timeout_secs() for _ in range(3)] == [45, 45, 45]
        config.agent.apps_ui_stream_timeout_secs = 60
        config.save()
        assert app_routes._ui_stream_timeout_secs() == 60
    finally:
        load_memo.forget()
