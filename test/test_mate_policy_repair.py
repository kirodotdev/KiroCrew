"""Startup repair of a moved Bot's dropped restrictions (``mate_policy_repair``).

Pins that a Bot an earlier start moved without its old agent's deny rules gets
them back in its file, is told once in its chat, and is checked once; that a
restriction its worker cannot carry is held for a person while its worker still starts;
and that a Bot whose file already keeps them, or one pointed back by hand, is
left as it is.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

import kiro_crew.config.paths as paths_mod
from kiro_crew import mate_worker
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.mate_held_rules import HELD_KEY
from kiro_crew.mate_policy_repair import CHECKED_KEY, restore_dropped_policy

BASE = {
    "name": "kirocrew-mate-worker",
    "prompt": "worker base prompt",
    "tools": ["fs_read", "@kirocrew-core"],
    "allowedTools": ["fs_read"],
    "mcpServers": {"kirocrew-core": {"command": "kc", "args": ["core"]}},
}

DENIES = [
    {"capability": "shell", "effect": "deny"},
    {"capability": "fs_write", "effect": "deny", "match": ["/**"], "exclude": ["/mates/zxc/**"]},
]

#: The file an earlier release wrote: no ``permissions`` at all.
_MOVED_FILE = {"name": "zxc", "mcpServers": {}, "tools": [], "allowedTools": []}


@pytest.fixture
def layout(monkeypatch, tmp_path):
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
        shim = type("Shim", (), {"load": staticmethod(lambda: cfg)})
        monkeypatch.setattr("kiro_crew.mate_config_migration.KiroCrewConfig", shim)
        monkeypatch.setattr("kiro_crew.mate_policy_repair.KiroCrewConfig", shim)

        def persist(c, name, **kw):
            saved[name] = {**kw, "kiro_agent": c.agents[name].kiro_agent}

        monkeypatch.setattr("kiro_crew.memory_stores.persist_member_config", persist)
        return saved

    return install


def _write(directory: Path, name: str, spec: dict) -> None:
    (directory / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


def _file(mates: Path, name: str) -> dict:
    return json.loads((mates / f"{name}.json").read_text(encoding="utf-8"))


def _ledger(mates: Path) -> dict:
    return json.loads((mates.parent / "migrated.json").read_text(encoding="utf-8"))


def _old(**extra) -> dict:
    return {
        "name": "crew-zxc",
        "prompt": BASE["prompt"],
        "tools": list(BASE["tools"]),
        "allowedTools": list(BASE["allowedTools"]),
        "mcpServers": json.loads(json.dumps(BASE["mcpServers"])),
        **extra,
    }


def _moved_before(user: Path, mates: Path, old: dict, mate_file: dict) -> KiroCrewConfig:
    """Bot ``zxc`` as an earlier start moved it off ``crew-zxc`` (*old*) onto *mate_file*."""
    _write(user, "crew-zxc", old)
    _write(mates, "zxc", mate_file)
    ledger = {
        "migrated": ["zxc"],
        "migrated_ids": {"zxc": "zxc"},
        "threads": {"zxc": {"from": "crew-zxc", "repointed": [], "done": True, "member_id": "zxc"}},
    }
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    cfg = KiroCrewConfig()
    cfg.agents = {"zxc": KiroCrewAgentConfig(member_id="zxc", kiro_agent="zxc")}
    return cfg


def _owed(name: str) -> tuple[str, bool]:
    from kiro_crew.mate_upgrade_notice import claim_policy_notice
    from kiro_crew.members import member_slug

    return claim_policy_notice(member_slug(name), name)


def test_a_bot_moved_without_its_deny_rules_gets_them_back_and_is_told(layout, persisted):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions={"rules": DENIES}), _MOVED_FILE)
    saved = persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    written = _file(mates, "zxc")
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    assert merged["permissions"]["rules"] == DENIES
    assert saved == {} and cfg.agents["zxc"].kiro_agent == "zxc"
    assert _ledger(mates)[CHECKED_KEY] == ["zxc"]
    assert HELD_KEY not in _ledger(mates)
    prompt, held = _owed("zxc")
    assert "permissions rule to deny shell" in prompt and "apply to its worker again" in prompt
    assert held is False
    assert _owed("zxc") == ("", False)

    before = (mates / "zxc.json").read_bytes()
    assert restore_dropped_policy(cfg) == []
    assert (mates / "zxc.json").read_bytes() == before


def test_an_old_agent_whose_tool_settings_only_grant_owes_no_notice(layout, persisted):
    """An ``allowedCommands`` / ``allowedPaths`` entry limits nothing, so the repair
    neither claims it puts one back nor tells the user earlier work ran without it."""
    user, mates = layout
    grants = {
        "execute_bash": {"allowedCommands": ["git *"]},
        "fs_write": {"allowedPaths": ["/work/**"]},
    }
    cfg = _moved_before(user, mates, _old(toolsSettings=grants), _MOVED_FILE)
    persisted(cfg)
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []
    assert (mates / "zxc.json").read_bytes() == before
    assert _owed("zxc") == ("", False)
    assert HELD_KEY not in _ledger(mates)


def test_a_file_that_already_keeps_the_rules_is_left_as_it_is(layout, persisted):
    user, mates = layout
    cfg = _moved_before(
        user,
        mates,
        _old(permissions={"rules": DENIES}),
        {**_MOVED_FILE, "permissions": {"rules": DENIES}},
    )
    persisted(cfg)
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []
    assert (mates / "zxc.json").read_bytes() == before
    assert _ledger(mates)[CHECKED_KEY] == ["zxc"] and _owed("zxc") == ("", False)


def test_a_limit_the_worker_cannot_carry_is_held_and_the_worker_still_starts(layout, persisted):
    """Never a startup failure: the rest is carried, the odd one asks a person."""
    user, mates = layout
    odd = {"execute_bash": {"fallbackAction": "deny"}}
    cfg = _moved_before(
        user, mates, _old(toolsSettings=odd, permissions={"rules": DENIES}), _MOVED_FILE
    )
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    written = _file(mates, "zxc")
    assert "toolsSettings" not in written
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    rules = merged["permissions"]["rules"]
    assert all(r in rules for r in DENIES)
    assert {"capability": "shell", "effect": "ask"} in rules
    held = _ledger(mates)[HELD_KEY]["zxc"]
    assert [r["capability"] for r in held["rules"]] == ["shell"] and held["member_id"] == "zxc"
    prompt, bell = _owed("zxc")
    assert bell is True and "asks you before" in prompt


def test_a_bot_whose_worker_is_not_on_kas_gets_every_limit_held_and_none_written(
    layout, persisted, monkeypatch
):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions={"rules": DENIES}), _MOVED_FILE)
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "kiro-cli")

    assert restore_dropped_policy(cfg) == ["zxc"]

    assert _file(mates, "zxc") == _MOVED_FILE
    caps = {r["capability"] for r in _ledger(mates)[HELD_KEY]["zxc"]["rules"]}
    assert caps == {"shell", "fs_write"}
    assert _owed("zxc")[1] is True


def test_a_bot_pointed_back_by_hand_is_not_touched(layout, persisted):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions={"rules": DENIES}), _MOVED_FILE)
    cfg.agents["zxc"].kiro_agent = "crew-zxc"
    saved = persisted(cfg)
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []
    assert (mates / "zxc.json").read_bytes() == before and saved == {}


def test_an_unreadable_old_agent_is_checked_again_at_the_next_start(layout, persisted):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions={"rules": DENIES}), _MOVED_FILE)
    (user / "crew-zxc.json").write_text("{not json", encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == []
    assert CHECKED_KEY not in _ledger(mates)


def test_the_startup_migration_runs_the_repair(layout, persisted):
    from kiro_crew.mate_config_migration import migrate_existing_crewmates

    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions={"rules": DENIES}), _MOVED_FILE)
    persisted(cfg)

    migrate_existing_crewmates(cfg)

    assert _file(mates, "zxc")["permissions"] == {"rules": DENIES}


def test_array_form_hooks_the_file_lacks_are_put_back_or_held(layout, persisted):
    user, mates = layout
    hooks = [{"event": "preToolUse", "matcher": "execute_bash", "command": "guard"}]
    cfg = _moved_before(user, mates, _old(hooks=hooks), _MOVED_FILE)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    assert _ledger(mates)[HELD_KEY]["zxc"]["rules"]


#: A nameless ``preToolUse`` hook written as a hook document (the array form) with a
#: ``*`` matcher, and the object-form entry the carry writes for it.
_ARRAY_HOOK = {
    "trigger": "preToolUse",
    "matcher": "*",
    "action": {"type": "command", "command": "guard"},
    "timeout": 5,
}
_CARRIED_HOOK = {"command": "guard", "matcher": "*", "timeout_ms": 5000}


def test_a_bot_moved_without_its_array_form_hooks_gets_them_back_with_no_hold(layout, persisted):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(hooks=[_ARRAY_HOOK]), _MOVED_FILE)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    assert _file(mates, "zxc")["hooks"] == {"preToolUse": [_CARRIED_HOOK]}
    assert "zxc" not in (_ledger(mates).get(HELD_KEY) or {})


def _named_row(agent: str) -> dict[str, str]:
    """The Bot-move ledger row naming ``_ARRAY_HOOK``, named ``guard``, on agent *agent*."""
    return {
        "name": f"{agent}/PreToolUse/guard",
        "event": "preToolUse",
        "command": "guard",
        "matcher": "*",
    }


def test_a_bot_moved_without_its_named_array_form_hook_gets_it_back_by_name(layout, persisted):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), _MOVED_FILE)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    assert _file(mates, "zxc").get("hooks") == {"preToolUse": [carried]}
    assert "zxc" not in (_ledger(mates).get(HELD_KEY) or {})
    # Named in the ledger, which a Bot's sessions cannot write, under its own id.
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}


def test_a_named_hook_is_not_carried_while_its_bots_member_id_cannot_be_read(layout, persisted):
    """No session could confirm a name recorded under no member id, so the repair
    writes neither the name nor the file, and tries again at the next start."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), _MOVED_FILE)
    # A Bot with no member id, moved by a ledger from before the ids (``_already_moved``).
    cfg.agents["zxc"] = KiroCrewAgentConfig(member_id="", kiro_agent="zxc")
    ledger = {k: v for k, v in _ledger(mates).items() if k != "migrated_ids"}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == []

    assert "hooks" not in _file(mates, "zxc")
    assert NAMES_KEY not in _ledger(mates)
    assert "zxc" not in (_ledger(mates).get(CHECKED_KEY) or [])


