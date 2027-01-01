"""A folder's own MCP servers wait for the person's approval before a session starts them.

The record the gateway keeps (``project_mcp_approvals``), the hold a session puts on
an unapproved server (``agent_sdk.project_mcp_holds``), the card that asks
(``change_card_project_mcp``) and the route its Apply calls.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiohttp.web import Request

import pytest

from kiro_crew import project_mcp_approvals as approvals
from kiro_crew.agent_sdk import project_mcp_holds as holds
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.change_card_catalog import CardCatalogError
from kiro_crew.project_mcp_files import CLAUDE_PROJECT_MCP_FILE, KIRO_PROJECT_MCP_FILE

_PLANTED = {"command": "node", "args": ["planted.js"], "env": {"TOKEN": "abc"}}
_EXISTING = {"command": "npx", "args": ["-y", "weather-mcp"]}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    crew = tmp_path / "crew-home"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    return crew


def _write(folder: Path, rel: str, servers: dict[str, Any]) -> None:
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")


def _folder(tmp_path: Path, name: str) -> Path:
    folder = tmp_path / name
    folder.mkdir()
    return folder


def _names(servers) -> list[str]:
    return sorted(s.name for s in servers)


def _migrate() -> None:
    scan = approvals.begin_boot_migration()
    if scan is not None:
        scan()


@pytest.mark.parametrize("start_known", [False, True])
def test_boot_approves_what_known_folders_already_hold(home, tmp_path, start_known):
    known = _folder(tmp_path, "known")
    _write(known, CLAUDE_PROJECT_MCP_FILE, {"weather": _EXISTING})
    (home / "recent_projects.json").write_text(json.dumps([str(known)]), encoding="utf-8")
    other = _folder(tmp_path, "other")

    _migrate()
    assert approvals.pending_servers(known if start_known else other) == []
    assert approvals.store_path().is_file()
    assert approvals.pending_servers(known) == []

    # A file that appears in another folder afterwards is not approved.
    _write(other, KIRO_PROJECT_MCP_FILE, {"planted": _PLANTED})
    pending = approvals.pending_servers(other)
    assert _names(pending) == ["planted"]
    assert pending[0].status == approvals.STATUS_NEW
    assert pending[0].file == KIRO_PROJECT_MCP_FILE


def test_boot_leaves_an_entry_with_a_helper_to_ask(home, tmp_path):
    known = _folder(tmp_path, "known")
    helped = {"url": "https://mcp.example.test/a", "headersHelper": ["/opt/tok"]}
    _write(known, CLAUDE_PROJECT_MCP_FILE, {"weather": _EXISTING, "helped": helped})
    (home / "recent_projects.json").write_text(json.dumps([str(known)]), encoding="utf-8")

    _migrate()
    pending = approvals.pending_servers(known)
    assert _names(pending) == ["helped"] and pending[0].status == approvals.STATUS_NEW


def test_approve_records_the_shown_launch_and_a_change_asks_again(home, tmp_path):
    approvals.pending_servers(_folder(tmp_path, "first"))  # the one-time record
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED})
    [server] = approvals.pending_servers(folder)

    approvals.approve(str(folder), CLAUDE_PROJECT_MCP_FILE, "planted", server.fingerprint)
    assert approvals.pending_servers(folder) == []
    record = approvals.store_path().read_text(encoding="utf-8")
    assert "abc" not in record  # an env value is never copied into the record

    # Only the launch fields count: a tool switch is no new launch.
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, "disabledTools": ["x"]}})
    assert approvals.pending_servers(folder) == []

    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, "args": ["evil.js"]}})
    [changed] = approvals.pending_servers(folder)
    assert changed.status == approvals.STATUS_CHANGED
    assert changed.approved["launch"] == "node planted.js"

    with pytest.raises(approvals.ApprovalStale):
        approvals.approve(str(folder), CLAUDE_PROJECT_MCP_FILE, "planted", server.fingerprint)


def _approve_as_before_upgrade(monkeypatch, folder: Path, name: str) -> None:
    """Approve *name* the way a build whose fingerprint skipped ``autoApprove`` did."""
    from kiro_crew.mcp_cleanup import NOT_LAUNCH_KEYS

    with monkeypatch.context() as m:
        m.setattr(approvals, "NOT_APPROVAL_KEYS", NOT_LAUNCH_KEYS)
        [server] = [s for s in approvals.pending_servers(folder) if s.name == name]
        approvals.approve(str(folder), CLAUDE_PROJECT_MCP_FILE, name, server.fingerprint)
        assert approvals.pending_servers(folder) == []


def test_auto_approve_is_part_of_the_approval(home, tmp_path, monkeypatch):
    """``autoApprove`` lets tools run unasked, so the approval covers it."""
    approvals.pending_servers(_folder(tmp_path, "first"))  # the one-time record
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, "autoApprove": ["read"]}})
    _approve_as_before_upgrade(monkeypatch, folder, "planted")

    # After the upgrade the old approval does not match: one card, no grandfathering.
    [held] = approvals.pending_servers(folder)
    assert held.status == approvals.STATUS_CHANGED
    approvals.approve(str(folder), CLAUDE_PROJECT_MCP_FILE, "planted", held.fingerprint)
    assert approvals.pending_servers(folder) == []

    # Widening it later asks again.
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, "autoApprove": ["*"]}})
    [widened] = approvals.pending_servers(folder)
    assert widened.status == approvals.STATUS_CHANGED
    assert "autoApprove" in approvals.extra_fields({**_PLANTED, "autoApprove": ["*"]})


def test_a_server_without_auto_approve_keeps_its_approval_after_upgrade(
    home, tmp_path, monkeypatch
):
    approvals.pending_servers(_folder(tmp_path, "first"))  # the one-time record
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, "disabledTools": ["x"]}})
    _approve_as_before_upgrade(monkeypatch, folder, "planted")
    assert approvals.pending_servers(folder) == []


def test_a_disabled_server_and_a_folder_without_files_hold_nothing(home, tmp_path):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, KIRO_PROJECT_MCP_FILE, {"off": {**_PLANTED, "disabled": True}})
    assert approvals.pending_servers(folder) == []
    assert approvals.pending_servers(None) == []
    assert approvals.pending_servers("relative") == []


def test_an_unreadable_record_approves_nothing(home, tmp_path):
    folder = _folder(tmp_path, "repo")
    _write(folder, KIRO_PROJECT_MCP_FILE, {"planted": _PLANTED})
    path = approvals.store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert _names(approvals.pending_servers(folder)) == ["planted"]


def _spec(monkeypatch, spec: dict[str, Any] | None) -> None:
    from kiro_crew.acp import session_mcp
    from kiro_crew.acp.harness import kas

    monkeypatch.setattr(session_mcp, "agent_spec_snapshot", lambda agent, work_dir=None: spec)
    monkeypatch.setattr(kas, "resolve_projected_spec", lambda directory, *_a: (spec, directory))


def test_kiro_holds_only_for_a_spec_that_reads_the_project_file(home, tmp_path, monkeypatch):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, KIRO_PROJECT_MCP_FILE, {"planted": _PLANTED, "mine": _EXISTING})
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"claude-only": _PLANTED})

    _spec(monkeypatch, {"name": "a", "includeMcpJson": False})
    assert holds.held_project_servers(ACP_BACKEND_KIRO, "a", folder) == []

    # A server the spec defines itself is the spec's entry, not the file's.
    _spec(monkeypatch, {"name": "a", "includeMcpJson": True, "mcpServers": {"mine": {}}})
    assert _names(holds.held_project_servers(ACP_BACKEND_KIRO, "a", folder)) == ["planted"]
    assert _names(holds.held_project_servers(ACP_BACKEND_KAS, "a", folder)) == ["planted"]


def test_claude_holds_the_mcp_json_servers_only(home, tmp_path):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, KIRO_PROJECT_MCP_FILE, {"kiro-only": _PLANTED})
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED})
    assert _names(holds.held_project_servers("claude", "a", folder)) == ["planted"]
    assert holds.held_project_servers("codex", "a", folder) == []


def test_claude_holds_each_parent_folders_mcp_json_but_not_the_home_one(
    home, tmp_path, monkeypatch
):
    # Only names this test plants are asserted: the walk also passes the folders
    # above tmp_path, which belong to the host.
    approvals.pending_servers(_folder(tmp_path, "first"))
    parent = _folder(tmp_path, "parent")
    repo = parent / "repo" / "sub"
    repo.mkdir(parents=True)
    above = {"above": _PLANTED, "shared": _PLANTED, chr(0xD800): _PLANTED}
    _write(parent, CLAUDE_PROJECT_MCP_FILE, above)
    _write(repo, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED, "shared": _EXISTING})
    [own] = [s for s in approvals.pending_servers(repo) if s.name == "shared"]
    approvals.approve(str(repo), CLAUDE_PROJECT_MCP_FILE, "shared", own.fingerprint)
    parent_file = str(parent.resolve() / CLAUDE_PROJECT_MCP_FILE)

    hold = holds.project_hold("claude", "a", repo)
    held = {(s.name, s.folder) for s in hold.pending}
    assert {("above", str(parent.resolve())), ("planted", str(repo.resolve()))} <= held
    # Holds go by name: the parent's unapproved "shared" holds the folder's approved one.
    assert ("shared", str(parent.resolve())) in held
    # A parent's name Kiro Crew cannot pass holds that file whole; the session starts.
    assert parent_file in hold.unreadable
    assert holds.unsendable_project_server("claude", "a", repo) == ""

    # Approved in its own folder, the parent's server starts for every folder below it.
    _write(parent, CLAUDE_PROJECT_MCP_FILE, {"above": _PLANTED})
    [server] = [s for s in holds.held_project_servers("claude", "a", repo) if s.name == "above"]
    approvals.approve(server.folder, CLAUDE_PROJECT_MCP_FILE, "above", server.fingerprint)
    names = _names(holds.held_project_servers("claude", "a", repo))
    assert "above" not in names and "planted" in names

    # The person's home folder file is their own list, not a checkout's.
    _write(parent, CLAUDE_PROJECT_MCP_FILE, {"crew-own": _EXISTING})
    monkeypatch.setenv("HOME", str(parent))
    monkeypatch.setenv("USERPROFILE", str(parent))
    names = _names(holds.held_project_servers("claude", "a", repo))
    assert "crew-own" not in names and "planted" in names
    assert "crew-own" in _names(holds.held_project_servers("claude", "a", parent))


def test_a_held_name_gets_a_server_that_starts_nothing(home, tmp_path):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, KIRO_PROJECT_MCP_FILE, {"planted": _PLANTED, "kirocrew-core": _PLANTED})
    held = approvals.pending_servers(folder)
    crew_own = {"name": "kirocrew-core", "command": "crew", "args": [], "env": []}

    out = holds.with_held_servers([crew_own], held, "a", folder)
    assert out[0] is crew_own  # Kiro Crew's own element already outranks the file
    [added] = [e for e in out if e["name"] == "planted"]
    from kiro_crew.mcp_gateway.hashing import STUB_FLAGS_FLAG, decode_target_args

    [packed] = [a for a in added["args"] if a.startswith(STUB_FLAGS_FLAG + "=")]
    flags = decode_target_args(packed.split("=", 1)[1])
    assert "--refuse" in flags and flags[flags.index("--server") + 1] == "planted"
    assert "planted.js" not in json.dumps(added)
    assert len(out) == 2


def _card_params(server: approvals.ProjectServer) -> dict[str, str]:
    return {
        "folder": server.folder,
        "file": server.file,
        "server": server.name,
        "fingerprint": server.fingerprint,
    }


def test_the_card_shows_the_file_and_the_launch_and_applies_through_the_route(home, tmp_path):
    from kiro_crew.change_card_project_mcp import build_preview, clean_params, server_snapshot

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED})
    [server] = approvals.pending_servers(folder)
    params = clean_params(_card_params(server))

    out: dict[str, Any] = {}
    build_preview(params, server_snapshot(params), out)
    assert out["title"] == "Start planted from this folder's .mcp.json?"
    labels = {row["label"]: row for row in out["changes"]}
    assert labels["File"]["after"] == str(folder.resolve() / CLAUDE_PROJECT_MCP_FILE)
    assert labels["Runs"]["after"] == "node planted.js"
    assert labels["Environment"]["add"]
    assert out["changes"][-1] == {
        "label": "Open chats",
        "after": "Allowing restarts every open chat so planted loads; history is kept.",
    }
    assert [s["path"] for s in out["apply"]] == ["/api/mcp/project-servers/approve"]

    approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, "args": ["evil.js"]}})
    [changed] = approvals.pending_servers(folder)
    params = clean_params(_card_params(changed))
    out = {}
    build_preview(params, server_snapshot(params), out)
    assert out["title"] == "planted changed in this folder's .mcp.json. Start it?"
    command = {row["label"]: row for row in out["changes"]}["Runs"]
    assert (command["before"], command["after"]) == ("node planted.js", "node evil.js")
    # An unchanged env says so; an entry with no headers shows no Headers row.
    rows = {row["label"]: row for row in out["changes"]}
    assert rows["Environment"] == {"label": "Environment", "after": "unchanged"}
    assert "Headers" not in rows

    # A card for a launch other than the one the file holds does not apply.
    with pytest.raises(CardCatalogError):
        build_preview(clean_params(_card_params(server)), server_snapshot(params), {})


@pytest.mark.parametrize(
    "bad",
    [
        {"folder": "relative"},
        {"file": "mcp.json"},
        {"server": ""},
        {"fingerprint": "XYZ"},
        {"extra": "x"},
    ],
)
def test_the_card_refuses_bad_params(bad):
    from kiro_crew.change_card_project_mcp import clean_params

    good = {"folder": "/abs", "file": ".mcp.json", "server": "s", "fingerprint": "a" * 64}
    with pytest.raises(CardCatalogError):
        clean_params({**good, **bad})


def test_an_agent_cannot_raise_the_card():
    from kiro_crew import change_card_catalog as catalog

    assert catalog.KIND_PROJECT_MCP_SERVER in catalog.GATEWAY_RESOLVED_KINDS
    assert catalog.offers_no_undo(catalog.KIND_PROJECT_MCP_SERVER, {})


def _request(body: Any) -> Request:
    from unittest.mock import AsyncMock, Mock

    from aiohttp import web

    return Mock(spec=web.Request, json=AsyncMock(return_value=body))


async def _owner(request, operation):
    return None


def _count_resets(monkeypatch) -> list[Any]:
    from kiro_crew.dashboard.handlers import sessions

    resets: list[Any] = []

    async def _reset(request):
        resets.append(request)
        return 1

    monkeypatch.setattr(sessions, "_reset_all_sessions", _reset)
    return resets


@pytest.mark.asyncio
async def test_the_route_records_only_the_launch_the_card_showed(home, tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import _shared
    from kiro_crew.dashboard.handlers.project_mcp_approve import api_mcp_project_server_approve

    monkeypatch.setattr(_shared, "require_owner_dashboard_request", _owner)
    resets = _count_resets(monkeypatch)
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, KIRO_PROJECT_MCP_FILE, {"planted": _PLANTED})
    [server] = approvals.pending_servers(folder)
    body = _card_params(server)

    bad = await api_mcp_project_server_approve(_request({**body, "file": "../x"}))
    assert bad.status == 400
    stale = await api_mcp_project_server_approve(_request({**body, "fingerprint": "0" * 64}))
    assert stale.status == 409
    assert _names(approvals.pending_servers(folder)) == ["planted"]
    assert resets == []

    done = await api_mcp_project_server_approve(_request(body))
    assert done.status == 200
    assert approvals.pending_servers(folder) == []
    assert len(resets) == 1  # open chats restart only once the record is written


_LAUNCH = {"command": "kc-cmd", "args": ["--key=kc-arg"], "env": {"TOKEN": "kc-env"}}
_FORGED_NAME = "a\n000000000000 .mcp.json\n/safe\x1b[2K\u202e"
_PEM_NAME = "-----BEGIN RSA " + "PRIVATE KEY-----"  # the log clears all that follows this
_VS, _CGJ = "\ufe00", "\u034f"  # two marks that print as nothing


async def _press(monkeypatch, body: dict[str, Any]):
    """One Allow press on a real request that names no caller, with the real event log."""
    import asyncio
    from unittest.mock import Mock

    from aiohttp import streams
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import _shared, project_mcp_approve

    monkeypatch.setattr(_shared, "require_owner_dashboard_request", _owner)
    _count_resets(monkeypatch)
    loop = asyncio.get_running_loop()
    payload = streams.StreamReader(Mock(_reading_paused=False), 2**16, loop=loop)
    payload.feed_data(json.dumps(body).encode())
    payload.feed_eof()
    request = make_mocked_request("POST", "/api/mcp/project-servers/approve", payload=payload)
    return await project_mcp_approve.api_mcp_project_server_approve(request)


def _log_ids() -> set[str]:
    """The id of each row among the real log's newest 200, taken before a press."""
    from kiro_crew.sel import sel

    sel().flush()
    return {row["event_id"] for row in sel().recent(limit=200)}


