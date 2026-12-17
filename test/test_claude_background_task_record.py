"""Claude Code's backgrounded shells in the backend-neutral background-task record.

Read from the recorded ``raw-sdk-background-shell`` fixture (a ``run_in_background``
Bash: its ``task_started``, then between prompts its end), through the same
``raw_sdk_tasks.take`` the transport reader runs.
"""

from __future__ import annotations

import pytest
from acp_frame_replay_harness import CORPUS, read_fixture

from kiro_crew.acp import raw_sdk_tasks
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, JsonRpcMessage
from kiro_crew.agent_sdk import background_tasks as bt

FIXTURE = CORPUS / "claude" / "raw-sdk-background-shell.jsonl"


@pytest.fixture
def _fresh_store(monkeypatch):
    """The store this test starts with (the suite-wide reset gave every test a cold
    one), with the ``kas_background_jobs`` preview on: off, nothing is recorded."""
    monkeypatch.setattr(bt, "preview_on", lambda cfg=None: True)
    return bt.STORE


def test_with_the_preview_off_a_backgrounded_shell_is_not_recorded(monkeypatch):
    """Preview off is today's behaviour: no record, so no frame, no restart notice
    and no saved row for a chat whose owner never turned the preview on."""
    monkeypatch.setattr(bt, "preview_on", lambda cfg=None: False)
    msgs = _messages()
    session = _session_of(msgs)
    client = _client(session)
    for msg in msgs:
        raw_sdk_tasks.take(client, msg)
    assert bt.STORE.tasks(session) == []
    assert bt.STORE.live_session_ids() == frozenset()


def test_a_shell_recorded_before_the_preview_went_off_still_gets_its_end(monkeypatch):
    """Switching the preview off does not freeze a recorded shell at ``launched``: a
    gateway stop would then call a finished job interrupted."""
    msgs = _messages()
    session = _session_of(msgs)
    client = _client(session)
    preview = [True]
    monkeypatch.setattr(bt, "preview_on", lambda cfg=None: preview[0])
    for msg in msgs:
        subtype = ((msg.params or {}).get("message") or {}).get("subtype")
        if subtype == "task_notification":
            preview[0] = False
        raw_sdk_tasks.take(client, msg)
    [task] = bt.STORE.tasks(session)
    assert task.status == bt.STATUS_COMPLETED and task.exit_code == 0
    assert bt.STORE.live_session_ids() == frozenset()


def _messages() -> list[JsonRpcMessage]:
    _meta, frames = read_fixture(FIXTURE)
    return [JsonRpcMessage.from_dict(frame) for frame in frames]


def _client(session: str) -> AcpClient:
    client = AcpClient(acp_backend=ACP_BACKEND_CLAUDE)
    client._session_id = session
    return client


def _session_of(msgs: list[JsonRpcMessage]) -> str:
    for msg in msgs:
        params = msg.params if isinstance(msg.params, dict) else {}
        if isinstance(params.get("sessionId"), str):
            return params["sessionId"]
    raise AssertionError("the fixture names no session")


def test_a_backgrounded_shell_is_launched_then_ends_with_its_exit_code(_fresh_store):
    msgs = _messages()
    session = _session_of(msgs)
    client = _client(session)
    states: list[str] = []
    _fresh_store.bind(session, "dashboard:x", lambda _sid, task: states.append(task.status))
    for msg in msgs:
        raw_sdk_tasks.take(client, msg)
    [task] = _fresh_store.tasks(session)
    assert task.backend == bt.BACKEND_CLAUDE and task.kind == bt.KIND_SHELL
    assert states[0] == bt.STATUS_LAUNCHED and task.status == bt.STATUS_COMPLETED
    assert task.exit_code == 0 and task.tool_call_id
    # Claude Code names no end time: the record's own, so the dashboard keeps the
    # ended shell in its recent list (``ActivityDock.dockTasks``).
    assert task.ended_at is not None and bt.iso_time(task.ended_at) == task.ended_at
    # Claude Code offers a client no cancel, move or output.
    wire = task.to_wire("slot")
    assert not wire["can_cancel"] and not wire["can_read_output"]


