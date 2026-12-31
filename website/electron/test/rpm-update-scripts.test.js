"use strict";
// What an rpm install, update, downgrade and uninstall leave of the command and the AppArmor
// profile. electron-builder's own target makes the scripts, the build's afterPack hook adds
// to them, and the tests run them in rpm's order against a folder that stands in for "/".

const { describe, it, before, after } = require("node:test");
const assert = require("node:assert/strict");
const child_process = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const electronPkg = require("../package.json");
const afterPack = require(path.join("..", electronPkg.build.afterPack)).default;
const FpmTarget = require("app-builder-lib/out/targets/FpmTarget").default;

// What the scripts call. `update-alternatives` is there in the runs that ask for it: every
// rpm distribution has it, and without it the scripts take another branch.
const TOOLS = ["bash", "chmod", "cp", "ln", "readlink", "rm", "sh"];
const ALTERNATIVES = `#!/bin/sh
case "$1" in
  --install) ln -sf "$4" "$2" ;;
  --remove) rm -f "@ROOT@/usr/bin/$2" ;;
esac
`;

const CHANNELS = [
  { name: "stable", product: electronPkg.build.productName, command: electronPkg.build.linux.executableName },
  { name: "nightly", product: "KiroCrew Nightly", command: "kirocrew-desktop-nightly" },
];

/** The scripts of one package: released ones by electron-builder alone, new ones with the hook. */
async function packageScripts(scratch, { product, command }, format, withHook) {
  const files = fs.mkdtempSync(path.join(scratch, "scripts-"));
  let count = 0;
  const packager = {
    projectDir: ROOT,
    executableName: command,
    appInfo: { sanitizedProductName: product, productFilename: product },
    platformSpecificBuildOptions: electronPkg.build.linux,
    config: electronPkg.build,
    info: { tempDirManager: { getTempFile: async ({ suffix }) => path.join(files, `${count++}-${suffix}`) } },
  };
  const target = new FpmTarget(format, packager, {}, files);
  if (withHook) await afterPack({ electronPlatformName: "linux", targets: [target], packager });
  const { afterInstall, afterRemove } = await target.scriptFiles;
  const args = target.options.fpm ?? [];
  const given = (name) => (args.includes(name) ? fs.readFileSync(args[args.indexOf(name) + 1], "utf8") : null);
  return {
    args,
    install: fs.readFileSync(afterInstall, "utf8"),
    remove: fs.readFileSync(afterRemove, "utf8"),
    upgrade: given("--after-upgrade"),
    posttrans: given("--rpm-posttrans"),
  };
}

class Host {
  constructor(scratch, channel, { alternatives }) {
    this.root = fs.mkdtempSync(path.join(scratch, "root-"));
    this.command = path.join(this.root, "usr", "bin", channel.command);
    this.profile = path.join(this.root, "etc", "apparmor.d", channel.command);
    this.app = path.join(this.root, "opt", channel.product);
    this.tools = path.join(this.root, "tools");
    this.ran = path.join(this.root, "ran");
    for (const dir of [path.dirname(this.command), path.dirname(this.profile), path.join(this.app, "resources"), this.tools]) {
      fs.mkdirSync(dir, { recursive: true });
    }
    fs.writeFileSync(path.join(this.app, channel.command), "", { mode: 0o755 });
    fs.writeFileSync(path.join(this.app, "chrome-sandbox"), "");
    fs.writeFileSync(path.join(this.app, "resources", "apparmor-profile"), "profile");
    for (const tool of TOOLS) {
      const real = ["/bin", "/usr/bin"].map((dir) => path.join(dir, tool)).find((file) => fs.existsSync(file));
      fs.symlinkSync(real, path.join(this.tools, tool));
    }
    // Each post-install refreshes the MIME database once, which takes seconds on a real host.
    const stands = {
      apparmor_status: "#!/bin/sh\n",
      apparmor_parser: "#!/bin/sh\n",
      "update-mime-database": `#!/bin/sh\necho >> '${this.ran}'\n`,
    };
    if (alternatives) stands["update-alternatives"] = ALTERNATIVES.replace("@ROOT@", this.root);
    for (const [tool, text] of Object.entries(stands)) {
      fs.writeFileSync(path.join(this.tools, tool), text, { mode: 0o755 });
    }
  }

