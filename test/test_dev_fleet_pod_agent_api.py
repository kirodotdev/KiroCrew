"""The agent's pod lifecycle path: gateway routes, their guards, and the tools.

An agent session cannot reach the systemd user bus, so ``kirocrew pod up`` in one
of its shells fails with ``Permission denied``. These routes are the gateway doing
that part on the agent's behalf, and the ``pod_*`` tools Dev Fleet declares in its
manifest (``agent_tools.py``, served from the gateway through the ``agentTools``
seam) are how a session calls them. What is worth pinning is therefore not the pod mechanics --
``worktree_ops`` owns those and has its own tests -- but the seams that make the
detour safe and the answer usable:

* every route is admitted for the internal secret and nothing else,
* an app the operator never enabled is not callable,
* a refusal reaches the model as an ``Error:`` string rather than a fake handle,
* no answer carries a pod credential: a start names the pod's address, and the
  owner opens a signed-in pod from its Dev Fleet card.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from dev_fleet_host_fixtures import gateway_ctx_fixture  # noqa: F401 - fixture
from dev_fleet_pod_trust_helpers import _pod_trust_open  # noqa: F401 - fixture

from kiro_crew.apps.builtins.dev_fleet import agent_pod_api, agent_tools
from kiro_crew.apps.manifest import AppManifest

_POD_TOOLS = ("pod_up", "pod_restart", "pod_down", "pod_status", "pod_ls")
#: Every declared tool: lifecycle, API call and the provision run.
_ALL_POD_TOOLS = (
    *_POD_TOOLS,
    "pod_api",
    "pod_provision_start",
    "pod_provision_status",
)


def _declared() -> dict[str, dict[str, Any]]:
    """The pod tools as the shipped ``app.json`` declares them, by name."""
    root = Path(agent_pod_api.__file__).parent
    manifest = AppManifest.from_json_file(root / "app.json")
    assert manifest.agentTools.validate(manifest.name) == []
    return {t.name: t.descriptor() | {"_decl": t} for t in manifest.agentTools.tools}


# Route registration + admission

_EXPECTED_ROUTES = {
    ("POST", "/api/apps/dev-fleet/pod/up"),
    ("POST", "/api/apps/dev-fleet/pod/restart"),
    ("POST", "/api/apps/dev-fleet/pod/down"),
    ("GET", "/api/apps/dev-fleet/pod/status"),
    ("GET", "/api/apps/dev-fleet/pod/list"),
}


def test_register_routes_mounts_exactly_the_agent_surface() -> None:
    """A sixth route here would be one the strict-path table has not admitted."""
    app = web.Application()
    agent_pod_api.register_routes(app)
    mounted = {
        (r.method, r.resource.canonical)
        for r in app.router.routes()
        if r.method != "HEAD"  # aiohttp adds HEAD alongside every GET
    }
    assert mounted == _EXPECTED_ROUTES


def test_hook_routes_carry_every_pod_route() -> None:
    """The gateway mounts this app's in-gateway routes through ``backend.hooks.routes``.

    ``gateway_hooks.register_routes`` composes this module's agent-facing pod routes
    with the gateway-side cutover routes (``gateway_routes.py``), so what is pinned is
    that the hook hands the registry every pod route, under the app's namespace, and
    that the package carries no route hook of its own beside it.
    """
    import kiro_crew.apps.builtins.dev_fleet as pkg
    from kiro_crew.apps.builtins.dev_fleet import gateway_hooks

    mounted = {
        (r.method, "/api/apps/dev-fleet" + r.path) for r in gateway_hooks.register_routes(None)
    }
    assert _EXPECTED_ROUTES <= mounted, sorted(_EXPECTED_ROUTES - mounted)
    assert not hasattr(pkg, "register_routes")


def test_every_route_is_named_in_the_strict_internal_table() -> None:
    """An unlisted route 403s for the agent; a listed prefix admits its whole subtree.

    Both halves matter, so this asserts the paths are present AND that the bare
    ``/pod`` prefix is not -- Dev Fleet's neighbourhood includes worktree prune and
    the Make Live cutover, which must never inherit an internal-secret grant.
    """
    from kiro_crew.dashboard.server import (
        _MIXED_INTERNAL_API_PATHS,
        _STRICT_INTERNAL_API_PATHS,
    )

    for _method, path in _EXPECTED_ROUTES:
        assert path in _STRICT_INTERNAL_API_PATHS, path
    assert "/api/apps/dev-fleet/pod" not in _STRICT_INTERNAL_API_PATHS
    # Strict, not mixed: no browser calls these. The dashboard's pod buttons go
    # through the app-backend reverse proxy instead.
    assert not any(p.startswith("/api/apps/dev-fleet/pod") for p in _MIXED_INTERNAL_API_PATHS)


class _Req:
    """The request attributes the guards read."""

    def __init__(
        self,
        *,
        remote: str = "127.0.0.1",
        internal_auth: bool = True,
        body: Any = None,
        query: dict[str, str] | None = None,
        unix: bool = False,
    ) -> None:
        self.remote = remote
        self._data = {"internal_auth": internal_auth}
        self._body = body
        self.can_read_body = body is not None
        self.query = query or {}
        self.path = "/api/apps/dev-fleet/pod/up"
        self.transport = object() if unix else None

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    async def json(self) -> Any:
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


def _payload(response: web.Response) -> dict[str, Any]:
    return json.loads(response.body.decode())


@pytest.mark.asyncio
async def test_non_git_source_install_discovers_checkout_before_pod_op(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Agent routes must run the executor-backed discovery tiers before the op."""
    from kiro_crew.apps.builtins.dev_fleet import repository, runtime

    installed_source = tmp_path / "installed-source"
    (installed_source / "src" / "kiro_crew").mkdir(parents=True)
    (installed_source / "pyproject.toml").write_text("[project]\nname = 'kiro-crew'\n")
    assert not (installed_source / ".git").exists()

    checkout = tmp_path / "home" / "workplace" / "kirocrew"
    (checkout / ".git").mkdir(parents=True)
    (checkout / "src" / "kiro_crew").mkdir(parents=True)
    (checkout / "pyproject.toml").write_text("[project]\nname = 'kiro-crew'\n")

    monkeypatch.delenv("KIROCREW_DEVFLEET_REPO", raising=False)
    monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)
    monkeypatch.setattr(repository, "_own_source_checkout", lambda: str(installed_source))
    monkeypatch.setattr(repository, "_candidate_checkouts", lambda: [str(checkout)])
    monkeypatch.setattr(repository, "_configured_main_repo_checked", lambda failed=None: ("", True))
    monkeypatch.setattr(repository, "_resolve_primary_checkout", lambda path: path)
    monkeypatch.setattr(repository, "_repo_source_hint", lambda: "unused")
    monkeypatch.setattr(repository, "_DISCOVERY_DONE", False)
    monkeypatch.setattr(repository, "_DISCOVERY_LOCK", None)
    monkeypatch.setattr(repository, "MAIN_REPO", "")
    monkeypatch.setattr(repository, "MAIN_REPO_INFERRED", False)
    monkeypatch.setattr(repository, "_REPO_INVALID_MSG", None)
    monkeypatch.setattr(repository, "_LATCHED_CONFIGURED", "")
    monkeypatch.setattr(runtime, "_GIT_TRUSTED_HELPERS", {})

    async def _noop() -> None:
        return None

    async def _origin() -> str:
        return "origin"

    monkeypatch.setattr(repository, "_resolve_base_branch", _noop)
    monkeypatch.setattr(repository, "_load_fallback_repos", _noop)
    monkeypatch.setattr(repository, "_upstream_remote", _origin)

    async def _op() -> dict[str, Any]:
        return {"ok": True, "repo": repository._repo()}

    assert await agent_pod_api._run_op(_op) == {"ok": True, "repo": str(checkout)}


