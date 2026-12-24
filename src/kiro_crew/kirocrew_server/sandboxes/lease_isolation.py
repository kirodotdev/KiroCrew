"""Which isolation types a runner can run a lease's commands in, and how.

The runner reports what it can do as ``info.isolations`` (primary first) and
``info.nested``; an admin offers it for some of those on its page
(:mod:`kiro_crew.kirocrew_server.pools.runner_settings`), and the server names the
isolation a lease runs in on its ``lease_start``.

* ``container`` needs ``--lease-image`` and a container engine.
* ``container_nested`` needs the same and a way to nest an engine
  (:func:`detect_nested`): Sysbox when Docker has the ``sysbox-runc`` runtime,
  else rootless Podman inside the command's container. ``privileged`` (root on
  the host) is never picked by ``auto``: only the operator's ``--nested
  privileged`` chooses it. ``--nested off`` turns ``container_nested`` off.
* ``process`` (the runner's own user) is supported only where it already was:
  an ``--ephemeral`` runner, or one whose operator passed
  ``--unisolated-leases``.

:func:`nested_run_args` is what a nested command's container gets in place of
``--cap-drop ALL`` and ``no-new-privileges``: a nested engine needs root in the
container (Sysbox maps it to an unprivileged host user) or Podman's setuid
``newuidmap``. The engine's storage lives under the lease's folder
(:data:`NESTED_STATE_DIR`), so images and build caches survive from one command
to the next and go with the lease.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from kiro_crew.kirocrew_server.pools.runner_settings import (
    ISOLATION_CONTAINER,
    ISOLATION_NESTED,
    ISOLATION_PROCESS,
    ISOLATIONS,
    NESTED_PODMAN,
    NESTED_PRIVILEGED,
    NESTED_STRATEGIES,
    NESTED_SYSBOX,
)
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError

ISOLATION_AUTO = "auto"
NESTED_AUTO = "auto"
NESTED_OFF = "off"
NESTED_CHOICES = (NESTED_AUTO, *NESTED_STRATEGIES, NESTED_OFF)
SYSBOX_RUNTIME = "sysbox-runc"
FUSE_DEVICE = Path("/dev/fuse")
#: Rootless Podman's network (pasta or slirp4netns) opens a tap device on it.
TUN_DEVICE = Path("/dev/net/tun")
#: What the lease image's entrypoint reads to start its nested engine.
ENV_NESTED_ENGINE = "KIROCREW_NESTED_ENGINE"
#: ``vfs`` when the runner host has no ``/dev/fuse`` for fuse-overlayfs.
ENV_NESTED_STORAGE = "KIROCREW_NESTED_STORAGE"
#: Where the nested engine keeps its state inside the container.
ENV_NESTED_ROOT = "KIROCREW_NESTED_ROOT"
#: Where in the lease's folder the nested engine keeps its images and containers.
NESTED_STATE_DIR = ".kirocrew-engine"
#: What a nested command's container runs first: it starts the engine, runs the
#: command, and stops the engine (``deploy/kirocrew-server/nested-run.sh``).
NESTED_ENTRYPOINT = "kirocrew-nested-run"
#: The lease image's unprivileged user, whose subordinate ids rootless Podman maps.
NESTED_PODMAN_UID = 1000
NESTED_PODMAN_USER = f"{NESTED_PODMAN_UID}:{NESTED_PODMAN_UID}"


def parse_isolations(raw: str) -> Optional[tuple[str, ...]]:
    """``--lease-isolation`` as a list, in the operator's order; None for ``auto``."""
    text = raw.strip().lower()
    if text in ("", ISOLATION_AUTO):
        return None
    out: list[str] = []
    for part in text.split(","):
        name = part.strip()
        if name not in ISOLATIONS:
            raise SandboxError(
                f"--lease-isolation takes auto or a list of {', '.join(ISOLATIONS)},"
                f" not {name!r}"
            )
        if name not in out:
            out.append(name)
    return tuple(out)


def sysbox_in(docker_info_runtimes: str) -> bool:
    """Whether ``docker info --format '{{json .Runtimes}}'`` lists Sysbox."""
    try:
        runtimes = json.loads(docker_info_runtimes.strip() or "{}")
    except ValueError:
        return False
    return isinstance(runtimes, dict) and SYSBOX_RUNTIME in runtimes


