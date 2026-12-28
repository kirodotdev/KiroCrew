"""The Automations view's read of every trigger store (``automations_inventory``).

Event-routing plan, Phase 1. The exit criteria are pinned here: the row count is
the sum of every store's rows (O2); the view answers when any store is missing or
unreadable; and reading changes no store's bytes or mtime and creates no file.
Stores are written through their product writers into a per-test data home.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from kiro_crew import automations_inventory as inv
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.cron import CronService
from kiro_crew.cron_service.model import USAGE_LIMIT_HELD_KIND
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
)
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.webhooks import WebhookTokenStore

_SOURCES = [
    "cron",
    "autonudge",
    "heartbeat",
    "webhook_source",
    "register_hook",
    "resource_subscription",
]


@pytest.fixture
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, dict[str, str]]:
    """A data home and workspace holding one or more rows in every store."""
    monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    home, workspace = tmp_path / "home", tmp_path / "workspace"
    home.mkdir()
    workspace.mkdir()
    secret = github_classic(seed=7)
    crons = CronService(base_dir=home)
    daily = crons.add_job(
        name="daily report", message=f"use {secret}", cron_expr="0 9 * * *", timezone="UTC"
    )
    reminder = crons.add_job(
        name="stand up", message="m", every_secs=3600, notify_only=True, created_by="app:demo"
    )
    checkin = crons.add_job(name="Daily Goal Reminder", message="m", cron_expr="0 9 * * *")
    paused = crons.add_job(name="paused", message="m", every_secs=600, enabled=False)
    (cron_path,) = list(home.rglob("crons.json"))
    doc = json.loads(cron_path.read_text(encoding="utf-8"))
    for job in doc["jobs"]:
        if job["id"] == checkin.id:
            job["managed_by"] = "goal-daily:scout"
    cron_path.write_text(json.dumps(doc), encoding="utf-8")

    async def _loops() -> str:
        svc = AutoNudgeService(base_dir=home)
        await svc.start()
        try:
            loop = await svc.add(slot_key="chat-1-1", message=f"go {secret}", idle_secs=600)
        finally:
            await svc.shutdown()
        return loop.id

    import asyncio

    loop_id = asyncio.run(_loops())
    (workspace / "HEARTBEAT.md").write_text(
        "# Heartbeat Tasks\n\n- check the build\n- report <!-- deliver:dashboard -->\n",
        encoding="utf-8",
    )
    WebhookTokenStore(home).create("ci runner", require_signature=True)
    (home / "hooks.json").write_text(
        json.dumps(
            {
                "review:pr-1": {
                    "session_key": "hook:review:pr-1",
                    "context_summary": f"waiting with {secret}",
                    "registered_at": time.time(),
                },
                "hooks": [{"name": "a script hook, not a webhook context"}],
            }
        ),
        encoding="utf-8",
    )
    ResourceSubscriptionStore(home / "mcp-resource-subscriptions" / "subscriptions.json").put(
        HolderRecord(
            session_key="dashboard:chat-2",
            channel_id="c1",
            server="docs",
            register={},
            initialize={},
            uris=["file:///a.md", "file:///b.md"],
        )
    )
    ids = {
        "daily": daily.id,
        "reminder": reminder.id,
        "checkin": checkin.id,
        "paused": paused.id,
        "loop": loop_id,
        "secret": secret,
    }
    return home, workspace, ids


def _by_source(payload: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in payload["rows"]:
        out.setdefault(row["source"], []).append(row)
    return out


def test_every_store_is_listed_and_the_total_is_their_sum(stores) -> None:
    home, workspace, ids = stores
    payload = inv.collect(home, workspace)
    assert [s["source"] for s in payload["stores"]] == _SOURCES
    assert all(s["state"] == "ok" for s in payload["stores"]), payload["stores"]
    counts = {s["source"]: s["rows"] for s in payload["stores"]}
    assert counts == {
        "cron": 4,
        "autonudge": 1,
        "heartbeat": 2,
        "webhook_source": 1,
        "register_hook": 1,
        "resource_subscription": 2,
    }
    assert payload["total"] == len(payload["rows"]) == sum(counts.values())


def test_each_row_says_what_it_is_and_where_it_is_controlled(stores) -> None:
    home, workspace, ids = stores
    rows = _by_source(inv.collect(home, workspace, bot_names={"scout": "Scout Bot"}))
    crons = {r["id"]: r for r in rows["cron"]}
    assert crons[ids["daily"]]["kind"] == "agent"
    assert crons[ids["daily"]]["next_fire"] is not None
    assert crons[ids["reminder"]]["kind"] == "reminder"
    assert crons[ids["reminder"]]["owner"] == "app:demo"
    assert crons[ids["checkin"]]["owner"] == "check-in (daily)"
    # A check-in wakes its Bot's own thread, not the job's cron session.
    assert (crons[ids["checkin"]]["kind"], crons[ids["checkin"]]["target"]) == (
        "check-in",
        "Bot Scout Bot",
    )
    assert crons[ids["paused"]]["state"] == "paused"
    assert crons[ids["paused"]]["next_fire"] is None
    # A check-in is managed (the Schedule page does not list it) and opens its Bot.
    assert crons[ids["checkin"]]["managed"] is True
    # The Members page selects by roster name, not the slug the check-in stores.
    assert crons[ids["checkin"]]["open"] == "/members?member=Scout%20Bot"
    assert all(r["open"] == f"/schedule?job={i}" for i, r in crons.items() if i != ids["checkin"])
    assert not any(r["managed"] for i, r in crons.items() if i != ids["checkin"])
    assert all(r["managed"] for r in rows["heartbeat"])
    (loop,) = rows["autonudge"]
    assert (loop["id"], loop["kind"], loop["state"]) == (ids["loop"], "loop", "on")
    assert loop["open"] == "/chat?slot=chat-1-1"
    assert loop["next_fire"] is not None
    assert [r["name"] for r in rows["heartbeat"]] == ["check the build", "report"]
    assert all(r["open"] is None for r in rows["heartbeat"])
    assert rows["webhook_source"][0]["open"] == "/webhooks"
    assert rows["register_hook"][0]["target"] == "hook:review:pr-1"
    # Registering a callback is not running it.
    assert rows["register_hook"][0]["last_fire"] is None
    assert [r["name"] for r in rows["resource_subscription"]] == ["file:///a.md", "file:///b.md"]
    # The chat page's sid is the bare slot key, not the stored `dashboard:` key.
    assert rows["resource_subscription"][0]["open"] == "/chat?sid=chat-2"


def test_a_heartbeat_file_saved_with_a_bom_lists_the_tasks_it_runs(tmp_path) -> None:
    from kiro_crew import heartbeat

    home, workspace = tmp_path / "home", tmp_path / "ws"
    workspace.mkdir(parents=True)
    path = workspace / "HEARTBEAT.md"
    path.write_bytes(b"\xef\xbb\xbf# Tasks\n\n- foo\n- bar\n")
    names = [r["name"] for r in inv.collect(home, workspace)["rows"]]
    runs = [task for task, _ in heartbeat._extract_tasks(heartbeat._read_heartbeat_file(path))]
    assert names == runs == ["foo", "bar"]


def test_a_loop_bound_to_a_messaging_session_has_no_chat_link(stores) -> None:
    home, workspace, ids = stores
    nudge = home / "autonudge.json"
    doc = json.loads(nudge.read_text(encoding="utf-8"))
    doc["loops"][0]["slot_key"] = "slack:1700000000.000100"
    nudge.write_text(json.dumps(doc), encoding="utf-8")
    (loop,) = _by_source(inv.collect(home, workspace))["autonudge"]
    assert loop["open"] is None


def test_with_the_cron_scheduler_stopped_no_job_shows_a_next_run(stores) -> None:
    home, workspace, _ = stores
    crons = _by_source(inv.collect(home, workspace, cron_running=False))["cron"]
    assert {r["state"] for r in crons} == {"not running (The cron scheduler is not running)"}
    assert all(r["next_fire"] is None for r in crons)


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"session_key": "discord:bot:direct:42"},
        {"target_session_key": "chat-9"},
        {"target_session_key": "chat-9", "hide_in_chat": True},
        {"channel": "C1", "thread_ts": "1.2"},
        {"channel_type": "telegram", "target_id": "99"},
        {"crew_api_conversation": "conv-1"},
    ],
)
@pytest.mark.parametrize("notify_only", [False, True])
def test_a_schedule_shows_no_target(tmp_path, fields, notify_only) -> None:
    home = tmp_path / "home"
    home.mkdir()
    CronService(base_dir=home).add_job(
        name="j", message="m", every_secs=60, notify_only=notify_only
    )
    (cron_path,) = list(home.rglob("crons.json"))
    doc = json.loads(cron_path.read_text(encoding="utf-8"))
    doc["jobs"][0].update(fields)
    cron_path.write_text(json.dumps(doc), encoding="utf-8")
    (row,) = inv.collect(home, tmp_path / "ws")["rows"]
    # Delivery is decided at fire time from several fields; the tab does not
    # re-derive it, and the Open link shows the job itself.
    assert row["target"] == ""
    assert row["open"] == f"/schedule?job={row['id']}"


@pytest.mark.parametrize(
    "hold", [{"approval_stalled": True}, {"waiting_on_person": True}, {"active": False}]
)
def test_a_held_or_stopped_loop_shows_no_next_fire(stores, hold) -> None:
    home, workspace, _ = stores
    nudge = home / "autonudge.json"
    doc = json.loads(nudge.read_text(encoding="utf-8"))
    doc["loops"][0].update(hold)
    nudge.write_text(json.dumps(doc), encoding="utf-8")
    (loop,) = _by_source(inv.collect(home, workspace))["autonudge"]
    # The stored deadline stays, but no turn starts at it.
    assert loop["state"] != "on" and loop["next_fire"] is None


def test_a_check_in_whose_bot_is_gone_has_no_open_link(stores) -> None:
    home, workspace, ids = stores
    crons = {r["id"]: r for r in _by_source(inv.collect(home, workspace))["cron"]}
    assert crons[ids["checkin"]]["open"] is None


def test_a_non_finite_timestamp_is_dropped_and_the_response_stays_json(stores) -> None:
    home, workspace, _ = stores
    nudge = home / "autonudge.json"
    doc = json.loads(nudge.read_text(encoding="utf-8"))
    doc["loops"][0]["last_fire_ts"] = 1e999
    nudge.write_text(json.dumps(doc), encoding="utf-8")
    payload = inv.collect(home, workspace)
    (loop,) = _by_source(payload)["autonudge"]
    assert loop["last_fire"] is None
    json.dumps(payload, allow_nan=False)


def test_a_bom_marked_token_store_is_read_as_intake_reads_it(stores) -> None:
    home, workspace, _ = stores
    path = inv.store_paths(home, workspace)["webhook_source"]
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    payload = inv.collect(home, workspace)
    (store,) = [s for s in payload["stores"] if s["source"] == "webhook_source"]
    assert (store["state"], store["rows"]) == ("ok", 1)


def test_a_token_row_without_a_hash_makes_the_store_unreadable(stores) -> None:
    home, workspace, _ = stores
    path = inv.store_paths(home, workspace)["webhook_source"]
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["tokens"][0].pop("token_hash")
    path.write_text(json.dumps(doc), encoding="utf-8")
    payload = inv.collect(home, workspace, legacy_webhook_token=True)
    (store,) = [s for s in payload["stores"] if s["source"] == "webhook_source"]
    # Intake refuses this store (503), so nothing reads as on, the legacy row included.
    assert (store["state"], store["rows"]) == ("unreadable", 0)


def test_the_stale_wake_job_has_no_open_link(tmp_path) -> None:
    from kiro_crew.dashboard.stale_wake import MANAGED_KEY

    home = tmp_path / "home"
    home.mkdir()
    job = CronService(base_dir=home).add_job(name="stale wake", message="m", every_secs=1800)
    (cron_path,) = list(home.rglob("crons.json"))
    doc = json.loads(cron_path.read_text(encoding="utf-8"))
    doc["jobs"][0]["managed_by"] = MANAGED_KEY
    cron_path.write_text(json.dumps(doc), encoding="utf-8")
    (row,) = inv.collect(home, tmp_path / "ws")["rows"]
    # Only `kirocrew cron pause` controls it, so no page is offered.
    assert (row["id"], row["managed"], row["open"]) == (job.id, True, None)


def test_a_paused_subscription_uri_is_listed_with_its_reason(tmp_path) -> None:
    home = tmp_path / "home"
    ResourceSubscriptionStore(home / "mcp-resource-subscriptions" / "subscriptions.json").put(
        HolderRecord(
            session_key="dashboard:chat-2",
            channel_id="c1",
            server="docs",
            register={},
            initialize={},
            uris=["file:///a.md"],
            paused_uris={"file:///b.md": "server refused"},
        )
    )
    payload = inv.collect(home, tmp_path / "ws")
    states = {r["name"]: r["state"] for r in payload["rows"]}
    assert states == {"file:///a.md": "on", "file:///b.md": "paused (server refused)"}
    assert payload["total"] == 2


def _holder(session_key: str, uris: list[str]) -> HolderRecord:
    return HolderRecord(
        session_key=session_key,
        channel_id="c1",
        server="docs",
        register={},
        initialize={},
        uris=uris,
    )


def test_the_same_uri_in_two_chats_is_two_rows_with_distinct_ids(tmp_path) -> None:
    home = tmp_path / "home"
    store = ResourceSubscriptionStore(home / "mcp-resource-subscriptions" / "subscriptions.json")
    store.put(_holder("dashboard:chat-1", ["file:///a.md"]))
    store.put(_holder("slack:C1:123", ["file:///a.md"]))
    rows = inv.collect(home, tmp_path / "ws")["rows"]
    assert len(rows) == 2 and len({r["id"] for r in rows}) == 2
    # Only a dashboard chat has a chat page to open.
    assert sorted(str(r["open"]) for r in rows) == ["/chat?sid=chat-1", "None"]


def test_a_service_that_is_not_running_lists_its_saved_rows_as_not_running(stores) -> None:
    home, workspace, _ = stores
    payload = inv.collect(home, workspace, autonudge_running=False, subscriptions_running=False)
    rows = _by_source(payload)
    (loop,) = rows["autonudge"]
    assert (loop["state"], loop["next_fire"]) == ("not running (AutoNudge is not running)", None)
    assert {r["state"] for r in rows["resource_subscription"]} == {
        "not running (Resource subscriptions is not running)"
    }
    # Still counted: the rows are saved, and the count is of saved rows.
    assert payload["total"] == sum(s["rows"] for s in payload["stores"])


def test_a_subscription_past_its_daily_wake_limit_reads_paused(tmp_path, monkeypatch) -> None:
    from kiro_crew.dashboard import resource_wakes
    from kiro_crew.dashboard.resource_wakes import WAKES_PER_DAY
    from kiro_crew.mcp_gateway.resource_subscription_store import SubscriptionMeta

    # One fixed UTC day for the record and the read, so midnight cannot fall between them.
    monkeypatch.setattr(resource_wakes, "utc_day", lambda: "2026-01-02")
    home = tmp_path / "home"
    record = _holder("dashboard:chat-1", ["file:///a.md"])
    record.subscriptions["file:///a.md"] = SubscriptionMeta(
        id="sub-1", instruction="i", wakes=WAKES_PER_DAY, wake_day="2026-01-02"
    )
    ResourceSubscriptionStore(home / "mcp-resource-subscriptions" / "subscriptions.json").put(
        record
    )
    (row,) = inv.collect(home, tmp_path / "ws", subscriptions_wakes_per_day=WAKES_PER_DAY)["rows"]
    assert row["id"] == "sub-1"
    assert row["state"].startswith("paused (") and "daily limit" in row["state"]
    (unlimited,) = inv.collect(home, tmp_path / "ws", subscriptions_wakes_per_day=0)["rows"]
    assert unlimited["state"] == "on", "a 0 limit never reads as a limit pause"


def test_a_subscription_the_service_keeps_unstarted_reads_paused(tmp_path) -> None:
    home = tmp_path / "home"
    ResourceSubscriptionStore(home / "mcp-resource-subscriptions" / "subscriptions.json").put(
        _holder("dashboard:chat-1", ["file:///a.md"])
    )
    why = "no MCP server is routed through the gateway now"
    dormant = {("dashboard:chat-1", "docs"): why}
    (row,) = inv.collect(home, tmp_path / "ws", subscriptions_dormant=dormant)["rows"]
    assert row["state"] == f"paused ({why})"
    (plain,) = inv.collect(home, tmp_path / "ws")["rows"]
    assert plain["state"] == "on"


def test_an_unreadable_token_store_lists_no_legacy_source(tmp_path) -> None:
    home = tmp_path / "home"
    path = inv.store_paths(home, tmp_path / "ws")["webhook_source"]
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    payload = inv.collect(home, tmp_path / "ws", legacy_webhook_token=True)
    (store,) = [s for s in payload["stores"] if s["source"] == "webhook_source"]
    # Intake refuses every source while the store cannot be read, the legacy one too.
    assert (store["state"], store["rows"]) == ("unreadable", 0)
    assert payload["total"] == 0


def test_the_config_webhook_token_is_a_source_with_or_without_a_store(tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    no_store = inv.collect(home, tmp_path / "ws", legacy_webhook_token=True)
    (row,) = no_store["rows"]
    assert (row["source"], row["id"], row["state"]) == ("webhook_source", "legacy", "on")
    assert no_store["total"] == 1
    store = WebhookTokenStore(home)
    store.create("ci runner", require_signature=True)
    store.set_switch(False)
    with_store = inv.collect(home, tmp_path / "ws", legacy_webhook_token=True)
    assert [(r["id"], r["state"]) for r in with_store["rows"]][0] == ("legacy", "off")
    assert {r["state"] for r in with_store["rows"]} == {"off"}
    assert with_store["total"] == 2


def test_a_webhook_source_claims_no_last_run_from_its_auth_stamp(stores) -> None:
    home, workspace, _ = stores
    store = WebhookTokenStore(home)
    (entry,) = store.list_entries()
    store.stamp_used(entry["id"], when=time.time())
    (row,) = _by_source(inv.collect(home, workspace))["webhook_source"]
    # last_used_at is authentication, not a run that started work.
    assert row["last_fire"] is None


def test_a_policy_refused_webhook_source_reads_as_off(stores, monkeypatch) -> None:
    import kiro_crew.webhook_sources as sources

    home, workspace, _ = stores
    monkeypatch.setattr(sources, "source_refusal", lambda source: "denied by policy")
    (row,) = _by_source(inv.collect(home, workspace))["webhook_source"]
    assert row["state"] == "off (denied by policy)"


def test_an_unreadable_webhook_policy_is_named_not_read_as_on(stores, monkeypatch) -> None:
    import kiro_crew.webhook_sources as sources

    def boom(source: str) -> str:
        raise RuntimeError("no platform")

    home, workspace, _ = stores
    monkeypatch.setattr(sources, "source_refusal", boom)
    (row,) = _by_source(inv.collect(home, workspace))["webhook_source"]
    assert row["state"] == "off (policy unreadable)"


def test_no_instruction_or_summary_text_and_no_credential_leaves(stores) -> None:
    home, workspace, ids = stores
    text = json.dumps(inv.collect(home, workspace))
    assert ids["secret"] not in text
    assert "use " not in text and "waiting with" not in text


def test_a_credential_in_a_name_is_redacted(tmp_path) -> None:
    secret = github_classic(seed=11)
    CronService(base_dir=tmp_path).add_job(name=f"deploy {secret}", message="m", every_secs=600)
    payload = inv.collect(tmp_path, tmp_path / "ws")
    (row,) = payload["rows"]
    assert secret not in row["name"]


def _snapshot(*roots: Path) -> dict[str, tuple[int, int, bytes]]:
    out = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                st = path.stat()
                out[str(path)] = (st.st_mtime_ns, st.st_size, path.read_bytes())
    return out


def test_reading_changes_no_store_and_creates_no_file(stores) -> None:
    home, workspace, _ids = stores
    before = _snapshot(home, workspace)
    for _ in range(3):
        inv.collect(home, workspace)
    assert _snapshot(home, workspace) == before


@pytest.mark.parametrize("source", _SOURCES)
def test_a_missing_store_is_listed_missing_and_the_rest_still_answer(stores, source) -> None:
    home, workspace, _ids = stores
    path = inv.store_paths(home, workspace)[source]
    path.unlink()
    payload = inv.collect(home, workspace)
    states = {s["source"]: (s["state"], s["rows"]) for s in payload["stores"]}
    assert states[source] == ("missing", 0)
    assert all(st == "ok" for name, (st, _n) in states.items() if name != source)
    assert payload["total"] == sum(n for _st, n in states.values()) > 0


@pytest.mark.parametrize("damage", ["garbage", "directory"])
@pytest.mark.parametrize("source", _SOURCES)
def test_an_unreadable_store_is_listed_unreadable_and_the_rest_still_answer(
    stores, source, damage
) -> None:
    home, workspace, _ids = stores
    path = inv.store_paths(home, workspace)[source]
    path.unlink()
    if damage == "garbage":
        path.write_bytes(b"\xff\xfe not a store [")
    else:
        path.mkdir()
    payload = inv.collect(home, workspace)
    report = next(s for s in payload["stores"] if s["source"] == source)
    assert report["state"] == "unreadable", report
    assert report["rows"] == 0 and report["error"]
    others = [s for s in payload["stores"] if s["source"] != source]
    assert all(s["state"] == "ok" for s in others)
    assert payload["total"] == sum(s["rows"] for s in payload["stores"])


def test_an_empty_home_lists_every_store_missing(tmp_path) -> None:
    payload = inv.collect(tmp_path / "home", tmp_path / "ws")
    assert [(s["source"], s["state"], s["rows"]) for s in payload["stores"]] == [
        (source, "missing", 0) for source in _SOURCES
    ]
    assert payload["rows"] == [] and payload["total"] == 0
    assert not (tmp_path / "home").exists()


@pytest.mark.parametrize(
    ("row", "kind"),
    [
        ({"default_patrol": True}, "patrol"),
        ({"monitor": {"kind": "work-ledger"}}, "patrol"),
        ({"monitor": {"kind": "github_pull_request"}}, "monitor (github_pull_request)"),
        ({}, "loop"),
    ],
)
def test_a_loop_row_names_its_kind(row, kind) -> None:
    assert inv._loop_kind(row) == kind


@pytest.mark.parametrize(
    ("row", "state"),
    [
        ({"active": True}, "on"),
        ({"active": False, "stopped_reason": "cap_reached"}, "stopped (cap_reached)"),
        ({"active": True, "approval_stalled": True}, "held (approval)"),
        ({"active": True, "waiting_on_person": True}, "held (waiting on a person)"),
    ],
)
def test_a_loop_row_names_its_state(row, state) -> None:
    assert inv._loop_state(row) == state


def test_paths_follow_the_stores_own_locations(tmp_path) -> None:
    paths = inv.store_paths(tmp_path, tmp_path / "ws")
    assert paths["cron"] == tmp_path / "cron-store" / "crons.json"
    assert paths["autonudge"] == tmp_path / "autonudge.json"
    assert paths["heartbeat"] == tmp_path / "ws" / "HEARTBEAT.md"
    assert paths["register_hook"] == tmp_path / "hooks.json"
    assert os.fspath(paths["webhook_source"]).startswith(os.fspath(tmp_path))


def test_a_cron_location_that_cannot_be_resolved_fails_only_the_cron_store(
    stores, monkeypatch
) -> None:
    from kiro_crew.cron_service import store_location

    home, workspace, _ = stores

    def _denied(_store_dir):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(store_location, "store_path", _denied)
    payload = inv.collect(home, workspace)
    states = {s["source"]: s["state"] for s in payload["stores"]}
    assert states.pop("cron") == inv.STORE_UNREADABLE
    assert set(states.values()) == {"ok"}
    assert payload["total"] == sum(s["rows"] for s in payload["stores"]) > 0


def test_a_saved_loop_the_service_did_not_load_reads_not_running(stores) -> None:
    home, workspace, ids = stores
    (loop,) = _by_source(inv.collect(home, workspace, autonudge_loaded={}))["autonudge"]
    assert (loop["state"], loop["next_fire"]) == (inv._NOT_LOADED, None)


def test_a_loaded_loop_takes_its_state_and_deadline_from_the_service(stores) -> None:
    home, workspace, ids = stores
    live = {
        "active": True,
        "stopped_reason": "",
        "approval_stalled": False,
        "waiting_on_person": False,
        "next_due_ts": 1_900_000_000.0,
        "last_fire_ts": 1_800_000_000.0,
    }
    loaded = {ids["loop"]: live}
    (loop,) = _by_source(inv.collect(home, workspace, autonudge_loaded=loaded))["autonudge"]
    assert (loop["state"], loop["next_fire"], loop["last_fire"]) == (
        "on",
        1_900_000_000.0,
        1_800_000_000.0,
    )
    live["approval_stalled"] = True
    (loop,) = _by_source(inv.collect(home, workspace, autonudge_loaded=loaded))["autonudge"]
    assert loop["state"] == "held (approval)" and loop["next_fire"] is None


def test_heartbeat_tasks_read_not_running_until_the_service_starts(stores) -> None:
    home, workspace, _ = stores
    rows = _by_source(inv.collect(home, workspace, heartbeat_running=False))["heartbeat"]
    assert {r["state"] for r in rows} == {"not running (The heartbeat is not running)"}


def test_a_heartbeat_task_keeps_its_id_when_a_task_above_it_is_removed() -> None:
    both = inv._heartbeat_rows(b"- check the build\n- report <!-- deliver:dashboard -->\n")
    left = inv._heartbeat_rows(b"- report <!-- deliver:dashboard -->\n")
    assert left[0].id == both[1].id != both[0].id
    # Two identical tasks are still two rows with distinct ids.
    twins = inv._heartbeat_rows(b"- report\n- report\n")
    assert len({r.id for r in twins}) == 2


def test_a_stopped_loop_reason_is_redacted_in_its_state(stores) -> None:
    home, workspace, ids = stores
    secret = ids["secret"]
    live = {"active": False, "stopped_reason": f"maintenance with {secret}"}
    loaded = {ids["loop"]: live}
    (loop,) = _by_source(inv.collect(home, workspace, autonudge_loaded=loaded))["autonudge"]
    assert loop["state"].startswith("stopped (") and secret not in loop["state"]


def test_callback_ids_that_display_alike_stay_distinct_rows(tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    long_a, long_b = "x" * 200 + "a", "x" * 200 + "b"
    entry = {"session_key": "hook:s", "context_summary": "c", "registered_at": time.time()}
    (home / "hooks.json").write_text(
        json.dumps({long_a: entry, long_b: entry, "a  b": entry, "a b": entry, "short": entry}),
        encoding="utf-8",
    )
    rows = _by_source(inv.collect(home, tmp_path / "ws"))["register_hook"]
    assert len(rows) == len({r["id"] for r in rows}) == 5
    # A plain stored id is kept as stored.
    assert "short" in {r["id"] for r in rows}


def test_an_open_link_built_from_a_credential_is_dropped(stores) -> None:
    home, workspace, ids = stores
    secret = ids["secret"]
    nudge = home / "autonudge.json"
    doc = json.loads(nudge.read_text(encoding="utf-8"))
    doc["loops"][0]["slot_key"] = f"chat-{secret}"
    nudge.write_text(json.dumps(doc), encoding="utf-8")
    payload = inv.collect(home, workspace)
    (loop,) = _by_source(payload)["autonudge"]
    assert loop["open"] is None
    assert secret not in json.dumps(payload)
    # A plain identifier keeps its link.
    assert all(r["open"] for r in _by_source(payload)["cron"] if r["id"] != ids["checkin"])


@pytest.mark.parametrize(
    "fields, owner",
    [
        ({"session_key": "slack:C1:123"}, "slack:C1:123"),
        ({"session_key": "slack:C1:123", "member_id": "other-bot"}, "slack:C1:123"),
        ({"owner_member_id": "scout", "session_key": "slack:C1:123"}, "scout"),
        ({"created_by": "app:demo", "session_key": "s"}, "app:demo"),
        ({"member_id": "other-bot"}, "user"),
    ],
)
def test_a_job_s_owner_is_who_made_it_never_who_runs_it(tmp_path, fields, owner) -> None:
    home = tmp_path / "home"
    CronService(base_dir=home).add_job(name="j", message="m", every_secs=600)
    (cron_path,) = list(home.rglob("crons.json"))
    doc = json.loads(cron_path.read_text(encoding="utf-8"))
    doc["jobs"][0].update(fields)
    cron_path.write_text(json.dumps(doc), encoding="utf-8")
    (row,) = inv.collect(home, tmp_path / "ws")["rows"]
    assert row["owner"] == owner


def test_a_refused_lookup_names_what_it_could_not_reach(stores, monkeypatch) -> None:
    from kiro_crew.cron_service import store_location

    home, workspace, _ = stores

    def _denied(store_dir):
        raise PermissionError(13, "Permission denied", str(store_dir / "cron"))

    monkeypatch.setattr(store_location, "store_path", _denied)
    (cron,) = [s for s in inv.collect(home, workspace)["stores"] if s["source"] == "cron"]
    assert cron["state"] == inv.STORE_UNREADABLE and cron["access_denied"] is True
    assert cron["path"].endswith("cron")


def test_display_text_and_links_use_the_platform_s_credential_policy(stores, monkeypatch) -> None:
    # A companion policy can mask a value the built-in redactor does not know.
    home, workspace, _ = stores
    monkeypatch.setattr(
        "kiro_crew.platform.redact_via_context", lambda text: text.replace("chat-1-1", "[MASKED]")
    )
    payload = inv.collect(home, workspace)
    (loop,) = _by_source(payload)["autonudge"]
    assert "chat-1-1" not in json.dumps(payload)
    assert loop["open"] is None


@pytest.mark.xfail(strict=True, reason="deferred to #57060: callbacks do not name their Bot yet")
def test_a_webhook_callback_shows_the_bot_that_registered_it(tmp_path) -> None:
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    home = tmp_path / "home"
    home.mkdir()
    execution = ExecutionContext(
        member_id="scout",
        store=MemoryStoreRef(store_id="s1", member_id="scout"),
        selection_kind="member",
        template_id="kirocrew",
    )
    entry = {
        "session_key": "hook:s",
        "context_summary": "c",
        "registered_at": time.time(),
        "execution_context": execution.to_record(),
    }
    (home / "hooks.json").write_text(json.dumps({"review:pr-1": entry}), encoding="utf-8")
    (row,) = inv.collect(home, tmp_path / "ws")["rows"]
    assert row["owner"] == "scout"


def test_every_outgoing_row_field_is_redacted_whatever_its_builder_did() -> None:
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic(seed=11)
    row = inv.AutomationRow(
        source="autonudge",
        id=f"id-{secret}",
        kind=f"monitor ({secret})",
        name=secret,
        owner=secret,
        target=secret,
        next_fire=None,
        last_fire=None,
        state=f"stopped ({secret})",
        open=f"/chat?slot={secret}",
    )
    out = inv._egress_row(row)
    assert secret not in json.dumps(out)
    assert out["open"] is None


def test_a_saved_monitor_kind_is_redacted(stores) -> None:
    home, workspace, ids = stores
    secret = ids["secret"]
    nudge = home / "autonudge.json"
    doc = json.loads(nudge.read_text(encoding="utf-8"))
    doc["loops"][0]["monitor"] = {"kind": f"poll {secret}", "target": "t"}
    nudge.write_text(json.dumps(doc), encoding="utf-8")
    payload = inv.collect(home, workspace, autonudge_loaded={})
    assert secret not in json.dumps(payload)


@pytest.mark.parametrize(
    "fields, state",
    [
        # A one-shot its own failed run disabled: failing, as `cron list` says.
        (
            {"enabled": False, "user_paused": True, "last_status": "error", "last_run_ts": 1.0},
            "failing (last run failed)",
        ),
        # The person paused it: a pause hides the failure, as `health` does.
        (
            {
                "enabled": False,
                "user_paused": True,
                "user_pause_requested": True,
                "last_status": "error",
                "last_run_ts": 1.0,
            },
            "paused",
        ),
    ],
)
def test_a_failed_one_shot_reads_failing_and_a_user_pause_reads_paused(
    tmp_path, fields, state
) -> None:
    home = tmp_path / "home"
    CronService(base_dir=home).add_job(name="once", message="m", at_ts=time.time() + 3600)
    (cron_path,) = list(home.rglob("crons.json"))
    doc = json.loads(cron_path.read_text(encoding="utf-8"))
    doc["jobs"][0].update(fields)
    cron_path.write_text(json.dumps(doc), encoding="utf-8")
    (row,) = inv.collect(home, tmp_path / "ws")["rows"]
    assert row["state"] == state


@pytest.mark.parametrize(
    "fields, state",
    [
        # A run held for its usage limit is stored as an error, but it is a wait.
        (
            {"last_status": "error", "last_error_kind": USAGE_LIMIT_HELD_KIND},
            "held (usage limit)",
        ),
        ({"last_status": "error"}, "on, last error"),
        ({"auto_paused": True, "enabled": False}, "auto-paused"),
        # The person paused a job that had auto-paused: their pause is what shows.
        (
            {
                "auto_paused": True,
                "enabled": False,
                "user_paused": True,
                "user_pause_requested": True,
            },
            "paused",
        ),
    ],
)
def test_a_recurring_job_state_follows_its_health_and_usage_limit_hold(
    tmp_path, fields, state
) -> None:
    home = tmp_path / "home"
    CronService(base_dir=home).add_job(name="every", message="m", every_secs=600)
    (cron_path,) = list(home.rglob("crons.json"))
    doc = json.loads(cron_path.read_text(encoding="utf-8"))
    doc["jobs"][0].update(fields)
    cron_path.write_text(json.dumps(doc), encoding="utf-8")
    (row,) = inv.collect(home, tmp_path / "ws")["rows"]
    assert row["state"] == state
