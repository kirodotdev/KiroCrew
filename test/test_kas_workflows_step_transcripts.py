"""A Kiro Workflows step's own conversation, kept from the frames its process sends."""

from __future__ import annotations

import asyncio
import json
import weakref

import pytest
from kas_workflow_helpers import FakeRuntime, make_router, name_chat_session

from kiro_crew.kas_workflows import step_transcripts, wire
from kiro_crew.kas_workflows.router_base import DashboardHooks, KasWorkflowError, StepNotStarted
from kiro_crew.kas_workflows.step_transcripts import StepTranscripts, render
from kiro_crew.testing.wait import await_until

SID = "sess_81c4db41-9212-49ba-a7d3-2f09908a77b5"
WID = "wf_4d59ddebfbc27732"
STEP = (WID, "investigate")


@pytest.fixture(autouse=True)
def _plain_redaction(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        "kiro_crew.platform.redact_via_context", lambda text: text.replace("SECRET", "[redacted]")
    )


@pytest.fixture(autouse=True)
def _switch_on(_floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.kas_workflows.chat.chat_workflows_enabled", lambda: True)


def _user(text: str, message_id: str = "m1") -> dict:
    return {
        "sessionUpdate": "user_message_chunk",
        "content": {"type": "text", "text": text},
        "_meta": {"kiro": {"messageId": message_id, "timestamp": "2026-11-21T10:00:00Z"}},
    }


def _say(text: str, *, thought: bool = False) -> dict:
    kind = "agent_thought_chunk" if thought else "agent_message_chunk"
    return {"sessionUpdate": kind, "content": {"type": "text", "text": text}}


def _call(call_id: str, title: str, raw_input: dict, *, kind: str = "execute", **kiro) -> dict:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": title,
        "kind": kind,
        "status": "pending",
        "rawInput": raw_input,
        "_meta": {"kiro": {"toolOrigin": "default", **kiro}},
    }


def _done(call_id: str, output: str, *, status: str = "completed") -> dict:
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "status": status,
        "content": [{"type": "content", "content": {"type": "text", "text": output}}],
    }


def _marker(kind: str, **fields) -> dict:
    return {
        "sessionUpdate": "session_info_update",
        "_meta": {
            "kiro": {"kind": kind, "timestamp": f"2026-11-21T10:0{len(kind) % 9}:00Z", **fields}
        },
    }


def _fold(updates: list[dict], *, complete: bool = True) -> dict:
    kept = StepTranscripts()
    kept.open(SID, STEP, complete=complete)
    for update in updates:
        kept.observe(SID, update, STEP)
    return render(kept.snapshot(SID), WID, "investigate", SID)


# ── Folding one step's frames ──


def test_a_steps_frames_become_its_transcript():
    out = _fold(
        [
            _marker("turn_start"),
            _user("You are running a READ-ONLY investigation."),
            _say("I'll start by ", thought=True),
            _say("cloning the repo.", thought=True),
            _call("c1", "Run command", {"command": "gh repo clone x SECRET"}),
            {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "in_progress"},
            _done("c1", "Cloning into 'x'..."),
            _call("c2", "Read File", {"path": "/r/lib/routes.ts", "offset": 0}, kind="read"),
            _done("c2", "export const routes = []"),
            _say("Found the routes."),
            _marker("turn_completion", promptTurnSummaries=[{"unit": "credit", "usage": 27.177}]),
            _marker("turn_completion", promptTurnSummaries=[{"unit": "credit", "usage": 1.5}]),
            _marker("turn_end"),
        ]
    )
    kinds = [(e["kind"], e.get("reasoning")) for e in out["entries"]]
    assert kinds == [
        ("user", None),
        ("assistant", True),
        ("tool", None),
        ("tool", None),
        ("assistant", False),
    ]
    user, thought, clone, read, say = out["entries"]
    assert thought["text"] == "I'll start by cloning the repo.", "adjacent chunks of one kind join"
    assert clone["status"] == "completed" and clone["output"] == "Cloning into 'x'..."
    assert clone["input"] == "gh repo clone x [redacted]", "text is redacted before it leaves"
    assert clone["toolKind"] == "execute" and clone["title"] == "Run command"
    assert read["input"] == "/r/lib/routes.ts" and read["toolKind"] == "read"
    assert say["text"] == "Found the routes."
    assert out["credits"] == pytest.approx(28.677)
    assert out["status"] == "idle" and out["truncated"] is False
    assert out["sessionId"] == SID and out["nodeId"] == "investigate"
    assert len({e["id"] for e in out["entries"]}) == 5, "every entry has its own id"


