"use strict";

// Stopping the desktop agent's run from the shell itself, for when the panel
// cannot: its renderer died, it closed, it navigated away, or it is hung and
// cannot hear the tray's Stop. The same signed-in read of the state tells the
// shell whether the feature preview is on.
//
// A request is signed in with a token minted for this call (the same
// `mintLocalToken` the panel's own sign-in uses, which mints only for a gateway
// this app started and still runs) and sent as `?token=` to the gateway's own
// origin. A minted token is spent by its first use, so each such request mints its
// own. The read of the preview repeats for as long as the app runs, and each
// exchange writes to the gateway's files, so it keeps the session cookie the first
// one answered, in memory only, until the gateway refuses it or this app no longer
// runs the gateway (`signOut`). A stop goes out with that session when there is one:
// a mint on a new connection takes most of a second, since the gateway looks up
// which process is connected. Without a session, or refused, the stop mints as
// before; a stop with no answer is not sent again. The cookie goes only where a mint
// would send its secret: to the listener of the gateway this app started and still
// runs, asked before each request. The request has no `Origin`, as a minted one has
// none: the gateway takes that from this machine only, and every page of a browser
// sends one. Nothing here logs the token, the cookie or the URL that carries a token.
//
// Every request has a timeout, and nothing here rejects: an answer that cannot
// be read is the same "not known to be stopped" as a refusal, so a caller keeps
// Stop in reach until a later attempt says otherwise.

const STOP_PATH = "/api/computer-use/desktop-agent/stop";
/** A stop. It says when it was pressed (*at*), by this computer's clock: what was asked for since
 *  is not stopped. *fresh*: it is the press itself, sent at once, so all that is drawn goes, and it can
 *  be the person's second press, which ends the turn the hard way. One that goes out later can not,
 *  and what was drawn since stays. *lost*: the panel is gone and
 *  nobody pressed, so the run ends and what is drawn stays. *drawn*: the run is over, and only what was
 *  drawn until then goes. */
function stopPath({ at, fresh = false, lost = false, drawn = false }) {
  const query = new URLSearchParams();
  if (lost) query.set("lost", "1");
  if (drawn) query.set("drawn", "1");
  if (at) query.set("pressed", String(Math.round(at)));
  if (fresh) query.set("fresh", "1");
  return query.size ? `${STOP_PATH}?${query}` : STOP_PATH;
}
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

/** Whether a request of the person's waits for its turn, which it takes by itself. Pure. */
function requestWaits(body) {
  return Boolean(body) && typeof body === "object" && body.waiting > 0;
}

/**
 * @param {object} deps
 * @param {string} deps.backendUrl the gateway this app runs
 * @param {(url: string) => Promise<string>} deps.mintLocalToken "" on a miss or refusal
 * @param {(url: string) => boolean | Promise<boolean>} [deps.holdsListener] whether the
 *   gateway this app started runs and holds every listener that URL can reach now, what a
 *   mint makes sure of; without it no session is sent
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
  /** The session of the preview read, which a stop uses too, or "" while signed out. */
  let session = "";
  /** The last `State` read said that a routine is due soon. */
  let routineDue = false;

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

  /** What the gateway answered to the kept session: its `State`, or null for any failure.
   *  `refused` when it did not take the request at all, so it may be sent again signed in
   *  anew: no session, no proof whose listener it is, or a 401 or 403. Never rejects. */
  async function bySession(method, path) {
    try {
      // A listener lost since the sign-in may be another program's now: no cookie goes to it.
      if (session && !(await holdsListener(backendUrl))) session = "";
    } catch {
      session = "";
    }
    if (!session) return { state: null, refused: true };
    try {
      const response = await fetchFn(new URL(path, backendUrl).toString(), {
        method,
        headers: { Cookie: session },
        signal: AbortSignal.timeout(timeoutMs),
      });
      const refused = Boolean(response) && (response.status === 401 || response.status === 403);
      if (refused) session = "";
      if (!response || response.ok !== true) log(`desktop agent: ${method} ${path} answered ${response && response.status}`);
      return { state: response && response.ok === true ? await response.json() : null, refused };
    } catch (err) {
      log(`desktop agent: ${method} ${path} failed: ${err && err.name}`);
      return { state: null, refused: false };
    }
  }

  /** The `State` by the session, which this keeps, or null. Never rejects. */
  async function readState() {
    const { state, refused } = await bySession("GET", STATE_PATH);
    // Only a refusal signs in again now. A slow or failed answer keeps the session, and the
    // caller hears of it at once and reads again later.
    return refused ? call("GET", STATE_PATH, { keepSession: true }) : state;
  }

  /**
   * Whether the gateway says the Ask Kiro Crew feature preview is on; null when no
   * answer could be read. Never rejects.
   */
  async function previewOn() {
    const state = await readState();
    routineDue = state?.routine_due === true;
    return state === null ? null : typeof state === "object" && state.preview === true;
  }

  /**
   * Stop the run, and every request that waits. Resolves `true` once the run is known not to be
   * going and none waits: the stop answered so, or, when it failed, a
   * read of the state says so. `false` otherwise. Never rejects. *mayHaveEnded*: a
   * stop tried again later, which goes out only for a run that is known to be going. *lost*:
   * the panel is gone, and it is not the person who stops. *at*, *fresh*: as for `stopPath`.
   * Without a time it stops whatever goes on. *onHeard*: called once the gateway
   * answered the stop itself.
   */
  async function stop({ mayHaveEnded = false, lost = false, at = 0, fresh = false, onHeard = () => {} } = {}) {
    const over = (state) => runNotGoing(state) && !requestWaits(state);
    const path = stopPath({ at, fresh, lost });
    if (mayHaveEnded) {
      const state = await readState();
      if (over(state)) return true;
      // Unread or unknown: the chat may be in a newer turn, so nothing is stopped yet.
      if (!GOING.includes(state?.run?.state) && !requestWaits(state)) return false;
    }
    // One press is one stop: the gateway takes a second for the person's second press, which
    // ends the turn the hard way. So only a stop that was refused is sent again.
    const state = await post(path);
    if (state) onHeard();
    if (over(state)) return true;
    return over(await call("GET", STATE_PATH));
  }

  /** The `State` a stop answered, by the session, or signed in anew when that was refused. */
  async function post(path) {
    const sent = await bySession("POST", path);
    return sent.refused ? call("POST", path) : sent.state;
  }

  /** End what was drawn until a Stop pressed at *at* whose run has ended by itself. Resolves
   *  whether that is settled. A gateway that knows no such request would stop for it, so it gets
   *  none. Never rejects. */
  async function clearDrawn(at) {
    const state = await readState();
    if (!runNotGoing(state)) return false;
    return state.timed_stop !== true || Boolean(await post(stopPath({ at, drawn: true })));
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
    clearDrawn,
    previewOn,
    routineDue: () => routineDue,
    /** Forget the preview read's session: this app does not run that gateway now. */
    signOut() {
      session = "";
    },
  };
}

module.exports = { createRunStopper, runNotGoing, STOP_PATH, STATE_PATH, REQUEST_TIMEOUT_MS };
