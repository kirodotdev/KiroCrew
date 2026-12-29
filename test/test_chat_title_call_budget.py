"""How many naming calls a new dashboard chat makes, from its send to its chat_done chain.

The chain is the send-time attempt (``_maybe_auto_title(..., on_send=True)``, from
``chat_send`` once the send dispatched its turn) and that turn's chat_done chain
(``title_then_refresh``). The send-time attempt holds a greeting back only once that
turn handed its prompt to the engine, which these tests mark with the real
``prompt_handed_off``. Every title call goes
through ``chat_title.run_bg_oneliner``, which these tests replace with a model that
records each prompt.

Out of this budget, on purpose: the folder question a settled title chains
(``maybe_suggest_folder``, its own one-liner, stubbed and counted apart here) and the
topic tags a send starts (``chat_auto_tag.maybe_auto_tag``, which the titling chain
never calls). Each is a separate background one-liner with its own gate.
"""

from __future__ import annotations

import pytest
from title_refresh_helpers import _fake_state

from kiro_crew.dashboard import chat_persistence, chat_title
from kiro_crew.dashboard.chat_title import (
    _TITLE_ORIGIN_AUTO,
    _TITLE_ORIGIN_USER,
    _TITLE_PROMPT_WINDOW,
    _conversation_rows,
    _only_small_talk,
)
from kiro_crew.dashboard.prompt_handoff import prompt_handed_off
from kiro_crew.dashboard.state import NEW_SESSION_TITLE, _ChatSlot

_KEEP_MARK = "reply with exactly KEEP"


class _Model:
    """Answers the first-title prompt with *first* and the refresh prompt with *refresh*."""

    def __init__(self, first: str = "SKIP", refresh: str = "KEEP") -> None:
        self.first = first
        self.refresh = refresh
        self.calls: list[str] = []
        #: The title each folder question carried.
        self.folder_questions: list[str] = []
        self.on_call = None

    def kinds(self) -> list[str]:
        return ["refresh" if _KEEP_MARK in p else "first" for p in self.calls]


@pytest.fixture
def model(monkeypatch) -> _Model:
    fake = _Model()

    async def _oneliner(_sessions, prompt, **_kw):
        fake.calls.append(prompt)
        if fake.on_call is not None:
            fake.on_call()
        return fake.refresh if _KEEP_MARK in prompt else fake.first

    async def _folder(_state, slot, *, ask_model=True):
        if ask_model:
            fake.folder_questions.append(slot.title)

    async def _no_reveal(*_a, **_kw):
        return None

    monkeypatch.setattr(chat_title, "run_bg_oneliner", _oneliner)
    monkeypatch.setattr(chat_title, "maybe_suggest_folder", _folder)
    monkeypatch.setattr(chat_title, "_reveal_title", _no_reveal)
    monkeypatch.setattr(
        chat_title, "_title_call_settings", lambda: chat_title._UNCONFIGURED_TITLE_CALL
    )
    monkeypatch.setattr(chat_title, "_title_refresh_settings", lambda: (True, 0))
    return fake


def _slot(*rows: tuple[str, str]) -> _ChatSlot:
    slot = _ChatSlot("chat-1-1")
    slot.messages = [{"role": role, "content": text} for role, text in rows]
    return slot


async def _new_chat(opener: str, reply: str) -> _ChatSlot:
    """Send *opener*, answer it with *reply*, then run the chat_done chain."""
    slot = _slot(("user", opener))
    state = _fake_state(slot)
    prompt_handed_off(slot)  # the send's turn reached the engine
    await chat_title._maybe_auto_title(state, slot, on_send=True)
    slot.messages.append({"role": "assistant", "content": reply})
    await chat_title.title_then_refresh(state, slot)
    return slot


@pytest.mark.asyncio
async def test_greeting_is_one_call(model):
    """Mutation: ask the model for a folder after the SKIP -- red: "hi" is asked about."""
    slot = await _new_chat("hi", "Hello! How can I help you today?")
    assert model.kinds() == ["first"]
    assert slot._titled is True and slot.title == "hi"
    assert model.folder_questions == []


