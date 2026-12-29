const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {
  DESKTOP_AGENT_SETUP_ROUTE,
  SCHEME,
  deepLinkFromArgv,
  isAppName,
  isCrewName,
  isMemberName,
  isSshHost,
  resolveDeepLink,
} = require("../deep-link");

describe("resolveDeepLink accepts the local shapes", () => {
  it("bare scheme raises the window and routes nowhere", () => {
    for (const raw of ["kirocrew://", "kirocrew:", "KIROCREW://"]) {
      assert.deepEqual(resolveDeepLink(raw), { ok: true, route: "", slotKey: "" }, raw);
    }
  });

  it("chat?sid= routes to the session and reports the slot key", () => {
    const r = resolveDeepLink("kirocrew://chat?sid=cos-quick-chat-high");
    assert.deepEqual(r, { ok: true, route: "/chat?sid=cos-quick-chat-high", slotKey: "cos-quick-chat-high" });
    assert.deepEqual(resolveDeepLink("kirocrew://chat/?sid=k"), { ok: true, route: "/chat?sid=k", slotKey: "k" });
  });

  it("re-encodes the sid rather than copying the input", () => {
    // `:` and `.` are legal in gateway slot keys; the route must carry them
    // encoded exactly as the SPA's own deep link does.
    const r = resolveDeepLink("kirocrew://chat?sid=slack_1712345678.123456");
    assert.equal(r.ok, true);
    assert.equal(r.route, `/chat?sid=${encodeURIComponent("slack_1712345678.123456")}`);
    const r2 = resolveDeepLink("kirocrew://chat?sid=hook%3Acos%3Amenubar-chat");
    assert.equal(r2.ok, true);
    assert.equal(r2.slotKey, "hook:cos:menubar-chat");
    assert.equal(r2.route, "/chat?sid=hook%3Acos%3Amenubar-chat");
  });

  it("apps/detail/<name> routes to that app's detail page and carries no session", () => {
    assert.deepEqual(resolveDeepLink("kirocrew://apps/detail/keeb-crew"), {
      ok: true,
      route: "/apps/detail/keeb-crew",
      slotKey: "",
    });
    // A trailing slash and host case are the URL parser's business, as for chat.
    assert.deepEqual(resolveDeepLink("kirocrew://apps/detail/mochi/"), { ok: true, route: "/apps/detail/mochi", slotKey: "" });
    assert.deepEqual(resolveDeepLink("kirocrew://APPS/detail/a1"), { ok: true, route: "/apps/detail/a1", slotKey: "" });
  });

  it("an app name is admitted only in the manifest's own kebab-case grammar", () => {
    // Mirrors KEBAB_RE in src/kiro_crew/apps/manifest_names.py: a name the
    // manifest validator would refuse never becomes a route.
    for (const raw of [
      "kirocrew://apps/detail/Keeb-Crew",
      "kirocrew://apps/detail/keeb_crew",
      "kirocrew://apps/detail/-keeb",
      "kirocrew://apps/detail/keeb-",
      "kirocrew://apps/detail/keeb--crew",
      "kirocrew://apps/detail/keeb.crew",
      "kirocrew://apps/detail/keeb%2Dcrew",
      `kirocrew://apps/detail/${"a".repeat(129)}`,
    ]) {
      assert.deepEqual(resolveDeepLink(raw), { ok: false, reason: "invalid app name" }, raw);
    }
    assert.equal(resolveDeepLink(`kirocrew://apps/detail/${"a".repeat(128)}`).ok, true);
  });
});

