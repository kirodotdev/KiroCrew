"use strict";

// The desktop agent's IPC channels (preload.js `desktopAgentAPI`).
//
// Every channel is behind the registrar's local-dashboard gate and answers only
// the top document of the window it came from: a frame inside the window shares
// the dashboard's origin. A refused or malformed call changes nothing. An invoke
// never rejects: a refusal resolves the channel's own "no" value, so a page
// never meets an unhandled rejection. The panel's own calls (its state, its
// hide, its keys, its mic claim, its size) are honored only from the panel, and in the
// order they arrived. Its state and its size are invokes: the state is
// answered true once the shell has applied it, and the size once the window
// took it. Sizes coalesce: while one waits for its turn, a newer one takes its
// place and the older answers false, so a burst costs one resize.
//
// The size of the icon the person chose is asked for synchronously, as the page
// draws it from its first paint on, so it takes no gate: only the panel hears it.
//
// The gate awaits a port probe, so the panel pays it once per document: the
// first of its calls from a document (`panelDocument`, read as the call
// arrives) goes through the gate, and once the gate admitted it, later calls
// from the panel's top frame take that answer while the panel still shows the
// document they arrived from. A new window (a renderer that died is replaced
// by one) and a navigation to another document start a new document, which
// goes through the gate again; a yes is kept for the document its call arrived
// from, so a document that changed while the gate ran is not taken for the one
// after it; a refusal is never kept; and the top frame and the panel's own
// contents are checked on every call.
//
// Main to renderer, no payload but for the last to the panel: `desktop-agent:shortcut`,
// `desktop-agent:summon` (the Ask app's `kirocrew://ask`, a link any program
// can open: the field takes the keys, and it is never a listen, a send or a
// stop), `desktop-agent:open-field` (the shortcut was pressed while the panel's
// report said `askFirst`: it opens the run with its field), `desktop-agent:shell-stop` (a stop the shell sent, so the panel
// ends its own listening and sends) and `desktop-agent:panel-hidden` (the
// panel's window hid, so the panel ends its listening) and
// `desktop-agent:panel-shown` (it is in view again) and
// `desktop-agent:first-click` (where the click that activated it went down and
// came up, `{ down, x, y }` in CSS pixels) to the panel,
// `desktop-agent:stop-other-voice` to every other dashboard document.

const { SUGGESTED_HOTKEY } = require("./hotkey");
const { reportedTrayFace } = require("./tray-face");

/** What `get-config` answers a sender it refuses, or when the read fails. */
function refusedConfig() {
  return { enabled: false, hotkey: "", suggested: SUGGESTED_HOTKEY, offered: false, owned: false, registered: "", menuBarIcon: false, stopsOutside: false };
}

/**
 * @param {object} deps
 * @param {{ handle: Function, on: Function }} deps.ipcMain
 * @param {(event: object, channel: string) => Promise<void>} deps.assertLocalDashboard
 * @param {{ arrival: (webContents: object) => object }} deps.inputWatch the shared
 *   real-input watch (computer-use-grant.js `watchRealInput`)
 * @param {object} deps.agent what each channel does once admitted:
 *   `getConfig()`, `setConfig(cfg)`, `micStatus()`, `askMic(arrival)`,
 *   `openAskApp()`, `reportState(state)`, `hidePanel()`, `staysInApp()`, `giveKeys()`, `pressAgain()`, `pointerAt()`, `passClicks(on)`, `claimMic(sender)`,
 *   `iconSize()`, `keepIconSize(size)`, `fitPanel(size)`, `isPanelContents(webContents)` and, optionally,
 *   `panelDocument(webContents)` (the panel's document now, null for any other
 *   contents; without it every panel call goes through the gate) and
 *   `openInApp(request)` (open-in-app.js; without it an open answers false)
 * @param {(line: string) => void} [deps.log]
 * @returns {{ inTurn: (run: () => void) => Promise<void> }} `inTurn` runs the shell's
 *   own act on the panel after every call of the panel's that already arrived
 */
