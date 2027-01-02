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

    def test_an_exclude_the_owner_put_on_a_template_rule_stays_on_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        narrowed = {**_ALLOW_V1, "exclude": ["git worktree remove /*"]}
        _edit(spec, lambda block: block["rules"].__setitem__(0, narrowed))

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY))

        assert _read(spec)["permissions"] == {"rules": [narrowed, _DENY]}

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
        register_app(APP)
        assert _DENY not in _read(spec)["permissions"]["rules"]

        _edit(spec, lambda block: block["rules"].append(_DENY))
        register_app(APP)

        assert _DENY in _read(spec)["permissions"]["rules"]


def _legacy_record(spec: Path) -> None:
    """Rewrite the record beside *spec* as one written before records kept
    ``permissions``."""
    record_path = spec.with_suffix(".template")
    record = _read(record_path)
    record.pop("permissions", None)
    record.pop("//owner-permissions", None)
    record_path.write_text(json.dumps(record), encoding="utf-8")


def _allows(block: dict[str, Any], capability: str) -> list[dict[str, Any]]:
    return [
        rule
        for rule in block["rules"]
        if rule["capability"] == capability and rule["effect"] == "allow"
    ]


_MAKE_ALLOW = {"capability": "shell", "effect": "allow", "match": ["make test"]}


