"use strict";

// The heading of the page the gateway serves when it cannot read the
// dashboard's files. Mirrors DASHBOARD_HTML_NOT_FOUND_MARKER in the backend's
// dashboard/urls.py; keep the two in sync (a test reads that file).
const FALLBACK_PAGE_MARKER = "Dashboard HTML not found";

// How long to wait before asking a busy gateway again; the last delay repeats
// for as long as the window stays on the fallback page.
const FALLBACK_IDLE_BACKOFF_MS = Object.freeze([15_000, 30_000, 60_000, 120_000]);

const IDLE_ASK_PATH = "/api/restart/when-idle";
const IDLE_ASK_TIMEOUT_MS = 10_000;
// The committing ask drains in-flight work first (_UPDATE_DRAIN_TIMEOUT_SECS,
// 30 s, in the backend's update_schedule.py), so it waits longer than that.
const COMMIT_TIMEOUT_MS = 45_000;
// A page that cannot answer a one-line read in this time is not read as the
// fallback page.
const PAGE_READ_TIMEOUT_MS = 5_000;

const READ_HEADING = "(() => { const h = document.querySelector('h1'); return h ? h.textContent : ''; })()";

/**
 * Restart the gateway this app spawned when the main window is stuck on the
 * gateway's fallback page ("Dashboard HTML not found"), once nothing is running.
 *
 * An update can prune the files of the running install. The gateway keeps
 * serving and shows its "update ready, restart to use it" notice in the
 * dashboard, but a window that loads after the prune gets the fallback page
 * instead, which cannot show that notice and offers no way out. This is the one
 * case where the shell restarts a gateway nobody asked to restart, and only when
 * all three hold:
 *
 *  1. the main window shows the fallback page (a window still running the real
 *     dashboard is left alone: the person may be using it);
 *  2. this app spawned the gateway and it still runs (an adopted, service,
 *     remote or tunnelled gateway is never asked, since the committing ask
 *     below pauses the gateway it reaches);
 *  3. the gateway says nothing is running: the same two-step check
 *     `kirocrew restart --when-idle` makes (a read, then `commit`, which pauses
 *     and fences new turns), never forced. A busy, failed or unreadable answer
 *     waits and asks again; a running turn is never cut.
 *
 * The restart itself is the Settings restart (`createUserRestart`), so the
 * person sees its splash and lands back on the dashboard. The `commit` is asked
 * by that restart once its splash is up, right before the stop; a refusal
 * withdraws the restart and reconnects the window. One automatic restart
 * per incident: when the fallback page is back after it (the files are missing
 * for another reason), the page stays, and a load of the real dashboard ends
 * the incident.
 */
