"""``kirocrew grants requests|show|approve|deny`` (``kiro_crew.cli_grants``).

The gateway is a stand-in behind the one function the commands send through
(``_owner_verified_secret_urlopen``): it mints the owner credential and answers the
Owner routes for grant requests as the gateway does, and records every request it was
sent. So each test reads what left the process, what was printed, and what changed.
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import urllib.error
from typing import Any
from unittest.mock import Mock

import pytest

from kiro_crew import cli, cli_grants, cli_parser_gateway, cli_server, security
from kiro_crew.cli_server_peer import _GatewayPeerRefused
from kiro_crew.mcp_caller import OwnIdentity
from kiro_crew.testing.clock import ManualClock

PORT = 4321
SECRET = "the-local-secret-of-this-install"
#: What the stand-in mints. No command may print or log it.
CREDENTIAL = "owner-session-credential-0001-never-printed"
CODE = "KQ7M-2HTX"
REQUEST = "greq_a1B2c3D4e5F6g7H8"
NOW = 1_800_000_000


def _row(**changes: Any) -> dict[str, Any]:
    row = {
        "id": REQUEST,
        "object": "grant_request",
        "namespace": "default",
        "status": "pending",
        "client_id": "notely-desktop",
        "client_name": "Notely",
        "verified": False,
        "redirect_uri": "http://127.0.0.1:53211/callback",
        "user_code": CODE,
        "requested_scopes": ["responses:write", "conversations:read", "bots:chat"],
        "requested_bots": ["reviewer", "writer"],
        "requested_entitlements": [],
        "scope_notices": {"bots:chat": "With bots:chat this app can give work to your Bots."},
        "created_at": NOW - 60,
        "expires_at": NOW + 480,
        "decided_at": None,
        "decided_by": None,
        "grant_id": None,
    }
    row.update(changes)
    return row


class _Answer:
    def __init__(self, body: Any) -> None:
        self._body = json.dumps(body).encode()

    def __enter__(self) -> "_Answer":
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def _refusal(req: Any, status: int, code: str, message: str) -> urllib.error.HTTPError:
    body = {"error": {"type": "x", "code": code, "message": message, "request_id": "req_1"}}
    return urllib.error.HTTPError(
        req.full_url, status, "refused", {}, io.BytesIO(json.dumps(body).encode())  # type: ignore[arg-type]
    )


class _Gateway:
    """The owner's side of local authorization, as far as these commands reach it."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {REQUEST: _row()}
        self.sent: list[Any] = []
        self.operations: list[str] = []
        self.mints = 0
        self.fail: Exception | None = None
        self.refuse_owner = False

    def urlopen(self, req: Any, port: int, timeout: float, *, operation: str, **_kw: Any) -> Any:
        assert port == PORT
        self.sent.append(req)
        self.operations.append(operation)
        if self.fail is not None:
            raise self.fail
        path = req.full_url.split(f":{PORT}", 1)[1]
        if path.startswith("/api/token/local"):
            assert req.get_header("X-local-secret") == SECRET
            self.mints += 1
            return _Answer({"token": CREDENTIAL, "expires_in": 120})
        assert req.get_header("Authorization") == f"Bearer {CREDENTIAL}"
        assert "token=" not in path
        if self.refuse_owner:
            raise _refusal(req, 403, "owner_only", "host owner authorization required")
        if path == "/v1/crew/owner/grant-requests":
            pending = [row for row in self.rows.values() if row["status"] == "pending"]
            return _Answer({"object": "list", "data": pending, "has_more": False})
        request_id = path.split("/")[5]
        row = self.rows.get(request_id)
        if row is None:
            raise _refusal(req, 404, "not_found", "no such grant request, or it has expired")
        if req.get_method() == "GET":
            return _Answer(row)
        assert path.endswith("/decision") and req.get_method() == "POST"
        if row["status"] != "pending":
            raise _refusal(
                req, 409, "grant_request_already_resolved", "this request was already answered"
            )
        body = json.loads(req.data)
        if body["decision"] == "deny":
            row["status"] = "denied"
            return _Answer(row)
        asked = row["requested_scopes"]
        row.update(
            status="approved",
            granted_scopes=body.get("scopes", [s for s in asked if s != "bots:chat"]),
            granted_bots=body.get("bots", []),
            granted_memory=body.get("memory", "read"),
        )
        return _Answer(row)

    def calls(self) -> list[tuple[str, str]]:
        """Every request but the mints: method and path."""
        return [
            (req.get_method(), req.full_url.split(f":{PORT}", 1)[1])
            for req in self.sent
            if "/api/token/local" not in req.full_url
        ]

    def decisions(self) -> list[dict[str, Any]]:
        return [json.loads(req.data) for req in self.sent if req.get_method() == "POST"]


@pytest.fixture
def gateway(monkeypatch) -> _Gateway:
    gateway = _Gateway()
    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", gateway.urlopen)
    monkeypatch.setattr(cli_grants, "read_local_secret", lambda port, dial_host=None: SECRET)
    monkeypatch.setattr(cli_grants, "resolve_client_port", lambda port: PORT)
    ManualClock(start=float(NOW)).install(monkeypatch, cli_grants)
    return gateway


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch) -> Mock:
    trail = Mock(spec=["log_api_access"])
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: trail)
    return trail


