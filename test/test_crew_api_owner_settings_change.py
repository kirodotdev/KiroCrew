"""The change of the gateway-wide settings: ``PATCH /v1/crew/owner/settings``.

One or more settings are saved in one write, or none. These tests serve the routes the
gateway registers over a real ``config.json``: each setting in each state of the two files,
every refusal and that it wrote nothing, that a harness change moves no approval, sandbox
or deny rule, the audit row of each outcome, and what a cancelled request or a killed
process leaves. Who may call is in ``test_crew_api_owner_settings.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import FakeState, _fake_auth
from test_crew_api_owner_settings import _POLICIES, PATH, _routes, _store, started_under

from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    apply_selectable_denials,
    registered_backends,
)
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.config.loader import (
    SUBAGENT_AUTO_MAX_CEILING,
    KiroCrewConfig,
    PendingEditBlocksSave,
    _invalidate_config_cache,
    config_path,
)
from kiro_crew.config.loader_locations import config_local_path
from kiro_crew.dashboard import crew_api_owner_settings as settings_api
from kiro_crew.dashboard import handlers
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until, default_timeout, until_parked

#: Refused as a display name on Kiro Agent, a model Claude Code takes.
CLAUDE_ONLY_MODEL = "opus-4.8-1m"

SEED: dict[str, Any] = {
    "agent": {
        "acp_backend": "kas",
        "approval_mode": "interactive",
        "sandbox": "auto",
        "log_level": "INFO",
    },
    "dashboard": {"port": 5476},
}


class _Log:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kw: Any) -> None:
        self.rows.append(kw)

    def ours(self) -> list[tuple[str, dict[str, Any], str]]:
        return [
            (r["outcome"], json.loads(r["resources"]), r.get("error", ""))
            for r in self.rows
            if r.get("operation") == settings_api.UPDATE_OPERATION
        ]


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch) -> _Log:
    import kiro_crew.sel as sel_mod

    log = _Log()
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: log)
    _floor_monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)
    return log


@pytest.fixture(autouse=True)
def config() -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(SEED), encoding="utf-8")
    _invalidate_config_cache()
    KiroCrewConfig.load()  # the first load adds the default Bot, a write of its own
    return path


@pytest.fixture
def run_logger_at() -> Iterator[Callable[[str], None]]:
    """Set the level the gateway's logger runs at; put back afterwards."""
    logger = logging.getLogger("kiro_crew")
    before = logger.level
    yield logger.setLevel
    logger.setLevel(before)


def _running_level() -> str:
    return logging.getLevelName(logging.getLogger("kiro_crew").level)


def _serve(go, prepare=None) -> Any:
    """Run *go* against the two routes and the dashboard's config PATCH."""

    async def main() -> Any:
        app = web.Application(middlewares=[_fake_auth])
        app["state"] = FakeState()
        for method, handler in _routes().items():
            app.router.add_route(method, PATH, handler)
        app.router.add_patch("/api/config/kirocrew", handlers.api_kirocrew_config_patch)
        if prepare is not None:
            prepare(app)
        async with TestClient(TestServer(app)) as client:
            return await go(client)

    return asyncio.run(main())


async def _call(client, method: str, body: Any = None, who: str = "owner") -> tuple[int, Any]:
    r = await client.request(method, PATH, json=body, headers={"X-Test-Auth": who})
    return r.status, await r.json()


async def _change(client, settings: dict[str, Any], version: str = "") -> tuple[int, Any]:
    if not version:
        version = (await _call(client, "GET"))[1]["version"]
    return await _call(client, "PATCH", {"version": version, "settings": settings})


def _patch(settings: dict[str, Any], prepare=None) -> tuple[int, Any]:
    return _serve(lambda client: _change(client, settings), prepare)


def _on_disk() -> dict[str, Any]:
    return json.loads(config_path().read_text(encoding="utf-8"))


def _seeded(doc: dict[str, Any]) -> dict[str, Any]:
    """The sections of *doc* the seed wrote: the loader adds its own ``meta``."""
    return {name: doc.get(name) for name in SEED}


def _refused(answer: tuple[int, Any], status: int, code: str, param: str | None) -> dict[str, Any]:
    """*answer* is that refusal in the contract's shape, and nothing was written."""
    got, body = answer
    error = body["error"]
    assert (got, error["code"], error["param"]) == (status, code, param), body
    assert _seeded(_on_disk()) == SEED
    return error


# ── a change that is made ────────────────────────────────────────────────────


def test_one_change_is_saved_and_answered_with_a_new_version(audit) -> None:
    async def go(client):
        before = (await _call(client, "GET"))[1]
        return before, await _change(client, {"timezone": "Europe/Paris"}, before["version"])

    before, (status, after) = _serve(go)
    assert status == 200, after
    assert after["version"] != before["version"]
    assert after["settings"]["timezone"]["value"] == "Europe/Paris"
    assert after["settings"]["timezone"]["source"] == "config"
    assert _on_disk()["timezone"] == "Europe/Paris"
    row = {
        "field": "timezone",
        "before": "null",
        "after": "Europe/Paris",
        "version": before["version"],
    }
    assert audit.ours() == [("requested", row, ""), ("ok", row, "")]
    assert [r["critical"] for r in audit.rows[-2:]] == [True, False]
    assert audit.rows[-1]["caller"] == "local-app"


def test_a_change_reaches_the_running_gateway_before_the_answer(monkeypatch) -> None:
    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers.updates_streams import apply_log_level_from_config

    logger = logging.getLogger("kiro_crew")
    monkeypatch.setattr(logger, "level", logging.INFO)

    async def go(client):
        await live.watch().start(initial=KiroCrewConfig.load())
        sub = live.subscribe("agent.log_level", callback=apply_log_level_from_config, name="t")
        try:
            answer = await _change(client, {"agent.log_level": "debug"})
            return answer, logger.level
        finally:
            sub.cancel()
            await live.watch().stop()

    try:
        (status, body), level = _serve(go)
    finally:
        logger.setLevel(logging.INFO)
    assert (status, level) == (200, logging.DEBUG), body
    assert _on_disk()["agent"]["log_level"] == "DEBUG"


@pytest.mark.parametrize("stored", [True, False])
def test_a_level_the_config_already_gives_still_reaches_a_logger_started_at_another(
    monkeypatch, stored
) -> None:
    # ``kirocrew -vv gateway`` runs at DEBUG whatever the config says.
    from kiro_crew.config import live
    from kiro_crew.dashboard.handlers.updates_streams import apply_log_level_from_config

    if not stored:
        agent = {k: v for k, v in SEED["agent"].items() if k != "log_level"}
        config_path().write_text(json.dumps({**SEED, "agent": agent}), encoding="utf-8")
        _invalidate_config_cache()
    level = KiroCrewConfig.load().agent.log_level
    logger = logging.getLogger("kiro_crew")
    monkeypatch.setattr(logger, "level", logging.DEBUG)

    async def go(client):
        await live.watch().start(initial=KiroCrewConfig.load())
        sub = live.subscribe("agent.log_level", callback=apply_log_level_from_config, name="t")
        try:
            other = await _change(client, {"agent.max_subagents": 4})
            untouched = logger.level
            return other, untouched, await _change(client, {"agent.log_level": level}), logger.level
        finally:
            sub.cancel()
            await live.watch().stop()

    (other, _), untouched, (status, body), after = _serve(go)
    assert (other, untouched) == (200, logging.DEBUG)
    assert (status, logging.getLevelName(after)) == (200, level), body


def _refuse_critical_rows(monkeypatch, audit) -> None:
    """The log started, and takes no critical row any more."""
    write = audit.log_api_access

    def refused(**kw: Any) -> None:
        if kw.get("critical"):
            raise OSError("read-only")
        write(**kw)

    monkeypatch.setattr(audit, "log_api_access", refused)


