"""A native sub-agent target that declares ``preToolUse`` hooks, on KAS.

Kiro Crew fires an agent spec's hooks at its own permission path, for the agent
the session runs. A native sub-agent's request arrives on that session, so the
turn's hooks meet it and the target's own spec hooks do not. A target is
registered all the same when each ``preToolUse`` hook it declares is one the
session agent's spec carries as the same entry, since the turn fires that entry
on the sub-agent's calls; any other target with such a hook stays out of the
batch and is denied to the sub-agent tool.
"""

from __future__ import annotations

import asyncio
import json
import logging
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.kas_permissions import unprompted_capabilities
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.hooks import ScriptHookResult

_RELAY = {"command": "audit-relay"}
_HOOK = {"preToolUse": [_RELAY]}


def _agent(name: str, **extra) -> dict:
    return {"name": name, "prompt": "p", "tools": ["fs_read"], "allowedTools": ["fs_read"], **extra}


def _delegator(*available: str, **extra) -> dict:
    return _agent(
        "delegator",
        tools=["fs_read", "use_subagent"],
        toolsSettings={"subagent": {"availableAgents": list(available)}},
        **extra,
    )


@pytest.fixture
def agents_dir(monkeypatch, tmp_path) -> Path:
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr(spec_hooks, "_user_hooks_dir", lambda: None)
    spec_hooks._cache.clear()
    yield user
    spec_hooks._cache.clear()


def _write(directory: Path, spec: dict) -> None:
    (directory / f"{spec['name']}.json").write_text(json.dumps(spec), encoding="utf-8")


async def _extras():
    return await KasHarness().session_extras("delegator", work_dir=None)


def _ids(extras) -> list[str]:
    return [a["id"] for a in extras.custom_agents]


def _denied_to(extras, name: str) -> list[str]:
    """The agents *name*'s own entry denies to its sub-agent tool one by one, less
    Kiro Crew's own, which every entry is denied."""
    entry = next(a for a in extras.custom_agents if a["id"] == name)
    return sorted(
        other
        for rule in (entry.get("permissions") or {}).get("rules") or []
        if rule.get("capability") == "subagent"
        and rule.get("effect") == "deny"
        and "exclude" not in rule
        for other in rule.get("match") or []
        if not other.startswith("kirocrew")
    )


def _denied(extras) -> list[str]:
    """What the delegator's sub-agent tool is denied one by one."""
    return _denied_to(extras, "delegator")


# ── Which target is registered ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_target_whose_hook_the_session_agent_carries_is_registered(agents_dir):
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "reviewer"]
    assert "reviewer" not in _denied(extras)
    assert not extras.withheld_credentials_notice
    target = extras.custom_agents[1]
    # The hook has no matcher, so no call of the target's is decided without a
    # permission request: its own grant of the read tool asks.
    assert not unprompted_capabilities(target.get("permissions"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parent", "target"),
    [
        pytest.param([{"command": "lint"}, _RELAY, {"command": "log"}], [_RELAY], id="one-of-many"),
        pytest.param([_RELAY, _RELAY], [_RELAY, _RELAY], id="listed-twice-on-both"),
        pytest.param(
            [{"matcher": "fs_read", "command": "a", "timeout_ms": 5000}, _RELAY],
            [{"matcher": "fs_read", "command": "a", "timeout_ms": 5000}, _RELAY],
            id="matcher-and-timeout-alike",
        ),
        # ``cache_ttl_seconds`` is named and not honoured, so it changes no run.
        pytest.param([_RELAY], [{**_RELAY, "cache_ttl_seconds": 60}], id="a-key-no-run-reads"),
    ],
)
async def test_every_hook_of_the_target_meets_an_entry_of_its_own_in_order(
    agents_dir, parent, target
):
    _write(agents_dir, _delegator("reviewer", hooks={"preToolUse": parent}))
    _write(agents_dir, _agent("reviewer", hooks={"preToolUse": target}))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "reviewer"]


#: Why a target is left out, as the projection logs it.
_NOT_FIRED = "delegator's turn is not known to run all of its preToolUse hooks"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("parent", "target", "why"),
    [
        pytest.param(None, _HOOK, _NOT_FIRED, id="the-session-agent-has-no-hook"),
        pytest.param(
            _HOOK, {"preToolUse": [_RELAY, {"command": "extra"}]}, _NOT_FIRED, id="one-extra-hook"
        ),
        pytest.param(
            {"preToolUse": [{**_RELAY, "matcher": "fs_read"}]},
            _HOOK,
            _NOT_FIRED,
            id="a-narrower-matcher-on-the-session-agent",
        ),
        pytest.param(
            _HOOK,
            {"preToolUse": [{**_RELAY, "matcher": "fs_read"}]},
            _NOT_FIRED,
            id="a-wider-matcher-on-the-session-agent",
        ),
        pytest.param(
            {"preToolUse": [{**_RELAY, "matcher": "*"}]},
            _HOOK,
            _NOT_FIRED,
            id="another-spelling-of-every-tool",
        ),
        pytest.param(
            {"preToolUse": [{"command": "audit-relay --dry-run"}]},
            _HOOK,
            _NOT_FIRED,
            id="another-command",
        ),
        pytest.param(
            {"preToolUse": [{**_RELAY, "timeout_ms": 1000}]},
            {"preToolUse": [{**_RELAY, "timeout_ms": 60000}]},
            _NOT_FIRED,
            id="a-shorter-timeout-on-the-session-agent",
        ),
        pytest.param(
            {"preToolUse": [{**_RELAY, "max_output_size": 64}]},
            _HOOK,
            _NOT_FIRED,
            id="another-output-cap",
        ),
        pytest.param(_HOOK, {"preToolUse": [_RELAY, _RELAY]}, _NOT_FIRED, id="listed-twice"),
        pytest.param(
            {"preToolUse": [{"command": "b"}, {"command": "a"}]},
            {"preToolUse": [{"command": "a"}, {"command": "b"}]},
            _NOT_FIRED,
            id="another-order",
        ),
        # A hook on another event keeps no target out, and lets none in either.
        pytest.param(
            None,
            {"preToolUse": [_RELAY], "agentSpawn": [{"command": "hi"}]},
            _NOT_FIRED,
            id="uncovered-beside-an-agent-spawn-hook",
        ),
        pytest.param(
            _HOOK,
            {"preToolUse": [_RELAY, {"command": "extra"}], "stop": [{"command": "bye"}]},
            _NOT_FIRED,
            id="partly-covered-beside-a-stop-hook",
        ),
    ],
)
async def test_any_other_target_with_a_hook_stays_out_and_is_denied(
    agents_dir, caplog, parent, target, why
):
    caplog.set_level(logging.INFO, logger="kiro_crew.acp.kas_subagent_targets")
    _write(agents_dir, _delegator("reviewer", **({"hooks": parent} if parent else {})))
    _write(agents_dir, _agent("reviewer", hooks=target))

    extras = await _extras()

    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)
    assert "reviewer" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is True  # kept in view, never folded
    line = f"'reviewer' of 'delegator' is not registered: {why}"
    records = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.acp.kas_subagent_targets" and line in r.getMessage()
    ]
    assert records
    # gateway.log keeps warnings and up.
    assert all(r.levelno == logging.WARNING for r in records)


