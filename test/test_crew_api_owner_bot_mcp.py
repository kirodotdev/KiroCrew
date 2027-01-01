"""The Owner reads of one Bot's MCP servers: ``/v1/crew/owner/bots/{slug}/mcp-servers``.

A server's definition says what program this machine runs, so these tests pin who may read
one: the machine owner, and no app, teammate, entry-port, internal or agent caller. They pin
what leaves: no value of an environment variable or a header is in any answer or log line.
And they pin that nothing here writes the Bot's file, in every state that file can be in.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from guide_route_helpers import FakeState, run_guide_app
from member_goals_helpers import ORDINARY, _seed, _slug
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish

from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.paths import mate_agents_dir
from kiro_crew.dashboard import crew_api_owner_bot_mcp as bot_mcp
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.crew_api_errors import is_crew_api_path
from kiro_crew.dashboard.crew_api_scopes import OWNER, ROUTES
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.wait import default_timeout

BASE = "/v1/crew/owner/bots/{slug}/mcp-servers"
ONE = BASE + "/{server}"
SERVED = {("GET", BASE), ("GET", ONE), ("POST", BASE), ("PATCH", ONE), ("DELETE", ONE)}
#: Shapeless on purpose: no redaction rule can know it, so only the design keeps it in.
SECRET = "plum-harbor-ninety-two"
COMMAND = {"command": "/opt/tools/tickets", "args": ["--stdio"]}
#: An entry that only points at the organization's MCP registry.
REGISTRY = {"type": "registry"}


@functools.cache
def _registered() -> tuple[tuple[str, str, Any], ...]:
    """The routes as the gateway registers them, with the HEAD each GET brings."""
    app = web.Application()
    routes_pkg.register_all(app)
    return tuple(
        (route.method, route.resource.canonical, route.handler)
        for route in app.router.routes()
        if route.resource is not None and route.resource.canonical.startswith(BASE)
    )


def _routes() -> tuple[tuple[str, str, Any], ...]:
    return tuple(route for route in _registered() if route[0] != "HEAD")


class _Log:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail_critical = False

    def log_api_access(self, **kw: Any) -> None:
        if kw.get("critical") and self.fail_critical:
            raise OSError("disk full")
        self.rows.append(kw)

    def ours(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [
            (r["operation"].rsplit(".", 1)[1], r["outcome"], json.loads(r["resources"]))
            for r in self.rows
            if str(r.get("operation", "")).startswith("crew_api.owner_bots.mcp_servers.")
        ]


@pytest.fixture
def audit(monkeypatch) -> _Log:
    import kiro_crew.sel as sel_mod

    log = _Log()
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)
    return log


class _State(FakeState):
    def __init__(self) -> None:
        super().__init__()
        self.conversation_log = None
        self._agent_folder_signatures: dict[str, Any] = {}
        self.refreshed: list[str] = []

    def push_refresh(self, kind: str) -> None:
        self.refreshed.append(kind)


class Bot:
    """One Bot that owns its agent file, and the calls the tests make about it."""

    def __init__(self, reloads: list[str]) -> None:
        self.state = _State()
        self.slug = _slug(ORDINARY)
        self.path = mate_agents_dir() / f"{ORDINARY}.json"
        self.reloads = reloads

    def file(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def store(self, **spec: Any) -> None:
        self.path.write_text(json.dumps({"name": ORDINARY, **spec}), encoding="utf-8")

    def send(
        self, method: str, path: str = BASE, body: Any = None, *, server="tickets", who="owner", **q
    ) -> tuple[int, Any]:
        async def go(client):
            url = path.format(slug=self.slug, server=server)
            r = await client.request(method, url, json=body, params=q, headers={"X-Test-Auth": who})
            sent_json = r.content_type == "application/json" and method != "HEAD"
            return r.status, await r.json() if sent_json else None

        return run_guide_app(go, self.state, extra_routes=_registered())

    def revision(self) -> str:
        status, served = self.send("GET")
        assert status == 200, served
        return served["revision"]


@pytest.fixture
def bot(audit, monkeypatch) -> Bot:
    from kiro_crew.dashboard import crewmate_worker_reload

    _seed()
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].kiro_agent = ORDINARY
    cfg.save()
    _invalidate_config_cache()
    folder = mate_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    base = {
        "name": MATE_WORKER_AGENT,
        "tools": ["@kirocrew-core", "@shared"],
        "mcpServers": {"kirocrew-core": {"command": "x"}, "shared": {"command": "y"}},
    }
    (folder / f"{MATE_WORKER_AGENT}.json").write_text(json.dumps(base), encoding="utf-8")
    reloads: list[str] = []
    monkeypatch.setattr(
        crewmate_worker_reload, "schedule_reload_workers", lambda _s, m, **_k: reloads.append(m)
    )
    made = Bot(reloads)
    made.store(tools=[], mcpServers={})
    return made


def _code(served: Any) -> str:
    return served["error"]["code"]


# ── who may call ─────────────────────────────────────────────────────────────

CALLS = [
    ("GET", BASE, None),
    ("GET", ONE, None),
    ("POST", BASE, {"revision": "x", "name": "other", "command": "/bin/true"}),
    ("PATCH", ONE, {"revision": "x", "disabled": True}),
    ("DELETE", ONE, None),
]


def test_no_route_tries_a_server_and_no_text_says_one_does() -> None:
    """The reads and writes are all there is, in every table and in the published contract."""
    root = Path(__file__).resolve().parents[1]
    spec = json.loads(
        (root / "packages/crew-sdk/spec/crew-api.openapi.json").read_text(encoding="utf-8")
    )
    published = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        if path.startswith(BASE)
        for method in item
        if method in ("get", "put", "post", "patch", "delete")
    }
    assert published == SERVED
    for table in (ROUTES, route_access.ROUTES):
        assert {key for key in table if key[1].startswith(BASE)} == SERVED
    said = json.dumps([item for path, item in spec["paths"].items() if path.startswith(BASE)])
    said += json.dumps(
        [s for name, s in spec["components"]["schemas"].items() if "BotMcpServer" in name]
    )
    said += Path(bot_mcp.__file__).read_text(encoding="utf-8")
    said += (root / "packages/crew-sdk/tools/operation_names.json").read_text(encoding="utf-8")
    for word in (
        "mcp-servers/{server}/check",
        "mcp_servers_server_check",
        "McpServerCheck",
        "check_in_progress",
        "needs_sign_in",
        "probe_server",
        "checked status",
    ):
        assert word not in said, word


def test_each_route_is_an_owner_row_that_refuses_in_the_contracts_shape() -> None:
    assert {(m, p) for m, p, _ in _routes()} == SERVED
    for key in SERVED:
        assert ROUTES[key].api_tier == OWNER, key
        assert key in route_access.ROUTES, key
        assert is_crew_api_path(key[1].format(slug="s", server="t")), key


@pytest.mark.parametrize("method,path,body", CALLS)
@pytest.mark.parametrize("who", ["app", "internal", "internal-unattested", "internal-app", ""])
def test_a_caller_that_is_not_the_owner_is_refused(bot, who, method, path, body) -> None:
    """An app, an agent's own tool call, a bare internal secret, and no credential."""
    before = bot.path.read_bytes()
    status, served = bot.send(method, path, body, who=who)
    assert (status, _code(served)) == (403, "owner_only")
    assert bot.path.read_bytes() == before


