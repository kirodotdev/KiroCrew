"""``kirocrew grants list|pause|resume|revoke|create-remote``: the grants that exist, and
the one the owner makes for a program on another machine.

The gateway is a stand-in that answers the five Owner routes the way
``crew_api_grant_requests`` and ``crew_api_grant_changes`` do. What the commands send,
print and audit is checked against it; the routes themselves have their own tests.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
from typing import Any
from unittest.mock import Mock

import pytest

from kiro_crew import cli_grants, cli_grants_held, cli_parser_gateway
from kiro_crew.mcp_caller import OwnIdentity
from kiro_crew.testing.clock import ManualClock

PORT = 4321
SECRET = "the-local-secret-of-this-install"
#: What the stand-in mints. No command may print or log it.
CREDENTIAL = "owner-session-credential-0002-never-printed"
NOW = 1_800_000_000
NOTELY = "grt_notely0000000001"
NOTELY_TWO = "grt_notely0000000002"
SKETCH = "grt_sketch0000000001"
#: The grant of an App the owner turned on: kind ``installed``, no expiry.
BOARD = "grt_board00000000001"
UNKNOWN = "grt_nobodyhasthis001"
#: What the stand-in answers to ``create-remote``.
REMOTE = "grt_remote0000000001"
REMOTE_SECRET = "the-remote-credentials-secret"
CHANGES = ("pause", "resume", "revoke")
#: Each change with and without ``--yes``; ``pause`` asks nothing and has no such flag.
ASKED = [
    ("pause", ()),
    ("resume", ()),
    ("resume", ("--yes",)),
    ("revoke", ()),
    ("revoke", ("--yes",)),
]


def _grant(grant_id: str, **changes: Any) -> dict[str, Any]:
    row = {
        "id": grant_id,
        "object": "grant",
        "kind": "local",
        "namespace": "default",
        "client_id": "notely-desktop",
        "app": {"name": "Notely", "icon_url": None},
        "scopes": ["responses:write", "bots:chat"],
        "entitlements": [],
        "bots": {"mode": "selected", "ids": ["reviewer"]},
        "memory": "read",
        "chat_titles": None,
        "status": "active",
        "pause": None,
        "created_at": NOW - 600,
        "expires_at": NOW + 30 * 86400,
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
    """The Owner routes for grants that exist, as far as these commands reach them."""

    def __init__(self) -> None:
        self.grants: dict[str, dict[str, Any]] = {
            NOTELY: _grant(NOTELY),
            NOTELY_TWO: _grant(NOTELY_TWO, scopes=["conversations:read"], memory=None),
            SKETCH: _grant(
                SKETCH,
                client_id="sketch-cli",
                app={"name": "Sketch", "icon_url": None},
                status="paused",
                pause={"by": "user", "at": NOW - 60},
            ),
            BOARD: _grant(
                BOARD,
                kind="installed",
                client_id="board",
                app={"name": "Board", "icon_url": None},
                scopes=["bots:read"],
                memory=None,
                expires_at=None,
            ),
        }
        self.revoked: set[str] = set()
        self.sent: list[Any] = []
        self.page = 100
        self.fail_change: BaseException | None = None
        #: The body of each ``create-remote`` that arrived.
        self.made: list[dict[str, Any]] = []

    def urlopen(self, req: Any, port: int, timeout: float, *, operation: str, **_kw: Any) -> Any:
        assert port == PORT and operation == cli_grants.OPERATION
        self.sent.append(req)
        url = urllib.parse.urlsplit(req.full_url)
        if url.path == "/api/token/local":
            assert req.get_header("X-local-secret") == SECRET
            return _Answer({"token": CREDENTIAL, "expires_in": 120})
        assert req.get_header("Authorization") == f"Bearer {CREDENTIAL}"
        method = req.get_method()
        if url.path == "/v1/crew/owner/grants" and method == "POST":
            if self.fail_change is not None:
                raise self.fail_change
            self.made.append(json.loads(req.data))
            row = _grant(REMOTE, kind="owner_remote", bots=None, memory=None)
            return _Answer({"grant": row, "client_id": "remote-1", "client_secret": REMOTE_SECRET})
        if url.path == "/v1/crew/owner/grants":
            assert method == "GET"
            return _Answer(self._listed(urllib.parse.parse_qs(url.query)))
        if self.fail_change is not None:
            raise self.fail_change
        parts = url.path.split("/")
        grant_id = parts[5]
        row = self.grants.get(grant_id)
        if parts[6:] == ["renew"]:
            self.made.append(json.loads(req.data))
            return _Answer({"grant": row, "client_id": "remote-1", "client_secret": REMOTE_SECRET})
        if method == "DELETE" and len(parts) == 6:
            if row is None and grant_id not in self.revoked:
                raise _refusal(req, 404, "not_found", "no such grant, or it has expired")
            self.grants.pop(grant_id, None)
            self.revoked.add(grant_id)
            return _Answer({"id": grant_id, "object": "grant", "deleted": True})
        if row is None:
            raise _refusal(
                req, 404, "not_found", "no such grant, or it has been revoked or has expired"
            )
        if method == "PATCH" and len(parts) == 6:
            assert json.loads(req.data) == {"status": "paused"}
            if row["status"] == "active":
                row.update(status="paused", pause={"by": "user", "at": NOW})
            return _Answer(row)
        assert method == "POST" and parts[6:] == ["resume"] and req.data is None
        if (row["pause"] or {}).get("by") == "app_off":
            raise _refusal(
                req, 409, "app_off", "the App is turned off; turn it on to resume its grant"
            )
        row.update(status="active", pause=None)
        return _Answer(row)

    def _listed(self, query: dict[str, list[str]]) -> dict[str, Any]:
        assert query["limit"] == ["100"]
        wanted = query.get("status", [None])[0]
        rows = [r for r in self.grants.values() if wanted in (None, r["status"])]
        if "after" in query:
            ids = [r["id"] for r in rows]
            rows = rows[ids.index(query["after"][0]) + 1 :]
        data = rows[: self.page]
        return {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": len(rows) > self.page,
        }

    def calls(self) -> list[tuple[str, str]]:
        """Every request but the mints: method and path with its query."""
        return [
            (req.get_method(), req.full_url.split(f":{PORT}", 1)[1])
            for req in self.sent
            if "/api/token/local" not in req.full_url
        ]

    def changes(self) -> list[tuple[str, str]]:
        return [call for call in self.calls() if call[0] != "GET"]


@pytest.fixture
def gateway(monkeypatch) -> _Gateway:
    gateway = _Gateway()
    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", gateway.urlopen)
    monkeypatch.setattr(cli_grants, "read_local_secret", lambda port, dial_host=None: SECRET)
    monkeypatch.setattr(cli_grants, "resolve_client_port", lambda port: PORT)
    ManualClock(start=float(NOW)).install(monkeypatch, cli_grants_held)
    return gateway


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch) -> Mock:
    trail = Mock(spec=["log_api_access"])
    _floor_monkeypatch.setattr("kiro_crew.sel.sel", lambda: trail)
    return trail


@pytest.fixture
def person(monkeypatch) -> dict[str, Any]:
    """A person at an interactive terminal, outside any agent session, who types
    ``person["types"]`` at a question."""
    seat: dict[str, Any] = {"types": "y", "asked": []}
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: True)
    monkeypatch.setattr("kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity())

    def _input(prompt: str = "") -> str:
        seat["asked"].append(prompt)
        if isinstance(seat["types"], BaseException):
            raise seat["types"]
        if isinstance(seat["types"], list):
            return str(seat["types"].pop(0))
        return str(seat["types"])

    monkeypatch.setattr("builtins.input", _input)
    return seat


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_gateway.register_grants_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["grants", *argv])


def _run(*argv: str) -> int:
    return cli_grants.run(_parse(*argv))


def _denied(audit: Mock) -> list[tuple[str, str, str]]:
    """The ``denied`` rows these commands wrote: operation, resources, reason."""
    rows = [call.kwargs for call in audit.log_api_access.call_args_list]
    assert all(row["caller"] == "cli" and row["source"] == "cli" for row in rows)
    assert all(row["outcome"] == "denied" for row in rows)
    return [(row["operation"], row["resources"], row["error"]) for row in rows]


# -- list -----------------------------------------------------------------------------


def test_list_prints_each_grant_as_one_row(gateway, capsys) -> None:
    assert _run("list") == 0
    head, first, second, third, fourth = capsys.readouterr().out.splitlines()
    assert head.split() == [
        "GRANT",
        "KIND",
        "APP",
        "CLIENT",
        "ID",
        "STATUS",
        "SCOPES",
        "BOTS",
        "MEMORY",
        "EXPIRES",
        "IN",
    ]
    assert first.split() == [
        NOTELY,
        "local",
        "Notely",
        "notely-desktop",
        "active",
        "responses:write",
        "bots:chat",
        "reviewer",
        "read",
        "30",
        "d",
    ]
    assert second.split()[-3:] == ["-", "30", "d"]
    assert third.split()[:5] == [SKETCH, "local", "Sketch", "sketch-cli", "paused"]
    # An installed App's grant has no expiry; it is not said to have run out.
    assert fourth.split() == [BOARD, "installed", "Board", "board", "active", "bots:read"] + [
        "reviewer",
        "-",
        "never",
    ]


def test_the_list_names_the_bots_an_app_made_beside_the_ticked_ones(gateway, capsys) -> None:
    gateway.grants[BOARD]["bots"] = {
        "mode": "selected",
        "ids": ["reviewer"],
        "app_created_ids": ["triager"],
    }
    assert _run("list") == 0
    assert "reviewer triager" in capsys.readouterr().out


def test_list_as_json_is_the_routes_rows(gateway, capsys) -> None:
    assert _run("list", "--json") == 0
    assert json.loads(capsys.readouterr().out) == list(gateway.grants.values())


def test_list_reads_every_page(gateway, capsys) -> None:
    gateway.page = 1
    assert _run("list", "--json") == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)] == [
        NOTELY,
        NOTELY_TWO,
        SKETCH,
        BOARD,
    ]
    assert gateway.calls() == [
        ("GET", "/v1/crew/owner/grants?limit=100"),
        ("GET", f"/v1/crew/owner/grants?limit=100&after={NOTELY}"),
        ("GET", f"/v1/crew/owner/grants?limit=100&after={NOTELY_TWO}"),
        ("GET", f"/v1/crew/owner/grants?limit=100&after={SKETCH}"),
    ]


def test_list_can_name_one_status(gateway, capsys) -> None:
    assert _run("list", "--status", "paused", "--json") == 0
    assert [row["id"] for row in json.loads(capsys.readouterr().out)] == [SKETCH]
    assert gateway.calls() == [("GET", "/v1/crew/owner/grants?limit=100&status=paused")]


def test_no_grant_is_said_on_stderr_and_is_no_error(gateway, capsys) -> None:
    gateway.grants.clear()
    assert _run("list") == 0
    out = capsys.readouterr()
    assert (out.out, out.err) == ("", "No grant.\n")


def test_list_runs_from_a_pipe_in_an_agent_session(gateway, monkeypatch, audit, capsys) -> None:
    """``list`` only reads, as ``requests`` and ``show`` do, and those two run there."""
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    monkeypatch.setattr(
        "kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity(session_key="chat-1")
    )
    assert _run("list") == 0
    assert NOTELY in capsys.readouterr().out
    assert audit.log_api_access.call_args_list == []


def test_list_shows_an_apps_text_as_one_safe_line(gateway, capsys) -> None:
    gateway.grants[NOTELY]["app"]["name"] = "No\x1b[31mtely\nGRANT\tx\u202e"
    assert _run("list") == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out and "\t" not in out
    assert len(out.splitlines()) == 5


def test_no_command_prints_the_credential(gateway, person, capsys, caplog) -> None:
    for argv in (("list",), ("list", "--json"), ("pause", NOTELY), ("revoke", NOTELY, "--yes")):
        assert _run(*argv) == 0
    out = capsys.readouterr()
    assert CREDENTIAL not in out.out + out.err + caplog.text
    assert SECRET not in out.out + out.err + caplog.text


def test_a_list_that_never_ends_is_refused(gateway, monkeypatch, capsys) -> None:
    gateway.page = 1
    monkeypatch.setattr(cli_grants_held, "_PAGES_MAX", 2)
    assert _run("list") == 1
    assert "the list was not read to its end" in capsys.readouterr().err


@pytest.mark.parametrize("last_id", [None, "a/b", "x&status=revoked", 7])
def test_a_next_page_the_list_does_not_name_is_refused(gateway, monkeypatch, last_id) -> None:
    gateway.page = 1
    listed = gateway._listed
    monkeypatch.setattr(gateway, "_listed", lambda query: {**listed(query), "last_id": last_id})
    assert _run("list") == 1
    assert len(gateway.calls()) == 1


# -- pause, resume, revoke: what is sent ----------------------------------------------


def test_pause_sends_the_routes_pause(gateway, person, audit, capsys) -> None:
    assert _run("pause", NOTELY) == 0
    assert capsys.readouterr().out == f"Paused {NOTELY}.\n"
    assert gateway.changes() == [("PATCH", f"/v1/crew/owner/grants/{NOTELY}")]
    assert gateway.grants[NOTELY]["status"] == "paused"
    assert gateway.grants[NOTELY_TWO]["status"] == "active"
    assert person["asked"] == []
    assert audit.log_api_access.call_args_list == []


def test_pausing_a_paused_grant_changes_nothing(gateway, person, audit, capsys) -> None:
    assert _run("pause", SKETCH) == 0
    assert capsys.readouterr().out == f"{SKETCH} is already paused.\n"
    assert gateway.changes() == []
    assert audit.log_api_access.call_args_list == []


def test_resume_shows_the_grant_asks_and_sends(gateway, person, audit, capsys) -> None:
    assert _run("resume", SKETCH) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"Grant {SKETCH}  (paused)"
    assert "App           Sketch   (reported by the app, not verified)" in out
    assert out.endswith(f"Resumed {SKETCH}.\n")
    assert person["asked"] == ["\nResume this grant? [y/N] "]
    assert gateway.changes() == [("POST", f"/v1/crew/owner/grants/{SKETCH}/resume")]
    assert gateway.grants[SKETCH]["status"] == "active"
    assert audit.log_api_access.call_args_list == []


def test_resuming_an_active_grant_changes_nothing(gateway, person, audit, capsys) -> None:
    assert _run("resume", NOTELY) == 0
    assert capsys.readouterr().out == f"{NOTELY} is already active.\n"
    assert gateway.changes() == [] and person["asked"] == []
    assert audit.log_api_access.call_args_list == []


def test_revoke_shows_the_grant_asks_and_sends(gateway, person, audit, capsys) -> None:
    assert _run("revoke", NOTELY) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"Grant {NOTELY}  (active)"
    assert "Scopes        responses:write, bots:chat" in out
    assert "Bots          reviewer" in out
    assert out.endswith(f"Revoked {NOTELY}. This cannot be undone; the app has to ask again.\n")
    assert person["asked"] == ["\nRevoke this grant? It cannot be undone. [y/N] "]
    assert gateway.changes() == [("DELETE", f"/v1/crew/owner/grants/{NOTELY}")]
    assert sorted(gateway.grants) == [BOARD, NOTELY_TWO, SKETCH]
    assert audit.log_api_access.call_args_list == []


def test_revoke_of_a_paused_grant_is_sent(gateway, person) -> None:
    assert _run("revoke", SKETCH, "--yes") == 0
    assert gateway.changes() == [("DELETE", f"/v1/crew/owner/grants/{SKETCH}")]
    assert SKETCH not in gateway.grants


@pytest.mark.parametrize("verb", ["resume", "revoke"])
def test_a_change_the_owner_confirmed_is_sent_with_a_credential_minted_after_the_answer(
    gateway, person, verb
) -> None:
    """The owner may read the grant for longer than the two minutes a credential lives."""
    mints_at_the_question: list[int] = []

    def _mints() -> int:
        return sum("/api/token/local" in req.full_url for req in gateway.sent)

    class _Yes(str):
        def __str__(self) -> str:
            mints_at_the_question.append(_mints())
            return "y"

    person["types"] = _Yes("y")
    assert _run(verb, SKETCH) == 0
    assert mints_at_the_question == [1]
    assert _mints() == 2
    last_mint = max(i for i, req in enumerate(gateway.sent) if "/api/token/local" in req.full_url)
    assert [req.get_method() for req in gateway.sent[last_mint + 1 :]] == [
        "POST" if verb == "resume" else "DELETE"
    ]


@pytest.mark.parametrize("verb", ["resume", "revoke"])
def test_yes_skips_only_the_question(gateway, person, verb) -> None:
    assert _run(verb, SKETCH, "--yes") == 0
    assert person["asked"] == []
    assert len(gateway.changes()) == 1


def test_a_revoked_grant_revoked_again_gets_the_routes_answer(gateway, person, capsys) -> None:
    assert _run("revoke", NOTELY, "--yes") == 0
    assert _run("revoke", NOTELY, "--yes") == 0
    # The list does not hold a revoked grant, so the second time its kind is not known.
    assert capsys.readouterr().out.splitlines() == [
        f"Revoked {NOTELY}. This cannot be undone; the app has to ask again.",
        f"Revoked {NOTELY}. This cannot be undone.",
    ]
    assert len(gateway.changes()) == 2


def test_an_installed_apps_grant_is_shown_with_its_kind_and_no_expiry(
    gateway, person, capsys
) -> None:
    gateway.grants[BOARD].update(status="paused", pause={"by": "user", "at": NOW - 60})
    assert _run("resume", BOARD) == 0
    out = capsys.readouterr().out
    assert "  Kind          installed" in out
    assert "  Expires in    never" in out
    assert out.endswith(f"Resumed {BOARD}.\n")


#: What the owner reads about an installed App after a revoke, and before one is asked.
BOARD_REVOKED = (
    "Revoking does not turn the App on or off. The App gets a new grant the next time it "
    'is enabled while "Let installed Apps chat with your Bots" is on in Settings > Security: '
    "press Enable on the App's page in the dashboard (Disable first if the App is on), "
    "or run: kirocrew app enable board"
)
#: What the owner reads about a grant its App's disable paused.
BOARD_APP_OFF = (
    "This grant is paused because its App was turned off. It resumes when the App is "
    'enabled while "Let installed Apps chat with your Bots" is on in Settings > Security.'
)
#: Every state an installed grant's row can be in. The row says neither whether the App
#: is on nor whether the feature preview is on, so one row stands for each of those.
BOARD_STATES = {
    "active": {"status": "active", "pause": None},
    "paused by the owner": {"status": "paused", "pause": {"by": "user", "at": NOW - 60}},
    "paused by the App's disable": {
        "status": "paused",
        "pause": {"by": "app_off", "at": NOW - 60},
    },
}
#: Words that would claim the App is on, is off, or that a step works whatever the preview.
STATE_CLAIMS = ("stays enabled", "The App is off", "Disable, then Enable")


def test_revoking_an_installed_apps_grant_says_what_gives_it_one_again(
    gateway, person, capsys
) -> None:
    """An installed App never asks: every owner enable makes its grant, and nothing else."""
    assert _run("revoke", BOARD) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    # Before the question, after the summary; then again in the line after the revoke.
    assert lines.index("  Kind          installed") < lines.index(BOARD_REVOKED)
    assert out.endswith(f"Revoked {BOARD}. This cannot be undone. {BOARD_REVOKED}\n")
    assert person["asked"] == ["\nRevoke this grant? It cannot be undone. [y/N] "]


def test_revoke_with_yes_of_an_installed_apps_grant_says_it_after(gateway, person, capsys) -> None:
    assert _run("revoke", BOARD, "--yes") == 0
    assert capsys.readouterr().out == (f"Revoked {BOARD}. This cannot be undone. {BOARD_REVOKED}\n")
    assert person["asked"] == []


def test_pausing_a_grant_paused_because_its_app_is_off_says_what_resumes_it(
    gateway, person, audit, capsys
) -> None:
    gateway.grants[BOARD].update(status="paused", pause={"by": "app_off", "at": NOW - 60})
    assert _run("pause", BOARD) == 0
    assert capsys.readouterr().out == (f"{BOARD} is already paused. {BOARD_APP_OFF}\n")
    assert gateway.changes() == [] and audit.log_api_access.call_args_list == []


def test_an_installed_grant_the_owner_paused_is_only_said_to_be_paused(
    gateway, person, capsys
) -> None:
    gateway.grants[BOARD].update(status="paused", pause={"by": "user", "at": NOW - 60})
    assert _run("pause", BOARD) == 0
    assert capsys.readouterr().out == f"{BOARD} is already paused.\n"


def test_an_installed_grants_names_are_not_marked_as_the_apps_report(
    gateway, person, capsys
) -> None:
    """The gateway sets an installed grant's name from the manifest and its id itself."""
    person["types"] = "n"
    assert _run("revoke", BOARD) == 1
    out = capsys.readouterr().out
    assert "  App           Board   (from the App's manifest)" in out
    assert "  Client ID     board   (the App's installed name)" in out
    assert "not verified" not in out


