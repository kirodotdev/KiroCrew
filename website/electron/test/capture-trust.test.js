const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const {
  registerCaptureSurface,
  registeredOrigin,
  isPopoutUrl,
  createCaptureTrust,
  suspendCaptureSurfaceWhile,
  isSuspendedCaptureRequest,
} = require("../capture-trust");

const DASH = "http://localhost:5476";
const PANE = "http://localhost:7778";

/**
 * A webContents whose main frame is `mainFrame`, plus the frames that resolve
 * back to it. Mirrors the shape Electron hands the handler: a request carries a
 * WebFrameMain, and `webContents.fromFrame` maps it to its owner.
 */
function surface(url) {
  const wc = { id: Math.random() };
  const main = { parent: null, url, wc };
  wc.mainFrame = main;
  return { wc, main };
}

/** Trust predicate over a fixed frame->webContents mapping. */
function trustOver(...surfaces) {
  const owners = new Map();
  for (const s of surfaces) {
    owners.set(s.main, s.wc);
    for (const sub of s.subframes || []) owners.set(sub, s.wc);
  }
  return createCaptureTrust({ fromFrame: (frame) => owners.get(frame) });
}

describe("registerCaptureSurface", () => {
  it("keeps the origin, so in-app navigation within it stays registered", () => {
    const { wc } = surface(`${DASH}/chat`);
    assert.equal(registerCaptureSurface(wc, `${DASH}/chat?token=secret`), true);
    assert.equal(registeredOrigin(wc), DASH);
  });

  it("refuses a url it cannot turn into a comparable origin", () => {
    const { wc } = surface(`${DASH}/chat`);
    // An unparseable or opaque origin has nothing a later request can be
    // compared against, and registering "null" would make two unrelated opaque
    // documents compare equal to each other.
    assert.equal(registerCaptureSurface(wc, "not a url"), false);
    assert.equal(registerCaptureSurface(wc, "data:text/html,<p>x"), false);
    assert.equal(registerCaptureSurface(wc, ""), false);
    assert.equal(registerCaptureSurface(wc, undefined), false);
    assert.equal(registerCaptureSurface(null, DASH), false);
    assert.equal(registeredOrigin(wc), undefined);
  });
});

describe("isPopoutUrl", () => {
  it("accepts the dashboard's own /popout/ pages", () => {
    for (const path of ["/popout/chat/x", "/popout/artifact/a", "/popout/app/n/chat", "/popout/terminal?t=1"]) {
      assert.equal(isPopoutUrl(`${DASH}${path}`, DASH), true, path);
    }
  });

  it("refuses every other same-origin path, with no copy of the server's routes (#62427)", () => {
    for (const path of [
      "/", "/chat/x", "/apps/detail/x", "/artifact-app/slug/token/", "/sandbox-doc/id/token",
      "/popout", "/popoutx/chat", "/x/popout/chat", "/popout/../artifact-app/s/t/",
      "/popout/x%2f..%2fartifact-app/s/t/", "/popout/%2e%2e/artifact-app/s/t/", "/popout/x%5c..",
    ]) {
      assert.equal(isPopoutUrl(`${DASH}${path}`, DASH), false, path);
    }
  });

  it("refuses another origin, a non-web scheme and a missing url", () => {
    for (const url of [`${PANE}/popout/chat`, `blob:${DASH}/0b1c`, "about:blank", "not a url", undefined]) {
      assert.equal(isPopoutUrl(url, DASH), false, String(url));
    }
  });

  it("reads /popout/ after a mounted dashboard's path", () => {
    assert.equal(isPopoutUrl(`${DASH}/hub/popout/chat/x`, `${DASH}/hub/`), true);
    assert.equal(isPopoutUrl(`${DASH}/popout/chat/x`, `${DASH}/hub`), false);
  });
});

