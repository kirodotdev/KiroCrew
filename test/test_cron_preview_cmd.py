"""Unit tests for ``kirocrew cron preview`` CLI subcommand."""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

import pytest
from test_cron_call_tool_scan import (
    ACCOUNT_RESOURCE,
    CODEDEPLOY_TARGET,
    CONFIRM_TOKEN,
    DRIVE_ID,
    GRAPH_MESSAGE_ID,
    SERVER_ERRORS,
    PreviewingClient,
)
from test_sandbox_argv_profile import _require_live_sandbox_exec

from conftest import forget_env_at_teardown
from kiro_crew.cli_commands import _cron_preview
from kiro_crew.mcp_cron import _vet_script_file
from kiro_crew.sandbox import SandboxUnavailableError
from kiro_crew.testing.synthetic_credentials import SAMPLE_AWS_SECRET, github_classic
from kiro_crew.testing.wait import default_timeout

#: A GitHub token with a valid checksum: the scan refuses a call that carries it.
GITHUB_TOKEN = github_classic(seed=66)


@pytest.fixture(autouse=True)
def _bytecode_stays_in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep the bytecode of the script each test imports inside ``tmp_path``.

    The conftest's suite-wide ``sys.pycache_prefix`` mirrors the script's absolute path,
    which is a new ``tmp_path`` each run, so a ``.pyc`` would pile up per run and never be
    reclaimed. The teardown checks the pyc was written under ``tmp_path``.
    """
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path / "pycache"))
    yield
    script = tmp_path / "s.py"
    if not script.exists() or sys.dont_write_bytecode:
        return  # no script was imported, or this interpreter writes no bytecode anywhere
    cached = Path(importlib.util.cache_from_source(str(script)))
    assert cached.is_relative_to(tmp_path), f"bytecode for {script} would land at {cached}"
    assert cached.is_file(), f"{script} was imported but its bytecode is not at {cached}"


def _make_args(script: str, message: str = "test-msg", env: list | None = None) -> argparse.Namespace:
    return argparse.Namespace(script=script, message=message, env=env or [])


def _write_script(tmp_path: Path, name: str, code: str) -> Path:
    p = tmp_path / name
    p.write_text(code)
    return p


def _patch_resolve(tmp_path: Path, name: str = "s.py", func: str = "run"):
    """Patch resolve_script_path to allow temp dir scripts."""
    p = tmp_path / name
    return patch(
        "kiro_crew.cron_script.resolve_script_path",
        return_value=(str(p), func),
    )


class TestCronPreviewReport:
    def test_report_prints_message(self, tmp_path: Path, capsys):
        p = _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx): raise Report(f'hello {ctx.message}')\n")
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{p}:run", message="world"))
        assert "hello world" in capsys.readouterr().out


class TestCronPreviewSkip:
    def test_skip_output(self, tmp_path: Path, capsys):
        p = _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Skip\n"
            "def run(ctx): raise Skip()\n")
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{p}:run"))
        assert "Skip" in capsys.readouterr().out


class TestCronPreviewDone:
    def test_done_output(self, tmp_path: Path, capsys):
        p = _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Done\n"
            "def run(ctx): raise Done('finished')\n")
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{p}:run"))
        out = capsys.readouterr().out
        assert "Done" in out
        assert "finished" in out


class TestCronPreviewPostponedAnnotations:
    def test_dataclass_with_postponed_annotations_loads(self, tmp_path: Path, capsys):
        """``dataclasses`` resolves string annotations via ``sys.modules[cls.__module__]``,
        so preview must register the script module before executing it."""
        p = _write_script(
            tmp_path, "s.py",
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n"
            "from kiro_crew.cron_script import Report\n"
            "@dataclass\n"
            "class Item:\n"
            "    name: str\n"
            "def run(ctx): raise Report(f'item {Item(\"x\").name}')\n")
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{p}:run"))
        assert "item x" in capsys.readouterr().out


class TestCronPreviewError:
    def test_error_output(self, tmp_path: Path, capsys):
        p = _write_script(
            tmp_path, "s.py",
            "def run(ctx): raise ValueError('oops')\n")
        with _patch_resolve(tmp_path):
            with pytest.raises(SystemExit):
                _cron_preview(_make_args(f"{p}:run"))
        out = capsys.readouterr().out
        assert "Error" in out
        assert "ValueError" in out

    def test_a_muted_that_is_not_a_bool_fails_the_preview_as_it_fails_a_run(
        self, tmp_path: Path, capsys
    ):
        p = _write_script(
            tmp_path, "s.py",
            "def run(ctx): ctx.open_session('Quiet', muted='true')\n")
        with _patch_resolve(tmp_path):
            with pytest.raises(SystemExit):
                _cron_preview(_make_args(f"{p}:run"))
        out = capsys.readouterr().out
        assert "TypeError" in out, out
        assert "[open_session suppressed]" not in out, out


class TestCronPreviewEndsTheProcess:
    """A script that ends the process previews as the failed run a scheduled run makes of it.

    A scheduled run's launcher child ends with the script, before its status line, so
    the gateway files a failed run: ``Bad output:`` (``test_cron_script_status_line.py``)
    or ``Script exited with code N``, whose ``Next:`` line names this preview.
    """

    @pytest.mark.parametrize(
        "ending",
        ["sys.exit(0)", "sys.exit()", "raise SystemExit", "sys.exit(3)", "sys.exit('stop')"],
    )
    def test_a_function_that_ends_the_process_is_reported_and_audited(
        self, tmp_path: Path, capsys, ending: str
    ):
        p = _write_script(tmp_path, "s.py", f"import sys\ndef run(ctx):\n    {ending}\n")
        with _patch_resolve(tmp_path), patch("kiro_crew.cli_commands.sel") as sel:
            with pytest.raises(SystemExit) as exc:
                _cron_preview(_make_args(f"{p}:run"))
        out = capsys.readouterr().out
        assert out.count("❌ Error: the function ended the process (SystemExit: ") == 1, out
        assert "Completed" not in out
        assert exc.value.code == 1
        sel.return_value.log_api_access.assert_called_once()
        assert sel.return_value.log_api_access.call_args.kwargs["outcome"] == "error"

    def test_a_script_that_ends_the_process_on_import_is_reported_and_audited(
        self, tmp_path: Path, capsys
    ):
        # Not named s.py: the bytecode fixture checks only s.py.
        _write_script(tmp_path, "exits.py", "import sys\nsys.exit(0)\ndef run(ctx): pass\n")
        with _patch_resolve(tmp_path, name="exits.py"), patch("kiro_crew.cli_commands.sel") as sel:
            with pytest.raises(SystemExit) as exc:
                _cron_preview(_make_args(f"{tmp_path / 'exits.py'}:run"))
        out = capsys.readouterr()
        assert out.err.startswith(f"Error: cannot load {tmp_path / 'exits.py'}: SystemExit: 0\n")
        assert out.out == ""
        assert exc.value.code == 1
        sel.return_value.log_api_access.assert_called_once()
        assert sel.return_value.log_api_access.call_args.kwargs["outcome"] == "error"
        assert "_cron_preview_module" not in sys.modules


class TestCronPreviewValidation:
    def test_invalid_format_no_colon(self):
        with pytest.raises(SystemExit):
            _cron_preview(_make_args("/some/path.py"))

    def test_nonexistent_script(self):
        with pytest.raises(SystemExit):
            _cron_preview(_make_args("~/.kirocrew/crons/nonexistent.py:run"))

    def test_permission_error_rejected(self, capsys):
        """resolve_script_path rejects scripts that fail validation."""
        with patch(
            "kiro_crew.cron_script.resolve_script_path",
            side_effect=PermissionError("blocked by policy"),
        ):
            with pytest.raises(SystemExit):
                _cron_preview(_make_args("~/.kirocrew/crons/bad.py:run"))
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == "Error: blocked by policy\n"

    @pytest.mark.parametrize(
        "error",
        [
            RuntimeError("Symlink loop from '/home/u/.kiro/crew/crons/loop.py'"),
            OSError(36, "File name too long"),
        ],
        ids=["symlink-loop", "name-too-long"],
    )
    def test_a_script_path_the_resolver_cannot_follow_is_refused(self, capsys, error):
        """The errors cron add already refuses with one line end preview the same way."""
        outcome: object = None
        with patch("kiro_crew.cron_script.resolve_script_path", side_effect=error):
            try:
                _cron_preview(_make_args("~/.kiro/crew/crons/loop.py:run"))
            except SystemExit as exc:
                outcome = exc.code
            except (RuntimeError, OSError) as exc:
                outcome = f"escaped as {type(exc).__name__}"
        assert outcome == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == f"Error: {error}\n"

    def test_a_script_the_scheduled_run_refuses_is_refused_before_it_is_imported(
        self, tmp_path: Path, capsys
    ):
        # Not named s.py: the bytecode fixture expects s.py to be imported,
        # and this script never is.
        script = _write_script(
            tmp_path,
            "refused.py",
            "STORE = '~/.kiro/crew/cron-store'\n"
            "print('module body ran')\n"
            "def run(ctx): pass\n",
        )
        refusal = _vet_script_file(str(script))
        assert refusal and refusal.startswith("Error: cron script blocked: ")
        with (
            _patch_resolve(tmp_path, name="refused.py"),
            patch("kiro_crew.cli_commands.sel") as sel,
            pytest.raises(SystemExit) as exc,
        ):
            _cron_preview(_make_args(f"{script}:run"))
        assert exc.value.code == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == f"{refusal}\n"
        sel.return_value.log_api_access.assert_called_once()
        audited = sel.return_value.log_api_access.call_args.kwargs
        assert audited["outcome"] == "denied"
        assert audited["resources"] == f"script={script}:run reason=script_check"

    def test_unloadable_script_refused_on_stderr(self, tmp_path: Path, capsys):
        # Not named s.py: the bytecode fixture expects s.py to be imported,
        # and this script never is.
        _write_script(tmp_path, "unloadable.py", "def run(ctx): pass\n")
        with (
            _patch_resolve(tmp_path, name="unloadable.py"),
            patch("importlib.util.spec_from_file_location", return_value=None),
        ):
            with pytest.raises(SystemExit) as exc:
                _cron_preview(_make_args(f"{tmp_path / 'unloadable.py'}:run"))
        assert exc.value.code == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err.startswith("Error: cannot load ")

    def test_script_that_fails_to_import_is_reported_and_audited(self, tmp_path: Path, capsys):
        # Not named s.py: the bytecode fixture checks only s.py.
        _write_script(
            tmp_path, "broken.py", "import kirocrew_no_such_module_xyz\ndef run(ctx): pass\n"
        )
        with _patch_resolve(tmp_path, name="broken.py"), patch(
            "kiro_crew.cli_commands.sel"
        ) as sel:
            try:
                _cron_preview(_make_args(f"{tmp_path / 'broken.py'}:run"))
            except SystemExit as exc:
                code = exc.code
            except Exception as exc:
                pytest.fail(f"the load error escaped the CLI as a traceback: {exc!r}")
            else:
                pytest.fail("a script that fails to import must exit 1")
        assert code == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err.startswith(
            f"Error: cannot load {tmp_path / 'broken.py'}: ModuleNotFoundError: "
        )
        sel.return_value.log_api_access.assert_called_once()
        assert sel.return_value.log_api_access.call_args.kwargs["outcome"] == "error"
        assert "_cron_preview_module" not in sys.modules

    def test_missing_function(self, tmp_path: Path, capsys):
        _write_script(tmp_path, "s.py", "def other(ctx): pass\n")
        with _patch_resolve(tmp_path, func="run"):
            with pytest.raises(SystemExit):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr()
        assert out.out == ""
        assert "Error: function 'run' not found in " in out.err

    def test_async_function_rejected(self, tmp_path: Path, capsys):
        _write_script(tmp_path, "s.py", "async def run(ctx): pass\n")
        with _patch_resolve(tmp_path):
            with pytest.raises(SystemExit):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr()
        assert out.out == ""
        assert "Error: function 'run' is async" in out.err


class TestCronPreviewEnv:
    def test_env_vars_set(self, tmp_path: Path, capsys, monkeypatch):
        # `--env` is applied to the LIVE process environment (the script reads it
        # through os.environ), and the preview does not undo it -- so without this
        # the variable outlived the test and reached later ones on the worker.
        forget_env_at_teardown(monkeypatch, "TEST_CRON_VAR")
        _write_script(
            tmp_path, "s.py",
            "import os\n"
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx): raise Report(os.environ.get('TEST_CRON_VAR', 'MISSING'))\n")
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run", env=["TEST_CRON_VAR=hello123"]))
        assert "hello123" in capsys.readouterr().out


class TestCronPreviewCallToolPath:
    """Tests for the security-relevant call_tool path: redaction, SEL audit, notify."""

    def test_call_tool_redacts_credentials(self, tmp_path: Path, capsys):
        """Tool args are redacted before passing to McpToolClient."""
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    result = ctx.call_tool('builder-mcp', 'ReadInternalWebsites',\n"
            "        {'inputs': ['https://example.com']})\n"
            "    raise Report('ok')\n")
        call_args = []
        mock_client = type("MC", (), {
            "call_tool": lambda self, tool, args: (call_args.append(args), "result")[1],
            "close": lambda self: None,
        })()
        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", return_value=mock_client):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        # Verify call was made (redaction doesn't alter clean inputs)
        assert len(call_args) == 1
        assert call_args[0] == {"inputs": ["https://example.com"]}

    def test_call_tool_audits_via_sel(self, tmp_path: Path, capsys):
        """SEL log_tool_invocation fires for each call_tool."""
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    ctx.call_tool('builder-mcp', 'ReadInternalWebsites', {'inputs': []})\n"
            "    raise Report('done')\n")
        mock_client = type("MC", (), {
            "call_tool": lambda self, tool, args: "result",
            "close": lambda self: None,
        })()
        sel_calls = []
        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", return_value=mock_client):
                with patch("kiro_crew.cli_commands.sel") as mock_sel:
                    mock_sel.return_value.log_tool_invocation = lambda **kw: sel_calls.append(kw)
                    mock_sel.return_value.log_api_access = lambda **kw: None
                    _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        assert any(c.get("tool_name") == "builder-mcp/ReadInternalWebsites" for c in sel_calls)
        assert any(c.get("outcome") == "ok" for c in sel_calls)

    def test_call_tool_keeps_one_server_per_name_until_the_script_returns(
        self, tmp_path: Path, capsys
    ):
        """Two calls to one server start one client, closed once, after the script returned."""
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    ctx.call_tool('builder-mcp', 'ReadInternalWebsites', {'inputs': []})\n"
            "    ctx.call_tool('builder-mcp', 'InternalSearch', {'query': 'x'})\n"
            "    raise Report('done')\n")
        events: list[str] = []

        class _FakeClient:
            def __init__(self, server, session_key="", answer_by=None):
                events.append(f"start {server} session_key={session_key!r}")

            def call_tool(self, tool, args):
                events.append(f"call {tool}")
                return "result"

            def is_running(self):
                return True

            def close(self):
                events.append("close")

        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", _FakeClient):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        assert "done" in capsys.readouterr().out
        assert events == [
            "start builder-mcp session_key=''",
            "call ReadInternalWebsites",
            "call InternalSearch",
            "close",
        ]

    def test_call_tool_sends_identifiers_as_written_and_refuses_a_credential(
        self, tmp_path: Path, capsys
    ):
        """The production scan: ids reach the server byte-identical, and a call the scan
        would change is refused by path before the server, its value never printed."""
        calls = [
            {"message_id": GRAPH_MESSAGE_ID},
            {"driveId": DRIVE_ID},
            {"targetNames": [ACCOUNT_RESOURCE]},
            {"targetNames": [CODEDEPLOY_TARGET]},
        ]
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            f"    for args in {calls!r}:\n"
            "        ctx.call_tool('srv', 'get', args)\n"
            "    try:\n"
            f"        ctx.call_tool('srv', 'post', {{'text': 'rotate ' + {GITHUB_TOKEN!r}}})\n"
            "    except ValueError as exc:\n"
            "        raise Report(str(exc))\n"
            "    raise Report('sent')\n")
        received = []
        mock_client = type("MC", (), {
            "call_tool": lambda self, tool, args: (received.append(args), "result")[1],
            "is_running": lambda self: True,
            "close": lambda self: None,
        })()
        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", return_value=mock_client):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert received == calls
        assert "not sent: args.text reads as a credential" in out
        assert GITHUB_TOKEN not in out

    def test_call_tool_sends_a_server_its_own_confirm_token_back(self, tmp_path: Path, capsys):
        """The production rule: a token that reads as a credential only beside ``token`` is
        refused until the same server has returned it, then sent to it as written."""
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    try:\n"
            f"        ctx.call_tool('srv', 'confirm', {{'token': {CONFIRM_TOKEN!r}}})\n"
            "    except ValueError as exc:\n"
            "        print('first:', exc)\n"
            "    minted = ctx.call_tool('srv', 'begin', {})\n"
            "    ctx.call_tool('srv', 'confirm', {'token': minted})\n"
            "    raise Report('sent')\n")
        received = []
        mock_client = type("MC", (), {
            "call_tool": lambda self, tool, args: (
                received.append((tool, args)), CONFIRM_TOKEN if tool == "begin" else "ok"
            )[1],
            "is_running": lambda self: True,
            "close": lambda self: None,
        })()
        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", return_value=mock_client):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        refused = "first: call_tool('srv', 'confirm') not sent: args.token reads as a credential"
        assert f"{refused} beside its name" in out
        assert CONFIRM_TOKEN not in out
        assert received == [("begin", {}), ("confirm", {"token": CONFIRM_TOKEN})]
        assert "Report:\nsent" in out

    def test_call_tool_sends_a_server_the_confirm_token_it_sent_in_an_error(
        self, tmp_path: Path, capsys
    ):
        """The production rule for a token the server handed out in a tool error result."""
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import McpToolError, Report\n"
            "def run(ctx):\n"
            "    try:\n"
            "        ctx.call_tool('srv', 'delete', {})\n"
            "    except McpToolError as exc:\n"
            f"        assert {CONFIRM_TOKEN!r} in str(exc)\n"
            f"    ctx.call_tool('srv', 'confirm', {{'token': {CONFIRM_TOKEN!r}}})\n"
            "    raise Report('sent')\n")
        received: list = []
        client = PreviewingClient("srv", received, SERVER_ERRORS["tool error result"])
        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", return_value=client):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert received == [("srv", "delete", {}), ("srv", "confirm", {"token": CONFIRM_TOKEN})]
        assert "Report:\nsent" in out

    def test_notify_prints_suppressed(self, tmp_path: Path, capsys):
        """ctx.notify() prints suppression message instead of delivering."""
        _write_script(
            tmp_path, "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    ctx.notify('hello world')\n"
            "    raise Report('done')\n")
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert "[notify suppressed]" in out
        assert "hello world" in out


#: The words of the note preview prints after a call a nested sandbox refused.
NESTED_SANDBOX_NOTE = "this preview runs inside a macOS sandbox"

#: A script that swallows its call's error, as a monitor cron does, and prints its kind.
SWALLOWING_SCRIPT = (
    "from kiro_crew.cron_script import Skip\n"
    "def run(ctx):\n"
    "    try:\n"
    "        ctx.call_tool('srv', 'get', {})\n"
    "    except Exception as exc:\n"
    "        print('kind=' + str(getattr(exc, 'kind', None)))\n"
    "        raise Skip()\n"
)


class TestCronPreviewNestedSandboxNote:
    """A call refused because Seatbelt cannot nest ends the preview with one note on stderr,
    even when the script caught the error."""

    @pytest.mark.parametrize(("kind", "noted"), [("foreign_sandbox", True), ("no_backend", False)])
    def test_the_note_follows_only_a_nested_sandbox_refusal(
        self, tmp_path: Path, capsys, kind: str, noted: bool
    ):
        _write_script(tmp_path, "s.py", SWALLOWING_SCRIPT)
        refusal = SandboxUnavailableError("refused", kind=kind, detail="probe")
        with _patch_resolve(tmp_path):
            with patch("kiro_crew.cron_script.McpToolClient", side_effect=refusal):
                _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        captured = capsys.readouterr()
        assert f"kind={kind}" in captured.out
        assert "Skip" in captured.out
        assert (NESTED_SANDBOX_NOTE in captured.err) is noted

    def test_a_real_nested_seatbelt_refusal_ends_the_preview_with_the_note(self, tmp_path: Path):
        """macOS only: preview runs inside a sandbox it did not build, so the kernel refuses
        the server's own sandbox, and the swallowed refusal still gets its note.

        The child starts with the backend already cached as ``sandbox-exec``, as in a process
        whose probe passed before it was confined, or on a macOS whose probe passes inside a
        sandbox. Without that, the probe itself refuses inside the outer sandbox and raises
        the typed error before the server starts, so the path under test is never reached."""
        _require_live_sandbox_exec()
        # Not ``s.py``: a ``-B`` child, not this process, imports it, so no bytecode
        # lands where the autouse fixture looks.
        script = _write_script(tmp_path, "nested.py", SWALLOWING_SCRIPT)
        child = (
            "import argparse, sys\n"
            "from unittest.mock import patch\n"
            "from kiro_crew.cli_commands import _cron_preview\n"
            "import kiro_crew.sandbox_wrap as sandbox_wrap\n"
            "sandbox_wrap._backend = 'sandbox-exec'\n"
            "script = sys.argv[1]\n"
            "srv = ([sys.executable, '-c', 'pass'], {})\n"
            "args = argparse.Namespace(script=script + ':run', message='m', env=[])\n"
            "found = (script, 'run')\n"
            "with patch('kiro_crew.cron_script.resolve_script_path', return_value=found):\n"
            "    with patch('kiro_crew.cron_script_mcp._resolve_mcp_server', return_value=srv):\n"
            "        _cron_preview(args)\n"
        )
        # The child reads no settings of the real user: every home it resolves is here.
        home = tmp_path / "user"
        home.mkdir()
        env = {
            **os.environ,
            "HOME": str(home),
            "KIRO_HOME": str(home / ".kiro"),
            "KIROCREW_HOME": str(home / ".kiro" / "crew"),
        }
        result = subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)"]
            + [sys.executable, "-I", "-B", "-c", child, str(script)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=tmp_path,
            timeout=default_timeout(),
            check=False,
        )
        assert "kind=foreign_sandbox" in result.stdout, (result.stdout, result.stderr)
        assert NESTED_SANDBOX_NOTE in result.stderr, result.stderr


class TestCronPreviewNotifyParity:
    """The preview ctx must accept everything production ScriptContext.notify accepts.

    A monitor cron exists to speak up; `session="origin"` is the documented way to
    reach the chat that created it. A preview that only validates the silent branch
    validates nothing that matters, and a TypeError there reads exactly like a script
    bug -- inviting the "fix" of dropping the kwarg, which silently breaks delivery.
    """

    def test_notify_accepts_documented_routing_kwarg(self, tmp_path: Path, capsys):
        _write_script(
            tmp_path,
            "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    ctx.notify('stall suspected', session='origin')\n"
            "    raise Report('done')\n",
        )
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert "[notify suppressed]" in out
        assert "stall suspected" in out
        # Routing surfaced, not swallowed: preview is how you confirm where it goes.
        assert "origin" in out
        assert "Error" not in out

    def test_notify_signature_derived_from_production(self, tmp_path: Path, capsys):
        """Expectations come from ScriptContext.notify itself, so future drift fails here."""
        _write_script(
            tmp_path,
            "s.py",
            "import inspect\n"
            "from kiro_crew.cron_script import Report, ScriptContext\n"
            "def run(ctx):\n"
            "    prod = inspect.signature(ScriptContext.notify)\n"
            "    stub = inspect.signature(ctx.notify)\n"
            "    # Same first parameter name, so keyword calls work in both.\n"
            "    assert list(stub.parameters)[0] == list(prod.parameters)[1]\n"
            "    # Anything production can bind, the stub must bind too.\n"
            "    call = {'session': 'origin', 'channel': 'C123'}\n"
            "    prod.bind(object(), 'x', **call)\n"
            "    stub.bind('x', **call)\n"
            "    raise Report('parity ok')\n",
        )
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert "parity ok" in out
        assert "Error" not in out

    def test_notify_redacts_credentials_in_text_and_kwargs(self, tmp_path: Path, capsys):
        """Production redacts before sending; preview must redact before printing."""
        _write_script(
            tmp_path,
            "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    ctx.notify('leak aws_secret_access_key=" "Qh4Tm2Vx9KpRc/Z8Nw3Hd/" "Jf1Lb5Gs0Ye9Ua2WkE',\n"
            f"               detail='token {GITHUB_TOKEN}')\n"
            "    raise Report('done')\n",
        )
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert SAMPLE_AWS_SECRET not in out
        # The kwarg value is redacted too, not just the text. A labelled AWS secret
        # inside the kwargs' JSON string is an assignment in a quoted string, which
        # the rule table does not read; a token by its format is read anywhere.
        assert GITHUB_TOKEN not in out
        assert "REDACTED" in out


class TestCronPreviewMatchesScriptContext:
    """A script that runs as a cron must preview: same methods, same parameters."""

    def test_every_public_method_has_production_parameters(self, tmp_path: Path, capsys):
        _write_script(
            tmp_path,
            "s.py",
            "import inspect\n"
            "from kiro_crew.cron_script import Report, ScriptContext\n"
            "def shape(fn):\n"
            "    params = inspect.signature(fn).parameters.values()\n"
            "    return [(p.name, p.kind, p.default) for p in params if p.name != 'self']\n"
            "def run(ctx):\n"
            "    methods = inspect.getmembers(ScriptContext, inspect.isfunction)\n"
            "    drift = [name for name, fn in methods if not name.startswith('_')\n"
            "             and (not hasattr(ctx, name) or shape(fn) != shape(getattr(ctx, name)))]\n"
            "    raise Report(f'drift={drift}')\n",
        )
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        assert "drift=[]" in capsys.readouterr().out

    def test_session_and_crew_log_calls_print_redacted_and_return_stand_ins(
        self, tmp_path: Path, capsys
    ):
        _write_script(
            tmp_path,
            "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    folders = ctx.list_session_folders()\n"
            "    folder = ctx.create_session_folder('Reports')\n"
            "    slot = ctx.open_session('Daily', folder_id=folder['id'])\n"
            "    key = 'aws_secret_access_key=' + 'Qh4Tm2Vx9KpRc/Z8Nw3Hd/' 'Jf1Lb5Gs0Ye9Ua2WkE'\n"
            "    sent = ctx.send_to_session(slot, key)['ok']\n"
            "    mode = ctx.set_session_mode(slot, 'trust_reads')['mode']\n"
            "    closed = ctx.close_session(slot)['ok']\n"
            "    logged = ctx.crew_log_append('note', {'text': key}, max_age_s=120)\n"
            "    logged = logged['recorded']['type']\n"
            "    raise Report(f'{len(folders)} {slot} {sent} {mode} {closed} {logged}')\n",
        )
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        for method in (
            "list_session_folders",
            "create_session_folder",
            "open_session",
            "send_to_session",
            "set_session_mode",
            "close_session",
            "crew_log_append",
        ):
            assert f"[{method} suppressed]" in out, out
        assert SAMPLE_AWS_SECRET not in out
        assert "REDACTED" in out
        assert "0 preview-dry-run-slot True trust_reads True note" in out, out

    def test_dashboard_read_stand_in_has_the_shape_a_script_indexes(self, tmp_path: Path, capsys):
        _write_script(
            tmp_path,
            "s.py",
            "from kiro_crew.cron_script import Report\n"
            "def run(ctx):\n"
            "    read = ctx.dashboard_read()['read']\n"
            "    raise Report(f\"{read['fields']} {read['missing']} {read['stale_after']}\")\n",
        )
        with _patch_resolve(tmp_path):
            _cron_preview(_make_args(f"{tmp_path / 's.py'}:run"))
        out = capsys.readouterr().out
        assert "[dashboard_read suppressed]" in out, out
        assert "{} [] {}" in out, out