def test_a_step_mid_turn_reads_running():
    out = _fold([_marker("turn_start"), _call("c1", "Run command", {"command": "ls"})])
    assert out["status"] == "running"
    assert out["entries"][0]["status"] == "pending"


def test_kiro_agents_send_message_is_the_steps_note_and_an_mcp_servers_is_not():
    note = {"sessionId": "parent", "message": "Pick a colour", "severity": "warning"}
    out = _fold(
        [
            _call("n1", "Send Message", note, kind="other"),
            _call(
                "n2",
                "Send Message",
                {"text": "Build finished"},
                kind="other",
                serverName="kirocrew-core",
            ),
        ]
    )
    native, crew = out["entries"]
    assert native["name"] == "send_message"
    assert json.loads(native["input"]) == note, "the note's fields reach the pane as JSON"
    assert crew["name"] == "@kirocrew-core/Send Message"


def test_a_held_request_shows_its_call_waiting_until_kiro_agent_runs_it():
    kept = StepTranscripts()
    kept.open(SID, STEP, complete=True)
    kept.observe(SID, _call("c1", "Run command", {"command": "ls"}), STEP)

    assert kept.asked(SID, "c1") == STEP
    assert render(kept.snapshot(SID), WID, "n", SID)["entries"][0]["status"] == "waiting_approval"
    kept.observe(
        SID,
        {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "in_progress"},
        STEP,
    )
    assert render(kept.snapshot(SID), WID, "n", SID)["entries"][0]["status"] == "running"
    assert kept.asked(SID, "unknown-call") is None


def test_only_a_session_the_router_names_is_opened():
    kept = StepTranscripts()
    assert kept.observe(SID, _say("hi"), None) is None
    assert kept.snapshot(SID) is None


def test_a_transcript_opened_mid_session_reads_truncated():
    kept = StepTranscripts()
    assert kept.observe(SID, _say("late"), STEP) == STEP
    out = render(kept.snapshot(SID), WID, "investigate", SID)
    assert out["truncated"] is True and kept.complete(SID) is False
    assert [e["text"] for e in out["entries"]] == ["late"]


def test_no_transcript_renders_empty_and_truncated():
    out = render(None, WID, "investigate", SID)
    assert out["entries"] == [] and out["truncated"] is True and out["status"] == "idle"


def test_entries_are_capped_oldest_dropped(monkeypatch):
    monkeypatch.setattr(step_transcripts, "MAX_ENTRIES", 3)
    out = _fold([_user(f"m{n}", message_id=f"id{n}") for n in range(5)])
    assert [e["text"] for e in out["entries"]] == ["m2", "m3", "m4"] and out["truncated"]


def test_kept_text_is_capped_oldest_dropped(monkeypatch):
    monkeypatch.setattr(step_transcripts, "MAX_SESSION_CHARS", 25)
    out = _fold(
        [
            _user("a" * 10, message_id="1"),
            _user("b" * 10, message_id="2"),
            _user("c" * 10, message_id="3"),
        ]
    )
    assert [e["text"] for e in out["entries"]] == ["b" * 10, "c" * 10] and out["truncated"]


def test_sessions_are_capped_least_recently_changed_dropped(monkeypatch):
    monkeypatch.setattr(step_transcripts, "MAX_SESSIONS", 2)
    kept = StepTranscripts()
    for sid in ("s1", "s2"):
        kept.open(sid, STEP, complete=True)
    kept.observe("s1", _say("still going"), STEP)
    kept.open("s3", STEP, complete=True)
    assert kept.snapshot("s1") is not None and kept.snapshot("s3") is not None
    assert kept.snapshot("s2") is None


def test_forgetting_a_run_drops_only_its_steps_transcripts():
    # Given: two steps of one run and one step of another, each with a transcript.
    kept = StepTranscripts()
    kept.open("s1", (WID, "a"), complete=True)
    kept.open("s2", (WID, "b"), complete=True)
    kept.open("s3", ("wf_other", "a"), complete=True)

    # When: the first run is forgotten.
    kept.forget_run(WID)

    # Then: its two transcripts are gone and the other run's is kept.
    assert kept.snapshot("s1") is None and kept.snapshot("s2") is None
    assert kept.snapshot("s3") is not None