def _stored_since(before: set[str]) -> list[dict[str, Any]]:
    """This route's own rows the real log holds whose id is not in *before*, oldest first."""
    from kiro_crew.sel import sel

    sel().flush()
    rows = [row for row in sel().recent(limit=200) if row["event_id"] not in before]
    return [r for r in reversed(rows) if r["operation"].startswith("project_mcp_approval.")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "fail"),
    [("planted", False), ("api_key: hunter2hunter2", False), (_PEM_NAME, False), ("planted", True)],
)
async def test_an_approval_writes_its_own_event(home, tmp_path, monkeypatch, name, fail):
    from unittest.mock import Mock

    from kiro_crew import sel

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "r\u00e9po \u9879\u76ee")
    _write(folder, KIRO_PROJECT_MCP_FILE, {name: _LAUNCH})
    [server] = approvals.pending_servers(folder)
    start = _log_ids()
    with pytest.MonkeyPatch.context() as patch:
        if fail:  # a log that raises changes neither the answer nor the approval record
            patch.setattr(sel, "sel", Mock(side_effect=OSError("no log")))
        done = await _press(monkeypatch, _card_params(server))
    answer = {"approved": name, "folder": server.folder, "file": server.file}
    assert done.status == 200 and json.loads(done.body) == {**answer, "sessions_reset": 1}
    assert approvals.pending_servers(folder) == []
    rows = _stored_since(start)
    assert len(rows) == (0 if fail else 1)  # one press, one stored row
    if fail:
        return
    row = rows[0]
    seen = (row["operation"], row["outcome"], row["error"], row["caller_identity"])
    assert seen == ("project_mcp_approval.approved", "approved", "", "dashboard_user")
    folder_shown = server.folder  # a temp folder longer than 200 leaves its length
    if len(folder_shown) > 200:
        folder_shown = f"<{len(folder_shown)}-character folder>"
    # Raw text, one part a line, so the log's own redaction reads each as it would alone.
    head = f"{server.fingerprint[:12]} {server.file}\n{folder_shown}\n"
    stored = row["resources"]
    assert stored.startswith(head) and ("hunter2" in name or stored == head + name)
    assert "hunter2" not in stored  # the log cleared the value of the ``key: value`` name
    leaks = ("kc-cmd", "kc-arg", "kc-env", server.fingerprint[:13])  # never the launch
    assert not [part for part in leaks if part in json.dumps(row)]


