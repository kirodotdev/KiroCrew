const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const {
  defaultWindowsRoot,
  parseNetstatListenPids,
  windowsGatewayExecutablePaths,
  windowsSystemToolPaths,
  windowsListenPids,
  windowsProcessCommand,
  windowsTaskkill,
  windowsTaskkillTree,
} = require("../windows-port");
const {
  classifyPortOwner,
  forceStopPort,
  isKirocrewCommand,
} = require("../gateway-stop");

const TEST_TOOLS = windowsSystemToolPaths("D:\\Windows");

test("the tool table's Windows directory is the kernel's before any SystemRoot", () => {
  const kernel = (answer) => ({
    realpathSync: {
      native: (p) => {
        assert.strictEqual(p, "\\\\?\\GLOBALROOT\\SystemRoot");
        if (answer instanceof Error) throw answer;
        return answer;
      },
    },
  });
  const planted = { SystemRoot: "E:\\Windows" };
  assert.strictEqual(
    defaultWindowsRoot("win32", kernel("\\\\?\\D:\\Windows"), planted),
    "D:\\Windows"
  );
  // No plain `X:\Windows` from the kernel: the variables, as before, then `C:\Windows`.
  assert.strictEqual(defaultWindowsRoot("win32", kernel(new Error("ENOENT")), planted), "E:\\Windows");
  assert.strictEqual(defaultWindowsRoot("win32", kernel("\\\\?\\D:\\Other"), { WINDIR: "D:\\Windows" }), "D:\\Windows");
  assert.strictEqual(defaultWindowsRoot("win32", kernel(new Error("ENOENT")), {}), "C:\\Windows");
  assert.strictEqual(defaultWindowsRoot("linux", kernel("\\\\?\\D:\\Windows"), planted), "C:\\Windows");
});

test("windowsSystemToolPaths resolves every utility beneath the system root", () => {
  assert.deepStrictEqual(TEST_TOOLS, {
    netstat: "D:\\Windows\\System32\\netstat.exe",
    powershell:
      "D:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
    wmic: "D:\\Windows\\System32\\wbem\\wmic.exe",
    taskkill: "D:\\Windows\\System32\\taskkill.exe",
    wsl: "D:\\Windows\\System32\\wsl.exe",
  });
  assert.throws(
    () => windowsSystemToolPaths(".\\hostile"),
    /system root must be a drive-root Windows directory/
  );
  assert.throws(
    () => windowsSystemToolPaths("D:\\hostile\\Windows"),
    /system root must be a drive-root Windows directory/
  );
});

test("windowsGatewayExecutablePaths resolves the executables a launcher can spawn", () => {
  assert.deepStrictEqual(
    windowsGatewayExecutablePaths(
      "D:\\KiroCrew\\resources\\backend-dist\\kirocrew-backend\\bin\\kirocrew.cmd"
    ),
    ["D:\\KiroCrew\\resources\\backend-dist\\kirocrew-backend\\python.exe"]
  );
  assert.deepStrictEqual(
    windowsGatewayExecutablePaths("D:\\venv\\Scripts\\kirocrew.exe"),
    [
      "D:\\venv\\Scripts\\kirocrew.exe",
      "D:\\venv\\Scripts\\python.exe",
      "D:\\venv\\python.exe",
    ]
  );
  assert.deepStrictEqual(
    windowsGatewayExecutablePaths("kirocrew.exe", { pathEnv: "" }),
    []
  );
});

test("windowsGatewayExecutablePaths resolves a PATH-launched executable", () => {
  const expected = "D:\\Kiro Crew\\Scripts\\kirocrew.exe";
  const probed = [];
  const resolved = windowsGatewayExecutablePaths("kirocrew.exe", {
    pathEnv: 'C:\\Other;"D:\\Kiro Crew\\Scripts"',
    accessSync: (candidate) => {
      probed.push(candidate);
      if (candidate !== expected) throw new Error("ENOENT");
    },
  });
  assert.deepStrictEqual(resolved, [
    expected,
    "D:\\Kiro Crew\\Scripts\\python.exe",
    "D:\\Kiro Crew\\python.exe",
  ]);
  assert.deepStrictEqual(probed, [
    "C:\\Other\\kirocrew.exe",
    expected,
  ]);
});

