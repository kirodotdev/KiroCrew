"""E9 holds each flag an automatic update waits for the owner on, and the swap agrees with E9.

An adoption has no owner step, like an automatic update. So
``builtin_adoption_checks.widening_refusal`` reads the automatic update's own list,
``update_consent._BOOL_FIELDS``, and an adopted copy turns a flag on only where the copy it
replaces does; ``_LEFT_TO_ANOTHER_READING`` names the flags the loop leaves to another
reading, each with its reason. The held-back check of E9 and the one of the adoption swap
(``manager_install.update_app``) carry the same families (``ADOPTION_CARRIED_FAMILIES``),
so a tree E9 passes is one the real swap adopts, and one E9 holds back the swap refuses.
A carried entry the copy's approval does not cover stays unapproved after the swap.

The flag checks are pure. The swap cases run the real ``adopt_builtin_record`` on the
adoption tests' fixture built-in, offline: the git fetch clones a local bare repository.
Owning spec: app-kit-platform.md § 33, "E9 reads the automatic update's own list".
"""

from __future__ import annotations

import json
from typing import Any

import git_repo_templates
import pytest
from builtin_adoption_helpers import (
    NAME,
    REPOSITORY,
    build_world,
    requires_git,
    shipped_manifest,
    write_builtin_record,
)

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import manager, update_consent
from kiro_crew.apps.builtin_adoption_baseline import (
    GrantBaseline,
    deleted_copy_baseline,
    freeze_grant_inputs,
)
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.config.loader import _invalidate_config_cache

WIDENING = "permission_widening"
#: What a flag needs beside it to grant anything: ``memberThreads`` is the scope of a
#: ``sessionApproval``, so in its case both copies hold that grant.
_CARRIER: dict[str, dict[str, Any]] = {"memberThreads": {"sessionApproval": True}}
#: The one flag a pinned tree may turn on past its copy: it grants nothing (§ 23a).
_GRANTS_NOTHING = "hiddenSessions"

repo_templates = git_repo_templates.repo_templates  # the fixture, bound for this module


def _manifest(**permissions: Any) -> AppManifest:
    return AppManifest.from_dict({"name": NAME, "version": "1.0.0", "permissions": permissions})


def _copy(**permissions: Any) -> GrantBaseline:
    """What a frozen copy declaring *permissions* gives E9: the record a start writes from it."""
    return deleted_copy_baseline(freeze_grant_inputs({"permissions": permissions}))


# -- E9 reads the automatic update's list ---------------------------------------------


@pytest.mark.parametrize("flag", update_consent._BOOL_FIELDS)
def test_a_pinned_tree_turns_on_no_update_gated_flag_its_copy_lacks(flag: str) -> None:
    """Every flag of the list, read from it, so one added there later is held here too."""
    carrier = _CARRIER.get(flag, {})
    declares = {**carrier, flag: True}
    newly = checks.widening_refusal(_manifest(**declares), _copy(**carrier))
    assert newly == (None if flag == _GRANTS_NOTHING else WIDENING)
    assert checks.widening_refusal(_manifest(**declares), _copy(**declares)) is None
    assert checks.widening_refusal(_manifest(**carrier), _copy(**declares)) is None


def test_the_flags_left_to_another_reading_are_named_each_with_its_reason() -> None:
    """A review list: a new exception is a decision a person reads, so the set is pinned."""
    assert set(checks._LEFT_TO_ANOTHER_READING) == {
        _GRANTS_NOTHING,
        "sessionApproval",
        "memberThreads",
    }
    for flag, reason in checks._LEFT_TO_ANOTHER_READING.items():
        assert flag in update_consent._BOOL_FIELDS, flag
        assert reason.strip(), flag


def test_session_control_is_judged_as_the_swap_judges_it() -> None:
    """The grant newly declared, or its scope newly declared on a held grant, and no more."""
    assert checks.widening_refusal(_manifest(sessionApproval=True), _copy()) == WIDENING
    scoped = _manifest(sessionApproval=True, memberThreads=True)
    assert checks.widening_refusal(scoped, _copy(sessionApproval=True)) == WIDENING
    # A bare scope grants nothing, the answer ``update_app`` gives it too.
    assert checks.widening_refusal(_manifest(memberThreads=True), _copy()) is None


def test_hiding_its_own_chats_is_left_to_the_pinned_tree() -> None:
    assert checks.widening_refusal(_manifest(hiddenSessions=True), _copy()) is None


def test_only_a_literal_true_declares_a_flag() -> None:
    assert checks.widening_refusal(_manifest(agentTurns="true"), _copy()) is None
    assert checks.widening_refusal(_manifest(agentTurns=True), _copy(agentTurns=False)) == WIDENING
    assert checks.widening_refusal(_manifest(agentTurns=True), _copy(agentTurns="true")) == WIDENING


def test_a_copy_that_cannot_be_read_vouches_for_no_flag() -> None:
    unreadable = GrantBaseline(permissions=None, grants=None, approved=None)
    assert checks.widening_refusal(_manifest(agentTurns=True), unreadable) == WIDENING
    assert checks.widening_refusal(_manifest(), unreadable) is None


