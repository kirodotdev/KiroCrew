"use strict";

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");

const { attachWindowFocusLog } = require("../window-focus-log");

// A window holding the dashboard view and one embedded view (a browser panel).
function focusWindow(label = "main") {
  const handlers = {};
  const childView = () => ({ webContents: { focused: false, isFocused() { return this.focused; } } });
  const dashboard = childView();
  const embedded = childView();
  const win = {
    destroyed: false,
    isDestroyed() { return this.destroyed; },
    contentView: { children: [dashboard, embedded] },
    on(event, handler) { handlers[event] = handler; },
  };
  const lines = [];
  attachWindowFocusLog(win, dashboard, { window: label, log: (line) => lines.push(line) });
  return { win, dashboard, embedded, lines, emit: (event) => handlers[event]() };
}

describe("window focus line", () => {
  it("writes one line on focus and one on blur, naming the view that holds keyboard focus", () => {
    const w = focusWindow();
    w.dashboard.webContents.focused = true;
    w.emit("focus");
    w.dashboard.webContents.focused = false;
    w.emit("blur");
    assert.deepEqual(w.lines, [
      "window focus: window=main webcontents_focused=true focused_view=dashboard",
      "window blur: window=main webcontents_focused=false focused_view=none",
    ]);
  });

  it("names an embedded view that kept focus, and the connection window it is in", () => {
    const w = focusWindow("connection");
    w.embedded.webContents.focused = true;
    w.emit("focus");
    assert.deepEqual(w.lines, [
      "window focus: window=connection webcontents_focused=false focused_view=embedded",
    ]);
  });

  it("writes nothing for a window that is being torn down", () => {
    const w = focusWindow();
    w.win.destroyed = true;
    w.emit("blur");
    assert.deepEqual(w.lines, []);
  });
});