class TestOwnerChoicesTheMergeKeeps:
    """Each of these lost an owner's choice, or let the template take one back."""

    def test_a_merge_equal_to_a_refused_template_keeps_the_installed_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.acp.kas_permissions import projection_accepts

        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))
        installed = _read(spec)["permissions"]
        unknown = {"capability": "nonesuch", "effect": "allow"}

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY, _OWNER_DENY, unknown))

        assert _read(spec)["permissions"] == installed
        assert projection_accepts(_read(spec)["permissions"])

    def test_a_template_cannot_ship_rules_that_read_as_the_owners(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        make_all = {"capability": "shell", "effect": "allow", "match": ["make *"]}
        template = _template(make_all, _DENY)
        template["//owner-permissions"] = [make_all]
        spec = _install(tmp_path, monkeypatch, template)

        _update(tmp_path, "1.1.0", _template(_DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY]}

    def test_an_owner_exclude_holds_over_a_narrowed_template_match(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        git = {"capability": "shell", "effect": "allow", "match": ["git *"]}
        spec = _install(tmp_path, monkeypatch, _template(git))
        _edit(spec, lambda block: block["rules"][0].__setitem__("exclude", ["git push *"]))

        narrowed = {"capability": "shell", "effect": "allow", "match": ["git p*"]}
        _update(tmp_path, "1.1.0", _template(narrowed))

        allows = _allows(_read(spec)["permissions"], "shell")
        assert allows == [{**narrowed, "exclude": ["git push *"]}]

    def test_an_owner_exclude_adds_to_a_template_exclude_on_the_same_match(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = {"capability": "mcp", "effect": "allow", "match": ["srv/*"]}
        spec = _install(tmp_path, monkeypatch, _template(server))
        _edit(spec, lambda block: block["rules"][0].__setitem__("exclude", ["srv/a"]))

        _update(tmp_path, "1.1.0", _template({**server, "exclude": ["srv/b"]}))

        allows = _allows(_read(spec)["permissions"], "mcp")
        assert allows and all({"srv/a", "srv/b"} <= set(rule["exclude"]) for rule in allows)

    def test_an_owner_exclude_the_owner_takes_off_is_gone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        git = {"capability": "shell", "effect": "allow", "match": ["git *"]}
        spec = _install(tmp_path, monkeypatch, _template(git))
        _edit(spec, lambda block: block["rules"][0].__setitem__("exclude", ["git push *"]))
        register_app(APP)
        _edit(spec, lambda block: block["rules"][0].pop("exclude"))
        register_app(APP)

        _update(tmp_path, "1.1.0", _template(git, _DENY))

        assert _read(spec)["permissions"] == {"rules": [git, _DENY]}

    def test_an_owner_bundle_on_a_block_from_before_records_is_kept(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1))
        _edit(spec, lambda block: block.__setitem__("policies", ["owner-bundle"]))
        _legacy_record(spec)

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1))

        assert _read(spec)["permissions"]["policies"] == ["owner-bundle"]

    def test_an_owner_bundle_outlives_a_template_that_shipped_it_for_a_while(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1))
        _edit(spec, lambda block: block.__setitem__("policies", ["owner-bundle"]))
        register_app(APP)
        bundled = _template(_ALLOW_V1)
        bundled["permissions"]["policies"] = ["owner-bundle"]

        _update(tmp_path, "1.1.0", bundled)
        _update(tmp_path, "1.2.0", _template(_ALLOW_V1))

        assert _read(spec)["permissions"]["policies"] == ["owner-bundle"]

    def test_an_installed_deny_from_before_records_outlives_a_template_that_shipped_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))
        _legacy_record(spec)

        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _OWNER_DENY))
        _update(tmp_path, "1.2.0", _template(_ALLOW_V1))

        assert _OWNER_DENY in _read(spec)["permissions"]["rules"]

    def test_an_owner_removal_outlives_a_template_that_dropped_it_for_a_while(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].pop(0))

        _update(tmp_path, "1.1.0", _template(_DENY))
        _update(tmp_path, "1.2.0", _template(_ALLOW_V1, _DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY]}

    def test_an_owner_allow_beside_a_template_with_no_block_from_before_records_survives(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, {"name": "helper", "model": "auto", "tools": []})
        _legacy_record(spec)
        register_app(APP)
        config = _read(spec)
        config["permissions"] = {"rules": [_MAKE_ALLOW]}
        spec.write_text(json.dumps(config), encoding="utf-8")
        register_app(APP)

        _update(tmp_path, "1.1.0", _template(_ALLOW_V2))

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V2, _MAKE_ALLOW]}

    def test_a_null_policies_list_does_not_keep_a_revoked_allow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        template = _template(_ALLOW_V1, _DENY)
        template["permissions"]["policies"] = None
        spec = _install(tmp_path, monkeypatch, template)
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))

        updated = _template(_DENY)
        updated["permissions"]["policies"] = None
        _update(tmp_path, "1.1.0", updated)

        assert _allows(_read(spec)["permissions"], "shell") == []
        assert _OWNER_DENY in _read(spec)["permissions"]["rules"]

    def test_a_corrected_template_replaces_its_own_malformed_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        malformed = {"capability": "shell", "effect": "allow", "match": ["ls"], "exclude": None}
        spec = _install(tmp_path, monkeypatch, _template(malformed, _DENY))

        corrected = {"capability": "shell", "effect": "allow", "match": ["ls"]}
        _update(tmp_path, "1.1.0", _template(corrected, _DENY))

        assert _read(spec)["permissions"] == {"rules": [corrected, _DENY]}

    def test_an_update_the_merge_cannot_read_warns_that_the_installed_rules_stay(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))
        installed = _read(spec)["permissions"]
        malformed = {"capability": "shell", "effect": "allow", "match": ["ls"], "exclude": None}

        with caplog.at_level("WARNING", logger="kiro_crew.apps"):
            _update(tmp_path, "1.1.0", _template(malformed, _DENY))

        assert _read(spec)["permissions"] == installed
        assert any(
            "permissions" in record.getMessage() and "stay" in record.getMessage()
            for record in caplog.records
        )

    def test_a_template_allow_the_owner_removed_before_records_is_not_put_back(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].pop(0))
        _legacy_record(spec)

        register_app(APP)
        _update(tmp_path, "1.1.0", _template(_ALLOW_V1, _DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY]}


