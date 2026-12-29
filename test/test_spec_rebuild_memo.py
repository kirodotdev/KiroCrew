"""One agent-spec rebuild asks each repeated question once, and never keeps a stale grant.

``spec_rebuild_memo`` keeps the answers a rebuild's dozen specs share. These tests pin
both halves: the repeats are gone (each counts what a real rebuild asks), and an answer is
dropped as soon as what it was derived from moves, so a ceiling, profile or config change
that lands mid-rebuild still reaches every spec written after it.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import agent, build_reuse, spec_rebuild_memo
from kiro_crew.agent_files import (
    AGENT_FILENAME,
    TEAM_LEAD_AGENT_FILENAME,
    WORKER_AGENT_FILENAME,
)
from kiro_crew.agent_materialization import (
    auto_approve,
    conductor_agents,
    default_spec_commit,
    fork_refresh,
    grant_gate,
    mcp_sources,
    service_agents,
)
from kiro_crew.apps import manager
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewConfig, config_path
from kiro_crew.platform import context, governance, governance_profiles

CORE = "@kirocrew-core"


@pytest.fixture
def agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An agents folder of this test's own, with a launcher the managed servers can name."""
    launcher = tmp_path / "bin" / "kirocrew"
    launcher.parent.mkdir()
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    monkeypatch.setattr(agent, "_KIROCREW_BIN", str(launcher))
    folder = tmp_path / "agents"
    folder.mkdir()
    monkeypatch.setattr(agent, "KIRO_AGENTS_DIR", folder)
    return folder


def _specs(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.glob("*.json"))}


def _grants(folder: Path, name: str) -> list[str]:
    return json.loads((folder / name).read_text(encoding="utf-8"))["allowedTools"]


class TestOneRebuildAsksOnce:
    def test_each_grant_is_judged_once_while_nothing_moves(self, agents_dir, monkeypatch):
        agent.rebuild_agent_config()  # the first rebuild also creates the first crewmate
        judged: Counter[str] = Counter()
        real = governance._policy_may_skip_gate_now

        def count(ref: str) -> bool:
            judged[ref] += 1
            return real(ref)

        monkeypatch.setattr(governance, "_policy_may_skip_gate_now", count)
        agent.rebuild_agent_config()

        assert judged[CORE] == 1
        assert max(judged.values()) == 1, judged.most_common(3)

    def test_the_launcher_is_resolved_once_per_server(self, agents_dir, monkeypatch):
        agent.rebuild_agent_config()
        resolved: Counter[str] = Counter()
        real = agent._resolve_mcp_invocation

        def count(subcommand: str) -> tuple[str, list[str]]:
            resolved[subcommand] += 1
            return real(subcommand)

        monkeypatch.setattr(agent, "_resolve_mcp_invocation", count)
        agent.rebuild_agent_config()

        assert resolved["mcp-core"] == 1
        assert max(resolved.values()) == 1, resolved.most_common(3)

    def test_the_crew_config_is_not_loaded_once_per_spec(self, agents_dir, monkeypatch):
        agent.rebuild_agent_config()
        specs = len(_specs(agents_dir))
        loads: list[None] = []
        real = KiroCrewConfig.load.__func__

        def count(cls: type) -> KiroCrewConfig:
            loads.append(None)
            return real(cls)

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(count))
        agent.rebuild_agent_config()

        assert len(loads) < specs, f"{len(loads)} loads for {specs} specs"

    def test_a_spec_that_maps_no_moved_skill_is_read_once_by_the_two_migrations(
        self, agents_dir, tmp_path, monkeypatch
    ):
        skills = tmp_path / "skills"
        new = skills / "kirocrew-dev" / "babysit" / "SKILL.md"
        new.parent.mkdir(parents=True)
        new.write_text("---\nname: babysit\n---\n")
        monkeypatch.setattr("kiro_crew.skills.skills_dir", lambda: skills)
        old = f"skill://{(skills / 'babysit' / 'SKILL.md').as_posix()}"
        (agents_dir / "stays.json").write_text(
            json.dumps({"name": "stays", "resources": ["skill:///elsewhere/SKILL.md"]})
        )
        (agents_dir / "moves.json").write_text(json.dumps({"name": "moves", "resources": [old]}))
        reads: list[str] = []
        real = agent._read_agent_spec

        def count(path: Path, *, operation: str, **kwargs: Any) -> dict | None:
            if operation == "migrate_relocated_skill_uris":
                reads.append(path.name)
            return real(path, operation=operation, **kwargs)

        monkeypatch.setattr(agent, "_read_agent_spec", count)
        agent.rebuild_agent_config()

        assert reads == ["moves.json"]
        moved = json.loads((agents_dir / "moves.json").read_text(encoding="utf-8"))
        assert moved["resources"] == [f"skill://{new.as_posix()}"]


