/**
 * Mochi shell facade — the ONE surface main.js touches.
 *
 * Everything the Electron shell runs for the Mochi builtin lives under
 * electron/mochi/ (a deliberate FIRST-PARTY exception: window-layer code needs
 * main-process APIs, and a generic "apps run JS in the main process" extension
 * point was rejected as a sandbox bypass). This module is the single entry:
 * main.js calls initMochi() once at startup and shutdownMochi() once at quit,
 * and injects the three pieces of shell environment the watcher needs. No
 * other Mochi symbol crosses into main.js, so removing the app from the shell
 * is deleting this folder and the two calls.
 */

const http = require("http");
const { app, ipcMain } = require("electron");
const Store = require("electron-store");
const { seedRenamedStore } = require("../store-rename");
const { STORE_FILE_MODE, tightenStoreFileMode } = require("../store-file-mode");
const { openLocalImage } = require("../app-local-files");
const { sessionCookieHeader, sessionPortShared } = require("../gateway-session-token");
const { requestGateway } = require("../gateway-request");
const { APP_LIST_PATH } = require("../app-window-host-rules");
const { linkTokenIsStale } = require("../link-token-age");
const { tunnelOrigin } = require("../app-window-gateways");
const {
  MOCHI_APP,
  parseMochiEnabled,
  remoteEnabledState,
  hostDisabledMeansTeardown,
  localMochiState,
} = require("./instanceGate");
const {
  SELF_INSTANCE,
  MACHINE_STORE_DEFAULTS,
  MIGRATED_KEY,
  petInstanceOf,
  setPetInstanceIn,
  shortcutsOf,
  setShortcutsIn,
  mergeAcceptedShortcuts,
  migrateMachinePrefs,
} = require("./machineStore");

/**
 * Mochi's own per-machine store, SEPARATE from the shell's main one.
 *
 * A distinct electron-store file (`mochi-machine.json`) rather than a few more
 * keys in main.js's store: this folder is Mochi's, so its state stays inside it
 * and removing the app stays "delete this folder and the two calls in main.js",
 * exactly as this module's header promises.
 */
const MACHINE_STORE_NAME = "mochi-machine";
const pendingGlogs = [];
let glog = (line) => pendingGlogs.push(line);

// Carry Mochi's per-machine state across the npm `name` rename, exactly as main.js
// does for the shell's config.json — the rename repoints userData, so this file is
// orphaned by the same mechanism. Order is load-bearing: the seed only ever runs
// while the destination does not exist, and `new Store(...)` below creates it.
//
// The allowlist is the namespace segments of MACHINE_STORE_DEFAULTS' dotted keys,
// not the dotted spellings themselves: electron-store resolves dots via
// dot-notation, so every user-written value in the raw file lives nested under the
// top-level "mochi" object. Deriving the segments here keeps machineStore.js the
// single owner of which keys exist.
seedRenamedStore(app.getPath("userData"), {
  storeFileName: `${MACHINE_STORE_NAME}.json`,
  keys: [...new Set(Object.keys(MACHINE_STORE_DEFAULTS).map((k) => k.split(".")[0]))],
  log: (m) => glog(`mochi store migration: ${m}`),
});

// Owner-only on every save and at boot, as main.js does; see store-file-mode.js.
const machineStore = new Store({
  name: MACHINE_STORE_NAME,
  configFileMode: STORE_FILE_MODE,
  defaults: MACHINE_STORE_DEFAULTS,
});
tightenStoreFileMode(machineStore.path, { log: (m) => glog(`mochi store mode: ${m}`) });

// Injected by initMochi(); placeholders keep every function definable at load.
let BACKEND_URL = "";
let fetchGatewayAuth = async () => ({ value: "" });

/**
 * Open Mochi's pet overlay when the builtin is enabled.
 *
 * Mochi ships defaultEnabled:false, so this is a no-op for anyone who has not
 * turned it on in the App Store. Enabled state lives in the gateway (it is an
 * app, not a shell setting), so the shell has to ask — using the same gateway
 * credential paths the dashboard window uses (see initMochi/fetchGatewayAuth).
 *
 * Everything is best-effort: any failure (no token, gateway slow, app absent)
 * just means no pet this launch. The dashboard must never be held up by it.
 */
// Logged once per outcome per minute so alternating 403/disabled polls cannot
// defeat deduplication. A real enabled-state change is still logged promptly.
const MOCHI_PROBE_LOG_REPEAT_MS = 60_000;
const recentMochiProbes = new Map();
let lastMochiProbeState = "";
function probeLog(outcome) {
  const now = Date.now();
  for (const [message, loggedAt] of recentMochiProbes) {
    if (now - loggedAt >= MOCHI_PROBE_LOG_REPEAT_MS) recentMochiProbes.delete(message);
  }
  const knownState = outcome === "mochi installed but disabled" ||
    outcome === "mochi enabled — opening pet" || outcome.startsWith("mochi not among ");
  const stateChanged = knownState && outcome !== lastMochiProbeState;
  if (knownState) lastMochiProbeState = outcome;
  // A known state that has not changed was already logged when it became
  // current; suppress it indefinitely so a steady state cannot re-log once the
  // repeat window lapses. The TTL re-log is for error outcomes only.
  if (knownState && !stateChanged) return;
  if (!stateChanged && recentMochiProbes.has(outcome)) return;
  recentMochiProbes.set(outcome, now);
  glog("Mochi pet probe: " + outcome);
}

// Cached because the reconcile loop runs every few seconds and a locally- or
// SSH-minted credential comes from an endpoint that MINTS A NEW SESSION TOKEN
// on every call — polling it would issue hundreds of tokens an hour and grow
// the revoked-nonce table for no reason. Cleared on any 401/403 so a
// genuinely expired credential is re-resolved. Holds `{ value, viaCookie }`:
// `value` is the credential fetchGatewayAuth() found (empty when it found
// none), and `viaCookie` says HOW it must be delivered — see
// withGatewayAuth().
//
// A minted link token is also re-resolved before the gateway's 300 s window
// would refuse it (../link-token-age.js): that refusal is a `denied` security
// event, and its 403 would snap the probe back to its base cadence.
let cachedGatewayAuth = { value: "" };
let cachedGatewayAuthAt = 0;

async function gatewayToken() {
  // A shared `localhost` port sends no credential of any kind, cached or new.
  if (sessionPortShared(BACKEND_URL)) return { value: "" };
  if (cachedGatewayAuth.value && !linkTokenIsStale(cachedGatewayAuth, cachedGatewayAuthAt, Date.now())) {
    return cachedGatewayAuth;
  }
  // Stamped before the mint, so the measured age never undercounts it.
  const resolvedAt = Date.now();
  cachedGatewayAuth = (await fetchGatewayAuth()) || { value: "" };
  cachedGatewayAuthAt = resolvedAt;
  // Asked again: the port can become shared while the mint is in flight.
  if (sessionPortShared(BACKEND_URL)) return { value: "" };
  return cachedGatewayAuth;
}

/**
 * Attach gatewayToken()'s answer to a LOCAL-gateway request the way its auth
 * middleware expects it delivered.
 *
 * A local-secret or SSH-fetched credential is a freshly minted LINK token
 * (local-token.js / remote-token.js): the gateway checks its 5-minute `exp`
 * claim when it arrives as `?token=`, which is fine because gatewayToken()
 * re-resolves a link token before that window closes (../link-token-age.js).
 * A BORROWED session credential (gateway-session-token.js) is the opposite: it
 * is the value already sitting in the main window's `mc_token_<port>`
 * cookie, whose `exp` claim froze at the moment that window's session was
 * ORIGINALLY exchanged — almost always minutes in the past by the time
 * Mochi reads it. Sent as `?token=` it would validate for a few minutes and
 * then 401 forever, reproducing this exact bug on a delay. Sent as a
 * `Cookie` header it is checked against `session_exp` instead (hours, not
 * minutes) — the same field the browser itself relies on.
 *
 * The request is addressed at the URL it was built from. Nothing here re-derives
 * a destination: the gateway holds every loopback family the configured name
 * resolves to, and the credential was only minted at all because that coverage
 * was verified first (`listenerSecretsFor`), so the name the URL already carries
 * can reach no one else.
 */
function withGatewayAuth(url, auth) {
  if (!auth || !auth.value) return { url, headers: {} };
  if (auth.viaCookie) {
    // The RAW port, matching gateway-session-token.js: this name has to be the one
    // the GATEWAY chose, and on a scheme-default port that is its own listen
    // port, which this process cannot know behind a tunnel. A borrowed
    // credential only ever exists for a URL that stated its port, so resolving a
    // default here could only ever name another gateway's cookie.
    const cookie = sessionCookieHeader(url, auth.value);
    return { url, headers: cookie ? { Cookie: cookie } : {} };
  }
  const sep = url.includes("?") ? "&" : "?";
  return { url: `${url}${sep}token=${encodeURIComponent(auth.value)}`, headers: {} };
}

