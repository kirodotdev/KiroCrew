"""``POST /v1/crew/github/commands/{command_id}``: the gateway runs an approved ``gh``
command for an installed App, and for no other caller.

Two layers, as in ``test_crew_api_artifacts``. Token auth is driven with credentials a
real local authorization issued (an installed App's grant and a local one), to show
which reach the handler. The handler is then called with what token auth published.
``gh`` itself is a recorder: no test here starts a process or reaches GitHub.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from urllib.parse import quote

import pytest
import test_crew_api_app_credential as kit
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from aiohttp.web_urldispatcher import UrlMappingMatchInfo
from token_auth_helpers import clear_nonces  # noqa: F401 -- autouse fixture

from kiro_crew import edition_locks, github_runner
from kiro_crew.apps import (
    crew_api_grant,
    github_cli_sdk,
    host_exec_grants,
    manager,
    protected_app_state,
)
from kiro_crew.apps.manifest_sections import Permissions
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_github_commands as gh_route
from kiro_crew.dashboard import crew_api_owner
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_installed as installed
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.testing.synthetic_credentials import github_classic

audit, clock, store = kit.audit, kit.clock, kit.store

OWNER = "U_HOST_OWNER"
APP_A, APP_B = "issue-bot", "other-bot"
INSTALL = "i" * 64
USER = "GET user"
OPEN_PULL = "POST repos/{owner}/{repo}/pulls"
REVIEW = "POST repos/{owner}/{repo}/pulls/{number}/requested_reviewers"
SECRET = github_classic()
REAL_PREVIEW_ON = edition_locks.preview_on

pytestmark = pytest.mark.asyncio


@pytest.fixture
def world(monkeypatch) -> SimpleNamespace:
    """Two installed Apps, the preview, their manifests and approvals, and a recording gh."""
    from kiro_crew.apps import manager

    w = SimpleNamespace(
        preview=True,
        enabled={APP_A, APP_B},
        manifests={
            APP_A: {"crewApi": ["github:run"], "githubCli": [USER, OPEN_PULL, "branches bot/*"]},
            APP_B: {"crewApi": ["github:run"], "githubCli": [USER, "GET repos/{owner}/{repo}"]},
        },
        # (app, family) -> approved entries; missing means everything declared.
        approved={},
        grants_unreadable=False,
        calls=[],
        rows=Mock(spec=["log_api_access"]),
        answer=subprocess.CompletedProcess([], 0, stdout='{"login":"me"}', stderr=""),
    )
    monkeypatch.setattr(
        edition_locks,
        "preview_on",
        lambda name, cfg=None: (
            w.preview if name == crew_api_grant.PREVIEW_NAME else REAL_PREVIEW_ON(name, cfg)
        ),
    )
    monkeypatch.setattr(crew_api_grant, "install_of", lambda name: INSTALL)
    monkeypatch.setattr(crew_api_grant, "_tree_may_exist", lambda name: name in w.manifests)

    def _manifest(name):
        raw = w.manifests.get(name)
        return None if raw is None else SimpleNamespace(permissions=Permissions.from_dict(raw))

    def _staged(name, family, read):
        return w.approved.get((name, family), read())

    def _grants_text(name):
        if w.grants_unreadable:
            raise OSError("unreadable")
        return None

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(manager, "staged_app_grants", _staged)
    monkeypatch.setattr(manager, "_known_app_grants", _staged)
    monkeypatch.setattr(protected_app_state, "read_grants_text", _grants_text)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name in w.enabled)
    from kiro_crew.dashboard.source_providers import hosts

    monkeypatch.setattr(hosts, "github_hosts_blocking", lambda: [])
    monkeypatch.setattr(github_runner, "resolve_gh", lambda **kw: "/opt/gh/bin/gh")

    def _run_gh(argv, **kw):
        w.calls.append((list(argv), kw))
        return w.answer

    monkeypatch.setattr(github_runner, "run_gh", _run_gh)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: w.rows)
    monkeypatch.setattr(installed, "sel", lambda: Mock(spec=["log_api_access"]))
    return w


def _installed_token(store, app: str) -> str:
    scopes = crew_api_grant._approved_now(app)
    assert scopes is not None
    installed.turn_on(
        store, app, installed.InstalledTerms(app, scopes[0], INSTALL), caller="app_enable"
    )
    return installed.access_token(store, app, kit.ISSUER)["access_token"]


def _path(command_id: str) -> str:
    return "/v1/crew/github/commands/" + quote(command_id, safe="")


def _request(command_id: str, body: Any, token: str = "", length: int | None = None):
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER, _slots={})
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {"Content-Length": str(len(data) if length is None else length)}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = make_mocked_request(
        "POST",
        _path(command_id),
        headers=headers,
        app=app,
        transport=Mock(
            get_extra_info=lambda name, default=None: (
                ("127.0.0.1", 5476) if name in ("peername", "sockname") else default
            )
        ),
    )
    route = app.router.add_post(gh_route.ROUTE_PATTERN, gh_route.api_github_command)
    request._match_info = UrlMappingMatchInfo({"command_id": command_id}, route)
    request._match_info.add_app(app)
    request._read_bytes = data
    request["app"] = ""
    request["user"] = OWNER
    return request


def _as_app(request, store, token: str):
    credential = store.verify(token)
    assert credential is not None
    request["user"] = f"app:{credential.grant_id}"
    request["app"] = f"local-grant:{credential.grant_id}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = credential
    return request


async def _call(request) -> tuple[int, Any]:
    response = await gh_route.api_github_command(request)
    assert response.headers["Crew-API-Version"] == "1.0"
    return response.status, json.loads(response.body)


async def _app_runs(store, app: str, command_id: str, body: Any) -> tuple[int, Any]:
    token = _installed_token(store, app)
    return await _call(_as_app(_request(command_id, body, token), store, token))


# ── who reaches it ────────────────────────────────────────────────────────────


async def test_an_installed_app_runs_an_approved_command_and_gets_redacted_output(
    store, world
) -> None:
    world.answer = subprocess.CompletedProcess([], 0, stdout=f"token {SECRET}", stderr="")
    status, body = await _app_runs(store, APP_A, USER, {"args": ["api", "user", "--jq", ".login"]})
    assert status == 200, body
    assert (body["object"], body["command_id"], body["exit_code"]) == (
        "crew.github.command_result",
        USER,
        0,
    )
    assert SECRET not in body["stdout"] and body["truncated"] is False and body["error"] is None
    ((argv, kw),) = world.calls
    assert argv == ["/opt/gh/bin/gh", "api", "user", "--jq", ".login"]
    assert (kw["audit_caller"], kw["audit_source"]) == (f"app:{APP_A}", "crew_api")
    # No row carries an argument, the input or the output.
    for call in world.rows.log_api_access.call_args_list:
        assert ".login" not in json.dumps(call.kwargs, default=str)


async def test_the_token_auth_admits_an_installed_grant_and_refuses_a_local_one(
    store, clock, world
) -> None:
    good = _installed_token(store, APP_A)
    resp, _, ran = await kit._send(path=_path(USER), method="POST", headers=kit._bearer(good))
    assert (resp.status, ran) == (200, True)
    # A local grant cannot even ask for the scope or the entitlement: the owner is never asked.
    for ask in ({"scope": "github:run"}, {"scope": "github:run", "entitlements": "github.run"}):
        kind, location = store.authorize(
            {
                "response_type": "code",
                "client_id": APP_A,
                "client_name": "Imitator",
                "redirect_uri": kit.REDIRECT,
                "state": "xyz",
                "code_challenge": kit.CHALLENGE,
                "code_challenge_method": "S256",
                **ask,
            }
        )
        assert (kind, "error=invalid_scope" in location) == ("redirect", True)
    assert store.pending() == []
    local = kit._grant(store, clock, client_id=APP_A, scope="responses:write")["access_token"]
    resp, _, ran = await kit._send(path=_path(USER), method="POST", headers=kit._bearer(local))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "entitlement_required")


async def test_a_local_token_that_claims_the_scope_and_entitlement_gets_neither(
    store, clock, world
) -> None:
    tokens = kit._grant(store, clock, client_id=APP_A, scope="responses:write")
    forged = kit._resigned(
        store, tokens["access_token"], scope="github:run responses:write", ent=["github.run"]
    )
    credential = store.verify(forged)
    assert credential is not None
    assert (credential.kind, credential.app) == (la.KIND_LOCAL, "")
    assert "github:run" not in credential.scopes and "github.run" not in credential.entitlements
    resp, _, ran = await kit._send(path=_path(USER), method="POST", headers=kit._bearer(forged))
    assert (resp.status, ran) == (403, False)
    # Even handed straight to the handler, a credential that is not an installed App's is refused.
    request = _as_app(_request(USER, {"args": ["api", "user"]}, forged), store, forged)
    request[CREDENTIAL_KEY] = la.LocalCredential(
        client_id=APP_A,
        grant_id=credential.grant_id,
        scopes=frozenset({"github:run"}),
        namespace=credential.namespace,
        entitlements=frozenset({"github.run"}),
    )
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.calls) == (403, "entitlement_required", [])


def test_local_authorization_offers_neither_the_scope_nor_the_entitlement() -> None:
    for name in crew_api_grant.INSTALLED_ONLY_SCOPES:
        assert name not in la.SCOPES and name not in la.ENTITLED_SCOPES
    for name in crew_api_grant.INSTALLED_ONLY_SCOPES.values():
        assert name not in la.ENTITLEMENTS and name not in la.ENTITLED_SCOPES.values()


async def test_the_owners_session_is_not_found(store, world) -> None:
    request = _request(USER, {"args": ["api", "user"]})
    request["is_dashboard_user"] = True
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.calls) == (404, "not_found", [])


async def test_with_the_preview_off_nothing_runs(store, clock, world) -> None:
    token = _installed_token(store, APP_A)
    world.preview = False
    with pytest.raises(installed.NoInstalledGrant):
        installed.access_token(store, APP_A, kit.ISSUER)
    resp, _, ran = await kit._send(path=_path(USER), method="POST", headers=kit._bearer(token))
    assert (resp.status, ran, kit._error(resp)["code"]) == (403, False, "grant_paused")
    request = _request(USER, {"args": ["api", "user"]})
    request["is_dashboard_user"] = True
    status, _ = await _call(request)
    assert (status, world.calls) == (404, [])


async def test_app_a_cannot_run_a_command_only_app_b_declared(store, world) -> None:
    status, body = await _app_runs(
        store, APP_A, "GET repos/{owner}/{repo}", {"args": ["api", "repos/o/r"]}
    )
    assert (status, body["error"]["code"], body["error"]["reason"]) == (
        403,
        "command_refused",
        "command_not_allowed",
    )
    assert world.calls == []


async def test_an_update_that_adds_github_run_grants_nothing_until_the_owner_approves(
    store, world
) -> None:
    world.manifests[APP_A]["crewApi"] = ["responses:write", "github:run"]
    world.approved[(APP_A, crew_api_grant.GRANT_FAMILY)] = ["responses:write"]
    token = _installed_token(store, APP_A)
    credential = store.verify(token)
    assert "github:run" not in credential.scopes and "github.run" not in credential.entitlements
    world.approved.pop((APP_A, crew_api_grant.GRANT_FAMILY))
    token = _installed_token(store, APP_A)
    credential = store.verify(token)
    assert "github:run" in credential.scopes and "github.run" in credential.entitlements
    # A record write that takes the scope away takes the entitlement with it.
    installed.narrow(store, APP_A, ["responses:write"], caller="app_lifecycle")
    (view,) = store.grants()
    assert (view["scopes"], view["entitlements"]) == (["responses:write"], [])


# ── what it answers ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "command_id",
    ["GET nothing", "GET%2Fuser", "GET user/", "GET ../user", "GET user\x00"],
)
async def test_an_id_the_catalog_does_not_hold_is_not_found(store, world, command_id) -> None:
    status, body = await _app_runs(store, APP_A, command_id, {"args": ["api", "user"]})
    assert (status, body["error"]["code"], world.calls) == (404, "not_found", [])


@pytest.mark.parametrize(
    "args",
    [
        ["api", "user", "--hostname=evil.example"],
        ["api", "user", "--jq", ".login; rm -rf /"],
        ["api", "user", "--", "x"],
        ["api", "repos/o/r"],
        ["api", "user\x00"],
        "api user",
    ],
)
async def test_arguments_that_are_not_the_commands_shape_are_refused(store, world, args) -> None:
    status, body = await _app_runs(store, APP_A, USER, {"args": args})
    assert (status, body["error"]["code"], world.calls) == (400, "invalid_request", [])


async def test_a_field_the_body_does_not_name_is_refused(store, world) -> None:
    status, body = await _app_runs(store, APP_A, USER, {"args": ["api", "user"], "env": {}})
    assert (status, body["error"]["code"], world.calls) == (400, "unsupported_parameter", [])


def _with(**fields: str) -> bytes:
    """A body of ``args: ["api", "user"]`` with each field's raw JSON text added."""
    return (
        '{"args":["api","user"]' + "".join(f',"{k}":{v}' for k, v in fields.items()) + "}"
    ).encode()


