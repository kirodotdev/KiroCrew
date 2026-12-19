"""An agent spec's own ``hooks`` run from Crew's turn loop on KAS, and only there.

KAS takes the agent over a wire schema with no slot for ``hooks``, so the turn loop
fires them through the hook store; kiro-cli runs the field itself, so a kiro-cli
session must not get them from Crew too. ``toolsSettings`` and ``slashCommand``
still reach no KAS session, and the user is told once per session.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.config.paths as paths_mod
import kiro_crew.hooks as hooks_mod
from kiro_crew.acp.kas_permissions import kas_tool_match_names
from kiro_crew.agent_sdk import spec_hooks
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_GOOSE,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_OPENCODE,
    ACP_BACKEND_PI,
)
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard import chat_runner
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_STOP,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookResult,
    ScriptHookStore,
)


@pytest.fixture(autouse=True)
def _fresh_cache():
    spec_hooks._cache.clear()
    yield
    spec_hooks._cache.clear()


def _client(backend: str, cwd: str = "") -> SimpleNamespace:
    return SimpleNamespace(capabilities=capabilities_for(backend), cwd=cwd)


def _write_spec(agents_dir: Path, name: str, **fields) -> None:
    spec = {"name": name, "prompt": "p", **fields}
    (agents_dir / f"{name}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.fixture
def agents_dir(tmp_path, monkeypatch) -> Path:
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: d)
    return d


def _prepare(client, agent, *, is_new=False):
    return asyncio.run(
        chat_runner._prepare_spec_hooks(
            SimpleNamespace(), SimpleNamespace(), client, agent, is_new=is_new
        )
    )


@pytest.fixture
def notices(monkeypatch) -> list:
    seen: list = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: seen.append(text),
    )
    return seen


_OBJECT_HOOKS = {"preToolUse": [{"matcher": "execute_bash", "command": "guard.sh"}]}


def test_membership_is_kas_only():
    assert capabilities_for(ACP_BACKEND_KAS).crew_fires_spec_hooks is True
    assert capabilities_for(ACP_BACKEND_KIRO).crew_fires_spec_hooks is False


def test_a_kiro_cli_session_gets_no_spec_hooks_from_crew(agents_dir, notices):
    _write_spec(agents_dir, "a1", hooks=_OBJECT_HOOKS, toolsSettings={"x": 1})
    assert _prepare(_client(ACP_BACKEND_KIRO), "a1", is_new=True) == ([], False, None)
    assert notices == []


def test_a_kas_session_gets_the_spec_hooks(agents_dir, notices):
    _write_spec(agents_dir, "a1", hooks=_OBJECT_HOOKS)
    hooks, unreadable, _ = _prepare(_client(ACP_BACKEND_KAS), "a1")
    assert unreadable is False
    assert [(h.event, h.matcher, h.command) for h in hooks] == [
        (HOOK_EVENT_PRE_TOOL_USE, "execute_bash", "guard.sh")
    ]


def test_a_kas_session_runs_spec_hooks_in_its_workspace(agents_dir, notices):
    _write_spec(agents_dir, "a1", hooks=_OBJECT_HOOKS)
    assert _prepare(_client(ACP_BACKEND_KAS, "/w"), "a1")[2] == "/w"


def test_an_unreadable_spec_fails_closed(agents_dir, notices):
    (agents_dir / "a1.json").write_text("{not json", encoding="utf-8")
    assert _prepare(_client(ACP_BACKEND_KAS), "a1") == ([], True, None)


def test_tools_settings_notice_fires_once_per_session(agents_dir, notices):
    _write_spec(
        agents_dir,
        "a1",
        hooks=_OBJECT_HOOKS,
        toolsSettings={"grep": {"allowReadOnly": True}},
    )
    _prepare(_client(ACP_BACKEND_KAS), "a1", is_new=True)
    _prepare(_client(ACP_BACKEND_KAS), "a1", is_new=False)
    assert len(notices) == 1
    assert "toolsSettings.grep.allowReadOnly" in notices[0]
    assert "hooks" not in notices[0]


def test_translated_tools_settings_raise_no_notice(agents_dir, notices):
    _write_spec(agents_dir, "a1", toolsSettings={"read": {"deniedPaths": ["~/.ssh"]}})
    _prepare(_client(ACP_BACKEND_KAS), "a1", is_new=True)
    assert notices == []


def test_a_goose_session_still_hears_that_tools_settings_is_lost(agents_dir, notices):
    """Only KAS receives the translation; goose fires spec hooks but gets no rules."""
    _write_spec(agents_dir, "a1", toolsSettings={"read": {"deniedPaths": ["~/.ssh"]}})
    _prepare(_client(ACP_BACKEND_GOOSE), "a1", is_new=True)
    assert len(notices) == 1
    assert "toolsSettings" in notices[0]


_PROMPT_AND_STOP_HOOKS = {
    "stop": [{"command": "done.sh"}],
    "userPromptSubmit": [{"command": "stamp.sh"}],
}
_RUN_NOWHERE = "does not run an agent's hooks"


@pytest.mark.parametrize("backend", [ACP_BACKEND_PI])
def test_a_new_session_where_nothing_runs_spec_hooks_names_their_events(
    backend, agents_dir, notices
):
    _write_spec(agents_dir, "a1", hooks=_PROMPT_AND_STOP_HOOKS)
    assert _prepare(_client(backend), "a1", is_new=True) == ([], False, None)
    assert len(notices) == 1
    assert _RUN_NOWHERE in notices[0]
    assert "a1 has hooks on userPromptSubmit, stop." in notices[0]


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_PI])
def test_the_run_nowhere_notice_needs_a_new_session_and_a_spec_with_hooks(
    backend, agents_dir, notices
):
    _write_spec(agents_dir, "a1", hooks=_PROMPT_AND_STOP_HOOKS)
    _write_spec(agents_dir, "plain")
    _prepare(_client(backend), "a1", is_new=False)
    _prepare(_client(backend), "plain", is_new=True)
    assert notices == []


@pytest.mark.parametrize(
    "backend",
    [ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_GOOSE, ACP_BACKEND_OPENCODE],
)
def test_no_run_nowhere_notice_where_spec_hooks_run_or_nothing_is_ruled(
    backend, agents_dir, notices
):
    _write_spec(agents_dir, "a1", hooks=_PROMPT_AND_STOP_HOOKS)
    _prepare(_client(backend), "a1", is_new=True)
    assert not any(_RUN_NOWHERE in text for text in notices)


@pytest.fixture
def notice_rows(monkeypatch) -> list:
    seen: list = []
    monkeypatch.setattr(
        chat_runner,
        "append_and_surface",
        lambda state, slot, role, text, cls, **kw: seen.append((text, kw.get("meta") or {})),
    )
    return seen


def test_only_the_run_nowhere_notice_carries_the_tag_its_dismiss_link_reads(
    agents_dir, notice_rows
):
    """The dashboard hides the run-nowhere row by its tag, so no other notice has it.

    The tag changes only the row: the turn's hooks are what they were without it.
    """
    from kiro_crew.dashboard.chat_utils import SPEC_HOOKS_NOTICE_KIND
    from kiro_crew.dashboard.chat_utils_injected_rows import SPEC_HOOKS_RUN_NOWHERE_NOTICE

    _write_spec(agents_dir, "a1", hooks=_PROMPT_AND_STOP_HOOKS)
    assert _prepare(_client(ACP_BACKEND_PI), "a1", is_new=True) == ([], False, None)
    assert notice_rows == [
        (
            notice_rows[0][0],
            {"kind": SPEC_HOOKS_NOTICE_KIND, "spec_hooks_notice": SPEC_HOOKS_RUN_NOWHERE_NOTICE},
        )
    ]
    assert _RUN_NOWHERE in notice_rows[0][0]

    # The preToolUse notice on an observer-only backend is a different sentence
    # with the same kind; it keeps its kind and gets no tag.
    notice_rows.clear()
    _write_spec(agents_dir, "a2", hooks=_OBJECT_HOOKS)
    hooks, unreadable, _ = _prepare(_client(ACP_BACKEND_CLAUDE), "a2", is_new=True)
    assert (hooks, unreadable) == ([], False)
    assert [meta for _text, meta in notice_rows] == [{"kind": SPEC_HOOKS_NOTICE_KIND}]


def test_a_run_nowhere_notice_naming_a_pre_tool_use_hook_gets_no_dismiss_tag(
    agents_dir, notice_rows
):
    """A preToolUse hook is there to refuse calls, so its notice is never hidden."""
    from kiro_crew.dashboard.chat_utils import SPEC_HOOKS_NOTICE_KIND

    _write_spec(agents_dir, "a1", hooks={**_PROMPT_AND_STOP_HOOKS, **_OBJECT_HOOKS})
    assert _prepare(_client(ACP_BACKEND_PI), "a1", is_new=True) == ([], False, None)
    assert len(notice_rows) == 1
    text, meta = notice_rows[0]
    assert _RUN_NOWHERE in text and "preToolUse" in text
    assert meta == {"kind": SPEC_HOOKS_NOTICE_KIND}


def test_the_dashboard_matches_the_run_nowhere_tag_byte_for_byte():
    from kiro_crew.dashboard.chat_utils import SPEC_HOOKS_NOTICE_KIND
    from kiro_crew.dashboard.chat_utils_injected_rows import SPEC_HOOKS_RUN_NOWHERE_NOTICE

    source = (
        Path(__file__).resolve().parents[1]
        / "website"
        / "src"
        / "pages"
        / "chat"
        / "SpecHooksNotice.tsx"
    ).read_text(encoding="utf-8")
    assert f"const SPEC_HOOKS_KIND = '{SPEC_HOOKS_NOTICE_KIND}'" in source
    assert f"const RUN_NOWHERE = '{SPEC_HOOKS_RUN_NOWHERE_NOTICE}'" in source
    assert "meta?.spec_hooks_notice === RUN_NOWHERE" in source


def test_the_dashboard_matches_the_project_hook_files_tag_byte_for_byte():
    from kiro_crew.dashboard.chat_utils_injected_rows import (
        SPEC_HOOKS_PROJECT_HOOK_FILES_NOTICE,
        project_hook_files_notice_meta,
    )

    source = (
        Path(__file__).resolve().parents[1]
        / "website"
        / "src"
        / "pages"
        / "chat"
        / "SpecHooksNotice.tsx"
    ).read_text(encoding="utf-8")
    assert f"const PROJECT_HOOK_FILES = '{SPEC_HOOKS_PROJECT_HOOK_FILES_NOTICE}'" in source
    assert "meta?.spec_hooks_notice === PROJECT_HOOK_FILES" in source
    (mark_field,) = set(project_hook_files_notice_meta("/p", ["a.json"])) - {
        "kind",
        "spec_hooks_notice",
    }
    assert f"meta?.{mark_field}" in source


def test_pi_spec_hooks_count_as_run_nowhere_until_crew_fires_them(monkeypatch):
    """pi is handed no spec and Crew does not fire its hooks, so they run nowhere."""
    assert spec_hooks.spec_hooks_run_nowhere(_client(ACP_BACKEND_PI)) is True
    # The ruling follows the Crew-fires set: once pi joins it, the notice goes.
    import kiro_crew.agent_sdk.backends as backends_mod
    from kiro_crew.agent_sdk.backend_mcp_ability import ability_for

    monkeypatch.setattr(
        backends_mod,
        "ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS",
        backends_mod.ACP_BACKENDS_CREW_FIRES_SPEC_HOOKS | {ACP_BACKEND_PI},
    )
    assert "hooks" not in ability_for(ACP_BACKEND_PI).withheld


def test_an_unreadable_spec_renders_no_run_nowhere_notice(agents_dir, notices):
    (agents_dir / "a1.json").write_text("{not json", encoding="utf-8")
    assert _prepare(_client(ACP_BACKEND_PI), "a1", is_new=True) == ([], False, None)
    assert notices == []


def test_disabled_and_confirm_documents_do_not_run():
    docs = [
        {"name": "on", "trigger": "PreToolUse", "action": {"type": "command", "command": "a"}},
        {
            "name": "off",
            "trigger": "PreToolUse",
            "enabled": False,
            "action": {"type": "command", "command": "b"},
        },
        {
            "name": "ask",
            "trigger": "PreToolUse",
            "confirm": True,
            "action": {"type": "command", "command": "c"},
        },
    ]
    hooks = spec_hooks.spec_script_hooks("a1", {"hooks": docs})
    assert [h.command for h in hooks] == ["a"]


def test_every_skipped_spec_hook_is_audited_once(monkeypatch):
    import kiro_crew.agent as agent_mod

    audited: list = []
    monkeypatch.setattr(
        agent_mod, "_sel_hook_rejected", lambda event, value, reason, **_: audited.append(reason)
    )
    docs = [
        {
            "name": "off",
            "trigger": "PreToolUse",
            "enabled": False,
            "action": {"type": "command", "command": "b"},
        },
        {
            "name": "ask",
            "trigger": "PreToolUse",
            "confirm": True,
            "action": {"type": "command", "command": "c"},
        },
        {"name": "agent", "trigger": "PreToolUse", "action": {"type": "agent", "prompt": "p"}},
    ]
    spec = {"hooks": docs}
    assert spec_hooks.spec_script_hooks("a1", spec) == []
    assert spec_hooks.spec_script_hooks("a1", spec) == []
    assert len(audited) == 3
    assert any("confirm" in r for r in audited)


def test_object_form_maps_events_timeout_and_drops_matcher_off_tool_events():
    hooks = spec_hooks.spec_script_hooks(
        "a1",
        {"hooks": {"stop": [{"matcher": "x", "command": "s", "timeout_ms": 2500}]}},
    )
    assert [(h.event, h.matcher, h.timeout) for h in hooks] == [(HOOK_EVENT_STOP, "", 3)]


def test_object_form_carries_max_output_size():
    hooks = spec_hooks.spec_script_hooks(
        "atlas",
        {
            "hooks": {
                "userPromptSubmit": [
                    {
                        "command": "s",
                        "timeout_ms": 10000,
                        "max_output_size": 20000,
                        "cache_ttl_seconds": 1,
                    }
                ]
            }
        },
    )
    assert [(h.event, h.timeout, h.max_output_size) for h in hooks] == [
        (HOOK_EVENT_USER_PROMPT_SUBMIT, 10, 20000)
    ]


@pytest.mark.parametrize(
    "raw, kept",
    [
        (True, 0),
        (-5, 0),
        (0, 0),
        ("100", 0),
        (100.0, 0),
        (None, 0),
        (10**9, hooks_mod._HOOK_STREAM_CAP_BYTES),
    ],
)
def test_an_unusable_max_output_size_leaves_only_the_stream_cap(raw, kept):
    hooks = spec_hooks.spec_script_hooks(
        "a1", {"hooks": {"agentSpawn": [{"command": "s", "max_output_size": raw}]}}
    )
    assert [h.max_output_size for h in hooks] == [kept]


def test_a_hook_document_has_no_output_limit():
    hooks = spec_hooks.spec_script_hooks(
        "a1",
        {
            "hooks": [
                {
                    "trigger": "agentSpawn",
                    "action": {"type": "command", "command": "s"},
                    "max_output_size": 100,
                }
            ]
        },
    )
    assert [h.max_output_size for h in hooks] == [0]


def test_cache_ttl_seconds_is_named_once_as_not_honoured(caplog):
    spec = {
        "hooks": {
            "userPromptSubmit": [{"command": "s", "cache_ttl_seconds": 1}],
            "stop": [{"command": "t", "cache_ttl_seconds": 0}],
        }
    }
    with caplog.at_level("WARNING", logger=spec_hooks.logger.name):
        spec_hooks.spec_script_hooks("atlas", spec)
        spec_hooks.spec_script_hooks("atlas", spec)
    lines = [r.getMessage() for r in caplog.records if "cache_ttl_seconds" in r.getMessage()]
    assert len(lines) == 1
    assert "userPromptSubmit" in lines[0]


def test_an_oversized_or_unsafe_matcher_drops_the_hook_and_retains_nothing():
    long = "a" * 10_000
    hooks = spec_hooks.spec_script_hooks(
        "a1",
        {
            "hooks": {
                "preToolUse": [
                    {"matcher": long, "command": "x"},
                    {"matcher": "sh;rm", "command": "y"},
                    {"matcher": "exec*", "command": "z"},
                ]
            }
        },
    )
    assert [(h.command, h.matcher) for h in hooks] == [("z", "exec*")]


def test_an_object_form_command_past_4096_characters_still_runs():
    # kiro-cli runs an object-form hook of this length, so KAS must too.
    command = "echo " + "x" * 6000
    hooks = spec_hooks.spec_script_hooks("a1", {"hooks": {"agentSpawn": [{"command": command}]}})
    assert [h.command for h in hooks] == [command]


def test_the_command_bound_is_the_shell_gate_scan_ceiling():
    from kiro_crew.security.paths import MAX_SCANNABLE_COMMAND_CHARS

    assert spec_hooks._MAX_COMMAND_LEN == MAX_SCANNABLE_COMMAND_CHARS


def test_the_windows_command_limit_is_cmd_exes_line_less_its_wrapper(monkeypatch):
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert spec_hooks._windows_command_limit() is None
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setenv("ComSpec", r"C:\Windows\system32\cmd.exe")
    assert spec_hooks._windows_command_limit() == 8191 - len(r'C:\Windows\system32\cmd.exe /c ""')
    monkeypatch.delenv("ComSpec")
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    assert spec_hooks._windows_command_limit() == 8158


def test_a_command_past_the_bound_is_dropped_with_its_length_and_the_fix(monkeypatch, caplog):
    import kiro_crew.agent as agent_mod

    audited: list = []
    monkeypatch.setattr(
        agent_mod, "_sel_hook_rejected", lambda event, value, reason, **_: audited.append(reason)
    )
    command = "x" * (spec_hooks._MAX_COMMAND_LEN + 1)
    with caplog.at_level("WARNING", logger=spec_hooks.logger.name):
        hooks = spec_hooks.spec_script_hooks(
            "a1", {"hooks": {"agentSpawn": [{"command": command}]}}
        )
    assert hooks == []
    assert len(audited) == 1
    for text in (audited[0], caplog.text):
        assert f"{len(command)} characters" in text
        assert f"{spec_hooks._MAX_COMMAND_LEN} limit" in text
        assert "script file" in text
        assert "no usable command" not in text


def test_conversion_stops_at_the_hook_cap():
    entries = [{"command": f"c{i}"} for i in range(500)]
    hooks = spec_hooks.spec_script_hooks("a1", {"hooks": {"stop": entries}})
    assert len(hooks) == spec_hooks._MAX_SPEC_HOOKS


def test_an_installed_agents_twenty_six_hooks_all_run():
    """A packaged agent's ordinary set is not trimmed: 26 hooks across events run."""
    hooks = {
        "agentSpawn": [{"command": f"spawn-{i}"} for i in range(8)],
        "preToolUse": [{"matcher": "fs_read", "command": f"pre-{i}"} for i in range(8)],
        "postToolUse": [{"matcher": "fs_write", "command": f"post-{i}"} for i in range(10)],
    }
    assert len(spec_hooks.spec_script_hooks("a1", {"hooks": hooks})) == 26


