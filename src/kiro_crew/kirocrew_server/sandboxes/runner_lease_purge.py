"""Removing everything a lease left on a pool runner, when its pool purges.

A lease's pool says what happens once the lease ends for good (``cleanup.purge``
in :mod:`kiro_crew.kirocrew_server.pools.model`, on by default). Without a purge the
runner removes the lease's folder and its agent's container, ``kcw-<lease>``.
A purge also removes:

* every other container the lease ran, found by the :data:`.LEASE_LABEL` each
  one carries (and by name, for one started before the label): a command's
  container whose client was stopped keeps running otherwise;
* their anonymous volumes (``rm -v``);
* the folder even where a nested engine wrote files the runner's own user cannot
  delete: they are removed from inside a throwaway container of the lease image,
  as its root, with only that lease's folder mounted and no network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.lease_mounts import engine_call, mount_source
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import CONTAINER_PREFIX
from kiro_crew.kirocrew_server.sandboxes.runner_pool_agent import (
    EXEC_CONTAINER_PREFIX,
    WORK_DIR,
    lease_label,
)

#: Where a purge mounts the lease's folder in its throwaway container.
PURGE_MOUNT = "/purge"


class LeasePurge:
    """Remove a lease's containers, their volumes and its folder from this runner."""

    def __init__(self, lease_id: str, *, engine: Optional[str], image: str) -> None:
        self.lease_id = lease_id
        self.engine = engine
        self.image = image

    def filters(self) -> tuple[str, ...]:
        """The ``ps --filter`` values that find the lease's containers."""
        suffix = self.lease_id[2:]
        return (
            f"label={lease_label(self.lease_id)}",
            f"name=^{EXEC_CONTAINER_PREFIX}{suffix}-",
            f"name=^{CONTAINER_PREFIX}{suffix}$",
        )

    async def containers(self) -> int:
        """Remove every container the lease ran, running or not, with its volumes."""
        if not self.engine:
            return 0
        found: set[str] = set()
        for value in self.filters():
            code, out = await engine_call(self.engine, "ps", "-aq", "--filter", value)
            if code != 0:
                raise SandboxError(f"could not list the lease's containers: {out[-200:]}")
            found.update(out.split())
        if found:
            code, out = await engine_call(self.engine, "rm", "-f", "-v", *sorted(found))
            if code != 0:
                raise SandboxError(f"could not remove the lease's containers: {out[-200:]}")
        return len(found)

    async def folder(self, home: Path) -> None:
        """Remove ``home``'s work folder as a container's root."""
        if not self.engine or not self.image:
            raise SandboxError("the workspace could not be removed")
        source = await mount_source(self.engine, self.image, home, home.parent)
        code, out = await engine_call(
            self.engine,
            "run",
            "--rm",
            "--user",
            "0:0",
            "--network",
            "none",
            "--label",
            lease_label(self.lease_id),
            "-v",
            f"{source}:{PURGE_MOUNT}",
            "--entrypoint",
            "rm",
            self.image,
            "-rf",
            f"{PURGE_MOUNT}/{WORK_DIR}",
        )
        if code != 0:
            raise SandboxError(f"could not purge the lease's folder: {out[-200:]}")


__all__ = ["LeasePurge", "PURGE_MOUNT"]
