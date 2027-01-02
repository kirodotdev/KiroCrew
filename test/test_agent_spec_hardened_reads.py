"""Every remaining agent-spec scan reads through the hardened reader.

Seven call sites read ``~/.kiro/agents/*.json`` with a hand-rolled
``json.loads(read_text())`` until this migration; each now goes through
``agent_discovery._read_agent_spec`` -- the size-capped, sensitive-symlink- and
non-object-refusing reader used for ``_resolve_agent_model``. Per
surface this pins the two properties the migration promises: a refused spec is
SKIPPED (it degrades exactly like an absent one, and the surface still
answers), and a valid spec is unaffected under the same cap.

Refusal is exercised with a LOWERED ``hooks.MAX_FILE_BYTES`` (the property is
that the cap is consulted, not its value) and with non-object JSON -- both
observable without planting symlinks, mirroring the reader's own tests. One
representative symlink test proves the sensitive-target guard applies through
a migrated caller; the guard itself lives in ``_read_agent_spec`` and has its
own coverage.

The migration also covers three more raw ``_load_json`` reads of
``kirocrew.json`` (``mint._write_mint_agent_spec``,
``mint._agent_spec_entry_missing``, ``agent._install_heartbeat_agent``); their
classes below pin the same two properties per site. For those three sites only
the ``oversized`` and symlink cases are differential against the old path
(``_load_json`` already normalized a non-object root to ``{}``); the
``non_object`` cases are kept as non-differential regression pins.
"""

from __future__ import annotations

import ast
import functools
import json
from pathlib import Path
from unittest.mock import MagicMock

import file_facts
import pytest
import source_corpus
from aiohttp import web

from conftest import requires_symlinks
from kiro_crew.agent import _install_heartbeat_agent, migrate_agent_specs
from kiro_crew.agent_files import AGENT_FILENAME, HEARTBEAT_AGENT_FILENAME
from kiro_crew.connections import mint
from kiro_crew.dashboard.chat_persistence import _build_kiro_model_map
from kiro_crew.dashboard.handlers.agents import (
    _namespaced_agent_file_exists,
    api_agent_detail,
)
from kiro_crew.dashboard.handlers.mcp import (
    _collect_server_rows,
    _find_server_spec_anywhere,
    _launch_specs_for,
    api_mcp_active,
)

# One xdist worker for the whole module: the call-site ratchet below streams src/ through
# ``test/source_corpus.py`` once and memoises only its own small result. Under
# `--dist loadgroup` an unmarked module is spread across workers and each worker re-pays
# that scan. Grouping keeps it single-copy per run.
pytestmark = pytest.mark.xdist_group(name="tree_scan_test_agent_spec_hardened_reads")

# The two refusal shapes cheap enough to plant per surface. "oversized" is the
# differential case (the old read_text path had no cap, so it PARSED these);
# "non_object" pins that valid-JSON-wrong-shape degrades as absent everywhere,
# including the surfaces whose old parse crashed on it (AttributeError past an
# ``except (JSONDecodeError, OSError)``).
REFUSALS = ("oversized", "non_object")


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """Isolated agents dir behind a lowered read cap.

    ``KIRO_AGENTS_DIR`` is the documented override hook every migrated site
    resolves through ``kiro_agents_dir_path()``; the cap is lowered rather than
    writing a real 50 MB fixture (same trade the reader's own tests made).
    """
    from kiro_crew import hooks

    monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 256)
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", tmp_path)
    return tmp_path


def _plant(agents_dir: Path, filename: str, spec: dict) -> Path:
    p = agents_dir / filename
    p.write_text(json.dumps(spec), encoding="utf-8")
    return p


def _plant_refused(agents_dir: Path, filename: str, spec: dict, kind: str) -> Path:
    p = agents_dir / filename
    if kind == "oversized":
        body = dict(spec)
        body["pad"] = "x" * 1024  # far past the lowered 256-byte cap
        p.write_text(json.dumps(body), encoding="utf-8")
    else:  # non_object: valid JSON, wrong shape
        p.write_text(json.dumps([spec]), encoding="utf-8")
    return p


class TestMigrateAgentSpecs:
    """agent.migrate_agent_specs -- the one site that also WRITES."""

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_spec_is_never_rewritten(self, agents_dir, kind):
        """A spec the reader refuses is not cleaned AND not written back.

        Strictly safer than the old path, which read (and rewrote) whatever
        the file held: refusal now keeps the write from happening at all.
        """
        p = _plant_refused(agents_dir, "dirty.json", {"name": "dirty", "model_managed": True}, kind)
        before = p.read_text(encoding="utf-8")

        assert migrate_agent_specs() == 0
        assert p.read_text(encoding="utf-8") == before

    def test_valid_spec_still_cleaned_under_the_same_cap(self, agents_dir):
        p = _plant(agents_dir, "dirty.json", {"name": "dirty", "model_managed": True})

        assert migrate_agent_specs() == 1
        assert "model_managed" not in json.loads(p.read_text(encoding="utf-8"))


class TestBuildKiroModelMap:
    """chat_persistence._build_kiro_model_map -- feeds legacy session restore."""

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_spec_is_skipped_not_fatal(self, agents_dir, kind):
        """The refused file contributes nothing and the scan keeps going.

        Under the old parse a non-object spec raised past the inner except and
        aborted the whole scan through the outer one; now it is a per-file skip.
        """
        _plant_refused(agents_dir, "bad.json", {"name": "bad", "model": "pinned-by-bad"}, kind)
        _plant(agents_dir, "good.json", {"name": "good", "model": "pinned-by-good"})

        out = _build_kiro_model_map()

        assert out.get("good") == "pinned-by-good"
        assert "bad" not in out

    def test_valid_spec_still_maps_under_the_same_cap(self, agents_dir):
        _plant(agents_dir, "good.json", {"name": "good", "model": "pinned-by-good"})

        out = _build_kiro_model_map()

        # Keyed by both the declared name and the file stem (here identical).
        assert out == {"good": "pinned-by-good"}


class TestNamespacedAgentFileExists:
    """handlers.agents._namespaced_agent_file_exists -- the app-agent probe."""

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_spec_does_not_back_the_agent(self, agents_dir, kind):
        _plant_refused(agents_dir, "app--probe.json", {"name": "probe"}, kind)

        assert _namespaced_agent_file_exists("probe") is False

    def test_valid_spec_still_backs_the_agent(self, agents_dir):
        _plant(agents_dir, "app--probe.json", {"name": "probe"})

        assert _namespaced_agent_file_exists("probe") is True


def _detail_request(name: str) -> MagicMock:
    request = MagicMock(spec=web.Request)
    request.method = "GET"
    request.match_info = {"name": name}
    request.app = {"state": MagicMock()}
    return request


class TestApiAgentDetail:
    """handlers.agents.api_agent_detail -- GET by-name lookup."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", REFUSALS)
    async def test_refused_spec_reads_as_absent(self, agents_dir, kind):
        """A refused spec is a 404, not a 500: the old parse let a non-object
        file escape as AttributeError past ``except (JSONDecodeError, OSError)``."""
        _plant_refused(agents_dir, "ghost.json", {"name": "ghost"}, kind)

        resp = await api_agent_detail(_detail_request("ghost"))

        assert resp.status == 404

    @pytest.mark.asyncio
    async def test_valid_spec_still_served_under_the_same_cap(self, agents_dir):
        _plant(agents_dir, "real.json", {"name": "real", "model": "pinned-by-real"})

        resp = await api_agent_detail(_detail_request("real"))

        assert resp.status == 200
        assert json.loads(resp.text)["name"] == "real"


def _mcp_request(agent: str) -> MagicMock:
    request = MagicMock(spec=web.Request)
    request.query = {"agent": agent}
    return request


@pytest.fixture
def identity_bindings(monkeypatch):
    """Bind every Kiro Crew agent name to a same-named kiro agent.

    Without this the real resolver maps an unknown name onto the ``kirocrew``
    default, so ``/api/mcp/active`` would always take the global-scope branch
    and the per-agent branch under test would be unreachable (same fixture
    shape as test_handlers_mcp_coverage.py).
    """
    from types import SimpleNamespace

    import kiro_crew.config.loader as loader

    monkeypatch.setattr(
        loader,
        "resolve_agent_bindings",
        lambda cfg, name: SimpleNamespace(kiro_agent=name),
    )


class TestApiMcpActive:
    """handlers.mcp.api_mcp_active -- per-agent mcpServers list."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", REFUSALS)
    async def test_refused_spec_reads_as_absent(self, agents_dir, identity_bindings, kind):
        _plant_refused(
            agents_dir, "probe.json", {"name": "probe-6695", "mcpServers": {"srv": {}}}, kind
        )

        resp = await api_mcp_active(_mcp_request("probe-6695"))

        assert resp.status == 200
        assert json.loads(resp.text) == []

    @pytest.mark.asyncio
    async def test_valid_spec_still_lists_servers(self, agents_dir, identity_bindings):
        _plant(agents_dir, "probe.json", {"name": "probe-6695", "mcpServers": {"b": {}, "a": {}}})

        resp = await api_mcp_active(_mcp_request("probe-6695"))

        assert json.loads(resp.text) == [
            {"name": "a", "enabled": True},
            {"name": "b", "enabled": True},
        ]


