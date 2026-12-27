const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const { buildMenuTemplate, localPathForLink, selectedWebURL } = require("../context-menu");

const ORIGIN = "http://127.0.0.1:3210/";

/** deps for the link block: a recording clipboard + a set-membership probe. */
function mockDeps(overrides = {}) {
  const written = [];
  const probed = [];
  return {
    written,
    probed,
    deps: {
      appOrigin: ORIGIN,
      pathExists: (p) => {
        probed.push(p);
        return (overrides.existing || []).includes(p);
      },
      clipboard: { writeText: (t) => written.push(t) },
      ...(overrides.deps || {}),
    },
  };
}

function mockParams(overrides = {}) {
  const calls = { replaceMisspelling: [], addWord: [], copyImageAt: [] };
  const webContents = {
    replaceMisspelling: (w) => calls.replaceMisspelling.push(w),
    copyImageAt: (x, y) => calls.copyImageAt.push([x, y]),
    showDefinitionForSelection: () => {},
    session: { addWordToSpellCheckerDictionary: (w) => { calls.addWord.push(w); return true; } },
  };
  return {
    params: {
      misspelledWord: "",
      dictionarySuggestions: [],
      isEditable: false,
      editFlags: { canCut: true, canCopy: true, canPaste: true },
      selectionText: "",
      linkURL: "",
      ...overrides,
    },
    webContents,
    calls,
  };
}

describe("buildMenuTemplate", () => {
  it("1: misspelled word with 3 suggestions + editable", () => {
    const { params, webContents } = mockParams({
      misspelledWord: "teh",
      dictionarySuggestions: ["the", "tea", "ten"],
      isEditable: true,
    });
    const t = buildMenuTemplate(params, "darwin", webContents);
    assert.equal(t[0].label, "the");
    assert.equal(t[1].label, "tea");
    assert.equal(t[2].label, "ten");
    assert.equal(t[3].type, "separator");
    assert.equal(t[4].label, "Add to Dictionary");
    assert.equal(t[5].type, "separator");
    assert.equal(t[6].role, "cut");
  });

  it("2: misspelled word with empty suggestions", () => {
    const { params, webContents } = mockParams({ misspelledWord: "xyz", dictionarySuggestions: [], isEditable: true });
    const t = buildMenuTemplate(params, "darwin", webContents);
    assert.equal(t[0].label, "No suggestions");
    assert.equal(t[0].enabled, false);
    assert.equal(t[2].label, "Add to Dictionary");
  });

  it("3: misspelled word with >5 suggestions caps at 5", () => {
    const { params, webContents } = mockParams({
      misspelledWord: "wrng",
      dictionarySuggestions: ["a", "b", "c", "d", "e", "f", "g"],
    });
    const t = buildMenuTemplate(params, "darwin", webContents);
    const suggestions = t.filter((i) => i.click && i.label !== "Add to Dictionary");
    assert.equal(suggestions.length, 5);
  });

  it("4: editable field, no misspelling", () => {
    const { params, webContents } = mockParams({ isEditable: true });
    const t = buildMenuTemplate(params, "darwin", webContents);
    assert.equal(t[0].role, "cut");
    assert.equal(t[1].role, "copy");
    assert.equal(t[2].role, "paste");
    assert.equal(t[3].type, "separator");
    assert.equal(t[4].role, "selectAll");
    assert.ok(!t.some((i) => i.label === "Add to Dictionary"));
  });

  it("5: editable field, canPaste false", () => {
    const { params, webContents } = mockParams({
      isEditable: true,
      editFlags: { canCut: true, canCopy: true, canPaste: false },
    });
    const t = buildMenuTemplate(params, "darwin", webContents);
    const paste = t.find((i) => i.role === "paste");
    assert.equal(paste.enabled, false);
  });

  it("6: non-editable with selection on darwin", () => {
    const { params, webContents } = mockParams({ selectionText: "hello world" });
    const t = buildMenuTemplate(params, "darwin", webContents);
    assert.equal(t[0].role, "copy");
    assert.ok(t[1].label.startsWith("Look Up '"));
  });

  it("7: non-editable with selection on non-darwin", () => {
    const { params, webContents } = mockParams({ selectionText: "hello world" });
    const t = buildMenuTemplate(params, "linux", webContents);
    assert.equal(t.length, 1);
    assert.equal(t[0].role, "copy");
  });

  it("8: Look Up label truncates at 25 chars and replaces newlines", () => {
    const { params, webContents } = mockParams({ selectionText: "line one\nline two and more text that is very long" });
    const t = buildMenuTemplate(params, "darwin", webContents);
    const lookup = t.find((i) => i.label?.startsWith("Look Up"));
    assert.ok(lookup);
    assert.ok(!lookup.label.includes("\n"));
    const inner = lookup.label.slice("Look Up '".length, -1);
    assert.ok(inner.endsWith("\u2026"));
    assert.equal(inner.length, 26); // 25 + ellipsis
    assert.ok(!inner.includes("\n"));
  });

  it("8b: Look Up label collapses tabs and runs of spaces (not just newlines)", () => {
    const { params, webContents } = mockParams({ selectionText: "word\t\t with\n  lots   of   whitespace here" });
    const t = buildMenuTemplate(params, "darwin", webContents);
    const lookup = t.find((i) => i.label?.startsWith("Look Up"));
    assert.ok(lookup);
    // No runs of 2+ whitespace, no \t, no \n
    assert.ok(!/\s{2,}/.test(lookup.label));
    assert.ok(!lookup.label.includes("\t"));
  });

  it("9: no misspelling, not editable, no selection → empty", () => {
    const { params, webContents } = mockParams({});
    const t = buildMenuTemplate(params, "darwin", webContents);
    assert.equal(t.length, 0);
  });

  it("10: trailing separator is stripped", () => {
    const { params, webContents } = mockParams({ misspelledWord: "teh", dictionarySuggestions: ["the"] });
    const t = buildMenuTemplate(params, "darwin", webContents);
    assert.notEqual(t[t.length - 1].type, "separator");
  });

  it("suggestion click calls replaceMisspelling", () => {
    const { params, webContents, calls } = mockParams({
      misspelledWord: "teh",
      dictionarySuggestions: ["the"],
    });
    const t = buildMenuTemplate(params, "darwin", webContents);
    t[0].click();
    assert.deepEqual(calls.replaceMisspelling, ["the"]);
  });
});

