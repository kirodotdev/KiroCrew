"""Run an agent op with the edition's per-origin sign-in in view.

The interception itself lives in :mod:`kiro_crew.browser_harness.sign_in_guard`,
on the relay's own session of each agent tab, and is on only while the supervisor
says so (:meth:`HarnessSupervisor.active_sign_in_guard`). This wrapper is what an op
adds to it:

- A ``navigate`` names its host to the guard (:meth:`SignInGuard.begin`), and a
  ``tabs new`` the host of the tab it opens (:meth:`SignInGuard.expect_new`), so the
  agent's own request to a sign-in host goes on unsigned and a landing on that host
  may be opened. Once a sign during the navigate lands,
  the same URL is opened again here through ``ops.navigate_to``, so the agent gets a
  judged landing (the URL gate, the commit wait) rather than the aborted first one;
  again after each re-open during which a new host signed, at most
  :data:`REOPENS_MAX` times within the route's sign-in budget.
- Every op, once it ends, waits for a sign in flight on the caller's tab and puts the
  last outcome on the result as ``sign_in: {outcome, reason, provider, host, note}``.
  A renewal the page did by itself between ops shows on the tab's next op.

The ``sign_in`` block never carries a URL: the agent sees the host, a fixed reason code
and a fixed note (or the provider's own short message). A landing the op opens is the
tab's committed URL like any page's, one-time value included (an owner decision).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from typing import Any

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in_guard
from kiro_crew.browser_harness.budgets import SIGN_IN_NAV_S, SIGN_IN_WORST_S
from kiro_crew.browser_harness.op_classes import reads_only

__all__ = ["run_op"]

logger = logging.getLogger(__name__)

#: The most times one agent ``navigate`` opens its page again. Each re-open after the
#: first needs a sign during the one before it for a host not signed before it (a
#: chain of sites: the opened one, the one its page moves to, an API host), so a
#: page that only signs the same hosts again is never re-opened twice.
REOPENS_MAX = 3
#: How long after a re-open's ``navigate_to`` returns a sign the page starts still
#: counts for the next re-open: a console's script asks its API host only once it
#: has run. Inside ``budgets.SIGN_IN_WORST_S``; a navigate that signed nothing never
#: waits for it.
LOAD_GRACE_S = 3.0


async def run_op(
    op: str,
    args: dict[str, Any],
    ctx: harness_ops.OpContext,
    supervisor: Any,
    caller_key: str = "",
) -> dict[str, Any]:
    """``ops.run_op``, with the sign-in guard told about a navigate and read after.

    *caller_key* is the caller's runtime session key, which governance binds on: a
    renewal on the tab later is judged against it."""
    getter = getattr(supervisor, "active_sign_in_guard", None)
    guard = getter() if callable(getter) else None
    if guard is None:
        return await harness_ops.run_op(op, args, ctx)
    target = await _tab(ctx)
    if target:
        guard.note_caller(target, caller_key, ctx.url_allowed, moves=not reads_only(op, args))
    raw = args.get("url")
    # Stripped as ``ops._navigate`` strips it, so the host the guard keeps is the one opened.
    raw_url = raw.strip() if isinstance(raw, str) else raw
    url = raw_url if op == "navigate" and isinstance(raw_url, str) else ""
    if target and url:
        guard.begin(target, url)
    if op == "tabs" and args.get("action") == "new" and isinstance(raw_url, str):
        guard.expect_new(raw_url, caller_key, ctx.url_allowed)
        if target:
            # Harness reuses a blank current tab instead of opening one.
            guard.allow(target, raw_url)
    # A renewal the page did since the last op is reported, but only a sign during
    # this op decides whether its navigate opens the page again.
    earlier = guard.take(target) if target else []
    outcomes: list[dict[str, Any]] = []
    new_tabs: list[str] = []
    started = guard.signs_started(target) if target else 0
    held = False
    try:
        try:
            result = await harness_ops.run_op(op, args, ctx)
        except Exception:
            # The guard holds a bounce while the signer runs, which can outlast the
            # helper's own wait for the page: the navigate is opened again below.
            if not (target and url and guard.signs_started(target) > started):
                raise
            logger.info("browser sign-in: navigate outlasted by a held sign; opening it again")
            result = harness_ops.refusal("nav_timeout", "the page took too long to open")
            held = True
        # The route's budget for the signs and re-opens after the op itself.
        deadline = asyncio.get_running_loop().time() + SIGN_IN_WORST_S
        new_tabs = guard.take_new(caller_key)
        for tab in ([target] if target else []) + new_tabs:
            await guard.settle(tab)
            outcomes += guard.take(tab)
        # Only a sign whose bounce this navigate caused re-runs it; a renewal already in
        # flight before it is reported, not replayed.
        if target and url and (_reruns(outcomes) or held) and isinstance(result, dict):
            result, outcomes = await _reopen(ctx, guard, target, url, outcomes, deadline)
    finally:
        # Also when the op was cut (a takeover): a tab it opened ends with it.
        new_tabs += guard.take_new(caller_key)
        for tab in ([target] if target else []) + new_tabs:
            guard.end(tab)
    block = sign_in_guard.told(earlier + outcomes)
    if block is None or not isinstance(result, dict):
        return result
    return {**result, "sign_in": block}


async def _late_signs(guard: Any, target: str, loaded: float, seen: int, deadline: float) -> None:
    """Wait for the signs a re-opened page starts within :data:`LOAD_GRACE_S` of
    *loaded* (a console that asks its API host for its user once its script runs),
    each bounded by *deadline*, so one that lands then counts for a re-open. *seen*
    is :meth:`SignInGuard.signs_started` at *loaded*: a sign that started while the
    first settle waited is waited for too."""
    loop = asyncio.get_running_loop()
    until = min(loaded + LOAD_GRACE_S, deadline)
    while await guard.next_sign(target, seen, until - loop.time()):
        seen = guard.signs_started(target)
        await guard.settle(target, max(0.0, deadline - loop.time()))


def _signed_key(outcome: dict[str, Any]) -> str:
    """The host a sign signed."""
    return str(outcome.get("host"))


def _reruns(outcomes: list[dict[str, Any]]) -> set[str]:
    """The hosts a sign during the agent's navigate (or its re-open) signed in: each
    re-runs the navigate. A bounce the signer did not sign went on to the sign-in host
    and needs no re-run."""
    return {
        _signed_key(o)
        for o in outcomes
        if o.get("during_navigate") and o.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN
    }


async def _reopen(
    ctx: harness_ops.OpContext,
    guard: Any,
    target: str,
    url: str,
    outcomes: list[dict[str, Any]],
    deadline: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Open *url* again after a sign, and again after each re-open during which a
    host not signed before it signed (a page that moved to another site, an API host
    it named), at most :data:`REOPENS_MAX` times and only while a whole re-open fits
    before *deadline*. A sign the last re-open got is reported ``nav_failed``."""
    loop = asyncio.get_running_loop()
    host = sign_in_guard.host_of(url)
    seen = {_signed_key(o) for o in outcomes if o.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN}
    outcomes = list(outcomes)
    result: dict[str, Any] = {}
    landing = _landing(outcomes)
    for count in range(1, REOPENS_MAX + 1):
        before, held = guard.signs_started(target), False
        try:
            # A sign whose result is in the URL opens that URL once (the guard judged
            # it for this tab); every other re-open opens the URL the agent asked for.
            result = await asyncio.wait_for(
                harness_ops.navigate_to(ctx, landing or url, label=f"Open {host} signed in"),
                SIGN_IN_NAV_S,
            )
        except asyncio.TimeoutError:
            result = harness_ops.refusal("nav_timeout", f"{host} did not open again in time")
        except Exception:
            # As for the op itself: a bounce held for the signer outlasted the
            # helper's wait. Another re-open follows, within the cap and budget.
            if guard.signs_started(target) <= before:
                raise
            result = harness_ops.refusal("nav_timeout", f"{host} did not open again in time")
            held = True
        loaded, started = loop.time(), guard.signs_started(target)
        await guard.settle(target, max(0.0, deadline - loop.time()))
        await _late_signs(guard, target, loaded, started, deadline)
        got = guard.take(target)
        fresh = _reruns(got) - seen
        again = (
            (bool(fresh) or held)
            and count < REOPENS_MAX
            # A re-open the new host's own bounce aborted is the one to run again.
            and deadline - loop.time() >= SIGN_IN_NAV_S
        )
        capped = fresh if count == REOPENS_MAX else set()
        if capped:
            # Hosts only, never a URL: shows whether a site needs more re-opens.
            logger.info(
                "browser sign-in: re-open cap %d reached; %s signed after it",
                REOPENS_MAX,
                ", ".join(sorted(capped)),
            )
        outcomes += got if again else [_not_reopened(o, capped) for o in got]
        if not again:
            break
        seen |= fresh
        landing = _landing(got)
    return result, outcomes


