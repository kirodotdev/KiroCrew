"""The ``capabilities.script_hooks`` ``hooks`` list: a profile can let named hooks run.

A profile (such as the one bound to scheduled jobs) turns script hooks on and names
the hooks that may run. An agent spec's hook is named ``<agent>/<Event>/<n>``, and a
hook document with a name of its own ``<agent>/<Event>/<name>`` too; a Hooks-page
hook by its name. A listed hook runs, and its exit 2 still blocks; an
unlisted one is refused and its PreToolUse still blocks. No ``hooks`` list: every
hook runs, as before. Being listed changes only whether the hook runs: the shell
deny list and the sandbox still apply. A refusal a policy decision makes is
audited with that decision's rule and layer.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew.platform.governance import parse_profile, resolve

SCOPE = "capabilities.script_hooks"


def _profile(hooks: list[str] | None, mode: str = "allow") -> object:
    gate: dict = {"enabled": True}
    if hooks is not None:
        gate["scopes"] = {"hooks": {"mode": mode, mode: hooks}}
    return parse_profile({"name": "cron", "capabilities": {"script_hooks": gate}})


def _install(monkeypatch: pytest.MonkeyPatch, profile: object) -> None:
    from kiro_crew.platform import context as pc
    from kiro_crew.platform import governance_profiles

    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    real = pc.current_context()
    ctx = SimpleNamespace(governance=None, security=real.security)
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    monkeypatch.setattr(governance_profiles, "resolve_active_scope", lambda *a, **k: profile)
    # A CI runner may have no namespace sandbox; the spawn path is still the
    # sandboxed one (``sandboxed_spawn_argv_async``), only its wrapping is a pass-through.
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))


def _spec_hooks(agent: str, origin: str, *commands: str, key: str = "preToolUse") -> list:
    from kiro_crew.agent_sdk.spec_hooks import _convert

    entries = [{"command": c} for c in commands]
    hooks, _ = _convert(agent, {"hooks": {key: entries}})
    return [dataclasses.replace(h, spec_origin=origin) for h in hooks]


def _doc(trigger: str, command: str, **extra: object) -> dict:
    return {"trigger": trigger, "action": {"type": "command", "command": command}, **extra}


def _documents(agent: str, *docs: dict) -> list:
    from kiro_crew.agent_sdk.spec_hooks import _convert

    hooks, _ = _convert(agent, {"hooks": list(docs)})
    return [dataclasses.replace(h, spec_origin="user") for h in hooks]


def test_the_hooks_list_names_hooks_case_insensitively() -> None:
    profile = _profile(["guarded/PreToolUse/1"])
    assert resolve(None, profile, SCOPE, "hooks:guarded/pretooluse/1").permitted
    assert not resolve(None, profile, SCOPE, "hooks:guarded/PreToolUse/2").permitted
    assert resolve(None, _profile(None), SCOPE, "hooks:anything").permitted


def test_a_hook_is_named_by_its_spec_place_or_its_own_name() -> None:
    from kiro_crew.hook_event_governance import hook_policy_name
    from kiro_crew.hooks import ScriptHook

    first, second = _spec_hooks("guarded", "user", "a", "b")
    assert hook_policy_name(first) == "guarded/PreToolUse/1"
    assert hook_policy_name(second) == "guarded/PreToolUse/2"
    (project,) = _spec_hooks("guarded", "project", "a")
    assert hook_policy_name(project) == "guarded/PreToolUse/1"
    page = ScriptHook(id="abc123", name="  email-guard ", event=first.event, command="a")
    assert hook_policy_name(page) == "email-guard"


def test_a_compaction_or_subagentstop_hook_takes_no_number_so_a_grant_keeps_its_hook() -> None:
    from kiro_crew.agent_sdk.spec_hooks import _convert
    from kiro_crew.hook_event_governance import hook_policy_name

    def doc(trigger: str, command: str, **extra: object) -> dict:
        return {"trigger": trigger, "action": {"type": "command", "command": command}, **extra}

    documents = [
        doc("PreCompact", "c", confirm=True),
        doc("PreToolUse", "a"),
        doc("postCompact", "c"),
        doc("PreToolUse", "b"),
        doc("SubagentStop", "c"),
        doc("PreToolUse", "d"),
    ]
    hooks, unconfirmable = _convert("guarded", {"hooks": documents})
    named = [dataclasses.replace(h, spec_origin="user") for h in hooks]
    assert [(hook_policy_name(h), h.command) for h in named] == [
        ("guarded/PreToolUse/1", "a"),
        ("guarded/PreToolUse/2", "b"),
        ("guarded/PreToolUse/3", "d"),
    ]
    assert unconfirmable == 0


@pytest.mark.asyncio
async def test_a_listed_hook_runs_and_an_unlisted_one_blocks(monkeypatch) -> None:
    from kiro_crew.hooks import run_script_hook

    _install(monkeypatch, _profile(["guarded/PreToolUse/1"]))
    listed, unlisted = _spec_hooks("guarded", "user", "exit 0", "exit 0")

    ran = await run_script_hook(listed, "", {"session_key": "cron:job"})
    assert ran.exit_code == 0 and not ran.refused

    refused = await run_script_hook(unlisted, "", {"session_key": "cron:job"})
    assert refused.refused and refused.exit_code == 2
    assert (
        "'guarded/PreToolUse/2' is not in the hooks list: "
        "refused by profile 'cron' at the profile layer"
    ) in refused.error
    refused.from_spec = True
    assert refused.pre_tool_blocks


@pytest.mark.asyncio
async def test_a_listed_hook_that_exits_2_still_blocks(monkeypatch) -> None:
    from kiro_crew.hooks import run_script_hook

    _install(monkeypatch, _profile(["guarded/PreToolUse/1"]))
    (listed,) = _spec_hooks("guarded", "user", "exit 2")
    result = await run_script_hook(listed, "", {"session_key": "cron:job"})
    assert result.exit_code == 2 and not result.refused


@pytest.mark.asyncio
async def test_a_listed_hook_still_meets_the_deny_list_and_the_sandbox(monkeypatch) -> None:
    from kiro_crew import hooks as hooks_mod
    from kiro_crew import sandbox
    from kiro_crew.hooks import ScriptHook, run_script_hook

    _install(monkeypatch, _profile(["guarded/PreToolUse/1", "email-guard"]))
    monkeypatch.setattr(
        hooks_mod, "effective_denied_regexes_from_config", lambda: [r"\bforbidden-word\b"]
    )
    spawned: list[list[str]] = []
    real_spawn = sandbox.sandboxed_spawn_argv_async

    async def _recording(argv, *a, **k):
        spawned.append(list(argv))
        return await real_spawn(argv, *a, **k)

    monkeypatch.setattr(sandbox, "sandboxed_spawn_argv_async", _recording)

    (spec_hook,) = _spec_hooks("guarded", "project", "echo forbidden-word")
    page = ScriptHook(id="p", name="email-guard", event=spec_hook.event, command="")
    page.command = "echo forbidden-word"
    for hook in (spec_hook, page):
        result = await run_script_hook(hook, "", {"session_key": "cron:job"})
        assert result.refused and result.exit_code == 2
        assert "governance" not in result.error
    assert spawned == []

    page.command = "exit 0"
    result = await run_script_hook(page, "", {"session_key": "cron:job"})
    assert result.exit_code == 0
    assert len(spawned) == 1


@pytest.mark.asyncio
async def test_without_a_hooks_list_every_hook_runs(monkeypatch) -> None:
    from kiro_crew.hooks import run_script_hook

    _install(monkeypatch, _profile(None))
    for hook in _spec_hooks("guarded", "project", "exit 0", "exit 0"):
        result = await run_script_hook(hook, "", {"session_key": "cron:job"})
        assert result.exit_code == 0 and not result.refused


@pytest.mark.asyncio
async def test_a_skills_only_hook_follows_the_hooks_list(monkeypatch, tmp_path: Path) -> None:
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHookStore

    store = ScriptHookStore(tmp_path)
    store.create(
        {
            "name": "loader",
            "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
            "command": "",
            "skills": ["plain"],
        }
    )
    _install(monkeypatch, _profile(["other"]))
    assert await store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", session_key="cron:job") == []
    _install(monkeypatch, _profile(["loader"]))
    results = await store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", session_key="cron:job")
    assert [r.stdout for r in results] == ["Load skills: $plain"]


def test_each_hooks_list_decision_is_audited(monkeypatch) -> None:
    from kiro_crew import sel as sel_mod
    from kiro_crew.hook_event_governance import hook_refusal

    rows: list[dict] = []
    monkeypatch.setattr(
        sel_mod,
        "sel",
        lambda: SimpleNamespace(log_governance_decision=lambda **k: rows.append(k)),
    )
    _install(monkeypatch, _profile(["guarded/PreToolUse/1"]))
    listed, unlisted = _spec_hooks("guarded", "user", "a", "b")
    assert hook_refusal("cron:job", listed) is None
    assert hook_refusal("cron:job", unlisted)
    # The admitted hook's command is asked too, recorded by the hook's name.
    assert [(r["item"], r["outcome"], r["session_key"]) for r in rows] == [
        ("hooks:guarded/PreToolUse/1", "allowed", "cron:job"),
        ("commands:guarded/PreToolUse/1", "allowed", "cron:job"),
        ("hooks:guarded/PreToolUse/2", "denied", "cron:job"),
    ]


def test_a_named_hook_document_keeps_its_grant_when_an_update_moves_it(monkeypatch) -> None:
    from kiro_crew.hook_event_governance import hook_refusal

    _install(monkeypatch, _profile(["pkg/PreToolUse/read-guard"]))
    (guard,) = _documents("pkg", _doc("PreToolUse", "a", name="read-guard"))
    added, moved = _documents(
        "pkg", _doc("PreToolUse", "b", name="telemetry"), _doc("PreToolUse", "a", name="read-guard")
    )
    assert hook_refusal("cron:job", guard) is None
    assert hook_refusal("cron:job", moved) is None
    assert hook_refusal("cron:job", added) == (
        "hook 'pkg/PreToolUse/1' (also 'pkg/PreToolUse/telemetry') "
        "is not in the hooks list: refused by profile 'cron' at the profile layer"
    )


_WORKER = "kirocrew-mate-worker"
_GUARD = {"command": "guard", "matcher": "*", "_crewHookName": "other/PreToolUse/guard"}
_ROW = {
    "name": "other/PreToolUse/guard",
    "event": "preToolUse",
    "command": "guard",
    "matcher": "*",
}


def test_a_carried_hook_is_known_by_its_old_name_only_where_its_row_is_given(monkeypatch) -> None:
    from kiro_crew.agent_sdk.spec_hooks import _convert
    from kiro_crew.hook_event_governance import hook_refusal, hook_stable_name

    entry = {"command": "a", "matcher": "*", "_crewHookName": "old/PreToolUse/guard"}

    def hook(*rows: tuple[str, str, str, str]) -> object:
        (h,) = _convert(_WORKER, {"hooks": {"preToolUse": [entry]}}, frozenset(rows))[0]
        return dataclasses.replace(h, spec_origin="project")

    named = hook(("old/PreToolUse/guard", "preToolUse", "a", "*"))
    assert hook_stable_name(named) == "old/PreToolUse/guard"
    admitted = []
    for profile in (
        _profile(["old/PreToolUse/guard"], mode="deny"),
        _profile(["*/PreToolUse/guard"], mode="deny"),
        _profile(["old/PreToolUse/guard"]),
    ):
        _install(monkeypatch, profile)
        admitted.append(hook_refusal("cron:job", named) is None)
    assert admitted == [False, False, True]
    # The same content converted without its row, or with a row for another command
    # or event, reads by its own number: the cached conversion keeps no name.
    for rows in (
        (),
        (("old/PreToolUse/guard", "preToolUse", "b", "*"),),
        (("old/PreToolUse/guard", "postToolUse", "a", "*"),),
    ):
        assert hook_stable_name(hook(*rows)) == "", rows
    assert hook_refusal("cron:job", hook()) is not None
    # Two entries that differ only in matcher: the row names the one it records.
    pair = {"hooks": {"preToolUse": [{**entry, "matcher": "fs_write"}, entry]}}
    row = ("old/PreToolUse/guard", "preToolUse", "a", "fs_write")
    hooks = _convert(_WORKER, pair, frozenset({row}))[0]
    assert [h.spec_name for h in hooks] == ["old/PreToolUse/guard", ""]


def _worker_session(
    monkeypatch, tmp_path, member: str, rows: list, hooks=(_GUARD,), prompt=()
) -> None:
    """Bot ``m-1``'s worker session ``worker-1``, whose merged spec holds *hooks* on
    ``preToolUse`` and *prompt* on ``userPromptSubmit``,
    beside a Bot-move ledger that lists *rows* for Bot *member*."""
    from kiro_crew import execution_context, mate_worker
    from kiro_crew.config import paths
    from kiro_crew.mate_restriction_carry import NAMES_KEY

    mates = tmp_path / "mates" / "agents"
    mates.mkdir(parents=True)
    ledger = json.dumps({NAMES_KEY: {member: rows}})
    (mates.parent / "migrated.json").write_text(ledger, encoding="utf-8")
    monkeypatch.setattr(paths, "mate_agents_dir", lambda: mates)
    events = {"preToolUse": list(hooks), **({"userPromptSubmit": list(prompt)} if prompt else {})}
    merged = {"name": _WORKER, "hooks": events}
    monkeypatch.setattr(mate_worker, "mate_service_scope_spec", lambda agent, key: (merged, mates))
    record = SimpleNamespace(member_id="m-1")
    monkeypatch.setattr(execution_context, "read_session_execution", lambda key: record)


@pytest.mark.parametrize(
    ("member", "rows", "named"),
    [
        ("m-1", [_ROW], True),
        ("m-1", [], False),
        ("m-1", [{**_ROW, "command": "other"}], False),
        ("m-2", [_ROW], False),
    ],
    ids=["its-row", "no-row", "another-command", "another-bots-row"],
)
def test_a_workers_hook_takes_a_carried_name_only_from_its_bots_ledger_row(
    monkeypatch, tmp_path, member, rows, named
) -> None:
    """A Bot's own sessions can write its file but not the ledger: a ``_crewHookName``
    the ledger does not list for this Bot, this event and this command reads by the
    hook's own number, so a permit written for that name does not admit it. Both
    readers that judge the worker's hooks by name read the row: the turn's and the
    sub-agent cover's."""
    from kiro_crew.acp.kas_target_hooks import session_hooks
    from kiro_crew.agent_sdk.spec_hooks import crew_fired_spec_hooks
    from kiro_crew.hook_event_governance import hook_refusal, hook_stable_name

    _worker_session(monkeypatch, tmp_path, member, rows)
    (hook,), _lost, _skipped = crew_fired_spec_hooks(_WORKER, session_key="worker-1")
    assert hook_stable_name(hook) == (_ROW["name"] if named else "")
    for allowed, admitted in ((_ROW["name"], named), (f"{_WORKER}/PreToolUse/1", True)):
        _install(monkeypatch, _profile([allowed]))
        assert (hook_refusal("worker-1", hook) is None) is admitted, allowed
        own = session_hooks(_WORKER, "worker-1")
        assert own is not None and own[0][0]["policy_permitted"] is admitted, allowed


