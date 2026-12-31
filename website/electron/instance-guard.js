/**
 * instance-guard.js — cross-app gateway ownership guard.
 *
 * The nightly app ("KiroCrew Nightly.app") and the production app
 * ("KiroCrew.app", stable ⇄ insider via the update channel) are separate
 * INSTALLS sharing ONE bundle identifier (com.amazon.kiro.crew — Finder
 * separates installs by filename; Squirrel validates updates against the
 * host's designated requirement, which pins the id), ONE data home
 * (~/.kiro/crew), and ONE gateway port (5476). That makes the port a mutex:
 * only one KiroCrew-family gateway may run at a time. Electron's
 * requestSingleInstanceLock is keyed on userData (per productName), so it
 * cannot stop "KiroCrew Nightly" launching while "KiroCrew" runs — this
 * module covers that cross-app seam.
 *
 * Decision inputs: our own stamped version (identity family derives from it,
 * mirroring auto-update.js channelForVersion), the running gateway's
 * /api/health payload ({ok, app, version, edition}), and who LOCALLY owns the port's
 * LISTEN socket. Legacy gateways (health without identity fields) and
 * source-run dev gateways keep today's reuse behavior. The guard interposes
 * when two positively identified local installs belong to different families,
 * or warns when an older same-family gateway is positively tied to this app's
 * bundled backend. The local-owner input separates these from a REMOTE gateway
 * forwarded in over `ssh -L`, which the health payload cannot distinguish.
 *
 * Pure logic only — the Electron shell (main.js) owns the dialog, the
 * quit-by-name AppleScript (bundle id is shared, so targeting must be by
 * app NAME), the port-owner probe, and the port-free wait.
 */

const { channelForVersion, isNewerVersion } = require("./auto-update");

// The endpoint that carries the gateway's identity fields ({app, version}).
// MUST be /api/health -- /api/status's payload has NO `app` field, so probing
// it would classify every gateway as "unidentified" and silently disable the
// takeover path (caught in review).
const HEALTH_IDENTITY_PATH = "/api/health";

// The endpoint that distinguishes a SERVING gateway from one that is merely
// alive. /api/status and /api/health both keep answering 200 while the backend
// DRAINS after POST /api/shutdown, so a boot probe against either happily
// adopts a gateway that is seconds from exiting ("reusing existing gateway" →
// the gateway dies → the shell waits on a port nothing will ever answer
// again). /api/ready flips to 503 the moment shutdown_event is set, and its
// payload carries `shutting_down: true` for loopback callers.
const READY_PATH = "/api/ready";

/**
 * Classify a gateway's `GET /api/ready` answer for the boot-time
 * adopt-or-wait decision.
 *
 * Fail-open by design: only a POSITIVE shutting-down signal refuses adoption.
 * Everything ambiguous (legacy gateway without the endpoint, unparseable body,
 * transport error mapped to a null status) preserves the historical reuse
 * behavior, mirroring decideGatewayAction's every-ambiguity-reuses contract.
 *
 * @param {number|null|undefined} statusCode  HTTP status, or null/undefined
 *        when the probe itself failed (error/timeout)
 * @param {{ready?:boolean, shutting_down?:boolean}|null} payload
 *        parsed response JSON, or null when unparseable
 * @returns {"ready"|"shutting-down"|"starting"|"unknown"}
 *   "ready"         — 200: serving, safe to adopt.
 *   "shutting-down" — 503 with the shutdown marker: the gateway is draining
 *                     after /api/shutdown and will exit; adopting it strands
 *                     the shell on a dying port. Do NOT adopt.
 *   "starting"      — 503 without the marker: booting (session restore etc.);
 *                     adopting is fine, the splash already waits for ready.
 *   "unknown"       — anything else (404 legacy, proxy error, failed probe):
 *                     keep the historical adopt behavior.
 */
function classifyGatewayReadiness(statusCode, payload) {
  if (statusCode === 200) return "ready";
  if (statusCode === 503) {
    return payload && payload.shutting_down === true ? "shutting-down" : "starting";
  }
  return "unknown";
}

/**
 * `classifyGatewayReadiness` for the first dashboard load, which need not wait for
 * the whole start: once a page can sign in and list the saved chats, the 503
 * carries `page_ready: true`. Every other reader of the readiness still sees
 * that gateway as "starting".
 *
 * @param {number|null|undefined} statusCode
 * @param {{shutting_down?:boolean, page_ready?:boolean}|null} payload
 * @returns {"ready"|"page-ready"|"shutting-down"|"starting"|"unknown"}
 */
function classifyFirstLoadReadiness(statusCode, payload) {
  const readiness = classifyGatewayReadiness(statusCode, payload);
  return readiness === "starting" && payload?.page_ready === true ? "page-ready" : readiness;
}

// Identity families. stable + insider are ONE app (the production install)
// on two update lanes; nightly is a separate side-by-side install. Both
// share the bundle id, so the app NAME is the takeover-targeting handle.
const FAMILY_META = {
  // appName is the technical Finder/AppleScript target. displayName is the
  // product spelling shown in dialogs and status text.
  prod: { appName: "KiroCrew", displayName: "Kiro Crew" },
  nightly: { appName: "KiroCrew Nightly", displayName: "Kiro Crew Nightly" },
  // The LTS edition is a third side-by-side install (build-desktop.sh). Its
  // gateway runs the lts backend, so an LTS shell must never adopt an oss one.
  lts: { appName: "KiroCrew LTS", displayName: "Kiro Crew LTS" }, // brand-ok
};

