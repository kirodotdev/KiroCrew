/** Timing for the hub's embedded crew panes (InstancesViewport). */

// Refresh the embedded token once elapsed reaches this fraction of its TTL
// (mirrors the gateway's default 80% threshold). Proactive refresh reloads the
// out-of-view iframe with a fresh token well before the gateway's TTL cap.
export const REFRESH_AT_ELAPSED_FRAC = 0.8
// Don't re-mint the same instance more than once per this window — bounds the
// reactive (auth-expired) path so a persistently-rejecting remote can't spin
// a reconnect/reload storm.
export const REFRESH_MIN_INTERVAL_MS = 10_000
// If the ACTIVE pane's embedded SPA hasn't announced `mc-embedded-ready`
// within this long of its iframe (re)loading, treat the load as failed and
// surface the error panel (with the tab strip) instead of a silent black pane.
// Iframes report no load errors to the parent, and the backend can say
// "connected" while the browser-side load is dead (tunnel half-up, token
// rejected, remote gateway mid-restart) — this watchdog is the only signal.
// NOTE: this is deliberately LONGER than REFRESH_MIN_INTERVAL_MS, so the two
// cannot be compared to decide whether the watchdog can fire. The countdown is
// per LOAD, not per iframe src: the token is absent from the watchdog effect's
// deps below precisely so that a re-mint arriving inside the window cannot
// postpone it.
export const PANE_LOAD_TIMEOUT_MS = 15_000
// Gap between successive auto-warm iframe mounts on first load (see the
// auto-warm effect). Long enough for a tunnel's shell + entry bundle to land
// before the next pane starts pulling its own; short enough that four panes
// are all warm within the time the user spends reading the Local tab.
export const AUTO_WARM_STAGGER_MS = 1_500
// How many reactive re-mints one pane may ask for before the parent stops
// answering. The child posts `mc-auth-expired` on EVERY 403 it sees
// (api/client.ts hands recovery to the hub before it latches its own banner),
// so a pane whose session cannot be repaired by a fresh token asks forever —
// one SSH mint per REFRESH_MIN_INTERVAL_MS, for as long as the window stays
// open. Past this count the reactive path goes quiet and the pane is failed to
// the error panel, so the user gets Retry (which re-mints on demand) instead of
// an invisible mint storm.
//
// Only Retry resets the count. `mc-embedded-ready` deliberately does NOT:
// EmbeddedHostBridge posts it from a mount effect, BEFORE the pane's first
// authenticated request, so it proves the SPA mounted — not that the new token
// worked. A pane whose shell mounts fine and whose API then 403s posts it on
// every reload, so resetting there would clear the count once per re-mint and
// leave the very loop this cap exists to bound running unbounded.
export const MAX_REACTIVE_REMINTS = 3