class TestCollectServerRows:
    """handlers.mcp._collect_server_rows -- the fleet row scan."""

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_spec_contributes_no_rows(self, agents_dir, kind):
        _plant_refused(
            agents_dir,
            "bad.json",
            {"name": "bad", "mcpServers": {"phantom": {"command": "x"}}},
            kind,
        )

        assert "phantom" not in _collect_server_rows()

    def test_valid_spec_rows_survive_the_same_cap(self, agents_dir):
        _plant(agents_dir, "good.json", {"name": "good", "mcpServers": {"real": {"command": "x"}}})

        assert "real" in _collect_server_rows()


class TestLaunchSpecsFor:
    """handlers.mcp._launch_specs_for -- the batch-stub spec collection."""

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_spec_contributes_no_launch_specs(self, agents_dir, kind):
        _plant_refused(
            agents_dir,
            "bad.json",
            {"name": "bad", "mcpServers": {"srv": {"command": "x"}}},
            kind,
        )

        assert _launch_specs_for({"srv"}) == {}

    def test_valid_spec_still_yields_a_launch_spec(self, agents_dir):
        _plant(agents_dir, "good.json", {"name": "good", "mcpServers": {"srv": {"command": "x"}}})

        specs = _launch_specs_for({"srv"})

        assert "srv" in specs
        assert specs["srv"][0].command == "x"


@pytest.fixture
def agents_dir_resolver(agents_dir, monkeypatch):
    """``agents_dir`` plus the ``config.paths`` resolver these two sites use.

    ``config.paths.kiro_agents_dir()`` ignores ``agent.KIRO_AGENTS_DIR``. The
    ``lru_cache`` on ``cron_script._resolve_mcp_server`` is cleared around the test.
    """
    from kiro_crew.config import paths as config_paths
    from kiro_crew.cron_script import _resolve_mcp_server

    monkeypatch.setattr(config_paths, "_agents_dir_override", lambda: agents_dir)
    _resolve_mcp_server.cache_clear()
    yield agents_dir
    _resolve_mcp_server.cache_clear()


class TestFindServerSpecAnywhere:
    """handlers.mcp._find_server_spec_anywhere -- the spec-recovery search.

    Server names carry a suffix because the search falls through to the provider
    ``mcp.json`` scopes, which are real files on a developer machine; a generic
    name could be answered by one of those and read as a pass.
    """

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_agent_spec_contributes_no_spec(self, agents_dir_resolver, kind):
        _plant_refused(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "mcpServers": {"phantom-hr": {"command": "x"}}},
            kind,
        )

        assert _find_server_spec_anywhere("phantom-hr") is None

    def test_valid_agent_spec_still_found_under_the_same_cap(self, agents_dir_resolver):
        _plant(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "mcpServers": {"real-hr": {"command": "x", "disabled": True}}},
        )

        assert _find_server_spec_anywhere("real-hr") == {"command": "x"}

    def test_a_copy_of_the_rendered_entry_leaves_its_provenance_records_behind(
        self, agents_dir_resolver
    ):
        from kiro_crew import template_mcp_additions
        from kiro_crew.mcp_provenance import DERIVED_KEY, SOURCE_KEY, WITHHELD_KEY

        _plant(
            agents_dir_resolver,
            AGENT_FILENAME,
            {
                "name": "kirocrew",
                "mcpServers": {
                    # Short values: the planted file must stay under the read cap.
                    "derived-hr": {
                        "command": "/o/d",
                        "args": [],
                        DERIVED_KEY: {"from": "d", "emitted": "/o/d"},
                        WITHHELD_KEY: True,
                        SOURCE_KEY: "a:b",
                        "disabled": True,
                    }
                },
            },
        )

        found = _find_server_spec_anywhere("derived-hr")

        assert found == {"command": "/o/d", "args": []}
        # request_server records this copy, and the record refuses any key it does
        # not know (unknown_key), so a derived server is addable only without them.
        assert template_mcp_additions.validate_entry(found) == found


class TestResolveMcpServer:
    """cron_script._resolve_mcp_server -- the zero-token script-cron path."""

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_agent_spec_resolves_to_no_server(self, agents_dir_resolver, kind):
        from kiro_crew.cron_script import _resolve_mcp_server

        _plant_refused(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "mcpServers": {"srv-hr": {"command": "c", "args": ["a"]}}},
            kind,
        )

        assert _resolve_mcp_server("srv-hr") is None

    def test_valid_agent_spec_still_resolves_under_the_same_cap(self, agents_dir_resolver):
        from kiro_crew.cron_script import _resolve_mcp_server

        _plant(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "mcpServers": {"srv-hr": {"command": "c", "args": ["a"]}}},
        )

        # The resolver contract is ``(argv, env)`` -- a spec with
        # no env block resolves to an empty dict, not None.
        assert _resolve_mcp_server("srv-hr") == (("c", "a"), {})

    def test_a_declared_env_block_survives_the_hardened_read(self, agents_dir_resolver):
        """The other half of the resolver's env contract, on THIS module's read path.

        The empty-env case above passes even if the block is dropped. A launcher whose
        helper is only on the config's PATH dies at ``initialize`` without ``env``.
        """
        from kiro_crew.cron_script import _resolve_mcp_server

        _plant(
            agents_dir_resolver,
            AGENT_FILENAME,
            {
                "name": "kirocrew",
                "mcpServers": {
                    "srv-hr": {
                        "command": "c",
                        "args": ["a"],
                        "env": {"PATH": "/opt/tools/bin"},
                    }
                },
            },
        )

        assert _resolve_mcp_server("srv-hr") == (("c", "a"), {"PATH": "/opt/tools/bin"})

    def test_malformed_spec_no_longer_escapes_as_a_decode_error(self, agents_dir_resolver):
        """The differential case for THIS site.

        The old bare ``read_text`` + ``json.loads`` had no ``except`` anywhere on
        the path, so a half-written spec raised ``JSONDecodeError`` out of the
        resolver and into the cron runner. Refusal now degrades to "no such
        server", the same answer an absent entry gives.
        """
        from kiro_crew.cron_script import _resolve_mcp_server

        (agents_dir_resolver / AGENT_FILENAME).write_text("{not json", encoding="utf-8")

        assert _resolve_mcp_server("srv-hr") is None


class TestLoadAgentConfig:
    """mcp_discovery._load_agent_config -- the merged mcpServers view.

    Feeds MCP discovery from several surfaces, which is why its label is
    ``unknown`` rather than one interface channel.
    """

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_agent_spec_contributes_no_servers(self, agents_dir_resolver, kind):
        from kiro_crew.mcp_discovery import _load_agent_config

        _plant_refused(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "mcpServers": {"phantom-md": {"command": "x"}}},
            kind,
        )

        assert "phantom-md" not in _load_agent_config().get("mcpServers", {})

    def test_valid_agent_spec_still_merges_under_the_same_cap(self, agents_dir_resolver):
        from kiro_crew.mcp_discovery import _load_agent_config

        _plant(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "mcpServers": {"real-md": {"command": "x"}}},
        )

        assert "real-md" in _load_agent_config().get("mcpServers", {})

    def test_non_utf8_spec_no_longer_escapes_the_handler(self, agents_dir_resolver):
        """The differential case for THIS site.

        The old form passed ``encoding="utf-8"`` and caught only
        ``(JSONDecodeError, OSError)``, so a non-UTF-8 spec raised
        ``UnicodeDecodeError`` -- a ``ValueError`` -- straight through.
        """
        from kiro_crew.mcp_discovery import _load_agent_config

        (agents_dir_resolver / AGENT_FILENAME).write_bytes(b'{"mcpServers": {"\xff": {}}}')

        assert "phantom-md" not in _load_agent_config().get("mcpServers", {})


