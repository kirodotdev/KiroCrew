"use strict";
// Decision table for the cross-app gateway ownership guard. The guard's
// contract: interpose ONLY when both sides are positively identified as
// different KiroCrew identity families; every ambiguous case preserves the
// historical reuse behavior.

const { test } = require("node:test");
const assert = require("node:assert");
const {
  identityFamily,
  decideGatewayAction,
  classifyFirstLoadReadiness,
  classifyGatewayReadiness,
  FAMILY_META,
  HEALTH_IDENTITY_PATH,
  READY_PATH,
} = require("../instance-guard");

test("identityFamily maps channels to bundle-identity families", () => {
  assert.equal(identityFamily("0.1.0-nightly.20260722120000"), "nightly");
  assert.equal(identityFamily("0.1.0-insider.3"), "prod");
  assert.equal(identityFamily("0.1.0"), "prod"); // stable
  assert.equal(identityFamily(""), null);
  assert.equal(identityFamily(undefined), null);
});

test("same family reuses: prod shell, prod gateway", () => {
  const d = decideGatewayAction("0.1.0", { ok: true, app: "kirocrew", version: "0.1.0-insider.3" });
  assert.equal(d.action, "reuse"); // stable shell + insider gateway = same prod identity
});

test("same family reuses: nightly shell, nightly gateway (relaunch)", () => {
  const d = decideGatewayAction("0.1.0-nightly.20260722120000", {
    ok: true, app: "kirocrew", version: "0.1.0-nightly.20260721000000",
  });
  assert.equal(d.action, "reuse");
});

// A local KiroCrew LISTEN owner is what makes an eviction legitimate. Passing
// it explicitly in the cross-family cases keeps those tests about FAMILY logic.
const LOCAL = { localOwner: "kirocrew" };

test("cross family prompts: nightly shell over prod gateway", () => {
  const d = decideGatewayAction("0.2.0-nightly.20260722120000", { ok: true, app: "kirocrew", version: "0.1.0" }, LOCAL);
  assert.equal(d.action, "takeover-prompt");
  assert.equal(d.otherFamily, "prod");
  assert.equal(d.otherVersion, "0.1.0");
});

test("cross family prompts: prod shell over nightly gateway", () => {
  const d = decideGatewayAction("0.1.0", { ok: true, app: "kirocrew", version: "0.1.0-nightly.20260722120000" }, LOCAL);
  assert.equal(d.action, "takeover-prompt");
  assert.equal(d.otherFamily, "nightly");
});

test("the lts edition is its own family; a missing edition reads as oss", () => {
  assert.equal(identityFamily("0.1.0", "lts"), "lts");
  assert.equal(identityFamily("0.1.0", "oss"), "prod");
  assert.equal(identityFamily("0.1.0", undefined), "prod");
  assert.equal(identityFamily("", "lts"), null);
  assert.equal(FAMILY_META.lts.appName, "KiroCrew LTS"); // brand-ok
  assert.equal(FAMILY_META.lts.displayName, "Kiro Crew LTS");
});

test("cross family prompts: lts shell over an oss gateway of the same version", () => {
  // Without the edition the two read as one prod family, and the LTS shell
  // would adopt the oss gateway on the shared port.
  const oss = { ok: true, app: "kirocrew", version: "0.1.0" };
  const d = decideGatewayAction("0.1.0", oss, { ...LOCAL, ownEdition: "lts" });
  assert.equal(d.action, "takeover-prompt");
  assert.equal(d.otherFamily, "prod");
  const legacy = decideGatewayAction("0.1.0", { ...oss, edition: "oss" }, { ...LOCAL, ownEdition: "lts" });
  assert.equal(legacy.otherFamily, "prod");
});

