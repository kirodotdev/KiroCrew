"""An owner action on another app's host: ``host.attach`` / ``host.detach`` / ``host.check`` with ``for_app``.

What is pinned: the one thing that lets an app ask for another app's host is its approved
exact ``=/api/hosts/attached`` entry (its ``ownerActions`` need not list the kind); a kind
outside the three never goes cross-app; the target must be installed and hold the hosts
grant (``target_not_granted``); the line names both apps; the attach runs for the target,
and its audit row names the target and the caller; a host of a third app is
``not_this_app``; a standing grant covers one caller, one target and one destination glob.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import change_card_owner_action as card
from kiro_crew.apps.hosts_attach import UNINSTALLED
from kiro_crew.owner_actions import callers, executor, grants, kinds_hosts, request_kinds
from kiro_crew.owner_actions import requests as flow

CALLER = "fleet-app"
TARGET = "builder-app"
TOOL = "fleet_attach"
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")
LABELS = {CALLER: "Fleet", TARGET: "Builder"}


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _install(app: str) -> str:
    """An install as ``hosts_attach.current_install`` names it: 32 hex digits."""
    return hashlib.sha256(f"attached-host:{app}".encode()).hexdigest()[:32]


class _Carrier:
    name = "fake"

    def __init__(self) -> None:
        self.asked: list[Any] = []

    def serves(self, chat: callers.AskingChat) -> bool:
        return True

    async def ask(self, state: Any, req: Any) -> bool:
        self.asked.append(req)
        return True

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: Any) -> Any:
        return None


@pytest.fixture()
def env(monkeypatch) -> SimpleNamespace:
    from kiro_crew.apps import core_route_grants

    env = SimpleNamespace(
        carrier=_Carrier(), holds=True, declared=frozenset(), refused={}, performed=[], jobs=[]
    )
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: env.declared)
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: LABELS.get(app, app))
    monkeypatch.setattr(flow, "CARRIERS", [env.carrier])
    monkeypatch.setattr(flow, "DECIDERS", [])
    monkeypatch.setattr(
        core_route_grants,
        "app_holds_exact_entry",
        lambda app, path: env.holds and app == CALLER and path == "/api/hosts/attached",
    )
    monkeypatch.setattr(kinds_hosts, "app_refusal", lambda app: env.refused.get(app, ("", "")))
    env.installs = {}
    monkeypatch.setattr(
        "kiro_crew.apps.hosts_attach.current_install",
        lambda app: env.installs.get(app, _install(app)),
    )

    async def destination(dest: str, port: int) -> dict:
        return {
            "destination": dest,
            "port": port,
            "user": "builder",
            "hostname": "box.lab.example",
            "host_key_checked": True,
            "via_proxy": False,
        }

    monkeypatch.setattr(kinds_hosts, "resolve_destination", destination)

    async def jobs(state: Any) -> list:
        return env.jobs

    monkeypatch.setattr(kinds_hosts, "launch_jobs", jobs)

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        env.performed.append((kind, args, actor))
        return 200, {"ok": True}

    monkeypatch.setattr(executor, "perform", perform)
    return env


def _ask(kind: str, args: dict, wait: float = 0) -> dict:
    return _run(
        flow.handle(
            SimpleNamespace(),
            app=CALLER,
            tool=TOOL,
            kind=kind,
            args=args,
            chat=OWNER,
            wait_secs=wait,
        )
    )


ATTACH = {"destination": "b@box", "for_app": TARGET}


def test_the_cross_app_entry_is_the_one_thing_that_lets_it(env) -> None:
    out = _ask("host.attach", ATTACH)
    assert out["state"] == flow.ASKED, out
    env.holds = False
    env.declared = frozenset({"host.attach"})
    assert _ask("host.attach", ATTACH)["code"] == flow.KIND_NOT_DECLARED


def test_a_kind_outside_the_three_never_goes_cross_app(env) -> None:
    out = _ask("pod_sign_in.set_mode", {"mode": "host", "for_app": TARGET})
    assert out["state"] == flow.REFUSED and out["code"] == flow.KIND_NOT_DECLARED


def test_the_target_must_hold_the_hosts_grant(env) -> None:
    env.refused[TARGET] = (kinds_hosts.TARGET_NOT_GRANTED, "the app may not use hosts")
    out = _ask("host.attach", ATTACH)
    assert out["state"] == flow.REFUSED and out["code"] == kinds_hosts.TARGET_NOT_GRANTED
    assert env.carrier.asked == []


def test_the_line_names_both_and_the_attach_runs_for_the_target(env) -> None:
    _ask("host.attach", ATTACH)
    (req,) = env.carrier.asked
    assert req.line.startswith("Fleet asks to attach b@box for Builder (ssh user builder")
    _run(flow.run_now(SimpleNamespace(), req, "card"))
    ((kind, args, actor),) = env.performed
    assert kind == "host.attach" and args["app"] == TARGET
    assert actor.app == CALLER and f"app={CALLER}" in actor.audit()


def test_the_question_names_the_targets_install(env) -> None:
    """A late yes after the target was installed anew reads other facts, so it is refused."""
    _ask("host.attach", ATTACH)
    (req,) = env.carrier.asked
    assert req.facts["install"] == _install(TARGET)
    assert req.facts["asking_install"] == _install(CALLER)
    out: dict[str, Any] = {}
    params = {"request_id": req.id, "kind": req.kind, "app": CALLER, "app_label": "Fleet"}
    card.build_preview({**params, "facts": req.facts, "args": req.args}, {}, out)
    assert "b@box" in json.dumps(out) and _install(TARGET) not in json.dumps([out, req.line])
    spec = request_kinds.REQUEST_KINDS["host.attach"]
    now = _run(spec.resolve(None, dict(req.args), CALLER))
    assert now == req.facts
    assert spec.perform_args(req.args, req.facts, CALLER)["install"] == _install(TARGET)
    for app in (TARGET, CALLER):
        env.installs[app] = "two"
        assert _run(spec.resolve(None, dict(req.args), CALLER)) != req.facts
        env.installs[app] = ""
        assert _ask("host.attach", ATTACH)["code"] == "install_unreadable"
        del env.installs[app]


@pytest.mark.parametrize("anew", [TARGET, CALLER])
def test_a_yes_after_either_app_was_installed_anew_attaches_nothing(env, monkeypatch, anew) -> None:
    from kiro_crew.owner_actions import cards
    from kiro_crew.owner_actions.model import Answerer

    async def no_new_card(*_args: Any) -> None:
        return None

    monkeypatch.setattr(cards, "_ask_again", no_new_card)
    _ask("host.attach", ATTACH)
    (req,) = env.carrier.asked
    env.installs[anew] = "two"
    pressed = {"kind": card.KIND_OWNER_ACTION, "params": cards.card_params(req)}
    by = Answerer(caller="owner", host_owner=True)
    status, body = _run(cards.perform_card(SimpleNamespace(), pressed, by=by))
    assert status == 409 and body["code"] == flow.FACTS_CHANGED
    assert env.performed == []


def test_the_attach_audit_row_names_the_target_and_the_caller(monkeypatch) -> None:
    from kiro_crew.owner_actions.model import Actor

    rows: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel",
        lambda: SimpleNamespace(log_api_access=lambda **kw: rows.append(kw["resources"])),
    )
    monkeypatch.setattr(
        kinds_hosts, "app_refusal", lambda app: (kinds_hosts.TARGET_NOT_GRANTED, "no hosts")
    )
    actor = Actor(via="card", app=CALLER, tool=TOOL)
    _run(kinds_hosts.attach(None, {"app": TARGET, "destination": "b@box", "port": 0}, actor))
    assert rows and f"for={TARGET}" in rows[0] and f"app={CALLER}" in rows[0]


def _job(app: str) -> Any:
    return SimpleNamespace(
        id="abc123def456",
        launched_by=app,
        removed_at=0,
        provider_id="ssh_attach",
        profile="b@box",
        label="box",
        app_pods=[],
    )


def test_a_host_of_a_third_app_is_not_this_app(env, monkeypatch) -> None:
    from kiro_crew.cloud import attach_engine

    monkeypatch.setattr(attach_engine, "is_attached", lambda job: True)
    env.jobs = [_job("third-app")]
    out = _ask("host.check", {"job_id": "abc123def456", "for_app": TARGET})
    assert out["state"] == flow.REFUSED and out["code"] == request_kinds.NOT_THIS_APP
    env.jobs = [_job(TARGET + UNINSTALLED)]
    out = _ask("host.check", {"job_id": "abc123def456", "for_app": TARGET})
    assert out["state"] == flow.REFUSED and out["code"] == request_kinds.UNKNOWN_HOST
    env.jobs = [_job(TARGET)]
    out = _ask("host.check", {"job_id": "abc123def456", "for_app": TARGET})
    assert out["state"] == flow.DONE
    ((_kind, args, _actor),) = env.performed
    assert args == {"job_id": "abc123def456", "app": TARGET}
    out = _ask("host.detach", {"job_id": "abc123def456", "for_app": TARGET})
    (req,) = env.carrier.asked
    assert "Builder's host" in req.line


# ── standing grants ──


def _grant(app: str, scope: dict) -> dict:
    return {"app": app, "kind": "host.attach", "scope": grants.clean_scope("host.attach", scope)}


FACTS = {"destination": "b@box", "hostname": "box.lab.example"}


@pytest.mark.parametrize(
    "grant,args,covered",
    [
        (_grant(CALLER, {"destination": "*box*", "for_app": TARGET}), ATTACH, True),
        # The caller's own grant does not reach another app's host, nor the reverse.
        (_grant(CALLER, {"destination": "*box*"}), ATTACH, False),
        (
            _grant(CALLER, {"destination": "*box*", "for_app": TARGET}),
            {"destination": "b@box"},
            False,
        ),
        # Another target.
        (_grant(CALLER, {"destination": "*box*", "for_app": "other-app"}), ATTACH, False),
        # Another destination.
        (_grant(CALLER, {"destination": "*.prod.example", "for_app": TARGET}), ATTACH, False),
    ],
)
def test_a_grant_covers_one_caller_one_target_one_glob(grant, args, covered) -> None:
    assert grants.covers(grant, "host.attach", args, FACTS) is covered


def test_the_grant_decider_reads_only_the_callers_grants(monkeypatch) -> None:
    store = SimpleNamespace(
        lock=asyncio.Lock(),
        live=lambda: [
            {"id": "g1", **_grant("other-caller", {"destination": "*box*", "for_app": TARGET})}
        ],
        use=lambda gid: True,
    )
    monkeypatch.setattr(grants, "store_for", lambda state: store)
    req = SimpleNamespace(app=CALLER, kind="host.attach", args=ATTACH, facts=FACTS)
    assert _run(grants.grant_decider(None, req, OWNER)) == ""


def test_a_grant_scope_names_an_app_or_is_refused() -> None:
    with pytest.raises(grants.GrantError):
        grants.clean_scope("host.attach", {"destination": "*box*", "for_app": "Not An App"})


# ── the hosts an app attached for another app ──


def _attached(job_id: str, target: str, asked_by: str, removed_at: float = 0.0) -> Any:
    return SimpleNamespace(
        id=job_id,
        launched_by=target,
        removed_at=removed_at,
        provider_id="ssh_attach",
        profile=f"b@{job_id}",
        label="",
        app_pods=[],
        attach={
            "asked_by": asked_by,
            "asked_install": _install(asked_by),
            "port": 0,
            "page_app": CALLER,
        },
    )


def test_the_read_lists_only_the_hosts_the_caller_asked_for(env, monkeypatch) -> None:
    from kiro_crew.cloud import attach_engine
    from kiro_crew.owner_actions.model import Actor

    monkeypatch.setattr(attach_engine, "is_attached", lambda job: job.provider_id == "ssh_attach")
    env.jobs = [
        _attached("j1", TARGET, CALLER),
        _attached("j2", TARGET, CALLER, removed_at=5.0),
        # A page claimed the caller (page_app), but no tool of it asked: not listed.
        _attached("j3", TARGET, ""),
        # Another app asked for this one.
        _attached("j4", TARGET, "third-app"),
        # The caller's own host: ctx.hosts lists it.
        _attached("j5", CALLER, CALLER),
        SimpleNamespace(**{**vars(_attached("j6", TARGET, CALLER)), "provider_id": "aws_ec2"}),
        # The caller's own, of an earlier install that was uninstalled.
        _attached("j7", CALLER + UNINSTALLED, CALLER),
        _attached("j8", TARGET + UNINSTALLED, CALLER),
        _attached("j9", TARGET, CALLER),
    ]
    # An earlier install under the caller's name asked for this one.
    env.jobs[-1].attach["asked_install"] = "an-earlier-one"
    status, body = _run(
        kinds_hosts.attached_for_others(None, {"app": CALLER}, Actor(via="tool", app=CALLER))
    )
    assert status == 200
    assert body["hosts"] == [
        {
            "job_id": "j1",
            "for_app": TARGET,
            "destination": "b@j1",
            "label": "b@j1",
            "state": "attached",
            "detached_at": None,
        },
        {
            "job_id": "j2",
            "for_app": TARGET,
            "destination": "b@j2",
            "label": "b@j2",
            "state": "detached",
            "detached_at": 5.0,
        },
        {
            "job_id": "j8",
            "for_app": TARGET,
            "destination": "b@j8",
            "label": "b@j8",
            "state": "attached",
            "detached_at": None,
        },
    ]


def test_the_read_runs_with_no_question_on_the_cross_app_entry(env) -> None:
    out = _ask("host.attached_for_others", {})
    assert out["state"] == flow.DONE and out["via"] == "tool"
    ((kind, args, _actor),) = env.performed
    assert kind == "host.attached_for_others" and args == {"app": CALLER}
    assert env.carrier.asked == []
    env.holds = False
    assert _ask("host.attached_for_others", {})["code"] == flow.KIND_NOT_DECLARED
    assert _ask("host.attached_for_others", {"for_app": TARGET})["code"] == flow.KIND_NOT_DECLARED


def test_an_attach_a_tool_asked_for_records_the_asking_app(monkeypatch) -> None:
    from kiro_crew.apps import hosts_attach as ha
    from kiro_crew.apps import hosts_sdk
    from kiro_crew.cloud import ssh_pod_transport as st
    from kiro_crew.owner_actions.model import Actor

    seen: list[dict] = []

    async def create(state: Any, **kw: Any) -> Any:
        seen.append(kw["facts"])
        return SimpleNamespace(id="j1")

    async def preflight(state: Any, job: Any) -> dict:
        return {"ok": True}

    async def update_facts(state: Any, job_id: str, facts: dict) -> Any:
        return SimpleNamespace(id=job_id, removed_at=0, removal_requested_at=0)

    monkeypatch.setattr(kinds_hosts, "app_refusal", lambda app: ("", ""))
    # The attach lane is offered only where ssh pods run; this test is about the record.
    monkeypatch.setattr(kinds_hosts, "attach_lane_offered", lambda: True)
    monkeypatch.setattr(
        st,
        "read_config",
        lambda dest, port: SimpleNamespace(
            user="u",
            hostname="h",
            port=22,
            host_key_checked=True,
            via_proxy=False,
            host_key_name="h",
        ),
    )
    monkeypatch.setattr(ha, "create", create)
    monkeypatch.setattr(ha, "checked_preflight", preflight)
    monkeypatch.setattr(ha, "preflight_facts", lambda p: {})
    monkeypatch.setattr(ha, "update_facts", update_facts)
    monkeypatch.setattr(hosts_sdk, "host_view", lambda job: {})
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **k: None)
    )
    args = {"app": TARGET, "destination": "b@box", "port": 0, "acknowledged": True}
    _run(kinds_hosts.attach(None, {**args, "page_app": CALLER}, Actor(via="card", app=CALLER)))
    _run(kinds_hosts.attach(None, {**args, "page_app": CALLER}, Actor(via="page")))
    assert [f["asked_by"] for f in seen] == [CALLER, ""]
    # Every later call checks the host key under the name it was looked up under now.
    assert [f["host_key_name"] for f in seen] == ["h", "h"]
