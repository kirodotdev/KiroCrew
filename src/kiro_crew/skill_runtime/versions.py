"""The version history of a live auto-skill.

The ``version`` frontmatter field, the ``.versions/v<N>-SKILL.md`` snapshots an
update approval writes, their pruning, the frontmatter rewrite that makes an
update candidate the new live body, and the listing, plan and write behind
restoring a saved version. The approval, and the redacted diff and write of a
restore, live in ``kiro_crew.skills_review``.
"""

from __future__ import annotations

import hashlib
import heapq
import logging
import os
import re
import stat
from collections.abc import Mapping
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from kiro_crew.skills import SkillsLoader

logger = logging.getLogger("kiro_crew.skills")

#: The one file name a saved version has, ``v<N>-SKILL.md``: N in ASCII digits with
#: no leading zero, the name the snapshot writers give ``f"v{n}-SKILL.md"``, so a
#: listed name and the version number it is read back by stay the same file. Read
#: only through ``_saved_version_number``.
_SAVED_VERSION_NAME = re.compile(r"v([1-9][0-9]*)-SKILL\.md")


def _saved_version_number(name: str) -> int | None:
    """The version a ``.versions/`` entry name saves, or ``None`` for any other name.

    The one parser of snapshot names: the listing, the snapshot numbering and the
    prune all read names with it, so a name one of them skips (``v021-SKILL.md``, or
    a number past ``MAX_SKILL_VERSION_NUMBER``) is skipped by all, takes no slot of
    the cap and is never offered for a version route that would refuse it.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    match = _SAVED_VERSION_NAME.fullmatch(name)
    if match is None or len(match.group(1)) > len(str(sk.MAX_SKILL_VERSION_NUMBER)):
        return None
    number = int(match.group(1))
    return number if number <= sk.MAX_SKILL_VERSION_NUMBER else None


#: The largest live or saved ``SKILL.md`` a restore reads or writes: the 1 MiB the
#: dashboard's skill file route serves, so a version diff never runs on more.
_SKILL_TEXT_MAX_BYTES = 1_048_576


def _auto_slug_from_name(name: str) -> str:
    """Return the bare slug for an auto-skill *name*, accepting either
    ``auto/<slug>`` or a bare ``<slug>``. Non-auto namespaces (any name with
    a slash after stripping the ``auto/`` prefix) fall through and are caught
    by the ``_is_pending_slug_safe`` guard at the call sites."""
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if name.startswith(f"{sk.AUTO_SKILL_NAMESPACE}/"):
        return name.split("/", 1)[1]
    return name


def get_auto_skill_version(loader: SkillsLoader, name: str) -> int:
    """Return the ``version`` frontmatter of a live auto-skill (default 1).

    Accepts ``auto/<slug>`` or a bare ``<slug>``. Returns 1 when the skill
    is missing, has no ``version`` line, or the value is unparseable — so a
    pre-versioning skill reads as version 1. Raises ``PermissionError`` when the
    live file's metadata read is refused (see ``_cached_frontmatter``'s
    ``for_write``): the answer feeds a rewrite, and a version guessed from a
    refused read would stage one against the wrong base.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.path_component import is_single_path_component

    slug = loader._auto_slug_from_name(name)
    if not (loader._is_pending_slug_safe(slug) and is_single_path_component(slug)):
        return 1
    skill_file = loader._dir / sk.AUTO_SKILL_NAMESPACE / slug / "SKILL.md"
    if not skill_file.exists():
        return 1
    return _frontmatter_version(loader._cached_frontmatter(skill_file, within=None, for_write=True))


def _frontmatter_version(meta: Mapping[str, str]) -> int:
    """The ``version`` of parsed frontmatter *meta*: 1 when it is missing, not a number,
    or below 1."""
    try:
        v = int(meta.get("version", ""))
    except (TypeError, ValueError):
        return 1
    return v if v >= 1 else 1


