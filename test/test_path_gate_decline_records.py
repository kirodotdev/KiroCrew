"""Each path gate that declines writes one DEBUG record naming why, and never the path.

A gate that compares path text can decline on a Windows spelling alone (separators,
``\\\\?\\``), so the record carries a reason word and booleans or counts: enough for
a support bundle to tell a spelling miss from a real escape, with no project or home
name in it. The gates' answers are unchanged.
"""

from __future__ import annotations

import logging
import ntpath
import posixpath
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent_scratch
from kiro_crew import atomic_write as aw
from kiro_crew import steering_plan, trust_patterns

_SECRET_NAME = "customer-acme"


def _records(caplog, name: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == name]


@pytest.fixture
def posix_paths(monkeypatch):
    # The gate's checks are ordered, so the reason depends on the path dialect:
    # pin POSIX so these inputs read the same on a Windows runner.
    monkeypatch.setattr(trust_patterns, "os", SimpleNamespace(path=posixpath))


@pytest.mark.parametrize(
    "tool, server, params, reason",
    [
        pytest.param("execute_bash", "", {"path": "/w/a"}, "not_builtin", id="not-builtin"),
        pytest.param("fs_write", "srv", {"path": "/w/a"}, "not_builtin", id="mcp-server"),
        pytest.param("fs_write", "", ["/w/a"], "no_dict", id="no-dict"),
        pytest.param("fs_write", "", {}, "not_one_path", id="no-path"),
        pytest.param("fs_write", "", {"path": "rel/a"}, "not_absolute", id="relative"),
        pytest.param("fs_write", "", {"path": "/w/a\x01"}, "control_char", id="control"),
    ],
)
def test_a_withheld_path_grant_names_its_reason(caplog, posix_paths, tool, server, params, reason):
    caplog.set_level(logging.DEBUG, logger=trust_patterns.__name__)
    assert trust_patterns.path_trust_target(tool, server, params) == ""
    assert _records(caplog, trust_patterns.__name__) == [f"path grant withheld: reason={reason}"]


def test_a_doubled_separator_is_not_a_separator_spelling(caplog, posix_paths):
    caplog.set_level(logging.DEBUG, logger=trust_patterns.__name__)
    path = f"/w//{_SECRET_NAME}.txt"
    assert trust_patterns.path_trust_target("fs_write", "", {"path": path}) == ""
    assert _records(caplog, trust_patterns.__name__) == [
        "path grant withheld: reason=not_normal_form differs_only_by_separator=False"
    ]


def test_a_forward_slash_windows_path_is_withheld_as_a_separator_spelling(caplog, monkeypatch):
    # ntpath.normpath rewrites "/" to "\\", which is the Windows case the record names.
    monkeypatch.setattr(trust_patterns, "os", SimpleNamespace(path=ntpath))
    caplog.set_level(logging.DEBUG, logger=trust_patterns.__name__)
    path = f"C:/w/{_SECRET_NAME}.txt"
    assert trust_patterns.path_trust_target("fs_write", "", {"path": path}) == ""
    records = _records(caplog, trust_patterns.__name__)
    assert records == ["path grant withheld: reason=not_normal_form differs_only_by_separator=True"]
    assert _SECRET_NAME not in records[0]


def test_a_granted_path_writes_no_record(caplog, tmp_path):
    caplog.set_level(logging.DEBUG, logger=trust_patterns.__name__)
    target = str(tmp_path / "a.txt")
    assert trust_patterns.path_trust_target("fs_write", "", {"path": target}) == target
    assert _records(caplog, trust_patterns.__name__) == []


def test_a_kept_scratch_value_names_its_key_and_no_value(caplog, tmp_path):
    caplog.set_level(logging.DEBUG, logger=agent_scratch.__name__)
    outside = str(tmp_path / _SECRET_NAME)
    env = {"TMPDIR": outside, "PATH": "/usr/bin"}
    assert agent_scratch.drop_inherited_scratch_env(env) == ()
    assert env["TMPDIR"] == outside
    records = [m for m in _records(caplog, agent_scratch.__name__) if "scratch env" in m]
    assert records == [
        "scratch env kept: key=TMPDIR under_root=False equal_after_prefix_strip=False"
    ]