test("a venv launcher trusts the Python listener it delegates to", () => {
  const launcher = "D:\\venv\\Scripts\\kirocrew.exe";
  const trustedExecutablePaths = windowsGatewayExecutablePaths(launcher);
  assert.strictEqual(
    isKirocrewCommand(
      '"D:\\venv\\Scripts\\python.exe" '
        + '"D:\\venv\\Scripts\\python.exe" -s -m kiro_crew gateway',
      { trustedExecutablePaths }
    ),
    true
  );
});

test("parseNetstatListenPids finds IPv4 and IPv6 listeners without reading state text", () => {
  const output = [
    "  Proto  Local Address          Foreign Address        State           PID",
    "  TCP    127.0.0.1:5476        0.0.0.0:0              ABHÖREN         4242",
    "  TCP    [::1]:5476            [::]:0                 ÉCOUTE          4343",
    "  TCP    0.0.0.0:5476          0.0.0.0:0              ESCUCHANDO      4242",
  ].join("\r\n");
  assert.deepStrictEqual(parseNetstatListenPids(output, 5476), [4242, 4343]);
});

test("parseNetstatListenPids finds a listener whose peer column names its own host", () => {
  const output = "  TCP    127.0.0.1:5476        127.0.0.1:0            LISTENING       14596";
  assert.deepStrictEqual(parseNetstatListenPids(output, 5476), [14596]);
});

test("parseNetstatListenPids requires the exact local port and a peer port of 0", () => {
  const output = [
    "  TCP    127.0.0.1:54760       0.0.0.0:0              LISTENING       1111",
    "  TCP    127.0.0.1:5476        10.0.0.5:443           ESTABLISHED     2222",
    "  UDP    127.0.0.1:5476        *:*                                    3333",
  ].join("\r\n");
  assert.deepStrictEqual(parseNetstatListenPids(output, 5476), []);
});

test("windowsListenPids queries both address families with a bounded timeout", async () => {
  let invocation;
  const execFileFn = (command, args, options, callback) => {
    invocation = { command, args, options };
    callback(null, "TCP  [::1]:5476  [::]:0  ECOUTE  4343");
  };
  const pids = await windowsListenPids(5476, {
    execFileFn,
    timeoutMs: 1234,
    tools: TEST_TOOLS,
  });
  assert.deepStrictEqual(pids, [4343]);
  assert.deepStrictEqual(invocation, {
    command: TEST_TOOLS.netstat,
    args: ["-ano"],
    options: { timeout: 1234, windowsHide: true },
  });
});

test("windowsListenPids rejects netstat errors and timeouts", async () => {
  const timeout = Object.assign(new Error("netstat timed out"), { code: "ETIMEDOUT" });
  const execFileFn = (_command, _args, _options, callback) => callback(timeout, "");
  await assert.rejects(
    windowsListenPids(5476, { execFileFn, tools: TEST_TOOLS }),
    /netstat timed out/
  );
});

function codeUnits(text) {
  return text.split("").map((unit) => unit.charCodeAt(0)).join(" ") + "\r\n";
}

test("windowsProcessCommand prefers PowerShell command-line output", async () => {
  const calls = [];
  const execFileFn = (command, args, options, callback) => {
    calls.push({ command, args, options });
    callback(null, codeUnits('"C:\\Program Files\\KiroCrew\\kirocrew.exe" gateway'));
  };
  const command = await windowsProcessCommand(4242, {
    execFileFn,
    tools: TEST_TOOLS,
  });
  assert.strictEqual(command, '"C:\\Program Files\\KiroCrew\\kirocrew.exe" gateway');
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(calls[0].command, TEST_TOOLS.powershell);
  assert.match(calls[0].args.at(-1), /ProcessId = 4242/);
  assert.match(calls[0].args.at(-1), /ExecutablePath/);
});

test("windowsProcessCommand reads a non-ASCII path from UTF-16 code units", async () => {
  const path = '"C:\\Users\\José\\AppData\\Local\\Programs\\KiroCrew\\kirocrew.exe" gateway \u{1F600}';
  const execFileFn = (_command, _args, _options, callback) => callback(null, codeUnits(path));
  assert.strictEqual(await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS }), path);
});