def test_a_local_grants_names_keep_the_mark(gateway, person, capsys) -> None:
    person["types"] = "n"
    assert _run("revoke", NOTELY) == 1
    out = capsys.readouterr().out
    assert "  App           Notely   (reported by the app, not verified)" in out
    assert "  Client ID     notely-desktop   (reported by the app, not verified)" in out


def test_resuming_an_installed_apps_grant_says_nothing_of_a_revoke(gateway, person, capsys) -> None:
    gateway.grants[BOARD].update(status="paused", pause={"by": "user", "at": NOW - 60})
    assert _run("resume", BOARD) == 0
    out = capsys.readouterr().out
    assert "Revoking" not in out and "app enable" not in out


def test_pausing_an_installed_apps_grant_says_how_it_is_resumed(
    gateway, person, audit, capsys
) -> None:
    """An enable does not end a pause the owner made; only the Owner resume route does."""
    assert _run("pause", BOARD) == 0
    assert capsys.readouterr().out == (
        f"Paused {BOARD}. Pausing does not turn the App off. Turning the App off and on "
        f"does not resume this grant; resume it with: kirocrew grants resume {BOARD}\n"
    )
    assert person["asked"] == []
    assert gateway.changes() == [("PATCH", f"/v1/crew/owner/grants/{BOARD}")]


