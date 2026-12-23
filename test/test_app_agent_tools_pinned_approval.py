"""A pinned former built-in's checkout, installed from a folder, lists the tools its owner approved.

A pinned name is a shipped name, and a record of it installed from a folder or a fork
is neither the built-in's nor adopted from the pin's repository, so no first-party
reader lists it. Such a record is third party (``apps/app_agent_tools.py``,
``_pinned_record_kind``): its tools list one by one once the owner approves each, in the namespace the wheel
vouches for that name (the pin row's frozen block), and a name the deny universe holds
for that same app is no clash. Everything else stays as it was: the adopted record keeps
the frozen ceiling, the built-in's record and every other app get nothing new.

The synthetic pin table names one app, ``fake-app``, whose deleted copy froze two tools
in the namespace ``fkp``. The last test reads the shipped table's Dev Fleet row.
"""

from __future__ import annotations

import copy
import functools
import json
from typing import Any

import pytest
from builtin_adoption_helpers import REPOSITORY
from pin_table_helpers import install_pins
from test_app_agent_tools_third_party import (  # noqa: F401 - autouse fixtures
    _APP,
    _OTHER,
    _REFUSED_CALLERS,
    _entries,
    _install,
    _manifest,
    _quiet_sel,
    _revoke_request,
    _stored,
    _tool,
    enable_calls,
    provenance,
    real_home,
    teammate,
    widened_ops,
)

from kiro_crew.apps import app_agent_tools
from kiro_crew.apps import manager as apps_manager
from kiro_crew.apps import manager_records
from kiro_crew.apps.agent_tool_grants import agent_tools_grant_row
from kiro_crew.apps.builtin_adoption_pins import frozen_limit_input, load_adoption_pins
from kiro_crew.apps.point_grants import grant_source

_NAMESPACE = "fkp"
_REAL_SHIPPED_TOOLS = app_agent_tools.shipped_tools
_REAL_LOAD_PINS = load_adoption_pins
#: The ``pinned`` fixture's floor monkeypatch. Every repoint of the pin table in this
#: file goes through it, never through a test's own ``monkeypatch``: that one is undone
#: after ``pinned`` puts the shipped table back, and the floor's cache refill would then
#: read the test's table, left unreadable for the next test on the worker.
_TABLE_PATCH: list[Any] = []


_FROZEN_BLOCK: dict[str, Any] = {
    "namespace": _NAMESPACE,
    "route": "agent-tools",
    "tools": [_tool("fkp_up"), _tool("fkp_ls")],
}


@pytest.fixture(autouse=True)
def pinned(tmp_path, _floor_monkeypatch, provenance):  # noqa: F811 - the imported fixture
    """Pin ``fake-app`` with a deleted copy that froze :data:`_FROZEN_BLOCK`, and read it."""
    row = {
        "name": _APP,
        "repository": REPOSITORY,
        "commit": "a" * 40,
        "version": "1.0.0",
        "treeSha256": "b" * 64,
        "archiveSha256": "c" * 64,
        "minAppSdkLevel": 4,
        "legacyNav": {"route": f"/{_APP}", "icon": "Box"},
        "deletedCopy": {"permissions": {}, "grants": {}, "agentTools": _FROZEN_BLOCK},
    }
    from kiro_crew.apps import builtin_adoption_pins as pins_mod

    shipped_path = pins_mod._PINS_PATH
    _TABLE_PATCH[:] = [_floor_monkeypatch]
    install_pins(_floor_monkeypatch, tmp_path / "adoption-pins.json", [row])
    # The real deny universe, read from the pin row: no wheel copy of the app ships.
    _floor_monkeypatch.setattr(app_agent_tools, "_shipped_first_party_roots", lambda: {})
    _floor_monkeypatch.setattr(app_agent_tools, "shipped_tools", _REAL_SHIPPED_TOOLS)
    _REAL_SHIPPED_TOOLS.cache_clear()
    yield
    _REAL_SHIPPED_TOOLS.cache_clear()
    # The shipped table back before the floor re-fills its cache, so the table this test
    # pinned is not the next test's answer.
    _floor_monkeypatch.setattr(pins_mod, "_PINS_PATH", shipped_path)
    _REAL_LOAD_PINS.cache_clear()


def _checkout_block(*extra: dict[str, Any]) -> dict[str, Any]:
    """The block a later checkout declares: one frozen tool re-described, plus *extra*."""
    return {
        "namespace": _NAMESPACE,
        "route": "agent-tools",
        "tools": [_tool("fkp_up", description="Start one item, faster."), *extra],
    }


def _set_record(name: str = _APP, **fields: str) -> None:
    record = apps_manager._read_installed(name, check_consent=False)
    assert record is not None
    for key, value in fields.items():
        setattr(record, key, value)
    apps_manager._write_installed(name, record)


def _third_party_names() -> list[str]:
    return [t.name for t in app_agent_tools.third_party_tools()]


def test_premise_the_pinned_name_is_shipped_and_frozen():
    assert {t.name for t in app_agent_tools.shipped_tools() if t.app == _APP} == {
        "fkp_up",
        "fkp_ls",
    }
    assert app_agent_tools._pinned_namespace(_APP) == _NAMESPACE


def test_a_folder_install_of_a_pinned_name_lists_only_what_the_owner_approved():
    block = _checkout_block(_tool("fkp_host_ls"))
    _install(_APP, block, approve=[])
    _set_record(origin="local", source="/home/someone/checkout")

    assert app_agent_tools.is_third_party(_APP)
    assert _third_party_names() == []
    row = agent_tools_grant_row(_APP, {"name": _APP, "agentTools": block})
    assert [r["name"] for r in row["agentToolsGrant"]["staged"]] == ["fkp_up", "fkp_host_ls"]

    entries = _entries(_APP, block)
    _install(_APP, block, approve=entries[1:])
    _set_record(origin="local", source="/home/someone/checkout")
    assert _third_party_names() == ["fkp_host_ls"]
    _install(_APP, block, approve=entries)
    _set_record(origin="local", source="/home/someone/checkout")
    assert _third_party_names() == ["fkp_up", "fkp_host_ls"]
    tool = app_agent_tools.declared_tool("fkp_up")
    assert tool is not None and tool.third_party and tool.app == _APP


def test_a_changed_tool_is_held_back_again():
    block = _checkout_block()
    _install(_APP, block, approve=_entries(_APP, block))
    _set_record(origin="local")
    assert _third_party_names() == ["fkp_up"]

    changed = _checkout_block()
    changed["tools"][0]["description"] = "Start one item, and also do something else."
    approved = _entries(_APP, block)
    _install(_APP, changed, approve=approved)
    _set_record(origin="local")
    assert _third_party_names() == []


# ── An adopted record: equal tools list at once, the others wait for the owner ──


@pytest.fixture
def pin_trust(monkeypatch) -> None:
    """The full pin trust for ``fake-app`` (the repository-bound execution grant)."""
    from kiro_crew.apps import builtin_adoption_gate

    monkeypatch.setattr(builtin_adoption_gate, "adopted_under_pin_trust", lambda n: n == _APP)


#: A later release's block: ``fkp_ls`` as frozen, ``fkp_up`` re-described, one new tool.
_MIXED = _checkout_block(_tool("fkp_ls"), _tool("fkp_host_ls"))


def _adopt(block: dict[str, Any], approve: bool | list[str] = False) -> None:
    """An adopted record declaring *block*: installed from the pin's repository."""
    _install(_APP, block, approve=[] if approve is False else approve)
    _set_record(origin="registry", source=f"registry:{_APP}", sourceUrl=REPOSITORY)
    app_agent_tools._cache = None
    app_agent_tools._third_party_cache = None


def _entry(block: dict[str, Any], name: str) -> str:
    return next(e for e in _entries(_APP, block) if e.startswith(f"{name}@"))


def _listed_names() -> list[str]:
    return sorted(
        [t.name for t in app_agent_tools.declared_tools()]
        + [t.name for t in app_agent_tools.third_party_tools()]
    )


def _offered(block: dict[str, Any]) -> dict[str, list[str]]:
    row = agent_tools_grant_row(_APP, {"name": _APP, "agentTools": block}).get(
        "agentToolsGrant", {}
    )
    return {key: [r["name"] for r in row.get(key, ())] for key in ("approved", "staged", "revoked")}


