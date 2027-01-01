"""The interrupted-turn restore quotes the model's own words, never a gateway notice.

A system notice (``system_notice_kinds.SYSTEM_NOTICE_KINDS``) is an ``assistant`` row
the gateway writes into the transcript, and it can land inside a running turn: the
compact-after-turn notice is written at a tool-result boundary. The ``[INTERRUPTED
TURN`` block a continuation prepends quotes the cut turn's ``assistant`` rows as the
model's partial answer. Pinned: no notice of any kind is in that block, for each
continuation that builds it (the Resume press, the automatic resume, the
connection-lost and session-busy recoveries) and for a notice read back from the
saved transcript; a row the model wrote with a notice's words is kept; a row whose
``meta.kind`` is no string is kept too, and the continuation still runs on it; a turn
whose only output is a notice restores no partial answer; and a notice spends none of
the partial answer's length cap.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state

from kiro_crew.context import build_interrupted_turn_preamble
from kiro_crew.dashboard import chat_utils
from kiro_crew.dashboard.state import TURN_OPENING_INJECT_KINDS
from kiro_crew.system_notice_kinds import SYSTEM_NOTICE_KINDS, is_system_notice

_REQUEST = "Summarise the incident timeline for TICKET-42"
_SAID = "Pulling the timeline now; first event at 09:14"
_NOTICE = "🔄 Context at 81% (limit 80%) — will compact after this turn."

#: The texts whose turn builds the block (``prompt_assembly._turn_build_prompt``).
_CONTINUATIONS = [
    "_MANUAL_RESUME_MSG",
    "_AUTO_RESUME_MSG",
    "_CONN_RECOVER_MSG",
    "_BUSY_RECOVER_MSG",
]


def _notice(kind: str, text: str = _NOTICE) -> dict:
    return {"role": "assistant", "content": text, "meta": {"kind": kind}}


def _block(rows: list[dict]) -> str:
    current = {"role": "inject", "content": "resume", "meta": {"injectKind": "recovery"}}
    return build_interrupted_turn_preamble(
        [*rows, current], current=current, opener_inject_kinds=TURN_OPENING_INJECT_KINDS
    )


def _partial(out: str) -> str:
    return out.split("Partial response before the interruption:\n", 1)[1].split(
        "\n[END INTERRUPTED TURN]", 1
    )[0]


@pytest.mark.parametrize("kind", sorted(SYSTEM_NOTICE_KINDS))
def test_no_system_notice_kind_is_quoted_as_the_models_partial_answer(kind):
    rows = [
        {"role": "user", "content": _REQUEST},
        {"role": "assistant", "content": _SAID},
        _notice(kind),
        {"role": "tool", "content": "", "meta": {"tool": "fs_read"}},
        {"role": "assistant", "content": "Second event at 09:20"},
        {"role": "error", "content": "connection lost"},
    ]

    out = _block(rows)

    assert f"Interrupted request:\n{_REQUEST}" in out
    assert _partial(out) == f"{_SAID}\nSecond event at 09:20"


@pytest.mark.parametrize("meta", [None, {"mid": "m-7"}], ids=["no-meta", "meta-without-a-kind"])
def test_a_row_the_model_wrote_with_a_notices_words_is_kept(meta):
    # Only the mark the gateway puts on its own row makes a notice, never the wording.
    said_it = {"role": "assistant", "content": _NOTICE}
    if meta is not None:
        said_it["meta"] = meta
    rows = [
        {"role": "user", "content": _REQUEST},
        {"role": "assistant", "content": _SAID},
        said_it,
    ]

    assert _partial(_block(rows)) == f"{_SAID}\n{_NOTICE}"


#: A ``meta.kind`` that is no string: a hand-edited transcript may hold any type, and
#: these two cannot be hashed for the lookup of the notice kinds.
_NO_STRING_KINDS = pytest.mark.parametrize(
    "kind", [["compaction"], {"compaction": True}], ids=["a-list", "a-dict"]
)


@_NO_STRING_KINDS
def test_a_row_whose_kind_is_no_string_is_kept_as_the_turns_own(kind):
    rows = [
        {"role": "user", "content": _REQUEST},
        {"role": "assistant", "content": _SAID},
        {"role": "assistant", "content": "Second event at 09:20", "meta": {"kind": kind}},
    ]

    assert _partial(_block(rows)) == f"{_SAID}\nSecond event at 09:20"


def test_a_turn_whose_only_output_is_a_notice_restores_no_partial_answer():
    out = _block([{"role": "user", "content": _REQUEST}, _notice("compaction")])

    assert f"Interrupted request:\n{_REQUEST}" in out
    assert "Partial response before the interruption" not in out


def test_a_notice_spends_none_of_the_partial_answers_cap():
    rows = [
        {"role": "user", "content": _REQUEST},
        _notice("compaction", "n" * 3000),
        {"role": "assistant", "content": "a" * 3500},
    ]

    assert _partial(_block(rows)) == "a" * 3500


def _chat(home, monkeypatch):
    """A dashboard state over *home* whose prompt builder passes the turn's text through."""
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: home)
    builder = ContextBuilder(
        memory=MemoryStore(workspace=home / "ws"),
        skills=SkillsLoader(skills_path=home / "skills", install_builtins=False),
    )
    builder.conversation_log = MagicMock()
    monkeypatch.setattr(
        builder, "build_message", lambda text, *a, **k: (text, MagicMock(action=None, text=""))
    )
    monkeypatch.setattr("kiro_crew.context.build_session_replay", lambda *a, **k: "")
    state = _make_state(home, context_builder=builder)
    state._hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    return state


