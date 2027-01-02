"""LLM Judge — scores agent responses via a separate provider session."""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import Any

from kiro_crew.constants import DENY_CAUSE_SURFACE_POLICY
from kiro_crew.deny_notice import host_reject_kwargs
from kiro_crew.llm_helpers import _steer_host_deny
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMProvider,
)
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: What the model is told when the judge refuses a tool call. The judge SURFACE
#: runs no tools at all -- nothing about the call was judged -- so the reason
#: says what this surface permits (nothing), which is what the surface-policy
#: notice tells the model to read.
_JUDGE_DENY_REASON = (
    "the eval judge runs no tools: it only scores a transcript and answers with "
    "a JSON verdict, so every tool call is refused here"
)

JUDGE_PROMPT = """You are an evaluation judge for an AI assistant's memory and context capabilities.

Score the assistant's response on a scale of 1-5:
- 5: Perfect recall/behavior, fully correct
- 4: Mostly correct with minor gaps
- 3: Partially correct, some information missing or wrong
- 2: Mostly incorrect but shows some awareness
- 1: Completely wrong or no relevant recall

Scenario: {scenario_description}
Criteria: {criteria}

User said: {user_message}
Assistant responded: {assistant_response}

Respond with ONLY a JSON object: {{"score": <1-5>, "reason": "<brief explanation>"}}
"""


_JSON_DECODER = json.JSONDecoder()


def _json_objects(text: str) -> list[dict[str, Any]]:
    """Every JSON object that starts at a ``{`` in *text*, nested ones included."""
    objects: list[dict[str, Any]] = []
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                value, _ = _JSON_DECODER.raw_decode(text, i)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                objects.append(value)
    return objects


def _verdict_object(raw: str, quoted: str) -> dict[str, Any]:
    """Return the judge's verdict: the one top-level JSON object in *raw* holding a score.

    Prose around the verdict may hold braces of its own (``the {fruit}``, an
    echoed ``{score, reason}``): each ``{`` that does not start a JSON value counts
    as an open prose brace until a ``}`` closes it, and an object found while one
    is open sits inside something else, so it is never the verdict. That keeps a
    truncated wrapper (``{"verdict": {"score": 5}``) from passing off its inner
    object. While a prose brace is open, a double-quoted string is skipped whole,
    so a brace inside one (``{"note": "}", "inner": {"score": 1}``) neither closes
    nor opens anything; an unpaired ``"`` there keeps the brace open, so the
    reply reads as having no verdict.
    ``llm_helpers._extract_json_of_type`` is not used here because it retries at
    every brace and so would take a wrapper's inner object. Raises ``ValueError``
    when no such object exists or two different ones do.

    An object equal to one inside *quoted* (the answer under test) is the
    judge repeating it, not ruling on it, so it is skipped. A reply holding such a
    copy next to a different score object is ambiguous (the copy may be the
    verdict), so it is refused rather than read as the other object.
    """
    skip = _json_objects(quoted)
    found: list[dict[str, Any]] = []
    copied = False
    open_prose_braces = 0
    in_string = False
    i = raw.index("{")
    while i < len(raw):
        ch = raw[i]
        if in_string:
            if ch == "\\":
                i += 2
                continue
            in_string = ch != '"'
        elif ch == '"' and open_prose_braces:
            in_string = True
        elif ch == "}":
            open_prose_braces = max(open_prose_braces - 1, 0)
        elif ch == "{":
            try:
                value, end = _JSON_DECODER.raw_decode(raw, i)
            except json.JSONDecodeError:
                open_prose_braces += 1
            else:
                if not open_prose_braces and isinstance(value, dict) and "score" in value:
                    if value in skip:
                        copied = True
                    else:
                        found.append(value)
                i = end
                continue
        i += 1
    if not found or copied or any(candidate != found[0] for candidate in found[1:]):
        raise ValueError("no single JSON object holds a score")
    return found[0]


@dataclass
class JudgeVerdict:
    score: float
    reason: str


class LLMJudge:
    def __init__(
        self,
        provider_factory: Any,
        prompt_template: str = JUDGE_PROMPT,
        pass_threshold: float = 3.0,
    ):
        self._factory = provider_factory
        self._prompt_template = prompt_template
        self.pass_threshold = pass_threshold
        self._provider: LLMProvider | None = None

    async def start(self) -> None:
        provider = self._factory("eval_judge")
        await provider.start()
        self._provider = provider

    async def shutdown(self) -> None:
        if self._provider:
            await self._provider.shutdown()

    async def judge_turn(
        self, description: str, criteria: str, user_msg: str, assistant_msg: str
    ) -> JudgeVerdict:
        if self._provider is None:
            raise RuntimeError("LLMJudge.start() must be called before judge_turn()")
        prompt = self._prompt_template.format(
            scenario_description=description,
            criteria=criteria,
            user_message=user_msg,
            assistant_response=assistant_msg,
        )
        chunks: list[str] = []
        async for event in self._provider.stream(prompt):
            if event.kind == EVENT_TEXT_CHUNK:
                chunks.append(event.text)
            elif event.kind == EVENT_PERMISSION_REQUEST:
                if not event.request_id:
                    logger.warning(
                        "Judge received permission request with falsy request_id for tool %s",
                        event.title,
                    )
                sel().log_tool_invocation(
                    session_key="eval_judge",
                    tool_name=event.title,
                    outcome="rejected",
                    source="eval_judge",
                )
                if event.request_id:
                    # Audit FIRST, then tell the model in-band that the HOST
                    # refused this (a rejected permission reaches it as
                    # kiro-cli's "User denied tool execution"), then answer
                    # the wire. The SURFACE refuses every call, so the notice
                    # says what the judge permits, not a sanctioned alternative.
                    reject_kwargs = host_reject_kwargs(
                        event, _JUDGE_DENY_REASON, cause=DENY_CAUSE_SURFACE_POLICY
                    )
                    await _steer_host_deny(
                        self._provider,
                        event,
                        _JUDGE_DENY_REASON,
                        cause=DENY_CAUSE_SURFACE_POLICY,
                        reason_sent=bool(reject_kwargs),
                    )
                    await self._provider.reject_tool(event.request_id, **reject_kwargs)
            elif event.kind == EVENT_COMPLETE:
                break
        # kiro-cli's [STEERING steer-…] ack is protocol, not the verdict.
        from kiro_crew.messaging.driver import strip_steering_markers

        raw = strip_steering_markers("".join(chunks))
        try:
            data = _verdict_object(raw, assistant_msg)
            reason = data.get("reason")
            # Always text: the caller redacts the reason after recording the
            # verdict, and a null or non-string reason would fail that step.
            reason = "" if reason is None else str(reason)
            score = float(data["score"])
            # The prompt asks for 1-5; a finite score outside it would pass any threshold.
            if not math.isfinite(score) or not 1 <= score <= 5:
                raise ValueError("score outside 1-5")
            return JudgeVerdict(score=score, reason=reason)
        except (ValueError, KeyError, TypeError, OverflowError):
            # The reply itself stays out of the log: it can hold scenario text, and
            # the caller redacts only the verdict's reason.
            logger.warning("Judge returned an unparseable response (%d chars)", len(raw))
            return JudgeVerdict(score=0, reason=f"parse_error: {raw[:100]}")
