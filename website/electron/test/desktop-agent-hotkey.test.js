"use strict";

// The desktop agent's global shortcut and settings (runtime/desktop-agent/):
// nothing registered before setup, a chord another shell owner reserves or
// another program holds refused, the chord released on disable, on a change,
// when the gateway is no longer this app's and at quit, and offered only for a
// gateway this app spawned.

const { test } = require("node:test");
const assert = require("node:assert/strict");

const { BOUNDED, harness, fakeGlobalShortcut } = require("./desktop-agent-test-helpers");
const { createShortcutReservations } = require("../shell-shortcut-reservations");
const { parseRecordedHotkey } = require("../global-hotkey");
const {
  createDesktopAgentHotkey, RESERVATION_OWNER, SUGGESTED_HOTKEY,
} = require("../runtime/desktop-agent/hotkey");
const { ENABLED_KEY, HOTKEY_KEY } = require("../runtime/desktop-agent/index");

const SET = "desktop-agent:set-config";
const GET = "desktop-agent:get-config";

async function enabled(h, hotkey = SUGGESTED_HOTKEY) {
  const settings = h.dashboard();
  assert.deepEqual(await h.invoke(SET, settings, { enabled: true, hotkey }), { ok: true, error: "" });
  return settings;
}

test("nothing is registered or reserved before setup", BOUNDED, async () => {
  const h = harness();
  await h.agent.refresh();
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.deepEqual(h.globalShortcut.log, []);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false);
  assert.deepEqual(await h.invoke(GET, h.dashboard()), {
    enabled: false, hotkey: "", suggested: SUGGESTED_HOTKEY, offered: true, owned: true, askApp: false, registered: "", menuBarIcon: true, stopsOutside: true,
  });
  assert.equal(h.globalShortcut.registered.size, 0, "a settings read registers nothing");
  assert.deepEqual(h.agent.trayItems(), [], "no tray item while the agent is off");
});

test("setup's chord is reserved for the shell and registered", BOUNDED, async () => {
  const h = harness();
  await enabled(h);
  assert.deepEqual([...h.globalShortcut.registered.keys()], [SUGGESTED_HOTKEY]);
  assert.equal(h.reservations.isReserved("Cmd+Shift+Space"), true, "kept from apps");
  assert.equal(h.reservations.isReserved("Cmd+Shift+Space", "", { except: RESERVATION_OWNER }), false);
  assert.equal(h.store.data[ENABLED_KEY], true);
  assert.equal(h.store.data[HOTKEY_KEY], SUGGESTED_HOTKEY);
  assert.equal(RESERVATION_OWNER, "shell:desktop-agent");
  // The same chord saved again is this owner's own, not a collision.
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { hotkey: SUGGESTED_HOTKEY }), { ok: true, error: "" });
  assert.deepEqual([...h.globalShortcut.registered.keys()], [SUGGESTED_HOTKEY]);
});

test("a chord another shell owner reserves is refused and nothing changes", BOUNDED, async () => {
  const h = harness();
  h.reservations.reserve("shell:summon-hotkey", ["Cmd+Shift+Space"]);
  assert.deepEqual(
    await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }),
    { ok: false, error: "reserved" },
  );
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.deepEqual(h.store.writes, []);
  // Its own chord stays held when a later change asks for a reserved one.
  await enabled(h, "Cmd+Alt+Space");
  assert.deepEqual(
    await h.invoke(SET, h.dashboard(), { hotkey: "Cmd+Shift+Space" }),
    { ok: false, error: "reserved" },
  );
  assert.deepEqual([...h.globalShortcut.registered.keys()], ["Cmd+Alt+Space"]);
  assert.equal(h.store.data[HOTKEY_KEY], "Cmd+Alt+Space");
});

