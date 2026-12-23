"""A steering file Claude Code loads itself from the user's config directory arrives once.

``~/.claude/rules/*.md`` and ``~/.claude/CLAUDE.md`` reach a Claude Code session through
its ``user`` setting source. When one of them is, links to or imports a file of
``~/.kiro/steering``, Crew leaves its own copy out: at session start, after a compaction
and in a member's essentials. A layout Claude Code does not load whole, and any doubt
about it, keeps Crew's copy: a rule sent twice costs tokens, one sent never is lost.
A file linked or edited after the session started keeps Crew's copy too: Claude Code has
not read it. Driven through the real builder and a real Claude Code provider.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import plistlib
import sys
import threading
import types
from pathlib import Path

import member_essential_context_helpers
import pytest
import test_claude_shared_runtime as shared
from pinned_staging_helpers import _symlink_or_skip

from kiro_crew import platform_compat
from kiro_crew import steering_plan as plan
from kiro_crew.acp import agent_env, claude_settings_sources, client, client_claude_session
from kiro_crew.acp.claude_start_memory import user_memory_at_start
from kiro_crew.acp.harness import claude as claude_harness
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    EVENT_COMPACTION_STATUS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    PROVIDER_LABEL_CODEX,
    AcpEvent,
)
from kiro_crew.agent_sdk.provider_identity import PROVIDER_ACP, PROVIDER_CLAUDE_CODE
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard.handlers import chat_steering
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

RULE = "TEAM-RULE-71c3"
BODY = f"# Team rule\n\n{RULE}\n"
PATHS_BODY = f"---\npaths:\n  - '**/*.py'\n---\n{BODY}"
QUOTED_PATHS_BODY = f'---\n"paths": ["src/**/*.ts"]\n---\n{BODY}'
NO_MEMORY_ENV = "CLAUDE_CODE_DISABLE_CLAUDE_MDS"
BARE_ENV = "CLAUDE_CODE_SIMPLE"
SAFE_ENV = "CLAUDE_CODE_SAFE_MODE"
RESTRICTED_ENV = "CLAUDE_CODE_RESTRICTED"

harness = shared.harness
env = member_essential_context_helpers.env


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """The builders here make a ``SkillsLoader`` they never close: close it."""


@pytest.fixture(autouse=True)
def _no_host_claude_settings(tmp_path, _floor_monkeypatch):
    """The host's own Claude Code settings and environment decide nothing here."""
    _floor_monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    for name in (NO_MEMORY_ENV, BARE_ENV, SAFE_ENV, RESTRICTED_ENV, "CLAUDE_CODE_ENTRYPOINT"):
        _floor_monkeypatch.delenv(name, raising=False)
    # The walk above the project reaches the folders that hold pytest's own temp folder.
    read = claude_settings_sources.read_claude_settings_bytes

    def read_own(path, **kw):
        if not Path(path).is_relative_to(tmp_path.resolve()):
            raise FileNotFoundError(path)
        return read(path, **kw)

    _floor_monkeypatch.setattr(claude_settings_sources, "read_claude_settings_bytes", read_own)
    _floor_monkeypatch.setattr(
        platform_compat, "claude_code_managed_settings_dir", lambda: tmp_path / "managed"
    )
    _floor_monkeypatch.setattr(
        claude_settings_sources, "_MACOS_MANAGED_PREFERENCES", tmp_path / "preferences"
    )
    _floor_monkeypatch.setattr(
        claude_settings_sources, "_WINDOWS_POLICY_KEY", r"SOFTWARE\KiroCrewTest"
    )
    _floor_monkeypatch.setattr(claude_settings_sources, "_account_name", lambda: "me")
    _floor_monkeypatch.setattr("kiro_crew.sandbox.is_wsl", lambda: False)
    _floor_monkeypatch.setattr(plan, "_USER_MEMORY_READ_S", FALLBACK_TIMEOUT_SECS)
    _floor_monkeypatch.setattr(
        claude_harness, "_resolve_claude_code_executable", lambda: "/opt/claude"
    )


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An operator home whose agent spec declares no steering of its own."""
    home = tmp_path / "home"
    _write(home / ".kiro/agents/kirocrew.json", json.dumps({"name": "kirocrew", "resources": []}))
    (tmp_path / "project").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("KIRO_HOME", str(home / ".kiro"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _link(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    _symlink_or_skip(link, target)


def _linked_rule(home: Path, body: str = BODY) -> Path:
    """``~/.kiro/steering/team.md`` with ``~/.claude/rules/team.md`` linked to it."""
    steering = _write(home / ".kiro/steering/team.md", body)
    _link(home / ".claude/rules/team.md", steering)
    return steering


def _launch_env() -> dict[str, str]:
    return {**os.environ, **agent_env.agent_env_overlay()}


def _start_conversation(provider: AcpProvider) -> None:
    """What every ``session/new`` of a client does: read the files, build the envelope."""
    asyncio.run(provider._client._prepare_claude_held_asks())
    provider._client._claude_session_meta()


def _provider(project: Path, envelope: str = "default") -> AcpProvider:
    """A real Claude Code provider with a process launched in the current environment:
    ``"default"`` built an envelope with no ``settingSources``, ``"excluded"`` one with
    ``["user"]``, ``"none"`` built none yet."""
    provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE, work_dir=str(project), model="auto")
    if envelope == "excluded":
        provider._client._claude_local_settings_excluded = True
        provider._client._claude_inline_settings = {}
    launch = claude_harness.ClaudeLaunch()
    launch._session = provider._client
    launch.apply_spawn_env(_launch_env())
    provider._client._agent_version = client_claude_session.CLAUDE_ACP_TESTED_VERSION
    if envelope != "none":
        _start_conversation(provider)
    return provider


def _turn(
    tmp_path: Path,
    provider,
    *,
    fresh: bool = True,
    resumed: bool = False,
    reinject: bool | None = None,
    agent: str | None = None,
    label=PROVIDER_CLAUDE_CODE,
) -> str:
    builder = ContextBuilder(
        MemoryStore(tmp_path / "memory"), SkillsLoader(tmp_path / "skills"), bot_name="t"
    )
    message, _ = builder.build_message(
        "hello",
        fresh,
        "dashboard:claude",
        provider_type=label,
        project=str(tmp_path / "project"),
        needs_reinjection=not fresh if reinject is None else reinject,
        resumed=resumed,
        agent=agent,
        context_provider=provider,
    )
    return message


def _two_links(home, monkeypatch):
    target = _write(home / "dotfiles/team.md", BODY)
    _link(home / ".kiro/steering/team.md", target)
    _link(home / ".claude/rules/team.md", target)


def _steering_links_to_claude(home, monkeypatch):
    _link(home / ".kiro/steering/team.md", _write(home / ".claude/rules/team.md", BODY))


def _linked_folder(home, monkeypatch):
    steering = _write(home / ".kiro/steering/team.md", BODY)
    _link(home / ".claude/rules/shared", steering.parent)


def _subfolder(home, monkeypatch):
    _link(home / ".claude/rules/a/b/team.md", _write(home / ".kiro/steering/team.md", BODY))


def _config_dir(home, monkeypatch):
    _link(home / "cc/rules/team.md", _write(home / ".kiro/steering/team.md", BODY))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "cc"))


def _other_config_dir(home, monkeypatch):
    _linked_rule(home)
    (home / "cc").mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "cc"))


def _claude_md_import(home, monkeypatch):
    _write(home / ".kiro/steering/team.md", BODY)
    _write(home / ".claude/CLAUDE.md", "# Mine\n\n@~/.kiro/steering/team.md\n")


def _claude_md_link(home, monkeypatch):
    _link(home / ".claude/CLAUDE.md", _write(home / ".kiro/steering/team.md", BODY))


def _hard_link(home, monkeypatch):
    steering = _write(home / ".kiro/steering/team.md", BODY)
    (home / ".claude/rules").mkdir(parents=True)
    try:
        os.link(steering, home / ".claude/rules/team.md")
    except OSError:
        pytest.skip("this host cannot create a hard link")


def _same_text(home, monkeypatch):
    _write(home / ".kiro/steering/team.md", BODY)
    _write(home / ".claude/rules/team.md", BODY)


def _kept_in(folder: str):
    def build(home, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro/crew"))
        target = _write(home / folder / "team.md", BODY)
        _link(home / ".kiro/steering/team.md", target)
        _link(home / ".claude/rules/team.md", target)

    return build


def _through_a_masked_folder(home, monkeypatch):
    target = _write(home / "dotfiles/team.md", BODY)
    _link(home / ".docker/team.md", target)
    _link(home / ".kiro/steering/team.md", target)
    _link(home / ".claude/rules/team.md", home / ".docker/team.md")


def _config_in_a_masked_folder(home, monkeypatch):
    _link(home / ".docker/cc/rules/team.md", _write(home / ".kiro/steering/team.md", BODY))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".docker/cc"))


def _settings(payload: str):
    def build(home, monkeypatch):
        _linked_rule(home)
        _write(home / ".claude/settings.json", payload)

    return build


_MANAGED_ONLY = {
    "pluginConfigs": {
        "cc-plugin-agents-md@builtin": {"options": {"instructionFiles": "managed-only"}}
    }
}

#: Layout -> how many copies Crew sends. 0 only where Claude Code itself loads the file
#: whole; each was checked against the Claude Code CLI's own request.
_LAYOUTS = {
    "two-links": (_two_links, 0),
    "claude-links-to-steering": (lambda home, mp: _linked_rule(home), 0),
    "steering-links-to-claude": (_steering_links_to_claude, 0),
    "linked-folder": (_linked_folder, 0),
    "subfolder": (_subfolder, 0),
    "config-dir": (_config_dir, 0),
    "claude-md-import": (_claude_md_import, 0),
    "claude-md-link": (_claude_md_link, 0),
    "other-config-dir": (_other_config_dir, 1),
    "hard-link": (_hard_link, 1),
    "same-text": (_same_text, 1),
    "paths-rule": (lambda home, mp: _linked_rule(home, PATHS_BODY), 1),
    "quoted-paths-key": (lambda home, mp: _linked_rule(home, QUOTED_PATHS_BODY), 1),
    "excludes": (_settings(json.dumps({"claudeMdExcludes": ["**/team.md"]})), 1),
    "settings-env": (_settings(json.dumps({"env": {NO_MEMORY_ENV: "1"}})), 1),
    "settings-safe-mode": (_settings(json.dumps({"env": {SAFE_ENV: "1"}})), 1),
    "settings-config-dir": (_settings(json.dumps({"env": {"CLAUDE_CONFIG_DIR": "/x"}})), 1),
    "settings-entry-point": (
        _settings(json.dumps({"env": {"CLAUDE_CODE_ENTRYPOINT": "local-agent"}})),
        1,
    ),
    "other-settings": (_settings(json.dumps({"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}})), 0),
    # Crew's sandbox can hide both folders from the Claude Code process.
    "in-a-masked-folder": (_kept_in(".docker"), 1),
    "through-a-masked-folder": (_through_a_masked_folder, 1),
    "config-in-a-masked-folder": (_config_in_a_masked_folder, 1),
    "in-crews-data-home": (_kept_in(".kiro/crew/scratch/x"), 1),
    "managed-only": (_settings(json.dumps(_MANAGED_ONLY)), 1),
    "unreadable-settings": (_settings("{not json"), 1),
    "settings-not-an-object": (_settings("[]"), 1),
    "steering-only": (lambda home, mp: _write(home / ".kiro/steering/team.md", BODY), 1),
}


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-compaction"])
@pytest.mark.parametrize(("build", "copies"), list(_LAYOUTS.values()), ids=list(_LAYOUTS))
def test_crew_leaves_out_only_a_file_claude_code_loads_whole(
    home, tmp_path, monkeypatch, build, copies, fresh
):
    build(home, monkeypatch)
    _write(tmp_path / "project/.kiro/steering/other.md", "OTHER-RULE-0d2e")
    message = _turn(tmp_path, _provider(tmp_path / "project"), fresh=fresh)
    assert message.count(RULE) == copies
    assert message.count("OTHER-RULE-0d2e") == 1


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-compaction"])
@pytest.mark.parametrize("label", [PROVIDER_LABEL_CODEX, PROVIDER_ACP])
def test_a_linked_rule_changes_nothing_on_another_harness(home, tmp_path, label, fresh):
    steering = _write(home / ".kiro/steering/team.md", BODY)
    before = _turn(tmp_path, None, fresh=fresh, label=label)
    _link(home / ".claude/rules/team.md", steering)
    after = _turn(tmp_path, None, fresh=fresh, label=label)
    assert after.count(RULE) == before.count(RULE) == (label == PROVIDER_LABEL_CODEX)


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-compaction"])
def test_the_user_source_alone_is_enough(home, tmp_path, fresh):
    """The envelope that leaves the project's settings out still loads the user's rules."""
    _linked_rule(home)
    provider = _provider(tmp_path / "project", "excluded")
    assert provider.user_memory_loaded and not provider.loads_project_memory
    assert RULE not in _turn(tmp_path, provider, fresh=fresh)


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-compaction"])
def test_a_session_without_the_user_source_keeps_crews_copy(home, tmp_path, monkeypatch, fresh):
    _linked_rule(home)
    monkeypatch.setattr(client, "_CLAUDE_CREW_GOVERNED_SETTING_SOURCES", ("project", "local"))
    provider = _provider(tmp_path / "project", "excluded")
    assert provider.user_memory_loaded == frozenset()
    assert _turn(tmp_path, provider, fresh=fresh).count(RULE) == 1


@pytest.mark.parametrize("envelope", ["none", None], ids=["not-started", "no-provider"])
def test_no_evidence_keeps_crews_copy(home, tmp_path, envelope):
    _linked_rule(home)
    provider = envelope and _provider(tmp_path / "project", envelope)
    assert _turn(tmp_path, provider).count(RULE) == 1


def test_a_reset_of_the_process_clears_the_record(home, tmp_path):
    _linked_rule(home)
    provider = _provider(tmp_path / "project")
    assert len(provider.user_memory_loaded) == 1
    provider._client._reset_state()
    assert provider.user_memory_loaded == frozenset()


def _link_after(home: Path) -> None:
    _linked_rule(home)


def _edit_after(home: Path) -> None:
    _write(home / ".claude/rules/team.md", f"{BODY}\nOne line more.\n")


def _edit_and_restore_the_time(home: Path) -> None:
    rule = home / ".kiro/steering/team.md"
    before = rule.stat()
    _write(rule, BODY.replace("Team", "Crew"))
    os.utime(rule, ns=(before.st_atime_ns, before.st_mtime_ns))


def _put_the_link_back(home: Path) -> None:
    (home / ".claude/rules/team.md").unlink()
    _linked_rule(home)


def _put_the_folder_back(home: Path) -> None:
    rules = home / ".claude/rules"
    rules.rename(home / ".claude/off")
    (home / ".claude/off").rename(rules)


def _write_the_settings_again(home: Path) -> None:
    """The settings that left the rule out for a while are the old ones again."""
    _write(home / ".claude/settings.json", "{}")


def _write_the_linked_settings_again(home: Path) -> None:
    """The same, where ``settings.json`` is a link into a folder of dotfiles."""
    _write(home / "dotfiles/settings.json", "{}")


def _let_the_file_clock_move(tmp_path: Path) -> None:
    """Return once a file changed now gets a later time than every change before the call."""
    first = _write(tmp_path / "clock", "").stat().st_ctime_ns
    for _ in range(1_000_000):
        if _write(tmp_path / "clock", "").stat().st_ctime_ns > first:
            return
    pytest.fail("the filesystem's clock did not move")


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="Windows keeps no time of last change")
@pytest.mark.parametrize(
    "change",
    [
        _edit_and_restore_the_time,
        _put_the_link_back,
        _put_the_folder_back,
        _write_the_settings_again,
        _write_the_linked_settings_again,
    ],
)
def test_a_rule_taken_out_and_put_back_keeps_crews_copy(home, tmp_path, change):
    """A compaction in between read the folder without it, and nothing else would tell."""
    _linked_rule(home)
    if change is _write_the_linked_settings_again:
        change(home)
        _link(home / ".claude/settings.json", home / "dotfiles/settings.json")
    else:
        _write_the_settings_again(home)
    provider = _provider(tmp_path / "project")
    assert RULE not in _turn(tmp_path, provider, fresh=False)
    _let_the_file_clock_move(tmp_path)
    change(home)
    assert _turn(tmp_path, provider, fresh=False).count(RULE) == 1


@pytest.mark.parametrize("change", [_link_after, _edit_after])
def test_a_rule_changed_after_the_start_keeps_crews_copy(home, tmp_path, change):
    """Claude Code reads its rules at a session's start, so it has not seen the change."""
    if change is _edit_after:
        _linked_rule(home)
    else:
        _write(home / ".claude/rules/other.md", "# Other\n")
    provider = _provider(tmp_path / "project")
    assert provider.user_memory_loaded
    change(home)
    assert _turn(tmp_path, provider, fresh=False).count(RULE) == 1