def test_one_field_keeps_at_most_twice_its_shown_cap():
    kept = StepTranscripts()
    kept.open(SID, STEP, complete=True)
    for _ in range(5):
        kept.observe(SID, _say("x" * step_transcripts.MAX_TEXT_CHARS), STEP)
    [raw] = kept.snapshot(SID)["entries"]
    assert len(raw["_text"]) == 2 * step_transcripts.MAX_TEXT_CHARS
    kept.observe(SID, _say("more"), STEP)
    [again] = kept.snapshot(SID)["entries"]
    assert again["_text"] is raw["_text"], "a full field builds no new string per chunk"
    [shown] = render(kept.snapshot(SID), WID, "n", SID)["entries"]
    assert len(shown["text"]) == step_transcripts.MAX_TEXT_CHARS + 1, "capped, with an ellipsis"


def test_a_tool_calls_one_line_fields_keep_at_most_twice_their_shown_cap():
    # Given: a tool call whose title, kind, status, server and timestamp are each 2,000,000 characters
    long = "x" * 2_000_000
    call = _call("c1", long, {"command": "ls"}, kind=long, serverName=long, timestamp=long)
    call["status"] = long
    kept = StepTranscripts()
    kept.open(SID, STEP, complete=True)

    # When: the step's transcript takes the frame
    kept.observe(SID, call, STEP)

    # Then: every field it keeps from the frame is cut to twice the shown line cap
    cap = 2 * step_transcripts._MAX_LINE
    held = kept.snapshot(SID)
    [raw] = held["entries"]
    assert [len(raw[k]) for k in ("name", "title", "toolKind", "status", "ts")] == [cap] * 5
    assert len(held["startedAt"]) == cap and len(held["updatedAt"]) == cap


def test_cutting_a_line_where_it_is_kept_changes_nothing_the_step_pane_shows():
    # Given: a tool call whose title runs long, with a secret across the shown cap
    title = "x" * 195 + "SECRET" + "y" * 5_000
    [shown] = _fold([_call("c1", title, {"command": "ls"})])["entries"]

    # When: the same entry is shown as if its title had been kept whole
    whole = {
        "entries": [
            {
                "kind": "tool",
                "id": "e0",
                "ts": None,
                "toolCallId": "c1",
                "name": title,
                "title": title,
                "toolKind": "execute",
                "status": "pending",
                "_input": "ls",
                "_output": None,
            }
        ],
    }
    [expected] = render(whole, WID, "investigate", SID)["entries"]

    # Then: the two read the same
    assert shown == expected


def test_a_tool_call_whose_id_is_over_the_id_cap_is_not_kept():
    from kiro_crew.kas_workflows.asks import MAX_ID_CHARS

    # Given: a call whose id is at the id cap and one whose id is one character over it
    at_cap, over = "c" * MAX_ID_CHARS, "d" * (MAX_ID_CHARS + 1)

    # When: both reach the step's transcript
    out = _fold([_call(at_cap, "Run", {"command": "ls"}), _call(over, "Run", {"command": "pwd"})])

    # Then: only the call at the cap is kept, with its id whole
    assert [e["toolCallId"] for e in out["entries"]] == [at_cap]


def test_a_message_id_over_the_id_cap_joins_no_chunks():
    from kiro_crew.kas_workflows.asks import MAX_ID_CHARS

    # Given: two chunks of one message whose id is one character over the id cap
    over = "m" * (MAX_ID_CHARS + 1)

    # When: both reach the step's transcript
    out = _fold([_user("first", message_id=over), _user("second", message_id=over)])

    # Then: an id that is not kept matches nothing, so each chunk is its own entry
    assert [e["text"] for e in out["entries"]] == ["first", "second"]


@pytest.mark.parametrize("cuts", [(), (1,), (4, 9), (1, 2, 3, 5, 8, 13)])
def test_where_kiro_agent_cuts_its_chunks_does_not_change_the_text(cuts):
    text = "the key=SECRET2, done and more text after it"
    pieces, start = [], 0
    for cut in (*cuts, len(text)):
        pieces.append(text[start:cut])
        start = cut
    out = _fold([_say(piece) for piece in pieces if piece])
    assert [e["text"] for e in out["entries"]] == [text.replace("SECRET", "[redacted]")]


