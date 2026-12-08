"""The History copy a fresh cron tab reopen makes keeps the pictures its rows show.

With ``on_tab_close="fresh"``, a run that reopens a tab the person closed hides the
tab's rows and copies them to a History chat of their own
(``cron_inject._copy_hidden_rows_to_history``). A result row that shows a picture
names the stored copy in the JOB's attachments directory
(``cron_<id>.attachments/``, :mod:`kiro_crew.chat_attachments`), and that
directory leaves with the job's transcript when the person deletes that chat
(``delete_session``). A fork copies such pictures into its own directory so it
outlives its source; these tests ask the same of the History copy.

They drive the real ``ensure_cron_slot`` (the run-start pre-create) over a real
transcript in ``tmp_path``, then the real ``delete_session``, and check that
every picture the copy's rows name is still a file.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from chat_test_helpers import _make_state
from image_destination_helpers import md_image_dest

from kiro_crew.chat_attachments import attachments_dir
from kiro_crew.cron import CronJob
from kiro_crew.dashboard import cron_inject
from kiro_crew.history import _safe_key
from kiro_crew.messaging.outbound_files import iter_local_refs, local_destination

JOB_ID = "report1"
KEY = f"cron:{JOB_ID}"

PNG_BYTES = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)


def _ts(i: int) -> str:
    return f"2026-11-01T00:00:{i:02d}.000000+00:00"


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, opened: Any) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    # ``delete_session`` opens the log's search index (SQLite); close it at teardown.
    opened(st.conversation_log._catalog_projection.search_index)
    return st


def _stored_picture(tmp_path: Path, name: str, payload: bytes) -> Path:
    """A picture as the job's earlier persist stored it: in the job's attachments folder."""
    folder = attachments_dir(tmp_path, _safe_key(KEY))
    folder.mkdir(parents=True, exist_ok=True)
    stored = folder / f"{payload.hex()[:16]}-{name}"
    stored.write_bytes(payload)
    return stored


def _closed_tab_with_pictures(tmp_path: Path, runs: int) -> list[Path]:
    """*runs* prompt/result pairs, each result showing its own stored picture."""
    lines = [
        json.dumps(
            {
                "_type": "metadata",
                "created_at": "2026-11-01T00:00:00",
                "title": "Cron: queue report",
                "closed": True,
                "closed_id": "c1",
                "person_close_id": "c1",
            }
        )
    ]
    pictures = []
    for run in range(runs):
        shot = _stored_picture(tmp_path, f"chart{run}.png", PNG_BYTES + bytes([run]))
        pictures.append(shot)
        lines.append(json.dumps({"role": "user", "content": "report", "ts": _ts(2 * run)}))
        lines.append(
            json.dumps(
                {
                    "role": "assistant",
                    "content": f"# Cron Job Result: queue report\n\nRun {run}\n\n"
                    f"![chart]({md_image_dest(shot)})",
                    "ts": _ts(2 * run + 1),
                }
            )
        )
    (tmp_path / f"{_safe_key(KEY)}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return pictures


def _copy_key(state: Any, tmp_path: Path) -> str:
    [copy] = [
        p.stem
        for p in tmp_path.glob(f"{_safe_key(KEY)}_*.jsonl")
        if state.conversation_log.get_metadata(p.stem).get("cron_run") == "tab"
    ]
    return state.conversation_log.get_metadata(copy)["linked_session_key"]


def _pictures_named(state: Any, key: str) -> list[Path]:
    named = []
    for row in state.conversation_log.read_messages(key):
        for ref in iter_local_refs(str(row.get("content", ""))):
            source = local_destination(ref.dest)
            if source is not None:
                named.append(source)
    return named


@pytest.mark.asyncio
@pytest.mark.parametrize("runs", [1, 5, 12])
async def test_the_copy_keeps_its_pictures_after_the_jobs_chat_is_deleted(
    state: Any, tmp_path: Path, runs: int
) -> None:
    _closed_tab_with_pictures(tmp_path, runs)
    await cron_inject.ensure_cron_slot(
        state, CronJob(id=JOB_ID, name="queue report", message="report", on_tab_close="fresh")
    )
    link = _copy_key(state, tmp_path)
    assert len(_pictures_named(state, link)) == runs

    # The person deletes the job's own chat from History; the copy stays listed.
    assert state.conversation_log.delete_session(KEY)

    missing = [p for p in _pictures_named(state, link) if not p.is_file()]
    assert not missing, f"{len(missing)} of {runs} pictures in the History copy are gone"


@pytest.mark.asyncio
async def test_the_copy_names_its_own_folder_and_the_job_keeps_its_rows(
    state: Any, tmp_path: Path
) -> None:
    _closed_tab_with_pictures(tmp_path, 2)
    await cron_inject.ensure_cron_slot(
        state, CronJob(id=JOB_ID, name="queue report", message="report", on_tab_close="fresh")
    )
    link = _copy_key(state, tmp_path)
    own = attachments_dir(tmp_path, _safe_key(link))

    assert all(p.parent == own for p in _pictures_named(state, link))
    # The job's transcript is untouched: its rows still name its own folder.
    job_dir = attachments_dir(tmp_path, _safe_key(KEY))
    assert all(p.parent == job_dir and p.is_file() for p in _pictures_named(state, KEY))