test("a chord another program holds is refused, and the previous chord is put back", BOUNDED, async () => {
  const h = harness({ taken: ["Cmd+Shift+K"], throws: ["Cmd+Shift+J"] });
  assert.deepEqual(
    await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: "Cmd+Shift+K" }),
    { ok: false, error: "unavailable" },
  );
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.equal(h.reservations.isReserved("Cmd+Shift+K"), false, "a refused chord is not kept reserved");
  assert.deepEqual(h.store.writes, []);

  await enabled(h);
  for (const refused of ["Cmd+Shift+K", "Cmd+Shift+J"]) {
    assert.deepEqual(
      await h.invoke(SET, h.dashboard(), { hotkey: refused }),
      { ok: false, error: "unavailable" },
      refused,
    );
    assert.deepEqual([...h.globalShortcut.registered.keys()], [SUGGESTED_HOTKEY], "the old chord is held again");
    assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true);
    assert.equal(h.reservations.isReserved(refused), false);
    assert.equal(h.store.data[HOTKEY_KEY], SUGGESTED_HOTKEY);
  }
});

test("turning the agent off releases the chord and its reservation", BOUNDED, async () => {
  const h = harness();
  await enabled(h);
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: false }), { ok: true, error: "" });
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false);
  assert.equal(h.store.data[ENABLED_KEY], false);
  assert.equal(h.store.data[HOTKEY_KEY], SUGGESTED_HOTKEY, "the chord is remembered for the next turn-on");
  // Clearing the chord with the agent on releases it too.
  await enabled(h);
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { hotkey: "" }), { ok: true, error: "" });
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false);
});

test("a new chord releases the old one first", BOUNDED, async () => {
  const h = harness();
  await enabled(h);
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { hotkey: "Cmd+Alt+Space" }), { ok: true, error: "" });
  assert.deepEqual([...h.globalShortcut.registered.keys()], ["Cmd+Alt+Space"]);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false);
  assert.equal(h.reservations.isReserved("Cmd+Alt+Space"), true);
  const order = h.globalShortcut.log.slice(-2);
  assert.deepEqual(order, [["unregister", SUGGESTED_HOTKEY], ["register", "Cmd+Alt+Space"]]);
});

test("quitting releases only this owner's chord", BOUNDED, async () => {
  const h = harness();
  await enabled(h);
  h.agent.dispose();
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false);
  // The fake's unregisterAll throws; dispose never reaches it.
  assert.ok(h.globalShortcut.log.some(([kind, a]) => kind === "unregister" && a === SUGGESTED_HOTKEY));
  await h.agent.refresh();
  assert.equal(h.globalShortcut.registered.size, 0, "nothing comes back after quit");
  assert.deepEqual(await h.invoke(SET, h.dashboard(), { enabled: true }), { ok: false, error: "unavailable" });
});

test("a gateway this app did not spawn is not offered, and nothing registers", BOUNDED, async () => {
  const cases = [
    { ownership: "reused-local" },
    { ownership: "reused-service" },
    { ownership: "none" },
    { listener: async () => false },
    { listener: async () => { throw new Error("lsof failed"); } },
    { platform: "linux" },
    { platform: "win32" },
  ];
  for (const options of cases) {
    const h = harness(options);
    const label = JSON.stringify(Object.keys(options));
    assert.deepEqual(
      await h.invoke(SET, h.dashboard(), { enabled: true, hotkey: SUGGESTED_HOTKEY }),
      { ok: false, error: "unavailable" },
      label,
    );
    assert.equal((await h.invoke(GET, h.dashboard())).offered, false, label);
    assert.equal(h.globalShortcut.registered.size, 0, label);
    assert.deepEqual(h.store.writes, [], label);
  }
});

