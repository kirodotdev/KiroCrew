"""Tests for kiro_crew.apps.dependencies — dependency resolution."""
from __future__ import annotations

import asyncio
import contextvars
import sys
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew.apps import dependency_ledger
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

    async def test_ledger_lock_failure_reports_every_dependency_failed(
        self, fake_manager, monkeypatch
    ):
        from kiro_crew.apps import dependency_ledger

        def refuse(**kwargs):
            raise PermissionError("Permission denied")

        mgr = fake_manager()
        monkeypatch.setattr(dependency_ledger, "_locked_ledger", refuse)
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["one", "two"]))
        result = await resolve_dependencies("app-a", deps)
        assert mgr.calls == []
        assert result.failed == ["capability/mcp/one", "capability/mcp/two"]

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
    folded = [k.casefold() for k in kept]
    return [dep for dep in result["removable"] if dep["id"].casefold() not in folded]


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

    @pytest.mark.parametrize("first", ["theirs", "kept by name", "kept with all", "the app's"])
    async def test_a_skill_listed_apart_from_its_id_is_left(self, host, monkeypatch, first):
        """Its rows hold ``acme`` and ``tools``, never ``acme/tools``, so a listing without
        the id does not show that the skill was absent."""
        mgr = host(*(["acme/tools"] if first == "theirs" else []))

        async def list_skills():
            split = [i.split("/") for i in sorted(mgr.skills)]
            return [{"key": f"package/{n}", "name": n, "package": p} for p, n in split]

        monkeypatch.setattr(mgr, "list_skills", list_skills)
        if first.startswith("kept"):
            await _install("a", "acme/tools", kind="skills")
            await _keep("a", "acme/tools", first.removeprefix("kept with "), kind="skills")
        await _install("a", "acme/tools", kind="skills")
        await _uninstall("a", "acme/tools", kind="skills")
        assert mgr.skills == {"acme/tools"}

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    @pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
    async def test_another_app_may_spell_it_in_another_case(self, host, monkeypatch, kind, dep_id):
        """To a manager that ignores case, both apps use one server."""
        mgr = host()
        for op in ("install_mcp", "install_skill", "uninstall_mcp", "uninstall_skill"):
            real = getattr(mgr, op)
            monkeypatch.setattr(mgr, op, lambda i, real=real: real(i.lower()))
        await _install("a", dep_id, kind=kind)
        await _install("b", dep_id.upper(), kind=kind)
        preview = classify_for_uninstall("a", [f"capability/{kind}/{dep_id}"])
        assert [d["usedBy"] for d in preview["shared"]] == [["b"]]
        await _uninstall("a", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id}

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    @pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
    @pytest.mark.parametrize("order", ["ab", "ba"])
    async def test_the_persons_own_in_another_case_is_left(self, host, kind, dep_id, order):
        """A manager that tells the two apart keeps the person's; the app's may stay too."""
        mgr, spelled = host(), {"a": dep_id, "b": dep_id.upper()}
        await _install("a", dep_id, kind=kind)
        getattr(mgr, kind).add(spelled["b"])  # by the person, outside the dashboard
        await _install("b", spelled["b"], kind=kind)
        for app in order:
            await _uninstall(app, spelled[app], kind=kind)
        assert spelled["b"] in getattr(mgr, kind)
        assert _row(dep_id, kind) is None and _row(spelled["b"], kind) is None

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    @pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
    @pytest.mark.parametrize("still_declared", [True, False])
    async def test_a_row_in_another_case_removes_nothing(self, host, kind, dep_id, still_declared):
        """The app declares a spelling that it never installed, and the person has that one."""
        mgr, theirs = host(), dep_id.upper()
        await _install("a", dep_id, kind=kind)
        getattr(mgr, kind).add(theirs)  # by the person, outside the dashboard
        declared = [dep_id, theirs] if still_declared else [theirs]
        await _uninstall("a", *declared, kind=kind)
        assert getattr(mgr, kind) == ({theirs} if still_declared else {dep_id, theirs})

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    @pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
    @pytest.mark.parametrize("shared", [True, False])
    async def test_a_keep_counts_in_any_case(self, host, kind, dep_id, shared):
        """The app declares two spellings of one server, and the person keeps the second."""
        mgr, other = host(), dep_id.upper()
        await _install("a", dep_id, kind=kind)
        if shared:
            await _install("b", dep_id, kind=kind)
        await _uninstall("a", dep_id, other, kind=kind, keep=(other,))
        await _install("b", dep_id, kind=kind)
        await _uninstall("b", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id}

    async def test_release_counts_a_keep_in_any_case(self, host):
        from kiro_crew.apps.dependency_ledger import release_dependencies

        mgr = host()
        await _install("a", "srv")
        await _install("b", "srv")
        assert release_dependencies("a", ["capability/mcp/SRV"]) is None
        await _uninstall("b", "srv")
        assert mgr.mcp == {"srv"}

    async def test_a_new_install_in_another_case_leaves_the_answer(self, host):
        mgr = host("srv")
        await _install("a", "srv")
        mgr.mcp.clear()
        await _install("b", "SRV")
        mgr.mcp.add("srv")  # by the person again, outside the dashboard
        await _uninstall("b", "SRV")
        await _uninstall("a", "srv")
        assert "srv" in mgr.mcp

    async def test_enabling_again_keeps_the_answer(self, host):
        mgr = host()
        await _install("a", "srv")
        await _install("a", "srv")  # listed now, thanks to the app
        assert _row("srv")["preexisting"] is False
        await _uninstall("a", "srv")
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

    @pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
    async def test_a_repeated_id_leaves_the_other_apps_row(self, host, monkeypatch, dep_id):
        """An older build kept a row per spelling; to this manager both are one server."""
        mgr, other = host(), dep_id.upper()
        for op in ("install_mcp", "uninstall_mcp"):
            real = getattr(mgr, op)
            monkeypatch.setattr(mgr, op, lambda i, real=real: real(i.lower()))
        await _install("a", dep_id)
        rows = dependency_ledger._read_ledger()
        rows[f"capability/mcp/{other}"] = {"installedBy": ["b"], "type": "capability.mcp"}
        dependency_ledger._write_ledger_unlocked(rows)
        await _uninstall("a", dep_id, dep_id)
        assert mgr.mcp == {dep_id}
        assert _row(other)["installedBy"] == ["b"]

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
        """B starts between A's install op and A's ledger write, and waits for A."""
        mgr = host()
        b = _overlap(monkeypatch, mgr, "install_mcp", lambda: _install("b", "srv"))
        await _install("a", "srv")
        await b[0]
        await _uninstall(first, "srv")
        assert mgr.mcp == {"srv"}
        await _uninstall(last, "srv")
        assert mgr.mcp == set()

    async def test_uninstall_between_another_apps_install_and_its_record(self, host, monkeypatch):
        """A's cleanup waits for B to record its install, and then leaves the server."""
        mgr = host()
        await _install("a", "acme/tools")
        removable = _release("a", "acme/tools")
        clean = _overlap(
            monkeypatch, mgr, "install_mcp", lambda: clean_dependencies("a", removable)
        )
        await _install("b", "acme/tools")
        assert await clean[0] == []
        assert mgr.mcp == {"acme/tools"}
        assert _row("acme/tools")["installedBy"] == ["b"]

    async def test_install_while_the_manager_uninstalls_it(self, host, monkeypatch):
        """B waits for A's cleanup, so what it installs is there and is B's."""
        mgr = host()
        await _install("a", "acme/tools")
        b = _overlap(monkeypatch, mgr, "uninstall_mcp", lambda: _install("b", "acme/tools"))
        await _uninstall("a", "acme/tools")
        await b[0]
        assert mgr.mcp == {"acme/tools"}
        await _uninstall("b", "acme/tools")
        assert mgr.mcp == set()

    @pytest.mark.parametrize("kind", ["mcp", "skills"])
    async def test_installed_by_the_person_during_an_earlier_install(
        self, host, monkeypatch, kind
    ):
        mgr = host()

        async def person_installs():
            getattr(mgr, kind).add("acme/tools")

        _during(monkeypatch, mgr, f"install_{kind.removesuffix('s')}", person_installs)
        await _install("a", "first", "acme/tools", kind=kind)
        await _uninstall("a", "first", "acme/tools", kind=kind)
        assert getattr(mgr, kind) == {"acme/tools"}

    async def test_install_during_another_apps_uninstall_keeps_it(self, host):
        """B records after A's ledger half and before A's manager call."""
        mgr = host()
        await _install("a", "acme/tools")
        removable = _release("a", "acme/tools")
        await _install("b", "acme/tools")
        assert await clean_dependencies("a", removable) == []
        assert mgr.mcp == {"acme/tools"}
        assert _row("acme/tools")["installedBy"] == ["b"]

    @pytest.mark.parametrize("in_a_task", [False, True])
    async def test_a_manager_that_asks_for_the_same_dependency_is_refused(
        self, host, monkeypatch, caplog, in_a_task
    ):
        """It would wait for itself: refused at once and logged, and the server stays."""
        mgr = host()

        async def nested(step):
            await (asyncio.create_task(step) if in_a_task else step)

        inner = []

        async def install_again():
            inner.append(await _install("b", "Srv"))

        _during(monkeypatch, mgr, "install_mcp", lambda: nested(install_again()))
        assert (await asyncio.wait_for(_install("a", "srv"), 30)).failed == []
        assert inner[0].failed == ["capability/mcp/Srv"]
        assert "capability/mcp/Srv is already being installed" in caplog.text

        removable = _release("a", "srv")

        async def clean_again():
            inner.append(await clean_dependencies("a", removable))
            assert mgr.mcp == {"srv"}

        _during(monkeypatch, mgr, "uninstall_mcp", lambda: nested(clean_again()))
        assert await asyncio.wait_for(clean_dependencies("a", removable), 30) == [
            "capability/mcp/srv"
        ]
        assert inner[1] == []

    async def test_a_finished_install_leaves_no_lock(self, host):
        from kiro_crew.apps import dependencies as deps_mod

        host()
        await _install("a", "srv")
        assert "capability/mcp/srv" not in deps_mod._DEPENDENCY_LOCKS

    async def test_unreadable_ledger_before_the_manager_call_keeps_it(self, host, monkeypatch):
        mgr = host()
        await _install("a", "srv")
        removable = _release("a", "srv")

        def unreadable(*_args, **_kwargs):
            raise PermissionError("Permission denied")

        monkeypatch.setattr("kiro_crew.apps.dependencies.get_entry", unreadable)
        assert await clean_dependencies("a", removable) == []
        assert mgr.mcp == {"srv"}


