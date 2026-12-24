"""Secrets the server keeps for people, sealed at rest.

Some credentials reach the server through its own UI or API rather than through
``server.json``: an identity provider's client secret an admin types into the
settings screen, or a snapshot's key. Those are kept in the database sealed with AES-256-GCM under a key that
lives beside the database, never in it, so a copied ``state.db`` alone reveals
no credential.

* The key is ``keys/secret-box.key`` under the server home (32 random bytes,
  owner-only), created on first use. ``KIROCREW_SERVER_SECRET_KEY`` (a
  ``env:`` or ``file:`` reference resolved by :func:`~.config.resolve_secret`,
  holding the key as base64) wins over the file, for a deployment that keeps
  the key in a secret manager rather than on the volume.
* Every sealed value is bound to a *context* (its purpose and owner, such as
  ``member-kiro-key:m-...``) as associated data, so a value copied from one row
  to another does not open.
* A sealed value is the text ``v1.`` + base64url(nonce || ciphertext), safe in a
  TEXT column and in JSON.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import threading
from pathlib import Path
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from kiro_crew.owner_only_files import mkdirs_owner_only, restrict_file_to_owner_soft

KEY_DIR = "keys"
KEY_FILE = "secret-box.key"
KEY_ENV = "KIROCREW_SERVER_SECRET_KEY"
_PREFIX = "v1."
_NONCE_BYTES = 12
_KEY_BYTES = 32
#: The longest plain value sealed; a credential longer than this is not one.
MAX_PLAIN_CHARS = 16384


class SecretBoxError(Exception):
    """A value that cannot be sealed or opened; the message never holds the value."""


def _decode_key(text: str) -> bytes:
    try:
        raw = base64.b64decode(text.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise SecretBoxError(f"{KEY_ENV} must name a base64 key") from None
    if len(raw) != _KEY_BYTES:
        raise SecretBoxError(f"{KEY_ENV} must name a {_KEY_BYTES}-byte key")
    return raw


def _key_from_file(home: Path) -> bytes:
    directory = Path(home) / KEY_DIR
    path = directory / KEY_FILE
    if path.exists():
        raw = path.read_bytes()
        if len(raw) != _KEY_BYTES:
            raise SecretBoxError(f"{path} is not a secret box key")
        return raw
    mkdirs_owner_only(directory)
    raw = os.urandom(_KEY_BYTES)
    # O_EXCL: two processes starting together agree on whichever key landed first.
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _key_from_file(home)
    with os.fdopen(fd, "wb") as handle:
        handle.write(raw)
    restrict_file_to_owner_soft(path)
    return raw


class SecretBox:
    """Seals and opens short secrets under the server's key; thread-safe."""

    def __init__(self, key: bytes) -> None:
        if len(key) != _KEY_BYTES:
            raise SecretBoxError("a secret box key is 32 bytes")
        self._aead = AESGCM(key)
        # A key of its own, so that a mark says nothing about the sealing key.
        self._mark_key = hmac.digest(key, b"kirocrew-server marks", "sha256")

    def __repr__(self) -> str:
        return "<SecretBox>"

    @classmethod
    def for_home(cls, home: Path, environ: Optional[dict[str, str]] = None) -> "SecretBox":
        env = os.environ if environ is None else environ
        reference = env.get(KEY_ENV, "").strip()
        if reference:
            from kiro_crew.kirocrew_server.config import ConfigError, resolve_secret

            try:
                return cls(_decode_key(resolve_secret(reference)))
            except ConfigError as exc:
                raise SecretBoxError(f"{KEY_ENV}: {exc}") from None
        with _FILE_LOCK:
            return cls(_key_from_file(home))

    def mark(self, text: str, context: str) -> str:
        """A mark only this server's key makes on ``text``, the same each time."""
        said = f"{context}\n{text}".encode("utf-8")
        return hmac.new(self._mark_key, said, "sha256").hexdigest()

    def seal(self, plain: str, context: str) -> str:
        if not isinstance(plain, str) or not plain or len(plain) > MAX_PLAIN_CHARS:
            raise SecretBoxError("a sealed value is 1 to 16384 characters")
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plain.encode("utf-8"), context.encode("utf-8"))
        return _PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")

    def open(self, sealed: str, context: str) -> str:
        if not isinstance(sealed, str) or not sealed.startswith(_PREFIX):
            raise SecretBoxError("not a sealed value")
        try:
            blob = base64.urlsafe_b64decode(sealed[len(_PREFIX) :].encode("ascii"))
            plain = self._aead.decrypt(
                blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], context.encode("utf-8")
            )
        except (binascii.Error, ValueError, InvalidTag):
            raise SecretBoxError("the sealed value does not open with this server's key") from None
        return plain.decode("utf-8")


def hint(plain: str) -> str:
    """The last four characters, for telling two stored values apart; never more."""
    return "…" + plain[-4:] if len(plain) >= 12 else "…"


_FILE_LOCK = threading.Lock()