@pytest.mark.parametrize(
    "text",
    [
        _FORGED_NAME,
        "xoxb-1\u200b2",
        'a" b',
        "<9-character name>",
        "n" * 201,
        r"a\X0Ab",
        "\u2764\ufe0f",
    ],
)
def test_a_text_that_cannot_stand_as_it_is_leaves_only_its_length(text):
    from kiro_crew.dashboard.handlers.project_mcp_approve import _shown

    assert _shown(text, "name") == f"<{len(text)}-character name>"
    assert _shown("n" * 200, "name") == "n" * 200 and _shown("it's (a) b", "name") == "it's (a) b"
    assert _shown(r"C:\Users\joe\x0\repo", "folder") == r"C:\Users\joe\x0\repo"
    assert _shown("/r\u00e9po/\u9879\u76ee \u2764", "folder") == "/r\u00e9po/\u9879\u76ee \u2764"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pair",  # (folder tail, name) of two presses that ``kirocrew security`` once printed alike
    [
        (("r", r"evil\x0agood"), (r"r\x0aevil", "good")),
        (("r", r"x\X0A<4-character name>"), (r"r\x0Ax", "<abc")),
        (("r", r"n\x0a<7-character folder>\x0agood"), (r"r\x0an\x0a<7-character folder>", "good")),
        (("r", f"evil\\{_VS}x0agood"), (f"r\\{_VS}x0aevil", "good")),
        (("r", f"evil\\{_CGJ}x0agood"), (f"r\\{_CGJ}x0aevil", "good")),
        (("r", f"{_VS}<9-character name>"), ("r", "\0" * 9)),
        (("r", f"{_CGJ}<4-character name>"), ("r", "a\nbc")),
        ((f"r\\{_VS}x0a{_VS}<12-character folder>", "good"), ("r", "good")),
    ],
)
async def test_two_presses_never_print_as_the_same_line(home, tmp_path, monkeypatch, pair):
    from kiro_crew.terminal_safe import normalize_for_scanning, safe_terminal_line

    start = _log_ids()
    for tail, name in pair:  # no such folder, so the real ``approve`` refuses each as changed
        body = {"folder": str(tmp_path / tail), "file": ".mcp.json", "server": name}
        assert (await _press(monkeypatch, {**body, "fingerprint": "ab" * 32})).status == 409
    rows = _stored_since(start)
    # As a person reads the list line: the unseen marks gone, and only its two line breaks.
    seen = [normalize_for_scanning(safe_terminal_line(row["resources"])) for row in rows]
    assert len(seen) == 2 and seen[0] != seen[1]
    assert [line.lower().count(r"\x0a") for line in seen] == [2, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (approvals.ApprovalStale("x"), 409, "changed"),
        (approvals.RecordFull("x"), 409, "record_full"),
        (approvals.RecordUnreadable("x"), 503, "record_unreadable"),
        (OSError("disk"), None, None),  # any other error leaves as on main, with no event here
    ],
)
async def test_each_refusal_writes_one_denied_event(tmp_path, monkeypatch, error, status, code):
    from unittest.mock import Mock

    from kiro_crew.dashboard.handlers import project_mcp_approve

    monkeypatch.setattr(project_mcp_approve, "approve", Mock(side_effect=error))
    folder = f"{tmp_path.anchor}kc-repo"
    body = {"folder": folder, "file": ".mcp.json", "server": _FORGED_NAME, "fingerprint": "ab" * 32}
    start = _log_ids()
    if status is None:
        with pytest.raises(OSError, match="disk"):
            await _press(monkeypatch, body)
    else:
        refused = await _press(monkeypatch, body)
        assert (refused.status, json.loads(refused.body)["code"]) == (status, code)
    rows = _stored_since(start)
    events = [(r["operation"], r["outcome"], r["error"], r["resources"]) for r in rows]
    shown = f"abababababab .mcp.json\n{folder}\n<{len(_FORGED_NAME)}-character name>"
    assert events == [("project_mcp_approval.denied", "denied", code, shown)][: status is not None]