def _native_session(project: Path) -> AcpProvider:
    """A process that serves the one native conversation these resumes share."""
    provider = _provider(project)
    provider._client._session_id = "native-1"
    return provider


def _deliver(provider: AcpProvider, message: str, *, lands: bool = True, compacts=False) -> None:
    """Send *message* as a turn does; a turn that fails or compacts vouches for nothing."""

    async def send(_message):
        if compacts:
            yield AcpEvent(kind=EVENT_COMPACTION_STATUS)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn" if lands else "error")

    async def run():
        async for _event in provider.essential_delivery.stream(message, send, lambda: 1):
            pass

    asyncio.run(run())


def _resumed(tmp_path: Path, provider: AcpProvider) -> str:
    return _turn(tmp_path, provider, resumed=True)


def _warm(tmp_path: Path, provider: AcpProvider) -> str:
    return _turn(tmp_path, provider, fresh=False, reinject=False)


def _unlink_the_rule(home: Path) -> None:
    (home / ".claude/rules/team.md").unlink()


def _exclude_the_rule(home: Path) -> None:
    _write(home / ".claude/settings.json", '{"claudeMdExcludes": ["**/team.md"]}')


@pytest.mark.parametrize("change", [_unlink_the_rule, _exclude_the_rule])
def test_a_resume_that_no_longer_loads_the_rule_brings_crews_copy(home, tmp_path, change):
    """The restored history went without it, and the new process does not read it."""
    _linked_rule(home)
    provider = _native_session(tmp_path / "project")
    started = _turn(tmp_path, provider)
    assert RULE not in started
    _deliver(provider, started)

    change(home)
    provider = _native_session(tmp_path / "project")
    message = _resumed(tmp_path, provider)
    assert message.count(RULE) == 1
    assert "the steering is re-sent" in message
    _deliver(provider, message)

    # The history holds it now, so the next resume sends nothing again.
    assert RULE not in _resumed(tmp_path, _native_session(tmp_path / "project"))


