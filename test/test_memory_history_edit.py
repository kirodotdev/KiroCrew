"""Owner document saves preserve V2 bytes and retained daily history."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from datetime import datetime as real_datetime
from datetime import timedelta
from unittest.mock import Mock

import pytest
from member_memory_helpers import document_store
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from redaction_structured_cases import github_classic

from kiro_crew import memory as memory_store_module
from kiro_crew import vector_memory
from kiro_crew.dashboard.handlers import memory
from kiro_crew.hooks import FileTooLargeError
from kiro_crew.memory import MemoryStore
from kiro_crew.testing.clock import ManualClock

env = _member_env
pytestmark = pytest.mark.xdist_group("member_memory_api")

# A GitHub token with a valid checksum: the redactor hides it, while an AWS key
# ID stays visible as an identifier.
_HIDDEN = github_classic(seed=171)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_today", [False, True])
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
async def test_private_history_read_edit_save_keeps_prior_days_once(
    env, monkeypatch, has_today, line_ending
):
    # One frozen instant for both clocks the read, save and aggregate paths read, so
    # every visit addresses the day seeded below even when the run crosses midnight.
    clock = ManualClock()
    clock.install(monkeypatch, vector_memory, time=False, datetime=True)
    clock.install(monkeypatch, memory_store_module, time=False, datetime=True)
    day = clock.now().astimezone().date()
    store = await document_store(env, "member-alice")
    tier = env.tiers["member-alice"]
    today = day.isoformat()
    yesterday = (day - timedelta(days=1)).isoformat()
    older_bytes = b"# Prior day\nRetained yesterday sentinel.\n"

    def seed_day(day, content):
        with tier.db:
            tier._write_history(day, content)

    await asyncio.to_thread(seed_day, yesterday, older_bytes.decode("utf-8"))
    original = line_ending.join(
        ["# 1999-01-01", "An owner heading is ordinary content.", "Today sentinel.", ""]
    )
    if has_today:
        await asyncio.to_thread(seed_day, today, original)
    expected = original if has_today else ""

    for visit in range(2):
        response = await memory.api_memory_history(
            request(env, query={"store": "member-alice"}, owner=True, session="dashboard:ui")
        )
        assert response.status == 200
        body = json.loads(response.text)
        assert body == {"content": expected, "content_redacted": False}
        submitted = body["content"]
        if visit == 0:
            submitted += f"Owner daily edit sentinel.{line_ending}"
        expected = submitted
        saved = await memory.api_memory_history(
            request(
                env,
                body={"content": submitted},
                query={"store": "member-alice"},
                owner=True,
                session="dashboard:ui",
            ).clone(method="PUT")
        )
        assert saved.status == 200
        entries = {
            row["date"]: row["content"]
            for row in await asyncio.to_thread(tier.read_history_entries)
        }
        assert entries[today].encode("utf-8") == expected.encode("utf-8")
        assert entries[yesterday].encode("utf-8") == older_bytes
        assert not store._history_dir.exists()
        aggregate = await asyncio.to_thread(store.read_recent_history)
        assert aggregate.count("Retained yesterday sentinel.") == 1
        assert aggregate.count("Owner daily edit sentinel.") == 1
        if has_today:
            assert aggregate.count("Today sentinel.") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("document", ["preferences", "projects"])
@pytest.mark.parametrize("line_ending", ["\n", "\r\n"], ids=["lf", "crlf"])
async def test_private_profile_unchanged_save_preserves_line_endings(env, document, line_ending):
    # Keep the API's owner, store and config validation real; this fixture has
    # no prompt builder, so capture only its final essential-context boundary.
    essentials = Mock()
    env.state.context_builder._build_v2_essentials = essentials
    store = await document_store(env, "member-alice")
    target = getattr(store, f"_{document}_file")
    other_document = "projects" if document == "preferences" else "preferences"
    other_target = getattr(store, f"_{other_document}_file")
    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    other_bytes = b"Owner's other manual document.\r\n"
    await asyncio.to_thread(other_target.write_bytes, other_bytes)
    heading = "# Active Projects" if document == "projects" else "# User Preferences"
    # Projects already normalize the final newline. Keep that contract while
    # proving the interior LF/CRLF bytes survive an unchanged owner save.
    original = line_ending.join([heading, "Owner profile sentinel.", "Second line."]) + "\n"
    await asyncio.to_thread(target.write_bytes, original.encode("utf-8"))
    handler = getattr(memory, f"api_memory_{document}")

    for _ in range(2):
        response = await handler(
            request(env, query={"store": "member-alice"}, owner=True, session="dashboard:ui")
        )
        assert response.status == 200
        body = json.loads(response.text)
        assert body == {"content": original, "content_redacted": False}
        saved = await handler(
            request(
                env,
                body={"content": body["content"]},
                query={"store": "member-alice"},
                owner=True,
                session="dashboard:ui",
            ).clone(method="PUT")
        )
        assert saved.status == 200
        assert essentials.call_args.args[0] == "member-alice"
        assert essentials.call_args.kwargs["member"] == "alice"
        assert essentials.call_args.kwargs["profile_overrides"] == {f"{document}.md": original}
        assert await asyncio.to_thread(target.read_bytes) == original.encode("utf-8")
        assert await asyncio.to_thread(other_target.read_bytes) == other_bytes


@pytest.mark.asyncio
async def test_global_history_keeps_its_existing_aggregate_edit_contract(env, monkeypatch):
    store = await document_store(env, "")
    today = store._today_history_file()
    monkeypatch.setattr(store, "_today_history_file", lambda: today)
    yesterday = today.with_name(f"{date.fromisoformat(today.stem) - timedelta(days=1)}.md")
    await asyncio.to_thread(yesterday.write_text, "Prior V1 day", encoding="utf-8")
    await asyncio.to_thread(today.write_text, "Current V1 day", encoding="utf-8")
    aggregate = await asyncio.to_thread(store.read_recent_history)

    response = await memory.api_memory_history(request(env, owner=True, session="dashboard:ui"))

    assert response.status == 200
    assert json.loads(response.text) == {"content": aggregate, "content_redacted": False}
    assert "Prior V1 day" in aggregate and "Current V1 day" in aggregate
    replacement = "Owner V1 replacement\n"
    saved = await memory.api_memory_history(
        request(env, body={"content": replacement}, owner=True, session="dashboard:ui").clone(
            method="PUT"
        )
    )
    assert saved.status == 200
    assert await asyncio.to_thread(today.read_text, encoding="utf-8") == replacement
    assert await asyncio.to_thread(today.read_bytes) == replacement.replace(
        "\n", os.linesep
    ).encode("utf-8")
    assert await asyncio.to_thread(yesterday.read_text, encoding="utf-8") == "Prior V1 day"


@pytest.mark.asyncio
@pytest.mark.parametrize("has_today", [True, False])
async def test_global_history_edit_writes_only_todays_part(env, monkeypatch, has_today):
    """An edit that keeps the earlier days as shown saves today's part, not all of it."""
    store = await document_store(env, "")
    today = store._today_history_file()
    monkeypatch.setattr(store, "_today_history_file", lambda: today)
    yesterday = today.with_name(f"{date.fromisoformat(today.stem) - timedelta(days=1)}.md")
    await asyncio.to_thread(yesterday.write_text, "Prior V1 day", encoding="utf-8")
    if has_today:
        await asyncio.to_thread(today.write_text, "Current V1 day", encoding="utf-8")
    expected_today = "Current V1 day\n" if has_today else ""

    for visit in range(2):
        response = await memory.api_memory_history(request(env, owner=True, session="dashboard:ui"))
        shown = json.loads(response.text)["content"]
        assert shown.count("Prior V1 day") == 1
        edit = f"Owner V1 edit {visit}"
        if expected_today:
            submitted = shown.replace("Current V1 day", f"Current V1 day\n{edit}", 1)
            expected_today = expected_today.rstrip("\n") + f"\n{edit}\n"
            if visit:
                submitted = shown.replace("Owner V1 edit 0", f"Owner V1 edit 0\n{edit}", 1)
        else:
            submitted = f"{edit}\n\n{shown}"
            expected_today = f"{edit}\n"
        saved = await memory.api_memory_history(
            request(env, body={"content": submitted}, owner=True, session="dashboard:ui").clone(
                method="PUT"
            )
        )
        assert saved.status == 200
        assert await asyncio.to_thread(today.read_text, encoding="utf-8") == expected_today
        assert await asyncio.to_thread(yesterday.read_text, encoding="utf-8") == "Prior V1 day"
        aggregate = await asyncio.to_thread(store.read_recent_history)
        assert aggregate.count("Prior V1 day") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["append", "hidden_content"])