describe("localPathForLink", () => {
  it("reads the bare path out of a dashboard-origin absolute-path link", () => {
    const exists = (p) => p === "/local/home/me/notes.md";
    assert.equal(
      localPathForLink("http://127.0.0.1:3210/local/home/me/notes.md", ORIGIN, exists),
      "/local/home/me/notes.md",
    );
  });

  it("percent-decodes the pathname before probing", () => {
    const seen = [];
    const exists = (p) => { seen.push(p); return p === "/tmp/my file.md"; };
    assert.equal(
      localPathForLink("http://127.0.0.1:3210/tmp/my%20file.md", ORIGIN, exists),
      "/tmp/my file.md",
    );
    assert.deepEqual(seen, ["/tmp/my file.md"]);
  });

  it("reads /api/file-raw?path= without probing the filesystem", () => {
    let probed = false;
    const exists = () => { probed = true; return false; };
    assert.equal(
      localPathForLink(
        "http://127.0.0.1:3210/api/file-raw?path=%2Fsrv%2Freport.md&v=3",
        ORIGIN,
        exists,
      ),
      "/srv/report.md",
    );
    assert.equal(probed, false);
  });

  it("strips the resolution slash off a Windows drive path", () => {
    const exists = (p) => p === "C:/Users/me/x.ts";
    assert.equal(
      localPathForLink("http://127.0.0.1:3210/C:/Users/me/x.ts", ORIGIN, exists),
      "C:/Users/me/x.ts",
    );
  });

  it("leaves a dashboard route alone (nothing on disk)", () => {
    assert.equal(localPathForLink("http://127.0.0.1:3210/schedule", ORIGIN, () => false), null);
    assert.equal(
      localPathForLink("http://127.0.0.1:3210/artifacts/foo", ORIGIN, () => false),
      null,
    );
  });

  it("never treats a cross-origin link as a path, even when it exists on disk", () => {
    assert.equal(localPathForLink("https://example.com/etc/passwd", ORIGIN, () => true), null);
  });

  it("is disabled without an origin or a probe", () => {
    assert.equal(localPathForLink("http://127.0.0.1:3210/tmp/x", "", () => true), null);
    assert.equal(localPathForLink("http://127.0.0.1:3210/tmp/x", ORIGIN, undefined), null);
  });

  it("refuses a host-naming UNC path WITHOUT probing (no outbound SMB auth)", () => {
    // `/%2Fevil/share` decodes to `//evil/share`; probing it would hand Windows
    // an outbound authentication attempt against the attacker's host.
    for (const link of [
      "http://127.0.0.1:3210/%2Fevil/share",
      "http://127.0.0.1:3210//evil/share",
      "http://127.0.0.1:3210/%5C%5Cevil%5Cshare",
      "http://127.0.0.1:3210/%2F%5Cevil/share",
    ]) {
      let probed = false;
      const exists = () => { probed = true; return true; };
      assert.equal(localPathForLink(link, ORIGIN, exists), null, link);
      assert.equal(probed, false, `${link} reached the filesystem`);
    }
  });

  it("refuses a UNC path declared in /api/file-raw?path= too", () => {
    let probed = false;
    const exists = () => { probed = true; return true; };
    for (const raw of ["%2F%2Fevil%2Fshare", "%5C%5Cevil%5Cshare"]) {
      assert.equal(
        localPathForLink(`http://127.0.0.1:3210/api/file-raw?path=${raw}`, ORIGIN, exists),
        null,
        raw,
      );
    }
    assert.equal(probed, false);
  });

  it("a single leading separator is still a normal path", () => {
    // The screen must not swallow the ordinary POSIX case it sits next to.
    const exists = (p) => p === "/evil/share";
    assert.equal(
      localPathForLink("http://127.0.0.1:3210/evil/share", ORIGIN, exists),
      "/evil/share",
    );
  });

  it("refuses a NUL and an over-long pathname without probing", () => {
    let probed = false;
    const exists = () => { probed = true; return true; };
    assert.equal(localPathForLink("http://127.0.0.1:3210/tmp/a%00b", ORIGIN, exists), null);
    assert.equal(
      localPathForLink(`http://127.0.0.1:3210/${"a".repeat(5000)}`, ORIGIN, exists),
      null,
    );
    assert.equal(probed, false);
  });

  it("survives an unparseable link and a throwing probe", () => {
    assert.equal(localPathForLink("not a url", ORIGIN, () => true), null);
    assert.equal(
      localPathForLink("http://127.0.0.1:3210/tmp/x", ORIGIN, () => { throw new Error("EACCES"); }),
      null,
    );
  });
});