class TestLoadSteeringResources:
    """context._load_steering_resources -- dashboard steering injection.

    Labelled ``unknown``: every channel reaches it through one context builder.
    The loader accepts only ``file://`` globs under ``Path.home()``, so ``Path.home`` is
    redirected: Windows ``expanduser`` reads ``USERPROFILE``, not ``HOME``.
    """

    @staticmethod
    def _plant_steering(agents_dir: Path, monkeypatch) -> None:
        monkeypatch.setattr(Path, "home", staticmethod(lambda: agents_dir))
        (agents_dir / "steer.md").write_text("STEERING-MARKER", encoding="utf-8")

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_agent_spec_loads_no_steering(self, agents_dir_resolver, monkeypatch, kind):
        from kiro_crew.context import _load_steering_resources

        self._plant_steering(agents_dir_resolver, monkeypatch)
        _plant_refused(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "resources": ["file://steer.md"]},
            kind,
        )

        assert "STEERING-MARKER" not in _load_steering_resources()

    def test_valid_agent_spec_still_loads_steering_under_the_same_cap(
        self, agents_dir_resolver, monkeypatch
    ):
        from kiro_crew.context import _load_steering_resources

        self._plant_steering(agents_dir_resolver, monkeypatch)
        _plant(
            agents_dir_resolver,
            AGENT_FILENAME,
            {"name": "kirocrew", "resources": ["file://steer.md"]},
        )

        assert "STEERING-MARKER" in _load_steering_resources()

    def test_absent_spec_still_returns_empty(self, agents_dir_resolver):
        from kiro_crew.context import _load_steering_resources

        assert _load_steering_resources() == ""


class TestDenialAuditNeverRaises:
    """A failing denial audit must not break any never-raise promise.

    The first SEL use mkdirs its home, so on an unwritable SEL directory the audit
    raises. ``_read_agent_spec``, ``project_agent_names`` and ``project_agent_files``
    all promise never to raise, and their callers read them bare.
    """

    @staticmethod
    def _break_sel(monkeypatch):
        from kiro_crew import agent_discovery

        # Every fence refuses: the project-directory and cache-key checks ask
        # is_sensitive_path, the spec readers ask is_sensitive_canonical_path.
        monkeypatch.setattr(agent_discovery, "is_sensitive_path", lambda _p: True)
        monkeypatch.setattr(agent_discovery, "is_sensitive_canonical_path", lambda _p: True)

        def _explode():
            raise OSError("SEL home is not writable")

        monkeypatch.setattr(agent_discovery, "_sel", _explode)
        return agent_discovery

    def test_reader_audit_failure_still_degrades_to_absent(self, tmp_path, monkeypatch, caplog):
        spec = tmp_path / "evil.json"
        spec.write_text(json.dumps({"name": "evil"}), encoding="utf-8")
        agent_discovery = self._break_sel(monkeypatch)

        with caplog.at_level("WARNING", logger="kiro_crew.agent_discovery"):
            result = agent_discovery._read_agent_spec(spec, operation="doctor", source="cli")

        # The spec is still REFUSED, so nothing unaudited is read; only the audit
        # ROW is lost, and that hole in the trail is operator-visible.
        assert result is None
        assert any("audit row lost" in r.message for r in caplog.records)

    def test_project_scan_audit_failure_still_yields_empty(self, tmp_path, monkeypatch, caplog):
        agent_discovery = self._break_sel(monkeypatch)

        with caplog.at_level("WARNING", logger="kiro_crew.agent_discovery"):
            result = agent_discovery.project_agent_names(tmp_path)

        assert result == frozenset()
        assert any("audit row lost" in r.message for r in caplog.records)

    def test_project_files_audit_failure_still_yields_empty(self, tmp_path, monkeypatch, caplog):
        """The file scan is reached directly too, so it needs its own coverage.

        ``project_agent_names`` refuses the sensitive directory BEFORE it calls
        the file scan, so its test above exercises only the name wrapper's own
        audit. The surfaces that ask for the file list -- the Slack listing, the
        side panel, the session-MCP resolution -- reach this refusal directly.
        """
        agent_discovery = self._break_sel(monkeypatch)

        with caplog.at_level("WARNING", logger="kiro_crew.agent_discovery"):
            result = agent_discovery.project_agent_files(tmp_path)

        assert result == []
        assert any("audit row lost" in r.message for r in caplog.records)


@pytest.mark.parametrize("stage", ["resolved", "opened"])
def test_consumer_fence_refusal_is_audited(tmp_path, monkeypatch, stage):
    from kiro_crew import agent_discovery

    spec = tmp_path / "template.json"
    spec.write_text(json.dumps({"name": "template"}), encoding="utf-8")
    opened = tmp_path / "opened.json"
    refused_path = spec.resolve() if stage == "resolved" else opened
    audited = []
    monkeypatch.setattr(agent_discovery, "_audit_denied", lambda **row: audited.append(row))

    if stage == "opened":

        def refuse_open(_real, *, fence, refusal):
            assert fence(str(opened)) is True
            raise refusal("opened path refused")

        monkeypatch.setattr(agent_discovery, "open_fenced_for_read", refuse_open)

    assert (
        agent_discovery._read_agent_spec(
            spec,
            operation="member_essentials",
            source="context",
            fence=lambda candidate: candidate == refused_path,
        )
        is None
    )
    assert audited == [
        {
            "operation": "member_essentials",
            "source": "context",
            "resources": str(refused_path),
            "error": "consumer fence rejected",
        }
    ]


class TestSensitiveSymlinkGuard:
    """One representative surface proves the symlink guard flows through.

    The guard's own matrix lives with ``_read_agent_spec``; this pins that a
    migrated caller actually consults it (same shape as the reader's own test).
    """

    @requires_symlinks
    def test_link_to_a_sensitive_target_is_refused(self, tmp_path, monkeypatch):
        from kiro_crew import agent_discovery

        target = tmp_path / "protected.json"
        target.write_text(json.dumps({"name": "linked", "model": "leaked-value"}))
        agents = tmp_path / "agents"
        agents.mkdir()
        (agents / "linked.json").symlink_to(target)
        monkeypatch.setattr(
            agent_discovery, "is_sensitive_canonical_path", lambda p: str(target) in str(p)
        )
        monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)

        out = _build_kiro_model_map()

        assert "linked" not in out


class TestWriteMintAgentSpec:
    """connections.mint._write_mint_agent_spec -- the one-server mint spec.

    A refused main spec must fail the mint: the fallback ``kiro-cli --agent kirocrew``
    would reload the refused file. The fallback is only for an absent file or alias.
    """

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_main_spec_fails_the_mint(self, agents_dir, monkeypatch, kind):
        # Stubbed for hermeticity: the refusal path never records a mint spec,
        # but a regression that DID mint must not write a real manifest.
        monkeypatch.setattr(mint, "_record_mint_spec", lambda spec_path: True)
        alias = mint.mcp_server_alias("probe")
        _plant_refused(agents_dir, AGENT_FILENAME, {"mcpServers": {alias: {"command": "x"}}}, kind)

        with pytest.raises(OSError, match="main agent spec unusable"):
            mint._write_mint_agent_spec("probe")

    def test_absent_main_spec_still_falls_back_to_the_main_agent(self, agents_dir):
        assert mint._write_mint_agent_spec("probe") == (mint._MAIN_AGENT_NAME, "")

    def test_valid_main_spec_still_mints_under_the_same_cap(self, agents_dir, monkeypatch):
        monkeypatch.setattr(mint, "_record_mint_spec", lambda spec_path: True)
        alias = mint.mcp_server_alias("probe")
        _plant(agents_dir, AGENT_FILENAME, {"mcpServers": {alias: {"command": "x"}}})

        name, path = mint._write_mint_agent_spec("probe")

        # Names carry a per-mint random suffix; pin the stable properties:
        # a real (non-fallback) mint whose file matches the returned name.
        assert name != mint._MAIN_AGENT_NAME
        assert path == str(agents_dir / f"{name}.json")
        written = json.loads(Path(path).read_text(encoding="utf-8"))
        assert written["mcpServers"] == {alias: {"command": "x"}}


class TestAgentSpecEntryMissing:
    """connections.mint._agent_spec_entry_missing -- the concurrent-uninstall probe.

    A refused main spec reads as absent, so the entry counts as missing; the old
    path PARSED an oversized spec and reported the entry present.
    """

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_main_spec_reads_as_entry_missing(self, agents_dir, kind):
        alias = mint.mcp_server_alias("probe")
        _plant_refused(agents_dir, AGENT_FILENAME, {"mcpServers": {alias: {"command": "x"}}}, kind)

        assert mint._agent_spec_entry_missing("probe") is True

    def test_valid_main_spec_entry_still_found_under_the_same_cap(self, agents_dir):
        alias = mint.mcp_server_alias("probe")
        _plant(agents_dir, AGENT_FILENAME, {"mcpServers": {alias: {"command": "x"}}})

        assert mint._agent_spec_entry_missing("probe") is False

    @requires_symlinks
    def test_link_to_a_sensitive_target_reads_as_entry_missing(self, tmp_path, monkeypatch):
        """The sensitive-symlink guard flows through a migrated mint caller."""
        from kiro_crew import agent_discovery

        alias = mint.mcp_server_alias("probe")
        target = tmp_path / "protected.json"
        target.write_text(json.dumps({"mcpServers": {alias: {"command": "x"}}}), encoding="utf-8")
        agents = tmp_path / "agents"
        agents.mkdir()
        (agents / AGENT_FILENAME).symlink_to(target)
        monkeypatch.setattr(
            agent_discovery, "is_sensitive_canonical_path", lambda p: str(target) in str(p)
        )
        monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents)

        assert mint._agent_spec_entry_missing("probe") is True


