// The Windows wedge kill and the quit and update stop tree-kill the gateway this
// app spawned without first reading its command line: that read can time out on a
// busy machine, and a refusal then killed the parent alone, leaving its ssh
// tunnel and app backend running.
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { once } = require("node:events");

const { createShutdown } = require("../runtime/gateway/shutdown");

function windowsShutdown({ windowsTaskkillTreeFn, logs, gateway = null, processObj = process }) {
  return createShutdown({
    fs,
    path,
    http: {},
    processObj,
    port: 5476,
    backendUrl: "http://127.0.0.1:5476",
    isWindows: true,
    log: (line) => logs.push(line),
    setTimeoutFn: setTimeout,
    getGatewayProcess: () => gateway,
    setGatewayProcess: () => {},
    setSpawnedExecutablePaths: () => {},
    getRunLocalGateway: () => true,
    getGatewayOwnership: () => "spawned",
    windowsTaskkillTreeFn,
  });
}

function fakeChild() {
  return {
    pid: 30060,
    exitCode: null,
    signalCode: null,
    signals: [],
    kill(signal) { this.signals.push(signal); },
  };
}

test("the Windows wedge kill tree-kills the spawned child with no identity check", async () => {
  const treeKills = [];
  const logs = [];
  const child = fakeChild();
  const { killGatewayProcessTree } = windowsShutdown({
    windowsTaskkillTreeFn: async (pid) => { treeKills.push(pid); },
    logs,
  });
  await killGatewayProcessTree(child, "SIGKILL");
  assert.deepStrictEqual(treeKills, [30060]);
  assert.deepStrictEqual(child.signals, [], "the tree kill must not degrade to a single-pid kill");
  assert.deepStrictEqual(logs, []);
});

test("a failed Windows tree kill still falls back to killing the pid", async () => {
  const logs = [];
  const child = fakeChild();
  const { killGatewayProcessTree } = windowsShutdown({
    windowsTaskkillTreeFn: async () => { throw new Error("taskkill exited 1"); },
    logs,
  });
  await killGatewayProcessTree(child, "SIGKILL");
  assert.deepStrictEqual(child.signals, ["SIGKILL"]);
  assert.match(logs.join("\n"), /tree kill failed \(taskkill exited 1\)/);
});

test("an exited child is not tree-killed", async () => {
  const treeKills = [];
  const child = fakeChild();
  child.exitCode = 0;
  const { killGatewayProcessTree } = windowsShutdown({
    windowsTaskkillTreeFn: async (pid) => { treeKills.push(pid); },
    logs: [],
  });
  await killGatewayProcessTree(child, "SIGKILL");
  assert.deepStrictEqual(treeKills, []);
  assert.deepStrictEqual(child.signals, []);
});

test("a child a signal already killed is not tree-killed", async () => {
  // exitCode stays null after a signal death, and the pid may then be reused.
  const treeKills = [];
  const child = fakeChild();
  child.signalCode = "SIGKILL";
  const { killGatewayProcessTree } = windowsShutdown({
    windowsTaskkillTreeFn: async (pid) => { treeKills.push(pid); },
    logs: [],
  });
  await killGatewayProcessTree(child, "SIGKILL");
  assert.deepStrictEqual(treeKills, []);
  assert.deepStrictEqual(child.signals, []);
});

// The quit and update stop, on a data home with no secret: /api/shutdown is not
// accepted, so the stop goes straight to its kill.
function stopChild(t, child, windowsTaskkillTreeFn, logs) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "quit-tree-kill-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  child.once = (_event, fn) => { child.onExit = [...(child.onExit || []), fn]; };
  return windowsShutdown({
    windowsTaskkillTreeFn,
    logs,
    gateway: child,
    processObj: { platform: "win32", env: { KIROCREW_HOME: home } },
  }).stopGatewayGracefully({ timeoutMs: 50 });
}

test("the Windows quit stop tree-kills the spawned child with no identity check", async (t) => {
  const treeKills = [];
  const logs = [];
  const child = fakeChild();
  await stopChild(t, child, async (pid, options) => {
    treeKills.push([pid, options]);
    child.exitCode = 1;
    for (const fn of child.onExit) fn();
  }, logs);
  // 5s keeps the kill inside the stop's 18s deadline; the helper's default is 10s.
  assert.deepStrictEqual(treeKills, [[30060, { timeoutMs: 5000 }]]);
  assert.deepStrictEqual(child.signals, [], "the tree kill must not degrade to a single-pid kill");
  assert.doesNotMatch(logs.join("\n"), /tree kill failed/);
});

test("the Windows quit stop does not tree-kill a child a signal already killed", async (t) => {
  // exitCode stays null after a signal death, and the pid may then be reused.
  const treeKills = [];
  const child = fakeChild();
  child.signalCode = "SIGTERM";
  await stopChild(t, child, async (pid) => { treeKills.push(pid); }, []);
  assert.deepStrictEqual(treeKills, []);
  assert.deepStrictEqual(child.signals, []);
});

test("the Windows quit stop ends a real gateway and its child", {
  skip: process.platform === "win32" ? false : "runs the real taskkill",
  timeout: 60000,
}, async (t) => {
  // Both end by themselves once the test removes its folder, so a failed run leaves
  // nothing behind.
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "quit-tree-kill-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  const idle = `setInterval(() => {
    if (!require("node:fs").existsSync(${JSON.stringify(home)})) process.exit(0);
  }, 200)`;
  // The child shares the gateway's stdout, so that pipe ends only when both are gone.
  const gateway = spawn(process.execPath, ["-e", `
    require("node:child_process").spawn(process.execPath, ["-e", ${JSON.stringify(idle)}], {
      stdio: ["ignore", "inherit", "ignore"],
    }).once("spawn", () => console.log("ready"));
    ${idle};
  `], { stdio: ["ignore", "pipe", "inherit"] });
  t.after(() => { if (gateway.exitCode === null) gateway.kill(); });
  const bothGone = once(gateway.stdout, "end");
  await once(gateway.stdout, "data");
  const logs = [];

  await windowsShutdown({
    logs,
    gateway,
    processObj: { platform: "win32", env: { KIROCREW_HOME: home } },
  }).stopGatewayGracefully();

  assert.doesNotMatch(logs.join("\n"), /tree kill failed/);
  assert.notStrictEqual(gateway.exitCode, null, "the gateway is still running");
  await bothGone;
});
