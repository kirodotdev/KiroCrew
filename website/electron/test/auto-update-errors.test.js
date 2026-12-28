// Failure classification + phase-aware error emission (#735, #736).
//
// Why this is its own file: the updater's error path is the one surface with no
// happy-path coverage, and two distinct defects lived here -- a phase-less emit
// that made the UI label download failures as check failures, and raw library
// exception text reaching a settings panel.
const { test } = require("node:test");
const assert = require("node:assert");

const { classifyError, initAutoUpdate } = require("../auto-update");

// --------------------------------------------------------------------------
// classifyError: stable codes, so user-facing copy can live in the renderer
// (and be translated) instead of shipping English from the main process.
// --------------------------------------------------------------------------

test("classifyError: a missing channel file is 'no-release', not a bare HTTP error", () => {
  const err = Object.assign(new Error('Cannot find channel "latest-mac.yml" update info'), {
    code: "ERR_UPDATER_CHANNEL_FILE_NOT_FOUND",
    statusCode: 404,
  });
  // Order matters: the specific signal must win over the generic status code,
  // because "no update published yet" is far more actionable than "HTTP 404".
  assert.strictEqual(classifyError(err).code, "no-release");
});

test("classifyError: a checksum failure is 'integrity'", () => {
  const err = new Error("sha512 checksum mismatch, expected AbC, got XyZ");
  assert.strictEqual(classifyError(err).code, "integrity");
});

test("classifyError: network failures are 'offline'", () => {
  for (const code of ["ENOTFOUND", "ECONNREFUSED", "ECONNRESET", "ETIMEDOUT", "EAI_AGAIN"]) {
    const err = Object.assign(new Error("request failed"), { code });
    assert.strictEqual(classifyError(err).code, "offline", `${code} should be offline`);
  }
});

test("classifyError: an HTTP status becomes 'server' and carries the status", () => {
  const err = Object.assign(new Error("Cannot download"), { statusCode: 503 });
  const out = classifyError(err);
  assert.strictEqual(out.code, "server");
  assert.strictEqual(out.httpStatus, 503);
});

// The library's own HttpError for a feed that answered: a multi-line message
// whose first line is "<status> <reason phrase>", with statusCode set.
function libraryHttpError(statusCode, statusMessage) {
  const { createHttpError } = require("builder-util-runtime");
  return createHttpError({ statusCode, statusMessage, headers: { server: "edge" } }, { url: "/latest-mac.yml" });
}

// The library's own error for a request whose socket went idle before any
// response arrived (HttpExecutor.addTimeOutHandler).
function libraryRequestTimeout() {
  const { HttpExecutor } = require("builder-util-runtime");
  let raised;
  const request = {
    on: (_event, onSocket) => onSocket({ setTimeout: (_ms, fire) => fire() }),
    abort: () => {},
  };
  HttpExecutor.prototype.addTimeOutHandler.call(null, request, (err) => { raised = err; }, 1);
  return raised;
}

test("classifyError: a feed that answered 504 or 408 is 'server' with its status, not 'offline'", () => {
  for (const [status, reason] of [[504, "Gateway Timeout"], [408, "Request Timeout"]]) {
    const out = classifyError(libraryHttpError(status, reason));
    assert.deepStrictEqual(out, { code: "server", detail: `${status} ${reason}`, httpStatus: status });
  }
});

// The library's own error for an installer download that answered with a
// status (HttpExecutor.doDownload): the status is in the message only.
function libraryDownloadError(statusCode, statusMessage) {
  const { HttpExecutor } = require("builder-util-runtime");
  let raised;
  const executor = Object.create(HttpExecutor.prototype);
  executor.createRequest = (_options, onResponse) => {
    onResponse({ statusCode, statusMessage });
    return { on: () => {}, end: () => {} };
  };
  executor.doDownload(
    { protocol: "https:", hostname: "download.example", path: "/KiroCrew.dmg" },
    { callback: (err) => { raised = err; } },
    0,
  );
  return raised;
}