def read_auto_skill_body(loader: SkillsLoader, name: str) -> str | None:
    """Return the full live ``SKILL.md`` text for an auto-skill, or ``None``.

    Accepts ``auto/<slug>`` or a bare ``<slug>``; refuses any non-auto
    namespace (a multi-segment name). Returns ``None`` when the skill is
    missing or unreadable. Used by the API to render an old-vs-new diff for
    update candidates.

    Refuses a symlink at the skill directory or at ``SKILL.md``; a link higher
    up is followed only when the file it resolves to stays inside the skills
    tree and off a sensitive path. This body is fed to the
    update-merge turn UNREDACTED (redaction runs on the merge OUTPUT), so a
    swapped ``SKILL.md`` symlink pointing at credential storage would put
    those bytes into an LLM prompt. Resolve, then verify the real path is
    still inside the skills tree and is not a sensitive location.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    slug = loader._auto_slug_from_name(name)
    if not loader._is_pending_slug_safe(slug):
        return None
    base = loader._dir / sk.AUTO_SKILL_NAMESPACE / slug
    skill_file = base / "SKILL.md"
    if not skill_file.exists():
        return None
    # No symlink on the skill dir or the file itself.
    if os.path.islink(str(base)) or os.path.islink(str(skill_file)):
        logger.warning("Refusing to read %s: symlink on the live skill path", name)
        return None
    real = os.path.realpath(str(skill_file))
    # The resolved path must still live under the skills root, and must never
    # be a credential/sensitive location.
    try:
        Path(real).relative_to(os.path.realpath(str(loader._dir)))
    except ValueError:
        logger.warning("Refusing to read %s: resolves outside the skills tree", name)
        return None
    if sk.is_sensitive_path(real):
        logger.warning("Refusing to read %s: resolves to a sensitive path", name)
        return None
    try:
        # Read the RESOLVED path through the hardened primitive, not the
        # original one: the checks above vet ``real``, so reading
        # ``skill_file`` again would validate one path and read another.
        # safe_read_file re-checks is_sensitive_path and opens with
        # O_NOFOLLOW, closing a swap of the final component after our check.
        # Normalised like every other SKILL.md read: a leading BOM would hide
        # the fence from the update path's frontmatter readers. Read off the
        # owner module at call time, so a patch of it there is honoured.
        return sk._body_reads._normalize_skill_text(sk.safe_read_file(real))
    except OSError:
        return None


# The frontmatter an approved update takes from the live skill, never the candidate.
_LIVE_KEYS = frozenset(
    {
        "name",
        "created_at",
        "version",
        "pinned",
        "inject_on_trigger",
        "disable-model-invocation",
    }
)


def _rewrite_frontmatter(
    candidate_content: str,
    *,
    target_name: str,
    created_at: str,
    version: int,
    pinned: bool = False,
    pointer_only: bool = False,
    user_only: bool = False,
    preserve_body_indentation: bool = False,
) -> str:
    """Rebuild a skill body's identity frontmatter and normalize its Markdown body.

    Keeps the candidate's description/triggers/source/body (the merged new
    content) but forces ``name`` to the live target, preserves the live
    ``created_at``, and stamps ``version``. Any ``name`` / ``created_at`` /
    ``version`` / ``pinned`` / ``inject_on_trigger`` /
    ``disable-model-invocation`` lines from the candidate are dropped and re-emitted so the live skill's identity + history are
    authoritative, not the candidate's. ``pinned`` is carried from the LIVE
    skill: a candidate never sets it, and losing it would drop the target's
    lifecycle exemption and expose a user-pinned skill to archival.
    ``pointer_only`` is carried the same way and for the same reason: a
    candidate never sets ``inject_on_trigger``, so dropping it would silently
    re-enable full-body injection on a skill the user had opted out — a
    setting reverting itself behind an unrelated approval. ``user_only`` too:
    without it the approval would offer the model a skill only the user may start.
    ``preserve_body_indentation`` drops leading blank lines while keeping the
    first content line's indentation; restore uses it for saved Markdown code
    blocks. The default keeps update approval's surrounding-whitespace trim.
    """
    # A leading BOM or CRLF fence is still frontmatter: missing it would carry
    # the candidate's whole block into the body under the rebuilt one.
    # The closer is any column-0 line starting with ---, as the loader reads it.
    m = re.match(r"^\ufeff?---\r?\n(.*?)\r?\n---[^\n]*(?:\n|$)(.*)$", candidate_content, re.DOTALL)
    if m:
        fm_lines = [ln.removesuffix("\r") for ln in m.group(1).split("\n")]
        body = m.group(2)
    else:
        fm_lines = []
        body = candidate_content
    kept: list[str] = []
    for ln in fm_lines:
        # Only a column-0 line is a key. An indented line, or a blank one,
        # belongs to a block-scalar value and is kept as the author wrote it.
        if ln[:1] not in ("", " ", "\t"):
            key = ln.split(":", 1)[0].strip() if ":" in ln else ""
            if key in _LIVE_KEYS:
                continue
        kept.append(ln)
    # Leading blank lines belong to no value. Trailing ones are kept: a final
    # ``|+`` block scalar keeps them as part of its text.
    while kept and not kept[0].strip():
        kept.pop(0)
    new_fm = [f"name: {target_name}"]
    new_fm.extend(kept)
    if created_at:
        new_fm.append(f"created_at: {created_at}")
    new_fm.append(f"version: {version}")
    if pinned:
        new_fm.append("pinned: true")
    if pointer_only:
        new_fm.append("inject_on_trigger: false")
    if user_only:
        new_fm.append("disable-model-invocation: true")
    if preserve_body_indentation:
        body = re.sub(r"^(?:[^\S\r\n]*\r?\n)+", "", body).rstrip()
    else:
        body = body.strip()
    return "---\n" + "\n".join(new_fm) + "\n---\n\n" + body + "\n"


def _rewrite_update_frontmatter(
    candidate_content: str,
    *,
    target_name: str,
    created_at: str,
    version: int,
    pinned: bool = False,
    pointer_only: bool = False,
    user_only: bool = False,
) -> str:
    """Rebuild an update candidate's body as the new live SKILL.md."""
    return _rewrite_frontmatter(
        candidate_content,
        target_name=target_name,
        created_at=created_at,
        version=version,
        pinned=pinned,
        pointer_only=pointer_only,
        user_only=user_only,
    )


