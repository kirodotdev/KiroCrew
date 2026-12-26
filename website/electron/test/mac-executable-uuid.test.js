"use strict";

// #54375: the packed macOS app's executables must not keep Electron's LC_UUIDs.

const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const pkg = require("../package.json");
const { readMachO, rewriteUuids } = require("../scripts/mac-executable-uuid.js");

const PRODUCT = "KiroCrew"; // brand-ok: build.productName, the bundle name
const ARM64 = 0x0100000c;
const X86_64 = 0x01000007;
// The prebuilt Electron UUIDs the issue found in Kiro Crew, Docker Desktop and Etcher.
const ELECTRON_ARM64 = "4c4c447a55553144a1216e56c3462d63";
const ELECTRON_X86_64 = "4c4c440b55553144a161f75c64cbc7ae";

const PAGE = 1024;
const CODE = 4096;
const HASHES_AT = CODE + 20 + 64; // superblob header + index, CodeDirectory header

// A little-endian 64-bit Mach-O slice: 4 KiB of code holding LC_SOURCE_VERSION
// and LC_UUID, plus, when signed, LC_CODE_SIGNATURE and an ad-hoc signature
// shaped like the linker's: one SHA-256 CodeDirectory with a hash per 1 KiB page.
function thin(cputype, uuidHex, { signed = false } = {}) {
  const buf = Buffer.alloc(CODE);
  buf.writeUInt32LE(0xfeedfacf, 0);
  buf.writeUInt32LE(cputype, 4);
  buf.writeUInt32LE(2, 12); // MH_EXECUTE
  buf.writeUInt32LE(signed ? 3 : 2, 16); // ncmds
  buf.writeUInt32LE(16 + 24 + (signed ? 16 : 0), 20);
  buf.writeUInt32LE(0x2a, 32); // LC_SOURCE_VERSION
  buf.writeUInt32LE(16, 36);
  buf.writeUInt32LE(0x1b, 48); // LC_UUID
  buf.writeUInt32LE(24, 52);
  Buffer.from(uuidHex, "hex").copy(buf, 56);
  buf.fill(0xab, 1024); // stands in for code: must survive untouched
  if (!signed) return buf;

  const slots = CODE / PAGE;
  const cd = Buffer.alloc(64 + slots * 32);
  cd.writeUInt32BE(0xfade0c02, 0);
  cd.writeUInt32BE(cd.length, 4);
  cd.writeUInt32BE(0x20400, 8);
  cd.writeUInt32BE(0x20002, 12); // adhoc | linker-signed
  cd.writeUInt32BE(64, 16); // hashOffset
  cd.writeUInt32BE(44, 20); // identOffset
  cd.writeUInt32BE(slots, 28);
  cd.writeUInt32BE(CODE, 32); // codeLimit
  cd.writeUInt8(32, 36);
  cd.writeUInt8(2, 37); // SHA-256
  cd.writeUInt8(10, 39); // log2(PAGE)
  cd.write(PRODUCT, 44);
  const blob = Buffer.alloc(20 + cd.length);
  blob.writeUInt32BE(0xfade0cc0, 0);
  blob.writeUInt32BE(blob.length, 4);
  blob.writeUInt32BE(1, 8);
  blob.writeUInt32BE(20, 16);
  cd.copy(blob, 20);
  buf.writeUInt32LE(0x1d, 72); // LC_CODE_SIGNATURE
  buf.writeUInt32LE(16, 76);
  buf.writeUInt32LE(CODE, 80); // dataoff
  buf.writeUInt32LE(blob.length, 84);
  const out = Buffer.concat([buf, blob]);
  for (let i = 0; i < slots; i++) pageHash(out, i).copy(out, HASHES_AT + i * 32);
  return out;
}

function pageHash(slice, i) {
  return crypto.createHash("sha256").update(slice.subarray(i * PAGE, (i + 1) * PAGE)).digest();
}

// The page hashes a signed slice's CodeDirectory records.
function pageHashes(slice) {
  return Array.from({ length: CODE / PAGE }, (_, i) =>
    Buffer.from(slice.subarray(HASHES_AT + i * 32, HASHES_AT + (i + 1) * 32)),
  );
}

function assertPageHashesTrue(slice, label) {
  pageHashes(slice).forEach((h, i) => assert.deepEqual(h, pageHash(slice, i), `${label} page ${i}`));
}

function fat(...parts) {
  const head = Buffer.alloc(CODE);
  head.writeUInt32BE(0xcafebabe, 0);
  head.writeUInt32BE(parts.length, 4);
  let offset = CODE;
  const body = parts.map((part, i) => {
    const at = 8 + i * 20;
    head.writeUInt32BE(part.readUInt32LE(4), at);
    head.writeUInt32BE(offset, at + 8);
    head.writeUInt32BE(part.length, at + 12);
    head.writeUInt32BE(12, at + 16);
    const padded = Buffer.alloc(Math.ceil(part.length / CODE) * CODE);
    part.copy(padded);
    offset += padded.length;
    return padded;
  });
  return Buffer.concat([head, ...body]);
}

function uuidsOf(file) {
  const buf = fs.readFileSync(file);
  return readMachO(buf).flatMap((slice) => slice.uuids.map((at) => buf.toString("hex", at, at + 16)));
}

