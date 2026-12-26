"use strict";
//
// Pure, injectable post-handoff liveness monitor, extracted from main.js so it
// can be unit-tested without Electron (mirrors gateway-wait.js / gateway-stop.js).
//
// PROBLEM: waitForGateway runs exactly ONCE, at boot. After the dashboard loads,
// nothing re-checks the backend. The "Connected (live)" badge tracks the
// websocket, which stays TCP-connected even when the backend's asyncio loop is
// wedged — so a wedged gateway leaves the UI on an eternal spinner with a green
// badge and no recovery. (Observed: a blocking close() on the loop thread froze
// the backend for ~10h while the app sat connected-but-blank.)
//
// This monitor polls a real loop-turning endpoint (/api/live, built by the same
// probe factory as the boot poll) on an interval AFTER handoff. N consecutive
// failures mean the backend is alive-but-unresponsive — a distinct condition
// from "the process exited", which main.js already handles via the spawn 'exit'
// watcher. On the Nth failure it fires onUnresponsive ONCE so main.js can
// kill -9 + respawn + reconnect; if the backend answers again before the
// threshold trips it fires onRecovered and resets.
//
// The decision logic lives in a plain async tick() so tests can drive it with a
// stubbed probe and no timers; start()/stop() only wrap the interval.
//
// A suspend is not a failure. A probe that settles more than two intervals after
// it started was held up by the host, not the backend (a probe in flight when the
// host sleeps fails on wake); it is logged and not counted. The run it interrupts
// is kept, so a backend that was already failing still trips on its next failure.
//
// Slow is not wedged either. At the threshold a backend that let the probe time
// out is asked about through gatewayHasTime: while its own stall watchdog still
// gives it time, the monitor waits and asks again on the next failure, up to
// maxFailures. A refused connection or a 5xx is not silence and does not wait.

/**
 * @param {object} o
 * @param {() => Promise<unknown>} o.probe        resolve = backend answered,
 *                                                reject = unresponsive this probe
 * @param {() => void} o.onUnresponsive           fired once when failures reach the
 *                                                threshold (kick off recovery)
 * @param {() => void} [o.onRecovered]            fired when a probe succeeds after
 *                                                >=1 prior failure (transient blip)
 * @param {() => boolean} [o.isWindowAlive]       false => stop (window closed)
 * @param {number} [o.failureThreshold=6]         consecutive failures before firing
 * @param {() => Promise<boolean>} [o.gatewayHasTime]  asked at the threshold after a
 *                                                timeout; true => wait (slow, not stuck)
 * @param {number} [o.maxFailures=30]             failures at which it fires regardless
 * @param {number} [o.intervalMs=10000]           poll cadence
 * @param {() => number} [o.now=Date.now]         wall clock (counts a host
 *                                                suspend), injectable for tests
 * @param {(fn: Function, ms: number) => any} [o.setIntervalFn]
 * @param {(h: any) => void} [o.clearIntervalFn]
 * @param {(msg: string) => void} [o.log]
 * @returns {{start: () => void, stop: () => void, tick: () => Promise<void>,
 *            getState: () => {consecutiveFailures: number, fired: boolean, running: boolean}}}
 */