describe("a pop-out capture surface", () => {
  it("is granted only while its document is still a /popout/ page", () => {
    const pop = surface(`${DASH}/popout/chat/x`);
    assert.equal(registerCaptureSurface(pop.wc, DASH, { popout: true }), true);
    const trusted = trustOver(pop);
    assert.equal(trusted({ frame: pop.main }), true);
    // A same-origin navigation the window allows, onto an agent-written document.
    pop.main.url = `${DASH}/artifact-app/slug/token/`;
    assert.equal(trusted({ frame: pop.main }), false);
    pop.main.url = `${DASH}/chat/x`;
    assert.equal(trusted({ frame: pop.main }), false);
    pop.main.url = `${DASH}/popout/chat/y`;
    assert.equal(trusted({ frame: pop.main }), true);
  });

  it("leaves the dashboard view, registered without popout, judged by origin as before", () => {
    const dash = surface(`${DASH}/artifact-app/slug/token/`);
    registerCaptureSurface(dash.wc, DASH);
    assert.equal(trustOver(dash)({ frame: dash.main }), true);
  });
});

describe("createCaptureTrust", () => {
  it("requires its runtime glue rather than defaulting to a guess", () => {
    assert.throws(() => createCaptureTrust({}), /fromFrame is required/);
    assert.throws(() => createCaptureTrust(), /fromFrame is required/);
  });

  it("authorizes a registered surface's own main frame", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    assert.equal(trustOver(dash)({ frame: dash.main }), true);
  });

  it("authorizes it across in-app navigation within the same origin", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(dash);
    dash.main.url = `${DASH}/settings/appearance?tab=2`;
    assert.equal(trust({ frame: dash.main }), true);
  });

  it("refuses an embedded pane's subframe (leg 2: not the main frame)", () => {
    // The instances pane: the same SPA on a tunnel port, nested in the
    // dashboard's document, and delegated `display-capture` by the parent.
    const dash = surface(`${DASH}/chat`);
    dash.subframes = [{ parent: dash.main, url: `${PANE}/?token=x`, wc: dash.wc }];
    registerCaptureSurface(dash.wc, DASH);
    assert.equal(trustOver(dash)({ frame: dash.subframes[0] }), false);
  });

  it("refuses a same-origin subframe, which only the main-frame leg can", () => {
    // An iframe on the dashboard's OWN origin -- a rendered widget, an artifact
    // preview, a pane pointed at this same gateway. Its origin matches the
    // registered one exactly, so leg 3 cannot help and leg 2 is the whole
    // defence. Delegating `display-capture` reaches these frames too.
    const dash = surface(`${DASH}/chat`);
    dash.subframes = [{ parent: dash.main, url: `${DASH}/widget/preview`, wc: dash.wc }];
    registerCaptureSurface(dash.wc, DASH);
    assert.equal(trustOver(dash)({ frame: dash.subframes[0] }), false);
  });

  it("refuses a pane that promoted itself to the top frame (leg 3: origin moved)", () => {
    // `target="_top"` from inside a pane replaces the dashboard's top document
    // with one the pane's origin controls. It IS the main frame now, and its
    // host is the same loopback host, so only the PORT separates it.
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(dash);
    assert.equal(trust({ frame: dash.main }), true);
    dash.main.url = `${PANE}/hostile`;
    assert.equal(trust({ frame: dash.main }), false);
  });

  it("still authorizes a promotion to the app's own origin", () => {
    // Not an escalation: that origin is the local gateway serving this app's
    // own token-authed pages, so the document is the app's either way.
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(dash);
    dash.main.url = `${DASH}/some/other/page`;
    assert.equal(trust({ frame: dash.main }), true);
  });

  it("refuses an unregistered webContents (leg 1)", () => {
    const other = surface("https://example.com/page");
    assert.equal(trustOver(other)({ frame: other.main }), false);
  });

  it("keeps sibling surfaces on their own origins", () => {
    // A secondary window pointed at a remote gateway is a legitimate capture
    // surface on a DIFFERENT loopback port. Each is bound to its own origin, so
    // one window's port never authorizes another window's document.
    const dash = surface(`${DASH}/chat`);
    const remote = surface(`${PANE}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    registerCaptureSurface(remote.wc, PANE);
    const trust = trustOver(dash, remote);
    assert.equal(trust({ frame: dash.main }), true);
    assert.equal(trust({ frame: remote.main }), true);
    dash.main.url = `${PANE}/hostile`;
    assert.equal(trust({ frame: dash.main }), false);
  });

  it("refuses when the frame resolves to no webContents", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    // Electron returns undefined once the frame's contents are gone.
    const trust = createCaptureTrust({ fromFrame: () => undefined });
    assert.equal(trust({ frame: dash.main }), false);
  });

  it("refuses an absent, null or non-object frame", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(dash);
    assert.equal(trust(undefined), false);
    assert.equal(trust({}), false);
    assert.equal(trust({ frame: null }), false);
    assert.equal(trust({ frame: "top" }), false);
  });

  it("refuses when any read throws, rather than letting it escape", () => {
    // A destroyed WebFrameMain or webContents throws on property access, and a
    // throw from here would land inside Chromium's request handling.
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);

    const throwingRequest = {
      get frame() {
        throw new Error("frame destroyed");
      },
    };
    assert.equal(trustOver(dash)(throwingRequest), false);

    assert.equal(
      createCaptureTrust({
        fromFrame: () => {
          throw new Error("contents destroyed");
        },
      })({ frame: dash.main }),
      false,
    );

    const badMain = surface(`${DASH}/chat`);
    registerCaptureSurface(badMain.wc, DASH);
    Object.defineProperty(badMain.wc, "mainFrame", {
      get() {
        throw new Error("contents destroyed");
      },
    });
    assert.equal(trustOver(badMain)({ frame: badMain.main }), false);

    const badUrl = surface(`${DASH}/chat`);
    registerCaptureSurface(badUrl.wc, DASH);
    Object.defineProperty(badUrl.main, "url", {
      get() {
        throw new Error("frame destroyed");
      },
    });
    assert.equal(trustOver(badUrl)({ frame: badUrl.main }), false);
  });

  it("refuses an unusable frame url", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(dash);
    for (const url of ["", "not a url", undefined, null, 7]) {
      dash.main.url = url;
      assert.equal(trust({ frame: dash.main }), false);
    }
  });
});

describe("one-shot capture surfaces", () => {
  it("grants a once-registered surface its first request only", () => {
    // The Mochi crop window: its page makes one request right after it opens.
    // A page kept open (hidden) must not get a second whole-screen frame.
    const crop = surface(`${PANE}/app-windows/mochi/snip.html`);
    assert.equal(registerCaptureSurface(crop.wc, PANE, { once: true }), true);
    const trust = trustOver(crop);
    assert.equal(trust({ frame: crop.main }), true);
    assert.equal(trust({ frame: crop.main }), false);
    assert.equal(trust({ frame: crop.main }), false);
    assert.equal(registeredOrigin(crop.wc), undefined);
  });

  it("keeps the grant when the first request is refused", () => {
    // A refused request (wrong origin) is not the page's capture, so it must
    // not use the grant up.
    const crop = surface(`${DASH}/elsewhere`);
    registerCaptureSurface(crop.wc, PANE, { once: true });
    const trust = trustOver(crop);
    assert.equal(trust({ frame: crop.main }), false);
    crop.main.url = `${PANE}/app-windows/mochi/snip.html`;
    assert.equal(trust({ frame: crop.main }), true);
    assert.equal(trust({ frame: crop.main }), false);
  });

  it("leaves a surface registered without once open to repeated requests", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(dash);
    assert.equal(trust({ frame: dash.main }), true);
    assert.equal(trust({ frame: dash.main }), true);
  });
});

describe("surfaces under their owner's switch", () => {
  /** A registered panel-like surface and the switch its owner holds. */
  function switched(url = `${PANE}/app-windows/mochi/panel.html`, opts) {
    const s = surface(url);
    const owner = { off: false };
    registerCaptureSurface(s.wc, opts && opts.popout ? DASH : PANE, opts);
    assert.equal(suspendCaptureSurfaceWhile(s.wc, () => owner.off), true);
    return { ...s, owner, trust: trustOver(s) };
  }

  it("refuses the surface while the switch is on and grants it again after", () => {
    const panel = switched();
    assert.equal(panel.trust({ frame: panel.main }), true);
    panel.owner.off = true;
    assert.equal(panel.trust({ frame: panel.main }), false);
    assert.equal(panel.trust({ frame: panel.main }), false);
    assert.equal(registeredOrigin(panel.wc), PANE);
    panel.owner.off = false;
    assert.equal(panel.trust({ frame: panel.main }), true);
    assert.equal(panel.trust({ frame: panel.main }), true);
  });

  it("refuses two surfaces whose switches return one shared value while that value is true, and grants a third surface that has no switch", () => {
    const owner = { off: false };
    const first = surface(`${PANE}/app-windows/mochi/panel.html`);
    const second = surface(`${PANE}/app-windows/mochi/panel.html`);
    const dash = surface(`${DASH}/chat`);
    for (const s of [first, second]) {
      registerCaptureSurface(s.wc, PANE);
      suspendCaptureSurfaceWhile(s.wc, () => owner.off);
    }
    registerCaptureSurface(dash.wc, DASH);
    const trust = trustOver(first, second, dash);
    owner.off = true;
    assert.equal(trust({ frame: first.main }), false);
    assert.equal(trust({ frame: second.main }), false);
    assert.equal(trust({ frame: dash.main }), true);
  });

  it("refuses a surface put under a switch that is already on", () => {
    const late = surface(`${PANE}/app-windows/mochi/panel.html`);
    registerCaptureSurface(late.wc, PANE);
    suspendCaptureSurfaceWhile(late.wc, () => true);
    assert.equal(trustOver(late)({ frame: late.main }), false);
  });

  it("refuses a subframe and a foreign-origin main frame of a surface whose switch is off", () => {
    const panel = switched();
    const sub = { parent: panel.main, url: panel.main.url };
    const trust = createCaptureTrust({ fromFrame: () => panel.wc });
    panel.owner.off = true;
    panel.owner.off = false;
    assert.equal(trust({ frame: sub }), false);
    panel.main.url = `${DASH}/chat`;
    assert.equal(panel.trust({ frame: panel.main }), false);
  });

  it("refuses a pop-out whose switch is on, grants it with the switch off, and refuses it off a pop-out page", () => {
    const pop = switched(`${DASH}/popout/chat/x`, { popout: true });
    pop.owner.off = true;
    assert.equal(pop.trust({ frame: pop.main }), false);
    pop.owner.off = false;
    assert.equal(pop.trust({ frame: pop.main }), true);
    pop.main.url = `${DASH}/artifact-app/x/`;
    assert.equal(pop.trust({ frame: pop.main }), false);
  });

  it("does not spend a one-shot grant on a request it refuses with the switch on", () => {
    const crop = switched(`${PANE}/app-windows/mochi/snip.html`, { once: true });
    crop.owner.off = true;
    assert.equal(crop.trust({ frame: crop.main }), false);
    crop.owner.off = false;
    assert.equal(crop.trust({ frame: crop.main }), true);
    assert.equal(crop.trust({ frame: crop.main }), false);
  });

  it("refuses when the switch throws or answers true, undefined, null, 0, an empty string or the string false", () => {
    const answers = [true, undefined, null, 0, "", "false", () => { throw new Error("gone"); }];
    for (const answer of answers) {
      const s = surface(`${PANE}/app-windows/mochi/panel.html`);
      registerCaptureSurface(s.wc, PANE);
      suspendCaptureSurfaceWhile(s.wc, typeof answer === "function" ? answer : () => answer);
      assert.equal(trustOver(s)({ frame: s.main }), false, String(answer));
    }
  });

  it("keeps a surface that registers again under its switch", () => {
    const panel = switched();
    panel.owner.off = true;
    assert.equal(registerCaptureSurface(panel.wc, PANE), true);
    assert.equal(panel.trust({ frame: panel.main }), false);
    panel.owner.off = false;
    assert.equal(panel.trust({ frame: panel.main }), true);
  });

  it("keeps a one-shot surface under its switch after its grant dropped the entry", () => {
    const crop = switched(`${PANE}/app-windows/mochi/snip.html`, { once: true });
    assert.equal(crop.trust({ frame: crop.main }), true);
    assert.equal(registeredOrigin(crop.wc), undefined);
    crop.owner.off = true;
    assert.equal(registerCaptureSurface(crop.wc, PANE, { once: true }), true);
    assert.equal(crop.trust({ frame: crop.main }), false);
    crop.owner.off = false;
    assert.equal(crop.trust({ frame: crop.main }), true);
  });

  it("holds a switch given before the webContents registers", () => {
    const early = surface(`${PANE}/app-windows/mochi/panel.html`);
    let off = true;
    assert.equal(suspendCaptureSurfaceWhile(early.wc, () => off), true);
    assert.equal(registeredOrigin(early.wc), undefined, "the switch registers nothing");
    const trust = trustOver(early);
    assert.equal(trust({ frame: early.main }), false, "not registered yet");
    registerCaptureSurface(early.wc, PANE);
    assert.equal(trust({ frame: early.main }), false, "registered, switch on");
    off = false;
    assert.equal(trust({ frame: early.main }), true);
  });

  it("keeps no switch for a null or string webContents, or for a switch that is undefined, null, true, a string or a plain object", () => {
    assert.equal(suspendCaptureSurfaceWhile(null, () => false), false);
    assert.equal(suspendCaptureSurfaceWhile("wc", () => false), false);
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    for (const bad of [undefined, null, true, "off", {}]) {
      assert.equal(suspendCaptureSurfaceWhile(dash.wc, bad), false, String(bad));
    }
    assert.equal(trustOver(dash)({ frame: dash.main }), true);
  });
});

describe("isSuspendedCaptureRequest", () => {
  it("follows the switch for a request the gate passed: false, then true with it on, then false with it off", () => {
    const panel = surface(`${PANE}/app-windows/mochi/panel.html`);
    const owner = { off: false };
    registerCaptureSurface(panel.wc, PANE);
    suspendCaptureSurfaceWhile(panel.wc, () => owner.off);
    const request = { frame: panel.main };
    assert.equal(trustOver(panel)(request), true);
    assert.equal(isSuspendedCaptureRequest(request), false);
    owner.off = true;
    assert.equal(isSuspendedCaptureRequest(request), true);
    owner.off = false;
    assert.equal(isSuspendedCaptureRequest(request), false);
  });

  it("answers for a passed request whose frame getter now throws: false with the switch off, true with it on", () => {
    const panel = surface(`${PANE}/app-windows/mochi/panel.html`);
    const owner = { off: false };
    registerCaptureSurface(panel.wc, PANE);
    suspendCaptureSurfaceWhile(panel.wc, () => owner.off);
    const request = { frame: panel.main };
    assert.equal(trustOver(panel)(request), true);
    Object.defineProperty(request, "frame", { get() { throw new Error("frame destroyed"); } });
    assert.equal(isSuspendedCaptureRequest(request), false);
    owner.off = true;
    assert.equal(isSuspendedCaptureRequest(request), true);
  });

  it("is false for a request granted to a surface with no switch, one granted to a one-shot surface, one refused for a subframe of a surface with no switch, and for undefined, null, a string, a number and an empty object", () => {
    const dash = surface(`${DASH}/chat`);
    registerCaptureSurface(dash.wc, DASH);
    const passed = { frame: dash.main };
    assert.equal(trustOver(dash)(passed), true);
    assert.equal(isSuspendedCaptureRequest(passed), false);

    const crop = surface(`${PANE}/app-windows/mochi/snip.html`);
    registerCaptureSurface(crop.wc, PANE, { once: true });
    const one = { frame: crop.main };
    assert.equal(trustOver(crop)(one), true);
    assert.equal(isSuspendedCaptureRequest(one), false);

    const pane = { parent: dash.main, url: `${PANE}/` };
    const refused = { frame: pane };
    assert.equal(createCaptureTrust({ fromFrame: () => dash.wc })(refused), false);
    assert.equal(isSuspendedCaptureRequest(refused), false);
    for (const odd of [undefined, null, "request", 7, {}]) {
      assert.equal(isSuspendedCaptureRequest(odd), false, String(odd));
    }
  });

  it("asked right after the gate refuses: false for an unregistered webContents whose switch is on, true for a registered one whose switch is on, false for a foreign-origin frame with the switch off", () => {
    const panel = surface(`${PANE}/app-windows/mochi/panel.html`);
    let off = true;
    suspendCaptureSurfaceWhile(panel.wc, () => off);
    const unregistered = { frame: panel.main };
    assert.equal(trustOver(panel)(unregistered), false);
    assert.equal(isSuspendedCaptureRequest(unregistered), false, "the gate found no registered surface");

    registerCaptureSurface(panel.wc, PANE);
    const bySwitch = { frame: panel.main };
    assert.equal(trustOver(panel)(bySwitch), false);
    assert.equal(isSuspendedCaptureRequest(bySwitch), true);

    off = false;
    panel.main.url = `${DASH}/chat`;
    const byOrigin = { frame: panel.main };
    assert.equal(trustOver(panel)(byOrigin), false);
    assert.equal(isSuspendedCaptureRequest(byOrigin), false);
  });
});
