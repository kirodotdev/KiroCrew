"""A cron job's ``on_tab_close="fresh"``: a run reopening its closed tab shows it empty.

The rows stay in the ``cron:<id>`` transcript below the tab's display floor
(``dashboard/display_floor.py``); the default ``resume`` reopens with them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.chat_attachments import iter_local_refs, local_destination
from kiro_crew.cron import CronJob
from kiro_crew.cron_service.fields import build_job
from kiro_crew.cron_service.store import _job_from_record, job_record
from kiro_crew.dashboard import chat_handlers, cron_inject
from kiro_crew.dashboard.chat_persistence_parts.save_transaction import save_slot_off_loop
from kiro_crew.dashboard.chat_utils_slots import cron_tab_name
from kiro_crew.dashboard.display_floor import DISPLAY_FLOOR_KEY
from kiro_crew.dashboard.handlers import api_sessions
from kiro_crew.dashboard.relay_archive import is_cron_run_read_only
from kiro_crew.execution_context import read_session_execution
from kiro_crew.history import _safe_key
from kiro_crew.history_late_results import carrying
from kiro_crew.testing.wait import async_wait_until

JOB_ID = "report1"
KEY = f"cron:{JOB_ID}"


def _ts(i: int) -> str:
    return f"2026-11-01T00:00:{i:02d}.000000+00:00"


def _write_transcript(tmp_path: Any, count: int, **meta: Any) -> None:
    lines = [json.dumps({"_type": "metadata", "created_at": "2026-11-01T00:00:00", **meta})]
    lines += [
        json.dumps(
            {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}", "ts": _ts(i)}
        )
        for i in range(count)
    ]
    (tmp_path / f"{_safe_key(KEY)}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture()
def state(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    st = _make_state(tmp_path)
    st.push_slots_update = lambda: None  # type: ignore[method-assign]
    # The tab's workspace is resolved from the agent config, which is not under test.
    monkeypatch.setattr(cron_inject, "cron_tab_workspace", lambda job: "")
    # The execution binder opens its own log; it reads the same files, as it does live.
    monkeypatch.setattr("kiro_crew.history._sessions_dir", lambda: tmp_path)
    return st


def _job(on_tab_close: str) -> CronJob:
    return CronJob(id=JOB_ID, name="queue report", message="report", on_tab_close=on_tab_close)


async def _detail(state: Any, query: str = "") -> dict[str, Any]:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.get(f"/api/chat/slots/cron-{JOB_ID}{query}")
        assert resp.status == 200
        return await resp.json()


class TestReopenAfterClose:
    @pytest.mark.asyncio
    async def test_fresh_reopens_empty_and_keeps_the_rows(self, state: Any, tmp_path: Any) -> None:
        _write_transcript(tmp_path, 6, closed=True, closed_id="c1", person_close_id="c1")

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        slot = state.get_slot(f"cron-{JOB_ID}")
        assert slot.linked_session_key == KEY
        assert slot.messages == []
        assert state.conversation_log.get_metadata(KEY)[DISPLAY_FLOOR_KEY] == _ts(5)
        assert len(state.conversation_log.read_messages(KEY)) == 6
        body = await _detail(state, "?limit=50")
        assert body["messages"] == []
        assert body["has_more"] is False

    @pytest.mark.asyncio
    async def test_resume_reopens_with_the_rows(self, state: Any, tmp_path: Any) -> None:
        _write_transcript(tmp_path, 6, closed=True, closed_id="c1", person_close_id="c1")

        await cron_inject.ensure_cron_slot(state, _job("resume"))

        slot = state.get_slot(f"cron-{JOB_ID}")
        assert [m["content"] for m in slot.messages] == [f"m{i}" for i in range(6)]
        assert DISPLAY_FLOOR_KEY not in state.conversation_log.get_metadata(KEY)

    @pytest.mark.asyncio
    async def test_resume_does_not_bring_back_rows_a_fresh_reopen_hid(
        self, state: Any, tmp_path: Any
    ) -> None:
        _write_transcript(tmp_path, 6, closed=True, closed_id="c1", **{DISPLAY_FLOOR_KEY: _ts(3)})

        await cron_inject.ensure_cron_slot(state, _job("resume"))

        assert [m["content"] for m in state.get_slot(f"cron-{JOB_ID}").messages] == ["m4", "m5"]

    @pytest.mark.asyncio
    async def test_fresh_after_a_close_the_person_did_not_make_hydrates_as_before(
        self, state: Any, tmp_path: Any
    ) -> None:
        # The idle sweep's archive stamps the close but is not the person's.
        _write_transcript(tmp_path, 4, closed=True, closed_id="c1")

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        assert len(state.get_slot(f"cron-{JOB_ID}").messages) == 4
        assert DISPLAY_FLOOR_KEY not in state.conversation_log.get_metadata(KEY)

    @pytest.mark.asyncio
    async def test_fresh_after_a_close_with_no_id_hydrates_as_before(
        self, state: Any, tmp_path: Any
    ) -> None:
        # An older build's close, or the stamp a failed resume restores, has no id.
        _write_transcript(tmp_path, 4, closed=True)

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        assert len(state.get_slot(f"cron-{JOB_ID}").messages) == 4
        assert DISPLAY_FLOOR_KEY not in state.conversation_log.get_metadata(KEY)

    def test_a_close_replaced_since_the_read_writes_no_floor(
        self, state: Any, tmp_path: Any
    ) -> None:
        _write_transcript(tmp_path, 4, closed=True, closed_id="c2", person_close_id="c2")
        log = state.conversation_log
        real = log.get_metadata_status

        def stale_read(key: str) -> tuple[dict, bool]:
            meta, readable = real(key)
            return {**meta, "closed_id": "c1", cron_inject.PERSON_CLOSE_KEY: "c1"}, readable

        log.get_metadata_status = stale_read  # type: ignore[method-assign]
        assert cron_inject.start_fresh_cron_tab(log, JOB_ID) is False
        log.get_metadata_status = real  # type: ignore[method-assign]
        assert DISPLAY_FLOOR_KEY not in log.get_metadata(KEY)
        # Nor is the History copy of the rows it would have hidden kept.
        assert [s["key"] for s in log.list_sessions()] == [_safe_key(KEY)]


def _png(i: int) -> bytes:
    """A distinct small picture's bytes."""
    return b"\x89PNG\r\n\x1a\n" + bytes([i]) * 64