def test_spec_array_over_the_cap_drops_the_remainder_and_audits(monkeypatch):
    # A spec ``hooks`` ARRAY one runnable command document past the cap: the cap's
    # worth are read, and the one past it is counted and named in one audit.
    import kiro_crew.agent as agent_mod

    reasons: list = []
    monkeypatch.setattr(agent_mod, "_sel_hook_rejected", lambda *a, **k: reasons.append(a[-1]))
    docs = [
        {
            "name": f"h{n}",
            "trigger": "UserPromptSubmit",
            "action": {"type": "command", "command": f"echo {n}"},
        }
        for n in range(spec_hooks._MAX_SPEC_HOOKS + 1)
    ]
    hooks = spec_hooks.spec_script_hooks("a1", {"hooks": docs})
    assert len(hooks) == spec_hooks._MAX_SPEC_HOOKS  # the last one is dropped
    assert any(
        f"only the first {spec_hooks._MAX_SPEC_HOOKS} spec hooks run; 1 more" in r for r in reasons
    ), "the spec-array overflow must audit what it drops"


def test_extra_hooks_fire_but_are_never_persisted(tmp_path, monkeypatch):
    store = ScriptHookStore(tmp_path)
    ran: list = []

    async def fake_run(hook, context="", hook_event=None):
        ran.append((hook.id, hook_event.get("tool_name")))
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    extra = [ScriptHook(id="spec:a1:x", event=HOOK_EVENT_PRE_TOOL_USE, matcher="sh*", command="c")]
    asyncio.run(store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="shell", extra_hooks=extra))
    asyncio.run(store.fire(HOOK_EVENT_PRE_TOOL_USE, tool_name="read", extra_hooks=extra))
    assert ran == [("spec:a1:x", "shell")]
    persisted = tmp_path / "hooks.json"
    assert not persisted.exists() or "spec:a1:x" not in persisted.read_text(encoding="utf-8")


