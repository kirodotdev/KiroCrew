"""Tests for kiro_crew.apps.dependencies — dependency resolution."""
from __future__ import annotations

import asyncio
import sys
import threading

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew.apps.dependencies import (
    DependencyResult,
    _get_dep_id,
    _get_managed_by,
    clean_dependencies,
    resolve_dependencies,
)
from kiro_crew.apps.dependency_ledger import (
    _read_ledger,
    classify_and_clean_for_uninstall,
    classify_for_uninstall,
    record_install,
)
from kiro_crew.apps.manifest import CapabilityDependencies, Dependencies
from kiro_crew.platform.interfaces import CapabilityResult


@pytest.fixture(autouse=True)
def _dep_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "kirocrew-home"))


class TestHelpers:
    def test_get_dep_id_string(self):
        assert _get_dep_id("aws-docs") == "aws-docs"

    def test_get_dep_id_dict(self):
        assert _get_dep_id({"id": "custom", "managedBy": "app"}) == "custom"

    def test_get_managed_by_string(self):
        assert _get_managed_by("x", "gateway") == "gateway"

    def test_get_managed_by_dict_override(self):
        assert _get_managed_by({"id": "x", "managedBy": "app"}, "gateway") == "app"

    def test_get_managed_by_dict_default(self):
        assert _get_managed_by({"id": "x"}, "gateway") == "gateway"


class TestDependencyResult:
    def test_to_dict_empty(self):
        assert DependencyResult().to_dict() == {}

    def test_to_dict_populated(self):
        r = DependencyResult(installed=["a"], failed=["b"], missing=["node"])
        d = r.to_dict()
        assert d["installed"] == ["a"]
        assert d["failed"] == ["b"]
        assert d["missing"] == ["node"]


@pytest.mark.asyncio
class TestResolveDependencies:
    async def test_commands_check(self):
        """Commands that exist are skipped, missing ones go to missing list."""
        deps = Dependencies(commands=[sys.executable, "nonexistent-cmd-xyz"])
        result = await resolve_dependencies("test-app", deps)
        assert f"command:{sys.executable}" in result.skipped
        assert "nonexistent-cmd-xyz" in result.missing

    async def test_app_managed_deps_skipped(self):
        """managedBy=app deps are skipped without touching the capability seam."""
        deps = Dependencies(
            managedBy="app",
            capabilities=CapabilityDependencies(mcp=["some-mcp"]),
        )
        result = await resolve_dependencies("test-app", deps)
        assert "capability/mcp/some-mcp" in result.skipped
        assert result.installed == []

    async def test_empty_deps(self):
        deps = Dependencies()
        result = await resolve_dependencies("test-app", deps)
        assert result.to_dict() == {}


# Property tests

# An absolute path works with ``shutil.which`` and is guaranteed to exist on the
# host running pytest, without assuming a Unix command set.
_EXISTING_CMDS = [sys.executable]
_NONEXISTENT_CMDS = ["zzz-no-such-cmd-1", "zzz-no-such-cmd-2", "zzz-no-such-cmd-3"]


class TestDependencyProperties:
    # Feature: app-classification-redesign, Property 5: 缺失命令检测
    @given(
        existing=st.lists(st.sampled_from(_EXISTING_CMDS), max_size=4, unique=True),
        missing=st.lists(st.sampled_from(_NONEXISTENT_CMDS), max_size=3, unique=True),
    )
    @settings(max_examples=100)
    def test_missing_command_detection(self, existing, missing):
        """**Validates: Requirements 5.7**"""
        import asyncio
        deps = Dependencies(commands=existing + missing)
        result = asyncio.run(
            resolve_dependencies("test-app", deps)
        )
        for cmd in existing:
            assert cmd not in result.missing
            assert f"command:{cmd}" in result.skipped
        for cmd in missing:
            assert cmd in result.missing


# Capability-seam resolution (replaces the former external-CLI shell-out)


