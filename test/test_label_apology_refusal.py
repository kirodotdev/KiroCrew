"""An apology followed by an English refusal is not stored as a label.

``label_guard.looks_like_prose`` reads the apology a model opens a refusal
with ("I'm sorry", "I am sorry", "I apologize", "My apologies") as a refusal
when a first-person refusal follows it, past any commas, sentence terminators,
dashes and a "but" ("I'm sorry, but I can't open that link", "I'm sorry I
can't open links"). The session summary runs the guard without the
sentence-shape signals, so this is its only English signal for such a reply: a
refusal it misses is returned AND cached as the chat's summary until the
transcript changes. On the title paths a refusal with no final period has a
name's shape and would become the chat's name. A name that quotes the phrase
with no first-person refusal right after it ("I'm Sorry", "My apologies email
template", "I'm Sorry I Haven't a Clue") is stored as main stores it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.chat_title import _validate_title_reply
from kiro_crew.dashboard.handlers.sessions_parts import summaries
from kiro_crew.history import ConversationLog
from kiro_crew.label_guard import looks_like_prose
from kiro_crew.messaging.auto_title import clean_title

_REFUSALS = [
    pytest.param("I'm sorry, but I can't access the link you shared.", id="im-sorry"),
    pytest.param("I’m sorry, but I can’t open that link.", id="im-sorry-curly"),
    pytest.param("I am sorry, but I cannot open external URLs.", id="i-am-sorry"),
    pytest.param("I apologize, but I cannot browse external links.", id="i-apologize"),
    pytest.param("I apologise, but I cannot open external links.", id="i-apologise"),
    pytest.param("My apologies, I can't open that URL", id="my-apologies"),
    pytest.param("Im sorry, I can't open links.", id="im-sorry-no-apostrophe"),
    pytest.param("I'm sorry I can't open the link you shared", id="im-sorry-then-refusal"),
    pytest.param("I'm sorry. I can't open the link you shared.", id="im-sorry-stop"),
]


async def _summarize(tmp_path, monkeypatch, reply: str) -> tuple[str, str | None]:
    """Run ``_summarize_one`` on a chat with a pasted link whose model reply is *reply*."""
    log = ConversationLog(base_dir=tmp_path)
    log.append("chat", "user", "what does https://example.com/spec say about the login bug")
    log.append("chat", "assistant", "fixed the handler")

    async def _reply(*_args, **_kwargs):
        return reply

    monkeypatch.setattr(summaries, "run_bg_oneliner", _reply)
    state = SimpleNamespace(conversation_log=log, sessions=SimpleNamespace())
    out = await summaries._summarize_one(state, "chat")
    return out, log.get_cached_summary("chat")


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", _REFUSALS)
async def test_apology_refusal_is_not_served_or_cached_as_summary(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == ("", None)


@pytest.mark.parametrize(
    "reply",
    [
        pytest.param("I'm sorry, I can't open links", id="im-sorry"),
        pytest.param("I’m sorry I can’t open links", id="im-sorry-curly"),
        pytest.param("Im sorry I cant open links", id="im-sorry-no-apostrophe"),
        pytest.param("I am sorry I cannot open that", id="i-am-sorry"),
        pytest.param("I apologize but I cannot open that", id="i-apologize"),
        pytest.param("I apologise but I cannot open that", id="i-apologise"),
        pytest.param("My apologies, I can't open that URL", id="my-apologies"),
        pytest.param("I'm sorry — I can't open that link", id="em-dash-then-refusal"),
        pytest.param("My apologies – I cannot open links", id="en-dash-then-refusal"),
        pytest.param("I am sorry - I am unable to open links", id="hyphen-then-refusal"),
    ],
)
def test_period_less_apology_refusal_is_not_a_title(reply):
    assert looks_like_prose(reply)
    assert _validate_title_reply(reply) == ""
    assert clean_title(reply) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "Fixing the login handler bug after the spec link was shared",
        "My apologies email template drafted for a late delivery",
        "I'm Sorry I Haven't a Clue episode list put together",
        "I'm Sorry, Ms. Jackson lyrics explained line by line",
    ],
)
async def test_a_real_summary_is_still_stored(tmp_path, monkeypatch, reply):
    assert await _summarize(tmp_path, monkeypatch, reply) == (reply, reply)


@pytest.mark.parametrize(
    "title",
    [
        "Fix login bug",
        "Sorrento trip planning",
        "Apology email draft",
        "Imsorry app launch",
        "My apologies email template",
        "I apologize letter draft",
        "I apologise card wording",
        "I'm Sorry lyrics translation",
        "I’m sorry note for school",
        "Im sorry meme ideas",
        "I am sorry song chords",
        "I'm Sorry I Haven't a Clue",
        "My apologies to the client email",
        "I'm sorry for being late text",
        "I'm Sorry (Brenda Lee song)",
        "I'm Sorry - Wikipedia",
        "I'm sorry 😢 sticker pack",
        "I'm Sorry My Love song",
        "I'm Sorry",
        "I'm Sorry!",
        "I'm Sorry, Dave meme",
        "I'm Sorry - Here's Why",
        "I'm Sorry — Unfortunately Yours",
        "I'm Sorry I Need You",
        "I'm Sorry Sorry Not Sorry",
    ],
)
def test_a_real_title_is_still_stored(title):
    assert not looks_like_prose(title)
    assert _validate_title_reply(title) == title
    assert clean_title(title) == title


@pytest.mark.parametrize(
    ("title", "stored"),
    [
        ('"I\'m Sorry" lyrics translation', "I'm Sorry\" lyrics translation"),
        ("“I’m Sorry” song meaning", "I’m Sorry” song meaning"),
        ("I'm Sorry.", "I'm Sorry"),
    ],
)
def test_a_name_the_cleaners_trim_is_stored_as_main_stores_it(title, stored):
    # The cleaners strip the opening quote and the final period, so the guard
    # reads what is left: the closing quote or nothing after the phrase.
    assert _validate_title_reply(title) == stored
    assert clean_title(title) == stored