@pytest.mark.parametrize("stored", [False, True], ids=["spec-hook-only", "stored-hook-too"])
def test_only_a_stored_hook_that_fired_rewrites_hooks_json(tmp_path, monkeypatch, stored):
    """A fire that matched only agent spec hooks leaves hooks.json alone.

    Spec hooks are never written to the file, so their fire has nothing to
    record there. A stored hook that fired still writes its status once.
    """
    store = ScriptHookStore(tmp_path)
    if stored:
        saved = store.create(
            {"name": "s", "event": HOOK_EVENT_POST_TOOL_USE, "matcher": "*", "command": "c"}
        )
    writes: list = []
    real_write = store._write_hooks_file
    monkeypatch.setattr(store, "_write_hooks_file", lambda data: writes.append(real_write(data)))

    async def fake_run(hook, context="", hook_event=None):
        hook.last_status = "ok"
        hook.run_count += 1
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event)

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    extra = [ScriptHook(id="spec:a1:x", event=HOOK_EVENT_POST_TOOL_USE, matcher="*", command="c")]
    before = (tmp_path / "hooks.json").read_bytes() if stored else None
    for _ in range(3):
        asyncio.run(store.fire(HOOK_EVENT_POST_TOOL_USE, tool_name="shell", extra_hooks=extra))

    assert extra[0].run_count == 3
    if not stored:
        assert writes == []
        assert not (tmp_path / "hooks.json").exists()
        return
    assert len(writes) == 3
    after = json.loads((tmp_path / "hooks.json").read_text(encoding="utf-8"))
    row = next(h for h in after["hooks"] if h["id"] == saved.id)
    assert (row["run_count"], row["last_status"]) == (3, "ok")
    assert (tmp_path / "hooks.json").read_bytes() != before


