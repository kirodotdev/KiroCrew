"""The theme packs that ship with Kiro Crew: listed, readable, and read-only."""

from __future__ import annotations

import base64
import configparser
import hashlib
import json
import os
import shutil
from pathlib import Path, PurePosixPath

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import kiro_crew.skills as skills_mod
from kiro_crew.dashboard import theme_validate as tv
from kiro_crew.dashboard.handlers import themes as th
from kiro_crew.dashboard.routes import themes as routes

SLUGS = tv._OFFICIAL_THEME_SLUGS
REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def own_themes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    themes = tmp_path / "home" / "themes"
    themes.mkdir(parents=True)
    monkeypatch.setattr(tv, "_themes_dir", lambda: themes)
    monkeypatch.setattr(th, "_themes_dir", lambda: themes)

    async def _owner(_request: web.Request, _operation: str) -> None:
        return None

    monkeypatch.setattr(th, "_theme_write_refusal", _owner)
    return themes


def _client() -> TestClient:
    app = web.Application()
    routes.register(app)
    return TestClient(TestServer(app))


def test_every_shipped_pack_is_named_and_passes_the_install_checks():
    assert sorted(p.name for p in tv._OFFICIAL_THEMES_DIR.iterdir()) == sorted(SLUGS)
    for slug in SLUGS:
        summary, error = tv._validate_theme_dir(tv._OFFICIAL_THEMES_DIR / slug, installing=True)
        assert error is None
        assert summary is not None and summary["slug"] == slug


def test_no_shipped_pack_carries_a_persona_or_a_sound():
    for slug in SLUGS:
        root = tv._OFFICIAL_THEMES_DIR / slug
        assert not (root / "persona.md").exists() and not (root / "audio").exists()


