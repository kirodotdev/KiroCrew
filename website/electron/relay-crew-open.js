"use strict";

/**
 * Open a remote Crew reached through the Kiro relay, from the dashboard's
 * `relayCrewAPI.open(endpointId)`.
 *
 * Wires three parts together: the gateway token client (relay-crew-client.js),
 * the Crew window (relay-crew-window.js) and token renewal
 * (relay-crew-renewal.js). The first token is minted before any window exists,
 * so a refused Crew opens nothing. One window per Crew: opening an open Crew
 * focuses it, and a double click mints once.
 *
 * Answers `{ ok: true }` or `{ ok: false, error: <code> }`, never a token, a
 * Crew URL or an expiry. Log lines name the endpoint and the outcome only.
 *
 * Sign out and Switch account in this dashboard call `closeAll` through the
 * preload, so every renewal stops and every relay Crew window closes at once.
 * A sign-out anywhere else (kiro-cli, another window, a vault change) is caught
 * at the next renewal: when any renewal stops on SIGNED_OUT (the gateway reads
 * the Kiro sign-in on every mint), everything closes the same way.
 *
 * An account switch is caught by any page: each one keeps the gateway's
 * non-secret sign-in marker from its first grant and sends it on every
 * renewal. The gateway refuses SIGN_IN_CHANGED when the vault now holds
 * another account, and every relay Crew opened under that marker closes then.
 * One already opened under the new account stays: an old window's automatic
 * check finds the switch late, and must not close what the person just opened.
 *
 * A window stops waiting for its Crew, and shows a notice in place of the
 * Crew's page, when renewal stops on a code with a notice (NOTICE_FOR_CODE in
 * relay-crew-notice.js: the Crew offline, access not granted or denied, remote
 * access off for the account, the relay refusing the page twice), or when the
 * window reports the Crew unreachable (its retries ran out). The
 * renewal is stopped either way. Check again is one fresh attempt through
 * `restart`; a refusal puts the notice back. The unavailable notice also
 * runs Check again by itself (AUTO_CHECK_S), so a host that was only
 * restarting comes back with no click; the other notices wait for the person.
 * Access refusals are noticed at the next renewal, up to 240 s after the change.
 */

// The relay's endpoint ID grammar has one definition, in the window module.
const { isEndpointId } = require("./relay-crew-window");
const { NOTICE, NOTICE_FOR_CODE, noticeText } = require("./relay-crew-notice");
const { REFUSED_STATUSES } = require("./relay-crew-renewal");

// Client codes that renewal must read differently from the open call: the
// feature turned off stops renewal, and a gateway that can't be reached (or
// refused this shell's secret, which rotates per gateway start) backs off.
const RENEWAL_CODE = Object.freeze({ RELAY_VIEWER_OFF: "NOT_SET_UP", UNAVAILABLE: "UNREACHABLE" });

// The wait before each automatic Check again while the unavailable notice is
// up, unless a throttled mint asked for a longer one.
const AUTO_CHECK_S = 30;

// Main to the opening dashboard: `{ endpointId, type: "chord", index }`,
// `{ endpointId, type: "theme", dark }` (dark: true, false or null),
// `{ endpointId, type: "header", header }` (header: true or false, whether the pane's page
// drew its own header), `{ endpointId, type: "loaded" }` or `{ endpointId, type: "closed" }`.
// preload.js's `onPaneEvent` listens.
const PANE_EVENT = "relay-crew:pane-event";

