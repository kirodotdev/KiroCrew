/**
 * The desktop shell's app couplings: the generic window host names no app, and
 * the app-specific main-process code that predates it can only shrink.
 *
 * A built-in app leaves this repository only once nothing in the shell reaches
 * it. The window host (app-window-host*.js, app-window-preload.js) is the seam
 * such an app moves onto, so it must stay app-agnostic: it never names a
 * built-in and never requires app-owned shell code. The rows below are the
 * main-process app code that still ships; a PR that moves an app onto the seam
 * deletes its rows, and no PR adds one. Until then each of those directories
 * stands down for its app whenever the app's record is one the host serves.
 */

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const SHELL = path.join(__dirname, "..");
const APPS = path.join(SHELL, "..", "..", "src", "kiro_crew", "apps");
const BUILTINS = path.join(APPS, "builtins");
const ADOPTION_PINS = path.join(APPS, "adoption-pins.json");
const HOST_FILES = [
  "app-local-files.js",
  "app-window-gateways.js",
  "app-window-host.js",
  "app-window-host-rules.js",
  "app-window-placement.js",
  "app-window-preload.js",
  "app-window-prefs.js",
  "app-window-span.js",
  "dashboard-session.js",
  "shell-shortcut-reservations.js",
];

/** App-owned directories under website/electron/. Shrink only. */
const APP_SHELL_DIRS = ["crew-companion", "mochi"];

/** main.js's requires of app-owned shell code. Shrink only. */
const APP_SHELL_REQUIRES = ["./crew-companion/index", "./mochi-session-token", "./mochi/index"];

/**
 * Every built-in app name: the packages the wheel still ships, and every app its
 * adoption pins name. A built-in whose package has left core keeps its pin row,
 * and its shell code can still ship, so the gate must keep reading its name.
 */
function builtinNames() {
  const packages = fs
    .readdirSync(BUILTINS, { withFileTypes: true })
    .filter((d) => d.isDirectory() && !d.name.startsWith("_"))
    .map((d) => d.name);
  const pinned = JSON.parse(fs.readFileSync(ADOPTION_PINS, "utf-8")).pins.map((row) => row.name);
  return [...packages, ...pinned].flatMap((name) => [name, name.replace(/_/g, "-")]);
}

test("the builtin list this gate reads is not empty", () => {
  const names = builtinNames();
  assert.ok(names.includes("mochi") && names.includes("crew-companion"), names.join(","));
});

test("the window host names no built-in app", () => {
  const names = [...new Set(builtinNames())];
  const hits = [];
  for (const file of HOST_FILES) {
    const src = fs.readFileSync(path.join(SHELL, file), "utf-8");
    for (const name of names) {
      if (new RegExp(`(^|[^A-Za-z0-9_])${name}([^A-Za-z0-9_]|$)`).test(src)) hits.push(`${file}: ${name}`);
    }
  }
  assert.deepStrictEqual(hits, []);
});

test("the window host requires no app-owned shell code", () => {
  const hits = [];
  for (const file of HOST_FILES) {
    const src = fs.readFileSync(path.join(SHELL, file), "utf-8");
    for (const m of src.matchAll(/require\(\s*"([^"]+)"\s*\)/g)) {
      if (APP_SHELL_REQUIRES.includes(m[1]) || APP_SHELL_DIRS.some((d) => m[1].startsWith(`./${d}/`))) {
        hits.push(`${file}: ${m[1]}`);
      }
    }
  }
  assert.deepStrictEqual(hits, []);
});

test("no app-owned shell directory is added", () => {
  const names = new Set(builtinNames());
  const dirs = fs
    .readdirSync(SHELL, { withFileTypes: true })
    .filter((d) => d.isDirectory() && names.has(d.name))
    .map((d) => d.name)
    .sort();
  assert.deepStrictEqual(dirs, APP_SHELL_DIRS);
});

test("main.js requires no app-owned shell code beyond the rows above", () => {
  const src = fs.readFileSync(path.join(SHELL, "main.js"), "utf-8");
  const names = [...new Set(builtinNames())];
  const appRequires = [...src.matchAll(/require\(\s*"(\.[^"]+)"\s*\)/g)]
    .map((m) => m[1])
    .filter((req) => names.some((name) => req.includes(name)))
    .sort();
  assert.deepStrictEqual(appRequires, APP_SHELL_REQUIRES);
});

test("every app-owned shell directory stands down for a record the window host serves", () => {
  // Built-in shell code reading its row by name alone would draw its app beside
  // the host's windows once the record declares a `desktop` block.
  const missing = APP_SHELL_DIRS.filter((dir) => {
    const files = fs.readdirSync(path.join(SHELL, dir)).filter((f) => f.endsWith(".js"));
    return !files.some((f) => {
      const src = fs.readFileSync(path.join(SHELL, dir, f), "utf-8");
      return /require\(\s*"\.\.\/app-window-host-rules"\s*\)/.test(src) && /hostOwnsAppWindows\(/.test(src);
    });
  });
  assert.deepStrictEqual(missing, []);
});