def test_a_secret_split_across_streamed_chunks_is_redacted_as_one(monkeypatch):
    import re as _re

    # A bearer-like pattern: once the first half is replaced, the tag ends the
    # match, so a second pass over the merged text cannot reach the second half.
    monkeypatch.setattr(
        "kiro_crew.platform.redact_via_context",
        lambda text: _re.sub(r"key=[A-Za-z0-9]+", "key=[redacted]", text),
    )
    [say] = _fold([_say("the key=SEC"), _say("RET2, done")])["entries"]
    assert say["text"] == "the key=[redacted], done"


@pytest.mark.parametrize("field", ["title", "kind", "status", "toolCallId"])
def test_every_shown_line_is_neutralized_redacted_then_capped(field):
    value = "x" * (200 - 3) + "SECRET" + "\u202e\n"
    call = _call("c1", "Run command", {"command": "ls"})
    call[field] = value
    [tool] = _fold([call])["entries"]
    shown = {
        "title": tool["title"],
        "kind": tool["toolKind"],
        "status": tool["status"],
        "toolCallId": tool["toolCallId"],
    }[field]
    assert "SEC" not in shown and "\u202e" not in shown and "\n" not in shown


def test_a_steps_text_keeps_its_lines_but_loses_bidi_overrides():
    [user] = _fold([_user("line one\nline\u202e two")])["entries"]
    assert user["text"] == "line one\nline  two"


# ── Through the router ──


class _Step:
    """A router whose run ``WID`` is driven by one fake Kiro Agent process."""

    def __init__(self) -> None:
        self.runtime = FakeRuntime()
        self.runtime._work_dir = "/work/project"
        self.moved: list[tuple[str, str]] = []
        self.router = make_router()
        self.router._hooks = DashboardHooks(
            transcript_changed=lambda w, n: self.moved.append((w, n))
        )
        self.sink = self.router.sink_for(self.runtime)
        self.sink.on_notification(wire.NOTIFY_RUN_START, {"workflowId": WID, "workflowName": "x"})

    def start(self, session: str = SID, **extra) -> None:
        self.sink.on_notification(
            wire.NOTIFY_NODE_START,
            {"workflowId": WID, "nodeId": "investigate", "sessionId": session, **extra},
        )

    def frame(self, update: dict, session: str = SID) -> None:
        self.sink.on_watched_notification(
            "session/update", {"sessionId": session, "update": update}
        )

    def loads(self) -> list[dict]:
        return [p for m, p in self.runtime.calls if m == wire.METHOD_SESSION_LOAD]


def _known_from_a_restart(step: _Step, session: str = SID, *, status: str = "running") -> None:
    """The mirror knows the step's session, as a reattach after a restart leaves it."""
    step.router.mirror.apply_load(
        {
            "workflowId": WID,
            "state": {
                "status": status,
                "root": {
                    "id": "root",
                    "type": "sequence",
                    "status": status,
                    "children": [{"id": "investigate", "type": "step", "status": status}],
                },
            },
            "stepSessions": [
                {"nodeId": "investigate", "nodePath": "investigate", "sessionId": session}
            ],
        }
    )
    step.router._route_step(session, weakref.ref(step.runtime))


def _replays(step: _Step, frames: list[dict], *, workspace: str = "/work/run-project"):
    step.runtime.answers[wire.METHOD_INSPECT] = {"state": {"workspacePath": workspace}}

    def load(params):
        for update in frames:
            step.frame(update, params["sessionId"])
        return {}

    step.runtime.answers[wire.METHOD_SESSION_LOAD] = load


def _other_process(step: _Step, frames: list[dict]) -> FakeRuntime:
    """A second live Kiro Agent process of the gateway, which replays *frames* on a load."""
    other = FakeRuntime()
    sink = step.router.sink_for(other)
    other.answers[wire.METHOD_INSPECT] = {"state": {"workspacePath": "/work/run-project"}}

    def load(params):
        for update in frames:
            sink.on_watched_notification(
                "session/update", {"sessionId": params["sessionId"], "update": update}
            )
        return {}

    other.answers[wire.METHOD_SESSION_LOAD] = load
    return other


