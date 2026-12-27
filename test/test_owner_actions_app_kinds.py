"""App-owned owner actions: the manifest block, the grant entries, and core's call as the owner.

What is pinned: ``ownerActions`` parses its kinds and the app's own, refusing a kind core
owns, a verb outside the fixed set, a risk outside ``low``/``high`` and a route that is not
the app's; each kind is one ``<kind>@<digest>`` entry that changes with its declaration;
the flow asks for an app kind with core's sentence and the facts the app's check phase
returned (a list as at most 20 names and a count); "Trust all tools" answers a ``low``
kind and asks for a ``high`` one; a yes calls the app's route, phase ``perform``, as the
owner, with a marker the app reads and a page cannot set; a late yes on a list that
changed refuses ``facts_changed``; a backend process receives the call signed with a
principal of kind ``owner-action``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web

from kiro_crew.apps import owner_action_calls
from kiro_crew.apps import owner_actions_manifest as block_mod
from kiro_crew.apps.owner_actions_sdk import AppOwnerActionsSDK
from kiro_crew.owner_actions import callers, cards, modes
from kiro_crew.owner_actions import requests as flow
from kiro_crew.owner_actions.model import Answerer

APP = "fleet-app"
TOOL = "fleet_tool"
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")

DISCARD = {
    "name": "worktree.discard",
    "verb": "discard",
    "object": "a worktree and its uncommitted work",
    "risk": "high",
    "route": "/owner-actions/discard",
    "args": ["worktree"],
    "facts": ["worktree", "files"],
}
BUILD = {
    "name": "main.pull_build",
    "verb": "build",
    "object": "main in its checkout",
    "risk": "low",
    "route": "/owner-actions/pull-build",
    "args": ["checkout"],
    "facts": ["checkout"],
}
BLOCK = {"kinds": ["host.attach", "worktree.discard", "main.pull_build"], "own": [DISCARD, BUILD]}


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


# ── the manifest block ──


def test_a_valid_block_parses_its_kinds_and_the_apps_own() -> None:
    block = block_mod.parse(BLOCK)
    assert block.errors == ()
    assert block.kinds == ("host.attach", "worktree.discard", "main.pull_build")
    assert block.app_kind("main.pull_build").risk == "low"
    assert block.app_kind("host.attach") is None


@pytest.mark.parametrize(
    "change,needle",
    [
        ({"name": "host.reboot"}, "one of core's kinds"),
        ({"name": "gateway.restart"}, "one of core's kinds"),
        ({"verb": "delete_all"}, ".verb must be one of"),
        ({"risk": "medium"}, ".risk must be 'low' or 'high'"),
        ({"route": "../../api/secrets"}, ".route must be one of the app's own paths"),
        ({"object": "x" * 61}, ".object must be 1 to 60"),
        ({"args": ["a b"]}, "is not a name"),
        # An unhashable verb is a validation error, never a crash.
        ({"verb": ["discard"]}, ".verb must be one of"),
        ({"verb": {"x": 1}}, ".verb must be one of"),
    ],
)
def test_a_bad_app_kind_is_refused(change, needle) -> None:
    decl = {**DISCARD, **change}
    block = block_mod.parse({"kinds": [decl["name"]], "own": [decl]})
    assert any(needle in e for e in block.errors), block.errors
    assert block.app_kind(decl["name"]) is None


def test_a_kind_neither_cores_nor_declared_is_an_error_and_unusable() -> None:
    block = block_mod.parse({"kinds": ["main.pull_build"]})
    assert block.kinds == () and any("neither core's" in e for e in block.errors)


def test_each_kind_is_one_entry_that_changes_with_its_declaration() -> None:
    family = block_mod.GRANT_FAMILY
    attach, discard, build = block_mod.grant_entries({"ownerActions": BLOCK})[family]
    assert attach.startswith("host.attach@") and discard.startswith("worktree.discard@")
    riskier = {"ownerActions": {**BLOCK, "own": [DISCARD, {**BUILD, "risk": "high"}]}}
    assert block_mod.grant_entries(riskier)[family][2] != build
    assert block_mod.grant_entries(riskier)[family][1] == discard


def test_the_install_card_rows_say_who_does_it_and_its_class() -> None:
    rows = {r["kind"]: r for r in block_mod.disclosed({"ownerActions": BLOCK})}
    assert rows["host.attach"]["performer"] == "core"
    assert rows["host.attach"]["risk"] == modes.HIGH
    assert rows["main.pull_build"] == {
        "kind": "main.pull_build",
        "performer": "app",
        "words": "pull and build main in its checkout",
        "risk": "low",
        "entry": block_mod.entry(
            "main.pull_build", block_mod.parse(BLOCK).app_kind("main.pull_build")
        ),
    }


def test_the_no_question_kinds_have_their_own_class_on_the_install_card() -> None:
    kinds = ["host.check", "host.sign_in_code", "host.launch", "host.remove", "host.forget"]
    rows = {r["kind"]: r["risk"] for r in block_mod.disclosed({"ownerActions": {"kinds": kinds}})}
    assert rows == {
        "host.check": modes.NO_QUESTION,
        "host.sign_in_code": modes.NO_QUESTION,
        "host.launch": modes.NO_QUESTION,
        "host.remove": modes.NO_QUESTION,
        "host.forget": modes.HIGH,
    }
    for mode in ("", modes.MODE_TRUST, modes.MODE_YOLO):
        assert modes.answers(mode, modes.NO_QUESTION) is False


def test_the_manifest_validation_reports_the_blocks_errors() -> None:
    from kiro_crew.apps.manifest import AppManifest

    data = {
        "name": "fleet-app",
        "version": "1.0.0",
        "displayName": "Fleet",
        "ownerActions": {"kinds": ["host.reboot"], "own": [{**DISCARD, "name": "host.reboot"}]},
    }
    errors = AppManifest.from_dict(data).validate()
    assert any("one of core's kinds" in e for e in errors)


# ── the flow, with an in-gateway app route ──


class _Registry:
    """The route registry's view of one app that registered both owner action routes."""

    def __init__(self, files: list[list[str]]) -> None:
        self.files = files
        self.calls: list[dict] = []

    def serves(self, app: str, method: str, path: str) -> bool:
        return app == APP and method == "POST" and path in (DISCARD["route"], BUILD["route"])

    async def call_owner_action(self, app: str, path: str, request: Any) -> web.Response:
        body = await AppOwnerActionsSDK(app).call_of(request)
        assert body is not None, "core's call carries the marker"
        self.calls.append({"path": path, **body})
        if body["phase"] == "check":
            if path == DISCARD["route"]:
                names = self.files.pop(0) if len(self.files) > 1 else self.files[0]
                return web.json_response({"facts": {"worktree": "wt-1", "files": names}})
            return web.json_response({"facts": {"checkout": "/w/main"}})
        return web.json_response(
            {"ok": True, "discarded": len(body["facts"].get("files", {}).get("names", []))}
        )


