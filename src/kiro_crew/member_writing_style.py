"""A Bot's record of how its owner writes, and the checks a rewrite with it needs.

The owner writes a short profile of their own writing style, with up to three example
lines, in the Bot editor's Writing style section, and turns the Bot's switch on. When
the Bot drafts text the owner sends under their own name, ``restyle_as_owner``
(``kirocrew-mate``) hands the draft to the gateway, which rewrites it with this record
in a turn with no tools (:mod:`kiro_crew.member_writing_style_turn`). The record never
enters a Bot's conversation, prompt, change card or memory
(``docs/request-for-change/rfc-owner-writing-style.md``).

Where it lives
--------------
``member-records/member-writing-style/<slug>.json``, beside the Bot's Soul. The OS
sandbox hides ``member-records/`` in every mode, so no agent can read or write it; the
owner routes (:mod:`kiro_crew.dashboard.handlers.members_writing_style`) are the only
writer. Read by name, as the Soul is: a record whose ``member_id`` and ``member`` both
differ from the Bot reads as none, and so does a file that cannot be read or parsed.

The record holds ``member``, ``member_id``, ``slug``, ``enabled``, ``profile`` and
``examples``. A value outside a cap is refused, never cut.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import read_bytes_with_retry
from kiro_crew.validation_parts.input_bounds import KIRO_CLI_MCP_TIMEOUT_MS

logger = logging.getLogger(__name__)

#: The record kind, a subdirectory of ``member-records/`` (``member_records.RECORD_KINDS``).
WRITING_STYLE_KIND = "member-writing-style"

#: The profile's cap, in characters.
PROFILE_MAX_CHARS = 2000
#: How many example lines a record holds at most.
EXAMPLES_MAX = 3
#: An example's length, in characters after its ends are trimmed. The floor is the
#: echo check's run, so a full copy of an example is always one it can see.
EXAMPLE_MIN_CHARS = 40
EXAMPLE_MAX_CHARS = 280
#: The longest draft a rewrite takes, in characters.
DRAFT_MAX_CHARS = 10_000
#: What a draft is for; the rewrite turn is told which.
DRAFT_KINDS = ("email", "slack", "other")

#: Seconds kept inside the ``restyle_as_owner`` call on each side of a rewrite: one
#: for the gateway to finish its cleanup and reply after the rewrite's deadline, one
#: for the tool's answer to reach the agent harness.
RESTYLE_RESPONSE_MARGIN_SECS = 10.0
#: How long the gateway gives one rewrite, from the wait for the background session to
#: the answer. The MCP call that asks for it lives ``KIRO_CLI_MCP_TIMEOUT_MS``, so a
#: rewrite allowed longer could finish after the call ended and never reach the Bot.
RESTYLE_BUDGET_SECS = KIRO_CLI_MCP_TIMEOUT_MS / 1000 - 2 * RESTYLE_RESPONSE_MARGIN_SECS

#: The run of folded characters the echo check looks for (:func:`echoes_owner_text`).
ECHO_RUN_CHARS = 40

_WHITESPACE = re.compile(r"\s+")

#: Every save and delete in this process holds it, so two land in request order.
#: Reentrant: a caller holds it across its own reads and the record functions it calls
#: (:func:`writing_style_locked`), so no other change lands between them.
_WRITE_LOCK = threading.RLock()

#: Per-Bot record revisions for prompt gates in this process, and the saves and deletes
#: of each record in flight. This lock protects only the counters and is never held
#: across file I/O. A change moves the revision when it starts and when it ends, and
#: while one is in flight the record has no revision at all (:func:`writing_style_change`).
_REVISION_LOCK = threading.Lock()
_WRITING_STYLE_REVISIONS: dict[str, int] = {}
_WRITING_STYLE_CHANGES: dict[str, int] = {}


class WritingStyleInvalid(ValueError):
    """A record the owner sent that breaks a cap or a type; ``code`` names which."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class WritingStyle:
    """One Bot's saved writing style."""

    enabled: bool
    profile: str
    examples: tuple[str, ...]

    @property
    def in_use(self) -> bool:
        """Whether a rewrite may use it: the switch is on and a profile is saved."""
        return self.enabled and bool(self.profile.strip())

    @property
    def empty(self) -> bool:
        """Whether it holds nothing, which is the same as no record."""
        return not self.enabled and not self.profile.strip() and not self.examples