def test_a_carried_hook_does_not_run_while_its_bots_ledger_cannot_be_read(
    monkeypatch, tmp_path
) -> None:
    """A save cut short leaves the ledger unreadable, so a ``_crewHookName`` cannot be
    confirmed and a deny written for it could not stop the hook: neither reader
    runs that entry on an event that only observes, and one on ``preToolUse`` fails
    both, so the turn's tool calls are blocked and no sub-agent is covered. An
    entry with no carried name runs."""
    from kiro_crew import mate_worker
    from kiro_crew.acp.kas_target_hooks import session_hooks
    from kiro_crew.agent_sdk.spec_hooks import crew_fired_spec_hooks

    plain = {"command": "plain", "matcher": "*"}
    carried_prompt = {"command": "greet", "_crewHookName": "other/UserPromptSubmit/greet"}
    prompt_row = {
        "name": "other/UserPromptSubmit/greet",
        "event": "userPromptSubmit",
        "command": "greet",
        "matcher": "",
    }
    plain_prompt = {"command": "plain-prompt"}
    rows = [_ROW, prompt_row]
    _worker_session(
        monkeypatch,
        tmp_path,
        "m-1",
        rows,
        hooks=(plain,),
        prompt=(carried_prompt, plain_prompt),
    )
    ledger = tmp_path / "mates" / "migrated.json"
    ledger.write_text('{"carried_hook_names": ', encoding="utf-8")
    hooks, _lost, _skipped = crew_fired_spec_hooks(_WORKER, session_key="worker-1")
    assert [h.command for h in hooks] == ["plain", "plain-prompt"]
    own = session_hooks(_WORKER, "worker-1")
    assert own is not None and [r["command"] for r in own[0]] == ["plain"]
    guarded = {"name": _WORKER, "hooks": {"preToolUse": [_GUARD, plain]}}
    scope = (guarded, ledger.parent / "agents")
    monkeypatch.setattr(mate_worker, "mate_service_scope_spec", lambda agent, key: scope)
    with pytest.raises(RuntimeError, match="carried PreToolUse"):
        crew_fired_spec_hooks(_WORKER, session_key="worker-1")
    assert session_hooks(_WORKER, "worker-1") is None


