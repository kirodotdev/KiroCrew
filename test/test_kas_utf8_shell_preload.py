"""The KAS engine's PowerShell must write UTF-8 so non-ASCII output survives."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from node_vm_child import require_node

from kiro_crew.acp import kas_transport
from kiro_crew.acp.kas_transport import build_kas_bundle_argv

KAS_UTF8_SHELL_PRELOAD = Path(kas_transport.__file__).with_name("kas_utf8_shell.cjs")

# Each real test starts a node child, and on Windows that child starts powershell.exe:
# one worker runs them, so a shard never cold-starts several at once.
pytestmark = pytest.mark.xdist_group(name="kas_utf8_shell_node")

_HARNESS = """
Object.defineProperty(process, 'platform', {value: 'win32'});
const { ChildProcess } = require('child_process');
const seen = [];
ChildProcess.prototype.spawn = function (o) { seen.push(o); };
require(process.argv[1]);
const cases = [
  {file: 'C:\\\\Windows\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe', args: ['powershell.exe', '-NoProfile', '-Command', 'ls']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', '[Console]::Out; ls']},
  {file: 'cmd.exe', args: ['cmd.exe', '/c', 'dir']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-Command', '-']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-File', 's.ps1', '-c', 'settings.json']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', 'using namespace System.IO; 1']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', '  #requires -Version 5']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', '[CmdletBinding()] param() 1']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', 'x'.repeat(32700)]},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', '# note\\n<# block #>\\n using namespace System.IO']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', 'x"'.repeat(10880)]},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', 'param($x) $x']},
];
for (const c of cases) new ChildProcess().spawn(c);
console.log(JSON.stringify(seen.map((o) => o.args)));
"""


def test_preload_is_only_on_the_windows_argv(monkeypatch):
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", False)
    assert "--require" not in build_kas_bundle_argv("node", "/e/acp-server.js", environ={})


def test_bundle_argv_carries_the_preload_before_the_engine_on_windows(monkeypatch):
    monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", True)
    argv = build_kas_bundle_argv("node", "/e/acp-server.js", environ={})
    assert argv[1:3] == ["--require", str(KAS_UTF8_SHELL_PRELOAD)]
    assert argv.index("/e/acp-server.js") > 2


def test_preload_sets_utf8_output_for_powershell_only():
    node = require_node()
    assert KAS_UTF8_SHELL_PRELOAD.is_file()
    done = subprocess.run(
        [node, "-e", _HARNESS, str(KAS_UTF8_SHELL_PRELOAD)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: bounds the node child, not a wait on state
        check=True,
    )
    ps, pwsh, cmd, stdin_form, script_form, *must_lead = json.loads(done.stdout)
    for args in (ps, pwsh):
        assert "[Console]::SetOut(" in args[3] and "[Console]::SetError(" in args[3]
        assert "[Text.UTF8Encoding]::new($false)" in args[3]
        # The native-output decoder stays the console page (a pipe like
        # `git cat-file ... | Set-Content` must not be re-decoded as UTF-8).
        assert "OutputEncoding" not in args[3]
        assert "FullLanguage" in args[3]
        assert args[3].endswith("; ls")
    assert cmd == ["cmd.exe", "/c", "dir"]
    assert stdin_form == ["pwsh.exe", "-Command", "-"]
    assert script_form == ["pwsh.exe", "-File", "s.ps1", "-c", "settings.json"]
    for args in must_lead:
        assert "SetOut" not in args[3]


_REAL_SHELL = """
const { spawn } = require('child_process');
const args = ['-NoProfile', '-Command',
  "Write-Output ([Console]::OutputEncoding.CodePage); " +
  "Write-Output $ExecutionContext.SessionState.LanguageMode; " +
  "Write-Output ('h' + [char]0xE9 + 'llo [x] ' + [char]0x65E5 + [char]0x672C)"];
