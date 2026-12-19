"""Main's own tests for ``test_chat_runtime_sharing_kas_engine.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import json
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


@pytest.fixture
def relay(monkeypatch, tmp_path):
    """kiro-cli at a version, with its data dir (and ``kas/`` extracts) under *tmp_path*."""
    import kiro_crew.identity_stores as identity_stores
    import kiro_crew.kiro_cli as kiro_cli

    data_dir = tmp_path / "kiro-cli"
    data_dir.mkdir()
    monkeypatch.setattr(
        identity_stores,
        "state_db_candidates",
        lambda platform, home, environ: (data_dir / "data.sqlite3",),
    )

    def set_cli(
        version: tuple[int, int, int] | None, extracts: dict[str, str], *, layout: str = "kas"
    ) -> None:
        """*extracts* maps a version folder to its engine, in *layout*: ``kas``
        (``kas/<name>/``, through kiro-cli 3.9) or ``runtime``
        (``runtime/<name>/kas/``, from 3.10)."""
        monkeypatch.setattr(kiro_cli, "installed_kiro_cli_version", lambda: version)
        for name, engine in extracts.items():
            if layout == "kas":
                extract = data_dir / "kas" / name
            else:
                extract = data_dir / "runtime" / name / "kas"
            pkg = extract / "node_modules" / "@kiro" / "agent"
            pkg.mkdir(parents=True)
            (pkg / "package.json").write_text(
                json.dumps({"name": "@kiro/agent", "version": engine}), encoding="utf-8"
            )

    return set_cli


def test_the_floor_is_the_first_engine_that_runs_chats_in_parallel():
    from kiro_crew.acp.kas_pin import KAS_PIN_VERSION

    assert KAS_CHAT_SHARING_MIN_ENGINE == (0, 66, 104)  # flake-ok: main's own floor pin
    # The stock bundle install must pass, or the preview never shares on it.
    assert engine_shares_chats(KAS_PIN_VERSION)
    assert not engine_shares_chats(None)
    assert not engine_shares_chats("")