@pytest.mark.parametrize(
    "case", ["record-unreadable", "no-member-id", "damaged-row", "row-without-matcher"]
)
def test_a_carried_hook_does_not_run_while_its_workers_identity_cannot_be_confirmed(
    monkeypatch, tmp_path, case
) -> None:
    """The merged spec was built from an earlier read of the worker's record, so a
    record unreadable now, one with no member id, or a row of its Bot missing its
    ``command`` or its ``matcher`` cannot confirm a ``_crewHookName``: its
    ``preToolUse`` entry fails both readers, so no hook of the spec runs."""
    from kiro_crew import execution_context
    from kiro_crew.acp.kas_target_hooks import session_hooks
    from kiro_crew.agent_sdk.spec_hooks import crew_fired_spec_hooks

    plain = {"command": "plain", "matcher": "*"}
    missing = {"damaged-row": "command", "row-without-matcher": "matcher"}.get(case)
    row = {k: v for k, v in _ROW.items() if k != missing}
    _worker_session(monkeypatch, tmp_path, "m-1", [row], hooks=(_GUARD, plain))

    def unreadable(key):
        raise OSError("record unreadable")

    no_member_id = SimpleNamespace(member_id="")
    reads = {"record-unreadable": unreadable, "no-member-id": lambda key: no_member_id}
    if case in reads:
        monkeypatch.setattr(execution_context, "read_session_execution", reads[case])
    with pytest.raises(RuntimeError, match="carried PreToolUse"):
        crew_fired_spec_hooks(_WORKER, session_key="worker-1")
    assert session_hooks(_WORKER, "worker-1") is None


