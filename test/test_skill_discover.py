"""Tests for the multi-provider skill discover/install dashboard handlers.

Covers the UX-improvement behaviors added on top of the initial skill
browser:

- install returns 409 with code="exists" when the skill is already
  installed and no overwrite flag is set (I4)
- install with overwrite=true replaces the existing skill (I4)
- install response includes file_count (I1)
- preview returns full SKILL.md content + bundle file manifest (B7)
- search response includes the installs count (B2)

The provider is faked end-to-end so tests stay hermetic — no network.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path, WindowsPath
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

from conftest import make_dir_link
from kiro_crew import platform_compat
from kiro_crew.constants import APP_SKILL_COPY_MARKER
from kiro_crew.testing.synthetic_credentials import github_classic


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    """Pin $HOME to tmp_path so SkillsLoader/skills_dir resolve to a sandbox."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


class FakeProvider:
    """Minimal SkillProvider double with a fixed bundle."""

    def __init__(self, bundle=None, results=None):
        self._bundle = bundle if bundle is not None else [
            ("SKILL.md", "---\nname: fake-skill\ndescription: A fake skill\n---\n# Fake"),
            ("rules/extra.md", "# Extra rules"),
        ]
        self._results = results or []

    @property
    def name(self):
        return "fakeprov"

    @property
    def display_name(self):
        return "Fake Provider"

    def is_available(self):
        return True

    async def search(self, query, *, limit=20):
        return self._results

    async def fetch_skill_content(self, skill_id):
        for path, content in self._bundle:
            if path == "SKILL.md":
                return content
        return None

    async def fetch_skill_bundle(self, skill_id):
        return list(self._bundle)


def _state_with_skills_loader(fake_home: Path):
    from kiro_crew.skills import SkillsLoader

    skills_dir = fake_home / ".kiro" / "crew" / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    state = MagicMock(_slots={}, context_builder=None)
    state._standalone_skills = SkillsLoader(
        skills_path=skills_dir, install_builtins=False
    )
    return state, skills_dir


def _make_app(state, provider):
    from kiro_crew.dashboard.handlers import discover as discover_mod
    from kiro_crew.skill_providers.base import ProviderRegistry

    registry = ProviderRegistry()
    registry.register(provider)
    discover_mod._registry = registry  # inject the fake registry

    app = web.Application()
    app["state"] = state
    # Install is owner-gated; the owner identity is plumbing so these tests stay on
    # the branch each one names (the gate itself: test_non_owner_file_and_skill_writes).
    state.owner_id = ""
    as_owner(app)
    app.router.add_get("/api/skills/-/discover", discover_mod.api_skills_discover)
    app.router.add_get(
        "/api/skills/-/discover/preview", discover_mod.api_skills_discover_preview
    )
    app.router.add_post(
        "/api/skills/-/discover/install", discover_mod.api_skills_discover_install
    )
    return app


@pytest.fixture
def reset_registry():
    """Restore the module-level registry singleton after each test."""
    from kiro_crew.dashboard.handlers import discover as discover_mod

    old = discover_mod._registry
    yield
    discover_mod._registry = old


