"""``ctx.mcp_inventory`` (seam level 25): the operator's MCP names and a consent-checked probe.

What is pinned, per ruling D7 A ("declare, then grant by scope"): the capability exists
only for a manifest that declares ``permissions.mcpInventory`` as the literal ``true``,
and every call re-reads that declaration and the owner's sealed enable; the read answers
server and tool names only, so a credential in a server's environment, arguments, URL or
headers never reaches it; a probe runs only for a server of the inventory that no MCP
scope switches off, refuses when a scope cannot be read, and starts nothing when it
refuses; every call writes one Security Event Log row under ``app:<name>``; and the grant
is shown at install, disclosed before a store install and held to the wheel copy at
adoption.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.apps import host_exec_grants, manager
from kiro_crew.apps import mcp_inventory_sdk as inv
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.mcp_discovery import SCOPE_KIRO_GLOBAL, SCOPE_KIROCREW
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "inventory-app"

#: Credential-shaped values planted in every place a server's launch can carry one.
_ENV_SECRET = github_classic(seed=11)
_ARG_SECRET = github_classic(seed=12)
_HEADER_SECRET = aws_secret(seed=13)


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, Any]:
    """The app declares the grant and the owner's enable marker stands; both switchable."""
    state: dict[str, Any] = {"declares": True, "enabled": True}

    def _manifest(name: str) -> AppManifest | None:
        if name != APP:
            return None
        return AppManifest.from_dict(
            {
                "name": APP,
                "version": "1.0.0",
                "permissions": {"mcpInventory": True} if state["declares"] else {},
            }
        )

    monkeypatch.setattr(manager, "get_app_manifest", _manifest)
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda n: state["enabled"])
    return state


@pytest.fixture()
def scopes(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    """Discovery pointed at a temp store and Kiro global, with no agent config."""
    store = tmp_path / "crew" / "mcp.json"
    kiro_global = tmp_path / "kiro" / "settings" / "mcp.json"
    for path in (store, kiro_global):
        path.parent.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "project"))
    (tmp_path / "project" / "agents").mkdir(parents=True)
    (tmp_path / "project" / "agents" / "defaults.json").write_text('{"mcpServers": {}}')
    sources = ((store, SCOPE_KIROCREW), (kiro_global, SCOPE_KIRO_GLOBAL))
    monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_SOURCES", sources)
    monkeypatch.setattr("kiro_crew.mcp_discovery._MCP_JSON_PATHS", (store, kiro_global))
    monkeypatch.setattr("kiro_crew.mcp_discovery.Path.home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.mcp_discovery.kiro_agents_dir", lambda: tmp_path / "agents")
    kiro_global.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "notes": {
                        "command": "notes-server",
                        "args": ["--token", _ARG_SECRET],
                        "env": {"NOTES_TOKEN": _ENV_SECRET},
                    },
                    "search": {
                        "url": "https://mcp.example.test/mcp",
                        "headers": {"Authorization": f"Bearer {_HEADER_SECRET}"},
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    store.write_text('{"mcpServers": {}}', encoding="utf-8")
    return {"store": store, "global": kiro_global}


@pytest.fixture()
def probes(monkeypatch) -> list[Any]:
    """Record every probe the seam starts, answering with tools and an error text."""
    started: list[Any] = []

    async def _probe(server: Any) -> Any:
        started.append(server)
        server.tools = ["read_note", "", {"x": 1}, "write_note"]
        server.status = "ok"
        server.error = f"server said {_ENV_SECRET}"
        return server

    monkeypatch.setattr("kiro_crew.mcp_discovery.probe_server", _probe)
    return started


def _sdk() -> inv.McpInventorySDK:
    return inv.McpInventorySDK(APP)


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _no_secret(*values: Any) -> None:
    text = json.dumps([repr(v) for v in values], default=str)
    for secret in (_ENV_SECRET, _ARG_SECRET, _HEADER_SECRET, "notes-server", "mcp.example.test"):
        assert secret not in text


# ── the declaration ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value, declared", [(True, True), ("true", False), (1, False), (None, False)]
)
def test_only_a_literal_true_declares_it(value, declared) -> None:
    perms = Permissions.from_dict({"mcpInventory": value})
    assert perms.mcpInventory is declared
    assert ("mcpInventory" in perms.to_dict()) is declared