@pytest.mark.parametrize("new_id_first", [False, True], ids=["load", "fresh-conversation"])
def test_a_lost_session_ends_its_launched_shells_as_outcome_unknown(_fresh_store, new_id_first):
    """A fresh conversation sets the client's new session id before it forgets the
    tasks; the shells still end under the session they were recorded in."""
    msgs = _messages()
    session = _session_of(msgs)
    client = _client(session)
    started = [
        m
        for m in msgs
        if m.method == raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE
        and (m.params or {}).get("message", {}).get("subtype") == "task_started"
    ]
    assert started
    for msg in started:
        raw_sdk_tasks.take(client, msg)
    assert _fresh_store.tasks(session)[0].status == bt.STATUS_LAUNCHED
    if new_id_first:
        client._session_id = "the-fresh-conversation"
    raw_sdk_tasks.forget_tasks(client)
    assert _fresh_store.tasks(session)[0].status == bt.STATUS_OUTCOME_UNKNOWN


def test_the_exit_code_is_the_one_reported_after_the_task_name(_fresh_store):
    client = _client("s-exit")

    def sdk(message: dict) -> JsonRpcMessage:
        return JsonRpcMessage.from_dict(
            {
                "jsonrpc": "2.0",
                "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
                "params": {"sessionId": "s-exit", "message": {"type": "system", **message}},
            }
        )

    # A long name too: its end, past the summary's display length, is still read.
    name = "Print exit 7 and then finish successfully " + "x" * 250
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_started",
                "task_id": "t1",
                "task_type": "local_bash",
                "description": name,
                "is_backgrounded": True,
            }
        ),
    )
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t1",
                "status": "completed",
                "summary": f'Background command "{name}" completed (exit code 0)',
            }
        ),
    )
    [task] = _fresh_store.tasks("s-exit")
    assert task.status == bt.STATUS_COMPLETED and task.exit_code == 0


@pytest.mark.parametrize(
    ("status", "ending", "code"),
    [
        ("completed", "completed (exit code 0)", 0),
        ("failed", "failed with exit code 3", 3),
        ("stopped", "was stopped", None),
    ],
)
@pytest.mark.parametrize("pad", [0, 4069], ids=["short", "cut-at-the-name"])
def test_only_the_clause_that_ends_the_summary_gives_the_exit_code(
    _fresh_store, status, ending, code, pad
):
    """A name past the kept length can end in words such as "exit 7"; only the
    summary's own last clause gives the exit code, and a summary too long to read
    to its end gives none (the cut could fall right after the name's "exit 7")."""
    client = _client("s-tail")
    name = "x" * (pad or 300) + " exit 7"
    if pad:
        code = None
    for message in (
        {"subtype": "task_started", "task_type": "local_bash", "is_backgrounded": True},
        {"subtype": "task_notification", "summary": f'Background command "{name}" {ending}'},
    ):
        message.update(task_id="t1", description=name, status=status)
        raw_sdk_tasks.take(
            client,
            JsonRpcMessage.from_dict(
                {
                    "jsonrpc": "2.0",
                    "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
                    "params": {"sessionId": "s-tail", "message": {"type": "system", **message}},
                }
            ),
        )
    [task] = _fresh_store.tasks("s-tail")
    assert not task.live and task.exit_code == code