test("windowsProcessCommand's script omits Console and UTF8Encoding", async () => {
  const calls = [];
  const execFileFn = (command, args, _options, callback) => {
    calls.push({ args });
    callback(null, codeUnits("x"));
  };
  await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS });
  assert.doesNotMatch(calls[0].args.at(-1), /\[Console\]|UTF8Encoding/);
});

test("windowsProcessCommand falls back to WMIC when PowerShell prints text", async () => {
  const calls = [];
  const execFileFn = (command, _args, _options, callback) => {
    calls.push(command);
    if (command === TEST_TOOLS.powershell) {
      callback(null, "Cannot invoke method. Method invocation is supported only on core types.\r\n");
      return;
    }
    callback(null, "ExecutablePath=C:\\k.exe\r\nCommandLine=k gateway\r\n");
  };
  assert.strictEqual(
    await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS }),
    '"C:\\k.exe" k gateway'
  );
  assert.deepStrictEqual(calls, [TEST_TOOLS.powershell, TEST_TOOLS.wmic]);
});

test("a lone surrogate code unit reads as the replacement character", async () => {
  const execFileFn = (_command, _args, _options, callback) => callback(null, "107 55357 107\r\n");
  assert.strictEqual(
    await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS }),
    "k\uFFFDk"
  );
});

test("windowsProcessCommand's PowerShell script runs no cmdlet", async () => {
  // A cmdlet makes Windows PowerShell load modules from PSModulePath first,
  // which an inherited PowerShell 7 path stretches past the probe budget.
  const calls = [];
  const execFileFn = (command, args, options, callback) => {
    calls.push({ args });
    callback(null, codeUnits('"C:\\Program Files\\KiroCrew\\kirocrew.exe" gateway'));
  };
  await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS });
  // The whole script is pinned: PowerShell names are case-insensitive and
  // have aliases, so no pattern can prove a cmdlet is absent.
  assert.strictEqual(
    calls[0].args.at(-1),
    "foreach ($p in ([wmisearcher]'SELECT ExecutablePath, CommandLine FROM Win32_Process "
      + "WHERE ProcessId = 4242').Get()) { "
      + "if ($p.ExecutablePath) { "
      + "[int[]][char[]](('\"' + $p.ExecutablePath + '\" ' + $p.CommandLine).Trim()) -join ' ' } }"
  );
});

test("a non-ASCII install path is ours only when it matches exactly", () => {
  // The output encoding changes how the path is READ, never which path is
  // trusted: identity stays an exact match against the resolver's own paths.
  const ours = "C:\\Users\\José\\AppData\\Local\\Programs\\KiroCrew\\kirocrew.exe";
  const options = { trustedExecutablePaths: [ours] };
  assert.ok(isKirocrewCommand(`"${ours}" gateway`, options));
  // One letter off, the same name in another profile, and the replacement
  // character the OEM code page produced: all foreign.
  assert.ok(!isKirocrewCommand(`"${ours.replace("José", "Jose")}" gateway`, options));
  assert.ok(!isKirocrewCommand('"C:\\Users\\Zoë\\AppData\\Local\\Programs\\KiroCrew\\kirocrew.exe" gateway', options));
  assert.ok(!isKirocrewCommand(`"${ours.replace("José", "Jos\uFFFD")}" gateway`, options));
  assert.ok(!isKirocrewCommand('"C:\\Temp\\Ünïcode\\kirocrew.exe" gateway', options));
});

test("windowsProcessCommand falls back to WMIC and unwraps its value", async () => {
  const calls = [];
  const execFileFn = (command, args, _options, callback) => {
    calls.push({ command, args });
    if (command === TEST_TOOLS.powershell) {
      callback(new Error("PowerShell unavailable"), "");
      return;
    }
    callback(
      null,
      "\r\nExecutablePath=C:\\Python\\python.exe\r\n"
        + "CommandLine=C:\\Python\\python.exe -m kiro_crew gateway\r\n\r\n"
    );
  };
  const command = await windowsProcessCommand(4242, {
    execFileFn,
    tools: TEST_TOOLS,
  });
  assert.strictEqual(
    command,
    '"C:\\Python\\python.exe" C:\\Python\\python.exe -m kiro_crew gateway'
  );
  assert.deepStrictEqual(
    calls.map(({ command: name }) => name),
    [TEST_TOOLS.powershell, TEST_TOOLS.wmic]
  );
  assert.deepStrictEqual(calls[1].args, [
    "process", "where", "ProcessId=4242", "get",
    "ExecutablePath,CommandLine", "/FORMAT:LIST",
  ]);
});