@pytest.mark.asyncio
async def test_a_step_seen_from_its_start_is_served_from_its_frames_with_no_load():
    step = _Step()
    step.start()
    step.frame(_user("go"))
    step.frame(_say("done"))

    out = await step.router.step_transcript(WID, "investigate")
    assert [e["kind"] for e in out["entries"]] == ["user", "assistant"]
    assert out["truncated"] is False
    assert step.loads() == []
    assert step.moved == [STEP, STEP], "each change tells the dashboard which step moved"


@pytest.mark.asyncio
async def test_a_reply_continuing_a_step_keeps_what_came_before():
    step = _Step()
    step.start()
    step.frame(_user("go"))
    step.start()  # Kiro Agent sends node_start again when a reply continues the session.
    step.frame(_user("my reply", message_id="m2"))

    out = await step.router.step_transcript(WID, "investigate")
    assert [e["text"] for e in out["entries"]] == ["go", "my reply"] and step.loads() == []


def _parked_on_a_question(step: _Step) -> None:
    """The step asked its question and waits for the person's reply."""
    step.start()
    step.frame(_user("Ask which colour."))
    step.frame(_say("Which colour?"))
    step.sink.on_notification(
        wire.NOTIFY_NODE_PAUSED,
        {
            "workflowId": WID,
            "nodeId": "investigate",
            "reason": "Step requested user input via send_message.",
            "attention": [{"kind": "question", "nodeId": "investigate", "sessionId": SID}],
        },
    )


def _load_replays_the_question(step: _Step) -> None:
    """A ``session/load`` of the step replays its history up to the question, as Kiro Agent's does."""
    step.runtime.answers[wire.METHOD_INSPECT] = {"state": {"workspacePath": "/work/run-project"}}

    def load(params):
        step.frame(_user("Ask which colour."), params["sessionId"])
        step.frame(_say("Which colour?"), params["sessionId"])
        return {}

    step.runtime.answers[wire.METHOD_SESSION_LOAD] = load


@pytest.mark.asyncio
async def test_the_persons_reply_shows_in_the_step_chat_before_the_steps_answer():
    # Given: a step parked on its question, and a Kiro Agent that sends no
    # user_message_chunk for the reply prompt and streams the step's answer
    # before the prompt's response arrives
    step = _Step()
    _parked_on_a_question(step)

    def prompt(params):
        step.frame(_say("Writing blue."))
        return {"stopReason": "end_turn"}

    step.runtime.answers[wire.METHOD_SESSION_PROMPT] = prompt
    step.moved.clear()

    # When: the person replies from the step composer
    await step.router.reply_to_step(WID, "investigate", None, "blue")

    # Then: the step chat reads the reply where it was sent, and the dashboard was told
    out = await step.router.step_transcript(WID, "investigate")
    assert [(e["kind"], e["text"]) for e in out["entries"]] == [
        ("user", "Ask which colour."),
        ("assistant", "Which colour?"),
        ("user", "blue"),
        ("assistant", "Writing blue."),
    ]
    assert out["entries"][2]["ts"] is not None
    assert STEP in step.moved and step.loads() == []


@pytest.mark.asyncio
async def test_a_reply_kiro_agent_refuses_is_not_kept_in_the_step_chat():
    # Given: a step parked on its question, on a process that refuses every
    # prompt and whose load of the step session replays its history
    step = _Step()
    _parked_on_a_question(step)
    _load_replays_the_question(step)
    step.runtime.answers[wire.METHOD_SESSION_PROMPT] = RuntimeError("refused")

    # When: the person's reply is sent and refused
    with pytest.raises(KasWorkflowError):
        await step.router.reply_to_step(WID, "investigate", None, "blue")

    # Then: the step chat holds only what the step really has
    out = await step.router.step_transcript(WID, "investigate")
    assert [e["text"] for e in out["entries"]] == ["Ask which colour.", "Which colour?"]


