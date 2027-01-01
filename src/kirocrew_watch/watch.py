"""The event types ``kirocrew-watch`` offers and how one ``events/poll`` is answered.

No MCP here: :class:`Watch` takes the request's ``name``, ``arguments`` and
``cursor`` and returns the SEP-3415 poll result, or raises :class:`WatchError`
with the JSON-RPC error to send. The read itself is the injected probe, which in
the server is the monitor providers (:mod:`kirocrew_watch.providers`).

**The cursor is the last value seen.** It is a small signed-by-nobody JSON object
(base64url) holding the subscription's key, the count of facts changes sent so
far, the pull request's last facts fingerprint and each extra's last state. So the server
stores nothing: a client that polls with the cursor it got sees each change once,
and a client that polls again with an older cursor (it restarted before saving
the newer one) gets the same occurrences again, with the same ``eventId``. A
cursor is the client's own data; a forged one can only change what that client
is told.

**A null cursor replays nothing.** A subject that already ended when the
subscription began is the error :data:`ALREADY_ENDED`, never an event. The one
opt-in is ``pull_request.changed``'s ``start: "current"``: its first poll reads the
subject as against a cursor that has seen nothing, so it sends the current state as
one change (the end, for a pull request already over, which finishes the
subscription) with the cursor of that same read. That is the state now, not a
replay of what came before it. Each
occurrence's ``timestamp`` is the provider's merged, closed or completed time,
and the time it was seen only for a facts change, which the provider gives no
time for. ``maxAgeMs`` passes over an older occurrence, moving the cursor and
setting ``truncated``.

**A failed read is never "no change".** Any subject the provider could not read,
a rate limit or a cooldown included, fails the whole poll with
:data:`PROVIDER_ERROR` and its kind, and the client keeps its cursor. An empty
``events`` list means every subject was read and none changed. The one exception is
an ``also_wake_on`` extra of a subscription that set ``max_extra_read_errors``: its
failed read counts in the cursor (``e``) instead, and at that count the extra is
retired with one ``unreadable`` event, as ``monitoring.also_wake`` retires it.

**Nothing here decides whether a change is worth a wake.** Every new fingerprint
is an occurrence; the provider's own classification rides along as data.

**A ``pull_request.changed`` event carries the typed observation** (``observation``,
:mod:`kiro_crew.monitoring.observation_wire`), so a receiver can run the monitor's own
decision on it. The parts a previous reading decides (the head change, the
``checks_settled`` and ``person_comment`` edges, the settled latch and its
fingerprint) are worked out per subscription against a small previous view the
cursor keeps (``p``, ``monitoring.pull_request.previous_reading_view``), so one read
shared by many subscriptions gives each its own answer. The view moves on every
whole read and never on a failed one.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from kiro_crew.monitoring.github_provider_errors import is_unattempted_probe
from kiro_crew.monitoring.github_workflow_run import parse_github_workflow_run_target
from kiro_crew.monitoring.models import (
    DEFAULT_MONITOR_CADENCE_SECS,
    MAX_MONITOR_ALSO_WAKE_ON,
    MAX_MONITOR_CADENCE_SECS,
    MAX_MONITOR_PROVIDER_ERRORS,
    MIN_MONITOR_CADENCE_SECS,
    PULL_REQUEST_CHECK_FIELDS,
    MonitorObservationStatus,
    MonitorProbeResult,
    ProviderErrorKind,
    _public_pull_request_observation,
    resolve_probe_result,
)
from kiro_crew.monitoring.observation_wire import observation_payload
from kiro_crew.monitoring.pull_request import (
    PullRequestProbeResult,
    previous_reading,
    previous_reading_view,
    with_previous_reading,
)
from kiro_crew.monitoring.registry import GITHUB_WORKFLOW_RUN

PR_CHANGED = "pull_request.changed"
PR_ENDED = "pull_request.ended"
RUN_COMPLETED = "workflow_run.completed"
#: The one value of ``pull_request.changed``'s ``start``.
START_CURRENT = "current"

#: JSON-RPC error codes. The SEP-3415 names are the spec's; ``PROVIDER_ERROR``
#: sits in the range JSON-RPC leaves to implementations (-32000 to -32019).
INVALID_PARAMS = -32602
NOT_FOUND = -32023
UNSUPPORTED = -32026
PROVIDER_ERROR = -32000
#: The first poll found the subject already over (``data.reason: "already_ended"``).
ALREADY_ENDED = -32001
FORBIDDEN = -32024

#: Lifecycle states that end a pull request.
_ENDED_STATES = frozenset({"merged", "closed"})
#: The most failed check names an occurrence lists; the counts are always whole.
MAX_FAILED_CHECK_NAMES = 20
#: What ``canonical_pull_request_facts`` puts last in ``unknown`` when it cut a bucket.
_CHECKS_CUT_MARKER = "checks:incomplete"
#: Version 2 carries the last lifecycle (``s``) and last read time (``t``). A cursor
#: of any other version, 1 included, resets to now with ``truncated``.
_CURSOR_VERSION = 2
#: SEP-3415 clients store a cursor of at most 4,096 characters (RFC section 4.4).
_CURSOR_MAX_CHARS = 4096

#: Reads one kind's subjects, keyed by the subject string as passed.
Probe = Callable[[str, tuple[str, ...]], Awaitable[Mapping[str, MonitorProbeResult]]]


class WatchError(Exception):
    """A JSON-RPC error answer to one request."""

    def __init__(self, code: int, message: str, data: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = dict(data) if data is not None else None


def _invalid(message: str) -> WatchError:
    return WatchError(INVALID_PARAMS, message)


_INTERVAL_SCHEMA = {
    "type": "integer",
    "minimum": MIN_MONITOR_CADENCE_SECS,
    "maximum": MAX_MONITOR_CADENCE_SECS,
    "default": DEFAULT_MONITOR_CADENCE_SECS,
    "description": "Seconds between two reads; the server answers it as nextPollMs.",
}
_PR_URL_SCHEMA = {
    "type": "string",
    "description": "A GitHub, GitLab, Azure DevOps or Bitbucket pull request URL "
    "(a GitLab host must be listed in dashboard.gitlab_hosts).",
}

_OBSERVATION_SCHEMA = {
    "type": "object",
    "description": "The watched pull request's typed observation, without its text: "
    "what the monitor's decision reads. Only on a change of the watched pull request "
    "(change facts). A list with conditions_complete false was cut to its size limit "
    "and says nothing about the conditions it lacks.",
    "properties": {
        "fingerprint": {"type": "string"},
        "status": {"type": "string"},
        "reason_code": {"type": "string"},
        "head_changed": {"type": "boolean"},
        "in_flight": {"type": "boolean"},
        "conditions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "severity": {"type": "string"},
                    "resets_on": {"type": "string"},
                },
            },
        },
        "conditions_complete": {"type": "boolean"},
    },
}

EVENT_TYPES: tuple[dict[str, Any], ...] = (
    {
        "name": PR_CHANGED,
        "description": "Fires each time the pull request's checks, reviews, mergeability or "
        "state change, and once for each also_wake_on pull request when it is merged or "
        "closed, or (with max_extra_read_errors) retired as unreadable. Starts from now: the first poll (cursor null) reads the pull requests and "
        "returns no events, or error -32001 (data.reason already_ended, with the subject and "
        'its state) when one of them is already merged or closed. With start "current" '
        "(an explicit opt-in, not a replay: nothing before it is sent) the first poll "
        "instead returns one change carrying the current observation, and the cursor of "
        "that same read; for a pull request already merged or closed that change is its "
        "end and the subscription is finished. timestamp is when the "
        "change was seen, since the provider gives no time for a check or review moving; for "
        "a merge or close it is the provider's merged or closed time (Bitbucket gives none, "
        "so it is the time seen).",
        "delivery": ["poll"],
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": _PR_URL_SCHEMA,
                "also_wake_on": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": MAX_MONITOR_ALSO_WAKE_ON,
                    "description": "Up to 3 more GitHub pull requests; each fires once when "
                    "merged or closed. Only with a GitHub url.",
                },
                "max_extra_read_errors": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_MONITOR_PROVIDER_ERRORS,
                    "description": "Failed reads in a row after which an also_wake_on pull "
                    "request is retired: it fires once with state unreadable and is not read "
                    "again. Until then its failed read does not fail the poll; a good read "
                    "resets the count, and a rate-limited or skipped read moves nothing. "
                    "Without it, any failed read of an extra fails the poll.",
                },
                "start": {
                    "type": "string",
                    "enum": [START_CURRENT],
                    "description": "current: the first poll (cursor null, or a cursor "
                    "reset) sends the pull request's current state as one change, whatever "
                    "maxAgeMs, with each also_wake_on pull request already merged or closed "
                    "(or retired as unreadable) as on any later poll. Without it the first "
                    "poll sends nothing.",
                },
                "interval_secs": _INTERVAL_SCHEMA,
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        "payloadSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "kind": {"type": "string"},
                "change": {"type": "string", "enum": ["facts", "ended"]},
                "state": {"type": "string"},
                "watching": {"type": "string"},
                "status": {"type": "string"},
                "reason_code": {"type": "string"},
                "fingerprint": {"type": "string"},
                "previous_fingerprint": {"type": "string"},
                "facts": {"type": "object"},
                "observation": _OBSERVATION_SCHEMA,
            },
        },
    },
    {
        "name": PR_ENDED,
        "description": "Fires once when the pull request is merged or closed. timestamp is "
        "the provider's merged or closed time (Bitbucket gives none, so it is the time "
        "seen). The first poll (cursor null) returns no events, or error -32001 "
        "(data.reason already_ended, with the subject and its state) when the pull request "
        "is already merged or closed.",
        "delivery": ["poll"],
        "inputSchema": {
            "type": "object",
            "properties": {"url": _PR_URL_SCHEMA, "interval_secs": _INTERVAL_SCHEMA},
            "required": ["url"],
            "additionalProperties": False,
        },
        "payloadSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "kind": {"type": "string"},
                "state": {"type": "string", "enum": sorted(_ENDED_STATES)},
                "facts": {"type": "object"},
            },
        },
    },
    {
        "name": RUN_COMPLETED,
        "description": "Fires once when the GitHub Actions workflow run completes, whatever "
        "its conclusion. timestamp is the run's last update, which for a completed run is "
        "when it completed. The first poll (cursor null) returns no events, or error -32001 "
        "(data.reason already_ended, state completed, with its conclusion) when the run has "
        "already completed.",
        "delivery": ["poll"],
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "https://github.com/<owner>/<repo>/actions/runs/<id>",
                },
                "interval_secs": _INTERVAL_SCHEMA,
            },
            "required": ["url"],
            "additionalProperties": False,
        },
        "payloadSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "kind": {"type": "string"},
                "status": {"type": "string"},
                "conclusion": {"type": "string"},
                "workflow_name": {"type": "string"},
                "event": {"type": "string"},
                "head_revision": {"type": "string"},
                "reason_code": {"type": "string"},
            },
        },
    },
)
_EVENT_NAMES = frozenset(e["name"] for e in EVENT_TYPES)


@dataclass(frozen=True)
class Subscription:
    """One poll's validated ``name`` and ``arguments``."""

    name: str
    kind: str
    target: str
    extras: tuple[str, ...]
    interval_secs: int
    #: Failed reads in a row that retire an extra; None fails the poll on the first.
    #: Like the interval, not part of the key: the counts in the cursor stay valid.
    max_extra_read_errors: int | None = None
    #: ``"current"``: a first poll (or a reset) sends the current observation instead
    #: of nothing. Not part of the key: it decides only where a subscription with no
    #: cursor begins, so a cursor stays valid with it set or not.
    start: str | None = None

    @property
    def key(self) -> str:
        """What the cursor is bound to. The interval is left out: changing how often
        a subscription is read is not a new subscription."""
        raw = json.dumps([self.name, self.kind, self.target, sorted(self.extras)])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _now_iso(now: float) -> str:
    """*now* as UTC ISO 8601, its fraction kept, in ``provider_timestamp``'s form."""
    return datetime.fromtimestamp(now, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _encode_cursor(state: Mapping[str, Any]) -> str:
    raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> dict[str, Any]:
    """The state in *cursor*, or :class:`WatchError` for text no version of this server
    could have made. A cursor of another format version decodes to ``{"v": <it>}``
    plus an empty key, which the caller answers with a reset to now."""
    bad = _invalid("cursor is not one this server returned")
    if len(cursor) > _CURSOR_MAX_CHARS:
        raise bad
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        state = json.loads(raw)
    except (binascii.Error, ValueError):
        raise bad from None
    version = state.get("v") if isinstance(state, dict) else None
    if isinstance(version, bool) or not isinstance(version, int):
        raise bad
    if version != _CURSOR_VERSION:
        # This server's cursor in another format: the caller resets it to now.
        return {"v": version, "k": ""}
    seq = state.get("n")
    if (
        not isinstance(state.get("k"), str)
        or isinstance(seq, bool)
        or not isinstance(seq, int)
        or seq < 0
        or not isinstance(state.get("f", ""), str)
        or not isinstance(state.get("x", {}), dict)
        or not isinstance(state.get("e", {}), dict)
        or state.get("d", 0) not in (0, 1)
        or not isinstance(state.get("s", ""), str)
        or not isinstance(state.get("q", ""), str)
        or not isinstance(state.get("p", {}), dict)
        or isinstance(state.get("t", 0), bool)
        or not isinstance(state.get("t", 0), (int, float))
    ):
        raise bad
    return state


class Watch:
    """Answers ``events/list`` and ``events/poll`` for the event types above."""

    def __init__(
        self,
        probe: Probe,
        *,
        gitlab_hosts: Callable[[], Sequence[str]] = tuple,
        retry_at: Callable[[str, float], float | None] = lambda kind, now: None,
        clock: Callable[[], float] = time.time,
        share_reads: bool = False,
    ) -> None:
        self._probe = probe
        self._gitlab_hosts = gitlab_hosts
        self._retry_at = retry_at
        self._clock = clock
        #: Whether *probe* takes a third argument, the subscription's interval, and may
        #: answer from a read younger than it (``providers.ProviderProbe``).
        self._share_reads = share_reads

    @staticmethod
    def list_events() -> dict[str, Any]:
        return {"events": json.loads(json.dumps(EVENT_TYPES))}

    # -- arguments ----------------------------------------------------------

    def subscription(
        self, name: object, arguments: object, gitlab_hosts: Sequence[str] = ()
    ) -> Subscription:
        """Validate one poll's name and arguments, or raise :class:`WatchError`."""
        if not isinstance(name, str) or name not in _EVENT_NAMES:
            raise WatchError(NOT_FOUND, f"no event {name!r}", {"kind": "event"})
        args = arguments if arguments is not None else {}
        if not isinstance(args, dict):
            raise _invalid("arguments must be an object")
        allowed = {"url", "interval_secs"} | (
            {"also_wake_on", "max_extra_read_errors", "start"} if name == PR_CHANGED else set()
        )
        unknown = sorted(set(args) - allowed)
        if unknown:
            raise _invalid(f"unknown argument(s): {', '.join(unknown)}")
        url = args.get("url")
        if not isinstance(url, str) or not url:
            raise _invalid("url is required")
        interval = args.get("interval_secs", DEFAULT_MONITOR_CADENCE_SECS)
        if (
            isinstance(interval, bool)
            or not isinstance(interval, int)
            or not MIN_MONITOR_CADENCE_SECS <= interval <= MAX_MONITOR_CADENCE_SECS
        ):
            raise _invalid(
                f"interval_secs must be an integer from {MIN_MONITOR_CADENCE_SECS} "
                f"to {MAX_MONITOR_CADENCE_SECS}"
            )
        if name == RUN_COMPLETED:
            try:
                run = parse_github_workflow_run_target(url)
            except ValueError as exc:
                raise _invalid(str(exc)) from None
            return Subscription(name, GITHUB_WORKFLOW_RUN, run.url, (), interval)
        kind, target = self._pull_request(url, tuple(gitlab_hosts))
        extras: tuple[str, ...] = ()
        raw_extras = args.get("also_wake_on", [])
        if not isinstance(raw_extras, list) or not all(isinstance(e, str) for e in raw_extras):
            raise _invalid("also_wake_on must be a list of pull request URLs")
        if len(raw_extras) > MAX_MONITOR_ALSO_WAKE_ON:
            # Counted as sent, before repeats are dropped: the advertised schema's
            # ``maxItems`` is what a schema-checking client already enforced.
            raise _invalid(f"also_wake_on names at most {MAX_MONITOR_ALSO_WAKE_ON} pull requests")
        if raw_extras:
            from kiro_crew.monitoring.also_wake import normalize_also_wake_on

            try:
                extras = tuple(normalize_also_wake_on(kind, target, raw_extras))
            except ValueError as exc:
                raise _invalid(str(exc)) from None
        max_errors: int | None = None
        if "max_extra_read_errors" in args:
            # Only an omitted key means "fail the poll"; a null is not a count.
            max_errors = _json_integer(args["max_extra_read_errors"])
            if max_errors is None or not 1 <= max_errors <= MAX_MONITOR_PROVIDER_ERRORS:
                raise _invalid(
                    "max_extra_read_errors must be an integer from 1 to "
                    f"{MAX_MONITOR_PROVIDER_ERRORS}"
                )
        start = args.get("start")
        if "start" in args and start != START_CURRENT:
            raise _invalid(f'start must be "{START_CURRENT}"')
        return Subscription(name, kind, target, extras, interval, max_errors, start)

    @staticmethod
    def _pull_request(url: str, hosts: tuple[str, ...]) -> tuple[str, str]:
        from kiro_crew.monitoring.registry import PULL_REQUEST_MONITOR_KINDS
        from kiro_crew.monitoring.targets import (
            GitLabHostNotAllowed,
            infer_pull_request_kind,
            normalize_pull_request_target,
        )

        try:
            kind = infer_pull_request_kind(url, gitlab_hosts=hosts)
            target = normalize_pull_request_target(kind, url, gitlab_hosts=hosts)
        except GitLabHostNotAllowed:
            # The owner has not allowed this GitLab host (``dashboard.gitlab_hosts``),
            # or took it off: access, not a malformed argument, so it is Forbidden, the
            # signal that ends a poll subscription.
            raise WatchError(
                FORBIDDEN,
                "this GitLab host is not in dashboard.gitlab_hosts",
                {"kind": "authorization", "reason": "host_not_allowlisted", "subject": url},
            ) from None
        except ValueError as exc:
            raise _invalid(str(exc)) from None
        if kind not in PULL_REQUEST_MONITOR_KINDS:
            # A kind an edition contributes is registered in the gateway at boot,
            # never in this process, so it has no provider here.
            raise WatchError(
                UNSUPPORTED,
                f"{kind} pull requests are not watched by this server",
                {"feature": "kind", "value": kind},
            )
        return kind, target

    # -- poll ---------------------------------------------------------------

    async def poll(
        self,
        name: object,
        arguments: object,
        cursor: object,
        max_events: object = None,
        max_age_ms: object = None,
    ) -> dict[str, Any]:
        """One SEP-3415 ``events/poll`` result for *name* and *arguments*."""
        hosts: tuple[str, ...] = ()
        if name in (PR_CHANGED, PR_ENDED):
            # A config file read, kept off the event loop so a slow disk never holds
            # another request's answer.
            hosts = tuple(await asyncio.to_thread(self._gitlab_hosts))
        sub = self.subscription(name, arguments, hosts)
        if cursor is not None and not isinstance(cursor, str):
            raise _invalid("cursor must be a string or null")
        limit: int | None = None
        if max_events is not None:
            events_cap = _json_integer(max_events)
            if events_cap is None or events_cap < 1:
                raise _invalid("maxEvents must be a positive integer")
            limit = events_cap
        max_age: float | None = None
        if max_age_ms is not None:
            age_ms = _json_integer(max_age_ms)
            if age_ms is None or age_ms < 0:
                raise _invalid("maxAgeMs must be a non-negative integer")
            max_age = age_ms / 1000
        # Only null starts from now; any string, the empty one too, must be ours.
        state = _decode_cursor(cursor) if cursor is not None else None
        reset = False
        if state is not None and (state.get("v") != _CURSOR_VERSION or state["k"] != sub.key):
            # A cursor this server made in another format, or for another
            # subscription: start again from now and say so, as SEP-3415 asks of a
            # server that cannot serve from a cursor ("Gaps and truncated").
            state, reset = None, True
        if state is not None and state.get("d") == 1:
            # Already ended or completed and sent: nothing is left to read.
            return self._result([], state, sub, False, False)
        results, failed = await self._read(sub, state)
        now = self._clock()
        initial = state is None and sub.start == START_CURRENT
        if state is None and not initial:
            baseline = self._baseline(sub, results, failed, now, reset)
            return self._result([], baseline, sub, reset, False)
        if state is None:
            # ``start: "current"``, the client's explicit opt-in: this read is compared
            # with a cursor that has seen nothing, so it comes back as one facts change
            # carrying the current observation, and the cursor is this same read's.
            # Not a replay: no earlier change is sent, only the state now.
            # No ``t``: there was no earlier read, so maxAgeMs finds no gap before it.
            state = {"v": _CURSOR_VERSION, "k": sub.key, "n": 0}
            state["x"] = {_digest(e): "open" for e in sub.extras}
        # The floor ``maxAgeMs`` sets passed this cursor's last read: what happened
        # before the floor is not delivered, which SEP-3415 signals with truncated.
        last_read = state.get("t")
        truncated = reset or (
            max_age is not None
            and isinstance(last_read, (int, float))
            and not isinstance(last_read, bool)
            and last_read < now - max_age
        )
        state["t"] = round(now, 3)
        events: list[dict[str, Any]] = []
        has_more = False
        seen = self._against_previous(sub, state, results)
        retiring = _count_extra_reads(sub, state, results, failed)
        changes = self._changes(sub, state, results, seen, retiring, initial=initial)
        for change in changes:
            occurred = change.occurred_at(now)
            # The current state asked for is sent whatever its age: maxAgeMs bounds
            # what a cursor missed, and a first read missed nothing.
            if not initial and max_age is not None and occurred < now - max_age:
                # Older than the client asked for (``maxAgeMs``): passed over, and
                # the cursor moves past it, as for any gap.
                change.apply(state)
                truncated = True
                continue
            if limit is not None and len(events) >= limit:
                has_more = True
                break
            events.append(change.occurrence(sub, state, occurred))
            change.apply(state)
        if seen is not None and not any(isinstance(c, _Facts) and not c.applied for c in changes):
            # The watched pull request's change of this read was sent or passed over,
            # or it had none: the next read is compared with this one. A page cut by
            # maxEvents before that change keeps the older view, so the change comes
            # again with the same observation; an extra left for the next page does not.
            state["p"] = previous_reading_view(seen.canonical)
            # A cursor from before ``q`` records this read's keys and sends nothing.
            state.setdefault("q", condition_keys_digest(results[sub.target]))
        return self._result(events, state, sub, truncated, has_more)

    @staticmethod
    def _against_previous(
        sub: Subscription, state: Mapping[str, Any], results: Mapping[str, MonitorProbeResult]
    ) -> PullRequestProbeResult | None:
        """The watched pull request's read as compared with this subscription's own
        previous reading, for ``pull_request.changed``; None for the other events."""
        target = results[sub.target]
        if sub.name != PR_CHANGED or not isinstance(target, PullRequestProbeResult):
            return None
        return with_previous_reading(target, previous_reading(state.get("p")))

    def _error(
        self, sub: Subscription, subject: str, kind: ProviderErrorKind | None, reason: str
    ) -> WatchError:
        data: dict[str, Any] = {
            "kind": kind.value if kind is not None else "transient",
            "reason": reason,
            "subject": subject,
        }
        if kind is ProviderErrorKind.RATE_LIMITED:
            now = self._clock()
            retry_at = self._retry_at(sub.kind, now)
            if retry_at is not None and retry_at > now:
                data["retryAfterMs"] = int((retry_at - now) * 1000)
        if kind is ProviderErrorKind.AUTHORIZATION:
            # SEP-3415 "Subscription Termination": access the principal does not have
            # ends a poll subscription with Forbidden on its next poll.
            return WatchError(FORBIDDEN, f"not permitted to read {subject}", data)
        return WatchError(PROVIDER_ERROR, f"could not read {subject}", data)

    async def _read(
        self, sub: Subscription, state: Mapping[str, Any] | None
    ) -> tuple[dict[str, MonitorProbeResult], dict[str, MonitorProbeResult]]:
        """The whole reads, and the extras' failed reads that count toward retiring
        them (only with ``max_extra_read_errors``). An extra that is neither, a
        rate-limited or skipped read, was not read this time."""
        subjects: tuple[str, ...] = (sub.target,)
        if sub.name == PR_CHANGED:
            # An extra whose end was sent can fire nothing more, so it is not read:
            # losing access to it must not stop the pull request's own changes.
            seen = state.get("x", {}) if state is not None else {}
            subjects += tuple(e for e in sub.extras if seen.get(_digest(e), "open") == "open")
        if self._share_reads:
            # A going subscription takes another's read of the same subject younger than
            # its own interval: it would have read no sooner by itself. A new or reset one
            # (no state) needs a read of now, or an end before it would read as news.
            fresh_secs = sub.interval_secs if state is not None else 0
            answered = await self._probe(sub.kind, subjects, fresh_secs)  # type: ignore[call-arg]
        else:
            answered = await self._probe(sub.kind, subjects)
        results: dict[str, MonitorProbeResult] = {}
        failed: dict[str, MonitorProbeResult] = {}
        for subject in subjects:
            result = resolve_probe_result(answered, subject)
            observation = result.observation
            if observation.status is MonitorObservationStatus.PROVIDER_ERROR:
                if subject != sub.target and sub.max_extra_read_errors is not None:
                    # As ``also_wake.apply_also_wake_results``: an extra's failure is
                    # its own, never the watch's. A rate limit is GitHub's for every
                    # read (this process's cooldown answers one with no request
                    # sent), so like a skip it neither counts nor resets.
                    if not (
                        is_unattempted_probe(observation)
                        or observation.provider_error is ProviderErrorKind.RATE_LIMITED
                    ):
                        failed[subject] = result
                    continue
                raise self._error(sub, subject, observation.provider_error, observation.reason_code)
            supplemental = observation.supplemental_provider_error
            if sub.name == PR_CHANGED and subject == sub.target and supplemental is not None:
                # The checks or review read failed under a readable lifecycle: the
                # facts are partial, so comparing them would report a change that
                # did not happen. An extra and ``ended`` read only the lifecycle.
                raise self._error(sub, subject, supplemental, f"supplemental_{supplemental.value}")
            results[subject] = result
        return results, failed

    @staticmethod
    def _baseline(
        sub: Subscription,
        results: Mapping[str, MonitorProbeResult],
        failed: Mapping[str, MonitorProbeResult],
        now: float,
        reset: bool,
    ) -> dict[str, Any]:
        """The cursor of "now", or :data:`ALREADY_ENDED` for a subject already over.

        A null cursor replays nothing (SEP-3415 "Initial cursor"), so an end that
        happened before the subscription is never an event. On a first poll that is
        an error instead of an empty page, so the subscriber learns at once that
        nothing will ever come. On a *reset* (a cursor of another format or
        subscription) the client was already subscribed and must be able to go on:
        an end found then is recorded as passed over, and the page says truncated.
        """
        target = results[sub.target]
        state: dict[str, Any] = {"v": _CURSOR_VERSION, "k": sub.key, "n": 0, "t": round(now, 3)}
        if sub.name == RUN_COMPLETED:
            done = target.canonical.get("status") == "completed"
            if done and not reset:
                raise _already_ended(
                    sub.target,
                    "completed",
                    str(getattr(target, "completed_at", "") or ""),
                    conclusion=str(target.canonical.get("conclusion", "")),
                )
            state["d"] = 1 if done else 0
            return state
        ended = {
            subject: str(results[subject].canonical.get("state"))
            for subject in (sub.target, *sub.extras)
            if subject in results and results[subject].canonical.get("state") in _ENDED_STATES
        }
        if ended and not reset:
            subject, lifecycle = next(iter(ended.items()))
            raise _already_ended(subject, lifecycle, _ended_at(results[subject]))
        if sub.name == PR_CHANGED:
            state["f"] = facts_fingerprint(sub.kind, target)
            state["s"] = str(target.canonical.get("state", ""))
            state["x"] = {_digest(e): ended.get(e, "open") for e in sub.extras}
            if failed:
                # shortcut: a first poll sends nothing, so a first failed read counts
                # one and never retires; at max_extra_read_errors 1 the retirement
                # comes one read later than the old watch's. Fine until a subscriber
                # passes 1 and needs that read back.
                state["e"] = {_digest(e): 1 for e in failed}
            state["q"] = condition_keys_digest(target)
            state["p"] = previous_reading_view(target.canonical)
        else:
            state["d"] = 1 if sub.target in ended else 0
        return state

    @staticmethod
    def _changes(
        sub: Subscription,
        state: Mapping[str, Any],
        results: Mapping[str, MonitorProbeResult],
        seen: PullRequestProbeResult | None = None,
        retiring: Mapping[str, MonitorProbeResult] | None = None,
        *,
        initial: bool = False,
    ) -> list[_Change]:
        target = results[sub.target]
        if sub.name == PR_ENDED:
            lifecycle = target.canonical.get("state")
            return (
                [_Ended(sub.target, sub.kind, target, str(lifecycle))]
                if lifecycle in _ENDED_STATES
                else []
            )
        if sub.name == RUN_COMPLETED:
            done = target.canonical.get("status") == "completed"
            return [_Completed(sub.target, sub.kind, target)] if done else []
        changes: list[_Change] = []
        # A cursor from before ``q`` takes this read's conditions as its baseline.
        keys = condition_keys_digest(target)
        facts_moved = facts_fingerprint(sub.kind, target) != state.get("f", "")
        if facts_moved or keys != state.get("q", keys):
            changes.append(
                _Facts(
                    sub.target,
                    sub.kind,
                    target,
                    str(state.get("f", "")),
                    state.get("s"),
                    target if seen is None else seen,
                    keys_only=not facts_moved,
                    initial=initial,
                )
            )
        if initial and target.canonical.get("state") in _ENDED_STATES:
            # The watched pull request is already over: its end is the whole answer
            # and the subscription is finished, as a watch ends with its target.
            return changes
        for extra in sub.extras:
            if retiring and extra in retiring:
                changes.append(_ExtraUnreadable(extra, retiring[extra]))
                continue
            if extra not in results:
                continue  # its end was already sent, or it was not read this time
            lifecycle = results[extra].canonical.get("state")
            if lifecycle in _ENDED_STATES:
                changes.append(_ExtraEnded(extra, sub.kind, results[extra], str(lifecycle)))
        return changes

    @staticmethod
    def _result(
        events: list[dict[str, Any]],
        state: Mapping[str, Any],
        sub: Subscription,
        truncated: bool,
        has_more: bool,
    ) -> dict[str, Any]:
        return {
            "events": events,
            "cursor": _encode_cursor(state),
            "truncated": truncated,
            "hasMore": has_more,
            "nextPollMs": sub.interval_secs * 1000,
        }


def _count_extra_reads(
    sub: Subscription,
    state: dict[str, Any],
    results: Mapping[str, MonitorProbeResult],
    failed: Mapping[str, MonitorProbeResult],
) -> dict[str, MonitorProbeResult]:
    """Move each read extra's count of failed reads in a row (``e``) and return the
    extras this failure retires. A good read resets the count; a failure below the
    limit adds one. A retiring extra's count moves only with its event (``apply``),
    so a page cut by ``maxEvents`` before it leaves the cursor as it was."""
    if sub.max_extra_read_errors is None and "e" not in state:
        return {}
    counts: dict[str, Any] = dict(state.get("e", {}))
    retiring: dict[str, MonitorProbeResult] = {}
    for extra in sub.extras:
        key = _digest(extra)
        if extra in results:
            counts.pop(key, None)
        elif extra in failed and sub.max_extra_read_errors is not None:
            prior = counts.get(key)
            errors = (prior if isinstance(prior, int) and not isinstance(prior, bool) else 0) + 1
            if errors >= sub.max_extra_read_errors:
                retiring[extra] = failed[extra]
            else:
                counts[key] = errors
    if counts:
        state["e"] = counts
    else:
        state.pop("e", None)
    return retiring


def _json_integer(value: object) -> int | None:
    """*value* when it is a JSON integer, ``60000.0`` included (a JSON Schema
    ``integer``); None for a boolean, a fraction or anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _already_ended(subject: str, state: str, at: str, **extra: str) -> WatchError:
    data: dict[str, Any] = {"reason": "already_ended", "subject": subject, "state": state}
    if at:
        data["endedAt"] = at
    data.update(extra)
    return WatchError(ALREADY_ENDED, f"{subject} has already {_PAST[state]}", data)


_GITHUB_KINDS = frozenset({"github_pull_request", GITHUB_WORKFLOW_RUN})
_PAST = {"merged": "been merged", "closed": "been closed", "completed": "completed"}


def _ended_at(result: MonitorProbeResult) -> str:
    """The provider's merged or closed time for *result*, or ""."""
    value = getattr(result, "ended_at", "")
    return value if isinstance(value, str) else ""


def _epoch(stamp: str, fallback: float) -> float:
    """*stamp* (``provider_timestamp``'s form) as epoch seconds; *fallback* for ""."""
    if not stamp:
        return fallback
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return fallback


def _upstream_id(kind: str, subject: str, *facts: str) -> str:
    """An ``eventId`` built from the upstream event alone, so the same merge, close or
    completion carries the same id on every subscription it matches (SEP-3415
    "Event Occurrences")."""
    if kind in _GITHUB_KINDS:
        # GitHub owners and repositories are case-insensitive: two spellings of one
        # URL name one pull request or run, so one event. The subject sent back to
        # the client keeps the spelling it gave.
        subject = subject.lower()
    identity = json.dumps([kind, subject, *facts])
    return f"{kind}:{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]}"


# -- one change each -----------------------------------------------------------


class _Change:
    """One occurrence to send, and what it moves in the cursor."""

    subject: str

    def data(self, sub: Subscription) -> dict[str, Any]:
        raise NotImplementedError

    def apply(self, state: dict[str, Any]) -> None:
        raise NotImplementedError

    def occurred_at(self, seen: float) -> float:
        """When the change happened upstream; *seen* when the source gives no time."""
        raise NotImplementedError

    def event_id(self, sub: Subscription, state: Mapping[str, Any]) -> str:
        raise NotImplementedError

    def occurrence(
        self, sub: Subscription, state: Mapping[str, Any], occurred: float
    ) -> dict[str, Any]:
        return {
            "eventId": self.event_id(sub, state),
            "name": sub.name,
            "timestamp": _now_iso(occurred),
            "data": self.data(sub),
        }


class _End(_Change):
    """A pull request merged or closed, or a run completed: one upstream event."""

    def __init__(self, subject: str, kind: str, result: MonitorProbeResult, lifecycle: str) -> None:
        self.subject = subject
        self.kind = kind
        self.result = result
        self.lifecycle = lifecycle

    def at(self) -> str:
        return _ended_at(self.result)

    def occurred_at(self, seen: float) -> float:
        return _epoch(self.at(), seen)

    def event_id(self, sub: Subscription, state: Mapping[str, Any]) -> str:
        return _upstream_id(self.kind, self.subject, self.lifecycle, self.at())


def facts_fingerprint(kind: str, result: MonitorProbeResult) -> str:
    """What ``pull_request.changed`` compares: the provider's fingerprint and every
    public fact. The provider's alone names only the blockers while a check fails,
    so a second check moving from pending to passed would read as no change."""
    public = _public_pull_request_observation(dict(result.canonical), expected_kind=kind)
    raw = json.dumps([result.observation.fingerprint, public], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def condition_keys_digest(result: MonitorProbeResult) -> str:
    """What else ``pull_request.changed`` compares: the keys of the conditions the read
    names. On a pull request with a blocker the provider's fingerprint covers the
    blockers only, so a review bot rewriting its comment moves just the
    ``review_comment_bodies`` key. Read from the shared read, which no previous
    reading went into, so a one-tick edge never counts as a change of its own."""
    keys = sorted(condition.key for condition in result.observation.conditions)
    return _digest(json.dumps(keys))


def _facts(kind: str, canonical: Mapping[str, Any]) -> dict[str, Any]:
    """The pull request's public facts, with check names cut to a fixed size."""
    public: dict[str, Any] = _public_pull_request_observation(dict(canonical), expected_kind=kind)
    if not public:
        return {}
    checks: dict[str, Any] = public.pop("checks", None) or {}
    counts = {bucket: len(checks.get(bucket) or ()) for bucket in PULL_REQUEST_CHECK_FIELDS}
    unknown = list(checks.get("unknown") or ())
    if public.get("checks_complete") is False and unknown and unknown[-1] == _CHECKS_CUT_MARKER:
        # The cut marker the facts put last in ``unknown`` for an incomplete rollup is
        # not a check. On a complete rollup the name is a real check's and counts.
        # shortcut: a complete rollup whose bucket passed 100 rows also ends with the
        # marker and counts it, one too many; fix when a watched PR has that many.
        counts["unknown"] -= 1
    public["checks"] = counts
    failed = list(checks.get("failed") or ())
    public["failed_checks"] = failed[:MAX_FAILED_CHECK_NAMES]
    return public


class _Facts(_Change):
    def __init__(
        self,
        subject: str,
        kind: str,
        result: MonitorProbeResult,
        previous: str,
        previous_lifecycle: object,
        seen: MonitorProbeResult,
        *,
        keys_only: bool = False,
        initial: bool = False,
    ) -> None:
        self.subject = subject
        self.kind = kind
        self.result = result
        #: *result* compared with this subscription's own previous reading.
        self.seen = seen
        #: Only the condition keys moved: the facts fingerprint is the cursor's own.
        self.keys_only = keys_only
        #: The current state ``start: "current"`` sends on a cursor that saw nothing.
        self.initial = initial
        self.applied = False
        self.previous = previous
        self.lifecycle = str(result.canonical.get("state", ""))
        #: This change is the merge or close itself: the cursor last saw it open, or
        #: saw nothing and was asked for the current state.
        self.ends = (previous_lifecycle == "open" or initial) and self.lifecycle in _ENDED_STATES

    def value(self) -> str:
        return facts_fingerprint(self.kind, self.result)

    def occurred_at(self, seen: float) -> float:
        # A check or review moving carries no time from the provider, so this is when
        # it was seen; the merge or close itself has the provider's time. A facts
        # change seen after the end is seen now, not at the end.
        return _epoch(_ended_at(self.result), seen) if self.ends else seen

    def event_id(self, sub: Subscription, state: Mapping[str, Any]) -> str:
        if self.ends:
            # The merge or close is one upstream event: the id a ``pull_request.ended``
            # subscription and an ``also_wake_on`` extra give it too.
            return _upstream_id(self.kind, self.subject, self.lifecycle, _ended_at(self.result))
        # Facts can come back to an earlier value, so the id also carries this
        # subscription's count of facts changes; a replay from an older cursor has
        # the same count and so the same id.
        seq = int(state.get("n", 0)) + 1
        parts: list[object] = [sub.key, seq, self.subject, self.value()]
        if self.keys_only:
            # Two rewrites of a comment leave the facts as they were, so the keys they
            # end at tell them apart; a facts change keeps the id it always had.
            parts.append(condition_keys_digest(self.result))
        if self.initial:
            # The current state is not a change seen: a retried first poll that reads
            # the same facts and condition keys sends this id again, one that reads
            # other keys (a rewritten comment) is new news, and no later change can
            # share it.
            parts += [START_CURRENT, condition_keys_digest(self.result)]
        identity = json.dumps(parts)
        return f"{sub.name}:{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]}"

    def data(self, sub: Subscription) -> dict[str, Any]:
        observation = self.result.observation
        return {
            "subject": self.subject,
            "kind": sub.kind,
            "change": "facts",
            "status": observation.status.value,
            "reason_code": observation.reason_code,
            "fingerprint": self.value(),
            "previous_fingerprint": self.previous,
            "facts": _facts(sub.kind, self.result.canonical),
            "observation": observation_payload(self.seen.observation),
        }

    def apply(self, state: dict[str, Any]) -> None:
        state["f"] = self.value()
        state["s"] = self.lifecycle
        state["n"] = int(state.get("n", 0)) + 1
        state["q"] = condition_keys_digest(self.result)
        state["p"] = previous_reading_view(self.seen.canonical)
        if self.initial and self.ends:
            state["d"] = 1
        self.applied = True


class _ExtraEnded(_End):
    def data(self, sub: Subscription) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "kind": sub.kind,
            "change": "ended",
            "state": self.lifecycle,
            "watching": sub.target,
        }

    def apply(self, state: dict[str, Any]) -> None:
        state.setdefault("x", {})[_digest(self.subject)] = self.lifecycle


class _ExtraUnreadable(_Change):
    """An extra retired after ``max_extra_read_errors`` failed reads in a row."""

    def __init__(self, subject: str, result: MonitorProbeResult) -> None:
        self.subject = subject
        self.result = result

    def occurred_at(self, seen: float) -> float:
        return seen

    def event_id(self, sub: Subscription, state: Mapping[str, Any]) -> str:
        # Retired at most once per subscription, so the subscription and the extra
        # name it; a replay from an older cursor that retires it again has this id.
        identity = json.dumps([sub.key, self.subject, "unreadable"])
        return f"{sub.name}:{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]}"

    def data(self, sub: Subscription) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "kind": sub.kind,
            "change": "ended",
            "state": "unreadable",
            "watching": sub.target,
            "reason_code": self.result.observation.reason_code,
        }

    def apply(self, state: dict[str, Any]) -> None:
        key = _digest(self.subject)
        state.setdefault("x", {})[key] = "unreadable"
        counts = state.get("e")
        if isinstance(counts, dict):
            counts.pop(key, None)
            if not counts:
                state.pop("e", None)


class _Ended(_End):
    def data(self, sub: Subscription) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "kind": sub.kind,
            "state": self.lifecycle,
            "facts": _facts(sub.kind, self.result.canonical),
        }

    def apply(self, state: dict[str, Any]) -> None:
        state["d"] = 1


class _Completed(_End):
    def __init__(self, subject: str, kind: str, result: MonitorProbeResult) -> None:
        super().__init__(subject, kind, result, "completed")

    def at(self) -> str:
        value = getattr(self.result, "completed_at", "")
        return value if isinstance(value, str) else ""

    def event_id(self, sub: Subscription, state: Mapping[str, Any]) -> str:
        conclusion = str(self.result.canonical.get("conclusion", ""))
        return _upstream_id(self.kind, self.subject, "completed", conclusion, self.at())

    def data(self, sub: Subscription) -> dict[str, Any]:
        canonical = self.result.canonical
        return {
            "subject": self.subject,
            "kind": sub.kind,
            **{
                key: str(canonical.get(key, ""))
                for key in ("status", "conclusion", "workflow_name", "event", "head_revision")
            },
            "reason_code": self.result.observation.reason_code,
        }

    def apply(self, state: dict[str, Any]) -> None:
        state["d"] = 1
