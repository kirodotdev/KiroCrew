"use strict";

/** Store key of the version pair the caches belong to. */
const CACHE_VERSION_KEY = "lastCacheVersion";

// How long the boot waits for the clear once it starts. A healthy launch logged
// its clear within about 20 s of starting, so a healthy clear takes no longer
// than that; the bound is three times it.
const UPGRADE_CACHE_CLEAR_TIMEOUT_MS = 60_000;

// Hashed /assets are cached `immutable`, so a build that only changes a header
// (a CSP rule) keeps the old file and its old header. Clear the HTTP cache and
// service-worker storage once per app+gateway version pair. Run once the gateway
// answers; `probe` reads its /api/health. No answer: do nothing, check next launch.
async function clearCacheOnUpgrade({ session, store, appVersion, probe, log }) {
  const health = await probe();
  if (!health) return false;
  const version = appVersion + "+" + (health.version || "unknown");
  const previous = store.get(CACHE_VERSION_KEY, "");
  if (previous === version) return false;
  const pair = `${previous || "none"} -> ${version}`;
  // A session call can neither resolve nor reject (another process holding the
  // disk cache is one suspected cause), so the boot waits at most the bound.
  // Past it, a call that returns late starts no further call and records
  // nothing; its outcome is logged on its own line.
  let timedOut = false;
  let pending = "clearCache()";
  let timer;
  const bound = new Promise((resolve) => {
    timer = setTimeout(() => {
      timedOut = true;
      resolve(false);
      log(`upgrade cache: clear timed out after ${UPGRADE_CACHE_CLEAR_TIMEOUT_MS} ms waiting on ${pending} (${pair}); the next launch retries`);
    }, UPGRADE_CACHE_CLEAR_TIMEOUT_MS);
  });
  const clearing = (async () => {
    await session.clearCache();
    if (timedOut) return false;
    pending = "clearStorageData()";
    await session.clearStorageData({ storages: ["serviceworkers", "cachestorage"] });
    if (timedOut) return false;
    store.set(CACHE_VERSION_KEY, version);
    log(`upgrade cache: cleared (${pair})`);
    return true;
  })();
  try {
    const cleared = await Promise.race([clearing, bound]);
    if (timedOut) {
      const stalled = pending;
      // The boot has moved on, so a log that throws here has nowhere to go.
      clearing.then(
        () => log(`upgrade cache: ${stalled} returned after the timeout; nothing recorded`),
        (error) => log(`upgrade cache: ${stalled} failed after the timeout: ${error && error.message}`),
      ).catch(() => {});
    }
    return cleared;
  } catch (error) {
    // Never block boot on this; the pair stays unrecorded, so the next launch retries.
    log("upgrade cache: clear failed: " + (error && error.message));
    return false;
  } finally {
    clearTimeout(timer);
  }
}

module.exports = { CACHE_VERSION_KEY, clearCacheOnUpgrade, UPGRADE_CACHE_CLEAR_TIMEOUT_MS };