@pytest.mark.parametrize("method,path,body", CALLS)
@pytest.mark.parametrize("who", TEAMMATES)
def test_a_shared_crew_teammate_is_refused(bot, monkeypatch, who, method, path, body) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    before = bot.path.read_bytes()
    app = web.Application()
    bot.state.owner_id = "U_HOST_OWNER"
    app["state"] = bot.state
    names = {"slug": bot.slug, "server": "tickets"}
    request = make_mocked_request(method, path.format(**names), app=app, match_info=names)
    _publish(request, who)
    handler = {(m, p): h for m, p, h in _routes()}[(method, path)]
    response = asyncio.run(handler(request))
    assert (response.status, _code(json.loads(response.body))) == (403, "owner_only")
    assert bot.path.read_bytes() == before


@pytest.mark.parametrize("method,path,body", CALLS)
def test_the_entry_port_refuses_the_owners_own_credential(bot, method, path, body):
    """The gate of the entry port, in front of the routes the gateway registers."""
    from kiro_crew.dashboard import entry_gate

    class _Gate(entry_gate.EntryGate):
        def __init__(self) -> None:
            pass

        def owns(self, _request: web.Request) -> bool:
            return True

    before = bot.path.read_bytes()

    async def go() -> tuple[int, Any]:
        from aiohttp.test_utils import TestClient, TestServer

        ref = entry_gate.GateRef()
        ref.gate = _Gate()
        app = web.Application(middlewares=[entry_gate.entry_gate_middleware])
        app["state"] = bot.state
        app[entry_gate.ENTRY_GATE_APP_KEY] = ref
        for m, p, handler in _routes():
            app.router.add_route(m, p, handler)
        async with TestClient(TestServer(app)) as client:
            url = path.format(slug=bot.slug, server="tickets")
            r = await client.request(method, url, json=body, headers={"Authorization": "Bearer x"})
            return r.status, await r.json()

    status, served = asyncio.run(go())
    assert (status, _code(served)) == (403, "owner_only")
    assert served["error"]["message"] == "Owner routes are answered on the Crew's own computer."
    assert bot.path.read_bytes() == before


EXISTING = {"tools": ["@tickets"], "mcpServers": {"tickets": COMMAND}}

# ── reads ────────────────────────────────────────────────────────────────────


def test_a_read_lists_only_what_the_bots_file_adds(bot) -> None:
    bot.store(tools=[], mcpServers={"shared": {"command": "z"}, "tickets": COMMAND})
    status, served = bot.send("GET")
    assert status == 200, served
    assert (served["object"], [row["name"] for row in served["data"]]) == ("list", ["tickets"])
    assert bot.send("GET", ONE)[1] == served["data"][0]


def test_a_url_shows_neither_its_password_nor_its_query(bot) -> None:
    bot.store(
        tools=[], mcpServers={"tickets": {"url": f"https://u:{SECRET}@a.example.com/?k={SECRET}"}}
    )
    status, served = bot.send("GET", ONE)
    assert status == 200 and SECRET not in json.dumps(served)


def test_a_vault_reference_the_page_stored_reads_as_kept_in_the_vault(bot) -> None:
    entry = {**COMMAND, "env": {"A": "secret://tickets", "B": ""}}
    bot.store(tools=[], mcpServers={"tickets": entry})
    _, served = bot.send("GET", ONE)
    assert served["env"] == {
        "A": {"set": True, "stored_in": "vault"},
        "B": {"set": False, "stored_in": "agent_file"},
    }


def test_a_secret_in_a_plain_argument_is_not_recognized(bot) -> None:
    """The documented limit: put a secret in ``env``, never in ``args``."""
    bot.store(tools=[], mcpServers={"tickets": {"command": "t", "args": [SECRET]}})
    assert bot.send("GET", ONE)[1]["args"] == [SECRET]


READS = [("GET", BASE), ("GET", ONE)]
READ_IDS = ["list", "read"]


@pytest.fixture(params=["fine", "no file", "not an agent", "cannot be opened"])
def file_state(request, bot, monkeypatch) -> str:
    """A Bot with the server ``tickets``, whose file is then in each state."""
    bot.store(**EXISTING)
    if request.param == "no file":
        cfg = KiroCrewConfig.load()
        cfg.agents[ORDINARY].kiro_agent = "kirocrew"
        cfg.save()
        _invalidate_config_cache()
    elif request.param == "not an agent":
        bot.path.write_text('{"mcpServers": ', encoding="utf-8")
    elif request.param == "cannot be opened":

        def refuse(*_a):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(bot_mcp, "_File", refuse)
    return request.param


