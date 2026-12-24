"""What a pool runner adds to the runner agent: its facts, its leases' folders, its protection.

* :func:`detect_facts` is what the runner tells the server it is (``os``, ``arch``,
  ``os_version``, ``cpu``, ``memory_gb``, ``gpu``, ``engine``), sent at enrollment
  and with every poll. The server folds and bounds them
  (:func:`kiro_crew.kirocrew_server.pools.model.runner_facts`); a fact only narrows
  where a lease may go.
* :class:`LeaseWorkspaces` keeps one owner-only folder per lease under
  ``<state dir>/leases/<lease id>/work``, its temporary files beside it in ``tmp``: made at ``lease_start``, kept while the
  lease is held, removed at ``lease_end``. That folder is the disk a hold keeps.
* :func:`run_lease_command` runs a lease's command (``lease_exec``) in its
  folder: inside a fresh container of ``--lease-image`` when the runner has one
  (only the folder mounted, every capability dropped), else as the runner's own
  user with a scrubbed environment. The second is safe only where the runner
  keeps no secret on disk (``--ephemeral``) or the operator accepts that the
  pool's members can read the runner's token (``--unisolated-leases``); the
  agent refuses to start otherwise.
* :func:`unpack_upload` and :func:`pack_collected` move a command's files: the
  upload its owner sent is unpacked into the folder before it runs, and the
  paths it names in ``collect`` are packed once it ends
  (:mod:`kiro_crew.kirocrew_server.pools.transfers`). Neither reaches outside the
  folder: extraction uses :func:`tarfile.data_filter`, and a collected path whose
  real location leaves the folder is skipped.
* A protection tells the platform not to remove this runner while it holds a
  lease: :class:`EcsProtection` sets ECS task scale-in protection through the
  task's agent endpoint, :class:`KubernetesProtection` raises the pod's
  ``controller.kubernetes.io/pod-deletion-cost``. Neither platform knows which
  task or pod holds a lease, so the runner says so itself.
"""

from __future__ import annotations

import asyncio
import functools
import os
import platform
import ssl
import sys
import tarfile
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Protocol

import aiohttp

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.pools.runner_settings import (
    ISOLATION_CONTAINER,
    ISOLATION_NESTED,
    ISOLATION_PROCESS,
    ISOLATIONS,
)
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.lease_confinement import sandboxed_spawn_argv_in_lease
from kiro_crew.kirocrew_server.sandboxes.lease_isolation import (
    FUSE_DEVICE,
    NESTED_ENTRYPOINT,
    TUN_DEVICE,
    nested_run_args,
)
from kiro_crew.kirocrew_server.sandboxes.lease_mounts import mount_source
from kiro_crew.owner_only_files import mkdirs_owner_only

LEASES_DIR = "leases"
#: The tail of a lease command's output the runner keeps and reports.
EXEC_OUTPUT_KEEP = 65536
#: Where a lease's folder is mounted in its command's container.
CONTAINER_WORKDIR = "/workspace"
#: Environment a lease command keeps from the runner's; nothing else passes.
_PASSED_ENV = ("PATH", "LANG", "LC_ALL", "TZ", "SYSTEMROOT", "COMSPEC", "PATHEXT")
WORK_DIR = "work"
#: Beside a lease's folder: its commands' temporary files (``TMPDIR``, ``TEMP``, ``TMP``).
TMP_DIR = "tmp"
#: Beside a lease's folder (never in it, so a snapshot leaves it out): its isolation.
ISOLATION_FILE = "isolation"
#: A lease command's container is ``kcl-<lease>-<random>``; every container a
#: lease runs carries :data:`LEASE_LABEL` naming it, which a purge finds it by.
EXEC_CONTAINER_PREFIX = "kcl-"
LEASE_LABEL = "kirocrew.lease"


def lease_label(lease_id: str) -> str:
    return f"{LEASE_LABEL}={lease_id}"


class FolderPurge(Protocol):
    """Clears a lease's folder the runner's own user could not remove."""

    async def folder(self, home: Path) -> None: ...


#: ECS caps one protection at 48 hours; the runner renews it while busy.
ECS_PROTECTION_MINUTES = 2880
#: The pod-deletion-cost a busy runner sets; an idle one sets 0.
BUSY_DELETION_COST = 1000
DELETION_COST_ANNOTATION = "controller.kubernetes.io/pod-deletion-cost"
_SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
_PROTECT_TIMEOUT = aiohttp.ClientTimeout(total=10)
PROTECTIONS = ("ecs", "kubernetes")