def test_copies_of_a_named_hook_past_its_agents_document_cap_record_one_row(layout, persisted):
    """Names come from the old agent's first ``_MAX_SPEC_HOOK_DOCUMENTS`` documents
    (``mate_spec_policy.hook_names``), so exact copies past them add no ledger row
    for the one entry the file holds."""
    from kiro_crew.agent import _MAX_SPEC_HOOK_DOCUMENTS
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    named = {**_ARRAY_HOOK, "name": "guard"}
    off = [{**_ARRAY_HOOK, "enabled": False}] * (_MAX_SPEC_HOOK_DOCUMENTS - 1)
    cfg = _moved_before(user, mates, _old(hooks=[named, *off, named, named]), _MOVED_FILE)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    assert _file(mates, "zxc").get("hooks") == {"preToolUse": [carried]}
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}


def test_a_name_the_bots_file_already_holds_is_not_recorded_on_its_own(layout, persisted):
    """The repair names only what the old agent's own documents name."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    forged = {**_CARRIED_HOOK, "command": "other", "_crewHookName": "x/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [forged]}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    assert forged in _file(mates, "zxc")["hooks"]["preToolUse"]
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}


def test_a_named_hook_beside_an_unnamed_copy_is_carried_by_name(layout, persisted):
    """An unnamed copy runs by its own number, which a rule for the old agent's name
    does not admit, so the named hook is still carried, by name, beside it."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [_CARRIED_HOOK]}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    assert _file(mates, "zxc")["hooks"] == {"preToolUse": [_CARRIED_HOOK, carried]}
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}


def test_a_hook_under_another_agents_name_does_not_stand_in_for_its_old_agents(layout, persisted):
    """A name no ledger row lists runs by its number, so an entry carried under another
    agent's name is not the old agent's hook: that one is carried, by its name, beside it."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    foreign = {**_CARRIED_HOOK, "_crewHookName": "other/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [foreign]}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    assert _file(mates, "zxc")["hooks"] == {"preToolUse": [foreign, carried]}
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}


_ODD_ENTRIES = {
    "one entry, not a list": {**_CARRIED_HOOK, "_crewHookName": "other/PreToolUse/guard"},
    "a name that is not a string": [
        {**_CARRIED_HOOK, "_crewHookName": ["crew-zxc/PreToolUse/guard"]}
    ],
}


@pytest.mark.parametrize("entries", list(_ODD_ENTRIES.values()), ids=list(_ODD_ENTRIES))
def test_a_hand_written_hook_spelling_does_not_stand_in_for_its_old_agents(
    layout, persisted, entries
):
    """Read as its worker reads it, a hand-written entry no ledger row lists is no
    hook by the old agent's name, and an odd one does not stop the repair."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": entries}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    odd = entries if isinstance(entries, list) else [entries]
    assert _file(mates, "zxc")["hooks"] == {"preToolUse": [*odd, carried]}
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}


