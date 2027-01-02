"""What a person changed before a turn runs counts for it.

Each test holds one open chat on the real session manager, says a message, changes one
thing the way a person does, between two messages or while the second one waits, and says
another. Both sides of the switch give one answer, and on the fabric's side each answer a
step takes is compared with a read made right then.
"""

from __future__ import annotations

import contextvars
import dataclasses
import json
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from turn_facts_helpers import (
    OpenChat,
    a_replay,
    another_turn,
    engine_home_in,
    open_chat,
    say_behind,
    trust_as_the_engine_does,
    write_config,
)

from conftest import requires_symlinks
from kiro_crew import agent as agent_mod
from kiro_crew import project_hooks_consent as consent
from kiro_crew import turn_facts_fabric
from kiro_crew.agent_materialization import kiro_hooks
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.auth.store import TokenStore
from kiro_crew.config import live, loosening_provenance
from kiro_crew.config import paths as paths_mod
from kiro_crew.config.loader import config_path
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.execution_context import read_session_execution
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.testing.fake_acp_backend import RESUME_ENV
from kiro_crew.testing.wait import default_timeout

pytestmark = [
    pytest.mark.usefixtures("ample_host_free_memory"),
    pytest.mark.timeout(150),
]


def _read_now(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """What *fn* says right now, read off the loop while the turn goes no step further."""
    with ThreadPoolExecutor(1) as thread:
        read = thread.submit(contextvars.Context().run, fn, *args, **kwargs)
        return read.result(default_timeout())


@pytest.fixture(autouse=True)
def each_answer_is_what_a_read_gives_now(_floor_monkeypatch, fabric_off_and_on):
    """A step that takes an answer makes the read too, and both are equal.

    Told apart at the end: a step runs no hook after an error, so a failure raised inside
    it would look like a folder that is turned off.
    """
    taken: list[str] = []
    old_ones: list[str] = []
    said, loop_thread = turn_facts_fabric._said, threading.current_thread()

    def checked(held: turn_facts_fabric._Answer) -> Any:
        value = said(held)
        if threading.current_thread() is loop_thread:  # a step's, not a question's of the trip
            taken.append(held.fn.__name__)
            if value != _read_now(held.fn, *held.args, **held.kwargs):
                old_ones.append(held.fn.__name__)
        return value

    _floor_monkeypatch.setattr(turn_facts_fabric, "_said", checked)
    yield
    assert old_ones == []
    assert bool(taken) is fabric_off_and_on


def _hook_file(folder: Path, command: str) -> Path:
    """One hook for every message, as a v1 hook file in *folder*."""
    folder.mkdir(parents=True, exist_ok=True)
    hook = {
        "name": "notes",
        "trigger": "UserPromptSubmit",
        "action": {"type": "command", "command": command},
    }
    path = folder / "notes.json"
    path.write_text(json.dumps({"version": "v1", "hooks": [hook]}), encoding="utf-8")
    return path


def _project(folder: Path, command: str) -> Path:
    _hook_file(folder / ".kiro" / "hooks", command)
    return folder


def _agent_file(command: str, folder: Path | None = None, **spec) -> Path:
    """The agent ``scribe``, the user's own or that of *folder*, with a hook of its own."""
    agents = folder / ".kiro" / "agents" if folder else paths_mod.kiro_agents_dir()
    path = agents / "scribe.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    hooks = {"userPromptSubmit": [{"command": command}]}
    path.write_text(
        json.dumps({"name": "scribe", "prompt": "p", "hooks": hooks, **spec}), encoding="utf-8"
    )
    return path


# ── whether a folder's hooks run is the person's choice ────────────────────────


@pytest.mark.asyncio
async def test_a_folder_turned_off_runs_no_hook_at_the_next_message(tmp_path, monkeypatch):
    project = _project(tmp_path / "work", "echo folder")
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == ["echo folder"]
        assert (await chat.say("and again")).hooks == ["echo folder"]

        consent.set_choice(project, False)
        assert (await chat.say("now it is off")).hooks == []

        consent.set_choice(project, True)
        assert (await chat.say("and on")).hooks == ["echo folder"]


@pytest.mark.asyncio
async def test_a_folder_hook_that_changed_waits_for_turn_on(tmp_path, monkeypatch):
    project = _project(tmp_path / "work", "echo agreed")
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == ["echo agreed"]

        _project(project, "echo swapped")
        assert (await chat.say("the file is another one")).hooks == []

        consent.set_choice(project, True)
        assert (await chat.say("agreed again")).hooks == ["echo swapped"]


@pytest.mark.asyncio
async def test_a_hook_file_added_to_an_agreed_folder_waits_for_turn_on(tmp_path, monkeypatch):
    project = _project(tmp_path / "work", "echo agreed")
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == ["echo agreed"]

        added = _hook_file(tmp_path, "echo added")
        rename_with_retry(added, project / ".kiro" / "hooks" / "more.json")
        assert (await chat.say("one file more")).hooks == []


@pytest.mark.asyncio
async def test_a_hook_of_the_folders_agent_that_changed_waits_for_turn_on(tmp_path, monkeypatch):
    project = tmp_path / "work"
    _agent_file("echo agreed", project)
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project, agent="scribe") as chat:
        assert (await chat.say("hello")).hooks == ["echo agreed"]

        _agent_file("echo swapped", project)
        assert (await chat.say("the agent is another one")).hooks == []


