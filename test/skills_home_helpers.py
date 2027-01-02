"""One home with skills in every scope and agents from every source, for the skills list tests.

``fill_home`` writes what ``GET /api/skills`` reads: crew, user and project skills, among them
broken, empty, linked, doubled, dangling and non-ASCII ones, and agent specs in both formats
and both scopes with every spelling of a ``skill://`` mapping. ``age`` gives every file one
old modification time, so any later write moves its stamp whatever the clock reads.
``unreadable`` is a file that cannot be read for a moment, ``edition_hiding`` an edition
whose masks fail for a moment.
"""

from __future__ import annotations

import builtins
import errno
import io
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest

from kiro_crew.platform import context
from kiro_crew.testing.links import make_dir_link

#: A modification time no write in a test can give a file again.
OLD_NS = 1_700_000_000_000_000_000


class SkillsHome(NamedTuple):
    """The folders a test changes."""

    home: Path
    crew: Path
    user: Path
    agents: Path
    project: Path
    outside: Path

    @property
    def project_skills(self) -> Path:
        return self.project / ".kiro" / "skills"

    @property
    def project_agents(self) -> Path:
        return self.project / ".kiro" / "agents"


def skill_text(name: str, description: str = "", extra: str = "") -> str:
    return f"---\nname: {name}\ndescription: {description}\n{extra}---\nbody of {name}\n"


def write_skill(root: Path, name: str, description: str = "", extra: str = "") -> Path:
    """``root/name/SKILL.md``; returns the file."""
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(skill_text(name, description, extra), encoding="utf-8")
    return path


def write_agent(folder: Path, name: str, *resources: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.json"
    path.write_text(json.dumps({"name": name, "resources": list(resources)}), encoding="utf-8")
    return path


def read_agents_from(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    """Both names the code reads the agents folder by; the test floor pins each elsewhere."""
    monkeypatch.setattr("kiro_crew.config.paths._agents_dir_override", lambda: folder)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", folder)


def age(*roots: Path) -> None:
    """Give everything below *roots* one old modification time; links are not followed."""
    follow = os.utime in os.supports_follow_symlinks
    for root in roots:
        for folder, _folders, files in os.walk(root, topdown=False):
            for name in files:
                path = os.path.join(folder, name)
                if os.path.islink(path) and not follow:
                    continue
                if follow:
                    os.utime(path, ns=(OLD_NS, OLD_NS), follow_symlinks=False)
                else:
                    os.utime(path, ns=(OLD_NS, OLD_NS))
            os.utime(folder, ns=(OLD_NS, OLD_NS))


@contextmanager
def unreadable(monkeypatch: pytest.MonkeyPatch, path: Path) -> Iterator[list[str]]:
    """Until the block ends no open and no listing of *path* succeeds; yields those refused.

    ``os.stat`` still answers, and nothing about *path* changes when the block ends. So it is
    with a file another program holds (Windows), with a process that is out of descriptors
    and with a disk or a mount that is away for a moment.
    """
    target = os.path.realpath(path)
    refused: list[str] = []

    def names_it(file: Any, folder: int | None) -> bool:
        if not isinstance(file, (str, os.PathLike)):
            return False
        if folder is None:
            return os.path.realpath(file) == target
        return os.fspath(file) == path.name and os.path.samestat(
            os.fstat(folder), os.stat(path.parent)
        )

    def guard(module: Any, name: str) -> None:
        real: Callable[..., Any] = getattr(module, name)

        def call(file: Any = ".", *args: Any, **kwargs: Any) -> Any:
            if names_it(file, kwargs.get("dir_fd")):
                refused.append(name)
                raise OSError(errno.EIO, os.strerror(errno.EIO), str(path))
            return real(file, *args, **kwargs)

        patch.setattr(module, name, call)
        # Code asks these sets by function whether a call takes a descriptor.
        for taken in ("supports_dir_fd", "supports_fd"):
            if real in getattr(os, taken):
                patch.setattr(os, taken, getattr(os, taken) | {call})

    with monkeypatch.context() as patch:
        for module, name in (
            (builtins, "open"),
            (io, "open"),
            (os, "open"),
            (os, "listdir"),
            (os, "scandir"),
        ):
            guard(module, name)
        yield refused


def fill_home(home: Path, project: Path, outside: Path) -> SkillsHome:
    at = SkillsHome(
        home=home,
        crew=home / ".kiro" / "crew" / "skills",
        user=home / ".kiro" / "skills",
        agents=home / ".kiro" / "agents",
        project=project,
        outside=outside,
    )
    # Crew skills: nested, non-ASCII, for the user only, and files the parser must survive.
    write_skill(at.crew, "alpha", "first")
    write_skill(at.crew, "group/nested", "one level down")
    write_skill(at.crew, "überblick", "Übersicht 技能 ✓")
    write_skill(at.crew, "mine", "not for a model", "disable-model-invocation: true\n")
    for name, raw in {
        "broken-front": b"---\nname: [unclosed\ndescription: x\n---\nbody\n",
        "empty": b"",
        "no-front": b"just text\n",
        "not-text": b"\xff\xfe\x00\x01---\n",
    }.items():
        (at.crew / name).mkdir()
        (at.crew / name / "SKILL.md").write_bytes(raw)
    # User skills: a crew name again, two links to one folder, a link to nothing, no skill.
    write_skill(at.user, "alpha", "the same name as a crew skill")
    write_skill(at.user, "beta", "second")
    write_skill(at.user, "技能", "named in another script")
    write_skill(outside, "shared", "linked from two names")
    for name in ("linked", "twin"):
        make_dir_link(at.user / name, outside / "shared")
    (outside / "later").mkdir()
    make_dir_link(at.user / "dangling", outside / "later")
    (outside / "later").rmdir()
    (at.user / "no-skill").mkdir()
    (at.user / "no-skill" / "README.md").write_text("x", encoding="utf-8")
    (at.user / "odd" / "SKILL.md").mkdir(parents=True)
    # Project skills: one of its own, one that leads out of the project.
    write_skill(at.project_skills, "gamma", "third")
    make_dir_link(at.project_skills / "escape", outside / "shared")
    # Agents: every spelling of a mapping, both formats, a broken and a linked spec.
    write_agent(at.agents, "all-user", "skill://~/.kiro/skills/*/SKILL.md")
    write_agent(at.agents, "one", f"skill://{at.crew}/alpha/SKILL.md")
    write_agent(at.agents, "relative", "skill://.kiro/skills/**/SKILL.md")
    write_agent(at.agents, "by-link", f"skill://{at.user}/twin/SKILL.md")
    write_agent(at.agents, "unmapped", "file://README.md")
    (at.agents / "broken.json").write_text("{", encoding="utf-8")
    (at.agents / "written.md").write_text(
        "---\nname: written\nresources:\n"
        "  - skill://~/.kiro/crew/skills/group/**/SKILL.md\n---\nprompt\n",
        encoding="utf-8",
    )
    write_agent(at.project_agents, "local", "skill://.kiro/skills/gamma/SKILL.md")
    age(at.crew, at.user, at.agents, project, outside)
    return at


def edition_hiding(monkeypatch: pytest.MonkeyPatch, secret: str) -> list[str]:
    """An edition whose masks hide *secret*. They fail until the returned list is cleared."""
    failing = ["rule file gone"]

    def redact(text: str) -> str:
        if failing:
            raise RuntimeError(failing[0])
        return text.replace(secret, "[HIDDEN]")

    edition = SimpleNamespace(credentials=SimpleNamespace(redact=redact))
    monkeypatch.setattr(context, "current_context", lambda: edition)
    return failing
