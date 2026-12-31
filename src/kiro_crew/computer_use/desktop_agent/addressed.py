"""``voice.addressed``: was an utterance the hands-free session heard meant for the agent?

The desktop agent's voice session listens across turns, so it hears everything said
near the Mac: requests to the agent, people talking to each other, a radio, and the
agent's own voice. The panel runs the core rules first (the agent's name said first, an
answer right after a spoken question, the self-echo guard). Only an utterance those rules leave open
reaches :func:`judge`, which asks the decision model one Choice over ``act``,
``reply`` and ``none``.

It takes nothing by itself. An answer under its threshold reads as
:data:`ANSWER_NONE`. With no ``desktop_text`` consent, a provider that does not declare
realtime speed, a missed wait or an error, no model judged the utterance, which is
:data:`ANSWER_UNJUDGED`: the panel takes that one only as the first sentence after the
person started listening or after a reply, and holds it otherwise. The utterance is never logged here, and the decisions log
keeps the option keys only.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from kiro_crew.decision_thresholds import REALTIME_LATENCY_MS
from kiro_crew.decisions.types import Choice, Question

logger = logging.getLogger(__name__)

POINT = "voice.addressed"

#: The question's id, and therefore the key the answer arrives under.
QUESTION_ID = "addressed"

ANSWER_ACT = "act"
ANSWER_REPLY = "reply"
ANSWER_NONE = "none"
ANSWERS: tuple[str, ...] = (ANSWER_ACT, ANSWER_REPLY, ANSWER_NONE)

#: No decision model judged the utterance. Never one of the model's own answers.
ANSWER_UNJUDGED = "unjudged"

#: The least probability a taken answer must carry. Act is set well above reply
#: because a wrong act moves the person's apps, while a missed one costs a repeat
#: with the name.
ADDRESSED_ACT_P_MIN = 0.85
ADDRESSED_REPLY_P_MIN = 0.7

#: The least probability each taken answer needs. ``none`` needs nothing: it is
#: also what an answer that cannot be used reads as.
_P_MIN = {ANSWER_ACT: ADDRESSED_ACT_P_MIN, ANSWER_REPLY: ADDRESSED_REPLY_P_MIN}


def questions() -> list[Question]:
    """The one question, with the three answers described in the prompt."""
    return [
        Choice(
            QUESTION_ID,
            "A microphone beside a person's computer heard the utterance while their "
            "desktop assistant was listening. Answer "
            f"{ANSWER_ACT} if it asks the assistant to do something on the computer; "
            f"answer {ANSWER_REPLY} if it is a question or a remark for the assistant; "
            f"answer {ANSWER_NONE} if it was not meant for the assistant, such as "
            "people talking to each other, a radio or a video, or the assistant's "
            "own voice. The person's Kiro Crew sessions and places in Kiro Crew are "
            f"the assistant's to answer: a question about them is {ANSWER_REPLY}, and a "
            f"request to be taken to one is {ANSWER_ACT}.",
            options=list(ANSWERS),
        )
    ]


def request_state(
    utterance: str,
    *,
    last_line: str,
    spoke_recently: bool,
    front_app: str,
    text_limit: int,
) -> dict[str, Any]:
    """What the question is asked about, each text clipped to *text_limit*."""
    from kiro_crew.decisions.scan_text import clip

    limit = max(1, int(text_limit))
    return {
        "utterance": clip(utterance, limit),
        "assistant_last_line": clip(last_line, limit),
        "assistant_spoke_in_last_8_seconds": spoke_recently is True,
        "front_app": clip(front_app, limit),
    }


def qualifies(caps: Any) -> bool:
    """Whether the provider declares an answer inside the realtime wait."""
    if caps is None:
        return False
    latency = getattr(caps, "latency_ms", None)
    if isinstance(latency, bool) or not isinstance(latency, int):
        return False
    return latency <= REALTIME_LATENCY_MS


def answer_from(answers: Any) -> str:
    """What the panel acts on: the model's pick when it clears its bar, else none."""
    if not isinstance(answers, dict):
        return ANSWER_NONE
    answer = answers.get(QUESTION_ID)
    value = getattr(answer, "value", None)
    p = getattr(answer, "p", None)
    if not isinstance(value, str) or value not in _P_MIN:
        return ANSWER_NONE
    if isinstance(p, bool) or not isinstance(p, (int, float)):
        return ANSWER_NONE
    return value if p >= _P_MIN[value] else ANSWER_NONE


async def _unjudged(utterance: str) -> str:
    """No model answered. A text the gate would refuse to send is none: only a press sends it."""
    from kiro_crew.decisions import gate

    refused = await asyncio.to_thread(gate.scrub_reason, utterance, [])
    return ANSWER_UNJUDGED if refused is None else ANSWER_NONE


async def judge(
    utterance: str,
    *,
    last_line: str = "",
    spoke_recently: bool = False,
    front_app: str = "",
    session_key: str = "",
    text_limit: int,
) -> str:
    """``act``, ``reply``, ``none`` or ``unjudged``. Never raises but on cancellation."""
    if not utterance.strip():
        return ANSWER_NONE
    try:
        from kiro_crew.decisions import gate

        if not qualifies(gate.capabilities()):
            return await _unjudged(utterance)
        answers = await gate.decide(
            POINT,
            request_state(
                utterance,
                last_line=last_line,
                spoke_recently=spoke_recently,
                front_app=front_app,
                text_limit=text_limit,
            ),
            questions(),
            session_key=session_key or None,
            max_wait_s=REALTIME_LATENCY_MS / 1000,
            # Scanned and never sent: a credential the clip halved still refuses
            # the request. The route bounds the body so this fits the scan.
            unclipped="\n".join((utterance, last_line, front_app)),
        )
        return await _unjudged(utterance) if answers is None else answer_from(answers)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        # The type only: the utterance may be other people's talk.
        logger.debug("voice.addressed failed (%s)", type(exc).__name__)
        return await _unjudged(utterance)
