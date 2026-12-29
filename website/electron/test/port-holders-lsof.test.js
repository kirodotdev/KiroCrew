"use strict";

// lsofListenPids: an empty answer means "nobody listens", so only a run that
// actually finished may produce one. A run that could not start or was killed
// at its timeout is unknown and must reject.

const { test } = require("node:test");
const assert = require("node:assert");
const os = require("os");
const path = require("path");

const { createPortHolders } = require("../runtime/gateway/port-holders");

function holders(execFile, platform = "linux") {
  return createPortHolders({
    fs: {},
    os,
    path,
    execFile,
    processObj: { platform, getuid: () => 1000 },
    dirname: "/virtual",
    isWindows: false,
    log: () => {},
    getSpawnedExecutablePaths: () => [],
  });
}

test("lsofListenPids reads the listening pids lsof prints", async () => {
  const { lsofListenPids } = holders((_file, _args, _options, callback) => callback(null, "4321\n8765\n", ""));
  assert.deepStrictEqual(await lsofListenPids(5476), [4321, 8765]);
});

test("lsofListenPids treats lsof's no-match exit as a free port", async () => {
  const noMatch = Object.assign(new Error("Command failed"), { code: 1, killed: false, signal: null });
  const { lsofListenPids } = holders((_file, _args, _options, callback) => callback(noMatch, "", ""));
  assert.deepStrictEqual(await lsofListenPids(5476), []);
});

test("lsofListenPids rejects when lsof is killed at its timeout", async () => {
  const timedOut = Object.assign(new Error("Command failed"), { code: null, killed: true, signal: "SIGTERM" });
  const { lsofListenPids } = holders((_file, _args, _options, callback) => callback(timedOut, "", ""));
  await assert.rejects(lsofListenPids(5476));
});

// On macOS the mint's proof is put about our own process first: lsof answers for
// one pid several times faster than for all of them, and that pid alone settles it.
function mintProof(answers, platform = "darwin") {
  const asked = [];
  const { mintPortPids } = holders((_file, args, _options, callback) => {
    const scoped = args.includes("-p");
    asked.push(args.join(" "));
    const answer = scoped ? answers.own : answers.all;
    if (answer instanceof Error) callback(answer, "", "");
    else callback(null, answer, "");
  }, platform);
  return { asked, proof: () => mintPortPids(5476, 1234) };
}

test("mintPortPids answers from the one-process question when our child listens", async () => {
  const { asked, proof } = mintProof({ own: "1234\n", all: new Error("not asked") });
  assert.deepStrictEqual(await proof(), [1234]);
  assert.deepStrictEqual(asked, ["-nP -a -p 1234 -iTCP:5476 -sTCP:LISTEN -t"]);
});

test("mintPortPids names every listener when our child is not one of them", async () => {
  const { asked, proof } = mintProof({ own: "", all: "8765\n" });
  assert.deepStrictEqual(await proof(), [8765]);
  assert.deepStrictEqual(asked, [
    "-nP -a -p 1234 -iTCP:5476 -sTCP:LISTEN -t",
    "-nP -iTCP:5476 -sTCP:LISTEN -t",
  ]);
});

test("mintPortPids could not establish the listener when lsof cannot run", async () => {
  const missing = Object.assign(new Error("spawn lsof ENOENT"), { code: "ENOENT" });
  assert.strictEqual(await mintProof({ own: missing, all: "1234\n" }).proof(), null);
  assert.strictEqual(await mintProof({ own: "", all: missing }).proof(), null);
  assert.strictEqual(await mintProof({ own: "", all: "" }).proof(), null);
});

// `lsof -p` gets no answer on Linux when the open-file limit is unbounded, and
// its timeout leaves a child of lsof running.
test("mintPortPids never asks the one-process question on Linux", async () => {
  const timedOut = Object.assign(new Error("Command failed"), { code: null, killed: true, signal: "SIGTERM" });
  const { asked, proof } = mintProof({ own: timedOut, all: "1234\n" }, "linux");
  assert.deepStrictEqual(await proof(), [1234]);
  assert.deepStrictEqual(asked, ["-nP -iTCP:5476 -sTCP:LISTEN -t"]);
});

// Recovery cannot ask a missing lsof who holds the port, so a real bind
// decides: a held port goes to the restart-required dialog, a free one is
// reported freed so recovery starts the gateway again. `sleep` returns at once:
// the wait between bind checks is counted, not slept.
test("forceStopGatewayPort settles a failed lsof probe with a bind", async () => {
  const missing = Object.assign(new Error("spawn lsof ENOENT"), { code: "ENOENT" });
  const recovery = (bindable) => createPortHolders({
    fs: { existsSync: () => false },
    os,
    path,
    execFile: (_file, _args, _options, callback) => callback(missing, "", ""),
    processObj: { platform: "linux", getuid: () => 1000 },
    dirname: "/virtual",
    isWindows: false,
    log: () => {},
    getSpawnedExecutablePaths: () => [],
    isPortBindable: async () => bindable,
    sleep: async () => {},
  });

  const held = await recovery(false).forceStopGatewayPort(5476);
  assert.strictEqual(held.freed, false);
  assert.strictEqual(held.probeFailed, true);

  const free = await recovery(true).forceStopGatewayPort(5476);
  assert.strictEqual(free.freed, true);
  assert.ok(!free.probeFailed);
});
