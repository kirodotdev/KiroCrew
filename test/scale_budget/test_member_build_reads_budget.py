"""Member build budget: one root table and one read of each file per Bot essentials build.

Every Bot follow-up turn builds the member's essentials
(``ContextBuilder._build_v2_essentials``). Its steps screen paths against managed
memory and member state, and read the template's agent spec, the Bot's Soul and the
chat's metadata line. The screen ahead of the documents and each document read read
their own root table, so every admin and workspace root went through the path gate
once per table, and two steps read each of the spec, the Soul and the metadata line.

These tests build one warm Bot follow-up prompt and count product work inside the
essentials build only: root tables read for the screen (the strict table a template
fence reads for its own lookup is not one of them), roots resolved, spec files read,
Soul records read and metadata lines read. One build reads one table and each file
once, whether the Bot's template is the project's override, the user's own or a
crewmate's, and the next build reads all of them again.
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import member_essential_context_helpers
import pytest

from kiro_crew import agent_discovery
from kiro_crew import member_essential_context as mec
from kiro_crew import members
from kiro_crew.config.loader_document import update_config_locked
from kiro_crew.context import ContextBuilder
from kiro_crew.history import ConversationLog

from .conftest import harness_fail

pytestmark = pytest.mark.scale_budget

env = member_essential_context_helpers.env
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders

#: The Bot's own chat: a dashboard chat, so the build's pinned-memory check reads its line.
SESSION_KEY = "dashboard:member-writer"
#: Workspaces besides the default folder, each a root the screen resolves.
WORKSPACES = 4
SOUL = "Focus: answer in short plain sentences."


@dataclass
class _BuildWork:
    """Product work done inside essentials builds, by what it read."""

    tables: int = 0
    roots: Counter = field(default_factory=Counter)
    specs: Counter = field(default_factory=Counter)
    souls: Counter = field(default_factory=Counter)
    lines: Counter = field(default_factory=Counter)

    def reads(self) -> dict[str, Counter]:
        return {"roots": self.roots, "specs": self.specs, "souls": self.souls, "lines": self.lines}


def _count_build_work(monkeypatch: pytest.MonkeyPatch, soul_path: Path) -> _BuildWork:
    """Count work while an essentials build runs on this test's thread.

    Every patch is seen by every thread of the worker, so only calls on this thread,
    inside ``_build_v2_essentials``, count.
    """
    work = _BuildWork()
    owner = threading.get_ident()
    depth = [0]

    def inside() -> bool:
        return depth[0] > 0 and threading.get_ident() == owner

    real_build = ContextBuilder._build_v2_essentials
    real_table = mec._managed_root_table
    real_root = mec._comparable_root
    real_spec = agent_discovery._read_spec_bytes
    real_bytes = members.read_bytes_with_retry
    real_line = ConversationLog._read_metadata_status

    def build(self: Any, *args: Any, **kwargs: Any) -> str:
        depth[0] += 1
        try:
            return real_build(self, *args, **kwargs)
        finally:
            depth[0] -= 1

    def table(**kwargs: Any) -> Any:
        if inside() and not kwargs.get("refuse_unverifiable"):
            work.tables += 1
        return real_table(**kwargs)

    def root(path: Path, **kwargs: Any) -> Path:
        if inside() and not kwargs.get("refuse_unverifiable"):
            work.roots[path] += 1
        return real_root(path, **kwargs)

    def spec(real: Path, **kwargs: Any) -> bytes:
        if inside():
            work.specs[real] += 1
        return real_spec(real, **kwargs)

    def record(path: Any, *args: Any, **kwargs: Any) -> bytes:
        if inside() and Path(path) == soul_path:
            work.souls[path] += 1
        return real_bytes(path, *args, **kwargs)

    def line(log: Any, key: str) -> Any:
        if inside():
            work.lines[key] += 1
        return real_line(log, key)

    monkeypatch.setattr(ContextBuilder, "_build_v2_essentials", build)
    monkeypatch.setattr(mec, "_managed_root_table", table)
    monkeypatch.setattr(mec, "_comparable_root", root)
    monkeypatch.setattr(agent_discovery, "_read_spec_bytes", spec)
    monkeypatch.setattr(members, "read_bytes_with_retry", record)
    monkeypatch.setattr(ConversationLog, "_read_metadata_status", line)
    return work


def _bot_chat(env) -> Path:
    """Give the Bot workspaces, a Focus and a chat; return the Focus record's path."""

    def mutate(doc: dict) -> dict:
        workspaces = doc.setdefault("workspaces", {})
        for index in range(WORKSPACES):
            name = f"member-peer{index:02d}"
            workspaces[name] = {"dir": f"workspace-{name}"}
            (mec.config_dir() / f"workspace-{name}").mkdir(parents=True, exist_ok=True)
        return doc

    update_config_locked(mutate=mutate)
    members.write_member_soul(env.member, member="writer", text=SOUL, enabled=True)
    ConversationLog().append(SESSION_KEY, "user", "Draft the launch note.")
    return members.member_soul_path(env.member)


