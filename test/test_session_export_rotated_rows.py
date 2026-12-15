"""A chat past the transcript rotation size exports and imports whole.

``ConversationLog.append`` moves the oldest rows of a transcript past its rotation
size (10 MB, shrunk here) into an archive head. The chat's earlier-history paging
still shows them, so the export must carry them and the import must land every one,
in order.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from session_transfer_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolate_import_tmp,
    _run_import,
    _stub_state,
)

_ROWS = 600
_PAD = "x" * 200
#: Small enough that 600 rows rotate several times, so the test writes kilobytes.
_MAX_BYTES = 60_000


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["json", "md"])
async def test_a_rotated_chat_round_trips_every_row(monkeypatch, tmp_path, fmt):
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard import session_transfer as st
    from kiro_crew.dashboard.chat_handlers import _ChatSlot
    from kiro_crew.dashboard.session_markdown import iter_session_markdown
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.history._SESSION_MAX_BYTES", _MAX_BYTES)
    src_log = ConversationLog(base_dir=tmp_path / "src")

    async def _real_save(state, slot, **_k):
        assert await asyncio.to_thread(cp._save_slot_to_history, state, slot, force=True)
        return True

    src = _stub_state(st, monkeypatch, save=_real_save)
    src.conversation_log = src_log
    slot = _ChatSlot("src-1")
    slot.title = "Long chat"
    slot._titled = True
    key = cp.slot_history_key(slot)
    want = []
    for i in range(_ROWS):
        role = "user" if i % 2 == 0 else "assistant"
        text = f"row {i} {_PAD}"
        want.append((role, text))
        await asyncio.to_thread(src_log.append, key, role, text)
    assert len(src_log.read_messages_chained(key)) < _ROWS, "the fixture did not rotate"
    assert len(src_log.read_messages_chained_full(key)) == _ROWS

    bundle = await st.build_transfer_bundle_async(src, slot, origin="")
    assert [(m["role"], m["content"]) for m in bundle["messages"]] == want

    if fmt == "md":
        assert "".join(iter_session_markdown(bundle)).count("\n## ") == _ROWS
        return

    dst_log = ConversationLog(base_dir=tmp_path / "dst")
    dst = _stub_state(st, monkeypatch, save=_real_save)
    dst.conversation_log = dst_log
    landed = await _run_import(
        st, monkeypatch, json.loads(json.dumps(bundle)), state=dst, return_slot=True
    )
    lines = dst_log._path(cp.slot_history_key(landed)).read_text(encoding="utf-8").splitlines()
    got = [(r["role"], r["content"]) for r in map(json.loads, lines[1:])]
    assert got == want