  /** Runs one scriptlet as rpm does: by bash, which is /bin/sh on every rpm distribution, and
   *  with how many of the package will be there. */
  run(text, instances) {
    if (text === null) return;
    const here = text.replaceAll(/(?<=['"])\/(?=usr\/bin\/|opt\/|etc\/)/g, `${this.root}/`);
    // --norc: the bash of an rpm distribution reads ~/.bashrc when its input is a socket, as
    // Node's pipes are, and a PATH set there runs this machine's own tools.
    child_process.execFileSync(path.join(this.tools, "bash"), ["--norc", "-c", here, "scriptlet", String(instances)], {
      env: { PATH: this.tools }, stdio: "pipe",
    });
  }

  install(pkg) {
    this.run(pkg.install, 1);
    this.run(pkg.posttrans, 1);
  }

  // fpm: a package with --after-upgrade runs that file at an update in place of its
  // post-install, and its removal script only when none of the package is left.
  update(from, to) {
    this.run(to.upgrade ?? to.install, 2);
    if (from.upgrade === null) this.run(from.remove, 1);
    this.run(to.posttrans, 1);
  }

  uninstall(pkg) {
    this.run(pkg.remove, 0);
  }

  /** How often the post-install ran since the last call. */
  postInstalls() {
    const count = fs.existsSync(this.ran) ? fs.readFileSync(this.ran, "utf8").length : 0;
    fs.rmSync(this.ran, { force: true });
    return count;
  }

  state() {
    let target = null;
    try {
      target = path.relative(this.root, fs.readlinkSync(this.command));
    } catch (error) {
      if (error.code !== "ENOENT") throw error;
    }
    return { command: target, profile: fs.existsSync(this.profile) };
  }
}

describe("rpm scripts", { skip: process.platform === "win32" && "the package scripts are shell scripts" }, () => {
  let scratch;
  before(() => { scratch = fs.mkdtempSync(path.join(os.tmpdir(), "kc-rpm-scripts-")); });
  after(() => fs.rmSync(scratch, { recursive: true, force: true }));

  for (const channel of CHANNELS) {
    for (const alternatives of [true, false]) {
      it(`keep the ${channel.name} command and profile in every update, ${alternatives ? "with" : "without"} update-alternatives`, async () => {
        const released = await packageScripts(scratch, channel, "rpm", false);
        const built = await packageScripts(scratch, channel, "rpm", true);
        const host = new Host(scratch, channel, { alternatives });
        const there = { command: path.join("opt", channel.product, channel.command), profile: true };
        const gone = { command: null, profile: false };

        host.install(released);
        assert.deepEqual(host.state(), there, "a released package installs");
        host.update(released, released);
        assert.deepEqual(host.state(), gone, "the released packages' own update is what loses both");

        host.install(released);
        host.update(released, built);
        assert.deepEqual(host.state(), there, "an update from a released package");
        host.postInstalls();
        host.update(built, built);
        assert.deepEqual(host.state(), there, "the next update, and a reinstall");
        assert.equal(host.postInstalls(), 1, "one post-install in the next update");
        host.update(built, released);
        assert.deepEqual(host.state(), there, "a downgrade to a released package");
        host.update(released, built);
        host.uninstall(built);
        assert.deepEqual(host.state(), gone, "an uninstall leaves nothing");
        host.postInstalls();
        host.install(built);
        assert.deepEqual(host.state(), there, "a fresh install");
        assert.equal(host.postInstalls(), 1, "one post-install in a fresh install");
      });
    }
  }

  it("leave the deb as electron-builder makes it", async () => {
    const [channel] = CHANNELS;
    const built = await packageScripts(scratch, channel, "deb", true);
    assert.deepEqual(built.args, electronPkg.build.deb.fpm ?? []);
  });

  it("keep the rpm's own fpm options", async () => {
    const [channel] = CHANNELS;
    const built = await packageScripts(scratch, channel, "rpm", true);
    assert.deepEqual(built.args.slice(0, electronPkg.build.rpm.fpm.length), electronPkg.build.rpm.fpm);
  });
});