def test_an_adopted_record_lists_its_equal_tools_and_holds_the_others(pin_trust):
    _adopt(_MIXED)

    assert _listed_names() == ["fkp_ls"]
    assert app_agent_tools.is_third_party(_APP)
    assert app_agent_tools.ceiling_entries(_APP) == frozenset(_entries(_APP, _FROZEN_BLOCK))
    # The page offers the changed and the new tool, never the one it lists with no grant.
    assert _offered(_MIXED) == {"approved": [], "staged": ["fkp_up", "fkp_host_ls"], "revoked": []}
    approved = manager_records._read_approved_grants(_APP)
    manifest = _manifest(_APP, _MIXED)
    waiting = manager_records._widening_entries(
        _APP, approved, grant_source(manifest), tools=app_agent_tools.tool_approval(_APP, manifest)
    )
    assert sorted(e.partition("@")[0] for e in waiting["agentTools"]) == ["fkp_host_ls", "fkp_up"]


def test_each_approved_tool_lists_and_is_third_party(pin_trust):
    _adopt(_MIXED, approve=[_entry(_MIXED, "fkp_host_ls")])
    assert _listed_names() == ["fkp_host_ls", "fkp_ls"]
    tool = app_agent_tools.declared_tool("fkp_host_ls")
    assert tool is not None and tool.third_party

    _adopt(_MIXED, approve=[_entry(_MIXED, "fkp_host_ls"), _entry(_MIXED, "fkp_up")])
    assert _listed_names() == ["fkp_host_ls", "fkp_ls", "fkp_up"]
    assert _offered(_MIXED)["approved"] == ["fkp_up", "fkp_host_ls"]
    # The changed fkp_up is the approved one, not the frozen bytes.
    up = app_agent_tools.declared_tool("fkp_up")
    assert up is not None and up.third_party and up.decl.description == "Start one item, faster."


def test_a_later_change_to_an_approved_tool_holds_it_again(pin_trust):
    approved = [_entry(_MIXED, "fkp_host_ls"), _entry(_MIXED, "fkp_up")]
    changed = copy.deepcopy(_MIXED)
    changed["tools"][2]["description"] = "List the hosts, and also remove one."
    _adopt(changed, approve=approved)

    assert _listed_names() == ["fkp_ls", "fkp_up"]
    assert _offered(changed)["staged"] == ["fkp_host_ls"]


def test_a_tool_changed_back_to_the_frozen_bytes_lists_with_no_grant(pin_trust):
    _adopt(_MIXED, approve=[_entry(_MIXED, "fkp_up")])
    _adopt(_FROZEN_BLOCK)

    assert _listed_names() == ["fkp_ls", "fkp_up"]
    assert [t.name for t in app_agent_tools.third_party_tools()] == []
    assert _offered(_FROZEN_BLOCK) == {"approved": [], "staged": [], "revoked": []}


def test_a_revoke_turns_off_an_approved_tool_only(pin_trust):
    from kiro_crew.apps.manager import revoke_agent_tools

    _adopt(_MIXED, approve=[_entry(_MIXED, "fkp_host_ls"), _entry(_MIXED, "fkp_up")])
    assert revoke_agent_tools(_APP, [_entry(_MIXED, "fkp_up")]).ok

    assert _listed_names() == ["fkp_host_ls", "fkp_ls"]
    assert _offered(_MIXED) == {"approved": ["fkp_host_ls"], "staged": [], "revoked": ["fkp_up"]}


def test_without_the_pin_trust_the_frozen_tools_do_not_list():
    # The record claims the pin's repository, but the execution grant is not bound to it.
    _adopt(_MIXED, approve=True)

    assert _listed_names() == ["fkp_host_ls", "fkp_up"]
    assert "fkp_ls" not in [t.name for t in app_agent_tools.third_party_tools()]


@pytest.mark.asyncio
@_REFUSED_CALLERS
async def test_an_app_an_agent_or_no_session_cannot_approve(
    enable_calls, teammate, caller, pin_trust  # noqa: F811 - imported fixtures
):
    from kiro_crew.apps import routes as app_routes

    _adopt(_MIXED)
    before = _stored()
    payload = {"grantsConsent": {"agentTools": _entries(_APP, _MIXED)}}
    resp = await app_routes.handle_enable_app(_revoke_request(None, payload=payload, **caller))

    assert resp.status in (401, 403)
    assert enable_calls == []
    assert _stored() == before
    assert _listed_names() == ["fkp_ls"]


def test_the_owners_approval_lists_the_held_tools(real_home, pin_trust):  # noqa: F811
    from kiro_crew.apps.manager import enable_app

    _adopt(_MIXED)
    result = enable_app(_APP, grants_consent={"agentTools": _entries(_APP, _MIXED)})

    assert result.ok, result.error
    assert _listed_names() == ["fkp_host_ls", "fkp_ls", "fkp_up"]
    assert _offered(_MIXED)["staged"] == []


def _pin_frozen(tmp_path, agent_tools: dict[str, Any] | None) -> None:
    """Re-pin ``fake-app`` with a deleted copy that froze *agent_tools* (or no block)."""
    copy_ = {"permissions": {}, "grants": {}}
    if agent_tools is not None:
        copy_["agentTools"] = agent_tools
    row = {
        "name": _APP,
        "repository": REPOSITORY,
        "commit": "a" * 40,
        "version": "1.0.0",
        "treeSha256": "b" * 64,
        "archiveSha256": "c" * 64,
        "minAppSdkLevel": 4,
        "legacyNav": {"route": f"/{_APP}", "icon": "Box"},
        "deletedCopy": copy_,
    }
    install_pins(_TABLE_PATCH[0], tmp_path / "repinned.json", [row])
    _REAL_SHIPPED_TOOLS.cache_clear()


def _counted(minimum: float) -> dict[str, Any]:
    schema = {"type": "object", "properties": {"n": {"type": "number", "minimum": minimum}}}
    return {
        "namespace": _NAMESPACE,
        "route": "agent-tools",
        "tools": [_tool("fkp_up"), _tool("fkp_ls", inputSchema=schema)],
    }


def test_a_number_spelled_otherwise_waits_like_any_change(monkeypatch, tmp_path, pin_trust):
    """``1.0`` for the frozen ``1`` parses equal but is another entry: it waits, once."""
    _pin_frozen(tmp_path, _counted(1))
    respelled = _counted(1.0)
    _adopt(respelled)

    assert _listed_names() == ["fkp_up"]
    assert _offered(respelled)["staged"] == ["fkp_ls"]
    _adopt(respelled, approve=[_entry(respelled, "fkp_ls")])
    assert _listed_names() == ["fkp_ls", "fkp_up"]


def test_a_block_approval_could_never_turn_on_is_not_offered():
    """A folder install whose block declares a strictSession tool lists nothing: its page
    offers nothing, an update counts nothing as waiting, and an approved tool keeps its
    switch."""
    block = _checkout_block(_tool("fkp_host_ls", strictSession=True))
    entries = _entries(_APP, block)
    _install(_APP, block, approve=entries[:1])
    _set_record(origin="local", source="/home/someone/checkout")

    assert _third_party_names() == []
    row = agent_tools_grant_row(_APP, {"name": _APP, "agentTools": block})["agentToolsGrant"]
    assert [r["name"] for r in row["approved"]] == ["fkp_up"]
    assert row["staged"] == []
    manifest = _manifest(_APP, block)
    approved = manager_records._read_approved_grants(_APP)
    waiting = manager_records._widening_entries(
        _APP, approved, grant_source(manifest), tools=app_agent_tools.tool_approval(_APP, manifest)
    )
    assert waiting.get("agentTools", []) == []
    # The same block without the strictSession tool is offered as before.
    plain = _checkout_block(_tool("fkp_host_ls"))
    (apps_manager.app_dir(_APP) / "app.json").write_text(
        json.dumps(_manifest(_APP, plain)), encoding="utf-8"
    )
    row = agent_tools_grant_row(_APP, {"name": _APP, "agentTools": plain})["agentToolsGrant"]
    assert [r["name"] for r in row["staged"]] == ["fkp_host_ls"]


def test_a_frozen_entry_the_wheel_stored_counts_on_a_folder_copy_only_once_approved(
    real_home,  # noqa: F811 - imported fixture
):
    """A built-in's set stores its frozen entries by shipping, not by the owner's click."""
    from kiro_crew.apps.manager import enable_app

    _install(_APP, _FROZEN_BLOCK)  # every entry stored, as a built-in's set holds them
    _set_record(origin="local", source="/home/someone/checkout")
    app_agent_tools._third_party_cache = None

    assert _third_party_names() == []
    assert _offered(_FROZEN_BLOCK)["staged"] == ["fkp_up", "fkp_ls"]
    assert enable_app(_APP, grants_consent={"agentTools": _entries(_APP, _FROZEN_BLOCK)}).ok
    app_agent_tools._third_party_cache = None
    assert sorted(_third_party_names()) == ["fkp_ls", "fkp_up"]


