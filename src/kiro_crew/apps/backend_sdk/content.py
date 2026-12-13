"""Content checks: what the gateway's own scanners find in text an app already holds.

Each name answers about the caller's own string and rewrites nothing. They are for a
refusal, such as declining to serve or upload a file that carries a key, and for
writing the gateway's own placeholder where the app removed something itself. Text
that leaves the machine still goes through :func:`scrub_outbound`, the one redaction
pass, because neither check is a redactor and neither reads the active policy's
extra patterns.

Seam level 22 adds the gateway's pre-publish credential verdict and its hidden-character
pass over decoded JSON, which rewrites only the value the caller hands it.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from kiro_crew import security

__all__ = [
    "CREDENTIAL_PLACEHOLDER",
    "contains_credential_finding",
    "contains_exfiltration_url",
    "iter_credential_matches",
    "sanitize_json_values",
]

#: The text the gateway writes where it removed a credential. Bound from the
#: gateway's own ``security.REDACTED_CREDENTIAL_TAG``, so an app that excises a span
#: itself marks it exactly as the gateway's redactor does.
CREDENTIAL_PLACEHOLDER: str = security.REDACTED_CREDENTIAL_TAG


def iter_credential_matches(text: str) -> Iterator[re.Match[str]]:
    """Each credential-shaped run in *text*, as a match on *text*, in order.

    ``kiro_crew.security.iter_credential_matches``, looked up at call time: the
    gateway's credential pattern scan, linear in the length of *text*. It matches more
    than the redactor masks (an AWS access key ID is a match here and an identifier
    there), so use it to refuse content that carries one, and :func:`scrub_outbound`
    to send text. ``any(iter_credential_matches(text))`` is the yes-or-no answer.
    """
    return security.iter_credential_matches(text)


def contains_exfiltration_url(text: str) -> bool:
    """Whether a URL in *text* looks like it carries data out, by the gateway's rules.

    ``kiro_crew.security.scan_exfiltration_urls``, looked up at call time, answered as
    a bool: a long, encoded or random-looking query, or a credential left in the URL,
    whatever its host. The private scan's warning strings quote part of the flagged
    URL, which is where an escaped token would sit, so only the answer is offered. It
    reads the edition's exempt hosts, and raises when they cannot be read: refuse the
    text when it does.
    """
    return bool(security.scan_exfiltration_urls(text))


def contains_credential_finding(text: str) -> bool:
    """Whether the gateway's pre-publish scan finds a hard credential in *text* (level 22).

    ``kiro_crew.deploy.scan``, looked up at call time, answered as a bool:
    ``scan_content`` and then ``is_credential_finding`` on each finding, the verdict
    the gateway's own deploy path blocks on and no override clears. The scan is wider
    than :func:`iter_credential_matches`: it also matches a private-key header,
    GitHub and vendor API key shapes, a base64-encoded AWS key id and a bare AWS
    secret beside its label. Only the verdict is offered, never the findings, whose
    snippets carry part of what matched.
    """
    from kiro_crew.deploy import scan

    return any(scan.is_credential_finding(found) for found in scan.scan_content(text))


def sanitize_json_values(value: Any) -> Any:
    """A copy of decoded JSON *value* with every string, keys included, sanitized (level 22).

    ``kiro_crew.validation.sanitize_json_values``, looked up at call time. An escape
    such as ``\\u200b`` is plain ASCII in the raw body and becomes a hidden character
    only once ``json.loads`` decodes it, after any check of the raw text ran, so walk
    a body a caller sent through this before acting on it: an invisible character
    inside a token defeats the redaction that would otherwise mask it. It returns a
    new value and changes nothing else; numbers, booleans and ``None`` are kept.
    """
    from kiro_crew import validation

    return validation.sanitize_json_values(value)