// A packed app as electron-builder leaves it: Electron's executables, renamed.
function makeApp(appOutDir) {
  const app = path.join(appOutDir, `${PRODUCT}.app`);
  const main = path.join(app, "Contents", "MacOS", PRODUCT);
  const helper = path.join(
    app, "Contents", "Frameworks", `${PRODUCT} Helper (Renderer).app`,
    "Contents", "MacOS", `${PRODUCT} Helper (Renderer)`,
  );
  for (const file of [main, helper]) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
  }
  fs.writeFileSync(
    main,
    fat(thin(X86_64, ELECTRON_X86_64), thin(ARM64, ELECTRON_ARM64, { signed: true })),
  );
  fs.writeFileSync(helper, thin(ARM64, ELECTRON_ARM64, { signed: true }));
  fs.mkdirSync(path.join(app, "Contents", "Resources", "backend-dist"), { recursive: true });
  return { main, helper };
}

function afterPack(appOutDir, version = "0.17.0") {
  const hook = require(path.join("..", pkg.build.afterPack)).default;
  return hook({
    appOutDir,
    electronPlatformName: "darwin",
    packager: { appInfo: { id: pkg.build.appId, version, productFilename: PRODUCT } },
  });
}

describe("mac executable LC_UUID (#54375)", () => {
  it("the afterPack hook gives the main executable and helpers their own LC_UUIDs", async () => {
    const dist = fs.mkdtempSync(path.join(os.tmpdir(), "kc-uuid-"));
    try {
      const { main, helper } = makeApp(path.join(dist, "mac-arm64"));
      const before = fs.readFileSync(main);
      await afterPack(path.join(dist, "mac-arm64"));

      const mainUuids = uuidsOf(main);
      assert.equal(mainUuids.length, 2);
      assert.notEqual(mainUuids[0], ELECTRON_X86_64);
      assert.notEqual(mainUuids[1], ELECTRON_ARM64);
      assert.notEqual(mainUuids[0], mainUuids[1]);
      const [helperUuid] = uuidsOf(helper);
      assert.notEqual(helperUuid, ELECTRON_ARM64);
      assert.notEqual(helperUuid, mainUuids[1]);

      // Only each LC_UUID and the signed arm64 slice's first page hash changed.
      const after = fs.readFileSync(main);
      let diff = 0;
      for (let i = 0; i < after.length; i++) diff += after[i] !== before[i] ? 1 : 0;
      assert.ok(diff > 0 && diff <= 16 + 16 + 32, `${diff} bytes changed`);

      // The signed arm64 slice sits past the fat header, so its page hashes
      // are true only if the rewrite hashed its pages from slice.base.
      const arm = readMachO(after).find((s) => s.cputype === ARM64);
      assert.ok(arm.base > 0);
      assertPageHashesTrue(after.subarray(arm.base, arm.base + arm.size), "main arm64");
      assertPageHashesTrue(fs.readFileSync(helper), "helper");
    } finally {
      fs.rmSync(dist, { recursive: true, force: true });
    }
  });

  it("keeps a signed slice's page hashes true and changes only the page it touched", () => {
    const slice = thin(ARM64, ELECTRON_ARM64, { signed: true });
    const before = pageHashes(slice);
    rewriteUuids(slice, "seed");
    const after = pageHashes(slice);
    after.forEach((h, i) => assert.deepEqual(h, pageHash(slice, i), `page ${i}`));
    assert.notDeepEqual(after[0], before[0]);
    assert.deepEqual(after.slice(1), before.slice(1));
  });

  it("derives the same UUIDs from the same build and new ones for a new version", async () => {
    const dist = fs.mkdtempSync(path.join(os.tmpdir(), "kc-uuid-"));
    try {
      const pack = async (name, version) => {
        const { main } = makeApp(path.join(dist, name, "mac-arm64"));
        await afterPack(path.join(dist, name, "mac-arm64"), version);
        return uuidsOf(main);
      };
      const once = await pack("a", "0.17.0");
      const again = await pack("b", "0.17.0");
      const next = await pack("c", "0.17.1");
      assert.deepEqual(once, again);
      assert.notEqual(once[0], next[0]);
      assert.notEqual(once[1], next[1]);
    } finally {
      fs.rmSync(dist, { recursive: true, force: true });
    }
  });

  it("leaves the universal temp packs to the merged app", async () => {
    const dist = fs.mkdtempSync(path.join(os.tmpdir(), "kc-uuid-"));
    try {
      const { main } = makeApp(path.join(dist, "mac-universal-arm64-temp"));
      await afterPack(path.join(dist, "mac-universal-arm64-temp"));
      assert.deepEqual(uuidsOf(main), [ELECTRON_X86_64, ELECTRON_ARM64]);
    } finally {
      fs.rmSync(dist, { recursive: true, force: true });
    }
  });

  it("refuses a file that is not a Mach-O", () => {
    assert.throws(() => rewriteUuids(Buffer.alloc(64), "seed"), /not a Mach-O/);
  });

  it("names the executable that failed the rewrite", async () => {
    const dist = fs.mkdtempSync(path.join(os.tmpdir(), "kc-uuid-"));
    try {
      const { helper } = makeApp(path.join(dist, "mac-arm64"));
      fs.writeFileSync(helper, Buffer.alloc(64));
      const rel = path.join(
        "Contents", "Frameworks", `${PRODUCT} Helper (Renderer).app`,
        "Contents", "MacOS", `${PRODUCT} Helper (Renderer)`,
      );
      await assert.rejects(afterPack(path.join(dist, "mac-arm64")), (err) => {
        assert.ok(err.message.startsWith(`${rel}: `), err.message);
        assert.match(err.message, /not a Mach-O/);
        return true;
      });
    } finally {
      fs.rmSync(dist, { recursive: true, force: true });
    }
  });
});