describe("buildMenuTemplate link block", () => {
  it("L1: no linkURL leaves the template byte-identical to the pre-link build", () => {
    // The regression guard for the plain-text right-click. Every non-link shape
    // must produce exactly what it produced before the link block existed, so
    // the shapes are compared against the 3-arg call that predates `deps`.
    const shapes = [
      {},
      { selectionText: "hello world" },
      { isEditable: true },
      { isEditable: true, editFlags: { canCut: true, canCopy: true, canPaste: false } },
      { misspelledWord: "teh", dictionarySuggestions: ["the", "tea"] },
      { misspelledWord: "teh", dictionarySuggestions: [], isEditable: true },
    ];
    const shown = (t) => JSON.stringify(t.map((i) => ({
      label: i.label, role: i.role, type: i.type, enabled: i.enabled, click: !!i.click,
    })));
    for (const platform of ["darwin", "linux", "win32"]) {
      for (const overrides of shapes) {
        const a = mockParams(overrides);
        const b = mockParams(overrides);
        const { deps } = mockDeps({ existing: ["/anything"] });
        assert.equal(
          shown(buildMenuTemplate(a.params, platform, a.webContents, deps)),
          shown(buildMenuTemplate(b.params, platform, b.webContents)),
          `shape ${JSON.stringify(overrides)} on ${platform} changed`,
        );
      }
    }
  });

  it("L2: an http(s) link yields exactly one item, Copy Link Address", () => {
    // Clipboard only: left-click already routes an external link to the OS
    // browser via setWindowOpenHandler, so a menu hand-off would duplicate it.
    const { params, webContents } = mockParams({ linkURL: "https://example.com/a?b=1#c" });
    const { deps, written } = mockDeps();
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.deepEqual(t.map((i) => i.label), ["Copy Link Address"]);
    t[0].click();
    assert.deepEqual(written, ["https://example.com/a?b=1#c"]);
  });

  it("L3: a dashboard-origin file link copies the bare path, NOT the localhost URL", () => {
    const { params, webContents } = mockParams({
      linkURL: "http://127.0.0.1:3210/local/home/me/notes.md",
    });
    const { deps, written, probed } = mockDeps({ existing: ["/local/home/me/notes.md"] });
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.deepEqual(t.map((i) => i.label), ["Copy File Path"]);
    t[0].click();
    assert.deepEqual(written, ["/local/home/me/notes.md"]);
    assert.ok(!written[0].includes("127.0.0.1"));
    assert.deepEqual(probed, ["/local/home/me/notes.md"]);
  });

  it("L4: a link WITH a live selection keeps both blocks, link first", () => {
    const { params, webContents } = mockParams({
      linkURL: "https://example.com/x",
      selectionText: "some highlighted words",
    });
    const { deps } = mockDeps();
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.equal(t[0].label, "Copy Link Address");
    assert.equal(t[1].type, "separator");
    // The pre-existing selection entries survive, unchanged and in order.
    assert.equal(t[2].role, "copy");
    assert.ok(t[3].label.startsWith("Look Up '"));
    assert.equal(t.length, 6);
  });

  it("L5: a link inside an editable field keeps cut/copy/paste/selectAll", () => {
    const { params, webContents } = mockParams({
      linkURL: "https://example.com/x",
      isEditable: true,
    });
    const { deps } = mockDeps();
    const t = buildMenuTemplate(params, "linux", webContents, deps);
    assert.equal(t[0].label, "Copy Link Address");
    assert.equal(t[1].type, "separator");
    assert.deepEqual(t.slice(2).map((i) => i.role || i.type),
      ["cut", "copy", "paste", "separator", "selectAll"]);
  });

  it("L6: a misspelled link label keeps its suggestions after the link block", () => {
    const { params, webContents } = mockParams({
      linkURL: "https://example.com/x",
      misspelledWord: "exmaple",
      dictionarySuggestions: ["example"],
    });
    const { deps } = mockDeps();
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.equal(t[0].label, "Copy Link Address");
    assert.equal(t[1].type, "separator");
    assert.equal(t[2].label, "example");
    assert.equal(t[4].label, "Add to Dictionary");
  });

  it("L7: the browser panel (no origin) copies the URL and never probes disk", () => {
    const { params, webContents } = mockParams({
      linkURL: "https://example.com/local/home/me/notes.md",
    });
    const { deps, written, probed } = mockDeps({
      deps: { appOrigin: "" },
      existing: ["/local/home/me/notes.md"],
    });
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.deepEqual(t.map((i) => i.label), ["Copy Link Address"]);
    t[0].click();
    assert.deepEqual(written, ["https://example.com/local/home/me/notes.md"]);
    assert.deepEqual(probed, []);
  });

  it("L8: a same-origin non-file link copies the URL and offers no hand-off", () => {
    const { params, webContents } = mockParams({ linkURL: "http://127.0.0.1:3210/schedule" });
    const { deps, written } = mockDeps({ existing: [] });
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.deepEqual(t.map((i) => i.label), ["Copy Link Address"]);
    t[0].click();
    assert.deepEqual(written, ["http://127.0.0.1:3210/schedule"]);
  });

  // The UX review noted a browser would spell this "Copy Email Address" and copy
  // the bare address. Deliberately not done: the item's contract is "the
  // clipboard gets the link", and one scheme-specific relabel invites the whole
  // per-scheme table (tel:, sms:, magnet:) that #5920 never asked for.
  it("L9: a non-web scheme copies the whole URL, scheme included", () => {
    const { params, webContents } = mockParams({ linkURL: "mailto:someone@example.com" });
    const { deps, written } = mockDeps();
    const t = buildMenuTemplate(params, "darwin", webContents, deps);
    assert.deepEqual(t.map((i) => i.label), ["Copy Link Address"]);
    t[0].click();
    assert.deepEqual(written, ["mailto:someone@example.com"]);
  });

  it("L10: a link with nothing else selected still yields a usable menu", () => {
    const { params, webContents } = mockParams({ linkURL: "https://example.com/x" });
    const { deps } = mockDeps();
    const t = buildMenuTemplate(params, "linux", webContents, deps);
    assert.notEqual(t[t.length - 1].type, "separator");
    assert.deepEqual(t.map((i) => i.label), ["Copy Link Address"]);
  });
});