def _with_timeout(raw: str) -> bytes:
    """A body whose ``timeout_seconds`` is the raw JSON text *raw*."""
    return _with(**{"timeout_seconds": raw})


#: Each row: a raw body, and the field the 400's message names.
@pytest.mark.parametrize(
    ("raw", "named"),
    [
        pytest.param(b"[" * 100_000 + b"]" * 100_000, "the body", id="nested-too-deep"),
        pytest.param(_with_timeout("1" + "0" * 400), "timeout_seconds", id="huge-int"),
        pytest.param(_with_timeout("0"), "timeout_seconds", id="timeout-zero"),
        pytest.param(_with_timeout("-1"), "timeout_seconds", id="timeout-negative"),
        pytest.param(_with_timeout("NaN"), "timeout_seconds", id="timeout-nan"),
        pytest.param(_with_timeout("Infinity"), "timeout_seconds", id="timeout-inf"),
        pytest.param(_with_timeout("true"), "timeout_seconds", id="timeout-bool"),
        pytest.param(b'{"args":"api user"}', "args", id="args-not-a-list"),
        pytest.param(b'{"args":["api",1]}', "args", id="args-non-string"),
        pytest.param(b'{"args":[]}', "args", id="args-empty"),
        pytest.param(b'{"args":["api","user\\u0000"]}', "args", id="args-nul"),
        pytest.param(b'{"args":["api","\\ud800"]}', "args", id="args-lone-surrogate"),
        pytest.param(_with(input="5"), "input", id="input-not-a-string"),
        pytest.param(_with(input='"\\udfff"'), "input", id="input-lone-surrogate"),
        pytest.param(_with(host='"\\ud800"'), "host", id="host-lone-surrogate"),
        pytest.param(_with(host="5"), "host", id="host-not-a-string"),
        pytest.param(_with(host='"gith\\u00fcb.com"'), "host", id="host-not-ascii"),
        pytest.param(b'[{"args":["api","user"]}]', "the body", id="body-an-array"),
        pytest.param(b"", "the body", id="body-empty"),
        pytest.param(b'{"args":["\xff"]}', "the body", id="body-not-utf8"),
        pytest.param(_with(env="{}"), "env", id="unnamed-field"),
    ],
)
async def test_a_body_that_is_not_the_requests_shape_is_refused(
    store, world, raw: bytes, named: str
) -> None:
    token = _installed_token(store, APP_A)
    status, body = await _call(_as_app(_request(USER, raw, token), store, token))
    assert status < 500
    code = "unsupported_parameter" if named == "env" else "invalid_request"
    assert (status, body["error"]["code"], world.calls) == (400, code, [])
    # The body check refuses it, naming the field, before the SDK sees anything.
    assert body["error"]["message"].startswith(named), body
    # Like every other refusal here, it leaves a denial row.
    denied = [
        c.kwargs
        for c in world.rows.log_api_access.call_args_list
        if c.kwargs.get("outcome") == "denied"
    ]
    assert [(d["operation"], d["error"]) for d in denied] == [(gh_route.OPERATION, code)]