async def _keep(app: str, dep_id: str, how: str, kind: str = "mcp") -> None:
    """Uninstall *app*, keeping *dep_id* by name or with everything else (``all`` is
    also what an uninstall with no gateway does)."""
    from kiro_crew.apps.dependency_ledger import release_dependencies

    if how == "all":
        assert release_dependencies(app) is None
    else:
        await _uninstall(app, dep_id, kind=kind, keep=(dep_id,))


def _during(monkeypatch, mgr: _Host, op: str, step) -> None:
    """Run *step* inside the next call of *op*, before its effect."""
    real = getattr(mgr, op)

    async def stepped(server_id: str):
        monkeypatch.setattr(mgr, op, real)
        await step()
        return await real(server_id)

    monkeypatch.setattr(mgr, op, stepped)


def _overlap(
    monkeypatch, mgr: _Host, op: str, start, *, before: bool = False
) -> list[asyncio.Task]:
    """Run *start* as far as it gets inside the next *op*: after an install's effect, or
    before an uninstall's or, with *before*, an install's."""
    tasks: list[asyncio.Task] = []
    real = getattr(mgr, op)

    async def inline(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    async def stepped(server_id: str):
        monkeypatch.setattr(mgr, op, real)
        result = await real(server_id) if op.startswith("install") and not before else None
        # Another request's task, so it does not inherit this one's context.
        tasks.append(asyncio.create_task(start(), context=contextvars.Context()))
        for _ in range(50):  # with to_thread inline, each step takes one loop pass
            await asyncio.sleep(0)
        return result or await real(server_id)

    monkeypatch.setattr(asyncio, "to_thread", inline)
    monkeypatch.setattr(mgr, op, stepped)
    return tasks


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["all", "named"])
@pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
class TestAKeptDependencyOutlivesEveryApp:
    async def test_kept_while_another_app_installs(self, host, monkeypatch, dep_id, how):
        """A lists before B installs, and records after B went and the person kept it."""
        mgr = host()

        async def b_comes_and_goes():
            await _install("b", dep_id)
            await _keep("b", dep_id, how)

        _during(monkeypatch, mgr, "install_mcp", b_comes_and_goes)
        await _install("a", "first", dep_id)
        await _uninstall("a", "first", dep_id)
        assert mgr.mcp == {dep_id}

    async def test_installed_before_and_kept_during_an_install(
        self, host, monkeypatch, dep_id, how
    ):
        mgr = host()
        await _install("b", dep_id)
        _during(monkeypatch, mgr, "install_mcp", lambda: _keep("b", dep_id, how))
        await _install("a", "first", dep_id)
        await _uninstall("a", "first", dep_id)
        assert mgr.mcp == {dep_id}

    async def test_a_later_owner_does_not_undo_the_keep(self, host, monkeypatch, dep_id, how):
        """C joins and leaves the kept row before A records."""
        mgr = host()

        async def b_then_c():
            await _install("b", dep_id)
            await _keep("b", dep_id, how)
            await _install("c", dep_id)
            await _uninstall("c", dep_id)

        _during(monkeypatch, mgr, "install_mcp", b_then_c)
        await _install("a", "first", dep_id)
        await _uninstall("a", "first", dep_id)
        assert mgr.mcp == {dep_id}

    async def test_a_keep_ends_when_an_app_installs_it_again(self, host, dep_id, how):
        """The person removes what they kept, A installs it, and an update of A drops it."""
        from kiro_crew.apps.dependency_ledger import release_dependencies

        mgr = host()
        await _install("a", dep_id)
        await _keep("a", dep_id, how)
        mgr.mcp.clear()
        await _install("a", dep_id)
        assert release_dependencies("a", []) is None
        mgr.mcp = {dep_id}  # the person's own
        await _install("b", dep_id)
        await _uninstall("b", dep_id)
        assert mgr.mcp == {dep_id}

    async def test_kept_while_another_app_is_cleaned_up(self, host, monkeypatch, dep_id, how):
        """B installs and goes after A's ledger half, while A removes an earlier one."""
        mgr = host()
        await _install("a", "first", dep_id)

        async def b_comes_and_goes():
            await _install("b", dep_id)
            await _keep("b", dep_id, how)

        _during(monkeypatch, mgr, "uninstall_mcp", b_comes_and_goes)
        await _uninstall("a", "first", dep_id)
        assert mgr.mcp == {dep_id}

    async def test_removed_by_the_person_then_installed_by_an_app(self, host, dep_id, how):
        """The keep ended with the person's own removal: the app's install is the app's."""
        mgr = host()
        await _install("b", dep_id)
        await _keep("b", dep_id, how)
        mgr.mcp.discard(dep_id)
        await _install("a", dep_id)
        await _uninstall("a", dep_id)
        assert mgr.mcp == set()


