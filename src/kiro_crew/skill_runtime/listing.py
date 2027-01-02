"""One catalog row per enumerated skill: metadata, size, usage and the ``owned`` hint.

``list_skills`` reads metadata only through the loader's choke-point readers,
reuses a persisted metadata row while its stat fingerprint matches, and reuses
the fingerprints the catalog walk took, so on a process that walked, a warm turn
takes no stat for an unmapped row. Large catalogs are read in bounded batches on a small pool.
Also holds the byte-identical duplicate filter the directory and search apply.
"""

from __future__ import annotations

import functools
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from itertools import batched
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader, _ScopedSkillEntry

logger = logging.getLogger("kiro_crew.skills")


# One unreadable SKILL.md costs its own row, never the index. The listing runs
# on every chat turn and every Skills-page poll, and a failed read is never
# cached, so without a bound a persistent bad file would write the same line
# every few seconds. The bounded cache warns about once per (file, stat
# fingerprint, problem): an unchanged bad file does not repeat, and a re-saved
# one -- a new mtime -- earns a fresh line, so the operator who fixes it wrongly
# twice hears about it twice. Same shape as the HTML-page refusal's bound.
@functools.lru_cache(maxsize=256)
def _warn_unreadable_skill(path: str, fingerprint: str, problem: str) -> None:
    logger.warning("Skipping skill whose SKILL.md could not be read: %s (%s)", path, problem)


# ``inclusion: always`` is the steering key: a skill that carries it instead of
# ``always: true`` stays on demand, so say so once per saved file, bounded as above.
@functools.lru_cache(maxsize=256)
def _warn_inclusion_ignored(path: str, fingerprint: str) -> None:
    logger.warning(
        "Skill %s sets inclusion: always, which only steering files read; "
        "add always: true to inject it into every session",
        path,
    )


#: Who wants to hear that a listed file could not be read just now. A context variable,
#: because one loader serves many listings at once; the pool's reads run in a copy of it.
_UNREAD: ContextVar[Callable[[], None] | None] = ContextVar("skill_listing_unread", default=None)


@contextmanager
def telling_unread(tell: Callable[[], None]) -> Iterator[None]:
    """Until the block ends, call *tell* for each row this context's reads have to leave out
    because its file could not be read just now."""
    token = _UNREAD.set(tell)
    try:
        yield
    finally:
        _UNREAD.reset(token)


def _tell_unread(skill_file: Path, exc: OSError | ValueError) -> None:
    """Pass *exc* on, unless it lasts: the name is none, or a link whose target is gone.

    A file gone since the walk that listed it counts: an update puts a skill's folder aside
    for a moment, and it may come back with every stamp it had.
    """
    tell = _UNREAD.get()
    if tell is None or not isinstance(exc, OSError):
        return
    gone = isinstance(exc, (FileNotFoundError, NotADirectoryError))
    if not gone or not os.path.lexists(skill_file):
        tell()


def _warning_fingerprint(skill_file: Path, *, within: str | None) -> str:
    """The stat fingerprint the warning bound keys on, one for every unconfined reader.

    Taken HERE, when the read has already failed, never handed in by the
    caller: the listing's own fingerprint is the catalog walk's until the next
    walk, so a bad file re-saved out of band would keep its old identity and
    the fresh line the operator is promised would wait for the refresh. A stat
    on a failure only, so the hot path pays nothing, and it is the same
    ``body_fingerprint`` string the listing and the catalog walk build (the
    bare stat, without a mapped row's root suffix). One turn runs both the
    listing and the matcher over the same file; with one key they warn once
    between them. A confined row is never stat'ed by path (its reader is
    descriptor-pinned) and never fails here, and a path the stat itself refuses
    keys on the empty string, as the listing's own failed stat does.
    """
    if within is not None:
        return ""
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    try:
        return sk.body_fingerprint(skill_file) or ""
    except ValueError:  # a path no filesystem holds, such as an embedded NUL byte
        return ""