test("cross family prompts: oss shell over an lts gateway; lts over lts reuses", () => {
  const lts = { ok: true, app: "kirocrew", version: "0.1.0", edition: "lts" };
  const d = decideGatewayAction("0.1.0", lts, LOCAL);
  assert.equal(d.action, "takeover-prompt");
  assert.equal(d.otherFamily, "lts");
  const same = decideGatewayAction("0.1.0", lts, { ...LOCAL, ownEdition: "lts" });
  assert.equal(same.action, "reuse");
  assert.equal(same.reason, "same-family");
});

test("a service-managed gateway of the other edition prompts; a service of the same edition reuses", () => {
  // Reusing a service across editions would put the LTS app on the oss backend.
  const SERVICE = { localOwner: "service" };
  const oss = { ok: true, app: "kirocrew", version: "0.1.0" };
  const lts = { ...oss, edition: "lts" };
  const ltsShell = decideGatewayAction("0.1.0", oss, { ...SERVICE, ownEdition: "lts" });
  assert.deepEqual(ltsShell, { action: "takeover-prompt", otherFamily: "prod", otherVersion: "0.1.0", holder: "service" });
  assert.equal(decideGatewayAction("0.1.0", lts, SERVICE).holder, "service");
  assert.equal(decideGatewayAction("0.1.0", lts, { ...SERVICE, ownEdition: "lts" }).action, "reuse");
  // Nightly and production keep their historical service reuse.
  const nightly = { ...oss, version: "0.1.0-nightly.20260722120000" };
  assert.equal(decideGatewayAction("0.1.0", nightly, SERVICE).action, "reuse");
});

test("legacy gateway without identity fields reuses (historical behavior)", () => {
  assert.equal(decideGatewayAction("0.1.0-nightly.20260722120000", { ok: true }).action, "reuse");
});

test("unreachable/unparseable health reuses", () => {
  assert.equal(decideGatewayAction("0.1.0-nightly.20260722120000", null).action, "reuse");
});

test("non-kirocrew responder on the port reuses (never evict a stranger)", () => {
  const d = decideGatewayAction("0.1.0-nightly.20260722120000", { ok: true, app: "other", version: "9.9.9" });
  assert.equal(d.action, "reuse");
});

test("unclassifiable own version never evicts", () => {
  assert.equal(decideGatewayAction("", { ok: true, app: "kirocrew", version: "0.1.0" }).action, "reuse");
});

// ── Locality: a cross-family payload alone must never authorise an eviction ──
// An `ssh -L 5476:localhost:5476 host` forward makes a REMOTE gateway answer
// /api/health on localhost with a payload identical to a local install's. Every
// case below is cross-family (the family logic says "evict") and must still
// reuse, because the port is not held by a local KiroCrew process.
const CROSS_FAMILY_HEALTH = { ok: true, app: "kirocrew", version: "0.1.0" };
const NIGHTLY_SHELL = "0.2.0-nightly.20260722120000";

test("tunnelled remote gateway is reused, never evicted (ssh owns the socket)", () => {
  const d = decideGatewayAction(NIGHTLY_SHELL, CROSS_FAMILY_HEALTH, { localOwner: "foreign" });
  assert.equal(d.action, "reuse");
  assert.match(d.reason, /non-local-holder:foreign/);
});

test("no visible local listener is reused, never evicted", () => {
  const d = decideGatewayAction(NIGHTLY_SHELL, CROSS_FAMILY_HEALTH, { localOwner: "none" });
  assert.equal(d.action, "reuse");
  assert.match(d.reason, /non-local-holder:none/);
});

test("a failed owner probe fails SAFE: unknown never evicts", () => {
  // "couldn't look" must never be mistaken for "safe to kill".
  const d = decideGatewayAction(NIGHTLY_SHELL, CROSS_FAMILY_HEALTH, { localOwner: "unknown" });
  assert.equal(d.action, "reuse");
  assert.match(d.reason, /non-local-holder:unknown/);
});

test("omitting the locality input defaults to no eviction", () => {
  // A caller that forgets the third argument must not inherit the old
  // evict-on-payload-alone behavior.
  assert.equal(decideGatewayAction(NIGHTLY_SHELL, CROSS_FAMILY_HEALTH).action, "reuse");
});

