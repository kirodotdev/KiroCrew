"""A chat's secrets on its runner: files beside the lease's workspace, and links to them.

The server sends the secrets with the frames that start harness work
(:data:`~kiro_crew.connected_servers.session_host_contract.FIELD_SECRETS`);
:class:`LeaseSecrets` puts in place what
:func:`~kiro_crew.kirocrew_server.secret_kinds.render` makes of them:

* files, owner-only, in ``<lease>/secrets`` beside the workspace. A lease
  container gets that folder read-only at :data:`CONTAINER_SECRETS`. It goes with
  the lease, and a snapshot, which packs the workspace alone, never holds it.
* a link in the workspace (the chat's home folder) for each ``file`` secret. A
  path that already holds something else is left alone. Windows, where a link
  needs a privilege, gets a copy instead.

The workspace is the agent's to write, and this runs as the runner: every step
into it refuses to follow a link (``O_NOFOLLOW`` on each folder), so an agent
cannot point it at a folder of the runner's. What was placed is kept in
``secrets.json`` beside the folder, so a restarted runner still takes it back.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any, Iterator, Optional

from kiro_crew.atomic_write import atomic_write
from kiro_crew.kirocrew_server import secret_kinds
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener

logger = logging.getLogger(__name__)

SECRETS_DIR = "secrets"
PLACED_FILE = "secrets.json"
#: Where a lease container sees the secrets folder.
CONTAINER_SECRETS = "/run/kirocrew/secrets"
#: Whether this system can walk folders by descriptor and link in them.
_LINKS = os.symlink in os.supports_dir_fd and os.mkdir in os.supports_dir_fd


class LeaseSecrets:
    """The secrets placed for one lease. Its methods touch the disk: call them off the loop."""

    def __init__(self, folder: Path, *, seen_as: Optional[str] = None) -> None:
        self.folder = folder
        self.dir = folder.parent / SECRETS_DIR
        #: The secrets folder's path as the chat's processes see it.
        self.seen_as = seen_as or str(self.dir)

    def ensure_dir(self) -> Path:
        """The folder a container mounts, made here so the engine does not make it as root."""
        mkdirs_owner_only(self.dir)
        return self.dir

    def apply(self, raw: list[Any]) -> dict[str, str]:
        """Put ``raw`` in place of what was there; the environment that goes with it."""
        rendered = secret_kinds.render(raw, self.seen_as)
        self._unlink(keep=set(rendered.links))
        self.ensure_dir()
        for name, content in rendered.files.items():
            atomic_write(
                self.dir / name, content.encode("utf-8"), mode=0o600, restrict_to_owner=True
            )
        for old in self.dir.iterdir():
            if old.name not in rendered.files:
                old.unlink(missing_ok=True)
        # A link says whose it is, so it is recorded before it is made and a stop in
        # between leaves nothing unowned. A copy does not: only one made is recorded.
        placed = sorted(rendered.links) if _LINKS else []
        self._record(placed)
        for path, name in rendered.links.items():
            try:
                self._place(path, name)
            except OSError as exc:
                logger.warning("could not place a secret at ~/%s: %s", path, exc.strerror)
                continue
            if not _LINKS:
                placed.append(path)
                self._record(placed)
        return rendered.env

    def clear(self) -> None:
        """Take every secret back."""
        if self.dir.exists() or self._placed():
            self.apply([])

    # -- the workspace ----------------------------------------------------------------------
    def _record(self, paths: list[str]) -> None:
        atomic_write(
            self.folder.parent / PLACED_FILE,
            json.dumps(paths).encode("utf-8"),
            mode=0o600,
            restrict_to_owner=True,
        )

    def _placed(self) -> list[str]:
        try:
            paths = json.loads((self.folder.parent / PLACED_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []

    def _unlink(self, keep: set[str]) -> None:
        for path in self._placed():
            # A copy is written again even when it stays, so its content follows.
            if path in keep and _LINKS:
                continue
            with contextlib.suppress(OSError):
                self._remove(path)

    def _target(self, name: str) -> str:
        return f"{self.seen_as}/{name}"

    def _ours(self, target: str) -> bool:
        return target.startswith(self.seen_as + "/")

    def _place(self, path: str, name: str) -> None:
        if not _LINKS:
            self._copy(path, name)
            return
        with self._parent(path, make=True) as (fd, leaf):
            try:
                if not self._ours(os.readlink(leaf, dir_fd=fd)):
                    raise FileExistsError(17, "something else is there")
                os.unlink(leaf, dir_fd=fd)
            except FileNotFoundError:
                pass
            except OSError as exc:
                if isinstance(exc, FileExistsError):
                    raise
                # Not a link: a file or folder of the workspace's own.
                raise FileExistsError(17, "something else is there") from None
            os.symlink(self._target(name), leaf, dir_fd=fd)

    def _remove(self, path: str) -> None:
        if not _LINKS:
            found = self._plain(path)
            if found is not None:
                found.unlink(missing_ok=True)
            return
        with self._parent(path, make=False) as (fd, leaf):
            if self._ours(os.readlink(leaf, dir_fd=fd)):
                os.unlink(leaf, dir_fd=fd)

    @contextlib.contextmanager
    def _parent(self, path: str, *, make: bool) -> Iterator[tuple[int, str]]:
        """The folder ``path`` is in, open, and its last part; no link followed on the way."""
        *folders, leaf = path.split("/")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.folder, flags)
        try:
            for part in folders:
                if make:
                    with contextlib.suppress(FileExistsError):
                        os.mkdir(part, 0o700, dir_fd=fd)
                following = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = following
            yield fd, leaf
        finally:
            os.close(fd)

    # -- without links (Windows: a folder lease, whose agent is the runner's own user) ---------
    def _plain(self, path: str) -> Optional[Path]:
        """``path`` in the workspace, or None when a link or junction is on the way."""
        at = self.folder
        for part in path.split("/"):
            at = at / part
            if at.exists() and at.resolve() != self.folder.resolve() / at.relative_to(self.folder):
                return None
        return at

    def _copy(self, path: str, name: str) -> None:
        to = self._plain(path)
        if to is None or to.exists():
            raise FileExistsError(17, "something else is there")
        mkdirs_owner_only(to.parent)
        with open(to, "x", encoding="utf-8", newline="", opener=owner_only_opener) as out:
            out.write((self.dir / name).read_text(encoding="utf-8"))


__all__ = ["CONTAINER_SECRETS", "LeaseSecrets", "PLACED_FILE", "SECRETS_DIR"]