def pick_nested(requested: str, *, engine: str, has_sysbox: bool, uid: Optional[int] = None) -> str:
    """The nesting strategy for ``--nested`` on this machine; ``""`` for none.

    Rootless Podman runs as the lease image's uid :data:`NESTED_PODMAN_UID`, which
    must own the lease's owner-only folder: ``auto`` picks it only for a runner
    running as that uid (the runner image's kirocrew), and asking for it
    otherwise is an error.
    """
    if requested == NESTED_OFF or not engine:
        return ""
    podman_ok = uid is None or uid == NESTED_PODMAN_UID
    if requested == NESTED_SYSBOX:
        if not has_sysbox:
            raise SandboxError(
                f"--nested sysbox needs Docker with the {SYSBOX_RUNTIME} runtime installed"
            )
        return NESTED_SYSBOX
    if requested == NESTED_PODMAN and not podman_ok:
        raise SandboxError(
            f"--nested podman runs lease commands as uid {NESTED_PODMAN_UID}, which must own"
            " the lease folders: run the runner as that user (the runner image does)"
        )
    if requested in (NESTED_PODMAN, NESTED_PRIVILEGED):
        return requested
    if has_sysbox and engine == "docker":
        return NESTED_SYSBOX
    return NESTED_PODMAN if podman_ok else ""


def supported_isolations(
    asked: Optional[tuple[str, ...]],
    *,
    lease_image: str,
    engine: str,
    nested: str,
    process_ok: bool,
) -> tuple[str, ...]:
    """What this runner can run lease commands in, its primary first.

    ``asked`` is ``--lease-isolation`` (None for auto); naming one the machine
    cannot run is an error rather than a silent drop.
    """
    can = {
        ISOLATION_CONTAINER: bool(lease_image and engine),
        ISOLATION_NESTED: bool(lease_image and engine and nested),
        ISOLATION_PROCESS: process_ok,
    }
    if asked is None:
        return tuple(i for i in ISOLATIONS if can[i])
    why = {
        ISOLATION_CONTAINER: "--lease-image and docker or podman",
        ISOLATION_NESTED: "--lease-image, docker or podman, and --nested other than off",
        ISOLATION_PROCESS: "--ephemeral or --unisolated-leases",
    }
    for isolation in asked:
        if not can[isolation]:
            raise SandboxError(f"{isolation} lease isolation needs {why[isolation]}")
    return asked


def nested_run_args(engine: str, strategy: str, *, fuse: bool, tun: bool = False) -> list[str]:
    """The ``run`` options for a nested command's container, including its environment.

    ``engine`` is the runner's own (``docker`` or ``podman``), which spells the
    unmasking of ``/proc`` differently.
    """
    state = f"{ENV_NESTED_ROOT}=/workspace/{NESTED_STATE_DIR}"
    if strategy == NESTED_SYSBOX:
        return [
            "--runtime",
            SYSBOX_RUNTIME,
            "--user",
            "0:0",
            "-e",
            f"{ENV_NESTED_ENGINE}=docker",
            "-e",
            state,
        ]
    if strategy == NESTED_PRIVILEGED:
        return ["--privileged", "--user", "0:0", "-e", f"{ENV_NESTED_ENGINE}=docker", "-e", state]
    if strategy == NESTED_PODMAN:
        args = [
            "--security-opt",
            "seccomp=unconfined",
            "--security-opt",
            "apparmor=unconfined",
            "--security-opt",
            "label=disable",
            "--security-opt",
            "unmask=ALL" if engine == "podman" else "systempaths=unconfined",
            "--user",
            NESTED_PODMAN_USER,
            "-e",
            f"{ENV_NESTED_ENGINE}=podman",
            "-e",
            state,
        ]
        if fuse:
            args += ["--device", str(FUSE_DEVICE)]
        else:
            args += ["-e", f"{ENV_NESTED_STORAGE}=vfs"]
        # Without a tap device the nested containers share the lease container's
        # network (kirocrew-nested-run sees no /dev/net/tun and says so).
        if tun:
            args += ["--device", str(TUN_DEVICE)]
        return args
    raise SandboxError("this runner cannot run containers inside a lease's container")