@pytest.fixture()
def granted(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default posture for the tests below: the Dev Fleet app is enabled."""
    monkeypatch.setattr(
        "kiro_crew.apps.builtins.dev_fleet.agent_pod_api.host_exec_granted", lambda: True
    )


@pytest.mark.asyncio
async def test_the_unix_socket_transport_is_admitted(
    monkeypatch: pytest.MonkeyPatch, granted: None
) -> None:
    """mcp_core PREFERS the gateway's AF_UNIX socket, where request.remote is empty.

    Testing only the loopback half would refuse every pod tool on POSIX -- the only
    platform where systemd --user pods exist -- so this pins the union the
    middleware itself uses (`_unix_sock is not None or is_loopback(...)`).
    """
    monkeypatch.setattr("kiro_crew.dashboard.origin.request_is_unix_socket", lambda _r: True)
    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_ls": staticmethod(_ok_ls)})
    )
    resp = await agent_pod_api.handle_pod_list(_Req(remote="", unix=True))  # type: ignore[arg-type]
    assert resp.status == 200


async def _ok_ls() -> dict[str, Any]:
    return {"ok": True, "pods": []}


@pytest.mark.asyncio
async def test_a_non_local_caller_is_refused(granted: None) -> None:
    """A `local_only=False` deployment reclassifies strict paths as mixed."""
    resp = await agent_pod_api.handle_pod_list(_Req(remote="10.0.0.7"))  # type: ignore[arg-type]
    assert resp.status == 403
    assert _payload(resp)["code"] == "loopback_only"


@pytest.mark.asyncio
async def test_cookie_only_caller_is_refused(granted: None) -> None:
    """Listed-as-strict does not prove the secret was checked; the handler re-checks."""
    resp = await agent_pod_api.handle_pod_list(_Req(internal_auth=False))  # type: ignore[arg-type]
    assert resp.status == 403
    assert _payload(resp)["code"] == "internal_secret_required"


@pytest.mark.asyncio
async def test_disabled_app_is_not_callable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Routes are registered at startup, before any app is known to be enabled."""
    monkeypatch.setattr(
        "kiro_crew.apps.builtins.dev_fleet.agent_pod_api.host_exec_granted", lambda: False
    )
    resp = await agent_pod_api.handle_pod_list(_Req())  # type: ignore[arg-type]
    assert resp.status == 403
    assert _payload(resp)["code"] == "app_not_enabled"


def test_the_capability_is_not_gated_on_an_operator_grant() -> None:
    """Agent pod control is an intended capability, so it carries no operator gate.

    A grant would break the unattended QA loop these routes serve, and the risk it
    seems to close is reachable by other paths anyway (security.md, "Scoped user-bus
    locator forward").
    """
    assert not hasattr(agent_pod_api, "_operator_granted")
    assert not hasattr(agent_pod_api, "_require_operator_grant")

    from kiro_crew.config.sections import AgentConfig

    assert not hasattr(AgentConfig(), "allow_agent_pod_control")


@pytest.mark.asyncio
async def test_missing_worktree_is_a_400_with_a_code(granted: None) -> None:
    resp = await agent_pod_api.handle_pod_up(_Req(body={}))  # type: ignore[arg-type]
    assert resp.status == 400
    assert _payload(resp)["code"] == "invalid_worktree"


@pytest.mark.asyncio
async def test_provisioning_is_not_reachable_from_the_agent_surface(granted: None) -> None:
    """A minutes-long blocking call dies to any timeout with no way to learn the outcome.

    The schema rejects the key, so a model that asks for it is told rather than
    silently given a 16-minute call. The dashboard's Provision button streams the
    same work under a run id, which is the shape that survives a restart.
    """
    props = _declared()["pod_up"]["inputSchema"]["properties"]
    assert list(props) == ["worktree", "memory", "cpu", "env"]
    assert "provision" not in props


@pytest.mark.asyncio
async def test_pod_up_returns_the_handle(monkeypatch: pytest.MonkeyPatch, granted: None) -> None:
    seen: dict[str, Any] = {}

    async def _fake_up(name: str) -> dict[str, Any]:
        seen["name"] = name
        return {
            "ok": True,
            "name": name,
            "status": "up",
            "port": 7913,
            "base_url": "http://127.0.0.1:7913",
        }

    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_up": staticmethod(_fake_up)})
    )
    resp = await agent_pod_api.handle_pod_up(
        _Req(body={"worktree": "kc-wt-1"})  # type: ignore[arg-type]
    )
    assert resp.status == 200
    assert seen == {"name": "kc-wt-1"}
    assert _payload(resp)["base_url"] == "http://127.0.0.1:7913"
    assert "token" not in _payload(resp)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "req"),
    [
        ("handle_pod_up", {"body": {"worktree": "w"}}),
        ("handle_pod_restart", {"body": {"worktree": "w"}}),
        ("handle_pod_down", {"body": {"worktree": "w"}}),
        ("handle_pod_status", {"query": {"worktree": "w"}}),
        ("handle_pod_list", {}),
    ],
)
async def test_every_verb_answers_an_unusable_checkout(
    monkeypatch: pytest.MonkeyPatch, handler: str, req: dict[str, Any], granted: None
) -> None:
    """``repository._repo()`` RAISES, and it sits on more than one branch per verb.

    It is reached through the subprocess cwd and through the discovery chain inside
    ``_pod_checkout_guard``, so this asserts on every verb rather than on raise sites.
    """
    monkeypatch.setattr(agent_pod_api, "IS_WINDOWS", False)
    from kiro_crew.apps.builtins.dev_fleet import repository

    async def _aboom(*_a: Any, **_k: Any) -> Any:
        raise repository.RepoNotConfigured("no Kiro Crew checkout found to manage")

    class _Ops:
        _pod_up = staticmethod(_aboom)
        _pod_restart = staticmethod(_aboom)
        _pod_down = staticmethod(_aboom)
        _pod_status = staticmethod(_aboom)
        _pod_ls = staticmethod(_aboom)

    monkeypatch.setattr(agent_pod_api, "_ops", lambda: _Ops)
    resp = await getattr(agent_pod_api, handler)(_Req(**req))  # type: ignore[arg-type]
    assert resp.status == 409, handler
    payload = _payload(resp)
    assert payload["code"] == "repo_unavailable"
    assert "checkout" in payload["error"]


