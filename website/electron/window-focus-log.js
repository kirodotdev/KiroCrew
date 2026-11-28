"use strict";

const { viewHoldsFocus } = require("./browser-view");

/**
 * One gateway-launch.log line per focus and blur of a dashboard window.
 *
 * A chat composer that takes no keystrokes after the user switches away and
 * back has one of two causes: keyboard focus did not come back to the
 * dashboard view, or an input lock never cleared. The browser panels log their
 * own focus hand-backs and the composer logs its locks
 * (`website/src/components/chat-input/editableLog.ts`); this is the window's
 * side. Labels only: no URL, title or id.
 */
function windowFocusMessage(event, { window, dashboardView, childViews }) {
  const dashboardFocused = viewHoldsFocus(dashboardView);
  const embeddedFocused = childViews.some((child) => child !== dashboardView && viewHoldsFocus(child));
  const focusedView = dashboardFocused ? "dashboard" : embeddedFocused ? "embedded" : "none";
  return `window ${event}: window=${window} webcontents_focused=${dashboardFocused} focused_view=${focusedView}`;
}

/**
 * Write the line on every `focus` and `blur` of `win`, named `window` (`main` or
 * `connection`). A child view other than the dashboard's is a browser panel or a
 * crew pane, reported as `embedded`.
 */
function attachWindowFocusLog(win, dashboardView, { window, log }) {
  const write = (event) => {
    if (win.isDestroyed()) return;
    const childViews = (win.contentView && win.contentView.children) || [];
    log(windowFocusMessage(event, { window, dashboardView, childViews }));
  };
  win.on("focus", () => write("focus"));
  win.on("blur", () => write("blur"));
}

module.exports = { attachWindowFocusLog };