class TestInstallHeartbeatAgent:
    """agent._install_heartbeat_agent -- the main-config mcpServers pull.

    A refused main spec contributes no MCP entries (the heartbeat agent installs
    with an empty toolset, same as when the main entry does not exist yet); the
    old path parsed an oversized main spec and copied its entry through.
    """

    @pytest.fixture
    def heartbeat_env(self, monkeypatch):
        """Keep the install local: no config load, no cc-model sidecar write."""
        monkeypatch.setattr("kiro_crew.agent._background_agent_model", lambda: "auto")
        monkeypatch.setattr("kiro_crew.agent.agent_state.set_cc_model", lambda *a, **k: None)

    @pytest.mark.parametrize("kind", REFUSALS)
    def test_refused_main_spec_yields_no_mcp_servers(self, agents_dir, heartbeat_env, kind):
        _plant_refused(
            agents_dir,
            AGENT_FILENAME,
            {"mcpServers": {"kirocrew-core": {"command": "x"}}},
            kind,
        )

        _install_heartbeat_agent()

        written = json.loads((agents_dir / HEARTBEAT_AGENT_FILENAME).read_text(encoding="utf-8"))
        assert written["mcpServers"] == {}
        assert written["tools"] == []

    def test_valid_main_spec_still_feeds_the_heartbeat_agent(self, agents_dir, heartbeat_env):
        _plant(
            agents_dir,
            AGENT_FILENAME,
            {"mcpServers": {"kirocrew-core": {"command": "x", "args": ["--include-tools", "a"]}}},
        )

        _install_heartbeat_agent()

        written = json.loads((agents_dir / HEARTBEAT_AGENT_FILENAME).read_text(encoding="utf-8"))
        assert written["mcpServers"]["kirocrew-core"]["args"] == []
        assert "@kirocrew-core/artifact_get" in written["tools"]


class TestDenialAttribution:
    """Sensitive-path denials name the surface that triggered the read."""

    @staticmethod
    def _denial_events(tmp_path, monkeypatch):
        """Return a sensitive spec and a spy collecting SEL denial fields.

        Symlink resolution itself is covered separately. This attribution test
        uses a regular file so it exercises the SEL event on hosts that cannot
        create symlinks (notably unelevated Windows shells).
        """
        from types import SimpleNamespace

        from kiro_crew import agent_discovery

        path = tmp_path / "protected.json"
        path.write_text(json.dumps({"name": "linked"}), encoding="utf-8")
        monkeypatch.setattr(
            agent_discovery, "is_sensitive_canonical_path", lambda p: str(path) in str(p)
        )
        events: list[dict] = []
        monkeypatch.setattr(
            agent_discovery,
            "_sel",
            lambda: SimpleNamespace(log_api_access=lambda **kw: events.append(kw)),
        )
        return path, events

    def test_default_call_shape_emits_exactly_the_historical_event(self, tmp_path, monkeypatch):
        """The compatibility defaults preserve the pre-attribution event."""
        from kiro_crew.agent_discovery import _read_agent_spec

        link, events = self._denial_events(tmp_path, monkeypatch)

        assert _read_agent_spec(link) is None
        assert events == [
            {
                "caller": "agent_discovery",
                "operation": "list_agents",
                "outcome": "denied",
                "source": "list_agents",
                "resources": str(link.resolve()),
                "error": "sensitive path rejected",
            }
        ]

    def test_labelled_call_attributes_the_denial_to_that_surface(self, tmp_path, monkeypatch):
        from kiro_crew.agent_discovery import _read_agent_spec

        link, events = self._denial_events(tmp_path, monkeypatch)

        assert _read_agent_spec(link, operation="doctor", source="cli") is None
        assert len(events) == 1
        assert events[0]["operation"] == "doctor"
        assert events[0]["source"] == "cli"
        assert events[0]["caller"] == "agent_discovery"
        assert events[0]["outcome"] == "denied"

    def test_source_defaults_independently_of_operation(self, tmp_path, monkeypatch):
        """Supplying an operation must not corrupt the source vocabulary."""
        from kiro_crew.agent_discovery import _read_agent_spec

        link, events = self._denial_events(tmp_path, monkeypatch)

        assert _read_agent_spec(link, operation="doctor") is None
        assert events[0]["operation"] == "doctor"
        assert events[0]["source"] == "list_agents"


class TestProjectNamesDenialAttribution:
    """Sensitive-project-dir denials name the surface that asked.

    Same contract as :class:`TestDenialAttribution`, for ``project_agent_names``: the
    SEL row names the asking request, not the helper.
    """

    @staticmethod
    def _denial_events(tmp_path, monkeypatch):
        """Return a sensitive project dir and a spy collecting SEL fields."""
        from types import SimpleNamespace

        from kiro_crew import agent_discovery

        project_dir = tmp_path / "protected-project"
        project_dir.mkdir()
        monkeypatch.setattr(
            agent_discovery, "is_sensitive_path", lambda p: str(project_dir) in str(p)
        )
        events: list[dict] = []
        monkeypatch.setattr(
            agent_discovery,
            "_sel",
            lambda: SimpleNamespace(log_api_access=lambda **kw: events.append(kw)),
        )
        return project_dir, events

    def test_default_call_shape_emits_exactly_the_historical_event(self, tmp_path, monkeypatch):
        """The compatibility defaults preserve the pre-attribution event."""
        from kiro_crew.agent_discovery import project_agent_names

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        assert project_agent_names(project_dir) == frozenset()
        assert events == [
            {
                "caller": "agent_discovery",
                "operation": "project_agent_names",
                "outcome": "denied",
                "source": "project_agent_names",
                "resources": str(project_dir),
                "error": "sensitive project dir rejected",
            }
        ]

    def test_labelled_call_attributes_the_denial_to_that_surface(self, tmp_path, monkeypatch):
        from kiro_crew.agent_discovery import project_agent_names

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        result = project_agent_names(
            project_dir, operation="api_kirocrew_agents", source="dashboard"
        )
        assert result == frozenset()
        assert len(events) == 1
        assert events[0]["operation"] == "api_kirocrew_agents"
        assert events[0]["source"] == "dashboard"
        assert events[0]["caller"] == "agent_discovery"
        assert events[0]["outcome"] == "denied"

    def test_source_defaults_independently_of_operation(self, tmp_path, monkeypatch):
        """Supplying an operation must not corrupt the source vocabulary."""
        from kiro_crew.agent_discovery import project_agent_names

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        assert project_agent_names(project_dir, operation="project_declares_agent") == frozenset()
        assert events[0]["operation"] == "project_declares_agent"
        assert events[0]["source"] == "project_agent_names"

    def test_warm_hop_forwards_the_labels_to_the_scan(self, tmp_path, monkeypatch):
        """The executor hop must not erase the caller's attribution."""
        import asyncio

        from kiro_crew.agent_discovery import warm_project_agent_names

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        asyncio.run(
            warm_project_agent_names(project_dir, operation="chat_turn", source="dashboard")
        )
        assert len(events) == 1
        assert events[0]["operation"] == "chat_turn"
        assert events[0]["source"] == "dashboard"

    def test_bare_warm_emits_the_wrapper_defaults(self, tmp_path, monkeypatch):
        """A forgotten future warm caller degrades to the wrapper's own truthful
        labels (operation names the warm, channel unknown) -- pinned so the
        default pair cannot drift unrecorded."""
        import asyncio

        from kiro_crew.agent_discovery import warm_project_agent_names

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        asyncio.run(warm_project_agent_names(project_dir))
        assert len(events) == 1
        assert events[0]["operation"] == "warm_project_agent_names"
        assert events[0]["source"] == "unknown"


