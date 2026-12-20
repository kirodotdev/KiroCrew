const { describe, it } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { findConfiguredDashboardPort } = require("../data-home");

function withTempHome(run) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kirocrew-desktop-home-"));
  try {
    return run(home);
  } finally {
    fs.rmSync(home, { recursive: true, force: true });
  }
}

function writePort(dir, port) {
  const file = path.join(dir, "config.json");
  fs.writeFileSync(file, JSON.stringify({ dashboard: { url: `localhost:${port}` } }));
  return file;
}

describe("findConfiguredDashboardPort", () => {
  it("uses the first readable candidate, falling through when it disappears", () => {
    withTempHome((home) => {
      const first = path.join(home, "first");
      const second = path.join(home, "second");
      fs.mkdirSync(first);
      fs.mkdirSync(second, { recursive: true });
      fs.writeFileSync(
        path.join(first, "config.json"),
        JSON.stringify({ dashboard: { url: "localhost:6777" } }),
      );
      fs.writeFileSync(
        path.join(second, "config.json"),
        JSON.stringify({ dashboard: { url: "http://localhost:6888" } }),
      );
      const candidates = [first, second];

      assert.equal(findConfiguredDashboardPort(fs, path, candidates), 6777);

      fs.rmSync(first, { recursive: true });
      assert.equal(findConfiguredDashboardPort(fs, path, candidates), 6888);
    });
  });

  it("uses the legacy config under an empty mask without needing a backend", () => {
    withTempHome((home) => {
      fs.mkdirSync(path.join(home, "memory-generation"));
      writePort(home, 6777);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => null), 6777);
    });
  });

  it("never reads pending config, even when it is the only generation", () => {
    withTempHome((home) => {
      const pending = path.join(home, "memory-generation", "pending");
      fs.mkdirSync(pending, { recursive: true });
      const staged = writePort(pending, 6999);
      const legacy = writePort(home, 6777);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => legacy), 6777);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => staged), null);
    });
  });

  it("reads the selected active base, never the retired port on failure", () => {
    withTempHome((home) => {
      const active = path.join(home, "memory-generation", "active");
      fs.mkdirSync(active, { recursive: true });
      const legacy = writePort(home, 6777);
      const selected = writePort(active, 6888);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => selected), 6888);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => null), null);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => legacy), null);
      fs.unlinkSync(selected);
      assert.equal(findConfiguredDashboardPort(fs, path, [home], () => selected), null);
    });
  });

  it("accepts the bundled backend's active name but not the old or staged name",
    { skip: process.platform === "win32" }, () => {
      withTempHome((home) => {
        const resources = path.join(home, "resources");
        const name = ["x64", "arm64"].includes(process.arch) ? `kirocrew-backend-${process.arch}` : "kirocrew-backend";
        const bin = path.join(resources, "backend-dist", name, "bin");
        fs.mkdirSync(bin, { recursive: true });
        fs.writeFileSync(path.join(bin, "kirocrew"), "#!/bin/sh\nexit 1\n", { mode: 0o700 });
        const active = path.join(home, "memory-generation", "active");
        fs.mkdirSync(active, { recursive: true });
        writePort(active, 6888);
        writePort(home, 6777);
        const original = process.resourcesPath;
        try {
          process.resourcesPath = resources;
          for (const [name, expected] of [
            ["memory-generation/active/config.json", 6888],
            ["memory-generation/config.json", null],
            ["memory-generation/pending/config.json", null],
            ["config.json", null],
          ]) {
            fs.writeFileSync(path.join(bin, "python3.12"), `#!/bin/sh\necho '${name}'\n`, { mode: 0o700 });
            assert.equal(findConfiguredDashboardPort(fs, path, [home]), expected);
          }
        } finally {
          if (original === undefined) delete process.resourcesPath;
          else process.resourcesPath = original;
        }
      });
    });

  for (const link of ["memory-generation", "memory-generation/active", "memory-generation/pending",
    "memory-generation/active/config.json"]) {
    it(`refuses a redirected ${link}`, { skip: process.platform === "win32" }, () => {
      withTempHome((home) => {
        const target = path.join(home, "other");
        fs.mkdirSync(target);
        const targetConfig = writePort(target, 6888);
        const dest = path.join(home, link);
        fs.mkdirSync(path.dirname(dest), { recursive: true });
        fs.symlinkSync(link.endsWith(".json") ? targetConfig : target, dest);
        writePort(home, 6777);
        const selected = link.endsWith("pending") ? path.join(home, "config.json") :
          path.join(home, "memory-generation", "active", "config.json");
        assert.equal(findConfiguredDashboardPort(fs, path, [home], () => selected), null);
      });
    });
  }

  it("skips malformed and out-of-range configured ports", () => {
    withTempHome((home) => {
      const first = path.join(home, "first");
      const second = path.join(home, "second");
      fs.mkdirSync(first);
      fs.mkdirSync(second);
      fs.writeFileSync(path.join(first, "config.json"), "{broken");
      fs.writeFileSync(
        path.join(second, "config.json"),
        JSON.stringify({ dashboard: { url: "http://localhost:70000" } }),
      );

      assert.equal(findConfiguredDashboardPort(fs, path, [first, second]), null);
    });
  });
});