@pytest.mark.parametrize("writable", [True, False], ids=["audit-ok", "audit-down"])
@pytest.mark.parametrize("running", ["DEBUG", "same"], ids=["logger-differs", "logger-same"])
@pytest.mark.parametrize("sent", ["ERROR", "INFO"], ids=["disk-changes", "disk-same"])
def test_a_log_level_change_is_recorded_whatever_it_moves(
    monkeypatch, audit, run_logger_at, sent, running, writable
) -> None:
    running = sent if running == "same" else running
    run_logger_at(running)
    writes = _count_writes(monkeypatch)
    if not writable:
        _refuse_critical_rows(monkeypatch, audit)
    answer = _patch({"agent.log_level": sent})

    saves = sent != "INFO"
    if (saves or running != sent) and not writable:
        _refused(answer, 503, "audit_unavailable", None)
        assert (writes, _running_level()) == ([], running)
        assert [(o, e) for o, _r, e in audit.ours()] == [("error", "audit_unavailable")]
        return
    assert answer[0] == 200, answer
    assert (_on_disk()["agent"]["log_level"], _running_level()) == (sent, sent)
    assert len(writes) == saves
    # What is stored when the disk changes, else what the logger ran at.
    before = "INFO" if saves else running
    rows = [
        (outcome, r.get("field"), r.get("before"), r.get("after")) for outcome, r, _ in audit.ours()
    ]
    row = ("agent.log_level", before, sent)
    moved = saves or running != sent
    assert rows == ([("requested", *row), ("ok", *row)] if moved else [("ok", None, None, None)])


def test_a_level_only_the_logger_takes_is_recorded_around_the_move(
    monkeypatch, audit, run_logger_at
) -> None:
    from kiro_crew.dashboard.handlers import change_cards

    remembered: list[str] = []
    monkeypatch.setattr(
        change_cards, "_record_memory", lambda _r, _q, body, *_a: remembered.append(body["path"])
    )
    write = audit.log_api_access
    monkeypatch.setattr(
        audit, "log_api_access", lambda **kw: write(**kw, running_level=_running_level())
    )
    run_logger_at("DEBUG")
    status, body = _patch({"agent.log_level": "INFO", "timezone": "UTC"})
    assert status == 200, body
    rows = [r for r in audit.rows if r["operation"] == settings_api.UPDATE_OPERATION]
    levels = [
        (r["outcome"], r["critical"], r["running_level"])
        for r in rows
        if json.loads(r["resources"])["field"] == "agent.log_level"
    ]
    assert levels == [("requested", True, "DEBUG"), ("ok", False, "INFO")]
    assert [json.loads(r["resources"])["field"] for r in rows].count("timezone") == 2
    # Global memory keeps what was saved.
    assert remembered == ["timezone"]


def _count_writes(monkeypatch) -> list[Any]:
    from kiro_crew.config import loader

    writes: list[Any] = []
    real = loader.write_config_atomically

    def counted(path, data, **kw):
        writes.append(data)
        return real(path, data, **kw)

    monkeypatch.setattr(loader, "write_config_atomically", counted)
    return writes


def test_several_changes_are_one_write_and_two_rows_each(audit, monkeypatch) -> None:
    writes = _count_writes(monkeypatch)
    status, body = _patch({"agent.model": "auto", "cron.max_workers": 8, "agent.max_subagents": 0})
    assert status == 200, body
    assert len(writes) == 1
    disk = _on_disk()
    assert (disk["agent"]["model"], disk["agent"]["max_subagents"]) == ("auto", 0)
    assert disk["cron"]["max_workers"] == 8
    keys = ["agent.max_subagents", "agent.model", "cron.max_workers"]
    assert [(outcome, row["field"]) for outcome, row, _e in audit.ours()] == [
        *(("requested", key) for key in keys),
        *(("ok", key) for key in keys),
    ]


def test_the_same_value_is_answered_and_not_written_again(monkeypatch, run_logger_at) -> None:
    run_logger_at("INFO")
    writes = _count_writes(monkeypatch)
    status, body = _patch({"agent.log_level": "INFO"})
    assert status == 200, body
    assert writes == []