class TestProjectFilesDenialAttribution:
    """The file scan's own sensitive-project-dir denial is recorded and attributed.

    Most callers hand ``project_agent_files`` a caller-supplied directory directly, so
    a refusal owes a SEL row under the asking surface's labels.
    """

    @staticmethod
    def _denial_events(tmp_path, monkeypatch):
        """Return a sensitive project dir and a spy collecting SEL fields."""
        from types import SimpleNamespace

        from kiro_crew import agent_discovery

        project_dir = tmp_path / "protected-project"
        project_dir.mkdir()
        monkeypatch.setattr(
            agent_discovery, "is_sensitive_path", lambda p: str(project_dir) in str(p)
        )
        events: list[dict] = []
        monkeypatch.setattr(
            agent_discovery,
            "_sel",
            lambda: SimpleNamespace(log_api_access=lambda **kw: events.append(kw)),
        )
        return project_dir, events

    def test_a_refused_project_dir_emits_a_denial_row(self, tmp_path, monkeypatch):
        """The refusal stands AND is recorded, under labels naming this function."""
        from kiro_crew.agent_discovery import project_agent_files

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        assert project_agent_files(project_dir) == []
        assert events == [
            {
                "caller": "agent_discovery",
                "operation": "project_agent_files",
                "outcome": "denied",
                "source": "project_agent_files",
                "resources": str(project_dir),
                "error": "sensitive project dir rejected",
            }
        ]

    def test_labelled_call_attributes_the_denial_to_that_surface(self, tmp_path, monkeypatch):
        from kiro_crew.agent_discovery import project_agent_files

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        assert (
            project_agent_files(project_dir, operation="side_readonly_spec", source="dashboard")
            == []
        )
        assert len(events) == 1
        assert events[0]["operation"] == "side_readonly_spec"
        assert events[0]["source"] == "dashboard"
        assert events[0]["caller"] == "agent_discovery"
        assert events[0]["outcome"] == "denied"

    def test_source_defaults_independently_of_operation(self, tmp_path, monkeypatch):
        """Supplying an operation must not corrupt the source vocabulary."""
        from kiro_crew.agent_discovery import project_agent_files

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        assert project_agent_files(project_dir, operation="list_agents") == []
        assert events[0]["operation"] == "list_agents"
        assert events[0]["source"] == "project_agent_files"

    def test_the_legacy_listing_shape_is_audited_too(self, tmp_path, monkeypatch):
        """Slack's ``include_legacy`` call takes the same refusal, so it owes a row.

        ``include_legacy`` widens what a permitted directory yields; it is read
        after the fence, so it can neither reach nor excuse a sensitive one.
        """
        from kiro_crew.agent_discovery import project_agent_files

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        result = project_agent_files(
            project_dir, include_legacy=True, operation="slack_list_agents", source="slack"
        )
        assert result == []
        assert len(events) == 1
        assert events[0]["operation"] == "slack_list_agents"
        assert events[0]["source"] == "slack"

    def test_the_name_scan_records_the_refusal_once(self, tmp_path, monkeypatch):
        """One refusal, one row: the name scan fences before it reaches the files.

        ``project_agent_names`` decides sensitivity before any filesystem access
        and returns, so the file scan is never entered on that path and the
        operator sees a single denial rather than a pair for one request.
        """
        from kiro_crew.agent_discovery import project_agent_names

        project_dir, events = self._denial_events(tmp_path, monkeypatch)

        result = project_agent_names(project_dir, operation="chat_turn", source="dashboard")
        assert result == frozenset()
        assert len(events) == 1
        assert events[0]["operation"] == "chat_turn"
        assert events[0]["source"] == "dashboard"


# Exact direct-call inventory. A new caller must name its user-facing operation
# and interface channel (or ``unknown`` for a helper shared across interfaces).
# Forwarding helpers are pinned as forwarding rather than forced to use a fixed
# literal that would erase the caller's attribution.
_EXPECTED_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    # The pin target check of ``kirocrew agent pin`` and the dashboard's pin routes,
    # and the listing of contested names both surfaces show.
    "kiro_crew/agent_spec_pin_ops.py": [
        ("agent_spec_pin", "cli"),
        ("agent_spec_pin", "dashboard"),
    ],
    # One read: the launch loop reads each authored spec to project it. Alias
    # reclaim is keyed on lease liveness and reads no authored source.
    "kiro_crew/acp/skill_projection_parts/preparation.py": [
        ("native_skill_projection", "acp"),
    ],
    # The zero-tool confirmation reads the published alias file the harness loaded
    # after start; a link or an oversized file at the alias reads as unconfirmed.
    # A claude session's pinned spec, read for the prompt its envelope carries.
    "kiro_crew/acp/claude_spec_prompt.py": [("agent_prompt", "acp")],
    "kiro_crew/acp/client_mcp_array.py": [("zero_tool_confirmation", "acp")],
    # Three reads, deliberately labelled apart: the session-MCP translation resolves
    # the PROJECT checkout first (kiro-cli resolves --agent there before the user
    # level) and falls back to the user-level spec, so a refusal names which of the
    # two was refused rather than leaving the reader to guess. The third is the same
    # project read made for Crew-fired spec hooks (``project_agent_spec``), named
    # for that surface so a refusal there is not filed under the MCP projection.
    # The app launch copy, read by its reserved name's path to hold it as a view.
    "kiro_crew/acp/runtime_spawn_launch.py": [("app_agent_launch", "acp")],
    # The pinned spec a session's skill scope is read from (an app launch copy's).
    "kiro_crew/skill_scope_pin.py": [("agent_skill_globs", "unknown")],
    # The steering files the dashboard's per-chat list says the agent declares.
    "kiro_crew/steering_plan.py": [("steering_plan", "dashboard")],
    "kiro_crew/acp/session_mcp.py": [
        ("session_mcp_project_agent", "unknown"),
        ("session_mcp_servers", "unknown"),
        ("spec_hooks_project_agent", "unknown"),
    ],
    "kiro_crew/agent_parts/spec_lookup.py": [("agent_spec_lookup", "unknown")],
    # The env.PATH of each entry kept under the missing-program mute, which the
    # spawn-time rebuild check searches too.
    "kiro_crew/mcp_rebuild_mutes.py": [("mcp_missing_program_paths", "unknown")],
    "kiro_crew/agent_parts/spec_upgrades.py": [
        ("migrate_agent_specs", "unknown"),
        ("migrate_relocated_skill_uris", "unknown"),
    ],
    "kiro_crew/agent_capabilities.py": [("capability_publish", "dashboard")],
    "kiro_crew/agent_discovery_parts/agent_roster.py": [
        # ``agent_welcome_message`` reads the PROJECT checkout's specs itself
        # (project scope shadows the user level, as `list_agents` resolves it),
        # so it names the hint read rather than forwarding: a refused checkout
        # spec is attributed to the greeting, not to whichever surface asked.
        ("agent_welcome_message", "unknown"),
        ("forward:operation", "forward:source"),
        ("list_agents", "unknown"),
        ("list_agents", "unknown"),
    ],
    "kiro_crew/agent_discovery_parts/project_agents.py": [
        ("resolve_project_agent_name", "unknown"),
    ],
    "kiro_crew/agent_discovery_parts/skill_scope.py": [("agent_skill_globs", "unknown")],
    "kiro_crew/agent_discovery_parts/spec_reads.py": [
        # ``spec_by_declared_name`` scans specs it did not name for whichever
        # surface resolves an agent id and finds no ``<agent_id>.json``; it
        # forwards so each such surface attributes its own denials.
        ("forward:operation", "forward:source"),
        # ``iter_declared_specs`` is the same walk without a chosen name, for
        # a surface that answers every declared name at once; it forwards too.
        ("forward:operation", "forward:source"),
        # ``agent_spec_stems`` reads each ``*.md`` to decide whether it is a
        # spec at all, for the Slack listings; it forwards for the same reason.
        ("forward:operation", "forward:source"),
    ],
    "kiro_crew/agent_discovery_parts/spec_snapshot.py": [("forward:operation", "forward:source")],
    "kiro_crew/apps/agent_launch.py": [
        ("app_agent_launch", "unknown"),
        ("app_agent_launch", "unknown"),
        ("app_agent_launch", "unknown"),
        ("app_agent_launch", "unknown"),
    ],
    "kiro_crew/cli_doctor_parts/mcp_sections.py": [("doctor", "cli")],
    "kiro_crew/cli_doctor_parts/model_section.py": [("doctor", "cli"), ("doctor", "cli")],
    "kiro_crew/config/loader_snapshots.py": [("load_config", "unknown")],
    "kiro_crew/connections/mint.py": [
        ("connections_mint", "dashboard"),
        ("connections_mint", "dashboard"),
    ],
    # The KAS route's read of the entry a sign-in mounts, and of which route each
    # MCP Servers row's sign-in takes.
    "kiro_crew/connections/mint_kas.py": [("connections_mint", "dashboard")],
    "kiro_crew/connections/warm.py": [
        ("connections_warm_mint", "dashboard"),
        ("connections_warm_mint", "dashboard"),
    ],
    "kiro_crew/context_assembly/agent_spec.py": [
        # A pinned session's file, read for its ``includeCrossSessionContext`` key.
        ("agent_context_scope", "context"),
        ("agent_prompt", "context"),
        ("steering_resources", "unknown"),
    ],
    "kiro_crew/cron_script_mcp.py": [("cron_resolve_mcp_server", "cron")],
    "kiro_crew/knowledge/llm_pool_refusals.py": [("knowledge_spec_refusal", "unknown")],
    "kiro_crew/dashboard/agent_admin/agent_detail.py": [
        ("api_agent_detail", "dashboard"),
        ("api_agent_detail", "dashboard"),
        # PATCH's locked overwrite re-reads the spec INSIDE agents_spec_lock so
        # the merge+sanitize applies to the current disk state, not a stale
        # pre-lock snapshot.
        ("api_agent_detail", "dashboard"),
    ],
    "kiro_crew/dashboard/agent_admin/fork_publish.py": [
        # Fork/publish create closures re-read the SOURCE inside the lock too —
        # the pre-lock snapshot can miss a concurrent refresh's writes.
        ("api_agent_fork", "dashboard"),
        ("api_agent_publish", "dashboard"),
    ],
    "kiro_crew/dashboard/agent_admin/installed_agents.py": [("api_agents_sync", "dashboard")],
    # The fork/publish endpoints share _load_template_specs, which forwards
    # its ``operation`` argument -- each caller still names itself.
    "kiro_crew/dashboard/agent_admin/template_lineage.py": [("forward:operation", "dashboard")],
    # The templates tab's read-only rule for a definition PATCH reads the spec
    # file the PATCH targets, so it labels itself as that PATCH; create re-reads
    # the SOURCE it copies inside the spec lock (the fork/publish shape).
    "kiro_crew/dashboard/handlers/agent_templates.py": [
        ("api_agent_detail", "dashboard"),
        ("api_agent_template_create", "dashboard"),
        ("api_agent_template_delete", "dashboard"),
        ("api_agent_template_delete", "dashboard"),
    ],
    # The delete's lookup of an unreadable file by its exact stem labels
    # itself as that delete; the roster re-reads only the files that back no
    # shown row, to tell an unreadable one from a hidden duplicate.
    "kiro_crew/dashboard/handlers/agent_templates_unlisted.py": [
        ("api_agent_template_delete", "dashboard"),
        ("api_agent_templates", "dashboard"),
    ],
    "kiro_crew/dashboard/handlers/hooks_scripts.py": [("api_kiro_hooks", "dashboard")],
    # One read: the configured-server mint resolves the server's URL from the
    # owner's main spec, so the caller never supplies it.
    "kiro_crew/dashboard/handlers/connections.py": [("connections_mint", "dashboard")],
    "kiro_crew/dashboard/handlers/mcp_agent_sync.py": [("mcp_app_owned_servers", "dashboard")],
    "kiro_crew/dashboard/handlers/mcp_config_entries.py": [("mcp_find_server_spec", "dashboard")],
    "kiro_crew/dashboard/handlers/mcp_custom.py": [("mcp_restart_notice", "dashboard")],
    "kiro_crew/dashboard/handlers/mcp_gateway_routes.py": [
        ("mcp_server_rows", "dashboard"),
        ("mcp_stub_eligibility", "dashboard"),
    ],
    "kiro_crew/dashboard/handlers/mcp_probe.py": [("api_mcp_active", "dashboard")],
    "kiro_crew/dashboard/handlers/request_server_page.py": [("mcp_card_share", "dashboard")],
    # The side chat reads the base spec in both scopes under one label. The two
    # ``agent_mode_refusal`` reads word an ACP refusal on any channel, so "unknown";
    # ``side_readonly_reap`` is gateway maintenance, so "unknown" as well.
    "kiro_crew/dashboard/side_readonly_spec.py": [
        ("agent_mode_refusal", "unknown"),
        ("agent_mode_refusal", "unknown"),
        ("side_readonly_reap", "unknown"),
        ("side_readonly_spec", "dashboard"),
        ("side_readonly_spec", "dashboard"),
    ],
    # The doctor row naming each allowedCommands entry Kiro Crew's own gate cannot read.
    "kiro_crew/doctor_checks/agents.py": [("doctor", "cli")],
    "kiro_crew/mcp_discovery_config.py": [("mcp_discovery_agent_config", "unknown")],
    # The broker start keeps the shared backends of the servers an enabled app mounts.
    "kiro_crew/mcp_gateway/auto_share.py": [("mcp_app_keep_alive", "unknown")],
    # The installed spec as an OAuth discovery trust anchor; any chat interface
    # can raise the banner that triggers it.
    "kiro_crew/mcp_oauth_discovery.py": [("mcp_oauth_discovery", "unknown")],
    "kiro_crew/mcp_server_policy.py": [("mcp_server_policy", "hook")],
    "kiro_crew/member_essential_context.py": [
        ("forward:operation", "forward:source"),
        ("member_essentials", "context"),
    ],
    "kiro_crew/session.py": [
        ("forward:operation", "forward:source"),
        ("resolve_agent_model", "unknown"),
    ],
    # The spawn gate walks every spec for the PARENT agent's
    # ``toolsSettings.subagent.availableAgents`` allowlist, and keeps a file the
    # reader refuses as unreadable (refuse) rather than as "no spec"; a denial
    # there belongs to the sub-agent surface that asked to spawn. The second
    # label is the same walk over the parent session's ``<project>/.kiro/agents``.
    "kiro_crew/subagent_parts/spawn_allowlists.py": [
        ("spawn_available_agents", "subagent"),
        ("spawn_available_agents_project", "subagent"),
    ],
    # `list_apps` confirms a contributed command's agent was actually registered by
    # reading the app's materialized `<app>--<agent>.json` -- a user-writable dir, so
    # it goes through the hardened reader; a denial belongs to the app listing.
    # A turn refused for an app-owned agent labels the refusal with the app's
    # `displayName`, read from the app-writable `app.json` the same way.
    # A session whose agent has no spec left names the app that declares it,
    # from that app's own source specs in its app-writable root.
    "kiro_crew/apps/manager_lookup.py": [
        ("app_agent_owner", "unknown"),
        ("app_command_agent_label", "unknown"),
        ("list_apps_command_agent", "unknown"),
    ],
    # A manifest's `commands[].agent` is checked against the names its own source
    # specs declare; those live in the app root, which the app can rewrite.
    "kiro_crew/apps/manifest_containment.py": [("app_manifest_agent_names", "unknown")],
    # A required run's spec check (step 3) reads the app's materialized agent; an
    # unreadable or linked file reads as not bounded, so the run refuses.
    "kiro_crew/required_harness.py": [("required_harness", "required_harness")],
    # The hook fingerprint a folder's project-hooks "on" is bound to.
    "kiro_crew/project_hooks_consent.py": [("project_hooks_fingerprint", "unknown")],
}


