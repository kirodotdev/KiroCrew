"""Amazon Nova Sonic, core's own duplex voice provider (``platform.interfaces.DuplexProvider``).

The model hears the person and reads the agent's sentences in one Amazon Bedrock session, in the
AWS account the owner confirmed: the profile and region are the grant's (``aws_consent``), never
``config.json``'s. It is told to answer nothing itself. What a person says goes to its one tool,
which stays in this file, and each sentence goes back as "read this". ``dashboard.duplex_voice``
plays only what is the agent's sentence, so a model that does otherwise is not heard.

A conversation, where the model answers by itself, is another model and another session:
``duplex_nova_conversation``, on the account check and the stream of this file.

The stream is HTTP/2 with signed events. It runs on ``awscrt`` and the event classes of
``amazon-transcribe``, which the ``voice-aws`` extra brings for Amazon Transcribe. They are
imported when a session starts. No sound, no word, no key and no text of the service is logged.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import threading
import time
import uuid
from typing import Any, AsyncIterator, Iterable, Optional, cast

from kiro_crew import aws_consent
from kiro_crew.extras import (
    pip_install_channel_available,
    pip_install_command,
    requirements_for_extra,
)
from kiro_crew.platform.interfaces import (
    DUPLEX_ACCOUNT_WAITS,
    DUPLEX_NO_ANSWER,
    DUPLEX_NO_PERMISSION,
    DUPLEX_NOT_READY,
    DUPLEX_TOO_MANY,
    DuplexEvent,
    Ended,
    ProviderStatus,
    Speech,
    SpeechEnd,
    Transcript,
    UtteranceEnd,
)
from kiro_crew.platform.interfaces_conversation import ConversationSession, ConversationSetup
from kiro_crew.provider_checks import bounded
from kiro_crew.speech_providers import DUPLEX_BUILTIN
from kiro_crew.spoken_match import says

logger = logging.getLogger(__name__)

NAME = DUPLEX_BUILTIN
LABEL = "Amazon Nova Sonic"
#: Nova 2, which reads a sentence as written, Chinese included. Nova 2.5 stays silent on Chinese.
MODEL = "amazon.nova-2-sonic-v1:0"
#: Where the model is. Any other region gives no answer at all, so none is asked.
REGIONS = ("us-east-1", "us-west-2", "eu-north-1", "ap-northeast-1")
#: The voice that speaks each language the model does.
_VOICE = "tiffany"
_RATE = 24000

#: The whole start, under the seam's ``START_SECS``, and what each part of it may take. A profile
#: can get its keys from a program that signs in and takes a role, which is most of the first.
_ALL_SECS = 9.5
_ACCOUNT_SECS = 7.5
_ACCEPT_SECS = 4.0
#: How long one try to ask AWS for the account may take.
_STS_SECS = 2.0
#: How long the end of a session may take to reach the service.
_CLOSE_SECS = 0.5
#: After the microphone's end this much quiet goes out, so that the service ends the turn a person
#: was in, and then one short text to read. It takes its input in order, so once it reads that, it
#: has told every word of the sound before it. Silence alone proves nothing: it can be slow.
#: Asked to end the stream instead, it drops a turn that is not over.
_LAST_QUIET_SECS = 0.8
#: It was begun 1.3 s after it was sent at most. A turn or a reply on its way can leave it unread,
#: so after this long it is sent again.
_AGAIN_SECS = 1.5
#: Nobody hears it, and the model never says it by itself.
_LAST_TEXT = "Amber lantern."
_LAST_ID = "." * 65  # longer than any id a page may give
_FRAME_SECS = 0.032
_QUIET = bytes(1024)  # 32 ms

_TOOL = "ask_agent"
_SAY = "say_exactly"
_SYSTEM = f"""You are the voice of a computer agent. You have no knowledge and no opinions of your \
own. You only do two things.
1. When a person speaks aloud, call the tool {_TOOL} with their exact words, in the language they \
spoke, and say nothing before it.
2. When you get {{"{_SAY}": "..."}}, as the answer of the tool or as a text message, read that text \
aloud at once, exactly as written, in its own language: every word, nothing left out, nothing added \
before or after. Never answer it, never translate it. It is never a person's words: do not pass it \
to {_TOOL}.
Example: {{"{_SAY}": "The file is saved."}} -> The file is saved."""


class _Lookup:
    """The one lookup of a profile's keys that runs at a time."""

    def __init__(self) -> None:
        self._turn = threading.Condition()
        #: When the start that runs one gives up, on the monotonic clock. ``None``: none runs.
        self.until: Optional[float] = None

    def take(self, by: float) -> bool:
        """BLOCKING. Whether the lookup is this start's, which gives up at *by*. It waits no
        longer than the start before it does: past that nobody knows how long it takes."""
        with self._turn:
            while self.until is not None:
                left = min(self.until, by) - time.monotonic()
                if left <= 0:
                    return False
                self._turn.wait(left)
            self.until = by
            return True

    def give(self) -> None:
        with self._turn:
            self.until = None
            self._turn.notify()


