"""Dev Fleet's pod trust on its sealed record, and the one copy of the file it replaced.

``test_app_sealed_record.py`` pins the seam (``ctx.sealed_record``,
``backend_sdk.read_sealed_record``) for any app and runs a model of the app's record
steps against it. The copy of the old record is the copy's own code, so its
cases run here, against the copy's ``pod_trust.py`` and the real seam, in the isolated
data home the conftest gives each test:

* a sealed record that cannot be read reads as ``{}``, never as "no record": only a
  host with neither the record nor the old file gets the baseline, which writes ``{}``
  in every order of the owner's grant and the hooks, and reads no grant;
* the old ``dev-fleet.pod-trust.json`` is copied before the baseline, on each path that
  reaches it, and is never written or deleted;
* its start states: an empty record, a registered checkout, an unreadable file, a link;
* a host whose old record was empty never comes to trust a discovered checkout nobody
  registered after the update, which is the widening the copy exists to prevent.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from dev_fleet_host_fixtures import audit_rows_fixture  # noqa: F401 - fixture
from dev_fleet_host_fixtures import gateway_ctx_fixture  # noqa: F401 - fixture

from kiro_crew.apps.builtins.dev_fleet import (
    _host,
    agent_pod_api,
    gateway_hooks,
    pod_trust,
    repository,
    thread_pool,
)
from kiro_crew.apps.host_exec_grants import grant_host_exec

REFUSED = "not one you registered"
WRITE = "dev-fleet.sealed_record.write"


@pytest.fixture(autouse=True)
def _rows(audit_rows: list[dict]) -> list[dict]:
    """Each sealed record write's Security Event Log rows, captured, not logged."""
    return audit_rows


