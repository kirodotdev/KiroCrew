// The Ask app (native/ask-app/): its source, its symbol gate, how every macOS
// electron-builder run stages it and how both signing lanes sign it. How the
// shell finds it is desktop-agent-ask-app.test.js's. packaging.test.js is at
// the file line cap, so these live here.
const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const child_process = require("node:child_process");

const ROOT = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(ROOT, "..", "..");
const ASK_APP_DIR = path.join(ROOT, "native", "ask-app");
const HELPER = path.join(REPO_ROOT, "packaging", "desktop-ask-app.sh");
const BUILD_DESKTOP = path.join(REPO_ROOT, "packaging", "build-desktop.sh");
const ALLOWLIST = path.join(ASK_APP_DIR, "allowed-symbols.txt");
const PACKAGE = JSON.parse(fs.readFileSync(path.join(ROOT, "package.json"), "utf8"));

const HAS_BASH = process.platform !== "win32" && commandExists("bash");
const CAN_BUILD =
  process.platform === "darwin" && ["clang", "plutil", "nm", "lipo"].every(commandExists);

function commandExists(name) {
  return child_process.spawnSync("sh", ["-c", `command -v ${name}`]).status === 0;
}

function stripComments(xml) {
  let out = "";
  let at = 0;
  for (;;) {
    const open = xml.indexOf("<!--", at);
    if (open === -1) return out + xml.slice(at);
    const close = xml.indexOf("-->", open + 4);
    if (close === -1) return out + xml.slice(at);
    out += xml.slice(at, open);
    at = close + 3;
  }
}

/** A flat plist dict as { key: value }: strings as strings, booleans as booleans. */
function parsePlist(xml) {
  const body = stripComments(xml);
  assert.equal(body.includes("<!--"), false, "unterminated XML comment");
  const out = {};
  const entry = /<key>([\s\S]*?)<\/key>\s*(<true\s*\/>|<false\s*\/>|<string>([\s\S]*?)<\/string>|<[^>]+>)/g;
  let m;
  while ((m = entry.exec(body)) !== null) {
    const raw = m[2].replace(/\s/g, "");
    out[m[1].trim()] = raw === "<true/>" ? true : raw === "<false/>" ? false : m[3] ?? m[2];
  }
  return { body, entries: out };
}

/** Run *script* in bash with the Ask app helper sourced. */
function bashWithHelper(script, { env = {}, args = [] } = {}) {
  return child_process.spawnSync(
    "bash",
    ["-c", `set -euo pipefail\n. "$HELPER"\n${script}`, "ask-app-test", ...args],
    { encoding: "utf8", env: { ...process.env, HELPER, ...env }, timeout: 120_000 },
  );
}