describe("remote-crew/add fills in the Remote Crew add form", () => {
  const ok = (route) => ({ ok: true, route, slotKey: "" });

  it("routes to Settings -> Remote Crew with the host, port and label rebuilt from the link", () => {
    assert.deepEqual(
      resolveDeepLink("kirocrew://remote-crew/add?host=devbox.example.com&port=5476&name=Dev%20box"),
      ok("/settings/instances?host=devbox.example.com&port=5476&name=Dev%20box"),
    );
    // Only host is required; a link without port or name leaves those fields be.
    assert.deepEqual(resolveDeepLink("kirocrew://remote-crew/add?host=devbox"), ok("/settings/instances?host=devbox"));
    // Host case, a trailing slash and key order are the URL parser's business.
    assert.deepEqual(
      resolveDeepLink("kirocrew://REMOTE-CREW/add/?name=Dev&host=devbox"),
      ok("/settings/instances?host=devbox&name=Dev"),
    );
  });

  it("joins user and host into the form's user@host SSH host", () => {
    assert.deepEqual(
      resolveDeepLink("kirocrew://remote-crew/add?host=devbox.example.com&user=me"),
      ok("/settings/instances?host=me%40devbox.example.com"),
    );
    // A host that already names its user needs no user key.
    assert.deepEqual(
      resolveDeepLink("kirocrew://remote-crew/add?host=me%40devbox"),
      ok("/settings/instances?host=me%40devbox"),
    );
  });

  it("re-encodes the label rather than copying the input", () => {
    const r = resolveDeepLink("kirocrew://remote-crew/add?host=h&name=Caf%C3%A9+%26+co");
    assert.equal(r.ok, true);
    assert.equal(r.route, `/settings/instances?host=h&name=${encodeURIComponent("Café & co")}`);
    assert.equal(new URL(r.route, "http://x").searchParams.get("name"), "Café & co");
  });

  const refused = [
    ["kirocrew://remote-crew", "unknown route"],
    ["kirocrew://remote-crew/", "unknown route"],
    ["kirocrew://remote-crew/connect?host=h", "unknown route"],
    ["kirocrew://remote-crew/add/now?host=h", "unknown route"],
    ["kirocrew://remote-crew/add", "missing host"],
    ["kirocrew://remote-crew/add?name=Dev", "missing host"],
    ["kirocrew://remote-crew/add?host=h&connect=1", "unknown query parameter"],
    ["kirocrew://remote-crew/add?host=h&remote_bin=%2Ftmp%2Fx", "unknown query parameter"],
    ["kirocrew://remote-crew/add?host=h&token=abc", "unknown query parameter"],
    ["kirocrew://remote-crew/add?host=h&HOST=h", "unknown query parameter"],
    ["kirocrew://remote-crew/add?host=a&host=b", "repeated query parameter"],
    ["kirocrew://remote-crew/add?host=h&name=a&name=b", "repeated query parameter"],
    ["kirocrew://remote-crew/add?host=", "invalid host"],
    ["kirocrew://remote-crew/add?host=-oProxyCommand%3Dcalc", "invalid host"],
    ["kirocrew://remote-crew/add?host=h&user=-oProxyCommand%3Dcalc", "invalid host"],
    ["kirocrew://remote-crew/add?host=a%20b", "invalid host"],
    ["kirocrew://remote-crew/add?host=%20devbox", "invalid host"],
    ["kirocrew://remote-crew/add?host=a%3Bb", "invalid host"],
    ["kirocrew://remote-crew/add?host=me%40h&user=you", "invalid host"],
    ["kirocrew://remote-crew/add?host=h&user=", "invalid host"],
    ["kirocrew://remote-crew/add?host=h&user=a%40b", "invalid host"],
    [`kirocrew://remote-crew/add?host=${"a".repeat(256)}`, "invalid host"],
    [`kirocrew://remote-crew/add?host=${"a".repeat(250)}&user=abcde`, "invalid host"],
    ["kirocrew://remote-crew/add?host=h&port=", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&port=0", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&port=05476", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&port=65536", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&port=-1", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&port=80abc", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&port=%E0%A5%AB", "invalid port"],
    ["kirocrew://remote-crew/add?host=h&name=", "invalid name"],
    ["kirocrew://remote-crew/add?host=h&name=%20%20", "invalid name"],
    ["kirocrew://remote-crew/add?host=h&name=a%0Ab", "invalid name"],
    ["kirocrew://remote-crew/add?host=h&name=a%00b", "invalid name"],
    ["kirocrew://remote-crew/add?host=h&name=%E2%80%AEevil", "invalid name"],
    ["kirocrew://remote-crew/add?host=h&name=a%E2%80%8Bb", "invalid name"],
    [`kirocrew://remote-crew/add?host=h&name=${"a".repeat(201)}`, "invalid name"],
    // The authority carries no credentials or port, and a fragment is refused,
    // exactly as for the other shapes.
    ["kirocrew://me@remote-crew/add?host=h", "credentials or port in URL"],
    ["kirocrew://remote-crew:22/add?host=h", "credentials or port in URL"],
    ["kirocrew://remote-crew/add?host=h#connect", "fragment not allowed"],
    [`kirocrew://remote-crew/add?host=h&name=${"a".repeat(8192)}`, "link too long"],
  ];
  for (const [raw, reason] of refused) {
    it(`${JSON.stringify(raw).slice(0, 70)} -> ${reason}`, () => {
      assert.deepEqual(resolveDeepLink(raw), { ok: false, reason });
    });
  }

  it("caps the whole link at 8192 characters and the label at 200 code points", () => {
    const head = "kirocrew://remote-crew/add?host=h&name=";
    assert.equal(resolveDeepLink(head + "a".repeat(200)).ok, true);
    // 200 astral characters are 400 UTF-16 units; the registry counts 200.
    assert.equal(resolveDeepLink(head + encodeURIComponent("\u{1F680}".repeat(200))).ok, true);
    assert.equal(resolveDeepLink(head + encodeURIComponent("\u{1F680}".repeat(201))).reason, "invalid name");
    const atCap = "kirocrew://remote-crew/add?host=h&name=" + "%41".repeat(Math.floor((8192 - head.length) / 3));
    assert.ok(atCap.length <= 8192);
    assert.equal(resolveDeepLink(atCap).reason, "invalid name");
    assert.equal(resolveDeepLink(atCap + "%41%41%41").reason, "link too long");
  });

  it("never returns a route outside the Remote Crew page or with a key the form does not take", () => {
    const probes = [
      "kirocrew://remote-crew/add?host=h&name=%2F..%2F..%2Fchat",
      "kirocrew://remote-crew/add?host=h&name=x%26token%3Dabc",
      "kirocrew://remote-crew/add?host=h&name=x%23frag",
      "kirocrew://remote-crew/../chat?sid=k",
      "kirocrew://remote-crew/add/../../apps/detail/mochi",
      "kirocrew://remote-crew/%61dd?host=h",
    ];
    for (const raw of probes) {
      const r = resolveDeepLink(raw);
      if (!r.ok || !r.route.startsWith("/settings/")) continue;
      const url = new URL(r.route, "http://x");
      assert.equal(url.pathname, "/settings/instances", raw);
      assert.equal(url.hash, "", raw);
      for (const key of url.searchParams.keys()) assert.ok(["host", "port", "name"].includes(key), `${raw}: ${key}`);
    }
  });
});

