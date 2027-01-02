"""``tabs {action: list|switch|new|close}`` over the tabs the agent opened.

Only a tab in ``ctx.agent_targets()`` (this chat's own tabs and the popups they
opened) is listed, switched to or closed; a tab the person opened, or another
chat's, is never named. The one exception is read-only: ``list`` also names, under
``reporting``, the tabs of the sub-agents that report to this chat
(``ctx.reporting_tabs``), which a ``switch`` or ``close`` still refuses. Closing the tab the browser is on moves it to another of
the chat's tabs, or to a new blank one when none is left. ``ops._tabs`` reaches
this module by a call-time import.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from kiro_crew.browser_harness import ops as _ops

#: How often the rows are read while a tab moves to another page.
_ROW_TRIES = 3


async def _shown(ctx: _ops.OpContext, tab: dict[str, Any]) -> bool:
    url, target = tab.get("url"), tab.get("target_id") or tab.get("targetId")
    return await _ops.landing_passes(ctx, str(url or ""), str(target or ""))


def _target(row: dict[str, Any]) -> str:
    return str(row.get("target_id") or row.get("targetId") or "")


async def _rows(
    ctx: _ops.OpContext, read: Callable[[], Awaitable[Any]], owned: set[str] | None = None
) -> list[dict[str, Any]]:
    """The rows *read* answers, of the tabs in *owned* when given, that may be shown.

    A row's title and address are those of the document that was judged: where the tab moved
    meanwhile the rows are read again, and after the last try that row is left out.
    """

    async def rows() -> list[dict[str, Any]]:
        items = await read()
        return [
            row
            for row in (items if isinstance(items, list) else [])
            if isinstance(row, dict) and (owned is None or _target(row) in owned)
        ]

    async def passes(row: dict[str, Any], document: str) -> bool | None:
        if not await _shown(ctx, row):
            return False
        return True if await ctx.shown_document(_target(row)) == document else None

    listed = await rows()
    verdicts: list[bool | None] = []
    for _ in range(_ROW_TRIES):
        tabs = [_target(row) for row in listed]
        shown = await asyncio.gather(*(ctx.shown_document(tab) for tab in tabs))
        documents = dict(zip(tabs, shown))
        if verdicts or any(shown):
            listed = [row for row in await rows() if _target(row) in documents]
        # One lookup per host at once: each tab's host may cost a resolver timeout.
        verdicts = await asyncio.gather(*(passes(row, documents[_target(row)]) for row in listed))
        if None not in verdicts:
            break
    return [row for row, ok in zip(listed, verdicts) if ok]


async def run(ctx: _ops.OpContext, args: dict[str, Any]) -> dict[str, Any]:
    action = args.get("action", "list")
    owned = set(ctx.agent_targets())
    if action == "list":
        listed = await _rows(ctx, lambda: ctx.helper("list_tabs"), owned)
        mine = [
            {
                "target_id": t.get("target_id") or t.get("targetId"),
                "url": t.get("url"),
                "title": t.get("title"),
            }
            for t in listed
        ]
        answer: dict[str, Any] = {"ok": True, "tabs": mine}
        # The windows of the sub-agents reporting to this chat: shown, never driven.
        reporting = await _rows(ctx, ctx.reporting_tabs) if ctx.reporting_tabs else []
        if reporting:
            answer["reporting"] = reporting
        return answer
    if action == "switch":
        target = args.get("target_id")
        if not isinstance(target, str) or target not in owned:
            return _ops.refusal("not_agent_tab", "only a tab the agent opened can be switched to")
        await _ops._step(ctx, "Switch tab")
        await ctx.helper("switch_tab", target=target)
        return {"ok": True, "target_id": target}
    if action == "new":
        url = args.get("url", "about:blank")
        if not isinstance(url, str) or not url or len(url) > _ops._URL_MAX:
            return _ops.refusal("bad_url", "tabs new needs a `url` string")
        if url != "about:blank" and not url.lower().startswith(("http://", "https://")):
            return _ops.refusal("bad_url", f"refused non-web URL: {url[:80]}")
        refused = None if url == "about:blank" else await _ops.refuse_before_open(ctx, url)
        if refused is not None:
            return refused
        await _ops._step(ctx, f"Open a new tab {url}")
        target = await ctx.helper("new_tab", url=url)
        return {"ok": True, "target_id": target}
    if action == "close":
        target = args.get("target_id")
        if not isinstance(target, str) or target not in owned:
            return _ops.refusal("not_agent_tab", "only a tab the agent opened can be closed")
        await _ops._step(ctx, "Close a tab")
        tab = await ctx.helper("current_tab")
        current = (tab.get("targetId") or tab.get("target_id")) if isinstance(tab, dict) else None
        await ctx.helper("close_tab", target=target)
        if target != current:
            return {"ok": True, "closed": target}
        # The daemon was on the closed tab: move it to another of the agent's tabs,
        # or to a new blank one, so the checks after the op have a page to read.
        left = [t for t in ctx.agent_targets() if t != target]
        if left:
            await ctx.helper("switch_tab", target=left[-1])
            return {"ok": True, "closed": target, "current": left[-1]}
        return {
            "ok": True,
            "closed": target,
            "current": await ctx.helper("new_tab", url="about:blank"),
        }
    return _ops.refusal("bad_action", "tabs action must be one of: list, switch, new, close")
