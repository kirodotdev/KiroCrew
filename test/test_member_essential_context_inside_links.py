"""A non-steering glob reads through a link whose target stays inside its root.

An installer keeps each package version in its own folder and points a
``current`` link at the newest one (``<root>/packages/<Pkg>/current -> eventId-<n>``).
The agent spec it generates declares resources through that link. kiro-cli follows
it, so the member snapshot and the KAS reader follow it too, as long as the link's
target stays inside the same admitted root. A link that leaves the root, or that
reaches managed memory state, is still not read.
"""

import os
from pathlib import Path

import member_essential_context_helpers
import pytest

from conftest import make_dir_link
from kiro_crew import member_essential_context as _mec
from kiro_crew.member_essential_context import (
    MemberEssentialContextError,
    documents_for_member,
    projected_launch_paths,
    projected_resource_documents,
)

# Fixtures shared with the sibling modules, bound by assignment so pytest registers
# them for the tests in this module.
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders
env = member_essential_context_helpers.env

_TEMPLATE = "installed-agent"
_PACKAGE = Path(".installer") / "packages" / "Pkg-1.0"
_GLOB = f"{_PACKAGE.as_posix()}/current/context/agent-guide*"


def _installed_package(*, relative_link: bool) -> Path:
    """Lay out an installed package: one version folder and a ``current`` link to it."""
    package = Path.home() / _PACKAGE
    context = package / "eventId-6570207563" / "context"
    context.mkdir(parents=True)
    (context / "agent-guide.md").write_text("PACKAGE_BODY", encoding="utf-8")
    link = package / "current"
    if relative_link:
        os.symlink("eventId-6570207563", link, target_is_directory=True)
    else:
        make_dir_link(link, package / "eventId-6570207563")
    return context / "agent-guide.md"


def _write_global_template(resources: list[str]) -> None:
    agents = Path.home() / ".kiro" / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    member_essential_context_helpers._write_template(agents, _TEMPLATE, resources)


@pytest.mark.parametrize("relative_link", [True, False], ids=["relative-link", "absolute-link"])
def test_an_installer_current_link_inside_the_package_is_read(env, relative_link):
    guide = _installed_package(relative_link=relative_link)
    _write_global_template([f"file://{Path.home() / _GLOB}"])

    bodies = "\n".join(body for _, body in documents_for_member(_TEMPLATE, None))

    assert "PACKAGE_BODY" in bodies
    definition = {"resources": [f"file://{Path.home() / _GLOB}"]}
    assert "PACKAGE_BODY" in projected_resource_documents(definition, str(env.project)).values()
    assert projected_launch_paths(definition, str(env.project)) == [str(guide.resolve())]


@pytest.mark.parametrize(
    "declared",
    [
        ".tools/*.md",
        # The link met by a wildcard component instead of a literal one.
        ".to*/*.md",
        ".tools/**/*.md",
    ],
)
def test_an_absolute_glob_through_a_link_inside_home_is_read(env, declared):
    inside = Path.home() / "real-tools"
    inside.mkdir()
    (inside / "guide.md").write_text("INSIDE_BODY", encoding="utf-8")
    make_dir_link(Path.home() / ".tools", inside)
    _write_global_template([f"file://{Path.home() / declared}"])

    bodies = "\n".join(body for _, body in documents_for_member(_TEMPLATE, None))

    assert "INSIDE_BODY" in bodies


def test_a_linked_document_inside_home_is_read(env):
    real = Path.home() / "notes" / "real.md"
    real.parent.mkdir(parents=True)
    real.write_text("LINKED_FILE_BODY", encoding="utf-8")
    (Path.home() / "notes" / "guide.md").symlink_to(real)
    definition = {"resources": [f"file://{Path.home()}/notes/gui*.md"]}

    assert "LINKED_FILE_BODY" in projected_resource_documents(definition, str(env.project)).values()


def test_a_linked_document_whose_target_changes_suffix_still_refuses(env):
    """``guide.md`` linked to ``guide`` must not pass the glob and fail the .md filter quietly."""
    real = Path.home() / "notes" / "guide"
    real.parent.mkdir(parents=True)
    real.write_text("NO_SUFFIX_BODY", encoding="utf-8")
    (Path.home() / "notes" / "guide.md").symlink_to(real)
    definition = {"resources": [f"file://{Path.home()}/notes/*.md"]}

    with pytest.raises(MemberEssentialContextError, match="linked document or directory"):
        projected_resource_documents(definition, str(env.project))


def test_a_relative_glob_through_a_link_inside_the_project_is_read(env):
    real = env.project / "vendor-real"
    real.mkdir()
    (real / "guide.md").write_text("PROJECT_LINK_BODY", encoding="utf-8")
    make_dir_link(env.project / "vendor", real)
    definition = {"resources": ["file://vendor/*.md"]}

    assert (
        "PROJECT_LINK_BODY" in projected_resource_documents(definition, str(env.project)).values()
    )


def test_an_installer_current_link_that_leaves_home_is_not_read(env, tmp_path):
    outside = tmp_path / "other-volume" / "eventId-1" / "context"
    outside.mkdir(parents=True)
    (outside / "agent-guide.md").write_text("OUTSIDE_BODY", encoding="utf-8")
    package = Path.home() / _PACKAGE
    package.mkdir(parents=True)
    make_dir_link(package / "current", outside.parent)
    _write_global_template([f"file://{Path.home() / _GLOB}"])

    documents = documents_for_member(_TEMPLATE, None)

    assert "OUTSIDE_BODY" not in "\n".join(body for _, body in documents)
    note = dict(documents).get(f"{_mec.ESSENTIAL_OUTSIDE_SKIP_SOURCE}:{_TEMPLATE}")
    assert note is not None and str(package / "current") in note


def test_a_relative_glob_through_a_link_that_leaves_the_project_still_refuses(env, tmp_path):
    volume = tmp_path / "outside-volume"
    volume.mkdir()
    (volume / "guide.md").write_text("OUTSIDE_BODY", encoding="utf-8")
    make_dir_link(env.project / "vendor", volume)
    definition = {"resources": ["file://vendor/*.md"]}

    with pytest.raises(MemberEssentialContextError, match="linked document or directory"):
        projected_resource_documents(definition, str(env.project))


def test_a_link_inside_home_into_a_managed_root_still_refuses(env, monkeypatch):
    """Following a link must not turn managed memory state into a readable source."""
    managed = Path.home() / "crew-data"
    managed.mkdir()
    (managed / "notes.md").write_text("MANAGED_BODY", encoding="utf-8")
    real_table = _mec._managed_root_table

    def _with_extra_admin_root():
        roots, workspaces, resolved = real_table()
        resolved = {**resolved, managed: _mec._comparable_root(managed)}
        return [*roots, managed], workspaces, resolved

    monkeypatch.setattr(_mec, "_managed_root_table", _with_extra_admin_root)
    make_dir_link(Path.home() / ".tools", managed)
    _write_global_template([f"file://{Path.home()}/.tools/*.md"])

    with pytest.raises(MemberEssentialContextError, match="managed"):
        documents_for_member(_TEMPLATE, None)

    # A document link into it: the launch record reads no body, so the walk
    # itself must refuse before it names the managed file.
    notes = Path.home() / "notes"
    notes.mkdir()
    (notes / "guide.md").symlink_to(managed / "notes.md")
    definition = {"resources": [f"file://{notes}/*.md"]}
    with pytest.raises(MemberEssentialContextError, match="managed"):
        projected_launch_paths(definition, str(env.project))