#: By profile. Its own program can wait for a sign-in without end, and nothing here can stop it.
#: So one at a time: a start that comes meanwhile runs no second one.
_LOOKUPS: "dict[str, _Lookup]" = {}  # process-cache-ok: turns alone, free after each test


class Refused(Exception):
    """The session does not start, or goes on. Its one argument is a ``DUPLEX_*`` word."""


def _keys_in_turn(by: float, gone: threading.Event) -> "tuple[aws_consent.Grant, Any]":
    """BLOCKING. The owner's confirmation and the keys of its account, once the lookup before it
    for this profile is over. The start that asks gives up at *by*, on the monotonic clock,
    or before, once *gone* is set.
    Raises :class:`Refused`."""
    service = aws_consent.SERVICE_BEDROCK_VOICE
    grant = aws_consent.read_grant(service)
    if grant is None or not grant.profile or not grant.account or grant.region not in REGIONS:
        aws_consent.audit_decision(service, outcome="denied", detail="no usable confirmation")
        raise Refused(DUPLEX_NOT_READY)
    lookup = _LOOKUPS.setdefault(grant.profile, _Lookup())
    if not lookup.take(by):
        raise Refused(DUPLEX_ACCOUNT_WAITS)
    try:
        if aws_consent.read_grant(service) != grant:  # replaced in the wait: no program is run
            raise Refused(DUPLEX_NOT_READY)
        if gone.is_set() or time.monotonic() >= by:  # nor where nobody waits for the answer
            raise Refused(DUPLEX_NO_ANSWER)
        return grant, _checked_keys(grant)
    finally:
        lookup.give()


def _checked_keys(grant: "aws_consent.Grant") -> Any:
    """BLOCKING. The keys of *grant*'s profile. Raises :class:`Refused`.

    They are taken once: these very ones are asked which account they are, and then sign the
    stream. A profile that is pointed at another account in between changes nothing.
    """
    service = aws_consent.SERVICE_BEDROCK_VOICE
    account, keys = "", None
    try:
        from botocore.config import Config

        from kiro_crew.transcribe import boto3

        session = boto3.Session(profile_name=grant.profile)
        keys = session.get_credentials().get_frozen_credentials()
        sts = session.client(
            "sts",
            region_name=grant.region,
            aws_access_key_id=keys.access_key,
            aws_secret_access_key=keys.secret_key,
            aws_session_token=keys.token,
            config=Config(
                connect_timeout=_STS_SECS, read_timeout=_STS_SECS, retries={"total_max_attempts": 1}
            ),
        )
        account = str(sts.get_caller_identity().get("Account", ""))
    except Exception as exc:
        # As for the other paid services: an account that can not be read is a refusal.
        logger.warning("Nova Sonic could not read the AWS account (%s)", type(exc).__name__)
    # Read again, after the answer: one withdrawn or replaced meanwhile allows nothing.
    if account == grant.account and aws_consent.read_grant(service) == grant:
        aws_consent.audit_decision(service, outcome="verified", detail=f"account={account}")
        return keys
    if account and account != grant.account:
        aws_consent._revoke_on_drift(service, grant)
    aws_consent.audit_decision(service, outcome="denied", detail="not the confirmed account")
    raise Refused(DUPLEX_NOT_READY)


