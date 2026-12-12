"""The dead child's stderr signature of a throttled dynamic registration.

Split out of :mod:`kiro_crew.acp.transport_errors` (which re-exports every name
here) so that module stays under the file-line cap. Pure: regexes and string
matching, no imports from the transports, so both ACP transports and the error
composer read the one classification without an import cycle.
"""

from __future__ import annotations

import re

# A dynamic-registration call the endpoint throttled, read off the dead child's
# stderr. Deliberately CONJUNCTIVE per line: a line must carry both the
# registration context and an unambiguous too-many-requests marker before it
# classifies, so neither a model-turn throttle (429 with no registration
# context, which the provider-error path already classifies from its structured
# frame) nor an unrelated registration failure (auth rejection, malformed
# response — both terminal) can fire this. A bare ``429`` is deliberately NOT a
# marker: a digit that lands in an exit code or a byte count must not upgrade a
# crash to a throttle.
#
# Free-text stderr is an accepted evidence source here for the same reason it
# is for :func:`~kiro_crew.acp.transport_errors.is_auth_failure_output` and the
# sandbox latch: the child's stderr is subprocess diagnostic output, not the
# structured frame the
# compaction classifier insists on — but it is also the ONLY surface this
# failure reaches, because the child dies before any frame can carry it. The
# consequence of a false positive is bounded (a budgeted retry of a turn whose
# replay safety is gated on observed activity by every consumer), which is why
# the conjunctive signature above is the whole defence this needs.
_RE_REGISTRATION_FAILED = re.compile(r"\bregistration failed\b", re.IGNORECASE)
_RE_REGISTRATION_THROTTLE_MARK = re.compile(
    r"\bHTTP 429\b|\btoo many requests\b|\brequested too many times\b", re.IGNORECASE
)


def registration_throttle_line(haystack: str) -> str | None:
    """The first line of *haystack* showing a throttled registration, or ``None``.

    *haystack* is a child's retained stderr (newline-joined lines). Matched per
    LINE so the two tokens must describe the same event: a registration failure
    early in the tail plus an unrelated throttle mention later must not combine
    into a verdict neither line supports. Returns the line itself so the caller
    can retain ONE sanitized cause instead of the tail's repeated copies.
    """
    for line in haystack.splitlines():
        if _RE_REGISTRATION_FAILED.search(line) and _RE_REGISTRATION_THROTTLE_MARK.search(line):
            return line.strip()
    return None


def is_registration_throttle_output(haystack: str) -> bool:
    """True when *haystack* (a child's stderr) shows a throttled registration.

    Shared by both ACP transports — ``AcpClient`` reads its own stderr ring
    buffer, the shared-runtime death translations read
    ``AcpRuntime.redacted_stderr_tail()`` — so the two cannot come to disagree
    about what the signature IS, the same anti-drift reason
    :func:`~kiro_crew.acp.transport_errors.is_auth_failure_output` is one function.
    """
    return registration_throttle_line(haystack) is not None
