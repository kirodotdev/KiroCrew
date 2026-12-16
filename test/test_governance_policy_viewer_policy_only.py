"""The governance viewer reads no profile for a scope enforced from the policy alone.

``edition_locks.policy_permits`` answers its scopes from the installed ceiling
alone, so a host profile row for one of them loads and changes nothing. The
Security page must report what is enforced: the policy control, or
``ungoverned`` (#52353).
"""

from __future__ import annotations

import ast
import dataclasses
import json
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers.security import build_governance_policy_snapshot
from kiro_crew.edition_locks import POLICY_ONLY_SCOPES
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.governance import SCOPE_CATALOG, parse_policy

_SRC = Path(__file__).resolve().parent.parent / "src" / "kiro_crew"

#: Scopes ``policy_permits`` is asked about that a session gate ALSO resolves
#: with the profile, so the viewer keeps composing them. ``network.egress``:
#: the PreToolUse host gate resolves it per session (``governance_permits``).
_ALSO_PROFILE_READ = frozenset({"network.egress"})

_HOST_LOCK = {
    "name": "host-lock",
    "bind": {"type": "surface", "id": "host"},
    "capabilities": {"computer_use": {"enabled": False}},
    "bind_address": {"mode": "allow", "allow": ["127.0.0.1"]},
}


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    d = tmp_path / "profiles"
    d.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", d)
    gp.reset_store()
    yield d
    gp.reset_store()


@pytest.fixture(autouse=True)
def _reset_ctx():
    yield
    ctx_mod.reset_context()


def _install_ceiling(policy_body):
    from kiro_crew.config.loader import KiroCrewConfig

    base = build_default_context(KiroCrewConfig.load())
    ceiling = parse_policy(policy_body) if policy_body is not None else None
    ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))


def _write_host_lock(d):
    (d / "host-lock.json").write_text(json.dumps(_HOST_LOCK), encoding="utf-8")


def _by_scope(snapshot):
    return {row["scope"]: row for row in snapshot["scopes"]}


def test_host_profile_row_for_a_policy_only_scope_is_ungoverned(profiles_dir):
    _install_ceiling(None)
    _write_host_lock(profiles_dir)

    snap = build_governance_policy_snapshot()
    rows = _by_scope(snap)

    assert snap["profile"] == "host-lock"
    for scope in ("capabilities.computer_use", "bind_address"):
        assert rows[scope]["source"] == "ungoverned", scope
        assert rows[scope]["governed"] is False, scope


def test_policy_only_scope_reports_the_policy_whatever_the_profile_says(profiles_dir):
    _install_ceiling(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "capabilities": {"computer_use": {"enabled": False}},
        }
    )
    _write_host_lock(profiles_dir)

    row = _by_scope(build_governance_policy_snapshot())["capabilities.computer_use"]

    assert row["source"] == "policy"
    assert row["detail"]["enabled"] is False


def _module_constants(tree: ast.Module) -> dict[str, str]:
    found: dict[str, str] = {}
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        value = getattr(node, "value", None)
        if isinstance(target, ast.Name) and isinstance(value, ast.Constant):
            if isinstance(value.value, str):
                found[target.id] = value.value
    return found


def _scopes_passed_to_policy_permits() -> set[str]:
    scopes: set[str] = set()
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = _module_constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name != "policy_permits":
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                scopes.add(arg.value)
            elif isinstance(arg, ast.Name) and arg.id in constants:
                scopes.add(constants[arg.id])
            else:
                raise AssertionError(
                    f"{path}:{node.lineno}: policy_permits scope is not a literal or "
                    "module constant; name it so this check can read it"
                )
    return scopes


def test_every_scope_policy_permits_answers_is_declared_policy_only():
    asked = _scopes_passed_to_policy_permits()

    assert "capabilities.computer_use" in asked, "the source scan found nothing"
    assert asked - _ALSO_PROFILE_READ <= POLICY_ONLY_SCOPES
    assert POLICY_ONLY_SCOPES <= set(SCOPE_CATALOG)
