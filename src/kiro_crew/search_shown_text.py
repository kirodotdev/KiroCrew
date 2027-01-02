"""What chat search matches: a message's or title's redacted form, the text the
results show.

``redact`` is the costly step of a search that scans transcripts: on real chats it
takes about eight times as long as reading and folding the text, and it almost
never changes anything (one message in 84,000 on a 300-chat sample). The fold
memo cannot hold every chat, so the same text is redacted again on later
searches and after every write to its chat. :func:`shown_text` therefore keeps a
bounded memo keyed by a digest of the text: a text redaction left as it is costs
one digest the next time, and the few that redaction changed keep their
redacted form.

The memo describes one redaction, so it is keyed on what decides the redaction,
the way the display caches are (``dashboard/display_verdicts``): the loaded rule
table (``display_battery.LOADED_DIGEST``) and the owner's on/off setting as
published in this process (``redaction_seams.published_off`` and its publish
count, which moves on every flip, a round trip included), and the token-parameter
URL prefixes the installed platform context exempts
(``redaction._token_param_exempt_prefixes``, read as ``redact`` reads it). When any of them
changes the memo is emptied, and an answer computed across a change is not
kept. A call where the credential pass stands down for its caller
(``redaction_switch.credential_pass_bypassed``) neither reads nor fills it.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from types import ModuleType

from kiro_crew.platform.context import _redact_degrades, current_context, redact_via_context
from kiro_crew.search_fold import fold_text
from kiro_crew.security import redact

#: Bytes the digests of texts ``redact`` left unchanged may hold.
CLEAN_MEMO_BYTES = 16 * 1024 * 1024
#: What one digest costs in a ``set``: the int object and its share of the
#: table, measured with tracemalloc on CPython 3.12 (an ``OrderedDict`` entry
#: costs about 117).
CLEAN_ENTRY_BYTES = 64
#: Texts ``redact`` changed, by digest, with their redacted form.
CHANGED_MEMO_MAX = 4_096
#: Total characters in kept redacted forms; oldest dropped first.
CHANGED_MEMO_CHARS = 8 * 1024 * 1024
#: Longer redacted forms are returned in full without being kept.
CHANGED_TEXT_MAX_CHARS = 256 * 1024


class _CleanDigests:
    """Digests in two generations of sets, bounded by ``CLEAN_MEMO_BYTES``.

    A set costs about half of what an ``OrderedDict`` does per digest. In place
    of moving each hit to the end, a hit in the older set is copied to the
    newer one, and when the newer one is full the older one is dropped whole.
    So a digest read in each generation survives, and one left unread for two
    generations is dropped. Callers hold ``_lock``.
    """

    __slots__ = ("_new", "_old")

    def __init__(self) -> None:
        self._new: set[int] = set()
        self._old: set[int] = set()

    def __contains__(self, key: int) -> bool:
        if key in self._new:
            return True
        if key in self._old:
            self.add(key)
            return True
        return False

    def add(self, key: int) -> None:
        self._new.add(key)
        if len(self._new) * CLEAN_ENTRY_BYTES * 2 >= CLEAN_MEMO_BYTES:
            self._old = self._new
            self._new = set()

    def __len__(self) -> int:
        return len(self._new) + len(self._old)

    def clear(self) -> None:
        self._new.clear()
        self._old.clear()


_lock = threading.Lock()
_clean = _CleanDigests()
_changed: OrderedDict[int, str] = OrderedDict()
_changed_chars = 0
_memo_epoch: tuple[object, ...] | None = None


#: A per-process key, so no text can be crafted to share another text's digest.
_DIGEST_KEY = os.urandom(16)


def _digest(text: str) -> int:
    raw = hashlib.blake2b(
        text.encode("utf-8", "surrogatepass"), digest_size=8, key=_DIGEST_KEY
    ).digest()
    return int.from_bytes(raw, "big")


_epoch_modules: tuple[ModuleType, ...] | None = None  # process-cache-ok: module objects only


def _epoch_sources() -> tuple[ModuleType, ...]:
    """The modules the epoch and the bypass check read, imported on first use.

    A search reads the epoch once per title, and the imports cost more than the
    epoch's own reads. Each call still reads the modules' attributes, so a changed
    rule table, setting or prefix list is seen on the very next title.
    """
    global _epoch_modules
    if _epoch_modules is None:
        from kiro_crew import redaction_seams
        from kiro_crew.dashboard import display_battery
        from kiro_crew.security import redaction, redaction_switch

        _epoch_modules = (display_battery, redaction_seams, redaction, redaction_switch)
    return _epoch_modules


def redaction_epoch() -> tuple[object, ...]:
    """What the memo's answers depend on besides the text itself."""
    display_battery, redaction_seams, redaction, _switch = _epoch_sources()
    return (
        display_battery.LOADED_DIGEST,
        redaction_seams.published_off(),
        redaction_seams.generation(),
        redaction._token_param_exempt_prefixes(),
    )