def _bundled_audit_hook() -> dict:
    from kiro_crew.shell_audit_record import _bundled_audit_entries

    [(key, index, entry)] = _bundled_audit_entries()
    assert (key, index) == ("postToolUse", 0)
    return entry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("target", "line"),
    [
        pytest.param(
            {"agentSpawn": [{"command": "hi"}, {"command": "hello"}]},
            "ℹ reviewer starts here without its agentSpawn hooks. "
            "To run those hooks, open a chat with reviewer.",
            id="agent-spawn-only",
        ),
        pytest.param(
            {**_HOOK, "agentSpawn": [{"command": "hi"}], "stop": [{"command": "bye"}]},
            "ℹ reviewer starts here without its agentSpawn and stop hooks. "
            "To run those hooks, open a chat with reviewer.",
            id="covered-pre-tool-use-beside-agent-spawn-and-stop",
        ),
        pytest.param(
            {**_HOOK, "postToolUse": "bundled"},
            "",
            id="a-crew-built-file-with-the-bundled-audit-hook",
        ),
    ],
)
async def test_a_hook_that_cannot_refuse_a_call_keeps_no_target_out(agents_dir, target, line):
    """Only a ``preToolUse`` hook can refuse a call, so a hook on another event
    costs the target nothing but that hook, and the session-start line says so."""
    if target.get("postToolUse") == "bundled":
        target = {**target, "postToolUse": [_bundled_audit_hook()]}
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=target))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "reviewer"]
    assert "reviewer" not in _denied(extras)
    assert extras.withheld_credentials_notice == line
    assert extras.notice_names_refusal is False  # an untagged row folds


@pytest.mark.asyncio
@pytest.mark.parametrize("refused_by", ["hooks list", "events list"])
async def test_no_chat_is_offered_for_hooks_the_policy_would_not_run(
    agents_dir, monkeypatch, refused_by
):
    """The line never sends a person to a chat whose hook runner refuses the hook."""
    import kiro_crew.acp.kas_target_hooks as kth
    import kiro_crew.hook_event_governance as heg

    pre = hooks_mod.HOOK_EVENT_PRE_TOOL_USE
    if refused_by == "hooks list":
        real = kth._policy_permitted
        monkeypatch.setattr(
            kth, "_policy_permitted", lambda hook, key: hook.event == pre and real(hook, key)
        )
    else:  # the surface's own events list, asked when no task profile decides the hook
        real_event = heg._event_refusal
        monkeypatch.setattr(
            heg,
            "_event_refusal",
            lambda key, event, *a, **k: event != pre or real_event(key, event, *a, **k),
        )
    _write(agents_dir, _delegator("reviewer"))
    _write(agents_dir, _agent("reviewer", hooks={"agentSpawn": [{"command": "hi"}]}))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "reviewer"]
    assert extras.withheld_credentials_notice == (
        "ℹ reviewer starts here without its agentSpawn hooks."
    )


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_used_gets_one_warning_with_its_cause(
    agents_dir, caplog, monkeypatch
):
    from kiro_crew.acp import kas_agents
    from kiro_crew.acp.harness import kas as kas_harness

    def resolve(_dir, name, *_a, **_k):
        if name == "reviewer":
            raise kas_agents.KasAgentTranslationError("an absolute prompt path")
        return real(_dir, name, *_a, **_k)

    real = kas_harness.resolve_projected_spec
    monkeypatch.setattr(kas_harness, "resolve_projected_spec", resolve)
    caplog.set_level(logging.INFO, logger="kiro_crew.acp.kas_subagent_targets")
    _write(agents_dir, _delegator("reviewer"))
    _write(agents_dir, _agent("reviewer"))

    extras = await _extras()

    assert "reviewer" in _denied(extras)
    warned = [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.acp.kas_subagent_targets" and r.levelno >= logging.WARNING
    ]
    assert [m for m in warned if m.startswith("sub-agent 'reviewer' ")] == [
        "sub-agent 'reviewer' of 'delegator' is not registered: "
        "it could not be set up for this chat (an absolute prompt path)"
    ]


#: Each way a helper is left out, on each mount, with the level main logs it at:
#: no line here may be quieter than main's.
_LEFT_OUT_LEVELS = [
    # (way, the default agent's mount, main's level)
    ("its-hooks", False, logging.INFO),
    ("its-hooks", True, logging.INFO),
    ("an-unusable-file", False, logging.WARNING),
    ("an-unusable-file", True, logging.WARNING),
    ("an-unexpected-error", False, logging.WARNING),
    ("an-unexpected-error", True, logging.WARNING),
]


