const { test } = require("node:test");
const assert = require("node:assert");
const { buildMenuTemplate } = require("../app-menu");
const { TEXT_SIZE_TIERS, DEFAULT_TEXT_SIZE_PX } = require("../text-size");

// Every action callback stubbed with a call recorder.
function makeDeps(overrides = {}) {
  const calls = [];
  const record = (name) => () => calls.push(name);
  const deps = {
    isMac: true,
    appName: "Kiro Crew",
    openSettings: record("openSettings"),
    openAbout: record("openAbout"),
    quitApp: record("quitApp"),
    reload: record("reload"),
    forceReload: record("forceReload"),
    toggleDevTools: record("toggleDevTools"),
    zoomActualSize: record("zoomActualSize"),
    zoomIn: record("zoomIn"),
    zoomOut: record("zoomOut"),
    alwaysOnTop: false,
    toggleAlwaysOnTop: record("toggleAlwaysOnTop"),
    toggleFocusMode: record("toggleFocusMode"),
    openNewSessionWindow: record("openNewSessionWindow"),
    openNewConnectionWindow: record("openNewConnectionWindow"),
    renameCurrentWindow: record("renameCurrentWindow"),
    promptRemoteHost: record("promptRemoteHost"),
    refreshToken: record("refreshToken"),
    openConfigFile: record("openConfigFile"),
    currentFontSize: DEFAULT_TEXT_SIZE_PX, // seeds which tier reads as checked
    setFontSize: record("setFontSize"),
    ...overrides,
  };
  return { deps, calls };
}

// Depth-first search over the template for an item matching pred.
function findItem(template, pred) {
  for (const item of template) {
    if (pred(item)) return item;
    if (Array.isArray(item.submenu)) {
      const hit = findItem(item.submenu, pred);
      if (hit) return hit;
    }
  }
  return null;
}

const topLabels = (template) => template.map((i) => i.label || i.role);

// ── macOS shape ──

test("mac: app menu is first, labeled with the app name", () => {
  const { deps } = makeDeps({ isMac: true });
  const template = buildMenuTemplate(deps);
  assert.strictEqual(template[0].label, "Kiro Crew");
  assert.ok(Array.isArray(template[0].submenu));
});

test("mac: app menu carries About, Settings…, and the standard roles", () => {
  const { deps } = makeDeps({ isMac: true });
  const appMenu = buildMenuTemplate(deps)[0].submenu;
  assert.strictEqual(appMenu[0].label, "About Kiro Crew");
  const settings = appMenu.find((i) => i.label === "Settings…");
  assert.ok(settings, "Settings… present in app menu");
  assert.strictEqual(settings.accelerator, "CmdOrCtrl+,");
  for (const role of ["services", "hide", "hideOthers", "unhide"]) {
    assert.ok(appMenu.some((i) => i.role === role), `role ${role} present`);
  }
  assert.ok(appMenu.some((i) => i.id === "quit"), "Quit present");
});

test("mac: no File or Help menus (their items live in the app menu)", () => {
  const { deps } = makeDeps({ isMac: true });
  const labels = topLabels(buildMenuTemplate(deps));
  assert.ok(!labels.includes("File"));
  assert.ok(!labels.includes("Help"));
});

test("mac: Connection exposes New Window on Cmd+Shift+N", () => {
  const { deps, calls } = makeDeps({ isMac: true });
  const item = findItem(buildMenuTemplate(deps), (i) => i.label === "New Window");
  assert.ok(item, "New Window present on macOS");
  assert.strictEqual(item.accelerator, "Cmd+Shift+N");
  item.click();
  assert.deepStrictEqual(calls, ["openNewSessionWindow"]);
});

// ── Windows/Linux shape ──

test("win/linux: File menu is first with Settings… and quit", () => {
  const { deps } = makeDeps({ isMac: false });
  const template = buildMenuTemplate(deps);
  assert.strictEqual(template[0].label, "File");
  const [settings, sep, quit] = template[0].submenu;
  assert.strictEqual(settings.label, "Settings…");
  assert.strictEqual(sep.type, "separator");
  assert.strictEqual(quit.id, "quit");
  assert.strictEqual(quit.label, "Quit");
});

