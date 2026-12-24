"""Who may read ``/api/memory/kiro``, when the source exists, and what reaches the engine.

The caller gates run first: a teammate or a relayed caller gets the same refusal
whatever the source gates would answer, and nothing is read about the switch, the
sign-in or the engine. Then the source gates, each of which answers
``{"available": false}`` with no engine call. Only the read methods ever reach the
engine, and every answer passes the memory redactor.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from member_memory_helpers import make_request

from kiro_crew.dashboard import kiro_memory_engine as engine
from kiro_crew.dashboard.handlers import memory_kiro as handlers
from kiro_crew.shared_crew.contracts import Provenance
from kiro_crew.testing.synthetic_credentials import github_classic

#: The real sharing gate, kept before the fixtures stub it.
REAL_REACHABLE = __import__("kiro_crew.acp.kas_memory", fromlist=["x"]).crew_reachable_by_others

ROUTES = [
    (handlers.api_memory_kiro_list, "/api/memory/kiro", None),
    (handlers.api_memory_kiro_item, "/api/memory/kiro/items/m1", {"id": "m1"}),
    (handlers.api_memory_kiro_sync, "/api/memory/kiro/sync", None),
]


class Recorder:
    """Stands in for the engine: records every read it is asked for."""

    def __init__(self, answer: Any = None, borrowed: bool = True) -> None:
        self.answer = {"memories": [], "total": 0} if answer is None else answer
        self.borrowed = borrowed
        self.borrows = 0
        self.sent: list[tuple[str, dict]] = []

    async def borrow(self, _sessions: Any) -> Any:
        self.borrows += 1
        return (
            engine.Borrowed(runtime=object(), source=engine.SOURCE_CHAT) if self.borrowed else None
        )

    async def send(self, _borrowed: Any, method: str, params: dict) -> Any:
        assert method in engine.READ_METHODS
        self.sent.append((method, params))
        return self.answer


@pytest.fixture
def state():
    return SimpleNamespace(owner_id="owner", sessions=SimpleNamespace())


@pytest.fixture(autouse=True)
def local_operator(_floor_monkeypatch):
    """The owner's own browser at this machine: what the auth middleware names it."""
    relayed(_floor_monkeypatch, Provenance.LOCAL_OPERATOR)


@pytest.fixture
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(handlers.engine, "borrow", rec.borrow)
    monkeypatch.setattr(handlers.engine, "send", rec.send)
    return rec


@pytest.fixture
def gates(monkeypatch):
    """The source gates, each settable; all open by default."""
    from kiro_crew.acp import kas_memory, kas_route
    from kiro_crew.config import loader

    values = {"switch": True, "shared": False, "lapsed": False, "reads": 0}

    class Cfg:
        @staticmethod
        def load():
            values["reads"] += 1
            return SimpleNamespace(agent=SimpleNamespace(orchestrator_memory=values["switch"]))

    monkeypatch.setattr(loader, "KiroCrewConfig", Cfg)
    monkeypatch.setattr(kas_memory, "crew_reachable_by_others", lambda: values["shared"])
    monkeypatch.setattr(kas_route, "crew_sign_in_lapsed", lambda **_kw: values["lapsed"])
    return values


def owner_request(state, path, match_info=None, query=None):
    return make_request(state, path, owner=True, session="", match_info=match_info, query=query)


def relayed(monkeypatch, provenance=Provenance.KIRO_RELAY):
    from kiro_crew.shared_crew import decisions

    monkeypatch.setattr(
        decisions, "request_principal", lambda _r: SimpleNamespace(provenance=provenance)
    )