function createLivenessMonitor({
  probe,
  onUnresponsive,
  onRecovered = () => {},
  isWindowAlive = () => true,
  // About a minute at the 10s cadence: a busy startup can leave /api/live
  // unanswered for half a minute and still recover.
  failureThreshold = 6,
  gatewayHasTime = async () => false,
  // Five minutes at the 10s cadence. Counted in probes, so a host suspend adds
  // nothing.
  maxFailures = 30,
  intervalMs = 10_000,
  now = Date.now,
  setIntervalFn = setInterval,
  clearIntervalFn = clearInterval,
  log = () => {},
}) {
  let consecutiveFailures = 0;
  let fired = false; // onUnresponsive already fired for the current episode
  let inFlight = false; // a probe is still outstanding (don't overlap)
  let waitLogged = false; // this episode's wait for a slow backend is in the log
  let timer = null;
  // Bumped by stop(). A probe still outstanding when its monitor is stopped
  // settles into a newer generation and is dropped: a caller that stops the
  // monitor before stopping the gateway on purpose must not have that probe's
  // failure read as a wedge and recovered.
  let generation = 0;

  async function tick() {
    // Once we've fired, we pause until the caller stop()s us and starts a fresh
    // monitor after a successful reconnect — never fire recovery twice.
    if (fired) return;
    if (!isWindowAlive()) {
      stop();
      return;
    }
    if (inFlight) return; // previous probe slower than the interval; skip
    inFlight = true;
    const startedAt = now();
    const tickGeneration = generation;
    try {
      await probe();
      if (tickGeneration !== generation) return;
      if (consecutiveFailures > 0) {
        log(`backend responsive again after ${consecutiveFailures} failed probe(s)`);
        try { onRecovered(); } catch (e) { log(`onRecovered threw: ${e && e.message}`); }
      }
      consecutiveFailures = 0;
      waitLogged = false;
    } catch (error) {
      if (tickGeneration !== generation) return;
      // The probe is bounded below one interval, so one that settles more
      // than two intervals after it started was held up by the host, not the
      // backend: the host slept (or this process stalled) while it was in
      // flight, so its failure says nothing about the backend.
      const heldMs = now() - startedAt;
      if (heldMs > 2 * intervalMs) {
        log(`backend probe failed after ${Math.round(heldMs / 1000)}s across a suspend; not counted`);
        return;
      }
      consecutiveFailures += 1;
      log(`backend probe failed (${consecutiveFailures}/${failureThreshold})`);
      if (consecutiveFailures >= failureThreshold && !fired) {
        if (error && error.timedOut && consecutiveFailures < maxFailures) {
          const wait = await gatewayHasTime();
          if (tickGeneration !== generation) return;
          if (wait) {
            if (!waitLogged) log("backend slow but still working by its own stall watchdog — waiting");
            waitLogged = true;
            return;
          }
        }
        fired = true;
        log("backend unresponsive — triggering recovery");
        try { onUnresponsive(); } catch (e) { log(`onUnresponsive threw: ${e && e.message}`); }
      }
    } finally {
      // A restarted monitor owns inFlight now (start() reset it).
      if (tickGeneration === generation) inFlight = false;
    }
  }

  function start() {
    if (timer) return;
    consecutiveFailures = 0;
    waitLogged = false;
    fired = false;
    inFlight = false;
    timer = setIntervalFn(() => { void tick(); }, intervalMs);
    // Don't let the poll timer keep the process alive at quit time.
    if (timer && typeof timer.unref === "function") timer.unref();
  }

  function stop() {
    generation += 1;
    if (timer) {
      clearIntervalFn(timer);
      timer = null;
    }
  }

  function getState() {
    return { consecutiveFailures, fired, running: !!timer };
  }

  return { start, stop, tick, getState };
}

// How long ONE post-handoff probe waits for /api/live before it counts as a
// miss. This is deliberately NOT the 2s the boot poll uses. The boot poll runs
// every 500ms and a slow answer just means "poll again"; here a run of misses
// force-kills the gateway, so the budget has to tell a loop that is merely
// SLOW from one that is WEDGED. Observed on a Windows desktop under a full test
// run plus several subagents: the event loop logged 1-9s of lag from synchronous
// disk I/O, still answered every request, and was killed anyway because three
// 2s probes in a row timed out — 6 subagents orphaned for a loop that was never
// stuck. A wedged loop answers nothing at all, so 8s costs it only ~6s of extra
// detection. The in-process loop-stall watchdog's own exit (25s by default)
// ends a true wedge before the run of misses does, and reports it through the
// spawn 'exit' watcher rather than through this monitor. A slow loop it keeps
// alive for longer is kept here too (gatewayHasTime).
const LIVENESS_PROBE_TIMEOUT_MS = 8_000;

/**
 * Build the probe the post-handoff monitor polls with: one GET against the
 * loop-turning liveness endpoint, resolving on any non-5xx answer and rejecting
 * on a connection error, a 5xx, or `timeoutMs` of silence.
 *
 * Pure and injectable like the monitor itself: `httpMod` is whatever exposes
 * `get(url, options, callback)`, so tests can assert the option the request is
 * made with instead of racing a real socket.
 *
 * @param {object} o
 * @param {{get: Function}} o.httpMod
 * @param {string} o.url
 * @param {number} [o.timeoutMs=LIVENESS_PROBE_TIMEOUT_MS]
 * @returns {() => Promise<void>}
 */
function createBackendProbe({ httpMod, url, timeoutMs = LIVENESS_PROBE_TIMEOUT_MS }) {
  return () => new Promise((resolve, reject) => {
    const req = httpMod.get(url, { timeout: timeoutMs }, (res) => {
      res.resume();
      if (res.statusCode < 500) resolve();
      else reject(new Error(`status ${res.statusCode}`));
    });
    req.on("error", reject);
    req.on("timeout", () => { req.destroy(); reject(Object.assign(new Error(`no answer in ${timeoutMs}ms`), { timedOut: true })); });
  });
}

module.exports = { createLivenessMonitor, createBackendProbe, LIVENESS_PROBE_TIMEOUT_MS };
