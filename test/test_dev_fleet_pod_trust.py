"""A Dev Fleet pod starts only from a checkout the owner registered.

Every Dev Fleet start (dashboard Up and Restart, the ``pod_up`` / ``pod_restart``
tools) reaches ``worktree_ops_pods._pod_up_locked``, so these tests drive
``worktree_ops._pod_up`` with the CLI stubbed, real directories and an isolated data
home holding the sealed ``host-exec-grants/`` record. The refusal test imports nothing
new, so it runs red on a base without the gate.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.apps.builtins.dev_fleet import repository, runtime, worktree_ops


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
    cli = AsyncMock(return_value=(0, '{"port": 9999}', ""))
    monkeypatch.setattr(runtime, "_run_cmd", cli)
    return {"home": home, "main": main, "wt": wt, "cli": cli}


def _grant(home: Path) -> None:
    grants = home / "host-exec-grants"
    grants.mkdir(parents=True, exist_ok=True)
    (grants / "dev-fleet").write_text("", encoding="utf-8")


def _record(home: Path) -> Path:
    return home / "host-exec-grants" / "dev-fleet.pod-trust.json"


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

    assert await worktree_ops._pod_up("wt") == {"ok": True, "port": 9999}
    fleet["cli"].assert_awaited_once()


@pytest.mark.asyncio
async def test_the_checkout_the_gateway_runs_from_is_registered(fleet, monkeypatch):
    monkeypatch.setattr(repository, "_own_source_checkout", lambda: str(fleet["main"]))
    monkeypatch.setattr(repository, "_resolve_primary_checkout", lambda path: path)

    assert (await worktree_ops._pod_up("wt"))["ok"] is True


@pytest.mark.asyncio
async def test_an_upgraded_install_keeps_its_discovered_checkout(fleet, monkeypatch):
    """Dev Fleet on before the upgrade, no record yet: the first gateway call records
    today's checkout, so its pods keep starting with no new step."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    _grant(fleet["home"])
    pod_trust.mark_fresh_baseline()  # an upgraded start: the grant is there, no write
    assert not _record(fleet["home"]).exists()
    await pod_trust.adopt_existing()

    assert (await worktree_ops._pod_up("wt"))["ok"] is True
    # Adopted once: a different discovered checkout afterwards is not registered.
    other = fleet["main"].parent / "other"
    other.mkdir()
    monkeypatch.setattr(repository, "_repo", lambda: str(other))
    await pod_trust.adopt_existing()
    assert (await worktree_ops._pod_up("wt"))["ok"] is False


@pytest.mark.asyncio
async def test_a_first_enable_adopts_no_discovered_checkout(fleet):
    """A gateway start with Dev Fleet off leaves an empty record, so turning it on later
    (dashboard, or the CLI while the gateway is stopped) trusts nothing discovered."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    pod_trust.mark_fresh_baseline()
    _grant(fleet["home"])
    await pod_trust.adopt_existing()

    result = await worktree_ops._pod_up("wt")
    assert result["ok"] is False and "not one you registered" in result["error"]


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="POSIX permission bits")
def test_the_record_directory_is_created_owner_only(fleet):
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    pod_trust.mark_fresh_baseline()

    mode = stat.S_IMODE(os.stat(_record(fleet["home"]).parent).st_mode)
    assert mode & 0o077 == 0, oct(mode)


@pytest.mark.asyncio
async def test_the_start_pins_the_checkout_it_checked(fleet, monkeypatch):
    """With no pin the CLI resolves the name through git, where another worktree's
    branch can answer to it, so the start pins the checked path first."""
    from kiro_crew.apps.builtins.dev_fleet import live

    pinned: list[tuple[str, str]] = []
    monkeypatch.setattr(repository, "MAIN_REPO_INFERRED", False)
    monkeypatch.setattr(runtime, "_load_cfg", lambda: object())
    # Starts run in the gateway, which mints the pod's token; that mint is not under test.
    monkeypatch.setattr(live, "running_in_backend", lambda: False)
    monkeypatch.setattr(
        worktree_ops, "_mint_pod_token_locked", lambda cfg, name, checkout: {"ok": True}
    )
    monkeypatch.setattr(
        runtime.rt, "pin_checkout", lambda cfg, name, path: pinned.append((name, str(path)))
    )

    assert (await worktree_ops._pod_up("wt"))["ok"] is True
    assert pinned == [("wt", str(fleet["wt"]))]
    fleet["cli"].assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_baseline_write_keeps_a_first_enable_closed(fleet, monkeypatch):
    """The empty record could not be written while Dev Fleet was off; an enable later
    in the same process must still adopt no discovered checkout."""
    from kiro_crew.apps.builtins.dev_fleet import pod_trust

    def _full(data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(pod_trust, "_BASELINE_PENDING", False)
    with monkeypatch.context() as m:
        m.setattr(pod_trust, "_write_store", _full)
        pod_trust.mark_fresh_baseline()
    _grant(fleet["home"])
    await pod_trust.adopt_existing()

    result = await worktree_ops._pod_up("wt")
    assert result["ok"] is False and "not one you registered" in result["error"]


@pytest.mark.asyncio
async def test_a_windows_restart_is_refused_before_the_pod_is_taken_down(fleet, monkeypatch):
    """Windows restarts by down then up; a refused up must not leave the home reclaimed."""
    down = AsyncMock(return_value={"ok": True, "error": None})
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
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