def test_the_context_carries_it_only_for_a_declaring_manifest(tmp_path) -> None:
    sdk = build_app_context(APP, tmp_path, permissions={"mcpInventory": True}).mcp_inventory
    assert isinstance(sdk, inv.McpInventorySDK)
    for perms in ({}, {"mcpInventory": "true"}, {"mcpInventory": False}):
        assert build_app_context(APP, tmp_path, permissions=perms).mcp_inventory is None


# ── the read ────────────────────────────────────────────────────────────────


def test_the_read_answers_names_and_tool_names_only(granted, scopes, rows) -> None:
    result = _run(_sdk().servers())
    assert result.refused == ""
    names = {s.name: s for s in result.servers}
    assert {"notes", "search"} <= set(names)
    assert {f.name for f in dataclasses.fields(inv.McpServerNames)} == {"name", "tools"}
    _no_secret(result, dataclasses.asdict(result), rows)
    assert rows[-1]["operation"] == "mcp_inventory_read"
    assert rows[-1]["outcome"] == "allowed" and rows[-1]["caller"] == f"app:{APP}"


def test_the_read_keeps_only_the_string_tool_names_of_each_row(granted, monkeypatch, rows) -> None:
    from kiro_crew.mcp_discovery import McpServerInfo

    row = McpServerInfo(
        name="notes",
        command="notes-server",
        args=["--token", _ARG_SECRET],
        env={"NOTES_TOKEN": _ENV_SECRET},
        tools=["read_note", "", {"x": 1}, "write_note"],
        error=f"server said {_ENV_SECRET}",
    )
    monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", lambda: [row])
    result = _run(_sdk().servers())
    assert result.servers == (inv.McpServerNames(name="notes", tools=("read_note", "write_note")),)
    _no_secret(result, rows)


@pytest.mark.parametrize(
    "declares, enabled, code",
    [(False, True, inv.NOT_DECLARED), (True, False, inv.NOT_ENABLED)],
)
def test_the_read_is_refused_and_recorded_without_the_grant(
    granted, scopes, rows, declares, enabled, code
) -> None:
    granted.update(declares=declares, enabled=enabled)
    result = _run(_sdk().servers())
    assert result == inv.McpInventory(refused=code)
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("mcp_inventory_read", "denied", code)
    ]


def test_a_grant_that_cannot_be_read_refuses(monkeypatch, scopes, rows) -> None:
    def _raise(name: str) -> None:
        raise OSError("manifest unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _raise)
    assert _run(_sdk().servers()).refused == inv.NOT_ENABLED
    assert rows[0]["outcome"] == "denied"


def test_an_inventory_that_cannot_be_read_answers_nothing(granted, monkeypatch, rows) -> None:
    def _raise() -> None:
        raise ValueError("broken")

    monkeypatch.setattr("kiro_crew.mcp_discovery.list_servers", _raise)
    assert _run(_sdk().servers()) == inv.McpInventory(refused=inv.INVENTORY_UNREADABLE)
    assert rows[0]["error"] == inv.INVENTORY_UNREADABLE


# ── the probe ───────────────────────────────────────────────────────────────


def test_a_probe_of_a_server_the_operator_turned_on_runs(granted, scopes, probes, rows) -> None:
    result = _run(_sdk().probe("notes"))
    assert result == inv.McpProbe(name="notes", tools=("read_note", "write_note"), status="ok")
    assert [p.name for p in probes] == ["notes"]
    _no_secret(result, rows)
    assert (rows[-1]["operation"], rows[-1]["outcome"]) == ("mcp_inventory_probe", "allowed")


def _assert_refused(result: inv.McpProbe, code: str, probes: list, rows: list) -> None:
    assert result.refused == code and result.tools == () and result.status == ""
    assert probes == []
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("mcp_inventory_probe", "denied", code)
    ]


