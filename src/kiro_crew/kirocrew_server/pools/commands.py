"""The ready-to-paste commands the portal shows for adding runners and scaling a pool.

One place builds them, so the static runner's registration, a pool's enrollment
token and its scale token all spell the runner image and the flags the same way:

* :func:`docker_command` runs the runner image (``deploy/kirocrew-server/
  Dockerfile.runner``) on any machine with Docker. ``--privileged`` lets the
  image run Docker in Docker; on a host that refuses it, the image falls back
  to rootless Podman (its entrypoint says which). The same image is the lease
  image, so lease commands and nested containers have Docker and Podman.
* :func:`cli_command` is the same runner for a machine with Kiro Crew installed.
* :func:`scaler_commands` are the scaler for an ECS service and for an EC2 Auto
  Scaling group; EKS reads the scale address with KEDA instead.

The image is :data:`DEFAULT_RUNNER_IMAGE`, or the server's
``KIROCREW_SERVER_RUNNER_IMAGE`` for an organization that builds its own
from that Dockerfile (``FROM`` it with its toolchains).
"""

from __future__ import annotations

import os
import shlex
from typing import Iterable, Mapping, Optional

DEFAULT_RUNNER_IMAGE = "ghcr.io/kirodotdev/kirocrew-runner:stable"
RUNNER_IMAGE_ENV = "KIROCREW_SERVER_RUNNER_IMAGE"
#: The volume that keeps a containerized runner's token across restarts.
RUNNER_VOLUME = "kirocrew-runner"


def runner_image(environ: Optional[Mapping[str, str]] = None) -> str:
    env = os.environ if environ is None else environ
    return env.get(RUNNER_IMAGE_ENV, "").strip() or DEFAULT_RUNNER_IMAGE


def _runner_flags(
    public_url: str,
    token_flag: str,
    token: str,
    *,
    labels: Iterable[str] = (),
    ephemeral: bool = False,
    lease_image: str = "",
) -> list[str]:
    parts = [f"--server {shlex.quote(public_url)}", f"{token_flag} {shlex.quote(token)}"]
    if lease_image:
        parts.append(f"--lease-image {shlex.quote(lease_image)}")
    joined = ",".join(labels)
    if joined:
        parts.append(f"--labels {shlex.quote(joined)}")
    if ephemeral:
        parts.append("--ephemeral")
    return parts


def cli_command(
    public_url: str,
    token_flag: str,
    token: str,
    *,
    labels: Iterable[str] = (),
    ephemeral: bool = False,
    image: Optional[str] = None,
) -> str:
    """``kirocrew server runner ...`` with the runner image as its lease image."""
    flags = _runner_flags(
        public_url,
        token_flag,
        token,
        labels=labels,
        ephemeral=ephemeral,
        lease_image=image or runner_image(),
    )
    return " ".join(["kirocrew server runner", *flags])


def docker_command(
    public_url: str,
    token_flag: str,
    token: str,
    *,
    labels: Iterable[str] = (),
    ephemeral: bool = False,
    image: Optional[str] = None,
) -> str:
    """``docker run`` of the runner image, registering with ``token``."""
    image = image or runner_image()
    flags = _runner_flags(
        public_url, token_flag, token, labels=labels, ephemeral=ephemeral, lease_image=image
    )
    # The runner names itself for its hostname: the machine's own, not the
    # container's id, so the Runners page lists the machine.
    lines = [
        "docker run -d --name kirocrew-runner --restart unless-stopped",
        '--privileged --hostname "$(hostname)"',
        f"-v {RUNNER_VOLUME}:/home/kirocrew",
        shlex.quote(image),
        *flags,
    ]
    return " \\\n  ".join(lines)


def scaler_commands(public_url: str, token: str, pool_id: str) -> dict[str, str]:
    """The scaler for each platform it drives; the platform's names are placeholders."""
    base = (
        f"kirocrew server scaler --server {shlex.quote(public_url)}"
        f" --pool {shlex.quote(pool_id)} --token {shlex.quote(token)}"
    )
    return {
        "ecs": f"{base} --ecs-cluster CLUSTER --ecs-service SERVICE",
        "ec2": f"{base} --asg AUTO_SCALING_GROUP",
    }