def test_an_installed_grant_with_no_app_name_points_at_its_page(gateway, person, capsys) -> None:
    gateway.grants[BOARD]["client_id"] = ""
    assert _run("revoke", BOARD, "--yes") == 0
    assert capsys.readouterr().out == (
        f"Revoked {BOARD}. This cannot be undone. "
        + BOARD_REVOKED.replace(", or run: kirocrew app enable board", ".")
        + "\n"
    )


@pytest.mark.parametrize("kind", ["remote", None, ["installed"]])
def test_a_grant_of_no_known_kind_is_only_said_to_be_final(gateway, person, capsys, kind) -> None:
    gateway.grants[NOTELY]["kind"] = kind
    assert _run("revoke", NOTELY, "--yes") == 0
    assert capsys.readouterr().out == f"Revoked {NOTELY}. This cannot be undone.\n"


def test_a_grant_the_list_does_not_hold_is_still_asked_about(gateway, person, capsys) -> None:
    person["types"] = "n"
    assert _run("revoke", UNKNOWN) == 1
    out = capsys.readouterr()
    assert out.out.splitlines()[0] == f"{UNKNOWN} is not among the grants that work now."
    assert out.err == "Error: not confirmed; nothing changed\n"
    assert gateway.changes() == []


# -- pause, resume, revoke: what stops them -------------------------------------------