_TOPIC = "the nightly deploy of the billing service fails on the database migration"


async def _turn(slot: _ChatSlot, text: str, reply: str = "Looked at it.") -> None:
    """One more turn of an already titled chat, with its chat_done chain."""
    slot.messages += [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
    await chat_title.title_then_refresh(_fake_state(slot), slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["hi", "please look into this"])
async def test_a_skip_locked_chat_is_named_and_filed_at_its_second_turn(model, opener):
    """The early refresh moves to turn 2, and the folder question follows the name.

    Mutation: clear the flag on the SKIP -- red: no call at turn 2, still named "hi".
    """
    slot = await _new_chat(opener, "Hello! How can I help you today?")
    model.refresh = "Billing deploy migration failure"
    await _turn(slot, _TOPIC)
    assert model.kinds()[-1] == "refresh" and model.kinds().count("refresh") == 1
    assert slot.title == "Billing deploy migration failure"
    assert model.folder_questions == ["Billing deploy migration failure"]


@pytest.mark.asyncio
async def test_the_moved_early_refresh_is_asked_once(model):
    """A KEEP spends it: the next call is the built-in one at turn 8."""
    slot = await _new_chat("hi", "Hello!")
    called_at = []
    for turn in range(2, 10):
        before = len(model.calls)
        await _turn(slot, f"step {turn}")
        if len(model.calls) > before:
            called_at.append(turn)
    assert called_at == [2, 8]
    assert slot.title == "hi" and model.folder_questions == []


@pytest.mark.asyncio
async def test_the_moved_early_refresh_waits_out_more_greetings(model):
    """Mutation: make turn 2 due whatever it says -- red: a second greeting spends it."""
    slot = await _new_chat("hi", "Hello!")
    model.refresh = "Billing deploy migration failure"
    await _turn(slot, "how are you?")
    await _turn(slot, "thanks!")
    assert model.kinds() == ["first"] and slot.title == "hi"
    await _turn(slot, _TOPIC)
    assert model.kinds() == ["first", "refresh"]
    assert slot.title == "Billing deploy migration failure"
    assert model.folder_questions == ["Billing deploy migration failure"]


@pytest.mark.asyncio
async def test_a_chat_named_only_at_turn_8_is_filed_then(model):
    slot = await _new_chat("hi", "Hello!")
    await _turn(slot, "step 2")
    model.refresh = "Billing deploy migration failure"
    for turn in range(3, 9):
        await _turn(slot, f"step {turn}")
    assert model.folder_questions == ["Billing deploy migration failure"]
    # The next rename is no first name, so it asks no second question.
    model.refresh = "Staging deploy checks"
    for turn in range(9, 25):
        await _turn(slot, f"step {turn}")
    assert slot.title == "Staging deploy checks"
    assert model.folder_questions == ["Billing deploy migration failure"]


@pytest.mark.asyncio
async def test_the_moved_early_refresh_runs_with_refresh_turned_off(model, monkeypatch):
    """It finishes the first title, so ``title_refresh_enabled`` does not stop it."""
    monkeypatch.setattr(chat_title, "_title_refresh_settings", lambda: (False, 0))
    slot = await _new_chat("hi", "Hello!")
    model.refresh = "Billing deploy migration failure"
    await _turn(slot, _TOPIC)
    assert slot.title == "Billing deploy migration failure"


@pytest.mark.asyncio
async def test_greeting_no_send_time_call_but_fallback_pushed(model):
    slot = _slot(("user", "hi"))
    state = _fake_state(slot)
    prompt_handed_off(slot)
    await chat_title._maybe_auto_title(state, slot, on_send=True)
    assert model.calls == []
    assert slot.title == "hi" and slot._titled is False
    assert slot._title_origin == _TITLE_ORIGIN_AUTO
    state.push_slot_title.assert_called_once_with(slot.key, "hi")


@pytest.mark.asyncio
async def test_skip_lock_moves_the_early_refresh_to_the_next_turn(model):
    """A SKIP with the reply in view locks the fallback; the same rows are not asked again."""
    slot = _slot(("user", "please look into this"), ("assistant", "Sure, what should I check?"))
    await chat_title.title_then_refresh(_fake_state(slot), slot)
    assert model.kinds() == ["first"]
    assert slot._titled is True
    assert slot._title_low_signal is True and slot._title_refresh_mark == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["", "Fix the nightly deploy.", "Why does the build fail?"])
