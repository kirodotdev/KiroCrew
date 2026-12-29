const { readFileSync: readSource } = require("./source-with-owners");
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const { buildMenuTemplate } = require("../app-menu");
const { serializeMenuItems } = require("../windows-menu-model");
const { createWindowLifecycle } = require("../window-lifecycle");

// The Windows titlebar menu's top-level list is maintained in THREE places that
// must agree, and every disagreement fails silently rather than loudly:
//
//   1. `app-menu.js`                       — the native template's menu ids
//   2. `window-lifecycle.js` WINDOWS_TITLEBAR_MENU_IDS — the IPC allowlist; an id missing
//      here makes `app-menu:items` return [] , so the menu opens EMPTY
//   3. `WindowsTitlebarMenu.tsx` WINDOWS_MENUS — the rendered label row; an id
//      missing here means the menu is never offered at all
//
// So a contributor adding a seventh top-level menu gets a menu that either does
// not appear or opens blank, with nothing failing. These tests turn each of
// those into a build failure instead.
//
// Read as TEXT for (2) and (3) on purpose: the allowlist is intentionally kept
// literal for review and the renderer is TSX, so neither is required here.

const ELECTRON_DIR = path.join(__dirname, "..");
const WINDOW_LIFECYCLE_JS = path.join(ELECTRON_DIR, "window-lifecycle.js");
const RENDERER_TSX = path.join(
  ELECTRON_DIR, "..", "src", "components", "WindowsTitlebarMenu.tsx",
);

/** Windows/Linux template — the Windows titlebar menu is not a macOS surface. */
function windowsTemplate() {
  const record = () => () => {};
  return buildMenuTemplate({
    isMac: false,
    appName: "Kiro Crew",
    openSettings: record(), openAbout: record(), reload: record(),
    forceReload: record(), toggleDevTools: record(), zoomActualSize: record(),
    zoomIn: record(), zoomOut: record(), alwaysOnTop: false,
    toggleAlwaysOnTop: record(), openNewConnectionWindow: record(),
    renameCurrentWindow: record(), promptRemoteHost: record(),
    refreshToken: record(), openConfigFile: record(),
  });
}

/**
 * Ids from the ALLOWLIST literal in window-lifecycle.js (the `-menu` suffixed strings).
 *
 * Both this and `rendererIds` hard-code the `-menu` suffix (and the renderer's
 * quote style), so a future top-level id that breaks that convention is seen by
 * the template side (which is REQUIRED, not text-parsed) and missed here. That
 * fails loudly rather than silently — but it reports as "the lists disagree",
 * which points at the Set/renderer instead of at these regexes. If a
 * disagreement looks wrong, check the id naming convention before hunting for a
 * missing entry.
 */
function allowlistIds() {
  const src = readSource(WINDOW_LIFECYCLE_JS, "utf8");
  const block = /WINDOWS_TITLEBAR_MENU_IDS\s*=\s*new Set\(\[([\s\S]*?)\]\)/.exec(src);
  assert.ok(block, "WINDOWS_TITLEBAR_MENU_IDS literal not found in window-lifecycle.js");
  return [...block[1].matchAll(/"([a-z-]+-menu)"/g)].map((m) => m[1]);
}

/** Ids from the WINDOWS_MENUS literal in the renderer. */
function rendererIds() {
  const src = readSource(RENDERER_TSX, "utf8");
  const block = /WINDOWS_MENUS\s*=\s*\[([\s\S]*?)\]\s*as const/.exec(src);
  assert.ok(block, "WINDOWS_MENUS literal not found in WindowsTitlebarMenu.tsx");
  return [...block[1].matchAll(/id:\s*'([a-z-]+-menu)'/g)].map((m) => m[1]);
}

test("the native template's top-level menu ids are all allowlisted for IPC", () => {
  const templateIds = windowsTemplate().map((m) => m.id).filter(Boolean);
  assert.deepStrictEqual(
    [...templateIds].sort(), [...allowlistIds()].sort(),
    "app-menu.js top-level ids and window-lifecycle.js WINDOWS_TITLEBAR_MENU_IDS disagree — "
    + "an id only in the template opens an EMPTY menu (the handler returns [])",
  );
});