@pytest.mark.parametrize(
    "way, every_agent, main_level",
    _LEFT_OUT_LEVELS,
    ids=[f"{w}-{'default' if e else 'custom'}" for w, e, _ in _LEFT_OUT_LEVELS],
)
def test_a_left_out_helper_is_logged_no_quieter_than_on_main(
    agents_dir, caplog, monkeypatch, way, every_agent, main_level
):
    from kiro_crew.acp import kas_agents
    from kiro_crew.acp import kas_subagent_targets as kst
    from kiro_crew.acp.harness import kas as kas_harness

    real = kas_harness.resolve_projected_spec
    errors = {
        "an-unusable-file": kas_agents.KasAgentTranslationError("an absolute prompt path"),
        "an-unexpected-error": RuntimeError("boom"),
    }

    def resolve(_dir, name, *_a, **_k):
        if name == "reviewer" and way in errors:
            raise errors[way]
        return real(_dir, name, *_a, **_k)

    monkeypatch.setattr(kas_harness, "resolve_projected_spec", resolve)
    caplog.set_level(logging.INFO, logger="kiro_crew.acp.kas_subagent_targets")
    parent = _delegator("reviewer")
    _write(agents_dir, parent)
    _write(agents_dir, _agent("reviewer", **({"hooks": _HOOK} if way == "its-hooks" else {})))

    kst.project_subagent_targets(
        "delegator",
        parent,
        [{"id": "delegator"}],
        None,
        stub_server_names=frozenset(),
        session_key="s",
        withheld_out={},
        engine_features=frozenset(),
        refused_out=set(),
        every_agent=every_agent,
    )

    lines = [
        r
        for r in caplog.records
        if r.name == "kiro_crew.acp.kas_subagent_targets"
        and r.getMessage().startswith("sub-agent 'reviewer' of 'delegator' is not registered")
    ]
    assert len(lines) == 1, [r.getMessage() for r in lines]
    # A refusal the person listed warns; on the default mount a normal skip stays at
    # main's INFO; a file that could not be used warns on both, as on main.
    loud = main_level == logging.WARNING or not every_agent
    assert lines[0].levelno == (logging.WARNING if loud else logging.INFO)


@pytest.mark.asyncio
@pytest.mark.parametrize("parent", [None, _HOOK], ids=["it-has-no-hook", "it-carries-the-hook"])
async def test_a_session_agent_without_the_sub_agent_tool_is_denied_a_hooked_agent(
    agents_dir, parent
):
    """With no mount nothing is registered, and only a registered target is read
    again at a claim: a listed agent with a hook is denied whatever its parent carries."""
    listed = {"subagent": {"availableAgents": ["reviewer"]}}
    hooks = {"hooks": parent} if parent else {}
    _write(agents_dir, _agent("delegator", toolsSettings=listed, **hooks))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))

    extras = await _extras()

    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)
    # No line names the refusal, so nothing pins the row in view.
    assert extras.notice_names_refusal is False


@pytest.mark.asyncio
async def test_the_targets_left_out_for_their_hooks_share_one_line(agents_dir):
    spawn = {"agentSpawn": [{"command": "x"}]}
    _write(agents_dir, _delegator("auditor", "greeter", "reviewer", "tester", "helper"))
    for name in ("reviewer", "tester"):
        _write(agents_dir, _agent(name, hooks=_HOOK))
    for name in ("auditor", "greeter"):
        _write(agents_dir, _agent(name, hooks=spawn))
    _write(agents_dir, _agent("helper"))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "auditor", "greeter", "helper"]
    notice = extras.withheld_credentials_notice
    lines = notice.split("\n\n")
    # The two left out share a line; the two that start without a hook share another.
    names = ("reviewer", "tester", "auditor", "greeter")
    assert [[n for n in names if n in line] for line in lines] == [
        ["reviewer", "tester"],
        ["auditor", "greeter"],
    ]
    assert lines[1] == (
        "ℹ auditor and greeter start here without their agentSpawn hooks. "
        "To run those hooks, open a chat with each."
    )
    assert "helper" not in notice


@pytest.mark.asyncio
async def test_a_name_no_agent_answers_to_is_never_told_to_open_a_chat(agents_dir):
    """A chat can be opened with an agent left out for its hooks, and with no
    agent that was not found: the two are named in lines of their own."""
    from kiro_crew.acp import kas_subagent_targets as targets

    _write(agents_dir, _delegator("reviewer", "ghost", "phantom-*", "guarded"))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    limits = {"toolsSettings": {"shell": {"denyByDefault": True, "allowedCommands": ["ls"]}}}
    _write(agents_dir, _agent("guarded", tools=["execute_bash"], **limits))

    extras = await _extras()

    lines = extras.withheld_credentials_notice.split("\n\n")
    named = {
        name: [line for line in lines if name in line]
        for name in ("reviewer", "ghost", "phantom-*", "guarded")
    }
    assert [len(found) for found in named.values()] == [1, 1, 1, 1]
    assert named["ghost"] == named["phantom-*"]
    assert len({named["reviewer"][0], named["ghost"][0], named["guarded"][0]}) == 3
    why = targets._OWN_HOOKS_WHY.format(its="its")
    hooks_line = targets._HOOKS_NOTICE.format(names="reviewer", why=why, one="reviewer")
    assert named["reviewer"] == [hooks_line]
    # The step the hooks line gives is in no other line.
    step = hooks_line.split(". ", 1)[1].replace("reviewer", "{}")
    for name in ("ghost", "phantom-*", "guarded"):
        assert step.format(name) not in named[name][0]
        assert step.format("each") not in named[name][0]


@pytest.mark.asyncio
async def test_a_target_left_out_for_its_hooks_is_denied_to_the_registered_targets(agents_dir):
    """A registered target could name it in its own list, and its turn fires that
    agent's hooks no more than the session agent's turn does."""
    _write(agents_dir, _delegator("reviewer", "helper"))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    _write(agents_dir, _hands_back("helper"))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "helper"]
    assert "reviewer" in _denied(extras)
    assert _denied_to(extras, "helper") == ["reviewer"]