async def test_a_reply_that_is_neither_a_title_nor_a_skip_keeps_the_early_refresh(model, reply):
    """Only a SKIP says that these rows name no topic.

    Mutation: move the mark on every reply without a title -- red: the chat keeps its opener.
    """
    model.first, model.refresh = reply, "Billing deploy migration failure"
    slot = await _new_chat(_TOPIC, "The migration adds the same column twice.")
    assert model.kinds() == ["first", "first", "refresh"]
    assert slot.title == "Billing deploy migration failure"


@pytest.mark.asyncio
async def test_vague_opener_is_two_calls(model):
    await _new_chat("please look into this", "Sure, what should I check?")
    assert model.kinds() == ["first", "first"]


@pytest.mark.asyncio
async def test_substantive_opener_one_call(model):
    model.first = "Login timeout triage"
    slot = await _new_chat("the login page times out on submit", "The session cookie expires.")
    assert model.kinds() == ["first"]
    assert slot.title == "Login timeout triage"


@pytest.mark.asyncio
async def test_url_opener_keeps_its_early_refresh(model):
    model.refresh = "S3 bucket policy triage"
    slot = await _new_chat(
        "https://tickets.example.com/T8412000027 investigate",
        "The ticket is about a bucket policy that denies the deploy role.",
    )
    assert model.kinds() == ["first", "first", "refresh"]
    assert slot.title == "S3 bucket policy triage"


@pytest.mark.asyncio
async def test_url_skip_lock_keeps_early_refresh(model):
    model.refresh = "S3 bucket policy triage"
    slot = _slot(
        ("user", "https://tickets.example.com/T8412000027 investigate"),
        ("assistant", "The ticket is about a bucket policy."),
    )
    await chat_title.title_then_refresh(_fake_state(slot), slot)
    assert model.kinds() == ["first", "refresh"]
    # The link can say where the chat belongs, so the lock asked for a folder.
    assert model.folder_questions == ["https://tickets.example.com/T8412000027 investigate"]


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["Ticket V2371928461", "www.example.com/runbook"])
async def test_an_opaque_id_or_link_fallback_keeps_its_early_refresh(model, opener):
    slot = _slot(("user", opener), ("assistant", "Looked at it."))
    await chat_title.title_then_refresh(_fake_state(slot), slot)
    assert model.kinds() == ["first", "refresh"]


@pytest.mark.asyncio
async def test_a_ticket_key_fallback_is_asked_about_a_folder(model):
    """The key can say where the chat belongs, so its one folder question is not put off."""
    slot = await _new_chat("PROJ-123 look at this", "What should I check?")
    assert slot._titled is True and slot.title == "PROJ-123 look at this"
    assert model.folder_questions == ["PROJ-123 look at this"]


@pytest.mark.asyncio
async def test_the_placeholder_fallback_keeps_its_early_refresh(model):
    """No user text gives the New Session placeholder, which the refresh may still name."""
    slot = _slot(("user", "![image](/tmp/screen.png)"), ("assistant", "That is a stack trace."))
    await chat_title.title_then_refresh(_fake_state(slot), slot)
    assert model.kinds() == ["first", "refresh"]
    # The attachment can say where the chat belongs, so the lock asked for a folder.
    assert model.folder_questions == [NEW_SESSION_TITLE]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opener,second",
    [
        ("please look into this", "the deploy is stuck"),
        # Not held for a topic: an app's title notice waits for this refresh.
        ("hi", "how are you?"),
    ],
)
async def test_send_time_skip_lock_on_turn2_keeps_flag(model, opener, second):
    """A send-time SKIP on turn 2 locks before turn 2's reply exists: keep the early refresh."""
    slot = _slot(("user", opener), ("assistant", "Sure, what?"))
    slot.messages.append({"role": "user", "content": second})
    state = _fake_state(slot)
    prompt_handed_off(slot)
    await chat_title._maybe_auto_title(state, slot, on_send=True)
    assert slot._titled is True and slot._title_low_signal is True
    slot.messages.append({"role": "assistant", "content": "The deploy waits on a lock."})
    await chat_title.title_then_refresh(state, slot)
    assert model.kinds() == ["first", "refresh"]