test("a genuine local rival install still prompts (cross-app mutex preserved)", () => {
  // Regression pin for the case the takeover was built for (#193): two installs
  // on ONE machine sharing ~/.kiro/crew and :5476. The guard must keep working.
  const d = decideGatewayAction(NIGHTLY_SHELL, CROSS_FAMILY_HEALTH, { localOwner: "kirocrew" });
  assert.equal(d.action, "takeover-prompt");
  assert.equal(d.otherFamily, "prod");
});

test("locality is checked only after family — same-family still short-circuits", () => {
  // A same-family gateway reuses for the family reason regardless of owner, so
  // the reason string stays useful for diagnosing reuse causes.
  const d = decideGatewayAction("0.1.0", { ok: true, app: "kirocrew", version: "0.1.0-insider.3" }, { localOwner: "foreign" });
  assert.equal(d.action, "reuse");
  assert.equal(d.reason, "same-family");
});

test("FAMILY_META separates display names from quit-by-name targets", () => {
  // Both installs deliberately share one bundle identifier, so the app NAME
  // is the only valid AppleScript targeting handle.
  assert.equal(FAMILY_META.prod.appName, "KiroCrew");
  assert.equal(FAMILY_META.nightly.appName, "KiroCrew Nightly");
  assert.equal(FAMILY_META.prod.displayName, "Kiro Crew");
  assert.equal(FAMILY_META.nightly.displayName, "Kiro Crew Nightly");
});

test("identity probe targets /api/health, never /api/status", () => {
  // Regression pin: /api/status's payload has no `app` field. Probing it makes
  // decideGatewayAction classify every gateway as "unidentified" and silently
  // disables the takeover path.
  assert.equal(HEALTH_IDENTITY_PATH, "/api/health");
  assert.notEqual(HEALTH_IDENTITY_PATH, "/api/status");
});

// ── Readiness: adopting must be gated on SERVING, not merely ANSWERING ──────
// /api/status and /api/health both stay 200 while the backend drains after
// POST /api/shutdown, so a relaunch during a graceful stop used to adopt the
// dying gateway ("reusing existing gateway — bundled backend NOT spawned") and
// then wait on a port nothing would ever answer again. Only /api/ready flips
// to 503 with `shutting_down: true` the moment shutdown is requested.

test("readiness probe targets /api/ready, never the drain-blind status/health URLs", () => {
  assert.equal(READY_PATH, "/api/ready");
  assert.notEqual(READY_PATH, "/api/status");
  assert.notEqual(READY_PATH, HEALTH_IDENTITY_PATH);
});

test("a serving gateway (200) is ready to adopt", () => {
  assert.equal(classifyGatewayReadiness(200, { ready: true }), "ready");
});

test("a draining gateway (503 + shutting_down) refuses adoption", () => {
  // The incident shape: a relaunch arriving seconds into a graceful stop.
  // Adopting here is the root cause of the dead-window bug.
  assert.equal(
    classifyGatewayReadiness(503, { ready: false, shutting_down: true }),
    "shutting-down",
  );
});

test("a booting gateway (503 without the marker) is adoptable — the splash already waits", () => {
  assert.equal(
    classifyGatewayReadiness(503, { ready: false, startup_complete: false }),
    "starting",
  );
});

test("a detail-withheld 503 payload stays adoptable (marker gated on check_host)", () => {
  // A disallowed-Host caller gets only {"ready": false}; without the positive
  // shutdown marker the classification must fail open to the historical adopt.
  assert.equal(classifyGatewayReadiness(503, { ready: false }), "starting");
});

test("an unparseable 503 body classifies on status alone, never refuses", () => {
  assert.equal(classifyGatewayReadiness(503, null), "starting");
});

