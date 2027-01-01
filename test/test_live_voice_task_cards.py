"""The approval cards of the live voice's tasks, over the real chats and routes of
``test_live_voice_tasks``."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from test_live_voice_tasks import _Desk, crew  # noqa: F401

from kiro_crew.dashboard import live_voice_tasks as mod
from kiro_crew.dashboard.handlers.browser_card_ask import CHOICES_ONLY
from kiro_crew.security.paths_resolver import PathResolutionStalled
from kiro_crew.testing.links import make_dir_link
from kiro_crew.trust_patterns import path_trust_key


def _ask_for(
    slot: Any, command: str, request_id: str = "r1", **marks: str
) -> "asyncio.Future[str]":
    """An approval card of *slot*, as the chat's runner puts it up."""
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    meta = {
        "request_id": request_id,
        "is_shell": "1",
        "full_command": command,
        "trust_command_grantable": "1",
        "own_call": "1",
        **marks,
    }
    slot.append("permission", command, json.dumps(meta))
    slot.register_approval(request_id, fut, slot.messages[-1])
    return fut


def _ask_to_change(slot: Any, project: Path, name: str) -> "asyncio.Future[str]":
    key = path_trust_key("fs_append", str(project / name))
    marks = {"tool_name": "fs_append", "own_text": "1", "trust_command_key": key}
    return _ask_for(slot, "", name, is_shell="", own_project=str(project), **marks)


def _agent_loads(home: Path, *resources: str) -> None:
    """The definition that the program of the chats' agent starts with."""
    file = home / "agent" / "agents" / "kirocrew.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps({"name": "kirocrew", "resources": list(resources)}))