@pytest.mark.asyncio
async def test_a_user_turn_landing_during_the_call_keeps_the_flag(model):
    slot = _slot(("user", "please look into this"), ("assistant", "Sure, what?"))
    model.on_call = lambda: slot.messages.append({"role": "user", "content": "the deploy"})
    await chat_title._maybe_auto_title(_fake_state(slot), slot)
    assert slot._titled is True and slot._title_low_signal is True
    assert slot._title_refresh_mark == 0, "the refresh is due now: turn 2 is in"
    assert model.folder_questions == []


@pytest.mark.asyncio
async def test_a_retry_that_locks_the_fallback_asks_for_no_folder(model):
    """The reply lands while the send-time attempt generates, so that attempt retries.

    Mutation: let the outer attempt offer a folder too -- red: it asks about the fallback.
    """
    slot = _slot(("user", "please look into this"))

    def _reply_lands() -> None:
        model.on_call = None
        slot.messages.append({"role": "assistant", "content": "Sure, what should I check?"})
        slot._title_retry_pending = True

    model.on_call = _reply_lands
    await chat_title._maybe_auto_title(_fake_state(slot), slot)
    assert model.kinds() == ["first", "first"]
    assert slot._titled is True and slot.title == "please look into this"
    assert model.folder_questions == []


@pytest.mark.asyncio
async def test_a_skip_that_read_only_the_first_window_keeps_the_early_refresh(model):
    """The first prompt reads the first window, so the latest reply is still the refresh's.

    Turns 1 and 2 got no verdict (failed calls leave the fallback unlocked); the
    turn-3 SKIP never saw turn 3's rows.
    """
    rows = [("user", "please look into this")]
    for turn in (1, 2, 3):
        if turn > 1:
            rows.append(("user", f"and now step {turn}"))
        rows += [("assistant", f"Turn {turn}, part {part}.") for part in (1, 2, 3)]
    slot = _slot(*rows)
    assert len(_conversation_rows(slot.messages)) > _TITLE_PROMPT_WINDOW
    state = _fake_state(slot)
    await chat_title._maybe_auto_title(state, slot)
    assert slot._titled is True and slot._title_low_signal is True
    await chat_title.title_then_refresh(state, slot)
    assert model.kinds() == ["first", "refresh"]


@pytest.mark.asyncio
async def test_a_skip_whose_last_reply_is_empty_keeps_the_early_refresh(model):
    """Turn 1's call failed (unlocked); turn 2 failed too and left its reply row empty."""
    slot = _slot(
        ("user", "please look into this"),
        ("assistant", "Sure, what should I check?"),
        ("user", "the deploy is stuck"),
        ("assistant", ""),
    )
    state = _fake_state(slot)
    await chat_title._maybe_auto_title(state, slot)
    assert slot._titled is True and slot._title_low_signal is True
    await chat_title.title_then_refresh(state, slot)
    assert model.kinds() == ["first", "refresh"]


@pytest.mark.asyncio
async def test_the_moved_early_refresh_survives_a_restart(model):
    """The mark is saved with the flag: a reload asks nothing at turn 1 and once at turn 2."""
    slot = _slot(("user", "hi"), ("assistant", "Hello!"))
    state = _fake_state(slot)
    written: list[dict] = []

    def _record(_key, fields, guard, **_kw):
        assert guard({})
        written.append(dict(fields))
        return True

    state.conversation_log.update_metadata_if = _record
    await chat_title.title_then_refresh(state, slot)
    assert written[-1]["title_low_signal"] is True and written[-1]["title_refresh_mark"] == 1

    reloaded = _slot(("user", "hi"), ("assistant", "Hello!"))
    chat_persistence._rehydrate_slot_title(
        reloaded, written[-1]["title"], titled=True, metadata=written[-1]
    )
    await chat_title.title_then_refresh(_fake_state(reloaded), reloaded)
    assert model.kinds() == ["first"], "a reload must not ask of the same rows again"
    model.refresh = "Billing deploy migration failure"
    await _turn(reloaded, _TOPIC)
    assert model.kinds() == ["first", "refresh"]
    assert reloaded.title == "Billing deploy migration failure"
    assert model.folder_questions == ["Billing deploy migration failure"]


