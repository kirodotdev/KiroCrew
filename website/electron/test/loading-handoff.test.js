"use strict";

// The splash ends when the wait ends: on "boot-ready" loading.html starts its
// fade at once, whatever it is showing. Nothing waits for that fade. The page's
// own script runs here against a small stand-in for the DOM, with every timer
// held so nothing advances unless a test says so.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const HTML = fs.readFileSync(path.join(__dirname, "..", "loading.html"), "utf8");
const SCRIPT = HTML.split("<script>")[1].split("</script>")[0];

function fakeElement() {
  const classes = new Set();
  const listeners = {};
  return {
    style: { setProperty() {} },
    hidden: false,
    textContent: "",
    listeners,
    classList: {
      add: (...names) => names.forEach((name) => classes.add(name)),
      remove: (...names) => names.forEach((name) => classes.delete(name)),
      toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
      contains: (name) => classes.has(name),
    },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    setAttribute() {},
    appendChild() {},
    querySelector: () => fakeElement(),
  };
}

/** Load the page's script; `ready()` is the main process's "boot-ready". */
function loadSplash({ search = "", reducedMotion = false } = {}) {
  const elements = {};
  const timers = [];
  const page = { timers, root: fakeElement() };
  const window = {
    innerWidth: 1280,
    innerHeight: 860,
    addEventListener() {},
    matchMedia: () => ({ matches: reducedMotion }),
    electronAPI: {
      onStatus() {},
      onBootReady(fn) { page.ready = fn; },
    },
  };
  vm.runInNewContext(SCRIPT, {
    window,
    document: {
      hidden: false,
      documentElement: page.root,
      getElementById: (id) => (elements[id] ||= fakeElement()),
      createElement: fakeElement,
    },
    location: { search },
    performance: { now: () => 0 },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); },
    requestAnimationFrame() {},
    URL,
    URLSearchParams,
  });
  page.stage = elements.stage;
  return page;
}

for (const [name, options] of [
  ["before any ghost has shown", {}],
  ["with a theme pack's art", { search: "?splash=file:///home/u/theme-splash.png" }],
  ["under reduced motion", { reducedMotion: true }],
]) {
  test(`boot-ready starts the fade at once (${name})`, () => {
    const page = loadSplash(options);
    assert.equal(page.stage.classList.contains("gone"), false, "the splash waits for the gateway");
    const armed = page.timers.length;

    page.ready();
    assert.equal(page.stage.classList.contains("gone"), true, "no timer stands between ready and the fade");
    assert.equal(page.timers.length, armed, "and none follows it");
  });
}

test("above the dashboard's own view the splash has no background, so its fade uncovers the page", () => {
  assert.equal(loadSplash().root.classList.contains("over"), false);
  assert.equal(loadSplash({ search: "?over=1&status=Starting" }).root.classList.contains("over"), true);
  assert.match(HTML, /\.over, \.over body \{ background: transparent; \}/);
});

test("the fade is short, and shorter still under reduced motion", () => {
  assert.match(HTML, /#stage \{[^}]*transition: opacity 0\.08s ease;/);
  assert.match(HTML, /@media \(prefers-reduced-motion: reduce\) \{[\s\S]*?#stage, #exit \{ transition-duration: \.01s; \}/);
});
