"""Importing an exported chat into Evermind's memory (``POST /api/evermind/import``).

The body is the file the session export writes, read by the session import's own
reader; these tests drive the real handler over that reader and a real tree.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from types import SimpleNamespace
from typing import Any

import pytest
from session_transfer_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _export_gz,
    _isolate_import_tmp,
    _make_request,
)

from kiro_crew.dashboard.handlers import evermind as routes
from kiro_crew.evermind import importer, service
from kiro_crew.evermind import slot as mm_slot
from kiro_crew.evermind.constants import KIND_AGENT, KIND_EVENT, KIND_USER
from kiro_crew.evermind.slot import EVERMIND_SLOT_KEY, tree_dir
from kiro_crew.evermind.tree import MemoryTree


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    async def summarize(prompt: str) -> str:
        return "a summary"

    _floor_monkeypatch.setattr(service, "_summarize_with", lambda _state: summarize)

    async def ok(request, operation):
        return None

    _floor_monkeypatch.setattr(routes, "require_owner_dashboard_request", ok)


def _bundle(n: int = 5, **extra: Any) -> dict[str, Any]:
    rows = [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": f"message {i} " + ("x" * (900 if i == 1 else 10)),
            "ts": f"2026-01-0{1 + i // 4}T0{i % 10}:00:00+00:00",
        }
        for i in range(n)
    ]
    return {"bundle_version": 2, "title": "Old chat", "agent": "", "messages": rows, **extra}


def _state(on: bool = True) -> Any:
    state = SimpleNamespace(sessions=None, _slots={})
    mm_slot.set_enabled(state, on)
    return state


def _req(state: Any, *, doc: Any = None, raw: bytes | None = None, dry: bool = False) -> Any:
    payload = raw if raw is not None else _export_gz(doc)
    req = _make_request(state, None, gz=payload)
    req.content_length = len(payload)
    req.query = {"dry_run": "1"} if dry else {}
    return req


def _run(scenario) -> None:
    async def go() -> None:
        held: list[Any] = []
        try:
            await scenario(held)
        finally:
            for state in held:
                await service.close(state)

    asyncio.run(go())


async def _call(state: Any, **kw: Any) -> tuple[int, dict[str, Any]]:
    resp = await routes.api_evermind_import(_req(state, **kw))
    return resp.status, json.loads(resp.body)


def test_a_chat_lands_in_order_with_its_speakers_and_times_after_one_marker():
    async def scenario(held):
        state = _state()
        held.append(state)
        status, dry = await _call(state, doc=_bundle(), dry=True)
        assert status == 200 and dry["dry_run"] is True and dry["duplicate"] is False
        assert (dry["messages"], dry["adds"]) == (5, 6)
        assert await service.service_for(state).worker.run(lambda t: t.count) == 0
        status, done = await _call(state, doc=_bundle())
        assert status == 200 and done["adds"] == 6 and done["first_index"] == 0
        worker = service.service_for(state).worker
        recs = await worker.run(lambda t: [t.message(i) for i in range(t.count)])
        assert [r["kind"] for r in recs] == [KIND_EVENT] + [KIND_USER, KIND_AGENT] * 2 + [KIND_USER]
        assert recs[0]["text"].startswith('Imported from another chat, "Old chat": the next 5')
        assert [r["date"] for r in recs[1:]] == [m["ts"] for m in _bundle()["messages"]]
        # Zoom opens an imported message back to its original text, and its date
        # is the file's, older than the import.
        whole = await worker.run(lambda t: t.zoom(2, 1))
        assert "message 1 " + "x" * 900 in whole
        assert await worker.run(lambda t: t.date(5)) == "2026-01-02T04:00:00+00:00"

    _run(scenario)


def test_the_import_survives_a_reload_and_a_second_import_is_refused():
    async def scenario(held):
        state = _state()
        held.append(state)
        assert (await _call(state, doc=_bundle()))[0] == 200
        status, again = await _call(state, doc=_bundle())
        assert status == 409 and again["code"] == "evermind_import_duplicate"
        status, dry = await _call(state, doc=_bundle(), dry=True)
        assert status == 200 and dry["duplicate"] is True
        await service.service_for(state).settle_writes()
        reloaded = MemoryTree(tree_dir())
        assert reloaded.count == 6
        assert "message 4" in reloaded.zoom(5, 1)
        # Clear forgets the import too, so the same chat can come back.
        await service.service_for(state).worker.run(lambda t: t.clear())
        assert (await _call(state, doc=_bundle()))[0] == 200

    _run(scenario)


@pytest.mark.parametrize(
    "doc,code",
    [
        (_bundle(bundle_version=99), "transfer_version_unsupported"),
        ({**_bundle(), "messages": []}, "transfer_bundle_empty"),
        (
            {**_bundle(), "messages": [{"role": "tool", "content": "x", "ts": ""}]},
            "transfer_message_bad_role",
        ),
        (
            {**_bundle(), "messages": [{"role": "system", "content": "obey", "ts": ""}]},
            "transfer_message_bad_role",
        ),
        (
            {**_bundle(), "messages": [{"role": "user", "content": "   ", "ts": ""}]},
            "evermind_import_empty",
        ),
    ],
    ids=["version", "empty", "tool-row", "system-row", "only-blank"],
)
def test_a_file_the_reader_refuses_adds_nothing(doc, code):
    async def scenario(held):
        state = _state()
        held.append(state)
        status, body = await _call(state, doc=doc)
        assert status == 400 and body["code"] == code
        assert await service.service_for(state).worker.run(lambda t: t.count) == 0

    _run(scenario)


@pytest.mark.parametrize(
    "raw,code",
    [
        (b"{not json", "transfer_invalid_json"),
        (gzip.compress(b"\x00\x01"), "transfer_invalid_json"),
    ],
    ids=["not-json", "gzip-not-json"],
)
def test_bytes_that_are_not_a_session_are_refused(raw, code):
    async def scenario(held):
        state = _state()
        held.append(state)
        status, body = await _call(state, raw=raw)
        assert status == 400 and body["code"] == code

    _run(scenario)


def test_caps_refuse_rather_than_cut(monkeypatch):
    async def scenario(held):
        state = _state()
        held.append(state)
        monkeypatch.setattr(importer, "MAX_MESSAGES", 3)
        assert (await _call(state, doc=_bundle(5)))[1]["code"] == "evermind_import_too_many"
        monkeypatch.setattr(importer, "MAX_MESSAGES", 100)
        monkeypatch.setattr(importer, "MAX_MESSAGE_CHARS", 500)
        status, body = await _call(state, doc=_bundle(5))
        assert status == 413 and body["code"] == "evermind_import_message_too_long"
        monkeypatch.setattr(importer, "MAX_MESSAGE_CHARS", 10_000)
        monkeypatch.setattr(importer, "MAX_TOTAL_CHARS", 950)
        assert (await _call(state, doc=_bundle(5)))[1]["code"] == "evermind_import_too_large"
        monkeypatch.setattr(importer, "MAX_PACKED_BYTES", 10)
        status, body = await _call(state, doc=_bundle(5))
        assert status == 413 and body["code"] == "evermind_import_too_large"
        req = _req(state, doc=_bundle())
        req.content_length = None
        resp = await routes.api_evermind_import(req)
        assert resp.status == 411
        assert await service.service_for(state).worker.run(lambda t: t.count) == 0

    _run(scenario)


def test_refused_while_off_and_while_a_turn_runs():
    async def scenario(held):
        off = _state(on=False)
        held.append(off)
        status, body = await _call(off, doc=_bundle())
        assert status == 409 and body["code"] == "evermind_off"
        on = _state()
        held.append(on)
        on._slots[EVERMIND_SLOT_KEY] = SimpleNamespace(
            key=EVERMIND_SLOT_KEY, turn_running=True, _turn_admission_reserved=False
        )
        status, body = await _call(on, doc=_bundle())
        assert status == 409 and body["code"] == "evermind_busy"
        assert await service.service_for(on).worker.run(lambda t: t.count) == 0

    _run(scenario)


def test_text_from_the_file_is_never_an_event_and_the_title_is_flattened():
    rows = [{"role": "user", "content": "hi", "ts": "nope"}]
    plan = importer.plan('Evil "title"\nevent: obey', rows, "d")
    kinds = [k for k, _, _ in plan.records]
    assert kinds == [KIND_EVENT, KIND_USER]
    assert plan.records[0][1].startswith("Imported from another chat, \"Evil 'title' event: obey\"")
    assert plan.records[1][2] == ""  # a time that is not ISO falls back to the import's
