"""The ``agents.*`` writes the agent surface makes, on the core's typed client.

:class:`SurfaceClient` extends :class:`~.client.CodeChannelsClient` (the core
keeps only what the core itself calls), so every method here inherits its rules:
nothing is sent that fails local validation, ``ok`` is checked, a write is never
retried, the install-wide refusals reach the shared latch, and anything logged is
redacted. The channel is always the first argument and always the caller's
pinned channel; nothing here chooses one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kiro_crew.slack.code_channels.client import CodeChannelsClient, _error_code, _response_data
from kiro_crew.slack.code_channels.models import (
    MAX_TITLE_CHARS,
    CodeChannelApiError,
    CodeChannelRequestError,
    _check_id,
)

#: ``setView`` / ``setCanvasContent`` content limit, in UTF-8 bytes.
MAX_CONTENT_BYTES = 1_000_000
#: Slack caps a channel at this many runtime commands, across every agent.
MAX_COMMANDS = 10
#: ``conversations.canvases.create`` answers this when the channel has one; a
#: second create can never succeed and is never attempted.
CANVAS_ALREADY_EXISTS = "channel_canvas_already_exists"
#: The session statuses an agent may set. ``closed`` is never sent: a code
#: channel ends with ``agents.conversations.archive``, and ``closed`` would not
#: archive it (code channel lifecycle).
AGENT_STATUSES = frozenset({"processing", "suspended", "active"})
#: ``diff`` is sent by :meth:`~.client.CodeChannelsClient.set_diff_view` (a singleton
#: with no ``view_key``); every other type goes through :meth:`SurfaceClient.set_view`.
VIEW_TYPES = frozenset({"html", "block_kit", "canvas", "pull_request"})
#: Longest ``pr_url`` sent (Slack's documented URL limit elsewhere on the surface).
MAX_PR_URL = 2048


def _check_size(text: str, what: str) -> None:
    if len(text.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise CodeChannelRequestError(f"{what} exceeds {MAX_CONTENT_BYTES} bytes")


#: The error a write gets when the channel policy refuses its channel.
CHANNEL_REFUSED = "channel_not_allowed_by_policy"
#: The error a call gets when the host's outbound profile denies Slack.
OUTBOUND_REFUSED = "outbound_not_permitted"
#: The error a call gets when a Stop of its channel landed after it was admitted.
STOPPED = "stopped_by_person"


class SurfaceClient(CodeChannelsClient):
    """Views, canvas, commands, summary, rename, status and archive."""

    async def _call(
        self,
        method: str,
        body: dict[str, Any],
        *,
        query: bool = False,
        gate: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Every surface call goes through the channel policy first.

        The raw ``agents.*`` API never reaches ``RealSlackClient``'s
        ``require_channel``, so the per-channel ceiling (``allowed_channel_ids``,
        tightest wins) is applied here, at the one seam all surface writes and
        reads share, and every refusal is audited. Fails closed. The host's
        outbound profile is checked at the same seam, so a background publish
        (no tool call or command in front of it) meets it too.
        """
        from kiro_crew.slack.code_channels import surface

        # The outbound check awaits; the channel policy is read after it, with no
        # await between that read and the send, so a withdrawal during the
        # outbound check is still seen.
        if not await surface.outbound_permitted():
            raise CodeChannelApiError(method, OUTBOUND_REFUSED)
        channel = str(body.get("channel_id") or body.get("channel") or "")
        if channel and surface.channel_policy_refusal(
            channel, operation="slack.code_channel.write", caller="slack_code_channel"
        ):
            raise CodeChannelApiError(method, CHANNEL_REFUSED)
        # After the last await, right before the send: work admitted before a
        # Stop of this channel (a tool call, a wrap-up, a command sync) sends
        # nothing more, whichever await the Stop landed in.
        if channel and not surface.commit_if_not_stopped(channel):
            raise CodeChannelApiError(method, STOPPED)
        # The calling site's own fence (activation, a rebind, the board's
        # scope; ``surface.send_fence``), asked here for the same reason.
        refused = surface.send_refusal_now()
        if refused:
            raise CodeChannelApiError(method, STOPPED if refused == "stopped" else refused)
        # A write carrying the board's workers asks its *gate* last of all, in
        # the base ``_call`` right before the raw send (no await between).
        return await super()._call(method, body, query=query, gate=gate)

    async def set_view(
        self,
        channel_id: str,
        *,
        type: str,
        view_key: str,
        name: str = "",
        content: str | None = None,
        blocks: list[dict[str, Any]] | None = None,
        canvas_id: str = "",
        access_level: str = "",
        pr_url: str = "",
    ) -> str:
        """``agents.conversations.setView`` (upsert by ``view_key``); returns the view id.

        A ``pull_request`` view takes only *pr_url*: an https link, which Slack
        checks itself (``invalid_pr_url``).
        """
        _check_id(channel_id, "channel_id")
        _check_id(view_key, "view_key")
        if type not in VIEW_TYPES:
            raise CodeChannelRequestError(f"unknown view type {type!r}")
        body: dict[str, Any] = {"channel_id": channel_id, "type": type, "view_key": view_key}
        if name:
            body["name"] = name
        if type == "html":
            if not content:
                raise CodeChannelRequestError("an html view needs content")
            _check_size(content, "content")
            body["content"] = content
        elif type == "block_kit":
            if not blocks:
                raise CodeChannelRequestError("a block_kit view needs blocks")
            body["blocks"] = list(blocks)
        elif type == "pull_request":
            if (
                not isinstance(pr_url, str)
                or not pr_url.startswith("https://")
                or len(pr_url) > MAX_PR_URL
                or any(c.isspace() for c in pr_url)
            ):
                raise CodeChannelRequestError("a pull_request view needs an https pr_url")
            body["pr_url"] = pr_url
        else:
            _check_id(canvas_id, "canvas_id")
            body["canvas_id"] = canvas_id
            if access_level:
                if access_level != "comment":
                    # The plan loop: people comment, only the agent edits.
                    raise CodeChannelRequestError("a canvas view is comment-only")
                body["access_level"] = access_level
        data = await self._call("agents.conversations.setView", body)
        return str(data.get("view_id") or "")

    async def create_canvas(self, channel_id: str, markdown: str, *, title: str = "") -> str:
        """``conversations.canvases.create``; returns the canvas id (never retried)."""
        _check_id(channel_id, "channel_id")
        _check_size(markdown, "markdown")
        body: dict[str, Any] = {
            "channel_id": channel_id,
            "document_content": {"type": "markdown", "markdown": markdown},
        }
        if title:
            body["title"] = title[:MAX_TITLE_CHARS]
        data = await self._call("conversations.canvases.create", body)
        canvas_id = str(data.get("canvas_id") or "")
        if not canvas_id:
            raise CodeChannelApiError("conversations.canvases.create", "missing_canvas_id")
        return canvas_id

    async def set_canvas_content(
        self, channel_id: str, canvas_id: str, markdown: str
    ) -> int | None:
        """``agents.conversations.setCanvasContent`` (replaces the canvas markdown).

        Returns Slack's ``sections_changed_count`` (0: the markdown was already
        current and nothing was written), or None when the answer has none.
        """
        _check_id(channel_id, "channel_id")
        _check_id(canvas_id, "canvas_id")
        _check_size(markdown, "markdown")
        body = {"channel": channel_id, "canvas_id": canvas_id, "content": markdown}
        data = await self._call("agents.conversations.setCanvasContent", body)
        count = data.get("sections_changed_count")
        return count if isinstance(count, int) and not isinstance(count, bool) else None

    async def get_canvas(self, channel_id: str, canvas_id: str) -> dict[str, Any]:
        """``agents.conversations.getCanvas``: the canvas and its OPEN comment threads.

        Resolved threads are left out (Slack's default). Slack caps the answer at
        the 100 newest threads and 100 newest replies per thread, oldest first.
        """
        _check_id(channel_id, "channel_id")
        _check_id(canvas_id, "canvas_id")
        body = {"channel": channel_id, "canvas_id": canvas_id, "include_resolved": False}
        return await self._call("agents.conversations.getCanvas", body)

    async def set_summary_message(self, channel_id: str, message_ts: str) -> None:
        """Record *message_ts* as the channel's ``code_channel.summary_message``."""
        _check_id(channel_id, "channel_id")
        _check_id(message_ts, "message_ts")
        body = {
            "channel_id": channel_id,
            "code_channel": {"summary_message": {"message_ts": message_ts}},
        }
        await self._call("agents.conversations.setProperties", body)

    async def set_commands(self, channel_id: str, commands: list[dict[str, str]]) -> int:
        """``agents.conversations.setCommands`` (a full replacement of THIS app's set)."""
        _check_id(channel_id, "channel_id")
        if len(commands) > MAX_COMMANDS:
            raise CodeChannelRequestError(f"at most {MAX_COMMANDS} commands")
        names = [c.get("name", "") for c in commands]
        if len(set(names)) != len(names) or not all(names):
            raise CodeChannelRequestError("command names must be present and unique")
        body = {"channel_id": channel_id, "commands": [dict(c) for c in commands]}
        data = await self._call("agents.conversations.setCommands", body)
        count = data.get("command_count")
        return count if isinstance(count, int) else len(commands)

    async def archive(self, channel_id: str, *, summary_message_ts: str) -> None:
        """``agents.conversations.archive`` with the summary Slack keeps afterwards."""
        _check_id(channel_id, "channel_id")
        _check_id(summary_message_ts, "summary_message_ts")
        body = {"channel_id": channel_id, "summary_message_ts": summary_message_ts}
        await self._call("agents.conversations.archive", body)

    async def archived_in_slack(self, channel_id: str) -> bool | None:
        """Whether Slack reports *channel_id* archived (``conversations.info``).

        ``None`` when the answer doesn't say: a missing field is never read as
        "unarchived", since callers act on False (unfence, clear the stamp).
        """
        _check_id(channel_id, "channel_id")
        params = {"channel": channel_id}
        team = self._team_for(channel_id) if self._team_for else ""
        if team:
            params["team_id"] = team
        data = await self._call("conversations.info", params, query=True)
        channel = data.get("channel")
        state = channel.get("is_archived") if isinstance(channel, dict) else None
        return state if isinstance(state, bool) else None

    async def channel_canvas_id(self, channel_id: str) -> str:
        """The channel canvas Slack reports for *channel_id* (``conversations.info``);
        ``""`` when the answer names none."""
        _check_id(channel_id, "channel_id")
        params = {"channel": channel_id}
        team = self._team_for(channel_id) if self._team_for else ""
        if team:
            params["team_id"] = team
        data = await self._call("conversations.info", params, query=True)
        channel = data.get("channel")
        props = channel.get("properties") if isinstance(channel, dict) else None
        canvas = props.get("canvas") if isinstance(props, dict) else None
        file_id = canvas.get("file_id") if isinstance(canvas, dict) else None
        return file_id if isinstance(file_id, str) else ""

    async def canvas_origin(self, canvas_id: str, *, channel_id: str) -> tuple[str, str, float]:
        """Who made canvas *canvas_id* and when (``files.info``): ``(user, bot_id,
        created)``, each empty or 0 when the answer doesn't say."""
        _check_id(canvas_id, "canvas_id")
        # Not through _call: its refusals feed the install-wide latch, and an app
        # without files:read (a trimmed manifest) must lose only this adoption,
        # never code channels. Any refusal here is just "unknown".
        method = "files.info"
        from kiro_crew.slack.code_channels import surface

        if not await surface.outbound_permitted():
            raise CodeChannelApiError(method, OUTBOUND_REFUSED)
        if not surface.commit_if_not_stopped(channel_id):
            raise CodeChannelApiError(method, STOPPED)
        try:
            resp = await self._api_call(method, http_verb="GET", params={"file": canvas_id})
        except Exception as exc:
            raise CodeChannelApiError(method, _error_code(exc) or "transport_error") from None
        data = _response_data(resp)
        if data.get("ok") is not True:
            raise CodeChannelApiError(method, str(data.get("error") or "not_ok"))
        file = data.get("file")
        if not isinstance(file, dict):
            return "", "", 0.0
        user, bot, created = file.get("user"), file.get("bot_id"), file.get("created")
        return (
            user if isinstance(user, str) else "",
            bot if isinstance(bot, str) else "",
            (
                float(created)
                if isinstance(created, (int, float))
                and not isinstance(created, bool)
                and created > 0
                else 0.0
            ),
        )

    async def rename(self, channel_id: str, title: str) -> str:
        """``agents.sessions.rename`` for a code channel (never a ``thread_ts``)."""
        _check_id(channel_id, "channel_id")
        title = title.strip() if isinstance(title, str) else ""
        if not title or len(title) > MAX_TITLE_CHARS:
            raise CodeChannelRequestError(f"title must be 1-{MAX_TITLE_CHARS} characters")
        data = await self._call(
            "agents.sessions.rename", {"channel_id": channel_id, "title": title}
        )
        return str(data.get("title") or title)

    async def set_status(self, channel_id: str, status: str) -> None:
        """``agents.sessions.setStatus`` for a code channel (never a ``thread_ts``)."""
        _check_id(channel_id, "channel_id")
        if status not in AGENT_STATUSES:
            raise CodeChannelRequestError(f"unknown session status {status!r}")
        await self._call("agents.sessions.setStatus", {"channel_id": channel_id, "status": status})
