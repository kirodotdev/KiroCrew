"""Fixed ``memory_rate`` version keys for tests.

A store's version key is 32 random bytes and a version is 4 hex characters of a keyed
hash, so with a random key two values share a version once in 65,536 runs and a test
that edits a memory and expects a new version would fail on correct code. Here each
key a test makes is the next of a fixed sequence: every store in a test still gets its
own key, and the same test always sees the same versions.
A clash between two values a new test picks then fails on every run, where it is fixed.
"""

from __future__ import annotations

import hashlib
import itertools
from types import SimpleNamespace

import pytest

from kiro_crew import memory_verdicts


@pytest.fixture(autouse=True)
def _fixed_version_keys(_floor_monkeypatch):
    counter = itertools.count()

    def token_bytes(size: int) -> bytes:
        return hashlib.sha256(b"memory-verdict-key-%d" % next(counter)).digest()[:size]

    _floor_monkeypatch.setattr(memory_verdicts, "secrets", SimpleNamespace(token_bytes=token_bytes))