describe("buildMenuTemplate image block", () => {
  const image = { mediaType: "image", hasImageContents: true, x: 40, y: 60, srcURL: "http://127.0.0.1:3210/api/file-raw?path=/tmp/a.png" };

  it("I1: an image with nothing selected yields Copy Image instead of no menu", () => {
    const { params, webContents, calls } = mockParams(image);
    const t = buildMenuTemplate(params, "linux", webContents, mockDeps().deps);
    assert.deepEqual(t.map((i) => i.label), ["Copy Image"]);
    t[0].click();
    assert.deepEqual(calls.copyImageAt, [[40, 60]]);
  });

  it("I2: an image that failed to load offers nothing to copy", () => {
    const { params, webContents } = mockParams({ ...image, hasImageContents: false });
    assert.deepEqual(buildMenuTemplate(params, "linux", webContents, mockDeps().deps), []);
  });

  it("I3: non-image media gets no Copy Image", () => {
    const { params, webContents } = mockParams({ ...image, mediaType: "video" });
    assert.deepEqual(buildMenuTemplate(params, "linux", webContents, mockDeps().deps), []);
  });

  it("I4: an image inside a link keeps the link block first", () => {
    const { params, webContents } = mockParams({ ...image, linkURL: "https://example.com/x" });
    const t = buildMenuTemplate(params, "linux", webContents, mockDeps().deps);
    assert.deepEqual(t.map((i) => i.label || i.type), ["Copy Link Address", "separator", "Copy Image"]);
  });

  it("I5: an image with a live selection keeps the selection's Copy", () => {
    const { params, webContents } = mockParams({ ...image, selectionText: "caption" });
    const t = buildMenuTemplate(params, "linux", webContents, mockDeps().deps);
    assert.deepEqual(t.map((i) => i.label || i.role || i.type), ["Copy Image", "separator", "copy"]);
  });
});

