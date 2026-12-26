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

**A failed read is never "no change".** Any subject the provider could not read,
a rate limit or a cooldown included, fails the whole poll with
:data:`PROVIDER_ERROR` and its kind, and the client keeps its cursor. An empty
``events`` list means every subject was read and none changed.

**Nothing here decides whether a change is worth a wake.** Every new fingerprint
is an occurrence; the provider's own classification rides along as data.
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

from kiro_crew.monitoring.github_workflow_run import parse_github_workflow_run_target
from kiro_crew.monitoring.models import (
    DEFAULT_MONITOR_CADENCE_SECS,
    MAX_MONITOR_ALSO_WAKE_ON,
    MAX_MONITOR_CADENCE_SECS,
    MIN_MONITOR_CADENCE_SECS,
    PULL_REQUEST_CHECK_FIELDS,
    MonitorObservationStatus,
    MonitorProbeResult,
    ProviderErrorKind,
    _public_pull_request_observation,
    resolve_probe_result,
)
from kiro_crew.monitoring.registry import GITHUB_WORKFLOW_RUN

PR_CHANGED = "pull_request.changed"
PR_ENDED = "pull_request.ended"
RUN_COMPLETED = "workflow_run.completed"

#: JSON-RPC error codes. The SEP-3415 names are the spec's; ``PROVIDER_ERROR``
#: sits in the range JSON-RPC leaves to implementations (-32000 to -32019).
INVALID_PARAMS = -32602
NOT_FOUND = -32023
UNSUPPORTED = -32026
PROVIDER_ERROR = -32000

#: Lifecycle states that end a pull request.
_ENDED_STATES = frozenset({"merged", "closed"})
#: The most failed check names an occurrence lists; the counts are always whole.
MAX_FAILED_CHECK_NAMES = 20
#: What ``canonical_pull_request_facts`` puts last in ``unknown`` when it cut a bucket.
_CHECKS_CUT_MARKER = "checks:incomplete"
_CURSOR_VERSION = 1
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