def test_a_dropped_scratch_value_writes_no_kept_record(caplog):
    caplog.set_level(logging.DEBUG, logger=agent_scratch.__name__)
    env = {"TMPDIR": str(agent_scratch.scratch_root() / "runtime-1")}
    assert agent_scratch.drop_inherited_scratch_env(env) == ("TMPDIR",)
    assert not [m for m in _records(caplog, agent_scratch.__name__) if "scratch env kept" in m]


def test_a_prefixed_value_under_the_root_reads_as_a_prefix_spelling(caplog, monkeypatch):
    root = Path("/scratch-root")
    monkeypatch.setattr(agent_scratch, "scratch_root", lambda: root)
    caplog.set_level(logging.DEBUG, logger=agent_scratch.__name__)
    env = {"TMP": "\\\\?\\/scratch-root/runtime-1"}
    assert agent_scratch.drop_inherited_scratch_env(env) == ()
    assert _records(caplog, agent_scratch.__name__) == [
        "scratch env kept: key=TMP under_root=False equal_after_prefix_strip=True"
    ]


@pytest.fixture
def owned_home(tmp_path, monkeypatch):
    home = tmp_path / "datahome"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    return home


def test_a_parent_outside_every_owned_root_records_the_miss_once(owned_home, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=aw.__name__)
    outside = tmp_path / _SECRET_NAME
    outside.mkdir()
    target = outside / "token.json"
    # Same fallback as before: the walk to the first existing ancestor passes.
    aw.refuse_linked_parent(target)
    records = [m for m in _records(caplog, aw.__name__) if m.startswith("link anchor")]
    assert len(records) == 1
    assert records[0].startswith("link anchor not found: roots=")
    assert records[0].endswith(" resolved=True")
    assert _SECRET_NAME not in records[0]
    assert aw.anchored_parent(outside) is None


def test_no_owned_roots_records_zero_roots(monkeypatch, caplog, tmp_path):
    monkeypatch.setattr(aw, "_owned_roots", lambda: ())
    caplog.set_level(logging.DEBUG, logger=aw.__name__)
    assert aw._link_trust_anchor(tmp_path) is None
    assert _records(caplog, aw.__name__) == ["link anchor not found: roots=0"]


def test_a_parent_inside_the_owned_root_writes_no_record(owned_home, caplog):
    caplog.set_level(logging.DEBUG, logger=aw.__name__)
    assert aw._link_trust_anchor(owned_home / "sub") is not None
    assert not [m for m in _records(caplog, aw.__name__) if m.startswith("link anchor")]


def _project(tmp_path: Path, memory: str) -> Path:
    project = tmp_path / _SECRET_NAME
    project.mkdir()
    (project / "CLAUDE.md").write_text(memory, encoding="utf-8")
    return project


def test_an_import_that_is_not_a_file_is_recorded(tmp_path, caplog):
    project = _project(tmp_path, "@AGENTS.md\n")
    (project / "AGENTS.md").mkdir()
    caplog.set_level(logging.DEBUG, logger=steering_plan.__name__)
    assert steering_plan.claude_memory_imports_agents_md(str(project)) is False
    records = _records(caplog, steering_plan.__name__)
    assert records == ["claude import skipped: reason=not_a_file"]


def test_an_import_the_gate_refuses_is_recorded(tmp_path, caplog, monkeypatch):
    project = _project(tmp_path, "@AGENTS.md\n")
    (project / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    monkeypatch.setattr(steering_plan, "validate_file_path", lambda *_a, **_k: None)
    caplog.set_level(logging.DEBUG, logger=steering_plan.__name__)
    assert steering_plan.claude_memory_imports_agents_md(str(project)) is False
    assert _records(caplog, steering_plan.__name__) == [
        "claude import skipped: reason=gate_refused"
    ]


def test_the_memory_walk_records_a_skipped_import(tmp_path, caplog):
    project = _project(tmp_path, "@notes\n")
    (project / "notes").mkdir()
    caplog.set_level(logging.DEBUG, logger=steering_plan.__name__)
    found = steering_plan._claude_memory_targets(str(project))
    assert (project / "CLAUDE.md").resolve() in found
    assert "claude import skipped: reason=not_a_file" in _records(caplog, steering_plan.__name__)


def test_an_admitted_import_still_matches(tmp_path, caplog):
    project = _project(tmp_path, "@AGENTS.md\n")
    (project / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    caplog.set_level(logging.DEBUG, logger=steering_plan.__name__)
    assert steering_plan.claude_memory_imports_agents_md(str(project)) is True
    assert _records(caplog, steering_plan.__name__) == []
