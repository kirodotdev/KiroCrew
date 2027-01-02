"""``/compact`` on the Strands harness: served by Crew's gate module, not by the CLI.

The Strands CLI's project-mode ACP parses no slash command: left to the CLI,
``/compact`` reaches the model as text. The gate module is the project the CLI
runs; its stream wrapper serves the command for the agent the CLI serves, and that
is what puts Strands in ``ACP_BACKENDS_COMPACT``. Four things are pinned here:

* the gate module's own behaviour, against stand-in ``strands`` modules (the SDK is
  not a Kiro Crew dependency): what is a command and what is text, what a compaction
  changes, and that a failed or cancelled one changes nothing;
* the two memberships and every answer the rest of Crew reads off them;
* what an automatic ``/compact`` that does not help is answered with. One that
  fails, and one that works but frees too little at a critical reading: on Strands
  the session is kept and the cooldown retried, where every other member Crew
  compacts is restarted or reset;
* the drive the membership rests on, ``test/fixtures/acp_frames/strands/compact-live.jsonl``
  and its reload in a second process, taken on the real CLI with a scripted model by
  ``scripts/capture_strands_frames.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import dataclasses
import json
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import test_strands_gate_module as gate_tests

from kiro_crew.acp.prompt_blocks import command_drops_pictures
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp_backends import (
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_STRANDS,
    ACP_BACKENDS_COMPACT,
    ACP_BACKENDS_CONTEXT_RECYCLE,
    ACP_BACKENDS_HARNESS_MANAGED_COMPACTION,
    ACP_BACKENDS_INLINE_COMPACTION,
    ACP_BACKENDS_KNOWN,
    ACP_BACKENDS_LOCAL_HARNESS_COMMANDS,
)
from kiro_crew.agent_sdk import backend_cards as cards_mod
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION
from kiro_crew.agent_sdk.capabilities import UNKNOWN_BACKEND_CAPABILITIES, capabilities_for
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import agent_ipc
from kiro_crew.messaging import commands as messaging_commands
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.session import SessionManager
from kiro_crew.testing.wait import async_wait_until

gated = gate_tests.gated
FIXTURES = Path(__file__).parent / "fixtures" / "acp_frames" / "strands"

# ── the gate module ──────────────────────────────────────────────────────────


class _Metrics:
    """Stands in for the SDK's ``EventLoopMetrics``, with the one rule of it the
    gate relies on: both sizes are read off the usage of the last model call of the
    last invocation. The prompt size counts the cached prompt tokens too."""

    def __init__(self) -> None:
        self.agent_invocations: list[Any] = []

    def _prompt_tokens(self) -> int | None:
        usage = self.agent_invocations[-1].cycles[-1].usage
        if usage.get("inputTokens") is None:
            return None
        return usage["inputTokens"] + usage.get("cacheReadInputTokens", 0)

    @property
    def latest_context_size(self) -> int | None:
        return self._prompt_tokens()

    @property
    def projected_context_size(self) -> int | None:
        usage = self.agent_invocations[-1].cycles[-1].usage
        prompt = self._prompt_tokens()
        return None if prompt is None else prompt + usage["outputTokens"]


class _Model:
    """Counts a token per message, so the size after a compaction can be read."""

    async def count_tokens(self, messages: list, **_kwargs: Any) -> int:
        return 100 * len(messages)


class _Sessions:
    """Stands in for ``SnapshotSessionManager``: records what was saved."""

    def __init__(self) -> None:
        self.saved: list[list] = []
        self.fail = False

    async def save_snapshot(self, agent: Any, *, is_latest: bool) -> None:
        assert is_latest is True
        if self.fail:
            raise OSError("disk full")
        self.saved.append(list(agent.messages))


def _summarizer(monkeypatch: pytest.MonkeyPatch, *, outcome: str = "ok") -> dict[str, Any]:
    """Install the SDK names ``_compact`` imports; return what the summarizer saw.

    The stand-in keeps the two rules of the real ``reduce_context`` the gate relies
    on: it replaces ``messages`` in place on what it is handed, and with no error to
    recover from it returns without raising when the summary fails.
    """
    seen: dict[str, Any] = {"calls": 0, "release": threading.Event(), "done": threading.Event()}

    class SummarizingConversationManager:
        def __init__(self, **options: Any) -> None:
            seen["options"] = options

        def reduce_context(self, agent: Any) -> None:
            seen["calls"] += 1
            seen["handed_the_agent_itself"] = isinstance(agent, gate_tests_agent())
            if outcome == "slow":
                # Parked until the test has cancelled the turn; the answer is kept so
                # an expiry reads as an expiry.
                seen["released"] = seen["release"].wait(5)
            if outcome != "fail":
                keep = seen["options"]["preserve_recent_messages"]
                agent.messages[:] = [{"role": "user", "content": [{"text": "SUMMARY"}]}] + (
                    agent.messages[-keep:]
                )
            seen["done"].set()

    @dataclasses.dataclass
    class AgentResult:
        stop_reason: str
        message: dict
        metrics: Any
        state: dict

        @property
        def context_size(self) -> int | None:
            return 999_999

        @property
        def projected_context_size(self) -> int | None:
            return 999_999

    for name, attrs in (
        (
            "strands.agent.conversation_manager.summarizing_conversation_manager",
            {
                "SummarizingConversationManager": SummarizingConversationManager,
                "DEFAULT_SUMMARIZATION_PROMPT": "SUMMARIZE.",
            },
        ),
        ("strands.agent.conversation_manager", {}),
        ("strands.agent.agent_result", {"AgentResult": AgentResult}),
        ("strands.agent", {}),
    ):
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        monkeypatch.setitem(sys.modules, name, module)
    return seen


_AGENT_CLASS: list[type] = []


def gate_tests_agent() -> type:
    return _AGENT_CLASS[0]


def _ask(agent: Any, text: str) -> None:
    agent.messages.append({"role": "user", "content": [{"text": text}]})


def _model_call(
    agent: Any,
    used: int | None,
    out: int = 0,
    *,
    answer: str = "answer",
    while_it_runs: Any = None,
    discarded: bool = False,
    **more_usage: int,
) -> None:
    """One model call, as the SDK's event loop runs the gate's two hooks around it.

    ``used=None``: the call fails, so the second hook gets no response and nothing
    is appended. Else the answer carries the usage the call reported, the hook runs,
    and only then is the answer appended, unless the SDK *discarded* it.
    """
    hooks = type(agent).gate.KeepReportedSizes()
    # The SDK's own record of the call: zeros when the call starts, and the usage
    # only after the second hook has run and the answer is appended.
    cycle = types.SimpleNamespace(usage={"inputTokens": 0, "outputTokens": 0, "totalTokens": 0})
    agent.event_loop_metrics.agent_invocations.append(types.SimpleNamespace(cycles=[cycle]))
    hooks.sent(types.SimpleNamespace(agent=agent))
    if while_it_runs is not None:
        while_it_runs()
    if used is None:
        hooks.reported(types.SimpleNamespace(agent=agent, stop_response=None))
        return
    usage = {"inputTokens": used, "outputTokens": out, "totalTokens": used + out, **more_usage}
    message = {
        "role": "assistant",
        "content": [{"text": answer}],
        "metadata": {"usage": usage, "metrics": {"latencyMs": 0}},
    }
    response = types.SimpleNamespace(message=message, stop_reason="end_turn")
    hooks.reported(types.SimpleNamespace(agent=agent, stop_response=response))
    if not discarded:
        agent.messages.append(message)
    cycle.usage = usage


def _served(gated: type, turns: int = 3) -> Any:
    """The agent the CLI serves, *turns* exchanges into a conversation. The model
    call of exchange *n* reported ``100 + 300 * n`` prompt tokens: 1000 for the third."""
    _AGENT_CLASS[:] = [gated]
    agent = gated()
    agent.messages = []
    agent.event_loop_metrics = _Metrics()
    for n in range(1, turns + 1):
        _ask(agent, f"question {n}")
        _model_call(agent, 100 + 300 * n, answer=f"answer {n}")
    agent.model = _Model()
    agent.tool_registry = types.SimpleNamespace(get_all_tool_specs=lambda: [])
    agent.system_prompt = "system"
    agent.system_prompt_content = None
    agent._session_manager = _Sessions()
    agent._kirocrew_served = True
    return agent


def _turn(agent: Any, prompt: Any) -> list[dict]:
    async def drive() -> list[dict]:
        return [event async for event in agent.stream_async(prompt)]

    return asyncio.run(drive())


@pytest.mark.parametrize(
    ("prompt", "context"),
    [
        ("/compact", ""),
        ("  /compact\n", ""),
        ([{"text": "/compact"}], ""),
        ("/compact keep the plan", "keep the plan"),
        (
            [{"text": "/compact Preserve this session context in the summary:\nthe plan"}],
            "Preserve this session context in the summary:\nthe plan",
        ),
    ],
)
def test_the_command_is_read_off_a_text_prompt(gated, prompt, context) -> None:
    assert gated.gate._compact_request(_served(gated), prompt) == context


@pytest.mark.parametrize(
    "prompt",
    [
        "/compacted",
        "/compactor now",
        "say /compact please",
        "/help",
        "",
        None,
        [],
        [{"text": "/compact"}, {"image": {"format": "png"}}],
        # Text and something else in one block is not a prompt made of text alone.
        [{"text": "/compact", "cachePoint": {"type": "default"}}],
        # Nor is a text block beside a block that is not a mapping.
        [{"text": "/compact"}, "now"],
        ["/compact"],
        [{"interruptResponse": {"interruptId": "x", "response": True}}],
        [{"text": 7}],
    ],
)
def test_anything_else_is_not_the_command(gated, prompt) -> None:
    assert gated.gate._compact_request(_served(gated), prompt) is None


def test_a_prompt_that_is_not_the_command_reaches_the_model_unchanged(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch)
    agent = _served(gated)
    before = list(agent.messages)
    for prompt in ("/compacted", "say /compact please", [{"text": "hello"}]):
        _turn(agent, prompt)
    assert agent.prompts == ["/compacted", "say /compact please", [{"text": "hello"}]]
    assert seen["calls"] == 0 and agent.messages == before and agent._session_manager.saved == []


def test_only_the_agent_the_cli_serves_takes_the_command(gated, monkeypatch) -> None:
    """A helper agent the model hands ``/compact`` reads it as text, as before."""
    seen = _summarizer(monkeypatch)
    helper = _served(gated)
    helper._kirocrew_served = False
    _turn(helper, "/compact")
    assert helper.prompts == ["/compact"] and seen["calls"] == 0


def test_the_agent_create_agent_returns_is_the_served_one(gated, monkeypatch) -> None:
    monkeypatch.setattr(gated.gate, "_write_marker", lambda: None)
    agent = gated()
    assert getattr(agent, "_kirocrew_served", False) is False
    assert gated.gate._gated_and_marked(agent)._kirocrew_served is True


def test_compact_replaces_the_older_history_saves_and_ends_the_turn(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    kept = agent.messages[-2:]

    events = _turn(agent, [{"text": "/compact"}])

    # The model was never sent the prompt: only the summarizer ran.
    assert agent.prompts == [] and seen["calls"] == 1
    # It worked on a list of its own, never on the agent's.
    assert seen["handed_the_agent_itself"] is False
    assert seen["options"] == {
        "summary_ratio": 0.8,
        "preserve_recent_messages": 2,
        "summarization_system_prompt": None,
    }
    assert agent.messages == [{"role": "user", "content": [{"text": "SUMMARY"}]}, *kept]
    assert agent._session_manager.saved == [agent.messages]
    text = "Conversation compacted: 6 messages are now 3."
    assert events[0] == {"data": text}
    result = events[1]["result"]
    assert result.stop_reason == "end_turn"
    assert result.message == {"role": "assistant", "content": [{"text": text}]}
    # The size after the compaction, by the worker's own rule: the last reported
    # size (1000) less the estimated cut (600 -> 300), not the last model call's.
    assert result.context_size == result.projected_context_size == 700


# ── the context size a compaction reports ──
#
# The gate keeps what each model call reported beside marks of the history that
# call was sent and of its answer, and a compaction starts from a kept size only
# while both are still the start of the agent's own.


def _exchange(agent: Any, n: int, used: int, out: int = 0) -> None:
    _ask(agent, f"question {n}")
    _model_call(agent, used, out, answer=f"answer {n}")


def _compacted_size(agent: Any) -> int | None:
    result = _turn(agent, "/compact")[1]["result"]
    assert result.context_size == result.projected_context_size
    return result.context_size


def _inject_note(agent: Any, index: int = -1) -> None:
    """What the SDK's injector does as a model is called: a new message object in
    the old one's place, with the note after its content."""
    note = {"injected": {"text": "<system-reminder>today</system-reminder>", "source": "env"}}
    message = agent.messages[index]
    agent.messages[index] = {**message, "content": [*message["content"], note]}