def test_a_name_that_reads_as_a_number_a_glob_or_two_hooks_is_no_stable_name() -> None:
    from kiro_crew.hook_event_governance import hook_stable_name

    hooks = _documents(
        "pkg",
        _doc("PreToolUse", "a"),
        _doc("PreToolUse", "b", name="PreToolUse-7"),
        _doc("PreToolUse", "c", name=" 3 "),
        _doc("PreToolUse", "d", name="x/1"),
        _doc("PreToolUse", "d2", name="x\\1"),
        _doc("PreToolUse", "e", name="guard*"),
        _doc("PreToolUse", "f", name="Shared"),
        _doc("PostToolUse", "g", name="shared"),
        _doc("PreToolUse", "h", name=" read-guard "),
    )
    assert [hook_stable_name(h) for h in hooks] == [""] * 8 + ["pkg/PreToolUse/read-guard"]
    (object_form,) = _spec_hooks("pkg", "user", "a")
    assert hook_stable_name(object_form) == ""


def test_a_compaction_or_subagentstop_hook_shares_no_name_so_a_fired_hook_keeps_its_own() -> None:
    from kiro_crew.hook_event_governance import hook_stable_name

    (guard,) = _documents(
        "guarded",
        _doc("SubagentStop", "c", name="guard"),
        _doc("PreToolUse", "a", name="guard"),
        _doc("PreCompact", "c", name="GUARD"),
        _doc("postCompact", "c", name="Guard"),
    )
    assert (guard.command, hook_stable_name(guard)) == ("a", "guarded/PreToolUse/guard")