@pytest.mark.asyncio
async def test_a_refused_pod_op_is_409_not_500(
    monkeypatch: pytest.MonkeyPatch, granted: None
) -> None:
    """The request was well-formed and authorized; the HOST could not carry it out."""

    async def _fake_down(name: str) -> dict[str, Any]:
        return {"ok": False, "error": "unknown worktree: 'nope'"}

    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_down": staticmethod(_fake_down)})
    )
    resp = await agent_pod_api.handle_pod_down(_Req(body={"worktree": "nope"}))  # type: ignore[arg-type]
    assert resp.status == 409
    assert _payload(resp)["code"] == "pod_down_failed"


@pytest.mark.asyncio
async def test_an_overlong_worktree_name_is_refused(granted: None) -> None:
    """The name reaches worktree matching and a filesystem path before validate_name."""
    resp = await agent_pod_api.handle_pod_up(
        _Req(body={"worktree": "x" * 5000})  # type: ignore[arg-type]
    )
    assert resp.status == 400
    assert _payload(resp)["code"] == "invalid_worktree"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", ["{not json", "[1, 2]"])
async def test_a_non_object_body_is_refused(body: str, granted: None) -> None:
    resp = await agent_pod_api.handle_pod_down(_Req(body=body))  # type: ignore[arg-type]
    assert resp.status == 400
    assert _payload(resp)["code"] == "invalid_body"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "op", "code", "req"),
    [
        ("handle_pod_up", "_pod_up", "pod_up_failed", {"body": {"worktree": "w"}}),
        ("handle_pod_status", "_pod_status", "pod_status_failed", {"query": {"worktree": "w"}}),
        ("handle_pod_list", "_pod_ls", "pod_list_failed", {}),
    ],
)
async def test_each_verb_reports_its_own_refusal_code(
    monkeypatch: pytest.MonkeyPatch,
    handler: str,
    op: str,
    code: str,
    req: dict[str, Any],
    granted: None,
) -> None:
    """One code per verb: an agent branching on the answer must know which call failed."""

    async def _fake(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": False}

    monkeypatch.setattr(agent_pod_api, "_ops", lambda: type("Ops", (), {op: staticmethod(_fake)}))
    resp = await getattr(agent_pod_api, handler)(_Req(**req))  # type: ignore[arg-type]
    assert resp.status == 409
    payload = _payload(resp)
    assert payload["code"] == code
    # An empty in-band error must not become an empty sentence.
    assert payload["error"]


def test_ops_resolves_the_real_worktree_ops_module() -> None:
    """The lazy import is the seam every handler depends on; a typo there is silent."""
    from kiro_crew.apps.builtins.dev_fleet import worktree_ops

    assert agent_pod_api._ops() is worktree_ops
    assert callable(worktree_ops._pod_status)
    assert callable(worktree_ops._pod_ls)


# The declared tools (agent_tools.py, through the manifest agentTools seam)


def _verb(
    monkeypatch: pytest.MonkeyPatch,
    attr: str,
    payload: dict[str, Any],
    *,
    status: int = 200,
    calls: list[tuple[Any, ...]] | None = None,
) -> None:
    """Stand in for one ``agent_pod_api.pod_*_response`` verb."""

    async def _fake(*args: Any) -> web.Response:
        if calls is not None:
            calls.append(args)
        return web.json_response(payload, status=status)

    monkeypatch.setattr(agent_pod_api, attr, _fake)


def test_pod_tools_are_declared_with_a_verb_each() -> None:
    """A declaration with no verb advertises a tool that cannot run."""
    declared = _declared()
    assert set(declared) == set(_ALL_POD_TOOLS) == set(agent_tools.TOOLS)
    for name in _ALL_POD_TOOLS:
        decl = declared[name]["_decl"]
        assert decl.result == "text", name
        assert decl.max_result_chars == 60_000, name


def test_the_declaration_validates_on_a_host_that_reads_it() -> None:
    """The raw block, as a host reads it: valid, in the ``pod`` namespace, in order."""
    from kiro_crew.apps.manifest import AgentToolsConfig

    raw = json.loads((Path(agent_pod_api.__file__).parent / "app.json").read_text(encoding="utf-8"))
    block = AgentToolsConfig.from_value(raw["agentTools"])
    assert block.validate("dev-fleet") == []
    assert block.namespace == "pod"
    assert [t.name for t in block.tools] == list(_ALL_POD_TOOLS)


def test_lifecycle_declarations_stay_compatible_with_adopted_hosts() -> None:
    """Adopted hosts keep a tool only when it equals the wheel copy.

    These declarations change only together with an app-repository release.
    """
    import hashlib

    manifest = json.loads(
        (Path(agent_pod_api.__file__).parent / "app.json").read_text(encoding="utf-8")
    )
    entries = {entry["name"]: entry for entry in manifest["agentTools"]["tools"]}
    expected = {
        "pod_up": "80e44414778acb4981d9cb355c631852ffff1e3600fb44b0a9a0516a841234bb",
        "pod_restart": "58cb6144efdafa10baf4efe1b190e86f4495dfdc30684cd64a0390d867c69b3f",
        "pod_down": "2a85fff528733a54f9941a62adedf28957948aaefdb135f47e35ac8660e53b1b",
        "pod_status": "67a8547b106ff56e42f46112cd72e43041519085db18fdbeaa930700b4a68872",
        "pod_ls": "f33c729f38257745e1ddd450e28f3ca0133baeeafc7f198f5cd8e3054c34b552",
    }
    for name, digest in expected.items():
        assert (
            hashlib.sha256(json.dumps(entries[name], sort_keys=True).encode()).hexdigest() == digest
        ), name


def test_pod_tools_keep_the_core_validation_bounds() -> None:
    """The bounds the core tool held are the declaration's, so the same calls are refused."""
    from kiro_crew.apps import app_agent_tools
    from kiro_crew.validation_parts.field_engine import ValidationError, validate_tool_args

    for name in _POD_TOOLS:
        decl = _declared()[name]["_decl"]
        schema = app_agent_tools.build_tool_schema(
            app_agent_tools.DeclaredTool(app="dev-fleet", route="agent-tools", decl=decl)
        )
        if name == "pod_ls":
            with pytest.raises(ValidationError):
                validate_tool_args({"worktree": "w"}, schema)
            continue
        with pytest.raises(ValidationError):
            validate_tool_args({"worktree": "w" * 201}, schema)
        assert validate_tool_args({"worktree": "w" * 200}, schema) == {"worktree": "w" * 200}
        if name in ("pod_up", "pod_restart"):
            with pytest.raises(ValidationError):
                validate_tool_args({"worktree": "w", "memory": "1" * 17}, schema)


def test_pod_tools_wait_as_long_as_the_core_tools_did() -> None:
    """A pod boot is bounded at 180s and a pod down at 150s in the gateway; the caller waits past both.

    A read spawns a python subprocess in the gateway, so 10s cannot cover it either.
    """
    waits = {n: d["_decl"].timeout_seconds for n, d in _declared().items()}
    assert waits == {
        "pod_up": 210,
        "pod_restart": 210,
        "pod_down": 180,
        "pod_status": 45,
        "pod_ls": 45,
        "pod_api": 60,
        "pod_provision_start": 60,
        "pod_provision_status": 30,
    }


@pytest.mark.asyncio
async def test_pod_up_reply_carries_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reply names the pod's address and how to read it, and no credential."""
    calls: list[tuple[Any, ...]] = []
    _verb(
        monkeypatch,
        "pod_up_response",
        {
            "ok": True,
            "name": "kc-wt-1",
            "status": "up",
            "port": 7913,
            "base_url": "http://127.0.0.1:7913",
        },
        calls=calls,
    )
    answer = await agent_tools.pod_up({"worktree": "kc-wt-1"})
    assert set(answer) == {"text"}
    out = answer["text"]
    assert "base_url: http://127.0.0.1:7913" in out.splitlines()
    assert "token" not in out
    assert "pod_api" in out
    assert calls == [({"worktree": "kc-wt-1"},)]


@pytest.mark.asyncio
async def test_pod_restart_reply_carries_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _verb(
        monkeypatch,
        "pod_restart_response",
        {"ok": True, "port": 7913, "base_url": "http://127.0.0.1:7913", "home_kept": True},
    )
    answer = await agent_tools.pod_restart({"worktree": "kc-wt-1"})
    assert set(answer) == {"text"}
    assert "restarted with its data kept" in answer["text"]
    assert "token" not in answer["text"]


def _text(answer: dict[str, Any]) -> str:
    """The text a tool's answer carries, its credential put back where it stands."""
    text = answer["text"]
    return answer["credential"].join(text) if "credential" in answer else text


@pytest.mark.asyncio
async def test_a_pod_start_answer_names_no_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A token on the route's answer is not handed on: the answer is its text alone."""
    token = "tok-" + "a" * 40
    _verb(monkeypatch, "pod_up_response", {"ok": True, "port": 7913, "token": token})
    answer = await agent_tools.pod_up({"worktree": "kc-wt-1"})
    assert "credential" not in answer
    assert isinstance(answer["text"], str)
    assert token not in answer["text"]


def test_the_core_relays_a_pod_up_reply_byte_for_byte() -> None:
    """Through the core's real redaction, the agent reads what the core tool returned."""
    from kiro_crew.mcp_tools import app_tools

    resp = {
        "ok": True,
        "port": 7913,
        "base_url": "http://127.0.0.1:7913",
        "checkout": "/home/u/clone-a/kc-wt-1",
        "memory": "4G",
        "cpu": "200%",
    }
    answer = agent_tools._pod_start_reply({"worktree": "kc-wt-1"}, resp, "up")
    assert app_tools._text_answer("pod_up", answer) == (
        "Pod `kc-wt-1` is up on port 7913.\n"
        "base_url: http://127.0.0.1:7913\n"
        "checkout: /home/u/clone-a/kc-wt-1\n"
        "limits: memory=4G cpu=200%\n"
        "Read its API with pod_api (GET and HEAD). The owner opens a signed-in pod from "
        "its Dev Fleet card.\n"
        "Stop it with pod_down when you are done: kc-wt-1"
    )


@pytest.mark.parametrize(
    "text",
    [
        "Pod `kc-wt-1`: up port=7913 health=200 memory=4G cpu=200%",
        "2 pod(s) active:\n  kc-wt-1  port=7913 health=200\n  kc-wt-2  port=7940 health=0",
        "Pod `kc-wt-1` is stopped and its data directory reclaimed.",
        "Error: pod up 'kc-wt-1' failed [pod_up_failed]: no built dist",
    ],
)
def test_the_core_relays_every_other_pod_reply_unchanged(text: str) -> None:
    from kiro_crew.mcp_tools import app_tools

    assert app_tools._text_answer("pod_ls", {"text": text}) == text


def test_pod_up_description_names_no_token() -> None:
    """The description is what an agent plans from: it reads the pod through pod_api."""
    for name in ("pod_up", "pod_restart"):
        assert "token" not in _declared()[name]["description"].lower(), name
    assert "pod_api" in _declared()["pod_up"]["description"]


@pytest.mark.asyncio
async def test_pod_up_route_drops_a_token_the_cli_printed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The boot is told --no-token, and a token key the CLI still printed is not handed on."""
    from unittest.mock import AsyncMock

    from kiro_crew.apps.builtins.dev_fleet import repository, runtime, worktree_ops

    handle = {"name": "kc-wt-1", "status": "up", "port": 7913, "token": "tok-cli", "ttl": "2h"}
    handle["checkout"] = os.path.realpath("/w")
    monkeypatch.setattr(
        repository, "_find_worktree", AsyncMock(return_value=({"path": "/w"}, None))
    )
    monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
    monkeypatch.setattr(worktree_ops, "_pod_env", lambda: {})
    monkeypatch.setattr(runtime, "_warm_build_path", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "_load_cfg", lambda: None)
    monkeypatch.setattr(runtime, "_find_cli", lambda: ["kirocrew"])
    monkeypatch.setattr(runtime, "_POD_AVAILABLE", False)
    monkeypatch.setattr(repository, "_repo", lambda: "/nonexistent-repo")
    run = AsyncMock(return_value=(0, json.dumps(handle), ""))
    monkeypatch.setattr(runtime, "_run_cmd", run)
    result = await worktree_ops._pod_up_locked("kc-wt-1")
    assert result["ok"] is True
    assert "token" not in result
    assert run.await_args.args[0][-1] == "--no-token"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("in_backend", "cfg"),
    [(False, object()), (True, object()), (False, None)],
    ids=["gateway", "backend", "no-pod-config"],
)
async def test_pod_up_always_boots_with_no_token(
    monkeypatch: pytest.MonkeyPatch, in_backend: bool, cfg: object
) -> None:
    """Wherever the start runs, and with or without a pod config, the boot mints nothing."""
    from unittest.mock import AsyncMock

    from kiro_crew.apps.builtins.dev_fleet import (
        live,
        pointer_broker,
        repository,
        runtime,
        worktree_ops,
    )

    checkout = os.path.realpath("/w")
    handle = {"name": "kc-wt-1", "status": "up", "port": 7913, "checkout": checkout}
    # The backend holds a pointer provider and the gateway none; the start reads neither.
    provider = pointer_broker.unconfigured_provider("not read here") if in_backend else None
    monkeypatch.setattr(live, "_POINTER_PROVIDER", provider)
    monkeypatch.setattr(runtime, "_load_cfg", lambda: cfg)
    monkeypatch.setattr(
        repository, "_find_worktree", AsyncMock(return_value=({"path": "/w"}, None))
    )
    monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
    monkeypatch.setattr(worktree_ops, "_pod_env", lambda: {})
    monkeypatch.setattr(runtime, "_warm_build_path", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "_find_cli", lambda: ["kirocrew"])
    monkeypatch.setattr(runtime, "_POD_AVAILABLE", False)
    monkeypatch.setattr(repository, "_repo", lambda: "/nonexistent-repo")
    run = AsyncMock(return_value=(0, json.dumps(handle), ""))
    monkeypatch.setattr(runtime, "_run_cmd", run)
    result = await worktree_ops._pod_up_locked("kc-wt-1")
    assert result == {**handle, "ok": True}
    assert run.await_args.args[0][-3:] == ["--checkout", checkout, "--no-token"]


@pytest.mark.asyncio
async def test_pod_up_tool_prints_the_checkout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reply names the clone the pod serves."""
    _verb(
        monkeypatch,
        "pod_up_response",
        {
            "ok": True,
            "port": 7913,
            "base_url": "http://127.0.0.1:7913",
            "checkout": "/home/u/clone-a/kc-wt-1",
        },
    )
    out = _text(await agent_tools.pod_up({"worktree": "kc-wt-1"}))
    assert "checkout: /home/u/clone-a/kc-wt-1" in out.splitlines()


@pytest.mark.asyncio
async def test_a_route_refusal_reaches_the_model_as_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Error:`` is load-bearing: call_tool_with_logging derives the outcome from it."""
    _verb(
        monkeypatch,
        "pod_up_response",
        {"ok": False, "code": "pod_up_failed", "error": "no built dist"},
        status=409,
    )
    out = _text(await agent_tools.pod_up({"worktree": "kc-wt-1"}))
    assert out == "Error: pod up 'kc-wt-1' failed [pod_up_failed]: no built dist"


@pytest.mark.asyncio
async def test_a_refusal_with_no_json_body_is_not_reported_as_a_pod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _plain(*_a: Any) -> web.Response:
        return web.Response(status=500, text="boom")

    monkeypatch.setattr(agent_pod_api, "pod_down_response", _plain)
    assert _text(await agent_tools.pod_down({"worktree": "kc-wt-1"})).startswith("Error:")


@pytest.mark.asyncio
async def test_pod_status_hands_the_worktree_to_the_verb_as_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No query string is built any more, so the name cannot carry a second parameter."""
    calls: list[tuple[Any, ...]] = []
    _verb(
        monkeypatch,
        "pod_status_response",
        {"ok": True, "name": "a b", "status": "down", "port": 7999, "health": 0},
        calls=calls,
    )
    out = _text(await agent_tools.pod_status({"worktree": "a b&x=1"}))
    assert calls == [("a b&x=1",)]
    assert out == "Pod `a b`: down port=7999 health=0"


@pytest.mark.asyncio
async def test_pod_ls_reports_an_empty_host_plainly(monkeypatch: pytest.MonkeyPatch) -> None:
    _verb(monkeypatch, "pod_list_response", {"ok": True, "pods": []})
    assert _text(await agent_tools.pod_ls({})) == "No pods are active on this host."


@pytest.mark.asyncio
async def test_pod_ls_lists_each_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    _verb(
        monkeypatch,
        "pod_list_response",
        {
            "ok": True,
            "pods": [
                {"name": "kc-wt-1", "port": 7913, "health": 200},
                {"name": "kc-wt-2", "port": 7940, "health": 0},
            ],
        },
    )
    out = _text(await agent_tools.pod_ls({}))
    assert "kc-wt-1" in out
    assert "kc-wt-2" in out
    assert "2 pod(s) active" in out


class _ToolReq(_Req):
    """A ``POST /api/app-tools/call`` request as the registry hands it to the route."""

    def __init__(self, body: Any, **kw: Any) -> None:
        super().__init__(body=body, **kw)
        self.path = "/api/apps/dev-fleet/agent-tools"


@pytest.mark.asyncio
async def test_the_tool_route_answers_each_tool_as_text(
    monkeypatch: pytest.MonkeyPatch, granted: None
) -> None:
    _verb(monkeypatch, "pod_down_response", {"ok": True})
    resp = await agent_tools.handle_agent_tool(
        _ToolReq({"tool": "pod_down", "arguments": {"worktree": "w"}})  # type: ignore[arg-type]
    )
    assert resp.status == 200
    assert _payload(resp) == {"text": "Pod `w` is stopped and its data directory reclaimed."}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "req",
    [
        {"remote": "10.0.0.7"},
        {"internal_auth": False},
    ],
)
async def test_the_tool_route_holds_the_pod_routes_caller_gate(
    monkeypatch: pytest.MonkeyPatch, granted: None, req: dict[str, Any]
) -> None:
    """A dashboard cookie that reaches the route directly is not the gateway's own call."""
    monkeypatch.setattr(agent_pod_api, "pod_list_response", lambda: pytest.fail("no pod work"))
    resp = await agent_tools.handle_agent_tool(
        _ToolReq({"tool": "pod_ls", "arguments": {}}, **req)  # type: ignore[arg-type]
    )
    assert resp.status == 403


