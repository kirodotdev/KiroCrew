from __future__ import annotations

from pathlib import Path

from kiro_crew.decisions.local_models import LOCAL_MODELS

GUIDE = Path(__file__).resolve().parents[1] / "src/kiro_crew/docs/decisions.md"


def _section() -> str:
    text = GUIDE.read_text(encoding="utf-8")
    start = text.index("## Running a model on this machine")
    return text[start : text.index("\n## ", start + 1)]


def _rows() -> dict[str, list[str]]:
    rows = {}
    for line in _section().splitlines():
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if line.startswith("| ") and len(cells) == 6:
            rows[cells[0]] = cells
    return rows


def test_the_time_column_names_its_two_statistics() -> None:
    rows = _rows()

    assert rows["Model"][5] == "Time per decision (CPU): median, 95th percentile"
    for model in LOCAL_MODELS:
        assert "up to" not in rows[model.name][5], model.id


def test_each_recommended_figure_is_the_catalog_threshold() -> None:
    rows = _rows()

    for model in LOCAL_MODELS:
        assert rows[model.name][4] == f"{model.recommended_total_ram_gb} GB total", model.id


def test_the_guide_names_the_reading_allowance_instead_of_a_strict_cutoff() -> None:
    text = " ".join(_section().split())

    assert "a reading up to 1.5 GB below a figure still meets it" in text
    assert "below 13 GB" not in text