async def test_a_fractional_timeout_is_accepted(store, world) -> None:
    status, body = await _app_runs(
        store, APP_A, USER, {"args": ["api", "user"], "timeout_seconds": 0.5}
    )
    assert status == 200, body
    assert len(world.calls) == 1


async def test_a_branch_outside_the_prefix_is_refused(store, world) -> None:
    pull = json.dumps({"title": "t", "head": "feature/x", "base": "main"})
    status, body = await _app_runs(
        store,
        APP_A,
        OPEN_PULL,
        {"args": ["api", "--method", "POST", "repos/o/r/pulls", "--input", "-"], "input": pull},
    )
    assert (status, body["error"]["reason"], world.calls) == (403, "branch_not_owned", [])


@pytest.mark.parametrize(
    "change",
    [
        "owner-pause",
        "revoke",
        "expiry",
        "app-off",
        "preview-off",
        "folder-gone",
        "reinstalled",
        "scope-withdrawn",
        "entitlement-removed",
        "grant-missing",
    ],
)
async def test_a_change_during_the_body_read_matches_fresh_token_auth(
    store, clock, audit, world, monkeypatch, change
) -> None:
    world.manifests[APP_A]["crewApi"] = ["responses:write", "github:run"]
    token = _installed_token(store, APP_A)
    request = _as_app(_request(USER, {"args": ["api", "user"]}, token), store, token)
    grant_id = request[CREDENTIAL_KEY].grant_id
    read_body = gh_route._read_body
    verify = Mock(wraps=store.verify)
    monkeypatch.setattr(store, "verify", verify)

    async def changed_body(request):
        fields = await read_body(request)
        if change == "owner-pause":
            assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None
        elif change == "revoke":
            assert store.revoke_grant(grant_id, caller=OWNER)
        elif change == "expiry":
            clock.now += la.ACCESS_TTL_SECS + 1
        elif change == "app-off":
            world.enabled.remove(APP_A)
        elif change == "preview-off":
            world.preview = False
        elif change == "folder-gone":
            del world.manifests[APP_A]
        elif change == "reinstalled":
            monkeypatch.setattr(crew_api_grant, "install_of", lambda name: "j" * 64)
        elif change == "scope-withdrawn":
            world.manifests[APP_A]["crewApi"] = ["responses:write"]
        else:
            state = store._load()
            if change == "entitlement-removed":
                state["grants"][grant_id]["entitlements"] = []
            else:
                del state["grants"][grant_id]
            store._write(store._encode(state, clock()))
        return fields

    monkeypatch.setattr(gh_route, "_read_body", changed_body)
    status, body = await _call(request)
    # All decisions use one snapshot, including scope, entitlement and pause.
    assert verify.call_count == 1
    rows = [c.kwargs for c in audit.log_api_access.call_args_list]
    assert len([row for row in rows if row["outcome"] == "denied"]) == 1
    fresh, _, ran = await kit._send(path=_path(USER), method="POST", headers=kit._bearer(token))
    assert not ran
    assert (status, body["error"]["code"]) == (fresh.status, kit._error(fresh)["code"])
    assert world.calls == []


