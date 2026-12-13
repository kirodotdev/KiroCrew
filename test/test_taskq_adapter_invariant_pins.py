"""Mutation pins for the dependency-error adapters' lines that no test fully held.

Five lines in ``kiro_crew.taskq.adapters`` carry invariants that no other test fully
observes. Deleting any one of the first four leaves every other test that drives the
adapters green: the GitHub adapter's forbidden-with-no-requests-left rate limit in
``classify_response``, the ``gh`` stderr ``403`` arm in ``parse_gh_stderr``, and the
generic HTTP adapter's explicit ``retry_after`` read in ``retry_at_from`` and its
``408`` term in ``kind_for_status``. The fifth, the provider adapter's transient-verdict
arm in ``classify_text``, already has a test that reds its deletion, but none that
reds its loosening. This file pins them, because losing or loosening them fails a task
for good on a GitHub rate limit, lets a monitor retry a permission refusal forever,
drops the server's own retry time or parks a task on one that never comes, fails a
request that only timed out, or parks every unrecognised provider error as a
dependency wait. A line whose deletion and loosening an existing test already reds is
left to that test, and a line whose case no product caller reaches, or whose effect
no reader acts on, is left unpinned: a pin on it would freeze dead code instead of
protecting behaviour.

``AUTOSDE.yaml``'s ``an-invariant-line-needs-a-mutation-pin`` requires each pin to
red under three mutations, not one:

1. the line DELETED,
2. the line LOOSENED to the next-weakest thing a reader might write,
3. the HEALTHY side asserted -- the refusal the line tells apart keeps its own
   kind, and the retry time the line reads is honoured.

Every class below carries all three. Each is verified by applying the mutations its
docstring names to its line and observing this file red; the counts are in the PR
description.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.client import AcpError
from kiro_crew.monitoring.github_provider_errors import classify_cli_error
from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.taskq.adapters import acp_provider, github, http
from kiro_crew.taskq.dependency import (
    KIND_AUTH_FAILED,
    KIND_DEPENDENCY_UNAVAILABLE,
    KIND_RATE_LIMITED,
    classify_exception,
)

pytestmark = pytest.mark.timeout(30)

NOW = 1_700_000_000.0
GITHUB_URL = "https://api.github.com/repos/o/r/pulls"
OTHER_URL = "https://api.example.org/v1/items"


class HttpErr(Exception):
    """Duck-typed HTTP error: the fields urllib / aiohttp / httpx errors carry."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        headers: dict[str, str] | None = None,
        url: str | None = None,
    ) -> None:
        super().__init__(message)
        if status is not None:
            self.status = status
        if headers is not None:
            self.headers = headers
        if url is not None:
            self.url = url
        self.observed_at = NOW


class TestAForbiddenResponseWithNoRequestsLeftIsARateLimit:
    """``classify_response``'s ``or (status == 403 and remaining == "0")``.

    GitHub answers a spent primary limit with a ``403`` and
    ``X-RateLimit-Remaining: 0``; urllib's ``HTTPError`` text is then only the reason
    phrase (``Forbidden``), with no rate-limit wording to fall back on. Reached by
    every ``classify_exception`` caller (chat recovery, ``run_turn``, the task
    executor, the workflow agent pool) through the GitHub adapter.

    - deleted: the spent limit is ``auth_failed``, and the task fails for good
      instead of waiting for the reset;
    - loosened (``or status == 403``): every forbidden answer is a rate limit, so a
      permission refusal parks the task on a wait that cannot end;
    - healthy: the spent limit waits until ``X-RateLimit-Reset``.
    """

    def test_a_spent_limit_with_no_wording_waits_for_the_reset(self) -> None:
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(NOW + 900))}
        exc = HttpErr("HTTP Error 403: Forbidden", status=403, headers=headers, url=GITHUB_URL)

        sig = classify_exception(exc)
        assert sig is not None and sig.kind == KIND_RATE_LIMITED, sig
        assert sig.dependency_scope == github.SCOPE_API and sig.source == github.SOURCE
        assert sig.retry_at == NOW + 900 and sig.retryable

    def test_a_forbidden_answer_with_requests_left_is_an_auth_failure(self) -> None:
        headers = {"X-RateLimit-Remaining": "4999"}
        exc = HttpErr("HTTP Error 403: Forbidden", status=403, headers=headers, url=GITHUB_URL)

        sig = classify_exception(exc)
        assert sig is not None and sig.kind == KIND_AUTH_FAILED and sig.terminal, sig


class TestAGhForbiddenStatusIsAnAuthorizationFailure:
    """``parse_gh_stderr``'s ``if status == 403: return GhFailure(CATEGORY_AUTHORIZATION, ...)``.

    ``gh`` prints ``HTTP 403`` with whatever message GitHub sent, which often names no
    permission word. Reached by the pull-request and workflow-run monitors through
    ``classify_cli_error``, which map the category onto their provider error kind.

    - deleted: the text falls through to ``transient``, so the monitor retries a
      refusal that will never pass and ``signal_from_failure`` gives no signal;
    - loosened (the arm answers ``CATEGORY_TRANSIENT``): the same;
    - healthy: a ``403`` that says "rate limit" stays a rate limit.
    """

    FORBIDDEN = "HTTP 403: Must have admin rights to Repository. (https://api.github.com/x)"

    def test_a_bare_forbidden_status_is_an_authorization_failure(self) -> None:
        assert classify_cli_error(self.FORBIDDEN) is ProviderErrorKind.AUTHORIZATION
        failure = github.parse_gh_stderr(self.FORBIDDEN, now=NOW)
        assert failure.category == github.CATEGORY_AUTHORIZATION and failure.status == 403
        sig = github.classify_stderr(self.FORBIDDEN, now=NOW)
        assert sig is not None and sig.kind == KIND_AUTH_FAILED and sig.terminal, sig

    def test_the_healthy_side_keeps_a_worded_rate_limit_a_rate_limit(self) -> None:
        raw = "HTTP 403: API rate limit exceeded for user ID 1."
        assert classify_cli_error(raw) is ProviderErrorKind.RATE_LIMITED
        sig = github.classify_stderr(raw, now=NOW)
        assert sig is not None and sig.kind == KIND_RATE_LIMITED, sig


