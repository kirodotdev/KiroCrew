"""Credit usage for a ``KIRO_API_KEY`` sign-in on Kiro Crew's own engine.

With ``agent.kas_api_key_sign_in`` the engine signs in with the key and the chats
are billed to the key's seat, so that seat's balance is the one to show. kiro-cli
reads it for a key by calling ``GetUsageLimits`` with the ``TokenType: API_KEY``
header, its own origin and no profile ARN; this module sends the same request
through :mod:`kiro_crew.dashboard.handlers.kiro_usage_api`'s one transport, so
its controls hold here unchanged: the hosts are that module's literals (the ones
a sign-in token already goes to), TLS is verified, no redirect is followed, and
only status codes are logged.

A key names no region, so each control-plane host is asked in turn, as kiro-cli
asks them. Any failure answers no reading, and the caller then shows that Kiro
Crew is running on a key with no balance.
"""

from __future__ import annotations

import asyncio
import logging
import time

from kiro_crew import kiro_cps_hosts
from kiro_crew.agent_sdk import engine_sign_in
from kiro_crew.dashboard.handlers import kiro_usage_api
from kiro_crew.executors import subprocess_executor

logger = logging.getLogger(__name__)

#: The account type kiro-cli's ``whoami`` reports for a key sign-in, so the reading
#: is labelled as kiro-cli's route labels it.
ACCOUNT_TYPE_API_KEY = "ApiKey"


def fetch_usage_limits_with_api_key(key: str) -> kiro_usage_api.UsageResult:
    """Fetch the key seat's credit usage. Synchronous (urllib); never raises.

    The first host that answers with a body decides: a mapped reading, or a 200
    with no usable credit plan (another host would not know the key at all). A
    host that refuses the key, or cannot be reached, hands over to the next one.
    The key is never logged.
    """
    api = kiro_usage_api
    if not key:
        return api.UsageResult(None, api.AUTH_NO_CREDENTIAL)
    deadline = time.monotonic() + api._TOTAL_DEADLINE_SECS
    refused: list[bool] = []
    try:
        # Two regions share one host: ask each host once, in the table's order.
        # A key names no partition, so only the commercial hosts are asked and the key is
        # never tried against GovCloud. A key they all refuse can still chat: its credits
        # are then said to be unavailable.
        commercial = (
            url
            for region, url in api._USAGE_ENDPOINTS.items()
            if not kiro_cps_hosts.is_govcloud(region)
        )
        for endpoint in dict.fromkeys(commercial):
            if time.monotonic() > deadline:
                refused.append(False)
                break
            attempt = api._get_usage(
                key,
                None,
                name_anchor=None,
                endpoint=endpoint,
                want_email=True,
                token_type=api.TOKEN_TYPE_API_KEY,
            )
            if api._email_flag_refused(attempt):
                # The e-mail is an extra, never a condition of the reading.
                attempt = api._get_usage(
                    key,
                    None,
                    name_anchor=None,
                    endpoint=endpoint,
                    token_type=api.TOKEN_TYPE_API_KEY,
                )
            if attempt.result is not None:
                return attempt.result
            refused.append(attempt.unauthorized)
    except Exception as exc:  # noqa: BLE001 - never let an unexpected shape escape
        # Type only: nothing about the request may reach a log.
        logger.debug("Kiro usage API: the read failed unexpectedly (%s)", type(exc).__name__)
        return api.UsageResult(None, api.AUTH_OTHER)
    api._note_api_outcome(False, "the KIRO_API_KEY read failed on every control-plane host")
    # Only when every host asked refused the key: one that could not answer may know it.
    everywhere = bool(refused) and all(refused)
    return api.UsageResult(None, api.AUTH_REJECTED if everywhere else api.AUTH_OTHER)


async def read_key_usage(identity: str) -> kiro_usage_api.UsageResult | None:
    """Kiro's answer for the key whose account key is *identity*, or ``None``.

    *identity* is ``engine_sign_in().identity`` as the caller just read it. The
    sign-in is read again once the API has answered; when it is another one
    (a changed key, a stored sign-in, the setting turned off) the answer
    belongs to no current account, and ``None`` says so. Never raises.
    """
    key = await asyncio.to_thread(engine_sign_in.engine_route_api_key)
    result = await asyncio.get_running_loop().run_in_executor(
        subprocess_executor(), fetch_usage_limits_with_api_key, key
    )
    after = await asyncio.to_thread(engine_sign_in.engine_sign_in, warn=False)
    return result if after.identity == identity else None