@pytest.mark.parametrize(
    ("event", "spec_command", "stored_exit", "stored_out", "expected"),
    [
        (HOOK_EVENT_AGENT_SPAWN, "c", 0, "guide", ["stored"]),
        (HOOK_EVENT_USER_PROMPT_SUBMIT, "c", 0, "guide", ["stored"]),
        (HOOK_EVENT_AGENT_SPAWN, "other", 0, "guide", ["stored", "spec:a1:x"]),
        (HOOK_EVENT_AGENT_SPAWN, "c", 1, "guide", ["stored", "spec:a1:x"]),
        (HOOK_EVENT_AGENT_SPAWN, "c", 0, "", ["stored", "spec:a1:x"]),
        (HOOK_EVENT_STOP, "c", 0, "guide", ["stored", "spec:a1:x"]),
        (HOOK_EVENT_PRE_TOOL_USE, "c", 0, "guide", ["stored", "spec:a1:x"]),
    ],
    ids=[
        "spawn",
        "prompt",
        "other-command",
        "stored-failed",
        "stored-silent",
        "stop",
        "pre-tool-use",
    ],
)
def test_a_spec_hook_whose_command_a_stored_hook_injected_is_skipped(
    tmp_path, monkeypatch, event, spec_command, stored_exit, stored_out, expected
):
    """A script that is a stored hook and a spec hook puts its output in the prompt once.

    The spec copy still runs when its command differs, when the stored copy gave
    no output, and on the events where either copy's result can block or start a turn.
    """
    store = ScriptHookStore(tmp_path)
    store.create({"name": "stored", "event": event, "command": "c"})
    ran: list = []

    async def fake_run(hook, context="", hook_event=None, **kwargs):
        ran.append(hook.name or hook.id)
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stdout="guide" if hook.spec_origin else stored_out,
            exit_code=0 if hook.spec_origin else stored_exit,
            command=hook.command,
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    spec = ScriptHook(id="spec:a1:x", event=event, command=spec_command, spec_origin="user")
    tool = "shell" if event == HOOK_EVENT_PRE_TOOL_USE else ""
    asyncio.run(store.fire(event, tool_name=tool, extra_hooks=[spec]))
    assert ran == expected


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows spec form of a spaced path")
@pytest.mark.parametrize(
    "case, origin, skipped",
    [
        ("spec-copy", "user", True),
        ("project-spec-copy", "project", True),
        ("stored-cmd-form", "user", False),
        ("hook-file-cmd-form", "user_file", False),
    ],
    ids=["spec-copy", "project-spec-copy", "stored-cmd-form", "hook-file-cmd-form"],
)
def test_a_spec_hook_for_a_spaced_script_a_stored_hook_injected_is_skipped(
    tmp_path, monkeypatch, case, origin, skipped
):
    """The spec writes a script whose path has a space as ``cmd.exe /d /c "<path>"``; a
    stored hook whose command is exactly that path is that script, so its output goes in
    once. Only an agent spec's own hook is read back: a stored hook spelled in the
    ``cmd.exe`` form, or a ``~/.kiro/hooks`` file hook spelled so, is another string."""
    from kiro_crew.agent_materialization import kiro_hooks

    spaced = str(tmp_path / "Jane Doe" / "guide.sh")
    (tmp_path / "Jane Doe").mkdir()
    Path(spaced).write_text("echo guide\n", encoding="utf-8")
    if case == "stored-cmd-form":
        stored_command, written = f'{kiro_hooks._windows_cmd_prefix()}{spaced}"', spaced
    else:
        stored_command, written = spaced, kiro_hooks._spec_hook_command(spaced)
    store = ScriptHookStore(tmp_path)
    store.create({"name": "stored", "event": HOOK_EVENT_AGENT_SPAWN, "command": stored_command})
    ran: list = []

    async def fake_run(hook, context="", hook_event=None, **kwargs):
        ran.append(hook.name or hook.id)
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stdout="guide",
            exit_code=0,
            command=hook.command,
        )

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    assert written != stored_command
    spec = ScriptHook(
        id="spec:a1:x", event=HOOK_EVENT_AGENT_SPAWN, command=written, spec_origin=origin
    )
    asyncio.run(store.fire(HOOK_EVENT_AGENT_SPAWN, extra_hooks=[spec]))
    assert ran == (["stored"] if skipped else ["stored", "spec:a1:x"])


def test_the_spec_hook_read_back_runs_off_the_event_loop(tmp_path, monkeypatch):
    """The read-back stats the script it names, which on a mapped network drive can stall,
    so the prompt-hook skip asks it from a worker thread, never on the gateway's loop."""
    store = ScriptHookStore(tmp_path)
    store.create({"name": "stored", "event": HOOK_EVENT_AGENT_SPAWN, "command": "c"})
    ran: list = []
    read_back: list = []

    async def fake_run(hook, context="", hook_event=None, **kwargs):
        ran.append(hook.name or hook.id)
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stdout="guide",
            exit_code=0,
            command=hook.command,
        )

    def fake_read_back(command):
        try:
            asyncio.get_running_loop()
            read_back.append("on the loop")
        except RuntimeError:
            read_back.append("off the loop")
        return "c"

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    monkeypatch.setattr("kiro_crew.agent._spec_hook_script", fake_read_back)
    spec = ScriptHook(
        id="spec:a1:x", event=HOOK_EVENT_AGENT_SPAWN, command='cmd "c"', spec_origin="user"
    )
    asyncio.run(store.fire(HOOK_EVENT_AGENT_SPAWN, extra_hooks=[spec]))
    assert read_back == ["off the loop"]
    assert ran == ["stored"]


def _passthrough_sandbox(monkeypatch):
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))


def test_a_stored_hook_edited_while_it_runs_still_injects_its_script_once(tmp_path, monkeypatch):
    """An edit landing mid-run takes effect next fire: this fire runs and injects the
    script the stored hook started with, and skips only the spec copy of that script."""
    _passthrough_sandbox(monkeypatch)
    commands = {}
    for name in ("a", "b"):
        script = tmp_path / f"{name}.py"
        script.write_text(f"print('from {name}')\n", encoding="utf-8")
        commands[name] = f'"{sys.executable}" "{script}"'
    store = ScriptHookStore(tmp_path)
    stored = store.create(
        {"name": "stored", "event": HOOK_EVENT_AGENT_SPAWN, "command": commands["a"]}
    )

    def edit_then_allow(sk="", agent="", spec_origin=""):
        # The dashboard's edit, on the worker thread the governance check runs on.
        store.update(stored.id, {"command": commands["b"]})
        return None

    monkeypatch.setattr(hooks_mod, "_script_hooks_capability_denied", edit_then_allow)
    spec = ScriptHook(
        id="spec:a1:x", event=HOOK_EVENT_AGENT_SPAWN, command=commands["a"], spec_origin="user"
    )
    results = asyncio.run(store.fire(HOOK_EVENT_AGENT_SPAWN, extra_hooks=[spec]))
    assert stored.command == commands["b"]
    assert [r.stdout for r in results] == ["from a"]


