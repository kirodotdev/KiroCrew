"""Outbound redaction: ``ctx.scrub.outbound`` for code that holds no context.

The gateway's local-path pass for an error body is here too (seam level 21), and its
pass for one of the app's own log lines (seam level 96).
"""

from __future__ import annotations

from kiro_crew import security
from kiro_crew.apps.backend_sdk import _platform
from kiro_crew.apps.scrub_sdk import ScrubResult, ScrubSDK

__all__ = ["ScrubResult", "redact_local_paths", "redact_log_line", "scrub_outbound"]


def scrub_outbound(text: str) -> ScrubResult:
    """Redact *text* for sending off the machine, with counts of what was removed.

    The same pass as ``ctx.scrub.outbound`` (``apps.scrub_sdk``): credentials and
    exfiltration URLs through the ACTIVE policy, so an edition companion's extra
    patterns apply. Only ``ScrubResult.text`` may leave. In a backend that booted no
    platform the policy is the one boot would compose, resolved on the first call
    (seam level 21) and, on a profile other than standalone, again on the first call
    after one of its files changed. It raises ``PlatformCompositionError`` when that
    first resolve fails (a later one that fails keeps the policy in force); abandon the
    send when it does. Neither single pass is offered alone, as on ``ctx.scrub``.
    """
    _platform.ensure_context()
    return ScrubSDK().outbound(text)


def redact_local_paths(text: str) -> tuple[str, list[str]]:
    """*text* with every absolute host path replaced, and a note per path (level 21).

    ``kiro_crew.security.redact_local_paths``, looked up at call time: the pass the
    gateway runs over an OS or subprocess error (``[Errno 2] No such file or
    directory: '/home/<user>/...'``) before the message reaches a browser, so the
    account name and the on-disk layout are not disclosed (CWE-209). Each note counts a
    redacted path's length and quotes none of it. It removes paths only, not
    credentials: text that leaves the machine still goes through
    :func:`scrub_outbound`.
    """
    redacted, notes = security.redact_local_paths(text)
    return redacted, list(notes)


def redact_log_line(text: str) -> str:
    """*text* redacted for one of the app's own log lines (level 96).

    ``kiro_crew.platform.context.redact_log_via_context``, looked up at call time: the
    pass the gateway runs on its own log lines. It masks credentials and exfiltration
    URLs in full whatever the owner's redaction setting, inside an output seam opened
    while that setting is off too. Clip the result, never the input: a clip taken first
    can cut a credential into a fragment no later pass recognises.

    With an installed platform context the pass is that context's policy; with none it
    is the public baseline; when an installed context's policy cannot be composed the
    answer is ``<withheld: redaction unavailable>`` instead of a raise. It resolves no
    context itself, so a line costs no I/O.

    Not an egress pass: text that leaves the machine goes through
    :func:`scrub_outbound`, which raises where this withholds.
    """
    from kiro_crew.platform import context

    return context.redact_log_via_context(text)