# Same contract for ``project_agent_names``: its sensitive-project-dir
# denial carries operation/source, so every scan-reaching call site must name
# its user-facing operation and interface channel. ``warm_project_agent_names``
# is pinned as forwarding -- a fixed literal there would erase the attribution
# of whichever surface requested the warm. ``cached_project_agent_names`` is
# absent by design: it is a pure in-memory lookup that performs no filesystem
# work and can never reach the denial log line.
_EXPECTED_PROJECT_NAMES_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/agent_parts/spec_rebuild.py": [("require_fork_governance", "unknown")],
    "kiro_crew/agent_discovery_parts/project_agents.py": [
        ("forward:operation", "forward:source"),
    ],
    "kiro_crew/config/loader_snapshots.py": [("project_declares_agent", "unknown")],
    "kiro_crew/dashboard/handlers/agents.py": [("api_kirocrew_agents", "dashboard")],
}


# The file scan under the name scan: most surfaces want the FILES, so they reach
# the refusal directly and must name themselves the same way. ``agent_parts/spec_lookup.py`` holds
# two lookups with different user-facing meanings (resolving a markdown spec for
# an agent, and deciding whether a checkout shadows a managed agent), so they are
# labelled apart. The in-module hop inside ``project_agent_names`` is pinned as
# forwarding: a literal there would erase the surface that asked.
_EXPECTED_PROJECT_FILES_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/acp/session_mcp.py": [("session_mcp_project_agent", "unknown")],
    "kiro_crew/agent_parts/spec_lookup.py": [
        ("agent_project_shadow", "unknown"),
        ("markdown_spec_lookup", "unknown"),
    ],
    # No ``kiro_crew/apps/manager_lookup.py`` entry: the app-command guard scans no
    # checkout, and reads the user level through the screened walk in
    # ``acp.managed_agent_shadow``, not through these roster helpers.
    # No ``kiro_crew/agent_discovery_parts/`` entry: ``list_agents`` and
    # ``project_agent_names`` decide sensitivity themselves (see
    # ``_EXPECTED_SCOPE_GUARD_CALL_SITE_LABELS``); a second verdict could disagree.
    "kiro_crew/cli_doctor_parts/model_section.py": [("doctor", "cli")],
    # The base-spec read and the shadow check are one surface's two questions
    # about the same checkout, so one label covers both.
    "kiro_crew/dashboard/side_readonly_spec.py": [
        ("side_readonly_spec", "dashboard"),
        ("side_readonly_spec", "dashboard"),
    ],
    "kiro_crew/member_essential_context.py": [("member_essentials", "context")],
    # The hook fingerprint a folder's project-hooks "on" is bound to.
    "kiro_crew/project_hooks_consent.py": [("project_hooks_fingerprint", "unknown")],
    # Slack's shared discovery helper forwards the operation its two routes name
    # (the listing, the name resolution); the channel is fixed, so it is a literal.
    "kiro_crew/slack/handler_runtime/agent_names.py": [("forward:operation", "slack")],
}