@pytest.mark.asyncio
async def test_a_hooked_target_left_out_for_another_reason_is_denied_as_not_registered(
    agents_dir, monkeypatch
):
    """Its hooks are covered, so the registered target's security event says it is
    not registered, not that a mode switch would skip its hooks."""
    from kiro_crew.acp import kas_subagent_targets as targets

    events: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **kw: events.append(kw))
    monkeypatch.setattr(targets, "sel", lambda: log)
    _write(agents_dir, _delegator("reviewer", "helper", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    _write(agents_dir, _hands_back("helper", hooks=_HOOK))
    real = targets._project_target

    def project(name, *a, **k):
        out = real(name, *a, **k)
        return targets._GATE_ONLY if name == "reviewer" else out

    monkeypatch.setattr(targets, "_project_target", project)

    extras = await _extras()

    assert _ids(extras) == ["delegator", "helper"]
    assert _denied_to(extras, "helper") == ["reviewer"]
    helper = [
        e
        for e in events
        if e["operation"] == "kas_subagent_target_denied" and "for agent helper" in e["resources"]
    ]
    assert [e["metadata"]["reasons"] for e in helper] == [
        {"reviewer": "it has preToolUse hooks and is not registered in this chat"}
    ]


@pytest.mark.asyncio
async def test_a_parent_whose_hooks_cannot_be_read_is_denied_as_not_known_to_run(
    agents_dir, monkeypatch
):
    """Nothing about the delegator's hooks was read, so the registered target's
    security event says they are not known to run, not that they would not."""
    from kiro_crew.acp import kas_subagent_targets as targets

    events: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **kw: events.append(kw))
    monkeypatch.setattr(targets, "sel", lambda: log)
    monkeypatch.setattr(targets, "session_hooks", lambda *_a, **_k: None)
    _write(agents_dir, _delegator("helper"))
    _write(agents_dir, _hands_back("helper"))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "helper"]
    assert _denied_to(extras, "helper") == ["delegator"]
    helper = [
        e
        for e in events
        if e["operation"] == "kas_subagent_target_denied" and "for agent helper" in e["resources"]
    ]
    assert [e["metadata"]["reasons"] for e in helper] == [
        {
            "delegator": "its turn after a mode switch is not known to run all of this "
            "agent's preToolUse hooks"
        }
    ]


def test_the_same_entry_from_another_kind_of_folder_is_another_hook(agents_dir, tmp_path):
    """The hook runner vets a hook by where its spec came from."""
    from kiro_crew.acp.kas_target_hooks import NOT_FIRED, RUN, declared_hooks, hooks_left_out

    spec = _agent("reviewer", hooks=_HOOK)
    sealed = declared_hooks("reviewer", spec, folder=agents_dir, session_key="")
    elsewhere = declared_hooks("reviewer", spec, folder=tmp_path / "checkout", session_key="")

    assert hooks_left_out(sealed, sealed[0]) == RUN
    assert hooks_left_out(elsewhere, sealed[0]) == NOT_FIRED


@pytest.mark.asyncio
async def test_a_session_agent_whose_hooks_cannot_be_read_covers_no_target(agents_dir, monkeypatch):
    def unreadable(*_a, **_k):
        raise ValueError("unreadable")

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    monkeypatch.setattr(spec_hooks, "_agent_spec_with_origin", unreadable)

    extras = await _extras()

    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)


# ── Hook names under the policy ──────────────────────────────────────────────


def _hook_policy(monkeypatch, scopes, *, enabled=True):
    from dataclasses import replace

    from kiro_crew.platform import context, governance, governance_profiles

    original = context.current_context()
    gate = governance.CapabilityGate.from_dict(
        {"enabled": enabled, "scopes": scopes},
        default_enabled=True,
    )
    ceiling = governance.GovernanceCeiling(
        version=1,
        boot=governance.BootControls(),
        controls={"capabilities.script_hooks": gate},
    )
    monkeypatch.setattr(context, "current_context", lambda: replace(original, governance=ceiling))
    monkeypatch.setattr(governance_profiles, "resolve_active_scope", lambda *_a, **_kw: None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rules",
    [
        {"mode": "allow", "allow": ["delegator/PreToolUse/1"]},
        {"mode": "deny", "deny": ["reviewer/PreToolUse/1"]},
    ],
    ids=["allow-session-only", "deny-target"],
)
async def test_a_hook_refused_under_the_targets_name_leaves_it_out(agents_dir, monkeypatch, rules):
    from dataclasses import replace

    from kiro_crew.hook_event_governance import hook_refusal

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    target = _agent("reviewer", hooks=_HOOK)
    _write(agents_dir, target)
    _hook_policy(monkeypatch, {"hooks": rules})
    # The same hook runner objects, including their origin, get different answers.
    for name, refused in (("delegator", False), ("reviewer", True)):
        hook = spec_hooks.spec_script_hooks(name, target)[0]
        hook = replace(hook, spec_origin=spec_hooks._user_dir_origin(agents_dir))
        assert bool(hook_refusal("", hook)) is refused

    extras = await _extras()

    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)


@pytest.mark.asyncio
async def test_a_target_the_hook_policy_refuses_is_logged_for_that_reason(
    agents_dir, monkeypatch, caplog
):
    """The delegator's file carries the hook, so the log and the security event
    name the policy, not the delegator's turn."""
    from kiro_crew.acp import kas_subagent_targets as targets

    events: list[dict] = []
    log = SimpleNamespace(log_api_access=lambda **kw: events.append(kw))
    monkeypatch.setattr(targets, "sel", lambda: log)
    caplog.set_level(logging.INFO, logger=targets.__name__)
    _write(agents_dir, _delegator("reviewer", "helper", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("helper"))
    _hook_policy(monkeypatch, {"hooks": {"mode": "deny", "deny": ["reviewer/PreToolUse/1"]}})

    extras = await _extras()

    assert _ids(extras) == ["delegator", "helper"]
    # Denied as before, to the delegator and to the target it registers.
    assert "reviewer" in _denied(extras)
    assert "reviewer" in _denied_to(extras, "helper")
    assert (
        "ℹ reviewer can't be used from this chat: the hook policy did not allow one of its "
        "preToolUse hooks, or whether one may run could not be checked."
    ) in extras.withheld_credentials_notice
    # Its own chat may refuse the hook too, so none is offered.
    assert "Open a new chat session with reviewer" not in extras.withheld_credentials_notice
    why = (
        "the hook policy did not allow one of its preToolUse hooks, or whether one may run "
        "could not be checked"
    )
    assert f"'reviewer' of 'delegator' is not registered: {why}" in caplog.text
    assert "delegator's turn is not known to run" not in caplog.text
    reasons = [e["metadata"]["reasons"] for e in events if e.get("metadata")]
    assert any(r.get("reviewer", "").startswith(why) for r in reasons), reasons


@pytest.mark.asyncio
async def test_a_targets_carried_name_permits_nothing_outside_a_bots_worker(
    agents_dir, monkeypatch, tmp_path
):
    """Only a Bot's worker reads the Bot-move ledger's names, so a user-level or a
    folder target holding ``_crewHookName`` is judged by its hook's own number: a
    permit of the name it holds leaves it out, as one for its number lets it in."""
    from kiro_crew.acp.kas_target_hooks import declared_hooks

    borrowed = "crew-zxc/PreToolUse/guard"
    target = _agent("reviewer", hooks={"preToolUse": [{**_RELAY, "_crewHookName": borrowed}]})
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, target)
    folder = tmp_path / "checkout" / ".kiro" / "agents"
    for allowed, permitted in ((borrowed, False), ("reviewer/PreToolUse/1", True)):
        _hook_policy(monkeypatch, {"hooks": {"mode": "allow", "allow": ["delegator/*", allowed]}})
        for where in (agents_dir, folder):
            (record,), *_others = declared_hooks("reviewer", target, folder=where, session_key="")
            assert record["policy_permitted"] is permitted, (allowed, where)

    _hook_policy(monkeypatch, {"hooks": {"mode": "allow", "allow": ["delegator/*", borrowed]}})
    extras = await _extras()

    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)


