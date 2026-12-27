"use strict";

// While the gateway reports its `localhost` port shared with another process
// (setSharedPortCheck in gateway-session-token.js), no Node poller of the shell
// sends a credential there, including a link token it cached earlier: the
// update lane, the Crew Companion and app windows each ask before they attach.
const { test, afterEach } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const { setSharedPortCheck } = require("../gateway-session-token");
const { createGatewayArm } = require("../runtime/update/gateway-arm");

const STATUS = { update_armed_version: null, update_armed_at: null };

afterEach(() => setSharedPortCheck(null));

test("the update lane sends no cached link token once the port is shared", async () => {
  const seen = [];
  const arm = createGatewayArm({
    backendUrl: "http://localhost:5476",
    fetchGatewayAuth: async () => ({ value: "tok1" }),
    fetchImpl: async (url) => {
      seen.push(url);
      return { status: 200, json: async () => STATUS };
    },
  });
  await arm.armedRecord();
  assert.strictEqual(seen.length, 1, "the credential is cached by the first poll");

  setSharedPortCheck((url) => url === "http://localhost:5476");
  await arm.armedRecord();
  assert.strictEqual(seen.length, 1, "no request carries the cached token to a shared port");
});

// The window host runs inside Electron, so the check is pinned by source shape.
function source(file) {
  return fs.readFileSync(path.join(__dirname, "..", file), "utf8");
}

test("app windows attach no credential for a shared port", () => {
  const body = source("app-window-host.js");
  const start = body.indexOf("function withAuth(");
  assert.ok(start !== -1, "withAuth must exist");
  const check = body.indexOf("if (deps.portShared && deps.portShared(backendUrl)) return null;", start);
  const build = body.indexOf("let url = `${backendUrl}${path}`;", start);
  assert.ok(check !== -1 && check < build, "the check must come before the request is built");
  assert.match(source("main.js"), /portShared: sessionPortShared,/, "main.js hands the check to the window host");
});
