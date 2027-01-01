"""The off-loop reads behind each channel's ``GET /api/<channel>/config``.

The Messaging Channels page sends ten of these at once and repeats them every
30 seconds. A browser keeps six connections to the gateway, so reads that hang
also hold back every other request the page sends, a chat message included. They
run on :func:`kiro_crew.executors.channel_settings_executor`, so neither a slow
config disk (which would stop the event loop) nor a full default executor can
hold them.
"""

from __future__ import annotations

import asyncio
import contextvars
import functools
from typing import TYPE_CHECKING, Callable, TypeVar

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

_T = TypeVar("_T")


async def run_channel_read(fn: Callable[[], _T]) -> _T:
    """Run the blocking read *fn* on the channel settings pool, as ``to_thread`` would."""
    from kiro_crew.executors import channel_settings_pool_off_loop

    call = functools.partial(contextvars.copy_context().run, fn)
    pool = await channel_settings_pool_off_loop()
    return await asyncio.get_running_loop().run_in_executor(pool, call)


def _config_and_credentials() -> tuple[KiroCrewConfig, dict[str, str]]:
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    # A secret:// reference is read and decrypted from the vault here.
    # propagate=False: a post-boot dashboard read must not re-seed os.environ,
    # or a worker-thread setdefault could restore a credential the live watcher
    # just popped. Boot owns the one propagation.
    return cfg, cfg.load_credentials(propagate=False)


async def load_channel_config() -> tuple[KiroCrewConfig, dict[str, str]]:
    """The config and its credentials, read together off the event loop."""
    return await run_channel_read(_config_and_credentials)
