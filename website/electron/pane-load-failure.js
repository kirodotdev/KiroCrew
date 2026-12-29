"use strict";

/**
 * Tell the dashboard when one of its remote-crew panes fails to load a document.
 *
 * A pane is a cross-origin iframe, and an iframe reports no load error to its
 * parent: a refused or unreachable document only shows Chromium's error page in
 * the frame. The dashboard learns a pane is live from the pane's own
 * `mc-embedded-ready`, and that never comes from an error page. So a pane that
 * was live and then reloads itself into a failure (its gateway restarted onto a
 * new build, the tunnel dropped) stays marked live, with no error panel and no
 * Retry. Only the main process sees the failure, so it relays it.
 *
 * Only a pane itself counts: a frame inside a pane (a sandboxed document) can
 * fail while the pane stays live. `ERR_ABORTED` is a load stopped by the next
 * one, not a failure. The message carries the failed URL; the page maps its
 * origin to a pane.
 */

const PANE_LOAD_FAILED_CHANNEL = "pane:load-failed";
const ERR_ABORTED = -3;

function relayPaneLoadFailures(contents) {
  contents.on("did-fail-load", (_event, errorCode, _description, url, isMainFrame, processId, routingId) => {
    if (isMainFrame || errorCode === ERR_ABORTED) return;
    const pane = contents.mainFrame.frames.some((f) => f.processId === processId && f.routingId === routingId);
    if (pane) contents.send(PANE_LOAD_FAILED_CHANNEL, String(url || ""));
  });
}

module.exports = { PANE_LOAD_FAILED_CHANNEL, relayPaneLoadFailures };