def test_a_named_hook_carried_with_its_row_is_left_as_it_is(layout, persisted):
    """The entry the carry wrote, which its row lists, is the old agent's hook by name;
    a copy with another matcher is not."""
    from kiro_crew.mate_policy_repair import _as_named
    from kiro_crew.mate_restriction_carry import NAMES_KEY, recorded_names

    user, mates = layout
    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [carried]}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc")]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == []

    assert _file(mates, "zxc") == moved
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}
    assert "zxc" in _ledger(mates)[CHECKED_KEY]
    narrow = {**carried, "matcher": "fs_write"}
    pair = _as_named({"hooks": {"preToolUse": [carried, narrow]}}, recorded_names("zxc"))
    assert pair["hooks"]["preToolUse"] == [carried, {**_CARRIED_HOOK, "matcher": "fs_write"}]


def test_a_repair_retry_clears_the_names_its_old_agent_no_longer_gives(layout, persisted):
    """A repair cut short after it recorded a name leaves the Bot unchecked; when the
    old agent's hook has no name by the retry, the Bot's row for it is cleared."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [carried]}}
    other = {**_ARRAY_HOOK, "action": {"type": "command", "command": "other"}}
    cfg = _moved_before(user, mates, _old(hooks=[other]), moved)
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc")]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    assert {**_CARRIED_HOOK, "command": "other"} in _file(mates, "zxc")["hooks"]["preToolUse"]
    assert "zxc" not in (_ledger(mates).get(NAMES_KEY) or {})


def test_a_repair_retry_with_nothing_missing_clears_a_name_its_old_agent_no_longer_gives(
    layout, persisted
):
    """A Bot left unchecked with two named hooks, whose old agent now names only one,
    keeps its file as it is and loses the other name's row before it is checked."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    guard = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    watch = {**_CARRIED_HOOK, "command": "watch", "_crewHookName": "crew-zxc/PreToolUse/watch"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [guard, watch]}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    gone = {**_named_row("crew-zxc"), "name": "crew-zxc/PreToolUse/watch", "command": "watch"}
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc"), gone]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []

    assert (mates / "zxc.json").read_bytes() == before
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}
    assert "zxc" in _ledger(mates)[CHECKED_KEY]


def test_a_repair_whose_config_cannot_be_read_again_clears_a_name_under_the_bots_own_id(
    layout, monkeypatch
):
    """The repair reads and clears a Bot's rows under the member id it checked it by,
    so a config it cannot load again leaves no name its old agent does not give."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    guard = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    cfg = _moved_before(user, mates, _old(), {**_MOVED_FILE, "hooks": {"preToolUse": [guard]}})
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc")]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")

    def boom():
        raise OSError("config unreadable")

    shim = type("Shim", (), {"load": staticmethod(boom)})
    monkeypatch.setattr("kiro_crew.mate_config_migration.KiroCrewConfig", shim)

    assert restore_dropped_policy(cfg) == []

    assert "zxc" not in (_ledger(mates).get(NAMES_KEY) or {})
    assert "zxc" in _ledger(mates)[CHECKED_KEY]


@pytest.mark.parametrize("case", ["shared", "past-cap"])
def test_a_repair_retry_holds_a_named_hook_its_old_agent_can_no_longer_name(
    layout, persisted, case
):
    """Names come from the old agent's whole hook list, so a retry whose old agent now
    shares the name or pushes it past the cap holds the hook, as a fresh carry would."""
    from kiro_crew.agent import _MAX_SPEC_HOOK_DOCUMENTS
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    named = {**_ARRAY_HOOK, "name": "guard"}
    hooks = {
        "shared": [named, {**named, "enabled": False}],
        "past-cap": [*[{**_ARRAY_HOOK, "enabled": False}] * _MAX_SPEC_HOOK_DOCUMENTS, named],
    }[case]
    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [carried]}}
    cfg = _moved_before(user, mates, _old(hooks=hooks), moved)
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc")]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    assert [r["capability"] for r in _ledger(mates)[HELD_KEY]["zxc"]["rules"]] == ["*"]
    assert _ledger(mates)[NAMES_KEY] == {}
    assert "zxc" in _ledger(mates)[CHECKED_KEY]


def test_a_repair_with_nothing_missing_keeps_the_name_of_an_event_given_one_entry(
    layout, persisted
):
    """An event given one entry, not a list, is read as its worker reads it: the name
    the old agent still gives for it keeps its row."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    guard = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": guard}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]), moved)
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc")]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []

    assert (mates / "zxc.json").read_bytes() == before
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [_named_row("crew-zxc")]}
    assert "zxc" in _ledger(mates)[CHECKED_KEY]


def test_a_repair_retry_carries_the_name_its_old_agent_gives_now(layout, persisted):
    """An entry carried under another name is not the old agent's hook by its name:
    after the old agent renamed it, the retry carries it by the new one, beside it."""
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [carried]}}
    cfg = _moved_before(user, mates, _old(hooks=[{**_ARRAY_HOOK, "name": "watch"}]), moved)
    ledger = {**_ledger(mates), NAMES_KEY: {"zxc": [_named_row("crew-zxc")]}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    renamed = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/watch"}
    assert _file(mates, "zxc")["hooks"] == {"preToolUse": [carried, renamed]}
    row = {**_named_row("crew-zxc"), "name": "crew-zxc/PreToolUse/watch"}
    assert _ledger(mates)[NAMES_KEY] == {"zxc": [row]}


def test_a_bot_the_migration_moves_now_is_not_repaired_at_the_next_start(layout, persisted):
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.mate_config_migration import migrate_existing_crewmates

    user, mates = layout
    _write(user, "crew-qwe", _old(toolsSettings={"execute_bash": {"fallbackAction": "deny"}}))
    cfg = KiroCrewConfig()
    cfg.agents = {"qwe": KiroCrewAgentConfig(member_id="qwe", kiro_agent="crew-qwe")}
    persisted(cfg)

    migrate_existing_crewmates(cfg)

    assert "qwe" in _ledger(mates)[CHECKED_KEY]


def test_the_move_records_the_names_it_gave_hooks_under_the_bots_id(layout, persisted):
    from kiro_crew.mate_config_migration import migrate_existing_crewmates
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    _write(user, "crew-qwe", _old(hooks=[{**_ARRAY_HOOK, "name": "guard"}]))
    cfg = KiroCrewConfig()
    cfg.agents = {"qwe": KiroCrewAgentConfig(member_id="qwe", kiro_agent="crew-qwe")}
    persisted(cfg)

    migrate_existing_crewmates(cfg)

    carried = {**_CARRIED_HOOK, "_crewHookName": "crew-qwe/PreToolUse/guard"}
    assert _file(mates, "qwe")["hooks"] == {"preToolUse": [carried]}
    member_id = cfg.agents["qwe"].member_id
    assert _ledger(mates)[NAMES_KEY] == {member_id: [_named_row("crew-qwe")]}


def owner_edit_lands_as_the_lock_is_taken(monkeypatch, mates: Path, name: str) -> None:
    """Make the owner's Abilities save of Bot *name* land just before a repair takes
    the Bot-file lock (``agents_spec_lock`` on the mate dir), as that save would
    when it holds the lock first. A repair that read the file outside the lock
    writes its older copy back and loses the save."""
    import contextlib

    import kiro_crew.agent as agent_mod

    real = agent_mod.agents_spec_lock
    landed: list[bool] = []

    @contextlib.contextmanager
    def lock(agents_dir: Path):
        if Path(agents_dir) == mates and not landed:
            landed.append(True)
            path = mates / f"{name}.json"
            spec = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps({**spec, "description": "owner edit"}), encoding="utf-8")
        with real(agents_dir):
            yield

    monkeypatch.setattr(agent_mod, "agents_spec_lock", lock)