@pytest.mark.asyncio
async def test_a_policy_refusing_a_live_targets_hook_makes_it_stale(
    agents_dir, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger="kiro_crew.acp.kas_target_hooks")
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    live = _live(await _extras())
    assert await _stale(live) is False

    _hook_policy(monkeypatch, {"hooks": {"mode": "allow", "allow": ["delegator/PreToolUse/1"]}})

    assert await _stale(live) is True
    # The log names no identity: the check does not say whose copy was refused.
    assert (
        "sub-agent 'reviewer' declares a preToolUse hook the hook policy did not allow, "
        "or whether it may run could not be checked; re-projecting the session"
    ) in caplog.text
    extras = await _extras()
    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)
    assert await _stale(_live(extras)) is False


@pytest.mark.asyncio
async def test_no_hooks_list_keeps_coverage_without_hook_audits(agents_dir, monkeypatch):
    from kiro_crew.platform import governance_profiles

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    _hook_policy(monkeypatch, {"events": {"mode": "allow", "allow": ["PreToolUse"]}})
    real = governance_profiles.vet_and_audit
    asked = []

    def audit(scope, item, **kwargs):
        if scope == "capabilities.script_hooks" and item.startswith("hooks:"):
            asked.append(item)
        return real(scope, item, **kwargs)

    monkeypatch.setattr(governance_profiles, "vet_and_audit", audit)

    extras = await _extras()
    assert _ids(extras) == ["delegator", "reviewer"]
    assert "reviewer" not in _denied(extras)
    live = _live(extras)
    assert await _stale(live) is False
    assert await _stale(live) is False
    assert asked == []


@pytest.mark.asyncio
async def test_a_policy_permitting_both_hook_names_registers_the_target(agents_dir, monkeypatch):
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    _hook_policy(monkeypatch, {"hooks": {"mode": "allow", "allow": ["*/PreToolUse/1"]}})

    extras = await _extras()

    assert _ids(extras) == ["delegator", "reviewer"]
    assert "reviewer" not in _denied(extras)
    assert await _stale(_live(extras)) is False


@pytest.mark.asyncio
async def test_a_disabled_hook_capability_without_a_hooks_list_keeps_the_target_out(
    agents_dir, monkeypatch
):
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    _hook_policy(monkeypatch, {}, enabled=False)

    extras = await _extras()

    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["delegator", "reviewer"])
async def test_a_mode_switch_denies_an_agent_if_either_hooks_own_name_is_refused(
    agents_dir, monkeypatch, refused
):
    from kiro_crew.acp.kas_subagent_targets import _deny_unfired
    from kiro_crew.acp.kas_target_hooks import declared_hooks

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    target = _hands_back("reviewer", hooks=_HOOK)
    _write(agents_dir, target)
    extras = await _extras()
    assert _denied_to(extras, "reviewer") == []
    _hook_policy(monkeypatch, {"hooks": {"mode": "deny", "deny": [f"{refused}/PreToolUse/1"]}})
    own = declared_hooks("reviewer", target, folder=agents_dir, session_key="")

    switched = _deny_unfired("delegator", extras.custom_agents[1:], {"reviewer": own}, [], "")

    assert _denied_to(SimpleNamespace(custom_agents=switched), "reviewer") == ["delegator"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rules", "registered"),
    [
        ({"mode": "deny", "deny": ["reviewer/PreToolUse/1"]}, False),
        ({"mode": "deny", "deny": ["reviewer/PreToolUse/read-guard"]}, False),
        ({"mode": "allow", "allow": ["delegator/*", "reviewer/PreToolUse/read-guard"]}, True),
    ],
    ids=["number-refused", "stable-refused", "stable-alone-permitted"],
)
async def test_the_targets_stable_name_meets_the_same_policy_decision(
    agents_dir, monkeypatch, rules, registered
):
    hooks = [
        {"name": "read-guard", "trigger": "PreToolUse", "action": {"type": "command", **_RELAY}}
    ]
    _write(agents_dir, _delegator("reviewer", hooks=hooks))
    _write(agents_dir, _agent("reviewer", hooks=hooks))
    _hook_policy(monkeypatch, {"hooks": rules})

    extras = await _extras()

    assert ("reviewer" in _ids(extras)) is registered
    assert ("reviewer" in _denied(extras)) is not registered