test("the renderer offers exactly the menus the template defines", () => {
  const templateIds = windowsTemplate().map((m) => m.id).filter(Boolean);
  assert.deepStrictEqual(
    [...templateIds].sort(), [...rendererIds()].sort(),
    "app-menu.js top-level ids and WindowsTitlebarMenu.tsx WINDOWS_MENUS disagree — "
    + "an id only in the template is never rendered, so the menu is unreachable",
  );
});

test("the renderer's menu ORDER matches the native template", () => {
  // Order is user-visible (it is the left-to-right label row) and it also drives
  // ArrowLeft/ArrowRight traversal, so a reorder in one place is a real defect
  // rather than a cosmetic drift.
  const templateIds = windowsTemplate().map((m) => m.id).filter(Boolean);
  assert.deepStrictEqual(templateIds, rendererIds());
});

test("every titlebar menu is single-level, which is all the popup can render", () => {
  // serializeMenuItems flattens ONE level: a nested submenu would serialize as an
  // ordinary item, and the renderer would draw a row that looks live and does
  // nothing when clicked. Nested submenus are simply not supported here, so this
  // asserts the template never grows one rather than letting it fail silently.
  for (const menu of windowsTemplate()) {
    if (!menu.id || !Array.isArray(menu.submenu)) continue;
    for (const item of menu.submenu) {
      assert.ok(
        !item.submenu,
        `${menu.id} > "${item.label}" carries a nested submenu, which the Windows `
        + "titlebar popup cannot render — it would appear as a dead item. Flatten "
        + "it, or teach serializeMenuItems + the renderer about nesting.",
      );
    }
  }
});

test("serializeMenuItems does not silently pass a submenu off as a command", () => {
  // Guards the model itself, independently of today's template: if nesting ever
  // reaches it, the serialized item must NOT claim to be a plain "normal"
  // command, which is what makes a dead row indistinguishable from a live one.
  //
  // `serializeMenuItems` now takes the TOP-LEVEL menu item (so the per-action
  // gate can classify by top-level id), so we wrap the submenu in a top-level
  // shape here. Passing `senderIsLocal=true` keeps this test scoped to the
  // shape guarantee it was written for — the LOCAL_ONLY grey-out is asserted
  // in `windows-menu-model.test.js`.
  const topLevelItem = {
    submenu: {
      items: [{
        visible: true, enabled: true, label: "Recent", type: "submenu",
        submenu: { items: [{ visible: true, enabled: true, label: "Deep", type: "normal" }] },
      }],
    },
  };
  const [entry] = serializeMenuItems(topLevelItem, /*senderIsLocal*/ true);
  assert.notStrictEqual(
    entry.type, "normal",
    "a submenu item serialized as type 'normal' renders as a live-looking dead row",
  );
});

// The fourth place the titlebar menu's behaviour is maintained: the two
// `window-lifecycle.js` seams that carry the IPC boundary's locality verdict
// into the menu surfaces. `senderIsLocal` is computed once at the boundary in
// `ipc-registrar.js` (via `assertLocalDashboard`) and threaded down; these pin
// that the threading exists and is strict, because losing it silently restores
// the per-channel behaviour this gate replaced.
//
// Read as TEXT for the same reason as the allowlist above: the seam is a
// function signature, and asserting on the signature is what catches a
// refactor that drops the argument.

test("executeMenu accepts and forwards senderIsLocal into executeMenuItem", () => {
  const src = readSource(WINDOW_LIFECYCLE_JS, "utf8").replace(/\r\n/g, "\n");
  const executeMenu = src.match(
    /function executeMenu\(sender, id, index, senderIsLocal\) \{([\s\S]*?)\n  \}/,
  );
  assert.ok(executeMenu, "executeMenu must accept senderIsLocal as its fourth parameter");
  assert.match(
    executeMenu[1],
    /executeMenuItem\(topLevelItem, index, win, sender, senderIsLocal === true, isFocusedWindow\(win\)\)/,
    "senderIsLocal must be forwarded to executeMenuItem with strict === true, "
    + "so any non-boolean value falls to the fail-closed branch",
  );
});

