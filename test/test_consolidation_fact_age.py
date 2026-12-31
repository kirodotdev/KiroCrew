"""A pass over an older chat never puts an old value back over a newer stored fact.

Chat A says a value, chat B corrects it, chat A goes on about something else, and A's pass
runs last. Real V1 ``VectorMemoryStore``, the pass's stamp and write entry and its real
prompt; only the model's answer is given. The messages and the store read one fixed clock.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from consolidation_lease_helpers import lease_aware_log

from kiro_crew.consolidation_fact_age import SAID_RULE, stamp_said
from kiro_crew.consolidation_write_offload import write_structured_memory
from kiro_crew.history import HistoryConsolidator
from kiro_crew.history_consolidation import _RunCommitState
from kiro_crew.shared_crew.admission_gate import AUTOMATION_PRINCIPAL
from kiro_crew.shared_crew.attribution import stamp_principal_author
from kiro_crew.vector_memory import VectorMemoryStore

KEY = "project.neptune.staging_port"
OLD, NEW = "listens on port 1455", "listens on port 5676"
_NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def _at(minutes: int) -> str:
    """A time *minutes* from the store's clock; every save in a test happens at 0."""
    return (_NOW + timedelta(minutes=minutes)).isoformat()


def _msg(minutes: int, content: str, role: str = "user", **meta: object) -> dict:
    return {
        "role": role,
        "content": content,
        "ts": _at(minutes),
        **({"meta": meta} if meta else {}),
    }


#: Chat A: the old value was said before the correction, its last message after it.
CHAT_A = [
    _msg(-60, "Our staging server listens on port 1455. Please remember that."),
    _msg(-59, "Saved: port 1455.", role="assistant"),
    _msg(30, "Something else: how many days has February 2028?"),
]
#: Chat B: the correction.
CHAT_B = [_msg(-30, "The staging server moved to port 5676, remember the new one.")]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.vector_memory._now_iso", _NOW.isoformat)
    opened = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    opened.init()
    yield opened
    opened.close()


def _pass(
    store: VectorMemoryStore,
    chat: list[dict],
    *items: dict,
    key: str = "a",
    state: _RunCommitState | None = None,
) -> None:
    consolidator = HistoryConsolidator(
        log=MagicMock(), memory=MagicMock(), vector_store=store, migrated=True
    )
    answer = [{"key": KEY, "confidence": 1.0, "delete": False, **item} for item in items]
    write_structured_memory(
        consolidator, {"semantic": answer}, key, store, prompted=chat, commit_state=state
    )


def _value(store: VectorMemoryStore) -> str | None:
    row = store.get_semantic(KEY)
    return None if row is None else json.loads(row["value_json"])


def _source(store: VectorMemoryStore) -> str:
    row = store.get_semantic(KEY)
    assert row is not None
    return row["source"]


@pytest.mark.parametrize("source", ["owner", "user_explicit"])
@pytest.mark.parametrize(
    ("chat", "said"),
    [(CHAT_A, "staging server listens on port 1455"), (CHAT_A[:2], "words nobody wrote")],
    ids=["found", "invented"],
)
@pytest.mark.parametrize("change", [{"value": OLD}, {"delete": True}], ids=["write", "delete"])
def test_an_older_chat_keeps_what_the_person_saved_later(store, source, chat, said, change) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, source) is None

    _pass(store, chat, {**change, "said": said})

    assert _value(store) == NEW
    assert _source(store) == source
    with store._db_lock:
        event = store.db.execute(
            "SELECT old_value, new_value, source FROM memory_events "
            "WHERE event_type = 'conflict_skip'"
        ).fetchall()
    new_value = json.dumps(OLD) if "value" in change else None
    assert [tuple(e) for e in event] == [(json.dumps(NEW), new_value, "consolidation:a")]


@pytest.mark.parametrize("change", [{"value": NEW}, {"delete": True}], ids=["write", "delete"])
def test_the_persons_later_words_change_what_they_saved(store, change) -> None:
    assert store.set_semantic(KEY, OLD, 0.9, "owner") is None
    chat = [*CHAT_A, _msg(40, "The staging server moved to port 5676.")]

    _pass(store, chat, {**change, "said": "moved to port 5676"})

    assert _value(store) == change.get("value")