@pytest.mark.asyncio
@pytest.mark.parametrize("composition_error", [False, True], ids=["evaluation", "composition"])
async def test_a_hook_policy_that_cannot_be_evaluated_covers_nothing(
    agents_dir, monkeypatch, composition_error
):
    from kiro_crew.hook_event_governance import hook_refusal_without_audit
    from kiro_crew.platform import governance
    from kiro_crew.platform.context import PlatformCompositionError

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    live = _live(await _extras())
    _hook_policy(monkeypatch, {"hooks": {"mode": "allow", "allow": ["*"]}})
    real = governance.resolve

    error = PlatformCompositionError if composition_error else ValueError

    def resolve(ceiling, profile, scope, item, **kwargs):
        if scope == "capabilities.script_hooks" and item.startswith("hooks:"):
            raise error("hook policy unavailable")
        return real(ceiling, profile, scope, item, **kwargs)

    monkeypatch.setattr(governance, "resolve", resolve)
    hook = spec_hooks.spec_script_hooks("reviewer", _agent("reviewer", hooks=_HOOK))[0]
    if composition_error:
        with pytest.raises(PlatformCompositionError):
            hook_refusal_without_audit("", hook)
    else:
        assert hook_refusal_without_audit("", hook)

    assert await _stale(live) is True
    extras = await _extras()
    assert _ids(extras) == ["delegator"]
    assert "reviewer" in _denied(extras)


# ── The hook meets the sub-agent's call ───────────────────────────────────────


class _ChildCallProvider:
    """A KAS session running ``delegator`` whose native sub-agent asks to run a command."""

    capabilities = capabilities_for(ACP_BACKEND_KAS)
    session_id = "acp-1"
    kas_projected_agent = "delegator"

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.rejected: list = []
        self.approved: list = []

    async def stream(self, message):
        from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent

        yield LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            request_id="r1",
            tool_call_id="child-tc",
            title="Run rm -rf build",
            tool_kind="execute",
            is_shell=True,
            shell_classified=True,
            tool_input=json.dumps({"command": "rm -rf build"}),
            harness_tool_id="run_command",
            native_child_call=True,
            requesting_subagent="reviewer",
        )
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def reject_tool(self, request_id):
        self.rejected.append(request_id)

    async def approve_tool(self, request_id, *, always: bool = False):
        self.approved.append(request_id)
        return True

    def context_usage_pct(self):
        return 0.0


@pytest.mark.asyncio
async def test_the_shared_hook_stops_a_registered_targets_call(
    agents_dir, tmp_path, monkeypatch, capsys
):
    """The target registers on the session agent's hook, and that hook then gets the
    sub-agent's own tool name and input; its exit 2 refuses the call."""
    import kiro_crew.cli_chat as cli_chat
    from kiro_crew.hooks import HookManager, HooksConfig

    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", lambda *_a, **_k: None)
    monkeypatch.setattr(
        cli_chat, "sel", lambda: types.SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )

    async def run(hook, context="", hook_event=None, **_kw):
        seen.append((hook.command, dict(hook_event or {})))
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            exit_code=2,
            stderr="not allowed",
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", run)
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    assert _ids(await _extras()) == ["delegator", "reviewer"]
    provider = _ChildCallProvider(str(tmp_path))
    gate = cli_chat._ToolGate(
        hooks=HookManager(HooksConfig.from_dict({})), agent="delegator", kiro_agent="delegator"
    )

    await asyncio.wait_for(
        cli_chat._send_and_print(provider, "go", interactive=False, gate=gate, new_session=False),
        timeout=60.0,
    )

    assert [command for command, _ in seen] == ["audit-relay"]
    assert seen[0][1]["tool_name"] == "shell"
    assert seen[0][1]["tool_input"] == {"command": "rm -rf build"}
    assert (provider.rejected, provider.approved) == (["r1"], [])
    assert "Blocked by the agent's PreToolUse hooks" in capsys.readouterr().err


# ── A live session whose hooks changed ────────────────────────────────────────


def _live(extras, *, agent="delegator", shipped_helper_parent=""):
    """A live KAS session that registered *extras*' batch for *agent*."""
    handle = SimpleNamespace()
    KasHarness().record_session_projection(
        handle, extras.custom_agents, agent, shipped_helper_parent
    )
    return SimpleNamespace(
        _handle=handle,
        capabilities=capabilities_for(ACP_BACKEND_KAS),
        kas_auto_approved_capabilities=handle.kas_auto_approved,
        kas_registered_agents=handle.kas_registered_agents,
        kas_projected_agent=handle.kas_projected_agent,
        kas_folder_hooks_projected=handle.kas_folder_hooks_projected,
    )


async def _stale(live) -> bool:
    spec_hooks._cache.clear()
    return await spec_hooks.hook_projection_stale(live, "delegator")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "now",
    [
        pytest.param(None, id="the-hook-is-gone"),
        pytest.param({"preToolUse": [{**_RELAY, "timeout_ms": 1000}]}, id="its-timeout-changed"),
        pytest.param({"preToolUse": [{**_RELAY, "matcher": "fs_read"}]}, id="its-matcher-narrowed"),
    ],
)
async def test_the_session_agent_losing_the_hook_makes_the_session_stale(agents_dir, caplog, now):
    caplog.set_level(logging.INFO, logger="kiro_crew.acp.kas_target_hooks")
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    extras = await _extras()
    assert _ids(extras) == ["delegator", "reviewer"]
    live = _live(extras)
    assert await _stale(live) is False

    _write(agents_dir, _delegator("reviewer", **({"hooks": now} if now else {})))

    assert await _stale(live) is True
    assert (
        "sub-agent 'reviewer' declares a preToolUse hook the turn of 'delegator' is not "
        "known to run; re-projecting the session"
    ) in caplog.text
    # The re-projection leaves the target out, so the fresh batch is not stale again.
    again = await _extras()
    assert _ids(again) == ["delegator"]
    assert await _stale(_live(again)) is False


@pytest.mark.asyncio
async def test_a_persons_agent_of_the_helpers_name_is_read_like_any_target(agents_dir):
    """Only the helper the registration built is skipped; an agent file of that
    name the session agent may hand work to is a target like ``reviewer``."""
    from kiro_crew.acp.kas_engine_subagent_target import KAS_HELPER_AGENT

    _write(agents_dir, _delegator(KAS_HELPER_AGENT, hooks=_HOOK))
    _write(agents_dir, _agent(KAS_HELPER_AGENT, hooks=_HOOK))
    extras = await _extras()
    assert _ids(extras) == ["delegator", KAS_HELPER_AGENT]
    live = _live(extras)
    assert await _stale(live) is False

    _write(agents_dir, _delegator(KAS_HELPER_AGENT))

    assert await _stale(live) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("had", [None, _HOOK], ids=["it-had-none", "it-had-the-shared-one"])