async def test_an_approval_record_that_cannot_be_read_refuses_and_changes_nothing(
    store, world
) -> None:
    token = _installed_token(store, APP_A)
    before = store._path.read_bytes()
    world.grants_unreadable = True
    resp, _, ran = await kit._send(path=_path(USER), method="POST", headers=kit._bearer(token))
    assert (resp.status, ran) == (403, False)
    assert store._path.read_bytes() == before and world.calls == []
    world.grants_unreadable = False
    status, _ = await _call(_as_app(_request(USER, {"args": ["api", "user"]}, token), store, token))
    assert status == 200


@pytest.mark.parametrize(
    "error, status, code",
    [
        (github_runner.SetupError("no gh"), 503, "instance_unavailable"),
        (subprocess.TimeoutExpired(["gh"], 1), 200, None),
    ],
)
async def test_what_is_answered_when_gh_does_not_finish(
    store, world, monkeypatch, error, status, code
) -> None:
    def _fail(argv, **kw):
        world.calls.append(argv)
        raise error

    monkeypatch.setattr(github_runner, "run_gh", _fail)
    got, body = await _app_runs(store, APP_A, USER, {"args": ["api", "user"]})
    assert got == status
    if code:
        assert body["error"]["code"] == code
    else:
        assert (body["exit_code"], body["error"]) == (None, "timeout")