def test_an_owner_edit_made_while_the_repair_runs_is_kept(layout, persisted, monkeypatch):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions={"rules": DENIES}), _MOVED_FILE)
    persisted(cfg)
    owner_edit_lands_as_the_lock_is_taken(monkeypatch, mates, "zxc")

    assert restore_dropped_policy(cfg) == ["zxc"]

    written = _file(mates, "zxc")
    assert written["description"] == "owner edit"
    assert written["permissions"]["rules"]


_SHELL_BOTH = {
    "execute_bash": {"deniedCommands": ["rm -rf .*", "sudo .*"], "autoAllowReadonly": True},
    "shell": {"deniedCommands": ["rm -rf .*", "sudo .*"]},
}
_SHELL_FOLDED = {"execute_bash": {"deniedCommands": ["rm -rf .*", "sudo .*"]}}


def test_a_bot_whose_old_agent_wrote_both_shell_spellings_gets_its_denies_back_and_no_hold(
    layout, persisted
):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(toolsSettings=_SHELL_BOTH), _MOVED_FILE)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    written = _file(mates, "zxc")
    merged = mate_worker.merge_worker_spec(BASE, mate_worker.worker_additions(BASE, written))
    assert merged["toolsSettings"] == _SHELL_FOLDED
    assert HELD_KEY not in _ledger(mates)
    assert _owed("zxc")[1] is False


def test_a_bot_that_already_carries_the_folded_shell_entry_is_not_repaired_again(layout, persisted):
    user, mates = layout
    carried = {"toolsSettings": _SHELL_FOLDED}
    cfg = _moved_before(user, mates, _old(toolsSettings=_SHELL_BOTH), {**_MOVED_FILE, **carried})
    persisted(cfg)
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []

    assert (mates / "zxc.json").read_bytes() == before
    assert HELD_KEY not in _ledger(mates)


#: An old agent's block that names a bundle beside its rules (KAS expands the bundle
#: into allow rules on its own side) and denies one capability.
_BUNDLE_BLOCK = {
    "policies": ["read-only-shell"],
    "rules": [{"capability": "subagent", "effect": "deny", "match": ["*"]}],
}


def test_a_deny_beside_a_named_bundle_is_carried_and_nothing_asks_on_every_call(layout, persisted):
    """A bundle is a grant: the deny beside it is carried, and the Bot keeps its Trust."""
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), _MOVED_FILE)
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    written = _file(mates, "zxc")
    assert written["permissions"] == {"rules": _BUNDLE_BLOCK["rules"]}
    assert "zxc" not in (_ledger(mates).get(HELD_KEY) or {})
    assert _owed("zxc")[1] is False


def test_a_bot_off_kas_holds_a_deny_beside_a_bundle_under_its_own_capability(
    layout, persisted, monkeypatch
):
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), _MOVED_FILE)
    persisted(cfg)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "kiro-cli")

    assert restore_dropped_policy(cfg) == ["zxc"]

    caps = {r["capability"] for r in _ledger(mates)[HELD_KEY]["zxc"]["rules"]}
    assert caps == {"subagent"}


def test_a_bot_an_earlier_start_held_on_every_call_is_rechecked_once(
    layout, persisted, monkeypatch
):
    """The hold an earlier release recorded for a bundle block is replaced, once."""
    from kiro_crew import mate_held_rules
    from kiro_crew.mate_held_rules import ANY, held_for
    from kiro_crew.mate_policy_repair import RESPLIT_KEY
    from kiro_crew.providers.base import EVENT_PERMISSION_REQUEST, LLMEvent

    monkeypatch.setattr(mate_held_rules, "_member_of", lambda agent: agent)
    user, mates = layout
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), _MOVED_FILE)
    persisted(cfg)
    ledger = _ledger(mates)
    ledger[CHECKED_KEY] = ["zxc"]
    ledger[HELD_KEY] = {
        "zxc": {
            "member_id": "zxc",
            "rules": [{"text": "its permissions rule to deny subagent (*)", "capability": ANY}],
        }
    }
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    shell_call = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST, title="ls", request_id="r1", tool_kind="execute"
    )
    assert held_for(shell_call, agent="zxc")

    assert restore_dropped_policy(cfg) == ["zxc"]

    after = _ledger(mates)
    assert "zxc" not in (after.get(HELD_KEY) or {})
    assert after[RESPLIT_KEY] == ["zxc"]
    assert _file(mates, "zxc")["permissions"] == {"rules": _BUNDLE_BLOCK["rules"]}
    assert held_for(shell_call, agent="zxc") == []
    # Once: the next start leaves the Bot alone.
    assert restore_dropped_policy(cfg) == []