@pytest.mark.parametrize(
    ("words", "said"),
    [
        ("443", "443"),
        ("3\u53f7", "3\u53f7"),
        ("No, it\u2019s \u201cport 5676\u201d now", 'it\'s "port 5676" now'),
        ("it's port 5676 - use that", "it\u2019s port 5676 \u2014 use that"),
        ("It moved to **port 5676** today", "moved to port 5676 today"),
        ("use 80 from now on", "80"),
        ("\u7aef\u53e3\u6539\u56de443\u4e86", "443"),
        ("\u4ed3\u5e93\u6539\u5230\u4e1c\u4eac\u4e86", "\u4e1c\u4eac"),
        ("the new one is five six seven six", "it moved to port 5676"),
    ],
    ids=[
        "whole",
        "whole-cjk",
        "quotes",
        "dash",
        "bold",
        "short-word",
        "number-in-cjk",
        "word-in-cjk",
        "reworded",
    ],
)
def test_a_correction_in_the_same_chat_is_never_refused(store, words, said) -> None:
    assert store.set_semantic(KEY, OLD, 0.9, "owner") is None
    _pass(store, [*CHAT_A, _msg(40, words)], {"value": NEW, "said": said})
    assert _value(store) == NEW


@pytest.mark.parametrize(
    ("ask", "reply"),
    [("Is it 443?", "yes"), ("Port 80 or 443?", "no, the other one"), ("Forget it?", "yes")],
    ids=["yes", "the-other-one", "removal"],
)
def test_an_answer_the_assistant_put_into_words_changes_the_persons_fact(store, ask, reply) -> None:
    assert store.set_semantic(KEY, OLD, 0.9, "owner") is None
    change: dict[str, object] = {"delete": True} if ask == "Forget it?" else {"value": NEW}
    chat = [
        *CHAT_A[:2],
        _msg(38, ask, role="assistant"),
        _msg(39, reply),
        _msg(40, "OK, port 443 it is, the old one is gone.", role="assistant"),
    ]
    _pass(store, chat, {**change, "said": "OK, port 443 it is, the old one is gone"})
    assert _value(store) == change.get("value")


@pytest.mark.parametrize("change", [{"value": NEW}, {"delete": True}], ids=["write", "delete"])
def test_a_fact_saved_in_answer_to_the_words_is_not_newer_than_they_are(store, change) -> None:
    """The pass may put the fact its own chat's agent saved in other words, or under another key."""
    assert store.set_semantic(KEY, OLD, 0.9, "owner") is None
    chat = [
        _msg(-1, "The staging server moved to port 5676, remember it."),
        _msg(1, "Saved.", role="assistant"),
        _msg(30, "Something else: how many days has February 2028?"),
    ]
    _pass(store, chat, {**change, "said": "moved to port 5676"})
    assert _value(store) == change.get("value")


def test_a_long_turn_does_not_make_its_words_newer_than_another_chats_correction(store) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    chat = [_msg(-10, "The port is 1455."), _msg(60, "All done.", role="assistant")]
    _pass(store, chat, {"value": OLD, "said": "The port is 1455"})
    assert _value(store) == NEW


def test_the_assistants_old_confirmation_does_not_put_the_old_value_back(store) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    _pass(store, CHAT_A, {"value": OLD, "said": "Saved: port 1455"})
    assert _value(store) == NEW


@pytest.mark.parametrize(
    ("newer", "minutes"),
    [
        ("use 443 from now on", 40),
        ("order 14430 is late", -50),
        ("443", 40),
        ("\u0e51443\u0e50", -50),
    ],
    ids=["word-in-newer", "inside-a-number", "whole-newer", "inside-a-thai-number"],
)
def test_a_short_quote_takes_the_newest_message_holding_it_as_a_word(newer, minutes) -> None:
    chat = [_msg(-60, "Which room?", role="assistant"), _msg(-50, "443"), _msg(40, newer)]
    said = stamp_said({"semantic": [{"said": "443"}]}, chat)["semantic"][0]["said"]
    assert {said[name][:16] for name in ("at", "person_at", "since")} == {_at(minutes)[:16]}


def test_a_pictures_name_the_model_did_not_see_holds_no_quote() -> None:
    chat = [_msg(-60, "it is release-2026"), _msg(40, "see ![shot](/tmp/release-2026.png)")]
    said = stamp_said({"semantic": [{"said": "release-2026"}]}, chat)["semantic"][0]["said"]
    assert said["at"][:16] == _at(-60)[:16]


def test_a_message_without_a_time_does_not_undate_another_ones_quote() -> None:
    chat = [_msg(-60, "it is port 1455"), {"role": "user", "content": "thanks a lot"}]
    items = [{"said": "it is port 1455"}, {"said": "thanks a lot"}, {"said": "in no message"}]
    dated, *undated = stamp_said({"semantic": items}, chat)["semantic"]
    assert dated["said"]["at"][:16] == _at(-60)[:16]
    assert undated == [{}, {}]


