r"""A member's turn on a WSL distro project runs, and nothing under that folder is read.

On Windows the project gate admits ``\\wsl.localhost\<distro>\...`` and the file gate
refuses it unless a drive letter is linked to it. Modelled on POSIX: the chat folder
module sees a Windows ``os`` stand-in and an empty drive table, and the readers' file gate
is a stand-in that records what it is asked and refuses every share.

The shared ``env`` fixture is in ``member_essential_context_helpers``.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import member_essential_context_helpers
import pytest

import kiro_crew.dashboard.chat_folders as cf
from kiro_crew import agent, context
from kiro_crew import member_essential_context as mec
from kiro_crew import steering_plan
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP, PROVIDER_CLAUDE_CODE
from kiro_crew.context_assembly import inclusion
from kiro_crew.hooks import is_unc_shape

_close_skills_loaders = member_essential_context_helpers._close_skills_loaders
env = member_essential_context_helpers.env

WSL = r"\\wsl.localhost\Ubuntu\home\alice\p"
WSL_OLD = r"\\wsl$\Ubuntu\home\alice\p"
OTHER_SHARE = r"\\fileserver\team\p"


@pytest.fixture
def windows(env, monkeypatch) -> SimpleNamespace:
    """A Windows gateway with no mapped drive, and ``writer-template`` in the user's agents."""
    drives: dict[str, str] = {}
    asked: list[str] = []
    monkeypatch.setattr(cf, "os", SimpleNamespace(name="nt", path=os.path))
    monkeypatch.setattr(cf, "_mapped_drives", lambda: drives)
    real = mec.validate_file_path

    def gate(raw: str, *args, **kw) -> str | None:
        asked.append(str(raw))
        return None if is_unc_shape(str(raw)) else real(raw, *args, **kw)

    monkeypatch.setattr(mec, "validate_file_path", gate)
    agents = Path.home() / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    spec = {
        "name": "writer-template",
        "prompt": "User-level persona.",
        "resources": ["file://notes.md", f"file://{(Path.home() / 'mine.md').as_posix()}"],
    }
    (agents / "writer-template.json").write_text(json.dumps(spec), encoding="utf-8")
    # The project's own relative file name, present under home: it must not stand in.
    (Path.home() / "notes.md").write_text("HOME-NOTES", encoding="utf-8")
    (Path.home() / "mine.md").write_text("MY-ABSOLUTE-GUIDE", encoding="utf-8")
    return SimpleNamespace(env=env, drives=drives, asked=asked)


def _essentials(windows, project: str, **kw) -> str:
    env = windows.env
    return env.builder._build_v2_essentials(
        env.store, member=env.member, project=project, provider_type=PROVIDER_ACP, **kw
    )


@pytest.mark.parametrize("project", [WSL, WSL_OLD])
def test_a_member_turn_on_a_wsl_project_runs_and_names_the_unread_project(windows, project):
    text = _essentials(windows, project)

    assert "User-level persona." in text
    assert "MY-ABSOLUTE-GUIDE" in text
    assert "HOME-NOTES" not in text
    assert project in text
    assert "net use W:" in text and "inside WSL" in text
    assert not [raw for raw in windows.asked if is_unc_shape(raw)]


@pytest.mark.parametrize("where", [{"project": WSL}, {"project": None, "template_dir": WSL}])
@pytest.mark.parametrize("include_project", [True, False])
def test_the_note_is_there_wherever_the_wsl_folder_was_looked_in(windows, where, include_project):
    """Stored memory is withheld in each of these runs, so each has to say so."""
    documents = dict(
        mec.documents_for_member("writer-template", include_project=include_project, **where)
    )

    assert "User-level persona." in documents.values()
    assert WSL in documents[mec.ESSENTIAL_WSL_PROJECT_SKIP_SOURCE]


def test_relative_home_resource_is_delivered_only_without_a_bound_project(windows):
    unbound = dict(mec.documents_for_member("writer-template", None, template_dir=WSL))
    bound = dict(mec.documents_for_member("writer-template", WSL))

    assert "HOME-NOTES" in unbound.values()
    assert "HOME-NOTES" not in bound.values()
    assert not any(is_unc_shape(raw) for raw in windows.asked)


