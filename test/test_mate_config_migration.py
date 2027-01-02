"""Moving existing crewmates onto their worker and their own file (RFC §6).

Pins what the migration carries (the old agent's prompt, servers, approvals and
skills beyond the worker base, nothing the base already has), where it reads
from (a shared template or the crewmate's private ``crew-<hex>`` copy), that the
dry-run keeps a crewmate whose worker would grant anything else on its old
binding, that carried capabilities read as already there, and that a second run
changes nothing.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from pathlib import Path

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import mate_capability_catalog, mate_worker
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.mate_config_migration import _read_back, migrate_existing_crewmates

BASE = {
    "name": "kirocrew-mate-worker",
    "prompt": "worker base prompt",
    "tools": ["fs_read", "@kirocrew-core"],
    "allowedTools": ["fs_read"],
    "mcpServers": {"kirocrew-core": {"command": "kc", "args": ["core"]}},
}

JIRA = {"command": "jira-mcp", "args": ["--stdio"], "autoApprove": ["get_issue"]}


def _template(name: str, **extra) -> dict:
    """An agent as a template carries it: the base's own parts plus *extra*."""
    spec = {
        "name": name,
        "prompt": BASE["prompt"],
        "tools": list(BASE["tools"]),
        "allowedTools": list(BASE["allowedTools"]),
        "mcpServers": json.loads(json.dumps(BASE["mcpServers"])),
    }
    for key, value in extra.items():
        if key in ("tools", "allowedTools"):
            spec[key] = [*spec[key], *value]
        elif key == "mcpServers":
            spec[key].update(value)
        else:
            spec[key] = value
    return spec


@pytest.fixture
def layout(monkeypatch, tmp_path):
    """A user-level agents dir holding the worker base, and its sibling mate dir."""
    kiro = tmp_path / "home"
    user = kiro / "agents"
    user.mkdir(parents=True)
    mates = kiro / "mates" / "agents"
    mates.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(paths_mod, "kiro_home", lambda: kiro)
    _write(mates, "kirocrew-mate-worker", BASE)
    return user, mates


@pytest.fixture
def persisted(monkeypatch):
    """Config writes recorded instead of persisted; the shim serves *cfg* back."""
    saved: dict[str, dict] = {}

    def install(cfg: KiroCrewConfig) -> dict[str, dict]:
        monkeypatch.setattr(
            "kiro_crew.mate_config_migration.KiroCrewConfig",
            type("Shim", (), {"load": staticmethod(lambda: cfg)}),
        )

        def persist(c, name, **kw):
            saved[name] = kw

        monkeypatch.setattr("kiro_crew.memory_stores.persist_member_config", persist)
        return saved

    return install


def _write(directory: Path, name: str, spec: dict) -> None:
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _cfg(**agents: KiroCrewAgentConfig) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.agents = dict(agents)
    return cfg


def saved_notice(name: str) -> str:
    """The one upgrade notice crewmate *name* is owed, as its thread will read it."""
    from kiro_crew.mate_upgrade_notice import claim_notice_prompt
    from kiro_crew.members import member_slug

    return claim_notice_prompt(member_slug(name), name)


def _file(mates: Path, name: str) -> dict:
    return json.loads((mates / f"{name}.json").read_text(encoding="utf-8"))


def test_a_shared_template_crewmate_carries_its_kit_and_nothing_the_base_has(layout, persisted):
    user, mates = layout
    _write(
        user,
        "builder",
        _template(
            "builder",
            prompt="Follow the release SOP.",
            tools=["@jira"],
            allowedTools=["@jira/search"],
            mcpServers={"jira": JIRA},
            skills=["skill://release"],
        ),
    )
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    saved = persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["zxc"]
    written = _file(mates, "zxc")
    assert written == {
        "name": "zxc",
        "prompt": "Follow the release SOP.",
        "mcpServers": {"jira": JIRA},
        "tools": ["@jira"],
        "allowedTools": ["@jira/search"],
        "skills": ["skill://release"],
    }
    assert cfg.agents["zxc"].kiro_agent == "zxc"
    assert saved["zxc"]["changed_fields"] == {"kiro_agent"}
    # Compare-and-set on what the pass planned from, so a switch made meanwhile wins.
    assert saved["zxc"]["expected_values"] == {"kiro_agent": "builder"}
    assert (user / "builder.json").is_file()  # kept, so the binding can point back


def test_a_server_the_old_agent_mounted_through_a_star_stays_mounted(layout, persisted):
    """``tools: ["*"]`` already mounted the agent's own server: its ``@server`` is no gain."""
    user, mates = layout
    _write(user, "builder", {"name": "builder", "tools": ["*"], "mcpServers": {"jira": JIRA}})
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)

    assert migrate_existing_crewmates(cfg).migrated == ["zxc"]

    assert "@jira" in _file(mates, "zxc")["tools"]
    adds = mate_worker.worker_additions(BASE, _file(mates, "zxc"))
    assert "@jira" in mate_worker.merge_worker_spec(BASE, adds)["tools"]


def test_a_narrower_selector_than_the_old_agent_s_own_is_no_gain(layout, monkeypatch):
    """Old ``@jira`` covers a file's ``@jira/search``: the plan keeps it and withholds nothing."""
    from kiro_crew import mate_config_migration as migration

    old = _template("builder", tools=["@jira"], mcpServers={"jira": JIRA})
    real = migration.migration_file

    def narrower(name, base, source):
        planned = real(name, base, source)
        planned["tools"] = [r for r in planned["tools"] if r != "@jira"] + ["@jira/search"]
        return planned

    monkeypatch.setattr(migration, "migration_file", narrower)
    planned, diff, withheld = migration.plan_move("zxc", BASE, old)

    assert withheld == set() and diff.gained == set()
    assert planned["tools"] == ["@jira/search"]