async def _dashboard_uninstall(monkeypatch, kind: str, dep_id: str) -> None:
    """The person removes *dep_id* through the real handler, after ``_dashboard_install``."""
    from kiro_crew.dashboard.handlers import agents, mcp

    monkeypatch.setattr(mcp, "_sync_mcp_to_agent", lambda name, enabled, remove=False: None)
    request = MagicMock(app={"state": MagicMock()})
    request.json = AsyncMock(return_value={"server_id": dep_id, "package": dep_id})
    response = await getattr(agents, f"api_capability_{kind}_uninstall")(request)
    assert response.status == 200, response.text


async def _dashboard_install(
    monkeypatch, mgr: _Host, route: str, dep_id: str, status: int = 200
) -> str:
    """The person installs *dep_id* themselves, through the real dashboard handler."""
    from kiro_crew.dashboard import agent_folders
    from kiro_crew.dashboard.handlers import _shared, agents, mcp, mcp_discover

    for module in (_shared, agents):
        monkeypatch.setattr(module, "_capability_manager", lambda: mgr)
    monkeypatch.setattr(agents, "_require_owner", AsyncMock(return_value=None))
    monkeypatch.setattr(agents, "rebuild_agent_spec", lambda reason: True)
    monkeypatch.setattr(mcp, "_agent_home_not_owned", lambda name: None)
    monkeypatch.setattr(mcp, "_sync_mcp_to_agent", lambda name, enabled: None)
    monkeypatch.setattr(mcp, "_mark_live_sessions", lambda request: None)
    monkeypatch.setattr(agent_folders, "announce_written", AsyncMock())
    monkeypatch.setattr(mcp_discover, "_get_registry", MagicMock)
    monkeypatch.setattr(mcp_discover, "sel", MagicMock())
    request = MagicMock(app={"state": MagicMock()})
    request.json = AsyncMock(return_value={"server_id": dep_id, "package": dep_id})
    if route == "discover":
        response = await mcp_discover._install_via_capability(request, dep_id)
    else:
        response = await getattr(agents, f"api_capability_{route}_install")(request)
    assert response.status == status, response.text
    return response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["mcp", "discover", "skills"])
