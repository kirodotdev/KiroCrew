"""How long Crew waits for, and how soon it retries, a ``/compact`` it sends KAS.

KAS runs a manual ``/compact`` as ONE summarization model call wrapped in a
fixed engine timeout (``KAS_COMPACT_ENGINE_LIMIT_SECS``) that no Crew setting
reaches. Two consequences belong to Crew, and both live here so the coordinator
in ``session_compaction`` only asks:

* **The wait.** KAS loads the session before it starts that timer, so a call
  the engine completes can arrive a few seconds past the engine limit. A Crew
  budget equal to the limit cuts it there and counts a finished compaction as a
  failure. :func:`compact_run_budget_secs` widens the budget for KAS alone to the
  engine limit plus ``KAS_COMPACT_LOAD_GRACE_SECS``. A KAS timeout still reports
  itself at the engine limit, so the wider budget lengthens no failed attempt.
* **The retry.** A call that ran out the engine's clock will run it out again on
  the next turn end, on a larger context, for the same credits and the same
  ~300 s with the session locked. :func:`arm_timeout_backoff` records such a
  failure, and :func:`timeout_backoff_declines` holds further attempts until the
  context grows ``KAS_TIMEOUT_BACKOFF_GROWTH_PCT_POINTS`` more or
  ``KAS_TIMEOUT_BACKOFF_SECS`` pass, instead of the 60 s failure cooldown.

Every other backend is answered as before: the budget unchanged, no backoff.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

if TYPE_CHECKING:
    from kiro_crew.providers.base import LLMProvider

# KAS's own limit on a manual ``/compact`` summarization call: the ``Act=3e5``
# module constant in the bundled engine (KAS 0.66.157,
# ``@kiro/agent/dist/server/acp-server.js``). shortcut: a mirror of an engine
# constant, upgrade to reading it from the engine once KAS advertises it.
KAS_COMPACT_ENGINE_LIMIT_SECS = 300.0

# What KAS spends before that timer starts, plus the tail of the reply. Loading a
# 929 MB ``messages.jsonl`` took 7.9-8.8 s, and completions arrived 306-310 s after
# the ``/compact`` was sent; 60 s covers that with room for a slower disk.
KAS_COMPACT_LOAD_GRACE_SECS = 60.0

# After a KAS ``/compact`` ran out of time, the next attempt waits this long ...
KAS_TIMEOUT_BACKOFF_SECS = 1800.0

# ... or until the context grows this many points past the reading that failed.
KAS_TIMEOUT_BACKOFF_GROWTH_PCT_POINTS = 10.0


def _is_kas(provider: Any) -> bool:
    backend = getattr(provider, "harness_managed_compaction_backend", None)
    return isinstance(backend, str) and backend == ACP_BACKEND_KAS


def compact_run_budget_secs(provider: LLMProvider, budget: float) -> float:
    """The budget the in-place ``/compact`` on *provider* runs under.

    *budget* is the host's resolved compaction budget. On KAS it is raised to at
    least the engine limit plus the load grace, so a compaction the engine
    finishes is not cut first; everywhere else it is returned unchanged.
    """
    if not _is_kas(provider):
        return budget
    return max(budget, KAS_COMPACT_ENGINE_LIMIT_SECS + KAS_COMPACT_LOAD_GRACE_SECS)


def failed_by_timeout(provider: LLMProvider, elapsed: float) -> bool:
    """Whether a failed KAS ``/compact`` ran out of time rather than being refused.

    KAS reports its own timeout as a plain ``failed`` status with no reason, so
    the elapsed time tells it apart from a refusal (KAS declines the verb at once
    while its own summarization runs) or a transport error. Crew's own budget on
    KAS is never shorter than the engine limit (:func:`compact_run_budget_secs`),
    so a failure with no status after that budget meets the same bar. False on
    every other backend.
    """
    return _is_kas(provider) and elapsed >= KAS_COMPACT_ENGINE_LIMIT_SECS


@dataclass(frozen=True, slots=True)
class TimeoutBackoff:
    """One armed backoff: which provider it was armed on, until when, and below what."""

    #: Held so a recycled or replaced session on the same key, a new provider,
    #: is not held back by its predecessor's failure.
    provider: Any
    until: float
    release_pct: float


def arm_timeout_backoff(
    backoffs: dict[str, TimeoutBackoff], key: str, provider: LLMProvider, pct: float
) -> None:
    """Hold *key*'s next ``/compact`` after a timeout at reading *pct*."""
    backoffs[key] = TimeoutBackoff(
        provider=provider,
        until=time.monotonic() + KAS_TIMEOUT_BACKOFF_SECS,
        release_pct=pct + KAS_TIMEOUT_BACKOFF_GROWTH_PCT_POINTS,
    )


def timeout_backoff_declines(
    backoffs: dict[str, TimeoutBackoff], key: str, provider: LLMProvider, pct: float
) -> float | None:
    """Seconds left on *key*'s backoff when it declines reading *pct*, else ``None``.

    A backoff that has run out, that the context has outgrown, or that was armed
    on another provider does not decline. Changes nothing: the gate ladder asks
    this mid-turn too, and the caller that settles state drops such an entry.
    """
    backoff = backoffs.get(key)
    if backoff is None:
        return None
    remaining = backoff.until - time.monotonic()
    if backoff.provider is provider and remaining > 0 and pct < backoff.release_pct:
        return remaining
    return None
