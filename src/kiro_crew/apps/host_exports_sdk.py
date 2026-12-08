"""``ctx.host_exports``: redacted copies of the person's data, made by the gateway into the app's folder.

A backup app archives the person's Kiro Crew data, every chat session and kiro-cli's own
conversation store. The owner's ruling on that reach (D8, option A) is that the gateway
makes each copy itself, redacts it before it is written, and writes it into the app's own
data folder, each a declared permission shown at install (``permissions.hostData``):

* ``export.snapshot``: :meth:`HostExportsSDK.snapshot`, the data-home snapshot
  ``kirocrew snapshot`` builds, then always redacted by the snapshot format's own egress
  pass (``snapshot.redacted_bundle_copy(for_app=True)``: credentials and exfiltration
  URLs scrubbed through the tool-output redactor's shared pair and then the active
  credential policy, the signing key and salt dropped, a file that cannot be shown clean
  refuses the whole export). The operator's upload switch does not apply: an app's copy
  is redacted every time.
* ``export.sessions``: :meth:`HostExportsSDK.sessions`, the gateway's chat transcripts
  (``crew/``), and with ``cli=True`` kiro-cli's own session files (``cli/``). Each file is
  read through a descriptor-pinned, no-follow walk (a link, a hard link, a FIFO, a file
  past :data:`MAX_FILE_BYTES` when inspected or when read, and a folder that cannot be
  opened or listed are left out and counted), must be UTF-8 text, and is redacted before it
  is archived; a member name the redactor would change is left out.

Every text bound for the app (a file, a member name, a table cell, a refusal's message)
runs through ``apps.app_redaction.redacted_for_app``, the pass every app seam uses: the
active credential policy under ``always_scan``, a loaded companion's patterns included,
failing closed when the policy cannot be composed.
* ``export.conversations``: ``sessions(conversations=True)`` adds kiro-cli's conversation
  tables, table-scoped and redacted, under core's own credential-read audit
  (``apps/host_export_conversations.py``).

Each archive is built in the gateway's own masked staging root (``deploy.transfer_staging``),
which no sandbox and no app path reaches; the snapshot's own unredacted staging tree is made
there too (``snapshot_main(scratch_dir=...)``), never in the data home's visible ``staging``
leaf. Only the finished, redacted archive is
copied into ``<the app's data dir>/exports/`` through a pinned, exclusive, no-follow create
(``apps/host_export_output.py``). The app names no path. Every call re-reads the live
declaration, the owner's approved set and the owner's enable; a refusal raises
:class:`~kiro_crew.apps.host_data_grants.HostDataRefused` having written nothing, and every
call writes exactly one Security Event Log row however it leaves
(``host_data_grants.admitted``). Blocking and long: an app calls these off the
event loop. Nothing here names an app id.
"""

from __future__ import annotations

import io
import logging
import os
import stat
import tarfile
from pathlib import Path
from typing import Any

from kiro_crew.apps.host_data_grants import (
    EXPORT_CONVERSATIONS,
    EXPORT_SESSIONS,
    EXPORT_SNAPSHOT,
    HostDataRefused,
    admitted,
    grant_refusal,
)

logger = logging.getLogger(__name__)

#: The largest session file archived; a larger one is left out and counted.
MAX_FILE_BYTES = 64 * 1024 * 1024
#: Directory levels the session walk descends; deeper trees are left out.
MAX_DEPTH = 32

SNAPSHOT_FAILED = "snapshot_failed"
REDACTION_FAILED = "redaction_failed"
UNSUPPORTED_PLATFORM = "unsupported_platform"
NOTHING_TO_EXPORT = "nothing_to_export"
BUILD_FAILED = "build_failed"
WRITE_FAILED = "write_failed"


def _child_flags() -> int:
    """A child's open flags: read-only, never a link, never blocking on a FIFO.

    No ``O_DIRECTORY``: a child may be a file. Read at call time, as
    ``pinned_fs.dir_flags`` is, so a platform without ``O_NOFOLLOW`` is never offered it.
    """
    return os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class _Counts:
    def __init__(self) -> None:
        self.files = 0
        self.left_out = 0


def _redacted_name(rel: str) -> bool:
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415

    return redacted_for_app(rel) == rel


def _refusal_text(exc: BaseException) -> str:
    """*exc*'s text for the app, its credentials masked; nothing when the pass fails."""
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415

    try:
        return redacted_for_app(str(exc))
    except Exception:  # noqa: BLE001 - an unmaskable message is left out, never sent raw
        return ""