@pytest.mark.asyncio
async def test_the_tool_route_refuses_without_the_grant_in_the_tools_own_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal reads exactly as the core tool rendered the route's 403."""
    monkeypatch.setattr(
        "kiro_crew.apps.builtins.dev_fleet.agent_pod_api.host_exec_granted", lambda: False
    )
    monkeypatch.setattr(agent_pod_api, "pod_up_response", lambda _b: pytest.fail("no pod work"))
    resp = await agent_tools.handle_agent_tool(
        _ToolReq({"tool": "pod_up", "arguments": {"worktree": "w"}})  # type: ignore[arg-type]
    )
    text = _payload(resp)["text"]
    assert text.startswith("Error: pod up 'w' failed [app_not_enabled]: Turn the Dev Fleet app on")


@pytest.mark.asyncio
async def test_the_tool_route_knows_only_the_declared_tools(granted: None) -> None:
    resp = await agent_tools.handle_agent_tool(
        _ToolReq({"tool": "pod_provision", "arguments": {}})  # type: ignore[arg-type]
    )
    assert resp.status == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["pod_up", "pod_restart", "pod_down", "pod_status"])
@pytest.mark.parametrize("arguments", [{}, {"worktree": 7}, {"worktree": "  "}])
async def test_the_tool_route_refuses_a_bad_worktree_as_a_400(
    monkeypatch: pytest.MonkeyPatch, granted: None, tool: str, arguments: dict[str, Any]
) -> None:
    """A missing, non-string or blank name is a 400 and never reaches the verb.

    On main a missing name raised KeyError, and a blank or non-string one got a 200
    text refusal; both are now this 400.
    """
    monkeypatch.setitem(agent_tools.TOOLS, tool, lambda _a: pytest.fail("no pod work"))
    resp = await agent_tools.handle_agent_tool(
        _ToolReq({"tool": tool, "arguments": arguments})  # type: ignore[arg-type]
    )
    assert resp.status == 400
    assert _payload(resp)["code"] == "invalid_worktree"