def _bypassed() -> bool:
    return bool(_epoch_sources()[3].credential_pass_bypassed())


#: Shown in place of a text the added rules failed on, or that could not be read again.
WITHHELD = "[REDACTED]"


def rules_added() -> bool:
    """Whether the installed edition adds redaction rules, or could not be composed. A result
    is then cut from its whole message, read again: a rule can need a label a cut drops."""
    from kiro_crew.platform.defaults import DefaultCredentialPolicy

    try:
        return type(current_context().credentials) is not DefaultCredentialPolicy
    except Exception:  # noqa: BLE001 -- ``installed_text`` then withholds the text
        return True


def installed_text(text: str) -> str:
    """The whole *text* under the core and the added rules, or :data:`WITHHELD`: when the added
    rules fail, when they find more once white space is folded, or when the order of the two
    matters, since one then hides from the other the label it needs. A policy that runs the core rules itself gives one answer in both orders.
    """
    if not rules_added():
        return redact(text)
    before = _redact_degrades()
    try:
        shown = redact(redact_via_context(text))
        agreed = shown == redact_via_context(redact(text))
        flat = " ".join(shown.split())  # as an excerpt shows it: that can join a label
        agreed = agreed and redact_via_context(flat) == flat
    except Exception:  # noqa: BLE001 -- the core rules alone could leave a value in it
        return WITHHELD
    return shown if agreed and _redact_degrades() == before else WITHHELD


def shown_text(text: str) -> str:
    """*text* after ``redact``, from the memo when it was redacted before under
    the same rules and setting."""
    if _bypassed():
        return redact(text)
    key = _digest(text)
    epoch = redaction_epoch()
    with _lock:
        found = _recalled(key, text, epoch)
        if found is not None:
            return found
    shown = redact(text)
    with _lock:
        # A flip while this text was redacted: the answer is returned, not kept.
        if _memo_epoch != epoch or redaction_epoch() != epoch:
            return shown
        _keep(key, text, shown)
    return shown


def _align(epoch: tuple[object, ...]) -> None:
    """Empty a memo made under another epoch than *epoch*. Callers hold ``_lock``."""
    global _memo_epoch, _changed_chars
    if epoch != _memo_epoch:
        _clean.clear()
        _changed.clear()
        _changed_chars = 0
        _memo_epoch = epoch


def _recalled(key: int, text: str, epoch: tuple[object, ...]) -> str | None:
    """The memo's answer for *text* under *epoch*. Callers hold ``_lock``."""
    _align(epoch)
    if key in _clean:
        return text
    return _changed.get(key)


def _keep(key: int, text: str, shown: str) -> None:
    """Remember that *text* is shown as *shown*. Callers hold ``_lock``."""
    global _changed_chars
    if shown == text:
        _clean.add(key)
    elif len(shown) <= CHANGED_TEXT_MAX_CHARS and key not in _changed:
        _changed[key] = shown
        _changed_chars += len(shown)
        while len(_changed) > CHANGED_MEMO_MAX or _changed_chars > CHANGED_MEMO_CHARS:
            _, dropped = _changed.popitem(last=False)
            _changed_chars -= len(dropped)


