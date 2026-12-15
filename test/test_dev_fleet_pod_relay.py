"""Pod starts, stops and reads run in the gateway, not in the sandboxed backend.

A pod is a user service, and Kiro Crew's sandbox does not let a sandboxed process reach
the user service manager. So the fleet row's Up, Restart and Down are gateway routes for
the dashboard owner (``pod-up``, ``pod-restart``, ``pod-down``), and the backend's own
pod reads, its log reads and its pinned stops go through the gateway's ``pod-relay``
(``pod_cli.relayable``), which Dev Fleet's app token may call because nothing it runs
starts a pod or returns a credential. These tests pin which calls relay, the relay
route's gates, that a relayed stop or log read is bound to this fleet's own worktree
record, that a relayed log is redacted, the page routes' gates, and the backend's client.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from dev_fleet_host_fixtures import audit_rows_fixture  # noqa: F401 - fixture

from kiro_crew.apps.builtins.dev_fleet import (
    agent_pod_api,
    gateway_routes,
    http_api,
    pod_cli,
    pointer_broker,
    repository,
    runtime,
    worktree_ops,
)

#: The page's largest log read, the most a relayed ``logs`` may ask for.
_MAX = pod_cli.MAX_LOG_LINES

# --- which calls relay ---


@pytest.mark.parametrize(
    "args, timeout, ok",
    [
        (["ls", "--json"], 30, True),
        (["ls", "--json", "--orphans", "--usage"], 30, True),
        (["ls", "--json", "--usage"], 30, True),
        (["status", "wt-a", "--json"], 30, True),
        (["down", "wt-a", "--json", "--expect-checkout", "/repo/.worktrees/wt-a"], 60, True),
        (
            ["down", "wt-a", "--json", "--expect-checkout", "/x", "--expect-missing"],
            60,
            True,
        ),
        (["ls"], 30, False),
        (["ls", "--json", "--json"], 30, False),
        (["ls", "--json", "--checkout", "/x"], 30, False),
        (["status", "../x", "--json"], 30, False),
        (["status", "wt-a"], 30, False),
        (["down", "wt-a", "--json"], 60, False),
        (["down", "wt-a", "--json", "--expect-checkout", "rel/path"], 60, False),
        (["down", "wt-a", "--json", "--expect-checkout", "/x", "--force"], 60, False),
        (["up", "wt-a", "--json"], 60, False),
        (["restart", "wt-a", "--json"], 60, False),
        (["provision", "wt-a"], 60, False),
        (["logs", "wt-a", "--json", "-n", "50"], 30, True),
        (["logs", "wt-a", "--json", "-n", "1"], 30, True),
        (["logs", "wt-a", "--json", "-n", str(_MAX)], 30, True),
        (["logs", "../x", "--json", "-n", "50"], 30, False),
        (["logs", "wt-a", "--json"], 30, False),
        (["logs", "wt-a", "--json", "-n"], 30, False),
        (["logs", "wt-a", "--json", "-n", "ten"], 30, False),
        (["logs", "wt-a", "--json", "-n", "0"], 30, False),
        (["logs", "wt-a", "--json", "-n", "-5"], 30, False),
        (["logs", "wt-a", "--json", "-n", "050"], 30, False),
        (["logs", "wt-a", "--json", "-n", "\u0665\u0660"], 30, False),
        (["logs", "wt-a", "--json", "-n", str(_MAX + 1)], 30, False),
        (["logs", "wt-a", "--json", "-n", "50", "--follow"], 30, False),
        (["logs", "wt-a", "-n", "50", "--json"], 30, False),
        (["logs", "wt-a"], 30, False),
        (["token", "wt-a"], 30, False),
        (["api", "wt-a", "GET", "/api/health"], 30, False),
        (["exec", "wt-a", "--", "status"], 30, False),
        (["ls", "--json"], 0, False),
        (["ls", "--json"], 10_000, False),
        (["ls", "--json"], True, False),
        ("ls --json", 30, False),
        ([], 30, False),
        ([1], 30, False),
    ],
)
def test_only_the_reads_and_the_pinned_stop_relay(args: Any, timeout: Any, ok: bool) -> None:
    assert pod_cli.relayable(args, timeout) is ok


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "&n=0", "&n=1", "&n=100", "&n=99999", "&n=ten"])
async def test_every_log_read_the_page_asks_for_relays(monkeypatch, query: str) -> None:
    """The page's cap and the relay's are one number, so no page read runs in the sandbox."""
    monkeypatch.setattr(repository, "_valid_worktree_names", AsyncMock(return_value={"wt-a"}))
    seen: list[int] = []

    async def _logs(name: str, n: int) -> dict[str, Any]:
        seen.append(n)
        return {"ok": True, "logs": ""}

    monkeypatch.setattr(worktree_ops, "_pod_logs", _logs)
    await http_api.api_dev_fleet_pod_logs(
        make_mocked_request("GET", f"/api/pod/logs?name=wt-a{query}")
    )
    assert pod_cli.relayable(["logs", "wt-a", "--json", "-n", str(seen[0])], 30)


@pytest.fixture
def no_relay():
    pod_cli.install_relay(None)
    yield
    pod_cli.install_relay(None)


@pytest.mark.asyncio
async def test_the_backend_relays_a_read_and_runs_a_start_itself(monkeypatch, no_relay) -> None:
    relayed: list[list[str]] = []
    local: list[list[str]] = []

    async def _relay(args: list[str], timeout: int) -> tuple[int, str, str]:
        relayed.append(args)
        return 0, "[]", ""

    async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
        local.append(args)
        return 0, "ok", ""

    monkeypatch.setattr(pod_cli, "spawn_here", _here)
    pod_cli.install_relay(_relay)
    assert (await pod_cli.listing()).pods == {}
    await pod_cli.run(["up", "wt-a", "--json"], timeout=60)  # flake-ok: a fake's arg, not a wait
    assert relayed == [["ls", "--json"]]
    assert local == [["up", "wt-a", "--json"]]


@pytest.mark.asyncio
async def test_with_no_relay_every_call_runs_here(monkeypatch, no_relay) -> None:
    local: list[list[str]] = []

    async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
        local.append(args)
        return 0, "[]", ""

    monkeypatch.setattr(pod_cli, "spawn_here", _here)
    await pod_cli.listing()
    assert local == [["ls", "--json"]]


@pytest.mark.asyncio
async def test_a_sandboxed_backend_reads_a_pods_log_through_the_relay(
    monkeypatch, no_relay
) -> None:
    """The read the page's Load pod logs makes answers from the gateway, not the sandbox."""
    monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "_redact", lambda text: text)
    relayed: list[tuple[list[str], int]] = []

    async def _relay(args: list[str], timeout: int) -> tuple[int, str, str]:
        relayed.append((args, timeout))
        return 0, json.dumps({"name": "wt-a", "lines": 50, "log": "booted"}), ""

    async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
        raise AssertionError(f"pod {args[0]} ran in the sandboxed backend")

    monkeypatch.setattr(pod_cli, "spawn_here", _here)
    pod_cli.install_relay(_relay)
    assert await worktree_ops._pod_logs("wt-a", 50) == {"ok": True, "logs": "booted"}
    assert relayed == [(["logs", "wt-a", "--json", "-n", "50"], 30)]


