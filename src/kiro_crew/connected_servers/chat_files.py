"""The files of a chat on a runner, for a step it borrows another runner for.

The person's gateway borrows the runner (:mod:`.runner_run`), but such a chat's files
are in its own lease. This takes the archive the lease packed (:mod:`.lease_borrow`)
out of it, and puts back the one the borrowed runner made. Both are ordinary lease
transfers (a command's ``collect`` and ``upload_id``), made with the person's sign-in and
the lease's secret, so a gateway reaches only a chat it started.

What the lease packed was written by an agent this computer does not run, and may be
unpacked on the person's own desktop, outside the sandbox its commands get. So only
plain files and folders with paths inside the folder are passed on (:func:`check_files`):
no link, which is what an archive would need to write anywhere else.
"""

from __future__ import annotations

import asyncio
import io
import re
import tarfile
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Optional

from kiro_crew.connected_servers import pool_client
from kiro_crew.connected_servers import session_host_contract as contract
from kiro_crew.connected_servers.client import ServerRefused

_ID = re.compile(r"[0-9a-f]{32}")
#: The transfers need a command to ride on; this one means the same to every shell.
_NOTHING = "exit 0"
_SECONDS = 180
_WAIT_SECONDS = 55
#: The most the files may be once unpacked.
MAX_UNPACKED_BYTES = 4 << 30


class FilesUnavailable(Exception):
    """The chat's files could not be read or written; the text says why."""


@dataclass(frozen=True)
class ChatLease:
    """The lease a chat's agent runs in."""

    server_id: str
    lease_id: str


def lease_of(session_key: str) -> Optional[ChatLease]:
    """The lease ``session_key``'s agent runs in, or ``None`` for a chat run elsewhere.

    Raises :class:`FilesUnavailable` for a chat on a runner whose files may not be
    sent: a shared folder's, which hold other people's work. Blocking.
    """
    from kiro_crew.coder.session_launch import (
        CONNECTED_SERVER_POOL_PROVIDER_ID,
        SERVER_RUNNER_PROVIDERS,
    )
    from kiro_crew.session_environment import SessionEnvironmentUnavailable, _choices

    choices = _choices()
    try:
        found = choices.resolve_choice(session_key)
    except SessionEnvironmentUnavailable as exc:
        raise FilesUnavailable(f"Where this chat runs could not be read: {exc}") from exc
    if found is None:
        return None
    _profile, owner, provider = found
    if provider not in SERVER_RUNNER_PROVIDERS:
        raise FilesUnavailable("A chat in this session environment cannot borrow a runner.")
    if provider != CONNECTED_SERVER_POOL_PROVIDER_ID:
        raise FilesUnavailable("A chat in a shared folder cannot borrow a runner.")
    placement = choices.placement(owner)
    server, lease = placement.get("server", ""), placement.get("lease", "")
    if not server or not lease:
        raise FilesUnavailable("This chat's runner could not be found.")
    return ChatLease(server, lease)


def check_files(archive: bytes) -> None:
    """Raise :class:`FilesUnavailable` unless ``archive`` holds only plain files inside it."""
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            for member in tar:
                path = PurePosixPath(member.name.replace("\\", "/"))
                if not (member.isreg() or member.isdir()):
                    raise FilesUnavailable(f"{member.name!r} is not a plain file.")
                if path.is_absolute() or ".." in path.parts:
                    raise FilesUnavailable(f"{member.name!r} is outside the folder.")
                total += member.size
                if total > MAX_UNPACKED_BYTES:
                    raise FilesUnavailable("The files to send are too large.")
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        raise FilesUnavailable(f"The files to send could not be read: {exc}") from exc


def _only_file(outer: bytes, name: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(outer), mode="r:gz") as tar:
        for member in tar:
            if member.name == name and member.isreg():
                if member.size > pool_client.MAX_ARCHIVE_BYTES:
                    raise FilesUnavailable("The files to send are too large.")
                inner = tar.extractfile(member)
                return inner.read() if inner is not None else b""
    raise FilesUnavailable("This chat's runner did not have the files to send.")


def _holding(name: str, data: bytes) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz", compresslevel=1) as tar:
        info = tarfile.TarInfo(name)
        info.size, info.mode = len(data), 0o600
        tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


@dataclass(frozen=True)
class ChatFiles:
    """One ``runner_run`` call's two archives in the chat's lease."""

    url: str
    token: str
    lease_id: str
    files_id: str
    #: Whether the lease packed files to send.
    sent: bool

    @classmethod
    def named(cls, raw: Any, url: str, token: str, lease_id: str) -> Optional["ChatFiles"]:
        """The archives ``raw`` (``contract.CHAT_FILES``) names, or ``None``."""
        files_id = raw.get("id") if isinstance(raw, dict) else None
        if not isinstance(files_id, str) or not _ID.fullmatch(files_id):
            return None
        return cls(url, token, lease_id, files_id, raw.get("sent") is True)

    async def _transfer(self, body: dict[str, Any]) -> dict[str, Any]:
        """Run the transfer ``body`` describes in the chat's lease; the finished command."""
        ends = time.monotonic() + _SECONDS
        asked = {"command": _NOTHING, "timeout_seconds": 60, "wait_seconds": _WAIT_SECONDS}
        found = await pool_client.run(self.url, self.token, self.lease_id, {**asked, **body})
        while found.get("state") == "queued" and time.monotonic() < ends:
            found = await pool_client.wait_exec(
                self.url, self.token, self.lease_id, str(found["id"]), _WAIT_SECONDS
            )
        if found.get("state") != "done":
            why = found.get("detail") or "it did not answer in time"
            raise FilesUnavailable(f"This chat's runner could not move the files: {why}")
        return found

    async def take(self) -> bytes:
        """The archive the lease packed, checked."""
        name = contract.borrow_sent(self.files_id)
        try:
            found = await self._transfer({"collect": [name]})
            outer = await pool_client.collected(
                self.url, self.token, self.lease_id, str(found["id"])
            )
        except ServerRefused as exc:
            raise FilesUnavailable(f"This chat's files could not be read: {exc}") from exc

        def read() -> bytes:
            try:
                archive = _only_file(outer, name)
            except (tarfile.TarError, OSError, EOFError) as exc:
                raise FilesUnavailable(f"The files to send could not be read: {exc}") from exc
            check_files(archive)
            return archive

        return await asyncio.to_thread(read)

    async def put_back(self, archive: bytes) -> None:
        """Leave what the borrowed runner made where the lease looks for it."""
        name = contract.borrow_back(self.files_id)
        outer = await asyncio.to_thread(_holding, name, archive)
        try:
            upload = await pool_client.upload(self.url, self.token, self.lease_id, outer)
            await self._transfer({"upload_id": upload})
        except ServerRefused as exc:
            raise FilesUnavailable(f"The files could not be brought back: {exc}") from exc


__all__ = ["ChatFiles", "ChatLease", "FilesUnavailable", "check_files", "lease_of"]
