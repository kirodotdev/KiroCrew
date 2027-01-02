"""Seal a Kiro API key to a key pair a new host made, and open it on that host.

The cloud launcher reaches a new host through ``ssm send-command``, and AWS keeps what
that call carries (its parameters and its output) in the account's command history. So
the key never travels there in the clear: the host makes an X25519 key pair and prints
only the public half, the gateway seals the key to it, and the host opens the payload
with the private half, which it deletes first. AWS then holds a public key and a payload
nothing it keeps can open. ``cloud/api_key_handoff.py`` drives the two commands, and
``cli_kas_api_key.py`` is the host's half.

An attached host gets the pods' key the same way (``apps/host_pods_key.py``), sealed as a
:func:`pod_pack`: this file is one of the host job's files (``host_pod_scripts.JOB_FILES``),
and ``host_pod_key.py`` opens the pack with the driver's Python, so it imports nothing of
Kiro Crew and needs only ``cryptography``.

The seal: an ephemeral X25519 key, HKDF-SHA256 over the shared secret with both public
keys in its ``info`` (so a payload made for an older receive key does not open), then
AES-256-GCM. The payload is ``base64url(version || ephemeral public key || nonce ||
ciphertext)`` without padding, which is safe to put in a shell word.

Nothing here logs, and no exception text holds the key or the private key.
"""

from __future__ import annotations

import base64
import json
import os

#: The payload format this module writes and reads.
VERSION = 1
#: What the box prints before the public key on its one output line.
RECEIVE_PREFIX = "api-key-receive: "
#: Binds the derived key and the ciphertext to this one use.
_CONTEXT = b"kirocrew-kiro-api-key-v1"
_PUBLIC_LEN = 32
_NONCE_LEN = 12
#: Two sealed keys of the longest allowed length, with room to spare; refuses a paste.
MAX_PAYLOAD_CHARS = 16384


