"""Durable reusable workflow definitions with revisions and lineage."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, List, Optional

from kiro_crew import platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.security import redact_credentials, redact_exfiltration_urls, refuses
from kiro_crew.slugs import slug_hash_fallback
from kiro_crew.user_json import loads_user_json, wide_bom_reason
from kiro_crew.workflows.store import default_workflow_library_dir
from kiro_crew.workflows.validate import validate

logger = logging.getLogger(__name__)

#: The read-only tier shipped in the package: one ``<slug>.py`` per workflow.
BUILTIN_WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / "builtin_workflows"
BUILTIN_ID_PREFIX = "builtin:"
_BUILTIN_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

_LIBRARY_SUBDIR = "library"
_SCHEMA_VERSION = 2
_MAX_SLUG_LENGTH = 64
_DEFAULT_SEARCH_LIMIT = 3
_MIN_PREFIX_MATCH_LENGTH = 3
#: A lineage revision is a small counter; a longer digit run reads as no lineage.
_MAX_LINEAGE_REVISION_DIGITS = 9
SOURCE_FORMAT_PYTHON = "python"
SOURCE_FORMAT_TASK_PLAN = "task-plan"
SOURCE_FORMATS = frozenset({SOURCE_FORMAT_PYTHON, SOURCE_FORMAT_TASK_PLAN})
_WORD_RE = re.compile(r"[a-z0-9]+")
_IGNORED_SEARCH_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "for",
        "in",
        "of",
        "the",
        "to",
        "workflow",
        "with",
    }
)


class SensitiveWorkflowSourceError(ValueError):
    """Raised when persistence redaction would change executable source."""


class WorkflowSlugTakenError(ValueError):
    """Raised when a create that must keep its exact slug finds it already used."""


class BuiltinWorkflowError(ValueError):
    """Raised when a write names a built-in workflow, which only a copy can change."""

    def __init__(self, workflow_ref: str) -> None:
        super().__init__(
            f"'{workflow_ref}' is a built-in workflow and cannot be changed or removed; "
            "save a copy under a new name to change it"
        )


class WorkflowRevisionMovedError(LookupError):
    """Raised when the owner allows apps on a revision other than the current one."""


class WorkflowRefMovedError(LookupError):
    """Raised when a ref reaches a different workflow than the caller confirmed.

    A rename frees a slug at once, so a slug the dashboard captured can name
    another workflow by the time a request arrives; the caller sends the id it
    showed, and a different id is refused rather than written or removed.
    """


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        redacted, _ = redact_exfiltration_urls(value)
        redacted, _ = redact_credentials(redacted)
        return redacted
    if isinstance(value, dict):
        return {key: _redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _slugify(value: str) -> str:
    words = _WORD_RE.findall(value.lower())
    slug = "-".join(words)[:_MAX_SLUG_LENGTH].strip("-")
    return slug or slug_hash_fallback(value, "workflow")


def derived_slug(name: str) -> str:
    """The slug :meth:`WorkflowDefinitionLibrary.create` gives *name* when no slug is asked for.

    The same redaction and slugification the create applies, before any ``-2``
    suffix, so a caller can show the ``/workflow`` command a name saves under.
    """
    return _slugify(str(_redact(str(_redact(name)))))


def declared_lineage(meta: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Parse a validated workflow's optional ``META.adapted_from`` reference."""
    reference = meta.get("adapted_from")
    if not isinstance(reference, str) or "@" not in reference:
        return None
    workflow_id, revision_text = reference.rsplit("@", 1)
    # isascii(): "²".isdigit() is True, but int("²") raises ValueError. The length
    # bound keeps a runaway digit run from reaching int(), which refuses past 4,300
    # digits; no stored revision has anywhere near nine digits.
    if not (revision_text.isascii() and revision_text.isdigit()):
        return None
    if len(revision_text) > _MAX_LINEAGE_REVISION_DIGITS:
        return None
    revision = int(revision_text)
    return {"workflow_id": workflow_id, "revision": revision}


def _source_hash(source: str) -> str:
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def _tokens(value: str) -> set[str]:
    return {word for word in _WORD_RE.findall(value.lower()) if word not in _IGNORED_SEARCH_WORDS}


