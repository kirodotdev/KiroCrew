"""Process-local registry of credential literals that must never reach logs.

Key-based redaction only catches values stored under a known field name.
Provider errors, exception text and URLs can carry the same credential under an
unexpected shape, so resolved secrets are registered here as literals and
masked wherever trace text is rendered.

The registry is intentionally small, bounded and never serialized. Entries are
kept in memory only for the lifetime of the process.
"""
from __future__ import annotations

import threading

# Shorter values are too likely to collide with ordinary text; real API keys,
# tokens and passwords are comfortably longer.
_MIN_SECRET_CHARS = 8
# Credentials are few per process. The bound prevents an adversarial provider
# configuration from turning redaction into unbounded memory growth.
_MAX_SECRETS = 64

_lock = threading.Lock()
_secrets: list[str] = []


def register_secret(value: object) -> None:
    """Remember a resolved credential literal for later trace redaction."""
    if not isinstance(value, str):
        return
    secret = value.strip()
    if len(secret) < _MIN_SECRET_CHARS:
        return
    with _lock:
        if secret in _secrets:
            return
        if len(_secrets) >= _MAX_SECRETS:
            _secrets.pop(0)
        _secrets.append(secret)


def redact_registered(value: str) -> str:
    """Replace every registered credential literal in ``value``."""
    with _lock:
        secrets = tuple(_secrets)
    for secret in sorted(secrets, key=len, reverse=True):
        value = value.replace(secret, "<redacted>")
    return value