def test_a_spec_pre_tool_use_hook_exit_2_blocks(tmp_path, agents_dir, monkeypatch, notices):
    _passthrough_sandbox(monkeypatch)
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": None
    )
    script = tmp_path / "deny.py"
    script.write_text(
        "import os, sys\nsys.stderr.write(os.getcwd())\nsys.exit(2)\n", encoding="utf-8"
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    command = f'"{sys.executable}" "{script}"'
    _write_spec(agents_dir, "a1", hooks={"preToolUse": [{"command": command}]})
    hooks, _, _ = _prepare(_client(ACP_BACKEND_KAS), "a1")
    results = asyncio.run(
        ScriptHookStore(tmp_path).fire(
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name="shell",
            tool_input={},
            extra_hooks=hooks,
            extra_hooks_cwd=str(workspace),
        )
    )
    # Blocks, and ran in the session workspace rather than the gateway's cwd.
    assert [(r.exit_code, r.blocked) for r in results] == [(2, True)]
    assert Path(results[0].stderr).resolve() == workspace.resolve()


def _session_id_probe(tmp_path: Path, out_name: str) -> str:
    """A hook command that writes its ``KIRO_SESSION_ID`` env and stdin ``acp_session_id``."""
    script = tmp_path / "probe.py"
    script.write_text(
        "import json, os, sys\n"
        "event = json.load(sys.stdin)\n"
        "out = sys.argv[1]\n"
        "with open(out, 'w', encoding='utf-8') as f:\n"
        "    json.dump({'env': os.environ.get('KIRO_SESSION_ID'),"
        " 'stdin': event.get('acp_session_id', '<absent>'),"
        " 'stdin_session_id': event.get('session_id', '<absent>'),"
        " 'secret': os.environ.get('KC_TEST_HOOK_SECRET'),"
        " 'spawned': os.environ.get('KIROCREW_SPAWNED')}, f)\n",
        encoding="utf-8",
    )
    return f'"{sys.executable}" "{script}" "{tmp_path / out_name}"'


_ALL_SPEC_HOOK_EVENTS = (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_STOP,
)


def _fire_one(tmp_path, event, sid):
    spec = ScriptHook(id="spec:a1:x", event=event, command=_session_id_probe(tmp_path, "x"))
    tool = event in (HOOK_EVENT_PRE_TOOL_USE, HOOK_EVENT_POST_TOOL_USE)
    asyncio.run(
        ScriptHookStore(tmp_path).fire(
            event,
            "ctx",
            tool_name="shell" if tool else "",
            tool_input={} if tool else None,
            session_key="dashboard:1",
            extra_hooks=[spec],
            acp_session_id=sid,
        )
    )
    return json.loads((tmp_path / "x").read_text(encoding="utf-8"))


@pytest.mark.parametrize("event", _ALL_SPEC_HOOK_EVENTS)
def test_every_spec_hook_event_gets_the_session_id_as_kiro_cli_names_it(
    tmp_path, monkeypatch, event
):
    """KIRO_SESSION_ID in env and ``session_id`` on stdin, kiro-cli's names, on every event.

    The gateway's other env is still not forwarded (an ambient secret does not
    reach the hook). KIROCREW_SPAWNED is the sandbox spawn's own marker, set on
    the hook even when the gateway's env has none, as kiro-cli's hooks inherit it.
    """
    _passthrough_sandbox(monkeypatch)
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": None
    )
    monkeypatch.setenv("KIRO_SESSION_ID", "ambient_bogus")
    monkeypatch.setenv("KC_TEST_HOOK_SECRET", "s3cret")
    monkeypatch.delenv("KIROCREW_SPAWNED", raising=False)
    seen = _fire_one(tmp_path, event, "sess_abc")
    assert seen == {
        "env": "sess_abc",
        "stdin": "sess_abc",
        "stdin_session_id": "sess_abc",
        "secret": None,
        "spawned": "1",
    }


@pytest.mark.parametrize("event", _ALL_SPEC_HOOK_EVENTS)
@pytest.mark.parametrize("sid", [None, ""])
def test_no_session_id_means_no_key_and_no_env_on_every_event(tmp_path, monkeypatch, event, sid):
    """No id: both stdin keys absent, KIRO_SESSION_ID unset, the ambient one not leaked."""
    _passthrough_sandbox(monkeypatch)
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": None
    )
    monkeypatch.setenv("KIRO_SESSION_ID", "ambient_bogus")
    seen = _fire_one(tmp_path, event, sid)
    assert seen["env"] is None
    assert seen["stdin"] == "<absent>"
    assert seen["stdin_session_id"] == "<absent>"


def test_a_spec_hook_gets_the_acp_session_id_and_a_stored_hook_does_not(tmp_path, monkeypatch):
    """On KAS a spec hook sees the session id kiro-cli gives it as KIRO_SESSION_ID."""
    _passthrough_sandbox(monkeypatch)
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": None
    )
    monkeypatch.delenv("KIRO_SESSION_ID", raising=False)
    store = ScriptHookStore(tmp_path)
    store._hooks["stored"] = ScriptHook(
        id="stored", event=HOOK_EVENT_USER_PROMPT_SUBMIT, command=_session_id_probe(tmp_path, "s")
    )
    spec = ScriptHook(
        id="spec:a1:x",
        event=HOOK_EVENT_USER_PROMPT_SUBMIT,
        command=_session_id_probe(tmp_path, "x"),
    )
    asyncio.run(
        store.fire(
            HOOK_EVENT_USER_PROMPT_SUBMIT,
            "hi",
            session_key="dashboard:1",
            extra_hooks=[spec],
            acp_session_id="sess_abc",
        )
    )
    spec_seen = json.loads((tmp_path / "x").read_text(encoding="utf-8"))
    stored_seen = json.loads((tmp_path / "s").read_text(encoding="utf-8"))
    assert (spec_seen["env"], spec_seen["stdin"], spec_seen["stdin_session_id"]) == (
        "sess_abc",
        "sess_abc",
        "sess_abc",
    )
    assert (stored_seen["env"], stored_seen["stdin"], stored_seen["stdin_session_id"]) == (
        None,
        "<absent>",
        "<absent>",
    )


def test_an_unknown_acp_session_id_leaves_kiro_session_id_unset(tmp_path, monkeypatch):
    _passthrough_sandbox(monkeypatch)
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": None
    )
    monkeypatch.delenv("KIRO_SESSION_ID", raising=False)
    spec = ScriptHook(
        id="spec:a1:x",
        event=HOOK_EVENT_USER_PROMPT_SUBMIT,
        command=_session_id_probe(tmp_path, "x"),
    )
    asyncio.run(
        ScriptHookStore(tmp_path).fire(
            HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", extra_hooks=[spec], acp_session_id=None
        )
    )
    seen = json.loads((tmp_path / "x").read_text(encoding="utf-8"))
    assert (seen["env"], seen["stdin"], seen["stdin_session_id"]) == (None, "<absent>", "<absent>")


@pytest.mark.parametrize(("sid", "expected"), [("sess_abc", "sess_abc"), ("", None)])
def test_the_chat_turn_hands_the_spec_hooks_its_session_id(sid, expected):
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks

    seen: dict = {}

    class _Store:
        async def fire(self, *a, **kw):
            seen.update(kw)
            return []

    spec = ScriptHook(id="spec:a1:x", event=HOOK_EVENT_USER_PROMPT_SUBMIT, command="c")
    turn = SimpleNamespace(
        session_key="dashboard:1",
        slot=SimpleNamespace(key="1"),
        state=SimpleNamespace(_hook_store=_Store()),
        client=SimpleNamespace(session_id=sid),
        _spec_hooks=[spec],
        _spec_hooks_unreadable=False,
        _spec_hooks_cwd=None,
    )
    asyncio.run(turn_spec_hooks._fire(turn, HOOK_EVENT_USER_PROMPT_SUBMIT, "hi"))
    assert seen["acp_session_id"] == expected