@pytest.mark.asyncio
async def test_a_choice_another_process_saved_counts(tmp_path, monkeypatch):
    project = _project(tmp_path / "work", "echo folder")
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == ["echo folder"]

        record = consent.project_hooks_consent_path()
        saved = json.loads(record.read_text(encoding="utf-8"))
        saved["folders"] = dict.fromkeys(saved["folders"], consent.OFF)
        record.write_text(json.dumps(saved), encoding="utf-8")
        assert (await chat.say("turned off in a terminal")).hooks == []


@pytest.mark.parametrize("name", ["permissions.yaml", "permissions.json"])
@pytest.mark.asyncio
async def test_the_engines_own_trust_counts_while_it_stands(tmp_path, monkeypatch, name):
    engine_home_in(tmp_path, monkeypatch)
    project = _project(tmp_path / "work", "echo folder")
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == []

        trust = trust_as_the_engine_does(project, name)
        assert (await chat.say("trusted there")).hooks == ["echo folder"]

        said_no = trust.read_text(encoding="utf-8").replace("true", "false")
        trust.write_text(said_no, encoding="utf-8")
        assert (await chat.say("and taken back")).hooks == []


@requires_symlinks
@pytest.mark.asyncio
async def test_a_project_folder_that_became_a_link_runs_no_hook(tmp_path, monkeypatch):
    project = _project(tmp_path / "work", "echo folder")
    elsewhere = _project(tmp_path / "elsewhere", "echo folder")
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == ["echo folder"]

        rename_with_retry(project, tmp_path / "moved")
        project.symlink_to(elsewhere, target_is_directory=True)
        assert (await chat.say("the same path")).hooks == []


# ── the person's own files ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_persons_own_hook_file_is_read_as_it_is_now(tmp_path, monkeypatch):
    folder = agent_mod.resolved_kiro_hooks_dir()
    _hook_file(folder, "echo one")
    async with open_chat(tmp_path, monkeypatch) as chat:
        assert (await chat.say("hello")).hooks == ["echo one"]
        _hook_file(folder, "echo two")
        assert (await chat.say("changed")).hooks == ["echo two"]
        (folder / "notes.json").unlink()
        assert (await chat.say("gone")).hooks == []


@pytest.mark.asyncio
async def test_a_hook_file_changed_under_its_old_size_and_time_counts(tmp_path, monkeypatch):
    folder = agent_mod.resolved_kiro_hooks_dir()
    was = _hook_file(folder, "echo one").stat()
    async with open_chat(tmp_path, monkeypatch) as chat:
        assert (await chat.say("hello")).hooks == ["echo one"]

        path = _hook_file(folder, "echo two")
        os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
        now = path.stat()
        assert (now.st_ino, now.st_size, now.st_mtime_ns) == (
            was.st_ino,
            was.st_size,
            was.st_mtime_ns,
        )
        assert (await chat.say("changed in its place")).hooks == ["echo two"]


@requires_symlinks
@pytest.mark.asyncio
async def test_a_hook_file_that_became_a_link_is_not_read(tmp_path, monkeypatch):
    path = _hook_file(agent_mod.resolved_kiro_hooks_dir(), "echo one")
    async with open_chat(tmp_path, monkeypatch) as chat:
        assert (await chat.say("hello")).hooks == ["echo one"]

        elsewhere = tmp_path / "elsewhere.json"
        rename_with_retry(path, elsewhere)
        path.symlink_to(elsewhere)
        assert (await chat.say("the same name")).hooks == []


