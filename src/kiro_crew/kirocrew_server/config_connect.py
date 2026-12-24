"""The ``connect`` section of the server's config: where a client sign-in may return to.

A Kiro Crew client connects to this server by sending the person to
``/connect`` (:mod:`~kiro_crew.kirocrew_server.connect`), which hands a one-time
code back to the client's ``redirect_uri``. A loopback ``http`` address (the
client's own gateway on the person's machine) and the paste-a-code answer
(``urn:ietf:wg:oauth:2.0:oob``) are always allowed. Any other address must be
listed here, exactly::

    "connect": {"redirect_uris": ["https://console.example.com/kiro/connected"]}

The key is optional and lives in ``server.json`` only: which addresses may
receive a sign-in code is an access decision the operator makes before anyone
signs in, like ``public_url``.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from kiro_crew.kirocrew_server.config import ConfigError, ConnectSettings, _known, _obj, _strings

MAX_REDIRECT_URIS = 16
MAX_REDIRECT_URI_CHARS = 512


def connect_settings(raw: Any) -> ConnectSettings:
    """Read ``connect``; raises :class:`ConfigError` naming the bad field."""
    data = _obj(raw, "connect")
    _known(data, "connect", ("redirect_uris",))
    uris = _strings(data, "redirect_uris", "connect")
    if len(uris) > MAX_REDIRECT_URIS:
        raise ConfigError(f"connect.redirect_uris holds at most {MAX_REDIRECT_URIS} addresses")
    for uri in uris:
        try:
            parts = urlsplit(uri)
            parts.port  # raises ValueError for a port that is not a number
        except ValueError as exc:
            raise ConfigError("connect.redirect_uris entries must be https:// URLs") from exc
        if (
            len(uri) > MAX_REDIRECT_URI_CHARS
            or parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.fragment
        ):
            raise ConfigError(
                "connect.redirect_uris entries must be https:// URLs with no user info or "
                f"fragment, at most {MAX_REDIRECT_URI_CHARS} characters"
            )
    return ConnectSettings(redirect_uris=uris)
