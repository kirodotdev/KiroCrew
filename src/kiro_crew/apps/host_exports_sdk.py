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
  opened or listed are left out and counted), must be text the redactor reads (strict UTF-8
  holding no NUL, whatever its first bytes, so UTF-16 or UTF-32 text is left out and
  counted, :func:`_redacted_text`), and is redacted before it is archived; a member name the
  redactor would change is left out. The pictures a session
  keeps beside its transcript (``sessions/<stem>.attachments/``,
  ``chat_attachments.attachments_dir``) are not walked as text: every entry of such a
  folder is left out and counted, unless ``export.sessions.attachments`` carries it.
* ``export.conversations``: ``sessions(conversations=True)`` adds kiro-cli's conversation
  tables, table-scoped and redacted, under core's own credential-read audit
  (``apps/host_export_conversations.py``).
* ``export.sessions.attachments``: ``sessions(attachments=True)`` adds those pictures. A
  file among them that is text by that same rule, a NUL inside a raster image's bytes aside
  (an SVG, or text under a picture's name), is redacted like a transcript; one that is not
  goes byte for byte only when its
  leading bytes are a raster image's (``messaging.raster.sniff_raster_mime``: PNG, JPEG,
  GIF, WebP, BMP), since no text redactor can read an image, and anything else (UTF-16
  text, bytes of no image format) is not an image and is left out and counted. A raster
  image whose bytes also decode as UTF-8 goes as it is only when the redactor would change
  nothing in it, and is otherwise left out, so no picture is cut short. Only for a
  session whose transcript this same call archived and whose header the person's own export would
  let travel (``portability._transcript_header_verdict``: the pictures of an
  incognito or temporary chat, or of one whose header cannot be read, are left out), and
  only the folder's own regular files of a picture type (``chat_attachments.IMAGE_EXTENSIONS``),
  each opened through the folder's descriptor with no link followed; a hard link, a file past
  the chat's own per-picture ceiling (``chat_attachments.MAX_ATTACHMENT_BYTES``) when
  inspected or when read, anything that would take the
  archive's pictures past :data:`MAX_ATTACHMENTS_BYTES`, a name the redactor would change,
  and anything else in the folder are left out and counted.

