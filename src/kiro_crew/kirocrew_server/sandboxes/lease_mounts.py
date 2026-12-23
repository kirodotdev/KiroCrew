"""The path a container engine must be given to mount a lease's folder.

An engine resolves ``-v <path>:...`` on the machine *it* runs on. A runner that is
itself a container using the host's Docker (its socket mounted) therefore cannot
pass its own path for a lease's folder: the engine finds no such folder on the
host, silently creates an empty one owned by root, and the lease's processes see
neither its files nor the session host's tool socket.

:func:`mount_source` finds the engine's name for the folder. In a container it
probes, once per runner, with a throwaway container of the lease image that reads
a marker file: first through the runner's own path (its own Docker or Podman
nested in the container shares its filesystem), then through each running
container's mount that covers the runner's state folder. Only a path whose probe
read the marker is used, so another container's look-alike mount never is. When
none works, the lease fails with what to do about it rather than run in an empty
folder. Outside a container the path is used as it is.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import posixpath
import secrets
from pathlib import Path
from typing import Optional

from kiro_crew.kirocrew_server.sandboxes.base import SandboxError

logger = logging.getLogger(__name__)

_ENGINE_CALL_SECONDS = 120.0
_PROBE_MOUNT = "/probe"
#: Files a container engine leaves in every container it starts.
_CONTAINER_FILES = (Path("/.dockerenv"), Path("/run/.containerenv"))

#: ``(engine, image, leases root)`` -> the engine's path for the leases root.
_roots: dict[tuple[str, str, str], str] = {}


async def engine_call(engine: str, *args: str) -> tuple[int, str]:
    """Run ``engine <args>``: its exit code and its output, stripped."""
    proc = await asyncio.create_subprocess_exec(
        engine,
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), _ENGINE_CALL_SECONDS)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise SandboxError(f"{engine} {args[0]} did not answer") from None
    return proc.returncode or 0, out.decode("utf-8", "replace").strip()


def in_container() -> bool:
    """Whether this runner is itself a container."""
    return "KUBERNETES_SERVICE_HOST" in os.environ or any(p.exists() for p in _CONTAINER_FILES)


async def mount_source(engine: str, image: str, path: Path, root: Path) -> str:
    """What to give ``engine`` to mount ``path``, which is under the leases folder ``root``."""
    if not in_container():
        return str(path)
    key = (engine, image, str(root))
    found = _roots.get(key)
    if found is None:
        found = _roots[key] = await _find_root(engine, image, root)
        if found != str(root):
            logger.info("lease folders are mounted from %s on the container engine's host", found)
    if found == str(root):
        return str(path)
    return posixpath.join(found, path.relative_to(root).as_posix())


async def _find_root(engine: str, image: str, root: Path) -> str:
    marker = root / f".mount-probe-{secrets.token_hex(8)}"
    nonce = secrets.token_hex(16)
    marker.write_text(nonce, encoding="utf-8")
    detail = ""
    try:
        if (seen := await _probe(engine, image, str(root), marker.name))[0] == nonce:
            return str(root)
        detail = seen[1]
        for source in await _candidates(engine, root):
            if (await _probe(engine, image, source, marker.name))[0] == nonce:
                return source
    finally:
        marker.unlink(missing_ok=True)
    raise SandboxError(
        f"this runner's container engine cannot see its lease folders ({root}): with the host's"
        f" Docker, keep the runner's home on a volume or a bind mount. {detail[-160:]}".strip()
    )


async def _probe(engine: str, image: str, source: str, name: str) -> tuple[Optional[str], str]:
    """What a container of ``image`` reads from ``source``'s file ``name``, or None and why."""
    user = [f"--user={os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
    # ``--mount`` refuses a source that does not exist; ``-v`` would create it.
    code, out = await engine_call(
        engine,
        "run",
        "--rm",
        *user,
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--network",
        "none",
        "--mount",
        f"type=bind,source={source},target={_PROBE_MOUNT},readonly",
        "--entrypoint",
        "/bin/sh",
        image,
        "-c",
        f"cat {_PROBE_MOUNT}/{name}",
    )
    return (out, "") if code == 0 else (None, out)


async def _candidates(engine: str, root: Path) -> list[str]:
    """``root`` through every running container's mount that covers it, closest mount first."""
    code, out = await engine_call(engine, "ps", "-q")
    ids = out.split() if code == 0 else []
    found: dict[str, int] = {}
    for container in ids:
        # One at a time: a container that ended meanwhile fails only its own call.
        code, out = await engine_call(engine, "inspect", "--format", "{{json .Mounts}}", container)
        try:
            mounts = json.loads(out) if code == 0 else []
        except ValueError:
            continue
        for mount in mounts if isinstance(mounts, list) else ():
            if not isinstance(mount, dict):
                continue
            source, target = mount.get("Source"), mount.get("Destination")
            if not isinstance(source, str) or not isinstance(target, str) or not source:
                continue
            if root.is_relative_to(target):
                rel = root.relative_to(target).as_posix()
                found[posixpath.normpath(posixpath.join(source, rel))] = len(target)
    return sorted(found, key=lambda s: -found[s])


__all__ = ["engine_call", "in_container", "mount_source"]
