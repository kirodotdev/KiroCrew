"""A hook or command-cron script saved with a BOM or CRLF is refused before it runs."""

from __future__ import annotations

import os
import shlex
import sys

import pytest

from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook, run_script_hook
from kiro_crew.script_line_endings import UTF8_BOM, line_ending_refusal

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX /bin/sh -c only")

GUARD = b"#!/bin/sh\ntouch ran\nexit 2\n"


def _script(tmp_path, name: str, data: bytes) -> str:
    """Write an executable script; return it as one shell word of a command."""
    path = tmp_path / name
    path.write_bytes(data)
    path.chmod(0o755)
    return shlex.quote(str(path))


@pytest.mark.parametrize(
    ("data", "cause"),
    [
        (UTF8_BOM + GUARD, "byte-order mark"),
        (b"#!/bin/sh\r\necho ok\r\n", "CRLF"),
        (b"echo ok\r\n", "CRLF"),
        (UTF8_BOM + b"#!/bin/sh\r\necho ok\r\n", "byte-order mark"),
    ],
)
def test_a_bom_or_crlf_script_is_named(tmp_path, data, cause):
    assert cause in (line_ending_refusal(_script(tmp_path, "s.sh", data)) or "")


@pytest.mark.parametrize(
    "data",
    [
        GUARD,
        b"#!/bin/sh\necho ok\r\n",  # a CR after the first line breaks no shebang
        b"\x7fELF\x02\x01\x01\x00\r\n",  # a binary's header bytes
        b"#!/bin/sh\nprintf 'a\rb'\n",  # a quoted CR inside an LF line
        b"",
    ],
)
def test_a_clean_script_or_binary_passes(tmp_path, data):
    assert line_ending_refusal(_script(tmp_path, "s.sh", data)) is None


@pytest.mark.parametrize(
    "command", ["./s.sh --flag 'a b'", "./s.sh; echo next", "./s.sh&&echo next", "./s.sh>out"]
)
def test_the_first_word_is_found_before_an_operator(tmp_path, command):
    _script(tmp_path, "s.sh", UTF8_BOM + GUARD)
    assert line_ending_refusal(command, cwd=str(tmp_path))


def test_a_cr_past_the_first_read_on_a_long_first_line_is_found(tmp_path):
    path = _script(tmp_path, "s.sh", b"echo " + b"x" * 10_000 + b"\r\n")
    assert line_ending_refusal(path)


@pytest.mark.parametrize(
    "command",
    [
        "bash {path}",  # the interpreter reads the file, not the kernel
        "cd {dir} && ./s.sh",  # only the first word is checked
        "s.sh",  # a bare name is looked up on PATH
        "{dir}",  # a directory
        "'unterminated",
    ],
)
def test_forms_that_are_not_checked(tmp_path, command):
    path = _script(tmp_path, "s.sh", UTF8_BOM + GUARD)
    command = command.format(path=path, dir=shlex.quote(str(tmp_path)))
    assert line_ending_refusal(command, cwd=str(tmp_path)) is None


@pytest.mark.asyncio
async def test_a_bom_pre_tool_use_guard_blocks_without_running(tmp_path):
    path = _script(tmp_path, "guard.sh", UTF8_BOM + GUARD)
    hook = ScriptHook(id="g", name="g", event=HOOK_EVENT_PRE_TOOL_USE, command=path)

    result = await run_script_hook(hook, "ctx", cwd=str(tmp_path))

    # Exit 2 blocks the tool; ``refused`` stays for policy refusals.
    assert (
        result.exit_code,
        result.refused,
        "byte-order mark" in result.stderr,
        (tmp_path / "ran").exists(),
    ) == (2, False, True, False)


def test_a_crlf_command_cron_script_is_refused_without_running(tmp_path):
    from kiro_crew.cron_script import run_command_sandboxed

    # No shebang, so on POSIX the shell runs the file and its CR ends up in a file name.
    path = _script(tmp_path, "job.sh", b"touch '%s/ran'\r\n" % str(tmp_path).encode())

    result = run_command_sandboxed(path)

    assert (result["status"], "CRLF" in result["output"], any(tmp_path.glob("ran*"))) == (
        "error",
        True,
        False,
    )


def test_a_credential_path_is_never_read(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.security.is_sensitive_path", lambda path, *a: True)
    path = _script(tmp_path, "s.sh", UTF8_BOM + GUARD)
    assert line_ending_refusal(path) is None


def test_a_symlinked_script_is_judged_by_the_file_it_opens(tmp_path, monkeypatch):
    real = tmp_path / "real.sh"
    _script(tmp_path, "real.sh", UTF8_BOM + GUARD)
    (tmp_path / "link.sh").symlink_to(real)
    judged: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.security.is_sensitive_path", lambda path, *a: judged.append(path) or False
    )
    line_ending_refusal("./link.sh", cwd=str(tmp_path))
    assert judged == [os.path.realpath(real)]


def test_an_unmatched_quote_after_the_first_word_does_not_hide_it(tmp_path):
    _script(tmp_path, "s.sh", UTF8_BOM + GUARD)
    assert line_ending_refusal("./s.sh # it's a guard", cwd=str(tmp_path))