describe("isSshHost agrees with the gateway's validate_ssh_host", () => {
  // test/test_cli_open.py runs the same hosts through validate_ssh_host, so the
  // two cannot drift apart without one side going red.
  const samples = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "ssh-host-samples.json"), "utf8"));

  it("accepts every valid sample", () => {
    assert.ok(samples.valid.length > 0);
    for (const host of samples.valid) assert.equal(isSshHost(host), true, JSON.stringify(host));
  });

  it("refuses every invalid sample", () => {
    assert.ok(samples.invalid.length > 0);
    for (const host of samples.invalid) assert.equal(isSshHost(host), false, JSON.stringify(host));
  });

  it("refuses surrounding whitespace the gateway would strip, non-strings, and hosts over the cap", () => {
    for (const host of [" devbox", "devbox ", "devbox\n", "\tdevbox"]) assert.equal(isSshHost(host), false, JSON.stringify(host));
    for (const value of [undefined, null, 7, ["devbox"], { host: "devbox" }]) assert.equal(isSshHost(value), false);
    assert.equal(isSshHost("a".repeat(255)), true);
    assert.equal(isSshHost("a".repeat(256)), false);
  });
});

describe("isCrewName", () => {
  it("takes an ordinary label, punctuation and non-Latin scripts included", () => {
    for (const name of ["Dev box", "devbox-1", "Café & co", "开发机", "Team's box (us-west-2)"]) {
      assert.equal(isCrewName(name), true, name);
    }
  });
  it("refuses blank, control and invisible formatting characters", () => {
    for (const name of ["", "   ", "a\tb", "a\u0007b", "a\u0085b", "a\u200Bb", "a\u202Eb", "a\u2066b", "\uFEFFa"]) {
      assert.equal(isCrewName(name), false, JSON.stringify(name));
    }
    for (const value of [undefined, null, 7, ["a"]]) assert.equal(isCrewName(value), false);
  });
});

describe("isAppName agrees with the manifest grammar", () => {
  // test/test_cli_open.py runs the same names through KEBAB_RE, so the two
  // grammars cannot drift apart without one side going red.
  const samples = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "app-name-samples.json"), "utf8"));

  it("accepts every valid sample", () => {
    assert.ok(samples.valid.length > 0);
    for (const name of samples.valid) assert.equal(isAppName(name), true, JSON.stringify(name));
  });

  it("refuses every invalid sample", () => {
    assert.ok(samples.invalid.length > 0);
    for (const name of samples.invalid) assert.equal(isAppName(name), false, JSON.stringify(name));
  });

  it("refuses non-strings and names over the length cap", () => {
    for (const value of [undefined, null, 7, ["a"], { name: "a" }]) assert.equal(isAppName(value), false);
    assert.equal(isAppName("a".repeat(128)), true);
    assert.equal(isAppName("a".repeat(129)), false);
  });
});