async def test_private_history_rechecks_exact_target_before_replacement(env, monkeypatch, change):
    # One frozen instant for both clocks the save path reads, so the day written
    # below is the day the store replaces, whatever the host zone or hour.
    clock = ManualClock()
    clock.install(monkeypatch, vector_memory, time=False, datetime=True)
    clock.install(monkeypatch, memory_store_module, time=False, datetime=True)
    today = clock.now().astimezone().date().isoformat()
    store = await document_store(env, "member-alice")
    await asyncio.to_thread(store.append_history, "Clean initial entry")
    tier = env.tiers["member-alice"]
    original_write = store.write_today_history
    winner = b""

    def change_before_lock(content, **kwargs):
        nonlocal winner
        if change == "append":
            store.append_history("Concurrent consolidation sentinel")
        else:
            with tier.db:
                tier._write_history(today, f"Preserve {_HIDDEN} exactly")
        winner = tier.read_editable_history().encode("utf-8")
        return original_write(content, **kwargs)

    monkeypatch.setattr(store, "write_today_history", change_before_lock)
    response = await memory.api_memory_history(
        request(
            env,
            body={"content": "Must not overwrite the winner"},
            query={"store": "member-alice"},
            owner=True,
            session="dashboard:ui",
        ).clone(method="PUT")
    )

    assert response.status == 409
    expected_code = "memory_document_changed" if change == "append" else "memory_document_redacted"
    assert json.loads(response.text)["code"] == expected_code
    sentinel = (
        b"Concurrent consolidation sentinel" if change == "append" else _HIDDEN.encode("utf-8")
    )
    assert sentinel in winner
    assert (await asyncio.to_thread(tier.read_editable_history)).encode("utf-8") == winner
    assert not store._history_dir.exists()
    assert _HIDDEN not in response.text