def _checked_every_call_hold(mates: Path) -> list[dict[str, str]]:
    from kiro_crew.mate_held_rules import ANY

    rules = [{"text": "its permissions rule to deny subagent (*)", "capability": ANY}]
    ledger = _ledger(mates)
    ledger[CHECKED_KEY] = ["zxc"]
    ledger[HELD_KEY] = {"zxc": {"member_id": "zxc", "rules": rules}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    return rules


def test_recheck_keeps_the_old_hold_when_the_deny_write_fails(layout, persisted, monkeypatch):
    from kiro_crew.mate_config import MateConfigError
    from kiro_crew.mate_policy_repair import RESPLIT_KEY

    user, mates = layout
    cfg = _moved_before(
        user,
        mates,
        _old(
            permissions=_BUNDLE_BLOCK,
            toolsSettings={"execute_bash": {"fallbackAction": "deny"}},
        ),
        _MOVED_FILE,
    )
    persisted(cfg)
    old_rules = _checked_every_call_hold(mates)
    writes = []

    def fail_write(name, spec):
        writes.append(spec)
        raise MateConfigError("deny write failed")

    monkeypatch.setattr("kiro_crew.mate_policy_repair.write_mate_spec", fail_write)

    assert restore_dropped_policy(cfg) == []

    assert writes and writes[0]["permissions"]["rules"]
    after = _ledger(mates)
    assert all(rule in after[HELD_KEY]["zxc"]["rules"] for rule in old_rules)
    assert "zxc" not in after.get(RESPLIT_KEY, [])
    assert _file(mates, "zxc") == _MOVED_FILE


def test_recheck_clears_the_hold_when_the_file_already_carries_the_deny(layout, persisted):
    from kiro_crew.mate_policy_repair import RESPLIT_KEY

    user, mates = layout
    carried = {**_MOVED_FILE, "permissions": {"rules": _BUNDLE_BLOCK["rules"]}}
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), carried)
    persisted(cfg)
    _checked_every_call_hold(mates)

    assert restore_dropped_policy(cfg) == []

    after = _ledger(mates)
    assert "zxc" not in after.get(HELD_KEY, {})
    assert after[RESPLIT_KEY] == ["zxc"]
    assert _file(mates, "zxc") == carried


def test_recheck_retries_when_clearing_the_hold_fails(layout, persisted, monkeypatch):
    from kiro_crew.mate_policy_repair import RESPLIT_KEY
    from kiro_crew.mate_restriction_carry import _hold

    user, mates = layout
    carried = {**_MOVED_FILE, "permissions": {"rules": _BUNDLE_BLOCK["rules"]}}
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), carried)
    persisted(cfg)
    old_rules = _checked_every_call_hold(mates)
    monkeypatch.setattr(
        "kiro_crew.mate_policy_repair._hold",
        lambda name, held, rows=None, *, member_id: (
            _hold(name, held, rows, member_id=member_id) if held else False
        ),
        raising=False,
    )

    assert restore_dropped_policy(cfg) == []

    after = _ledger(mates)
    assert "zxc" not in after.get(RESPLIT_KEY, [])
    assert after[HELD_KEY]["zxc"]["rules"] == old_rules
    assert _file(mates, "zxc") == carried


@pytest.mark.parametrize(
    "extra",
    [
        {"permissions": "strict"},
        {"permissions": {"defaultEffect": "deny"}},
        {"toolsSettings": ["execute_bash"]},
        {"hooks": "x"},
    ],
)
def test_a_recheck_keeps_an_every_call_hold_that_is_not_a_bundle(layout, persisted, extra):
    """Only a bundle beside its rules is read again; a limit that cannot be carried stays held."""
    from kiro_crew.mate_held_rules import ANY
    from kiro_crew.mate_policy_repair import RESPLIT_KEY

    user, mates = layout
    cfg = _moved_before(user, mates, _old(**extra), _MOVED_FILE)
    persisted(cfg)
    hold = [{"text": "one of its limits", "capability": ANY}]
    ledger = _ledger(mates)
    ledger[CHECKED_KEY] = ["zxc"]
    ledger[HELD_KEY] = {"zxc": {"member_id": "zxc", "rules": hold}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")

    assert restore_dropped_policy(cfg) == []

    after = _ledger(mates)
    assert after[HELD_KEY]["zxc"]["rules"] == hold
    assert after[RESPLIT_KEY] == ["zxc"]


def test_a_recheck_that_keeps_its_hold_drops_a_name_its_old_agent_does_not_give(layout, persisted):
    """A rechecked Bot is read against its old agent again: once that agent gives no
    hook documents, the recheck keeps the hold and the file and drops the name's row."""
    from kiro_crew.mate_held_rules import ANY
    from kiro_crew.mate_policy_repair import RESPLIT_KEY
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    user, mates = layout
    guard = {**_CARRIED_HOOK, "_crewHookName": "crew-zxc/PreToolUse/guard"}
    moved = {**_MOVED_FILE, "hooks": {"preToolUse": [guard]}}
    cfg = _moved_before(user, mates, _old(permissions="strict"), moved)
    persisted(cfg)
    hold = [{"text": "one of its limits", "capability": ANY}]
    ledger = _ledger(mates)
    ledger[CHECKED_KEY] = ["zxc"]
    ledger[HELD_KEY] = {"zxc": {"member_id": "zxc", "rules": hold}}
    ledger[NAMES_KEY] = {"zxc": [_named_row("crew-zxc")]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []

    after = _ledger(mates)
    assert "zxc" not in (after.get(NAMES_KEY) or {})
    assert after[HELD_KEY]["zxc"]["rules"] == hold
    assert after[RESPLIT_KEY] == ["zxc"]
    assert (mates / "zxc.json").read_bytes() == before


def test_an_unchecked_bot_with_an_every_call_hold_still_gets_its_first_repair(layout, persisted):
    """A hold left by a failed first write is no reason to skip writing the deny."""
    from kiro_crew.mate_held_rules import ANY
    from kiro_crew.mate_policy_repair import RESPLIT_KEY

    user, mates = layout
    hook = {"preToolUse": [{"matcher": "*", "command": "guard"}]}
    cfg = _moved_before(user, mates, _old(hooks=hook, permissions={"rules": DENIES}), _MOVED_FILE)
    persisted(cfg)
    ledger = _ledger(mates)
    ledger[HELD_KEY] = {
        "zxc": {"member_id": "zxc", "rules": [{"text": "its preToolUse hook", "capability": ANY}]}
    }
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")

    assert restore_dropped_policy(cfg) == ["zxc"]

    written = _file(mates, "zxc")
    assert all(r in written["permissions"]["rules"] for r in DENIES)
    after = _ledger(mates)
    assert after[CHECKED_KEY] == ["zxc"]
    assert "zxc" not in (after.get(RESPLIT_KEY) or [])


def test_a_recheck_drops_the_asks_an_every_call_hold_wrote_into_the_file(layout, persisted):
    """Those asks outrank the user's own allow rules, so reads asked even off Trust."""
    from kiro_crew.mate_held_rules import _ASKABLE, ANY

    user, mates = layout
    asks = [{"capability": c, "effect": "ask"} for c in sorted(_ASKABLE)]
    own_ask = {"capability": "web_fetch", "effect": "ask"}
    block = {"policies": ["read-only-shell"], "rules": [*_BUNDLE_BLOCK["rules"], own_ask]}
    moved = {**_MOVED_FILE, "permissions": {"rules": asks}}
    cfg = _moved_before(user, mates, _old(permissions=block), moved)
    persisted(cfg)
    ledger = _ledger(mates)
    ledger[CHECKED_KEY] = ["zxc"]
    ledger[HELD_KEY] = {
        "zxc": {"member_id": "zxc", "rules": [{"text": "its permissions", "capability": ANY}]}
    }
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")

    restore_dropped_policy(cfg)

    rules = _file(mates, "zxc")["permissions"]["rules"]
    assert {"capability": "fs_read", "effect": "ask"} not in rules
    assert {"capability": "shell", "effect": "ask"} not in rules
    assert own_ask in rules
    assert _BUNDLE_BLOCK["rules"][0] in rules
    assert "zxc" not in (_ledger(mates).get(HELD_KEY) or {})


def _held_on_every_call(mates: Path, *, checked: list[str], rechecked: list[str] = ()) -> None:
    from kiro_crew.mate_held_rules import ANY
    from kiro_crew.mate_policy_repair import RESPLIT_KEY

    ledger = _ledger(mates)
    ledger[CHECKED_KEY] = checked
    if rechecked:
        ledger[RESPLIT_KEY] = list(rechecked)
    else:
        ledger[HELD_KEY] = {
            "zxc": {"member_id": "zxc", "rules": [{"text": "its permissions", "capability": ANY}]}
        }
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")


def test_a_recheck_keeps_the_asks_an_owner_pruned_the_hold_down_to(layout, persisted):
    """Only the whole set the hold wrote is removed; a pruned set is the owner's choice."""
    user, mates = layout
    kept = [
        {"capability": "shell", "effect": "ask"},
        {"capability": "fs_write", "effect": "ask", "match": ["/etc/**"]},
    ]
    moved = {**_MOVED_FILE, "permissions": {"rules": kept}}
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), moved)
    persisted(cfg)
    _held_on_every_call(mates, checked=["zxc"])

    restore_dropped_policy(cfg)

    rules = _file(mates, "zxc")["permissions"]["rules"]
    assert all(r in rules for r in kept)