class TestRecordAndSpecStayAPair:
    def _failing(self, monkeypatch: pytest.MonkeyPatch, suffix: str) -> Any:
        import kiro_crew.apps.bridges as bridges

        real_write = bridges.atomic_write

        def write(path: Path, data: Any, *args: Any, **kwargs: Any) -> None:
            if Path(path).suffix == suffix:
                raise OSError(28, "No space left on device")
            real_write(path, data, *args, **kwargs)

        monkeypatch.setattr(bridges, "atomic_write", write)
        return real_write

    def test_a_failed_record_write_keeps_the_owners_allow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.apps.bridges as bridges

        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].append(_MAKE_ALLOW))
        register_app(APP)
        record_path = spec.with_suffix(".template")
        installed, record = spec.read_bytes(), record_path.read_bytes()

        real_write = self._failing(monkeypatch, ".template")
        _update(tmp_path, "1.1.0", _template(_ALLOW_V1))
        assert (spec.read_bytes(), record_path.read_bytes()) == (installed, record)
        monkeypatch.setattr(bridges, "atomic_write", real_write)
        register_app(APP)

        assert _read(spec)["permissions"] == {"rules": [_ALLOW_V1, _MAKE_ALLOW]}

    def test_a_failed_spec_write_puts_the_previous_record_back(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        record_path = spec.with_suffix(".template")
        installed, record = spec.read_bytes(), record_path.read_bytes()

        self._failing(monkeypatch, ".json")
        _update(tmp_path, "1.1.0", _template(_ALLOW_V1))

        assert (spec.read_bytes(), record_path.read_bytes()) == (installed, record)

    def test_a_spec_write_that_stopped_reads_against_the_record_before_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The record goes first, so a gateway stopped between the two writes leaves
        the new record beside the old spec."""
        import kiro_crew.apps.bridges as bridges

        class Stopped(BaseException):
            pass

        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        _edit(spec, lambda block: block["rules"].append(_OWNER_DENY))
        register_app(APP)
        real_write = bridges.atomic_write

        def stop_at_the_spec(path: Path, data: Any, *args: Any, **kwargs: Any) -> None:
            if Path(path) == spec:
                raise Stopped
            real_write(path, data, *args, **kwargs)

        monkeypatch.setattr(bridges, "atomic_write", stop_at_the_spec)
        with pytest.raises(Stopped):
            _update(tmp_path, "1.1.0", _template(_DENY))
        monkeypatch.setattr(bridges, "atomic_write", real_write)
        register_app(APP)

        assert _read(spec)["permissions"] == {"rules": [_DENY, _OWNER_DENY]}

    def test_a_failed_spec_write_leaves_a_record_it_did_not_replace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import kiro_crew.apps.bridges as bridges

        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        record_path = spec.with_suffix(".template")
        record = record_path.read_bytes()

        real_write = bridges.atomic_write

        def full_disk(path: Path, data: Any, *args: Any, **kwargs: Any) -> None:
            if Path(path).parent == spec.parent:
                raise OSError(28, "No space left on device")
            real_write(path, data, *args, **kwargs)

        config = _read(spec)
        config["tools"] = ["read", "write"]
        spec.write_text(json.dumps(config), encoding="utf-8")
        monkeypatch.setattr(bridges, "atomic_write", full_disk)
        register_app(APP)

        assert record_path.read_bytes() == record


def _old_writer_record(spec: Path, owner: Any) -> None:
    """Rewrite the record beside *spec* as the writer before the merge left it: the
    template's keys copied as they were, an ownership object among them."""
    record_path = spec.with_suffix(".template")
    record = _read(record_path)
    record.pop("//permissions-pair", None)
    record["//owner-permissions"] = owner
    record_path.write_text(json.dumps(record), encoding="utf-8")


_MAKE_ALL = {"capability": "shell", "effect": "allow", "match": ["make *"]}


class TestOwnerChoicesReadExactly:
    """Each of these took a template's rule for the owner's, or the other way round."""

    @pytest.mark.parametrize("ships_pair", [False, True])
    def test_an_ownership_object_the_template_supplied_is_not_the_owners(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ships_pair: bool
    ) -> None:
        owner = {"rules": [_MAKE_ALL]}
        template = _template(_MAKE_ALL, _DENY)
        template["//owner-permissions"] = owner
        if ships_pair:
            template["//permissions-pair"] = {}
        spec = _install(tmp_path, monkeypatch, template)
        _old_writer_record(spec, owner)
        if ships_pair:
            record_path = spec.with_suffix(".template")
            record = _read(record_path)
            record["//permissions-pair"] = {}
            record_path.write_text(json.dumps(record), encoding="utf-8")
        register_app(APP)

        _update(tmp_path, "1.1.0", _template(_DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY]}

    def test_an_untouched_install_keeps_its_block_when_the_update_would_be_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        spec = _install(tmp_path, monkeypatch, _template(_ALLOW_V1, _DENY))
        installed = _read(spec)["permissions"]
        malformed = {"capability": "shell", "effect": "allow", "match": ["ls"], "exclude": None}

        _update(tmp_path, "1.1.0", _template(_DENY, malformed))

        assert _read(spec)["permissions"] == installed

    def test_a_refused_merge_writes_no_block_when_the_owner_deleted_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        malformed = {"capability": "shell", "effect": "allow", "match": ["ls"], "exclude": None}
        spec = _install(tmp_path, monkeypatch, _template(malformed, _DENY))
        config = _read(spec)
        del config["permissions"]
        spec.write_text(json.dumps(config), encoding="utf-8")

        _update(tmp_path, "1.1.0", _template(_MAKE_ALL))

        assert "permissions" not in _read(spec)

    def test_an_allow_the_owner_deleted_beside_a_restricted_sibling_stays_deleted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        git = {"capability": "shell", "effect": "allow", "match": ["git *"]}
        no_push = {**git, "exclude": ["git push *"]}
        spec = _install(tmp_path, monkeypatch, _template(git, no_push))
        _edit(spec, lambda block: block["rules"].pop(0))

        _update(tmp_path, "1.1.0", _template(git, no_push))

        assert _read(spec)["permissions"] == {"rules": [no_push]}

    def test_an_exclude_the_owner_replaced_is_not_granted_back_beside_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = {"capability": "mcp", "effect": "allow", "match": ["srv/*"], "exclude": ["srv/a"]}
        spec = _install(tmp_path, monkeypatch, _template(server))
        _edit(spec, lambda block: block["rules"][0].__setitem__("exclude", ["srv/b"]))

        _update(tmp_path, "1.1.0", _template(server, _DENY))

        assert _allows(_read(spec)["permissions"], "mcp") == [{**server, "exclude": ["srv/b"]}]

    def test_an_allow_from_before_records_with_another_exclude_is_withheld(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = {"capability": "mcp", "effect": "allow", "match": ["srv/*"], "exclude": ["srv/a"]}
        spec = _install(tmp_path, monkeypatch, _template(server))
        _legacy_record(spec)

        _update(tmp_path, "1.1.0", _template({**server, "exclude": ["srv/b"]}))

        assert _allows(_read(spec)["permissions"], "mcp") == []

    def test_an_owner_allow_beside_its_unchanged_template_original_is_the_owners(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = {"capability": "mcp", "effect": "allow", "match": ["srv/*"]}
        no_delete = {**server, "exclude": ["srv/delete"]}
        spec = _install(tmp_path, monkeypatch, _template(server))
        _edit(spec, lambda block: block["rules"].append(no_delete))

        _update(tmp_path, "1.1.0", _template(_DENY))

        assert _read(spec)["permissions"] == {"rules": [_DENY, no_delete]}

    def test_an_owner_allow_the_template_also_ships_stays_unrestricted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        git = {"capability": "shell", "effect": "allow", "match": ["git *"]}
        spec = _install(tmp_path, monkeypatch, _template(git))

        def edit(block: dict[str, Any]) -> None:
            block["rules"][0]["exclude"] = ["git push *"]
            block["rules"].append(_MAKE_ALLOW)

        _edit(spec, edit)

        _update(tmp_path, "1.1.0", _template(git, _MAKE_ALLOW))

        assert _MAKE_ALLOW in _read(spec)["permissions"]["rules"]

    def test_a_policy_that_is_not_an_id_keeps_the_installed_block(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        template = _template(_ALLOW_V1)
        template["permissions"]["policies"] = [{"id": "bundle"}]
        spec = _install(tmp_path, monkeypatch, template)
        _edit(spec, lambda block: block.__setitem__("policies", []))
        installed = _read(spec)["permissions"]

        updated = _template(_ALLOW_V1, _DENY)
        updated["model"] = "claude-sonnet-4"
        _update(tmp_path, "1.1.0", updated)

        assert _read(spec)["permissions"] == installed
        assert _read(spec)["model"] == "claude-sonnet-4"
