"""agent.fallback_model keeps a Claude Code family alias as written.

On the Claude Code harness the Settings fallback dropdown offers the ids the claude
backend advertises (``default``, ``opus``, ``opus[1m]``, ``sonnet``, ``sonnet[1m]``,
``haiku``). Folding a bare family alias onto the registry's versioned kiro id
(``haiku`` -> ``claude-haiku-5.5``) on every config load leaves the throttle-fallback
walk no advertised spelling on a claude chat, so the fallback the person picked is
never tried, and the setting reads back as a model they did not pick. The same value
is walked on every harness, so a chat whose model list is empty (KAS lists none) or
holds the kiro ids must still walk the kiro id, then ``auto``, as before.

The tests count the candidates the real walk (``next_fallback_candidate``) picks
from the chain the real ``configured_fallback_chain`` derives from a real
``KiroCrewConfig.load()``.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from kiro_crew import model_registry
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config import load_memo
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.llm_helpers_parts.model_fallback import (
    configured_fallback_chain,
    next_fallback_candidate,
)

#: What claude-agent-acp advertises on a Claude subscription (as in
#: test_claude_1m_alias_wire_spelling.py).
CLAUDE_ADVERTISED = ["default", "opus", "opus[1m]", "sonnet", "sonnet[1m]", "haiku"]

#: (picked, the model the failing claude chat runs).
PICKS = [("haiku", "opus"), ("opus", "sonnet"), ("sonnet", "opus")]


def _load(tmp_path: Path, agent: dict) -> tuple[KiroCrewConfig, tuple[str, ...]]:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    load_memo.forget()
    try:
        with mock.patch("kiro_crew.config.loader.config_path", return_value=path):
            cfg = KiroCrewConfig.load()
            chain = configured_fallback_chain()
    finally:
        load_memo.forget()
    return cfg, chain


def _walk(chain: tuple[str, ...], active: str, advertised: list[str], backend: str) -> list[str]:
    """Every candidate the shared walk would try, in order."""
    tried: list[str] = []
    remaining = list(chain)
    while remaining:
        cand = next_fallback_candidate(tuple(remaining), active, advertised, backend=backend)
        if cand is None:
            break
        tried.append(cand)
        remaining = remaining[remaining.index(cand) + 1 :]
    return tried


@pytest.fixture
def claude_advertised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(model_registry._ADVERTISED_MODELS, "claude_code", list(CLAUDE_ADVERTISED))


@pytest.mark.parametrize(("picked", "active"), PICKS)
def test_claude_fallback_alias_is_tried_and_reads_back(
    tmp_path: Path, claude_advertised: None, picked: str, active: str
) -> None:
    cfg, chain = _load(tmp_path, {"acp_backend": "claude", "fallback_model": picked})

    # The setting reads back, and is saved back, as written.
    assert cfg.agent.fallback_model == picked
    assert cfg.to_dict()["agent"]["fallback_model"] == picked
    # The walk on the claude chat tries exactly the name picked (claude advertises
    # neither its kiro id nor "auto"), and nothing on a claude list without it, as on main.
    assert _walk(chain, active, CLAUDE_ADVERTISED, ACP_BACKEND_CLAUDE) == [picked]
    assert _walk(chain, active, ["default"], ACP_BACKEND_CLAUDE) == []


@pytest.mark.parametrize("cached", [True, False], ids=["claude-list-cached", "claude-list-cold"])
@pytest.mark.parametrize("picked", [picked for picked, _ in PICKS] + ["Haiku"])
@pytest.mark.parametrize(
    ("backend", "lists_kiro_ids"),
    [
        pytest.param(ACP_BACKEND_KAS, False, id="kas-lists-no-models"),
        pytest.param(ACP_BACKEND_KIRO, True, id="kiro-cli-lists-kiro-ids"),
        pytest.param(ACP_BACKEND_CLAUDE, False, id="claude-code-cold-list"),
    ],
)
def test_a_chat_whose_list_lacks_the_alias_walks_as_on_main(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    picked: str,
    backend: str,
    lists_kiro_ids: bool,
    cached: bool,
) -> None:
    """An empty list, or one of kiro ids, walks as main's chain does: the kiro id, then ``auto``.

    The same with Claude Code's list cached or cold at load, and for ``Haiku``, which is no
    alias. An empty list (KAS advertises none) fails open for every other entry.
    """
    listed = list(CLAUDE_ADVERTISED) if cached else []
    monkeypatch.setitem(model_registry._ADVERTISED_MODELS, "claude_code", listed)
    kiro_id = model_registry.to_provider_id(picked, "acp")
    advertised = ["auto", kiro_id] if lists_kiro_ids else []
    _, chain = _load(tmp_path, {"fallback_model": picked})

    on_main = _walk((kiro_id, "auto"), "primary-model", advertised, backend)
    assert on_main == [kiro_id, "auto"]
    assert _walk(chain, "primary-model", advertised, backend) == on_main


def test_an_alias_fallback_naming_the_chats_own_model_tries_nothing(tmp_path: Path) -> None:
    """The alias's kiro id is the same model, so neither it nor ``auto`` is tried."""
    _, chain = _load(tmp_path, {"fallback_model": "haiku"})
    assert _walk(chain, "haiku", [], ACP_BACKEND_KAS) == []


def test_cold_claude_cache_keeps_the_alias_and_folds_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no claude list cached, an alias reads and saves back as written; a key folds."""
    monkeypatch.setitem(model_registry._ADVERTISED_MODELS, "claude_code", [])
    cfg, chain = _load(tmp_path, {"fallback_model": "haiku"})
    assert cfg.agent.fallback_model == "haiku"
    assert cfg.to_dict()["agent"]["fallback_model"] == "haiku"
    assert chain == ("haiku", "claude-haiku-5.5", "auto")
    cfg, chain = _load(tmp_path, {"fallback_model": "opus-4.8-1m"})
    assert cfg.agent.fallback_model == "claude-opus-4.8"
    assert chain == ("claude-opus-4.8", "auto")


def test_a_claude_list_cached_after_the_load_finds_the_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chain read, and memoized, before Claude Code's list is cached keeps the alias.

    Once the list arrives, the claude chat's walk tries the alias.
    """
    monkeypatch.setitem(model_registry._ADVERTISED_MODELS, "claude_code", [])
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"agent": {"fallback_model": "haiku"}}), encoding="utf-8")
    load_memo.forget()
    try:
        with mock.patch("kiro_crew.config.loader.config_path", return_value=path):
            cold = configured_fallback_chain()
            listed = list(CLAUDE_ADVERTISED)
            monkeypatch.setitem(model_registry._ADVERTISED_MODELS, "claude_code", listed)
            warm = configured_fallback_chain()
    finally:
        load_memo.forget()
    assert cold == warm == ("haiku", "claude-haiku-5.5", "auto")
    assert _walk(warm, "opus", CLAUDE_ADVERTISED, ACP_BACKEND_CLAUDE) == ["haiku"]
