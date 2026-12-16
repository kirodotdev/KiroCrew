"""The cron tools say so when the job store cannot be read, not that there are no jobs.

An unreadable ``crons.json`` loads as an EMPTY job list and latches the service's
``_load_failed``. ``cron_list`` then answered "No cron jobs.", ``cron_remove_all`` "No cron
jobs to remove." and every tool that takes a job id "job not found", while the jobs sat
untouched in the file. Only ``cron_add`` said why. Each test drives the real
``POST /api/crons/tools`` route against a real ``CronService`` on the test's data home;
only the transport attestation of the caller's session is stubbed, as
``test_cron_tool_chat_folder`` does. The last tests drive the three readers that do not
go through that route: the tools run in-process when no gateway answers, the chat
``cron list`` command and ``kirocrew cron list``.
"""

from __future__ import annotations

import argparse
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew import cli_commands, mcp_cron, mcp_cron_tool_list, mcp_shared, member_memory_auth
from kiro_crew.config.loader import config_dir
from kiro_crew.cron import CronService
from kiro_crew.dashboard.handlers import cron
from kiro_crew.messaging.commands import cron_command_reply

pytestmark = pytest.mark.asyncio

_KEY = "dashboard:alice"
_JOB = {"name": "brief", "message": "Write the brief.", "every": 3600}
#: Files the loader cannot read a job list from: not JSON, not an object, no jobs
#: list, not UTF-8.
_UNREADABLE = [b"{ not json", b"[]", b'{"jobs": null}', b'{"jobs": ["\xff"]}']


@pytest.fixture
def state(tmp_path, monkeypatch: pytest.MonkeyPatch):
    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    built = _make_state(tmp_path / "log")
    built.crons = CronService(base_dir=config_dir())
    return built


async def _tool(  # type: ignore[no-untyped-def]
    state, name: str, arguments: dict[str, Any], key: str = _KEY
) -> str:
    @web.middleware
    async def _internal(request: web.Request, handler):  # type: ignore[no-untyped-def]
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = state
    app.router.add_post("/api/crons/tools", cron.api_cron_tools)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/crons/tools",
            json={"name": name, "arguments": arguments},
            headers={"X-Session-Key": key},
        )
        assert resp.status == 200, await resp.text()
        return str((await resp.json())["result"])


async def _add_job(state) -> str:  # type: ignore[no-untyped-def]
    added = await _tool(state, "cron_add", _JOB)
    assert added.startswith("Added job: "), added
    return added.split("Added job: ", 1)[1].split(" ", 1)[0]


def _store_path():  # type: ignore[no-untyped-def]
    return CronService(base_dir=config_dir())._path


def _is_unreadable_refusal(reply: str) -> bool:
    return (
        reply.startswith("Error: ") and "could not read" in reply and "Move the unreadable" in reply
    )


#: Each tool's schema, from the tool list itself, so a tool added later is driven too.
#: ``cron_add`` and ``cron_update`` need real arguments and have their own tests below.
_SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in mcp_cron_tool_list._list_tools()}
_OWN_TESTS = {"cron_add", "cron_update"}
assert _OWN_TESTS <= set(_SCHEMAS) and set(_SCHEMAS) - _OWN_TESTS


def _arguments(tool: str, job_id: str) -> dict[str, Any]:
    properties = _SCHEMAS[tool].get("properties", {})
    arguments: dict[str, Any] = {"job_id": job_id} if "job_id" in properties else {}
    if "withdraw" in properties:
        # cron_secret_request's one call that names nothing but the job.
        arguments["withdraw"] = True
    return arguments


@pytest.mark.parametrize("garbage", _UNREADABLE)
@pytest.mark.parametrize("tool", sorted(set(_SCHEMAS) - _OWN_TESTS))
async def test_an_unreadable_store_is_reported_not_read_as_no_jobs(
    state, tool: str, garbage: bytes
) -> None:
    job_id = await _add_job(state)
    path = _store_path()
    original = path.read_bytes()
    path.write_bytes(garbage)

    reply = await _tool(state, tool, _arguments(tool, job_id))

    assert _is_unreadable_refusal(reply), reply
    # The job is still in the file: what the reply must not deny.
    path.write_bytes(original)
    assert job_id in await _tool(state, "cron_list", {})