@pytest.mark.asyncio
async def test_a_relay_that_gave_no_answer_is_not_read_as_no_pods(no_relay) -> None:
    async def _relay(args: list[str], timeout: int) -> tuple[int, str, str]:
        return -1, "", "the gateway's pod relay is unreachable: refused"

    pod_cli.install_relay(_relay)
    with pytest.raises(pod_cli.PodCliError) as caught:
        await pod_cli.listing()
    assert caught.value.refused is False


# --- the gateway routes ---


def _make_app(principal_app: str | None) -> web.Application:
    @web.middleware
    async def _stamp(request: web.Request, handler):
        if principal_app is not None:
            request["app"] = principal_app
            request["user"] = "owner"
        return await handler(request)

    app = web.Application(middlewares=[_stamp])
    app.router.add_post(f"{gateway_routes.API_PREFIX}/pod-relay", gateway_routes.handle_pod_relay)
    for verb in ("up", "restart", "down"):
        app.router.add_post(
            f"{gateway_routes.API_PREFIX}/pod-{verb}",
            getattr(gateway_routes, f"handle_page_pod_{verb}"),
        )
    return app


async def _client(app: web.Application) -> TestClient:
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


@pytest.fixture
def gates(monkeypatch, audit_rows) -> dict[str, Any]:
    """App on, repository found, and a recorder in place of the owner gate's answer."""
    state: dict[str, Any] = {"owner": True, "spawned": []}
    monkeypatch.setattr(gateway_routes, "is_enabled", lambda: True)
    monkeypatch.setattr(
        "kiro_crew.apps.builtins.dev_fleet.agent_pod_api.host_exec_granted", lambda: True
    )

    async def _ensure() -> None:
        return None

    monkeypatch.setattr(gateway_routes.repository, "ensure_main_repo_discovered", _ensure)

    async def _owner(request, operation):
        if state["owner"] and not request.get("app"):
            return None
        return web.json_response({"ok": False, "code": "forbidden"}, status=403)

    monkeypatch.setattr(gateway_routes, "require_owner", _owner)

    async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
        state["spawned"].append((args, timeout))
        return 0, '[{"name": "wt-a"}]', ""

    monkeypatch.setattr(pod_cli, "spawn_here", _here)
    return state