test("turning the agent off or clearing its chord applies whoever runs the gateway", BOUNDED, async () => {
  for (const request of [{ enabled: false }, { hotkey: "" }, { enabled: false, hotkey: "" }]) {
    const label = JSON.stringify(request);
    const h = harness({ storeValues: { [ENABLED_KEY]: true, [HOTKEY_KEY]: SUGGESTED_HOTKEY } });
    await h.agent.refresh();
    assert.deepEqual([...h.globalShortcut.registered.keys()], [SUGGESTED_HOTKEY], label);
    // The gateway stops being this app's: the chord is released but stays reserved.
    h.state.ownership = "reused-service";
    await h.agent.refresh();
    assert.equal(h.globalShortcut.registered.size, 0, label);
    assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true, label);
    assert.deepEqual(await h.invoke(SET, h.dashboard(), request), { ok: true, error: "" }, label);
    assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false, `${label}: the chord goes back to apps`);
    assert.equal(h.globalShortcut.registered.size, 0, label);
    const read = await h.invoke(GET, h.dashboard());
    assert.equal(read.offered, false, label);
    assert.equal(Boolean(read.enabled && read.hotkey), false, `${label}: stored`);
    // Nothing comes back when this app runs the gateway again.
    h.state.ownership = "spawned";
    await h.agent.refresh();
    assert.equal(h.globalShortcut.registered.size, 0, label);
  }
  // A change that would hold a chord is still refused.
  const h = harness({ ownership: "none" });
  for (const request of [{ enabled: true, hotkey: SUGGESTED_HOTKEY }, { enabled: true }]) {
    await h.invoke(SET, h.dashboard(), { hotkey: SUGGESTED_HOTKEY });
    assert.deepEqual(await h.invoke(SET, h.dashboard(), request), { ok: false, error: "unavailable" });
    assert.equal(h.globalShortcut.registered.size, 0);
    assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), false);
    assert.notEqual(h.store.data[ENABLED_KEY], true);
  }
});

test("a respawn releases the chord at the spawn and brings it back once the gateway serves", BOUNDED, async () => {
  // main.js re-checks on the supervisor's spawn and exit announcements and
  // again on its serving one (gateway-supervisor.own-gateway-serving.test.js).
  const h = harness();
  await enabled(h);
  let listening = true;
  h.state.listener = async () => listening;
  listening = false;
  await h.agent.refresh(); // the old child exits
  await h.agent.refresh(); // the new one is spawned, not yet listening
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.deepEqual(h.agent.trayItems(), []);
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true, "kept from apps meanwhile");
  listening = true;
  await h.agent.refresh(); // the main window connected: it serves
  assert.deepEqual([...h.globalShortcut.registered.keys()], [SUGGESTED_HOTKEY]);
  assert.deepEqual(h.agent.trayItems().map((item) => item.label), ["Ask Kiro Crew"]);
});

test("a stored chord registers only once the gateway is this app's, and is released when it is not", BOUNDED, async () => {
  const h = harness({
    ownership: "none",
    storeValues: { [ENABLED_KEY]: true, [HOTKEY_KEY]: SUGGESTED_HOTKEY },
  });
  assert.equal(h.globalShortcut.registered.size, 0, "init registers nothing");
  await h.agent.refresh();
  assert.equal(h.globalShortcut.registered.size, 0, "not before this app runs the gateway");
  h.state.ownership = "spawned";
  await h.agent.refresh();
  assert.deepEqual([...h.globalShortcut.registered.keys()], [SUGGESTED_HOTKEY]);
  h.state.ownership = "none";
  await h.agent.refresh();
  assert.equal(h.globalShortcut.registered.size, 0, "released when the gateway is no longer ours");
  assert.equal(h.reservations.isReserved(SUGGESTED_HOTKEY), true, "still kept from apps while configured");
});

test("only a stored true turns the agent on, and a stored chord the recorder cannot make reads as none", BOUNDED, async () => {
  for (const storeValues of [
    { [ENABLED_KEY]: "true", [HOTKEY_KEY]: SUGGESTED_HOTKEY },
    { [ENABLED_KEY]: 1, [HOTKEY_KEY]: SUGGESTED_HOTKEY },
    { [ENABLED_KEY]: true, [HOTKEY_KEY]: "Space" },
    { [ENABLED_KEY]: true, [HOTKEY_KEY]: "Shift+A" },
    { [ENABLED_KEY]: true, [HOTKEY_KEY]: 7 },
  ]) {
    const h = harness({ storeValues });
    await h.agent.refresh();
    assert.equal(h.globalShortcut.registered.size, 0, JSON.stringify(storeValues));
  }
  const h = harness({ storeValues: { [ENABLED_KEY]: true, [HOTKEY_KEY]: "Space" } });
  assert.equal((await h.invoke(GET, h.dashboard())).hotkey, "");
});

