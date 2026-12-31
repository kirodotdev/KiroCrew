"""The scenario pieces of the real-engine lane, without the engine.

``test_kas_real_engine.py`` runs scenarios c (a stdio server's ``env``) and d (a
session load) against the real engine. These checks pin the parts it relies on --
the fake's scripted tool calls, the stdio server, the byte search -- so a red there
is the engine's, not the harness's.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from kiro_crew.loopback_http import loopback_urlopen
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

KAS_REAL = Path(__file__).resolve().parent / "kas_real"
sys.path.insert(0, str(KAS_REAL))

import fake_service  # noqa: E402
import scenario_env  # noqa: E402

TOOL_ID = f"tool::{scenario_env.SERVER}::{scenario_env.TOOL}"


def _request(*texts: str) -> dict:
    """A prompt request body that carries *texts* and the env tool in its catalogue."""
    return {
        "conversationState": {
            "history": [{"text": text} for text in texts],
            "catalogue": [TOOL_ID],
        }
    }


def _tool_use(events) -> tuple[str, dict]:
    first = events[0][1]
    return first["name"], json.loads(first["input"])


def test_the_responder_loads_the_tool_then_calls_it_then_ends():
    assert scenario_env.responder(_request("some other prompt")) is None

    name, args = _tool_use(scenario_env.responder(_request(scenario_env.PROMPT)))
    assert (name, args) == ("load_resource", {"id": TOOL_ID})

    loaded = _request(scenario_env.PROMPT, scenario_env.LOAD_ID)
    name, args = _tool_use(scenario_env.responder(loaded))
    assert (name, args) == ("tool_call", {"tool_id": TOOL_ID, "arguments": {}})

    called = _request(scenario_env.PROMPT, scenario_env.LOAD_ID, scenario_env.CALL_ID)
    events = scenario_env.responder(called)
    assert events[0] == ("assistantResponseEvent", {"content": scenario_env.REPLY})
    assert events[-1] == ("metadataEvent", {"stopReason": "END_TURN"})


def test_the_responder_ends_the_turn_when_the_catalogue_has_no_env_tool():
    body = {"conversationState": {"history": [{"text": scenario_env.PROMPT}]}}
    events = scenario_env.responder(body)
    assert events[0][1]["content"] == "no env tool in the catalogue"


def test_the_config_is_written_under_kiro_home_settings_with_the_value(tmp_path):
    value = scenario_env.new_value()
    (path,) = scenario_env.write_config(tmp_path / "kiro", tmp_path / "logs", value)
    assert path == tmp_path / "kiro" / "settings" / "mcp.json"
    server = json.loads(path.read_text(encoding="utf-8"))["mcpServers"][scenario_env.SERVER]
    assert server["env"] == {"E2E_VAL": value}
    assert scenario_env.new_value() != value


def test_the_findings_name_every_place_the_raw_value_reached(tmp_path):
    value = scenario_env.new_value()
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    session = tmp_path / "kiro" / "sessions" / "one"
    session.mkdir(parents=True)
    (session / "messages.jsonl").write_text(scenario_env.PROMPT, encoding="utf-8")
    scenario_env.write_config(tmp_path / "kiro", tmp_path / "logs", value)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "calls.jsonl").write_text(value, encoding="utf-8")
    calls = [
        {
            "operation": "GenerateAssistantResponse",
            "body": _request(scenario_env.PROMPT, scenario_env.CALL_ID, f"sha256={digest}"),
        }
    ]
    clean = scenario_env.findings(value, calls, tmp_path)
    assert clean == {
        "env_tool_in_catalogue": True,
        "env_tool_called": True,
        "env_hash_in_history": True,
        "env_raw_value_holders": ["kiro/settings/mcp.json"],
        "env_raw_value_files": [],
        "env_search_saw_session": True,
        "env_raw_value_in_requests": False,
    }

    (session / "leak.bin").write_bytes(b"\x00" + value.encode("utf-8"))
    (tmp_path / "home" / ".cache").mkdir(parents=True)
    (tmp_path / "home" / ".cache" / "elsewhere.log").write_text(value, encoding="utf-8")
    second_home = tmp_path / "home" / ".kiro" / "crew" / "kas-mcp-launch"
    second_home.mkdir(parents=True)
    (second_home / "copy.json").write_text(value, encoding="utf-8")
    (tmp_path / "kiro" / "agents" / "sub").mkdir(parents=True)
    (tmp_path / "kiro" / "agents" / "sub" / "x.json").write_text(value, encoding="utf-8")
    leaked = scenario_env.findings(value, calls, tmp_path)
    assert leaked["env_raw_value_files"] == [
        "home/.cache/elsewhere.log",
        "home/.kiro/crew/kas-mcp-launch/copy.json",
        "kiro/agents/sub/x.json",
        "kiro/sessions/one/leak.bin",
    ]
    assert not leaked["env_raw_value_in_requests"]
    calls.append({"operation": "SendTelemetryEvent", "path": "/", "body": {"note": value}})
    assert scenario_env.findings(value, calls, tmp_path)["env_raw_value_in_requests"]


def test_the_fake_flags_a_request_that_carries_the_value_in_a_header(tmp_path):
    value = scenario_env.new_value()
    service = fake_service.FakeService(tmp_path, turns=[], watch=value.encode("utf-8"))
    url = service.start()
    try:
        for header in ("x-plain", value):
            request = urllib.request.Request(
                url + "/",
                data=b"{}",
                headers={"x-amz-target": "Svc.ListAvailableModels", "x-note": header},
                method="POST",
            )
            with loopback_urlopen(request, timeout=FALLBACK_TIMEOUT_SECS) as response:
                response.read()
    finally:
        service.stop()
    assert [call["carries_watch"] for call in service.calls] == [False, True]
    assert value not in json.dumps(service.calls)
    assert scenario_env.findings(value, service.calls, tmp_path / "none")[
        "env_raw_value_in_requests"
    ]


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes")
def test_a_file_the_search_cannot_read_fails_the_search(tmp_path):
    (tmp_path / "locked.log").write_text("x", encoding="utf-8")
    (tmp_path / "locked.log").chmod(0)
    try:
        with pytest.raises(RuntimeError, match="cannot read locked.log"):
            scenario_env.findings(scenario_env.new_value(), [], tmp_path)
    finally:
        (tmp_path / "locked.log").chmod(0o600)


def test_the_search_says_so_when_it_never_reached_a_session_store(tmp_path):
    value = scenario_env.new_value()
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "messages.jsonl").write_text(scenario_env.PROMPT, encoding="utf-8")
    assert not scenario_env.findings(value, [], tmp_path)["env_search_saw_session"]


def test_an_earlier_turn_counts_only_when_every_call_of_the_turn_carries_it():
    first, reply = "turn one words", "turn one reply"
    full = {"operation": "GenerateAssistantResponse", "body": _request(first, reply)}
    full["body"]["conversationState"]["history"].append({"text": scenario_env.PROMPT})
    bare = {"operation": "GenerateAssistantResponse", "body": _request(scenario_env.PROMPT)}
    other = {"operation": "GenerateAssistantResponse", "body": _request("unrelated")}
    assert scenario_env.earlier_turn_comes_back([other, full], first, reply)
    assert not scenario_env.earlier_turn_comes_back([full, bare], first, reply)
    assert not scenario_env.earlier_turn_comes_back([other], first, reply)


@pytest.mark.xdist_group("kas-real-offline-children")
def test_the_stdio_server_answers_with_the_hash_and_never_logs_the_value(tmp_path):
    value = scenario_env.new_value()
    lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "e2e_env_hash"}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": TOOL_ID}},
    ]
    completed = subprocess.run(
        [sys.executable, str(KAS_REAL / "env_mcp.py"), scenario_env.SERVER, str(tmp_path)],
        input="".join(json.dumps(line) + "\n" for line in lines),
        env={**os.environ, "E2E_VAL": value},
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    answers = {r["id"]: r for r in map(json.loads, completed.stdout.splitlines())}
    assert "error" in answers.pop(4), "a call by any other name must not get the hash"
    replies = {mid: r["result"] for mid, r in answers.items()}
    assert sorted(replies) == [1, 2, 3]
    assert [tool["name"] for tool in replies[2]["tools"]] == [scenario_env.TOOL]
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    assert replies[3]["content"][0]["text"] == f"sha256={digest}"
    log = (tmp_path / f"{scenario_env.SERVER}.jsonl").read_text(encoding="utf-8")
    assert '"tools/list"' in log
    assert log.count('"ev": "listed"') == 1
    assert value not in log and value not in completed.stdout
