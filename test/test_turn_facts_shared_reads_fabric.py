"""A source that several of a turn's questions need is read once in the turn's one trip.

Whether a folder's hooks may run and which hook files the person has are asked by two to
four of the questions of one turn. Within its trip the first one reads and the others take
what it read; the next message's trip reads anew.
"""

from __future__ import annotations

import copy
import json
import os
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from turn_facts_helpers import engine_home_in, open_chat, trust_as_the_engine_does

from conftest import requires_symlinks
from kiro_crew import agent as agent_mod
from kiro_crew import kiro_cli_workspace_trust, platform_compat
from kiro_crew import project_hooks_consent as consent
from kiro_crew import sandbox_wrap
from kiro_crew.agent_discovery import shared_agents_dir_revision
from kiro_crew.agent_discovery_parts import dir_revision
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.hook_file_conversion import unread_hook_file_matchers
from kiro_crew.agent_sdk.project_hook_files import project_hook_files_for_gating
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.config import paths as paths_mod
from kiro_crew.hook_event_governance import hook_origin
from kiro_crew.turn_facts_fabric import _About, _take, once

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on", "ample_host_free_memory"),
    pytest.mark.timeout(150),
]


def _hook_file(folder: Path, command: str, **fields: Any) -> Path:
    """One hook for every message, as a v1 hook file in *folder*."""
    folder.mkdir(parents=True, exist_ok=True)
    hook = {
        "name": "notes",
        "trigger": "UserPromptSubmit",
        "action": {"type": "command", "command": command},
        **fields,
    }
    path = folder / "notes.json"
    path.write_text(json.dumps({"version": "v1", "hooks": [hook]}), encoding="utf-8")
    return path


@pytest.fixture
def reads(monkeypatch) -> Counter:
    """How often each source is read, by what it is."""
    seen: Counter = Counter()

    def counted(owner, name: str, what) -> None:
        real = getattr(owner, name)

        def call(*args, **kwargs):
            seen[what(*args)] += 1
            return real(*args, **kwargs)

        monkeypatch.setattr(owner, name, call)

    counted(consent, "_load", lambda: "the record of the choices")
    counted(consent, "_scan", lambda _folder: "the folder's hooks")
    counted(
        kiro_cli_workspace_trust, "kiro_cli_trusts_folder", lambda _folder: "the engine's own trust"
    )
    counted(spec_hooks, "_hook_file_bytes", lambda path, _root: f"the person's {path.name}")
    counted(Path, "is_symlink", lambda path: "a link?" if path.name == "scribe.json" else "")
    counted(dir_revision, "agents_dir_revision", lambda folder: f"a walk of {Path(folder).name}")
    # A young file's pin holds its bytes until it is old enough, and one walk more goes with it.
    monkeypatch.setattr(dir_revision, "_AGENTS_DIR_RACY_WINDOW_NS", 0)
    return seen


@pytest.mark.parametrize("choice", [True, None])
@pytest.mark.asyncio
async def test_a_turn_reads_each_source_once(tmp_path, monkeypatch, reads, choice):
    _hook_file(agent_mod.resolved_kiro_hooks_dir(), "echo own")
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    for name in ("scribe", "reader"):  # either may hand work to the other
        spec = {"name": name, "prompt": "p", "tools": ["*"]}
        (agents / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")
    project = tmp_path / "work"
    _hook_file(project / ".kiro" / "hooks", "echo folder")
    if choice:
        consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project, agent="scribe") as chat:
        await chat.say("please read the plan")
        for text in ("and say what is open", "who has the last word on it"):
            reads.clear()
            ran = (await chat.say(text)).hooks
            assert ran == (["echo own", "echo folder"] if choice else ["echo own"])
            del reads[""]
            assert dict(reads) == {
                "the record of the choices": 1,
                "the folder's hooks": 1,
                **({} if choice else {"the engine's own trust": 1}),
                "the person's notes.json": 1,
                f"a walk of {agents.name}": 1,
            }


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.asyncio
async def test_a_hook_read_after_a_save_is_not_taken_for_one_that_stood(monkeypatch, saved):
    """A hook is its person's own for the governance profiles only while the agent's file is
    as it was before the read. In a trip that is the trip's one walk of the folder."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)  # there no hook is pinned
    monkeypatch.setattr(sandbox_wrap, "_seal_began", 0.0)
    agents = paths_mod.kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)

    def save(command: str) -> None:
        spec = {"name": "scribe", "hooks": {"preToolUse": [{"command": command}]}}
        (agents / "scribe.json").write_text(json.dumps(spec), encoding="utf-8")

    save("echo one")
    _walk, _saved, (hooks, _lost, _skipped) = await _in_one_trip(
        lambda: shared_agents_dir_revision(agents),
        lambda: save("echo two") if saved else None,
        lambda: spec_hooks.crew_fired_spec_hooks("scribe"),
    )
    assert [hook.command for hook in hooks] == ["echo two" if saved else "echo one"]
    assert hook_origin(hooks[0]) == ("" if saved else "user")
    alone = spec_hooks.crew_fired_spec_hooks("scribe")[0]  # the next read walks anew
    assert hook_origin(alone[0]) == "user"


# ── one reader, several questions ──────────────────────────────────────────────


async def _in_one_trip(*questions: Callable[[], Any]) -> list[Any]:
    """What each of *questions* answers, asked one after the other in one turn's trip."""
    said: list[Any] = []
    slot = SimpleNamespace(memory_mode="persistent")
    about = _About(None, slot, "dashboard:chat-1", None, (), None)
    await _take(about, lambda _answers, _about: said.extend(ask() for ask in questions))
    return said


