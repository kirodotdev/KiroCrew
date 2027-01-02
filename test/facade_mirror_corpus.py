"""The one pass over the test trees that the facade-mirror corpus guards share: which
files spell a mirrored facade or an owner, what the regular expressions read in each, and
the patch events of each file whose syntax tree a scan needs.

The pass reads with the tables it is given (:class:`CorpusTables`). The guards in
``test_facade_mirror_guards.py`` give it the tables their facade discovery finds, and
importing that module runs the discovery, which imports every mirrored facade. This
module does not import it, so the pass's count tests in
``test_facade_mirror_guards_work_budget.py`` run on synthetic tables, and a CI shard that
holds them but not the guards runs no discovery.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

import facade_mirror_scan
from facade_mirror_scan import (
    PatchSite,
    _admitted,
    _mentions,
    may_create,
    names_by_target,
    needs_syntax_tree,
    patch_events,
    text_patched_names,
)


@dataclasses.dataclass(frozen=True)
class CorpusTables:
    """The tables a corpus pass reads with: *spellings* maps each spelling of a mirrored
    facade to that facade, and *owners* maps each owner module to its facade."""

    spellings: Mapping[str, str]
    owners: Mapping[str, str]

    @functools.cached_property
    def names(self) -> tuple[str, ...]:
        """Every family member: each spelling of a facade, and each owner."""
        return (*self.spellings, *self.owners)

    @functools.cached_property
    def scan(self) -> tuple[tuple[str, str], ...]:
        """One spelling table for every corpus scan -- each facade's spellings and each
        owner's own name -- so each test file is parsed once for all of them."""
        return tuple(sorted({**self.spellings, **{o: o for o in self.owners}}.items()))


@dataclasses.dataclass(frozen=True)
class CorpusFile:
    """What the guards' three corpus scans need from one test-tree file that spells a
    mirrored facade or an owner. The file's text is not kept: about 6,000 of them hold
    over 130 MiB of source, which an xdist worker would otherwise carry to its end."""

    path: str
    #: :func:`_admitted`: the create=True scan counts this file as measured.
    admitted: bool
    #: Admitted, and :func:`may_create` says it may pass ``create`` to a patch.
    create_candidate: bool
    #: :func:`parsed_for_the_corpus`: its events feed the guards' ``_corpus_events``.
    routed: bool
    #: :func:`tree_events`, read by this pass for a create candidate only; the events of
    #: every other routed file are read by :func:`read_later` (:func:`file_events`).
    events: tuple[PatchSite, ...]
    #: :func:`text_patched_names`: the regular expressions' half of
    #: :func:`routed_patched_names` for this file.
    patched: dict[str, frozenset[str]]
    #: :func:`needs_syntax_tree`: the tree's half of :func:`routed_patched_names` reads it.
    tree_read: bool


def tree_events(text: str, tables: CorpusTables) -> tuple[PatchSite, ...]:
    """:func:`patch_events` of *text* with the *tables*' scan table; none when it does not
    parse."""
    try:
        return tuple(patch_events(text, dict(tables.scan)))
    except SyntaxError:
        return ()


def read_corpus_file(path: str, text: str, tables: CorpusTables) -> CorpusFile:
    """One file's :class:`CorpusFile`, parsing *text* only for the create=True census.

    Every corpus guard waits for this pass over the whole test tree, and the census is the
    only scan that needs a file's tree before its own test runs, so it is the only tree
    read here. The namespace, owner and reach scans read the other routed files' trees
    with :func:`read_later`, when the first of them asks."""
    spellings = tables.spellings
    admitted = _admitted(text, spellings)
    create_candidate = admitted and may_create(text)
    patched = text_patched_names(text, spellings)
    return CorpusFile(
        path,
        admitted,
        create_candidate,
        parsed_for_the_corpus(text, spellings, tables.owners),
        tree_events(text, tables) if create_candidate else (),
        {facade: frozenset(names) for facade, names in patched.items()},
        needs_syntax_tree(text, spellings),
    )


