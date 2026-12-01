"""iLink CDN media upload for the Weixin channel: the outbound half of ``media.py``.

A picture or file on iLink is never carried in ``sendmessage``. The bytes are
encrypted under a fresh per-file key, ``getuploadurl`` hands back an upload
ticket, the ciphertext is POSTed to the WeChat CDN, and the CDN answers with the
``encrypt_query_param`` the image or file item then references. This module owns
that protocol work and nothing about which files may go out, which stays with
the callers (:mod:`kiro_crew.messaging.outbound_files` for a reply's pictures,
the ``file_send`` gates for a sent file).

AES-128-ECB with PKCS7 is dictated by the remote protocol, exactly as on the
download side: the CDN stores every object that way and the recipient's client
decrypts it with the key the image item carries. The key is random per file and
travels with the message, so the cipher is a transport encoding WeChat requires,
not protection of data of our own.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from kiro_crew.http_proxy import resolve_proxy
from kiro_crew.weixin.client import ITEM_FILE, ITEM_IMAGE
from kiro_crew.weixin.media import CDN_BASE_URL, WeixinMediaError

if TYPE_CHECKING:
    from kiro_crew.weixin.client import WeixinClient

#: ``getuploadurl``'s ``media_type`` for a picture.
UPLOAD_MEDIA_TYPE_IMAGE = 1

#: ``getuploadurl``'s ``media_type`` for any other file (the iLink reference
#: clients' value; 2 is video and 4 voice there).
UPLOAD_MEDIA_TYPE_FILE = 3

#: ``CDNMedia.encrypt_type`` for an AES-128-ECB object.
ENCRYPT_TYPE_AES_ECB = 1

#: Largest picture one reply uploads. WeChat compresses pictures for display, so
#: anything bigger gains the reader nothing and costs a long upload.
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def encrypt_aes_ecb(plaintext: bytes, key: bytes) -> bytes:
    """AES-128-ECB encrypt with PKCS7 padding, the CDN's only accepted form."""
    # Lazy for the same reason as media.decrypt_aes_ecb: only a media send needs
    # the `cryptography` native wheel.
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(  # nosec B305  # lgtm[py/weak-cryptographic-algorithm]
        algorithms.AES(key), modes.ECB()
    ).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _encrypt_and_checksum(data: bytes, key: bytes) -> tuple[bytes, str]:
    """The ciphertext of *data* and the hex MD5 of its plaintext. Blocking."""
    # An integrity checksum the protocol asks for, not a security hash.
    return encrypt_aes_ecb(data, key), hashlib.md5(data, usedforsecurity=False).hexdigest()


def build_upload_url(upload_param: str, filekey: str, cdn_base_url: str = CDN_BASE_URL) -> str:
    """CDN upload URL; both values are percent-encoded opaque server strings."""
    return (
        f"{cdn_base_url}/upload?encrypted_query_param={quote(upload_param, safe='')}"
        f"&filekey={quote(filekey, safe='')}"
    )


def upload_url_from_ticket(
    ticket: dict[str, Any], filekey: str, cdn_base_url: str = CDN_BASE_URL
) -> str:
    """The CDN URL a ``getuploadurl`` answer says to upload to.

    A non-empty ``upload_full_url`` is used as given; otherwise the URL is built
    from ``upload_param`` and ``filekey``. That precedence follows the iLink
    reference clients.
    """
    full_url = ticket.get("upload_full_url")
    if isinstance(full_url, str) and full_url.strip():
        return full_url.strip()
    upload_param = ticket.get("upload_param")
    if not isinstance(upload_param, str) or not upload_param:
        raise WeixinMediaError("getuploadurl returned no upload_full_url or upload_param")
    return build_upload_url(upload_param, filekey, cdn_base_url)


async def _upload(
    client: "WeixinClient",
    *,
    to_user_id: str,
    data: bytes,
    media_type: int,
    cdn_base_url: str,
) -> tuple[dict[str, Any], int]:
    """Encrypt and upload *data*; return the item's ``media`` reference and the ciphertext size.

    Raises on any failed step, so a caller can name the file that did not go out
    instead of reporting it delivered.
    """
    key = secrets.token_bytes(16)
    filekey = secrets.token_hex(16)
    # Off the loop: encrypting and hashing a multi-megabyte body is CPU-bound, and
    # the first call also pays the lazy `cryptography` import.
    ciphertext, rawfilemd5 = await asyncio.to_thread(_encrypt_and_checksum, data, key)
    ticket = await client.get_upload_url(
        to_user_id=to_user_id,
        filekey=filekey,
        media_type=media_type,
        rawsize=len(data),
        rawfilemd5=rawfilemd5,
        filesize=len(ciphertext),
        aeskey=key.hex(),
    )
    url = upload_url_from_ticket(ticket, filekey, cdn_base_url)
    # Off the event loop: the lookup reads OS proxy settings. Same per-request
    # choice as the download in media.fetch_cdn_bytes.
    proxy = await asyncio.to_thread(resolve_proxy, url)
    download_param = await client.upload_cdn_object(url, ciphertext, proxy=proxy)
    media = {
        "encrypt_query_param": download_param,
        # base64 of the hex key: the encoding media.parse_aes_key reads back.
        "aes_key": base64.b64encode(key.hex().encode("ascii")).decode("ascii"),
        "encrypt_type": ENCRYPT_TYPE_AES_ECB,
    }
    return media, len(ciphertext)


async def upload_image(
    client: "WeixinClient",
    *,
    to_user_id: str,
    data: bytes,
    cdn_base_url: str = CDN_BASE_URL,
) -> dict[str, Any]:
    """Encrypt and upload one picture; return the ``item_list`` entry that shows it."""
    media, size = await _upload(
        client,
        to_user_id=to_user_id,
        data=data,
        media_type=UPLOAD_MEDIA_TYPE_IMAGE,
        cdn_base_url=cdn_base_url,
    )
    return {"type": ITEM_IMAGE, "image_item": {"media": media, "mid_size": size}}


async def upload_file(
    client: "WeixinClient",
    *,
    to_user_id: str,
    data: bytes,
    file_name: str,
    cdn_base_url: str = CDN_BASE_URL,
) -> dict[str, Any]:
    """Encrypt and upload one file; return the ``item_list`` entry that sends it as *file_name*."""
    media, _ = await _upload(
        client,
        to_user_id=to_user_id,
        data=data,
        media_type=UPLOAD_MEDIA_TYPE_FILE,
        cdn_base_url=cdn_base_url,
    )
    # ``len`` is the plaintext size, as a string: the shape weixin/attachments.py reads.
    return {
        "type": ITEM_FILE,
        "file_item": {"media": media, "file_name": file_name, "len": str(len(data))},
    }
