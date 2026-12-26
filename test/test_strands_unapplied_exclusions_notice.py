"""A strands session's start notice names the ``excludedTools`` entries it does not apply.

The strands array leaves out a server an ``excludedTools`` entry withholds whole. A
per-tool entry (``@srv/tool``) and a built-in's name reach nothing, so that tool stays
on; the session-start notice says so. Notice only: nothing is refused.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_STRANDS,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner


@pytest.fixture(autouse=True)
def _fresh_cache():
    spec_hooks._cache.clear()
    yield
    spec_hooks._cache.clear()


@pytest.fixture
def agents_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: d)
    return d


@pytest.fixture
def notices(monkeypatch) -> list:
    seen: list = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: seen.append(text),
    )
    return seen


def _write_spec(agents_dir: Path, **fields) -> None:
    spec = {"name": "a1", "prompt": "p", **fields}
    (agents_dir / "a1.json").write_text(json.dumps(spec), encoding="utf-8")


def _start(backend: str) -> None:
    client = SimpleNamespace(capabilities=capabilities_for(backend), cwd="")
    asyncio.run(
        chat_runner._prepare_spec_hooks(
            SimpleNamespace(), SimpleNamespace(), client, "a1", is_new=True
        )
    )


def test_a_strands_session_names_per_tool_and_builtin_exclusions(agents_dir, notices):
    _write_spec(agents_dir, excludedTools=["@srvA/secret_tool", "execute_bash"])
    _start(ACP_BACKEND_STRANDS)
    assert len(notices) == 1
    assert "excludedTools[@srvA/secret_tool]" in notices[0]
    assert "excludedTools[execute_bash]" in notices[0]


def test_whole_server_exclusions_are_not_named(agents_dir, notices):
    _write_spec(agents_dir, excludedTools=["@srvB", "@srvC/*", "@*", "@mcp"])
    _start(ACP_BACKEND_STRANDS)
    assert notices == []


def test_only_the_per_tool_entry_is_named_beside_a_whole_server_one(agents_dir, notices):
    _write_spec(agents_dir, excludedTools=["@srvB", "@srvA/secret_tool"])
    _start(ACP_BACKEND_STRANDS)
    assert len(notices) == 1
    assert "excludedTools[@srvA/secret_tool]" in notices[0]
    assert "@srvB]" not in notices[0]


def test_a_strands_spec_with_no_exclusions_gets_no_extra_line(agents_dir, notices):
    _write_spec(agents_dir)
    _start(ACP_BACKEND_STRANDS)
    assert notices == []


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_GOOSE])
def test_other_backends_crew_fires_hooks_for_are_unchanged(backend, agents_dir, notices):
    _write_spec(agents_dir, excludedTools=["@srvA/secret_tool", "execute_bash"])
    _start(backend)
    assert not any("excludedTools" in n for n in notices)


@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_CLAUDE])
def test_kiro_cli_and_claude_are_unchanged(backend, agents_dir, notices):
    _write_spec(agents_dir, excludedTools=["@srvA/secret_tool", "execute_bash"])
    _start(backend)
    assert not any("excludedTools" in n for n in notices)


def test_a_whole_server_exclusion_still_withholds_that_server():
    from kiro_crew.acp.default_crew_servers import withheld_whole

    spec = {"excludedTools": ["@srvB", "@srvA/secret_tool"]}
    assert withheld_whole(spec, ["srvA", "srvB"]) == frozenset({"srvB"})


def test_a_server_glob_and_a_star_are_named_since_strands_applies_neither_whole():
    from kiro_crew.providers.mirrors.strands import unapplied_excluded_tools

    spec = {"excludedTools": ["@git*", "*", "@srvB", "@srvC/*"]}
    assert unapplied_excluded_tools(spec) == ["@git*", "*"]


def test_builtin_selectors_are_named_since_no_server_carries_them():
    from kiro_crew.providers.mirrors.strands import unapplied_excluded_tools

    assert unapplied_excluded_tools({"excludedTools": ["@builtin", "@builtin/*"]}) == [
        "@builtin",
        "@builtin/*",
    ]


def test_a_non_chat_turn_on_strands_names_them_too(agents_dir):
    from kiro_crew.agent_sdk.spec_hooks import names_per_tool_exclusions_of

    client = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_STRANDS), cwd="")
    assert names_per_tool_exclusions_of(client) is True
    other = SimpleNamespace(capabilities=capabilities_for(ACP_BACKEND_KAS), cwd="")
    assert names_per_tool_exclusions_of(other) is False