def test_a_resume_that_still_loads_the_rule_sends_no_steering(home, tmp_path):
    _linked_rule(home)
    _write(home / ".kiro/steering/own.md", "# Own\n\nOnly Crew has this one.\n")
    provider = _native_session(tmp_path / "project")
    started = _turn(tmp_path, provider)
    assert "Only Crew has this one." in started
    _deliver(provider, started)
    message = _resumed(tmp_path, _native_session(tmp_path / "project"))
    assert RULE not in message and "Only Crew has this one." not in message


def test_a_members_resume_brings_the_project_memory_nothing_loads_now(env):
    """The essentials do not hold the project's ``CLAUDE.md``, only the session start did."""
    home = Path.home()
    rule = _write(home / "notes/team.md", BODY)
    _link(home / ".claude/rules/team.md", rule)
    _link(env.project / "CLAUDE.md", rule)

    def session():
        provider = _provider(env.project, "excluded")
        provider._client._session_id = "native-1"
        return provider

    provider = session()
    started = _member_turn(env, provider, fresh=True)
    assert "[V2 ESSENTIAL CONTEXT" in started and RULE not in started
    _deliver(provider, started)
    assert RULE not in _member_turn(env, session(), fresh=True, resumed=True)

    _unlink_the_rule(home)
    provider = session()
    message = _member_turn(env, provider, fresh=True, resumed=True)
    assert message.count(RULE) == 1
    _deliver(provider, message)
    assert RULE not in _member_turn(env, session(), fresh=True, resumed=True)