def test_resuming_a_grant_paused_because_its_app_is_off_gets_the_routes_refusal(
    gateway, person, audit, capsys
) -> None:
    """The route refuses before it writes, so the resume is known not to be done."""
    gateway.grants[BOARD].update(status="paused", pause={"by": "app_off", "at": NOW - 60})
    assert _run("resume", BOARD, "--yes") == 1
    assert capsys.readouterr().err == (
        "Error: gateway refused (HTTP 409 app_off): the App is turned off; turn it on to "
        "resume its grant\n"
    )
    assert gateway.grants[BOARD]["status"] == "paused"
    assert _denied(audit) == [("cli_grants.resume", f"grant={BOARD}", "gateway-refused")]


@pytest.mark.parametrize("verb", CHANGES)
def test_a_list_the_gateway_fails_to_give_stops_the_change_unsent(
    gateway, person, audit, monkeypatch, capsys, verb
) -> None:
    def _fails(_query: Any) -> Any:
        raise urllib.error.HTTPError(
            "http://127.0.0.1", 503, "x", {}, io.BytesIO(b"{}")  # type: ignore[arg-type]
        )

    monkeypatch.setattr(gateway, "_listed", _fails)
    assert _run(verb, NOTELY, *(() if verb == "pause" else ("--yes",))) == 1
    assert "may have been done" not in capsys.readouterr().err
    assert gateway.changes() == []
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={NOTELY}", "gateway-error")]


@pytest.mark.parametrize("verb", CHANGES)
def test_a_change_the_owner_interrupts_before_it_is_sent_is_audited(
    gateway, person, audit, monkeypatch, verb
) -> None:
    def _interrupted(*_args: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli_grants_held, "_grants", _interrupted)
    with pytest.raises(KeyboardInterrupt):
        _run(verb, NOTELY, *(() if verb == "pause" else ("--yes",)))
    assert gateway.changes() == []
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={NOTELY}", "interrupted")]


@pytest.mark.parametrize("verb", CHANGES)
@pytest.mark.parametrize("stopped", [KeyboardInterrupt(), SystemExit(1)])
def test_a_change_the_owner_stops_waiting_for_is_said_to_be_unknown(
    gateway, person, audit, capsys, verb, stopped
) -> None:
    grant_id = SKETCH if verb == "resume" else NOTELY
    gateway.fail_change = stopped
    with pytest.raises(type(stopped)):
        _run(verb, grant_id, *(() if verb == "pause" else ("--yes",)))
    assert capsys.readouterr().err == (
        f"Stopped; the {verb} was not confirmed, so it may have been done. "
        "Check with: kirocrew grants list\n"
    )
    assert audit.log_api_access.call_args_list == []


@pytest.mark.parametrize("verb, yes", ASKED)
def test_a_change_does_not_run_from_an_agent_session(
    gateway, person, audit, monkeypatch, capsys, verb, yes
) -> None:
    monkeypatch.setattr(
        "kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity(session_key="chat-1")
    )
    assert _run(verb, NOTELY, *yes) == 1
    assert capsys.readouterr().err == (
        f"Error: `kirocrew grants {verb}` does not run from an agent session's shell; "
        "nothing changed. Run it in your own terminal.\n"
    )
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={NOTELY}", "agent-session")]


@pytest.mark.parametrize("verb", CHANGES)
def test_a_change_does_not_run_when_the_session_cannot_be_told(
    gateway, person, audit, monkeypatch, verb
) -> None:
    monkeypatch.setattr(
        "kiro_crew.mcp_caller.resolve_own_identity", lambda: OwnIdentity(failed=True)
    )
    assert _run(verb, NOTELY) == 1
    assert gateway.sent == []
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={NOTELY}", "agent-session")]


@pytest.mark.parametrize("verb, yes", ASKED)
def test_a_change_needs_an_interactive_terminal(
    gateway, person, audit, monkeypatch, capsys, verb, yes
) -> None:
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    assert _run(verb, NOTELY, *yes) == 1
    assert capsys.readouterr().err == (
        f"Error: `kirocrew grants {verb}` changes a grant, so it needs an interactive "
        "terminal; nothing changed.\n"
    )
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={NOTELY}", "no-terminal")]


@pytest.mark.parametrize("verb", ["resume", "revoke"])
@pytest.mark.parametrize("typed", ["", "n", "no", "yess", EOFError(), KeyboardInterrupt()])
def test_a_change_that_is_not_confirmed_is_not_sent(
    gateway, person, audit, capsys, verb, typed
) -> None:
    person["types"] = typed
    assert _run(verb, SKETCH) == 1
    assert capsys.readouterr().err == "Error: not confirmed; nothing changed\n"
    assert gateway.changes() == []
    assert gateway.grants[SKETCH]["status"] == "paused"
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={SKETCH}", "not-confirmed")]


@pytest.mark.parametrize("verb", CHANGES)
@pytest.mark.parametrize("grant_id", ["../grant-requests", "a/b", "grt_1?x=1", "grt 1", "é"])
def test_an_id_that_is_not_one_path_segment_is_refused(
    gateway, person, audit, capsys, verb, grant_id
) -> None:
    assert _run(verb, grant_id) == 1
    assert capsys.readouterr().err == "Error: that is not a grant id\n"
    assert gateway.sent == []
    assert [row[2] for row in _denied(audit)] == ["bad-grant-id"]


@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_a_grant_nobody_has_gets_the_routes_refusal(gateway, person, audit, capsys, verb) -> None:
    assert _run(verb, UNKNOWN, *(("--yes",) if verb == "resume" else ())) == 1
    assert capsys.readouterr().err == (
        "Error: gateway refused (HTTP 404 not_found): no such grant, or it has been "
        "revoked or has expired\n"
    )
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={UNKNOWN}", "gateway-refused")]