@pytest.fixture
def person(monkeypatch) -> dict[str, Any]:
    """A person at an interactive terminal, outside any agent session, who types
    ``person["types"]`` at the one prompt."""
    seat: dict[str, Any] = {"types": CODE, "asked": []}
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: True)
    monkeypatch.setattr("kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity())

    def _input(prompt: str = "") -> str:
        seat["asked"].append(prompt)
        if isinstance(seat["types"], BaseException):
            raise seat["types"]
        return str(seat["types"]() if callable(seat["types"]) else seat["types"])

    monkeypatch.setattr("builtins.input", _input)
    return seat


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_grants_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["grants", *argv])


def _run(*argv: str) -> int:
    return cli_grants.run(_parse(*argv))


# -- the credential -------------------------------------------------------------------


def test_each_call_mints_a_two_minute_session_credential_and_sends_it_as_bearer(
    gateway, capsys
) -> None:
    assert _run("requests") == 0
    mint, listed = gateway.sent
    assert mint.full_url == f"http://127.0.0.1:{PORT}/api/token/local?ttl=2m&kind=session"
    assert mint.get_header("X-local-secret") == SECRET
    assert listed.full_url == f"http://127.0.0.1:{PORT}/v1/crew/owner/grant-requests"
    assert listed.get_header("Authorization") == f"Bearer {CREDENTIAL}"
    # Both go out through the connection that is proved to be this install's gateway.
    assert gateway.operations == [cli_grants.OPERATION, cli_grants.OPERATION]


@pytest.mark.parametrize(
    "argv",
    [
        ("requests",),
        ("requests", "--json"),
        ("show", REQUEST),
        ("show", REQUEST, "--json"),
        ("approve", REQUEST, "--bot", "reviewer", "--scope", "bots:chat"),
        ("deny", REQUEST, "--yes"),
        ("show", "greq_unknown"),
        ("approve", "greq_unknown"),
    ],
)
def test_no_command_prints_or_logs_the_credential(
    gateway, person, audit, capsys, caplog, argv
) -> None:
    caplog.set_level(logging.DEBUG)
    _run(*argv)
    out = capsys.readouterr()
    assert gateway.mints >= 1
    for text in (out.out, out.err, caplog.text, repr(audit.mock_calls)):
        assert CREDENTIAL not in text and SECRET not in text


@pytest.mark.parametrize("refused", ["agent", "pipe", "code"])
def test_a_refused_approval_prints_and_audits_no_credential(
    gateway, person, audit, monkeypatch, capsys, caplog, refused
) -> None:
    caplog.set_level(logging.DEBUG)
    if refused == "agent":
        monkeypatch.setattr(
            "kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity(session_key="chat-1")
        )
    elif refused == "pipe":
        monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    else:
        person["types"] = "WRNG-CODE"
    assert _run("approve", REQUEST) == 1
    out = capsys.readouterr()
    for text in (out.out, out.err, caplog.text, repr(audit.mock_calls)):
        assert CREDENTIAL not in text and SECRET not in text


# -- requests and show ----------------------------------------------------------------


def test_requests_lists_what_waits_and_the_time_left(gateway, capsys) -> None:
    assert _run("requests") == 0
    head, row = capsys.readouterr().out.splitlines()
    assert head.split() == [
        "REQUEST",
        "APP",
        "CLIENT",
        "ID",
        "SCOPES",
        "BOTS",
        "EXPIRES",
        "IN",
    ]
    for cell in (REQUEST, "Notely", "notely-desktop", "bots:chat", "reviewer writer"):
        assert cell in row
    assert row.endswith("8 min")


def _but_the_code(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "user_code"}


def test_requests_as_json_is_the_routes_rows_without_the_code(gateway, capsys) -> None:
    assert _run("requests", "--json") == 0
    assert json.loads(capsys.readouterr().out) == [_but_the_code(gateway.rows[REQUEST])]


@pytest.mark.parametrize(
    "argv",
    [
        ("requests",),
        ("requests", "--json"),
        ("show", REQUEST),
        ("show", REQUEST, "--json"),
        ("approve", REQUEST),
        ("approve", REQUEST, "--bot", "reviewer"),
        ("approve", REQUEST, "--scope", "memory:read"),
        ("deny", REQUEST),
        ("deny", REQUEST, "--yes"),
    ],
)
@pytest.mark.parametrize(
    "typed", ["WRNG-CODE", "", CODE[:-1], CODE[:4], EOFError(), CODE, CODE.lower()]
)
@pytest.mark.parametrize("seat", ["terminal", "pipe", "agent"])
def test_no_command_prints_the_code_the_app_shows(
    gateway, person, audit, monkeypatch, capsys, caplog, argv, typed, seat
) -> None:
    """The owner reads the code on the app's screen. A code the terminal printed could
    be typed back without that look, by anything that reads the terminal."""
    person["types"] = typed
    if seat == "pipe":
        monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    if seat == "agent":
        monkeypatch.setattr(
            "kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity(session_key="chat-1")
        )
    with caplog.at_level(logging.DEBUG):
        _run(*argv)
    out = capsys.readouterr()
    written = out.out + out.err + caplog.text + repr(audit.log_api_access.call_args_list)
    written += "".join(str(prompt) for prompt in person["asked"])
    for spelled in (CODE, CODE.replace("-", "")):
        assert spelled.lower() not in written.lower()
    # A wrong code is answered the same whatever it shares with the right one.
    if argv[0] == "approve" and seat == "terminal" and person["asked"] and "--scope" not in argv:
        if not isinstance(typed, BaseException) and typed.upper() != CODE:
            assert out.err.strip() == (
                "Error: that is not this request's code; nothing was approved"
            )