class _Shared:
    """A reader the way the real ones are written: it asks ``once`` at its top."""

    def __init__(self) -> None:
        self.read: list[str] = []
        self.fails = 0

    def __call__(self, name: str) -> str:
        if (said := once(self, name)) is not None:
            return said
        self.read.append(name)
        if self.fails:
            self.fails -= 1
            raise OSError(name)
        return f"{name} {len(self.read)}"


@pytest.mark.asyncio
async def test_the_first_question_of_a_trip_reads_and_the_next_trip_reads_anew():
    reader, another = _Shared(), _Shared()
    assert [reader("a"), reader("a")] == ["a 1", "a 2"]  # outside of a trip each call reads
    asked = [lambda: reader("a"), lambda: reader("b"), lambda: another("a"), lambda: reader("a")]
    assert await _in_one_trip(*asked) == ["a 3", "b 4", "a 1", "a 3"]
    assert await _in_one_trip(*asked) == ["a 5", "b 6", "a 2", "a 5"]


@pytest.mark.asyncio
async def test_a_read_that_raised_is_made_again_by_the_next_question():
    reader = _Shared()
    reader.fails = 1

    def first() -> str:
        with pytest.raises(OSError, match="a"):
            reader("a")
        return "raised"

    assert await _in_one_trip(first, lambda: reader("a")) == ["raised", "a 2"]


@pytest.mark.asyncio
async def test_what_a_read_notes_beside_its_value_reaches_every_question():
    _hook_file(
        agent_mod.resolved_kiro_hooks_dir(), "echo guard", trigger="PreToolUse", matcher="sh;rm"
    )

    def hooks_and_notes() -> tuple[list, list]:
        notes: list = []
        previous = unread_hook_file_matchers.get()
        unread_hook_file_matchers.set(notes)
        try:
            return spec_hooks.user_hook_files(), notes
        finally:
            unread_hook_file_matchers.set(previous)

    alone = hooks_and_notes()
    assert alone == ([], [("notes.json", "PreToolUse", "sh;rm")])
    assert await _in_one_trip(hooks_and_notes, hooks_and_notes) == [alone, alone]


@pytest.mark.asyncio
async def test_what_one_question_does_to_its_list_is_its_own(tmp_path):
    _hook_file(agent_mod.resolved_kiro_hooks_dir(), "echo own")
    _hook_file(tmp_path / ".kiro" / "hooks", "echo folder")
    consent.set_choice(tmp_path, True)

    def emptied() -> tuple[int, int]:
        hooks, scan = spec_hooks.user_hook_files(), ["of an earlier look"]
        consent._decide(str(tmp_path), scan)
        found = len(hooks), len(scan)
        hooks.clear()
        scan.clear()
        return found

    assert await _in_one_trip(emptied, emptied) == [(1, 1), (1, 1)]


# ── the same decision, for every state a folder can be in ──────────────────────


def _agent_of_the_folder(folder: Path) -> None:
    path = folder / ".kiro" / "agents" / "scribe.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    hooks = {"userPromptSubmit": [{"command": "echo agent"}]}
    path.write_text(json.dumps({"name": "scribe", "prompt": "p", "hooks": hooks}), "utf-8")


def _damaged_record(_folder: Path) -> None:
    consent.project_hooks_consent_path().write_text('{"folders": ', encoding="utf-8")


