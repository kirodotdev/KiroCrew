"use strict";

/**
 * The dashboard page of an everyday launch starts beside the gateway, not after it.
 *
 * Loading the page takes a third of a launch: its document, half a second of scripts,
 * its first render. None of that needs the gateway. The dashboard's service worker keeps
 * the document and the HTTP cache keeps the hashed scripts, so the main view loads the
 * page while the gateway starts. What the page asks the gateway waits here, in this
 * process, until the launch has signed in; then it goes out with the new session, and the
 * page finds a gateway that took a moment to answer. The session list and the open chat go
 * first and the rest once they are drawn: a gateway that has only just started answers a
 * few requests sooner than all of them.
 *
 * Nothing the page can show is on this computer without the gateway's answer, and the
 * sign-in is the launch's ordinary one: the same mint, the same checks, the same exchange.
 *
 * The page is hidden meanwhile and the splash is a view of its own above it. A hidden page
 * is drawn by nobody and its process runs at background priority, so the gateway, which
 * the person waits for, keeps the fast cores. The splash goes when the page says that it
 * has drawn its sessions (`page-drawn`).
 *
 * It is an attempt. A gateway that is slow, a start that fails or a cache that lost the
 * page ends it (`abandon`), and the launch goes on as every other one does: splash in the
 * main view, then the page.
 *
 * The page runs before anything has proved which gateway answers, so the shell must know
 * whose page is kept. A note in the store says it: written while the gateway this app
 * started serves that very page, for the version pair the caches belong to. It is good for
 * one launch, and any new document of this address voids it, because the worker may keep
 * that one, and a Remote Crew or a gateway of another version may have sent it. At the
 * sign-in the gateway sends its page once more: one with another text or another content
 * security policy ends the attempt.
 */

const { createHash } = require("node:crypto");
const { CACHE_VERSION_KEY } = require("../../upgrade-cache");

/** How long the page may wait for its gateway. The page gives up on its own reads after
 *  about ten seconds and would then say that the gateway is away. */
const EARLY_PAGE_MAX_WAIT_MS = 6_000;
/** How long the splash stays after the sign-in for a page that does not say it has drawn. */
const DRAWN_WAIT_MS = 1_000;
/** How long after a document has loaded the shell looks whether the next launch can load the
 *  page this way. */
const KEPT_PAGE_CHECK_MS = 5_000;
/** How often it looks. The first page of a profile can be older than the worker that will
 *  keep it. */
const KEPT_PAGE_LOOKS = 3;
/** The splash's own fade (loading.html), then its view goes. */
const FADE_MS = 100;

const STORE_KEY = "earlyPageFor";

/** What the page may load by itself: the hashed files, the only ones the HTTP cache keeps. */
const FROM_CACHE = "/assets/";
/** What the page draws first. The page asks for a font once and does without it when refused. */
const DRAWN_FIRST = ["/api/chat/", "/fonts/"];

/** In the page: the document that the worker in charge of it keeps, with its policy. */
const KEPT_PAGE_SCRIPT = `(async () => {
  if (!navigator.serviceWorker || !navigator.serviceWorker.controller) return null;
  const kept = await caches.match("/index.html");
  return kept ? { text: await kept.text(), policy: kept.headers.get("content-security-policy") } : null;
})()`;

/** One value for a page's text and its policy. */
const digestOf = ({ text, policy }) => createHash("sha256").update(JSON.stringify([text, policy])).digest("hex");

/**
 * @param {object} deps
 * @param {typeof import('electron').WebContentsView} deps.WebContentsView
 * @param {object} deps.session   the dashboard's session
 * @param {object} deps.ipcMain
 * @param {object} deps.store
 * @param {object} deps.app
 * @param {string} deps.backendUrl
 * @param {string} deps.version   this app's version: another one clears both caches first.
 *        Empty where a version does not name one build of the page (a source checkout).
 * @param {() => object | null} deps.mainWindow
 * @param {() => Promise<boolean>} deps.ownGatewayServes   whether the gateway this app started
 *        holds the port now
 * @param {(window: object) => { file: string, query: Record<string, string> }} deps.splashPage
 * @param {(window: object) => void} deps.paintLoadingScreen   the ordinary splash, in the main view
 * @param {(line: string) => void} [deps.log]
 */