class _FakeManager:
    """CapabilityManager stand-in recording the ops it received.

    Implements the FULL Protocol (not just the ops this module calls) and returns
    the REAL ``CapabilityResult`` — a fake that drifts from
    ``platform/interfaces.py`` can keep these tests green while production breaks,
    and the Protocol is not ``runtime_checkable`` so nothing else would notice.
    """

    def __init__(self, *, available: bool = True, ok: bool = True) -> None:
        self._available = available
        self._ok = ok
        self.calls: list[tuple[str, str]] = []

    def _result(self) -> CapabilityResult:
        return CapabilityResult(ok=self._ok, message="" if self._ok else "boom")

    def available(self) -> bool:
        return self._available

    # -- read ops (unused by the resolver, present for Protocol fidelity) --
    async def list_mcp(self) -> list[dict]:
        return []

    async def registry(self) -> list[dict]:
        return []

    async def list_skills(self) -> list[dict]:
        return []

    async def list_agents(self) -> list[dict]:
        return []

    async def install_mcp(self, server_id: str):
        self.calls.append(("install_mcp", server_id))
        return self._result()

    async def install_skill(self, package: str):
        self.calls.append(("install_skill", package))
        return self._result()

    async def uninstall_mcp(self, server_id: str):
        self.calls.append(("uninstall_mcp", server_id))
        return self._result()

    async def uninstall_skill(self, package: str):
        self.calls.append(("uninstall_skill", package))
        return self._result()


@pytest.fixture
def fake_manager(monkeypatch):
    """Install a fake capability manager into the resolver's seam lookup."""
    def _install(**kwargs):
        mgr = _FakeManager(**kwargs)
        monkeypatch.setattr(
            "kiro_crew.apps.dependencies._capability_manager",
            lambda: mgr if mgr.available() else None,
        )
        return mgr
    return _install


