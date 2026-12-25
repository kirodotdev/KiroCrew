const { readFileSync: readSource } = require("./source-with-owners");
"use strict";

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const {
  buildGatewayEnvironment,
  withoutAppImageMount,
  bundledDashboardDistEnvironment,
  bundledKasEnvironment,
  staysWithinStagedTree,
  gatewayBytecodeEnvironment,
  GATEWAY_UTF8_ENV,
} = require("../gateway-env");

// The gateway supervisor's source: the runtime/gateway/ owners that define code
// these pins read, then the facade, as one text because the pins hold over all of
// it.
const SUPERVISOR_FILES = [
  "runtime/gateway/home-lock.js",
  "runtime/gateway/successor-handoff.js",
  "runtime/gateway/failure-dialog.js",
  "runtime/gateway/holder-decision.js",
  "runtime/gateway/shutdown.js",
  "runtime/gateway/reconnect.js",
  "gateway-supervisor.js",
];

for (const [platform, inheritedEncoding] of [
  ["win32", "cp1252"],
  ["darwin", "ascii"],
  ["linux", "latin-1"],
]) {
  test(`${platform} gateway launches override hostile Python encoding`, () => {
    const inherited = {
      PATH: platform === "win32" ? String.raw`C:\Windows\System32` : "/usr/bin",
      PYTHONUTF8: "0",
      PYTHONIOENCODING: inheritedEncoding,
    };

    const env = buildGatewayEnvironment(inherited);

    assert.deepStrictEqual(env, {
      PATH: inherited.PATH,
      PYTHONUTF8: "1",
      PYTHONIOENCODING: "utf-8:backslashreplace",
    });
    assert.equal(
      inherited.PYTHONUTF8,
      "0",
      "must not mutate Electron's environment",
    );
    assert.equal(inherited.PYTHONIOENCODING, inheritedEncoding);
  });
}

test("the gateway env drops AppRun's mount entries and keeps the user's own", () => {
  const inherited = {
    APPIMAGE: "/opt/apps/KiroCrew.AppImage",
    APPDIR: "/tmp/.mount_KiroAb12",
    PATH: "/tmp/.mount_KiroAb12:/tmp/.mount_KiroAb12/usr/sbin:/opt/tools:/usr/bin",
    LD_LIBRARY_PATH: "/tmp/.mount_KiroAb12/usr/lib",
    XDG_DATA_DIRS: "/tmp/.mount_KiroAb12/usr/share:/tmp/.mount_KiroAb12-other:/usr/share",
    GSETTINGS_SCHEMA_DIR: "/tmp/.mount_KiroAb12/usr/share/glib-2.0/schemas",
  };
  const before = { ...inherited };
  assert.deepStrictEqual(buildGatewayEnvironment(inherited), {
    ...GATEWAY_UTF8_ENV,
    APPIMAGE: inherited.APPIMAGE,
    APPDIR: inherited.APPDIR,
    PATH: "/opt/tools:/usr/bin",
    XDG_DATA_DIRS: "/tmp/.mount_KiroAb12-other:/usr/share",
  });
  assert.deepStrictEqual(inherited, before, "must not mutate Electron's environment");

  const own = { ...inherited, LD_LIBRARY_PATH: "/tmp/.mount_KiroAb12/usr/lib:/opt/cuda/lib" };
  assert.equal(withoutAppImageMount(own).LD_LIBRARY_PATH, "/opt/cuda/lib");
  assert.equal(
    withoutAppImageMount({ ...own, APPDIR: "/tmp/.mount_KiroAb12/" }).LD_LIBRARY_PATH,
    "/opt/cuda/lib",
    "a trailing slash on APPDIR names the same mount",
  );
});

test("search paths are untouched outside an AppImage", () => {
  const paths = { PATH: "/srv/app/bin:/usr/bin", LD_LIBRARY_PATH: "/srv/app/lib:" };
  for (const markers of [
    {},
    { APPDIR: "/srv/app" },
    { APPIMAGE: "/opt/apps/KiroCrew.AppImage" },
    { APPIMAGE: "/opt/apps/KiroCrew.AppImage", APPDIR: "/" },
  ]) {
    const env = { ...markers, ...paths };
    assert.deepStrictEqual(withoutAppImageMount(env), env);
  }
});

