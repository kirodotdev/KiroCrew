const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const child_process = require("node:child_process");

it("Linux BrowserWindows carry the packaged application icon", () => {
  const windowLifecycle = fs.readFileSync(
    path.join(__dirname, "..", "window-lifecycle.js"),
    "utf8",
  );
  assert.match(
    windowLifecycle,
    /if \(includeIcon && \(IS_WIN \|\| IS_LINUX\)\) \{[\s\S]*?opts\.icon = path\.join\(__dirname, iconFile\)/,
  );
});

const ROOT = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(ROOT, "..", "..");
const INSTALLER_ASSETS = path.join(REPO_ROOT, "packaging", "installer-assets");
const ASSISTED_INSTALLER_TEMPLATE = path.join(
  ROOT,
  "node_modules",
  "app-builder-lib",
  "templates",
  "nsis",
  "assistedInstaller.nsh"
);
const UNINSTALLER_TEMPLATE = path.join(
  ROOT,
  "node_modules",
  "app-builder-lib",
  "templates",
  "nsis",
  "uninstaller.nsh"
);

function normalizedNsisBlock(source, pattern) {
  const match = source.match(pattern);
  assert.ok(match, `expected NSIS block matching ${pattern}`);
  return match[0]
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(Boolean)
    .join("\n");
}

function tiffPages(file) {
  const bytes = fs.readFileSync(file);
  const byteOrder = bytes.toString("ascii", 0, 2);
  assert.ok(byteOrder === "II" || byteOrder === "MM");
  const littleEndian = byteOrder === "II";
  const uint16 = offset =>
    littleEndian ? bytes.readUInt16LE(offset) : bytes.readUInt16BE(offset);
  const uint32 = offset =>
    littleEndian ? bytes.readUInt32LE(offset) : bytes.readUInt32BE(offset);
  assert.equal(uint16(2), 42);

  const pages = [];
  const visited = new Set();
  let directoryOffset = uint32(4);
  while (directoryOffset !== 0) {
    assert.ok(!visited.has(directoryOffset), "TIFF directory chain must not loop");
    visited.add(directoryOffset);
    const entryCount = uint16(directoryOffset);
    const tags = new Map();
    for (let index = 0; index < entryCount; index += 1) {
      const entryOffset = directoryOffset + 2 + index * 12;
      const tag = uint16(entryOffset);
      const type = uint16(entryOffset + 2);
      const count = uint32(entryOffset + 4);
      if (count !== 1) continue;
      let value;
      if (type === 3) value = uint16(entryOffset + 8);
      if (type === 4) value = uint32(entryOffset + 8);
      if (type === 5) {
        const rationalOffset = uint32(entryOffset + 8);
        value = uint32(rationalOffset) / uint32(rationalOffset + 4);
      }
      if (value !== undefined) tags.set(tag, value);
    }
    pages.push({
      width: tags.get(256),
      height: tags.get(257),
      xResolution: tags.get(282),
      yResolution: tags.get(283),
      resolutionUnit: tags.get(296),
    });
    directoryOffset = uint32(directoryOffset + 2 + entryCount * 12);
  }
  return pages;
}

function bmpInfo(file) {
  const bytes = fs.readFileSync(file);
  assert.equal(bytes.toString("ascii", 0, 2), "BM");
  return {
    width: bytes.readInt32LE(18),
    height: Math.abs(bytes.readInt32LE(22)),
    bitsPerPixel: bytes.readUInt16LE(28),
  };
}

function bmpDarkPixelCount(file, { left, top, right, bottom }) {
  const bytes = fs.readFileSync(file);
  assert.equal(bytes.toString("ascii", 0, 2), "BM");
  const offset = bytes.readUInt32LE(10);
  const width = bytes.readInt32LE(18);
  const signedHeight = bytes.readInt32LE(22);
  const height = Math.abs(signedHeight);
  assert.equal(bytes.readUInt16LE(28), 24);
  const stride = Math.ceil((width * 3) / 4) * 4;
  let count = 0;
  for (let y = top; y < bottom; y += 1) {
    const row = signedHeight > 0 ? height - 1 - y : y;
    for (let x = left; x < right; x += 1) {
      const pixel = offset + row * stride + x * 3;
      const blue = bytes[pixel];
      const green = bytes[pixel + 1];
      const red = bytes[pixel + 2];
      if (red < 96 && green < 96 && blue < 96) count += 1;
    }
  }
  return count;
}

const { BUILD_TIME_INPUTS } = require("./build-time-inputs");

describe("electron-builder files list", () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  const bundledFiles = pkg.build.files;

  it("includes every local require() from main.js and its extracted owners", () => {
    const ownerFiles = [
      "main.js",
      "gateway-supervisor.js",
      "window-lifecycle.js",
      "ipc-registrar.js",
    ];
    const localRequires = ownerFiles.flatMap((ownerFile) => {
      const source = fs.readFileSync(path.join(ROOT, ownerFile), "utf8");
      return [...source.matchAll(/require\("\.\/([^"]+)"\)/g)]
        .map((match) => match[1] + ".js");
    });

    const missing = [...new Set(localRequires)].filter(f => !bundledFiles.includes(f));
    assert.deepStrictEqual(missing, [], `Missing from build.files: ${missing.join(", ")}`);
  });

  it("reaches every runtime owner from main.js through requires the packaging scans read", () => {
    // shell-contract.test.js checks that every double-quoted relative require
    // resolves to a listed file. That check is blind to a single-quoted or
    // template require, and to an owner no facade composes (listed, shipped and
    // dead). Walk the closure from the entry point to close both gaps.
    const closure = new Set();
    const pending = ["main.js"];
    while (pending.length) {
      const file = pending.pop();
      if (closure.has(file)) continue;
      closure.add(file);
      const source = fs.readFileSync(path.join(ROOT, file), "utf8");
      assert.doesNotMatch(
        source,
        /require\(\s*(?:'\.|`\.)/,
        `${file} has a relative require the packaging scans cannot read; use double quotes`,
      );
      for (const match of source.matchAll(/require\(\s*"(\.{1,2}\/[^"]+)"\s*\)/g)) {
        const target = path.posix.normalize(path.posix.join(path.posix.dirname(file), match[1]));
        const resolved = target.endsWith(".js") ? target : `${target}.js`;
        if (!fs.existsSync(path.join(ROOT, resolved))) continue;
        pending.push(resolved);
      }
    }
    // Every file the shell loads at start is in app.asar. A module main.js
    // reaches but build.files omits throws MODULE_NOT_FOUND in the installed
    // app only (a checkout resolves it from disk), and the gateway never spawns.
    assert.deepStrictEqual(
      [...closure].filter((f) => !bundledFiles.includes(f)).sort(),
      [],
      "every module main.js reaches is listed in build.files",
    );
    // Every runtime owner on disk is reached from main.js and packaged: none is
    // an orphan that only a test loads.
    const runtimeOwners = [];
    for (const area of fs.readdirSync(path.join(ROOT, "runtime"))) {
      for (const name of fs.readdirSync(path.join(ROOT, "runtime", area))) {
        if (name.endsWith(".js")) runtimeOwners.push(`runtime/${area}/${name}`);
      }
    }
    assert.deepStrictEqual(
      runtimeOwners.filter((f) => !closure.has(f)).sort(),
      [],
      "every runtime owner is composed by a facade main.js reaches",
    );
    for (const facade of ["gateway-supervisor.js", "window-lifecycle.js", "auto-update.js", "crash-collector.js"]) {
      assert.ok(closure.has(facade), `${facade} stays the entry the shell loads`);
    }
  });

  it("does not reference files that no longer exist", () => {
    // Every entry is checked-in source EXCEPT the build-time inputs a build
    // places here on demand (BUILD_TIME_INPUTS, shared with shell-contract.test.js):
    // absent in a checkout by design, so their absence is not staleness.
    const stale = bundledFiles.filter(f => !fs.existsSync(path.join(ROOT, f)) && !BUILD_TIME_INPUTS.has(f));
    assert.deepStrictEqual(stale, [], `Stale entries in build.files: ${stale.join(", ")}`);
  });

  it("lists the baked EXTERNALLY-MANAGED marker so a build that places it packs it into app.asar", () => {
    // build-desktop.sh copies KIROCREW_MANAGED_INSTALL_MARKER here; without this
    // entry electron-builder would leave it out and readExternallyManaged would
    // find nothing beside main.js -- the edition silently ships un-managed.
    assert.ok(bundledFiles.includes("EXTERNALLY-MANAGED"));
    const script = fs.readFileSync(path.join(ROOT, "..", "..", "packaging", "build-desktop.sh"), "utf8");
    assert.match(script, /KIROCREW_MANAGED_INSTALL_MARKER/);
    assert.match(script, /\$ELECTRON_DIR\/EXTERNALLY-MANAGED/);
  });
});


describe("macOS bundle naming", () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  const extendInfo = pkg.build.mac.extendInfo || {};
  const buildScript = fs.readFileSync(
    path.resolve(ROOT, "..", "..", "packaging", "build-desktop.sh"),
    "utf8"
  );

  it("keeps CFBundleName aligned with productName for Electron helpers", () => {
    assert.equal(pkg.build.productName, "KiroCrew");
    assert.equal(
      Object.hasOwn(extendInfo, "CFBundleName"),
      false,
      "CFBundleName overrides break Electron helper-app discovery"
    );
  });

  it("uses CFBundleDisplayName for spaced stable and nightly names", () => {
    assert.equal(extendInfo.CFBundleDisplayName, "Kiro Crew");
    assert.match(
      buildScript,
      /-c\.mac\.extendInfo\.CFBundleDisplayName=Kiro Crew Nightly/
    );
    assert.doesNotMatch(buildScript, /-c\.mac\.extendInfo\.CFBundleName=/);
  });

  // electron-builder's mac packager deletes the two license files that sit next
  // to Electron.app in the Electron zip; Linux and Windows keep them.
  it("copies Electron's LICENSE and LICENSES.chromium.html into Resources", () => {
    const mappings = (pkg.build.mac.extraResources || []).map(({ from, to }) => `${from} -> ${to}`);
    for (const required of [
      "node_modules/electron/dist/LICENSE -> LICENSE.electron.txt",
      "node_modules/electron/dist/LICENSES.chromium.html -> LICENSES.chromium.html",
    ]) {
      assert.ok(mappings.includes(required), `build.mac.extraResources lacks ${required}`);
    }
    assert.match(
      buildScript,
      /if \[ "\$OS" = "darwin" \]; then\n(?:\s*#.*\n)*\s*node node_modules\/electron\/install\.js\n\s*EB_ARGS\+=\( --mac \)/
    );
  });
});


describe("Linux desktop naming", () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  const buildScript = fs.readFileSync(
    path.resolve(ROOT, "..", "..", "packaging", "build-desktop.sh"),
    "utf8"
  );
  // The per-target override function, executed in isolation: it is written to
  // depend on its two parameters only, so this is the invocation contract the
  // Linux loop actually runs, not a regex over the script text.
  const fnMatch = buildScript.match(/^linux_target_eb_args\(\) \{\n[\s\S]*?\n\}$/m);
  const targetArgs = (target, productName) => {
    const out = child_process.execFileSync(
      "bash",
      ["-euo", "pipefail", "-c", `${fnMatch[0]}\nlinux_target_eb_args "$1" "$2"`, "_", target, productName],
      { encoding: "utf8" }
    );
    return out.split("\n").filter(Boolean);
  };
  const bashOnly = { skip: process.platform === "win32" ? "runs the bash function" : false };

  it("keeps the spaced display name out of the static package config", () => {
    // A static linux.desktop.entry.Name reaches every Linux target, so it would
    // rename the deb/rpm launcher that package installs already ship. The
    // AppImage is the only target whose bundled entry is copied into a user
    // launcher, and it gets the name per invocation instead.
    assert.equal(pkg.build.productName, "KiroCrew"); // brand-ok -- internal package identity
    assert.equal(pkg.build.linux.desktop, undefined);
    assert.doesNotMatch(buildScript, /EB_ARGS\+=\([\s\S]*?-c\.linux\.desktop\.entry\.Name[\s\S]*?\n\s*\)\n\s*fi/);
    assert.ok(fnMatch, "build-desktop.sh defines linux_target_eb_args");
    assert.match(
      buildScript,
      /done < <\(linux_target_eb_args "\$target" "\$PRODUCT_NAME"\)[\s\S]*?done < <\(drop_overridden_eb_args \$\{TARGET_EB_ARGS\[@\]\+"\$\{TARGET_EB_ARGS\[@\]\}"\} -- "\$\{EB_ARGS\[@\]\}"\)[\s\S]*?run_electron_builder_with_retry "\$\{LINUX_EB_ARGS\[@\]\}" \\\n\s*\$\{TARGET_EB_ARGS\[@\]\+"\$\{TARGET_EB_ARGS\[@\]\}"\} --linux "\$target"/
    );
  });

  it("gives electron-builder exactly one scalar linux.icon for every nightly Linux target", bashOnly, () => {
    // The common nightly block sets -c.linux.icon=icon-nightly.png and the
    // nightly AppImage override sets it again. electron-builder's CLI parser
    // turns a repeated -c key into a list that its config validation rejects
    // ("configuration.linux.icon should be a string"), so the Linux loop must
    // drop the overridden common value before the override is appended.
    const dropMatch = buildScript.match(/^drop_overridden_eb_args\(\) \{\n[\s\S]*?\n\}$/m);
    assert.ok(dropMatch, "build-desktop.sh defines drop_overridden_eb_args");
    const common = [
      "-c.productName=KiroCrew Nightly",
      "-c.linux.icon=icon-nightly.png",
      "-c.win.icon=icon-nightly.png",
    ];
    const builderYargs = require(require.resolve("yargs", { paths: [require.resolve("electron-builder")] }));
    const { configureBuildCommand } = require("electron-builder/out/builder");
    const expected = { AppImage: "build/icons-nightly", deb: "icon-nightly.png", rpm: "icon-nightly.png" };
    for (const target of Object.keys(expected)) {
      const overrides = targetArgs(target, "KiroCrew Nightly");
      const kept = child_process.execFileSync(
        "bash",
        ["-euo", "pipefail", "-c", `${dropMatch[0]}\ndrop_overridden_eb_args "$@"`, "_", ...overrides, "--", ...common],
        { encoding: "utf8" }
      ).split("\n").filter(Boolean);
      const argv = [...kept, ...overrides, "--linux", target];
      assert.equal(argv.filter((a) => a.startsWith("-c.linux.icon=")).length, 1, `${target}: ${argv.join(" ")}`);
      const parsed = configureBuildCommand(builderYargs(argv)).parse();
      assert.equal(parsed.config.linux.icon, expected[target], target);
      assert.equal(parsed.config.win.icon, "icon-nightly.png", `${target} keeps unrelated common args`);
    }
  });

  it("applies per-target overrides to the AppImage only, with exact Name and icon args", bashOnly, () => {
    // Stable AppImage: spaced Name only. Nightly AppImage: spaced Name plus the
    // multi-size hicolor icon directory. deb/rpm (both channels): nothing --
    // they keep electron-builder's productName Name and the canonical
    // per-channel icon from the common EB_ARGS block.
    assert.deepEqual(targetArgs("AppImage", "KiroCrew"), [ // brand-ok -- product name under test
      "-c.linux.desktop.entry.Name=Kiro Crew",
    ]);
    assert.deepEqual(targetArgs("AppImage", "KiroCrew Nightly"), [
      "-c.linux.desktop.entry.Name=Kiro Crew Nightly",
      "-c.linux.icon=build/icons-nightly",
    ]);
    for (const target of ["deb", "rpm"]) {
      for (const productName of ["KiroCrew", "KiroCrew Nightly"]) { // brand-ok -- product names under test
        assert.deepEqual(targetArgs(target, productName), [],
          `${target} (${productName}) must receive no per-target override`);
      }
    }
    // The AppImage icon override is nightly-only; stable AppImage never gets it,
    // so the stable channel's canonical icon is untouched for every format.
    assert.ok(
      !targetArgs("AppImage", "KiroCrew").some((a) => a.startsWith("-c.linux.icon=")), // brand-ok -- product name under test
      "stable AppImage must not override the icon"
    );
  });

  it("gives the LTS edition its own side-by-side identity, nightly pattern", bashOnly, () => {
    // RFC crew-lts-edition D11: the LTS app updates from its own lane, so it
    // must not share an install identity the oss installer would replace.
    assert.deepEqual(targetArgs("AppImage", "KiroCrew LTS"), [ // brand-ok -- product name under test
      "-c.linux.desktop.entry.Name=Kiro Crew LTS",
    ]);
    assert.match(buildScript, /if \[ "\$\{KIROCREW_BUILD_EDITION:-oss\}" = "lts" \]; then[\s\S]*?PRODUCT_NAME="KiroCrew LTS"/); // brand-ok -- product name under test
    const block = buildScript.match(/elif \[ "\$PRODUCT_NAME" = "KiroCrew LTS" \]; then[\s\S]*?EB_ARGS\+=\(([\s\S]*?)\n {4}\)/); // brand-ok -- product name under test
    assert.ok(block, "build-desktop.sh has an LTS identity block");
    for (const arg of [
      "-c.productName=KiroCrew LTS", // brand-ok -- product name under test
      "-c.mac.extendInfo.CFBundleDisplayName=Kiro Crew LTS",
      "-c.deb.packageName=kirocrew-lts",
      "-c.rpm.packageName=kirocrew-lts",
      "-c.linux.executableName=kirocrew-desktop-lts",
      "-c.extraMetadata.desktopName=kirocrew-desktop-lts.desktop",
      "-c.extraMetadata.name=kirocrew-desktop-lts",
      "-c.win.appId=${BASE_APP_ID}.lts",
    ]) {
      assert.ok(block[1].includes(`"${arg}"`), `LTS identity sets ${arg}`);
    }
    // The Windows appId is package.json's build.appId plus ".lts", and nsis.guid
    // is electron-builder's own derivation of it (NsisTarget: UUID v5, its namespace).
    assert.match(buildScript, /BASE_APP_ID="\$\(node -p 'require\(process\.argv\[1\]\)\.build\.appId' "\$ELECTRON_DIR\/package\.json"\)"/);
    const { UUID } = require("builder-util-runtime");
    const ltsAppId = `${require("../package.json").build.appId}.lts`;
    const guid = UUID.v5(ltsAppId, UUID.parse("50e065bc-3134-11e6-9bab-38c9862bdaf3"));
    assert.ok(block[1].includes(`"-c.nsis.guid=${guid}"`), "nsis.guid is UUID v5 of the LTS appId");
    // The running app claims the same ID (main.js app.setAppUserModelId).
    const mainJs = fs.readFileSync(path.join(__dirname, "..", "main.js"), "utf8");
    assert.ok(mainJs.includes(`${require("../package.json").build.appId}";`), "main.js names the production ID");
    assert.ok(mainJs.includes("IS_LTS_BUILD ? `${appUserModelId}.lts` : appUserModelId"), "main.js LTS ID is production + .lts");
    // The macOS bundle id stays shared, as nightly's does: no new signing identifier.
    assert.ok(!/"-c\.appId=|"-c\.mac\.appId=/.test(block[1]), "LTS keeps the shared mac appId");
  });

  it("pins the metadata helper to the packaged Linux interpreter", () => {
    const integration = fs.readFileSync(
      path.join(ROOT, "linux-desktop-integration.js"),
      "utf8"
    );
    assert.match(
      integration,
      /path\.join\(resourcesPath, "backend-dist", "kirocrew-backend", "bin"\)/
    );
    assert.match(
      buildScript,
      /build_backend "\$PBS_DIR" "\$ELECTRON_DIR\/backend-dist\/kirocrew-backend" "\$\{TARGET_ARCH:-\}"/
    );
    assert.match(
      buildScript,
      /"\$out\/bin\/python3\.12"(?: -[sP]+)* -m kiro_crew --version/
    );
  });
});


describe("first-download installer design contract", () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  const background = path.join(INSTALLER_ASSETS, "dmg-background.tiff");
  const sidebar = path.join(INSTALLER_ASSETS, "windows-installer-sidebar.bmp");
  const header = path.join(INSTALLER_ASSETS, "windows-installer-header.bmp");
  const installer = fs.readFileSync(path.join(ROOT, "build", "installer.nsh"), "utf8");
  const buildWorkflow = fs.readFileSync(
    path.join(REPO_ROOT, ".github", "workflows", "build.yml"),
    "utf8"
  );
  const runtimeScript = fs.readFileSync(
    path.join(REPO_ROOT, ".github", "scripts", "test-windows-installer.ps1"),
    "utf8"
  );

  it("positions the macOS app and Applications target on the branded background", () => {
    assert.equal(pkg.build.dmg.background, "../../packaging/installer-assets/dmg-background.tiff");
    assert.equal(pkg.build.dmg.title, "${productName}");
    assert.equal(pkg.build.dmg.iconSize, 96);
    assert.equal(pkg.build.dmg.iconTextSize, 13);
    assert.equal(pkg.build.dmg.filesystem, "HFS+");
    assert.deepEqual(pkg.build.dmg.contents, [
      { x: 170, y: 246, type: "file" },
      { x: 490, y: 246, type: "link", path: "/Applications" },
    ]);
    assert.deepEqual(tiffPages(background), [
      { width: 660, height: 420, xResolution: 72, yResolution: 72, resolutionUnit: 2 },
      { width: 1320, height: 840, xResolution: 144, yResolution: 144, resolutionUnit: 2 },
    ]);
  });

  it("uses NSIS-native branded artwork without changing the assisted install flow", () => {
    assert.equal(
      pkg.build.nsis.installerSidebar,
      "../../packaging/installer-assets/windows-installer-sidebar.bmp"
    );
    assert.equal(
      pkg.build.nsis.installerHeader,
      "../../packaging/installer-assets/windows-installer-header.bmp"
    );
    assert.deepEqual(bmpInfo(sidebar), { width: 164, height: 314, bitsPerPixel: 24 });
    assert.deepEqual(bmpInfo(header), { width: 150, height: 57, bitsPerPixel: 24 });
    for (const eyeRegion of [
      { left: 84, top: 15, right: 96, bottom: 29 },
      { left: 106, top: 8, right: 119, bottom: 23 },
      { left: 98, top: 32, right: 114, bottom: 47 },
    ]) {
      assert.ok(bmpDarkPixelCount(header, eyeRegion) >= 6);
    }
    assert.equal(pkg.build.nsis.oneClick, false);
    assert.equal(pkg.build.nsis.perMachine, false);
    assert.equal(pkg.build.nsis.allowToChangeInstallationDirectory, false);
    assert.equal(pkg.build.nsis.runAfterFinish, true);
  });

  it("keeps the version branding text above the bottom divider line on every faded page", () => {
    assert.match(installer, /!define KIRO_MUI_LINE_STANDARD 1035\b/);
    assert.match(installer, /!define KIRO_MUI_LINE_FULLWINDOW 1045\b/);
    const keep = installer.match(/Function KiroKeepBrandingAboveLine[\s\S]*?FunctionEnd/);
    assert.ok(keep, "KiroKeepBrandingAboveLine is defined");
    assert.match(keep[0], /IntOp \$1 \$1 \| \$\{KIRO_WS_CLIPSIBLINGS\}/);
    assert.match(keep[0], /SetWindowLongW\(p r0, i \$\{KIRO_GWL_STYLE\}, i r1\)/);
    assert.match(keep[0], /SetWindowPos\(p r0, p \$\{KIRO_HWND_BOTTOM\},/);
    const fadeIn = installer.match(/Function KiroFadeInPage[\s\S]*?FunctionEnd/)[0];
    const silentReturn = fadeIn.indexOf("Return");
    const noAnimationBranch = fadeIn.indexOf("$KiroAnimationsEnabled == 0");
    for (const line of ["KIRO_MUI_LINE_STANDARD", "KIRO_MUI_LINE_FULLWINDOW"]) {
      const call = fadeIn.indexOf(`Push \${${line}}\n  Call KiroKeepBrandingAboveLine`);
      assert.ok(call > silentReturn && call < noAnimationBranch, `${line} is reordered on every shown page`);
    }
    assert.match(
      fadeIn,
      /AnimateWindow[\s\S]*?RedrawWindow\(p \$HWNDPARENT, p 0, p 0, i \$\{KIRO_RDW_REPAINT\}\)[\s\S]*?StrCpy \$KiroWindowVisible 1/
    );
  });

  it("cross-fades native pages without stalling extraction and enforces an install-time ceiling", () => {
    const assistedInstallerTemplate = fs.readFileSync(ASSISTED_INSTALLER_TEMPLATE, "utf8");
    assert.doesNotMatch(installer, /Page custom/);
    // The one Sleep is the uninstall retry; the "deletes the app executable" test pins where it sits.
    assert.deepEqual(installer.match(/NSD_(?:Create|Kill)Timer|Sleep\s+\d+/g), ["Sleep 500"]);
    assert.match(installer, /KIRO_SPI_GETCLIENTAREAANIMATION/);
    assert.match(installer, /SystemParametersInfoW/);
    assert.match(installer, /AnimateWindow\(p \$HWNDPARENT, i \$\{KIRO_FADE_IN_MS\}, i \$0/);
    assert.match(installer, /AnimateWindow\(p \$HWNDPARENT, i \$\{KIRO_FADE_OUT_MS\}, i \$0/);
    assert.match(installer, /Function \.onGUIEnd[\s\S]*?Call KiroFadeOutPage[\s\S]*?FunctionEnd/);
    assert.match(
      installer,
      /!macro customWelcomePage[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_PRE KiroWelcomePre[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroFadeOutPage[\s\S]*?!insertmacro MUI_PAGE_WELCOME/
    );
    assert.match(
      installer,
      /!macro customInstallMode[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroInstallModeLeave/
    );
    assert.match(
      installer,
      /!macro customPageAfterChangeDir[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroFadeOutPage/
    );
    assert.match(
      installer,
      /!macro customFinishPage[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_SHOW KiroFadeInPage[\s\S]*?MUI_PAGE_CUSTOMFUNCTION_LEAVE KiroFadeOutPage[\s\S]*?!insertmacro MUI_PAGE_FINISH/
    );
    const startAppContract = /Function StartApp[\s\S]*?!define MUI_FINISHPAGE_RUN_FUNCTION "StartApp"/;
    // StartApp may diverge from electron-builder's locked template in EXACTLY
    // ONE expression: the launch target. Upstream launches $launchLink, which
    // installSection.nsh resolves to the Start Menu shortcut when one exists --
    // and an update does not necessarily repoint that shortcut, because
    // registryAddInstallInfo records KeepShortcuts="true". A shortcut left
    // naming a previous install root makes the post-update relaunch start the
    // OLD executable, which is the update loop this diverges to prevent. So the
    // assertion rewrites our launch line back to upstream's and demands
    // equality: the one intended difference is pinned, and any OTHER drift from
    // the template still fails here.
    const oursStartApp = normalizedNsisBlock(installer, startAppContract);
    const upstreamStartApp = normalizedNsisBlock(assistedInstallerTemplate, startAppContract);
    const oursLaunch =
      '${StdUtils.ExecShellAsUser} $0 "$INSTDIR\\${APP_EXECUTABLE_FILENAME}" "open" "$1"';
    const upstreamLaunch = '${StdUtils.ExecShellAsUser} $0 "$launchLink" "open" "$1"';
    assert.ok(
      oursStartApp.includes(oursLaunch),
      "StartApp must relaunch the executable this installer just wrote"
    );
    assert.equal(
      oursStartApp.includes(upstreamLaunch),
      false,
      "StartApp must not relaunch through a shortcut an update may leave stale"
    );
    // Fails when a dependency upgrade changes upstream's launch line, so the
    // divergence gets re-derived against the new template instead of silently
    // continuing to pass against a line that no longer exists.
    assert.ok(
      upstreamStartApp.includes(upstreamLaunch),
      "upstream StartApp no longer launches $launchLink -- re-derive this divergence"
    );
    assert.equal(
      oursStartApp.replace(oursLaunch, upstreamLaunch),
      upstreamStartApp,
      "customFinishPage may diverge from the locked StartApp contract ONLY in its launch target"
    );
    assert.match(buildWorkflow, /test-windows-installer\.ps1/);
    assert.match(runtimeScript, /^\$MaxInstallSeconds = 200$/m);
    // The PR gate is the performance ceiling: tighter than the release smoke, never looser.
    const releaseSmoke = fs.readFileSync(
      path.join(REPO_ROOT, "scripts", "smoke-windows-install.ps1"),
      "utf8"
    );
    const ceiling = (text) => Number(text.match(/^\$MaxInstallSeconds = (\d+)$/m)[1]);
    assert.ok(ceiling(runtimeScript) <= ceiling(releaseSmoke));
    assert.match(runtimeScript, /^\$MaxGatewayReadySeconds = 50$/m);
    assert.match(runtimeScript, /silent-install-seconds=/);
    assert.match(runtimeScript, /gateway-ready-seconds=/);
    // The pyc floor is a parameter now (build.yml passes a lower value for the
    // PR-time job, whose payload has no voice extras); the 1000 default is the
    // full-bundle contract and stays pinned here.
    assert.match(runtimeScript, /^\s*\[int\]\$MinStartupPycs = 1000$/m);
    assert.match(runtimeScript, /startupPycCount -lt \$MinStartupPycs/);
    assert.match(runtimeScript, /\/api\/ready/);
    assert.match(
      runtimeScript,
      /\$env:KIRO_HOME = Join-Path \$gatewayHome "kiro"/
    );
    assert.match(runtimeScript, /WaitForExit\(\$MaxInstallSeconds \* 1000\)/);
    assert.match(runtimeScript, /native-install-mode\.png/);
  });

  it("boots the installed gateway with the bytecode environment the packaged app uses", () => {
    // The script's uninstall-residue assertion is only about the shipped
    // configuration when the gateway boot before it runs with the packaged
    // app's bytecode variables and nothing more. That is safe because the
    // generated uninstaller removes $INSTDIR recursively (installer.nsh defines
    // no customRemoveFiles), so a __pycache__ the boot writes beside the
    // bundled sources does not outlive the uninstall.
    const uninstaller = fs.readFileSync(UNINSTALLER_TEMPLATE, "utf8");
    assert.match(uninstaller, /^\s*RMDir \/r \$INSTDIR\r?$/m);
    assert.doesNotMatch(installer, /customRemoveFiles/);
    assert.match(installer, /removes \$INSTDIR recursively/);
    assert.doesNotMatch(runtimeScript, /install log recorded/);

    const boot = runtimeScript.match(
      /\$env:KIROCREW_HOME = \$gatewayHome\r?\n[\s\S]*?"-m", "kiro_crew", "gateway"/
    );
    assert.ok(boot, "the gateway boot block was not found");
    const { gatewayBytecodeEnvironment } = require("../gateway-env");
    const shipped = gatewayBytecodeEnvironment("win32", "C:\\unused\\cache", true);
    for (const [name, value] of Object.entries(shipped)) {
      // PowerShell cannot hold an empty environment variable: removing it is how
      // the script hands CPython the "adjacent caches" meaning of an empty prefix.
      const expected = value === ""
        ? new RegExp(`Remove-Item -Path Env:${name} `)
        : new RegExp(`\\$env:${name} = "${value.replace(/\\/g, "\\\\")}"`);
      assert.match(boot[0], expected);
    }
    const bytecodeVariables = [...boot[0].matchAll(/Env:(PYTHON(?:DONTWRITEBYTECODE|PYCACHEPREFIX))\b/gi)]
      .map(match => match[1]);
    assert.deepEqual(bytecodeVariables, Object.keys(shipped));
    // `-B` would ban the writes the shipped app allows, in the gateway or in
    // the fake backend it spawns; only the measurement-only path-budget run
    // keeps it, because measuring must write nothing into the tree.
    const gatewayRuns = [...runtimeScript.matchAll(/"-m", "kiro_crew", "gateway"/g)];
    const fakeBackendRuns = [...runtimeScript.matchAll(/-m kiro_crew\.testing\.fake_acp_backend/g)];
    assert.ok(gatewayRuns.length > 0, "no gateway launch found in the gate script");
    assert.ok(fakeBackendRuns.length > 0, "no fake backend launch found in the gate script");
    for (const run of [...gatewayRuns, ...fakeBackendRuns]) {
      const line = runtimeScript.slice(runtimeScript.lastIndexOf("\n", run.index) + 1, run.index);
      assert.doesNotMatch(line, /(^|[\s"])-B([\s"]|$)/, `interpreter launch carries -B: ${line}`);
    }
  });

  it("deletes the app executable with retries before the uninstall's single delete pass", () => {
    // customUnInstall is inserted before the template's one RMDir /r $INSTDIR,
    // so the retried delete of the executable runs first. A
    // customUnInstallSection would add a components page to every interactive
    // uninstall (installer.nsi inserts MUI_UNPAGE_COMPONENTS for it).
    const uninstaller = fs.readFileSync(UNINSTALLER_TEMPLATE, "utf8");
    const hook = uninstaller.search(/^\s*!insertmacro customUnInstall\r?$/m);
    const removal = uninstaller.search(/^\s*RMDir \/r \$INSTDIR\r?$/m);
    assert.ok(hook > 0 && removal > hook, "customUnInstall must run before RMDir /r $INSTDIR");
    assert.doesNotMatch(installer, /customUnInstallSection/);

    const unInstall = normalizedNsisBlock(installer, /!macro customUnInstall\r?\n[\s\S]*?!macroend/);
    assert.match(
      unInstall,
      /^!macro customUnInstall\n\$\{ifNot\} \$\{isUpdated\}\n[\s\S]*\$\{For\} \$R0 1 20\nDelete "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}"\n\$\{IfNot\} \$\{FileExists\} "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}"\n\$\{ExitFor\}\n\$\{EndIf\}\nSleep 500\n\$\{Next\}\n\$\{endIf\}\n!macroend$/
    );
  });

  it("discloses the external Kiro CLI prerequisite before first launch", () => {
    // A fresh install launches the app from the native finish page. The default
    // backend needs Kiro CLI, but the desktop bundle deliberately does not
    // install or sign in to it. Keep that handoff on the installer surface so a
    // user does not discover the extra setup only after leaving the wizard.
    assert.match(installer, /!define MUI_FINISHPAGE_TEXT "\$\(KiroCliPrerequisiteText\)"/);
    assert.match(installer, /!define MUI_FINISHPAGE_LINK "\$\(KiroCliPrerequisiteLink\)"/);
    assert.match(
      installer,
      /!define MUI_FINISHPAGE_LINK_LOCATION "https:\/\/kiro\.dev\/cli\/"/,
    );
    assert.match(
      installer,
      /LangString KiroCliPrerequisiteText 1033 ".*default Kiro agent requires Kiro CLI.*kiro-cli login.*"/,
    );
    assert.match(
      installer,
      /LangString KiroCliPrerequisiteLink 1033 "Open the Kiro CLI setup guide"/,
    );

    // The fresh-install default is KAS, which still launches through Kiro CLI's
    // own ACP relay and accepts its `kiro-cli login`. The copy above stays true
    // only while that default is a Kiro CLI–hosted agent, so pin it here.
    const backends = fs.readFileSync(
      path.join(REPO_ROOT, "src", "kiro_crew", "agent_sdk", "backends.py"),
      "utf8",
    );
    assert.match(
      backends,
      /^DEFAULT_ACP_BACKEND = ACP_BACKEND_(KAS|KIRO)$/m,
      "installer copy must change if a fresh configuration stops defaulting to a Kiro CLI-hosted agent",
    );
    const configSections = fs.readFileSync(
      path.join(REPO_ROOT, "src", "kiro_crew", "config", "sections_agent.py"),
      "utf8",
    );
    assert.match(
      configSections,
      /acp_backend: str = field\(\s*default=DEFAULT_ACP_BACKEND/,
      "the field default must read DEFAULT_ACP_BACKEND, the value pinned above",
    );

    const updateLocales = [
      ...installer.matchAll(/^LangString KiroUpdateProgress (\d+) /gm),
    ]
      .map((match) => match[1])
      .sort();
    for (const key of ["KiroCliPrerequisiteText", "KiroCliPrerequisiteLink", "KiroUnmovableFile"]) {
      const prerequisiteLocales = [
        ...installer.matchAll(new RegExp(`^LangString ${key} (\\d+) `, "gm")),
      ]
        .map((match) => match[1])
        .sort();
      assert.deepEqual(
        prerequisiteLocales,
        updateLocales,
        `${key} must cover every language shipped by the NSIS installer`,
      );
    }
  });

  it("publishes the staged Windows payload without a second small-file copy pass", () => {
    const patchScript = fs.readFileSync(
      path.join(ROOT, "scripts", "patch-nsis-template.js"),
      "utf8"
    );
    assert.equal(pkg.scripts.postinstall, "node scripts/patch-nsis-template.js");
    assert.match(patchScript, /EXPECTED_APP_BUILDER_VERSION = "26\.15\.3"/);
    assert.match(patchScript, /!ifmacrodef customPublishAppPackage/);
    assert.match(
      installer,
      /!macro customPublishAppPackage SOURCE DESTINATION[\s\S]*?Rename "\$\{SOURCE\}\\resources" "\$\{DESTINATION\}\\resources"[\s\S]*?Rename "\$\{SOURCE\}\\locales" "\$\{DESTINATION\}\\locales"[\s\S]*?CopyFiles \/SILENT "\$\{SOURCE\}\\\*" "\$\{DESTINATION\}"/
    );
  });

  it("ships no kiro-cli unless BUNDLE_KIRO_CLI=1 opts the build in", () => {
    // The shipped app detects the user's own kiro-cli; the first-run gate
    // tells them to install one. A bundled copy ranks above every system
    // install, which hides that step and freezes the runtime at the pin, so
    // the default is off and the install smokes refuse an unasked-for payload.
    const buildScript = fs.readFileSync(
      path.join(REPO_ROOT, "packaging", "build-desktop.sh"),
      "utf8"
    );
    assert.match(buildScript, /if \[ "\$\{BUNDLE_KIRO_CLI:-0\}" = "1" \]; then\n\s*fetch_kiro_cli/);
    for (const smoke of ["smoke-macos-install.sh", "smoke-windows-install.ps1"]) {
      const text = fs.readFileSync(path.join(REPO_ROOT, "scripts", smoke), "utf8");
      assert.doesNotMatch(text, /BUNDLE_KIRO_CLI:-1|BUNDLE_KIRO_CLI -ne "0"|BUNDLE_KIRO_CLI -eq "0"/, smoke);
    }
    for (const workflow of ["build-desktop.yml", "build-windows.yml"]) {
      // Non-comment lines only: a comment may NAME the opt-in while explaining
      // the default; what must not appear is a step that sets or logs it.
      const text = fs.readFileSync(path.join(REPO_ROOT, ".github", "workflows", workflow), "utf8")
        .split("\n").filter(line => !/^\s*#/.test(line)).join("\n");
      assert.doesNotMatch(text, /Bundling kiro-cli|BUNDLE_KIRO_CLI/, workflow);
    }
  });

  it("stages the pinned Windows kiro-cli without installing the MSI when opted in", () => {
    const buildScript = fs.readFileSync(
      path.join(REPO_ROOT, "packaging", "build-desktop.sh"),
      "utf8"
    );
    assert.match(buildScript, /kiro-cli-x86_64-pc-windows-msvc\.msi/);
    assert.match(buildScript, /msiexec\.exe \/a/);
    assert.match(buildScript, /cp -a "\$extracted" "\$dest\/\$entry"/);
    assert.match(buildScript, /threading\.Thread\(target=read_stdout/);
    assert.doesNotMatch(buildScript, /select\.select/);
    assert.doesNotMatch(buildScript, /\[ "\$OS" != "windows" \]/);
  });

  it("ships the Windows startup caches generated after the platform prune", () => {
    const backendResource = pkg.build.extraResources.find(
      resource => resource.from === "backend-dist"
    );
    const buildScript = fs.readFileSync(
      path.join(REPO_ROOT, "packaging", "build-desktop.sh"),
      "utf8"
    );
    assert.deepEqual(backendResource.filter, ["**/*"]);
    assert.match(buildScript, /rm -rf[\s\S]*?include libs tcl/);
    assert.match(buildScript, /llama_cpp_libs\/linux_aarch64/);
    assert.match(buildScript, /DLLs\/_tkinter\.pyd DLLs\/tcl\*\.dll DLLs\/tk\*\.dll/);
    assert.match(
      buildScript,
      /precompile_windows\.py" \\\r?\n\s*--root "\$out" --module kiro_crew\.cli_server --module kiro_crew\.mcp_gateway\.stub\r?$/m
    );
    assert.match(
      buildWorkflow,
      /precompile_windows\.py --root \$out --module kiro_crew\.cli_server --module kiro_crew\.mcp_gateway\.stub\r?$/m
    );
  });

  it("bundles the voice runtime, downloads models on demand, and gates supported targets", () => {
    const buildScript = fs.readFileSync(
      path.join(REPO_ROOT, "packaging", "build-desktop.sh"),
      "utf8"
    );
    const windowsStart = buildScript.indexOf("build_backend_windows() {");
    const windowsEnd = buildScript.indexOf("\n# Stdlib-probe agreement gate", windowsStart);
    assert.ok(windowsStart >= 0 && windowsEnd > windowsStart);
    const windowsBuilder = buildScript.slice(windowsStart, windowsEnd);
    // A model remains a deliberate one-click download, not installer payload.
    assert.doesNotMatch(buildScript, /bundled-models|bundle_default_stt_model/);
    // The recogniser, compressed-audio decoder, and every Python/runtime
    // dependency are installer payload. The gate executes a hash-authenticated,
    // immutable view of the decoder, so pip metadata alone cannot make a release pass.
    assert.match(buildScript, /-m kiro_crew\.stt\.decoder \\\n\s+--install-into "\$2\/kirocrew_ffmpeg\/bin"/);
    assert.match(windowsBuilder, /install_desktop_decoder "\$out\/python\.exe" "\$sp"/);
    assert.doesNotMatch(buildScript, /imageio-ffmpeg/);
    assert.match(buildScript, /ERROR: no prebuilt speech recogniser for supported target/);
    assert.match(buildScript, /macOS Intel[^\n]+legacy backend unsupported/);
    assert.doesNotMatch(buildScript, /bundling without it/);
    assert.match(buildScript, /from kiro_crew\.stt\.engine import probe/);
    assert.match(buildScript, /from kiro_crew\.transcribe import _packaged_ffmpeg_version_probe/);
    assert.match(buildScript, /decoder = _packaged_ffmpeg_version_probe\(\)/);
    // Both halves of the decoder verdict are pinned, because collapsing them back
    // into one boolean is the regression this shape exists to prevent.
    // AUTHENTICITY gates the release everywhere (exit 1 -> the build stops), so
    // pip metadata or a swapped payload still cannot publish. EXECUTABILITY does
    // not, because it is a property of the build host rather than the artifact:
    // an image lacking an OS library the executable load-time imports refuses it
    // before its entry point runs, while the same bytes run for a user, so that
    // case warns and ships (exit 2).
    assert.match(buildScript, /raise SystemExit\(1 if not decoder\.authentic else 2\)/);
    assert.match(buildScript, /ERROR: bundled local voice runtime cannot load/);
    assert.match(buildScript, /authenticated but does not run on THIS host/);
    // The Apple-Silicon decoder must ship as a PLAIN Mach-O so the app signer
    // signs it. Sealing it as a compressed payload (#6746) made Apple's notary
    // service decompress the member, find an unsigned executable inside, and
    // fail the whole macOS release.
    assert.doesNotMatch(buildScript, /seal_macos_ffmpeg_payload/);
    assert.doesNotMatch(buildScript, /source\.with_name\(source\.name \+ "\.gz"\)/);
    assert.match(buildScript, /do NOT re-introduce a compressed payload/);
    assert.match(buildScript, /local_voice_runtime_gate "\$out\/bin\/python3\.12"/);
    assert.match(windowsBuilder, /local_voice_runtime_gate "\$out\/python\.exe"/);

    // Git Bash does not convert /d/a/... once an extras suffix is appended. The
    // Windows build must pass pip a PEP 508 file URI and must not tolerate a
    // failed recogniser install.
    assert.match(
      windowsBuilder,
      /root_uri="\$\(cd "\$ROOT" && "\$out\/python\.exe" -c[\s\S]*?sys\.stdout\.write\(Path\.cwd\(\)\.as_uri\(\)\)/
    );
    assert.match(windowsBuilder, /"kirocrew\[voice-aws\] @ \$root_uri"/);
    assert.match(buildScript, /"\$ROOT\[voice-codex\]"/);
    // Codex dictation is an experimental opt-in, so a target without its media
    // wheels ships without it; only the default recogniser may fail the build.
    const codexInstall = buildScript.slice(
      buildScript.lastIndexOf("env PYTHONNOUSERSITE", buildScript.indexOf('"$ROOT[voice-codex]"')) - 5,
      buildScript.indexOf("fi", buildScript.indexOf('"$ROOT[voice-codex]"'))
    );
    assert.match(codexInstall, /^if ! env PYTHONNOUSERSITE/);
    assert.match(codexInstall, /"\$ROOT\[voice-codex\]"; then\n\s+log "Codex dictation media packages did not install/);
    assert.doesNotMatch(codexInstall, /exit 1/);
    assert.doesNotMatch(windowsBuilder, /"kirocrew\[voice-codex\] @ \$root_uri"/);
    assert.match(windowsBuilder, /"kirocrew\[voice\] @ \$root_uri"/);
    assert.doesNotMatch(windowsBuilder, /"\$ROOT\[voice(?:-aws)?\]"/);
    assert.doesNotMatch(windowsBuilder, /if\s+!\s+[\s\S]*?kirocrew\[voice\]/);
  });

  it("leaves the Feishu SDK out of every backend; the app installs it on first use", () => {
    const buildScript = fs.readFileSync(path.join(REPO_ROOT, "packaging", "build-desktop.sh"), "utf8")
      .split("\n").filter(line => !/^\s*#/.test(line)).join("\n");
    // src/kiro_crew/sdk_extras.py installs it into the data home, outside the
    // signed bundle, so no backend may carry it or trace its bytecode.
    assert.doesNotMatch(buildScript, /\[feishu\]/);
    assert.doesNotMatch(buildScript, /--module lark_oapi/);
  });

  it("shows native progress for updates without adding setup decisions", () => {
    assert.deepEqual(
      [...installer.matchAll(/^LangString KiroUpdateProgress (\d+) /gm)].map((match) => Number(match[1])),
      [
        1033, 1031, 1036, 3082, 2052, 1028, 1041, 1042, 1040, 1043, 1030, 1053, 1044,
        1035, 1049, 2070, 1046, 1045, 1058, 1029, 1051, 1038, 1025, 1055, 1054, 1066,
      ],
      "the update progress contract must cover every default electron-builder installer language"
    );
    assert.match(
      installer,
      /LangString KiroUpdateProgress 1033 "This can take several minutes\. \$\{PRODUCT_NAME\} will reopen automatically\."/
    );
    assert.match(
      installer,
      /Function KiroWelcomePre[\s\S]*?\$KiroVisibleUpdate == 1[\s\S]*?Abort[\s\S]*?FunctionEnd/
    );
    assert.match(
      installer,
      /!macro customInstallMode[\s\S]*?\$KiroVisibleUpdate == 1[\s\S]*?StrCpy \$isForceMachineInstall 1[\s\S]*?StrCpy \$isForceCurrentInstall 1/
    );
    assert.match(
      installer,
      /Function KiroFinishPagePre[\s\S]*?\$KiroVisibleUpdate == 1[\s\S]*?\$\{If\} \$\{isForceRun\}[\s\S]*?Call StartApp[\s\S]*?!insertmacro quitSuccess[\s\S]*?FunctionEnd/
    );
    assert.match(
      installer,
      /!macro customInit[\s\S]*?\$\{If\} \$\{isUpdated\}[\s\S]*?\$\{If\} \$\{Silent\}[\s\S]*?SetSilent normal/
    );
    assert.match(
      installer,
      /Function KiroInstFilesShow[\s\S]*?\$KiroVisibleUpdate == 1[\s\S]*?GetDlgItem \$0 \$HWNDPARENT 1038[\s\S]*?SendMessage \$0 \$\{KIRO_WM_SETTEXT\} 0 "STR:\$\(KiroUpdateProgress\)"[\s\S]*?EnableWindow \$0 0[\s\S]*?ShowWindow \$0 \$\{KIRO_SW_HIDE\}[\s\S]*?FunctionEnd/
    );
    assert.match(
      installer,
      /Function KiroAbortPre[\s\S]*?\$KiroVisibleUpdate == 1[\s\S]*?Abort[\s\S]*?FunctionEnd[\s\S]*?!define MUI_PAGE_FUNCTION_ABORTWARNING KiroAbortPre/
    );
    // The one Sleep is the uninstall retry; the "deletes the app executable" test pins where it sits.
    assert.deepEqual(installer.match(/NSD_(?:Create|Kill)Timer|Sleep\s+\d+/g), ["Sleep 500"]);
  });

  it("never relocates the install root on an update", () => {
    // electron-updater re-runs this installer with --updated against an install
    // that by definition already exists, so KiroEnsureAppInstallDir's
    // collision-nesting would resolve $INSTDIR to a FRESH subdirectory and put
    // the new version beside the running one instead of over it. That leaves two
    // parallel installs, and the post-install relaunch plus every shortcut kept
    // by KeepShortcuts="true" go on naming the old one -- so the app comes back
    // on the version it just updated away from and re-offers the same update
    // forever.
    //
    // The guard has to be the FIRST thing the function does. The two guards
    // after it are both downstream of one registry value: upstream reads
    // InstallLocation into $perUserInstallationFolder /
    // $perMachineInstallationFolder, and customInit turns those into
    // $KiroHasPer*Installation. When that value is absent both read 0 and the
    // update nests, which is why the update path must not depend on them.
    const ensureInstallDir = normalizedNsisBlock(
      installer,
      /Function KiroEnsureAppInstallDir[\s\S]*?FunctionEnd/
    );
    assert.match(
      ensureInstallDir,
      /^Function KiroEnsureAppInstallDir\n\$\{If\} \$KiroVisibleUpdate == 1\n\$\{AndIf\} \$KiroAppExeName != ""\n\$\{AndIf\} \$\{FileExists\} "\$KiroInstallDir\\\$KiroAppExeName"\nReturn\n\$\{EndIf\}\n/,
      "an update must return before any install-dir nesting can run, and only for a root it can prove is ours"
    );
    // The update bypass must stay conditional on that ownership proof. `--updated`
    // is a command-line flag on a user-runnable installer, so it can arrive with
    // `/D=<any existing directory>`; an unconditional bypass would adopt a
    // directory this installer never created and the generated uninstaller, which
    // removes $INSTDIR recursively, would delete the user's contents there.
    assert.equal(
      /\$\{If\} \$KiroVisibleUpdate == 1\nReturn/.test(ensureInstallDir),
      false,
      "the update bypass must require proof the install root is ours, not return unconditionally"
    );
    // The name must be proven non-empty BEFORE it is appended. IfFileExists
    // matches a directory as readily as a file, so an empty $KiroAppExeName
    // collapses the ownership proof into a bare directory test -- the same
    // failure the ${APP_EXECUTABLE_FILENAME} assertion below exists to prevent,
    // reached by a different route: the variable never having been assigned at
    // all. Only customInit assigns it, so without this the whole guard rests on
    // customInit having run first, and a future page callback inserted ahead of
    // it would silently turn the ownership proof back into "does this directory
    // exist".
    assert.match(
      ensureInstallDir,
      /\$\{AndIf\} \$KiroAppExeName != ""/,
      "the ownership test must reject an empty executable name before appending it"
    );
    // The ownership test must read the executable name from a VARIABLE, never the
    // ${APP_EXECUTABLE_FILENAME} define. That define lives in the template's
    // common.nsh, which is included after installer.nsh, so a Function body --
    // compiled at !include time -- cannot see it. NSIS does not fail loudly on
    // that: it emits `warning 6000: unknown variable/constant` and DROPS the
    // token, silently reducing the test to a bare directory path so the bypass
    // fires for a directory we do not own. customInit assigns $KiroAppExeName
    // instead, because a !macro body expands late enough to see the define.
    assert.equal(
      /\$\{APP_EXECUTABLE_FILENAME\}/.test(ensureInstallDir),
      false,
      "KiroEnsureAppInstallDir must not reference the ${APP_EXECUTABLE_FILENAME} define at include time"
    );
    assert.match(
      installer,
      /!macro customInit[\s\S]*?StrCpy \$KiroAppExeName "\$\{APP_EXECUTABLE_FILENAME\}"/,
      "customInit must resolve $KiroAppExeName, since only a macro body sees that define"
    );
    // The guard must NOT be written as ${isUpdated}. That expands to a
    // StdUtils::TestParameter plugin call, and a Function body is compiled when
    // installer.nsh is !included -- before the generated script runs
    // !addplugindir -- so it breaks the build with "Plugin not found, cannot
    // call StdUtils::TestParameter". Only a !macro body (customInit) may test it,
    // because that expands at its !insertmacro site. Asserted here because the
    // two forms look interchangeable and the failure is invisible until an actual
    // NSIS compile runs in CI.
    assert.equal(
      /\$\{isUpdated\}/.test(ensureInstallDir),
      false,
      "KiroEnsureAppInstallDir must not call the plugin-backed ${isUpdated} at include time"
    );
    // A first install reuses only a product-name folder proven ours by a non-empty
    // executable name, and nests past any other existing directory, because the
    // generated uninstaller removes $INSTDIR recursively.
    assert.match(
      ensureInstallDir,
      /KiroCheckFreshInstallDir:\n(?:;.*\n)*\$\{If\} \$KiroAppExeName != ""\n\$\{AndIf\} \$\{FileExists\} "\$KiroInstallDir\\\$KiroAppExeName"\nGoto KiroFreshInstallDirReady\n\$\{EndIf\}\n[\s\S]*?KiroFreshInstallDirExists:\nStrCpy \$KiroInstallDir "\$KiroInstallDir\\\$\{APP_FILENAME\}"/,
      "a fresh install must reuse only a product-name folder holding our executable and nest past any other"
    );
  });

  it("repoints kept shortcuts once an update has proven install-root ownership", () => {
    // KeepShortcuts="true" makes addStartMenuLink / addDesktopLink preserve
    // whatever .lnk a previous install left behind, so a machine carrying two
    // sibling install roots keeps launching the stale one from its shortcuts
    // even though updates land on the live root. The customInstall hook
    // rewrites this channel's own links at the root the update just wrote.
    const heal = normalizedNsisBlock(installer, /!macro customInstall\r?\n[\s\S]*?!macroend/);
    // The gate must stay exactly (visible update) AND (kept shortcuts) AND
    // (physical bifurcation evidence). The $keepShortcuts assignment carries
    // the pre-extraction ${FileExists} "$appExe" ownership proof -- a
    // FileExists probe inside this macro would be vacuously true, because
    // customInstall expands after installApplicationFiles wrote the
    // executable. $KiroStaleSibling keeps the rewrite off healthy machines:
    // CreateShortCut resets a link's arguments/icon/working directory, so a
    // machine with a single install root must never have its customized
    // shortcuts rewritten. Pinning all three conditions means deleting any
    // one, or widening the gate to unproven installs or healthy machines,
    // fails here.
    assert.match(
      heal,
      /\$\{If\} \$KiroVisibleUpdate == 1\n\$\{AndIf\} \$keepShortcuts == "true"\n\$\{AndIf\} \$KiroStaleSibling == 1\n/,
      "shortcut healing must be gated on visible-update + kept-shortcuts ownership proof + bifurcation evidence"
    );
    // The bifurcation flag is default-deny: it starts 0, and only the two
    // sibling existence probes (stale parent root / stale nested child) may
    // arm it -- both use the same executable-presence evidence standard as
    // the update bypass.
    assert.match(
      heal,
      /^!macro customInstall\n(?:;[^\n]*\n)*StrCpy \$KiroStaleSibling 0\n/,
      "the bifurcation flag must default to 0 before any probe runs"
    );
    assert.match(
      heal,
      /\$\{AndIf\} \$\{FileExists\} "\$KiroStaleSiblingProbe\\\$\{APP_EXECUTABLE_FILENAME\}"\nStrCpy \$KiroStaleSibling 1/,
      "the stale-parent probe must require this app's executable at the parent root"
    );
    assert.match(
      heal,
      /\$\{If\} \$\{FileExists\} "\$INSTDIR\\\$\{APP_FILENAME\}\\\$\{APP_EXECUTABLE_FILENAME\}"\nStrCpy \$KiroStaleSibling 1/,
      "the stale-child probe must require this app's executable in the nested ${APP_FILENAME} child"
    );
    assert.equal(
      heal.match(/StrCpy \$KiroStaleSibling 1/g).length,
      2,
      "only the two sibling probes may arm the bifurcation flag"
    );
    // The rewrite target must name the install root THIS run wrote. Any
    // registry-derived path could itself be the stale sibling. Each rewrite is
    // existence-gated so a shortcut the user deleted stays deleted, and the
    // CreateShortCut arguments mirror the template's own calls.
    assert.match(
      heal,
      /\$\{If\} \$\{FileExists\} "\$newStartMenuLink"\nClearErrors\nCreateShortCut "\$newStartMenuLink" "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}" "" "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}" 0 "" "" "\$\{APP_DESCRIPTION\}"/,
      "the Start Menu link must be re-created at $INSTDIR with the template's own arguments"
    );
    assert.match(
      heal,
      /\$\{If\} \$\{FileExists\} "\$newDesktopLink"\nClearErrors\nCreateShortCut "\$newDesktopLink" "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}" "" "\$INSTDIR\\\$\{APP_EXECUTABLE_FILENAME\}" 0 "" "" "\$\{APP_DESCRIPTION\}"/,
      "the Desktop link must be re-created at $INSTDIR with the template's own arguments"
    );
    // A failed rewrite must leave a breadcrumb: the details pane is muted on
    // this path, and a silent failure means the update reports success while
    // the shortcut still names the stale root.
    assert.match(
      heal,
      /\$\{If\} \$\{Errors\}\nSetDetailsPrint both\nDetailPrint "Could not rewrite the Start Menu shortcut[\s\S]*?SetDetailsPrint lastused\nClearErrors/,
      "a failed Start Menu rewrite must print a breadcrumb before clearing the error flag"
    );
    // CreateShortCut drops the AppUserModelID stamp; the template re-stamps
    // after every creation and the heal must too, or the rewritten shortcut
    // loses its taskbar/notification identity registration.
    assert.match(heal, /WinShell::SetLnkAUMI "\$newStartMenuLink" "\$\{APP_ID\}"/);
    assert.match(heal, /WinShell::SetLnkAUMI "\$newDesktopLink" "\$\{APP_ID\}"/);
    // Each branch reproduces the template's own compile-time opt-outs, so a
    // future createStartMenuShortcut/createDesktopShortcut=false config change
    // cannot leave this macro as the only code still writing that link.
    assert.match(
      heal,
      /!ifndef DO_NOT_CREATE_START_MENU_SHORTCUT\n\$\{If\} \$\{FileExists\} "\$newStartMenuLink"/
    );
    assert.match(
      heal,
      /!ifndef DO_NOT_CREATE_DESKTOP_SHORTCUT\n\$\{If\} \$\{FileExists\} "\$newDesktopLink"/
    );
    // Only the template's own resolved link variables (setLinkVars) may be
    // rewritten -- an invented .lnk literal would orphan the heal on a template
    // upgrade and could reach another channel's or application's shortcut.
    assert.doesNotMatch(
      heal,
      /\.lnk/,
      "the heal must use $newStartMenuLink / $newDesktopLink, never a literal shortcut path"
    );
    // The stale sibling install directory is left in place: no ownership proof
    // exists for a recursive delete under %LOCALAPPDATA%\Programs.
    assert.doesNotMatch(heal, /RMDir|\bDelete\b/);
    // The gate's ownership argument rests on two facts in the vendored
    // template, and this platform's NSIS code cannot run in CI, so pin them
    // the way the StartApp test pins assistedInstaller.nsh: an
    // electron-builder bump that breaks either must fail here, not ship a
    // silently dead (or silently widened) heal.
    const installSection = fs.readFileSync(
      path.join(
        ROOT,
        "node_modules",
        "app-builder-lib",
        "templates",
        "nsis",
        "installSection.nsh"
      ),
      "utf8"
    );
    // (a) $keepShortcuts can only become "true" behind the pre-extraction
    // ${FileExists} "$appExe" ownership proof -- the fact the macro's gate
    // borrows.
    assert.match(
      installSection,
      /\$\{andIf\} \$\{FileExists\} "\$appExe"\r?\n\s*StrCpy \$keepShortcuts "true"/,
      "the template must still assign keepShortcuts only behind the pre-extraction $appExe existence proof"
    );
    assert.equal(
      installSection.match(/StrCpy \$keepShortcuts "true"/g).length,
      1,
      "a second keepShortcuts assignment would bypass the ownership proof the heal's gate borrows"
    );
    // (b) customInstall must still expand after extraction and after both link
    // macros, or the heal reads pre-install state / gets overwritten.
    const extractionAt = installSection.indexOf("!insertmacro installApplicationFiles");
    const startMenuAt = installSection.indexOf("!insertmacro addStartMenuLink");
    const desktopAt = installSection.indexOf("!insertmacro addDesktopLink");
    const healAt = installSection.indexOf("!insertmacro customInstall");
    assert.ok(
      extractionAt !== -1 && startMenuAt !== -1 && desktopAt !== -1 && healAt !== -1,
      "the template must still contain the extraction, link, and customInstall insertion points"
    );
    assert.ok(
      extractionAt < startMenuAt && startMenuAt < desktopAt && desktopAt < healAt,
      "customInstall must expand after extraction and after both link macros"
    );
  });

  it("keeps install-root ownership and legacy startup cleanup without custom pages", () => {
    assert.match(installer, /Function KiroEnsureAppInstallDir[\s\S]*?FunctionEnd/);
    assert.match(installer, /!macro customInit[\s\S]*?Call KiroEnsureAppInstallDir/);
    assert.match(
      installer,
      /!macro customPageAfterChangeDir[\s\S]*?Function KiroValidateInstallDirAfterMode/
    );
    assert.match(
      installer,
      /Function KiroInstallModeLeave[\s\S]*?Call KiroValidateInstallDirAfterMode[\s\S]*?Call KiroFadeOutPage[\s\S]*?FunctionEnd/
    );
    assert.doesNotMatch(installer, /Page custom KiroValidateInstallDirAfterMode/);
    assert.match(
      installer,
      /Function KiroValidateInstallDirAfterMode[\s\S]*?Call KiroEnsureAppInstallDir[\s\S]*?StrCpy \$INSTDIR \$KiroInstallDir[\s\S]*?FunctionEnd/
    );
    const validateInstallDir = normalizedNsisBlock(
      installer,
      /Function KiroValidateInstallDirAfterMode[\s\S]*?FunctionEnd/
    );
    assert.doesNotMatch(validateInstallDir, /Abort/);
    assert.match(installer, /GetFileAttributesW/);
    assert.match(installer, /KiroCheckFreshInstallDir/);
    assert.match(
      installer,
      /\$\{ifNot\} \$\{isUpdated\}[\s\S]*?DeleteRegValue SHELL_CONTEXT "\$\{KIRO_RUN_KEY\}" "\$\{PRODUCT_NAME\}"/
    );
    assert.match(installer, /MessageBox MB_OK\|MB_ICONSTOP "\$\(\^CantWrite\)\$KiroInstallDir"/);
    assert.doesNotMatch(installer, /MessageBox[^\r\n]*\$\(\^DirBrowseText\)/);
    assert.match(runtimeScript, /pre-existing-user-file\.txt/);
    assert.match(runtimeScript, /existing-install-file/);
    assert.match(runtimeScript, /invalidProcess\.ExitCode -ne 2/);
    assert.equal(pkg.devDependencies["electron-builder"], "26.15.3");
  });

  it("reports a failed previous-version uninstall without blocking a silent install", () => {
    const installUtil = fs.readFileSync(
      path.join(ROOT, "node_modules", "app-builder-lib", "templates", "nsis", "include", "installUtil.nsh"),
      "utf8"
    );
    // The template runs the hooks INSTEAD of its own body, for both hives.
    const handleResult = normalizedNsisBlock(
      installUtil,
      /Function handleUninstallResult[\s\S]*?FunctionEnd/
    );
    assert.match(
      handleResult,
      /"\$rootKey_uninstallResult" == "SHELL_CONTEXT"\n!ifmacrodef customUnInstallCheck\n!insertmacro customUnInstallCheck\nReturn/
    );
    assert.match(
      handleResult,
      /"\$rootKey_uninstallResult" == "HKEY_CURRENT_USER"\n!ifmacrodef customUnInstallCheckCurrentUser\n!insertmacro customUnInstallCheckCurrentUser\nReturn/
    );
    // The body the hooks replace: a box with no /SD, then exit 2.
    assert.match(
      handleResult,
      /MessageBox MB_OK\|MB_ICONEXCLAMATION "\$\(uninstallFailed\): \$R0"\nDetailPrint `Uninstall was not successful\. Uninstaller error code: \$R0\.`\nSetErrorLevel 2\nQuit/
    );

    for (const hook of ["customUnInstallCheck", "customUnInstallCheckCurrentUser"]) {
      const body = normalizedNsisBlock(installer, new RegExp(`!macro ${hook}\\r?\\n[\\s\\S]*?!macroend`));
      assert.equal(body, `!macro ${hook}\n!insertmacro KiroUninstallResultCheck\n!macroend`);
    }
    const check = normalizedNsisBlock(
      installer,
      /!macro KiroUninstallResultCheck[\s\S]*?!macroend/
    );
    assert.equal(
      check,
      [
        "!macro KiroUninstallResultCheck",
        "${If} ${Errors}",
        "DetailPrint `Uninstall was not successful. Not able to launch uninstaller!`",
        "${ElseIf} $R0 != 0",
        'MessageBox MB_OK|MB_ICONEXCLAMATION "$(uninstallFailed): $R0" /SD IDOK',
        "DetailPrint `Uninstall was not successful. Uninstaller error code: $R0.`",
        "SetErrorLevel 2",
        "Quit",
        "${EndIf}",
        "!macroend",
      ].join("\n")
    );
  });

  it("clears or refuses an installed file the previous uninstaller cannot move, before it runs", () => {
    const code = installer
      .split(/\r?\n/)
      .map(line => line.trim())
      .filter(line => line && !line.startsWith(";"))
      .join("\n");
    const defineOf = name => Number(code.match(new RegExp(`^!define ${name} (\\d+)$`, "m"))[1]);
    const maxMovePath = defineOf("KIRO_MAX_MOVE_PATH");
    const maxMoveDir = defineOf("KIRO_MAX_MOVE_DIR");
    // MAX_PATH (260) less the NUL, and CreateDirectoryW's 248 less the NUL.
    assert.equal(maxMovePath, 259);
    assert.equal(maxMoveDir, 247);
    const budget = fs.readFileSync(
      path.join(REPO_ROOT, "packaging", "check_windows_path_budget.py"),
      "utf8"
    );
    assert.match(budget, /^MAX_USABLE_PATH = 259$/m, "the build budget and the installer must agree");

    // The move root measured is the shape un.atomicRMDir moves into: one
    // CreateDirectory per directory and one Rename per file, under
    // $PLUGINSDIR\old-install, with $R0 the directory below $INSTDIR.
    const uninstaller = fs.readFileSync(UNINSTALLER_TEMPLATE, "utf8");
    const atomic = normalizedNsisBlock(uninstaller, /Function un\.atomicRMDir[\s\S]*?FunctionEnd/);
    assert.match(atomic, /^CreateDirectory "\$PLUGINSDIR\\old-install\$R0\\\$R2"$/m);
    assert.match(atomic, /^Rename "\$INSTDIR\$R0\\\$R2" "\$PLUGINSDIR\\old-install\$R0\\\$R2"$/m);

    // The walk deletes only a .pyc inside __pycache__ or a file of the bundled
    // engine's Node distribution other than node.exe and the LICENSE beside it,
    // and only one over a limit.
    const clear = code.match(/Function KiroClearUnmovableFiles\n[\s\S]*?FunctionEnd/)[0];
    assert.match(clear, /\$\{If\} \$R3 > \$\{KIRO_MAX_MOVE_DIR\}\nStrCpy \$R5 1/);
    assert.match(clear, /StrCpy \$R4 \$R0 "" -12\n\$\{If\} \$R4 == "\\__pycache__"/);
    // $R6: the segment right after \resources\backend-dist\kas\<version> is node.
    assert.match(clear, /^Push \$R6$[\s\S]*^Pop \$R6\nPop \$R5$/m);
    assert.match(
      clear,
      /StrCpy \$R6 0\nStrCpy \$R3 \$R0 28\n\$\{If\} \$R3 == "\\resources\\backend-dist\\kas\\"\nStrCpy \$R3 27\n\$\{Do\}\nIntOp \$R3 \$R3 \+ 1\nStrCpy \$R2 "\$R0\\" 1 \$R3\n\$\{LoopUntil\} \$R2 == "\\"\nStrCpy \$R2 "\$R0\\" 6 \$R3\n\$\{If\} \$R2 == "\\node\\"\nStrCpy \$R6 1\n\$\{EndIf\}\n\$\{EndIf\}/
    );
    // The same scan in JS (StrCpy past the end yields ""; LogicLib == ignores
    // case): only the node directory and what is below it are flagged.
    const kasPrefix = "\\resources\\backend-dist\\kas\\";
    assert.equal(kasPrefix.length, 28);
    const nodeFlag = dir => {
      if (dir.slice(0, 28).toLowerCase() !== kasPrefix) return 0;
      const padded = `${dir}\\`;
      let at = 27;
      do at += 1; while (padded.substr(at, 1) !== "\\");
      return padded.substr(at, 6).toLowerCase() === "\\node\\" ? 1 : 0;
    };
    const kasDir = `${kasPrefix}0.66.117-node22.23.4`;
    assert.equal(nodeFlag(`${kasDir}\\node`), 1);
    assert.equal(nodeFlag(`${kasDir}\\NODE\\node-v22.23.4-win-x64\\node_modules\\npm\\lib`), 1);
    assert.equal(nodeFlag(kasDir), 0);
    assert.equal(nodeFlag(`${kasDir}\\nodes`), 0);
    assert.equal(nodeFlag(`${kasDir}\\bundle`), 0);
    assert.equal(nodeFlag(`${kasDir}\\bundle\\node`), 0);
    assert.equal(nodeFlag(`${kasPrefix}node`), 0);
    assert.equal(nodeFlag(`${kasPrefix}node\\node`), 1);
    assert.equal(nodeFlag("\\resources\\backend-dist\\kirocrew-backend\\Lib\\node"), 0);
    assert.equal(nodeFlag(""), 0);
    const deletes = [...clear.matchAll(/^Delete .*$/gm)];
    assert.equal(deletes.length, 2);
    // Longer of installed path and move target; tested and deleted via \\?\ (a plain Delete past MAX_PATH does nothing).
    assert.match(
      clear,
      /StrLen \$R3 "\$KiroWalkRoot\$R0\\\$R2"\n\$\{If\} \$R3 <= \$\{KIRO_MAX_MOVE_PATH\}\nStrLen \$R3 "\$R0\\\$R2"\nIntOp \$R3 \$R3 \+ \$KiroMoveRootLength\n\$\{EndIf\}\n\$\{If\} \$R3 > \$\{KIRO_MAX_MOVE_PATH\}\n\$\{OrIf\} \$R5 == 1\nStrCpy \$R3 \$R2 "" -4\n\$\{If\} \$R4 == 1\n\$\{AndIf\} \$R3 == "\.pyc"\nDelete "\$KiroWalkPrefix\$KiroWalkRoot\$R0\\\$R2"\n\$\{EndIf\}\n\$\{If\} \$R6 == 1\n\$\{AndIf\} \$R2 != "node\.exe"\n\$\{IfNot\} \$\{FileExists\} "\$KiroWalkPrefix\$KiroWalkRoot\$R0\\node\.exe"\n\$\{OrIf\} \$R2 != "LICENSE"\nDelete "\$KiroWalkPrefix\$KiroWalkRoot\$R0\\\$R2"\n\$\{EndIf\}\n\$\{EndIf\}\n\$\{If\} \$\{FileExists\} "\$KiroWalkPrefix\$KiroWalkRoot\$R0\\\$R2"/
    );
    assert.match(clear, /^FindFirst \$R1 \$R2 "\$KiroWalkRoot\$R0\\\*\.\*"$[\s\S]*^\$\{If\} \$\{FileExists\} "\$KiroWalkRoot\$R0\\\$R2\\\*\.\*"$/m);
    // A root is walked only when it holds this app's executable, via \\?\ when that finds it.
    const root = code.match(/Function KiroClearUnmovableRoot\n[\s\S]*?FunctionEnd/)[0];
    assert.match(
      root,
      /Pop \$KiroWalkRoot\n\$\{If\} \$KiroWalkRoot != ""\n\$\{AndIf\} \$KiroAppExeName != ""\n\$\{AndIf\} \$\{FileExists\} "\$KiroWalkRoot\\\$KiroAppExeName"\nStrCpy \$KiroWalkPrefix ""\n\$\{If\} \$\{FileExists\} "\\\\\?\\\$KiroWalkRoot\\\$KiroAppExeName"\nStrCpy \$KiroWalkPrefix "\\\\\?\\"\n\$\{EndIf\}\nPush ""\nCall KiroClearUnmovableFiles/
    );

    // customInit measures, after $INSTDIR is final and in the instance that can
    // delete there, every root installSection.nsh uninstalls, against the
    // longest name GetTempFileName gives the uninstaller's $PLUGINSDIR, and
    // stops before either uninstall starts.
    const init = code.match(/!macro customInit\n[\s\S]*?!macroend/)[0];
    assert.match(
      init,
      new RegExp(
        [
          "StrCpy \\$INSTDIR \\$KiroInstallDir",
          '\\$\\{If\\} \\$installMode != "all"',
          "\\$\\{OrIf\\} \\$\\{UAC_IsAdmin\\}",
          'StrLen \\$KiroMoveRootLength "\\$TEMP\\\\nsa0000\\.tmp\\\\old-install"',
          'StrCpy \\$KiroUnmovable ""',
          "Push \\$INSTDIR",
          "Call KiroClearUnmovableRoot",
          '\\$\\{If\\} \\$installMode == "all"',
          'ReadRegStr \\$KiroWalkRoot HKCU "\\$\\{UNINSTALL_REGISTRY_KEY\\}" UninstallString',
          "!ifdef UNINSTALL_REGISTRY_KEY_2",
          '\\$\\{If\\} \\$KiroWalkRoot == ""',
          'ReadRegStr \\$KiroWalkRoot HKCU "\\$\\{UNINSTALL_REGISTRY_KEY_2\\}" UninstallString',
          "\\$\\{EndIf\\}",
          "!endif",
          '\\$\\{If\\} \\$KiroWalkRoot != ""',
          'ReadRegStr \\$KiroWalkRoot HKCU "\\$\\{INSTALL_REGISTRY_KEY\\}" InstallLocation',
          "\\$\\{If\\} \\$KiroWalkRoot != \\$INSTDIR",
          "Push \\$KiroWalkRoot",
          "Call KiroClearUnmovableRoot",
          "\\$\\{EndIf\\}",
          "\\$\\{EndIf\\}",
          "\\$\\{EndIf\\}",
          "ClearErrors",
          '\\$\\{If\\} \\$KiroUnmovable != ""',
          'MessageBox MB_OK\\|MB_ICONSTOP "\\$\\(KiroUnmovableFile\\)\\$\\\\r\\$\\\\n\\$\\\\r\\$\\\\n\\$KiroUnmovable" /SD IDOK',
          "SetErrorLevel 2",
          "Quit",
          "\\$\\{EndIf\\}",
          "\\$\\{EndIf\\}",
          "!macroend$",
        ].join("\\n")
      )
    );
    // The uninstall order this relies on: SHELL_CONTEXT, then HKCU when all-users.
    const section = fs.readFileSync(
      path.join(ROOT, "node_modules", "app-builder-lib", "templates", "nsis", "installSection.nsh"),
      "utf8"
    );
    assert.match(
      section,
      /!insertmacro uninstallOldVersion SHELL_CONTEXT\n!insertmacro handleUninstallResult SHELL_CONTEXT\n\n\$\{if\} \$installMode == "all"\n {2}!insertmacro uninstallOldVersion HKEY_CURRENT_USER/
    );

    // The file from the field report, for a nine-character user name: Windows
    // installed it, the uninstaller could not move it, and its source moves.
    const win = path.win32;
    const user = "u".repeat(9);
    const installRoot = win.join("C:\\Users", user, "AppData\\Local\\Programs\\KiroCrew");
    const moveRoot = win.join("C:\\Users", user, "AppData\\Local\\Temp", "nsiAC0D.tmp", "old-install");
    const cacheDir =
      "\\resources\\backend-dist\\kirocrew-backend\\Lib\\site-packages\\lark_oapi\\api\\" +
      "security_and_compliance\\v2\\model\\__pycache__";
    const cache = `${cacheDir}\\p2_security_and_compliance_device_apply_record_device_apply_event_v2.cpython-312.pyc`;
    const source = win.join(win.dirname(cacheDir), "p2_security_and_compliance_device_apply_record_device_apply_event_v2.py");
    assert.equal((installRoot + cache).length, 252);
    assert.ok((installRoot + cache).length <= maxMovePath, "Windows can install it");
    assert.equal((moveRoot + cache).length, 263);
    assert.ok((moveRoot + cache).length > maxMovePath, "the uninstaller cannot move it");
    assert.ok((moveRoot + cacheDir).length <= maxMoveDir);
    assert.ok((moveRoot + source).length <= maxMovePath, "its source still moves");
    assert.equal((win.join(installRoot, ...Array(4).fill(win.basename(installRoot))) + cache).length, 288); // five levels deep: the installed path is the longer one

    // The Windows installer job plants both kinds of file and re-runs the installer.
    assert.match(runtimeScript, /Invoke-SilentReinstall "Re-install over a bytecode cache too deep to move"/);
    assert.match(runtimeScript, /\$deepMoveTarget -gt 259[\s\S]*?if \(-not \[IO\.File\]::Exists\("\\\\\?\\\$deepCacheProbe"\)\)[\s\S]*?Invoke-SilentReinstall "Re-install over a bytecode cache installed past MAX_PATH"/);
    assert.match(runtimeScript, /\$refused\.ExitCode -ne 2/);
    assert.match(runtimeScript, /\$filesAfter -ne \$filesBefore/);
    // It sizes the probes from the Win32 temp path NSIS's $TEMP comes from, not
    // .NET's, which can name the same directory by a longer form.
    assert.match(
      runtimeScript,
      /\$moveRootLength = \$win32Temp\.Length \+ "\\nsa0000\.tmp\\old-install"\.Length/
    );
    assert.doesNotMatch(runtimeScript, /\$moveRootLength = \[IO\.Path\]::GetTempPath\(\)/);
    // The refusal dialog is captured as evidence and uploaded with the job's artifacts.
    assert.match(runtimeScript, /Save-InstallerWindow \$refusalHandle \(Join-Path \$evidence "update-refused-path-too-long\.png"\)/);
    assert.match(buildWorkflow, /website\/electron\/runtime-evidence\/update-refused-path-too-long\.png/);

    // The dialog tells the user the installed version still works and how to update.
    const english = installer.match(/^LangString KiroUnmovableFile 1033 "(.*)"$/m)[1];
    assert.match(english, /installed version still works/);
    assert.match(english, /uninstall \$\{PRODUCT_NAME\}, then run this installer again/);
    assert.match(english, /\$\\r\$\\n\$\\r\$\\nThis installed file's path is too long for the update to move:$/);
    for (const match of installer.matchAll(/^LangString KiroUnmovableFile (\d+) "(.*)"$/gm)) {
      assert.match(match[2], /\$\\r\$\\n\$\\r\$\\n/, `KiroUnmovableFile ${match[1]} must set the path off on its own line`);
      assert.equal((match[2].match(/\$\{PRODUCT_NAME\}/g) || []).length, 2, `KiroUnmovableFile ${match[1]}`);
    }
  });

  it("re-installs silently over the existing install in all three cases, under a stated ceiling", () => {
    for (const stage of [
      "Re-install with nothing running",
      "Re-install over the running app",
      "Re-install beside a running sibling",
    ]) {
      assert.match(runtimeScript, new RegExp(`Invoke-SilentReinstall "${stage}"`));
    }
    assert.match(runtimeScript, /^\$MaxReinstallSeconds = 240$/m);
    assert.match(runtimeScript, /throw "\$Stage did not finish within the \$MaxReinstallSeconds-second ceiling\."/);
    assert.match(runtimeScript, /throw "\$Stage exited with code \$\(\$reinstall\.ExitCode\)\."/);
    // The re-installs run after the installed tree passes the path budget the
    // previous version's uninstaller has to fit.
    assert.ok(
      runtimeScript.indexOf("check_windows_path_budget.py") <
        runtimeScript.indexOf('Invoke-SilentReinstall "Re-install with nothing running"')
    );
  });

  it("names what ran from the install tree and what is still held when the uninstall leaves residue", () => {
    const snapshot = runtimeScript.indexOf("$runningAtUninstall = @(Get-InstallTreeProcesses)");
    const uninstall = runtimeScript.indexOf("$uninstallProcess = Start-Process");
    assert.ok(snapshot >= 0, "the script snapshots the install tree's processes");
    assert.ok(uninstall >= 0, "the script starts the uninstaller");
    assert.ok(snapshot < uninstall, "the snapshot is taken before the uninstall starts");
    assert.ok(runtimeScript.includes("running from the install tree when the uninstall started"));
    assert.ok(runtimeScript.includes("deletable now: "));
    assert.ok(runtimeScript.includes("still held: "));
  });

  it("reuses the shipped logo and opening-animation ghost artwork", () => {
    const normalize = text => text.replaceAll(",", " ").replace(/\s+/g, " ");
    const loading = normalize(fs.readFileSync(path.join(ROOT, "loading.html"), "utf8"));
    const siteLogo = normalize(
      fs.readFileSync(path.join(REPO_ROOT, "site", "public", "kirocrew-logo.svg"), "utf8")
    );
    const dmgSource = normalize(
      fs.readFileSync(path.join(INSTALLER_ASSETS, "dmg-background.svg"), "utf8")
    );
    const sidebarSource = normalize(
      fs.readFileSync(path.join(INSTALLER_ASSETS, "windows-installer-sidebar.svg"), "utf8")
    );
    const headerSource = normalize(
      fs.readFileSync(path.join(INSTALLER_ASSETS, "windows-installer-header.svg"), "utf8")
    );

    const openingGhost = "M398.554 818.914C316.315 1001.03";
    const logoGhost = "M84.76 266.62c-19.2 42.53";
    const logoEyes = [
      "M140.41 203.27c-7.67 0",
      "M171.94 203.27c-7.67 0",
      "M61.06 92.87c-1.57-4.01",
      "M67.53 109.37c-1.57-4.01",
      "M194.79 60.97c3.96 2.55",
      "M178.51 50.47c3.96 2.55",
    ];
    assert.ok(loading.includes(openingGhost));
    assert.ok(dmgSource.includes(openingGhost));
    assert.ok(sidebarSource.includes(openingGhost));
    assert.ok(siteLogo.includes(logoGhost));
    assert.ok(sidebarSource.includes(logoGhost));
    assert.ok(headerSource.includes(logoGhost));
    for (const eye of logoEyes) {
      assert.ok(siteLogo.includes(eye));
      assert.ok(sidebarSource.includes(eye));
      assert.ok(headerSource.includes(eye));
    }
  });

  it("applies the branded layout again after signing and stapling", () => {
    const workflow = fs.readFileSync(
      path.join(REPO_ROOT, ".github", "workflows", "sign-and-notarize.yml"),
      "utf8"
    );
    const helperPath = path.join(REPO_ROOT, "packaging", "signing", "build-dmg.sh");
    const helper = fs.readFileSync(helperPath, "utf8");

    assert.match(workflow, /bash packaging\/signing\/build-dmg\.sh/);
    assert.match(workflow, /unsigned_dmg_key=pre-signed/);
    assert.match(workflow, /work\/layout-template\.dmg/);
    assert.match(helper, /hdiutil convert/);
    assert.match(helper, /hdiutil resize -size min/);
    assert.match(helper, /template and signed app names differ/);
  });
});


// Shared by the microphone and local-network describes below: both need to read
// the two entitlements plists as parsed key->value maps rather than as text.
// Hoisted to module scope so the two blocks cannot drift into slightly different
// parsers and disagree about what a file actually grants.

/**
 * Strip XML comments, repeatedly, until the text stops changing.
 *
 * One pass is not enough: removing an outer `<!-- … -->` can splice together
 * text that forms a NEW `<!--`, so a single replace can leave a comment
 * opener behind. Looping to a fixed point (then asserting nothing is left)
 * is what makes "this key is real, not commented-out prose" trustworthy.
 */
function stripComments(xml) {
  let out = xml;
  for (let i = 0; i < 20; i += 1) {
    const next = out.replace(/<!--[\s\S]*?-->/g, "");
    if (next === out) return next;
    out = next;
  }
  return out;
}

/**
 * Parse an entitlements plist into a plain { key: value } map.
 *
 * Deliberately a scanner rather than a built-from-a-string RegExp: composing
 * a pattern out of a key name means hand-rolling escaping, which is easy to
 * get subtly wrong (CodeQL flags exactly that), and a text match cannot tell
 * a genuine <dict> entry from one mentioned in a comment. Walking the tags
 * gives an exact key->value answer with no escaping in the picture at all.
 * Booleans are all these files hold; anything else is reported as its raw tag.
 */
function parseEntitlements(xml) {
  const body = stripComments(xml);
  assert.equal(body.includes("<!--"), false, "unterminated XML comment");
  const out = {};
  const tag = /<key>([\s\S]*?)<\/key>\s*(<[^>]+>)/g;
  let m;
  while ((m = tag.exec(body)) !== null) {
    const name = m[1].trim();
    const value = m[2].replace(/\s|\//g, "");
    out[name] = value === "<true>" ? true : value === "<false>" ? false : m[2];
  }
  return { entitlements: out, body };
}

// There are TWO signing lanes reading TWO different files (electron-builder
// locally, the enterprise signing service for release), so an entitlement
// present in one and absent from the other still ships a broken bundle on that
// lane. Every entitlement assertion below runs against both.
const ENTITLEMENT_LANES = {
  "electron-builder (build/entitlements.mac.plist)": path.join(
    ROOT, "build", "entitlements.mac.plist"
  ),
  "signing service (packaging/signing/Entitlements.entitlements)": path.resolve(
    ROOT, "..", "..", "packaging", "signing", "Entitlements.entitlements"
  ),
};

// Under the hardened runtime, an Info.plist usage string does NOT grant a
// protected resource — the matching `device.*` entitlement does. With
// audio-input missing, the runtime refused the microphone BEFORE macOS (TCC) was
// consulted, so voice input reported "permission denied" and the user was never
// prompted and had no System Settings toggle to fix it. There are TWO signing
// lanes reading TWO different files (electron-builder locally, the enterprise
// signing service for release), so an entitlement present in one and absent from
// the other still ships a broken bundle on that lane. Pin both.
describe("macOS microphone entitlement (both signing lanes)", () => {
  const MIC = "com.apple.security.device.audio-input";
  const CAMERA = "com.apple.security.device.camera";

  for (const [lane, file] of Object.entries(ENTITLEMENT_LANES)) {
    it(`grants the microphone in the ${lane} lane`, () => {
      const { entitlements } = parseEntitlements(fs.readFileSync(file, "utf8"));
      assert.equal(
        entitlements[MIC],
        true,
        `${file} must set ${MIC} to <true/> as a real dict entry, or the ` +
          "hardened runtime refuses the mic and no prompt ever appears"
      );
    });

    it(`does not request the camera in the ${lane} lane`, () => {
      // Least privilege: permission-handler.js denies any explicit video
      // request, so the camera entitlement would widen the TCC surface for a
      // capability the app never uses. Checked as a parsed key rather than a
      // substring, because these files carry comments that MENTION the camera
      // to explain its absence — a substring test would fail on the very prose
      // documenting the rule.
      const { entitlements } = parseEntitlements(fs.readFileSync(file, "utf8"));
      assert.notEqual(
        entitlements[CAMERA],
        true,
        `${file} must not grant ${CAMERA} — permission-handler.js denies video`
      );
    });

    it(`parses as a well-formed plist in the ${lane} lane`, () => {
      // codesign rejects a malformed plist outright, and the key assertions
      // above would still read a value out of a file that cannot be signed.
      const { entitlements, body } = parseEntitlements(fs.readFileSync(file, "utf8"));
      assert.match(body, /<plist[^>]*>\s*<dict>/, "expected a plist wrapping one dict");
      assert.equal(
        (body.match(/<dict>/g) || []).length,
        (body.match(/<\/dict>/g) || []).length,
        "unbalanced <dict> tags"
      );
      // A dangling key (no value after it) breaks signing, and every value in
      // these files is a boolean — so key count must equal parsed-entry count.
      assert.equal(
        (body.match(/<key>/g) || []).length,
        Object.keys(entitlements).length,
        "every entitlement key must be followed by a value"
      );
      for (const [name, value] of Object.entries(entitlements)) {
        assert.equal(typeof value, "boolean", `${name} must be <true/> or <false/>`);
      }
    });
  }

  it("keeps electron-builder pointed at the entitlements file it signs with", () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
    assert.equal(pkg.build.mac.entitlements, "build/entitlements.mac.plist");
    // `entitlements` is the one that matters for the mic: in Chromium the audio
    // capture runs in the BROWSER (main) process — the renderer only requests it
    // over IPC — and TCC attributes access to the responsible main bundle.
    // Verified against shipping apps: Chrome's and Slack's Renderer helpers
    // carry NO audio-input entitlement, yet their microphones work. Inherit is
    // pinned too so helpers keep the JIT/library-validation keys they need
    // (harmless for audio, and it matches what Slack does).
    assert.equal(pkg.build.mac.entitlementsInherit, "build/entitlements.mac.plist");
    // Without hardenedRuntime the resource-access entitlements are moot — this
    // is what makes audio-input load-bearing rather than decorative.
    assert.equal(pkg.build.mac.hardenedRuntime, true);
  });

  it("ships real Info.plist usage-string copy, not just the key", () => {
    // The entitlement grants the capability; this string is what macOS SHOWS.
    // macOS rejects an EMPTY purpose string, so asserting only that the key
    // exists would pass in exactly the state the prompt is refused — assert the
    // value. Declared here rather than inherited from Electron's generic
    // boilerplate ("This app needs access to the microphone"), so a
    // user-visible, load-bearing prompt is not at an upstream default's mercy.
    const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
    const usage = (pkg.build.mac.extendInfo || {}).NSMicrophoneUsageDescription;
    assert.equal(typeof usage, "string", "NSMicrophoneUsageDescription must be declared");
    assert.ok(
      usage.trim().length >= 20,
      "must be real prompt copy explaining WHY the mic is used, not empty/placeholder"
    );
  });
});

// macOS 15 (Sequoia) gates local-network access behind TCC for EVERY app, not
// just sandboxed ones. An app that declares no local-network intent gets no
// prompt and no row in Privacy & Security -> Local Network, so there is nothing
// for the user to allow and `tccutil reset LocalNetwork <bundle-id>` fails with
// no record to reset. In that state unicast connections from the app's process
// subtree to non-gateway RFC1918 addresses fail INSTANTLY with EHOSTUNREACH,
// which reads as a routing fault rather than a denied permission. That was the
// shipped state: extendInfo declared the microphone and nothing else.
//
// This is the same failure SHAPE as the dead microphone above — capability
// refused, no prompt, no toggle — but NOT the same mechanism, and the difference
// is the whole point of these tests. Local network on a non-sandboxed
// hardened-runtime app is TCC-only: the Info.plist usage string is the entire
// declaration, and there is no entitlement to add. Two neighbouring keys look
// like they would help and must stay OUT:
//
//   * the multicast entitlement is for multicast/broadcast, needs an
//     Apple-granted provisioning profile, and signing with it unprovisioned
//     fails outright;
//   * the App-Sandbox network-client entitlement only means anything under App
//     Sandbox, which this app does not use — shipping it implies a sandbox the
//     bundle is not built for.
//
// So the assertions run in both directions: the usage string must be present,
// and neither cargo-culted entitlement may appear in either signing lane.
describe("macOS local network privacy declaration", () => {
  const MULTICAST = "com.apple.developer.networking.multicast";
  const SANDBOX_NETWORK_CLIENT = "com.apple.security.network.client";

  it("declares local-network intent with real prompt copy", () => {
    // Without this key macOS shows no prompt and creates no TCC record, which
    // is precisely the state where the user cannot grant access even though the
    // System Settings pane exists. As with the mic, assert the VALUE: macOS
    // refuses an empty purpose string, so a present-but-blank key ships the bug.
    const pkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
    const usage = (pkg.build.mac.extendInfo || {}).NSLocalNetworkUsageDescription;
    assert.equal(
      typeof usage,
      "string",
      "NSLocalNetworkUsageDescription must be declared, or LAN access is denied " +
        "with no prompt and no Privacy & Security row to flip"
    );
    assert.ok(
      usage.trim().length >= 20,
      "must be real prompt copy explaining WHY the local network is used"
    );
    // Electron's own bundled Info.plist carries generic boilerplate of the form
    // "This app needs access to …" for keys nobody wrote copy for. Shipping that
    // as a user-facing security prompt is the failure this guards.
    assert.equal(
      /this app needs access to/i.test(usage),
      false,
      "must not ship Electron's generic boilerplate as the prompt copy"
    );
  });

  for (const [lane, file] of Object.entries(ENTITLEMENT_LANES)) {
    it(`adds no local-network entitlement in the ${lane} lane`, () => {
      // Checked as parsed keys, not substrings: the comments in these files and
      // in this test MENTION both names to explain why they are absent, and a
      // substring test would fail on the very prose documenting the rule.
      const { entitlements } = parseEntitlements(fs.readFileSync(file, "utf8"));
      assert.notEqual(
        entitlements[MULTICAST],
        true,
        `${file} must not request ${MULTICAST} — it needs an Apple-granted ` +
          "provisioning profile and breaks signing when unprovisioned; plain " +
          "unicast LAN access does not need it"
      );
      assert.notEqual(
        entitlements[SANDBOX_NETWORK_CLIENT],
        true,
        `${file} must not request ${SANDBOX_NETWORK_CLIENT} — it is an ` +
          "App-Sandbox key and this bundle is not sandboxed"
      );
    });
  }
});

describe("uninstall data preservation contract", () => {
  const electronPkg = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));
  const websitePkg = JSON.parse(
    fs.readFileSync(path.resolve(ROOT, "..", "package.json"), "utf8")
  );
  const main = fs.readFileSync(path.join(ROOT, "main.js"), "utf8");

  it("defines no package-manager uninstall hooks", () => {
    for (const [name, scripts] of [
      ["electron", electronPkg.scripts || {}],
      ["website", websitePkg.scripts || {}],
    ]) {
      assert.equal(Object.hasOwn(scripts, "preuninstall"), false, `${name} preuninstall`);
      assert.equal(Object.hasOwn(scripts, "postuninstall"), false, `${name} postuninstall`);
    }
  });

  it("keeps the data home out of the Windows uninstaller's reach", () => {
    // NSIS generates its own uninstaller, so there is no in-app uninstall
    // handler to audit any more -- the guarantee moves entirely into config.
    // deleteAppDataOnUninstall MUST stay false/absent: it would delete the
    // Electron userData dir on uninstall, and the KiroCrew home under
    // ~/.kiro/crew is user data that survives an uninstall by design.
    assert.notEqual(
      electronPkg.build.nsis?.deleteAppDataOnUninstall,
      true,
      "desktop uninstall must not opt into deleting app data"
    );
  });

  it("carries no Squirrel.Windows lifecycle handling", () => {
    // Squirrel spawned the app with --squirrel-install/-updated/-uninstall and
    // gave it ~15s to create/remove shortcuts and exit. NSIS does that itself,
    // so the handler is gone; a re-introduction would be a silent regression
    // back to a target electron-updater cannot drive.
    assert.equal(main.includes("--squirrel-"), false, "no Squirrel lifecycle flags in main.js");
    assert.equal(main.includes("Update.exe"), false, "no Squirrel Update.exe resolution in main.js");
    assert.equal(
      Object.hasOwn(electronPkg.build, "squirrelWindows"),
      false,
      "squirrelWindows config must not come back"
    );
    assert.deepEqual(electronPkg.build.win.target, ["nsis"]);
  });

  it("uses an assisted installer so nightly installs beside stable", () => {
    // getWindowsInstallationDirName(appInfo, !oneClick || isPerMachine) in
    // app-builder-lib only uses productFilename ("KiroCrew" / "KiroCrew
    // Nightly") when that flag is true. Under oneClick+perUser it falls back to
    // appInfo.sanitizedName -- the npm package name -- which would put both
    // channels in ONE directory named after the package rather than the product.
    // build-desktop.sh's -c.nsis.guid override separates the registry half.
    assert.equal(electronPkg.build.nsis.oneClick, false);
    assert.equal(electronPkg.build.nsis.perMachine, false);
  });

  it("gives nightly its own Linux package identity so it installs beside stable", () => {
    const nightlyOverrides = fs.readFileSync(
      path.resolve(ROOT, "..", "..", "packaging", "build-desktop.sh"),
      "utf8"
    );
    // Linux packages key install identity off the PACKAGE NAME, so a shared name
    // makes dpkg/rpm treat a nightly install as an upgrade of stable and remove
    // it -- the same class as the nsis.guid hazard above. The launcher and
    // desktop-entry names are per-install paths and must move with it.
    for (const override of [
      "-c.deb.packageName=kirocrew-nightly",
      "-c.rpm.packageName=kirocrew-nightly",
      "-c.linux.executableName=kirocrew-desktop-nightly",
      "-c.extraMetadata.desktopName=kirocrew-desktop-nightly.desktop",
    ]) {
      assert.ok(
        nightlyOverrides.includes(override),
        `build-desktop.sh must pass ${override} for the nightly channel`
      );
    }
    // The common nightly block keeps canonical main's per-channel icon so deb
    // and rpm are byte-identical to canonical; the multi-size hicolor directory
    // is applied by linux_target_eb_args to the AppImage ALONE (asserted in the
    // "Linux desktop naming" suite), never as a common override.
    assert.match(nightlyOverrides, /-c\.linux\.icon=icon-nightly\.png/);
    // The nightly hicolor icons are still shipped: the AppImage per-target
    // override consumes build/icons-nightly, so each size must be a valid PNG.
    for (const size of [16, 32, 48, 64, 128, 256, 512]) {
      const icon = path.join(ROOT, "build", "icons-nightly", `${size}x${size}.png`);
      const bytes = fs.readFileSync(icon);
      assert.equal(bytes.toString("hex", 0, 8), "89504e470d0a1a0a", `${icon}: not a PNG`);
      assert.equal(bytes.readUInt32BE(16), size, `${icon}: wrong width`);
      assert.equal(bytes.readUInt32BE(20), size, `${icon}: wrong height`);
    }
    // And the stable defaults they override must be the ones actually shipped,
    // so a rename on either side fails here instead of silently colliding.
    assert.equal(electronPkg.build.deb.packageName, "kirocrew");
    assert.equal(electronPkg.build.rpm.packageName, "kirocrew");
    assert.equal(electronPkg.build.linux.executableName, "kirocrew-desktop");
    assert.equal(electronPkg.desktopName, "kirocrew-desktop.desktop");
    // syncDesktopName is what ties Electron's app_id and the entry's
    // StartupWMClass to desktopName; without it the nightly override above
    // would move the filename but not the window association.
    assert.equal(electronPkg.build.linux.syncDesktopName, true);
  });

  it("makes both Linux packages depend on libgbm, which the desktop binary links", () => {
    // The desktop binary links libgbm.so.1 directly, so the loader refuses to
    // start it when the library is absent. No other declared package requires
    // it: at most it arrives as a recommendation or weak dependency (on Ubuntu
    // 22.04 not even that), so a minimal install gets a package that installs
    // cleanly and then never starts. Each name is the same on every release of
    // its distro family the app targets, so neither needs an alternative.
    for (const [format, name] of [["deb", "libgbm1"], ["rpm", "mesa-libgbm"]]) {
      const declared = electronPkg.build[format].depends.flatMap(entry =>
        entry.split("|").map(alternative => alternative.trim())
      );
      assert.ok(
        declared.includes(name),
        `${format}.depends must name ${name}, or the app fails to start where nothing else installs it`
      );
    }
  });

  it("builds the rpm without /usr/lib/.build-id links", () => {
    // rpmbuild adds a /usr/lib/.build-id/<xx>/<id> symlink for every ELF it
    // packages. Electron's binaries are byte-identical in every app built on
    // the same Electron, so another Electron app's rpm (or our own nightly)
    // claims the same paths and rpm refuses the second install as a file
    // conflict -- which is also how every in-app rpm update failed.
    assert.ok(
      (electronPkg.build.rpm.fpm ?? []).includes("--rpm-rpmbuild-define=_build_id_links none"),
      "rpm.fpm must turn off rpmbuild's build-id links"
    );
  });

  it("keeps OSS4's ALSA stand-in from satisfying the deb's ALSA dependency", () => {
    // On Ubuntu 24.04 OSS4's liboss4-salsa-asound2 provides an unversioned
    // libasound2 and lacks ALSA symbols the binary links, so the app never starts.
    // Naming libasound2t64 first fixes a clean install; the version keeps an
    // already-installed stand-in from satisfying the dependency.
    const alsa = electronPkg.build.deb.depends.filter(entry => entry.includes("libasound2"));
    assert.deepEqual(alsa, ["libasound2t64 | libasound2 (>= 1.0.17)"]);
  });

  it("reclaims the updater cache the generated uninstaller cannot reach", () => {
    // The uninstaller template only ever clears $APPDATA (Roaming), and only
    // under deleteAppDataOnUninstall -- which stays false here to protect
    // ~/.kiro/crew. The electron-updater cache lives under $LOCALAPPDATA and so
    // matches no built-in path: without this macro a full installer payload
    // (~200MB) is orphaned on every uninstall.
    const nsh = fs.readFileSync(path.join(ROOT, "build", "installer.nsh"), "utf8");
    assert.match(nsh, /!macro customUnInstall\b/, "the customUnInstall hook must be defined");
    assert.match(
      nsh,
      /RMDir \/r "\$LOCALAPPDATA\\\$\{APP_PACKAGE_NAME\}-updater"/,
      "the cache name must be COMPOSED from ${APP_PACKAGE_NAME}, not hardcoded: " +
        "app-builder-lib derives updaterCacheDirName from the npm package name, so a " +
        "literal copy stops matching after a rename and silently leaks again"
    );
  });

  it("never deletes the update cache on the auto-update path", () => {
    // electron-updater runs this same uninstaller during an UPDATE (NsisUpdater
    // spawns the new installer with --updated, which the generated isUpdated
    // flag test reads). The cache root holds installer.exe, the baseline the
    // NEXT update diffs against, plus an in-flight pending/ download. Deleting
    // it mid-update would discard a live download and force every subsequent
    // update to transfer the whole installer.
    const nsh = fs.readFileSync(path.join(ROOT, "build", "installer.nsh"), "utf8");
    // Strip comments before locating the guard, so prose mentioning isUpdated or
    // RMDir cannot satisfy (or break) a structural assertion about code.
    const code = nsh
      .split("\n")
      .map(l => (l.trim().startsWith(";") ? "" : l))
      .join("\n");
    const body = code.slice(code.indexOf("!macro customUnInstall"));
    assert.match(body, /\$\{ifNot\} \$\{isUpdated\}/, "every removal must sit behind ifNot isUpdated");
    // Structural, not textual: assert no removal escapes the guard, so a later
    // edit that appends one after ${endIf} fails here.
    const guardStart = body.indexOf("${ifNot} ${isUpdated}");
    const guardEnd = body.indexOf("${endIf}");
    assert.ok(guardEnd > guardStart, "the isUpdated guard must be closed");
    for (const m of body.matchAll(/^\s*(?:RMDir|Delete)\b/gm)) {
      assert.ok(
        m.index > guardStart && m.index < guardEnd,
        `removal at offset ${m.index} sits outside the isUpdated guard`
      );
    }
  });

  it("keeps the uninstaller away from the Kiro Crew data home", () => {
    // The one thing this macro must never touch: sessions, memory, the DB and
    // config. It is user data and survives an uninstall by design.
    const nsh = fs.readFileSync(path.join(ROOT, "build", "installer.nsh"), "utf8");
    // Assert over the EXECUTABLE lines only. Matching raw file text would trip
    // on this file's own prose explaining what it deliberately spares -- a test
    // that fails on its own rationale teaches the next author to delete the
    // rationale. NSIS comments start with ';'.
    const removals = nsh
      .split("\n")
      .map(l => l.trim())
      .filter(l => l && !l.startsWith(";"))
      .filter(l => /^(RMDir|Delete)\b/.test(l));
    assert.ok(removals.length > 0, "expected at least one removal statement to audit");
    for (const line of removals) {
      assert.doesNotMatch(line, /\.kiro/, `data home in a removal path: ${line}`);
      assert.doesNotMatch(line, /\$PROFILE|\$USERPROFILE/, `profile-rooted removal: ${line}`);
      // Kiro-Cli is a separate product with its own installer; removing another
      // product's files would be a bug, not thoroughness.
      assert.doesNotMatch(line, /Kiro-Cli/i, `another product's files: ${line}`);
      // A bare $LOCALAPPDATA / $APPDATA with no subdirectory would wipe the
      // user's entire per-user app data.
      assert.doesNotMatch(
        line,
        /"\$(LOCALAPPDATA|APPDATA)\\?"/,
        `removal targets an app-data ROOT: ${line}`
      );
    }
  });

  it("pins the updater cache name the running app actually resolves", () => {
    // updaterCacheDirName is sanitizedName.toLowerCase() + "-updater" over the
    // npm package `name` (app-builder-lib appInfo.ts), and PublishManager copies
    // it into app-update.yml, which is what electron-updater reads at runtime.
    // The NSIS macro composes the same value from ${APP_PACKAGE_NAME} (=
    // appInfo.name), so this asserts the ONE assumption that lets those two
    // agree: the package name is already lowercase, making the toLowerCase()
    // step a no-op. An uppercase name would leave the macro's composed path
    // mismatched against the real cache dir.
    assert.equal(
      electronPkg.name,
      electronPkg.name.toLowerCase(),
      "an uppercase npm name would desync the NSIS-composed cache path from " +
        "updaterCacheDirName's lowercased value"
    );
    // The name is also NOT platform-scoped: it names the updater cache and the
    // Electron userData dir on every OS, so a mac-specific name is misleading
    // on the two platforms whose installers actually consume it.
    assert.doesNotMatch(
      electronPkg.name,
      /-mac$|-win$|-linux$/,
      "the npm name feeds cross-platform paths; it must not claim one platform"
    );
  });

  it("gives nightly its own per-user state so an uninstall cannot cross channels", () => {
    // THE INVARIANT THAT MAKES customUnInstall's RMDir SAFE. The npm `name`
    // determines updaterCacheDirName AND Electron's userData dir. Shared between
    // channels, both installs write one %LOCALAPPDATA%\<name>-updater and one
    // %APPDATA%\<name> -- so uninstalling nightly would delete stable's pending
    // update download, its differential baseline, and its window state (and vice
    // versa). productName and nsis.guid separate the install directory and the
    // registry key; neither touches per-user state.
    const buildScript = fs.readFileSync(
      path.resolve(ROOT, "..", "..", "packaging", "build-desktop.sh"),
      "utf8"
    );
    assert.ok(
      buildScript.includes("-c.extraMetadata.name=kirocrew-desktop-nightly"),
      "build-desktop.sh must give the nightly channel its own npm name, or the " +
        "uninstaller's cache removal reaches into the other channel's install"
    );
    // The stable default it overrides must be the one actually shipped, so a
    // rename on either side fails here instead of silently re-sharing.
    assert.equal(electronPkg.name, "kirocrew-desktop");
  });

  it("gives nightly its own Windows appId so a channel update cannot orphan the other's shortcuts", () => {
    // WHY THIS IS A WINDOWS-ONLY IDENTITY, SEPARATE FROM THE SHARED macOS ONE.
    //
    // The shared appId is deliberate on macOS: Squirrel.Mac validates an update
    // against the host app's designated requirement, which pins the bundle id,
    // so splitting it would strand every installed mac app. NSIS has no such
    // constraint -- it keys install identity off nsis.guid and productFilename,
    // both of which nightly already overrides.
    //
    // On Windows the shared id is actively harmful, because ${APP_ID} reaches
    // TWO shell registrations that are global per-id rather than per-install:
    //
    //   WinShell::SetLnkAUMI       stamps the AppUserModelID onto both the
    //                              desktop and Start Menu shortcuts
    //   WinShell::UninstAppUserModelId  removes that registration wholesale
    //
    // The damaging path is a real UNINSTALL, not the update path: because
    // nsis.allowToChangeInstallationDirectory is false, the
    // allowToChangeInstallationDirectory define is never emitted, so
    // setIsTryToKeepShortcuts always yields "true" and an update runs the old
    // uninstaller with --keep-shortcuts, which skips the block below. Uninstall
    // one channel, though, and WinShell::UninstAppUserModelId runs against the
    // id BOTH channels share -- deregistering the AppUserModelID the surviving
    // channel's shortcuts still carry. Its desktop shortcut then resolves to a
    // dead registration and the shell reports that app as relocated or missing
    // even though its .exe is untouched.
    //
    // main.js already splits the RUNTIME id (app.setAppUserModelId picks
    // com.amazon.kiro.crew.nightly for a nightly stamp). Leaving the PACKAGED
    // id shared makes the two disagree: the app claims one identity at runtime
    // while its own shortcuts were stamped with the other.
    const buildScript = fs.readFileSync(
      path.resolve(ROOT, "..", "..", "packaging", "build-desktop.sh"),
      "utf8"
    );
    assert.ok(
      buildScript.includes("-c.win.appId=com.amazon.kiro.crew.nightly"),
      "build-desktop.sh must give the nightly channel its own WINDOWS appId, or " +
        "uninstalling one channel deregisters the other channel's shortcut " +
        "AppUserModelID and Windows reports that app as relocated"
    );
    // It must stay WINDOWS-scoped: appInfo.id prefers the platform-specific
    // value, so a top-level override would change the macOS bundle id too and
    // break Squirrel.Mac's designated-requirement check on every installed mac.
    assert.ok(
      !buildScript.includes("-c.appId=com.amazon.kiro.crew.nightly"),
      "the nightly appId override must be win-scoped; a top-level appId would " +
        "also move the macOS bundle id and strand installed mac updates"
    );
    // The runtime id main.js claims for a nightly build must equal the one the
    // installer stamps, or the shortcuts and the process disagree again.
    assert.ok(
      main.includes("com.amazon.kiro.crew.nightly"),
      "main.js must claim the same nightly AppUserModelID the installer stamps"
    );
    // And the shared production id must remain the mac/appId default.
    assert.equal(electronPkg.build.appId, "com.amazon.kiro.crew");
  });
});