function createFallbackPageRestart({
  backendUrl,
  mainWindow,
  getGatewayOwnership,
  getGatewayProcess,
  quitting,
  isInstallingUpdate,
  canRestartGateway,
  restartGateway,
  getSecret,
  fetchFn = globalThis.fetch,
  sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); }),
  log = () => {},
  backoffMs = FALLBACK_IDLE_BACKOFF_MS,
  askTimeoutMs = IDLE_ASK_TIMEOUT_MS,
  commitTimeoutMs = COMMIT_TIMEOUT_MS,
  pageReadTimeoutMs = PAGE_READ_TIMEOUT_MS,
}) {
  const watched = new WeakSet();
  let busy = false;
  let withdrawn = 0;
  let restartedThisIncident = false;

  function eligible(window) {
    if (quitting() || isInstallingUpdate()) return false;
    if (!window || window.isDestroyed() || window !== mainWindow()) return false;
    if (getGatewayOwnership() !== "spawned") return false;
    const child = getGatewayProcess();
    return !!child && child.exitCode === null;
  }

  // "fallback", "dashboard" (a page of the gateway that is not the fallback),
  // or "other" (the splash, another origin, or a page that did not answer).
  async function readPage(window) {
    const contents = window && !window.isDestroyed() ? window.webContents : null;
    if (!contents || (typeof contents.isDestroyed === "function" && contents.isDestroyed())) return "other";
    let origin = "";
    try { origin = new URL(contents.getURL()).origin; } catch { return "other"; }
    if (origin !== backendUrl) return "other";
    let timer = null;
    try {
      const heading = await Promise.race([
        contents.executeJavaScript(READ_HEADING),
        new Promise((resolve) => { timer = setTimeout(() => resolve(null), pageReadTimeoutMs); }),
      ]);
      if (typeof heading !== "string") return "other";
      return heading.trim() === FALLBACK_PAGE_MARKER ? "fallback" : "dashboard";
    } catch {
      return "other";
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  // POST the idle check; `{answer}` on a 200 with a JSON body, else `{why}`.
  async function post(body, timeoutMs = askTimeoutMs) {
    const secret = getSecret();
    if (!secret) return { why: "no local secret for this gateway" };
    try {
      const res = await fetchFn(`${backendUrl}${IDLE_ASK_PATH}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Internal-Secret": secret },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(timeoutMs),
      });
      if (!res || res.status !== 200) return { why: `status ${res && res.status}` };
      const answer = await res.json();
      return answer && typeof answer === "object" ? { answer } : { why: "unreadable answer" };
    } catch (error) {
      return { why: `ask failed: ${error && error.message}` };
    }
  }

  async function ask(body) {
    const { answer, why } = await post(body);
    if (!answer) return { idle: false, why };
    // A worktree removal or a cutover in progress is work a stop would cut.
    if (answer.idle === true && !answer.held_off) return { idle: true, why: "" };
    return { idle: false, why: `busy: turns ${answer.turns}, background ${answer.background}` };
  }

  async function release() {
    const { why } = await post({ release: true });
    if (why) log(`fallback page: could not release the restart hold: ${why}`);
  }

  function splashShown(window) {
    try {
      return new URL(window.webContents.getURL()).origin !== backendUrl;
    } catch {
      return false;
    }
  }

  const delayFor = (attempt) => backoffMs[Math.min(attempt, backoffMs.length - 1)];

  // Asked by the restart once its splash is up, right before the stop: the
  // committing ask pauses and fences new turns, so nothing starts between this
  // answer and the stop. Anything but a clean idle withdraws the restart.
  async function commitForStop(window) {
    // What must still hold when the stop runs: the window shows the restart
    // splash (a page of the gateway here means something navigated over it),
    // and the gateway is the same child this app spawned. Read before the
    // commit and again, with no await, once its reply is in.
    const child = getGatewayProcess();
    const stillWanted = () => eligible(window) && getGatewayProcess() === child && splashShown(window);
    if (!stillWanted()) return withdraw("the window left the restart splash or the gateway changed");
    const { answer, why } = await post({ commit: true }, commitTimeoutMs);
    // A claimed cron run (one waiting out its jitter included) is work the stop
    // would cancel with nothing to rerun it, and an older gateway's `idle` does
    // not count it: only `cron_claims` does. This stop asks nobody, so only a
    // count of 0 proves there is none (as `provenCronFree` rules); an answer
    // without the count proves nothing.
    const cronClaims = answer && Number.isInteger(answer.cron_claims) ? answer.cron_claims : null;
    if (answer && answer.idle === true && !answer.held_off && cronClaims === 0 && stillWanted()) {
      restartedThisIncident = true;
      withdrawn = 0;
      return true;
    }
    // Every commit that ends without a stop is released: one that timed out
    // here may still be granted, and one with held-off work took the hold.
    // The gateway releases only a hold this endpoint armed.
    await release();
    if (cronClaims > 0) return withdraw(`busy: ${cronClaims} cron run(s) claimed or firing`);
    if (answer && answer.idle === true && !answer.held_off && cronClaims === null) {
      return withdraw("the gateway's idle answer does not count cron runs");
    }
    return withdraw(why || (answer && answer.idle === true ? "held-off work or the window changed" : "busy"));
  }

  function withdraw(why) {
    withdrawn += 1;
    log(`fallback page: withdrew the restart before the stop (${why})`);
    return false;
  }

  async function waitAndRestart(window) {
    // A withdrawn restart reconnects the window here; wait before the next try.
    let attempt = withdrawn;
    if (attempt > 0) await sleep(delayFor(attempt - 1));
    for (; ; attempt += 1) {
      if (!eligible(window) || (await readPage(window)) !== "fallback") return;
      const read = await ask({});
      if (read.idle) {
        if (!eligible(window) || (await readPage(window)) !== "fallback") return;
        // No await between that read and the restart: the page is still the
        // fallback page when the restart paints its splash over it.
        if (canRestartGateway(window)
          && restartGateway(window, {
            source: "the fallback page", quiet: true, beforeStop: () => commitForStop(window),
          }) === "restarting") {
          return;
        }
        log("fallback page: the gateway is idle but cannot be restarted from here now");
        return;
      }
      const delay = delayFor(attempt);
      log(`fallback page: not restarting the gateway yet (${read.why}); asking again in ${delay}ms`);
      await sleep(delay);
    }
  }

  /** Look at what the main window shows now, and start the wait when it is the fallback page. */
  async function check(window) {
    // One look or wait at a time: a page load and a reconnect can both ask.
    if (busy || !eligible(window)) return;
    busy = true;
    try {
      const page = await readPage(window);
      if (page === "dashboard") {
        restartedThisIncident = false;
        withdrawn = 0;
      }
      if (page !== "fallback") return;
      if (restartedThisIncident) {
        log("fallback page: still shown after an automatic restart; leaving it (one restart per incident)");
        return;
      }
      log("fallback page: the main window shows it on a gateway this app runs; restarting once nothing is running");
      await waitAndRestart(window);
    } catch (error) {
      log(`fallback page: wait failed: ${error && error.message}`);
    } finally {
      busy = false;
    }
  }

  /** Check `window` now and after every later page load in it. */
  function watch(window) {
    const contents = window && !window.isDestroyed() ? window.webContents : null;
    if (contents && !watched.has(contents) && typeof contents.on === "function") {
      watched.add(contents);
      contents.on("did-finish-load", () => { void check(window); });
    }
    void check(window);
  }

  return { check, watch };
}

module.exports = { FALLBACK_IDLE_BACKOFF_MS, FALLBACK_PAGE_MARKER, createFallbackPageRestart };
