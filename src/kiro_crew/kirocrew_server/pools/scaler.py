"""``kirocrew server scaler``: set a platform's runner count from a pool's demand.

It reads ``GET /runner/v1/pools/{id}/scale`` with the pool's scale token
(``pcs_scale_...``) every ``--interval`` seconds and:

* with ``--ecs-cluster`` and ``--ecs-service``, sets that ECS service's desired
  count to ``desired_runners`` through the ``aws`` command line (the credentials
  are the ones that command finds: an instance or task role, a profile), only
  when it changes. ECS removes unprotected tasks first on a scale-in, and a
  runner started with ``--protect ecs`` protects itself while it holds a lease;
* with ``--asg``, sets that EC2 Auto Scaling group's desired capacity the same
  way (``aws autoscaling set-desired-capacity``), and protects from scale-in the
  instances whose runners hold a lease: a runner on the group's instances is
  named for its instance id (``--name i-...``, as the launch template's user
  data does), and the demand names the busy ones (``protected_names``). An
  instance it protected is unprotected once its runner is idle; one protected
  before the scaler restarted keeps its protection until it is busy and idle
  again. An instance whose runner the pool retired after a lease
  (``cleanup.retire_runners``, named in ``retired_names``) is terminated, and
  the group's desired capacity starts a fresh one when demand still wants it;
* otherwise prints each answer as one JSON line, for a platform that reads
  demand some other way.

On EKS no scaler is needed: KEDA's ``metrics-api`` trigger reads the same
endpoint (the Helm chart under ``kirocrew_server/deploy_templates/pool-eks-helm/``).
The runner pool templates there run this scaler on ECS and EC2 from the runner
image, which carries the ``aws`` command line.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import shutil
import sys
from typing import Any, Awaitable, Callable, Optional, Sequence

import aiohttp

from kiro_crew.kirocrew_server import ids

logger = logging.getLogger(__name__)

TOKEN_ENV = "KIROCREW_SERVER_SCALE_TOKEN"
DEFAULT_INTERVAL = 30.0
_TIMEOUT = aiohttp.ClientTimeout(total=20)
#: The wait between two readings.
_pause = asyncio.sleep
EXIT_OK = 0
EXIT_USAGE = 2


class ScalerError(Exception):
    """A setting or answer the scaler cannot work with; the message never holds the token."""


async def read_demand(
    http: aiohttp.ClientSession, server: str, pool_id: str, token: str
) -> dict[str, Any]:
    url = f"{server.rstrip('/')}/runner/v1/pools/{pool_id}/scale"
    async with http.get(
        url, headers={"Authorization": f"Bearer {token}"}, timeout=_TIMEOUT
    ) as resp:
        if resp.status == 401:
            raise ScalerError("the server refused the scale token")
        if resp.status >= 400:
            raise ScalerError(f"the scale endpoint answered {resp.status}")
        body = await resp.json(content_type=None)
    if not isinstance(body, dict) or not isinstance(body.get("desired_runners"), int):
        raise ScalerError("the scale endpoint's answer is malformed")
    return body


async def _aws(*args: str) -> None:
    """Run ``aws <args>``; :class:`ScalerError` with its last error line when it fails."""
    aws = shutil.which("aws")
    if aws is None:
        raise ScalerError("the aws command line is not installed")
    proc = await asyncio.create_subprocess_exec(
        aws,
        *args,
        "--output",
        "json",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _out, err = await proc.communicate()
    if proc.returncode != 0:
        text = err.decode("utf-8", errors="replace").strip().splitlines()
        raise ScalerError(
            f"aws {args[0]} {args[1]} failed: {text[-1] if text else proc.returncode}"
        )


async def set_ecs_count(cluster: str, service: str, count: int) -> None:
    """``aws ecs update-service --desired-count``; :class:`ScalerError` when it fails."""
    await _aws(
        "ecs",
        "update-service",
        "--cluster",
        cluster,
        "--service",
        service,
        "--desired-count",
        str(count),
    )


async def set_asg_capacity(group: str, count: int) -> None:
    """``aws autoscaling set-desired-capacity``; :class:`ScalerError` when it fails.

    ``--honor-cooldown`` is left off: demand already settles over the poll
    interval, and a cooldown would hold a waiting lease for minutes.
    """
    await _aws(
        "autoscaling",
        "set-desired-capacity",
        "--auto-scaling-group-name",
        group,
        "--desired-capacity",
        str(count),
    )


_INSTANCE_ID_RE = re.compile(r"i-[0-9a-f]{8,17}")


async def set_instance_protection(group: str, instances: Sequence[str], protect: bool) -> None:
    """Scale-in protection on or off for ``instances`` of ``group``."""
    if not instances:
        return
    await _aws(
        "autoscaling",
        "set-instance-protection",
        "--auto-scaling-group-name",
        group,
        "--instance-ids",
        *instances,
        "--protected-from-scale-in" if protect else "--no-protected-from-scale-in",
    )


async def terminate_instance(group: str, instance: str) -> None:
    """End ``instance`` and take it out of ``group``'s desired capacity."""
    await _aws(
        "autoscaling",
        "terminate-instance-in-auto-scaling-group",
        "--instance-id",
        instance,
        "--should-decrement-desired-capacity",
    )


def _instances(demand: dict[str, Any], key: str) -> set[str]:
    names = demand.get(key)
    if not isinstance(names, list):
        return set()
    return {n for n in names if isinstance(n, str) and _INSTANCE_ID_RE.fullmatch(n)}