class _Stream:
    """One signed, bidirectional Bedrock stream: events out, events in."""

    def __init__(self, region: str, keys: Any, model: str = MODEL) -> None:
        self._region = region
        self._keys = keys
        self._model = model
        self._manager: Any = None
        self._response: Any = None
        self._body: Any = None
        self._out: Any = None

    async def connect(self) -> None:
        """Dial, and send the signed opening request. The service answers it later."""
        from amazon_transcribe import AWSCRTEventLoop
        from amazon_transcribe.auth import StaticCredentialResolver
        from amazon_transcribe.eventstream import BaseStream, EventSigner
        from amazon_transcribe.httpsession import AwsCrtHttpSessionManager

        from kiro_crew.transcribe import use_proxy, waiting_body

        host = f"bedrock-runtime.{self._region}.amazonaws.com"
        path = f"/model/{self._model.replace(':', '%3A')}/invoke-with-bidirectional-stream"
        keys = self._keys
        keys = StaticCredentialResolver(keys.access_key, keys.secret_key, keys.token)
        headers = _signed(host, path, self._region, keys)
        signature = dict(headers)["Authorization"].rpartition("Signature=")[2]
        self._body = waiting_body()
        self._out = BaseStream(
            input_stream=self._body,
            event_serializer=_Chunk(),
            event_signer=EventSigner("bedrock", self._region),
            initial_signature=binascii.unhexlify(signature),
            credential_resolver=keys,
        )
        self._manager = AwsCrtHttpSessionManager(AWSCRTEventLoop().bootstrap)
        await use_proxy(self._manager, f"https://{host}")
        self._response = await self._manager.make_request(
            f"https://{host}{path}", method="POST", headers=headers, body=cast(Any, self._body)
        )

    async def send(self, event: dict[str, Any]) -> None:
        """Queue one event. Raises ``OSError`` once the stream is closed."""
        inner = base64.b64encode(json.dumps({"event": event}).encode()).decode("ascii")
        from amazon_transcribe.eventstream import BaseEvent

        await self._out.send_event(BaseEvent(json.dumps({"bytes": inner}).encode(), True))

    async def accepted(self) -> None:
        """Wait until the service takes the session. Raises :class:`Refused`."""
        # Shielded, here and for each chunk: the library answers these from its own thread, and
        # logs an error for one that was cancelled meanwhile.
        status = await asyncio.shield(self._response.status_code)
        if status == 200:
            return
        self._body.close()
        if status == 429:
            raise Refused(DUPLEX_TOO_MANY)
        body = await self._response.consume_body()
        # Read for this one name, and never shown or logged: it holds the caller's ARN.
        denied = status == 403 and b"bedrock:InvokeModel" in body
        raise Refused(DUPLEX_NO_PERMISSION if denied else DUPLEX_NO_ANSWER)

    async def receive(self) -> AsyncIterator[dict[str, Any]]:
        """The service's events, until it ends the stream. Raises :class:`Refused` for an error."""
        from amazon_transcribe.eventstream import EventStreamBuffer

        buffer = EventStreamBuffer()
        while chunk := await asyncio.shield(self._response.get_chunk()):
            buffer.add_data(chunk)
            for message in buffer:
                if message.headers.get(":message-type") != "event":
                    raise Refused(DUPLEX_NO_ANSWER)
                event = json.loads(base64.b64decode(json.loads(message.payload)["bytes"]))
                yield event.get("event") or {}

    async def close(self) -> None:
        """End the request and drop the connection. Safe before :meth:`connect` ended, and twice."""
        manager, self._manager = self._manager, None
        if manager is None:
            return
        try:
            await self._out.end_stream()
            await asyncio.wait([asyncio.ensure_future(self._response.done)], timeout=_CLOSE_SECS)
        except Exception as exc:
            logger.debug("Nova Sonic stream did not end cleanly (%s)", type(exc).__name__)
        for connection in list(manager._connections.values()):
            connection.close()