// #52165: Electron's quit role binds CommandOrControl+Q everywhere except
// Windows, where its role table leaves the accelerator undefined, so File > Exit
// had no shortcut and Ctrl+Q did nothing. The item now carries the chord itself.
test("win/linux: File > Exit binds Ctrl+Q and the titlebar menu shows it (#52165)", () => {
  const { serializeMenuItems } = require("../windows-menu-model");
  const { deps } = makeDeps({ isMac: false, isWindows: true });
  const fileMenu = buildMenuTemplate(deps).find((i) => i.id === "file-menu");
  const quit = fileMenu.submenu.find((i) => i.id === "quit");
  assert.strictEqual(quit.accelerator, "CommandOrControl+Q");
  assert.notStrictEqual(quit.registerAccelerator, false, "a real binding, not a caption");
  // The custom titlebar reads the built MenuItem; on Windows its role default is
  // undefined, so the caption has to come from the item's own accelerator.
  const items = fileMenu.submenu.map((i) => ({
    type: i.type || "normal",
    label: i.label,
    role: i.role,
    accelerator: i.accelerator ?? null,
    registerAccelerator: i.registerAccelerator ?? true,
    getDefaultRoleAccelerator: () => undefined,
    enabled: true,
    checked: false,
    visible: true,
  }));
  const exit = serializeMenuItems({ id: "file-menu", submenu: { items } }, true)
    .find((i) => i.label === "Exit");
  assert.strictEqual(exit.accelerator, "CommandOrControl+Q");
});

test("mac: Quit reads and binds as Electron's quit role did", () => {
  const { deps } = makeDeps({ isMac: true });
  const quit = buildMenuTemplate(deps)[0].submenu.find((i) => i.id === "quit");
  assert.strictEqual(quit.label, "Quit Kiro Crew");
  assert.strictEqual(quit.accelerator, "CommandOrControl+Q");
  assert.strictEqual(quit.role, undefined);
});

// #59548: the quit role quits inside Electron before anything can ask about an
// unsaved edit, so Quit is a click that runs the shell's asking quit.
test("Quit runs quitApp on every platform", () => {
  for (const isMac of [true, false]) {
    const { deps, calls } = makeDeps({ isMac });
    const quit = findItem(buildMenuTemplate(deps), (i) => i.id === "quit");
    quit.click();
    assert.deepStrictEqual(calls, ["quitApp"]);
  }
});

// Regression pin for #9824: on Windows/Linux, Ctrl is the comma key for
// Chinese/Japanese IMEs, so a REGISTERED Settings accelerator on Ctrl+, eats the
// comma before the IME sees it and CJK users cannot type one at all. The bare
// `accelerator === undefined` this replaces was a PROXY for "nothing is
// registered"; these two invariants assert that property directly, so a caption
// that helps the user is allowed while the hazard stays impossible. Off macOS the
// caption may carry no Ctrl-class modifier in ANY spelling (checked by rule, so a
// spelling nobody listed still fails), and a caption that is present must be
// display-only. `registerAccelerator` is a Linux/Windows option, so an
// unregistered caption cannot eat a keystroke on the platforms this pin covers,
// while still telling the user where the chord went.
// A prose comment saying so is exactly the guarantee that failed once already
// (#9555 swept the in-page binding to Ctrl+, over #783's deliberate Alt+,); this
// test is the guarantee. macOS keeps Cmd+, — a mac comma is not a Ctrl chord, so
// it is unaffected. src/lib/shortcutRegistry.ts owns the chord itself; the
// caption asserted here must keep matching the Alt+, it resolves off macOS.
const CTRL_CLASS_MODIFIER = /(^|\+)(CmdOrCtrl|CommandOrControl|Ctrl|Control|Cmd|Command)(\+|$)/;