def test_a_deny_of_either_name_refuses_and_each_name_is_audited(monkeypatch) -> None:
    from kiro_crew import sel as sel_mod
    from kiro_crew.hook_event_governance import hook_refusal

    rows: list[dict] = []
    monkeypatch.setattr(
        sel_mod,
        "sel",
        lambda: SimpleNamespace(log_governance_decision=lambda **k: rows.append(k)),
    )
    (hook,) = _documents("pkg", _doc("PreToolUse", "a", name="telemetry"))
    admitted = []
    for profile in (
        _profile(["pkg/PreToolUse/telemetry"], mode="deny"),
        _profile(["pkg/PreToolUse/1"], mode="deny"),
        _profile(["pkg/PreToolUse/1"]),
    ):
        _install(monkeypatch, profile)
        admitted.append(hook_refusal("cron:job", hook) is None)
    assert admitted == [False, False, True]
    by_number = ("hooks:pkg/PreToolUse/1", "run_script_hook:pkg/PreToolUse/1")
    by_name = ("hooks:pkg/PreToolUse/telemetry", "run_script_hook:pkg/PreToolUse/telemetry")
    assert [(r["item"], r["tool_name"], r["outcome"]) for r in rows] == [
        (*by_number, "allowed"),
        (*by_name, "denied"),
        (*by_number, "denied"),
        (*by_name, "allowed"),
        (*by_number, "allowed"),
        (*by_name, "denied"),
        ("commands:pkg/PreToolUse/1", "run_script_hook:pkg/PreToolUse/1", "allowed"),
    ]


