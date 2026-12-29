"""An organization's own network or key rule refusing Kiro, told from typed data.

Such a refusal looks like a refused sign-in, but signing in again does not
help: connecting to the organization's network can, or its admin. The services name a
machine-readable ``reason`` beside the error code for it. A person who declines the sign-in, an expired code and a revoked
sign-in name none, so the message text is never read.
"""

from __future__ import annotations

import json

#: What every surface says. The dashboard translates it.
ORGANIZATION_BLOCKED_TEXT = (
    "Your organization's security settings are blocking Kiro. If you're not on your "
    "organization's network or VPN, connect and try again. If that doesn't help, ask your "
    "admin to allow Kiro."
)
#: The code the sign-in answers carry for it.
ORGANIZATION_BLOCKED_CODE = "organization_blocked"
#: Both, as a refusal's arguments.
ORGANIZATION_BLOCKED = (ORGANIZATION_BLOCKED_CODE, ORGANIZATION_BLOCKED_TEXT)

#: How every key rule's reason starts, in any case (``KMS_AccessDeniedException``).
_KEY_REASON_PREFIX = "kms"


def blocked_by_organization(body: object) -> bool:
    """Whether an error *body* (parsed, or its JSON text) names an organization's rule."""
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except (ValueError, RecursionError):
            return False
    if not isinstance(body, dict):
        return False
    reason = body.get("reason")
    if not isinstance(reason, str) or not reason:
        return False
    return body.get("error") == "access_denied" or reason.lower().startswith(_KEY_REASON_PREFIX)