async def test_gh_missing_is_instance_unavailable(store, world, monkeypatch) -> None:
    def _missing(**kw):
        raise github_runner.SetupError("no gh")

    monkeypatch.setattr(github_runner, "resolve_gh", _missing)
    status, body = await _app_runs(store, APP_A, USER, {"args": ["api", "user"]})
    assert (status, body["error"]["code"], world.calls) == (503, "instance_unavailable", [])


async def test_large_output_is_cut_after_redaction(store, world) -> None:
    pad = "x" * (gh_route.MAX_STREAM_BYTES - 10)
    world.answer = subprocess.CompletedProcess([], 1, stdout=pad + SECRET, stderr="no login")
    status, body = await _app_runs(store, APP_A, USER, {"args": ["api", "user"]})
    assert (status, body["exit_code"], body["truncated"]) == (200, 1, True)
    assert len(body["stdout"].encode()) <= gh_route.MAX_STREAM_BYTES
    assert SECRET not in body["stdout"] and body["stderr"] == "no login"


async def test_a_body_past_the_cap_is_too_large_before_it_is_read(store, world) -> None:
    token = _installed_token(store, APP_A)
    request = _as_app(_request(USER, {}, token, length=gh_route.BODY_MAX + 1), store, token)
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.calls) == (413, "payload_too_large", [])


