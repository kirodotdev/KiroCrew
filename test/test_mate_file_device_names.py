# SPDX-License-Identifier: Apache-2.0
"""A Bot named after a Windows device keeps its own file under a name Windows can create.

``mates/agents/Nul.json`` names the NUL device on Windows, so creating a Bot
called ``Nul`` failed at its pre-publish file write (``409 bot_config_unwritable``).
``mate_config.mate_config_path`` gives an id that, less any leading ``_``, starts
with a device name (``constants.WINDOWS_DEVICE_STEMS``) one more leading ``_``,
on every platform, and ``mate_config.mate_id_of_file`` maps a listed file back to
its id. Every reader that resolves a Bot by name finds the file by the ``name``
it declares, so the Bot's chat, worker and editor are unchanged.
"""

from __future__ import annotations

import json

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew import platform_compat
from kiro_crew.agent_sdk import agent_specs
from kiro_crew.mate_config import (
    crewmate_file_on_record,
    has_mate_config,
    mate_config_path,
    mate_id_of_file,
    write_mate_config,
)

#: ``(Bot id, its own file's name)``.
FILE_NAMES = [
    ("scout", "scout.json"),
    ("Nul", "_Nul.json"),
    ("nul", "_nul.json"),
    ("CON", "_CON.json"),
    ("aux.v2", "_aux.v2.json"),
    ("com1", "_com1.json"),
    ("LPT9", "_LPT9.json"),
    # Not device names: only com1-com9 and lpt1-lpt9 are, and only before the first dot.
    ("com10", "com10.json"),
    ("console", "console.json"),
    ("nul-bot", "nul-bot.json"),
    # An id that already looks escaped is escaped again, so it never takes Nul's file.
    ("_nul", "__nul.json"),
    ("_scout", "_scout.json"),
]

skip_on_windows = pytest.mark.skipif(
    platform_compat.IS_WINDOWS, reason="a file named after a device cannot exist on Windows"
)


@pytest.fixture
def layout(monkeypatch, tmp_path):
    """A user-level agents folder, its sibling Bot folder, and an empty checkout."""
    kiro = tmp_path / "home"
    user = kiro / "agents"
    user.mkdir(parents=True)
    mates = kiro / "mates" / "agents"
    mates.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    (checkout / ".kiro" / "agents").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user, mates, checkout


@pytest.mark.parametrize(("mate_id", "file_name"), FILE_NAMES)
def test_a_bot_file_is_named_so_windows_can_create_it(layout, mate_id, file_name):
    _user, mates, _checkout = layout
    assert mate_config_path(mate_id) == mates / file_name
    assert mate_id_of_file(mates / file_name) == mate_id


def test_no_two_bots_share_a_file(layout):
    ids = [mate_id for mate_id, _name in FILE_NAMES]
    assert len({mate_config_path(mate_id).name for mate_id in ids}) == len(ids)


def test_a_bot_named_after_a_device_gets_its_own_file_and_resolves_by_its_name(layout):
    from kiro_crew.acp.harness.kas import resolve_projected_spec
    from kiro_crew.mate_worker import _mate_file_on_disk

    _user, mates, checkout = layout

    path = write_mate_config("Nul")

    assert path == mates / "_Nul.json"
    assert json.loads(path.read_text(encoding="utf-8"))["name"] == "Nul"
    assert has_mate_config("Nul")
    assert crewmate_file_on_record("Nul")
    assert _mate_file_on_disk("Nul")
    # An id that names the escaped file is another Bot, which owns no file here.
    assert not has_mate_config("_Nul")
    # Every by-name reader finds the file by the name it declares.
    assert agent_specs.load_agent_spec(mates, "Nul")["name"] == "Nul"
    assert not agent_specs.agent_spec_absent(mates, "Nul")
    spec, prompt_dir = resolve_projected_spec(paths_mod.kiro_agents_dir(), "Nul", str(checkout))
    assert spec["name"] == "Nul"
    assert prompt_dir == mates


def test_the_overlay_pass_lists_the_escaped_file_under_the_bots_id(layout):
    from kiro_crew.mcp_gateway.mate_overlays import list_mate_sources

    _user, mates, _checkout = layout
    write_mate_config("Nul")
    write_mate_config("scout")

    assert list_mate_sources(mates).files == (mates / "_Nul.json", mates / "scout.json")


@skip_on_windows
def test_a_bare_device_file_an_earlier_build_wrote_keeps_its_name(layout):
    _user, mates, _checkout = layout
    bare = mates / "Nul.json"
    bare.write_text(json.dumps({"name": "Nul", "prompt": "kept"}), encoding="utf-8")

    assert mate_config_path("Nul") == bare
    assert mate_id_of_file(bare) == "Nul"
    assert write_mate_config("Nul") == bare
    assert not (mates / "_Nul.json").exists()


@skip_on_windows
def test_an_escaped_file_beside_a_bare_one_is_not_the_bots(layout):
    """A Bot folder copied from Windows onto a machine that already has the bare file."""
    _user, mates, _checkout = layout
    (mates / "Nul.json").write_text(json.dumps({"name": "Nul"}), encoding="utf-8")
    copied = mates / "_Nul.json"
    copied.write_text(json.dumps({"name": "Nul"}), encoding="utf-8")

    assert mate_id_of_file(copied) == ""
    assert mate_id_of_file(mates / "Nul.json") == "Nul"