// Without this second seam `app-menu:items` would advertise LOCAL_ONLY rows as
// `enabled: true` while `app-menu:execute` silently refused them — a rendered
// row that no-ops on click. `menuItems` is what carries the boundary decision
// into the items surface.
test("menuItems accepts and forwards senderIsLocal into serializeMenuItems", () => {
  const src = readSource(WINDOW_LIFECYCLE_JS, "utf8").replace(/\r\n/g, "\n");
  const menuItems = src.match(
    /function menuItems\(sender, id, senderIsLocal\) \{([\s\S]*?)\n  \}/,
  );
  assert.ok(menuItems, "menuItems must accept senderIsLocal as its third parameter");
  assert.match(
    menuItems[1],
    /serializeMenuItems\(item, senderIsLocal === true, isFocusedWindow\(win\)\)/,
    "senderIsLocal must reach serializeMenuItems with strict === true, "
    + "so any non-boolean value falls to the fail-closed (greyed) branch",
  );
});

// The fifth place the titlebar menu's behaviour is maintained: the platform
// admission on the two seams themselves. A CSD Wayland compositor draws no
// frame and so no menu bar, which is why the shell's own menu is offered
// there -- but a renderer that draws the trigger and gets no rows back opens
// an EMPTY menu whose every click refuses, so the renderer's admission and
// these two are one decision in two processes.
//
// The platform is FAKED, never read from the host: this suite runs on the
// macOS, Linux and Windows CI runners, so a test that read `process.platform`
// would assert a different thing on each of them.

/** A view menu with one safe leaf and one LOCAL_ONLY leaf (`role: "zoom"`). */
function fakeViewMenu(dispatched) {
  return {
    id: "view-menu",
    submenu: {
      items: [
        {
          visible: true, enabled: true, label: "Reload", type: "normal",
          click: () => dispatched.push("reload"),
        },
        {
          visible: true, enabled: true, label: "Zoom In", type: "normal", role: "zoom",
          click: () => dispatched.push("zoom"),
        },
      ],
    },
  };
}

/**
 * A Linux lifecycle on either frame branch.
 *
 * `linuxFrameless` is the operator override `decideLinuxFrame()` honours ahead
 * of every other check, so passing it pins the branch without depending on the
 * host's session type or desktop name.
 */
function linuxLifecycle({ frameless }) {
  const dispatched = [];
  const sender = { id: "dashboard-webcontents" };
  const win = { _mcView: { webContents: sender }, isDestroyed: () => false };
  const viewMenu = fakeViewMenu(dispatched);
  const lifecycle = createWindowLifecycle({
    electron: {
      BaseWindow: { getAllWindows: () => [win] },
      Menu: { getApplicationMenu: () => ({ getMenuItemById: (id) => (id === viewMenu.id ? viewMenu : null) }) },
    },
    store: { get: (key) => (key === "linuxFrameless" ? frameless : null) },
    backendUrl: "http://localhost:5476",
    port: 5476,
    mintLocalToken: async () => "",
    fetchRemoteToken: async () => ({ token: "" }),
    requestQuit: () => {},
    connectWindow: async () => {},
    platform: "linux",
    env: {},
  });
  return { lifecycle, sender, dispatched };
}

test("menuItems answers a frameless Linux window with its rows", () => {
  // Without this seam the trigger draws, asks for its rows, and is handed [],
  // so the menu opens EMPTY with no error raised anywhere.
  const { lifecycle, sender } = linuxLifecycle({ frameless: true });
  const rows = lifecycle.menu.items(sender, "view-menu", true);
  assert.deepStrictEqual(
    rows.map((row) => row.label), ["Reload", "Zoom In"],
    "a frameless Linux window has no native menu bar, so [] here is a menu that "
    + "opens empty",
  );
});

test("executeMenu dispatches a frameless Linux window's click", () => {
  const { lifecycle, sender, dispatched } = linuxLifecycle({ frameless: true });
  assert.strictEqual(lifecycle.menu.execute(sender, "view-menu", 0, true), true);
  assert.deepStrictEqual(dispatched, ["reload"]);
});