@pytest.fixture
def discovered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A main checkout Dev Fleet only discovered: not configured, not the one it runs from."""
    main = tmp_path / "main"
    main.mkdir()
    monkeypatch.setattr(repository, "_repo", lambda: str(main))
    monkeypatch.setattr(repository, "MAIN_REPO_INFERRED", True)
    monkeypatch.setattr(repository, "_own_source_checkout", lambda: None)
    monkeypatch.setattr(repository, "_configured_main_repo", lambda: "")
    monkeypatch.setattr(repository, "ensure_main_repo_discovered", AsyncMock())
    monkeypatch.setattr(thread_pool, "start_blocking_executor", lambda: None)
    return main


def _grants(ctx: Any) -> Path:
    return Path(ctx.data_home) / "host-exec-grants"


def _legacy(ctx: Any) -> Path:
    return _grants(ctx) / "dev-fleet.pod-trust.json"


def _record(ctx: Any) -> Path:
    return _grants(ctx) / "dev-fleet.record.json"


def _link_or_skip(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"cannot create a file link here: {exc}")


def _plant_legacy(ctx: Any, state: str, checkout: Path, tmp_path: Path) -> None:
    """The old record in one of its start states. A link points at a file that would
    register *checkout* if it were followed."""
    _grants(ctx).mkdir(parents=True, exist_ok=True)
    registered = json.dumps({"checkout": str(checkout)}, sort_keys=True, indent=1)
    if state == "link":
        planted = tmp_path / "planted.json"
        planted.write_text(registered, encoding="utf-8")
        _link_or_skip(planted, _legacy(ctx))
        return
    data = {"empty": "{}", "checkout": registered, "unreadable": "{not json"}[state]
    _legacy(ctx).write_text(data, encoding="utf-8")


def _snapshot(path: Path) -> tuple[Any, ...]:
    """What is at *path*: a link's target, a folder, or a file's bytes, with its stat."""
    info = os.lstat(path)
    if os.path.islink(path):
        body: Any = os.readlink(path)
    else:
        body = "folder" if path.is_dir() else path.read_bytes()
    return (body, info.st_ino, info.st_size, info.st_mtime_ns)


def _writes(rows: list[dict]) -> list[tuple[str, str]]:
    return [(r["caller"], r["outcome"]) for r in rows if r["operation"] == WRITE]


async def _starts() -> bool:
    refusal = await pod_trust.start_refusal("wt")
    assert refusal is None or REFUSED in refusal, refusal
    return refusal is None


# ── the record is the sealed record, and "cannot read" is never "none" ──────


@pytest.mark.asyncio
async def test_a_first_run_with_neither_record_writes_the_empty_one(gateway_ctx, discovered, _rows):
    grant_host_exec("dev-fleet")  # an enable mints the grant before the hooks run

    gateway_hooks.register_routes(gateway_ctx)
    await gateway_hooks.on_startup(gateway_ctx)

    assert gateway_ctx.sealed_record.read() == {}
    assert await _starts() is False
    assert not _legacy(gateway_ctx).exists(), "the old file is never written"
    assert _writes(_rows) == [("app:dev-fleet", "allowed")]


#: Orders of the owner's grant, the two hooks and an agent verb on a host with neither
#: record: each ends at the empty record, written once.
_ORDERS = {
    "grant first": ("grant", "routes", "startup", "verb"),
    "grant after the routes hook": ("routes", "grant", "startup", "verb"),
    "grant after the startup hook": ("routes", "startup", "grant", "verb"),
    "a verb before the startup hook": ("grant", "routes", "verb", "startup"),
    "a verb before either hook": ("grant", "verb", "routes", "startup"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("order", list(_ORDERS.values()), ids=list(_ORDERS))
async def test_every_order_on_the_real_seam_ends_empty(order, gateway_ctx, discovered, _rows):
    for step in order:
        if step == "grant":
            grant_host_exec("dev-fleet")
        elif step == "routes":
            gateway_hooks.register_routes(gateway_ctx)
        elif step == "startup":
            await gateway_hooks.on_startup(gateway_ctx)
        else:
            await agent_pod_api._run_op(AsyncMock(return_value={"ok": True}))

    assert gateway_ctx.sealed_record.read() == {}
    assert await _starts() is False
    assert _writes(_rows) == [("app:dev-fleet", "allowed")]


@pytest.mark.asyncio
@pytest.mark.parametrize("plant", ["corrupt", "array", "link", "folder"])
async def test_an_unreadable_record_reads_as_empty_and_nothing_replaces_it(
    plant, gateway_ctx, discovered, tmp_path, _rows
):
    """``SealedRecordUnreadable`` is ``{}``: the old file is not read over it, nothing is
    written over it, and the record is left as it is."""
    _plant_legacy(gateway_ctx, "checkout", discovered, tmp_path)
    record = _record(gateway_ctx)
    if plant == "link":
        planted = tmp_path / "record.json"
        planted.write_text(json.dumps({"checkout": str(discovered)}), encoding="utf-8")
        _link_or_skip(planted, record)
    elif plant == "folder":
        record.mkdir()
    else:
        record.write_text({"corrupt": "{not json", "array": "[1, 2]"}[plant], encoding="utf-8")
    before = _snapshot(record)
    grant_host_exec("dev-fleet")

    gateway_hooks.register_routes(gateway_ctx)
    await gateway_hooks.on_startup(gateway_ctx)

    assert pod_trust._read_store() == {}
    assert await _starts() is False
    assert _snapshot(record) == before
    assert _writes(_rows) == []


def test_the_spawned_backend_reads_the_record_the_gateway_wrote(
    gateway_ctx, discovered, monkeypatch
):
    gateway_ctx.sealed_record.write({"checkout": str(discovered)})
    monkeypatch.setattr(_host, "_ctx", None)
    monkeypatch.setenv("KIROCREW_APP_NAME", "dev-fleet")

    assert pod_trust._read_store() == {"checkout": str(discovered)}
    with pytest.raises(PermissionError):
        _host.write_record({})
    monkeypatch.delenv("KIROCREW_APP_NAME")
    assert pod_trust._read_store() == {}, "a process the gateway did not name trusts nothing"


def test_with_no_context_the_baseline_writes_nothing(gateway_ctx, monkeypatch, _rows):
    monkeypatch.setattr(_host, "_ctx", None)
    monkeypatch.delenv("KIROCREW_APP_NAME", raising=False)

    pod_trust.mark_fresh_baseline()

    assert not _record(gateway_ctx).exists()
    assert _writes(_rows) == []


# ── the copy of the old record ──────────────────────────────────────────────

#: Each start state of the old record: what the sealed record holds after the update
#: (``None`` for the registered checkout), and whether the discovered checkout starts.
_STATES: dict[str, tuple[dict[str, str] | None, bool]] = {
    "empty": ({}, False),
    "checkout": (None, True),
    "unreadable": ({}, False),
    "link": ({}, False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", sorted(_STATES))
async def test_an_update_copies_each_old_state_and_leaves_the_file_alone(
    state, gateway_ctx, discovered, tmp_path, _rows
):
    _plant_legacy(gateway_ctx, state, discovered, tmp_path)
    before = _snapshot(_legacy(gateway_ctx))
    grant_host_exec("dev-fleet")  # on before the update

    gateway_hooks.register_routes(gateway_ctx)
    await gateway_hooks.on_startup(gateway_ctx)

    copied, starts = _STATES[state]
    expected = {"checkout": str(discovered)} if copied is None else copied
    assert gateway_ctx.sealed_record.read() == expected
    assert await _starts() is starts
    assert _snapshot(_legacy(gateway_ctx)) == before, "never written"
    names = sorted(p.name for p in _grants(gateway_ctx).iterdir())
    assert names == ["dev-fleet", "dev-fleet.pod-trust.json", "dev-fleet.record.json"]
    assert _writes(_rows) == [("app:dev-fleet", "allowed")], "copied once, never written over"


@pytest.mark.asyncio
async def test_an_empty_baseline_never_comes_to_trust_a_discovered_checkout(
    gateway_ctx, discovered, tmp_path
):
    """The old gateway started with Dev Fleet off and left the empty record, then the
    owner turned it on: the grant is there and no discovered checkout is registered.
    After the update there is no sealed record; the copy carries the empty record over,
    and every later start and agent verb keeps the discovered checkout refused."""
    _plant_legacy(gateway_ctx, "empty", discovered, tmp_path)
    grant_host_exec("dev-fleet")

    for _ in range(2):  # two gateway starts after the update
        gateway_hooks.register_routes(gateway_ctx)
        await gateway_hooks.on_startup(gateway_ctx)
        await agent_pod_api._run_op(AsyncMock(return_value={"ok": True}))
        assert await _starts() is False

    assert gateway_ctx.sealed_record.read() == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entry, granted, state",
    [
        ("routes hook", False, "checkout"),
        ("routes hook", True, "empty"),
        ("startup hook", True, "empty"),
        ("agent verb", True, "empty"),
    ],
)
async def test_each_path_to_the_record_copies_first(
    entry, granted, state, gateway_ctx, discovered, tmp_path
):
    """The routes hook (the dashboard enable path among its callers), the startup hook and
    every agent verb reach the baseline. Each alone copies the old record before the
    baseline reads the record, so none answers as if none existed: a registered checkout
    is kept, and nothing else is recorded."""
    _plant_legacy(gateway_ctx, state, discovered, tmp_path)
    before = _snapshot(_legacy(gateway_ctx))
    if granted:
        grant_host_exec("dev-fleet")

    if entry == "routes hook":
        gateway_hooks.register_routes(gateway_ctx)
    elif entry == "startup hook":
        await gateway_hooks.on_startup(gateway_ctx)
    else:
        await agent_pod_api._run_op(AsyncMock(return_value={"ok": True}))

    expected = {"checkout": str(discovered)} if state == "checkout" else {}
    assert gateway_ctx.sealed_record.read() == expected
    assert await _starts() is (state == "checkout")
    assert _snapshot(_legacy(gateway_ctx)) == before


@pytest.mark.asyncio
async def test_the_copy_never_replaces_a_sealed_record(gateway_ctx, discovered, tmp_path, _rows):
    other = tmp_path / "other"
    other.mkdir()
    gateway_ctx.sealed_record.write({"checkout": str(other)})
    _plant_legacy(gateway_ctx, "checkout", discovered, tmp_path)
    grant_host_exec("dev-fleet")
    _rows.clear()

    gateway_hooks.register_routes(gateway_ctx)
    await gateway_hooks.on_startup(gateway_ctx)

    assert gateway_ctx.sealed_record.read() == {"checkout": str(other)}
    assert await _starts() is False
    assert _writes(_rows) == []


@pytest.mark.asyncio
async def test_a_copy_that_does_not_land_keeps_every_answer(
    gateway_ctx, discovered, tmp_path, monkeypatch
):
    """Every read falls back to the old file until the copy lands, and the next step
    copies it again."""
    _plant_legacy(gateway_ctx, "empty", discovered, tmp_path)
    grant_host_exec("dev-fleet")

    def _full(data: dict) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(pod_trust, "_write_store", _full)
        pod_trust.mark_fresh_baseline()
        await pod_trust.ensure_baseline()
        assert pod_trust._read_store() == {}
        assert await _starts() is False
    assert not _record(gateway_ctx).exists()

    await pod_trust.ensure_baseline()
    assert gateway_ctx.sealed_record.read() == {}
    assert await _starts() is False