@pytest.mark.parametrize(
    "store_servers, code",
    [
        ({"notes": {"disabled": True}}, inv.SERVER_DISABLED),
        ({"notes": {"disabled": "false"}}, inv.SERVER_DISABLED),
        ({"notes": None}, inv.CONSENT_UNKNOWN),
    ],
)
def test_a_server_switched_off_in_any_scope_is_never_started(
    granted, scopes, probes, rows, store_servers, code
) -> None:
    scopes["store"].write_text(json.dumps({"mcpServers": store_servers}), encoding="utf-8")
    _assert_refused(_run(_sdk().probe("notes")), code, probes, rows)


def test_a_switch_under_the_raw_key_of_an_aliased_server_counts(
    granted, scopes, probes, rows
) -> None:
    scopes["global"].write_text(
        json.dumps({"mcpServers": {"npm:@scope/notes": {"command": "notes-server"}}}),
        encoding="utf-8",
    )
    scopes["store"].write_text(
        json.dumps({"mcpServers": {"npm:@scope/notes": {"disabled": True}}}), encoding="utf-8"
    )
    _assert_refused(_run(_sdk().probe("scope-notes")), inv.SERVER_DISABLED, probes, rows)


@pytest.mark.parametrize(
    "content",
    ["{not json", "[1, 2]", '{"mcpServers": ["notes"]}'],
)
def test_a_scope_that_cannot_be_read_leaves_consent_unknown(
    granted, scopes, probes, rows, content
) -> None:
    scopes["store"].write_text(content, encoding="utf-8")
    _assert_refused(_run(_sdk().probe("notes")), inv.CONSENT_UNKNOWN, probes, rows)


def test_a_server_not_in_the_inventory_is_not_found(granted, scopes, probes, rows) -> None:
    _assert_refused(_run(_sdk().probe("ghost")), inv.SERVER_NOT_FOUND, probes, rows)


@pytest.mark.parametrize("name", ["", "   ", "x" * (inv.MAX_SERVER_NAME_CHARS + 1), None, 7])
def test_a_name_it_cannot_probe_is_refused(granted, scopes, probes, rows, name) -> None:
    _assert_refused(_run(_sdk().probe(name)), inv.INVALID_NAME, probes, rows)


@pytest.mark.parametrize(
    "declares, enabled, code",
    [(False, True, inv.NOT_DECLARED), (True, False, inv.NOT_ENABLED)],
)
def test_a_probe_without_the_grant_starts_nothing(
    granted, scopes, probes, rows, declares, enabled, code
) -> None:
    granted.update(declares=declares, enabled=enabled)
    _assert_refused(_run(_sdk().probe("notes")), code, probes, rows)


def test_a_second_probe_of_the_same_server_is_refused_while_one_runs(
    granted, scopes, monkeypatch, rows
) -> None:
    async def _scenario() -> tuple[inv.McpProbe, inv.McpProbe]:
        started = asyncio.Event()
        release = asyncio.Event()

        async def _slow(server: Any) -> Any:
            started.set()
            await release.wait()
            server.status = "ok"
            return server

        monkeypatch.setattr("kiro_crew.mcp_discovery.probe_server", _slow)
        first = asyncio.ensure_future(_sdk().probe("notes"))
        await asyncio.wait_for(started.wait(), FALLBACK_TIMEOUT_SECS)
        second = await _sdk().probe("notes")
        release.set()
        return await asyncio.wait_for(first, FALLBACK_TIMEOUT_SECS), second

    first, second = asyncio.run(_scenario())
    assert first.status == "ok" and first.refused == ""
    assert second.refused == inv.PROBE_IN_PROGRESS
    assert "notes" not in inv._PROBING