console.error('engine-shape argv: powershell.exe ' + JSON.stringify(args));
const child = spawn('powershell.exe', args);
const out = [];
child.stdout.on('data', (b) => out.push(b));
child.on('close', () => process.stdout.write(Buffer.concat(out)));
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows lane")
def test_real_windows_powershell_output_survives_as_utf8():
    """The engine's own call shape (`-NoProfile -Command <text>`, stdout read as UTF-8)."""
    expected = "h\u00e9llo [x] \u65e5\u672c"
    assert KAS_UTF8_SHELL_PRELOAD.is_file()
    node = require_node()
    run = lambda *flags: subprocess.run(  # noqa: E731
        [node, *flags, "-e", _REAL_SHELL],
        capture_output=True,
        timeout=45,  # flake-ok: two probes stay under the 120 s test deadline
        check=True,
    )

    def lines(done):
        return done.stdout.decode("utf-8", "replace").split()

    before = lines(run())
    after = run("--require", str(KAS_UTF8_SHELL_PRELOAD))
    print("without preload:", before)
    print("with preload:", lines(after), after.stderr.decode("utf-8", "replace").strip())
    code_page, mode, text = before[0], before[1], " ".join(before[2:])
    if mode != "FullLanguage":
        # The preload leaves the encoding alone, so the output matches the baseline.
        assert lines(after) == before
        return
    assert after.stdout.decode("utf-8").splitlines()[2:] == [expected]
    if code_page != "65001":
        # The base behaviour: PowerShell answers in its console page, which mangles the text.
        assert text != expected


_NATIVE_PIPE = """
const { spawn } = require('child_process');
const args = ['-NoProfile', '-Command',
  "node -e 'process.stdout.write(Buffer.from([130, 10]))' | ForEach-Object { [int][char]$_[0] }"];
const child = spawn('powershell.exe', args);
const out = [];
child.stdout.on('data', (b) => out.push(b));
child.on('close', () => process.stdout.write(Buffer.concat(out)));
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows lane")
def test_real_windows_powershell_still_decodes_native_output_in_the_console_page():
    """Byte 0x82 from a native program, piped into a cmdlet, decodes as without the preload."""
    assert KAS_UTF8_SHELL_PRELOAD.is_file()
    node = require_node()
    run = lambda *flags: subprocess.run(  # noqa: E731
        [node, *flags, "-e", _NATIVE_PIPE],
        capture_output=True,
        timeout=45,  # flake-ok: two probes stay under the 120 s test deadline
        check=True,
    )
    before = run().stdout.decode("utf-8", "replace").split()
    after = run("--require", str(KAS_UTF8_SHELL_PRELOAD)).stdout.decode("utf-8", "replace").split()
    print("without preload:", before, "with preload:", after)
    assert before and after == before


_UTF8_NATIVE_PIPE = """
const { spawn } = require('child_process');
const args = ['-NoProfile', '-Command',
  "Write-Output ([Console]::OutputEncoding.CodePage); " +
  "Write-Output $ExecutionContext.SessionState.LanguageMode; " +
  "node -e 'process.stdout.write(Buffer.from([0xC3, 0xA9, 10]))' | ForEach-Object { $_ }"];
const child = spawn('powershell.exe', args);
const out = [];
child.stdout.on('data', (b) => out.push(b));
child.on('close', () => process.stdout.write(Buffer.concat(out)));
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows lane")
def test_real_windows_utf8_native_output_in_a_pipe_is_the_documented_limit():
    """UTF-8 bytes C3 A9 from a native program, piped into a cmdlet, with and without the preload.

    Without the preload PowerShell decodes and re-encodes in the console page, so the bytes
    come back unchanged on a single-byte page. With it, the decoded text is written as UTF-8:
    the limit the acp-client spec states. On code page 65001 both are unchanged.
    """
    node = require_node()
    run = lambda *flags: subprocess.run(  # noqa: E731
        [node, *flags, "-e", _UTF8_NATIVE_PIPE],
        capture_output=True,
        timeout=45,  # flake-ok: two probes stay under the 120 s test deadline
        check=True,
    )
    before = run().stdout.splitlines()
    after = run("--require", str(KAS_UTF8_SHELL_PRELOAD)).stdout.splitlines()
    print("without preload:", before, "with preload:", after)
    code_page, mode = int(before[0]), before[1]
    if mode != b"FullLanguage":
        # The preload leaves the command alone, so the output matches the baseline.
        assert after == before
        return
    raw = b"\xc3\xa9"
    decoded = raw.decode(f"cp{code_page}", "replace")
    assert before[2:] == [decoded.encode(f"cp{code_page}", "replace")]
    assert after[2:] == [decoded.encode("utf-8")]
