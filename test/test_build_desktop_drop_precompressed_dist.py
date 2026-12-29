"""The desktop backends ship the dashboard build without its ``.br``/``.gz`` twins.

``build_backend`` in ``packaging/build-desktop.sh`` stages ``website/dist`` into
each bundled backend, and the universal macOS zip holds two backends under a size
gate. ``drop_precompressed_dist`` removes the twins of the hashed assets, and the
server must still answer a client that accepts them with the plain file. Windows
keeps the few its first page opens with. The helpers are extracted from the shipped
scripts, not copied.
"""

from __future__ import annotations

import gzip
import os
import re
import subprocess
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.server import _register_dist_static_routes

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="drop_precompressed_dist is a POSIX bash helper"
)

PACKAGING = Path(__file__).parent.parent / "packaging"


def _function(name: str, script: str = "build-desktop.sh") -> str:
    match = re.search(
        rf"^{name}\(\) \{{.*?^\}}",
        (PACKAGING / script).read_text(encoding="utf-8"),
        re.DOTALL | re.MULTILINE,
    )
    assert match, f"{name}() not found in packaging/{script}"
    return match.group(0)


def _drop(dist: Path, system: str = "darwin") -> None:
    drop = _function("drop_precompressed_dist", "desktop-bytecode.sh")
    script = f'set -euo pipefail\nOS={system}\n{drop}\ndrop_precompressed_dist "{dist}"'
    subprocess.run(
        ["bash", "-c", script], check=True, capture_output=True, text=True, encoding="utf-8"
    )


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets" / "app-windows").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    for rel in ("assets/main-abc.js", "assets/app-windows/gallery-def.js"):
        (dist / rel).write_bytes(b"export const x = 1\n")
        (dist / f"{rel}.gz").write_bytes(gzip.compress(b"export const x = 1\n"))
        (dist / f"{rel}.br").write_bytes(b"br-bytes")
    return dist


def test_staging_drops_the_twins_after_the_copy() -> None:
    """Wiring guard: ``stage_dashboard_dist`` calls the helper, after the dist is staged.

    ``build_backend`` stages through it for its one backend, and a universal build
    stages through it once for ``backend-dist/dashboard-dist``.
    """
    body = _function("stage_dashboard_dist")
    staged = body.index('echo "ERROR: dashboard dist not staged"')
    assert body.index('drop_precompressed_dist "$dest"') > staged
    assert 'stage_dashboard_dist "$sp/kiro_crew/static/dist"' in _function("build_backend")


def test_only_the_twins_are_removed(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    _drop(dist)
    left = sorted(p.relative_to(dist).as_posix() for p in dist.rglob("*") if p.is_file())
    assert left == ["assets/app-windows/gallery-def.js", "assets/main-abc.js", "index.html"]


def test_the_windows_page_keeps_the_twins_of_what_it_opens_with(tmp_path: Path) -> None:
    """Windows scans a plain script at its first open, and a first start waits for that."""
    dist = _dist(tmp_path)
    (dist / "index.html").write_text(
        '<script type="module" crossorigin src="/assets/main-abc.js"></script>\n'
        '<link rel="modulepreload" href="/assets/tiny.js"><link rel="stylesheet" href="/x.css">',
        encoding="utf-8",
    )
    (dist / "assets" / "tiny.js").write_bytes(b"1")  # too small to have twins
    _drop(dist, "windows")
    twins = [p.relative_to(dist).as_posix() for p in dist.rglob("*.*") if p.suffix != ".js"]
    assert sorted(twins) == ["assets/main-abc.js.br", "index.html"]
    assert 'stage_dashboard_dist "$sp/kiro_crew/static/dist"' in _function("build_backend_windows")


@pytest.mark.asyncio
async def test_a_client_that_accepts_br_and_gzip_gets_the_plain_file(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    _drop(dist)
    app = web.Application()
    _register_dist_static_routes(app, dist)
    async with TestClient(TestServer(app), auto_decompress=False) as client:
        resp = await client.get("/assets/main-abc.js", headers={"Accept-Encoding": "br, gzip"})
        assert resp.status == 200
        assert "Content-Encoding" not in resp.headers
        assert await resp.read() == b"export const x = 1\n"
