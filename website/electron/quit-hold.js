"use strict";

/**
 * Hold the app's quit until the gateway's graceful stop has settled.
 *
 * Electron ends a quit as soon as every `before-quit` listener has returned. On
 * Windows the gateway is a non-detached child, so it sits in the app's
 * kill-on-close job object: when the main process exits, Windows terminates the
 * gateway in the middle of its own shutdown, its cleanup hooks never run, and
 * the children it started (app backends, ssh forwarders) are left running.
 *
 * So the first quit is prevented, `teardown` runs and starts the stop, and the
 * quit is asked for again once the stop settles. Every quit before that is
 * prevented too, except the quits that must not wait (`isUnheldQuit`): the
 * installer's own quit for an update, because the update lanes stop the gateway
 * themselves before they hand off and holding it would hold the install, and the
 * OS ending the session, because preventing it can cancel the shutdown. Their
 * teardown still runs. `stopGatewayGracefully` bounds itself; `capMs` only keeps
 * a stop that never settles from keeping the app open. It is 60 s because a stop
 * can take 15 s until it escalates and 3 s more until its own safety net, then
 * reads the processes that are left one by one, up to 2 s each, and gives them
 * 10 s more (gateway-stop.js).
 *
 * @param {object} opts
 * @param {{ quit: () => void }} opts.app
 * @param {() => (Promise<void>|void)} opts.teardown the quit's own teardown; returns the stop
 * @param {() => boolean} [opts.isUnheldQuit] whether the installer or the OS is quitting the app
 * @param {number} [opts.capMs]
 * @param {(message: string) => void} [opts.log]
 * @returns {(event: { preventDefault: () => void }) => void} the `before-quit` listener
 */
function createQuitHold({
  app,
  teardown,
  isUnheldQuit = () => false,
  capMs = 60000,
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
  log = () => {},
}) {
  let stopping = null;
  let settled = false;
  return function onBeforeQuit(event) {
    if (settled) return;
    if (!isUnheldQuit()) event.preventDefault();
    if (stopping) return;
    let stop;
    try {
      stop = teardown();
    } catch (error) {
      log("quit: teardown failed — " + (error && error.message));
    }
    let timer = null;
    const cap = new Promise((resolve) => {
      timer = setTimeoutFn(() => {
        log(`quit: gateway stop still pending after ${capMs}ms — quitting anyway`);
        resolve();
      }, capMs);
    });
    stopping = Promise.race([Promise.resolve(stop).catch(() => {}), cap]).then(() => {
      clearTimeoutFn(timer);
      settled = true;
      // A stop that is already settled gets here in the prevented event's own
      // microtasks. Quitting inside it is cancelled with it, and on macOS the app
      // then lingers windowless.
      setImmediate(() => app.quit());
    });
  };
}

module.exports = { createQuitHold };
