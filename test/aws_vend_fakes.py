"""Fakes shared by the ``aws_vend`` tests: no AWS call, no credential, no real data home.

* :func:`temp_data_home` -- an autouse-able fixture: a data home under ``tmp_path``
  and an empty hand-out state, before and after.
* :class:`FakeAws` -- stands in for ``cloud.aws.run_aws``, the one ``aws`` chokepoint.
  It answers the identity read and the credential read from made-up values and
  records every call.
* :class:`FakeClock` -- stands in for the clock the hand-out state expires by.

Every made-up value is plain words, never shaped like a key.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.aws_vend import ACCESS_SERVER, ACCESS_TOOL, state

ACCOUNT = "000000000000"
OTHER_ACCOUNT = "111111111111"
ROLE = "MadeUpRole"
#: Made-up credential text. Deliberately not key-shaped.
KEY_ID = "made-up-key-id-for-tests"
SECRET = "made-up-secret-value-for-tests"
SESSION = "made-up-session-value-for-tests"
EXPIRES = "2099-01-01T00:00:00+00:00"
SECRET_TEXTS = (KEY_ID, SECRET, SESSION)


def role_arn(account: str = ACCOUNT, role: str = ROLE, partition: str = "aws") -> str:
    return f"arn:{partition}:sts::{account}:assumed-role/{role}/made-up-session"


class FakeAws:
    """A stand-in for ``run_aws``: ``(args, profile, region, **kw) -> (rc, out, err)``."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], str]] = []
        #: profile name -> ``(account, arn)``; a missing profile does not resolve.
        self.identities: dict[str, tuple[str, str]] = {"": (ACCOUNT, role_arn())}
        self.regions: dict[str, str] = {}
        self.expiration: str | None = EXPIRES
        self.identity_error = "The config profile (made-up) could not be found"
        self.export_rc = 0
        self.export_err = ""

    def __call__(self, args: list[str], profile: str = "", region: str = "", **kwargs: Any):
        self.calls.append((tuple(args), profile))
        if args[:2] == ["sts", "get-caller-identity"]:
            found = self.identities.get(profile)
            if found is None:
                return 255, "", self.identity_error
            return 0, json.dumps({"Account": found[0], "Arn": found[1], "UserId": "made-up"}), ""
        if args == ["configure", "get", "region"]:
            return (0, self.regions[profile], "") if profile in self.regions else (1, "", "")
        if args[:2] == ["configure", "export-credentials"]:
            if self.export_rc:
                return self.export_rc, "", self.export_err
            answer = {
                "Version": 1,
                "AccessKeyId": KEY_ID,
                "SecretAccessKey": SECRET,
                "SessionToken": SESSION,
            }
            if self.expiration is not None:
                answer["Expiration"] = self.expiration
            return 0, json.dumps(answer), ""
        raise AssertionError(f"unexpected aws call: {args}")

    def count(self, *prefix: str) -> int:
        return sum(1 for args, _ in self.calls if args[: len(prefix)] == prefix)


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(name="temp_data_home")
def temp_data_home_fixture(monkeypatch, tmp_path):
    """A data home of this test's own, and an empty hand-out state around it."""
    home = tmp_path / "kc-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    state.reset()
    yield home
    state.reset()


@pytest.fixture(name="fake_aws")
def fake_aws_fixture(monkeypatch) -> FakeAws:
    """The ``aws`` chokepoint replaced by :class:`FakeAws`, for both of its readers."""
    from kiro_crew import aws_consent
    from kiro_crew.cloud import aws as cloud_aws

    fake = FakeAws()
    monkeypatch.setattr(cloud_aws, "run_aws", fake)
    monkeypatch.setattr(cloud_aws, "_in_agent_session", lambda: False)
    monkeypatch.setattr(aws_consent, "_aws_cli_resolvable", lambda: True)
    return fake