def test_a_failed_post_tool_use_hook_is_not_warned_again_by_the_turn(caplog):
    """``fire`` logs a failed hook's one WARNING; the turn that reads the result adds none."""
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks

    result = ScriptHookResult(
        hook_id="h1", hook_name="h", event=HOOK_EVENT_POST_TOOL_USE, exit_code=3, stderr=""
    )

    fired: list[str] = []

    class _Store:
        async def fire(self, event, *a, **kw):
            fired.append(event)
            return [result]

    turn = SimpleNamespace(
        session_key="dashboard:1",
        slot=SimpleNamespace(key="1"),
        state=SimpleNamespace(_hook_store=_Store()),
        client=SimpleNamespace(session_id=""),
        _spec_hooks=[],
        _spec_hooks_unreadable=False,
        _spec_hooks_cwd=None,
    )
    with caplog.at_level("WARNING", logger=chat_runner.logger.name):
        asyncio.run(turn_spec_hooks._fire(turn, HOOK_EVENT_POST_TOOL_USE, tool_name="t"))
    assert fired == [HOOK_EVENT_POST_TOOL_USE]
    assert [
        r.getMessage()
        for r in caplog.records
        if r.name == chat_runner.logger.name and r.levelname == "WARNING"
    ] == []


@pytest.mark.parametrize(
    ("served", "expected"), [("model-x", "model-x"), ("", None), ("auto", None)]
)
def test_the_chat_turn_hands_its_hooks_the_served_model(served, expected):
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks

    seen: dict = {}

    class _Store:
        async def fire(self, *a, **kw):
            seen.update(kw)
            return []

    turn = SimpleNamespace(
        session_key="dashboard:1",
        slot=SimpleNamespace(key="1"),
        state=SimpleNamespace(_hook_store=_Store()),
        client=SimpleNamespace(session_id="", served_model=served),
        _spec_hooks=[],
        _spec_hooks_unreadable=False,
        _spec_hooks_cwd=None,
    )
    asyncio.run(turn_spec_hooks._fire(turn, HOOK_EVENT_USER_PROMPT_SUBMIT, "hi"))
    assert seen["session_model"] == expected


class _FallbackSession:
    """The two model fields a session handle keeps, read as its served_model is."""

    session_id = ""

    def __init__(self, pin: str, resolved: str) -> None:
        self._model = pin
        self._resolved_model_id = resolved

    @property
    def served_model(self) -> str:
        return self._model or self._resolved_model_id


_IN_PROMPT = (HOOK_EVENT_PRE_TOOL_USE, HOOK_EVENT_POST_TOOL_USE, HOOK_EVENT_STOP)
_PRE_PROMPT = (HOOK_EVENT_USER_PROMPT_SUBMIT, HOOK_EVENT_AGENT_SPAWN)


@pytest.mark.parametrize(
    ("pin", "resolved", "event", "expected"),
    # Pinned, unpinned and Auto sessions, after a turn-scoped hop to model-b:
    # in a prompt the hop's target ran; before the next one, the engine
    # starts on the model the hop moved off, and Auto names none.
    [("model-a", "model-a", e, "model-b") for e in _IN_PROMPT]
    + [("model-a", "model-a", e, "model-a") for e in _PRE_PROMPT]
    + [("", "model-a", e, "model-b") for e in _IN_PROMPT]
    + [("", "model-a", e, "model-a") for e in _PRE_PROMPT]
    + [("", "auto", e, "model-b") for e in _IN_PROMPT]
    + [("", "auto", e, None) for e in _PRE_PROMPT],
)
def test_a_turn_scoped_fallback_hands_hooks_the_model_that_runs(pin, resolved, event, expected):
    from kiro_crew.acp.engine_fallback import (
        TRACKER_ATTR,
        EngineFallbackTracker,
        ModelFallbackNotice,
    )
    from kiro_crew.dashboard.chat_turn import turn_spec_hooks

    seen: dict = {}

    class _Store:
        async def fire(self, *a, **kw):
            seen.update(kw)
            return []

    client = _FallbackSession(pin, resolved)
    tracker = EngineFallbackTracker()
    tracker.apply(client, [ModelFallbackNotice(resolved, "model-b", "refused", engine="kas")])
    setattr(client, TRACKER_ATTR, tracker)
    turn = SimpleNamespace(
        session_key="dashboard:1",
        slot=SimpleNamespace(key="1"),
        state=SimpleNamespace(_hook_store=_Store()),
        client=client,
        _spec_hooks=[],
        _spec_hooks_unreadable=False,
        _spec_hooks_cwd=None,
    )
    asyncio.run(turn_spec_hooks._fire(turn, event, "x", tool_name="ls"))
    assert seen["session_model"] == expected


@pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory")
@pytest.mark.parametrize(("sid", "expected"), [("sess_child", "sess_child"), ("", None)])
def test_a_subagent_run_hands_its_spec_hooks_its_own_session_id(sid, expected):
    """Every spec hook event of a KAS child run carries the child's ACP session id."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from kiro_crew import subagent
    from kiro_crew.execution_context import execution_for_store
    from kiro_crew.hooks import TOOL_AUTO_APPROVE, ToolHookResult
    from kiro_crew.providers.base import (
        EVENT_PERMISSION_REQUEST,
        EVENT_TOOL_CALL,
        EVENT_TOOL_RESULT,
        LLMEvent,
    )

    class _Child:
        capabilities = capabilities_for(ACP_BACKEND_KAS)
        session_id = sid
        cwd = ""
        kas_auto_approved_capabilities = None
        last_prompt_stats = None

        async def stream(self, _message):
            yield LLMEvent(kind=EVENT_TOOL_CALL, title="Run: ls", tool_call_id="t1")
            yield LLMEvent(kind=EVENT_PERMISSION_REQUEST, title="Run: ls", request_id="r1")
            yield LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_final=True)

        def context_usage_pct(self):
            return 0.0

        async def approve_tool(self, _request_id):
            pass

        def __getattr__(self, name):
            if name.startswith("__"):
                raise AttributeError(name)
            return MagicMock(name=name)

    sessions = MagicMock(get_or_create=AsyncMock(return_value=(_Child(), True, False)))
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    ctx = MagicMock(build_message=MagicMock(return_value=("msg", None)))
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=TOOL_AUTO_APPROVE))
    manager = subagent.SubagentManager(sessions=sessions, ctx_builder=ctx)
    manager.hook_store = MagicMock(fire=AsyncMock(return_value=[]))
    info = subagent.SubagentInfo(
        execution_context=execution_for_store(""), id="a1", task="t", parent_session_key="p"
    )
    manager._log_spawned(info)
    spec = ScriptHook(id="spec:a1:x", event=HOOK_EVENT_USER_PROMPT_SUBMIT, command="c")
    gated = spec_hooks.TurnSpecHooks([spec], None, False, True)
    with (
        patch.object(subagent, "Stats"),
        patch.object(subagent, "sel"),
        patch.object(subagent, "turn_spec_hooks", AsyncMock(return_value=gated)),
    ):
        asyncio.run(asyncio.wait_for(manager._run_inner(info, "subagent:a1"), 30))
    calls = manager.hook_store.fire.await_args_list
    fired = {(c.args[0], c.kwargs.get("acp_session_id", "<absent>")) for c in calls}
    assert fired == {(event, expected) for event in _ALL_SPEC_HOOK_EVENTS}


def test_a_governance_denied_spec_hook_does_not_spawn(tmp_path, monkeypatch):
    monkeypatch.setattr(
        hooks_mod, "_script_hooks_capability_denied", lambda sk="", agent="", spec_origin="": "off"
    )

    async def no_spawn(*a, **k):
        raise AssertionError("a denied hook must not spawn")

    monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", no_spawn)
    hooks = spec_hooks.spec_script_hooks("a1", {"hooks": _OBJECT_HOOKS})
    results = asyncio.run(
        ScriptHookStore(tmp_path).fire(
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name="shell",
            parent_session_key="s1",
            extra_hooks=hooks,
            extra_hooks_tool_names=kas_tool_match_names("run_command"),
        )
    )
    assert [r.blocked for r in results] == [True]
    assert "governance" in results[0].error


@pytest.mark.asyncio
async def test_an_in_turn_agent_switch_reloads_the_new_agents_spec_hooks(tmp_path, monkeypatch):
    """After a provider-side switch, the turn's remaining tool calls meet the NEW
    agent's spec hooks: the runner re-prepares them for the agent it switched to."""
    from chat_test_helpers import pin_kiro_cli_harness

    pin_kiro_cli_harness()
    from unittest.mock import AsyncMock, MagicMock

    from chat_test_helpers import _make_state

    from kiro_crew.agent_discovery import clear_list_agents_cache
    from kiro_crew.config.loader import refresh_materialized_agents
    from kiro_crew.config.paths import kiro_agents_dir
    from kiro_crew.providers.base import EVENT_AGENT_SWITCHED, EVENT_COMPLETE, LLMEvent

    d = kiro_agents_dir()
    d.mkdir(parents=True, exist_ok=True)
    for name in ("helper", "other"):
        (d / f"{name}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    clear_list_agents_cache()
    refresh_materialized_agents()

    seen: list[str] = []

    async def spy(state, slot, client, agent, *, is_new):
        seen.append(agent)
        return [], False, None

    monkeypatch.setattr(chat_runner, "_prepare_spec_hooks", spy)
    state = _make_state(tmp_path)
    client = MagicMock()
    client.context_usage_pct = MagicMock(return_value=50.0)
    client.shutdown = AsyncMock()
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.record_success = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot("spec-hooks-switch-slot")
    slot.agent = "helper"

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text="other")
        yield LLMEvent(kind=EVENT_COMPLETE)

    client.stream = _stream
    client.stream_command = _stream
    await _run_switch_turn(state, slot)
    assert seen == ["helper", "other"]