def corpus_record(path: str, text: str, tables: CorpusTables) -> CorpusFile | None:
    """:func:`read_corpus_file` of a file that spells a family member, ``None`` of another.
    ``facade_mirror_scan``'s per-text caches are dropped after it, so no text outlives its
    own reading."""
    spells = bool(tables.names) and _mentions(text, tables.names)
    record = read_corpus_file(path, text, tables) if spells else None
    facade_mirror_scan.clear_text_caches()
    return record


def corpus_records(
    paths: Iterable[Path],
    root: Path,
    tables: CorpusTables,
    record_of: Callable[[str, str, CorpusTables], CorpusFile | None] = corpus_record,
) -> tuple[CorpusFile, ...]:
    """The record of each of *paths* that spells a family member, one text at a time. The
    guards pass a *record_of* that keeps its answers between runs."""
    below_root = len(f"{root.as_posix()}/")
    found = []
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        record = record_of(path.as_posix()[below_root:], text, tables)
        if record is not None:
            found.append(record)
    return tuple(found)


def parsed_for_the_corpus(text: str, spellings: Mapping[str, str], owners: Iterable[str]) -> bool:
    """Whether a corpus file is read by :func:`patch_events` as well as by regular expressions.

    When the regular expressions cannot fully read its patches of a facade
    (:func:`needs_syntax_tree`), when it writes a namespace dict or names an owner (the two
    scans that need each site's line), or when it may pass ``create`` to a patch. Every
    other file is read by :func:`text_patched_names` alone, which is where the cost of
    these guards goes when a facade is spelled in hundreds of test files.
    """
    return (
        needs_syntax_tree(text, spellings)
        or (("__dict__" in text or "vars(" in text) and _mentions(text, spellings))
        or _mentions(text, owners)
        or (_admitted(text, spellings) and may_create(text))
    )


def routed_patched_names(
    texts: Iterable[tuple[str, str]],
    spellings: Mapping[str, str],
    events_of: Callable[[str, str], Iterable[PatchSite]],
) -> dict[str, set[str]]:
    """Facade -> every name *texts* patch through it: the regular expressions' reading of
    every file, and the syntax tree's (*events_of*) of each file routed to it."""
    found: dict[str, set[str]] = {}
    targets = set(spellings.values())
    for path, text in texts:
        for facade, names in text_patched_names(text, spellings).items():
            found.setdefault(facade, set()).update(names)
        if needs_syntax_tree(text, spellings):
            for facade, names in names_by_target(events_of(path, text), targets).items():
                found.setdefault(facade, set()).update(names)
    return found


def read_later(
    records: Iterable[CorpusFile],
    root: Path,
    tables: CorpusTables,
    events_of: Callable[[str, CorpusTables], tuple[PatchSite, ...]] = tree_events,
) -> dict[str, tuple[PatchSite, ...]]:
    """Path -> :func:`tree_events` of each routed file in *records* whose tree
    :func:`read_corpus_file` did not read, its text read again from under *root*. The
    guards pass an *events_of* that keeps its answers between runs."""
    found: dict[str, tuple[PatchSite, ...]] = {}
    for record in records:
        if record.routed and not record.create_candidate:
            text = (root / record.path).read_text(encoding="utf-8", errors="replace")
            found[record.path] = events_of(text, tables)
    return found


def file_events(
    record: CorpusFile, later: Mapping[str, tuple[PatchSite, ...]]
) -> tuple[PatchSite, ...]:
    """Every patch the routed file *record* makes on a family member, wherever its tree
    was read (*later* is :func:`read_later`'s reading)."""
    return record.events if record.create_candidate else later[record.path]


def record_patched_names(
    record: CorpusFile, later: Mapping[str, tuple[PatchSite, ...]], tables: CorpusTables
) -> dict[str, set[str]]:
    """What :func:`routed_patched_names` reads in the file *record*: its regular expression
    reading, and its tree's reading when the router sends it there."""
    found = {facade: set(names) for facade, names in record.patched.items()}
    if record.tree_read:
        facades = set(tables.spellings.values())
        for facade, names in names_by_target(file_events(record, later), facades).items():
            found.setdefault(facade, set()).update(names)
    return found
