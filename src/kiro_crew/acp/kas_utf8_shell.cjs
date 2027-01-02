// Preloaded into the KAS engine on Windows (`node --require`).
//
// The engine runs a shell command as `powershell.exe -NoProfile -Command <text>` and
// reads its output as UTF-8, but Windows PowerShell 5.1 writes it in the console code
// page (437 on a US install), so umlauts, accents and Chinese reach the agent as `?`.
// Every child process starts through ChildProcess.prototype.spawn, so one wrapper
// there covers spawn, execFile and exec. Only the engine's own argv shape is
// rewritten: `-NoProfile -Command <text>` with nothing after the text. `-File`
// scripts, `-Command -` (stdin) and every other argument list pass through. The
// prefix points PowerShell's stdout and stderr writers at UTF-8 and leaves
// [Console]::OutputEncoding, the decoder for native programs, alone. It runs only
// in FullLanguage; Constrained Language Mode refuses it. A
// command that must open the script (`using`, `#requires`, `param(`, an attribute)
// and one too long to take the prefix under Windows' command-line limit also pass
// through unchanged.
"use strict";
if (process.platform === "win32") {
  const { ChildProcess } = require("child_process");
  const path = require("path");
  // Swap only the writers PowerShell answers through. [Console]::OutputEncoding
  // would also change how PowerShell decodes a native program's output inside a
  // pipe (`git cat-file ... | Set-Content`), so it stays the console page.
  const PREFIX =
    "if ($ExecutionContext.SessionState.LanguageMode -eq 'FullLanguage') { & { " +
    "$u = [Text.UTF8Encoding]::new($false); " +
    "$o = [IO.StreamWriter]::new([Console]::OpenStandardOutput(), $u); $o.AutoFlush = $true; [Console]::SetOut($o); " +
    "$e = [IO.StreamWriter]::new([Console]::OpenStandardError(), $u); $e.AutoFlush = $true; [Console]::SetError($e) } }; ";
  // CreateProcess refuses a command line over 32,767 units, its terminator included.
  const MAX_LINE = 32767;
  // Comments and blank space PowerShell skips before the first statement.
  const LEADING_TRIVIA = /^(?:\s+|<#[\s\S]*?#>|#(?!requires\b)[^\n]*(?:\n|$))*/i;
  const MUST_LEAD = /^(using\s|#requires\b|param\s*\(|\[\w+\s*\()/i;
  // An upper bound of one argument once libuv quotes it: two quotes, plus one
  // escape for every quote and every backslash.
  const quotedLength = (a) => a.length + 2 + (a.match(/["\\]/g) || []).length;
  const lineLength = (args) => args.reduce((n, a) => n + quotedLength(String(a)) + 1, 0);
  const original = ChildProcess.prototype.spawn;
  ChildProcess.prototype.spawn = function (options) {
    try {
      const name = path.win32.basename(String(options.file || "")).toLowerCase();
      const args = options.args;
      if ((name === "powershell.exe" || name === "pwsh.exe" || name === "powershell" || name === "pwsh") && Array.isArray(args)) {
        const text = args.length === 4 && /^-NoProfile$/i.test(args[1]) &&
          /^-Command$/i.test(args[2]) ? String(args[3]) : null;
        if (text !== null && text !== "-" && !text.startsWith(PREFIX) &&
            !MUST_LEAD.test(text.replace(LEADING_TRIVIA, ""))) {
          const next = args.slice(0, 3).concat(PREFIX + text);
          if (lineLength(next) <= MAX_LINE) {
            options = Object.assign({}, options, { args: next });
          }
        }
      }
    } catch (_) {
      // Leave the command as the engine wrote it.
    }
    return original.call(this, options);
  };
}