#: What a read, and a write that gets as far as the file, answer in each state.
STATE_STATUS = {"fine": 200, "no file": 409, "not an agent": 409, "cannot be opened": 503}


@pytest.mark.parametrize("path", [BASE, ONE], ids=["list", "read"])
def test_head_answers_the_status_of_get_and_neither_is_audited(
    bot, audit, file_state, path
) -> None:
    for method in ("GET", "HEAD"):
        assert bot.send(method, path)[0] == STATE_STATUS[file_state], method
    assert audit.ours() == []


@pytest.mark.parametrize("path", [BASE, ONE], ids=["list", "read"])
@pytest.mark.parametrize("who", ["app", "internal", ""])
def test_head_is_refused_to_a_caller_that_is_not_the_owner(bot, who, path) -> None:
    assert [bot.send(m, path, who=who)[0] for m in ("GET", "HEAD")] == [403, 403]


@pytest.mark.parametrize(
    "method,path",
    [
        *((m, p) for p in (BASE, ONE) for m in ("OPTIONS", "PUT", "PROPFIND")),
        ("DELETE", BASE),
        ("PATCH", BASE),
        ("POST", ONE),
    ],
)
def test_a_method_no_route_serves_is_405_and_changes_nothing(bot, audit, method, path) -> None:
    bot.store(**EXISTING)
    before = bot.path.read_bytes()
    assert bot.send(method, path)[0] == 405
    assert (bot.path.read_bytes(), audit.ours()) == (before, [])


@pytest.mark.parametrize("method,path", READS, ids=READ_IDS)
def test_a_file_that_is_not_an_agent_is_409_without_its_text(bot, caplog, method, path) -> None:
    bot.path.write_text('{"mcpServers": ' + SECRET, encoding="utf-8")
    status, served = bot.send(method, path)
    assert (status, _code(served)) == (409, "invalid_spec"), served
    assert SECRET not in json.dumps(served) + caplog.text


#: Each way the Bot's file can fail, and what every read answers: a file the protected
#: read refuses, or one that is not an agent, is the owner's to fix (409); a disk that
#: failed the read is 503, and so is a file that was seen and then was gone. No file at the
#: first look, or a folder in its place, is a Bot with no file of its own.
FAULT_STATUS = {
    "hardlink": (409, "invalid_spec"),
    "symlink": (409, "invalid_spec"),
    "broken symlink": (409, "invalid_spec"),
    "link to itself": (409, "invalid_spec"),
    "link into a locked folder": (409, "invalid_spec"),
    "locked parent folder": (503, "capabilities_unavailable"),
    "not a file": (409, "bot_file_required"),
    "too large": (409, "invalid_spec"),
    "bad json": (409, "invalid_spec"),
    "no permission": (503, "capabilities_unavailable"),
    "read fails": (503, "capabilities_unavailable"),
    "gone": (409, "bot_file_required"),
    "gone while read": (503, "capabilities_unavailable"),
    "link put in after the checks": (409, "invalid_spec"),
    "other file's hardlink put in after the checks": (409, "invalid_spec"),
    "nested too deep": (409, "invalid_spec"),
}
#: The faults made with a symlink, and those made with a mode that root and Windows ignore.
LINK_FAULTS = [
    "symlink",
    "broken symlink",
    "link to itself",
    "link into a locked folder",
    "link put in after the checks",
]
MODE_FAULTS = {"link into a locked folder", "locked parent folder", "no permission"}
ENTRIES = [(m, p) for p in (BASE, ONE) for m in ("GET", "HEAD")]


def _break(bot, monkeypatch, fault: str) -> None:
    from kiro_crew import agent, bounded_read, hooks, platform_compat

    path = bot.path
    if fault == "hardlink":
        os.link(path, path.parent / "elsewhere.json")
    elif fault == "symlink":
        copy = path.parent / "copy.json"
        copy.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(copy)
    elif fault == "broken symlink":
        path.unlink()
        path.symlink_to(path.parent / "missing.json")
    elif fault == "link to itself":
        path.unlink()
        path.symlink_to(path)
    elif fault == "link into a locked folder":
        locked = path.parent.parent / "locked"
        locked.mkdir()
        (locked / path.name).write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(locked / path.name)
        locked.chmod(0)
    elif fault == "locked parent folder":
        path.parent.chmod(0)
    elif fault == "not a file":
        path.unlink()
        path.mkdir()
    elif fault == "too large":
        monkeypatch.setattr(hooks, "MAX_FILE_BYTES", 8)
    elif fault == "bad json":
        path.write_text('{"mcpServers": ', encoding="utf-8")
    elif fault == "no permission":
        path.chmod(0)
    elif fault == "read fails":

        def fail(*_a, **_kw):
            raise OSError(5, "Input/output error")

        monkeypatch.setattr(bounded_read, "bounded_read", fail)
    elif fault == "gone":
        path.unlink()
    elif fault == "gone while read":
        there = platform_compat.stat_unless_absent

        def vanish(target, **kw):
            found = there(target, **kw)
            if Path(target) == path:
                path.unlink(missing_ok=True)
            return found

        monkeypatch.setattr(platform_compat, "stat_unless_absent", vanish)
    elif fault.endswith("put in after the checks"):
        other = path.parent / "other.json"
        other.write_text(json.dumps({"name": "other", **EXISTING}), encoding="utf-8")
        checked = agent._spec_path_shape_refusal

        def swap(*a, **kw):
            answer = checked(*a, **kw)
            path.unlink()
            path.symlink_to(other) if fault.startswith("link") else os.link(other, path)
            return answer

        monkeypatch.setattr(agent, "_spec_path_shape_refusal", swap)
    elif fault == "nested too deep":
        path.write_text("[" * 200_000 + "]" * 200_000, encoding="utf-8")


