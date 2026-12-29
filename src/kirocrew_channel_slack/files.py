"""File send and receive for the Slack channel server.

* Send: :func:`upload` asks Kiro Crew's file_send gate (:func:`gated_read`, the
  host's ``CHANNEL_FILE_GATE`` command) whether a file may leave, and hands the
  bytes that gate checked to slack_sdk's ``files_upload_v2``
  (``files.getUploadURLExternal``, the upload, ``files.completeUploadExternal``).
  The gate, not this module, decides what may be read: the outbox or the workspace
  root only, the binary type allowlist, and the credential scans that stop a file
  holding a key. This package imports nothing from ``kiro_crew``, so it runs the
  gate as a command.
* Receive: :func:`file_rows` turns the ``files`` of a Slack message into small
  rows (id, name, type, size) for the queue. :func:`download` looks a file up with
  ``files.info`` and writes it to ``<bot work dir>/received/`` (the bot's session
  work dir under the workspace root, from ``CHANNEL_WORK_DIRS``). The bot token is
  sent only to Slack's file host, with redirects refused, so the token never leaves
  this process and the bot never holds it.

This server runs outside the bot's OS sandbox. A download path is resolved with
symlinks followed and must stay under the work dir; the file is created with
``O_EXCL|O_NOFOLLOW`` so a symlink swapped in after the check is refused.
"""

from __future__ import annotations

import os
import re
import secrets
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anyio
from slack_sdk.web import WebClient

from kirocrew_channel_kit.files import (
    _CHUNK,
    RECEIVED,
    FileError,
    _NoRedirect,
    _open_at,
    _received_dir,
    _replace_at,
    _unlink_at,
    gated_read,
    safe_name,
)

#: Host Slack serves private files from; the bot token goes nowhere else.
SLACK_FILE_HOST = "files.slack.com"


_FILE_ID = re.compile(r"^F[A-Z0-9]{2,40}$")


#: How long an upload waits for Slack to name the message it posted, and the gap
#: between two asks.
SHARE_WAIT_S = 5.0


SHARE_POLL_S = 1.0


def share_ts(file: Any, conversation: str, thread_id: str) -> str | None:
    """The id of the message that posted *file* in *conversation* (and *thread_id*).

    ``shares`` is ``{"public" | "private": {conversation: [{ts, thread_ts?}]}}``. A new
    file's first post there is the upload's own; a later one is a person's re-share.
    """
    shares = file.get("shares") if isinstance(file, dict) else None
    found: list[str] = []
    for by_conversation in shares.values() if isinstance(shares, dict) else []:
        rows = by_conversation.get(conversation) if isinstance(by_conversation, dict) else None
        for row in rows if isinstance(rows, list) else []:
            ts = str(row.get("ts") or "") if isinstance(row, dict) else ""
            # A top-level post with replies carries its own ts as thread_ts.
            if ts and str(row.get("thread_ts") or ts) == (thread_id or ts):
                found.append(ts)
    return min(found, default=None)


async def wait_share_ts(
    client: WebClient, file_id: str, conversation: str, thread_id: str
) -> str | None:
    """Ask ``files.info`` for the upload's message id; ``None`` after ``SHARE_WAIT_S``.

    Slack posts the message after ``files.completeUploadExternal`` has answered, so
    ``shares`` comes late. The file is already up: a failure here only ends the wait.
    *client* must not wait out a 429 itself: its thread would outlive this call.
    """
    with anyio.move_on_after(SHARE_WAIT_S):
        while True:
            try:
                info = await anyio.to_thread.run_sync(
                    lambda: client.files_info(file=file_id), abandon_on_cancel=True
                )
            except Exception:  # noqa: BLE001 - the id stays unknown, the upload stands
                return None
            if ts := share_ts(info.get("file"), conversation, thread_id):
                return ts
            await anyio.sleep(SHARE_POLL_S)
    return None


def upload(
    client: WebClient,
    gate: dict[str, Any],
    bot: str,
    work_dir: Path,
    max_bytes: int,
    conversation: str,
    path: str,
    thread_id: str = "",
    title: str = "",
    comment: str = "",
) -> dict[str, Any]:
    # A relative path is the bot's own work dir's; the gate decides what may leave.
    target = work_dir / path
    _resolved, data = gated_read(gate, bot, target, max_bytes)
    # The name the gate checked (``gated_read`` sends it), never the resolved one: a
    # link would otherwise post a name, and a type, the gate never saw.
    name = safe_name(target.name)
    r = client.files_upload_v2(
        channel=conversation,
        file=data,
        filename=name,
        title=title or name,
        thread_ts=thread_id or None,
        initial_comment=comment or None,
    )
    f = r.get("file") or {}
    return {
        "file_id": f.get("id"),
        "message_id": share_ts(f, conversation, thread_id),
        "name": f.get("name") or name,
        "size": len(data),
        "conversation": conversation,
        "thread_id": thread_id,
    }


def download(
    client: WebClient,
    token: str,
    folder: Path,
    max_bytes: int,
    file_id: str,
    allow_hosts: frozenset[str],
    conversation_ok: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    if not _FILE_ID.match(file_id):
        raise FileError(f"not a Slack file id: {file_id!r}")
    info = client.files_info(file=file_id).get("file") or {}
    if conversation_ok is not None:
        shared = [str(c) for k in ("channels", "groups", "ims") for c in info.get(k) or []]
        if not any(conversation_ok(c) for c in shared):
            # A file is fetched only when it is shared in a conversation the
            # policy's posture lets this channel use.
            raise FileError("this file is not in a conversation the policy allows")
    size = int(info.get("size") or 0)
    if size > max_bytes:
        raise FileError(f"file too large: {size} bytes, at most {max_bytes}")
    url = str(info.get("url_private_download") or info.get("url_private") or "")
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname not in allow_hosts or parsed.scheme not in ("https", "http"):
        raise FileError(f"refusing to fetch a file from {parsed.hostname!r}")
    if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost"):
        raise FileError("refusing a plain http file URL")
    out_dir = folder / RECEIVED
    # The name is the one built here, never one read back through a link.
    dest = out_dir / f"{file_id}-{safe_name(str(info.get('name') or ''))}"
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    got = 0
    # Each request stages under its own name, so two downloads of one file never
    # touch each other's unfinished bytes.
    part = f"{dest.name}.{secrets.token_hex(8)}.part"
    # Every write is relative to ``received/`` opened once without following a link,
    # so swapping that folder (or the file) for a symlink after the checks above
    # cannot move the write elsewhere.
    dfd = _received_dir(folder)
    try:
        _unlink_at(part, dfd, out_dir)  # a link the bot left here is removed, never followed
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            with (
                os.fdopen(_open_at(part, flags, dfd, out_dir), "wb") as fh,
                opener.open(req, timeout=60) as resp,  # noqa: S310
            ):
                while chunk := resp.read(_CHUNK):
                    got += len(chunk)
                    if got > max_bytes:
                        raise FileError(f"file too large: more than {max_bytes} bytes")
                    fh.write(chunk)
            _replace_at(part, dest.name, dfd, out_dir)
        finally:
            _unlink_at(part, dfd, out_dir)
    finally:
        if dfd is not None:
            os.close(dfd)
    return {
        "file_id": file_id,
        "path": str(dest),
        "name": dest.name,
        "mimetype": str(info.get("mimetype") or ""),
        "size": got,
    }