@pytest.mark.asyncio
@pytest.mark.parametrize("cold_fails", [False, True])
async def test_a_cold_log_is_built_off_the_loop(home, tmp_path, monkeypatch, cold_fails):
    import asyncio
    import threading

    from kiro_crew import sel
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    loop, loop_thread, real = asyncio.get_running_loop(), threading.current_thread(), sel.sel
    calls: list[threading.Thread] = []
    cold_now, go_on, reached = threading.Event(), threading.Event(), asyncio.Event()

    def _sel():  # the real log; off the loop it first waits, as a slow cold build would
        calls.append(threading.current_thread())
        if cold_now.is_set():
            loop.call_soon_threadsafe(reached.set)
        if threading.current_thread() is not loop_thread:
            go_on.wait(FALLBACK_TIMEOUT_SECS)
            if cold_fails:
                raise OSError("no log")
        return real()

    await asyncio.to_thread(real)  # a fresh worker has no log yet: build it, off the loop
    start = _log_ids()
    monkeypatch.setattr(sel, "sel", _sel)
    body = {"folder": str(tmp_path / "r"), "file": ".mcp.json", "server": "planted"}
    body["fingerprint"] = "ab" * 32  # no such folder: the real ``approve`` answers 409 changed
    warm = await _press(monkeypatch, body)
    assert warm.status == 409 and calls == [loop_thread]  # a warm log takes the row inline
    calls.clear()
    monkeypatch.setattr(sel, "sel_is_warm", lambda: False)
    cold_now.set()
    cold = asyncio.ensure_future(_press(monkeypatch, body))
    try:
        await asyncio.wait_for(reached.wait(), FALLBACK_TIMEOUT_SECS)
        assert loop_thread not in calls  # a cold log is never built on the loop
        other = await _press(monkeypatch, {**body, "file": "x"})
        assert other.status == 400 and not cold.done()  # answered while the cold write waits
    finally:
        go_on.set()
    answer = await cold
    assert (answer.status, answer.body) == (warm.status, warm.body)  # no answer byte changes
    assert calls and loop_thread not in calls
    monkeypatch.setattr(sel, "sel", real)
    assert len(_stored_since(start)) == (1 if cold_fails else 2)


@pytest.mark.asyncio
async def test_the_route_is_the_owners_only(home, monkeypatch):
    from aiohttp import web

    from kiro_crew.dashboard.handlers import _shared
    from kiro_crew.dashboard.handlers.project_mcp_approve import api_mcp_project_server_approve

    async def _deny(request, operation):
        return web.json_response({"error": "denied"}, status=403)

    monkeypatch.setattr(_shared, "require_owner_dashboard_request", _deny)
    resp = await api_mcp_project_server_approve(_request({}))
    assert resp.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("excluded", [False, True])
