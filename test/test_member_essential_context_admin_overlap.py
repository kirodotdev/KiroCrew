"""The managed-source screen judges the admin overlap once per root table, with the same verdicts.

A workspace that is an admin root, holds one, or sits under one at a managed entry is
admin state itself, so the screen leaves it out of the workspaces a candidate is compared
against (``_admitted_workspaces``). That overlap reads the table alone, so it runs once per
table. These tests hold the screen to the per-path overlap it replaces, kept here as the
oracle: on the same table, every candidate gets the same verdict, in order, with the same
message and managed entry, for named paths and for wildcard discovery. The tables cover
the nearby inputs: a workspace under each managed entry and under a plain one, the admin
root and the home as workspaces, a repeated workspace, one outside every root, both case
spellings, and workspaces reached through a link, which the table resolves before any
overlap is judged.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from kiro_crew import member_essential_context as mec
from kiro_crew.config.loader_document import update_config_locked
from kiro_crew.platform_compat_links import symlink_or_junction

#: A run directory one memory pass works in (``session_work_dir``'s derived shape), and
#: a near miss of it that stays managed.
_RUN_DIR = "memory-consolidation_member-writer-" + "a" * 32 + "_" + "b" * 32
_NEAR_MISS = "memory-consolidation_notes"

#: Entries probed below each workspace and root: managed names in both cases, the run
#: directory and its near miss, and ordinary project content.
_ENTRIES = (
    "memory/x.md",
    "MEMORY.md",
    "Lessons/x.md",
    ".lessons/x.md",
    "lessons.jsonl",
    f"{_RUN_DIR}/x.md",
    f"{_NEAR_MISS}/x.md",
    "members/a.md",
    "src/memory/x.md",
    "notes.md",
)


def _per_path_screen(path: Path, table, *, discovery: bool = False) -> None:
    """The screen as it was when it judged the admin overlap again for every candidate."""
    roots, workspaces, resolved_roots = table
    candidate = Path(os.path.abspath(path))
    in_workspace = False
    for workspace in workspaces:
        workspace = resolved_roots[workspace]
        admin_overlap = False
        for admin in roots:
            admin = resolved_roots[admin]
            if admin.is_relative_to(workspace):
                admin_overlap = True
            elif workspace.is_relative_to(admin):
                top = workspace.relative_to(admin).parts[0].casefold()
                if top in {
                    "members",
                    "member-rules",
                    "member-records",
                    "backups",
                    "trust",
                } or top.startswith(("memory", "lessons")):
                    admin_overlap = True
        if admin_overlap:
            continue
        if candidate.is_relative_to(workspace):
            parts = candidate.relative_to(workspace).parts
            if (
                parts
                and parts[0].casefold().startswith(("memory", "lessons", ".lessons"))
                and (discovery or not mec._is_consolidation_run_dir(parts[0]))
            ):
                raise mec._ManagedEssentialSourceError(
                    f"Essential source {path}: managed memory/member state cannot be a project resource",
                    workspace_entry=parts[0],
                )
            in_workspace = True
    if not in_workspace and any(candidate.is_relative_to(resolved_roots[root]) for root in roots):
        raise mec._ManagedEssentialSourceError(
            f"Essential source {path}: managed memory/member state cannot be a project resource"
        )


def _hoisted_screen(path: Path, table, *, discovery: bool = False) -> None:
    mec._refuse_managed_candidate(path, table, mec._admitted_workspaces(table), discovery=discovery)


def _verdicts(screen, table, *, discovery: bool) -> list[tuple]:
    """*screen*'s verdict on every probe path of *table*, in one fixed order."""
    roots, workspaces, resolved_roots = table
    bases = list(dict.fromkeys([*workspaces, *resolved_roots.values(), *roots]))
    out = []
    for path in [base / entry for base in bases for entry in _ENTRIES] + bases:
        try:
            screen(path, table, discovery=discovery)
        except mec._ManagedEssentialSourceError as exc:
            out.append(("refused", str(exc), exc.workspace_entry))
        else:
            out.append(("ok",))
    return out


