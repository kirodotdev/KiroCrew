"""File checks and writes a channel server shares, whatever its chat app.

Moved unchanged from ``kirocrew_channel_slack.files``: the file_send gate a
server runs before an upload (:func:`gated_read`), the rows and lines a queued
message lists its files with, and the ``received/`` folder writes that follow no
link. Each chat app's own upload and download stay in its server.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

#: Default cap on one upload or download, in bytes (env ``CHANNEL_FILE_MAX_BYTES``).
DEFAULT_MAX_BYTES = 20_000_000


#: Files listed per inbound message; Slack allows 10 per message.
MAX_FILES_PER_MESSAGE = 10


RECEIVED = "received"


_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")


_CHUNK = 64 * 1024


#: Wall-clock limit on one run of the file check.
GATE_TIMEOUT_S = 120


_GATE_BASE_ENV = ("PATH", "HOME", "USERPROFILE", "LANG", "LC_ALL", "SYSTEMROOT", "TEMP", "TMP")


class FileError(Exception):
    """A refusal the bot reads as the tool's error text."""


def file_rows(files: Any) -> list[dict[str, Any]]:
    """id, name, mimetype and size of each file on a Slack message, capped."""
    out: list[dict[str, Any]] = []
    for f in files if isinstance(files, list) else []:
        if not isinstance(f, dict) or not f.get("id") or f.get("mode") == "tombstone":
            continue
        out.append(
            {
                "id": str(f["id"])[:60],
                "name": str(f.get("name") or f.get("title") or "")[:200],
                "mimetype": str(f.get("mimetype") or "")[:100],
                "size": int(f.get("size") or 0),
            }
        )
        if len(out) == MAX_FILES_PER_MESSAGE:
            break
    return out


def files_line(rows: list[dict[str, Any]]) -> str:
    """The text the model reads under the message, one line per file."""
    return "".join(
        f"\n(file) {r['id']} {safe_name(r['name'])} {r['mimetype'] or '?'} {r['size']} bytes"
        for r in rows
    )


def safe_name(name: str) -> str:
    """A plain file name: no folders, no leading dot, no odd characters."""
    base = _UNSAFE_NAME.sub("_", os.path.basename(name.replace("\\", "/"))).strip(" .")
    return base[:120] or "file"


def inside(folder: Path, path: str) -> Path:
    """*path* (relative to *folder*, or absolute) with symlinks followed, if under *folder*."""
    root = folder.resolve()
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise FileError(f"path is outside this bot's work dir {root}")
    return target