def _add_file(tar: tarfile.TarFile, fd: int, arcname: str, counts: _Counts) -> None:
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415
    from kiro_crew.bounded_read import bounded_read_fd  # noqa: PLC0415

    info = os.fstat(fd)
    if info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES or not _redacted_name(arcname):
        counts.left_out += 1
        return
    raw = bounded_read_fd(fd, MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        # It grew past the bound after it was inspected: a cut-off copy is no copy.
        counts.left_out += 1
        return
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        counts.left_out += 1
        return
    body = redacted_for_app(text).encode("utf-8")
    member = tarfile.TarInfo(arcname)
    member.size = len(body)
    member.mtime = int(info.st_mtime)
    member.mode = 0o600
    tar.addfile(member, io.BytesIO(body))
    counts.files += 1


def _add_pinned(
    tar: tarfile.TarFile, dir_fd: int, prefix: str, depth: int, counts: _Counts
) -> None:
    """Archive one level, every child opened relative to *dir_fd*, following no link."""
    if depth > MAX_DEPTH:
        counts.left_out += 1
        return
    try:
        names = sorted(os.listdir(dir_fd))
    except OSError:
        counts.left_out += 1
        return
    for name in names:
        try:
            child = os.open(name, _child_flags(), dir_fd=dir_fd)
        except OSError:
            counts.left_out += 1
            continue
        try:
            mode = os.fstat(child).st_mode
            if stat.S_ISDIR(mode):
                _add_pinned(tar, child, f"{prefix}/{name}", depth + 1, counts)
            elif stat.S_ISREG(mode):
                _add_file(tar, child, f"{prefix}/{name}", counts)
            else:
                counts.left_out += 1
        finally:
            os.close(child)


def _add_tree(tar: tarfile.TarFile, root: Path, prefix: str, counts: _Counts) -> None:
    """Archive *root* through the pinned walk; a link or junction AT *root* adds nothing.

    The path to *root* may pass through the operator's own links (a symlinked home is
    ordinary), as the built-in's sessions backup allowed; *root* itself and everything
    under it are opened no-follow. A tree or folder that exists but cannot be opened or
    listed is left out and counted, so the answer's ``leftOut`` says something is missing.
    """
    from kiro_crew import pinned_fs  # noqa: PLC0415
    from kiro_crew.platform_compat import is_link_or_junction  # noqa: PLC0415

    if is_link_or_junction(root) or not root.is_dir():
        return
    try:
        root_fd = os.open(str(root), pinned_fs.dir_flags())
    except OSError:
        counts.left_out += 1
        return
    try:
        _add_pinned(tar, root_fd, prefix, 0, counts)
    finally:
        os.close(root_fd)


class HostExportsSDK:
    """Gateway-made, redacted exports for one app, under its ``hostData`` grant."""

    def __init__(self, app_name: str, data_dir: Path) -> None:
        self._app = app_name
        self._data_dir = Path(data_dir)

    def _deliver(self, built: Path, kind: str, suffix: str) -> dict[str, Any]:
        """Copy the finished archive *built* into the app's ``exports`` folder."""
        from kiro_crew.apps.host_export_output import (  # noqa: PLC0415
            export_name,
            open_built_file,
            write_export,
        )

        try:
            fd = open_built_file(built)
            try:
                return write_export(self._data_dir, export_name(kind, suffix), fd)
            finally:
                os.close(fd)
        except (OSError, ValueError):
            logger.warning("app %s: an export could not be written", self._app, exc_info=True)
            raise HostDataRefused(WRITE_FAILED) from None

    def snapshot(self) -> dict[str, Any]:
        """A redacted data-home snapshot in ``exports/``; ``{name, path, size, sha256, redactions}``."""
        with admitted(self._app, EXPORT_SNAPSHOT, "host_export_snapshot") as call:
            from kiro_crew import snapshot as snapshot_mod  # noqa: PLC0415
            from kiro_crew.deploy.transfer_staging import pinned_staging  # noqa: PLC0415

            with pinned_staging("export-") as (stage, _stage_fd):
                # The snapshot's own unredacted staging tree is made here too, under the
                # masked root, not in the data home's visible ``staging`` leaf.
                scratch = stage / "build"
                scratch.mkdir(mode=0o700)
                try:
                    # No ``--allow-unpinned-staging``: where the snapshot cannot stage
                    # through descriptors (Windows) it refuses, and so does this export.
                    code = snapshot_mod.snapshot_main(
                        [str(stage), "--keep", "1"], scratch_dir=scratch
                    )
                except Exception:  # noqa: BLE001 - a snapshot that raises exports nothing
                    logger.warning("app %s: the snapshot build raised", self._app, exc_info=True)
                    code = 1
                if code != 0:
                    raise HostDataRefused(SNAPSHOT_FAILED)
                built = sorted(stage.glob("kirocrew-snapshot-*.tar.gz"))
                if not built:
                    raise HostDataRefused(SNAPSHOT_FAILED)
                work = stage / "redact"
                work.mkdir(mode=0o700)
                try:
                    redacted, report = snapshot_mod.redacted_bundle_copy(
                        built[-1], work, for_app=True
                    )
                except snapshot_mod.RedactionFailed as exc:
                    raise HostDataRefused(REDACTION_FAILED, _refusal_text(exc)) from None
                except Exception:  # noqa: BLE001 - a copy that cannot be proven clean never leaves
                    logger.warning(
                        "app %s: the snapshot redaction raised", self._app, exc_info=True
                    )
                    raise HostDataRefused(REDACTION_FAILED) from None
                result = self._deliver(redacted, "snapshot", "tar.gz")
            result["redactions"] = report.total
            call.resources = f"bytes={result['size']}"
            return result

    def sessions(self, *, cli: bool = False, conversations: bool = False) -> dict[str, Any]:
        """A redacted sessions archive in ``exports/``.

        ``crew/`` always; ``cli/`` with *cli*; ``conversations/`` with *conversations*,
        which needs ``export.conversations`` too. Answers ``{name, path, size, sha256,
        files, leftOut, conversationRows, conversationsSkipped}``; ``conversationsSkipped``
        names why the conversation tables were not carried, empty when they were or were
        not asked for.
        """
        with admitted(self._app, EXPORT_SESSIONS, "host_export_sessions") as call:
            if conversations and (reason := grant_refusal(self._app, EXPORT_CONVERSATIONS)):
                call.resources = f"entry={EXPORT_CONVERSATIONS}"
                raise HostDataRefused(reason)
            from kiro_crew import pinned_fs  # noqa: PLC0415

            # Core's own probe for a walk that never re-opens a name, the one the
            # snapshot's staging asks too.
            if not pinned_fs.supports_pinned_tree_walk():
                raise HostDataRefused(UNSUPPORTED_PLATFORM)
            from kiro_crew.apps.host_export_conversations import (  # noqa: PLC0415
                ConversationExport,
                export_into,
            )
            from kiro_crew.config.paths import data_home, kiro_sessions_dir  # noqa: PLC0415
            from kiro_crew.deploy.transfer_staging import pinned_staging  # noqa: PLC0415
            from kiro_crew.history import SESSIONS_DIR_NAME  # noqa: PLC0415

            counts = _Counts()
            carried = ConversationExport(0, 0)
            with pinned_staging("export-") as (stage, _stage_fd):
                built = stage / "sessions.tar.gz"
                try:
                    with tarfile.open(built, "w:gz") as tar:
                        _add_tree(tar, data_home() / SESSIONS_DIR_NAME, "crew", counts)
                        if cli:
                            _add_tree(tar, kiro_sessions_dir(), "cli", counts)
                        if conversations:
                            scratch = stage / "conversations"
                            scratch.mkdir(mode=0o700)
                            carried = export_into(tar, scratch)
                except Exception:  # noqa: BLE001 - a half-built archive is never handed over
                    logger.warning("app %s: the sessions archive failed", self._app, exc_info=True)
                    raise HostDataRefused(BUILD_FAILED) from None
                if counts.files == 0 and carried.members == 0:
                    raise HostDataRefused(NOTHING_TO_EXPORT)
                result = self._deliver(built, "sessions", "tar.gz")
            result.update(
                files=counts.files,
                leftOut=counts.left_out,
                conversationRows=carried.rows,
                conversationsSkipped=carried.skipped,
            )
            call.resources = f"files={counts.files} left_out={counts.left_out} rows={carried.rows}"
            return result


__all__ = [
    "HostExportsSDK",
    "MAX_DEPTH",
    "MAX_FILE_BYTES",
    "BUILD_FAILED",
    "NOTHING_TO_EXPORT",
    "REDACTION_FAILED",
    "SNAPSHOT_FAILED",
    "UNSUPPORTED_PLATFORM",
    "WRITE_FAILED",
]