test("windowsProcessCommand fails closed when neither identity probe works", async () => {
  const execFileFn = (_command, _args, _options, callback) =>
    callback(new Error("not available"), "");
  assert.strictEqual(
    await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS }),
    ""
  );
});

test("windowsProcessCommand fails closed when WMIC cannot prove the executable path", async () => {
  const execFileFn = (command, _args, _options, callback) => {
    if (command === TEST_TOOLS.powershell) {
      callback(new Error("PowerShell unavailable"), "");
      return;
    }
    callback(null, "CommandLine=kirocrew gateway\r\n");
  };
  assert.strictEqual(
    await windowsProcessCommand(4242, { execFileFn, tools: TEST_TOOLS }),
    ""
  );
});

test("isKirocrewCommand accepts Windows executable and module shapes", () => {
  const trustedCli = "C:\\Program Files\\KiroCrew\\kirocrew.exe";
  const trustedBackend = "C:\\bundle\\kirocrew-backend.exe";
  const trustedPython = "C:\\Python\\python.exe";
  assert.strictEqual(
    isKirocrewCommand(`"${trustedCli}" gateway`, {
      trustedExecutablePaths: [trustedCli],
    }),
    true
  );
  assert.strictEqual(
    isKirocrewCommand(`${trustedBackend} gateway`, {
      trustedExecutablePaths: [trustedBackend],
    }),
    true
  );
  assert.strictEqual(
    isKirocrewCommand(`${trustedPython} -s -m kiro_crew gateway`, {
      trustedExecutablePaths: [trustedPython],
    }),
    true
  );
  assert.strictEqual(
    isKirocrewCommand(
      `${trustedPython} C:\\venv\\Scripts\\kirocrew gateway`,
      { trustedExecutablePaths: [trustedPython] }
    ),
    true
  );
  assert.strictEqual(
    isKirocrewCommand(
      `"${trustedPython}" ${trustedPython} -s -m kiro_crew gateway`,
      { trustedExecutablePaths: [trustedPython] }
    ),
    true
  );
});

test("isKirocrewCommand rejects Windows path substrings and unrelated Python", () => {
  assert.strictEqual(
    isKirocrewCommand("C:\\Users\\kirocrew\\OtherApp\\server.exe --port 5476"),
    false
  );
  assert.strictEqual(
    isKirocrewCommand("C:\\Users\\kirocrew\\python.exe -m http.server 5476"),
    false
  );
  assert.strictEqual(
    isKirocrewCommand("C:\\Python\\python.exe app.py kirocrew"),
    false
  );
  assert.strictEqual(
    isKirocrewCommand("C:\\Python\\python.exe app.py C:\\tmp\\kirocrew"),
    false
  );
  assert.strictEqual(
    isKirocrewCommand("C:\\Python\\python.exe app.py -m kiro_crew"),
    false
  );
  assert.strictEqual(
    isKirocrewCommand("C:\\Temp\\kirocrew.exe gateway", {
      trustedExecutablePaths: [
        "C:\\Program Files\\KiroCrew\\kirocrew.exe",
      ],
    }),
    false
  );
});

test("isKirocrewCommand rejects SSH aliases and remote gateway commands", () => {
  assert.strictEqual(
    isKirocrewCommand("C:\\Windows\\System32\\OpenSSH\\ssh.exe -NL 5476:localhost:5476 kirocrew"),
    false
  );
  assert.strictEqual(
    isKirocrewCommand("ssh.exe host python.exe -m kiro_crew gateway"),
    false
  );
});

test("Windows owner classification returns unknown when netstat cannot run", async () => {
  const owner = await classifyPortOwner(5476, {
    getListenPids: async () => { throw new Error("netstat unavailable"); },
    getCommand: async () => "",
  });
  assert.strictEqual(owner, "unknown");
});