test("win/linux: Settings… shows Alt+, display-only, no Ctrl chord (CJK IME comma, #9824)", () => {
  const { deps } = makeDeps({ isMac: false });
  const settings = findItem(buildMenuTemplate(deps), (i) => i.label === "Settings…");
  assert.ok(settings, "Settings… present off macOS");
  assert.strictEqual(settings.accelerator, "Alt+,", "caption is the in-page chord");
  assert.doesNotMatch(
    settings.accelerator,
    CTRL_CLASS_MODIFIER,
    "no Ctrl-class modifier off macOS, in any spelling",
  );
  assert.strictEqual(
    settings.registerAccelerator,
    false,
    "displayed only — the menu must claim no key off macOS",
  );
});

test("mac: Settings… keeps the Cmd+, accelerator (a mac comma is not a Ctrl chord)", () => {
  const { deps } = makeDeps({ isMac: true });
  const settings = findItem(buildMenuTemplate(deps), (i) => i.label === "Settings…");
  assert.strictEqual(settings.accelerator, "CmdOrCtrl+,");
  // registerAccelerator is a Linux/Windows option; leaving it unset keeps the
  // macOS accelerator a real binding rather than a caption.
  assert.strictEqual(settings.registerAccelerator, undefined);
});

test("win/linux: Help menu is last with About", () => {
  const { deps } = makeDeps({ isMac: false });
  const template = buildMenuTemplate(deps);
  const help = template[template.length - 1];
  assert.strictEqual(help.label, "Help");
  assert.strictEqual(help.submenu[0].label, "About Kiro Crew");
});

test("win/linux: every custom-titlebar menu has a stable native menu id", () => {
  const { deps } = makeDeps({ isMac: false });
  const template = buildMenuTemplate(deps);
  assert.deepStrictEqual(
    template.map((item) => item.id),
    ["file-menu", "edit-menu", "view-menu", "connection-menu", "window-menu", "help-menu"],
  );
});

test("win/linux: no macOS-only roles anywhere in the template", () => {
  const { deps } = makeDeps({ isMac: false });
  const template = buildMenuTemplate(deps);
  for (const role of ["appMenu", "services", "hide", "hideOthers", "unhide"]) {
    assert.strictEqual(findItem(template, (i) => i.role === role), null, `no ${role} off darwin`);
  }
});

test("win/linux: New Window stays macOS-only", () => {
  const { deps } = makeDeps({ isMac: false });
  assert.strictEqual(
    findItem(buildMenuTemplate(deps), (i) => i.label === "New Window"),
    null,
  );
});

test("win/linux: Window menu is written out with Close on Ctrl+Shift+W", () => {
  // The stock `windowMenu` role puts Close on Ctrl+W, which the renderer uses for
  // "close session"; the window close takes the VS Code / Chrome chord instead.
  const { deps } = makeDeps({ isMac: false });
  const win = buildMenuTemplate(deps).find((i) => i.id === "window-menu");
  assert.strictEqual(win.label, "Window");
  assert.strictEqual(win.role, undefined);
  assert.deepStrictEqual(
    win.submenu.map((i) => i.role || i.label),
    ["minimize", "Zoom", "close"],
  );
  assert.strictEqual(win.submenu[2].accelerator, "Ctrl+Shift+W");
});

test("win/linux: Window > Zoom maximizes the window, and restores it when maximized", () => {
  // Electron's `zoom` role does nothing off macOS, so the item toggles maximize.
  const { deps } = makeDeps({ isMac: false });
  const zoom = buildMenuTemplate(deps)
    .find((i) => i.id === "window-menu")
    .submenu.find((i) => i.label === "Zoom");
  assert.strictEqual(zoom.role, undefined);
  const calls = [];
  const win = (maximized) => ({
    isDestroyed: () => false,
    isMaximized: () => maximized,
    maximize: () => calls.push("maximize"),
    unmaximize: () => calls.push("unmaximize"),
  });
  zoom.click(zoom, win(false));
  zoom.click(zoom, win(true));
  zoom.click(zoom, undefined);
  zoom.click(zoom, { ...win(false), isDestroyed: () => true });
  assert.deepStrictEqual(calls, ["maximize", "unmaximize"]);
});