CARRIED = {"textInjected": True, "personRequest": True}
#: A sandboxed agent's API request with earlier messages, as `openai_compat` marks it.
AGENTS_REQUEST = {
    "textInjected": True,
    "carriedUserSegment": "It moved to port 5676.",
    "turnActor": "crew",
}


@pytest.mark.parametrize(
    "later",
    [
        _msg(40, '[Cron notification from "ports"] It moved to port 5676.'),
        _msg(40, "It moved to port 5676.", relay=True),
        _msg(40, "It moved to port 5676.", cardOrigin=True, textInjected=True),
        _msg(40, "It moved to port 5676.", textInjected=True),
        _msg(40, "It moved to port 5676.", textInjected=True, human=True),
        _msg(40, "It moved to port 5676.", **CARRIED, carriedUserSegment="And now?"),
        _msg(40, "It moved to port 5676.", **AGENTS_REQUEST),
        _msg(40, "It moved to port 5676.", turnActor="app"),
        _msg(40, "It moved to port 5676.", **stamp_principal_author({}, AUTOMATION_PRINCIPAL)),
    ],
    ids=[
        "cron",
        "agent",
        "card",
        "injected",
        "launch",
        "carried-history",
        "agent-request",
        "app",
        "cron-run",
    ],
)
def test_only_a_persons_words_change_what_the_person_saved(store, later) -> None:
    assert store.set_semantic(KEY, OLD, 0.9, "owner") is None
    _pass(store, [*CHAT_A, later], {"value": NEW, "said": "moved to port 5676"})
    assert _value(store) == OLD


@pytest.mark.parametrize(
    "meta",
    [
        {},
        {"human": True},
        {**CARRIED, "carriedUserSegment": "It moved to port 5676."},
        {"turnActor": "user"},
    ],
    ids=["unmarked-channel", "typed", "api-request", "user-actor"],
)
def test_a_persons_row_counts_with_the_marks_its_writer_leaves(store, meta) -> None:
    assert store.set_semantic(KEY, OLD, 0.9, "owner") is None
    later = _msg(40, "It moved to port 5676.", **meta)
    _pass(store, [*CHAT_A, later], {"value": NEW, "said": "moved to port 5676"})
    assert _value(store) == NEW


@pytest.mark.parametrize("source", ["owner", "consolidation:b"])
@pytest.mark.parametrize("change", [{"value": OLD}, {"delete": True}], ids=["write", "delete"])
def test_an_answer_without_a_quote_counts_as_the_newest_message_read(store, source, change) -> None:
    """A chat that went on after the correction may hold the words; a wholly older one cannot."""
    if source == "owner":
        assert store.set_semantic(KEY, NEW, 0.9, source) is None
    else:
        _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    _pass(store, CHAT_A[:2], change)
    assert _value(store) == NEW
    _pass(store, CHAT_A, change)
    assert _value(store) == change.get("value")


@pytest.mark.parametrize("said", [{}, {"said": "words nobody wrote"}], ids=["none", "invented"])
def test_a_value_without_a_found_quote_is_still_newer_than_an_older_chat(store, said) -> None:
    _pass(store, CHAT_B, {"value": NEW, **said}, key="b")
    _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"}, key="a")
    assert _value(store) == NEW


@pytest.mark.parametrize("order", ["ab", "ba"])
def test_the_newer_words_win_whichever_chat_is_read_first(store, order) -> None:
    for chat in order:
        if chat == "a":
            _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"}, key="a")
        else:
            _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    assert _value(store) == NEW


@pytest.mark.parametrize("source", ["owner", "consolidation:b"])
@pytest.mark.parametrize("change", [{"value": OLD}, {"delete": True}], ids=["write", "delete"])
def test_an_echo_in_the_older_chat_does_not_make_the_persons_words_newer(
    store, source, change
) -> None:
    """The echoing chat is read last; the person's own newer words in it still win."""
    if source == "owner":
        assert store.set_semantic(KEY, NEW, 0.9, source) is None
    else:
        _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    said = {**change, "said": "listens on port 1455"}
    chat = [*CHAT_A, _msg(31, "29. Staging listens on port 1455.", role="assistant")]
    _pass(store, chat, said)
    assert _value(store) == NEW
    _pass(store, [*chat, _msg(40, "It listens on port 1455 again.")], said)
    assert _value(store) == change.get("value")