function registerDesktopAgentIpc({ ipcMain, assertLocalDashboard, inputWatch, agent, log = () => {} }) {
  async function admitted(event, channel) {
    try {
      await assertLocalDashboard(event, channel);
    } catch {
      return false;
    }
    return fromTopFrame(event);
  }

  /** Whether *event* comes from its window's top frame. */
  const fromTopFrame = (event) => Boolean(
    event && event.sender && event.senderFrame && event.senderFrame === event.sender.mainFrame,
  );

  /** The panel's document *event* came from, or null when it is not the panel's or cannot be read. */
  function documentOf(event) {
    if (typeof agent.panelDocument !== "function") return null;
    try {
      const document = agent.panelDocument(event && event.sender);
      return document === null || document === undefined ? null : document;
    } catch {
      return null;
    }
  }

  /** The panel document the gate admitted last, or null. */
  let verified = null;

  /**
   * Whether a call of the panel's that arrived from *document* is admitted:
   * at once from the top frame when the gate admitted that document and the
   * panel still shows it, otherwise through the gate. A yes is kept for the
   * document the call arrived from, which no later document's calls name; a
   * refusal is never kept.
   */
  async function admittedPanel(event, channel, document) {
    if (document !== null && document === verified && documentOf(event) === document && fromTopFrame(event)) {
      return true;
    }
    if (!(await admitted(event, channel))) return false;
    if (document !== null) verified = document;
    return true;
  }

  /** An invoke's answer: `run` once admitted, `refusal` otherwise or on any fault. */
  async function answer(event, channel, refusal, run) {
    try {
      if (!(await admitted(event, channel))) return refusal();
      return await run();
    } catch (err) {
      log(`${channel}: failed: ${err && err.message}`);
      return refusal();
    }
  }

  // The panel's calls apply one at a time, in arrival order: the gate awaits a
  // port probe, and a later state must never land before an earlier one. Each
  // answers the promise of its own turn, which never rejects and resolves
  // whether the call was applied (an invoke answers with it; a send's answer
  // Electron ignores, and a test awaits it). Each carries the panel document it
  // arrived from.
  let panelQueue = Promise.resolve(true);
  async function applyFromPanel(event, channel, run, document) {
    try {
      if (!(await admittedPanel(event, channel, document))) return false;
      if (agent.isPanelContents(event.sender) !== true) return false;
      await run();
      return true;
    } catch (err) {
      log(`${channel}: failed: ${err && err.message}`);
      return false;
    }
  }
  function fromPanel(event, channel, run) {
    const document = documentOf(event);
    panelQueue = panelQueue.then(() => applyFromPanel(event, channel, run, document));
    return panelQueue;
  }

  /** The panel's size still waiting for its turn: `{ event, size, answer, document }`, or null. */
  let waitingSize = null;
  /** How many sizes came from the panel's top document, so a turn can tell a newer one came in. */
  let sizeArrivals = 0;
  /** Whether *event* comes from the panel's own top document, as read on arrival. */
  function fromPanelTop(event) {
    try {
      return Boolean(event && event.sender && event.senderFrame === event.sender.mainFrame)
        && agent.isPanelContents(event.sender) === true;
    } catch {
      return false;
    }
  }
  // Only a size from the panel's own top document replaces an older one:
  // anything else queues as itself, and its turn refuses it. A newer size
  // replaces the one waiting for its turn in place, and one still at the gate
  // on its turn (the newer queues behind it, and takes the gate's answer for
  // the same document without a probe of its own), so the window goes to the
  // newest size only: a shrink the panel told just before it asked for more
  // room is never drawn.
  function sizeFromPanel(event, size) {
    const channel = "desktop-agent:panel-size";
    if (!fromPanelTop(event)) return fromPanel(event, channel, () => agent.fitPanel(size));
    sizeArrivals += 1;
    const document = documentOf(event);
    return new Promise((answer) => {
      if (waitingSize) {
        waitingSize.answer(false);
        Object.assign(waitingSize, { event, size, answer, document });
        return;
      }
      const entry = { event, size, answer, document };
      waitingSize = entry;
      panelQueue = panelQueue.then(async () => {
        if (waitingSize === entry) waitingSize = null;
        const arrivals = sizeArrivals;
        let replaced = false;
        let room = null;
        const admittedAndRun = await applyFromPanel(entry.event, channel, () => {
          if (sizeArrivals !== arrivals) {
            replaced = true;
            return;
          }
          room = agent.fitPanel(entry.size);
        }, entry.document);
        const taken = admittedAndRun && !replaced;
        entry.answer(taken && room ? room : taken);
        return taken;
      });
    });
  }

  ipcMain.handle("desktop-agent:get-config", async (event) => answer(
    event, "desktop-agent:get-config", refusedConfig, () => agent.getConfig(),
  ));

  ipcMain.handle("desktop-agent:set-config", async (event, cfg) => answer(
    event, "desktop-agent:set-config", () => ({ ok: false, error: "unavailable" }), () => agent.setConfig(cfg),
  ));

  ipcMain.handle("desktop-agent:mic-status", async (event) => answer(
    event, "desktop-agent:mic-status", () => "unknown", () => agent.micStatus(),
  ));

  ipcMain.handle("desktop-agent:ask-mic", async (event) => {
    // Read on arrival: an input during the gate's awaits says nothing about
    // what made this call.
    let arrival = { arrived: 0, input: undefined };
    try {
      arrival = inputWatch.arrival(event && event.sender);
    } catch {
      /* no reading: the ask below refuses without one */
    }
    return answer(
      event, "desktop-agent:ask-mic", () => ({ granted: false, error: "unavailable" }), () => agent.askMic(arrival),
    );
  });

  // Settings' Open in the Ask Kiro Crew heading: start the Ask app nested in
  // this app, as a Dock click does. No argument is read: the path is the
  // shell's own (ask-app.js). Answers whether it opened.
  ipcMain.handle("desktop-agent:open-ask-app", async (event) => answer(
    event, "desktop-agent:open-ask-app", () => false, async () => (await agent.openAskApp()) === true,
  ));

  // What the panel is doing, answered true once the shell has applied it and
  // false when it was refused: the panel asks for a run only after the shell
  // took its live report, so every run it starts is one the shell stops when
  // the panel goes away. A report that waited on the gate while the panel went
  // away answers false: its turn finds no panel. `tray` is the menu bar
  // item's face from a closed list (tray-face.js `TRAY_FACES`); a missing or
  // unknown one reads as `rest`. `askFirst`: a press of the shortcut opens the field
  // before one stops the run. `show`: a run nobody at the panel started, so a hidden
  // panel comes up first, and it is taken only once the window is on the screen.
  ipcMain.handle("desktop-agent:state", async (event, state) => {
    if (!state || typeof state !== "object") return false;
    const live = state.live === true;
    const listening = state.listening === true;
    const tray = reportedTrayFace(state.tray);
    const askFirst = state.askFirst === true;
    const show = state.show === true;
    let took = false;
    const ran = await fromPanel(event, "desktop-agent:state", () => {
      took = agent.reportState({ live, listening, tray, askFirst, show }) !== false;
    });
    return ran && took;
  });

  // Whether the person can see the panel, which its page asks as it comes: the app also
  // loads it hidden, before the person opens it.
  ipcMain.handle("desktop-agent:is-panel-shown", async (event) => {
    let shown = false;
    await fromPanel(event, "desktop-agent:is-panel-shown", () => {
      shown = agent.isPanelShown() === true;
    });
    return shown;
  });

  ipcMain.on("desktop-agent:hide", (event, toDashboard) => fromPanel(event, "desktop-agent:hide", () => {
    if (toDashboard === true) agent.staysInApp();
    agent.hidePanel();
  }));

  // Nothing in the panel is to be typed in: the keys go back to where the person was.
  ipcMain.on("desktop-agent:give-keys", (event) => fromPanel(
    event, "desktop-agent:give-keys", () => agent.giveKeys(),
  ));
  // The click that activated the panel counts as any other: the page has made sure of it.
  // Answers whether the page gets that click. It takes no turn behind the panel's calls: one
  // that asks the gateway would hold it while the control under it changes.
  ipcMain.handle("desktop-agent:press-again", async (event) => {
    let made = false;
    await applyFromPanel(event, "desktop-agent:press-again", () => {
      made = agent.pressAgain() === true;
    }, documentOf(event));
    return made;
  });
  // Where the pointer is now, so it takes no turn behind the panel's calls either.
  ipcMain.handle("desktop-agent:pointer-at", async (event) => {
    let at = null;
    await applyFromPanel(event, "desktop-agent:pointer-at", () => {
      at = agent.pointerAt();
    }, documentOf(event));
    return at;
  });

  // The pointer is over a clear corner of the panel's window, or no longer. It
  // changes nothing but that window's own clicks, so it takes no turn behind the
  // panel's calls and no gate of its own: a click can follow the move at once.
  ipcMain.on("desktop-agent:pass-clicks", (event, on) => {
    if (!fromPanelTop(event)) return;
    try {
      agent.passClicks(on === true);
    } catch (err) {
      log(`desktop agent: desktop-agent:pass-clicks failed: ${err && err.message}`);
    }
  });

  ipcMain.on("desktop-agent:claim-mic", (event) => fromPanel(
    event, "desktop-agent:claim-mic", () => agent.claimMic(event.sender),
  ));

  // The icon's size the person chose, with the ones they can choose between; null for any
  // other document. Always answered: the page that asks waits for it.
  ipcMain.on("desktop-agent:icon-size", (event) => {
    let sizes = null;
    try {
      if (agent.isPanelContents(event.sender) === true) sizes = agent.iconSize();
    } catch (err) {
      log(`desktop agent: desktop-agent:icon-size failed: ${err && err.message}`);
    }
    event.returnValue = sizes;
  });

  // The person chose another size for the icon.
  ipcMain.on("desktop-agent:keep-icon-size", (event, size) => fromPanel(
    event, "desktop-agent:keep-icon-size", () => agent.keepIconSize(size),
  ));

  // The panel page's measured size, in CSS pixels, answered true once the
  // window has taken it: the page grows its surface only into room the window
  // has. Anything but an object with a finite `width` and `height` is refused
  // here, and only those two numbers go on, with the size the page draws its icon at
  // (`icon`) when it says one; the panel window clamps them. A
  // size replaced by a newer one before the window took it answers false. When
  // the display holds less than that size at the page's zoom, the answer is the
  // room the page has, `{ width, height }` in CSS pixels, in `true`'s place.
  ipcMain.handle("desktop-agent:panel-size", async (event, size) => {
    const width = size && typeof size === "object" ? size.width : undefined;
    const height = size && typeof size === "object" ? size.height : undefined;
    if (!Number.isFinite(width) || !Number.isFinite(height)) return false;
    return sizeFromPanel(event, Number.isFinite(size.icon) ? { width, height, icon: size.icon } : { width, height });
  });

  // The desktop agent's open_in_app (open-in-app.js): the main window comes up on a
  // session or a dashboard page. Only from the panel, in its order; answers whether
  // the window showed it, and null to a page that is not the panel, which then leaves
  // the answer to the panel. The target is checked again where it is opened.
  ipcMain.handle("desktop-agent:open-in-app", async (event, request) => {
    let shown = null;
    await fromPanel(event, "desktop-agent:open-in-app", async () => {
      shown = false;
      shown = typeof agent.openInApp === "function" && (await agent.openInApp(request)) === true;
    });
    return shown;
  });

  return {
    inTurn(run) {
      const done = panelQueue.then(run);
      panelQueue = done.then(() => true, (err) => {
        log(`desktop agent: an act on the panel failed: ${err && err.message}`);
        return false;
      });
      return panelQueue.then(() => {});
    },
  };
}

module.exports = { registerDesktopAgentIpc, refusedConfig };