@pytest.mark.asyncio
async def test_a_reply_that_first_loads_the_step_session_shows_its_history_once():
    # Given: a step parked on its question on a process that does not hold its
    # session: the first prompt is refused, and the load replays the history
    step = _Step()
    _parked_on_a_question(step)
    _load_replays_the_question(step)
    prompts: list[dict] = []

    def prompt(params):
        prompts.append(params)
        if len(prompts) == 1:
            raise RuntimeError("Session not found")
        step.frame(_say("Writing blue."))
        return {"stopReason": "end_turn"}

    step.runtime.answers[wire.METHOD_SESSION_PROMPT] = prompt

    # When: the person replies, which loads the step session and sends again
    await step.router.reply_to_step(WID, "investigate", None, "blue")

    # Then: the step chat holds the history once, then the reply and the answer
    out = await step.router.step_transcript(WID, "investigate")
    assert [(e["kind"], e["text"]) for e in out["entries"]] == [
        ("user", "Ask which colour."),
        ("assistant", "Which colour?"),
        ("user", "blue"),
        ("assistant", "Writing blue."),
    ]
    assert len(prompts) == 2 and len(step.loads()) == 1 and out["truncated"] is False


@pytest.mark.asyncio
async def test_a_step_chat_read_during_a_replys_load_shares_that_load():
    # Given: a step parked on its question on a process that does not hold its
    # session, whose load replays the history in two parts with a pause between
    step = _Step()
    _parked_on_a_question(step)
    step.runtime.answers[wire.METHOD_INSPECT] = {"state": {"workspacePath": "/work/run-project"}}
    prompts: list[dict] = []

    def prompt(params):
        prompts.append(params)
        if len(prompts) == 1:
            raise RuntimeError("Session not found")
        return {"stopReason": "end_turn"}

    step.runtime.answers[wire.METHOD_SESSION_PROMPT] = prompt
    halfway = asyncio.Event()
    finish = asyncio.Event()
    answer = step.runtime.extension_request

    async def request(method, params, *, timeout=30.0):
        if method != wire.METHOD_SESSION_LOAD:
            return await answer(method, params, timeout=timeout)
        step.runtime.calls.append((method, params))
        step.frame(_user("Ask which colour."))
        halfway.set()
        await await_until(finish, what="the test to finish the load")
        step.frame(_say("Which colour?"))
        return {}

    step.runtime.extension_request = request
    kept = step.router._step_transcripts
    complete = kept.complete
    reading = asyncio.Event()

    def complete_read(session_id):
        reading.set()
        return complete(session_id)

    kept.complete = complete_read

    # When: the person replies, and the step chat is read while the reply's load runs
    reply = asyncio.ensure_future(step.router.reply_to_step(WID, "investigate", None, "blue"))
    await await_until(halfway, what="the reply's load to replay its first part")
    read = asyncio.ensure_future(step.router.step_transcript(WID, "investigate"))
    await await_until(reading, what="the step chat read to start")
    finish.set()
    await await_until(reply, what="the reply")
    await await_until(read, what="the step chat read")

    # Then: the step was loaded once, and the step chat holds its history once
    out = await step.router.step_transcript(WID, "investigate")
    assert [e["text"] for e in out["entries"]] == ["Ask which colour.", "Which colour?", "blue"]
    assert len(step.loads()) == 1 and len(prompts) == 2


@pytest.mark.asyncio
async def test_a_step_whose_start_was_not_seen_is_replayed_once_on_its_runs_process():
    step = _Step()
    _known_from_a_restart(step)
    step.frame(_say("resumed work"))  # live frames of the resumed step: a partial transcript
    _replays(step, [_user("go"), _say("earlier work"), _say(" and then more")])

    out = await step.router.step_transcript(WID, "investigate")
    assert [e.get("text") for e in out["entries"]] == ["go", "earlier work and then more"]
    assert out["truncated"] is False
    [load] = step.loads()
    assert load == {
        "sessionId": SID,
        "cwd": "/work/run-project",
        "mcpServers": [],
        "_meta": {"kiro": {"requireExisting": True}},
    }, "strict, in the run's own project as inspect reports it"

    await step.router.step_transcript(WID, "investigate")
    assert len(step.loads()) == 1, "loaded once"


@pytest.mark.asyncio
async def test_two_readers_share_one_replay():
    step = _Step()
    _known_from_a_restart(step)
    _replays(step, [_user("go")])

    first, second = await asyncio.gather(
        step.router.step_transcript(WID, "investigate"),
        step.router.step_transcript(WID, "investigate"),
    )
    assert first["entries"] == second["entries"] and len(step.loads()) == 1


