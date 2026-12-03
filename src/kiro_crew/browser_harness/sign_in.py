"""Run an agent op with the edition's per-origin sign-in in view.

The interception itself lives in :mod:`kiro_crew.browser_harness.sign_in_guard`,
on the relay's own session of each agent tab, and is on only while the supervisor
says so (:meth:`HarnessSupervisor.active_sign_in_guard`). This wrapper is what an op
adds to it:

- A ``navigate`` names its host to the guard (:meth:`SignInGuard.begin`), and a
  ``tabs new`` the host of the tab it opens (:meth:`SignInGuard.expect_new`), so a
  redirect to a sign-in host for THAT host may be signed. Once a sign for it lands,
  the same URL is opened again here through ``ops.navigate_to``, so the agent gets a
  judged landing (the URL gate, the commit wait) rather than the aborted first one;
  again after each re-open during which a new host signed, at most
  :data:`REOPENS_MAX` times within the route's sign-in budget.
- Every op, once it ends, waits for a sign in flight on the caller's tab, deletes
  any cookie a sign-in host managed to set (:meth:`SignInGuard.sweep`), and puts the
  last outcome on the result as ``sign_in: {outcome, reason, provider, host, note}``.
  A renewal the page did by itself between ops shows on the tab's next op.
- A sign during the navigate whose provider named a ``landing`` (a one-time
  ``id_token`` or OAuth ``code`` in the URL) has its re-open open that URL instead,
  once, only on the signed origin's host or the host the navigate asked for and
  through the caller's URL gate; the values of its ``id_token``, ``code`` and
  ``state`` parameters are masked in every string of the op's result.

The URL never leaves: the agent sees the host, a fixed reason code and a fixed note
(or the provider's own short message).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from typing import Any
from urllib.parse import unquote_plus, urlsplit

from kiro_crew.browser_harness import ops as harness_ops
from kiro_crew.browser_harness import sign_in_guard
from kiro_crew.browser_harness.budgets import SIGN_IN_NAV_S, SIGN_IN_WORST_S
from kiro_crew.browser_harness.op_classes import READ_ONLY_OPS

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
        guard.note_caller(target, caller_key, ctx.url_allowed, moves=op not in READ_ONLY_OPS)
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
    try:
        result = await harness_ops.run_op(op, args, ctx)
        # The route's budget for the signs and re-opens after the op itself.
        deadline = asyncio.get_running_loop().time() + SIGN_IN_WORST_S
        new_tabs = guard.take_new()
        for tab in ([target] if target else []) + new_tabs:
            await guard.settle(tab)
            outcomes += guard.take(tab)
        # Only a sign whose bounce this navigate caused re-runs it; a renewal already in
        # flight before it is reported, not replayed.
        if target and url and _reruns(outcomes) and isinstance(result, dict):
            result, outcomes = await _reopen(ctx, guard, target, url, outcomes, deadline)
    finally:
        # Also when the op was cut (a takeover): a tab it opened ends with it.
        new_tabs += guard.take_new()
        for tab in ([target] if target else []) + new_tabs:
            guard.end(tab)
    await guard.sweep()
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


def _reruns(outcomes: list[dict[str, Any]]) -> set[str]:
    """The hosts a sign during the agent's navigate (or its re-open) signed in."""
    return {
        str(o.get("host"))
        for o in outcomes
        if o.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN and o.get("during_navigate")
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
    seen = {
        str(o.get("host")) for o in outcomes if o.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN
    }
    outcomes = list(outcomes)
    result: dict[str, Any] = {}
    landing = _take_landing(outcomes)
    secrets: set[str] = set()
    for count in range(1, REOPENS_MAX + 1):
        guard.restart_chain(target)
        to = url
        if landing is not None and await _may_land(ctx, guard, url, *landing):
            to = landing[1]
            secrets |= _one_time_values(to)
        landing = None  # opened once, or never
        try:
            result = await asyncio.wait_for(
                harness_ops.navigate_to(ctx, to, label=f"Open {host} signed in"),
                SIGN_IN_NAV_S,
            )
        except asyncio.TimeoutError:
            result = harness_ops.refusal("nav_timeout", f"{host} did not open again in time")
        result = _masked(result, secrets)
        loaded, started = loop.time(), guard.signs_started(target)
        await guard.settle(target, max(0.0, deadline - loop.time()))
        await _late_signs(guard, target, loaded, started, deadline)
        got = guard.take(target)
        landing = _take_landing(got)
        fresh = _reruns(got) - seen
        again = (
            bool(fresh)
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
    return result, outcomes


#: The URL parameters of a sign-in's one-time result, masked in what the op returns.
ONE_TIME_PARAMS = frozenset({"id_token", "code", "state"})
_MASK = "[masked]"


def _take_landing(outcomes: list[dict[str, Any]]) -> tuple[str, str] | None:
    """``(host, landing)`` of the last sign in *outcomes* that ran during the navigate
    and named a landing; every landing is removed from *outcomes*, so none is kept."""
    found = None
    for outcome in outcomes:
        landing = outcome.pop("landing", None)
        if (
            isinstance(landing, str)
            and outcome.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN
            and outcome.get("during_navigate")
        ):
            found = (str(outcome.get("host")), landing)
    return found


async def _may_land(
    ctx: harness_ops.OpContext, guard: Any, url: str, host: str, landing: str
) -> bool:
    """Whether the re-open may open *landing*: on the signed origin's *host* or the
    host the agent's *url* asked for, never a sign-in host, through the caller's URL
    gate."""
    to = sign_in_guard.host_of(landing)
    return (
        to in {host, sign_in_guard.host_of(url)}
        and to not in getattr(guard, "hosts", ())
        and await harness_ops.url_passes(ctx, landing)
    )


def _one_time_values(url: str) -> set[str]:
    """The values of *url*'s ``id_token``, ``code`` and ``state`` parameters, in its
    query and its fragment, both as written and decoded."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return set()
    out: set[str] = set()
    for section in (parts.query, parts.fragment):
        for pair in section.split("&"):
            name, eq, value = pair.partition("=")
            if eq and value and unquote_plus(name) in ONE_TIME_PARAMS:
                out |= {value, unquote_plus(value)}
    return out


def _masked(value: Any, secrets: Collection[str]) -> Any:
    """*value* with every one of *secrets* in any string it holds replaced by a mask."""
    if not secrets:
        return value
    if isinstance(value, str):
        for secret in sorted(secrets, key=len, reverse=True):
            value = value.replace(secret, _MASK)
        return value
    if isinstance(value, dict):
        return {k: _masked(v, secrets) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_masked(v, secrets) for v in value)
    return value


def _not_reopened(outcome: dict[str, Any], capped: Collection[str] = ()) -> dict[str, Any]:
    """A sign that the last re-open bounced for is not followed by another: the op's
    budget is spent (:func:`_reopen`), so the agent is told to open the page itself.
    A new host that signed only after :data:`REOPENS_MAX` re-opens is told as
    ``reopen_cap``, naming that host."""
    if outcome.get("outcome") == sign_in_guard.OUTCOME_SIGNED_IN and outcome.get("during_navigate"):
        cap = sign_in_guard.REOPEN_CAP if outcome.get("host") in capped else "nav_failed"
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