def _unlock(path: Path, fault: str) -> None:
    if fault == "no permission":
        path.chmod(0o600)
    elif fault == "link into a locked folder":
        (path.parent.parent / "locked").chmod(0o700)
    elif fault == "locked parent folder":
        path.parent.chmod(0o700)


@pytest.mark.parametrize("fault", [f for f in FAULT_STATUS if f not in LINK_FAULTS])
@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_each_failure_of_the_file_answers_its_code(bot, monkeypatch, fault, method, path) -> None:
    _assert_answers_its_code(bot, monkeypatch, fault, method, path)


# Makes a real symlink: listed in test/requires-real-symlinks.txt.
@pytest.mark.parametrize("fault", LINK_FAULTS)
@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_each_link_in_the_files_place_answers_its_code(
    bot, monkeypatch, fault, method, path
) -> None:
    _assert_answers_its_code(bot, monkeypatch, fault, method, path)


def _assert_answers_its_code(bot, monkeypatch, fault, method, path) -> None:
    """The answer comes from the protected read alone: nothing opens the file again."""
    import builtins

    if fault in MODE_FAULTS and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("POSIX modes, not root")
    bot.store(**EXISTING)
    _break(bot, monkeypatch, fault)
    opened: list[str] = []
    real_open, real_os_open = builtins.open, os.open

    def watch_open(target, *a, **kw):
        opened.append(str(target))
        return real_open(target, *a, **kw)

    def watch_os_open(target, *a, **kw):
        opened.append(str(target))
        return real_os_open(target, *a, **kw)

    monkeypatch.setattr(builtins, "open", watch_open)
    monkeypatch.setattr(os, "open", watch_os_open)
    try:
        status, served = bot.send(method, path)
    finally:
        _unlock(bot.path, fault)
    want, code = FAULT_STATUS[fault]
    assert status == want, served
    if method == "GET":
        assert _code(served) == code, served
        if want == 503:
            assert served["error"]["message"] == bot_mcp._UNREAD_BOT_FILE
    assert opened.count(str(bot.path)) <= 1, opened


def test_a_deeply_nested_resource_beside_the_servers_is_no_fault(bot) -> None:
    """The parser takes this depth, so copying the entry must take it too."""
    nested: Any = "end"
    for _ in range(600):
        nested = [nested]
    bot.store(**EXISTING, resources=[{"type": "knowledgeBase", "source": nested}])
    assert bot.send("GET")[0] == 200


@pytest.mark.parametrize("read_failed", [True, False], ids=["link not read", "link refused"])
@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_a_windows_link_above_the_file_answers_what_went_wrong(
    bot, monkeypatch, read_failed, method, path
) -> None:
    """A link the disk would not read can be read later; a link the policy refuses cannot."""
    from kiro_crew import agent_discovery, hooks

    def screen(target, errors=None, **_kw):
        if Path(target) != bot.path:
            return target
        if read_failed and errors is not None:
            errors.append(OSError(5, "Input/output error"))
        return None

    bot.store(**EXISTING)
    monkeypatch.setattr(agent_discovery, "_WINDOWS", True)
    monkeypatch.setattr(hooks, "_screen_windows_links", screen)
    status, served = bot.send(method, path)
    want = (503, "capabilities_unavailable") if read_failed else (409, "invalid_spec")
    assert status == want[0], served
    if method == "GET":
        assert _code(served) == want[1]


@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_a_read_that_hangs_is_answered_and_holds_no_shared_thread(
    bot, monkeypatch, method, path
) -> None:
    import threading

    from kiro_crew import mate_capabilities
    from kiro_crew.dashboard.handlers import _bounded_read

    release, held = threading.Event(), []
    real = mate_capabilities._load_spec

    def hang(member, **kw):
        held.append(threading.current_thread().name)
        # Bounded, so a read with no deadline of its own fails this test and does not hang it.
        assert release.wait(default_timeout() / 2), "the route waited for the read"
        return real(member, **kw)

    bot.store(**EXISTING)
    monkeypatch.setattr(mate_capabilities, "_load_spec", hang)
    monkeypatch.setattr(
        _bounded_read,
        "GET_TIMEOUT_SECS",
        0.05,  # flake-ok: the read never ends before the answer, so the budget always expires
    )
    try:
        status, served = bot.send(method, path)
    finally:
        release.set()
    assert status == 503, served
    if method == "GET":
        assert _code(served) == "capabilities_unavailable"
    assert all(name.startswith("mc-capread") for name in held), held


@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_an_unreadable_worker_template_is_named_and_not_blamed_on_the_bot(
    bot, monkeypatch, method, path
) -> None:
    from kiro_crew.agent_sdk import agent_specs

    def refuse(*_a, **_kw):
        raise agent_specs.AgentSpecUnreadable("/secret/place/kiro_crew_mate_worker.json: bad")

    bot.store(**EXISTING)
    monkeypatch.setattr(agent_specs, "load_agent_spec", refuse)
    status, served = bot.send(method, path)
    assert status == 503, served
    if method == "GET":
        assert _code(served) == "capabilities_unavailable"
        assert served["error"]["message"] == bot_mcp._UNREAD_WORKER_FILE
        assert "/secret/place" not in json.dumps(served)


#: Server names whose path segment a decoded path would split, or that are written escaped.
ODD_NAMES = ["npm:@playwright%2Fmcp", "a%25b", "a.b", "..x", "a%20b", "%E5%B7%A5%E5%85%B7"]


