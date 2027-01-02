"""The rule for a session key a request names in its body beside its ``X-Session-Key``.

The header is the key ``token_auth``'s peer check read; a body key is the caller's
own word. The computer-use invoke route and the browser routes take the session
they act for from the body, so they hold it to the header with this one rule.
"""

from __future__ import annotations


def session_key_mismatch(declared: str, named: str, *, unresolved_prefix: str) -> str:
    """Why the body's *named* key is refused against the *declared* header, or ``""``.

    Refused: a body key that differs from the header, and a body key with no header
    unless it is the shim's unresolved placeholder.
    """
    if declared and named and named != declared:
        return "the body's session_key is not the X-Session-Key the request declared"
    if named and not declared and not named.startswith(unresolved_prefix):
        return "a session_key in the body needs the same X-Session-Key header"
    return ""
