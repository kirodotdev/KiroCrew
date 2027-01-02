"""Hand a sandboxed ``gh`` child the sign-in token ``gh`` keeps in the Secret Service.

Sandboxed commands cannot reach the session bus, so a ``gh`` the gateway runs in a
sandbox cannot read a token ``gh auth login`` stored in the desktop keyring. For the
gateway's own two ``gh`` call sites, which could read that one token before, the
gateway reads it here, outside the sandbox, and passes it on as the variable ``gh``
reads first: the source-provider runner (standard tier) and the private app-source
fetch's ``gh`` step (strict tier, which already hands that same token to ``git``). No
other caller asks, so no agent shell and no other strict or cc child is handed it.

What is read, and what is not:

- only the item ``gh`` itself reads for a host's active account: service
  ``gh:<host>``, username ``""`` (``gh`` stores the active account's token there and
  under the account name);
- only when ``gh``'s own config holds no token for that host, because ``gh`` prefers
  a config token over the keyring and the child can read the config itself;
- only an item that is already unlocked: nothing here asks the keyring to unlock, so
  no prompt reaches the person, and every call carries ``NO_AUTO_START``
  (:mod:`kiro_crew.dbus_client`), so a keyring daemon that is not running is not
  started;
- the ``gh`` binary is never executed for this. It is a user-writable file, and
  running it outside the sandbox would run whatever replaced it outside the sandbox.

Every failure returns no token: the child then fails to sign in exactly as it would
with no keyring. Linux only; on other platforms ``gh`` reaches its own keychain.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping

from kiro_crew import platform_compat
from kiro_crew.bounded_read import bounded_read

logger = logging.getLogger(__name__)

_SECRETS_NAME = "org.freedesktop.secrets"
_SECRETS_PATH = "/org/freedesktop/secrets"
_SERVICE_INTERFACE = "org.freedesktop.Secret.Service"
_ITEM_INTERFACE = "org.freedesktop.Secret.Item"
_SESSION_INTERFACE = "org.freedesktop.Secret.Session"
#: The whole read, connect included, ends by this many seconds.
_BUDGET_SECS = 2.0
#: ``hosts.yml`` is a few hundred bytes; anything far larger is not gh's file.
_MAX_HOSTS_BYTES = 1 << 16
#: A token longer than this, or holding anything but printable ASCII, is not used.
_MAX_TOKEN_CHARS = 1024


def _gh_config_dir(environ: Mapping[str, str]) -> str:
    """The directory ``gh`` reads ``hosts.yml`` from, by gh's own precedence."""
    explicit = environ.get("GH_CONFIG_DIR", "")
    if explicit:
        return explicit
    xdg = environ.get("XDG_CONFIG_HOME", "")
    if xdg:
        return os.path.join(xdg, "gh")
    return os.path.join(environ.get("HOME") or os.path.expanduser("~"), ".config", "gh")


def config_holds_token(hosts_text: str, host: str) -> bool:
    """Whether ``hosts.yml`` text gives *host* a token of its own.

    ``gh`` writes this file itself, one top-level key per host with its fields
    indented below it. A host with an ``oauth_token`` field at the first indent is
    signed in from the file, and ``gh`` does not consult the keyring for it. Unknown
    layout reads as "no token", which only makes the keyring lookup run.
    """
    lines = hosts_text.splitlines()
    for index, line in enumerate(lines):
        if line.rstrip() != f"{host}:":
            continue
        indent: int | None = None
        for field in lines[index + 1 :]:
            if not field.strip() or field.lstrip().startswith("#"):
                continue
            width = len(field) - len(field.lstrip(" "))
            if width == 0:
                break
            if indent is None:
                indent = width
            if width == indent and field.strip().split(":", 1)[0] == "oauth_token":
                return bool(field.split(":", 1)[1].strip())
        return False
    return False


def _read_hosts(environ: Mapping[str, str]) -> str:
    path = os.path.join(_gh_config_dir(environ), "hosts.yml")
    try:
        with open(path, "rb") as fh:
            data = bounded_read(fh, _MAX_HOSTS_BYTES + 1)
    except OSError:
        return ""
    if len(data) > _MAX_HOSTS_BYTES:
        return ""
    return data.decode("utf-8", errors="replace")


def _usable_token(raw: object) -> str:
    if not isinstance(raw, (bytes, bytearray)):
        return ""
    try:
        token = bytes(raw).decode("ascii").strip()
    except UnicodeDecodeError:
        return ""
    if not token or len(token) > _MAX_TOKEN_CHARS or not token.isprintable() or " " in token:
        return ""
    return token


def _keyring_token(host: str, environ: Mapping[str, str]) -> str:
    """The unlocked Secret Service item ``gh`` reads for *host*, or ``""``."""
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
                    ({"service": f"gh:{host}", "username": ""},),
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
                    token = _usable_token(secret[2])
                    if token:
                        return token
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
            logger.debug("the gh keyring token could not be read; the child signs in without it")
        finally:
            conn.close()
        return ""
    return ""


def gh_keyring_token_env(host: str, child_env: Mapping[str, str]) -> dict[str, str]:
    """``{variable: token}`` to add to *child_env*, a sandboxed ``gh`` bound to *host*.

    ``GH_TOKEN`` for github.com and ``*.ghe.com``, ``GH_ENTERPRISE_TOKEN`` for any other host (the
    caller pins the child to that host with ``GH_HOST``). Empty off Linux, when
    *child_env* already carries a token ``gh`` would use for *host*, when ``gh``'s
    config (found through *child_env*, as the child finds it) holds one, or when the
    keyring has no unlocked item for it. The bus is the gateway's own.
    """
    if not platform_compat.IS_LINUX or not host:
        return {}
    # ``gh`` reads ``GH_TOKEN`` for github.com and for GitHub Enterprise Cloud tenants
    # (``<tenant>.ghe.com``), and ``GH_ENTERPRISE_TOKEN`` for a server install.
    folded = host.casefold()
    public = folded == "github.com" or folded.endswith(".ghe.com")
    names = (
        ("GH_TOKEN", "GITHUB_TOKEN")
        if public
        else ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
    )
    if any(child_env.get(name) for name in names):
        return {}
    if config_holds_token(_read_hosts(child_env), host):
        return {}
    token = _keyring_token(host, os.environ)
    if not token:
        return {}
    return {names[0]: token}
