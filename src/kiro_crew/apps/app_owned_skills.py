"""Skills an app writes for the person (``permissions.skills: "own"``), held for the owner.

An app that declares ``permissions.skills`` as ``"own"``, with the owner's enable
standing, may create, update, turn off and delete skills in one namespace of its own,
``<skills>/<app>/user/<slug>``. Nothing it writes reaches an agent until the owner
approves it: a create or a changed body is staged as a candidate, listed in the
owner's pending-skill queue (``/api/skills/-/pending``) beside the auto-skill
candidates, and only an approval makes it live. Until then an update leaves the
approved body live. Turning a skill off needs no approval, because it
only removes context.

Layout, all under ``<skills>/<app>/user/``:

* ``<slug>/SKILL.md``: the approved body, live and in the catalog.
* ``.disabled/<slug>/``: the whole skill folder while the app has turned it off,
  moved there as it was, so anything the owner keeps beside ``SKILL.md`` comes back
  when it is turned on. A dot directory, so discovery never walks it.
* ``.pending/<slug>.md`` and ``.pending/<slug>.json``: the candidate nobody has
  approved yet and its record (``kind``, ``created_at``).
* ``.dismissed/<slug>.json``: the hash of the candidate the owner dismissed, so the
  app can show that it was dismissed. Cleared by the app's next write.
* ``<slug>/.kirocrew-app-skill.json``: written inside the folder when an approval
  makes it live, and the only thing that makes a live folder the app's. It moves
  with the folder when the app turns the skill off and on, and goes when the folder
  goes, so a folder the owner makes at that path later, or keeps there now, is the
  owner's: the app can neither read, change, turn off, delete nor back it up.

The packaged ``<skills>/<app>/<skill>`` links ``bridges_skills`` makes are never
touched, and a packaged skill named ``user`` is refused at validation for an app that
declares this permission. A namespace whose ``<app>`` or ``user`` entry is a link, or
not a directory, is refused whole (``namespace_unavailable``): the skills root is
writable from inside the sandbox, and a write must not follow a planted link.

The text an app may write is a ``SKILL.md`` and nothing else: frontmatter carrying
``name`` (equal to the slug), ``description`` and optionally ``triggers``, and a body.
No scripts, no other files, no other frontmatter key (``always`` would put the skill
in every turn's context). Text a credential redaction would change is refused, so the
bytes the owner reviews, the bytes promoted and the hash the app holds are the same.

Every function here is blocking. The caller holds the dashboard's skill write lock
(``prompts_skill_edits._SKILL_WRITE_LOCK``) across a read-compare-write, the same lock
every other ``SKILL.md`` writer takes. Rules: app-kit-platform.md section 5.3.
"""

from __future__ import annotations

import contextlib
import difflib
import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.apps.flag_grant import NOT_APPROVED, NOT_DECLARED, NOT_ENABLED
from kiro_crew.constants import WINDOWS_DEVICE_STEMS
from kiro_crew.security import redact
from kiro_crew.skills_body_reads import _normalize_skill_text
from kiro_crew.skills_discovery import _skippable_skill_dir

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader

logger = logging.getLogger(__name__)

#: The directory under ``<skills>/<app>/`` that holds the app's own skills.
USER_DIR = "user"
_PENDING_DIR = ".pending"
_DISABLED_DIR = ".disabled"
_DISMISSED_DIR = ".dismissed"
#: Every state folder under ``user/``. A dot folder, so skill discovery never walks it.
_STATE_DIRS = (_PENDING_DIR, _DISABLED_DIR, _DISMISSED_DIR)
#: The file an approval writes inside the skill folder it makes live, naming the app.
#: Kept in the folder, so it is gone when the owner deletes that folder and is never on
#: a folder the owner makes later at the same path.
OWNER_MARK = ".kirocrew-app-skill.json"

#: A slug: lowercase letters, digits and inner hyphens, at most 64 characters.
SLUG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")

#: The folder under the skills root an uninstall moves an app's own skills into. A dot
#: folder, so skill discovery never walks it.
BACKUPS_DIR_NAME = ".app-skill-backups"

#: The most skills one app may hold, live, turned off and pending together.
MAX_SKILLS_PER_APP = 100
#: The most dismissal records one app keeps for skills with nothing live or pending; the
#: oldest go first. Without it, create-then-dismiss grows the folder past every cap.
MAX_DISMISSED_PER_APP = 100
#: The largest ``SKILL.md`` an app may write, in UTF-8 bytes: the cap of an Agent SOP.
MAX_CONTENT_BYTES = 100_000
#: The largest approved body read back. The owner may edit one past what an app may
#: write, so this is a memory bound only: past it the skill is still live, unread.
_MAX_LIVE_BYTES = 4 * 1024 * 1024
#: The frontmatter keys an app's skill may carry.
ALLOWED_FRONTMATTER_KEYS = frozenset({"name", "description", "triggers"})
#: The largest record file read back (a ``.json`` beside a candidate).
_MAX_RECORD_BYTES = 4096

#: A candidate's id in the owner's pending queue. ``~`` is in no auto-skill slug and no
#: app name, so the two queues cannot name one candidate.
PENDING_ID_PREFIX = "app~"
_PENDING_ID_SEP = "~"

#: The statuses an app sees for one of its skills.
STATUS_PENDING = "pending"
STATUS_LIVE = "live"
STATUS_DISMISSED = "dismissed"