def _versions_root(loader: SkillsLoader, target_slug: str) -> Path:
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    return loader._dir / sk.AUTO_SKILL_NAMESPACE / target_slug / sk.VERSIONS_DIRNAME


def _prune_versions(loader: SkillsLoader, versions_dir: Path, dir_fd: int | None = None) -> None:
    """Keep only the newest ``MAX_SKILL_VERSIONS`` ``v<N>-SKILL.md``
    snapshots in *versions_dir*, deleting the lowest-numbered excess.

    With *dir_fd*, a descriptor pinned on that folder, the listing, the file check and
    the unlinks go through it, as ``dashboard_templates.instance._prune_versions``
    prunes its pinned folder: a ``.versions`` swapped for a link meanwhile is never
    reached by name. Without one, all three go by name.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if dir_fd is None and not versions_dir.is_dir():
        return
    names = os.listdir(dir_fd) if dir_fd is not None else [p.name for p in versions_dir.iterdir()]
    snaps: list[tuple[int, str]] = []
    for name in names:
        # The listing's own parser: a name it would not show must not fill a slot.
        number = _saved_version_number(name)
        if number is None:
            continue
        if dir_fd is None:
            regular = (versions_dir / name).is_file()
        else:
            try:
                regular = stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
            except OSError:
                regular = False
        if regular:
            snaps.append((number, name))
    snaps.sort(key=lambda t: t[0])
    excess = len(snaps) - sk.MAX_SKILL_VERSIONS
    for _n, name in snaps[:excess] if excess > 0 else []:
        try:
            if dir_fd is not None:
                os.unlink(name, dir_fd=dir_fd)
            else:
                (versions_dir / name).unlink()
        except OSError:
            pass


def _resolve_snapshot_version(loader: SkillsLoader, versions_dir: Path, fm_version: int) -> int:
    """Return the version number to snapshot the CURRENT live body under.

    The one pick for the update approval, its preview and the restore. Normally
    the live frontmatter's ``version`` is authoritative. But if a snapshot exists
    at that number or above it, the numbering has drifted (e.g. an older refine
    stripped the ``version`` line, so the live skill reads as v1 again): a
    snapshot at the live number would DESTROY an earlier one, or sit below the
    newest ``MAX_SKILL_VERSIONS``, where an approved update's prune removes it.
    In that case start above the highest snapshot on disk instead, so history is
    only ever appended to. From that start the pick steps past every number whose
    name a lookup finds: a disk that folds case (NTFS, APFS) finds a hand-made
    ``V5-SKILL.md`` for ``v5-SKILL.md``, a name the parse skips, and writing that
    name would replace it.
    """
    highest = 0
    for p in versions_dir.iterdir():
        # Any entry type: a folder or link at a number blocks that name for the copy.
        number = _saved_version_number(p.name)
        if number is not None:
            highest = max(highest, number)
    pick = fm_version if highest < fm_version else highest + 1
    while (versions_dir / f"v{pick}-SKILL.md").exists():
        pick += 1
    if pick != fm_version:
        logger.warning(
            "Version numbering drifted for %s: live v%d, highest snapshot v%d; continuing at v%d",
            versions_dir.parent.name,
            fm_version,
            highest,
            pick,
        )
    return pick


class _RestorePlan(NamedTuple):
    """What restoring one saved version writes, read once so its diff and its write agree."""

    #: The live skill's key, ``auto/<slug>``.
    key: str
    #: The real path of the skill's folder, resolved once: the live read, the saved
    #: copy and the replace all happen inside it.
    root: str
    #: The live ``SKILL.md`` bytes as read: what the restore saves first, and the base
    #: its replace verifies, so an edit that lands after this read is refused.
    live_bytes: bytes
    #: Those bytes as text, as every skill reader sees it.
    current: str
    #: That text's ``version`` frontmatter (1 when it has none).
    current_version: int
    #: The number the live text is saved under before the restore replaces it.
    saved_as: int
    #: The new live ``SKILL.md``: the saved text under the live skill's identity, as
    #: read. ``kiro_crew.skills_review`` redacts it before it is shown or written.
    restored: str
    #: The same rewrite at the live ``version``: it equals the live text when this
    #: saved text is the one live now, such as right after it was restored.
    as_live: str


def _live_auto_skill(loader: SkillsLoader, name: str) -> tuple[str, Path] | None:
    """``(auto/<slug>, its folder)`` when *name* is a live auto-skill whose saved
    versions may be read or restored, else ``None``.

    *name* must carry the ``auto/`` prefix: on every other skill route a bare slug
    names a different skill. The slug must also be one path component
    (``is_single_path_component``): on Windows a drive-relative ``D:x`` joined to the
    skills folder names a folder on another drive. A folder with a link anywhere in it
    is refused, the guard the update approval runs before it writes the same two files.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module
    from kiro_crew.path_component import is_single_path_component

    prefix = f"{sk.AUTO_SKILL_NAMESPACE}/"
    slug = name[len(prefix) :] if name.startswith(prefix) else ""
    if not (loader._is_pending_slug_safe(slug) and is_single_path_component(slug)):
        return None
    live_dir = loader._dir / sk.AUTO_SKILL_NAMESPACE / slug
    if loader._candidate_has_symlink(live_dir) or not (live_dir / "SKILL.md").is_file():
        return None
    return prefix + slug, live_dir