def _assert_same_verdicts(table) -> None:
    for discovery in (False, True):
        expected = _verdicts(_per_path_screen, table, discovery=discovery)
        assert _verdicts(_hoisted_screen, table, discovery=discovery) == expected
        refused = [verdict for verdict in expected if verdict[0] == "refused"]
        # Non-vacuity: both refusals occur, under a managed entry and under an admin root.
        assert any(verdict[2] for verdict in refused), discovery
        assert any(verdict[2] is None for verdict in refused), discovery
        assert len(refused) < len(expected), discovery


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kirocrew").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def test_a_workspace_at_every_nearby_position_gets_the_per_path_verdicts(home, tmp_path):
    crew = home / ".kiro" / "crew"
    elsewhere = tmp_path / "elsewhere"
    plain_target = tmp_path / "plain-target"
    members_target = crew / "members" / "linked"
    for folder in (elsewhere, plain_target, members_target):
        folder.mkdir(parents=True)
    plain_link = tmp_path / "plain-link"
    members_link = tmp_path / "members-link"
    symlink_or_junction(plain_target, plain_link)
    symlink_or_junction(members_target, members_link)
    roots = [crew, home / ".kiro/crew", home / ".kirocrew"]
    workspaces = [
        crew / "workspace",
        crew / "workspace-alpha",
        crew / "workspace-alpha",
        crew / "members" / "peer",
        crew / "Members" / "peer",
        crew / "member-rules" / "peer",
        crew / "member-records" / "peer",
        crew / "backups" / "peer",
        crew / "trust" / "peer",
        crew / "memory-store",
        crew / "lessons-archive",
        crew,
        home,
        elsewhere,
        plain_link,
        members_link,
    ]
    for folder in workspaces[:-2]:
        folder.mkdir(parents=True, exist_ok=True)
    # Built as ``_managed_root_table`` builds one: every root resolved before any overlap.
    resolved = {root: mec._comparable_root(root) for root in dict.fromkeys([*roots, *workspaces])}
    table = (roots, workspaces, resolved)

    # A link is judged by its target: into member state is admin state, elsewhere is not.
    # The order and the repeat stay, so a candidate meets the same workspace first.
    assert mec._admitted_workspaces(table) == [
        resolved[crew / "workspace"],
        resolved[crew / "workspace-alpha"],
        resolved[crew / "workspace-alpha"],
        resolved[elsewhere],
        plain_target.resolve(),
    ]
    assert resolved[members_link] == members_target.resolve()
    _assert_same_verdicts(table)


def test_the_table_a_configured_crew_builds_gets_the_per_path_verdicts(home, tmp_path):
    crew = mec.config_dir()
    peer = crew / "members" / "peer"
    peer.mkdir(parents=True)
    linked = tmp_path / "linked-workspace"
    symlink_or_junction(peer, linked)

    def mutate(doc: dict) -> dict:
        doc["workspaces"] = {
            "alpha": {"dir": "workspace-alpha"},
            "peer": {"dir": "members/peer"},
            "linked": {"dir": str(linked)},
            "outside": {"dir": str(tmp_path / "outside")},
        }
        return doc

    update_config_locked(mutate=mutate)
    table = mec._managed_root_table()
    assert len(table[1]) == 5, table[1]
    _assert_same_verdicts(table)
    expected = _verdicts(_per_path_screen, table, discovery=False)

    def scoped_screen(path: Path, _table, *, discovery: bool = False) -> None:
        mec._refuse_managed_source(path, discovery=discovery)

    with mec._managed_roots_scope():
        assert _verdicts(scoped_screen, table, discovery=False) == expected
    assert _verdicts(scoped_screen, table, discovery=False) == expected


@pytest.mark.parametrize(
    ("flavour", "admin", "workspaces", "admitted"),
    [
        pytest.param(
            PureWindowsPath,
            r"C:\Users\Me\.kiro\crew",
            [
                r"c:\users\me\.KIRO\crew\workspace",
                r"C:\USERS\ME\.kiro\crew\MEMBERS\peer",
                r"C:\Users\Me",
                r"D:\elsewhere",
            ],
            [r"c:\users\me\.KIRO\crew\workspace", r"D:\elsewhere"],
            id="windows-folds-case",
        ),
        pytest.param(
            PurePosixPath,
            "/home/me/.kiro/crew",
            [
                "/home/me/.KIRO/crew/members/peer",
                "/home/me/.kiro/crew/MEMBERS/peer",
                "/home/me",
                "/srv/elsewhere",
            ],
            ["/home/me/.KIRO/crew/members/peer", "/srv/elsewhere"],
            id="posix-keeps-case",
        ),
    ],
)
def test_the_overlap_keeps_each_platforms_case_rules(flavour, admin, workspaces, admitted):
    """Containment folds case only where the platform's paths do; a managed top-level
    entry is matched case-folded on every platform."""
    roots = [flavour(admin)]
    spelled = [flavour(workspace) for workspace in workspaces]
    table = (roots, spelled, {path: path for path in [*roots, *spelled]})
    assert mec._admitted_workspaces(table) == [flavour(path) for path in admitted]
