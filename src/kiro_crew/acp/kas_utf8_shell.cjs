// Preloaded into the KAS engine on Windows (`node --require`).
//
// The engine runs a shell command as `powershell.exe -NoProfile -Command <text>` and
// reads its output as UTF-8, but Windows PowerShell 5.1 writes it in the console code
// page (437 on a US install), so umlauts, accents and Chinese reach the agent as `?`.
// Every child process starts through ChildProcess.prototype.spawn, so one wrapper
// there covers spawn, execFile and exec. The prefix sits in a try: Constrained
// Language Mode refuses the assignment, and the command must still run.
"use strict";
if (process.platform === "win32") {
  const { ChildProcess } = require("child_process");
  const path = require("path");
  const PREFIX =
    "try { [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false) } catch { }; ";
  const original = ChildProcess.prototype.spawn;
  ChildProcess.prototype.spawn = function (options) {
    try {
      const name = path.win32.basename(String(options.file || "")).toLowerCase();
      const args = options.args;
      if ((name === "powershell.exe" || name === "pwsh.exe" || name === "powershell" || name === "pwsh") && Array.isArray(args)) {
        const i = args.findIndex((a) => /^-c(ommand)?$/i.test(String(a)));
        if (i >= 0 && i + 1 < args.length && !String(args[i + 1]).startsWith(PREFIX)) {
          const next = args.slice();
          next[i + 1] = PREFIX + args[i + 1];
          options = Object.assign({}, options, { args: next });
        }
      }
    } catch (_) {
      // Leave the command as the engine wrote it.
    }
    return original.call(this, options);
  };
}
