"""The V1 history migration reads what ``MemoryStore.append_history`` writes today."""

from __future__ import annotations

from pathlib import Path

from kiro_crew.memory import MemoryStore
from kiro_crew.vector_memory_runtime import migration


def _paragraphs(store: MemoryStore, tmp_path: Path) -> list[str]:
    return list(
        migration.history_paragraphs(
            store._files, tmp_path / "memory" / "history", min_chars=20, max_chars=2000
        )
    )


def test_history_paragraphs_reads_append_history_entries(tmp_path: Path):
    store = MemoryStore(workspace=tmp_path)
    store.append_history("The gateway restarted cleanly after the config change.")
    store.append_history("The nightly consolidation swept forty two fragments.")
    found = _paragraphs(store, tmp_path)
    assert len(found) == 2
    assert "gateway restarted" in found[0]
    assert "nightly consolidation" in found[1]
    assert not any(p.startswith("#") for p in found)


def test_history_paragraphs_keeps_a_titled_heading_and_the_legacy_format(tmp_path: Path):
    store = MemoryStore(workspace=tmp_path)
    history = tmp_path / "memory" / "history"
    history.mkdir(parents=True, exist_ok=True)
    # ``newline=""``: ``read_entry`` decodes bytes, so a translated ``\r\n`` would
    # stay in the paragraph on Windows.
    (history / "2026-01-02.md").write_text(
        "# 2026-01-02\n\n"
        "#### 10:00 deploy chat\nWe agreed to ship the gateway on Friday.\n\n"
        "[2026-01-02 11:00] The legacy bracketed entry still imports.\n",
        encoding="utf-8",
        newline="",
    )
    found = _paragraphs(store, tmp_path)
    assert found == [
        "10:00 deploy chat\nWe agreed to ship the gateway on Friday.",
        "[2026-01-02 11:00] The legacy bracketed entry still imports.",
    ]
