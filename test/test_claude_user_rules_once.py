"""A steering file Claude Code loads itself from the user's config directory arrives once.

``~/.claude/rules/*.md`` reaches a Claude Code session through its ``user`` setting
source. When the same file is directly in ``~/.kiro/steering`` too, Crew leaves its own
copy out: at session start, after a compaction and in a member's essentials. A layout Claude Code does not load whole, and any doubt
about it, keeps Crew's copy: a rule sent twice costs tokens, one sent never is lost.
A file linked or edited after the session started keeps Crew's copy too: Claude Code has
not read it. Driven through the real builder and a real Claude Code provider.
"""

from __future__ import annotations

import asyncio
import io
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

from kiro_crew import essential_delivery, platform_compat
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
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard.handlers import chat_steering
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.history import ConversationLog
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

RULE = "TEAM-RULE-71c3"
BODY = f"# Team rule\n\n{RULE}\n"
PATHS_BODY = f"---\npaths:\n  - '**/*.py'\n---\n{BODY}"
QUOTED_PATHS_BODY = f'---\n"paths": ["src/**/*.ts"]\n---\n{BODY}'
ESCAPED_PATHS_BODY = f'---\n"p\\x61ths": ["src/**/*.ts"]\n---\n{BODY}'
NO_MEMORY_ENV = "CLAUDE_CODE_DISABLE_CLAUDE_MDS"
BARE_ENV = "CLAUDE_CODE_SIMPLE"
SAFE_ENV = "CLAUDE_CODE_SAFE_MODE"
RESTRICTED_ENV = "CLAUDE_CODE_RESTRICTED"
PROGRAM_ENV = "CLAUDE_CODE_EXECUTABLE"

harness = shared.harness
env = member_essential_context_helpers.env


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """The builders here make a ``SkillsLoader`` they never close: close it."""