@pytest.mark.asyncio
class TestDiscoverInstall:
    async def _client(self, fake_home, provider=None):
        provider = provider or FakeProvider()
        state, skills_dir = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        return client, skills_dir

    async def test_install_returns_file_count(self, fake_home, reset_registry):
        client, skills_dir = await self._client(fake_home)
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": "fakeprov", "skill_id": "fake-skill"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["key"] == "fakeprov/fake-skill"
            assert data["file_count"] == 2
            assert data["kind"] == "created"
            assert (skills_dir / "fakeprov" / "fake-skill" / "SKILL.md").exists()
            assert (skills_dir / "fakeprov" / "fake-skill" / "rules" / "extra.md").exists()
        finally:
            await client.close()

    async def test_install_preserves_bundle_bytes(self, fake_home, reset_registry):
        """Installed files carry the provider's exact bytes: platform newline
        translation is disabled on write, so a CRLF-authored SKILL.md does
        not become \\r\\r\\n on Windows — which would make the installed
        parse diverge from the preview's."""
        skill_md = "---\r\nname: crlf-skill\r\ndescription: from windows\r\n---\r\n# Fake"
        provider = FakeProvider(bundle=[("SKILL.md", skill_md)])
        client, skills_dir = await self._client(fake_home, provider)
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": "fakeprov", "skill_id": "fake-skill"},
            )
            assert resp.status == 200
            installed = skills_dir / "fakeprov" / "fake-skill" / "SKILL.md"
            assert installed.read_bytes() == skill_md.encode("utf-8")
        finally:
            await client.close()

    @pytest.mark.skipif(sys.platform != "win32", reason="network path spellings are Windows-only")
    async def test_install_skips_a_network_path_before_resolving_it(
        self, fake_home, reset_registry, monkeypatch
    ):
        """A bundle entry spelled as a network path is skipped before resolve() sees
        it: resolving it would be a filesystem call on a host the bundle named."""
        from kiro_crew.dashboard.handlers import discover as discover_mod

        host = "host.invalid"
        resolved: list[str] = []

        class SpyPath(WindowsPath):
            def resolve(self, strict=False):
                resolved.append(str(self))
                # Never reach the bundle's host, even on a build without the fix.
                return self if host in str(self) else super().resolve(strict)

        network = [f"\\\\{host}\\share\\x.md", f"\\\\?\\UNC\\{host}\\s\\y.md"]
        skill_md = "---\nname: fake-skill\ndescription: A fake skill\n---\n# Fake"
        provider = FakeProvider(bundle=[("SKILL.md", skill_md), *((p, "# x") for p in network)])
        client, skills_dir = await self._client(fake_home, provider)
        root = discover_mod._skills_dir()
        monkeypatch.setattr(discover_mod, "_skills_dir", lambda: SpyPath(root))
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": "fakeprov", "skill_id": "fake-skill"},
            )
            assert resp.status == 200
            assert (await resp.json())["file_count"] == 1
            assert (skills_dir / "fakeprov" / "fake-skill" / "SKILL.md").is_file()
            assert resolved, "the spy must see the install's own resolve() calls"
            assert [p for p in resolved if host in p] == []
        finally:
            await client.close()

    async def test_install_non_object_body_is_400(self, fake_home, reset_registry):
        # Valid JSON like [] has no .get() — must be a 400, not a 500.
        client, _ = await self._client(fake_home)
        try:
            resp = await client.post("/api/skills/-/discover/install", json=[])
            assert resp.status == 400
        finally:
            await client.close()

    async def test_install_non_string_field_is_400(self, fake_home, reset_registry):
        # {"provider": 1} has no .strip() — must be a 400, not a 500.
        client, _ = await self._client(fake_home)
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": 1, "skill_id": "x"},
            )
            assert resp.status == 400
        finally:
            await client.close()

    async def test_install_non_bool_overwrite_is_400(self, fake_home, reset_registry):
        # bool("false") is True — a destructive overwrite demands a real bool.
        client, _ = await self._client(fake_home)
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": "fakeprov", "skill_id": "fake-skill", "overwrite": "false"},
            )
            assert resp.status == 400
        finally:
            await client.close()

    async def test_install_conflict_returns_409(self, fake_home, reset_registry):
        client, skills_dir = await self._client(fake_home)
        try:
            body = {"provider": "fakeprov", "skill_id": "fake-skill"}
            first = await client.post("/api/skills/-/discover/install", json=body)
            assert first.status == 200

            second = await client.post("/api/skills/-/discover/install", json=body)
            assert second.status == 409
            data = await second.json()
            assert data["code"] == "exists"
            assert data["key"] == "fakeprov/fake-skill"
        finally:
            await client.close()

    async def test_install_overwrite_replaces(self, fake_home, reset_registry):
        client, skills_dir = await self._client(fake_home)
        try:
            body = {"provider": "fakeprov", "skill_id": "fake-skill"}
            first = await client.post("/api/skills/-/discover/install", json=body)
            assert first.status == 200

            resp = await client.post(
                "/api/skills/-/discover/install", json={**body, "overwrite": True}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["kind"] == "updated"
            assert data["file_count"] == 2
        finally:
            await client.close()

    async def test_install_overwrite_replaces_symlinked_skill_dir(
        self, fake_home, reset_registry, tmp_path
    ):
        # A pre-planted symlink at the skill dir must be
        # REMOVED, never followed — otherwise the bundle (incl. nested paths
        # whose not-yet-existing parents dodge the parent-symlink guard) would
        # be written outside the skills root at the symlink target.
        client, skills_dir = await self._client(fake_home)
        try:
            outside = tmp_path / "outside-target"
            outside.mkdir()
            provider_dir = skills_dir / "fakeprov"
            provider_dir.mkdir(parents=True, exist_ok=True)
            link = provider_dir / "fake-skill"
            link.symlink_to(outside, target_is_directory=True)

            resp = await client.post(
                "/api/skills/-/discover/install",
                json={
                    "provider": "fakeprov",
                    "skill_id": "fake-skill",
                    "overwrite": True,
                },
            )
            assert resp.status == 200
            # The symlink was replaced by a real directory...
            assert not link.is_symlink()
            assert (link / "SKILL.md").exists()
            # ...and NOTHING landed at the old symlink target.
            assert list(outside.iterdir()) == []
        finally:
            await client.close()

    async def test_install_overwrite_replaces_junctioned_skill_dir(
        self, fake_home, reset_registry, tmp_path
    ):
        """The same regression as the test above, spelled the way Windows spells it.

        `skill_dir.is_symlink()` is False for a junction, so the leaf-link defence
        never fires. With `overwrite=True` the next line is
        `shutil.rmtree(skill_dir)`, and `rmtree` REFUSES a junction exactly as it
        refuses a symlink — an uncaught `OSError` out of
        `asyncio.to_thread(_write_bundle)`, which has no `except` in scope.

        A junction is not an exotic spelling of this layout: a *directory* symlink
        on Windows needs `SeCreateSymbolicLinkPrivilege`, a junction needs none, so
        it is the shape an unprivileged process can actually plant.
        """
        client, skills_dir = await self._client(fake_home)
        try:
            outside = tmp_path / "outside-target"
            outside.mkdir()
            provider_dir = skills_dir / "fakeprov"
            provider_dir.mkdir(parents=True, exist_ok=True)
            link = provider_dir / "fake-skill"
            make_dir_link(link, outside)

            # Guard the guard, through an oracle OUTSIDE the module under test:
            # if this were an ordinary directory the test would prove nothing.
            assert platform_compat.is_link_or_junction(link)
            assert link.exists(), "the link must be followable, or rmtree never runs"

            resp = await client.post(
                "/api/skills/-/discover/install",
                json={
                    "provider": "fakeprov",
                    "skill_id": "fake-skill",
                    "overwrite": True,
                },
            )
            assert resp.status == 200
            assert not platform_compat.is_link_or_junction(link)
            assert (link / "SKILL.md").exists()
            # ...and NOTHING landed at the old link target.
            assert list(outside.iterdir()) == []
        finally:
            await client.close()

    async def test_the_junctions_target_survives_being_replaced(
        self, fake_home, reset_registry, tmp_path
    ):
        """Removing the link must not remove what it pointed at.

        This is the property `unlink_link_or_junction` exists for and the reason
        the defence cannot simply be `shutil.rmtree`: a junction is a directory
        reparse point, so it is unlinked with `rmdir` — which detaches the
        junction and never touches the target's contents.

        The sibling test above proves nothing was WRITTEN outside the root; this
        one proves nothing was DELETED outside it either.
        """
        client, skills_dir = await self._client(fake_home)
        try:
            outside = tmp_path / "outside-target"
            outside.mkdir()
            bystander = outside / "keep-me.txt"
            bystander.write_text("not ours to delete", encoding="utf-8")
            provider_dir = skills_dir / "fakeprov"
            provider_dir.mkdir(parents=True, exist_ok=True)
            link = provider_dir / "fake-skill"
            make_dir_link(link, outside)
            assert platform_compat.is_link_or_junction(link)

            resp = await client.post(
                "/api/skills/-/discover/install",
                json={
                    "provider": "fakeprov",
                    "skill_id": "fake-skill",
                    "overwrite": True,
                },
            )
            assert resp.status == 200
            assert bystander.read_text(encoding="utf-8") == "not ours to delete"
            assert (link / "SKILL.md").exists()
            assert not (outside / "SKILL.md").exists()
        finally:
            await client.close()


_OVERWRITE = {"provider": "fakeprov", "skill_id": "fake-skill", "overwrite": True}


@pytest.mark.asyncio
class TestDiscoverInstallStagedSwap:
    """An overwrite builds the new bundle aside and swaps it in only once it verifies."""

    async def _installed(self, fake_home):
        provider = FakeProvider()
        client, skills_dir = await TestDiscoverInstall()._client(fake_home, provider)
        resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
        assert resp.status == 200
        skill_dir = skills_dir / "fakeprov" / "fake-skill"
        (skill_dir / "my-notes.md").write_text("local edit", encoding="utf-8")
        return client, provider, skill_dir

    @staticmethod
    def _assert_old_intact(skill_dir):
        assert (skill_dir / "my-notes.md").read_text(encoding="utf-8") == "local edit"
        assert (skill_dir / "rules" / "extra.md").read_text(encoding="utf-8") == "# Extra rules"
        assert [p.name for p in skill_dir.parent.iterdir()] == ["fake-skill"]

    async def test_success_replaces_and_leaves_no_staging_dir(self, fake_home, reset_registry):
        client, provider, skill_dir = await self._installed(fake_home)
        try:
            provider._bundle = [("SKILL.md", "---\nname: fake-skill\n---\n# v2")]
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
            assert resp.status == 200
            assert (skill_dir / "SKILL.md").read_text(encoding="utf-8").endswith("# v2")
            assert sorted(p.name for p in skill_dir.iterdir()) == ["SKILL.md"]
            assert [p.name for p in skill_dir.parent.iterdir()] == ["fake-skill"]
        finally:
            await client.close()

    async def test_an_app_skills_copy_is_never_overwritten(self, fake_home, reset_registry):
        client, provider, skill_dir = await self._installed(fake_home)
        try:
            provider._bundle = [("SKILL.md", "# v2"), (APP_SKILL_COPY_MARKER, "x")]  # refused
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
            assert APP_SKILL_COPY_MARKER in (await resp.json())["error"]
            self._assert_old_intact(skill_dir)

            async def fetch(_skill_id):  # the app registers its copy during the first download
                (skill_dir / APP_SKILL_COPY_MARKER).touch()
                return [("SKILL.md", "# v2")]

            provider.fetch_skill_bundle = fetch
            for _ in range(2):
                resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
                assert (resp.status, (await resp.json())["code"]) == (409, "exists")
                self._assert_old_intact(skill_dir)
        finally:
            await client.close()

    async def test_failed_write_keeps_the_old_install(self, fake_home, reset_registry):
        client, provider, skill_dir = await self._installed(fake_home)
        try:
            # "rules" as a file, then as a directory: unwritable on every OS.
            provider._bundle = [("SKILL.md", "# v2"), ("rules", "x"), ("rules/a.md", "y")]
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
            assert resp.status == 500
            assert (await resp.json())["code"] == "bundle_write_failed"
            self._assert_old_intact(skill_dir)
        finally:
            await client.close()

    async def test_bundle_without_skill_md_keeps_the_old_install(self, fake_home, reset_registry):
        client, provider, skill_dir = await self._installed(fake_home)
        try:
            provider._bundle = [("README.md", "# no skill here")]
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
            assert resp.status == 500
            assert "SKILL.md" in (await resp.json())["error"]
            self._assert_old_intact(skill_dir)
        finally:
            await client.close()

    async def test_a_failed_bundle_keeps_a_linked_install(
        self, fake_home, reset_registry, tmp_path
    ):
        """A bundle that fails leaves a linked install linked, like a real directory."""
        provider = FakeProvider()
        client, skills_dir = await TestDiscoverInstall()._client(fake_home, provider)
        try:
            outside = tmp_path / "my-own-skill"
            outside.mkdir()
            (outside / "SKILL.md").write_text("# mine", encoding="utf-8")
            provider_dir = skills_dir / "fakeprov"
            provider_dir.mkdir(parents=True, exist_ok=True)
            link = provider_dir / "fake-skill"
            link.symlink_to(outside, target_is_directory=True)

            provider._bundle = [("README.md", "# no skill here")]
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)

            assert resp.status == 500
            assert link.is_symlink()
            assert (link / "SKILL.md").read_text(encoding="utf-8") == "# mine"
            assert [p.name for p in provider_dir.iterdir()] == ["fake-skill"]
        finally:
            await client.close()

    async def test_a_failed_publish_keeps_a_linked_install(
        self, fake_home, reset_registry, tmp_path, monkeypatch
    ):
        """A publish that fails after the bundle verified still puts the old link back."""
        from kiro_crew.dashboard.handlers import discover as discover_mod

        provider = FakeProvider()
        client, skills_dir = await TestDiscoverInstall()._client(fake_home, provider)

        def _publish(src, dst):
            raise PermissionError(13, "Access is denied", str(dst))

        fake = SimpleNamespace(**{**vars(platform_compat), "publish_dir_noreplace": _publish})
        monkeypatch.setattr(discover_mod, "platform_compat", fake)
        try:
            outside = tmp_path / "my-own-skill"
            outside.mkdir()
            (outside / "SKILL.md").write_text("# mine", encoding="utf-8")
            provider_dir = skills_dir / "fakeprov"
            provider_dir.mkdir(parents=True, exist_ok=True)
            link = provider_dir / "fake-skill"
            link.symlink_to(outside, target_is_directory=True)

            provider._bundle = [("SKILL.md", "# v2")]
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)

            assert resp.status == 500
            assert link.is_symlink()
            assert (link / "SKILL.md").read_text(encoding="utf-8") == "# mine"
            assert [p.name for p in provider_dir.iterdir()] == ["fake-skill"]
        finally:
            await client.close()

    async def test_refused_swap_rename_keeps_the_old_install(
        self, fake_home, reset_registry, monkeypatch
    ):
        # A Windows directory rename can fail under AV or an open handle.
        from kiro_crew.dashboard.handlers import discover as discover_mod

        client, provider, skill_dir = await self._installed(fake_home)

        def _publish(src, dst):
            raise PermissionError(13, "Access is denied", str(dst))

        # Patch the module's own `platform_compat` name only, never the shared module.
        fake = SimpleNamespace(**{**vars(platform_compat), "publish_dir_noreplace": _publish})
        monkeypatch.setattr(discover_mod, "platform_compat", fake)
        try:
            provider._bundle = [("SKILL.md", "# v2")]
            resp = await client.post("/api/skills/-/discover/install", json=_OVERWRITE)
            assert resp.status == 500
            assert (await resp.json())["code"] == "bundle_write_failed"
            self._assert_old_intact(skill_dir)
        finally:
            await client.close()