def test_no_waiting_request_is_said_on_stderr_and_is_no_error(gateway, capsys) -> None:
    gateway.rows.clear()
    assert _run("requests") == 0
    out = capsys.readouterr()
    assert (out.out, out.err.strip()) == ("", "No grant request is waiting.")


def test_show_prints_all_the_request_carries(gateway, capsys) -> None:
    gateway.rows[REQUEST]["sample_titles"] = ["Trip plan", "Tax notes"]
    gateway.rows[REQUEST]["requested_entitlements"] = ["schedules.manage"]
    assert _run("show", REQUEST) == 0
    out = capsys.readouterr().out
    for text in (
        REQUEST,
        "waits 8 min more",
        "Notely",
        "notely-desktop",
        "http://127.0.0.1:53211/callback",
        "responses:write",
        "conversations:read",
        "bots:chat",
        "reviewer",
        "writer",
        "schedules.manage",
        "About bots:chat:",
        "With bots:chat this app can give work to your Bots.",
        "Trip plan",
        "Tax notes",
    ):
        assert text in out, text
    # The name and the id are the app's own words, and the page says so beside each.
    assert out.count("reported by the app, not verified") == 2
    # Nothing is offered or promised until an approval is being made.
    assert "given" not in out


def test_show_as_json_is_the_routes_row_without_the_code(gateway, capsys) -> None:
    assert _run("show", REQUEST, "--json") == 0
    assert json.loads(capsys.readouterr().out) == _but_the_code(gateway.rows[REQUEST])


#: An escape sequence, a line break that would forge a row, a right-to-left override,
#: a zero-width space, a tab and the Unicode line and paragraph separators.
HOSTILE = "\x1b[2JApproved\nApp   Kiro Crew\u202egnp.exe\u200b\tcol\u2028App\u2029App"


def _reasons(audit: Mock) -> list[str]:
    """The reason word of each ``denied`` approval row written, in order."""
    rows = [call.kwargs for call in audit.log_api_access.call_args_list]
    assert all(
        (row["operation"], row["outcome"]) == ("cli_grants.approve", "denied") for row in rows
    )
    return [row["error"] for row in rows]


@pytest.mark.parametrize("argv", [("requests",), ("show", REQUEST), ("approve", REQUEST)])
def test_text_an_app_or_a_chat_supplied_reaches_the_terminal_as_one_plain_line(
    gateway, person, capsys, argv
) -> None:
    gateway.rows[REQUEST].update(
        client_name=HOSTILE,
        requested_bots=[HOSTILE],
        sample_titles=[HOSTILE],
        scope_notices={"bots:chat": HOSTILE},
        redirect_uri=HOSTILE,
    )
    person["types"] = "no"
    _run(*argv)
    out = capsys.readouterr()
    for text in (out.out, out.err):
        assert not any(ch in text for ch in "\x1b\u202e\u200b\t\u2028\u2029")
        # The line break is shown as text, so no line starts with the forged row.
        assert not any(line.lstrip().startswith("App   Kiro Crew") for line in text.splitlines())


@pytest.mark.parametrize(
    "char",
    [
        "\x1b",  # ESC, which starts every terminal control sequence
        "\x07",  # BEL, another C0 control
        "\r",  # carriage return, which would overwrite the line
        "\x7f",  # DEL
        "\x9b",  # C1 CSI, a one-byte control sequence introducer
        "\x85",  # C1 next line
        "\u202e",  # right-to-left override
        "\u2066",  # left-to-right isolate
        "\u200b",  # zero-width space
        "\u200d",  # zero-width joiner
        "\ufeff",  # zero-width no-break space
        "\u2028",  # line separator
        "\u2029",  # paragraph separator
    ],
)
def test_shown_drops_each_control_bidi_and_zero_width_character(char) -> None:
    # A digit follows: ESC before a letter is a two-byte sequence and goes whole.
    assert cli_grants._shown(f"app{char}1name") == "app1name"


# -- approve --------------------------------------------------------------------------


def test_approve_shows_the_request_asks_for_the_code_and_sends_the_decision(
    gateway, person, audit, capsys
) -> None:
    assert _run("approve", REQUEST) == 0
    out = capsys.readouterr().out
    assert person["asked"] == [
        "Type the code this app shows on its own screen to approve this request: "
    ]
    # Shown before the prompt: what an approval with no flag gives.
    assert "responses:write   -> given" in out and "conversations:read   -> given" in out
    assert "bots:chat   -> not given (add --scope bots:chat)" in out
    assert "reviewer   -> not given (add --bot reviewer)" in out
    assert gateway.calls() == [
        ("GET", f"/v1/crew/owner/grant-requests/{REQUEST}"),
        ("POST", f"/v1/crew/owner/grant-requests/{REQUEST}/decision"),
    ]
    assert gateway.decisions() == [{"decision": "approve"}]
    # The owner may take longer than a credential lives to type the code.
    assert gateway.mints == 2
    assert f"Approved {REQUEST}." in out
    assert "Scopes given: responses:write, conversations:read" in out
    assert gateway.rows[REQUEST]["status"] == "approved"
    audit.log_api_access.assert_not_called()


