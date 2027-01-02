"""A Claude session's write-protected asks, and the rows among them to cut first, come from
ONE root resolve, so a resolve that fails after the first set is built cannot leave the
second unread. Unread, the cuts would treat the larger set as one with no such rows and drop
asks the set without those rows keeps."""

from __future__ import annotations

import asyncio
import types

from kiro_crew.acp import client_claude_file_asks
from kiro_crew.security import paths


def _prepared() -> types.SimpleNamespace:
    client = types.SimpleNamespace(_claude_credential_asks=())
    asyncio.run(client_claude_file_asks._prepare_claude_write_asks(client))
    return client


def test_a_resolve_that_fails_after_the_first_leaves_both_sets_or_neither(monkeypatch):
    full = _prepared()
    assert full._claude_write_asks_cut_first, "this home has no rows to cut first"
    real = paths._resolve_root_anchors
    calls: list[str] = []

    def _only_the_first_resolves(*args, **kwargs):
        calls.append("resolve")
        if len(calls) > 1:
            raise OSError("the home root cannot be resolved again")
        return real(*args, **kwargs)

    monkeypatch.setattr(paths, "_resolve_root_anchors", _only_the_first_resolves)
    client = _prepared()

    assert client._claude_write_asks == full._claude_write_asks
    assert client._claude_write_asks_cut_first == full._claude_write_asks_cut_first
    assert calls == ["resolve"]


def test_a_resolve_that_fails_leaves_neither_set_and_takes_auto_away(monkeypatch):
    def _unresolvable(*args, **kwargs):
        raise OSError("the home root cannot be resolved")

    monkeypatch.setattr(paths, "_resolve_root_anchors", _unresolvable)
    client = _prepared()

    assert client._claude_write_asks == ()
    assert client._claude_write_asks_cut_first == frozenset()
    assert client._claude_file_asks_incomplete is True