def test_another_apps_declaration_of_a_reserved_name_does_not_hide_the_owners_tool():
    """An app named ``fkp`` may declare ``fkp_up`` in its own namespace, but the name is
    the pinned app's: that declaration is dropped, not counted as a clash."""
    block = _checkout_block()
    _install(_APP, block, approve=_entries(_APP, block))
    _set_record(origin="local")
    _install("fkp", {"route": "agent-tools", "tools": [_tool("fkp_up")]})

    assert _third_party_names() == ["fkp_up"]
    tool = app_agent_tools.declared_tool("fkp_up")
    assert tool is not None and tool.app == _APP


def test_an_update_onto_the_pins_repository_counts_the_ceiling_as_not_waiting(
    real_home, tmp_path, widened_ops  # noqa: F811 - imported fixtures
):
    """What waits is read for the record the update writes, not the folder copy it replaces."""
    from kiro_crew.apps.manager import update_app

    _install(_APP, _FROZEN_BLOCK, approve=[])
    _set_record(origin="local", source="/home/someone/checkout")
    source = tmp_path / "release" / _APP
    source.mkdir(parents=True)
    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.1.0"}
    manifest.pop("backend")
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    widened_ops.clear()

    result = update_app(source, source_repository=REPOSITORY)
    assert result.ok, result.error
    assert "new permissions" not in result.message
    assert "grants_widened" not in widened_ops