@pytest.fixture(autouse=True)
def _agent(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIRO_HOME", str(tmp_path / "agent"))
    _agent_loads(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize("yes", [True, False])
async def test_a_spoken_answer_settles_the_card_it_was_read_from(
    crew: _Desk, yes: bool  # noqa: F811
) -> None:
    task_id, slot = await crew.created()
    answer = _ask_for(slot, "npm test")
    (news,) = await crew.desk.look()
    assert news.card is not None and news.card.english == "run the tests with npm"
    told = (await crew.call("get_task_status", "how is it", task_id=task_id))["state"]
    assert told == mod.OPEN_CARD == crew.desk.states()[0]["state"], "it needs no click"
    assert await crew.desk.answer_card(news, yes)
    assert answer.result() == ("approved" if yes else "rejected_once")
    assert crew.audits[-1] == ("card_yes" if yes else "card_no", "ok")
    slot._approval_futures.clear()
    assert not await crew.desk.answer_card(news, yes), "once"


@pytest.mark.asyncio
async def test_a_spoken_yes_answers_no_other_card(crew: _Desk) -> None:  # noqa: F811
    task_id, slot = await crew.created()
    first = _ask_for(slot, "npm test")
    (news,) = await crew.desk.look()
    first.set_result("approved")
    slot._approval_futures.clear()
    second = _ask_for(slot, "npm test")  # the same id and words, another card
    assert not await crew.desk.answer_card(news, True) and not second.done()
    (later,) = await crew.desk.look()
    assert later.card is not None and later.card != news.card
    crew.admitted = False
    assert not await crew.desk.answer_card(later, True) and not second.done()
    second.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
async def test_a_hard_card_is_told_for_a_click_and_the_model_has_no_way_to_it(
    crew: _Desk,  # noqa: F811
) -> None:
    task_id, slot = await crew.created()
    answer = _ask_for(slot, "git push")
    (news,) = await crew.desk.look()
    assert news.card is None and "has to click" in news.text
    assert not await crew.desk.answer_card(news, True)
    for tool in mod.TOOLS:
        await crew.call(tool.name, "yes", task_id=task_id, message="yes", instruction="yes")
        assert not answer.done() or answer.result() != "approved"
        if tool.name == "cancel_task":
            break
    slot._approval_futures.clear()


@pytest.mark.asyncio
async def test_a_grant_that_goes_in_the_last_wait_answers_no_card(
    crew: _Desk, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    task_id, slot = await crew.created()
    answer = _ask_for(slot, "npm test")
    (news,) = await crew.desk.look()
    look = crew.desk._look_at_files

    async def turned_off() -> None:
        await look()
        crew.admitted = False

    monkeypatch.setattr(crew.desk, "_look_at_files", turned_off)
    assert not await crew.desk.answer_card(news, True) and not answer.done()
    answer.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("yes", [True, False])
async def test_a_file_that_became_a_link_takes_a_no_and_no_yes(
    crew: _Desk, tmp_path: Path, yes: bool  # noqa: F811
) -> None:
    _, slot = await crew.created()
    home = Path(os.path.realpath(tmp_path), "workspace")
    file = home / "docs" / "notes.md"
    file.parent.mkdir(parents=True)
    file.write_text("one")
    answer = _ask_for(
        slot,
        "",
        is_shell="",
        tool_name="fs_write",
        own_text="1",
        trust_command_key=path_trust_key("fs_write", str(file)),
        own_project=str(home),
    )
    (news,) = await crew.desk.look()
    assert news.card is not None and news.card.path == str(file)
    file.unlink()
    file.parent.rmdir()
    (home / "other").mkdir()
    (home / "other" / file.name).write_text("two")
    make_dir_link(file.parent, home / "other")
    assert await crew.desk.answer_card(news, yes) is not yes
    assert answer.result() == "rejected_once" if not yes else not answer.done()
    answer.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["cd web && npm test", "pytest web/unit"])
async def test_a_folder_that_is_a_link_is_for_a_click(
    crew: _Desk, tmp_path: Path, command: str  # noqa: F811
) -> None:
    """Another project's scripts can be behind it, also when it came after the question."""
    _, slot = await crew.created()
    home, other = tmp_path / "app", tmp_path / "other"
    (home / "web" / "unit").mkdir(parents=True)
    (other / "unit").mkdir(parents=True)
    first = _ask_for(slot, command, own_project=str(home))
    (news,) = await crew.desk.look()
    assert news.card is not None and news.card.place.startswith("web")
    (home / "web" / "unit").rmdir()
    (home / "web").rmdir()
    make_dir_link(home / "web", other)
    assert not await crew.desk.answer_card(news, True) and not first.done()
    assert await crew.desk.answer_card(news, False) and first.result() == "rejected_once"
    slot._approval_futures.clear()
    second = _ask_for(slot, command, "r2", own_project=str(home))
    (news,) = await crew.desk.look()
    assert news.card is None and "has to click" in news.text
    second.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a pipe with a name")
async def test_a_pipe_under_the_name_of_a_file_is_for_a_click(
    crew: _Desk, tmp_path: Path  # noqa: F811
) -> None:
    """Before it is asked about, and when it came since."""
    task_id, slot = await crew.created()
    file = Path(os.path.realpath(tmp_path), "workspace", "notes.md")
    file.parent.mkdir(exist_ok=True)
    marks = {
        "is_shell": "",
        "tool_name": "fs_append",
        "own_text": "1",
        "trust_command_key": path_trust_key("fs_append", str(file)),
        "own_project": str(file.parent),
    }
    os.mkfifo(file)
    first = _ask_for(slot, "", **marks)
    (news,) = await crew.desk.look()
    assert news.card is None and "has to click" in news.text and await crew.desk.look() == []
    assert crew.desk.states()[0]["state"] == mod.PERMISSION
    first.set_result("rejected_once")
    slot._approval_futures.clear()

    file.unlink()
    second = _ask_for(slot, "", "r2", **marks)
    (news,) = await crew.desk.look()
    assert news.card is not None, "a new file"
    os.mkfifo(file)
    assert not await crew.desk.answer_card(news, True) and not second.done()
    second.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("plain", [True, False])
async def test_a_card_that_comes_while_the_file_of_another_is_looked_at_is_asked_too(
    crew: _Desk, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, plain: bool  # noqa: F811
) -> None:
    _, slot = await crew.created()
    home = Path(os.path.realpath(tmp_path), "workspace")

    def ask(name: str) -> "asyncio.Future[str]":
        key = path_trust_key("fs_append", str(home / name))
        marks = {"tool_name": "fs_append", "own_text": "1", "trust_command_key": key}
        return _ask_for(slot, "", name, is_shell="", own_project=str(home), **marks)

    first, second = ask("one.md"), ask("two.md")
    looks = mod.live_voice_cards.is_as_read

    def clicked_meanwhile(card: mod.live_voice_cards.Card, *steering: Any) -> bool:
        slot._approval_futures.pop("one.md", None)
        return plain if card.path.endswith("one.md") else looks(card, *steering)

    monkeypatch.setattr(mod.live_voice_cards, "is_as_read", clicked_meanwhile)
    assert await crew.desk.look() == [], "that one is gone"
    (news,) = await crew.desk.look()
    assert news.card is not None and news.card.english == "change the file two.md"
    first.cancel()
    second.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [True, False])
async def test_a_file_in_a_folder_named_as_steering_needs_a_click(
    crew: _Desk, tmp_path: Path, before: bool  # noqa: F811
) -> None:
    _, slot = await crew.created()
    home = Path(os.path.realpath(tmp_path), "workspace")
    rules = {"id": "f1", "name": "Work", "steering_dirs": [str(home / "rules")]}
    if before:
        crew.state._folders.append(rules)
    key = path_trust_key("fs_append", str(home / "rules" / "style.md"))
    marks = {"tool_name": "fs_append", "own_text": "1", "trust_command_key": key}
    answer = _ask_for(slot, "", "r1", is_shell="", own_project=str(home), **marks)
    (news,) = await crew.desk.look()
    if before:
        assert news.card is None and "has to click" in news.text
    else:
        assert news.card is not None
        crew.state._folders.append(rules)  # named while the question was read out
        assert not await crew.desk.answer_card(news, True)
    assert not answer.done()
    answer.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
async def test_a_document_that_the_agent_of_the_chat_loads_needs_a_click(
    crew: _Desk, tmp_path: Path  # noqa: F811
) -> None:
    _, slot = await crew.created()
    _agent_loads(tmp_path, "file://docs/rule*.md")
    home = Path(os.path.realpath(tmp_path), "workspace")
    (home / "docs").mkdir(parents=True)
    asks = []
    for name in ("rules.md", "report.md"):
        (home / "docs" / name).write_text("one")
        answer = _ask_to_change(slot, home, f"docs/{name}")
        (news,) = await crew.desk.look()
        asks.append(news.card and news.card.english)
        answer.cancel()
        slot._approval_futures.clear()
    assert asks == [None, "change the file report.md in docs"]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [PermissionError("agents"), PathResolutionStalled("agents", "/")])