def _worker_puts_back(agent: Any, snapshot: list) -> None:
    """What the CLI's worker does after a turn that failed (``load_snapshot``):
    equal content in new objects, and a new list."""
    agent.messages = copy.deepcopy(snapshot)


def _cancelled_prompt(agent: Any, text: str) -> None:
    """A prompt cancelled during its model call: it reaches the gate's stream
    wrapper, the SDK appends it and starts a model call, and nothing ends it."""
    _turn(agent, text)
    _ask(agent, text)
    type(agent).gate.KeepReportedSizes().sent(types.SimpleNamespace(agent=agent))


def _new_worker_process(agent: Any) -> None:
    """The history is loaded from the saved snapshot, and no size was kept."""
    agent.messages = copy.deepcopy(agent.messages)
    for name in ("_kirocrew_sizes", "_kirocrew_sent"):
        vars(agent).pop(name, None)


def _tool_turn_that_fails(agent: Any, *, good_calls: int = 1, reported: int = 5000) -> None:
    """A prompt whose first *good_calls* model calls each answer with a tool call
    and report; the call after the last tool result fails; the worker puts the
    history back."""
    snapshot = copy.deepcopy(agent.messages)
    _ask(agent, "a prompt that needs a tool")
    for n in range(good_calls):
        _model_call(agent, reported + 1000 * n, 30, answer=f"calling the tool, round {n}")
        agent.messages.append({"role": "user", "content": [{"toolResult": {"content": "big"}}]})
    _model_call(agent, None)
    _worker_puts_back(agent, snapshot)