/**
 * Which gateway's Mochi the pet shows.
 *
 * Mochi is a builtin, so its data belongs to the gateway it lives in — and a
 * user can have several gateways reachable at once (one local "self" plus
 * remotes forwarded in over ssh -L, which CORE manages via /api/instances). The
 * pet, by contrast, is a single machine-wide resource: one pet on the screen. So
 * `petInstance` (a Mochi setting on the LOCAL gateway) chooses whose Mochi it
 * shows, and this is where that choice becomes an origin.
 *
 * SELF IS THE FLOOR. The id is stored opaquely and deliberately not validated at
 * write time — instances come and go (TTL expiry, tunnel down) and a saved
 * choice must survive one being briefly away. Resolution is therefore where the
 * fallback happens, and it can always land on the local gateway, which is why
 * "no usable instance" is not a state the pet can get stuck in.
 *
 * Cached in a module variable because the accelerator handlers are synchronous;
 * the reconcile tick refreshes it every few seconds.
 */
let mochiPetBaseUrl = BACKEND_URL;
/**
 * First-load token for the pet's windows. EMPTY for `self`, where the dashboard's
 * same-origin cookie is already established — so the local path is byte-identical
 * to before this feature existed.
 */
let mochiPetToken = "";
/**
 * WHICH instance the pet is showing ("self" or an instance id).
 *
 * Tracked separately from the origin because local ports are RECYCLED (the
 * allocator hands out "the first free port at or above 7778"), so a dead instance
 * releasing its port and another instance taking it produces the same
 * `localhost:<port>` for a DIFFERENT gateway. Comparing origins alone would read
 * that as "no change" and leave the windows showing the old instance's content.
 */
let mochiPetInstanceId = "self";

/**
 * Ask core to connect one instance and hand back its token.
 *
 * ONE call does everything the shell needs. `POST /api/instances/{id}/connect` is
 * idempotent (an already-connected tunnel returns its cached token) AND it
 * validates that token over the live tunnel before handing it over, re-minting
 * when it has gone stale — which happens after a remote `kirocrew restart` or a
 * failed self-heal. That is why this is a single connect rather than "list to
 * find the port, then fetch a token": a token we did not validate produces a
 * server-rendered 403 on first load, and a top-level window that lands on a 403
 * page has no way to recover itself.
 *
 * Called on the LOCAL gateway with the LOCAL token: this is core's control plane,
 * so the shell never needs a remote secret. Core mints the remote token for us.
 *
 * @returns {Promise<{localPort: number, token: string}|null>} null = unusable
 */
function connectInstance(instanceId, auth, { timeoutMs = 15000 } = {}) {
  return new Promise((resolve) => {
    const { url, headers } = withGatewayAuth(
      `${BACKEND_URL}/api/instances/${encodeURIComponent(instanceId)}/connect`,
      auth,
    );
    const req = requestGateway(
      url,
      { method: "POST", timeout: timeoutMs, headers },
      (res) => {
        let data = "";
        res.on("data", (c) => { data += c; });
        res.on("end", () => {
          // 403 (feature off) and 404 (the saved id is gone) are ANSWERS: this
          // instance really cannot host the pet. 502/503 (link or manager down)
          // and every transport failure are NON-answers.
          if (res.statusCode === 403 || res.statusCode === 404) {
            return resolve({ known: true, usable: false });
          }
          if (res.statusCode !== 200) return resolve({ known: false });
          try {
            const body = JSON.parse(data);
            const localPort = Number(body && body.local_port);
            if (body && body.state === "connected" && body.token && Number.isInteger(localPort) && localPort > 0) {
              return resolve({ known: true, usable: true, localPort, token: String(body.token) });
            }
            // A 200 that is not a connected tunnel is still a real answer.
            return resolve({ known: true, usable: false });
          } catch { /* fall through */ }
          resolve({ known: false });
        });
        res.on("error", () => resolve({ known: false }));
      },
    );
    req.on("error", () => resolve({ known: false }));
    req.on("timeout", () => { req.destroy(); resolve({ known: false }); });
    req.end();
  });
}

/**
 * Is Mochi enabled ON that instance?
 *
 * Part of "can X host the pet", NOT part of "should there be a pet" — those are
 * two different questions and they belong to two different machines. Whether a
 * pet exists at all is a LOCAL preference (see mochiEnabledState, which probes
 * self, alongside petInstance and the accelerators). Whether instance X can be
 * the one shown is a property OF X: tunnel up, port allocated, and its owner has
 * Mochi turned on.
 *
 * Treated exactly like a down tunnel: not usable => fall back to self. We never
 * enable anything remotely — the App Store toggle on that machine belongs to its
 * owner, and this only reads its current value. Without this check the remote
 * happily serves `/app-windows/mochi/pet.html` (those routes are gated on the file
 * existing, not on the app being enabled) and then 403s every single
 * `/api/apps/mochi/*` call — a pet that draws but is completely inert, with no
 * explanation anywhere.
 *
 * CACHED because the reconcile tick is 5s and this request crosses an SSH
 * tunnel. Enabled-ness only changes when a human flips it in an App Store, so a
 * minute of staleness is invisible; a round trip every 5s is not.
 *
 * TRI-STATE, like mochiEnabledState: "enabled" | "disabled" | "unknown". A
 * non-answer over a tunnel that just came back up is the common case on a
 * network reconnect, and it is neither a "no" (which would move the pet) nor a
 * "yes" (which used to CREATE an overlay for a disabled app — see
 * remoteEnabledState). Only definite answers are cached.
 */
const REMOTE_ENABLED_TTL_MS = 60_000;
const remoteEnabledCache = new Map();

async function remoteMochiEnabled(instanceId, localPort, token) {
  const cached = remoteEnabledCache.get(instanceId);
  if (cached && Date.now() - cached.at < REMOTE_ENABLED_TTL_MS) {
    return remoteEnabledState(cached.enabled);
  }

  const enabled = await new Promise((resolve) => {
    const req = http.request(
      `${tunnelOrigin(localPort)}/api/apps?token=${encodeURIComponent(token)}`,
      { method: "GET", timeout: 8000 },
      (res) => {
        if (res.statusCode !== 200) { res.resume(); return resolve(null); }
        let data = "";
        res.on("data", (c) => { data += c; });
        res.on("end", () => {
          try {
            resolve(parseMochiEnabled(JSON.parse(data)));
          } catch { resolve(null); }
        });
        res.on("error", () => resolve(null));
      },
    );
    req.on("error", () => resolve(null));
    req.on("timeout", () => { req.destroy(); resolve(null); });
    req.end();
  });

  // A non-answer is NOT cached and NOT read as disabled — or as enabled.
  if (enabled === null) return remoteEnabledState(enabled);
  remoteEnabledCache.set(instanceId, { at: Date.now(), enabled });
  return remoteEnabledState(enabled);
}

/**
 * Forget instances that are no longer configured.
 *
 * Without this the cache only ever grows, and `remoteEnabledSnapshot()` keeps
 * reporting ids the user has since deleted — a slow leak whose visible symptom is
 * a badge for something that no longer exists.
 */
function pruneRemoteEnabledCache(instances) {
  const alive = new Set((instances || []).map((i) => i && i.id).filter(Boolean));
  for (const id of [...remoteEnabledCache.keys()]) {
    if (!alive.has(id)) remoteEnabledCache.delete(id);
  }
}

/** Is there a still-fresh answer for this instance? Used to skip needless probes. */
function hasFreshEnabled(instanceId) {
  const entry = remoteEnabledCache.get(instanceId);
  return !!entry && Date.now() - entry.at < REMOTE_ENABLED_TTL_MS;
}

/** What the switcher shows per instance; also the shell's own resolvability input. */
function remoteEnabledSnapshot() {
  const out = {};
  for (const [id, entry] of remoteEnabledCache) out[id] = entry.enabled;
  return out;
}

/**
 * Learn "is Mochi on there" for every instance the user could actually pick.
 *
 * WHY ALL OF THEM, not just the selected one: Mochi ships defaultEnabled:false, so
 * a freshly added remote has Mochi OFF. That makes "reachable but Mochi is off" the
 * DEFAULT state of any remote the user has not explicitly enabled it on — the
 * first-run case, not an edge case. A badge that only appeared on the row you had
 * already chosen could never warn you before choosing, which was its whole point.
 *
 * WHY ONLY LIVE ONES: `connect` opens a tunnel. Probing every configured instance
 * would have the shell establishing SSH connections for instances the user never
 * picked, and would churn core's warm set (each warm instance is a full dashboard
 * SPA). Restricting to already-connected instances costs nothing new — the tunnel
 * is up and connect returns its cached token — and loses no coverage, because a
 * disconnected row is already shown as unpickable for that reason. Every row that
 * LOOKS pickable gets a real answer.
 *
 * Parallel, and every failure degrades to "unknown" (no badge) rather than blocking
 * the list. Answers land in the same 60s cache the resolver uses.
 */