def _picture_path(content: str) -> Path:
    """The one local picture *content* shows, parsed as the markdown reader parses it."""
    (ref,) = iter_local_refs(content)
    path = local_destination(ref.dest)
    assert path is not None
    return path


async def _history_rows(state: Any) -> list[dict[str, Any]]:
    """The Older Sessions pane's rows: closed chats a person started or can resume."""
    app = _make_app(state)
    app.router.add_get("/api/sessions", api_sessions)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/sessions?limit=30&exclude_open=1&user_only=1")
        assert resp.status == 200
        return (await resp.json())["sessions"]


class TestHiddenRowsInHistory:
    """The rows a fresh reopen hides are listed in History as a chat of their own."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("memory_mode", ["persistent", "incognito"])
    async def test_a_fresh_reopen_lists_the_hidden_rows_as_a_chat_that_resumes(
        self, state: Any, tmp_path: Any, memory_mode: str
    ) -> None:
        _write_transcript(
            tmp_path,
            4,
            title="Cron: queue report",
            title_origin="user",
            agent="writer",
            memory_mode=memory_mode,
            closed=True,
            closed_id="c1",
            person_close_id="c1",
        )

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        rows = await _history_rows(state)
        assert len(rows) == 1, rows
        row = rows[0]
        assert row["title"] == "Cron: queue report"
        log = state.conversation_log
        meta = log.get_metadata(row["key"])
        link = meta["linked_session_key"]
        assert _safe_key(link) == row["key"] and link.startswith(f"{KEY}:")
        assert (meta["closed"], meta["cron_run"], meta["agent"]) == (True, "tab", "writer")
        assert meta["memory_mode"] == memory_mode
        assert [m["content"] for m in log.read_messages(link)] == [f"m{i}" for i in range(4)]
        bound = read_session_execution(link)
        assert bound is not None
        assert (bound.template_id, bound.memory_mode) == ("writer", memory_mode)
        # The job's own transcript keeps every row.
        assert len(log.read_messages(KEY)) == 4

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/{row['key']}/resume", json={"key": row["key"]}
            )
            assert resp.status == 200
            body = await resp.json()
        assert body["key"] == cron_tab_name(link)
        assert [m["content"] for m in body["messages"]] == [f"m{i}" for i in range(4)]
        resumed = state.get_slot(cron_tab_name(link))
        assert resumed.linked_session_key == link
        assert not is_cron_run_read_only(resumed)

    @pytest.mark.asyncio
    async def test_a_later_fresh_reopen_copies_only_the_rows_since_the_last(
        self, state: Any, tmp_path: Any
    ) -> None:
        _write_transcript(
            tmp_path,
            6,
            title="Cron: queue report",
            closed=True,
            closed_id="c2",
            person_close_id="c2",
            **{DISPLAY_FLOOR_KEY: _ts(3)},
        )

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        rows = await _history_rows(state)
        assert len(rows) == 1, rows
        copied = state.conversation_log.read_messages(rows[0]["key"])
        assert [m["content"] for m in copied] == ["m4", "m5"]

    @pytest.mark.asyncio
    async def test_the_copy_keeps_the_tabs_turn_openers(self, state: Any, tmp_path: Any) -> None:
        """Cron notifications and a report stay in order, as in a fork; a system row does not."""
        rows = [
            ("inject", "[Cron notification: queue report] run"),
            ("assistant", "Queued 3 reports."),
            ("user", "Check the archive too"),
            ("system", "Stopped"),
            ("subagent", "[Subagent completion event] w1 finished: archive is clean"),
            ("assistant", "The archive is clean."),
        ]
        _write_transcript(tmp_path, 0, closed=True, closed_id="c1", person_close_id="c1")
        with (tmp_path / f"{_safe_key(KEY)}.jsonl").open("a", encoding="utf-8") as f:
            for i, (role, content) in enumerate(rows):
                meta = {"injectKind": "cron"} if role == "inject" else {}
                entry = {"role": role, "content": content, "ts": _ts(i), "meta": meta}
                f.write(json.dumps(entry) + "\n")

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        (row,) = await _history_rows(state)
        copied = state.conversation_log.read_messages(row["key"])
        assert [(m["role"], m["content"]) for m in copied] == [r for r in rows if r[0] != "system"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("carrier", ["user", "assistant"])
    async def test_the_copy_leaves_out_a_tool_result_saved_on_a_copied_row(
        self, state: Any, tmp_path: Any, carrier: str
    ) -> None:
        """The tool row is not copied, so neither is its result, wherever it was saved."""
        rows = [
            {"role": "user", "content": "go", "meta": {"mid": "m-1"}},
            {"role": "tool", "content": "Tool: Terminal", "meta": {"mid": "m-2"}},
            carrying(
                {"role": carrier, "content": "x", "meta": {"mid": "m-3"}},
                {"m-2": {"done": True, "output": "outneedle"}},
            ),
        ]
        _write_transcript(tmp_path, 0, closed=True, closed_id="c1", person_close_id="c1")
        with (tmp_path / f"{_safe_key(KEY)}.jsonl").open("a", encoding="utf-8") as f:
            f.writelines(json.dumps({**row, "ts": _ts(i)}) + "\n" for i, row in enumerate(rows))

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        (row,) = await _history_rows(state)
        copied = state.conversation_log.read_messages(row["key"])
        assert [(m["content"], m["meta"]) for m in copied] == [
            ("go", {"mid": "m-1"}),
            ("x", {"mid": "m-3"}),
        ]
        assert "outneedle" not in state.conversation_log._path(row["key"]).read_text()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pictures", [1, 5])
    async def test_the_copy_keeps_its_pictures_once_the_jobs_chat_is_deleted(
        self, state: Any, tmp_path: Any, pictures: int
    ) -> None:
        # Each run's result shows a chart stored in the job transcript's own folder,
        # the folder deleting the job's chat purges.
        job_dir = tmp_path / f"{_safe_key(KEY)}.attachments"
        job_dir.mkdir()
        charts = []
        for i in range(pictures):
            chart = job_dir / f"{i:08x}-chart.png"
            chart.write_bytes(_png(i))
            charts.append(chart)
        meta = {"title": "Cron: queue report", "title_origin": "user", "closed": True}
        meta |= {"closed_id": "c1", "person_close_id": "c1"}
        lines = [json.dumps({"_type": "metadata", "created_at": "2026-11-01T00:00:00", **meta})]
        for i, chart in enumerate(charts):
            lines.append(json.dumps({"role": "user", "content": "report", "ts": _ts(2 * i)}))
            row = {"role": "assistant", "content": f"run {i}\n\n![chart](<{chart.as_posix()}>)"}
            lines.append(json.dumps({**row, "ts": _ts(2 * i + 1)}))
        (tmp_path / f"{_safe_key(KEY)}.jsonl").write_text("\n".join(lines) + "\n", "utf-8")

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        (row,) = await _history_rows(state)
        log = state.conversation_log
        copy_key = log.get_metadata(row["key"])["linked_session_key"]
        copy_dir = tmp_path / f"{_safe_key(copy_key)}.attachments"
        # The job keeps its own rows, naming its own folder.
        assert [
            _picture_path(m["content"]) for m in log.read_messages(KEY) if "![" in m["content"]
        ] == charts
        log.delete_session(KEY)
        assert not any(chart.exists() for chart in charts)

        shown = [m["content"] for m in log.read_messages(copy_key) if "![" in m["content"]]
        assert len(shown) == pictures
        for i, content in enumerate(shown):
            assert content.startswith(f"run {i}\n\n![chart](")
            stored = _picture_path(content)
            assert stored.parent == copy_dir and stored.read_bytes() == _png(i)

    @pytest.mark.asyncio
    async def test_the_copy_keeps_a_regenerated_replys_picture(
        self, state: Any, tmp_path: Any
    ) -> None:
        # The result's other reply, kept by Regenerate, shows a chart from the job's folder.
        job_dir = tmp_path / f"{_safe_key(KEY)}.attachments"
        job_dir.mkdir()
        chart = job_dir / "00000000-chart.png"
        chart.write_bytes(_png(7))
        meta = {"title": "Cron: queue report", "closed": True, "closed_id": "c1"}
        meta |= {"person_close_id": "c1"}
        variant = {"content": f"retry\n\n![chart](<{chart.as_posix()}>)"}
        rows = [
            {"role": "user", "content": "report", "ts": _ts(0)},
            {"role": "assistant", "content": "run", "variants": [variant], "ts": _ts(1)},
        ]
        lines = [json.dumps({"_type": "metadata", "created_at": "2026-11-01T00:00:00", **meta})]
        lines += [json.dumps(row) for row in rows]
        (tmp_path / f"{_safe_key(KEY)}.jsonl").write_text("\n".join(lines) + "\n", "utf-8")

        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        (row,) = await _history_rows(state)
        log = state.conversation_log
        copy_key = log.get_metadata(row["key"])["linked_session_key"]
        copy_dir = tmp_path / f"{_safe_key(copy_key)}.attachments"
        log.delete_session(KEY)
        assert not chart.exists()

        (reply,) = [m for m in log.read_messages(copy_key) if m.get("variants")]
        (content,) = [v["content"] for v in reply["variants"]]
        assert content.startswith("retry\n\n![chart](")
        stored = _picture_path(content)
        assert stored.parent == copy_dir and stored.read_bytes() == _png(7)


class TestThePersonsClose:
    @pytest.mark.asyncio
    async def test_closing_the_tab_marks_the_close_as_the_persons(
        self, state: Any, tmp_path: Any
    ) -> None:
        _write_transcript(tmp_path, 4)
        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.delete(f"/api/chat/slots/cron-{JOB_ID}")
            assert resp.status == 200

        meta = state.conversation_log.get_metadata(KEY)
        assert meta["closed"] is True
        assert meta[cron_inject.PERSON_CLOSE_KEY] == meta["closed_id"]


def _on_disk(state: Any) -> list[str]:
    return [m["content"] for m in state.conversation_log.read_messages(KEY)]


async def _run_lands(state: Any, result: str) -> None:
    """A run's result reaches the tab and, off the loop, the transcript."""
    cron_inject.inject_cron_result_to_dashboard(
        state, _job("fresh"), result, include_prompt=False, history=None
    )
    await async_wait_until(lambda: any(result in row for row in _on_disk(state)), off_loop=True)


