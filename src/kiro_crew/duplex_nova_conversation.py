"""Amazon Nova 2.5 Sonic as a model that talks with the person by itself and calls tools.

The conversation side of ``duplex_nova``: the same confirmation of the owner, the same account
check and the same stream, with another model. Nova 2 is not used for it: given tools it answered
a permission by itself. Core gives the instructions and the tools and does what they ask
(``dashboard.live_voice``); nothing here acts.

What is this model's own stays in this file. It hears Chinese and writes it, and has no sound for
it, so it gets one more tool, ``say``: text of it, and any Chinese it speaks, goes to core as
words with no sound. An answer in the other language than the person's last sentence is asked for
once more in theirs. In a Chinese turn it also speaks an English remark about its own state, which
is not told. No sound, no word and no text of the service is logged.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any, AsyncIterator, Mapping, Sequence

from kiro_crew import aws_consent
from kiro_crew.duplex_nova import _RATE, NovaSession, Refused, _Stream
from kiro_crew.platform.context import redact_via_context
from kiro_crew.platform.interfaces import DUPLEX_NOT_READY, Ended, Transcript
from kiro_crew.platform.interfaces_conversation import (
    ConversationEvent,
    ConversationSetup,
    ConversationTool,
    OwnSpeech,
    OwnSpeechEnd,
    Speaking,
    ToolCall,
)

MODEL = "amazon.nova-2-5-sonic"
#: How far apart the parts of one wish come. Later words are another, also when nothing was said.
PART_SECS = 4.0

_SAY = ConversationTool(
    "say",
    "Speaks a Chinese text to the person. The only way to answer in Chinese.",
    {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "The Chinese answer, one short sentence."}
        },
        "required": ["text"],
    },
)
#: Ahead of core's instructions: at their end the model followed it less often.
_FIRST_RULE = """THE FIRST RULE. Look at the person's last sentence. Is there Chinese in it? Then \
your answer is Chinese and goes through the tool say, always: small talk, explanations, "done", \
"stopped", "I don't know". Speak no word yourself, not in English either. Is it all English? Then \
speak English yourself, without the tool. An [event] is told in the language of the person's last \
sentence.