async function probeAllLiveInstancesEnabled() {
  const localAuth = await gatewayToken();
  if (!localAuth.value) return remoteEnabledSnapshot();
  const listed = await fetchInstances(localAuth);
  if (!listed.known) return remoteEnabledSnapshot();
  pruneRemoteEnabledCache(listed.instances);
  // Skip anything we already have a fresh answer for. This is what makes the
  // switcher safe to POLL: without it every refresh would re-issue a connect per
  // live instance, because the 60s cache sits on the enabled answer rather than on
  // the connect that fetches its token.
  const live = listed.instances.filter((i) => instanceIsLive(i) && !hasFreshEnabled(i.id));
  await Promise.all(
    live.map(async (inst) => {
      try {
        // Shorter connect timeout than the pet's resolve path: this one runs while
        // a user waits on a Settings pane, and a stale "connected" whose tunnel
        // actually died must not hang the whole list behind one row.
        const conn = await connectInstance(inst.id, localAuth, { timeoutMs: 6000 });
        if (conn.known && conn.usable) {
          await remoteMochiEnabled(inst.id, conn.localPort, conn.token);
        }
      } catch {
        /* unknown = no badge; never let one row break the pane */
      }
    }),
  );
  return remoteEnabledSnapshot();
}

/**
 * Core's instance list, read from the LOCAL gateway (it owns the registry).
 *
 * READ-ONLY and side-effect free, which is why it comes first: `connect` opens a
 * tunnel, so it must never be the thing that discovers whether one is up.
 */
/**
 * Core's instance list, read from the LOCAL gateway (it owns the registry).
 *
 * READ-ONLY and side-effect free, which is why it comes first: `connect` opens a
 * tunnel, so it must never be the thing that discovers whether one is up.
 *
 * `state` mirrors the renderer's `InstancesView` discriminant so the switcher can
 * render the SAME four outcomes it renders on the same-origin path. Collapsing
 * 403 and `active:false` into "an empty ready list" costs the user the only
 * guidance they get: `disabled` says "enable multi-instance in Settings" and
 * `inactive` says "restart the gateway", and without them a user with the feature
 * off just sees "This computer" and no way forward.
 */
function fetchInstances(auth) {
  return new Promise((resolve) => {
    const { url, headers } = withGatewayAuth(`${BACKEND_URL}/api/instances`, auth);
    const req = requestGateway(
      url,
      { method: "GET", timeout: 5000, headers },
      (res) => {
        // 403 is an ANSWER: instances.enabled is off, so there are genuinely no
        // remotes to point at. Every other non-200 is a NON-answer.
        if (res.statusCode === 403) {
          res.resume();
          return resolve({ known: true, state: "disabled", instances: [] });
        }
        if (res.statusCode !== 200) { res.resume(); return resolve({ known: false, state: "error" }); }
        let data = "";
        res.on("data", (c) => { data += c; });
        res.on("end", () => {
          try {
            const body = JSON.parse(data);
            const list = Array.isArray(body) ? body : body && body.instances;
            if (!Array.isArray(list)) return resolve({ known: false, state: "error" });
            // `active:false` = the registry is configured but the manager is not
            // running, i.e. "needs restart" — a distinct, actionable state.
            const state = body && body.active === false ? "inactive" : "ready";
            return resolve({ known: true, state, instances: list });
          } catch { resolve({ known: false, state: "error" }); }
        });
        res.on("error", () => resolve({ known: false, state: "error" }));
      },
    );
    req.on("error", () => resolve({ known: false, state: "error" }));
    req.on("timeout", () => { req.destroy(); resolve({ known: false, state: "error" }); });
    req.end();
  });
}

/**
 * Is this instance ALREADY carrying a live tunnel we can ride?
 *
 * The gate on ever calling `connect`. Mochi follows core's tunnels; it does not
 * open them. Attempting a connect on a down instance would mean the pet's 5s
 * reconcile silently establishing SSH connections the user never asked for — and
 * each attempt can block for as long as SSH takes to fail.
 */
function instanceIsLive(inst) {
  const localPort = inst ? Number(inst.local_port) : 0;
  return !!(
    inst &&
    inst.status &&
    inst.status.state === "connected" &&
    Number.isInteger(localPort) &&
    localPort > 0
  );
}

/**
 * Resolve `petInstance` to the origin, first-load token and IDENTITY the pet's
 * windows should use — or `{ keep: true }` meaning "we could not tell; change
 * nothing".
 *
 * THE KEEP OUTCOME EXISTS FOR THE SAME REASON `mochiEnabledState` is tri-state.
 * Falling back to self on a NON-answer looks harmless but is not: it flips the
 * resolved target, which makes `switched` true, which destroys and rebuilds every
 * Mochi window on self — and then does it a second time when the link recovers.
 * One 5s tick that timed out would cost the user their chat panel twice. A
 * definite answer (403 feature-off, 404 id-gone, a listed instance that is simply
 * not connected) still falls back, because that is a fact rather than a failure.
 *
 * IDENTITY, not just origin: local ports are recycled ("first free port at or
 * above 7778"), so instance A dying and instance B being connected can hand B the
 * same `localhost:<port>` A had. Comparing origins alone would then read as "no
 * change" and leave windows showing A's content under B's identity.
 */
async function resolveMochiTarget(choice) {
  const self = { baseUrl: BACKEND_URL, token: "", instanceId: SELF_INSTANCE };
  // The pointer comes from the SHELL's own store now, so there is no
  // "could not read the setting" case left to handle here — it is always
  // readable, including while the host gateway's Mochi is disabled, which is
  // precisely what lets a remote pet outlive a local disable.
  if (!choice || choice === SELF_INSTANCE) {
    mochiInstanceLog("showing this computer's Mochi");
    return self;
  }

  const localAuth = await gatewayToken();
  if (!localAuth.value) return { keep: true };

  // List FIRST. Only an already-live instance is offered a connect, so the pet
  // never brings a tunnel up on its own.
  const listed = await fetchInstances(localAuth);
  if (!listed.known) {
    mochiInstanceLog("could not read the instance list — leaving Mochi where it is");
    return { keep: true };
  }
  pruneRemoteEnabledCache(listed.instances);

  const inst = listed.instances.find((i) => i && i.id === choice);
  if (!instanceIsLive(inst)) {
    // A real answer from core: it is listed-but-down, or no longer listed at all.
    mochiInstanceLog(`petInstance "${choice}" is not connected — showing this computer's Mochi`);
    return self;
  }

  const conn = await connectInstance(choice, localAuth);
  if (!conn.known) {
    mochiInstanceLog(`petInstance "${choice}" did not answer — leaving Mochi where it is`);
    return { keep: true };
  }
  if (!conn.usable) {
    mochiInstanceLog(`petInstance "${choice}" is not usable — showing this computer's Mochi`);
    return self;
  }
  const remoteMochi = await remoteMochiEnabled(choice, conn.localPort, conn.token);
  if (remoteMochi === "unknown") {
    // Same discipline as `!conn.known`: a slow or garbled reply from a tunnel
    // that just came back must neither move the pet nor invent an enabled one.
    mochiInstanceLog(`petInstance "${choice}" did not say whether Mochi is on — leaving Mochi where it is`);
    return { keep: true };
  }
  if (remoteMochi === "disabled") {
    mochiInstanceLog(`petInstance "${choice}" has Mochi turned off — showing this computer's Mochi`);
    return self;
  }
  mochiInstanceLog(`petInstance "${choice}" resolved to port ${conn.localPort}`);
  // 127.0.0.1, the only address the tunnel holds: `localhost` can reach a ::1
  // listener on the same port first (see tunnelOrigin). The auth cookie stays
  // named per port (mc_token_<port>), so it is not confused with this
  // computer's own gateway cookie.
  return {
    baseUrl: tunnelOrigin(conn.localPort),
    token: conn.token,
    instanceId: choice,
  };
}