test("the gateway UTF-8 contract is explicit and stable", () => {
  assert.deepStrictEqual(GATEWAY_UTF8_ENV, {
    PYTHONUTF8: "1",
    PYTHONIOENCODING: "utf-8:backslashreplace",
  });
});

test("every start keeps bytecode beside its sources; packaged macOS also forbids writing it", () => {
  // Windows: adjacent caches, writes allowed (Authenticode seals no resource
  // tree, and modules outside the traced closure benefit from caching).
  assert.deepStrictEqual(gatewayBytecodeEnvironment("win32", true), {
    PYTHONPYCACHEPREFIX: "",
  });

  // macOS: adjacent caches AND no writes. codesign seals every file under
  // Contents/, so a single post-signing .pyc makes Gatekeeper call the app
  // "damaged". Redirecting instead would also prevent that, but a set prefix
  // makes CPython ignore the shipped closure and recompile it per version.
  assert.deepStrictEqual(gatewayBytecodeEnvironment("darwin", true), {
    PYTHONPYCACHEPREFIX: "",
    PYTHONDONTWRITEBYTECODE: "1",
  });

  // Linux: the whole tree ships compiled beside its sources. A prefix would
  // make CPython read bytecode from under it instead, outside the install.
  assert.deepStrictEqual(gatewayBytecodeEnvironment("linux", true), {
    PYTHONPYCACHEPREFIX: "",
  });

  // Unpackaged: bytecode stays beside the sources, as with `kirocrew gateway`.
  for (const platform of ["win32", "darwin", "linux"]) {
    assert.deepStrictEqual(gatewayBytecodeEnvironment(platform, false), {
      PYTHONPYCACHEPREFIX: "",
    });
  }
});

test("the macOS lock is a write ban, not a redirect", () => {
  // A redirect and a ban are not interchangeable: a non-empty prefix would send
  // bytecode outside the bundle but also make CPython ignore the shipped
  // checked-hash caches, so every version's first launch recompiles the tree. The packaged macOS answer must therefore be exactly
  // "adjacent caches, no writes".
  const env = gatewayBytecodeEnvironment("darwin", true);
  assert.equal(env.PYTHONDONTWRITEBYTECODE, "1");
  assert.equal(
    env.PYTHONPYCACHEPREFIX,
    "",
    "a non-empty prefix on packaged macOS discards the shipped caches",
  );
});