def _os_version() -> str:
    if sys.platform == "darwin":
        return platform.mac_ver()[0]
    if sys.platform == "win32":
        return platform.version()
    return platform.release().split("-")[0]


def detect_facts(engine: str, *, gpu: Optional[int] = None) -> dict[str, Any]:
    """This machine's facts. ``gpu`` is the operator's count; none is sent unless given."""
    from kiro_crew.platform_compat import host_total_mib

    facts: dict[str, Any] = {
        "os": sys.platform,
        "arch": platform.machine(),
        "cpu": os.cpu_count() or 0,
        "engine": engine,
    }
    version = _os_version()
    if version:
        facts["os_version"] = version
    try:
        mib = host_total_mib()
    except Exception:  # noqa: BLE001 - an unread size is a fact left out, not an error
        mib = 0
    if mib > 0:
        facts["memory_gb"] = round(mib / 1024, 1)
    if gpu is not None:
        facts["gpu"] = gpu
    return facts


class LeaseWorkspaces:
    """One folder per lease this runner holds; the disk a hold keeps."""

    def __init__(self, state_dir: Path) -> None:
        self.root = state_dir / LEASES_DIR

    def path(self, lease_id: str) -> Path:
        if not ids.LEASE_ID_RE.fullmatch(lease_id):
            raise SandboxError("the work names no lease")
        return self.root / lease_id / WORK_DIR

    def live(self) -> set[str]:
        try:
            # A link is a copied sandbox's old name for its folder (``fork_prepare``).
            return {
                p.name
                for p in self.root.iterdir()
                if ids.LEASE_ID_RE.fullmatch(p.name) and not p.is_symlink()
            }
        except OSError:
            return set()

    async def start(self, lease_id: str) -> str:
        work = self.path(lease_id)
        if work.is_dir():
            return "workspace kept"
        await asyncio.to_thread(mkdirs_owner_only, work)
        await asyncio.to_thread(mkdirs_owner_only, work.parent / TMP_DIR)
        return "workspace ready"

    def set_isolation(self, lease_id: str, isolation: str) -> None:
        """Keep the isolation the server named for the lease beside its folder."""
        if isolation not in ISOLATIONS:
            raise SandboxError(f"the lease names an unknown isolation {isolation!r}")
        home = self.path(lease_id).parent
        mkdirs_owner_only(home)
        (home / ISOLATION_FILE).write_text(isolation, encoding="utf-8")

    def isolation(self, lease_id: str) -> str:
        """The isolation kept for the lease, or ``""`` (none named)."""
        try:
            text = (self.path(lease_id).parent / ISOLATION_FILE).read_text(encoding="utf-8")
        except OSError:
            return ""
        return text.strip() if text.strip() in ISOLATIONS else ""

    async def end(self, lease_id: str, purge: Optional[FolderPurge] = None) -> str:
        """Remove the lease's folder; with ``purge``, also what its user cannot remove.

        A nested engine writes files as its own root (or a mapped uid), which the
        runner's user may not delete; ``purge`` clears them from inside a container.
        """
        from kiro_crew import platform_compat

        home = self.path(lease_id).parent
        if not home.exists():
            return "workspace already gone"
        if not await asyncio.to_thread(platform_compat.rmtree_force, home):
            if purge is None:
                raise SandboxError("the workspace could not be removed")
            await purge.folder(home)
            if not await asyncio.to_thread(platform_compat.rmtree_force, home):
                raise SandboxError("the workspace could not be removed")
        return "workspace purged" if purge is not None else "workspace removed"


#: ``--engine none``: a runner with no container engine (a pod or a task), whose
#: lease commands run as its own user.
LEASES_ONLY_ENGINE = "none"


def lease_command_env(folder: Path, lease_id: str) -> dict[str, str]:
    """The environment a lease's command runs with: no token, no credential of the runner."""
    env = {k: os.environ[k] for k in _PASSED_ENV if k in os.environ}
    env.setdefault("PATH", os.defpath)
    # Temporary files stay beside the folder, so they go when the lease does and
    # a snapshot leaves them out; Windows reads TEMP and TMP, not TMPDIR.
    tmp = lease_tmp(folder)
    env.update(HOME=str(folder), KIROCREW_LEASE_ID=lease_id)
    env.update(TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp))
    return env


def lease_tmp(folder: Path) -> Path:
    """The temporary-files folder beside the lease's ``folder``, made if missing."""
    tmp = folder.parent / TMP_DIR
    mkdirs_owner_only(tmp)
    return tmp