def test_the_steering_is_sent_until_a_turn_lands_with_it(home, tmp_path):
    """The first turn of a resume can fail, or never go out before another prompt does."""
    _linked_rule(home)
    provider = _native_session(tmp_path / "project")
    _deliver(provider, _turn(tmp_path, provider))
    _unlink_the_rule(home)

    provider = _native_session(tmp_path / "project")
    assert _resumed(tmp_path, provider).count(RULE) == 1
    _deliver(provider, "/context")
    message = _warm(tmp_path, provider)
    assert message.count(RULE) == 1
    _deliver(provider, message, lands=False)
    message = _warm(tmp_path, provider)
    assert message.count(RULE) == 1
    _deliver(provider, f"[Hook context]\n\n{message}")
    assert RULE not in _warm(tmp_path, provider)
    assert RULE not in _resumed(tmp_path, _native_session(tmp_path / "project"))


@pytest.mark.parametrize("turn", [None, {"lands": False}, {"compacts": True}])
def test_a_resume_with_no_record_brings_the_steering(home, tmp_path, turn):
    """A gateway restart, a turn that failed and one that compacted leave none."""
    _linked_rule(home)
    provider = _native_session(tmp_path / "project")
    started = _turn(tmp_path, provider)
    if turn is not None:
        _deliver(provider, started, **turn)
    _unlink_the_rule(home)
    assert _resumed(tmp_path, _native_session(tmp_path / "project")).count(RULE) == 1


def test_a_failed_read_before_the_start_keeps_crews_copy(home, tmp_path, monkeypatch):
    _linked_rule(home)

    def fail(_project):
        raise OSError("disk")

    with monkeypatch.context() as patched:
        patched.setattr(plan, "claude_user_memory_stamps", fail)
        provider = _provider(tmp_path / "project")
    assert _turn(tmp_path, provider).count(RULE) == 1


@pytest.mark.parametrize("loads", [frozenset({"1:2:/a b", "3:4:/c"}), frozenset()])
def test_a_shared_runtime_session_reports_its_own_record(harness, tmp_path, loads):
    plane = shared._Plane({"sessionId": "s-1", "modes": {"currentModeId": "default"}})
    runtime = shared._claude_runtime(plane)
    session = asyncio.run(runtime.create_session(cwd=str(tmp_path), agent="kirocrew"))
    runtime._session_harness_states["s-1"]._claude_user_memory_loaded = loads
    runtime._agent_version = client_claude_session.CLAUDE_ACP_TESTED_VERSION
    try:
        provider = AcpProvider.__new__(AcpProvider)
        provider._client = AcpSessionProvider(session, runtime)
        assert provider.user_memory_loaded == loads
    finally:
        asyncio.run(runtime.terminate_session("s-1"))