class TestTheAppNames:
    """``installed_app_names``, the listing a rebuild reads three times."""

    @staticmethod
    def _install(root: Path, folder: str, record: object) -> None:
        app = root / folder
        app.mkdir(parents=True)
        (app / "installed.json").write_text(json.dumps(record), encoding="utf-8")

    def test_it_names_what_the_full_listing_names(self, tmp_path, monkeypatch):
        root = tmp_path / "apps"
        self._install(root, "one", {"name": "one", "version": "1.0.0", "origin": "local"})
        self._install(root, "two", {"name": "two", "version": "1.0.0", "enabled": False})
        self._install(root, "damaged", ["not", "an", "object"])
        self._install(root, "nameless", {"version": "1.0.0"})
        monkeypatch.setattr(manager, "apps_dir", lambda: root)

        assert manager.installed_app_names() == ["one", "two"]
        assert [r["name"] for r in manager.list_apps() if r.get("name")] == ["one", "two"]

    def test_a_rebuild_builds_no_app_rows_and_scans_no_builtin(self, agents_dir, monkeypatch):
        def refuse(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("the rebuild asked for the full app listing")

        monkeypatch.setattr(manager, "list_apps", refuse)
        monkeypatch.setattr(manager, "detect_orphaned_builtins", refuse)
        agent.rebuild_agent_config()
        assert (agents_dir / AGENT_FILENAME).is_file()


class TestTheSpecsAreTheSame:
    def test_a_rebuild_with_the_memo_writes_the_bytes_one_without_it_writes(
        self, agents_dir, monkeypatch
    ):
        agent.rebuild_agent_config()
        agent.rebuild_agent_config()
        kept = _specs(agents_dir)

        monkeypatch.setattr(spec_rebuild_memo, "QUESTIONS", frozenset())
        for path in agents_dir.glob("*.json"):
            if path.name != AGENT_FILENAME:
                path.unlink()
        agent.rebuild_agent_config()

        assert _specs(agents_dir) == kept


def _save_config(**sections: Any) -> None:
    path = config_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    for section, values in sections.items():
        data.setdefault(section, {}).update(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


#: What withdraws the grant of ``@kirocrew-core``: an allow list that omits it.
_NARROW = {"mode": "allow", "allow": ["@other"]}


def _confirm_rule_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    _save_config(hooks={"confirm_tools": [CORE]})


def _profile_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    folder = governance_profiles._profiles_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "narrow.json").write_text(
        json.dumps({"name": "narrow", "mcp": _NARROW}), encoding="utf-8"
    )


def _ceiling_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    ceiling = governance.parse_policy(
        {"version": 1, "boot": {"fail_closed": False}, "mcp": _NARROW}
    )
    context.set_context(dataclasses.replace(context.current_context(), governance=ceiling))


def _reload_adopted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gateway's watcher takes up a config whose file moved before this rebuild began."""
    adopted = KiroCrewConfig.load()
    adopted.hooks = {**(adopted.hooks or {}), "confirm_tools": [CORE]}
    monkeypatch.setattr(live, "snapshot", lambda: adopted)


_MOVES = [_confirm_rule_saved, _profile_saved, _ceiling_installed, _reload_adopted]


def _spec() -> dict[str, Any]:
    server = {"command": "/bin/true", "args": [], "autoApprove": ["read"]}
    return {
        "name": "one",
        "tools": [CORE],
        "allowedTools": [CORE],
        "mcpServers": {CORE.removeprefix("@"): server},
    }


def _governed(tmp_path: Path) -> list[str]:
    config = _spec()
    auto_approve.govern_spec(config, agent_filename="one.json", source="test")
    return config["allowedTools"]


def _final_pass(tmp_path: Path) -> list[str]:
    config = _spec()
    auto_approve.final_ceiling_pass(config)
    return config["allowedTools"]


def _fork_pass(tmp_path: Path) -> list[str]:
    config = _spec()
    fork_refresh._apply_governance_passes(config, source="test")
    return config["allowedTools"]


def _derived(tmp_path: Path) -> list[str]:
    return agent.build_agent_config()["allowedTools"]


def _committed(tmp_path: Path) -> list[str]:
    """The commit filters the servers' own ``autoApprove``; its list was filtered before."""
    path, config = tmp_path / "one.json", _spec()
    default_spec_commit.write_default_spec(
        path,
        config,
        clean=True,
        gated_off=frozenset(),
        sources=mcp_sources.McpSources({}, {}, {}, set()),
        resolved=mcp_sources.ResolvedServers(set(), {}, {}),
        app_owned_at_start={},
        gate=grant_gate.Gate(grant_gate.servers_read(), lambda cmd, _env: (cmd, ""), True),
    )
    written = json.loads(path.read_text(encoding="utf-8"))
    (server,) = written["mcpServers"].values()
    return [CORE] if server.get("autoApprove") else []


_WRITERS = [_derived, _governed, _final_pass, _committed, _fork_pass]


class TestAMoveDuringARebuildIsSeen:
    """The memo must not hand a spec a grant that was withdrawn since it was judged."""

    @pytest.mark.parametrize("move", _MOVES, ids=lambda f: f.__name__.strip("_"))
    @pytest.mark.parametrize("writer", _WRITERS, ids=lambda f: f.__name__.strip("_"))
    def test_each_writer_checks_before_it_answers_from_memory(
        self, agents_dir, tmp_path, monkeypatch, writer: Callable[[Path], list[str]], move
    ):
        with spec_rebuild_memo.one_rebuild():
            assert CORE in writer(tmp_path), "nothing withholds the grant yet"
            kept = build_reuse.kept(("governance.may_skip_gate_now", CORE))
            assert kept is True, "the answer the writer must not reuse"
            move(monkeypatch)
            assert CORE not in writer(tmp_path)

    @pytest.mark.parametrize("move", _MOVES[:3], ids=lambda f: f.__name__.strip("_"))
    def test_a_move_mid_rebuild_reaches_every_later_spec(self, agents_dir, monkeypatch, move):
        agent.rebuild_agent_config()
        assert CORE in _grants(agents_dir, WORKER_AGENT_FILENAME)
        real = conductor_agents._install_conductor_agent

        def move_then_install(**kwargs: Any) -> bool:
            move(monkeypatch)
            return real(**kwargs)

        monkeypatch.setattr(conductor_agents, "_install_conductor_agent", move_then_install)
        agent.rebuild_agent_config()

        # Written before the move, from the answer that held then.
        assert CORE in _grants(agents_dir, TEAM_LEAD_AGENT_FILENAME)
        # Derived after it.
        assert CORE not in _grants(agents_dir, WORKER_AGENT_FILENAME)

    @pytest.mark.parametrize(
        "model_of",
        [
            lambda: service_agents._guest_agent_config()["model"],
            service_agents.knowledge_agent_model,
        ],
        ids=["guest", "knowledge"],
    )
    def test_a_spec_that_starts_from_its_model_reads_the_config_saved_last(
        self, agents_dir, model_of: Callable[[], str]
    ):
        """These specs ask nothing else first, so the read itself has to check."""
        _save_config(agent={"model": "model-one"})
        with spec_rebuild_memo.one_rebuild():
            assert model_of() == "model-one"
            _save_config(agent={"model": "model-two-saved-mid-rebuild"})
            assert model_of() == "model-two-saved-mid-rebuild"

    def test_unreadable_inputs_keep_nothing(self, monkeypatch):
        def broken() -> tuple:
            raise OSError("no config folder")

        monkeypatch.setattr("kiro_crew.config.load_memo.config_signature", broken)
        assert spec_rebuild_memo.grant_inputs() != spec_rebuild_memo.grant_inputs()


class TestTheBlock:
    """``build_reuse.one_rebuild`` alone."""

    def test_only_the_named_questions_are_kept(self):
        asked: list[str] = []

        def ask(name: str) -> str:
            asked.append(name)
            return name

        with build_reuse.one_rebuild(lambda: 0, frozenset({"kept"})):
            for _ in range(2):
                build_reuse.reuse(("kept",), lambda: ask("kept"), weight=lambda _: 1)
                build_reuse.reuse(("other",), lambda: ask("other"), weight=lambda _: 1)

        assert asked == ["kept", "other", "other"]

    def test_a_moved_input_drops_every_answer_at_the_next_check(self):
        inputs = [0]
        values = iter(("first", "second"))

        def ask() -> str:
            return build_reuse.reuse(("q",), lambda: next(values), weight=lambda _: 1)

        with build_reuse.one_rebuild(lambda: inputs[0], frozenset({"q"})):
            assert ask() == "first"
            build_reuse.drop_if_moved()
            assert ask() == "first"
            inputs[0] = 1
            build_reuse.drop_if_moved()
            assert ask() == "second"

    def test_an_outer_blocks_answer_never_reaches_a_rebuild(self):
        with build_reuse.one_build():
            build_reuse.reuse(("q",), lambda: "before", weight=lambda _: 1)
            with build_reuse.one_rebuild(lambda: 0, frozenset({"q"})):
                fresh = build_reuse.reuse(("q",), lambda: "now", weight=lambda _: 1)
            again = build_reuse.reuse(("q",), lambda: "after", weight=lambda _: 1)
        assert (fresh, again) == ("now", "before")

    def test_a_config_is_shared_by_a_rebuild_and_by_nothing_else(self):
        loads: list[None] = []

        def load() -> object:
            loads.append(None)
            return object()

        with build_reuse.one_build():
            assert build_reuse.rebuild_config(load) is not build_reuse.rebuild_config(load)
        with build_reuse.one_rebuild(lambda: 0, spec_rebuild_memo.QUESTIONS):
            assert build_reuse.rebuild_config(load) is build_reuse.rebuild_config(load)
        assert len(loads) == 3
