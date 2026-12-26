"""The reported case: a key-only Crew on its own engine lists its models and shows credits.

A Shared Crew ran Kiro Crew's own engine (``agent.acp_backend`` kas,
``agent.kas_bundle`` on) with ``agent.kas_api_key_sign_in`` on, a ``KIRO_API_KEY``
set, no Kiro Crew sign-in stored and no machine mode. Chats worked on the key, and
the model picker showed only ``auto`` because ``GET /api/models`` answered 503
``kas_bundle_sign_in_required``, and credit usage showed no number.

Driven through the real pieces: the config file and ``.env`` in the data home, the
real sign-in store (empty), a real ``AcpRuntime`` spawn on the engine route
against a stub engine, the session driver's own catalog recording, the real
``GET /api/models`` and ``/api/sessions/usage`` handlers, and the usage module's
real transport. Only the installed engine and Kiro's two control-plane hosts are
stand-ins (a stub process and loopback servers).

A Shared Crew reaches the same two handlers as a personal one, so each answer is
read twice: as the machine owner and as a teammate.
"""

from __future__ import annotations

import json
import logging
import sys
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from kiro_control_plane_fake import control_plane

from kiro_crew.acp import kas_bundle as acp_kas_bundle
from kiro_crew.acp import session_handle as sh
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk import kas_model_catalog as catalog
from kiro_crew.config.paths import data_home, kiro_agents_dir
from kiro_crew.dashboard.handlers import agents, kiro_usage_api
from kiro_crew.dashboard.handlers import sessions as sessions_mod

#: Never a real key: a marker the assertions look for in every answer and log.
_FAKE_KEY = "FAKE-reported-case-key-0123456789"

#: The models the stub engine's ``model`` select lists for the key's seat.
_SEAT_MODELS = ["auto", "seat-model-a", "seat-model-b"]

#: A stub engine in the bundle's place. It answers ``initialize`` at once (an engine
#: that signs in with its own key asks its host for no credential), lists the
#: seat's models on ``session/new``, and writes down only WHETHER it was handed a
#: key and whether it would have had to ask for a credential.
_STUB_ENGINE = """
import json, os, sys

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n")
    sys.stdout.flush()

with open(os.environ["KIROCREW_TEST_ENGINE_CAPTURE"], "w") as fh:
    json.dump({"handed_a_key": bool(os.environ.get("KIRO_API_KEY"))}, fh)

OPTIONS = [
    {"value": m, "name": m.title(), "description": "",
     "_meta": {"kiro": {"rateMultiplier": 1}}}
    for m in json.loads(os.environ["KIROCREW_TEST_ENGINE_MODELS"])
]
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, mid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion"),
            "agentCapabilities": {"loadSession": True}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "sessionId": "reported-case-session",
            "modes": {"currentModeId": "default"},
            "configOptions": [{"id": "model", "type": "select", "currentValue": "auto",
                               "options": OPTIONS}]}})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid, "result": {}})
"""


@pytest.fixture(autouse=True)
def _cold_catalog(_floor_monkeypatch):
    """Every test starts with no recorded model list, and none reaches disk."""
    from kiro_crew import model_registry

    _floor_monkeypatch.setattr(catalog, "_recorded", None)
    _floor_monkeypatch.setattr(catalog, "_recorded_identity", "")
    _floor_monkeypatch.setattr(model_registry, "_CATALOG_RATES", {})
    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
    _floor_monkeypatch.setattr(model_registry, "persist_advertised_models", lambda: None)
    # The stub answers no MCP-init frame, so the drain would wait out its ceiling.
    _floor_monkeypatch.setattr(sh, "_MCP_DRAIN_NO_REPORT_CEILING", 0.0)
    # No credit reading either, and no "already warned" latch from another test.
    _floor_monkeypatch.setattr(sessions_mod, "_usage_cache", {})
    _floor_monkeypatch.setattr(sessions_mod, "_usage_cache_ts", 0.0)
    _floor_monkeypatch.setattr(sessions_mod, "_usage_cache_vault_fp", "")
    _floor_monkeypatch.setattr(sessions_mod, "_usage_fetching", False)
    _floor_monkeypatch.setattr(sessions_mod, "_vault_signin_marker", None)
    _floor_monkeypatch.setattr(kiro_usage_api, "_API_DEGRADED_WARNED", False)


