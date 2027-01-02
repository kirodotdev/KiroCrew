"use strict";

// While the gateway reports its `localhost` port shared with another process,
// Mochi sends no credential of any kind there: not a borrowed cookie and not a
// cached link token on `?token=`. index.js runs inside Electron, so its token
// cache is checked by source shape; the check itself is unit-tested in
// ../../test/gateway-session-token.test.js.
const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const MAIN = fs.readFileSync(path.join(__dirname, "..", "index.js"), "utf8");

function bodyOf(name) {
  const start = MAIN.indexOf(`async function ${name}(`);
  assert.ok(start !== -1, `${name} must exist`);
  const open = MAIN.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < MAIN.length; i += 1) {
    if (MAIN[i] === "{") depth += 1;
    else if (MAIN[i] === "}" && --depth === 0) return MAIN.slice(open, i + 1);
  }
  throw new Error(`${name} is unbalanced`);
}

test("gatewayToken answers no credential for a shared port before it reads its cache", () => {
  const body = bodyOf("gatewayToken");
  const check = body.indexOf("sessionPortShared(BACKEND_URL)");
  const cache = body.indexOf("cachedGatewayAuth.value");
  assert.ok(check !== -1, "gatewayToken must ask whether the port is shared");
  assert.ok(cache !== -1 && check < cache, "the check must come before the cached credential is returned");
  assert.match(body, /if \(sessionPortShared\(BACKEND_URL\)\) return \{ value: "" \};/);
});

test("gatewayToken asks again after the mint, before it returns the new credential", () => {
  const body = bodyOf("gatewayToken");
  const mint = body.indexOf("await fetchGatewayAuth()");
  const recheck = body.indexOf("sessionPortShared(BACKEND_URL)", mint);
  const ret = body.lastIndexOf("return cachedGatewayAuth;");
  assert.ok(mint !== -1 && recheck > mint && recheck < ret, "a mint that lands after the port became shared is not returned");
});