async def _run_switch_turn(state, slot) -> None:
    try:
        # A kiro-cli subcommand, so it reaches the harness: Crew answers a bare
        # ``/agent <name>`` itself and the provider's switch event never fires.
        await chat_runner._run_chat(state, slot, "/agent swap other")
    finally:
        tasks = list(state._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_in_turn_switch_that_leaves_the_session_stale_stops_the_turn(
    tmp_path, monkeypatch
):
    """A switch to an agent whose hooks cover what the session auto-approves ends
    the turn before anything after it is handled: those calls would never reach the
    permission request, so the hooks could not see them."""
    from chat_test_helpers import pin_kiro_cli_harness

    pin_kiro_cli_harness()
    from unittest.mock import AsyncMock, MagicMock

    from chat_test_helpers import _make_state

    from kiro_crew.agent_discovery import clear_list_agents_cache
    from kiro_crew.agent_sdk import spec_hooks
    from kiro_crew.config.loader import refresh_materialized_agents
    from kiro_crew.config.paths import kiro_agents_dir
    from kiro_crew.providers.base import (
        EVENT_AGENT_SWITCHED,
        EVENT_COMPLETE,
        EVENT_PERMISSION_REQUEST,
        LLMEvent,
    )

    d = kiro_agents_dir()
    d.mkdir(parents=True, exist_ok=True)
    for name in ("helper", "other"):
        (d / f"{name}.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    clear_list_agents_cache()
    refresh_materialized_agents()

    async def no_hooks(state, slot, client, agent, *, is_new):
        return [], False, None

    async def stale(provider, agent_id):
        return agent_id == "other"

    monkeypatch.setattr(chat_runner, "_prepare_spec_hooks", no_hooks)
    monkeypatch.setattr(spec_hooks, "hook_projection_stale", stale)
    state = _make_state(tmp_path)
    client = MagicMock()
    client.context_usage_pct = MagicMock(return_value=50.0)
    client.shutdown = AsyncMock()
    client.cancel = AsyncMock()
    client.approve_tool = AsyncMock()
    client.reject_tool = AsyncMock()
    state.sessions.get_or_create = AsyncMock(return_value=(client, False, False))
    state.sessions.release = MagicMock()
    state.sessions.reset = AsyncMock()
    state.sessions.set_approval_policy = MagicMock()
    state.sessions.check_context_usage = MagicMock()
    state.sessions.record_success = MagicMock()
    state.sessions.record_failure = AsyncMock()
    state.sessions.get_slack_link = MagicMock(return_value=(None, None))
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.is_yolo_active = MagicMock(return_value=False)
    state._background_tasks = set()
    slot = state.get_or_create_slot("spec-hooks-stale-switch-slot")
    slot.agent = "helper"

    async def _stream(msg):
        yield LLMEvent(kind=EVENT_AGENT_SWITCHED, text="other")
        yield LLMEvent(kind=EVENT_PERMISSION_REQUEST, title="Fetch URL", request_id="r-1")
        yield LLMEvent(kind=EVENT_COMPLETE)

    client.stream = _stream
    client.stream_command = _stream
    recorded: list = []
    monkeypatch.setattr(
        chat_runner, "record_provider_agent_switch", lambda *a, **k: recorded.append(a) or None
    )
    await _run_switch_turn(state, slot)
    client.cancel.assert_awaited()
    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_not_awaited()
    # Refused BEFORE the switch is recorded: the slot keeps its agent.
    assert recorded == []
    assert slot.agent == "helper"


# --- `file://` steering nothing loads on a mirrored harness ----------------------

_UNREAD_STEERING = "does not load them"
_MIRRORED = [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE, ACP_BACKEND_GOOSE]


@pytest.fixture
def project(tmp_path) -> Path:
    """A checkout holding a file for every relative entry these tests name."""
    root = tmp_path / "proj"
    for rel in [".kiro/steering/a.md", ".kiro/steering/review.md", "x.md"] + [
        f"s{i}.md" for i in range(5)
    ]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("guide", encoding="utf-8")
    return root


def _in(backend: str, project: Path) -> SimpleNamespace:
    return _client(backend, cwd=str(project))


@pytest.mark.parametrize("backend", _MIRRORED)
def test_a_mirrored_new_session_names_the_custom_agents_unread_steering(
    backend, agents_dir, notices, project
):
    _write_spec(
        agents_dir,
        "a1",
        resources=["skill://~/s/**/SKILL.md", "file://.kiro/steering/**/*.md"],
    )
    _prepare(_in(backend, project), "a1", is_new=True)
    steering = [t for t in notices if _UNREAD_STEERING in t]
    assert len(steering) == 1
    assert "a1 lists steering files in resources (file://.kiro/steering/**/*.md)" in steering[0]
    assert "skill://" not in steering[0]


@pytest.mark.parametrize("backend", _MIRRORED)
def test_the_unread_steering_notice_needs_a_new_session_and_a_file_entry(
    backend, agents_dir, notices, project
):
    _write_spec(agents_dir, "a1", resources=["file://x.md"])
    _write_spec(agents_dir, "skills_only", resources=["skill://~/s/**/SKILL.md"])
    _prepare(_in(backend, project), "a1", is_new=False)
    _prepare(_in(backend, project), "skills_only", is_new=True)
    assert not any(_UNREAD_STEERING in t for t in notices)


@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_PI])
def test_no_unread_steering_notice_where_resources_are_read_or_nothing_is_ruled(
    backend, agents_dir, notices, project
):
    _write_spec(agents_dir, "a1", resources=["file://x.md"])
    _prepare(_in(backend, project), "a1", is_new=True)
    assert not any(_UNREAD_STEERING in t for t in notices)