def test_a_second_compaction_starts_from_the_size_the_first_one_left(gated, monkeypatch) -> None:
    """No model call runs between two compactions. A second cut that started from
    the last call's size again would put the context meter back to the old size."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)

    # 6 messages to 3: the reported 1000 less the estimated cut of 300.
    assert _compacted_size(agent) == 700
    # Kept for the 3 messages left, in place of every size for as many or more.
    assert [held[0] for held in agent._kirocrew_sizes] == [1, 3]
    # At once: 3 messages to 3, so nothing is cut from the 700 the first one left.
    assert _compacted_size(agent) == 700

    # A model call after it is the start again, also when it reports the very
    # number the last call before the first cut did. 5 messages to 3: a cut of 200.
    _exchange(agent, 4, 1000)
    assert _compacted_size(agent) == 800


def test_the_size_counts_the_answer_the_call_wrote(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _exchange(agent, 3, 1000, out=50)

    assert _compacted_size(agent) == 750


def test_the_size_is_asked_through_the_sdks_own_two_properties(gated, monkeypatch) -> None:
    """They count the cached part of a prompt, which is not in ``inputTokens``."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _ask(agent, "question 3")
    the_sdks_own = agent.event_loop_metrics.agent_invocations
    _model_call(agent, 400, 50, answer="answer 3", cacheReadInputTokens=600)

    assert _compacted_size(agent) == 750
    # Asked on a copy: the SDK's own record of its model calls is not touched.
    assert agent.event_loop_metrics.agent_invocations is the_sdks_own


@pytest.mark.parametrize("good_calls", [1, 2, 3])
def test_a_size_reported_for_a_prompt_the_worker_put_back_is_not_used(
    gated, monkeypatch, good_calls
) -> None:
    """A prompt whose first model calls reported and whose last call failed. Their
    sizes count a prompt, tool calls and tool results that are gone."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    _tool_turn_that_fails(agent, good_calls=good_calls)

    assert len(agent.messages) == 6
    assert _compacted_size(agent) == 700


def test_a_failed_turn_a_good_turn_and_a_failed_turn_start_from_the_good_one(
    gated, monkeypatch
) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    _tool_turn_that_fails(agent)
    _turn(agent, "question 4")
    _exchange(agent, 4, 1300)
    _tool_turn_that_fails(agent, reported=9000)

    # 8 messages to 3: a cut of 500 from the 1300 the good turn's call reported.
    assert _compacted_size(agent) == 800


def test_a_history_put_back_is_told_at_the_next_prompt_whatever_it_is(gated, monkeypatch) -> None:
    """A turn fails, then the next prompt is cancelled during its model call. The
    newest size is again the one kept for the history the worker put back. As
    after any cancelled turn, no call counted the cancelled prompt, so the
    history that ends in it has no size."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    _tool_turn_that_fails(agent)
    assert agent._kirocrew_sizes[-1][3] == 5030
    _cancelled_prompt(agent, "a prompt that is cancelled")

    # The failed turn's size is dropped: the 1000 of exchange 3 is the newest.
    assert agent._kirocrew_sizes[-1][:2] == (5, 6) and agent._kirocrew_sizes[-1][3] == 1000
    assert _compacted_size(agent) is None


@pytest.mark.parametrize("before", [_new_worker_process, None])
def test_a_failed_prompt_typed_again_and_cancelled_gives_no_size(
    gated, monkeypatch, before
) -> None:
    """The history the worker put back has no size kept for exactly it: a new
    process, or it ends in a cancelled prompt. So the put-back is not told, and
    the same prompt typed again is what the failed prompt's first call was sent.
    That call's answer is not there, and its size counts it."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    if before is None:
        _cancelled_prompt(agent, "a prompt that is cancelled")
    else:
        before(agent)
    _tool_turn_that_fails(agent)
    _cancelled_prompt(agent, "a prompt that needs a tool")

    assert _compacted_size(agent) is None


def test_a_reply_the_sdk_discarded_gives_no_size(gated, monkeypatch) -> None:
    """The SDK discards a reply that stops for a tool call and holds none, after
    the hooks have run, and calls the model again. That call is cancelled."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    _ask(agent, "question 4")
    _model_call(agent, 1300, 700, discarded=True)
    type(agent).gate.KeepReportedSizes().sent(types.SimpleNamespace(agent=agent))

    assert _compacted_size(agent) is None


def test_a_history_that_ends_in_a_cancelled_prompt_has_no_size(gated, monkeypatch) -> None:
    """The messages the newest call was sent and its answer are all still there, in
    place. No model counted the prompt after them, and it stays after the cut."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    _cancelled_prompt(agent, "a prompt that is cancelled")

    assert _compacted_size(agent) is None
    assert agent.messages[-1]["content"] == [{"text": "a prompt that is cancelled"}]


def test_a_tool_result_no_model_counted_leaves_no_size(gated, monkeypatch) -> None:
    """A call answered with a tool call and reported; the tool ran; the call that
    was sent its result was cancelled. The kept size ends before the tool result,
    and the tool result stays after the cut: no size is known for that history."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    _ask(agent, "a prompt that needs a tool")
    _model_call(agent, 1300, 30, answer="calling the tool")
    agent.messages.append({"role": "user", "content": [{"toolResult": {"content": "big"}}]})
    type(agent).gate.KeepReportedSizes().sent(types.SimpleNamespace(agent=agent))

    assert _compacted_size(agent) is None
    assert agent.messages[-1]["content"] == [{"toolResult": {"content": "big"}}]


def _drop_the_oldest_exchange(agent: Any) -> None:
    del agent.messages[:2]


def _replace_an_older_prompt(agent: Any) -> None:
    agent.messages[2]["content"] = [{"text": "[offloaded]"}]


def _replace_the_newest_prompt(agent: Any) -> None:
    agent.messages[4]["content"] = [{"text": "[redacted]"}]


def _replace_the_newest_answer(agent: Any) -> None:
    agent.messages[5]["content"] = [{"text": "[refused]"}]


def _write_into_the_newest_answer(agent: Any) -> None:
    agent.messages[5]["content"].append({"text": "a note"})


def _change_a_role(agent: Any) -> None:
    agent.messages[0]["role"] = "assistant"


