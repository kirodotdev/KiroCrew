"""A cut answer goes back to the model with its end.

Pins session.md, "Interrupted-turn context restore": a model told to go on from where its
answer stopped reads the end of it, how much is left out before that end, and, where that is
so, that the user has all of it already. A stopped turn and a crashed task step are cut by
the same rule.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import sys
from types import SimpleNamespace
from typing import AsyncIterator

import pytest
import test_task_retry_death_keeps_error as task_step
from test_cut_commands_fabric import _Engine, chat  # noqa: F401  (fixture)

import kiro_crew
from kiro_crew.acp.types import EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.context import build_cancelled_turn_preamble, build_interrupted_turn_preamble
from kiro_crew.context_assembly.replay import _partial_turn_output
from kiro_crew.cut_answer_fabric import ALREADY_SHOWN, already_shown, keep_end
from kiro_crew.dashboard import desktop_routine, mate_thread_wakes
from kiro_crew.dashboard.chat_utils import _CONN_RECOVER_MSG, effective_session_key
from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS
from kiro_crew.history import ConversationLog
from kiro_crew.members_parts.member_space import DM_SLOT_MODE
from kiro_crew.messaging.link import ChannelLink
from kiro_crew.system_notice_kinds import SESSION_SWITCH_KIND
from kiro_crew.testing.synthetic_credentials import (
    SAMPLE_AWS_SECRET,
    SAMPLE_SLACK_BOT_TOKEN,
    github_classic,
)

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: A complete answer of 12,488 characters: three times what the restore has room for.
_ANSWER = "\n".join(f"{n}. Step {n} of the plan is done." for n in range(1, 364))
_END = "363. Step 363 of the plan is done."
_NOTE = re.compile(r"… \[([\d,]+) characters left out here\] …")
_LABEL = "Partial response before the interruption:\n"
_STEERED = "[Steered mid-turn] Also test it."
_SECRETS = {
    "github": ("The token is ", github_classic()),
    "aws": ("AWS_SECRET_ACCESS_KEY=", SAMPLE_AWS_SECRET),
    "slack": ("", SAMPLE_SLACK_BOT_TOKEN),
}


def _own(text: str) -> dict:
    return {"role": "assistant", "content": text}


def _steer() -> dict:
    meta = {"steer": True, "steerState": "consumed"}
    return {"role": "user", "content": "Also test it.", "meta": meta}


def _notice() -> dict:
    return {**_own("Model changed."), "meta": {"kind": SESSION_SWITCH_KIND}}


def _restore(*rows: dict) -> str:
    """The block a retry or a Resume prepends for a turn with *rows* under its request."""
    return build_interrupted_turn_preamble(
        [{"role": "user", "content": "Write the plan."}, *rows],
        opener_inject_kinds=TURN_OPENING_INJECT_KINDS,
    )


def _adds_up(whole: str, cut: str) -> bool:
    """Whether *cut* is the start and the end of *whole*, and its note counts what is between.

    A row break can stand beside the note, where the text on that side ends a row.
    """
    [note] = _NOTE.finditer(cut)
    left_out = int(note[1].replace(",", ""))
    before, after = cut[: note.start()], cut[note.end() :]
    return any(
        before == whole[:start] + row_break and after in (rest, "\n" + rest)
        for row_break in ("", "\n")
        for start in (len(before) - len(row_break),)
        for rest in (whole[start + left_out :],)
    )


def _shows(text: str, secret: str) -> bool:
    return any(secret[at : at + 8] in text for at in range(len(secret) - 7))


async def _answers_and_dies(engine: _Engine) -> AsyncIterator[AcpEvent]:
    yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=_ANSWER)
    raise engine.die()


@pytest.mark.asyncio
async def test_a_chat_whose_engine_dies_goes_on_from_the_end_of_its_answer(chat):  # noqa: F811
    _first, retried = await chat(_answers_and_dies)
    answer = retried.split("\n[END INTERRUPTED TURN]")[0].split(_LABEL)[1]
    assert answer.startswith("1. Step 1 of the plan is done.") and answer.endswith(_END)
    assert _adds_up(_ANSWER, answer) and 3900 < len(answer) <= 4000
    assert retried.endswith(_CONN_RECOVER_MSG + ALREADY_SHOWN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reader", ["a-linked-thread", "a-scheduled-job", "a-desktop-routine", "a-bot"]
)
async def test_a_reader_away_from_the_screen_is_not_said_to_have_the_answer(
    chat, reader  # noqa: F811
):
    """Only what the next turn writes reaches the thread, is kept as the job's result or in a
    routine's history, or is what a Bot reads of its worker."""
    slot = chat.state.get_or_create_slot("cut")
    if reader == "a-linked-thread":
        room = ChannelLink("slack", channel_id="C1", thread_id="1.0")
        chat.state.sessions.set_mirror_link(effective_session_key(slot), room)
    elif reader == "a-scheduled-job":
        slot.linked_session_key = "cron:job1"
    elif reader == "a-desktop-routine":
        slot._created_by = desktop_routine._creator(SimpleNamespace(id="job1"))
    else:
        bot = chat.state.get_or_create_slot("bot")
        bot.mode, bot.agent = DM_SLOT_MODE, "scout"
        bot.task = asyncio.get_running_loop().create_future()  # it reads once it is idle
        slot._created_by, slot._reports_to_creator = bot.key, True
    _first, retried = await chat(_answers_and_dies)
    if reader == "a-bot":
        assert mate_thread_wakes._pending(chat.state)["bot"]["cut"]["reply"] == "Done."
    assert f"{_END}\n[END INTERRUPTED TURN]" in retried
    assert retried.endswith(_CONN_RECOVER_MSG)