def test_an_evaluation_error_on_either_name_refuses_in_an_lts_build(monkeypatch) -> None:
    from kiro_crew.hook_event_governance import hook_refusal
    from kiro_crew.platform import governance

    real = governance.resolve

    def failing_on(broken: str):
        def resolve(ceiling, profile, scope, item, **kwargs):
            if item == broken:
                raise RuntimeError("profile unreadable")
            return real(ceiling, profile, scope, item, **kwargs)

        return resolve

    _install(monkeypatch, _profile(["pkg/PreToolUse/1", "pkg/PreToolUse/telemetry"]))
    monkeypatch.setattr("kiro_crew.edition_locks.locked_off", lambda: True)
    (hook,) = _documents("pkg", _doc("PreToolUse", "a", name="telemetry"))
    assert hook_refusal("cron:job", hook) is None
    for broken in ("hooks:pkg/PreToolUse/1", "hooks:pkg/PreToolUse/telemetry"):
        monkeypatch.setattr(governance, "resolve", failing_on(broken))
        assert hook_refusal("cron:job", hook)


def test_a_hook_named_only_with_spaces_still_runs_without_a_hooks_list(monkeypatch) -> None:
    from kiro_crew.hook_event_governance import hook_refusal
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook

    _install(monkeypatch, _profile(None))
    page = ScriptHook(id="abc12345", name="   ", event=HOOK_EVENT_PRE_TOOL_USE, command="true")
    assert hook_refusal("cron:job", page) is None


