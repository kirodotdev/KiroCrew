"""Passwords for local accounts: hashing, the policy, and failed-attempt limits.

* A password is hashed with scrypt (``n=2**15, r=8, p=1``, 32-byte output) under
  a 16-byte random salt of its own, stored as
  ``scrypt$<log2 n>$<r>$<p>$<salt b64>$<hash b64>`` so the cost can be raised
  later and older hashes still verify. Verification compares in constant time,
  and checking a login with no account (or no password yet) still runs one
  scrypt against a fixed dummy hash, so the answer's timing does not tell an
  unknown username from a wrong password.
* The policy is a length: at least :data:`MIN_PASSWORD_CHARS` characters and at
  most :data:`MAX_PASSWORD_CHARS`, no control characters. Length is what makes a
  password hard to guess; composition rules mostly make it hard to remember.
* :class:`FailureLimiter` counts failures per key (an account, a client address)
  in a sliding window and refuses further tries once a key reaches its limit,
  until its oldest failure leaves the window. It holds at most ``max_keys``
  keys, dropping the least recently failed, and reads an injected clock. A
  caller counts an attempt (:meth:`FailureLimiter.fail`) before any ``await``
  that checks it and gives it back (:meth:`FailureLimiter.release`) when it
  succeeds, so a burst of parallel tries cannot all pass the check first.
* :func:`address_key` is the key for a client address: an IPv6 address counts
  as its ``/64``, which one host or subscriber holds, so rotating addresses
  inside it does not reset the limit.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import os
from collections import OrderedDict, deque
from typing import Callable

MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_CHARS = 256
SCRYPT_LOG2_N = 15
SCRYPT_R = 8
SCRYPT_P = 1
_SALT_BYTES = 16
_HASH_BYTES = 32
_PREFIX = "scrypt"
_MAX_LOG2_N = 20


class PasswordPolicyError(ValueError):
    """A password the policy refuses; the message says why, never the password."""


def check_policy(password: str) -> None:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_CHARS:
        raise PasswordPolicyError(f"A password has at least {MIN_PASSWORD_CHARS} characters.")
    if len(password) > MAX_PASSWORD_CHARS:
        raise PasswordPolicyError(f"A password has at most {MAX_PASSWORD_CHARS} characters.")
    if any(ord(c) < 32 or ord(c) == 127 for c in password):
        raise PasswordPolicyError("A password cannot hold control characters.")


def _scrypt(password: str, salt: bytes, log2_n: int, r: int, p: int) -> bytes:
    n = 2**log2_n
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=256 * n * r + 1024 * 1024,
        dklen=_HASH_BYTES,
    )


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_password(password: str) -> str:
    """The stored form of ``password``; checks the policy first."""
    check_policy(password)
    salt = os.urandom(_SALT_BYTES)
    digest = _scrypt(password, salt, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P)
    return f"{_PREFIX}${SCRYPT_LOG2_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(digest)}"


_DUMMY = (
    f"{_PREFIX}${SCRYPT_LOG2_N}${SCRYPT_R}${SCRYPT_P}$"
    + _b64(b"\0" * _SALT_BYTES)
    + "$"
    + _b64(b"\0" * _HASH_BYTES)
)


def verify_password(password: str, stored: str) -> bool:
    """Whether ``password`` matches ``stored``; an empty or unreadable ``stored`` is False.

    Always spends one scrypt, so a missing account costs what a wrong password does.
    """
    parts = stored.split("$") if stored else []
    ok_shape = len(parts) == 6 and parts[0] == _PREFIX
    try:
        log2_n, r, p = (int(x) for x in parts[1:4]) if ok_shape else (0, 0, 0)
        salt = base64.b64decode(parts[4], validate=True) if ok_shape else b""
        expected = base64.b64decode(parts[5], validate=True) if ok_shape else b""
    except (ValueError, binascii.Error):
        ok_shape = False
    if not ok_shape or not (10 <= log2_n <= _MAX_LOG2_N and 1 <= r <= 32 and 1 <= p <= 16):
        dummy = _DUMMY.split("$")
        _scrypt(password or "", base64.b64decode(dummy[4]), SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P)
        return False
    candidate = _scrypt(password or "", salt, log2_n, r, p)
    return hmac.compare_digest(candidate, expected)


class FailureLimiter:
    """Failed attempts per key in a sliding window; bounded in memory."""

    def __init__(
        self,
        clock: Callable[[], float],
        *,
        limit: int,
        window_seconds: float,
        max_keys: int = 10_000,
    ) -> None:
        self._clock = clock
        self.limit = limit
        self.window = window_seconds
        self._max_keys = max_keys
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._failures)

    def _recent(self, key: str) -> deque[float]:
        times = self._failures.get(key)
        if times is None:
            return deque()
        cutoff = self._clock() - self.window
        while times and times[0] <= cutoff:
            times.popleft()
        if not times:
            del self._failures[key]
        return times

    def retry_after(self, key: str) -> float:
        """Seconds until ``key`` may try again; 0 when it may now."""
        times = self._recent(key)
        if len(times) < self.limit:
            return 0.0
        return max(0.0, times[0] + self.window - self._clock())

    def fail(self, key: str) -> None:
        times = self._recent(key)
        times.append(self._clock())
        while len(times) > self.limit:
            times.popleft()
        self._failures[key] = times
        self._failures.move_to_end(key)
        while len(self._failures) > self._max_keys:
            self._failures.popitem(last=False)

    def release(self, key: str) -> None:
        """Give back the newest attempt counted for ``key``: it turned out a success."""
        times = self._failures.get(key)
        if times:
            times.pop()
            if not times:
                del self._failures[key]

    def clear(self, key: str) -> None:
        self._failures.pop(key, None)


#: The prefix an IPv6 client address is counted under.
IPV6_LIMIT_PREFIX = 64


def address_key(address: str) -> str:
    """The limiter key of a client ``address``: an IPv6 one as its ``/64``."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, IPV6_LIMIT_PREFIX), strict=False))
    return str(ip)
