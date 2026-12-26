// The Linux desktop update's signed manifest (runtime/update/linux-manifest.js):
// what the verifier accepts and refuses, that the feed lane stages a Linux
// download only on an accepted verdict, and that macOS and Windows never ask.

const { test } = require("node:test");
const assert = require("node:assert");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const {
  verifyLinuxUpdate,
  FEED_FIELD,
  SCHEMA,
  ALGORITHM,
  PINNED_PUBLIC_KEY_PEM,
} = require("../runtime/update/linux-manifest");
const { initAutoUpdate } = require("../auto-update");
const { makeDeps } = require("./auto-update-test-helpers");

const REPO_ROOT = path.resolve(__dirname, "..", "..", "..");

// 2048 bits keeps the suite fast; the verifier reads whatever RSA key it pins.
function makeKey() {
  return crypto.generateKeyPairSync("rsa", {
    modulusLength: 2048,
    publicKeyEncoding: { type: "spki", format: "pem" },
    privateKeyEncoding: { type: "pkcs8", format: "pem" },
  });
}
const KEY = makeKey();
const OTHER_KEY = makeKey();

function keyIdOf(pem) {
  const der = crypto.createPublicKey(pem).export({ type: "spki", format: "der" });
  return `sha256:${crypto.createHash("sha256").update(der).digest("hex")}`;
}

function tempFile(t, bytes) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "linux-manifest-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = path.join(dir, "KiroCrew-x86_64.deb");
  fs.writeFileSync(file, bytes);
  return file;
}

/** A feed entry and its downloaded file, signed by `signer` (KEY by default). */
function signedUpdate(t, { bytes = Buffer.from("genuine package bytes"), signer = KEY, fields = {} } = {}) {
  const file = tempFile(t, bytes);
  const manifest = {
    algorithm: ALGORITHM,
    arch: "x64",
    file_name: "KiroCrew-x86_64.deb",
    format: "deb",
    key_id: keyIdOf(signer.publicKey),
    schema: SCHEMA,
    sha512: crypto.createHash("sha512").update(bytes).digest("base64"),
    size: bytes.length,
    version: "1.1.0",
    ...fields,
  };
  const payload = Buffer.from(`${JSON.stringify(manifest)}\n`);
  const signature = crypto.sign("sha256", payload, { key: signer.privateKey, padding: crypto.constants.RSA_PKCS1_PADDING });
  return {
    file,
    info: {
      version: "1.1.0",
      downloadedFile: file,
      [FEED_FIELD]: { payload: payload.toString("base64"), signature: signature.toString("base64") },
    },
  };
}

const verify = (info, extra = {}) => verifyLinuxUpdate({ info, arch: "x64", format: "deb", publicKeyPem: KEY.publicKey, ...extra });

test("the embedded key is the committed release key, byte for byte", () => {
  const committed = fs.readFileSync(path.join(REPO_ROOT, "packaging", "signing", "cli-manifest-public.pem"), "utf8");
  assert.strictEqual(PINNED_PUBLIC_KEY_PEM, committed);
});

test("a manifest the key signed, over the bytes on disk, is accepted", async (t) => {
  const { info } = signedUpdate(t);
  assert.deepStrictEqual(await verify(info), { ok: true });
});

test("a downloaded file that differs from the manifest is refused", async (t) => {
  const { info, file } = signedUpdate(t);
  fs.writeFileSync(file, Buffer.from("attacker package bytes"));
  const verdict = await verify(info);
  assert.strictEqual(verdict.ok, false);
  assert.match(verdict.reason, /does not match/);
});

test("a file of the right size with other bytes is refused", async (t) => {
  const { info, file } = signedUpdate(t);
  fs.writeFileSync(file, Buffer.from("GENUINE package bytes"));
  assert.strictEqual((await verify(info)).ok, false);
});

test("a manifest edited after signing is refused", async (t) => {
  const { info } = signedUpdate(t);
  const evil = Buffer.from("attacker package bytes");
  const payload = JSON.parse(Buffer.from(info[FEED_FIELD].payload, "base64").toString("utf8"));
  payload.sha512 = crypto.createHash("sha512").update(evil).digest("base64");
  payload.size = evil.length;
  info[FEED_FIELD].payload = Buffer.from(`${JSON.stringify(payload)}\n`).toString("base64");
  fs.writeFileSync(info.downloadedFile, evil);
  const verdict = await verify(info);
  assert.strictEqual(verdict.ok, false);
  assert.match(verdict.reason, /signature/);
});

test("a manifest signed by another key is refused", async (t) => {
  const { info } = signedUpdate(t, { signer: OTHER_KEY });
  const verdict = await verify(info);
  assert.strictEqual(verdict.ok, false);
  assert.match(verdict.reason, /signature/);
});

test("the pinned production key refuses a manifest signed by any test key", async (t) => {
  const { info } = signedUpdate(t);
  assert.strictEqual((await verifyLinuxUpdate({ info, arch: "x64", format: "deb" })).ok, false);
});