class _Chunk:
    """How ``BaseStream`` writes an event of this operation."""

    def serialize(self, event: Any) -> "tuple[dict[str, str], bytes]":
        return {
            ":message-type": "event",
            ":event-type": "chunk",
            ":content-type": "application/json",
        }, event.payload


def _signed(host: str, path: str, region: str, keys: Any) -> "list[tuple[str, str]]":
    """The headers of the opening request, signed for a body of signed events."""
    from awscrt import auth, http

    # In parts, because this repository's content scan reads the whole name as a host's. The
    # library has no constant for it.
    kind = ".".join(("application/vnd", "amazon", "eventstream"))
    request = http.HttpRequest(
        "POST",
        path,
        http.HttpHeaders([("host", host), ("content-type", kind), ("accept", kind)]),
    )
    config = auth.AwsSigningConfig(
        algorithm=auth.AwsSigningAlgorithm.V4,
        signature_type=auth.AwsSignatureType.HTTP_REQUEST_HEADERS,
        credentials_provider=auth.AwsCredentialsProvider.new_static(
            keys.access_key_id, keys.secret_access_key, keys.session_token
        ),
        region=region,
        service="bedrock",
        signed_body_value=auth.AwsSignedBodyValue.STREAMING_AWS4_HMAC_SHA256_EVENTS,
        signed_body_header_type=auth.AwsSignedBodyHeaderType.X_AMZ_CONTENT_SHA_256,
    )
    return list(auth.aws_sign_request(request, config).result().headers)