@pytest.mark.parametrize(("value", "loaded"), [("", True), ("1", False), ("0", False)])
@pytest.mark.parametrize("where", ["gateway", "agent-env"])
@pytest.mark.parametrize("name", [NO_MEMORY_ENV, BARE_ENV, SAFE_ENV, RESTRICTED_ENV])
def test_a_no_memory_variable_keeps_crews_copy_when_it_has_a_value(
    home, monkeypatch, name, where, value, loaded
):
    steering = _linked_rule(home)
    if where == "gateway":
        monkeypatch.setenv(name, value)
    else:
        monkeypatch.setattr("kiro_crew.acp.agent_env.agent_env_overlay", lambda: {name: value})
    assert (steering.resolve() in plan.claude_user_memory_files(None)) is loaded


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "after-compaction"])
@pytest.mark.parametrize(
    ("launched", "now", "copies"),
    [({NO_MEMORY_ENV: "1"}, {}, 1), ({BARE_ENV: "1"}, {}, 1), ({}, {NO_MEMORY_ENV: "1"}, 0)],
    ids=["turned-off-then-removed", "bare-then-removed", "turned-off-later"],
)
def test_a_reused_process_answers_for_the_environment_it_was_launched_with(
    home, tmp_path, monkeypatch, launched, now, copies, fresh
):
    """A pooled worker takes its next task on the same process, whatever ``agent.env``
    says by then."""
    _linked_rule(home)
    monkeypatch.setattr(agent_env, "agent_env_overlay", lambda: dict(launched))
    provider = _provider(tmp_path / "project")
    monkeypatch.setattr(agent_env, "agent_env_overlay", lambda: dict(now))
    _start_conversation(provider)
    assert _turn(tmp_path, provider, fresh=fresh).count(RULE) == copies


@pytest.mark.parametrize("variable", ["CLAUDE_CONFIG_DIR", "HOME"])
def test_a_relative_config_directory_keeps_crews_copy(home, tmp_path, monkeypatch, variable):
    """Claude Code resolves it from its own working directory, not the gateway's."""
    _linked_rule(home)
    monkeypatch.chdir(tmp_path)
    if variable == "HOME":
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("home")))
    else:
        monkeypatch.setenv(variable, "home/.claude")
    assert not _provider(tmp_path / "project").user_memory_loaded


def test_a_relative_home_keeps_crews_copy_of_an_import(home, tmp_path, monkeypatch):
    """``~/`` in an import is that home, whatever the config directory says."""
    _claude_md_import(home, monkeypatch)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.chdir(tmp_path)
    assert _provider(tmp_path / "project").user_memory_loaded
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("home")))
    assert not _provider(tmp_path / "project").user_memory_loaded


@pytest.mark.parametrize("entry, loaded", [("local-agent", False), ("cli", True)])
def test_the_entry_point_that_follows_no_link_keeps_crews_copy(
    home, tmp_path, monkeypatch, entry, loaded
):
    _linked_rule(home)
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entry)
    assert bool(_provider(tmp_path / "project").user_memory_loaded) is loaded


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("_sandbox_hidden_dirs", ("/srv/other",)),
        ("_agent_version", "0.83.0"),
        ("_agent_version", ""),
    ],
    ids=["folders-hidden", "old-adapter", "no-adapter-version"],
)
@pytest.mark.parametrize("shares", [False, True], ids=["own-process", "shared-process"])
def test_a_process_that_may_not_load_the_files_keeps_crews_copy(
    home, tmp_path, harness, shares, field, value
):
    _linked_rule(home)
    provider = _provider(tmp_path / "project")
    process = provider._client
    if shares:
        process = shared._claude_runtime(shared._Plane({"sessionId": "s-1"}))
        process._agent_version = client_claude_session.CLAUDE_ACP_TESTED_VERSION
        stamps = provider._client.user_memory_stamps()
        provider._client = AcpSessionProvider.__new__(AcpSessionProvider)
        provider._client._runtime = process
        provider._client._harness_state_text = lambda _name: stamps
    assert provider.user_memory_loaded
    setattr(process, field, value)
    assert provider.user_memory_loaded == frozenset()


def test_wsl_keeps_crews_copy(home, monkeypatch):
    """The Windows side's policy can reach WSL, and Crew does not read it."""
    steering = _linked_rule(home).resolve()
    assert steering in plan.claude_user_memory_files(None)
    monkeypatch.setattr("kiro_crew.sandbox.is_wsl", lambda: True)
    assert plan.claude_user_memory_files(None) == frozenset()


@pytest.mark.parametrize(
    ("launched", "loads"),
    [
        (None, False),
        ({}, True),
        ({NO_MEMORY_ENV: "1"}, False),
        ({"CLAUDE_CONFIG_DIR": "/x"}, False),
    ],
    ids=["not-recorded", "loads", "turned-off", "another-config-dir"],
)
def test_a_session_on_a_shared_process_answers_for_that_process(
    home, tmp_path, harness, launched, loads
):
    _linked_rule(home)
    project = tmp_path / "project"

    async def run():
        state = await shared._prepared_for_envelope(harness, project)
        try:
            # A process may start, or start again, after the session was prepared.
            if launched is not None:
                harness.apply_spawn_env({**_launch_env(), **launched})
            harness.session_meta(state, [])
            return state.user_memory_loaded
        finally:
            await harness.end_session(state)

    assert bool(asyncio.run(run())) is loads


@pytest.mark.parametrize(
    "name",
    [
        "home/.claude/remote-settings.json",
        "project/.claude/settings.json",
        "project/.claude/settings.local.json",
        ".claude/settings.local.json",
        "managed/managed-settings.json",
        "managed/managed-settings.d/10-team.json",
    ],
)
def test_every_settings_file_that_can_exclude_a_rule_is_read(home, tmp_path, name):
    steering = _linked_rule(home).resolve()
    project = str(tmp_path / "project")
    assert steering in plan.claude_user_memory_files(project)
    _write(tmp_path / name, json.dumps({"claudeMdExcludes": ["**/team.md"]}))
    assert plan.claude_user_memory_files(project) == frozenset()


#: A policy an organization delivers -> whether Claude Code may then miss a user rule.
_POLICIES = {
    "excludes": ({"claudeMdExcludes": ["**/team.md"]}, True),
    "env": ({"env": {NO_MEMORY_ENV: "1"}}, True),
    "helper": ({"policyHelper": {"path": "/opt/policy"}}, True),
    "unreadable": (None, True),
    "unrelated": ({"cleanupPeriodDays": 20}, False),
}