// Unknown responses do not replace the last confirmed target: a later successful
// resolution of that same target is not another state change.
const MOCHI_INSTANCE_LOG_REPEAT_MS = 60_000;
const recentMochiInstanceLogs = new Map();
let lastKnownMochiInstanceState = "";
function mochiInstanceLog(message) {
  const now = Date.now();
  for (const [outcome, loggedAt] of recentMochiInstanceLogs) {
    if (now - loggedAt >= MOCHI_INSTANCE_LOG_REPEAT_MS) recentMochiInstanceLogs.delete(outcome);
  }
  const knownState = message !== "could not read the instance list — leaving Mochi where it is" &&
    !message.includes(" did not answer — leaving Mochi where it is");
  const stateChanged = knownState && message !== lastKnownMochiInstanceState;
  if (knownState) lastKnownMochiInstanceState = message;
  // A known target that has not changed was already logged when it became
  // current; suppress it indefinitely so a steady state cannot re-log once the
  // repeat window lapses. The TTL re-log is for unknown outcomes only.
  if (knownState && !stateChanged) return;
  if (!stateChanged && recentMochiInstanceLogs.has(message)) return;
  recentMochiInstanceLogs.set(message, now);
  glog(`mochi instance: ${message}`);
}

/**
 * TRI-STATE on purpose: "enabled" | "disabled" | "unknown".
 *
 * This used to return a bare boolean, so a transient failure — one 403 on a
 * token being re-minted, a 5s timeout, an unparseable body — was indistinguishable
 * from "the user turned Mochi off". The reconcile loop then ran its full teardown
 * (close the pet, hide the panel, close Settings, unregister the accelerators)
 * and rebuilt everything on the next tick. That is what read as the pet CRASHING
 * and restarting, and it also armed the panel's restore flag, after which every
 * later tick re-opened a panel the user had deliberately hidden.
 *
 * "unknown" now means DO NOTHING: whatever is on screen stays. A genuinely
 * disabled app still tears down, because the gateway answered and said so.
 *
 * "hosted" is a fourth, definite answer: this computer's Mochi record declares a
 * manifest `desktop` block, so the desktop window host serves Mochi here (from
 * whichever crew it chose) and the built-in pet stands down entirely, a remote's
 * pet included.
 */
async function mochiEnabledState() {
  const auth = await gatewayToken();
  if (!auth.value) { probeLog("no gateway token — cannot query /api/apps"); return "unknown"; }
  return new Promise((resolve) => {
    // Delivered as `?token=` or as the `mc_token_<port>` cookie depending on
    // where gatewayToken()'s answer came from — see withGatewayAuth().
    const { url, headers } = withGatewayAuth(`${BACKEND_URL}${APP_LIST_PATH}`, auth);
    const req = requestGateway(
      url,
      { method: "GET", timeout: 5000, headers },
      (res) => {
        if (res.statusCode !== 200) {
          res.resume();
          // Drop a rejected credential so the next tick re-resolves one.
          if (res.statusCode === 401 || res.statusCode === 403) cachedGatewayAuth = { value: "" };
          probeLog(`/api/apps returned HTTP ${res.statusCode}`);
          resolve("unknown");
          return;
        }
        let data = "";
        res.on("data", (c) => { data += c; });
        res.on("end", () => {
          try {
            const payload = JSON.parse(data);
            const apps = Array.isArray(payload) ? payload : payload.apps || [];
            const state = localMochiState(apps);
            if (!apps.some((a) => a && a.name === MOCHI_APP)) {
              probeLog(`mochi not among ${apps.length} installed apps`);
            } else if (state === "hosted") {
              probeLog("mochi served by the desktop window host — the built-in pet stands down");
            } else {
              probeLog(state === "enabled" ? "mochi enabled — opening pet" : "mochi installed but disabled");
            }
            resolve(state);
          } catch (err) {
            probeLog(`/api/apps response unparseable: ${err.message}`);
            resolve("unknown");
          }
        });
        res.on("error", () => resolve("unknown"));
      }
    );
    req.on("error", () => resolve("unknown"));
    req.on("timeout", () => { req.destroy(); resolve("unknown"); });
    req.end();
  });
}

/**
 * Reconcile the pet window against Mochi's enabled state, forever.
 *
 * A one-shot check at boot is not enough: enabling Mochi in the App Store has
 * to make the pet appear without restarting the shell (and disabling it has to
 * make the pet go away). The gateway does not broadcast app enable/disable over
 * the WebSocket today, so the shell polls.
 *
 * Polling is the deliberate trade: adding an `app_enabled` WS event would be
 * cleaner but means changing the apps framework, and this is one localhost
 * request every few seconds against a gateway in the same machine. Worth
 * revisiting if the framework ever grows that event.
 *
 * No state is tracked because both window operations are idempotent —
 * openPetWindow returns the existing window, closePetWindow no-ops when there
 * is none — so each tick can simply assert the desired end state.
 *
 * The cadence is ADAPTIVE, not fixed. The common steady state for anyone who
 * has not turned Mochi on (it ships defaultEnabled:false) is "disabled, and no
 * remote pet is keeping it alive" — a state a tick can neither change nor be
 * changed by until a human flips the App Store toggle. Polling that at a flat
 * 5s issues a `/api/apps` request forever and, on a gateway that answers 403
 * for a disabled app, logs a line every cycle. So once a tick
 * SETTLES on that state the loop backs off — doubling the delay from the base
 * up to a ceiling — and snaps straight back to the base cadence the moment any
 * tick reports something else (enabled, a remote pet, or an unreadable probe).
 * Backoff rather than a hard stop because this loop is the ONLY thing that
 * notices a re-enable without a shell restart (see the header above): a stop
 * would trade the log flood for a pet that never comes back until relaunch,
 * whereas a ceiling bounds the worst-case notice of a re-enable to one ceiling
 * interval while collapsing the steady-state cost to almost nothing.
 */
const MOCHI_PET_RECONCILE_MS = 5000;
// Ceiling for the disabled-state backoff. Five minutes bounds the worst-case
// lag before a re-enable is noticed, while cutting a flat-5s idle loop's
// request/log rate by ~60x. The base doubles (5s, 10s, 20s … capped here).
const MOCHI_PET_RECONCILE_MAX_MS = 300_000;

/**
 * The reconcile outcome the SCHEDULER reads to pick the next delay.
 *
 * "idle" means this tick settled on the steady disabled state and asserting it
 * again changes nothing until a human acts — so the loop may back off. "active"
 * means anything else (enabled, a live remote pet, or an unreadable probe that
 * must be retried promptly), so the loop returns to the base cadence. It is a
 * hint about CADENCE only; it never gates the reconcile's own window work.
 */
const RECONCILE_IDLE = "idle";
const RECONCILE_ACTIVE = "active";

/**
 * The next reconcile delay, given the previous delay and the last tick's
 * outcome. Pure so the backoff policy can be tested without Electron: an
 * RECONCILE_IDLE outcome doubles the delay up to the ceiling, anything else
 * resets it to the base, so a disabled Mochi is not polled at the base rate
 * forever.
 */
function nextReconcileDelay(prevDelay, outcome) {
  if (outcome !== RECONCILE_IDLE) return MOCHI_PET_RECONCILE_MS;
  const base = Number.isFinite(prevDelay) && prevDelay > 0
    ? prevDelay
    : MOCHI_PET_RECONCILE_MS;
  return Math.min(base * 2, MOCHI_PET_RECONCILE_MAX_MS);
}

/**
 * Mochi's settings object, or null on ANY failure (no token, non-200,
 * unparseable body).
 *
 * One fetch feeds every reconcile decision that needs stored state — the avatar
 * gate and the global accelerators — so a tick makes ONE request rather than one
 * per consumer.
 */
async function mochiSettings() {
  const auth = await gatewayToken();
  if (!auth.value) return null;
  return new Promise((resolve) => {
    const { url, headers } = withGatewayAuth(`${BACKEND_URL}/api/apps/mochi/settings`, auth);
    const req = requestGateway(
      url,
      { method: "GET", timeout: 5000, headers },
      (res) => {
        if (res.statusCode !== 200) {
          res.resume();
          if (res.statusCode === 401 || res.statusCode === 403) cachedGatewayAuth = { value: "" };
          resolve(null);
          return;
        }
        let data = "";
        res.on("data", (c) => { data += c; });
        res.on("end", () => {
          try {
            const parsed = JSON.parse(data);
            resolve(parsed && typeof parsed === "object" ? parsed : null);
          } catch {
            resolve(null);
          }
        });
        res.on("error", () => resolve(null));
      },
    );
    req.on("error", () => resolve(null));
    req.on("timeout", () => { req.destroy(); resolve(null); });
    req.end();
  });
}

/**
 * The user's chosen avatar, or null when they have not picked one yet.
 *
 * Null on any failure is the safe direction: a transient gateway hiccup shows
 * the picker rather than starting a pet whose avatar — and therefore personality
 * — was never chosen.
 */
function mochiAvatarOf(settings) {
  return settings && typeof settings.avatar === "string" ? settings.avatar : null;
}