def gated_read(gate: dict[str, Any], bot: str, target: Path, max_bytes: int) -> tuple[Path, bytes]:
    """Kiro Crew's file_send gate on *target*: the path it resolved and the bytes it checked.

    The gate (``python -m kiro_crew.channel_host gate-file``, named by the host in
    ``CHANNEL_FILE_GATE``) holds the rules: outbox or workspace root only, a
    descriptor-safe read, the binary type allowlist and the credential scans. This
    server uploads the bytes the gate wrote, never a second read of the path.
    """
    request = json.dumps({"path": str(target), "filename": safe_name(target.name), "bot": bot})
    # shortcut: one gate process per upload (about 3 s of imports); keep one warm
    # gate process per server if bots upload often.
    try:
        done = subprocess.run(  # noqa: S603 - argv is the host's, never the bot's
            gate["argv"],
            input=request.encode(),
            capture_output=True,
            # Only the plain process env: never a token this server may still hold.
            env={**{k: os.environ[k] for k in _GATE_BASE_ENV if k in os.environ}, **gate["env"]},
            timeout=GATE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FileError(f"the file check could not run: {type(exc).__name__}") from None
    head, _, raw = done.stdout.partition(b"\n")
    try:
        verdict = json.loads(head) if done.returncode == 0 else None
    except ValueError:
        verdict = None
    if not isinstance(verdict, dict):
        raise FileError("the file check could not run")
    if not verdict.get("ok"):
        raise FileError(f"refused by the file check: {verdict.get('code')}: {verdict.get('error')}")
    if len(raw) != verdict.get("size"):
        raise FileError("the file check returned a short read")
    if len(raw) > max_bytes:
        raise FileError(f"file too large: {len(raw)} bytes, at most {max_bytes}")
    return Path(str(verdict["path"])), raw


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect would carry the token to another host


#: Whether this OS takes ``dir_fd`` for the calls a download makes (not Windows).
# ``os.replace`` takes ``src_dir_fd`` wherever ``os.rename`` does; CPython lists only
# ``os.rename`` in ``supports_dir_fd``, so that is the one to ask about.
_DIR_FD = {os.open, os.unlink, os.rename, os.mkdir} <= os.supports_dir_fd


def _received_dir(folder: Path) -> int | None:
    """``received/`` under the bot's work dir, opened with neither level followed as a link.

    The work dir's own path is the host's (``CHANNEL_WORK_DIRS``); the bot can
    write inside it, so the work dir and ``received/`` must not be links it put
    there, or a write would land wherever they point.
    """
    folder.mkdir(parents=True, exist_ok=True)
    if not _DIR_FD:
        # shortcut: Windows has no dir_fd, so a link swapped in between this check
        # and the write is not caught there; POSIX pins both levels.
        from kiro_crew.platform_compat_links import is_link_or_junction

        # A junction is not a symlink to is_symlink(), and an agent can make one.
        if is_link_or_junction(folder) or is_link_or_junction(folder / RECEIVED):
            raise FileError("the work dir or its received folder is a link")
        (folder / RECEIVED).mkdir(parents=True, exist_ok=True)
        return None
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        root = os.open(folder, flags)
    except OSError as exc:
        raise FileError(f"the work dir is not a plain folder: {exc}") from None
    try:
        try:
            os.mkdir(RECEIVED, 0o700, dir_fd=root)
        except FileExistsError:
            pass
        return os.open(RECEIVED, flags, dir_fd=root)
    except OSError as exc:
        raise FileError(f"the received folder is not a plain folder: {exc}") from None
    finally:
        os.close(root)


def _open_at(name: str, flags: int, dfd: int | None, folder: Path) -> int:
    if dfd is None:
        return os.open(folder / name, flags, 0o600)
    return os.open(name, flags, 0o600, dir_fd=dfd)


def _replace_at(src: str, dst: str, dfd: int | None, folder: Path) -> None:
    if dfd is None:
        from kiro_crew.atomic_write import replace_with_retry

        replace_with_retry(folder / src, folder / dst)
    else:
        os.replace(src, dst, src_dir_fd=dfd, dst_dir_fd=dfd)


def _unlink_at(name: str, dfd: int | None, folder: Path) -> None:
    try:
        if dfd is None:
            (folder / name).unlink()
        else:
            os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass


def write_received(folder: Path, name: str, data: bytes, max_bytes: int) -> dict[str, Any]:
    """Write *data*, already fetched, to ``<folder>/received/<name>``.

    For a chat app whose download is not a plain URL read (WeCom decrypts each
    file). *name* must be one :func:`safe_name` built.
    """
    if len(data) > max_bytes:
        raise FileError(f"file too large: {len(data)} bytes, at most {max_bytes}")
    out_dir = folder / RECEIVED
    dest = out_dir / name
    # Each write stages under its own name, so two downloads of one file never
    # touch each other's unfinished bytes.
    part = f"{dest.name}.{secrets.token_hex(8)}.part"
    # Every write is relative to ``received/`` opened once without following a link,
    # so swapping that folder (or the file) for a symlink cannot move the write.
    dfd = _received_dir(folder)
    try:
        _unlink_at(part, dfd, out_dir)  # a link the bot left here is removed, never followed
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            with os.fdopen(_open_at(part, flags, dfd, out_dir), "wb") as fh:
                fh.write(data)
            _replace_at(part, dest.name, dfd, out_dir)
        finally:
            _unlink_at(part, dfd, out_dir)
    finally:
        if dfd is not None:
            os.close(dfd)
    return {"path": str(dest), "name": dest.name, "size": len(data)}


def work_dirs(raw: str) -> dict[str, Path]:
    """``CHANNEL_WORK_DIRS``: JSON ``{bot: absolute work dir}``, set by the host."""
    value = json.loads(raw or "{}")
    if not isinstance(value, dict) or not all(Path(str(p)).is_absolute() for p in value.values()):
        raise SystemExit("CHANNEL_WORK_DIRS must be a JSON object of absolute paths")
    return {str(bot): Path(str(p)) for bot, p in value.items()}


def file_gate(raw: str) -> dict[str, Any] | None:
    """``CHANNEL_FILE_GATE``: JSON ``{argv, env}``, set by the host. ``None`` when unset."""
    if not raw:
        return None
    value = json.loads(raw)
    argv = value.get("argv") if isinstance(value, dict) else None
    env = value.get("env", {}) if isinstance(value, dict) else None
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(a, str) for a in argv)
        or not Path(argv[0]).is_absolute()
        or not isinstance(env, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        raise SystemExit("CHANNEL_FILE_GATE must be {argv: [absolute command, ...], env: {}}")
    return {"argv": argv, "env": env}
