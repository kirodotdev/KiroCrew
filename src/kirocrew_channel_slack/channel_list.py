"""The public channels this Slack app is in, for Kiro Crew's dashboard only.

One tool, :data:`TOOL`, for the UI audience (``CHANNEL_UI_KEYS``): the channel
host calls it with its UI key (``ChannelHost.ui_call``) when the owner's Bots page
asks which channels a Bot's connection is already in. No bot sees it or can call
it (:class:`~kirocrew_channel_kit.guard.Guard`).

It pages ``users.conversations`` as the backfill does (``socket_feed``), for public
channels only: the app asks for ``channels:read`` and not ``groups:read``, so a
private channel is never listed, and the answer says so (``private_listed``).

On real Slack each listed channel is asked of the policy's ``allowed_channel_ids``
(``PostureGate.conversation_answer``): a channel it refuses is left out, and a gate
that gives no answer fails the read (``server_error``), never a shorter list.

The whole read has one limit, :data:`READ_LIMIT_S`, under the host's own
(``ChannelHost.ui_call``, 30 s). A page starts only while a slowest page (its timeout,
its one connection retry, and that retry's timeout) still ends :data:`FILTER_S` before
the limit, so the policy check has room; Slack's 429 is not waited out. At the limit
the answer holds only channels already checked, with ``complete: false``.

A failure is a reason code (:data:`REASONS`), never Slack's own text or a token, and
never an empty list: an empty ``channels`` means the app is in no public channel, and
a read that found out nothing (the limit came first) is ``timed_out``.
Over the Kiro relay this server holds no Slack token, and the relay refuses the
channel list (its app is shared by many Crews), so the answer there is
``relay_mode``.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry.builtin_handlers import ConnectionErrorRetryHandler
from slack_sdk.web import WebClient

from kirocrew_channel_kit.guard import AUDIENCE, AUDIENCE_UI, Keys, request_headers
from kirocrew_channel_kit.posture import PostureGate

TOOL = "list_joined_channels"
#: ``users.conversations`` page size; Slack's own limit is 1,000, it suggests 200.
PAGE_LIMIT = 200
#: shortcut: stops after this many pages (10,000 channels) and answers
#: ``complete: false``; raise it if an app is ever in more public channels.
MAX_PAGES = 50
#: The whole read, pages and policy check, ends by then: under ``ui_call``'s 30 s.
READ_LIMIT_S = 25.0
#: One page's own timeout.
PAGE_TIMEOUT_S = 4
#: The slowest one page: its timeout, its one connection retry's wait, and the retry's.
PAGE_WORST_S = 2 * PAGE_TIMEOUT_S + 1.0
#: Kept for the policy check after the last page.
FILTER_S = 5.0
#: Slack ``error`` codes that mean the token no longer signs in.
_SIGNED_OUT = frozenset(
    {"invalid_auth", "not_authed", "token_revoked", "token_expired", "account_inactive"}
)
#: Every reason code a failed answer can carry.
REASONS = frozenset(
    {
        "relay_mode",
        "missing_permission",
        "signed_out",
        "rate_limited",
        "slack_error",
        "slack_unreachable",
        "timed_out",
        "server_error",
    }
)


def _reason(exc: SlackApiError) -> str:
    if exc.response.status_code == 429:
        return "rate_limited"
    error = str(exc.response.get("error") or "")
    if error == "missing_scope":
        return "missing_permission"
    if error in _SIGNED_OUT:
        return "signed_out"
    if error == "ratelimited":
        return "rate_limited"
    return "slack_error"


def reader(client: WebClient) -> WebClient:
    """*client*'s Slack and token, with no 429 retry and a short timeout per page."""
    return WebClient(
        token=client.token,
        base_url=client.base_url,
        timeout=PAGE_TIMEOUT_S,
        retry_handlers=[ConnectionErrorRetryHandler(max_retry_count=1)],
    )


