"use strict";

// Loaded with `electron -r` by network-folder.test.js, before the app
// under test. It points that app at a throwaway profile and, once Chromium is ready,
// writes or reads one made-up cookie in the default session, then ends the app.
const { app, session } = require("electron");
const fs = require("fs");
const path = require("path");

const { KC_TEST_USER_DATA: userData, KC_TEST_RESULT: result, KC_TEST_WRITE: write, KC_TEST_WINDOW: window } = process.env;
app.setPath("userData", userData);
app.setPath("logs", path.join(userData, "logs"));

// The real app opens a window while it starts. Ending it before that page has loaded
// can trap in Chromium's teardown, so the hook waits for the load.
const started = window
  ? new Promise((resolve) => app.once("web-contents-created", (_event, contents) => contents.once("did-stop-loading", resolve)))
  : Promise.resolve();

app.whenReady().then(async () => {
  const { cookies } = session.defaultSession;
  const url = "http://localhost:5999";
  const name = "mc_token_5999";
  if (write) {
    const expirationDate = 4102444800; // 2100-01-01; Chromium shortens it to its own limit
    await cookies.set({ url, name, value: "made-up", httpOnly: true, expirationDate });
  }
  const kept = (await cookies.get({ url, name })).length === 1;
  await cookies.flushStore();
  fs.writeFileSync(result, JSON.stringify({ kept }));
  await started;
  app.exit(0);
}).catch((error) => {
  console.error(error);
  app.exit(1);
});
