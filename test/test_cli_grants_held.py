"""``kirocrew grants list|pause|resume|revoke``: the grants apps already hold.

The gateway is a stand-in that answers the four Owner routes the way
``crew_api_grant_requests`` and ``crew_api_grant_changes`` do. What the commands send,
print and audit is checked against it; the routes themselves have their own tests.
"""

from __future__ import annotations

import argparse
import io
import json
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
        self.fail_change: Exception | None = None

    def urlopen(self, req: Any, port: int, timeout: float, *, operation: str, **_kw: Any) -> Any:
        assert port == PORT and operation == cli_grants.OPERATION
        self.sent.append(req)
        url = urllib.parse.urlsplit(req.full_url)
        if url.path == "/api/token/local":
            assert req.get_header("X-local-secret") == SECRET
            return _Answer({"token": CREDENTIAL, "expires_in": 120})
        assert req.get_header("Authorization") == f"Bearer {CREDENTIAL}"
        method = req.get_method()
        if url.path == "/v1/crew/owner/grants":
            assert method == "GET"
            return _Answer(self._listed(urllib.parse.parse_qs(url.query)))
        if self.fail_change is not None:
            raise self.fail_change
        parts = url.path.split("/")
        grant_id = parts[5]
        row = self.grants.get(grant_id)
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
    'is enabled while the feature preview "Let installed Apps chat with your Bots" is on: '
    "press Enable on the App's page in the dashboard (Disable first if the App is on), "
    "or run: kirocrew app enable board"
)
#: What the owner reads about a grant its App's disable paused.
BOARD_APP_OFF = (
    "This grant is paused because its App was turned off. It resumes when the App is "
    'enabled while the feature preview "Let installed Apps chat with your Bots" is on.'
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
