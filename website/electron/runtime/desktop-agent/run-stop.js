"use strict";

// Stopping the desktop agent's run from the shell itself, for when the panel
// cannot: its renderer died, it closed, it navigated away, or it is hung and
// cannot hear the tray's Stop. The same signed-in read of the state tells the
// shell whether the feature preview is on.
//
// Each request is signed in with a token minted for this call (the same
// `mintLocalToken` the panel's own sign-in uses, which mints only for a gateway
// this app started and still runs) and sent as `?token=` to the gateway's own
// origin. A minted token is spent by its first use, so every request mints its
// own, except the read of the preview: it repeats for as long as the app runs, and
// each exchange writes to the gateway's files, so it keeps the session cookie the
// first one answered, in memory only, until the gateway refuses it or this app no
// longer runs the gateway (`signOut`). Nothing here logs the token, the cookie or
// the URL that carries a token.
//
// Every request has a timeout, and nothing here rejects: an answer that cannot
// be read is the same "not known to be stopped" as a refusal, so a caller keeps
// Stop in reach until a later attempt says otherwise.

const STOP_PATH = "/api/computer-use/desktop-agent/stop";
const STATE_PATH = "/api/computer-use/desktop-agent";
/** How long one request may take: a wedged gateway must not hold a stop open. */
const REQUEST_TIMEOUT_MS = 5_000;
/**
 * The run states that mean nothing is going. Any other answer, an unknown
 * state included, counts as still going, so Stop stays.
 */
const NOT_GOING = Object.freeze(["idle", "stopped"]);

/** The session cookie a token exchange set, as a `Cookie` header, or "". The refresh
 *  cookie, whose path is not the whole site, and a cleared cookie are not it. */
function sessionCookie(response) {
  const set = response.headers?.getSetCookie?.() ?? [];
  return set
    .map((line) => line.split(";").map((part) => part.trim()))
    .filter(([pair, ...attributes]) => attributes.includes("Path=/") && !attributes.includes("Max-Age=0") && !pair.endsWith("=") && !pair.endsWith('=""'))
    .map(([pair]) => pair)
    .join("; ");
}

/** The run states a stop tried again later may still stop. */
const GOING = Object.freeze(["running", "paused"]);

/** Whether `body` is a `State` whose run is known not to be going. A stopped one with
 *  `helpers` is still being ended: the gateway takes no request until it has. Pure. */
function runNotGoing(body) {
  const run = body && typeof body === "object" ? body.run : null;
  return Boolean(run) && typeof run === "object" && NOT_GOING.includes(run.state) && run.helpers !== true;
}

/**
 * @param {object} deps
 * @param {string} deps.backendUrl the gateway this app runs
 * @param {(url: string) => Promise<string>} deps.mintLocalToken "" on a miss or refusal
 * @param {(url: string) => boolean} [deps.holdsListener] whether this app's gateway holds
 *   every listener that URL can reach, the check a mint makes; without it no session is kept
 * @param {(url: string, init: object) => Promise<{ ok: boolean, json: () => Promise<unknown> }>} [deps.fetchFn]
 * @param {number} [deps.timeoutMs]
 * @param {(line: string) => void} [deps.log]
 */
function createRunStopper({
  backendUrl,
  mintLocalToken,
  holdsListener = () => false,
  fetchFn = (url, init) => fetch(url, init),
  timeoutMs = REQUEST_TIMEOUT_MS,
  log = () => {},
}) {
  /** The preview read's session, a `Cookie` header, or "" while signed out. */
  let session = "";

  /** The `State` a signed-in request answered, or null for any failure. Never rejects. */
  async function call(method, path, { keepSession = false } = {}) {
    let token = "";
    try {
      token = (await mintLocalToken(backendUrl)) || "";
    } catch (err) {
      log(`desktop agent: stop sign-in failed: ${err && err.message}`);
    }
    if (!token) {
      log(`desktop agent: no sign-in token for ${method} ${path}`);
      return null;
    }
    let url;
    try {
      url = new URL(path, backendUrl);
      url.searchParams.set("token", token);
    } catch {
      return null;
    }
    try {
      const response = await fetchFn(url.toString(), { method, signal: AbortSignal.timeout(timeoutMs) });
      if (!response || response.ok !== true) {
        log(`desktop agent: ${method} ${path} answered ${response && response.status}`);
        return null;
      }
      if (keepSession) session = sessionCookie(response);
      return await response.json();
    } catch (err) {
      log(`desktop agent: ${method} ${path} failed: ${err && err.name}`);
      return null;
    }
  }

  /** The `State` by the kept session, or null when it cannot be read; a refusal ends the session. */
  async function readBySession() {
    try {
      const response = await fetchFn(new URL(STATE_PATH, backendUrl).toString(), {
        method: "GET",
        headers: { Cookie: session },
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (response && (response.status === 401 || response.status === 403)) session = "";
      return response && response.ok === true ? await response.json() : null;
    } catch {
      return null;
    }
  }

  /**
   * Whether the gateway says the Ask Kiro Crew feature preview is on; null when no
   * answer could be read. Never rejects.
   */
  async function previewOn() {
    // A listener lost since the sign-in may be another program's now: no cookie goes to it.
    if (session && !holdsListener(backendUrl)) session = "";
    let state = session ? await readBySession() : null;
    // Only a refusal signs in again now. A slow or failed answer keeps the session, and the
    // caller hears of it at once and reads again later.
    if (session === "") state = await call("GET", STATE_PATH, { keepSession: true });
    return state === null ? null : typeof state === "object" && state.preview === true;
  }

  /**
   * Stop the run. Resolves `true` once the run is known not to be going: the
   * stop answered with a run that is not going, or, when the stop failed, a
   * read of the state says so. `false` otherwise. Never rejects. *mayHaveEnded*: a
   * stop tried again later, which goes out only for a run that is known to be going.
   */
  async function stop({ mayHaveEnded = false } = {}) {
    if (mayHaveEnded) {
      const state = await call("GET", STATE_PATH);
      if (runNotGoing(state)) return true;
      // Unread or unknown: the chat may be in a newer turn, so nothing is stopped yet.
      if (!GOING.includes(state?.run?.state)) return false;
    }
    if (runNotGoing(await call("POST", STOP_PATH))) return true;
    return runNotGoing(await call("GET", STATE_PATH));
  }

  /** Whether the gateway says that the open *openId* may show now: the run that asked is
   *  going, and the session is the same one and listed. No answer is no. Never rejects. */
  async function mayOpen(openId) {
    if (typeof openId !== "string" || !openId) return false;
    const body = await call("GET", `${STATE_PATH}?open=${encodeURIComponent(openId)}`);
    return Boolean(body && body.open === true);
  }

  return {
    mayOpen,
    stop,
    previewOn,
    /** Forget the preview read's session: this app does not run that gateway now. */
    signOut() {
      session = "";
    },
  };
}

module.exports = { createRunStopper, runNotGoing, STOP_PATH, STATE_PATH, REQUEST_TIMEOUT_MS };
