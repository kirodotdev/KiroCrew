"""A workspace-relative ``skill://`` mapping reads and saves as the chat's project skill.

kiro-cli reads ``skill://.kiro/skills/<name>/SKILL.md`` against its cwd, the chat's
project (``agent_skill_globs``' rule). The Agent Templates editor must show the skill
the chat loads, not the ``~/.kiro/skills`` copy above a user-dir spec, and a save that
keeps it must keep the URI.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from test_agent_template_skills import _make_skill, _Slot

from kiro_crew.agent_discovery import clear_list_agents_cache, expand_skill_uri
from kiro_crew.dashboard.handlers._shared import agent_skill_views, apply_skill_mapping

RELATIVE = "skill://.kiro/skills/release/SKILL.md"
HOME_RELEASE = "skill://~/.kiro/skills/release/SKILL.md"
OTHER = "skill://~/.kiro/skills/other/SKILL.md"


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", home / ".kiro" / "agents")
    clear_list_agents_cache()
    yield home
    clear_list_agents_cache()


class _State:
    """Chat slots by name, plus the refresh hook a successful PATCH calls."""

    _agent_folder_signatures: dict = {}

    def __init__(self, **projects: Path | None):
        self._slots = {name: _Slot(p) for name, p in projects.items()}

    def push_refresh(self, kind: str) -> None:
        pass


def _setup(home: Path, tmp_path: Path, *, user_copy: bool = True) -> Path:
    project = tmp_path / "proj"
    _make_skill(project / ".kiro" / "skills", "release")
    _make_skill(home / ".kiro" / "skills", "other")
    if user_copy:
        _make_skill(home / ".kiro" / "skills", "release")
    (home / ".kiro" / "agents").mkdir(parents=True, exist_ok=True)
    return project


@pytest.mark.parametrize(
    "key", ["chat-1", "", "dashboard:ui"], ids=["chat-key", "no-key", "card-step-key"]
)
@pytest.mark.parametrize("user_copy", [True, False], ids=["user-copy", "project-only"])
def test_relative_mapping_reads_back_as_the_project_skill(fake_home, tmp_path, user_copy, key):
    project = _setup(fake_home, tmp_path, user_copy=user_copy)
    agent = fake_home / ".kiro" / "agents" / "shipper.json"
    data = {"name": "shipper", "resources": ["file://.kiro/steering/**/*.md", RELATIVE]}
    # What the runtime loads for this agent in this chat (agent_skill_globs' rule).
    loads = expand_skill_uri(RELATIVE, agent, project_dir=project)
    assert loads == str(project / ".kiro" / "skills" / "release" / "SKILL.md")

    keys, unmanaged = agent_skill_views(data, agent, _State(**{"chat-1": project}), key)

    assert (keys, unmanaged) == (["kiro-workspace/release"], [])


@pytest.mark.parametrize(
    "spec_dir,own,other,key",
    [
        ("home", True, False, "kiro-workspace/release"),
        ("project", True, False, "kiro-workspace/release"),
        # With no project, a relative URI still anchors above the spec, as the
        # runtime reads it for that chat, even while another chat has one.
        ("home", False, False, "kiro-user/release"),
        ("home", False, True, "kiro-user/release"),
    ],
    ids=["home-spec", "project-spec", "no-project", "other-chat-project"],
)
def test_saving_a_kept_relative_mapping_keeps_its_uri(
    fake_home, tmp_path, spec_dir, own, other, key
):
    """The person keeps ``release`` and adds ``other``. A user-dir spec's mapping must not
    move to the ``~/.kiro/skills`` copy, nor a project spec's to this machine's path."""
    project = _setup(fake_home, tmp_path)
    agent = (fake_home if spec_dir == "home" else project) / ".kiro" / "agents" / "shipper.json"
    data = {"name": "shipper", "resources": [RELATIVE]}
    state = _State(**{"chat-1": project if own else None, **({"chat-2": project} if other else {})})
    keys, _unmanaged = agent_skill_views(data, agent, state, "chat-1")

    _applied, unknown, uris, _snap = apply_skill_mapping(
        data, agent, state, [*keys, "kiro-user/other"], "chat-1"
    )

    assert keys == [key]
    assert unknown == []
    assert data["resources"] == [RELATIVE, OTHER]
    assert uris == [RELATIVE, OTHER]


@pytest.mark.parametrize(
    "root,key,saved",
    [
        ("~", "kiro-user/release", HOME_RELEASE),
        ("project", "kiro-workspace/release", None),
        # An absolute path under the home folder is written in ~/ form on save.
        ("home", "kiro-user/release", HOME_RELEASE),
    ],
    ids=["home-uri", "absolute-uri", "absolute-uri-under-home"],
)
def test_home_and_absolute_mappings_read_and_save_as_before(fake_home, tmp_path, root, key, saved):
    project = _setup(fake_home, tmp_path)
    folder = {"~": "~", "project": project.as_posix(), "home": fake_home.as_posix()}[root]
    uri = f"skill://{folder}/.kiro/skills/release/SKILL.md"
    agent = fake_home / ".kiro" / "agents" / "shipper.json"
    data = {"name": "shipper", "resources": [uri]}
    state = _State(**{"chat-1": project})

    keys, _unmanaged = agent_skill_views(data, agent, state, "chat-1")
    apply_skill_mapping(data, agent, state, [*keys, "kiro-user/other"], "chat-1")

    assert keys == [key]
    assert data["resources"] == [saved or uri, OTHER]


@pytest.mark.parametrize("order", ["relative-first", "home-first"])
def test_a_skill_a_path_also_maps_saves_as_before(fake_home, tmp_path, order):
    """With no project both URIs name the home copy: the save writes it once, in ~/ form."""
    _setup(fake_home, tmp_path)
    agent = fake_home / ".kiro" / "agents" / "shipper.json"
    pair = [RELATIVE, HOME_RELEASE] if order == "relative-first" else [HOME_RELEASE, RELATIVE]
    data = {"name": "shipper", "resources": pair}
    state = _State(**{"chat-1": None})

    keys, _unmanaged = agent_skill_views(data, agent, state, "chat-1")
    apply_skill_mapping(data, agent, state, [*keys, "kiro-user/other"], "chat-1")

    assert keys == ["kiro-user/release"]
    assert data["resources"] == [HOME_RELEASE, OTHER]


@pytest.mark.parametrize(
    "key",
    ["chat-1", "", "dashboard:ui", "dashboard:chat-closed"],
    ids=["requesting-chat", "no-key-page", "card-step", "closed-chat"],
)
def test_the_patch_reply_reads_the_mapping_against_the_requesting_chat(
    fake_home, tmp_path, monkeypatch, key
):
    """With two chats on two projects, the reply must still name the requesting chat's
    skill: the editor takes it as its next state, and a missing key would unmap it.
    The Agent Templates page sends no key: then the one project the chats share answers.
    A change card's step sends ``dashboard:ui``, which names no chat: the same project,
    as for the key of a chat that has since closed."""
    from kiro_crew.dashboard.handlers import agents as agents_handlers

    project = _setup(fake_home, tmp_path)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    monkeypatch.setenv("KIRO_HOME", str(fake_home / "ambient-kiro"))
    agents_dir = fake_home / ".kiro" / "agents"
    spec = agents_dir / "shipper.json"
    spec.write_text(json.dumps({"name": "shipper", "resources": [RELATIVE]}), encoding="utf-8")
    # The agent facade forwards this to the spec-file owner the handler reads.
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir)

    others = {"chat-2": tmp_path / "elsewhere"} if key == "chat-1" else {}

    class _Request:
        method = "PATCH"
        match_info = {"name": "shipper"}
        query: dict[str, str] = {}
        headers = {"X-Session-Key": key} if key else {}
        app = {"state": _State(**{"chat-1": project}, **others)}

        async def json(self):
            return {"skills": ["kiro-workspace/release", "kiro-user/other"]}

    resp = asyncio.run(agents_handlers.api_agent_detail(_Request()))

    assert resp.status == 200, resp.text
    assert json.loads(resp.text)["skills"] == ["kiro-workspace/release", "kiro-user/other"]
    assert json.loads(spec.read_text(encoding="utf-8"))["resources"] == [RELATIVE, OTHER]


@pytest.mark.parametrize("user_copy", [True, False], ids=["user-copy", "project-only"])
@pytest.mark.parametrize("change", ["keep-and-add", "remove"])
@pytest.mark.parametrize("ui_chat", [False, True], ids=["no-ui-chat", "chat-named-ui"])
def test_a_change_card_saves_the_mapping_its_snapshot_read(
    fake_home, tmp_path, monkeypatch, user_copy, change, ui_chat
):
    """A change card reads the skills with no key and applies them with ``dashboard:ui``.
    Both must read the mapping against the same project: a kept skill keeps its URI, and
    a skill the card removes leaves the spec instead of staying loaded. The key is the
    browser's placeholder, so an open chat named ``ui`` with no project changes nothing."""
    from kiro_crew.dashboard import change_cards_readers
    from kiro_crew.dashboard.handlers import agents as agents_handlers

    project = _setup(fake_home, tmp_path, user_copy=user_copy)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    monkeypatch.setenv("KIRO_HOME", str(fake_home / "ambient-kiro"))
    agents_dir = fake_home / ".kiro" / "agents"
    spec = agents_dir / "shipper.json"
    spec.write_text(json.dumps({"name": "shipper", "resources": [RELATIVE]}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir)
    state = _State(**{"chat-1": project}, **({"ui": None} if ui_chat else {}))

    params = {"template": "shipper", "fields": []}
    read = change_cards_readers._template_state_with_skills(params, state)["fields"]["skills"]
    assert read == ["kiro-workspace/release"]
    skills = [*read, "kiro-user/other"] if change == "keep-and-add" else []

    class _Request:
        method = "PATCH"
        match_info = {"name": "shipper"}
        query: dict[str, str] = {}
        headers = {"X-Session-Key": "dashboard:ui"}
        app = {"state": state}

        async def json(self):
            return {"skills": skills}

    resp = asyncio.run(agents_handlers.api_agent_detail(_Request()))

    assert resp.status == 200, resp.text
    assert json.loads(resp.text)["skills"] == skills
    # A save that leaves no resources drops the key, as it does on main.
    saved = json.loads(spec.read_text(encoding="utf-8")).get("resources", [])
    assert saved == ([RELATIVE, OTHER] if change == "keep-and-add" else [])


@pytest.mark.parametrize("change", ["keep-and-add", "remove"])
def test_a_change_card_keeps_a_mapping_its_snapshot_did_not_show(
    fake_home, tmp_path, monkeypatch, change
):
    """A chat named ``ui`` on a project of its own beside another chat's: the open chats
    share no project, so the card's no-key snapshot shows no ``kiro-workspace/`` skill.
    A mapping into the ``ui`` chat's project is not among the skills the card read, so
    its step must leave that mapping in the spec, whether it adds a skill or clears them."""
    from kiro_crew.dashboard import change_cards_readers
    from kiro_crew.dashboard.handlers import agents as agents_handlers

    project = _setup(fake_home, tmp_path)
    ui_project = tmp_path / "ui-proj"
    _make_skill(ui_project / ".kiro" / "skills", "uionly")
    mapped = f"skill://{ui_project.as_posix()}/.kiro/skills/uionly/SKILL.md"
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )
    monkeypatch.setenv("KIRO_HOME", str(fake_home / "ambient-kiro"))
    agents_dir = fake_home / ".kiro" / "agents"
    spec = agents_dir / "shipper.json"
    spec.write_text(json.dumps({"name": "shipper", "resources": [mapped]}), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir)
    state = _State(**{"chat-1": project, "ui": ui_project})

    params = {"template": "shipper", "fields": []}
    read = change_cards_readers._template_state_with_skills(params, state)["fields"]["skills"]
    assert read == []
    skills = [*read, "kiro-user/other"] if change == "keep-and-add" else []

    class _Request:
        method = "PATCH"
        match_info = {"name": "shipper"}
        query: dict[str, str] = {}
        headers = {"X-Session-Key": "dashboard:ui"}
        app = {"state": state}

        async def json(self):
            return {"skills": skills}

    resp = asyncio.run(agents_handlers.api_agent_detail(_Request()))

    assert resp.status == 200, resp.text
    assert json.loads(resp.text)["skills"] == skills
    saved = json.loads(spec.read_text(encoding="utf-8")).get("resources", [])
    assert saved == ([mapped, OTHER] if change == "keep-and-add" else [mapped])