def writing_style_path(slug: str) -> Path:
    """``member-records/member-writing-style/<slug>.json``, containment-checked."""
    from kiro_crew.members import _member_record_path

    return _member_record_path(WRITING_STYLE_KIND, slug)


def writing_style_revision(slug: str) -> int | None:
    """The in-process revision of *slug*'s record, or ``None`` while a change is in flight.

    Performs no file I/O. ``None`` equals no revision a check captured, so a check
    refuses both during a change and after it.
    """
    with _REVISION_LOCK:
        if _WRITING_STYLE_CHANGES.get(slug):
            return None
        return _WRITING_STYLE_REVISIONS.get(slug, 0)


def _move_writing_style_revision(slug: str, change: int) -> None:
    with _REVISION_LOCK:
        _WRITING_STYLE_REVISIONS[slug] = _WRITING_STYLE_REVISIONS.get(slug, 0) + 1
        left = _WRITING_STYLE_CHANGES.get(slug, 0) + change
        if left:
            _WRITING_STYLE_CHANGES[slug] = left
        else:
            _WRITING_STYLE_CHANGES.pop(slug, None)


@contextmanager
def writing_style_change(slug: str) -> Iterator[None]:
    """Mark a save or delete of *slug*'s record in flight for as long as it runs.

    The record functions mark their own file I/O. A caller on the event loop also
    marks the whole thread hop, so the mark lands before any check that runs on the
    loop and lifts after the I/O is over, never inside a check's synchronous span.
    """
    _move_writing_style_revision(slug, 1)
    try:
        yield
    finally:
        _move_writing_style_revision(slug, -1)


@contextmanager
def writing_style_locked() -> Iterator[None]:
    """Hold the record write lock, so a caller's reads and its changes land as one step.

    The record functions take the lock again inside it. No other save or delete in this
    process lands between what the caller read and what it changed. Blocking: run it off
    the event loop.
    """
    with _WRITE_LOCK:
        yield


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def validate(body: dict[str, Any]) -> WritingStyle:
    """The record the owner's ``PUT`` body asks for. Raises :class:`WritingStyleInvalid`.

    ``enabled`` defaults to off and ``examples`` to none; ``profile`` is required, as
    absent is not empty.
    """
    enabled = body.get("enabled", False)
    if not isinstance(enabled, bool):
        raise WritingStyleInvalid("invalid_enabled", "enabled must be true or false")
    if "profile" not in body:
        raise WritingStyleInvalid("missing_profile", "profile field required")
    profile = body["profile"]
    if not isinstance(profile, str) or not _encodable(profile):
        raise WritingStyleInvalid("invalid_profile", "profile must be text")
    if len(profile) > PROFILE_MAX_CHARS:
        raise WritingStyleInvalid(
            "profile_too_long", f"profile exceeds {PROFILE_MAX_CHARS} characters"
        )
    raw_examples = body.get("examples", [])
    if not isinstance(raw_examples, list):
        raise WritingStyleInvalid("invalid_examples", "examples must be a list of text")
    if len(raw_examples) > EXAMPLES_MAX:
        raise WritingStyleInvalid("too_many_examples", f"at most {EXAMPLES_MAX} examples")
    examples: list[str] = []
    for raw in raw_examples:
        if not isinstance(raw, str) or not _encodable(raw):
            raise WritingStyleInvalid("invalid_examples", "examples must be a list of text")
        example = raw.strip()
        if not EXAMPLE_MIN_CHARS <= len(example) <= EXAMPLE_MAX_CHARS:
            raise WritingStyleInvalid(
                "example_length",
                f"each example takes {EXAMPLE_MIN_CHARS} to {EXAMPLE_MAX_CHARS} characters",
            )
        examples.append(example)
    return WritingStyle(enabled=enabled, profile=profile, examples=tuple(examples))


