"""The report's `environment.sqlite` is the SQLite the store really runs on.

`_environment_identity` exists so `compare_reports` refuses two runs whose FTS5
tokenizer can differ ("the FTS5 tokenizer lives here"). The episodic store opens its
database through `kiro_crew._sqlite_compat.sqlite3`, which is `pysqlite3` (a bundled
SQLite) whenever that driver is installed -- the default install on Linux x86_64
under CPython 3.12 (setup.cfg's `pysqlite3-binary` marker; its wheels stop at
cp312). The identity reads the version from that same binding, so two hosts with
the same stdlib SQLite but different pysqlite3 builds record two environments and
do not compare.

The stand-in driver below has only the attribute the identity reads; nothing opens
a database through it.
"""

from __future__ import annotations

import sqlite3 as stdlib_sqlite3
import types

import pytest

import kiro_crew._sqlite_compat as sqlite_compat
from kiro_crew.eval.bench.run import _environment_identity, compare_reports


def _bundled_driver(version: str) -> types.ModuleType:
    mod = types.ModuleType("pysqlite3")
    mod.sqlite_version = version  # type: ignore[attr-defined]
    return mod


def _report(env: dict[str, str]) -> dict:
    return {
        "corpus": {"fingerprint": "abc"},
        "config": {
            "ingest": {"granularity": "turn"},
            "retrieval": {"mmr": True},
            "search_backend": "sqlite_cosine",
            "embedder": "qwen3-embedding:0.6b@1024",
            "environment": env,
        },
        "metrics": {
            "session": {"recall_all@5": 0.5},
            "session_measurable": {"5": 10},
            "session_population": {"5": "d" * 64},
        },
    }


def test_the_identity_names_the_driver_the_store_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    assert stdlib_sqlite3.sqlite_version != "3.99.1"
    monkeypatch.setattr(sqlite_compat, "sqlite3", _bundled_driver("3.99.1"))

    assert _environment_identity()["sqlite"] == "3.99.1"


def test_two_hosts_whose_store_sqlite_differs_are_not_comparable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sqlite_compat, "sqlite3", _bundled_driver("3.99.1"))
    baseline = _report(_environment_identity())
    monkeypatch.setattr(sqlite_compat, "sqlite3", _bundled_driver("3.99.2"))
    candidate = _report(_environment_identity())

    out = compare_reports(baseline, candidate, k=5)
    assert out.startswith("## Not comparable")
    assert "config.environment differs" in out


def test_two_runs_on_the_same_driver_still_compare(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sqlite_compat, "sqlite3", _bundled_driver("3.99.1"))
    baseline = _report(_environment_identity())
    candidate = _report(_environment_identity())

    out = compare_reports(baseline, candidate, k=5)
    assert not out.startswith("## Not comparable")
    assert "recall_all@5" in out


def test_a_host_on_the_stdlib_driver_records_the_stdlib_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sqlite_compat, "sqlite3", stdlib_sqlite3)
    identity = _environment_identity()
    assert identity["sqlite"] == stdlib_sqlite3.sqlite_version
    assert set(identity) == {"python", "platform", "sqlite", "numpy"}