class AsgTarget:
    """An EC2 Auto Scaling group: its capacity, its busy instances' protection, its retired ones."""

    def __init__(self, group: str) -> None:
        self.group = group
        self.protected: set[str] = set()
        #: Retired instances already ended, so each is asked once.
        self.terminated: set[str] = set()

    async def apply(self, demand: dict[str, Any]) -> None:
        busy = _instances(demand, "protected_names")
        retired = _instances(demand, "retired_names")
        self.terminated &= retired
        for instance in sorted(retired - busy - self.terminated):
            # Its runner served a lease and left: the next lease gets a fresh machine.
            try:
                await terminate_instance(self.group, instance)
            except ScalerError as exc:
                logger.warning("could not end retired instance %s: %s", instance, exc)
                continue
            self.terminated.add(instance)
            self.protected.discard(instance)
            logger.info("ended retired instance %s", instance)
        # Protect first, so a lower capacity never takes a busy instance.
        await set_instance_protection(self.group, sorted(busy - self.protected), True)
        self.protected |= busy
        await set_asg_capacity(self.group, int(demand["desired_runners"]))
        idle = sorted(self.protected - busy)
        await set_instance_protection(self.group, idle, False)
        self.protected -= set(idle)


class Scaler:
    def __init__(
        self,
        *,
        server: str,
        pool_id: str,
        token: str,
        apply: Optional[Callable[[int], Awaitable[None]]] = None,
        emit: Callable[[str], None] = print,
        apply_demand: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.server = server
        self.pool_id = pool_id
        self._token = token
        self.apply = apply
        #: Acts on the whole answer every tick (an Auto Scaling group's protection).
        self.apply_demand = apply_demand
        self.emit = emit
        self.applied: Optional[int] = None

    def __repr__(self) -> str:
        return f"Scaler(server={self.server!r}, pool_id={self.pool_id!r})"

    async def tick(self, http: aiohttp.ClientSession) -> int:
        """Read demand once and act on it; the desired runner count."""
        demand = await read_demand(http, self.server, self.pool_id, self._token)
        desired = int(demand["desired_runners"])
        if self.apply_demand is not None:
            await self.apply_demand(demand)
            if desired != self.applied:
                logger.info(
                    "pool %s: desired runners %d (was %s)", self.pool_id, desired, self.applied
                )
                self.applied = desired
        elif self.apply is None:
            self.emit(json.dumps(demand, sort_keys=True))
        elif desired != self.applied:
            await self.apply(desired)
            logger.info("pool %s: desired runners %d (was %s)", self.pool_id, desired, self.applied)
            self.applied = desired
        return desired


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kirocrew server scaler",
        description="Set a platform's runner count from a runner pool's demand.",
    )
    parser.add_argument("--server", required=True, help="the server's public URL")
    parser.add_argument("--pool", required=True, help="the pool's id (p-...)")
    parser.add_argument("--token", default="", help=f"the pool's scale token; or set {TOKEN_ENV}")
    parser.add_argument("--ecs-cluster", default="", help="the ECS cluster of the runner service")
    parser.add_argument("--ecs-service", default="", help="the ECS service that runs the runners")
    parser.add_argument(
        "--asg", default="", help="the EC2 Auto Scaling group whose instances run the runners"
    )
    parser.add_argument(
        "--interval", type=float, default=DEFAULT_INTERVAL, help="seconds between reads"
    )
    parser.add_argument("--once", action="store_true", help="read and act once, then exit")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = args.token or os.environ.get(TOKEN_ENV, "")
    problem = ""
    if not token.startswith(ids.POOL_SCALE_TOKEN_PREFIX):
        problem = f"--token (or {TOKEN_ENV}) must be a pool scale token (pcs_scale_...)"
    elif not ids.POOL_ID_RE.fullmatch(args.pool):
        problem = "--pool must be a pool id (p-...)"
    elif bool(args.ecs_cluster) != bool(args.ecs_service):
        problem = "--ecs-cluster and --ecs-service go together"
    elif args.asg and args.ecs_cluster:
        problem = "--asg and --ecs-service are two platforms: name one"
    elif not 5 <= args.interval <= 3600:
        problem = "--interval is from 5 to 3600 seconds"
    if problem:
        print(f"kirocrew server scaler: {problem}", file=sys.stderr)
        return EXIT_USAGE

    apply: Optional[Callable[[int], Awaitable[None]]] = None
    if args.ecs_cluster:
        cluster, service = args.ecs_cluster, args.ecs_service

        async def apply_ecs(count: int) -> None:
            await set_ecs_count(cluster, service, count)

        apply = apply_ecs
    target = AsgTarget(args.asg) if args.asg else None
    scaler = Scaler(
        server=args.server,
        pool_id=args.pool,
        token=token,
        apply=apply,
        apply_demand=target.apply if target else None,
    )
    return asyncio.run(_serve(scaler, args.interval, args.once))


async def _serve(scaler: Scaler, interval: float, once: bool) -> int:
    async with aiohttp.ClientSession() as http:
        while True:
            try:
                await scaler.tick(http)
            except (ScalerError, aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("pool %s: %s", scaler.pool_id, exc or type(exc).__name__)
                if once:
                    return 1
            if once:
                return EXIT_OK
            await _pause(interval)


__all__ = [
    "AsgTarget",
    "Scaler",
    "ScalerError",
    "main",
    "read_demand",
    "set_asg_capacity",
    "set_ecs_count",
    "set_instance_protection",
    "terminate_instance",
]