@pytest.fixture(autouse=True)
def _no_host_claude_settings(tmp_path, _floor_monkeypatch):
    """The host's own Claude Code settings and environment decide nothing here."""
    _floor_monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    names = (NO_MEMORY_ENV, BARE_ENV, SAFE_ENV, RESTRICTED_ENV, "CLAUDE_CODE_ENTRYPOINT")
    for name in (*names, PROGRAM_ENV):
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
    program = tmp_path / "claude-program"
    program.write_bytes(b"\x7fELF")
    _floor_monkeypatch.setattr(
        claude_harness, "_resolve_claude_code_executable", lambda: str(program)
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


def _link(link: Path, target: Path | str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    _symlink_or_skip(link, target)


def _link_as_written(link: Path, target: str) -> None:
    """A link that holds the text *target*. Windows can clean the text as it makes one."""
    _link(link, target)
    held = platform_compat.strip_extended_length_prefix(os.readlink(link))
    if held.replace("\\", "/") != target.replace("\\", "/"):
        pytest.skip("this host cleans the text of a link")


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


def _rules_folder_link(home, monkeypatch):
    _link(home / "dotfiles/rules/team.md", _write(home / ".kiro/steering/team.md", BODY))
    _link(home / ".claude/rules", home / "dotfiles/rules")


def _claude_folder_link(home, monkeypatch):
    _link(home / "dotfiles/claude/rules/team.md", _write(home / ".kiro/steering/team.md", BODY))
    _link(home / ".claude", home / "dotfiles/claude")


def _steering_folder_link(home, monkeypatch):
    _link(home / ".claude/rules/team.md", _write(home / "dotfiles/steering/team.md", BODY))
    _link(home / ".kiro/steering", home / "dotfiles/steering")


def _steering_subfolder(home, monkeypatch):
    _link(home / ".claude/rules/team.md", _write(home / ".kiro/steering/a/team.md", BODY))


def _through_a_linked_folder(home, monkeypatch):
    target = _write(home / "dotfiles/team.md", BODY)
    _link(home / "shared", home / "dotfiles")
    _link(home / ".kiro/steering/team.md", target)
    _link(home / ".claude/rules/team.md", home / "shared/team.md")


def _through_two_links(home, monkeypatch):
    target = _write(home / "dotfiles/team.md", BODY)
    _link(home / "dotfiles/again.md", target)
    _link(home / ".kiro/steering/team.md", target)
    _link(home / ".claude/rules/team.md", home / "dotfiles/again.md")


def _relative_links(home, monkeypatch):
    _write(home / "dotfiles/team.md", BODY)
    for folder in (home / ".kiro/steering", home / ".claude/rules"):
        _link(folder / "team.md", Path("../../dotfiles/team.md"))


def _a_step_up_inside_the_link(home, monkeypatch):
    target = _write(home / "dotfiles/team.md", BODY)
    (home / ".docker").mkdir()
    _link(home / ".kiro/steering/team.md", target)
    _link_as_written(home / ".claude/rules/team.md", f"{home}/.docker/../dotfiles/team.md")


def _a_link_no_program_can_open(ending):
    def build(home, monkeypatch):
        target = _write(home / ".kiro/steering/team.md", BODY)
        rule = home / ".claude/rules/team.md"
        _link_as_written(rule, f"{target}{ending}")
        if rule.exists():
            pytest.skip("this host opens the link")

    return build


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


def _through_a_folder_link_in_a_masked_folder(side: str):
    def build(home, monkeypatch):
        target = _write(home / "guides/team.md", BODY)
        _link(home / ".docker/guides", home / "guides")
        for folder in (".kiro/steering", ".claude/rules"):
            hidden = home / ".docker/guides/team.md"
            _link(home / folder / "team.md", hidden if folder == side else target)

    return build


def _settings(payload: str):
    def build(home, monkeypatch):
        _linked_rule(home)
        _write(home / ".claude/settings.json", payload)

    return build


def _global_config(name: str, config=None):
    """Claude Code's own config file, whose ``env`` it applies as it does a setting's."""

    def build(home, monkeypatch):
        _linked_rule(home)
        _write(home / name, json.dumps(config or {"env": {SAFE_ENV: "1"}}))

    return build


_MANAGED_ONLY = {
    "pluginConfigs": {
        "cc-plugin-agents-md@builtin": {"options": {"instructionFiles": "managed-only"}}
    }
}

#: Layout -> how many copies Crew sends. 0 only for a file directly in both folders, or
#: one link away; Claude Code loads some of the others too, so those arrive twice.
_LAYOUTS = {
    "two-links": (_two_links, 0),
    "claude-links-to-steering": (lambda home, mp: _linked_rule(home), 0),
    "steering-links-to-claude": (_steering_links_to_claude, 0),
    "linked-folder": (_linked_folder, 1),
    "subfolder": (_subfolder, 1),
    "rules-folder-is-a-link": (_rules_folder_link, 1),
    "claude-folder-is-a-link": (_claude_folder_link, 1),
    "steering-folder-is-a-link": (_steering_folder_link, 1),
    "steering-subfolder": (_steering_subfolder, 1),
    "through-a-linked-folder": (_through_a_linked_folder, 1),
    "through-two-links": (_through_two_links, 1),
    "relative-links": (_relative_links, 0),
    "a-step-up-inside-the-link": (_a_step_up_inside_the_link, 1),
    "a-slash-at-the-links-end": (_a_link_no_program_can_open("/"), 1),
    "a-dot-at-the-links-end": (_a_link_no_program_can_open("/."), 1),
    "config-dir": (_config_dir, 1),
    "claude-md-import": (_claude_md_import, 1),
    "claude-md-link": (_claude_md_link, 1),
    "other-config-dir": (_other_config_dir, 1),
    "hard-link": (_hard_link, 1),
    "same-text": (_same_text, 1),
    "paths-rule": (lambda home, mp: _linked_rule(home, PATHS_BODY), 1),
    "quoted-paths-key": (lambda home, mp: _linked_rule(home, QUOTED_PATHS_BODY), 1),
    "escaped-paths-key": (lambda home, mp: _linked_rule(home, ESCAPED_PATHS_BODY), 1),
    "excludes": (_settings(json.dumps({"claudeMdExcludes": ["**/team.md"]})), 1),
    "settings-env": (_settings(json.dumps({"env": {NO_MEMORY_ENV: "1"}})), 1),
    "settings-safe-mode": (_settings(json.dumps({"env": {SAFE_ENV: "1"}})), 1),
    "settings-config-dir": (_settings(json.dumps({"env": {"CLAUDE_CONFIG_DIR": "/x"}})), 1),
    "settings-entry-point": (
        _settings(json.dumps({"env": {"CLAUDE_CODE_ENTRYPOINT": "local-agent"}})),
        1,
    ),
    "other-settings": (_settings(json.dumps({"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}})), 0),
    "global-config-env": (_global_config(".claude.json"), 1),
    "older-global-config-env": (_global_config(".claude/.config.json"), 1),
    "large-global-config": (
        _global_config(".claude.json", {"projects": "x" * (2 << 20)}),
        0,
    ),
    "global-config": (_global_config(".claude.json", {"numStartups": 3, "env": {}}), 0),
    # Crew's sandbox can hide both folders from the Claude Code process.
    "in-a-masked-folder": (_kept_in(".docker"), 1),
    "through-a-masked-folder": (_through_a_masked_folder, 1),
    "folder-link-in-a-masked-folder": (
        _through_a_folder_link_in_a_masked_folder(".claude/rules"),
        1,
    ),
    "steering-through-that-folder-link": (
        _through_a_folder_link_in_a_masked_folder(".kiro/steering"),
        1,
    ),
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


def _swap_the_link(home: Path) -> None:
    """Claude Code holds the text of the file the link named at the start."""
    for link in (home / ".kiro/steering/team.md", home / ".claude/rules/team.md"):
        link.unlink()
        _link(link, _write(home / "dotfiles/new.md", BODY))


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
    rename_with_retry(rules, home / ".claude/off")
    rename_with_retry(home / ".claude/off", rules)


def _put_the_files_folder_back(home: Path) -> None:
    steering = home / ".kiro/steering"
    rename_with_retry(steering, home / ".kiro/off")
    rename_with_retry(home / ".kiro/off", steering)


def _write_the_settings_again(home: Path) -> None:
    """The settings that left the rule out for a while are the old ones again."""
    _write(home / ".claude/settings.json", "{}")


def _write_the_linked_settings_again(home: Path) -> None:
    """The same, where ``settings.json`` is a link into a folder of dotfiles."""
    _write(home / "dotfiles/settings.json", "{}")


class _Stat:
    """A stat whose time of last change the test sets."""

    def __init__(self, real: os.stat_result, changed: int) -> None:
        self._real = real
        self.st_ctime_ns = changed

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)


@pytest.fixture
def change_times(monkeypatch) -> dict[str, int]:
    """``st_ctime_ns`` by path, a link's own under the link; 1 for a path not named.

    It stays 1 through a change, as on Windows, where it is when a file was made. A test
    names a path here to move it, as a change does elsewhere.
    """
    times: dict[str, int] = {}
    real = Path.stat

    def stat(self, *, follow_symlinks=True):
        name = os.path.realpath(self) if follow_symlinks else str(self)
        return _Stat(real(self, follow_symlinks=follow_symlinks), times.get(name, 1))

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "lstat", lambda self: stat(self, follow_symlinks=False))
    return times


@pytest.mark.parametrize(
    "change, moved, name",
    [
        (_edit_and_restore_the_time, "", ""),
        (_put_the_link_back, "ctime", ".claude/rules/team.md"),
        (_put_the_link_back, "mtime", ".claude/rules"),
        (_put_the_folder_back, "ctime", ".claude/rules"),
        (_put_the_files_folder_back, "ctime", ".kiro/steering"),
        (_write_the_settings_again, "ctime", ".claude/settings.json"),
        (_write_the_settings_again, "mtime", ".claude/settings.json"),
        (_write_the_linked_settings_again, "ctime", "dotfiles/settings.json"),
    ],
)
def test_a_rule_taken_out_and_put_back_keeps_crews_copy(
    home, tmp_path, change_times, change, moved, name
):
    """A compaction in between read the folder without it, and nothing else would tell."""
    _linked_rule(home)
    if change is _write_the_linked_settings_again:
        change(home)
        _link(home / ".claude/settings.json", home / "dotfiles/settings.json")
    else:
        _write_the_settings_again(home)
    provider = _provider(tmp_path / "project")
    assert RULE not in _turn(tmp_path, provider, fresh=False)
    path = Path(os.path.realpath(home)) / name
    before = path.stat().st_mtime_ns
    change(home)
    if moved == "ctime":
        change_times[str(path)] = 2
    elif moved == "mtime":
        # Two seconds, so the stamp also moves on a volume that stores two-second stamps.
        os.utime(path, ns=(before + 2_000_000_000,) * 2)
    assert _turn(tmp_path, provider, fresh=False).count(RULE) == 1


@pytest.mark.parametrize("change", [_link_after, _edit_after, _swap_the_link])
def test_a_rule_changed_after_the_start_keeps_crews_copy(home, tmp_path, monkeypatch, change):
    """Claude Code reads its rules at a session's start, so it has not seen the change."""
    if change is _edit_after:
        _linked_rule(home)
    elif change is _swap_the_link:
        _two_links(home, monkeypatch)
    else:
        _link(home / ".claude/rules/other.md", _write(home / ".kiro/steering/other.md", "# O\n"))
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


@pytest.mark.parametrize("change", [_unlink_the_rule, _exclude_the_rule])
def test_a_rule_first_loaded_by_a_resume_comes_back_when_the_next_does_not(home, tmp_path, change):
    """No message carried it, so only the resumed process ever held it."""
    first = _write(home / ".kiro/steering/first.md", "# First\n\nThe first rule.\n")
    _link(home / ".claude/rules/first.md", first)
    provider = _native_session(tmp_path / "project")
    _deliver(provider, _turn(tmp_path, provider))

    rule = _linked_rule(home).resolve()
    for _ in range(2):
        provider = _native_session(tmp_path / "project")
        message = _resumed(tmp_path, provider)
        assert RULE not in message and "the steering is re-sent" not in message
        _deliver(provider, message)
        assert provider.essential_delivery.kept_left_out() == {str(first.resolve()), str(rule)}

    change(home)
    assert _resumed(tmp_path, _native_session(tmp_path / "project")).count(RULE) == 1


@pytest.mark.parametrize("over", [False, True])
def test_a_list_of_left_out_files_past_its_bound_is_not_kept(home, tmp_path, monkeypatch, over):
    """An earlier list goes too, so the next resume sends the steering again."""
    rule = _linked_rule(home).resolve()
    provider = _native_session(tmp_path / "project")
    _deliver(provider, _turn(tmp_path, provider))
    assert provider.essential_delivery.kept_left_out() == {str(rule)}

    size = len(str(rule).encode())
    monkeypatch.setattr(essential_delivery, "LEFT_OUT_MAX_BYTES", size - over)
    _deliver(provider, _turn(tmp_path, provider, fresh=False))
    assert provider.essential_delivery.kept_left_out() == (None if over else {str(rule)})
    monkeypatch.setattr(essential_delivery, "LEFT_OUT_MAX_BYTES", 10 * size)
    message = _resumed(tmp_path, _native_session(tmp_path / "project"))
    assert ("the steering is re-sent" in message) == over


@pytest.mark.parametrize("over", [False, True])
def test_a_session_records_as_many_rules_as_fit_its_bound(home, tmp_path, monkeypatch, over):
    """Crew sends the ones past it, and still leaves out the ones before it."""
    first = _write(home / ".kiro/steering/a.md", "# First\n\nThe first rule.\n")
    _link(home / ".claude/rules/a.md", first)
    _linked_rule(home)
    size = sum(len(stamp.encode()) + 1 for stamp in plan.claude_user_memory_stamps(None))
    monkeypatch.setattr(essential_delivery, "LEFT_OUT_MAX_BYTES", size - over)
    provider = _provider(tmp_path / "project")
    assert len(provider.user_memory_loaded) == 2 - over
    message = _turn(tmp_path, provider)
    assert message.count(RULE) == over and "The first rule." not in message


def test_a_members_resume_brings_the_project_memory_nothing_loads_now(env):
    """The essentials do not hold the project's ``CLAUDE.md``, only the session start did."""
    home = Path.home()
    rule = _write(home / "notes/team.md", BODY)
    links = [home / ".kiro/steering/team.md", home / ".claude/rules/team.md"]
    for link in (*links, env.project / "CLAUDE.md"):
        _link(link, rule)

    def session():
        provider = _provider(env.project, "excluded")
        provider._client._session_id = "native-1"
        return provider

    provider = session()
    started = _member_turn(env, provider, fresh=True)
    assert "[V2 ESSENTIAL CONTEXT" in started and RULE not in started
    _deliver(provider, started)
    assert RULE not in _member_turn(env, session(), fresh=True, resumed=True)

    for link in links:
        link.unlink()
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


@pytest.mark.parametrize("loads", [frozenset({"1f:/a b", "2e:/c"}), frozenset()])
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


def test_a_relative_home_keeps_crews_copy(home, tmp_path, monkeypatch):
    """Claude Code resolves it from its own working directory, not the gateway's."""
    _linked_rule(home)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("home")))
    assert not _provider(tmp_path / "project").user_memory_loaded


def test_a_home_folder_that_is_a_link_counts(home, tmp_path, monkeypatch):
    """The one folder link that does: a home often is one, and both sides go through it."""
    _two_links(home, monkeypatch)
    linked = tmp_path / "linked-home"
    _link(linked, home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: linked))
    _link(linked / ".claude/rules/b.md", _write(linked / ".kiro/steering/b.md", "# B\n"))
    names = {path.name for path in plan.claude_user_memory_files(None)}
    assert names == {"team.md", "b.md"}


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


#: What a found ``claude`` starts with -> whether it is a program.
_CLAUDE_FILES = {
    "linux": (b"\x7fELF\x02", True),
    "macos": (b"\xcf\xfa\xed\xfe\x0c", True),
    "macos-universal": (b"\xca\xfe\xba\xbe\x00", True),
    "windows": (b"MZ\x90\x00", True),
    "shell-script": (b'#!/bin/sh\nexec claude --bare "$@"\n', False),
    "no-interpreter-line": (b'exec claude --bare "$@"\n', False),
    "batch-file": (b"@echo off\r\nclaude.exe --bare %*\r\n", False),
    "powershell": (b"& claude.exe --bare @args\r\n", False),
    "empty": (b"", False),
    "unreadable": (None, False),
}


@pytest.mark.parametrize("shares", [False, True], ids=["own-process", "shared-process"])
@pytest.mark.parametrize(
    ("content", "loads"), list(_CLAUDE_FILES.values()), ids=list(_CLAUDE_FILES)
)
def test_a_found_claude_that_is_no_program_keeps_crews_copy(
    home, tmp_path, monkeypatch, harness, shares, content, loads
):
    """A script can add ``--bare``, which loads no rule, and Crew does not see it do so."""
    rule = _linked_rule(home).resolve()
    found = tmp_path / "found-claude"
    if content is not None:
        found.write_bytes(content)
    monkeypatch.setattr(claude_harness, "_resolve_claude_code_executable", lambda: str(found))
    if shares:
        harness.apply_spawn_env(_launch_env())
        assert harness._process_loads_user_memory is loads
    else:
        provider = _provider(tmp_path / "project")
        assert bool(provider.user_memory_loaded) is loads
        assert _turn(tmp_path, provider).count(RULE) == (not loads)
    # The steering list of the next chat, before its session starts, says the same.
    assert plan.claude_user_memory_files(None) == ({rule} if loads else set())


@pytest.mark.parametrize("shares", [False, True], ids=["own-process", "shared-process"])
def test_a_claude_the_user_names_keeps_crews_copy(home, tmp_path, monkeypatch, harness, shares):
    """A program too: it can be a launcher of the user's own."""
    _linked_rule(home)
    monkeypatch.setenv(PROGRAM_ENV, str(tmp_path / "claude-program"))
    if shares:
        harness.apply_spawn_env(_launch_env())
        assert harness._process_loads_user_memory is False
    else:
        assert _turn(tmp_path, _provider(tmp_path / "project")).count(RULE) == 1
    assert plan.claude_user_memory_files(None) == frozenset()


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
@pytest.mark.parametrize("name", [NO_MEMORY_ENV, PROGRAM_ENV, "CLAUDE_CONFIG_DIR", "USERPROFILE"])
def test_a_launch_variable_in_lower_case_counts_on_windows(home, monkeypatch, name, windows):
    """Windows takes a variable's name in any letter case; a job's own ``env`` keeps its."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    launched = {**_launch_env(), name.lower(): "/x"}
    assert claude_harness._name_claude_code(launched) is not windows


def test_a_launch_answers_for_its_own_claude(home, tmp_path, monkeypatch):
    """Launches run on threads: one that finds a program while this one reads its script
    does not change this one's answer."""
    script = _write(tmp_path / "found-claude", "#!/bin/sh\n")

    class OtherLaunchOnClose(io.BytesIO):
        def __exit__(self, *exc):
            claude_settings_sources.note_found_claude(None)
            return super().__exit__(*exc)

    monkeypatch.setattr(
        claude_settings_sources,
        "open",
        lambda path, _mode: OtherLaunchOnClose(Path(path).read_bytes()),
        raising=False,
    )
    assert claude_settings_sources.note_found_claude(str(script)) is False


def test_a_required_runs_own_build_says_nothing_about_the_next_chat(home, tmp_path, monkeypatch):
    """It runs the adapter's build, and the next chat runs the ``claude`` Crew finds."""
    _linked_rule(home)
    script = _write(tmp_path / "found-claude", "#!/bin/sh\n")
    monkeypatch.setattr(claude_harness, "_resolve_claude_code_executable", lambda: str(script))
    _provider(tmp_path / "project")
    assert claude_harness._name_claude_code(_launch_env(), str(tmp_path / "claude-program")) is True
    assert plan.claude_user_memory_files(None) == frozenset()


@pytest.mark.xdist_group("found_claude_reset")
@pytest.mark.parametrize("turn", ["first", "second"])
def test_what_a_launch_found_does_not_reach_the_next_test(tmp_path, turn):
    assert claude_settings_sources._found_claude_is_program, f"the {turn} test found a script"
    assert claude_settings_sources.note_found_claude(str(tmp_path / "missing")) is False
    assert claude_settings_sources._found_claude_is_program is False


def test_the_adapters_own_claude_is_a_program(home, tmp_path, monkeypatch):
    _linked_rule(home)
    monkeypatch.setattr(claude_harness, "_resolve_claude_code_executable", lambda: None)
    assert RULE not in _turn(tmp_path, _provider(tmp_path / "project"))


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


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize(
    "env",
    [
        {NO_MEMORY_ENV: "1"},
        {BARE_ENV: "1"},
        {SAFE_ENV: "1"},
        {RESTRICTED_ENV: "1"},
        {"CLAUDE_CODE_ENTRYPOINT": "local-agent"},
        {"CLAUDE_CONFIG_DIR": "/x"},
        {"HOME": "/x"},
        {"USERPROFILE": "/x"},
    ],
    ids=lambda env: next(iter(env)),
)
def test_windows_takes_a_settings_variable_in_any_letter_case(home, monkeypatch, env, windows):
    steering = _linked_rule(home).resolve()
    _write(
        home / ".claude/settings.json",
        json.dumps({"env": {name.title(): value for name, value in env.items()}}),
    )
    # Only the reading of the settings asks this; the host's own paths stay as they are.
    monkeypatch.setattr(
        claude_settings_sources,
        "platform_compat",
        types.SimpleNamespace(
            IS_WINDOWS=windows,
            claude_code_managed_settings_dir=platform_compat.claude_code_managed_settings_dir,
        ),
    )
    monkeypatch.setattr(
        claude_settings_sources, "_device_policy_withholds_user_memory", lambda: False
    )
    assert (steering in plan.claude_user_memory_files(None)) is not windows


def test_a_rule_past_a_bound_keeps_crews_copy(home, monkeypatch):
    steering = _linked_rule(home).resolve()
    assert steering in plan.claude_user_memory_files(None)
    monkeypatch.setattr(plan, "_CLAUDE_MEMORY_READ_BYTES", len(BODY) - 1)
    assert steering not in plan.claude_user_memory_files(None)


@pytest.mark.parametrize("ring", [("x.md",), ("a.md", "b.md")])
def test_a_link_that_leads_nowhere_leaves_the_other_rules_alone(home, ring):
    kept = _linked_rule(home).resolve()
    rules = home / ".claude/rules"
    for name, target in zip(ring, ring[1:] + ring[:1]):
        _link(rules / name, rules / target)
    _link(rules / "gone.md", home / "gone.md")
    _link(home / ".kiro/steering/gone.md", home / "gone.md")
    assert plan.claude_user_memory_files(None) == {kept}


def test_a_rule_only_claude_code_has_is_not_counted(home, tmp_path):
    """So taking it out before a resume sends no steering again."""
    _write(home / ".claude/rules/own.md", "# Own\n")
    _write(home / ".kiro/steering/team.md", BODY)
    provider = _native_session(tmp_path / "project")
    _deliver(provider, _turn(tmp_path, provider))
    assert provider.user_memory_loaded == frozenset()
    (home / ".claude/rules/own.md").unlink()
    assert RULE not in _resumed(tmp_path, _native_session(tmp_path / "project"))


@pytest.mark.parametrize("moment", ["read", "link"])
def test_a_rule_that_changes_while_it_is_read_keeps_crews_copy(home, monkeypatch, moment):
    steering = _linked_rule(home)
    whole = plan._claude_whole_rule

    def change(path):
        answer = whole(path)
        if moment == "read":
            _write(steering, f"{BODY}\nOne line more.\n")
        else:
            (home / ".claude/rules/team.md").unlink()
            _link(home / ".claude/rules/team.md", _write(home / "other.md", BODY))
        return answer

    monkeypatch.setattr(plan, "_claude_whole_rule", change)
    assert plan.claude_user_memory_files(None) == frozenset()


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


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_never_waited_on(home):
    """As a rule and as the settings file: no writer ever opens them."""
    kept = _linked_rule(home).resolve()
    os.mkfifo(home / ".kiro/steering/rule.md")
    _link(home / ".claude/rules/rule.md", home / ".kiro/steering/rule.md")
    assert plan.claude_user_memory_files(None) == {kept}
    os.mkfifo(home / ".claude/settings.json")
    assert plan.claude_user_memory_files(None) == frozenset()
    assert not plan._user_memory_late.is_set()


def test_a_disk_that_does_not_answer_holds_one_read_and_keeps_crews_copy(
    home, tmp_path, monkeypatch
):
    _linked_rule(home)
    provider = _provider(tmp_path / "project")
    answers, whole, reads = threading.Event(), plan._claude_whole_rule, []

    def wait(path):
        reads.append(path)
        assert answers.wait(FALLBACK_TIMEOUT_SECS)
        return whole(path)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(plan, "_claude_whole_rule", wait)
            # The read waits on an event set below, so it is late at any limit.
            patched.setattr(plan, "_USER_MEMORY_READ_S", 0.01)  # flake-ok: an event decides
            assert _turn(tmp_path, provider).count(RULE) == 1
            assert plan._user_memory_late.is_set()
            assert _turn(tmp_path, provider).count(RULE) == 1
            assert not asyncio.run(user_memory_at_start(tmp_path / "project"))
            assert len(reads) <= 1
    finally:
        answers.set()
    # The lock is free once that read has ended.
    assert plan._user_memory_reading.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    plan._user_memory_reading.release()
    assert RULE not in _turn(tmp_path, provider)


def test_two_chats_that_start_at_once_both_leave_the_rule_out(home, tmp_path):
    """The second read waits for the first; it does not give up."""
    _linked_rule(home)
    project = tmp_path / "project"

    async def both():
        return await asyncio.gather(user_memory_at_start(project), user_memory_at_start(project))

    first, second = asyncio.run(both())
    assert first and first == second


def test_a_wait_for_another_read_counts_in_the_time_of_ones_own(monkeypatch):
    """Another read holds the lock for all but a second, then this one's disk is slow."""
    now, waits, readers, answers = [100.0], [], [], threading.Event()

    class Held:
        def acquire(self, timeout):
            waits.append(timeout)
            now[0] += timeout - 1
            return True

        def release(self):
            pass

    class Reader(threading.Thread):
        def join(self, timeout=None):
            readers.append(self)
            waits.append(timeout)

    def slow():
        assert answers.wait(FALLBACK_TIMEOUT_SECS)
        return {"1f:/a": Path("/a")}

    monkeypatch.setattr(plan, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(plan, "_user_memory_reading", Held())
    monkeypatch.setattr(plan, "_user_memory_late", threading.Event())
    monkeypatch.setattr(plan, "threading", types.SimpleNamespace(Thread=Reader))
    try:
        assert plan._read_in_time(slow) == {}
    finally:
        answers.set()
        # Ended before the module's own lock is back, which it would release.
        for reader in readers:
            threading.Thread.join(reader, FALLBACK_TIMEOUT_SECS)
            assert not reader.is_alive()
    assert waits == [plan._USER_MEMORY_READ_S, 1.0]


def test_no_thread_for_the_read_keeps_crews_copy(home, tmp_path, monkeypatch):
    _linked_rule(home)
    provider = _provider(tmp_path / "project")
    ConversationLog()  # the first in a process starts the thread that empties idle caches

    def refuse(_thread):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patched:
        patched.setattr(plan.threading.Thread, "start", refuse)
        assert plan.claude_user_memory_stamps(str(tmp_path / "project")) == {}
        assert _turn(tmp_path, provider).count(RULE) == 1
    assert RULE not in _turn(tmp_path, provider)


def test_a_link_to_a_network_path_is_never_looked_up(home, monkeypatch):
    """On Windows a look at one contacts the server it names."""
    kept = _linked_rule(home).resolve()
    # Windows looks up the target of a link it makes, so only the reading names the share.
    share = home / ".claude/rules/share.md"
    _link(share, _write(home / "dotfiles/share.md", BODY))
    read = os.readlink
    monkeypatch.setattr(
        os,
        "readlink",
        lambda path, **kw: (
            "//server/share/team.md" if Path(path).name == share.name else read(path, **kw)
        ),
    )
    gate, asked = plan.validate_file_path, []
    monkeypatch.setattr(
        plan, "validate_file_path", lambda raw, **kw: asked.append(raw) or gate(raw, **kw)
    )
    assert plan.claude_user_memory_files(None) == {kept}
    assert asked and not [raw for raw in asked if "server" in raw]


def test_a_failed_read_keeps_crews_copy(home, tmp_path, monkeypatch):
    _linked_rule(home)

    def fail(*_):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(plan, "_claude_whole_rule", fail)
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


def _verdicts(tmp_path: Path, slot: _ChatSlot, provider) -> dict[str, tuple[str, ...]]:
    rows = chat_steering._plan_for_provider(
        provider, slot, "main", str(tmp_path / "project"), (), PROVIDER_CLAUDE_CODE, False
    )
    return {
        row["name"]: (row["applies"], row["reaches"], row["reason"], row["switch"]) for row in rows
    }


@pytest.mark.parametrize("live", [True, False], ids=["live", "not-started"])
@pytest.mark.parametrize("agent", ["", "reviewer"], ids=["default-agent", "named-agent"])
@pytest.mark.parametrize("mode", ["manual", "auto", "fileMatch"])
def test_the_panel_says_a_file_claude_code_loads_always_applies(home, tmp_path, mode, agent, live):
    """Claude Code reads no ``inclusion``; Crew's own load of the other file does."""
    text = f'---\ninclusion: {mode}\nfileMatchPattern: "*.py"\n---\n{BODY}'
    _linked_rule(home, text)
    _write(home / ".kiro/steering/other.md", text)
    _write(home / ".kiro/agents/reviewer.json", json.dumps({"name": "reviewer", "resources": []}))
    provider = _provider(tmp_path / "project") if live else None
    rows = _verdicts(tmp_path, _ChatSlot("main", agent=agent), provider)
    assert rows["team.md"] == (
        "always",
        plan.REACHES_HARNESS,
        plan.REASON_HARNESS_NATIVE,
        plan.SWITCH_UNAVAILABLE,
    )
    assert rows["other.md"][:2] == (mode, plan.REACHES_NO)


@pytest.mark.parametrize("live", [True, False], ids=["live", "not-started"])
def test_the_panel_never_credits_claude_code_with_a_paths_rule(home, tmp_path, live):
    """Claude Code loads one only when a matching file is touched."""
    _linked_rule(home, PATHS_BODY)
    _link(
        home / ".claude/rules/asked.md",
        _write(home / ".kiro/steering/asked.md", "---\npaths: ['*.py']\ninclusion: manual\n---\n"),
    )
    provider = _provider(tmp_path / "project") if live else None
    assert provider is None or provider.user_memory_loaded == frozenset()
    assert _verdicts(tmp_path, _ChatSlot("main"), provider) == {
        "team.md": ("always", plan.REACHES_YES, "", plan.SWITCH_ON),
        "asked.md": (
            "manual",
            plan.REACHES_NO,
            plan.REASON_INCLUSION_WITHHELD,
            plan.SWITCH_NONE,
        ),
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


def test_a_declared_guide_outside_the_steering_folder_is_still_sent(home, tmp_path):
    """Only a file of ``~/.kiro/steering`` counts, so this one arrives twice."""
    guide = _write(home / "guides/style.md", BODY)
    spec = {"name": "kirocrew", "resources": [f"file://{guide}"]}
    _write(home / ".kiro/agents/kirocrew.json", json.dumps(spec))
    _link(home / ".claude/rules/style.md", guide)
    provider = _provider(tmp_path / "project")
    assert _turn(tmp_path, provider).count(RULE) == 1
    assert _rows(tmp_path, _ChatSlot("main"), provider)["style.md"][0] == plan.REACHES_YES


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
    """A steering file the user's Claude rules link to is left out; the persona stays, and
    so does ``SOUL.md``, linked in both folders too."""
    home = Path.home()
    _linked_rule(home)
    _write(home / ".kiro/steering/other.md", "OTHER-RULE-0d2e")
    for folder in (".kiro/steering", ".claude/rules"):
        _link(home / folder / "soul.md", env.project / "SOUL.md")
    message = _member_turn(env, _provider(env.project), fresh=fresh)
    assert "[V2 ESSENTIAL CONTEXT" in message
    assert RULE not in message
    for kept in (
        "OTHER-RULE-0d2e",
        "Bound Soul: preserve the user's voice.",
        "Project Soul: write with empathy.",
    ):
        assert message.count(kept) == 1, kept


def test_a_member_keeps_a_guide_linked_while_its_session_runs(env):
    """The essentials are built every turn, and Claude Code loads the link only at a start."""
    home = Path.home()
    _link(home / ".claude/rules/other.md", _write(home / ".kiro/steering/other.md", "# Other\n"))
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