def joined_channels(
    client: WebClient, now: Callable[[], float] = time.monotonic, last_start: float | None = None
) -> dict[str, Any]:
    """The public channels the app's bot user is in, or ``{"reason": code}``. Blocking.

    No page starts after *last_start* (by *now*); the list then ends ``complete: false``.
    """
    channels: dict[str, str] = {}
    cursor = None
    complete = False
    if last_start is None:
        last_start = now() + READ_LIMIT_S - FILTER_S - PAGE_WORST_S
    try:
        for _ in range(MAX_PAGES):
            if now() > last_start:
                break
            r = client.users_conversations(
                types="public_channel", exclude_archived=True, limit=PAGE_LIMIT, cursor=cursor
            )
            for conv in r.get("channels") or []:
                if not conv.get("id"):
                    # Unreadable: dropping it would read as "not in that channel".
                    return {"reason": "slack_error"}
                # Slack was asked for public channels; one marked otherwise is left out.
                if conv.get("is_private") or conv.get("is_archived"):
                    continue
                channels[str(conv["id"])] = str(conv.get("name") or "")
            cursor = (r.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                complete = True
                break
    except SlackApiError as exc:
        return {"reason": _reason(exc)}
    except Exception:  # noqa: BLE001 - a timeout, a TLS or connection error
        return {"reason": "slack_unreachable"}
    listed = sorted(channels.items(), key=lambda item: (item[1].casefold(), item[0]))
    return {
        "channels": [{"id": cid, "name": name} for cid, name in listed],
        "complete": complete,
        "private_listed": False,
    }


async def _admitted(
    posture: PostureGate, answer: dict[str, Any], end: float, now: Callable[[], float]
) -> dict[str, Any]:
    """*answer* with only the channels the policy admits, asked until *end* (by *now*).

    A channel not asked by then is left out and the list is not complete; a gate that
    gives no answer fails the read, since "not known" must not read as "refused".
    """
    kept: list[dict[str, str]] = []
    checked = 0
    for channel in answer["channels"]:
        left = end - now()
        if left <= 0:
            break
        asked = False
        verdict: bool | None = None
        with anyio.move_on_after(left):
            # Abandoned at the limit: a gate that hangs cannot hold the read past it.
            verdict = await anyio.to_thread.run_sync(
                posture.conversation_answer, channel["id"], abandon_on_cancel=True
            )
            asked = True
        if not asked:
            break
        if verdict is None:
            return {"reason": "server_error"}
        checked += 1
        if verdict:
            kept.append(channel)
    complete = bool(answer["complete"]) and checked == len(answer["channels"])
    return {**answer, "channels": kept, "complete": complete}


def register(
    mcp: MCPServer[Any],
    keys: Keys,
    client: WebClient,
    relay: bool,
    posture: PostureGate | None,
    now: Callable[[], float] = time.monotonic,
) -> None:
    """Add :data:`TOOL` to *mcp*, for a UI key only. Before ``fill_schemas``.

    *posture* is the policy's gate on real Slack; None asks no channel of it.
    """
    read = reader(client)

    @mcp.tool(
        name=TOOL,
        meta={AUDIENCE: AUDIENCE_UI},
        description="Kiro Crew only: the public channels this Slack app is in.",
    )
    async def list_joined_channels(ctx: Context) -> dict[str, Any]:
        who = keys.lookup(request_headers(ctx))
        if who is None or who[1] != AUDIENCE_UI:
            raise ToolError("this caller is not allowed to use this channel")
        if relay:
            return {"reason": "relay_mode"}
        start = now()
        last_start = start + READ_LIMIT_S - FILTER_S - PAGE_WORST_S
        answer = await anyio.to_thread.run_sync(joined_channels, read, now, last_start)
        if "channels" in answer and posture is not None:
            answer = await _admitted(posture, answer, start + READ_LIMIT_S, now)
        if "channels" in answer and not answer["channels"] and not answer["complete"]:
            # Found out nothing before the limit: not the same as no channel.
            return {"reason": "timed_out"}
        return answer
