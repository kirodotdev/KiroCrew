"""A stored cron job whose id is not lowercase hex can be driven by hand.

New jobs get an 8-character lowercase hex id, but a store carried over from an
older install can hold others (``ooo-forecast-stage``). The scheduler runs such a
job, so the hand trigger, the cron tools' schemas and the CLI must accept its id
too, while still refusing an id that could reach a URL or file path unsafely.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from loopback_servers import LoopbackHTTPServer

from kiro_crew import cron_trigger
from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.cron_service.schedule import compute_next_run_ts
from kiro_crew.cron_service.store_location import store_path
from kiro_crew.cron_trigger import trigger_cron_job
from kiro_crew.dashboard.handlers.cron import api_cron_run
from kiro_crew.validation_parts.cron_schemas import MCP_CRON_SCHEMAS
from kiro_crew.validation_parts.field_engine import ValidationError, validate_tool_args
from kiro_crew.validation_parts.input_bounds import _JOB_ID_RE, CRON_SESSION_RE

LEGACY_IDS = ("ooo-forecast-stage", "legacy_job_1")
_SECRET = "legacy-id-secret"
# The other fields each tool needs to pass its schema.
_EXTRA_ARGS = {"cron_secret_request": {"withdraw": True}}
_JOB_ID_TOOLS = tuple(
    sorted(
        name
        for name, schema in MCP_CRON_SCHEMAS.items()
        if any(spec.name == "job_id" for spec in schema.fields)
    )
)
UNSAFE_IDS = (
    "../evil",
    "a/b",
    "a\\b",
    "a..b",
    "a.b",
    "job:1",
    "job\x00",
    "job 1",
    "job\n",
    "\tjob",
    "jöb",
    "_index",
    "-x",
    "NUL",
    "con",
    "Com1",
    "a" * 65,
)


@pytest.fixture(autouse=True)
def _cron_caller_is_named(named_cron_caller):
    """These tests drive the cron tools as a named caller; authorization is not under test."""


class _RunHandler(BaseHTTPRequestHandler):
    """The dashboard's ``POST /api/crons/{id}/run``: answers for the ids it was given."""

    known: frozenset[str] = frozenset()
    seen: list[str] = []

    def do_POST(self):  # noqa: N802
        job_id = self.path.split("/api/crons/")[1].split("/run")[0]
        _RunHandler.seen.append(job_id)
        known = job_id in self.known
        ok = known and self.headers.get("X-Internal-Secret") == _SECRET
        self.send_response(200 if ok else 403 if known else 404)
        self.end_headers()
        body = {"ok": True, "name": f"name-{job_id}"} if ok else {"error": "job not found"}
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, format, *args):
        pass


