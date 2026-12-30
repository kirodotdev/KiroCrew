"use strict";

// The Windows sign hook (scripts/sign-windows.js) against a signing service that answers, loses
// a job, or never answers. The service is reached through the AWS CLI, which is a stand-in here.

const test = require("node:test");
const assert = require("node:assert/strict");
const childProcess = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const HOOK = path.join(__dirname, "..", "scripts", "sign-windows.js");

/**
 * Signs one file with a service that does `jobs` in turn: "signed", "lost" (the job starts and
 * its file never comes), "never" (no job starts) or "unsigned" (the same bytes come back).
 */
async function sign(t, jobs) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kc-sign-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "python 3.dll");
  fs.writeFileSync(file, "the program");
  const env = { UNSIGNED_BUCKET: "in", SIGNED_BUCKET: "out", PROFILE_ID: "p", ARTIFACT_ROLE: "r", EXTERNAL_ID: "x" };
  for (const [name, value] of Object.entries(env)) {
    process.env[`WINDOWS_SIGNING_${name}`] = value;
    t.after(() => { delete process.env[`WINDOWS_SIGNING_${name}`]; });
  }
  const keys = [];
  const value = (args, name) => args[args.indexOf(name) + 1];
  t.mock.method(os, "homedir", () => dir);
  t.mock.method(console, "log", () => {});
  t.mock.method(globalThis, "setTimeout", (fn) => { setImmediate(fn); }); // no waiting for the service
  t.mock.method(childProcess, "execFileSync", (_aws, args) => {
    const job = jobs[keys.length - 1];
    if (args.includes("put-object")) { keys.push(value(args, "--key")); return ""; }
    if (args.includes("get-object-tagging")) {
      return JSON.stringify({ TagSet: job === "never" ? [] : [{ Key: "signer-job-id", Value: `job${keys.length}` }] });
    }
    assert.equal(value(args, "--key"), `${keys.at(-1)}-job${keys.length}`, "the file of this job");
    if (job === "lost") throw new Error("AccessDenied");
    fs.writeFileSync(args.at(-1), job === "unsigned" ? "the program" : "the program, signed");
    return "";
  });
  delete require.cache[HOOK]; // it takes execFileSync out of child_process when it loads
  t.after(() => { delete require.cache[HOOK]; });
  const failed = await require(HOOK).default({ path: file }).then(() => null, (err) => err);
  return { failed, keys, is: fs.readFileSync(file, "utf8") };
}

test("a file is signed in place, with one job", async (t) => {
  const { failed, keys, is } = await sign(t, ["signed"]);
  assert.equal(failed, null);
  assert.equal(is, "the program, signed");
  assert.equal(keys.length, 1);
});

for (const first of ["lost", "never"]) {
  test(`a job that is ${first === "lost" ? "lost" : "never started"} does not cost the build: the file goes in once more`, async (t) => {
    const { failed, keys, is } = await sign(t, [first, "signed"]);
    assert.equal(failed, null);
    assert.equal(is, "the program, signed");
    assert.equal(new Set(keys).size, 2, "as a job of its own");
  });
}

test("a service that never signs stops the build, and the file stays as it was", async (t) => {
  const { failed, keys, is } = await sign(t, ["lost", "lost", "signed"]);
  assert.match(failed.message, /signed artifact never appeared/);
  assert.equal(keys.length, 2, "it does not go on for ever");
  assert.equal(is, "the program");
});

test("a file that comes back without a signature stops the build at once", async (t) => {
  const { failed, keys } = await sign(t, ["unsigned", "signed"]);
  assert.match(failed.message, /byte-identical/);
  assert.equal(keys.length, 1);
});
