"""Tests for the usage-scores consumer.

Every refusal path expects ``{}``: with no scores the store keeps name order, and
that is the promise this module makes.
"""

from __future__ import annotations

import json
import math
import os
import time
from typing import Any

import pytest

from kiro_crew.apps import official_usage_scores as us
from kiro_crew.apps.manifest_names import APP_NAME_MAX_LENGTH


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, _floor_monkeypatch):
    """Point the cache at a scratch dir so tests never read the real one.

    Patched through the floor monkeypatch, so a test's own ``monkeypatch.undo()``
    cannot lift it and send a later read to the real cache.
    """
    _floor_monkeypatch.setattr(us, "_cache_path", lambda: tmp_path / "usage-scores.json")
    return tmp_path


def _doc(scores: Any, version: Any = 1) -> dict[str, Any]:
    return {"schemaVersion": version, "scores": scores}


def test_scores_are_read_by_app_name() -> None:
    doc = _doc({"agent-worlds": 0.0839, "mochi": 0.0789})
    assert us.load_usage_scores(fetcher=lambda: doc) == {"agent-worlds": 0.0839, "mochi": 0.0789}


@pytest.mark.parametrize(
    "value",
    [True, False, None, "0.5", [], {}, -0.1, 1.5, math.nan, math.inf],
    ids=["true", "false", "none", "str", "list", "dict", "negative", "above-one", "nan", "inf"],
)
def test_a_bad_score_drops_that_entry_only(value: Any) -> None:
    doc = _doc({"bad": value, "good": 0.5})
    assert us.load_usage_scores(fetcher=lambda: doc) == {"good": 0.5}


@pytest.mark.parametrize(
    "name",
    [
        "",
        "Agent",
        "a_b",
        "-a",
        "a/../b",
        "a b",
        "app\n",
        "a" * (APP_NAME_MAX_LENGTH + 1),
        "local-app",
    ],
)
def test_a_name_that_is_not_an_app_id_is_dropped(name: str) -> None:
    doc = _doc({name: 0.3, "ok": 0.2})
    assert us.load_usage_scores(fetcher=lambda: doc) == {"ok": 0.2}


def test_integer_scores_are_accepted() -> None:
    assert us.load_usage_scores(fetcher=lambda: _doc({"a": 0, "b": 1})) == {"a": 0.0, "b": 1.0}


def test_entries_past_the_cap_are_dropped() -> None:
    many = {f"app-{i}": 0.1 for i in range(us.MAX_SCORES + 5)}
    assert len(us.load_usage_scores(fetcher=lambda: _doc(many))) == us.MAX_SCORES


@pytest.mark.parametrize("version", [2, 0, "1", 1.0, True, None])
def test_an_unknown_schema_version_discards_the_document(version: Any) -> None:
    assert us.load_usage_scores(fetcher=lambda: _doc({"a": 0.5}, version)) == {}


@pytest.mark.parametrize("scores", [None, [], "x", 3])
def test_scores_that_are_not_an_object_read_as_none(scores: Any) -> None:
    assert us.load_usage_scores(fetcher=lambda: _doc(scores)) == {}


def test_a_failed_fetch_is_remembered_and_not_retried() -> None:
    calls: list[int] = []

    def failing() -> None:
        calls.append(1)
        return None

    assert us.load_usage_scores(fetcher=failing) == {}
    assert us.load_usage_scores(fetcher=failing) == {}
    assert len(calls) == 1


def test_an_expired_failure_is_retried() -> None:
    # This expiry is what lets the scores appear once the catalog publishes them.
    us._write_failure()
    path = us._cache_path()
    old = time.time() - (us.FAILURE_TTL + 5)
    os.utime(path, (old, old))
    assert us.load_usage_scores(fetcher=lambda: _doc({"a": 0.5})) == {"a": 0.5}


def test_a_good_document_is_cached(tmp_path) -> None:
    calls: list[int] = []

    def once() -> dict[str, Any]:
        calls.append(1)
        return _doc({"a": 0.5})

    assert us.load_usage_scores(fetcher=once) == {"a": 0.5}
    assert us.load_usage_scores(fetcher=once) == {"a": 0.5}
    assert len(calls) == 1
    assert json.loads((tmp_path / "usage-scores.json").read_text(encoding="utf-8"))["scores"] == {
        "a": 0.5
    }


def test_an_expired_cache_is_fetched_again(tmp_path) -> None:
    path = tmp_path / "usage-scores.json"
    path.write_text(json.dumps(_doc({"old": 0.1})), encoding="utf-8")
    old = time.time() - us.CACHE_TTL - 10
    os.utime(path, (old, old))
    assert us.load_usage_scores(fetcher=lambda: _doc({"new": 0.2})) == {"new": 0.2}


def test_the_url_is_beside_the_official_registry() -> None:
    assert us.OFFICIAL_USAGE_SCORES_URL == "https://apps.crew.kiro.dev/usage-scores.json"