async def test_a_disk_that_does_not_tell_leaves_the_card_for_a_click(
    crew: _Desk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception  # noqa: F811
) -> None:
    """The conversation goes on: nothing is raised where the desk looks and answers."""
    _, slot = await crew.created()
    home = Path(os.path.realpath(tmp_path), "workspace")
    first = _ask_to_change(slot, home, "one.md")
    (news,) = await crew.desk.look()
    assert news.card is not None

    def fails(*_args: Any) -> Any:
        raise error

    monkeypatch.setattr("kiro_crew.steering_plan._served_spec", fails)
    assert not await crew.desk.answer_card(news, True) and not first.done()
    first.cancel()
    slot._approval_futures.clear()
    second = _ask_to_change(slot, home, "two.md")
    (news,) = await crew.desk.look()
    assert news.card is None and "has to click" in news.text
    second.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
async def test_the_model_is_told_when_only_a_click_answers_the_card(
    crew: _Desk,  # noqa: F811
) -> None:
    task_id, slot = await crew.created()
    answer = _ask_for(slot, "npm test")
    (news,) = await crew.desk.look()

    async def told(name: str) -> str:
        return str((await crew.call("get_task_status", "how is it", task_id=name))["state"])

    assert await told(task_id) == mod.OPEN_CARD
    crew.desk.only_click(news)
    assert await told(task_id) == mod.PERMISSION == crew.desk.states()[0]["state"]
    (later,) = await crew.desk.look()
    assert later.card is None and "has to click" in later.text and not crew.desk.stands(news)
    assert not await crew.desk.answer_card(news, True) and not answer.done()
    answer.set_result("approved")
    slot._approval_futures.clear()
    again = _ask_for(slot, "npm test", "r2")
    (newer,) = await crew.desk.look()
    assert newer.card is not None and await told(task_id) == mod.OPEN_CARD, "the next is another"

    other, _ = crew.chat("report")
    other.title = "Weekly report"
    await crew.running(other)
    theirs = _ask_for(other, "npm test")
    await crew.call("list_tasks")
    assert await told("session 1") == mod.PERMISSION, "nobody reads that one out"
    for fut, chat in ((again, slot), (theirs, other)):
        fut.cancel()
        chat._approval_futures.clear()