class AppSkillError(Exception):
    """A refused app-skill request: a machine-readable ``code`` and an HTTP ``status``."""

    def __init__(self, code: str, status: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.message = message


def names_user_dir(name: str) -> bool:
    """Whether a folder named *name* would land on ``user`` on some filesystem.

    macOS and Windows fold letter case, and Windows also drops trailing dots and
    spaces, so ``User`` and ``user.`` open the same folder as ``user``.
    """
    return name.rstrip(". ").casefold() == USER_DIR


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not manage skills now, or ``""``. Blocking; fails closed.

    ``FlagGrant.refusal`` of ``skills_grant.SKILLS``: the live manifest declares it, the
    owner approved it (an update or a re-registration that adds it waits for them), and
    the owner's sealed enable marker stands.
    """
    from kiro_crew.apps.skills_grant import SKILLS

    return SKILLS.refusal(app_name)


def _redacted(value: object) -> str:
    """*value* through the exfiltration-URL then the credential pass; ``""`` if not text."""
    return redact(value) if isinstance(value, str) else ""


def content_hash(content: str) -> str:
    """The sha256 hex digest of *content* as UTF-8: the ``hash`` and ``base_hash`` an app sees."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def pending_id(app_name: str, slug: str) -> str:
    """The id the owner's pending queue names *app_name*'s candidate *slug* by."""
    return f"{PENDING_ID_PREFIX}{app_name}{_PENDING_ID_SEP}{slug}"


def parse_pending_id(value: str) -> tuple[str, str] | None:
    """``(app, slug)`` for a pending-queue id :func:`pending_id` made, else ``None``."""
    if not value.startswith(PENDING_ID_PREFIX):
        return None
    app_name, sep, slug = value[len(PENDING_ID_PREFIX) :].partition(_PENDING_ID_SEP)
    if not sep or not _app_name_ok(app_name) or not SLUG_RE.fullmatch(slug):
        return None
    return app_name, slug


def is_pending_id(value: str) -> bool:
    """Whether *value* has the shape of an app candidate's id (well-formed or not)."""
    return value.startswith(PENDING_ID_PREFIX)


def undiscoverable_app_name(name: str) -> bool:
    """Whether the skill walk skips a folder called *name*, so no skill under it loads."""
    return _skippable_skill_dir(name)


def _app_name_ok(name: str) -> bool:
    from kiro_crew.apps.execution import APP_NAME_RE

    return bool(APP_NAME_RE.fullmatch(name))


def _now_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat(timespec="seconds")


def _frontmatter(text: str) -> dict[str, str]:
    """The fields the skills loader reads from *text*, newlines folded as it folds them.

    The loader reads a lone carriage return as a line break. Parsed raw, a field written
    after one (``always``) would pass as part of the line before and count once live.
    """
    from kiro_crew.skills import SkillsLoader

    return SkillsLoader._parse_frontmatter_text(_normalize_skill_text(text))


def validate_content(slug: str, content: Any) -> str:
    """The ``SKILL.md`` text *content*, checked for *slug*, or raise :class:`AppSkillError`."""
    if not isinstance(content, str) or not content.strip():
        raise AppSkillError("content_required", 400, "content must be a non-empty string")
    try:
        size = len(content.encode("utf-8"))
    except UnicodeEncodeError:
        raise AppSkillError(
            "content_not_encodable", 400, "content is not valid UTF-8 text"
        ) from None
    if size > MAX_CONTENT_BYTES:
        raise AppSkillError(
            "content_too_large", 413, f"content is larger than {MAX_CONTENT_BYTES} bytes"
        )
    if not content.lstrip("﻿").startswith("---"):
        raise AppSkillError(
            "frontmatter_required",
            422,
            "content must start with frontmatter carrying name and description",
        )
    meta = _frontmatter(content)
    if meta.get("_html:body"):
        # The loader skips a SKILL.md whose body is a saved web page.
        raise AppSkillError(
            "content_not_markdown", 422, "the skill body must be Markdown, not HTML"
        )
    extra = sorted(k for k in meta if k not in ALLOWED_FRONTMATTER_KEYS)
    if extra:
        raise AppSkillError(
            "unsupported_frontmatter_key",
            422,
            "frontmatter may carry only name, description and triggers; found " + ", ".join(extra),
        )
    if meta.get("name", "").strip() != slug:
        raise AppSkillError(
            "skill_name_mismatch", 422, "frontmatter name must equal the skill's slug"
        )
    if not meta.get("description", "").strip():
        raise AppSkillError("description_required", 422, "frontmatter must carry a description")
    if _redacted(content) != content:
        raise AppSkillError(
            "skill_content_has_credentials",
            422,
            "content holds a credential; remove it, since skill text enters agent context",
        )
    return content


def validate_slug(slug: Any) -> str:
    """*slug* when it is one, or raise :class:`AppSkillError`."""
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug):
        raise AppSkillError(
            "invalid_slug",
            400,
            "slug must be 1-64 lowercase letters, digits and inner hyphens",
        )
    if slug in WINDOWS_DEVICE_STEMS or _skippable_skill_dir(slug):
        # A folder of this name cannot be made on Windows, or is never walked for
        # skills: an approval would answer live for a skill no agent can read.
        raise AppSkillError("invalid_slug", 400, "slug is a reserved folder name; pick another")
    return slug


# -- no-follow file primitives ---------------------------------------------------