@pytest.mark.parametrize("asked", [True, False], ids=["persons-quote", "assistants-quote"])
@pytest.mark.parametrize(
    "repeat",
    [
        _msg(20, "Staging listens on port 1455, so open that one.", role="assistant"),
        _msg(20, '[Cron notification from "ports"] Staging listens on port 1455.'),
        _msg(20, "Staging listens on port 1455.", cardOrigin=True, textInjected=True),
    ],
    ids=["assistant", "cron", "card"],
)
def test_an_old_value_repeated_after_a_correction_is_still_old(store, repeat, asked) -> None:
    """The repeating chat is read first, so its value is stored before the correction comes."""
    chat = [
        CHAT_A[0] if asked else _msg(-60, "Which port?"),
        _msg(-59, "Saved: it listens on port 1455.", role="assistant"),
        _msg(19, "How do I open staging in the browser?"),
        repeat,
    ]
    _pass(store, chat, {"value": OLD, "said": "listens on port 1455"}, key="a")
    _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    assert _value(store) == NEW


@pytest.mark.parametrize(
    "said",
    [{"said": "listens on port 1455"}, {"said": "words nobody wrote"}, {}],
    ids=["assistants-quote", "invented", "none"],
)
@pytest.mark.parametrize("first", ["pass", "migration"])
def test_a_second_pass_over_a_chat_does_not_make_its_old_value_newer(store, first, said) -> None:
    """The second pass reads only what came since the first, where no person says the value."""
    if first == "pass":
        _pass(store, CHAT_A[:2], {"value": OLD, "said": "listens on port 1455"}, key="a")
    else:
        assert store.set_semantic(KEY, OLD, 0.9, first) is None
    rest = [
        _msg(19, "How do I open staging in the browser?"),
        _msg(20, "Staging listens on port 1455, so open that one.", role="assistant"),
    ]
    _pass(store, rest, {"value": OLD, **said}, key="a")
    _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    assert _value(store) == NEW


def test_the_assistant_restating_a_fact_does_not_lose_its_age(store) -> None:
    _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    other = [_msg(20, "Staging listens on port 5676.", role="assistant")]
    _pass(store, other, {"value": NEW, "said": "listens on port 5676"}, key="c")
    _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"}, key="a")
    assert _value(store) == NEW


def test_restating_a_fact_leaves_the_persons_row_and_its_age(store) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    before = dict(store.get_semantic(KEY))
    _pass(store, [_msg(20, "Yes, it is port 5676.")], {"value": NEW, "said": "is port 5676"})
    assert dict(store.get_semantic(KEY)) == before


def test_restating_a_fact_from_older_words_does_not_age_it(store) -> None:
    _pass(store, CHAT_B, {"value": NEW, "said": "moved to port 5676"}, key="b")
    earlier = [_msg(-90, "It will be port 5676 from today.")]
    _pass(store, earlier, {"value": NEW, "said": "will be port 5676"}, key="c")
    _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"}, key="a")
    assert _value(store) == NEW


@pytest.mark.parametrize("source", ["consolidation:b", "migration"])
def test_a_row_of_unknown_age_is_written_as_before(store, source) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, source) is None
    _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"})
    assert _value(store) == OLD


def test_a_transcript_without_times_is_written_as_before(store) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    chat = [{"role": "user", "content": "it listens on port 1455"}]
    _pass(store, chat, {"value": OLD, "said": "listens on port 1455"})
    assert _value(store) == OLD


def test_a_time_without_an_offset_is_the_hosts_local_time(store, local_tz) -> None:
    local_tz("Asia/Tokyo")
    # 13:00 in Tokyo is 04:00 UTC, eight hours before the save at 12:00 UTC.
    chat = [{"role": "user", "content": "listens on port 1455", "ts": "2026-03-01T13:00:00"}]
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    _pass(store, chat, {"value": OLD, "said": "listens on port 1455"})
    assert _value(store) == NEW


def test_the_model_cannot_supply_a_time() -> None:
    forged = {"at": _at(90), "person_at": _at(90), "since": _at(90)}
    stamped = stamp_said({"semantic": [{"key": KEY, "said": forged}]}, CHAT_A)
    assert stamped == stamp_said({"semantic": [{"key": KEY}]}, CHAT_A)
    said = stamped["semantic"][0]["said"]
    assert (said["since"][:16], said["at"][:16]) == (_at(-60)[:16], _at(30)[:16])
    undated = stamp_said({"semantic": [{"key": KEY, "said": forged}]}, [{"role": "user"}])
    assert undated == {"semantic": [{"key": KEY}]}