def _linked_twice(folder: Path) -> None:
    """A second name of the hook file, which the reader refuses, after the person said yes."""
    consent.set_choice(folder, True)
    os.link(folder / ".kiro" / "hooks" / "notes.json", folder / "elsewhere")


_STATES: dict[str, Callable[[Path], Any]] = {
    "nobody was asked": lambda folder: None,
    "turned on": lambda folder: consent.set_choice(folder, True),
    "turned off": lambda folder: consent.set_choice(folder, False),
    "changed since": lambda folder: (
        consent.set_choice(folder, True),
        _hook_file(folder / ".kiro" / "hooks", "echo other"),
    ),
    "trusted by the engine": trust_as_the_engine_does,
    "turned off and trusted by the engine": lambda folder: (
        consent.set_choice(folder, False),
        trust_as_the_engine_does(folder),
    ),
    "an agent of its own": lambda folder: (
        _agent_of_the_folder(folder),
        consent.set_choice(folder, True),
    ),
    "a record that cannot be read": _damaged_record,
    "a file that cannot be read": _linked_twice,
    "no hooks": lambda folder: (folder / ".kiro" / "hooks" / "notes.json").unlink(),
    "gone": lambda folder: rename_with_retry(folder, folder.with_name("moved")),
}

#: Every reader of a folder's decision and of the files it is about.
_READERS: dict[str, Callable[[str], Any]] = {
    "gate": project_hook_files_for_gating,
    "gate state": consent.folder_gate_state,
    "files": consent.consented_project_hook_files,
    "agent": lambda folder: consent.consented_project_hooks(folder, "scribe"),
    "enabled": consent.hooks_enabled,
    "choice": consent.crew_choice,
    "notice": lambda folder: spec_hooks.kas_project_hooks_state("scribe", folder),
    "fold": lambda folder: spec_hooks.fold_hook_files([], folder),
    "own files": lambda _folder: spec_hooks.user_hook_files(),
}


def _outcome(reader: Callable[[str], Any], folder: str) -> Any:
    try:
        return copy.deepcopy(reader(folder))
    except Exception as exc:  # noqa: BLE001 -- a refusal is an answer here
        return type(exc), str(exc), vars(exc)


@pytest.mark.parametrize("spelled", ["the folder", "a link to it"])
@pytest.mark.parametrize("state", _STATES)
@pytest.mark.asyncio
async def test_each_reader_says_in_a_trip_what_it_says_alone(tmp_path, monkeypatch, state, spelled):
    engine_home_in(tmp_path, monkeypatch)
    _hook_file(agent_mod.resolved_kiro_hooks_dir(), "echo own")
    folder = tmp_path / "work"
    _hook_file(folder / ".kiro" / "hooks", "echo folder")
    _STATES[state](folder)
    asked = folder
    if spelled == "a link to it":
        asked = tmp_path / "link"
        try:
            asked.symlink_to(folder, target_is_directory=True)
        except OSError:
            pytest.skip("no links here")
    questions = [lambda r=reader: _outcome(r, str(asked)) for reader in _READERS.values()]
    alone = [question() for question in questions]
    assert await _in_one_trip(*questions) == alone
    assert (await _in_one_trip(*reversed(questions)))[::-1] == alone
    # Nothing but the reader that stands first changes: each of them reads for the others.
    for first in questions:
        assert (await _in_one_trip(first, *questions))[1:] == alone


# ── where an agent's file comes from ───────────────────────────────────────────


@pytest.mark.parametrize(
    "link,target,origin",
    [
        (None, "", "user"),
        ("Linked.JSON", "scribe.json", "project"),
        ("Linked.Md", "gone.md", "project"),
        ("linked.json", "scribe.json", "project"),
        ("linked.txt", "scribe.json", "user"),
    ],
)
@requires_symlinks
def test_a_linked_agent_file_is_told_from_the_listing(
    tmp_path, monkeypatch, fabric_off_and_on, link, target, origin
):
    agents = tmp_path / "agents"
    for folder in (agents, tmp_path / "mates"):
        folder.mkdir()
        (folder / "scribe.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: agents)
    if link:
        (agents / link).symlink_to(agents / target)
    looked: list[str] = []
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: looked.append(path.name) or real(path))
    assert spec_hooks._user_dir_origin(agents) == origin
    assert fabric_off_and_on != bool(looked)
    assert spec_hooks._user_dir_origin(tmp_path / "mates") == "project"
    assert spec_hooks._user_dir_origin(tmp_path / "nowhere") == "project"