def test_each_change_leaves_the_memory_line_the_dashboards_save_leaves(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import change_cards

    lines: list[Any] = []
    monkeypatch.setattr(change_cards, "_record_memory", lambda *a: lines.append(a))
    assert _patch({"agent.log_level": "ERROR"})[0] == 200
    assert lines == [
        (
            ("PATCH", "/api/config/kirocrew"),
            {},
            {"path": "agent.log_level", "value": "ERROR"},
            "INFO",
            "via the Crew API",
        )
    ]


def test_a_cron_pool_size_is_saved_and_said_to_wait_for_the_pool(monkeypatch) -> None:
    from kiro_crew import executors

    monkeypatch.setattr(executors, "_MAX_CRON_WORKERS", 4)

    async def go(client):
        changed = await _change(client, {"cron.max_workers": 9})
        back = await _change(client, {"cron.max_workers": 4})
        return changed, back

    (status, changed), (back_status, back) = _serve(go)
    assert (status, back_status) == (200, 200), (changed, back)
    row = changed["settings"]["cron.max_workers"]
    assert (row["value"], row["takes_effect"], row["restart_pending"]) == (9, "now", True)
    # Set back to what the process started with: nothing waits any more.
    assert back["settings"]["cron.max_workers"]["restart_pending"] is False
    assert executors.cron_pool_size() == 4


def test_a_harness_change_moves_no_approval_sandbox_or_deny_rule() -> None:
    from kiro_crew.config.loader_locations import denied_commands_path

    rules = denied_commands_path()
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_text('{"user_added": []}', encoding="utf-8")
    before = KiroCrewConfig.load().agent
    status, body = _patch({"agent.acp_backend": "claude"})
    assert status == 200, body
    disk = _seeded(_on_disk())
    assert disk == {**SEED, "agent": {**SEED["agent"], "acp_backend": "claude"}}
    _invalidate_config_cache()
    after = KiroCrewConfig.load().agent
    assert after.acp_backend == "claude"
    moved = {
        name
        for name in vars(before)
        if not name.startswith("_") and getattr(before, name) != getattr(after, name)
    }
    # The Bots' default harness follows the gateway's while the owner has chosen none.
    assert moved == {"acp_backend", "member_acp_backend"}
    assert rules.read_text(encoding="utf-8") == '{"user_added": []}'


def test_a_model_sent_with_a_harness_is_judged_on_that_harness() -> None:
    alone = _patch({"agent.fallback_model": CLAUDE_ONLY_MODEL})
    _refused(alone, 400, "invalid_request", "agent.fallback_model")
    status, body = _patch(
        {"agent.fallback_model": CLAUDE_ONLY_MODEL, "agent.acp_backend": "claude"}
    )
    assert status == 200, body
    # And the other way: a model the present harness takes and the new one does not.
    config_path().write_text(
        json.dumps({**SEED, "agent": {**SEED["agent"], "acp_backend": "claude"}}), "utf-8"
    )
    _invalidate_config_cache()
    status, body = _patch({"agent.fallback_model": CLAUDE_ONLY_MODEL, "agent.acp_backend": "kas"})
    assert (status, body["error"]["param"]) == (400, "agent.fallback_model")
    assert _on_disk()["agent"]["acp_backend"] == "claude"


# ── each setting in each state of the two files ──────────────────────────────

#: A value of each setting that is not the one stored.
_NEW: dict[str, Any] = {
    "agent.model": "auto",
    "agent.fallback_model": "auto",
    "agent.acp_backend": "claude",
    "agent.max_subagents": 4,
    "cron.max_workers": 8,
    "agent.log_level": "ERROR",
    "timezone": "Europe/Paris",
}


def _nested(key: str, value: Any) -> dict[str, Any]:
    section, _, leaf = key.partition(".")
    return {section: {leaf: value}} if leaf else {section: value}


def _no_config(_key: str) -> None:
    config_path().unlink()


def _broken_config(_key: str) -> None:
    config_path().write_bytes(b'{"agent": ')


def _config_that_cannot_be_opened(_key: str) -> None:
    config_path().unlink()
    config_path().mkdir()


def _local_file_sets_it(key: str) -> None:
    config_local_path().write_text(json.dumps(_nested(key, _NEW[key])), encoding="utf-8")


def _local_file_replaces_its_section(key: str) -> None:
    # A setting with no section of its own is replaced alone.
    config_local_path().write_text(json.dumps({key.partition(".")[0]: None}), encoding="utf-8")


def _broken_local_file(_key: str) -> None:
    config_local_path().write_bytes(b"{")


#: How the files are left, the answer, and the outcomes of the rows.
_FILE_STATES: dict[str, tuple[Callable[[str], None] | None, int, str, list[str]]] = {
    "normal": (None, 200, "", ["requested", "ok"]),
    "missing": (_no_config, 200, "", ["requested", "ok"]),
    "broken": (_broken_config, 500, "config_unreadable", ["error"]),
    "cannot-open": (_config_that_cannot_be_opened, 500, "config_unreadable", ["error"]),
    "local-file": (_local_file_sets_it, 409, "config_overlay_owned", ["denied"]),
    "local-section": (_local_file_replaces_its_section, 409, "config_overlay_owned", ["denied"]),
    "local-broken": (_broken_local_file, 200, "", ["requested", "ok"]),
}


def _bytes() -> bytes | None:
    return config_path().read_bytes() if config_path().is_file() else None


@pytest.mark.parametrize("state", list(_FILE_STATES))
@pytest.mark.parametrize("key", list(settings_api.SETTINGS))
def test_each_setting_in_each_file_state(monkeypatch, audit, run_logger_at, key, state) -> None:
    arrange, want, code, outcomes = _FILE_STATES[state]
    run_logger_at("INFO")
    writes = _count_writes(monkeypatch)

    async def go(client):
        version = (await _call(client, "GET"))[1]["version"]
        if arrange is not None:
            arrange(key)
            _invalidate_config_cache()
            got = await _call(client, "GET")
            version = got[1].get("version", version)
        before = _bytes()
        writes.clear()
        return before, await _change(client, {key: _NEW[key]}, version)

    before, (status, body) = _serve(go)
    assert (status, body.get("error", {}).get("code", "")) == (want, code), body
    assert [outcome for outcome, _r, _e in audit.ours()] == outcomes
    if status != 200:
        assert (writes, _bytes()) == ([], before)
        return
    assert body["settings"][key]["saved"] == body["settings"][key]["value"] == _NEW[key]
    # That setting moved, and nothing else in the file did.
    doc = json.loads(before or b"{}")
    section, _, leaf = key.partition(".")
    want_doc = {
        **doc,
        section: {**doc.get(section, {}), leaf: _NEW[key]} if leaf else _NEW[key],
    }
    # The first write is the route's own. A load of a new file may add the default Bot in
    # a write after it.
    assert {k: v for k, v in writes[0].items() if k != "meta"} == {
        k: v for k, v in want_doc.items() if k != "meta"
    }
    if state != "missing":
        assert len(writes) == 1


#: Saves every setting at once in a process that dies around the rename of one file. The
#: gateway's own copy of ``config.json`` is replaced first, then the file.
_DIES_DURING_THE_SAVE = """
import json, os, sys
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
import kiro_crew.sel as sel
from kiro_crew.config import loosening_provenance as lp
from kiro_crew.dashboard import crew_api_owner_settings as api

when, target, values = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])

class Log:
    def log_api_access(self, **row):
        print(row["outcome"], flush=True)

log = Log()
sel.sel = lambda: log
lp.enforcement_active = lambda: True

def dying(real):
    def rename(src, dst, **kw):
        ours = os.fspath(dst) == target
        if ours and when == "before":
            os._exit(9)
        real(src, dst, **kw)
        if ours:
            os._exit(9)
    return rename

version = api._snapshot()["version"]
os.replace = dying(os.replace)
api._commit(make_mocked_request("PATCH", "/", app=web.Application()), {}, version, values)
"""


@pytest.mark.parametrize("cut", ["before-the-copy", "between-the-two", "after-the-file"])
def test_a_process_killed_during_a_save_leaves_all_or_nothing(monkeypatch, tmp_path, cut) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.record(lp.LEAF_CONFIG, config_path().read_bytes(), strict=True)
    before = _on_disk()
    when, target = {
        "before-the-copy": ("before", lp._endorsed_path(lp.LEAF_CONFIG)),
        "between-the-two": ("before", config_path()),
        "after-the-file": ("after", config_path()),
    }[cut]
    child = subprocess.run(
        [sys.executable, "-c", _DIES_DURING_THE_SAVE, when, str(target), json.dumps(_NEW)],
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        cwd=tmp_path,
    )
    assert child.returncode == 9, child.stderr
    # Its rows say what was asked for, and none says it was done.
    assert child.stdout.split() == ["requested"] * len(_NEW)

    lp.adopt_interrupted_save()  # The next start of the gateway does this.
    _invalidate_config_cache()
    status, body = _serve(lambda client: _call(client, "GET"))
    assert status == 200, body
    saved = {key: row["saved"] for key, row in body["settings"].items()}
    if cut == "after-the-file":
        assert saved == _NEW
    else:
        assert _on_disk() == before
        assert saved == {key: settings_api._entry(before, key)[1] for key in _NEW}
    # The lock died with the process, and nothing waits for a review.
    assert _patch({"timezone": "Asia/Tokyo"})[0] == 200


# ── a change that is refused, and writes nothing ─────────────────────────────


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("agent.model", "claude opus"),
        ("agent.model", 42),
        ("agent.fallback_model", None),
        ("agent.acp_backend", "no-such-harness"),
        ("agent.acp_backend", ["claude"]),
        ("agent.max_subagents", 100000),
        ("agent.max_subagents", True),
        ("cron.max_workers", 0),
        ("cron.max_workers", 33),
        ("cron.max_workers", "8"),
        ("agent.log_level", "LOUD"),
        ("agent.log_level", 10),
        ("timezone", "Mars/Olympus"),
        ("timezone", None),
    ],
)
def test_one_bad_value_refuses_the_whole_change(key, value) -> None:
    good = {"agent.model": "auto"} if key != "agent.model" else {"timezone": "UTC"}
    _refused(_patch({**good, key: value}), 400, "invalid_request", key)


@pytest.mark.parametrize(
    ("base", "overlay", "cap"),
    [
        (32, {"subagent_auto_max": 4}, 4),
        (4, {"subagent_auto_max": 10}, 10),
        (6, {}, 6),
        (6, {"sandbox": "auto"}, 6),
        (99, {}, SUBAGENT_AUTO_MAX_CEILING),
        # Not a cap the Sub-agents control stores: it falls back to the default.
        (6, {"subagent_auto_max": None}, 32),
        ("4", {}, 32),
    ],
)
def test_the_sub_agent_cap_is_the_one_both_files_set(base, overlay, cap) -> None:
    seed = {**SEED, "agent": {**SEED["agent"], "subagent_auto_max": base}}
    _store(seed)
    config_local_path().write_text(json.dumps({"agent": overlay}), encoding="utf-8")
    _invalidate_config_cache()
    status, body = _patch({"agent.max_subagents": cap + 1})
    assert (status, body.get("error", {}).get("param")) == (400, "agent.max_subagents"), body
    assert f"and {cap}" in body["error"]["message"]
    assert _seeded(_on_disk()) == seed
    status, body = _patch({"agent.max_subagents": cap})
    assert status == 200, body
    assert body["settings"]["agent.max_subagents"]["value"] == cap


@pytest.mark.parametrize(
    "key", ["agent.approval_mode", "dashboard.port", "agent", "auto_update", "no.such.key", ""]
)
def test_a_key_off_the_list_is_refused_the_same_whether_it_exists_or_not(key) -> None:
    error = _refused(
        _patch({"timezone": "UTC", key: "sent-value"}), 400, "setting_not_available", key
    )
    assert error["message"] == f"{key!r} is not a setting this API serves"