def test_the_default_agent_gets_no_unread_steering_notice(agents_dir, notices, project):
    _write_spec(agents_dir, "kirocrew", resources=["file://.kiro/steering/**/*.md"])
    _prepare(_in(ACP_BACKEND_CODEX, project), "kirocrew", is_new=True)
    assert not any(_UNREAD_STEERING in t for t in notices)


@pytest.mark.parametrize("agent", ["kirocrew-team-lead", "kirocrew-conductor"])
def test_an_agent_crew_ships_gets_no_unread_steering_notice(agent, agents_dir, notices, project):
    _write_spec(agents_dir, agent, resources=["file://.kiro/steering/**/*.md"])
    _prepare(_in(ACP_BACKEND_CLAUDE, project), agent, is_new=True)
    assert not any(_UNREAD_STEERING in t for t in notices)


def test_the_unread_steering_notice_counts_entries_past_three(agents_dir, notices, project):
    _write_spec(agents_dir, "a1", resources=[f"file://s{i}.md" for i in range(5)])
    _prepare(_in(ACP_BACKEND_CODEX, project), "a1", is_new=True)
    assert "(file://s0.md, file://s1.md, file://s2.md and 2 more)" in notices[0]


def test_an_unreadable_spec_renders_no_unread_steering_notice(agents_dir, notices, project):
    (agents_dir / "a1.json").write_text("{not json", encoding="utf-8")
    _prepare(_in(ACP_BACKEND_CODEX, project), "a1", is_new=True)
    assert not any(_UNREAD_STEERING in t for t in notices)


@pytest.mark.parametrize("backend", _MIRRORED)
def test_no_unread_steering_notice_when_the_entry_matches_no_file(
    backend, agents_dir, notices, tmp_path
):
    """An entry matching nothing loads nothing anywhere, so no row may name it as lost."""
    empty = tmp_path / "empty"
    empty.mkdir()
    _write_spec(agents_dir, "a1", resources=["file://.kiro/steering/**/*.md"])
    _prepare(_in(backend, empty), "a1", is_new=True)
    assert not any(_UNREAD_STEERING in t for t in notices)


def test_the_unread_steering_notice_names_only_the_entries_that_match(agents_dir, notices, project):
    _write_spec(
        agents_dir,
        "a1",
        resources=["file://missing/**/*.md", "file://.kiro/steering/**/*.md", "file://gone.md"],
    )
    _prepare(_in(ACP_BACKEND_CLAUDE, project), "a1", is_new=True)
    (row,) = [t for t in notices if _UNREAD_STEERING in t]
    assert "(file://.kiro/steering/**/*.md)" in row
    assert "missing" not in row and "gone.md" not in row


def test_entries_matching_a_file_anchors_like_kiro_cli(tmp_path, monkeypatch):
    from kiro_crew.steering_plan import entries_matching_a_file

    home = tmp_path / "home"
    (home / ".kiro/steering").mkdir(parents=True)
    (home / ".kiro/steering/g.md").write_text("g", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    proj = tmp_path / "p"
    (proj / "docs").mkdir(parents=True)
    (proj / "docs/r.md").write_text("r", encoding="utf-8")
    absolute = f"file://{proj}/docs/*.md"
    entries = ["file://docs/*.md", "file://~/.kiro/steering/*.md", absolute, "file://none/*.md"]
    assert entries_matching_a_file(entries, str(proj)) == entries[:3]
    # No checkout bound: a relative entry is read from the home, as kiro-cli does.
    assert entries_matching_a_file(["file://.kiro/steering/*.md"], None) == [
        "file://.kiro/steering/*.md"
    ]


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE])
def test_the_resources_ruling_says_no_reader_not_injected_steering(backend):
    from kiro_crew.agent_sdk.backend_mcp_ability import OFF_CARD_CONCERNS
    from kiro_crew.providers.mirrors import mirror_for
    from kiro_crew.providers.mirrors.base import Concern

    reason = mirror_for(backend).rulings()[Concern.RESOURCES].reason
    assert reason.startswith("no-reader:")
    assert "file:// steering is not loaded from this field" in reason
    for text in (reason, OFF_CARD_CONCERNS["RESOURCES"]):
        assert "steering files are injected as context text" not in text
        # Folder steering and member essentials can still carry the same file.
        assert "reaches nothing" not in text


def test_the_unread_steering_notice_names_the_field_not_a_loss(agents_dir, notices, project):
    """The row must not say the file has no effect: other routes may carry it."""
    _write_spec(agents_dir, "a1", resources=["file://.kiro/steering/review.md"])
    _prepare(_in(ACP_BACKEND_OPENCODE, project), "a1", is_new=True)
    (row,) = [t for t in notices if _UNREAD_STEERING in t]
    assert "from that field" in row
    assert "can still reach the model through folder steering" in row
    assert "no effect" not in row
    assert "only if" not in row


def test_the_spec_fields_doc_no_longer_calls_the_resources_reasons_wrong():
    """Footnote 6 names the reason each mirror gives ``resources``."""
    from pathlib import Path

    import kiro_crew

    doc = (Path(kiro_crew.__file__).parent / "docs" / "agent-spec-fields.md").read_text(
        encoding="utf-8"
    )
    assert "reason the\n   code does not support" not in doc
    assert "issues/12215" not in doc
    assert "the shared `no-reader`\n   reason (`RESOURCES_NO_READER`)" in doc


def test_the_spec_fields_doc_gives_goose_its_withheld_ruling():
    """Footnote 6 matches goose's real ``resources`` disposition."""
    from pathlib import Path

    import kiro_crew
    from kiro_crew.providers.mirrors import mirror_for
    from kiro_crew.providers.mirrors.base import Concern, Disposition

    assert mirror_for(ACP_BACKEND_GOOSE).rulings()[Concern.RESOURCES].disposition == (
        Disposition.WITHHELD
    )
    doc = (Path(kiro_crew.__file__).parent / "docs" / "agent-spec-fields.md").read_text(
        encoding="utf-8"
    )
    assert "`goose` rules it `withheld` too" in doc
    assert "`goose` rules it `no-channel`" not in doc


def test_the_unread_steering_notice_redacts_an_entry_before_cutting_it(
    agents_dir, notices, project, monkeypatch
):
    """A cut at 120 characters must not split a credential so it escapes redaction."""
    # The row's text is under test, not the match: keep the entry as if it matched.
    # The notice runs in chat_runner's namespace, so the stub goes there.
    monkeypatch.setattr(chat_runner, "entries_matching_a_file", lambda e, _p: list(e))
    secret = "Zq7xLw9pRt3vNk2sQ8"
    head = "file://https://alice:"
    entry = head + "a" * (120 - len(head) - len(secret)) + secret + "@example.com/x.md"
    _write_spec(agents_dir, "a1", resources=[entry])
    _prepare(_in(ACP_BACKEND_OPENCODE, project), "a1", is_new=True)
    (row,) = [t for t in notices if _UNREAD_STEERING in t]
    assert secret not in row