/**
 * Map a stamped version and edition to its identity family.
 * @param {string} version
 * @param {string} [edition="oss"] the build edition: the shell's baked one, or
 *        a gateway's /api/health `edition` (absent on gateways older than the
 *        LTS edition, which are all oss)
 * @returns {"prod"|"nightly"|"lts"|null} null only for missing/unparseable versions
 */
function identityFamily(version, edition = "oss") {
  const ch = channelForVersion(version);
  if (ch === null) return null;
  if (edition === "lts") return "lts";
  if (ch === "nightly") return "nightly";
  if (ch === "insider" || ch === "stable") return "prod";
  return null;
}

/**
 * Decide what to do about a gateway already listening on our (shared) port.
 *
 * @param {string} ownVersion  app.getVersion() of this shell
 * @param {{ok?:boolean, app?:string, version?:string}|null} remoteHealth
 *        parsed /api/health JSON, or null when unreachable/unparseable
 * @param {object} [opts]
 * @param {"kirocrew"|"service"|"foreign"|"none"|"unknown"|"unidentified"} [opts.localOwner="unknown"]
 *        who LOCALLY owns the port's LISTEN socket (classifyPortOwner in
 *        gateway-stop.js). Defaults to "unknown" so a caller that forgets to
 *        pass it fails SAFE (reuse) rather than inheriting the old
 *        evict-on-payload-alone behavior.
 * @param {boolean} [opts.bundledGateway=false] the listener's executable was
 *        positively identified beneath this desktop install's backend-dist,
 *        or the listener is a plain local gateway proven to hold this data
 *        folder's gateway.lock.
 * @param {string} [opts.bundleVersion=""] the version this install's own
 *        folder is named for, when a packager names folders by a build number
 *        that differs from ownVersion. The stale check compares the gateway
 *        against it; the release family still comes from ownVersion.
 * @param {string} [opts.ownEdition="oss"] this shell's baked edition
 *        (edition.js readBakedEdition). The remote's comes from its health
 *        payload's `edition`.
 * @returns {{action:"reuse", reason:string} |
 *           {action:"warn-stale", oldVersion:string, reason:string} |
 *           {action:"takeover-prompt", otherFamily:"prod"|"nightly"|"lts", otherVersion:string,
 *            holder?:"service"}}
 */
function decideGatewayAction(ownVersion, remoteHealth, {
  localOwner = "unknown", bundledGateway = false, bundleVersion = "", ownEdition = "oss",
} = {}) {
  const own = identityFamily(ownVersion, ownEdition);
  // A shell we can't classify never evicts anyone.
  if (own === null) return { action: "reuse", reason: "unclassified-shell" };
  // Legacy (pre-identity health payload) or non-kirocrew responder on the
  // port: keep the historical reuse behavior. The guard turns on organically
  // once both sides carry the identity fields.
  if (!remoteHealth || remoteHealth.app !== "kirocrew" || !remoteHealth.version) {
    return { action: "reuse", reason: "unidentified-gateway" };
  }
  const remote = identityFamily(remoteHealth.version, remoteHealth.edition);
  if (remote === own) {
    // An app replacement can leave a detached gateway running the old bundle.
    // Warn only for that exact local bundled gateway, or one proven to hold
    // this data folder; never warn for a tunnel, a service of a separate
    // install, or a newer gateway on downgrade.
    if (bundledGateway && (localOwner === "kirocrew" || localOwner === "service")
        && isNewerVersion(bundleVersion || ownVersion, remoteHealth.version) === true) {
      return { action: "warn-stale", oldVersion: remoteHealth.version, reason: "same-family" };
    }
    return { action: "reuse", reason: "same-family" };
  }
  if (remote === null) return { action: "reuse", reason: "dev-gateway" };
  // Cross-family: the payload says "a rival KiroCrew owns the port". That is
  // necessary but NOT sufficient to evict, because the payload is identical
  // whether the responder is a local install or a REMOTE gateway forwarded
  // here by `ssh -L <port>:localhost:<port>`. Only a positively identified
  // local KiroCrew LISTEN owner authorises the eviction; a tunnel ("foreign",
  // owner is `ssh`), an unseen socket ("none"), or a failed probe ("unknown")
  // all reuse instead. Evicting a tunnel is doubly wrong: the AppleScript quit
  // targets a local app that is not running, and killing the port would tear
  // down the user's forward. This mirrors chooseRecoveryStrategy in
  // gateway-recovery.js, which already refuses to kill a gateway we did not
  // spawn — the boot path simply never got the same rule.
  // The other edition's background service is local and named by the probe,
  // but its backend is not this app's: an LTS shell on an oss gateway skips the
  // LTS gate. Prompt the user to stop it (holder "service"). Never adopt it and
  // never terminate it: quitting an app does not stop a service.
  if (localOwner === "service" && (own === "lts" || remote === "lts")) {
    return {
      action: "takeover-prompt", otherFamily: remote, otherVersion: remoteHealth.version, holder: "service",
    };
  }
  if (localOwner !== "kirocrew") {
    return { action: "reuse", reason: `non-local-holder:${localOwner}` };
  }
  return { action: "takeover-prompt", otherFamily: remote, otherVersion: remoteHealth.version };
}

module.exports = {
  identityFamily,
  decideGatewayAction,
  classifyGatewayReadiness,
  classifyFirstLoadReadiness,
  FAMILY_META,
  HEALTH_IDENTITY_PATH,
  READY_PATH,
};