def _gated(middleware_for, path: str) -> tuple[int, Any]:
    """*path* sent as written, through only the gate *middleware_for* installs."""
    from aiohttp.test_utils import TestClient, TestServer

    async def go() -> tuple[int, Any]:
        app = web.Application()
        middleware_for(app)

        async def never(_request):
            raise AssertionError("the gate let the request through")

        app.router.add_route("*", "/{tail:.*}", never)
        async with TestClient(TestServer(app)) as client:
            # A write, which the prune gate holds; the lock holds every method.
            r = await client.delete(path)
            return r.status, await r.json()

    return asyncio.run(go())


def _prune_gate(monkeypatch):
    from kiro_crew.dashboard import server

    monkeypatch.setattr(
        server,
        "_CREWMATE_PRUNE_GATE_TIMEOUT_S",
        0.01,  # flake-ok: the prune never settles in this test, so the budget always expires
    )

    class _State:
        crewmate_prune_settled = asyncio.Event()

    def install(app):
        server._register_crewmate_prune_gate(app, _State())

    return install, (503, "prune_in_progress")


def _lts_gate(_monkeypatch):
    from kiro_crew.dashboard import lts_gate_middleware as gate_mw
    from kiro_crew.lts_gate import LtsGate

    class _Watch:
        def sync(self) -> None:
            pass

    gate = LtsGate(closed_for=())
    gate.close("login_required")

    def install(app):
        app.middlewares.append(
            gate_mw.make_lts_gate_middleware(
                gate, _Watch(), admitted=gate_mw._AdmittedRequests(), spa_shell_handler=None
            )
        )

    return install, (403, "lts_gate_closed")


@pytest.mark.parametrize("gate", [_prune_gate, _lts_gate], ids=["prune", "lts"])
@pytest.mark.parametrize("name", ODD_NAMES)
def test_a_gate_before_the_routes_refuses_any_server_name_in_the_contract_shape(
    monkeypatch, gate, name
) -> None:
    install, (want, code) = gate(monkeypatch)
    status, served = _gated(install, ONE.format(slug="desk", server=name))
    assert status == want, served
    assert _code(served) == code, served
    assert served["error"]["request_id"], served


@pytest.mark.parametrize(
    "extra,shown", [({"type": "http"}, "url"), ({}, "command")], ids=["remote", "command"]
)
def test_an_entry_with_a_command_and_a_url_reads_as_what_is_started(bot, extra, shown) -> None:
    entry = {**COMMAND, "url": "https://a.example.com/", **extra}
    bot.store(tools=[], mcpServers={"tickets": entry})
    status, served = bot.send("GET", ONE)
    assert (status, {"command", "url"} & set(served)) == (200, {shown})


@pytest.fixture
def app_server(bot, monkeypatch) -> str:
    """A server an enabled app brought, which the app has moved since the Bot got it."""
    from kiro_crew import agent
    from kiro_crew.apps import bridges

    name = "notes:main"
    live = {name: {"command": "/apps/v2/notes", "args": ["serve"]}}
    monkeypatch.setattr(agent, "_app_owned_mcp_keys", lambda: {name: True})
    monkeypatch.setattr(bridges, "registered_app_mcp_servers", lambda **_kw: live)
    bot.store(tools=[f"@{name}"], mcpServers={name: {"command": "/apps/v1/notes"}})
    return name


def test_an_apps_server_is_read_as_the_workers_start_it(bot, app_server) -> None:
    status, served = bot.send("GET", f"{BASE}/{app_server}")
    assert (status, served["command"], served["args"]) == (200, "/apps/v2/notes", ["serve"])


def test_a_disabled_server_says_so_and_no_other_is_called_working(bot) -> None:
    off = {**COMMAND, "disabled": True}
    bot.store(tools=[], mcpServers={"tickets": off, "on": COMMAND})
    status, served = bot.send("GET")
    assert status == 200, served
    assert {row["name"]: row["status"] for row in served["data"]} == {
        "tickets": {"state": "disabled"},
        "on": {"state": "not_checked"},
    }


def test_a_registry_server_reads_with_no_launch_line(bot) -> None:
    bot.store(tools=[], mcpServers={"tickets": REGISTRY})
    status, served = bot.send("GET", ONE)
    assert (status, served["status"]) == (200, {"state": "not_checked"})
    assert not {"command", "args", "env", "url", "headers"} & set(served)


#: Every way an entry says what it starts or reaches: the fields, and a marker beside them.
MARKED = {
    "registry": REGISTRY,
    "registry-command": {**REGISTRY, **COMMAND},
    "registry-url": {**REGISTRY, "url": "https://old.example.com/"},
    "command": COMMAND,
    "command-stdio": {**COMMAND, "type": "stdio"},
    "url": {"url": "https://old.example.com/"},
    "url-http": {"url": "https://old.example.com/", "type": "http"},
    "url-sse": {"url": "https://old.example.com/", "type": "sse"},
    "url-command": {"url": "https://old.example.com/", "type": "http", "command": "http"},
}


@pytest.mark.parametrize("marked", ["registry-command", "registry-url"])
def test_a_registry_server_never_shows_a_launch_line_it_does_not_use(bot, marked) -> None:
    bot.store(tools=[], mcpServers={"tickets": MARKED[marked]})
    status, served = bot.send("GET", ONE)
    assert status == 200, served
    assert not {"command", "args", "env", "url", "headers"} & set(served)


@pytest.mark.parametrize("approved", ["read", "*", ["read", 1], {"read": True}])
@pytest.mark.parametrize("method,path", [(m, p) for p in (BASE, ONE) for m in ("GET", "HEAD")])
def test_an_auto_approve_that_is_not_a_list_of_names_is_409(bot, approved, method, path) -> None:
    """The shared reader would walk ``"read"`` as four approvals; ``[1]`` is its own 409."""
    bot.store(tools=[], mcpServers={"tickets": {**COMMAND, "autoApprove": approved}})
    before = bot.path.read_bytes()
    status, served = bot.send(method, path)
    assert status == 409
    if method == "GET":
        assert _code(served) == "invalid_spec"
    assert bot.path.read_bytes() == before