class _Carrier:
    name = "fake"

    def __init__(self) -> None:
        self.asked: list[Any] = []

    def serves(self, chat: callers.AskingChat) -> bool:
        return chat.kind == callers.OWNER_CHAT

    async def ask(self, state: Any, req: Any) -> bool:
        req.card_id = "card-1"
        self.asked.append(req)
        return True

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: Any) -> Any:
        return None


@pytest.fixture()
def env(monkeypatch) -> SimpleNamespace:
    from kiro_crew.apps import hooks_integration, manager

    files = [[f"src/f{i:02d}.py" for i in range(25)]]
    registry = _Registry(files)
    manifest = SimpleNamespace(extra={"ownerActions": BLOCK}, displayName="Fleet")
    monkeypatch.setattr(manager, "get_app_manifest", lambda name: manifest if name == APP else None)
    monkeypatch.setattr(manager, "is_app_enabled", lambda name: name == APP)
    monkeypatch.setattr(hooks_integration, "get_route_registry", lambda: registry)
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset(BLOCK["kinds"]))
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    carrier = _Carrier()
    monkeypatch.setattr(flow, "CARRIERS", [carrier])
    monkeypatch.setattr(flow, "DECIDERS", [modes.mode_decider])
    env = SimpleNamespace(
        registry=registry, carrier=carrier, files=files, mode="", state=SimpleNamespace()
    )
    monkeypatch.setattr(modes, "chat_mode", lambda state, chat: env.mode)
    return env


