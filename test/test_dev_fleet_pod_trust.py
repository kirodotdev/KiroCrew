"""A Dev Fleet pod starts only from a checkout the owner registered.

Every Dev Fleet start (dashboard Up and Restart, the ``pod_up`` / ``pod_restart``
tools) reaches ``worktree_ops_pods._pod_up_locked``, so these tests drive
``worktree_ops._pod_up`` with the CLI stubbed, real directories and an isolated data
home holding the sealed ``host-exec-grants/`` record. The refusal test imports nothing
new, so it runs red on a base without the gate.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from dev_fleet_host_fixtures import audit_rows_fixture  # noqa: F401 - fixture

from kiro_crew import platform_compat
from kiro_crew.apps.builtins.dev_fleet import repository, runtime, worktree_ops


@pytest.fixture(autouse=True)
def _sel_rows(audit_rows):
    """Each record write leaves a fail-closed Security Event Log row (the sealed record
    seam's), captured here rather than written to a log another test's home holds."""
    return audit_rows


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """A discovered main checkout, worktree ``wt``, a data home, and a stubbed CLI."""
    home = tmp_path / "home"
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    main = tmp_path / "main"
    main.mkdir()
    wt = tmp_path / "wt"
    wt.mkdir()
    monkeypatch.setattr(repository, "_repo", lambda: str(main))
    monkeypatch.setattr(repository, "MAIN_REPO_INFERRED", True)
    monkeypatch.setattr(repository, "_own_source_checkout", lambda: None)
    monkeypatch.setattr(repository, "_configured_main_repo", lambda: "")
    monkeypatch.setattr(
        repository, "_find_worktree", AsyncMock(return_value=({"path": str(wt)}, None))
    )
    monkeypatch.setattr(repository, "ensure_main_repo_discovered", AsyncMock())
    monkeypatch.setattr(worktree_ops, "_pod_checkout_guard", AsyncMock(return_value=None))
    monkeypatch.setattr(worktree_ops, "_WT_LOCKS", {})
    monkeypatch.setattr(worktree_ops, "_pod_env", lambda: {})
    monkeypatch.setattr(runtime, "_warm_build_path", AsyncMock())
    monkeypatch.setattr(runtime, "_find_cli", lambda: ["kirocrew"])
    monkeypatch.setattr(runtime, "_load_cfg", lambda: None)
    monkeypatch.setattr(runtime, "_POD_AVAILABLE", False)
    real = os.path.realpath(wt)
    cli = AsyncMock(return_value=(0, json.dumps({"port": 9999, "checkout": real}), ""))
    monkeypatch.setattr(runtime, "_run_cmd", cli)
    return {"home": home, "main": main, "wt": wt, "real": real, "cli": cli}


def _grant(home: Path) -> None:
    grants = home / "host-exec-grants"
    grants.mkdir(parents=True, exist_ok=True)
    (grants / "dev-fleet").write_text("", encoding="utf-8")


def _record(home: Path) -> Path:
    """The app's sealed record (``ctx.sealed_record``); ``test_app_sealed_record.py`` pins
    the copy of the file it replaced."""
    return home / "host-exec-grants" / "dev-fleet.record.json"


@pytest.mark.asyncio
async def test_a_discovered_checkout_nobody_registered_is_refused(fleet):
    result = await worktree_ops._pod_up("wt")

    assert result["ok"] is False
    assert "not one you registered" in result["error"]
    fleet["cli"].assert_not_awaited()


@pytest.mark.asyncio
async def test_a_checkout_the_owner_set_still_starts(fleet, monkeypatch):
    # dev_fleet.repo_path or KIROCREW_DEVFLEET_REPO named it.
    monkeypatch.setattr(repository, "MAIN_REPO_INFERRED", False)

    started = await worktree_ops._pod_up("wt")
    assert started == {"ok": True, "port": 9999, "checkout": fleet["real"]}
    fleet["cli"].assert_awaited_once()


@pytest.mark.asyncio
async def test_the_checkout_the_gateway_runs_from_is_registered(fleet, monkeypatch):
    monkeypatch.setattr(repository, "_own_source_checkout", lambda: str(fleet["main"]))
    monkeypatch.setattr(repository, "_resolve_primary_checkout", lambda path: path)

    assert (await worktree_ops._pod_up("wt"))["ok"] is True


@pytest.mark.asyncio
async def test_a_first_run_with_the_grant_already_there_trusts_nothing_discovered(fleet):
    """An enable mints the owner's grant before Dev Fleet's hooks run, so the first run
    finds the grant and no record; it still writes the empty one."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    _grant(fleet["home"])
    pod_trust.mark_fresh_baseline()
    assert pod_trust._read_store() == {}
    await pod_trust.ensure_baseline()

    result = await worktree_ops._pod_up("wt")
    assert result["ok"] is False and "not one you registered" in result["error"]
    fleet["cli"].assert_not_awaited()


@pytest.mark.asyncio
async def test_a_record_written_before_the_grant_stays_empty_after_it(fleet):
    """A wiring before the owner's grant lands leaves the empty record, and the grant
    changes nothing about it: turning Dev Fleet on trusts nothing discovered."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    pod_trust.mark_fresh_baseline()
    _grant(fleet["home"])
    await pod_trust.ensure_baseline()

    assert pod_trust._read_store() == {}
    result = await worktree_ops._pod_up("wt")
    assert result["ok"] is False and "not one you registered" in result["error"]


#: Orders of the owner's grant, the routes hook (``routes``), the startup hook
#: (``startup``) and a pod verb (``verb``) on a host with no record yet.
_ORDERS = {
    "grant, routes, startup": ("grant", "routes", "startup"),
    "routes, grant, startup": ("routes", "grant", "startup"),
    "grant, startup, routes": ("grant", "startup", "routes"),
    "grant, verb": ("grant", "verb"),
    "verb, grant, routes": ("verb", "grant", "routes"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("order", list(_ORDERS.values()), ids=list(_ORDERS))
async def test_every_order_of_the_grant_and_the_first_steps_ends_empty(fleet, order):
    from kiro_crew.apps.builtins.dev_fleet import agent_pod_api, pod_trust

    for step in order:
        if step == "grant":
            _grant(fleet["home"])
        elif step == "routes":
            pod_trust.mark_fresh_baseline()
        elif step == "startup":
            await pod_trust.ensure_baseline()
        else:
            assert await agent_pod_api._run_op(AsyncMock(return_value={"ok": True})) == {"ok": True}

    assert pod_trust._read_store() == {}
    result = await worktree_ops._pod_up("wt")
    assert result["ok"] is False and "not one you registered" in result["error"]
    fleet["cli"].assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", ["empty", "checkout"])
async def test_a_record_already_there_is_never_replaced(fleet, kept):
    """A record that exists, empty or naming a checkout, is kept as it is, with or
    without the grant."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    pod_trust._write_store({} if kept == "empty" else {"checkout": os.path.realpath(fleet["main"])})
    before = _record(fleet["home"]).read_bytes()

    pod_trust.mark_fresh_baseline()
    await pod_trust.ensure_baseline()
    _grant(fleet["home"])
    pod_trust.mark_fresh_baseline()
    await pod_trust.ensure_baseline()

    assert _record(fleet["home"]).read_bytes() == before
    assert (await worktree_ops._pod_up("wt"))["ok"] is (kept == "checkout")


@pytest.mark.asyncio
async def test_the_first_run_reads_no_grant(fleet, monkeypatch):
    """The grant cannot tell an enable from a later start, so the record step never asks."""
    from kiro_crew.apps.builtins.dev_fleet import _host, pod_trust

    def _read() -> bool:
        pytest.fail("the grant was read")

    monkeypatch.setattr(_host, "host_exec_granted", _read)
    monkeypatch.setattr(pod_trust, "host_exec_granted", _read, raising=False)

    pod_trust.mark_fresh_baseline()
    await pod_trust.ensure_baseline()

    assert pod_trust._read_store() == {}


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX permission bits")
def test_the_record_directory_is_created_owner_only(fleet):
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    pod_trust.mark_fresh_baseline()

    mode = stat.S_IMODE(os.stat(_record(fleet["home"]).parent).st_mode)
    assert mode & 0o077 == 0, oct(mode)


@pytest.mark.asyncio
async def test_the_start_pins_the_checkout_it_checked(fleet, monkeypatch):
    """With no pin the CLI resolves the name through git, where another worktree's
    branch can answer to it, so the start hands the CLI the checked path, resolved,
    to pin and boot under the pod's lock. Nothing pins it in process."""
    from kiro_crew.apps.builtins.dev_fleet import live, pointer_broker
    from kiro_crew.pod import runtime as pinned_rt

    monkeypatch.setattr(repository, "MAIN_REPO_INFERRED", False)
    monkeypatch.setattr(runtime, "_load_cfg", lambda: object())
    provider = pointer_broker.unconfigured_provider("not read here")
    monkeypatch.setattr(live, "_POINTER_PROVIDER", provider)
    monkeypatch.setattr(pinned_rt, "pin_checkout", lambda *_a: pytest.fail("pinned here"))

    assert (await worktree_ops._pod_up("wt"))["ok"] is True
    argv = fleet["cli"].await_args.args[0]
    assert argv[argv.index("--checkout") + 1] == fleet["real"]
    fleet["cli"].assert_awaited_once()


@pytest.mark.asyncio
async def test_a_first_write_that_does_not_land_keeps_the_start_closed(fleet, monkeypatch):
    """With no record the start registers nothing from it, and the next step writes the
    empty record once writes work again."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    def _full(data):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(pod_trust, "_write_store", _full)
        pod_trust.mark_fresh_baseline()
        _grant(fleet["home"])
        await pod_trust.ensure_baseline()
        assert pod_trust._read_store() is None
        result = await worktree_ops._pod_up("wt")
        assert result["ok"] is False and "not one you registered" in result["error"]

    await pod_trust.ensure_baseline()
    assert pod_trust._read_store() == {}
    result = await worktree_ops._pod_up("wt")
    assert result["ok"] is False and "not one you registered" in result["error"]
    fleet["cli"].assert_not_awaited()


def test_the_routes_hook_baseline_step_raises_no_error_of_any_type(fleet, monkeypatch):
    """The routes hook calls the step itself, so the step returns on a refusal that is
    neither ``OSError`` nor ``ValueError`` (the record writer's ``TypeError``), and no
    record is left."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    def _refused(data):
        raise TypeError("an app record is a dict (a JSON object)")

    monkeypatch.setattr(pod_trust, "_write_store", _refused)
    pod_trust.mark_fresh_baseline()

    assert pod_trust._read_store() is None


@pytest.mark.asyncio
async def test_a_windows_restart_is_refused_before_the_pod_is_taken_down(fleet, monkeypatch):
    """Windows restarts by down then up; a refused up must not leave the home reclaimed."""
    down = AsyncMock(return_value={"ok": True, "error": None})
    monkeypatch.setattr(worktree_ops, "IS_WINDOWS", True)
    monkeypatch.setattr(worktree_ops, "_pod_down", down)

    result = await worktree_ops._pod_restart("wt")

    assert result["ok"] is False and "not one you registered" in result["error"]
    down.assert_not_awaited()
    fleet["cli"].assert_not_awaited()


@pytest.mark.asyncio
async def test_setting_repo_path_after_discovery_registers_it_without_a_restart(fleet, monkeypatch):
    """Discovery latched the checkout as inferred; the refusal's remedy then names it
    in dev_fleet.repo_path, and the next start must accept it."""
    assert (await worktree_ops._pod_up("wt"))["ok"] is False
    monkeypatch.setattr(repository, "_configured_main_repo", lambda: str(fleet["main"]))
    monkeypatch.setattr(repository, "_resolve_primary_checkout", lambda path: path)

    assert (await worktree_ops._pod_up("wt"))["ok"] is True