def test_a_bot_an_earlier_recheck_left_with_the_asks_is_cleaned_once(layout, persisted):
    """A recheck that dropped the hold but kept the asks is followed by one that removes them."""
    from kiro_crew.mate_held_rules import _ASKABLE
    from kiro_crew.mate_policy_repair import ASKS_KEY

    user, mates = layout
    asks = [{"capability": c, "effect": "ask"} for c in sorted(_ASKABLE)]
    moved = {**_MOVED_FILE, "permissions": {"rules": [*asks, *_BUNDLE_BLOCK["rules"]]}}
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), moved)
    persisted(cfg)
    _held_on_every_call(mates, checked=["zxc"], rechecked=["zxc"])

    restore_dropped_policy(cfg)

    rules = _file(mates, "zxc")["permissions"]["rules"]
    assert not any(r in rules for r in asks)
    assert _BUNDLE_BLOCK["rules"][0] in rules
    assert _ledger(mates)[ASKS_KEY] == ["zxc"]
    before = (mates / "zxc.json").read_bytes()
    restore_dropped_policy(cfg)
    assert (mates / "zxc.json").read_bytes() == before


def test_a_bot_held_on_every_call_for_array_form_hooks_is_rechecked_once(layout, persisted):
    """The every-call recheck already listed such a Bot and kept its hold, so the
    hooks recheck runs under its own marker."""
    from kiro_crew.mate_held_rules import _ASKABLE, ANY
    from kiro_crew.mate_policy_repair import ASKS_KEY, RESPLIT_KEY

    user, mates = layout
    asks = [{"capability": c, "effect": "ask"} for c in sorted(_ASKABLE)]
    moved = {**_MOVED_FILE, "permissions": {"rules": asks}}
    cfg = _moved_before(user, mates, _old(hooks=[_ARRAY_HOOK]), moved)
    persisted(cfg)
    ledger = _ledger(mates)
    ledger.update({CHECKED_KEY: ["zxc"], RESPLIT_KEY: ["zxc"], ASKS_KEY: ["zxc"]})
    hold = [{"text": "its preToolUse hook on *", "capability": ANY}]
    ledger[HELD_KEY] = {"zxc": {"member_id": "zxc", "rules": hold}}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")

    assert restore_dropped_policy(cfg) == ["zxc"]

    after = _ledger(mates)
    assert "zxc" not in (after.get(HELD_KEY) or {})
    assert after["held_array_hooks_rechecked"] == ["zxc"]
    assert _file(mates, "zxc") == {**_MOVED_FILE, "hooks": {"preToolUse": [_CARRIED_HOOK]}}
    before = (mates / "zxc.json").read_bytes()
    assert restore_dropped_policy(cfg) == []
    assert (mates / "zxc.json").read_bytes() == before


@pytest.mark.parametrize(
    "extra", [{}, {"permissions": {"rules": DENIES}}], ids=["hook", "hook-and-denies"]
)
def test_a_bot_this_release_moved_with_a_held_array_hook_keeps_its_notice(layout, persisted, extra):
    """The move derived its hold with this release's carry, so no recheck reads it
    again: no repair, and no notice saying earlier work ran without its limits."""
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.mate_config_migration import migrate_existing_crewmates
    from kiro_crew.mate_held_rules import ANY
    from kiro_crew.mate_upgrade_notice import POLICY_OWED_FILENAME
    from kiro_crew.members import member_dir, member_slug

    user, mates = layout
    _write(user, "crew-qwe", _old(hooks=[{**_ARRAY_HOOK, "confirm": True}], **extra))
    cfg = KiroCrewConfig()
    cfg.agents = {"qwe": KiroCrewAgentConfig(member_id="qwe", kiro_agent="crew-qwe")}
    persisted(cfg)
    migrate_existing_crewmates(cfg)
    assert [r["capability"] for r in _ledger(mates)[HELD_KEY]["qwe"]["rules"]] == [ANY]
    owed = member_dir(member_slug("qwe")) / POLICY_OWED_FILENAME
    before = owed.read_bytes()

    assert restore_dropped_policy(cfg) == []

    assert owed.read_bytes() == before


