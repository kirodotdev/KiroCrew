"""The ``theme.install`` change card's parameter checks.

The card installs a theme pack from a local folder through the dashboard's own
Install Theme route. :func:`clean_params` keeps the proposal's path exactly as
that route reads it; :func:`kiro_crew.change_card_catalog_kinds.validate_params`
calls it for the kind.

This module is pure: it validates parameters only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def clean_params(params: dict[str, Any]) -> dict[str, Any]:
    """The one ``theme.install`` parameter: ``source: {type: local, path}``."""
    from kiro_crew.change_card_catalog_kinds import _only

    _only(params, {"source"})
    return {"source": _theme_source(params)}


def _theme_text(params: dict[str, Any], key: str, *, max_len: int) -> str:
    """A path exactly as given (no ``strip``), for ``theme.install``.

    Install Theme passes the user's text to ``Path`` unchanged, so the card must
    not normalise a value into one the installer would read differently.
    """
    from kiro_crew.change_card_catalog_kinds import _fail

    value = params.get(key)
    if not isinstance(value, str):
        raise _fail("invalid_param", f"'{key}' must be a string")
    if not value.strip():
        raise _fail("invalid_param", f"'{key}' must not be empty")
    if len(value) > max_len:
        raise _fail("invalid_param", f"'{key}' must be at most {max_len} characters")
    if any(ord(ch) < 0x20 for ch in value):
        raise _fail("invalid_param", f"'{key}' has control characters")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _fail("invalid_param", f"'{key}' has characters that are not valid UTF-8") from None
    return value


def _theme_source(params: dict[str, Any]) -> dict[str, Any]:
    """A local-folder source, checked exactly as the install route checks it."""
    from kiro_crew.change_card_catalog_kinds import _fail, _only

    source = params.get("source")
    if not isinstance(source, dict):
        raise _fail("invalid_param", "'source' must be an object")
    _only(source, {"type", "path"}, "source")
    if source.get("type") != "local":
        raise _fail("invalid_param", "'source.type' must be 'local'")
    path = _theme_text(source, "path", max_len=4096)
    # The proposing agent's working folder is not the gateway's, so a relative
    # path, a Windows path with no drive, or another account's ``~name`` would
    # name a folder the agent never meant. Judged on the text alone: this runs on
    # the event loop, where a ``~name`` lookup could block. Settings keeps its own rule.
    if not (Path(path).is_absolute() or Path(path).parts[:1] == ("~",)):
        raise _fail("invalid_param", "'source.path' must be absolute or start with '~/'")
    return {"type": "local", "path": path}