async def _write_notice(state, slot) -> str:
    """The compact-after-turn notice, written by the running turn's own writer; its text."""
    from kiro_crew.dashboard.chat_turn.recovery import _notice_compaction_after_turn

    client = MagicMock()
    client.context_usage_pct = MagicMock(return_value=81.0)
    state.sessions.compaction_due_after_turn = MagicMock(return_value=True)
    state.sessions.effective_autocompact_pct = MagicMock(return_value=80.0)
    assert await _notice_compaction_after_turn(state, slot, client, f"dashboard:{slot.key}")
    state.sessions.compaction_due_after_turn = MagicMock(return_value=False)
    row = slot.messages[-1]
    assert is_system_notice(row["role"], row["meta"])
    return row["content"]


async def _continue(state, slot, text: str) -> str:
    """Run the continuation *text* on a session this turn resumed natively; the prompt sent."""
    from kiro_crew.dashboard.chat import _run_chat
    from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent

    sent: list[str] = []

    async def stream(message):
        sent.append(message)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    client = MagicMock(stream=stream, stream_command=stream)
    client.context_usage_pct = MagicMock(return_value=10.0)
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, True))
    state.sessions.get_pid = MagicMock(return_value=None)
    row = slot.append("inject", text, meta={"injectKind": "recovery"})
    await _run_chat(state, slot, text, _current_message=row, _synthetic_recovery_turn=True)
    (prompt,) = sent
    return prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("text_name", _CONTINUATIONS)
async def test_each_continuation_quotes_the_models_words_and_not_the_notice(
    tmp_path, monkeypatch, text_name
):
    state = _chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("cut")
    slot.append("user", _REQUEST)
    slot.append("assistant", _SAID)
    notice = await _write_notice(state, slot)

    prompt = await _continue(state, slot, getattr(chat_utils, text_name))

    assert prompt.startswith("[INTERRUPTED TURN")
    assert _partial(prompt) == _SAID
    assert notice not in prompt


@pytest.mark.asyncio
@_NO_STRING_KINDS
async def test_the_continuation_still_runs_on_a_row_whose_kind_is_no_string(
    tmp_path, monkeypatch, kind
):
    state = _chat(tmp_path, monkeypatch)
    slot = state.get_or_create_slot("cut")
    slot.append("user", _REQUEST)
    slot.append("assistant", _SAID)
    slot.append("assistant", "Second event at 09:20", "msg msg-a", meta={"kind": kind})

    prompt = await _continue(state, slot, chat_utils._MANUAL_RESUME_MSG)

    assert _partial(prompt) == f"{_SAID}\nSecond event at 09:20"


@pytest.mark.asyncio
async def test_a_notice_read_back_from_the_saved_transcript_is_left_out_too(tmp_path, monkeypatch):
    # A restart saves every chat before it cuts their turns, so the continuation runs on
    # rows another process rebuilt from disk: the notice has to come back marked as one.
    from kiro_crew.dashboard.chat_persistence import (
        _rehydrate_slot_from_history,
        save_all_slots_to_history,
    )

    before = _make_state(tmp_path)
    cut = before.get_or_create_slot("cut")
    cut.append("user", _REQUEST, "msg msg-u")
    cut.append("assistant", _SAID, "msg msg-a")
    notice = await _write_notice(before, cut)
    await asyncio.to_thread(save_all_slots_to_history, before)

    state = _chat(tmp_path, monkeypatch)
    slot = _rehydrate_slot_from_history(state, "cut")
    assert [
        row["content"] for row in slot.messages if is_system_notice(row["role"], row.get("meta"))
    ] == [notice]

    prompt = await _continue(state, slot, chat_utils._AUTO_RESUME_MSG)

    assert _partial(prompt) == _SAID
    assert notice not in prompt