// `openPane` puts the Crew in the main window instead of a window of its own
// (the pane in relay-crew-window.js); `open` uses it only when handed a
// pane. Its handle has the window's shape, so everything below serves both.
function createRelayCrewOpener({
  requestToken, openWindow, openPane, createRenewal, createTokenHolder, partitionCleared, log,
  timers = { setTimeout, clearTimeout },
}) {
  // endpointId -> { win, link, holder, renewal, crew, dashboard, hidden } for each open
  // window or pane; `dashboard` is set for a pane only.
  const windows = new Map();
  const opening = new Map();
  const say = (endpointId, outcome) => {
    try { if (log) log(`relay crew ${endpointId}: open -> ${outcome}`); } catch { /* never load-bearing */ }
  };

  // A renewal on `holder` and its first mint. Answers the renewal, or the code
  // the dashboard sees for a refused first mint and its `retryAfter` (seconds).
  async function startRenewal(endpointId, holder, crew) {
    let firstCode = null;
    let retryAfter = null;
    const at = epoch;
    const mint = async () => {
      // This window's own sign-in marker, from its first grant. The gateway
      // refuses SIGN_IN_CHANGED when the vault now holds another account. No
      // marker is shared between windows.
      const answer = await requestToken(endpointId, crew.signInMarker || null);
      if (answer && answer.ok) {
        crew.crewUrl = answer.crewUrl;
        crew.relayDomain = answer.relayDomain;
        crew.name = answer.name;
        if (!crew.signInMarker && answer.signInMarker) crew.signInMarker = answer.signInMarker;
        return answer.grant;
      }
      const code = (answer && answer.code) || "UNAVAILABLE";
      if (firstCode === null) firstCode = code;
      retryAfter = answer ? answer.retryAfter : null;
      return { code: RENEWAL_CODE[code] || code, retryAfter };
    };
    const onOutcome = (o) => {
      if (!o || o.stopped !== true) return;
      if (o.code === "SIGNED_OUT") closeAll(o.code);
      if (o.code === "SIGN_IN_CHANGED") closeAll(o.code, crew.signInMarker);
      const kind = NOTICE_FOR_CODE[o.code];
      if (kind) {
        const entry = windows.get(endpointId);
        if (entry && entry.renewal === renewal) showNotice(endpointId, entry, kind);
      }
    };
    const renewal = createRenewal({ endpointId, mint, holder, onOutcome, log });
    const first = await renewal.start();
    if (first && first.ok) return { renewal };
    // A refused first mint emits no outcome, so a sign-out it finds closes here,
    // unless everything closed since it began: a new account may be in by now.
    if (firstCode === "SIGNED_OUT" && !voided(crew, at)) closeAll("SIGNED_OUT");
    return { error: firstCode || (first && first.code) || "UNAVAILABLE", retryAfter };
  }

  // Stop every renewal (which clears its token holder) and close every window.
  // A mint still in flight when this runs finds `epoch` (a new open) or its
  // entry (a restart) changed, and stops its own renewal.
  // With a refused sign-in `marker`, only what was opened under it: a new open
  // still in flight finds it in `refusedMarkers` (one short marker per switch).
  let epoch = 0;
  const refusedMarkers = new Set();
  const voided = (crew, at) => epoch !== at || refusedMarkers.has(crew.signInMarker);
  function closeAll(reason, marker = null) {
    if (marker) refusedMarkers.add(marker);
    else {
      epoch += 1;
      opening.clear(); // a later open starts afresh, never on an attempt that is void now
    }
    const entries = [...windows].filter(([, e]) => !marker || e.crew.signInMarker === marker);
    for (const [endpointId, entry] of entries) {
      windows.delete(endpointId);
      opening.delete(endpointId);
      stopAutoCheck(entry);
      try { entry.renewal.stop(); } catch { /* still close the window */ }
      try { entry.win.close(); } catch { /* already gone */ }
      say(endpointId, `closed (${reason})`);
    }
  }

  // Replace the Crew's page with a notice. The name is the Crew's own, shown
  // only in the window and never logged. An automatic check (`auto`) leaves the
  // same notice as it is: loading it again would move the keyboard focus.
  function showNotice(endpointId, entry, kind, { retryAfter, auto } = {}) {
    const load = !auto || entry.notice !== kind;
    entry.notice = kind;
    try { if (load) entry.win.showNotice(noticeText(kind, entry.crew && entry.crew.name)); } catch { /* window gone */ }
    say(endpointId, `notice (${kind})`);
    if (kind === NOTICE.UNAVAILABLE) scheduleAutoCheck(endpointId, entry, retryAfter);
    else stopAutoCheck(entry);
  }

  function stopAutoCheck(entry) {
    if (entry.autoCheck) timers.clearTimeout(entry.autoCheck);
    entry.autoCheck = null;
  }

  // One Check again after AUTO_CHECK_S, or after `retryAfter` when that is
  // longer, run only if the same window still shows the unavailable notice.
  // A refusal goes through showNotice, which schedules the next one; an attempt
  // that never gets there (it threw) schedules it here.
  function scheduleAutoCheck(endpointId, entry, retryAfter) {
    stopAutoCheck(entry);
    const wait = Math.max(AUTO_CHECK_S, retryAfter || 0);
    const waiting = () => windows.get(endpointId) === entry && !entry.win.isClosed()
      && entry.notice === NOTICE.UNAVAILABLE && entry.renewal.isStopped();
    entry.autoCheck = timers.setTimeout(() => {
      entry.autoCheck = null;
      if (!waiting()) return;
      // A timer is not the person: the window reloads where it is, unfocused.
      once(endpointId, () => restart(endpointId, entry, { auto: true })).then(() => {
        if (!entry.autoCheck && waiting()) scheduleAutoCheck(endpointId, entry);
      });
    }, wait * 1000);
  }

  async function openNew(endpointId, pane) {
    const holder = createTokenHolder();
    const crew = { crewUrl: "", relayDomain: "", name: "", signInMarker: null };
    const at = epoch;
    const { renewal, error } = await startRenewal(endpointId, holder, crew);
    if (!renewal) {
      say(endpointId, error);
      return { ok: false, error };
    }
    // The last page of this Crew may still be wiping its partition.
    if (partitionCleared) await partitionCleared(endpointId);
    // Everything closed, or this sign-in was refused, while the mint or the
    // wipe was in flight: open nothing.
    if (voided(crew, at)) {
      renewal.stop();
      say(endpointId, "UNAVAILABLE");
      return { ok: false, error: "UNAVAILABLE" };
    }
    let win;
    let opened;
    try {
      const opts = { endpointId, crewUrl: crew.crewUrl, relayDomain: crew.relayDomain, title: crew.name, getToken: holder.current };
      win = pane
        ? openPane({
          ...opts,
          parent: pane.parent,
          dashboard: pane.dashboard,
          bounds: pane.bounds,
          // The dashboard asked for the Crew's page to draw its own header.
          ownHeader: pane.ownHeader === true,
          menuReload: (o) => reloadCrew(endpointId, o),
        })
        : openWindow(opts);
      // What each renewal attaches to: the window hears two listeners in all,
      // and a restart's renewal replaces the callbacks of the one before it.
      const link = {
        reload: () => win.reload(),
        onClosed: (cb) => { link.closed = cb; },
        onMainFrameStatus: (cb) => { link.status = cb; },
      };
      win.onClosed(() => link.closed?.());
      win.onMainFrameStatus((status) => link.status?.(status));
      opened = { win, link, holder, renewal, crew, dashboard: pane ? pane.dashboard : null, hidden: false };
      renewal.attach(link);
      // Kept on the entry too: the window reports changes only, so a restart
      // hands its new renewal the last one.
      win.onVisibilityChange((hidden) => {
        opened.hidden = hidden;
        opened.renewal.setHidden(hidden);
      });
      win.onClosed(() => {
        const entry = windows.get(endpointId);
        if (entry?.win !== win) return;
        stopAutoCheck(entry);
        windows.delete(endpointId);
        opening.delete(endpointId); // this window's restart: the next open must not join it
      });
      // A pane's switch chord and its close go to the dashboard that opened it,
      // and to nothing else: the pane's own page has no preload to hear them.
      if (pane) {
        const tell = (event) => {
          try {
            const wc = pane.dashboard.webContents;
            if (!wc.isDestroyed()) wc.send(PANE_EVENT, { endpointId, ...event });
          } catch { /* mid-teardown */ }
        };
        win.onChord((index) => tell({ type: "chord", index }));
        if (win.onThemeDark) win.onThemeDark((dark) => tell({ type: "theme", dark }));
        if (win.onLoaded) win.onLoaded(() => tell({ type: "loaded" }));
        // A boolean and nothing else: the page is not trusted, and this only lets the
        // dashboard's own bar keep to its tab strip above this pane.
        if (win.onHeaderDrawn) win.onHeaderDrawn((drawn) => tell({ type: "header", header: drawn === true }));
        win.onClosed(() => tell({ type: "closed" }));
      }
      // Registered once per window: a restart keeps the same window and entry.
      win.onUnreachable(() => {
        const entry = windows.get(endpointId);
        if (!entry || entry.win !== win) return;
        try { entry.renewal.stop(); } catch { /* still show the notice */ }
        showNotice(endpointId, entry, NOTICE.UNAVAILABLE);
      });
      // A page that reloaded itself after its renewal stopped went out with no
      // token, so the relay refused it: mint again, as the switcher row does.
      // A renewal still running mints again on its own (relay-crew-renewal.js),
      // and one it stopped just now has put its notice up.
      win.onMainFrameStatus((status) => {
        const entry = windows.get(endpointId);
        if (!entry || entry.win !== win || entry.notice || !REFUSED_STATUSES.includes(status)) return;
        if (entry.renewal.isStopped()) restartAndFocus(endpointId, entry);
      });
      win.onNoticeAction((action) => {
        const entry = windows.get(endpointId);
        if (!entry || entry.win !== win) return;
        if (action === "close") { try { win.close(); } catch { /* already gone */ } return; }
        if (action === "check" && entry.renewal.isStopped()) restartAndFocus(endpointId, entry);
      });
    } catch {
      renewal.stop();
      if (win) win.close();
      say(endpointId, "UNAVAILABLE");
      return { ok: false, error: "UNAVAILABLE" };
    }
    windows.set(endpointId, opened);
    say(endpointId, "opened");
    return { ok: true };
  }

  // An open window whose renewal stopped (the Crew went offline, the sign-in
  // ended): mint again on the same holder, which the window already reads,
  // and reload. A refusal answers its code and leaves the window as it is,
  // except that a refusal with a notice of its own shows it, and a notice
  // already up is shown again so a person's Check again visibly tried.
  async function restart(endpointId, entry, { ignoreCache = false, auto = false } = {}) {
    // The same window, so the same sign-in: its first mint sends its marker.
    const crew = { signInMarker: entry.crew ? entry.crew.signInMarker : null };
    const { renewal, error, retryAfter } = await startRenewal(endpointId, entry.holder, crew);
    if (!renewal) {
      // The account changed since the page opened: every page of that sign-in
      // closes, even if this one is gone, and the next click opens as the new one.
      if (error === "SIGN_IN_CHANGED") {
        closeAll("SIGN_IN_CHANGED", crew.signInMarker);
        return { ok: false, error };
      }
      say(endpointId, error);
      // A page left on the relay's error page is never left bare: it says why.
      const onError = typeof entry.win.showsError === "function" && entry.win.showsError();
      const kind = NOTICE_FOR_CODE[error] || entry.notice || (onError ? NOTICE.UNAVAILABLE : null);
      if (kind && windows.get(endpointId) === entry && !entry.win.isClosed()) {
        // The name from the window's first grant: this refused mint brought none.
        showNotice(endpointId, entry, kind, { retryAfter, auto });
      }
      return { ok: false, error };
    }
    // The window closed while the mint was in flight: its close listeners have
    // already fired, so this renewal would never stop.
    if (entry.win.isClosed() || windows.get(endpointId) !== entry) {
      renewal.stop();
      say(endpointId, "UNAVAILABLE");
      return { ok: false, error: "UNAVAILABLE" };
    }
    entry.renewal = renewal;
    entry.crew = crew;
    entry.notice = null;
    stopAutoCheck(entry);
    renewal.attach(entry.link);
    renewal.setHidden(entry.hidden);
    entry.win.reload({ ignoreCache });
    say(endpointId, "renewed");
    return { ok: true };
  }

  // A restart that brings the window forward, also when it joins an automatic
  // check already in flight. A pane's tab is the dashboard's to show.
  async function restartAndFocus(endpointId, entry, opts) {
    const res = await once(endpointId, () => restart(endpointId, entry, opts));
    if (res.ok && !entry.win.isClosed()) entry.win.focus();
    return res;
  }

  function once(endpointId, run) {
    if (opening.has(endpointId)) return opening.get(endpointId);
    const pending = run()
      .catch(() => ({ ok: false, error: "UNAVAILABLE" }))
      .finally(() => { if (opening.get(endpointId) === pending) opening.delete(endpointId); });
    opening.set(endpointId, pending);
    return pending;
  }

  // Reload a Crew's page from the app menu. A stopped renewal (a notice up,
  // or access lost) mints first, as Check again does, so the page never loads
  // with no token; a refusal shows the notice again.
  function reloadCrew(endpointId, { ignoreCache = false } = {}) {
    const entry = windows.get(endpointId);
    if (!entry || entry.win.isClosed()) return Promise.resolve({ ok: false, error: "UNAVAILABLE" });
    if (entry.renewal.isStopped()) return restartAndFocus(endpointId, entry, { ignoreCache });
    entry.win.reload({ ignoreCache });
    say(endpointId, "reloaded");
    return Promise.resolve({ ok: true });
  }

  // `pane` is `{ parent, dashboard, bounds }`, resolved by main, or absent
  // for a window of its own. A Crew already open stays where it is.
  function openOrFocus(endpointId, pane) {
    const existing = windows.get(endpointId);
    if (existing && !existing.win.isClosed()) {
      if (existing.renewal.isStopped()) return restartAndFocus(endpointId, existing);
      // A window left on the relay's error page loads the Crew again, so
      // choosing it in the switcher recovers it instead of only raising it.
      const stale = typeof existing.win.showsError === "function" && existing.win.showsError();
      if (stale) existing.win.reload();
      existing.win.focus();
      say(endpointId, stale ? "reloaded" : "focused");
      return Promise.resolve({ ok: true });
    }
    return once(endpointId, () => openNew(endpointId, pane || null));
  }

  return {
    closeAll,
    async open(endpointId, pane) {
      if (!isEndpointId(endpointId)) return { ok: false, error: "INVALID_ENDPOINT" };
      const res = await openOrFocus(endpointId, pane);
      // A pane asked for, but what answered is a window of its own (focused,
      // restarted, or an open already in flight): no pane exists, so the
      // dashboard must not show a tab for it.
      return pane && res.ok && !windows.get(endpointId)?.dashboard ? { ...res, window: true } : res;
    },
    // Load a Crew's pane in the background, for the warm set: only a Crew with no
    // window, no pane and no open in flight, so it never raises, reloads or
    // re-mints for a Crew that is already open. Otherwise the same open as a click.
    async prewarm(endpointId, pane) {
      if (!isEndpointId(endpointId)) return { ok: false, error: "INVALID_ENDPOINT" };
      const existing = windows.get(endpointId);
      if ((existing && !existing.win.isClosed()) || opening.has(endpointId)) return { ok: false, error: "ALREADY_OPEN" };
      return once(endpointId, () => openNew(endpointId, pane));
    },
    reload: reloadCrew,
    // An open pane's handle and the dashboard view it was opened from, or null
    // for a window, a closed pane or no Crew.
    paneFor(endpointId) {
      const entry = windows.get(endpointId);
      if (!entry || !entry.dashboard || entry.win.isClosed()) return null;
      return { handle: entry.win, dashboard: entry.dashboard };
    },
    // One request of the dashboard's bell to an open pane's Crew. Reading a hidden
    // pane's Crew keeps its token renewed, so its own page stays connected too.
    async inbox(endpointId, request) {
      const entry = windows.get(endpointId);
      const lost = { status: 503, body: { code: "proxy_peer_not_connected" } };
      const open = () => windows.get(endpointId) === entry && !entry.win.isClosed();
      if (!entry || !entry.dashboard || !open()) return lost;
      const usable = await entry.renewal.keepFresh();
      if (!open()) return lost;
      // Stopped: the page says why. Offline is an outage, which keeps what was listed; any
      // other reason ended the access it was read under.
      if (entry.renewal.isStopped()) return entry.notice === NOTICE.UNAVAILABLE ? lost : { status: 403, body: { code: "relay_access_ended" } };
      if (!usable) return lost;
      const reply = await entry.win.requestInbox(request);
      return open() ? reply : lost;
    },
  };
}

module.exports = { createRelayCrewOpener, isEndpointId };
