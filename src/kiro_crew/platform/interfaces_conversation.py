"""The contract of a voice provider whose model talks with the person by itself.

Apart from ``interfaces_runtime``, whose names every MCP server loads as it starts: only the live
voice and a provider that offers this need these.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping, Optional, Protocol, Sequence, Tuple, Union

from kiro_crew.platform.interfaces import DuplexProvider, Ended, Transcript


@dataclass(frozen=True)
class ConversationTool:
    """One tool the model of a conversation may call. ``schema`` is a JSON Schema object."""

    name: str
    description: str
    schema: Mapping[str, Any]


@dataclass(frozen=True)
class ConversationSetup:
    """What a conversation starts with. ``history`` is what was said before, oldest first, as
    ``("user" | "assistant", text)``, the person's words first. All of it is already redacted."""

    instructions: str
    tools: Tuple[ConversationTool, ...]
    history: Tuple[Tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Speaking:
    """The person began to speak, or stopped. It may come some tenths of a second late."""

    on: bool


@dataclass(frozen=True)
class ToolCall:
    """The model calls one of the setup's tools. Core answers with ``tool_results``."""

    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class OwnSpeech:
    """What the model says by itself. ``text``, on the first piece of a sentence alone and
    before its sound, is all the words about to be heard. A piece with a ``sample_rate`` of 0
    has no sound and none follows: the model cannot speak that language. ``tool`` names a tool
    of the provider's own that was called for it, so that core logs the call."""

    text: str
    pcm16: bytes = b""
    sample_rate: int = 0
    tool: str = ""


@dataclass(frozen=True)
class OwnSpeechEnd:
    """A piece of the model's own speech is over: ``done``, or ``interrupted`` by the person."""

    reason: str = "done"


ConversationEvent = Union[Transcript, Speaking, ToolCall, OwnSpeech, OwnSpeechEnd, Ended]


class ConversationSession(Protocol):
    """One session with a model that hears the person, answers by itself and calls tools.
    Core opens a new one, with the history, before the service ends it."""

    async def start(self) -> Optional[str]:
        """As :meth:`DuplexSession.start`."""

    async def send_audio(self, pcm16_16k: bytes) -> bool:
        """The microphone, 16 kHz mono. Sound can come faster than it was spoken: core plays a
        sentence again to a new session. False once the session takes no more."""

    async def tell(self, text: str) -> None:
        """A text from core, never the person's words. The model may answer it aloud."""

    async def tool_results(self, results: "Sequence[Tuple[str, Mapping[str, Any]]]") -> None:
        """The answers of calls that came together, as ``(call_id, answer)``."""

    def events(self) -> AsyncIterator[ConversationEvent]: ...

    async def close(self) -> None: ...


class ConversingProvider(DuplexProvider, Protocol):
    """A :class:`DuplexProvider` that can also talk with the person by itself.

    The three members are optional on a duplex provider: core reads ``converses`` first, and
    one without it is never asked. WIRED: the desktop agent's voice socket
    (``dashboard.live_voice``), only after the owner chose this mode beside the provider.
    """

    converses: bool
    #: How long the service keeps one session, in seconds.
    conversation_secs: float

    def open_conversation(self, setup: ConversationSetup) -> ConversationSession: ...


__all__ = [
    "ConversationEvent",
    "ConversationSession",
    "ConversationSetup",
    "ConversationTool",
    "ConversingProvider",
    "OwnSpeech",
    "OwnSpeechEnd",
    "Speaking",
    "ToolCall",
]