def test_approve_sends_what_the_owner_chose(gateway, person, capsys) -> None:
    assert (
        _run(
            "approve",
            REQUEST,
            "--scope",
            "bots:chat",
            "--scope",
            "conversations:read",
            "--bot",
            "reviewer",
            "--memory",
            "none",
            "--no-chat-titles",
        )
        == 0
    )
    assert gateway.decisions() == [
        {
            "decision": "approve",
            "scopes": ["bots:chat", "conversations:read"],
            "bots": ["reviewer"],
            "memory": "none",
            "chat_titles": False,
        }
    ]
    out = capsys.readouterr().out
    assert "bots:chat   -> given" in out and "reviewer   -> given" in out
    assert "responses:write   -> not given (add --scope responses:write)" in out
    assert "Memory       none" in out and "Chat titles  hidden" in out


def test_approve_turns_the_global_memory_switch_on_only_when_asked(gateway, person, capsys) -> None:
    assert _run("approve", REQUEST, "--memory-global") == 0
    assert gateway.decisions() == [{"decision": "approve", "memory_global": True}]
    assert "Global memory readable" in capsys.readouterr().out


def test_approve_says_global_memory_is_not_readable_by_default(gateway, person, capsys) -> None:
    assert _run("approve", REQUEST) == 0
    assert "memory_global" not in gateway.decisions()[0]
    assert "Global memory not readable" in capsys.readouterr().out


def test_the_typed_code_may_differ_in_case_and_outer_spaces_only(gateway, person) -> None:
    person["types"] = f"  {CODE.lower()} "
    assert _run("approve", REQUEST) == 0
    assert gateway.rows[REQUEST]["status"] == "approved"


@pytest.mark.parametrize("typed", ["WRNG-CODE", "", CODE.replace("-", ""), "y", REQUEST])
def test_a_wrong_code_approves_nothing(gateway, person, audit, capsys, typed) -> None:
    person["types"] = typed
    assert _run("approve", REQUEST) == 1
    assert "that is not this request's code; nothing was approved" in capsys.readouterr().err
    assert gateway.decisions() == [] and gateway.rows[REQUEST]["status"] == "pending"
    assert _reasons(audit) == ["code-mismatch"]
    row = audit.log_api_access.call_args.kwargs
    assert (row["operation"], row["outcome"], row["error"], row["resources"]) == (
        "cli_grants.approve",
        "denied",
        "code-mismatch",
        f"request={REQUEST}",
    )


@pytest.mark.parametrize("left", [EOFError(), KeyboardInterrupt()])
def test_leaving_the_prompt_approves_nothing(gateway, person, audit, capsys, left) -> None:
    person["types"] = left
    assert _run("approve", REQUEST) == 1
    assert "not confirmed; nothing was approved" in capsys.readouterr().err
    assert gateway.decisions() == []
    assert _reasons(audit) == ["not-confirmed"]


@pytest.mark.parametrize("identity", [OwnIdentity(session_key="chat-1"), OwnIdentity(failed=True)])
def test_approve_does_not_run_from_an_agent_session(
    gateway, person, audit, monkeypatch, capsys, identity
) -> None:
    monkeypatch.setattr("kiro_crew.mcp_caller.resolve_own_identity", lambda: identity)
    assert _run("approve", REQUEST) == 1
    assert "does not run from an agent session's shell" in capsys.readouterr().err
    # Refused before anything is sent: no credential is minted and nothing is read.
    assert gateway.sent == [] and person["asked"] == []
    assert _reasons(audit) == ["agent-session"]


def test_approve_needs_an_interactive_terminal(gateway, person, audit, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    assert _run("approve", REQUEST) == 1
    assert "needs an interactive terminal; nothing was approved" in capsys.readouterr().err
    assert gateway.sent == [] and person["asked"] == []
    assert _reasons(audit) == ["no-terminal"]


@pytest.mark.parametrize("flag", ["--code", "--yes", "-y", "--user-code"])
def test_approve_has_no_flag_that_stands_in_for_the_person(flag, capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        _parse("approve", REQUEST, flag, CODE)
    assert stopped.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (("--scope", "memory:read"), "--scope memory:read is not in this request"),
        (("--bot", "admin"), "--bot admin is not in this request"),
        (("--entitlement", "schedules.manage"), "--entitlement schedules.manage is not in"),
    ],
)
def test_a_value_the_app_did_not_ask_for_is_refused_before_the_prompt(
    gateway, person, audit, capsys, argv, said
) -> None:
    assert _run("approve", REQUEST, *argv) == 1
    assert said in capsys.readouterr().err
    assert person["asked"] == [] and gateway.decisions() == []
    assert _reasons(audit) == ["not-requested"]


@pytest.mark.parametrize("status", ["approved", "denied", "expired"])
def test_a_request_that_was_answered_is_not_asked_about(
    gateway, person, audit, capsys, status
) -> None:
    gateway.rows[REQUEST]["status"] = status
    assert _run("approve", REQUEST) == 1
    assert f"this request was already answered ({status})" in capsys.readouterr().err
    assert person["asked"] == [] and gateway.decisions() == []
    assert _reasons(audit) == ["already-answered"]