test("Windows force-stop refuses an SSH holder even when its alias is kirocrew", async () => {
  const killed = [];
  const result = await forceStopPort(5476, {
    getListenPids: async () => [909],
    getCommand: async () =>
      "C:\\Windows\\System32\\OpenSSH\\ssh.exe -NL 5476:localhost:5476 kirocrew",
    kill: async (pid) => killed.push(pid),
    sleep: async () => {},
    failClosedOnProbeError: true,
  });
  assert.deepStrictEqual(killed, []);
  assert.strictEqual(result.freed, false);
  assert.strictEqual(result.foreignHolder, true);
});

test("Windows force-stop refuses unrelated Python with a later kirocrew path", async () => {
  const killed = [];
  const result = await forceStopPort(5476, {
    getListenPids: async () => [910],
    getCommand: async () => "C:\\Python\\python.exe app.py C:\\tmp\\kirocrew",
    kill: async (pid) => killed.push(pid),
    sleep: async () => {},
    failClosedOnProbeError: true,
  });
  assert.deepStrictEqual(killed, []);
  assert.strictEqual(result.freed, false);
  assert.strictEqual(result.foreignHolder, true);
});

test("Windows force-stop refuses an untrusted kirocrew.exe basename", async () => {
  const killed = [];
  const trustedCli = "C:\\Program Files\\KiroCrew\\kirocrew.exe";
  const result = await forceStopPort(5476, {
    getListenPids: async () => [911],
    getCommand: async () => "C:\\Temp\\kirocrew.exe gateway",
    kill: async (pid) => killed.push(pid),
    sleep: async () => {},
    isKirocrew: (command) => isKirocrewCommand(command, {
      trustedExecutablePaths: [trustedCli],
    }),
    failClosedOnProbeError: true,
  });
  assert.deepStrictEqual(killed, []);
  assert.strictEqual(result.freed, false);
  assert.strictEqual(result.foreignHolder, true);
});

test("windowsTaskkill revalidates identity before using force on the PID", async () => {
  let invocation;
  const trustedCli = "C:\\Program Files\\KiroCrew\\kirocrew.exe";
  const execFileFn = (command, args, options, callback) => {
    invocation = { command, args, options };
    callback(null, "SUCCESS");
  };
  await windowsTaskkill(4242, {
    execFileFn,
    timeoutMs: 2345,
    tools: TEST_TOOLS,
    getCommandFn: async () => `"${trustedCli}" gateway`,
    isTrustedCommand: (command) => isKirocrewCommand(command, {
      trustedExecutablePaths: [trustedCli],
    }),
  });
  assert.deepStrictEqual(invocation, {
    command: TEST_TOOLS.taskkill,
    args: ["/T", "/F", "/PID", "4242"],
    options: { timeout: 2345, windowsHide: true },
  });
});

test("windowsTaskkill reaps the gateway's whole tree, not just the listening PID", () => {
  // /T IS LOAD-BEARING ON WINDOWS, and its absence is invisible on POSIX.
  //
  // The gateway is not a leaf: it spawns detached kiro-cli ACP runtimes, MCP
  // servers and app servers, and Windows has no process group a single kill can
  // reach -- taskkill /T is the only way to take the subtree with the parent.
  // Killing the listener alone frees the PORT (so the recovery probe reports
  // success) while leaving those children alive and reparented, holding the data
  // home's locks and the same .local_secret. The respawned gateway then races
  // orphans from the generation it just replaced.
  //
  // The Python side already reached this conclusion: cli_server.py's stop path
  // routes through platform_compat.kill_process_tree precisely because "a single
  // -PID kill_pid would orphan them". This is the JS shell honouring the same
  // invariant, so the two halves of one product stop the same way.
  //
  // Asserted against the SOURCE rather than only through the injected execFile
  // above, so a refactor that reintroduces a single-PID kill on another code
  // path fails here too.
  const src = fs.readFileSync(path.join(__dirname, "..", "windows-port.js"), "utf8");
  assert.match(
    src,
    /"\/T",\s*"\/F",\s*"\/PID"/,
    "windowsTaskkill must pass /T so the gateway's detached children are reaped " +
      "with it; a single-PID kill frees the port but orphans the subtree"
  );
});