@pytest.mark.asyncio
async def test_with_no_process_driving_the_run_what_is_held_is_served_truncated():
    step = _Step()
    _known_from_a_restart(step)
    step.runtime.alive = False

    out = await step.router.step_transcript(WID, "investigate")
    assert out["entries"] == [] and out["truncated"] is True
    assert step.loads() == []


@pytest.mark.asyncio
async def test_a_finished_runs_step_is_replayed_on_another_process_when_none_drives_it():
    # Given: a completed run known after a restart, whose chat's process is gone.
    step = _Step()
    _known_from_a_restart(step, status="completed")
    step.runtime.alive = False
    other = _other_process(step, [_user("go"), _say("done")])

    # When: its step chat is read.
    out = await step.router.step_transcript(WID, "investigate")

    # Then: the other process replays the step and the whole chat is served.
    assert [e["text"] for e in out["entries"]] == ["go", "done"] and out["truncated"] is False
    assert [p["sessionId"] for m, p in other.calls if m == wire.METHOD_SESSION_LOAD] == [SID]
    assert step.loads() == []


@pytest.mark.asyncio
async def test_an_unfinished_run_with_no_process_is_not_replayed_on_another():
    # Given: a running run known after a restart, its process gone, another process up.
    step = _Step()
    _known_from_a_restart(step)
    step.runtime.alive = False
    other = _other_process(step, [_user("go")])

    # When: its step chat is read.
    out = await step.router.step_transcript(WID, "investigate")

    # Then: no process loads the step, and what is held is served truncated.
    assert out["entries"] == [] and out["truncated"] is True
    assert [m for m, _ in other.calls if m == wire.METHOD_SESSION_LOAD] == []


@pytest.mark.asyncio
async def test_with_the_switch_off_a_step_is_not_replayed(monkeypatch):
    monkeypatch.setattr("kiro_crew.kas_workflows.chat.chat_workflows_enabled", lambda: False)
    step = _Step()
    _known_from_a_restart(step)
    step.frame(_say("resumed work"))
    _replays(step, [_user("go")])

    out = await step.router.step_transcript(WID, "investigate")
    assert [e["text"] for e in out["entries"]] == ["resumed work"] and out["truncated"] is True
    assert step.loads() == [], "a load would replay the step's open requests for a decision"


@pytest.mark.asyncio
async def test_a_refused_replay_is_tried_again_on_the_next_read():
    step = _Step()
    _known_from_a_restart(step)
    step.runtime.answers[wire.METHOD_SESSION_LOAD] = RuntimeError("busy")

    out = await step.router.step_transcript(WID, "investigate")
    assert out["truncated"] is True and len(step.loads()) == 1
    _replays(step, [_user("go")])
    out = await step.router.step_transcript(WID, "investigate")
    assert [e["text"] for e in out["entries"]] == ["go"] and out["truncated"] is False
    assert len(step.loads()) == 2


@pytest.mark.asyncio
async def test_without_a_reported_project_the_replay_runs_in_the_process_directory():
    step = _Step()
    _known_from_a_restart(step)
    _replays(step, [_user("go")])
    step.runtime.answers[wire.METHOD_INSPECT] = RuntimeError("no inspect")

    await step.router.step_transcript(WID, "investigate")
    assert step.loads()[0]["cwd"] == "/work/project"


@pytest.mark.asyncio
async def test_an_earlier_loop_iteration_is_replayed_by_its_path(monkeypatch):
    monkeypatch.setattr(step_transcripts, "MAX_SESSIONS", 1)
    step = _Step()
    first, later = SID, "sess_00000000-0000-4000-8000-000000000001"
    step.start(first, nodePath=[WID, "loop", "iter-0", "investigate"])
    # The later iteration's transcript takes the one place: the first one's is dropped.
    step.start(later, nodePath=[WID, "loop", "iter-1", "investigate"])
    _replays(step, [_user("first pass")])

    out = await step.router.step_transcript(WID, "investigate", "loop/iter-0/investigate")
    assert out["sessionId"] == first
    assert [e["text"] for e in out["entries"]] == [
        "first pass"
    ], "the replay of a session the mirror does not name as the node's is kept"