@pytest.mark.asyncio
class TestCapabilitySeamResolution:
    async def test_installs_mcp_and_skills_through_seam(self, fake_manager):
        mgr = fake_manager()
        deps = Dependencies(
            capabilities=CapabilityDependencies(mcp=["some-mcp"], skills=["SomeSkill"]),
        )
        result = await resolve_dependencies("test-app", deps)
        assert mgr.calls == [("install_mcp", "some-mcp"), ("install_skill", "SomeSkill")]
        assert result.installed == ["capability/mcp/some-mcp", "capability/skills/SomeSkill"]
        assert result.failed == []

    async def test_unreadable_ledger_reports_dependency_failed(self, fake_manager, monkeypatch):
        from pathlib import Path

        from kiro_crew.apps.dependency_ledger import _ledger_path

        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["some-mcp"]))
        initial = await resolve_dependencies("app-a", deps)
        assert initial.installed == ["capability/mcp/some-mcp"]
        path = _ledger_path()
        before = path.read_bytes()
        real_read_text = Path.read_text

        def read_text(self, *args, **kwargs):
            if self == path:
                raise PermissionError("Permission denied")
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        result = await resolve_dependencies("app-b", deps)

        assert mgr.calls == [("install_mcp", "some-mcp")]
        assert result.failed == ["capability/mcp/some-mcp"]
        assert result.installed == []
        assert path.read_bytes() == before

    async def test_unavailable_manager_records_failure_not_crash(self, fake_manager):
        """The public edition has no capability manager: the app still installs,
        but the unmet dep must be reported rather than silently 'succeeding'."""
        fake_manager(available=False)
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["some-mcp"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.failed == ["capability/mcp/some-mcp"]
        assert result.installed == []

    async def test_failed_op_is_recorded(self, fake_manager):
        fake_manager(ok=False)
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["some-mcp"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.failed == ["capability/mcp/some-mcp"]

    async def test_agents_have_no_install_op(self, fake_manager):
        """``agents`` is declarable but the seam exposes no install op — it must
        report as unresolved instead of being dropped on the floor."""
        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(agents=["SomePkg"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.failed == ["capability/agents/SomePkg"]
        assert mgr.calls == []

    async def test_no_seam_probe_when_nothing_to_install(self, monkeypatch):
        """Commands-only manifests must not touch the capability seam at all."""
        probed = []
        monkeypatch.setattr(
            "kiro_crew.apps.dependencies._capability_manager",
            lambda: probed.append(1) or None,
        )
        await resolve_dependencies("test-app", Dependencies(commands=["sh"]))
        assert probed == []

    async def test_clean_dependencies_uninstalls_through_seam(self, fake_manager):
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app",
            [{"id": "capability/mcp/some-mcp", "type": "capability.mcp"}],
        )
        assert mgr.calls == [("uninstall_mcp", "some-mcp")]
        assert cleaned == ["capability/mcp/some-mcp"]

    async def test_clean_dependencies_accepts_legacy_type(self, fake_manager):
        """A ledger row written before the rename still carries ``aim.mcp``; its
        cleanup must still dispatch, or the dep leaks forever."""
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/old", "type": "aim.mcp"}],
        )
        assert mgr.calls == [("uninstall_mcp", "old")]
        assert cleaned == ["capability/mcp/old"]

    async def test_clean_skips_unknown_type(self, fake_manager):
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/bogus/x", "type": "capability.bogus"}],
        )
        assert mgr.calls == []
        assert cleaned == []


class TestDeprecatedManifestAlias:
    def test_aim_alias_still_loads(self):
        """Manifests authored against the pre-rename schema must keep working."""
        deps = Dependencies.from_dict({"aim": {"mcp": ["legacy-mcp"]}})
        assert deps.capabilities.mcp == ["legacy-mcp"]

    def test_alias_is_not_re_emitted(self):
        """Round-tripping migrates the manifest to the canonical key."""
        d = Dependencies.from_dict({"aim": {"mcp": ["legacy-mcp"]}}).to_dict()
        assert "aim" not in d
        assert d["capabilities"] == {"mcp": ["legacy-mcp"]}

    def test_canonical_key_wins_over_alias(self):
        deps = Dependencies.from_dict({
            "capabilities": {"mcp": ["new"]}, "aim": {"mcp": ["old"]},
        })
        assert deps.capabilities.mcp == ["new"]


class TestCapabilityManagerAccessor:
    """Covers the REAL ``_capability_manager()`` body (the seam read itself).

    The seam-resolution tests above replace this accessor wholesale, so without
    these the ``current_context()`` read, the ``available()`` gate, and both
    fail-closed handlers would have no coverage at all — dropping the
    ``available()`` gate entirely would still leave that suite green.
    """

    def test_reads_context_and_preserves_bound(self, monkeypatch):
        """Returns the context-provided manager as-is, so the
        ``BoundedCapabilityManager`` timeout wrapper applied at context
        composition is inherited rather than stripped."""
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context
        from kiro_crew.platform.capability_bound import BoundedCapabilityManager

        class _Inner:
            def available(self) -> bool:
                return True

        sentinel = BoundedCapabilityManager(_Inner())

        class _Ctx:
            capability_manager = sentinel

        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx())
        assert deps_mod._capability_manager() is sentinel

    def test_unavailable_manager_yields_none(self, monkeypatch):
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context

        class _Unavailable:
            def available(self) -> bool:
                return False

        class _Ctx:
            capability_manager = _Unavailable()

        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx())
        assert deps_mod._capability_manager() is None

    def test_context_lookup_failure_fails_closed(self, monkeypatch):
        """A broken context must degrade to "unavailable", never propagate."""
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context

        def _boom():
            raise RuntimeError("no context")

        monkeypatch.setattr(platform_context, "current_context", _boom)
        assert deps_mod._capability_manager() is None

    def test_available_probe_raising_fails_closed(self, monkeypatch):
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context

        class _Raising:
            def available(self) -> bool:
                raise RuntimeError("probe exploded")

        class _Ctx:
            capability_manager = _Raising()

        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx())
        assert deps_mod._capability_manager() is None


