"""Kiro Crew Server: the runners part.

Registered runners hold runner pool leases (:mod:`.runners`, agent
:mod:`.runner_agent`): the server runs no Kiro, and provisions compute only
for a pool an admin pointed at a cloud sandbox provider (:mod:`..pools.cloud_runners`). This installs the runner API and the pools' services (leases, snapshots,
transfers, metrics). Contract: ``docs/system-specs/modules/kirocrew-server.md``
section 4.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.kirocrew_server import folders
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.pools import api as pools_api
from kiro_crew.kirocrew_server.pools.cloud_runners import EXTRA_KEY as CLOUD_KEY
from kiro_crew.kirocrew_server.pools.cloud_runners import CloudRunners
from kiro_crew.kirocrew_server.pools.leases import LeaseService
from kiro_crew.kirocrew_server.pools.metrics import MetricsExport
from kiro_crew.kirocrew_server.pools.runner_routes import PoolRunnerApi
from kiro_crew.kirocrew_server.pools.session_channel import SessionChannel, owner_only
from kiro_crew.kirocrew_server.pools.snapshots import SnapshotRunnerApi
from kiro_crew.kirocrew_server.pools.transfers import TransferRunnerApi
from kiro_crew.kirocrew_server.sandboxes.runners import RunnerApi, RunnerQueue

#: Where the lease service lives in ``ctx.extras``, for the pools API.
LEASES_KEY = pools_api.LEASES_KEY


def install(app: web.Application, ctx: ServerContext) -> None:
    """Register the runner API and run the lease service."""
    queue = RunnerQueue()
    leases = LeaseService(ctx, queue)
    ctx.extras[LEASES_KEY] = leases
    # The live link into a workspace lease: the session channel to the agents its
    # runner hosts. A shared folder's lease
    # admits everyone the folder is shared with (``folders.admit_for``).
    leases.sessions = SessionChannel(ctx, leases, admit=folders.admit_for(ctx, owner_only))
    leases.sessions.install(app)
    RunnerApi(ctx, queue, leases).install(app)
    PoolRunnerApi(ctx, leases.wake).install(app)
    SnapshotRunnerApi(ctx).install(app)
    TransferRunnerApi(ctx).install(app)
    MetricsExport(ctx).install(app)
    # Pools an admin pointed at a cloud sandbox provider get their runners from it.
    cloud_runners = CloudRunners(ctx, leases)
    ctx.extras[CLOUD_KEY] = cloud_runners

    async def on_startup(_app: web.Application) -> None:
        leases.begin()
        cloud_runners.begin()

    async def on_cleanup(_app: web.Application) -> None:
        await leases.sessions.wakes.close()
        await leases.sessions.models.close()
        await cloud_runners.close()
        await leases.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
