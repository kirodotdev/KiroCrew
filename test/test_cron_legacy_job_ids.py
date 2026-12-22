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
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from loopback_servers import LoopbackHTTPServer

from kiro_crew import cron_trigger
from kiro_crew.cron import CronService
from kiro_crew.cron_history import CronHistoryStore
from kiro_crew.cron_service.schedule import compute_next_run_ts
from kiro_crew.cron_service.store_location import store_path
from kiro_crew.cron_trigger import trigger_cron_job
from kiro_crew.dashboard.handlers.cron import api_cron_run
from kiro_crew.validation_parts import input_bounds
from kiro_crew.validation_parts.cron_schemas import MCP_CRON_SCHEMAS
from kiro_crew.validation_parts.field_engine import ValidationError, validate_tool_args
from kiro_crew.validation_parts.input_bounds import _JOB_ID_RE, CRON_SESSION_RE

LEGACY_IDS = ("ooo-forecast-stage", "legacy_job_1")
_SECRET = "legacy-id-secret"
# The other fields each tool needs to pass its schema.
_EXTRA_ARGS = {"cron_secret_request": {"withdraw": True}}
# Every tool with a job_id but cron_remove, which keeps the hex grammar.
_HAS_JOB_ID = {n for n, t in MCP_CRON_SCHEMAS.items() if any(f.name == "job_id" for f in t.fields)}
_JOB_ID_TOOLS = tuple(sorted(_HAS_JOB_ID - {"cron_remove"}))
UNSAFE_IDS = (
    *"../evil a/b a\\b a..b a.b job:1 jöb _index -x NUL con Com1 com1 ABC12345 Daily-Report".split(),
    *("job\x00", "job 1", "job\n", "\tjob", "a" * 65),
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
    _RunHandler.seen, _RunHandler.known = [], frozenset()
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


def test_carried_over_ids_are_listed_and_scheduled(tmp_path):
    svc = _store_with_legacy_ids(tmp_path)
    jobs = {j.id: j for j in svc.list_jobs(include_disabled=True)}
    for legacy in LEGACY_IDS:
        assert jobs[legacy].enabled and compute_next_run_ts(jobs[legacy]) is not None


@pytest.mark.parametrize(
    ("job_id", "known"),
    [(i, True) for i in (*LEGACY_IDS, "abc12345")]
    + [(i, False) for i in ("ab", "abc123456", "a" * 17, "not-there_9", "com10", "nul1")],
)
def test_hand_trigger_reaches_the_run_route(run_route, job_id, known):
    """A known safe id runs; an unknown one gets not-found, never a format error."""
    port, cfg = run_route
    _RunHandler.known = frozenset({job_id} if known else ())
    told = f"Triggered job: name-{job_id} ({job_id})" if known else f"Job not found: {job_id}"
    assert trigger_cron_job(job_id, port, cfg / ".local_secret") == (known, told)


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
    remove = next(s for s in MCP_CRON_SCHEMAS["cron_remove"].fields if s.name == "job_id")
    assert (remove.pattern, remove.max_len) == (input_bounds._REMOVE_JOB_ID_RE, 16)
    cleaned = validate_tool_args({"ids": list(LEGACY_IDS)}, MCP_CRON_SCHEMAS["cron_list"])
    assert cleaned["ids"] == list(LEGACY_IDS)
    with pytest.raises(ValidationError):
        validate_tool_args({"ids": ["../evil"]}, MCP_CRON_SCHEMAS["cron_list"])


@pytest.mark.parametrize("tool", _JOB_ID_TOOLS)
@pytest.mark.parametrize("job_id", [*LEGACY_IDS, "abc12345", "daily-report_2", "a" * 64])
def test_tool_schemas_take_any_safe_id(tool, job_id):
    args = {"job_id": job_id, **_EXTRA_ARGS.get(tool, {})}
    assert validate_tool_args(args, MCP_CRON_SCHEMAS[tool])["job_id"] == job_id


# The schema engine strips edge whitespace and control characters, so these reach the tool as "job".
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


def test_mcp_tools_drive_a_carried_over_job(run_route, monkeypatch):
    port, cfg = run_route
    monkeypatch.setenv("KIROCREW_HOME", str(cfg))
    from kiro_crew import mcp_cron

    svc = _store_with_legacy_ids(cfg)
    hex_id = next(j.id for j in svc.list_jobs(include_disabled=True) if j.id not in LEGACY_IDS)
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
        assert f"Removed job: {hex_id}" == call("cron_remove", {"job_id": hex_id})
    left = CronService(base_dir=cfg).list_jobs(include_disabled=True)
    assert {j.id for j in left} == set(LEGACY_IDS)


def test_mcp_remove_refuses_a_carried_over_id_and_keeps_its_twins_history(tmp_path, monkeypatch):
    """Removal deletes ``<id>.jsonl`` by name, and case twins share it on some disks."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    from kiro_crew import mcp_cron

    svc = CronService(base_dir=tmp_path)
    svc.add_job(name="j", message="go", every_secs=120, session_key="dashboard:conftest-slot")
    store = store_path(tmp_path)
    doc = json.loads(store.read_text(encoding="utf-8"))
    doc["jobs"][0]["id"] = "daily-report"
    store.write_text(json.dumps(doc), encoding="utf-8")
    job_path = CronService(base_dir=tmp_path)._history._job_path
    kept = [job_path("daily-report"), job_path("Daily-Report")]
    for path in kept:
        path.write_text('{"job_id": "x"}\n', encoding="utf-8")
    with patch.object(mcp_cron, "config_dir", return_value=tmp_path):
        answer = mcp_cron._call_tool_locally("cron_remove", {"job_id": "daily-report"})
    assert answer == "Error: job_id: invalid format"
    assert all(path.exists() for path in kept)
    left = CronService(base_dir=tmp_path).list_jobs(include_disabled=True)
    assert [j.id for j in left] == ["daily-report"]


@pytest.mark.parametrize("job_id", ["ABC12345", "Daily-Report"])
def test_cli_trigger_refuses_capital_letters_before_any_request(run_route, capsys, job_id):
    from kiro_crew.cli_commands import _cron

    port, cfg = run_route
    with (
        patch("kiro_crew.cli_commands.config_dir", return_value=cfg),
        patch("kiro_crew.cli_commands.resolve_client_port_ex", lambda _cli: (port, True)),
        pytest.raises(SystemExit),
    ):
        _cron(argparse.Namespace(cron_action="trigger", job_id=job_id))
    assert f"Invalid job ID format: {job_id}" in "".join(capsys.readouterr())
    assert _RunHandler.seen == []


_SAYS = {
    "case_twin": "a stored job or run-history file has an id that differs from this one only in "
    "letter case, so this job cannot be run by hand",
    "history_unreadable": "the run history folder could not be read, so this job cannot run by hand",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "leftover", "asked", "refusal", "twin"),
    [
        (("daily-report", "Daily-Report"), None, "daily-report", "case_twin", 422),  # no history
        (
            ("Daily-Report",),
            "Daily-Report",
            "daily-report",
            "case_twin",
            200,
        ),  # not stored, twin is
        (("daily-report",), "Daily-Report", "daily-report", "case_twin", 422),  # a removed twin's
        (("daily-report",), None, "daily-report", None, 422),  # a lone carried-over id runs
        (("abc123", "ABC123"), None, "abc123", None, 404),  # main's grammar keeps main's behaviour
        ((), "AB", "ab", "case_twin", 404),  # hex, but too short for main's trigger
        (("daily-report",), "/", "daily-report", "history_unreadable", 422),  # folder unlistable
    ],
)
async def test_run_route_refuses_a_carried_over_id_with_a_case_twin(
    tmp_path, capsys, stored, leftover, asked, refusal, twin
):
    """A carried-over id is refused whenever a stored job or leftover history differs only in case."""
    from kiro_crew.cli_commands import _cron

    store = CronHistoryStore(base_dir=tmp_path / "history")
    if leftover == "/":  # a file where the folder should be: listing it raises an OSError
        store._dir.rmdir()
        store._dir.write_text("")
    elif leftover:
        store._job_path(leftover).write_text('{"started_at": 1e9}\n')
    jobs = {i: SimpleNamespace(id=i, name=f"name-{i}") for i in stored}
    crons = MagicMock(spec=CronService, get_history=lambda: store)
    crons.get_job_async = AsyncMock(side_effect=jobs.get)
    crons.list_jobs.return_value = list(jobs.values())
    app = web.Application()
    app["state"] = MagicMock(crons=crons)
    app.router.add_post("/api/crons/{job_id}/run", api_cron_run)
    (tmp_path / ".local_secret").write_text(_SECRET)
    async with TestServer(app) as server:
        with (
            patch("kiro_crew.cli_commands.config_dir", return_value=tmp_path),
            patch("kiro_crew.cli_commands.resolve_client_port_ex", lambda _c: (server.port, True)),
            pytest.raises(SystemExit) if refusal else nullcontext() as exited,
        ):
            await asyncio.to_thread(_cron, argparse.Namespace(cron_action="trigger", job_id=asked))
        ran = crons.trigger_run.call_count
        async with ClientSession() as http:  # the twin's own spelling, which the CLI refuses
            async with http.post(server.make_url("/api/crons/Daily-Report/run")) as reply:
                answer = (reply.status, await reply.json())
    out = "".join(capsys.readouterr())
    ok = f"Triggered job: name-{asked} ({asked})\n"
    told = (1, f"Error: HTTP 422: {_SAYS[refusal]}\n", 0) if refusal else (0, ok, 1)
    assert (exited.value.code if refusal else 0, out, ran) == told
    code = refusal or "case_twin"
    assert answer[0] == twin and (twin != 422 or answer[1] == {"error": _SAYS[code], "code": code})


def test_cron_session_grammar_is_unchanged():
    """The caller-session check that gates send_message routing keeps main's grammar."""
    assert all(CRON_SESSION_RE.fullmatch(v) for v in ("cron:abc12345", "cron:abc12345:run1"))
    assert not any(CRON_SESSION_RE.fullmatch(f"cron:{legacy}") for legacy in LEGACY_IDS)