describe("resolveDeepLink: a session on a remote crew", () => {
  it("routes crew + sid with no sid parameter an older dashboard would read", () => {
    const r = resolveDeepLink("kirocrew://chat?crew=dev-box&sid=hook%3Acos%3Amenubar-chat");
    assert.deepEqual(r, {
      ok: true,
      route: "/chat?crew=dev-box&crewSid=hook%3Acos%3Amenubar-chat",
      slotKey: "hook:cos:menubar-chat",
    });
    assert.equal(new URL(r.route, "http://x.invalid").searchParams.has("sid"), false);
    assert.equal(resolveDeepLink("kirocrew://chat?sid=k&crew=dev-box").route, "/chat?crew=dev-box&crewSid=k");
  });

  it("a crew that is not a crew id routes to the value-free error, never silence", () => {
    for (const crew of ["Work%20Box", "Dev", "-x", "a%2Fb", ""]) {
      assert.deepEqual(resolveDeepLink(`kirocrew://chat?crew=${crew}&sid=k`), {
        ok: true,
        route: "/chat?crewError=1",
        slotKey: "",
      }, crew);
    }
  });

  it("caps the key at 128 characters and keeps the leading-character rule", () => {
    assert.equal(resolveDeepLink(`kirocrew://chat?crew=c&sid=${"a".repeat(128)}`).ok, true);
    for (const sid of ["a".repeat(129), "..", ".", "-x", "a%20b"]) {
      assert.deepEqual(resolveDeepLink(`kirocrew://chat?crew=c&sid=${sid}`), { ok: false, reason: "invalid sid" }, sid);
    }
  });

  it("refuses a third parameter or a repeated crew", () => {
    for (const raw of [
      "kirocrew://chat?crew=c&sid=k&token=t",
      "kirocrew://chat?crew=c&crew=d&sid=k",
      "kirocrew://chat?crew=c",
      "kirocrew://chat?crew=c&slot=k",
    ]) {
      const r = resolveDeepLink(raw);
      assert.equal(r.ok, false, raw);
    }
  });

  it("the crew key rule is the slot-key rule capped within the hint store's limit", () => {
    const source = fs.readFileSync(path.join(__dirname, "..", "deep-link.js"), "utf8");
    const pane = fs.readFileSync(path.join(__dirname, "..", "..", "src", "lib", "paneLastSlot.ts"), "utf8");
    assert.match(source, /const SLOT_KEY_RE = \/\^\[A-Za-z0-9\]\[A-Za-z0-9\._:-\]\{0,199\}\$\/;/);
    // The hint store holds every key a crew link can carry (128 <= 259).
    assert.match(pane, /\/\^\[A-Za-z0-9\._:-\]\{1,259\}\$\//);
    assert.match(source, /const CREW_SLOT_KEY_RE = \/\^\[A-Za-z0-9\]\[A-Za-z0-9\._:-\]\{0,127\}\$\/;/);
    // The pane's check on the posted key must accept exactly what the resolver let through.
    const crewLink = fs.readFileSync(path.join(__dirname, "..", "..", "src", "lib", "crewDeepLink.ts"), "utf8");
    assert.match(crewLink, /\/\^\[A-Za-z0-9\]\[A-Za-z0-9\._:-\]\{0,127\}\$\/\.test\(v\)/);
  });
});

describe("resolveDeepLink: the Bots page", () => {
  it("members routes to the Bots page and carries no session", () => {
    assert.deepEqual(resolveDeepLink("kirocrew://members"), { ok: true, route: "/members", slotKey: "" });
    assert.deepEqual(resolveDeepLink("KIROCREW://MEMBERS"), { ok: true, route: "/members", slotKey: "" });
  });

  it("members?member= routes to that Bot by its roster name", () => {
    assert.deepEqual(resolveDeepLink("kirocrew://members?member=code-reviewer"), {
      ok: true,
      route: "/members?member=code-reviewer",
      slotKey: "",
    });
  });

  it("re-encodes the name rather than copying the input", () => {
    for (const [raw, name] of [
      ["kirocrew://members?member=Code%20Reviewer", "Code Reviewer"],
      ["kirocrew://members?member=C%2B%2B", "C++"],
      ["kirocrew://members?member=%F0%9F%98%80%20bot", "\u{1F600} bot"],
      ["kirocrew://members?member=P%C3%A9bble", "P\u00e9bble"],
    ]) {
      const r = resolveDeepLink(raw);
      assert.deepEqual(r, { ok: true, route: `/members?member=${encodeURIComponent(name)}`, slotKey: "" }, raw);
      assert.equal(new URL(r.route, "http://x.invalid").searchParams.get("member"), name, raw);
    }
  });

  it("refuses anything but one member parameter on the bare page", () => {
    for (const [raw, reason] of [
      ["kirocrew://members?member=", "invalid member name"],
      ["kirocrew://members?member=a%E2%80%AEb", "invalid member name"],
      ["kirocrew://members?member=a%0Ab", "invalid member name"],
      ["kirocrew://members?member=a%E2%80%8Db", "invalid member name"],
      ["kirocrew://members?member=a&member=b", "repeated query parameter"],
      ["kirocrew://members?create=1", "unknown query parameter"],
      ["kirocrew://members?member=a&create=1", "unknown query parameter"],
      ["kirocrew://members?team=core", "unknown query parameter"],
      ["kirocrew://members?member=a&sid=k", "unknown query parameter"],
      ["kirocrew://members/fixer", "unknown route"],
      ["kirocrew://members/detail?member=a", "unknown route"],
      ["kirocrew://members?member=a#profile", "fragment not allowed"],
    ]) {
      assert.deepEqual(resolveDeepLink(raw), { ok: false, reason }, raw);
    }
  });

  it("caps the name at the gateway's 500 code points and the whole link at 8192 characters", () => {
    const emoji = "\u{1F600}".repeat(500);
    assert.equal(resolveDeepLink(`kirocrew://members?member=${"a".repeat(500)}`).ok, true);
    assert.equal(resolveDeepLink(`kirocrew://members?member=${encodeURIComponent(emoji)}`).ok, true);
    assert.deepEqual(resolveDeepLink(`kirocrew://members?member=${"a".repeat(501)}`), {
      ok: false,
      reason: "invalid member name",
    });
    assert.deepEqual(resolveDeepLink(`kirocrew://members?member=${"a".repeat(8192)}`), {
      ok: false,
      reason: "link too long",
    });
    const head = "kirocrew://members?member=";
    const atCap = head + "%F0%9F%98%80".repeat(Math.floor((8192 - head.length) / 12));
    assert.ok(atCap.length <= 8192 && atCap.length > 8192 - 12);
    assert.equal(resolveDeepLink(atCap + "a".repeat(8192 - atCap.length)).reason, "invalid member name");
    assert.equal(resolveDeepLink(atCap + "a".repeat(8193 - atCap.length)).reason, "link too long");
  });

  it("decodes + to a space, so a name holding + must be percent-encoded", () => {
    assert.equal(resolveDeepLink("kirocrew://members?member=a+b").route, "/members?member=a%20b");
    assert.equal(resolveDeepLink("kirocrew://members?member=C%2B%2B").route, "/members?member=C%2B%2B");
  });

  it("never returns a route outside the Bots page or with a key the page does not take", () => {
    const probes = [
      "kirocrew://members?member=fixer",
      "kirocrew://members?member=%2F..%2Fsettings",
      "kirocrew://members?member=x%26create%3D1",
      "kirocrew://members?member=javascript:alert(1)",
      "kirocrew://members/../chat?member=x",
      "kirocrew://members?member=x%0D%0Ainjected",
    ];
    let resolved = 0;
    for (const raw of probes) {
      const r = resolveDeepLink(raw);
      if (!r.ok) continue;
      resolved += 1;
      const url = new URL(r.route, "http://x.invalid");
      assert.equal(url.pathname, "/members", raw);
      assert.deepEqual([...url.searchParams.keys()], ["member"], raw);
      assert.match(r.route, /^\/members\?member=[A-Za-z0-9_.~!*'()%-]+$/, raw);
    }
    assert.ok(resolved >= 3, `only ${resolved} probes resolved`);
  });
});

describe("isMemberName admits every name the gateway can hold", () => {
  // test/test_cli_open.py runs the same names through is_readable_member_name.
  const samples = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures", "member-name-samples.json"), "utf8"));

  it("accepts every readable sample", () => {
    assert.ok(samples.readable.length > 0);
    for (const name of samples.readable) assert.equal(isMemberName(name), true, JSON.stringify(name));
  });

  it("refuses every refused sample", () => {
    assert.ok(samples.refused.length > 0);
    for (const name of samples.refused) assert.equal(isMemberName(name), false, JSON.stringify(name));
  });

  it("counts code points, not UTF-16 units, and refuses non-strings", () => {
    for (const value of [undefined, null, 7, ["a"], { name: "a" }]) assert.equal(isMemberName(value), false);
    assert.equal(isMemberName("\u{1F600}".repeat(500)), true);
    assert.equal(isMemberName("\u{1F600}".repeat(501)), false);
    assert.equal(isMemberName("\ud83d"), false);
  });
});

describe("resolveDeepLink accepts a connect link", () => {
  const nonce = "ccn_4Qm8aZ0x9Yb7Kc6Ld5Me4Nf3Og2Ph1Q";

  it("connect/<provider>?n=<nonce> routes to that provider's connect page", () => {
    assert.deepEqual(resolveDeepLink(`kirocrew://connect/notes-app?n=${nonce}`), {
      ok: true,
      route: `/connect/notes-app?n=${nonce}`,
      slotKey: "",
    });
    assert.deepEqual(resolveDeepLink(`KIROCREW://CONNECT/demo?n=${"a".repeat(16)}`), {
      ok: true,
      route: `/connect/demo?n=${"a".repeat(16)}`,
      slotKey: "",
    });
  });

  it("takes the provider and the nonce at their bounds", () => {
    const provider = "p".repeat(64);
    assert.equal(resolveDeepLink(`kirocrew://connect/${provider}?n=${nonce}`).ok, true);
    assert.equal(resolveDeepLink(`kirocrew://connect/demo?n=${"Z".repeat(128)}`).ok, true);
  });

  const refused = [
    ["kirocrew://connect", "unknown route"],
    [`kirocrew://connect?n=${nonce}`, "unknown route"],
    [`kirocrew://connect/notes-app/extra?n=${nonce}`, "unknown route"],
    [`kirocrew://connect//notes-app?n=${nonce}`, "unknown route"],
    [`kirocrew://connect/Notes-App?n=${nonce}`, "invalid provider"],
    [`kirocrew://connect/kiro--files?n=${nonce}`, "invalid provider"],
    [`kirocrew://connect/kiro%2Dfiles?n=${nonce}`, "invalid provider"],
    [`kirocrew://connect/${"p".repeat(65)}?n=${nonce}`, "invalid provider"],
    ["kirocrew://connect/notes-app", "missing nonce"],
    ["kirocrew://connect/notes-app?", "missing nonce"],
    [`kirocrew://connect/notes-app?n=${nonce}&n=${nonce}`, "unknown query parameter"],
    [`kirocrew://connect/notes-app?n=${nonce}&sid=k`, "unknown query parameter"],
    [`kirocrew://connect/notes-app?token=${nonce}`, "unknown query parameter"],
    ["kirocrew://connect/notes-app?n=", "invalid nonce"],
    [`kirocrew://connect/notes-app?n=${"a".repeat(15)}`, "invalid nonce"],
    [`kirocrew://connect/notes-app?n=${"a".repeat(129)}`, "invalid nonce"],
    ["kirocrew://connect/notes-app?n=aaaaaaaa%41aaaaaaaa", "invalid nonce"],
    ["kirocrew://connect/notes-app?n=aaaaaaaa+aaaaaaaa", "invalid nonce"],
    ["kirocrew://connect/notes-app?n=aaaaaaaa.aaaaaaaa", "invalid nonce"],
    [`kirocrew://connect/notes-app?n=${nonce}#x`, "fragment not allowed"],
    [`kirocrew://connect:5476/notes-app?n=${nonce}`, "credentials or port in URL"],
  ];
  for (const [raw, reason] of refused) {
    it(`${JSON.stringify(raw).slice(0, 60)} -> ${reason}`, () => {
      const r = resolveDeepLink(raw);
      assert.equal(r.ok, false);
      assert.equal(r.reason, reason);
    });
  }

  it("never returns a connect route outside the admitted characters", () => {
    for (const raw of [
      "kirocrew://connect/notes-app?n=%0D%0Ainjected-aaaaaaaa",
      "kirocrew://connect/notes-app?n=..%2F..%2Fsettings-aaaa",
      "kirocrew://connect/..%2Fsettings?n=aaaaaaaaaaaaaaaa",
      "kirocrew://connect/notes-app/../../chat?n=aaaaaaaaaaaaaaaa",
    ]) {
      const r = resolveDeepLink(raw);
      if (r.ok) assert.match(r.route, /^\/connect\/[a-z0-9-]+\?n=[A-Za-z0-9_-]{16,128}$/, raw);
    }
  });
});

describe("resolveDeepLink refuses everything else", () => {
  const refused = [
    ["", "empty"],
    ["not a url", "unparseable"],
    ["https://github.com/kirodotdev/KiroCrew", "wrong scheme"],
    ["kirocrew://user:pw@chat", "credentials or port in URL"],
    ["kirocrew://chat:5476", "credentials or port in URL"],
    ["kirocrew://chat#frag", "fragment not allowed"],
    ["kirocrew://evil", "unknown route"],
    ["kirocrew://chat/extra?sid=x", "unknown route"],
    ["kirocrew://settings", "unknown route"],
    ["kirocrew://settings/browser", "unknown route"],
    ["kirocrew://artifacts/cr-queue", "unknown route"],
    ["kirocrew://chat", "missing sid"],
    ["kirocrew://chat?token=abc", "unknown query parameter"],
    ["kirocrew://chat?sid=a&token=b", "unknown query parameter"],
    ["kirocrew://chat?sid=a&sid=b", "unknown query parameter"],
    ["kirocrew://?sid=x", "unknown route"],
    ["kirocrew://chat?sid=", "invalid sid"],
    ["kirocrew://chat?sid=%3Cscript%3E", "invalid sid"],
    ["kirocrew://chat?sid=a%20b", "invalid sid"],
    ["kirocrew://chat?sid=-leading-dash", "invalid sid"],
    [`kirocrew://chat?sid=${"a".repeat(201)}`, "invalid sid"],
    // Under apps/ only the detail page is a target: not the store pages, not the
    // app's own page, and nothing the page could read as an instruction.
    ["kirocrew://apps", "unknown route"],
    ["kirocrew://apps/library", "unknown route"],
    ["kirocrew://apps/-/updates", "unknown route"],
    ["kirocrew://apps/keeb-crew", "unknown route"],
    ["kirocrew://apps/migrate/keeb-crew", "unknown route"],
    ["kirocrew://apps/detail", "unknown route"],
    ["kirocrew://apps/detail/keeb-crew/settings", "unknown route"],
    ["kirocrew://apps/detail/keeb-crew?autoAction=install", "unknown query parameter"],
    ["kirocrew://apps/detail/keeb-crew?sid=x", "unknown query parameter"],
    ["kirocrew://apps/detail/keeb-crew#enable", "fragment not allowed"],
    ["kirocrew://apps:5476/detail/keeb-crew", "credentials or port in URL"],
  ];
  for (const [raw, reason] of refused) {
    it(`${JSON.stringify(raw).slice(0, 60)} -> ${reason}`, () => {
      const r = resolveDeepLink(raw);
      assert.equal(r.ok, false);
      assert.equal(r.reason, reason);
    });
  }

  it("never returns a route containing characters outside the admitted set", () => {
    const probes = [
      "kirocrew://chat?sid=%0D%0Ainjected",
      "kirocrew://chat?sid=x%00y",
      "kirocrew://chat?sid=javascript:alert(1)",
      "kirocrew://chat?sid=..%2F..%2Fetc",
    ];
    for (const raw of probes) {
      const r = resolveDeepLink(raw);
      if (r.ok) assert.match(r.route, /^\/chat\?sid=[A-Za-z0-9._%-]*$/, raw);
    }
    const appProbes = [
      "kirocrew://apps/detail/%0D%0Ainjected",
      "kirocrew://apps/detail/x%00y",
      "kirocrew://apps/detail/javascript:alert(1)",
      "kirocrew://apps/detail/..%2F..%2Fsettings",
      "kirocrew://apps/detail/keeb-crew%3Fautoaction%3Dinstall",
    ];
    for (const raw of appProbes) {
      const r = resolveDeepLink(raw);
      if (r.ok) assert.match(r.route, /^\/apps\/detail\/[a-z0-9-]+$/, raw);
    }
  });

  it("dot-segments are normalized by the URL parser and cannot escape the chat route", () => {
    // WHATWG parsing collapses `..` before this module sees the path, so a
    // traversal attempt lands on the chat route's root or on a refused path.
    assert.deepEqual(resolveDeepLink("kirocrew://chat/..?sid=k"), { ok: true, route: "/chat?sid=k", slotKey: "k" });
    assert.deepEqual(resolveDeepLink("kirocrew://chat/%2e%2e?sid=k"), { ok: true, route: "/chat?sid=k", slotKey: "k" });
    for (const raw of ["kirocrew://chat/../settings?sid=k", "kirocrew://settings/../chat?sid=k"]) {
      const r = resolveDeepLink(raw);
      if (r.ok) assert.match(r.route, /^\/chat\?sid=k$/, raw);
      else assert.equal(r.reason, "unknown route", raw);
    }
  });

  it("dot-segments cannot turn an app link into another route", () => {
    // `..` is collapsed before the segments are read, so a traversal lands on
    // a two-segment detail path (rebuilt under /apps/detail/) or is refused.
    assert.deepEqual(resolveDeepLink("kirocrew://apps/../detail/mochi"), { ok: true, route: "/apps/detail/mochi", slotKey: "" });
    for (const raw of [
      "kirocrew://apps/detail/../library",
      "kirocrew://apps/detail/../../settings",
      "kirocrew://apps/detail/keeb-crew/../../../settings",
      "kirocrew://chat/../apps/detail/mochi?sid=k",
    ]) {
      const r = resolveDeepLink(raw);
      if (r.ok) assert.match(r.route, /^\/apps\/detail\/[a-z0-9-]+$/, raw);
      else assert.equal(r.reason, "unknown route", raw);
    }
  });
});

describe("resolveDeepLink: the desktop agent's link", () => {
  it("ask shows the panel, with the agent's setup page as the route it opens when not offered", () => {
    assert.equal(DESKTOP_AGENT_SETUP_ROUTE, "/settings/computer-use");
    // The scheme and host, as for every shape, in any ASCII case.
    for (const raw of ["kirocrew://ask", "KIROCREW://ASK", "kIROcREW://aSk"]) {
      assert.deepEqual(
        resolveDeepLink(raw),
        { ok: true, route: "/settings/computer-use", slotKey: "", desktopAgent: "ask" },
        raw,
      );
    }
  });

  it("ask/quit is the Ask app's Quit, which opens no route", () => {
    // The scheme and host in any ASCII case, the path exactly.
    for (const raw of ["kirocrew://ask/quit", "KIROCREW://ASK/quit", "kIROcREW://aSk/quit"]) {
      assert.deepEqual(resolveDeepLink(raw), { ok: true, route: "", slotKey: "", desktopAgent: "ask-quit" }, raw);
    }
  });

  it("ask/close is no link: the Ask app's one other link is its Quit's", () => {
    for (const raw of ["kirocrew://ask/close", "KIROCREW://ASK/close"]) {
      assert.deepEqual(resolveDeepLink(raw), { ok: false, reason: "unknown route" }, raw);
    }
  });

  // Each one a spelling that WHATWG URL parsing turns into the link or into
  // another path under it (dot segments resolved, tabs, newlines and edge
  // spaces or controls dropped, an empty user, password or port taken), or a
  // near miss: only the exact strings are the Ask app's.
  it("refuses every spelling that is not exactly one of the links", () => {
    for (const raw of [
      "kirocrew://ask/./quit",
      "kirocrew://ask/x/../quit",
      "kirocrew://ask/%2e/quit",
      "kirocrew://ask/quit/..",
      "kirocrew://ask/quit/.",
      "kirocrew://ask/qu\tit",
      "kirocrew://ask/quit\n",
      " kirocrew://ask/quit",
      "kirocrew://ask/quit\u0000",
      "kirocrew://ask:/quit",
      "kirocrew://@ask/quit",
      "kirocrew://ask/QUIT",
      "\u212Airocrew://ask/quit",
      "kirocrew://ask/./close",
      "kirocrew://ask/x/../close",
      "kirocrew://ask/%2e/close",
      "kirocrew://ask/%2E/close",
      "kirocrew://ask/..",
      "kirocrew://ask/.",
      "kirocrew://ask/close/..",
      "kirocrew://as\tk/clo\nse",
      "kirocrew://ask\t",
      "kirocrew://ask\r\n",
      " kirocrew://ask ",
      "kirocrew://ask ",
      "\u0001kirocrew://ask",
      "kirocrew://ask/close\u0000",
      "kirocrew://ask/close\u001f",
      "kirocrew://ask:",
      "kirocrew://ask:/close",
      "kirocrew://@ask",
      "kirocrew://:@ask",
      "kirocrew://@ask/close",
      "kirocrew://ask/",
      "kirocrew://ask/CLOSE",
      "\u212Airocrew://ask",
    ]) {
      const resolved = resolveDeepLink(raw);
      assert.equal(resolved.ok, false, JSON.stringify(raw));
      assert.equal("desktopAgent" in resolved, false, JSON.stringify(raw));
    }
  });

  it("no other link names the desktop agent", () => {
    for (const raw of [
      "kirocrew://",
      "kirocrew://chat?sid=k",
      "kirocrew://members",
      "kirocrew://apps/detail/mochi",
      "kirocrew://connect/demo?n=aaaaaaaaaaaaaaaa",
    ]) {
      assert.equal("desktopAgent" in resolveDeepLink(raw), false, raw);
    }
  });

  const refused = [
    // Each carries nothing: no query, not even an empty one, and no fragment.
    ["kirocrew://ask?", "unknown query parameter"],
    ["kirocrew://ask?sid=k", "unknown query parameter"],
    ["kirocrew://ask/close?", "unknown query parameter"],
    ["kirocrew://ask/close?now=1", "unknown query parameter"],
    ["kirocrew://ask#", "fragment not allowed"],
    ["kirocrew://ask#panel", "fragment not allowed"],
    ["kirocrew://ask/close#", "fragment not allowed"],
    ["kirocrew://ask/quit?", "unknown query parameter"],
    ["kirocrew://ask/quit?now=1", "unknown query parameter"],
    ["kirocrew://ask/quit#", "fragment not allowed"],
    // One path only, spelled exactly.
    ["kirocrew://ask/more", "unknown route"],
    ["kirocrew://ask/close/", "unknown route"],
    ["kirocrew://ask//close", "unknown route"],
    ["kirocrew://ask/close/more", "unknown route"],
    ["kirocrew://ask/Close", "unknown route"],
    ["kirocrew://ask/%63lose", "unknown route"],
    ["kirocrew://ask/close%2F", "unknown route"],
    ["kirocrew://ask/quit/", "unknown route"],
    ["kirocrew://ask//quit", "unknown route"],
    ["kirocrew://ask/quit/more", "unknown route"],
    ["kirocrew://ask/Quit", "unknown route"],
    ["kirocrew://ask/%71uit", "unknown route"],
    ["kirocrew://ask/quit%2F", "unknown route"],
    ["kirocrew://ask:5476/quit", "credentials or port in URL"],
    ["kirocrew://ask/open", "unknown route"],
    ["kirocrew:ask", "unknown route"],
    ["kirocrew:///ask", "unknown route"],
    ["kirocrew://user:pw@ask", "credentials or port in URL"],
    ["kirocrew://ask:5476/close", "credentials or port in URL"],
  ];
  for (const [raw, reason] of refused) {
    it(`${raw} -> ${reason}`, () => {
      assert.deepEqual(resolveDeepLink(raw), { ok: false, reason });
    });
  }
});

describe("deepLinkFromArgv", () => {
  it("picks the kirocrew URL out of a Windows/Linux second-instance argv", () => {
    assert.equal(
      deepLinkFromArgv(["/usr/bin/kirocrew", "--no-sandbox", "kirocrew://chat?sid=x"]),
      "kirocrew://chat?sid=x",
    );
  });
  it("answers empty for a macOS launch (no URL in argv) and for junk", () => {
    assert.equal(deepLinkFromArgv(["/Applications/KiroCrew.app/Contents/MacOS/KiroCrew"]), "");
    assert.equal(deepLinkFromArgv(["x", "https://example.com"]), "");
    assert.equal(deepLinkFromArgv(null), "");
  });
  it("takes the last URL when more than one is present", () => {
    assert.equal(deepLinkFromArgv(["bin", "kirocrew://chat?sid=a", "kirocrew://chat?sid=b"]), "kirocrew://chat?sid=b");
  });
});

describe("the scheme is registered with electron-builder", () => {
  it("package.json build.protocols names the same scheme the resolver accepts", () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));
    const protocols = pkg.build && pkg.build.protocols;
    assert.ok(Array.isArray(protocols) && protocols.length, "build.protocols is declared");
    const schemes = protocols.flatMap((p) => p.schemes || []);
    assert.ok(schemes.includes(SCHEME), `protocols.schemes includes ${SCHEME}`);
  });
});