describe("selectedWebURL", () => {
  it("reads an http(s) URL out of the selection, trimming the drag's edges", () => {
    assert.equal(selectedWebURL("https://github.com/o/r/issues/1"), "https://github.com/o/r/issues/1");
    assert.equal(selectedWebURL("  http://example.com/build/42\n"), "http://example.com/build/42");
    assert.equal(selectedWebURL("HTTPS://Example.com/a"), "https://example.com/a");
  });

  it("refuses a selection that is more than the URL", () => {
    assert.equal(selectedWebURL("see https://example.com"), null);
    assert.equal(selectedWebURL("https://example.com/a and more"), null);
    assert.equal(selectedWebURL("https://example.com/a\nhttps://example.com/b"), null);
  });

  it("refuses non-web schemes and text that only looks like a URL", () => {
    for (const text of [
      "file:///etc/passwd",
      "javascript:alert(1)",
      "x-apple.systempreferences:com.apple.preference.security",
      "mailto:a@example.com",
      "example.com",
      "https://",
      "\u0001https://example.com",
      "",
    ]) {
      assert.equal(selectedWebURL(text), null, JSON.stringify(text));
    }
    assert.equal(selectedWebURL(undefined), null);
  });

  it("refuses an over-long selection", () => {
    assert.equal(selectedWebURL(`https://example.com/${"a".repeat(2100)}`), null);
  });
});