# ---- titles redacted once for every process -------------------------------------------
#
# Each process that searches redacts every chat title it lists once, which the memo
# above keeps only for that process. The gateway therefore saves each title's redacted
# form beside its listing row (``history_listing_store``), under :func:`title_marker`,
# and a process that loads the rows puts those forms in its own memo (:func:`seed`)
# when its marker is the same. Only the redacted form is ever saved, and a form is used
# only for the exact title it was made from (:func:`title_digest`).

#: Titles the gateway redacts in one go before it pauses for the other threads.
FILL_BATCH = 32
#: The pause between two batches.
FILL_PAUSE_SECS = 0.002


def title_marker() -> str | None:
    """What a saved redacted title depends on, or None when none may be saved or used.

    The loaded rule table, the installed credential policy (its class and its package's
    version) and the token-parameter prefixes it exempts: ``redact`` reads all three. None
    while the owner's redaction is off in this process, while the credential pass stands
    down for the caller, or when the rules or the policy cannot be read.
    """
    if _bypassed():
        return None
    display_battery, redaction_seams, redaction, _switch = _epoch_sources()
    digest = display_battery.LOADED_DIGEST
    if redaction_seams.published_off() or digest is None:
        return None
    try:
        kind = type(current_context().credentials)
        package = sys.modules.get(kind.__module__.partition(".")[0])
        prefixes = list(redaction._token_param_exempt_prefixes())
    except Exception:  # noqa: BLE001 -- unknown rules: the titles are redacted live
        return None
    policy = f"{kind.__module__}.{kind.__qualname__}@{getattr(package, '__version__', '')}"
    payload = json.dumps([digest.hex(), policy, prefixes], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def title_digest(title: str) -> str:
    """The digest a saved redacted form names its title by, the same in every process."""
    return hashlib.sha256(title.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def remembered_title(title: str) -> str | None:
    """*title*'s redacted form when this process's memo holds it, else None. Redacts nothing."""
    if not title or _bypassed():
        return None
    with _lock:
        return _recalled(_digest(title), title, redaction_epoch())


def fill_titles(titles: Iterable[str], should_stop: Callable[[], bool]) -> None:
    """Redact each title the memo lacks, :data:`FILL_BATCH` at a time with a pause between.

    For a worker thread of the gateway, so the forms its next save writes are in the memo.
    Stops when *should_stop* answers True.
    """
    done = 0
    for title in titles:
        if not title or remembered_title(title) is not None:
            continue
        if should_stop():
            return
        shown_text(title)
        done += 1
        if done % FILL_BATCH == 0:
            time.sleep(FILL_PAUSE_SECS)


def seed(marker: object, titles: Iterable[tuple[str, str, str]]) -> int:
    """Put saved ``(title, digest, redacted form)`` triples in the memo; how many were put.

    Nothing is put unless *marker* is this process's :func:`title_marker`. A triple whose
    digest is not its title's is skipped: that form was made from another title.
    """
    current = title_marker()
    if current is None or marker != current:
        return 0
    epoch = redaction_epoch()
    put = 0
    with _lock:
        _align(epoch)
        for title, digest, shown in titles:
            if title and isinstance(shown, str) and digest == title_digest(title):
                _keep(_digest(title), title, shown)
                put += 1
    return put


def shown_title(title: object) -> str:
    """A chat title as search matches it: redacted, the way the results show it."""
    return shown_text(title) if isinstance(title, str) and title else ""


def shown_title_folded(title: object) -> str:
    """:func:`shown_title`, folded by :func:`~kiro_crew.search_fold.fold_text`."""
    return fold_text(shown_title(title))


def on_shown_title(match: Callable[[str], bool]) -> Callable[[str], bool]:
    """*match* applied to a title's redacted form."""
    return lambda title: match(shown_title(title))


__all__ = [
    "fill_titles",
    "on_shown_title",
    "redaction_epoch",
    "remembered_title",
    "seed",
    "title_digest",
    "title_marker",
    "shown_text",
    "shown_title",
    "shown_title_folded",
]