def _token_matches(query: str, candidate: str) -> bool:
    # A prefix only counts when the shorter word is long enough to mean
    # something: a lone ``r`` in a script would otherwise match every query
    # word that starts with ``r``. Short words still match exactly.
    if min(len(query), len(candidate)) < _MIN_PREFIX_MATCH_LENGTH:
        return query == candidate
    return query == candidate or query.startswith(candidate) or candidate.startswith(query)


def _is_removed(definition: dict[str, Any]) -> bool:
    """A tombstoned definition: kept on disk for lineage, absent everywhere else."""
    return bool(definition.get("removed_at"))


def _is_builtin(definition: dict[str, Any]) -> bool:
    """A record read from the package's built-in tier, never from the library folder."""
    return definition.get("builtin") is True


def _builtin_revision(content_hash: str) -> int:
    """A built-in's revision: the first 7 hex digits of its source hash, as a number.

    It changes whenever the shipped source does, so a run or a copy that records
    ``builtin:<slug>@<revision>`` names the exact source it came from, and it stays
    within the nine digits ``declared_lineage`` reads.
    """
    return int(content_hash[:7], 16) or 1


def load_builtins(directory: Optional[Path] = None) -> list[dict[str, Any]]:
    """The built-in workflows shipped in *directory* (the package's by default).

    Each ``<slug>.py`` whose name is a slug and whose source passes ``validate``
    becomes a read-only record with id ``builtin:<slug>``. A missing directory
    answers ``[]``; an unreadable or invalid file is skipped with a warning, so one
    bad file never hides the others or the user's library.
    """
    directory = BUILTIN_WORKFLOWS_DIR if directory is None else directory
    try:
        paths = sorted(directory.glob("*.py")) if directory.is_dir() else []
    except OSError:
        logger.warning("workflow library: cannot list built-in workflows in %s", directory)
        return []
    builtins: list[dict[str, Any]] = []
    for path in paths:
        slug = path.stem
        if not _BUILTIN_SLUG_RE.fullmatch(slug):
            continue  # __init__.py and any helper module
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            logger.warning("workflow library: cannot read built-in workflow %s", path)
            continue
        result = validate(source)
        if result.errors:
            logger.warning(
                "workflow library: built-in workflow %s is invalid and is skipped: %s",
                path,
                "; ".join(result.errors),
            )
            continue
        meta = result.meta or {}
        content_hash = _source_hash(source)
        revision = _builtin_revision(content_hash)
        builtins.append(
            {
                "schema_version": _SCHEMA_VERSION,
                "id": f"{BUILTIN_ID_PREFIX}{slug}",
                "slug": slug,
                "name": str(meta.get("name") or slug),
                "description": str(meta.get("description") or ""),
                "format": SOURCE_FORMAT_PYTHON,
                "created_at": "",
                "updated_at": "",
                "revision": revision,
                "source": source,
                "content_hash": content_hash,
                "derived_from": None,
                "revisions": [{"revision": revision, "source": source, "created_at": ""}],
                "builtin": True,
            }
        )
    return builtins


def _refs(definition: dict[str, Any]) -> set[str]:
    """The refs a record answers to when nothing refuses them: its id and slug."""
    return {str(ref) for ref in (definition.get("id"), definition.get("slug")) if ref}


def _reserved_refs(definitions: Iterable[dict[str, Any]]) -> set[str]:
    """The id and slug each removed definition held when it was removed.

    Each is reserved for good, whether a later ref matches it as an id or as
    a slug: a ``/workflow <slug>`` written down before a removal must never run a
    workflow saved later under that name. Resolution refuses a ref in this
    set, whether a live record carries it as its id or as its slug
    (``_ref_index``), and slug allocation never hands one out (``_taken_refs``).
    The set holds what each tombstone records and nothing more: a slug a
    rename gave up is not in it, and a tombstone that does not read releases
    its refs (``_warn_unreadable``).
    """
    reserved: set[str] = set()
    for definition in definitions:
        if _is_removed(definition):
            reserved |= _refs(definition)
    return reserved


def _taken_refs(definitions: Iterable[dict[str, Any]], *, excluding_id: str = "") -> set[str]:
    """Every ref slug allocation must not hand out: the reserved ones, and the
    id and slug of every live record except the one being renamed."""
    definitions = list(definitions)
    taken = _reserved_refs(definitions)
    for definition in definitions:
        if not _is_removed(definition) and definition.get("id") != excluding_id:
            taken |= _refs(definition)
    return taken