class TestThePodRelayRoute:
    @pytest.mark.asyncio
    async def test_the_app_token_runs_a_read_here(self, gates) -> None:
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert resp.status == 200
            assert await resp.json() == {"rc": 0, "stdout": '[{"name": "wt-a"}]', "stderr": ""}
        finally:
            await client.close()
        assert gates["spawned"] == [(["ls", "--json"], 30)]

    @pytest.mark.asyncio
    async def test_a_log_read_over_the_cap_is_refused_with_nothing_run(self, gates) -> None:
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay",
                json={"args": ["logs", "wt-a", "--json", "-n", str(_MAX + 1)], "timeout": 30},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "not_relayable"
        finally:
            await client.close()
        assert gates["spawned"] == []

    @pytest.mark.asyncio
    async def test_a_start_is_refused_with_nothing_run(self, gates) -> None:
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay",
                json={"args": ["up", "wt-a", "--json"], "timeout": 60},
            )
            assert resp.status == 400
            assert (await resp.json())["code"] == "not_relayable"
        finally:
            await client.close()
        assert gates["spawned"] == []

    @pytest.mark.asyncio
    async def test_another_apps_token_is_refused(self, gates) -> None:
        client = await _client(_make_app("other-app"))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert resp.status == 403
        finally:
            await client.close()
        assert gates["spawned"] == []

    @pytest.mark.asyncio
    async def test_the_owner_may_call_it_and_a_stranger_may_not(self, gates) -> None:
        client = await _client(_make_app(""))
        try:
            ok = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert ok.status == 200
            gates["owner"] = False
            refused = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert refused.status == 403
        finally:
            await client.close()
        assert gates["spawned"] == [(["ls", "--json"], 30)]

    @pytest.mark.asyncio
    async def test_a_disabled_app_has_no_relay(self, gates, monkeypatch) -> None:
        monkeypatch.setattr(gateway_routes, "is_enabled", lambda: False)
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert resp.status == 404
        finally:
            await client.close()
        assert gates["spawned"] == []


#: The denied row a relayed stop that is not this fleet's leaves.
_NOT_THIS_FLEETS_ROW = {
    "caller": "app:dev-fleet",
    "operation": "dev-fleet.dev_fleet_pod_relay",
    "outcome": "denied",
    "source": "app",
    "resources": "/api/apps/dev-fleet/pod-relay",
    "error": "the checkout is not this fleet's worktree of that name",
}


def _relay_rows(audit_rows: list[dict]) -> list[dict]:
    return [r for r in audit_rows if r["operation"] == "dev-fleet.dev_fleet_pod_relay"]


def _down(name: str, checkout: str, *tail: str) -> dict[str, Any]:
    return {"args": ["down", name, "--json", "--expect-checkout", checkout, *tail], "timeout": 60}


def _logs(name: str) -> dict[str, Any]:
    return {"args": ["logs", name, "--json", "-n", "50"], "timeout": 30}