test("classifyError: an installer download that answered 504 or 408 is 'server' with its status", () => {
  for (const [status, reason] of [[504, "Gateway Timeout"], [408, "Request Timeout"]]) {
    const err = libraryDownloadError(status, reason);
    assert.ok(err instanceof Error && err.statusCode === undefined, "the library's download error has no statusCode");
    const out = classifyError(err);
    assert.strictEqual(out.code, "server");
    assert.strictEqual(out.httpStatus, status);
  }
});

test("classifyError: the library's request timeout, with no response, stays 'offline'", () => {
  const err = libraryRequestTimeout();
  assert.ok(err instanceof Error, "the library raised an error for the idle socket");
  assert.strictEqual(classifyError(err).code, "offline");
});

test("classifyError: a local step that timed out with no status and no network code is 'unknown'", () => {
  assert.strictEqual(classifyError(new Error("installer helper timed out after 900 s")).code, "unknown");
});

test("classifyError: a status under 'status' is read like 'statusCode'; a string status is not", () => {
  assert.deepStrictEqual(classifyError(Object.assign(new Error("504 Gateway Timeout"), { status: 504 })), {
    code: "server",
    detail: "504 Gateway Timeout",
    httpStatus: 504,
  });
  assert.strictEqual(classifyError(Object.assign(new Error("504 Gateway Timeout"), { statusCode: "504" })).code, "unknown");
  assert.strictEqual(classifyError(Object.assign(new Error("socket hang up"), { code: "ECONNRESET", statusCode: 502 })).code, "server");
});

test("classifyError: the channel and checksum signals still win over a status", () => {
  const checksum = Object.assign(new Error("sha512 checksum mismatch"), { statusCode: 504 });
  assert.strictEqual(classifyError(checksum).code, "integrity");
  const channel = Object.assign(new Error("Cannot find channel"), { code: "ERR_UPDATER_CHANNEL_FILE_NOT_FOUND", statusCode: 504 });
  assert.strictEqual(classifyError(channel).code, "no-release");
});

test("classifyError: a missing app-update.yml is 'misconfigured'", () => {
  // This is the exact failure the build.publish fix prevents; if it ever
  // regresses, the user should be told to reinstall, not shown an ENOENT path.
  const err = Object.assign(new Error("ENOENT: no such file or directory, open '/a/app-update.yml'"), {
    code: "ENOENT",
  });
  assert.strictEqual(classifyError(err).code, "misconfigured");
});

test("classifyError: detail is the FIRST LINE ONLY and length-capped", () => {
  // electron-updater HttpErrors are multi-line dumps; a settings panel must not
  // render a stack trace.
  const err = new Error(`first line\nsecond line\n${"x".repeat(500)}`);
  const { detail } = classifyError(err);
  assert.strictEqual(detail, "first line");
  const long = classifyError(new Error("y".repeat(500)));
  assert.ok(long.detail.length <= 200, `detail was ${long.detail.length} chars`);
});

test("classifyError: an unrecognised failure is 'unknown' (never throws)", () => {
  assert.strictEqual(classifyError(new Error("weird")).code, "unknown");
  assert.strictEqual(classifyError(undefined).code, "unknown");
  assert.strictEqual(classifyError("a string").code, "unknown");
});

// --------------------------------------------------------------------------
// Phase routing: which stage failed must reach the renderer, or a download
// failure is labelled as a check failure and the update card is unmounted.
// --------------------------------------------------------------------------

function makeDeps({ appVersion = "1.0.0" } = {}) {
  const calls = { setFeedURL: [], checkForUpdates: 0, downloadUpdate: 0, quitAndInstall: [] };
  const handlers = {};
  const states = [];
  const autoUpdater = {
    setFeedURL: (o) => calls.setFeedURL.push(o),
    checkForUpdates: async () => { calls.checkForUpdates += 1; },
    downloadUpdate: async () => { calls.downloadUpdate += 1; },
    quitAndInstall: (...a) => calls.quitAndInstall.push(a),
    on: (ev, fn) => { handlers[ev] = fn; },
  };
  const deps = {
    app: {
      isPackaged: true,
      getVersion: () => appVersion,
      once: () => {},
      removeListener: () => {},
      exit: () => {},
    },
    autoUpdater,
    dialog: { showMessageBox: async () => ({ response: 1 }) },
    Notification: function () { return { show: () => {} }; },
    getFlavor: () => "stable",
    stopGateway: async () => {},
    osPlatform: "darwin",
    feedBase: "https://cdn.example.dev/feed",
    onUpdateState: (s) => states.push(s),
    log: { info: () => {}, warn: () => {}, error: () => {} },
  };
  return { deps, calls, states, emit: (ev, p) => handlers[ev] && handlers[ev](p) };
}