def test_the_route_hook_serves_the_declared_route() -> None:
    from kiro_crew.apps.builtins.dev_fleet import gateway_hooks

    manifest = json.loads((Path(agent_pod_api.__file__).parent / "app.json").read_text())
    assert manifest["backend"]["hooks"]["routes"] == "gateway_hooks:register_routes"
    routes = {(r.method, r.path): r for r in gateway_hooks.register_routes(None)}
    route = routes[("POST", "/" + manifest["agentTools"]["route"])]
    assert route.handler.__wrapped__ is agent_tools.handle_agent_tool


# Ceilings and the home-keeping restart


@pytest.mark.asyncio
async def test_pod_up_forwards_the_ceilings(monkeypatch: pytest.MonkeyPatch, granted: None) -> None:
    seen: dict[str, Any] = {}

    async def _fake_up(name: str, **limits: str) -> dict[str, Any]:
        seen.update(name=name, **limits)
        return {"ok": True, "port": 7913}

    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_up": staticmethod(_fake_up)})
    )
    resp = await agent_pod_api.handle_pod_up(
        _Req(body={"worktree": "w", "memory": "16G", "cpu": "800%"})  # type: ignore[arg-type]
    )
    assert resp.status == 200
    assert seen == {"name": "w", "memory": "16G", "cpu": "800%"}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [16, "--cpu", " --json", "x" * 17])
