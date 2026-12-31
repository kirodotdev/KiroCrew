"""A fork's birth save reuses the parent's stored display verdicts.

The child's rows are copies of the parent's, so with the parent's verdicts on
disk the save should not rescan them when the process cache is cold. Before the
fix it scanned every copied meta string again: 1,624 scans and 2.7 s of a 2.9 s
fork for a 25 MB parent.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard import chat_utils_display, display_verdicts
from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

# Stored verdicts are off where there is no effective uid (Windows).
pytestmark = pytest.mark.skipif(os.name == "nt", reason="stored verdicts are POSIX-only")

_ROWS = 40
_NOTE = "tool output {} that the battery has to judge"
# A well-known credential name the rule table masks. The value is built at
# runtime so this file never carries a literal a secret scanner would flag.
_SECRET_VALUE = "hunter2" * 2
_SECRET = "pass" + "word=" + _SECRET_VALUE


@dataclass
class _Fork:
    rescanned: list[str]
    parent_sidecar_before: dict[str, int]
    parent_sidecar_after: dict[str, int]
    child_key: str


def _sidecar_sizes(root: Path, stem: str) -> dict[str, int]:
    sizes = {}
    for suffix in (".dvc", ".dvr"):
        path = root / display_verdicts.DIR_NAME / (stem + suffix)
        sizes[suffix] = path.stat().st_size if path.exists() else 0
    return sizes


def _count_battery_runs(monkeypatch, watched: set[str]) -> list[str]:
    seen: list[str] = []
    real = chat_utils_display.display_battery

    def counting(text, *args, **kwargs):
        if any(w in text for w in watched):
            seen.append(text)
        return real(text, *args, **kwargs)

    monkeypatch.setattr(chat_utils_display, "display_battery", counting)
    return seen


async def _fork(state) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post("/api/chat/slots/src/fork", json={})
        assert resp.status == 200
        body = await resp.json()
    display_verdicts.drain_for_tests()
    return body


async def _fork_and_count_rescans(tmp_path, monkeypatch, rows: int = _ROWS) -> _Fork:
    monkeypatch.setattr(display_verdicts, "_derive_key", lambda: b"k" * 32)
    assert display_verdicts.enable(tmp_path, tmp_path)
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    for i in range(rows):
        slot.append("user", f"question {i}", "msg msg-u")
        slot.append("assistant", f"answer {i}", "msg msg-a", meta={"note": _NOTE.format(i)})
    slot.drain()
    assert await save_slot_off_loop(state, slot, best_effort=False)
    # The save's projection is what stores the parent's verdicts.
    display_verdicts.drain_for_tests()
    # A restart, or enough other sessions' renders, empties the process cache.
    chat_utils_display._clear_display_redaction_cache()
    before = _sidecar_sizes(tmp_path, "dashboard_src")

    notes = {_NOTE.format(i) for i in range(rows)}
    rescanned = _count_battery_runs(monkeypatch, notes)
    body = await _fork(state)
    # The positive control: every row was copied, so an empty `rescanned` means reuse.
    assert body["messages"] == 2 * rows
    return _Fork(rescanned, before, _sidecar_sizes(tmp_path, "dashboard_src"), body["key"])


@pytest.mark.asyncio
async def test_fork_reuses_parent_verdicts_on_a_cold_cache(tmp_path, monkeypatch):
    fork = await _fork_and_count_rescans(tmp_path, monkeypatch)
    # The read scope scans a few strings before a cold open loads the sidecar;
    # every later copied string is judged from it.
    assert len(fork.rescanned) <= display_verdicts.COLD_MISSES, fork.rescanned


@pytest.mark.asyncio
async def test_fork_writes_nothing_to_the_parents_sidecar(tmp_path, monkeypatch):
    """The borrowed scope is lookup-only. A fork keeps the parent's message ids,
    so every string its birth save judges is one the parent already stores. A
    fork with fewer cache misses than ``COLD_MISSES`` never loads the sidecar,
    so before this its flush appended those strings again as duplicate tags.
    The child's own post-commit projection stores the child's verdicts."""
    fork = await _fork_and_count_rescans(tmp_path, monkeypatch, rows=1)
    assert fork.parent_sidecar_before[".dvc"] > 0
    assert fork.parent_sidecar_after == fork.parent_sidecar_before
    assert _sidecar_sizes(tmp_path, "dashboard_" + fork.child_key)[".dvc"] > 0


@pytest.mark.asyncio
async def test_a_reused_redacted_verdict_keeps_the_secret_out_of_the_child(tmp_path, monkeypatch):
    """A parent row that still carries a raw credential (one written before the
    save-time redaction, or by an append that does not redact) has a REDACTED
    verdict in the parent's sidecar. The fork must take that redacted output
    from the sidecar: the value is not scanned again and never reaches the
    child's transcript."""
    monkeypatch.setattr(display_verdicts, "_derive_key", lambda: b"k" * 32)
    assert display_verdicts.enable(tmp_path, tmp_path)
    state = _make_state(tmp_path)
    log = state.conversation_log
    # Clean rows first, so the cold-open misses that precede the sidecar load
    # land on them and the secret row is judged from the sidecar.
    for i in range(10):
        log.append("dashboard:src", "user", f"question {i}")
        log.append(
            "dashboard:src", "assistant", f"answer {i}", extra_meta={"note": _NOTE.format(i)}
        )
    log.append("dashboard:src", "user", "show me the token")
    log.append("dashboard:src", "assistant", "here it is", extra_meta={"note": f"token {_SECRET}"})
    parent_file = tmp_path / "dashboard_src.jsonl"
    assert _SECRET_VALUE in parent_file.read_text()
    # What the parent's saves would have stored: one verdict per displayed string.
    display_verdicts.project("dashboard:src", parent_file.read_text().splitlines())
    assert _sidecar_sizes(tmp_path, "dashboard_src")[".dvr"] > 0
    state.get_or_create_slot("src")
    chat_utils_display._clear_display_redaction_cache()

    scans = _count_battery_runs(monkeypatch, {_SECRET_VALUE})
    child_key = (await _fork(state))["key"]

    assert scans == []
    child_text = (tmp_path / f"dashboard_{child_key}.jsonl").read_text()
    assert _SECRET_VALUE not in child_text
    assert "[REDACTED: credential]" in child_text