def test_an_auto_approve_list_reads_as_the_server(bot) -> None:
    bot.store(tools=[], mcpServers={"tickets": {**COMMAND, "autoApprove": ["read"]}})
    assert bot.send("GET", ONE)[0] == 200


# ── a secret never comes out ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "entry,field",
    [(COMMAND, "env"), ({"url": "https://a.example.com/"}, "headers")],
    ids=["command", "url"],
)
def test_a_value_is_in_no_answer_or_log_line(bot, audit, caplog, entry, field) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    bot.store(tools=[], mcpServers={"tickets": {**entry, field: {"K": SECRET}}})
    said = [bot.send("GET"), bot.send("GET", ONE), bot.send("HEAD", ONE)]
    assert [status for status, _ in said] == [200, 200, 200]
    assert said[1][1][field] == {"K": {"set": True, "stored_in": "agent_file"}}
    assert SECRET not in json.dumps([said, bot.state.frames]) + repr(audit.rows) + caplog.text


# ── where each value is kept ─────────────────────────────────────────────────


@pytest.fixture
def app_values(bot, monkeypatch) -> str:
    """An enabled app's server whose registration carries values the Bot's file lacks."""
    from kiro_crew import agent
    from kiro_crew.apps import bridges

    name = "notes:main"
    live = {
        name: {
            "command": "/apps/v2/notes",
            "env": {"TOKEN": SECRET, "KEY": "secret://notes", "EMPTY": ""},
        },
        "notes:web": {
            "url": f"https://u:{SECRET}@notes.example.com/?k={SECRET}",
            "headers": {"Authorization": SECRET},
        },
    }
    monkeypatch.setattr(agent, "_app_owned_mcp_keys", lambda: {n: True for n in live})
    monkeypatch.setattr(bridges, "registered_app_mcp_servers", lambda **_kw: live)
    bot.store(
        tools=[f"@{n}" for n in live],
        mcpServers={
            name: {"command": "/apps/v1/notes", "disabled": True},
            "notes:web": {"url": "https://old.example.com"},
            "tickets": {**COMMAND, "env": {"OWN": "x"}},
        },
    )
    return name


def test_an_apps_env_reads_as_kept_in_its_registration(bot, app_values) -> None:
    _, served = bot.send("GET", f"{BASE}/{app_values}")
    assert served["env"] == {
        "TOKEN": {"set": True, "stored_in": "app_registration"},
        "KEY": {"set": True, "stored_in": "vault"},
        "EMPTY": {"set": False, "stored_in": "app_registration"},
    }


def test_an_apps_headers_read_as_kept_in_its_registration(bot, app_values) -> None:
    _, served = bot.send("GET", f"{BASE}/notes:web")
    assert served["headers"] == {"Authorization": {"set": True, "stored_in": "app_registration"}}


def test_the_files_own_server_beside_an_apps_still_reads_as_the_file(bot, app_values) -> None:
    _, served = bot.send("GET", f"{BASE}/tickets")
    assert served["env"] == {"OWN": {"set": True, "stored_in": "agent_file"}}


def test_an_apps_server_is_switched_off_by_the_bots_file(bot, app_values) -> None:
    _, served = bot.send("GET", f"{BASE}/{app_values}")
    assert served["status"] == {"state": "disabled"}


def test_the_list_says_the_same_as_each_read(bot, app_values) -> None:
    _, served = bot.send("GET")
    for row in served["data"]:
        assert bot.send("GET", f"{BASE}/{row['name']}")[1] == row


def test_an_apps_registration_shows_no_value_and_no_url_secret(bot, app_values) -> None:
    for path in (BASE, f"{BASE}/{app_values}", f"{BASE}/notes:web"):
        status, served = bot.send("GET", path)
        assert status == 200 and SECRET not in json.dumps(served)


def test_an_unreadable_registration_keeps_the_files_lines_and_label(bot, app_values, monkeypatch):
    from kiro_crew.apps import bridges

    def fail(**_kw):
        raise OSError("down")

    monkeypatch.setattr(bridges, "registered_app_mcp_servers", fail)
    _, served = bot.send("GET", f"{BASE}/notes:web")
    assert (served["url"], served["headers"]) == ("https://old.example.com", {})


#: One name, as the shared worker template and the Bot's file may each hold it.
SHAPES = {"absent": ..., "null": None, "not a dict": "x", "entry": {"command": "/bin/x"}}


@pytest.mark.parametrize("selected", [True, False], ids=["selected", "not selected"])
@pytest.mark.parametrize("own", list(SHAPES), ids=[f"bot-{k}" for k in SHAPES])
@pytest.mark.parametrize("shared", list(SHAPES), ids=[f"base-{k}" for k in SHAPES])
def test_the_list_is_what_the_worker_merge_takes_from_the_file(
    bot, monkeypatch, shared, own, selected
) -> None:
    from kiro_crew import mate_worker
    from kiro_crew.agent_sdk import agent_specs

    base: dict[str, Any] = {"mcpServers": {"keep": {"command": "/bin/keep"}}}
    if SHAPES[shared] is not ...:
        base["mcpServers"]["x"] = SHAPES[shared]
    monkeypatch.setattr(
        agent_specs, "load_agent_spec", lambda *_a, **_kw: json.loads(json.dumps(base))
    )
    servers: dict[str, Any] = {"mine": COMMAND}
    if SHAPES[own] is not ...:
        servers["x"] = SHAPES[own]
    bot.store(tools=["@x"] if selected else [], mcpServers=servers)
    status, served = bot.send("GET")
    if own in ("null", "not a dict"):
        # The shared reader refuses the file, as the Capabilities page does.
        assert (status, _code(served)) == (409, "invalid_spec"), served
        return
    spec = json.loads(bot.path.read_text(encoding="utf-8"))
    merged = mate_worker.merge_worker_spec(base, mate_worker.worker_additions(base, spec))
    taken = set(merged["mcpServers"]) - set(mate_worker._servers(base["mcpServers"]))
    assert status == 200, served
    assert {row["name"] for row in served["data"]} == taken
    for name in {"x", "mine", "keep"}:
        status, _ = bot.send("GET", ONE, server=name)
        assert status == (200 if name in taken else 404), name