def test_every_cut_keeps_the_end_and_counts_what_is_left_out():
    """Wherever its edges fall: in a row, on a row break, with whole rows between them."""
    sizes, cap = (1, 5, 6, 7, 43, 44, 49, 50, 300), 100
    for lengths in itertools.chain(*(itertools.product(sizes, repeat=n) for n in (1, 2, 3))):
        letters = map(chr, itertools.count(0x4E00))  # no two alike, so each tells its place
        texts = ["".join(itertools.islice(letters, size)) for size in lengths]
        rows = [row for text in texts for row in (_own(text), _steer(), _notice())]
        # A steer stays in its place and, like the notice, spends none of the room.
        *parts, rest = _partial_turn_output(rows, user_cap=100, assist_cap=cap).split(
            f"\n{_STEERED}"
        )
        assert len(parts) == len(texts) and rest == "", lengths
        for part, text in zip(parts, texts):
            assert set(_NOTE.sub("", part)) <= {*text, "\n"}, lengths
        whole, cut = "\n".join(texts), "".join(parts)
        if len(whole) <= cap:
            assert cut == whole, lengths
            continue
        assert _adds_up(whole, cut) and len(cut) <= cap, (lengths, cut)
        before, _count, after = _NOTE.split(cut)
        assert len(after) > 5 * len(before.strip()), (lengths, cut)


def test_an_answer_with_room_is_handed_back_whole():
    block = _restore(_own("a" * 1999), _own("b" * 2000))  # with the break between: 4,000
    assert block.endswith(f"\n\n{_LABEL}{'a' * 1999}\n{'b' * 2000}\n[END INTERRUPTED TURN]")
    assert keep_end(f"\n\n{'a' * 500}\n", 500) == "a" * 500


def test_a_turn_without_words_of_the_model_has_none_on_the_screen():
    """A steer is the user's own, and a notice the gateway wrote is no answer."""
    assert f"{_LABEL}{_STEERED}\n" in _restore(_notice(), _steer())
    assert already_shown([_notice(), _steer()]) == ""