def _follow_up(env) -> str:
    message, _ = env.builder.build_message(
        "Continue",
        False,
        SESSION_KEY,
        memory_store=env.store,
        member=env.member,
        project=str(env.project),
    )
    return message


def _place_template(env, layout: str) -> None:
    """Move the Bot's template from the project's override to the user's or a crewmate's folder.

    A user-level or crewmate template is found by a scan that reads it under the
    lookup's own labels before the build reads it under its own. The user's folder
    also holds the default ``kirocrew`` spec, as every data home does, which the build
    looks up by name too.
    """
    if layout == "project":
        return
    from kiro_crew.config.paths import mate_agents_dir

    user = Path.home() / ".kiro" / "agents"
    folder = user if layout == "user" else mate_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    source = env.project / ".kiro" / "agents" / "writer-template.json"
    (folder / "writer-template.json").write_bytes(source.read_bytes())
    source.unlink()
    if layout == "user":
        (user / "kirocrew.json").write_text(
            json.dumps({"name": "kirocrew", "prompt": "Default agent."}), encoding="utf-8"
        )


def _warm_build_work(
    env, monkeypatch: pytest.MonkeyPatch, builds: int = 1, layout: str = "project"
) -> _BuildWork:
    _place_template(env, layout)
    soul_path = _bot_chat(env)
    _follow_up(env)  # warm: the first build of a process reads more than a turn does
    work = _count_build_work(monkeypatch, soul_path)
    for _ in range(builds):
        message = _follow_up(env)
        if any(
            text not in message
            for text in ("Project rules: run the review checks.", SOUL, "Bound Soul:")
        ):
            harness_fail("the follow-up build did not read AGENTS.md, the Focus and the template")
    empty = [name for name, reads in work.reads().items() if not reads]
    if not work.tables or empty:
        harness_fail(f"the essentials build read no tables or none of {empty}")
    return work


@pytest.mark.parametrize("layout", ["project", "user", "mate"])
def test_one_essentials_build_reads_one_root_table_and_each_file_once(env, monkeypatch, layout):
    work = _warm_build_work(env, monkeypatch, layout=layout)
    assert work.tables == 1
    for name, reads in work.reads().items():
        assert set(reads.values()) == {1}, (name, reads)
    # Every configured workspace and the default folder are roots of the one table.
    assert len(work.roots) >= WORKSPACES + 1


def test_the_next_build_reads_the_table_and_every_file_again(env, monkeypatch):
    work = _warm_build_work(env, monkeypatch, builds=2)
    assert work.tables == 2
    for name, reads in work.reads().items():
        assert set(reads.values()) == {2}, (name, reads)


def test_a_build_with_no_member_reads_no_root_table(env, monkeypatch):
    work = _count_build_work(monkeypatch, _bot_chat(env))
    assert env.builder._build_v2_essentials(env.store, member="", project=str(env.project)) == ""
    assert (work.tables, sum(work.roots.values())) == (0, 0)
