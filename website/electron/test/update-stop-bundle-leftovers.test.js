// The stop before an update also ends what the gateway this app spawned left
// running from the app's bundle (a kiro-cli or MCP child it did not reap):
// Squirrel.Mac's ShipIt aborts the swap with "App Still Running Error" while
// one is alive.
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const { createShutdown } = require("../runtime/gateway/shutdown");
const { GATEWAY_STILL_RUNNING } = require("../gateway-stop");

const RESOURCES = "/Applications/KiroCrew.app/Contents/Resources";

function harness({ processes }) {
  const signals = [];
  const listed = [];
  // The gateway exits on its own stop; the listing runs while it is still up.
  const gateway = { pid: 100, exitCode: null };
  const processObj = {
    platform: "darwin",
    resourcesPath: RESOURCES,
    kill(pid, signal) {
      const proc = processes[pid];
      if (!proc || !proc.alive) {
        const error = new Error("no such process");
        error.code = "ESRCH";
        throw error;
      }
      if (signal === 0) return true;
      signals.push([pid, signal]);
      if (proc.unkillable) return true;
      if (signal === "SIGKILL" || !proc.ignoresTerm) proc.alive = false;
      return true;
    },
  };
  const shutdown = createShutdown({
    fs,
    // The harness is a darwin host whatever the test host is.
    path: path.posix,
    http: {},
    processObj,
    port: 5476,
    backendUrl: "http://127.0.0.1:5476",
    isWindows: false,
    log: () => {},
    setTimeoutFn: setTimeout,
    getGatewayProcess: () => gateway,
    // The gateway's own stop ends what it reaps.
    setGatewayProcess: () => {
      for (const proc of Object.values(processes)) if (proc.reapedByGateway) proc.alive = false;
    },
    setSpawnedExecutablePaths: () => {},
    getRunLocalGateway: () => false,
    getGatewayOwnership: () => "spawned",
    posixDescendantPids: async (pid) => {
      listed.push(pid);
      gateway.exitCode = 0;
      return Object.keys(processes).map(Number);
    },
    psIdentity: async (pid) => {
      const proc = processes[pid];
      if (!proc.alive) return "";
      proc.reads = (proc.reads || 0) + 1;
      // ps could not answer for this read (a timeout, a spawn error).
      if (proc.psFailsFrom && proc.reads >= proc.psFailsFrom) return null;
      // A pid reused from this read on: same command, a later start.
      const start = proc.reusedFromRead && proc.reads >= proc.reusedFromRead ? "Mon Dec  7 08:10:01 2026" : "Mon Dec  7 08:00:00 2026";
      // A process that exec'd after the listing: same start, another command.
      const command = proc.execAfterListing && proc.reads > 1 ? "/usr/local/bin/node worker.js" : proc.command;
      return `${start} ${command}`;
    },
  });
  return { shutdown, signals, listed };
}

const stop = (shutdown) => shutdown.stopGatewayForUpdate({ leftoverGraceMs: 50, leftoverPollMs: 1 });

test("the update stop ends the gateway's leftovers that run from the bundle", async () => {
  const processes = {
    201: { alive: true, command: `${RESOURCES}/backend-dist/python/bin/python3 -m kiro_crew mcp-core` },
    202: { alive: true, ignoresTerm: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
    203: { alive: true, command: "/usr/local/bin/node /workspace/project/server.js" },
    204: { alive: false, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals, listed } = harness({ processes });

  await stop(shutdown);

  assert.deepStrictEqual(listed, [100], "the tree is listed while the spawned gateway is still up");
  assert.deepStrictEqual(signals, [
    [201, "SIGTERM"],
    [202, "SIGTERM"],
    [202, "SIGKILL"],
  ], "only live processes from the bundle are signalled; one that ignores SIGTERM is killed");
  assert.strictEqual(processes[203].alive, true, "a process outside the bundle is left alone");
});

test("the update stop ends the leftovers of a gateway a quit-time stop already ended", async () => {
  const processes = {
    201: { alive: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals, listed } = harness({ processes });

  await shutdown.stopGatewayGracefully({ userStop: false });
  await stop(shutdown);

  assert.deepStrictEqual(listed, [100], "the quit-time stop's listing is the one the update stop uses");
  assert.deepStrictEqual(signals, [[201, "SIGTERM"]]);
});

test("the update stop never signals a pid reused after the listing", async () => {
  const processes = {
    201: { alive: true, reusedFromRead: 2, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await stop(shutdown);

  assert.deepStrictEqual(signals, []);
  assert.strictEqual(processes[201].alive, true);
});

test("a pid reused while another leftover is read is not signalled", async () => {
  const processes = {
    201: { alive: true, reusedFromRead: 3, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
    202: { alive: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await stop(shutdown);

  assert.deepStrictEqual(signals, [[202, "SIGTERM"]]);
  assert.strictEqual(processes[201].alive, true);
});

test("a leftover that exec'd another command is still stopped", async () => {
  const processes = {
    201: { alive: true, execAfterListing: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await stop(shutdown);

  assert.deepStrictEqual(signals, [[201, "SIGTERM"]]);
});

test("a retry after a refused stop checks the same leftover again", async () => {
  const processes = {
    201: { alive: true, unkillable: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown } = harness({ processes });

  await assert.rejects(stop(shutdown), { code: GATEWAY_STILL_RUNNING });
  await assert.rejects(stop(shutdown), { code: GATEWAY_STILL_RUNNING });
});

test("the update stop refuses the swap when a leftover survives SIGKILL", async () => {
  const processes = {
    201: { alive: true, unkillable: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await assert.rejects(stop(shutdown), { code: GATEWAY_STILL_RUNNING });
  assert.deepStrictEqual(signals, [[201, "SIGTERM"], [201, "SIGKILL"]]);
});

test("a descendant ps cannot identify at listing fails the stop while it lives, unsignalled", async () => {
  const processes = {
    201: { alive: true, psFailsFrom: 1, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await assert.rejects(stop(shutdown), { code: GATEWAY_STILL_RUNNING });
  assert.deepStrictEqual(signals, []);
});

test("a ps failure while confirming the exit is not read as an exit", async () => {
  const processes = {
    201: { alive: true, ignoresTerm: true, psFailsFrom: 4, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await assert.rejects(stop(shutdown), { code: GATEWAY_STILL_RUNNING });
  assert.deepStrictEqual(signals, [[201, "SIGTERM"]], "an unidentified pid gets no SIGKILL");
});

test("a descendant ps cannot identify does not fail the stop once it has exited", async () => {
  const processes = {
    201: { alive: true, reapedByGateway: true, psFailsFrom: 1, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals } = harness({ processes });

  await stop(shutdown);
  assert.deepStrictEqual(signals, []);
});

test("the update stop signals nothing when the gateway reaped its own children", async () => {
  const processes = {
    201: { alive: true, reapedByGateway: true, command: `${RESOURCES}/kiro-cli/kiro-cli acp` },
  };
  const { shutdown, signals, listed } = harness({ processes });

  await stop(shutdown);

  assert.deepStrictEqual(listed, [100]);
  assert.deepStrictEqual(signals, []);
});