class TestAnExplicitRetryAfterAttributeSetsTheRetryTime:
    """``retry_at_from``'s ``explicit = getattr(exc, "retry_after", None)`` branch.

    Several HTTP client errors carry the server's delay as a number on the
    exception rather than in a header or the text. Reached by every
    ``classify_exception`` caller through the generic HTTP adapter.

    - deleted: the delay is dropped, and a throttled task retries on the
      coordinator's own backoff instead of the server's time;
    - loosened (``retry_at = now + float(explicit)``, without ``_usable_retry_at``): a
      delay past the 366-day horizon is kept, and the task waits on a time that never
      comes instead of the status-based retry the spec promises;
    - healthy: ``retry_after=30`` gives ``retry_at == now + 30``.
    """

    @staticmethod
    def _err(status: int, retry_after: float) -> HttpErr:
        exc = HttpErr("server busy", status=status, url=OTHER_URL)
        exc.retry_after = retry_after  # type: ignore[attr-defined]
        return exc

    def test_a_numeric_retry_after_is_the_retry_time(self) -> None:
        sig = classify_exception(self._err(429, 30))
        assert sig is not None and sig.kind == KIND_RATE_LIMITED, sig
        assert sig.source == http.SOURCE and sig.retry_at == NOW + 30
        assert http.retry_at_from(self._err(503, 30), NOW) == NOW + 30

    def test_a_delay_past_the_horizon_keeps_the_status_retry(self) -> None:
        sig = classify_exception(self._err(503, 400 * 24 * 3600.0))
        assert sig is not None and sig.kind == KIND_DEPENDENCY_UNAVAILABLE, sig
        assert sig.retry_at is None and sig.retryable


class TestARequestTimeoutIsRetried:
    """``kind_for_status``'s ``or status == 408``.

    ``408 Request Timeout`` is the one 4xx that says the server gave up waiting, not
    that the request was wrong. Reached by every ``classify_exception`` caller
    through the generic HTTP adapter.

    - deleted: a ``408`` is no dependency error, so the task fails instead of
      waiting for the host to recover;
    - loosened (``or status >= 400``): every unlisted 4xx is retried, so a ``418``
      or ``409`` waits on a dependency that is not down;
    - healthy: ``408`` is ``dependency_unavailable`` on the host's scope.
    """

    def test_a_request_timeout_is_a_retryable_unavailable_dependency(self) -> None:
        sig = classify_exception(HttpErr("timed out", status=408, url=OTHER_URL))
        assert sig is not None and sig.kind == KIND_DEPENDENCY_UNAVAILABLE, sig
        assert sig.dependency_scope == "http:api.example.org" and sig.retryable
        assert http.kind_for_status(408) == KIND_DEPENDENCY_UNAVAILABLE

    @pytest.mark.parametrize("status", [409, 418])
    def test_an_unlisted_client_error_is_no_dependency_error(self, status: int) -> None:
        assert http.kind_for_status(status) is None
        assert classify_exception(HttpErr("nope", status=status, url=OTHER_URL)) is None


class TestOnlyATransientVerdictMakesUnrecognisedProviderTextADependencyWait:
    """``classify_text``'s ``if transient_hint is True:``.

    An ``AcpError`` carries the retry verdict computed from its raw frame; ``None``
    means unclassified. Text the provider patterns do not recognise becomes a
    dependency wait only on an explicit ``True``. Reached by every
    ``classify_exception`` caller through the provider adapter.

    - deleted: a transient provider error with no known wording fails the task
      instead of waiting (``test_dependency_signals.py``'s
      ``test_transient_verdict_without_wording_is_unavailable_and_unknown_is_none``
      reds this too; the loosening is what only this class catches);
    - loosened (``if transient_hint is not False:``): an unclassified error parks
      the task as a dependency wait on a provider that may be fine;
    - healthy: ``True`` waits; ``None`` and ``False`` are no dependency error.
    """

    @staticmethod
    def _err(transient: bool | None) -> AcpError:
        exc = AcpError("opaque backend blip", transient=transient)
        exc.observed_at = NOW  # type: ignore[attr-defined]
        return exc

    def test_a_transient_verdict_is_an_unavailable_provider(self) -> None:
        sig = classify_exception(self._err(True))
        assert sig is not None and sig.kind == KIND_DEPENDENCY_UNAVAILABLE, sig
        assert sig.source == acp_provider.SOURCE
        assert sig.dependency_scope == acp_provider.SCOPE_DEFAULT

    @pytest.mark.parametrize("transient", [None, False])
    def test_an_unclassified_or_terminal_verdict_is_no_dependency_error(
        self, transient: bool | None
    ) -> None:
        assert classify_exception(self._err(transient)) is None
        assert acp_provider.classify_text("opaque backend blip", transient_hint=transient) is None
