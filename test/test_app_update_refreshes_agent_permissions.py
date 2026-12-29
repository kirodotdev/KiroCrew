"""An app update carries the agent template's ``permissions`` rules to the install.

Once the materialized ``permissions`` block differed from what the bridge last wrote
(a tool or the user added one rule), the whole block counted as the user's and was
kept as it stood on every later update: a rule the template dropped or narrowed
stayed in the install. The block is now rebuilt from the template, and only the
rules the template never had are kept on top of it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from apps_routes_coverage_helpers import APP, _setup_env

from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, enable_app, install_app, update_app
from kiro_crew.apps.routes import register_app


def _source(root: Path, version: str, template: dict[str, Any]) -> Path:
    src = root / f"source-{version}" / APP
    (src / "agents").mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Coverage Test App",
        "description": "App for update tests",
        "author": "tester",
        "agents": ["agents/helper.json"],
    }
    (src / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    (src / "agents" / "helper.json").write_text(json.dumps(template), encoding="utf-8")
    return src


def _template(*rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "helper",
        "model": "auto",
        "tools": ["read"],
        "permissions": {"rules": list(rules)},
    }


_ALLOW_V1 = {
    "capability": "shell",
    "effect": "allow",
    "match": ["git status", "git worktree remove *"],
}
_ALLOW_V2 = {
    "capability": "shell",
    "effect": "allow",
    "match": ["git status", "git worktree remove ../wt/*"],
}
_DENY = {"capability": "shell", "effect": "deny", "match": ["sudo *"]}
# What another tool (or the user) adds to the installed block: a rule no template had.
_USER_RULE = {"capability": "mcp", "effect": "allow", "match": ["creds-agent/*"]}


def _spec(tmp_path: Path) -> Path:
    return tmp_path / "kiro-agents" / f"{APP}--helper.json"


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _install_v1_and_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *added: dict[str, Any]
) -> Path:
    """Install v1, register it, then append *added* to the installed rules."""
    _setup_env(tmp_path, monkeypatch)
    assert install_app(_source(tmp_path, "1.0.0", _template(_ALLOW_V1, _DENY))).ok
    assert enable_app(APP).ok
    register_app(APP)
    spec = _spec(tmp_path)
    config = _read(spec)
    config["permissions"]["rules"].extend(added)
    spec.write_text(json.dumps(config), encoding="utf-8")
    # A boot in between registers again before the update arrives.
    register_app(APP)
    return spec


def _update_to(tmp_path: Path, *rules: dict[str, Any]) -> None:
    assert update_app(_source(tmp_path, "1.1.0", _template(*rules))).ok
    register_app(APP)


class TestUpdateRefreshesAgentPermissions:
    def test_a_rule_the_template_dropped_is_gone_after_update(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install_v1_and_add(tmp_path, monkeypatch, _USER_RULE)

        _update_to(tmp_path, _ALLOW_V1)

        assert _DENY not in _read(spec)["permissions"]["rules"]

    def test_a_template_tightening_replaces_the_old_wider_rule(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install_v1_and_add(tmp_path, monkeypatch, _USER_RULE)

        _update_to(tmp_path, _ALLOW_V2, _DENY)

        rules = _read(spec)["permissions"]["rules"]
        assert _ALLOW_V1 not in rules
        shell_allows = [
            entry
            for rule in rules
            if rule["capability"] == "shell" and rule["effect"] == "allow"
            for entry in rule["match"]
        ]
        assert "git worktree remove *" not in shell_allows
        assert "git worktree remove ../wt/*" in shell_allows

    def test_a_user_added_rule_the_template_never_had_survives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Both a whole rule and one line added to a template rule's ``match`` are the
        user's; the template's own rules follow the new version beneath them."""
        spec = _install_v1_and_add(tmp_path, monkeypatch, _USER_RULE)
        config = _read(spec)
        config["permissions"]["rules"][0]["match"].append("make test")
        spec.write_text(json.dumps(config), encoding="utf-8")

        _update_to(tmp_path, _ALLOW_V2, _DENY)

        assert _read(spec)["permissions"] == {
            "rules": [
                _ALLOW_V2,
                _DENY,
                {"capability": "shell", "effect": "allow", "match": ["make test"]},
                _USER_RULE,
            ]
        }

    def test_a_block_frozen_before_this_fix_follows_the_template(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A record written before the fix has no ``permissions`` at all once the block
        differed. The template's ``allow`` rules then replace the installed allows of
        the same capability; every other installed rule stays, since keeping a deny
        can only narrow."""
        spec = _install_v1_and_add(tmp_path, monkeypatch, _USER_RULE)
        record_path = spec.with_suffix(".template")
        record = _read(record_path)
        record.pop("permissions", None)
        record_path.write_text(json.dumps(record), encoding="utf-8")

        _update_to(tmp_path, _ALLOW_V2, _DENY)

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V2, _DENY, _USER_RULE]}

    def test_a_fresh_install_is_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _setup_env(tmp_path, monkeypatch)
        assert install_app(_source(tmp_path, "1.0.0", _template(_ALLOW_V1, _DENY))).ok
        assert enable_app(APP).ok

        register_app(APP)
        first = _spec(tmp_path).read_bytes()
        register_app(APP)

        assert _read(_spec(tmp_path))["permissions"] == {"rules": [_ALLOW_V1, _DENY]}
        assert _spec(tmp_path).read_bytes() == first