@pytest.mark.asyncio
async def test_private_history_rejects_oversized_replacement_before_commit(env):
    store = await document_store(env, "member-alice")
    await asyncio.to_thread(store.append_history, "Keep this history")
    tier = env.tiers["member-alice"]
    baseline = await asyncio.to_thread(tier.read_editable_history)
    oversized = "x" * (MemoryStore._HISTORY_SNAPSHOT_MAX_BYTES + 1)

    with pytest.raises(FileTooLargeError):
        await asyncio.to_thread(
            tier.replace_today_history,
            oversized,
            expected_baseline=baseline,
            validate_current=lambda _current: None,
        )

    assert await asyncio.to_thread(tier.read_editable_history) == baseline


@pytest.mark.asyncio
async def test_private_history_replacement_keeps_one_day_across_midnight(env, monkeypatch):
    await document_store(env, "member-alice")
    tier = env.tiers["member-alice"]
    # Any day: every clock read below goes through the stand-in, whatever the host
    # zone or hour.
    day = date(2026, 6, 15)
    next_day = day + timedelta(days=1)
    day_name = day.isoformat()
    with tier.db:
        tier._write_history(day_name, "before midnight")

    class CrossingDateTime:
        calls = 0

        @classmethod
        def now(cls, tz=None):
            cls.calls += 1
            selected = day if cls.calls == 1 else next_day
            # Noon in the zone asked for, as the real clock answers. Noon UTC is the
            # next local day from twelve hours east of Greenwich on.
            return real_datetime(selected.year, selected.month, selected.day, 12, tzinfo=tz)

    monkeypatch.setattr(vector_memory, "datetime", CrossingDateTime)
    baseline = await asyncio.to_thread(tier.read_editable_history)
    assert baseline == "before midnight"
    # The replacement's first read is on the day; midnight passes before its next.
    CrossingDateTime.calls = 0
    assert await asyncio.to_thread(
        tier.replace_today_history,
        "after midnight",
        expected_baseline=baseline,
        validate_current=lambda _current: None,
    )

    assert tier._read_editable_history_for_day(day_name) == "after midnight"
    assert tier._read_editable_history_for_day(next_day.isoformat()) == ""