async def body_of(handler, request):
    response = await handler(request)
    return response.status, json.loads(response.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("handler, path, match", ROUTES)
async def test_the_owner_reads_through_the_engine(
    state, recorder, gates, handler, path, match
) -> None:
    status, body = await body_of(handler, owner_request(state, path, match))
    assert status == 200 and body["available"] is True
    assert len(recorder.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("handler, path, match", ROUTES)
@pytest.mark.parametrize("closed", [None, "switch", "shared", "lapsed", "no_engine"])
@pytest.mark.parametrize(
    "caller",
    [
        "teammate",
        "relayed",
        "fronted",
        "tailnet",
        "unnamed",
        "app",
        "internal",
        "internal-with-owner",
        "nobody",
    ],
)
async def test_a_caller_who_is_not_the_owner_here_learns_nothing(
    monkeypatch, state, recorder, gates, handler, path, match, closed, caller
) -> None:
    """The same refusal whatever the source gates would answer, and no gate is read."""
    if closed == "switch":
        gates["switch"] = False
    elif closed == "shared":
        gates["shared"] = True
    elif closed == "lapsed":
        gates["lapsed"] = True
    elif closed == "no_engine":
        recorder.borrowed = False
    if caller == "teammate":
        request = make_request(
            state, path, owner=True, owner_subject="U_TEAMMATE", session="", match_info=match
        )
    elif caller in ("relayed", "fronted", "tailnet", "unnamed"):
        provenance = {
            "relayed": Provenance.KIRO_RELAY,
            "fronted": Provenance.TRUSTED_FRONT,
            "tailnet": Provenance.TAILSCALE_SERVE,
            "unnamed": Provenance.NONE,
        }[caller]
        relayed(monkeypatch, provenance)
        request = owner_request(state, path, match)
    elif caller == "app":
        request = make_request(state, path, session="", match_info=match)
        request["user"] = "owner"
        request["app"] = "some-app"
    elif caller == "internal":
        request = make_request(state, path, internal=True, match_info=match)
    elif caller == "internal-with-owner":
        # The owner's claims AND the internal secret: still never an agent's way in.
        request = owner_request(state, path, match)
        request["internal_auth"] = True
    else:
        request = make_request(state, path, session="", match_info=match)
    with pytest.raises((handlers.web.HTTPForbidden, handlers.web.HTTPUnauthorized)) as refused:
        await handler(request)
    assert json.loads(refused.value.text)["code"] in ("owner_only", "stale_session_reauth")
    assert gates["reads"] == 0 and recorder.borrows == 0 and recorder.sent == []


@pytest.mark.asyncio
async def test_a_refused_caller_writes_no_audit_row_of_its_own(
    monkeypatch, state, recorder, gates
) -> None:
    """The denial middleware audits the refusal once; the handler never reaches the SEL."""
    from kiro_crew import sel as sel_module

    opened: list[str] = []

    def recording_sel():
        opened.append("sel")
        return SimpleNamespace(log_api_access=lambda **k: opened.append("row"))

    monkeypatch.setattr(sel_module, "sel", recording_sel)
    request = make_request(
        state, "/api/memory/kiro", owner=True, owner_subject="U_TEAMMATE", session=""
    )
    with pytest.raises((handlers.web.HTTPForbidden, handlers.web.HTTPUnauthorized)):
        await handlers.api_memory_kiro_list(request)
    assert opened == [] and recorder.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("handler, path, match", ROUTES)
@pytest.mark.parametrize(
    "closed, reason",
    [
        ("switch", "switch_off"),
        ("shared", "shared"),
        ("lapsed", "signed_out"),
        ("no_engine", "no_engine"),
    ],
)
async def test_a_closed_source_gate_answers_unavailable_and_sends_nothing(
    state, recorder, gates, handler, path, match, closed, reason
) -> None:
    if closed == "switch":
        gates["switch"] = False
    elif closed == "shared":
        gates["shared"] = True
    elif closed == "lapsed":
        gates["lapsed"] = True
    else:
        recorder.borrowed = False
    status, body = await body_of(handler, owner_request(state, path, match))
    assert status == 200 and body == {"available": False, "reason": reason}
    assert recorder.sent == []
    if closed != "no_engine":
        assert recorder.borrows == 0


@pytest.mark.asyncio
async def test_an_unreadable_config_counts_as_switch_off(
    monkeypatch, state, recorder, gates
) -> None:
    from kiro_crew.config import loader

    class Broken:
        @staticmethod
        def load():
            raise OSError("unreadable")

    monkeypatch.setattr(loader, "KiroCrewConfig", Broken)
    status, body = await body_of(
        handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro")
    )
    assert body == {"available": False, "reason": "switch_off"} and recorder.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("handler, path, match", ROUTES)
async def test_the_owner_away_from_this_machine_is_not_told_to_sign_in_again(
    monkeypatch, state, recorder, gates, handler, path, match
) -> None:
    """A verified owner who is not local gets a 403, never the stale-session 401."""
    from kiro_crew.dashboard.handlers import source_providers

    def stale(_request):
        return handlers.web.json_response({"code": "stale_session_reauth"}, status=401)

    monkeypatch.setattr(source_providers, "stale_owner_session_response", stale)
    relayed(monkeypatch, Provenance.KIRO_RELAY)
    with pytest.raises(handlers.web.HTTPForbidden) as refused:
        await handler(owner_request(state, path, match))
    assert json.loads(refused.value.text)["code"] == "owner_only"
    assert recorder.sent == []


@pytest.mark.asyncio
async def test_an_unreadable_principal_counts_as_relayed(
    monkeypatch, state, recorder, gates
) -> None:
    from kiro_crew.shared_crew import decisions

    def broken(_request):
        raise RuntimeError("no principal")

    monkeypatch.setattr(decisions, "request_principal", broken)
    with pytest.raises(handlers.web.HTTPForbidden):
        await handlers.api_memory_kiro_list(owner_request(state, "/api/memory/kiro"))
    assert recorder.sent == []


@pytest.mark.asyncio
async def test_an_unreadable_sign_in_does_not_open_the_source(
    monkeypatch, state, recorder, gates
) -> None:
    from kiro_crew.acp import kas_route

    def broken(**_kw):
        raise OSError("vault unreadable")

    monkeypatch.setattr(kas_route, "crew_sign_in_lapsed", broken)
    status, body = await body_of(
        handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro")
    )
    assert body == {"available": False, "reason": "signed_out"} and recorder.sent == []


@pytest.mark.asyncio
async def test_no_engine_field_replaces_the_available_flag(state, recorder, gates) -> None:
    recorder.answer = {"available": False, "state": "synced", "pending": 0}
    _, body = await body_of(
        handlers.api_memory_kiro_sync, owner_request(state, "/api/memory/kiro/sync")
    )
    assert body["available"] is True and body["state"] == "synced"


@pytest.mark.asyncio
async def test_list_filters_reach_the_engine_as_its_own_params(state, recorder, gates) -> None:
    query = {
        "q": " kc ",
        "limit": "20",
        "type": "SEMANTIC",
        "scope": "Global",
        "sort": "updatedAt",
        "order": "asc",
        "cursor": "eyJpZCI6Im0xIn0",
        "token": "t",
    }
    await body_of(
        handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro", query=query)
    )
    assert recorder.sent == [
        (
            "_kiro/memory/list",
            {
                "query": "kc",
                "limit": 20,
                "memoryTypes": ["SEMANTIC"],
                "scopes": ["Global"],
                "sort": "updatedAt",
                "sortDirection": "asc",
                "cursor": "eyJpZCI6Im0xIn0",
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        {"q": "x" * 201},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "ten"},
        {"type": "LESSON"},
        {"sort": "accessCount"},
        {"order": "up"},
        {"cursor": "c" * 4097},
        {"extra": "1"},
    ],
    ids=[
        "long-query",
        "limit-0",
        "limit-101",
        "limit-text",
        "bad-type",
        "bad-sort",
        "bad-order",
        "long-cursor",
        "unknown",
    ],
)
async def test_a_bad_list_filter_is_refused_before_the_engine(
    state, recorder, gates, query
) -> None:
    status, _body = await body_of(
        handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro", query=query)
    )
    assert status == 400 and recorder.sent == []


@pytest.mark.asyncio
async def test_an_overlong_id_is_refused_before_the_engine(state, recorder, gates) -> None:
    long_id = "m" * 4097
    status, _ = await body_of(
        handlers.api_memory_kiro_item,
        owner_request(state, f"/api/memory/kiro/items/{long_id}", {"id": long_id}),
    )
    assert status == 400 and recorder.sent == []


@pytest.mark.asyncio
async def test_an_engine_failure_answers_its_reason(monkeypatch, state, recorder, gates) -> None:
    async def failing(_borrowed, _method, _params):
        raise engine.EngineUnavailable("engine_timeout")

    monkeypatch.setattr(handlers.engine, "send", failing)
    status, body = await body_of(
        handlers.api_memory_kiro_sync, owner_request(state, "/api/memory/kiro/sync")
    )
    assert status == 200 and body == {"available": False, "reason": "engine_timeout"}


@pytest.mark.asyncio
async def test_a_secret_in_a_memory_and_in_a_scope_key_is_redacted(state, recorder, gates) -> None:
    secret = github_classic()
    recorder.answer = {
        "memories": [{"id": "m1", "title": "kc", "summary": f"token {secret}"}],
        "total": 1,
        "counts": {
            "byType": {"SEMANTIC": 1},
            "byScope": {"Global": 1, f"repo:github/{secret}/x": 1},
        },
    }
    _, body = await body_of(handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro"))
    assert secret not in json.dumps(body)
    assert body["counts"]["byScope"] == {"Global": 1}
    assert body["counts"]["byType"] == {"SEMANTIC": 1}


@pytest.mark.asyncio
async def test_a_scalar_count_and_a_scope_label_pass_and_a_secret_key_anywhere_is_dropped(
    state, recorder, gates
) -> None:
    secret = github_classic()
    recorder.answer = {
        "memories": [],
        "total": 0,
        "scopeLabel": "Global",
        "counts": {"total": 3, "byScope": {}},
        "extra": {secret: 1},
    }
    _, body = await body_of(handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro"))
    assert body["counts"]["total"] == 3 and body["scopeLabel"] == "Global"
    assert secret not in json.dumps(body) and body["extra"] == {}


def test_the_background_peek_never_starts_a_runtime() -> None:
    from kiro_crew.session_background import BackgroundSessionRuntime

    alive = SimpleNamespace(is_alive=lambda: True)
    dead = SimpleNamespace(is_alive=lambda: False)
    peek = BackgroundSessionRuntime.peek_runtime
    assert peek(SimpleNamespace(state=SimpleNamespace(runtime=alive))) is alive
    assert peek(SimpleNamespace(state=SimpleNamespace(runtime=dead))) is None
    assert peek(SimpleNamespace(state=SimpleNamespace(runtime=None))) is None


def test_the_route_modules_never_reach_a_start_path() -> None:
    """No code path in these modules can start an engine process."""
    import inspect

    for module in (handlers, engine):
        source = inspect.getsource(module)
        for start in (
            "get_bg_session",
            "_ensure_background",
            "get_or_create",
            ".spawn(",
            "start_pool",
        ):
            assert start not in source, (module.__name__, start)


@pytest.mark.parametrize(
    "method, path, owner_only",
    [
        ("GET", "/api/memory/kiro", True),
        ("GET", "/api/memory/kiro/sync", True),
        ("GET", "/api/memory/kiro/items/m1", True),
        ("DELETE", "/api/memory/kiro/items/m1", True),
        ("GET", "/api/memory/kirocrew", False),
        ("GET", "/api/memory/records", False),
    ],
)
def test_the_kiro_memory_routes_are_the_machine_owners_in_the_teammate_table(
    method, path, owner_only
) -> None:
    from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates

    assert is_owner_only_for_teammates(SimpleNamespace(path=path, method=method)) is owner_only


@pytest.mark.asyncio
async def test_an_unreadable_sharing_state_answers_shared(
    monkeypatch, state, recorder, gates
) -> None:
    from kiro_crew.acp import kas_memory

    def broken():
        raise OSError("sharing state unreadable")

    monkeypatch.setattr(kas_memory, "crew_reachable_by_others", broken)
    status, body = await body_of(
        handlers.api_memory_kiro_list, owner_request(state, "/api/memory/kiro")
    )
    assert (
        status == 200 and body == {"available": False, "reason": "shared"} and recorder.sent == []
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("handler, path, match", ROUTES)
@pytest.mark.parametrize(
    "reach",
    [
        "private",
        "tailscale_unreadable",
        "team_relay",
        "relay_not_bound_yet",
        "relay_not_bound_personal_sign_in",
    ],
)
async def test_a_relay_team_or_unreadable_tailnet_allowlist_answers_shared(
    monkeypatch, state, recorder, gates, handler, path, match, reach
) -> None:
    """The real sharing gate: a team relay binding or an unreadable tailnet
    allowlist reads as shared before any teammate is seen; a private Crew does not."""

    from kiro_crew.acp import kas_memory
    from kiro_crew.dashboard.kiro_relay.caller import CrewKind

    monkeypatch.setattr(kas_memory, "crew_reachable_by_others", REAL_REACHABLE)
    if reach == "tailscale_unreadable":
        monkeypatch.setattr(
            "kiro_crew.shared_crew.access.tailnet_identity_config_unreadable", lambda: True
        )
    elif reach in ("team_relay", "relay_not_bound_yet", "relay_not_bound_personal_sign_in"):
        personal = reach == "relay_not_bound_personal_sign_in"
        binding = SimpleNamespace(crew_kind=CrewKind.TEAM) if reach == "team_relay" else None
        ingress = SimpleNamespace(enabled=True, binding=binding, team_capable=not personal)
        monkeypatch.setattr("kiro_crew.dashboard.kiro_relay.ingress._published_ingress", ingress)
    status, body = await body_of(handler, owner_request(state, path, match))
    if reach in ("private", "relay_not_bound_personal_sign_in"):
        assert status == 200 and body["available"] is True and len(recorder.sent) == 1
    else:
        assert (status, body) == (200, {"available": False, "reason": "shared"})
        assert recorder.sent == [] and recorder.borrows == 0
