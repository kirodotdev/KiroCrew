"""The first boot after a stop resumes the stop's chats when an update ran in between.

An update reaches its new code through a stop (the desktop app's install, a
service restart after ``kirocrew update``, the boot-time apply), so the stop's
record carries the build that wrote it. A boot on another build resumes those
chats once, and so does a boot on the same build after a stop that left no
user-stop mark; a stop the user chose and a start on the same build, a stale
record, or any later boot resumes nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import kiro_crew
from kiro_crew.dashboard import chat_resume_all, restart_resume
from kiro_crew.platform import update_governance
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def home(tmp_path, monkeypatch):
    # The user-stop mark lives in the data home (``kept_grants``).
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    build = SimpleNamespace(value="1.0.0")
    monkeypatch.setattr(restart_resume, "running_build", lambda: build.value)
    started = MagicMock(return_value=(202, {"total": 1}))
    monkeypatch.setattr(chat_resume_all, "start_resume_all", started)
    return SimpleNamespace(build=build, started=started, path=tmp_path / "resume-after-stop.json")


async def _boot(home) -> frozenset[str] | None:
    """Run the boot's resume step; the names it resumed, ``None`` when it resumed nothing."""
    from kiro_crew import kept_grants

    # A new process image decides the boot verdict again.
    kept_grants._reset_for_tests()
    home.started.reset_mock()
    await restart_resume.resume_after_restart(SimpleNamespace())
    if not home.started.called:
        return None
    return home.started.call_args.kwargs["only"]


def _age(path, secs: float) -> None:
    then = time.time() - secs
    os.utime(path, (then, then))


@pytest.mark.asyncio
async def test_a_boot_on_another_build_resumes_the_stops_chats_once(home):
    restart_resume.write_last_stop(["cut-a", "cut-b"])
    home.build.value = "2.0.0"

    assert await _boot(home) == frozenset({"cut-a", "cut-b"})
    # A crash during the resume, then another boot: nothing runs twice.
    assert await _boot(home) is None
    # `kirocrew resume` still reads the stop's chats.
    assert restart_resume.read_last_stop() == ["cut-a", "cut-b"]


@pytest.mark.asyncio
async def test_a_user_stop_and_start_on_the_same_build_resumes_nothing_ever(home):
    from kiro_crew import kept_grants

    assert kept_grants.mark_user_stop("cli")
    restart_resume.write_last_stop(["runaway"])

    assert await _boot(home) is None
    # The boot decided once: a later boot on an updated build does not bring it back.
    home.build.value = "2.0.0"
    assert await _boot(home) is None


@pytest.mark.asyncio
async def test_a_stop_nobody_chose_resumes_once_on_the_same_build(home):
    restart_resume.write_last_stop(["cut"])

    assert await _boot(home) == frozenset({"cut"})
    assert await _boot(home) is None
    home.build.value = "2.0.0"
    assert await _boot(home) is None


@pytest.mark.asyncio
async def test_a_stale_stop_record_resumes_nothing(home):
    restart_resume.write_last_stop(["cut"])
    _age(home.path, restart_resume._INTENT_MAX_AGE_SECS + 60)
    home.build.value = "2.0.0"

    assert await _boot(home) is None


@pytest.mark.asyncio
async def test_a_record_from_before_builds_reads_as_another_build(home):
    # The first update onto this change: the stopping gateway wrote a bare list.
    home.path.write_text(json.dumps(["cut"]), encoding="utf-8")

    assert await _boot(home) == frozenset({"cut"})
    assert await _boot(home) is None


@pytest.mark.asyncio
async def test_the_planned_restart_and_the_update_stop_resume_in_one_run(home):
    restart_resume.write_intent(["planned"])
    restart_resume.write_last_stop(["stopped"])
    home.build.value = "2.0.0"

    assert await _boot(home) == frozenset({"planned", "stopped"})
    assert home.started.call_count == 1


@pytest.mark.asyncio
async def test_a_mark_that_cannot_be_written_resumes_none_of_the_stop(home, monkeypatch):
    restart_resume.write_last_stop(["cut"])
    home.build.value = "2.0.0"

    def refuse(*_a, **_k):
        raise OSError("read-only")

    monkeypatch.setattr(restart_resume, "_rewrite_last_stop", refuse)

    assert await _boot(home) is None


def test_a_restart_during_a_resume_records_the_chats_still_waiting_their_turn(
    tmp_path, monkeypatch
):
    """Six cut chats, a bound of four: a restart while four run names all six.

    The two still held behind the bound run no turn yet, so no turn marker names
    them; without them in the record they would stay interrupted after the restart.
    """
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers as ch

    monkeypatch.setattr(restart_resume, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(ch, "sel", lambda: MagicMock())
    count = chat_resume_all.RESUME_ALL_MAX_RUNNING + 2
    state = _make_state(tmp_path)
    names = [f"s{i}" for i in range(count)]
    for name in names:
        state.get_or_create_slot(name).append("user", "refactor the parser", "msg msg-u")

    async def drive():
        loop = asyncio.get_running_loop()
        turns: list[asyncio.Future] = []

        async def dispatch(_state, slot):
            # As the queue drain does: the turn runs as the slot's own task.
            slot._queue.clear()
            turns.append(loop.create_future())
            slot.task = asyncio.ensure_future(turns[-1])
            slot._turn_in_flight_generation = 1
            return True

        monkeypatch.setattr(ch, "_start_next_queued_turn", dispatch)
        status, _body = chat_resume_all.start_resume_all(state, {"app": ""})
        assert status == 202
        bound = chat_resume_all.RESUME_ALL_MAX_RUNNING
        await async_wait_until(lambda: len(turns) == bound, describe=lambda: f"{len(turns)}")
        waiting = chat_resume_all.waiting_names(state)
        await restart_resume.record_running_slots(state)
        for turn in turns:
            turn.set_result(None)
        await async_wait_until(lambda: len(turns) == count, describe=lambda: f"{len(turns)}")
        for turn in turns:
            if not turn.done():
                turn.set_result(None)
        await async_wait_until(
            lambda: not chat_resume_all.waiting_names(state), describe=lambda: "waiting"
        )
        return waiting

    waiting = asyncio.run(drive())

    assert waiting == frozenset(names[chat_resume_all.RESUME_ALL_MAX_RUNNING :])
    assert restart_resume.take_intent() == frozenset(names)


def test_a_source_checkout_build_names_its_commit_so_a_pull_counts(monkeypatch):
    monkeypatch.setattr(kiro_crew, "_runs_from_source_checkout", lambda _d: True)
    monkeypatch.setattr(kiro_crew, "__version__", "1.0.0")
    monkeypatch.setattr(update_governance, "_git", lambda _root, *_a: "abc123")

    assert restart_resume._read_build() == "1.0.0+abc123"


def test_an_installed_build_is_its_version(monkeypatch):
    monkeypatch.setattr(kiro_crew, "_runs_from_source_checkout", lambda _d: False)
    monkeypatch.setattr(kiro_crew, "__version__", "1.0.0")

    assert restart_resume._read_build() == "1.0.0"


def test_the_build_is_read_once_per_process(monkeypatch):
    reads = iter(["1.0.0+first", "1.0.0+pulled"])
    monkeypatch.setattr(restart_resume, "_read_build", lambda: next(reads))
    monkeypatch.setattr(restart_resume, "_running_build", None)

    assert restart_resume.running_build() == "1.0.0+first"
    # A pull after the boot read does not change what this process runs.
    assert restart_resume.running_build() == "1.0.0+first"