test("a framed Linux window is still refused on both seams", () => {
  // Its compositor draws the menu bar itself, so the shell offers no menu
  // there and neither seam answers one: two bars on one window is a duplicate
  // menu, the most visible way this surface can be got wrong.
  const { lifecycle, sender, dispatched } = linuxLifecycle({ frameless: false });
  assert.deepStrictEqual(lifecycle.menu.items(sender, "view-menu", true), []);
  assert.strictEqual(lifecycle.menu.execute(sender, "view-menu", 0, true), false);
  assert.deepStrictEqual(dispatched, []);
});

test("a remote sender is refused per-action on frameless Linux too", () => {
  // The per-action gate classifies by item, not by platform, so this pins that
  // property rather than proving it: the frameless Linux surface must never be
  // a platform the gate skips. `role: "zoom"` is LOCAL_ONLY; "Reload" is not,
  // so the safe leaf still dispatches -- a refusal of BOTH would be a gate
  // that had stopped classifying.
  const { lifecycle, sender, dispatched } = linuxLifecycle({ frameless: true });

  const rows = lifecycle.menu.items(sender, "view-menu", false);
  assert.deepStrictEqual(
    rows.map((row) => ({ label: row.label, gated: row.gated, enabled: row.enabled })),
    [
      { label: "Reload", gated: false, enabled: true },
      { label: "Zoom In", gated: true, enabled: false },
    ],
    "a remote sender must be painted the LOCAL_ONLY row greyed, not enabled",
  );

  assert.strictEqual(lifecycle.menu.execute(sender, "view-menu", 1, false), false);
  assert.deepStrictEqual(dispatched, [], "the gated item must not have been clicked");
  assert.strictEqual(lifecycle.menu.execute(sender, "view-menu", 0, false), true);
  assert.deepStrictEqual(dispatched, ["reload"]);
});

/**
 * Loads the real preload under a stubbed `electron` and returns the object it
 * hands the page. The pattern is app-window-preload.test.js's: replace the
 * module loader for `electron` only, require the file fresh, and read what
 * `exposeInMainWorld` was given. `sendSync` answers the remote-gateway probe
 * the preload makes at import; `false` is the local-dashboard case.
 */
function loadDashboardPreloadBridge() {
  const exposed = {};
  const electron = {
    contextBridge: { exposeInMainWorld: (key, api) => { exposed[key] = api; } },
    ipcRenderer: {
      send: () => {},
      sendSync: () => false,
      invoke: () => Promise.resolve(null),
      on: () => {},
      removeListener: () => {},
    },
    webUtils: { getPathForFile: () => "" },
  };
  const modulePath = path.join(__dirname, "..", "preload.js");
  delete require.cache[require.resolve(modulePath)];
  const originalLoad = Module._load;
  Module._load = function (request, parent, isMain) {
    if (request === "electron") return electron;
    return originalLoad(request, parent, isMain);
  };
  try {
    require(modulePath);
  } finally {
    Module._load = originalLoad;
    delete require.cache[require.resolve(modulePath)];
  }
  return exposed.kirocrew;
}

test("the preload advertises the Linux menu this shell actually serves", () => {
  // The two halves of the contract, asserted together, because either one
  // alone is a shell that lies. The SPA mounts the Linux trigger only when the
  // preload sets `linuxAppMenu`, and it is an OLDER shell -- one without that
  // line -- whose `menuItems` returns []. So this shell must both advertise
  // the capability and answer for the surface. Dropping the flag would take
  // the menu from every Linux user with nothing failing; dropping the guard
  // would advertise a menu that opens empty.
  const bridge = loadDashboardPreloadBridge();
  assert.strictEqual(
    bridge.linuxAppMenu,
    true,
    "the preload must advertise the capability the SPA gates the Linux menu on",
  );

  const { lifecycle, sender } = linuxLifecycle({ frameless: true });
  assert.notDeepStrictEqual(
    lifecycle.menu.items(sender, "view-menu", true),
    [],
    "and this shell must answer for the surface it just advertised",
  );
});