@pytest.mark.asyncio
class TestCleanDependenciesFailurePaths:
    """``clean_dependencies``' failure branches — the resolve side has these
    covered, the cleanup side had none."""

    async def test_unavailable_manager_cleans_nothing(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.apps.dependencies._capability_manager", lambda: None)
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/x", "type": "capability.mcp"}],
        )
        assert cleaned == []

    async def test_failed_uninstall_is_not_reported_clean(self, fake_manager):
        fake_manager(ok=False)
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/x", "type": "capability.mcp"}],
        )
        assert cleaned == []

    async def test_raising_op_is_swallowed(self, monkeypatch):
        class _Exploding(_FakeManager):
            async def uninstall_mcp(self, server_id: str):
                raise RuntimeError("boom")

        mgr = _Exploding()
        monkeypatch.setattr("kiro_crew.apps.dependencies._capability_manager", lambda: mgr)
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/x", "type": "capability.mcp"}],
        )
        assert cleaned == []

    async def test_skill_uninstall_dispatches(self, fake_manager):
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/skills/Pkg", "type": "capability.skills"}],
        )
        assert mgr.calls == [("uninstall_skill", "Pkg")]
        assert cleaned == ["capability/skills/Pkg"]

    async def test_blank_id_is_skipped(self, fake_manager):
        mgr = fake_manager()
        assert await clean_dependencies("test-app", [{"id": "", "type": "capability.mcp"}]) == []
        assert mgr.calls == []


@pytest.mark.asyncio
class TestLedgerWritesOffLoop:
    """The ledger write takes a blocking file lock and rewrites the file, so it
    must not run on the event loop thread, the same as the uninstall preview's
    ledger read in ``routes_uninstall.py``."""

    @staticmethod
    def _record_thread(monkeypatch, name: str) -> list[int]:
        """Wrap the real ledger writer so the call still lands in the ledger."""
        from kiro_crew.apps import dependencies as deps_mod

        real = getattr(deps_mod, name)
        threads: list[int] = []

        def _spy(*args, **kwargs):
            threads.append(threading.get_ident())
            return real(*args, **kwargs)

        monkeypatch.setattr(deps_mod, name, _spy)
        return threads

    async def test_install_records_ledger_off_loop(self, fake_manager, monkeypatch):
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        threads = self._record_thread(monkeypatch, "record_install")
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["m"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.installed == ["capability/mcp/m"]
        assert get_entry("capability/mcp/m") is not None
        assert len(threads) == 1
        assert threads[0] != threading.get_ident()

    async def test_uninstall_records_ledger_off_loop(self, fake_manager, monkeypatch):
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["m"]))
        await resolve_dependencies("test-app", deps)
        threads = self._record_thread(monkeypatch, "record_uninstall")
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/m", "type": "capability.mcp"}],
        )
        assert cleaned == ["capability/mcp/m"]
        assert get_entry("capability/mcp/m") is None
        assert len(threads) == 1
        assert threads[0] != threading.get_ident()


@pytest.mark.asyncio
class TestLedgerTypeRecorded:
    async def test_install_records_canonical_type(self, fake_manager):
        """Pins the ledger ``type`` string written on install — nothing else
        asserted it, so a wrong type could be written undetected."""
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["m"], skills=["s"]))
        await resolve_dependencies("test-app", deps)
        mcp_entry = get_entry("capability/mcp/m")
        skill_entry = get_entry("capability/skills/s")
        assert mcp_entry is not None and mcp_entry.type == "capability.mcp"
        assert skill_entry is not None and skill_entry.type == "capability.skills"


class _Host(_FakeManager):
    """A manager that remembers what is installed."""

    def __init__(self, *ids: str) -> None:
        super().__init__()
        self.mcp, self.skills = set(ids), set(ids)

    async def list_mcp(self) -> list[dict]:
        return [{"server_id": i, "name": i} for i in sorted(self.mcp)]

    async def list_skills(self) -> list[dict]:
        return [{"key": i, "name": i} for i in sorted(self.skills)]

    async def install_mcp(self, server_id: str):
        self.mcp.add(server_id)
        return await super().install_mcp(server_id)

    async def install_skill(self, package: str):
        self.skills.add(package)
        return await super().install_skill(package)

    async def uninstall_mcp(self, server_id: str):
        self.mcp.discard(server_id)
        return await super().uninstall_mcp(server_id)

    async def uninstall_skill(self, package: str):
        self.skills.discard(package)
        return await super().uninstall_skill(package)


def _row(dep_id: str, kind: str = "mcp") -> dict | None:
    return _read_ledger().get(f"capability/{kind}/{dep_id}")