def test_a_stopped_turn_is_cut_by_the_same_rule(tmp_path):
    log = ConversationLog(base_dir=tmp_path)
    log.append("s", "user", "Write the plan.")
    log.append("s", "assistant", _ANSWER)
    log.append("s", "system", json.dumps({"kind": "stop_event", "id": "1", "state": "stopped"}))
    block = build_cancelled_turn_preamble(log, "s").removesuffix("\n[END PREVIOUS TURN]")
    answer = block.split("Partial assistant response before cancel:\n")[1]
    assert _adds_up(_ANSWER, answer) and answer.endswith(_END) and len(answer) <= 2000


@pytest.mark.asyncio
async def test_a_crashed_task_step_is_cut_by_the_same_rule(tmp_path, monkeypatch):
    monkeypatch.setattr(task_step, "SECOND_PARTIAL", _ANSWER)
    passed, prompts, _task = await task_step._run(tmp_path, monkeypatch, "death-after-output")
    assert passed
    said = task_step._failed_section(prompts[2]).split("Partial output before crash:\n")[1]
    answer = said.split("\n\nContinue from where you left off.")[0]
    assert _adds_up(_ANSWER, answer) and answer.endswith(_END) and len(answer) <= 500


@pytest.mark.parametrize("label, secret", _SECRETS.values(), ids=_SECRETS)
def test_a_secret_stays_hidden_wherever_the_cut_falls(tmp_path, label, secret):
    """With redaction on, as in a process that was told no setting, a row is stored masked,
    and a cut picks from that text."""
    log = ConversationLog(base_dir=tmp_path)
    filler = "The log says so. " * 400
    said = f" {label}{secret} "
    seen_bare = []
    for back in range(0, len(said), 3):  # into the secret, by both edges of the cut
        for at in (493 - back, len(filler) - 3457 + back):
            answer = filler[:at] + said + filler[at:]
            log.append(f"{at}", "assistant", answer)
            block = _restore(*log.recent(f"{at}", 1))
            assert _NOTE.search(block) and not _shows(block, secret), at
            seen_bare.append(_shows(_restore(_own(answer)), secret))
    assert sum(seen_bare) > len(seen_bare) / 2, "the cut's edges miss the secret"


@pytest.mark.asyncio
@pytest.mark.parametrize("label, secret", _SECRETS.values(), ids=_SECRETS)
async def test_a_secret_at_the_end_of_an_answer_stays_hidden(
    chat, tmp_path, monkeypatch, label, secret  # noqa: F811
):
    """Of a chat's streamed answer and of a task step's."""
    answer = f"{_ANSWER}\n{label}{secret}"

    async def answers_and_dies(engine: _Engine) -> AsyncIterator[AcpEvent]:
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=answer)
        raise engine.die()

    _first, retried = await chat(answers_and_dies)
    monkeypatch.setattr(task_step, "SECOND_PARTIAL", answer)
    _passed, steps, _task = await task_step._run(tmp_path, monkeypatch, "death-after-output")
    for prompt in (retried, steps[2]):
        assert f"{_END}\n" in prompt  # its end is there
        assert not _shows(prompt, secret)


@pytest.mark.asyncio
async def test_off_the_first_part_is_handed_back(runtime_fabric_off, tmp_path, monkeypatch):
    monkeypatch.delattr(kiro_crew, "cut_answer_fabric")
    monkeypatch.setitem(sys.modules, "kiro_crew.cut_answer_fabric", None)
    monkeypatch.setattr(task_step, "SECOND_PARTIAL", _ANSWER)
    block = _restore(_own(_ANSWER))
    assert block.endswith(f"\n\n{_LABEL}{_ANSWER[:4000]}… [truncated]\n[END INTERRUPTED TURN]")
    _passed, steps, _task = await task_step._run(tmp_path, monkeypatch, "death-after-output")
    assert f"before crash:\n{_ANSWER[:500]}\n\nContinue from where you left off." in steps[2]