Every text bound for the app (a file, a member name, a table cell, a refusal's message)
runs through ``apps.app_redaction.redacted_for_app``, the pass every app seam uses: the
active credential policy under ``always_scan``, a loaded companion's patterns included,
failing closed when the policy cannot be composed. The image bytes
``export.sessions.attachments`` carries are the one exception, which that entry's own line
at the trust prompt names.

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
import subprocess
import sys
import tarfile
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.apps.host_data_grants import (
    EXPORT_CONVERSATIONS,
    EXPORT_SESSIONS,
    EXPORT_SESSIONS_ATTACHMENTS,
    EXPORT_SNAPSHOT,
    HostDataRefused,
    admitted,
    grant_refusal,
)

logger = logging.getLogger(__name__)

#: The largest session file archived; a larger one is left out and counted.
MAX_FILE_BYTES = 64 * 1024 * 1024
#: The most paths of left out files :meth:`HostExportsSDK.snapshot` answers with.
MAX_LEFT_OUT_NAMES = 200
#: Directory levels the session walk descends; deeper trees are left out.
MAX_DEPTH = 32
#: The most picture bytes one sessions archive carries: four sessions at the chat's
#: per-session ceiling, and the content bound the snapshot format holds a whole archive to.
#: A picture that would take the archive past it is left out and counted.
MAX_ATTACHMENTS_BYTES = 4 * 1024 * 1024 * 1024
#: The transcript a session's pictures folder is paired with by stem (``history``).
_TRANSCRIPT_SUFFIX = ".jsonl"


def _run_snapshot(home: str, argv: list[str], scratch: Path) -> None:
    """:func:`_snapshot_apart`'s child: the exit code is ``snapshot_main``'s."""
    # The home the gateway itself uses: an override that is a link, moved since the gateway
    # started, would resolve to another one here.
    os.environ["KIROCREW_HOME"] = home
    from kiro_crew.sel import sel
    from kiro_crew.snapshot import snapshot_main

    try:
        sys.exit(snapshot_main(argv, scratch_dir=scratch))
    finally:
        sel().flush()


def _snapshot_apart(argv: list[str], scratch: Path) -> int:
    """``snapshot_main`` in a process of its own; its exit code.

    The snapshot opens and closes every file it copies, and on POSIX closing any
    descriptor of a file drops every record lock this process holds on it. Run here, it
    would take the locks off each database the gateway has open, and another program's
    close could then delete the ``-wal`` the gateway still writes to.
    """
    from kiro_crew.config.paths import config_dir

    program = (
        "import os, sys; from pathlib import Path;"
        "from kiro_crew.apps.host_exports_sdk import _run_snapshot;"
        "_run_snapshot(os.environ['KIROCREW_HOME'], sys.argv[2:], Path(sys.argv[1]))"
    )
    child = subprocess.Popen(
        platform_compat.isolated_python_argv("-P", "-c", program, str(scratch), *argv),
        cwd=scratch,
        env={**os.environ, "KIROCREW_HOME": str(config_dir())},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        creationflags=platform_compat._SUBPROCESS_NO_WINDOW,
    )
    output = ""
    try:
        output, _ = child.communicate()
    except BaseException:
        if child.poll() is None:
            child.kill()
        output, _ = child.communicate()
        raise
    finally:
        if output:
            logger.info("app snapshot output: %s", output.rstrip())
    if child.returncode != 0:
        logger.warning("the app snapshot's process exited with %s", child.returncode)
    return 1 if child.returncode is None else child.returncode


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
        #: The pictures carried, and their bytes, against :data:`MAX_ATTACHMENTS_BYTES`.
        self.attachments = 0
        self.attachment_bytes = 0
        #: The member names archived, so a pictures folder follows its transcript.
        self.archived: set[str] = set()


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


def _redacted_text(raw: bytes, *, raster_exempt: bool = False) -> bytes | None:
    """*raw* redacted for the app when it is text the redactor reads; ``None`` when it is not.

    Text is strict UTF-8 holding no NUL. UTF-16 or UTF-32 text with no byte order mark
    decodes as UTF-8 around its NULs, yet no redactor reads a credential spread across
    them, so it is not text, whatever its first bytes. Every reader here asks this one
    question. *raster_exempt*, which only the pictures reader sets, lets a NUL stand
    inside bytes that open as a raster image (``messaging.raster``, the repository's one
    signature table), since that reader judges an image as an image; the session walks
    never carry an image, so they never set it.
    """
    from kiro_crew.apps.app_redaction import redacted_for_app  # noqa: PLC0415
    from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime  # noqa: PLC0415

    if b"\x00" in raw and not (raster_exempt and sniff_raster_mime(raw[:SNIFF_BYTES])):
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return redacted_for_app(text).encode("utf-8")


def _add_file(tar: tarfile.TarFile, fd: int, arcname: str, counts: _Counts) -> None:
    from kiro_crew.bounded_read import bounded_read_fd  # noqa: PLC0415
    from kiro_crew.history_late_results import file_copy  # noqa: PLC0415

    info = os.fstat(fd)
    if info.st_nlink != 1 or info.st_size > MAX_FILE_BYTES or not _redacted_name(arcname):
        counts.left_out += 1
        return
    raw = bounded_read_fd(fd, MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        # It grew past the bound after it was inspected: a cut-off copy is no copy.
        counts.left_out += 1
        return
    body = _redacted_text(file_copy(raw))
    if body is None:
        counts.left_out += 1
        return
    _add_member(tar, arcname, body, info)
    counts.files += 1
    counts.archived.add(arcname)


def _add_member(tar: tarfile.TarFile, arcname: str, body: bytes, info: os.stat_result) -> None:
    member = tarfile.TarInfo(arcname)
    member.size = len(body)
    member.mtime = int(info.st_mtime)
    member.mode = 0o600
    tar.addfile(member, io.BytesIO(body))


def _listed(dir_fd: int, counts: _Counts) -> list[str] | None:
    """The names in *dir_fd*, sorted; ``None``, counted left out, when it cannot be listed."""
    try:
        return sorted(os.listdir(dir_fd))
    except OSError:
        counts.left_out += 1
        return None


def _add_child(
    tar: tarfile.TarFile,
    dir_fd: int,
    name: str,
    arcname: str,
    depth: int,
    counts: _Counts,
    folder: Callable[[int], None] | None = None,
) -> None:
    """Archive *name*, opened relative to *dir_fd* following no link.

    A directory is walked one level deeper, or handed to *folder* when given.
    """
    try:
        child = os.open(name, _child_flags(), dir_fd=dir_fd)
    except OSError:
        counts.left_out += 1
        return
    try:
        mode = os.fstat(child).st_mode
        if stat.S_ISDIR(mode):
            if folder is None:
                _add_pinned(tar, child, arcname, depth + 1, counts)
            else:
                folder(child)
        elif stat.S_ISREG(mode):
            _add_file(tar, child, arcname, counts)
        else:
            counts.left_out += 1
    finally:
        os.close(child)


def _add_pinned(
    tar: tarfile.TarFile, dir_fd: int, prefix: str, depth: int, counts: _Counts
) -> None:
    """Archive one level, every child opened relative to *dir_fd*, following no link."""
    if depth > MAX_DEPTH:
        counts.left_out += 1
        return
    names = _listed(dir_fd, counts)
    for name in names or ():
        _add_child(tar, dir_fd, name, f"{prefix}/{name}", depth, counts)


def _add_attachment(tar: tarfile.TarFile, fd: int, arcname: str, counts: _Counts) -> None:
    """Archive one picture inside both bounds, else count it left out.

    A file that decodes as UTF-8 (an SVG, or text under a picture's name) is text, and is
    redacted exactly as a transcript is. Otherwise its bytes go as they are only when they
    open as a raster image, since no text redactor can read one; anything else, UTF-16 or
    UTF-32 text among it, is not an image, and is left out. A raster image whose bytes also
    decode as UTF-8 goes as it is when the redactor would change nothing in it, and is left
    out when it would: redacting would cut the picture, and carrying it would carry the text.
    """
    from kiro_crew import chat_attachments  # noqa: PLC0415
    from kiro_crew.bounded_read import bounded_read_fd  # noqa: PLC0415
    from kiro_crew.messaging.raster import SNIFF_BYTES, sniff_raster_mime  # noqa: PLC0415

    # The chat's own per-picture ceiling: a larger file is not one the chat stored.
    largest = chat_attachments.MAX_ATTACHMENT_BYTES
    info = os.fstat(fd)
    room = MAX_ATTACHMENTS_BYTES - counts.attachment_bytes
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or info.st_size > min(largest, room)
        or not _redacted_name(arcname)
    ):
        counts.left_out += 1
        return
    raw = bounded_read_fd(fd, largest + 1)
    if len(raw) > min(largest, room):
        # It grew after it was inspected: a cut-off picture is no copy.
        counts.left_out += 1
        return
    raster = sniff_raster_mime(raw[:SNIFF_BYTES]) is not None
    text = _redacted_text(raw, raster_exempt=True)
    if text is None and not raster:
        # Not an image: neither text a redactor reads nor a raster format.
        counts.left_out += 1
        return
    if raster and text is not None and text != raw:
        # A picture whose bytes read as text holding a credential: no copy is both whole
        # and clean.
        counts.left_out += 1
        return
    body = text if text is not None and not raster else raw
    if len(body) > room:
        counts.left_out += 1
        return
    _add_member(tar, arcname, body, info)
    counts.files += 1
    counts.attachments += 1
    counts.attachment_bytes += len(body)


def _add_attachments(tar: tarfile.TarFile, folder_fd: int, prefix: str, counts: _Counts) -> None:
    """Carry a session's pictures folder: its own regular files of a picture type, no deeper."""
    from kiro_crew.chat_attachments import IMAGE_EXTENSIONS  # noqa: PLC0415

    for name in _listed(folder_fd, counts) or ():
        if os.path.splitext(name)[1].lower() not in IMAGE_EXTENSIONS:
            counts.left_out += 1
            continue
        try:
            child = os.open(name, _child_flags(), dir_fd=folder_fd)
        except OSError:
            counts.left_out += 1
            continue
        try:
            _add_attachment(tar, child, f"{prefix}/{name}", counts)
        finally:
            os.close(child)


def _leave_out(folder_fd: int, counts: _Counts) -> None:
    """Count every entry of a pictures folder that is not carried as left out."""
    counts.left_out += len(_listed(folder_fd, counts) or ())


def _may_travel(root_fd: int, transcript: str) -> bool:
    """Whether *transcript*'s header is one the person's own export lets travel.

    The verdict ``portability`` applies before a chat leaves in an export: only a
    persistent chat passes, an incognito or temporary one and a header that cannot be
    read do not. Opened through the sessions folder's descriptor, following no link.
    """
    from kiro_crew.portability import (  # noqa: PLC0415
        _read_first_line_fd,
        _transcript_header_verdict,
    )

    try:
        fd = os.open(transcript, _child_flags(), dir_fd=root_fd)
    except OSError:
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        return _transcript_header_verdict(_read_first_line_fd(fd)) is None
    except OSError:
        return False
    finally:
        os.close(fd)


def _add_sessions(
    tar: tarfile.TarFile, root_fd: int, prefix: str, counts: _Counts, *, attachments: bool
) -> None:
    """Archive the chat sessions folder, each session's pictures folder after its transcript.

    A ``<stem>.attachments`` folder is carried (*attachments*) only for a transcript this
    walk archived and whose header may travel, so the pictures go with exactly the
    sessions whose transcript went; every other one is left out and counted. The turn
    state beside the transcripts says only what this gateway is running now, so it is
    not part of a copy.
    """
    from kiro_crew.chat_attachments import ATTACHMENTS_DIR_SUFFIX  # noqa: PLC0415
    from kiro_crew.history_turn_state import TURN_STATE_DIR  # noqa: PLC0415

    names = [name for name in _listed(root_fd, counts) or [] if name != TURN_STATE_DIR]
    folders = [name for name in names if name.endswith(ATTACHMENTS_DIR_SUFFIX)]
    for name in names:
        if not name.endswith(ATTACHMENTS_DIR_SUFFIX):
            _add_child(tar, root_fd, name, f"{prefix}/{name}", 0, counts)
    for name in folders:
        arcname = f"{prefix}/{name}"
        transcript = f"{name[: -len(ATTACHMENTS_DIR_SUFFIX)]}{_TRANSCRIPT_SUFFIX}"
        carried = (
            attachments
            and f"{prefix}/{transcript}" in counts.archived
            and _may_travel(root_fd, transcript)
        )
        folder = (
            partial(_add_attachments, tar, prefix=arcname, counts=counts)
            if carried
            else partial(_leave_out, counts=counts)
        )
        _add_child(tar, root_fd, name, arcname, 0, counts, folder)


def _add_tree(
    tar: tarfile.TarFile,
    root: Path,
    prefix: str,
    counts: _Counts,
    *,
    chat: bool = False,
    attachments: bool = False,
) -> None:
    """Archive *root* through the pinned walk; a link or junction AT *root* adds nothing.

    The path to *root* may pass through the operator's own links (a symlinked home is
    ordinary), as the built-in's sessions backup allowed; *root* itself and everything
    under it are opened no-follow. A tree or folder that exists but cannot be opened or
    listed is left out and counted, so the answer's ``leftOut`` says something is missing.
    *chat* marks the chat sessions folder, whose pictures folders are never read as text
    (:func:`_add_sessions`) and are carried only with *attachments*; an app's value never
    selects the walk, so nothing it passes reads a pictures folder as text.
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
        if chat:
            _add_sessions(tar, root_fd, prefix, counts, attachments=attachments)
        else:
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
        """A redacted data-home snapshot in ``exports/``.

        ``{name, path, size, sha256, redactions, leftOut, leftOutNames}``:
        ``leftOut`` counts the paths the copy goes without, because they cannot be read or
        cannot be shown free of credentials (a folder counts once, with everything in it), and
        ``leftOutNames`` holds the first :data:`MAX_LEFT_OUT_NAMES` paths.
        """
        with admitted(self._app, EXPORT_SNAPSHOT, "host_export_snapshot") as call:
            from kiro_crew import snapshot as snapshot_mod  # noqa: PLC0415
            from kiro_crew.deploy.transfer_staging import pinned_staging  # noqa: PLC0415

            with pinned_staging("export-") as (stage, _stage_fd):
                # The snapshot's own unredacted staging tree is made here too, under the
                # masked root, not in the data home's visible ``staging`` leaf.
                scratch = stage / "build"
                scratch.mkdir(mode=0o700)
                # Every default component but ``app-data``: this copy lands in one app's
                # folder, so no app's data folder rides in it, this app's exports included.
                carried = ",".join(
                    c
                    for c in snapshot_mod.resolve_components(None, snapshot_mod.Purpose.BACKUP)
                    if c != snapshot_mod.APP_DATA
                )
                try:
                    # No ``--allow-unpinned-staging``: where the snapshot cannot stage
                    # through descriptors (Windows) it refuses, and so does this export.
                    code = _snapshot_apart(
                        [str(stage), "--keep", "1", "--components", carried], scratch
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
            left_out = report.left_out
            result["leftOut"] = left_out.count
            result["leftOutNames"] = sorted(left_out.names)[:MAX_LEFT_OUT_NAMES]
            call.resources = f"bytes={result['size']} left_out={left_out.count}"
            return result

    def sessions(
        self, *, cli: bool = False, conversations: bool = False, attachments: bool = False
    ) -> dict[str, Any]:
        """A redacted sessions archive in ``exports/``.

        ``crew/`` always; ``cli/`` with *cli*; ``conversations/`` with *conversations*,
        which needs ``export.conversations`` too; the chat pictures under each
        ``crew/<stem>.attachments/``, raster image bytes as they are, text redacted and
        anything else left out, with *attachments*, which needs
        ``export.sessions.attachments`` too. Answers ``{name, path, size, sha256, files,
        leftOut, attachments, conversationRows, conversationsSkipped}``: ``files`` counts
        the pictures too, and ``attachments`` the pictures alone; ``conversationsSkipped``
        names why the conversation tables were not carried, empty when they were or were
        not asked for.
        """
        with admitted(self._app, EXPORT_SESSIONS, "host_export_sessions") as call:
            for asked, entry in (
                (conversations, EXPORT_CONVERSATIONS),
                (attachments, EXPORT_SESSIONS_ATTACHMENTS),
            ):
                if asked and (reason := grant_refusal(self._app, entry)):
                    call.resources = f"entry={entry}"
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
                        _add_tree(
                            tar,
                            data_home() / SESSIONS_DIR_NAME,
                            "crew",
                            counts,
                            chat=True,
                            attachments=attachments,
                        )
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
                attachments=counts.attachments,
                conversationRows=carried.rows,
                conversationsSkipped=carried.skipped,
            )
            call.resources = (
                f"files={counts.files} left_out={counts.left_out}"
                f" attachments={counts.attachments} rows={carried.rows}"
            )
            return result


__all__ = [
    "HostExportsSDK",
    "MAX_ATTACHMENTS_BYTES",
    "MAX_DEPTH",
    "MAX_FILE_BYTES",
    "BUILD_FAILED",
    "NOTHING_TO_EXPORT",
    "REDACTION_FAILED",
    "SNAPSHOT_FAILED",
    "UNSUPPORTED_PLATFORM",
    "WRITE_FAILED",
]