"""
#: How a remark of the model to itself begins, and what it was measured to say for silence, in
#: Chinese turns alone. In English either word can be an answer.
_REMARKS = ("[note]", "[event]", "[check]", "<", "\\", "{", "[{")
_NOTHINGS = frozenset({"empty", "ignore"})
_IN_CHINESE = "[event] Say this in Chinese, with the tool say: "
_IN_ENGLISH = (
    "[event] The person did not speak Chinese. Say this in the language of their last sentence, "
    "yourself, without the tool say: "
)
#: Words of a wish whose answer can be Chinese although it has none itself.
_ABOUT_CHINESE = ("chinese", "mandarin", "cantonese", "japanese", "translat")
#: Fewer words with no Chinese in them, as "OK", tell no language in a talk that had Chinese.
_SURE_WORDS = 3


def _signs(text: str) -> int:
    """How many Chinese signs are in *text*."""
    return sum("\u4e00" <= ch <= "\u9fff" for ch in text)


def _chinese(text: str) -> bool:
    return _signs(text) > 0


def _speaks_chinese(text: str) -> bool:
    """Whether *text* is Chinese, and not another sentence with a Chinese name in it."""
    first = next((ch for ch in text if ch.isalnum()), "")
    others = [word for word in text.split() if not _chinese(word)]
    return _chinese(first) and len(others) <= _signs(text)


class NovaConversation(NovaSession):
    """See :class:`~kiro_crew.platform.interfaces_conversation.ConversationSession`."""

    _lasts_secs = 480

    def __init__(self, setup: ConversationSetup) -> None:
        super().__init__()
        self._setup = setup
        #: The confirmation that what was said before belongs to, when there is one.
        self._only_under: "aws_consent.Grant | None" = None
        #: Its own voice counts in this turn: no ``say`` was used in it.
        self._own_voice = True
        #: The sound that comes now belongs to a sentence that was told.
        self._heard = False
        #: The sentences told in this turn. After a tool it can say one a second time.
        self._told_now: set[str] = set()
        #: The person's last wish and whether it was Chinese; whether any of theirs was. An answer
        #: in the other language was asked for again.
        self._wish, self._to_chinese, self._asked_again = "", False, False
        self._knows_chinese = any(who == "user" and _chinese(one) for who, one in setup.history)
        #: Something was said since their last words, so the next ones are another wish.
        self._answered, self._heard_at = True, 0.0
        #: What the model is told of that answer, until it was sent.
        self._again = ""

    def only_under(self, grant: "aws_consent.Grant | None") -> None:
        """Start under *grant* alone: what was said to one account goes to no other."""
        self._only_under = grant

    def _dial(self, region: str, keys: Any) -> _Stream:
        if self._only_under is not None and self._grant != self._only_under:
            raise Refused(DUPLEX_NOT_READY)
        return _Stream(region, keys, MODEL)

    async def _begin(self) -> None:
        tools = [
            {
                "name": tool.name,
                "description": tool.description,
                "inputSchema": {"json": json.dumps(dict(tool.schema))},
            }
            for tool in (*self._setup.tools, _SAY)
        ]
        history = [(role.upper(), text) for role, text in self._setup.history]
        await self._set_up(_FIRST_RULE + self._setup.instructions, tools, history)

    async def tell(self, text: str) -> None:
        self._new_turn()
        await self._message(text)

    async def _message(self, text: str) -> None:
        plain = {"mediaType": "text/plain"}
        await self._text("TEXT", "USER", text, True, textInputConfiguration=plain)

    async def tool_results(self, results: "Sequence[tuple[str, Mapping[str, Any]]]") -> None:
        for call_id, answer in results:
            config = {
                "toolUseId": call_id,
                "type": "TEXT",
                "textInputConfiguration": {"mediaType": "text/plain"},
            }
            content = json.dumps(dict(answer), ensure_ascii=False)
            await self._text("TOOL", "TOOL", content, False, toolResultInputConfiguration=config)

    def _new_turn(self) -> None:
        self._own_voice = True
        self._asked_again = False
        self._told_now.clear()

    async def events(self) -> "AsyncIterator[ConversationEvent]":  # type: ignore[override]
        assert self._stream is not None
        roles: dict[str, tuple[str, str]] = {}
        try:
            async for event in self._stream.receive():
                kind = next(iter(event), "")
                for told in self._means(kind, event.get(kind) or {}, roles):
                    yield told
                if self._again:
                    again, self._again = redact_via_context(self._again), ""
                    await self._message(again)
            yield Ended("ended")
        except Refused:
            yield Ended("failed")

    def _means(
        self, kind: str, body: "dict[str, Any]", roles: "dict[str, tuple[str, str]]"
    ) -> "list[ConversationEvent]":
        """What an event of the service means to core. *roles* as in ``NovaSession._told``."""
        part = body.get("contentId", "")
        if kind in ("userSpeechStart", "userSpeechEnd"):
            return [Speaking(kind == "userSpeechStart")]
        if kind == "contentStart":
            more = json.loads(body.get("additionalModelFields") or "{}")
            roles[part] = body.get("role", ""), more.get("generationStage", "")
        elif kind == "textOutput":
            role, stage = roles.get(part, ("", ""))
            if role == "USER":
                self._new_turn()
                # One wish can come in parts, the last of them an app's English name.
                now, words = asyncio.get_running_loop().time(), body.get("content", "")
                goes_on = not self._answered and now - self._heard_at < PART_SECS
                self._wish = f"{self._wish} {words}" if goes_on else words
                self._heard_at, self._answered = now, False
                self._to_chinese = _chinese(self._wish)
                self._knows_chinese |= self._to_chinese
                return [Transcript(words, True)]
            if role == "ASSISTANT" and stage == "SPECULATIVE":
                return self._speaks(body.get("content", ""), own_voice=True)
        elif kind == "audioOutput":
            if self._heard:
                return [OwnSpeech("", base64.b64decode(body["content"]), _RATE)]
        elif kind == "toolUse":
            return self._calls(body)
        elif kind == "contentEnd":
            roles.pop(part, None)
            stopped = body.get("stopReason") == "INTERRUPTED"
            if stopped or (body.get("type") == "AUDIO" and self._heard):
                self._heard = False
                return [OwnSpeechEnd("interrupted" if stopped else "done")]
        return []

    def _speaks(self, text: str, *, own_voice: bool) -> "list[ConversationEvent]":
        """A sentence it says itself (*own_voice*), or has read with ``say``."""
        self._heard = False
        text = text.strip()
        plain = text.rstrip(".").casefold()
        remark = not text or (own_voice and text.startswith(_REMARKS))
        remark = remark or (self._to_chinese and plain in _NOTHINGS)
        if remark or text in self._told_now or (own_voice and not self._own_voice):
            return []
        wrong = ""
        if self._to_chinese:
            wrong = _IN_CHINESE if own_voice and not _chinese(text) else ""
        elif _speaks_chinese(text) and self._is_other():
            wrong = _IN_ENGLISH
        if wrong and not self._asked_again:
            # Once: what it says then is told, whatever the language.
            self._asked_again, self._again, self._own_voice = True, f"{wrong}{text}", True
            return []
        self._told_now.add(text)
        self._answered = True
        silent = not own_voice or _chinese(text)
        self._heard = not silent
        return [OwnSpeech(text, b"", 0 if silent else _RATE)]

    def _is_other(self) -> bool:
        """Whether their last wish is for sure in another language than Chinese."""
        said = self._wish.casefold()
        about = any(word in said for word in _ABOUT_CHINESE)
        return not about and (
            len(said.split()) >= _SURE_WORDS or bool(said and not self._knows_chinese)
        )

    def _calls(self, body: "dict[str, Any]") -> "list[ConversationEvent]":
        call_id, name = str(body.get("toolUseId", "")), str(body.get("toolName", ""))
        try:
            arguments = json.loads(body.get("content") or "{}")
        except ValueError:
            arguments = None
        arguments = arguments if isinstance(arguments, dict) else {}
        if name != _SAY.name:
            return [ToolCall(call_id, name, arguments)]
        # It gets no answer: an answer gives the model another turn, in which it speaks of its
        # own state or calls a tool to say nothing, again and again.
        self._own_voice = False
        told = self._speaks(str(arguments.get("text", "")), own_voice=False)
        return [OwnSpeech("", tool=_SAY.name), *told]


__all__ = ["MODEL", "NovaConversation"]