@pytest.mark.asyncio
async def test_a_held_permission_request_marks_its_call_waiting():
    step = _Step()
    step.start()
    step.frame(_call("c1", "Run command", {"command": "ls"}))
    step.sink.on_step_request(
        3,
        SID,
        "session/request_permission",
        {
            "sessionId": SID,
            "toolCall": {"toolCallId": "c1", "title": "Run command", "rawInput": {"command": "ls"}},
            "options": [{"optionId": "no", "kind": "reject_once", "name": "Reject"}],
        },
    )
    out = await step.router.step_transcript(WID, "investigate")
    assert out["entries"][0]["status"] == "waiting_approval"
    await asyncio.gather(*list(step.router._tasks), return_exceptions=True)


@pytest.mark.parametrize(
    "answer",
    [
        RuntimeError("Workflow not found"),
        {"workflowId": WID, "state": {"status": "completed", "parentSessionId": "s-ide"}},
    ],
    ids=["kas-does-not-know-it", "another-clients-run"],
)
@pytest.mark.asyncio
async def test_a_run_no_chat_of_this_gateway_parents_is_refused(answer):
    # Given: a router with a live process, no run mirrored, and KAS's word on the run.
    runtime = FakeRuntime()
    runtime.answers[wire.METHOD_INSPECT] = answer
    router = make_router()
    router.sink_for(runtime)

    # When / Then: its step transcript is refused after one inspect, and nothing is loaded.
    with pytest.raises(KasWorkflowError, match="not known"):
        await router.step_transcript(WID, "investigate")
    assert [method for method, _ in runtime.calls] == [wire.METHOD_INSPECT]
    assert WID not in router.mirror


@pytest.mark.asyncio
async def test_a_chats_run_the_mirror_lost_is_read_with_one_inspect():
    # Given: a run KAS holds under this gateway's chat, not mirrored (a gateway restart).
    runtime = FakeRuntime()
    runtime.answers[wire.METHOD_INSPECT] = {
        "workflowId": WID,
        "state": {"status": "completed", "workflowName": "x", "parentSessionId": "acp-parent"},
    }
    router = make_router()
    router.sink_for(runtime)
    name_chat_session(router)

    # When / Then: the step is looked up with that one inspect and found not started.
    with pytest.raises(StepNotStarted):
        await router.step_transcript(WID, "investigate")
    assert [method for method, _ in runtime.calls] == [wire.METHOD_INSPECT]
    assert router.slot_of(WID) == "chat-1"


@pytest.mark.asyncio
async def test_an_unstarted_step_is_refused_after_a_read_only_lookup():
    # Given: a run this router knows, whose step has not started.
    runtime = FakeRuntime()
    router = make_router()
    router.sink_for(runtime).on_notification(
        wire.NOTIFY_RUN_START, {"workflowId": WID, "workflowName": "x"}
    )

    # When / Then: the step transcript is refused as not started.
    with pytest.raises(StepNotStarted):
        await router.step_transcript(WID, "investigate")

    # Then: the step's session was looked up with inspect alone; nothing was loaded.
    methods = [method for method, _ in runtime.calls]
    assert wire.METHOD_INSPECT in methods
    assert wire.METHOD_LOAD not in methods and wire.METHOD_SESSION_LOAD not in methods


@pytest.mark.asyncio
async def test_a_deleted_run_drops_its_steps_transcripts():
    # Given: a run whose step's transcript is kept.
    step = _Step()
    step.start()
    step.frame(_user("go"))

    # When: the run is deleted.
    await step.router.control(WID, "delete")

    # Then: the router holds no transcript for the step.
    assert step.router._step_transcripts.snapshot(SID) is None


@pytest.mark.asyncio
async def test_a_run_deleted_elsewhere_drops_its_steps_transcripts(monkeypatch, tmp_path):
    # Given: a project's run whose step's transcript is kept, driven by no process here.
    monkeypatch.setattr(
        "kiro_crew.kas_workflows.project_root.recent_project_dirs", lambda: [str(tmp_path)]
    )
    runtime = FakeRuntime()
    router = make_router()
    router.sink_for(runtime)
    lists = [{"runs": [{"workflowId": WID, "status": "completed"}]}, {"runs": []}]
    runtime.answers[wire.METHOD_LIST] = lambda _p: lists.pop(0)
    await router.runs(str(tmp_path))
    router._step_transcripts.open(SID, STEP, complete=True)

    # When: a later list of the project omits the run.
    await router.runs(str(tmp_path))

    # Then: the router holds no transcript for the step.
    assert router._step_transcripts.snapshot(SID) is None