def _older_build_records(dep_id: str, app: str, kind: str = "mcp") -> None:
    """Without *preexisting*, the write is the one a build that lacks the field makes."""
    record_install(f"capability/{kind}/{dep_id}", app, f"capability.{kind}")


async def _install(app: str, *ids: str, kind: str = "mcp") -> DependencyResult:
    deps = CapabilityDependencies(**{kind: list(ids)})
    return await resolve_dependencies(app, Dependencies(capabilities=deps))


def _release(app: str, *ids: str, kind: str = "mcp", keep: tuple[str, ...] = ()) -> list[dict]:
    """The ledger half of an uninstall; returns what is left for the manager to remove."""
    keys = [f"capability/{kind}/{i}" for i in ids]
    kept = [f"capability/{kind}/{i}" for i in keep]
    result = classify_and_clean_for_uninstall(app, keys, keep_specific=kept)
    return [dep for dep in result["removable"] if dep["id"] not in kept]


async def _uninstall(app: str, *ids: str, kind: str = "mcp", keep: tuple[str, ...] = ()) -> None:
    await clean_dependencies(app, _release(app, *ids, kind=kind, keep=keep))


@pytest.fixture
def host(monkeypatch):
    def _make(*ids: str) -> _Host:
        mgr = _Host(*ids)
        monkeypatch.setattr("kiro_crew.apps.dependencies._capability_manager", lambda: mgr)
        return mgr

    return _make


@pytest.mark.asyncio
class TestDependencyOwnership:
    """An app's uninstall removes what apps installed, never what was there before."""

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    async def test_scoped_id_is_uninstalled_whole(self, host, kind):
        mgr = host("tools")
        await _install("a", "acme/tools", kind=kind)
        await _uninstall("a", "acme/tools", kind=kind)
        assert getattr(mgr, kind) == {"tools"}
        assert _row("acme/tools", kind) is None

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    @pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
    async def test_what_the_person_had_outlives_every_app(self, host, kind, dep_id):
        mgr = host(dep_id)
        assert (await _install("a", dep_id, kind=kind)).installed == [f"capability/{kind}/{dep_id}"]
        await _install("b", dep_id, kind=kind)
        await _uninstall("a", dep_id, kind=kind)
        await _uninstall("b", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id}
        assert _row(dep_id, kind) is None

    @pytest.mark.parametrize(
        "listing",
        [
            [{"server_id": "srv", "name": "Pretty"}],
            [{"name": "srv"}],
            [{"server_id": "srv-1", "name": "helper", "package": "srv"}],
            [{"server_id": " SRV "}],
            OSError("down"),
            {},
            [None],
            [{"server_id": 5}],
        ],
    )
    async def test_listed_by_any_id_or_unknown_is_left(self, host, monkeypatch, listing):
        mgr = host("srv")

        async def list_mcp():
            if isinstance(listing, Exception):
                raise listing
            return listing

        monkeypatch.setattr(mgr, "list_mcp", list_mcp)
        assert (await _install("a", "srv")).installed == ["capability/mcp/srv"]
        await _uninstall("a", "srv")
        assert mgr.mcp == {"srv"}

    async def test_an_apps_own_first_install_is_not_already_there(self, host):
        """Two ids that fold alike: installing the first lists the second."""
        mgr = host()
        await _install("a", "tools", "Tools")
        await _install("a", "tools", "Tools")  # enabling again keeps the answer
        assert _row("Tools")["preexisting"] is False
        await _uninstall("a", "tools", "Tools")
        assert mgr.mcp == set()

    async def test_reinstall_after_the_person_removed_it_is_the_apps(self, host):
        mgr = host("srv")
        await _install("b", "srv")
        mgr.mcp.clear()
        await _install("a", "srv")
        await _uninstall("a", "srv")
        assert mgr.mcp == {"srv"}
        await _uninstall("b", "srv")
        assert mgr.mcp == set()

    async def test_kept_dependency_is_the_persons_after_a_reinstall(self, host):
        mgr = host()
        await _install("a", "srv")
        await _uninstall("a", "srv", keep=("srv",))
        await _install("a", "srv")
        await _uninstall("a", "srv")
        assert mgr.mcp == {"srv"}

    async def test_preview_agrees_with_uninstall(self, host):
        host("srv")
        await _install("a", "srv")
        preview = classify_for_uninstall("a", ["capability/mcp/srv"])
        assert preview["removable"] == []
        assert [d["reason"] for d in preview["userInstalled"]] == [
            "May have been installed before this app"
        ]


