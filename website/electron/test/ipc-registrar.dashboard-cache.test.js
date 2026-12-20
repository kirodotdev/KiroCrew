// dashboard:clear-http-cache: the shell's purge of its own dashboard origin's
// HTTP cache, which the page asks for before a reload onto a newer build (the
// stale-shell heal, the reload on a new gateway version or bundle). The
// renderer names no origin; the gate is the shared local-dashboard check.

"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { harness } = require("./ipc-registrar-test-helpers");

test("dashboard:clear-http-cache purges only the shell's own origin's HTTP cache", async () => {
  const h = harness();
  h.registrar.registerShell();
  const handler = h.handlers.get("dashboard:clear-http-cache");
  const purges = [];
  const event = {
    sender: { session: { clearData: async (opts) => { purges.push(opts); } } },
    senderFrame: { url: "http://localhost:5476/chat" },
  };

  // An argument the renderer passes is ignored: the target is backendUrl.
  assert.equal(await handler(event, "http://localhost:7778"), true);
  assert.deepEqual(purges, [{ origins: ["http://localhost:5476"], dataTypes: ["cache"] }]);
  assert.ok(h.logs.some((l) => l.includes("dashboard:clear-http-cache origin=http://localhost:5476 cleared")));

  // A session that cannot purge, or one whose purge throws, answers false
  // rather than rejecting into the renderer, whose reload goes ahead anyway.
  const local = { senderFrame: { url: "http://localhost:5476/chat" } };
  assert.equal(await handler({ ...local, sender: {} }), false);
  const throwing = { ...local, sender: { session: { clearData: async () => { throw new Error("boom"); } } } };
  assert.equal(await handler(throwing), false);
  assert.ok(h.logs.some((l) => l.includes("dashboard:clear-http-cache origin=http://localhost:5476 failed: boom")));
  assert.equal(purges.length, 1);
});

test("dashboard:clear-http-cache is gated to the local dashboard sender", async () => {
  const h = harness();
  h.registrar.registerShell();
  const handler = h.handlers.get("dashboard:clear-http-cache");
  const purges = [];
  const session = { clearData: async (opts) => { purges.push(opts); } };
  for (const url of ["http://localhost:7778/", "https://crew.example.com/chat", "about:blank"]) {
    await assert.rejects(
      handler({ sender: { session }, senderFrame: { url } }),
      /dashboard:clear-http-cache is restricted to the local dashboard/,
      `rejected sender ${url}`,
    );
  }
  assert.equal(purges.length, 0);

  // Gate 3: a primary port held by something other than this shell's gateway.
  const foreign = harness({ primaryPortOwner: "unknown" });
  foreign.registrar.registerShell();
  await assert.rejects(
    foreign.handlers.get("dashboard:clear-http-cache")(
      { sender: { session }, senderFrame: { url: "http://localhost:5476/chat" } },
    ),
    /restricted to the local dashboard/,
  );
  assert.equal(purges.length, 0);
});