async def test_cron_update_names_the_unreadable_store_not_a_missing_job(state) -> None:
    job_id = await _add_job(state)
    path = _store_path()
    original = path.read_bytes()
    path.write_bytes(b"{ not json")

    reply = await _tool(state, "cron_update", {"job_id": job_id, "name": "renamed"})

    assert _is_unreadable_refusal(reply), reply
    path.write_bytes(original)
    assert "brief" in await _tool(state, "cron_list", {})


async def test_cron_add_still_refuses_an_unreadable_store(state) -> None:
    """Control: the one tool that already said why."""
    await _add_job(state)
    _store_path().write_bytes(b"{ not json")

    reply = await _tool(state, "cron_add", {**_JOB, "name": "second"})

    assert _is_unreadable_refusal(reply), reply


async def test_the_refusal_is_audited_as_one_failed_tool_call(
    state, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = await _add_job(state)
    _store_path().write_bytes(b"{ not json")
    rows: list[dict[str, Any]] = []

    class _Recorder:
        def log_tool_invocation(self, **fields: Any) -> None:
            rows.append(fields)

    monkeypatch.setattr(mcp_shared, "sel", _Recorder)

    reply = await _tool(state, "cron_pause", {"job_id": job_id})

    assert _is_unreadable_refusal(reply), reply
    assert [(r["tool_name"], r["outcome"], r["session_key"]) for r in rows] == [
        ("cron_pause", "failed", _KEY)
    ]


async def test_a_channel_agent_s_cron_add_keeps_its_containment_denial(state) -> None:
    """Control: the store's health is not answered ahead of cron_add's containment."""
    await _add_job(state)
    _store_path().write_bytes(b"{ not json")

    reply = await _tool(state, "cron_add", _JOB, key="channel:C1:helper")

    assert reply.startswith("Error: cron_add is not available to channel agents"), reply


async def test_a_store_that_does_not_exist_is_honestly_empty(state) -> None:
    """Control: no file is not an unreadable file."""
    assert await _tool(state, "cron_list", {}) == "No cron jobs."
    assert await _tool(state, "cron_remove_all", {}) == "No cron jobs to remove."


async def test_the_tools_work_again_once_the_store_is_readable(state) -> None:
    job_id = await _add_job(state)
    path = _store_path()
    original = path.read_bytes()
    path.write_bytes(b"{ not json")
    assert _is_unreadable_refusal(await _tool(state, "cron_list", {}))

    path.write_bytes(original)

    assert job_id in await _tool(state, "cron_list", {})
    assert await _tool(state, "cron_pause", {"job_id": job_id}) == f"Paused job: {job_id}"


@pytest.mark.parametrize("tool", sorted(set(_SCHEMAS) - {"cron_add"}))
async def test_a_tool_run_in_process_names_the_unreadable_store(
    state, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """The attended ``kirocrew chat`` path: no gateway answered, so the tool runs here."""
    job_id = await _add_job(state)
    _store_path().write_bytes(b"{ not json")
    arguments = _arguments(tool, job_id)
    if tool == "cron_update":
        arguments["name"] = "renamed"
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "cli_chat")

    reply = mcp_cron._call_tool_locally(tool, arguments)

    assert _is_unreadable_refusal(reply), reply


async def test_the_chat_cron_list_command_names_the_unreadable_store(state) -> None:
    await _add_job(state)
    _store_path().write_bytes(b"{ not json")

    reply = await cron_command_reply("cron list", CronService(base_dir=config_dir()))

    assert reply is not None, reply
    assert "could not read" in reply and "Move the unreadable" in reply, reply


async def test_kirocrew_cron_list_names_the_unreadable_store(
    state, capsys: pytest.CaptureFixture[str]
) -> None:
    await _add_job(state)
    _store_path().write_bytes(b"{ not json")

    with pytest.raises(SystemExit) as exited:
        cli_commands._cron(argparse.Namespace(cron_action="list"))

    assert exited.value.code == 1
    assert _is_unreadable_refusal(capsys.readouterr().err.splitlines()[-1])


async def test_the_three_readers_answer_a_missing_store_as_empty(
    state, capsys: pytest.CaptureFixture[str]
) -> None:
    """Control: no file is not an unreadable file, outside the route too."""
    assert mcp_cron._call_tool_locally("cron_list", {}) == "No cron jobs."
    svc = CronService(base_dir=config_dir())
    assert await cron_command_reply("cron list", svc) == "No cron jobs scheduled."
    cli_commands._cron(argparse.Namespace(cron_action="list"))
    assert capsys.readouterr().out.splitlines()[-1] == "No cron jobs."