@pytest.mark.parametrize(
    "change",
    ["owner-pause", "revoke", "scope-withdrawn", "command-withdrawn", "command-unreadable"],
)
async def test_a_change_while_the_command_runs_leaves_its_output_out(
    store, world, monkeypatch, change
) -> None:
    """The command ran, and the App is told so: a refusal would have it run it again."""
    world.manifests[APP_A]["crewApi"] = ["responses:write", "github:run"]
    token = _installed_token(store, APP_A)
    request = _as_app(_request(USER, {"args": ["api", "user"]}, token), store, token)
    grant_id = request[CREDENTIAL_KEY].grant_id

    def _run_then_changed(argv, **kw):
        world.calls.append((list(argv), kw))
        if change == "owner-pause":
            assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None
        elif change == "revoke":
            assert store.revoke_grant(grant_id, caller=OWNER)
        elif change == "command-withdrawn":
            # The scope stays: this command alone is taken away.
            world.manifests[APP_A]["githubCli"] = [OPEN_PULL]
        elif change == "command-unreadable":
            unreadable = Mock(side_effect=OSError("unreadable"))
            monkeypatch.setattr(github_cli_sdk.GithubCliSDK, "_refusal_since", unreadable)
        else:
            world.manifests[APP_A]["crewApi"] = ["responses:write"]
        return subprocess.CompletedProcess([], 0, stdout="printed", stderr="warned")

    monkeypatch.setattr(github_runner, "run_gh", _run_then_changed)
    status, body = await _call(request)
    assert (status, body["exit_code"], len(world.calls)) == (200, 0, 1), body
    assert (body["stdout"], body["stderr"], body["truncated"]) == ("", "", True)


async def test_why_a_command_was_refused_is_not_told_to_an_app_revoked_meanwhile(
    store, world, monkeypatch
) -> None:
    token = _installed_token(store, APP_A)
    foreign = "GET repos/{owner}/{repo}"  # App B's command
    request = _as_app(_request(foreign, {"args": ["api", "repos/o/r"]}, token), store, token)
    grant_id = request[CREDENTIAL_KEY].grant_id
    run = github_cli_sdk.GithubCliSDK.run

    def _refused_then_revoked(sdk: Any, *args: Any, **kwargs: Any) -> Any:
        result = run(sdk, *args, **kwargs)
        assert result.refused and store.revoke_grant(grant_id, caller=OWNER)
        return result

    monkeypatch.setattr(github_cli_sdk.GithubCliSDK, "run", _refused_then_revoked)
    status, body = await _call(request)
    assert (status, body["error"]["code"]) == (401, "token_revoked")
    assert "reason" not in body["error"]


#: What the owner takes away while a review request runs, and the refusal of the next one.
NARROWED = {
    "command-withdrawn": "command_not_approved",
    "undeclared": "command_not_allowed",
    "prefix-withdrawn": "branch_prefix_missing",
    "prefix-changed": "ownership_unverified",
    "host-unlisted": "host_not_allowed",
    "unreadable": "not_enabled",
}


def _narrow(world, monkeypatch, change: str) -> None:
    """The owner takes away one thing that App A's review requests need."""
    approved = (APP_A, github_cli_sdk.PERMISSION)
    if change == "command-withdrawn":
        world.approved[approved] = [USER, "branches bot/*"]
    elif change == "undeclared":
        world.manifests[APP_A]["githubCli"] = [USER]
    elif change == "prefix-withdrawn":
        world.approved[approved] = [USER, REVIEW]
    elif change == "prefix-changed":
        world.manifests[APP_A]["githubCli"] = [USER, REVIEW, "branches bot/docs/*"]
    elif change == "host-unlisted":
        from kiro_crew.dashboard.source_providers import hosts

        monkeypatch.setattr(hosts, "github_hosts_blocking", lambda: [])
    elif change == "unreadable":
        unreadable = Mock(side_effect=OSError("unreadable"))
        monkeypatch.setattr(github_cli_sdk.GithubCliSDK, "_refusal_since", unreadable)