@pytest.mark.asyncio
class TestOwnershipAcrossBuilds:
    """A build without ``preexisting`` reads and writes the same ledger."""

    async def test_older_scoped_row_is_only_released(self, host):
        mgr = host("acme/tools", "tools")
        _older_build_records("acme/tools", "a")
        await _install("b", "acme/tools")
        await _uninstall("a", "acme/tools")
        await _uninstall("b", "acme/tools")
        assert mgr.mcp == {"acme/tools", "tools"}
        assert _row("acme/tools") is None

    async def test_older_unscoped_row_is_still_removed(self, host):
        mgr = host("srv")
        _older_build_records("srv", "a")
        await _install("a", "srv")
        await _uninstall("a", "srv")
        assert mgr.mcp == set()

    @pytest.mark.parametrize("already_there", [True, False])
    async def test_older_build_joining_keeps_the_answer(self, host, already_there):
        mgr = host(*(["srv"] if already_there else []))
        await _install("a", "srv")
        _older_build_records("srv", "b")
        await _uninstall("a", "srv")
        await _uninstall("b", "srv")
        assert mgr.mcp == ({"srv"} if already_there else set())

    async def test_older_scoped_agent_row_outlives_its_owner(self):
        _older_build_records("acme/helper", "a", kind="agents")
        assert [d["id"] for d in _release("a", "acme/helper", kind="agents")] == [
            "capability/agents/acme/helper"
        ]
        assert _row("acme/helper", "agents")["installedBy"] == []


@pytest.mark.asyncio
class TestOwnershipUnderConcurrency:
    async def test_two_owners_uninstalling_at_once_remove_it(self, host):
        mgr = host()
        await _install("a", "acme/tools")
        await _install("b", "acme/tools")
        removable = await asyncio.gather(
            *(asyncio.to_thread(_release, app, "acme/tools") for app in ("a", "b"))
        )
        assert sorted(len(deps) for deps in removable) == [0, 1]
        await asyncio.gather(*map(clean_dependencies, ("a", "b"), removable))
        assert mgr.mcp == set()
        assert mgr.calls.count(("uninstall_mcp", "acme/tools")) == 1

    @pytest.mark.parametrize("first,last", [("a", "b"), ("b", "a")])
    async def test_install_during_another_apps_install(self, host, monkeypatch, first, last):
        """B lists and records between A's install op and A's ledger write."""
        mgr = host()
        real_install = mgr.install_mcp

        async def install_then_b(server_id: str):
            result = await real_install(server_id)
            monkeypatch.setattr(mgr, "install_mcp", real_install)
            await _install("b", "srv")
            return result

        monkeypatch.setattr(mgr, "install_mcp", install_then_b)
        await _install("a", "srv")
        await _uninstall(first, "srv")
        assert mgr.mcp == {"srv"}
        await _uninstall(last, "srv")
        assert mgr.mcp == set()

    async def test_install_during_another_apps_uninstall_keeps_it(self, host):
        """B records after A's ledger half and before A's manager call."""
        mgr = host()
        await _install("a", "acme/tools")
        removable = _release("a", "acme/tools")
        await _install("b", "acme/tools")
        assert await clean_dependencies("a", removable) == []
        assert mgr.mcp == {"acme/tools"}
        assert _row("acme/tools")["installedBy"] == ["b"]

    async def test_unreadable_ledger_before_the_manager_call_keeps_it(self, host, monkeypatch):
        mgr = host()
        await _install("a", "srv")
        removable = _release("a", "srv")

        def unreadable(*_args, **_kwargs):
            raise PermissionError("Permission denied")

        monkeypatch.setattr("kiro_crew.apps.dependencies.get_entry", unreadable)
        assert await clean_dependencies("a", removable) == []
        assert mgr.mcp == {"srv"}
