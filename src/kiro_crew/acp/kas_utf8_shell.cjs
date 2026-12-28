// Preloaded into the KAS engine on Windows (`node --require`).
//
// The engine runs a shell command as `powershell.exe -NoProfile -Command <text>` and
// reads its output as UTF-8, but Windows PowerShell 5.1 writes it in the console code
// page (437 on a US install), so umlauts, accents and Chinese reach the agent as `?`.
// Every child process starts through ChildProcess.prototype.spawn, so one wrapper
// there covers spawn, execFile and exec. Only the engine's own argv shape is
// rewritten: `-NoProfile -Command <text>` with nothing after the text. `-File`
// scripts, `-Command -` (stdin) and every other argument list pass through. The
// assignment runs only in FullLanguage; Constrained Language Mode refuses it. A
// command that must open the script (`using`, `#requires`, `param(`, an attribute)
// and one too long to take the prefix under Windows' command-line limit also pass
// through unchanged.
"use strict";
if (process.platform === "win32") {
  const { ChildProcess } = require("child_process");
  const path = require("path");
  const PREFIX =
    "if ($ExecutionContext.SessionState.LanguageMode -eq 'FullLanguage') " +
    "{ [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) }; ";
  // shortcut: a fixed margin under the 32,767-unit CreateProcess limit for the
  // node, flags and quoting around the text; measure the real line if one trips it.
  const MAX_TEXT = 32767 - 1024;
  const MUST_LEAD = /^\s*(using\s|#requires\b|param\s*\(|\[\w+\s*\()/i;
  const original = ChildProcess.prototype.spawn;
  ChildProcess.prototype.spawn = function (options) {
    try {
      const name = path.win32.basename(String(options.file || "")).toLowerCase();
      const args = options.args;
      if ((name === "powershell.exe" || name === "pwsh.exe" || name === "powershell" || name === "pwsh") && Array.isArray(args)) {
        const text = args.length === 4 && /^-NoProfile$/i.test(args[1]) &&
          /^-Command$/i.test(args[2]) ? String(args[3]) : null;
        if (text !== null && text !== "-" && !text.startsWith(PREFIX) &&
            !MUST_LEAD.test(text) && PREFIX.length + text.length <= MAX_TEXT) {
          const next = args.slice(0, 3).concat(PREFIX + text);
          options = Object.assign({}, options, { args: next });
        }
      }
    } catch (_) {
      // Leave the command as the engine wrote it.
    }
    return original.call(this, options);
  };
}
