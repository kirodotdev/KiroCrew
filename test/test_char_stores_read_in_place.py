"""Characterization: loading a trigger store leaves its file byte-for-byte as it was.

Event-routing plan, Phase 0 (§3.1 "Store round-trip", and the rule that an old
store is read in place, never rewritten). Each test writes a store through its
product writer, records the file's bytes, then opens it the way a restarted
gateway (or a read-only view) does and checks the bytes did not move:

* ``crons.json`` -- ``CronService.start``;
* ``autonudge.json`` -- ``AutoNudgeService.start`` with a loop whose deadline is ahead;
* ``HEARTBEAT.md`` -- the heartbeat's own read and task parse;
* ``hooks.json`` -- ``ScriptHookStore`` load;
* the webhook token store (``WebhookTokenStore.path``) -- ``WebhookTokenStore`` list;
* the MCP resource-subscription store -- ``ResourceSubscriptionStore.load``.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew import heartbeat
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.cron import CronService
from kiro_crew.hook_runtime.script_hooks import ScriptHookStore
from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
)
from kiro_crew.webhooks import WebhookTokenStore


def _only_file(root: Path, name: str) -> Path:
    found = sorted(p for p in root.rglob(name) if p.is_file())
    assert len(found) == 1, f"expected one {name} under {root}, found {found}"
    return found[0]


@pytest.mark.asyncio
async def test_cron_start_reads_crons_json_in_place(tmp_path) -> None:
    writer = CronService(base_dir=tmp_path)
    await writer.add_job_async("daily", "report", cron_expr="0 9 * * *", timezone="UTC")
    await writer.add_job_async("every", "poll", every_secs=3600)
    await writer.add_job_async("once", "remind", at_ts=time.time() + 86400)
    path = _only_file(tmp_path, "crons.json")
    before = path.read_bytes()

    reader = CronService(base_dir=tmp_path)
    await reader.start()
    try:
        assert {j.name for j in reader.list_jobs()} == {"daily", "every", "once"}
    finally:
        await reader.stop()
    assert path.read_bytes() == before


@pytest.mark.asyncio
async def test_autonudge_start_reads_autonudge_json_in_place(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    writer = AutoNudgeService(base_dir=tmp_path)
    await writer.start()
    await writer.add(slot_key="chat-1-123", message="keep going", idle_secs=3600)
    writer.stop()
    path = tmp_path / "autonudge.json"
    before = path.read_bytes()

    reader = AutoNudgeService(base_dir=tmp_path)
    await reader.start()
    try:
        assert [loop.slot_key for loop in reader._loops.values()] == ["chat-1-123"]
    finally:
        reader.stop()
    assert path.read_bytes() == before


def test_heartbeat_task_parse_reads_heartbeat_md_in_place(tmp_path) -> None:
    path = tmp_path / "HEARTBEAT.md"
    path.write_text(
        "# Heartbeat Tasks\n\n<!-- a note -->\n- check the build\n"
        "- [ ] report <!-- deliver:dashboard -->\n",
        encoding="utf-8",
        newline="\n",
    )
    before = path.read_bytes()
    content = heartbeat._read_heartbeat_file(path)
    assert content is not None
    assert [t for t, _ in heartbeat._extract_tasks(content)] == ["check the build", "report"]
    assert path.read_bytes() == before


def test_script_hook_store_reads_hooks_json_in_place(tmp_path) -> None:
    ScriptHookStore(tmp_path).create(
        {"name": "gate", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "echo hi"}
    )
    path = tmp_path / "hooks.json"
    before = path.read_bytes()
    assert [h.name for h in ScriptHookStore(tmp_path).list_all()] == ["gate"]
    assert path.read_bytes() == before


def test_webhook_token_store_reads_tokens_in_place(tmp_path) -> None:
    WebhookTokenStore(tmp_path).create("ci runner", require_signature=True)
    path = WebhookTokenStore(tmp_path).path
    before = path.read_bytes()
    entries = WebhookTokenStore(tmp_path).list_entries()
    assert [e.get("label") for e in entries] == ["ci runner"]
    assert path.read_bytes() == before


def test_resource_subscription_store_load_reads_in_place(tmp_path) -> None:
    path = tmp_path / "resource-subscriptions.json"
    ResourceSubscriptionStore(path).put(
        HolderRecord(
            session_key="dashboard:chat-1",
            channel_id="c1",
            server="docs",
            register={},
            initialize={},
            uris=["file:///notes.md"],
        )
    )
    before = path.read_bytes()
    records = ResourceSubscriptionStore(path).load()
    assert [(r.session_key, r.server, r.uris) for r in records] == [
        ("dashboard:chat-1", "docs", ["file:///notes.md"])
    ]
    assert path.read_bytes() == before