async def test_a_malformed_ceiling_is_a_400_before_any_pod_work(
    monkeypatch: pytest.MonkeyPatch, granted: None, bad: object
) -> None:
    """The CLI validates the value; this only keeps argv flags and junk out of it."""
    monkeypatch.setattr(agent_pod_api, "_ops", lambda: pytest.fail("no pod work for a bad body"))
    resp = await agent_pod_api.handle_pod_restart(
        _Req(body={"worktree": "w", "memory": bad})  # type: ignore[arg-type]
    )
    assert resp.status == 400
    assert _payload(resp)["code"] == "invalid_limit"


@pytest.mark.asyncio
async def test_pod_restart_route_returns_the_handle(
    monkeypatch: pytest.MonkeyPatch, granted: None
) -> None:
    monkeypatch.setattr(agent_pod_api, "IS_WINDOWS", False)
    seen: dict[str, Any] = {}

    async def _fake_restart(name: str, **limits: str) -> dict[str, Any]:
        seen.update(name=name, **limits)
        return {"ok": True, "port": 7913, "home_kept": True}

    monkeypatch.setattr(
        agent_pod_api,
        "_ops",
        lambda: type("Ops", (), {"_pod_restart": staticmethod(_fake_restart)}),
    )
    resp = await agent_pod_api.handle_pod_restart(
        _Req(body={"worktree": "w", "cpu": "400%"})  # type: ignore[arg-type]
    )
    assert resp.status == 200
    assert seen == {"name": "w", "cpu": "400%"}
    assert _payload(resp)["home_kept"] is True
    assert "token" not in _payload(resp)


