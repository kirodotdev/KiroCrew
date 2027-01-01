"""What the owner and admitted teammates taught about a Bot's notes: answers and rules.

``rfc-bots-learn-when-to-ping``, sections 3.1 to 3.5. ``deliver`` stamps a
Bot's note that can teach ``learn_bot`` (``dashboard/notification_coordinator.py``),
and the owner or an admitted teammate answers it Alert me, Show quietly or Hide in
the bell (stored as ``sooner``, ``later`` and ``not_needed``). When the last two answered notes from one Bot and one source (the
note's channel) carry the same answer, that pair gets the answer's rule, which
``deliver`` applies to the pair's later notes (:func:`apply_rule`):

==============  ==========  ==========================================
Answer          Rule        A later note from that Bot and source
==============  ==========  ==========================================
``sooner``      ``now``     a ``passive`` note becomes ``default``
``later``       ``digest``  lands ``passive`` and ``held`` (not bridged)
``not_needed``  ``silent``  lands ``silenced`` and ``passive``
==============  ==========  ==========================================

``notification_bot_rules.json`` in the data home holds::

    {"rules": [{"bot", "source", "rule", "since", "from": [ts, ts], "id"}],
     "answers": [{"bot", "source", "ts", "answer"}]}

Bot slugs, channel ids, answers, ISO times and note timestamps, never note text, and
at most two answers per pair. Only this store writes it, but the file is not sealed, so
a sandboxed process can write it too (``security.md``, "Learned Bot note rules"). The
store writes it with :func:`kiro_crew.atomic_write.atomic_write`, a temp file renamed
over it, so a write that fails leaves the previous record whole, and it renames a
damaged file aside before it writes a new one. An absent file, ``{}``, a document of
another shape, invalid JSON and an empty or torn file all read as no rules and no
answers, so a bad file means no rule applies, never a lost note. A row that is not
valid is dropped on read. A file that is there but cannot be read also reads as no
rules, and is left as it is: each write reads it again first and refuses with
:class:`BotRulesUnreadable` while it still cannot be read, so no write replaces rules
the store never read.
"""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import atomic_write, replace_with_retry
from kiro_crew.config.loader import config_dir
from kiro_crew.loop_lock import LoopBoundLock
from kiro_crew.user_json import loads_user_json

logger = logging.getLogger(__name__)

FILE_NAME = "notification_bot_rules.json"

#: Each answer, and the rule two answers in a row of it make.
RULE_FOR_ANSWER = {"sooner": "now", "later": "digest", "not_needed": "silent"}
ANSWERS = tuple(RULE_FOR_ANSWER)
RULES = tuple(RULE_FOR_ANSWER.values())

#: Longest source (a channel id) and note timestamp a row carries.
MAX_SOURCE_CHARS = 128
MAX_TS_CHARS = 64

#: Answered notes kept per (Bot, source): the two a rule is decided from.
_KEPT_ANSWERS = 2

#: The store neither writes nor reads past this bound, even if another process grows the file.
_MAX_RECORD_BYTES = 16 << 20

_Pair = tuple[str, str]


class BotRuleError(ValueError):
    """A Bot, source, note timestamp, answer or rule id the store refuses."""


class BotRulesUnreadable(OSError):
    """The rule file is there but cannot be read, so a write would replace rules unread."""


def _path() -> Path:
    return config_dir() / FILE_NAME


def feedback_on() -> bool:
    """Whether ``dashboard.note_feedback`` is on in the live config. Memory only.

    Before the config watcher holds a snapshot, the switch reads as off.
    """
    from kiro_crew.config import live

    cfg = live.snapshot()
    return cfg is not None and cfg.dashboard.note_feedback is True


def is_bot_slug(value: Any) -> bool:
    """Whether *value* is a well-formed Bot slug (``members.validate_slug``)."""
    # Deferred: the members package stays off the notification bus's import path.
    from kiro_crew.members import validate_slug

    try:
        validate_slug(value)
    except ValueError:
        return False
    return True