def _ref_text(value: Any) -> str:
    """``value`` when it is a non-blank string, else ``""``: a missing,
    ``None``, non-string or blank ref names nothing."""
    return value if isinstance(value, str) and value.strip() else ""


def _ref_index(definitions: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The live definition each ref reaches on one read of the library.

    A ref a removed record holds reaches nothing, even when a hand-written
    live record carries it as its id or as its slug (``_reserved_refs``).
    Every other ref reaches the first live record, in the folder's file
    order, that has it as its id, else the first that has it as its slug: ids
    are matched before slugs, so a free id reaches its own record whatever
    order the folder lists files in. Built once per read, so what a read
    offers (``_presented``) and what a ref then runs (``_resolve``) are the
    same answer.
    """
    definitions = list(definitions)
    reserved = _reserved_refs(definitions)
    index: dict[str, dict[str, Any]] = {}
    # A built-in's id and slug reach the built-in, before any tombstone or user
    # record: no saved or hand-placed record can shadow one.
    for definition in definitions:
        if _is_builtin(definition):
            for ref in (_ref_text(definition.get("id")), _ref_text(definition.get("slug"))):
                if ref:
                    index.setdefault(ref, definition)
    live = [
        definition
        for definition in definitions
        if not _is_removed(definition) and not _is_builtin(definition)
    ]
    for key in ("id", "slug"):
        for definition in live:
            ref = _ref_text(definition.get(key))
            if ref and ref not in reserved:
                index.setdefault(ref, definition)
    return index


def _resolve(workflow_ref: str, index: dict[str, dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The live definition a ref reaches on the read ``index`` was built
    from, or ``None``: the one answer to which record a ref names.

    Lineage never comes through here: it names a parent by id and revision,
    removed parents included (``lineage_candidates``).
    """
    return index.get(workflow_ref) if isinstance(workflow_ref, str) else None


def _live_with_id(
    workflow_id: str, definitions: Iterable[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """The live definition stored under ``workflow_id``.

    For a record a caller already resolved from a user's ref with ``get``: it
    finds that record again, so a ref refusal is applied once, at ``get``.
    """
    for definition in definitions:
        if not _is_removed(definition) and definition.get("id") == workflow_id:
            return definition
    return None


#: Computed on every read and never stored; a stored copy is ignored.
_READ_TIME_KEYS = ("shadowed_refs",)


def _presented(definition: dict[str, Any], index: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A live definition as reads return it. Never stored.

    ``shadowed_refs`` lists its own slug and id, in that order, when
    ``_resolve`` does not take them to a record with its id on this read: a
    removed record holds the ref, or another live record answers to it first
    (one whose id is this record's slug, or an earlier one with the same
    slug). It is set only when one is listed. Every surface offers a ref
    left out of it (``command_ref``), so an offered command runs this
    record; with both listed none does, and the library list keeps it,
    marked, until its file gives it a new id and slug or is deleted, while
    every other list leaves it out.
    """
    if any(key in definition for key in _READ_TIME_KEYS):
        definition = {key: value for key, value in definition.items() if key not in _READ_TIME_KEYS}
    own_id = definition.get("id")
    shadowed: list[str] = []
    for ref in (_ref_text(definition.get("slug")), _ref_text(own_id)):
        reached = _resolve(ref, index)
        if ref and ref not in shadowed and (reached is None or reached.get("id") != own_id):
            shadowed.append(ref)
    return {**definition, "shadowed_refs": shadowed} if shadowed else definition


#: The record key that holds the one revision the owner allowed apps to run.
APPS_ALLOWED_KEY = "apps_allowed_revision"


def apps_may_run(definition: dict[str, Any]) -> bool:
    """Whether a Crew API app may start *definition* as it reads now.

    Only a saved Python workflow whose current revision is the one the owner allowed
    (``set_apps_allowed``): an edit after the owner's tick is not allowed until the
    owner ticks again. The source must still hash to the record's ``content_hash``:
    a hand edit of the saved file that keeps the revision number is not the source
    the owner ticked, and a record with no ``content_hash`` is not allowed either.
    A built-in has no record to hold the tick, and a task plan runs in Task Runner,
    which keeps no grant on its run.
    shortcut: built-ins and task plans stay owner-only; allow them when an app needs one.
    """
    allowed = definition.get(APPS_ALLOWED_KEY)
    return (
        not _is_builtin(definition)
        and definition.get("format", SOURCE_FORMAT_PYTHON) == SOURCE_FORMAT_PYTHON
        and type(allowed) is int
        and allowed > 0
        and allowed == definition.get("revision")
        and _source_matches_hash(definition)
    )


def _source_matches_hash(definition: dict[str, Any]) -> bool:
    """Whether the record's ``source`` still hashes to its ``content_hash``.

    Every save stores both together, so a mismatch, a missing hash or a source
    that cannot be encoded as UTF-8 means the file was changed by hand.
    """
    source = definition.get("source")
    content_hash = definition.get("content_hash")
    if not isinstance(source, str) or not isinstance(content_hash, str):
        return False
    try:
        return content_hash == _source_hash(source)
    except UnicodeEncodeError:
        return False


def command_ref(definition: dict[str, Any]) -> str:
    """The ref ``/workflow`` reaches a listed definition by: its slug, else its
    id, leaving out any its read listed in ``shadowed_refs``, or ``""`` when
    that leaves none, which no list but the library's own offers. Never
    ``None`` or a blank string."""
    shadowed = definition.get("shadowed_refs")
    if not isinstance(shadowed, list):
        shadowed = []
    for ref in (_ref_text(definition.get("slug")), _ref_text(definition.get("id"))):
        if ref and ref not in shadowed:
            return ref
    return ""


class WorkflowDefinitionLibrary:
    """JSON-per-definition library in the agent-protected Crew data home."""

    def __init__(
        self, base_dir: Optional[Path] = None, *, builtin_dir: Optional[Path] = None
    ) -> None:
        self._library_dir = (
            Path(base_dir) / _LIBRARY_SUBDIR
            if base_dir is not None
            else default_workflow_library_dir()
        )
        #: The read-only built-in tier, read afresh on every read like the folder.
        self._builtin_dir = BUILTIN_WORKFLOWS_DIR if builtin_dir is None else Path(builtin_dir)
        #: Each unreadable file already warned about, with the version warned.
        self._unreadable: dict[str, tuple[Any, ...]] = {}

    @property
    def library_dir(self) -> Path:
        return self._library_dir

    def _path_for(self, workflow_id: str) -> Path:
        safe = "".join(char for char in workflow_id if char.isalnum() or char in ("_", "-"))
        if safe != workflow_id:
            digest = hashlib.sha256(workflow_id.encode("utf-8")).hexdigest()[:12]
            safe = f"{safe}-{digest}" if safe else digest
        return self._library_dir / f"{safe}.json"

    def _load_entries(self) -> list[tuple[Path, dict[str, Any]]]:
        """Every readable definition paired with the file it was read from.

        A record's file name is not part of its identity: a hand-placed or
        copied record can sit under any ``*.json`` name, so a write that must
        land on the record a reader sees uses this path, not ``_path_for``.
        """
        if not self._library_dir.is_dir():
            return []
        entries: list[tuple[Path, dict[str, Any]]] = []
        for path in self._library_dir.glob("*.json"):
            reason: Optional[str] = None
            try:
                raw = path.read_bytes()
                # A Windows editor saves UTF-8 with a mark, or UTF-16: one
                # leading UTF-8 mark is dropped, a wide encoding is named.
                reason = wide_bom_reason(raw)
                value = None if reason else loads_user_json(raw.decode("utf-8"))
                # A ``builtin:`` id belongs to the package tier alone: a folder
                # record carrying one would run under a built-in's identity.
                if (
                    isinstance(value, dict)
                    and value.get("id")
                    and not str(value["id"]).startswith(BUILTIN_ID_PREFIX)
                ):
                    # Version 1 predates multi-format definitions and every
                    # record it could contain was validated Python source.
                    value.setdefault("format", SOURCE_FORMAT_PYTHON)
                    # Only the package's own tier is built in: a file in the
                    # folder that claims to be one is an ordinary record.
                    value.pop("builtin", None)
                    entries.append((path, value))
                    # Read again, it is warned about afresh if it breaks again.
                    self._unreadable.pop(str(path), None)
                    continue
            except Exception:  # noqa: BLE001 - one corrupt definition must not hide the library
                logger.debug("workflow library: skip unreadable %s", path, exc_info=True)
            self._warn_unreadable(path, reason)
        return entries

    def _warn_unreadable(self, path: Path, reason: Optional[str] = None) -> None:
        """Warn about a library file no read can use, once until it changes.

        A removed record's id and slug stay reserved only while its tombstone
        reads, so a damaged or hand-edited one releases them; the owner is told
        once per file and version, not on every read of the library.
        """
        try:
            stat = path.stat()
            version: tuple[Any, ...] = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            version = ()
        key = str(path)
        if self._unreadable.get(key) == version:
            return
        self._unreadable[key] = version
        logger.warning(
            "workflow library: %s is not a readable workflow record and is skipped%s; "
            "if it was a removed workflow, its id and slash-command name are free again",
            path,
            f": {reason}" if reason else "",
        )

    def _load_all(self) -> list[dict[str, Any]]:
        return [definition for _, definition in self._load_entries()]

    def _builtins(self) -> list[dict[str, Any]]:
        return load_builtins(self._builtin_dir)

    def _all(self) -> list[dict[str, Any]]:
        """The built-in tier, then every record in the library folder."""
        return self._builtins() + self._load_all()

    def _live(self) -> list[dict[str, Any]]:
        """Definitions a user can list, search or run, as reads return them."""
        definitions = self._all()
        index = _ref_index(definitions)
        return [_presented(item, index) for item in definitions if not _is_removed(item)]

    @contextmanager
    def _revisions_lock(self) -> Iterator[None]:
        """Cross-process lock ordering creates, revision updates and removals.

        Each service has its own in-process lock. The definition library is
        shared by gateway and adapted harness processes, so a read, its check
        (revision, slug, tombstone) and the replacement must share one
        cross-process lock, or a removal could land between an update's read
        and its write and be overwritten by a live record.
        """
        platform_compat.make_owner_only_dir(self._library_dir)
        lock_path = self._library_dir / ".revisions.lock"
        fd = platform_compat.open_create_or_existing(lock_path, os.O_RDWR, 0o600)
        try:
            with platform_compat.file_lock(fd, exclusive=True, wait=True):
                yield
        finally:
            os.close(fd)

    def _write(self, definition: dict[str, Any], path: Optional[Path] = None) -> None:
        """Gate new source, then store ``definition`` at ``path`` if named.

        A revision names the file its record was read from: under a hand-made
        name, or beside a tombstone of the same id at ``_path_for``, the record
        is updated where it is and no other file is touched.
        """
        sources = [definition.get("source")]
        sources.extend(
            revision.get("source")
            for revision in definition.get("revisions", [])
            if isinstance(revision, dict)
        )
        if any(isinstance(source, str) and refuses(source, _redact) for source in sources):
            raise SensitiveWorkflowSourceError(
                "workflow source contains sensitive data or an exfiltration URL"
            )
        self._replace(_redact(definition), path)

    def _replace(self, definition: dict[str, Any], path: Optional[Path] = None) -> None:
        """Atomically store ``definition`` exactly as given, at ``path`` if named.

        ``_write`` is the gated path for new source. A tombstone calls this
        directly: it adds only ``removed_at`` to a record already on disk, so
        re-running today's source gate over revisions saved under older rules
        would make exactly the stale workflow a user wants gone unremovable.
        """
        platform_compat.make_owner_only_dir(self._library_dir)
        if path is None:
            path = self._path_for(str(definition["id"]))
        temp_path = path.with_suffix(".json.tmp")
        payload = json.dumps(definition, ensure_ascii=False, indent=2, default=str)
        try:
            temp_path.write_text(payload, encoding="utf-8")
            platform_compat.restrict_to_owner(temp_path)
            replace_with_retry(temp_path, path)
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def slug_taken(self, slug: str) -> bool:
        """Whether a create asking for exactly *slug* would be refused.

        Reads the same refs the allocator does, so a slug a removed record
        holds is taken here too, though ``get`` reaches nothing for it.
        """
        return _slugify(slug) in _taken_refs(self._all())

    def _unique_slug(self, requested: str, *, excluding_id: str = "") -> str:
        base = _slugify(requested)
        # Every id and slug on disk, live or removed, is taken; only the
        # renamed record's own refs stay free for it.
        used = _taken_refs(self._all(), excluding_id=excluding_id)
        if base not in used:
            return base
        suffix = 2
        while True:
            suffix_text = f"-{suffix}"
            candidate = f"{base[: _MAX_SLUG_LENGTH - len(suffix_text)].rstrip('-')}{suffix_text}"
            if candidate not in used:
                break
            suffix += 1
        return candidate

    def create(
        self,
        *,
        source: str,
        name: str,
        description: str = "",
        slug: str = "",
        derived_from: Optional[dict[str, Any]] = None,
        source_format: str = SOURCE_FORMAT_PYTHON,
        exact_slug: bool = False,
    ) -> dict[str, Any]:
        """Create a definition with its own identity, even for identical source.

        A used slug normally gets a ``-2`` style suffix. With *exact_slug* the
        create raises :class:`WorkflowSlugTakenError` instead, so a caller that
        already showed ``/workflow <slug>`` never saves under another command.
        The slug check and the write share the cross-process revisions lock.
        """
        with self._revisions_lock():
            return self._create_unlocked(
                source=source,
                name=name,
                description=description,
                slug=slug,
                derived_from=derived_from,
                source_format=source_format,
                exact_slug=exact_slug,
            )

    def _create_unlocked(
        self,
        *,
        source: str,
        name: str,
        description: str,
        slug: str,
        derived_from: Optional[dict[str, Any]],
        source_format: str,
        exact_slug: bool,
    ) -> dict[str, Any]:
        if source_format not in SOURCE_FORMATS:
            raise ValueError(f"unsupported workflow source format: {source_format}")
        content_hash = _source_hash(source)
        created_at = _now()
        workflow_id = f"wfd_{uuid.uuid4().hex[:16]}"
        safe_name = str(_redact(name))
        safe_description = str(_redact(description))
        # Credential scanners intentionally recognize their canonical casing.
        # Redact before slugification lowercases the input, or a real secret in
        # a name/explicit slug could be transformed into an unrecognized value.
        safe_slug_source = str(_redact(slug or safe_name))
        unique_slug = self._unique_slug(safe_slug_source)
        if exact_slug and unique_slug != _slugify(safe_slug_source):
            raise WorkflowSlugTakenError(f"'{_slugify(safe_slug_source)}' is already a workflow")
        definition: dict[str, Any] = {
            "schema_version": _SCHEMA_VERSION,
            "id": workflow_id,
            "slug": unique_slug,
            "name": safe_name,
            "description": safe_description,
            "format": source_format,
            "created_at": created_at,
            "updated_at": created_at,
            "revision": 1,
            "source": source,
            "content_hash": content_hash,
            "derived_from": derived_from,
            "revisions": [{"revision": 1, "source": source, "created_at": created_at}],
        }
        self._write(definition)
        return definition

    def update(
        self,
        workflow_id: str,
        *,
        source: str,
        expected_revision: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
        slug: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """Append a revision to the live definition with this id, or return
        ``None`` on missing/stale/removed definitions.

        Callers resolve a user's ref with ``get`` first and pass the id it
        returned, so a reserved ref is refused there, once.
        """
        with self._revisions_lock():
            return self._update_unlocked(
                workflow_id,
                source=source,
                expected_revision=expected_revision,
                name=name,
                description=description,
                slug=slug,
            )

    def remove(
        self, workflow_ref: str, *, expected_id: Optional[str] = None
    ) -> Optional[dict[str, Any]]:
        """Tombstone a definition, or return ``None`` when no live one matches.

        With ``expected_id``, the ref must still resolve to that id: one that
        now reaches a different workflow raises ``WorkflowRefMovedError`` and
        nothing is tombstoned. The check runs under the revisions lock, with
        the resolution it checks.

        The record and every revision stay on disk with ``removed_at`` set.
        Who removed it is recorded by the route's SEL audit row, not here.
        From then on it is absent from ``get``, ``list`` and ``search``, and
        only ``lineage_candidates`` still returns it, so drafts and runs
        adapted from it keep saving. Its id and slug stay reserved, so a
        ``/workflow <slug>`` saved elsewhere never reaches a different workflow.

        Each tombstone replaces the file its record was read from. When more
        than one file holds a live copy of the id, every copy is tombstoned,
        so no copy stays runnable after a removal reports success. A failed
        write raises. Before any copy is tombstoned a retry removes the
        record; after one is, its id is reserved, so a copy still live answers
        only to a slug of its own that no removed record holds, and with none
        is reached by no ref and lists as having no slash command. The
        dashboard re-reads the list on a not-found answer, so such a copy is
        never reported as removed.

        A ref resolves as in ``get``. When two hand-made records with
        different ids share one slug, removing by that slug removes the one
        ``get`` reaches, and from then on the slug answers not found for both:
        the other record stays live and answers only to its id. The dashboard
        removes by id, or by slug when a removed record holds the id.
        """
        with self._revisions_lock():
            entries = self._load_entries()
            definitions = [definition for _, definition in entries]
            current = _resolve(workflow_ref, _ref_index(self._builtins() + definitions))
            if current is None:
                return None
            if expected_id is not None and current.get("id") != expected_id:
                raise WorkflowRefMovedError(workflow_ref)
            if _is_builtin(current):
                raise BuiltinWorkflowError(workflow_ref)
            removed_at = _now()
            for path, definition in entries:
                if not _is_removed(definition) and definition.get("id") == current["id"]:
                    self._replace({**definition, "removed_at": removed_at}, path)
            return {**current, "removed_at": removed_at}

    def set_apps_allowed(
        self,
        workflow_ref: str,
        allowed: bool,
        *,
        expected_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Optional[dict[str, Any]]:
        """Allow Crew API apps to run the current revision of a saved workflow, or stop it.

        Allowing stores that revision under :data:`APPS_ALLOWED_KEY`; stopping drops
        the key. Returns the definition as reads return it, or ``None`` when no live
        one matches. A ref resolves as in ``get``; with ``expected_id`` it must still
        reach that id (``WorkflowRefMovedError`` otherwise). A built-in raises
        ``BuiltinWorkflowError`` and a task plan ``ValueError``: neither can be
        allowed (:func:`apps_may_run`). With *expected_revision* the current revision
        must be that one, the revision the owner saw (``WorkflowRevisionMovedError``
        otherwise), so a revision saved meanwhile is never the one allowed. Written back to the file it was read from,
        as a tombstone is, under the revisions lock.
        """
        with self._revisions_lock():
            builtins = self._builtins()
            entries = self._load_entries()
            definitions = [definition for _, definition in entries]
            reached = _resolve(workflow_ref, _ref_index(builtins + definitions))
            if reached is None:
                return None
            if expected_id is not None and reached.get("id") != expected_id:
                raise WorkflowRefMovedError(workflow_ref)
            if _is_builtin(reached):
                raise BuiltinWorkflowError(workflow_ref)
            current = _live_with_id(str(reached.get("id", "")), definitions)
            if current is None:
                return None
            if expected_revision is not None and current.get("revision") != expected_revision:
                raise WorkflowRevisionMovedError(workflow_ref)
            if current.get("format", SOURCE_FORMAT_PYTHON) != SOURCE_FORMAT_PYTHON:
                raise ValueError("only a Python workflow can be allowed for apps")
            # A tick on source changed by hand would never let an app run it
            # (``apps_may_run``), and that source never passed the save gate.
            if allowed and not _source_matches_hash(current):
                raise ValueError(
                    "the saved source was changed outside the library;"
                    " save it as a new revision, then allow it for apps"
                )
            path = next(path for path, definition in entries if definition is current)
            updated = {k: v for k, v in current.items() if k != APPS_ALLOWED_KEY}
            if allowed:
                updated[APPS_ALLOWED_KEY] = current.get("revision")
            # No new source, so the source gate does not run again (as a tombstone).
            self._replace(updated, path)
            after = [updated if definition is current else definition for definition in definitions]
            return _presented(updated, _ref_index(builtins + after))

    def _update_unlocked(
        self,
        workflow_id: str,
        *,
        source: str,
        expected_revision: int,
        name: Optional[str] = None,
        description: Optional[str] = None,
        slug: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        # The stored record, not ``get``'s presented copy: the read-time flags
        # must never be written back. The caller resolved the user's ref with
        # ``get``; this finds that record again by its id under the lock, and
        # the revision goes back to the file it was read from, as a tombstone
        # does: ``_path_for`` may hold this id's tombstone, which must stay.
        builtins = self._builtins()
        if any(builtin.get("id") == workflow_id for builtin in builtins):
            raise BuiltinWorkflowError(workflow_id)
        entries = self._load_entries()
        definitions = [definition for _, definition in entries]
        current = _live_with_id(workflow_id, definitions)
        if current is None or current.get("revision") != expected_revision:
            return None
        path = next(path for path, definition in entries if definition is current)

        updated_at = _now()
        revision = expected_revision + 1
        revisions = list(current.get("revisions", []))
        revisions.append({"revision": revision, "source": source, "created_at": updated_at})
        safe_name = None if name is None else str(_redact(name))
        safe_description = None if description is None else str(_redact(description))
        safe_slug = None if slug is None or not slug.strip() else str(_redact(slug))
        updated = {
            **current,
            "name": current.get("name", "") if safe_name is None else safe_name,
            "description": (
                current.get("description", "") if safe_description is None else safe_description
            ),
            "slug": (
                current.get("slug", "")
                if safe_slug is None
                else self._unique_slug(safe_slug, excluding_id=str(current["id"]))
            ),
            "updated_at": updated_at,
            "revision": revision,
            "source": source,
            "content_hash": _source_hash(source),
            "revisions": revisions,
        }
        self._write(updated, path)
        # Offered refs come from the library as this write leaves it: a new
        # slug reaches the record, and an unchanged one reaches it as before.
        after = [updated if definition is current else definition for definition in definitions]
        return _presented(updated, _ref_index(builtins + after))

    def get(self, workflow_ref: str) -> Optional[dict[str, Any]]:
        """Resolve a live definition by id or slug; a ref a removed record holds answers ``None``."""
        index = _ref_index(self._all())
        definition = _resolve(workflow_ref, index)
        return None if definition is None else _presented(definition, index)

    def list(self) -> list[dict[str, Any]]:
        """List live definitions with most recently updated first."""
        return sorted(self._live(), key=lambda item: str(item.get("updated_at", "")), reverse=True)

    def has_live(self, workflow_id: str) -> bool:
        """Whether a live record is stored under ``workflow_id``.

        An identity check on a record's own id, not a user's ref, so no ref
        refusal applies.
        """
        return _live_with_id(workflow_id, self._all()) is not None

    def lineage_candidates(self) -> List[dict[str, Any]]:
        """Every definition a ``derived_from`` reference may name, removed ones included.

        This is the only read that returns tombstoned definitions. Lineage
        names a parent by id and revision, never by slug, so a removed
        parent still proves where a draft or run came from. Built-ins are
        included, so a copy saved from one records it as its parent.
        """
        return self._all()

    def search(
        self,
        intent: str,
        limit: int = _DEFAULT_SEARCH_LIMIT,
        *,
        source_format: str = "",
    ) -> List[dict[str, Any]]:
        """Rank saved definitions using deterministic local lexical similarity."""
        query_tokens = _tokens(intent)
        if not query_tokens or limit <= 0:
            return []

        ranked: list[tuple[int, str, dict[str, Any]]] = []
        for definition in self._live():
            if source_format and definition.get("format") != source_format:
                continue
            if not command_ref(definition):
                # No ref reaches it (a restored copy beside its tombstone, or a
                # hand-placed collision): it is not offered as an example.
                continue
            title_tokens = _tokens(f"{definition.get('slug', '')} {definition.get('name', '')}")
            description_tokens = _tokens(str(definition.get("description", "")))
            source_tokens = _tokens(str(definition.get("source", "")))
            score = 0
            for query in query_tokens:
                score += 8 * sum(_token_matches(query, token) for token in title_tokens)
                score += 4 * sum(_token_matches(query, token) for token in description_tokens)
                score += sum(_token_matches(query, token) for token in source_tokens)
            if score:
                ranked.append((score, str(definition.get("updated_at", "")), definition))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [definition for _, _, definition in ranked[:limit]]


def _lineage_exists(value: Any, definitions: list[dict[str, Any]]) -> bool:
    if not isinstance(value, dict):
        return False
    workflow_id = value.get("workflow_id")
    revision = value.get("revision")
    if (
        not isinstance(workflow_id, str)
        or not workflow_id
        or isinstance(revision, bool)
        or not isinstance(revision, int)
    ):
        return False
    # Two files can hold one id (a copied or restored record) and the library
    # reads them in no fixed order, so every copy of the id is checked.
    for definition in definitions:
        if definition.get("id") != workflow_id:
            continue
        if definition.get("revision") == revision:
            return True
        revisions = definition.get("revisions", [])
        if any(isinstance(item, dict) and item.get("revision") == revision for item in revisions):
            return True
    return False