@pytest.mark.parametrize(("policy", "withheld"), list(_POLICIES.values()), ids=list(_POLICIES))
@pytest.mark.parametrize("folder", ["preferences", "preferences/me"])
def test_a_macos_policy_that_can_exclude_a_rule_keeps_crews_copy(
    home, tmp_path, monkeypatch, folder, policy, withheld
):
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    steering = _linked_rule(home).resolve()
    assert steering in plan.claude_user_memory_files(None)
    plist = tmp_path / folder / "com.anthropic.claudecode.plist"
    plist.parent.mkdir(parents=True)
    plist.write_bytes(b"<plist" if policy is None else plistlib.dumps(policy))
    assert (steering not in plan.claude_user_memory_files(None)) is withheld


@pytest.mark.parametrize(("account", "loaded"), [("me", True), ("", False)])
def test_a_macos_policy_of_another_account_does_not_count(
    home, tmp_path, monkeypatch, account, loaded
):
    """Only an account with no name keeps Crew's copy: its own policy cannot be found."""
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(claude_settings_sources, "_account_name", lambda: account)
    steering = _linked_rule(home).resolve()
    plist = tmp_path / "preferences/someone/com.anthropic.claudecode.plist"
    plist.parent.mkdir(parents=True)
    plist.write_bytes(plistlib.dumps({"claudeMdExcludes": ["**/team.md"]}))
    assert (steering in plan.claude_user_memory_files(None)) is loaded