def test_a_request_answered_while_the_owner_typed_is_the_routes_409(
    gateway, person, audit, capsys
) -> None:
    def _answered_elsewhere() -> str:
        gateway.rows[REQUEST]["status"] = "denied"
        return CODE

    person["types"] = _answered_elsewhere
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert "HTTP 409 grant_request_already_resolved" in said
    assert "may have been recorded" not in said
    assert gateway.rows[REQUEST]["status"] == "denied"
    assert _reasons(audit) == ["gateway-refused"]


@pytest.mark.parametrize("command", ["show", "approve", "deny"])
def test_an_id_no_request_has_is_the_routes_404(gateway, person, audit, capsys, command) -> None:
    extra = ["--yes"] if command == "deny" else []
    assert _run(command, "greq_unknown", *extra) == 1
    assert "HTTP 404 not_found" in capsys.readouterr().err
    assert gateway.rows[REQUEST]["status"] == "pending"
    # Only an approval that was not given is a refusal worth a row.
    assert _reasons(audit) == (["gateway-refused"] if command == "approve" else [])


@pytest.mark.parametrize("request_id", ["../grants", "greq_x/decision", "greq x", "grëq_x", ""])
@pytest.mark.parametrize("command", ["show", "approve", "deny"])
def test_an_id_that_is_no_one_path_segment_is_never_sent(
    gateway, person, audit, capsys, command, request_id
) -> None:
    extra = ["--yes"] if command == "deny" else []
    assert _run(command, request_id, *extra) == 1
    assert "that is not a grant request id" in capsys.readouterr().err
    assert gateway.calls() == []
    assert _reasons(audit) == (["bad-request-id"] if command == "approve" else [])
    if command == "approve":
        # The id is the caller's own text: the row keeps printable ASCII only.
        kept = audit.log_api_access.call_args.kwargs["resources"]
        assert kept == "request=" + "".join(c for c in request_id if " " <= c <= "~")


def test_an_approval_no_gateway_could_answer_is_audited_too(gateway, person, audit, capsys) -> None:
    gateway.fail = ConnectionRefusedError("refused")
    assert _run("approve", REQUEST) == 1
    assert "gateway not running" in capsys.readouterr().err
    assert person["asked"] == []
    assert _reasons(audit) == ["gateway-unavailable"]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422])
def test_a_decision_with_a_proven_pre_write_refusal_is_written_as_denied(
    gateway, person, audit, monkeypatch, capsys, status
) -> None:
    real = gateway.urlopen

    def _refused_before_write(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        if req.get_method() == "POST":
            raise _refusal(req, status, "refused", "decision was not recorded")
        return real(req, port, timeout, **kw)

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _refused_before_write)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert f"HTTP {status}" in said
    assert "may have been recorded" not in said
    assert gateway.rows[REQUEST]["status"] == "pending"
    assert _reasons(audit) == ["gateway-refused"]


@pytest.mark.parametrize(
    "status",
    [
        300,
        301,
        302,
        303,
        304,
        305,
        307,
        308,
        399,
        402,
        405,
        408,
        410,
        413,
        415,
        418,
        429,
        499,
        500,
        502,
        503,
        504,
        599,
        600,
    ],
)
def test_a_decision_with_an_unproven_http_failure_is_not_written_as_denied(
    gateway, person, audit, monkeypatch, capsys, status
) -> None:
    real = gateway.urlopen

    def _error_after_write(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        answer = real(req, port, timeout, **kw)
        if req.get_method() == "POST":
            raise _refusal(req, status, "unconfirmed", "decision could not be confirmed")
        return answer

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _error_after_write)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert f"HTTP {status}" in said
    assert "it may have been recorded" in said and f"kirocrew grants show {REQUEST}" in said
    assert gateway.rows[REQUEST]["status"] == "approved"
    assert _reasons(audit) == []


@pytest.mark.parametrize("when", ["get", "first-mint", "decision-mint"])
def test_a_server_error_before_the_decision_is_sent_is_written_as_denied(
    gateway, person, audit, monkeypatch, capsys, when
) -> None:
    real = gateway.urlopen

    def _unavailable(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        mint = "/api/token/local" in req.full_url
        if (
            (when == "get" and not mint)
            or (when == "first-mint" and mint)
            or (when == "decision-mint" and mint and gateway.mints == 1)
        ):
            raise _refusal(req, 503, "instance_unavailable", "local authorization is unavailable")
        return real(req, port, timeout, **kw)

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _unavailable)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert "HTTP 503" in said and "may have been recorded" not in said
    assert bool(person["asked"]) == (when == "decision-mint")
    assert gateway.decisions() == [] and gateway.rows[REQUEST]["status"] == "pending"
    assert _reasons(audit) == ["gateway-error"]