@pytest.mark.asyncio
async def test_a_card_that_waited_before_the_voice_came_to_its_chat_is_still_read_out(
    crew: _Desk,  # noqa: F811
) -> None:
    slot, _ = crew.chat("report")
    slot.title = "Weekly report"
    await crew.running(slot)
    answer = _ask_for(slot, "npm test")
    await crew.call("list_tasks")
    told = await crew.call("send_message", "blue", task_id="session 1", message="Blue.")
    assert "error" not in told
    (news,) = await crew.desk.look()
    assert news.card is not None and news.card.english == "run the tests with npm"
    await crew.call("send_message", "red", task_id="task 1", message="Red.")
    assert await crew.desk.look() == [], "and once"
    answer.cancel()
    slot._approval_futures.clear()
    slot._queue.clear()


@pytest.mark.asyncio
async def test_the_card_of_a_browser_step_is_for_a_click(crew: _Desk) -> None:  # noqa: F811
    task_id, slot = await crew.created()
    crew.state._question_futures["q1"] = asyncio.get_running_loop().create_future()
    question = {"question": "Run a script on this page?", CHOICES_ONLY: True}
    crew.state._pending_questions["q1"] = {"slot": slot.key, "questions": [question]}
    crew.state.mark_question_pending(slot.key, blocking=True, card_id="q1")
    (news,) = await crew.desk.look()
    assert news.waits and news.card is None and crew.state_of(task_id) == mod.PERMISSION


@pytest.mark.asyncio
async def test_a_card_for_a_click_is_told_with_the_name_of_its_button(
    crew: _Desk,  # noqa: F811
) -> None:
    """The voice said "click Replace in File": that is the title of the card."""
    task_id, slot = await crew.created()
    _ask_for(slot, "Replace in File", is_shell="", own_call="")
    (news,) = await crew.desk.look()
    told = json.loads(news.text)
    assert news.card is None and told["outside_text"] == "Replace in File"
    assert "click Allow on its card" in told["state"]
    status = await crew.call("get_task_status", "what about it", task_id=task_id)
    assert status["state"] == told["state"]


@pytest.mark.asyncio
async def test_a_flagged_card_that_took_the_place_of_the_one_read_out_takes_no_yes(
    crew: _Desk,  # noqa: F811
) -> None:
    """The same call comes again, and this time the safety check flagged it."""
    task_id, slot = await crew.created()
    first = _ask_for(slot, "npm test")
    (news,) = await crew.desk.look()
    first.set_result("rejected_once")
    slot._approval_futures.clear()
    flagged = _ask_for(slot, "npm test", "r2", safety_flagged="1", safety_flag_reason="Sends.")
    assert not await crew.desk.answer_card(news, True) and not flagged.done()
    (later,) = await crew.desk.look()
    assert later.card is None and "has to click" in later.text
    assert not await crew.desk.answer_card(later, True) and not flagged.done()
    flagged.cancel()
    slot._approval_futures.clear()


@pytest.mark.asyncio
async def test_a_yes_to_one_of_two_open_cards_leaves_the_other(crew: _Desk) -> None:  # noqa: F811
    _, one = await crew.created("One.")
    _, two = await crew.created("Two.")
    answers = [_ask_for(slot, "npm test") for slot in (one, two)]  # with the same id and words
    news = await crew.desk.look()
    assert [n.task for n in news] == ["task 1", "task 2"]
    assert await crew.desk.answer_card(news[1], True)
    assert answers[1].result() == "approved" and not answers[0].done()
    assert await crew.desk.answer_card(news[0], False)
    assert answers[0].result() == "rejected_once"
    one._approval_futures.clear()
    two._approval_futures.clear()


@pytest.mark.asyncio
async def test_a_task_in_their_apps_asks_for_no_command(crew: _Desk) -> None:  # noqa: F811
    """One word of a note was to change, and the agent asked to run a script for that."""
    await crew.created("Change Monday to Tuesday in the note.", in_my_apps=True)
    assert "with the computer tools, and not with a command" in str(crew.engine.prompts[-1])
    crew.engine.go.set()
    await crew.created("Fix the link.")
    assert "computer tools" not in str(crew.engine.prompts[-1])