def _read_saved_version(root: str, version: int) -> str | None:
    """The text of ``.versions/v<version>-SKILL.md`` in the skill folder *root*, or ``None``.

    The name is built from the number, so no other file in the folder can be asked
    for. The read goes through ``safe_read_file_bytes_nolink`` with the folder
    itself as its root: the file must be a regular file with one link, and the
    descriptor actually opened must sit in that folder, so a link on the file or on
    any folder below the skills root is refused on the open, not on a name checked
    before it. A file over ``_SKILL_TEXT_MAX_BYTES`` raises ``FileTooLargeError``.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return None
    versions_root = os.path.join(root, sk.VERSIONS_DIRNAME)
    name = f"v{version}-SKILL.md"
    # A case-folding disk (NTFS, APFS) also opens V5-SKILL.md for this name, a name the
    # listing, the numbering and the prune skip: only the exact entry name is a saved version.
    try:
        if name not in os.listdir(versions_root):
            return None
    except OSError:
        return None
    raw = sk.safe_read_file_bytes_nolink(
        os.path.join(versions_root, name),
        within_root=versions_root,
        max_bytes=_SKILL_TEXT_MAX_BYTES,
        within_root_is_canonical=True,
    )
    if raw is None:
        return None
    try:
        return sk._body_reads._decode_skill_text(raw)
    except UnicodeDecodeError:
        return None


def _restore_plan(loader: SkillsLoader, name: str, version: int) -> _RestorePlan | None:
    """What restoring saved version *version* of the live auto-skill *name* writes.

    ``None`` when *name* is not a live auto-skill whose versions may be read
    (``_live_auto_skill``), when it has no such version, or when the live file is
    not readable UTF-8. The live bytes are read once, through the same no-link
    reader as the saved copy. The saved text goes through ``_rewrite_frontmatter``,
    the writer behind an update approval's ``_rewrite_update_frontmatter``: its
    description, triggers and body come back, ``name``, ``created_at``, ``pinned``,
    ``inject_on_trigger`` and ``disable-model-invocation`` stay the live skill's own,
    and ``version`` moves past the number the live text is saved under
    (``_resolve_snapshot_version``), so the history only grows. A saved or live file
    over ``_SKILL_TEXT_MAX_BYTES`` raises ``FileTooLargeError``.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    found = _live_auto_skill(loader, name)
    if found is None:
        return None
    key, live_dir = found
    root = os.path.join(os.path.realpath(str(loader._dir)), sk.AUTO_SKILL_NAMESPACE, live_dir.name)
    saved_text = _read_saved_version(root, version)
    if saved_text is None:
        return None
    try:
        live_bytes = sk.safe_read_file_bytes_nolink(
            os.path.join(root, "SKILL.md"),
            within_root=root,
            max_bytes=_SKILL_TEXT_MAX_BYTES,
            within_root_is_canonical=True,
        )
        if live_bytes is None:
            return None
        current = sk._body_reads._decode_skill_text(live_bytes)
    except (OSError, ValueError):  # UnicodeDecodeError is a ValueError
        return None
    # From the bytes this plan saves and its replace verifies, never from the metadata
    # cache: that cache keys on the modified time, so a write in the same tick would
    # carry the old text's version and flags into the restored file.
    live_fm = loader._parse_frontmatter_text(current)
    current_version = _frontmatter_version(live_fm)
    versions_dir = loader._versions_root(live_dir.name)
    saved_as = (
        loader._resolve_snapshot_version(versions_dir, current_version)
        if versions_dir.is_dir()
        else current_version
    )

    def _rewrite(text: str, number: int) -> str:
        return _rewrite_frontmatter(
            text,
            target_name=key,
            created_at=live_fm.get("created_at", ""),
            version=number,
            pinned=sk.frontmatter_pinned(live_fm),
            pointer_only=str(live_fm.get("inject_on_trigger", "")).strip().lower() == "false",
            user_only=sk.invocation_disabled(live_fm),
            preserve_body_indentation=True,
        )

    return _RestorePlan(
        key,
        root,
        live_bytes,
        current,
        current_version,
        saved_as,
        _rewrite(saved_text, saved_as + 1),
        _rewrite(saved_text, current_version),
    )


