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
``examples``. A value outside a cap is refused, never cut. Its revision is the SHA-256
of its stored bytes (:func:`read_writing_style_with_revision`): the owner's read hands it
out, and a save or delete that names another one changes nothing.
"""

from __future__ import annotations

import hashlib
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
from kiro_crew.search_fold import fold_text
from kiro_crew.validation_parts.input_bounds import KIRO_CLI_MCP_TIMEOUT_MS

logger = logging.getLogger(__name__)

#: The record kind, a subdirectory of ``member-records/`` (``member_records.RECORD_KINDS``).
WRITING_STYLE_KIND = "member-writing-style"
#: Every field :func:`write_writing_style` stores, with its type.
_RECORD_FIELDS: tuple[tuple[str, type], ...] = (
    ("member", str),
    ("member_id", str),
    ("slug", str),
    ("enabled", bool),
    ("profile", str),
    ("examples", list),
)
#: The largest record file a read takes, in bytes.
_RECORD_MAX_BYTES = 64 * 1024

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

#: Per-Bot record revisions for prompt gates in this process, the saves and deletes of
#: each record in flight, and the rewrites that hold a revision they captured. This lock
#: protects only the counters and is never held across file I/O. The record's own write
#: moves the revision when it starts and when it ends, after its guard passed
#: (:func:`_writing_style_written`), so a change refused before it writes moves none.
#: While a change is in flight the record has no revision at all
#: (:func:`writing_style_change`). A Bot's revision is kept only while a
#: change is in flight or a rewrite holds it (:func:`writing_style_observed`), so a
#: deleted Bot leaves none behind.
_REVISION_LOCK = threading.Lock()
_WRITING_STYLE_REVISIONS: dict[str, int] = {}
_WRITING_STYLE_CHANGES: dict[str, int] = {}
_WRITING_STYLE_OBSERVERS: dict[str, int] = {}


class WritingStyleInvalid(ValueError):
    """A record the owner sent that breaks a cap or a type; ``code`` names which."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class WritingStyleUnreadable(RuntimeError):
    """A record exists but cannot be read now: a lock held past the retry, a permission.

    Distinct from no record only on the owner's read (:func:`read_writing_style_strict`)
    and in the check right before the owner's save or delete: the editor must not show
    a blank form that a save would write over the record, and no change replaces or
    removes bytes that read refuses.
    """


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
    refuses both during a change and after it. A caller compares only a revision it
    captured inside :func:`writing_style_observed`.
    """
    with _REVISION_LOCK:
        if _WRITING_STYLE_CHANGES.get(slug):
            return None
        return _WRITING_STYLE_REVISIONS.get(slug, 0)


def _count(counts: dict[str, int], slug: str, change: int) -> None:
    left = counts.get(slug, 0) + change
    if left:
        counts[slug] = left
    else:
        counts.pop(slug, None)


def _drop_unobserved_revision(slug: str) -> None:
    # Under _REVISION_LOCK. With no change in flight and no rewrite holding a revision
    # it captured, no check can compare this one, so the next capture starts from 0.
    if slug not in _WRITING_STYLE_CHANGES and slug not in _WRITING_STYLE_OBSERVERS:
        _WRITING_STYLE_REVISIONS.pop(slug, None)


def _move_writing_style_revision(slug: str, change: int) -> None:
    with _REVISION_LOCK:
        _WRITING_STYLE_REVISIONS[slug] = _WRITING_STYLE_REVISIONS.get(slug, 0) + 1
        _count(_WRITING_STYLE_CHANGES, slug, change)
        _drop_unobserved_revision(slug)


def _count_writing_style_change(slug: str, change: int) -> None:
    with _REVISION_LOCK:
        _count(_WRITING_STYLE_CHANGES, slug, change)
        _drop_unobserved_revision(slug)


@contextmanager
def writing_style_observed(slug: str) -> Iterator[None]:
    """Keep *slug*'s revision for a caller that compares a revision it captures inside.

    Enter it before the capture and leave it after the last comparison. Without it, the
    revision of a record that changed while nothing held it reads 0 again, which a
    capture from before that change may equal.
    """
    with _REVISION_LOCK:
        _count(_WRITING_STYLE_OBSERVERS, slug, 1)
    try:
        yield
    finally:
        with _REVISION_LOCK:
            _count(_WRITING_STYLE_OBSERVERS, slug, -1)
            _drop_unobserved_revision(slug)


@contextmanager
def writing_style_change(slug: str) -> Iterator[None]:
    """Mark a save or delete of *slug*'s record in flight for as long as it runs.

    While it is in flight the record has no revision, so every check refuses. The mark
    moves no revision: only the record's own write does (:func:`_writing_style_written`),
    so a change refused before it writes leaves a revision a rewrite captured valid.
    The record functions mark their own file I/O. A caller on the event loop also
    marks the whole thread hop, so the mark lands before any check that runs on the
    loop and lifts after the I/O is over, never inside a check's synchronous span.
    """
    _count_writing_style_change(slug, 1)
    try:
        yield
    finally:
        _count_writing_style_change(slug, -1)


@contextmanager
def _writing_style_written(slug: str) -> Iterator[None]:
    """Move *slug*'s revision when the record's own write starts and when it ends.

    Only around the write itself, after its guard passed: a failed write moves it too,
    because the file may have changed.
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


