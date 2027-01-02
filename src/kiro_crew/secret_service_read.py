"""The one Secret Service read both credential handoffs run.

A sandboxed child cannot reach the session bus, so for the two CLIs whose
sign-in token lives in the desktop keyring -- ``gh`` (its account token) and
``vibe-acp`` (its OIDC bundle) -- the gateway reads the already-unlocked item
here, on the host, and hands it to the child by other means
(:mod:`kiro_crew.gh_keyring_handoff`,
:mod:`kiro_crew.acp.harness._vibe_oidc_handoff`). The wire shape is one loop --
open a session, search by attributes, read the first item the caller's
validator accepts, close -- so it lives once, keyed by the search attributes
and the validator of the calling handoff.

What is read, and what is not:

- only an item that is already unlocked: nothing here asks the keyring to
  unlock, and every call carries ``NO_AUTO_START``
  (:mod:`kiro_crew.dbus_client`), so a keyring daemon that is not running is
  not started;
- nothing is logged off a reply: a reply can carry what the keyring holds.

Every failure returns ``""``: the caller's child then signs in exactly as it
would with no keyring. Linux only; callers gate the platform themselves.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

_SECRETS_NAME = "org.freedesktop.secrets"
_SECRETS_PATH = "/org/freedesktop/secrets"
_SERVICE_INTERFACE = "org.freedesktop.Secret.Service"
_ITEM_INTERFACE = "org.freedesktop.Secret.Item"
_SESSION_INTERFACE = "org.freedesktop.Secret.Session"

#: The whole read, connect included, ends by this many seconds.
_BUDGET_SECS = 2.0


def read_unlocked_item(
    attributes: Mapping[str, str], usable: Callable[[object], str], environ: Mapping[str, str]
) -> str:
    """The first already-unlocked Secret Service item matching *attributes* whose
    payload *usable* accepts, or ``""``."""
    # Call-time import: the D-Bus client is only needed on this path.
    from kiro_crew import dbus_client, dbus_wire

    uid = platform_compat.effective_uid()
    deadline = time.monotonic() + _BUDGET_SECS
    for address in dbus_client.session_bus_addresses(environ, uid=uid):
        try:
            conn = dbus_client.connect(address, uid=uid, deadline=deadline)
        except dbus_client.DBusError:
            continue
        try:
            _output, session = conn.call(
                _SECRETS_NAME,
                _SECRETS_PATH,
                _SERVICE_INTERFACE,
                "OpenSession",
                "sv",
                ("plain", dbus_wire.Variant("s", "")),
                deadline=deadline,
            )
            try:
                unlocked, _locked = conn.call(
                    _SECRETS_NAME,
                    _SECRETS_PATH,
                    _SERVICE_INTERFACE,
                    "SearchItems",
                    "a{ss}",
                    (dict(attributes),),
                    deadline=deadline,
                )
                for item in unlocked:
                    (secret,) = conn.call(
                        _SECRETS_NAME,
                        item,
                        _ITEM_INTERFACE,
                        "GetSecret",
                        "o",
                        (session,),
                        deadline=deadline,
                    )
                    payload = usable(secret[2])
                    if payload:
                        return payload
            finally:
                # Best effort: the session also ends with the connection.
                try:
                    conn.call(
                        _SECRETS_NAME,
                        session,
                        _SESSION_INTERFACE,
                        "Close",
                        deadline=deadline,
                    )
                except dbus_client.DBusError:
                    pass
        except (dbus_client.DBusError, ValueError, TypeError, IndexError, KeyError):
            # No values in the log: a reply can carry what the keyring holds.
            logger.debug("the Secret Service item could not be read; the child signs in without it")
        finally:
            conn.close()
    return ""
