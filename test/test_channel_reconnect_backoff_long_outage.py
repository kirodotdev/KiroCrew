"""A long outage keeps the Discord, Webex and WeCom reconnect loops alive.

Each loop doubles its delay per failed connect up to a ceiling (60 s for
Discord and Webex, 30 s for WeCom), and ``attempt`` grows by one per failed
connect with no bound. An uncapped ``2 ** (attempt - 1)`` is too large for a
float on the 1,025th consecutive failure, and the ``OverflowError`` would end
the reconnect task outside the loop's ``try``, leaving the channel down until a
restart. At the ceiling that is about 17 hours of outage for Discord and Webex
and about 8.5 for WeCom.

The test drives each client's real reconnect loop with its connection step
replaced by one that fails a set number of times and then shuts the client down,
and records the requested sleeps instead of sleeping. It runs at the 1,100
failures the issue names and at a streak many times longer.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from types import ModuleType
from typing import Any, Callable

import pytest
from local_asyncio_helpers import asyncio_with_sleep

from kiro_crew.discord import client as discord_client
from kiro_crew.discord.client import DiscordClient
from kiro_crew.testing.wait import default_timeout
from kiro_crew.webex import client as webex_client
from kiro_crew.wecom import client as wecom_client

#: The failure count the issue names, and a streak many times longer. Both are
#: past the count at which ``2 ** (attempt - 1)`` is too large for a float
#: (``attempt - 1 == max_exp``).
_FAILURE_COUNTS = [1_100, 50_000]
assert min(_FAILURE_COUNTS) > sys.float_info.max_exp + 1

# Each maker returns the client, the module whose ``asyncio`` the loop sleeps
# through, the connect step to replace, the loop, and the range a delay at the
# ceiling falls in (Discord adds up to 1 s of jitter).
_Case = tuple[Any, ModuleType, str, Callable[[Any], Any], float, float]


def _discord() -> _Case:
    client = DiscordClient(token="t", proxy="")
    return client, discord_client, "_run_connection", lambda c: c._gateway_loop(), 60.0, 61.0


def _webex() -> _Case:
    client = webex_client.WebexClient(token="t", proxy="")
    return client, webex_client, "_connect_and_serve", lambda c: c._run_loop(), 60.0, 60.0


def _wecom() -> _Case:
    client = wecom_client.WeComClient(
        wecom_bot_id="b", secret="s", ws_url="wss://example.invalid", proxy=""
    )
    return client, wecom_client, "_connect_and_serve", lambda c: c._run_loop(), 30.0, 30.0


@pytest.mark.parametrize("failures", _FAILURE_COUNTS)
@pytest.mark.parametrize("make", [_discord, _webex, _wecom], ids=["discord", "webex", "wecom"])
def test_a_long_outage_keeps_reconnecting(
    make: Any, failures: int, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # One warning per failed connect: keep the long streak's records out of memory.
    caplog.set_level(logging.ERROR)
    client, loop_module, connect_name, run_loop, ceiling_low, ceiling_high = make()
    calls = 0

    async def _connect() -> None:
        nonlocal calls
        calls += 1
        if calls <= failures:
            raise OSError("network is unreachable")
        # The network is back: the connect succeeds, and the client is then
        # shut down so the loop returns.
        client._closed = True

    monkeypatch.setattr(client, connect_name, _connect)
    delays: list[float] = []
    real_sleep = asyncio.sleep

    async def _record_sleep(delay: float, *a: Any, **k: Any) -> None:
        delays.append(delay)
        # Yield to the event loop so the bounded wait below still fires if the
        # loop never ends.
        await real_sleep(0)

    monkeypatch.setattr(loop_module, "asyncio", asyncio_with_sleep(_record_sleep))

    async def _main() -> BaseException | None:
        task = asyncio.ensure_future(run_loop(client))
        done, _ = await asyncio.wait({task}, timeout=default_timeout())
        assert done, "the reconnect loop neither finished nor failed"
        return task.exception()

    error = asyncio.run(_main())

    assert error is None, f"the reconnect loop ended with {error!r} after {calls} connects"
    assert calls == failures + 1
    assert len(delays) == failures
    assert max(delays) <= ceiling_high
    assert min(delays[-10:]) >= ceiling_low