# The warm wrapper's own callers are held to the same contract: the wrapper
# forwards to ``project_agent_names``, so an unlabelled warm caller would land
# every denial on the wrapper's defaults -- and the warm path is the
# highest-traffic route to the scan (a chat turn's ``slot.project`` reaches it
# every turn), so it is exactly where attribution matters most.
_EXPECTED_WARM_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/dashboard/chat_api/agent_switch.py": [
        ("api_chat_slot_agent", "dashboard"),
        ("api_chat_slot_agent", "dashboard"),
    ],
    "kiro_crew/dashboard/chat_api/send_agent_guard.py": [("api_chat", "dashboard")],
    "kiro_crew/dashboard/chat_threads.py": [("thread_reply", "dashboard")],
    "kiro_crew/dashboard/chat_turn/turn_admission.py": [("chat_turn", "unknown")],
    "kiro_crew/dashboard/handlers/side.py": [("side_panel", "dashboard")],
    "kiro_crew/spawn_warm.py": [("spawn_warm", "unknown")],
}


# The user-level snapshot's warm wrapper, held to the same contract: it forwards
# to ``parsed_agent_specs``, so its one caller -- the background session's
# creation, which warms the snapshot so the provider factory's on-loop model
# lookup is a hit -- names the surface a denial during that first parse belongs
# to. The channel is ``unknown``: the background session serves several.
_EXPECTED_WARM_SPECS_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/cli_commands_eval.py": [("eval_agent", "cli")],
    "kiro_crew/session_background.py": [("ensure_background", "unknown")],
}


@file_facts.per_text
def _labelled_calls(
    text: str, targets: tuple[str, ...]
) -> list[tuple[str, str | None, str | None]]:
    """``(target, operation, source)`` for every call site of one of *targets*.

    A call that passes a target by reference (``asyncio.to_thread``, ``functools.partial``,
    an executor) counts too, with labels read from that handing-off call.
    """
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found: list[tuple[str, str | None, str | None]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr if isinstance(func, ast.Attribute) else ""
        )
        # The callee itself, or one the call hands off to be invoked elsewhere
        # (to_thread, partial, an executor). Positional only: a callee is never
        # passed by keyword in these shapes.
        named = {name, *(arg.id for arg in node.args if isinstance(arg, ast.Name))}
        labels: dict[str, str | None] = {"operation": None, "source": None}
        for kw in node.keywords:
            if kw.arg not in labels:
                continue
            if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                labels[kw.arg] = kw.value.value
            elif isinstance(kw.value, ast.Name) and kw.value.id == kw.arg:
                labels[kw.arg] = f"forward:{kw.value.id}"
        for target in targets:
            if target in named:
                found.append((target, labels["operation"], labels["source"]))
    return found


@functools.lru_cache(maxsize=1)
def _all_labelled_call_sites() -> dict[str, dict[str, list[tuple[str | None, str | None]]]]:
    """``{target: {path: label pairs}}`` for the whole inventory, from one pass over src/.

    ``test/source_corpus.py`` yields only files naming a target, matching
    NFKC-normalised identifiers as CPython does, so no site is hidden.
    """
    src = source_corpus.src_root().parent
    targets = tuple(_RATCHET_INVENTORY)
    sites: dict[str, dict[str, list[tuple[str | None, str | None]]]] = {
        target: {} for target in targets
    }
    for path, text in source_corpus.iter_candidate_sources(require_any=targets):
        for target, operation, source in _labelled_calls(text, targets):
            sites[target].setdefault(path.relative_to(src).as_posix(), []).append(
                (operation, source)
            )
    return sites


def _labelled_call_sites(target: str) -> dict[str, list[tuple[str | None, str | None]]]:
    """Return every *target* call site and its label pair."""
    return {
        path: sorted(pairs, key=lambda pair: tuple((item is not None, item or "") for item in pair))
        for path, pairs in _all_labelled_call_sites()[target].items()
    }


# The parsed-specs snapshot forwards attribution the same way: its cached read
# serves several surfaces, so a fixed literal inside it would erase which
# surface triggered a denial. Callers therefore name themselves at the call
# site, and the wrapper's own `_read_agent_spec` call is pinned as forwarding.
_EXPECTED_PARSED_SPECS_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    # Which declared names two or more specs claim, so their view's source is the
    # declared-name resolver's answer with ``agent.spec_pins`` applied.
    "kiro_crew/acp/skill_projection_parts/preparation.py": [("native_skill_projection", "acp")],
    "kiro_crew/agent_discovery_parts/skill_scope.py": [("agent_skill_globs", "unknown")],
    # ``cached_agent_specs`` is the on-loop face of the same snapshot: it
    # forwards its caller's labels into the pool-side refresh, so the surface
    # that asked still owns the denial. Pinned as forwarding, like the wrapper.
    # ``warm_agent_specs`` is the awaited face: it hands the parse to the pool
    # by reference and forwards for the same reason.
    "kiro_crew/agent_discovery_parts/spec_snapshot.py": [
        ("forward:operation", "forward:source"),
        ("forward:operation", "forward:source"),
    ],
    # The named-agent model resolver runs on the event loop from the provider
    # factory; it reads the snapshot so a warm call re-parses nothing, and keeps
    # the label its per-file hardened read carried.
    "kiro_crew/config/loader_config.py": [("load_config", "unknown")],
    # Which agents can answer as ``json_schema``: a refused spec withholds nothing.
    "kiro_crew/dashboard/crew_api_result_agents.py": [("crew_api_capabilities", "dashboard")],
    "kiro_crew/dashboard/handlers/_shared_skill_listing.py": [
        ("skills_loaded_by_agents", "dashboard")
    ],
    # The guide's diagnose probe lists the models agent specs pin; a refused spec
    # pins nothing usable, so the folding snapshot is the right reader.
    "kiro_crew/diagnose_probes.py": [("diagnose", "dashboard")],
    # The spawn tools' roster marks a user-level spec that mounts nothing. Every
    # tools/list builds it, so it reads the snapshot and a warm build parses nothing.
    "kiro_crew/mcp_tools/spawn_parts/schemas.py": [("spawn_roster", "subagent")],
    # Export/import warn about crew rows whose template this machine lacks.
    "kiro_crew/portability_templates.py": [("portability", "dashboard")],
}


# The ratchet's coverage: every attribution-labelled helper in the module, with
# its exact call-site inventory. Extending attribution to a new helper means
# adding it here so its callers keep the two vocabularies separate too.
# The declared-name scan serves the two surfaces that resolve an agent id
# through it when they find no ``<agent_id>.json``: the KAS projection that
# starts the session (through ``declared_spec_entry``, below, which also hands
# back the file it took), and the tool-policy read that session's managed MCP
# servers make. It reads specs it did not name in a user-writable directory, so
# every caller names the surface whose resolution the denial belongs to.
_EXPECTED_DECLARED_NAME_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/dashboard/handlers/sessions_parts/tool_policy.py": [
        ("session_tool_policy", "dashboard")
    ],
}


# The every-name walk: the tool-policy read's memo prefill, under the same label
# as the one-name scan it stands in for.
_EXPECTED_DECLARED_SPECS_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/dashboard/handlers/sessions_parts/tool_policy.py": [
        ("session_tool_policy", "dashboard")
    ],
    # The gateway-start copy of kiro-cli's MCP sign-ins serves no one channel.
    "kiro_crew/mcp_grant_import.py": [("mcp_grant_import", "unknown")],
}