def _ask(env: SimpleNamespace, kind: str, args: dict) -> dict:
    return _run(
        flow.handle(env.state, app=APP, tool=TOOL, kind=kind, args=args, chat=OWNER, wait_secs=0)
    )


def test_trust_answers_a_low_app_kind_and_core_calls_its_route_as_the_owner(env) -> None:
    env.mode = modes.MODE_TRUST
    out = _ask(env, "main.pull_build", {"checkout": "main"})
    assert out["state"] == flow.DONE and out["via"] == "mode:trust"
    check, perform = env.registry.calls
    assert check["phase"] == "check" and check["args"] == {"checkout": "main"}
    assert perform["phase"] == "perform" and perform["facts"] == {"checkout": "/w/main"}
    assert perform["request_id"] == out["request_id"] and perform["via"] == "mode:trust"
    assert out["result"]["ok"] is True


def test_trust_answers_a_high_app_kind_and_normal_asks_with_cores_sentence(env) -> None:
    env.mode = modes.MODE_TRUST
    out = _ask(env, "worktree.discard", {"worktree": "wt-1"})
    assert out["state"] == flow.DONE and out["via"] == "mode:trust"
    assert [c["phase"] for c in env.registry.calls] == ["check", "perform"]
    env.registry.calls.clear()
    env.mode = ""
    out = _ask(env, "worktree.discard", {"worktree": "wt-1"})
    assert out["state"] == flow.ASKED
    (req,) = env.carrier.asked
    assert req.line.startswith("Fleet asks to discard a worktree and its uncommitted work.")
    assert "src/f19.py" in req.line and "src/f20.py" not in req.line
    assert "and 5 more (25 in all)" in req.line
    assert [c["phase"] for c in env.registry.calls] == ["check"]


def test_an_argument_the_kind_did_not_declare_is_refused(env) -> None:
    out = _ask(env, "worktree.discard", {"worktree": "wt-1", "force": True})
    assert out["state"] == flow.REFUSED and out["code"] == "invalid_argument"
    assert env.registry.calls == []


def _card_of(req: Any) -> dict:
    return {
        "id": "card-1",
        "kind": "owner.action",
        "params": cards.card_params(req),
        "slot_key": req.slot_key,
        "session_key": req.session_key,
    }


def test_a_late_yes_on_a_file_list_that_changed_refuses(env, monkeypatch) -> None:
    monkeypatch.setattr(cards, "_ask_again", lambda *a: _none())
    env.files[:] = [
        [f"src/f{i:02d}.py" for i in range(25)],
        [f"src/f{i:02d}.py" for i in range(26)],
    ]
    _ask(env, "worktree.discard", {"worktree": "wt-1"})
    (req,) = env.carrier.asked
    status, body = _run(
        cards.perform_card(env.state, _card_of(req), by=Answerer("local-app", True))
    )
    assert status == 409 and body["code"] == flow.FACTS_CHANGED
    assert [c["phase"] for c in env.registry.calls] == ["check", "check"]


async def _none() -> None:
    return None


def test_a_late_yes_on_the_same_files_performs(env) -> None:
    _ask(env, "worktree.discard", {"worktree": "wt-1"})
    (req,) = env.carrier.asked
    status, body = _run(
        cards.perform_card(env.state, _card_of(req), by=Answerer("local-app", True))
    )
    assert status == 200 and body["owner_action"]["state"] == flow.DONE
    assert [c["phase"] for c in env.registry.calls] == ["check", "check", "perform"]