test("a malformed request is refused as invalid and changes nothing", BOUNDED, async () => {
  const h = harness();
  for (const cfg of [
    undefined, null, "Cmd+Shift+Space", 5, [], ["enabled"],
    { enabled: "yes" }, { enabled: 1 }, { enabled: null },
    { hotkey: "Space" }, { hotkey: "Shift+A" }, { hotkey: "A" }, { hotkey: 5 }, { hotkey: null },
    { hotkey: "Command+Shift+Space" }, { enabled: true, other: 1 },
  ]) {
    assert.deepEqual(await h.invoke(SET, h.dashboard(), cfg), { ok: false, error: "invalid" }, JSON.stringify(cfg));
  }
  assert.equal(h.globalShortcut.registered.size, 0);
  assert.deepEqual(h.store.writes, []);
});

test("the suggested chord and every recorder spelling are accepted", BOUNDED, async () => {
  for (const hotkey of [SUGGESTED_HOTKEY, "Cmd+Shift+Space", "Ctrl+Alt+Space", "Alt+Space", "Cmd+F5"]) {
    const h = harness();
    await enabled(h, hotkey);
    assert.deepEqual([...h.globalShortcut.registered.keys()], [hotkey], hotkey);
  }
});

test("overlapping settings changes apply one at a time", BOUNDED, async () => {
  const h = harness();
  const order = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  let reachedGate;
  const atGate = new Promise((resolve) => { reachedGate = resolve; });
  let checks = 0;
  h.state.listener = async () => {
    checks += 1;
    order.push(`check ${checks}`);
    if (checks === 1) {
      reachedGate();
      await gate;
    }
    return true;
  };
  const settings = h.dashboard();
  const a = h.invoke(SET, settings, { enabled: true, hotkey: SUGGESTED_HOTKEY });
  await atGate;
  const b = h.invoke(SET, settings, { hotkey: "Cmd+Alt+Space" });
  // One macrotask turn drains every microtask: a second change that did not
  // wait its turn would run its whole check here, against resolved promises only.
  await new Promise((resolve) => setImmediate(resolve));
  order.push("released");
  release();
  assert.deepEqual(await a, { ok: true, error: "" });
  assert.deepEqual(await b, { ok: true, error: "" });
  assert.deepEqual(order, ["check 1", "released", "check 2"]);
  assert.deepEqual([...h.globalShortcut.registered.keys()], ["Cmd+Alt+Space"]);
  assert.equal(h.store.data[HOTKEY_KEY], "Cmd+Alt+Space");
  assert.equal(h.store.data[ENABLED_KEY], true);
});

test("a press handler that throws never escapes into the shortcut dispatcher", () => {
  const globalShortcut = fakeGlobalShortcut();
  const lines = [];
  const hotkey = createDesktopAgentHotkey({
    globalShortcut,
    reservations: createShortcutReservations({ platform: "darwin" }),
    parseRecordedHotkey,
    onPress: () => { throw new Error("panel gone"); },
    log: (line) => lines.push(line),
  });
  assert.equal(hotkey.apply({ configured: SUGGESTED_HOTKEY, active: true }), "");
  assert.doesNotThrow(() => globalShortcut.registered.get(SUGGESTED_HOTKEY)());
  assert.ok(lines.some((line) => line.includes("press handler threw")));
});

test("a reservation read that fails counts as taken", () => {
  const globalShortcut = fakeGlobalShortcut();
  const hotkey = createDesktopAgentHotkey({
    globalShortcut,
    reservations: { reserve: () => {}, isReserved: () => { throw new Error("registry gone"); } },
    parseRecordedHotkey,
    onPress: () => {},
  });
  assert.equal(hotkey.apply({ configured: SUGGESTED_HOTKEY, active: true }), "reserved");
  assert.equal(globalShortcut.registered.size, 0);
});

test("every settings change rebuilds the tray", BOUNDED, async () => {
  const h = harness();
  const before = h.trayRebuilds();
  await enabled(h);
  const afterOn = h.trayRebuilds();
  assert.ok(afterOn > before);
  await h.invoke(SET, h.dashboard(), { hotkey: "Cmd+Alt+Space" });
  assert.ok(h.trayRebuilds() > afterOn);
});