describe("Ask app source", () => {
  /** The #import, #include and @import lines of *file* in native/ask-app, as `# import` reads too. */
  function importsOf(file) {
    return fs
      .readFileSync(path.join(ASK_APP_DIR, file), "utf8")
      .split("\n")
      .map((line) => line.trim().replace(/^#\s+/, "#"))
      .filter((line) => line.startsWith("#import") || line.startsWith("#include") || line.startsWith("@import"));
  }

  it("imports only Foundation, AppKit and its own decisions", () => {
    const imports = importsOf("main.m");
    assert.ok(imports.includes("#import <AppKit/AppKit.h>"), "main.m must import AppKit");
    for (const line of imports) {
      assert.ok(
        ["#import <AppKit/AppKit.h>", "#import <Foundation/Foundation.h>", '#import "handoff.h"'].includes(line),
        `main.m may import Foundation, AppKit and handoff.h only, not: ${line}`,
      );
    }
    // The decisions are plain C a test compiles without AppKit (ask-app-handoff.test.js).
    assert.deepEqual(importsOf("handoff.h"), ["#include <stdbool.h>"]);
    // A review list, not a copy: any other file here is source the import checks
    // above never read, so adding one is a decision this pin makes on purpose.
    assert.deepEqual(
      fs.readdirSync(ASK_APP_DIR).filter((name) => name !== "build").sort(),
      ["Info.plist", "allowed-symbols.txt", "handoff.h", "main.m"],
    );
  });

  it("wires every answer of handoff.h: the fallback, the hand-back, the exit watch, the check and the Quit", () => {
    const source = fs.readFileSync(path.join(ASK_APP_DIR, "main.m"), "utf8");
    for (const wiring of [
      // An activation hides the app and gives activation back.
      "[NSApp hide:nil];\n    [self giveActivationTo:actions.yieldTo];",
      "[NSApp deactivate];",
      "[NSApp yieldActivationToApplication:person];",
      // The ask link opens on resign-active, or the fallback when that never comes.
      "[self apply:AskResignedActive(&_state)];",
      "performSelector:@selector(handOffFallback) withObject:nil afterDelay:kHandOffFallbackSeconds",
      "[self apply:AskHandOffFallback(&_state)];",
      // The containing app's exit is a kernel event on its pid, beside the workspace's.
      "dispatch_source_create(DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)pid, DISPATCH_PROC_EXIT,",
      "[self apply:AskContainerEnded(&self->_state)];",
      "name:NSWorkspaceDidTerminateApplicationNotification",
      // A running containing app is watched: at launch, once the hand-off started it, at the check.
      "[self apply:AskContainerRunning(&_state, [self runningContainer].processIdentifier)];",
      "[self apply:AskContainerRunning(&self->_state, app.processIdentifier)];",
      "[self apply:AskWaitOver(&_state, [self runningContainer].processIdentifier)];",
      // The app the person was in.
      "NSWorkspaceDidActivateApplicationNotification",
      "NSWorkspaceDidDeactivateApplicationNotification",
      "[self apply:AskFrontAtLaunch(&_state, self.frontBeforeCheckIn,",
      // The person's Quit tells a running containing app first and waits for
      // the open, or the fallback, which runs in the modal mode a waiting quit
      // runs the main run loop in.
      "- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {\n"
        + "  AskActions actions = AskQuitAsked(&_state, [self runningContainer].processIdentifier);",
      "return actions.openQuit ? NSTerminateLater : NSTerminateNow;",
      "if (actions.openQuit) [self openQuitLink];",
      "afterDelay:kQuitLinkWaitSeconds\n                inModes:@[ NSRunLoopCommonModes ]];",
      "[self apply:AskQuitTold(&_state)];",
      "[NSApp replyToApplicationShouldTerminate:YES];",
    ]) {
      assert.ok(source.includes(wiring), `main.m must keep: ${wiring}`);
    }
    assert.ok(source.includes("static const NSTimeInterval kHandOffFallbackSeconds = 0.5;"));
    assert.ok(source.includes("static const NSTimeInterval kQuitLinkWaitSeconds = 1.0;"));
  });

  it("reads the app in front before NSApplication checks it in with LaunchServices", () => {
    // A launch LaunchServices started brings the Ask app to the front as it checks
    // in, so a later read names the Ask app itself (ask-app-handoff.test.js).
    const source = fs.readFileSync(path.join(ASK_APP_DIR, "main.m"), "utf8");
    const body = source.slice(source.indexOf("int main("));
    const read = body.indexOf(
      "int frontBeforeCheckIn = [NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier;",
    );
    const checkIn = body.indexOf("[NSApplication sharedApplication]");
    assert.ok(read > 0, "main() reads the app in front");
    assert.ok(checkIn > read, "before it creates NSApplication");
    assert.equal(source.indexOf("[NSApplication sharedApplication]"), source.indexOf("int main(") + checkIn);
    assert.ok(body.indexOf("delegate.frontBeforeCheckIn = frontBeforeCheckIn;") > checkIn);
    assert.ok(body.indexOf("delegate.frontBeforeCheckIn = frontBeforeCheckIn;") < body.indexOf("[app run];"));
  });

  it("opens only the Ask link and its Quit's link, each at its containing app without activating it", () => {
    const source = fs.readFileSync(path.join(ASK_APP_DIR, "main.m"), "utf8");
    const links = source.split('"').filter((part) => part.startsWith("kirocrew://"));
    // A contract: the two links deep-link.js accepts from the Ask app, no other.
    assert.deepEqual([...new Set(links)], ["kirocrew://ask", "kirocrew://ask/quit"]);
    for (const [opener, link] of [["- (void)openAskLink {", "kAskLink"], ["- (void)openQuitLink {", "kQuitLink"]]) {
      const start = source.indexOf(opener);
      assert.ok(start > 0, opener);
      const body = source.slice(start, source.indexOf("\n}\n", start));
      assert.ok(body.includes("configuration.activates = NO;"), `${opener} activates nothing`);
      assert.ok(body.includes(`openURLs:@[ [NSURL URLWithString:${link}] ]`), `${opener} opens ${link}`);
      assert.ok(body.includes("withApplicationAtURL:_container"), `${opener} opens it at the containing app`);
    }
  });

  it("reads nothing outside its own bundle to find the app it sits in", () => {
    // The containing app's id is stamped into the Ask app's own Info.plist,
    // and a running app is matched by path and id: reading the outer bundle
    // from Downloads, Desktop or Documents would raise a folder prompt.
    const source = fs.readFileSync(path.join(ASK_APP_DIR, "main.m"), "utf8");
    for (const reader of [
      "bundleWithURL",
      "bundleWithPath",
      "initWithURL",
      "initWithPath",
      "ContentsOfURL",
      "ContentsOfFile",
      "NSFileManager",
      "NSFileHandle",
      "NSData",
    ]) {
      assert.equal(source.includes(reader), false, `main.m must not read another bundle (${reader})`);
    }
    assert.ok(source.includes("objectForInfoDictionaryKey:kContainerIdKey"), "the id comes from its own Info.plist");
    assert.ok(source.includes('kContainerIdKey = @"AskContainerBundleIdentifier"'));
    assert.ok(source.includes("[app.bundleIdentifier isEqualToString:_containerId]"), "a running app is matched by id");
  });

  it("is a regular app that allows one instance and asks for no permission", () => {
    const { entries } = parsePlist(fs.readFileSync(path.join(ASK_APP_DIR, "Info.plist"), "utf8"));
    assert.equal(`${entries.AskContainerBundleIdentifier}.ask`, entries.CFBundleIdentifier);
    assert.equal(entries.CFBundleExecutable, "Ask");
    assert.equal(entries.CFBundlePackageType, "APPL");
    assert.equal(entries.LSMultipleInstancesProhibited, true);
    assert.equal(entries.NSPrincipalClass, "NSApplication");
    assert.equal("LSUIElement" in entries, false, "the Ask app keeps its Dock dot");
    assert.equal("LSBackgroundOnly" in entries, false);
    for (const key of Object.keys(entries)) {
      assert.equal(key.endsWith("UsageDescription"), false, `the Ask app asks for no permission: ${key}`);
    }
  });
});

// Families the Ask app must never import. The gate is the exact allowlist;
// this list is what the allowlist itself is checked against.
const FORBIDDEN_PREFIXES = [
  "_AX",
  "_CGWindowList",
  "_CGDisplayCreateImage",
  "_CGDisplayStream",
  "_CGRequest",
  "_CGPreflight",
  "_CGEvent",
  "_AVCapture",
  "_OBJC_CLASS_$_AVCapture",
  "_OBJC_CLASS_$_SC",
  "_OBJC_CLASS_$_NSTask",
  "_OBJC_CLASS_$_NSAppleScript",
  "_OBJC_CLASS_$_NSUserAppleScriptTask",
  "_posix_spawn",
  "_exec",
  "_fork",
  "_vfork",
  "_system",
  "_popen",
  "_dlopen",
  "_dlsym",
  "_NSClassFromString",
  "_NSSelectorFromString",
  "_objc_getClass",
  "_objc_lookUpClass",
];
const REFUSED_EXAMPLES = [
  "_AXIsProcessTrusted",
  "_CGWindowListCreateImage",
  "_CGRequestScreenCaptureAccess",
  "_CGPreflightScreenCaptureAccess",
  "_OBJC_CLASS_$_AVCaptureDevice",
  "_posix_spawn",
  "_execve",
  "_fork",
  "_system",
  "_OBJC_CLASS_$_NSTask",
];

function allowlist() {
  return fs.readFileSync(ALLOWLIST, "utf8").split("\n").filter((line) => line !== "");
}

describe("Ask app symbol allowlist", () => {
  it("is one sorted, unique symbol per line", () => {
    const lines = allowlist();
    assert.ok(lines.length > 0);
    for (const line of lines) assert.equal(line, line.trim(), `stray whitespace: ${JSON.stringify(line)}`);
    assert.deepEqual(lines, [...new Set(lines)].sort(), "sorted (LC_ALL=C) and unique");
  });

  it("names no accessibility, capture, permission, camera or spawn API", () => {
    for (const symbol of allowlist()) {
      for (const prefix of FORBIDDEN_PREFIXES) {
        assert.equal(symbol.startsWith(prefix), false, `${symbol} is a refused family (${prefix})`);
      }
    }
    for (const symbol of REFUSED_EXAMPLES) {
      assert.ok(FORBIDDEN_PREFIXES.some((prefix) => symbol.startsWith(prefix)), symbol);
    }
  });
});

describe("check_ask_app_symbols", { skip: HAS_BASH ? false : "needs bash" }, () => {
  /**
   * Run the gate with a fake nm that prints *symbols*, or fails for *failArch*.
   * Each tool named in *broken* is put on PATH as one that reports an error and
   * exits 2, as grep does when it cannot read the allowlist.
   */
  function gate(symbols, { failArch = "", broken = [], errexit = true } = {}) {
    const bin = fs.mkdtempSync(path.join(os.tmpdir(), "ask-nm-"));
    const listing = path.join(bin, "symbols.txt");
    fs.writeFileSync(listing, symbols.join("\n") + "\n");
    fs.writeFileSync(
      path.join(bin, "nm"),
      '#!/bin/sh\nfor a in "$@"; do [ "$a" = "$FAIL_ARCH" ] && exit 1; done\ncat "$LISTING"\n',
      { mode: 0o755 },
    );
    for (const tool of broken) {
      fs.writeFileSync(path.join(bin, tool), `#!/bin/sh\necho '${tool}: Permission denied' >&2\nexit 2\n`, {
        mode: 0o755,
      });
    }
    // Without errexit and pipefail the caller reads the gate's status itself.
    const call = errexit
      ? 'check_ask_app_symbols /fake/Ask "$ALLOW"'
      : 'set +eo pipefail\ncheck_ask_app_symbols /fake/Ask "$ALLOW"\nexit $?';
    const env = { PATH: `${bin}:${process.env.PATH}`, LISTING: listing, FAIL_ARCH: failArch, ALLOW: ALLOWLIST };
    try {
      return bashWithHelper(call, { env });
    } finally {
      fs.rmSync(bin, { recursive: true, force: true });
    }
  }

  it("passes an executable that imports only allowed symbols", () => {
    const done = gate(allowlist().slice(0, 5));
    assert.equal(done.status, 0, done.stderr);
  });

  for (const symbol of REFUSED_EXAMPLES) {
    it(`refuses an executable that imports ${symbol}`, () => {
      const done = gate([...allowlist(), symbol]);
      assert.notEqual(done.status, 0);
      assert.ok(done.stderr.includes(symbol), done.stderr);
    });
  }

  for (const errexit of [true, false]) {
    const mode = `errexit and pipefail ${errexit ? "on" : "off"}`;
    it(`fails when grep cannot read the allowlist (${mode})`, () => {
      const done = gate(allowlist().slice(0, 5), { broken: ["grep"], errexit });
      assert.notEqual(done.status, 0, "a grep error is not an empty list of unexpected symbols");
      assert.ok(done.stderr.includes("ERROR: cannot check"), done.stderr);
      assert.ok(done.stderr.includes("grep: Permission denied"), "grep's own message is kept");
    });

    it(`fails when the blank-line filter fails (${mode})`, () => {
      const done = gate(allowlist().slice(0, 5), { broken: ["awk"], errexit });
      assert.notEqual(done.status, 0, "no symbol list is not an empty one");
      assert.ok(done.stderr.includes("ERROR: cannot read the arm64 symbols"), done.stderr);
    });

    it(`refuses an executable missing an architecture (${mode})`, () => {
      const done = gate(allowlist(), { failArch: "x86_64", errexit });
      assert.notEqual(done.status, 0);
      assert.ok(done.stderr.includes("x86_64"), done.stderr);
    });
  }

  it("passes when no symbol is left over, which grep reports with exit 1", () => {
    // The gate's pass case is grep -v printing nothing and exiting 1.
    const done = gate(allowlist().slice(0, 5), { errexit: false });
    assert.equal(done.status, 0, done.stderr);
  });
});

describe("the Ask app as clang builds it", { skip: CAN_BUILD ? false : "needs macOS with clang" }, () => {
  // At 12.0, the floor stage_ask_app builds at and allowed-symbols.txt is
  // generated at: ARC's runtime imports follow the minimum macOS.
  it("is a universal app stamped for its channel whose imports pass the gate", () => {
    const out = fs.mkdtempSync(path.join(os.tmpdir(), "ask-app-build-"));
    try {
      const built = bashWithHelper(
        'build_ask_app "$SRC" "$OUT/app" dev.kiro.crew.example "Kiro Crew" 1.2.3 12.0 "$ICON"',
        { env: { SRC: ASK_APP_DIR, OUT: out, ICON: path.join(ROOT, "icon.icns") } },
      );
      assert.equal(built.status, 0, built.stderr);
      const bundle = built.stdout.trim();
      assert.equal(bundle, path.join(out, "app", "Ask Kiro Crew.app"));
      assert.deepEqual(fs.readdirSync(path.join(out, "app")), ["Ask Kiro Crew.app"]);
      const binary = path.join(bundle, "Contents", "MacOS", "Ask");

      const archs = child_process.execFileSync("lipo", ["-archs", binary], { encoding: "utf8" });
      assert.deepEqual(archs.trim().split(" ").sort(), ["arm64", "x86_64"]);
      const plist = path.join(bundle, "Contents", "Info.plist");
      const read = (key) =>
        child_process.execFileSync("plutil", ["-extract", key, "raw", "-o", "-", plist], { encoding: "utf8" }).trim();
      assert.equal(read("CFBundleIdentifier"), "dev.kiro.crew.example.ask");
      assert.equal(read("AskContainerBundleIdentifier"), "dev.kiro.crew.example");
      assert.equal(read("CFBundleName"), "Ask Kiro Crew");
      assert.equal(read("CFBundleDisplayName"), "Ask Kiro Crew");
      assert.equal(read("CFBundleShortVersionString"), "1.2.3");
      assert.equal(read("LSMinimumSystemVersion"), "12.0");
      assert.ok(fs.statSync(path.join(bundle, "Contents", "Resources", "AppIcon.icns")).size > 0);

      const imports = child_process.execFileSync("nm", ["-u", "-arch", "arm64", binary], { encoding: "utf8" });
      assert.ok(imports.includes("_OBJC_CLASS_$_NSWorkspace"), "nm read the executable");
      const checked = bashWithHelper('check_ask_app_symbols "$BIN" "$ALLOW"', {
        env: { BIN: binary, ALLOW: ALLOWLIST },
      });
      assert.equal(checked.status, 0, checked.stderr);
    } finally {
      fs.rmSync(out, { recursive: true, force: true });
    }
  });
});

describe("stage_ask_app", { skip: HAS_BASH ? false : "needs bash" }, () => {
  // build_ask_app and check_ask_app_symbols replaced by recorders, so this
  // runs anywhere: what is staged, under which id, name, icon, version and
  // minimum macOS, and that the gate runs on the staged executable.
  it("builds the app it is given into native/ask-app/build/app.noindex, then checks it", () => {
    const record = fs.mkdtempSync(path.join(os.tmpdir(), "ask-stage-"));
    try {
      const done = bashWithHelper(
        [
          'build_ask_app() { printf "%s\\n" "$@" > "$RECORD/build"; printf "%s\\n" "$2/Ask $4.app"; }',
          'check_ask_app_symbols() { printf "%s\\n" "$@" > "$RECORD/check"; }',
          'stage_ask_app "$ELECTRON" dev.kiro.crew.example "Kiro Crew Nightly" /icons/nightly.icns 1.2.3',
        ].join("\n"),
        { env: { RECORD: record, ELECTRON: ROOT } },
      );
      assert.equal(done.status, 0, done.stderr);
      const lines = (name) => fs.readFileSync(path.join(record, name), "utf8").trimEnd().split("\n");
      const out = path.join(ASK_APP_DIR, "build", "app.noindex");
      assert.deepEqual(lines("build"), [
        ASK_APP_DIR,
        out,
        "dev.kiro.crew.example",
        "Kiro Crew Nightly",
        "1.2.3",
        "12.0",
        "/icons/nightly.icns",
      ], "built and stamped at macOS 12.0, the floor allowed-symbols.txt is generated at");
      const bundle = path.join(out, "Ask Kiro Crew Nightly.app");
      assert.equal(done.stdout.trim(), bundle);
      assert.deepEqual(lines("check"), [path.join(bundle, "Contents", "MacOS", "Ask"), ALLOWLIST]);
    } finally {
      fs.rmSync(record, { recursive: true, force: true });
    }
  });

  it("stages into a folder Spotlight does not index, the one mac.extraFiles copies from", () => {
    // LaunchServices registers an app Spotlight finds, so a staged bundle in
    // an indexed checkout would be a second app with the same Ask id.
    const record = fs.mkdtempSync(path.join(os.tmpdir(), "ask-stage-out-"));
    try {
      const done = bashWithHelper(
        [
          'build_ask_app() { printf "%s\\n" "$2" > "$RECORD/out"; printf "%s\\n" "$2/Ask $4.app"; }',
          'check_ask_app_symbols() { :; }',
          'stage_ask_app "$ELECTRON" dev.kiro.crew.example "Kiro Crew" /icons/icon.icns 1.2.3',
        ].join("\n"),
        { env: { RECORD: record, ELECTRON: ROOT } },
      );
      assert.equal(done.status, 0, done.stderr);
      const out = fs.readFileSync(path.join(record, "out"), "utf8").trimEnd();
      assert.ok(path.basename(out).endsWith(".noindex"), out);
      const copied = PACKAGE.build.mac.extraFiles.filter((entry) => entry.to === "Applications");
      assert.deepEqual(copied.map((entry) => path.join(ROOT, entry.from)), [out]);
    } finally {
      fs.rmSync(record, { recursive: true, force: true });
    }
  });

  it("fails when the build or the gate fails", () => {
    for (const broken of ["build_ask_app", "check_ask_app_symbols"]) {
      const done = bashWithHelper(
        [
          'build_ask_app() { printf "%s\\n" "$2/Ask $4.app"; }',
          'check_ask_app_symbols() { :; }',
          `${broken}() { return 1; }`,
          'if stage_ask_app "$ELECTRON" dev.kiro.crew "Kiro Crew" /icon.icns 1.2.3; then exit 0; else exit 7; fi',
        ].join("\n"),
        { env: { ELECTRON: ROOT } },
      );
      assert.equal(done.status, 7, `${broken}: ${done.stderr}`);
    }
  });
});

describe("the helper run as the beforePack hook runs it", { skip: HAS_BASH ? false : "needs bash" }, () => {
  // `bash desktop-ask-app.sh ARGS...`, the hook's own call (the stager tests
  // below pin it). build_ask_app runs inside `bundle="$(...)" || return 1`, so
  // errexit is off there and each command must fail the build itself. clang,
  // plutil and nm are fakes that succeed, so only the broken tool can fail it.
  const REAL_CP = child_process.spawnSync("sh", ["-c", "command -v cp"], { encoding: "utf8" }).stdout.trim();

  function stageWith(broken) {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ask-hook-run-"));
    try {
      const project = path.join(dir, "electron");
      const src = path.join(project, "native", "ask-app");
      fs.mkdirSync(src, { recursive: true });
      for (const name of ["Info.plist", "allowed-symbols.txt"]) {
        fs.copyFileSync(path.join(ASK_APP_DIR, name), path.join(src, name));
      }
      fs.writeFileSync(path.join(src, "main.m"), "");
      const icon = path.join(dir, "icon.icns");
      fs.writeFileSync(icon, "icon");
      const bin = path.join(dir, "bin");
      fs.mkdirSync(bin);
      const tools = {
        clang: 'while [ $# -gt 0 ]; do if [ "$1" = -o ]; then : > "$2"; exit 0; fi; shift; done; exit 1',
        plutil: "exit 0",
        nm: 'cat "$ALLOW"',
        ...broken,
      };
      for (const [tool, body] of Object.entries(tools)) {
        fs.writeFileSync(path.join(bin, tool), `#!/bin/sh\n${body}\n`, { mode: 0o755 });
      }
      return child_process.spawnSync(
        "bash",
        [HELPER, project, "dev.kiro.crew.example", "Kiro Crew", icon, "1.2.3"],
        {
          encoding: "utf8",
          env: { ...process.env, PATH: `${bin}:${process.env.PATH}`, ALLOW: ALLOWLIST, REAL_CP },
          timeout: 60_000,
        },
      );
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }

  it("stages with every tool working, printing the bundle path", () => {
    const done = stageWith({});
    assert.equal(done.status, 0, done.stderr);
    assert.equal(path.basename(done.stdout.trim()), "Ask Kiro Crew.app");
  });

  it("fails and prints no bundle path when rm cannot empty the staging folder", () => {
    const done = stageWith({ rm: "echo 'rm: Operation not permitted' >&2; exit 1" });
    assert.notEqual(done.status, 0, "a folder that may hold another channel's bundle is not staged into");
    assert.equal(done.stdout, "");
    assert.ok(done.stderr.includes("rm: Operation not permitted"), done.stderr);
  });

  for (const target of ["Info.plist", "AppIcon.icns"]) {
    it(`fails and prints no bundle path when cp cannot copy ${target}`, () => {
      // Every other copy goes through to the real cp.
      const done = stageWith({
        cp: `for last; do :; done\ncase "$last" in *${target}) echo "cp: $last: No space left on device" >&2; exit 1;; esac\nexec "$REAL_CP" "$@"`,
      });
      assert.notEqual(done.status, 0, `a bundle without its ${target} is not staged`);
      assert.equal(done.stdout, "");
      assert.ok(done.stderr.includes("No space left on device"), done.stderr);
    });
  }
});

describe("every macOS electron-builder run stages the Ask app", () => {
  const script = fs.readFileSync(BUILD_DESKTOP, "utf8");

  it("through package.json's beforePack hook, scripts/ask-app-stage.js", () => {
    // electron-builder runs beforePack at the start of each pack, before
    // mac.extraFiles copies native/ask-app/build/app.noindex.
    assert.equal(PACKAGE.build.beforePack, "scripts/ask-app-stage.js");
    const hook = require(path.join(ROOT, PACKAGE.build.beforePack));
    assert.equal(typeof hook.default, "function");
    assert.equal(hook.beforePack, undefined, "electron-builder takes a named beforePack export over default");
  });

  it("and build-desktop.sh does not stage it a second time", () => {
    assert.equal(script.includes("stage_ask_app"), false, "the hook is the one place that stages");
    assert.equal(script.includes("desktop-ask-app.sh"), false);
  });
});

describe("electron-builder packs and signs the Ask app", () => {
  it("copies the staged bundle into Contents/Applications", () => {
    assert.ok(
      PACKAGE.build.mac.extraFiles.some(
        (entry) => entry.from === "native/ask-app/build/app.noindex" && entry.to === "Applications",
      ),
      "mac.extraFiles copies native/ask-app/build/app.noindex to Contents/Applications",
    );
  });

  it("signs through scripts/mac-sign.js", () => {
    assert.equal(PACKAGE.build.mac.sign, "./scripts/mac-sign.js");
    assert.ok(fs.existsSync(path.join(ROOT, "scripts", "mac-sign.js")));
  });
});

// A universal build's merge (@electron/universal) refuses a Mach-O that is the
// same in both packs unless mac.x64ArchFiles covers it. Each pack copies one
// staged Ask app, so its executable is the same file in both.
describe("mac.x64ArchFiles and the Ask app's executable", () => {
  const UNIVERSAL = path.dirname(require.resolve("@electron/universal/package.json"));
  const GLOB = PACKAGE.build.mac.x64ArchFiles;
  // Called as makeUniversalApp calls it on each Mach-O (dist/cjs/index.js).
  const { minimatch } = require(require.resolve("minimatch", { paths: [UNIVERSAL] }));
  const covered = (relativePath, glob = GLOB) => minimatch(relativePath, glob, { matchBase: true });

  it("covers the Ask app's executable under any display name", () => {
    for (const name of ["Ask Kiro Crew", "Ask Kiro Crew Nightly", "Ask Kiro Crew LTS"]) {
      const exe = `Contents/Applications/${name}.app/Contents/MacOS/Ask`;
      assert.ok(covered(exe), `${exe} is not covered by ${GLOB}`);
    }
  });

  it("covers no Mach-O of the outer app and no other file of the Ask app", () => {
    const frameworks = "Contents/Frameworks";
    for (const file of [
      "Contents/MacOS/Kiro Crew",
      `${frameworks}/Electron Framework.framework/Versions/A/Electron Framework`,
      `${frameworks}/Electron Framework.framework/Versions/A/Libraries/libffmpeg.dylib`,
      `${frameworks}/Electron Framework.framework/Versions/A/Helpers/chrome_crashpad_handler`,
      `${frameworks}/Kiro Crew Helper.app/Contents/MacOS/Kiro Crew Helper`,
      `${frameworks}/Kiro Crew Helper (GPU).app/Contents/MacOS/Kiro Crew Helper (GPU)`,
      `${frameworks}/Kiro Crew Helper (Plugin).app/Contents/MacOS/Kiro Crew Helper (Plugin)`,
      `${frameworks}/Kiro Crew Helper (Renderer).app/Contents/MacOS/Kiro Crew Helper (Renderer)`,
      `${frameworks}/Squirrel.framework/Versions/A/Squirrel`,
      `${frameworks}/Squirrel.framework/Versions/A/Resources/ShipIt`,
      `${frameworks}/Mantle.framework/Versions/A/Mantle`,
      `${frameworks}/ReactiveObjC.framework/Versions/A/ReactiveObjC`,
      "Contents/Resources/app.asar.unpacked/node_modules/example/build/Release/example.node",
      "Contents/Applications/Ask Kiro Crew.app/Contents/Info.plist",
      "Contents/Applications/Ask Kiro Crew.app/Contents/Resources/AppIcon.icns",
    ]) {
      assert.equal(covered(file), false, `${file} is covered by ${GLOB}`);
    }
  });

  const CAN_MERGE = process.platform === "darwin" && ["clang", "lipo", "file"].every(commandExists);
  it("lets @electron/universal merge two packs that hold the same thin Ask executable", {
    skip: CAN_MERGE ? false : "needs macOS with clang, lipo and file",
  }, async () => {
    const { makeUniversalApp } = require(UNIVERSAL);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ask-universal-"));
    try {
      const source = path.join(dir, "main.c");
      fs.writeFileSync(source, "int main(void) { return 0; }\n");
      const compile = (arch, out) => child_process.execFileSync("clang", ["-arch", arch, "-o", out, source]);
      const plist = (id) =>
        '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>' +
        `<key>CFBundleIdentifier</key><string>${id}</string></dict></plist>\n`;
      const ask = path.join(dir, "Ask");
      compile("arm64", ask);
      /** A pack whose own executable is thin *arch* and whose Ask app holds the one Ask file. */
      const pack = (arch) => {
        const contents = path.join(dir, arch, "Fixture.app", "Contents");
        const nested = path.join(contents, "Applications", "Ask X.app", "Contents");
        for (const sub of ["MacOS", path.join("Resources", "app"), path.join(nested, "MacOS")]) {
          fs.mkdirSync(path.resolve(contents, sub), { recursive: true });
        }
        compile(arch, path.join(contents, "MacOS", "Fixture"));
        fs.writeFileSync(path.join(contents, "Info.plist"), plist("dev.kiro.crew.example"));
        fs.writeFileSync(path.join(contents, "Resources", "app", "package.json"), '{"name":"fixture"}\n');
        fs.writeFileSync(path.join(nested, "Info.plist"), plist("dev.kiro.crew.example.ask"));
        fs.copyFileSync(ask, path.join(nested, "MacOS", "Ask"));
        return path.dirname(contents);
      };
      const x64AppPath = pack("x86_64");
      const arm64AppPath = pack("arm64");
      const merge = (x64ArchFiles, out) =>
        makeUniversalApp({ x64AppPath, arm64AppPath, outAppPath: path.join(dir, out, "Fixture.app"), x64ArchFiles });

      await assert.rejects(merge("{**/backend-dist/**,**/backend-dist/**/.*/**}", "backend-only"), (err) =>
        err.message.includes("Contents/Applications/Ask X.app/Contents/MacOS/Ask")
        && err.message.includes("not covered by the x64ArchFiles rule"),
      );
      await merge(GLOB, "merged");
      const merged = path.join(dir, "merged", "Fixture.app", "Contents");
      const archs = child_process.execFileSync("lipo", ["-archs", path.join(merged, "MacOS", "Fixture")], {
        encoding: "utf8",
      });
      assert.deepEqual(archs.trim().split(" ").sort(), ["arm64", "x86_64"]);
      assert.ok(fs.readFileSync(path.join(merged, "Applications", "Ask X.app", "Contents", "MacOS", "Ask")).equals(
        fs.readFileSync(ask),
      ));
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });
});

// TWO signing lanes read TWO files (electron-builder locally, the signing
// service for release); both sign the Ask app with no entitlement at all.
const ASK_ENTITLEMENT_LANES = {
  "electron-builder (build/entitlements.ask-app.plist)": path.join(ROOT, "build", "entitlements.ask-app.plist"),
  "signing service (packaging/signing/AskApp.entitlements)": path.join(
    REPO_ROOT, "packaging", "signing", "AskApp.entitlements",
  ),
};

describe("Ask app entitlements (both signing lanes)", () => {
  for (const [lane, file] of Object.entries(ASK_ENTITLEMENT_LANES)) {
    it(`grants nothing in the ${lane} lane`, () => {
      const { body, entries } = parsePlist(fs.readFileSync(file, "utf8"));
      assert.ok(body.includes("<dict>"), `${file} must be a plist dict`);
      assert.equal(body.includes("<key>"), false, `${file} must hold no key`);
      assert.deepEqual(entries, {});
    });
  }
});

describe("scripts/mac-sign.js", () => {
  const macSign = require("../scripts/mac-sign.js");
  const APP = "/tmp/out/mac-universal/Kiro Crew.app";
  const base = (filePath) => ({
    entitlements: "/repo/build/entitlements.mac.plist",
    hardenedRuntime: true,
    timestamp: undefined,
    additionalArguments: [filePath === APP ? "main" : "inherit"],
  });
  const opts = { app: APP, identity: "ABC123", platform: "darwin", optionsForFile: base };

  it("is the module electron-builder resolves", () => {
    assert.equal(typeof macSign, "function");
    assert.equal(macSign.default, macSign);
    assert.equal(macSign.ASK_APP_ENTITLEMENTS, path.join(ROOT, "build", "entitlements.ask-app.plist"));
    assert.equal(typeof macSign.osxSign().signAsync, "function");
  });

  it("signs the nested app and everything in it with the Ask app entitlements", () => {
    const wrapped = macSign.withAskAppEntitlements(opts);
    for (const rel of ["Ask Kiro Crew.app", "Ask Kiro Crew.app/Contents/MacOS/Ask"]) {
      const file = path.join(APP, "Contents", "Applications", rel);
      assert.deepEqual(wrapped.optionsForFile(file), { ...base(file), entitlements: macSign.ASK_APP_ENTITLEMENTS });
    }
  });

  it("keeps electron-builder's options for every other path", () => {
    const wrapped = macSign.withAskAppEntitlements(opts);
    for (const file of [
      APP,
      path.join(APP, "Contents", "Frameworks", "Kiro Crew Helper.app"),
      path.join(APP, "Contents", "MacOS", "Kiro Crew"),
      path.join(APP, "Contents", "ApplicationsExtra", "Other.app"),
    ]) {
      assert.deepEqual(wrapped.optionsForFile(file), base(file), file);
    }
    assert.equal(wrapped.app, APP);
    assert.equal(wrapped.identity, "ABC123");
  });

  it("signs once through osx-sign with the wrapped options, then verifies the nested apps", async () => {
    const calls = [];
    const verified = [];
    await macSign.signWith(
      async (options) => calls.push(options),
      opts,
      async () => {},
      async (app) => verified.push([app, calls.length]),
    );
    assert.equal(calls.length, 1);
    const nested = path.join(APP, "Contents", "Applications", "Ask Kiro Crew.app");
    assert.equal(calls[0].optionsForFile(nested).entitlements, macSign.ASK_APP_ENTITLEMENTS);
    assert.deepEqual(verified, [[APP, 1]], "verified once, after the sign");
  });

  it("verifies by default: signWith's fourth argument is verifyNestedApps", () => {
    const source = fs.readFileSync(path.join(ROOT, "scripts", "mac-sign.js"), "utf8");
    assert.ok(source.includes("async function signWith(signAsync, opts, wait = sleep, verify = verifyNestedApps)"));
    assert.ok(source.includes("return signWith(osxSign().signAsync, opts);"), "sign() keeps the default");
  });

  it("fails the build on a nested app that does not verify, without signing again", async () => {
    let attempts = 0;
    await assert.rejects(
      macSign.signWith(
        async () => {
          attempts += 1;
        },
        opts,
        async () => {},
        async () => {
          throw new Error("nested app is not signed");
        },
      ),
      { message: "nested app is not signed" },
    );
    assert.equal(attempts, 1);
  });

  it("retries a failed sign as electron-builder does, then gives up", async () => {
    const waits = [];
    let attempts = 0;
    let verified = 0;
    await assert.rejects(
      macSign.signWith(
        async () => {
          attempts += 1;
          throw new Error(`codesign failed ${attempts}`);
        },
        opts,
        async (ms) => waits.push(ms),
        async () => {
          verified += 1;
        },
      ),
      { message: "codesign failed 4" },
    );
    assert.equal(attempts, 4);
    assert.deepEqual(waits, [5000, 10000, 15000]);
    assert.equal(verified, 0, "nothing to verify after a failed sign");
  });
});

describe("verifyNestedApps", () => {
  const macSign = require("../scripts/mac-sign.js");
  const APP = "/signed/Kiro Crew.app";
  const NESTED = path.join(APP, "Contents", "Applications");
  const ASK = path.join(NESTED, "Ask Kiro Crew.app");
  const EMPTY_XML = '<?xml version="1.0"?><plist version="1.0"><dict/></plist>';

  /** A fake exec: each answer is `{ stdout }` or `{ fail }`, keyed by the command line. */
  function fake(answers = {}) {
    const calls = [];
    const exec = async (file, args, input = "") => {
      const line = [file, ...args].join(" ");
      calls.push(input ? `${line} < ${input}` : line);
      const answer = answers[line] ?? { stdout: "" };
      if (answer.fail) throw new Error(answer.fail);
      return answer.stdout;
    };
    return { calls, exec };
  }
  const readdir = (names) => (dir) => {
    assert.equal(dir, NESTED);
    return names;
  };

  it("verifies each nested app strictly and reads its entitlements", async () => {
    const { calls, exec } = fake({
      [`codesign -d --entitlements - --xml ${ASK}`]: { stdout: EMPTY_XML },
      "plutil -convert json -o - -": { stdout: "{}" },
    });
    const apps = await macSign.verifyNestedApps(APP, {
      exec,
      readdir: readdir(["Other.app", "notes.txt", "Ask Kiro Crew.app"]),
    });
    const other = path.join(NESTED, "Other.app");
    assert.deepEqual(apps, [ASK, other]);
    assert.deepEqual(calls, [
      `codesign --verify --strict -vv ${ASK}`,
      `codesign -d --entitlements - --xml ${ASK}`,
      `plutil -convert json -o - - < ${EMPTY_XML}`,
      `codesign --verify --strict -vv ${other}`,
      `codesign -d --entitlements - --xml ${other}`,
    ]);
  });

  it("checks nothing in an app without Contents/Applications", async () => {
    const { calls, exec } = fake();
    const missing = () => {
      throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
    };
    assert.deepEqual(await macSign.verifyNestedApps(APP, { exec, readdir: missing }), []);
    assert.deepEqual(calls, []);
  });

  it("fails on a folder it cannot list", async () => {
    const denied = () => {
      throw Object.assign(new Error("EACCES"), { code: "EACCES" });
    };
    await assert.rejects(macSign.verifyNestedApps(APP, { exec: fake().exec, readdir: denied }), { message: "EACCES" });
  });

  it("fails on a nested app that is not signed", async () => {
    const { exec } = fake({ [`codesign --verify --strict -vv ${ASK}`]: { fail: "code object is not signed at all" } });
    await assert.rejects(macSign.verifyNestedApps(APP, { exec, readdir: readdir(["Ask Kiro Crew.app"]) }), {
      message: "code object is not signed at all",
    });
  });

  it("fails on a nested app that carries entitlements", async () => {
    const { exec } = fake({
      [`codesign -d --entitlements - --xml ${ASK}`]: { stdout: "<plist><dict><key>jit</key><true/></dict></plist>" },
      "plutil -convert json -o - -": { stdout: '{"com.apple.security.cs.allow-jit":true}' },
    });
    await assert.rejects(macSign.verifyNestedApps(APP, { exec, readdir: readdir(["Ask Kiro Crew.app"]) }), (err) =>
      err.message.includes("carries entitlements") && err.message.includes("allow-jit"),
    );
  });

  it("fails on entitlements it cannot parse", async () => {
    const { exec } = fake({
      [`codesign -d --entitlements - --xml ${ASK}`]: { stdout: "[Dict]" },
      "plutil -convert json -o - -": { fail: "plutil: Property List error" },
    });
    await assert.rejects(macSign.verifyNestedApps(APP, { exec, readdir: readdir(["Ask Kiro Crew.app"]) }), {
      message: "plutil: Property List error",
    });
  });

  const CAN_SIGN = process.platform === "darwin" && ["codesign", "plutil"].every(commandExists);
  it("answers as the real codesign does: empty entitlements pass, others and no signature fail", {
    skip: CAN_SIGN ? false : "needs macOS codesign",
  }, async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ask-verify-"));
    try {
      const app = path.join(dir, "Kiro Crew.app");
      const ask = path.join(app, "Contents", "Applications", "Ask Kiro Crew.app");
      fs.mkdirSync(path.join(ask, "Contents", "MacOS"), { recursive: true });
      const exe = path.join(ask, "Contents", "MacOS", "Ask");
      fs.copyFileSync("/usr/bin/true", exe);
      fs.writeFileSync(
        path.join(ask, "Contents", "Info.plist"),
        '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>' +
          "<key>CFBundleIdentifier</key><string>dev.kiro.crew.example.ask</string>" +
          "<key>CFBundleExecutable</key><string>Ask</string></dict></plist>\n",
      );
      const jit = path.join(dir, "jit.plist");
      fs.writeFileSync(
        jit,
        '<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0"><dict>' +
          "<key>com.apple.security.cs.allow-jit</key><true/></dict></plist>\n",
      );
      const codesign = (...args) => child_process.execFileSync("codesign", args, { stdio: "pipe" });

      codesign("--remove-signature", exe);
      await assert.rejects(macSign.verifyNestedApps(app), (err) => err.message.includes("not signed"));
      codesign("--force", "-s", "-", "--entitlements", jit, ask);
      await assert.rejects(macSign.verifyNestedApps(app), (err) => err.message.includes("allow-jit"));
      codesign("--force", "-s", "-", "--entitlements", macSign.ASK_APP_ENTITLEMENTS, ask);
      assert.deepEqual(await macSign.verifyNestedApps(app), [ask]);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("runs a command with its input and reports a failure with its stderr", async () => {
    assert.equal(await macSign.run(process.execPath, ["-e", "process.stdin.pipe(process.stdout)"], "{}"), "{}");
    await assert.rejects(
      macSign.run(process.execPath, ["-e", "process.stderr.write('bad sign'); process.exit(3)"]),
      (err) => err.message.includes("bad sign"),
    );
  });
});

describe("scripts/ask-app-stage.js", () => {
  const stage = () => require("../scripts/ask-app-stage.js");
  const PROJECT = "/work/website/electron";

  /** A beforePack context as electron-builder builds it for *platform* and *appOutDir*. */
  function context({ platform = "darwin", appOutDir = "/work/dist/mac-universal", id = "dev.kiro.crew.askproof" } = {}) {
    return {
      appOutDir,
      electronPlatformName: platform,
      packager: {
        projectDir: PROJECT,
        appInfo: { id, version: "1.2.3-rc.4" },
        // The merged mac config: build-desktop.sh's -c.mac.* overrides land here.
        platformSpecificBuildOptions: {
          icon: "icon-nightly.icns",
          extendInfo: { CFBundleDisplayName: "Kiro Crew Nightly", NSMicrophoneUsageDescription: "x" },
        },
      },
    };
  }

  /** A runner that keeps the arguments bash is given for each stage. */
  function recorder() {
    const calls = [];
    return { calls, run: async (args) => calls.push(args) };
  }

  const STAGED = [
    PROJECT,
    "dev.kiro.crew.askproof",
    "Kiro Crew Nightly",
    path.join(PROJECT, "icon-nightly.icns"),
    "1.2.3-rc.4",
  ];

  it("stages with the id, name, icon and version this pack gives the app", async () => {
    // bash runs the helper as a script, whose last lines call stage_ask_app.
    const { calls, run } = recorder();
    await stage().askAppStager(run)(context());
    assert.deepEqual(calls, [[HELPER, ...STAGED]]);
    assert.notEqual(PACKAGE.build.appId, "dev.kiro.crew.askproof", "the id is electron-builder's, not package.json's");
  });

  it("stages once for both packs of a universal build", async () => {
    const { calls, run } = recorder();
    const hook = stage().askAppStager(run);
    await hook(context({ appOutDir: "/work/dist/mac-universal-x64-temp" }));
    await hook(context({ appOutDir: "/work/dist/mac-universal-arm64-temp" }));
    assert.equal(calls.length, 1, "the two temp packs must copy one bundle");
  });

  it("stages again when the inputs change, and again when they change back", async () => {
    const { calls, run } = recorder();
    const hook = stage().askAppStager(run);
    await hook(context());
    await hook(context({ id: "dev.kiro.crew.other" }));
    await hook(context());
    assert.deepEqual(
      calls.map((call) => call[2]),
      ["dev.kiro.crew.askproof", "dev.kiro.crew.other", "dev.kiro.crew.askproof"],
      "native/ask-app/build/app.noindex holds the last bundle staged, so only that one is reused",
    );
  });

  it("does nothing for any other platform", async () => {
    const { calls, run } = recorder();
    const hook = stage().askAppStager(run);
    for (const platform of ["win32", "linux", "mas"]) await hook(context({ platform }));
    assert.deepEqual(calls, []);
  });

  it("fails the build when staging fails", async () => {
    const hook = stage().askAppStager(async () => {
      throw new Error("clang: error");
    });
    await assert.rejects(hook(context()), { message: "clang: error" });
    await assert.rejects(hook(context()), { message: "clang: error" }, "a retry in the same process fails too");
  });

  it("refuses a pack with no id, name, icon or version", async () => {
    const { calls, run } = recorder();
    const hook = stage().askAppStager(run);
    const broken = [
      (c) => (c.packager.appInfo.id = ""),
      (c) => delete c.packager.platformSpecificBuildOptions.extendInfo,
      (c) => delete c.packager.platformSpecificBuildOptions.icon,
      (c) => (c.packager.appInfo.version = undefined),
    ];
    for (const breakIt of broken) {
      const c = context();
      breakIt(c);
      await assert.rejects(hook(c), /the Ask app needs/);
    }
    assert.deepEqual(calls, []);
  });

  it("runs the stage in bash and reports its exit", async () => {
    // $0 of `bash -c` is the shell's own name: the command is the literal bash.
    await stage().runStage(["-c", '[ "$0" = bash ]']);
    await assert.rejects(stage().runStage(["-c", "exit 3"]), /exit 3/);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "ask-run-stage-"));
    try {
      await assert.rejects(stage().runStage([path.join(dir, "missing.sh")]), /exit 127/);
    } finally {
      fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it("stages a real bundle through the helper", { skip: CAN_BUILD ? false : "needs macOS with clang" }, async () => {
    // A copy of the project with the Ask app's source and an icon, so the
    // hook writes nowhere in the real tree.
    const project = fs.mkdtempSync(path.join(os.tmpdir(), "ask-stage-project-"));
    try {
      const src = path.join(project, "native", "ask-app");
      fs.mkdirSync(src, { recursive: true });
      for (const name of ["main.m", "handoff.h", "Info.plist", "allowed-symbols.txt"]) {
        fs.copyFileSync(path.join(ASK_APP_DIR, name), path.join(src, name));
      }
      fs.copyFileSync(path.join(ROOT, "icon.icns"), path.join(project, "icon-nightly.icns"));
      const c = context();
      c.packager.projectDir = project;
      await stage().default(c);

      const app = path.join(src, "build", "app.noindex");
      assert.deepEqual(fs.readdirSync(app), ["Ask Kiro Crew Nightly.app"]);
      const plist = path.join(app, "Ask Kiro Crew Nightly.app", "Contents", "Info.plist");
      const read = (key) =>
        child_process.execFileSync("plutil", ["-extract", key, "raw", "-o", "-", plist], { encoding: "utf8" }).trim();
      assert.equal(read("CFBundleIdentifier"), "dev.kiro.crew.askproof.ask");
      assert.equal(read("AskContainerBundleIdentifier"), "dev.kiro.crew.askproof");
      assert.equal(read("CFBundleDisplayName"), "Ask Kiro Crew Nightly");
      assert.equal(read("CFBundleShortVersionString"), "1.2.3-rc.4");
      assert.equal(read("LSMinimumSystemVersion"), "12.0");
    } finally {
      fs.rmSync(project, { recursive: true, force: true });
    }
  });
});