def _asks_for_a_review(store, world, monkeypatch) -> web.Request:
    from kiro_crew.dashboard.source_providers import hosts

    monkeypatch.setattr(hosts, "github_hosts_blocking", lambda: ["ghe.example.com"])
    world.manifests[APP_A]["githubCli"] = [USER, REVIEW, "branches bot/*"]
    token = _installed_token(store, APP_A)
    args = ["api", "--method", "POST", "repos/o/r/pulls/7/requested_reviewers", "--input", "-"]
    body = {"args": args, "input": '{"reviewers":["ada"]}', "host": "ghe.example.com"}
    return _as_app(_request(REVIEW, body, token), store, token)


def _pull(head_ref: str) -> subprocess.CompletedProcess:
    found = {"head_ref": head_ref, "head_repo": "o/r", "base_repo": "o/r"}
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(found), stderr="")


@pytest.mark.parametrize(("change", "reason"), [("none", "branch_not_owned"), *NARROWED.items()])
async def test_what_the_gateway_read_is_not_told_once_the_command_is_taken_away(
    store, world, monkeypatch, change, reason
) -> None:
    """The gateway reads the pull request first, and by then the owner took something away."""
    request = _asks_for_a_review(store, world, monkeypatch)

    def _read_then_narrowed(argv, **kw):
        world.calls.append((list(argv), kw))
        _narrow(world, monkeypatch, change)
        return _pull("main")

    monkeypatch.setattr(github_runner, "run_gh", _read_then_narrowed)
    status, answer = await _call(request)
    assert (status, answer["error"]["code"]) == (403, "command_refused"), answer
    assert (answer["error"]["reason"], len(world.calls)) == (reason, 1)


@pytest.mark.parametrize("change", ["none", *NARROWED])
async def test_a_write_whose_approval_shrank_while_it_ran_leaves_its_output_out(
    store, world, monkeypatch, change
) -> None:
    request = _asks_for_a_review(store, world, monkeypatch)

    def _run_then_narrowed(argv, **kw):
        world.calls.append((list(argv), kw))
        if len(world.calls) == 1:
            return _pull("bot/fix")
        _narrow(world, monkeypatch, change)
        return subprocess.CompletedProcess([], 0, stdout="printed", stderr="warned")

    monkeypatch.setattr(github_runner, "run_gh", _run_then_narrowed)
    status, body = await _call(request)
    assert (status, body["exit_code"], len(world.calls)) == (200, 0, 2), body
    shown = ("printed", "warned", False) if change == "none" else ("", "", True)
    assert (body["stdout"], body["stderr"], body["truncated"]) == shown
    denied = [
        c.kwargs
        for c in world.rows.log_api_access.call_args_list
        if c.kwargs.get("outcome") == "denied"
    ]
    wanted = [] if change == "none" else [(gh_route.OPERATION, NARROWED[change])]
    assert [(d["operation"], d["error"]) for d in denied] == wanted


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("none", ""),
        ("revoke", "token_revoked"),
        ("owner-pause", "grant_paused"),
        ("scope-withdrawn", "insufficient_scope"),
        ("command-withdrawn", "command_refused"),
        ("prefix-changed", "command_refused"),
        ("host-unlisted", "command_refused"),
        ("unjudged", "command_refused"),
    ],
)
async def test_a_write_is_not_sent_once_access_went_during_the_ownership_read(
    store, world, monkeypatch, change, code
) -> None:
    """GitHub is slow to name the pull request, and by then the owner took something away."""
    world.manifests[APP_A]["crewApi"] = ["responses:write", "github:run"]
    request = _asks_for_a_review(store, world, monkeypatch)
    grant_id = request[CREDENTIAL_KEY].grant_id

    def _read_then_taken(argv, **kw):
        world.calls.append((list(argv), kw))
        if len(world.calls) > 1:
            return subprocess.CompletedProcess([], 0, stdout="printed", stderr="")
        if change == "revoke":
            assert store.revoke_grant(grant_id, caller=OWNER)
        elif change == "owner-pause":
            assert store.update(grant_id, pause=True, bots=None, caller=OWNER) is not None
        elif change == "scope-withdrawn":
            world.manifests[APP_A]["crewApi"] = ["responses:write"]
        elif change != "unjudged":
            _narrow(world, monkeypatch, change)
        return _pull("bot/fix")

    monkeypatch.setattr(github_runner, "run_gh", _read_then_taken)
    if change == "unjudged":
        monkeypatch.setattr(crew_api_auth, "credential_holds", Mock(side_effect=OSError("no")))
    status, body = await _call(request)
    if change == "none":
        assert (status, body["stdout"], len(world.calls)) == (200, "printed", 2)
    else:
        assert (body["error"]["code"], len(world.calls)) == (code, 1), body