@pytest.mark.parametrize(
    ("body", "param"),
    [
        ([1], None),
        ({"settings": {"timezone": "UTC"}}, "version"),
        ({"version": 3, "settings": {"timezone": "UTC"}}, "version"),
        ({"version": "x"}, "settings"),
        ({"version": "x", "settings": {}}, "settings"),
        ({"version": "x", "settings": ["timezone"]}, "settings"),
        ({"version": "x", "settings": {"timezone": "UTC"}, "force": True}, "force"),
        ({"version": "x", "settings": {"timezone": "U" * 20000}}, None),
    ],
)
def test_a_body_of_another_shape_is_400(body, param) -> None:
    answer = _serve(lambda client: _call(client, "PATCH", body))
    _refused(answer, 400, "invalid_request", param)


@pytest.mark.parametrize("content_type", ["application/json", "application/json; charset=no-such"])
def test_a_body_that_is_not_json_is_400(content_type) -> None:
    async def go(client):
        headers = {"X-Test-Auth": "owner", "Content-Type": content_type}
        r = await client.patch(PATH, data=b'{"version": ', headers=headers)
        return r.status, await r.json()

    _refused(_serve(go), 400, "invalid_request", None)


async def _dashboard_save(client, path: str, value: Any) -> None:
    r = await client.patch(
        "/api/config/kirocrew",
        json={"path": path, "value": value},
        headers={"X-Test-Auth": "owner"},
    )
    assert r.status == 200, await r.text()


@pytest.mark.parametrize(
    ("path", "value", "status"),
    [("timezone", "Asia/Tokyo", 409), ("dashboard.user_role_other", "architect", 200)],
)
def test_only_a_save_of_a_listed_setting_makes_the_version_stale(path, value, status) -> None:
    async def go(client):
        version = (await _call(client, "GET"))[1]["version"]
        await _dashboard_save(client, path, value)
        return await _change(client, {"agent.log_level": "ERROR"}, version)

    got, body = _serve(go)
    assert got == status, body
    if status == 409:
        assert (body["error"]["code"], body["error"]["param"]) == ("settings_changed", "version")
    assert _on_disk()["agent"]["log_level"] == ("INFO" if status == 409 else "ERROR")


#: Another new value of each setting.
_OTHER: dict[str, Any] = {
    "agent.model": "another-model",
    "agent.fallback_model": "",
    "agent.acp_backend": "",
    "agent.max_subagents": 5,
    "cron.max_workers": 9,
    "agent.log_level": "WARNING",
    "timezone": "Asia/Tokyo",
}


@pytest.mark.parametrize("key", list(settings_api.SETTINGS))
def test_of_two_changes_with_one_version_one_is_saved(audit, run_logger_at, key) -> None:
    run_logger_at("INFO")

    async def go(client):
        version = (await _call(client, "GET"))[1]["version"]
        return await asyncio.gather(
            _change(client, {key: _NEW[key]}, version),
            _change(client, {key: _OTHER[key]}, version),
        )

    answers = _serve(go)
    assert sorted(status for status, _ in answers) == [200, 409], answers
    won = next(body for status, body in answers if status == 200)
    lost = next(body for status, body in answers if status == 409)
    assert lost["error"]["code"] == "settings_changed"
    assert settings_api._entry(_on_disk(), key)[1] == won["settings"][key]["saved"]
    assert [outcome for outcome, _r, _e in audit.ours()] == ["requested", "ok", "denied"]


# ── what this machine's policy and sandbox allow ─────────────────────────────


@pytest.fixture(params=list(_POLICIES))
def allowed(request, monkeypatch) -> Iterator[list[str]]:
    """The gateway started under each policy: the harnesses it may run."""
    with started_under(request.param, monkeypatch):
        yield settings_api._allowed_backends()


def _store_harness(name: str) -> dict[str, Any]:
    seed = {**SEED, "agent": {**SEED["agent"], "acp_backend": name}}
    config_path().write_text(json.dumps(seed), encoding="utf-8")
    _invalidate_config_cache()
    KiroCrewConfig.load()  # as in ``config``: the loader's own write comes first
    return seed


def _starts_unless(monkeypatch, cannot_start: set[str]) -> None:
    """Fix which harness the launch can start, whatever is installed on this machine."""
    from kiro_crew.agent_sdk import tool_gate

    def refusal(backend: str, _mode: str) -> str:
        return f"{backend} cannot start here" if backend in cannot_start else ""

    monkeypatch.setattr(tool_gate, "sandbox_floor_refusal", refusal)


def _falls_back_to(allowed: list[str]) -> str:
    """The harness "" runs: KAS where the policy allows it, else the first it allows."""
    return "kas" if "kas" in allowed else next(iter(allowed), "kas")


@pytest.mark.parametrize("sent", ["kas", "claude", ""])
@pytest.mark.parametrize("stored", ["kas", "claude"])
def test_a_harness_is_taken_exactly_when_the_policy_allows_it(
    allowed, stored, sent, audit, monkeypatch
) -> None:
    _starts_unless(monkeypatch, set())
    # The stored one can itself be denied: sending it again is refused too.
    seed = _store_harness(stored)
    writes = _count_writes(monkeypatch)
    status, body = _patch({"agent.acp_backend": sent, "timezone": "UTC"})
    runs = sent or _falls_back_to(allowed)
    if runs in allowed:
        assert status == 200, body
        assert _on_disk()["agent"]["acp_backend"] == sent
        assert body["settings"]["agent.acp_backend"]["value"] == runs
        return
    error = body["error"]
    assert (status, error["code"]) == (403, "locked_by_policy"), body
    assert error["param"] == "agent.acp_backend"
    assert error["message"] == (
        f"this machine's policy does not allow the harness {runs!r}"
        if allowed
        else "this machine's policy allows no harness"
    )
    assert (writes, _seeded(_on_disk())) == ([], seed)
    assert [(outcome, code) for outcome, _row, code in audit.ours()] == [
        ("denied", "locked_by_policy")
    ]


def test_no_choice_whose_fallback_cannot_start_is_refused_and_nothing_changes(
    audit, monkeypatch
) -> None:
    with started_under("kas-denied", monkeypatch):
        fallback = _falls_back_to(settings_api._allowed_backends())
        assert fallback != "kas"
        _starts_unless(monkeypatch, {fallback})
        seed = _store_harness("claude")
        writes = _count_writes(monkeypatch)
        status, body = _patch({"agent.acp_backend": "", "timezone": "UTC"})
    assert (status, body["error"]["code"]) == (409, "acp_backend_sandbox_refused"), body
    assert body["error"]["param"] == "agent.acp_backend"
    assert (writes, _seeded(_on_disk())) == ([], seed)
    assert [(outcome, code) for outcome, _row, code in audit.ours()] == [
        ("denied", "acp_backend_sandbox_refused")
    ]


@pytest.mark.parametrize("sent", ["kas", "", "kiro", "no-such-harness", 5, None])
def test_when_every_harness_is_denied_any_value_is_refused_the_same(monkeypatch, sent) -> None:
    with started_under("all-denied", monkeypatch):
        error = _refused(
            _patch({"agent.acp_backend": sent}), 403, "locked_by_policy", "agent.acp_backend"
        )
    assert error["message"] == "this machine's policy allows no harness"


def test_a_name_no_policy_rules_on_is_a_bad_value_and_offers_what_can_be_taken(
    allowed,
) -> None:
    for sent in ("kiro", "no-such-harness"):
        status, body = _patch({"agent.acp_backend": sent})
        if not allowed:
            assert (status, body["error"]["code"]) == (403, "locked_by_policy")
            continue
        assert (status, body["error"]["code"]) == (400, "invalid_request")
        for name in {"kas", "claude"} - set(allowed):
            assert name not in body["error"]["message"].replace(sent, "")


