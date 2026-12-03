"""The organization's model gateway and the user's gateway key, for application code.

The dashboard reaches the KAS gateway state and key writes here, not in the ACP layer
(``kiro_crew.acp.kas_gateway_key`` owns them). Spec: acp-client.md, "KAS
model-gateway key".
"""

from __future__ import annotations

from kiro_crew.acp.kas_gateway_key import (
    REASON_FAILED,
    REASON_KEY_FILE_UNREADABLE,
    REASON_KEY_FILE_UNWRITABLE,
    REASON_NO_AGENT,
    REASON_REFUSED,
    KeyWriteError,
    current_status,
    is_secure_url,
    remove_key,
    set_key,
    snapshot,
    url_digest,
)

__all__ = [
    "REASON_FAILED",
    "REASON_KEY_FILE_UNREADABLE",
    "REASON_KEY_FILE_UNWRITABLE",
    "REASON_NO_AGENT",
    "REASON_REFUSED",
    "KeyWriteError",
    "current_status",
    "is_secure_url",
    "remove_key",
    "set_key",
    "snapshot",
    "url_digest",
]