async def test_a_target_gaining_a_hook_makes_the_session_stale(agents_dir, had):
    hooks = {"hooks": had} if had else {}
    _write(agents_dir, _delegator("reviewer", **hooks))
    _write(agents_dir, _agent("reviewer", **hooks))
    extras = await _extras()
    assert _ids(extras) == ["delegator", "reviewer"]
    live = _live(extras)
    assert await _stale(live) is False

    gained = {"preToolUse": [*(had or {}).get("preToolUse", []), {"command": "new-guard"}]}
    _write(agents_dir, _agent("reviewer", hooks=gained))

    assert await _stale(live) is True
    again = await _extras()
    assert _ids(again) == ["delegator"]
    assert await _stale(_live(again)) is False


@pytest.mark.asyncio
async def test_a_target_gaining_the_session_agents_hook_keeps_the_session(agents_dir):
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer"))
    live = _live(await _extras())

    _write(agents_dir, _agent("reviewer", hooks=_HOOK))

    assert await _stale(live) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("left", "stale"), [("gone", False), ("{not json", True)], ids=["deleted", "unreadable"]
)
async def test_a_target_whose_file_went_away_or_broke(agents_dir, left, stale):
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    live = _live(await _extras())

    path = agents_dir / "reviewer.json"
    if left == "gone":
        path.unlink()
    else:
        path.write_text(left, encoding="utf-8")

    assert await _stale(live) is stale


# ── A switch to a registered target ───────────────────────────────────────────


def _hands_back(name: str, **extra) -> dict:
    """A target that mounts the sub-agent tool and lists every other agent."""
    return _agent(
        name,
        tools=["fs_read", "use_subagent"],
        toolsSettings={"subagent": {"availableAgents": ["delegator", "reviewer", "helper"]}},
        **extra,
    )


@pytest.mark.asyncio
async def test_a_target_is_denied_the_agents_whose_hooks_its_own_turn_would_not_fire(agents_dir):
    """After a mode switch the turn fires the hooks of the target it switched to, so
    a target without the hook may hand no work to the agents that declare it."""
    _write(agents_dir, _delegator("reviewer", "helper", hooks=_HOOK))
    _write(agents_dir, _hands_back("reviewer", hooks=_HOOK))
    _write(agents_dir, _hands_back("helper"))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "reviewer", "helper"]
    # The helper carries no hook: neither agent that declares one is in its reach.
    assert _denied_to(extras, "helper") == ["delegator", "reviewer"]
    # The reviewer carries the very hook, so both stay in its reach.
    assert _denied_to(extras, "reviewer") == []
    assert _denied(extras) == []


@pytest.mark.asyncio
async def test_a_hooked_target_left_out_for_another_reason_is_denied_to_the_rest(agents_dir):
    """Only a registered target is read again at a claim, so an agent with a hook
    that is left out for a limit of its own is denied to each registered target."""
    limit = {"shell": {"denyByDefault": True, "allowedCommands": ["ls"]}}
    _write(agents_dir, _delegator("reviewer", "helper", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK, toolsSettings=limit))
    _write(agents_dir, _hands_back("helper"))

    extras = await _extras()

    assert _ids(extras) == ["delegator", "helper"]
    assert "reviewer" in _denied(extras)
    assert _denied_to(extras, "helper") == ["delegator", "reviewer"]


@pytest.mark.asyncio
async def test_a_target_is_denied_its_session_agent_under_the_id_the_engine_holds(agents_dir):
    """A session agent whose name the engine keeps for itself is registered under
    another id (``kas_wire_agent_id``): the deny names that id, and the claim reads
    the deny by it."""
    from kiro_crew.agent_files import kas_wire_agent_id

    listed = {"subagent": {"availableAgents": ["reviewer"]}}
    tools = ["fs_read", "use_subagent"]
    _write(agents_dir, _agent("vibe", tools=tools, toolsSettings=listed, hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", tools=tools))

    extras = await KasHarness().session_extras("vibe", work_dir=None)

    assert _ids(extras) == ["vibe", "reviewer"]
    assert kas_wire_agent_id("vibe") != "vibe"
    assert _denied_to(extras, "reviewer") == [kas_wire_agent_id("vibe")]
    spec_hooks._cache.clear()
    live = _live(extras, agent="vibe")
    assert await spec_hooks.hook_projection_stale(live, "reviewer") is False


@pytest.mark.asyncio
async def test_a_batch_with_no_hook_gains_no_deny(agents_dir):
    _write(agents_dir, _delegator("reviewer", "helper"))
    _write(agents_dir, _hands_back("reviewer"))
    _write(agents_dir, _hands_back("helper"))

    extras = await _extras()

    assert _denied_to(extras, "reviewer") == _denied_to(extras, "helper") == []


@pytest.mark.asyncio
async def test_a_switch_keeps_the_session_while_no_reachable_agent_loses_a_hook(agents_dir):
    """KAS keeps the whole batch across a mode switch, and the turn then fires the
    hooks of the agent it switched to."""
    _write(agents_dir, _delegator("reviewer", "helper", hooks=_HOOK))
    _write(agents_dir, _hands_back("reviewer", hooks=_HOOK))
    _write(agents_dir, _hands_back("helper"))
    extras = await _extras()
    live = _live(extras)

    async def stale_on(agent: str) -> bool:
        spec_hooks._cache.clear()
        return await spec_hooks.hook_projection_stale(live, agent)

    # On the helper, the two agents with the hook are denied to it; on the
    # reviewer, the delegator's hook is one its own turn fires.
    assert await stale_on("helper") is False
    assert await stale_on("reviewer") is False

    # The delegator gains a hook the reviewer's file lacks: the reviewer could
    # still hand it work, and its turn would not fire that hook.
    gained = {"preToolUse": [_RELAY, {"command": "new-guard"}]}
    _write(agents_dir, _delegator("reviewer", "helper", hooks=gained))

    assert await stale_on("helper") is False
    assert await stale_on("reviewer") is True


@pytest.mark.asyncio
async def test_a_mode_the_batch_does_not_carry_is_not_asked(agents_dir):
    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    live = _live(await _extras())

    spec_hooks._cache.clear()
    assert await spec_hooks.hook_projection_stale(live, "vibe") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "recorded", "kept"),
    [
        ("dashboard:t1", False, True),
        ("cron:job-1", True, True),
        ("cron:job-1", False, False),
    ],
    ids=["a-chat", "a-person-kind-cron-batch", "a-scheduled-kind-cron-batch"],
)
async def test_a_target_is_read_again_with_the_folder_hooks_its_batch_kept(
    agents_dir, monkeypatch, key, recorded, kept
):
    """A shared session's provider holds the batch's kind on its handle only."""
    from kiro_crew.acp.harness import kas_spec_projection

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    live = _live(await _extras())
    del live.kas_folder_hooks_projected
    live._session_key = key
    live._handle = SimpleNamespace(kas_folder_hooks_projected=recorded)
    seen: list[bool] = []
    real = kas_spec_projection.resolve_projected_spec

    def resolve(*args, project_hooks=True, **kwargs):
        seen.append(project_hooks)
        return real(*args, project_hooks=project_hooks, **kwargs)

    monkeypatch.setattr(kas_spec_projection, "resolve_projected_spec", resolve)

    assert await _stale(live) is False
    assert seen == [kept]


