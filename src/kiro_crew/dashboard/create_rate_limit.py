"""Per-caller rate limiting for the dashboard's *creation* verbs.

The capacity ceilings elsewhere (``MAX_LIVE_SLOTS``, ``MAX_SLOTS_PER_CREATOR``,
``MAX_CHAT_FOLDERS``) bound how much of a resource can exist at once. They do not
bound the RATE, and rate is the property that matters for an auto-approved verb: a
caller whose approval prompt has been waived has nothing throttling a loop, so the
only cost of attempting exhaustion is time.

This is the primary control for that, and it is deliberately the one that needs no
durable state. A lifetime quota has to survive restarts to mean anything -- every
path that rehydrates a session would have to carry its attribution, and there are
27 such call sites -- whereas a window measured in minutes is not meaningfully
resettable: a restart buys the caller one window, not a clean slate. So the guard
that has to hold under adversarial conditions is the one with no persistence
requirement, and the capacity ceilings sit behind it as secondary bounds.

Why this cannot live in the agent's own instructions: the conductor reads untrusted
text by design, and content that can drive it into a creation loop can equally
override a "create at most N per round" line in its skill. Self-restraint is a
convention; this is a control. It is enforced here, for every caller, so it holds
regardless of which agent is calling or what it was told.

Budgets are per (verb, caller) so a folder burst cannot consume a caller's session
budget, and they are sized to leave honest work untouched: a decomposed goal files
one folder and opens on the order of ten sessions in its dispatch round, which fits
inside a single window with headroom. At the session rate, filling
``MAX_LIVE_SLOTS`` from empty takes over two hours of uninterrupted looping, every
step of it visible in the sidebar -- which converts a silent exhaustion into
something a person watching the dashboard sees long before it lands.

Follows ``handlers/auth_refresh.py``'s bucket shape rather than
``notifications.rate_limit.AppRateLimiter``: that limiter never evicts, which is
sound for a bounded set of installed app names but would leak here, where the key
space is session keys that churn for the gateway's lifetime.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on

#: Window both budgets are measured over.
WINDOW_SECS = 300.0

#: Creates allowed per window, per caller, per verb. Sessions get the larger budget
#: because a dispatch round opens one per work item; a goal needs exactly one folder,
#: so that budget only has to absorb retries and a nested tree. A tag vocabulary is
#: a handful of workflow states, so tags share the folder budget: enough to seed
#: a board in one turn, far below what an unattended loop would need to grow
#: ``tags.json`` without bound. Board columns are one per workflow state for the
#: same reason, so they get the same budget.
MAX_SESSION_CREATES_PER_WINDOW = 20
MAX_FOLDER_CREATES_PER_WINDOW = 10
MAX_TAG_CREATES_PER_WINDOW = 10
MAX_TAG_COLUMN_CREATES_PER_WINDOW = 10

#: How often stale buckets are swept, so the map cannot grow without bound across
#: the many distinct session keys a long-lived gateway sees.
_SWEEP_INTERVAL_SECS = 60.0

_lock = threading.Lock()
_buckets: dict[tuple[str, str], deque[float]] = {}
_last_sweep = 0.0

SESSION_CREATE = "session_create"
FOLDER_CREATE = "folder_create"
TAG_CREATE = "tag_create"
TAG_COLUMN_CREATE = "tag_column_create"
#: ``session_generate_title`` spends one titling-model call per admission, so it
#: gets one per window. Its key is the TARGET slot, not the caller: the budget
#: bounds what one session's title can cost, whoever asks.
GENERATE_TITLE = "generate_title"
MAX_TITLE_GENERATIONS_PER_WINDOW = 1
#: An app waking a Bot (``app_bot_wake``), keyed ``"<app>/<bot slug>"``: each wake
#: spends one of the Bot's turns. A proposal, not a measured value: it covers a chat
#: app's bursts, and a Bot woken more often spends its turns on wakes. Confirm before
#: the App SDK's Bot hooks leave preview. The owner's own program has the same number
#: under its own key, which no app name can spell (``crew_api_owner_bot_wake``).
APP_BOT_WAKE = "app_bot_wake"
MAX_APP_BOT_WAKES_PER_WINDOW = 20
#: A pod asking the host for a lent access token or saying one was refused
#: (``handlers/pod_host_sign_in.py``), keyed by the kernel-attested peer pid. A
#: healthy pod engine asks about once per token lifetime (about an hour), so this
#: only bounds a peer that loops. A proposal, not a measured value.
POD_HOST_SIGN_IN_TOKEN = "pod_host_sign_in_token"
POD_HOST_SIGN_IN_REFUSED = "pod_host_sign_in_refused"
MAX_POD_HOST_SIGN_IN_PER_WINDOW = 30
#: Failed exchanges at ``POST /v1/crew/token`` (``crew_api_entry_grants``): one budget
#: keyed by the client id the request named, one by the connection's socket peer. Only a
#: failure is counted, and the route asks only after the secret was wrong, so a correct
#: secret is never refused on a count. Every app behind the proxy shares the peer; a
#: key at its limit counts no more, so one client id adds at most its own limit there.
#: Proposals, not measured: an app that retries a wrong secret is told to wait quickly,
#: and an honest app that asks every five minutes never comes near.
ENTRY_TOKEN_CLIENT_FAILURE = "entry_token_client_failure"
ENTRY_TOKEN_PEER_FAILURE = "entry_token_peer_failure"
MAX_ENTRY_TOKEN_CLIENT_FAILURES_PER_WINDOW = 10
MAX_ENTRY_TOKEN_PEER_FAILURES_PER_WINDOW = 100
#: A webhook connection sending a message (``webhook_delivery``), keyed by the token's
#: id: each message can start a turn. A proposal, not a measured value: one every five
#: seconds covers a burst of events, and a caller stuck in a loop stops there.
WEBHOOK_SEND = "webhook_send"
MAX_WEBHOOK_SENDS_PER_WINDOW = 60
#: The log rows of a connection refused by that budget (or the new-chat one), keyed the
#: same way: one says the caller sends too often, and a loop's next thousand would push
#: every other call out of the short history.
WEBHOOK_LIMITED_ROW = "webhook_limited_row"
MAX_WEBHOOK_LIMITED_ROWS_PER_WINDOW = 1

_BUDGETS = {
    SESSION_CREATE: MAX_SESSION_CREATES_PER_WINDOW,
    FOLDER_CREATE: MAX_FOLDER_CREATES_PER_WINDOW,
    TAG_CREATE: MAX_TAG_CREATES_PER_WINDOW,
    TAG_COLUMN_CREATE: MAX_TAG_COLUMN_CREATES_PER_WINDOW,
    GENERATE_TITLE: MAX_TITLE_GENERATIONS_PER_WINDOW,
    APP_BOT_WAKE: MAX_APP_BOT_WAKES_PER_WINDOW,
    WEBHOOK_SEND: MAX_WEBHOOK_SENDS_PER_WINDOW,
    WEBHOOK_LIMITED_ROW: MAX_WEBHOOK_LIMITED_ROWS_PER_WINDOW,
    POD_HOST_SIGN_IN_TOKEN: MAX_POD_HOST_SIGN_IN_PER_WINDOW,
    POD_HOST_SIGN_IN_REFUSED: MAX_POD_HOST_SIGN_IN_PER_WINDOW,
    ENTRY_TOKEN_CLIENT_FAILURE: MAX_ENTRY_TOKEN_CLIENT_FAILURES_PER_WINDOW,
    ENTRY_TOKEN_PEER_FAILURE: MAX_ENTRY_TOKEN_PEER_FAILURES_PER_WINDOW,
}


def _sweep(now: float, *, force: bool = False) -> None:
    """Drop buckets whose every timestamp has aged out. Caller holds ``_lock``."""
    global _last_sweep
    if not force and now - _last_sweep < _SWEEP_INTERVAL_SECS:
        return
    _last_sweep = now
    cutoff = now - WINDOW_SECS
    stale: list[tuple[str, str]] = []
    for key, bucket in _buckets.items():
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if not bucket:
            stale.append(key)
    for key in stale:
        _buckets.pop(key, None)


def has_create_budget(verb: str, caller_key: str, *, now: float | None = None) -> bool:
    """Whether :func:`allow_create` would admit *caller_key* now. Spends nothing.

    The read-only twin a preview asks, with the same fail-closed answers for an
    unknown verb or an empty key. Two calls racing between this answer and the
    real ``allow_create`` can still see different budgets; the real call stays
    the one that decides.
    """
    budget = _BUDGETS.get(verb)
    if budget is None or not caller_key:
        return False
    if runtime_fabric_on():
        from kiro_crew.dashboard import create_rate_limit_fabric  # noqa: PLC0415 -- on only

        budget = create_rate_limit_fabric.budget(verb, budget)
        if budget == 0 and verb == SESSION_CREATE:  # the owner turned the window off
            return True
    if now is None:
        now = time.monotonic()
    cutoff = now - WINDOW_SECS
    with _lock:
        bucket = _buckets.get((verb, caller_key))
        if bucket is None:
            return True
        return sum(1 for t in bucket if t >= cutoff) < budget


def allow_create(verb: str, caller_key: str, *, now: float | None = None) -> bool:
    """Consume one unit of *caller_key*'s budget for *verb*.

    Returns ``False`` when the caller is over its budget for the current window,
    which the endpoint renders as a 429.

    Fails CLOSED on an unknown verb or an empty caller key. An empty key means the
    request cannot be attributed and therefore cannot be rate-limited at all;
    bucketing those together under one sentinel would still let the whole budget
    through on a key an attacker can trivially blank, so the request is refused
    instead. Every caller this guards resolves its identity strictly before
    reaching here, so this denies no legitimate traffic.
    """
    budget = _BUDGETS.get(verb)
    if budget is None or not caller_key:
        return False
    if runtime_fabric_on():
        from kiro_crew.dashboard import create_rate_limit_fabric  # noqa: PLC0415 -- on only

        budget = create_rate_limit_fabric.budget(verb, budget)
        if budget == 0 and verb == SESSION_CREATE:  # the owner turned the window off
            return True
    if now is None:
        now = time.monotonic()
    cutoff = now - WINDOW_SECS
    key = (verb, caller_key)
    with _lock:
        _sweep(now)
        bucket = _buckets.get(key)
        if bucket is None:
            bucket = deque()
            _buckets[key] = bucket
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= budget:
            return False
        bucket.append(now)
        return True


async def wait_for_create(verb: str, caller_key: str, **kwargs: Any) -> bool:
    """The runtime fabric's waiting create (``create_rate_limit_fabric.wait_for_create``);
    reached only with the switch on (``fabric_session_create.spend_create_rate``); off, False."""
    if not runtime_fabric_on():
        return False
    from kiro_crew.dashboard import create_rate_limit_fabric  # noqa: PLC0415 -- on only

    return await create_rate_limit_fabric.wait_for_create(verb, caller_key, **kwargs)


def reset_for_tests() -> None:
    """Clear all buckets. Test-only: module state would otherwise leak across tests."""
    global _last_sweep
    with _lock:
        _buckets.clear()
        _last_sweep = 0.0