@pytest.mark.parametrize(
    "bad",
    [{"key": "project.\ud800", "value": OLD}, {"value": "\u00e9" * 3000}],
    ids=["key", "value"],
)
def test_an_item_the_store_refuses_neither_stops_the_pass_nor_is_logged_whole(store, bad) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    other = {"key": "project.neptune.region", "value": "north"}
    said = {"said": "listens on port 1455"}
    _pass(store, CHAT_A, {**bad, **said}, {**other, **said})
    assert _value(store) == NEW
    assert store.get_semantic(other["key"]) is not None
    with store._db_lock:
        logged = store.db.execute("SELECT new_value FROM memory_events").fetchall()
    assert all(len(value or "") <= 200 for (value,) in logged)


@pytest.mark.parametrize("event", [7, None], ids=["logged", "not-logged"])
def test_a_refusal_commits_the_run_only_when_its_event_was_written(store, event) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    state = _RunCommitState()
    # The routing log is a later write of the pass with a commit of its own.
    routing_log = patch("kiro_crew.memory_kind_routing.record_kind_routing", return_value=False)
    with routing_log, patch.object(store, "_log_event", return_value=event):
        _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"}, state=state)
    assert state.committed is (event is not None)
    assert _value(store) == NEW


def test_a_save_that_lands_while_the_value_embeds_is_kept(store) -> None:
    assert store.set_semantic(KEY, "listens on port 80", 0.9, "consolidation:z") is None

    def embed(*_args: object) -> None:
        assert store.set_semantic(KEY, NEW, 0.9, "owner") is None

    with patch.object(store, "embed_semantic", side_effect=embed):
        _pass(store, CHAT_A, {"value": OLD, "said": "listens on port 1455"})
    assert _value(store) == NEW


@pytest.mark.parametrize(("said_before", "wins"), [(-20, NEW), (50, OLD)], ids=["older", "newer"])
def test_another_pass_that_writes_during_the_embedding_is_compared_too(
    store, said_before, wins
) -> None:
    assert store.set_semantic(KEY, "listens on port 80", 0.9, "consolidation:z") is None
    real, other = store.embed_semantic, [_msg(said_before, "It listens on port 1455 now.")]

    def embed(*args: object) -> object:
        with patch.object(store, "embed_semantic", real):
            _pass(store, other, {"value": OLD, "said": "listens on port 1455 now"}, key="b")
        return None

    with patch.object(store, "embed_semantic", side_effect=embed):
        _pass(store, [_msg(40, "It moved to port 5676.")], {"value": NEW, "said": "port 5676"})
    assert _value(store) == wins


async def _whole_pass(
    store: VectorMemoryStore, chat: list[dict], answer: Callable[[str], dict], include_history: bool
) -> list[str]:
    """Run a whole pass over *chat* and return its prompts."""
    log = lease_aware_log()
    log.snapshot_for_consolidation.return_value = (chat, len(chat), 0, 0)
    log.consolidation_retry_state.return_value = (0, 0.0)
    memory = MagicMock()
    memory.read_preferences.return_value = memory.read_projects.return_value = ""
    consolidator = HistoryConsolidator(
        log=log, memory=memory, sessions=None, vector_store=store, migrated=True
    )
    prompts: list[str] = []

    async def fake_llm(prompt: str, **_kwargs: object) -> dict:
        if prompt.startswith("Label stored memory items."):
            return {"kinds": {}}
        prompts.append(prompt)
        return answer(prompt)

    with patch.object(consolidator, "_call_llm", side_effect=fake_llm):
        await consolidator._consolidate("a", include_history=include_history)
    return prompts


def _says_old(_prompt: str) -> dict:
    item = {"key": KEY, "value": OLD, "confidence": 1.0, "said": "port 1455"}
    return {"history_entry": "A port was named.", "semantic": [item]}


@pytest.mark.asyncio
async def test_a_whole_pass_asks_for_the_words_and_keeps_the_newer_fact(store) -> None:
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    prompts = await _whole_pass(store, CHAT_A, _says_old, include_history=False)
    assert SAID_RULE in prompts[0]
    assert _value(store) == NEW


@pytest.mark.asyncio
async def test_a_history_pass_dates_a_quote_by_the_messages_it_prompted(store, monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.history_consolidation_span._CONSOLIDATION_PROMPT_BUDGET_CHARS", 300
    )
    assert store.set_semantic(KEY, NEW, 0.9, "owner") is None
    unread = _msg(40, "Was it ever port 1455? " + "x" * 300)
    prompts = await _whole_pass(store, [*CHAT_A, unread], _says_old, include_history=True)
    assert "listens on port 1455" in prompts[0]
    assert "Was it ever" not in prompts[0]
    assert _value(store) == NEW
