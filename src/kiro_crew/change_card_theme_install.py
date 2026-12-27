"""The ``theme.install`` change card's kind row, parameter checks and stored failure field.

The card installs a theme pack from a local folder through the dashboard's own
Install Theme route. :func:`clean_params` keeps the proposal's path exactly as
that route reads it; :func:`kiro_crew.change_card_catalog_kinds.validate_params`
calls it for the kind, and the catalog's kind table reads :func:`row`.

This module is pure: it reads no file and imports the catalog lazily.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

#: Install a theme pack from a local folder. The card's apply step is the
#: dashboard's own Install Theme route; an agent never gets an install route or
#: a token of its own. GitHub and ZIP installs stay in Settings.
KIND_THEME_INSTALL = "theme.install"

# The ``theme.json`` fields a validation message can lead with. A theme card's
# failed press stores only one of these names, never the message, which can quote
# the pack's own text (a variables key, a file name).
_MESSAGE_FIELDS = frozenset({"name", "emoji", "dark", "light", "overlays", "topbar", "loaderIcons"})
_MESSAGE_FIELD_RE = re.compile(r"(?:theme\.json )?'?([A-Za-z]+)'?[\s:]")


def row() -> tuple[str, str, dict[str, Any], tuple[str, ...]]:
    """``(id, summary, params_schema, editable)`` for the catalog's kind table."""
    source = {
        "type": "object",
        "properties": {"type": {"type": "string", "enum": ["local"]}, "path": {"type": "string"}},
        "required": ["type", "path"],
        "additionalProperties": False,
    }
    schema = {
        "type": "object",
        "properties": {"source": source},
        "required": ["source"],
        "additionalProperties": False,
    }
    return (
        KIND_THEME_INSTALL,
        "Install or update a theme pack from a local folder. The card shows "
        "the manifest identity and declared level; Settings validates the full "
        "pack when the user presses the button. Nothing is installed until then. "
        "`source` is {type: 'local', path}, with an absolute path or one that starts with ~/. "
        "GitHub and ZIP installs remain available in Settings.",
        schema,
        (),
    )


def message_field(message: str) -> str | None:
    """The known ``theme.json`` field a validation *message* leads with, else ``None``."""
    match = _MESSAGE_FIELD_RE.match(message)
    return match.group(1) if match and match.group(1) in _MESSAGE_FIELDS else None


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