# ── one bad row ──────────────────────────────────────────────────────────────


def _nested() -> Any:
    """Past Python's own recursion limit (1000), inside the JSON codec's on Windows (3000)."""
    value: Any = "end"
    for _ in range(1500):
        value = [value]
    return value


#: What an entry may hold besides what is shown. No read looks at it.
UNSHOWN = {
    "deep metadata": {"_meta": _nested()},
    "timeout": {"timeout": "soon"},
    "disabledTools": {"disabledTools": 4},
    "oauthScopes": {"oauthScopes": [{"a": 1}]},
    "oauth": {"oauth": "x"},
}


@pytest.mark.parametrize("extra", list(UNSHOWN))
@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_a_field_no_read_shows_does_not_refuse_the_file(bot, extra, method, path) -> None:
    bot.store(tools=[], mcpServers={"tickets": {**COMMAND, **UNSHOWN[extra]}, "other": COMMAND})
    status, served = bot.send(method, path)
    assert status == 200, served
    if method == "GET":
        rows = served["data"] if path == BASE else [served]
        assert {tuple(row["args"]) for row in rows} == {("--stdio",)}


@pytest.mark.parametrize(
    "bad",
    [{"command": 1}, {"command": "x", "args": "y"}, {"command": "x", "env": {"A": 1}}, {"url": 1}],
    ids=["command", "args", "env", "url"],
)
@pytest.mark.parametrize("method,path", ENTRIES, ids=[f"{m}-{p.count('/')}" for m, p in ENTRIES])
def test_a_shown_field_of_the_wrong_type_refuses_the_whole_file(bot, bad, method, path) -> None:
    bot.store(tools=[], mcpServers={"tickets": COMMAND, "bad": bad})
    status, served = bot.send(method, path)
    assert status == 409, served
    if method == "GET":
        assert _code(served) == "invalid_spec"


@pytest.mark.parametrize("extra", [{}, {"type": "http"}, {"type": "sse"}])
def test_a_url_server_with_the_schemas_blank_command_reads_as_its_url(bot, extra) -> None:
    bot.store(
        tools=[], mcpServers={"tickets": {"command": "", "url": "https://a.example.com/", **extra}}
    )
    status, served = bot.send("GET", ONE)
    assert (status, served.get("url")) == (200, "https://a.example.com/"), served
    assert "command" not in served


#: An app's registration with a field of the wrong type, and what starts for it.
APP = "/apps/v2/notes"
HOST = "https://notes.example.com/"
_ENV = {"set": True, "stored_in": "app_registration"}
REGISTERED: dict[str, tuple[Any, dict[str, Any]]] = {
    "args text": ({"command": APP, "args": "serve"}, {"command": APP, "args": [], "env": {}}),
    "args number": ({"command": APP, "args": 8080}, {"command": APP, "args": [], "env": {}}),
    "args holds a number": (
        {"command": APP, "args": ["-p", 80, None, True, {"b": 1, "a": [2]}]},
        {},
    ),
    "args holds a number with a url": ({"url": HOST, "args": [80]}, {}),
    "env list": ({"command": APP, "env": ["A"]}, {"command": APP, "args": [], "env": {}}),
    "env number": (
        {"command": APP, "env": {"PORT": 0}},
        {"command": APP, "args": [], "env": {"PORT": _ENV}},
    ),
    "headers list": ({"url": HOST, "headers": ["A"]}, {"url": HOST, "headers": {}}),
    "headers number": ({"url": HOST, "headers": {"N": 1}}, {"url": HOST, "headers": {"N": _ENV}}),
    "command number": ({"command": 7, "args": ["x"]}, {}),
    "command list": ({"command": [APP]}, {}),
    "command empty": ({"command": ""}, {}),
    "url number": ({"url": 7}, {}),
    "command number with a url": ({"command": 7, "url": HOST}, {"url": HOST, "headers": {}}),
    "type number": ({"command": APP, "type": 5}, {"command": APP, "args": [], "env": {}}),
    "nothing": ({}, {}),
    "good": ({"command": APP, "args": ["a"]}, {"command": APP, "args": ["a"], "env": {}}),
}
LAUNCH = {"command", "args", "env", "url", "headers"}


@pytest.fixture
def register(bot, monkeypatch):
    """Register *entry* as an enabled app's server that the Bot has, beside its own server."""
    from kiro_crew import agent
    from kiro_crew.apps import bridges

    def put(entry: Any) -> str:
        name = "notes:main"
        monkeypatch.setattr(agent, "_app_owned_mcp_keys", lambda: {name: True})
        monkeypatch.setattr(bridges, "registered_app_mcp_servers", lambda **_kw: {name: entry})
        bot.store(tools=[], mcpServers={name: {"command": "/apps/v1/notes"}, "tickets": COMMAND})
        return name

    return put