class TestARelayIsBoundToThisFleetsRecord:
    """A relayed ``down`` or ``logs`` reaches only a pod of this fleet's own worktree record.

    The gateway reads its repository's worktree records the way Stop does for a
    worktree whose files are gone (``repository._find_retained_worktree_path``),
    through the real parse of ``git worktree list --porcelain``: every record but the
    primary checkout's counts, a removed checkout's record and a locked record whose
    files are gone included. The caller's path only selects: the stop runs against the
    record's own path. A log read needs a record of the pod's name, as the page's own
    read needs this repository's worktree of that name. Anything else is refused 403
    with a denied audit row and nothing run.
    """

    @pytest.fixture
    def fleet(self, gates, monkeypatch, tmp_path) -> dict[str, Any]:
        """This fleet's repository and its records, and one other repository."""
        main = tmp_path / "repo"
        active = main / ".worktrees" / "wt-a"
        active.mkdir(parents=True)
        # Both records stay listed with their files gone: git flags the unlocked one
        # prunable, and never flags a locked one, which discovery marks missing.
        removed = main / ".worktrees" / "wt-removed"
        held = main / ".worktrees" / "wt-held"
        other = tmp_path / "other-repo" / ".worktrees"
        for name in ("wt-a", "wt-other"):
            (other / name).mkdir(parents=True)
        porcelain = "\n".join(
            [
                f"worktree {main}",
                "HEAD " + "1" * 40,
                "branch refs/heads/main",
                "",
                f"worktree {active}",
                "HEAD " + "2" * 40,
                "branch refs/heads/wt-a",
                "",
                f"worktree {removed}",
                "HEAD " + "3" * 40,
                "branch refs/heads/wt-removed",
                "prunable gitdir file points to non-existent location",
                "",
                f"worktree {held}",
                "HEAD " + "4" * 40,
                "branch refs/heads/wt-held",
                "locked",
                "",
            ]
        )
        listed: list[list[str]] = []

        async def _git(cmd, **_kwargs):
            assert list(cmd) == ["git", "-C", str(main), "worktree", "list", "--porcelain"]
            listed.append(list(cmd))
            return 0, porcelain, ""

        monkeypatch.setattr(repository, "_repo", lambda: str(main))
        monkeypatch.setattr(runtime, "_run_cmd", _git)
        return {
            "main": main,
            "active": active,
            "removed": removed,
            "held": held,
            "other": other,
            "listed": listed,
        }

    async def _relay(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-relay", json=body)
            return resp.status, await resp.json()
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_a_stop_of_this_fleets_active_record_runs_against_it(
        self, gates, fleet, audit_rows
    ) -> None:
        status, _ = await self._relay(_down("wt-a", str(fleet["active"])))
        assert status == 200
        assert gates["spawned"] == [
            (["down", "wt-a", "--json", "--expect-checkout", str(fleet["active"])], 60)
        ]
        assert [r["outcome"] for r in _relay_rows(audit_rows)] == ["success"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["wt-removed", "wt-held"], ids=["removed", "retained"])
    async def test_a_stop_of_a_record_whose_files_are_gone_runs_against_it(
        self, gates, fleet, name
    ) -> None:
        record = str(fleet["main"] / ".worktrees" / name)
        assert not os.path.exists(record)
        status, _ = await self._relay(_down(name, record, "--expect-missing"))
        assert status == 200
        assert gates["spawned"] == [
            (["down", name, "--json", "--expect-checkout", record, "--expect-missing"], 60)
        ]

    @pytest.mark.asyncio
    async def test_the_stop_runs_against_the_records_path_not_the_callers(
        self, gates, fleet
    ) -> None:
        """A spelling that resolves to the record selects it; the stop names the record."""
        spelled = os.path.join(str(fleet["active"]), "sub", "..")
        status, _ = await self._relay(_down("wt-a", spelled))
        assert status == 200
        [(args, _timeout)] = gates["spawned"]
        assert args[4] == str(fleet["active"]) != spelled

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name, checkout",
        [
            ("wt-x", lambda f: f["main"] / ".worktrees" / "wt-x"),
            ("main", lambda f: f["main"]),
            ("repo", lambda f: f["main"]),
        ],
        ids=["no record", "the primary checkout's pod", "the primary checkout's folder"],
    )
    async def test_a_name_with_no_record_of_this_fleet_is_refused(
        self, gates, fleet, audit_rows, name, checkout
    ) -> None:
        status, body = await self._relay(_down(name, str(checkout(fleet))))
        assert status == 403
        assert body["code"] == "not_this_fleets_worktree"
        assert gates["spawned"] == []
        assert _relay_rows(audit_rows) == [_NOT_THIS_FLEETS_ROW]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "checkout",
        [
            lambda f: f["removed"],
            lambda f: f["main"] / ".worktrees" / "wt-a-copy",
            lambda f: f["main"],
        ],
        ids=["another record", "a sibling path", "the primary checkout"],
    )
    async def test_a_path_other_than_the_records_is_refused(
        self, gates, fleet, audit_rows, checkout
    ) -> None:
        status, body = await self._relay(_down("wt-a", str(checkout(fleet))))
        assert status == 403
        assert body["code"] == "not_this_fleets_worktree"
        assert gates["spawned"] == []
        assert _relay_rows(audit_rows) == [_NOT_THIS_FLEETS_ROW]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", ["wt-a", "wt-other"], ids=["same name", "its own name"])
    async def test_another_fleets_record_is_refused(self, gates, fleet, audit_rows, name) -> None:
        """Another repository's worktree, on disk, is no record of this fleet's."""
        theirs: Path = fleet["other"] / name
        assert theirs.is_dir()
        status, body = await self._relay(_down(name, str(theirs)))
        assert status == 403
        assert body["code"] == "not_this_fleets_worktree"
        assert gates["spawned"] == []
        assert _relay_rows(audit_rows) == [_NOT_THIS_FLEETS_ROW]

    @pytest.mark.asyncio
    async def test_a_path_with_a_nul_byte_is_not_relayable(self, gates, fleet, audit_rows) -> None:
        status, body = await self._relay(_down("wt-a", str(fleet["active"]) + "\x00"))
        assert status == 400
        assert body["code"] == "not_relayable"
        assert gates["spawned"] == [] and fleet["listed"] == []
        assert [(r["outcome"], r["error"]) for r in _relay_rows(audit_rows)] == [
            ("denied", "not a relayable pod call")
        ]

    @pytest.mark.asyncio
    async def test_the_app_token_reads_a_pods_log_here_redacted(
        self, gates, fleet, monkeypatch
    ) -> None:
        monkeypatch.setattr(runtime, "_redact", lambda text: text.replace("SECRET", "***"))
        doc = {"name": "wt-a", "lines": 50, "log": "boot SECRET"}

        async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
            gates["spawned"].append((args, timeout))
            return 0, json.dumps(doc), "warn SECRET"

        monkeypatch.setattr(pod_cli, "spawn_here", _here)
        status, answer = await self._relay(_logs("wt-a"))
        assert status == 200
        assert answer["rc"] == 0
        assert json.loads(answer["stdout"]) == {**doc, "log": "boot ***"}
        assert answer["stderr"] == "warn ***"
        assert gates["spawned"] == [(["logs", "wt-a", "--json", "-n", "50"], 30)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "stdout", ["not json SECRET", '["SECRET"]', '{"log": 1, "x": "SECRET"}']
    )
    async def test_a_log_answer_of_another_shape_is_redacted_whole(
        self, gates, fleet, monkeypatch, stdout: str
    ) -> None:
        monkeypatch.setattr(runtime, "_redact", lambda text: text.replace("SECRET", "***"))

        async def _here(args: list[str], *, timeout: int) -> tuple[int, str, str]:
            return 0, stdout, ""

        monkeypatch.setattr(pod_cli, "spawn_here", _here)
        status, answer = await self._relay(_logs("wt-a"))
        assert status == 200
        assert answer["stdout"] == stdout.replace("SECRET", "***")

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "name",
        ["wt-x", "main", "repo", "wt-other"],
        ids=[
            "no record",
            "the primary checkout's pod",
            "the primary checkout's folder",
            "another fleet's worktree",
        ],
    )
    async def test_a_log_read_with_no_record_of_this_fleet_is_refused(
        self, gates, fleet, audit_rows, name
    ) -> None:
        status, body = await self._relay(_logs(name))
        assert status == 403
        assert body["code"] == "not_this_fleets_worktree"
        assert gates["spawned"] == []
        assert _relay_rows(audit_rows) == [_NOT_THIS_FLEETS_ROW]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "args, timeout",
        [
            (["ls", "--json"], 30),
            (["ls", "--json", "--orphans", "--usage"], 30),
            (["status", "wt-x", "--json"], 30),
        ],
    )
    async def test_a_read_runs_as_before_and_reads_no_record(
        self, gates, fleet, args, timeout
    ) -> None:
        status, body = await self._relay({"args": args, "timeout": timeout})
        assert status == 200
        assert body == {"rc": 0, "stdout": '[{"name": "wt-a"}]', "stderr": ""}
        assert gates["spawned"] == [(args, timeout)]
        assert fleet["listed"] == []