test("a check failure is emitted with phase 'check'", async () => {
  const { deps, states } = makeDeps();
  deps.autoUpdater.checkForUpdates = async () => { throw Object.assign(new Error("nope"), { code: "ENOTFOUND" }); };
  const u = initAutoUpdate(deps);
  await u.check();
  const err = states.find((s) => s.state === "error");
  assert.ok(err, "a failure must surface");
  assert.strictEqual(err.phase, "check");
  assert.strictEqual(err.code, "offline");
});

test("a download failure is emitted with phase 'download' AND the pending version", async () => {
  // The version is what lets the UI keep the card on screen for a retry
  // instead of dropping the version the user just consented to.
  const { deps, states, emit } = makeDeps({ appVersion: "1.0.0" });
  deps.autoUpdater.downloadUpdate = async () => { throw Object.assign(new Error("boom"), { statusCode: 502 }); };
  const u = initAutoUpdate(deps);
  await u.check();
  emit("update-available", { version: "1.1.0" });
  await u.download();
  const err = states.find((s) => s.state === "error");
  assert.ok(err);
  assert.strictEqual(err.phase, "download");
  assert.strictEqual(err.code, "server");
  assert.strictEqual(err.httpStatus, 502);
  assert.strictEqual(err.version, "1.1.0", "must report the version being downloaded, not the running one");
});

test("the library's error event is attributed to the phase in flight", async () => {
  const { deps, states, emit } = makeDeps();
  const pending = [];
  deps.autoUpdater.downloadUpdate = () => new Promise((r) => pending.push(r));
  const u = initAutoUpdate(deps);
  await u.check();
  emit("update-available", { version: "1.1.0" });
  u.download(); // leave the download in flight
  // The manual download click re-confirms the feed before spending the transfer, so
  // let that bounded check settle -- `downloading` is set once it hands off, and this
  // test is about attribution AFTER that point, not about the gate.
  await new Promise((r) => setImmediate(r));
  states.length = 0;
  emit("error", Object.assign(new Error("mid-download"), { code: "ECONNRESET" }));
  const err = states.find((s) => s.state === "error");
  assert.ok(err);
  assert.strictEqual(err.phase, "download", "a mid-download failure must NOT be reported as a check failure");
  pending.forEach((r) => r());
});

test("the library's error event outside a download is attributed to 'check'", () => {
  const { deps, states, emit } = makeDeps();
  initAutoUpdate(deps);
  states.length = 0;
  emit("error", new Error("idle failure"));
  const err = states.find((s) => s.state === "error");
  assert.ok(err);
  assert.strictEqual(err.phase, "check");
});

test("emitted failures never carry multi-line library text", async () => {
  const { deps, states } = makeDeps();
  deps.autoUpdater.checkForUpdates = async () => {
    throw new Error("HttpError: 404\n  url: https://example/feed\n  headers: {...}");
  };
  const u = initAutoUpdate(deps);
  await u.check();
  const err = states.find((s) => s.state === "error");
  assert.ok(err);
  assert.ok(!err.message.includes("\n"), `message leaked newlines: ${JSON.stringify(err.message)}`);
});

// ---------------------------------------------------------------------------
// Manual-reinstall escape hatch.
//
// When an update downloads but will not APPLY, the card otherwise re-offers the
// same update forever with no way out. The permalink is resolved in the main
// process because the renderer has no trustworthy platform value.
// ---------------------------------------------------------------------------

const { manualDownloadUrl, DOWNLOAD_BASE } = require("../auto-update");