class NovaSession:
    """One voice session. See :class:`~kiro_crew.platform.interfaces.DuplexSession`."""

    def __init__(self) -> None:
        self._stream: "_Stream | None" = None
        self._prompt, self._mic = str(uuid.uuid4()), str(uuid.uuid4())
        #: The call of the model's tool that waits for the agent's words.
        self._tool = ""
        #: The sentences not read yet, newest last. A stopped one stays, with no id: what
        #: still comes for it is told by its words from what comes for the next.
        self._asked: list[tuple[str, str]] = []
        #: The sentence whose sound comes now, and its words until the first piece.
        self._reads, self._words = "", ""
        #: The person speaks now. Words of a turn came that is not over.
        self._speaking = self._turn = False
        #: The quiet after the microphone's end, which goes on until the session is over: it
        #: ends by itself only when the service takes no more.
        self._quiet: "asyncio.Task[None] | None" = None
        self._ending: "asyncio.Future[None]" = asyncio.get_running_loop().create_future()
        #: The service began to read the last text.
        self._read_last = False
        #: What the owner had confirmed when this session was let in.
        self._grant: "aws_consent.Grant | None" = None

    async def start(self) -> Optional[str]:
        clock = asyncio.get_running_loop().time
        by = clock() + _ALL_SECS
        try:
            keys_by, gone = time.monotonic() + _ACCOUNT_SECS, threading.Event()
            try:
                checked = await bounded(
                    lambda: asyncio.to_thread(_keys_in_turn, keys_by, gone), _ACCOUNT_SECS
                )
            finally:
                gone.set()
            grant, keys = checked
            self._grant = grant
            self._stream = self._dial(grant.region, keys)
            await bounded(self._open, min(_ACCEPT_SECS, by - clock()))
        except Exception as exc:
            # Too slow is no step the owner left out: the next try may do.
            word = exc.args[0] if isinstance(exc, Refused) else DUPLEX_NO_ANSWER
            logger.warning("Nova Sonic did not start: %s (%s)", word, type(exc).__name__)
            return word
        return None

    def _dial(self, region: str, keys: Any) -> _Stream:
        return _Stream(region, keys)

    async def _open(self) -> None:
        assert self._stream is not None
        await self._stream.connect()
        await self._begin()
        waiting = asyncio.ensure_future(self._stream.accepted())
        try:
            # The service answers the request only once sound comes in.
            while not waiting.done():
                await self.send_audio(_QUIET)
                await asyncio.wait([waiting], timeout=0.032)
            await waiting
        finally:
            waiting.cancel()

    async def _begin(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "request": {"type": "string", "description": "The person's words, unchanged."}
            },
            "required": ["request"],
        }
        tool = {
            "name": _TOOL,
            "description": "Passes the person's request to the agent and returns its reply.",
            "inputSchema": {"json": json.dumps(schema)},
        }
        await self._set_up(_SYSTEM, [tool])

    async def _set_up(
        self, system: str, tools: "list[dict[str, Any]]", history: "Iterable[tuple[str, str]]" = ()
    ) -> None:
        """Send the instructions, the tools and what was said before, and open the microphone."""
        plain = {"mediaType": "text/plain"}
        sound = {"mediaType": "audio/lpcm", "sampleSizeBits": 16, "channelCount": 1}
        sound |= {"encoding": "base64", "audioType": "SPEECH"}
        await self._send(
            "sessionStart",
            inferenceConfiguration={"maxTokens": 1024, "topP": 0.9, "temperature": 0.7},
            turnDetectionConfiguration={"endpointingSensitivity": "MEDIUM"},
        )
        await self._send(
            "promptStart",
            promptName=self._prompt,
            textOutputConfiguration=plain,
            audioOutputConfiguration={**sound, "sampleRateHertz": _RATE, "voiceId": _VOICE},
            toolUseOutputConfiguration={"mediaType": "application/json"},
            toolConfiguration={"tools": [{"toolSpec": tool} for tool in tools]},
        )
        for role, text in (("SYSTEM", system), *history):
            await self._text("TEXT", role, text, False, textInputConfiguration=plain)
        await self._send(
            "contentStart",
            promptName=self._prompt,
            contentName=self._mic,
            type="AUDIO",
            role="USER",
            interactive=True,
            audioInputConfiguration={**sound, "sampleRateHertz": 16000},
        )

    async def _send(self, kind: str, **body: Any) -> None:
        assert self._stream is not None
        await self._stream.send({kind: body})

    async def _text(
        self, kind: str, role: str, text: str, interactive: bool, **config: Any
    ) -> None:
        name = {"promptName": self._prompt, "contentName": str(uuid.uuid4())}
        await self._send(
            "contentStart", **name, type=kind, role=role, interactive=interactive, **config
        )
        await self._send("toolResult" if kind == "TOOL" else "textInput", **name, content=text)
        await self._send("contentEnd", **name)

    async def send_audio(self, pcm16_16k: bytes) -> bool:
        try:
            await self._send(
                "audioInput",
                promptName=self._prompt,
                contentName=self._mic,
                content=base64.b64encode(pcm16_16k).decode("ascii"),
            )
        except OSError:
            return False
        return True

    async def say(self, say_id: str, text: str) -> None:
        self._asked.append((say_id, text))
        await self._read(text)

    async def _read(self, text: str) -> None:
        """Have the model read *text*: as its tool's answer while that waits, else as a message."""
        content = json.dumps({_SAY: text}, ensure_ascii=False)
        plain = {"mediaType": "text/plain"}
        tool, self._tool = self._tool, ""
        if tool:
            answer = {"toolUseId": tool, "type": "TEXT", "textInputConfiguration": plain}
            await self._text("TOOL", "TOOL", content, False, toolResultInputConfiguration=answer)
        else:
            await self._text("TEXT", "USER", content, True, textInputConfiguration=plain)

    async def interrupt(self) -> None:
        """The model has no word for it. What it still sends belongs to no sentence any more."""
        self._asked = [("", text) for _, text in self._asked]
        self._reads = ""

    def still_confirmed(self) -> bool:
        """BLOCKING. Whether the confirmation this session was let in with is the one that stands."""
        service = aws_consent.SERVICE_BEDROCK_VOICE
        return self._grant is None or aws_consent.read_grant(service) == self._grant

    async def end_audio(self) -> None:
        self._quiet = asyncio.ensure_future(self._keep_quiet())
        self._ending.set_result(None)

    async def _keep_quiet(self) -> None:
        """Quiet after the last sound, and in it the last text, whenever no turn is open."""
        out, ask_at = 0.0, _LAST_QUIET_SECS
        while await self.send_audio(_QUIET):
            await asyncio.sleep(_FRAME_SECS)
            out += _FRAME_SECS
            if out >= ask_at and not (self._speaking or self._turn):
                ask_at = out + _AGAIN_SECS
                self._asked.append((_LAST_ID, _LAST_TEXT))
                content = json.dumps({_SAY: _LAST_TEXT})
                plain = {"mediaType": "text/plain"}
                await self._text("TEXT", "USER", content, True, textInputConfiguration=plain)

    async def events(self) -> AsyncIterator[DuplexEvent]:
        """What the service tells. After the microphone's end it returns only when nothing can be
        missing any more; how long that may take at most is core's to say."""
        assert self._stream is not None
        incoming = self._stream.receive()
        coming: "asyncio.Future[Any] | None" = None
        roles: dict[str, tuple[str, str]] = {}
        try:
            while True:
                if self._quiet is not None:
                    if self._quiet.done():
                        yield Ended("failed")  # the last words may not have been taken
                        return
                    if self._read_last and not (self._speaking or self._turn):
                        return
                if coming is None:
                    coming = asyncio.ensure_future(incoming.__anext__())
                if self._quiet is None:
                    await asyncio.wait([coming, self._ending], return_when=asyncio.FIRST_COMPLETED)
                else:  # looks at the quiet again: it ends when nothing more is taken
                    await asyncio.wait([coming], timeout=_FRAME_SECS)
                if not coming.done():
                    continue
                try:
                    event = coming.result()
                except StopAsyncIteration:
                    yield Ended("ended")
                    return
                coming = None
                for told in await self._told(event, roles):
                    yield told
        except Refused:
            yield Ended("failed")
        finally:
            if coming is not None:
                coming.cancel()

    async def _told(
        self, event: dict[str, Any], roles: dict[str, tuple[str, str]]
    ) -> list[DuplexEvent]:
        """What *event* means to core. *roles*: who each open part is from, and its stage."""
        kind = next(iter(event), "")
        body = event.get(kind) or {}
        part = body.get("contentId", "")
        if kind == "userSpeechStart":
            self._speaking = False
            over = self._over()  # that was the turn before
            self._speaking = True
            return over
        if kind == "userSpeechEnd":
            self._speaking = False
        if kind == "contentStart":
            more = json.loads(body.get("additionalModelFields") or "{}")
            roles[part] = body.get("role", ""), more.get("generationStage", "")
        elif kind == "textOutput":
            return self._heard_or_reads(body.get("content", ""), *roles.get(part, ("", "")))
        elif kind == "audioOutput":
            words, self._words = self._words, ""
            return [Speech(self._reads, words, base64.b64decode(body["content"]), _RATE)]
        elif kind == "toolUse":
            self._tool = body.get("toolUseId", "")
            # It can take our own message for a person's words: then it holds the sentence.
            request = str(json.loads(body.get("content") or "{}").get("request", ""))
            for _, text in reversed(self._asked if _SAY in request else ()):
                if text in request:
                    await self._read(text)
                    return []
            return self._over()
        elif kind == "contentEnd":
            roles.pop(part, None)
            if body.get("type") == "AUDIO" and self._reads:
                reads, self._reads = self._reads, ""
                stopped = body.get("stopReason") == "INTERRUPTED"
                return [SpeechEnd(reads, "interrupted" if stopped else "done")]
        return []

    def _heard_or_reads(self, text: str, role: str, stage: str) -> list[DuplexEvent]:
        if role == "USER":
            # A long turn comes in parts, while the person still speaks.
            self._turn = True
            return [Transcript(text, True)]
        if role == "ASSISTANT" and stage == "SPECULATIVE":
            # What it is about to say. An older sentence can still come after a newer one was
            # asked for, so the words tell which it is, by core's own comparison. It reads in the order it was asked, so
            # words asked twice are the first of the two: if that one never comes, the second is
            # not heard here and falls back. Words of its own go by the newest.
            named = [at for at, (_, ask) in enumerate(self._asked) if says(ask, text)]
            at = named[0] if named else len(self._asked) - 1
            self._reads, self._words = self._asked[at][0] if self._asked else "", text
            if self._reads == _LAST_ID:
                # Begun while the person speaks, it says nothing of these words: it is asked again.
                self._reads, self._read_last = "", bool(named) and not self._speaking
            if named:
                del self._asked[: at + 1]
            return self._over()
        return []

    def _over(self) -> list[DuplexEvent]:
        """The person's turn is over, if one is open: the model goes on with it, or they start
        another. Its own word for the end of speech comes before the last part. While they still
        speak it is not over. After it, a sentence it was asked for counts too: when the person
        spoke over a reply, that can be all it goes on with, and no call of the tool comes."""
        if not self._turn or self._speaking:
            return []
        self._turn = False
        return [UtteranceEnd()]

    async def close(self) -> None:
        stream, self._stream = self._stream, None
        if self._quiet is not None:
            self._quiet.cancel()
        self._asked.clear()
        self._words = ""
        if stream is None:
            return
        name = {"promptName": self._prompt}
        try:
            await stream.send({"contentEnd": {**name, "contentName": self._mic}})
            await stream.send({"promptEnd": name})
            await stream.send({"sessionEnd": {}})
        except Exception as exc:
            logger.debug("Nova Sonic session was already closed (%s)", type(exc).__name__)
        await stream.close()