# The strict reader serves surfaces that need the failure class (transient vs
# deterministic), not ``None``. The tool-policy read has two sites under one label:
# the direct read and the unreadable-spec sweep before "no policy". The crewmate
# prune re-reads a bound spec before deleting its row, so a failure must surface.
_EXPECTED_STRICT_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/acp/kas_agents.py": [("kas_agent_projection", "unknown")],
    # The one-time list of agent files that keep KAS's own mcp.json behaviour.
    "kiro_crew/acp/kas_mcp_json_legacy.py": [("kas_mcp_json_legacy", "unknown")],
    # The KAS session-start notice reads each agent the backend may skip.
    "kiro_crew/acp/kas_subagent_targets.py": [("kas_subagent_notice", "unknown")],
    "kiro_crew/acp/managed_agent_shadow.py": [("managed_agent_shadow", "unknown")],
    "kiro_crew/agent_materialization/conductor_agents.py": [
        ("conductor_spec_regeneration", "unknown"),
    ],
    "kiro_crew/host_import_ledger.py": [("host_hook_seed", "unknown")],
    # The pre-spawn repairs of the knowledge, guest and lite specs compare Crew's own
    # spec against its template; a link at the name is screened before it is followed.
    # Each repair names its own operation.
    "kiro_crew/agent_materialization/service_agents.py": [("forward:operation", "unknown")],
    # `kirocrew agent validate` reads each spec file it checks through the same gate.
    "kiro_crew/cli_agent_validate.py": [("agent_validate", "cli")],
    "kiro_crew/crewmate_prune_migration.py": [("crewmate_prune", "dashboard")],
    # Settings → Secrets lists the MCP servers whose env references each item; a
    # spec that fails to read marks the scan incomplete instead of reading empty.
    "kiro_crew/dashboard/handlers/secrets_usage.py": [("secrets_usage", "dashboard")],
    "kiro_crew/dashboard/handlers/sessions_parts/tool_policy.py": [
        ("session_tool_policy", "dashboard"),
        ("session_tool_policy", "dashboard"),
    ],
    "kiro_crew/doctor_deadpath.py": [("doctor", "cli")],
    "kiro_crew/execution_context.py": [("repair_session_execution", "unknown")],
    # The crewmate half of the same overlay pass reads each crewmate file, and the
    # export-shadowing check re-reads an app's own export to confirm its name.
    "kiro_crew/mcp_gateway/mate_overlays.py": [
        ("mcp_overlay_rewrite", "unknown"),
        ("mcp_overlay_rewrite", "unknown"),
    ],
    "kiro_crew/mcp_gateway/rewriter.py": [("mcp_overlay_rewrite", "unknown")],
    # The gateway-owned server's offer reads the same files for a spec that defines its
    # name; a file that fails to read counts as defining it (``owned_targets``).
    "kiro_crew/mcp_gateway/owned_targets.py": [("mcp_owned_target_names", "unknown")],
    # The value-free folder-use scan reads the same agent and crewmate files.
    "kiro_crew/mcp_gateway/folder_use.py": [("mcp_folder_facts", "unknown")],
    "kiro_crew/slack/handler_runtime/agent_names.py": [("slack_resolve_agent", "slack")],
    # A spawn refused because the parent's allowlist is unknown names each spec
    # the reader refused; this re-read keeps the error class for that text.
    "kiro_crew/subagent_parts/spawn_allowlists.py": [
        ("spawn_available_agents", "subagent"),
        ("spawn_available_agents_project", "subagent"),
    ],
}


# The guard those three paths share. It is not a reader -- it decides, and emits
# the denial row when the answer is "protected tree" -- but it is where the
# ``operation``/``source`` pair now reaches the log, so a literal written here in
# place of a forward would erase the asking surface from every denial the
# enclosing function records. ``list_agents`` is the one in-family caller that IS
# the surface, so its literals are the pinned exception.
_EXPECTED_SCOPE_GUARD_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/agent_discovery_parts/agent_roster.py": [("list_agents", "unknown")],
    "kiro_crew/agent_discovery_parts/project_agents.py": [
        ("forward:operation", "forward:source"),
        ("forward:operation", "forward:source"),
    ],
    # The reaper decides a recorded checkout's sensitivity once, then lists it
    # itself, so a failed listing keeps the file instead of reading as "no agents".
    "kiro_crew/dashboard/side_readonly_spec.py": [("side_readonly_reap", "unknown")],
    # The end-of-turn check stats each open chat's project, and asks first.
    "kiro_crew/dashboard/agent_folders.py": [("agent_folders_turn_end", "dashboard")],
}


_EXPECTED_TEMPLATE_SPEC_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    # The spec a claude session's envelope prompt comes from, chosen as the block chooses it.
    "kiro_crew/acp/claude_spec_prompt.py": [("agent_prompt", "acp")],
    # The agent prompt, and the ``includeCrossSessionContext`` key of the same spec.
    "kiro_crew/context_assembly/agent_spec.py": [
        ("agent_context_scope", "context"),
        ("agent_prompt", "context"),
    ],
    # Whether the agent mounts a tool that a block of its prompt names.
    "kiro_crew/context_assembly/session_tools.py": [("session_tools", "context")],
    "kiro_crew/member_essential_context.py": [("member_essentials", "context")],
}
_EXPECTED_LINKED_TEMPLATE_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/acp/session_mcp.py": [("session_mcp_servers", "unknown")],
    "kiro_crew/dashboard/side_readonly_spec.py": [
        ("side_readonly_reap", "unknown"),
        ("side_readonly_spec", "dashboard"),
    ],
    "kiro_crew/member_essential_context.py": [("forward:operation", "forward:source")],
    # Whether a run's background steps keep the chat's template (taskrunner, workflows).
    "kiro_crew/workflow_memory.py": [("inherited_step_agent", "unknown")],
}
_EXPECTED_DECLARED_ENTRY_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    "kiro_crew/acp/kas_agents.py": [("kas_agent_projection", "unknown")],
    "kiro_crew/agent_discovery_parts/spec_reads.py": [("forward:operation", "forward:source")],
}


_EXPECTED_DECLARED_CLAIM_CALL_SITE_LABELS: dict[str, list[tuple[str, str]]] = {
    # The KAS session start's held-file refusal, under the projection's label.
    "kiro_crew/acp/kas_agents.py": [("kas_agent_projection", "unknown")],
    # The kiro-cli view's source for a contested name, and the launch refusal for
    # handing kiro-cli the authored name of one.
    "kiro_crew/acp/skill_projection_parts/preparation.py": [("native_skill_projection", "acp")],
    "kiro_crew/agent_discovery_parts/agent_roster.py": [("agent_welcome_message", "unknown")],
    "kiro_crew/agent_discovery_parts/spec_reads.py": [("forward:operation", "forward:source")],
    "kiro_crew/agent_discovery_parts/skill_scope.py": [("agent_skill_globs", "unknown")],
    "kiro_crew/agent_materialization/fork_refresh.py": [("kiro_cli_launch_pin", "acp")],
    # The fenced linked-template read, and its unfenced check that the fence did
    # not set the pinned claimant aside.
    "kiro_crew/member_essential_context.py": [
        ("forward:operation", "forward:source"),
        ("forward:operation", "forward:source"),
    ],
    # The file a path reader and the pooled overlay follow for a pinned name.
    "kiro_crew/agent_parts/spec_lookup.py": [("session_agent_spec_path", "unknown")],
    "kiro_crew/mcp_gateway/session_servers.py": [("mcp_overlay_pin", "unknown")],
    # The start refusal for a contested name on the hosts that read their servers
    # from the session MCP read (R-SPEC-13).
    "kiro_crew/acp/session_mcp_spec_check.py": [("session_start_spec_check", "acp")],
    # The spawn roster's tool-less mark, judged on the claimant a spawn of the name runs.
    "kiro_crew/mcp_tools/spawn_parts/schemas.py": [("spawn_roster", "subagent")],
    "kiro_crew/dashboard/agent_spec_grants.py": [("tool_grants", "dashboard")],
}
_RATCHET_INVENTORY: dict[str, dict[str, list[tuple[str, str]]]] = {
    "declared_spec_claim": _EXPECTED_DECLARED_CLAIM_CALL_SITE_LABELS,
    "declared_spec_entry": _EXPECTED_DECLARED_ENTRY_CALL_SITE_LABELS,
    "linked_global_template_spec": _EXPECTED_LINKED_TEMPLATE_CALL_SITE_LABELS,
    "read_template_spec": _EXPECTED_TEMPLATE_SPEC_CALL_SITE_LABELS,
    "_project_scope_denied": _EXPECTED_SCOPE_GUARD_CALL_SITE_LABELS,
    "_read_agent_spec": _EXPECTED_CALL_SITE_LABELS,
    "iter_declared_specs": _EXPECTED_DECLARED_SPECS_CALL_SITE_LABELS,
    "parsed_agent_specs": _EXPECTED_PARSED_SPECS_CALL_SITE_LABELS,
    "project_agent_files": _EXPECTED_PROJECT_FILES_CALL_SITE_LABELS,
    "project_agent_names": _EXPECTED_PROJECT_NAMES_CALL_SITE_LABELS,
    "read_agent_spec_strict": _EXPECTED_STRICT_CALL_SITE_LABELS,
    "spec_by_declared_name": _EXPECTED_DECLARED_NAME_CALL_SITE_LABELS,
    "warm_agent_specs": _EXPECTED_WARM_SPECS_CALL_SITE_LABELS,
    "warm_project_agent_names": _EXPECTED_WARM_CALL_SITE_LABELS,
}


class TestCallSiteLabelRatchet:
    """Every direct reader call is enumerated and explicitly attributed."""

    @pytest.mark.parametrize("target", sorted(_RATCHET_INVENTORY))
    def test_every_call_site_carries_the_expected_label(self, target):
        assert _labelled_call_sites(target) == _RATCHET_INVENTORY[target]

    @pytest.mark.parametrize("target", sorted(_RATCHET_INVENTORY))
    def test_no_call_site_is_silently_unlabelled(self, target):
        for path, pairs in _labelled_call_sites(target).items():
            for operation, source in pairs:
                assert (
                    operation is not None
                ), f"{path} calls {target} without an explicit operation label"
                assert source is not None, f"{path} calls {target} without an explicit source label"
