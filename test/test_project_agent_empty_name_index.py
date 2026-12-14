"""A project spec declaring ``"name": ""`` enters the dispatchable index under no name.

kiro-cli names an agent by its declared ``name`` only and never by its filename:
it lists a ``"name": ""`` spec with an empty name and refuses ``--agent <stem>``
at ``session/set_mode``. So the spec has no name a session can run, and the index
the per-turn resolver, the spawn allowlist and the dashboard's project rows read
must hold neither ``""`` nor the filename for it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import agent_discovery
from kiro_crew.config.loader_snapshots import _project_declares_agent
from kiro_crew.subagent import _validate_agent

_DISCOVERY_LOGGER = "kiro_crew.agent_discovery"

# The AppleDouble header (RFC 1740): magic, version, filler.
_APPLE_DOUBLE = b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"\x00" * 16


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "checkout"
    (root / ".kiro" / "agents").mkdir(parents=True)
    agent_discovery.clear_project_agent_cache()
    agent_discovery.clear_list_agents_cache()
    yield root
    agent_discovery.clear_project_agent_cache()
    agent_discovery.clear_list_agents_cache()


def _agents(project: Path) -> Path:
    return project / ".kiro" / "agents"


def _write_json(project: Path, filename: str, data: object) -> Path:
    path = _agents(project) / filename
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _scan_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == _DISCOVERY_LOGGER
        and r.levelno >= logging.WARNING
        and "parsed 0" in r.getMessage()
    ]


def test_blank_declared_name_is_indexed_under_no_name(project: Path) -> None:
    spec = _write_json(project, "reviewer.json", {"name": "", "prompt": "Review."})
    _write_json(project, "writer.json", {"name": "writer", "prompt": "Write."})

    names = agent_discovery.project_agent_names(
        project, operation="api_kirocrew_agents", source="dashboard"
    )
    # GET /api/agents builds its project rows from this call, under these labels,
    # so the dashboard shows no blank row.
    assert names == frozenset({"writer"}), names

    agent_discovery.clear_project_agent_cache()
    asyncio.run(agent_discovery.warm_project_agent_names(project, operation="test"))
    assert agent_discovery.cached_project_agent_names(project) == frozenset({"writer"})

    assert agent_discovery._declared_project_agent_name(spec) is None
    # The roster still names the file by its stem; only the index leaves it out.
    assert agent_discovery.project_agent_name(spec) == "reviewer"
    assert _project_declares_agent("reviewer", str(project)) is False


def test_blank_named_spec_spawn_keeps_its_refusal(project: Path, tmp_path: Path) -> None:
    _write_json(project, "reviewer.json", {"name": "", "prompt": "Review."})
    asyncio.run(agent_discovery.warm_project_agent_names(project, operation="test"))
    bare = tmp_path / "bare"
    (bare / ".kiro" / "agents").mkdir(parents=True)
    asyncio.run(agent_discovery.warm_project_agent_names(bare, operation="test"))

    agent, error, code = _validate_agent("reviewer", str(project))

    assert (agent, code) == ("", "agent_not_found")
    assert error.startswith("agent 'reviewer' not found")
    # The same refusal as a checkout that declares nothing at all.
    assert (agent, error, code) == _validate_agent("reviewer", str(bare))


@pytest.mark.parametrize(
    ("filename", "content", "expected"),
    [
        ("x.json", {"name": "planner"}, {"planner"}),
        ("x.json", {"prompt": "no name key"}, {"x"}),
        ("x.json", {"name": None}, {"x"}),
        ("x.json", {"name": 5}, {"x"}),
        ("x.json", {"name": "  "}, {"  "}),
        ("x.md", "---\nname: planner2\n---\nYou plan.\n", {"planner2"}),
        ("x.md", "---\nname:\n---\nYou plan.\n", {"x"}),
        ("x.md", '---\nname: ""\n---\nYou plan.\n', {""}),
        ("x.json", "{not json", set()),
        ("._x.json", _APPLE_DOUBLE, set()),
    ],
    ids=[
        "declared",
        "missing",
        "null",
        "non-string",
        "whitespace",
        "markdown",
        "empty-yaml",
        "markdown-blank-string",
        "unparseable",
        "sidecar",
    ],
)
def test_other_name_forms_keep_their_index_entry(
    project: Path, filename: str, content: object, expected: set[str]
) -> None:
    path = _agents(project) / filename
    if isinstance(content, bytes):
        path.write_bytes(content)
    elif isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_text(json.dumps(content), encoding="utf-8")

    names = agent_discovery.project_agent_names(project, operation="test", source="unknown")

    assert names == frozenset(expected)


def test_all_blank_named_folder_fires_the_scan_warning(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _write_json(project, "a.json", {"name": ""})
    _write_json(project, "b.json", {"name": ""})

    with caplog.at_level(logging.DEBUG, logger=_DISCOVERY_LOGGER):
        names = agent_discovery.project_agent_names(project, operation="test", source="unknown")

    assert names == frozenset()
    warnings = _scan_warnings(caplog)
    assert len(warnings) == 1
    assert warnings[0].args[0] == 2
    assert str(_agents(project)) in warnings[0].getMessage()
    # The warning's "enable debug logging" advice names each blank-named file.
    blank = [
        r
        for r in caplog.records
        if r.name == _DISCOVERY_LOGGER and "declares a blank name" in r.getMessage()
    ]
    assert sorted(Path(r.args[0]).name for r in blank) == ["a.json", "b.json"]