def _readable_frontmatter(
    loader: SkillsLoader,
    skill_file: Path,
    *,
    within: str | None,
    mtime: float | None = None,
    canonical_root: str | None = None,
) -> dict[str, str] | None:
    """Frontmatter for a READER, or ``None`` when the row must be dropped.

    The unconfined metadata read is strict on purpose: writers share it and
    must never rewrite metadata they could not decode, so
    ``_cached_frontmatter`` raises rather than guessing. A reader has the
    opposite duty -- the index it is building, or the turn it is serving, must
    not die on one file -- so every reader on the per-turn path takes its
    metadata through here: the listing, the trigger matcher, the two
    renderers of its matches, the always-on lister and the auto-skill dedupe.
    A SKILL.md that is not UTF-8 (a UTF-16 file
    PowerShell wrote, say) or that cannot be opened costs its own row, with one
    warning naming the file and the problem, and the caller skips it. A
    confined row never raises here (its reader already degrades), so the call
    is uniform. ``None`` means "already warned about; drop it".

    The warning keys on a stat taken at the failure (see
    ``_warning_fingerprint``), so every reader keys the bound the same way and
    a re-saved file earns its fresh line at once.
    """
    try:
        return loader._cached_frontmatter(
            skill_file, mtime=mtime, within=within, canonical_root=canonical_root
        )
    except UnicodeDecodeError as exc:
        _warn_unreadable_skill(
            str(skill_file),
            _warning_fingerprint(skill_file, within=within),
            f"not UTF-8 text: {exc}; re-save it as UTF-8",
        )
        return None
    except (OSError, ValueError) as exc:
        # A file that vanished or cannot be opened between enumeration and
        # this read: the unconfined reader raises rather than refuses (see
        # ``_read_enumerated_skill_bytes``), and a reader degrades.
        _tell_unread(skill_file, exc)
        _warn_unreadable_skill(
            str(skill_file),
            _warning_fingerprint(skill_file, within=within),
            str(exc) or type(exc).__name__,
        )
        return None


def _dedupe_identical_skills(skills: list[dict]) -> list[dict]:
    """Drop later rows that are verified byte-identical copies of an earlier row.

    Two stages, so correctness never rests on a metadata coincidence:

    1. **Candidate fingerprint** — ``(name, description, size_bytes)``, the
       fields a summary line is rendered from, all already loaded by
       ``list_skills()``. No collision (the overwhelmingly common case) means
       no file I/O at all.
    2. **Content verification** — compare the SHA-256 digests captured when
       metadata was safely read, and drop the later row **only when the digests
       match**. Equal-metadata skills whose bodies differ (which the
       pinned path would inject in full) are all kept; an unreadable file is
       kept, never dropped.

    The first row wins, preserving the walk order's operator-installed
    precedence. Confined project rows are exempt entirely: their reads are
    gated through the descriptor-pinned reader, and mirrored-root duplicates
    only arise from unconfined trees anyway.
    """
    seen: dict[tuple[str, str, int], list[dict]] = {}
    out: list[dict] = []
    for s in skills:
        if s.get("confine_root"):
            out.append(s)
            continue
        fp = (str(s.get("name", "")), str(s.get("description", "")), int(s.get("size_bytes") or 0))
        rivals = seen.setdefault(fp, [])
        if rivals:
            this_digest = s.get("content_digest")
            if this_digest and any(r.get("content_digest") == this_digest for r in rivals):
                continue  # verified byte-identical copy of an earlier row
        rivals.append(s)
        out.append(s)
    return out


def _fingerprint_mtime_and_size(fingerprint: str) -> tuple[float | None, int]:
    """Recover ``(mtime, size)`` from a ``dev:ino:ctime_ns:mtime_ns:size`` string.

    Lets a catalog read reuse the stat the WALK already paid instead of taking its
    own. ``(None, 0)`` for anything that does not parse, which sends the caller
    down the ordinary stat path rather than serving an invented size — a wrong
    figure here is reported to the user as a skill's injection cost.
    """
    parts = fingerprint.split(":")
    if len(parts) != 5:
        return None, 0
    try:
        return int(parts[3]) / 1_000_000_000, int(parts[4])
    except ValueError:
        return None, 0


def _fingerprint_ctime(fingerprint: str) -> float | None:
    """Recover the change time from a row's fingerprint, or ``None``.

    Reads a mapped row's fingerprint too, which carries its mapping root after
    the five stat fields.
    """
    parts = fingerprint.split(":", 5)
    if len(parts) < 5:
        return None
    try:
        return int(parts[2]) / 1_000_000_000
    except ValueError:
        return None


