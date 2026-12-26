"""A ``kirocrew.json`` the rebuild cannot use is never replaced without a copy.

A file that parses but has a wrongly typed ``model`` or ``mcpServers`` keeps every
other field the person wrote, and the whole file is set aside as ``.damaged`` first.
A file that does not parse is set aside before defaults are written over it, at the
rebuild every gateway start runs and not only before a session spawn.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from agent_helpers import _pinned_kiro_cli_version  # noqa: F401
from agent_helpers import _run_install
from mcp_merge_helpers import bundled_defaults

from conftest import requires_symlinks

DESCRIPTION = "Release helper: deploy only on Tuesdays"
RESOURCE = "file:///srv/team/RUNBOOK.md"
SERVER = "my-tracker"


def _spec(tmp_path: Path) -> Path:
    spec = tmp_path / "kiro_agents" / "kirocrew.json"
    spec.parent.mkdir(exist_ok=True)
    return spec


@pytest.mark.parametrize(
    "wrong",
    [{}, {"mcpServers": None}, {"model": ["my-team-model"]}],
    ids=["control-well-typed", "mcpServers-null", "model-list"],
)
def test_a_wrongly_typed_field_does_not_discard_the_rest(tmp_path: Path, wrong):
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    data = {
        "name": "kirocrew",
        "description": DESCRIPTION,
        "model": "my-team-model",
        "tools": ["@" + SERVER],
        "allowedTools": [],
        "resources": [RESOURCE],
        "mcpServers": {SERVER: {"command": "/opt/my-tracker", "args": []}},
        **wrong,
    }
    original = json.dumps(data)
    spec.write_text(original, encoding="utf-8")

    _run_install(tmp_path, cfg_dir)  # the rebuild every gateway start runs

    rebuilt = json.loads(spec.read_text(encoding="utf-8"))
    assert rebuilt["description"] == DESCRIPTION
    assert RESOURCE in rebuilt["resources"]
    assert isinstance(rebuilt["model"], str)
    assert isinstance(rebuilt["mcpServers"], dict)
    if "mcpServers" not in wrong:
        assert SERVER in rebuilt["mcpServers"]
    damaged = spec.with_name("kirocrew.json.damaged")
    if wrong:
        assert damaged.read_text(encoding="utf-8") == original
    else:
        assert not damaged.exists()


def test_a_spec_that_does_not_parse_is_kept_after_the_start_rebuild(tmp_path: Path):
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    whole = json.dumps({"name": "kirocrew", "description": DESCRIPTION, "mcpServers": {}})
    torn = whole[:-1] + ",}"  # one trailing comma
    spec.write_text(torn, encoding="utf-8")

    _run_install(tmp_path, cfg_dir)  # the rebuild every gateway start runs

    assert isinstance(json.loads(spec.read_text(encoding="utf-8")), dict)  # from defaults
    assert spec.with_name("kirocrew.json.damaged").read_text(encoding="utf-8") == torn


def test_a_malformed_always_on_server_is_still_restored_and_the_file_kept(tmp_path: Path):
    # managed_mcp leaves this to the rebuild's defaults fallback on purpose.
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    original = json.dumps(
        {"name": "kirocrew", "description": DESCRIPTION, "mcpServers": {"kirocrew-core": "x"}}
    )
    spec.write_text(original, encoding="utf-8")

    _run_install(tmp_path, cfg_dir)

    assert isinstance(
        json.loads(spec.read_text(encoding="utf-8"))["mcpServers"]["kirocrew-core"], dict
    )
    assert spec.with_name("kirocrew.json.damaged").read_text(encoding="utf-8") == original


def test_the_repair_adds_no_field_the_person_left_out(tmp_path: Path):
    # A spec with no allowedTools keeps none after a wrongly typed model is reset.
    def rebuilt(model) -> dict:
        home = tmp_path / str(type(model).__name__)
        home.mkdir()
        cfg_dir = bundled_defaults(home)
        spec = _spec(home)
        spec.write_text(
            json.dumps(
                {"name": "kirocrew", "model": model, "tools": ["fs_read"], "mcpServers": {}}
            ),
            encoding="utf-8",
        )
        _run_install(home, cfg_dir)
        return json.loads(spec.read_text(encoding="utf-8"))

    good, bad = rebuilt("my-team-model"), rebuilt(["my-team-model"])
    assert bad.get("allowedTools") == good.get("allowedTools")
    assert bad["tools"] == good["tools"]


@requires_symlinks
@pytest.mark.parametrize(
    "content",
    [
        '{"name": "kirocrew", "description": "x",}',
        '{"name": "kirocrew", "description": "from-the-target", "mcpServers": null}',
    ],
    ids=["unparseable", "wrongly-typed"],
)
def test_a_linked_spec_is_replaced_and_its_target_kept(tmp_path: Path, tmp_path_factory, content):
    # A dotfiles link: the rebuild keeps a copy, swaps the link for a working spec,
    # and leaves the file it pointed to untouched.
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    target = tmp_path_factory.mktemp("dotfiles") / "kirocrew.json"
    target.write_text(content, encoding="utf-8")
    spec.symlink_to(target)

    _run_install(tmp_path, cfg_dir)

    assert target.read_text(encoding="utf-8") == content
    assert not spec.is_symlink()
    assert spec.with_name("kirocrew.json.damaged").read_text(encoding="utf-8") == content
    rebuilt = json.loads(spec.read_text(encoding="utf-8"))
    assert isinstance(rebuilt["mcpServers"], dict)
    if "mcpServers" in content:  # wrongly typed: the rest is kept, as for a plain file
        assert rebuilt["description"] == "from-the-target"


def test_a_save_that_finishes_after_the_copy_is_not_written_over(tmp_path: Path, monkeypatch):
    import kiro_crew.agent as agent_mod

    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    whole = json.dumps({"name": "kirocrew", "description": DESCRIPTION, "mcpServers": {}})
    spec.write_text(whole[:-1] + ",}", encoding="utf-8")  # saved halfway
    keep = agent_mod._keep_damaged_copy

    def copy_then_finish_the_save(path, **kwargs):
        kept = keep(path, **kwargs)
        path.write_text(whole, encoding="utf-8")  # the editor finishes its save
        return kept

    monkeypatch.setattr(agent_mod, "_keep_damaged_copy", copy_then_finish_the_save)
    try:
        _run_install(tmp_path, cfg_dir)
    except Exception:  # noqa: BLE001 -- holding is fine; writing over the save is not
        pass

    assert spec.read_text(encoding="utf-8") == whole


def test_a_fix_saved_after_the_copy_is_not_written_over(tmp_path: Path, monkeypatch):
    import kiro_crew.agent as agent_mod

    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    spec.write_text(json.dumps({"name": "kirocrew", "model": ["x"]}), encoding="utf-8")
    fixed = json.dumps({"name": "kirocrew", "model": "my-team-model", "description": DESCRIPTION})
    keep = agent_mod._keep_damaged_copy

    def copy_then_fix(path, **kwargs):
        kept = keep(path, **kwargs)
        path.write_text(fixed, encoding="utf-8")  # the person saves the fix
        return kept

    monkeypatch.setattr(agent_mod, "_keep_damaged_copy", copy_then_fix)
    try:
        _run_install(tmp_path, cfg_dir)
    except Exception:  # noqa: BLE001 -- holding is fine; writing over the fix is not
        pass

    assert spec.read_text(encoding="utf-8") == fixed


def test_a_list_holding_a_wrong_item_takes_the_default(tmp_path: Path):
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    data = {"name": "kirocrew", "description": DESCRIPTION, "model": [], "tools": [{}]}
    spec.write_text(json.dumps(data), encoding="utf-8")

    _run_install(tmp_path, cfg_dir)

    rebuilt = json.loads(spec.read_text(encoding="utf-8"))
    assert rebuilt["description"] == DESCRIPTION
    assert all(isinstance(tool, str) for tool in rebuilt["tools"])


def test_the_repair_keeps_the_names_of_a_list_with_a_wrong_item(tmp_path: Path):
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    data = {"name": "kirocrew", "model": [], "tools": ["fs_read", {}], "allowedTools": "*"}
    spec.write_text(json.dumps(data), encoding="utf-8")

    _run_install(tmp_path, cfg_dir)

    rebuilt = json.loads(spec.read_text(encoding="utf-8"))
    assert "fs_read" in rebuilt["tools"]
    assert rebuilt["allowedTools"] != "*" and "*" not in rebuilt["allowedTools"]


def test_a_fix_saved_before_the_copy_is_not_written_over(tmp_path: Path, monkeypatch):
    import kiro_crew.agent as agent_mod

    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    spec.write_text(json.dumps({"name": "kirocrew", "model": ["x"]}), encoding="utf-8")
    fixed = json.dumps({"name": "kirocrew", "model": "my-team-model", "description": DESCRIPTION})
    set_aside = agent_mod._set_aside_damaged_main_spec

    def fix_then_copy(path, **kwargs):
        path.write_text(fixed, encoding="utf-8")  # the fix lands before the copy reads
        return set_aside(path, **kwargs)

    monkeypatch.setattr(agent_mod, "_set_aside_damaged_main_spec", fix_then_copy)
    try:
        _run_install(tmp_path, cfg_dir)
    except Exception:  # noqa: BLE001 -- holding is fine; writing over the fix is not
        pass

    assert spec.read_text(encoding="utf-8") == fixed


def test_the_repair_keeps_a_knowledge_base_resource(tmp_path: Path):
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    kb = {"type": "knowledgeBase", "source": "file:///srv/team/docs", "name": "team"}
    data = {"name": "kirocrew", "model": [], "resources": [RESOURCE, kb]}
    spec.write_text(json.dumps(data), encoding="utf-8")

    _run_install(tmp_path, cfg_dir)

    rebuilt = json.loads(spec.read_text(encoding="utf-8"))
    assert RESOURCE in rebuilt["resources"] and kb in rebuilt["resources"]


def test_the_repair_keeps_an_all_tools_wildcard_beside_a_shared_server(tmp_path: Path):
    cfg_dir = bundled_defaults(tmp_path)
    shared = {"mcpServers": {"tracker": {"command": "/opt/tracker"}}}
    (tmp_path / "fake_kiro_mcp.json").write_text(json.dumps(shared), encoding="utf-8")
    spec = _spec(tmp_path)
    spec.write_text(json.dumps({"name": "kirocrew", "model": [], "tools": "*"}), encoding="utf-8")

    _run_install(tmp_path, cfg_dir)

    tools = json.loads(spec.read_text(encoding="utf-8"))["tools"]
    assert "*" in tools  # kept, as a list the shared-server sync can extend


def test_the_repair_keeps_a_narrowed_tool_list_against_a_wildcard_default(
    tmp_path: Path, monkeypatch
):
    import kiro_crew.agent as agent_mod

    real_build = agent_mod.build_agent_config

    def build_with_wildcard_tools(**kwargs):  # an agent.json that sets "tools": "*"
        return {**real_build(**kwargs), "tools": "*"}

    monkeypatch.setattr(agent_mod, "build_agent_config", build_with_wildcard_tools)
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    spec.write_text(json.dumps({"name": "kirocrew", "model": [], "tools": ["fs_read"]}), "utf-8")
    _run_install(tmp_path, cfg_dir)
    assert "fs_read" in json.loads(spec.read_text(encoding="utf-8"))["tools"]
    assert json.loads(spec.read_text(encoding="utf-8"))["tools"] != "*"


@requires_symlinks
def test_a_spec_linked_to_a_spec_the_rebuild_rewrites_keeps_a_copy(tmp_path: Path):
    # The heartbeat spec is rewritten later in the same rebuild: the bytes the link
    # held survive in the copy, not in the target.
    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    target = spec.with_name("kirocrew-heartbeat.json")
    torn = '{"name": "kirocrew", "description": "x",}'
    target.write_text(torn, encoding="utf-8")
    spec.symlink_to(target)

    _run_install(tmp_path, cfg_dir)

    assert not spec.is_symlink()
    assert spec.with_name("kirocrew.json.damaged").read_text(encoding="utf-8") == torn


@requires_symlinks
def test_a_linked_spec_in_a_linked_agents_folder_is_left_as_it_is(tmp_path: Path, tmp_path_factory):
    # The agents folder itself is a link (~/.kiro/agents -> ~/agent-specs); the spec
    # links into dotfiles beside it. The owner-only writer refuses a linked folder,
    # so no copy is written there and the spec is left as it is.
    home = tmp_path_factory.mktemp("home")
    real_agents = home / "agent-specs"
    real_agents.mkdir()
    (tmp_path / "kiro_agents").symlink_to(real_agents)
    cfg_dir = bundled_defaults(tmp_path)
    spec = tmp_path / "kiro_agents" / "kirocrew.json"
    target = home / "dotfiles" / "kirocrew.json"
    target.parent.mkdir()
    torn = '{"name": "kirocrew", "description": "x",}'
    target.write_text(torn, encoding="utf-8")
    spec.symlink_to(target)

    try:
        _run_install(tmp_path, cfg_dir)
    except Exception:  # noqa: BLE001 -- holding is fine; writing through the link is not
        pass

    assert target.read_text(encoding="utf-8") == torn
    assert spec.is_symlink()
    assert not (real_agents / "kirocrew.json.damaged").exists()


@requires_symlinks
@pytest.mark.parametrize("read", [None, b'{"swapped": true}'], ids=["refused", "swapped"])
def test_a_linked_spec_the_hardened_reader_refuses_is_left_as_it_is(
    tmp_path: Path, tmp_path_factory, monkeypatch, read
):
    # A sensitive target (refused), or one swapped after the rebuild read it: no copy
    # is written and the link stays, so nothing of the target is carried out.
    import kiro_crew.hooks as hooks

    cfg_dir = bundled_defaults(tmp_path)
    spec = _spec(tmp_path)
    target = tmp_path_factory.mktemp("secrets") / "kirocrew.json"
    content = '{"name": "kirocrew", "description": "secret", "mcpServers": null}'
    target.write_text(content, encoding="utf-8")
    spec.symlink_to(target)
    real = hooks.safe_read_file_bytes
    monkeypatch.setattr(
        hooks,
        "safe_read_file_bytes",
        lambda p: read if p == str(spec) else real(p),
    )

    try:
        _run_install(tmp_path, cfg_dir)
    except Exception:  # noqa: BLE001 -- holding is fine; copying it out is not
        pass

    assert spec.is_symlink() and target.read_text(encoding="utf-8") == content
    assert not spec.with_name("kirocrew.json.damaged").exists()


@requires_symlinks
def test_the_one_set_aside_writer_copies_a_linked_spec(tmp_path: Path, tmp_path_factory):
    # One writer of ``.damaged`` for the rebuild and the session start alike.
    import kiro_crew.agent as agent_mod

    spec = _spec(tmp_path)
    target = tmp_path_factory.mktemp("dotfiles") / "kirocrew.json"
    torn = b'{"name": "kirocrew",'
    target.write_bytes(torn)
    spec.symlink_to(target)

    assert agent_mod._set_aside_damaged_main_spec(spec, expected=b"other") is None
    kept = agent_mod._set_aside_damaged_main_spec(spec, expected=torn)

    assert kept == spec.with_name("kirocrew.json.damaged")
    assert kept.read_bytes() == torn and spec.is_symlink()