def list_auto_skill_versions(loader: SkillsLoader, name: str) -> dict | None:
    """The saved versions of the live auto-skill *name*, newest first.

    Returns ``{"current_version", "versions": [{"version", "saved_at"}]}``, or
    ``None`` when *name* is not a live auto-skill whose versions may be read
    (``_live_auto_skill``) or its live file is not readable UTF-8. A saved
    version is a regular file directly in ``.versions/`` named ``v<N>-SKILL.md``;
    any other entry there is left out. ``saved_at`` is that file's modified time in
    UTC: when its text was saved, which is when it stopped being the live text.

    At most ``MAX_SKILL_VERSIONS`` rows come back, the highest numbers. An approved
    update or successful restore prunes the folder to that cap. The scan keeps no more
    than the cap while it reads, so extra files cost time, never memory.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    found = _live_auto_skill(loader, name)
    if found is None:
        return None
    key, live_dir = found
    try:
        current_version = loader.get_auto_skill_version(key)
    except (OSError, ValueError):  # a refused read, or a live file that is not UTF-8
        return None
    newest: list[tuple[int, os.DirEntry[str]]] = []  # a min-heap of the highest numbers
    try:
        with os.scandir(live_dir / sk.VERSIONS_DIRNAME) as entries:
            for entry in entries:
                number = _saved_version_number(entry.name)
                if number is None or not entry.is_file(follow_symlinks=False):
                    continue
                # Numbers are unique per name, so the tuples never compare the entries.
                heapq.heappush(newest, (number, entry))
                if len(newest) > sk.MAX_SKILL_VERSIONS:
                    heapq.heappop(newest)
    except (FileNotFoundError, NotADirectoryError):
        pass  # no version saved yet
    versions: list[dict] = []
    for number, entry in sorted(newest, key=lambda pair: pair[0], reverse=True):
        try:
            mtime = entry.stat(follow_symlinks=False).st_mtime
            saved_at = datetime.fromtimestamp(mtime, tz=timezone.utc)
        except FileNotFoundError:
            continue  # pruned after the folder was listed
        except (OverflowError, OSError, ValueError):
            continue  # a time no date can show
        versions.append({"version": number, "saved_at": saved_at.isoformat(timespec="seconds")})
    return {"current_version": current_version, "versions": versions}


def _pin_versions_folder(versions_root: str) -> int | None:
    """Make the canonical folder *versions_root* if it is missing, then pin it.

    Where the pinned walk works (``_DIR_FD_SUPPORTED``) the answer is a descriptor
    opened component by component with no link followed (``pin_parent``): every later
    step of a restore in that folder goes through it, so a ``.versions`` swapped for a
    link meanwhile is never followed. Elsewhere (Windows) it is ``None``, and those
    steps go by name, the floor the skill create and the update approval keep there.
    The caller closes the descriptor.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    # The folder alone, never its parents: a skill archived since the plan was read
    # is gone from auto/<slug>, and making that path again would leave an empty
    # skill folder in the way of the archive's own restore.
    with suppress(FileExistsError):
        os.mkdir(versions_root)
    if not sk._DIR_FD_SUPPORTED:
        return None
    return sk.pinned_fs.pin_parent(versions_root, what="skill versions folder")