class TestRewindInAFlooredTab:
    """A rewind rewrites the tab's window; the rows the floor hides are not in it."""

    async def _fresh_reopen(self, state: Any, tmp_path: Any) -> list[str]:
        _write_transcript(tmp_path, 6)
        await cron_inject.ensure_cron_slot(state, _job("fresh"))
        async with TestClient(TestServer(_make_app(state))) as client:
            assert (await client.delete(f"/api/chat/slots/cron-{JOB_ID}")).status == 200
        await cron_inject.ensure_cron_slot(state, _job("fresh"))
        return [f"m{i}" for i in range(6)]

    async def _resume_after_a_fresh_reopen(self, state: Any, tmp_path: Any) -> list[str]:
        _write_transcript(tmp_path, 6, closed=True, closed_id="c1", **{DISPLAY_FLOOR_KEY: _ts(3)})
        await cron_inject.ensure_cron_slot(state, _job("resume"))
        return [f"m{i}" for i in range(4)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reopen", ["_fresh_reopen", "_resume_after_a_fresh_reopen"])
    async def test_a_rewind_keeps_the_hidden_rows(
        self, state: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, reopen: str
    ) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock())
        state.sessions._session_map.get = MagicMock(return_value="")
        hidden = await getattr(self, reopen)(state, tmp_path)
        slot = state.get_slot(f"cron-{JOB_ID}")
        # Slot detail's idle reconcile leaves them out of the tab's window.
        await _detail(state)
        assert not any(m["content"] in hidden for m in slot.messages)
        await _run_lands(state, "run result")
        reply = slot.append("user", "follow-up", "msg msg-u")
        assert await save_slot_off_loop(state, slot, best_effort=False)
        # The next run lands before the tab's next save.
        await _run_lands(state, "next run result")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                f"/api/chat/slots/cron-{JOB_ID}/rewind",
                json={"ts": reply["ts"], "content": "edited follow-up"},
            )
            assert resp.status == 200
        if slot.task:
            slot.task.cancel()

        assert _on_disk(state)[: len(hidden)] == hidden