function createEarlyPage({
  app,
  WebContentsView,
  session,
  ipcMain,
  store,
  backendUrl,
  version,
  mainWindow,
  ownGatewayServes,
  splashPage,
  paintLoadingScreen,
  log = () => {},
  setTimeoutFn = setTimeout,
  clearTimeoutFn = clearTimeout,
}) {
  // idle -> waiting (the page loads, its requests wait) -> over
  let state = "idle";
  let window = null;
  let splash = null;
  let loadedPage = "";
  let held = [];
  let deadline = null;
  let settle;
  const settled = new Promise((resolve) => { settle = resolve; });
  let arrive;
  const arrived = new Promise((resolve) => { arrive = resolve; });

  const pageOf = (win) => (win && !win.isDestroyed() && !win.webContents.isDestroyed() ? win.webContents : null);
  const onDashboard = (url) => url.startsWith(`${backendUrl}/`);
  const wsUrl = `ws${backendUrl.slice("http".length)}`;

  /** What both caches hold is for: a version pair and an address, since the port can differ
   *  between launches. Empty when they are another app version's. */
  function cachesFor() {
    const pair = version && store.get(CACHE_VERSION_KEY, "");
    return pair && pair.startsWith(`${version}+`) ? `${pair} ${backendUrl}` : "";
  }

  function forgetKeptPage() {
    if (store.get(STORE_KEY)) store.delete(STORE_KEY);
  }

  function hold(details, callback) {
    if (state !== "waiting" || details.webContentsId !== window.webContents.id) { callback({}); return; }
    const { pathname } = new URL(details.url);
    // The worker's copy answers the document. Refused here, no dial has to fail first.
    if (details.resourceType === "mainFrame") { callback({ cancel: true }); return; }
    if (pathname.startsWith(FROM_CACHE)) { callback({}); return; }
    held.push({ callback, first: DRAWN_FIRST.some((prefix) => pathname.startsWith(prefix)) });
  }

  /** Let the waiting requests go, or refuse them. */
  function answerHeld(answer, which = () => true) {
    const waiting = held;
    held = waiting.filter((request) => !which(request));
    for (const request of waiting) if (which(request)) request.callback(answer);
  }

  function fitSplash() {
    if (!splash || window.isDestroyed()) return;
    const { width, height } = window.getContentBounds();
    splash.setBounds({ x: 0, y: 0, width, height });
  }

  function removeSplash() {
    const view = splash;
    splash = null;
    if (!view) return;
    try { window.removeListener("resize", fitSplash); } catch { /* the window is gone */ }
    try { if (!window.isDestroyed()) window.contentView.removeChildView(view); } catch { /* the window is gone */ }
    try { view.webContents.close(); } catch { /* its page is gone */ }
  }

  function showPage() {
    if (window.isDestroyed()) return;
    window._mcView.setVisible(true);
    if (window.isFocused()) window.webContents.focus();
  }

  /**
   * Load the page into `win`, under a splash of its own. False when this launch is not one
   * for it: it did not start the gateway itself (`spawned`), or the last one left no page of
   * this version. Every launch calls this once, and uses up the note.
   */
  function start(win, { spawned }) {
    const note = store.get(STORE_KEY);
    forgetKeptPage();
    if (state !== "idle" || !spawned || !note?.page || note.caches !== cachesFor()) return false;
    state = "waiting";
    loadedPage = note.page;
    window = win;
    session.webRequest.onBeforeRequest({ urls: [`${backendUrl}/*`, `${wsUrl}/*`] }, hold);
    win._mcView.setVisible(false);
    // No preload: it tells nothing and is told nothing, and its status line is in its query.
    splash = new WebContentsView({
      webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true },
    });
    splash.setBackgroundColor("#00000000");
    win.contentView.addChildView(splash);
    fitSplash();
    win.on("resize", fitSplash);
    win.once("closed", () => abandon("the window closed"));
    const { file, query } = splashPage(win);
    splash.webContents.loadFile(file, { query: { ...query, over: "1", status: "Starting gateway…" } })
      .catch(() => { /* the view closed before it had loaded */ });
    log("early page: loading the dashboard from its kept copy while the gateway starts");
    win.webContents.once("did-navigate", arrive);
    win.webContents.loadURL(`${backendUrl}/`).then(arrive, (error) => {
      // A navigation of the page's own replaced this one: the page is there.
      if (error?.code === "ERR_ABORTED") arrive();
      else abandon(`no kept page: ${error && error.message}`);
    });
    deadline = setTimeoutFn(() => abandon("the gateway takes long"), EARLY_PAGE_MAX_WAIT_MS);
    return true;
  }

  /** The launch has signed in, and its gateway answered with `served`, its page's text and
   *  policy: the page's requests go out, and the splash goes once the page has drawn. False
   *  when the attempt is over and the caller loads the page itself. */
  async function signedIn(served) {
    if (state !== "waiting") return false;
    if (digestOf(served) !== loadedPage) { abandon("the gateway serves another page"); return false; }
    // Only a document that is there counts: one that fails from here on has no other fallback.
    await Promise.race([arrived, settled]);
    if (state !== "waiting" || !pageOf(window)) return false;
    state = "over";
    clearTimeoutFn(deadline);
    const page = window.webContents;
    const drawn = new Promise((resolve) => {
      const timer = setTimeoutFn(() => { ipcMain.removeListener("page-drawn", onDrawn); resolve(false); }, DRAWN_WAIT_MS);
      function onDrawn(event) {
        if (event.sender !== page) return;
        clearTimeoutFn(timer);
        ipcMain.removeListener("page-drawn", onDrawn);
        resolve(true);
      }
      ipcMain.on("page-drawn", onDrawn);
    });
    showPage();
    const count = held.length;
    session.webRequest.onBeforeRequest(null);
    answerHeld({}, ({ first }) => first);
    settle(true);
    const inTime = await drawn;
    answerHeld({});
    log(`early page: signed in with ${count} waiting request(s); ${inTime ? "the page has drawn" : "the page did not say it has drawn"}`);
    if (splash && !splash.webContents.isDestroyed()) {
      splash.webContents.executeJavaScript("document.getElementById('stage').classList.add('gone')").catch(() => {});
      setTimeoutFn(removeSplash, FADE_MS);
    } else removeSplash();
    return true;
  }

  /** End the attempt: refuse what waits, put the ordinary splash into the main view and drop
   *  the one above it. */
  function abandon(reason) {
    if (state !== "waiting") return false;
    state = "over";
    clearTimeoutFn(deadline);
    log(`early page: given up (${reason})`);
    session.webRequest.onBeforeRequest(null);
    answerHeld({ cancel: true });
    settle(false);
    if (!window.isDestroyed()) void paintLoadingScreen(window);
    showPage();
    removeSplash();
    return true;
  }

  /** Note that the next launch can load the page this way: the worker keeps what the gateway
   *  this app started serves. That gateway holds the port after its answer, so it gave it. */
  async function noteKeptPage(looks = KEPT_PAGE_LOOKS) {
    const page = pageOf(mainWindow());
    if (!page || !onDashboard(page.getURL())) return;
    const caches = cachesFor();
    const seen = documents;
    let missing = "";
    try {
      const kept = await page.executeJavaScript(KEPT_PAGE_SCRIPT);
      const served = kept && await (await session.fetch(`${backendUrl}/`, { cache: "no-store" })).text();
      if (!caches) missing = "the caches are not this version's";
      else if (!kept && looks > 1) lookLater(looks - 1);
      else if (!kept) missing = "no worker keeps the page";
      else if (served !== kept.text) missing = "the worker keeps another page than the gateway serves";
      else if (await ownGatewayServes() !== true) missing = "the gateway is not proven to be this app's";
      // A document that loaded since is looked at on its own.
      else if (seen === documents) store.set(STORE_KEY, { caches, page: digestOf(kept) });
    } catch (error) { missing = `no answer: ${error && error.message}`; }
    if (missing) log(`early page: the next launch loads it after the sign-in (${missing})`);
  }

  let look = null;
  function lookLater(looks) {
    clearTimeoutFn(look);
    look = setTimeoutFn(() => void noteKeptPage(looks), KEPT_PAGE_CHECK_MS);
  }

  // Any window's document can change what the worker keeps for this address.
  let documents = 0;
  if (version) {
    app.on("web-contents-created", (_event, contents) => {
      contents.on("did-navigate", (_navEvent, url) => {
        if (!onDashboard(url)) return;
        documents += 1;
        forgetKeptPage();
        lookLater();
      });
    });
  }

  return {
    start,
    signedIn,
    abandon,
    /** Whether the page is loaded or loading and its requests wait. */
    waiting: () => state === "waiting",
    /** Resolves once no request of the page waits: true when the launch has signed in, false
     *  when the page was given up. Nothing when none waits. */
    whenSettled: () => (state === "waiting" ? settled : undefined),
  };
}

module.exports = {
  DRAWN_WAIT_MS,
  EARLY_PAGE_MAX_WAIT_MS,
  FADE_MS,
  KEPT_PAGE_CHECK_MS,
  KEPT_PAGE_LOOKS,
  STORE_KEY,
  createEarlyPage,
};
