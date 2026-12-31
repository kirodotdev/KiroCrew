"""WeCom inbound media: encrypted CDN download.

An ``aibot_msg_callback`` never carries bytes. An ``image`` / ``file`` / ``video``
item carries a short-lived ``url`` plus its OWN ``aeskey``, and the object at that
URL is encrypted. This module owns exactly that protocol-shaped work — download,
key decode, decrypt — so the transport deals in plaintext bytes and the shared
ingest pipeline (``messaging/attachments.py``) keeps classification, limits and
temp-file ownership channel-neutral.

**The cipher is dictated by the remote protocol, not chosen here.** WeCom's long
connection encrypts each media object with **AES-256-CBC**, PKCS#7-padded to a
32-byte multiple, using the first 16 bytes of the object's own key as the IV.

That is deliberately NOT the same scheme as Weixin's (`weixin/media.py`, AES-128-
**ECB**, no IV), and the two must not be merged: the mode, the key length and the
IV all differ. What they share is that each object carries its **own** key. That
is the safer shape — one leaked key exposes one object — but it also means there
is no long-lived secret to cache, so the key travels with the item and is used
once.

The URL is valid for about five minutes, which is why a download failure is
reported rather than retried indefinitely: by the time a long retry would
succeed, the object is gone.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from kiro_crew import link_unfurl
from kiro_crew.http_proxy import ProxyUnavailable, proxy_for_url

logger = logging.getLogger(__name__)

#: AES-256 needs a 32-byte key; the IV is the first 16 bytes of that key.
_KEY_BYTES = 32
_IV_BYTES = 16

#: WeCom pads media to a multiple of 32 bytes, not the 16-byte AES block size.
#: Unpadding with the wrong block size silently keeps or eats real bytes, so this
#: is stated rather than assumed from the cipher.
_PAD_BITS = 32 * 8

#: WeCom's largest per-item limit, on the FILE the user attached — i.e. on the
#: plaintext. Exported so the ingest limits and this download cap cannot drift.
WECOM_MAX_PLAINTEXT_BYTES = 20 * 1024 * 1024

#: Hard ceiling on a single download, enforced on BYTES READ rather than on
#: ``Content-Length`` — a header is attacker-influenced and a lying one would let
#: an unbounded body through.
#:
#: What is read is CIPHERTEXT: PKCS#7 to a 32-byte multiple adds 1 to 32 bytes,
#: so a file at the platform's maximum arrives as 20 MiB + up to 32 bytes. Hence
#: the plaintext ceiling PLUS the padding.
MAX_MEDIA_BYTES = WECOM_MAX_PLAINTEXT_BYTES + _PAD_BITS // 8

#: A silent peer is cut at the idle bound; the total fits ``MAX_MEDIA_BYTES`` at ~0.3 Mbit/s.
_DOWNLOAD_TIMEOUT_SECS = 600
_DOWNLOAD_IDLE_SECS = 60


class WeComMediaError(Exception):
    """A media object could not be fetched or decrypted."""


def decode_aes_key(raw: str) -> bytes:
    """Decode an item's ``aeskey`` into the raw 32-byte AES key.

    Accepts the two encodings WeCom uses for the same value — base64 of the raw
    key bytes, and base64 of the key's ASCII hex — discriminated by decoded
    length plus a strict hex check. Guessing wrong yields plausible garbage
    instead of an error, which is why the check is strict rather than a fallback:
    a wrong key decrypts to noise and the failure would surface far from here.
    """
    if not raw:
        raise WeComMediaError("media item carries no aeskey")
    try:
        # WeCom strips the base64 ``=`` padding from the aeskey, so a 32-byte key
        # arrives as 43 characters — not a multiple of 4, which ``validate=True``
        # rejects outright. Restore the padding before decoding; a value that was
        # already correctly padded is unchanged (``-len % 4`` is 0).
        decoded = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WeComMediaError("aeskey is not valid base64") from exc
    if len(decoded) == _KEY_BYTES:
        return decoded
    if len(decoded) == _KEY_BYTES * 2:
        try:
            return bytes.fromhex(decoded.decode("ascii"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise WeComMediaError("aeskey is not raw bytes nor ascii hex") from exc
    raise WeComMediaError(f"aeskey decodes to {len(decoded)} bytes, expected 32 or 64")


def decrypt_media(ciphertext: bytes, key: bytes) -> bytes:
    """AES-256-CBC decrypt with 32-byte PKCS#7 unpadding.

    The IV is the key's first 16 bytes, per the protocol — it is not random and
    not transmitted separately.
    """
    if len(key) != _KEY_BYTES:
        raise WeComMediaError(f"AES-256 needs a {_KEY_BYTES}-byte key, got {len(key)}")
    if not ciphertext or len(ciphertext) % _IV_BYTES:
        raise WeComMediaError("ciphertext is empty or not a whole number of AES blocks")
    # CBC is not our choice. WeCom hands us objects it has ALREADY encrypted this
    # way and we never encrypt with it, so there is no AEAD mode to switch to: the
    # alternative to decrypting CBC here is not decrypting the user's screenshot at
    # all. Integrity is not claimed for the ciphertext; what protects the object is
    # that the URL is single-use and lives ~5 minutes, and that the key is per
    # object rather than shared.
    # nosemgrep: python.cryptography.security.mode-without-authentication.crypto-mode-without-authentication  # noqa: E501
    # Imported HERE, not at module top. This module is reached from the
    # tool-approval hook: hooks.on_tool_call -> slack.gateway._is_read_only_tool
    # -> channels -> wecom.gateway -> wecom.client -> wecom.attachments -> here.
    # A top-level import made every tool approval on the platform depend on the
    # `cryptography` native wheel loading -- and on a host where that wheel is
    # platform-mismatched (an AL2 x86_64 build on an Apple-silicon Mac) the hook
    # raised ImportError before it could answer. Only decrypting a WeCom media
    # file needs AES; only that path pays for it.
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    decryptor = Cipher(algorithms.AES(key), modes.CBC(key[:_IV_BYTES])).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    try:
        unpadder = padding.PKCS7(_PAD_BITS).unpadder()
        return unpadder.update(padded) + unpadder.finalize()
    except ValueError as exc:
        # A padding error here almost always means the KEY was wrong, not that the
        # padding is exotic: say so, because "invalid padding" sends the reader
        # looking at the wrong end of the problem.
        raise WeComMediaError("decrypt failed (wrong aeskey, or a truncated object)") from exc


#: Schemes an inbound media URL may use. WeCom serves its CDN over TLS, so
#: anything else is either a cleartext hop for a body we are about to decrypt or
#: not a network download at all (``file://``).
_ALLOWED_MEDIA_SCHEMES = ("https",)

#: The only port an https CDN object is served from. The shared vet allows
#: {80, 443} because it also serves plain-http link unfurling; this caller is
#: https-only, so 443 is the stated scope.
_MEDIA_PORT = 443


def _vet_media_url(url: str) -> link_unfurl.VettedUrl:
    """Vet an inbound media URL for fetching and return the vetted address.

    The whole :class:`link_unfurl.VettedUrl` is returned, not just the normalized
    string: the caller pins its connection to ``ip``/``wire_host``/``port``, and
    handing back only the URL is what left that pin impossible.

    The ``url`` arrives in the callback body, so it is platform-*supplied* but not
    platform-*guaranteed*: nothing in the frame proves the host is one WeCom
    operates. Unvetted, the fetch is a server-side request forgery primitive — a
    crafted URL (or a redirect from a legitimate one) points the gateway at an
    internal service or the cloud metadata endpoint, and the response flows on
    into the attachment pipeline. Every sibling channel vets its platform-provided
    download URL for this reason; this path was the one that did not.

    The scheme rule is this module's; the ADDRESS vet is
    :func:`link_unfurl.vet_unfurl_url`, reused rather than reimplemented. It
    resolves the host once and checks EVERY answer, so a name resolving to both a
    public and a private address is refused whichever one aiohttp would have
    picked, and its refusal set is pinned against the IANA special-purpose-range
    table by that module's own suite — which a local check would not inherit.

    One control the sibling channels carry is deliberately NOT here, because
    adding it as written would cost more than it buys: a CDN host allow-list, as
    ``discord/client.py`` keeps for its two documented CDN hosts and
    ``slack/client.py`` for ``slack.com``. WeCom documents no stable media-host
    set, so an allow-list here would be a guess, and a wrong guess silently drops
    legitimate media. The destination vet above closes the same class without
    having to name hosts.

    The address this returns IS pinned on the fetch, so the rebinding window
    between this resolution and the socket is closed the way ``teams/client.py``
    and the link-preview handler close it: :func:`download_media` opens its own
    session on the connector :func:`link_unfurl.pinned_connector` builds for this
    vetted address. **Under a configured operator ``proxy`` the pin stays
    unconsulted by construction** — aiohttp hands the proxy the hostname and never
    resolves it locally, so there is no lookup for a resolver to answer, and the
    rebinding residual remains on exactly those deployments. Closing it there is
    the proxy's own job, not something a local resolver can reach.

    The proxy also splits this vet from the egress it is judging, in both
    directions, and neither direction is fixed here. Resolution happens locally
    while a proxied request is resolved and dialed by the proxy, so on
    split-horizon DNS this can REFUSE a URL the proxy would have fetched from a
    perfectly public address, and conversely it approves addresses the proxy never
    dials. Vetting what we can see is still strictly better than vetting nothing
    -- an internal target named directly is refused either way -- but a proxied
    deployment should read this as a scheme-and-destination soundness check rather
    than a guarantee about the egress path.

    Blocking: performs one ``getaddrinfo``. Call it from a worker thread.
    """
    candidate = (url or "").strip()
    try:
        scheme = urlsplit(candidate).scheme.lower()
    except ValueError as exc:
        # `urlsplit` RAISES on a malformed authority (`https://[`) rather than
        # returning empty parts, so a hostile body would surface as an uncaught
        # ValueError instead of this module's own error type.
        raise WeComMediaError("media url is malformed") from exc
    if scheme not in _ALLOWED_MEDIA_SCHEMES:
        raise WeComMediaError(f"media url must use https:// (got {scheme or 'no'} scheme)")
    try:
        vetted = link_unfurl.vet_unfurl_url(candidate)
    except link_unfurl.UnfurlRejected as exc:
        raise WeComMediaError(f"refusing media url ({exc.code})") from None
    if vetted.port != _MEDIA_PORT:
        # `https://host:80` passes the shared vet and would then fail the TLS
        # handshake with a message that does not name the cause.
        raise WeComMediaError("refusing media url (blocked_url)")
    return vetted


async def download_media(
    session: aiohttp.ClientSession,
    url: str,
    aeskey: str,
    *,
    proxy: str | None = None,
    max_bytes: int = MAX_MEDIA_BYTES,
) -> bytes:
    """Fetch and decrypt one CDN media object.

    The size cap is enforced while READING, so an oversize object is abandoned
    mid-stream rather than fully buffered and then rejected — the point of a cap
    is to bound the memory, and checking after the read does not.

    With no ``proxy`` the request goes out on a session of this function's own,
    pinned to the address the vet approved, so a second DNS answer cannot move the
    socket to an internal address. ``session`` is still the transport for the
    proxied case, so the signature and every caller stay unchanged.

    A host the operator lists in ``NO_PROXY`` is fetched directly, on the pinned
    session, as the client's own reply and WebSocket requests are.
    """
    if not url:
        raise WeComMediaError("media item carries no url")
    # Off the loop: the vet performs one `getaddrinfo`, which blocks.
    vetted = await asyncio.to_thread(_vet_media_url, url)
    try:
        proxy = proxy_for_url(proxy, vetted.url)
    except ProxyUnavailable as exc:
        # Reported in this function's own error type, like a transport failure below.
        raise WeComMediaError(f"media download failed: {type(exc).__name__}") from exc
    key = decode_aes_key(aeskey)

    async def _read(resp: Any) -> bytes:
        """The status rules and the capped read, shared by both transports."""
        if 300 <= resp.status < 400:
            raise WeComMediaError("refusing redirected media url")
        if resp.status != 200:
            raise WeComMediaError(f"media download returned HTTP {resp.status}")
        chunks: list[bytes] = []
        total = 0
        async for chunk in resp.content.iter_chunked(64 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise WeComMediaError(f"media object exceeds {max_bytes} bytes")
            chunks.append(chunk)
        return b"".join(chunks)

    # Redirects are refused rather than followed, matching `discord/client.py` and
    # `slack/client.py`. aiohttp follows them by default, and a followed hop is one
    # the vet never saw — the host check would have been true only of the hop that
    # did not carry the bytes. If WeCom is ever observed to redirect a media URL,
    # the answer is per-hop re-vetting (`teams/client.py::_stream_attachment` is
    # the shape), not re-enabling blind following.
    get_kwargs: dict[str, Any] = {
        "timeout": aiohttp.ClientTimeout(
            total=_DOWNLOAD_TIMEOUT_SECS,
            sock_connect=_DOWNLOAD_IDLE_SECS,
            sock_read=_DOWNLOAD_IDLE_SECS,
        ),
        "allow_redirects": False,
    }
    try:
        if proxy:
            # The proxy dials the host, so a local pin would be unconsulted:
            # aiohttp hands it the hostname and resolves nothing itself.
            # Split-horizon DNS also means our resolution may not even match the
            # proxy's. The caller's shared session stays the transport here.
            async with session.get(vetted.url, proxy=proxy, **get_kwargs) as resp:
                body = await _read(resp)
        else:
            # One session for this ONE object, so the pin can be exact and is
            # torn down with the request. `ClientSession` owns the connector it
            # is given and closes it on exit.
            connector = link_unfurl.pinned_connector(vetted)
            async with aiohttp.ClientSession(connector=connector) as pinned:
                async with pinned.get(vetted.url, **get_kwargs) as resp:
                    body = await _read(resp)
    except aiohttp.ClientError as exc:
        # The URL lives ~5 minutes; a transport failure is reported, never retried
        # into a window that has already closed.
        raise WeComMediaError(f"media download failed: {type(exc).__name__}") from exc
    # Off the loop: AES-CBC over a multi-megabyte body is CPU-bound, and the
    # first call also pays the lazy ``cryptography`` native-module import.
    return await asyncio.to_thread(decrypt_media, body, key)


def media_items(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract the media sub-objects from an inbound callback body.

    ``mixed`` is image+text in one message, and its parts live under
    ``mixed.msg_item``; every other media type is a single object named by
    ``msgtype``. Both shapes are flattened to a list of ``{kind, url, aeskey,
    ...}`` records so the caller has one thing to iterate.

    Only shapes that could carry a downloadable object are returned. ``voice`` is
    excluded on purpose: WeCom hands back its OWN transcript in ``voice.content``,
    so the useful payload is text and there is nothing to fetch.
    """
    out: list[dict[str, Any]] = []
    msgtype = body.get("msgtype", "")
    if msgtype == "mixed":
        mixed = body.get("mixed", {})
        items = mixed.get("msg_item", []) if isinstance(mixed, dict) else []
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            kind = item.get("msgtype", "")
            sub = item.get(kind)
            if kind in ("image", "file", "video") and isinstance(sub, dict):
                out.append({"kind": kind, **sub})
        return out
    if msgtype in ("image", "file", "video"):
        sub = body.get(msgtype)
        if isinstance(sub, dict):
            out.append({"kind": msgtype, **sub})
    return out


def mixed_text(body: dict[str, Any]) -> str:
    """The text parts of a ``mixed`` (image+text) message, joined.

    Without this a captioned screenshot arrives with an empty ``text.content``:
    the caption lives in the mixed item list, and reading only ``text`` loses it.
    """
    if body.get("msgtype") != "mixed":
        return ""
    mixed = body.get("mixed", {})
    items = mixed.get("msg_item", []) if isinstance(mixed, dict) else []
    parts: list[str] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or item.get("msgtype") != "text":
            continue
        sub = item.get("text")
        if isinstance(sub, dict):
            content = sub.get("content", "")
            if isinstance(content, str) and content:
                parts.append(content)
    return "\n".join(parts)
