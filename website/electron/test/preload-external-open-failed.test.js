"use strict";

// preload.js's `onExternalOpenFailed` bridge, loaded for real against a fake
// `electron`: the page hears about a refused web link or editor link, and about
// nothing else the main process might send on that channel.

const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("path");
const Module = require("module");

function loadPreload() {
  const handlers = new Map();
  const exposed = {};
  const fakeElectron = {
    contextBridge: { exposeInMainWorld: (key, api) => { exposed[key] = api; } },
    ipcRenderer: {
      send: () => {},
      invoke: () => Promise.resolve(),
      sendSync: () => false,
      on: (channel, handler) => handlers.set(channel, handler),
      once: () => {},
      removeListener: (channel) => handlers.delete(channel),
      removeAllListeners: () => {},
    },
    webUtils: { getPathForFile: () => "" },
  };
  const file = path.join(__dirname, "..", "preload.js");
  const origLoad = Module._load;
  Module._load = function (request, ...rest) {
    if (request === "electron") return fakeElectron;
    return origLoad.call(this, request, ...rest);
  };
  try {
    delete require.cache[require.resolve(file)];
    require(file);
  } finally {
    Module._load = origLoad;
  }
  return { api: exposed.electronAPI, handlers };
}

test("onExternalOpenFailed forwards a refused web link and a refused editor link", () => {
  const { api, handlers } = loadPreload();
  const heard = [];
  const stop = api.onExternalOpenFailed((url) => heard.push(url));
  const send = handlers.get("external-open-failed");
  send({}, "https://portal.example.com/start");
  send({}, "kiro://file/Users/me/a.py:1");
  send({}, "vscode://vscode-remote/ssh-remote+dev-box/home/u/a.py:1");
  send({}, "vscode-insiders://file/Users/me/a.py:1");
  assert.deepEqual(heard, [
    "https://portal.example.com/start",
    "kiro://file/Users/me/a.py:1",
    "vscode://vscode-remote/ssh-remote+dev-box/home/u/a.py:1",
    "vscode-insiders://file/Users/me/a.py:1",
  ]);
  stop();
  assert.equal(handlers.has("external-open-failed"), false);
});

test("onExternalOpenFailed drops every other scheme and every non-string", () => {
  const { api, handlers } = loadPreload();
  const heard = [];
  api.onExternalOpenFailed((url) => heard.push(url));
  const send = handlers.get("external-open-failed");
  for (const value of ["javascript:alert(1)", "file:///etc/passwd", "x-apple.systempreferences:com.apple.preference.security", "", null, 7]) {
    send({}, value);
  }
  assert.deepEqual(heard, []);
});