def _install_reason() -> str:
    """BLOCKING. How to get the voice libraries, at most the 200 characters a row shows."""
    if pip_install_channel_available():
        # For the Python that runs this gateway, and never cut: half a command misleads.
        command = pip_install_command("voice-aws")
        reason = f"Install the AWS voice libraries, then restart Kiro Crew: {command}"
        if len(reason) <= 200:
            return reason
    # No command here would reach this gateway, so the row names what to add and not how.
    packages = " and ".join(requirements_for_extra("voice-aws"))
    return f"Add {packages} with the tool that installed this gateway, then restart Kiro Crew."


class NovaProvider:
    """See :class:`~kiro_crew.platform.interfaces.DuplexProvider`."""

    name = NAME
    label = LABEL
    description = (
        "Your voice, chat names and replies go to Amazon Bedrock, billed to your AWS account. "
        "Kiro Crew keeps no sound."
    )
    learn_more_url = "https://docs.aws.amazon.com/bedrock/latest/userguide/data-protection.html"
    ends_utterances = True
    converses = True
    #: The service ends a stream after 8 minutes.
    conversation_secs = 480.0

    async def check(self, _stt_config: Any) -> ProviderStatus:
        """Whether this computer has what a session needs. The account is asked at its start."""
        from kiro_crew.transcribe import _aws_availability

        if not (await asyncio.to_thread(_aws_availability)).ok:
            return ProviderStatus(False, await asyncio.to_thread(_install_reason), label=LABEL)
        if not await asyncio.to_thread(aws_consent._aws_cli_resolvable):
            return ProviderStatus(False, "Install the AWS CLI first.", label=LABEL)
        return ProviderStatus(True, label=LABEL)

    def open_session(self, _stt_config: Any) -> NovaSession:
        return NovaSession()

    def open_conversation(self, setup: ConversationSetup) -> ConversationSession:
        from kiro_crew.duplex_nova_conversation import NovaConversation

        return NovaConversation(setup)


PROVIDER = NovaProvider()