test("mac: Window menu keeps the stock role and adds Close on Cmd+Shift+W (Cmd+W reaches the page)", () => {
  // The role keeps AppKit's open-window list; Close takes the Shift chord because
  // Cmd+W is "close session" in the renderer.
  const { deps } = makeDeps({ isMac: true });
  const win = buildMenuTemplate(deps).find((i) => i.id === "window-menu");
  assert.strictEqual(win.role, "windowMenu");
  const roles = win.submenu.map((i) => i.role).filter(Boolean);
  assert.deepStrictEqual(roles, ["minimize", "zoom", "front", "close"]);
  const close = win.submenu.find((i) => i.role === "close");
  assert.strictEqual(close.accelerator, "Cmd+Shift+W");
  assert.strictEqual(close.click, undefined);
});

// ── shared structure (both platforms) ──

for (const isMac of [true, false]) {
  const os = isMac ? "mac" : "win/linux";

  test(`${os}: Edit, View, Connection, Window menus survive the extraction`, () => {
    const { deps } = makeDeps({ isMac });
    const labels = topLabels(buildMenuTemplate(deps));
    // macOS's Window menu carries the windowMenu role and no label; Windows/Linux
    // label theirs "Window", so it surfaces by label there.
    for (const expected of ["editMenu", "View", "Connection", isMac ? "windowMenu" : "Window"]) {
      assert.ok(labels.includes(expected), `${expected} present`);
    }
  });

  // Cmd/Ctrl+N is "new session" and Cmd/Ctrl+W "close session" in the renderer
  // (src/lib/shortcutRegistry.ts, #4608). A menu accelerator on either would take
  // the keystroke before the page saw it, so the menu must leave both unclaimed.
  test(`${os}: no menu item claims CmdOrCtrl+N or CmdOrCtrl+W`, () => {
    const { deps } = makeDeps({ isMac });
    const template = buildMenuTemplate(deps);
    for (const acc of ["CmdOrCtrl+N", "Cmd+N", "Ctrl+N", "CmdOrCtrl+W", "Cmd+W", "Ctrl+W"]) {
      assert.strictEqual(findItem(template, (i) => i.accelerator === acc), null, `${acc} unclaimed`);
    }
  });

  test(`${os}: New Connection Window… moved to CmdOrCtrl+Alt+N`, () => {
    const { deps } = makeDeps({ isMac });
    const item = findItem(buildMenuTemplate(deps), (i) => i.label === "New Connection Window…");
    assert.ok(item, "New Connection Window… present");
    assert.strictEqual(item.accelerator, "CmdOrCtrl+Alt+N");
  });

  // Cmd/Ctrl+Shift+T is "reopen closed session" in the renderer (#18969), so
  // Refresh Token moved to an Alt variant and nothing in the menu claims a
  // Shift+T chord without Alt. Linux/Windows carry Shift as well: Ctrl+Alt+T
  // is GNOME/Ubuntu's open-terminal and would never reach the app.
  test(`${os}: Refresh Token is ${isMac ? "Cmd+Alt+T" : "Ctrl+Alt+Shift+T"}, leaving CmdOrCtrl+Shift+T unclaimed`, () => {
    const { deps } = makeDeps({ isMac });
    const template = buildMenuTemplate(deps);
    const item = findItem(template, (i) => i.label === "Refresh Token");
    assert.ok(item, "Refresh Token present");
    assert.strictEqual(item.accelerator, isMac ? "Cmd+Alt+T" : "Ctrl+Alt+Shift+T");
    for (const acc of ["CmdOrCtrl+Shift+T", "Cmd+Shift+T", "Ctrl+Shift+T"]) {
      assert.strictEqual(findItem(template, (i) => i.accelerator === acc), null, `${acc} unclaimed`);
    }
    assert.strictEqual(
      findItem(template, (i) => /Shift\+T$/.test(i.accelerator ?? "") && !/Alt/.test(i.accelerator ?? "")),
      null,
      "no item claims Shift+T without Alt",
    );
    assert.strictEqual(findItem(template, (i) => i.accelerator === "CmdOrCtrl+Alt+T" || i.accelerator === "Ctrl+Alt+T"), null, "Ctrl+Alt+T (GNOME terminal) unclaimed");
  });

  test(`${os}: devtools item keeps its id and starts visible`, () => {
    const { deps } = makeDeps({ isMac });
    const item = findItem(buildMenuTemplate(deps), (i) => i.id === "devtools-toggle");
    assert.ok(item, "devtools-toggle present");
    assert.strictEqual(item.visible, true);
    assert.strictEqual(item.accelerator, "CmdOrCtrl+Shift+I");
  });

  test(`${os}: View has a Keep on Top checkbox whose checked mirrors the injected value`, () => {
    for (const alwaysOnTop of [true, false]) {
      const { deps } = makeDeps({ isMac, alwaysOnTop });
      const view = buildMenuTemplate(deps).find((i) => i.label === "View");
      const item = view.submenu.find((i) => i.label === "Keep on Top");
      assert.ok(item, "Keep on Top present in the View submenu");
      assert.strictEqual(item.type, "checkbox");
      assert.strictEqual(item.id, "keep-on-top");
      assert.strictEqual(item.checked, alwaysOnTop, `checked follows alwaysOnTop=${alwaysOnTop}`);
      assert.strictEqual(item.accelerator, undefined, "deliberately ships no accelerator");
    }
  });

  test(`${os}: View holds the four content text size tiers as flat radio items`, () => {
    const { deps } = makeDeps({ isMac });
    const view = buildMenuTemplate(deps).find((i) => i.label === "View");
    for (const tier of TEXT_SIZE_TIERS) {
      const item = view.submenu.find((i) => i.label === tier.label);
      assert.ok(item, `${tier.label} present directly in the View submenu`);
      assert.strictEqual(item.type, "radio");
      assert.strictEqual(item.id, tier.id);
      // Flat, not nested: app-menu:execute addresses an item by a top-level
      // menu id plus a flat index, so a submenu here would be unreachable.
      assert.strictEqual(item.submenu, undefined, `${tier.label} opens no submenu`);
      assert.strictEqual(item.accelerator, undefined, "deliberately ships no accelerator");
    }
  });

  test(`${os}: exactly the tier matching the injected size reads as checked`, () => {
    for (const current of TEXT_SIZE_TIERS) {
      const { deps } = makeDeps({ isMac, currentFontSize: current.px });
      const view = buildMenuTemplate(deps).find((i) => i.label === "View");
      const checked = TEXT_SIZE_TIERS.filter(
        (tier) => view.submenu.find((i) => i.id === tier.id).checked,
      );
      assert.deepStrictEqual(
        checked.map((tier) => tier.id),
        [current.id],
        `only ${current.id} is checked at ${current.px}px`,
      );
    }
  });

  // A stored size off the ladder must not check a tier, and must not throw.
  // The window chrome falls back to the default before it reaches the menu, so
  // this is the belt to that braces.
  test(`${os}: an unsupported injected size checks no tier`, () => {
    for (const current of [13, 0, undefined, null, NaN, "16"]) {
      const { deps } = makeDeps({ isMac, currentFontSize: current });
      const view = buildMenuTemplate(deps).find((i) => i.label === "View");
      const checked = TEXT_SIZE_TIERS.filter(
        (tier) => view.submenu.find((i) => i.id === tier.id).checked,
      );
      assert.deepStrictEqual(checked, [], `nothing checked at ${String(current)}`);
    }
  });

  test(`${os}: clicking a tier hands its px to the injected setter`, () => {
    for (const tier of TEXT_SIZE_TIERS) {
      const picked = [];
      const { deps } = makeDeps({ isMac, setFontSize: (px) => picked.push(px) });
      findItem(buildMenuTemplate(deps), (i) => i.id === tier.id).click();
      assert.deepStrictEqual(picked, [tier.px], `${tier.id} sets ${tier.px}`);
    }
  });

  test(`${os}: Keep on Top click invokes the injected toggle`, () => {
    const { deps, calls } = makeDeps({ isMac });
    findItem(buildMenuTemplate(deps), (i) => i.label === "Keep on Top").click();
    assert.deepStrictEqual(calls, ["toggleAlwaysOnTop"]);
  });

  test(`${os}: View carries Toggle Focus Mode, with no accelerator, wired to the injected toggle`, () => {
    const { deps, calls } = makeDeps({ isMac });
    const view = buildMenuTemplate(deps).find((i) => i.label === "View");
    const item = view.submenu.find((i) => i.label === "Toggle Focus Mode");
    assert.ok(item, "Toggle Focus Mode present in the View submenu");
    assert.strictEqual(item.id, "focus-mode-toggle");
    assert.strictEqual(item.type, undefined, "plain item: the state lives in the renderer");
    assert.strictEqual(item.accelerator, undefined, "the chord stays with the renderer's registry");
    assert.notStrictEqual(item.visible, false);
    item.click();
    assert.deepStrictEqual(calls, ["toggleFocusMode"]);
  });

  test(`${os}: Settings… and About clicks invoke the injected actions`, () => {
    const { deps, calls } = makeDeps({ isMac });
    const template = buildMenuTemplate(deps);
    findItem(template, (i) => i.label === "Settings…").click();
    findItem(template, (i) => i.label === "About Kiro Crew").click();
    assert.deepStrictEqual(calls, ["openSettings", "openAbout"]);
  });

  test(`${os}: View and Connection clicks invoke the injected actions`, () => {
    const { deps, calls } = makeDeps({ isMac });
    const template = buildMenuTemplate(deps);
    for (const label of [
      "Reload",
      "Force Reload",
      "Actual Size",
      "Zoom In",
      "Zoom Out",
      "Keep on Top",
      "Toggle Developer Tools",
      "New Connection Window…",
      "Rename Window…",
      "Set Remote Host…",
      "Refresh Token",
      "Open Config File",
    ]) {
      findItem(template, (i) => i.label === label).click();
    }
    assert.deepStrictEqual(calls, [
      "reload",
      "forceReload",
      "zoomActualSize",
      "zoomIn",
      "zoomOut",
      "toggleAlwaysOnTop",
      "toggleDevTools",
      "openNewConnectionWindow",
      "renameCurrentWindow",
      "promptRemoteHost",
      "refreshToken",
      "openConfigFile",
    ]);
  });
}