class SealError(ValueError):
    """A payload or a public key that cannot be used. The text never holds a secret."""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str, what: str) -> bytes:
    text = text.strip()
    if not text or len(text) > MAX_PAYLOAD_CHARS:
        raise SealError(f"the {what} is empty or too long")
    if any(not (ch.isalnum() or ch in "-_") for ch in text):
        raise SealError(f"the {what} is not base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        raise SealError(f"the {what} is not base64url") from None


def _derive(shared: bytes, ephemeral_public: bytes, receive_public: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=_CONTEXT + ephemeral_public + receive_public,
    ).derive(shared)


def new_receiver() -> tuple[bytes, str]:
    """A fresh key pair: ``(private key bytes, public key as base64url)``."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    private = X25519PrivateKey.generate()
    raw_private = private.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    raw_public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return raw_private, _b64e(raw_public)


def parse_receive_line(output: str) -> str:
    """The public key on the box's ``api-key-receive:`` line, or ``""`` when absent."""
    for line in (output or "").splitlines():
        line = line.strip()
        if line.startswith(RECEIVE_PREFIX):
            value = line[len(RECEIVE_PREFIX) :].strip()
            try:
                if len(_b64d(value, "public key")) == _PUBLIC_LEN:
                    return value
            except SealError:
                return ""
    return ""


def seal(secret: str, receive_public: str) -> str:
    """*secret* sealed to *receive_public* (base64url), as one base64url word."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    recv_raw = _b64d(receive_public, "public key")
    if len(recv_raw) != _PUBLIC_LEN:
        raise SealError("the public key is not an X25519 key")
    ephemeral = X25519PrivateKey.generate()
    eph_raw = ephemeral.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recv_raw))
    nonce = os.urandom(_NONCE_LEN)
    sealed = AESGCM(_derive(shared, eph_raw, recv_raw)).encrypt(
        nonce, secret.encode("utf-8"), _CONTEXT
    )
    return _b64e(bytes([VERSION]) + eph_raw + nonce + sealed)


def public_of(receive_private: bytes) -> str:
    """The base64url public half of the receive key whose private bytes are given."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    try:
        private = X25519PrivateKey.from_private_bytes(receive_private)
    except ValueError:
        raise SealError("the receive key on this host cannot be read") from None
    return _b64e(
        private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    )


def bundle(api_key: str, pod_key: str = "", pod_mode: str = "") -> str:
    """The text sealed for one hand-over: the bare key, or a JSON object with the pod key.

    The bare key stays the form when no pod key goes along, so a host that reads only
    that form keeps working. A key the Settings form accepts holds no ``"``, so it can
    never read as a JSON object, and :func:`unbundle` tells the two apart.
    """
    if not pod_key:
        return api_key
    return json.dumps({"kiro_api_key": api_key, "pod_key": pod_key, "pod_mode": pod_mode})


def unbundle(text: str) -> tuple[str, str, str]:
    """``(api_key, pod_key, pod_mode)`` from :func:`bundle`'s text; raises :class:`SealError`."""
    if not text.startswith("{"):
        return text, "", ""
    try:
        doc = json.loads(text)
    except ValueError:
        return text, "", ""
    if not isinstance(doc, dict) or not all(
        isinstance(doc.get(k), str) for k in ("kiro_api_key", "pod_key", "pod_mode")
    ):
        raise SealError("the sealed bundle is not in a format this Kiro Crew reads")
    return doc["kiro_api_key"], doc["pod_key"], doc["pod_mode"]


#: The keys of a pod pack's binding: the host job's run, the pod and the receive key.
POD_PACK_BINDING = ("run", "pod", "public")


def pod_pack(pod_key: str, pod_mode: str, *, run: str, pod: str, public: str) -> str:
    """The text sealed for an attached host: the pod key alone, bound to one wait.

    :func:`bundle`'s JSON form with an empty engine key, plus ``bound``: the host job's
    run id, the pod's name and the receive key's public half. The host opens it only in
    that run, for that pod, with that key (:func:`open_pod_pack`).
    """
    doc = json.loads(bundle("", pod_key, pod_mode)) if pod_key else {}
    if not doc:
        raise SealError("a pod pack carries a pod key")
    doc["bound"] = {"run": run, "pod": pod, "public": public}
    return json.dumps(doc)


def open_pod_pack(text: str, *, run: str, pod: str, public: str) -> tuple[str, str]:
    """``(pod_key, pod_mode)`` of :func:`pod_pack`'s *text* when it is bound to this wait.

    Raises :class:`SealError` for a pack that is not one, that carries an engine key, or
    whose binding names another run, pod or receive key.
    """
    api_key, pod_key, pod_mode = unbundle(text)
    try:
        bound = json.loads(text).get("bound")
    except (ValueError, AttributeError):
        bound = None
    if api_key or not pod_key or not isinstance(bound, dict):
        raise SealError("the sealed pack is not a pod pack")
    want = {"run": run, "pod": pod, "public": public}
    if any(bound.get(k) != want[k] for k in POD_PACK_BINDING):
        raise SealError("the sealed pack was made for another wait")
    return pod_key, pod_mode


def open_sealed(payload: str, receive_private: bytes) -> str:
    """Open *payload* with the receive key's private bytes; raises :class:`SealError`."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    raw = _b64d(payload, "sealed key")
    head = 1 + _PUBLIC_LEN + _NONCE_LEN
    if len(raw) <= head or raw[0] != VERSION:
        raise SealError("the sealed key is not in a format this Kiro Crew reads")
    eph_raw = raw[1 : 1 + _PUBLIC_LEN]
    nonce = raw[1 + _PUBLIC_LEN : head]
    try:
        private = X25519PrivateKey.from_private_bytes(receive_private)
    except ValueError:
        raise SealError("the receive key on this host cannot be read") from None
    recv_raw = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    try:
        shared = private.exchange(X25519PublicKey.from_public_bytes(eph_raw))
        plain = AESGCM(_derive(shared, eph_raw, recv_raw)).decrypt(nonce, raw[head:], _CONTEXT)
    except (InvalidTag, ValueError):
        raise SealError(
            "the sealed key does not open with this host's receive key; start the hand-over again"
        ) from None
    try:
        return plain.decode("utf-8")
    except UnicodeDecodeError:
        raise SealError("the sealed key is not text") from None
