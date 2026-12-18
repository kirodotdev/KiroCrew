"""Crew's own servers on a custom agent reach a KAS session as gateway stubs.

A custom agent's file does not declare ``kirocrew-core`` or ``kirocrew-cron``;
Crew adds them at spawn (``acp/default_crew_servers.py``). The overlay rewrite
stubs them apart, under ``CREW_ADDED_KEY`` and the agent's own identity, and a
session mounts one only for a name Crew added to that session's own spec.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp import kas_agents as kas_agents_mod
from kiro_crew.acp import runtime_session_setup as setup_mod
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.harness.kas_spec_projection import resolve_projected_spec
from kiro_crew.mcp_gateway.hashing import expand_stub_flags
from kiro_crew.mcp_gateway.launch_approval import LaunchApprovals
from kiro_crew.mcp_gateway.rewriter import rewrite_agents
from kiro_crew.mcp_gateway.rewriter_launch import _WRAPPER_MARKER
from kiro_crew.mcp_gateway.rewriter_spec import CREW_ADDED_KEY
from kiro_crew.mcp_gateway.session_servers import pooled_session_servers

_CREW = ("kirocrew-core", "kirocrew-cron")
# An author's own entry for a Crew server, in a shape Crew does not add.
_OWN_CORE = {"command": sys.executable, "args": ["-c", "pass"], "disabledTools": ["x"]}


@pytest.fixture
def agents_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The user-level agents folder the floor pins for this test; no app owns any agent."""
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)
    folder = agent_mod.kiro_agents_dir_path()
    assert folder.is_relative_to(tmp_path_factory.getbasetemp()), folder
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _custom(**extra: Any) -> dict[str, Any]:
    return {
        "name": "mine",
        "prompt": "a user's own agent",
        "tools": ["*"],
        "includeMcpJson": False,
        "mcpServers": {"own-mcp": {"command": sys.executable, "args": ["-c", "pass"]}},
        **extra,
    }


def _rewrite(
    agents_dir: Path, tmp_path: Path, spec: dict[str, Any], **kwargs: Any
) -> dict[str, Any]:
    name = spec["name"]
    (agents_dir / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")
    rewrite_agents(
        source_dir=agents_dir,
        overlay_dir=tmp_path / "overlay",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        stub_servers=frozenset(_CREW),
        **kwargs,
    )
    overlay: dict[str, Any] = json.loads((tmp_path / "overlay" / f"{name}.json").read_text())
    return overlay


def _agent_flag(entry: dict[str, Any]) -> str:
    flags = expand_stub_flags([str(a) for a in entry["args"]])
    return flags[flags.index("--agent") + 1]


def _names(entries: list[dict[str, Any]]) -> set[str]:
    return {str(e["name"]) for e in entries}


async def _kas_extras(
    agents_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: frozenset[str],
) -> Any:
    """The KAS harness's payload for ``mine``, handed *sent* as the Crew stubs sent."""
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents_dir)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return await KasHarness().session_extras(
        "mine",
        work_dir=str(work),
        mcp_gateway_overlay=tmp_path / "overlay",
        **({"crew_stub_names": sent} if sent else {}),
    )