def list_skills(
    loader: SkillsLoader,
    project_dir: str | Path | None = None,
    *,
    _entries: list[_ScopedSkillEntry] | None = None,
) -> list[dict]:
    """Return per-skill metadata for the dashboard's Skills page.

    Carries the three fields the injection-cost control needs alongside the
    identity ones: whether the skill opted out of full-body injection, how
    big its body is, and how many times that body was actually DELIVERED into
    a prompt. Cost is the product of the last two, and a user deciding
    whether to opt a skill out cannot weigh it without both.

    ``deliveries`` counts body deliveries, not trigger matches: the ledger
    records only when a body reaches the prompt, so a false-positive match, a
    pointer-only skill, and an undelivered match all count zero. Two
    consequences a caller must not paper over — a skill already opted out
    stops accruing entirely, so its figure is historical and frozen; and this
    is therefore a measure of what was SPENT, never of how often the skill
    was relevant.

    ``deliveries`` is ``None`` when the skill has no ledger entry, which is
    different from zero: an entry can also age out of the 30-day window.

    ``owned`` says whether Kiro Crew may rewrite the file. A skill reached
    through ``skills.extra_paths`` is listed but not ours to edit, so the UI
    must not offer a toggle the endpoint will refuse.

    This is blocking filesystem/SQLite work; async callers must offload it.
    Unconfined rows take exactly one stat and reuse its mtime for
    the frontmatter cache. Confined project rows perform no path stat; their
    size and cache token come from bytes admitted by the no-link reader.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.frontmatter import user_only

    started = time.monotonic()
    cached_metadata = loader._search_index.metadata_snapshot() if loader._search_index else {}
    snapshot_done = time.monotonic()
    changed_metadata: list[tuple[str, str, dict]] = []
    skill_reads = 0
    skills: list[dict] = []
    entries = (
        [sk._ScopedSkillEntry(*entry) for entry in loader._iter_visible(project_dir)]
        if _entries is None
        else _entries
    )
    # Fingerprints from a walk THIS PROCESS performed, when it has performed
    # one. They let a warm build skip the stat it would otherwise take purely to
    # decide whether the persisted metadata is still good — an O(N) syscall pass
    # every turn pays on a large tree. Restricted to this process's own walk on
    # purpose: a fingerprint read off disk records what some earlier process
    # saw, so trusting it would make a restart serve a description for a file
    # edited out of band since. A row the walk did not fingerprint — a mapped
    # row, or any row on a process still serving the stored list — stats exactly
    # as before, which is validation rather than discovery: no walk, and no body
    # read.
    fingerprint_hint = loader._catalog_fingerprint_hint(project_dir)
    scanned = time.monotonic()

    def hinted_fingerprint(skill_file: Path, mapping_root: str | None) -> str | None:
        # A mapped row's fingerprint carries its mapping root, so the hint
        # (which records the bare stat) would not match what is stored.
        return None if mapping_root else fingerprint_hint.get(str(skill_file))

    def stored_metadata(name: str, skill_file: Path, fingerprint: str) -> dict | None:
        cached = cached_metadata.get(str(skill_file))
        if cached and cached[0] == fingerprint and cached[1].get("_catalog_key") == name:
            return cached[1]
        return None

    def touches_disk(entry: _ScopedSkillEntry) -> bool:
        """Whether reading this row opens or stats a file.

        A confined row always reads its bytes. An unconfined row needs no
        syscall when this process's walk fingerprinted it and the stored
        metadata still carries that fingerprint.
        """
        name, skill_file, project_root, mapping_root = entry
        if project_root is not None:
            return True
        hinted = hinted_fingerprint(skill_file, mapping_root)
        return hinted is None or stored_metadata(name, skill_file, hinted) is None

    def needs_pool() -> bool:
        """Whether enough rows touch the disk to be worth reading in parallel."""
        if len(entries) < sk._CATALOG_READ_BATCH:
            return False
        touching = 0
        for entry in entries:
            if touches_disk(entry):
                touching += 1
                if touching >= sk._CATALOG_READ_BATCH:
                    return True
        return False

    def read_entry(
        entry: _ScopedSkillEntry,
    ) -> tuple[dict[str, str], int, str, tuple[str, str, dict] | None, int] | None:
        """Read one row's metadata; ``None`` means the row is dropped.

        The unconfined read is strict on purpose (writers share it and must
        never rewrite metadata they could not decode), so a SKILL.md that is
        not UTF-8 -- a UTF-16 file PowerShell wrote, say -- raises out of
        ``_cached_frontmatter``. This is a READER, so it takes its metadata
        through ``_readable_frontmatter``, which catches at this call site --
        both when it runs on the calling thread and when it runs on the pool
        (where an exception would otherwise surface at ``future.result()``):
        that one row is dropped with one warning naming the file, and every
        other row is listed. Uncaught, one such file takes the whole index with
        it: ``GET /api/skills`` answers 500 and every chat turn's context build
        fails.
        """
        name, skill_file, project_root, mapping_root = entry
        fingerprint = ""
        changed = None
        reads = 0
        if project_root is not None:
            meta, size_bytes = loader._confined_frontmatter_and_size(skill_file, project_root)
        else:
            hinted = hinted_fingerprint(skill_file, mapping_root)
            if hinted is not None:
                fingerprint = hinted
                mtime, size_bytes = _fingerprint_mtime_and_size(hinted)
            else:
                try:
                    st = skill_file.stat()
                except (OSError, ValueError) as exc:
                    # The same answer as a failed read below. Without it the
                    # row went on to a second stat inside ``_cached_frontmatter``
                    # that swallows its own failure into ``{}``, which listed a
                    # file that is gone as a row named after its path.
                    # ``ValueError`` as well: a row adopted from the stored
                    # snapshot can name a path no filesystem holds -- one with
                    # an embedded NUL byte -- which ``os.stat`` refuses before
                    # any syscall, and the index is agent-writable.
                    _tell_unread(skill_file, exc)
                    _warn_unreadable_skill(str(skill_file), "", f"could not stat: {exc}")
                    return None
                fingerprint = (
                    f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}:{st.st_mtime_ns}:{st.st_size}"
                )
                if mapping_root:
                    fingerprint += f":{mapping_root}"
                mtime = st.st_mtime
                size_bytes = st.st_size
            stored = stored_metadata(name, skill_file, fingerprint)
            if stored is not None:
                meta = stored
            else:
                reads += 1
                loader._fm_cache.pop(str(skill_file), None)
                meta_or_none = loader._readable_frontmatter(
                    skill_file,
                    within=None,
                    mtime=mtime,
                    canonical_root=mapping_root,
                )
                if meta_or_none is None:
                    return None
                meta = meta_or_none
                meta["_catalog_key"] = name
                if fingerprint:
                    changed = (str(skill_file), fingerprint, meta)
            if mtime is not None and meta:
                loader._fm_cache[str(skill_file)] = (mtime, meta)
        return meta, size_bytes, fingerprint, changed, reads

    def rows() -> Iterator[
        tuple[
            _ScopedSkillEntry,
            tuple[dict[str, str], int, str, tuple[str, str, dict] | None, int] | None,
        ]
    ]:
        if not needs_pool():
            for entry in entries:
                yield entry, read_entry(entry)
            return
        with ThreadPoolExecutor(
            max_workers=sk._CATALOG_READ_WORKERS, thread_name_prefix="skill-catalog"
        ) as pool:
            for batch in batched(entries, sk._CATALOG_READ_BATCH):
                futures = [pool.submit(copy_context().run, read_entry, entry) for entry in batch]
                yield from zip(batch, (future.result() for future in futures))

    owned_under_root = _owned_checker(loader._dir)
    for entry, read in rows():
        if read is None:
            continue  # one unreadable file, already warned about; the index goes on
        meta, size_bytes, fingerprint, changed, reads = read
        name, skill_file, project_root, mapping_root = entry
        if changed is not None:
            changed_metadata.append(changed)
        skill_reads += reads
        if sk._html_skill_refused(meta, skill_file):
            continue
        always = meta.get("always", "").strip().lower() == "true"
        if not always and meta.get("inclusion", "").strip().lower() == "always":
            _warn_inclusion_ignored(str(skill_file), fingerprint)
        skills.append(
            {
                # Internal: lets a later re-read (see _rank_key) reuse the root
                # this row was read under instead of guessing at one.
                "confine_root": project_root,
                "mapping_root": mapping_root,
                "key": name,
                "name": meta.get("name", name),
                "description": meta.get("description", name),
                "path": str(skill_file),
                "dir": str(skill_file.parent),
                "always": always,
                "user_only": user_only(meta),
                # Carried so a caller assembling context can drop a
                # repo-scoped skill from the INDEX, not just from the
                # injected body: a summary line the agent is told to read
                # advertises the skill just as effectively. Stripped because
                # the consumer guards on this value's truthiness before
                # calling the gate, so it has to agree with the other two
                # gate call sites about what counts as "no scope at all".
                "repo_scope": meta.get("repo_scope", "").strip(),
                # Mirrors split_triggered: confined project rows always use
                # the body; only an explicit `false` on an unconfined skill
                # opts out. A malformed value therefore reads as injecting.
                "inject_on_trigger": (
                    project_root is not None
                    or meta.get("inject_on_trigger", "").strip().lower() != "false"
                ),
                "size_bytes": size_bytes,
                "fingerprint": fingerprint if project_root is None else "",
                "content_digest": (meta.get("_content_digest", "") if project_root is None else ""),
                "metadata_indexed": project_root is None and bool(fingerprint),
                **loader._usage_fields(name),
                # Unix time from the frontmatter's ``created_at`` (auto skills
                # record it), else ``None``. Never the file's mtime: an edit,
                # copy or restore moves that, so an old skill would sort as new.
                "created_at": loader._auto_created_ts(meta) or None,
                "owned": owned_under_root(skill_file),
            }
        )
    assembled = time.monotonic()
    if loader._search_index and not loader._search_index.store_metadata(changed_metadata):
        changed_paths = {path for path, _, _ in changed_metadata}
        for row in skills:
            if row["path"] in changed_paths:
                row["metadata_indexed"] = False
    logger.debug(
        "skill catalog: %.2fms total, %.2fms snapshot, %.2fms scan, "
        "%.2fms read/assemble, %.2fms persist, %d rows, %d metadata reads",
        (time.monotonic() - started) * 1000,
        (snapshot_done - started) * 1000,
        (scanned - snapshot_done) * 1000,
        (assembled - scanned) * 1000,
        (time.monotonic() - assembled) * 1000,
        len(skills),
        skill_reads,
    )
    return skills


def _owned_hint(loader: SkillsLoader, skill_file: Path) -> bool:
    """Whether *skill_file* sits under the directory Kiro Crew owns.

    Syscall-free on purpose: this runs once per skill inside ``list_skills``,
    which the event loop calls while assembling the skill index, and
    ``Path.resolve()`` costs a stat each. It is an ADVISORY hint for the UI —
    the authoritative check is the resolved one in
    ``set_inject_on_trigger``, which is the write boundary and runs once per
    toggle. A path that only differs by a symlink therefore reads as owned
    here and is still refused there; the failure mode is a toggle that
    reports an error, never an unowned file being rewritten.
    """
    return _owned_checker(loader._dir)(skill_file)


def _owned_checker(root: Path) -> Callable[[Path], bool]:
    """A function answering ``path.is_relative_to(root)`` that shares work across paths.

    ``path`` is under ``root`` when it equals it or ``root`` is among its
    parents; each directory's answer is kept for the checker's lifetime, so
    the many skills of one tree walk their common ancestors once. Only
    equality, hashing and ``.parent`` of the paths are used, so the comparison
    is pathlib's own on every platform (case folding included).
    """
    under: dict[Path, bool] = {}

    def directory_under_root(directory: Path) -> bool:
        pending: list[Path] = []
        while True:
            known = under.get(directory)
            if known is not None:
                break
            if directory == root:
                known = True
                under[directory] = known
                break
            parent = directory.parent
            if parent == directory:
                known = False
                under[directory] = known
                break
            pending.append(directory)
            directory = parent
        for visited in pending:
            under[visited] = known
        return known

    def owned(skill_file: Path) -> bool:
        try:
            return skill_file == root or directory_under_root(skill_file.parent)
        except (OSError, ValueError):
            return False

    return owned


def _usage_fields(loader: SkillsLoader, key: str) -> dict[str, int | float | None]:
    """The listing's ``deliveries`` and ``last_used_at`` for *key*.

    ``deliveries`` is the ledger's body-delivery count and ``last_used_at``
    the unix time of the latest one; both are ``None`` when the key is
    untracked. Best-effort: the ledger is telemetry, so a missing or
    unreadable one yields ``None`` rather than failing the whole listing.
    """
    if loader._usage is None:
        return usage_row(0, 0.0)
    try:
        hits, last_seen = loader._usage.score(key)
    except Exception:
        return usage_row(0, 0.0)
    return usage_row(hits, last_seen)


def usage_row(hits: float, last_seen: float) -> dict[str, int | float | None]:
    """The two listing fields of a skill delivered *hits* times, the last at *last_seen*."""
    if not hits:
        return {"deliveries": None, "last_used_at": None}
    return {"deliveries": int(hits), "last_used_at": last_seen or None}