def lease_command_argv(
    command: str,
    folder: Path,
    *,
    engine: Optional[str],
    image: str,
    lease_id: str,
    isolation: str = ISOLATION_CONTAINER,
    nested: str = "",
    source: str = "",
) -> list[str]:
    """The argv that runs ``command`` for a lease: in a container of ``image`` when given.

    ``container_nested`` swaps the dropped capabilities for the options its
    nested engine needs (:func:`.lease_isolation.nested_run_args`) and runs the
    command through the image's :data:`.lease_isolation.NESTED_ENTRYPOINT`.
    ``source`` is the engine's path for ``folder`` where it differs
    (:func:`.lease_mounts.mount_source`).
    """
    if image and engine and isolation != ISOLATION_PROCESS:
        name = f"{EXEC_CONTAINER_PREFIX}{lease_id[2:]}-{os.urandom(3).hex()}"
        if isolation == ISOLATION_NESTED:
            engine_name = Path(engine).name
            confine = nested_run_args(
                engine_name, nested, fuse=FUSE_DEVICE.exists(), tun=TUN_DEVICE.exists()
            )
            confine += ["--entrypoint", NESTED_ENTRYPOINT]
        else:
            confine = []
            if hasattr(os, "getuid"):
                confine = ["--user", f"{os.getuid()}:{os.getgid()}"]
            confine += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
        return [
            engine,
            "run",
            "--rm",
            "--name",
            name,
            "--label",
            lease_label(lease_id),
            *confine,
            "-e",
            f"HOME={CONTAINER_WORKDIR}",
            "-e",
            f"KIROCREW_LEASE_ID={lease_id}",
            "-v",
            f"{source or folder}:{CONTAINER_WORKDIR}",
            "-w",
            CONTAINER_WORKDIR,
            image,
            "/bin/sh",
            "-c",
            command,
        ]
    if sys.platform == "win32":
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
    return ["/bin/sh", "-c", command]


async def run_lease_command(
    command: str,
    folder: Path,
    *,
    timeout: float,
    lease_id: str,
    engine: Optional[str] = None,
    image: str = "",
    isolation: str = ISOLATION_CONTAINER,
    nested: str = "",
    confine: bool = False,
) -> tuple[Optional[int], str, str]:
    """Run a lease's command; its exit code (``None`` if it never finished), output tail, detail.

    ``confine`` starts one that has no container in this computer's sandbox
    (:mod:`.lease_confinement`).
    """
    from kiro_crew import platform_compat
    from kiro_crew.sandbox import RLIMIT_PROFILE_BUILD, create_subprocess_limited

    if not folder.is_dir():
        raise SandboxError("the lease has no workspace on this runner")
    in_container = bool(image and engine) and isolation != ISOLATION_PROCESS
    source = ""
    if in_container:
        source = await mount_source(str(engine), image, folder, folder.parent.parent)
    argv = lease_command_argv(
        command,
        folder,
        engine=engine,
        image=image,
        lease_id=lease_id,
        isolation=isolation,
        nested=nested,
        source=source,
    )
    env = None if in_container else lease_command_env(folder, lease_id)
    box = None
    spawn: Callable[..., Awaitable[asyncio.subprocess.Process]] = asyncio.create_subprocess_exec
    if confine and env is not None:
        box = await sandboxed_spawn_argv_in_lease(argv, env)
        argv, env = box.argv, box.env
        # A step sent to a runner is mostly a build or its tests.
        spawn = functools.partial(create_subprocess_limited, profile=RLIMIT_PROFILE_BUILD)
    try:
        proc = await spawn(
            *argv,
            cwd=str(folder),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=sys.platform != "win32",
        )
    except BaseException:
        if box is not None:
            box.done()
        raise
    tail = bytearray()

    async def drain() -> None:
        assert proc.stdout is not None
        while chunk := await proc.stdout.read(EXEC_OUTPUT_KEEP):
            tail.extend(chunk)
            del tail[:-EXEC_OUTPUT_KEEP]

    detail = ""
    try:
        await asyncio.wait_for(asyncio.gather(drain(), proc.wait()), timeout=timeout)
    except asyncio.CancelledError:
        # The lease ended under it: nothing of the command outlives its folder.
        await asyncio.to_thread(platform_compat.kill_process_tree, proc.pid)
        await platform_compat.kill_and_reap(proc)
        raise
    except asyncio.TimeoutError:
        await asyncio.to_thread(platform_compat.kill_process_tree, proc.pid)
        await platform_compat.kill_and_reap(proc)
        detail = f"stopped after {int(timeout)} seconds"
        return None, tail.decode("utf-8", errors="replace"), detail
    finally:
        if box is not None:
            box.done()
    return proc.returncode, tail.decode("utf-8", errors="replace"), detail


