"use strict";

// Stopping the desktop agent's run from the shell itself, for when the panel
// cannot: its renderer died, it closed, it navigated away, or it is hung and
// cannot hear the tray's Stop.
//
// Each request is signed in with a token minted for this call (the same
// `mintLocalToken` the panel's own sign-in uses, which mints only for a gateway
// this app started and still runs) and sent as `?token=` to the gateway's own
// origin. A minted token is spent by its first use, so every request mints its
// own. Nothing here logs the token or the URL that carries it.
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

/** Whether `body` is a `State` whose run is known not to be going. Pure. */
function runNotGoing(body) {
  const run = body && typeof body === "object" ? body.run : null;
  return Boolean(run) && typeof run === "object" && NOT_GOING.includes(run.state);
}

/**
 * @param {object} deps
 * @param {string} deps.backendUrl the gateway this app runs
 * @param {(url: string) => Promise<string>} deps.mintLocalToken "" on a miss or refusal
 * @param {(url: string, init: object) => Promise<{ ok: boolean, json: () => Promise<unknown> }>} [deps.fetchFn]
 * @param {number} [deps.timeoutMs]
 * @param {(line: string) => void} [deps.log]
 */
function createRunStopper({
  backendUrl,
  mintLocalToken,
  fetchFn = (url, init) => fetch(url, init),
  timeoutMs = REQUEST_TIMEOUT_MS,
  log = () => {},
}) {
  /** The `State` a signed-in request answered, or null for any failure. Never rejects. */
  async function call(method, path) {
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
      return await response.json();
    } catch (err) {
      log(`desktop agent: ${method} ${path} failed: ${err && err.name}`);
      return null;
    }
  }

  /**
   * Stop the run. Resolves `true` once the run is known not to be going: the
   * stop answered with a run that is not going, or, when the stop failed, a
   * read of the state says so. `false` otherwise. Never rejects.
   */
  async function stop() {
    if (runNotGoing(await call("POST", STOP_PATH))) return true;
    return runNotGoing(await call("GET", STATE_PATH));
  }

  return { stop };
}

module.exports = { createRunStopper, runNotGoing, STOP_PATH, STATE_PATH, REQUEST_TIMEOUT_MS };