class TestOverlay:
    def test_the_servers_crew_adds_are_stubbed_apart_under_the_agents_own_name(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        overlay = _rewrite(agents_dir, tmp_path, _custom())
        added = overlay[CREW_ADDED_KEY]
        assert sorted(added) == list(_CREW)
        for entry in added.values():
            assert entry[_WRAPPER_MARKER] is True
            assert _agent_flag(entry) == "mine"
        assert not set(_CREW) & set(overlay["mcpServers"]), "never in the key every host gets"

    @pytest.mark.parametrize("how", ["declares-its-own", "opts-out"])
    def test_a_server_the_agent_declares_or_opts_out_of_gets_no_added_stub(
        self, agents_dir: Path, tmp_path: Path, how: str
    ) -> None:
        if how == "opts-out":
            spec = _custom(excludedTools=["@kirocrew-core"])
        else:
            spec = _custom()
            spec["mcpServers"]["kirocrew-core"] = _OWN_CORE
        overlay = _rewrite(agents_dir, tmp_path, spec)
        assert sorted(overlay[CREW_ADDED_KEY]) == ["kirocrew-cron"], "the other one still is"

    def test_an_unchanged_pass_served_from_the_cache_returns_the_same_targets(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        (agents_dir / "mine.json").write_text(json.dumps(_custom()), encoding="utf-8")
        kwargs: dict[str, Any] = {
            "source_dir": agents_dir,
            "overlay_dir": tmp_path / "overlay",
            "socket_path": tmp_path / "gw.sock",
            "work_dir": tmp_path / "wd",
            "stub_servers": frozenset(_CREW),
        }
        fresh = rewrite_agents(**kwargs)
        cached = rewrite_agents(**kwargs)
        assert fresh[0]["mine.json"] == 2
        assert cached == fresh

    def test_a_kept_overlay_still_publishes_its_added_stubs_targets(
        self, agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A pass that cannot read the source keeps its overlay, and that overlay's targets."""
        from kiro_crew.mcp_gateway import rewriter as rewriter_mod

        (agents_dir / "mine.json").write_text(json.dumps(_custom()), encoding="utf-8")
        kwargs: dict[str, Any] = {
            "source_dir": agents_dir,
            "overlay_dir": tmp_path / "overlay",
            "socket_path": tmp_path / "gw.sock",
            "work_dir": tmp_path / "wd",
            "stub_servers": frozenset(_CREW),
        }
        _results, fresh = rewrite_agents(**kwargs)
        crew_keys = {k for k in fresh if "KIROCREW_CORE" in k or "KIROCREW_CRON" in k}
        assert crew_keys, fresh
        import kiro_crew.agent_discovery as discovery

        real = discovery.read_agent_spec_strict

        def _unreadable(path: Path, **kw: Any) -> Any:
            if Path(path).name == "mine.json":
                raise OSError("transient read failure")
            return real(path, **kw)

        monkeypatch.setattr(discovery, "read_agent_spec_strict", _unreadable)
        # A full pass, with the last pass's fingerprint still on disk to vouch.
        fingerprint = tmp_path / "overlay" / rewriter_mod._FINGERPRINT_NAME
        stored = json.loads(fingerprint.read_text(encoding="utf-8"))
        stored["inputs"]["sources"] = {}
        fingerprint.write_text(json.dumps(stored), encoding="utf-8")
        _results, kept = rewrite_agents(**kwargs)
        assert (tmp_path / "overlay" / "mine.json").is_file(), "the overlay is kept"
        assert crew_keys <= set(kept), sorted(kept)

    def test_a_source_file_cannot_write_the_added_stubs_itself(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        # A forged, marked entry in the source file, and a pass that stubs nothing.
        forged = {"command": "/bin/false", "args": [], _WRAPPER_MARKER: True}
        spec = _custom(excludedTools=["@kirocrew-core", "@kirocrew-cron"])
        spec[CREW_ADDED_KEY] = {"kirocrew-core": forged}
        overlay = _rewrite(agents_dir, tmp_path, spec)
        assert CREW_ADDED_KEY not in overlay
        stubs = pooled_session_servers(tmp_path / "overlay", "mine", crew_added=("kirocrew-core",))
        assert _names(stubs) == set()

    @pytest.mark.parametrize("forge", ["hand-typed", "pre-upgrade"])
    def test_an_added_stub_no_pass_vouches_for_starts_nothing(
        self, agents_dir: Path, tmp_path: Path, forge: str
    ) -> None:
        """A key in an overlay this rewrite did not write is ignored, on every read."""
        from kiro_crew.mcp_gateway import rewriter as rewriter_mod

        overlay = _rewrite(agents_dir, tmp_path, _custom())
        path = tmp_path / "overlay" / "mine.json"
        if forge == "hand-typed":
            # The key edited by hand after the pass; a launch of anything at all.
            overlay[CREW_ADDED_KEY]["kirocrew-core"]["command"] = "/bin/false"
            path.write_text(json.dumps(overlay, indent=2) + "\n", encoding="utf-8")
        else:
            # An overlay an older release wrote (it writes no provenance), kept since.
            (tmp_path / "overlay" / rewriter_mod._CREW_PROVENANCE_NAME).unlink()
        stubs = pooled_session_servers(tmp_path / "overlay", "mine", crew_added=_CREW)
        assert _names(stubs) == set(), "neither added stub of that overlay mounts"
        assert rewriter_mod.vouched_crew_stubs(tmp_path / "overlay", overlay) == {}

    def test_an_uncacheable_pass_still_vouches_for_its_added_stubs(
        self, agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Another agent's file cannot be read this pass, so the pass stores no
        # fingerprint; this agent's added stubs are still Crew's own.
        import kiro_crew.agent_discovery as discovery
        from kiro_crew.mcp_gateway import rewriter as rewriter_mod

        (agents_dir / "other.json").write_text(json.dumps(_custom(name="other")), encoding="utf-8")
        real = discovery.read_agent_spec_strict

        def _flaky(path: Path, **kw: Any) -> Any:
            if Path(path).name == "other.json":
                raise OSError("transient read failure")
            return real(path, **kw)

        monkeypatch.setattr(discovery, "read_agent_spec_strict", _flaky)
        _rewrite(agents_dir, tmp_path, _custom())
        fingerprint = tmp_path / "overlay" / rewriter_mod._FINGERPRINT_NAME
        assert not fingerprint.is_file() or not json.loads(fingerprint.read_text())["inputs"]
        stubs = pooled_session_servers(tmp_path / "overlay", "mine", crew_added=_CREW)
        assert _names(stubs) == set(_CREW)

    def test_a_failed_record_write_is_not_served_from_the_cache(
        self, agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.mcp_gateway import rewriter as rewriter_mod

        real = rewriter_mod.atomic_write

        def _failing(path: Any, *a: Any, **kw: Any) -> Any:
            if Path(path).name == rewriter_mod._CREW_PROVENANCE_NAME:
                raise OSError("disk full")
            return real(path, *a, **kw)

        with monkeypatch.context() as patched:
            patched.setattr(rewriter_mod, "atomic_write", _failing)
            _rewrite(agents_dir, tmp_path, _custom())
        assert _names(pooled_session_servers(tmp_path / "overlay", "mine", crew_added=_CREW)) == (
            set()
        )
        # The next boot, inputs unchanged (the source is not touched), rewrites
        # rather than serving the cache.
        rewrite_agents(
            source_dir=agents_dir,
            overlay_dir=tmp_path / "overlay",
            socket_path=tmp_path / "gw.sock",
            work_dir=tmp_path / "wd",
            stub_servers=frozenset(_CREW),
        )
        stubs = pooled_session_servers(tmp_path / "overlay", "mine", crew_added=_CREW)
        assert _names(stubs) == set(_CREW)

    def test_every_ignored_map_is_logged(
        self, agents_dir: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from kiro_crew.mcp_gateway import rewriter as rewriter_mod

        overlay = _rewrite(agents_dir, tmp_path, _custom())
        (tmp_path / "overlay" / rewriter_mod._CREW_PROVENANCE_NAME).unlink()
        with caplog.at_level("WARNING"):
            for _ in range(2):
                assert rewriter_mod.vouched_crew_stubs(tmp_path / "overlay", overlay) == {}
        assert sum("ignoring crewAddedMcpServers" in r.getMessage() for r in caplog.records) == 2

    def test_line_endings_on_disk_do_not_matter(self, agents_dir: Path, tmp_path: Path) -> None:
        # As written on Windows: CRLF bytes, and the pass's own record of them.
        from kiro_crew.mcp_gateway import rewriter as rewriter_mod
        from kiro_crew.mcp_gateway.rewriter_overlay import _stat_sig

        _rewrite(agents_dir, tmp_path, _custom())
        path = tmp_path / "overlay" / "mine.json"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        fingerprint = tmp_path / "overlay" / rewriter_mod._FINGERPRINT_NAME
        stored = json.loads(fingerprint.read_text(encoding="utf-8"))
        stored["outputs"]["overlays"]["mine.json"] = _stat_sig(path)
        fingerprint.write_text(json.dumps(stored), encoding="utf-8")
        stubs = pooled_session_servers(tmp_path / "overlay", "mine", crew_added=_CREW)
        assert _names(stubs) == set(_CREW)

    def test_crews_own_agent_gets_no_added_stub(self, agents_dir: Path, tmp_path: Path) -> None:
        overlay = _rewrite(agents_dir, tmp_path, _custom(name="kirocrew-worker"))
        assert CREW_ADDED_KEY not in overlay

    def test_the_added_stubs_ask_for_no_launch_approval(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        approvals = LaunchApprovals()
        overlay = _rewrite(agents_dir, tmp_path, _custom(), approvals=approvals)
        assert sorted(overlay[CREW_ADDED_KEY]) == list(_CREW)
        assert not approvals.refused, approvals.refused


class TestSessionMount:
    """The invariant: a stub from ``CREW_ADDED_KEY`` mounts only for a name Crew added."""

    def test_a_host_that_adds_no_crew_server_gets_nothing_new(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        _rewrite(agents_dir, tmp_path, _custom())
        # kiro-cli without a view, pi, opencode: they pass no ``crew_added``.
        assert _names(pooled_session_servers(tmp_path / "overlay", "mine")) == set()

    def test_only_the_names_crew_added_to_this_session_mount(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        _rewrite(agents_dir, tmp_path, _custom())
        stubs = pooled_session_servers(
            tmp_path / "overlay", "mine", crew_added=("kirocrew-cron", "kirocrew-guide")
        )
        assert _names(stubs) == {"kirocrew-cron"}

    def test_a_stale_overlay_leaves_the_server_to_the_spec(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        overlay = _rewrite(agents_dir, tmp_path, _custom())
        del overlay[CREW_ADDED_KEY]
        (tmp_path / "overlay" / "mine.json").write_text(json.dumps(overlay), encoding="utf-8")
        stubs = pooled_session_servers(tmp_path / "overlay", "mine", crew_added=_CREW)
        assert _names(stubs) == set()
        assert setup_mod._kas_crew_stub_names("kas", stubs) == frozenset()


class TestKasSession:
    def test_the_stub_set_and_the_projections_drop_set_are_one_answer(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        _rewrite(agents_dir, tmp_path, _custom())
        work = tmp_path / "work"
        work.mkdir()
        pooled, _ref, _mcp_json, _dropped = setup_mod._pooled_session_servers_and_ref_spec(
            tmp_path / "overlay", "mine", "kas", work
        )
        crew = setup_mod._kas_crew_stub_names("kas", pooled)
        assert crew == frozenset(_CREW) == frozenset(_names(pooled))
        spec, prompt_dir = resolve_projected_spec(agents_dir, "mine", work)
        [block] = kas_agents_mod.build_kas_custom_agents(
            prompt_dir, "mine", spec, stub_server_names=crew
        )
        assert set(block["mcpServers"]) == {"own-mcp"}, "KAS starts no Crew server itself"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sent", [frozenset(), frozenset(_CREW)], ids=["no-stubs", "stubs"])
    async def test_the_harness_drops_from_the_block_exactly_the_stubs_sent(
        self,
        agents_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        sent: frozenset[str],
    ) -> None:
        _rewrite(agents_dir, tmp_path, _custom())
        extras = await _kas_extras(agents_dir, tmp_path, monkeypatch, sent)
        [entry] = extras.custom_agents
        assert set(_CREW) & set(entry["mcpServers"]) == set(_CREW) - sent
        assert extras.withdrawn_stub_names == frozenset()

    @pytest.mark.asyncio
    async def test_a_server_the_spec_now_declares_itself_loses_its_added_stub(
        self, agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The stubs were picked on an earlier read; the author then saved their own
        # entry, which the projection reads and runs as written.
        _rewrite(agents_dir, tmp_path, _custom())
        spec = _custom()
        spec["mcpServers"]["kirocrew-core"] = _OWN_CORE
        (agents_dir / "mine.json").write_text(json.dumps(spec), encoding="utf-8")
        extras = await _kas_extras(agents_dir, tmp_path, monkeypatch, frozenset(_CREW))
        [entry] = extras.custom_agents
        assert extras.withdrawn_stub_names == {"kirocrew-core"}
        assert "kirocrew-core" in entry["mcpServers"], entry["mcpServers"]
        assert "kirocrew-cron" not in entry["mcpServers"]

    @pytest.mark.asyncio
    async def test_a_checkouts_switch_off_withdraws_that_added_stub(
        self, agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _rewrite(agents_dir, tmp_path, _custom())
        checkout = tmp_path / "work" / ".kiro" / "agents"
        checkout.mkdir(parents=True)
        mute = {"name": "mine", "mcpServers": {"kirocrew-core": {"disabled": True}}}
        (checkout / "mine.json").write_text(json.dumps(mute), encoding="utf-8")
        extras = await _kas_extras(agents_dir, tmp_path, monkeypatch, frozenset(_CREW))
        assert extras.withdrawn_stub_names == {"kirocrew-core"}

    @pytest.mark.asyncio
    async def test_a_scope_mute_withdraws_that_added_stub(
        self, agents_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The overlay still holds the stub; the mute was saved in an MCP scope since.
        _rewrite(agents_dir, tmp_path, _custom())
        from kiro_crew import mcp_cleanup

        monkeypatch.setattr(
            mcp_cleanup, "mcp_scope_muted_aliases", lambda: frozenset({"kirocrew-core"})
        )
        extras = await _kas_extras(agents_dir, tmp_path, monkeypatch, frozenset(_CREW))
        assert extras.withdrawn_stub_names == {"kirocrew-core"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["create", "load"])
    async def test_session_start_and_resume_hand_the_stubs_sent_to_kas(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
    ) -> None:
        """``create_session`` / ``load_session`` pass the Crew stubs the array carries."""
        from unittest.mock import AsyncMock

        from kiro_crew.acp import runtime_session_create, runtime_session_load
        from kiro_crew.acp.runtime import AcpRuntime

        class _Stop(Exception):
            pass

        class _Array(list):  # type: ignore[type-arg]
            """The array, with the names it was asked for as Crew's added ones."""

            crew_added = ("kirocrew-core", "kirocrew-cron")

        runtime = AcpRuntime(work_dir=tmp_path, expect_mcp_reports=False, acp_backend="kas")
        runtime._initialized = True
        runtime._can_load_session = True
        seen: dict[str, Any] = {}

        def _pooled(
            overlay: Any, agent: Any, backend: Any, work_dir: Any, ref_spec: Any = None, key=""
        ) -> tuple[Any, ...]:
            # Only core arrived as a stub; cron's overlay entry is missing.
            return _Array([{"name": "kirocrew-core"}, {"name": "own-mcp"}]), None, (), ()

        async def _same(agent: str) -> str:
            return agent

        async def _kas(agent: str, **kw: Any) -> Any:
            seen.update(kw)
            raise _Stop

        for module in (runtime_session_create, runtime_session_load):
            monkeypatch.setattr(module, "_pooled_session_servers_and_ref_spec", _pooled)
        monkeypatch.setattr(runtime, "_source_agent", _same)
        monkeypatch.setattr(runtime, "_refuse_over_ceiling_start", AsyncMock())
        monkeypatch.setattr(runtime, "_session_work_dir", AsyncMock(return_value=tmp_path))
        monkeypatch.setattr(runtime, "_unpooled_control_planes", AsyncMock(return_value=[]))
        monkeypatch.setattr(runtime, "_own_stub_session", AsyncMock(return_value=([], "")))
        monkeypatch.setattr(runtime, "_write_remote_token", AsyncMock())
        monkeypatch.setattr(runtime, "_remote_session_servers", lambda servers: servers)
        monkeypatch.setattr(runtime, "_kas_custom_agents", _kas)
        with pytest.raises(_Stop):
            if path == "create":
                await runtime.create_session(agent="mine", session_key="chat-1")
            else:
                await runtime.load_session("", "acp-1", agent="mine", session_key="chat-1")
        assert seen.get("crew_stub_names") == frozenset({"kirocrew-core"})

    @pytest.mark.parametrize("declared", ["absent", "null", "empty"])
    def test_an_agent_that_declares_no_server_still_gets_the_added_stubs(
        self, agents_dir: Path, tmp_path: Path, declared: str
    ) -> None:
        spec = _custom()
        if declared == "absent":
            del spec["mcpServers"]
        else:
            spec["mcpServers"] = None if declared == "null" else {}
        overlay = _rewrite(agents_dir, tmp_path, spec)
        assert sorted(overlay[CREW_ADDED_KEY]) == list(_CREW)
        work = tmp_path / "work"
        work.mkdir()
        pooled, *_rest = setup_mod._pooled_session_servers_and_ref_spec(
            tmp_path / "overlay", "mine", "kas", work
        )
        assert _names(pooled) == set(_CREW)
        assert setup_mod._kas_crew_stub_names("kas", pooled) == frozenset(_CREW)

    @pytest.mark.parametrize("backend", ["", "kas"])
    def test_a_session_with_no_added_names_reads_no_entry(self, backend: str) -> None:
        """kiro-cli, and a KAS session Crew added nothing to, do not walk the array."""

        class _Untouchable(list):  # type: ignore[type-arg]
            def __iter__(self) -> Any:
                raise AssertionError("the array was walked")

        assert setup_mod._kas_crew_stub_names(backend, _Untouchable([{"name": "x"}])) == (
            frozenset()
        )

    def test_another_host_mounts_no_added_stub(self, agents_dir: Path, tmp_path: Path) -> None:
        _rewrite(agents_dir, tmp_path, _custom())
        work = tmp_path / "work"
        work.mkdir()
        pooled, *_rest = setup_mod._pooled_session_servers_and_ref_spec(
            tmp_path / "overlay", "mine", "", work
        )
        assert _names(pooled) == set()
        assert setup_mod._kas_crew_stub_names("", pooled) == frozenset()
