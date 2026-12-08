"""Typed Jev questions and answers.

Four question types, matching the provider's own: ``Choice`` picks one of the
declared options, ``Noul`` asks a yes/no question and gets back the probability
of yes, ``Score`` rates the state along an ordered list of levels and gets
back a probability-weighted level, and ``Box`` locates one thing on an image the
request carries. The gate checks every answer's identifier and
its type's own domain before a response is consumed. Probability metadata is not
a guarantee of correctness or a selection threshold.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Union

# The one shape a provider model id may take on the wire, and its check. They live
# in a leaf module so that boot can hold an edition's entry to the same rule without
# loading this package (``decision_models.validate_registry``).
from kiro_crew.decision_model_id import MODEL_ID_RE, is_model_id  # noqa: F401


@dataclass
class Choice:
    """Pick one member of the declared option domain.

    ``criteria`` is the optional per-option rubric, sent as the provider's
    ``criteria`` map so the model is told what separates one option from another
    rather than inferring it from the option name alone. It maps an option to its
    rubric text; an option left out, or the whole field left unset, sends that
    option with no rubric -- today's wire shape -- so a point gains nothing until
    it authors text and nothing changes for one that does not. Any text supplied
    travels in the request, so it is scanned by the same scrub as the rest of the
    payload (see :func:`question_texts`).
    """

    id: str
    prompt: str
    options: list[str] = field(default_factory=list)
    criteria: dict[str, str] | None = None


#: The fewest and most levels one ``Score`` may declare. The provider refuses
#: anything outside this range, so a question outside it is refused here before
#: a request is spent on it.
SCORE_MIN_LEVELS = 2
SCORE_MAX_LEVELS = 10


@dataclass
class Noul:
    """A yes/no question. The answer's ``value`` is the probability of yes.

    ``true_means`` and ``false_means`` are the optional rubric for each side,
    sent as the provider's ``criteria``; either may be left unset.
    """

    id: str
    prompt: str
    true_means: str | None = None
    false_means: str | None = None


@dataclass
class Score:
    """Rate the state along ``levels``, lowest first.

    The answer's ``value`` is the probability-weighted level index: a number
    from 0 to ``len(levels) - 1`` that can land between two levels.
    """

    id: str
    prompt: str
    levels: list[str] = field(default_factory=list)


@dataclass
class Box:
    """Locate one thing on an image the request carries. Image-only.

    The answer's ``value`` is ``{"left", "top", "right", "bottom"}``, each a
    fraction 0..1 of the image's width or height with ``left < right`` and
    ``top < bottom``; ``p`` is the provider's confidence. A Box always travels with
    a Noul that asks whether the thing is there at all, because a box is drawn
    even when it is not.
    """

    id: str
    prompt: str


Question = Union[Choice, Noul, Score, Box]

#: Image formats a request may carry, and the largest one image may be.
IMAGE_FORMATS = frozenset({"png", "jpeg"})
IMAGE_MAX_BYTES = 16 * 1024 * 1024


@dataclass(frozen=True)
class ImageAsset:
    """One image a request carries, referenced from the state by its asset id.

    Images cannot be scrubbed like text, so the gate sends one only for a request
    whose caller named an image scope the owner granted, and only to a provider
    whose registry entry declares ``image`` support.
    """

    data: bytes
    format: str = "png"


def question_texts(question: object) -> list[str]:
    """Every string *question* puts on the wire besides its id.

    The scrub scans these beside the state, because the rubric leaves the
    machine in the same request. One function for all three types, so a new
    field on one of them cannot be sent without also being scanned.
    """
    texts = [str(getattr(question, "prompt", "") or "")]
    if isinstance(question, Choice):
        texts.extend(str(option) for option in question.options)
        if question.criteria:
            texts.extend(str(text) for text in question.criteria.values() if text)
    elif isinstance(question, Noul):
        texts.extend(str(t) for t in (question.true_means, question.false_means) if t)
    elif isinstance(question, Score):
        texts.extend(str(level) for level in question.levels)
    return texts


@dataclass
class Answer:
    """One answer, its probability and optional provider confidence.

    ``value`` depends on the question's type: the chosen option for a
    ``Choice``, the probability of yes for a ``Noul``, and the weighted level
    index for a ``Score``. ``p`` is always a probability in 0..1: the chosen
    option's for a ``Choice``, the more likely side's (``max(value, 1 - value)``)
    for a ``Noul``, and the most likely level's for a ``Score``.
    """

    id: str
    value: object
    p: float
    confidence: float | None = None


Answers = dict[str, Answer]


def _probability(value: object) -> bool:
    """Whether *value* is a real number in 0..1 (a bool is not a probability)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and 0.0 <= value <= 1.0


def _answers_are_valid(answers: Answers, questions: list[Question]) -> bool:
    """Whether every question got exactly one answer inside its own domain."""
    if not isinstance(answers, dict):
        return False
    by_id = {question.id: question for question in questions}
    if set(answers) != set(by_id):
        return False
    for question_id, question in by_id.items():
        answer = answers[question_id]
        if not isinstance(answer, Answer) or answer.id != question_id:
            return False
        if not _probability(answer.p):
            return False
        if not _value_in_domain(answer.value, question):
            return False
    return True


def _value_in_domain(value: object, question: object) -> bool:
    """Whether *value* lies in *question*'s own domain, by question type.

    One branch per type, so a type with no ``options`` never reaches the
    ``Choice`` check, and a question of any other class is out of domain rather
    than an exception: this runs outside ``decide``'s ``try``, so a raise here
    would reach the caller instead of becoming the ``None`` a refusal is.
    """
    if isinstance(question, Choice):
        return isinstance(value, str) and value in question.options
    if isinstance(question, Noul):
        return _probability(value)
    if isinstance(question, Box):
        return _is_box(value)
    if isinstance(question, Score):
        levels = len(question.levels)
        if not SCORE_MIN_LEVELS <= levels <= SCORE_MAX_LEVELS:
            return False
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        return math.isfinite(value) and 0.0 <= value <= levels - 1
    return False


def _is_box(value: object) -> bool:
    """Whether *value* is ``{left, top, right, bottom}`` fractions with a positive area."""
    if not isinstance(value, dict) or set(value) != {"left", "top", "right", "bottom"}:
        return False
    if not all(_probability(value[edge]) for edge in value):
        return False
    return bool(value["left"] < value["right"] and value["top"] < value["bottom"])