def test_revoke_of_a_grant_nobody_has_gets_the_routes_refusal(
    gateway, person, audit, capsys
) -> None:
    assert _run("revoke", UNKNOWN, "--yes") == 1
    assert capsys.readouterr().err == (
        "Error: gateway refused (HTTP 404 not_found): no such grant, or it has expired\n"
    )
    assert _denied(audit) == [("cli_grants.revoke", f"grant={UNKNOWN}", "gateway-refused")]


@pytest.mark.parametrize("verb", CHANGES)
def test_a_change_whose_answer_is_lost_says_the_outcome_is_unknown(
    gateway, person, audit, capsys, verb
) -> None:
    grant_id = SKETCH if verb == "resume" else NOTELY
    gateway.fail_change = ConnectionResetError("reset while the gateway answered")
    assert _run(verb, grant_id, *(() if verb == "pause" else ("--yes",))) == 1
    err = capsys.readouterr().err
    assert f"the {verb} was not confirmed, so it may have been done" in err
    assert "Check with: kirocrew grants list" in err
    assert audit.log_api_access.call_args_list == []


@pytest.mark.parametrize("verb", CHANGES)
def test_a_server_error_at_the_change_is_not_written_as_denied(
    gateway, person, audit, capsys, verb
) -> None:
    grant_id = SKETCH if verb == "resume" else NOTELY
    gateway.fail_change = urllib.error.HTTPError(
        "http://127.0.0.1", 503, "x", {}, io.BytesIO(b"{}")  # type: ignore[arg-type]
    )
    assert _run(verb, grant_id, *(() if verb == "pause" else ("--yes",))) == 1
    assert "it may have been done" in capsys.readouterr().err
    assert audit.log_api_access.call_args_list == []


# -- create-remote --------------------------------------------------------------------

NAME = "build host"
CREATE = ("create-remote", NAME, "--scope", "responses:write", "--scope", "approvals:answer")


def test_the_terms_of_bots_manage_say_it_reads_any_bot() -> None:
    """``GET /v1/crew/owner/bots/{slug}`` answers for a Bot it did not make too."""
    terms = "\n".join(cli_grants_held._remote_terms(NAME, 30, ["bots:manage"]))
    assert "bots:manage: read any Bot by name; make Bots, and change or delete only those" in terms


def test_the_terms_of_bots_restart_say_all_that_a_restart_stops() -> None:
    terms = " ".join(" ".join(cli_grants_held._remote_terms(NAME, 30, ["bots:restart"])).split())
    assert (
        "A restart stops the turn that runs there, also one that you started, rejects the "
        "approvals it waits for, withdraws its questions, and stops the sub-agents and background "
        "jobs of that chat. A command that the engine no longer controls and a workflow of the "
        "engine can go on, and a file that was being written can be left half written"
    ) in terms


def test_a_scope_without_the_one_it_needs_is_refused_before_the_owner_is_asked(
    gateway, person, audit, capsys
) -> None:
    for scope in sorted(cli_grants.REMOTE_NEEDS_MANAGE):
        audit.log_api_access.reset_mock()
        person["types"] = NAME
        assert _run("create-remote", NAME, "--scope", "owner:read", "--scope", scope) == 1
        said = capsys.readouterr()
        assert f"{scope} can be given only together with bots:manage" in said.err
        assert "--scope bots:manage" in said.err and "It may" not in said.out
        assert person["asked"] == [] and gateway.sent == []
        assert _denied(audit) == [("cli_grants.create-remote", f"name={NAME}", "needs-manage")]
        assert _run("create-remote", NAME, "--scope", "bots:manage", "--scope", scope) == 0
        assert gateway.made.pop()["scopes"] == ["bots:manage", scope]
        person["asked"].clear()
        gateway.sent.clear()
        capsys.readouterr()


def test_create_remote_shows_the_terms_asks_for_the_name_and_prints_the_secret_once(
    gateway, person, audit, capsys
) -> None:
    person["types"] = NAME
    assert _run(*CREATE, "--scope", "responses:write") == 0
    out = capsys.readouterr().out
    assert f"  Name     {NAME}" in out and "  Ends in  30 d" in out
    assert "    responses:write: run turns with any of your Bots" in out
    assert (
        "    approvals:answer: read every approval here and allow or deny it, also sub-agent and "
        "workflow\n      starts; one that only the dashboard may allow, it can deny\n"
    ) in out
    assert "a start it approved goes on" in out
    assert "bots:manage" not in out and "owner:read" not in out
    assert (
        "it can also allow the tools of its own turns, except\n"
        "one that only the dashboard may allow.\n"
    ) in out
    assert person["asked"] == ["\nType the name again to make it: "]
    assert gateway.made == [
        {
            "kind": "owner_remote",
            "client_name": NAME,
            "scopes": ["responses:write", "approvals:answer"],
            "expires_in_days": 30,
        }
    ]
    assert out.count(REMOTE_SECRET) == 1
    assert out.endswith(f"To end it: kirocrew grants revoke {REMOTE}\n")
    assert CREDENTIAL not in out and SECRET not in out
    assert audit.log_api_access.call_args_list == []


@pytest.mark.parametrize("scopes", [CREATE[2:4], CREATE[2:]])
def test_the_owner_reads_what_needs_no_approval_before_confirming(
    gateway, person, audit, capsys, scopes
) -> None:
    person["types"] = ""  # stops at the question, so all of this was printed before it
    assert _run("create-remote", NAME, *scopes) == 1
    assert gateway.sent == []
    assert (
        "With responses:write alone it can already make a Bot use, without asking, every\n"
        "tool you have approved in advance: in the agent's settings, in a hook, or with\n"
        "Trust. A Bot with no approval mode set is on Trust. While YOLO is on, whoever has\n"
        "the secret can use nearly every tool here without asking. That can include running\n"
        "commands and reading files, so what a Bot can read here may be sent out. Give it the\n"
        "fewest scopes and days that do, and revoke it when it is no longer used.\n"
        "Any other tool waits for an answer.\n"
    ) in capsys.readouterr().out


def test_create_remote_says_who_answers_when_the_credential_cannot(gateway, person, capsys) -> None:
    person["types"] = NAME
    assert _run("create-remote", NAME, "--scope", "responses:write") == 0
    out = capsys.readouterr().out
    assert "Without approvals:answer only you can answer" in out
    assert "give it both scopes" in out and "it can also allow" not in out


@pytest.mark.parametrize("typed", ["", "y", "yes", "build", EOFError(), KeyboardInterrupt()])
def test_create_remote_is_not_sent_unless_the_name_is_typed_again(
    gateway, person, audit, capsys, typed
) -> None:
    person["types"] = typed
    assert _run(*CREATE) == 1
    assert capsys.readouterr().err == "Error: not confirmed; nothing was made\n"
    assert gateway.sent == []
    assert _denied(audit) == [("cli_grants.create-remote", f"name={NAME}", "not-confirmed")]


@pytest.mark.parametrize("typed", [" build host ", "build  host", "build\thost"])
def test_create_remote_takes_the_name_as_it_reads_on_screen(gateway, person, typed) -> None:
    person["types"] = typed
    assert _run(*CREATE) == 0
    assert gateway.sent