test("a feed with no signed manifest is refused", async (t) => {
  const { info } = signedUpdate(t);
  delete info[FEED_FIELD];
  const verdict = await verify(info);
  assert.strictEqual(verdict.ok, false);
  assert.match(verdict.reason, /no signed manifest/);
});

test("a malformed manifest field is refused", async (t) => {
  for (const bad of [{ payload: "", signature: "" }, { payload: "!!", signature: "AA==" }, "text", null]) {
    const { info } = signedUpdate(t);
    info[FEED_FIELD] = bad;
    assert.strictEqual((await verify(info)).ok, false, JSON.stringify(bad));
  }
});

test("a genuine manifest for another version, arch, format or schema is refused", async (t) => {
  for (const fields of [{ version: "1.0.9" }, { arch: "arm64" }, { format: "rpm" }, { schema: "kirocrew-cli-artifact-manifest-v1" }, { key_id: "sha256:00" }]) {
    const { info } = signedUpdate(t, { fields });
    assert.strictEqual((await verify(info)).ok, false, JSON.stringify(fields));
  }
});

test("an LTS install takes only the LTS edition's signed build", async (t) => {
  const oss = signedUpdate(t);
  assert.strictEqual((await verify(oss.info, { channel: "lts" })).ok, false);
  const lts = signedUpdate(t, { fields: { file_name: "KiroCrew-LTS-x86_64.deb" } }); // brand-ok
  assert.deepStrictEqual(await verify(lts.info, { channel: "lts" }), { ok: true });
  assert.strictEqual((await verify(lts.info, { channel: "stable" })).ok, false);
});

test("a symlink in place of the downloaded file is refused", {
  skip: process.platform === "win32" && "Windows opens a file without O_NOFOLLOW, and installs no Linux update",
}, async (t) => {
  const { info, file } = signedUpdate(t);
  const link = `${file}.link`;
  fs.symlinkSync(file, link);
  info.downloadedFile = link;
  assert.strictEqual((await verify(info)).ok, false);
});

/** Let the lane's async verify settle. */
async function flush(times = 8) {
  for (let i = 0; i < times; i += 1) await new Promise((resolve) => setImmediate(resolve));
}

test("linux: a refused verdict stages nothing, installs nothing and reports an integrity error", async () => {
  const { deps, calls, emit, states, appOnce } = makeDeps({ osPlatform: "linux" });
  deps.linuxInstall = { kind: "package", format: "deb", appImagePath: "" };
  const asked = [];
  deps.verifyLinuxUpdate = async (args) => { asked.push(args); return { ok: false, reason: "no signed manifest" }; };
  const u = initAutoUpdate(deps);
  emit("update-downloaded", { version: "1.1.0", downloadedFile: "/x.deb" });
  await flush();
  assert.strictEqual(asked.length, 1);
  assert.strictEqual(asked[0].format, "deb");
  assert.ok(!states.some((s) => s.state === "downloaded"), "staged an unverified build");
  const err = states.find((s) => s.state === "error");
  assert.ok(err, "no error was reported");
  assert.strictEqual(err.code, "integrity");
  assert.strictEqual(err.phase, "download");
  assert.strictEqual(u.isReady(), false);
  assert.ok(!appOnce.some((o) => o.ev === "before-quit"), "armed an install on quit");
  await u.install();
  assert.strictEqual(calls.quitAndInstall.length, 0);
});

test("linux: an accepted verdict stages the build as before", async () => {
  const { deps, emit, states } = makeDeps({ osPlatform: "linux" });
  deps.linuxInstall = { kind: "appimage", format: "", appImagePath: "/tmp/KiroCrew.AppImage" };
  deps.probeAppImageWritable = () => true;
  const asked = [];
  deps.verifyLinuxUpdate = async (args) => { asked.push(args); return { ok: true }; };
  const u = initAutoUpdate(deps);
  emit("update-downloaded", { version: "1.1.0", downloadedFile: "/x.AppImage" });
  assert.strictEqual(u.isReady(), false, "staged before the verify finished");
  await flush();
  assert.strictEqual(asked[0].format, "appimage");
  assert.ok(states.some((s) => s.state === "downloaded"));
  assert.strictEqual(u.isReady(), true);
});

for (const osPlatform of ["darwin", "win32"]) {
  test(`${osPlatform}: the downloaded build is staged at once and never sent to the Linux check`, async () => {
    const { deps, emit, states } = makeDeps({ osPlatform });
    let asked = 0;
    deps.verifyLinuxUpdate = async () => { asked += 1; return { ok: false, reason: "must not be asked" }; };
    const u = initAutoUpdate(deps);
    emit("update-downloaded", { version: "1.1.0" });
    assert.strictEqual(u.isReady(), true);
    await flush(); // Windows offers it once it had its try at unpacking it (win-prepare.js)
    assert.strictEqual(asked, 0);
    assert.ok(states.some((s) => s.state === "downloaded"));
  });
}
