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
from unittest.mock import MagicMock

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

    def test_a_block_frozen_before_this_fix_keeps_its_limits_and_withholds_other_allows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A record written before the fix has no ``permissions`` at all once the block
        differed, so which installed rules were the template's is unknown. Every
        installed deny and ask stays, since keeping one can only narrow; an installed
        allow the new template does not have is withheld, logged and audited, even
        when the new template allows nothing of that capability."""
        import kiro_crew.apps.agent_permissions_merge as merge_mod

        audit = MagicMock()
        spec = _install_v1_and_add(tmp_path, monkeypatch, _USER_RULE)
        monkeypatch.setattr(merge_mod, "sel", lambda: audit)
        record_path = spec.with_suffix(".template")
        record = _read(record_path)
        record.pop("permissions", None)
        record_path.write_text(json.dumps(record), encoding="utf-8")

        _update_to(tmp_path, _DENY)

        assert _read(spec)["permissions"] == {"rules": [_DENY]}
        (call,) = [
            c
            for c in audit.log_api_access.call_args_list
            if c.kwargs.get("operation") == "app_agent_permissions_withheld"
        ]
        assert "creds-agent/*" in call.kwargs["resources"]
        assert "git worktree remove *" in call.kwargs["resources"]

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


def _edit(spec: Path, edit: Any) -> None:
    """Apply *edit* to the installed block on disk, as the owner would."""
    config = _read(spec)
    edit(config["permissions"])
    spec.write_text(json.dumps(config), encoding="utf-8")


def _update(tmp_path: Path, version: str, template: dict[str, Any]) -> None:
    assert update_app(_source(tmp_path, version, template)).ok
    register_app(APP)


def _install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: dict[str, Any]) -> Path:
    _setup_env(tmp_path, monkeypatch)
    assert install_app(_source(tmp_path, "1.0.0", template)).ok
    assert enable_app(APP).ok
    register_app(APP)
    return _spec(tmp_path)


_OWNER_DENY = {"capability": "shell", "effect": "deny", "match": ["rm -rf *"]}


class TestOwnerEditsToTemplateRules:
    """The owner's removals, narrowings and additions are read against the template's
    last block, so the merge keeps each of them, not only the additions."""

    def test_a_template_line_the_owner_removed_stays_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"][0]["match"].remove("git worktree remove *"))

        register_app(APP)
        after_boot = _read(spec)["permissions"]
        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY))

        kept = {"capability": "shell", "effect": "allow", "match": ["git status"]}
        assert after_boot == {"rules": [kept, _DENY]}
        assert _read(spec)["permissions"] == {"rules": [kept, _DENY]}

    def test_a_whole_template_rule_the_owner_removed_stays_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].pop(0))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY]}

    def test_an_exclude_the_owner_put_on_a_template_rule_replaces_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        narrowed = {**_ALLOW_V1, "exclude": ["git worktree remove /*"]}
        _edit(spec, lambda block: block["rules"].__setitem__(0, narrowed))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY, narrowed]}

    def test_an_owner_deny_with_an_empty_match_survives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``match: []`` is every resource to KAS, so it is one unconditional rule."""
        every_server = {"capability": "mcp", "effect": "deny", "match": []}
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].append(every_server))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V2, _DENY))

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V2, _DENY, every_server]}

    def test_an_explicit_null_exclude_is_not_rewritten_into_a_grant(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """KAS refuses ``exclude: null``; dropping the key would relay the allow."""
        from kiro_crew.acp.kas_permissions import projection_accepts

        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        refused = {"capability": "shell", "effect": "allow", "match": ["make *"], "exclude": None}
        _edit(spec, lambda block: block["rules"].append(refused))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V2, _DENY))

        block = _read(spec)["permissions"]
        assert refused in block["rules"]
        assert not projection_accepts(block)

    def test_two_owner_rules_with_the_same_exclude_stay_two_rules(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        first = {"capability": "mcp", "effect": "allow", "match": ["one/*"], "exclude": ["*/x"]}
        second = {"capability": "mcp", "effect": "allow", "match": ["two/*"], "exclude": ["*/x"]}
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].extend([first, second]))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V2, _DENY))

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V2, _DENY, first, second]}

    def test_an_empty_or_reordered_exclude_is_the_same_template_rule(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        curl = {"capability": "shell", "effect": "allow", "match": ["curl *"]}
        posts = {
            "capability": "shell",
            "effect": "allow",
            "match": ["wget *"],
            "exclude": ["wget -O *", "wget --post-data *"],
        }
        spec = _install(tmp_path, monkeypatch, _template(curl, posts, _DENY))

        def rewrite(block: dict[str, Any]) -> None:
            block["rules"][0]["exclude"] = []
            block["rules"][1]["exclude"] = list(reversed(posts["exclude"]))
            block["rules"].append(_OWNER_DENY)

        _edit(spec, rewrite)

        _update(tmp_path, "1.1.0", _template(_DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY, _OWNER_DENY]}


class TestOwnerRulesAcrossTemplateVersions:
    def test_an_owner_allow_beside_a_template_with_no_block_survives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        owner_allow = {"capability": "shell", "effect": "allow", "match": ["make test"]}
        spec = _install(tmp_path, monkeypatch, {"name": "helper", "model": "auto", "tools": []})
        config = _read(spec)
        config["permissions"] = {"rules": [owner_allow]}
        spec.write_text(json.dumps(config), encoding="utf-8")
        register_app(APP)

        _update(tmp_path, "1.1.0", _template(_ALLOW_V2))

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V2, owner_allow]}

    def test_a_deny_the_owner_added_outlives_a_template_that_shipped_it_for_a_while(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _OWNER_DENY))
        _update(tmp_path, "1.2.0", _template(_ALLOW_V1))

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V1, _OWNER_DENY]}

    def test_an_owner_deny_beside_a_new_policy_bundle_survives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))

        bundled = _template(_DENY)
        bundled["permissions"]["policies"] = ["app-readonly"]
        _update(tmp_path, "1.1.0", bundled)

        assert _read(spec)["permissions"] == {
            "rules": [_DENY, _OWNER_DENY],
            "policies": ["app-readonly"],
        }

    def test_an_empty_policies_list_still_takes_a_new_template_deny(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1))

        def rewrite(block: dict[str, Any]) -> None:
            block["policies"] = []
            block["rules"].append(_OWNER_DENY)

        _edit(spec, rewrite)

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY))

        assert _read(spec)["permissions"]["rules"] == [_ALLOW_V1, _DENY, _OWNER_DENY]

    def test_a_merge_the_projection_would_refuse_keeps_the_installed_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """199 template rules, the owner's deny and one new template rule is past the
        rule cap: written, KAS would refuse every rule, the owner's deny with them."""
        from kiro_crew.acp.kas_permissions import projection_accepts

        rules = [
            {"capability": "shell", "effect": "deny", "match": [f"tool{i} *"]} for i in range(199)
        ]
        spec = _install(tmp_path, monkeypatch, _template(*rules))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))
        installed = _read(spec)["permissions"]

        _update(tmp_path, "1.1.0", _template(*rules, _DENY))

        block = _read(spec)["permissions"]
        assert block == installed
        assert projection_accepts(block)

    def test_a_failed_record_write_does_not_leave_a_stale_baseline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The update drops the template's deny but its record is not written. Had the
        old record stayed, the owner's own copy of that deny would read as the
        template's next time and be removed."""
        import kiro_crew.apps.bridges as bridges

        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        real_write = bridges.atomic_write

        def failing_record_write(path: Path, data: Any, *args: Any, **kwargs: Any) -> None:
            if Path(path).suffix == ".template":
                raise OSError(28, "No space left on device")
            real_write(path, data, *args, **kwargs)

        monkeypatch.setattr(bridges, "atomic_write", failing_record_write)
        _update(tmp_path, "1.1.0", _template(_ALLOW_V1))
        monkeypatch.setattr(bridges, "atomic_write", real_write)
        assert _DENY not in _read(spec)["permissions"]["rules"]

        _edit(spec, lambda block: block["rules"].append(_DENY))
        register_app(APP)

        assert _DENY in _read(spec)["permissions"]["rules"]
