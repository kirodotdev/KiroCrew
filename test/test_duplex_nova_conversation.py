"""Amazon Nova 2.5 Sonic as a model that converses: what it is told, and what it says to core.

The service is the fake one of ``test_duplex_nova``, behind the same seam.
"""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from typing import Any

import pytest
from test_duplex_nova import (  # noqa: F401
    PCM,
    VOICE,
    _confirmed,
    _own_consent_file,
    _Service,
    account,
)

from kiro_crew import aws_consent, duplex_nova, duplex_nova_conversation
from kiro_crew.duplex_nova_conversation import MODEL, NovaConversation
from kiro_crew.platform.interfaces import DUPLEX_NO_PERMISSION, DUPLEX_NOT_READY, Ended, Transcript
from kiro_crew.platform.interfaces_conversation import (
    ConversationSetup,
    ConversationTool,
    OwnSpeech,
    OwnSpeechEnd,
    Speaking,
    ToolCall,
)
from kiro_crew.testing.synthetic_credentials import SAMPLE_SLACK_BOT_TOKEN

pytestmark = pytest.mark.usefixtures("account")
TOOL = ConversationTool("create_task", "Starts work.", {"type": "object", "properties": {}})
SETUP = ConversationSetup("Be brief.", (TOOL,), (("user", "Hi."), ("assistant", "Hello.")))


async def _opened(monkeypatch: pytest.MonkeyPatch, setup: ConversationSetup = SETUP) -> Any:
    fake, models = _Service(), []

    def dial(region: str, keys: Any, model: str) -> _Service:
        models.append(model)
        return fake(region, keys)

    monkeypatch.setattr(duplex_nova_conversation, "_Stream", dial)
    _confirmed()
    session = NovaConversation(setup)
    assert await session.start() is None
    assert models == [MODEL]
    return session, fake


async def _told(session: NovaConversation, service: _Service) -> list[Any]:
    service.queue.put_nowait(None)
    return [event async for event in session.events()]


def _says(service: _Service, words: str, *, stop: str = "END_TURN") -> None:
    service.reads(words, pieces=1, stop=stop)


@pytest.mark.asyncio
async def test_it_starts_with_the_instructions_the_tools_and_what_was_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, service = await _opened(monkeypatch)
    ((prompt,),) = [service.asked("promptStart")]
    tools = [t["toolSpec"]["name"] for t in prompt["toolConfiguration"]["tools"]]
    assert tools == ["create_task", "say"]
    roles = [b["role"] for b in service.asked("contentStart")]
    assert roles == ["SYSTEM", "USER", "ASSISTANT", "USER"]
    texts = [b["content"] for b in service.asked("textInput")]
    assert texts[0].endswith("Be brief.") and texts[1:] == ["Hi.", "Hello."]
    await session.close()
    assert service.closed == 1


@pytest.mark.asyncio
async def test_a_turn_with_a_call_and_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    service.tell("userSpeechStart")
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="fix the link")
    service.tell("userSpeechEnd")
    service.tell("toolUse", toolUseId="t1", toolName="create_task", content='{"instruction": "x"}')
    service.tell("toolUse", toolUseId="t2", toolName="create_task", content="not json")
    _says(service, "It has started.")
    _says(service, "It has started.")  # after a tool it can say a sentence twice
    assert await _told(session, service) == [
        Speaking(True),
        Transcript("fix the link", True),
        Speaking(False),
        ToolCall("t1", "create_task", {"instruction": "x"}),
        ToolCall("t2", "create_task", {}),
        OwnSpeech("It has started.", b"", 24000),
        OwnSpeech("", PCM, 24000),
        OwnSpeechEnd("done"),
        Ended("ended"),
    ]
    await session.tool_results([("t1", {"state": "started"}), ("t2", {"error": "no"})])
    answers = [(b["toolUseId"]) for b in _tool_answers(service)]
    assert answers == ["t1", "t2"]


def _tool_answers(service: _Service) -> list[dict[str, Any]]:
    starts = service.asked("contentStart")
    return [b["toolResultInputConfiguration"] for b in starts if b["type"] == "TOOL"]


