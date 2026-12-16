"""The ``theme.install`` change card's parameter checks.

The card installs a theme pack from a local folder, a github.com URL or a ``.zip``
path through the dashboard's own Install Theme route. :func:`clean_params` checks a
proposal's ``source`` exactly as that route reads it and keeps ``select`` a boolean;
:func:`kiro_crew.change_card_catalog_kinds.validate_params` calls it for the kind.

This module is pure: it validates parameters only.
"""

from __future__ import annotations

from typing import Any


def clean_params(params: dict[str, Any]) -> dict[str, Any]:
    """The ``theme.install`` parameters a card may carry: ``source`` and ``select``."""
    from kiro_crew.change_card_catalog_kinds import _fail, _only

    _only(params, {"source", "select"})
    select = params.get("select", False)
    if not isinstance(select, bool):
        raise _fail("invalid_param", "'select' must be a boolean")
    return {"source": _theme_source(params), "select": select}


def _theme_text(params: dict[str, Any], key: str, *, max_len: int) -> str:
    """A path or URL exactly as given (no ``strip``), for ``theme.install``.

    Install Theme passes the user's text to ``Path``/``urlparse`` unchanged, so
    the card must not normalise a value into one the installer would read
    differently.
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
    return value


def _theme_source(params: dict[str, Any]) -> dict[str, Any]:
    """A ``theme.install`` source, checked exactly as the install route checks it."""
    from kiro_crew.change_card_catalog_kinds import _fail, _only

    source = params.get("source")
    if not isinstance(source, dict):
        raise _fail("invalid_param", "'source' must be an object")
    stype = source.get("type")
    if stype == "local":
        _only(source, {"type", "path"}, "source")
        return {"type": "local", "path": _theme_text(source, "path", max_len=4096)}
    if stype == "github":
        _only(source, {"type", "url"}, "source")
        url = _theme_text(source, "url", max_len=2048)
        from kiro_crew.dashboard.theme_validate import _theme_github_url_error

        error = _theme_github_url_error(url)
        if error is not None:
            raise _fail("invalid_param", error)
        return {"type": "github", "url": url}
    if stype == "zip":
        _only(source, {"type", "path"}, "source")
        return {"type": "zip", "path": _theme_text(source, "path", max_len=4096)}
    raise _fail("invalid_param", "'source.type' must be 'local', 'github' or 'zip'")