/**
 * Bind the global accelerators, and rebind when the stored ones change.
 *
 * The reconcile loop is the fallback path (up to one tick of lag): the Settings
 * window applies a rebind immediately over `mochi-shortcuts:apply` so the user
 * gets instant feedback on whether the combination was available. This drift
 * check is what makes a change stick after a disable/enable cycle, and covers a
 * rebind made from another surface.
 */
function applyMochiShortcuts(desired) {
  const {
    registerMochiShortcuts,
    areMochiShortcutsRegistered,
    currentMochiShortcuts,
    MOCHI_SHORTCUT_ACTIONS,
    ACCELERATORS,
  } = require("./shortcuts");
  const live = currentMochiShortcuts();
  const target = {};
  for (const [action] of MOCHI_SHORTCUT_ACTIONS) {
    target[action] = (desired && desired[action]) ?? ACCELERATORS[action];
  }
  // An action the OS refused is absent from `live`, so this comparison also
  // retries a previously-taken key on the next tick — cheap, and it means
  // quitting the app that held the key eventually gives it back.
  const drifted = MOCHI_SHORTCUT_ACTIONS.some(
    ([action]) => live[action] !== (target[action] || undefined),
  );
  if (areMochiShortcutsRegistered() && !drifted) return null;
  return registerMochiShortcuts(
    {
      onToggleWindow: mochiToggleChatPanel,
      onHideAll: mochiToggleHideAll,
      onScreenCapture: mochiStartSnip,
    },
    target,
  );
}

/**
 * Global screen-capture shortcut.
 *
 * Capture runs in the CROP WINDOW's renderer, on KiroCrew's existing
 * getDisplayMedia path (`session.setDisplayMediaRequestHandler` is already
 * registered — see display-media.js, which also gates on the macOS Screen
 * Recording permission and surfaces guidance when it is denied). There is still
 * only one capture mechanism and one permission path.
 *
 * It used to run in the PANEL renderer, which also hosted the crop surface. That
 * put a full-screen frame inside a 320x470 window: the image scaled to ~288px
 * wide, so a pixel of drag moved ~13 source pixels and no useful region could be
 * selected. The crop surface needs a host the size of the screen — see
 * snipWindow.js.
 */
function mochiStartSnip() {
  try {
    const snip = require("./snipWindow");
    // Idempotent: the accelerator can fire again while a crop is in progress, and
    // a second full-screen surface would cover the first.
    if (snip.snipWindowIsOpen()) return;
    snip.openSnipWindow(mochiPetBaseUrl, mochiPetToken);
  } catch (err) {
    glog(`Mochi snip: could not start capture: ${err && err.message}`);
  }
}

/**
 * At most one reconcile at a time, for EVERY caller.
 *
 * The guard has to live here rather than in the interval's closure: the
 * apply-now IPC (a Settings save) calls reconcile directly, and that is precisely
 * the call most likely to coincide with a tick — both resolve `petInstance`, both
 * write mochiPetBaseUrl, and both can tear windows down. Two overlapping runs can
 * destroy and reopen the same window, or let the LOSER's origin win the variable.
 *
 * A tick JOINS an in-flight run instead of skipping outright: it is idempotent, so
 * joining gives the same answer and keeps the interval honest about completion.
 */
let reconcileInFlight = null;

// Set by startMochiWatcher(); a no-op until the watcher owns a timer. Lets an
// out-of-band reconcile (a user re-enabling or switching instances) reset the
// adaptive backoff so the pet responds promptly rather than on a slow clock.
let resetReconcileCadence = () => {};

function reconcileMochiOnce() {
  if (reconcileInFlight) return reconcileInFlight;
  reconcileInFlight = reconcileMochi().finally(() => {
    reconcileInFlight = null;
  });
  return reconcileInFlight;
}

/**
 * Reconcile with a run that STARTS after this call.
 *
 * Joining an in-flight run is not good enough for a just-saved setting: that run
 * may have read `petInstance` from the gateway BEFORE the save landed, so it would
 * faithfully re-apply the old value. Wait for it to finish, then run a fresh one.
 */
async function reconcileMochiAfterCurrent() {
  if (reconcileInFlight) {
    try {
      await reconcileInFlight;
    } catch {
      /* the in-flight run's own failure is not this caller's problem */
    }
  }
  // A user just acted (re-enable seen via apply-now, or an instance switch), so
  // drop any disabled-state backoff: the loop should be at the base cadence
  // again, not on a slow clock inherited from when the app was off.
  resetReconcileCadence();
  return reconcileMochiOnce();
}

