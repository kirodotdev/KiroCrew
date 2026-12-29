"use strict";

// The overnight update's later looks ask the managed check command for an
// installed version only (`installedOnly`): the command sees one fixed variable,
// KIROCREW_UPDATE_CHECK_SCOPE=installed, and an ordinary check never does.
// Runs a real POSIX shell command; skipped on Windows, where the shell is cmd.exe.

const { test } = require("node:test");
const assert = require("node:assert");

const { createManagedExec } = require("../runtime/update/managed-exec");

const skip = process.platform === "win32" ? "the command line below is POSIX shell" : false;

function exec() {
  return createManagedExec({
    managed: { updateCommand: "", checkCommand: "" },
    managedPath: () => "/usr/bin:/bin",
    log: { info: () => {}, error: () => {} },
  });
}

const PRINT_SCOPE = 'printf "scope=%s" "${KIROCREW_UPDATE_CHECK_SCOPE:-}"';

test("an installed-only check tells the command its scope", { skip }, async () => {
  const { runManagedCommand } = exec();
  const result = await runManagedCommand(PRINT_SCOPE, { timeout: 10_000, installedOnly: true });
  assert.strictEqual(result.code, 0);
  assert.strictEqual(result.stdout, "scope=installed");
});

test("an ordinary check carries no scope, even when the app's own environment has one", { skip }, async () => {
  const saved = process.env.KIROCREW_UPDATE_CHECK_SCOPE;
  process.env.KIROCREW_UPDATE_CHECK_SCOPE = "installed";
  try {
    const { runManagedCommand } = exec();
    const result = await runManagedCommand(PRINT_SCOPE, { timeout: 10_000 });
    assert.strictEqual(result.code, 0);
    assert.strictEqual(result.stdout, "scope=");
  } finally {
    if (saved === undefined) delete process.env.KIROCREW_UPDATE_CHECK_SCOPE;
    else process.env.KIROCREW_UPDATE_CHECK_SCOPE = saved;
  }
});
