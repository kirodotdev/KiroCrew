"""The kinds of item a sync pass knows, defined once.

An item of Crew's own memory takes part in three things: a pass sends it up, a pass
applies here the delete the person made in Kiro Files, and a restore rebuilds it in a
new home. The pass's reader (:meth:`.local.StoreLocal.items`), the record builder
(:func:`.records.put_input`), the local delete (:meth:`.local.StoreLocal.delete`) and
the restore decode (:mod:`.restore_stores`, :mod:`.restore_episode`) all ask this
module what an item is, so none of them holds its own list of ids or kinds.

**A kind is sent only when both ways back exist** (:attr:`Kind.sent`): the delete and
the restore. A kind with one of them missing is listed here with the reason and is
never sent, so Kiro Files never shows a memory that cannot be deleted from Crew, and a
snapshot never holds a record the restore refuses (it refuses the whole snapshot).

=============  =========================  ===================  ======================  ===================
Kind           Item ids                   The record carries   A cloud delete here     Restore
=============  =========================  ===================  ======================  ===================
lesson         ``lesson:lesson.<slug>``   text, stored value   the provider's delete   the semantic row
fact           ``fact:<built-in key>``    text, stored value   the provider's delete   the semantic row
episode        ``episode:<id>``           text, native fields  the provider's delete   the episodic row
document       ``doc:preferences``,       text                 the store's writer      the Markdown file
               ``doc:projects``                                writes the blank form
history day    ``doc:history.<day>``      text                 the day is emptied      the day's file or
                                                                                       history row
file lesson    ``lesson:jsonl.<digest>``  not sent             the provider's delete   none
custom fact    ``fact:<other key>``       not sent             the provider's delete   none
=============  =========================  ===================  ======================  ===================

An item that matches no kind is not sent either: a new kind of item is sent from the
day it is listed here with both ways back, and not before.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeVar

#: How a record carries an item (:attr:`Kind.carry`).
CARRY_VALUE = "value"  # the text, and the value JSON the store holds for the row
CARRY_EPISODE = "episode"  # the text, and the row's native fields and recall validity
CARRY_TEXT = "text"  # the text alone: a Markdown document or history day

#: How a delete made in Kiro Files is applied here (:attr:`Kind.delete`).
DELETE_BY_ID = "by_id"  # the provider's own delete of the row or the file row
DELETE_DOCUMENT = "document"  # the store's document writer writes the blank form
DELETE_HISTORY_DAY = "history_day"  # the store's history writer empties the day

#: How a restore rebuilds an item from its record (:attr:`Kind.restore`).
RESTORE_SEMANTIC = "semantic"
RESTORE_EPISODE = "episode"
RESTORE_DOCUMENT = "document"
RESTORE_HISTORY_DAY = "history_day"

#: Where the store keeps the tombstone of an item Crew itself removed (:attr:`Kind.tombstone`).
TOMBSTONE_SEMANTIC = "semantic"
TOMBSTONE_EPISODIC = "episodic"

#: The two Markdown documents of a store, in the order a store lists them.
DOCUMENT_NAMES = ("preferences", "projects")

# A restored home has the built-in key namespaces only; these are the keys its
# semantic table takes (at most 100 characters, no empty segment).
_BUILT_IN_KEY = r"(?=.{1,100}$)(?!.*\.\.)(?:%s)\.[a-z0-9_.]*[a-z0-9]"


@dataclass(frozen=True)
class Kind:
    """One kind of item: which items it is, and what each of the three paths does with it."""

    name: str
    #: The provider kinds its items have.
    item_kinds: frozenset[str]
    #: The whole item id; group 1 is the item's key within the kind.
    ids: re.Pattern[str]
    carry: str
    #: ``None`` when the store has no operation that applies a cloud delete.
    delete: str | None
    #: ``None`` when a restored home has no form for the item.
    restore: str | None
    #: ``None`` for a file-backed item: its removal leaves nothing behind to read.
    tombstone: str | None = None
    #: Meta the restore refuses a record without; an item that lacks it is not sent.
    needs: frozenset[str] = frozenset()
    #: For a kind that is not sent: the way back that is missing, and why.
    not_sent_because: str = ""

    @property
    def sent(self) -> bool:
        """Whether a pass sends this kind: only with both ways back."""
        return self.delete is not None and self.restore is not None

    def key(self, item_id: str) -> str:
        """The part of *item_id* that names the item within this kind."""
        match = self.ids.fullmatch(item_id)
        if match is None:
            raise ValueError(f"not a {self.name} id")
        return match.group(1)


LESSON = Kind(
    name="lesson",
    item_kinds=frozenset(("rule", "finding")),
    ids=re.compile("lesson:(" + _BUILT_IN_KEY % "lesson" + ")"),
    carry=CARRY_VALUE,
    delete=DELETE_BY_ID,
    restore=RESTORE_SEMANTIC,
    tombstone=TOMBSTONE_SEMANTIC,
)
FACT = Kind(
    name="fact",
    item_kinds=frozenset(("fact", "preference")),
    ids=re.compile("fact:(" + _BUILT_IN_KEY % "user|pref|project" + ")"),
    carry=CARRY_VALUE,
    delete=DELETE_BY_ID,
    restore=RESTORE_SEMANTIC,
    tombstone=TOMBSTONE_SEMANTIC,
)
EPISODE = Kind(
    name="episode",
    item_kinds=frozenset(("episode",)),
    ids=re.compile(r"episode:(\S+)"),
    carry=CARRY_EPISODE,
    delete=DELETE_BY_ID,
    restore=RESTORE_EPISODE,
    tombstone=TOMBSTONE_EPISODIC,
    # "active" on the cloud record does not prove the episode is still recalled here.
    needs=frozenset(("crew.record_meta",)),
)
DOCUMENT = Kind(
    name="document",
    item_kinds=frozenset(("document",)),
    ids=re.compile("doc:(" + "|".join(DOCUMENT_NAMES) + ")"),
    carry=CARRY_TEXT,
    delete=DELETE_DOCUMENT,
    restore=RESTORE_DOCUMENT,
)
HISTORY_DAY = Kind(
    name="history day",
    item_kinds=frozenset(("summary",)),
    ids=re.compile(r"doc:history\.([0-9]{4}-[0-9]{2}-[0-9]{2})", re.ASCII),
    carry=CARRY_TEXT,
    delete=DELETE_HISTORY_DAY,
    restore=RESTORE_HISTORY_DAY,
)
FILE_LESSON = Kind(
    name="file lesson",
    item_kinds=frozenset(("rule", "finding")),
    ids=re.compile(r"lesson:(jsonl\..+)"),
    carry=CARRY_TEXT,
    delete=DELETE_BY_ID,
    restore=None,
    not_sent_because=(
        "restore: a restored home keeps lessons in its index and has no lessons file. "
        "The row's id is a digest of the whole row and the file keeps no tombstone, so "
        "an edited or removed row leaves its earlier record live, and a restore would "
        "bring that record back as a lesson the person changed or removed."
    ),
)
CUSTOM_FACT = Kind(
    name="custom fact",
    item_kinds=frozenset(("fact", "preference")),
    ids=re.compile(r"fact:(.+)"),
    carry=CARRY_VALUE,
    delete=DELETE_BY_ID,
    restore=None,
    not_sent_because=(
        "restore: the key's namespace comes from this home's own configuration, which "
        "a restore does not copy, so the new home's semantic table refuses the key."
    ),
)

#: The kinds a store keeps as Markdown text, read together from one guarded read.
MARKDOWN: tuple[Kind, ...] = (DOCUMENT, HISTORY_DAY)

#: Every kind, in the order an id is matched: a narrower id comes before a wider one.
KINDS: tuple[Kind, ...] = (LESSON, FILE_LESSON, FACT, CUSTOM_FACT, EPISODE, DOCUMENT, HISTORY_DAY)

#: The provider kinds of the items a pass sends.
SENT_ITEM_KINDS: frozenset[str] = frozenset().union(*(k.item_kinds for k in KINDS if k.sent))


def of_id(item_id: str) -> Kind | None:
    """The kind *item_id* belongs to, or ``None`` for an id of no known kind."""
    for kind in KINDS:
        if kind.ids.fullmatch(item_id):
            return kind
    return None


def classify(item_kind: str, item_id: str) -> Kind | None:
    """The kind of the item with this provider kind and id, or ``None`` when they name none."""
    kind = of_id(item_id)
    return kind if kind is not None and item_kind in kind.item_kinds else None


_Handler = TypeVar("_Handler")


def handlers(aspect: str, table: Mapping[str, _Handler]) -> Mapping[str, _Handler]:
    """*table*, once it implements exactly the operations the kinds name for *aspect*.

    Each module that carries out one aspect (``delete``, ``restore``, ``tombstone``)
    builds its table through this, so a kind that names an operation nobody
    implements, or a handler no kind names, stops the import.
    """
    named = {getattr(kind, aspect) for kind in KINDS} - {None}
    if named != table.keys():
        raise RuntimeError(f"sync {aspect} handlers do not match the kinds: {sorted(named)}")
    return table


# ── a document that holds nothing ────────────────────────────────────────────


def blank_documents(private: bool, name: str) -> tuple[str, ...]:
    """The texts of the document *name* that hold nothing of the person's.

    The first is the one a cloud delete writes. For the Global store both writers keep
    the text a new home is seeded with. A crewmate's profile writer keeps a projects
    profile under the ``# Active Projects`` heading, so that heading alone is the form
    it can write; a new member's own heading is the other form a pass meets.
    """
    if name not in DOCUMENT_NAMES:
        raise ValueError("not a memory document")
    if not private:
        from kiro_crew.memory import _DEFAULT_PREFERENCES, _DEFAULT_PROJECTS

        return (_DEFAULT_PREFERENCES if name == "preferences" else _DEFAULT_PROJECTS,)
    if name == "preferences":
        return ("# Member Preferences\n",)
    return ("# Active Projects\n", "# Member Projects\n")


def new_member_document(name: str) -> str:
    """The text a new crewmate's store holds for the document *name*."""
    return blank_documents(True, name)[-1]


def is_blank_document(private: bool, name: str, text: str) -> bool:
    """Whether *text* is the document *name* with nothing saved in it."""
    stripped = text.strip()
    return not stripped or any(stripped == form.strip() for form in blank_documents(private, name))
