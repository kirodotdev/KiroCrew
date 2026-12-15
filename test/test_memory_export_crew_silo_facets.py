"""``kirocrew memory export --store <named V1 store>`` keeps each row's carve facets.

A named V1 store is on the crew lineage: its rows carry ``scope``, ``surface``,
``crew``, ``session_key`` and ``derived_from``, which ``memory carve`` reads. Its rows
are read through the compatibility views, which omit every facet column, so without
the facets copied on, the export file held none of them while a V2 export carries all
five, and ``memory import``'s note about rows that lost their attribution never fired.

Driven through the real ``kirocrew`` entry point against the per-test data home.
"""

from __future__ import annotations

import json
import unittest.mock
from pathlib import Path

import pytest

from kiro_crew import memory_schema
from kiro_crew.cli import main
from kiro_crew.config import loader as loader_mod
from kiro_crew.config.loader import config_dir
from kiro_crew.memory_stores import DEFAULT_MEMORY_STORE, resolve_store_path
from kiro_crew.vector_memory import VectorMemoryStore

# Writes config.json into the data home and drops the process-wide config cache.
pytestmark = pytest.mark.xdist_group("memory_cli_store_scope")

_SOURCE = "acme"
_DESTINATION = "beta"
_KEY = "project.acme.deploy_day"
_EPISODE = "The acme crew deploys on fridays after the release freeze."
_LESSON = "Run the acme smoke suite before every deploy."
#: Every carve axis set, so a sixth facet added to the dataclass is covered too.
_FACETS = memory_schema.MemoryFacets(**{name: f"acme-{name}" for name in memory_schema.FACET_NAMES})
_NOTE = "payload row(s) carried carve facets"


def _open(opened, name: str) -> VectorMemoryStore:
    path = resolve_store_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = opened(VectorMemoryStore(db_path=path))
    store.init()
    return store


@pytest.fixture
def silos(opened) -> None:
    """``acme`` holds a fact, a lesson and an episode stamped with facets; ``beta`` is empty.

    Both are closed again before the test runs: the ``kirocrew`` command opens them itself.
    """
    payload = {
        "memory_stores": {
            DEFAULT_MEMORY_STORE: {},
            **{name: {"owner_member": "", "memory_version": 1} for name in (_SOURCE, _DESTINATION)},
        },
        "default_memory_store": DEFAULT_MEMORY_STORE,
    }
    (config_dir() / "config.json").write_text(json.dumps(payload), encoding="utf-8")
    loader_mod._invalidate_config_cache()
    source = _open(opened, _SOURCE)
    assert source._lineage == memory_schema.LINEAGE_CREW
    assert source.set_semantic(_KEY, "fridays", 0.9, "consolidation", facets=_FACETS) is None
    assert source.write_lesson(_LESSON, category="preference", facets=_FACETS)
    assert source.write_episodic(_EPISODE, source="consolidation", facets=_FACETS) is True
    source.close()
    _open(opened, _DESTINATION).close()


def _run(*argv: str) -> None:
    with unittest.mock.patch("sys.argv", ["kirocrew", *argv]):
        main()


def _export(tmp_path: Path) -> Path:
    out = tmp_path / "acme.json"
    _run("memory", "export", "--store", _SOURCE, "--output", str(out))
    return out


def test_the_export_carries_each_rows_facets(silos: None, tmp_path: Path) -> None:
    data = json.loads(_export(tmp_path).read_text(encoding="utf-8"))

    fact = next(row for row in data["semantic"] if row["key"] == _KEY)
    lesson = next(
        row
        for row in data["semantic"]
        if memory_schema.kind_for_key(row["key"]) == memory_schema.KIND_DIRECTIVE
    )
    episode = next(row for row in data["episodic"] if row["text"] == _EPISODE)
    for row in (fact, lesson, episode):
        assert {name: row.get(name) for name in memory_schema.FACET_NAMES} == {
            name: getattr(_FACETS, name) for name in memory_schema.FACET_NAMES
        }


def test_importing_that_export_says_the_rows_landed_without_their_facets(
    silos: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _export(tmp_path)
    data = json.loads(out.read_text(encoding="utf-8"))
    stamped = sum(
        any(row.get(name) for name in memory_schema.FACET_NAMES)
        for row in (*data["semantic"], *data["episodic"])
    )
    assert stamped, "the export carried no row's facets"
    capsys.readouterr()

    _run("memory", "import", str(out), "--store", _DESTINATION)

    assert f"{stamped} {_NOTE}" in capsys.readouterr().out