@pytest.mark.parametrize("dep_id", ["srv", "acme/tools"])
class TestInstalledFromTheDashboard:
    """What the person installs from the dashboard is theirs, whatever an app did first."""

    async def test_in_place_of_the_apps_copy(self, host, monkeypatch, route, dep_id):
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        await _install("a", dep_id, kind=kind)
        getattr(mgr, kind).clear()
        await _dashboard_install(monkeypatch, mgr, route, dep_id)
        await _uninstall("a", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id}

    async def test_under_another_case(self, host, monkeypatch, route, dep_id):
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        await _install("a", dep_id, kind=kind)
        await _dashboard_install(monkeypatch, mgr, route, dep_id.upper())
        await _uninstall("a", dep_id, kind=kind)
        assert dep_id in getattr(mgr, kind)

    @pytest.mark.parametrize("spelled", [str, str.upper])
    async def test_while_the_app_is_cleaned_up(self, host, monkeypatch, route, dep_id, spelled):
        """The ledger let go of it, and an earlier dependency is still being removed."""
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        await _install("a", "first", dep_id, kind=kind)
        op = "uninstall_skill" if kind == "skills" else "uninstall_mcp"
        theirs = spelled(dep_id)
        _during(
            monkeypatch, mgr, op, lambda: _dashboard_install(monkeypatch, mgr, route, theirs)
        )
        await _uninstall("a", "first", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id, theirs}  # one server, to a manager that folds case

    async def test_while_an_app_installs_it(self, host, monkeypatch, route, dep_id):
        """The app listed before the person's install and records after it."""
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        op = "install_skill" if kind == "skills" else "install_mcp"
        theirs = _overlap(
            monkeypatch, mgr, op, lambda: _dashboard_install(monkeypatch, mgr, route, dep_id)
        )
        await _install("a", dep_id, kind=kind)
        await asyncio.gather(*theirs)
        await _uninstall("a", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id}

    async def test_removed_again_then_installed_by_an_app(self, host, monkeypatch, route, dep_id):
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        await _dashboard_install(monkeypatch, mgr, route, dep_id)
        getattr(mgr, kind).clear()
        await _install("a", dep_id, kind=kind)
        await _uninstall("a", dep_id, kind=kind)
        assert getattr(mgr, kind) == set()

    async def test_not_recorded_is_an_error_until_tried_again(
        self, host, monkeypatch, route, dep_id
    ):
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        await _install("a", dep_id, kind=kind)
        with monkeypatch.context() as full:
            full.setattr(
                "kiro_crew.apps.dependency_ledger._write_ledger_unlocked",
                MagicMock(side_effect=OSError("disk full")),
            )
            said = await _dashboard_install(monkeypatch, mgr, route, dep_id, status=500)
        assert "is installed, but" in said and "try again" in said.lower()
        await _dashboard_install(monkeypatch, mgr, route, dep_id)
        await _uninstall("a", dep_id, kind=kind)
        assert getattr(mgr, kind) == {dep_id}

    @pytest.mark.parametrize("another_app", [True, False])
    async def test_removed_there_again(self, host, monkeypatch, route, dep_id, another_app):
        """The mark goes with the dependency; a row that an app is on stays for it."""
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        if another_app:
            await _install("a", dep_id, kind=kind)
        await _dashboard_install(monkeypatch, mgr, route, dep_id)
        await _dashboard_uninstall(monkeypatch, kind, dep_id)
        assert getattr(mgr, kind) == set()
        assert (_row(dep_id, kind) or {}).get("installedBy") == (["a"] if another_app else None)

    async def test_removed_there_while_an_app_installs_it(self, host, monkeypatch, route, dep_id):
        """The app has listed the person's own and not yet installed; the removal waits."""
        mgr, kind = host(dep_id), "skills" if route == "skills" else "mcp"
        op = "install_skill" if kind == "skills" else "install_mcp"
        await _dashboard_install(monkeypatch, mgr, route, dep_id)
        theirs = _overlap(
            monkeypatch,
            mgr,
            op,
            lambda: _dashboard_uninstall(monkeypatch, kind, dep_id),
            before=True,
        )
        await _install("a", dep_id, kind=kind)
        await asyncio.gather(*theirs)
        assert getattr(mgr, kind) == set()

    async def test_removed_there_with_an_unwritable_ledger(self, host, monkeypatch, route, dep_id):
        mgr, kind = host(), "skills" if route == "skills" else "mcp"
        await _dashboard_install(monkeypatch, mgr, route, dep_id)
        monkeypatch.setattr(
            "kiro_crew.apps.dependency_ledger._write_ledger_unlocked",
            MagicMock(side_effect=OSError("disk full")),
        )
        await _dashboard_uninstall(monkeypatch, kind, dep_id)
        assert getattr(mgr, kind) == set()