@pytest.mark.parametrize("sent", [ACP_BACKEND_CODEX, ""])
@pytest.mark.parametrize("route", ["owner", "dashboard"])
def test_no_choice_is_judged_by_the_sandbox_as_the_harness_it_runs(
    monkeypatch, route, sent
) -> None:
    from kiro_crew import sandbox
    from kiro_crew.agent_sdk.tool_gate import sandbox_floor_refusal

    async def save(client) -> tuple[int, str, str]:
        if route == "owner":
            status, body = await _change(client, {"agent.acp_backend": sent})
            error = body.get("error", {})
            return status, error.get("code", ""), error.get("message", "")
        r = await client.patch(
            "/api/config/kirocrew",
            json={"path": "agent.acp_backend", "value": sent},
            headers={"X-Test-Auth": "owner"},
        )
        body = await r.json()
        return r.status, body.get("code", ""), body.get("error", "")

    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _mode: False)
    apply_selectable_denials(set(registered_backends()) - {ACP_BACKEND_CODEX})
    before = _bytes()
    try:
        assert settings_api._snapshot()["settings"]["agent.acp_backend"]["writable"] is False
        answer = _serve(save)
    finally:
        apply_selectable_denials(set())
    launch = sandbox_floor_refusal(ACP_BACKEND_CODEX, "auto")
    assert answer == (409, "acp_backend_sandbox_refused", launch)
    assert _bytes() == before
    if not sent:
        # Where no choice runs KAS, it is taken.
        assert _serve(save)[0] == 200


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("agent.model", "auto"),
        ("agent.fallback_model", "auto"),
        ("agent.max_subagents", 4),
        ("cron.max_workers", 8),
        ("agent.log_level", "ERROR"),
        ("timezone", "Europe/Paris"),
    ],
)
def test_the_policy_on_harnesses_rules_on_no_other_setting(
    allowed, key, value, run_logger_at
) -> None:
    run_logger_at("INFO")
    status, body = _patch({key: value})
    assert status == 200, body
    assert body["settings"][key]["saved"] == value
    assert _on_disk()["agent"]["acp_backend"] == "kas"


def test_a_setting_this_build_fixes_is_refused(monkeypatch) -> None:
    # No listed setting is one an LTS build fixes today, so the lock is a stand-in.
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "config_path_locked", lambda path: path == "timezone")
    _refused(_patch({"timezone": "UTC"}), 403, "locked_by_policy", "timezone")


def test_a_save_over_an_outside_edit_the_owner_has_not_seen_is_refused(monkeypatch) -> None:
    from kiro_crew.config import loosening_provenance

    def pending(_leaf):
        raise PendingEditBlocksSave("config.json")

    monkeypatch.setattr(loosening_provenance, "refuse_save_if_pending", pending)
    _refused(_patch({"timezone": "UTC"}), 409, "file_pending_review", None)


