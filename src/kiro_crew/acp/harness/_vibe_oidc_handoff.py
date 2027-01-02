"""Hand a sandboxed ``vibe-acp`` child the OIDC token bundle vibe keeps in the Secret Service.

mistral-vibe >= 3.1 deprecates the old ``~/.vibe/.env`` API-key tokens: after the
app update the sign-in is OIDC (``~/.vibe/auth_mechanism.json`` says
``"mechanism": "oidc"``) and the token bundle lives in the OS keyring under
service ``ai.mistral.vibe.oidc``, entry ``cli-oidc:v1:tokens`` -- or, when no
keyring backend exists, in the file store ``$VIBE_HOME/oidc_tokens.json``.

Crew's sandbox masks the session D-Bus for every spawn, so a ``vibe-acp`` child
cannot reach Secret Service and, with no keyring backend, resolves the FILE
store -- which is empty on a keyring-only machine. The child then answers
``session/new`` with "Sign in to Mistral to continue." even though the host is
signed in. For this one harness's spawn the gateway therefore materializes the
file store on the HOST before launching: read the already-unlocked keyring item
(never unlock, never auto-start a daemon -- same rules as
:mod:`kiro_crew.gh_keyring_handoff`) and write it to
``$VIBE_HOME/oidc_tokens.json`` mode 0600, then seed ``VIBE_TOKEN_STORE=file``
into the child's environment so the child deterministically reads that file.

What is read, and what is not:

- only the item vibe itself reads: service ``ai.mistral.vibe.oidc``, username
  ``cli-oidc:v1:tokens`` (pinned from the installed mistral-vibe 3.2.3,
  ``vibe/setup/auth/_oidc_credentials.py``; the gateway never imports the
  harness's own package);
- only an item that is already unlocked: nothing here asks the keyring to
  unlock, so no prompt reaches the person, and the search is over unlocked
  items only, so a locked collection reads as absent;
- only when OIDC is the active mechanism AND the file store holds no bundle
  yet -- a host that already uses the file store is left untouched;
- never in API-key mode: with no ``auth_mechanism.json`` (or
  ``"mechanism": "api_key"``) the ``.env`` key / ``MISTRAL_API_KEY`` env route
  needs no keyring and no handoff.

Every failure returns ``False``: the child then fails to sign in exactly as it
would with no keyring, which fails closed. Linux only; on other platforms vibe
reaches its own keychain.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from kiro_crew import platform_compat, secret_service_read
from kiro_crew.bounded_read import bounded_read

logger = logging.getLogger(__name__)

#: Keyring coordinates of vibe's CLI OIDC bundle (mistral-vibe >= 3.1).
_KEYRING_SERVICE = "ai.mistral.vibe.oidc"
_KEYRING_ENTRY = "cli-oidc:v1:tokens"

#: A token bundle is a few kilobytes of JSON; anything far larger is not vibe's.
_MAX_BUNDLE_BYTES = 1 << 16
#: ``auth_mechanism.json`` is a few dozen bytes.
_MAX_MECHANISM_BYTES = 1 << 12

#: File-store format of ``vibe.utils.token_store.FileTokenStore``.
_FILE_FORMAT_VERSION = 1

#: The env var the child reads to pin the file store (``VIBE_TOKEN_STORE``).
TOKEN_STORE_ENV_VAR = "VIBE_TOKEN_STORE"


def vibe_home(environ: Mapping[str, str]) -> Path:
    """The vibe home *environ* names: ``$VIBE_HOME``, else ``~/.vibe``."""
    override = environ.get("VIBE_HOME", "").strip()
    if override:
        return Path(override)
    return Path(environ.get("HOME") or os.path.expanduser("~")) / ".vibe"


def oidc_mechanism_active(home: Path) -> bool:
    """Whether ``auth_mechanism.json`` in *home* selects OIDC sign-in."""
    try:
        with open(home / "auth_mechanism.json", "rb") as fh:
            data = bounded_read(fh, _MAX_MECHANISM_BYTES + 1)
    except OSError:
        return False
    if len(data) > _MAX_MECHANISM_BYTES:
        return False
    try:
        payload = json.loads(data.decode("utf-8"))
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("mechanism") == "oidc"


def file_store_holds_bundle(home: Path) -> bool:
    """Whether ``oidc_tokens.json`` in *home* already carries the OIDC bundle."""
    try:
        with open(home / "oidc_tokens.json", "rb") as fh:
            data = bounded_read(fh, _MAX_BUNDLE_BYTES + 1)
    except OSError:
        return False
    if len(data) > _MAX_BUNDLE_BYTES:
        return False
    try:
        payload = json.loads(data.decode("utf-8"))
    except ValueError:
        return False
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("entries"), dict)
        and isinstance(payload["entries"].get(_KEYRING_ENTRY), str)
    )


def _usable_bundle(raw: object) -> str:
    """A JSON token bundle as text, or ``""`` for anything else."""
    if not isinstance(raw, (bytes, bytearray)):
        return ""
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return ""
    if not text or len(text) > _MAX_BUNDLE_BYTES:
        return ""
    try:
        json.loads(text)
    except ValueError:
        return ""
    return text


def _keyring_bundle(environ: Mapping[str, str]) -> str:
    """The unlocked Secret Service item vibe reads, or ``""``. Linux only.

    The wire loop is the one both credential handoffs run
    (:mod:`kiro_crew.secret_service_read`); this handoff names the item vibe
    itself reads and the shape a usable OIDC bundle has.
    """
    return secret_service_read.read_unlocked_item(
        {"service": _KEYRING_SERVICE, "username": _KEYRING_ENTRY}, _usable_bundle, environ
    )


def _write_file_store(home: Path, bundle: str) -> bool:
    """Write *bundle* into ``$VIBE_HOME/oidc_tokens.json`` atomically, mode 0600."""
    path = home / "oidc_tokens.json"
    payload = json.dumps(
        {"version": _FILE_FORMAT_VERSION, "entries": {_KEYRING_ENTRY: bundle}},
        sort_keys=True,
    ).encode("utf-8")
    try:
        home.mkdir(parents=True, exist_ok=True)
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- $VIBE_HOME holds OIDC credential material, 0o700 is the intended restriction, not a permissive default
        os.chmod(home, 0o700)
        fd, tmp = tempfile.mkstemp(dir=str(home), prefix=".oidc_tokens.", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except OSError:
        logger.debug("could not materialize the vibe OIDC file store at %s", path)
        return False


def prepare_oidc_file_store(environ: Mapping[str, str]) -> bool:
    """Whether a ``vibe-acp`` spawn should be seeded ``VIBE_TOKEN_STORE=file``.

    True when OIDC is the active mechanism AND the file store is usable by the
    sandboxed child: either it already holds a bundle, or the host's unlocked
    keyring item was copied into it now. False in API-key mode, on any read
    failure, and off Linux -- the child then resolves credentials exactly as it
    would without this handoff, which fails closed.
    """
    home = vibe_home(environ)
    if not oidc_mechanism_active(home):
        return False
    if file_store_holds_bundle(home):
        return True
    if not platform_compat.IS_LINUX:
        return False
    bundle = _keyring_bundle(environ)
    if not bundle:
        return False
    return _write_file_store(home, bundle)