EVENT_TYPES: tuple[dict[str, Any], ...] = (
    {
        "name": PR_CHANGED,
        "description": "Fires each time the pull request's checks, reviews, mergeability or "
        "state change, and once for each also_wake_on pull request when it is merged or "
        "closed. Starts from now: the first poll (cursor null) reads the pull request and "
        "returns no events.",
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
            },
        },
    },
    {
        "name": PR_ENDED,
        "description": "Fires once when the pull request is merged or closed, including a "
        "pull request that had already ended when the subscription started.",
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
        "its conclusion, including a run that had already completed when the subscription "
        "started.",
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

    @property
    def key(self) -> str:
        """What the cursor is bound to. The interval is left out: changing how often
        a subscription is read is not a new subscription."""
        raw = json.dumps([self.name, self.kind, self.target, sorted(self.extras)])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _now_iso(now: float) -> str:
    return datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _encode_cursor(state: Mapping[str, Any]) -> str:
    raw = json.dumps(state, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> dict[str, Any]:
    """The state in *cursor*, or :class:`WatchError` when this server did not make it."""
    bad = _invalid("cursor is not one this server returned")
    if len(cursor) > _CURSOR_MAX_CHARS:
        raise bad
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        state = json.loads(raw)
    except (binascii.Error, ValueError):
        raise bad from None
    if not isinstance(state, dict) or state.get("v") != _CURSOR_VERSION:
        raise bad
    seq = state.get("n")
    if (
        not isinstance(state.get("k"), str)
        or isinstance(seq, bool)
        or not isinstance(seq, int)
        or seq < 0
        or not isinstance(state.get("f", ""), str)
        or not isinstance(state.get("x", {}), dict)
        or state.get("d", 0) not in (0, 1)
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
    ) -> None:
        self._probe = probe
        self._gitlab_hosts = gitlab_hosts
        self._retry_at = retry_at
        self._clock = clock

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
        allowed = {"url", "interval_secs"} | ({"also_wake_on"} if name == PR_CHANGED else set())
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
        return Subscription(name, kind, target, extras, interval)

    @staticmethod
    def _pull_request(url: str, hosts: tuple[str, ...]) -> tuple[str, str]:
        from kiro_crew.monitoring.registry import PULL_REQUEST_MONITOR_KINDS
        from kiro_crew.monitoring.targets import (
            infer_pull_request_kind,
            normalize_pull_request_target,
        )

        try:
            kind = infer_pull_request_kind(url, gitlab_hosts=hosts)
            target = normalize_pull_request_target(kind, url, gitlab_hosts=hosts)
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
            if isinstance(max_events, bool) or not isinstance(max_events, int) or max_events < 1:
                raise _invalid("maxEvents must be a positive integer")
            limit = max_events
        # Only null starts from now; any string, the empty one too, must be ours.
        state = _decode_cursor(cursor) if cursor is not None else None
        truncated = False
        if state is not None and state["k"] != sub.key:
            # A cursor from another subscription: start again from now and say so,
            # as SEP-3415 asks of a server that cannot serve from a cursor.
            state, truncated = None, True
        if state is not None and state.get("d") == 1:
            # Already ended or completed and sent: nothing is left to read.
            return self._result([], state, sub, False, False)
        results = await self._read(sub, state)
        now = self._clock()
        if state is None:
            return self._result([], self._baseline(sub, results), sub, truncated, False)
        changes = self._changes(sub, state, results)
        taken = changes if limit is None else changes[:limit]
        events: list[dict[str, Any]] = []
        for change in taken:
            events.append(change.occurrence(sub, state, now))
            change.apply(state)
        return self._result(events, state, sub, False, len(taken) < len(changes))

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
        return WatchError(PROVIDER_ERROR, f"could not read {subject}", data)

    async def _read(
        self, sub: Subscription, state: Mapping[str, Any] | None
    ) -> dict[str, MonitorProbeResult]:
        subjects: tuple[str, ...] = (sub.target,)
        if sub.name == PR_CHANGED:
            # An extra whose end was sent can fire nothing more, so it is not read:
            # losing access to it must not stop the pull request's own changes.
            seen = state.get("x", {}) if state is not None else {}
            subjects += tuple(e for e in sub.extras if seen.get(_digest(e), "open") == "open")
        answered = await self._probe(sub.kind, subjects)
        results: dict[str, MonitorProbeResult] = {}
        for subject in subjects:
            result = resolve_probe_result(answered, subject)
            observation = result.observation
            if observation.status is MonitorObservationStatus.PROVIDER_ERROR:
                raise self._error(sub, subject, observation.provider_error, observation.reason_code)
            supplemental = observation.supplemental_provider_error
            if sub.name == PR_CHANGED and subject == sub.target and supplemental is not None:
                # The checks or review read failed under a readable lifecycle: the
                # facts are partial, so comparing them would report a change that
                # did not happen. An extra and ``ended`` read only the lifecycle.
                raise self._error(sub, subject, supplemental, f"supplemental_{supplemental.value}")
            results[subject] = result
        return results

    @staticmethod
    def _baseline(sub: Subscription, results: Mapping[str, MonitorProbeResult]) -> dict[str, Any]:
        state: dict[str, Any] = {"v": _CURSOR_VERSION, "k": sub.key, "n": 0}
        if sub.name == PR_CHANGED:
            state["f"] = facts_fingerprint(sub.kind, results[sub.target])
            # Extras start open whatever they read now, so one that has already
            # ended fires on the next poll, as an also_wake_on extra does today.
            state["x"] = {_digest(e): "open" for e in sub.extras}
        else:
            # Starts not sent: an end that is already true fires on the next poll.
            state["d"] = 0
        return state

    @staticmethod
    def _changes(
        sub: Subscription, state: Mapping[str, Any], results: Mapping[str, MonitorProbeResult]
    ) -> list[_Change]:
        target = results[sub.target]
        if sub.name == PR_ENDED:
            lifecycle = target.canonical.get("state")
            return (
                [_Ended(sub.target, target, str(lifecycle))] if lifecycle in _ENDED_STATES else []
            )
        if sub.name == RUN_COMPLETED:
            done = target.canonical.get("status") == "completed"
            return [_Completed(sub.target, target)] if done else []
        changes: list[_Change] = []
        if facts_fingerprint(sub.kind, target) != state.get("f", ""):
            changes.append(_Facts(sub.target, sub.kind, target, str(state.get("f", ""))))
        for extra in sub.extras:
            if extra not in results:
                continue  # its end was already sent
            lifecycle = results[extra].canonical.get("state")
            if lifecycle in _ENDED_STATES:
                changes.append(_ExtraEnded(extra, str(lifecycle)))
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


# -- one change each -----------------------------------------------------------


class _Change:
    """One occurrence to send, and what it moves in the cursor."""

    subject: str

    def value(self) -> str:
        raise NotImplementedError

    def data(self, sub: Subscription) -> dict[str, Any]:
        raise NotImplementedError

    def apply(self, state: dict[str, Any]) -> None:
        raise NotImplementedError

    #: Whether this change can happen again with the same value (a fingerprint can
    #: come back; an end cannot), so its id must also carry the count of such changes.
    repeats = False

    def occurrence(self, sub: Subscription, state: Mapping[str, Any], now: float) -> dict[str, Any]:
        # The same subscription and new value give the same id, so a replay from an
        # older cursor repeats it and a client drops the repeat. Only a repeatable
        # change counts, and only its own kind, so a sibling occurrence on the same
        # page never shifts another's id.
        seq = int(state.get("n", 0)) + 1 if self.repeats else 0
        identity = json.dumps([sub.key, seq, self.subject, self.value()])
        return {
            "eventId": f"{sub.name}:{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]}",
            "name": sub.name,
            "timestamp": _now_iso(now),
            "data": self.data(sub),
        }


def facts_fingerprint(kind: str, result: MonitorProbeResult) -> str:
    """What ``pull_request.changed`` compares: the provider's fingerprint and every
    public fact. The provider's alone names only the blockers while a check fails,
    so a second check moving from pending to passed would read as no change."""
    public = _public_pull_request_observation(dict(result.canonical), expected_kind=kind)
    raw = json.dumps([result.observation.fingerprint, public], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
    repeats = True

    def __init__(self, subject: str, kind: str, result: MonitorProbeResult, previous: str) -> None:
        self.subject = subject
        self.kind = kind
        self.result = result
        self.previous = previous

    def value(self) -> str:
        return facts_fingerprint(self.kind, self.result)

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
        }

    def apply(self, state: dict[str, Any]) -> None:
        state["f"] = self.value()
        state["n"] = int(state.get("n", 0)) + 1


class _ExtraEnded(_Change):
    def __init__(self, subject: str, lifecycle: str) -> None:
        self.subject = subject
        self.lifecycle = lifecycle

    def value(self) -> str:
        return self.lifecycle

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


class _Ended(_Change):
    def __init__(self, subject: str, result: MonitorProbeResult, lifecycle: str) -> None:
        self.subject = subject
        self.result = result
        self.lifecycle = lifecycle

    def value(self) -> str:
        return self.lifecycle

    def data(self, sub: Subscription) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "kind": sub.kind,
            "state": self.lifecycle,
            "facts": _facts(sub.kind, self.result.canonical),
        }

    def apply(self, state: dict[str, Any]) -> None:
        state["d"] = 1


class _Completed(_Change):
    def __init__(self, subject: str, result: MonitorProbeResult) -> None:
        self.subject = subject
        self.result = result

    def value(self) -> str:
        return str(self.result.canonical.get("conclusion", ""))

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
