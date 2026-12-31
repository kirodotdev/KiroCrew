"""The knowledge embedder is built from the settings the gateway loaded.

``config.local.json`` is an overlay the loader merges over ``config.json``, and
``config get`` shows the merged, coerced value of ``knowledge.embed_content_budget``
and ``knowledge.embed_timeout_secs``. The dashboard's knowledge setup and the live
``knowledge.*`` applier hand the builder the section of the config they already hold,
so the embedder takes the loader's reading of both settings and reads no file of its
own. A value that is not positive keeps the built-in default.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

from kiro_crew.config.live import ConfigChange
from kiro_crew.config.loader import (
    KiroCrewConfig,
    KnowledgeConfig,
    config_local_path,
    config_path,
)
from kiro_crew.dashboard.handlers import knowledge
from kiro_crew.knowledge.embedder import _EMBED_CONTENT_BUDGET, TIMEOUT, InProcessEmbedder


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert config_path().parent == tmp_path
    return tmp_path


def _write(path: Path, section: dict) -> None:
    path.write_text(json.dumps({"knowledge": section}), encoding="utf-8")


async def _setup_embedder() -> InProcessEmbedder:
    """The embedder the dashboard's own knowledge setup builds on a bare app."""
    app = web.Application()
    app["state"] = SimpleNamespace(knowledge_store=None)
    knowledge.setup_knowledge_routes(app)
    try:
        return app["knowledge_embedder"]
    finally:
        for callback in list(app.on_cleanup):
            await callback(app)


@pytest.mark.asyncio
async def test_setup_builds_the_embedder_with_settings_set_only_in_the_overlay(home: Path) -> None:
    _write(config_local_path(), {"embed_content_budget": 1234, "embed_timeout_secs": 5})

    built = await _setup_embedder()

    assert (built.timeout_secs, built.content_budget) == (5.0, 1234)


@pytest.mark.asyncio
async def test_an_overlay_budget_wins_over_the_one_in_config_json(home: Path) -> None:
    _write(config_path(), {"embed_content_budget": 1111})
    _write(config_local_path(), {"embed_content_budget": 1234})

    assert (await _setup_embedder()).content_budget == 1234


@pytest.mark.asyncio
@pytest.mark.parametrize("overlay", [0, None, -5], ids=["zero", "null", "negative"])
async def test_an_overlay_budget_that_is_not_positive_gives_the_built_in_one(
    home: Path, overlay: object
) -> None:
    _write(config_path(), {"embed_content_budget": 1111})
    _write(config_local_path(), {"embed_content_budget": overlay})

    assert (await _setup_embedder()).content_budget == _EMBED_CONTENT_BUDGET


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "held", "built"),
    [
        ('"1234"', 1234, 1234),
        ("1234.7", 0, _EMBED_CONTENT_BUDGET),
        ("1e400", 0, _EMBED_CONTENT_BUDGET),
        ("true", 0, _EMBED_CONTENT_BUDGET),
        ("-5", -5, _EMBED_CONTENT_BUDGET),
    ],
    ids=["numeric-text", "fraction", "overflowing-number", "boolean", "negative"],
)
async def test_setup_builds_the_budget_the_loader_reads_from_a_stored_value(
    home: Path, stored: str, held: int, built: int
) -> None:
    # Spliced in as text: json.dumps would rewrite the overflowing number.
    config_path().write_text(
        '{"knowledge": {"embed_content_budget": %s}}' % stored, encoding="utf-8"
    )

    assert KiroCrewConfig.load().knowledge.embed_content_budget == held
    assert (await _setup_embedder()).content_budget == built


@pytest.mark.asyncio
async def test_a_config_json_that_does_not_parse_gives_the_built_in_values(home: Path) -> None:
    config_path().write_text("{ broken", encoding="utf-8")

    built = await _setup_embedder()

    assert (built.timeout_secs, built.content_budget) == (TIMEOUT, _EMBED_CONTENT_BUDGET)


@pytest.mark.asyncio
async def test_setup_hands_the_builder_the_section_it_loaded(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The file and the loaded objects disagree on purpose, and every load answers a new
    # object with a budget of its own: only the config the setup loads first may decide.
    _write(config_path(), {"embed_content_budget": 1111})
    loads: list[KiroCrewConfig] = []

    def _load() -> KiroCrewConfig:
        loaded = KiroCrewConfig()
        loaded.knowledge.embed_content_budget = 2222 + len(loads)
        loads.append(loaded)
        return loaded

    monkeypatch.setattr(knowledge.KiroCrewConfig, "load", _load)
    build = knowledge._create_embedder
    handed: list[object] = []

    def _recording_build(section: object) -> InProcessEmbedder:
        handed.append(section)
        return build(section)

    monkeypatch.setattr(knowledge, "_create_embedder", _recording_build)

    assert (await _setup_embedder()).content_budget == 2222
    assert len(handed) == 1 and handed[0] is loads[0].knowledge


def test_the_builder_reads_no_file_and_loads_no_config(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(config_path(), {"embed_content_budget": 1111})
    _write(config_local_path(), {"embed_content_budget": 1234})

    def _no_load() -> KiroCrewConfig:
        raise AssertionError("the embedder builder loaded the config")

    monkeypatch.setattr(knowledge.KiroCrewConfig, "load", _no_load)
    section = KnowledgeConfig(embed_content_budget=3333)
    section.embed_timeout_secs = 4.0

    built = knowledge._create_embedder(section)

    assert (built.timeout_secs, built.content_budget) == (4.0, 3333)


@pytest.mark.asyncio
async def test_a_live_change_builds_the_embedder_from_the_new_settings(home: Path) -> None:
    # The file is older than the change being applied: only the change may decide.
    _write(config_path(), {"embed_content_budget": 1111})
    new = KiroCrewConfig()
    new.knowledge.embed_content_budget = 4321
    new.knowledge.embed_timeout_secs = 5.0
    pipeline = SimpleNamespace(embedder=object())
    app: dict = {"knowledge_pipeline": pipeline}

    await knowledge._apply_knowledge_config(
        app,  # type: ignore[arg-type]
        ConfigChange(old=None, new=new, changed=frozenset({"knowledge.embed_content_budget"})),
    )

    applied = app["knowledge_embedder"]
    assert (applied.timeout_secs, applied.content_budget) == (5.0, 4321)
    assert pipeline.embedder is applied
