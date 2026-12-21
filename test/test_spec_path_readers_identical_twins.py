"""Readers that resolve an agent spec by path take identical same-name specs as one.

A package installer can write one spec under two names (``acme-helper.json``
beside ``local-acme-helper.json``). The session, its start check and the parse
readers take such twins as the one spec a single copy is. A Bot's
essential-context template read, a read-only side session's base and a workflow
step's inherited template must read them the same way. Differing copies with no
pin, a broken pin, and twins of a Crew service agent, whose spec folder is not the
user level, are still refused.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew import agent_spec_pins
from kiro_crew.agent_files import MATE_WORKER_AGENT_FILENAME
from kiro_crew.dashboard import side_readonly_spec
from kiro_crew.kiro_cli import SPEC_PERMISSIONS_MIN_VERSION
from kiro_crew.member_essential_context import MemberEssentialContextError, read_template_spec
from kiro_crew.workflow_memory import inherited_step_agent

_SPEC = {"name": "helper", "prompt": "p", "tools": ["*"]}
_TWINS = ("acme-helper.json", "local-acme-helper.json", "zeta-helper.json")
_REFUSED = "refused"


def _bot_template(name: str, agents_dir: Path) -> str:
    """The prompt a Bot's essential context reads from its template *name*."""
    try:
        resolved = read_template_spec(name, None, operation="test", source="context")
    except MemberEssentialContextError:
        return _REFUSED
    assert resolved is not None and resolved[1] is not None
    return str(resolved[1]["prompt"])


def _side_session_base(name: str, agents_dir: Path) -> str:
    """The prompt the read-only side session derived from *name* carries."""
    try:
        published = side_readonly_spec.publish_readonly_spec(name)
    except side_readonly_spec.ReadOnlySpecError as exc:
        assert exc.code == "base_spec_unreadable"
        return _REFUSED
    derived = json.loads((agents_dir / f"{published.name}.json").read_text(encoding="utf-8"))
    return str(derived["prompt"])


def _workflow_step(name: str, agents_dir: Path) -> str:
    """The agent a workflow step of a chat on template *name* runs; ``""`` is the default."""
    execution = SimpleNamespace(selection_kind="template", member_id=None, template_id=name)
    return inherited_step_agent(execution)  # type: ignore[arg-type]


_READERS: list[tuple[Callable[[str, Path], str], str, str]] = [
    (_bot_template, "p", _REFUSED),
    (_side_session_base, "p", _REFUSED),
    (_workflow_step, "helper", ""),
]
_IDS = ["bot-template", "side-session-base", "workflow-step"]


@pytest.fixture(name="agents_dir")
def _agents_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    registry = tmp_path / "agents"
    registry.mkdir()
    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", registry)
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {})
    # Each reader's own gates, held still so only the spec resolution decides.
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda _agent: None)
    monkeypatch.setattr(side_readonly_spec, "_refresh_materialized_snapshot", lambda: None)
    monkeypatch.setattr(
        "kiro_crew.kiro_cli.installed_kiro_cli_version", lambda: SPEC_PERMISSIONS_MIN_VERSION
    )
    return registry


def _write(directory: Path, file_names: tuple[str, ...], spec: dict) -> None:
    for file_name in file_names:
        (directory / file_name).write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize("count", [1, 2, 3], ids=["one-copy", "two-identical", "three-identical"])
@pytest.mark.parametrize(("reader", "one_spec", "refused"), _READERS, ids=_IDS)
def test_identical_copies_read_as_the_one_spec(
    agents_dir: Path, reader, one_spec: str, refused: str, count: int
) -> None:
    _write(agents_dir, _TWINS[:count], _SPEC)

    assert reader("helper", agents_dir) == one_spec


@pytest.mark.parametrize(("reader", "one_spec", "refused"), _READERS, ids=_IDS)
def test_differing_copies_with_no_pin_are_still_refused(
    agents_dir: Path, reader, one_spec: str, refused: str
) -> None:
    _write(agents_dir, _TWINS[:1], _SPEC)
    _write(agents_dir, _TWINS[1:2], {**_SPEC, "prompt": "other"})

    assert reader("helper", agents_dir) == refused


@pytest.mark.parametrize(("reader", "one_spec", "refused"), _READERS, ids=_IDS)
def test_a_broken_pin_on_identical_copies_is_still_refused(
    agents_dir: Path, monkeypatch: pytest.MonkeyPatch, reader, one_spec: str, refused: str
) -> None:
    monkeypatch.setattr(agent_spec_pins, "spec_pins", lambda: {"helper": "gone-helper.json"})
    _write(agents_dir, _TWINS[:2], _SPEC)

    assert reader("helper", agents_dir) == refused


@pytest.mark.parametrize(("reader", "one_spec", "refused"), _READERS, ids=_IDS)
def test_identical_copies_of_a_crew_service_name_read_no_user_level_file(
    agents_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reader,
    one_spec: str,
    refused: str,
) -> None:
    """The mate worker's folder is not the user level: twins there get no other file."""
    mates_dir = tmp_path / "mates" / "agents"
    mates_dir.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.config.paths.mate_agents_dir", lambda: mates_dir)
    worker = MATE_WORKER_AGENT_FILENAME.removesuffix(".json")
    spec = {**_SPEC, "name": worker}
    _write(mates_dir, (MATE_WORKER_AGENT_FILENAME, f"copy-{MATE_WORKER_AGENT_FILENAME}"), spec)
    # A user-level file declaring the name, which no read of the mates folder takes.
    _write(agents_dir, (MATE_WORKER_AGENT_FILENAME,), {**spec, "prompt": "elsewhere"})

    assert reader(worker, agents_dir) == refused