#: The real ``spawn_here``, which the ``gates`` fixture replaces with a recorder.
_SPAWN_HERE = pod_cli.spawn_here

#: The two ways a host has no usable checkout, each with the sentence it carries.
_NO_CHECKOUT = {
    "none found": repository.RepoNotConfigured("no Kiro Crew checkout found to manage"),
    "not a checkout": repository.RepoUnreadable(
        "not a Kiro Crew checkout: /srv/elsewhere exists but does not carry the markers"
    ),
}


class TestARelayWithNoCheckout:
    """The relay answers a host with no usable checkout as pod-up does, and runs nothing."""

    @pytest.fixture
    def no_checkout(self, gates, monkeypatch, request) -> dict[str, Any]:
        exc = request.param
        ran = AsyncMock(return_value=(0, "", ""))

        def _no_repo() -> str:
            raise exc

        monkeypatch.setattr(pod_cli, "spawn_here", _SPAWN_HERE)
        monkeypatch.setattr(repository, "_repo", _no_repo)
        monkeypatch.setattr(runtime, "_warm_build_path", AsyncMock())
        monkeypatch.setattr(runtime, "_find_cli", lambda: ["kirocrew"])
        monkeypatch.setattr(runtime, "_run_cmd", ran)
        return {"exc": exc, "ran": ran}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "no_checkout", list(_NO_CHECKOUT.values()), ids=list(_NO_CHECKOUT), indirect=True
    )
    @pytest.mark.parametrize("caller", ["dev-fleet", ""], ids=["app token", "owner"])
    async def test_it_answers_409_repo_unavailable(self, no_checkout, caller) -> None:
        client = await _client(_make_app(caller))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert resp.status == 409
            assert await resp.json() == {
                "ok": False,
                "code": "repo_unavailable",
                "error": str(no_checkout["exc"]),
            }
        finally:
            await client.close()
        no_checkout["ran"].assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "no_checkout", list(_NO_CHECKOUT.values()), ids=list(_NO_CHECKOUT), indirect=True
    )
    async def test_its_answer_is_the_one_pod_up_gives(self, no_checkout, monkeypatch) -> None:
        exc = no_checkout["exc"]

        class _Ops:
            async def _pod_up(self, name: str, **_limits: Any) -> dict[str, Any]:
                raise exc

        monkeypatch.setattr(agent_pod_api, "_ops", lambda: _Ops())
        pod_up = await agent_pod_api.pod_up_response({"worktree": "wt-a"})
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post(
                "/api/apps/dev-fleet/pod-relay", json={"args": ["ls", "--json"], "timeout": 30}
            )
            assert (resp.status, await resp.json()) == (pod_up.status, json.loads(pod_up.text))
        finally:
            await client.close()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "no_checkout", list(_NO_CHECKOUT.values()), ids=list(_NO_CHECKOUT), indirect=True
    )
    @pytest.mark.parametrize("call", ["down", "logs"])
    async def test_a_stop_or_log_read_finds_no_record_and_is_refused(
        self, no_checkout, audit_rows, tmp_path, call
    ) -> None:
        """With no usable checkout there is no worktree record, so no pod is this fleet's."""
        checkout = str(tmp_path / "repo" / ".worktrees" / "wt-a")
        body = _down("wt-a", checkout) if call == "down" else _logs("wt-a")
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-relay", json=body)
            assert resp.status == 403
            assert (await resp.json())["code"] == "not_this_fleets_worktree"
        finally:
            await client.close()
        no_checkout["ran"].assert_not_awaited()
        assert _relay_rows(audit_rows) == [_NOT_THIS_FLEETS_ROW]