@pytest.fixture(name="fake_clock")
def fake_clock_fixture(monkeypatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(state, "_now", clock)
    return clock


def access_event(
    *,
    profile: str | None = None,
    task: str = "list the made-up buckets",
    call_id: str = "call-1",
    trusted: bool = True,
    args_trusted: bool = True,
    request_id: str = "req-1",
) -> SimpleNamespace:
    """A permission request for the access tool, as the transports build one."""
    args: dict[str, str] = {"task": task}
    if profile is not None:
        args["profile"] = profile
    return SimpleNamespace(
        kind="permission_request",
        request_id=request_id,
        tool_call_id=call_id,
        title=f"@{ACCESS_SERVER}/{ACCESS_TOOL}",
        tool_kind="other",
        tool_input=json.dumps(args),
        mcp_server_name=ACCESS_SERVER if trusted else "",
        tool_name=ACCESS_TOOL if trusted else "",
        mcp_identity_trusted=trusted,
        raw_tool_params=args if args_trusted else None,
        raw_params_trusted=args_trusted,
    )


def _wire_caches() -> dict[str, Any]:
    """The caller-owned parser caches, as the frame replay harness builds them."""
    return {
        "tool_input_cache": {},
        "shell_cache": {},
        "raw_params_cache": {},
        "mcp_server_name_cache": {},
        "tool_name_cache": {},
        "tool_input_redacted_cache": {},
        "cache_scope": "aws-vend-test",
    }


def _kas_frames(args: dict[str, str], call_id: str, server: str, tool: str) -> tuple[dict, dict]:
    """The KAS shape, after ``kas/mcp-live-apply-live.jsonl`` (recorded live)."""
    call = {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": f"@{server}/{tool}",
        "kind": "other",
        "status": "pending",
        "rawInput": {"tool_id": f"{server}::{tool}", "arguments": args},
        "_meta": {"kiro": {"serverName": server, "toolOrigin": "default"}},
    }
    permission = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "session/request_permission",
        "params": {
            "sessionId": "aws-vend-test",
            "toolCall": {"toolCallId": call_id, "status": "pending", "title": f"@{server}/{tool}"},
            "options": [
                {"optionId": "accept", "name": "Allow", "kind": "allow_once"},
                {"optionId": "always-accept", "name": "Always allow", "kind": "allow_always"},
                {"optionId": "reject", "name": "Deny", "kind": "reject_once"},
            ],
            "_meta": {
                "kiro": {
                    "toolId": f"mcp_{server.replace('-', '_')}_{tool}",
                    "agentManagesTrust": True,
                    "consent": {
                        "capability": "mcp",
                        "resource": f"{server}/{tool}",
                        "askType": "explicit",
                        "workspaceRoot": "/work",
                    },
                    "consentRound": 1,
                    "mcpTool": {
                        "version": 1,
                        "identity": {"serverName": server, "toolName": tool},
                    },
                }
            },
        },
    }
    return call, permission


def _kiro_cli_frames(
    args: dict[str, str], call_id: str, server: str, tool: str
) -> tuple[dict, dict]:
    """The kiro-cli shape, after ``kiro/saved-spec-live.jsonl`` and ``kiro/session.jsonl``."""
    raw = {"__tool_use_purpose": "made-up purpose", **args}
    call = {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": f"Running: @{server}/{tool}",
        "rawInput": raw,
        "_meta": {"kiro": {"toolName": tool, "mcpServerName": server}},
    }
    permission = {
        "jsonrpc": "2.0",
        "id": "aws-vend-request-1",
        "method": "session/request_permission",
        "params": {
            "sessionId": "aws-vend-test",
            "toolCall": {
                "toolCallId": call_id,
                "title": f"Running: @{server}/{tool}",
                "rawInput": raw,
            },
            "options": [
                {"optionId": "allow_once", "name": "Yes", "kind": "allow_once"},
                {"optionId": "reject_once", "name": "No", "kind": "reject_once"},
            ],
        },
    }
    return call, permission


WIRE_SHAPES = {"kas": _kas_frames, "kiro-cli": _kiro_cli_frames}


def event_from_wire(
    shape: str = "kas",
    *,
    profile: str | None = None,
    task: str = "list the made-up buckets",
    call_id: str = "call-1",
    with_tool_call_frame: bool = True,
    server: str = ACCESS_SERVER,
    tool: str = ACCESS_TOOL,
    with_options: bool = False,
) -> Any:
    """The permission event the real parsers make of made-up frames for the access tool.

    Without the ``tool_call`` frame the request still names the tool in its title
    and payload, and nothing about it is trusted.
    """
    from kiro_crew.acp._dispatch import build_permission_event, parse_session_update
    from kiro_crew.acp.types import JsonRpcMessage

    args: dict[str, str] = {"task": task}
    if profile is not None:
        args["profile"] = profile
    call, permission = WIRE_SHAPES[shape](args, call_id, server, tool)
    caches = _wire_caches()
    if with_tool_call_frame:
        list(parse_session_update(call, **caches))
    event, options = build_permission_event(JsonRpcMessage.from_dict(permission), **caches)
    assert event is not None
    return (event, options) if with_options else event


class Owner:
    """A per-chat client as the hand-out state reads one: a session key, and itself as host.

    Its agent process is this test process by default, so a request "from" this
    process (``peer_pid=os.getpid()``) comes from inside the chat's process tree.
    """

    def __init__(self, session_key: str, pid: int | None = None) -> None:
        self._session_key = session_key
        self._process = SimpleNamespace(pid=os.getpid() if pid is None else pid, returncode=None)