def test_a_prompt_that_does_not_resolve_keeps_a_server_its_star_mounted(layout, persisted):
    """The default-template move keeps ``@jira`` when the old agent's ``*`` mounted jira."""
    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew", tools=["@jira"], mcpServers={"jira": JIRA}))
    _write(
        user,
        "starry",
        _template(
            "starry", prompt="file://missing-prompt.md", tools=["*"], mcpServers={"jira": JIRA}
        ),
    )
    cfg = _cfg(rfv=KiroCrewAgentConfig(member_id="rfv", kiro_agent="starry"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.moved_from_default == ["rfv"]
    written = _file(mates, "rfv")
    assert "jira" in written["mcpServers"] and "@jira" in written["tools"]


def test_a_template_switched_during_the_pass_is_not_overwritten(layout, persisted, monkeypatch):
    user, _ = layout
    _write(user, "builder", _template("builder", prompt="Follow the release SOP."))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    from kiro_crew.memory_stores import MemberFieldConflict

    def switched(c, name, **kw):
        # On disk the owner picked another template after the pass read "builder".
        raise MemberFieldConflict("kiro_agent")

    monkeypatch.setattr("kiro_crew.memory_stores.persist_member_config", switched)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == []
    assert "zxc" in report.repoint_failed


def test_a_crew_hex_crewmate_carries_its_private_copy(layout, persisted):
    user, mates = layout
    _write(user, "builder", _template("builder"))
    _write(
        user,
        "crew-0a1b2c",
        _template(
            "crew-0a1b2c",
            prompt="Edited on the Capabilities page.",
            mcpServers={"jira": JIRA},
            tools=["@jira"],
        ),
    )
    cfg = _cfg(qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="crew-0a1b2c"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["qwe"]
    written = _file(mates, "qwe")
    assert written["prompt"] == "Edited on the Capabilities page."
    assert set(written["mcpServers"]) == {"jira"}
    assert (user / "crew-0a1b2c.json").is_file()


def test_a_default_template_crewmate_gets_a_file_that_adds_nothing(layout, persisted):
    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    cfg = _cfg(rty=KiroCrewAgentConfig(member_id="rty", kiro_agent="kirocrew"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["rty"]
    written = _file(mates, "rty")
    assert written == {"name": "rty", "mcpServers": {}, "tools": [], "allowedTools": []}
    additions = mate_worker.worker_additions(BASE, _read_back("rty"))
    assert not mate_worker.has_additions(additions)


def test_a_crewmate_with_no_agent_moves_as_a_default_template_crewmate(layout, persisted):
    """An empty ``kiro_agent`` chats on the default template, so it moves the same way
    (owner decision in docs/decisions, case N5); the repoint compares against the stored ``""``."""
    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    cfg = _cfg(rty=KiroCrewAgentConfig(member_id="rty", kiro_agent=""))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["rty"]
    assert _file(mates, "rty") == {"name": "rty", "mcpServers": {}, "tools": [], "allowedTools": []}
    assert cfg.agents["rty"].kiro_agent == "rty"


def test_a_crewmate_whose_worker_would_lose_a_grant_moves_and_is_told_once(
    layout, persisted, caplog
):
    """Owner decision: a loss moves the crewmate, and its user is told once."""
    from kiro_crew.mate_upgrade_notice import claim_notice_prompt
    from kiro_crew.members import member_slug

    user, mates = layout
    # A built-in tool the worker base does not mount cannot be carried.
    _write(user, "shell", _template("shell", tools=["execute_bash"]))
    cfg = _cfg(uio=KiroCrewAgentConfig(member_id="uio", kiro_agent="shell", display_name="Ops Pal"))
    saved = persisted(cfg)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.mate_config_migration"):
        report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["uio"] and report.dry_run_failed == {}
    assert "execute_bash" in report.moved_with_changes["uio"]
    assert cfg.agents["uio"].kiro_agent == "uio"
    assert saved["uio"]["changed_fields"] == {"kiro_agent"}
    assert "execute_bash" not in json.dumps(_file(mates, "uio"))
    assert any(r.levelno == logging.WARNING and "Ops Pal" in r.getMessage() for r in caplog.records)
    # Exactly one notice, naming the loss; a second claim gets nothing.
    first = claim_notice_prompt(member_slug("uio"), "uio")
    assert "it no longer has tool 'execute_bash'" in first
    assert claim_notice_prompt(member_slug("uio"), "uio") == ""
    assert migrate_existing_crewmates(cfg).migrated == []
    assert claim_notice_prompt(member_slug("uio"), "uio") == ""
    reasons = _ledger(mates)["reasons"]
    assert reasons["uio"].startswith("moved; it no longer has tool 'execute_bash'")


def test_a_grant_the_worker_would_gain_is_withheld_for_the_card(layout, persisted, monkeypatch):
    """A gain is never written: the worker lacks it until a capability card adds it."""
    from kiro_crew import mate_config_migration as migration
    from kiro_crew.mate_upgrade_notice import claim_notice_prompt
    from kiro_crew.members import member_slug

    user, mates = layout
    _write(user, "builder", _template("builder", prompt="Follow the release SOP."))
    real = migration.migration_file

    def with_a_gain(name, base, source):
        planned = real(name, base, source)
        planned["mcpServers"] = {**planned["mcpServers"], "jira": JIRA}
        planned["tools"] = [*planned["tools"], "@jira"]
        planned["allowedTools"] = [*planned["allowedTools"], "@jira/search"]
        return planned

    monkeypatch.setattr(migration, "migration_file", with_a_gain)
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["zxc"]
    written = _file(mates, "zxc")
    assert "jira" not in written["mcpServers"]
    assert "@jira" not in written["tools"] and "@jira/search" not in written["allowedTools"]
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member, config=None: member)
    monkeypatch.setattr(mate_worker, "globally_disabled_refs", lambda names: [])
    spec = mate_worker.resolve_worker_spec(dict(BASE), "zxc")
    assert "jira" not in spec["mcpServers"]
    assert "jira" not in {
        s["name"] for s in mate_capability_catalog.worker_has(spec, {})["servers"]
    }
    prompt = claim_notice_prompt(member_slug("zxc"), "zxc")
    assert "it was not given MCP server 'jira'" in prompt
    assert "request_capabilities" in prompt
    # The card's operations are what grant it: they add the server to the file,
    # and only then does the worker have it.
    ops = mate_capability_catalog.addition_operations("jira", JIRA, ["search"])
    assert {op["section"] for op in ops} == {"mcpServers", "tools", "allowedTools"}
    approved = {
        **written,
        "mcpServers": {**written["mcpServers"], "jira": JIRA},
        "tools": [*written["tools"], "@jira"],
    }
    _write(mates, "zxc", approved)
    assert "jira" in mate_worker.resolve_worker_spec(dict(BASE), "zxc")["mcpServers"]


def test_an_agent_whose_prompt_does_not_resolve_keeps_its_stated_limits(layout, persisted):
    """It parses, so the deny it states is read and carried onto the default
    template's file: the worker keeps it."""
    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    deny = {"fs_write": {"deniedPaths": ["/etc/**"]}}
    _write(
        user,
        "careful",
        _template("careful", prompt="file://missing-prompt.md", toolsSettings=deny),
    )
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    saved = persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.moved_from_default == ["ijk"] and report.dry_run_failed == {}
    assert saved["ijk"]["expected_values"] == {"kiro_agent": "careful"}
    written = _file(mates, "ijk")
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    assert merged["toolsSettings"] == deny
    assert "no longer apply" not in saved_notice("ijk")


def test_a_prompt_that_does_not_resolve_keeps_its_switched_off_server_and_tools_off(
    layout, persisted
):
    """The default-template move never starts what the old agent switched off."""
    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    spec = _template(
        "quiet",
        prompt="file://missing-prompt.md",
        excludedTools=["fs_read"],
    )
    spec["mcpServers"]["kirocrew-core"] = {**spec["mcpServers"]["kirocrew-core"], "disabled": True}
    _write(user, "quiet", spec)
    cfg = _cfg(qaz=KiroCrewAgentConfig(member_id="qaz", kiro_agent="quiet"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.moved_from_default == ["qaz"]
    written = _file(mates, "qaz")
    assert written["mcpServers"]["kirocrew-core"] == {"disabled": True}
    assert "fs_read" in written["excludedTools"]
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    assert "fs_read" in merged["excludedTools"]
    assert merged["mcpServers"]["kirocrew-core"].get("disabled") is True


def test_a_prompt_that_does_not_resolve_gets_no_grant_its_agent_lacked(layout, persisted):
    user, mates = layout
    # The default template adds jira; the old agent never had it.
    _write(
        user,
        "kirocrew",
        _template("kirocrew", tools=["@jira"], mcpServers={"jira": JIRA}),
    )
    _write(user, "plain", _template("plain", prompt="file://missing-prompt.md"))
    cfg = _cfg(wsx=KiroCrewAgentConfig(member_id="wsx", kiro_agent="plain"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.moved_from_default == ["wsx"]
    written = _file(mates, "wsx")
    assert "jira" not in written["mcpServers"] and "@jira" not in written["tools"]


def test_an_unreadable_agent_moves_onto_the_default_template_and_says_so(layout, persisted):
    from kiro_crew.mate_upgrade_notice import claim_notice_prompt
    from kiro_crew.members import member_slug

    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    (user / "gone.json").write_text("{not json", encoding="utf-8")
    cfg = _cfg(vbn=KiroCrewAgentConfig(member_id="vbn", kiro_agent="gone"))
    saved = persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["vbn"] and report.skipped_no_source == []
    assert report.moved_from_default == ["vbn"]
    assert _file(mates, "vbn") == {"name": "vbn", "mcpServers": {}, "tools": [], "allowedTools": []}
    assert saved["vbn"]["expected_values"] == {"kiro_agent": "gone"}
    prompt = claim_notice_prompt(member_slug("vbn"), "vbn")
    assert "(gone) could not be read" in prompt and "default template" in prompt
    assert "source unreadable" not in prompt
    assert migrate_existing_crewmates(cfg).migrated == []


@pytest.mark.parametrize(
    "field, limit",
    [
        ("toolsSettings", {"fs_write": {"deniedPaths": ["/etc/**"]}}),
        ("permissions", {"rules": [{"capability": "fs_write", "effect": "deny"}]}),
    ],
)
def test_a_crewmate_whose_template_denies_writes_moves_and_its_worker_keeps_the_deny(
    layout, persisted, field, limit
):
    """The worker merge carries both fields, so the move writes the deny into the
    crewmate's file and its worker runs under it, as the old agent did."""
    user, mates = layout
    _write(user, "careful", _template("careful", **{field: limit}))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["ijk"] and report.dry_run_failed == {}
    written = _file(mates, "ijk")
    assert written[field] == limit
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    assert merged[field] == limit
    assert "ijk" not in report.moved_with_changes
    assert "no longer apply" not in saved_notice("ijk")


def test_allow_only_permissions_are_grants_not_a_restriction(layout, persisted):
    user, _mates = layout
    allow = {"rules": [{"capability": "web_search", "effect": "allow"}]}
    _write(user, "kirocrew", _template("kirocrew", permissions=allow))
    cfg = _cfg(rty=KiroCrewAgentConfig(member_id="rty", kiro_agent="kirocrew"))
    persisted(cfg)

    assert migrate_existing_crewmates(cfg).migrated == ["rty"]


def test_a_second_run_changes_nothing(layout, monkeypatch):
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    monkeypatch.setattr(
        "kiro_crew.mate_config_migration.KiroCrewConfig",
        type("Shim", (), {"load": staticmethod(lambda: cfg)}),
    )
    writes: list[str] = []

    def persist(c, name, **kw):
        writes.append(name)

    monkeypatch.setattr("kiro_crew.memory_stores.persist_member_config", persist)

    assert migrate_existing_crewmates(cfg).migrated == ["zxc"]
    before = (mates / "zxc.json").read_bytes()
    second = migrate_existing_crewmates(cfg)

    assert second.migrated == [] and second.skipped_no_source == []
    assert second.dry_run_failed == {} and second.copy_failed == {}
    assert (mates / "zxc.json").read_bytes() == before
    assert writes == ["zxc"]


def test_a_crewmate_already_on_its_own_file_is_not_a_candidate(layout, persisted):
    _user, mates = layout
    _write(mates, "qwe", {"name": "qwe", "prompt": "already mine"})
    cfg = _cfg(qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="qwe"))
    saved = persisted(cfg)
    before = (mates / "qwe.json").read_bytes()

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and report.skipped_no_source == []
    assert (mates / "qwe.json").read_bytes() == before
    assert saved == {}


def test_a_crewmate_pointed_back_by_hand_stays_put(layout, persisted):
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    saved = persisted(cfg)
    assert migrate_existing_crewmates(cfg).migrated == ["zxc"]

    cfg.agents["zxc"].kiro_agent = "builder"  # the documented rollback
    saved.clear()
    again = migrate_existing_crewmates(cfg)

    assert again.migrated == []
    assert cfg.agents["zxc"].kiro_agent == "builder"
    assert saved == {}


def test_carried_capabilities_read_as_already_there(layout, persisted, monkeypatch):
    """The catalog the card path refuses ``already_has`` from lists what was carried."""
    user, _mates = layout
    _write(
        user,
        "builder",
        _template(
            "builder",
            tools=["@jira"],
            allowedTools=["@jira/search"],
            mcpServers={"jira": JIRA},
        ),
    )
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    assert migrate_existing_crewmates(cfg).migrated == ["zxc"]
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member, config=None: member)
    monkeypatch.setattr(mate_worker, "globally_disabled_refs", lambda names: [])

    spec = mate_worker.resolve_worker_spec(dict(BASE), "zxc")
    has = mate_capability_catalog.worker_has(spec, {})

    jira = next(s for s in has["servers"] if s["name"] == "jira")
    assert jira["runs_without_asking"] == ["get_issue", "search"]


AUDIT_HOOK = {"postToolUse": [{"matcher": "execute_bash", "command": "audit-to-log"}]}


def _installed_layout(user: Path) -> dict:
    """The worker base the way Crew installs it: its own hooks and its withheld tools."""
    base = {
        **json.loads(json.dumps(BASE)),
        "tools": [*BASE["tools"], "@kirocrew-mate"],
        "allowedTools": [*BASE["allowedTools"], "@kirocrew-mate/request_capabilities"],
        "mcpServers": {**BASE["mcpServers"], "kirocrew-mate": {"command": "kc", "args": ["mate"]}},
        "hooks": AUDIT_HOOK,
        "excludedTools": ["@kirocrew-mate/request_capabilities"],
    }
    _write(user.parent / "mates" / "agents", "kirocrew-mate-worker", base)
    return base


def test_the_default_template_as_installed_moves_onto_the_worker(layout, persisted):
    """The template carries the same audit hook and the conductor-only approval the base withholds."""
    user, mates = layout
    base = _installed_layout(user)
    template = {k: v for k, v in base.items() if k != "excludedTools"}
    _write(user, "kirocrew", {**template, "name": "kirocrew"})
    cfg = _cfg(rty=KiroCrewAgentConfig(member_id="rty", kiro_agent="kirocrew"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.dry_run_failed == {}
    assert report.migrated == ["rty"]
    assert "hooks" not in _file(mates, "rty")


def test_a_hook_the_worker_base_lacks_moves_and_runs_on_the_worker(layout, persisted):
    user, mates = layout
    base = _installed_layout(user)
    hook = {"matcher": "fs_write", "command": "x"}
    hooks = {"postToolUse": [*AUDIT_HOOK["postToolUse"], hook]}
    _write(user, "builder", {**base, "name": "builder", "hooks": hooks, "excludedTools": []})
    cfg = _cfg(uio=KiroCrewAgentConfig(member_id="uio", kiro_agent="builder"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["uio"]
    written = _file(mates, "uio")
    assert written["hooks"] == {"postToolUse": [hook]} and "excludedTools" not in written
    assert "uio" not in report.moved_with_changes


def _ray_kirocrew(base: dict) -> dict:
    """Ray's live ``kirocrew``: the base plus approvals on servers the base owns.

    ``@kirocrew-cron`` whole, ``@kirocrew-guide/rename_self``, and Rust Lead's
    ``@kirocrew-core/ask_question`` / ``autonudge_stop`` and ``global_*`` recalls.
    """
    template = {k: v for k, v in base.items() if k != "excludedTools"}
    template["mcpServers"] = json.loads(json.dumps(template["mcpServers"]))
    template["mcpServers"]["kirocrew-core"]["autoApprove"] = ["ask_question", "autonudge_stop"]
    template["mcpServers"]["kirocrew-cron"] = {"command": "kc", "args": ["cron"]}
    template["mcpServers"]["kirocrew-guide"] = {"command": "kc", "args": ["guide"]}
    template["tools"] = [*template["tools"], "@kirocrew-cron", "@kirocrew-guide"]
    template["allowedTools"] = [
        *template["allowedTools"],
        "@kirocrew-cron",
        "@kirocrew-guide/rename_self",
        "@kirocrew-guide/global_memory_recall",
        "@kirocrew-guide/global_preference_add",
        "execute_bash",
    ]
    return template


@pytest.fixture
def platform_servers(monkeypatch):
    """The platform servers the gateway runs, as ``mate_worker.conductor_mcp_servers`` reads them."""
    names = frozenset({"kirocrew-core", "kirocrew-cron", "kirocrew-guide", "kirocrew-mate"})
    monkeypatch.setattr(mate_worker, "conductor_mcp_servers", lambda: names)
    return names


def test_approvals_the_base_withholds_on_its_own_servers_are_no_loss(
    layout, persisted, platform_servers
):
    """Ray's 11 crewmates: every one was skipped for exactly these, and every one moves."""
    user, mates = layout
    base = _installed_layout(user)
    # As installed on Ray's live: the base declares the cron and guide servers itself.
    base["mcpServers"]["kirocrew-cron"] = {"command": "kc", "args": ["cron"]}
    base["mcpServers"]["kirocrew-guide"] = {"command": "kc", "args": ["guide"]}
    base["tools"] = [*base["tools"], "@kirocrew-cron", "@kirocrew-guide"]
    _write(user.parent / "mates" / "agents", "kirocrew-mate-worker", base)
    _write(user, "kirocrew", {**_ray_kirocrew(base), "name": "kirocrew"})
    cfg = _cfg(josh=KiroCrewAgentConfig(member_id="josh", kiro_agent="kirocrew"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.dry_run_failed == {}
    assert report.migrated == ["josh"]
    # Nothing the base owns is copied into the file to "keep" it.
    assert "@kirocrew-guide/rename_self" not in _file(mates, "josh").get("allowedTools", [])


def test_an_extra_server_still_moves_and_is_kept(layout, persisted, platform_servers):
    user, mates = layout
    base = _installed_layout(user)
    template = _ray_kirocrew(base)
    template["mcpServers"]["jira"] = JIRA
    template["tools"] = [*template["tools"], "@jira"]
    template["allowedTools"] = [*template["allowedTools"], "@jira/search"]
    _write(user, "reviewer", {**template, "name": "reviewer"})
    cfg = _cfg(rex=KiroCrewAgentConfig(member_id="rex", kiro_agent="reviewer"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["rex"]
    written = _file(mates, "rex")
    assert written["mcpServers"]["jira"] == JIRA
    assert "@jira/search" in written["allowedTools"]


def test_a_real_loss_still_keeps_the_crewmate_where_it_is(layout, platform_servers):
    """A grant on a server the base does not own, which the planned file drops."""
    from kiro_crew.mate_config_migration import dry_run, migration_file

    user, _mates = layout
    base = _installed_layout(user)
    source = _ray_kirocrew(base)
    source["mcpServers"]["jira"] = JIRA
    source["tools"] = [*source["tools"], "@jira"]
    source["allowedTools"] = [*source["allowedTools"], "@jira/search"]
    planned = migration_file("uio", base, source)
    planned["allowedTools"] = [r for r in planned["allowedTools"] if r != "@jira/search"]

    reason = dry_run(base, source, planned)

    assert "would lose" in reason and "@jira/search" in reason
    # The base-owned approvals are not named among the losses.
    assert "rename_self" not in reason and "@kirocrew-cron" not in reason


def test_a_gain_still_keeps_the_crewmate_where_it_is(layout, platform_servers):
    from kiro_crew.mate_config_migration import dry_run, migration_file

    user, _mates = layout
    base = _installed_layout(user)
    source = _ray_kirocrew(base)
    planned = migration_file("uio", base, source)
    planned["mcpServers"] = {**planned["mcpServers"], "jira": JIRA}
    planned["tools"] = [*planned.get("tools", []), "@jira"]

    assert "would gain" in dry_run(base, source, planned)


def test_a_crewmate_bound_to_the_conductor_moves_without_a_notice_or_a_kit(layout, persisted):
    """The first crewmate a fresh install creates is bound to the conductor."""
    from kiro_crew.mate_upgrade_notice import NOTICE_OWED_FILENAME
    from kiro_crew.members import member_dir

    user, mates = layout
    _write(
        mates,
        "kirocrew-mate-conductor",
        _template("kirocrew-mate-conductor", excludedTools=["@kirocrew-core/spawn_run"]),
    )
    cfg = _cfg(mate=KiroCrewAgentConfig(member_id="mate", kiro_agent="kirocrew-mate-conductor"))
    saved = persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["mate"]
    assert saved["mate"]["changed_fields"] == {"kiro_agent"}
    assert _file(mates, "mate") == {
        "name": "mate",
        "mcpServers": {},
        "tools": [],
        "allowedTools": [],
    }
    assert not (member_dir("mate") / NOTICE_OWED_FILENAME).exists()


def test_the_first_crewmate_gets_what_a_default_template_crewmate_gets(layout, persisted):
    """Mate, bound to the conductor, carries the default template's servers too."""
    from kiro_crew.mate_upgrade_notice import NOTICE_OWED_FILENAME
    from kiro_crew.members import member_dir

    user, mates = layout
    _write(mates, "kirocrew-mate-conductor", _template("kirocrew-mate-conductor"))
    _write(
        user,
        "kirocrew",
        _template(
            "kirocrew", tools=["@jira"], allowedTools=["@jira/search"], mcpServers={"jira": JIRA}
        ),
    )
    cfg = _cfg(
        mate=KiroCrewAgentConfig(member_id="mate", kiro_agent="kirocrew-mate-conductor"),
        rty=KiroCrewAgentConfig(member_id="rty", kiro_agent="kirocrew"),
    )
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert sorted(report.migrated) == ["mate", "rty"]
    mate, ordinary = _file(mates, "mate"), _file(mates, "rty")
    assert set(mate["mcpServers"]) == {"jira"}
    assert {k: v for k, v in mate.items() if k != "name"} == {
        k: v for k, v in ordinary.items() if k != "name"
    }
    # Still no notice for the crewmate whose chat did not move.
    assert not (member_dir("mate") / NOTICE_OWED_FILENAME).exists()


def test_a_binding_without_a_member_id_is_left_alone_without_a_word(layout, persisted, caplog):
    """An older install's ``assistant`` binding is not a crewmate."""
    from kiro_crew.mate_upgrade_notice import NOTICE_OWED_FILENAME
    from kiro_crew.members import member_dir

    user, mates = layout
    _write(user, "kirocrew-assistant", _template("kirocrew-assistant", tools=["execute_bash"]))
    cfg = _cfg(assistant=KiroCrewAgentConfig(member_id="", kiro_agent="kirocrew-assistant"))
    saved = persisted(cfg)

    with caplog.at_level(logging.INFO, logger="kiro_crew.mate_config_migration"):
        report = migrate_existing_crewmates(cfg)

    assert report == type(report)()
    assert cfg.agents["assistant"].kiro_agent == "kirocrew-assistant"
    assert saved == {}
    assert not (mates / "assistant.json").exists()
    assert not (member_dir("assistant") / NOTICE_OWED_FILENAME).exists()
    # The migration and the repair passes it runs first, each on its own logger.
    migration_loggers = (
        "kiro_crew.mate_config_migration",
        "kiro_crew.mate_mount_repair",
        "kiro_crew.mate_policy_repair",
        "kiro_crew.mate_held_rescope",
    )
    assert not [
        r for r in caplog.records if r.name in migration_loggers and r.levelno >= logging.INFO
    ]


# ── pre-upgrade threads move onto the conductor with their crewmate ──


@pytest.fixture
def threads(monkeypatch):
    """Execution records under the isolated data home; nothing live or vouched."""
    from kiro_crew import execution_context

    execution_context._LIVE_EXECUTIONS.clear()
    execution_context._VOUCHED_EXECUTIONS.clear()
    yield execution_context
    execution_context._LIVE_EXECUTIONS.clear()
    execution_context._VOUCHED_EXECUTIONS.clear()


def _thread(ec, key: str, member: str, template: str, kind: str = "member"):
    """Write *key*'s record as an older build left it: *member*'s own store."""
    record = ec.ExecutionContext(
        member_id=member,
        store=ec.MemoryStoreRef(f"member-{member}-0123", member),
        selection_kind=kind,
        template_id=template,
        selection_name=member,
    )
    ec.bind_session_execution(key, record)
    return record


def _now(ec, key: str):
    ec._LIVE_EXECUTIONS.clear()  # read the durable record, as a restarted gateway does
    return ec.read_session_execution(key)


def _ledger(mates: Path) -> dict:
    return json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))


def test_a_pre_upgrade_thread_runs_on_the_conductor_and_keeps_its_memory(
    layout, persisted, threads
):
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    key = "dashboard:member-zxc.memory-member-zxc-0123"
    before = _thread(threads, key, "zxc", "builder")

    report = migrate_existing_crewmates(cfg)

    after = _now(threads, key)
    assert after.template_id == mate_worker.MATE_CONDUCTOR_AGENT
    # Only the template moved: the memory this chat reads stays where it was.
    assert after == dataclasses.replace(before, template_id=mate_worker.MATE_CONDUCTOR_AGENT)
    assert report.threads_repointed == {"zxc": [key]}
    entry = _ledger(mates)["threads"]["zxc"]
    assert entry == {"from": "builder", "repointed": [key], "done": True, "member_id": "zxc"}


def test_a_crewmate_with_no_agent_moves_its_default_template_threads(layout, persisted, threads):
    """An empty ``kiro_agent`` ran its threads on the default template, so those move too."""
    user, mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent=""))
    persisted(cfg)
    key = "dashboard:member-zxc.memory-member-zxc-0123"
    _thread(threads, key, "zxc", "kirocrew")

    report = migrate_existing_crewmates(cfg)

    assert _now(threads, key).template_id == mate_worker.MATE_CONDUCTOR_AGENT
    assert report.threads_repointed == {"zxc": [key]}
    assert _ledger(mates)["threads"]["zxc"]["from"] == "kirocrew"


def test_the_old_thread_s_next_turn_binds_the_conductor_on_the_same_store(
    layout, persisted, threads
):
    """The turn reads the record back (``resolve_session_agent_bindings``), so the
    agent it runs is the conductor and the store it reads is the one it had."""
    from types import SimpleNamespace

    from kiro_crew.session_agent_selection import resolve_session_agent_bindings

    user, _mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    key = "dashboard:member-zxc.memory-member-zxc-0123"
    _thread(threads, key, "zxc", "builder")
    migrate_existing_crewmates(cfg)
    threads._LIVE_EXECUTIONS.clear()

    seen: dict = {}

    def resolver(config, selected, *project, **kwargs):
        seen.update(selected=selected, kind=kwargs.get("selection_kind"))
        return SimpleNamespace(kiro_agent="builder", memory_store_name="")

    bindings = resolve_session_agent_bindings(resolver, cfg, key, "zxc")

    assert seen == {"selected": "zxc", "kind": "member"}
    assert bindings.kiro_agent == mate_worker.MATE_CONDUCTOR_AGENT
    assert bindings.memory_store_name == "member-zxc-0123"


def test_other_records_and_a_skipped_crewmate_s_thread_are_left_alone(layout, persisted, threads):
    user, _mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    # A user-level agent named after it keeps this one where it is: its own file
    # would never be read.
    _write(user, "hooked", _template("hooked"))
    _write(user, "sty", _template("sty"))
    cfg = _cfg(
        zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"),
        qwe=KiroCrewAgentConfig(member_id="qwe", kiro_agent="builder"),
        sty=KiroCrewAgentConfig(member_id="sty", kiro_agent="hooked"),
    )
    persisted(cfg)
    worker = "dashboard:member-zxc.memory-worker"
    other_template = "dashboard:member-zxc.memory-other"
    peer = "dashboard:member-qwe.memory-member-qwe-0123"
    skipped = "dashboard:member-sty.memory-member-sty-0123"
    ordinary = "dashboard:chat-7"
    kept = {
        worker: _thread(threads, worker, "zxc", mate_worker.MATE_WORKER_AGENT, kind="template"),
        other_template: _thread(threads, other_template, "zxc", "something-else"),
        skipped: _thread(threads, skipped, "sty", "hooked"),
        ordinary: _thread(threads, ordinary, "zxc", "builder"),
    }
    # A template selection on zxc's store (a session it opened on a template).
    as_template = "dashboard:member-zxc.memory-as-template"
    kept[as_template] = _thread(threads, as_template, "zxc", "builder", kind="template")
    # Another member's thread whose record names zxc is not zxc's DM thread to move.
    kept[peer] = _thread(threads, peer, "zxc", "builder")

    report = migrate_existing_crewmates(cfg)

    assert "sty" not in report.migrated
    for key, record in kept.items():
        assert _now(threads, key) == record, key
    assert report.threads_repointed.get("zxc") == []


def test_a_second_boot_reads_no_thread_again(layout, persisted, threads, monkeypatch):
    user, _mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    key = "dashboard:member-zxc.memory-member-zxc-0123"
    _thread(threads, key, "zxc", "builder")
    assert migrate_existing_crewmates(cfg).threads_repointed == {"zxc": [key]}
    moved = _now(threads, key)

    from kiro_crew import mate_config_migration

    scanned: list[set[str]] = []
    real = mate_config_migration._dm_thread_keys
    monkeypatch.setattr(
        mate_config_migration, "_dm_thread_keys", lambda s: scanned.append(s) or real(s)
    )
    second = migrate_existing_crewmates(cfg)

    assert second.threads_repointed == {} and scanned == []
    assert _now(threads, key) == moved


def test_an_unlistable_sessions_folder_leaves_the_thread_pass_owed(
    layout, persisted, threads, monkeypatch
):
    import os

    from kiro_crew.history_files import _sessions_dir
    from kiro_crew.mate_config_migration import repoint_moved_threads

    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    key = "dashboard:member-zxc.memory-member-zxc-0123"
    _thread(threads, key, "zxc", "builder")

    sessions = Path(_sessions_dir())
    real_scandir = os.scandir

    def unlistable(path=".", *args, **kwargs):
        if Path(path) == sessions:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", unlistable)
    report = migrate_existing_crewmates(cfg)
    monkeypatch.setattr(os, "scandir", real_scandir)

    assert report.migrated == ["zxc"]
    # No thread was read, so the pass is still owed.
    assert _ledger(mates)["threads"]["zxc"]["done"] is False
    assert _now(threads, key).template_id == "builder"

    # A later boot, with the folder readable again, moves the thread.
    assert repoint_moved_threads() == {"zxc": [key]}
    assert _now(threads, key).template_id == mate_worker.MATE_CONDUCTOR_AGENT
    assert _ledger(mates)["threads"]["zxc"]["done"] is True


def test_a_rolled_back_crewmate_s_threads_stay_on_its_old_agent(layout, persisted, threads):
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    from kiro_crew import mate_config_migration

    # The binding moved, and the owner pointed it back before the thread pass ran.
    real = mate_config_migration.repoint_moved_threads
    calls: list[int] = []

    def rolled_back_first():
        cfg.agents["zxc"].kiro_agent = "builder"
        calls.append(1)
        return real()

    mate_config_migration.repoint_moved_threads = rolled_back_first
    try:
        key = "dashboard:member-zxc.memory-member-zxc-0123"
        before = _thread(threads, key, "zxc", "builder")
        migrate_existing_crewmates(cfg)
    finally:
        mate_config_migration.repoint_moved_threads = real

    assert calls == [1]
    assert _now(threads, key) == before
    assert _ledger(mates)["threads"]["zxc"] == {
        "from": "builder",
        "repointed": [],
        "done": False,
        "member_id": "zxc",
    }


def test_a_crewmate_made_again_under_a_moved_name_is_moved_too(layout, persisted):
    """The ledger knows a moved crewmate by its member id, not only its name."""
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    assert migrate_existing_crewmates(cfg).migrated == ["zxc"]

    # Deleted, then made again under the same key on the shared template.
    cfg.agents["zxc"] = KiroCrewAgentConfig(member_id="zxc-2", kiro_agent="builder")
    again = migrate_existing_crewmates(cfg)

    assert again.migrated == ["zxc"]
    assert cfg.agents["zxc"].kiro_agent == "zxc"
    assert _ledger(mates)["migrated_ids"] == {"zxc": "zxc-2"}


def test_a_name_a_ledger_from_before_the_ids_lists_still_counts_as_moved(layout, persisted):
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    (mates.parent / "migrated.json").write_text(json.dumps({"migrated": ["zxc"]}), encoding="utf-8")
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    saved = persisted(cfg)

    assert migrate_existing_crewmates(cfg).migrated == []
    assert saved == {}


@pytest.mark.parametrize("damaged", ["{not json", "[]"])
def test_an_unreadable_ledger_moves_nobody_and_is_kept(layout, persisted, caplog, damaged):
    """Read as empty it would move a rolled-back crewmate again and drop owed passes."""
    user, mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    ledger = mates.parent / "migrated.json"
    ledger.write_text(damaged, encoding="utf-8")
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    saved = persisted(cfg)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.mate_config_migration"):
        report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and saved == {}
    assert cfg.agents["zxc"].kiro_agent == "builder"
    assert not (mates / "zxc.json").exists()
    assert ledger.read_text(encoding="utf-8") == damaged
    assert "no crewmate moves until it is fixed or removed" in caplog.text


def test_a_ledger_entry_left_by_another_member_under_the_key_is_replaced(layout, persisted):
    from kiro_crew.mate_config_migration import _record_migrated

    _user, mates = layout
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc-2", kiro_agent="builder"))
    persisted(cfg)
    (mates.parent / "migrated.json").write_text(
        json.dumps(
            {
                "migrated": ["zxc"],
                "threads": {
                    "zxc": {"from": "old", "repointed": ["k"], "done": True, "member_id": "zxc"}
                },
            }
        ),
        encoding="utf-8",
    )

    _record_migrated("zxc", "builder")

    assert _ledger(mates)["threads"]["zxc"] == {
        "from": "builder",
        "repointed": [],
        "done": False,
        "member_id": "zxc-2",
    }


def test_a_conductor_bound_crewmate_owes_no_thread_pass(layout, persisted, threads):
    _user, mates = layout
    _write(_user, "kirocrew", _template("kirocrew"))
    cfg = _cfg(mate=KiroCrewAgentConfig(member_id="mate", kiro_agent="kirocrew-mate-conductor"))
    persisted(cfg)

    migrate_existing_crewmates(cfg)

    assert "threads" not in _ledger(mates)


def test_a_platform_server_the_base_leaves_out_is_the_conductors(layout, platform_servers):
    """A gateway server the worker base does not mount is no worker's loss."""
    from kiro_crew.mate_config_migration import dry_run, migration_file

    user, _mates = layout
    base = _installed_layout(user)
    source = _ray_kirocrew(base)  # declares kirocrew-cron / -guide; this base does not
    planned = migration_file("uio", base, source)
    for server in ("kirocrew-cron", "kirocrew-guide"):
        planned["mcpServers"].pop(server, None)
    planned["tools"] = [t for t in planned.get("tools", []) if "kirocrew-" not in t]
    planned["allowedTools"] = [t for t in planned.get("allowedTools", []) if "kirocrew-" not in t]

    assert dry_run(base, source, planned) == ""


def test_a_crewmate_whose_id_names_its_own_user_level_agent_stays(layout, persisted, threads):
    """Ray's ``rust-lead`` runs on a user-level agent named ``rust-lead``.

    A file under that id would never be read (the user level wins), so moving it
    would change only its threads: it stays, with a reason, and its threads too.
    """
    user, mates = layout
    _write(user, "rust-lead", _template("rust-lead", mcpServers={"jira": JIRA}))
    cfg = _cfg(**{"rust-lead": KiroCrewAgentConfig(member_id="rm", kiro_agent="rust-lead")})
    saved = persisted(cfg)
    key = "dashboard:member-rm.memory-member-rm-0123"
    before = _thread(threads, key, "rm", "rust-lead")

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == []
    assert "user-level agent" in report.dry_run_failed["rust-lead"]
    assert not (mates / "rust-lead.json").exists()
    assert saved == {}
    assert _now(threads, key) == before


def test_a_crash_right_after_the_repoint_still_moves_the_old_threads(
    layout, persisted, threads, monkeypatch
):
    """The ledger intent is written before the repoint, so the next pass owes the threads."""
    from kiro_crew import mate_upgrade_notice

    ec = threads
    user, mates = layout
    _write(user, "builder", _template("builder", prompt="Follow the release SOP."))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)
    key = "dashboard:member-zxc"
    _thread(ec, key, "zxc", "builder")

    def _crash(_name, _changes=""):
        raise SystemExit("killed")

    monkeypatch.setattr(mate_upgrade_notice, "mark_notice_owed", _crash)
    with pytest.raises(SystemExit):
        migrate_existing_crewmates(cfg)
    assert cfg.agents["zxc"].kiro_agent == "zxc"
    assert _ledger(mates)["threads"]["zxc"]["done"] is False

    assert migrate_existing_crewmates(cfg).threads_repointed == {"zxc": [key]}
    assert _now(ec, key).template_id == mate_worker.MATE_CONDUCTOR_AGENT


def test_a_crewmate_shadowed_by_its_own_private_copy_moves_and_the_copy_is_retired(
    layout, persisted, monkeypatch
):
    """The copy that shadows its file is the fork Kiro Crew made for it, so it is
    retired (kept for a rollback) and its lineage dropped with the move."""
    from kiro_crew import agent_state

    user, mates = layout
    fork = _template("rust", prompt="Write Rust.", mcpServers={"jira": JIRA}, tools=["@jira"])
    _write(user, "rust", fork)
    agent_state.set_fork_info("rust", "kirocrew", "rust")
    cfg = _cfg(rust=KiroCrewAgentConfig(member_id="rust", kiro_agent="rust"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["rust"] and report.dry_run_failed == {}
    assert not (user / "rust.json").exists()
    assert json.loads((mates.parent / "retired" / "rust.json").read_text(encoding="utf-8")) == fork
    assert agent_state.get_fork_info("rust", strict=True) is None
    assert _file(mates, "rust")["prompt"] == "Write Rust."


def test_a_crewmate_shadowed_by_a_spec_crew_does_not_own_stays_and_it_is_untouched(
    layout, persisted, monkeypatch
):
    """Someone else's spec under the crewmate's id: the crewmate stays, is told once,
    and that file is byte-identical after the pass."""
    from kiro_crew import agent_state

    user, mates = layout
    raw = '{ "name": "pkg",  "allowedTools": ["execute_bash"] }\n'
    (user / "pkg.json").write_text(raw, encoding="utf-8")
    monkeypatch.setattr(agent_state, "get_fork_info", lambda n, strict=False: None)
    cfg = _cfg(pkg=KiroCrewAgentConfig(member_id="pkg", kiro_agent="pkg"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == []
    assert "user-level agent" in report.dry_run_failed["pkg"]
    assert (user / "pkg.json").read_text(encoding="utf-8") == raw
    assert not (mates / "pkg.json").exists()


def test_a_spec_crew_does_not_own_is_read_once_to_keep_its_crewmate(layout, persisted, monkeypatch):
    """A user-level spec under another file name declares the crewmate's id and has
    no fork record: the one lookup that found it keeps the crewmate where it is."""
    from kiro_crew import agent as agent_mod
    from kiro_crew import agent_state

    user, mates = layout
    spec = user / "pkg-alias.json"
    spec.write_text('{"name": "pkg", "allowedTools": ["execute_bash"]}\n', encoding="utf-8")
    monkeypatch.setattr(agent_state, "get_fork_info", lambda n, strict=False: None)
    reads: list[Path] = []
    read = agent_mod._read_spec_capped

    def counted(path: Path) -> dict | None:
        reads.append(path)
        return read(path)

    # Patched on the facade: the scan's composed reader looks it up there.
    monkeypatch.setattr(agent_mod, "_read_spec_capped", counted)
    cfg = _cfg(pkg=KiroCrewAgentConfig(member_id="pkg", kiro_agent="pkg"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == []
    assert "user-level agent" in report.dry_run_failed["pkg"]
    assert reads.count(spec) == 1
    assert not (mates / "pkg.json").exists()


def test_a_shadowed_crewmate_on_its_own_file_has_its_shadow_read_once(
    layout, persisted, monkeypatch
):
    """A crewmate already on its own file, whose id a user-level spec it does not own
    also declares: the candidate check's lookup decides it, with no second scan."""
    from kiro_crew import agent as agent_mod
    from kiro_crew import agent_state

    user, mates = layout
    own = mates / "pkg.json"
    own.write_text('{"name": "pkg"}\n', encoding="utf-8")
    before = own.read_bytes()
    spec = user / "pkg-alias.json"
    spec.write_text('{"name": "pkg", "allowedTools": ["execute_bash"]}\n', encoding="utf-8")
    monkeypatch.setattr(agent_state, "get_fork_info", lambda n, strict=False: None)
    reads: list[Path] = []
    read = agent_mod._read_spec_capped

    def counted(path: Path) -> dict | None:
        reads.append(path)
        return read(path)

    # Patched on the facade: the scan's composed reader looks it up there.
    monkeypatch.setattr(agent_mod, "_read_spec_capped", counted)
    cfg = _cfg(pkg=KiroCrewAgentConfig(member_id="pkg", kiro_agent="pkg"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == []
    assert "user-level agent" in report.dry_run_failed["pkg"]
    assert reads.count(spec) == 1
    assert own.read_bytes() == before


def test_an_unmigrated_row_on_a_package_spec_moves_and_leaves_that_spec_byte_identical(
    layout, persisted
):
    """The reported case: a crewmate on a package-installed spec. It moves onto its own
    file and the package's file is exactly as the package wrote it."""
    user, mates = layout
    raw = json.dumps(
        _template("pkg-reviewer", prompt="Review.", allowedTools=["execute_bash"]), indent=3
    )
    (user / "pkg-reviewer.json").write_text(raw, encoding="utf-8")
    cfg = _cfg(rvw=KiroCrewAgentConfig(member_id="rvw", kiro_agent="pkg-reviewer"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == ["rvw"]
    assert cfg.agents["rvw"].kiro_agent == "rvw"
    assert (user / "pkg-reviewer.json").read_text(encoding="utf-8") == raw
    assert _file(mates, "rvw")["prompt"] == "Review."


@pytest.fixture
def minting(monkeypatch):
    """Provisioning that records its calls; chat evidence answered per name."""
    from kiro_crew import crewmate_prune_migration, memory_stores

    calls: list[tuple[str, bool]] = []
    chatted: set[str] = set()

    def provision(config, member, *, upgrade=False):
        calls.append((member, upgrade))
        config.agents[member].member_id = member
        config.agents[member].memory_store = f"member-{member}"
        return f"member-{member}"

    monkeypatch.setattr(memory_stores, "provision_member_memory", provision)
    monkeypatch.setattr(
        crewmate_prune_migration, "_chatted", lambda cfg, name, sessions: name in chatted
    )
    return calls, chatted


def test_a_used_synced_row_with_no_identity_gets_one_and_moves(layout, persisted, minting):
    calls, chatted = minting
    user, mates = layout
    _write(user, "pkg-reviewer", _template("pkg-reviewer", prompt="Review."))
    cfg = _cfg(
        rvw=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="package"),
        idle=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="package"),
        app=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="auto-improvement"),
        old=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="builtin"),
    )
    chatted.update({"rvw", "app", "old"})
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    # Upgrade allocation keeps the name-derived slug its thread already uses.
    assert calls == [("rvw", True)]
    assert report.identities_minted == ["rvw"] and report.migrated == ["rvw"]
    assert cfg.agents["rvw"].kiro_agent == "rvw"
    assert "own memory" in report.moved_with_changes["rvw"]
    # Never chatted (left for the prune), an app's row, a legacy built-in: untouched.
    for name in ("idle", "app", "old"):
        assert cfg.agents[name].member_id == "" and cfg.agents[name].kiro_agent == "pkg-reviewer"


def test_a_minted_row_holds_its_limits_under_the_identity_it_was_given(
    layout, persisted, minting, monkeypatch
):
    """A Bot's sessions name it by ``member_id``, so a row given one by this move has
    its held limits recorded under that id, not the empty one it had before."""
    from kiro_crew.mate_held_rules import HELD_KEY

    _calls, chatted = minting
    user, mates = layout
    deny = {"rules": [{"capability": "fs_read", "effect": "deny"}]}
    _write(user, "pkg-reviewer", _template("pkg-reviewer", permissions=deny))
    cfg = _cfg(rvw=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="package"))
    chatted.add("rvw")
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")

    report = migrate_existing_crewmates(cfg)

    assert report.identities_minted == ["rvw"]
    ledger = json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))
    assert ledger[HELD_KEY]["rvw"]["member_id"] == "rvw"


def test_a_row_on_a_spec_crew_owns_is_not_given_an_identity(layout, persisted, minting):
    calls, chatted = minting
    user, _mates = layout
    _write(user, "kirocrew", _template("kirocrew"))
    cfg = _cfg(helper=KiroCrewAgentConfig(kiro_agent="kirocrew", source="kirocrew"))
    chatted.add("helper")
    persisted(cfg)

    migrate_existing_crewmates(cfg)

    assert calls == []


def test_a_private_copy_that_changed_is_not_retired(layout, persisted, monkeypatch):
    """Retirement re-proves the copy is Crew's under the spec lock, so a copy the fork
    refresh or the user changed in between is left where it is."""
    from kiro_crew import agent_state
    from kiro_crew.mate_config_migration import (
        MateConfigError,
        _retire_shadow,
        _spec_digest,
    )

    user, mates = layout
    _write(user, "rust", _template("rust"))
    path = user / "rust.json"
    monkeypatch.setattr(agent_state, "get_fork_info", lambda n, strict=False: None)
    cfg = _cfg(rust=KiroCrewAgentConfig(member_id="rust", kiro_agent="rust"))

    with pytest.raises(MateConfigError, match="changed"):
        _retire_shadow(cfg, "rust", path, _spec_digest(path), {})
    assert path.is_file()


def test_an_edit_made_while_the_move_runs_is_taken_up_by_the_next_start(
    layout, persisted, monkeypatch
):
    """The crewmate's file was made from the older text, so the edited copy stays live."""
    from kiro_crew import agent_state
    from kiro_crew import mate_config_migration as migration

    user, mates = layout
    _write(user, "rust", _template("rust", prompt="Write Rust."))
    agent_state.set_fork_info("rust", "kirocrew", "rust")
    cfg = _cfg(rust=KiroCrewAgentConfig(member_id="rust", kiro_agent="rust"))
    persisted(cfg)
    write = migration._write_file

    def edited_meanwhile(name, spec):
        write(name, spec)
        _write(user, "rust", _template("rust", prompt="Write safe Rust."))

    with monkeypatch.context() as edit:
        edit.setattr(migration, "_write_file", edited_meanwhile)
        assert "changed" in migrate_existing_crewmates(cfg).repoint_failed["rust"]
    assert "safe" in (user / "rust.json").read_text(encoding="utf-8")
    assert agent_state.get_fork_info("rust", strict=True)

    assert migrate_existing_crewmates(cfg).migrated == ["rust"]
    assert _file(mates, "rust")["prompt"] == "Write safe Rust."


def test_retirement_rescans_the_agent_snapshot(layout, persisted, monkeypatch):
    from kiro_crew import agent_state
    from kiro_crew.config import loader_snapshots

    user, _mates = layout
    _write(user, "rust", _template("rust", prompt="Write Rust."))
    agent_state.set_fork_info("rust", "kirocrew", "rust")
    scans: list[bool] = []
    monkeypatch.setattr(
        loader_snapshots, "refresh_materialized_agents", lambda **kw: scans.append(True)
    )
    cfg = _cfg(rust=KiroCrewAgentConfig(member_id="rust", kiro_agent="rust"))
    persisted(cfg)

    assert migrate_existing_crewmates(cfg).migrated == ["rust"]
    assert scans == [True]


def test_a_used_row_that_cannot_move_is_not_given_an_identity(layout, persisted, minting):
    """The identity is given only once the move is proven: a row the migration keeps
    where it is keeps the memory it had."""
    calls, chatted = minting
    user, _mates = layout
    _write(user, "pkg-reviewer", _template("pkg-reviewer"))
    # A user-level agent under its own id keeps it where it is.
    _write(user, "rvw", _template("rvw"))
    cfg = _cfg(rvw=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="package"))
    chatted.add("rvw")
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and "rvw" in report.dry_run_failed
    assert calls == [] and cfg.agents["rvw"].member_id == ""


def test_moved_from_agents_lists_the_agents_moved_crewmates_ran_on(layout, persisted):
    from kiro_crew.mate_config_migration import moved_from_agents

    user, _mates = layout
    _write(user, "builder", _template("builder", mcpServers={"jira": JIRA}, tools=["@jira"]))
    cfg = _cfg(zxc=KiroCrewAgentConfig(member_id="zxc", kiro_agent="builder"))
    persisted(cfg)

    assert migrate_existing_crewmates(cfg).migrated == ["zxc"]
    assert moved_from_agents() == {"builder"}


def test_a_minted_row_publishes_its_identity_with_its_repoint(layout, persisted, minting):
    """One write carries ``member_id``, ``memory_store`` and ``kiro_agent`` together."""
    calls, chatted = minting
    user, _mates = layout
    _write(user, "pkg-reviewer", _template("pkg-reviewer"))
    cfg = _cfg(rvw=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="package"))
    chatted.add("rvw")
    saved = persisted(cfg)

    assert migrate_existing_crewmates(cfg).migrated == ["rvw"]
    assert saved["rvw"]["changed_fields"] == {"kiro_agent", "member_id", "memory_store"}
    assert saved["rvw"]["expected_values"] == {"kiro_agent": "pkg-reviewer"}


def test_a_minted_row_whose_move_fails_before_publish_keeps_its_memory(
    layout, persisted, minting, monkeypatch
):
    """A failure after the allocation and before the publish retires the allocation,
    so the row stays on its old agent with the memory it had."""
    from kiro_crew import mate_config_migration as migration
    from kiro_crew import memory_stores

    calls, chatted = minting
    user, _mates = layout
    _write(user, "pkg-reviewer", _template("pkg-reviewer"))
    cfg = _cfg(rvw=KiroCrewAgentConfig(kiro_agent="pkg-reviewer", source="package"))
    chatted.add("rvw")
    saved = persisted(cfg)
    retired: list[str] = []
    monkeypatch.setattr(
        memory_stores, "retire_unpublished_allocation", lambda c, n, store, **kw: retired.append(n)
    )
    real_record = migration._record_migrated

    def disk_full(name, source="", *, moved=True, reason=""):
        if not moved:
            raise OSError(28, "No space left on device")
        real_record(name, source, moved=moved, reason=reason)

    monkeypatch.setattr(migration, "_record_migrated", disk_full)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and "rvw" in report.repoint_failed
    assert calls == [("rvw", True)] and retired == ["rvw"]
    assert saved == {} and cfg.agents["rvw"].kiro_agent == "pkg-reviewer"


def test_a_private_copy_with_a_markdown_twin_is_not_retired(layout, persisted, monkeypatch):
    """Retiring the copy would leave the user's markdown twin shadowing the crewmate's
    file, so the crewmate stays, is told once, and both files are left as they are."""
    from kiro_crew import agent_state

    user, mates = layout
    _write(user, "rust", _template("rust"))
    twin = "---\nname: rust\n---\nmine\n"
    (user / "rust.md").write_text(twin, encoding="utf-8")
    lineage = {"rust": {"forked_from": "kirocrew", "private_to": "rust"}}
    monkeypatch.setattr(agent_state, "get_fork_info", lambda n, strict=False: lineage.get(n))
    cfg = _cfg(rust=KiroCrewAgentConfig(member_id="rust", kiro_agent="rust"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and "user-level agent" in report.dry_run_failed["rust"]
    assert (user / "rust.json").is_file() and (user / "rust.md").read_text(encoding="utf-8") == twin
    assert lineage


@pytest.mark.parametrize("step", ["repoint", "lineage", "removal"])
def test_a_move_that_fails_leaves_the_private_copy_as_it_was(layout, persisted, monkeypatch, step):
    """From the failed step on, no write works: the copy keeps its bytes, its change time (its
    hooks stay whose they were) and its lineage, and the next start finishes the move."""
    from kiro_crew import agent_state, host_import_ledger, memory_stores, sandbox_wrap

    user, mates = layout
    path = user / "rust.json"
    hooks = {"preToolUse": [{"command": "/hooks/guard.sh"}]}
    _write(user, "rust", _template("rust", hooks=hooks))
    agent_state.set_fork_info("rust", "kirocrew", "rust")
    lineage = agent_state.get_fork_info("rust", strict=True)
    monkeypatch.setattr(sandbox_wrap, "sealed_since", lambda: 0.0)
    held, changed = path.read_bytes(), path.stat().st_ctime_ns
    cfg = _cfg(rust=KiroCrewAgentConfig(member_id="rust", kiro_agent="rust"))
    persisted(cfg)

    def no_space(*_a, **_k):
        raise OSError(28, "No space left on device")

    def disk_fills(*_a, **_k):
        fill.setattr(host_import_ledger, "_update_row", no_space)
        fill.setattr(agent_state, "_write", no_space)
        no_space()

    replace = os.replace

    def full_for_the_move(src, dst, **kwargs):
        if Path(dst).parent.name == "retired":
            disk_fills()
        return replace(src, dst, **kwargs)

    with monkeypatch.context() as fill:
        if step == "repoint":
            fill.setattr(memory_stores, "persist_member_config", disk_fills)
        elif step == "lineage":
            fill.setattr(agent_state, "atomic_write", disk_fills)
        else:
            fill.setattr(os, "replace", full_for_the_move)
        report = migrate_existing_crewmates(cfg)

    assert report.migrated == [] and "No space" in report.repoint_failed["rust"]
    assert path.exists() and (path.read_bytes(), path.stat().st_ctime_ns) == (held, changed)
    assert agent_state.get_fork_info("rust", strict=True) == lineage
    assert not list((mates.parent / "retired").glob("*"))

    assert migrate_existing_crewmates(cfg).migrated == ["rust"]
    assert not path.exists() and agent_state.get_fork_info("rust", strict=True) is None
    assert (mates.parent / "retired" / "rust.json").read_bytes() == held


# -- an old agent's `shell` toolsSettings entry is the same tool as `execute_bash` --

_DENIES = ["rm -rf .*", "git push --force.*", "sudo .*"]


def _moved_shell_file(layout, persisted, settings: dict):
    """Migrate one Bot whose old agent has *settings*: its file, ledger and report."""
    user, mates = layout
    _write(user, "careful", _template("careful", toolsSettings=settings))
    cfg = _cfg(ijk=KiroCrewAgentConfig(member_id="ijk", kiro_agent="careful"))
    persisted(cfg)
    report = migrate_existing_crewmates(cfg)
    return report, _file(mates, "ijk"), _ledger_of(mates)


def _ledger_of(mates: Path) -> dict:
    path = mates.parent / "migrated.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _carried_entry(written: dict) -> dict:
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    (entry,) = merged["toolsSettings"].values()
    return entry


def _carried_denies(written: dict) -> list[str]:
    return _carried_entry(written)["deniedCommands"]


def test_an_old_agent_with_both_shell_spellings_carries_the_denies_and_holds_nothing(
    layout, persisted
):
    """kiro-cli reads ``shell`` first, so its keys are the ones carried; the
    other entry adds its denies and nothing else."""
    settings = {
        "execute_bash": {
            "deniedCommands": [*_DENIES, "wget .*"],
            "autoAllowReadonly": True,
            "allowedCommands": ["git .*"],
        },
        "shell": {"deniedCommands": [*_DENIES, "curl .*"]},
    }

    report, written, ledger = _moved_shell_file(layout, persisted, settings)

    assert report.migrated == ["ijk"] and report.dry_run_failed == {}
    assert sorted(_carried_denies(written)) == sorted([*_DENIES, "curl .*", "wget .*"])
    assert list(written["toolsSettings"]) == ["execute_bash"]
    assert set(written["toolsSettings"]["execute_bash"]) == {"deniedCommands"}
    assert "held_rules" not in ledger
    assert "ask" not in json.dumps(written.get("permissions", {}))


def test_an_old_agent_with_only_a_shell_entry_carries_it_and_holds_nothing(layout, persisted):
    settings = {"shell": {"deniedCommands": _DENIES}}

    report, written, ledger = _moved_shell_file(layout, persisted, settings)

    assert report.migrated == ["ijk"]
    assert _carried_denies(written) == _DENIES
    assert "held_rules" not in ledger


def test_a_shell_entry_that_cannot_be_carried_exactly_is_still_held(layout, persisted):
    """``fallbackAction`` is outside what a worker carries, so the entry is held
    as before, and the Bot's shell calls ask."""
    settings = {"shell": {"deniedCommands": _DENIES, "fallbackAction": "deny"}}

    report, written, ledger = _moved_shell_file(layout, persisted, settings)

    assert report.migrated == ["ijk"]
    held = ledger["held_rules"]["ijk"]["rules"]
    assert held and {h["capability"] for h in held} == {"shell"}
    assert {"capability": "shell", "effect": "ask"} in written["permissions"]["rules"]


def test_two_shell_spellings_that_disagree_on_a_key_carry_the_one_kiro_cli_reads(layout, persisted):
    settings = {
        "execute_bash": {"deniedCommands": _DENIES, "denyByDefault": True},
        "shell": {"deniedCommands": _DENIES, "denyByDefault": False},
    }

    _report, written, ledger = _moved_shell_file(layout, persisted, settings)

    assert _carried_entry(written)["denyByDefault"] is False
    assert "held_rules" not in ledger


def test_a_shell_spelling_whose_denies_cannot_be_read_is_still_held(layout, persisted):
    settings = {"shell": {"deniedCommands": _DENIES}, "execute_bash": {"deniedCommands": "rm"}}

    _report, _written, ledger = _moved_shell_file(layout, persisted, settings)

    assert ledger["held_rules"]["ijk"]["rules"]


def test_a_denied_command_still_refuses_for_a_bot_whose_shell_entry_was_folded(layout, persisted):
    """The carried deny is what the spec-denies gate row reads, and that row refuses
    whatever the approval mode (it runs before any grant)."""
    from kiro_crew.hooks import ToolCall
    from kiro_crew.platform.spec_denied_gate import spec_denies_refusal
    from kiro_crew.platform.spec_denied_grant import SpecDeniedGrant

    settings = {"execute_bash": {"deniedCommands": _DENIES}, "shell": {"deniedCommands": _DENIES}}
    _report, written, _ledger = _moved_shell_file(layout, persisted, settings)
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))

    grant = SpecDeniedGrant(denied_commands=tuple(_carried_denies(written)))
    names = ("execute_bash",)
    sudo = ToolCall(title="Run Command", is_shell=True, command="sudo reboot")
    ls = ToolCall(title="Run Command", is_shell=True, command="ls -la")
    refused = spec_denies_refusal(dataclasses.replace(sudo, spec_denied_grant=grant), names)
    assert refused and "deniedCommands" in refused
    assert spec_denies_refusal(dataclasses.replace(ls, spec_denied_grant=grant), names) is None
    assert merged["toolsSettings"]["execute_bash"]["deniedCommands"] == _DENIES


def test_a_start_with_nothing_to_move_reads_each_spec_once(layout, persisted, monkeypatch):
    """However many crewmates run on their own file, and the unused rows cost no lookup."""
    from kiro_crew import agent as agent_mod

    user, mates = layout
    for n in range(4):
        _write(user, f"tool-{n}", _template(f"tool-{n}"))
    agents = {}
    for n in range(3):
        _write(mates, f"mate{n}", {"name": f"mate{n}"})
        agents[f"mate{n}"] = KiroCrewAgentConfig(member_id=f"mate{n}", kiro_agent=f"mate{n}")
    # Synced rows nobody ever chatted with.
    for n in range(3):
        agents[f"row{n}"] = KiroCrewAgentConfig(kiro_agent=f"tool-{n}", source="package")
    cfg = _cfg(**agents)
    saved = persisted(cfg)
    reads: list[str] = []
    real = agent_mod._read_spec_capped

    def _read(path):
        reads.append(path.name)
        return real(path)

    monkeypatch.setattr(agent_mod, "_read_spec_capped", _read)
    looked_up: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.mate_config_migration._on_unowned_user_spec",
        lambda agent: bool(looked_up.append(agent)),
    )

    report = migrate_existing_crewmates(cfg)

    assert (report.migrated, saved, looked_up) == ([], {}, [])
    assert sorted(reads) == [f"tool-{n}.json" for n in range(4)]


def test_a_crewmate_a_user_level_spec_shadows_is_still_found(layout, persisted):
    """The one read of the folder only rules names out; the lookup still decides."""
    user, mates = layout
    _write(mates, "scout", {"name": "scout"})
    _write(user, "another-file", _template("scout"))
    cfg = _cfg(scout=KiroCrewAgentConfig(member_id="scout", kiro_agent="scout"))
    persisted(cfg)

    report = migrate_existing_crewmates(cfg)

    assert "its id is also the name of a user-level agent" in report.dry_run_failed["scout"]