def read_writing_style(slug: str, member: str) -> WritingStyle | None:
    """*member*'s saved writing style, or ``None`` when it has none. Blocking file IO.

    Total: a file that cannot be read or parsed, or one that breaks a cap, is logged
    with its slug only and reads as none. Name-scoped like the Soul read.
    """
    try:
        raw = read_bytes_with_retry(writing_style_path(slug), max_bytes=64 * 1024)
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("writing style for %r cannot be read; using none", slug)
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        logger.warning("writing style for %r is malformed; using none", slug)
        return None
    if not isinstance(data, dict):
        logger.warning("writing style for %r is malformed; using none", slug)
        return None
    if data.get("member_id") != slug and data.get("member") != member:
        return None
    try:
        return validate(data)
    except WritingStyleInvalid:
        logger.warning("writing style for %r is malformed; using none", slug)
        return None


def write_writing_style(
    slug: str, *, member: str, style: WritingStyle, guard: Callable[[], None] | None = None
) -> None:
    """Store *style* as *member*'s record, or delete the record when it is empty.

    The owner's write path only. *guard* runs under the write lock right before the
    record changes, so two changes of the record cannot interleave with it; whatever it
    raises stops the write. ``OSError`` propagates.
    """
    from kiro_crew.members import _persist_member_record, _stable_member_slug

    payload = None
    if not style.empty:
        payload = {
            "member": member,
            "member_id": slug if _stable_member_slug(slug, member) else "",
            "slug": slug,
            "enabled": style.enabled,
            "profile": style.profile,
            "examples": list(style.examples),
        }
    with writing_style_change(slug), _WRITE_LOCK:
        if guard is not None:
            guard()
        _persist_member_record(writing_style_path(slug), payload)


def delete_writing_style(slug: str, *, guard: Callable[[], None] | None = None) -> bool:
    """Delete the record at *slug*; whether one was there. ``OSError`` propagates.

    *guard* runs as for :func:`write_writing_style`.
    """
    from kiro_crew.members import _persist_member_record

    path = writing_style_path(slug)
    with writing_style_change(slug), _WRITE_LOCK:
        if guard is not None:
            guard()
        if not path.exists():
            return False
        _persist_member_record(path, None)
    return True


def _fold(text: str) -> str:
    """*text* case-folded, with each run of whitespace one space and the ends trimmed."""
    return _WHITESPACE.sub(" ", text.casefold()).strip()


def echoes_owner_text(answer: str, draft: str, style: WritingStyle) -> bool:
    """Whether *answer* copies a run of the profile or an example *draft* did not hold.

    Case and whitespace are folded in all four. A run is :data:`ECHO_RUN_CHARS`
    characters, or a whole example when it folds shorter. A profile shorter than a run
    is never matched: it is a word or two of the very style the rewrite is asked to
    write in. This stops a copy, not a paraphrase.
    """
    folded_answer = _fold(answer)
    folded_draft = _fold(draft)
    answer_runs = {
        folded_answer[i : i + ECHO_RUN_CHARS]
        for i in range(len(folded_answer) - ECHO_RUN_CHARS + 1)
    }
    sources = [(_fold(style.profile), False)] + [(_fold(text), True) for text in style.examples]
    for source, is_example in sources:
        if not source:
            continue
        if len(source) < ECHO_RUN_CHARS:
            if is_example and source in folded_answer and source not in folded_draft:
                return True
            continue
        for i in range(len(source) - ECHO_RUN_CHARS + 1):
            run = source[i : i + ECHO_RUN_CHARS]
            if run in answer_runs and run not in folded_draft:
                return True
    return False