@pytest.mark.parametrize("answer", [[], "text", 7, None])
def test_a_decision_with_a_non_object_success_body_is_not_written_as_denied(
    gateway, person, audit, monkeypatch, capsys, answer
) -> None:
    real = gateway.urlopen

    def _unusable_answer(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        recorded = real(req, port, timeout, **kw)
        return _Answer(answer) if req.get_method() == "POST" else recorded

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _unusable_answer)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert "it may have been recorded" in said and f"kirocrew grants show {REQUEST}" in said
    assert gateway.rows[REQUEST]["status"] == "approved"
    assert _reasons(audit) == []


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError("reset"),
        TimeoutError("timed out"),
        ConnectionRefusedError("refused"),
        urllib.error.URLError("connection lost"),
    ],
)
def test_a_transport_failure_before_the_stand_in_writes_cannot_prove_refusal(
    gateway, person, audit, monkeypatch, capsys, failure
) -> None:
    real = gateway.urlopen

    def _no_answer(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        if req.get_method() == "POST":
            raise failure
        return real(req, port, timeout, **kw)

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _no_answer)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert "it may have been recorded" in said and f"kirocrew grants show {REQUEST}" in said
    assert gateway.rows[REQUEST]["status"] == "pending"
    assert _reasons(audit) == []


@pytest.mark.parametrize("failure", [ConnectionResetError("reset"), TimeoutError("timed out")])
def test_a_decision_that_got_no_answer_is_not_written_as_denied(
    gateway, person, audit, monkeypatch, capsys, failure
) -> None:
    real = gateway.urlopen

    def _decision_is_lost(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        answer = real(req, port, timeout, **kw)
        if req.get_method() == "POST":
            raise failure
        return answer

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _decision_is_lost)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert "it may have been recorded" in said and f"kirocrew grants show {REQUEST}" in said
    # The gateway did record it; a `denied` row here would contradict the gateway's own.
    assert gateway.rows[REQUEST]["status"] == "approved"
    assert _reasons(audit) == []


@pytest.mark.parametrize("stopped", [KeyboardInterrupt(), SystemExit(1)])
def test_a_decision_the_owner_stops_waiting_for_is_said_to_be_unknown(
    gateway, person, audit, monkeypatch, capsys, stopped
) -> None:
    real = gateway.urlopen

    def _stopped_while_answering(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        if req.get_method() == "POST":
            raise stopped
        return real(req, port, timeout, **kw)

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _stopped_while_answering)
    with pytest.raises(type(stopped)):
        _run("approve", REQUEST)
    said = capsys.readouterr().err
    assert "it may have been recorded" in said and f"kirocrew grants show {REQUEST}" in said
    assert _reasons(audit) == []


def test_a_decision_refused_before_it_is_written_is_known_not_given(
    gateway, person, audit, monkeypatch, capsys
) -> None:
    real = gateway.urlopen

    def _peer_changed(req: Any, port: int, timeout: float, **kw: Any) -> Any:
        if req.get_method() == "POST":
            raise _GatewayPeerRefused("connected peer is not this install's gateway")
        return real(req, port, timeout, **kw)

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _peer_changed)
    assert _run("approve", REQUEST) == 1
    said = capsys.readouterr().err
    assert "gateway ownership could not be verified" in said
    assert "may have been recorded" not in said
    assert gateway.rows[REQUEST]["status"] == "pending"
    assert _reasons(audit) == ["gateway-not-verified"]


def test_a_credential_that_cannot_be_minted_after_the_code_sends_nothing(
    gateway, person, audit, capsys
) -> None:
    def _gateway_stops() -> str:
        gateway.fail = ConnectionRefusedError("refused")
        return CODE

    person["types"] = _gateway_stops
    assert _run("approve", REQUEST) == 1
    assert "may have been recorded" not in capsys.readouterr().err
    assert gateway.decisions() == [] and _reasons(audit) == ["gateway-unavailable"]


def test_an_approval_the_owner_interrupts_before_it_is_sent_is_audited(
    gateway, person, audit, monkeypatch
) -> None:
    def _interrupted(*_args: Any) -> list[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_grants, "_described", _interrupted)
    with pytest.raises(KeyboardInterrupt):
        _run("approve", REQUEST)
    assert gateway.decisions() == [] and _reasons(audit) == ["interrupted"]


@pytest.mark.parametrize("answer", [[], "text", 7, None])
def test_an_answer_that_is_no_json_object_is_no_gateways(
    gateway, person, audit, monkeypatch, capsys, answer
) -> None:
    monkeypatch.setattr(
        cli_grants, "_owner_verified_secret_urlopen", lambda *_a, **_k: _Answer(answer)
    )
    assert _run("approve", REQUEST) == 1
    assert "is not a gateway's (no JSON object)" in capsys.readouterr().err
    assert _reasons(audit) == ["gateway-unavailable"]


@pytest.mark.parametrize("when", [float("nan"), float("inf")])
def test_an_expiry_that_is_no_number_reads_expired(gateway, capsys, when) -> None:
    gateway.rows[REQUEST]["expires_at"] = when
    assert _run("requests") == 0
    assert "expired" in capsys.readouterr().out


# -- deny -----------------------------------------------------------------------------


def test_deny_asks_and_then_denies(gateway, person, capsys) -> None:
    person["types"] = "y"
    assert _run("deny", REQUEST) == 0
    assert person["asked"] == ["\nDeny this request? [y/N] "]
    assert gateway.decisions() == [{"decision": "deny"}]
    assert f"Denied {REQUEST}." in capsys.readouterr().out


@pytest.mark.parametrize("typed", ["", "n", CODE, EOFError()])
def test_deny_unconfirmed_changes_nothing(gateway, person, capsys, typed) -> None:
    person["types"] = typed
    assert _run("deny", REQUEST) == 1
    assert "not confirmed; nothing changed" in capsys.readouterr().err
    assert gateway.decisions() == []