test("legacy gateways and failed probes keep the historical adopt behavior", () => {
  assert.equal(classifyGatewayReadiness(404, null), "unknown"); // no /api/ready endpoint
  assert.equal(classifyGatewayReadiness(null, null), "unknown"); // probe error/timeout
  assert.equal(classifyGatewayReadiness(undefined, null), "unknown");
});

test("the first load may go ahead of the start once a page has chats to show", () => {
  const starting = { ready: false, startup_complete: false };
  assert.equal(classifyFirstLoadReadiness(503, { ...starting, page_ready: true }), "page-ready");
  // No saved chats, an older gateway, or a payload that is not the marker: wait.
  assert.equal(classifyFirstLoadReadiness(503, starting), "starting");
  assert.equal(classifyFirstLoadReadiness(503, null), "starting");
  assert.equal(classifyFirstLoadReadiness(503, { page_ready: "true" }), "starting");
  // A gateway that is stopping is never opened, and one that is ready needs no marker.
  assert.equal(classifyFirstLoadReadiness(503, { shutting_down: true, page_ready: true }), "shutting-down");
  assert.equal(classifyFirstLoadReadiness(200, { ready: true }), "ready");
  assert.equal(classifyFirstLoadReadiness(null, null), "unknown");
});

test("the marker changes no other reading of a starting gateway", () => {
  assert.equal(classifyGatewayReadiness(503, { ready: false, page_ready: true }), "starting");
});

test("only a POSITIVE boolean marker refuses — truthy junk does not", () => {
  // The payload is remote input; a string "false" or 1 must not flip the
  // refuse-to-adopt path.
  assert.equal(classifyGatewayReadiness(503, { shutting_down: "false" }), "starting");
  assert.equal(classifyGatewayReadiness(503, { shutting_down: 1 }), "starting");
});


test("older current-bundle gateways require a warning before reuse", () => {
  for (const localOwner of ["kirocrew", "service"]) {
    const decision = decideGatewayAction("0.7.1", { app: "kirocrew", version: "0.7.0" }, {
      localOwner, bundledGateway: true,
    });
    assert.deepEqual(decision, {
      action: "warn-stale", oldVersion: "0.7.0", reason: "same-family",
    });
  }
});

test("a bundle version, when given, is what the stale check compares", () => {
  const health = { app: "kirocrew", version: "0.12.0.3" };
  const opts = { localOwner: "service", bundledGateway: true };
  assert.equal(decideGatewayAction("0.12.0-rc.5", health, opts).action, "reuse",
    "the release version alone does not rank above the build number");
  assert.deepEqual(decideGatewayAction("0.12.0-rc.5", health, { ...opts, bundleVersion: "0.12.0.4" }), {
    action: "warn-stale", oldVersion: "0.12.0.3", reason: "same-family",
  });
  assert.equal(decideGatewayAction("0.12.0-rc.5", health, { ...opts, bundleVersion: "0.12.0.3" }).action, "reuse");
  assert.equal(decideGatewayAction("0.12.0-rc.5", health, { ...opts, bundleVersion: "0.12.0.2" }).action, "reuse");
  assert.equal(decideGatewayAction("0.12.0-rc.5", health, {
    localOwner: "service", bundledGateway: false, bundleVersion: "0.12.0.4",
  }).action, "reuse", "still needs a proven bundle");
});

test("stale warnings require a proven local bundle and a strictly newer same-family app", () => {
  const cases = [
    ["foreign", true, "0.7.0"], ["none", true, "0.7.0"], ["unknown", true, "0.7.0"],
    ["service", false, "0.7.0"], ["kirocrew", false, "0.7.0"],
    ["kirocrew", true, "0.7.1"], ["kirocrew", true, "0.8.0"],
    ["kirocrew", true, ""], ["kirocrew", true, "dev"],
  ];
  for (const [localOwner, bundledGateway, version] of cases) {
    assert.equal(decideGatewayAction("0.7.1", { app: "kirocrew", version }, {
      localOwner, bundledGateway,
    }).action, "reuse", JSON.stringify({ localOwner, bundledGateway, version }));
  }
});