def _restored_floored_slot(state: Any, tmp_path: Any) -> Any:
    _write_transcript(tmp_path, 10, **{DISPLAY_FLOOR_KEY: _ts(5)})
    slot = state.get_or_create_slot(name=f"cron-{JOB_ID}")
    slot.linked_session_key = KEY
    # As the restore after a restart loads it: every row, with its own ``ts``.
    for row in state.conversation_log.read_messages(KEY):
        slot.append(
            row["role"], row["content"], "msg", ts=row["ts"], broadcast=False, mint_mid=False
        )
    slot._disk_window_len = len(slot.messages)
    slot._dirty = False
    return slot


class TestTabHistoryStopsAtTheFloor:
    """A restored tab's window still holds old rows; the history read never serves them."""

    @pytest.fixture()
    def floored_slot(self, state: Any, tmp_path: Any) -> Any:
        return _restored_floored_slot(state, tmp_path)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("query", ["", "?limit=50"])
    async def test_newest_page_starts_after_the_floor(
        self, state: Any, floored_slot: Any, query: str
    ) -> None:
        body = await _detail(state, query)

        assert [m["content"] for m in body["messages"]] == ["m6", "m7", "m8", "m9"]
        assert body["has_more"] is False
        assert body["next_before"] == 6
        assert body["total"] == 10

    @pytest.mark.asyncio
    async def test_a_cursor_read_offers_nothing_older(self, state: Any, floored_slot: Any) -> None:
        body = await _detail(state, "?limit=50&cursor=1")

        assert [m["content"] for m in body["messages"]] == ["m6", "m7", "m8", "m9"]
        assert body["has_more"] is False

    @pytest.mark.asyncio
    async def test_a_cursor_read_cut_by_bytes_still_offers_the_rows_after_the_floor(
        self, state: Any, floored_slot: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A budget no row fits: the page sends only its newest row.
        monkeypatch.setattr(chat_handlers, "SLOT_DETAIL_PAGE_BYTE_BUDGET", 1)

        body = await _detail(state, "?limit=50&cursor=1&page_bytes=1")

        assert [m["content"] for m in body["messages"]] == ["m9"]
        assert body["has_more"] is True
        assert body["next_before"] == 9

    @pytest.mark.asyncio
    async def test_an_older_page_below_the_floor_is_empty(
        self, state: Any, floored_slot: Any
    ) -> None:
        body = await _detail(state, "?limit=3&before=4")

        assert body["messages"] == []
        assert body["has_more"] is False


async def _resume(state: Any) -> dict[str, Any]:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(f"/api/chat/slots/cron-{JOB_ID}/resume", json={"key": KEY})
        assert resp.status == 200
        return await resp.json()


class TestResumeStopsAtTheFloor:
    """Resuming the tab serves the page the tab's history read serves."""

    @pytest.mark.asyncio
    async def test_resuming_the_open_tab(self, state: Any, tmp_path: Any) -> None:
        _restored_floored_slot(state, tmp_path)

        body = await _resume(state)

        assert [m["content"] for m in body["messages"]] == ["m6", "m7", "m8", "m9"]
        assert body["has_more"] is False
        assert body["next_before"] == 6

    @pytest.mark.asyncio
    async def test_resuming_a_tab_a_fresh_reopen_emptied(self, state: Any, tmp_path: Any) -> None:
        _write_transcript(tmp_path, 6, closed=True, closed_id="c1", person_close_id="c1")
        await cron_inject.ensure_cron_slot(state, _job("fresh"))

        body = await _resume(state)

        assert body["messages"] == []
        assert body["has_more"] is False

    @pytest.mark.asyncio
    async def test_resuming_the_closed_tab(self, state: Any, tmp_path: Any) -> None:
        # The line a closed job tab leaves: linked to its job, closed, with a floor.
        _write_transcript(
            tmp_path,
            10,
            linked_session_key=KEY,
            closed=True,
            closed_id="c1",
            # Set, so the reopen's compare-and-clear never ties the file mtime (Windows tick).
            closed_at=1_700_000_000.0,
            **{DISPLAY_FLOOR_KEY: _ts(5)},
        )

        body = await _resume(state)

        assert body["history_key"] == KEY
        assert [m["content"] for m in body["messages"]] == ["m6", "m7", "m8", "m9"]
        assert body["has_more"] is False
        assert body["next_before"] == 6


class TestTheSetting:
    def test_only_resume_or_fresh_is_accepted(self) -> None:
        with pytest.raises(ValueError, match="on_tab_close"):
            build_job(name="j", message="m", every_secs=3600, on_tab_close="later")

    def test_fresh_round_trips_and_resume_is_not_written(self) -> None:
        fresh = _job_from_record(job_record(_job("fresh")))
        assert fresh.on_tab_close == "fresh"
        assert "on_tab_close" not in job_record(_job("resume"))