test("the shell exports no bundled kiro-cli: the app carries none", () => {
  // Every chat runs Kiro Crew's own KAS engine, so the build stages no kiro-cli
  // and the shell names no directory for one.
  const gatewayEnv = require("../gateway-env");
  assert.equal(gatewayEnv.bundledKiroCliEnvironment, undefined);
  const source = readSource(path.join(__dirname, "..", "gateway-env.js"), "utf8");
  assert.doesNotMatch(source, /KIROCREW_BUNDLED_KIRO_DIR|backend-dist", "kiro-cli"/);
});

// --- bundled KAS engine -------------------------------------------------------

/** A fake resources tree holding one staged KAS root; `files` maps path -> text. */
function kasResources(files) {
  const dirs = new Set();
  for (const file of Object.keys(files)) {
    let d = path.posix.dirname(file);
    while (d && d !== "/" && !dirs.has(d)) {
      dirs.add(d);
      d = path.posix.dirname(d);
    }
  }
  return {
    statSync(target) {
      if (dirs.has(target)) return { isDirectory: () => true };
      if (target in files) return { isDirectory: () => false };
      throw Object.assign(new Error(`ENOENT ${target}`), { code: "ENOENT" });
    },
    readFileSync(target) {
      if (target in files) return files[target];
      throw Object.assign(new Error(`ENOENT ${target}`), { code: "ENOENT" });
    },
  };
}

const KAS_RECORD = JSON.stringify({ node_bin: "node/node-v22.23.3-linux-x64/bin/node" });

test("a staged KAS engine is exported as its one root, read from BUNDLED-VERSION", () => {
  // The shell carries no pin: the version it probes is whatever the build staged.
  const fs = kasResources({
    "/res/backend-dist/kas/BUNDLED-VERSION": "0.66.33\n",
    "/res/backend-dist/kas/0.66.33/install.json": KAS_RECORD,
  });
  const env = bundledKasEnvironment(fs, path.posix, "/res", {});
  assert.deepStrictEqual(env, { KIROCREW_BUNDLED_KAS_DIR: "/res/backend-dist/kas" });
});

test("a universal build's one KAS root serves both architectures", () => {
  // The universal Node holds both slices, so the arm64 and the x64 shell export
  // the same root; arch-suffixed roots are not read.
  const fs = kasResources({
    "/res/backend-dist/kas/BUNDLED-VERSION": "0.66.33",
    "/res/backend-dist/kas/0.66.33/install.json": JSON.stringify({
      node_bin: "node/node-v22.23.3-darwin-arm64/bin/node",
      node_key: "darwin-universal",
    }),
  });
  assert.deepStrictEqual(bundledKasEnvironment(fs, path.posix, "/res"), {
    KIROCREW_BUNDLED_KAS_DIR: "/res/backend-dist/kas",
  });
  const suffixedOnly = kasResources({
    "/res/backend-dist/kas-arm64/BUNDLED-VERSION": "0.66.33",
    "/res/backend-dist/kas-arm64/0.66.33/install.json": KAS_RECORD,
  });
  assert.deepStrictEqual(bundledKasEnvironment(suffixedOnly, path.posix, "/res"), {});
});

/** A fake fs whose `statSync` knows the given files and directories. */
function statOnly(files, dirs) {
  return {
    statSync(target) {
      if (files.includes(target)) return { isFile: () => true };
      if (dirs.includes(target)) return { isFile: () => false };
      throw Object.assign(new Error(`ENOENT ${target}`), { code: "ENOENT" });
    },
  };
}

test("a universal build's one dashboard bundle is exported when its index.html shipped", () => {
  const fs = statOnly(["/res/backend-dist/dashboard-dist/index.html"], []);
  assert.deepStrictEqual(bundledDashboardDistEnvironment(fs, path.posix, "/res"), {
    KIROCREW_BUNDLED_DASHBOARD_DIST_DIR: "/res/backend-dist/dashboard-dist",
  });
});

test("no shared dashboard bundle, an index-less one, or no resources exports nothing", () => {
  // Single-arch, Linux and Windows builds keep the bundle inside their backend.
  assert.deepStrictEqual(bundledDashboardDistEnvironment(statOnly([], []), path.posix, "/res"), {});
  const indexIsDir = statOnly([], ["/res/backend-dist/dashboard-dist/index.html"]);
  assert.deepStrictEqual(bundledDashboardDistEnvironment(indexIsDir, path.posix, "/res"), {});
  assert.deepStrictEqual(bundledDashboardDistEnvironment(statOnly([], []), path.posix, undefined), {});
});

test("no KAS payload, a source checkout, or a root without its record exports nothing", () => {
  assert.deepStrictEqual(bundledKasEnvironment(kasResources({}), path.posix, "/res", {}), {});
  assert.deepStrictEqual(bundledKasEnvironment(kasResources({}), path.posix, undefined, {}), {});
  const noRecord = kasResources({ "/res/backend-dist/kas/BUNDLED-VERSION": "0.66.33" });
  assert.deepStrictEqual(bundledKasEnvironment(noRecord, path.posix, "/res", {}), {});
});

test("the staged Node is never run at boot, even when a spawnSync is handed in", () => {
  // The route is off by default, so the shell spends nothing on it per launch: the
  // build probed the staged Node, and a copy that cannot run here fails at session
  // spawn for the users who turned it on.
  const fs = kasResources({
    "/res/backend-dist/kas/BUNDLED-VERSION": "0.66.33",
    "/res/backend-dist/kas/0.66.33/install.json": KAS_RECORD,
  });
  const env = bundledKasEnvironment(fs, path.posix, "/res", {
    spawnSync: () => assert.fail("bundledKasEnvironment executed the staged Node"),
  });
  assert.deepStrictEqual(env, { KIROCREW_BUNDLED_KAS_DIR: "/res/backend-dist/kas" });
});

test("a staged record whose node_bin or version could leave the staged tree is never executed", () => {
  // The backend seals the staged root read-only for sandboxed children; this is the
  // shell's own fence over the same two fields, so a rewritten record cannot make
  // the (unsandboxed) gateway run a file outside what the build staged.
  const probe = { log: () => {} };
  for (const nodeBin of ["../../../tmp/evil", "/tmp/evil", "C:\\evil\\node.exe", "node/./bin/node", "", "node//bin"]) {
    const fs = kasResources({
      "/res/backend-dist/kas/BUNDLED-VERSION": "0.66.33",
      "/res/backend-dist/kas/0.66.33/install.json": JSON.stringify({ node_bin: nodeBin }),
    });
    assert.deepStrictEqual(bundledKasEnvironment(fs, path.posix, "/res", probe), {}, nodeBin);
  }
  for (const version of ["../kas-x64/0.66.33", "0.66.33/..", "..", "a/b"]) {
    const fs = kasResources({
      "/res/backend-dist/kas/BUNDLED-VERSION": version,
      [`/res/backend-dist/kas/${version}/install.json`]: KAS_RECORD,
    });
    assert.deepStrictEqual(bundledKasEnvironment(fs, path.posix, "/res", probe), {}, version);
  }
  assert.strictEqual(staysWithinStagedTree("node/node-v22.23.3-linux-x64/bin/node"), true);
  assert.strictEqual(staysWithinStagedTree("node\\node-v22.23.3-win-x64\\node.exe"), true);
  assert.strictEqual(staysWithinStagedTree("0.66.33", { single: true }), true);
  assert.strictEqual(staysWithinStagedTree(42), false);
});

test("the owned gateway spawn hands over no bundled kiro-cli directory", () => {
  const supervisor = SUPERVISOR_FILES
    .map((file) => readSource(path.join(__dirname, "..", file), "utf8"))
    .join("\n");
  assert.doesNotMatch(supervisor, /bundledKiroCliEnvironment|KIROCREW_BUNDLED_KIRO_DIR/);
  assert.match(
    supervisor,
    /env:\s*buildGatewayEnvironment\(\{[\s\S]*?bundledKasEnvironment\(fs, path, processObj\.resourcesPath, \{[\s\S]*?log: glog,[\s\S]*?\}\)/,
  );
});

test("the one desktop gateway spawn uses the hardened environment builder", () => {
  const supervisor = SUPERVISOR_FILES
    .map((file) => readSource(path.join(__dirname, "..", file), "utf8"))
    .join("\n");
  const gatewaySpawns = [...supervisor.matchAll(/spawn\(spawnBin, spawnArgs,/g)];

  assert.equal(gatewaySpawns.length, 1, "expected one owned gateway spawn boundary");
  assert.match(
    supervisor,
    /env:\s*buildGatewayEnvironment\(\{[\s\S]*?gatewayBytecodeEnvironment\([\s\S]*?\},\s*\{ bundled, platform: processObj\.platform, discoverProxyEnv: discoverGatewayProxyEnv \}\),/,
    "the owned gateway spawn must pass every initial launch and liveness respawn " +
      "through buildGatewayEnvironment",
  );
});

test("the owned gateway spawn discovers the system proxy for GUI launches", () => {
  // A GUI-launched macOS app inherits launchd's environment, not the shell's
  // (issue #19821): the gateway — and every kiro-cli child — could run with
  // no HTTP_PROXY/HTTPS_PROXY on a proxy-only network, failing every turn as
  // a "transient 5xx" while the same machine's terminal kiro-cli worked. The
  // spawn must therefore wire the system-store discovery into the builder;
  // short-lived CLI helpers (`stop`, `gateway-pid`) stay undiscovered.
  const supervisor = readSource(
    path.join(__dirname, "..", "gateway-supervisor.js"),
    "utf8",
  );
  assert.match(supervisor, /require\("\.\/system-proxy-env"\)/);
  assert.match(
    supervisor,
    /const discoverGatewayProxyEnv = \(\) =>\s*\n\s*readSystemProxyEnvironment\(\{ execFileSync, platform: processObj\.platform \}\);/,
    "discovery must be built per spawn from the factory's execFileSync",
  );
});

test("discovery is the gap-filler: it runs only when no proxy variable is inherited", () => {
  // The system store must never override an operator's explicit environment,
  // however it reached the app (launchd domain, GUI launcher, shell export on
  // a dev checkout). The check is case-insensitive: on Windows the spellings
  // are the same variable, and a lowercase export is just as explicit.
  const DISCOVERED = {
    HTTP_PROXY: "http://proxy.corp.example:7890",
    HTTPS_PROXY: "http://proxy.corp.example:7890",
    NO_PROXY: "localhost,127.0.0.1,::1",
  };

  // Nothing inherited: the gap gets filled.
  const filled = buildGatewayEnvironment(
    { PATH: "/usr/bin", PYTHONUTF8: "0" },
    { discoverProxyEnv: () => ({ ...DISCOVERED }) },
  );
  assert.equal(filled.HTTP_PROXY, DISCOVERED.HTTP_PROXY);
  assert.equal(filled.HTTPS_PROXY, DISCOVERED.HTTPS_PROXY);
  assert.equal(filled.NO_PROXY, DISCOVERED.NO_PROXY);
  assert.equal(filled.PATH, "/usr/bin");
  assert.equal(filled.PYTHONUTF8, "1", "the UTF-8 contract is untouched");
  assert.equal(
    filled.no_proxy,
    undefined,
    "no lowercase twin, so an uppercase agent.env proxy fully replaces it",
  );

  // An uppercase inherited variable wins and discovery never runs.
  let called = 0;
  const counting = () => {
    called += 1;
    return { ...DISCOVERED };
  };
  const upper = buildGatewayEnvironment(
    { HTTPS_PROXY: "http://operator.example:3128" },
    { discoverProxyEnv: counting },
  );
  assert.equal(upper.HTTPS_PROXY, "http://operator.example:3128");
  assert.equal(called, 0);

  // A lowercase inherited variable is just as explicit.
  buildGatewayEnvironment({ http_proxy: "http://operator.example:3128" }, { discoverProxyEnv: counting });
  assert.equal(called, 0);

  // A lone NO_PROXY is an operator statement too.
  buildGatewayEnvironment({ NO_PROXY: "internal.example" }, { discoverProxyEnv: counting });
  assert.equal(called, 0);

  // Discovery finding nothing changes nothing.
  const before = buildGatewayEnvironment({ PATH: "/usr/bin" });
  const after = buildGatewayEnvironment({ PATH: "/usr/bin" }, { discoverProxyEnv: () => null });
  assert.deepStrictEqual(after, before);

  // The inherited environment is never mutated.
  const inherited = { PATH: "/usr/bin" };
  buildGatewayEnvironment(inherited, { discoverProxyEnv: () => ({ ...DISCOVERED }) });
  assert.deepStrictEqual(inherited, { PATH: "/usr/bin" });
});

test("the proxy key contract covers the standard four, checked case-insensitively", () => {
  for (const key of ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"]) {
    const env = buildGatewayEnvironment(
      { [key.toLowerCase()]: "x" },
      { discoverProxyEnv: () => assert.fail("a mixed-case inherited key is still explicit") },
    );
    assert.equal(env[key.toLowerCase()], "x");
  }
});

for (const platform of ["win32", "darwin", "linux"]) {
  test(`${platform} bundled gateway removes inherited Python import overrides`, () => {
    const inherited = {
      PATH: "system-bin",
      PYTHONPATH: "checkout",
      PYTHONHOME: "other-python",
      PYTHONNOUSERSITE: "",
      PythonPath: "mixed-checkout",
      pythonhome: "mixed-python",
      PythonNoUserSite: "",
    };
    const before = { ...inherited };
    const env = buildGatewayEnvironment(inherited, { bundled: true, platform });
    assert.equal(env.PYTHONPATH, undefined);
    assert.equal(env.PYTHONHOME, undefined);
    assert.equal(env.PYTHONNOUSERSITE, inherited.PYTHONNOUSERSITE);
    assert.equal(env.PythonNoUserSite, inherited.PythonNoUserSite);
    assert.equal(
      buildGatewayEnvironment({}, { bundled: true, platform }).PYTHONNOUSERSITE,
      undefined,
      "bundled isolation must not disable user-site imports in Python descendants",
    );
    for (const key of ["PythonPath", "pythonhome"]) {
      assert.equal(env[key], platform === "win32" ? undefined : inherited[key]);
    }
    assert.equal(env.PATH, inherited.PATH);
    assert.deepStrictEqual(inherited, before);
    const development = buildGatewayEnvironment(inherited, { bundled: false, platform });
    for (const key of Object.keys(inherited)) {
      assert.equal(development[key], inherited[key]);
    }
  });
}
