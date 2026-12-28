"""The KAS engine's PowerShell must write UTF-8 so non-ASCII output survives."""

from __future__ import annotations

import ctypes
import json
import shutil
import subprocess
import sys

import pytest

from kiro_crew.acp.kas_transport import (
    KAS_UTF8_SHELL_PRELOAD,
    _utf8_shell_preload_args,
    build_kas_bundle_argv,
)

_HARNESS = """
Object.defineProperty(process, 'platform', {value: 'win32'});
const { ChildProcess } = require('child_process');
const seen = [];
ChildProcess.prototype.spawn = function (o) { seen.push(o); };
require(process.argv[1]);
const cases = [
  {file: 'C:\\\\Windows\\\\System32\\\\WindowsPowerShell\\\\v1.0\\\\powershell.exe', args: ['powershell.exe', '-NoProfile', '-Command', 'ls']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-NoProfile', '-Command', 'ls']},
  {file: 'cmd.exe', args: ['cmd.exe', '/c', 'dir']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-Command', '-']},
  {file: 'pwsh.exe', args: ['pwsh.exe', '-File', 's.ps1', '-c', 'settings.json']},
];
for (const c of cases) new ChildProcess().spawn(c);
console.log(JSON.stringify(seen.map((o) => o.args)));
"""


def test_preload_is_only_on_the_windows_argv(monkeypatch):
    monkeypatch.setattr("kiro_crew.acp.kas_transport.platform_compat.IS_WINDOWS", False)
    assert _utf8_shell_preload_args() == []
    monkeypatch.setattr("kiro_crew.acp.kas_transport.platform_compat.IS_WINDOWS", True)
    assert _utf8_shell_preload_args() == ["--require", str(KAS_UTF8_SHELL_PRELOAD)]
    assert KAS_UTF8_SHELL_PRELOAD.is_file()


def test_bundle_argv_carries_the_preload_before_the_engine_on_windows(monkeypatch):
    monkeypatch.setattr("kiro_crew.acp.kas_transport.platform_compat.IS_WINDOWS", True)
    argv = build_kas_bundle_argv("node", "/e/acp-server.js", environ={})
    assert argv[1:3] == ["--require", str(KAS_UTF8_SHELL_PRELOAD)]
    assert argv.index("/e/acp-server.js") > 2


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_preload_sets_utf8_output_for_powershell_only():
    done = subprocess.run(
        ["node", "-e", _HARNESS, str(KAS_UTF8_SHELL_PRELOAD)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: bounds the node child, not a wait on state
        check=True,
    )
    ps, pwsh, cmd, stdin_form, script_form = json.loads(done.stdout)
    for args in (ps, pwsh):
        assert "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)" in args[3]
        assert "FullLanguage" in args[3]
        assert args[3].endswith("; ls")
    assert cmd == ["cmd.exe", "/c", "dir"]
    assert stdin_form == ["pwsh.exe", "-Command", "-"]
    assert script_form == ["pwsh.exe", "-File", "s.ps1", "-c", "settings.json"]


_REAL_SHELL = """
const { spawn } = require('child_process');
const args = ['-NoProfile', '-Command',
  "Write-Output ('h' + [char]0xE9 + 'llo [x] ' + [char]0x65E5 + [char]0x672C)"];
console.error('engine-shape argv: powershell.exe ' + JSON.stringify(args));
const child = spawn('powershell.exe', args);
const out = [];
child.stdout.on('data', (b) => out.push(b));
child.on('close', () => process.stdout.write(Buffer.concat(out)));
"""


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("node") is None, reason="Windows lane")
def test_real_windows_powershell_output_survives_as_utf8():
    """The engine's own call shape (`-NoProfile -Command <text>`, stdout read as UTF-8)."""
    expected = "h\u00e9llo [x] \u65e5\u672c"
    run = lambda *flags: subprocess.run(  # noqa: E731
        ["node", *flags, "-e", _REAL_SHELL],
        capture_output=True,
        timeout=120,  # flake-ok: bounds the node child, not a wait on state
        check=True,
    )
    before = run()
    after = run("--require", str(KAS_UTF8_SHELL_PRELOAD))
    print("without preload:", before.stdout.decode("utf-8", "replace").strip())
    print("with preload:", after.stdout.decode("utf-8", "replace").strip())
    print(after.stderr.decode("utf-8", "replace").strip())
    assert after.stdout.decode("utf-8").strip() == expected
    if ctypes.windll.kernel32.GetOEMCP() != 65001:
        # The base behaviour: without the preload the console page mangles the text.
        assert before.stdout.decode("utf-8", "replace").strip() != expected