@pytest.fixture()
def run_route(tmp_path):
    (tmp_path / ".local_secret").write_text(_SECRET)
    _RunHandler.seen = []
    _RunHandler.known = frozenset()
    server = LoopbackHTTPServer(("127.0.0.1", 0), _RunHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    try:
        thread.start()
    except BaseException:
        server.server_close()
        raise
    try:
        yield server.server_address[1], tmp_path
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        assert not thread.is_alive(), "the run-route server thread did not stop"


def _store_with_legacy_ids(base: Path) -> CronService:
    """A store holding one hex-id job and the two carried-over ids, as an old install left it."""
    svc = CronService(base_dir=base)
    for _ in (*LEGACY_IDS, "hex"):
        svc.add_job(name="j", message="go", every_secs=120, session_key="dashboard:conftest-slot")
    store = store_path(base)
    doc = json.loads(store.read_text(encoding="utf-8"))
    for record, legacy in zip(doc["jobs"], LEGACY_IDS):
        record["id"] = legacy
        record["name"] = f"name-{legacy}"
    store.write_text(json.dumps(doc), encoding="utf-8")
    return CronService(base_dir=base)


def _hex_id(svc: CronService) -> str:
    return next(j.id for j in svc.list_jobs(include_disabled=True) if j.id not in LEGACY_IDS)


def test_carried_over_ids_are_listed_and_scheduled(tmp_path):
    svc = _store_with_legacy_ids(tmp_path)
    jobs = {j.id: j for j in svc.list_jobs(include_disabled=True)}
    for legacy in LEGACY_IDS:
        assert jobs[legacy].enabled
        assert compute_next_run_ts(jobs[legacy]) is not None


@pytest.mark.parametrize("job_id", LEGACY_IDS)
def test_hand_trigger_reaches_the_run_route(run_route, job_id):
    port, cfg = run_route
    _RunHandler.known = frozenset({job_id})
    ok, msg = trigger_cron_job(job_id, port, cfg / ".local_secret")
    assert (ok, msg) == (True, f"Triggered job: name-{job_id} ({job_id})")


def test_hex_id_still_triggers(run_route):
    port, cfg = run_route
    _RunHandler.known = frozenset({"abc12345"})
    assert trigger_cron_job("abc12345", port, cfg / ".local_secret")[0] is True


@pytest.mark.parametrize("job_id", ["ab", "ABC12345", "a" * 17, "Not-There_9", "COM10", "nul1"])
def test_safe_unknown_id_gets_not_found_not_a_format_error(run_route, job_id):
    port, cfg = run_route
    _RunHandler.known = frozenset()
    ok, msg = trigger_cron_job(job_id, port, cfg / ".local_secret")
    assert (ok, msg) == (False, f"Job not found: {job_id}")


@pytest.mark.parametrize("job_id", [*UNSAFE_IDS, ""])
def test_unsafe_id_is_refused_before_any_request(run_route, job_id):
    port, cfg = run_route
    ok, msg = trigger_cron_job(job_id, port, cfg / ".local_secret")
    assert (ok, msg) == (False, f"Invalid job ID format: {job_id}")
    assert _RunHandler.seen == []


def test_every_job_id_field_uses_the_shared_grammar():
    """One grammar: each cron tool's job_id field and cron_list's ids filter read it."""
    assert _JOB_ID_TOOLS
    for name in _JOB_ID_TOOLS:
        spec = next(s for s in MCP_CRON_SCHEMAS[name].fields if s.name == "job_id")
        assert (spec.pattern, spec.max_len) == (_JOB_ID_RE, 0), name
    ids = next(s for s in MCP_CRON_SCHEMAS["cron_list"].fields if s.name == "ids")
    assert (ids.item_pattern, ids.item_max_len) == (_JOB_ID_RE, 0)
    assert cron_trigger._JOB_ID_RE is _JOB_ID_RE


@pytest.mark.parametrize("tool", _JOB_ID_TOOLS)
@pytest.mark.parametrize("job_id", [*LEGACY_IDS, "abc12345", "ABC12345", "a" * 64])
def test_tool_schemas_take_any_safe_id(tool, job_id):
    args = {"job_id": job_id, **_EXTRA_ARGS.get(tool, {})}
    assert validate_tool_args(args, MCP_CRON_SCHEMAS[tool])["job_id"] == job_id


# The schema engine strips edge whitespace and control characters before the
# pattern check, so these reach the tool as the plain id.
_STRIPPED_TO_JOB = ("job\x00", "job\n", "\tjob")


@pytest.mark.parametrize("tool", _JOB_ID_TOOLS)
@pytest.mark.parametrize("job_id", UNSAFE_IDS)
def test_tool_schemas_refuse_an_unsafe_id(tool, job_id):
    args = {"job_id": job_id, **_EXTRA_ARGS.get(tool, {})}
    if job_id in _STRIPPED_TO_JOB:
        assert validate_tool_args(args, MCP_CRON_SCHEMAS[tool])["job_id"] == "job"
        return
    with pytest.raises(ValidationError, match="job_id"):
        validate_tool_args(args, MCP_CRON_SCHEMAS[tool])


def test_cron_list_ids_filter_takes_a_carried_over_id():
    cleaned = validate_tool_args({"ids": list(LEGACY_IDS)}, MCP_CRON_SCHEMAS["cron_list"])
    assert cleaned["ids"] == list(LEGACY_IDS)
    with pytest.raises(ValidationError):
        validate_tool_args({"ids": ["../evil"]}, MCP_CRON_SCHEMAS["cron_list"])


def test_mcp_tools_drive_a_carried_over_job(run_route, monkeypatch):
    port, cfg = run_route
    monkeypatch.setenv("KIROCREW_HOME", str(cfg))
    from kiro_crew import mcp_cron

    svc = _store_with_legacy_ids(cfg)
    legacy = LEGACY_IDS[0]
    _RunHandler.known = frozenset({legacy})
    with (
        patch.object(mcp_cron, "config_dir", return_value=cfg),
        patch.object(mcp_cron, "resolve_serving_port", lambda: port),
    ):
        call = mcp_cron._call_tool_inner
        assert call("cron_pause", {"job_id": legacy}) == f"Paused job: {legacy}"
        assert call("cron_resume", {"job_id": legacy}) == f"Resumed job: {legacy}"
        assert "renamed" in call("cron_update", {"job_id": legacy, "name": "renamed"})
        triggered = call("cron_trigger", {"job_id": legacy})
        assert legacy in triggered and "Invalid job ID format" not in triggered
        assert _RunHandler.seen == [legacy]
        assert legacy in call("cron_remove", {"job_id": legacy})
    assert {j.id for j in CronService(base_dir=cfg).list_jobs(include_disabled=True)} == {
        LEGACY_IDS[1],
        _hex_id(svc),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", [None, "separate", "hardlink"])
async def test_run_route_refuses_a_case_twin_sharing_its_file(tmp_path, capsys, layout):
    """A twin is refused only when its history file is this job's (case-folding disk, hardlink)."""
    from kiro_crew.cli_commands import _cron

    store = CronHistoryStore(base_dir=tmp_path / "history")
    mine, theirs = store._job_path("daily-report"), store._job_path("Daily-Report")
    mine.write_text("")
    if layout == "separate" and theirs.exists():
        pytest.skip("this disk folds letter case, so the two names are one file")
    if layout and not theirs.exists():
        theirs.write_text("") if layout == "separate" else os.link(mine, theirs)
    jobs = [SimpleNamespace(id=i, name=f"name-{i}") for i in ("daily-report", "Daily-Report")]
    crons = MagicMock(history_file_shared=store.shares_job_file)
    crons.get_job_async = AsyncMock(side_effect=lambda jid: next(j for j in jobs if j.id == jid))
    crons.list_jobs.return_value = jobs if layout else jobs[:1]
    app = web.Application()
    app["state"] = MagicMock(crons=crons)
    app.router.add_post("/api/crons/{job_id}/run", api_cron_run)
    (tmp_path / ".local_secret").write_text(_SECRET)
    args = argparse.Namespace(cron_action="trigger", job_id="daily-report")
    async with TestServer(app) as server:
        with (
            patch("kiro_crew.cli_commands.config_dir", return_value=tmp_path),
            patch("kiro_crew.cli_commands.resolve_client_port_ex", lambda _c: (server.port, True)),
            pytest.raises(SystemExit) if layout == "hardlink" else nullcontext() as exited,
        ):
            await asyncio.to_thread(_cron, args)
    out = tuple(capsys.readouterr())
    if layout != "hardlink":
        triggered = "Triggered job: name-daily-report (daily-report)\n"
        assert (out, crons.trigger_run.call_count) == ((triggered, ""), 1)
        return
    refusal = "Error: HTTP 422: another stored job's id differs from this one only in letter case, "
    refusal += "so both would write one run-history file; rename one of them to run it"
    assert (exited.value.code, out) == (1, ("", refusal + "\n"))
    crons.trigger_run.assert_not_called()


@pytest.mark.parametrize(
    ("value", "matches"),
    [
        ("cron:abc12345", True),
        ("cron:abc12345:run1", True),
        ("cron:ooo-forecast-stage", False),
        ("cron:legacy_job_1", False),
    ],
)
def test_cron_session_grammar_is_unchanged(value, matches):
    """The caller-session check that gates send_message routing keeps main's grammar."""
    assert bool(CRON_SESSION_RE.fullmatch(value)) is matches