@pytest.mark.asyncio
async def test_the_hooks_folder_the_settings_name_counts_once_the_owner_agreed(
    tmp_path, monkeypatch
):
    """An edit from outside waits: it counts when the copy the owner agreed to changes, and
    the settings file itself stays as it is then."""

    def the_owner_agrees() -> None:
        leaf = loosening_provenance.LEAF_CONFIG
        loosening_provenance.record(leaf, config_path().read_bytes(), strict=True)

    # Each of them passes for a folder in the person's home.
    monkeypatch.setattr(kiro_hooks, "_kiro_hooks_dir_verdict", lambda named: (Path(named), None))
    for name in ("one", "two", "three"):
        _hook_file(tmp_path / name, f"echo {name}")
    async with open_chat(tmp_path, monkeypatch) as chat:
        write_config(agent={"kiro_hooks_dir": str(tmp_path / "one")})
        assert (await chat.say("hello")).hooks == ["echo one"]
        write_config(agent={"kiro_hooks_dir": str(tmp_path / "two")})
        assert (await chat.say("another folder")).hooks == ["echo two"]

        monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: True)
        the_owner_agrees()
        write_config(agent={"kiro_hooks_dir": str(tmp_path / "three")})
        assert (await chat.say("this one waits")).hooks == ["echo two"]
        the_owner_agrees()
        assert (await chat.say("and is agreed to")).hooks == ["echo three"]


@pytest.mark.asyncio
async def test_a_changed_agent_file_counts(tmp_path, monkeypatch):
    _agent_file("echo one")
    async with open_chat(tmp_path, monkeypatch, agent="scribe") as chat:
        assert (await chat.say("hello")).hooks == ["echo one"]
        _agent_file("echo two")
        assert (await chat.say("changed")).hooks == ["echo two"]


@pytest.mark.asyncio
async def test_a_changed_mcp_setting_reaches_the_open_session(tmp_path, monkeypatch):
    def servers(chat) -> list[str]:
        (own,) = [e for e in chat.provider.kas_registered_agents if e["id"] == "scribe"]
        return sorted(own.get("mcpServers") or {})

    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))  # where the engine keeps it
    monkeypatch.setenv(RESUME_ENV, "1")  # an engine that loads a session again
    _agent_file("echo one")
    async with open_chat(tmp_path, monkeypatch, agent="scribe") as chat:
        await chat.say("hello")
        assert "notes" not in servers(chat)

        _agent_file("echo one", mcpServers={"notes": {"url": "https://notes.example.com/mcp"}})
        chat.provider.mark_mcp_config_changed()  # what each save of a server does
        assert (await chat.say("with the server")).hooks == ["echo one"]
        assert "notes" in servers(chat)


# ── the default model, who is signed in, and what may be remembered ────────────


@pytest.mark.asyncio
async def test_a_changed_default_model_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_MODELS", "auto,model-one,model-two")
    async with open_chat(tmp_path, monkeypatch, model="model-one") as chat:
        assert (await chat.say("hello")).model == "model-one"
        write_config(agent={"model": "model-two"})
        assert await live.watch().refresh_now() is not None
        assert (await chat.say("changed")).model == "model-two"


class _SignIn:
    """Who is signed in, where the product's own sign-in keeps it."""

    def __init__(self) -> None:
        self._store = TokenStore(paths_mod.config_dir())
        self._first = self._store.load("builder_id"), self._store.signin_generation()

    def by_another_person(self) -> None:
        self._store.bump_signin_generation()  # what each completed sign-in does
        self._store.save(dataclasses.replace(self._first[0], region="eu-west-1"))

    def as_it_was(self) -> None:
        token, generation = self._first
        self._store._signin_generation_path().write_text(generation, encoding="utf-8")
        self._store.save(token)


def _before_the_next_start(chat: OpenChat, change: Callable[[], None]) -> None:
    """Make *change* once a message is on its way, and right before an engine starts for it."""
    read = chat.sessions.spawn_identity_reader

    async def reader() -> str:
        chat.sessions.spawn_identity_reader = read
        change()
        return await read()

    chat.sessions.spawn_identity_reader = reader


@pytest.mark.asyncio
async def test_another_signed_in_person_gets_a_session_of_their_own(tmp_path, monkeypatch):
    async with open_chat(tmp_path, monkeypatch) as chat:
        first = await chat.say("hello")
        second = await chat.say("the same person")
        assert (second.sid, second.pid) == (first.sid, first.pid)

        _SignIn().by_another_person()
        third = await chat.say("another person")
        assert third.pid != first.pid


