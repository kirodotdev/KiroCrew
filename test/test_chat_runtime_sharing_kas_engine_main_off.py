"""Main's own tests for ``test_chat_runtime_sharing_kas_engine.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp.chat_runtime_sharing import (
    KAS_CHAT_SHARING_MIN_ENGINE,
    engine_shares_chats,
)


@pytest.fixture
def route(monkeypatch):
    import kiro_crew.acp.kas_route as kas_route

    def set_route(*, bundle: bool) -> None:
        monkeypatch.setattr(
            kas_route,
            "resolve_kas_route",
            lambda **_: kas_route.KasRoute(bundle=bundle, reason="configured" if bundle else ""),
        )

    return set_route


@pytest.fixture
def bundle_engine(monkeypatch):
    import kiro_crew.acp.kas_bundle as kas_bundle

    def set_engine(version: str | None) -> None:
        installed = None if version is None else SimpleNamespace(version=version)
        monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: installed)

    return set_engine


def test_the_floor_is_the_first_engine_that_runs_chats_in_parallel():
    from kiro_crew.acp.kas_pin import KAS_PIN_VERSION

    assert KAS_CHAT_SHARING_MIN_ENGINE == (0, 66, 104)  # flake-ok: main's own floor pin
    # The stock bundle install must pass, or the preview never shares on it.
    assert engine_shares_chats(KAS_PIN_VERSION)
    assert not engine_shares_chats(None)
    assert not engine_shares_chats("")