def test_the_wheel_and_the_sdist_ship_every_pack_file():
    cfg = configparser.ConfigParser()
    cfg.read(REPO_ROOT / "setup.cfg", encoding="utf-8")
    globs = cfg.get("options.package_data", "kiro_crew").split()
    package = tv._OFFICIAL_THEMES_DIR.parent
    shipped = [p for p in tv._OFFICIAL_THEMES_DIR.rglob("*") if p.is_file()]
    assert shipped
    for path in shipped:
        rel = PurePosixPath(path.relative_to(package).as_posix())
        assert any(len(PurePosixPath(g).parts) == len(rel.parts) and rel.match(g) for g in globs)
    manifest = (REPO_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    assert "recursive-include src/kiro_crew/official_themes *" in manifest


@pytest.mark.asyncio
async def test_official_packs_are_listed_first_and_every_part_is_served(own_themes: Path):
    (own_themes / "mine.json").write_text(json.dumps({"name": "Mine"}), encoding="utf-8")
    async with _client() as client:
        rows = (await (await client.get("/api/themes")).json())["themes"]
        assert [r["slug"] for r in rows] == [*SLUGS, "mine"]
        assert [r.get("official", False) for r in rows] == [True] * len(SLUGS) + [False]
        for slug in SLUGS:
            assert (await client.get(f"/api/themes/{slug}")).status == 200
            root = tv._OFFICIAL_THEMES_DIR / slug
            for path in root.rglob("*"):
                rel = path.relative_to(root)
                url = {
                    "overlays": f"/api/theme/{slug}/overlay/{path.stem}",
                    "topbar": f"/api/theme/{slug}/topbar/{path.stem}",
                }.get(rel.parts[0], f"/api/theme/{slug}/assets/{rel.as_posix()}")
                if path.is_dir() or path.suffix == ".json":
                    continue
                answer = await client.get(url)
                assert (answer.status, await answer.read()) == (200, path.read_bytes()), url


@pytest.mark.asyncio
async def test_a_hard_linked_pack_file_is_served_only_with_its_recorded_bytes(
    own_themes: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    slug = SLUGS[0]
    package = tmp_path / "site" / "kiro_crew"
    root = package / "official_themes"
    shutil.copytree(tv._OFFICIAL_THEMES_DIR / slug, root / slug)
    own = own_themes / "mine"
    shutil.copytree(root / slug, own)
    (package / "__init__.py").touch()
    rows = ["kiro_crew/__init__.py,,"]
    for path in (p for p in root.rglob("*") if p.is_file()):
        digest = base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest())
        rel = path.relative_to(package.parent).as_posix()
        rows.append(f"{rel},sha256={digest.rstrip(b'=').decode()},{path.stat().st_size}")
    dist_info = package.parent / "kirocrew-0.0.0.dist-info"
    dist_info.mkdir()
    (dist_info / "RECORD").write_text("\n".join(rows) + "\n", encoding="utf-8")
    for n, name in enumerate(("logo.png", "splash.png")):
        os.link(root / slug / "branding" / name, tmp_path / f"cache-{n}.png")
    (root / slug / "branding" / "splash.png").write_bytes(b"\x89PNG swapped")
    os.link(own / "branding" / "logo.png", tmp_path / "other.png")
    for module in (tv, th):
        monkeypatch.setattr(module, "_OFFICIAL_THEMES_DIR", root)
    monkeypatch.setattr(skills_mod, "_INSTALLED_PACKAGE_DIR", package)
    monkeypatch.setattr(skills_mod, "_package_record_cache", {})
    async with _client() as client:
        assets = f"/api/theme/{slug}/assets/branding"
        assert (await client.get(f"{assets}/logo.png")).status == 200
        assert (await client.get(f"{assets}/splash.png")).status == 404
        assert (await client.get("/api/theme/mine/assets/branding/logo.png")).status == 404


@pytest.mark.asyncio
async def test_an_official_pack_cannot_be_deleted_edited_or_shadowed(own_themes: Path):
    slug = SLUGS[0]
    colours = {"--bg": "#000000", "--text": "#ffffff", "--accent": "#ff0000"}
    body = {"name": "Kiro Christmas", "dark": colours, "light": colours}
    async with _client() as client:
        refused = await client.delete(f"/api/themes/{slug}")
        assert (refused.status, (await refused.json())["code"]) == (400, "theme_official_read_only")
        assert (await client.put(f"/api/themes/{slug}", json=body)).status == 404
        assert (await client.post("/api/themes", json=body)).status == 409
    assert (tv._OFFICIAL_THEMES_DIR / slug / "theme.json").is_file()
    assert list(own_themes.iterdir()) == []


@pytest.mark.asyncio
async def test_the_persons_own_pack_wins_until_they_delete_it(own_themes: Path):
    slug = SLUGS[0]
    own = own_themes / slug
    shutil.copytree(tv._OFFICIAL_THEMES_DIR / slug, own)
    (own / "branding" / "logo.png").write_bytes(b"mine")
    async with _client() as client:
        rows = (await (await client.get("/api/themes")).json())["themes"]
        assert [(r["slug"], r.get("official", False)) for r in rows] == [
            (SLUGS[1], True),
            (slug, False),
        ]
        url = f"/api/theme/{slug}/assets/branding/logo.png"
        assert await (await client.get(url)).read() == b"mine"
        assert (await client.delete(f"/api/themes/{slug}")).status == 200
        assert (await (await client.get(url)).read()).startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_a_half_deleted_pack_leaves_the_official_one_working(own_themes: Path):
    slug = SLUGS[0]
    (own_themes / slug / "branding").mkdir(parents=True)
    (own_themes / slug / "branding" / "logo.png").write_bytes(b"left over")
    async with _client() as client:
        assert (await client.get(f"/api/themes/{slug}")).status == 200
        logo = await client.get(f"/api/theme/{slug}/assets/branding/logo.png")
        assert (await logo.read()).startswith(b"\x89PNG")
        assert (await client.delete(f"/api/themes/{slug}")).status == 200
        assert not (own_themes / slug).exists()
