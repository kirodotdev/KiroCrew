"""scripts/build_app_usage_scores.py: what the App Store's usage scores are made of."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_app_usage_scores.py"
_spec = importlib.util.spec_from_file_location("build_app_usage_scores", _SCRIPT)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

DAYS = ["2026-12-01", "2026-12-02"]


def _series(on: object, opened: object, uninstalls: object = 0) -> dict[str, dict[str, object]]:
    return {
        mod.TURNED_ON: {d: on for d in DAYS},
        mod.OPENED: {d: opened for d in DAYS},
        mod.UNINSTALLS: {d: uninstalls for d in DAYS},
    }


def _report(apps: dict[str, object]) -> dict[str, object]:
    return {"days": ["2026-11-30", *DAYS], "apps": apps}


def test_rate_beats_size() -> None:
    data = _report({"big": _series(10000, 1000), "keen": _series(2000, 400)})
    scores = mod.build_scores(data, {"big", "keen"}, days=2)["scores"]
    assert scores["keen"] > scores["big"]


def test_tiny_sample_is_pulled_toward_the_mean() -> None:
    data = _report(
        {"solid": _series(5000, 750), "tiny": _series(2, 2), "rest": _series(20000, 1000)}
    )
    scores = mod.build_scores(data, {"solid", "tiny", "rest"}, days=2)["scores"]
    assert scores["solid"] > scores["tiny"]


def test_uninstalls_lower_the_score() -> None:
    data = _report({"kept": _series(3000, 300, 0), "left": _series(3000, 300, 200)})
    scores = mod.build_scores(data, {"kept", "left"}, days=2)["scores"]
    assert scores["kept"] > scores["left"]


def test_only_public_names_and_no_counts_are_written() -> None:
    data = _report(
        {
            "public-app": _series(100, 10),
            "amazon.secret": _series(900, 90),
            "private-x": _series(50, 5),
        }
    )
    out = mod.build_scores(data, {"public-app"}, days=2)
    assert list(out["scores"]) == ["public-app"]
    # The catalog's publish step stamps generatedAt and revision, and refuses
    # authored input that carries them.
    assert set(out) == {"schemaVersion", "source", "window", "scores"}
    assert out["schemaVersion"] == 1
    assert out["window"] == {"from": DAYS[0], "to": DAYS[-1], "days": 2}


def test_suppressed_and_missing_cells() -> None:
    assert mod.count("<3") == 1.0
    assert mod.count("1,234") == 1234.0
    assert mod.count(None) == 0.0
    data = _report({"a": {mod.TURNED_ON: {"2026-12-01": "<3"}}, "b": _series(100, 10)})
    assert set(mod.build_scores(data, {"a", "b"}, days=2)["scores"]) == {"a", "b"}


def test_main_writes_the_catalog_document(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(_report({"a": _series(100, 10), "z": _series(9, 9)})), encoding="utf-8"
    )
    catalog = tmp_path / "official-registry.json"
    catalog.write_text(json.dumps({"apps": [{"name": "a"}]}), encoding="utf-8")
    out = tmp_path / "usage-scores.json"
    assert mod.main([str(report), "--catalog", str(catalog), "--days", "2", "--out", str(out)]) == 0
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["schemaVersion"] == 1
    assert list(doc["scores"]) == ["a"]


def test_reads_the_report_frame_html(tmp_path: Path) -> None:
    body = json.dumps(_report({"a": _series(10, 1)}))
    page = tmp_path / "report.html"
    page.write_text(
        f'<html><script type="application/json" id="am-data">{body}</script></html>',
        encoding="utf-8",
    )
    assert mod.load_report(page)["apps"]["a"]
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        mod.load_report(bad)
