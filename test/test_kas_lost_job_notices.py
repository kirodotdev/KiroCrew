"""A job's end notice a KAS turn ended without reading still reaches the agent.

A notice KAS holds for a running turn (``bufferOnly``) is cleared from the buffer when
the turn ends unread (``steering_cleared``). After a stopped turn KAS starts a turn of
its own that reads it (``notification-rewake``): that turn is the job's wake. After a
failed turn KAS starts none, so the next prompt carries the notice. The frames follow
the ones KAS 0.66.179 sent on a real gateway: a turn a person stopped (``turn_end``
``cancelled``, ``steering_cleared``, an untagged ``turn_start``, chunks with
``agentInitiatedReason: notification-rewake``) and a turn the network cut (``turn_end``
``error``, ``steering_cleared``, no turn).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_update_provider import _UNALLOCATABLE_PID

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_frame_queue import SessionFrameQueue
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.types import ACP_BACKEND_KAS, ACP_BACKEND_KIRO, EVENT_COMPLETE, JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.agent_sdk import held_job_notices as held
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

SID = "sA"
JOB = "toolu_job1"
NOTICE = f"notify-job-{JOB}"
#: The prompt the session advertised, as the handle keeps it (``bounded_commands``).
ADVERTISED = [{"name": "review", "type": "prompt", "original_name": "rv"}]
TEXT = (
    "[JOB NOTIFICATION]\n\nA background job you started has ended. This notification is "
    'from Kiro, not from the user.\n\n<notification id="notify-job-toolu_job1">\n'
    "<result>\nOutput:\nLN374283\n</result>\n</notification>"
)


def _frame(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage.from_dict(
        {
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": SID, "update": update},
        }
    )


def _info(**kiro: Any) -> JsonRpcMessage:
    return _frame({"sessionUpdate": "session_info_update", "_meta": {"kiro": kiro}})


def _notice_row(job: str = JOB) -> JsonRpcMessage:
    note = {
        "kind": "system-notification",
        "status": "success",
        "notifyId": f"notify-job-{job}",
        "jobId": job,
        "jobEnd": {"status": "completed", "durationMs": 20038},
        "bufferOnly": True,
    }
    return _frame(
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": TEXT},
            "_meta": {"kiro": {"notification": note, "source": "steer"}},
        }
    )


def _turn_end(stop_reason: str) -> JsonRpcMessage:
    return _info(kind="turn_end", stopReason=stop_reason, turnEnd={"stopReason": stop_reason})


def _cleared(*ids: str) -> JsonRpcMessage:
    return _info(kind="steering_cleared", messageIds=list(ids))


def _rewake_chunk() -> JsonRpcMessage:
    return _frame(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "The job printed this line"},
            "_meta": {
                "kiro": {"agentInitiated": True, "agentInitiatedReason": "notification-rewake"}
            },
        }
    )


def _stopped_turn(job: str = JOB) -> JsonRpcMessage:
    """A turn a person stopped with *job*'s notice unread: the frames up to KAS's turn."""
    for frame in (_notice_row(job), _turn_end("cancelled"), _cleared(f"notify-job-{job}")):
        jobs.observe_frame(SID, frame)
    start = _info(kind="turn_start", messageId="m-turn-start")
    jobs.observe_frame(SID, start)
    return start


def _failed_turn() -> None:
    for frame in (_notice_row(), _turn_end("error"), _cleared(NOTICE)):
        jobs.observe_frame(SID, frame)


def _prompt_start() -> None:
    jobs.observe_frame(SID, _info(kind="turn_start", userMessageTag="prompt_2"))


# ── a stopped turn ──


def test_the_turn_kas_starts_after_a_stop_is_the_jobs_wake():
    start = _stopped_turn()
    assert bt.STORE.is_job_wake(SID, start) is True
    jobs.observe_frame(SID, _rewake_chunk())
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_origin(SID) == {"reason": "job_end", "task_id": JOB}
    assert SID not in held._HELD


def test_a_rewake_no_job_notice_was_cleared_for_is_a_check_in():
    """KAS rewakes for its other notices too (a code review's): no job's wake."""
    bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_RUNNING)
    start = _info(kind="turn_start", messageId="m-turn-start")
    jobs.observe_frame(SID, _turn_end("cancelled"))
    jobs.observe_frame(SID, _cleared("notify-review-1"))
    jobs.observe_frame(SID, start)
    assert bt.STORE.is_job_wake(SID, start) is False
    jobs.observe_frame(SID, _rewake_chunk())
    bt.STORE.take_wake(SID)
    assert bt.STORE.wake_origin(SID) == {"reason": "check_in", "task_id": None}


def test_a_frame_between_the_clear_and_the_turn_leaves_the_wake():
    jobs.observe_frame(SID, _notice_row())
    jobs.observe_frame(SID, _turn_end("cancelled"))
    jobs.observe_frame(SID, _cleared(NOTICE))
    jobs.observe_frame(SID, _info(kind="context_usage"))
    start = _info(kind="turn_start", messageId="m-turn-start")
    jobs.observe_frame(SID, start)
    assert bt.STORE.is_job_wake(SID, start) is True


def test_a_notice_cleared_before_its_turns_end_was_seen_wakes_nothing():
    held.note_held(SID, NOTICE, TEXT)
    bt.STORE.note_wake_notification(SID, JOB, notice_id=NOTICE, held=True)
    jobs.observe_frame(SID, _cleared(NOTICE))
    assert bt.STORE.note_wake_start(SID) is False
    assert SID not in held._HELD


def test_the_rewake_reason_reads_as_the_stores_own():
    update = _rewake_chunk().params["update"]
    assert jobs.wake_reason(update) == bt.WAKE_REASON_REWAKE


# ── a failed turn ──


def test_a_failed_turns_notice_is_owed_until_a_prompt_carrying_it_starts():
    _failed_turn()
    assert held.carry_owed(SID) == [TEXT]
    _prompt_start()
    assert held.carry_owed(SID) == []
    assert SID not in held._HELD


def test_a_rewound_prompt_leaves_the_notice_to_the_one_sent_again():
    """Kiro Crew drops a prompt that got no answer before it sends it again."""
    _failed_turn()
    assert held.carry_owed(SID) == [TEXT]
    _prompt_start()
    held.note_rewound(SID)
    assert held.carry_owed(SID) == [TEXT]
    _prompt_start()
    held.note_rewound(SID)
    held.note_rewound("sB")
    assert held.carry_owed(SID) == [TEXT]


def test_a_prompt_built_before_the_failure_does_not_tell_it():
    _failed_turn()
    _prompt_start()  # a prompt that carried nothing: KAS's history has no notice
    assert held.carry_owed(SID) == [TEXT]


def test_a_turn_kas_starts_does_not_tell_an_owed_notice():
    _failed_turn()
    assert held.carry_owed(SID) == [TEXT]
    jobs.observe_frame(SID, _info(kind="turn_start", messageId="m-wake"))
    assert held.carry_owed(SID) == [TEXT]


def test_a_command_leaves_an_owed_notice_owed():
    """A build whose prompt never went out carried it; the command after it did not."""
    _failed_turn()
    assert held.carry_owed(SID) == [TEXT]
    assert held.carry_owed(SID, carries=False) == []
    _prompt_start()
    assert held.carry_owed(SID) == [TEXT]


def test_an_owed_notice_ends_no_wait_and_no_read_takes_it():
    _failed_turn()
    assert held.take_for_wait(SID, "w1") is False
    held.note_read(SID, NOTICE)
    assert held.carry_owed(SID) == [TEXT]


def test_an_owed_notice_with_no_text_is_let_go():
    held.note_held(SID, NOTICE)
    held.note_turn_end(SID, held.STOP_FAILED)
    bt.STORE.note_wake_notification(SID, JOB, notice_id=NOTICE, held=True)
    jobs.observe_frame(SID, _cleared(NOTICE))
    assert bt.STORE.note_wake_start(SID) is False
    assert SID not in held._HELD


def test_the_next_prompt_carries_the_notice_first_and_a_command_none():
    _failed_turn()
    command = [{"type": "text", "text": "/review"}]
    jobs.carry_owed_notices(SID, command, "/review", ADVERTISED)
    assert command == [{"type": "text", "text": "/review"}]
    blocks = [{"type": "text", "text": "go on"}]
    jobs.carry_owed_notices(SID, blocks, "go on", ADVERTISED)
    assert blocks == [{"type": "text", "text": TEXT}, {"type": "text", "text": "go on"}]


@pytest.mark.parametrize(
    ("message", "command"),
    [
        ("/review", True),
        ("  /review the diff", True),
        ("/rv", True),
        ("/work/build.log is the log; why did it fail?", False),
        ("/help", False),
        ("/", False),
        ("review", False),
    ],
)
def test_kas_runs_as_a_command_only_an_advertised_prompts_name(message, command):
    """KAS expands ``/<name>`` of a prompt it lists; any other text is a message."""
    assert jobs._runs_as_command(message, ADVERTISED) is command


# ── the bounds ──


def _texts() -> dict[str, list[str]]:
    """Each session's notice texts, as the record holds them."""
    return {sid: [n.text for n in by_id.values()] for sid, by_id in held._HELD.items()}


def _owed_text(text: str) -> list[str]:
    """What the next prompt carries of a notice *text* a failed turn left unread."""
    held.note_held(SID, NOTICE, text)
    held.note_turn_end(SID, held.STOP_FAILED)
    held.note_cleared(SID, [NOTICE])
    return held.carry_owed(SID)


@pytest.mark.parametrize(
    "body",
    [
        "<result>\n" + "r" * held.TEXT_MAX + "\n</result>",
        "<hook_instructions>\n"
        + "h" * held.TEXT_MAX
        + "\n</hook_instructions>\n<result>\n"
        + "r" * held.TEXT_MAX
        + "\n</result>",
    ],
    ids=["result", "hook-instructions-first"],
)
def test_a_long_text_is_cut_between_its_tags_and_says_so(body):
    """Each part stays in its own element, and the user's text follows the closing tag."""
    head = f'[JOB NOTIFICATION]\n\n<notification id="{NOTICE}">\n'
    notice = f"{head}{body}\n</notification>"
    (text,) = _owed_text(notice)
    assert len(text) <= held.TEXT_MAX
    assert held.TEXT_CUT in text
    assert held._TAG.findall(text) == held._TAG.findall(notice)
    assert text.startswith(head)
    assert text.endswith("\n</result>\n</notification>")
    parts = held._TAG.split(text)
    for tag, filler in (("<result>", "r"), ("<hook_instructions>", "h")):
        if tag in parts:
            inside = parts[parts.index(tag) + 1].replace(held.TEXT_CUT, "").strip("\n")
            assert inside
            assert set(inside) == {filler}


def test_a_long_attribute_is_cut_and_the_result_kept_whole():
    """An attribute value is data too: a long one is cut, not the notice dropped."""
    head = f'[JOB NOTIFICATION]\n\n<notification id="{NOTICE}" description="'
    tail = '" status="completed">\n<result>\nLN374283\n</result>\n</notification>'
    (text,) = _owed_text(head + "d" * held.TEXT_MAX + tail)
    assert len(text) <= held.TEXT_MAX
    assert text.startswith(head)
    assert text.endswith(tail)
    assert held.TEXT_CUT in text[len(head) : -len(tail)]


def test_the_data_is_the_text_between_tags_and_each_attribute_value():
    text = 'a<t x="1" y>b<u ">c'
    pieces, data = held._pieces(text)
    assert "".join(pieces) == text
    assert [pieces[i] for i in data] == ["a", "1", "b", "c"]


def test_a_text_whose_markup_alone_passes_the_bound_is_dropped_its_notice_kept():
    """Without its text the notice still ends a wait, and a failed turn owes nothing."""
    held.note_held(SID, NOTICE, "<t>" * held.TEXT_MAX)
    assert _texts() == {SID: [""]}
    assert held._DROPPED["text"] == 1
    assert held.take_for_wait(SID, "w1") is True
    held.note_turn_end(SID, held.STOP_FAILED)
    held.note_cleared(SID, [NOTICE])
    assert held.carry_owed(SID) == []
    assert SID not in held._HELD


def test_a_turn_end_keeps_whether_it_failed_not_its_stop_reason():
    held.note_held(SID, NOTICE, TEXT)
    held.note_turn_end(SID, "x" * 100_000)
    assert [n.failed for n in held._HELD[SID].values()] == [False]


def test_the_texts_over_every_session_are_bounded(monkeypatch):
    monkeypatch.setattr(held, "TEXTS_MAX", 25)
    for n in range(3):
        held.note_held(f"s{n}", f"n{n}", "t" * 10)
    assert _texts() == {"s0": [""], "s1": ["t" * 10], "s2": ["t" * 10]}
    assert held._DROPPED["text"] == 1
    held.note_read("s1", "n1")
    held.note_held("s3", "n3", "t" * 15)
    assert _texts() == {"s0": [""], "s2": ["t" * 10], "s3": ["t" * 15]}
    assert held._DROPPED["text"] == 1


def test_the_text_bound_drops_the_text_held_longest_in_any_session(monkeypatch):
    """The session written last can hold the oldest text: it goes, not a newer one."""
    monkeypatch.setattr(held, "TEXTS_MAX", 25)
    held.note_held("sA", "a1", "t" * 10)
    held.note_held("sB", "b1", "t" * 10)
    held.note_held("sA", "a2", "t" * 10)
    assert _texts() == {"sB": ["t" * 10], "sA": ["", "t" * 10]}


def test_a_notice_past_the_text_bound_still_ends_its_wait_and_gives_its_wake(monkeypatch):
    """Only the text goes: the ids and the wait state the notice keeps are bounded."""
    monkeypatch.setattr(held, "TEXTS_MAX", 25)
    jobs.observe_frame(SID, _notice_row())
    held.note_held("sB", "b1", "t" * 10)
    assert _texts() == {SID: [""], "sB": ["t" * 10]}
    assert held.take_for_wait(SID, "w1") is True
    jobs.observe_frame(SID, _turn_end("cancelled"))
    jobs.observe_frame(SID, _cleared(NOTICE))
    assert bt.STORE.note_wake_start(SID) is True


def test_an_owed_notice_past_the_text_bound_goes(monkeypatch):
    """Its text is all an owed notice holds."""
    monkeypatch.setattr(held, "TEXTS_MAX", 25)
    held.note_held(SID, NOTICE, "t" * 20)
    held.note_turn_end(SID, held.STOP_FAILED)
    held.note_cleared(SID, [NOTICE])
    held.note_held("sB", "b1", "t" * 10)
    assert _texts() == {"sB": ["t" * 10]}
    assert held.carry_owed(SID) == []
    assert held._DROPPED["text"] == 1


# ── through a real prompt ──


def _handle(backend: str, queue: asyncio.Queue) -> tuple[AcpSessionHandle, AcpRuntime]:
    rt = AcpRuntime(work_dir="/tmp", acp_backend=backend)
    proc = MagicMock()
    proc.stdout = asyncio.StreamReader()
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = _UNALLOCATABLE_PID
    rt._process = proc
    rt._pid = _UNALLOCATABLE_PID
    rt._initialized = True
    rt._session_queues[SID] = queue
    return AcpSessionHandle(SID, queue, rt), rt


async def _sent_prompt(
    backend: str, message: str, queue: asyncio.Queue | None = None, *, command: bool = False
) -> list[dict[str, Any]]:
    """The prompt blocks *message* went out with, sent as a *command* or a prompt, on a
    session with background jobs on unless *queue* says otherwise, that advertised
    :data:`ADVERTISED`."""
    handle, rt = _handle(backend, KasJobsFrameQueue() if queue is None else queue)
    handle._advertised_commands = tuple(ADVERTISED)
    sent: dict[str, Any] = {}

    async def _send(_method: str, params: dict[str, Any], **_kwargs: Any) -> int:
        sent.update(params)
        handle._queue.put_nowait(JsonRpcMessage(id=7, result={"stopReason": "end_turn"}))
        return 7

    rt.send_request = AsyncMock(side_effect=_send)  # type: ignore[method-assign]
    send = handle.stream_command if command else handle.prompt
    gen = send(message, timeout=FALLBACK_TIMEOUT_SECS)
    try:
        while (await finished(gen.__anext__(), "the next turn event")).kind != EVENT_COMPLETE:
            pass
    finally:
        with contextlib.suppress(Exception):
            await gen.aclose()
    return sent["prompt"]


@pytest.mark.asyncio
async def test_a_kas_prompt_carries_the_owed_notice_ahead_of_its_own_text():
    _failed_turn()
    blocks = await _sent_prompt(ACP_BACKEND_KAS, "hello")
    assert blocks[0] == {"type": "text", "text": TEXT}
    assert any("hello" in str(b.get("text")) for b in blocks[1:])


@pytest.mark.asyncio
async def test_a_message_that_starts_with_a_path_carries_the_owed_notice():
    """A ``/`` first is no command unless it names a prompt the session listed."""
    _failed_turn()
    blocks = await _sent_prompt(ACP_BACKEND_KAS, "/work/build.log is the log; why did it fail?")
    assert blocks[0] == {"type": "text", "text": TEXT}


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [False, True], ids=["prompt", "stream_command"])
async def test_an_advertised_prompts_command_carries_nothing_and_keeps_it_owed(command):
    """The provider sends a KAS command as a prompt, and the handle's own command path
    does too: either way KAS must read ``/<name>`` first."""
    _failed_turn()
    blocks = await _sent_prompt(ACP_BACKEND_KAS, "/review", command=command)
    assert blocks[0]["text"] == "/review"
    assert all(b.get("text") != TEXT for b in blocks)
    assert held.carry_owed(SID) == [TEXT]


@pytest.mark.asyncio
async def test_a_kas_session_with_jobs_off_carries_nothing_and_keeps_it_owed():
    """Its queue's reader records no frame, so no prompt's turn start would let it go."""
    _failed_turn()
    for _ in range(2):
        blocks = await _sent_prompt(ACP_BACKEND_KAS, "hello", SessionFrameQueue())
        assert all(b.get("text") != TEXT for b in blocks)
    assert held.carry_owed(SID) == [TEXT]


@pytest.mark.asyncio
async def test_another_harness_prompt_carries_nothing():
    _failed_turn()
    blocks = await _sent_prompt(ACP_BACKEND_KIRO, "hello")
    assert all(b.get("text") != TEXT for b in blocks)
    assert held.carry_owed(SID) == [TEXT]