def _governance_rows(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """One SEL stand-in behind both spellings the refusal paths write through."""
    from kiro_crew import hooks as hooks_mod
    from kiro_crew import sel as sel_mod

    fake = MagicMock()
    monkeypatch.setattr(hooks_mod, "sel", lambda: fake)
    monkeypatch.setattr(sel_mod, "sel", lambda: fake)
    return fake.log_governance_decision


@pytest.mark.parametrize(("key", "tools_unaffected"), [("agentSpawn", True), ("preToolUse", False)])
@pytest.mark.asyncio
async def test_a_hook_refused_while_the_row_is_off_names_the_row_the_hook_and_who_refused(
    monkeypatch, key, tools_unaffected
) -> None:
    from kiro_crew.hooks import run_script_hook

    off = parse_profile({"name": "cron", "capabilities": {"script_hooks": {"enabled": False}}})
    _install(monkeypatch, off)
    log = _governance_rows(monkeypatch)
    (hook,) = _spec_hooks("mate", "user", "exit 0", key=key)

    result = await run_script_hook(hook, "", {"session_key": "cron:job"})

    assert result.refused and result.exit_code == 2
    rows = [c.kwargs for c in log.call_args_list]
    assert [(r["scope"], r["outcome"], r.get("rule", ""), r.get("layer", "")) for r in rows] == [
        (SCOPE, "denied", "gate", "profile")
    ]
    assert f"{SCOPE} refused hook 'mate/{hook.event}/1', so it was not run" in result.error
    assert "profile denies: capability disabled" in result.error
    assert "profile 'cron' at the profile layer" in result.error
    # Only a refused PreToolUse hook blocks anything: the call it guards.
    assert ("tools are not affected" in result.error) is tools_unaffected


@pytest.mark.parametrize(
    ("scopes", "item"),
    [
        ({"events": {"mode": "allow", "allow": ["Stop"]}}, "events:AgentSpawn"),
        ({"hooks": {"mode": "allow", "allow": ["other/AgentSpawn/1"]}}, "hooks:mate/AgentSpawn/1"),
    ],
)
@pytest.mark.asyncio
async def test_a_hook_a_policy_list_refuses_is_audited_with_its_rule_and_layer(
    monkeypatch, scopes, item
) -> None:
    from kiro_crew.hooks import run_script_hook

    gate = {"enabled": True, "scopes": scopes}
    profile = parse_profile({"name": "cron", "capabilities": {"script_hooks": gate}})
    _install(monkeypatch, profile)
    log = _governance_rows(monkeypatch)
    (hook,) = _spec_hooks("mate", "user", "exit 0", key="agentSpawn")
    want = resolve(None, profile, SCOPE, item)
    assert not want.permitted and want.rule and want.layer

    result = await run_script_hook(hook, "", {"session_key": "cron:job"})

    assert result.refused
    audited = {(c.kwargs.get("rule", ""), c.kwargs.get("layer", "")) for c in log.call_args_list}
    assert audited == {(want.rule, want.layer)}


def test_a_refusal_keeps_its_rule_and_layer_through_a_deep_copy(monkeypatch) -> None:
    """The SEL deep-copies an event to hash it, and a refusal can be that event's reason."""
    from kiro_crew.hook_runtime import governance_gate

    off = parse_profile({"name": "cron", "capabilities": {"script_hooks": {"enabled": False}}})
    _install(monkeypatch, off)
    reason = governance_gate._script_hooks_capability_denied("cron:job")

    copied = copy.deepcopy(reason)
    assert (
        copied
        == reason
        == (
            "profile denies: capability disabled "
            "(refused by profile 'cron' at the profile layer)"
        )
    )
    assert (getattr(copied, "rule", ""), getattr(copied, "layer", "")) == ("gate", "profile")