def _landing(outcomes: list[dict[str, Any]]) -> str:
    """The landing of the last sign during the navigate that named one, else ``""``."""
    for o in reversed(outcomes):
        if o.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN and o.get("during_navigate"):
            if o.get("landing"):
                return str(o["landing"])
    return ""


def _not_reopened(outcome: dict[str, Any], capped: Collection[str] = ()) -> dict[str, Any]:
    """A sign that the last re-open bounced for is not followed by another: the op's
    budget is spent (:func:`_reopen`), so the agent is told to open the page itself.
    A new host that signed only after :data:`REOPENS_MAX` re-opens is told as
    ``reopen_cap``, naming that host."""
    if outcome.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN and outcome.get("during_navigate"):
        cap = sign_in_guard.REOPEN_CAP if _signed_key(outcome) in capped else "nav_failed"
        return {**outcome, "reason": outcome.get("reason") or cap}
    return outcome


async def _tab(ctx: harness_ops.OpContext) -> str:
    """The caller's tab target id, or ``""``."""
    try:
        tab = await ctx.helper("current_tab")
    except Exception:  # noqa: BLE001 - no tab means nothing to watch
        return ""
    target = (tab.get("targetId") or tab.get("target_id")) if isinstance(tab, dict) else None
    return target if isinstance(target, str) else ""