@pytest.mark.parametrize("case", list(REGISTERED))
def test_a_bad_registration_reads_as_what_starts_and_spares_the_other_rows(
    bot, register, case
) -> None:
    """The same registration goes to the launch and to the read, and both say the same.

    The one exception is an argument that is not text: the launch starts it as its JSON
    text, and the read shows no launch line.
    """
    from kiro_crew.acp.session_mcp import acp_server_element
    from kiro_crew.mate_worker import _use_registered_app_launch_lines

    entry, shown = REGISTERED[case]
    name = register(entry)
    status, listed = bot.send("GET")
    assert status == 200, listed
    rows = {row["name"]: row for row in listed["data"]}
    assert set(rows) == {name, "tickets"}
    assert rows["tickets"]["command"] == COMMAND["command"]
    assert {k: v for k, v in rows[name].items() if k in LAUNCH} == shown
    assert bot.send("GET", ONE, server=name)[1] == rows[name]
    assert bot.send("HEAD", ONE, server=name)[0] == bot.send("HEAD")[0] == 200

    spec = bot.file()
    assert _use_registered_app_launch_lines({}, spec)
    if case.startswith("args holds a number"):
        return
    started = acp_server_element(name, spec["mcpServers"][name]) or {}
    for key in ("command", "args", "url"):
        assert started.get(key) == shown.get(key), key
    for key in ("env", "headers"):
        assert [pair["name"] for pair in started.get(key, [])] == list(shown.get(key, {})), key
        for pair in started.get(key, []):
            assert shown[key][pair["name"]]["set"] is bool(pair["value"])


@pytest.mark.parametrize(
    "entry",
    [
        {"command": APP, "args": [{"token": SECRET}], "env": {"T": SECRET}},
        {"command": APP, "args": [{"env": {"T": SECRET}}]},
        {"command": APP, "args": [f"--k={SECRET}", 5], "env": {"T": SECRET, "PORT": 1}},
        {"command": APP, "args": [SECRET], "env": {"T": SECRET}, "headers": 4},
        {"command": APP, "args": [SECRET], "oauth": {"clientSecret": SECRET}},
        {"url": HOST + SECRET, "headers": {"T": SECRET}, "env": 3},
        {"url": HOST + SECRET, "env": {"T": SECRET}},
        {"command": APP, "args": ['pa"ss', {"x": 'pa"ss'}], "env": {"T": 'pa"ss'}},
        {"command": APP, "args": [918273], "env": {"PIN": 918273}},
        {"command": APP, "args": ["--pin=918273"], "env": {"PIN": 918273}},
        {"command": APP, "args": [{'pa"ss': 1}], "env": {"T": 'pa"ss'}},
        {"url": f"{HOST}{SECRET}/mcp", "args": ["--token", SECRET]},
        {"command": f"{APP}/{SECRET}", "args": ["--token", SECRET]},
    ],
)
def test_a_bad_registrations_values_stay_masked(bot, register, caplog, entry) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    name = register(entry)
    for path in (BASE, ONE):
        status, served = bot.send("GET", path, server=name)
        assert status == 200, served
        for secret in (SECRET, 'pa"ss', 'pa\\"ss', "918273"):
            assert secret not in json.dumps(served, ensure_ascii=False) + caplog.text
            assert json.dumps(secret)[1:-1] not in json.dumps(served) + caplog.text


def test_an_argument_nested_too_deep_to_mask_shows_no_launch_line(bot, register) -> None:
    name = register({"command": APP, "args": [_nested()]})
    status, served = bot.send("GET")
    assert status == 200, served
    rows = {row["name"]: row for row in served["data"]}
    assert not LAUNCH & set(rows[name])
    assert rows["tickets"]["command"] == COMMAND["command"]


@pytest.mark.parametrize("field", ["env", "headers", "oauth", "args", "type", "extra"])
def test_a_deep_value_in_a_registration_spares_the_other_rows(bot, register, field) -> None:
    register({"command": APP, field: {"clientSecret": _nested()}})
    status, served = bot.send("GET")
    assert status == 200, served
    assert {row["name"]: row for row in served["data"]}["tickets"]["command"] == COMMAND["command"]


@pytest.mark.parametrize("state", [False, None], ids=["disabled", "not allowed or removed"])
def test_an_app_that_is_not_enabled_reads_as_the_files_own_line(
    bot, register, monkeypatch, state
) -> None:
    from kiro_crew import agent

    name = register({"command": APP, "args": 5, "env": {"A": 1}})
    monkeypatch.setattr(
        agent, "_app_owned_mcp_keys", lambda: {} if state is None else {name: state}
    )
    _, served = bot.send("GET", ONE, server=name)
    assert (served["command"], served["args"], served["env"]) == ("/apps/v1/notes", [], {})


# ── the published contract ───────────────────────────────────────────────────


def _published() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    return json.loads(
        (root / "packages/crew-sdk/spec/crew-api.openapi.json").read_text(encoding="utf-8")
    )


def _deref(spec: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        section, name = node["$ref"].removeprefix("#/components/").split("/", 1)
        node = spec["components"][section][name]
    return node


@pytest.mark.parametrize("path", [BASE, ONE], ids=["list", "read"])
def test_each_error_table_names_the_codes_the_route_answers(path) -> None:
    spec = _published()
    responses = spec["paths"][path]["get"]["responses"]
    said = {
        status: set(_deref(spec, responses[status])["content"]["application/json"]["examples"])
        for status in ("404", "409", "503")
    }
    own = {
        "409": {code for want, code in FAULT_STATUS.values() if want == 409},
        "503": {code for want, code in FAULT_STATUS.values() if want == 503},
    }
    assert said["404"] == {"not_found"}
    assert said["409"] == own["409"] | {"ambiguous_slug"}  # from the slug lookup
    # From the gates every Owner route sits behind.
    assert said["503"] == own["503"] | {
        "instance_unavailable",
        "prune_in_progress",
    }


def test_where_a_value_is_kept_is_an_open_string() -> None:
    """A later server may name another place, which no closed enum could decode."""
    schema = _published()["components"]["schemas"]["OwnerBotMcpServer"]["properties"]
    for field in ("env", "headers"):
        kept = schema[field]["additionalProperties"]["properties"]["stored_in"]
        assert kept["type"] == "string" and "enum" not in kept
        assert {"vault", "agent_file", "app_registration"} <= set(kept["examples"])