def _roster_member_id(member: str, stamped: str) -> str:
    """*member*'s stable member ID from one roster load, ``""`` for a Bot it does not list.

    Raises :class:`WritingStyleUnreadable` when that load cannot read the Bot rows, or
    the Bot's stored ID is not text: a Bot list that could not be read confirms no owner,
    so it cannot rule a record out. It raises too when more than one row of that load,
    whatever its name, holds *stamped*, the ID the record was saved under: the record has
    one owner, as for its writers, so no row may read it.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard.slot_ownership import bot_rows_unreadable
    from kiro_crew.members import canonical_member_key

    try:
        cfg = KiroCrewConfig.load()
    except Exception as exc:  # noqa: BLE001 - any failed load leaves the owner unknown
        raise WritingStyleUnreadable("the Bot list cannot be read") from exc
    if bot_rows_unreadable(cfg):
        raise WritingStyleUnreadable("the Bot list cannot be read")
    if sum(getattr(row, "member_id", "") == stamped for row in cfg.agents.values()) > 1:
        raise WritingStyleUnreadable("more than one Bot holds the record's ID")
    agent = cfg.agents.get(canonical_member_key(member, cfg))
    member_id = getattr(agent, "member_id", "") if agent else ""
    if not isinstance(member_id, str):
        # The loader keeps a stored ID as it was written, so another type is damage.
        raise WritingStyleUnreadable("the Bot list cannot be read")
    return member_id


def read_writing_style(slug: str, member: str) -> WritingStyle | None:
    """*member*'s saved writing style, or ``None`` when it has none. Blocking file IO.

    Total: a file that cannot be read or parsed, one that breaks a cap, or a Bot list
    that cannot be read, is logged with the slug only and reads as none. A record that
    carries a stable ID matches only the Bot that holds that ID, whatever name it
    carries; one with no ID is name-scoped like the Soul read.
    """
    try:
        return read_writing_style_strict(slug, member)
    except WritingStyleUnreadable as exc:
        logger.warning("writing style for %r: %s; using none", slug, exc)
        return None


def read_writing_style_strict(slug: str, member: str) -> WritingStyle | None:
    """:func:`read_writing_style` for the owner's editor. Blocking file IO.

    :func:`read_writing_style_with_revision` without the revision.
    """
    return read_writing_style_with_revision(slug, member)[0]


def _revision_of(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_writing_style_with_revision(slug: str, member: str) -> tuple[WritingStyle | None, str]:
    """*member*'s record for the owner's editor, and its revision. Blocking file IO.

    ``None`` only for a record that is confirmed absent, or confirmed to be another
    Bot's: an unstamped record that names another Bot, or a stamped one whose ID one
    readable roster load shows *member* does not hold. It reads a record only in the
    shape the writer stores, every field present with its type. Anything else it cannot
    tell raises :class:`WritingStyleUnreadable`, a stamped record whose ID more than one
    roster row holds included, so a blank form never stands in for it.
    The revision is the SHA-256 of the bytes it read, ``""`` with none, another Bot's
    record included, so a save over that record names what it replaces. Each save and
    delete of the owner's routes reads the record again with it under the write lock,
    so a change made from an older read, or over a record this read refuses, changes
    nothing.
    """
    try:
        raw = read_bytes_with_retry(writing_style_path(slug), max_bytes=_RECORD_MAX_BYTES + 1)
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError) as exc:
        raise WritingStyleUnreadable("the record cannot be read") from exc
    # The revision covers the whole file, so a longer one is refused, never cut.
    if len(raw) > _RECORD_MAX_BYTES:
        raise WritingStyleUnreadable("the record is too large")
    revision = _revision_of(raw)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        # RecursionError: nesting deeper than the decoder goes fits well inside the cap.
        raise WritingStyleUnreadable("the record is malformed") from exc
    # The one writer stores every field, and a Bot's name, so a field that is missing or
    # of another type, or an empty name, is damage, never a default.
    if (
        not isinstance(data, dict)
        or not all(isinstance(data.get(key), kind) for key, kind in _RECORD_FIELDS)
        or not data["member"]
    ):
        raise WritingStyleUnreadable("the record is malformed")
    stamped = data["member_id"]
    # A record stamped with a stable ID keeps a renamed Bot's style, so it matches by that
    # ID alone. Neither a slug nor a name is enough: a legacy Bot whose name resolves to
    # another Bot's ID, or that took the name another Bot had before a rename, would read
    # that Bot's record.
    if stamped:
        # The write stamps only the record's own slug, so any other ID is damage.
        if stamped != slug:
            raise WritingStyleUnreadable("the record is malformed")
        if _roster_member_id(member, stamped) != slug:
            return None, revision
    elif data["member"] != member:
        return None, revision
    try:
        return validate(data), revision
    except WritingStyleInvalid as exc:
        raise WritingStyleUnreadable("the record is malformed") from exc


def write_writing_style(
    slug: str,
    *,
    member: str,
    member_id: str,
    style: WritingStyle,
    guard: Callable[[], None] | None = None,
) -> None:
    """Store *style* as *member*'s record, or delete the record when it is empty.

    The owner's write path only. *member_id* is the Bot's member ID the caller resolved,
    the one *guard* checks: the record keeps it as its stable ID when it is the slug, so
    no second roster read decides what the record says. *guard* runs under the write
    lock right before the record changes, so two changes of the record cannot interleave
    with it; whatever it raises stops the write. ``OSError`` propagates.
    """
    from kiro_crew.members import _persist_member_record

    payload = None
    if not style.empty:
        payload = {
            "member": member,
            "member_id": slug if member_id == slug else "",
            "slug": slug,
            "enabled": style.enabled,
            "profile": style.profile,
            "examples": list(style.examples),
        }
    with writing_style_change(slug), _WRITE_LOCK:
        if guard is not None:
            guard()
        with _writing_style_written(slug):
            _persist_member_record(writing_style_path(slug), payload)


def delete_writing_style(slug: str, *, guard: Callable[[], None] | None = None) -> bool:
    """Delete the record at *slug*; whether one was there. ``OSError`` propagates.

    A record the gateway cannot reach raises and is never reported absent while it stays
    on disk (:func:`writing_style_on_disk`). *guard* runs as for
    :func:`write_writing_style`.
    """
    from kiro_crew.members import _persist_member_record

    path = writing_style_path(slug)
    with writing_style_change(slug), _WRITE_LOCK:
        if guard is not None:
            guard()
        if not writing_style_on_disk(slug):
            return False
        with _writing_style_written(slug):
            _persist_member_record(path, None)
    return True


def writing_style_on_disk(slug: str) -> bool:
    """Whether a record file is at *slug*. Blocking; ``OSError`` propagates.

    Only a ``FileNotFoundError`` reads as no record, so a record the gateway cannot
    reach raises rather than reads as absent.
    """
    # Not ``Path.exists()``: from Python 3.14 it is ``os.path.exists``, which reads a
    # path it cannot stat, such as one in a directory it may not search, as absent.
    try:
        writing_style_path(slug).stat()
    except FileNotFoundError:
        return False
    return True


def _fold(text: str) -> str:
    """*text* in :func:`~kiro_crew.search_fold.fold_text`'s fold, each whitespace run one space.

    That fold normalizes before and after the case fold, so an example saved with
    decomposed accents matches an answer that composes them, and the reverse. The ends
    are trimmed.
    """
    return _WHITESPACE.sub(" ", fold_text(text)).strip()


def echoes_owner_text(answer: str, draft: str, style: WritingStyle) -> bool:
    """Whether *answer* copies a run of the profile or an example *draft* did not hold.

    Unicode form, case and whitespace are folded in all four. A run is :data:`ECHO_RUN_CHARS`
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