describe("buildMenuTemplate Open Link for a selected URL", () => {
  function openDeps() {
    const opened = [];
    return { opened, deps: { openExternal: (u) => { opened.push(u); return Promise.resolve(); }, log: () => {} } };
  }

  it("U1: a selected plain-text URL adds Open Link after Copy", () => {
    const { params, webContents } = mockParams({ selectionText: "https://example.com/run/7 " });
    const { opened, deps } = openDeps();
    const t = buildMenuTemplate(params, "linux", webContents, deps);
    assert.deepEqual(t.map((i) => i.label || i.role), ["copy", "Open Link"]);
    t[1].click();
    assert.deepEqual(opened, ["https://example.com/run/7"]);
  });

  it("U2: on darwin Look Up stays, after Open Link", () => {
    const { params, webContents } = mockParams({ selectionText: "https://example.com" });
    const t = buildMenuTemplate(params, "darwin", webContents, openDeps().deps);
    assert.equal(t[0].role, "copy");
    assert.equal(t[1].label, "Open Link");
    assert.ok(t[2].label.startsWith("Look Up '"));
  });

  it("U3: a selection that is not a URL gets no Open Link", () => {
    const { params, webContents } = mockParams({ selectionText: "hello world" });
    const t = buildMenuTemplate(params, "linux", webContents, openDeps().deps);
    assert.ok(!t.some((i) => i.label === "Open Link"));
  });

  it("U4: a URL selected on a link leaves the link block alone", () => {
    const { params, webContents } = mockParams({
      selectionText: "https://example.com/x",
      linkURL: "https://example.com/x",
    });
    const t = buildMenuTemplate(params, "linux", webContents, mockDeps().deps);
    assert.deepEqual(t.map((i) => i.label || i.role || i.type), ["Copy Link Address", "separator", "copy"]);
  });

  it("U5: a URL typed into an editable field gets no Open Link", () => {
    const { params, webContents } = mockParams({ selectionText: "https://example.com", isEditable: true });
    const t = buildMenuTemplate(params, "linux", webContents, openDeps().deps);
    assert.ok(!t.some((i) => i.label === "Open Link"));
  });

  it("U6: a rejected or throwing hand-off never escapes the click", async () => {
    const { params, webContents } = mockParams({ selectionText: "https://example.com" });
    const logged = [];
    const rejecting = { openExternal: () => Promise.reject(new Error("no handler")), log: (m) => logged.push(m) };
    buildMenuTemplate(params, "linux", webContents, rejecting)[1].click();
    const throwing = { openExternal: () => { throw new Error("boom"); }, log: (m) => logged.push(m) };
    buildMenuTemplate(params, "linux", webContents, throwing)[1].click();
    await Promise.resolve();
    assert.equal(logged.length, 2);
  });
});

describe("buildMenuTemplate Speech block", () => {
  const speech = (t) => t.find((i) => i.label === "Speech");

  it("S1: darwin selection offers Start/Stop Speaking, last", () => {
    const t = buildMenuTemplate({ selectionText: "hello" }, "darwin", {});
    assert.strictEqual(t[t.length - 1], speech(t));
    assert.deepStrictEqual(speech(t).submenu.map((i) => i.role), ["startSpeaking", "stopSpeaking"]);
  });

  it("S2: darwin editable selection also offers Speech", () => {
    const t = buildMenuTemplate({ isEditable: true, selectionText: "hi", editFlags: {} }, "darwin", {});
    assert.ok(speech(t));
  });

  it("S3: no Speech without a selection, or off darwin", () => {
    assert.strictEqual(speech(buildMenuTemplate({ isEditable: true, editFlags: {} }, "darwin", {})), undefined);
    assert.strictEqual(speech(buildMenuTemplate({ selectionText: "hello" }, "linux", {})), undefined);
    assert.strictEqual(speech(buildMenuTemplate({ selectionText: "hello" }, "win32", {})), undefined);
  });
});
