"use strict";

// Application menu template for every desktop platform.
//
// macOS gets the conventional app menu (About / Settings… / Services / Hide /
// Quit) — previously this was `{ role: "appMenu" }`, which is only defined on
// darwin and gave no way to add Settings or route About into the dashboard.
// Windows and Linux get the same destinations in their conventional homes:
// File > Settings… and Help > About. Both items navigate the dashboard SPA
// (Settings > About is where "Check for updates" lives), so every platform has
// a discoverable path to version info and updates.
//
// Pure data + injected callbacks: no electron imports, so the template shape
// and the click wiring are unit-testable without a display server.
// Menu.buildFromTemplate stays in main.js.

const { applyWindowControl } = require("./linux-frame");
const { TEXT_SIZE_TIERS } = require("./text-size");

function buildMenuTemplate(deps) {
  const {
    isMac,
    appName,
    openSettings, // navigate dashboard to /settings
    openAbout, // navigate dashboard to /settings/about (version + updates)
    quitApp, // quit, asking first when a window holds an unsaved edit
    isWindows = false,
    reload,
    forceReload,
    toggleDevTools,
    zoomActualSize,
    zoomIn,
    zoomOut,
    currentFontSize, // px of the stored tier; decides which radio seeds checked
    setFontSize,
    alwaysOnTop, // initial checked state for Keep on Top (restored preference)
    toggleAlwaysOnTop,
    toggleFocusMode, // ask the focused dashboard to flip focus mode
    openNewSessionWindow,
    openNewConnectionWindow,
    renameCurrentWindow,
    promptRemoteHost,
    refreshToken,
    openConfigFile,
    // Connected computers (issue 29949): present only when the shell wires
    // them; hidden until the desktop host says sharing can run here.
    shareThisComputer,
    showSharingStatus,
    turnOffSharing,
  } = deps;

  // Native, so a page can never open them; window-lifecycle.js flips their
  // `visible` from the host's state (connected-computers-desktop.menuVisibility).
  const sharingItems = typeof shareThisComputer === "function"
    ? [
        { type: "separator", id: "cc-separator", visible: false },
        { label: "Share This Computer…", id: "cc-share", visible: false, click: shareThisComputer },
        { label: "Sharing Status…", id: "cc-status", visible: false, click: showSharingStatus },
        { label: "Turn Off Sharing", id: "cc-off", visible: false, click: turnOffSharing },
      ]
    : [];

  // Shared destinations. Settings keeps its Cmd+, accelerator on macOS (the
  // platform convention). Off macOS the caption reads Alt+, and is DISPLAYED
  // ONLY: `registerAccelerator: false` is a Linux/Windows option that shows a
  // chord without binding it, so this menu claims no key and the in-page handler
  // in src/lib/shortcutRegistry.ts keeps Alt+, together with its focus and
  // enable/disable gates. Ctrl+, is absent by design: there Ctrl is the comma
  // key for Chinese/Japanese IMEs (Ctrl+, types the fullwidth comma), so a
  // REGISTERED menu accelerator on Ctrl+, swallows the keystroke before the IME
  // sees it and a CJK user cannot type a comma at all. `isMac` is the single
  // "this platform can hold Ctrl+," predicate shared by both surfaces; the
  // caption is what tells a user reaching for Ctrl+, where the chord now lives.
  // Ids are load-bearing for the LOCAL_ONLY_ITEM_IDS fence in
  // windows-menu-model.js: both items' click handlers use
  // `focusedDashboardWindow()` and mutate its OS state (restore/show/focus),
  // then navigate its SPA — so a remote sender must never reach them.
  const settingsItem = {
    label: "Settings…",
    id: "settings",
    ...(isMac
      ? { accelerator: "CmdOrCtrl+," }
      : { accelerator: "Alt+,", registerAccelerator: false }),
    click: openSettings,
  };
  // Quit as Electron's quit role draws it (its label and chord per platform),
  // but as a click: the role quits inside Electron, before anything can ask
  // about an unsaved edit (#59548). The id is load-bearing for the
  // LOCAL_ONLY_ITEM_IDS fence in windows-menu-model.js, which the role used to
  // get from LOCAL_ONLY_ROLES: a remote sender must never quit the local app.
  const quitItem = {
    id: "quit",
    label: isMac ? `Quit ${appName}` : isWindows ? "Exit" : "Quit",
    accelerator: "CommandOrControl+Q",
    click: () => quitApp(),
  };
  const aboutItem = {
    label: `About ${appName}`,
    id: "about",
    click: openAbout,
  };

  return [
    ...(isMac
      ? [
          {
            id: "app-menu",
            label: appName,
            submenu: [
              aboutItem,
              { type: "separator" },
              settingsItem,
              { type: "separator" },
              { role: "services" },
              { type: "separator" },
              { role: "hide" },
              { role: "hideOthers" },
              { role: "unhide" },
              { type: "separator" },
              quitItem,
            ],
          },
        ]
      : [
          {
            id: "file-menu",
            // Windows/Linux home for Settings; quit reads "Exit" on Windows
            // and "Quit" on Linux, as Electron's quit role did, and carries
            // Ctrl+Q on both (#52165).
            label: "File",
            submenu: [
              settingsItem,
              { type: "separator" },
              quitItem,
            ],
          },
        ]),
    { id: "edit-menu", role: "editMenu" },
    {
      id: "view-menu",
      label: "View",
      submenu: [
        // Explicit handlers, not { role: ... }: the roles target the focused
        // window's own webContents, which BaseWindow doesn't have. Ids are
        // load-bearing for LOCAL_ONLY_ITEM_IDS in windows-menu-model.js —
        // their custom-click handlers resolve to `focusedDashboardWebContents()`
        // which returns the LOCAL user's focused dashboard regardless of who
        // fired the IPC, so a remote sender in an unfocused connection window
        // could otherwise reach the LOCAL dashboard through them. Fenced at
        // the IPC boundary; the physical accelerator (Ctrl+R, Ctrl+=, etc.)
        // still fires through Electron's own native dispatch. The drift-pin
        // test walks this template and asserts every reachable leaf is
        // classified in exactly one direction.
        { label: "Reload", id: "reload", accelerator: "CmdOrCtrl+R", click: reload },
        { label: "Force Reload", id: "force-reload", accelerator: "CmdOrCtrl+Shift+R", click: forceReload },
        { type: "separator" },
        { label: "Actual Size", id: "zoom-actual", accelerator: "CmdOrCtrl+0", click: zoomActualSize },
        { label: "Zoom In", id: "zoom-in", accelerator: "CmdOrCtrl+=", click: zoomIn },
        { label: "Zoom Out", id: "zoom-out", accelerator: "CmdOrCtrl+-", click: zoomOut },
        { type: "separator" },
        // Flat radio items, never a submenu: `app-menu:execute` addresses an
        // item by top-level menu id plus a flat index into that menu, with no
        // path form, so a nested tier could not be dispatched from the custom
        // titlebar menu at all. Zoom scales everything; these set Chromium's
        // default font size, which moves only text with no size pinned in CSS.
        // No accelerators: the ladder has four stops and no conventional chord.
        ...TEXT_SIZE_TIERS.map((tier) => ({
          label: tier.label,
          type: "radio",
          id: tier.id,
          // Strict equality, so a stored value off the ladder or of the wrong
          // type checks nothing rather than guessing a tier.
          checked: tier.px === currentFontSize,
          click: () => setFontSize(tier.px),
        })),
        { type: "separator" },
        { role: "togglefullscreen" },
        // Focus mode hides the dashboard's top bar, which holds its own toggle,
        // so this is the way out that stays visible while it is on. Plain item,
        // not a checkbox: the state lives in the renderer and can change from
        // the top bar or the keyboard, so a check mark here could go stale. No
        // accelerator either: the chord is rebindable in the renderer's
        // shortcut registry, and a menu accelerator would take the default
        // chord before the page saw it.
        { label: "Toggle Focus Mode", id: "focus-mode-toggle", click: toggleFocusMode },
        // Checkable, no accelerator: there is no cross-platform convention for
        // always-on-top, and inventing one risks colliding with an existing
        // binding. `checked` seeds from the restored preference; main.js
        // reconciles it with the window's ACTUAL state after every toggle.
        {
          label: "Keep on Top",
          type: "checkbox",
          id: "keep-on-top",
          checked: !!alwaysOnTop,
          click: toggleAlwaysOnTop,
        },
        { type: "separator" },
        {
          label: "Toggle Developer Tools",
          accelerator: "CmdOrCtrl+Shift+I",
          id: "devtools-toggle",
          visible: true,
          click: toggleDevTools,
        },
      ],
    },
    {
      id: "connection-menu",
      label: "Connection",
      submenu: [
        ...(isMac
          ? [
              { label: "New Window", accelerator: "Cmd+Shift+N", click: openNewSessionWindow },
              { type: "separator" },
            ]
          : []),
        // NOT CmdOrCtrl+N. Cmd+N is "new session" in the renderer (the chord every
        // editor and chat client uses — see src/lib/shortcutRegistry.ts, #4608),
        // and a menu accelerator would take the keystroke before the page saw it.
        // A new connection window is a rare, dialog-opening action; it gets the
        // Alt-shifted variant so it stays reachable from the keyboard.
        { label: "New Connection Window…", accelerator: "CmdOrCtrl+Alt+N", click: openNewConnectionWindow },
        // No accelerator: Cmd+Shift+R is Force Reload (platform standard).
        { label: "Rename Window…", click: renameCurrentWindow },
        { type: "separator" },
        { label: "Set Remote Host…", click: promptRemoteHost },
        // Was CmdOrCtrl+Shift+T, which is "reopen closed session" in the
        // renderer (src/lib/shortcutRegistry.ts, #18969) — the browser
        // reopen-closed-tab chord. Moved to an Alt variant, like New
        // Connection Window… above, so the menu does not take the keystroke.
        // Not CmdOrCtrl+Alt+T either: on GNOME/Ubuntu Ctrl+Alt+T opens a
        // terminal system-wide, so Linux (and Windows) add Shift.
        { label: "Refresh Token", accelerator: isMac ? "Cmd+Alt+T" : "Ctrl+Alt+Shift+T", click: refreshToken },
        { label: "Open Config File", click: openConfigFile },
        ...sharingItems,
      ],
    },
    // Both platforms write the Window menu out: Cmd/Ctrl+W is "close session" in
    // the renderer, so the window close sits on Cmd/Ctrl+Shift+W, the VS Code /
    // Chrome convention (Ctrl+W closes a tab, Ctrl+Shift+W the window; Alt+F4
    // still works). macOS keeps the windowMenu role so AppKit still lists the open
    // windows; the stock Windows/Linux role would put Close on Ctrl+W.
    isMac
      ? {
          id: "window-menu",
          role: "windowMenu",
          submenu: [
            { role: "minimize" },
            { role: "zoom" },
            { type: "separator" },
            { role: "front" },
            { type: "separator" },
            { role: "close", accelerator: "Cmd+Shift+W" },
          ],
        }
      : {
          id: "window-menu",
          label: "Window",
          // Electron's `zoom` role acts only on macOS (AppKit's performZoom:), so
          // off macOS Zoom is spelled out as the maximize toggle it stands for.
          submenu: [
            { role: "minimize" },
            { id: "window-zoom", label: "Zoom", click: (_item, win) => applyWindowControl(win, "maximize-toggle") },
            { role: "close", accelerator: "Ctrl+Shift+W" },
          ],
        },
    // Windows/Linux home for About (Help > About <app>).
    ...(isMac ? [] : [{ id: "help-menu", label: "Help", submenu: [aboutItem] }]),
  ];
}

/**
 * Show or hide the connected-computers items of a built menu. MenuItem.visible
 * is a live property, so the menu is not rebuilt. The separator shows with any.
 *
 * @param {{getMenuItemById: (id: string) => ({visible: boolean}|null)}|null} menu
 * @param {{share: boolean, status: boolean, off: boolean}} visibility
 */
function applySharingVisibility(menu, visibility) {
  if (!menu || !visibility) return;
  const ids = { "cc-share": visibility.share, "cc-status": visibility.status, "cc-off": visibility.off };
  ids["cc-separator"] = Object.values(ids).some(Boolean);
  for (const [id, visible] of Object.entries(ids)) {
    const item = menu.getMenuItemById(id);
    if (item) item.visible = !!visible;
  }
}

module.exports = { buildMenuTemplate, applySharingVisibility };