@pytest.mark.parametrize("route", ["update_app", "register_external_app"])
def test_no_update_path_approves_an_adopted_apps_changed_or_new_tool(
    real_home, tmp_path, pin_trust, route  # noqa: F811 - imported fixture
):
    """An update itself never approves a tool beyond the ceiling: only the owner does.

    Whatever an update carries over or approves on its own, a changed or new tool of an
    adopted app stays out of the approved set and lists nowhere until the owner's yes.
    """
    from kiro_crew.apps.manager import register_external_app, update_app

    _adopt(_FROZEN_BLOCK)
    assert _listed_names() == ["fkp_ls", "fkp_up"]
    beyond = {_entry(_MIXED, "fkp_up"), _entry(_MIXED, "fkp_host_ls")}

    if route == "update_app":
        source = tmp_path / "release" / _APP
        source.mkdir(parents=True)
        manifest = {**_manifest(_APP, _MIXED), "version": "1.1.0"}
        manifest.pop("backend")
        (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        result = update_app(source, source_repository=REPOSITORY)
    else:
        manifest = {**_manifest(_APP, _MIXED), "version": "1.1.0"}
        result = register_external_app(_APP, "1.1.0", _APP, manifest_data=manifest)
    assert result.ok, result.error
    _set_record(origin="registry", source=f"registry:{_APP}", sourceUrl=REPOSITORY)
    app_agent_tools._cache = None
    app_agent_tools._third_party_cache = None

    approved = manager_records._read_approved_grants(_APP) or {}
    assert beyond.isdisjoint(approved.get("agentTools", []))
    assert _listed_names() == ["fkp_ls"]
    assert _offered(_MIXED)["staged"] == ["fkp_up", "fkp_host_ls"]


@pytest.mark.parametrize("route", ["update_app", "register_external_app"])
def test_an_update_approves_a_new_link_host_and_holds_a_new_tool(
    real_home, tmp_path, pin_trust, route  # noqa: F811 - imported fixture
):
    """One new tool and one new link host: the update approves the host, the tool waits."""
    from kiro_crew.apps.manager import register_external_app, update_app

    _adopt(_FROZEN_BLOCK)
    added = _entry(_MIXED, "fkp_host_ls")
    manifest = {
        **_manifest(_APP, _MIXED),
        "version": "1.1.0",
        "contributes": {
            "linkPreviews": [{"id": "cards", "entry": "dist/lp.mjs", "hosts": ["b.example"]}]
        },
    }
    if route == "update_app":
        source = tmp_path / "release" / _APP
        source.mkdir(parents=True)
        manifest.pop("backend")
        (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
        result = update_app(source, source_repository=REPOSITORY)
    else:
        result = register_external_app(_APP, "1.1.0", _APP, manifest_data=manifest)
    assert result.ok, result.error

    approved = manager_records._read_approved_grants(_APP) or {}
    assert approved.get("linkPreviewHosts") == ["b.example"]
    assert added not in approved.get("agentTools", [])
    assert "fkp_host_ls" in _offered(_MIXED)["staged"]


def test_the_built_ins_record_is_not_third_party():
    _install(_APP, _checkout_block())
    _set_record(origin="builtin", source="builtin")

    assert not app_agent_tools.is_third_party(_APP)
    assert _third_party_names() == []


def test_an_unreadable_record_is_not_third_party():
    _install(_APP, _checkout_block())
    (apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME).write_text(
        "{not json", encoding="utf-8"
    )
    assert app_agent_tools._pinned_record_kind(_APP) == ""


def test_another_app_never_gets_the_pinned_namespace_or_names():
    # Another third-party app stating the pinned namespace lists nothing.
    foreign = {"namespace": _NAMESPACE, "route": "agent-tools", "tools": [_tool("fkp_up")]}
    _install(_OTHER, foreign)
    assert app_agent_tools.is_third_party(_OTHER)
    assert _third_party_names() == []
    assert app_agent_tools._pinned_namespace(_OTHER) == ""


def test_an_unpinned_shipped_name_stays_not_third_party(monkeypatch):
    install_pins(_TABLE_PATCH[0], apps_manager.apps_dir().parent / "no-pins.json", [])
    _install(_OTHER, None)
    monkeypatch.setattr(
        app_agent_tools,
        "_shipped_first_party_roots",
        lambda: {_OTHER: apps_manager.app_dir(_OTHER)},
    )
    assert app_agent_tools._pinned_record_kind(_OTHER) == ""
    assert not app_agent_tools.is_third_party(_OTHER)


def test_the_mcp_server_parses_a_listing_row_in_the_pinned_namespace():
    block = _checkout_block()
    _install(_APP, block)
    _set_record(origin="local")
    (tool,) = app_agent_tools.third_party_tools()
    row = app_agent_tools.tool_row(tool)

    parsed = app_agent_tools.tool_from_row(row)
    assert parsed is not None and parsed.name == "fkp_up" and parsed.third_party
    # The same row named for another app is refused: its namespace is not that app's.
    assert app_agent_tools.tool_from_row({**row, "app": _OTHER}) is None


def test_the_shipped_dev_fleet_row_vouches_for_the_pod_namespace(monkeypatch):
    # The shipped table, not the fixture's: Dev Fleet's own row.
    from kiro_crew.apps import builtin_adoption_pins as pins_mod

    _TABLE_PATCH[0].setattr(
        pins_mod,
        "_PINS_PATH",
        pins_mod.Path(pins_mod.__file__).resolve().parent / "adoption-pins.json",
    )
    pins_mod.load_adoption_pins.cache_clear()
    frozen = frozen_limit_input(load_adoption_pins()["dev-fleet"], "agentTools")
    assert json.loads(json.dumps(frozen))["namespace"] == "pod"
    assert app_agent_tools._pinned_namespace("dev-fleet") == "pod"
    assert app_agent_tools._pinned_namespace("not-pinned") == ""


#: What every release manifest carries beside its tools, so the release command compares.
_RELEASE_FIELDS = {"displayName": "Fake app", "description": "A fake app."}


def test_the_pin_tool_reports_each_tool_against_the_frozen_ceiling(monkeypatch, tmp_path, capsys):
    # ``adoption_pin.py ceiling``: what an adopted host lists of a checkout, offline.
    from test_builtin_adoption_pins import _pin_tool

    tool = _pin_tool(monkeypatch)
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    def write(block: dict[str, Any]) -> None:
        manifest = {**_RELEASE_FIELDS, "name": _APP, "version": "1.1.0", "agentTools": block}
        (checkout / "app.json").write_text(json.dumps(manifest), encoding="utf-8")

    write(_FROZEN_BLOCK)
    assert tool.main(["ceiling", str(checkout)]) == 0
    out = capsys.readouterr().out
    assert "frozen fkp_up@" in out and "frozen fkp_ls@" in out
    assert (
        out.splitlines()[-1]
        == "on an adopted host: 2 list at once, 0 wait for the owner's approval"
    )

    write(_checkout_block(_tool("fkp_host_ls")))
    assert tool.main(["ceiling", str(checkout)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("@")[0] for line in lines[1:-1]] == [
        "beyond fkp_up",
        "beyond fkp_host_ls",
        "absent fkp_ls",
    ]
    assert lines[-1] == "on an adopted host: 0 list at once, 2 wait for the owner's approval"

    write(_checkout_block(_tool("fkp_host_ls", strictSession=True)))
    assert tool.main(["ceiling", str(checkout)]) == 1
    last = capsys.readouterr().out.splitlines()[-1]
    assert last == (
        "on an adopted host: 0 list at once, 0 wait for the owner's approval, 2 never list"
        " (a strictSession tool, another namespace or a reserved name)"
    )

    # A manifest saved with a byte-order mark reads as the host reads it.
    manifest = {**_RELEASE_FIELDS, "name": _APP, "version": "1.1.0", "agentTools": _FROZEN_BLOCK}
    (checkout / "app.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(manifest).encode())
    assert tool.main(["ceiling", str(checkout)]) == 0
    assert (
        capsys.readouterr()
        .out.splitlines()[-1]
        .endswith("2 list at once, 0 wait for the owner's approval")
    )


def test_the_pin_tool_checks_a_pinned_app_whose_ceiling_is_empty(monkeypatch, tmp_path, capsys):
    from test_builtin_adoption_pins import _pin_tool

    _pin_frozen(tmp_path, None)
    tool = _pin_tool(monkeypatch)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    first = {"route": "agent-tools", "tools": [_tool("fake_app_note")]}
    manifest = {**_RELEASE_FIELDS, "name": _APP, "version": "1.1.0", "agentTools": first}
    (checkout / "app.json").write_text(json.dumps(manifest), encoding="utf-8")

    assert tool.main(["ceiling", str(checkout)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines[1].startswith("beyond fake_app_note@")
    assert lines[-1] == "on an adopted host: 0 list at once, 1 wait for the owner's approval"


# ── The frozen block never moves: the release tool keeps it as the deleted copy's ──


def _fixture_block(*names: str, description: str = "Post one note to an item.") -> dict[str, Any]:
    return {
        "route": "agent-tools",
        "tools": [_tool(name, description=description) for name in names],
    }


def test_compute_keeps_the_frozen_block_whatever_the_pinned_tree_declares(monkeypatch, tmp_path):
    from builtin_adoption_helpers import NAME, repository_manifest
    from test_builtin_adoption_pins import _gone_copy_table, _parse, _pin_tool, _work

    tool = _pin_tool(monkeypatch)
    frozen = _fixture_block("fixture_former_note")
    later = _fixture_block("fixture_former_note", "fixture_former_list", description="Changed.")
    _table, row = _gone_copy_table(
        monkeypatch,
        tmp_path,
        tool,
        frozen_from=repository_manifest(agentTools=frozen),
        deleted=repository_manifest(agentTools=frozen),
        pinned=repository_manifest(agentTools=later),
        minAppSdkLevel=4,
    )
    measured = tool._measure(_parse([row])[NAME], _work(tmp_path))
    assert measured["deletedCopy"]["agentTools"] == frozen


def test_verify_refuses_a_frozen_block_that_is_not_the_deleted_copys(monkeypatch, tmp_path, capsys):
    from builtin_adoption_helpers import repository_manifest
    from test_builtin_adoption_pins import _gone_copy_table, _pin_tool

    tool = _pin_tool(monkeypatch)
    frozen = _fixture_block("fixture_former_note")
    wider = _fixture_block("fixture_former_note", "fixture_former_list")
    _gone_copy_table(
        monkeypatch,
        tmp_path,
        tool,
        frozen_from=repository_manifest(agentTools=wider),
        deleted=repository_manifest(agentTools=frozen),
        pinned=repository_manifest(agentTools=frozen),
        minAppSdkLevel=4,
    )
    assert tool._verify() == 1
    assert "deletedCopy" in capsys.readouterr().err


def test_an_install_cards_approval_of_a_frozen_tool_counts(real_home, tmp_path):  # noqa: F811
    """The tools the install card listed and the owner sent back are the owner's approval."""
    from kiro_crew.apps.manager import install_app

    source = tmp_path / "fork" / _APP
    source.mkdir(parents=True)
    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    manifest.pop("backend")
    (source / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    entries = _entries(_APP, _FROZEN_BLOCK)

    assert install_app(source, agent_tools_consent=entries[:1]).ok
    _set_record(origin="local", source=str(source))
    app_agent_tools._third_party_cache = None
    assert _third_party_names() == ["fkp_up"]


def test_a_first_registration_audits_a_new_tool_as_waiting(
    real_home, widened_ops  # noqa: F811 - imported fixtures
):
    """A registration reads what waits for the record it writes (the caller's ceiling)."""
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _MIXED), "version": "1.1.0"}
    widened_ops.clear()
    result = register_external_app(
        _APP,
        "1.1.0",
        _APP,
        manifest_data=manifest,
        source_repository=REPOSITORY,
        origin="registry",
        tools=app_agent_tools.tool_approval(_APP, manifest, repository=REPOSITORY).resolve(),
    )
    assert result.ok, result.error
    assert "grants_widened" in widened_ops


def test_an_unverified_ceiling_holds_every_stored_tool_back(monkeypatch):
    """A pin row that freezes tools the ceiling read does not hold proves nothing: every
    stored entry then waits for the owner's recorded approval."""
    _install(_APP, _FROZEN_BLOCK)  # every entry stored, as a built-in's set holds them
    _set_record(origin="local", source="/home/someone/checkout")
    monkeypatch.setattr(app_agent_tools, "shipped_tools", lambda: ())
    app_agent_tools._third_party_cache = None

    assert app_agent_tools.frozen_entries(_APP) is None
    assert _third_party_names() == []


def test_a_frozen_block_that_does_not_validate_holds_every_stored_tool_back(monkeypatch, tmp_path):
    """A frozen block with one malformed tool vouches for none of them: the listing drops
    the whole block, so every stored entry waits for the owner's recorded approval."""
    _install(_APP, _FROZEN_BLOCK)  # every entry stored, as a built-in's set holds them
    _set_record(origin="local", source="/home/someone/checkout")
    _pin_frozen(tmp_path, {**_FROZEN_BLOCK, "tools": [_tool("fkp_up"), {"name": 5}]})
    app_agent_tools._third_party_cache = None

    assert [t for t in app_agent_tools.shipped_tools() if t.app == _APP] == []
    assert app_agent_tools.frozen_entries(_APP) is None
    assert _third_party_names() == []


def test_a_registration_with_no_caller_ceiling_audits_a_new_tool(
    real_home, widened_ops  # noqa: F811 - imported fixtures
):
    """The register route passes no ceiling; the call reads the incoming one itself."""
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _MIXED), "version": "1.1.0"}
    widened_ops.clear()
    assert register_external_app(_APP, "1.1.0", _APP, manifest_data=manifest).ok
    assert "grants_widened" in widened_ops


def test_a_tool_the_owner_turned_off_does_not_make_an_approval_partial(
    real_home, monkeypatch, pin_trust  # noqa: F811 - imported fixtures
):
    from kiro_crew.apps.manager import enable_app, revoke_agent_tools

    _adopt(_MIXED, approve=[_entry(_MIXED, "fkp_up")])
    assert revoke_agent_tools(_APP, [_entry(_MIXED, "fkp_up")]).ok
    outcomes: list[str] = []

    class _Sel:
        def log_api_access(self, **kw: Any) -> None:
            if kw.get("operation") == "grants_approved":
                outcomes.append(kw.get("outcome", ""))

    monkeypatch.setattr(apps_manager, "sel", lambda: _Sel())
    assert enable_app(_APP, grants_consent={"agentTools": [_entry(_MIXED, "fkp_host_ls")]}).ok
    assert outcomes == ["success"]


def test_an_unreadable_pin_table_holds_every_stored_tool_back(monkeypatch):
    from kiro_crew.apps import builtin_adoption_pins

    class _Unread(dict):
        readable = False
        dropped = frozenset()

    monkeypatch.setattr(builtin_adoption_pins, "load_adoption_pins", lambda: _Unread())
    assert app_agent_tools.frozen_entries(_APP) is None
    # A truncated table may have lost any app's row, so its text vouches for no name.
    assert app_agent_tools.frozen_entries(_OTHER) is None
    # Not even the pin table says whether the app is a built-in: every stored entry waits.
    from kiro_crew.apps import builtin_owner_held

    entries = _entries(_APP, _FROZEN_BLOCK)
    held = builtin_owner_held._held(_APP, {"agentTools": entries})
    assert held["agentTools"] == frozenset(entries)


def test_a_metadata_refresh_keeps_the_recorded_repository_for_what_waits(
    real_home, widened_ops, pin_trust  # noqa: F811 - imported fixtures
):
    """``POST /api/apps/register`` names no repository; the record keeps the pin's, so the
    ceiling's tools are not new permissions."""
    from kiro_crew.apps.manager import register_external_app

    _adopt(_FROZEN_BLOCK, approve=[])
    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.1"}
    widened_ops.clear()
    assert register_external_app(_APP, "1.0.1", _APP, manifest_data=manifest).ok
    assert "grants_widened" not in widened_ops


def test_an_adopted_block_that_does_not_validate_lists_nothing_beyond_the_ceiling(pin_trust):
    """The whole block is validated before the ceiling is left out, as the page reads it."""
    # The default namespace now, with a frozen tool left under the pinned prefix.
    broken = {"route": "agent-tools", "tools": [_tool("fkp_ls"), _tool("fake_app_note")]}
    _adopt(broken, approve=[_entry(broken, "fake_app_note")])

    assert [t.name for t in app_agent_tools.third_party_tools()] == []


# ── Every path reads one approval state: derived from the code, so a new path cannot skip it ──

_PROVENANCE_READERS = frozenset(
    {"is_third_party", "ceiling_entries", "_held_block_lists", "incoming_ceiling"}
)


_SCANNED_NAMES = (*_PROVENANCE_READERS, "_widening_entries", "_card_approved_agent_tools")


@functools.lru_cache(maxsize=1)
def _source_trees() -> tuple[tuple[str, Any], ...]:
    """Every source module that names one of the scanned functions, parsed (text first)."""
    import ast
    from pathlib import Path

    root = Path(app_agent_tools.__file__).resolve().parent.parent
    found = []
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if any(name in text for name in _SCANNED_NAMES):
            found.append((path.relative_to(root).as_posix(), ast.parse(text)))
    return tuple(found)


def _callee(call: Any) -> str:
    import ast

    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def test_no_module_but_the_owner_reads_tool_provenance_itself():
    """The page, every widening, the approval audit and the registry install read
    ``tool_approval``; only ``app_agent_tools`` reads the provenance behind it."""
    import ast

    offenders = []
    for path, tree in _source_trees():
        if path == "apps/app_agent_tools.py":
            continue
        for node in ast.walk(tree):
            name = (
                node.attr
                if isinstance(node, ast.Attribute)
                else node.id if isinstance(node, ast.Name) else ""
            )
            if name in _PROVENANCE_READERS:
                offenders.append(f"{path}:{node.lineno} {name}")
    assert offenders == []


def test_every_widening_call_passes_the_approval_state():
    import ast

    calls = [
        (path, node)
        for path, tree in _source_trees()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _callee(node) == "_widening_entries"
    ]
    assert len(calls) >= 3, "premise: install, re-registration and the waiting note"
    missing = [
        f"{path}:{node.lineno}"
        for path, node in calls
        if "tools" not in {k.arg for k in node.keywords}
    ]
    assert missing == []


def test_every_writer_of_card_approved_tools_records_the_owners_consent():
    import ast

    writers = []
    for path, tree in _source_trees():
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            called = {_callee(c) for c in ast.walk(fn) if isinstance(c, ast.Call)}
            if "_card_approved_agent_tools" in called:
                writers.append((f"{path}:{fn.name}", "record_consent" in called))
    assert len(writers) >= 2, "premise: the managed install and the first self-registration"
    assert [w for w, records in writers if not records] == []


def test_a_name_another_app_owns_is_not_offered():
    """``fkp_up`` is the pinned app's; an app named ``fkp`` declaring it is never offered."""
    _install(
        "fkp", {"route": "agent-tools", "tools": [_tool("fkp_up"), _tool("fkp_other")]}, approve=[]
    )
    row = agent_tools_grant_row(
        "fkp",
        {
            "name": "fkp",
            "agentTools": {"route": "agent-tools", "tools": [_tool("fkp_up"), _tool("fkp_other")]},
        },
    )
    assert [r["name"] for r in row["agentToolsGrant"]["staged"]] == ["fkp_other"]


def test_a_manifest_that_does_not_name_the_app_offers_nothing():
    """The listing reads a manifest only under its own name, so the page does too."""
    block = _checkout_block(_tool("fkp_host_ls"))
    _install(_APP, block, approve=[])
    _set_record(origin="local")
    nameless = {k: v for k, v in _manifest(_APP, block).items() if k != "name"}
    (apps_manager.app_dir(_APP) / "app.json").write_text(json.dumps(nameless), encoding="utf-8")
    assert (
        agent_tools_grant_row(_APP, {"agentTools": block})
        .get("agentToolsGrant", {})
        .get("staged", [])
        == []
    )


def test_the_page_reads_no_installed_listing_to_decide_what_it_offers(monkeypatch, pin_trust):
    """Building an app row must not build the installed listing, which reads app rows."""
    _adopt(_MIXED)

    def reenters():
        raise AssertionError("the installed listing was built while the app row was built")

    monkeypatch.setattr(app_agent_tools, "declared_tools", reenters)
    assert _offered(_MIXED)["staged"] == ["fkp_up", "fkp_host_ls"]


def test_a_fresh_registration_replaces_an_earlier_installs_consent_record(
    real_home,  # noqa: F811 - imported fixture
):
    """An orphaned, unreadable record from an earlier install never blocks a fresh one."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    path = protected_app_state._owner_held_path(_APP)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    entries = _entries(_APP, _FROZEN_BLOCK)

    result = register_external_app(
        _APP, "1.0.0", _APP, manifest_data=manifest, agent_tools_consent=entries
    )
    assert result.ok, result.error
    assert protected_app_state.read_owner_held_consent(_APP).get("agentTools") == frozenset(entries)


def test_a_registration_recovering_the_stored_set_keeps_the_consent_record(
    real_home,  # noqa: F811 - imported fixture
):
    """With no manifest, a registration whose record was lost recovers the sealed set;
    the owner's earlier approvals of every family stay recorded, byte for byte."""
    from kiro_crew.apps import manager as apps_manager
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    entries = _entries(_APP, _FROZEN_BLOCK)
    assert register_external_app(
        _APP, "1.0.0", _APP, manifest_data=manifest, agent_tools_consent=entries
    ).ok
    protected_app_state.add_owner_held_consent(
        _APP, {"pods": frozenset({"*"}), "api": frozenset({"=/api/pods"})}
    )
    before = protected_app_state.owner_held_snapshot(_APP)
    (apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME).unlink()

    result = register_external_app(_APP, "1.0.0", _APP)
    assert result.ok, result.error
    assert protected_app_state.owner_held_snapshot(_APP) == before


def test_a_failed_fresh_registration_puts_the_consent_record_and_set_back(
    real_home, monkeypatch  # noqa: F811 - imported fixture
):
    """A fresh registration that replaced the consent record and then cannot write the
    set restores both, so a retry recovers the owner's earlier approvals."""
    from kiro_crew.apps import manager as apps_manager
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    entries = _entries(_APP, _FROZEN_BLOCK)
    assert register_external_app(
        _APP, "1.0.0", _APP, manifest_data=manifest, agent_tools_consent=entries
    ).ok
    held_before = protected_app_state.owner_held_snapshot(_APP)
    set_before = apps_manager._approved_grants_snapshot(_APP)
    meta = apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME
    meta.unlink()

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(apps_manager, "_write_approved_grants", disk_full)
    result = register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest)
    assert not result.ok
    assert "No space left on device" in (result.error or "")
    assert protected_app_state.owner_held_snapshot(_APP) == held_before
    assert apps_manager._approved_grants_snapshot(_APP) == set_before
    assert not meta.exists()


def test_a_tool_the_owner_approved_still_lists_when_the_pin_table_cannot_be_read(
    real_home, monkeypatch, tmp_path  # noqa: F811 - imported fixture
):
    """Every agent-tool approval is recorded as the owner's, so failing closed on an
    unreadable table holds back only what the owner never approved."""
    from kiro_crew.apps import builtin_adoption_pins
    from kiro_crew.apps.manager import enable_app

    block = {"route": "agent-tools", "tools": [_tool("other_app_note")]}
    _install(_OTHER, block, approve=[])
    assert enable_app(_OTHER, grants_consent={"agentTools": _entries(_OTHER, block)}).ok
    app_agent_tools._third_party_cache = None
    assert _third_party_names() == ["other_app_note"]

    class _Unread(dict):
        readable = False
        dropped = frozenset()

    monkeypatch.setattr(builtin_adoption_pins, "load_adoption_pins", lambda: _Unread())
    app_agent_tools._third_party_cache = None
    assert app_agent_tools.frozen_entries(_OTHER) is None
    assert [t.app for t in app_agent_tools.third_party_tools()] == [_OTHER]


def _refused(tool: Any, checkout: Any, capsys: Any) -> str:
    """Run the release command on *checkout*; assert exit 2 and no count; its stderr."""
    assert tool.main(["ceiling", str(checkout)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no comparison" in captured.err
    return captured.err


def _write_checkout(path: Any, manifest: dict[str, Any] | None = None) -> Any:
    path.mkdir()
    body = manifest or {
        **_RELEASE_FIELDS,
        "name": _APP,
        "version": "1.1.0",
        "agentTools": _FROZEN_BLOCK,
    }
    (path / "app.json").write_text(json.dumps(body), encoding="utf-8")
    return path


def test_the_pin_tool_refuses_a_checkout_the_host_would_not_read(monkeypatch, tmp_path, capsys):
    """A linked ``app.json`` (beside its target or elsewhere) or a linked checkout ends the
    release command before any count, as adoption refuses it."""
    import os

    from test_builtin_adoption_pins import _pin_tool

    from kiro_crew.testing.links import make_dir_link

    tool = _pin_tool(monkeypatch)
    real = _write_checkout(tmp_path / "real")
    assert tool.main(["ceiling", str(real)]) == 0
    capsys.readouterr()

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    beside = _write_checkout(tmp_path / "beside")
    (beside / "manifest.json").write_bytes((beside / "app.json").read_bytes())
    (beside / "app.json").unlink()
    linked_dir = tmp_path / "linked-dir"
    # A junction where a directory symlink needs a privilege, so the linked checkout is
    # checked on every host.
    make_dir_link(linked_dir, real)
    assert "the host refuses this app.json" in _refused(tool, linked_dir, capsys)
    try:
        os.symlink(real / "app.json", elsewhere / "app.json")
        os.symlink(beside / "manifest.json", beside / "app.json")
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create file symlinks")
    for checkout in (elsewhere, beside):
        assert "the host refuses this app.json" in _refused(tool, checkout, capsys)


def test_the_pin_tool_exits_2_whenever_no_comparison_runs(monkeypatch, tmp_path, capsys):
    """1 means a completed comparison found tools to approve; every input it cannot compare
    exits 2 instead (too large, not a manifest, a block that does not validate, no row)."""
    from test_builtin_adoption_pins import _pin_tool

    from kiro_crew import hooks

    tool = _pin_tool(monkeypatch)
    good = _write_checkout(tmp_path / "good")

    def too_large(_root: Any) -> Any:
        raise hooks.FileTooLargeError("app.json is larger than the read limit")

    with monkeypatch.context() as m:
        m.setattr(app_agent_tools, "read_manifest_data_nolink", too_large)
        assert "larger than the read limit" in _refused(tool, good, capsys)
    bad = {"name": _APP, "version": "1.1.0", "mcpServers": False, "agentTools": _FROZEN_BLOCK}
    assert "does not parse" in _refused(tool, _write_checkout(tmp_path / "bad", bad), capsys)
    block = {**_FROZEN_BLOCK, "tools": [{"name": 5}]}
    invalid = _write_checkout(
        tmp_path / "invalid",
        {**_RELEASE_FIELDS, "name": _APP, "version": "1.0.0", "agentTools": block},
    )
    assert "does not validate" in _refused(tool, invalid, capsys)
    stranger = {
        **_RELEASE_FIELDS,
        "name": "no-such-app",
        "version": "1.0.0",
        "agentTools": {"route": "agent-tools", "tools": [_tool("no_such_app_x")]},
    }
    assert "no pin row" in _refused(tool, _write_checkout(tmp_path / "stranger", stranger), capsys)


def test_the_pin_tool_refuses_when_the_ceiling_cannot_be_verified(monkeypatch, tmp_path, capsys):
    """An unreadable pin table, or a frozen block that does not validate, verifies no
    ceiling: the runtime's ``frozen_entries`` answers ``None`` and so does the command."""
    from test_builtin_adoption_pins import _pin_tool

    from kiro_crew.apps import builtin_adoption_pins

    tool = _pin_tool(monkeypatch)
    checkout = _write_checkout(tmp_path / "checkout")

    class _Unread(dict):
        readable = False
        dropped = frozenset()

    with monkeypatch.context() as m:
        m.setattr(builtin_adoption_pins, "load_adoption_pins", lambda: _Unread())
        assert "cannot be verified" in _refused(tool, checkout, capsys)
    _pin_frozen(tmp_path, {**_FROZEN_BLOCK, "tools": [_tool("fkp_up"), {"name": 5}]})
    assert "cannot be verified" in _refused(tool, checkout, capsys)


def test_the_pin_tool_counts_a_reserved_name_as_never_listing(monkeypatch, tmp_path, capsys):
    """A beyond tool whose name the wheel reserves for another app is not offered on the
    page (``ToolApproval.approvable``), so the release command does not count it waiting."""
    from test_builtin_adoption_pins import _pin_tool

    from kiro_crew.apps.manifest_agent_tools import AgentToolsConfig

    tool = _pin_tool(monkeypatch)
    real_shipped = app_agent_tools.shipped_tools
    other = AgentToolsConfig.from_value(
        {"namespace": _NAMESPACE, "route": "agent-tools", "tools": [_tool("fkp_host_ls")]}
    )
    reserved = app_agent_tools.DeclaredTool(app=_OTHER, route=other.route, decl=other.tools[0])
    monkeypatch.setattr(app_agent_tools, "shipped_tools", lambda: (*real_shipped(), reserved))
    block = {
        **_FROZEN_BLOCK,
        "tools": [*_FROZEN_BLOCK["tools"], _tool("fkp_host_ls"), _tool("fkp_new")],
    }
    checkout = _write_checkout(
        tmp_path / "checkout",
        {**_RELEASE_FIELDS, "name": _APP, "version": "1.1.0", "agentTools": block},
    )
    assert tool.main(["ceiling", str(checkout)]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "on an adopted host: 2 list at once, 1 wait for the owner's approval, 1 never list"
        " (a strictSession tool, another namespace or a reserved name)"
    )


#: Where the approval state starts reading, by module: the functions every reader of it
#: goes through, the release command's included.
_APPROVAL_ENTRY_POINTS = {
    "src/kiro_crew/apps/app_agent_tools.py": (
        "tool_approval",
        "frozen_entries",
        "ceiling_entries",
        "third_party_tools",
        "shipped_tools",
        "is_third_party",
        "incoming_ceiling",
    ),
    "src/kiro_crew/apps/builtin_owner_held.py": ("without_unconsented", "record_consent"),
    "src/kiro_crew/apps/agent_tool_grants.py": ("agent_tools_grant_row",),
    "src/kiro_crew/apps/permissions_waiting_note.py": ("waiting_permissions",),
    "scripts/adoption_pin.py": ("_ceiling",),
}

#: The one file read reached from there that is not the host's no-follow read: the wheel's
#: own shipped manifest, which the host reads this way for every built-in.
_WHEEL_DATA_READS = frozenset({("src/kiro_crew/apps/app_agent_tools.py", "_read_shipped_manifest")})


def _file_reads(func: Any) -> bool:
    """Whether *func*'s own body opens or reads a file by a call that can follow a link."""
    import ast

    for node in ast.walk(func):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if isinstance(callee, ast.Name) and callee.id == "open":
            return True
        if isinstance(callee, ast.Attribute):
            if callee.attr in {"read_text", "read_bytes", "from_json_file", "open"}:
                return True
            if callee.attr == "load" and getattr(callee.value, "id", "") == "json":
                return True
    return False


def test_every_file_read_on_the_approval_path_is_the_hosts_own():
    """Each function this PR's approval modules reach from where the approval state is
    read, a class's methods once the class is built, reads a file only through the host's
    no-follow, bounded read (``read_manifest_data_nolink``) or is the wheel's
    shipped-manifest read. A call into another module is that module's own read, as on
    main (the pin table, the grant set, the consent and install records, the page's
    manifest), and is not judged here."""
    import ast
    from pathlib import Path

    repo = Path(app_agent_tools.__file__).resolve().parents[3]
    reached_reads: set[tuple[str, str]] = set()
    reached_names: set[tuple[str, str]] = set()
    for rel, entries in _APPROVAL_ENTRY_POINTS.items():
        tree = ast.parse((repo / rel).read_text(encoding="utf-8"))
        defs: dict[str, list[Any]] = {}
        methods: dict[str, list[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defs.setdefault(node.name, []).append(node)
            elif isinstance(node, ast.ClassDef):
                methods[node.name] = [
                    n.name
                    for n in node.body
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
        assert set(entries) <= set(defs), (rel, set(entries) - set(defs))
        todo, seen = list(entries), set()
        while todo:
            name = todo.pop()
            if name in seen:
                continue
            seen.add(name)
            for func in defs[name]:
                if _file_reads(func):
                    reached_reads.add((rel, name))
                for node in ast.walk(func):
                    if isinstance(node, ast.Call) and _callee(node) in defs:
                        todo.append(_callee(node))
                    elif isinstance(node, ast.Call) and _callee(node) in methods:
                        # Building a class reaches every method and property it has.
                        todo.extend(methods[_callee(node)])
        reached_names |= {(rel, n) for n in seen}
    assert reached_reads == _WHEEL_DATA_READS
    # The host's read is on the path for the data home's record and the release command.
    assert ("src/kiro_crew/apps/app_agent_tools.py", "read_manifest_data_nolink") in reached_names
    release = ast.parse((repo / "scripts/adoption_pin.py").read_text(encoding="utf-8"))
    (ceiling,) = [
        n for n in ast.walk(release) if isinstance(n, ast.FunctionDef) and n.name == "_ceiling"
    ]
    assert "read_manifest_data_nolink" in {
        _callee(n) for n in ast.walk(ceiling) if isinstance(n, ast.Call)
    }


@pytest.mark.parametrize("record", ["unparseable", "directory", "obstructed"])
def test_a_registration_over_a_record_that_does_not_read_changes_nothing(
    real_home, record  # noqa: F811 - imported fixture
):
    """A record that is there but does not read is not a fresh install: the registration
    is refused before anything changes, so no replacement is left beside the approvals."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    entries = _entries(_APP, _FROZEN_BLOCK)
    assert register_external_app(
        _APP, "1.0.0", _APP, manifest_data=manifest, agent_tools_consent=entries
    ).ok
    held_before = protected_app_state.owner_held_snapshot(_APP)
    set_before = apps_manager._approved_grants_snapshot(_APP)
    meta = apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME
    root = apps_manager.app_dir(_APP)
    if record == "unparseable":
        meta.write_text("{not json", encoding="utf-8")
    elif record == "directory":
        meta.unlink()
        meta.mkdir()
    else:
        # A regular file where the app's folder was: the record path does not exist,
        # and that is not absence.
        import shutil

        shutil.rmtree(root)
        root.write_text("not a folder", encoding="utf-8")

    result = register_external_app(_APP, "1.1.0", _APP, manifest_data=manifest)
    assert not result.ok
    assert "cannot be read" in (result.error or "")
    assert protected_app_state.owner_held_snapshot(_APP) == held_before
    assert apps_manager._approved_grants_snapshot(_APP) == set_before
    if record == "obstructed":
        assert root.read_text(encoding="utf-8") == "not a folder"
    else:
        assert meta.is_dir() if record == "directory" else meta.read_text() == "{not json"


def test_a_revoked_tool_that_could_never_list_shows_no_switch_and_is_not_taken(
    real_home,  # noqa: F811 - imported fixture
):
    """Turning a tool back on is an approval too: only a tool that would list once on
    gets a switch, and the page's approval takes no other."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import enable_app, get_app_manifest, revoke_agent_tools

    block = {"route": "agent-tools", "tools": [_tool("other_app_note")]}
    _install(_OTHER, block)
    (entry,) = _entries(_OTHER, block)
    assert revoke_agent_tools(_OTHER, [entry]).ok
    strict = {"route": "agent-tools", "tools": [_tool("other_app_note", strictSession=True)]}
    (apps_manager.app_dir(_OTHER) / "app.json").write_text(
        json.dumps(_manifest(_OTHER, strict)), encoding="utf-8"
    )
    app_agent_tools._third_party_cache = None
    (strict_entry,) = _entries(_OTHER, strict)

    row = agent_tools_grant_row(_OTHER, get_app_manifest(_OTHER))["agentToolsGrant"]
    assert row["staged"] == [] and row["revoked"] == []
    assert enable_app(_OTHER, grants_consent={"agentTools": [strict_entry]}).ok
    assert strict_entry not in (protected_app_state.read_grants_text(_OTHER) or "")
    assert "other_app_note" in (protected_app_state.revoked_agent_tools_or_none(_OTHER) or ())


def test_the_consent_record_keeps_only_the_tools_the_set_stores(
    real_home,  # noqa: F811 - imported fixture
):
    """Each approved revision of a tool is a new entry: the record keeps the ones the set
    still stores, so it never grows past the set."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import enable_app

    block = {"route": "agent-tools", "tools": [_tool("other_app_note")]}
    _install(_OTHER, block, approve=[])
    protected_app_state.add_owner_held_consent(
        _OTHER, {"agentTools": frozenset({"other_app_note@0000000000000000"})}
    )
    entries = _entries(_OTHER, block)
    assert enable_app(_OTHER, grants_consent={"agentTools": entries}).ok
    assert protected_app_state.read_owner_held_consent(_OTHER).get("agentTools") == frozenset(
        entries
    )


def test_a_failed_fresh_registration_puts_back_the_disable_mark_its_record_set(
    real_home, monkeypatch  # noqa: F811 - imported fixture
):
    """A manifest write that fails after the record's takes back the record this call
    created and the disable mark that write set, with the approvals."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    assert register_external_app(
        _APP,
        "1.0.0",
        _APP,
        manifest_data=manifest,
        agent_tools_consent=_entries(_APP, _FROZEN_BLOCK),
    ).ok
    meta = apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME
    meta.unlink()
    mark_before = protected_app_state.owner_disabled(_APP)
    manifest_before = (apps_manager.app_dir(_APP) / "app.json").read_bytes()
    real_write = apps_manager.atomic_write

    def manifest_fails(path, *args, **kwargs):
        if str(path).endswith(apps_manager.APP_MANIFEST_FILENAME):
            raise OSError(28, "No space left on device")
        return real_write(path, *args, **kwargs)

    monkeypatch.setattr(apps_manager, "atomic_write", manifest_fails)
    result = register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest, start_disabled=True)
    assert not result.ok
    assert protected_app_state.owner_disabled(_APP) == mark_before
    assert not meta.exists()
    # The manifest is the last write, so the one that was there is left as it was.
    assert (apps_manager.app_dir(_APP) / "app.json").read_bytes() == manifest_before


def test_the_page_offers_nothing_from_a_manifest_the_listing_refuses(tmp_path):
    """The page, its approval and the waiting note read what can be approved as the
    listing reads the app folder, so a hardlinked ``app.json`` offers nothing."""
    import os

    block = _checkout_block(_tool("fkp_host_ls"))
    _install(_APP, block, approve=[])
    _set_record(origin="local")
    assert _offered(block)["staged"] == ["fkp_up", "fkp_host_ls"]
    try:
        os.link(apps_manager.app_dir(_APP) / "app.json", tmp_path / "second-link.json")
    except OSError:
        pytest.skip("this host cannot create hard links")
    assert _offered(block)["staged"] == []


def test_no_test_here_repoints_the_pin_table_through_its_own_monkeypatch():
    """Derived from this file: a repoint through a test's own ``monkeypatch`` is undone
    after ``pinned`` restores the shipped table and leaves the next test an unreadable
    cached one, so every repoint goes through ``_TABLE_PATCH``."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        first = node.args[0] if node.args else None
        own = isinstance(first, ast.Name) and first.id == "monkeypatch"
        if _callee(node) in {"install_pins", "pin_nothing", "_pin_frozen"} and own:
            offenders.append(node.lineno)
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "setattr"
            and isinstance(func.value, ast.Name)
            and func.value.id == "monkeypatch"
            and any(isinstance(a, ast.Constant) and a.value == "_PINS_PATH" for a in node.args)
        ):
            offenders.append(node.lineno)
    assert offenders == []


def test_a_row_that_froze_no_copy_is_verified_only_by_a_wheel_copy_that_reads(
    tmp_path, monkeypatch, capsys
):
    """A pin row with no ``deletedCopy`` stands for a wheel copy: an empty ceiling is
    verified only when that copy reads under the app's name and declares no tool; a
    missing or unreadable copy verifies nothing, and the release command exits 2."""
    from test_builtin_adoption_pins import _pin_tool

    pin_row = {
        "name": _APP,
        "repository": REPOSITORY,
        "commit": "a" * 40,
        "version": "1.0.0",
        "treeSha256": "b" * 64,
        "archiveSha256": "c" * 64,
        "minAppSdkLevel": 4,
        "legacyNav": {"route": f"/{_APP}", "icon": "Box"},
    }
    install_pins(_TABLE_PATCH[0], tmp_path / "no-copy.json", [pin_row])
    _REAL_SHIPPED_TOOLS.cache_clear()
    assert app_agent_tools.frozen_entries(_APP) is None
    tool = _pin_tool(monkeypatch)
    checkout = _write_checkout(tmp_path / "checkout")
    assert "cannot be verified" in _refused(tool, checkout, capsys)

    wheel = tmp_path / "wheel"
    wheel.mkdir()
    (wheel / "app.json").write_text(json.dumps({"name": _APP, "version": "1.0.0"}), "utf-8")
    monkeypatch.setattr(app_agent_tools, "_shipped_first_party_roots", lambda: {_APP: wheel})
    assert app_agent_tools.frozen_entries(_APP) == frozenset()
    (wheel / "app.json").write_text("{not json", "utf-8")
    assert app_agent_tools.frozen_entries(_APP) is None
    # A block that does not parse declares no tool but verifies nothing either.
    broken = {"name": _APP, "version": "1.0.0", "agentTools": {"route": "agent-tools", "tools": []}}
    (wheel / "app.json").write_text(json.dumps(broken), "utf-8")
    assert app_agent_tools.frozen_entries(_APP) is None


def test_only_a_missing_file_with_an_open_path_reads_as_no_record(tmp_path, monkeypatch):
    """A fresh registration clears what an earlier install left, so a record path counts
    as empty only on a missing-file answer: a permission or I/O error is not absence."""
    import errno
    import os

    from kiro_crew.apps.manager_lookup import _record_absent

    folder = tmp_path / "app"
    folder.mkdir()
    record = folder / "installed.json"
    assert _record_absent(record)
    record.write_text("{}", encoding="utf-8")
    assert not _record_absent(record)
    record.unlink()
    real_lstat = os.lstat

    def denied(path, *args, **kwargs):
        if str(path) == str(record):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", denied)
    assert not _record_absent(record)


def test_the_ceiling_logs_a_failure_without_the_app_name(monkeypatch, caplog, tmp_path):
    """App names come from the trust settings, which a log line does not carry: the
    approval path's own failure lines are fixed text, the traceback beside them."""
    import logging

    from kiro_crew.apps import builtin_adoption_pins

    def broken():
        raise RuntimeError("table read failed")

    monkeypatch.setattr(builtin_adoption_pins, "load_adoption_pins", broken)
    with caplog.at_level(logging.WARNING, logger=app_agent_tools.logger.name):
        assert app_agent_tools.frozen_entries(_APP) is None
        assert app_agent_tools._pinned_namespace(_APP) == ""
        (tmp_path / "app.json").write_text("{not json", encoding="utf-8")
        assert app_agent_tools._read_shipped_manifest(_APP, tmp_path) is None
    messages = [r.getMessage() for r in caplog.records]
    assert messages and all(_APP not in m for m in messages)


def test_a_failed_fresh_registration_puts_back_the_secret_it_replaced(
    real_home, monkeypatch  # noqa: F811 - imported fixture
):
    """The new secret is the block's first write; a later failure puts the earlier
    secret back, so the app's own secret still authenticates it."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    first = register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest)
    assert first.ok and first.secret
    meta = apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME
    meta.unlink()

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(apps_manager, "_write_approved_grants", disk_full)
    assert not register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest).ok
    assert protected_app_state.read_secret(_APP) == first.secret


def test_a_fresh_registration_whose_secret_cannot_be_written_puts_the_approvals_back(
    real_home, monkeypatch  # noqa: F811 - imported fixture
):
    """The data folder and the new secret are written inside the fresh registration's
    rollback, so a failure there takes back the consent record, the set and the record."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    entries = _entries(_APP, _FROZEN_BLOCK)
    assert register_external_app(
        _APP, "1.0.0", _APP, manifest_data=manifest, agent_tools_consent=entries
    ).ok
    held_before = protected_app_state.owner_held_snapshot(_APP)
    set_before = apps_manager._approved_grants_snapshot(_APP)
    meta = apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME
    meta.unlink()

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(protected_app_state, "write_secret", disk_full)
    result = register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest)
    assert not result.ok
    assert "No space left on device" in (result.error or "")
    assert protected_app_state.owner_held_snapshot(_APP) == held_before
    assert apps_manager._approved_grants_snapshot(_APP) == set_before
    assert not meta.exists()


def test_the_install_record_is_read_through_the_screened_owner_reader(monkeypatch, pin_trust):
    """The install record sits in a tree the app can write, so its provenance is read
    through the owner lookup's screened reader (a link into a protected place, an
    oversized file or a non-object is refused there), and a refused read gives none."""
    from pathlib import Path

    _adopt(_MIXED)
    assert app_agent_tools._pinned_record_kind(_APP) == "adopted"
    seen: list[str] = []

    def refused(path, **_kwargs):
        seen.append(Path(path).name)
        return None

    monkeypatch.setattr(apps_manager, "_owner_json", refused)
    app_agent_tools._third_party_cache = None
    assert app_agent_tools._pinned_record_kind(_APP) == ""
    assert app_agent_tools.ceiling_entries(_APP) == frozenset()
    assert seen and set(seen) == {apps_manager.INSTALLED_META_FILENAME}


def test_a_failed_fresh_registration_keeps_a_legacy_folder_secret(
    real_home, monkeypatch  # noqa: F811 - imported fixture
):
    """A copy an older release left in the app's folder is the migration marker: a
    registration that fails removes no file it did not replace."""
    from kiro_crew.apps.manager import register_external_app
    from kiro_crew.dashboard.token_auth_tokens import _legacy_secret_path

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    assert register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest).ok
    (apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME).unlink()
    legacy = _legacy_secret_path(_APP)
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("legacy-secret", encoding="utf-8")

    def disk_full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(apps_manager, "_write_approved_grants", disk_full)
    assert not register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest).ok
    assert legacy.read_text(encoding="utf-8") == "legacy-secret"


def test_the_listing_reads_an_adopted_record_once_per_scan(monkeypatch, pin_trust):
    """The ceiling of an adopted name comes from wheel data, so a record read that fails
    after the key was built cannot cache a listing the next read would not give."""
    _adopt(_MIXED, approve=[_entry(_MIXED, "fkp_host_ls")])
    app_agent_tools._third_party_cache = None

    def reread(_name):
        raise AssertionError("the record was read a second time in one scan")

    monkeypatch.setattr(app_agent_tools, "ceiling_entries", reread)
    assert _third_party_names() == ["fkp_host_ls"]


def test_a_committed_fresh_registration_removes_a_legacy_folder_secret(
    real_home,  # noqa: F811 - imported fixture
):
    """Once the registration commits, the legacy copy goes and the stored secret is the
    one the response carries."""
    from kiro_crew.apps import protected_app_state
    from kiro_crew.apps.manager import register_external_app
    from kiro_crew.dashboard.token_auth_tokens import _legacy_secret_path

    manifest = {**_manifest(_APP, _FROZEN_BLOCK), "version": "1.0.0"}
    assert register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest).ok
    (apps_manager.app_dir(_APP) / apps_manager.INSTALLED_META_FILENAME).unlink()
    legacy = _legacy_secret_path(_APP)
    legacy.write_text("legacy-secret", encoding="utf-8")

    result = register_external_app(_APP, "1.0.0", _APP, manifest_data=manifest)
    assert result.ok and result.secret
    assert protected_app_state.read_secret(_APP) == result.secret
    assert not legacy.exists()