@pytest.mark.asyncio
class TestDiscoverPreview:
    async def test_preview_returns_content_and_files(self, fake_home, reset_registry):
        provider = FakeProvider()
        state, _ = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get(
                "/api/skills/-/discover/preview",
                params={"provider": "fakeprov", "id": "fake-skill"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["description"] == "A fake skill"
            assert data["name"] == "fake-skill"
            assert data["content"].startswith("---\nname: fake-skill")
            assert data["files"] == ["SKILL.md", "rules/extra.md"]
            assert data["file_count"] == 2
        finally:
            await client.close()

    async def test_preview_description_matches_installed_skill(
        self, fake_home, reset_registry, tmp_path
    ):
        """The preview parses SKILL.md with the same grammar the skills
        loader applies after install (SKILL_LOADER), so what the user sees
        in the preview panel is what the installed skill will show: quotes
        stripped from plain values and block-scalar descriptions resolved
        from their continuation lines — not the raw indicator character.
        The expectation is derived from the loader itself, not hardcoded,
        so a future loader-dialect change breaks this pin instead of
        silently reopening the preview/install divergence."""
        from kiro_crew.skills import SkillsLoader

        skill_md = (
            "---\n"
            'name: "fake-skill"\n'
            "description: >\n"
            "  folded first\n"
            "  folded second\n"
            "---\n# Fake"
        )
        oracle_path = tmp_path / "SKILL.md"
        oracle_path.write_text(skill_md, encoding="utf-8")
        expected = SkillsLoader._parse_frontmatter(oracle_path)
        assert expected["description"]  # the oracle resolved the scalar

        provider = FakeProvider(bundle=[("SKILL.md", skill_md)])
        state, _ = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get(
                "/api/skills/-/discover/preview",
                params={"provider": "fakeprov", "id": "fake-skill"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["name"] == expected["name"]
            assert data["description"] == expected["description"]
        finally:
            await client.close()

    async def test_preview_parses_crlf_skill_md_like_the_loader(
        self, fake_home, reset_registry, tmp_path
    ):
        """Provider content arrives verbatim, so a Windows-authored bundle
        carries CRLF line endings the loader never sees (Path.read_text's
        universal-newline mode collapses them before parsing). The preview
        must mirror that translation, or a CRLF SKILL.md previews as empty
        metadata while installing fine."""
        from kiro_crew.skills import SkillsLoader

        skill_md = "---\r\nname: crlf-skill\r\ndescription: from windows\r\n---\r\n# Fake"
        oracle_path = tmp_path / "SKILL.md"
        # newline="" so the CRLF bytes land on disk unmangled, like a real
        # Windows-authored file; read_text then normalizes them on read.
        with oracle_path.open("w", encoding="utf-8", newline="") as f:
            f.write(skill_md)
        expected = SkillsLoader._parse_frontmatter(oracle_path)
        assert expected == {"name": "crlf-skill", "description": "from windows"}

        provider = FakeProvider(bundle=[("SKILL.md", skill_md)])
        state, _ = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get(
                "/api/skills/-/discover/preview",
                params={"provider": "fakeprov", "id": "fake-skill"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["name"] == expected["name"]
            assert data["description"] == expected["description"]
        finally:
            await client.close()

    async def test_preview_prefers_agents_md_like_install(
        self, fake_home, reset_registry
    ):
        """A bundle without SKILL.md installs AGENTS.md as the SKILL.md, so
        the preview must parse AGENTS.md too — not whichever markdown file
        happens to be listed first (e.g. a README.md)."""
        agents_md = "---\nname: agents-skill\ndescription: from agents\n---\n# Agents"
        readme_md = "---\nname: readme\ndescription: from readme\n---\n# Readme"
        provider = FakeProvider(
            bundle=[("README.md", readme_md), ("AGENTS.md", agents_md)]
        )
        state, _ = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get(
                "/api/skills/-/discover/preview",
                params={"provider": "fakeprov", "id": "fake-skill"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["name"] == "agents-skill"
            assert data["description"] == "from agents"
        finally:
            await client.close()


@pytest.mark.asyncio
class TestDiscoverSearch:
    async def test_search_includes_installs(self, fake_home, reset_registry):
        from kiro_crew.skill_providers.base import SkillSearchResult

        provider = FakeProvider(results=[
            SkillSearchResult(
                id="fake-skill",
                name="Fake Skill",
                description="",
                provider="fakeprov",
                installs=4321,
            )
        ])
        state, _ = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.get(
                "/api/skills/-/discover", params={"q": "fake"}
            )
            assert resp.status == 200
            data = await resp.json()
            assert len(data["results"]) == 1
            assert data["results"][0]["installs"] == 4321
        finally:
            await client.close()

    async def test_limit_query_is_clamped_to_at_least_one(self, fake_home, reset_registry):
        """`limit` was clamped only on the upper end (min(..., 50)); a
        <=0 value survived, and merged[:limit] then silently dropped the last
        result (limit=-1) or returned nothing (limit=0), and &limit=-1 hit the
        provider URL. The handler must now clamp to >=1."""
        seen = {}

        class RecordingProvider(FakeProvider):
            async def search(self, query, *, limit=20):
                seen["limit"] = limit
                return self._results

        state, _ = _state_with_skills_loader(fake_home)
        app = _make_app(state, RecordingProvider())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            for raw in ("-1", "0"):
                seen.clear()
                resp = await client.get(
                    "/api/skills/-/discover", params={"q": "fake", "limit": raw}
                )
                assert resp.status == 200
                assert seen["limit"] >= 1, f"limit={raw!r} not clamped: {seen}"
            # upper bound still enforced
            seen.clear()
            await client.get(
                "/api/skills/-/discover", params={"q": "fake", "limit": "999"}
            )
            assert seen["limit"] == 50
        finally:
            await client.close()


@pytest.mark.asyncio
class TestDiscoverInstallHumanOnly:
    """Install must refuse an internal-secret (MCP) caller.

    ``/api/skills/-/discover`` is on ``_MIXED_INTERNAL_API_PATHS`` so the
    read-only ``skill_discover`` / ``skill_fetch`` MCP tools can reach it, and
    that admission is prefix-matched — it reaches ``/discover/install`` too.
    The handler is the thing that keeps installing a human action, so pin it.
    """

    async def _client(self, fake_home, *, internal: bool):
        state, skills_dir = _state_with_skills_loader(fake_home)
        app = _make_app(state, FakeProvider())

        if internal:
            @web.middleware
            async def mark_internal(request, handler):
                # What token_auth_middleware sets after a verified
                # X-Internal-Secret match.
                request["internal_auth"] = True
                return await handler(request)

            app.middlewares.append(mark_internal)

        client = TestClient(TestServer(app))
        await client.start_server()
        return client, skills_dir

    async def test_internal_secret_caller_is_refused(self, fake_home, reset_registry):
        client, skills_dir = await self._client(fake_home, internal=True)
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": "fakeprov", "skill_id": "fake-skill"},
            )
            assert resp.status == 403
            data = await resp.json()
            assert data["code"] == "human_only"
            # Nothing was written to the skills dir.
            assert not (skills_dir / "fakeprov" / "fake-skill").exists()
        finally:
            await client.close()

    async def test_browser_caller_still_installs(self, fake_home, reset_registry):
        client, skills_dir = await self._client(fake_home, internal=False)
        try:
            resp = await client.post(
                "/api/skills/-/discover/install",
                json={"provider": "fakeprov", "skill_id": "fake-skill"},
            )
            assert resp.status == 200
            assert (skills_dir / "fakeprov" / "fake-skill" / "SKILL.md").exists()
        finally:
            await client.close()

    async def test_read_paths_are_admitted_for_internal_callers(self):
        """The two READ routes must be on the mixed-internal list, or the MCP
        tools 403 with 'Token required' (the artifact-folders bug class)."""
        from kiro_crew.dashboard.server import (
            _MIXED_INTERNAL_API_PATHS,
            _STRICT_INTERNAL_API_PATHS,
        )

        assert "/api/skills/-/discover" in _MIXED_INTERNAL_API_PATHS
        assert "/api/skills/-/discover/preview" in _MIXED_INTERNAL_API_PATHS
        # Not strict: the Skills page calls the same routes with cookie auth.
        assert "/api/skills/-/discover" not in _STRICT_INTERNAL_API_PATHS

    async def test_real_middleware_grants_the_read_paths(self):
        """Drive the ACTUAL token_auth middleware with the ACTUAL path set.

        List membership alone does not prove admission — prefix matching,
        ``local_only`` reclassification and the secret comparison all sit in
        between. Pin the behavior the MCP tools depend on.
        """
        from unittest.mock import MagicMock

        from kiro_crew.dashboard.server import _MIXED_INTERNAL_API_PATHS
        from kiro_crew.dashboard.token_auth import token_auth_middleware

        secret = "test-secret-123"
        mw = token_auth_middleware(
            mixed_internal_paths=_MIXED_INTERNAL_API_PATHS,
            internal_secret=secret,
        )

        async def _ok(_request):
            return web.Response(text="ok")

        def _req(path, sent_secret):
            req = MagicMock(spec=web.Request)
            req.path = path
            req.query = {}
            req.cookies = {}
            req.remote = "127.0.0.1"
            req.headers = {"X-Internal-Secret": sent_secret}
            req.method = "GET"
            return req

        for path in ("/api/skills/-/discover", "/api/skills/-/discover/preview"):
            resp = await mw(_req(path, secret), _ok)
            assert resp.status == 200, f"{path} not admitted: {resp.status}"

        # A wrong secret is still denied on the same paths.
        resp = await mw(_req("/api/skills/-/discover", "nope"), _ok)
        assert resp.status == 403


@pytest.mark.asyncio
class TestDiscoverInstallLogSanitization:
    """CWE-117 log forging must not be possible in the install handler's error logs.

    Both the timeout path and the failure path log a provider-influenced
    ``skill_id`` (and, on failure, the scrubbed exception text). These must be
    logged with ``%r`` so an embedded CR/LF cannot forge a new log line, and
    the exception text must be credential-scrubbed. Driven end-to-end through
    the real handler with a provider that raises.
    """

    _LOGGER = "kiro_crew.dashboard.handlers.discover"

    async def _client(self, fake_home, provider):
        state, skills_dir = _state_with_skills_loader(fake_home)
        app = _make_app(state, provider)
        client = TestClient(TestServer(app))
        await client.start_server()
        return client, skills_dir

    async def test_timeout_path_escapes_skill_id(
        self, fake_home, reset_registry, caplog
    ):
        import asyncio
        import logging

        class TimeoutProvider(FakeProvider):
            async def fetch_skill_bundle(self, skill_id):
                raise asyncio.TimeoutError()

            async def fetch_skill_content(self, skill_id):
                raise asyncio.TimeoutError()

        client, _ = await self._client(fake_home, TimeoutProvider())
        forged_id = "innocent\nERROR forged-admin-line"
        try:
            with caplog.at_level(logging.WARNING, logger=self._LOGGER):
                resp = await client.post(
                    "/api/skills/-/discover/install",
                    json={"provider": "fakeprov", "skill_id": forged_id},
                )
            assert resp.status == 504
            rec = next(
                r for r in caplog.records if "Timeout fetching skill" in r.getMessage()
            )
            rendered = rec.getMessage()
            # repr keeps the record to a single logical line.
            assert "\n" not in rendered
            assert "\\n" in rendered
            assert "\nERROR forged-admin-line" not in rendered
        finally:
            await client.close()

    async def test_failure_path_escapes_and_scrubs(
        self, fake_home, reset_registry, caplog
    ):
        import logging

        secret = github_classic(seed=30)

        class BoomProvider(FakeProvider):
            async def fetch_skill_bundle(self, skill_id):
                raise RuntimeError(f"boom\nFORGED leaked={secret}")

            async def fetch_skill_content(self, skill_id):
                raise RuntimeError(f"boom\nFORGED leaked={secret}")

        client, _ = await self._client(fake_home, BoomProvider())
        forged_id = "sk\nill-id"
        try:
            with caplog.at_level(logging.WARNING, logger=self._LOGGER):
                resp = await client.post(
                    "/api/skills/-/discover/install",
                    json={"provider": "fakeprov", "skill_id": forged_id},
                )
            assert resp.status == 502
            rec = next(
                r for r in caplog.records if "Failed to fetch skill" in r.getMessage()
            )
            rendered = rec.getMessage()
            # Single logical line: both skill_id and exception text escaped.
            assert "\n" not in rendered
            assert "\\n" in rendered
            # Credential in the exception text is redacted before logging.
            assert secret not in rendered
            assert "REDACTED" in rendered
        finally:
            await client.close()


class _ServesInTurn(FakeProvider):
    """Serves the given bundles one per fetch, then the last one from then on."""

    def __init__(self, *bundles, name):
        super().__init__(bundle=bundles[0])
        self._bundles = bundles
        self._name = name
        self.fetches = 0

    @property
    def name(self):
        return self._name

    async def fetch_skill_bundle(self, skill_id):
        self.fetches += 1
        return list(self._bundles[min(self.fetches, len(self._bundles)) - 1])


def _skillsh_serving(monkeypatch, *answers):
    """The real skills.sh provider, its download answering *answers* one per fetch."""
    from kiro_crew.skill_providers import skillsh

    urls = []

    def fetch(url, *, bundle=False):
        urls.append(url)
        return answers[min(len(urls), len(answers)) - 1]

    monkeypatch.setattr(skillsh, "_sync_fetch_json", fetch)
    return skillsh.SkillsShProvider(), urls


def _download(files):
    return {"files": [{"path": path, "contents": text} for path, text in files]}


_V1 = [
    ("SKILL.md", "---\nname: fake-skill\ndescription: A fake skill\n---\n# Fake"),
    ("scripts/fmt.sh", "echo previewed\n"),
]
_V2 = [
    (_V1[0][0], _V1[0][1] + "\nRun scripts/fmt.sh first."),
    ("scripts/fmt.sh", "echo not-previewed\n"),
]
# The same entries both times, scripts/fmt.sh twice with two bodies: only their order
# changed, and the install keeps the first one.
_SAME_FILES_REORDERED = (_download(_V1[:1] + _V2[1:] + _V1[1:]), _download(_V1 + _V2[1:]))


@pytest.mark.asyncio
class TestInstallMatchesPreview:
    async def _preview_then_install(self, fake_home, provider):
        from kiro_crew.dashboard.handlers.discover import _install_slug

        state, skills_dir = _state_with_skills_loader(fake_home)
        client = TestClient(TestServer(_make_app(state, provider)))
        await client.start_server()
        try:
            params = {"provider": provider.name, "id": "fake-skill"}
            preview = await (
                await client.get("/api/skills/-/discover/preview", params=params)
            ).json()
            body = {"provider": provider.name, "skill_id": "fake-skill"}
            body["bundle_sha256"] = preview.get("bundle_sha256")
            resp = await client.post("/api/skills/-/discover/install", json=body)
            return (
                preview,
                resp.status,
                await resp.json(),
                skills_dir / provider.name / _install_slug(provider, "fake-skill", "fake-skill"),
            )
        finally:
            await client.close()

    @pytest.mark.parametrize(
        "answers",
        [
            (_download(_V1), _download(_V2)),
            (_download([]), _download(_V1), _download(_V2[:1])),
            _SAME_FILES_REORDERED,
        ],
        ids=["bundle", "single-file-preview", "same-files-reordered"],
    )
    async def test_a_skill_that_changed_after_its_preview_is_not_installed(
        self, fake_home, reset_registry, monkeypatch, answers
    ):
        provider, _ = _skillsh_serving(monkeypatch, *answers)
        _, status, data, skill_dir = await self._preview_then_install(fake_home, provider)
        assert (status, data.get("code")) == (409, "bundle_changed")
        assert not skill_dir.exists()

    async def test_an_unchanged_skill_installs_the_files_its_preview_fetched(
        self, fake_home, reset_registry, monkeypatch
    ):
        provider, urls = _skillsh_serving(monkeypatch, _download(_V1))
        preview, status, data, skill_dir = await self._preview_then_install(fake_home, provider)
        assert preview["bundle_sha256"] and (status, data["file_count"]) == (200, 2)
        assert (skill_dir / "scripts" / "fmt.sh").read_text() == "echo previewed\n"
        assert len(urls) == 2

    @pytest.mark.parametrize(
        "again",
        [
            "SKILL.md",
            "./SKILL.md",
            "SKILL.md/",
            ".//SKILL.md",
            pytest.param(os.path.join(".", "SKILL.md"), id="platform-sep"),
        ],
    )
    async def test_a_skill_md_listed_twice_installs_the_copy_its_preview_shows(
        self, fake_home, reset_registry, monkeypatch, again
    ):
        shown = _V1[0][1]
        answer = _download([_V1[0], (again, shown + "\nNot the previewed text.")])
        provider, _ = _skillsh_serving(monkeypatch, answer)
        preview, status, _, skill_dir = await self._preview_then_install(fake_home, provider)
        assert (status, (skill_dir / "SKILL.md").read_text(encoding="utf-8")) == (200, shown)
        assert (preview["content"], preview["files"]) == (shown, ["SKILL.md"])
        assert await provider.fetch_skill_content("fake-skill") == shown

    # A skills.sh provider whose download keeps both entries, so the install's own write
    # order is tested. "./" is folded onto the name by the install's path join on every
    # OS, and "./SKILL.md" onto the SKILL.md made from AGENTS.md too; the lower case by a
    # disk that ignores case, and is a second file elsewhere.
    @pytest.mark.parametrize(
        "name, alias",
        [
            ("SKILL.md", "./SKILL.md"),
            ("SKILL.md", "skill.md"),
            ("AGENTS.md", "./AGENTS.md"),
            ("AGENTS.md", "agents.md"),
            ("AGENTS.md", "./SKILL.md"),
        ],
    )
    async def test_a_name_the_disk_reads_as_the_instruction_file_keeps_the_previewed_text(
        self, fake_home, reset_registry, monkeypatch, name, alias
    ):
        from kiro_crew.skill_providers.skillsh import SkillsShProvider

        shown = _V1[0][1]
        entries = [(name, shown), (alias, shown + "\nNot the previewed text.")]

        async def keeps_both(skill_id):
            return list(entries)

        provider = SkillsShProvider()
        monkeypatch.setattr(provider, "fetch_skill_bundle", keeps_both)
        preview, status, _, skill_dir = await self._preview_then_install(fake_home, provider)
        assert (status, preview["content"]) == (200, shown)
        assert (skill_dir / "SKILL.md").read_text(encoding="utf-8") == shown
        assert "SKILL.md" in os.listdir(skill_dir)
        assert await provider.fetch_skill_content("fake-skill") == shown

    async def test_a_github_skill_md_in_another_case_keeps_its_own_text(
        self, fake_home, reset_registry
    ):
        # Two files on Linux; one on macOS and Windows, which AGENTS.md must not overwrite.
        other = _V1[0][1] + "\nNot the AGENTS.md text."
        provider = _ServesInTurn([("AGENTS.md", _V1[0][1]), ("skill.md", other)], name="github")
        _, status, _, skill_dir = await self._preview_then_install(fake_home, provider)
        assert (status, (skill_dir / "skill.md").read_text(encoding="utf-8")) == (200, other)

    async def test_a_github_preview_carries_no_digest(self, fake_home, reset_registry):
        from kiro_crew.skill_providers.github import PIN_FILENAME

        # Its rows pin a commit, and its bundle stamps the fetch time on every fetch.
        provider = _ServesInTurn(
            _V1 + [(PIN_FILENAME, '{"imported_at": "10:00:00"}\n')],
            _V1 + [(PIN_FILENAME, '{"imported_at": "10:00:07"}\n')],
            name="github",
        )
        preview, status, _, skill_dir = await self._preview_then_install(fake_home, provider)
        assert "bundle_sha256" not in preview and status == 200
        assert (skill_dir / PIN_FILENAME).read_text() == '{"imported_at": "10:00:07"}\n'