test("the SIGKILL launch hint is not offered as macOS-only advice on Windows", () => {
  // A gateway child that exits with signalCode "SIGKILL" gets a hint pointing at
  // macOS Gatekeeper and `xattr -cr`. On macOS that is the single most useful
  // thing to say. On Windows it is never true and actively misleading, because
  // OUR OWN teardown produces that signalCode: Node maps .kill("SIGTERM") and
  // .kill("SIGKILL") onto TerminateProcess, so every wedge recovery and every
  // fallback stop sets it. The launch log is exactly what the unrecoverable-
  // gateway dialog tells the user to read, so a mac remedy printed on a Windows
  // box sends bug reports down the wrong path.
  //
  // Asserted at the supervisor ownership boundary. The requirement is only that
  // the hint be PLATFORM-GATED; the wording is free to change.
  const src = fs.readFileSync(
    path.join(__dirname, "..", "gateway-supervisor.js"),
    "utf8",
  );
  const hint = src.split("\n").findIndex((line) => line.includes("xattr -cr"));
  assert.notStrictEqual(hint, -1, "the Gatekeeper hint should still exist for macOS");
  const guarded = src
    .split("\n")
    .slice(Math.max(0, hint - 4), hint + 1)
    .join("\n");
  assert.match(
    guarded,
    /IS_MAC|IS_WIN|platform/,
    "the macOS Gatekeeper/xattr hint must be platform-gated: on Windows our own " +
      "teardown sets signalCode SIGKILL, so this prints a mac remedy on every stop"
  );
});

test("windowsTaskkill refuses a PID reused by an unrelated process", async () => {
  let invoked = false;
  const trustedCli = "C:\\Program Files\\KiroCrew\\kirocrew.exe";
  await assert.rejects(
    windowsTaskkill(4242, {
      execFileFn: () => { invoked = true; },
      tools: TEST_TOOLS,
      getCommandFn: async () => "C:\\Windows\\System32\\notepad.exe",
      isTrustedCommand: (command) => isKirocrewCommand(command, {
        trustedExecutablePaths: [trustedCli],
      }),
    }),
    /process identity changed/
  );
  assert.strictEqual(invoked, false);
});

test("Windows force-stop cannot taskkill a PID that changes owners", async () => {
  const trustedCli = "C:\\Program Files\\KiroCrew\\kirocrew.exe";
  let taskkillInvoked = false;
  const result = await forceStopPort(5476, {
    getListenPids: async () => [4242],
    getCommand: async () => `"${trustedCli}" gateway`,
    kill: (pid) => windowsTaskkill(pid, {
      execFileFn: () => { taskkillInvoked = true; },
      tools: TEST_TOOLS,
      getCommandFn: async () => "C:\\Windows\\System32\\notepad.exe",
      isTrustedCommand: (command) => isKirocrewCommand(command, {
        trustedExecutablePaths: [trustedCli],
      }),
    }),
    sleep: async () => {},
    isKirocrew: (command) => isKirocrewCommand(command, {
      trustedExecutablePaths: [trustedCli],
    }),
    failClosedOnProbeError: true,
  });
  assert.strictEqual(taskkillInvoked, false);
  assert.strictEqual(result.killed, 0);
  assert.strictEqual(result.freed, false);
  assert.strictEqual(result.foreignHolder, true);
});

test("Windows process tools reject invalid numeric identifiers", async () => {
  assert.throws(() => parseNetstatListenPids("", 0), /port must be a positive integer/);
  await assert.rejects(windowsProcessCommand("4; Stop-Process", {}), /pid must be a positive integer/);
  await assert.rejects(windowsTaskkill(-1, {}), /pid must be a positive integer/);
  await assert.rejects(windowsTaskkillTree(-1, {}), /pid must be a positive integer/);
});

test("windowsTaskkillTree tree-kills the pid without an identity read", async () => {
  const invocations = [];
  const execFileFn = (command, args, options, callback) => {
    invocations.push({ command, args, options });
    callback(null, "SUCCESS");
  };
  await windowsTaskkillTree(4242, { execFileFn, timeoutMs: 2345, tools: TEST_TOOLS });
  assert.deepStrictEqual(invocations, [{
    command: TEST_TOOLS.taskkill,
    args: ["/T", "/F", "/PID", "4242"],
    options: { timeout: 2345, windowsHide: true },
  }]);
});