def unpack_upload(archive: Path, folder: Path) -> None:
    """Extract a command's upload into the lease's folder, over what is there."""
    try:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(folder, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise SandboxError(f"the upload could not be unpacked: {exc}") from None


def pack_collected(folder: Path, paths: list[str], out: Path, cap: int) -> list[str]:
    """Pack each of ``paths`` (relative to ``folder``) into the gzip tar ``out``.

    Returns the paths that were missing or left the folder. Raises
    :class:`SandboxError` when the archive is larger than ``cap`` bytes.
    """
    root = folder.resolve()
    skipped: list[str] = []
    with tarfile.open(out, "w:gz") as tar:
        for rel in paths:
            path = folder / rel
            try:
                real = path.resolve()
            except OSError:
                skipped.append(rel)
                continue
            if not real.is_relative_to(root) or not path.exists():
                skipped.append(rel)
                continue
            tar.add(path, arcname=rel)
    if out.stat().st_size > cap:
        raise SandboxError(f"the collected files are larger than {cap // (1 << 20)} MiB")
    return skipped


class Protection(Protocol):
    name: str

    async def set(self, http: aiohttp.ClientSession, busy: bool) -> None: ...


class EcsProtection:
    """ECS task scale-in protection, through the task's own agent endpoint."""

    name = "ecs"

    def __init__(self, agent_uri: str) -> None:
        self.url = agent_uri.rstrip("/") + "/task-protection/v1/state"

    async def set(self, http: aiohttp.ClientSession, busy: bool) -> None:
        body: dict[str, Any] = {"ProtectionEnabled": busy}
        if busy:
            body["ExpiresInMinutes"] = ECS_PROTECTION_MINUTES
        async with http.put(self.url, json=body, timeout=_PROTECT_TIMEOUT) as resp:
            if resp.status >= 400:
                raise SandboxError(f"ECS task protection answered {resp.status}")


class KubernetesProtection:
    """The pod's deletion cost, so a scale-in removes an idle pod first."""

    name = "kubernetes"

    def __init__(self, namespace: str, pod: str, token_path: Path, ca_path: Path) -> None:
        self.url = f"https://kubernetes.default.svc/api/v1/namespaces/{namespace}/pods/{pod}"
        self.token_path = token_path
        self.ssl = ssl.create_default_context(cafile=str(ca_path))

    async def set(self, http: aiohttp.ClientSession, busy: bool) -> None:
        # The token file is re-read each time: the kubelet rotates it.
        token = self.token_path.read_text(encoding="utf-8").strip()
        cost = str(BUSY_DELETION_COST if busy else 0)
        async with http.patch(
            self.url,
            json={"metadata": {"annotations": {DELETION_COST_ANNOTATION: cost}}},
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/merge-patch+json",
            },
            ssl=self.ssl,
            timeout=_PROTECT_TIMEOUT,
        ) as resp:
            if resp.status >= 400:
                raise SandboxError(f"the pod deletion cost update answered {resp.status}")


def protection_for(kind: str, env: Optional[dict[str, str]] = None) -> Optional[Protection]:
    """The protection ``--protect kind`` asks for; :class:`SandboxError` when it cannot run here."""
    env = dict(os.environ) if env is None else env
    if not kind:
        return None
    if kind == "ecs":
        uri = env.get("ECS_AGENT_URI", "")
        if not uri:
            raise SandboxError("--protect ecs needs ECS_AGENT_URI: run it as an ECS task")
        return EcsProtection(uri)
    if kind == "kubernetes":
        pod = env.get("POD_NAME") or env.get("HOSTNAME", "")
        try:
            namespace = (_SA_DIR / "namespace").read_text(encoding="utf-8").strip()
        except OSError:
            namespace = ""
        if not pod or not namespace or not (_SA_DIR / "token").exists():
            raise SandboxError(
                "--protect kubernetes needs the pod's service account token and POD_NAME"
            )
        return KubernetesProtection(namespace, pod, _SA_DIR / "token", _SA_DIR / "ca.crt")
    raise SandboxError(f"--protect is one of {', '.join(PROTECTIONS)}")


__all__ = [
    "EcsProtection",
    "KubernetesProtection",
    "LEASES_ONLY_ENGINE",
    "LeaseWorkspaces",
    "PROTECTIONS",
    "Protection",
    "detect_facts",
    "lease_command_argv",
    "lease_command_env",
    "pack_collected",
    "protection_for",
    "run_lease_command",
    "unpack_upload",
]