def test_an_edit_that_waits_for_review_leaves_nothing_writable(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.record(lp.LEAF_CONFIG, config_path().read_bytes(), strict=True)
    config_path().write_text(json.dumps({**SEED, "timezone": "UTC"}), encoding="utf-8")
    _invalidate_config_cache()
    assert not any(row["writable"] for row in settings_api._snapshot()["settings"].values())
    _refused(_patch({"timezone": "Europe/Paris"}), 409, "file_pending_review", None)


def test_a_save_on_its_way_leaves_the_settings_writable(monkeypatch) -> None:
    monkeypatch.setattr(lp, "enforcement_active", lambda: True)
    lp.record(lp.LEAF_CONFIG, config_path().read_bytes(), strict=True)
    on_its_way = json.dumps({**SEED, "timezone": "UTC"}).encode()
    with lp.endorsing(lp.LEAF_CONFIG, on_its_way):
        assert settings_api._snapshot()["settings"]["timezone"]["writable"] is True


def test_a_sandbox_that_turns_off_before_the_save_still_refuses(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import core

    version = settings_api._snapshot()["version"]
    answers = iter(["", "the sandbox is off", "", ""])
    monkeypatch.setattr(core, "_acp_backend_sandbox_refusal", lambda *_args: next(answers))
    _refused(
        _serve(lambda client: _change(client, {"agent.acp_backend": "claude"}, version)),
        409,
        "acp_backend_sandbox_refused",
        "agent.acp_backend",
    )


def test_a_refused_value_on_a_stale_version_says_the_version_is_stale() -> None:
    answer = _serve(lambda client: _change(client, {"cron.max_workers": 0}, "0" * 32))
    _refused(answer, 409, "settings_changed", "version")


@pytest.mark.parametrize("who", ["app", "internal", "internal-app"])
def test_an_app_or_an_internal_caller_cannot_change_a_setting(who) -> None:
    body = {"version": "0" * 32, "settings": {"timezone": "UTC"}}
    _refused(_serve(lambda client: _call(client, "PATCH", body, who)), 403, "owner_only", None)


def test_a_config_that_does_not_parse_is_500_and_left_as_it_is() -> None:
    async def go(client):
        version = (await _call(client, "GET"))[1]["version"]
        config_path().write_text('{"agent": ', encoding="utf-8")
        return await _change(client, {"timezone": "UTC"}, version), await _call(client, "GET")

    for status, body in _serve(go):
        assert (status, body["error"]["code"]) == (500, "config_unreadable")
    assert config_path().read_text(encoding="utf-8") == '{"agent": '


def test_reading_a_config_that_does_not_parse_rings_no_bell(monkeypatch) -> None:
    from kiro_crew.notifications import config_syntax_note

    rung: list[object] = []

    async def ring(state):
        rung.append(state)

    monkeypatch.setattr(config_syntax_note, "ring_for_refused_save", ring)

    async def go(client):
        config_path().write_text('{"agent": ', encoding="utf-8")
        read = await _call(client, "GET"), len(rung)
        return read, (await _change(client, {"timezone": "UTC"}, "any"), len(rung))

    ((status, body), rung_by_read), ((change_status, _), rung_by_change) = _serve(go)
    assert (status, body["error"]["code"], rung_by_read) == (500, "config_unreadable", 0)
    assert "saved" not in body["error"]["message"]
    assert (change_status, rung_by_change) == (500, 1)


def test_a_file_that_breaks_after_the_save_is_not_said_to_be_unsaved(monkeypatch, audit) -> None:
    from kiro_crew.dashboard.handlers import core

    async def then_the_file_breaks():
        assert _on_disk()["timezone"] == "UTC"
        config_path().write_text('{"agent": ', encoding="utf-8")

    monkeypatch.setattr(core, "_hot_apply_after_write", then_the_file_breaks)
    status, body = _patch({"timezone": "UTC"})
    assert (status, body["error"]["code"]) == (500, "config_unreadable")
    assert "were saved" in body["error"]["message"]
    assert [outcome for outcome, _r, _e in audit.ours()] == ["requested", "ok"]


def test_a_write_that_fails_is_500_and_the_running_value_stays(monkeypatch) -> None:
    from kiro_crew.config import loader
    from kiro_crew.dashboard.handlers import core

    def full(*_a, **_kw):
        raise OSError("disk full")

    async def not_applied():
        raise AssertionError("a change that is not on disk must not be applied")

    monkeypatch.setattr(loader, "write_config_atomically", full)
    monkeypatch.setattr(core, "_hot_apply_after_write", not_applied)
    level = logging.getLogger("kiro_crew").level
    _refused(_patch({"agent.log_level": "ERROR"}), 500, "config_write_failed", None)
    assert logging.getLogger("kiro_crew").level == level


def test_a_section_that_is_not_an_object_is_500() -> None:
    config_path().write_text(json.dumps({**SEED, "cron": "often"}), encoding="utf-8")
    _invalidate_config_cache()
    assert settings_api._snapshot()["settings"]["cron.max_workers"]["writable"] is False
    _refused(_patch({"cron.max_workers": 8}), 500, "config_write_failed", None)


@pytest.mark.parametrize("method", ["GET", "PATCH"])
def test_nothing_is_served_while_the_audit_log_cannot_start(monkeypatch, method) -> None:
    import kiro_crew.sel as sel_mod

    def broken():
        raise OSError("no key")

    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: False)
    monkeypatch.setattr(sel_mod, "sel", broken)
    body = {"version": "x", "settings": {"timezone": "UTC"}} if method == "PATCH" else None
    answer = _serve(lambda client: _call(client, method, body))
    _refused(answer, 503, "audit_unavailable", None)


@pytest.mark.parametrize("failure", [OSError("read-only"), RuntimeError("short key")])
def test_a_change_the_running_audit_log_cannot_record_is_not_saved(
    monkeypatch, audit, failure
) -> None:
    from kiro_crew.dashboard.handlers import core

    write = audit.log_api_access

    def second_critical_row_fails(**kw: Any) -> None:
        if kw.get("critical") and any(r.get("critical") for r in audit.rows):
            raise failure
        write(**kw)

    async def not_applied():
        raise AssertionError("a change that is not saved must not be applied")

    monkeypatch.setattr(audit, "log_api_access", second_critical_row_fails)
    monkeypatch.setattr(core, "_hot_apply_after_write", not_applied)
    writes = _count_writes(monkeypatch)
    answer = _patch({"agent.log_level": "ERROR", "timezone": "UTC"})
    _refused(answer, 503, "audit_unavailable", None)
    assert writes == []
    assert "ok" not in [outcome for outcome, _r, _e in audit.ours()]


def test_a_setup_marker_that_fails_says_the_settings_were_saved(monkeypatch, audit) -> None:
    from kiro_crew.kiro_prerequisite import KiroPrerequisiteService

    class Service(KiroPrerequisiteService):
        def __init__(self) -> None:
            pass

        initial_setup_complete = False  # type: ignore[assignment]

        async def record_independent_backend_setup(self, backend: str) -> Any:
            assert backend == "claude"
            raise OSError("disk full")

    def prepare(app: web.Application) -> None:
        app["kiro_prerequisite_service"] = Service()

    status, body = _patch({"agent.acp_backend": "claude"}, prepare)
    assert (status, body["error"]["code"]) == (503, "setup_marker_write_failed")
    assert "were saved" in body["error"]["message"]
    assert _on_disk()["agent"]["acp_backend"] == "claude"
    assert [outcome for outcome, _r, _e in audit.ours()] == ["requested", "ok"]


# ── the audit row of every outcome ───────────────────────────────────────────


def _unreadable_file(_monkeypatch) -> None:
    config_path().write_text('{"agent": ', encoding="utf-8")


def _local_timezone(_monkeypatch) -> None:
    config_local_path().write_text(json.dumps({"timezone": "Asia/Tokyo"}), encoding="utf-8")
    _invalidate_config_cache()


def _local_timezone_after_the_check(monkeypatch) -> None:
    checked = settings_api._checked

    async def then_the_file_appears(request, settings):
        out = await checked(request, settings)
        _local_timezone(monkeypatch)
        return out

    monkeypatch.setattr(settings_api, "_checked", then_the_file_appears)


def _timezone_locked(monkeypatch) -> None:
    from kiro_crew import edition_locks

    monkeypatch.setattr(edition_locks, "config_path_locked", lambda path: path == "timezone")


def _no_credential_mask(monkeypatch) -> None:
    from kiro_crew import sandbox

    monkeypatch.setattr(sandbox, "credential_mask_applies", lambda _mode: False)


def _outside_edit(monkeypatch) -> None:
    from kiro_crew.config import loosening_provenance

    def pending(_leaf):
        raise PendingEditBlocksSave("config.json")

    monkeypatch.setattr(loosening_provenance, "refuse_save_if_pending", pending)


def _disk_full(monkeypatch) -> None:
    from kiro_crew.config import loader

    def full(*_a, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(loader, "write_config_atomically", full)


def _no_critical_row(monkeypatch) -> None:
    import kiro_crew.sel as sel_mod

    _refuse_critical_rows(monkeypatch, sel_mod.sel())


def _check_raises(monkeypatch) -> None:
    async def broken(_request, _settings):
        raise KeyError("a bug")

    monkeypatch.setattr(settings_api, "_checked", broken)


def _logger_at_debug(_monkeypatch) -> None:
    logging.getLogger("kiro_crew").setLevel(logging.DEBUG)


def _logger_cannot_move(monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import updates_streams

    def broken(_level, *, source):
        raise KeyError("a bug")

    _logger_at_debug(monkeypatch)
    monkeypatch.setattr(updates_streams, "apply_log_level", broken)


@dataclass(frozen=True)
class _Outcome:
    """One way a PATCH ends, and what each of its rows must say, in the order written."""

    settings: Any
    #: ``(outcome, error, the settings the row names)`` of each row.
    rows: list[tuple[str, str, list[str]]]
    arrange: Callable[[Any], None] | None = None
    #: Sent in place of the version just read.
    version: Any = None
    #: Sent in place of the JSON body.
    raw: bytes | None = None
    encoding: str | None = None
    who: str = "owner"
    caller: str = "local-app"
    #: The version the rows hold, where it is not the one sent.
    recorded: str | None = None


_TZ = {"timezone": "UTC"}
_GATE = "non_owner_block"
OUTCOMES: dict[str, _Outcome] = {
    "saved": _Outcome(_TZ, [("requested", "", ["timezone"]), ("ok", "", ["timezone"])]),
    "several-saved": _Outcome(
        {**_TZ, "agent.model": "auto"},
        [
            ("requested", "", ["agent.model"]),
            ("requested", "", ["timezone"]),
            ("ok", "", ["agent.model"]),
            ("ok", "", ["timezone"]),
        ],
    ),
    "nothing-changed": _Outcome(
        {"agent.acp_backend": "kas", "agent.log_level": "INFO"},
        [("ok", "", ["agent.acp_backend", "agent.log_level"])],
    ),
    "one-changed-one-not": _Outcome(
        {**_TZ, "agent.acp_backend": "kas"},
        [
            ("requested", "", ["timezone"]),
            ("ok", "", ["timezone"]),
            ("ok", "", ["agent.acp_backend"]),
        ],
    ),
    "running-level-only": _Outcome(
        {"agent.log_level": "INFO"},
        [("requested", "", ["agent.log_level"]), ("ok", "", ["agent.log_level"])],
        _logger_at_debug,
    ),
    "running-level-not-moved": _Outcome(
        {"agent.log_level": "INFO"},
        [
            ("requested", "", ["agent.log_level"]),
            ("error", "internal_error", ["agent.log_level"]),
        ],
        _logger_cannot_move,
    ),
    "stale-version": _Outcome(
        {**_TZ, "agent.model": "auto"},
        [("denied", "settings_changed", ["agent.model", "timezone"])],
        version="0" * 32,
    ),
    "invalid-value": _Outcome(
        {"timezone": "Mars/Olympus", "agent.model": "auto"},
        [("denied", "invalid_request", ["agent.model", "timezone"])],
    ),
    "over-the-cap": _Outcome(
        {"agent.max_subagents": 100000}, [("denied", "invalid_request", ["agent.max_subagents"])]
    ),
    "key-off-the-list": _Outcome(
        {**_TZ, "agent.approval_mode": "sent-value"},
        [("denied", "setting_not_available", ["timezone"])],
    ),
    "local-file-owns-it": _Outcome(
        _TZ, [("denied", "config_overlay_owned", ["timezone"])], _local_timezone
    ),
    "local-file-after-the-check": _Outcome(
        _TZ, [("denied", "settings_changed", ["timezone"])], _local_timezone_after_the_check
    ),
    "locked-by-policy": _Outcome(
        _TZ, [("denied", "locked_by_policy", ["timezone"])], _timezone_locked
    ),
    "sandbox-refuses": _Outcome(
        {"agent.acp_backend": ACP_BACKEND_CODEX},
        [("denied", "acp_backend_sandbox_refused", ["agent.acp_backend"])],
        _no_credential_mask,
    ),
    "outside-edit-waits": _Outcome(
        _TZ,
        [("requested", "", ["timezone"]), ("denied", "file_pending_review", ["timezone"])],
        _outside_edit,
    ),
    "file-unreadable": _Outcome(
        _TZ, [("error", "config_unreadable", ["timezone"])], _unreadable_file
    ),
    "save-failed": _Outcome(
        _TZ,
        [("requested", "", ["timezone"]), ("error", "config_write_failed", ["timezone"])],
        _disk_full,
    ),
    "not-recordable": _Outcome(
        _TZ, [("error", "audit_unavailable", ["timezone"])], _no_critical_row
    ),
    "not-json": _Outcome(
        None, [("denied", "invalid_request", [])], raw=b'{"version": ', recorded=""
    ),
    "not-its-encoding": _Outcome(
        _TZ, [("denied", "invalid_request", [])], encoding="gzip", recorded=""
    ),
    "unexpected-error": _Outcome(_TZ, [("error", "internal_error", ["timezone"])], _check_raises),
    "no-version": _Outcome(
        _TZ, [("denied", "invalid_request", ["timezone"])], version=3, recorded=""
    ),
    "no-settings": _Outcome([], [("denied", "invalid_request", [])]),
    # The owner gate's own row: the body is not read, so it can name nothing of it.
    "an-app": _Outcome(_TZ, [("denied", "", [_GATE])], who="app", recorded=_GATE),
    "an-internal-caller": _Outcome(
        _TZ, [("denied", "", [_GATE])], who="internal", caller="unknown", recorded=_GATE
    ),
}


def _named(row: dict[str, Any]) -> list[str]:
    """The settings one row names: ``fields``, or the one a before-and-after row is of."""
    if row["resources"] == _GATE:
        return [_GATE]
    said = json.loads(row["resources"])
    return said["fields"] if "fields" in said else [said["field"]]


def _version_in(row: dict[str, Any]) -> str:
    return _GATE if row["resources"] == _GATE else json.loads(row["resources"])["version"]


@pytest.mark.parametrize("column", ["who", "settings", "outcome", "version"])
@pytest.mark.parametrize("name", list(OUTCOMES))
def test_every_outcome_is_recorded_with(monkeypatch, audit, run_logger_at, name, column) -> None:
    case = OUTCOMES[name]
    run_logger_at("INFO")

    async def go(client) -> str:
        version = case.version or (await _call(client, "GET"))[1]["version"]
        if case.arrange is not None:
            case.arrange(monkeypatch)
            if case.arrange is _local_timezone:
                version = (await _call(client, "GET"))[1]["version"]
        body = json.dumps({"version": version, "settings": case.settings}).encode()
        headers = {"X-Test-Auth": case.who}
        if case.encoding:
            headers["Content-Encoding"] = case.encoding
        r = await client.patch(PATH, data=case.raw or body, headers=headers)
        answer = await r.json()
        if case.rows[-1][1]:
            assert answer["error"]["code"] == case.rows[-1][1]
        return version

    sent = _serve(go)
    rows = [r for r in audit.rows if r["operation"] == settings_api.UPDATE_OPERATION]
    want = {
        "who": [case.caller for _ in case.rows],
        "settings": [names for _o, _e, names in case.rows],
        "outcome": [(outcome, error) for outcome, error, _n in case.rows],
        "version": [sent if case.recorded is None else case.recorded for _ in case.rows],
    }
    got: dict[str, Callable[[dict[str, Any]], Any]] = {
        "who": lambda r: r["caller"],
        "settings": _named,
        "outcome": lambda r: (r["outcome"], r.get("error", "")),
        "version": _version_in,
    }
    assert [got[column](r) for r in rows] == want[column]


def test_a_level_another_save_moved_meanwhile_is_recorded_as_it_was_applied(
    monkeypatch, audit, run_logger_at
) -> None:
    save = settings_api._save

    def then_another_save(request, version, values):
        done = save(request, version, values)
        agent = {**SEED["agent"], "log_level": "ERROR"}
        config_path().write_text(json.dumps({**SEED, "agent": agent}), encoding="utf-8")
        _invalidate_config_cache()
        return done

    monkeypatch.setattr(settings_api, "_save", then_another_save)
    run_logger_at("DEBUG")
    assert _patch({"agent.log_level": "INFO"})[0] == 200
    assert _running_level() == "ERROR"
    said = [(outcome, row["before"], row["after"]) for outcome, row, _e in audit.ours()]
    assert said == [("requested", "DEBUG", "INFO"), ("ok", "DEBUG", "ERROR")]


def test_a_level_that_cannot_be_applied_says_the_settings_were_saved(
    monkeypatch, audit, run_logger_at
) -> None:
    run_logger_at("INFO")
    _logger_cannot_move(monkeypatch)
    status, body = _patch({"agent.log_level": "ERROR", "timezone": "UTC"})
    assert (status, body["error"]["code"]) == (500, "internal_error")
    assert "were saved" in body["error"]["message"]
    assert (_on_disk()["agent"]["log_level"], _on_disk()["timezone"]) == ("ERROR", "UTC")
    assert [outcome for outcome, _r, _e in audit.ours()] == ["requested"] * 2 + ["ok"] * 2


def test_a_row_of_a_change_not_made_holds_no_value_and_says_what_refused_it(audit) -> None:
    settings = {"timezone": "sent-value", "agent.approval_mode": "sent-value", "x" * 300: 1}
    assert _patch(settings)[0] == 400
    [(outcome, row, error)] = audit.ours()
    assert (outcome, error) == ("denied", "setting_not_available")
    assert set(row) == {"field", "fields", "version", "unlisted"}
    assert (row["field"], row["fields"], row["unlisted"]) == (
        "agent.approval_mode",
        ["timezone"],
        2,
    )
    assert "sent-value" not in json.dumps(audit.ours())


def test_a_row_stays_whole_json_whatever_the_caller_sends(audit) -> None:
    every = {**{key: None for key in settings_api.SETTINGS}, "\x00" * 1000: 1}
    body = {"version": "\x01" * 1000, "settings": every}
    assert _serve(lambda client: _call(client, "PATCH", body))[0] == 400
    # ``ours`` reads each row as JSON, and the log cuts a line at 500 characters.
    [(_outcome, row, _error)] = audit.ours()
    assert row["fields"] == sorted(settings_api.SETTINGS)
    assert len(audit.rows[-1]["resources"]) <= 480


def test_a_value_that_is_stored_already_is_recorded_as_not_changed(audit) -> None:
    assert _patch({"agent.acp_backend": "kas"})[0] == 200
    [(outcome, row, error)] = audit.ours()
    assert (outcome, row["changed"], error) == ("ok", False, "")
    assert not {"before", "after"} & set(row)


# ── a request that is cancelled ──────────────────────────────────────────────


class _Pause:
    """Stops the code under test at one point until :meth:`release`."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.reached = asyncio.Event()
        self._go = asyncio.Event()
        self._thread_go = threading.Event()

    def hold(self) -> None:
        self.loop.call_soon_threadsafe(self.reached.set)
        assert self._thread_go.wait(default_timeout()), "never released"

    async def hold_async(self) -> None:
        self.reached.set()
        await self._go.wait()

    def release(self) -> None:
        self._go.set()
        self._thread_go.set()


def _pause_after_the_check(monkeypatch, _audit_log, pause: _Pause) -> None:
    checked = settings_api._checked

    async def slow(request, settings):
        out = await checked(request, settings)
        await pause.hold_async()
        return out

    monkeypatch.setattr(settings_api, "_checked", slow)


def _pause_at_the_first_row(monkeypatch, audit_log, pause: _Pause) -> None:
    write = audit_log.log_api_access

    def slow(**kw: Any) -> None:
        write(**kw)
        if kw.get("critical"):
            pause.hold()

    monkeypatch.setattr(audit_log, "log_api_access", slow)


def _pause_before_the_file_is_written(monkeypatch, _audit_log, pause: _Pause) -> None:
    from kiro_crew.config import loader

    write = loader.write_config_atomically

    def slow(*args: Any, **kw: Any) -> Any:
        pause.hold()
        return write(*args, **kw)

    monkeypatch.setattr(loader, "write_config_atomically", slow)


def _pause_between_the_save_and_its_row(monkeypatch, _audit_log, pause: _Pause) -> None:
    from kiro_crew.config import loader

    update = loader.update_config_locked

    def slow(*args: Any, **kw: Any) -> Any:
        done = update(*args, **kw)
        pause.hold()
        return done

    monkeypatch.setattr(loader, "update_config_locked", slow)


def _pause_before_the_change_is_applied(monkeypatch, _audit_log, pause: _Pause) -> None:
    from kiro_crew.dashboard.handlers import core

    async def slow() -> None:
        await pause.hold_async()
        logging.getLogger("kiro_crew").setLevel(logging.WARNING)  # this stub's own effect

    monkeypatch.setattr(core, "_hot_apply_after_write", slow)


def _capture(app: web.Application, tasks: list[asyncio.Task]) -> None:
    """Run each PATCH in a task of its own, which the test cancels as a stopping gateway does."""

    @web.middleware
    async def own_task(request, handler):
        if request.method != "PATCH":
            return await handler(request)
        task = asyncio.ensure_future(handler(request))
        tasks.append(task)
        try:
            return await task
        except asyncio.CancelledError:
            return web.json_response({"cancelled": True}, status=503)

    app.middlewares.append(own_task)


async def _cancel_twice(task: asyncio.Task) -> None:
    """A stop, then its escalation; each one is delivered before this returns."""
    for _ in range(2):
        task.cancel()
        for _turn in range(5):
            await asyncio.sleep(0)


_LEVEL = {"agent.log_level": "INFO"}
_LOCKED = (
    _pause_at_the_first_row,
    _pause_before_the_file_is_written,
    _pause_between_the_save_and_its_row,
)
_CUTS = {
    "saved-before-the-write": (_TZ, _pause_after_the_check),
    "saved-under-the-lock": (_TZ, _pause_at_the_first_row),
    "saved-during-the-write": (_TZ, _pause_before_the_file_is_written),
    "saved-before-its-row": (_TZ, _pause_between_the_save_and_its_row),
    "saved-before-the-answer": (_TZ, _pause_before_the_change_is_applied),
    "logger-only-before-the-write": (_LEVEL, _pause_after_the_check),
    "logger-only-under-the-lock": (_LEVEL, _pause_at_the_first_row),
    "logger-only-before-its-row": (_LEVEL, _pause_between_the_save_and_its_row),
}


@pytest.mark.parametrize("name", list(_CUTS))
def test_a_cancelled_change_is_finished_and_recorded(
    monkeypatch, audit, run_logger_at, name
) -> None:
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    settings, cut = _CUTS[name]
    tasks: list[asyncio.Task] = []
    run_logger_at("DEBUG")

    async def go(client) -> None:
        pause = _Pause()
        cut(monkeypatch, audit, pause)
        sent = asyncio.ensure_future(_change(client, settings))
        try:
            await await_until(pause.reached, what="the point to cancel at")
            await _cancel_twice(tasks[0])
            if cut in _LOCKED:
                assert _get_config_lock().locked(), "the lock was let go during the save"
        finally:
            pause.release()
        assert (await await_until(sent))[1] == {"cancelled": True}
        assert not _get_config_lock().locked()

    _serve(go, lambda app: _capture(app, tasks))
    assert tasks[0].cancelled()
    [key] = settings
    assert [(outcome, row["field"]) for outcome, row, _e in audit.ours()] == [
        ("requested", key),
        ("ok", key),
    ]
    if settings is _LEVEL:
        assert _running_level() == "INFO"
    else:
        assert _on_disk()["timezone"] == "UTC"
    if cut is _pause_before_the_change_is_applied:
        assert _running_level() == "WARNING"


def test_a_change_cancelled_while_its_body_arrives_saves_nothing(monkeypatch, audit) -> None:
    tasks: list[asyncio.Task] = []

    async def go(client) -> None:
        pause = _Pause()

        async def slow(_request):
            await pause.hold_async()

        monkeypatch.setattr(settings_api, "_body", slow)
        sent = asyncio.ensure_future(_change(client, _TZ))
        await await_until(pause.reached, what="the read of the body")
        await _cancel_twice(tasks[0])
        assert (await await_until(sent))[1] == {"cancelled": True}

    _serve(go, lambda app: _capture(app, tasks))
    assert _seeded(_on_disk()) == SEED
    assert audit.ours() == []


@pytest.mark.parametrize("second", ["same-version", "a-writer-with-the-lock-alone"])
def test_a_second_change_waits_for_a_cancelled_one_and_does_not_undo_it(
    monkeypatch, audit, second
) -> None:
    from kiro_crew.config.loader import read_config_for_update, write_config_atomically
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    tasks: list[asyncio.Task] = []

    async def lock_alone() -> None:
        """A read, a change and a write that hold this lock and not the file's."""
        async with _get_config_lock():
            doc = await asyncio.to_thread(read_config_for_update)
            doc["dashboard"]["user_role_other"] = "architect"
            await asyncio.to_thread(write_config_atomically, config_path(), doc)

    async def go(client) -> Any:
        version = (await _call(client, "GET"))[1]["version"]
        pause = _Pause()
        with monkeypatch.context() as patched:
            _pause_before_the_file_is_written(patched, audit, pause)
            first = asyncio.ensure_future(_change(client, _TZ, version))
            try:
                await await_until(pause.reached, what="the first change's write")
                await _cancel_twice(tasks[0])
                assert _get_config_lock().locked(), "the lock was let go during the save"
                other = asyncio.ensure_future(
                    lock_alone()
                    if second != "same-version"
                    else _change(client, {"timezone": "Asia/Tokyo"}, version)
                )
                await until_parked(_get_config_lock())
            finally:
                pause.release()
            await await_until(first)
            return await await_until(other)

    answer = _serve(go, lambda app: _capture(app, tasks))
    assert _on_disk()["timezone"] == "UTC"
    rows = [outcome for outcome, _row, _e in audit.ours()]
    if second == "same-version":
        assert (answer[0], answer[1]["error"]["code"]) == (409, "settings_changed")
        assert rows == ["requested", "ok", "denied"]
    else:
        assert _on_disk()["dashboard"]["user_role_other"] == "architect"
        assert rows == ["requested", "ok"]


@pytest.mark.parametrize("depth", [65, 600])
@pytest.mark.parametrize("where", ["not_listed", "model"])
def test_a_deep_value_does_not_stop_a_change_of_another_setting(audit, where, depth) -> None:
    deep = "[" * depth + "]" * depth
    config_path().write_text('{"agent": {"%s": %s}}' % (where, deep), encoding="utf-8")
    _invalidate_config_cache()

    status, body = _patch({"timezone": "Europe/Paris"})

    assert status == 200, body
    assert body["settings"]["timezone"]["saved"] == "Europe/Paris"
    assert f'"{where}": [' in config_path().read_text(encoding="utf-8")


def test_a_value_too_deep_for_any_save_is_said_so_and_nothing_is_saved(monkeypatch) -> None:
    # How deep the writer's encoder can go differs by interpreter (3.13 takes what 3.12
    # refuses), so the overflow is raised here for this one document.
    encode = json.dumps

    def overflow(value, *args, **kwargs):
        if kwargs.get("indent") == 2 and "not_listed" in value.get("agent", {}):
            raise RecursionError("maximum recursion depth exceeded")
        return encode(value, *args, **kwargs)

    monkeypatch.setattr(json, "dumps", overflow)
    config_path().write_text('{"agent": {"not_listed": []}}', encoding="utf-8")
    _invalidate_config_cache()
    before = config_path().read_bytes()

    assert not any(row["writable"] for row in settings_api._snapshot()["settings"].values())
    status, body = _patch({"timezone": "Europe/Paris"})

    assert (status, body["error"]["code"]) == (500, "config_write_failed"), body
    assert "nested too deeply to save" in body["error"]["message"]
    assert config_path().read_bytes() == before


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-32-le"])
def test_a_local_file_in_another_encoding_still_owns_its_setting(encoding) -> None:
    config_local_path().write_bytes(json.dumps({"timezone": "Asia/Tokyo"}).encode(encoding))
    _invalidate_config_cache()
    _refused(_patch({"timezone": "Europe/Paris"}), 409, "config_overlay_owned", "timezone")
