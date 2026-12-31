"""An organization's own network or key rule refusing Kiro, told from typed data.

Such a refusal looks like a refused sign-in, but signing in again does not
help: connecting to the organization's network can, or its admin. The services name a
machine-readable ``reason`` beside the error code for it. A person who declines the sign-in, an expired code and a revoked
sign-in name none, so the message text is never read.
"""

from __future__ import annotations

import json

#: The rule and the steps, after a lead that names what failed.
ORGANIZATION_BLOCKED_WHY = (
    "your organization's security rules don't allow this connection to Kiro. Connect to "
    "your organization's network or VPN, then try again. If that doesn't help, ask your "
    "admin to allow Kiro."
)
#: What a chat and a messaging channel say. The dashboard translates each of these.
ORGANIZATION_BLOCKED_TEXT = f"Your message failed because {ORGANIZATION_BLOCKED_WHY}"
#: What a sign-in says.
ORGANIZATION_BLOCKED_SIGN_IN_TEXT = f"You can't sign in because {ORGANIZATION_BLOCKED_WHY}"
#: The code the sign-in answers carry for it.
ORGANIZATION_BLOCKED_CODE = "organization_blocked"
#: The code and the text of a refused profile change, as a refusal's arguments.
ORGANIZATION_BLOCKED_PROFILE_CHANGE = (
    ORGANIZATION_BLOCKED_CODE,
    f"You can't change your profile because {ORGANIZATION_BLOCKED_WHY}",
)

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