@pytest.mark.asyncio
async def test_a_check_that_fails_reads_the_session_as_stale(agents_dir, monkeypatch):
    from kiro_crew.acp import kas_target_hooks

    def broken(*_a, **_k):
        raise RuntimeError("the agents folder cannot be listed")

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    live = _live(await _extras())
    monkeypatch.setattr(kas_target_hooks, "_targets_stale", broken)

    assert await _stale(live) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rule", "reachable"),
    [
        # The engine reads ``?`` as itself, so this rule denies no agent here.
        ({"capability": "subagent", "match": ["reviewe?"], "effect": "deny"}, True),
        ({"capability": "subagent", "match": ["review*"], "effect": "deny"}, False),
        ({"capability": "all", "match": ["reviewer"], "effect": "deny"}, False),
        ({"capability": "subagent", "exclude": ["review*"], "effect": "deny"}, True),
        ({"capability": "shell", "match": ["reviewer"], "effect": "deny"}, True),
    ],
    ids=["a-literal-question-mark", "a-star", "every-capability", "excluded", "another-capability"],
)
async def test_an_agent_is_read_again_unless_the_running_agents_rules_deny_it(
    agents_dir, rule, reachable
):
    """A deny rule is read as the engine reads it: an agent it still lets the
    running agent start is checked when it gains a hook."""
    _write(agents_dir, _delegator("reviewer"))
    _write(agents_dir, _agent("reviewer"))
    live = _live(await _extras())
    running = live.kas_registered_agents[0]
    running["permissions"] = {"rules": [rule]}
    assert await _stale(live) is False

    _write(agents_dir, _agent("reviewer", hooks=_HOOK))

    assert await _stale(live) is reachable


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dedicated", [False, True], ids=["a-shared-session", "a-dedicated-provider"]
)
async def test_the_shipped_helper_is_never_read_as_a_target_file(agents_dir, dedicated):
    """The helper's entry is built from the running agent's own; a file of its
    name is no part of the batch."""
    from kiro_crew.acp.kas_engine_subagent_target import KAS_HELPER_AGENT

    _write(agents_dir, _delegator("reviewer"))
    _write(agents_dir, _agent("reviewer"))
    extras = await _extras()
    extras.custom_agents.append({"id": KAS_HELPER_AGENT})
    live = _live(extras, shipped_helper_parent="delegator")
    # As under the default agent's mount: the running entry denies neither.
    live.kas_registered_agents[0]["permissions"] = {"rules": []}
    _write(agents_dir, _agent(KAS_HELPER_AGENT, hooks=_HOOK))
    if dedicated:
        # A dedicated provider holds the session's own provider as its ``_client``.
        fields = {k: v for k, v in vars(live).items() if k != "_handle"}
        live = SimpleNamespace(_client=live, **fields)

    assert await _stale(live) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("project_hooks", [False, True])
async def test_the_parents_cover_reads_checkout_hook_files_only_where_its_turn_does(
    agents_dir, monkeypatch, tmp_path, project_hooks
):
    from kiro_crew.acp import kas_subagent_targets as targets
    from kiro_crew.acp import kas_target_hooks as kth
    from kiro_crew.acp.harness import kas as kas_harness

    _write(agents_dir, _delegator("reviewer", hooks=_HOOK))
    _write(agents_dir, _agent("reviewer", hooks=_HOOK))
    asked: list = []
    for module, name in (
        (targets, "session_cover"),
        (targets, "session_hooks"),
        (kth, "session_cover"),
    ):
        real = getattr(module, name)

        def spy(agent, key, checkout=None, _real=real, _name=name):
            asked.append((_name, checkout))
            return _real(agent, key, checkout)

        monkeypatch.setattr(module, name, spy)
    for module in (targets, kth):
        real = module.declared_hooks

        def read(*a, checkout=None, _real=real, **k):
            asked.append(("declared_hooks", checkout))
            return _real(*a, checkout=checkout, **k)

        monkeypatch.setattr(module, "declared_hooks", read)
    monkeypatch.setattr(kas_harness, "session_projects_folder_hooks", lambda _k: project_hooks)
    monkeypatch.setattr(kth, "_folder_hooks_projected", lambda *_a: project_hooks)
    (work := tmp_path / "repo").mkdir()
    extras = await KasHarness().session_extras("delegator", work_dir=str(work))
    live = _live(extras)
    live.cwd = str(work)
    await _stale(live)
    want = str(work) if project_hooks else None
    assert {n for n, _ in asked} == {"session_cover", "session_hooks", "declared_hooks"}
    assert [c for _, c in asked] == [want] * len(asked) and len(asked) >= 3
