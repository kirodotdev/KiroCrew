"""The intent-summary sidecar is read back only for the transcript it was cut from: reclaim
leaves ``.intents`` in place, and a Bot's DM chat (``dashboard:member-<slug>``) is recreated
under the same key, so the new chat must not be served the reclaimed chat's summary."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

from session_storage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _DAY,
    _NOW,
    _cli_half,
    _fresh_scan_cache,
    _index,
    stores_fixture,
)

from kiro_crew import session_storage
from kiro_crew.dashboard import chat_summary
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import _safe_key

_KEY = "dashboard:member-alice"


_PAYLOAD = {
    "intents": [{"title": "Ship the 2.0 release", "status": "active"}],
    "constraints": ["build with the release flag set"],
}


def _summarized_old_chat(log: ConversationLog) -> None:
    # A fixed ``created_at``, so a chat recreated later never shares it on a coarse clock.
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {"_type": "metadata", "created_at": "2026-01-01T00:00:00+00:00"}
    rows = [meta, {"role": "user", "content": "plan the 2.0 release"}]
    rows.append({"role": "assistant", "content": "here is the plan"})
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    old = _NOW - 40 * _DAY
    os.utime(log._path(_KEY), (old, old))
    sig = log.session_mtime(_KEY)
    assert log.set_cached_intent_summary(_KEY, _PAYLOAD, sig, log.rotation_generation(_KEY))


def _reclaim(kiro_home: Path, *, empty: bool) -> str:
    _cli_half(kiro_home, "aaaa1111", log_bytes=8, age_days=40)
    index = _index({"aaaa1111": _safe_key(_KEY)})
    batch = session_storage.move_to_trash(["aaaa1111"], reason="manual", index=index, now=_NOW)
    assert batch.sessions == 1
    if empty:
        session_storage.empty_trash([batch.batch_id])
    return batch.batch_id


def test_a_chat_recreated_after_reclaim_reads_no_summary_of_the_reclaimed_chat(
    stores: tuple[Path, Path],
) -> None:
    crew_home, kiro_home = stores
    sessions = crew_home / "sessions"
    log = ConversationLog(base_dir=sessions)
    _summarized_old_chat(log)
    _reclaim(kiro_home, empty=True)
    assert not log._path(_KEY).exists()

    # The Bot is opened again: its chat starts over under the same key.
    fresh = ConversationLog(base_dir=sessions)
    fresh.append(_KEY, "user", "what's on the calendar today?")

    assert fresh.read_intent_summary(_KEY) == (None, False)
    assert fresh.get_cached_intent_summary(_KEY) is None


def test_the_summary_still_reads_back_for_its_own_transcript(tmp_path: Path) -> None:
    """The summarized chat keeps its summary: fresh while unchanged, stale once it moves on."""
    log = ConversationLog(base_dir=tmp_path)
    log.append(_KEY, "user", "plan the 2.0 release")
    sig = log.session_mtime(_KEY)
    assert log.set_cached_intent_summary(_KEY, _PAYLOAD, sig, log.rotation_generation(_KEY))

    payload, stale = log.read_intent_summary(_KEY)
    assert payload is not None and payload["intents"][0]["title"] == "Ship the 2.0 release"
    assert stale is False

    log.append(_KEY, "user", "and the changelog")
    os.utime(log._path(_KEY), (sig + 5, sig + 5))
    payload, stale = log.read_intent_summary(_KEY)
    assert payload is not None
    assert stale is True


def test_the_panel_and_tool_reader_shows_no_summary_for_the_recreated_chat(
    stores: tuple[Path, Path],
) -> None:
    """``read_cached_intent_summary`` is the read the panel and ``session_summary`` use."""
    crew_home, kiro_home = stores
    sessions = crew_home / "sessions"
    slot = _ChatSlot("member-alice")
    assert slot_history_key(slot) == _KEY
    _summarized_old_chat(ConversationLog(base_dir=sessions))
    _reclaim(kiro_home, empty=False)

    fresh = ConversationLog(base_dir=sessions)
    # Opened again and not saved yet: no transcript is on disk.
    assert asyncio.run(chat_summary.read_cached_intent_summary(fresh, slot)) == (None, False)
    fresh.append(_KEY, "user", "what's on the calendar today?")

    assert asyncio.run(chat_summary.read_cached_intent_summary(fresh, slot)) == (None, False)


def test_a_restored_chat_still_reads_its_summary_fresh(stores: tuple[Path, Path]) -> None:
    crew_home, kiro_home = stores
    sessions = crew_home / "sessions"
    _summarized_old_chat(ConversationLog(base_dir=sessions))
    batch_id = _reclaim(kiro_home, empty=False)

    assert session_storage.restore(batch_id) == 1
    payload, stale = ConversationLog(base_dir=sessions).read_intent_summary(_KEY)

    assert payload is not None and payload["intents"][0]["title"] == "Ship the 2.0 release"
    assert stale is False


def test_another_transcript_with_the_same_signature_reads_no_summary(tmp_path: Path) -> None:
    """The identity decides even when ``sig`` and ``gen`` match (one mtime tick apart)."""
    log = ConversationLog(base_dir=tmp_path)
    _summarized_old_chat(log)
    path = log._path(_KEY)
    sig = log.session_mtime(_KEY)
    meta = {"_type": "metadata", "created_at": "2026-02-02T00:00:00+00:00"}
    rows = [meta, {"role": "user", "content": "a different chat"}]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    os.utime(path, (sig, sig))
    log._invalidate_cache(_KEY)
    assert log.session_mtime(_KEY) == sig

    assert log.get_cached_intent_summary(_KEY) is None
    assert log.read_intent_summary(_KEY) == (None, False)


def test_a_sidecar_with_no_recorded_identity_keeps_the_signature_contract(tmp_path: Path) -> None:
    """A sidecar written before the identity was recorded reads as it always did."""
    log = ConversationLog(base_dir=tmp_path)
    log.append(_KEY, "user", "plan the 2.0 release")
    sig = log.session_mtime(_KEY)
    path = log._intent_summary_cache_path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({**_PAYLOAD, "sig": sig, "gen": log.rotation_generation(_KEY)}),
        encoding="utf-8",
    )

    assert log.read_intent_summary(_KEY)[1] is False
    assert log.get_cached_intent_summary(_KEY) is not None
    log.append(_KEY, "user", "and the changelog")
    os.utime(log._path(_KEY), (sig + 5, sig + 5))
    payload, stale = log.read_intent_summary(_KEY)
    assert payload is not None and stale is True


def test_a_transcript_with_no_created_at_keeps_the_signature_contract(tmp_path: Path) -> None:
    log = ConversationLog(base_dir=tmp_path)
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"role": "user", "content": "hello"}) + "\n", encoding="utf-8")
    assert log.thread_transcript_identity(_KEY) is None
    sig = log.session_mtime(_KEY)
    assert log.set_cached_intent_summary(_KEY, _PAYLOAD, sig, log.rotation_generation(_KEY))

    assert log.read_intent_summary(_KEY)[1] is False
    assert log.get_cached_intent_summary(_KEY) is not None


def test_a_removed_chat_with_no_created_at_reads_no_summary(tmp_path: Path) -> None:
    """Its summary records ``transcript_created_at: null``; once reclaimed, neither
    reader returns it, before the recreated chat's first save or after it."""
    log = ConversationLog(base_dir=tmp_path)
    path = log._path(_KEY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"role": "user", "content": "hello"}) + "\n", encoding="utf-8")
    assert log.set_cached_intent_summary(_KEY, _PAYLOAD, log.session_mtime(_KEY), 0)
    sidecar = json.loads(log._intent_summary_cache_path(_KEY).read_text(encoding="utf-8"))
    assert sidecar["transcript_created_at"] is None
    path.unlink()
    log._invalidate_cache(_KEY)
    slot = _ChatSlot("member-alice")

    for _save in range(2):
        assert log.read_intent_summary(_KEY) == (None, False)
        assert asyncio.run(chat_summary.read_cached_intent_summary(log, slot)) == (None, False)
        log.append(_KEY, "user", "what's on the calendar today?")