def _save_live_copy(
    versions_root: str, dir_fd: int | None, name: str, data: bytes
) -> tuple[int, int]:
    """Write *data* as *name* in the folder *versions_root*; its identity.

    The create is exclusive: a name that exists, whoever made it and whenever,
    raises ``FileExistsError`` and nothing is replaced. With *dir_fd*, the folder
    pinned by ``_pin_versions_folder``, the file is created through that descriptor
    by ``write_new_file_pinned``, which removes a partial file itself. Without one
    the exclusive create is by name. Both branches sync the copy before returning.
    The mode is 0o600 under the umask, as the update approval gives snapshots.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if dir_fd is None:
        path = os.path.join(versions_root, name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        identity: tuple[int, int] | None = None
        try:
            info = os.fstat(fd)
            identity = (info.st_dev, info.st_ino)
            handle = os.fdopen(fd, "wb")
            fd = -1
            with handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            if fd >= 0:
                with suppress(OSError):
                    os.close(fd)
            # After the with: Windows refuses to unlink an open file.
            if identity is not None:
                with suppress(OSError):
                    sk.pinned_fs.unlink_verified_by_name(Path(versions_root), name, identity)
            raise
        return info.st_dev, info.st_ino
    return sk.pinned_fs.write_new_file_pinned(dir_fd, name, data, mode=0o600, fsync=True)


def _install_restored_version(loader: SkillsLoader, plan: _RestorePlan, text: str) -> dict:
    """Save the live text as ``v<saved_as>``, then make *text* the live ``SKILL.md``.

    *text* is ``plan.restored`` as ``kiro_crew.skills_review`` redacted it. The live
    bytes the plan read are saved first, byte for byte (``_save_live_copy``), so a
    restore can itself be restored away. ``SKILL.md`` is then replaced through
    ``verified_replace_file_nolink`` against the sha256 of those bytes, on the
    descriptor it opens: a write from outside this process that landed after the
    plan was read, such as an agent's own file edit, is kept and the restore answers
    ``content_changed``. A refused replace removes the copy this call saved, by its
    identity. The copy and its removal both go through the one ``.versions``
    descriptor ``_pin_versions_folder`` opened, where there is one. A successful
    replace trims ``.versions`` to the newest ``MAX_SKILL_VERSIONS`` copies with the
    approval's ``_prune_versions``, through that descriptor before it closes, so a
    ``.versions`` swapped for a link meanwhile is never listed or reached by name;
    without one (Windows) the prune goes by name behind the junction screen, as the
    approval's does there.
    Then the catalog cache is dropped, so every session reads the restored text on
    its next skill read, as after an update approval. The caller holds the skill
    write lock.

    Returns ``{"saved_as", "version"}``, or ``{"refused": "content_changed" |
    "too_large" | "version_overflow" | "write_failed"}``. ``too_large`` is a text over
    ``_SKILL_TEXT_MAX_BYTES`` and ``version_overflow`` a number past
    ``MAX_SKILL_VERSION_NUMBER``, both refused before anything is written: the
    frontmatter rewrite can add bytes to a saved text at the cap, a live file over it
    would stop every later version read, and a copy past the number would be a name
    no listing shows.
    """
    from kiro_crew import skills as sk  # circular import: the facade imports this module

    if len(text.encode("utf-8")) > _SKILL_TEXT_MAX_BYTES:
        return {"refused": "too_large"}
    if plan.saved_as + 1 > sk.MAX_SKILL_VERSION_NUMBER:
        return {"refused": "version_overflow"}
    versions_root = os.path.join(plan.root, sk.VERSIONS_DIRNAME)
    copy_name = f"v{plan.saved_as}-SKILL.md"
    # Without the pinned walk (Windows) every step below goes by name, so a skill folder
    # or .versions swapped for a link or junction after the plan would carry the copy into
    # another folder: refuse it before anything is made or written, with the guard the
    # plan and the update approval run.
    if not sk._DIR_FD_SUPPORTED and loader._candidate_has_symlink(Path(plan.root)):
        return {"refused": "write_failed"}
    try:
        dir_fd = _pin_versions_folder(versions_root)
    except (OSError, sk.pinned_fs.PinnedPathRefusal):
        return {"refused": "write_failed"}
    try:
        try:
            copy = _save_live_copy(versions_root, dir_fd, copy_name, plan.live_bytes)
        except FileExistsError:
            return {"refused": "content_changed"}
        except (OSError, sk.pinned_fs.PinnedPathRefusal):
            return {"refused": "write_failed"}
        outcome = sk.hooks_module.verified_replace_file_nolink(
            os.path.join(plan.root, "SKILL.md"),
            text,
            hashlib.sha256(plan.live_bytes).hexdigest(),
            max_bytes=_SKILL_TEXT_MAX_BYTES,
            within_root=plan.root,
        )
        if outcome != "ok":
            try:
                removed = (
                    sk.pinned_fs.unlink_verified(dir_fd, copy_name, copy)
                    if dir_fd is not None
                    else sk.pinned_fs.unlink_verified_by_name(Path(versions_root), copy_name, copy)
                )
            except OSError:
                removed = False
            if not removed:
                logger.warning(
                    "Could not remove %s after a refused restore of %s", copy_name, plan.key
                )
            return {
                "refused": (
                    "content_changed" if outcome in ("conflict", "too_large") else "write_failed"
                )
            }
        # The cap the update approval keeps, with its own prune: through the pinned
        # descriptor before it closes, so the folder is never reached by name again;
        # without one (Windows) by name, behind the junction screen above, as the
        # approval prunes there.
        try:
            loader._prune_versions(Path(versions_root), dir_fd)
        except OSError:
            logger.warning("Could not prune saved versions after restoring %s", plan.key)
    finally:
        if dir_fd is not None:
            os.close(dir_fd)
    loader._invalidate_iter_cache()
    logger.info(
        "Restored a saved version of %s as v%d; the text it replaced is saved as v%d",
        plan.key,
        plan.saved_as + 1,
        plan.saved_as,
    )
    return {"saved_as": plan.saved_as, "version": plan.saved_as + 1}