def test_deny_without_a_terminal_needs_yes(gateway, person, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    assert _run("deny", REQUEST) == 1
    assert "needs --yes; nothing changed" in capsys.readouterr().err
    assert gateway.sent == []
    assert _run("deny", REQUEST, "--yes") == 0
    assert gateway.decisions() == [{"decision": "deny"}] and person["asked"] == []


def test_deny_runs_from_an_agent_session_because_it_only_refuses(
    gateway, person, monkeypatch
) -> None:
    monkeypatch.setattr(
        "kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity(session_key="chat-1")
    )
    assert _run("deny", REQUEST, "--yes") == 0
    assert gateway.rows[REQUEST]["status"] == "denied"


# -- a gateway that is not there, or refuses ------------------------------------------


@pytest.mark.parametrize("argv", [("requests",), ("show", REQUEST), ("deny", REQUEST, "--yes")])
def test_no_gateway_for_this_home_is_said_and_nothing_is_sent(
    gateway, monkeypatch, capsys, argv
) -> None:
    monkeypatch.setattr(cli_grants, "read_local_secret", lambda port, dial_host=None: "")
    assert _run(*argv) == 1
    assert "gateway not running; start it with: kirocrew gateway" in capsys.readouterr().err
    assert gateway.sent == []


def test_a_port_nothing_answers_on_is_gateway_not_running(gateway, capsys) -> None:
    gateway.fail = ConnectionRefusedError("refused")
    assert _run("requests") == 1
    assert f"gateway not running (cannot reach it on port {PORT})" in capsys.readouterr().err


def test_a_peer_that_is_not_this_installs_gateway_is_told_apart(gateway, capsys) -> None:
    gateway.fail = _GatewayPeerRefused("connected peer is not this install's gateway")
    assert _run("requests") == 1
    err = capsys.readouterr().err
    assert f"gateway ownership could not be verified on port {PORT}" in err
    # The secret went to the verifying transport alone, and no Owner route was called.
    assert gateway.calls() == []


def test_a_caller_the_owner_gate_refuses_reads_the_gates_own_answer(gateway, capsys) -> None:
    gateway.refuse_owner = True
    assert _run("requests") == 1
    assert "HTTP 403 owner_only" in capsys.readouterr().err


def test_a_refused_mint_names_the_gateways_reason(gateway, monkeypatch, capsys) -> None:
    def _refused(req: Any, port: int, timeout: float, **_kw: Any) -> Any:
        body = {"error": "not from an agent's shell", "code": "member_owner_token_refused"}
        raise urllib.error.HTTPError(
            req.full_url, 403, "refused", {}, io.BytesIO(json.dumps(body).encode())  # type: ignore[arg-type]
        )

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _refused)
    assert _run("requests") == 1
    err = capsys.readouterr().err
    assert "gateway refused the owner credential (HTTP 403 member_owner_token_refused)" in err
    assert "not from an agent's shell" in err


def test_an_error_with_json_is_one_json_line_on_stdout(gateway, capsys) -> None:
    assert _run("show", "greq_unknown", "--json") == 1
    out = capsys.readouterr()
    assert "HTTP 404 not_found" in json.loads(out.out)["error"] and out.err == ""


def test_an_audit_log_that_cannot_be_written_does_not_change_the_refusal(
    gateway, person, monkeypatch, capsys
) -> None:
    def _broken() -> Any:
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.sel.sel", _broken)
    person["types"] = "WRNG-CODE"
    assert _run("approve", REQUEST) == 1
    err = capsys.readouterr().err
    assert "nothing was approved" in err and "could not be written to the audit log" in err
    assert gateway.decisions() == []


# -- the command line -----------------------------------------------------------------


def test_the_command_has_its_eight_verbs_and_no_other(capsys) -> None:
    with pytest.raises(SystemExit):
        _parse("--help")
    listed = capsys.readouterr().out
    for verb in ("requests", "show", "approve", "deny", "list", "pause", "resume", "revoke"):
        assert verb in listed
    for verb in ("update", "narrow", "decisions", "delete"):
        with pytest.raises(SystemExit) as stopped:
            _parse(verb, "grt_x")
        assert stopped.value.code == 2
        capsys.readouterr()


@pytest.mark.parametrize(
    "argv",
    [
        ("--po", "8080", "requests"),
        ("--p=8080", "requests"),
        ("requests", "--js"),
        ("show", REQUEST, "--js"),
        ("approve", REQUEST, "--sco", "x"),
        ("deny", REQUEST, "--ye"),
    ],
)
def test_an_abbreviated_flag_is_a_usage_error(argv, capsys) -> None:
    # Only the full spelling parses, so the deny floor need not know every abbreviation.
    with pytest.raises(SystemExit) as stopped:
        _parse(*argv)
    assert stopped.value.code == 2
    capsys.readouterr()


def test_the_full_flags_still_parse() -> None:
    assert _parse("--port", "8080", "requests", "--json").port == 8080
    assert _parse("--port=8080", "deny", REQUEST, "--yes").yes is True


