"""The SEL outcome of one file-diff answer: a policy refusal or an allowed request.

A diff the gateway declines for a safety rule (a sensitive path, a link swapped in,
a repository-named driver, a credential found in a side it would serve raw) is a
denial in the audit log, whatever the HTTP status of its answer. A diff that could
not be computed for an operational cause (a timeout, an unreadable object, a size
cap) is an allowed request that failed. Both routes (``handlers.api_file_diff_summary``
and the panel's ``GET /api/file-diff``) read the outcome from this one table, so a
new refusal code is classified here or reads as operational.
"""

from __future__ import annotations

#: A ``reason`` that is a policy refusal whatever its detail says.
POLICY_REASONS = frozenset({"unsafe_repo_driver"})

#: ``(reason, reason_detail)`` pairs that are policy refusals.
POLICY_DETAILS = frozenset(
    {
        ("unreadable", "sensitive_path"),
        ("unreadable", "symlink_refused"),
        ("unreadable", "invalid_path"),
        ("unsupported", "media_kind_mismatch"),
        ("unsupported", "media_credential_detected"),
        ("unsupported", "media_unverified"),
        ("unsupported", "wide_credential_detected"),
    }
)

#: The private summary key a clean answer carries when the view it would have built
#: was refused: the pair is unchanged, but the refusal is still the audit's to record.
#: The route pops it before the summary is sent.
REFUSAL_KEY = "_refusal"


def is_policy_refusal(reason: str, detail: str = "") -> bool:
    """Whether a refusal with *reason* and *detail* is a safety rule's, not a failure."""
    return reason in POLICY_REASONS or (reason, detail) in POLICY_DETAILS


def sel_outcome(reason: str, detail: str = "") -> str:
    """``denied`` for a policy refusal, ``allowed`` for anything else."""
    return "denied" if is_policy_refusal(reason, detail) else "allowed"


def summary_outcome(summary: dict[str, object]) -> tuple[str, str]:
    """``(outcome, error)`` for a ``FileDiffSummary``; pops :data:`REFUSAL_KEY` from it.

    *error* is what the audit names: ``reason:detail``, or the reason alone when
    there is no detail or the reason is classified whole (a driver refusal's detail
    quotes repository config, not a code).
    """
    refused = summary.pop(REFUSAL_KEY, None)
    if isinstance(refused, (list, tuple)) and len(refused) == 2:
        reason, detail = str(refused[0]), str(refused[1])
    else:
        reason = str(summary.get("reason", "") or "")
        detail = str(summary.get("reason_detail", "") or "")
    return sel_outcome(reason, detail), audit_error(reason, detail)


def audit_error(reason: str, detail: str = "") -> str:
    """The ``error`` field of the audit row for *reason* and *detail*."""
    if not detail or reason in POLICY_REASONS:
        return reason
    return f"{reason}:{detail}"


__all__ = [
    "POLICY_DETAILS",
    "POLICY_REASONS",
    "REFUSAL_KEY",
    "audit_error",
    "is_policy_refusal",
    "sel_outcome",
    "summary_outcome",
]