@pytest.mark.parametrize(
    "extra", [{}, {"permissions": {"rules": DENIES}}], ids=["hook", "hook-and-denies"]
)
def test_an_earlier_held_array_hook_still_not_carried_owes_no_second_notice(
    layout, persisted, extra
):
    """The hooks recheck derives the hold an earlier release recorded: the worker
    asks as it did, so no notice says its work ran without its limits."""
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.mate_config_migration import migrate_existing_crewmates
    from kiro_crew.mate_policy_repair import HOOKS_KEY
    from kiro_crew.mate_upgrade_notice import POLICY_OWED_FILENAME
    from kiro_crew.members import member_dir, member_slug

    user, mates = layout
    _write(user, "crew-qwe", _old(hooks=[{**_ARRAY_HOOK, "confirm": True}], **extra))
    cfg = KiroCrewConfig()
    cfg.agents = {"qwe": KiroCrewAgentConfig(member_id="qwe", kiro_agent="crew-qwe")}
    persisted(cfg)
    migrate_existing_crewmates(cfg)
    ledger = _ledger(mates)
    hold = ledger[HELD_KEY]["qwe"]["rules"]
    ledger[HOOKS_KEY] = []
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    owed = member_dir(member_slug("qwe")) / POLICY_OWED_FILENAME
    owed.unlink()

    assert restore_dropped_policy(cfg) == []

    assert not owed.exists()
    after = _ledger(mates)
    assert after[HELD_KEY]["qwe"]["rules"] == hold
    assert after[HOOKS_KEY] == ["qwe"]


def test_an_earlier_hold_worded_otherwise_owes_no_second_notice(layout, persisted, monkeypatch):
    """An earlier release named a hook by its trigger as written (``PreToolUse``), this
    one by the event it fires on: the hold asks for the same calls, so no notice."""
    from kiro_crew.config.loader import KiroCrewAgentConfig
    from kiro_crew.mate_config_migration import migrate_existing_crewmates
    from kiro_crew.mate_held_rules import ANY
    from kiro_crew.mate_policy_repair import HOOKS_KEY
    from kiro_crew.mate_upgrade_notice import POLICY_OWED_FILENAME
    from kiro_crew.members import member_dir, member_slug

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    _write(user, "crew-qwe", _old(hooks=[{**_ARRAY_HOOK, "trigger": "PreToolUse"}]))
    cfg = KiroCrewConfig()
    cfg.agents = {"qwe": KiroCrewAgentConfig(member_id="qwe", kiro_agent="crew-qwe")}
    persisted(cfg)
    migrate_existing_crewmates(cfg)
    ledger = _ledger(mates)
    hold = ledger[HELD_KEY]["qwe"]["rules"]
    assert [r["capability"] for r in hold] == [ANY]
    worded = [{**r, "text": r["text"].replace("preToolUse", "PreToolUse")} for r in hold]
    assert worded != hold
    ledger[HELD_KEY]["qwe"]["rules"] = worded
    ledger[HOOKS_KEY] = []
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    owed = member_dir(member_slug("qwe")) / POLICY_OWED_FILENAME
    owed.unlink()

    assert restore_dropped_policy(cfg) == []

    assert not owed.exists()
    assert _ledger(mates)[HOOKS_KEY] == ["qwe"]


def test_a_bot_never_held_on_every_call_keeps_a_full_set_of_asks(layout, persisted):
    """A whole set of bare asks on a Bot no every-call hold touched is its owner's."""
    from kiro_crew.mate_held_rules import _ASKABLE

    user, mates = layout
    asks = [{"capability": c, "effect": "ask"} for c in sorted(_ASKABLE)]
    moved = {**_MOVED_FILE, "permissions": {"rules": [*asks, *_BUNDLE_BLOCK["rules"]]}}
    cfg = _moved_before(user, mates, _old(permissions=_BUNDLE_BLOCK), moved)
    persisted(cfg)
    _held_on_every_call(mates, checked=["zxc"], rechecked=["other"])
    before = (mates / "zxc.json").read_bytes()

    assert restore_dropped_policy(cfg) == []

    assert (mates / "zxc.json").read_bytes() == before


_BASE_CHECK = {"matcher": "execute_bash", "command": "crew-check.sh"}
_BASE_DENY = {"capability": "web_fetch", "effect": "deny"}
_BASE_POLICY = {"hooks": {"preToolUse": [_BASE_CHECK]}, "permissions": {"rules": [_BASE_DENY]}}


@pytest.mark.parametrize("checked", [False, True])
@pytest.mark.parametrize("backend, held", [("claude", True), ("codex", True), ("kas", False)])
def test_a_limit_the_base_holds_but_the_backend_never_runs_is_held_once(
    layout, persisted, monkeypatch, checked, backend, held
):
    """Off KAS the base's ``preToolUse`` check and deny rule never run, so a Bot whose
    old agent repeats them gets both held, named, on its first repair and, when an
    earlier release already checked it, on one more read; a later start reads nothing."""
    from kiro_crew.mate_policy_repair import BASE_HELD_KEY

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: backend)
    user, mates = layout
    _write(mates, "kirocrew-mate-worker", {**BASE, **_BASE_POLICY})
    cfg = _moved_before(user, mates, _old(**_BASE_POLICY), _MOVED_FILE)
    if checked:
        ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
        (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == (["zxc"] if held else [])

    ledger = _ledger(mates)
    texts = [r["text"] for r in ledger.get(HELD_KEY, {}).get("zxc", {}).get("rules", [])]
    expected = ["its preToolUse hook on execute_bash", "its permissions rule to deny web_fetch"]
    assert texts == (expected if held else [])
    assert ledger[BASE_HELD_KEY] == ["zxc"]
    prompt, _ = _owed("zxc")
    assert ("preToolUse hook on execute_bash" in prompt) is held
    assert restore_dropped_policy(cfg) == []
    assert _ledger(mates) == ledger


def test_a_backfill_holds_only_what_the_base_left_out_and_tells_the_owner_again(
    layout, persisted, monkeypatch
):
    """A checked claude Bot whose owner released its own shell check's hold: the
    backfill holds the base-held check beside what is recorded, never the released
    one again, even though both read the same; the notice already claimed is owed again."""
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY
    from kiro_crew.mate_upgrade_notice import mark_policy_owed

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    own = {"matcher": "execute_bash", "command": "bot-check.sh"}
    _write(mates, "kirocrew-mate-worker", {**BASE, "hooks": {"preToolUse": [_BASE_CHECK]}})
    old = _old(hooks={"preToolUse": [_BASE_CHECK, own]})
    cfg = _moved_before(user, mates, old, _MOVED_FILE)
    ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)
    mark_policy_owed("zxc", "an earlier change", held=True)
    assert "an earlier change" in _owed("zxc")[0]

    assert restore_dropped_policy(cfg) == ["zxc"]

    after = _ledger(mates)
    assert after[HELD_KEY]["zxc"]["rules"] == [
        {"text": "its preToolUse hook on execute_bash", "capability": "shell"}
    ]
    assert after[BASE_HELD_KEY] == ["zxc"]
    prompt, held = _owed("zxc")
    assert "preToolUse hook on execute_bash" in prompt and "an earlier change" not in prompt
    assert held is True