def test_the_kiro_launch_record_does_not_refuse_either(windows):
    launch = mec.kiro_launch_documents("writer-template", WSL)
    assert "MY-ABSOLUTE-GUIDE" in [body for _, body in launch]
    assert "HOME-NOTES" not in [body for _, body in launch]


@pytest.mark.parametrize("name", ["notes.md", ".kiro/steering/**/*.md"])
def test_a_kas_session_start_leaves_the_projects_relative_files_out(windows, name):
    mine = f"file://{(Path.home() / 'mine.md').as_posix()}"
    definition = {"id": "writer-template", "resources": [f"file://{name}", mine]}

    assert list(mec.projected_resource_documents(definition, WSL).values()) == ["MY-ABSOLUTE-GUIDE"]
    assert mec.workspace_native_documents(WSL) == {}
    # kiro-cli may load files this cannot measure, so its launch record is still withheld.
    assert not mec._declared_files_fit(definition, WSL)
    with pytest.raises(mec.MemberEssentialContextError, match="outside admitted root"):
        mec.projected_resource_documents(definition, OTHER_SHARE)


def test_a_claude_code_turn_asks_nothing_of_the_wsl_projects_memory_files(windows, monkeypatch):
    asked: list[str | None] = []
    monkeypatch.setattr(
        steering_plan, "claude_memory_imports_agents_md", lambda p: bool(asked.append(p))
    )
    monkeypatch.setattr(steering_plan, "claude_user_memory_stamps", lambda p: asked.append(p) or {})
    env = windows.env

    text = env.builder._build_v2_essentials(
        env.store,
        member=env.member,
        project=WSL,
        provider_type=PROVIDER_CLAUDE_CODE,
        loads_project_memory=True,
        user_memory_loaded=frozenset({"stamp"}),
    )

    assert "User-level persona." in text
    assert WSL not in asked


def test_a_members_contract_arrives_and_its_withheld_memory_is_named(
    windows, monkeypatch, tmp_path
):
    """The template carries the managed prompt, which only the agent prompt block delivers."""
    contract = tmp_path / "contract.md"
    contract.write_text("MANAGED-CONTRACT-TEXT", encoding="utf-8")
    monkeypatch.setattr(context, "_prompt_path", lambda: contract)
    spec = {"name": "writer-template", "prompt": agent._NATIVE_PROMPT_STUB}
    (Path.home() / ".kiro" / "agents" / "writer-template.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )

    def prompt(*, private_owner: bool) -> str:
        return windows.env.builder._resolve_agent_prompt(
            "writer-template",
            project=WSL,
            mode="",
            session_key="cron:member-task",
            private_owner=private_owner,
            session_start=True,
        )

    assert "MANAGED-CONTRACT-TEXT" in prompt(private_owner=True)
    assert prompt(private_owner=False) == ""
    assert not inclusion._agent_includes_cross_session_context("writer-template", WSL)
    assert "stored memory and lessons are withheld" in _essentials(windows, WSL)


def test_a_template_only_the_wsl_project_holds_says_why_it_is_not_found(windows):
    with pytest.raises(mec.MemberEssentialContextError, match="not found.*net use W:"):
        mec.documents_for_member("only-in-project", WSL)


def test_every_other_refused_project_still_refuses_the_turn(windows):
    """The file gate is not loosened: only the unmapped WSL folder is read as no project."""
    for call in (
        lambda: _essentials(windows, OTHER_SHARE),
        lambda: mec.member_inherits_default_resources(OTHER_SHARE),
        lambda: mec.documents_for_member("writer-template", OTHER_SHARE),
        # The shared template reader has other callers, which withhold on this refusal.
        lambda: mec.resolve_template_path("writer-template", WSL),
    ):
        with pytest.raises(mec.MemberEssentialContextError, match="cannot be read safely"):
            call()


def test_a_wsl_folder_with_a_drive_letter_goes_through_the_file_gate(windows):
    windows.drives["W:"] = r"\\wsl.localhost\Ubuntu"

    assert mec._readable_project(WSL) == WSL
    assert mec._share_as_drive(WSL) == r"W:\home\alice\p"


def test_off_windows_the_same_text_is_an_ordinary_path(monkeypatch):
    monkeypatch.setattr(cf, "os", SimpleNamespace(name="posix", path=os.path))
    assert mec._readable_project(WSL) == WSL
    assert mec._readable_project(None) is None
