"""TLS for the direct tailnet listener, with the certificate Tailscale issues.

The direct listener names a person by the TCP peer of the connection, so it reads no
forwarded header and needs no proof about a proxy. Over plain HTTP a phone browser
withholds the microphone, the clipboard and web push; over HTTPS it does not. This
module has the daemon issue the certificate for this machine's MagicDNS name
(``tailscale cert``) and loads it into a new :class:`ssl.SSLContext`, off the event
loop. The listener asks again each day and, when the certificate changed, rebinds its
HTTPS sites on the new context.

The key is a credential. Both files live in the data home's top-level ``tailnet-tls``
leaf, which the sandbox masks (``sandbox_leaves._CREW_HIDDEN_LEAVES``).
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from dataclasses import dataclass
from pathlib import Path

from kiro_crew import _ssl_compat, owner_only_files, platform_compat
from kiro_crew.dashboard import tailnet_serve
from kiro_crew.executors import subprocess_executor

logger = logging.getLogger(__name__)

#: How often the daemon is asked for the certificate again. It answers from its cache
#: until the certificate is close to expiry, so a day is cheap and far inside the
#: validity.
RENEW_INTERVAL_SECS = 24 * 60 * 60

#: A port the owner can bind without privileges.
MIN_PORT = 1024
_TLS_DIR = ("tailnet-tls",)


def _files() -> tuple[Path, Path]:
    """``(certificate, key)`` paths, with their private directory made."""
    from kiro_crew.config.loader import config_dir

    directory = config_dir().joinpath(*_TLS_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    platform_compat.chmod_safe(directory, 0o700)
    return directory / "cert.pem", directory / "key.pem"


def _issue(name: str) -> tuple[Path, Path] | None:
    """Have the daemon write the files for *name*; their paths, or ``None`` with the reason logged.

    Blocking. A directory that cannot be made, a daemon that refuses or a missing CLI
    each end here: HTTPS is optional, so none of them may stop the gateway.
    """
    try:
        cert, key = _files()
    except OSError as exc:
        logger.warning("tailnet direct HTTPS: no place to keep the certificate: %s", exc)
        return None
    result = tailnet_serve.issue_cert(name, str(cert), str(key))
    if not result.ok:
        logger.warning("tailnet direct HTTPS: no certificate for %s: %s", name, result.detail)
        return None
    owner_only_files.restrict_file_to_owner_soft(key)
    return cert, key


@dataclass(frozen=True)
class Certificate:
    """A server context loaded with one certificate, and that certificate's PEM bytes.

    Each context is built for one certificate and never loaded again, so a context a
    running site holds is never changed under it; a renewal brings a new one.
    """

    context: ssl.SSLContext
    pem: bytes


def _issue_and_load(name: str) -> Certificate | None:
    """Issue *name*'s certificate and load it into a new context. Blocking.

    The context is made here and shared with nothing until this returns, so loading
    it off the event loop races no handshake. No property of it is assigned: once the
    system trust store is injected (:func:`~kiro_crew._ssl_compat.server_context`), a
    setter such as ``minimum_version`` recurses. A server context already refuses a
    protocol older than TLS 1.2.
    """
    files = _issue(name)
    if files is None:
        return None
    cert, key = files
    try:
        pem = cert.read_bytes()
        context = _ssl_compat.server_context()
        context.load_cert_chain(str(cert), str(key))
    except (OSError, ssl.SSLError) as exc:
        logger.warning("tailnet direct HTTPS: certificate for %s did not load: %s", name, exc)
        return None
    return Certificate(context, pem)


async def load(name: str) -> Certificate | None:
    """MagicDNS *name*'s certificate in a new server context, or ``None`` with the reason logged.

    The daemon call and the load both run in the executor.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(subprocess_executor(), _issue_and_load, name)


__all__ = ["MIN_PORT", "RENEW_INTERVAL_SECS", "Certificate", "load"]