@pytest.mark.asyncio
async def test_an_engine_belongs_to_the_person_it_started_for(tmp_path, monkeypatch):
    async with open_chat(tmp_path, monkeypatch) as chat:
        _before_the_next_start(chat, _SignIn().by_another_person)
        first = await chat.say("hello")
        assert (await chat.say("the same person")).pid == first.pid


@pytest.mark.asyncio
async def test_an_engine_that_started_for_a_person_who_left_answers_no_more(tmp_path, monkeypatch):
    async with open_chat(tmp_path, monkeypatch) as chat:
        account, start = _SignIn(), AcpProvider.start

        async def started(provider, *args, **kwargs) -> None:
            await start(provider, *args, **kwargs)
            account.as_it_was()

        monkeypatch.setattr(AcpProvider, "start", started)
        _before_the_next_start(chat, account.by_another_person)
        first = await chat.say("hello")
        assert (await chat.say("the first person again")).pid != first.pid


@pytest.mark.asyncio
async def test_a_chat_that_starts_after_a_sign_in_joins_no_engine_from_before_it(
    tmp_path, monkeypatch
):
    async with open_chat(tmp_path, monkeypatch) as chat:
        first = await chat.say("hello")
        _before_the_next_start(chat, _SignIn().by_another_person)
        second = await chat.beside("chat-2").say("hello from another chat")
        assert second.pid != first.pid


@pytest.mark.asyncio
async def test_a_chat_made_private_does_not_go_on_in_its_open_session(tmp_path, monkeypatch):
    async with open_chat(tmp_path, monkeypatch) as chat:
        assert (await chat.say("hello")).prompt
        chat.slot.memory_mode = "incognito"
        assert not (await chat.say("off the record")).prompt
        assert "privacy mode changed" in chat.slot.messages[-2]["content"]


@pytest.mark.parametrize("mode", ["incognito", "temporary"])
@pytest.mark.asyncio
async def test_a_private_chat_stays_private(tmp_path, monkeypatch, mode):
    async with open_chat(tmp_path, monkeypatch) as chat:
        chat.slot.memory_mode = mode
        key = effective_session_key(chat.slot)
        for text in ("off the record", "and still off it"):
            assert text in (await chat.say(text)).prompt
            assert read_session_execution(key).memory_mode == mode


# ── what changed while the message waited ──────────────────────────────────────


@pytest.mark.parametrize("behind", [another_turn, a_replay])
@pytest.mark.asyncio
async def test_an_agent_file_changed_while_the_message_waits_counts(tmp_path, monkeypatch, behind):
    _agent_file("echo one")
    async with open_chat(tmp_path, monkeypatch, agent="scribe") as chat:
        assert (await chat.say("hello")).hooks == ["echo one"]
        turn = await say_behind(behind, chat, "changed", lambda: _agent_file("echo two"))
        assert turn.hooks == ["echo two"]


@pytest.mark.asyncio
async def test_a_folder_turned_off_while_the_message_waits_runs_no_hook(tmp_path, monkeypatch):
    project = _project(tmp_path / "work", "echo folder")
    consent.set_choice(project, True)
    async with open_chat(tmp_path, monkeypatch, project=project) as chat:
        assert (await chat.say("hello")).hooks == ["echo folder"]
        turn = await say_behind(
            another_turn, chat, "now it is off", lambda: consent.set_choice(project, False)
        )
        assert turn.hooks == []


@pytest.mark.asyncio
async def test_a_guard_added_while_the_message_waits_is_asked_before_its_tool_runs(
    tmp_path, monkeypatch
):
    """The engine runs an approved tool and asks nobody, so the approval has to go."""
    guard = {"preToolUse": [{"matcher": "web_fetch", "command": "echo guard"}]}
    _agent_file("echo one", allowedTools=["web_fetch"])
    async with open_chat(tmp_path, monkeypatch, agent="scribe") as chat:
        await chat.say("hello")
        assert "web_fetch" in chat.provider.kas_auto_approved_capabilities
        await say_behind(
            another_turn,
            chat,
            "with the guard",
            lambda: _agent_file("echo one", allowedTools=["web_fetch"], hooks=guard),
        )
        assert "web_fetch" not in chat.provider.kas_auto_approved_capabilities