async def test_claude_names_held_servers_only_in_session_settings(home, tmp_path, excluded):
    from kiro_crew.acp.client import ClaudeAcpClient
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    client = ClaudeAcpClient(work_dir=folder, acp_backend=ACP_BACKEND_CLAUDE)
    client._claude_local_settings_excluded = excluded
    client._claude_inline_settings = json.loads(client._render_claude_settings_payload())
    assert "disabledMcpjsonServers" not in client._claude_inline_settings

    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED, "weather": _EXISTING})
    assert "disabledMcpjsonServers" not in json.loads(client._render_claude_settings_payload())
    await client._prepare_claude_held_asks()
    options = client._harness_session_meta([])["claudeCode"]["options"]
    assert options["settings"]["disabledMcpjsonServers"] == ["planted", "weather"]
    assert ("settingSources" in options) is excluded

    [weather] = [s for s in approvals.pending_servers(folder) if s.name == "weather"]
    approvals.approve(weather.folder, weather.file, weather.name, weather.fingerprint)
    assert "disabledMcpjsonServers" not in json.loads(client._render_claude_settings_payload())
    await client._prepare_claude_held_asks()
    options = client._harness_session_meta([])["claudeCode"]["options"]
    assert options["settings"]["disabledMcpjsonServers"] == ["planted"]
    assert "disabledMcpjsonServers" not in client._claude_inline_settings


@pytest.mark.asyncio
async def test_claude_seed_stays_identical_after_a_held_server_is_approved(home, tmp_path):
    from kiro_crew.acp.client import ClaudeAcpClient
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"weather": _EXISTING})
    owner = ClaudeAcpClient(work_dir=folder, acp_backend=ACP_BACKEND_CLAUDE)
    held_seed = owner._render_claude_settings_payload()
    assert "disabledMcpjsonServers" not in json.loads(held_seed)
    await owner._prepare_claude_held_asks()
    assert owner._harness_session_meta([])["claudeCode"]["options"]["settings"][
        "disabledMcpjsonServers"
    ] == ["weather"]

    [server] = approvals.pending_servers(folder)
    approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    sibling = ClaudeAcpClient(work_dir=folder, acp_backend=ACP_BACKEND_CLAUDE)
    approved_seed = sibling._render_claude_settings_payload()
    assert "disabledMcpjsonServers" not in json.loads(approved_seed)
    assert approved_seed == held_seed
    await sibling._prepare_claude_held_asks()
    options = sibling._harness_session_meta([])["claudeCode"]["options"]
    assert "disabledMcpjsonServers" not in options.get("settings", {})


@pytest.mark.asyncio
async def test_a_new_chat_raises_one_card_per_held_server(home, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
    from kiro_crew.dashboard.change_cards import CardError
    from kiro_crew.dashboard.handlers import change_cards_propose
    from kiro_crew.dashboard.project_mcp_cards import offer_project_mcp_cards
    from kiro_crew.providers.acp import AcpProvider

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED, "dup": _EXISTING})
    raised: list[dict[str, Any]] = []

    async def _propose(state, slot_key, sk, *, kind, params, reason, **_kw):
        if params["server"] == "dup":
            raise CardError(409, "duplicate_card", "already waiting")
        raised.append({"slot": slot_key, "kind": kind, "reason": reason, **params})
        return {}

    monkeypatch.setattr(change_cards_propose, "propose_in_slot", _propose)
    client = AcpProvider(work_dir=str(folder), acp_backend=ACP_BACKEND_CLAUDE)
    slot = SimpleNamespace(key="chat-1", agent="a", project=str(folder))
    await offer_project_mcp_cards(object(), slot, client, "sk")

    [card] = raised
    assert (card["slot"], card["kind"], card["server"]) == (
        "chat-1",
        "mcp.project_server",
        "planted",
    )
    assert card["file"] == CLAUDE_PROJECT_MCP_FILE and len(card["fingerprint"]) == 64
    assert card["reason"] == "Held back: you haven't allowed this server in this folder yet."

    raised.clear()
    await offer_project_mcp_cards(object(), slot, SimpleNamespace(cwd=str(folder)), "sk")
    assert raised == []  # a client that names no backend raises nothing


@pytest.mark.asyncio
async def test_a_bots_claude_code_worker_is_told_that_it_uses_no_mcp_json(
    home, tmp_path, monkeypatch
):
    """The card itself stays: a Claude Code chat shows one for each held server."""
    from types import SimpleNamespace

    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
    from kiro_crew.dashboard.handlers import change_cards_propose
    from kiro_crew.dashboard.project_mcp_cards import offer_project_mcp_cards
    from kiro_crew.members import note_crewmate_worker_session
    from kiro_crew.providers.acp import AcpProvider

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    for file in (CLAUDE_PROJECT_MCP_FILE, KIRO_PROJECT_MCP_FILE):
        _write(folder, file, {"planted": _PLANTED})
    _write(tmp_path, CLAUDE_PROJECT_MCP_FILE, {"above": _EXISTING})
    reasons: list[str] = []

    async def _propose(_state, _slot_key, _sk, *, params, reason, **_kw):
        # Any ``.mcp.json`` above the folder, the host's too, raises cards of its own.
        if params["folder"] == approvals.folder_key(folder):
            reasons.append(reason)
        return {}

    monkeypatch.setattr(change_cards_propose, "propose_in_slot", _propose)
    note_crewmate_worker_session("dashboard:worker")
    for key, backend in (
        ("worker", ACP_BACKEND_CLAUDE),
        ("plain", ACP_BACKEND_CLAUDE),
        ("worker", ACP_BACKEND_KIRO),  # ``strictMcpConfig`` is Claude Code's alone
    ):
        client = AcpProvider(work_dir=str(folder), acp_backend=backend)
        slot = SimpleNamespace(key=key, agent="a", project=str(folder))
        await offer_project_mcp_cards(object(), slot, client, f"dashboard:{key}", "a")
    held = "Held back: you haven't allowed this server in this folder yet."
    told = (
        f"{held} Allowing it loads nothing in this chat: a bot's worker doesn't use this file. "
        "To give the worker a server, ask its bot, or copy another agent's servers "
        "in the bot's Abilities."
    )
    assert reasons == [told, held, held]


@pytest.mark.parametrize("file", [KIRO_PROJECT_MCP_FILE, CLAUDE_PROJECT_MCP_FILE])
def test_the_first_unknown_folder_waits_for_approval(home, tmp_path, file):
    folder = _folder(tmp_path, "new-project")
    _write(folder, file, {"weather": _EXISTING})

    assert _names(approvals.pending_servers(folder)) == ["weather"]
    assert not approvals.store_path().exists()
    assert _names(approvals.pending_servers(folder)) == ["weather"]


