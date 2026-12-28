"use strict";

// The shell's small forms take a dashboard window's theme colours. A focused
// window that is not a dashboard (a relay crew's pop-out holds another crew's
// page) must not feed its values into a local form.

const test = require("node:test");
const assert = require("node:assert/strict");

const { createWindowPrompts } = require("../runtime/window/prompts");

function harness(focused) {
  const pages = [];
  class PromptWindow {
    on() {}
    setMenu() {}
    loadURL(url) { pages.push(decodeURIComponent(url.replace(/^data:text\/html;charset=utf-8,/, ""))); }
  }
  const dashboard = {
    _mcView: {},
    isDestroyed: () => false,
    webContents: { executeJavaScript: async () => ({ bg: "#101010", text: "#eeeeee" }) },
  };
  const prompts = createWindowPrompts({
    BaseWindow: { getFocusedWindow: () => focused(dashboard) },
    BrowserWindow: PromptWindow,
    nativeTheme: { shouldUseDarkColors: false },
    store: { get: () => null },
    getMainWindow: () => dashboard,
  });
  return { prompts, pages };
}

test("a focused pop-out's page values never reach a local form; the main dashboard's do", async () => {
  const popout = {
    isDestroyed: () => false,
    webContents: { executeJavaScript: async () => ({ bg: "x</style><script>document.title='1'</script>", text: "#000" }) },
  };
  const { prompts, pages } = harness(() => popout);
  await prompts.promptConnectionPort(() => null, async () => {});
  assert.equal(pages.length, 1);
  assert.ok(!pages[0].includes("document.title='1'"), "the pop-out's value reached the form");
  assert.ok(pages[0].includes("background:#101010"), "the main dashboard's colours are used");
});

test("a focused dashboard window's own colours are used", async () => {
  const { prompts, pages } = harness((dashboard) => ({ ...dashboard, webContents: { executeJavaScript: async () => ({ bg: "#202020", text: "#ffffff" }) } }));
  await prompts.promptConnectionPort(() => null, async () => {});
  assert.ok(pages[0].includes("background:#202020"));
});