@pytest.mark.asyncio
async def test_pod_restart_route_reports_a_refusal_as_409(
    monkeypatch: pytest.MonkeyPatch, granted: None
) -> None:
    monkeypatch.setattr(agent_pod_api, "IS_WINDOWS", False)

    async def _refuse(name: str, **_l: str) -> dict[str, Any]:
        return {"ok": False, "error": "nothing to restart"}

    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_restart": staticmethod(_refuse)})
    )
    resp = await agent_pod_api.handle_pod_restart(_Req(body={"worktree": "w"}))  # type: ignore[arg-type]
    assert resp.status == 409
    assert _payload(resp)["code"] == "pod_restart_failed"


@pytest.mark.asyncio
async def test_pod_restart_tool_hands_the_ceilings_to_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    _verb(
        monkeypatch,
        "pod_restart_response",
        {
            "ok": True,
            "port": 7913,
            "base_url": "http://127.0.0.1:7913",
            "token": "tok-r",
            "memory": "16G",
            "cpu": "200%",
        },
        calls=calls,
    )
    out = _text(await agent_tools.pod_restart({"worktree": "w", "memory": "16G", "cpu": ""}))
    assert calls == [({"worktree": "w", "memory": "16G"},)]
    assert "restarted with its data kept" in out
    assert "memory=16G cpu=200%" in out


@pytest.mark.asyncio
async def test_pod_restart_route_refuses_on_windows_before_any_pod_work(
    monkeypatch: pytest.MonkeyPatch, granted: None
) -> None:
    """The only Windows restart deletes the home, which this tool promises to keep."""
    monkeypatch.setattr(agent_pod_api, "IS_WINDOWS", True)
    monkeypatch.setattr(agent_pod_api, "_ops", lambda: pytest.fail("no pod work on Windows"))
    resp = await agent_pod_api.handle_pod_restart(
        _Req(body={"worktree": "w", "memory": "256M"})  # type: ignore[arg-type]
    )
    assert resp.status == 409
    assert _payload(resp)["code"] == "pod_restart_unsupported"


# The seam end to end: listing, the deny universe, and the gateway route


def test_the_shipped_declaration_is_read_as_first_party() -> None:
    """The reader takes the block from the shipped ``app.json``, for a first-party slot only."""
    from kiro_crew.apps import app_agent_tools

    rows = ("apps", ("dev-fleet", 0, 0))
    tools = app_agent_tools._scan(rows, frozenset({"dev-fleet"}))
    assert [(t.app, t.route, t.name) for t in tools] == [
        ("dev-fleet", "agent-tools", name) for name in _ALL_POD_TOOLS
    ]
    assert app_agent_tools._scan(rows, frozenset()) == ()


def test_the_pod_tools_keep_their_names_in_the_core_listing() -> None:
    """The names an agent, a skill or a policy knows stay ``pod_*``, under ``kirocrew-core``."""
    from kiro_crew.apps import app_agent_tools
    from kiro_crew.mcp_tools import app_tools, build_tool_names

    shipped = {t.name for t in app_agent_tools.shipped_tools.__wrapped__() if t.app == "dev-fleet"}
    assert shipped == set(_ALL_POD_TOOLS)
    assert set(_ALL_POD_TOOLS) <= set(build_tool_names())
    assert set(_ALL_POD_TOOLS) <= set(app_tools.HANDLERS)
    # No core domain declares them any more, so nothing in core keys a tool on this app.
    assert not set(_ALL_POD_TOOLS) & app_tools._core_tool_names()


def test_adoption_no_longer_refuses_dev_fleet_on_a_core_tool_table() -> None:
    """E10 refused a pin for an app a core table keys a capability on."""
    from kiro_crew.apps.builtin_adoption_checks import core_named_apps

    assert "dev-fleet" not in core_named_apps()


#: What the agent is told and the code that answers it. The owner's own surfaces (the
#: Open route, ``pod-e2e.sh`` and ``pod-playwright.py``) keep their sign-in link.
_AGENT_SURFACES = ("skills/pod-e2e/SKILL.md", "agent_tools.py", "agent_pod_api.py")


def test_no_agent_surface_offers_a_write_or_a_sign_in_link() -> None:
    """The agent reads a pod with GET and HEAD, and is handed no sign-in link."""
    root = Path(agent_pod_api.__file__).parent
    manifest = json.loads((root / "app.json").read_text(encoding="utf-8"))
    texts = [json.dumps(manifest["agentTools"])]
    texts += [(root / rel).read_text(encoding="utf-8") for rel in _AGENT_SURFACES]
    for text in texts:
        assert "allow_write" not in text
        assert "?token=" not in text
    schema = _declared()["pod_api"]["inputSchema"]
    assert list(schema["properties"]) == ["worktree", "method", "path"]
    assert schema["properties"]["method"]["enum"] == ["GET", "HEAD"]