def test_a_page_request_never_reads_as_cores_call() -> None:
    page = SimpleNamespace(get=lambda key, default=None: True, json=None)
    assert owner_action_calls.is_owner_action_call(page) is False
    assert _run(AppOwnerActionsSDK(APP).call_of(page)) is None


# ── a backend process ──


@pytest.mark.asyncio
async def test_a_backend_receives_the_call_signed_as_owner_action(monkeypatch) -> None:
    from aiohttp.test_utils import TestServer

    from kiro_crew.apps import hooks_integration, manager
    from kiro_crew.apps import routes as routes_proxy
    from kiro_crew.apps.proxy_auth import (
        PRINCIPAL_OWNER_ACTION,
        PROXY_NONCE_HEADER,
        PROXY_PRINCIPAL_HEADER,
        PROXY_V2_HEADER,
        ProxyPrincipalReplayCache,
        verify_proxy_principal_claim,
        verify_proxy_request_v2,
    )

    secret = "s" * 40
    seen: list[tuple] = []
    cache = ProxyPrincipalReplayCache()

    async def handler(request: web.Request) -> web.Response:
        raw = await request.read()
        target = request.raw_path
        claim = verify_proxy_principal_claim(
            request.headers.get(PROXY_PRINCIPAL_HEADER, ""),
            method="POST",
            target=target,
            body=raw,
            replay_cache=cache,
            secret=secret,
        )
        v2 = verify_proxy_request_v2(
            request.headers.get(PROXY_V2_HEADER, ""),
            request.headers.get(PROXY_NONCE_HEADER, ""),
            method="POST",
            target=target,
            body=raw,
            secret=secret,
            replay_cache=ProxyPrincipalReplayCache(),
        )
        seen.append((target, claim.kind if claim else None, v2, json.loads(raw)))
        return web.json_response({"facts": {"checkout": "/w/main"}})

    backend = web.Application()
    backend.router.add_post("/api/owner-actions/pull-build", handler)
    async with TestServer(backend) as server:
        monkeypatch.setattr(manager, "is_app_enabled", lambda name: True)
        monkeypatch.setattr(hooks_integration, "get_route_registry", lambda: None)
        monkeypatch.setattr(
            routes_proxy,
            "_resolve_app_backend_url",
            lambda name: str(server.make_url("")).rstrip("/"),
        )
        monkeypatch.setattr(routes_proxy, "_get_app_secret", lambda name: secret)
        status, body = await owner_action_calls.call(
            APP,
            BUILD["route"],
            {"owner_action": {"phase": "check", "kind": BUILD["name"], "args": {}}},
        )
    assert status == 200 and body == {"facts": {"checkout": "/w/main"}}
    ((target, kind, v2, payload),) = seen
    assert target == "/api/owner-actions/pull-build" and kind == PRINCIPAL_OWNER_ACTION
    assert v2 and payload["owner_action"]["phase"] == "check"


def test_a_disabled_app_is_never_called(monkeypatch) -> None:
    from kiro_crew.apps import manager

    monkeypatch.setattr(manager, "is_app_enabled", lambda name: False)
    status, body = _run(owner_action_calls.call(APP, BUILD["route"], {}))
    assert status == 403 and body["code"] == owner_action_calls.APP_NOT_ENABLED


def test_the_proxy_never_signs_the_owner_action_principal() -> None:
    from kiro_crew.apps.proxy_auth import PRINCIPAL_OWNER_ACTION
    from kiro_crew.apps.routes_proxy import _proxy_principal

    for items in ({"internal_auth": True}, {"app": APP}, {}, {OWNER_KEY: True}):
        request = SimpleNamespace(get=lambda k, d=None, i=items: i.get(k, d))
        assert _proxy_principal(request)[0] != PRINCIPAL_OWNER_ACTION


OWNER_KEY = owner_action_calls.OWNER_ACTION_CALL_KEY


# ── what the owner saw binds the yes ──


class _Chunks:
    """A response body that arrives in pieces: each ``read(n)`` returns one piece."""

    def __init__(self, pieces: list[bytes]) -> None:
        self.pieces = list(pieces)

    async def read(self, n: int = -1) -> bytes:
        return self.pieces.pop(0)[:n] if self.pieces else b""