async function reconcileMochi() {
  const {
    openPetWindow,
    closePetWindow,
    isPetWindowOpen,
    rearmBlankedOverlays,
    hasBlankedOverlay,
    setPetWindowsHidden,
  } = require("./petOverlays");
  const {
    closeAvatarWindowFromReconcile,
    setAvatarBaseUrl,
    resetAvatarChoiceGuard,
  } = require("./avatarWindow");
  const { hidePanelOnDisable, restorePanelOnEnable } = require("./panelWindow");
  const { closeSettingsWindow, setSettingsBaseUrl } = require("./settingsWindow");
  const { releaseMochiShortcuts, areMochiShortcutsRegistered } = require("./shortcuts");

  // Keep the avatar module's gateway origin current every tick, so a user's
  // right-click > Avatars works even when the picker was never opened at
  // startup (avatar already set => the reconcile loop never passed a base url).
  setAvatarBaseUrl(mochiPetBaseUrl, mochiPetToken);
  // Same for Settings: its open channel is registered at module load, so the
  // origin is the only thing it still needs from the reconcile tick.
  setSettingsBaseUrl(mochiPetBaseUrl, mochiPetToken);

  const state = await mochiEnabledState();
  // Could not tell: leave every window exactly as it is. Tearing down on a
  // failed probe is what made the pet appear to crash every few seconds. A
  // non-answer must NOT back the loop off — an expired credential clears on the
  // next tick, so retry at the base cadence rather than drifting toward the
  // ceiling on a transient failure.
  if (state === "unknown") return RECONCILE_ACTIVE;

  // ONE-SHOT migration of the per-machine prefs out of the host's Mochi
  // settings, so an existing choice is not reset by the upgrade that moves it.
  // Only while the host is ENABLED (the settings route 403s otherwise) and only
  // until it succeeds, so the steady state costs no request at all. Runs BEFORE
  // the resolve so a migrated pointer takes effect on this same tick.
  if (state === "enabled" && machineStore.get(MIGRATED_KEY) !== true) {
    migrateMachinePrefs(machineStore, await mochiSettings());
  }

  // RESOLVE BEFORE DECIDING. Every route the resolve needs — core's
  // /api/instances on the host, the remote's own /api/apps — sits outside the
  // host's Mochi gate, and the pointer now comes from the shell's store, so this
  // answer is available even while the host has Mochi switched off. Deciding on
  // teardown first and resolving second is exactly what made a local disable
  // take a remote pet with it.
  const target = await resolveMochiTarget(petInstanceOf(machineStore));
  // `keep` = we could not tell. Whatever is on screen stays, so the id that
  // matters for the teardown decision is the one already showing.
  const shownInstanceId = target.keep ? mochiPetInstanceId : target.instanceId;
  // On `keep` we do not know, and not-knowing must never destroy anything — the
  // same discipline as enabledState's "unknown". It must never CREATE anything
  // either: "keep" is only meaningful for a window that exists, so on a
  // non-answer the pet is "still usable" exactly when one is already open. A
  // definite resolve onto self means the remote is gone, and
  // `hostDisabledMeansTeardown` handles self.
  const shownStillUsable = target.keep ? isPetWindowOpen() : target.instanceId !== SELF_INSTANCE;

  // "hosted": the window host owns Mochi on this computer, so nothing of the
  // built-in pet may stay on screen beside it, whatever instance it shows.
  if (state === "hosted" || (state === "disabled" && hostDisabledMeansTeardown(shownInstanceId, shownStillUsable))) {
    closePetWindow();
    // The crop window loads from the shown crew and holds a capture grant for
    // its origin; it must not outlive the pet it was opened for.
    require("./snipWindow").closeSnipWindow();
    // Nothing is shown now, so say so. Leaving the remote's id here would let a
    // later non-answer read as "keep the remote pet" and open one for a host
    // that has Mochi switched off.
    mochiPetBaseUrl = BACKEND_URL;
    mochiPetToken = "";
    mochiPetInstanceId = SELF_INSTANCE;
    // Hide the panel rather than orphan an opaque always-on-top rectangle over
    // the desktop; re-enable restores it if it was visible.
    hidePanelOnDisable();
    // Only close a reconcile-opened picker; a user-opened Avatars window lives.
    closeAvatarWindowFromReconcile();
    // Settings has no user-owned lifetime worth preserving across a disable, and
    // leaving an always-on-top form floating over the desktop for a disabled app
    // is the same orphan bug the panel had.
    closeSettingsWindow();
    // Re-enabling with no avatar set should ask again rather than silently
    // starting a pet the user never chose.
    resetAvatarChoiceGuard();
    // Drop the global shortcuts while disabled, and forget any hideAll toggle
    // state so a later enable starts from a clean (windows-shown) baseline.
    // The window host takes them over for a record it serves, so what the user chose
    // since the shell started goes to it first. A copy that failed is tried again on
    // the next tick.
    handedToHost = state === "hosted" && (handedToHost || handOffToHost());
    if (areMochiShortcutsRegistered()) releaseMochiShortcuts(shortcutsOf(machineStore));
    mochiWindowsHidden = false;
    // Re-arm the first-open chat panel for the next enable, which a person asks for.
    mochiPanelAutoOpened = false;
    openedBehind = false;
    // SETTLED: host Mochi is off (or served by the window host) and no remote
    // pet is being kept alive, so re-asserting this teardown changes nothing
    // until a human re-enables the app or its record changes. This is the ONLY
    // outcome that lets the loop back off — see the watcher's scheduler.
    return RECONCILE_IDLE;
  }

  handedToHost = false;
  // Past here the pet is alive: either the host's Mochi is on, or it is off and
  // the pet is being served by a remote that is still live and still has Mochi
  // enabled. Everything below addresses the SHOWN gateway, so both cases take
  // the identical path — a disabled host simply stops doing its own backend work
  // (its on_shutdown cancels the pollers, watchlist guard and stats), which is
  // what the user asked for by switching it off.

  // `keep` = we could not tell. Change NOTHING: falling back would flip the
  // target, and a flipped target rebuilds every window (twice — once now and
  // again when the link recovers). Same discipline as enabledState's "unknown".
  if (!target.keep) {
    // Compare the INSTANCE, not just the origin: recycled local ports mean two
    // different instances can present the same `localhost:<port>`.
    const switched = mochiPetInstanceId !== target.instanceId || mochiPetBaseUrl !== target.baseUrl;
    mochiPetBaseUrl = target.baseUrl;
    mochiPetToken = target.token;
    mochiPetInstanceId = target.instanceId;
    if (switched) {
      glog(`mochi instance: target changed — rebuilding Mochi's windows at ${target.baseUrl}`);
      closePetWindow();
      // A crop window opened for the old crew still loads its page and holds a
      // capture grant for its origin. Close it with the pet.
      require("./snipWindow").closeSnipWindow();
      // Destroy, don't hide: a hidden panel is still a live window that the next
      // open would simply show() — still rendering the OLD instance's chat slot.
      // This variant remembers it was open, so it comes back on the new instance.
      require("./panelWindow").dropPanelForInstanceSwitch();
      closeSettingsWindow();
      closeAvatarWindowFromReconcile();
      // The rebuilt overlays come up VISIBLE, so a hideAll that was in effect is
      // now a lie: the pet is back on screen while the flag still says hidden, and
      // the next Cmd+Shift+H would take the "show" branch — the user would have to
      // press it twice to put the pet away again. Same reset the disable path does.
      mochiWindowsHidden = false;
      // New instance = a genuinely new "first open": re-arm the chat panel pop.
      mochiPanelAutoOpened = false;
    }
  }
  setAvatarBaseUrl(mochiPetBaseUrl, mochiPetToken);
  setSettingsBaseUrl(mochiPetBaseUrl, mochiPetToken);
  // The pet's menu actions go through one-shot IPC handlers, so the panel module
  // needs the current origin pushed to it rather than captured once.
  require("./panelWindow").setPanelTarget(mochiPetBaseUrl, mochiPetToken);

  // NO first-run gate. The original blocked the pet until the user picked an
  // avatar; here the backend defaults to Mochi Cat, so enabling the app from the
  // App Store gets you a companion immediately and the choice stays reversible
  // (pet right-click > Avatars, or the dashboard Appearance card). The avatar
  // window is now the Avatars gallery, opened on demand rather than at startup.
  closeAvatarWindowFromReconcile();
  setPetWindowsHidden(mochiWindowsHidden);
  openPetWindow(mochiPetBaseUrl, mochiPetToken);
  // An overlay stuck on a gateway error page (expired cookie or a transient 5xx)
  // has hidden itself; re-arm it with a token that works for the CURRENT target.
  // For a remote instance that is its own query token. For self, keep the
  // credential's delivery mode: a borrowed browser session is a Cookie header,
  // while a newly minted local credential is a query token. Reuse the cached
  // credential, never mint here: the reconcile probes already clear
  // cachedGatewayAuth on a genuine 401/403, so gatewayToken() re-resolves only
  // when the old one was truly rejected. Resolving every tick while a non-auth
  // 4xx/5xx keeps an overlay blanked would churn session nonces and evict
  // pending auth links.
  if (hasBlankedOverlay()) {
    let rearmToken = mochiPetToken;
    let rearmViaCookie = false;
    if (mochiPetInstanceId === SELF_INSTANCE) {
      const auth = await gatewayToken();
      rearmToken = auth.value;
      rearmViaCookie = auth.viaCookie;
    }
    rearmBlankedOverlays(mochiPetBaseUrl, rearmToken, rearmViaCookie);
  }
  // Fully enabled again: bring the panel back if disable had hidden it.
  restorePanelOnEnable(mochiPetBaseUrl, mochiPetToken);
  // FIRST OPEN: on the first enabled tick of a session (fresh enable, or the pet
  // first shown on a new instance), pop the chat panel once so a new user sees
  // the companion's chat and the composer's rotating shortcut tips right away.
  // One-shot (re-armed on disable / instance switch) so we never reopen a panel
  // the user then closes; restorePanelOnEnable already covers the disable→enable
  // restore, and the isPanelWindowOpen() guard avoids a double-open.
  // A start that nobody waits for (opened-behind.js) leaves it out: the panel takes the keyboard.
  if (!mochiPanelAutoOpened) {
    mochiPanelAutoOpened = true;
    const panel = require("./panelWindow");
    if (openedBehind) openedBehind = false;
    else if (!panel.isPanelWindowOpen()) {
      panel.openPanelWindow(mochiPetBaseUrl, mochiPetToken);
    }
  }
  // Bind (or rebind) the user's accelerators from the SHELL's store — one
  // keyboard is a property of this machine, not of whichever gateway the pet
  // happens to show, and holding them here is also what keeps them bound when
  // the host's Mochi is switched off. applyMochiShortcuts no-ops when they
  // already match, so the 5s loop does not unregister+re-register every tick —
  // which would briefly drop the key.
  applyMochiShortcuts(shortcutsOf(machineStore));
  // Reached only when a pet is alive (host Mochi on, or a live remote pet while
  // the host is off). Both are states a later tick must still reconcile, so the
  // loop stays at the base cadence.
  return RECONCILE_ACTIVE;
}

// ── Mochi global-shortcut handlers ─────────────────────────────────────────
// Live here (not in shortcuts.js) because they need the gateway origin and
// reach across both window modules — mirroring the original index.ts, which
// passed handlers into registerShortcuts.

/** CMD+SHIFT+M — show/hide the chat panel (the tip the composer advertises). */
function mochiToggleChatPanel() {
  require("./panelWindow").togglePanelWindow(mochiPetBaseUrl, mochiPetToken);
}

// hideAll toggle state. Unlike the original (a standalone app that used
// app.hide()/app.show() to hide its own windows), the builtin must NOT hide the
// host — app.hide() would take the dashboard with it — so it toggles Mochi's
// two windows directly. `panelWasVisibleBeforeHideAll` restores the panel to
// exactly its pre-hide visibility, matching the original's wasExpandedBeforeHide.
let mochiWindowsHidden = false;

/**
 * One-shot: has the chat panel been auto-opened for the CURRENT enabled session?
 *
 * Popping the panel the first time Mochi becomes enabled (or the pet first shows
 * on a fresh instance) lets a new user immediately see the companion's chat and
 * its composer's rotating shortcut tips. It fires ONCE per enabled session so it
 * never fights a user who then closes the panel; it is re-armed on disable and on
 * an instance switch (a genuinely new "first open").
 */
let mochiPanelAutoOpened = false;
// The app came back by itself, behind the other windows (initMochi). Holds for one panel.
let openedBehind = false;
let panelWasVisibleBeforeHideAll = false;

/** CMD+SHIFT+H — hide, then restore, all Mochi windows (pet + chat panel). */
function mochiToggleHideAll() {
  const pet = require("./petOverlays");
  const panel = require("./panelWindow");
  if (!mochiWindowsHidden) {
    panelWasVisibleBeforeHideAll = panel.hidePanelWindow();
    pet.hidePetWindow();
    mochiWindowsHidden = true;
  } else {
    pet.showPetWindow();
    // Only re-open the panel if it was visible when we hid — never surface a
    // panel the user had already put away.
    if (panelWasVisibleBeforeHideAll) panel.openPanelWindow(mochiPetBaseUrl, mochiPetToken);
    mochiWindowsHidden = false;
  }
}