@pytest.mark.asyncio
async def test_chinese_is_words_with_no_sound_and_no_remark_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It writes Chinese with ``say`` and then speaks an English remark about its own state."""
    session, service = await _opened(monkeypatch)
    service.tell("toolUse", toolUseId="s1", toolName="say", content='{"text": "已经开始了。"}')
    _says(service, "[note] Task 4 started.")
    _says(service, "User was told.")
    call = OwnSpeech("", tool="say")  # core writes its line in the security log
    assert await _told(session, service) == [call, OwnSpeech("已经开始了。"), Ended("ended")]
    assert service.asked("toolResult") == [], "an answer would give it another turn"


@pytest.mark.asyncio
async def test_an_english_answer_to_chinese_is_asked_for_once_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, service = await _opened(monkeypatch)
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="早上好")
    _says(service, f"Good morning {SAMPLE_SLACK_BOT_TOKEN}.")
    _says(service, "Good morning to you.")  # the second time it is told, whatever it is
    told = [e for e in await _told(session, service) if isinstance(e, OwnSpeech) and e.text]
    assert told == [OwnSpeech("Good morning to you.", b"", 24000)]
    asked = service.asked("textInput")[-1]["content"]
    assert asked.startswith("[event] Say this in Chinese, with the tool say: Good morning ")
    assert SAMPLE_SLACK_BOT_TOKEN not in asked


@pytest.mark.asyncio
async def test_a_new_turn_has_its_own_voice_again(monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    service.tell("toolUse", toolUseId="s1", toolName="say", content='{"text": "好的。"}')
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="thank you")
    _says(service, "You are welcome.")
    told = await _told(session, service)
    assert OwnSpeech("You are welcome.", b"", 24000) in told


@pytest.mark.asyncio
@pytest.mark.parametrize("remark", ["empty", "Ignore.", "[note] Waiting.", "<thought>", "\\n"])
async def test_a_remark_to_itself_is_not_told(remark: str, monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="早上好")
    _says(service, remark)
    told = await _told(session, service)
    assert told == [Transcript("早上好", True), Ended("ended")]
    assert service.asked("textInput")[-1]["content"] != remark


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["Empty.", "None.", "Nothing."])
async def test_a_short_english_answer_is_told(answer: str, monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    _says(service, answer)
    assert (await _told(session, service))[0] == OwnSpeech(answer, b"", 24000)


@pytest.mark.asyncio
async def test_an_interruption_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    _says(service, "A long story.", stop="INTERRUPTED")
    assert (await _told(session, service))[-2] == OwnSpeechEnd("interrupted")


@pytest.mark.asyncio
async def test_an_error_of_the_service_is_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    service.queue.put_nowait(duplex_nova.Refused("x"))
    assert await _told(session, service) == [Ended("failed")]


@pytest.mark.asyncio
async def test_a_text_of_cores_goes_as_a_message_and_sound_as_sound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, service = await _opened(monkeypatch)
    await session.tell("[event] task 1 is finished.")
    assert service.asked("textInput")[-1]["content"] == "[event] task 1 is finished."
    assert service.asked("contentStart")[-1]["interactive"] is True
    assert await session.send_audio(PCM)
    assert base64.b64decode(service.asked("audioInput")[-1]["content"]) == PCM


@pytest.mark.asyncio
async def test_a_refused_key_is_one_fixed_word(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Service()
    fake.answer = type(fake.answer)()
    fake.answer.set_result(DUPLEX_NO_PERMISSION)
    monkeypatch.setattr(duplex_nova_conversation, "_Stream", lambda r, k, _m: fake(r, k))
    _confirmed()
    assert await NovaConversation(SETUP).start() == DUPLEX_NO_PERMISSION


@pytest.mark.asyncio
async def test_what_was_said_under_one_confirmation_goes_to_no_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(duplex_nova_conversation, "_Stream", lambda *_a: pytest.fail("dialed"))
    _confirmed()
    session = NovaConversation(SETUP)
    session.only_under(replace(aws_consent.read_grant(VOICE), account="999999999999"))
    assert await session.start() == DUPLEX_NOT_READY


@pytest.mark.asyncio
async def test_without_the_owners_confirmation_nothing_is_dialed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(duplex_nova_conversation, "_Stream", lambda *_a: pytest.fail("dialed"))
    assert await NovaConversation(SETUP).start() == DUPLEX_NOT_READY


@pytest.mark.asyncio
async def test_a_chinese_wish_that_ends_with_an_english_name_is_answered_in_chinese(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session, service = await _opened(monkeypatch)
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="帮我打开")
    service.part("v", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="v", content="Visual Studio Code")
    _says(service, "It has started.")
    service.tell("toolUse", toolUseId="s", toolName="say", content='{"text": "已经开始了。"}')
    service.part("w", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="w", content="thank you")
    _says(service, "You are welcome.")
    told = [e.text for e in await _told(session, service) if isinstance(e, OwnSpeech) and e.text]
    assert told == ["已经开始了。", "You are welcome."], "and the next wish has its own language"


@pytest.mark.asyncio
async def test_a_chinese_word_nobody_answered_does_not_make_the_next_wish_chinese(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(duplex_nova_conversation, "PART_SECS", 0)
    session, service = await _opened(monkeypatch)
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content="安静")
    service.part("v", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="v", content="what time is it")
    _says(service, "I do not know.")
    told = [e.text for e in await _told(session, service) if isinstance(e, OwnSpeech) and e.text]
    assert told == ["I do not know."]


@pytest.mark.asyncio
async def test_what_it_has_read_can_begin_with_a_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    answer = json.dumps({"text": "<br> 是换行标签。"}, ensure_ascii=False)
    service.tell("toolUse", toolUseId="s", toolName="say", content=answer)
    assert OwnSpeech("<br> 是换行标签。", b"", 0) in await _told(session, service)


def _hears(service: _Service, words: str) -> None:
    service.part("u", "USER", "TEXT", "FINAL")
    service.tell("textOutput", contentId="u", content=words)


def _reads(service: _Service, words: str) -> None:
    """It answers in Chinese, with its tool for that."""
    content = json.dumps({"text": words}, ensure_ascii=False)
    service.tell("toolUse", toolUseId="s", toolName="say", content=content)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "before, heard, answer, asked",
    [
        ("", "add two at the end", "好了。", True),
        ("把它写上", "add two at the end", "好了。", True),
        ("", "thanks", "不客气。", True),
        ("把它写上", "OK", "好的。", False),  # nobody can tell which language that is
        ("", "how do you say thanks in Chinese", "谢谢。", False),
        ("", "translate good morning", "早上好。", False),
        ("", "open the chat app", "微信 is open now.", False),
        ("", "add two at the end", "已打开 Visual Studio Code。", True),
        ("", "在最后加上 two", "好了。", False),
    ],
)
async def test_a_chinese_answer_to_another_language_is_asked_for_once_more(
    monkeypatch: pytest.MonkeyPatch, before: str, heard: str, answer: str, asked: bool
) -> None:
    session, service = await _opened(monkeypatch)
    if before:
        _hears(service, before)
        _reads(service, "写上了。")
    _hears(service, heard)
    _reads(service, answer)
    _says(service, "It is added.")
    told = [e.text for e in await _told(session, service) if isinstance(e, OwnSpeech) and e.text]
    assert told == ["写上了。"] * bool(before) + (["It is added."] if asked else [answer])
    texts = [b["content"] for b in service.asked("textInput")]
    assert [text for text in texts if answer in text and "[event]" in text] == [
        text for text in texts[3:] if asked
    ]


@pytest.mark.asyncio
async def test_a_second_answer_in_chinese_is_told_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    session, service = await _opened(monkeypatch)
    _hears(service, "add two at the end")
    _reads(service, "好了。")
    _reads(service, "加上了。")
    told = [e.text for e in await _told(session, service) if isinstance(e, OwnSpeech) and e.text]
    assert told == ["加上了。"]