def test_the_dispatch_exits_with_the_commands_code(gateway, monkeypatch) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli_server._grants(_parse("requests"))
    assert stopped.value.code == 0
    monkeypatch.setattr(cli_grants, "read_local_secret", lambda port, dial_host=None: "")
    with pytest.raises(SystemExit) as stopped:
        cli_server._grants(_parse("requests"))
    assert stopped.value.code == 1


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("script") is None,
    reason="needs util-linux script (BSD script on macOS takes other flags)",
)
@pytest.mark.xdist_group("cli_grants_child")
def test_approve_under_script_from_an_agent_session_is_refused(tmp_path) -> None:
    """``script -qc`` hands the command a terminal; the agent-session check still holds."""
    command = shlex.join([sys.executable, "-B", "-m", "kiro_crew", "grants", "approve", REQUEST])
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "KIROCREW_HOME": str(tmp_path / "crew"),
        "PYTHONPATH": os.pathsep.join(sys.path),
        "KIROCREW_SESSION_KEY": "chat-1",
    }
    done = subprocess.run(
        ["script", "-qec", command, "/dev/null"],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,  # flake-ok: backstop for a child that refuses at once
        check=False,
    )
    assert done.returncode != 0
    assert "does not run from an agent session's shell" in done.stdout + done.stderr


# One child runs every case below in turn, so the module starts one interpreter for
# them. Each case sets or clears the session variable in the child's real
# environment, then runs the CLI's own entry point; nothing is patched. stdin is the
# null device and stdout a pipe for every case.
_CHILD_CASES = {
    "approve-session": (["approve", REQUEST], {"KIROCREW_SESSION_KEY": "chat-1"}),
    "resume-session": (["resume", "grt_1"], {"KIROCREW_SESSION_KEY": "chat-1"}),
    "approve-no-terminal": (["approve", REQUEST], {}),
    "resume-no-terminal": (["resume", "grt_1"], {}),
}

_CHILD_DRIVER = """
import contextlib, io, json, os, sys
from kiro_crew import cli

class _Captured(io.StringIO):
    def __init__(self, real):
        super().__init__()
        self._real = real

    def isatty(self):
        return self._real.isatty()

results = {}
for name, (argv, env) in json.loads(sys.argv[1]).items():
    os.environ.pop("KIROCREW_SESSION_KEY", None)
    os.environ.update(env)
    out, err = _Captured(sys.__stdout__), _Captured(sys.__stderr__)
    sys.argv = ["kirocrew", "grants", *argv]
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cli.main()
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 1
    results[name] = {"code": code, "text": out.getvalue() + err.getvalue()}
print("RESULTS " + json.dumps(results), file=sys.__stdout__)
"""


@pytest.fixture(scope="module")
def cli_child_results(tmp_path_factory) -> "dict[str, dict[str, Any]]":
    home = tmp_path_factory.mktemp("cli-child")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "KIROCREW_HOME": str(home / "crew"),
        "KIRO_HOME": str(home / "kiro"),
        "PYTHONPATH": os.pathsep.join(sys.path),
        # Windows sockets (asyncio's ``_overlapped``) do not load without these.
        **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ},
    }
    done = subprocess.run(
        [sys.executable, "-B", "-c", _CHILD_DRIVER, json.dumps(_CHILD_CASES)],
        cwd=home,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,  # flake-ok: backstop for one child whose four cases refuse at once
        check=False,
    )
    lines = [ln for ln in done.stdout.splitlines() if ln.startswith("RESULTS ")]
    assert lines, f"the child reported nothing: {done.stdout[-2000:]} {done.stderr[-2000:]}"
    return json.loads(lines[-1][len("RESULTS ") :])


@pytest.mark.xdist_group("cli_grants_child")
@pytest.mark.parametrize("case", ["approve-session", "resume-session"])
def test_a_real_session_key_in_the_environment_refuses_the_verb(cli_child_results, case) -> None:
    """The session variable a gateway sets for an agent's shell, not a patched lookup."""
    result = cli_child_results[case]
    assert result["code"] != 0
    assert "does not run from an agent session's shell" in result["text"]


@pytest.mark.xdist_group("cli_grants_child")
@pytest.mark.parametrize("case", ["approve-no-terminal", "resume-no-terminal"])
def test_a_real_child_without_a_terminal_refuses_the_verb(cli_child_results, case) -> None:
    """No session variable, stdin from the null device and stdout a pipe: the terminal
    check refuses."""
    result = cli_child_results[case]
    assert result["code"] != 0
    assert "needs an interactive terminal" in result["text"]


@pytest.mark.parametrize("option", ["--port", "--po", "-p"])
def test_a_value_word_before_the_subcommand_is_rejected_by_the_parser(
    option, monkeypatch, capsys
) -> None:
    """The top-level parser declares no option that takes a value.

    So the word after an option there is read as the subcommand and the run ends before
    ``grants``. The floor reads a line the same way: it does not look for ``grants``
    behind such a word, and this pins that no such line starts the command.
    """
    line = shlex.join(["kirocrew", option, "8080", "grants", "approve", REQUEST])
    assert not security.is_denied(line)
    monkeypatch.setattr(sys, "argv", ["kirocrew", option, "8080", "grants", "approve", REQUEST])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "invalid choice: '8080'" in capsys.readouterr().err


def test_a_request_for_work_folders_is_counted_and_none_is_given() -> None:
    row = _row(requested_workspace_roots=["/work/a", "/work/a\u200b"])
    shown = "\n".join(cli_grants._described(row, NOW, None))
    assert "Work folders asked   2" in shown
    assert "/work/a" not in shown