function startMochiWatcher() {
  // Route pet/panel/shortcut lifecycle logging into gateway-launch.log via the
  // same helper the rest of the shell uses — a renderer crash and its forwarded
  // page errors are otherwise invisible in the packaged app.
  try { require("./panelWindow").setPanelLogger(glog); } catch { /* module shape changed */ }
  try { require("./petOverlays").setPetLogger(glog); } catch { /* module shape changed */ }
  try { require("./shortcuts").setShortcutLogger(glog); } catch { /* module shape changed */ }
  // Reserved from the first tick, enabled or not, so an app never takes them.
  try { require("./shortcuts").reserveMochiShortcuts(shortcutsOf(machineStore)); } catch { /* module shape changed */ }

  /**
   * Which instances have Mochi turned on.
   *
   * The ONE thing the switcher cannot learn by itself: Settings is served by the
   * local gateway, and asking a remote whether its Mochi is enabled needs that
   * remote's token — which only the shell has, because core mints it through the
   * local control plane (`/api/instances/{id}/connect`). Everything else in the
   * switcher comes straight from core's `/api/instances` over plain HTTP.
   *
   * This DOES reach out (see probeAllLiveInstancesEnabled) — but only to instances
   * whose tunnel is already up, in parallel, behind a 60s cache, and only when a
   * user opens the pane. It never opens a tunnel. An instance absent from the
   * returned map simply has no answer, which the UI treats as "fine" rather than
   * as "off".
   */
  ipcMain.handle("mochi-instances:enabled-map", async () => {
    try {
      return await probeAllLiveInstancesEnabled();
    } catch (err) {
      glog(`mochi instance: enabled-map failed — ${err && err.message}`);
      return {};
    }
  });

  /**
   * Apply the CURRENT pointer now instead of on the next tick.
   *
   * Kept alongside `mochi-instances:set` for the surfaces that only need "act on
   * what is stored" — a Settings save that changed other things, for instance.
   * Runs the ordinary reconcile rather than a special switch path: it already
   * resolves, rebuilds on change, and is idempotent, so there is exactly one code
   * path for switching and no second one to drift.
   */
  ipcMain.handle("mochi-instances:apply-now", async () => {
    try {
      // A run that STARTS now: joining an in-flight tick could re-apply the value
      // that tick already read, from before the save landed.
      await reconcileMochiAfterCurrent();
      return { ok: true };
    } catch (err) {
      glog(`mochi instance: apply-now failed — ${err && err.message}`);
      return { ok: false };
    }
  });

  /**
   * Rebind immediately when Settings saves an accelerator, and answer with the
   * per-action result.
   *
   * `handle` (not `on`) on purpose: whether a combination is AVAILABLE is only
   * knowable at register() time, so the renderer has to get an answer back. The
   * alternative — save and hope — is how the app previously advertised ⌘⇧M
   * while nothing was registered at all. The reconcile loop's drift check is the
   * backstop; this exists so the user is not waiting up to 5s to learn their new
   * key is taken.
   */
  ipcMain.on("mochi-pet:hide-all", () => {
    mochiToggleHideAll();
  });

  // ── Crop window relay ─────────────────────────────────────────────────────
  //
  // The crop window and the chat panel are separate renderers, so the crop has
  // to pass through the main process. Only the CROPPED png travels — the full
  // frame stays in the crop renderer, where it was captured.
  ipcMain.on("mochi-snip:ready", () => {
    // The capture resolved, so the OS picker is gone and it is safe to cover the
    // screen. Showing earlier would hide the picker behind the surface.
    try {
      require("./snipWindow").showSnipWindow();
    } catch (err) {
      glog(`Mochi snip: could not show the crop surface: ${err && err.message}`);
    }
  });

  ipcMain.on("mochi-snip:result", (_e, base64) => {
    // Trust nothing from a renderer: a non-string here would be handed straight
    // to the panel and thrown at the composer's data: URL builder.
    if (typeof base64 !== "string" || base64 === "") return;
    try {
      const win = require("./panelWindow").openPanelWindow(mochiPetBaseUrl, mochiPetToken);
      if (!win || win.isDestroyed()) return;
      const wc = win.webContents;
      const send = () => {
        try {
          if (!win.isDestroyed() && !wc.isDestroyed()) wc.send("mochi-panel:snip-delivered", base64);
        } catch {
          /* panel torn down between open and send */
        }
      };
      // A crop taken while the panel had never been opened has to wait for the
      // first load, exactly like showPanelView's own first-open timing.
      if (wc.isLoading()) wc.once("did-finish-load", send);
      else send();
    } catch (err) {
      glog(`Mochi snip: could not deliver the crop: ${err && err.message}`);
    }
  });

  ipcMain.on("mochi-snip:close", () => {
    try {
      require("./snipWindow").closeSnipWindow();
    } catch (err) {
      glog(`Mochi snip: could not close the crop surface: ${err && err.message}`);
    }
  });

  /**
   * Hand a local IMAGE to the OS viewer, so a panel thumbnail can be seen full
   * size. The panel is 320px wide, so an in-page lightbox would not actually
   * enlarge anything -- Preview (or the platform equivalent) is the real answer,
   * and it costs no new window.
   *
   * Trust nothing from the renderer: the panel displays AGENT-authored markdown,
   * so a hostile `![x](/Users/me/.ssh/id_rsa)` must not become "open this in an
   * app". Hence: an image-extension allowlist, realpath (so a symlink cannot
   * point elsewhere after the check), and a regular-file requirement. Note this
   * channel only hands a path to the OS; READING bytes into the page still goes
   * through core's /api/file-raw, which keeps its own sensitive-path gate.
   */
  ipcMain.handle("mochi-pet:open-image", async (_e, filePath) => {
    const { shell } = require("electron");
    const { openPathHardened } = require("../open-path");
    // The shell's one copy of the local-file rules, shared with the window host.
    return openLocalImage(
      {
        fs: require("fs"),
        path: require("path"),
        shell,
        openPathHardened,
        onRefused: (err) => glog(`Mochi open-image refused: ${err && err.message}`),
      },
      filePath,
    );
  });

  ipcMain.handle("mochi-shortcuts:apply", (_e, accelerators) => {
    // Trust nothing from the renderer: only the two known actions, only strings.
    const { MOCHI_SHORTCUT_ACTIONS } = require("./shortcuts");
    const desired = {};
    if (accelerators && typeof accelerators === "object") {
      for (const [action] of MOCHI_SHORTCUT_ACTIONS) {
        const value = accelerators[action];
        if (typeof value === "string") desired[action] = value;
      }
    }
    try {
      // BIND FIRST, then persist only what the OS actually accepted.
      //
      // Registration is the only way to learn whether a combination is free, and
      // storing a refused one would leave that action with no working key while
      // the store claims it has one — the user closes Settings and the accelerator
      // is simply dead. Keeping the previous value instead means the next drift
      // check rebinds something that works.
      //
      // Ordering is safe because this handler is SYNCHRONOUS: the 5s reconcile
      // tick cannot interleave between the bind and the write, so the "bound but
      // not persisted, then undone by the next tick" hazard does not arise here.
      const prev = shortcutsOf(machineStore);
      const result = applyMochiShortcuts({ ...prev, ...desired }) || {};
      // Tolerates `prev` being undefined, which is `shortcutsOf`'s documented
      // answer for "nothing stored yet" — see mergeAcceptedShortcuts.
      const keep = mergeAcceptedShortcuts(
        prev,
        desired,
        result,
        MOCHI_SHORTCUT_ACTIONS.map(([action]) => action),
      );
      // `byUser` records the intent, so a migration that lands later cannot
      // import the stale gateway copy over this rebind.
      setShortcutsIn(machineStore, keep, { byUser: true });
      return result;
    } catch (err) {
      glog(`Mochi shortcuts apply failed: ${err && err.message}`);
      return {};
    }
  });

  /**
   * The per-MACHINE prefs, read from the shell's own store.
   *
   * WHY THIS EXISTS AT ALL: every Mochi window is loaded FROM the gateway it
   * shows (pageUrl.js) and the renderer's API seam is same-origin, so a switcher
   * inside a pet that is showing a REMOTE would read and write that remote's
   * copy — while the shell reads this machine's. That mismatch is what made the
   * instance switch a one-way door. Routing both prefs through IPC gives every
   * window the same single copy regardless of who served it.
   */
  ipcMain.handle("mochi-machine:get", () => ({
    petInstance: petInstanceOf(machineStore),
    shortcuts: shortcutsOf(machineStore) || null,
  }));

  /**
   * Point the pet at an instance, and move it now rather than on the next tick.
   *
   * Write and apply in ONE call, deliberately: they were two (a same-origin
   * settings POST plus `apply-now`), and a renderer that did the first without
   * the second — or did them against different gateways — produced a stored
   * choice nothing acted on. One handler cannot half-happen.
   *
   * The id is stored OPAQUELY, not validated against the live list: instances
   * come and go, and a saved choice must survive one being briefly away.
   * Resolution is where the fallback to self lives.
   */
  ipcMain.handle("mochi-instances:set", async (_e, instanceId) => {
    try {
      // The STORE WRITE COMES FIRST, and it cannot be ordered the other way:
      // reconcile reads the store to learn which instance to build for, so
      // there is nothing to reconcile until the pointer is set.
      //
      // A reconcile that then throws therefore leaves a stored choice the 5s
      // loop keeps retrying — the switch is deferred, not lost. The renderer's
      // failure copy promises exactly that instead of claiming nothing was
      // saved, which would contradict the pet moving on a later tick. Rolling
      // the pointer back here would be the alternative, but it would discard a
      // deliberate pick over what is usually a transient link failure.
      const saved = setPetInstanceIn(machineStore, instanceId, { byUser: true });
      // A run that STARTS now: joining an in-flight tick could re-apply the
      // value that tick already read, from before this write landed.
      await reconcileMochiAfterCurrent();
      // REPORT WHERE THE PET ACTUALLY IS, not merely that reconcile did not
      // throw. Most ways a switch fails are silent, non-throwing returns:
      // reconcileMochi bails out entirely when the host's enabled-state probe
      // is unreadable, and resolveMochiTarget falls back to this computer when
      // the chosen instance is listed-but-down, no longer listed, unusable, or
      // has Mochi turned off. Returning ok:true on any of those closed Settings
      // over a pet that never moved.
      //
      // Compared against the shell's own record rather than a second predicate
      // over the same conditions — one source of truth cannot disagree with
      // itself. `mochiPetInstanceId` is SELF_INSTANCE exactly when the pet is on
      // this computer, so a 'self' pick compares equal without special-casing.
      //
      // Not covered: a host-disable teardown in the same pass that the pet was
      // already showing `saved` reports success although the windows are gone.
      // The next tick corrects it, and the reported value is still the truth
      // about the pointer.
      return { ok: mochiPetInstanceId === saved, petInstance: saved };
    } catch (err) {
      glog(`mochi instance: set failed — ${err && err.message}`);
      return { ok: false };
    }
  });

  /**
   * Core's instance list for THIS MACHINE's host gateway.
   *
   * The switcher used to fetch `/api/instances` same-origin, which meant that
   * once the pet was on a remote it listed the REMOTE's registry — a different
   * set of crews, or none at all if that gateway has the feature off, so the crew
   * the user wanted to return to could be missing from the list entirely. The
   * host owns the registry that the pointer's ids refer to, so the shell answers
   * from there.
   */
  ipcMain.handle("mochi-instances:list", async () => {
    try {
      const auth = await gatewayToken();
      if (!auth.value) return { known: false, state: "error", instances: [] };
      const listed = await fetchInstances(auth);
      return {
        known: !!listed.known,
        state: listed.state || (listed.known ? "ready" : "error"),
        instances: listed.instances || [],
      };
    } catch (err) {
      glog(`mochi instance: list failed — ${err && err.message}`);
      return { known: false, state: "error", instances: [] };
    }
  });

  // Through the shared serializer, NOT reconcileMochi directly: a tick can make
  // requests through the SSH tunnel when petInstance names a remote, and those are
  // slower than the 5s interval on a bad link. See reconcileMochiOnce.
  //
  // ADAPTIVE CADENCE. A self-rescheduling timeout replaces a flat setInterval so
  // the delay can grow while nothing can change. `reconcileMochiOnce()` resolves
  // to RECONCILE_IDLE only when a tick settled on the steady disabled state
  // (host off, no remote pet); every other outcome — enabled, a live remote pet,
  // or an unreadable probe — resolves to RECONCILE_ACTIVE. On idle the delay
  // doubles up to the ceiling; on active it snaps back to the base, so a
  // re-enable is picked up promptly and, at worst, one ceiling interval late.
  // A rejection is treated as "active": a thrown tick is a transient failure,
  // not a reason to slow down noticing recovery.
  let reconcileDelay = MOCHI_PET_RECONCILE_MS;
  let timer = null;
  const scheduleNextReconcile = () => {
    timer = setTimeout(runReconcileTick, reconcileDelay);
    // Never let this keep the process alive on its own; the app owns the loop's
    // lifetime and clears it on before-quit.
    if (timer && typeof timer.unref === "function") timer.unref();
  };
  function runReconcileTick() {
    reconcileMochiOnce()
      .then((outcome) => {
        reconcileDelay = nextReconcileDelay(reconcileDelay, outcome);
      })
      .catch((err) => {
        // Never let a transient gateway hiccup kill the watcher, and never let
        // it slow the loop down: a failure is retried at the base cadence.
        console.warn("Mochi pet reconcile failed:", err?.message || err);
        reconcileDelay = MOCHI_PET_RECONCILE_MS;
      })
      .finally(scheduleNextReconcile);
  }

  // A user action that re-runs reconcile out of band (App Store re-enable seen
  // via apply-now, or an instance switch) must also drop the loop back to the
  // base cadence, so the pet responds at once rather than on a backed-off clock.
  resetReconcileCadence = () => {
    reconcileDelay = MOCHI_PET_RECONCILE_MS;
    if (timer) {
      clearTimeout(timer);
      scheduleNextReconcile();
    }
  };

  runReconcileTick();
  app.on("before-quit", () => { if (timer) clearTimeout(timer); });
}