def _lock_that_runs(monkeypatch, on_enter) -> None:
    """``same_process_lock`` that runs *on_enter* once taken, as a change landing during the wait."""
    import contextlib

    @contextlib.asynccontextmanager
    async def _lock(server: Any):
        on_enter()
        yield

    monkeypatch.setattr("kiro_crew.mcp_discovery.same_process_lock", _lock)


def test_a_consent_withdrawn_while_the_probe_waits_starts_nothing(
    granted, scopes, probes, rows, monkeypatch
) -> None:
    store = scopes["store"]
    _lock_that_runs(
        monkeypatch,
        lambda: store.write_text('{"mcpServers": {"notes": {"disabled": true}}}', encoding="utf-8"),
    )
    _assert_refused(_run(_sdk().probe("notes")), inv.SERVER_DISABLED, probes, rows)


def test_a_grant_withdrawn_while_the_probe_waits_starts_nothing(
    granted, scopes, probes, rows, monkeypatch
) -> None:
    _lock_that_runs(monkeypatch, lambda: granted.update(enabled=False))
    _assert_refused(_run(_sdk().probe("notes")), inv.NOT_ENABLED, probes, rows)


def test_a_launch_changed_while_the_probe_waits_starts_nothing(
    granted, scopes, probes, rows, monkeypatch
) -> None:
    def _switch() -> None:
        data = json.loads(scopes["global"].read_text(encoding="utf-8"))
        data["mcpServers"]["notes"]["command"] = "other-notes-server"
        scopes["global"].write_text(json.dumps(data), encoding="utf-8")

    _lock_that_runs(monkeypatch, _switch)
    _assert_refused(_run(_sdk().probe("notes")), inv.SERVER_CHANGED, probes, rows)


def test_a_probe_that_raises_answers_an_error_and_frees_the_name(
    granted, scopes, monkeypatch, rows
) -> None:
    async def _boom(server: Any) -> Any:
        raise RuntimeError(f"spawn failed with {_ENV_SECRET}")

    monkeypatch.setattr("kiro_crew.mcp_discovery.probe_server", _boom)
    result = _run(_sdk().probe("notes"))
    assert result == inv.McpProbe(name="notes", status="error")
    assert rows[-1]["outcome"] == "failed"
    _no_secret(result, rows)
    assert "notes" not in inv._PROBING


# ── shown at install, disclosed before it, held to the wheel copy ──────────


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def test_the_install_summary_names_it() -> None:
    summary = format_permissions_summary(_manifest(mcpInventory=True))
    assert "MCP:" in summary and "never their" in summary
    assert "MCP:" not in format_permissions_summary(_manifest())


def test_the_trust_prompt_discloses_it_before_install() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"mcpInventory": True}})
    assert disclosed is not None and disclosed["permissions"]["mcpInventory"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"mcpInventory": value}})
        assert "mcpInventory" not in ((disclosed or {}).get("permissions") or {})


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(mcpInventory=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(mcpInventory=True)) is None
    assert widening_refusal(_manifest(), _baseline(mcpInventory=True)) is None


def test_the_pin_tool_holds_the_grant_and_the_seam_at_level_twenty_five(
    monkeypatch, tmp_path
) -> None:
    from builtin_adoption_helpers import repository_manifest, write_tree
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    declared = repository_manifest(
        permissions={**repository_manifest()["permissions"], "mcpInventory": True}
    )
    tree = write_tree(tmp_path / "declared", declared)
    assert tool._seam_level_uses(tree)["app.json permissions.mcpInventory"] == 25
    source = "async def f(ctx):\n    return await ctx.mcp_inventory.servers()\n"
    tree = write_tree(tmp_path / "seam", repository_manifest(), {"backend/hooks.py": source})
    assert tool._seam_level_uses(tree)["ctx.mcp_inventory"] == 25