def test_a_resumed_shell_starts_its_new_run_with_no_end_of_its_own(_fresh_store):
    """A resumed task's earlier end (time, exit code, stop) is not its new run's: the
    new run shows none while it runs, and gets its own end when it ends."""
    store = _fresh_store
    store.upsert("s", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_LAUNCHED)
    store.upsert("s", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_COMPLETED, exit_code=0)
    first = store.get("s", "t")
    first.ended_at = "2026-01-01T00:00:00Z"
    store.upsert("s", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_LAUNCHED, resumed=True)
    running = store.get("s", "t")
    assert (running.ended_at, running.exit_code, running.stop_reason) == (None, None, None)
    store.upsert("s", bt.BACKEND_CLAUDE, "t", status=bt.STATUS_STOPPED)
    ended = store.get("s", "t")
    assert ended.exit_code is None
    assert ended.ended_at is not None and ended.ended_at != "2026-01-01T00:00:00Z"


def test_a_late_frame_of_an_earlier_run_does_not_reach_the_record(_fresh_store):
    client = _client("s-late")

    def sdk(message: dict) -> JsonRpcMessage:
        return JsonRpcMessage.from_dict(
            {
                "jsonrpc": "2.0",
                "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
                "params": {"sessionId": "s-late", "message": {"type": "system", **message}},
            }
        )

    name = "Run the build"
    start = {"task_type": "local_bash", "description": name, "is_backgrounded": True}
    raw_sdk_tasks.take(
        client, sdk({"subtype": "task_started", "task_id": "t", "run_id": "r1", **start})
    )
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t",
                "run_id": "r1",
                "status": "completed",
                "summary": f'Background command "{name}" completed (exit code 0)',
            }
        ),
    )
    raw_sdk_tasks.take(
        client, sdk({"subtype": "task_started", "task_id": "t", "run_id": "r2", **start})
    )
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t",
                "run_id": "r2",
                "status": "failed",
                "summary": f'Background command "{name}" failed (exit code 9)',
            }
        ),
    )
    # r1's notification again, late.
    raw_sdk_tasks.take(
        client,
        sdk(
            {
                "subtype": "task_notification",
                "task_id": "t",
                "run_id": "r1",
                "status": "completed",
                "summary": f'Background command "{name}" completed (exit code 0)',
            }
        ),
    )
    [task] = _fresh_store.tasks("s-late")
    assert task.status == bt.STATUS_FAILED and task.exit_code == 9


def test_a_resumed_run_moved_to_the_background_later_drops_the_earlier_end(_fresh_store):
    """r2 starts in the foreground and a later patch backgrounds it: its first
    publication still opens the new run, so r1's end does not show on it."""
    client = _client("s-move")

    def take(message: dict) -> None:
        raw_sdk_tasks.take(
            client,
            JsonRpcMessage.from_dict(
                {
                    "jsonrpc": "2.0",
                    "method": raw_sdk_tasks.METHOD_CLAUDE_SDK_MESSAGE,
                    "params": {"sessionId": "s-move", "message": {"type": "system", **message}},
                }
            ),
        )

    name = "Run the build"
    shell = {"task_type": "local_bash", "description": name, "task_id": "t"}
    take({"subtype": "task_started", "run_id": "r1", "is_backgrounded": True, **shell})
    take(
        {
            "subtype": "task_notification",
            "task_id": "t",
            "run_id": "r1",
            "status": "completed",
            "summary": f'Background command "{name}" completed (exit code 0)',
        }
    )
    take({"subtype": "task_started", "run_id": "r2", "is_backgrounded": False, **shell})
    take({"subtype": "task_updated", "task_id": "t", "patch": {"is_backgrounded": True}})
    [task] = _fresh_store.tasks("s-move")
    assert task.status == bt.STATUS_LAUNCHED
    assert (task.ended_at, task.exit_code) == (None, None)
    take(
        {
            "subtype": "task_notification",
            "task_id": "t",
            "run_id": "r2",
            "status": "stopped",
            "summary": f'Background command "{name}" was stopped',
        }
    )
    [task] = _fresh_store.tasks("s-move")
    assert task.status == bt.STATUS_STOPPED and task.exit_code is None
    assert task.ended_at is not None