/** The desktop window host's gateway-choice and binding stores; see initMochi. */
let hostStores = {};
/** Whether the window host serves Mochi and has the user's choices. */
let handedToHost = false;

/** Copy the crew the pet shows and the user's rebinds into the window host's stores; false when a write failed. */
function handOffToHost() {
  try {
    const written = require("./hostHandOff").seedHostMachinePrefs({
      machineStore,
      gatewayStore: hostStores.gatewayStore,
      prefsStore: hostStores.prefsStore,
      defaults: require("./shortcuts").ACCELERATORS,
      log: glog,
    });
    if (written.length) glog(`mochi: handed ${written.join(", ")} to the desktop window host`);
    return true;
  } catch (error) {
    glog("mochi: host hand-off failed: " + (error && error.message));
    return false;
  }
}

/**
 * Start the pet watcher. `backendUrl`/`fetchGatewayAuth`/`glog` are the
 * shell's own: the local gateway origin, a resolver that tries every gateway
 * credential path the shell knows (local secret, SSH remote, then the main
 * window's own already-established session — see main.js's
 * resolveGatewayAuth and gateway-session-token.js) and answers
 * `{ value, viaCookie }`, and the gateway-launch logger. `hostStores` are the
 * desktop window host's gateway-choice and binding stores, seeded from Mochi's
 * own (hostHandOff.js) before main.js creates the host. `openedBehind` is a start that
 * nobody waits for (opened-behind.js).
 */
function initMochi(deps) {
  BACKEND_URL = deps.backendUrl;
  fetchGatewayAuth = deps.fetchGatewayAuth;
  glog = deps.glog;
  for (const line of pendingGlogs.splice(0)) glog(line);
  hostStores = deps.hostStores || {};
  openedBehind = deps.openedBehind === true;
  handOffToHost();
  try {
    require("./panelWindow").setMainWindowGetter(deps.getMainWindow);
  } catch {
    /* module shape changed */
  }
  startMochiWatcher();
}

/**
 * Tear down every Mochi window and global shortcut at app quit.
 *
 * The pet overlay goes first: it is a frameless, skipTaskbar, non-focusable
 * window, so a stray one keeps the app alive with nothing the user can click
 * to quit it. Shortcuts are dropped so no stale registration outlives the app.
 */
function shutdownMochi() {
  try { require("./petOverlays").closePetWindow(); } catch { /* never opened */ }
  try { require("./panelWindow").closePanelWindow(); } catch { /* never opened */ }
  try { require("./avatarWindow").closeAvatarWindow(); } catch { /* never opened */ }
  try { require("./settingsWindow").closeSettingsWindow(); } catch { /* never opened */ }
  try { require("./shortcuts").unregisterMochiShortcuts(); } catch { /* never registered */ }
}

/** The desktop app's pet content-protection setting (pet-content-protection.js). */
function setMochiContentProtection(on) {
  require("./petOverlays").setOverlayContentProtection(on);
}

module.exports = { initMochi, shutdownMochi, setMochiContentProtection };