@pytest.mark.parametrize(
    "change",
    [
        _drop_the_oldest_exchange,
        _replace_an_older_prompt,
        _replace_the_newest_prompt,
        _replace_the_newest_answer,
        _write_into_the_newest_answer,
        _change_a_role,
    ],
)
def test_a_history_cut_or_replaced_since_the_newest_call_gives_no_size(
    gated, monkeypatch, change
) -> None:
    """A context manager cut it, or something replaced a message the newest call
    was sent or its answer. The size of an older call is not used in its place,
    though its messages may all still be there: it says nothing of the rest."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    change(agent)

    assert _compacted_size(agent) is None


def test_a_history_changed_since_a_compaction_gives_no_size(gated, monkeypatch) -> None:
    """The size a compaction left is for the whole history it left, its last
    message included."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    assert _compacted_size(agent) == 700
    agent.messages[-1]["content"] = [{"text": "[replaced]"}]

    assert _compacted_size(agent) is None


def test_what_the_sdk_writes_beside_role_and_content_changes_nothing(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    for n, message in enumerate(agent.messages):
        message["tracking_id"] = f"id-{n}"
        message.pop("metadata", None)

    assert _compacted_size(agent) == 700


def test_a_note_the_sdk_injects_as_the_model_is_called_is_not_a_change(gated, monkeypatch) -> None:
    """The SDK writes its note into the newest prompt after the hooks have run,
    as a new message object in the prompt's place, and it stays in the history."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _ask(agent, "question 3")
    _model_call(agent, 1000, answer="answer 3", while_it_runs=lambda: _inject_note(agent))

    assert _compacted_size(agent) == 700


def test_a_call_made_again_for_a_prompt_that_holds_its_note_keeps_its_size(
    gated, monkeypatch
) -> None:
    """After a retry the SDK calls the model again for the same prompt, and the
    note is in that prompt before the call starts."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _ask(agent, "question 3")
    _inject_note(agent)
    _model_call(agent, 1000, answer="answer 3")

    assert _compacted_size(agent) == 700


def test_a_note_written_into_an_older_message_while_a_call_runs_leaves_no_size(
    gated, monkeypatch
) -> None:
    """Only the newest message takes a note as its model is called."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _ask(agent, "question 3")
    _model_call(agent, 1000, answer="answer 3", while_it_runs=lambda: _inject_note(agent, 0))

    assert _compacted_size(agent) is None


def _change_an_older_note(agent: Any) -> None:
    agent.messages[0]["content"][1]["injected"][
        "text"
    ] = "<system-reminder>changed</system-reminder>"


def _remove_an_older_note(agent: Any) -> None:
    del agent.messages[0]["content"][1]


@pytest.mark.parametrize("change", [_change_an_older_note, _remove_an_older_note])
@pytest.mark.parametrize("temporary_messages", [True, False])
def test_an_older_note_changed_or_removed_gives_no_size(
    gated, monkeypatch, change, temporary_messages
) -> None:
    """A model that takes temporary messages was handed every stored note, and any
    other model the newest prompt's alone. The gate does not ask which: a stored
    note that changed is a history no model was sent."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=0)
    for n in (1, 2, 3):
        _ask(agent, f"question {n}")
        _model_call(agent, 100 + 300 * n, while_it_runs=lambda: _inject_note(agent))
    capabilities = types.SimpleNamespace(temporary_messages=temporary_messages)
    agent.model.model_info = types.SimpleNamespace(capabilities=capabilities)
    # Stored as they were written, the notes change nothing.
    assert gated.gate._held_size(agent) == 1000
    change(agent)

    assert _compacted_size(agent) is None


def test_a_call_whose_prompt_changed_while_it_ran_leaves_no_size(gated, monkeypatch) -> None:
    """A guardrail replaces the prompt while the answer streams: the call reported
    for a prompt that is not in the history now. It is still the newest call, so
    the size of the call before it is not used either."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _ask(agent, "question 3")

    def redact() -> None:
        agent.messages[-1]["content"] = [{"text": "[redacted]"}]

    _model_call(agent, 1000, answer="answer 3", while_it_runs=redact)

    assert _compacted_size(agent) is None


def test_a_call_that_reported_no_prompt_tokens_leaves_no_size(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _exchange(agent, 3, 0, out=40)

    assert _compacted_size(agent) is None
    assert len(agent.messages) == 3

    # The first call that reports is the start of the next cut: 5 messages to 3.
    _exchange(agent, 4, 600)
    assert _compacted_size(agent) == 400


def test_a_call_that_failed_is_not_a_size_of_zero(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    for _ in range(2):
        snapshot = copy.deepcopy(agent.messages)
        _ask(agent, "a prompt whose only call fails")
        _model_call(agent, None)
        _worker_puts_back(agent, snapshot)

    assert _compacted_size(agent) == 700


def test_a_failed_call_after_a_compaction_starts_from_what_the_compaction_left(
    gated, monkeypatch
) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    assert _compacted_size(agent) == 700
    _tool_turn_that_fails(agent)

    assert _compacted_size(agent) == 700


def test_with_no_size_kept_the_result_carries_none(gated, monkeypatch) -> None:
    """A new worker process loads the history and holds no size for it. The offline
    estimate (300 here) is not a reading, so the client keeps the one it has."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    del agent._kirocrew_sizes

    assert _compacted_size(agent) is None
    assert len(agent.messages) == 3
    # At once again: still none.
    assert _compacted_size(agent) is None

    # The first call that reports is the start of the next cut.
    _exchange(agent, 4, 600)
    assert _compacted_size(agent) == 400


@pytest.mark.parametrize("failing", [{1, 2}, {1}, {2}])
def test_a_compaction_with_no_estimate_reports_no_size(gated, monkeypatch, failing) -> None:
    """The estimate before the compaction, the one after it, or both."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    counted = agent.model.count_tokens
    calls: list[int] = []

    async def count(messages: list, **kwargs: Any) -> int:
        calls.append(len(messages))
        if len(calls) in failing:
            raise NotImplementedError
        return await counted(messages, **kwargs)

    agent.model.count_tokens = count
    assert _compacted_size(agent) is None
    assert calls == [6, 3]

    # None is kept for the history it left, which is the newest now: the size of
    # the call before it is not the start of the next one.
    agent.model.count_tokens = counted
    assert _compacted_size(agent) is None


def test_a_compaction_that_reports_no_size_is_the_newest_all_the_same(gated, monkeypatch) -> None:
    """The second compaction here leaves the very history the first one left, by
    content. The 700 kept for it is not the start of a third: the second one is
    the newest, and it worked out no size."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    assert _compacted_size(agent) == 700

    async def no_count(messages: list, **_kwargs: Any) -> int:
        raise NotImplementedError

    counted = agent.model.count_tokens
    agent.model.count_tokens = no_count
    assert _compacted_size(agent) is None
    agent.model.count_tokens = counted

    assert _compacted_size(agent) is None


@pytest.mark.parametrize(
    ("reported", "before", "after", "size"),
    [
        (1000, 600, 300, 700),
        # An estimate that grew is growth: the summary is longer than what it replaced.
        (1000, 300, 600, 1300),
        # A cut estimated as large as the reported size, or larger, leaves no size:
        # the messages a compaction leaves do not count zero.
        (300, 600, 300, None),
        (100, 600, 300, None),
        (None, 600, 300, None),
        (1000, None, 300, None),
        (1000, 600, None, None),
    ],
)
def test_the_size_is_the_reported_one_changed_by_the_estimated_change(
    gated, reported, before, after, size
) -> None:
    assert gated.gate._compacted_tokens(reported, before, after) == size


def test_a_cut_estimated_larger_than_the_reported_size_gives_no_size(gated, monkeypatch) -> None:
    """The reported 300 less an estimated cut of 300, with three messages left. A
    history that holds messages has no size of zero: there is no reading, and none
    is kept as the start of the next cut."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _exchange(agent, 3, 300)

    assert _compacted_size(agent) is None
    assert len(agent.messages) == 3 and agent._kirocrew_sizes[-1][3] is None
    assert _compacted_size(agent) is None


def test_a_summary_estimated_longer_than_what_it_replaced_adds_to_the_size(
    gated, monkeypatch
) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    estimates = iter([300, 600])

    async def count(messages: list, **_kwargs: Any) -> int:
        return next(estimates)

    agent.model.count_tokens = count

    assert _compacted_size(agent) == 1300


def test_a_history_that_cannot_be_read_gives_no_size_and_fails_no_call(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    loop: list[Any] = []
    loop.append(loop)
    agent.messages.append({"role": "user", "content": loop})
    _model_call(agent, 1000, answer="answer 3")

    assert agent._kirocrew_sizes == []
    assert _compacted_size(agent) is None


def test_a_history_that_cannot_be_read_when_compact_runs_gives_no_size(gated, monkeypatch) -> None:
    """Sizes are kept, and then a message nothing can read joins the history."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=3)
    loop: list[Any] = []
    loop.append(loop)
    agent.messages.append({"role": "user", "content": loop})
    assert [held[3] for held in agent._kirocrew_sizes] == [400, 700, 1000]

    assert _compacted_size(agent) is None
    # The history it left holds that message too: nothing is kept for it.
    assert agent._kirocrew_sizes == []


@pytest.mark.parametrize(
    ("first", "other"),
    [
        # A picture is bytes.
        (b"\x89PNG\x00\xff", b"\x89PNG\x00\xfe"),
        # Anything else that is not JSON is told apart as it prints.
        (complex(1, 2), complex(1, 3)),
    ],
)
def test_content_that_is_not_json_is_read_all_the_same(gated, monkeypatch, first, other) -> None:
    """The same value gives the same mark after a restore, and another value does not."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    picture = {"image": {"format": "png", "source": {"bytes": first}}}
    agent.messages.append({"role": "user", "content": [{"text": "question 3"}, picture]})
    _model_call(agent, 1000, answer="answer 3")
    _tool_turn_that_fails(agent)

    assert _compacted_size(agent) == 700

    # The compaction kept the prompt with the picture: it is the second message now.
    _exchange(agent, 4, 1200)
    agent.messages[1]["content"][1]["image"]["source"]["bytes"] = other
    assert _compacted_size(agent) is None


def test_a_size_that_cannot_be_read_fails_no_call_and_leaves_none(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)

    class Broken(_Metrics):
        @property
        def latest_context_size(self) -> int | None:
            raise RuntimeError("the SDK changed")

    agent.event_loop_metrics = Broken()
    _exchange(agent, 3, 1000)

    assert agent._kirocrew_sizes == []
    assert _compacted_size(agent) is None


def test_an_answer_with_no_usage_is_a_call_with_no_size(gated, monkeypatch) -> None:
    """A hook that ends a model call hands the loop an answer of its own."""
    _summarizer(monkeypatch)
    agent = _served(gated, turns=2)
    _ask(agent, "question 3")
    hooks = gated.gate.KeepReportedSizes()
    hooks.sent(types.SimpleNamespace(agent=agent))
    message = {"role": "assistant", "content": [{"text": "cancelled by a hook"}]}
    response = types.SimpleNamespace(message=message)
    hooks.reported(types.SimpleNamespace(agent=agent, stop_response=response))
    agent.messages.append(message)

    assert [(held[0], held[3]) for held in agent._kirocrew_sizes] == [(1, 400), (3, 700), (5, None)]
    assert _compacted_size(agent) is None


def test_the_kept_sizes_are_never_more_than_the_history_is_long(gated) -> None:
    agent = _served(gated, turns=3)
    assert [held[0] for held in agent._kirocrew_sizes] == [1, 3, 5]

    # The same prompt three times: each call was sent 7 messages.
    for _ in range(3):
        _tool_turn_that_fails(agent)
    assert [held[0] for held in agent._kirocrew_sizes] == [1, 3, 5, 7]

    # A call that was sent fewer messages replaces every size for as many or more.
    del agent.messages[2:]
    _exchange(agent, 2, 700)
    assert [(held[0], held[3]) for held in agent._kirocrew_sizes] == [(1, 400), (3, 700)]


def test_every_agent_keeps_the_sizes_its_model_calls_report(gated, monkeypatch) -> None:
    added: list[Any] = []
    monkeypatch.setattr(gate_tests._Hooks, "add_hook", lambda _self, hook: added.append(hook))
    gated()
    (keeper,) = [hook for hook in added if isinstance(hook, gated.gate.KeepReportedSizes)]

    registered: list[tuple[Any, Any]] = []
    registry = types.SimpleNamespace(
        add_callback=lambda event, call: registered.append((event, call))
    )
    keeper.register_hooks(registry)

    assert registered == [
        (gated.gate.BeforeModelCallEvent, keeper.sent),
        (gated.gate.AfterModelCallEvent, keeper.reported),
    ]
    assert gated.gate.BeforeModelCallEvent is not gated.gate.AfterModelCallEvent


def test_the_text_after_the_command_reaches_the_summarizer(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch)
    _turn(_served(gated), "/compact Preserve this session context in the summary:\nthe plan")
    assert seen["options"]["summarization_system_prompt"] == (
        "SUMMARIZE.\n\nPreserve this session context in the summary:\nthe plan"
    )


@pytest.mark.parametrize("turns", [0, 1])
def test_a_conversation_too_short_to_compact_says_so_and_calls_nothing(
    gated, monkeypatch, turns
) -> None:
    seen = _summarizer(monkeypatch)
    agent = _served(gated, turns=turns)
    before = list(agent.messages)

    events = _turn(agent, "/compact")

    assert events[0] == {"data": "Nothing to compact yet."}
    assert events[1]["result"].stop_reason == "end_turn"
    assert events[1]["result"].context_size is None
    assert seen["calls"] == 0 and agent.prompts == []
    assert agent.messages == before and agent._session_manager.saved == []


def test_a_summary_that_fails_leaves_the_history_and_saves_nothing(gated, monkeypatch) -> None:
    seen = _summarizer(monkeypatch, outcome="fail")
    agent = _served(gated)
    before = list(agent.messages)

    with pytest.raises(RuntimeError, match="could not compact this conversation"):
        _turn(agent, "/compact")

    assert seen["calls"] == 1
    assert [id(m) for m in agent.messages] == [id(m) for m in before]
    assert agent._session_manager.saved == []


def test_a_save_that_fails_puts_the_history_back(gated, monkeypatch) -> None:
    _summarizer(monkeypatch)
    agent = _served(gated)
    agent._session_manager.fail = True
    before = list(agent.messages)

    with pytest.raises(OSError, match="disk full"):
        _turn(agent, "/compact")

    assert [id(m) for m in agent.messages] == [id(m) for m in before]


def test_a_cancel_during_the_summary_leaves_the_history_even_when_it_finishes(
    gated, monkeypatch
) -> None:
    """The summarizer runs in a thread a cancel cannot stop. It finishes on its own
    list, so the history the cancelled turn left is the one before the command."""
    seen = _summarizer(monkeypatch, outcome="slow")
    agent = _served(gated)
    before = list(agent.messages)

    async def drive() -> None:
        async def turn() -> None:
            async for _event in agent.stream_async("/compact"):
                pass

        task = asyncio.create_task(turn())
        await async_wait_until(lambda: seen["calls"] > 0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        seen["release"].set()

    # ``asyncio.run`` joins the loop's worker threads before it returns, so the
    # summarizer has finished on its own list by the time the history is read.
    asyncio.run(drive())

    assert seen["released"] is True and seen["done"].is_set()
    assert [id(m) for m in agent.messages] == [id(m) for m in before]
    assert agent._session_manager.saved == []


def test_a_cancel_while_the_size_is_counted_saves_nothing(gated, monkeypatch) -> None:
    """The size after the cut is counted on the summarizer's list, before the
    history is replaced and saved. A cancel that lands in that count ends the turn
    with no receipt, so nothing is saved by then and the history is as it was."""
    _summarizer(monkeypatch)
    agent = _served(gated)
    before = list(agent.messages)
    counted: list[int] = []

    async def drive() -> None:
        parked = asyncio.Event()

        async def count(messages: list, **_kwargs: Any) -> int:
            counted.append(len(messages))
            if len(counted) == 2:
                parked.set()
                # Only the cancel ends this call.
                await asyncio.Event().wait()
            return 100 * len(messages)

        agent.model.count_tokens = count

        async def turn() -> None:
            async for _event in agent.stream_async("/compact"):
                pass

        task = asyncio.create_task(turn())
        await async_wait_until(parked.is_set)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(drive())

    assert counted == [6, 3]
    assert agent._session_manager.saved == []
    assert [id(m) for m in agent.messages] == [id(m) for m in before]


class _OtherSessions:
    """A session manager of the project's own: not the CLI's snapshot manager, so
    the gate has no call that saves a replaced history through it."""


def test_a_session_manager_the_gate_cannot_save_through_declines(gated, monkeypatch) -> None:
    """An exported agent keeps the session manager it came with. A history replaced
    in memory there is saved nowhere, and the next load brings the old one back. So
    the command is declined before anything is summarized or changed."""
    seen = _summarizer(monkeypatch)
    agent = _served(gated)
    monkeypatch.setattr(gated.gate, "SnapshotSessionManager", _Sessions)
    agent._session_manager = _OtherSessions()
    before = list(agent.messages)

    with pytest.raises(RuntimeError, match="cannot save a compacted history"):
        _turn(agent, "/compact")

    assert seen["calls"] == 0
    assert [id(m) for m in agent.messages] == [id(m) for m in before]


def test_an_agent_with_no_session_manager_is_compacted_in_memory(gated, monkeypatch) -> None:
    """Nothing is saved for such an agent, so no load can bring an old history back."""
    seen = _summarizer(monkeypatch)
    agent = _served(gated)
    monkeypatch.setattr(gated.gate, "SnapshotSessionManager", _Sessions)
    agent._session_manager = None

    events = _turn(agent, "/compact")

    assert seen["calls"] == 1 and len(agent.messages) == 3
    assert events[0] == {"data": "Conversation compacted: 6 messages are now 3."}


# ── the memberships, and what the rest of Crew reads off them ────────────────


def test_strands_serves_a_manual_compact_inside_the_prompt_turn() -> None:
    """The capture is ``test/fixtures/acp_frames/strands/compact-live.jsonl``."""
    assert ACP_BACKEND_STRANDS in ACP_BACKENDS_COMPACT
    assert ACP_BACKEND_STRANDS in ACP_BACKENDS_INLINE_COMPACTION
    assert capabilities_for(ACP_BACKEND_STRANDS).compacts_inline is True
    # Crew compacts it; it is neither left to itself nor recycled.
    assert ACP_BACKEND_STRANDS not in ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    assert ACP_BACKEND_STRANDS not in ACP_BACKENDS_CONTEXT_RECYCLE


def test_every_surface_that_asks_may_send_strands_a_compact() -> None:
    """The one answer the dashboard gate, every channel's compact command and
    context notice, the Task Runner, the CLI chat and the auto-compaction gate read."""
    provider = AcpProvider(acp_backend=ACP_BACKEND_STRANDS)
    assert provider.manual_compact_unsupported_backend is None
    assert messaging_commands.compact_unsupported_backend(provider) is None
    assert messaging_commands.recycle_backend(provider) is None
    # Bounded by Crew, so the gate's "nothing bounds its context" warning is not owed.
    assert provider.compaction_self_managed is True
    assert provider.compaction_unmanaged_backend is None
    assert provider.harness_managed_compaction_backend is None


def test_the_other_harness_commands_are_still_answered_by_the_dashboard() -> None:
    """Joining the compact set moves ``/compact`` alone: the CLI still parses no
    slash, so ``/help`` and the rest never reach it."""
    assert ACP_BACKEND_STRANDS in ACP_BACKENDS_LOCAL_HARNESS_COMMANDS


def test_the_card_counts_compact_for_strands(monkeypatch) -> None:
    # Counted with no agent socket served: strands' member dispatch line asks for
    # one, so it is off here on any host and the count is of the other lines.
    monkeypatch.setattr(agent_ipc, "agent_socket_bound", lambda: False)
    card = cards_mod.card_for(ACP_BACKEND_STRANDS)
    lines = {line.id: line.available for line in card.capabilities}
    assert lines[cards_mod.LINE_MANUAL_COMPACT] is True
    assert sum(lines.values()) == 5


def test_a_compact_prompt_forgets_sent_pictures_as_on_every_inline_member() -> None:
    inline = capabilities_for(ACP_BACKEND_STRANDS).compacts_inline
    assert command_drops_pictures("compact", compacts_inline=inline) is True


# ── a failed automatic /compact ──────────────────────────────────────────────

_AUTO_KEY = "dashboard:strands-compact-failure"


def _failing_compact_factory(backend: str) -> Any:
    """A provider for *backend*, over the threshold, whose ``/compact`` turn fails.

    ``capabilities`` is the real record for the backend: it is what the coordinator
    reads to choose between the restart and the cooldown.
    """

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.capabilities = capabilities_for(backend)
        provider.manual_compact_unsupported_backend = None
        provider.harness_managed_compaction_backend = None
        provider.compaction_unmanaged_backend = None
        provider.context_usage_pct = lambda: 92.0
        provider.context_usage_unknown = lambda: False

        async def stream(_command: str) -> Any:
            raise AcpError("the model returned no usable summary")
            yield  # pragma: no cover - an async generator that fails before its first event

        provider.stream_command = MagicMock(side_effect=stream)
        return provider

    return factory


@contextlib.asynccontextmanager
async def _manager(factory: Any) -> Any:
    cfg = KiroCrewConfig()
    cfg.session.timeout_secs = 2
    mgr = SessionManager(cfg, provider_factory=factory)
    try:
        yield mgr
    finally:
        pending = [task for task in mgr._background_tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await mgr.close_all()


def test_strands_is_the_one_backend_an_unhelpful_compact_never_costs_its_session() -> None:
    assert ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION == frozenset({ACP_BACKEND_STRANDS})
    # Only a backend Crew compacts has a failed compaction to answer, and this is
    # not the harness-managed claim, which has an arm of its own.
    assert ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION <= ACP_BACKENDS_COMPACT
    assert (
        not ACP_BACKENDS_UNHELPFUL_COMPACT_KEEPS_SESSION & ACP_BACKENDS_HARNESS_MANAGED_COMPACTION
    )
    for backend in sorted(ACP_BACKENDS_KNOWN):
        keeps = capabilities_for(backend).keeps_session_on_unhelpful_compaction
        assert keeps is (backend == ACP_BACKEND_STRANDS), backend
    # A backend this build does not know takes the restart everyone else takes.
    assert UNKNOWN_BACKEND_CAPABILITIES.keeps_session_on_unhelpful_compaction is False


@pytest.mark.asyncio
async def test_a_failed_automatic_compact_keeps_the_strands_session_and_retries() -> None:
    """The session, its process and its history stay; the failure is told once and
    tried again after the cooldown, not on every turn inside it."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    async with _manager(_failing_compact_factory(ACP_BACKEND_STRANDS)) as mgr:
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)
        sid = mgr._session_map.mapped_sid(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "failed"

        provider.stream_command.assert_called_once_with("/compact")
        provider.shutdown.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert mgr._session_map.mapped_sid(_AUTO_KEY) == sid
        assert [n["success"] for n in notices] == [False]

        # Inside the cooldown: nothing is sent and nothing more is said.
        assert await mgr.compact_if_needed(_AUTO_KEY) == "cooldown"
        assert provider.stream_command.call_count == 1 and len(notices) == 1

        # The clock moves past the cooldown: the same session is asked again.
        cooldowns = mgr._compaction_state.cooldown_until
        assert list(cooldowns) == [mgr._fold_key(_AUTO_KEY)]
        cooldowns[mgr._fold_key(_AUTO_KEY)] = time.monotonic() - 1
        assert await mgr.compact_if_needed(_AUTO_KEY) == "failed"
        assert provider.stream_command.call_count == 2
        assert mgr.get_provider(_AUTO_KEY) is provider
        provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_automatic_compact_still_restarts_every_other_member() -> None:
    """The arm is Strands's alone: opencode, an inline member like it, takes the
    restart it took before."""
    async with _manager(_failing_compact_factory(ACP_BACKEND_OPENCODE)) as mgr:
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "recycled"

        provider.stream_command.assert_called_once_with("/compact")
        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider


def _weak_compact_factory(backend: str) -> Any:
    """A provider for *backend* at 99% whose ``/compact`` works and frees half a point."""

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.capabilities = capabilities_for(backend)
        provider.manual_compact_unsupported_backend = None
        provider.harness_managed_compaction_backend = None
        provider.compaction_unmanaged_backend = None
        reading = {"pct": 99.0}
        provider.context_usage_pct = lambda: reading["pct"]
        provider.context_usage_unknown = lambda: False

        async def stream(_command: str) -> Any:
            reading["pct"] = 98.5
            return
            yield  # pragma: no cover - an async generator with no event to send

        provider.stream_command = MagicMock(side_effect=stream)
        provider.wait_for_compaction = AsyncMock(return_value={"type": "completed"})
        return provider

    return factory


@pytest.mark.asyncio
async def test_a_compact_that_frees_too_little_keeps_the_strands_session() -> None:
    """At 95% or more a compaction that frees under 5 points ends in a reset for
    every other backend. On Strands the conversation stays and the cooldown runs."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    async with _manager(_weak_compact_factory(ACP_BACKEND_STRANDS)) as mgr:
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)
        sid = mgr._session_map.mapped_sid(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "ok"

        provider.stream_command.assert_called_once_with("/compact")
        provider.shutdown.assert_not_awaited()
        # It ended inside the budget: Crew cancels nothing.
        provider.cancel.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert mgr._session_map.mapped_sid(_AUTO_KEY) == sid
        # Told once, as a compaction and never as a reset.
        assert [(n["success"], n["outcome"]) for n in notices] == [(True, "compacted")]

        # Still critical, and inside the cooldown: no second summary call, no notice.
        assert await mgr.compact_if_needed(_AUTO_KEY) == "cooldown"
        assert provider.stream_command.call_count == 1 and len(notices) == 1

        # After the cooldown the same session is asked again.
        mgr._compaction_state.cooldown_until[mgr._fold_key(_AUTO_KEY)] = time.monotonic() - 1
        assert await mgr.compact_if_needed(_AUTO_KEY) in ("ok", "cooldown")
        assert provider.stream_command.call_count == 2
        assert mgr.get_provider(_AUTO_KEY) is provider
        provider.shutdown.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_compact_that_frees_too_little_still_resets_every_other_member() -> None:
    """The arm is Strands's alone: opencode keeps the reset it had."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    async with _manager(_weak_compact_factory(ACP_BACKEND_OPENCODE)) as mgr:
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "reset"

        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider
        assert [(n["success"], n["outcome"]) for n in notices] == [(True, "reset")]


def _slow_compact_factory(backend: str, *, cancel_answers: str, turn_ends_with: str) -> Any:
    """A provider for *backend*, over the threshold, whose ``/compact`` turn outlives
    the budget. Its ``cancel`` answers *cancel_answers*; when that is ``acked`` the
    turn then ends with the stop reason *turn_ends_with*.

    ``provider.order`` records what happened to the turn, in order.
    """

    def factory(session_key: Any = None, **kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.has_active_turn = lambda: False
        provider.capabilities = capabilities_for(backend)
        provider.manual_compact_unsupported_backend = None
        provider.harness_managed_compaction_backend = None
        provider.compaction_unmanaged_backend = None
        reading = {"pct": 92.0}
        provider.context_usage_pct = lambda: reading["pct"]
        provider.context_usage_unknown = lambda: False
        provider.order = []
        ended = asyncio.Event()

        async def stream(_command: str) -> Any:
            try:
                await ended.wait()
            except BaseException:
                provider.order.append("stream closed")
                raise
            if turn_ends_with == "end_turn":
                reading["pct"] = 30.0
            provider.order.append(f"turn ended: {turn_ends_with}")
            yield types.SimpleNamespace(kind="complete", text="", stop_reason=turn_ends_with)

        async def cancel(*, wait_ack_timeout: float = 0.0) -> str:
            provider.order.append(f"cancel: {cancel_answers}")
            if cancel_answers == "acked":
                ended.set()
            return cancel_answers

        provider.stream_command = MagicMock(side_effect=stream)
        provider.cancel = AsyncMock(side_effect=cancel)
        # Never the inline answer: the coordinator must not ask it for a turn it cancelled.
        provider.wait_for_compaction = AsyncMock(return_value={"type": "failed"})
        return provider

    return factory


def _tiny_compact_budget(mgr: Any) -> None:
    coordinator = mgr._compaction
    coordinator._deps = dataclasses.replace(
        coordinator._deps,
        compact_wait_timeout_secs=lambda: 0.05,
        compact_result_wait_margin_secs=0.01,
    )


@pytest.mark.asyncio
async def test_a_compact_that_outlives_the_budget_is_cancelled_first() -> None:
    """A kept session keeps its process, and a worker still inside the ``/compact``
    turn answers the next prompt with an error. So Crew ends that turn first, while
    its stream is still open: a cancel after the stream closed reaches nothing."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    factory = _slow_compact_factory(
        ACP_BACKEND_STRANDS, cancel_answers="acked", turn_ends_with="cancelled"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)
        sid = mgr._session_map.mapped_sid(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "failed"

        assert provider.order == ["cancel: acked", "turn ended: cancelled"]
        provider.cancel.assert_awaited_once()
        assert provider.cancel.await_args.kwargs["wait_ack_timeout"] > 0
        provider.wait_for_compaction.assert_not_awaited()
        provider.shutdown.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert mgr._session_map.mapped_sid(_AUTO_KEY) == sid
        assert [n["success"] for n in notices] == [False]
        # The failure's cooldown, as for a /compact that failed on its own.
        assert await mgr.compact_if_needed(_AUTO_KEY) == "cooldown"
        assert provider.stream_command.call_count == 1


@pytest.mark.asyncio
async def test_a_compact_that_ended_as_the_budget_ran_out_is_counted_as_it_ended() -> None:
    """The turn can end on its own between the budget and the cancel. Its stop
    reason is ``end_turn`` then: the history was replaced and saved, and Crew
    counts a compaction, not a failure."""
    notices: list[dict] = []

    async def on_compact(key: str, pct: float, **what: Any) -> None:
        notices.append(what)

    factory = _slow_compact_factory(
        ACP_BACKEND_STRANDS, cancel_answers="acked", turn_ends_with="end_turn"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        mgr.set_compact_callback(on_compact)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "ok"

        assert provider.order == ["cancel: acked", "turn ended: end_turn"]
        provider.shutdown.assert_not_awaited()
        assert mgr.get_provider(_AUTO_KEY) is provider
        assert [(n["success"], n["outcome"]) for n in notices] == [(True, "compacted")]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["timeout", "error"])
async def test_a_cancel_that_does_not_end_the_turn_recycles_the_session(
    answer: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The one case Strands does not keep its session: a process still inside the
    ``/compact`` turn answers nothing, so it takes the restart every member takes."""
    factory = _slow_compact_factory(
        ACP_BACKEND_STRANDS, cancel_answers=answer, turn_ends_with="cancelled"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        with caplog.at_level("WARNING"):
            assert await mgr.compact_if_needed(_AUTO_KEY) == "recycled"

        assert provider.order == [f"cancel: {answer}", "stream closed"]
        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider
        assert "recycling instead of keeping the session" in caplog.text


@pytest.mark.asyncio
async def test_no_other_member_is_cancelled_at_the_budget() -> None:
    """opencode's wait is the one it had: the stream is closed at the budget and the
    session restarts. Nothing is cancelled while the stream is open."""
    factory = _slow_compact_factory(
        ACP_BACKEND_OPENCODE, cancel_answers="acked", turn_ends_with="cancelled"
    )
    async with _manager(factory) as mgr:
        _tiny_compact_budget(mgr)
        provider, _, _ = await mgr.get_or_create(_AUTO_KEY)
        mgr.release(_AUTO_KEY)

        assert await mgr.compact_if_needed(_AUTO_KEY) == "recycled"

        assert provider.order[0] == "stream closed"
        assert "turn ended: cancelled" not in provider.order
        provider.shutdown.assert_awaited()
        assert mgr.get_provider(_AUTO_KEY) is not provider


# ── the drive ────────────────────────────────────────────────────────────────


def _frames(name: str) -> list[dict]:
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[1:] if line.strip()]


def _updates(frames: list[dict], kind: str) -> list[dict]:
    return [
        frame["params"]["update"]
        for frame in frames
        if frame.get("method") == "session/update"
        and frame["params"]["update"].get("sessionUpdate") == kind
    ]


def _turns(frames: list[dict]) -> list[list[dict]]:
    """The frames of each ``session/prompt``, split at its answer."""
    turns: list[list[dict]] = [[]]
    for frame in frames:
        turns[-1].append(frame)
        if "stopReason" in (frame.get("result") or {}):
            turns.append([])
    return [turn for turn in turns if turn]


def test_the_drive_shows_the_context_fall_inside_the_compact_turn() -> None:
    frames = _frames("compact-live.jsonl")
    turns = _turns(frames)
    # initialize and session/new ride ahead of the first turn's frames.
    assert len(turns) == 6
    used = [_updates(turn, "usage_update")[-1]["used"] for turn in turns]
    ordinary, compact, after = used[:4], used[4], used[5]
    assert ordinary == sorted(ordinary) and ordinary[0] < ordinary[-1]
    assert compact < ordinary[-1] and after < ordinary[-1]

    compact_turn = turns[4]
    said = "".join(u["content"]["text"] for u in _updates(compact_turn, "agent_message_chunk"))
    assert said == "Conversation compacted: 8 messages are now 3."
    # The turn's own end is the done signal: end_turn, and nothing after it that
    # a waiter could be waiting for.
    assert compact_turn[-1]["result"]["stopReason"] == "end_turn"
    assert all(turn[-1]["result"]["stopReason"] == "end_turn" for turn in turns)
    assert not [f for f in frames if "compaction" in json.dumps(f.get("method", ""))]
    assert not _updates(frames, "compaction_update")
    # No tool ran and nothing was asked: the command is not a tool call.
    assert not [f for f in frames if f.get("method") == "session/request_permission"]


def test_the_compaction_survives_a_load_in_a_second_process() -> None:
    frames = _frames("compact-reload-live.jsonl")
    replayed = [u["content"]["text"] for u in _updates(frames, "user_message_chunk")]
    assert replayed == ["summary of 6 earlier messages", "turn 4", "turn 5"]
    peak = max(u["used"] for u in _updates(_frames("compact-live.jsonl"), "usage_update"))
    assert _updates(frames, "usage_update")[-1]["used"] < peak
