"use strict";

// The desktop agent's face on the menu bar item (runtime/desktop-agent/
// tray-face.js): each face puts its own template image and tooltip on the
// item once, the same face again changes nothing, a tray made again gets the
// face again, and nothing changes off macOS. Also the images: one pair per
// face at 18 and 36 px, black on transparent as a template image must be,
// `rest` the item's own `trayTemplate.png`, all of them packaged.

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const zlib = require("node:zlib");

const {
  createTrayFace, reportedTrayFace, trayFaceTooltip, trayFaceFile, TRAY_FACES,
} = require("../runtime/desktop-agent/tray-face");
const { fakeNativeImage, fakeTray, faceOfImage } = require("./desktop-agent-test-helpers");

const ROOT = path.join(__dirname, "..");
const DIR = "/virtual/electron";

function faceOwner({ platform = "darwin", tray = fakeTray(), empty } = {}) {
  const menuBar = { tray };
  const images = fakeNativeImage({ empty });
  const lines = [];
  const owner = createTrayFace({
    getTray: () => menuBar.tray, nativeImage: images, dir: DIR, platform, appName: "Kiro Crew", log: (line) => lines.push(line),
  });
  return { owner, menuBar, images, lines };
}

test("the faces are a closed list that holds rest", () => {
  assert.ok(TRAY_FACES.length > 0, "the list is not empty");
  assert.ok(TRAY_FACES.includes("rest"), "rest is the face for anything unknown");
  assert.equal(new Set(TRAY_FACES).size, TRAY_FACES.length, "no face twice");
  assert.equal(Object.isFrozen(TRAY_FACES), true);
});

test("a reported face is one of the list, else rest", () => {
  for (const face of TRAY_FACES) assert.equal(reportedTrayFace(face), face);
  for (const value of [undefined, null, "", "Working", "working", "Done", "idle", 1, true, {}, ["done"]]) {
    assert.equal(reportedTrayFace(value), "rest", String(value));
  }
});

test("each face names itself in the tooltip, after the app's name", () => {
  const words = new Set();
  for (const face of TRAY_FACES) {
    const tip = trayFaceTooltip("Kiro Crew", face);
    if (face === "rest") {
      assert.equal(tip, "Kiro Crew", "rest is the app's name alone");
      continue;
    }
    assert.ok(tip.startsWith("Kiro Crew: "), `${face}: ${tip}`);
    const word = tip.slice("Kiro Crew: ".length);
    assert.ok(word.trim().length > 0, `${face} has words`);
    words.add(word);
  }
  assert.equal(words.size, TRAY_FACES.length - 1, "no two faces say the same");
  assert.equal(trayFaceTooltip("Kiro Crew", "done"), "Kiro Crew: Done");
  assert.equal(trayFaceTooltip("Kiro Crew", "notdone"), "Kiro Crew: Not done");
  assert.equal(trayFaceTooltip("Kiro Crew", "needs"), "Kiro Crew: Needs you");
  assert.equal(trayFaceTooltip("Kiro Crew", "mic"), "Kiro Crew: Microphone on");
  assert.equal(trayFaceTooltip("Kiro Crew Nightly", "done"), "Kiro Crew Nightly: Done");
  assert.equal(trayFaceTooltip("Kiro Crew", "other"), "Kiro Crew");
});

test("each face sets its template image and its tooltip once", () => {
  const { owner, menuBar, images } = faceOwner();
  for (const face of TRAY_FACES) {
    assert.equal(owner.apply(face), true, face);
    assert.equal(owner.apply(face), false, `${face} again is a no-op`);
  }
  const tray = menuBar.tray;
  assert.deepEqual(tray.images.map(faceOfImage), [...TRAY_FACES]);
  assert.deepEqual(tray.images, TRAY_FACES.map((face) => `${DIR}/${trayFaceFile(face)}`));
  assert.deepEqual(tray.tips, TRAY_FACES.map((face) => trayFaceTooltip("Kiro Crew", face)));
  // Each image is loaded once, as a template image AppKit recolors.
  assert.deepEqual(images.loads, tray.images);
  owner.apply(TRAY_FACES[0]);
  assert.equal(images.loads.length, TRAY_FACES.length, "a face shown before is not loaded again");
});

test("an unknown face shows rest", () => {
  const { owner, menuBar } = faceOwner();
  owner.apply("done");
  for (const value of [undefined, "Done", "working", 3, null]) owner.apply(value);
  assert.deepEqual(menuBar.tray.images.map(faceOfImage), ["done", "rest"]);
});

test("a tray made again gets the face again; with the item off nothing is set", () => {
  const { owner, menuBar } = faceOwner();
  owner.apply("done");
  const first = menuBar.tray;
  menuBar.tray = null;
  assert.equal(owner.apply("done"), false, "no item, nothing to set");
  menuBar.tray = fakeTray();
  assert.equal(owner.apply("done"), true, "the new item gets the face");
  assert.deepEqual(menuBar.tray.images.map(faceOfImage), ["done"]);
  assert.deepEqual(menuBar.tray.tips, ["Kiro Crew: Done"]);
  assert.deepEqual(first.images.map(faceOfImage), ["done"], "the old item is left alone");
  // A destroyed item is no item.
  menuBar.tray.destroyed = true;
  assert.equal(owner.apply("notdone"), false);
});

test("nothing changes off macOS", () => {
  for (const platform of ["linux", "win32"]) {
    const { owner, menuBar, images } = faceOwner({ platform });
    for (const face of TRAY_FACES) assert.equal(owner.apply(face), false, `${platform} ${face}`);
    assert.deepEqual(menuBar.tray.images, []);
    assert.deepEqual(menuBar.tray.tips, []);
    assert.deepEqual(images.loads, []);
  }
});

