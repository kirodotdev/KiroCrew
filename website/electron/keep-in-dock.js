"use strict";

// Keeps this app in the macOS Dock while a shell window shows on every Space
// and over full-screen apps.
//
// Electron's `setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true })`
// turns the app into a UIElement (accessory) process unless it is also given
// `skipTransformProcessType`. The Dock tile goes, and it stays gone after the
// window hides, until the app is opened again. The tile is how a person brings
// the main window back, so a window that makes that call puts the app back
// once it has: Regular, with its Dock tile shown.
//
// Electron's `app` and the platform are passed in, so this file loads in plain
// Node. The desktop window host (app-window-host.js) uses it. The desktop
// agent's panel passes `skipTransformProcessType` instead, so it never needs it.

/**
 * Make the app Regular and show its Dock tile, on macOS only. Never throws: no
 * `app`, an `app` without these calls, or a call that throws leaves the app as
 * it is.
 *
 * @param {{ app?: { setActivationPolicy?: Function, dock?: { show?: Function } },
 *   platform: string }} deps `app` is Electron's; `platform` is `process.platform`
 */
function keepHostInDock({ app, platform } = {}) {
  if (platform !== "darwin" || !app) return;
  try {
    app.setActivationPolicy?.("regular");
    app.dock?.show?.();
  } catch {
    /* already regular */
  }
}

module.exports = { keepHostInDock };