test("manualDownloadUrl: per-platform artifact on the byte host", () => {
  assert.strictEqual(
    manualDownloadUrl("nightly", "darwin"),
    `${DOWNLOAD_BASE}/desktop/nightly/latest/KiroCrew.dmg`,
  );
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "x64"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-x86_64.AppImage`,
  );
  assert.strictEqual(
    manualDownloadUrl("insider", "darwin"),
    `${DOWNLOAD_BASE}/desktop/insider/latest/KiroCrew.dmg`,
  );
  assert.strictEqual(
    manualDownloadUrl("nightly", "win32", "x64"),
    `${DOWNLOAD_BASE}/desktop/nightly/latest/KiroCrew-Setup.exe`,
  );
});

test("manualDownloadUrl: Windows publishes x64 on every known channel", () => {
  // The published basename is publish-windows.yml's contract.
  assert.strictEqual(
    manualDownloadUrl("insider", "win32", "x64"),
    `${DOWNLOAD_BASE}/desktop/insider/latest/KiroCrew-Setup.exe`,
  );
  // Stable publishes too, by promoting the verified bundle's installer rather
  // than rebuilding. Windows carries no channel restriction of its own.
  assert.strictEqual(
    manualDownloadUrl("stable", "win32", "x64"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-Setup.exe`,
  );
  // An unknown channel still yields nothing: a link there would be a 404, and
  // offering nothing beats offering a dead link.
  assert.strictEqual(manualDownloadUrl("experimental", "win32", "x64"), null);
  // Only x64 is built; arm64 has no lane and no feed entry, so no link either.
  assert.strictEqual(manualDownloadUrl("insider", "win32", "arm64"), null);
  assert.strictEqual(manualDownloadUrl("insider", "win32", "ia32"), null);
  // The arch gate is Windows-specific: the other platforms are unaffected.
  assert.strictEqual(
    manualDownloadUrl("stable", "darwin"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew.dmg`,
  );
});

test("manualDownloadUrl: Linux picks the AppImage for the running arch", () => {
  // The published basenames are publish-linux.yml's contract. Handing an ARM
  // user the x86_64 AppImage produces "cannot execute binary file" -- the exact
  // dead end this link exists to escape.
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "arm64"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-aarch64.AppImage`,
  );
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "x64"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-x86_64.AppImage`,
  );
  // The mac DMG is universal, so darwin must ignore the arch entirely.
  assert.strictEqual(
    manualDownloadUrl("stable", "darwin", "arm64"),
    manualDownloadUrl("stable", "darwin", "x64"),
  );
});

test("manualDownloadUrl: the link matches the format they installed", () => {
  // A package install's escape hatch must hand back the SAME format. Offering an
  // AppImage to someone whose files are managed by dpkg/rpm creates a second,
  // unmanaged install beside the first instead of repairing it -- and the
  // package manager then knows nothing about the copy they actually run.
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "x64", "deb"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-x86_64.deb`,
  );
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "arm64", "rpm"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-aarch64.rpm`,
  );
  // No format, or one we do not publish, falls back to the AppImage rather than
  // inventing an extension no lane serves.
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "x64", ""),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-x86_64.AppImage`,
  );
  assert.strictEqual(
    manualDownloadUrl("stable", "linux", "x64", "pacman"),
    `${DOWNLOAD_BASE}/desktop/stable/latest/KiroCrew-x86_64.AppImage`,
  );
});

test("manualDownloadUrl: null wherever there is no publish lane", () => {
  // A dev build has no channel lane -- offering a 404 is worse than offering
  // nothing.
  assert.strictEqual(manualDownloadUrl("dev", "darwin"), null);
  assert.strictEqual(manualDownloadUrl("", "darwin"), null);
  assert.strictEqual(manualDownloadUrl(undefined, undefined), null);
  // A Linux arch with no published AppImage returns null rather than guessing
  // x86_64: a wrong-arch binary is a worse answer than no link.
  assert.strictEqual(manualDownloadUrl("stable", "linux", "armv7l"), null);
  assert.strictEqual(manualDownloadUrl("stable", "linux", "ia32"), null);
});

test("manualDownloadUrl: points at the same CDN the updater pulls from", () => {
  // A manual reinstall must land on identical artifacts, not a different host.
  assert.match(manualDownloadUrl("nightly", "darwin"), /^https:\/\/download\.crew\.kiro\.dev\//);
});