class TestThePagePodRoutes:
    @pytest.fixture
    def verbs(self, monkeypatch) -> list[tuple[str, dict[str, Any]]]:
        calls: list[tuple[str, dict[str, Any]]] = []
        # The page's Restart has a verb of its own: the agent tool's refuses on Windows.
        responses = {
            "up": "pod_up_response",
            "restart": "page_pod_restart_response",
            "down": "pod_down_response",
        }
        for verb, attr in responses.items():

            async def _respond(body, verb=verb):
                calls.append((verb, body))
                return web.json_response({"ok": True})

            monkeypatch.setattr(agent_pod_api, attr, _respond)
        return calls

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["up", "restart", "down"])
    async def test_the_owner_runs_the_agent_verb(self, gates, verbs, verb) -> None:
        client = await _client(_make_app(""))
        try:
            resp = await client.post(f"/api/apps/dev-fleet/pod-{verb}", json={"name": "wt-a"})
            assert resp.status == 200 and (await resp.json())["ok"] is True
        finally:
            await client.close()
        assert verbs == [(verb, {"worktree": "wt-a"})]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["up", "restart", "down"])
    async def test_an_app_token_is_refused(self, gates, verbs, verb) -> None:
        client = await _client(_make_app("dev-fleet"))
        try:
            resp = await client.post(f"/api/apps/dev-fleet/pod-{verb}", json={"name": "wt-a"})
            assert resp.status == 403
        finally:
            await client.close()
        assert verbs == []

    @pytest.mark.asyncio
    async def test_on_windows_the_page_restart_runs_and_the_agent_tool_still_refuses(
        self, gates, monkeypatch
    ) -> None:
        """The button's down-then-up is the one Windows restart (``_pod_restart``); the
        agent tool promises the pod's home is kept, so it still refuses before any work."""
        ran: list[str] = []

        class _Ops:
            async def _pod_restart(self, name: str, **_limits: Any) -> dict[str, Any]:
                ran.append(name)
                return {"ok": True, "port": 7913}

        monkeypatch.setattr(agent_pod_api, "IS_WINDOWS", True)
        monkeypatch.setattr(agent_pod_api, "_ops", lambda: _Ops())
        client = await _client(_make_app(""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-restart", json={"name": "wt-a"})
            assert resp.status == 200 and (await resp.json())["ok"] is True
        finally:
            await client.close()
        assert ran == ["wt-a"]

        refused = await agent_pod_api.pod_restart_response({"worktree": "wt-a"})
        assert refused.status == 409
        assert json.loads(refused.text)["code"] == "pod_restart_unsupported"
        assert ran == ["wt-a"]

    @pytest.mark.asyncio
    async def test_no_owner_enable_grant_means_no_start(self, gates, verbs, monkeypatch) -> None:
        monkeypatch.setattr(
            "kiro_crew.apps.builtins.dev_fleet.agent_pod_api.host_exec_granted", lambda: False
        )
        client = await _client(_make_app(""))
        try:
            resp = await client.post("/api/apps/dev-fleet/pod-up", json={"name": "wt-a"})
            assert resp.status != 200
        finally:
            await client.close()
        assert verbs == []


# --- the backend's client ---


@pytest.mark.asyncio
async def test_the_broker_relays_with_its_app_token() -> None:
    seen: dict[str, Any] = {}

    async def _token(request: web.Request) -> web.Response:
        return web.json_response({"token": "app-tok", "expires_in": 3600})

    async def _relay(request: web.Request) -> web.Response:
        seen["token"] = request.query.get("token")
        seen["body"] = await request.json()
        return web.json_response({"rc": 0, "stdout": "[]", "stderr": ""})

    app = web.Application()
    app.router.add_post("/api/apps/dev-fleet/token", _token)
    app.router.add_post("/api/apps/dev-fleet/pod-relay", _relay)
    server = TestServer(app)
    await server.start_server()
    broker = pointer_broker.GatewayPointerBroker(
        origin=str(server.make_url("")).rstrip("/"), app_secret="s"
    )
    try:
        assert await broker.pod_relay(["ls", "--json"], 30) == (0, "[]", "")
    finally:
        await broker.aclose()
        await server.close()
    assert seen == {"token": "app-tok", "body": {"args": ["ls", "--json"], "timeout": 30}}


@pytest.mark.asyncio
async def test_a_bad_relay_answer_is_no_answer() -> None:
    async def _token(request: web.Request) -> web.Response:
        return web.json_response({"token": "app-tok", "expires_in": 3600})

    async def _relay(request: web.Request) -> web.Response:
        return web.json_response({"rc": "0"})

    app = web.Application()
    app.router.add_post("/api/apps/dev-fleet/token", _token)
    app.router.add_post("/api/apps/dev-fleet/pod-relay", _relay)
    server = TestServer(app)
    await server.start_server()
    broker = pointer_broker.GatewayPointerBroker(
        origin=str(server.make_url("")).rstrip("/"), app_secret="s"
    )
    try:
        rc, stdout, _stderr = await broker.pod_relay(["ls", "--json"], 30)
    finally:
        await broker.aclose()
        await server.close()
    assert rc == -1 and stdout == ""


@pytest.mark.asyncio
async def test_a_refused_stop_is_no_answer(no_relay) -> None:
    """The gateway's 403 for a stop that is not this fleet's: one fresh token, then no answer.

    The backend never reads it as a stop that ran, nor as a pod that is gone.
    """
    exchanges: list[str] = []
    relayed: list[tuple[str | None, dict[str, Any]]] = []

    async def _token(request: web.Request) -> web.Response:
        exchanges.append(f"app-tok-{len(exchanges)}")
        return web.json_response({"token": exchanges[-1], "expires_in": 3600})

    async def _relay(request: web.Request) -> web.Response:
        relayed.append((request.query.get("token"), await request.json()))
        return web.json_response(
            {
                "ok": False,
                "code": "not_this_fleets_worktree",
                "error": "the checkout is not this fleet's worktree of that name",
            },
            status=403,
        )

    app = web.Application()
    app.router.add_post("/api/apps/dev-fleet/token", _token)
    app.router.add_post("/api/apps/dev-fleet/pod-relay", _relay)
    server = TestServer(app)
    await server.start_server()
    broker = pointer_broker.GatewayPointerBroker(
        origin=str(server.make_url("")).rstrip("/"), app_secret="s"
    )
    pod_cli.install_relay(broker.pod_relay)
    try:
        with pytest.raises(pod_cli.PodCliError) as caught:
            await pod_cli.down("wt-a", "/elsewhere/wt-a", timeout=60)  # flake-ok: a fake relay arg
    finally:
        await broker.aclose()
        await server.close()
    assert caught.value.refused is False
    assert [token for token, _body in relayed] == exchanges == ["app-tok-0", "app-tok-1"]


# --- the user manager stays reachable for pod unit calls only ---


@pytest.mark.parametrize(
    "args, keeps",
    [
        (["up", "wt-a", "--json"], True),
        (["restart", "wt-a", "--json"], True),
        (["down", "wt-a", "--json"], True),
        (["status", "wt-a", "--json"], True),
        (["ls", "--json"], True),
        (["up", "wt-a", "--json", "--provision"], False),
        (["provision", "wt-a"], False),
        (["logs", "wt-a", "--json", "-n", "50"], True),
        ([], False),
    ],
)
def test_only_pod_unit_calls_keep_the_user_manager(args: list[str], keeps: bool) -> None:
    assert pod_cli.keeps_session_services(args) is keeps


def _spawn_with_the_keyword(seen: list[dict[str, Any]]):
    """A stand-in with the exact signature of a core whose spawn takes the keyword."""

    async def sandboxed_argv_async(cmd, mode="standard", *, env=None, keep_session_services=False):
        seen.append({"mode": mode, "env": env, "keep_session_services": keep_session_services})
        raise RuntimeError("stop before the spawn")

    return sandboxed_argv_async


def _spawn_without_the_keyword(seen: list[dict[str, Any]]):
    """A stand-in with the exact signature of a core whose spawn has no such keyword.

    It accepts no other keyword, so a call that passes one raises ``TypeError`` here as
    it would on that core.
    """

    async def sandboxed_argv_async(cmd, mode="standard", *, env=None):
        seen.append({"mode": mode, "env": env})
        raise RuntimeError("stop before the spawn")

    return sandboxed_argv_async


@pytest.mark.asyncio
@pytest.mark.parametrize("keep", [True, False])
async def test_a_core_whose_spawn_takes_the_keyword_is_asked_only_on_a_pod_unit_call(
    monkeypatch, keep: bool
) -> None:
    from kiro_crew.apps.builtins.dev_fleet import runtime

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(runtime, "sandboxed_argv_async", _spawn_with_the_keyword(seen))
    rc, _out, err = await runtime._run_cmd(["/bin/true"], keep_session_services=keep)
    assert rc == -1 and "sandbox unavailable" in err
    assert seen[0]["keep_session_services"] is keep


@pytest.mark.asyncio
@pytest.mark.parametrize("keep", [True, False])
async def test_a_core_whose_spawn_lacks_the_keyword_is_never_passed_it(
    monkeypatch, keep: bool
) -> None:
    """Whatever App Kit level it reports: a level is no proof the keyword shipped."""
    from kiro_crew.apps.builtins.dev_fleet import runtime

    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(runtime, "sandboxed_argv_async", _spawn_without_the_keyword(seen))
    rc, _out, err = await runtime._run_cmd(["/bin/true"], keep_session_services=keep)
    assert rc == -1 and "sandbox unavailable" in err
    assert seen == [{"mode": seen[0]["mode"], "env": seen[0]["env"]}]


def test_an_unreadable_signature_leaves_the_keyword_out(monkeypatch) -> None:
    from kiro_crew.apps.builtins.dev_fleet import runtime

    def _unreadable(obj):
        raise ValueError("no signature")

    monkeypatch.setattr(runtime.inspect, "signature", _unreadable)
    assert runtime._spawn_takes_keep_session_services() is False
