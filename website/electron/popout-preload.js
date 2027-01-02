"use strict";

// The preload of a same-origin pop-out window (runtime/window/contents.js).
// Electron gives a `window.open` child no preload of its own, so without this
// the pop-out cannot say it holds an unsaved edit and a Quit loses it without
// asking (#59548). It exposes ONE setter and nothing else: a boolean in,
// nothing out. The shell takes it only from this window's own main frame
// (unsaved-edits.js).

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("unsavedEditAPI", {
  set: (unsaved) => {
    if (typeof unsaved === "boolean") ipcRenderer.send("unsaved-edit:set", unsaved);
  },
});