@pytest.mark.parametrize("identity", [OwnIdentity(session_key="chat-1"), OwnIdentity(failed=True)])
def test_create_remote_does_not_run_from_an_agent_session(
    gateway, person, audit, monkeypatch, capsys, identity
) -> None:
    monkeypatch.setattr("kiro_crew.mcp_caller.resolve_own_identity", lambda: identity)
    assert _run(*CREATE) == 1
    assert "does not run from an agent session's shell; nothing was made" in capsys.readouterr().err
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [("cli_grants.create-remote", f"name={NAME}", "agent-session")]


def test_create_remote_needs_an_interactive_terminal(
    gateway, person, audit, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    assert _run(*CREATE) == 1
    assert "needs an interactive terminal; nothing was made" in capsys.readouterr().err
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [("cli_grants.create-remote", f"name={NAME}", "no-terminal")]


@pytest.mark.parametrize("days", ["0", "-1", "91"])
def test_create_remote_refuses_days_the_route_refuses(gateway, person, audit, capsys, days) -> None:
    assert _run(*CREATE, f"--days={days}") == 1
    assert capsys.readouterr().err == "Error: --days must be 1 to 90\n"
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [("cli_grants.create-remote", f"name={NAME}", "bad-days")]


def test_the_row_of_a_refused_create_holds_the_longest_name_whole(gateway, person, audit) -> None:
    from kiro_crew.dashboard import local_authorization as la

    name = "n" * la.CLIENT_NAME_MAX
    assert _run("create-remote", name, "--scope", "responses:write", "--days=0") == 1
    assert _denied(audit) == [("cli_grants.create-remote", f"name={name}", "bad-days")]
    # A longer one is cut there, and an id is cut at its own shorter limit.
    assert cli_grants._audit_text(name + "n", "name") == name
    assert cli_grants._audit_text(name, "grant") == "n" * 64


def test_create_remote_the_gateway_refuses_is_audited(gateway, person, audit, capsys) -> None:
    person["types"] = NAME
    body = {"error": {"code": "invalid_request", "message": "no"}}
    gateway.fail_change = urllib.error.HTTPError(
        "http://127.0.0.1", 400, "x", {}, io.BytesIO(json.dumps(body).encode())  # type: ignore[arg-type]
    )
    assert _run(*CREATE) == 1
    assert "may have been made" not in capsys.readouterr().err
    assert _denied(audit) == [("cli_grants.create-remote", f"name={NAME}", "gateway-refused")]


def test_create_remote_whose_answer_is_lost_says_the_outcome_is_unknown(
    gateway, person, audit, capsys
) -> None:
    person["types"] = NAME
    gateway.fail_change = ConnectionResetError("reset while the gateway answered")
    assert _run(*CREATE) == 1
    err = capsys.readouterr().err
    assert "the credential may have been made, and its secret is lost" in err
    assert "kirocrew grants list" in err
    assert audit.log_api_access.call_args_list == []


def test_create_remote_shows_a_name_as_one_safe_line(gateway, person, capsys) -> None:
    person["types"] = "no"
    assert _run("create-remote", "a\x1b[31mb\nc", "--scope", "owner:read") == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\nc" not in out


@pytest.mark.parametrize(
    "argv",
    [
        ("create-remote", NAME),
        ("create-remote", NAME, "--scope", "cards:answer"),
        ("create-remote", NAME, "--scope", "bots:chat"),
        (*CREATE, "--yes"),
        (*CREATE, "--day", "3"),
    ],
)
def test_create_remote_takes_no_other_scope_no_yes_and_no_abbreviation(argv) -> None:
    with pytest.raises(SystemExit) as exc:
        _parse(*argv)
    assert exc.value.code == 2


# -- renew-remote ---------------------------------------------------------------------

RENEW = ("renew-remote", REMOTE)


@pytest.fixture
def remote(gateway) -> dict[str, Any]:
    """A credential made with ``create-remote``, expired, as the list holds it."""
    row = _grant(
        REMOTE,
        kind="owner_remote",
        client_id="remote-1",
        app={"name": NAME, "icon_url": None},
        scopes=["responses:write", "owner:read"],
        bots={"mode": "all"},
        memory=None,
        expires_at=NOW - 60,
    )
    gateway.grants[REMOTE] = row
    return row


def test_renew_remote_shows_the_credential_asks_for_its_name_and_prints_the_new_secret(
    gateway, remote, person, audit, capsys
) -> None:
    person["types"] = [REMOTE, NAME]
    assert _run(*RENEW, "--days", "60") == 0
    out = capsys.readouterr().out
    assert f"  Name     {NAME}" in out and "  Ends in  60 d" in out
    assert "    responses:write: " in out and "    owner:read: " in out
    assert "Its old secret and the tokens made with it stop working at once." in out
    assert "paused" not in out
    assert person["asked"] == [
        "Type the credential's id again to look it up and renew it: ",
        "\nType the name again to renew it: ",
    ]
    assert gateway.changes() == [("POST", f"/v1/crew/owner/grants/{REMOTE}/renew")]
    assert gateway.made == [{"expires_in_days": 60}]
    assert f"Renewed {REMOTE}. " in out and out.count(REMOTE_SECRET) == 1
    assert CREDENTIAL not in out and SECRET not in out
    assert audit.log_api_access.call_args_list == []


def test_renew_remote_of_a_paused_credential_says_it_stays_paused(
    gateway, remote, person, capsys
) -> None:
    remote["status"], person["types"] = "paused", [REMOTE, NAME]
    assert _run(*RENEW) == 0
    assert "It is paused and stays paused until you resume it." in capsys.readouterr().out


@pytest.mark.parametrize("typed", ["", "grt_other", EOFError()])
def test_renew_remote_asks_for_the_id_before_any_owner_token_is_made(
    gateway, remote, person, audit, typed, monkeypatch
) -> None:
    def no_mint(port):
        raise AssertionError("an owner token was minted before the id was typed")

    monkeypatch.setattr(cli_grants, "_credential", no_mint)
    person["types"] = typed
    assert _run(*RENEW) == 1
    assert gateway.sent == []
    assert person["asked"] == ["Type the credential's id again to look it up and renew it: "]
    assert _denied(audit) == [("cli_grants.renew-remote", f"grant={REMOTE}", "not-confirmed")]


@pytest.mark.parametrize("identity", [OwnIdentity(session_key="chat-1"), OwnIdentity(failed=True)])
def test_renew_remote_does_not_run_from_an_agent_session(
    gateway, remote, person, audit, monkeypatch, capsys, identity
) -> None:
    monkeypatch.setattr("kiro_crew.mcp_caller.resolve_own_identity", lambda: identity)
    assert _run(*RENEW) == 1
    assert "agent session's shell; nothing was renewed" in capsys.readouterr().err
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [("cli_grants.renew-remote", f"grant={REMOTE}", "agent-session")]


def test_renew_remote_needs_an_interactive_terminal(
    gateway, remote, person, audit, monkeypatch
) -> None:
    monkeypatch.setattr(cli_grants, "_interactive_terminal", lambda: False)
    assert _run(*RENEW) == 1
    assert gateway.sent == [] and person["asked"] == []
    assert _denied(audit) == [("cli_grants.renew-remote", f"grant={REMOTE}", "no-terminal")]


@pytest.mark.parametrize(
    ("argv", "typed", "reason"),
    [
        (RENEW, "yes", "not-confirmed"),
        (RENEW, [REMOTE, "yes"], "not-confirmed"),
        ((*RENEW, "--days=91"), NAME, "bad-days"),
        (("renew-remote", UNKNOWN), [UNKNOWN, NAME], "not-found"),
        (("renew-remote", NOTELY), [NOTELY, "Notely"], "wrong-kind"),
        (("renew-remote", "../x"), NAME, "bad-grant-id"),
    ],
)
def test_renew_remote_that_is_not_to_be_done_sends_nothing_and_is_audited(
    gateway, remote, person, audit, argv, typed, reason
) -> None:
    person["types"] = typed
    assert _run(*argv) == 1
    assert gateway.changes() == []
    assert [(row[0], row[2]) for row in _denied(audit)] == [("cli_grants.renew-remote", reason)]


def test_renew_remote_whose_answer_is_lost_says_to_run_it_again(
    gateway, remote, person, audit, capsys
) -> None:
    person["types"] = [REMOTE, NAME]
    gateway.fail_change = ConnectionResetError("reset while the gateway answered")
    assert _run(*RENEW) == 1
    err = capsys.readouterr().err
    assert "the credential may have been renewed, and its secret is lost" in err
    assert f"Run it again: kirocrew grants renew-remote {REMOTE}" in err
    assert audit.log_api_access.call_args_list == []


@pytest.mark.parametrize("status", ["active", "paused"])
@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_an_ended_remote_credential_is_not_paused_or_resumed_but_named_to_renew(
    gateway, remote, person, audit, capsys, verb, status
) -> None:
    remote["status"] = status
    assert _run(verb, REMOTE) == 1
    hint = f"{REMOTE} has ended. Renew it: kirocrew grants renew-remote {REMOTE}\n"
    assert capsys.readouterr().err == f"Error: {hint}"
    assert gateway.changes() == [] and person["asked"] == []
    assert _denied(audit) == [(f"cli_grants.{verb}", f"grant={REMOTE}", "ended")]


@pytest.mark.parametrize("status", ["active", "paused"])
def test_an_ended_remote_credential_is_shown_as_ended_and_can_be_revoked(
    gateway, remote, person, capsys, status
) -> None:
    remote["status"] = status
    assert _run("list") == 0
    line = next(row for row in capsys.readouterr().out.splitlines() if row.startswith(REMOTE))
    assert " ended " in line and status not in line
    assert _run("list", "--json") == 0
    row = next(row for row in json.loads(capsys.readouterr().out) if row["id"] == REMOTE)
    assert (row["status"], row["expires_at"]) == (status, NOW - 60)
    person["types"] = "y"
    assert _run("revoke", REMOTE) == 0
    assert f"Grant {REMOTE}  (ended)" in capsys.readouterr().out
    assert len(gateway.changes()) == 1


def test_a_remote_credential_that_has_not_ended_shows_its_own_status(
    gateway, remote, capsys
) -> None:
    remote["expires_at"] = NOW + 86400
    assert _run("list") == 0
    line = next(row for row in capsys.readouterr().out.splitlines() if row.startswith(REMOTE))
    assert " active " in line and " ended " not in line


def test_a_remote_credentials_name_is_shown_as_the_owners_own(
    gateway, remote, person, capsys
) -> None:
    assert _run("revoke", REMOTE) == 0
    out = capsys.readouterr().out
    assert f"{NAME}   (the name you gave it)" in out
    assert cli_grants._NOT_VERIFIED not in out


def test_a_remote_credential_is_shown_with_all_bots_wherever_it_is_shown(
    gateway, remote, person, capsys
) -> None:
    remote.update(status="paused", expires_at=NOW + 86400, pause={"by": "user", "at": NOW - 60})
    assert _run("list") == 0
    (row,) = [line for line in capsys.readouterr().out.splitlines() if REMOTE in line]
    assert "  responses:write owner:read  all  " in row
    person["types"] = "no"
    for verb in ("resume", "revoke"):
        _run(verb, REMOTE)
        assert "  Bots          all\n" in capsys.readouterr().out, verb


def test_owner_read_names_what_the_info_route_answers() -> None:
    assert cli_grants_held._REMOTE_MEANS["owner:read"].endswith("this Crew's id and version")


def test_every_scope_the_command_offers_is_explained_to_the_owner() -> None:
    assert set(cli_grants_held._REMOTE_MEANS) == set(cli_grants.REMOTE_SCOPES)


# -- resume-bot -----------------------------------------------------------------------

BOT_RESUME = "/api/chat/slots/member-ada/crew-workers/resume"


@pytest.fixture
def paused_bot(monkeypatch) -> dict[str, Any]:
    """The Bot ``ada``, and what the gateway answers to its Resume."""
    bot: dict[str, Any] = {"answer": {"ok": True, "paused": False, "failed": []}, "sent": []}

    def _call_with(token: str, port: int, method: str, path: str, body: Any = None) -> Any:
        assert (token, port) == (CREDENTIAL, PORT)
        bot["sent"].append((method, path))
        if isinstance(bot["answer"], BaseException):
            raise bot["answer"]
        return bot["answer"]

    def _chat(name: str) -> str:
        if name != "ada":
            raise cli_grants._Refused("no Bot has that name", "unknown-bot")
        return "member-ada"

    monkeypatch.setattr(cli_grants, "_call_with", _call_with)
    monkeypatch.setattr(cli_grants_held, "_bot_chat", _chat)
    return bot


@pytest.mark.parametrize("yes", [(), ("--yes",)])
def test_resume_bot_asks_and_sends_the_resume_of_the_bots_profile(
    gateway, paused_bot, person, audit, capsys, yes
) -> None:
    assert _run("resume-bot", "ada", *yes) == 0
    assert paused_bot["sent"] == [("POST", BOT_RESUME)]
    assert person["asked"] == ([] if yes else ["\nResume ada? [y/N] "])
    assert capsys.readouterr().out.endswith("Resumed ada.\n")
    assert audit.log_api_access.call_args_list == []


def test_a_dashboard_route_gets_the_session_in_its_cookie(monkeypatch) -> None:
    """``/api/*`` reads no ``Authorization`` header, so a bearer there is 403."""
    sent: list[Any] = []
    monkeypatch.setattr(cli_grants, "_send", lambda req, port: sent.append(req) or {})
    cli_grants._call_with(CREDENTIAL, PORT, "POST", BOT_RESUME)
    cli_grants._call_with(CREDENTIAL, PORT, "GET", "/v1/crew/owner/grants")
    assert [(r.get_header("Cookie"), r.get_header("Authorization")) for r in sent] == [
        (f"mc_token_{PORT}={CREDENTIAL}", None),
        (None, f"Bearer {CREDENTIAL}"),
    ]


def test_resume_bot_says_when_a_part_of_the_work_could_not_go_on(
    gateway, paused_bot, person, capsys
) -> None:
    paused_bot["answer"]["failed"] = ["w1"]
    assert _run("resume-bot", "ada", "--yes") == 1
    assert "could not go on yet; run this again" in capsys.readouterr().out


def test_resume_bot_does_not_say_resumed_while_the_bot_is_still_held(
    gateway, paused_bot, person, capsys
) -> None:
    paused_bot["answer"]["paused"] = True
    assert _run("resume-bot", "ada", "--yes") == 1
    out = capsys.readouterr().out
    assert "ada is still paused" in out and "Resumed" not in out


@pytest.mark.parametrize("identity", [OwnIdentity(session_key="chat-1"), OwnIdentity(failed=True)])
def test_resume_bot_does_not_run_from_an_agent_session(
    gateway, paused_bot, person, audit, monkeypatch, identity
) -> None:
    monkeypatch.setattr("kiro_crew.mcp_caller.resolve_own_identity", lambda: identity)
    assert _run("resume-bot", "ada", "--yes") == 1
    assert paused_bot["sent"] == [] and person["asked"] == []
    assert _denied(audit) == [("cli_grants.resume-bot", "bot=ada", "agent-session")]


def test_resume_bot_that_is_not_confirmed_sends_nothing(gateway, paused_bot, person, audit) -> None:
    person["types"] = "n"
    assert _run("resume-bot", "ada") == 1
    assert paused_bot["sent"] == []
    assert _denied(audit) == [("cli_grants.resume-bot", "bot=ada", "not-confirmed")]


def test_resume_bot_of_no_bot_and_one_the_gateway_refuses_are_audited(
    gateway, paused_bot, person, audit
) -> None:
    assert _run("resume-bot", "eve", "--yes") == 1
    assert paused_bot["sent"] == []
    paused_bot["answer"] = cli_grants._Refused("this crew is not paused", "gateway-refused")
    assert _run("resume-bot", "ada", "--yes") == 1
    assert _denied(audit) == [
        ("cli_grants.resume-bot", "bot=eve", "unknown-bot"),
        ("cli_grants.resume-bot", "bot=ada", "gateway-refused"),
    ]


@pytest.mark.parametrize(
    "lost",
    [
        cli_grants._Refused("gateway did not answer in time"),
        cli_grants._Refused("gateway refused (HTTP 502)", "gateway-error"),
        KeyboardInterrupt(),
    ],
)
def test_resume_bot_whose_answer_is_lost_says_the_outcome_is_unknown(
    gateway, paused_bot, person, audit, capsys, lost
) -> None:
    """The gateway may have resumed the Bot: that is neither a refusal nor a Resume."""
    paused_bot["answer"] = lost
    if isinstance(lost, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            _run("resume-bot", "ada", "--yes")
    else:
        assert _run("resume-bot", "ada", "--yes") == 1
    assert paused_bot["sent"] == [("POST", BOT_RESUME)]
    said = capsys.readouterr()
    assert "the resume was not confirmed, so ada may have been resumed" in said.err
    assert "Resumed" not in said.out
    assert audit.log_api_access.call_args_list == []


def test_resume_bot_stopped_before_it_was_sent_is_audited(
    gateway, paused_bot, person, audit, monkeypatch
) -> None:
    monkeypatch.setattr(cli_grants, "_credential", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        _run("resume-bot", "ada", "--yes")
    assert paused_bot["sent"] == []
    assert _denied(audit) == [("cli_grants.resume-bot", "bot=ada", "interrupted")]


# -- the parser -----------------------------------------------------------------------


def test_only_resume_and_revoke_take_yes() -> None:
    assert _parse("resume", NOTELY, "-y").yes and _parse("revoke", NOTELY, "--yes").yes
    for argv in (("pause", NOTELY, "--yes"), ("list", "--yes")):
        with pytest.raises(SystemExit) as exc:
            _parse(*argv)
        assert exc.value.code == 2


@pytest.mark.parametrize(
    "argv",
    [("list", "--stat", "paused"), ("revoke", NOTELY, "--ye"), ("list", "--status", "revoked")],
)
def test_no_abbreviation_and_no_other_status_is_accepted(argv) -> None:
    with pytest.raises(SystemExit) as exc:
        _parse(*argv)
    assert exc.value.code == 2


@pytest.mark.parametrize("state", sorted(BOARD_STATES))
def test_revoke_of_an_installed_grant_claims_no_state_of_its_app(
    gateway, person, capsys, state
) -> None:
    """One row stands for an App that is on or off and a preview that is on or off, so
    the line is the same in every state and names a step that holds in each."""
    gateway.grants[BOARD].update(BOARD_STATES[state])
    assert _run("revoke", BOARD) == 0
    out = capsys.readouterr().out
    assert out.count(BOARD_REVOKED) == 2
    assert out.endswith(f"Revoked {BOARD}. This cannot be undone. {BOARD_REVOKED}\n")
    assert not [claim for claim in STATE_CLAIMS if claim in out]


@pytest.mark.parametrize("state", sorted(BOARD_STATES))
def test_pause_of_an_installed_grant_claims_no_state_of_its_app(
    gateway, person, capsys, state
) -> None:
    gateway.grants[BOARD].update(BOARD_STATES[state])
    assert _run("pause", BOARD) == 0
    out = capsys.readouterr().out
    assert not [claim for claim in STATE_CLAIMS if claim in out]
    assert (BOARD_APP_OFF in out) == (state == "paused by the App's disable")


def test_resume_of_a_grant_its_apps_disable_paused_says_so_before_the_question(
    gateway, person, capsys
) -> None:
    gateway.grants[BOARD].update(BOARD_STATES["paused by the App's disable"])
    assert _run("resume", BOARD) == 1
    out = capsys.readouterr().out
    assert out.endswith(f"\n{BOARD_APP_OFF}\n")
    assert person["asked"] == ["\nResume this grant? [y/N] "]


def test_a_pause_the_apps_disable_made_first_is_said_as_the_route_answers_it(
    gateway, person, monkeypatch, capsys
) -> None:
    """The App is turned off between the list and the pause: the route answers the
    grant as its disable paused it, and the line follows that answer, not the list."""
    urlopen = gateway.urlopen

    def _disabled_before_the_pause(req: Any, *args: Any, **kwargs: Any) -> Any:
        if req.get_method() == "PATCH":
            gateway.grants[BOARD].update(BOARD_STATES["paused by the App's disable"])
        return urlopen(req, *args, **kwargs)

    monkeypatch.setattr(cli_grants, "_owner_verified_secret_urlopen", _disabled_before_the_pause)
    assert _run("pause", BOARD) == 0
    assert capsys.readouterr().out == f"Paused {BOARD}. {BOARD_APP_OFF}\n"


# One child runs every case below in turn, so the module starts one interpreter for
# them. Each case sets or clears the session variable in the child's real
# environment, then runs the CLI's own entry point; nothing is patched. stdin is the
# null device and stdout a pipe for every case.
_CHILD_CASES = {
    "create-session": (list(CREATE), {"KIROCREW_SESSION_KEY": "chat-1"}),
    "renew-session": (list(RENEW), {"KIROCREW_SESSION_KEY": "chat-1"}),
    "create-no-terminal": (list(CREATE), {}),
    "renew-no-terminal": (list(RENEW), {}),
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
    home = tmp_path_factory.mktemp("cli-held-child")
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


@pytest.mark.xdist_group("cli_grants_held_child")
@pytest.mark.parametrize("case", ["create-session", "renew-session"])
def test_a_real_session_key_in_the_environment_refuses_the_remote_verb(
    cli_child_results, case
) -> None:
    """The session variable a gateway sets for an agent's shell, not a patched lookup."""
    result = cli_child_results[case]
    assert result["code"] != 0
    assert "does not run from an agent session's shell" in result["text"]


@pytest.mark.xdist_group("cli_grants_held_child")
@pytest.mark.parametrize("case", ["create-no-terminal", "renew-no-terminal"])
def test_a_real_child_without_a_terminal_refuses_the_remote_verb(cli_child_results, case) -> None:
    """No session variable, stdin from the null device and stdout a pipe: the terminal
    check refuses."""
    result = cli_child_results[case]
    assert result["code"] != 0
    assert "needs an interactive terminal" in result["text"]