@pytest.mark.asyncio
async def test_user_rename_during_attempt_still_wins(model):
    slot = _slot(("user", "hi"), ("assistant", "Hello!"))

    def _rename() -> None:
        slot.title = "My own name"
        slot._titled = True
        slot._title_origin = _TITLE_ORIGIN_USER
        slot._title_epoch += 1

    model.on_call = _rename
    await chat_title.title_then_refresh(_fake_state(slot), slot)
    assert slot.title == "My own name" and slot._title_origin == _TITLE_ORIGIN_USER
    assert model.kinds() == ["first"]


@pytest.mark.asyncio
async def test_failed_first_turn_still_titles_a_greeting(model):
    """A turn that reached the provider but wrote no reply still gets its chat_done attempt."""
    model.first = "First hello"
    slot = _slot(("user", "hello"))
    state = _fake_state(slot)
    prompt_handed_off(slot)
    await chat_title._maybe_auto_title(state, slot, on_send=True)
    assert model.calls == []
    await chat_title.title_then_refresh(state, slot)
    assert model.kinds() == ["first"]
    assert slot._titled is True and slot.title == "First hello"


@pytest.mark.asyncio
async def test_a_greeting_whose_turn_never_reached_the_engine_is_sent(model):
    """Refused, failed to start or stopped before its handoff: no chat_done attempt follows."""
    model.first = "First hello"
    slot = _slot(("user", "hello"))
    await chat_title._maybe_auto_title(_fake_state(slot), slot, on_send=True)
    assert model.kinds() == ["first"]
    assert slot._titled is True and slot.title == "First hello"


@pytest.mark.asyncio
async def test_the_retry_path_never_skips_a_greeting(model):
    slot = _slot(("user", "hi"))
    await chat_title._maybe_auto_title(_fake_state(slot), slot)
    assert model.kinds() == ["first"]


@pytest.mark.asyncio
@pytest.mark.parametrize("opener", ["hi", "Good morning!", "你好", "こんにちは", "안녕하세요"])
async def test_a_greeting_waits_for_the_reply(model, opener):
    slot = _slot(("user", opener))
    prompt_handed_off(slot)
    await chat_title._maybe_auto_title(_fake_state(slot), slot, on_send=True)
    assert model.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opener",
    [
        "kubernetes",
        "/prepare-pr",
        "src/kiro_crew/dashboard/chat_title.py",
        "github.com/kirodotdev/KiroCrew",
        "kirodotdev/KiroCrew",
        "https://example.com",
        "www.example.com",
        "README.md",
        "NullPointerException",
        "fix-login-timeout-in-the-auth-service",
        "Datenschutzgrundverordnung",
        "로그인시간초과수정",
        "登录",
        "重构",
        "修复会话标题",
        "#123",
        "V2371928461",
        "fix CI",
        "continue",
    ],
)
async def test_an_opener_that_is_no_greeting_is_asked_about_at_once(model, opener):
    """One word can state a topic, so its name lands during the first turn.

    Mutation: hold back every one-word opener -- red on each of these but "fix CI".
    """
    slot = _slot(("user", opener))
    prompt_handed_off(slot)
    await chat_title._maybe_auto_title(_fake_state(slot), slot, on_send=True)
    assert model.kinds() == ["first"]


def test_a_greeting_sent_with_a_file_is_not_small_talk():
    row = {
        "role": "user",
        "content": "hi [attached_file 1] /work/q3-report.pdf",
        "meta": {"files": ["/work/q3-report.pdf"]},
    }
    assert _only_small_talk([{"role": "user", "content": "hi"}]) is True
    assert _only_small_talk([row]) is False