def _is_source(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_SOURCE_CHARS


def _is_ts(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= MAX_TS_CHARS


def _is_rule_id(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 32
        and all(character in "0123456789abcdef" for character in value)
    )


def _check_pair(bot: Any, source: Any) -> None:
    if not is_bot_slug(bot):
        raise BotRuleError("bot must be a Bot's slug")
    if not _is_source(source):
        raise BotRuleError(f"source must be a channel id of 1 to {MAX_SOURCE_CHARS} characters")


def apply_rule(note: dict[str, Any], rule: dict[str, Any] | None) -> None:
    """Shape *note* by its Bot's rule row for its source; ``None`` changes nothing.

    ``now`` raises only a ``passive`` note, and stamps the rule only then.
    """
    if rule is None:
        return
    kind = rule.get("rule")
    if kind == "now":
        if note.get("priority") == "passive":
            note["priority"] = "default"
            note["learned_rule"] = kind
            note["learned_rule_id"] = rule["id"]
    elif kind == "digest":
        note["priority"] = "passive"
        note["learned_rule"] = kind
        note["learned_rule_id"] = rule["id"]
        note["held"] = True
    elif kind == "silent":
        note["silenced"] = True
        note["priority"] = "passive"
        note["learned_rule"] = kind
        note["learned_rule_id"] = rule["id"]


def _rule_row(row: Any) -> dict[str, Any] | None:
    """*row* as a stored rule, or ``None`` when it is not a valid one."""
    if not isinstance(row, dict):
        return None
    bot, source, rule, since, taught_by, rule_id = (
        row.get(key) for key in ("bot", "source", "rule", "since", "from", "id")
    )
    if not (
        is_bot_slug(bot)
        and _is_source(source)
        and rule in RULES
        and _is_ts(since)
        and _is_rule_id(rule_id)
    ):
        return None
    if not isinstance(taught_by, list) or len(taught_by) != _KEPT_ANSWERS:
        return None
    if not all(_is_ts(ts) for ts in taught_by):
        return None
    return {
        "bot": bot,
        "source": source,
        "rule": rule,
        "since": since,
        "from": list(taught_by),
        "id": rule_id,
    }


def _answer_row(row: Any) -> dict[str, Any] | None:
    """*row* as a stored answer, or ``None`` when it is not a valid one."""
    if not isinstance(row, dict):
        return None
    bot, source, ts, answer = (row.get(key) for key in ("bot", "source", "ts", "answer"))
    if is_bot_slug(bot) and _is_source(source) and _is_ts(ts) and answer in ANSWERS:
        return {"bot": bot, "source": source, "ts": ts, "answer": answer}
    return None


def _answered(kept: tuple, row: dict[str, Any]) -> tuple:
    """A pair's window with *row* as its newest answer: one row per note, the last two notes."""
    return (*(held for held in kept if held["ts"] != row["ts"]), row)[-_KEPT_ANSWERS:]


def _parse(document: Any) -> tuple[dict[_Pair, dict[str, Any]], dict[_Pair, tuple]] | None:
    """The rules and answers *document* holds, or ``None`` when it is not the store's shape."""
    if not isinstance(document, dict):
        return None
    rule_rows, answer_rows = document.get("rules", []), document.get("answers", [])
    if not isinstance(rule_rows, list) or not isinstance(answer_rows, list):
        return None
    rules: dict[_Pair, dict[str, Any]] = {}
    for row in rule_rows:
        rule = _rule_row(row)
        if rule is not None:
            rules[(rule["bot"], rule["source"])] = rule
    answers: dict[_Pair, tuple] = {}
    for row in answer_rows:
        answer = _answer_row(row)
        if answer is None:
            continue
        pair = (answer["bot"], answer["source"])
        answers[pair] = _answered(answers.get(pair, ()), answer)
    return rules, answers


def _read_bytes(path: Path) -> bytes | None:
    """The record's bytes, or ``None`` when there is none. A link is never followed.

    The file is not sealed, so a sandboxed process can put a FIFO, directory or file
    of any size at its name. ``O_NONBLOCK`` keeps a FIFO open from blocking. ``fstat``
    refuses anything but a regular file and any file over 16 MiB. A bounded read
    refuses a file that grows past 16 MiB after that check. The descriptor is closed
    on every path.
    """
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    try:
        size = os.fstat(fd)
        if not stat.S_ISREG(size.st_mode):
            raise OSError(f"{path.name} is not a regular file")
        if size.st_size > _MAX_RECORD_BYTES:
            raise OSError(f"{path.name} is over {_MAX_RECORD_BYTES} bytes")
        chunks: list[bytes] = []
        total = 0
        while total <= _MAX_RECORD_BYTES:
            chunk = os.read(fd, _MAX_RECORD_BYTES + 1 - total)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > _MAX_RECORD_BYTES:
            raise OSError(f"{path.name} is over {_MAX_RECORD_BYTES} bytes")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read() -> tuple[dict[_Pair, dict[str, Any]], dict[_Pair, tuple], bool]:
    """``(rules, answers, damaged)`` from the file. Damaged: present but not a whole record.

    Raises ``OSError`` when the file is there but cannot be read.
    """
    path = _path()
    raw = _read_bytes(path)
    if raw is None:
        return {}, {}, False
    try:
        parsed = _parse(loads_user_json(raw.decode("utf-8")))
    except (ValueError, RecursionError):
        parsed = None
    if parsed is None:
        logger.warning(
            "%s is damaged or cut short; no learned Bot note rule applies",
            path,
        )
        return {}, {}, True
    return parsed[0], parsed[1], False


def _set_aside(path: Path, now: float) -> None:
    """Rename the damaged record to ``<name>.corrupt-<UTC stamp>`` before a new one is written.

    A rename that fails raises ``OSError``, so no write replaces bytes that were not
    kept. An absent or empty record holds nothing to keep.
    """
    try:
        if not os.lstat(path).st_size:
            return
    except FileNotFoundError:
        return
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    suffix = 1
    while os.path.lexists(target):
        target = path.with_name(f"{path.name}.corrupt-{stamp}-{suffix}")
        suffix += 1
    replace_with_retry(path, target)
    logger.warning(
        "%s could not be read; moved it to %s",
        path,
        target.name,
    )


def _copy_rule(rule: dict[str, Any]) -> dict[str, Any]:
    return {**rule, "from": list(rule["from"])}


class BotNoteRules:
    """The learned Bot note rules; ``DashboardState`` owns one as ``notification_bot_rules``.

    Readers (:meth:`rule_for`, :meth:`rules`) read memory with no lock, so the
    delivery path never waits on a writer's file write: a write builds new
    mappings, persists them, and only then rebinds them. A write that fails raises
    ``OSError`` and leaves memory as it was. Writers serialize on one lock.
    """

    def __init__(self, clock: Callable[[], float] = time.time, *, load: bool = True) -> None:
        """Read the file now, or with ``load=False`` only when :meth:`load` or a write runs."""
        self._clock = clock
        self._lock = threading.Lock()
        self._rules: dict[_Pair, dict[str, Any]] = {}
        self._answers: dict[_Pair, tuple] = {}
        self._damaged = False
        # Set until a read succeeds (not read yet, or the file is there but could not be
        # read): no rule applies, and each write reads the file again before it builds
        # on memory (_refuse_if_unreadable).
        self._unreadable = True
        # Held by the answer route from reading a note's answer until the note holds the
        # new one, so a second answer on the note is counted against the first.
        self.answering = LoopBoundLock()
        if load:
            self._load()

    def load(self) -> bool:
        """Read the file unless a read already succeeded; whether one has. Blocking: off the loop."""
        with self._lock:
            if self._unreadable:
                self._load()
            return not self._unreadable

    def _load(self) -> None:
        """Read the file into memory; a read that fails leaves memory empty and latched."""
        try:
            self._rules, self._answers, self._damaged = _read()
        except OSError:
            logger.warning(
                "Could not read %s; no learned Bot note rule applies, and answers and Undo "
                "are refused until it can be read",
                _path(),
                exc_info=True,
            )
            self._rules, self._answers, self._damaged = {}, {}, False
            self._unreadable = True
            return
        self._unreadable = False

    def _refuse_if_unreadable(self) -> None:
        """Read a file an earlier read could not, and raise while it still cannot. Under the lock."""
        if self._unreadable:
            self._load()
        if self._unreadable:
            raise BotRulesUnreadable(f"{_path()} cannot be read, so it was not changed")

    def rule_for(self, bot: str, source: Any) -> dict[str, Any] | None:
        """The rule row for *bot*'s notes from *source*, as a copy, or ``None``."""
        rule = self._rules.get((bot, source))
        return _copy_rule(rule) if rule is not None else None

    def rules(self) -> list[dict[str, Any]]:
        """Every rule, as copies, in the order they were first made."""
        return [_copy_rule(rule) for rule in self._rules.values()]

    def record_answer(
        self, bot: str, source: str, ts: str, answer: str, carried: str | None = None
    ) -> dict[str, Any] | None:
        """Count *answer* on the note *ts* from *bot* and *source*; the rule it made, else ``None``.

        This store alone decides which answers count: one answer per note, and the
        newest answer wins. The answer the pair's window holds for the note, or, for a
        note the window does not hold, its stored ``feedback`` (*carried*), changes
        nothing. Any other replaces the note's earlier answer and makes the note newest in
        the pair's window, which holds the pair's last two notes in answer order. When
        both carry the same answer, the pair's rule becomes that answer's rule, and its
        ``from`` is the window, so the note whose answer made it is last. One differing
        answer leaves a rule as it is. Returns the rule only when this call made it or
        replaced a different one. Raises
        :class:`BotRuleError` for an invalid argument, :class:`BotRulesUnreadable`
        while the file cannot be read, and ``OSError`` when the write fails; each
        leaves memory and the file unchanged.
        """
        _check_pair(bot, source)
        if not _is_ts(ts):
            raise BotRuleError(f"ts must be a note timestamp of 1 to {MAX_TS_CHARS} characters")
        if answer not in RULE_FOR_ANSWER:
            raise BotRuleError(f"answer must be one of {ANSWERS}")
        pair = (bot, source)
        with self._lock:
            self._refuse_if_unreadable()
            kept = self._answers.get(pair, ())
            # The window's answer for a note it holds; the note's own (carried) only
            # for a note it does not hold, which no rule is made from.
            if answer == next((held["answer"] for held in kept if held["ts"] == ts), carried):
                return None
            kept = _answered(kept, {"bot": bot, "source": source, "ts": ts, "answer": answer})
            rules = self._rules
            made = None
            if len(kept) == _KEPT_ANSWERS and kept[0]["answer"] == kept[1]["answer"]:
                rule = RULE_FOR_ANSWER[answer]
                current = rules.get(pair)
                if current is None or current["rule"] != rule:
                    made = {
                        "bot": bot,
                        "source": source,
                        "rule": rule,
                        "since": self._now(),
                        # The window, in answer order: the bell draws the rule line under
                        # its last note, the one whose answer made the rule.
                        "from": [held["ts"] for held in kept],
                        "id": uuid.uuid4().hex,
                    }
                    rules = {**rules, pair: made}
            self._store(rules, {**self._answers, pair: kept})
            return _copy_rule(made) if made is not None else None

    def remove(self, bot: str, source: str, rule_id: Any) -> bool:
        """Delete the pair's rule and its answers while that rule has *rule_id*.

        Raises :class:`BotRuleError` for an invalid argument, :class:`BotRulesUnreadable`
        while the file cannot be read, and ``OSError`` when the write fails; each leaves
        memory and the file unchanged.
        """
        _check_pair(bot, source)
        if not _is_rule_id(rule_id):
            raise BotRuleError("id must be 32 lower-case hexadecimal characters")
        pair = (bot, source)
        with self._lock:
            self._refuse_if_unreadable()
            current = self._rules.get(pair)
            if current is None or current["id"] != rule_id:
                return False
            self._store(
                {key: held for key, held in self._rules.items() if key != pair},
                {key: kept for key, kept in self._answers.items() if key != pair},
            )
            return True

    def _now(self) -> str:
        return datetime.fromtimestamp(self._clock(), timezone.utc).isoformat(timespec="seconds")

    def _store(self, rules: dict[_Pair, dict[str, Any]], answers: dict[_Pair, tuple]) -> None:
        """Persist *rules* and *answers*, then make them what readers see. Under the lock.

        A record over the cap raises ``OSError`` before anything is written.
        """
        document = {
            "rules": [_copy_rule(rule) for rule in rules.values()],
            "answers": [dict(held) for kept in answers.values() for held in kept],
        }
        path = _path()
        data = (json.dumps(document, indent=2, ensure_ascii=True) + "\n").encode("utf-8")
        if len(data) > _MAX_RECORD_BYTES:
            raise OSError(f"{path.name} would be over {_MAX_RECORD_BYTES} bytes")
        if self._damaged:
            _set_aside(path, self._clock())
        atomic_write(path, data)
        self._damaged = False
        self._rules, self._answers = rules, answers


__all__ = [
    "ANSWERS",
    "FILE_NAME",
    "RULES",
    "RULE_FOR_ANSWER",
    "BotNoteRules",
    "BotRuleError",
    "BotRulesUnreadable",
    "apply_rule",
    "feedback_on",
    "is_bot_slug",
]