@pytest.mark.parametrize(
    ("after", "sent"), [("as before", True), ("command gone", False), ("no end", False)]
)
async def test_an_update_of_the_app_during_the_ownership_read_is_waited_out(
    store, world, monkeypatch, after, sent
) -> None:
    """While its files are swapped the App reads as approved for nothing; nobody took
    anything away, so the write is judged by what holds once the update is done."""
    monkeypatch.setattr(backgrounds, "UNSETTLED_PAUSE_SECS", 0)
    request = _asks_for_a_review(store, world, monkeypatch)
    nothing = {(APP_A, family): [] for family in ("crewApi", github_cli_sdk.PERMISSION)}
    left: list[str] = []

    def _read_during_update(argv, **kw):
        world.calls.append((list(argv), kw))
        if len(world.calls) == 1:
            world.approved.update(nothing)
            left.extend(["asked"] * 5)
        return _pull("bot/fix")

    def _in_progress(name: str) -> bool:
        if not left or after == "no end":
            return bool(left)
        left.pop()
        if not left:
            world.approved.clear()
            if after == "command gone":
                _narrow(world, monkeypatch, "command-withdrawn")
        return True

    monkeypatch.setattr(github_runner, "run_gh", _read_during_update)
    monkeypatch.setattr(manager, "_update_in_progress", _in_progress)
    status, body = await _call(request)
    assert (status, len(world.calls)) == ((200, 2) if sent else (403, 1)), body


@pytest.mark.parametrize("own", [True, False], ids=["ran", "refused"])
async def test_an_update_of_the_app_after_the_last_route_check_hides_nothing(
    store, world, monkeypatch, own
) -> None:
    """The command's own end is told, its output or why it was refused: the update that
    swaps the App's files just then takes nothing away."""
    monkeypatch.setattr(backgrounds, "UNSETTLED_PAUSE_SECS", 0)
    request = _asks_for_a_review(store, world, monkeypatch)
    left: list[str] = []

    def _run(argv, **kw):
        world.calls.append((list(argv), kw))
        if len(world.calls) == 1:
            return _pull("bot/fix" if own else "main")
        return subprocess.CompletedProcess([], 0, stdout="printed", stderr="warned")

    judge = crew_api_auth.route_refusal_now

    async def _judged_then_updated(*args, **kw):
        denied = await judge(*args, **kw)
        for family in ("crewApi", github_cli_sdk.PERMISSION):
            world.approved[(APP_A, family)] = []
        left.extend(["asked"] * 3)
        return denied

    def _in_progress(name: str) -> bool:
        if not left:
            return False
        left.pop()
        if not left:
            world.approved.clear()
        return True

    monkeypatch.setattr(github_runner, "run_gh", _run)
    monkeypatch.setattr(crew_api_auth, "route_refusal_now", _judged_then_updated)
    monkeypatch.setattr(crew_api_owner, "route_refusal_now", _judged_then_updated)
    monkeypatch.setattr(manager, "_update_in_progress", _in_progress)
    status, body = await _call(request)
    if own:
        assert (status, body["stdout"], body["truncated"]) == (200, "printed", False), body
    else:
        assert (status, body["error"]["reason"]) == (403, "branch_not_owned"), body


async def test_the_preview_turned_off_after_token_auth_tells_a_local_app_nothing(
    store, clock, world
) -> None:
    """The early answers stand as they are: they say nothing of what the owner gave."""
    token = kit._grant(store, clock, client_id=APP_A, scope="responses:write")["access_token"]
    request = _as_app(_request(USER, {"args": ["api", "user"]}, token), store, token)
    world.preview = False
    status, body = await _call(request)
    assert (status, body["error"]["code"], world.calls) == (404, "not_found", [])