// Issue 29949 (G1): the native sharing entries are added only when the shell
// wires them, start hidden, and call the injected actions.
for (const isMac of [true, false]) {
  const os = isMac ? "mac" : "win/linux";
  test(`${os}: sharing items are absent unless wired`, () => {
    const { deps } = makeDeps({ isMac });
    assert.equal(findItem(buildMenuTemplate(deps), (i) => i.id === "cc-share"), null);
  });

  test(`${os}: wired sharing items start hidden and call their actions`, () => {
    const { deps, calls } = makeDeps({
      isMac,
      shareThisComputer: () => calls.push("share"),
      showSharingStatus: () => calls.push("status"),
      turnOffSharing: () => calls.push("off"),
    });
    const template = buildMenuTemplate(deps);
    for (const id of ["cc-separator", "cc-share", "cc-status", "cc-off"]) {
      const item = findItem(template, (i) => i.id === id);
      assert.ok(item, `${id} present`);
      assert.equal(item.visible, false, `${id} starts hidden`);
    }
    for (const id of ["cc-share", "cc-status", "cc-off"]) findItem(template, (i) => i.id === id).click();
    assert.deepEqual(calls, ["share", "status", "off"]);
  });
}

test("29949: applySharingVisibility flips the live items and the separator with them", () => {
  const { applySharingVisibility } = require("../app-menu");
  const items = {};
  for (const id of ["cc-separator", "cc-share", "cc-status", "cc-off"]) items[id] = { visible: false };
  const menu = { getMenuItemById: (id) => items[id] || null };
  applySharingVisibility(menu, { share: true, status: true, off: true });
  assert.deepEqual(Object.values(items).map((i) => i.visible), [true, true, true, true]);
  applySharingVisibility(menu, { share: false, status: false, off: false });
  assert.deepEqual(Object.values(items).map((i) => i.visible), [false, false, false, false]);
  // A menu built without the items, or no menu yet, is left alone.
  applySharingVisibility({ getMenuItemById: () => null }, { share: true, status: true, off: true });
  applySharingVisibility(null, { share: true, status: true, off: true });
});