@pytest.fixture
def key_only_crew(tmp_path, monkeypatch):
    """The reported setup, written where a real install keeps it."""
    home = data_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps(
            {"agent": {"acp_backend": "kas", "kas_bundle": True, "kas_api_key_sign_in": True}}
        ),
        encoding="utf-8",
    )
    # Only in the data home's ``.env``, where a Docker install keeps it.
    (home / ".env").write_text(f"KIRO_API_KEY={_FAKE_KEY}\n", encoding="utf-8")
    monkeypatch.delenv("KIRO_API_KEY", raising=False)

    engine = tmp_path / "engine"
    engine.mkdir()
    script = engine / "stub_engine.py"
    script.write_text(_STUB_ENGINE, encoding="utf-8")
    node = engine / "node"
    node.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}"\n', encoding="utf-8")
    node.chmod(0o755)
    bundle = SimpleNamespace(
        version="0.66.117",
        node_version="22",
        node_bin=node,
        acp_server=engine / "acp-server.js",
        root=engine,
    )
    monkeypatch.setattr(acp_kas_bundle, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(acp_kas_bundle, "engine_roots", lambda: [engine])
    monkeypatch.setattr(kas_harness, "ensure_engine_bundle_cache", lambda argv, **_kw: None)
    capture = tmp_path / "engine-capture.json"
    monkeypatch.setenv("KIROCREW_TEST_ENGINE_CAPTURE", str(capture))
    monkeypatch.setenv("KIROCREW_TEST_ENGINE_MODELS", json.dumps(_SEAT_MODELS))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro-home"))
    # The one agent spec ``session/new`` projects onto the engine; an ephemeral
    # instance never writes the shared agent home itself.
    agents_dir = kiro_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "kirocrew.json").write_text(
        json.dumps(
            {
                "name": "kirocrew",
                "description": "reported-case stub",
                "prompt": "You are a test agent.",
                "tools": [],
                "allowedTools": [],
            }
        ),
        encoding="utf-8",
    )
    return SimpleNamespace(home=home, capture=capture, work_dir=tmp_path / "ws")


def _request(method: str, path: str, *, user: str) -> web.Request:
    """A dashboard request from *user*: the machine owner, or a Shared Crew teammate."""
    app = web.Application()
    app["state"] = SimpleNamespace(_background_tasks=set())
    request = make_mocked_request(method, path, app=app)
    request["user"] = user
    return request


#: The machine owner's dashboard, and a teammate the Kiro relay admitted to a team Crew.
_OWNER, _TEAMMATE = "local-app", "relay:teammate-1"


async def _models(user: str) -> tuple[int, str]:
    resp = await agents.api_models(_request("GET", "/api/models", user=user))
    return resp.status, resp.body.decode()


async def _usage(user: str) -> tuple[int, str]:
    resp = await sessions_mod.api_sessions_usage(_request("GET", "/api/sessions/usage", user=user))
    return resp.status, resp.body.decode()


@pytest.mark.skipif(sys.platform == "win32", reason="the stub engine launcher is a POSIX script")
@pytest.mark.asyncio
async def test_the_reported_case_key_only_shared_crew(key_only_crew, caplog, monkeypatch):
    # 1. A chat session starts with the engine signed in on the key.
    runtime = AcpRuntime(
        work_dir=key_only_crew.work_dir, sandbox_mode="off", acp_backend=ACP_BACKEND_KAS
    )
    with caplog.at_level(logging.DEBUG):
        try:
            await runtime.spawn()
            assert runtime._kas_engine_bundle is True
            assert runtime._kas_host_auth is False  # Crew answers no credential call
            assert json.loads(key_only_crew.capture.read_text()) == {"handed_a_key": True}
            handle = await runtime.create_session(cwd=key_only_crew.work_dir)
            assert handle is not None
        finally:
            await runtime.kill()

        answers = {user: await _models(user) for user in (_OWNER, _TEAMMATE)}

        # The key's seat has 120.5 of 1000 credits used, as Kiro's own host answers.
        with control_plane() as us, control_plane() as eu:
            hosts = {"us-east-1": us.url, "eu-central-1": eu.url, "eu-west-1": eu.url}
            monkeypatch.setattr(kiro_usage_api, "_USAGE_ENDPOINTS", hosts)
            refresh = _request("POST", "/api/sessions/usage/refresh", user=_OWNER)
            await sessions_mod.api_sessions_usage_refresh(refresh)
        credits = {user: await _usage(user) for user in (_OWNER, _TEAMMATE)}

    # Every point is judged before any fails, so one run names each broken answer.
    broken: list[str] = []
    # 2. Once that session recorded its model select, the picker lists the seat's
    # models: not ``auto`` alone and not 503 ``kas_bundle_sign_in_required``.
    for user, (status, body) in answers.items():
        if status != 200 or [row["model_name"] for row in json.loads(body)] != _SEAT_MODELS:
            broken.append(f"2. GET /api/models as {user} -> {status} {body}")
    # 3. Credit usage publishes a number for the key's seat.
    for user, (status, body) in credits.items():
        usage = json.loads(body).get("usage", {})
        if status != 200 or (usage.get("credits_used"), usage.get("credits_plan")) != (
            120.5,
            1000.0,
        ):
            broken.append(f"3. GET /api/sessions/usage as {user} -> {status} {body}")
    assert not broken, "\n".join(broken)

    # The key went to the one Kiro host that knew it, as a key, and nowhere else.
    (sent,) = us.requests
    assert sent["headers"]["tokentype"] == "API_KEY"
    assert sent["headers"]["authorization"] == f"Bearer {_FAKE_KEY}"
    assert eu.requests == []

    # A teammate gets what the owner gets, and nothing made from the key.
    from kiro_crew.agent_sdk import engine_sign_in

    signin = engine_sign_in.engine_sign_in()
    assert signin.kind == engine_sign_in.API_KEY
    assert answers[_OWNER] == answers[_TEAMMATE] and credits[_OWNER] == credits[_TEAMMATE]
    for _status, body in (*answers.values(), *credits.values()):
        assert _FAKE_KEY not in body
        assert signin.identity not in body and engine_sign_in.API_KEY_IDENTITY_PREFIX not in body
    assert _FAKE_KEY not in caplog.text