# -- the swap carries what E9 carries ------------------------------------------------

#: The fixture built-in's own permissions, on both copies of every case below.
_BASE: dict[str, Any] = shipped_manifest()["permissions"]
_BACKEND = {"entryPoint": "server.py", "port": "auto"}
_TOOLS = {
    "route": "agent-tools",
    "tools": [
        {
            "name": "fixture_former_note",
            "title": "Post a note",
            "description": "Post one note to an item.",
            "inputSchema": {
                "type": "object",
                "properties": {"item_id": {"type": "string", "maxLength": 64}},
                "required": ["item_id"],
            },
        }
    ],
}
#: How a manifest declares an entry of each carried family: its ``permissions`` keys and
#: its other top-level keys.
_DECLARES: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {
    "agentTools": ({}, {"agentTools": _TOOLS, "backend": _BACKEND}),
    "workflows": ({"workflows": ["research"]}, {}),
    "members": ({"members": True}, {}),
    "unattended": ({"unattended": True}, {}),
    "slack": ({"slack": True}, {}),
    "pods": ({"pods": True}, {}),
    "pullRequests": ({"pullRequests": True}, {}),
    "hosts": ({"hosts": True}, {}),
    "webhookConnections": ({"webhookConnections": True}, {}),
}


@pytest.fixture
def adoption(tmp_path, monkeypatch, repo_templates, sel_private_root):
    """A factory: the fixture built-in's copy, its pinned tree and the baseline E9 reads.

    The baseline approves everything the copy declares but *unapproved*, which a record
    whose stored set predates that family, or holds no approval of it, carries.
    """

    def make(permissions, extra, *, pinned=None, unapproved=None):
        copy = shipped_manifest(permissions=permissions, **extra)
        world = build_world(
            tmp_path,
            monkeypatch,
            templates=repo_templates,
            wheel_manifest=copy,
            permissions=permissions if pinned is None else pinned,
            **extra,
        )
        monkeypatch.setattr(manager, "discover_builtin_apps", lambda: [])
        write_builtin_record(manifest=copy)
        _invalidate_config_cache()
        grants = grant_source(copy) or {}
        approved = {family: list(entries) for family, entries in grants.items()}
        if unapproved is not None:
            approved[unapproved] = []
        baseline = GrantBaseline(
            permissions=Permissions.from_dict(copy["permissions"]), grants=grants, approved=approved
        )
        tree = json.loads((world.tree / "app.json").read_text(encoding="utf-8"))
        return world, baseline, AppManifest.from_dict(tree)

    yield make
    manager.invalidate_orphan_cache()


def _held(baseline: GrantBaseline, manifest: AppManifest) -> dict[str, list[str]]:
    """What the held-back check of both E9 and the swap holds, before either carries any."""
    declared = grant_source(manifest)
    approved = manager._approved_grants_after_manifest_change(
        existing_approved=baseline.approved,
        old_permissions=baseline.grants,
        new_permissions=declared,
    )
    held = manager._held_back_entries(approved, declared)
    return {family: entries for family, entries in held.items() if entries}


def _swap(world, baseline):
    return manager.adopt_builtin_record(
        NAME, world.tree, repository=REPOSITORY, commit=world.commit, baseline=baseline
    )


@requires_git
@pytest.mark.parametrize("family", checks.ADOPTION_CARRIED_FAMILIES)
def test_the_real_swap_adopts_a_tree_e9_passes_for_each_carried_family(adoption, family):
    assert family in _DECLARES, f"add how a manifest declares an entry of {family!r}"
    permissions, extra = _DECLARES[family]
    world, baseline, manifest = adoption({**_BASE, **permissions}, extra, unapproved=family)
    held = _held(baseline, manifest)
    assert list(held) == [family], "the case holds back this family alone"

    assert checks.widening_refusal(manifest, baseline) is None
    result = _swap(world, baseline)
    assert result.ok, (result.error_code, result.error)
    record = manager._read_installed(NAME)
    assert record is not None
    assert (record.origin, record.sourceCommit) == ("registry", world.commit)
    # Carried, not approved: each held entry still waits for the owner after the swap.
    stored = manager._read_approved_grants(NAME) or {}
    for entry in held[family]:
        assert entry not in stored.get(family, []), (family, entry)


@requires_git
def test_a_family_neither_carries_is_held_back_by_both(adoption):
    """The other direction: what E9 refuses, the swap refuses too, and nothing moves."""
    pinned = {**_BASE, "api": [*_BASE["api"], "/api/browse-dirs"]}
    world, baseline, manifest = adoption(dict(_BASE), {}, pinned=pinned)
    assert list(_held(baseline, manifest)) == ["api"]

    assert checks.widening_refusal(manifest, baseline) == WIDENING
    refused = _swap(world, baseline)
    assert (refused.ok, refused.error_code) == (False, "adoption_would_widen")
    assert manager.builtin_owns_installed(NAME)
