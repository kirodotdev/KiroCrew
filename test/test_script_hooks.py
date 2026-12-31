"""Tests for script hooks system (ScriptHookStore, run_script_hook, etc.)."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from denied_builtins_on import keystone_with_builtins_on
from redaction_structured_cases import github_classic

from kiro_crew import platform_compat
from kiro_crew.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    ScriptHook,
    ScriptHookResult,
    ScriptHookStore,
    run_script_hook,
)
from kiro_crew.shell_quoting import shell_quoted

_IS_MACOS = platform.system() == "Darwin"
_IS_WINDOWS = platform.system() == "Windows"

# Reading an env var is the one hook-command shape that is inherently
# shell-specific: POSIX sh expands ``$VAR``, cmd.exe expands ``%VAR%`` and
# leaves ``$VAR`` as a literal.
_ECHO_HOOK_EVENT = "echo %KIROCREW_HOOK_EVENT%" if _IS_WINDOWS else "echo $KIROCREW_HOOK_EVENT"


# A synthetic GitHub token the redactor removes; an AWS key ID and a bare 40-character
# run stay visible.
_SECRET = github_classic(seed=204)


def _script_command(script: Path, body: str) -> str:
    """Write *body* to *script* and return a hook command that runs it.

    A quoted interpreter plus a quoted script path is the one command shape both
    ``/bin/sh -c`` and ``cmd /c`` parse identically — an inline ``python -c
    '…'`` cannot be, because cmd.exe gives single quotes no grouping meaning.
    It is also the shape a real Windows hook takes (``sys.executable`` usually
    lives under a path containing a space), so the quotes must survive to the
    shell verbatim rather than being argv-escaped on the way.
    """
    script.write_text(body, encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


@pytest.fixture
def hook_store(tmp_path: Path) -> ScriptHookStore:
    """Create a temporary hook store."""
    return ScriptHookStore(tmp_path)


class TestScriptHook:
    """Test ScriptHook dataclass."""

    def test_to_dict(self):
        hook = ScriptHook(
            id="test-123",
            name="test-hook",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo test",
            timeout=30,
            enabled=True,
        )
        d = hook.to_dict()
        assert d["id"] == "test-123"
        assert d["name"] == "test-hook"
        assert d["event"] == HOOK_EVENT_USER_PROMPT_SUBMIT
        assert d["command"] == "echo test"
        assert d["timeout"] == 30
        assert d["enabled"] is True

    def test_from_dict(self):
        d = {
            "id": "test-456",
            "name": "another-hook",
            "event": HOOK_EVENT_PRE_TOOL_USE,
            "command": "echo pre",
            "timeout": 10,
            "enabled": False,
            "matcher": "fs_*",
        }
        hook = ScriptHook.from_dict(d)
        assert hook.id == "test-456"
        assert hook.name == "another-hook"
        assert hook.event == HOOK_EVENT_PRE_TOOL_USE
        assert hook.command == "echo pre"
        assert hook.timeout == 10
        assert hook.enabled is False
        assert hook.matcher == "fs_*"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # A hand-edited "off" must turn the hook off (bool("false") is True).
            ("false", False),
            ("FALSE", False),
            ("0", False),
            ("no", False),
            ("off", False),
            (0, False),
            # Recognised "on" values keep it on.
            (True, True),
            ("true", True),
            ("1", True),
            (1, True),
            (2, True),
            (-1, True),
            (" On ", True),
            ("YES", True),
            (False, False),
            # null and "" were falsy before and still load off.
            (None, False),
            ("", False),
        ],
    )
    def test_from_dict_coerces_enabled(self, raw, expected):
        hook = ScriptHook.from_dict({"id": "e1", "command": "echo hi", "enabled": raw})
        assert hook.enabled is expected

    @pytest.mark.parametrize(
        "raw",
        [
            "ture",
            "y",
            "n",
            "junk",
            "enabled",
            [1],
            ["x"],
            [],
            {},
            1.0,
            0.0,
            # Whitespace-only is not "": bool("   ") was True, so the gate ran.
            " ",
            "   ",
            "\t\n",
            "\u00a0",
            " \u00a0 ",
        ],
    )
    def test_from_dict_loads_unrecognised_enabled_on_with_warning(self, raw, caplog):
        """An unrecognised value is not guessed off: off would silently drop a
        PreToolUse deny gate. It loads on, and the load says so."""
        with caplog.at_level("WARNING", logger="kiro_crew.hooks"):
            hook = ScriptHook.from_dict({"id": "e1", "command": "echo hi", "enabled": raw})
        assert hook.enabled is True
        assert "unrecognised 'enabled'" in caplog.text
        assert "'e1'" in caplog.text

    @pytest.mark.parametrize("raw", [True, False, "false", "on", 0, 1, None, ""])
    def test_from_dict_recognised_enabled_does_not_warn(self, raw, caplog):
        with caplog.at_level("WARNING", logger="kiro_crew.hooks"):
            ScriptHook.from_dict({"id": "e1", "command": "echo hi", "enabled": raw})
        assert "unrecognised 'enabled'" not in caplog.text

    def test_from_dict_absent_enabled_defaults_on(self):
        assert ScriptHook.from_dict({"id": "e1", "command": "echo hi"}).enabled is True

    @staticmethod
    def _hand_edit_gate(tmp_path: Path, raw: object) -> str:
        """Save a PreToolUse deny hook, then hand-edit its ``enabled`` to *raw*."""
        gate = ScriptHookStore(tmp_path).create(
            {"name": "gate", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "exit 2"}
        )
        path = tmp_path / "hooks.json"
        doc = json.loads(path.read_text())
        doc["hooks"][0]["enabled"] = raw
        path.write_text(json.dumps(doc))
        return gate.id

    @pytest.mark.asyncio
    @pytest.mark.parametrize("raw", ["junk", "ture", [1], "   ", "\u00a0"])
    async def test_registered_store_still_blocks_with_junk_enabled_gate(
        self, tmp_path: Path, monkeypatch, raw
    ):
        """The gateway path: a registered store loaded from a hooks.json whose
        deny hook holds a typo in ``enabled`` still runs the gate and blocks."""
        import kiro_crew.hooks as hooks_mod

        # As TestScriptHookStoreFire: run the hook unsandboxed so CI hosts
        # without the sandbox still reach its real exit code.
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        gate_id = self._hand_edit_gate(tmp_path, raw)
        store = ScriptHookStore(tmp_path)
        monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: store)
        assert hooks_mod.persisted_hook_store() is store
        gate = store.get(gate_id)
        assert gate is not None and gate.enabled is True
        results = await store.fire(HOOK_EVENT_PRE_TOOL_USE, "test", tool_name="fs_write")
        assert [r.exit_code for r in results] == [2]

    def test_persisted_store_loads_junk_enabled_gate_on(self, tmp_path: Path, monkeypatch):
        """The standalone path (no registered store) reads the same gate as on."""
        import kiro_crew.hooks as hooks_mod
        from kiro_crew.config import loader

        monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(hooks_mod, "_global_script_hook_store", None)
        monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)
        gate_id = self._hand_edit_gate(tmp_path, "ture")
        gate = hooks_mod.persisted_hook_store().get(gate_id)
        assert gate is not None and gate.enabled is True

    @pytest.mark.parametrize("raw", ["false", 0, None])
    def test_store_load_keeps_hand_disabled_hook_off(self, tmp_path: Path, raw):
        """A hooks.json entry hand-set to an "off" spelling loads disabled."""
        hook = ScriptHookStore(tmp_path).create(
            {"name": "hand-off", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "echo hi"}
        )
        path = tmp_path / "hooks.json"
        doc = json.loads(path.read_text())
        for entry in doc["hooks"]:
            if entry["id"] == hook.id:
                entry["enabled"] = raw
        path.write_text(json.dumps(doc))
        reloaded = ScriptHookStore(tmp_path).get(hook.id)
        assert reloaded is not None
        assert reloaded.enabled is False


class TestScriptHookStore:
    """Test ScriptHookStore CRUD operations."""

    def test_create_hook(self, hook_store: ScriptHookStore):
        hook = hook_store.create(
            {
                "name": "test-create",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo hello",
                "timeout": 30,
            }
        )
        assert hook.name == "test-create"
        assert hook.event == HOOK_EVENT_USER_PROMPT_SUBMIT
        assert hook.enabled is True
        assert len(hook.id) > 0

    def test_get_hook(self, hook_store: ScriptHookStore):
        hook = hook_store.create(
            {
                "name": "test-get",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo test",
            }
        )
        retrieved = hook_store.get(hook.id)
        assert retrieved is not None
        assert retrieved.id == hook.id
        assert retrieved.name == "test-get"

    def test_get_nonexistent(self, hook_store: ScriptHookStore):
        assert hook_store.get("nonexistent-id") is None

    def test_list_hooks(self, hook_store: ScriptHookStore):
        hook_store.create(
            {"name": "hook1", "event": HOOK_EVENT_USER_PROMPT_SUBMIT, "command": "echo 1"}
        )
        hook_store.create({"name": "hook2", "event": HOOK_EVENT_PRE_TOOL_USE, "command": "echo 2"})
        hooks = hook_store.list_all()
        assert len(hooks) == 2
        assert {h.name for h in hooks} == {"hook1", "hook2"}

    def test_update_hook(self, hook_store: ScriptHookStore):
        hook = hook_store.create(
            {
                "name": "test-update",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo original",
            }
        )
        updated = hook_store.update(hook.id, {"name": "updated-name", "command": "echo updated"})
        assert updated is not None
        assert updated.name == "updated-name"
        assert updated.command == "echo updated"

    def test_update_nonexistent(self, hook_store: ScriptHookStore):
        result = hook_store.update("nonexistent", {"name": "foo"})
        assert result is None

    def test_delete_hook(self, hook_store: ScriptHookStore):
        hook = hook_store.create(
            {
                "name": "test-delete",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo delete",
            }
        )
        assert hook_store.delete(hook.id) is True
        assert hook_store.get(hook.id) is None

    def test_delete_nonexistent(self, hook_store: ScriptHookStore):
        assert hook_store.delete("nonexistent") is False

    def test_toggle_enabled(self, hook_store: ScriptHookStore):
        hook = hook_store.create(
            {
                "name": "test-toggle",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo toggle",
            }
        )
        assert hook.enabled is True

        toggled = hook_store.toggle(hook.id)
        assert toggled is not None
        assert toggled.enabled is False

        toggled_again = hook_store.toggle(hook.id)
        assert toggled_again is not None
        assert toggled_again.enabled is True

    def test_persistence(self, tmp_path: Path):
        """Test that hooks persist to disk."""
        store1 = ScriptHookStore(tmp_path)
        hook = store1.create(
            {
                "name": "persist-test",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo persist",
            }
        )

        store2 = ScriptHookStore(tmp_path)
        retrieved = store2.get(hook.id)
        assert retrieved is not None
        assert retrieved.name == "persist-test"


class TestCappedScriptHookOutput:
    @pytest.mark.asyncio
    async def test_reader_keeps_only_the_cap_but_drains_to_eof(self):
        from kiro_crew.hooks import _read_capped_stream

        reader = asyncio.StreamReader()
        reader.feed_data(b"abcdefgh")
        reader.feed_eof()

        retained, truncated = await _read_capped_stream(reader, 5)

        assert retained == b"abcde"
        assert truncated is True
        assert await reader.read() == b""

    def test_decode_marks_a_multibyte_boundary(self):
        from kiro_crew.hooks import _HOOK_TRUNCATION_MARKER, _decode_capped

        raw = ("€" * 2).encode("utf-8")[:4]
        decoded = _decode_capped(raw, truncated=True)

        assert decoded.startswith("€")
        assert "\ufffd" in decoded
        assert decoded.endswith(_HOOK_TRUNCATION_MARKER)

    @pytest.mark.asyncio
    async def test_cancellation_observes_both_reader_tasks(self):
        from kiro_crew.hooks import _communicate_capped

        class BlockingReader:
            def __init__(self):
                self.entered = asyncio.Event()
                self.cancelled = asyncio.Event()

            async def read(self, _size):
                self.entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.cancelled.set()
                    raise

        stdout = BlockingReader()
        stderr = BlockingReader()
        proc = SimpleNamespace(
            stdin=None,
            stdout=stdout,
            stderr=stderr,
            wait=AsyncMock(),
        )
        task = asyncio.create_task(_communicate_capped(proc, b"", 32))
        await asyncio.gather(stdout.entered.wait(), stderr.entered.wait())

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert stdout.cancelled.is_set()
        assert stderr.cancelled.is_set()
        proc.wait.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_real_hook_caps_and_marks_both_streams(self, tmp_path, monkeypatch):
        from kiro_crew.hooks import _HOOK_STREAM_CAP_BYTES, _HOOK_TRUNCATION_MARKER

        # This test exercises real pipe draining, not host sandbox discovery.
        # Keep the subprocess real while making its isolation wrappers stable
        # across Linux, namespace-sandbox, and Windows CI environments.
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))

        command = _script_command(
            tmp_path / "large_output.py",
            "import sys\n" "sys.stdout.write('o' * 70000)\n" "sys.stderr.write('e' * 70000)\n",
        )
        hook = ScriptHook(
            id="large-output",
            name="large-output",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            timeout=30,
        )

        result = await run_script_hook(hook, "ctx")

        assert result.exit_code == 0
        assert result.stdout.endswith(_HOOK_TRUNCATION_MARKER)
        assert result.stderr.endswith(_HOOK_TRUNCATION_MARKER)
        assert len(result.stdout.encode("utf-8")) <= (
            _HOOK_STREAM_CAP_BYTES + len(_HOOK_TRUNCATION_MARKER.encode("utf-8"))
        )
        assert len(result.stderr.encode("utf-8")) <= (
            _HOOK_STREAM_CAP_BYTES + len(_HOOK_TRUNCATION_MARKER.encode("utf-8"))
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body, limit, expected",
        [
            ("sys.stdout.write('o' * 30000)\n", 100, "o" * 100),
            # The limit counts UTF-8 bytes, and a character the cut severs is
            # dropped whole rather than decoded as a replacement character.
            (
                "sys.stdout.buffer.write('\\u00e9'.encode('utf-8') * 100)\n",
                101,
                "é" * 50,
            ),
        ],
        ids=["ascii", "multibyte"],
    )
    async def test_max_output_size_cuts_stdout_in_utf8_bytes(
        self, tmp_path, monkeypatch, body, limit, expected
    ):
        from kiro_crew.hooks import _HOOK_TRUNCATION_MARKER

        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
        command = _script_command(tmp_path / "limited_output.py", "import sys\n" + body)
        hook = ScriptHook(
            id="limited-output",
            name="limited-output",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            max_output_size=limit,
        )

        result = await run_script_hook(hook, "ctx")

        assert result.exit_code == 0
        assert result.stdout == expected + _HOOK_TRUNCATION_MARKER

    @pytest.mark.asyncio
    async def test_max_output_size_cuts_after_redaction(self, tmp_path, monkeypatch):
        from kiro_crew.hooks import _HOOK_TRUNCATION_MARKER

        # The limit falls inside the key. Cut first, the key's first ten
        # characters would reach the caller unredacted, as no pattern matches a
        # fragment; cut after redaction, only the redaction text is cut.
        secret = github_classic(seed=94)
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
        command = _script_command(
            tmp_path / "leaky_output.py",
            f"import sys\nsys.stdout.write('o' * 90 + ' ' + {secret!r})\n",
        )
        hook = ScriptHook(
            id="leaky-output",
            name="leaky-output",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            max_output_size=100,
        )

        result = await run_script_hook(hook, "ctx")

        assert result.stdout.startswith("o" * 90)
        assert result.stdout.endswith(_HOOK_TRUNCATION_MARKER)
        assert secret[:10] not in result.stdout
        assert len(result.stdout) == 100 + len(_HOOK_TRUNCATION_MARKER)

    @pytest.mark.asyncio
    async def test_output_within_max_output_size_is_returned_whole(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
        command = _script_command(tmp_path / "small_output.py", "print('o' * 100)\n")
        hook = ScriptHook(
            id="small-output",
            name="small-output",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            max_output_size=100,
        )

        result = await run_script_hook(hook, "ctx")

        assert result.stdout == "o" * 100

    def test_max_output_size_is_never_saved_or_loaded(self):
        hook = ScriptHook.from_dict({"id": "h", "max_output_size": 5})
        assert hook.max_output_size == 0
        assert "max_output_size" not in ScriptHook(max_output_size=5).to_dict()


class TestRunScriptHook:
    """Test run_script_hook execution."""

    @pytest.fixture(autouse=True)
    def _passthrough_sandbox(self, monkeypatch):
        # run_script_hook uses a lazy `from kiro_crew.sandbox import wrap_argv`
        # inside the function. Patch the source module so macOS 26 doesn't raise.
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))

    @pytest.mark.asyncio
    async def test_successful_execution(self):
        hook = ScriptHook(
            id="test-1",
            name="success",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo success",
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "test-context")
        assert result.hook_id == "test-1"
        assert result.exit_code == 0
        assert "success" in result.stdout
        assert result.error == ""
        # ``>= 0``, not ``> 0``: ``duration_ms`` is ``int((monotonic() - start) *
        # 1000)``, so a command that finishes in under a millisecond truncates to
        # 0 legitimately — and ``echo`` on Windows' coarser clock does exactly
        # that, which made this a platform-dependent flake. The guarantee worth
        # asserting here is that the field is MEASURED and never negative; that it
        # tracks real elapsed time is pinned by ``test_timeout`` below, where the
        # hook runs long enough for the value to be meaningful (>= 1000).
        assert isinstance(result.duration_ms, int)
        assert result.duration_ms >= 0

    @pytest.mark.asyncio
    async def test_non_zero_exit(self):
        hook = ScriptHook(
            id="test-2",
            name="fail",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="exit 1",
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "test-context")
        assert result.exit_code == 1
        assert result.error == ""  # exit code is not an error, just non-zero

    @pytest.mark.asyncio
    async def test_timeout(self, tmp_path: Path):
        hook = ScriptHook(
            id="test-3",
            name="timeout",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=_script_command(tmp_path / "timeout.py", "import time\ntime.sleep(10)\n"),
            timeout=1,
            enabled=True,
        )
        result = await run_script_hook(hook, "test-context")
        assert "Timed out" in result.error
        assert result.duration_ms >= 1000  # at least 1 second

    @pytest.mark.asyncio
    async def test_exit_code_2_blocks(self):
        """Exit code 2 means hook blocks the operation."""
        hook = ScriptHook(
            id="test-4",
            name="block",
            event=HOOK_EVENT_PRE_TOOL_USE,
            command="exit 2",
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "test-context")
        assert result.exit_code == 2

    @pytest.mark.skipif(_IS_MACOS, reason="Flaky stdin piping through macOS sandbox")
    @pytest.mark.asyncio
    async def test_stdin_json(self, tmp_path: Path):
        """Hook receives JSON via stdin."""
        command = _script_command(
            tmp_path / "stdin_hook.py",
            'import sys, json; print(json.load(sys.stdin)["hook_event_name"])\n',
        )
        hook = ScriptHook(
            id="test-5",
            name="stdin",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "test-context")
        assert result.exit_code == 0, result.stderr
        assert HOOK_EVENT_USER_PROMPT_SUBMIT in result.stdout

    @pytest.mark.asyncio
    async def test_env_vars(self):
        """Hook receives context via environment variables."""
        hook = ScriptHook(
            id="test-6",
            name="env",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=_ECHO_HOOK_EVENT,
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "test-context")
        assert HOOK_EVENT_USER_PROMPT_SUBMIT in result.stdout

    def test_subprocess_env_excludes_gateway_credentials(self, monkeypatch):
        from kiro_crew.hooks import _hook_subprocess_env

        secret = _SECRET
        proxy_secret = "http://svc:pa55word@proxy.example.com"
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", secret)
        monkeypatch.setenv("HTTPS_PROXY", proxy_secret)
        monkeypatch.setenv("http_proxy", proxy_secret)
        monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
        monkeypatch.setenv("KIROCREW_HOME", "/custom/data/home")
        hook = ScriptHook(
            id="env-safe",
            name="env-safe",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo ok",
        )

        env = _hook_subprocess_env(hook, "prompt text")

        assert env["PATH"] == os.environ["PATH"]
        assert "AWS_ACCESS_KEY_ID" not in env
        assert "HTTPS_PROXY" not in env
        assert "http_proxy" not in env
        # The data-home override must survive so a hook invoking the kirocrew
        # CLI resolves the gateway's home, not the default (it is a path, not a
        # credential).
        assert env["KIROCREW_HOME"] == "/custom/data/home"
        assert env["KIROCREW_HOOK_EVENT"] == HOOK_EVENT_USER_PROMPT_SUBMIT
        assert env["KIROCREW_HOOK_CONTEXT"] == "prompt text"

    def test_subprocess_env_keeps_windows_system_folders_and_account_name(self, monkeypatch):
        # Windows hands Python these names in upper case. pwsh 7 needs
        # PROGRAMFILES to expand the ``%ProgramFiles%`` entry of PSModulePath.
        from kiro_crew.hooks import _hook_subprocess_env

        kept = {
            "PROGRAMFILES": r"C:\Program Files",
            "PROGRAMDATA": r"C:\ProgramData",
            "WINDIR": r"C:\WINDOWS",
            "USERNAME": "hookuser",
        }
        for name, value in kept.items():
            monkeypatch.setenv(name, value)
        dropped = {
            "AWS_SECRET_ACCESS_KEY": _SECRET,
            "GITHUB_TOKEN": "ghp_" + "x" * 36,
            "OPENAI_API_KEY": "sk-" + "y" * 40,
            "DATABASE_URL": "postgres://u:pa55word@db.example.com/app",
            "USERDOMAIN_PASSWORD": "hunter2",
        }
        for name, value in dropped.items():
            monkeypatch.setenv(name, value)
        hook = ScriptHook(
            id="env-win",
            name="env-win",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo ok",
        )

        env = _hook_subprocess_env(hook, "")

        for name, value in kept.items():
            assert env.get(name) == value, name
        for name in dropped:
            assert name not in env, name

    @pytest.mark.skipif(not _IS_WINDOWS, reason="PowerShell 7 reading the hook's environment")
    @pytest.mark.asyncio
    async def test_pwsh_in_a_hook_sees_the_system_folders_and_its_module_path(
        self, tmp_path, monkeypatch
    ):
        # A real hook starts pwsh 7, which expands the machine PSModulePath's
        # %ProgramFiles% entry from the hook's own environment. With the four names
        # kept, the hook sees the parent's values, no %ProgramFiles% entry is left
        # unexpanded, and the Program Files module folder is there whenever the
        # machine PSModulePath in the registry lists it. The hook gets no
        # PSModulePath, so pwsh starts from that registry value; a PowerShell
        # configuration file may add the folder too, so a registry that omits it
        # proves nothing either way. Only the hook starts an interpreter; the
        # reference is read here, in-process.
        # The probe goes as -EncodedCommand: no script file for a signing policy to
        # refuse, and no character that cmd.exe would read. It writes UTF-8, so a
        # non-ASCII account name reads back as it was sent on any console code page.
        import base64
        import re
        import shutil
        import winreg

        from kiro_crew.testing.wait import default_timeout

        pwsh = shutil.which("pwsh")
        if pwsh is None:
            pytest.skip("PowerShell 7 is not installed")
        seeded = {
            "PROGRAMFILES": os.environ.get("PROGRAMFILES") or r"C:\Program Files",
            "PROGRAMDATA": os.environ.get("PROGRAMDATA") or r"C:\ProgramData",
            "WINDIR": os.environ.get("WINDIR") or r"C:\Windows",
            "USERNAME": os.environ.get("USERNAME") or "hookuser",
        }
        for name, value in seeded.items():
            monkeypatch.setenv(name, value)
        environment = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, environment) as key:
            try:
                machine_path = str(winreg.QueryValueEx(key, "PSModulePath")[0])
            except FileNotFoundError:
                machine_path = ""
        want = os.path.normcase(
            os.path.join(seeded["PROGRAMFILES"], "WindowsPowerShell", "Modules")
        )
        listed = any(
            os.path.normcase(
                re.sub(
                    "%programfiles%", lambda _: seeded["PROGRAMFILES"], entry, flags=re.I
                ).rstrip("\\")
            )
            == want
            for entry in machine_path.split(";")
        )
        probe = (
            "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
            "$p = $env:PSModulePath -split ';'\n"
            "'vars=[{0}] [{1}] [{2}] [{3}]' -f $env:ProgramFiles, $env:ProgramData,"
            " $env:windir, $env:USERNAME\n"
            "'unexpanded_programfiles=' + @($p | Where-Object { $_ -like '%ProgramFiles%*' }).Count\n"
            "'programfiles_entry=' + ($p -contains"
            " (Join-Path $env:ProgramFiles 'WindowsPowerShell\\Modules'))\n"
        )
        encoded = base64.b64encode(probe.encode("utf-16-le")).decode("ascii")
        flags = ["-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        hook = ScriptHook(
            id="pwsh-env",
            name="pwsh-env",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            # pwsh's path double-quoted, so no character of it reaches cmd.exe. The
            # hook's env leaves the opt-out out, so the command sets it: the run may
            # not send PowerShell's startup telemetry, whatever the host set.
            command='set "POWERSHELL_TELEMETRY_OPTOUT=1" && ' + f'"{pwsh}" ' + " ".join(flags),
            timeout=int(default_timeout()),  # flake-ok: ScriptHook.timeout is whole seconds
        )

        result = await run_script_hook(hook, "ctx", cwd=str(tmp_path))

        assert result.exit_code == 0, result.stderr
        seen = result.stdout.split()
        for name, value in seeded.items():
            assert f"[{value}]" in result.stdout, (name, result.stdout)
        assert "unexpanded_programfiles=0" in seen, result.stdout
        if listed:
            assert "programfiles_entry=True" in seen, (result.stdout, machine_path)

    def test_subprocess_env_caps_context_on_all_events(self):
        from kiro_crew.hooks import _hook_subprocess_env

        big = "x" * 200_000
        for event in (
            HOOK_EVENT_USER_PROMPT_SUBMIT,
            HOOK_EVENT_AGENT_SPAWN,
            HOOK_EVENT_PRE_TOOL_USE,
        ):
            hook = ScriptHook(
                id=f"env-cap-{event}",
                name="env-cap",
                event=event,
                command="echo ok",
            )
            env = _hook_subprocess_env(hook, big)
            assert env["KIROCREW_HOOK_CONTEXT"] == big[:500]

    @pytest.mark.skipif(_IS_WINDOWS, reason="systemd user-bus wrapping is POSIX-only")
    @pytest.mark.asyncio
    async def test_subprocess_routes_allowlist_through_safe_spawn_funnel(self, monkeypatch):
        """The wrapper gets bus locators without widening the hook base env."""
        secret = _SECRET
        bus_address = "unix:path=/run/user/4242/bus"
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", secret)
        seen: dict[str, object] = {}

        def safe_spawn(argv, *, env):
            seen["base_env"] = dict(env)
            wrapper_env = dict(env)
            wrapper_env["DBUS_SESSION_BUS_ADDRESS"] = bus_address
            return list(argv), wrapper_env, None

        proc = MagicMock()
        # Main's capped-output path drains proc.stdout/proc.stderr via
        # _read_capped_stream(reader.read(n)) rather than proc.communicate, and
        # feeds proc.stdin then awaits proc.wait(). Model those so the funnel's
        # env assertions below run against a process that completes cleanly.

        async def _read(_n: int, _chunks=[b"ok\n"]):
            return _chunks.pop(0) if _chunks else b""

        proc.stdout.read = AsyncMock(side_effect=_read)
        proc.stderr.read = AsyncMock(return_value=b"")
        proc.stdin.write = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdin.close = MagicMock()
        proc.wait = AsyncMock(return_value=0)
        proc.returncode = 0
        monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv", safe_spawn)
        create = AsyncMock(return_value=proc)
        monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", create)

        hook = ScriptHook(
            id="safe-funnel",
            name="safe-funnel",
            event=HOOK_EVENT_PRE_TOOL_USE,
            command="echo ok",
        )
        result = await run_script_hook(hook, "tool context")

        assert result.exit_code == 0
        base_env = seen["base_env"]
        assert isinstance(base_env, dict)
        assert "AWS_ACCESS_KEY_ID" not in base_env
        assert "DBUS_SESSION_BUS_ADDRESS" not in base_env
        assert create.await_args.kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"] == bus_address

    @pytest.mark.asyncio
    async def test_stdout_and_stderr_are_redacted_before_return(self, tmp_path):
        secret = _SECRET
        command = _script_command(
            tmp_path / "leaky_hook.py",
            "import sys\n"
            f"print({secret!r})\n"
            f"sys.stderr.write({secret!r} + '\\n')\n"
            "raise SystemExit(1)\n",
        )
        hook = ScriptHook(
            id="redacted-streams",
            name="redacted-streams",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            timeout=30,
        )

        result = await run_script_hook(hook, "ctx")

        assert secret not in result.stdout
        assert secret not in result.stderr
        assert secret not in hook.last_error
        assert "redacted" in result.stdout.lower()
        assert "redacted" in result.stderr.lower()

    @pytest.mark.asyncio
    async def test_exception_text_is_redacted_before_return_or_persistence(self):
        secret = _SECRET
        hook = ScriptHook(
            id="redacted-exception",
            name="redacted-exception",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo unreachable",
            timeout=30,
        )

        with patch(
            "kiro_crew.sandbox.wrap_argv",
            side_effect=RuntimeError(f"spawn failed for {secret}"),
        ):
            result = await run_script_hook(hook, "ctx")

        assert secret not in result.error
        assert secret not in hook.last_error
        assert "redacted" in result.error.lower()

    @pytest.mark.asyncio
    async def test_hook_updates_metadata(self):
        """Hook execution updates last_run, last_status, run_count."""
        hook = ScriptHook(
            id="test-7",
            name="metadata",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo test",
            timeout=30,
            enabled=True,
            last_run=0,
            last_status="",
            run_count=0,
        )
        await run_script_hook(hook, "test-context")
        assert hook.last_run > 0
        assert hook.last_status == "ok"
        assert hook.run_count == 1


class TestScriptHookStoreFire:
    """Test ScriptHookStore.fire() method."""

    @pytest.fixture(autouse=True)
    def _passthrough_sandbox(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))

    @pytest.mark.asyncio
    async def test_fire_enabled_hooks(self, hook_store: ScriptHookStore):
        hook1 = hook_store.create(
            {
                "name": "enabled",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo enabled",
                "timeout": 30,
                "enabled": True,
            }
        )
        hook_store.create(
            {
                "name": "disabled",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo disabled",
                "timeout": 30,
                "enabled": False,
            }
        )
        results = await hook_store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "test-context")
        assert len(results) == 1
        assert results[0].hook_id == hook1.id

    @pytest.mark.asyncio
    async def test_fire_correct_event(self, hook_store: ScriptHookStore):
        hook_store.create(
            {
                "name": "prompt-hook",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo prompt",
                "timeout": 30,
            }
        )
        hook_store.create(
            {
                "name": "tool-hook",
                "event": HOOK_EVENT_PRE_TOOL_USE,
                "command": "echo tool",
                "timeout": 30,
            }
        )
        results = await hook_store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "test-context")
        assert len(results) == 1
        assert "prompt" in results[0].stdout

    @pytest.mark.asyncio
    async def test_fire_with_matcher(self, hook_store: ScriptHookStore):
        hook_store.create(
            {
                "name": "fs-hook",
                "event": HOOK_EVENT_PRE_TOOL_USE,
                "command": "echo matched",
                "timeout": 30,
                "matcher": "fs_*",
            }
        )
        # Should match
        results = await hook_store.fire(HOOK_EVENT_PRE_TOOL_USE, "test", tool_name="fs_write")
        assert len(results) == 1
        assert "matched" in results[0].stdout

        # Should not match
        results = await hook_store.fire(HOOK_EVENT_PRE_TOOL_USE, "test", tool_name="git_commit")
        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_fire_blocking_hook(self, hook_store: ScriptHookStore):
        """Exit code 2 means blocked."""
        hook_store.create(
            {
                "name": "blocker",
                "event": HOOK_EVENT_PRE_TOOL_USE,
                "command": "exit 2",
                "timeout": 30,
            }
        )
        results = await hook_store.fire(HOOK_EVENT_PRE_TOOL_USE, "test")
        assert len(results) == 1
        assert results[0].exit_code == 2

    @pytest.mark.asyncio
    async def test_fire_multiple_hooks(self, hook_store: ScriptHookStore):
        """Multiple hooks for same event fire in order."""
        hook_store.create(
            {
                "name": "first",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo first",
                "timeout": 30,
            }
        )
        hook_store.create(
            {
                "name": "second",
                "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
                "command": "echo second",
                "timeout": 30,
            }
        )
        results = await hook_store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "test")
        assert len(results) == 2
        # Results maintain insertion order
        assert "first" in results[0].stdout
        assert "second" in results[1].stdout

    @pytest.mark.skipif(_IS_MACOS, reason="Flaky stdin piping through macOS sandbox")
    @pytest.mark.asyncio
    async def test_fire_with_tool_input(self, hook_store: ScriptHookStore, tmp_path: Path):
        """Tool input passed to hook via stdin."""
        command = _script_command(
            tmp_path / "tool_input_hook.py",
            'import sys, json; print(json.load(sys.stdin).get("tool_input", {}).get("test_key"))\n',
        )
        hook_store.create(
            {
                "name": "input-hook",
                "event": HOOK_EVENT_PRE_TOOL_USE,
                "command": command,
                "timeout": 30,
            }
        )
        results = await hook_store.fire(
            HOOK_EVENT_PRE_TOOL_USE,
            "test",
            tool_name="test_tool",
            tool_input={"test_key": "test_value"},
        )
        assert len(results) == 1
        assert "test_value" in results[0].stdout, results[0].stderr

    @pytest.mark.asyncio
    async def test_fire_no_hooks(self, hook_store: ScriptHookStore):
        """Fire with no matching hooks returns empty list."""
        results = await hook_store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "test")
        assert results == []

    @pytest.mark.asyncio
    async def test_fire_agent_spawn_returns_stdout(self, hook_store: ScriptHookStore):
        """AgentSpawn hook stdout should be available for context injection."""
        hook_store.create(
            {
                "name": "startup-prefs",
                "event": HOOK_EVENT_AGENT_SPAWN,
                "command": "echo 'Enable caveman mode'",
                "timeout": 30,
            }
        )
        results = await hook_store.fire(HOOK_EVENT_AGENT_SPAWN, "session-key")
        assert len(results) == 1
        assert results[0].succeeded
        assert "caveman" in results[0].stdout

    @pytest.mark.parametrize(("model", "expected"), [("model-x", "model-x"), (None, "<unset>")])
    @pytest.mark.asyncio
    async def test_every_hook_sees_the_session_model_only_when_known(
        self, hook_store: ScriptHookStore, tmp_path: Path, monkeypatch, model, expected
    ):
        """A stored hook and a spec hook both read it; unknown, it is unset, never the ambient one."""
        monkeypatch.setenv("KIROCREW_SESSION_MODEL", "ambient")
        body = "import os; print(os.environ.get('KIROCREW_SESSION_MODEL', '<unset>'))\n"
        command = _script_command(tmp_path / "model_hook.py", body)
        hook_store.create(
            {"name": "stored", "event": HOOK_EVENT_USER_PROMPT_SUBMIT, "command": command}
        )
        # Its own script: a spec hook with the stored hook's command is skipped.
        spec_command = _script_command(tmp_path / "model_hook_spec.py", body)
        spec = ScriptHook(id="spec:a1:x", event=HOOK_EVENT_USER_PROMPT_SUBMIT, command=spec_command)
        results = await hook_store.fire(
            HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", extra_hooks=[spec], session_model=model
        )
        assert [r.stdout.strip() for r in results] == [expected, expected], results

    @pytest.mark.parametrize("replay", [True, False])
    @pytest.mark.asyncio
    async def test_a_replayed_prompt_marks_every_hooks_stdin_only_when_asked(
        self, hook_store: ScriptHookStore, monkeypatch, replay
    ):
        """The payload a stored hook and a spec hook are handed has ``"replay": true`` only on a replay."""
        seen: list[dict] = []

        async def fake_run(hook, context="", hook_event=None, **kwargs):
            seen.append(dict(hook_event or {}))
            return ScriptHookResult(
                hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=0
            )

        monkeypatch.setattr("kiro_crew.hooks.run_script_hook", fake_run)
        hook_store.create(
            {"name": "stored", "event": HOOK_EVENT_USER_PROMPT_SUBMIT, "command": "stored"}
        )
        spec = ScriptHook(id="spec:a1:x", event=HOOK_EVENT_USER_PROMPT_SUBMIT, command="spec")
        await hook_store.fire(
            HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", extra_hooks=[spec], replay=replay
        )
        expected = [True, True] if replay else ["<absent>", "<absent>"]
        assert [p.get("replay", "<absent>") for p in seen] == expected, seen


class TestRunScriptHookSpawnForm:
    """The spawn form per platform, and the guard that keeps isolation ahead of it.

    ``run_script_hook`` hands the command to the platform's shell two different
    ways, and each way carries an invariant these tests pin. Both run on every
    platform: the assertion is about which spawn the code CHOOSES, not about
    running a shell, so a POSIX CI still catches a regression in the Windows
    branch (and vice versa).
    """

    @pytest.fixture(autouse=True)
    def _passthrough_sandbox(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))

    @staticmethod
    def _hook(command: str) -> ScriptHook:
        return ScriptHook(
            id="spawn-form",
            name="spawn-form",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            timeout=30,
            enabled=True,
        )

    @pytest.mark.asyncio
    async def test_command_reaches_the_shell_verbatim(self, monkeypatch):
        """The operator's quotes must survive to the shell unescaped.

        On Windows an argv spawn of ``["cmd", "/c", command]`` would route the
        line through ``subprocess.list2cmdline``, which backslash-escapes every
        quote — so a quoted interpreter path (unavoidable when it contains a
        space) would reach cmd.exe as a backslash-escaped ``\\"C:\\...\\"`` and
        fail. Whichever spawn this platform picks, the command string itself must
        be passed through untouched.
        """
        command = r'"C:\Program Files\Py\python.exe" -c "print(1)"'
        seen: dict[str, object] = {}

        fake_proc = MagicMock()
        fake_proc.communicate = AsyncMock(return_value=(b"", b""))
        fake_proc.returncode = 0

        async def fake_shell(cmd, **kwargs):
            seen["shell_cmd"] = cmd
            return fake_proc

        async def fake_exec(*argv, **kwargs):
            seen["argv"] = list(argv)
            return fake_proc

        # THREE layers can prepend to the argv before it reaches a real spawn:
        # wrap_argv (OS sandbox), cgroup_scope_argv (cgroup v2), and
        # create_subprocess_limited's own RLIMIT shim. Capturing at
        # create_subprocess_limited — the boundary hooks.py actually calls — sees
        # the argv hooks.py BUILT, independent of which of the three a host
        # offers. Patching asyncio.create_subprocess_exec instead made the
        # assertion host-dependent: green where no backend exists (Windows, this
        # box) and red on the namespace-sandbox job, which has all three.
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
        monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", fake_exec)
        monkeypatch.setattr("asyncio.create_subprocess_shell", fake_shell)
        monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)

        await run_script_hook(self._hook(command), "ctx")

        if _IS_WINDOWS:
            # No argv, hence no list2cmdline, hence no quote mangling.
            assert seen.get("shell_cmd") == command
            assert "argv" not in seen
        else:
            spawned = seen["argv"]
            assert isinstance(spawned, list)
            # Security layers may prepend sandbox, cgroup, resource-limit, or
            # env-unset wrappers. The shell tuple at the tail is the stable
            # contract, and its command must remain byte-for-byte unchanged.
            assert spawned[-3:] == ["/bin/sh", "-c", command]

    @pytest.mark.asyncio
    async def test_a_wrapping_sandbox_wins_over_the_shell_spawn(self, monkeypatch):
        """A wrapper that prepends argv must own the spawn, quoting notwithstanding.

        The Windows shell spawn is deliberately guarded on ``wrap_argv`` +
        ``cgroup_scope_argv`` having been no-ops. Should an isolation backend ever
        prepend anything on Windows, the shell form would silently drop that
        wrapper — so the code must fall back to the argv path instead.
        """
        monkeypatch.setattr(
            "kiro_crew.sandbox.wrap_argv", lambda argv, **k: (["sandbox-exec", *argv], None)
        )
        # cgroup_scope_argv runs AFTER wrap_argv and prepends its own launcher on
        # a cgroup-v2 host. Pin it to a no-op so only the shared env-unset shim
        # may precede the wrapper this test installed.
        monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
        seen: dict[str, object] = {}

        fake_proc = MagicMock()
        fake_proc.communicate = AsyncMock(return_value=(b"", b""))
        fake_proc.returncode = 0

        async def fake_shell(cmd, **kwargs):
            seen["shell_cmd"] = cmd
            return fake_proc

        async def fake_exec(*argv, **kwargs):
            seen["argv"] = list(argv)
            return fake_proc

        # Capture at create_subprocess_limited so its RLIMIT shim cannot alter
        # the argv built by the shared spawn funnel (see the sibling test above).
        monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", fake_exec)
        monkeypatch.setattr("asyncio.create_subprocess_shell", fake_shell)
        monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)

        await run_script_hook(self._hook("echo hi"), "ctx")

        assert "shell_cmd" not in seen, "a wrapped argv must not be discarded for a shell spawn"
        spawned = seen["argv"]
        assert isinstance(spawned, list)
        shell_start = len(spawned) - 3
        assert spawned[-3:] == (
            ["cmd", "/c", "echo hi"] if _IS_WINDOWS else ["/bin/sh", "-c", "echo hi"]
        )
        assert spawned.index("sandbox-exec") < shell_start

    @pytest.mark.asyncio
    @pytest.mark.parametrize("wrapped", [False, True], ids=["shell", "wrapped-argv"])
    async def test_a_windows_hook_spawn_opens_no_console_window(self, monkeypatch, wrapped):
        """Both Windows spawn forms carry ``CREATE_NO_WINDOW``.

        cmd.exe is a console program. A gateway with no console (``pythonw``, or a
        launcher that passes ``DETACHED_PROCESS``) makes Windows allocate one per hook:
        the shell spawn's window is hidden only by the ``SW_HIDE`` CPython adds for
        ``shell=True``, and the argv fall-through has no such hint, so without
        ``CREATE_NO_WINDOW`` its console window shows. The flag gives the hook a
        windowless console under any gateway launch, joins
        ``CREATE_NEW_PROCESS_GROUP`` (the ``taskkill /T`` reap), and stdin stays the
        event-JSON pipe. The runner is given the platform view it has on win32, so
        a POSIX CI catches a regression too.
        """
        import kiro_crew.hooks as hooks_mod

        win_no_window = 0x08000000  # winbase.h CREATE_NO_WINDOW
        win_new_group = 0x00000200  # winbase.h CREATE_NEW_PROCESS_GROUP
        win_suspended = 0x00000004  # winbase.h CREATE_SUSPENDED

        class _Win32View:
            IS_WINDOWS = True
            IS_POSIX = False
            CREATE_NEW_PROCESS_GROUP = win_new_group
            CREATE_SUSPENDED = win_suspended
            _SUBPROCESS_NO_WINDOW = win_no_window

            @staticmethod
            def start_in_tree_job(proc) -> None:
                return None

            def __getattr__(self, name):
                return getattr(platform_compat, name)

        monkeypatch.setattr(hooks_mod, "platform_compat", _Win32View())
        prefix = ["sandbox-exec"] if wrapped else []

        async def spawn_funnel(argv, *, env=None, **_kwargs):
            return [*prefix, *argv], env, None

        monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", spawn_funnel)

        stdin_seen = bytearray()
        spawns: list[tuple[str, dict]] = []

        class _Stdin:
            def write(self, data: bytes) -> None:
                stdin_seen.extend(data)

            async def drain(self) -> None:
                return None

            def close(self) -> None:
                return None

        def _finished_proc() -> SimpleNamespace:
            stdout = asyncio.StreamReader()
            stdout.feed_eof()
            stderr = asyncio.StreamReader()
            stderr.feed_eof()

            async def wait() -> int:
                return 0

            return SimpleNamespace(
                returncode=0, stdin=_Stdin(), stdout=stdout, stderr=stderr, wait=wait
            )

        async def fake_shell(cmd, **kwargs):
            spawns.append(("shell", kwargs))
            return _finished_proc()

        async def fake_limited(*argv, **kwargs):
            spawns.append(("argv", kwargs))
            return _finished_proc()

        monkeypatch.setattr("asyncio.create_subprocess_shell", fake_shell)
        monkeypatch.setattr("kiro_crew.sandbox.create_subprocess_limited", fake_limited)

        result = await run_script_hook(self._hook("echo hi"), "ctx")

        assert [form for form, _ in spawns] == ["argv" if wrapped else "shell"]
        kwargs = spawns[0][1]
        assert kwargs["creationflags"] == win_new_group | win_no_window | win_suspended
        assert kwargs["stdin"] == asyncio.subprocess.PIPE
        assert json.loads(bytes(stdin_seen))["hook_event_name"] == HOOK_EVENT_USER_PROMPT_SUBMIT
        assert result.exit_code == 0 and not result.error, result

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("drives", "spawn_cwd"),
        [({"Z:": "\\\\srv\\share"}, "Z:\\proj"), ({}, "\\\\srv\\share\\proj")],
        ids=["mapped", "unmapped"],
    )
    async def test_a_windows_hook_on_a_share_starts_in_its_mapped_drive(
        self, monkeypatch, drives, spawn_cwd
    ):
        """cmd.exe refuses a network-share working directory and starts in C:\\Windows,
        so a project-relative hook command finds nothing there. The drive letter mapped
        to the share names the same folder; a share no letter is mapped to is passed as
        before.
        """
        import kiro_crew.dashboard.chat_folders_paths as cfp
        import kiro_crew.hooks as hooks_mod

        class _Win32View:
            IS_WINDOWS = True
            IS_POSIX = False
            CREATE_NEW_PROCESS_GROUP = 0
            _SUBPROCESS_NO_WINDOW = 0

            def __getattr__(self, name):
                return getattr(platform_compat, name)

        monkeypatch.setattr(hooks_mod, "platform_compat", _Win32View())
        monkeypatch.setattr(cfp, "_mapped_drives", lambda: drives, raising=False)

        async def spawn_funnel(argv, *, env=None, **_kwargs):
            return list(argv), env, None

        monkeypatch.setattr("kiro_crew.sandbox.sandboxed_spawn_argv_async", spawn_funnel)
        spawn_cwds: list[str] = []

        async def fake_shell(cmd, **kwargs):
            spawn_cwds.append(kwargs["cwd"])
            raise OSError("spawn recorded")

        monkeypatch.setattr("asyncio.create_subprocess_shell", fake_shell)

        await run_script_hook(self._hook("python hooks\\guard.py"), cwd="\\\\srv\\share\\proj")

        assert spawn_cwds == [spawn_cwd]


class TestLastError:
    """Test that last_error is populated on failure and cleared on success."""

    @pytest.fixture(autouse=True)
    def _passthrough_sandbox(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))

    @pytest.mark.asyncio
    async def test_last_error_cleared_on_success(self):
        hook = ScriptHook(
            id="err-1",
            name="last-error-clear",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo ok",
            timeout=30,
            enabled=True,
            last_error="old error",
        )
        await run_script_hook(hook, "ctx")
        assert hook.last_status == "ok"
        assert hook.last_error == ""

    @pytest.mark.asyncio
    async def test_last_error_populated_on_non_zero_exit(self, tmp_path: Path):
        hook = ScriptHook(
            id="err-2",
            name="last-error-exit",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=_script_command(
                tmp_path / "exit_one.py",
                'import sys\nsys.stderr.write("oops\\n")\nsys.exit(1)\n',
            ),
            timeout=30,
            enabled=True,
        )
        await run_script_hook(hook, "ctx")
        assert hook.last_status == "error"
        assert "oops" in hook.last_error

    @pytest.mark.asyncio
    async def test_last_error_on_timeout(self, tmp_path: Path):
        hook = ScriptHook(
            id="err-3",
            name="last-error-timeout",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=_script_command(
                tmp_path / "last_error_timeout.py", "import time\ntime.sleep(10)\n"
            ),
            timeout=1,
            enabled=True,
        )
        await run_script_hook(hook, "ctx")
        assert hook.last_status == "timeout"
        assert "Timed out after 1s" in hook.last_error

    @pytest.mark.asyncio
    async def test_last_error_on_exit_2_blocked(self, tmp_path: Path):
        hook = ScriptHook(
            id="err-4",
            name="last-error-blocked",
            event=HOOK_EVENT_PRE_TOOL_USE,
            command=_script_command(
                tmp_path / "exit_two.py",
                'import sys\nsys.stderr.write("block-reason\\n")\nsys.exit(2)\n',
            ),
            timeout=30,
            enabled=True,
        )
        await run_script_hook(hook, "ctx")
        assert hook.last_status == "blocked"
        assert "block-reason" in hook.last_error

    @pytest.mark.asyncio
    async def test_last_error_fallback_when_no_stderr(self):
        hook = ScriptHook(
            id="err-5",
            name="last-error-no-stderr",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="exit 42",
            timeout=30,
            enabled=True,
        )
        await run_script_hook(hook, "ctx")
        assert hook.last_status == "error"
        assert "42" in hook.last_error

    def test_last_error_serialization_roundtrip(self):
        hook = ScriptHook(
            id="err-6",
            name="serial",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command="echo hi",
            last_error="something went wrong",
        )
        data = hook.to_dict()
        assert data["last_error"] == "something went wrong"
        restored = ScriptHook.from_dict(data)
        assert restored.last_error == "something went wrong"

    def test_last_error_defaults_empty_on_missing_key(self):
        hook = ScriptHook.from_dict({"id": "old", "name": "legacy"})
        assert hook.last_error == ""

    def test_last_error_redacted_on_load_from_persisted_data(self):
        # hooks.json is operator-writable; a persisted last_error can carry a
        # credential. from_dict() must scrub it before it reaches /api/hooks and
        # the dashboard InfoTip — not only the runtime write path.
        secret = _SECRET
        hook = ScriptHook.from_dict(
            {"id": "sek", "name": "leaky", "last_error": f"auth failed: {secret}"}
        )
        assert secret not in hook.last_error

    def test_last_error_non_string_persisted_defaults_empty(self):
        # A non-string last_error in persisted data must not crash the redactor
        # and must default to "".
        hook = ScriptHook.from_dict({"id": "bad", "name": "x", "last_error": 12345})
        assert hook.last_error == ""


class TestRunScriptHookShellDenyList:
    """A hook command runs via ``/bin/sh -c`` OUTSIDE the ACP tool gate, so
    ``run_script_hook`` vets it through the same shell deny-list a bash tool call
    passes. A deny-listed command is refused before it spawns; a benign one runs
    unchanged; a command denied only by a rule the user opted out of still runs.

    Every hook command here is portable across the POSIX and Windows shells: the
    witness that proves a spawn ran is the test interpreter (``_script_command``),
    not a POSIX-only utility, and the opted-out case asserts on the GATE verdict
    rather than on a command cmd.exe cannot run.
    """

    @pytest.fixture(autouse=True)
    def _passthrough_sandbox(self, _floor_monkeypatch):
        # The isolation floor's own MonkeyPatch, not the shared ``monkeypatch``:
        # an autouse fixture patching through the shared one is lifted by any test
        # that calls ``monkeypatch.undo()`` (D11), so it is undone independently.
        # Strip sandbox + cgroup wrapping so a benign command is a plain shell
        # spawn here, and the deny gate (which runs BEFORE wrap_argv) is what every
        # assertion turns on.
        _floor_monkeypatch.setattr(
            "kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None)
        )
        _floor_monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))
        # Every built-in rule ships off; these cases are about an owner who turned
        # them on, which is what the vet then enforces.
        keystone_with_builtins_on(_floor_monkeypatch)

    @pytest.mark.asyncio
    async def test_a_denylisted_command_is_refused_before_it_runs(self, tmp_path: Path):
        # A sandboxed process can plant this straight into hooks.json; the deny
        # gate is what stops the command running. ``git push origin main`` is
        # refused by the always-on git-publish floor. The witness writes a file via
        # the portable interpreter and is chained with ``&&`` BEFORE the push, so
        # had the command reached the shell the file would exist -- its absence
        # proves the refusal happened before any spawn, on POSIX and Windows alike.
        sentinel = tmp_path / "ran"
        witness = _script_command(
            tmp_path / "witness.py", f"open({str(sentinel)!r}, 'w').close()\n"
        )
        hook = ScriptHook(
            id="deny-1",
            name="denied",
            event=HOOK_EVENT_PRE_TOOL_USE,
            command=f"{witness} && git push origin main",
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "ctx")
        assert result.exit_code == 2  # PreToolUse "block tool" convention
        assert result.refused  # never ran: told apart from a hook that exited 2
        assert result.pre_tool_blocks  # a Hooks-page hook stays fail-closed
        assert not sentinel.exists(), "the denied command reached the shell"
        assert "Blocked by security policy" in result.error
        assert hook.last_status == "blocked"
        assert hook.last_error and "Blocked by security policy" in hook.last_error

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("spec_origin", "vetted"),
        [("user", False), ("project", True), ("", True)],
        ids=["user-level-spec", "project-spec", "hooks-page"],
    )
    async def test_only_a_user_level_spec_hook_skips_the_deny_list(
        self, tmp_path: Path, spec_origin: str, vetted: bool
    ):
        # The deny list guards commands a model or a sandboxed process chose. A
        # user-level spec hook is operator-written into a tree every sandboxed
        # process sees read-only, so it runs as kiro-cli runs it; a project spec
        # (an agent-writable checkout) and a Hooks-page hook stay vetted. The
        # witness runs first and the push is refused by the git-publish floor.
        sentinel = tmp_path / "ran"
        witness = _script_command(
            tmp_path / "witness.py", f"open({str(sentinel)!r}, 'w').close()\n"
        )
        hook = ScriptHook(
            id="spec:a1:PreToolUse:0",
            name="spec",
            event=HOOK_EVENT_PRE_TOOL_USE,
            # ``|| true`` keeps the exit 0 once the push itself fails to reach a remote.
            command=f"{witness} && git push origin main --dry-run >/dev/null 2>&1 || true",
            timeout=30,
            enabled=True,
            spec_origin=spec_origin,
        )
        result = await run_script_hook(hook, "ctx", cwd=str(tmp_path))
        assert result.refused is vetted
        assert sentinel.exists() is not vetted

    def test_hooks_json_cannot_claim_a_spec_origin(self):
        # The exemption is keyed on an in-memory field that from_dict never reads
        # and to_dict never writes, so a sandboxed process editing hooks.json
        # cannot opt its hook out of the deny list.
        hook = ScriptHook.from_dict(
            {"id": "spec:x", "event": HOOK_EVENT_PRE_TOOL_USE, "spec_origin": "user"}
        )
        assert hook.spec_origin == ""
        assert "spec_origin" not in ScriptHook(spec_origin="user").to_dict()

    @pytest.mark.asyncio
    async def test_a_benign_command_still_runs_unchanged(self, tmp_path: Path):
        # The no-regression half: an ordinary command matches no deny rule and runs
        # exactly as before the gate existed. The hook runs the test interpreter,
        # so the spawn is portable rather than a POSIX-only utility.
        sentinel = tmp_path / "ran"
        command = _script_command(tmp_path / "benign.py", f"open({str(sentinel)!r}, 'w').close()\n")
        hook = ScriptHook(
            id="benign-1",
            name="benign",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "ctx")
        assert result.exit_code == 0, result.error or result.stderr
        assert sentinel.exists(), "a benign hook command must still run"
        assert hook.last_status == "ok"

    @pytest.mark.asyncio
    async def test_a_command_denied_only_by_an_opted_out_rule_still_runs(
        self, tmp_path: Path, monkeypatch
    ):
        # The gate vets against the EFFECTIVE deny set the tool path uses, not every
        # built-in, so a command matching only a rule the user disabled must not be
        # blocked -- otherwise the fix would over-block the owner's own hooks.
        # ``chmod 777`` matches a disableable built-in rule (unlike the always-on
        # git-publish floor); with the effective set empty (opted out of
        # everything) the gate must let it through.
        from kiro_crew.security import is_denied

        command = f"chmod 777 {shell_quoted(tmp_path / 'probe')}"
        # Precondition: this command IS denied by default, so the pass below is the
        # opt-out at work and not a command the gate never matched.
        assert is_denied(command), "precondition: chmod 777 is a default deny rule"

        monkeypatch.setattr("kiro_crew.hooks.effective_denied_regexes_from_config", lambda: [])
        hook = ScriptHook(
            id="optout-1",
            name="optout",
            event=HOOK_EVENT_USER_PROMPT_SUBMIT,
            command=command,
            timeout=30,
            enabled=True,
        )
        result = await run_script_hook(hook, "ctx")
        # Asserted on the GATE verdict, not on chmod running: the Windows cmd shell
        # has no chmod, so the spawn's own exit is platform-specific, but "the deny
        # gate did not block it" (exit 2 is the block convention) holds on both.
        assert result.exit_code != 2
        assert hook.last_status != "blocked"


def test_the_saved_hooks_snapshot_keeps_a_hook_saved_while_one_ran(tmp_path: Path, monkeypatch):
    """A process with no hook store fires a snapshot of the saved hooks; a hook the
    Hooks page saves meanwhile stays saved."""
    import kiro_crew.hooks as hooks_mod
    from kiro_crew.config import loader
    from kiro_crew.hooks import ScriptHookResult

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", None)
    monkeypatch.setattr(hooks_mod, "get_global_hook_store", lambda: None)

    def save(hook_id: str) -> None:
        page = ScriptHookStore(config_dir=tmp_path)
        page._hooks[hook_id] = ScriptHook(
            id=hook_id, event=HOOK_EVENT_PRE_TOOL_USE, matcher="*", command=hook_id
        )
        page._save()

    save("saved")

    async def fake_run(hook, context="", hook_event=None, cwd=None):
        save("new")
        return ScriptHookResult(hook_id=hook.id, hook_name=hook.name, event=hook.event, exit_code=0)

    monkeypatch.setattr(hooks_mod, "run_script_hook", fake_run)
    assert asyncio.run(hooks_mod.permission_pre_tool_block(None, [], None, "x")) is None
    assert {h.id for h in ScriptHookStore(config_dir=tmp_path).list_all()} == {"saved", "new"}