@pytest.mark.parametrize("too_large", [False, True], ids=["whole", "over the cap"])
def test_a_backend_answer_in_pieces_is_read_whole(monkeypatch, too_large: bool) -> None:
    import aiohttp

    from kiro_crew.apps import routes as routes_proxy

    body = json.dumps({"facts": {"checkout": "/w/main"}}).encode()
    pieces = [body[:10], body[10:]]
    if too_large:
        pieces = [b"x" * 40000, b"x" * 40000]

    class _Resp:
        status = 200
        content = _Chunks(pieces)

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

    class _Session:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *a: Any) -> None:
            return None

        def post(self, *a: Any, **k: Any) -> Any:
            return _Resp()

    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    monkeypatch.setattr(routes_proxy, "_resolve_app_backend_url", lambda app: "http://127.0.0.1:9")
    monkeypatch.setattr(routes_proxy, "_get_app_secret", lambda app: "s" * 32)
    status, answer = _run(owner_action_calls._to_backend(APP, BUILD["route"], {}))
    if too_large:
        assert status == 502 and answer["code"] == "app_answer_too_large"
    else:
        assert status == 200 and answer == {"facts": {"checkout": "/w/main"}}


# ── the declaration checked is the one run, and the check discloses every fact ──


def _switch_route_after_first_read(monkeypatch, module: Any) -> None:
    """After *module*'s first ``spec_of`` read, the app's update moves the discard kind
    to another route: a second read would see the new one."""
    from kiro_crew.apps import manager

    real = module.spec_of
    moved = {**DISCARD, "route": BUILD["route"]}
    manifest = SimpleNamespace(
        extra={"ownerActions": {**BLOCK, "own": [moved, BUILD]}}, displayName="Fleet"
    )

    async def spec_of(app: str, name: str) -> Any:
        spec = await real(app, name)
        monkeypatch.setattr(manager, "get_app_manifest", lambda n: manifest)
        return spec

    monkeypatch.setattr(module, "spec_of", spec_of)


def test_an_in_gateway_answer_over_the_cap_is_refused() -> None:
    big = json.dumps({"facts": {"files": ["f" * 100] * 800}}).encode()
    assert len(big) > 64 * 1024

    class _Big:
        async def call_owner_action(self, app: str, path: str, request: Any) -> Any:
            return SimpleNamespace(status=200, body=big)

    status, answer = _run(owner_action_calls._in_gateway(_Big(), APP, DISCARD["route"], {}))
    assert status == 502 and answer["code"] == "app_answer_too_large"


# ── a fresh install approves the kinds its card listed ──


@pytest.fixture
def real_home(tmp_path, monkeypatch):
    """A data home that admits a third-party install."""
    from kiro_crew.apps import execution

    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _name: None)
    return home


def _app_source(tmp_path: Any) -> Any:
    source = tmp_path / "source" / APP
    source.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Fleet",
        "description": "synthetic",
        "ownerActions": {"kinds": ["host.attach", "main.pull_build"], "own": [BUILD]},
    }
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return source


@pytest.mark.parametrize(
    "consent,approved",
    [
        (["host.attach"], {"host.attach"}),
        (["host.attach", "main.pull_build"], {"host.attach", "main.pull_build"}),
        ([], set()),
    ],
    ids=["one-listed", "both-listed", "no-card"],
)
def test_a_fresh_install_approves_only_the_owner_actions_its_card_listed(
    real_home, tmp_path, consent, approved
) -> None:
    from kiro_crew.apps.manager import install_app

    source = _app_source(tmp_path)
    manifest = json.loads((source / "app.json").read_text(encoding="utf-8"))
    rows = {r["kind"]: r["entry"] for r in block_mod.disclosed(manifest)}
    # What the card's click sends back: the entries of the rows it listed.
    sent = block_mod.card_consent({"ownerActions": [rows[k] for k in consent]})
    assert install_app(source, owner_actions_consent=sent).ok
    assert block_mod.approved_kinds(APP) == approved