def _is_real_dir(path: Path) -> bool:
    """Whether *path* is a directory that is not a link or junction (no follow)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not platform_compat.is_link_or_junction(path)


def _refuse_unless_dir_or_absent(path: Path) -> None:
    """Raise ``namespace_unavailable`` when *path* exists and is not a real directory."""
    if not os.path.lexists(path):
        return
    if not _is_real_dir(path):
        raise AppSkillError(
            "namespace_unavailable",
            409,
            "the app's skill folder is not a plain directory; it was left untouched",
        )


def _read_file(path: Path, cap: int) -> str | None:
    """*path*'s text when it is a regular file of at most *cap* bytes, else ``None``.

    Read through ``jsonl_util.open_regular_nofollow``, which refuses a link, a
    reparse point and a FIFO in the same operation that opens, so anything but a
    regular file planted at the name is "absent", never followed or waited on.
    """
    from kiro_crew.jsonl_util import open_regular_nofollow

    try:
        with open_regular_nofollow(path, max_bytes=cap) as handle:
            raw = handle.read()
    except (OSError, ValueError):
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _read_record(path: Path) -> dict[str, Any]:
    text = _read_file(path, _MAX_RECORD_BYTES)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _make_dir(directory: Path) -> None:
    """Create *directory* if absent; refuse it when it is a link or not a directory."""
    _refuse_unless_dir_or_absent(directory)
    try:
        os.mkdir(directory, 0o700)
    except FileExistsError:
        pass
    _refuse_unless_dir_or_absent(directory)


def _write_file(directory: Path, name: str, text: str) -> None:
    """Atomically write *text* to ``directory/name``, creating *directory* if absent.

    The directory is screened by ``lstat`` and, where the platform can pin, the
    write is staged and published through a descriptor of it, so a link planted at
    the folder or the file name is not written through. The ancestors are screened,
    not pinned against a swap racing the write; a process able to win that race can
    already write the skills root itself. Elsewhere the by-name atomic replace is
    the floor, which replaces a link at the leaf rather than writing through it.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.atomic_write import atomic_write, pinned_parent_replace_supported

    _make_dir(directory)
    target = directory / name
    if pinned_fs.supports_pinned_walk() and pinned_parent_replace_supported():
        try:
            dir_fd = pinned_fs.open_dir_pinned(directory, what="app skill folder")
        except pinned_fs.PinnedPathRefusal:
            raise AppSkillError(
                "namespace_unavailable", 409, "the app's skill folder is not a plain directory"
            ) from None
        try:
            atomic_write(target, text, newline="", parent_dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
        return
    atomic_write(target, text, newline="")


def _remove_file(path: Path) -> bool:
    """Unlink *path* (a link is removed, never followed). True when something was removed.

    The folder is screened first: a link or junction planted at a state folder
    (``.pending``, ``.disabled``, ``.dismissed``) refuses ``namespace_unavailable``
    rather than being walked, so a state file's name never reaches a file outside
    the namespace. Where the platform can pin, the unlink runs relative to a pinned
    descriptor of the folder, so a folder swapped for a link after the screen is
    refused too.
    """
    from kiro_crew import pinned_fs

    directory = path.parent
    if not os.path.lexists(directory):
        return False
    _refuse_unless_dir_or_absent(directory)
    try:
        if pinned_fs.supports_pinned_walk() and os.unlink in os.supports_dir_fd:
            try:
                dir_fd = pinned_fs.open_dir_pinned(directory, what="app skill folder")
            except pinned_fs.PinnedPathRefusal:
                raise AppSkillError(
                    "namespace_unavailable", 409, "the app's skill folder is not a plain directory"
                ) from None
            try:
                os.unlink(path.name, dir_fd=dir_fd)
            finally:
                os.close(dir_fd)
        else:
            os.unlink(path)
    except FileNotFoundError:
        return False
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return False
        raise
    return True


def _move_dir(src: Path, dst: Path) -> None:
    """Rename the real directory *src* to *dst*, an absent name, following no link.

    Both parents are screened and, where the platform can pin, the rename runs
    between pinned descriptors of them, so a parent swapped for a link after the
    screen is refused rather than followed.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.atomic_write import rename_with_retry

    unavailable = AppSkillError(
        "namespace_unavailable", 409, "the app's skill folder is not a plain directory"
    )
    _refuse_unless_dir_or_absent(src.parent)
    _refuse_unless_dir_or_absent(dst.parent)
    if not _is_real_dir(src) or os.path.lexists(dst):
        raise unavailable
    if pinned_fs.supports_pinned_walk() and os.rename in os.supports_dir_fd:
        try:
            src_fd = pinned_fs.open_dir_pinned(src.parent, what="app skill folder")
        except pinned_fs.PinnedPathRefusal:
            raise unavailable from None
        try:
            try:
                dst_fd = pinned_fs.open_dir_pinned(dst.parent, what="app skill folder")
            except pinned_fs.PinnedPathRefusal:
                raise unavailable from None
            try:
                os.rename(src.name, dst.name, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
            finally:
                os.close(dst_fd)
        finally:
            os.close(src_fd)
        return
    rename_with_retry(src, dst)


def _list_or_raise(directory: Path) -> list[str]:
    """The entry names of a real *directory*, none when absent; ``OSError`` if unreadable."""
    return sorted(os.listdir(directory)) if _is_real_dir(directory) else []


def _list_names(directory: Path) -> list[str]:
    """The entry names of a real *directory*, or none."""
    if not _is_real_dir(directory):
        return []
    try:
        return sorted(os.listdir(directory))
    except OSError:
        return []


# -- the store -------------------------------------------------------------------


@dataclass(frozen=True)
class _Live:
    """An approved skill. ``content`` is ``None`` when its body cannot be read.

    The mark and a ``SKILL.md`` make a skill live, never its text, so a body the owner
    made too large, not UTF-8 or a link can still be turned off and deleted.
    """

    content: str | None
    enabled: bool
    modified_at: str | None = None


def _modified_iso(path: Path) -> str | None:
    """*path*'s last change as an ISO time, read without following a link, or ``None``."""
    try:
        stamp = os.lstat(path).st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat(timespec="seconds")


class AppSkillStore:
    """One app's own skills under the skills root *loader* reads.

    Live bodies are created, replaced and removed through the loader's own
    ``create_skill`` / ``update_skill`` / ``delete_skill``, which pin their parent
    chain; the state files beside them go through the no-follow primitives above.
    """

    def __init__(self, loader: SkillsLoader, app_name: str) -> None:
        if not _app_name_ok(app_name):
            raise AppSkillError("invalid_app", 400, "not an app name")
        self.loader = loader
        self.app = app_name
        self.root: Path = loader._dir
        self.app_dir = self.root / app_name
        self.ns = self.app_dir / USER_DIR

    # ---- paths and reads

    def live_name(self, slug: str) -> str:
        """The catalog key of *slug*'s live skill."""
        return f"{self.app}/{USER_DIR}/{slug}"

    def check_namespace(self) -> None:
        """Refuse an ``<app>``, ``user`` or state folder that is a link or not a directory."""
        _refuse_unless_dir_or_absent(self.app_dir)
        _refuse_unless_dir_or_absent(self.ns)
        for sub in _STATE_DIRS:
            _refuse_unless_dir_or_absent(self.ns / sub)

    def _write(self, sub: str, name: str, text: str) -> None:
        """Write a state file under ``user/<sub>/``, creating the namespace screened."""
        self.root.mkdir(parents=True, exist_ok=True)
        _make_dir(self.app_dir)
        _make_dir(self.ns)
        _write_file(self.ns / sub, name, text)

    def _foreign(self, slug: str) -> bool:
        """Whether something the app did not make holds *slug*, turned on or off."""
        return any(
            os.path.lexists(folder) and not _owned_folder(folder, self.app)
            for folder in (self.ns / slug, self.ns / _DISABLED_DIR / slug)
        )

    def _mark_owned(self, slug: str) -> None:
        mark = {"app": self.app, "approved_at": _now_iso()}
        _write_file(self.ns / slug, OWNER_MARK, json.dumps(mark))

    def _live(self, slug: str) -> _Live | None:
        """The approved skill at *slug*, on or off; only a folder with the app's mark is one."""
        for folder, enabled in ((self.ns / slug, True), (self.ns / _DISABLED_DIR / slug, False)):
            body = folder / "SKILL.md"
            if _owned_folder(folder, self.app) and os.path.lexists(body) and not _is_real_dir(body):
                return _Live(_read_file(body, _MAX_LIVE_BYTES), enabled, _modified_iso(body))
        return None

    def _pending(self, slug: str) -> tuple[str, dict[str, Any]] | None:
        record = _read_record(self.ns / _PENDING_DIR / f"{slug}.json")
        if record.get("app") != self.app:
            return None
        text = _read_file(self.ns / _PENDING_DIR / f"{slug}.md", MAX_CONTENT_BYTES)
        return None if text is None else (text, record)

    def _dismissed(self, slug: str) -> dict[str, Any] | None:
        record = _read_record(self.ns / _DISMISSED_DIR / f"{slug}.json")
        return record if record.get("app") == self.app else None

    def _refuse_foreign_state(self, sub: str, slug: str) -> None:
        """Refuse to write *slug*'s state files over ones whose record is not the app's."""
        folder = self.ns / sub
        held = any(os.path.lexists(folder / f"{slug}{ext}") for ext in (".md", ".json"))
        if held and _read_record(folder / f"{slug}.json").get("app") != self.app:
            raise AppSkillError(
                "app_skill_slug_taken", 409, "the owner keeps a file of this name; pick another"
            )

    def _drop_dismissed(self, slug: str) -> bool:
        """Remove *slug*'s dismissal record when it is the app's."""
        if self._dismissed(slug) is None:
            return False
        return _remove_file(self.ns / _DISMISSED_DIR / f"{slug}.json")

    def slugs(self) -> list[str]:
        """Every slug with a live, turned-off, pending or dismissed entry."""
        found: set[str] = set()
        for name in _list_names(self.ns):
            if SLUG_RE.fullmatch(name) and _owned_folder(self.ns / name, self.app):
                found.add(name)
        for name in _list_names(self.ns / _DISABLED_DIR):
            if SLUG_RE.fullmatch(name) and _owned_folder(self.ns / _DISABLED_DIR / name, self.app):
                found.add(name)
        for sub, suffix in (
            (_PENDING_DIR, ".md"),
            (_DISMISSED_DIR, ".json"),
        ):
            for name in _list_names(self.ns / sub):
                stem = name[: -len(suffix)] if name.endswith(suffix) else ""
                if stem and SLUG_RE.fullmatch(stem):
                    found.add(stem)
        return sorted(found)

    def _held_count(self) -> int:
        """Skills that count toward the cap: those with a live or pending body."""
        return sum(
            1 for slug in self.slugs() if self._live(slug) is not None or self._pending(slug)
        )

    def entry(self, slug: str) -> dict[str, Any] | None:
        """What the app sees for *slug*, or ``None`` when nothing holds it."""
        live = self._live(slug)
        pending = self._pending(slug)
        dismissed = self._dismissed(slug)
        if live is None and pending is None and dismissed is None:
            return None
        head = pending[0] if pending is not None else (live.content if live else None)
        meta: dict[str, str] = {}
        if head is not None:
            meta = _frontmatter(head)
        if pending is not None:
            status = STATUS_PENDING
        elif dismissed is not None:
            status = STATUS_DISMISSED
        else:
            status = STATUS_LIVE
        updated = (
            (pending[1].get("created_at") if pending else None)
            or (dismissed.get("dismissed_at") if dismissed else None)
            or (live.modified_at if live else None)
        )
        return {
            "slug": slug,
            "name": self.live_name(slug),
            # The owner may edit an approved body, so its text can hold a credential the
            # app never wrote: the app sees it as the owner's queue shows it.
            "description": _redacted(meta.get("description", "")),
            "triggers": _redacted(meta.get("triggers", "")),
            "status": status,
            "live": live is not None,
            "enabled": bool(live.enabled) if live is not None else True,
            "hash": content_hash(head) if head is not None else None,
            "liveHash": (
                content_hash(live.content)
                if live is not None and live.content is not None
                else None
            ),
            "updatedAt": updated if isinstance(updated, str) else None,
        }

    def list(self) -> list[dict[str, Any]]:
        """Every one of the app's skills, as :meth:`entry` describes it."""
        self.check_namespace()
        return [e for slug in self.slugs() if (e := self.entry(slug)) is not None]

    # ---- the app's writes

    def _stage(self, slug: str, content: str, *, kind: str) -> None:
        record = {"app": self.app, "slug": slug, "kind": kind, "created_at": _now_iso()}
        self._refuse_foreign_state(_PENDING_DIR, slug)
        # The body last: it alone makes a candidate, so a write that fails has staged
        # nothing, and a record left without a body is written over by the next one.
        self._write(_PENDING_DIR, f"{slug}.json", json.dumps(record))
        self._write(_PENDING_DIR, f"{slug}.md", content)
        # The candidate stands from here; a dismissal record left beside it is outranked
        # by it and goes when the candidate is approved.
        with contextlib.suppress(OSError, AppSkillError):
            self._drop_dismissed(slug)
        from kiro_crew.skills_auto_model import _emit_pending_staged

        name = self.live_name(slug)
        meta = _frontmatter(content)
        _emit_pending_staged(
            {
                "slug": pending_id(self.app, slug),
                "name": name,
                "app": self.app,
                "kind": kind,
                "target": name if kind == "update" else "",
                "description": _redacted(str(meta.get("description") or "")),
                "triggers": _redacted(str(meta.get("triggers") or "")),
            }
        )

    def _drop_pending(self, slug: str) -> bool:
        record = self.ns / _PENDING_DIR / f"{slug}.json"
        if _read_record(record).get("app") != self.app:
            return False
        removed = _remove_file(self.ns / _PENDING_DIR / f"{slug}.md")
        _remove_file(record)
        return removed

    def create(self, slug: str, content: str) -> dict[str, Any]:
        """Stage a new skill for the owner's approval."""
        validate_slug(slug)
        validate_content(slug, content)
        self.check_namespace()
        if self._live(slug) is not None or self._pending(slug) is not None:
            raise AppSkillError(
                "app_skill_exists", 409, "a skill with this slug exists; update it instead"
            )
        if self._foreign(slug):
            raise AppSkillError(
                "app_skill_slug_taken", 409, "the owner keeps a skill of this name; pick another"
            )
        if self._held_count() >= MAX_SKILLS_PER_APP:
            raise AppSkillError(
                "app_skill_limit", 429, f"an app may hold at most {MAX_SKILLS_PER_APP} skills"
            )
        self._stage(slug, content, kind="new")
        return self.entry(slug) or {}

    def update(self, slug: str, content: str, base_hash: Any) -> dict[str, Any]:
        """Stage a changed body; the approved body stays live until the owner approves."""
        validate_slug(slug)
        validate_content(slug, content)
        if not isinstance(base_hash, str) or not base_hash:
            raise AppSkillError("base_hash_required", 400, "base_hash is required")
        self.check_namespace()
        live = self._live(slug)
        pending = self._pending(slug)
        head = pending[0] if pending is not None else (live.content if live else None)
        if head is None and live is not None:
            raise AppSkillError("namespace_unavailable", 409, "the live skill cannot be read")
        if head is None:
            raise AppSkillError("app_skill_not_found", 404, "no skill of this app has that slug")
        if content_hash(head) != base_hash:
            raise AppSkillError(
                "hash_mismatch", 409, "the skill changed since base_hash was read; read it again"
            )
        if live is not None and content == live.content:
            # Back to the approved body: nothing to review.
            if self._drop_pending(slug):
                self._emit_consumed(slug, "withdrawn")
            self._drop_dismissed(slug)
        elif pending is None or content != pending[0]:
            self._stage(slug, content, kind="update" if live is not None else "new")
        return self.entry(slug) or {}

    def set_enabled(self, slug: str, enabled: Any) -> dict[str, Any]:
        """Turn an approved skill on or off. No approval: the body was approved."""
        validate_slug(slug)
        if not isinstance(enabled, bool):
            raise AppSkillError("enabled_required", 400, "enabled must be true or false")
        self.check_namespace()
        live = self._live(slug)
        if live is None:
            raise AppSkillError(
                "app_skill_not_live", 409, "only an approved skill can be turned on or off"
            )
        if live.enabled != enabled:
            live_dir = self.ns / slug
            parked = self.ns / _DISABLED_DIR / slug
            if enabled:
                if self._foreign(slug):
                    raise AppSkillError(
                        "app_skill_slug_taken",
                        409,
                        "the owner keeps a skill of this name; it was left untouched",
                    )
                try:
                    _move_dir(parked, live_dir)
                except (OSError, AppSkillError):
                    raise AppSkillError(
                        "namespace_unavailable", 409, "the skill could not be turned on"
                    ) from None
            else:
                # Moving the folder would take the owner's nested skills with it.
                self._refuse_nested(slug, live_dir)
                _make_dir(self.ns / _DISABLED_DIR)
                try:
                    _move_dir(live_dir, parked)
                except OSError:
                    raise AppSkillError(
                        "namespace_unavailable", 409, "the skill could not be turned off"
                    ) from None
            invalidate_catalogs(self.root)
        return self.entry(slug) or {}

    def delete(self, slug: str) -> bool:
        """Remove every trace of *slug*: live, turned off, pending and dismissed."""
        validate_slug(slug)
        self.check_namespace()
        removed = False
        live = self._live(slug)
        if live is not None and live.enabled:
            from kiro_crew.skills import SkillHasNestedSkills

            try:
                removed = bool(self.loader.delete_skill(self.live_name(slug)))
            except SkillHasNestedSkills:
                # The owner put skills of their own inside this one's folder; a
                # delete removes exactly what it names, so nothing is touched.
                raise AppSkillError(
                    "app_skill_has_nested",
                    409,
                    "the owner keeps other skills inside this skill's folder",
                ) from None
        if live is not None and not live.enabled:
            removed = self._remove_parked(slug) or removed
        if self._drop_pending(slug):
            removed = True
            self._emit_consumed(slug, "withdrawn")
        removed = self._drop_dismissed(slug) or removed
        if live is not None:
            invalidate_catalogs(self.root)
        return removed

    def _refuse_nested(self, slug: str, folder: Path) -> None:
        """Refuse when the owner keeps skills of their own inside *slug*'s *folder*."""
        from kiro_crew.skills import SkillHasNestedSkills

        try:
            SkillHasNestedSkills.refuse_if_any(self.live_name(slug), folder)
        except SkillHasNestedSkills:
            raise AppSkillError(
                "app_skill_has_nested",
                409,
                "the owner keeps other skills inside this skill's folder",
            ) from None
        except OSError:
            # A folder that cannot be read may hold such a skill.
            raise AppSkillError(
                "namespace_unavailable", 409, "the skill's folder could not be read"
            ) from None

    def _remove_parked(self, slug: str) -> bool:
        """Remove the turned-off folder ``.disabled/<slug>/``; a link there is unlinked."""
        parked = self.ns / _DISABLED_DIR / slug
        _refuse_unless_dir_or_absent(self.ns / _DISABLED_DIR)
        if platform_compat.is_link_or_junction(parked):
            platform_compat.unlink_link_or_junction(parked)
            return True
        if not _is_real_dir(parked):
            return False
        self._refuse_nested(slug, parked)
        # As the loader deletes a live one: a read-only file is cleared, not stopped at.
        stuck: list[str] = []
        if not platform_compat.rmtree_force(parked, failures=stuck):
            raise AppSkillError(
                "namespace_unavailable", 409, "the skill's folder could not be removed"
            )
        return True

    def _replace_parked(self, slug: str, text: str) -> None:
        """Replace a turned-off skill's body as ``update_skill`` replaces a live one.

        Through the loader's own writer, so the owner's mode and access-control list on
        the file carry over.
        """
        from kiro_crew import pinned_fs
        from kiro_crew.atomic_write import pinned_parent_replace_supported

        folder = self.ns / _DISABLED_DIR / slug
        dir_fd: int | None = None
        if pinned_fs.supports_pinned_walk() and pinned_parent_replace_supported():
            try:
                dir_fd = pinned_fs.open_dir_pinned(folder, what="app skill folder")
            except pinned_fs.PinnedPathRefusal:
                raise AppSkillError(
                    "namespace_unavailable", 409, "the app's skill folder is not a plain directory"
                ) from None
        try:
            if not self.loader._write_skill_md(folder / "SKILL.md", text, dir_fd=dir_fd):
                raise AppSkillError("namespace_unavailable", 409, "the skill could not be replaced")
        finally:
            if dir_fd is not None:
                os.close(dir_fd)

    def _emit_consumed(self, slug: str, outcome: str, name: str = "") -> None:
        _emit_consumed(self.app, slug, outcome, name)

    # ---- the owner's review

    def _review_digest(self, candidate: str, live: _Live | None) -> str:
        """The ``content_sha256`` the owner's review returns and approve and dismiss check.

        For a new skill it is the candidate's own hash. For an update it binds the
        candidate and the live body the diff was drawn against, so an approval never
        replaces a live body the owner changed after reading the diff.
        """
        if live is None:
            return content_hash(candidate)
        bound = f"{content_hash(candidate)}\n{content_hash(live.content or '')}"
        return content_hash(bound)

    def pending_row(self, slug: str) -> dict[str, Any] | None:
        """The owner's pending-queue row for *slug*'s candidate, redacted."""
        pending = self._pending(slug)
        return None if pending is None else self._row(slug, pending, self._live(slug))

    def _row(
        self, slug: str, pending: tuple[str, dict[str, Any]], live: _Live | None
    ) -> dict[str, Any]:
        """The queue row for one read of the candidate and the live body."""
        text, record = pending
        meta = _frontmatter(text)
        kind = "update" if live is not None else "new"
        return {
            "slug": pending_id(self.app, slug),
            "name": self.live_name(slug),
            "description": _redacted(meta.get("description", "")),
            "triggers": _redacted(meta.get("triggers", "")),
            "has_scripts": False,
            "created_at": (
                record.get("created_at", "") if isinstance(record.get("created_at"), str) else ""
            ),
            "source": "app",
            "app": self.app,
            "kind": kind,
            "target": self.live_name(slug) if kind == "update" else None,
            "base_version": None,
            "script_validation": {"ok": True, "report": {}},
        }

    def pending_detail(self, slug: str) -> dict[str, Any] | None:
        """The candidate as the owner reviews it: the body and, for an update, the diff."""
        pending = self._pending(slug)
        if pending is None:
            return None
        # One read of each body: the row, the digest and the diff name the same bytes.
        live = self._live(slug)
        row = self._row(slug, pending, live)
        text = pending[0]
        shown = _redacted(text)
        detail: dict[str, Any] = {
            **row,
            "content": shown,
            "scripts": [],
            "meta": {"kind": row["kind"], "target": row["target"], "app": self.app},
            "content_sha256": self._review_digest(text, live),
        }
        if live is not None and live.content is not None:
            live_body = _redacted(live.content)
            diff = "".join(
                difflib.unified_diff(
                    live_body.splitlines(keepends=True),
                    shown.splitlines(keepends=True),
                    fromfile=f"{row['name']} (live)",
                    tofile=f"{row['name']} (proposed)",
                )
            )
            detail["update_preview"] = {
                "live_body": live_body,
                "proposed_body": shown,
                "diff": diff,
                "from_version": None,
                "to_version": None,
                "stale_base": False,
                # A candidate never holds a credential, so one hidden in the live body
                # is replaced by an approval, and the redacted diff cannot show it.
                "replaces_redacted": live_body != live.content,
            }
        return detail

    def approve(self, slug: str, seen_sha256: str) -> str:
        """Promote the candidate the owner read; raises ``PendingApprovalRefused``."""
        from kiro_crew.skills import PendingApprovalRefused

        try:
            self.check_namespace()
        except AppSkillError:
            raise PendingApprovalRefused("invalid_layout") from None
        pending = self._pending(slug)
        if pending is None:
            raise PendingApprovalRefused("not_found")
        text = pending[0]
        live = self._live(slug)
        if live is not None and live.content is None:
            # No diff could be drawn, so the owner never saw what this would replace.
            raise PendingApprovalRefused("promotion_failed")
        if self._review_digest(text, live) != seen_sha256:
            # The candidate, or the live body its diff was read against, changed.
            raise PendingApprovalRefused("content_changed")
        if _redacted(text) != text:
            # Written into the folder by something other than the app's route (which
            # refuses such text): the owner reviewed a redacted view, so the raw
            # bytes are not what they approved.
            raise PendingApprovalRefused("redaction_failed")
        try:
            # The same contract the app's route enforces, for a candidate that reached
            # the folder another way.
            validate_content(slug, text)
        except AppSkillError:
            raise PendingApprovalRefused("invalid_candidate") from None
        name = self.live_name(slug)
        if live is None and self._foreign(slug):
            # The owner keeps a skill of this name: the app's candidate never replaces it.
            raise PendingApprovalRefused("live_exists")
        try:
            if live is None:
                if not self.loader.create_skill(name, text):
                    raise PendingApprovalRefused("promotion_failed")
                try:
                    self._mark_owned(slug)
                except (OSError, AppSkillError):
                    # Unmarked, the folder would read as the owner's: take it back out.
                    self.loader.delete_skill(name)
                    raise
            elif live.enabled:
                if not self.loader.update_skill(name, text):
                    raise PendingApprovalRefused("promotion_failed")
            else:
                self._replace_parked(slug, text)
        except (OSError, AppSkillError):
            raise PendingApprovalRefused("promotion_failed") from None
        self._drop_pending(slug)
        self._drop_dismissed(slug)
        invalidate_catalogs(self.root)
        self._emit_consumed(slug, "approved", name)
        return name

    def dismiss(self, slug: str, seen_sha256: str | None) -> bool:
        """Drop the candidate, keeping the approved body; raises ``PendingDismissRefused``."""
        from kiro_crew.skills import PendingDismissRefused

        pending = self._pending(slug)
        if pending is None:
            return False
        digest = content_hash(pending[0])
        # A dismissal changes no live body, so the candidate's own hash names it too.
        named = {digest, self._review_digest(pending[0], self._live(slug))}
        if seen_sha256 is not None and seen_sha256 not in named:
            raise PendingDismissRefused("content_changed")
        try:
            self._refuse_foreign_state(_DISMISSED_DIR, slug)
            self._write(
                _DISMISSED_DIR,
                f"{slug}.json",
                json.dumps({"app": self.app, "hash": digest, "dismissed_at": _now_iso()}),
            )
        except AppSkillError:
            raise PendingDismissRefused("invalid_layout") from None
        self._drop_pending(slug)
        self._emit_consumed(slug, "dismissed")
        self._prune_dismissed()
        return True

    def _prune_dismissed(self) -> None:
        """Keep at most ``MAX_DISMISSED_PER_APP`` records for skills that hold nothing else.

        A record beside a live or pending body is part of that skill and stays; only
        dismissed-only records count, and the oldest dismissal goes first.
        """
        alone: list[tuple[str, str]] = []
        for name in _list_names(self.ns / _DISMISSED_DIR):
            slug = name[: -len(".json")] if name.endswith(".json") else ""
            if not slug or not SLUG_RE.fullmatch(slug):
                continue
            if self._live(slug) is not None or self._pending(slug) is not None:
                continue
            record = self._dismissed(slug)
            if record is None:
                continue
            when = record.get("dismissed_at")
            alone.append((when if isinstance(when, str) else "", slug))
        alone.sort()
        for _when, slug in alone[: max(0, len(alone) - MAX_DISMISSED_PER_APP)]:
            self._drop_dismissed(slug)


def _emit_consumed(app_name: str, slug: str, outcome: str, name: str = "") -> None:
    """Tell the pending-consumed hook *app_name*'s candidate *slug* left the queue.

    ``consumed_at`` is what lets the dashboard retire the candidate's "awaiting
    review" notice, the same payload the auto-skill queue sends.
    """
    from kiro_crew.skills_auto_model import _emit_pending_consumed

    payload: dict[str, Any] = {
        "slug": pending_id(app_name, slug),
        "app": app_name,
        "outcome": outcome,
        "consumed_at": datetime.now(tz=timezone.utc).isoformat(),
    }
    if name:
        payload["name"] = name
    _emit_pending_consumed(payload)


def invalidate_catalogs(skills_root: Path) -> None:
    """Drop every open loader's catalog of *skills_root*, so a change shows at once."""
    from kiro_crew import skill_live_loaders

    try:
        skill_live_loaders.invalidate_loaders_of(skills_root)
    except Exception:  # noqa: BLE001 - the write stands; the catalog TTL converges
        logger.debug("app skill catalog invalidation failed", exc_info=True)


def _is_installed(app_name: str) -> bool:
    """Whether *app_name* has an install record. A candidate folder for a name with
    none is no app's: the label "from app X" must name an app the owner installed."""
    from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir

    try:
        return (app_dir(app_name) / INSTALLED_META_FILENAME).is_file()
    except (OSError, ValueError):
        return False


def apps_with_pending(loader: SkillsLoader) -> list[str]:
    """Installed apps that have a candidate folder under *loader*'s skills root."""
    out: list[str] = []
    for name in _list_names(loader._dir):
        if not _app_name_ok(name):
            continue
        if not _is_real_dir(loader._dir / name / USER_DIR / _PENDING_DIR):
            continue
        if _is_installed(name):
            out.append(name)
    return out


def _owner_store(loader: SkillsLoader, value: str) -> tuple[AppSkillStore, str] | None:
    """The store and slug a pending-queue id names, when it names an installed app's."""
    parsed = parse_pending_id(value)
    if parsed is None or not _is_installed(parsed[0]):
        return None
    return AppSkillStore(loader, parsed[0]), parsed[1]


def owner_pending_detail(loader: SkillsLoader, value: str) -> dict[str, Any] | None:
    """The candidate a pending-queue id names, for the owner's review, or ``None``."""
    found = _owner_store(loader, value)
    if found is None:
        return None
    store, slug = found
    try:
        store.check_namespace()
    except AppSkillError:
        return None
    return store.pending_detail(slug)


@contextlib.contextmanager
def owner_review_lock(value: str) -> Iterator[None]:
    """Hold the record lock of the app a pending-queue id names, around an owner's verdict.

    An uninstall holds the same lock from its backup to its commit, so a verdict lands
    before the backup (and moves with it) or finds no install record, never between the
    two, where it would leave a live skill of an app that is gone. Taken before the
    skill write lock, the order the app's own routes use. An id that names no app holds
    nothing: the verdict answers not found.
    """
    parsed = parse_pending_id(value)
    if parsed is None or not _is_installed(parsed[0]):
        yield
        return
    from kiro_crew.apps.manager import app_record_lock

    with app_record_lock(parsed[0]):
        yield


def owner_approve(loader: SkillsLoader, value: str, seen_sha256: str) -> str:
    """Promote the candidate a pending-queue id names; raises ``PendingApprovalRefused``.

    The caller holds :func:`owner_review_lock`, then the skill write lock.
    """
    from kiro_crew.skills import PendingApprovalRefused

    found = _owner_store(loader, value)
    if found is None:
        raise PendingApprovalRefused("not_found")
    store, slug = found
    return store.approve(slug, seen_sha256)


def owner_dismiss(loader: SkillsLoader, value: str, seen_sha256: str | None) -> bool:
    """Dismiss the candidate a pending-queue id names; raises ``PendingDismissRefused``.

    The caller holds :func:`owner_review_lock`, then the skill write lock.
    """
    found = _owner_store(loader, value)
    if found is None:
        return False
    store, slug = found
    return store.dismiss(slug, seen_sha256)


def list_all_pending(loader: SkillsLoader) -> list[dict[str, Any]]:
    """Every installed app's candidates, as owner pending-queue rows."""
    rows: list[dict[str, Any]] = []
    for name in apps_with_pending(loader):
        store = AppSkillStore(loader, name)
        try:
            store.check_namespace()
        except AppSkillError:
            continue
        for entry in _list_names(store.ns / _PENDING_DIR):
            stem = entry[:-3] if entry.endswith(".md") else ""
            if stem and SLUG_RE.fullmatch(stem) and (row := store.pending_row(stem)):
                rows.append(row)
    return rows


def _owned_folder(folder: Path, app_name: str) -> bool:
    """Whether the real directory *folder* carries *app_name*'s approval mark."""
    if not _is_real_dir(folder):
        return False
    return _read_record(folder / OWNER_MARK).get("app") == app_name


def _back_up_folder(folder: Path, dest: Path) -> None:
    """Move the marked skill *folder* to *dest*, leaving nested skills of the owner's."""
    from kiro_crew.skills import SkillHasNestedSkills

    try:
        SkillHasNestedSkills.refuse_if_any(folder.name, folder)
    except SkillHasNestedSkills:
        # The person keeps skills inside this one: they stay at their paths.
        os.mkdir(dest, 0o700)
        for leaf in ("SKILL.md", OWNER_MARK):
            if os.path.lexists(folder / leaf):
                shutil.move(str(folder / leaf), str(dest / leaf))
        return
    shutil.move(str(folder), str(dest))


def _back_up_parked(parked: Path, dest: Path, app_name: str) -> None:
    """Move the turned-off skills in *parked* that carry the app's mark to *dest*."""
    owned = [n for n in _list_or_raise(parked) if _owned_folder(parked / n, app_name)]
    if owned:
        os.mkdir(dest, 0o700)
    for name in owned:
        _back_up_folder(parked / name, dest / name)
    try:
        os.rmdir(parked)
    except OSError:
        # Something the app did not make is in it: it is the person's, and stays.
        pass


def _back_up_records(state_dir: Path, dest: Path, app_name: str) -> None:
    """Move the candidates or dismissals in *state_dir* whose record names the app."""
    for name in _list_or_raise(state_dir):
        slug = name[: -len(".json")] if name.endswith(".json") else ""
        if not SLUG_RE.fullmatch(slug) or _read_record(state_dir / name).get("app") != app_name:
            continue
        dest.mkdir(mode=0o700, exist_ok=True)
        for leaf in (f"{slug}.md", name):
            if os.path.lexists(state_dir / leaf):
                shutil.move(str(state_dir / leaf), str(dest / leaf))
    try:
        os.rmdir(state_dir)
    except OSError:
        # Absent, or it holds something the app did not make, which stays.
        pass


def backup_and_remove(skills_root: Path, app_name: str, backups_root: Path) -> Path | None:
    """Move *app_name*'s own skills out of the catalog into *backups_root*, on uninstall.

    These are the person's own words, so they are kept: the candidates, the dismissals
    and every folder, live or turned off, carrying the app's approval mark move to
    ``<backups_root>/<app>-<UTC stamp>/``. Returns where they went, or ``None`` when
    there was nothing to move. The namespace is screened as the store screens it: an
    ``<app>`` entry that is a link or not a directory is left untouched, and a
    ``user`` or state-folder entry that is a link is unlinked, never followed. A
    folder with no mark, and a state file whose record does not name the app, is the
    person's own and stays, whatever the folders around it are called. A marked folder that
    holds the person's own nested skills keeps them where they are: only its
    ``SKILL.md`` and mark move. Raises ``OSError`` when a move fails, after putting
    back what already moved.
    """
    if not _app_name_ok(app_name):
        return None
    app_dir = skills_root / app_name
    if not os.path.lexists(app_dir) or not _is_real_dir(app_dir):
        return None
    ns = app_dir / USER_DIR
    if not os.path.lexists(ns):
        return None
    if platform_compat.is_link_or_junction(ns):
        platform_compat.unlink_link_or_junction(ns)
        return None
    if not _is_real_dir(ns):
        return None
    owned = [
        name
        for name in _list_or_raise(ns)
        if SLUG_RE.fullmatch(name) and _owned_folder(ns / name, app_name)
    ]
    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backups_root.mkdir(parents=True, exist_ok=True)
    if not _is_real_dir(backups_root):
        raise OSError(errno.ENOTDIR, "the skill backup folder is not a plain directory")
    dest = backups_root / f"{app_name}-{stamp}"
    suffix = 1
    while os.path.lexists(dest):
        suffix += 1
        dest = backups_root / f"{app_name}-{stamp}-{suffix}"
    os.mkdir(dest, 0o700)
    try:
        for name in owned:
            _back_up_folder(ns / name, dest / name)
        for sub in _STATE_DIRS:
            if platform_compat.is_link_or_junction(ns / sub):
                platform_compat.unlink_link_or_junction(ns / sub)
            elif sub == _DISABLED_DIR:
                _back_up_parked(ns / sub, dest / sub, app_name)
            else:
                _back_up_records(ns / sub, dest / sub, app_name)
    except OSError:
        # Nothing half-moved is left out of the catalog and out of the owner's queue.
        restore_backup(skills_root, app_name, dest)
        raise
    moved = bool(_list_names(dest))
    if not moved:
        os.rmdir(dest)
    # Uninstall deregistration keeps a ``<app>`` folder that still held ``user/``;
    # drop both now when nothing else is in them.
    for folder in (ns, app_dir):
        try:
            os.rmdir(folder)
        except OSError:
            pass
    invalidate_catalogs(skills_root)
    return dest if moved else None


def _put_back(src: Path, target: Path) -> None:
    """Move *src* to *target*; where both are folders, move what *target* lacks."""
    if not os.path.lexists(target):
        shutil.move(str(src), str(target))
        return
    if not (_is_real_dir(target) and _is_real_dir(src)):
        return
    for name in _list_names(src):
        _put_back(src / name, target / name)
    try:
        os.rmdir(src)
    except OSError:
        pass


def restore_backup(skills_root: Path, app_name: str, dest: Path) -> None:
    """Put a :func:`backup_and_remove` backup back where it came from (a failed uninstall).

    Each entry goes back to ``<skills>/<app>/user/`` unless something now holds its
    name; a folder that stayed in place, for the person's own skills in it, gets its
    moved entries back. The backup folder is removed once empty. Raises ``OSError`` when
    a move fails.
    """
    ns = skills_root / app_name / USER_DIR
    os.makedirs(ns, exist_ok=True)
    _put_back(dest, ns)
    invalidate_catalogs(skills_root)


def retire_backed_up_notices(app_name: str, dest: Path) -> None:
    """Retire the review notice of every candidate a committed uninstall backed up."""
    for entry in _list_names(dest / _PENDING_DIR):
        slug = entry[:-3] if entry.endswith(".md") else ""
        if slug and SLUG_RE.fullmatch(slug):
            _emit_consumed(app_name, slug, "uninstalled")


__all__ = [
    "ALLOWED_FRONTMATTER_KEYS",
    "BACKUPS_DIR_NAME",
    "MAX_CONTENT_BYTES",
    "MAX_DISMISSED_PER_APP",
    "MAX_SKILLS_PER_APP",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "OWNER_MARK",
    "PENDING_ID_PREFIX",
    "SLUG_RE",
    "STATUS_DISMISSED",
    "STATUS_LIVE",
    "STATUS_PENDING",
    "USER_DIR",
    "AppSkillError",
    "AppSkillStore",
    "apps_with_pending",
    "backup_and_remove",
    "content_hash",
    "grant_refusal",
    "names_user_dir",
    "invalidate_catalogs",
    "is_pending_id",
    "list_all_pending",
    "owner_approve",
    "owner_dismiss",
    "owner_pending_detail",
    "parse_pending_id",
    "pending_id",
    "restore_backup",
    "retire_backed_up_notices",
    "validate_content",
    "validate_slug",
]