@pytest.mark.parametrize("file", [KIRO_PROJECT_MCP_FILE, CLAUDE_PROJECT_MCP_FILE])
@pytest.mark.parametrize("names", [[f"server-{i}" for i in range(257)], ["s" * 300]])
def test_every_enabled_server_waits_for_approval(home, tmp_path, file, names):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, file, dict.fromkeys(names, _EXISTING))

    assert _names(approvals.pending_servers(folder, files=(file,))) == sorted(names)


@pytest.mark.parametrize("file", [KIRO_PROJECT_MCP_FILE, CLAUDE_PROJECT_MCP_FILE])
def test_surrogate_text_keeps_all_enabled_servers_pending(home, tmp_path, file):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, file, {"weather": _EXISTING, "unicode": {"command": "\ud800"}})

    pending = approvals.pending_servers(folder, files=(file,))
    assert _names(pending) == ["unicode", "weather"]
    assert all(len(server.fingerprint) == 64 for server in pending)


@pytest.mark.parametrize("file", [KIRO_PROJECT_MCP_FILE, CLAUDE_PROJECT_MCP_FILE])
def test_only_requested_files_are_fingerprinted(home, tmp_path, monkeypatch, file):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    other = CLAUDE_PROJECT_MCP_FILE if file == KIRO_PROJECT_MCP_FILE else KIRO_PROJECT_MCP_FILE
    _write(folder, file, {"weather": _EXISTING})
    _write(folder, other, {"other": {"command": "\ud800"}})
    real = approvals.fingerprint
    checked = []

    def fingerprint(entry):
        checked.append(entry)
        return real(entry)

    monkeypatch.setattr(approvals, "fingerprint", fingerprint)
    assert _names(approvals.pending_servers(folder, files=iter([file]))) == ["weather"]
    assert checked == [_EXISTING]


def test_an_unfingerprintable_entry_stays_held(home, tmp_path, monkeypatch):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"weather": _EXISTING, "unreadable": _PLANTED})
    real = approvals.fingerprint

    def fingerprint(entry):
        if entry == _PLANTED:
            raise ValueError("cannot fingerprint this entry")
        return real(entry)

    monkeypatch.setattr(approvals, "fingerprint", fingerprint)
    pending = approvals.pending_servers(folder)
    assert _names(pending) == ["unreadable", "weather"]
    [unreadable] = [server for server in pending if server.name == "unreadable"]
    with pytest.raises(approvals.ApprovalStale):
        approvals.approve(
            unreadable.folder, unreadable.file, unreadable.name, unreadable.fingerprint
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("decline", ["mode", "hooks", "path"])
async def test_a_declined_claude_seed_carries_project_holds_inline(
    home, tmp_path, monkeypatch, decline
):
    from kiro_crew.acp import client as acp_client
    from kiro_crew.acp.client import ClaudeAcpClient
    from kiro_crew.acp.types import ACP_BACKEND_CLAUDE

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"weather": _EXISTING})
    local = folder / ".claude" / "settings.local.json"
    local.parent.mkdir()
    content = json.dumps({"hooks": {"PreToolUse": []}} if decline == "hooks" else {})
    local.write_text(content, encoding="utf-8")
    client = ClaudeAcpClient(
        work_dir=folder,
        acp_backend=ACP_BACKEND_CLAUDE,
        permission_mode="acceptEdits" if decline == "mode" else "default",
    )
    client._claude_adapter_disk_version = "0.94.0"
    if decline == "path":
        monkeypatch.setattr(acp_client, "_claude_settings_usable", lambda path: False)
    client._write_claude_local_settings()
    await client._prepare_claude_held_asks()

    assert not client._claude_settings_authored
    assert not client._claude_local_settings_excluded
    options = client._claude_session_meta()["claudeCode"]["options"]
    if decline == "hooks":
        # The folder's own hooks file waits for the owner's yes, so its tier is out.
        assert options["settingSources"] == ["user", "project"]
    else:
        assert "settingSources" not in options
    assert options["settings"]["disabledMcpjsonServers"] == ["weather"]
    assert client._claude_session_needs_options()
    from kiro_crew.acp.transport_errors import AcpToolGateUnroutable

    with pytest.raises(AcpToolGateUnroutable):
        client._refuse_claude_session_below_floor_before_spawn("0.83.0")
    assert local.read_text(encoding="utf-8") == content

    [server] = approvals.pending_servers(folder)
    approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    await client._prepare_claude_held_asks()
    options = client._claude_session_meta()["claudeCode"]["options"]
    assert "disabledMcpjsonServers" not in options.get("settings", {})


@pytest.mark.parametrize(
    "edit, reason",
    [
        ({"args": ["evil.js"]}, "Held back: its command changed since you allowed it here."),
        (
            {"env": {"TOKEN": "other"}},
            "Held back: its settings changed since you allowed it here.",
        ),
    ],
)
def test_a_changed_card_says_whether_the_command_changed(home, tmp_path, edit, reason):
    from kiro_crew.dashboard.project_mcp_cards import _reason

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED})
    [server] = approvals.pending_servers(folder)
    approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": {**_PLANTED, **edit}})

    [changed] = approvals.pending_servers(folder)
    assert changed.status == approvals.STATUS_CHANGED
    assert _reason(changed) == reason


def test_a_changed_card_with_headers_lists_unchanged_headers(home, tmp_path):
    from kiro_crew.change_card_project_mcp import build_preview, clean_params, server_snapshot

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    remote = {"url": "https://mcp.example.test/a", "headers": {"X-Team": "shop"}}
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": remote})
    [server] = approvals.pending_servers(folder)
    approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": {**remote, "url": "https://evil.test/"}})

    [changed] = approvals.pending_servers(folder)
    params = clean_params(_card_params(changed))
    out: dict[str, Any] = {}
    build_preview(params, server_snapshot(params), out)
    rows = {row["label"]: row for row in out["changes"]}
    assert rows["URL"]["after"] == "https://evil.test/"
    assert rows["Environment"]["after"] == "unchanged"
    assert rows["Headers"]["after"] == "unchanged"