def test_pod_e2e_skill_offers_no_write() -> None:
    """Every ``pod_api`` call the skill shows is a read; a write is the owner's own CLI."""
    root = Path(agent_pod_api.__file__).parent / "skills" / "pod-e2e"
    skill = (root / "SKILL.md").read_text(encoding="utf-8")
    calls = re.findall(r"pod_api\s*\{[^}]*\}", skill)
    assert calls, "the skill shows no pod_api call; the scan is broken"
    for call in calls:
        assert re.search(r'"method":\s*"(GET|HEAD)"', call), call
    assert "--allow-write" in skill
    for text in (skill, (root / "scripts" / "pod-e2e.sh").read_text(encoding="utf-8")):
        assert "--handle-json" not in text


@pytest.mark.asyncio
async def test_a_pod_tool_call_is_served_by_the_gateway_route_not_the_backend(
    monkeypatch: pytest.MonkeyPatch, granted: None, gateway_ctx: Any
) -> None:
    """Dev Fleet has a sandboxed backend, so the call must reach its GATEWAY route.

    The real route hook is loaded from the shipped tree into a real route registry, and
    the real ``/api/app-tools/call`` handler dispatches the call: the backend proxy must
    not be reached, and the answer is the tool's text. The registry hands the hook and
    the route the context the gateway built for this app, which the hook binds before
    the route's gates read it.
    """
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.apps import app_agent_tools, hooks_integration
    from kiro_crew.apps import routes as app_routes
    from kiro_crew.apps.route_registry import RouteRegistry
    from kiro_crew.dashboard.handlers import app_agent_tools as handler_mod

    root = Path(agent_pod_api.__file__).parent
    manifest = json.loads((root / "app.json").read_text(encoding="utf-8"))
    registry = RouteRegistry(web.Application())
    registered = await registry.register_app_routes(
        "dev-fleet",
        root,
        manifest["backend"]["hooks"]["routes"],
        gateway_ctx,
    )
    try:
        assert "POST /api/apps/dev-fleet/agent-tools" in registered
        assert {f"{m} {p}" for m, p in _EXPECTED_ROUTES} <= set(registered)
        assert registry.serves("dev-fleet", "POST", "agent-tools")
        decl = _declared()["pod_ls"]["_decl"]
        tool = app_agent_tools.DeclaredTool(app="dev-fleet", route="agent-tools", decl=decl)
        monkeypatch.setattr(handler_mod, "_resolve", lambda _n: (tool, True, True))
        monkeypatch.setattr(hooks_integration, "get_route_registry", lambda: registry)
        monkeypatch.setattr(
            app_routes, "handle_app_api_proxy", lambda *_a, **_k: pytest.fail("proxied")
        )
        monkeypatch.setattr("kiro_crew.dashboard.origin.request_is_unix_socket", lambda _r: True)
        _verb(monkeypatch, "pod_list_response", {"ok": True, "pods": []})
        req = make_mocked_request("POST", "/api/app-tools/call")
        req["internal_auth"] = True
        req._read_bytes = json.dumps({"tool": "pod_ls", "arguments": {}}).encode()
        resp = await handler_mod.api_app_agent_tool_call(req)
        assert resp.status == 200
        assert _payload(resp) == {"text": "No pods are active on this host."}
    finally:
        registry.deregister_app_routes("dev-fleet")


# `env`: allowlisted test-double overrides, checked before argv


@pytest.mark.asyncio
async def test_pod_up_forwards_a_checked_env_override(
    monkeypatch: pytest.MonkeyPatch, granted: None, tmp_path
) -> None:
    fake = tmp_path / "fake-kiro-cli.py"
    fake.write_text("#!/bin/sh\nexit 2\n")
    fake.chmod(0o755)
    seen: dict[str, Any] = {}

    async def _fake_up(name: str, **kw: Any) -> dict[str, Any]:
        seen.update(kw, name=name)
        return {"ok": True, "name": name, "port": 7913, "token": "t"}

    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_up": staticmethod(_fake_up)})
    )
    resp = await agent_pod_api.handle_pod_up(
        _Req(body={"worktree": "w", "env": [f"KIROCREW_KIRO_BIN={fake}"]})  # type: ignore[arg-type]
    )
    assert resp.status == 200
    assert seen == {"name": "w", "env": {"KIROCREW_KIRO_BIN": str(fake)}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env",
    [["AWS_SECRET_ACCESS_KEY=abc"], ["KIROCREW_KIRO_BIN=relative/kiro"], "KIROCREW_KIRO_BIN=/x"],
)
async def test_pod_up_refuses_an_env_override_before_any_pod_work(
    monkeypatch: pytest.MonkeyPatch, granted: None, env: Any
) -> None:
    async def _never(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise AssertionError("a refused env override must not reach the pod start")

    monkeypatch.setattr(
        agent_pod_api, "_ops", lambda: type("Ops", (), {"_pod_up": staticmethod(_never)})
    )
    resp = await agent_pod_api.handle_pod_up(
        _Req(body={"worktree": "w", "env": env})  # type: ignore[arg-type]
    )
    assert resp.status == 400
    assert _payload(resp)["code"] == "invalid_env"


@pytest.mark.asyncio
async def test_each_env_override_is_one_argv_element(monkeypatch: pytest.MonkeyPatch) -> None:
    """``--env=K=V`` in one element, so a value can never be read as another flag."""
    from kiro_crew.apps.builtins.dev_fleet import worktree_ops_pods

    seen: list[list[str]] = []

    async def _start(name: str, verb: str, extra: list[str]) -> dict[str, Any]:
        seen.append(extra)
        return {"ok": True}

    monkeypatch.setattr(worktree_ops_pods, "_pod_start", _start)
    await worktree_ops_pods._pod_up("w", "16G", "", env={"KIROCREW_KIRO_BIN": "/abs/--seed x"})
    assert seen == [["--memory", "16G", "--env=KIROCREW_KIRO_BIN=/abs/--seed x"]]