def test_a_backfill_keeps_a_recorded_hold_and_adds_beside_it(layout, persisted, monkeypatch):
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    _write(mates, "kirocrew-mate-worker", {**BASE, **_BASE_POLICY})
    cfg = _moved_before(user, mates, _old(**_BASE_POLICY), _MOVED_FILE)
    recorded = [{"text": "its toolsSettings for fs_read", "capability": "fs_read"}]
    ledger = {
        **_ledger(mates),
        CHECKED_KEY: ["zxc"],
        HELD_KEY: {"zxc": {"member_id": "zxc", "rules": recorded}},
    }
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == ["zxc"]

    rules = _ledger(mates)[HELD_KEY]["zxc"]["rules"]
    assert rules[0] == recorded[0] and len(rules) == 3
    assert _ledger(mates)[BASE_HELD_KEY] == ["zxc"]


def test_a_checked_kas_bot_whose_old_agent_is_gone_is_read_once(layout, persisted, caplog):
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY

    user, mates = layout
    cfg = _moved_before(user, mates, _old(), _MOVED_FILE)
    (user / "crew-zxc.json").unlink()
    ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    with caplog.at_level("WARNING"):
        assert restore_dropped_policy(cfg) == []
    assert _ledger(mates)[BASE_HELD_KEY] == ["zxc"]
    assert "not read for base-held limits" not in caplog.text


def test_a_checked_off_kas_bot_whose_old_agent_is_gone_keeps_the_backfill_pending(
    layout, persisted, monkeypatch, caplog
):
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    cfg = _moved_before(user, mates, _old(), _MOVED_FILE)
    (user / "crew-zxc.json").unlink()
    ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    with caplog.at_level("WARNING"):
        assert restore_dropped_policy(cfg) == []
    assert "zxc" not in (_ledger(mates).get(BASE_HELD_KEY) or [])
    assert "not read for base-held limits" not in caplog.text


def test_an_unreadable_old_agent_keeps_the_base_hold_backfill_pending(
    layout, persisted, monkeypatch
):
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    _write(mates, "kirocrew-mate-worker", {**BASE, **_BASE_POLICY})
    cfg = _moved_before(user, mates, _old(**_BASE_POLICY), _MOVED_FILE)
    ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    (user / "crew-zxc.json").write_text("{not json", encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == []
    assert "zxc" not in (_ledger(mates).get(BASE_HELD_KEY) or [])

    _write(user, "crew-zxc", _old(**_BASE_POLICY))
    assert restore_dropped_policy(cfg) == ["zxc"]
    assert _ledger(mates)[BASE_HELD_KEY] == ["zxc"]
    assert [r["capability"] for r in _ledger(mates)[HELD_KEY]["zxc"]["rules"]] == [
        "shell",
        "web_fetch",
    ]


def test_a_recheck_that_records_a_base_held_deny_reopens_its_claimed_notice(
    layout, persisted, monkeypatch
):
    from kiro_crew.mate_upgrade_notice import mark_policy_owed

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    _write(mates, "kirocrew-mate-worker", {**BASE, **_BASE_POLICY})
    old = _old(permissions=_BASE_POLICY["permissions"], hooks=[_ARRAY_HOOK])
    cfg = _moved_before(user, mates, old, _MOVED_FILE)
    persisted(cfg)
    _held_on_every_call(mates, checked=["zxc"])
    mark_policy_owed("zxc", "an earlier change", held=True)
    assert "an earlier change" in _owed("zxc")[0]

    assert restore_dropped_policy(cfg) == ["zxc"]

    rules = _ledger(mates)[HELD_KEY]["zxc"]["rules"]
    assert "web_fetch" in {r["capability"] for r in rules}
    prompt, held = _owed("zxc")
    assert "permissions rule to deny web_fetch" in prompt
    assert "an earlier change" not in prompt
    assert held is True


def test_a_differently_named_unreadable_old_agent_keeps_the_base_hold_backfill_pending(
    layout, persisted, monkeypatch
):
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    _write(mates, "kirocrew-mate-worker", {**BASE, **_BASE_POLICY})
    cfg = _moved_before(user, mates, _old(**_BASE_POLICY), _MOVED_FILE)
    (user / "crew-zxc.json").unlink()
    _write(user, "package-agent", _old(**_BASE_POLICY))
    _write(user, "other-package-agent", _old(**_BASE_POLICY, description="other"))
    ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    assert restore_dropped_policy(cfg) == []
    assert "zxc" not in (_ledger(mates).get(BASE_HELD_KEY) or [])

    (user / "other-package-agent.json").unlink()
    assert restore_dropped_policy(cfg) == ["zxc"]
    assert _ledger(mates)[BASE_HELD_KEY] == ["zxc"]
    assert [r["capability"] for r in _ledger(mates)[HELD_KEY]["zxc"]["rules"]] == [
        "shell",
        "web_fetch",
    ]


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="POSIX permission bits")
def test_a_differently_named_unreadable_old_agent_file_keeps_the_base_hold_backfill_pending(
    layout, persisted, monkeypatch
):
    from kiro_crew.mate_base_held_backfill import BASE_HELD_KEY

    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda c, n=None: "claude")
    user, mates = layout
    _write(mates, "kirocrew-mate-worker", {**BASE, **_BASE_POLICY})
    cfg = _moved_before(user, mates, _old(**_BASE_POLICY), _MOVED_FILE)
    (user / "crew-zxc.json").unlink()
    _write(user, "package-agent", _old(**_BASE_POLICY))
    old_agent = user / "package-agent.json"
    old_agent_mode = old_agent.stat().st_mode & 0o777
    ledger = {**_ledger(mates), CHECKED_KEY: ["zxc"]}
    (mates.parent / "migrated.json").write_text(json.dumps(ledger), encoding="utf-8")
    persisted(cfg)

    old_agent.chmod(0o000)
    try:
        assert restore_dropped_policy(cfg) == []
        assert "zxc" not in (_ledger(mates).get(BASE_HELD_KEY) or [])
    finally:
        old_agent.chmod(old_agent_mode)

    assert restore_dropped_policy(cfg) == ["zxc"]
    assert _ledger(mates)[BASE_HELD_KEY] == ["zxc"]