@pytest.mark.parametrize(("policy", "withheld"), list(_POLICIES.values()), ids=list(_POLICIES))
@pytest.mark.parametrize("hive", ["machine", "user"])
def test_a_windows_policy_that_can_exclude_a_rule_keeps_crews_copy(
    monkeypatch, hive, policy, withheld
):
    values: dict[str, str] = {}

    class Key:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self.name

        def __exit__(self, *_exc):
            return False

    def query(name, value):
        assert value == "Settings"
        if name not in values:
            raise FileNotFoundError(name)
        return values[name], 1

    registry = types.SimpleNamespace(
        HKEY_LOCAL_MACHINE="machine",
        HKEY_CURRENT_USER="user",
        OpenKey=lambda name, _path: Key(name),
        QueryValueEx=query,
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert not claude_settings_sources._device_policy_withholds_user_memory()
    values[hive] = "{not json" if policy is None else json.dumps(policy)
    assert claude_settings_sources._device_policy_withholds_user_memory() is withheld


@pytest.mark.parametrize(
    ("memory", "loaded"),
    [
        ("@~/.kiro/steering/team.md\n", True),
        ("# Mine\n\n@~/.kiro/steering/other.md\n@~/.kiro/steering/team.md\n\nText.\n", True),
        ("Write `@~/.kiro/steering/team.md`.\n", False),
        ("```\n@~/.kiro/steering/team.md\n```\n", False),
        ("```\ncode\n\n@~/.kiro/steering/team.md\n\n```\n", False),
        ("    @~/.kiro/steering/team.md\n", False),
        ("An example:\n\n    @~/.kiro/steering/team.md\n", False),
        ("<!--\n\n@~/.kiro/steering/team.md\n\n-->\n", False),
        ("[a]: /b\n@~/.kiro/steering/team.md\n", False),
        ("---\nname: x\n\n@~/.kiro/steering/team.md\n\n---\n", False),
        ("See @~/.kiro/steering/team.md for the rules.\n", False),
    ],
)
def test_only_an_import_alone_on_its_line_counts(home, memory, loaded):
    """Claude Code expands no import in code, a comment, a link title or front matter;
    one inside other text may be any of those, so it does not count."""
    steering = _write(home / ".kiro/steering/team.md", BODY)
    _write(home / ".claude/CLAUDE.md", memory)
    assert (steering.resolve() in plan.claude_user_memory_files(None)) is loaded


def test_a_relative_import_counts_only_where_its_folder_is_certain(home):
    """Beside a real file it is that folder; a linked file could mean either folder."""
    team = _write(home / ".claude/team.md", BODY)
    _write(home / ".claude/CLAUDE.md", "@team.md\n")
    assert team.resolve() in plan.claude_user_memory_files(None)
    (home / ".claude/CLAUDE.md").unlink()
    _link(home / ".claude/CLAUDE.md", _write(home / "dotfiles/CLAUDE.md", "@team.md\n"))
    beside = _write(home / "dotfiles/team.md", BODY)
    assert not {team.resolve(), beside.resolve()} & plan.claude_user_memory_files(None)


@pytest.mark.parametrize("name", ["../team.md", "shared/../team.md", "~/x/../team.md"])
def test_an_import_with_a_parent_step_keeps_crews_copy(home, name):
    """Claude Code takes ``..`` off the path as written, so past a link it may reach
    another file than the disk does."""
    for folder in (home, home / ".claude"):
        _write(folder / "team.md", BODY)
    for folder in (home / "x", home / ".claude/shared"):
        folder.mkdir()
    memory = _write(home / ".claude/CLAUDE.md", f"@{name}\n")
    assert plan.claude_user_memory_files(None) == {memory.resolve()}


def test_a_rule_past_a_bound_keeps_crews_copy(home, monkeypatch):
    steering = _linked_rule(home).resolve()
    assert steering in plan.claude_user_memory_files(None)
    monkeypatch.setattr(plan, "_CLAUDE_MEMORY_READ_BYTES", len(BODY) - 1)
    assert steering not in plan.claude_user_memory_files(None)


def test_the_rules_walk_is_bounded_and_ends_on_a_link_loop(home, monkeypatch):
    rules = home / ".claude/rules"
    for number in range(8):
        _write(rules / f"{number}.md", f"rule {number}\n")
    _link(rules / "loop", rules)
    monkeypatch.setattr(plan, "_CLAUDE_IMPORT_TARGETS", 4)
    # ``CLAUDE.md`` takes one of the four places.
    assert len(plan.claude_user_memory_files(None)) == 3


@pytest.mark.parametrize("ring", [("x.md",), ("a.md", "b.md"), ("x",), ("a", "b")])
def test_links_that_go_in_a_circle_end_the_walk(home, ring):
    rules = home / ".claude/rules"
    kept = _write(rules / "own.md", "rule\n")
    for name, target in zip(ring, ring[1:] + ring[:1]):
        _link(rules / name, rules / target)
    assert plan._local_canonical(rules / ring[0], ()) is None
    assert plan.claude_user_memory_files(None) == {kept.resolve()}


@pytest.mark.parametrize("fresh", [True, False])
def test_a_named_agents_project_memory_leaves_out_a_loaded_rule(home, tmp_path, fresh):
    """Crew sends the project's ``CLAUDE.md`` when the session leaves the ``project``
    source out; as a link to a rule Claude Code loaded, it is that rule again."""
    _linked_rule(home)
    _link(tmp_path / "project/CLAUDE.md", home / ".kiro/steering/team.md")
    provider = _provider(tmp_path / "project", "excluded")
    assert provider.user_memory_loaded
    assert RULE not in _turn(tmp_path, provider, fresh=fresh, agent="reviewer")
    (home / ".claude/rules/team.md").unlink()
    assert _turn(tmp_path, provider, fresh=fresh, agent="reviewer").count(RULE) == 1


def test_a_link_to_a_folder_above_ends_the_walk(home):
    kept = _write(home / ".claude/rules/a/own.md", "rule\n")
    _link(home / ".claude/rules/a/up", home / ".claude/rules")
    assert plan.claude_user_memory_files(None) == {kept.resolve()}


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_never_waited_on(home):
    """As a rule, as an import and as the settings file: no writer ever opens them."""
    kept = _write(home / ".claude/rules/own.md", f"@{home}/pipe\n")
    os.mkfifo(home / ".claude/rules/rule.md")
    os.mkfifo(home / "pipe")
    assert plan.claude_user_memory_files(None) == {kept.resolve()}
    os.mkfifo(home / ".claude/settings.json")
    assert plan.claude_user_memory_files(None) == frozenset()
    assert not plan._late_reads


def test_a_large_folder_is_not_read_whole(home, monkeypatch):
    """Names that are no rule count too."""
    rules = home / ".claude/rules"
    for number in range(8):
        _write(rules / f"{number}.txt", "not a rule\n")
    looked, scandir = [], os.scandir

    @contextlib.contextmanager
    def counted(path):
        with scandir(path) as entries:
            yield (looked.append(entry.name) or entry for entry in entries)

    def scan(path="."):
        return counted(path) if str(path) == str(rules.resolve()) else scandir(path)

    monkeypatch.setattr(plan.os, "scandir", scan)
    monkeypatch.setattr(plan, "_CLAUDE_RULES_ENTRIES", 3)
    assert plan.claude_user_memory_files(None) == frozenset()
    assert len(looked) == 4


def test_a_disk_that_does_not_answer_holds_one_read_and_keeps_crews_copy(
    home, tmp_path, monkeypatch
):
    _linked_rule(home)
    provider = _provider(tmp_path / "project")
    answers, whole_text = threading.Event(), plan._claude_whole_text

    def wait(path, masks):
        assert answers.wait(FALLBACK_TIMEOUT_SECS)
        return whole_text(path, masks)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(plan, "_claude_whole_text", wait)
            # The read waits on an event set below, so it is late at any limit.
            patched.setattr(plan, "_USER_MEMORY_READ_S", 0.01)  # flake-ok: an event decides
            assert _turn(tmp_path, provider).count(RULE) == 1
            [late] = plan._late_reads
            assert _turn(tmp_path, provider).count(RULE) == 1
            assert not asyncio.run(user_memory_at_start(tmp_path / "project"))
            assert plan._late_reads == [late]
    finally:
        answers.set()
        for reader in list(plan._late_reads):
            reader.join(FALLBACK_TIMEOUT_SECS)
    assert RULE not in _turn(tmp_path, provider)


def test_no_thread_for_the_read_keeps_crews_copy(home, tmp_path, monkeypatch):
    _linked_rule(home)
    provider = _provider(tmp_path / "project")

    def refuse(_thread):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(plan.threading.Thread, "start", refuse)
        assert plan.claude_user_memory_stamps(str(tmp_path / "project")) == {}
        assert _turn(tmp_path, provider).count(RULE) == 1
    assert RULE not in _turn(tmp_path, provider)


def test_the_scan_takes_no_more_names_or_imports_than_its_bound(home, monkeypatch):
    """Both sources never end here, so a scan that collected one first would not return."""
    team = _write(home / ".kiro/steering/team.md", BODY)
    rule = _write(home / ".claude/rules/a.md", "# A\n")
    monkeypatch.setattr(plan, "_CLAUDE_IMPORT_TARGETS", 4)
    monkeypatch.setattr(plan, "_claude_user_rules", lambda *_: itertools.repeat((rule, 0)))
    monkeypatch.setattr(
        plan, "_standalone_claude_imports", lambda _holder, _text: itertools.repeat(team)
    )
    assert plan.claude_user_memory_files(None) == {rule.resolve(), team.resolve()}


@pytest.mark.parametrize("network", [False, True], ids=["refused", "network-path"])
def test_a_folder_link_the_path_gate_refuses_is_never_opened(home, tmp_path, monkeypatch, network):
    share = tmp_path / "share"
    _write(share / "team.md", BODY)
    _link(home / ".claude/rules/share", share)
    own = _write(home / ".claude/rules/own.md", "# Own\n").resolve()
    gate, scandir, opened = plan.validate_file_path, os.scandir, []

    def screen(raw, **kw):
        answer = gate(raw, **kw)
        if answer is None or not Path(answer).is_relative_to(share.resolve()):
            return answer
        return "//server/share" if network else None

    def scan(path="."):
        opened.append(str(path))
        return scandir(path)

    monkeypatch.setattr(plan, "validate_file_path", screen)
    monkeypatch.setattr(plan.os, "scandir", scan)
    assert plan.claude_user_memory_files(None) == {own}
    inside = [path for path in opened if Path(path).is_relative_to(tmp_path.resolve())]
    assert [Path(path).name for path in inside if "managed" not in Path(path).name] == ["rules"]


def test_a_failed_read_keeps_crews_copy(home, tmp_path, monkeypatch):
    _linked_rule(home)

    def fail(*_):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(plan, "_claude_whole_text", fail)
    assert plan.claude_user_memory_files(None) == frozenset()
    assert _turn(tmp_path, _provider(tmp_path / "project")).count(RULE) == 1


def _rows(tmp_path: Path, slot: _ChatSlot, provider) -> dict[str, tuple[str, str, str]]:
    rows = chat_steering._plan_for_provider(
        provider, slot, "main", str(tmp_path / "project"), (), PROVIDER_CLAUDE_CODE, False
    )
    return {row["name"]: (row["reaches"], row["reason"], row["switch"]) for row in rows}


def test_the_panel_says_claude_code_loads_the_file(home, tmp_path):
    """A live chat: no switch for the file Claude Code loads, one for Crew's own."""
    _linked_rule(home)
    _write(home / ".kiro/steering/other.md", "# Other\n")
    provider = _provider(tmp_path / "project")
    assert _rows(tmp_path, _ChatSlot("main"), provider) == {
        "team.md": (plan.REACHES_HARNESS, plan.REASON_HARNESS_NATIVE, plan.SWITCH_UNAVAILABLE),
        "other.md": (plan.REACHES_YES, "", plan.SWITCH_ON),
    }


def test_the_panel_keeps_the_switch_of_a_rule_linked_after_the_start(home, tmp_path):
    """Crew still sends it, so a person can still switch it off and on."""
    steering = _write(home / ".kiro/steering/team.md", BODY)
    provider = _provider(tmp_path / "project")
    _link(home / ".claude/rules/team.md", steering)
    assert _rows(tmp_path, _ChatSlot("main"), provider) == {
        "team.md": (plan.REACHES_YES, "", plan.SWITCH_ON)
    }


def test_the_panel_offers_no_empty_switch_before_the_session_starts(home, tmp_path):
    _linked_rule(home)
    _write(home / ".kiro/steering/other.md", "# Other\n")
    assert _rows(tmp_path, _ChatSlot("main"), None) == {
        "team.md": (plan.REACHES_YES, "", plan.SWITCH_NONE),
        "other.md": (plan.REACHES_YES, "", plan.SWITCH_ON),
    }


def test_the_panel_keeps_the_row_of_a_declared_guide_claude_code_loads(home, tmp_path):
    """A guide outside both steering trees has no row but the one its load gives it."""
    guide = _write(home / "guides/style.md", BODY)
    spec = {"name": "kirocrew", "resources": [f"file://{guide}"]}
    _write(home / ".kiro/agents/kirocrew.json", json.dumps(spec))
    _link(home / ".claude/rules/style.md", guide)
    provider = _provider(tmp_path / "project")
    assert _turn(tmp_path, provider).count(RULE) == 0
    assert _rows(tmp_path, _ChatSlot("main"), provider)["style.md"] == (
        plan.REACHES_HARNESS,
        plan.REASON_HARNESS_NATIVE,
        plan.SWITCH_UNAVAILABLE,
    )


def test_the_panel_of_a_named_agent_says_claude_code_loads_the_file(home, tmp_path):
    _linked_rule(home)
    _write(home / ".kiro/agents/reviewer.json", json.dumps({"name": "reviewer", "resources": []}))
    slot = _ChatSlot("main", agent="reviewer")
    rows = _rows(tmp_path, slot, _provider(tmp_path / "project"))
    assert rows["team.md"][:2] == (plan.REACHES_HARNESS, plan.REASON_HARNESS_NATIVE)


def test_the_panel_of_a_member_chat_says_claude_code_loads_the_file(home, tmp_path):
    _linked_rule(home)
    _write(home / ".kiro/steering/other.md", "# Other\n")
    slot = _ChatSlot("main", mode="member", agent="writer")
    rows = _rows(tmp_path, slot, _provider(tmp_path / "project"))
    assert rows["team.md"][0] == plan.REACHES_HARNESS
    assert rows["other.md"][0] == plan.REACHES_BRIEFING


def _member_turn(env, provider, *, fresh: bool, resumed: bool = False) -> str:
    message, _ = env.builder.build_message(
        "hello",
        fresh,
        "dashboard:private",
        memory_store=env.store,
        member=env.member,
        agent="writer-template",
        project=str(env.project),
        resumed=resumed,
        needs_reinjection=False,
        context_provider=provider,
    )
    return message


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "warm"])
def test_a_member_gets_the_guide_once_and_keeps_every_core_document(env, fresh):
    """Two guides the user's Claude rules link to are left out, a steering file and a
    declared one; the persona stays, and so does ``SOUL.md``, linked there too."""
    home = Path.home()
    _linked_rule(home)
    _write(home / ".kiro/steering/other.md", "OTHER-RULE-0d2e")
    for name in ("SOUL.md", "declared-guide.md"):
        _link(home / ".claude/rules" / name.lower(), env.project / name)
    message = _member_turn(env, _provider(env.project), fresh=fresh)
    assert "[V2 ESSENTIAL CONTEXT" in message
    assert RULE not in message
    assert "Declared guide: examples must be reproducible." not in message
    for kept in (
        "OTHER-RULE-0d2e",
        "Bound Soul: preserve the user's voice.",
        "Project Soul: write with empathy.",
    ):
        assert message.count(kept) == 1, kept


def test_a_member_keeps_a_guide_linked_while_its_session_runs(env):
    """The essentials are built every turn, and Claude Code loads the link only at a start."""
    home = Path.home()
    _write(home / ".claude/rules/other.md", "# Other\n")
    provider = _provider(env.project)
    assert provider.user_memory_loaded
    _linked_rule(home)
    assert _member_turn(env, provider, fresh=False).count(RULE) == 1


@pytest.mark.parametrize("envelope", ["none", "default"])
def test_a_member_keeps_a_guide_claude_code_does_not_load(env, envelope):
    home = Path.home()
    if envelope == "none":
        _linked_rule(home)
    else:
        _write(home / ".kiro/steering/team.md", BODY)
    message = _member_turn(env, _provider(env.project, envelope), fresh=True)
    assert message.count(RULE) == 1