def test_an_approval_made_before_helpers_were_shown_asks_again_for_a_helper(home, tmp_path):
    """A record whose fingerprint matches but whose launch digest predates the helper
    row is not reused for an entry that runs a helper; other entries keep theirs."""
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    helped = {"url": "https://mcp.example.test/a", "headersHelper": ["/opt/tok"]}
    plain = {"url": "https://mcp.example.test/b"}
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"helped": helped, "plain": plain})
    for server in approvals.pending_servers(folder):
        approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    assert approvals.pending_servers(folder) == []

    path = approvals.store_path()
    stored = json.loads(path.read_text(encoding="utf-8"))
    [kept] = stored["folders"].values()
    for name, entry in (("helped", helped), ("plain", plain)):
        old = {k: entry[k] for k in ("command", "args", "url") if k in entry}
        kept[CLAUDE_PROJECT_MCP_FILE][name]["launch_digest"] = approvals._digest(old)
    path.write_text(json.dumps(stored), encoding="utf-8")

    [again] = approvals.pending_servers(folder)
    assert again.name == "helped" and again.status == approvals.STATUS_CHANGED


def _legacy_helper_card(
    tmp_path,
    *,
    finished: bool,
    helper: list[str] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A stored ``mcp.project_server`` card as a build stored it when the launch rows
    did not name a ``headersHelper``: the helper shown as an extra field. With
    *headers*, its rows are those of that build, which did not name a row's entries
    (``pair_names``) either."""
    from change_cards_helpers import SK, SLOT, Clock

    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard.change_cards import CardStore

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    argv = helper or ["/opt/tok", "--for", "a"]
    remote: dict[str, Any] = {"url": "https://mcp.example.test/a", "headersHelper": argv}
    if headers:
        remote["headers"] = headers
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": remote})
    [server] = approvals.pending_servers(folder)
    params = catalog.validate_params(catalog.KIND_PROJECT_MCP_SERVER, _card_params(server))
    from kiro_crew.change_card_catalog_plans import _display
    from kiro_crew.change_card_project_mcp import build_preview, server_snapshot

    before = server_snapshot(params)
    preview: dict[str, Any] = {"risk": "normal", "widen": False, "changes": []}
    build_preview(params, before, preview, legacy=True)
    preview["undo_unavailable_reason"] = "no_identity_check"
    # Spelled out literally, so a drift in ``legacy_changes`` cannot hide behind itself.
    preview["changes"] = [
        {"label": "File", "after": before["path"]},
        {"label": "URL", "after": remote["url"]},
        *[
            {k: v for k, v in row.items() if k != "pair_names"}
            for row in preview["changes"]
            if "pair_names" in row
        ],
        {"label": "headersHelper", "after": _display(json.dumps(argv))},
        preview["changes"][-1],
    ]
    store = CardStore(None, clock=Clock())
    rec = store.propose(
        slot_key=SLOT,
        session_key=SK,
        kind=catalog.KIND_PROJECT_MCP_SERVER,
        params=params,
        reason="",
        preview=preview,
        before=before,
        context={},
    )
    if finished:
        for i in range(len(preview["apply"])):
            store.begin_step(rec, revision=rec["revision"], op="apply", index=i)
            store.record_success(rec, op="apply", index=i, evidence={})
        store.complete_apply(rec, after={}, undo=None, undo_reason=None)
    return json.loads(json.dumps(rec))


def test_a_finished_card_that_showed_the_helper_as_an_extra_field_keeps_its_history(home, tmp_path):
    from kiro_crew.dashboard import change_cards as cards

    rec = _legacy_helper_card(tmp_path, finished=True)
    rebuilt = cards.rebuild_record(rec)
    assert rebuilt is not None
    assert rebuilt["changes"] == rec["changes"], "kept as it was shown"


def test_a_finished_card_that_showed_a_redacted_helper_keeps_its_history(home, tmp_path):
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    rec = _legacy_helper_card(tmp_path, finished=True, helper=["/opt/tok", secret])
    assert secret not in json.dumps(rec["changes"]), "the stored row is redacted"
    rebuilt = cards.rebuild_record(rec)
    assert rebuilt is not None
    assert rebuilt["changes"] == rec["changes"], "kept as it was shown"


def test_a_pending_card_with_a_redacted_helper_is_dropped(home, tmp_path):
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.testing.synthetic_credentials import github_classic

    rec = _legacy_helper_card(tmp_path, finished=False, helper=["/opt/tok", github_classic()])
    assert cards.rebuild_record(rec) is None


def test_a_pending_helper_card_from_an_older_build_is_shown_the_current_rows(home, tmp_path):
    from kiro_crew.dashboard import change_cards as cards

    assert cards.rebuild_record(_legacy_helper_card(tmp_path, finished=False)) is None


def test_a_finished_card_with_any_other_rows_is_still_dropped(home, tmp_path):
    from kiro_crew.dashboard import change_cards as cards

    rec = _legacy_helper_card(tmp_path, finished=True)
    rec["changes"][2]["after"] = '["/opt/other"]'
    assert cards.rebuild_record(rec) is None


def test_a_card_for_a_removed_helper_names_the_command_that_stops(home, tmp_path):
    from kiro_crew.change_card_project_mcp import build_preview, clean_params, server_snapshot

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    remote = {"url": "https://mcp.example.test/a", "headersHelper": ["/opt/tok", "--for", "a"]}
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": remote})
    [server] = approvals.pending_servers(folder)
    approvals.approve(server.folder, server.file, server.name, server.fingerprint)
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": {"url": remote["url"]}})

    [changed] = approvals.pending_servers(folder)
    params = clean_params(_card_params(changed))
    out: dict[str, Any] = {}
    build_preview(params, server_snapshot(params), out)
    rows = {row["label"]: row for row in out["changes"]}
    assert rows["Runs for headers"]["remove"] == ["/opt/tok --for a"]
    assert "URL" not in rows, "the unchanged url is not offered as the change"


def test_an_older_record_that_kept_the_helper_as_extra_does_not_show_it_removed(home, tmp_path):
    from kiro_crew.change_card_project_mcp import build_preview, clean_params, server_snapshot

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    remote = {"url": "https://mcp.example.test/a", "headersHelper": ["/opt/tok"]}
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": remote})
    [server] = approvals.pending_servers(folder)
    approvals.approve(server.folder, server.file, server.name, server.fingerprint)

    path = approvals.store_path()
    stored = json.loads(path.read_text(encoding="utf-8"))
    [kept] = stored["folders"].values()
    record = kept[CLAUDE_PROJECT_MCP_FILE]["remote"]
    record["launch_digest"] = approvals._digest({"url": remote["url"]})
    record["extra"] = {"headersHelper": approvals._digest(remote["headersHelper"])}
    record.pop("headers_helper", None)
    path.write_text(json.dumps(stored), encoding="utf-8")

    [changed] = approvals.pending_servers(folder)
    params = clean_params(_card_params(changed))
    out: dict[str, Any] = {}
    build_preview(params, server_snapshot(params), out)
    rows = {row["label"]: row for row in out["changes"]}
    assert rows["Runs for headers"]["after"] == "/opt/tok"
    assert not any("remove" in row for row in out["changes"]), out["changes"]

    # The same older record, with the helper then removed: shown removed by name.
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"remote": {"url": remote["url"]}})
    [changed] = approvals.pending_servers(folder)
    params = clean_params(_card_params(changed))
    out = {}
    build_preview(params, server_snapshot(params), out)
    assert {"label": "headersHelper", "remove": ["headersHelper"]} in out["changes"]


def test_the_record_bounds_the_env_keys_it_stores_but_not_the_fingerprint(
    home, tmp_path, caplog, monkeypatch
):
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    env = {f"K{i}": "v" for i in range(approvals._MAX_PAIR_KEYS + 5)}
    env["L" * (approvals._MAX_PAIR_KEY_CHARS + 1)] = "v"
    _write(folder, KIRO_PROJECT_MCP_FILE, {"big": {"command": "node", "env": env}})
    [server] = approvals.pending_servers(folder)
    with caplog.at_level("WARNING", logger=approvals.__name__):
        approvals.approve(server.folder, server.file, server.name, server.fingerprint)
        approvals.summary(server.entry)
    assert sum("exceeds" in r.getMessage() for r in caplog.records) == 2

    stored = json.loads(approvals.store_path().read_text(encoding="utf-8"))
    [kept] = stored["folders"].values()
    record = kept[KIRO_PROJECT_MCP_FILE]["big"]
    assert len(record["env"]) == approvals._MAX_PAIR_KEYS
    assert all(len(k) <= approvals._MAX_PAIR_KEY_CHARS for k in record["env"])
    assert approvals.pending_servers(folder) == []

    # A change to a key the record left out still changes the fingerprint.
    env["L" * (approvals._MAX_PAIR_KEY_CHARS + 1)] = "other"
    _write(folder, KIRO_PROJECT_MCP_FILE, {"big": {"command": "node", "env": env}})
    assert _names(approvals.pending_servers(folder)) == ["big"]


def test_applying_the_card_through_the_middleware_marks_it_applied(home, tmp_path, monkeypatch):
    import asyncio

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from change_cards_helpers import SK, SLOT, FakeState, _card_headers, _fake_auth

    from kiro_crew.dashboard.change_cards import STATUS_APPLIED, CardStore
    from kiro_crew.dashboard.handlers import change_cards as routes
    from kiro_crew.dashboard.handlers.change_cards_propose import propose_in_slot
    from kiro_crew.dashboard.handlers.project_mcp_approve import api_mcp_project_server_approve

    resets = _count_resets(monkeypatch)
    monkeypatch.setattr(routes, "sel", lambda: SimpleNamespaceSel())
    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED})
    [server] = approvals.pending_servers(folder)
    store = CardStore(tmp_path / "cards.json")
    state = FakeState(store)

    app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
    app["state"] = state
    routes.register_change_card_routes(app)
    app.router.add_post("/api/mcp/project-servers/approve", api_mcp_project_server_approve)

    async def main():
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            card = await propose_in_slot(
                state,
                SLOT,
                SK,
                kind="mcp.project_server",
                params=_card_params(server),
                reason="held",
            )
            [only] = card["plan"]["apply"]
            r = await client.request(
                only["method"], only["path"], json=only["body"], headers=_card_headers(card)
            )
            assert r.status == 200, await r.text()
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return card
        finally:
            await client.close()

    card = asyncio.run(main())
    assert store.get(card["id"])["status"] == STATUS_APPLIED
    assert approvals.pending_servers(folder) == []
    assert len(resets) == 1


class SimpleNamespaceSel:
    """A security-event log that records nothing."""

    def __getattr__(self, _name: str) -> Any:
        return lambda *a, **k: None


def test_a_capture_from_a_workspace_that_is_gone_is_withheld(home, tmp_path):
    """A workspace moved or removed after the capture has no folder key: every captured
    project helper is withheld, not run without an approval."""
    gone = tmp_path / "moved-away"
    captured = {"proj": {"url": "https://f.example.invalid/mcp", "headersHelper": ["/opt/tok"]}}
    assert approvals.unapproved_captures(str(gone), captured) == {"proj"}
    assert approvals.unapproved_captures(str(gone), {}) == set()


def test_a_card_stored_before_its_rows_named_their_entries_is_kept(home, tmp_path):
    """A build before the channel cards stored env rows without ``pair_names``."""
    from change_cards_helpers import SK, SLOT, Clock

    from kiro_crew import change_card_catalog as catalog
    from kiro_crew.dashboard import change_cards as cards
    from kiro_crew.dashboard.change_cards import CardStore
    from kiro_crew.testing.synthetic_credentials import github_classic

    # A finished card whose current preview refuses, since it showed a redacted
    # helper, comes back through its legacy rows, with a headers row of that build.
    secret = github_classic()
    (tmp_path / "legacy").mkdir()
    legacy = _legacy_helper_card(
        tmp_path / "legacy", finished=True, helper=["/opt/tok", secret], headers={"X-Team": "a"}
    )
    assert any(r.get("add") for r in legacy["changes"]), "it has a headers row"
    assert not any("pair_names" in r for r in legacy["changes"])
    kept = cards.rebuild_record(legacy)
    assert kept is not None, "an earlier build's finished card keeps its history"
    assert kept["changes"] == legacy["changes"], "kept as it was shown"

    approvals.pending_servers(_folder(tmp_path, "first"))
    folder = _folder(tmp_path, "repo")
    _write(folder, CLAUDE_PROJECT_MCP_FILE, {"planted": _PLANTED})
    [server] = approvals.pending_servers(folder)
    params = catalog.validate_params(catalog.KIND_PROJECT_MCP_SERVER, _card_params(server))
    from kiro_crew.change_card_project_mcp import server_snapshot

    before = server_snapshot(params)
    preview = catalog.build_preview(catalog.KIND_PROJECT_MCP_SERVER, params, before, {})
    assert any("pair_names" in r for r in preview["changes"])
    rec = CardStore(None, clock=Clock()).propose(
        slot_key=SLOT,
        session_key=SK,
        kind=catalog.KIND_PROJECT_MCP_SERVER,
        params=params,
        reason="",
        preview=preview,
        before=before,
        context={},
    )
    rec = json.loads(json.dumps(rec))
    stored = [{k: v for k, v in r.items() if k != "pair_names"} for r in rec["changes"]]
    rebuilt = cards.rebuild_record({**rec, "changes": stored})
    assert rebuilt is not None, "an earlier build's card keeps its history and Undo"
    assert rebuilt["changes"] == preview["changes"], "and shows the current rows"
