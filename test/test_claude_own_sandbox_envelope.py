"""Claude Code's own Bash sandbox is off inside Crew's Linux launcher, unless a file keeps it.

That sandbox runs each command under bubblewrap, which needs the mount calls the
launcher's seccomp filter refuses, so with it on every Bash call fails. The envelope's
flag-tier settings turn it off there (section 2), except when a Claude Code settings
file sets ``sandbox.allowUnsandboxedCommands: false``, read fail-closed (section 1).
The per-session launch and the shared runtime both record that read (section 3).

Every settings path is under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.acp import claude_settings_sources
from kiro_crew.acp.claude_settings_sources import CLAUDE_SETTINGS_MAX_BYTES
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.harness import harness_for
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.platform_compat import IS_WINDOWS
from kiro_crew.testing.links import make_dir_link

_KEEPS = {"sandbox": {"enabled": True, "allowUnsandboxedCommands": False}}


@pytest.fixture
def dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """Empty user, project and managed directories; no real ``claude``."""
    found = {name: tmp_path / name for name in ("user", "work", "managed")}
    for path in found.values():
        path.mkdir()
    monkeypatch.setattr(
        claude_settings_sources.platform_compat,
        "claude_code_managed_settings_dir",
        lambda: found["managed"],
    )
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(found["user"]))
    monkeypatch.setattr(claude_mod, "_resolve_claude_code_executable", lambda: None)
    return found


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _keeps(dirs: dict[str, Path]) -> bool:
    return claude_settings_sources.a_source_keeps_commands_in_its_sandbox(
        dirs["work"], config_dir=dirs["user"], managed_dir=dirs["managed"]
    )


# ── 1. Which files keep commands in Claude Code's own sandbox ───────────────────


def test_no_file_keeps_them(dirs: dict[str, Path]) -> None:
    assert _keeps(dirs) is False


@pytest.mark.parametrize(
    "where",
    [
        ("user", "settings.json"),
        ("work", ".claude/settings.json"),
        ("work", ".claude/settings.local.json"),
        ("managed", "managed-settings.json"),
        ("managed", "managed-settings.d/10-sandbox.json"),
    ],
)
def test_any_tier_that_forbids_unsandboxed_commands_keeps_them(
    dirs: dict[str, Path], where: tuple[str, str]
) -> None:
    _write(dirs[where[0]] / where[1], _KEEPS)
    assert _keeps(dirs) is True


@pytest.mark.parametrize(
    "payload",
    [
        {"sandbox": {"enabled": True}},
        {"sandbox": {"allowUnsandboxedCommands": True}},
        {"sandbox": {"allowUnsandboxedCommands": "false"}},
        {"sandbox": False},
        ["sandbox"],
    ],
)
def test_a_file_that_does_not_forbid_them_keeps_nothing(
    dirs: dict[str, Path], payload: object
) -> None:
    _write(dirs["user"] / "settings.json", payload)
    assert _keeps(dirs) is False


def test_text_that_is_not_json_keeps_nothing(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").write_text("{ not json", encoding="utf-8")
    assert _keeps(dirs) is False


def test_a_file_with_comments_still_counts(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").write_text(
        '{\n  // kept sandboxed\n  "sandbox": {"allowUnsandboxedCommands": false,},\n}\n',
        encoding="utf-8",
    )
    assert _keeps(dirs) is True


def test_a_utf16_file_still_counts(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").write_bytes(
        b"\xff\xfe" + json.dumps(_KEEPS).encode("utf-16-le")
    )
    assert _keeps(dirs) is True


def _project_link(dirs: dict[str, Path]) -> None:
    link = dirs["work"] / ".claude" / "settings.json"
    if IS_WINDOWS:  # a junction needs no privilege, but it can only name a directory
        make_dir_link(link, dirs["user"])
        return
    target = dirs["work"] / "elsewhere.json"
    _write(target, {})
    os.symlink(target, link)


def _oversized(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").write_bytes(b" " * (CLAUDE_SETTINGS_MAX_BYTES + 1))


def _not_regular(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").mkdir()


def _nested_past_depth(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").write_text("[" * 100_000, encoding="utf-8")


def _undecodable(dirs: dict[str, Path]) -> None:
    (dirs["user"] / "settings.json").write_bytes(b'{"sandbox": "\xff\xfe\xfd"}')


@pytest.mark.parametrize(
    "make", [_project_link, _oversized, _not_regular, _nested_past_depth, _undecodable]
)
def test_a_file_that_cannot_be_examined_keeps_them(dirs: dict[str, Path], make: Any) -> None:
    (dirs["work"] / ".claude").mkdir()
    make(dirs)
    assert _keeps(dirs) is True


# ── 2. The envelope ─────────────────────────────────────────────────────────────


def _client(dirs: dict[str, Path], *, wrapped: bool = True, keeps: bool = False) -> AcpClient:
    client = AcpClient(work_dir=dirs["work"], agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
    client._sandbox_wrapped_by_crew = wrapped
    client._claude_keeps_commands_in_own_sandbox = keeps
    return client


def _settings(client: Any) -> dict[str, Any]:
    return client._claude_session_meta()["claudeCode"]["options"]["settings"]


def test_inside_crews_linux_launcher_the_envelope_turns_it_off(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert _settings(_client(dirs)).get("sandbox") == {"enabled": False}


@pytest.mark.parametrize(
    ("platform", "wrapped", "keeps"),
    [
        ("linux", False, False),
        ("linux", True, True),
        ("darwin", True, False),
        ("win32", True, False),
    ],
)
def test_otherwise_the_envelope_leaves_it_as_the_settings_say(
    dirs: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    wrapped: bool,
    keeps: bool,
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    assert "sandbox" not in _settings(_client(dirs, wrapped=wrapped, keeps=keeps))


def test_a_client_never_read_leaves_it_on(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    client = AcpClient(work_dir=dirs["work"], agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
    client._sandbox_wrapped_by_crew = True
    assert "sandbox" not in _settings(client)


def test_inline_settings_keep_their_keys_and_are_not_mutated(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    client = _client(dirs)
    inline = {"permissions": {"deny": ["Read(./secret)"]}}
    client._claude_local_settings_excluded = True
    client._claude_inline_settings = inline
    settings = _settings(client)
    assert settings.get("sandbox") == {"enabled": False}
    assert settings["permissions"]["deny"] == ["Read(./secret)"]
    assert inline == {"permissions": {"deny": ["Read(./secret)"]}}


# ── 3. Where the read is recorded ───────────────────────────────────────────────


@pytest.mark.parametrize(("keeps_file", "expected"), [(False, False), (True, True)])
def test_the_per_session_launch_reads_the_childs_own_config_dir(
    dirs: dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    keeps_file: bool,
    expected: bool,
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    child_dir = tmp_path / "child-config"
    child_dir.mkdir()
    # The gateway's own user file says the opposite of the child's, which alone counts.
    _write((child_dir if keeps_file else dirs["user"]) / "settings.json", _KEEPS)
    client = _client(dirs, keeps=not expected)
    launch = claude_mod.ClaudeLaunch()
    launch._session = client
    launch._work_dir = dirs["work"]
    launch.apply_spawn_env({"CLAUDE_CONFIG_DIR": str(child_dir)})
    assert client._claude_keeps_commands_in_own_sandbox is expected


def test_the_per_session_launch_reads_nothing_outside_crews_launcher(
    dirs: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    client = _client(dirs, wrapped=False)

    def _unread(*_args: Any, **_kwargs: Any) -> bool:
        raise AssertionError("read outside Crew's launcher")

    monkeypatch.setattr(claude_mod, "a_source_keeps_commands_in_its_sandbox", _unread)
    launch = claude_mod.ClaudeLaunch()
    launch._session = client
    launch._work_dir = dirs["work"]
    launch.apply_spawn_env({"CLAUDE_CONFIG_DIR": str(dirs["user"])})
    assert client._claude_keeps_commands_in_own_sandbox is True


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Any:
    async def _argv() -> list[str]:
        return ["claude-agent-acp"]

    monkeypatch.setattr(claude_mod, "_resolve_claude_argv", _argv)
    monkeypatch.setattr(claude_mod, "_claude_adapter_installed_version", lambda _argv: "0.94.0")
    return harness_for(ACP_BACKEND_CLAUDE)


def _shared_settings(harness: Any, dirs: dict[str, Path], *, crew_wrapped: bool) -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        state = await harness.prepare_session(
            work_dir=dirs["work"],
            agent="kirocrew",
            model="",
            session_key="dashboard:own-sandbox",
            channel_id="",
            memory_mode="persistent",
        )
        try:
            # Only the read and the envelope run as on Linux, not the session's setup.
            with pytest.MonkeyPatch.context() as linux:
                linux.setattr(sys, "platform", "linux")
                await harness.adopt_session_spec(state, None, crew_wrapped=crew_wrapped)
                meta = harness.session_meta(state, [], zero_tools=False, stub_token="tok-1")
            return meta["claudeCode"]["options"]["settings"]
        finally:
            await harness.end_session(state)

    return asyncio.run(_run())


@pytest.mark.parametrize(
    ("crew_wrapped", "keeps_file", "turned_off"),
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_the_shared_runtime_hands_each_session_the_wrap_and_the_read(
    harness: Any,
    dirs: dict[str, Path],
    tmp_path: Path,
    crew_wrapped: bool,
    keeps_file: bool,
    turned_off: bool,
) -> None:
    child_dir = tmp_path / "child-config"
    child_dir.mkdir()
    if keeps_file:
        _write(child_dir / "settings.json", _KEEPS)
    harness._child_config_dir = str(child_dir)
    settings = _shared_settings(harness, dirs, crew_wrapped=crew_wrapped)
    assert (settings.get("sandbox") == {"enabled": False}) is turned_off