test("an item that cannot be read or set changes nothing and never throws", () => {
  const lines = [];
  const throwing = createTrayFace({
    getTray: () => { throw new Error("tray gone"); }, nativeImage: fakeNativeImage(), dir: DIR, platform: "darwin",
  });
  assert.equal(throwing.apply("done"), false);
  const broken = fakeTray();
  broken.setImage = () => { throw new Error("no image"); };
  const owner = createTrayFace({
    getTray: () => broken, nativeImage: fakeNativeImage(), dir: DIR, platform: "darwin", log: (line) => lines.push(line),
  });
  assert.equal(owner.apply("done"), false);
  assert.ok(lines.some((line) => line.includes("face done failed")));
});

test("an image that did not load changes nothing and is tried again on the next apply", () => {
  let missing = true;
  const { owner, menuBar, images, lines } = faceOwner({ empty: (file) => missing && file.endsWith(trayFaceFile("notdone")) });
  assert.equal(owner.apply("notdone"), false, "not shown");
  assert.deepEqual(menuBar.tray.images, []);
  assert.deepEqual(menuBar.tray.tips, [], "no tooltip for a face the item does not show");
  assert.ok(lines.some((line) => line.includes("did not load")));
  assert.equal(owner.apply("notdone"), false, "still missing, still not shown");
  missing = false;
  assert.equal(owner.apply("notdone"), true, "the same face again, once it loads");
  assert.deepEqual(menuBar.tray.images.map(faceOfImage), ["notdone"]);
  assert.deepEqual(menuBar.tray.tips, ["Kiro Crew: Not done"]);
  assert.equal(images.loads.length, 3, "read again each time until it loads");
});

// --- the images ---------------------------------------------------------------

/** Decode an 8-bit RGBA PNG of any of the five row filters into its pixels. */
function decodePng(file) {
  const buf = fs.readFileSync(file);
  assert.equal(buf.readUInt32BE(0), 0x89504e47, `${file}: not a PNG`);
  let off = 8;
  let width = 0;
  let height = 0;
  const idat = [];
  while (off < buf.length) {
    const len = buf.readUInt32BE(off);
    const tag = buf.toString("ascii", off + 4, off + 8);
    const data = buf.subarray(off + 8, off + 8 + len);
    if (tag === "IHDR") {
      width = data.readUInt32BE(0);
      height = data.readUInt32BE(4);
      assert.equal(data[8], 8, `${file}: bit depth must be 8`);
      assert.equal(data[9], 6, `${file}: color type must be RGBA`);
      assert.equal(data[12], 0, `${file}: must be non-interlaced`);
    } else if (tag === "IDAT") {
      idat.push(data);
    }
    off += 12 + len;
  }
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const stride = width * 4;
  assert.equal(raw.length, (stride + 1) * height, `${file}: unexpected scanline data`);
  const out = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) {
    const filter = raw[y * (stride + 1)];
    for (let x = 0; x < stride; x++) {
      const byte = raw[y * (stride + 1) + 1 + x];
      const left = x >= 4 ? out[y * stride + x - 4] : 0;
      const up = y > 0 ? out[(y - 1) * stride + x] : 0;
      const corner = x >= 4 && y > 0 ? out[(y - 1) * stride + x - 4] : 0;
      let base = 0;
      if (filter === 1) base = left;
      else if (filter === 2) base = up;
      else if (filter === 3) base = (left + up) >> 1;
      else if (filter === 4) {
        const p = left + up - corner;
        const [pa, pb, pc] = [Math.abs(p - left), Math.abs(p - up), Math.abs(p - corner)];
        base = pa <= pb && pa <= pc ? left : pb <= pc ? up : corner;
      } else assert.equal(filter, 0, `${file}: row ${y} has an unknown filter`);
      out[y * stride + x] = (byte + base) & 0xff;
    }
  }
  return { width, height, pixels: out };
}

test("every face has its template image at 18 px and 36 px, black on transparent", () => {
  for (const face of TRAY_FACES) {
    const base = decodePng(path.join(ROOT, trayFaceFile(face)));
    const retina = decodePng(path.join(ROOT, trayFaceFile(face).replace(".png", "@2x.png")));
    assert.deepEqual([base.width, base.height], [18, 18], face);
    assert.deepEqual([retina.width, retina.height], [36, 36], `${face} @2x is exactly double`);
    for (const { width, pixels } of [base, retina]) {
      let strong = 0;
      for (let i = 0; i < pixels.length; i += 4) {
        if (pixels[i + 3] === 0) continue;
        assert.deepEqual([pixels[i], pixels[i + 1], pixels[i + 2]], [0, 0, 0], `${face} ${width}px pixel ${i / 4} is black`);
        if (pixels[i + 3] > 128) strong += 1;
      }
      // A template image is drawn from its alpha alone: the glyph must be there.
      assert.ok(strong >= Math.floor((pixels.length / 4) * 0.1), `${face} ${width}px has a glyph`);
    }
  }
});

test("rest is the item's own image, and every face's images are packaged", () => {
  assert.equal(trayFaceFile("rest"), "trayTemplate.png");
  assert.equal(fs.existsSync(path.join(ROOT, "agent-restTemplate.png")), false, "no copy of it");
  const files = require(path.join(ROOT, "package.json")).build.files;
  assert.ok(files.includes("runtime/desktop-agent/tray-face.js"));
  for (const face of TRAY_FACES) {
    for (const file of [trayFaceFile(face), trayFaceFile(face).replace(".png", "@2x.png")]) {
      assert.ok(files.includes(file), `${file} is packaged`);
    }
  }
});
