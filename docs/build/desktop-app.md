# Kiro Crew Desktop App

The desktop app is an [Electron](https://www.electronjs.org/) shell that wraps
the Kiro Crew web dashboard and embeds a **self-contained Python backend**. The
backend uses a [python-build-standalone](https://github.com/indygreg/python-build-standalone)
(PBS) interpreter with all dependencies installed via `uv`/`pip` into the bundled
interpreter — end users need **no** Python, pip, npm, or node. They just
double-click the app and the dashboard opens.

The Electron sources live in [`website/electron/`](../../website/electron/); the
build is driven by [`packaging/build-desktop.sh`](../../packaging/build-desktop.sh).

## What `make desktop` produces

```bash
make desktop               # macOS: universal DMG + update ZIP · Linux: AppImage + deb + rpm
UNIVERSAL=0 make desktop   # macOS: faster host-arch-only DMG + ZIP (local iteration)
UNIVERSAL=0 TARGET_ARCH=x86_64 make desktop   # macOS: single-arch DMG for a NAMED arch (arm64 | x86_64)
```

Output lands in **`website/electron/dist/`**:

| Command | Platform | Artifact |
|---------|----------|----------|
| `make desktop` | macOS | `KiroCrew-<version>-universal.dmg` plus `KiroCrew-<version>-universal-mac.zip` |
| `UNIVERSAL=0 make desktop` | macOS | Host-arch DMG plus the matching `*-mac.zip` update archive |
| `UNIVERSAL=0 TARGET_ARCH=<arch> make desktop` | macOS | `KiroCrew-<version>-arm64.dmg` / `KiroCrew-<version>-x64.dmg` plus `KiroCrew-<version>-<arch>-mac.zip` — the arch is always spelled, x64 included |
| `make desktop` | Linux | `KiroCrew-*.AppImage`, `*.deb`, `*.rpm` (host arch) |

The electron-builder configuration lives in
[`website/electron/package.json`](../../website/electron/package.json):

- **appId:** `com.amazon.kiro.crew`
- **productName:** `KiroCrew`
- macOS display name: `Kiro Crew` via `CFBundleDisplayName`; `CFBundleName`
  remains aligned with `productName` because Electron uses it to locate the
  `KiroCrew Helper` app bundles during startup
- mac targets: `dmg` and `zip` (category
  `public.app-category.developer-tools`). The DMG
  uses a 660×420 logical-size branded drag-to-Applications background, packaged
  as a multi-resolution TIFF with 660×420 (1×) and 1320×840 (2×) representations
  for Retina displays. The background is a flat light purple carrying the opening
  animation's white ghost cast and the Kiro Crew wordmark, with a single chevron between the
  96px app and `/Applications` targets. It holds no gradient: the brand guideline
  restricts them, so the accent is one tone. Nothing is painted behind the icon
  captions either — Finder draws them in dark text even under Dark Mode, so they
  read on the accent directly.
- Windows target: assisted NSIS. A 164×314 welcome/finish sidebar and a 150×57
  page header reuse the Kiro Crew logo while preserving native NSIS controls,
  localization, the per-user default, and the no-UAC default path. The installer
  cross-fades the native top-level dialog at page boundaries with Win32's
  alpha-blended window animation, honoring the client-area animation preference.
  Each page is painted once more after its fade-in, so the version text stands
  over the bottom divider line.
  It performs no timer-driven bitmap work or `Sleep` on the NSIS UI thread;
  Windows CI installs the real artifact, records its duration, and enforces a
  200-second ceiling. An update unpacks into a folder of its own inside the install,
  has Windows write every file to the disk (about 6 s, as in a first install), so that a
  power cut after the swap leaves a whole version, and then swaps the two versions by
  renaming (`build/installer-switch.nsh`); the
  previous version's uninstaller is not run. One that the app had unpacked while it
  ran (`runtime/update/win-prepare.js`, `--prepare`) shows no window. Any other skips
  the wizard's decision pages, shows the native extraction progress, then a bar without
  an end while the files are written, and closes by
  itself, also when an older app starts it with `/S --updated`. Kiro Crew is started
  again with `--force-run`, which every quit of the app asks for, and when the switch of an
  update that lay unpacked ended an app a person had just opened: it comes back as the new
  version. After a plain quit nobody waits for it, so the quit adds `--open-behind`, the
  installer hands that on to the app, and its window opens behind the others without the
  keyboard (`opened-behind.js`). With `--open-behind=without-update` the installer says that
  the update could not go in; the next quit then leaves out `--force-run`, and the app comes
  back only when the update goes in. When Windows ends the session no installer is started.
  An app that a person opens while the update unpacks is left alone, and the update goes
  in at the next quit. The runs that the app starts change nothing in an install with the
  `EXTERNALLY-MANAGED` marker beside the app and open no app there; a person's or a
  packager's own run installs there.
- linux targets: `AppImage`, `deb`, `rpm` (category `Development`). One backend
  tree is packaged three times, with `scripts/stamp-distribution.sh` re-run
  between electron-builder invocations so each artifact's beacon `dist` names
  its OWN format -- a single stamp would label one artifact as another.
- `desktopName` + `linux.syncDesktopName` are what make window association
  work: Electron derives its app_id from `desktopName`, and electron-builder
  derives the `.desktop` file's name and `StartupWMClass` from the same value,
  so the three agree by construction instead of by coincidence. Overriding
  `StartupWMClass` by hand breaks that agreement.
- The AppImage writes its own user launcher at startup
  (`website/electron/linux-desktop-integration.js`). A desktop entry has no
  environment key, so when the app runs with `FUSERMOUNT_PROG` set, the
  launcher's `Exec` line starts with `/usr/bin/env "FUSERMOUNT_PROG=<path>"`; a host
  whose `fusermount3` is not on the `PATH` needs it to mount the AppImage. The
  value is carried only when it is the absolute path of a regular file the user
  can execute and has no control characters. The private manifest remembers the
  last usable value, so a later start without a usable one keeps it while that
  file stays executable.
  An AppImage whose own path contains `=` is started through `/usr/bin/sh -c`,
  because `env` would read that path as an assignment. One whose path contains
  `%` is started through `/usr/bin/env` too, with or without the variable: GLib
  refuses an entry whose program has a `%`. The full paths of `env`
  and `sh` come from the fixed system folders, never from the `PATH`; when one
  that the line needs is not there, the line starts with the AppImage itself.
- `deb.depends` declares alternatives (`libgtk-3-0 | libgtk-3-0t64`) because
  Ubuntu 24.04's 64-bit `time_t` transition renamed several libraries.
  ALSA lists the t64 package first, `libasound2t64 | libasound2 (>= 1.0.17)`:
  on 24.04 OSS4's `liboss4-salsa-asound2` provides an unversioned
  `libasound2` and lacks ALSA symbols the app links, so the app fails to
  start. The order fixes a clean install; the version keeps an
  already-installed stand-in from satisfying the dependency.
  `rpm.depends` needs no alternatives but uses entirely different names
  (`gtk3`, `nss`, `alsa-lib`). Both lists are verified against a real
  `apt-get install` / `dnf` resolution by `scripts/smoke-linux-packages.sh`.
  `rpm.fpm` defines `_build_id_links none`, so the rpm ships no
  `/usr/lib/.build-id` links: Electron's binaries are identical in every app
  on the same Electron, so any other Electron app's rpm (and the nightly rpm)
  claims the same link paths and rpm refuses the second install, in-app
  updates included, as a file conflict.
  In an update rpm runs the old package's removal script after the new package's
  post-install, and electron-builder's removal script takes the
  `/usr/bin/kirocrew-desktop` link and the AppArmor profile away without asking
  whether this is an update. The `build.afterPack` step
  `website/electron/scripts/rpm-update-scripts.js` therefore gives fpm two more
  scripts. `--rpm-posttrans` runs after the old package's removal script and does
  the post-install again when the command is gone, which also repairs an update
  from a package without this step. `--after-upgrade` makes fpm run our own
  removal script at an uninstall only, so a downgrade keeps the command too. A
  deb needs neither: dpkg runs the old package's removal script before the new
  package's post-install. `website/electron/test/rpm-update-scripts.test.js` runs
  the scripts in rpm's order, and `scripts/smoke-linux-packages.sh` updates and
  downgrades a real rpm.
  Both lists name libgbm (`libgbm1` / `mesa-libgbm`) because the desktop
  binary links `libgbm.so.1` and no other entry requires it: Ubuntu 24.04,
  Debian 12 and Amazon Linux 2023 bring it in only as a recommendation or weak
  dependency, which a minimal install skips, and on Ubuntu 22.04 nothing brings
  it in. Without it the app installs but cannot start.
  `website/electron/test/packaging.test.js` pins both entries.
- `build.files` is an explicit per-file allowlist, not a glob: electron-builder
  packs exactly those paths into `app.asar` at the same relative location, plus
  `package.json` and the production `node_modules`. The four lifecycle facades
  (`gateway-supervisor.js`, `window-lifecycle.js`, `auto-update.js`,
  `crash-collector.js`) sit beside `main.js`, and the owners they compose sit
  under `runtime/gateway/`, `runtime/window/`, `runtime/update/` and
  `runtime/crash/`, each listed one by one. The packaging closure is the set of
  files reachable from `main.js` through double-quoted relative `require()`s.
  `website/electron/test/shell-contract.test.js` checks every shipped source's
  relative requires against the allowlist and every stale entry, and
  `website/electron/test/packaging.test.js` walks the closure from `main.js`
  and fails on a single-quoted or template-literal relative require, which
  those scans cannot read, or on a runtime owner no facade composes.
  Runtime owners resolve no path from their own directory; the Electron directory
  (`loading.html`, `preload.js`, the icons, the baked `EXTERNALLY-MANAGED`
  marker) is always the facade's. Which facade owns which module is mapped in
  [`website/electron/README.md`](../../website/electron/README.md#main-process-owners).

### macOS default — one universal DMG for both arches

On macOS, `make desktop` produces a `KiroCrew-<version>-universal.dmg` for
first install and a matching `KiroCrew-<version>-universal-mac.zip` for the
update/signing handoff. Both run **natively** on Apple Silicon and Intel Macs.
It needs only
**one Apple-Silicon machine** — no Intel host, no second build. (It requires
an Apple-Silicon host with Rosetta 2; the script fails fast with instructions
otherwise, and `UNIVERSAL=0` is the opt-out.)

### No kiro-cli in the app

The app carries **no** kiro-cli, and the build has no switch to stage one: every
chat runs Kiro Crew's own KAS engine, which the build stages (next section). The
install smokes check the INSTALLED tree: both `scripts/smoke-macos-install.sh` and
`scripts/smoke-windows-install.ps1` refuse a tree that carries
`backend-dist/kiro-cli/`, and the Electron shell exports no kiro-cli directory to
the gateway (`website/electron/gateway-env.js`). A kiro-cli the user installed
themselves is not used for chats.

### Bundled KAS engine — the `agent.kas_bundle` route with no download

By default (`BUNDLE_KAS=1`), the build stages the KAS engine bundle this release
PINS (`src/kiro_crew/acp/kas_pin.py`: `KAS_PIN_VERSION` and
`KAS_PIN_MANIFEST_SHA256`) into the app's resources, so the built-in engine
route runs with nothing to download and no kiro-cli at all. The staging IS the
backend's own installer, `acp.kas_bundle.install_bundle`, run from the
just-built backend tree's interpreter: the manifest's bytes are checked against
the pin before parsing, every artifact is sha256+size-pinned by that manifest,
tar extraction uses `filter="data"`, the staged Node answers `--version` on the
build host, and the tree is published with one rename. The result is
byte-for-byte what `kirocrew kas install` lays down under the data home, read
back at build time through the same reader the gateway uses
(`installed_bundle(root=…)`), so a tree the reader would reject is a build
error, not a refusal on the user's first prompt.

Every build stages one root, `backend-dist/kas/`, holding
`<version>/{bundle,node,install.json,THIRD-PARTY-NOTICES.txt}` plus a
`BUNDLED-VERSION` file beside the version directory. A universal macOS build
stages the engine once: its tarball is already `darwin-universal`, and
`kas_bundle.make_universal_node` fetches the
other architecture's pinned Node build and `lipo -create`s both into one Mach-O
at the record's `node_bin` path, probing each slice through `arch -arm64` /
`arch -x86_64`. A slice probe that times out is rerun once: the slice that is
not the host's runs under Rosetta, whose first translation of the new binary
can outlast the 30-second probe on a loaded runner, and the rerun starts from
Rosetta's cache. The universal build and every Windows build then run
`kas_bundle.trim_for_shipping`:
the Node distribution keeps only its binary and `LICENSE` (the engine never
spawns the distribution's npm, npx or corepack), and the engine loses its C/C++
sources, headers, source maps and web-tree-sitter's debug build. No reader
re-hashes the extracted tree, so the record stays valid. On Windows the trim
keeps npm's deepest files out of the install, where an update could not move
them (#41296), and the staged tree is then measured with
`packaging/check_windows_path_budget.py --prefix 'resources\backend-dist\kas'`.
Any other single-arch build stages the tree untrimmed, exactly as
`kirocrew kas install` lays it down. The
universal staged tree holds only regular files and directories; the universal
macOS build fails on any symlink or hardlink in it, because the signing service
refuses a universal bundle with shared trees.
After the staging and any trim, `packaging/kas_notices.py`
writes that `THIRD-PARTY-NOTICES.txt`: Node's `LICENSE` and every npm package in
the engine's `node_modules` with the license and notice files at its package
root (paths relative to the version directory). A package with no license file
there (a `NOTICE` alone is not one) takes its license text from
`packaging/kas-licenses/<package name>-<version>/`, which the notices file
includes; any other fails the build. The engine's own package is listed with its
`THIRD-PARTY-NOTICES` and is not held to that rule. Code from other projects
compiled into a package's binaries keeps its license and notice texts in
subfolders of that package's folder, one per project, and the notices file
includes them under the package: onnxruntime's own `ThirdPartyNotices.txt`,
DirectML and node-addon-api for `onnxruntime-node`, each grammar
`@unit-mesh/treesitter-artifacts` builds its WebAssembly files from, and the
emscripten runtime libraries built into the WebAssembly files of
`web-tree-sitter` (with ICU, whose UTF-8/16 macros the tree-sitter runtime
compiles in) and `z3-solver`. Each `@vscode/ripgrep-*` package's folder keeps
ripgrep's license and a `crates.txt` that lists the crates and the PCRE2
library its build for that platform compiles into `rg`, with the license files
each ships; `@cedar-policy/cedar-wasm`'s keeps a `crates.txt` of the crates.io
crates in cedar's `Cargo.lock` that its WebAssembly file compiles in, and
`@silvia-odwyer/photon-node`'s a `crates.txt` of the crates.io crates its
WebAssembly file compiles in (photon keeps no `Cargo.lock`; the file says how
each version was found) and the license of the Roboto font it embeds. Each of
those Rust-built packages' folders also keeps, in a `rust-<version>/` subfolder
for the toolchain that built it, the Rust standard library's license and a
`crates.txt` of what that standard library links in for its target, with the
license files of each: the crates.io crates it compiles in (and the libm code
a crates.io `compiler_builtins` bundles), the parts of its tree that keep
license files of their own, LLVM's compiler-rt and, in the Linux `rg` builds,
LLVM's libunwind and musl. The
platform wheels' staging (`scripts/kas_platform_wheel.py`) runs the same step,
and `test/test_kas_notices.py` pins the generator and both callers.
The Electron shell (`gateway-env.js`, `bundledKasEnvironment`) reads
`BUNDLED-VERSION` and the install record beside it, and exports the root as
`KIROCREW_BUNDLED_KAS_DIR` for either architecture. It runs nothing at boot: the route is off by default outside
nightly builds, the build already probed the staged Node, and a copy that cannot
run on this machine fails at session spawn, only on a build where the switch is on. A build
without the payload or a source checkout exports nothing, and the backend then
sees only the data home, exactly as an unbundled build does.
The two values the shell joins onto the staged tree, the version and the
record's `node_bin`, must be relative and free of `.`/`..`/empty segments
(`staysWithinStagedTree`); and because that record chooses a program the gateway
runs outside any sandbox on every bundle-route spawn, the backend seals the exported root
read-only for every sandboxed child, the same seal as its own packaged install
tree (`sandbox_tiers._resolved_install_root_targets`; the rules are in the
[security spec](../system-specs/modules/security.md)).

The backend (`acp.kas_bundle.installed_bundle`) reads the exported root as a
SECOND root after the data home's `engines/kas`: an operator's own `kirocrew kas
install` (or a `--unpinned` test install) wins over the copy the app was built
with. `kirocrew kas status` and `kirocrew doctor` say which one answered (`built into
the app`), the status payload carries `installed.bundled`, and the Settings card
reads "Built-in engine … (included with the app)" for the
app's copy, plain "Built-in engine …" for the data home's.

The hand-off is asserted against a shipped app, not only the build's staging
directory. The macOS smoke (`scripts/smoke-macos-install.sh`) checks the
`backend-dist/kas/` root in the INSTALLED tree, launches the REAL app, and reads
the gateway child's environment back: `KIROCREW_BUNDLED_KAS_DIR` must name that
root, and the installed `kirocrew kas status`, run with that environment against
the smoke's empty data home, must report `installed: KAS <version> … (built into
the app)` with its `engine:` row inside the root. The Windows smoke
(`scripts/smoke-windows-install.ps1`) boots the gateway from the installed
interpreter rather than through the shell, so it checks the same layout under
`resources\backend-dist\kas\` (`BUNDLED-VERSION` and the install record), then
sets `KIROCREW_BUNDLED_KAS_DIR` itself the way the shell does and runs the
installed `kirocrew kas status` with it, asserting the same two rows.
`BUNDLE_KAS=0` in the smoke's environment skips these assertions with a logged
line: an opted-out build stages no root for the shell to export. Only the macOS
smoke reads the shell's export off a real gateway child, so a build whose root
electron-builder moved or dropped fails there rather than on an opted-in user's
first prompt.

Bundling the engine saves no setting: every KAS chat runs Kiro Crew's own
engine (`acp/kas_route.py`), and `agent.kas_bundle` is ignored.
`BUNDLE_KAS=0 make desktop` opts a build out (the payload is ~55 MB
compressed, ~370 MB extracted per architecture); the gateway then installs the
pinned engine at its first start, exactly as for a pure-wheel pip install. CI refuses
`BUNDLE_KAS=0` (`GITHUB_ACTIONS=true`), so no released artifact ships without the
engine (the engine guarantee, #39623); the opt-out is for local builds. `KAS_BUNDLE_URL`
names another manifest host (a mirror serving the same bytes; the pin refuses
anything else).

### macOS opt-out and Linux — host-arch-only builds

`UNIVERSAL=0 make desktop` (and every Linux build) produces an installer for
the **host OS *and* host CPU architecture only.** The python-build-standalone
interpreter is architecture-specific (honors the host arch) and, in this mode,
the bundled backend's architecture is **coupled** to the installer's — you
cannot mix (e.g. an arm64 DMG carrying an x86_64 backend). Use it for faster
local iteration on macOS (~half the build time and disk of universal), or on
an Intel Mac where the universal build cannot run. Per-arch targets:

| Target | Build host | Produces |
|--------|-----------|----------|
| macOS arm64 (Apple Silicon) | Apple Silicon Mac (`UNIVERSAL=0`) | arm64 `.dmg` + matching `*-mac.zip` |
| macOS x86_64 (Intel) | Intel Mac, **or** an Apple Silicon Mac with Rosetta 2 (`UNIVERSAL=0 TARGET_ARCH=x86_64`) | x86_64 `.dmg` + matching `*-mac.zip` |
| Linux x86_64 | x86_64 Linux | x86_64 `.AppImage`, `.deb`, `.rpm` |
| Linux aarch64 (Graviton/ARM) | aarch64 Linux | aarch64 `.AppImage`, `.deb`, `.rpm` |

**Naming an arch instead of taking the host's.** `TARGET_ARCH=arm64|x86_64`
(macOS, `UNIVERSAL=0` only) makes a single-arch build *for* that arch: the
script provisions that arch's python-build-standalone interpreter (x86_64
runs under Rosetta 2 on Apple Silicon, exactly as the universal build's
x86_64 half does), arch-gates the bundled backend with `file`, passes
`--arm64` / `--x64` to electron-builder, and post-gates the shell binary with
`lipo -archs` so a host-arch shell can never land in an x86_64-labelled DMG.
The artifact always spells its arch (`-arm64` / `-x64`), including for x64,
where electron-builder's default pattern would otherwise drop it; the ZIP
keeps electron-builder's `-mac.zip` suffix. `scripts/emit-symbols-manifest.mjs`
reads the same variable so the symbols pin records the arch actually built.
`TARGET_ARCH=arm64` needs an Apple Silicon host (an Intel Mac cannot run the
arm64 backend it would have to gate); any other value, any use outside
macOS, or setting it while `UNIVERSAL=1` is in effect, is refused.

**Both Linux architectures ship.** `build-desktop.yml` builds them on
`ubuntu-22.04` and `ubuntu-22.04-arm`, and `publish-linux.yml` runs once per
arch — each writing its own immutable S3 key, its own electron-updater channel
file (`latest-linux.yml` for x64, `latest-linux-arm64.yml` for arm64) and its own
`latest` alias. Published basenames are `KiroCrew-<arch>.<ext>` for each of the
six (arch, format) pairs -- `KiroCrew-x86_64.deb`, `KiroCrew-aarch64.rpm`, and so
on. A package format also gets its own feed DIRECTORY
(`feed/<channel>/deb/latest-linux.yml`), because electron-updater derives the
channel FILE name from platform and arch with no hook to change it, so two
formats sharing a directory would overwrite each other's metadata.

Each Linux channel file also carries `kirocrewSignedManifest`, a manifest
(version, arch, format, file name, sha512, size) signed with the CLI manifest's
KMS key. The app installs a Linux update only when the downloaded bytes match a
manifest that the pinned key signed (`runtime/update/linux-manifest.js`), and it
refuses a feed that has none; macOS and Windows keep their own signature checks.
See [packaging/signing/README.md](../../packaging/signing/README.md).

Two properties are load-bearing and worth knowing before you touch that lane:

- **Linux is built natively per arch, never cross-compiled.** `build-desktop.sh`
  provisions a python-build-standalone interpreter and then *runs* it (pip
  install, plus the `python -m kiro_crew --version` self-containment gate and
  its companion `import kiro_crew.cli` chain probe — bare `--version` answers
  before the heavy imports, so the probe carries the gate's meaning), so a
  host that cannot execute the target architecture cannot build it. macOS gets
  away with one host only because Rosetta 2 executes the x86_64 slice.
- **The runner's glibc is the ceiling on what the artifacts may require.** The
  binaries link against it, so the runner bounds compatibility. The MEASURED
  requirement of the shipped binaries is lower than the runner's own version:
  the highest `GLIBC_*` symbol version across the Electron binary and every
  bundled `.so` is **2.34**, which covers Ubuntu 22.04+, Debian 12+, Fedora,
  CentOS Stream 9 and Amazon Linux 2023, and excludes Ubuntu 20.04, Debian 11
  and Amazon Linux 2. Read the requirement with
  `objdump -T <binary> | grep -oE 'GLIBC_[0-9.]+' | sort -uV | tail -1` rather
  than assuming it equals the runner's glibc. The AppImage links against
  it, which is why both Linux legs stay on 22.04 (glibc 2.35) rather than moving
  to 24.04 (2.39) — the newer floor would exclude AL2023, Debian 12 and RHEL 9.

**Building your own package locally.** `make desktop` needs no arch flags: it
detects the host and emits an AppImage for it, so running it on an ARM box
produces the aarch64 build with no CI involved. Filenames are arch-qualified
(`KiroCrew-<version>-<arch>.AppImage`) so several arches can sit in one directory
without overwriting each other. To validate a packaging change against every
platform *without* publishing anything, dispatch `build-desktop.yml` manually —
it builds the full matrix and uploads artifacts, with no publish lane attached.

A **local** `UNIVERSAL=0` host-arch build is a local-machine artifact: distribute
the universal DMG, or the CI-built signed single-arch DMGs below
(`KiroCrew-arm64.dmg` / `KiroCrew-x64.dmg`), which nightly and both release
channels publish.

**Single-arch macOS DMGs in CI (opt-in).** `build-desktop.yml` has a second
macOS job, `build-desktop-mac-single-arch`, behind the boolean input
`mac_single_arch` (default `false`; `nightly.yml` and `release.yml` both pass
`true`). When on, it runs the script twice on `macos-15` —
`UNIVERSAL=0 TARGET_ARCH=arm64` and
`UNIVERSAL=0 TARGET_ARCH=x86_64` — and uploads `unsigned-build-darwin-arm64`
and `unsigned-build-darwin-x64` beside `unsigned-build-darwin-universal`. The
job is `continue-on-error` only when the caller passes
`soft_fail_mac_single_arch: true`, which `nightly.yml` does (a failed
single-arch build never holds the universal signing or the Linux publishers
there). `release.yml` keeps the default: both DMGs are required promotion-bundle
roles, so a failed build fails the aggregate before any publisher writes a key.

On nightly and on both release channels each single-arch artifact is then
signed, notarized and published by its own call of `sign-and-notarize.yml`
(`mac_variant: arm64 | x64` plus
`mac_artifact`), which suffixes every shared name with the arch: signing-bucket
keys, `desktop/<channel>/<version>/KiroCrew-<arch>.{zip,dmg}`, the alias
`desktop/<channel>/latest/KiroCrew-<arch>.dmg`, and the channel file at
`feed/<channel>/<arch>/latest-mac.yml`. The universal call passes neither input
and still excludes the single-arch artifact names when it flattens the run, so
its keys and `feed/<channel>/latest-mac.yml` are byte-identical to before. A
single-arch app knows which feed to follow from `desktopDistArch` in its own
`package.json` (`-c.extraMetadata.desktopDistArch=<arch>`, stamped by the
script on `TARGET_ARCH` builds only): `auto-update.js` resolves that directory
as the feed `variant` and offers `KiroCrew-<arch>.dmg` as the reinstall link.
The universal app carries no stamp, so it follows its host instead: `arm64` on
Apple Silicon (also when it runs under Rosetta), `x64` on Intel, and the channel
root only when the arch cannot be read. On `release.yml` the two single-arch
callers are required lanes: the stable promotion bundle
carries all three zip/DMG pairs (the single-arch zip travels as
`notarized-<arch>.zip` so the flat bundle can hold it beside the universal
`notarized.zip`), a byte promotion republishes all three, and the GitHub
Release page lists `KiroCrew-<v>-{universal,arm64,x64}.dmg`. To get the two
DMGs unsigned from any ref, dispatch `build-desktop.yml` manually with the box
ticked, or pick them up from the nightly run.

Prerequisite: **Rosetta 2** on the build machine
(`softwareupdate --install-rosetta --agree-to-license`) — the x86_64 PBS
interpreter runs under Rosetta during the build (pip install + verification).
The script preflights this (`arch -x86_64 /usr/bin/true`) and aborts with the
`softwareupdate` hint if missing.

How it works — **universal shell + dual embedded backends**:

- The Electron shell binaries (`Contents/MacOS/`, `Frameworks/`) are
  lipo-merged fat binaries via electron-builder's `--universal` target.
- The PBS backend tree cannot be lipo-merged (thousands of files, no
  universal2 PBS — see [below](#why-no-true-universal2-backend)), so the app
  ships **two complete backend trees** and picks one at launch:

```
KiroCrew.app/Contents/
├── MacOS/ + Frameworks/…                 ← fat binaries (arm64 + x86_64)
└── Resources/backend-dist/
    ├── kirocrew-backend-arm64/           ← full PBS bundle, arm64
    ├── kirocrew-backend-x64/             ← full PBS bundle, x86_64
    └── dashboard-dist/                   ← the dashboard bundle, once for both
```

The build runs the normal backend steps twice: natively for
`kirocrew-backend-arm64/`, then again with an x86_64 PBS interpreter
(`uv python install cpython-3.12-macos-x86_64-none`, executed under Rosetta)
for `kirocrew-backend-x64/`. The frontend is built once (arch-independent) and
staged once: `stage_dashboard_dist` copies `website/dist` to
`backend-dist/dashboard-dist/` as plain files (a symlink or hardlink fails the
build, because the signing service refuses one, #21842/#22016), and neither
backend carries its own `kiro_crew/static/dist`. A second copy cost about
42 MB of the update zip. A package inside `kirocrew-backend-arm64/` or
`kirocrew-backend-x64/` serves `backend-dist/dashboard-dist/`
(`kiro_crew.served_dist`). The choice is made from the path alone, with no disk
read on the gateway's import path, so a start from the desktop shell and one from
a terminal agree. Each universal backend also drops the `static/dist` that pip may
install from a checkout that ran `make build`. The sandbox seals the shared copy
read-only with the package directory (`sandbox_tiers.install_root_targets_for`).
Single-arch macOS (`kirocrew-backend/`), Linux and Windows builds keep the
bundle inside their one backend.
Each backend passes the same self-containment gate as a per-arch build — the
x64 gate doubles as proof the bundle runs under Rosetta. In
`website/electron/package.json`, `build.mac.x64ArchFiles` lists the Mach-O
files `@electron/universal` may find the same in both packs:
`**/backend-dist/**` and `**/backend-dist/**/.*/**` (single-arch Mach-O files
inside a universal app are intentional there, the second part for those under
a dot-folder, which `**` skips), and
`Contents/Applications/*.app/Contents/MacOS/Ask`, the
[nested Ask app](#the-nested-ask-app-contentsapplications)'s executable, which
both packs copy from one staged bundle. `extraResources` ships the
`backend-dist/` directory wholesale so single- and dual-backend layouts both
package.

The `--universal` merge never sees `backend-dist/`. `@electron/universal` walks
every file of both packed apps (a `file` process and a SHA each), and the two
backend trees are about 100,000 files in each one, against about 270 for
everything else: that walk took 20 to 43 minutes of a 34 to 60 minute macOS
build. The `build.afterPack`
hook `website/electron/scripts/after-pack.js` first runs
`universal-backend-dist.js`, which renames the x64 pack's
`backend-dist/` aside, deletes the arm64 pack's identical copy, and renames the
x64 copy back into the merged app. The result is the same `backend-dist/` the
merge started from before.

**Each build's executables get their own LC_UUIDs.** electron-builder only
renames Electron's prebuilt executables, so they keep Electron's LC_UUIDs, the
same ones in every other app on that Electron release. macOS Local Network
privacy finds an app by executable UUID, and with a shared one it can judge Kiro
Crew's LAN traffic against another app's permission (#54375). The same hook's
last step, `mac-executable-uuid.js`, rewrites the LC_UUID of every slice of
the main executable and each helper app's executable, derived from the app id,
the version and the file's path in the bundle, before any signing. In a slice
that carries the linker's ad-hoc signature it also updates the hash of the page
it changed, so the slice still runs. `otool -l` shows the result.

**The universal update zip must stay under 1 GiB.** The Squirrel.Mac inside every
installed app (Electron 43 and 44.0–44.6) downloads the update zip into one
buffer that doubles as it grows; past 1 GiB it asks for 2 GiB, Electron's
allocator refuses, and the app dies mid-update. The installed app's updater does
the install, so only the artifact's size protects its users. `build-desktop.sh`
logs the universal `*-mac.zip` size and fails the build at or over 1000 MiB,
leaving room for what signing and notarization add. Shrink the payload rather
than raise the ceiling.

> **Renaming `backend-dist/` is load-bearing at runtime.** The backend detects
> "am I the bundled interpreter?" via
> `platform_compat.is_bundled_interpreter()`
> (`BUNDLED_BACKEND_DIST_DIRNAME`), which is what stops `pip` from writing
> into the signed bundle during app builds. `test/test_platform_compat_pinned_tools.py`
> pins that constant to both `extraResources` here and
> `packaging/build-desktop.sh`, so a rename fails a test — update the constant
> and the packaging layer in the same change.

**Trade-off:** the DMG carries two full Python backend trees, so it is
roughly **2× the size** of a per-arch DMG. That is the price of one artifact
for both arches. Once installed, a universal app updates onto the single-arch
build for its host: it follows `feed/<channel>/<arch>/latest-mac.yml`, like the
single-arch DMGs above, and the channel's `feed/<channel>/latest-mac.yml` stays
for installs that predate that and any whose arch cannot be read. An install
moves on its first update after it starts running a build that routes by host
arch. An app later copied to a Mac of the other arch needs a reinstall.

Verify a universal build:

```bash
V=<version>
hdiutil attach -nobrowse -readonly "website/electron/dist/KiroCrew-$V-universal.dmg"
APP="/Volumes/KiroCrew $V-universal/KiroCrew.app"

# 1. The shell binary is fat:
lipo -archs "$APP/Contents/MacOS/KiroCrew"
#   → x86_64 arm64

# 2. EACH backend carries the matching interpreter:
file "$APP/Contents/Resources/backend-dist/kirocrew-backend-arm64/bin/python3.12"
#   → …executable arm64
file "$APP/Contents/Resources/backend-dist/kirocrew-backend-x64/bin/python3.12"
#   → …executable x86_64

hdiutil detach "/Volumes/KiroCrew $V-universal"
```

(The build script performs these `lipo -archs` / `file` checks itself as
post-gates, plus a resolver-agreement gate asserting `find-bin.js` resolves
the arch-suffixed launcher.)

**CI:** the `macos-15` (Apple Silicon) entry in `build-desktop.yml` runs
`make desktop` (universal by default on macOS — GitHub's arm64 macOS runners
include Rosetta 2)
and uploads a single `unsigned-build-darwin-universal` artifact. Everything
downstream (codesigning both slices, notarization, stapling, the update
feed) is arch-indifferent: `feed/<channel>/latest-mac.yml` points at the one
universal zip, which installs that predate the per-arch routing still read, as
does any install whose arch cannot be read. Installed universal apps follow the
per-arch feeds, which come from the separate `build-desktop-mac-single-arch`
job. No Intel runner is needed.

#### Why no *true* universal2 backend?

A genuinely lipo-merged (universal2) **backend** stays off the table: there is
no universal2 python-build-standalone distribution, the backend tree is
thousands of files (a fragile file-by-file merge with no tool support), and
not all native dependencies publish paired wheels to merge (numpy, aiohttp,
lxml, PyYAML…). The dual-backend layout above is how universality is achieved
instead — two single-arch trees, selected at launch by `process.arch`.

### Refreshing / cleaning the DMGs

The `dist/` directory is **not** cleaned between builds, so old artifacts pile up
(e.g. a `KiroCrew-1.0.0.dmg` from before a version bump, or a stale `mac/`
app-staging dir). After a version change or a re-build, remove the stale ones so
only the current set remains:

```bash
cd website/electron/dist
rm -f KiroCrew-<old-version>*.dmg            # stale DMGs from a prior version
rm -rf mac mac-arm64 mac-universal* .backend-dist-x64  # app-staging dirs (regenerated each build)
rm -f builder-debug.yml
```

The desktop app's version comes from `website/electron/package.json` (`version`)
— **keep it in sync with the backend `version` in `pyproject.toml`**. When you
bump one, bump the other and the root `version` fields in
`website/electron/package-lock.json` (the top-level `version` and
`packages[""].version`, NOT the dependency entries that coincidentally share a
version), or `npm ci` will complain about a lock mismatch.

> **npm registry (system-configured):** the `.npmrc` files deliberately do NOT
> pin a registry. `npm ci` inherits whatever registry the machine's `~/.npmrc`
> or environment configures, so mirrors and private registries work for
> builders who cannot reach `https://registry.npmjs.org/`. If your configured
> registry lacks a public package or its auth token expired, fix your registry
> config rather than adding a pin back.

## Build pipeline

`make desktop` runs `bash packaging/build-desktop.sh`, which executes the
pipeline end-to-end:

```
1. Build the React dashboard (npm)                    → website/dist
2. Provision a python-build-standalone interpreter    → via uv python install
3. pip-install kiro_crew + deps into the bundled interpreter
4. Stage the dashboard into the package's static dir
5. Prune caches/tests/unused stdlib to shrink bundle
6. Package with electron-builder                      → website/electron/dist/ (DMG/ZIP, AppImage/deb/rpm, or NSIS)
```

On macOS (universal by default) the pipeline repeats steps 2–5 once per
architecture — natively into `kirocrew-backend-arm64/`, then with an x86_64
PBS interpreter under Rosetta into `kirocrew-backend-x64/` — and step 6
packages with `electron-builder --mac --universal`. With `UNIVERSAL=0` (and
always on Linux) steps 2–5 run once for the host arch into the unsuffixed
`kirocrew-backend/`.

Step by step:

1. **Frontend** — in `website/`, runs `npm ci` (or `npm install`) + `npm run
   build` into `website/dist`; it does not write `src/kiro_crew/static/dist`
   (step 4 stages `website/dist` into the bundle). The script aborts if
   `website/dist/index.html` is missing.
2. **PBS interpreter** — uses `uv python install cpython-3.12` to provision a
   self-contained python-build-standalone interpreter. PBS interpreters use
   `@executable_path`-relative dylib references, making the bundle portable
   across machines without needing the same system Python.
3. **Install into bundle** — copies the PBS interpreter into
   `website/electron/backend-dist/kirocrew-backend/`, removes the
   `EXTERNALLY-MANAGED` marker, then runs `pip install` with
   `PYTHONNOUSERSITE=1` to force the full closure into the bundle. The local
   speech recogniser and its runtime dependencies are required on Windows,
   Linux x64/arm64, and macOS Apple Silicon; a missing binary wheel fails the
   release build. macOS Intel is the sole unsupported exception.
4. **Stage dashboard** — copies the built SPA into the bundled
   `kiro_crew/static/dist` inside site-packages.
5. **Prune** — removes `__pycache__`, test dirs, and unused stdlib modules
   (tkinter, idlelib, etc.) to shrink the bundle.
6. **Package** — in `website/electron/`, runs electron-builder to produce the
   installer(s) in `website/electron/dist/`. The macOS DMG and Windows NSIS
   wizard consume the checked-in artwork under `packaging/installer-assets/`.
   The build reads only the committed rasters; edit the SVG sources beside them
   and run `node packaging/installer-assets/build-assets.mjs` to regenerate the
   TIFF and BMPs. That script is the only place that knows the output shapes
   the two installers require — a multi-representation TIFF for Retina, and
   24-bit BMPs, which NSIS cannot read at the 32-bit depth `sips` emits.

### Build flags

The script honors these environment flags:

| Flag | Effect |
|------|--------|
| `UNIVERSAL=0` | macOS: opt out of the universal default — host-arch-only build (faster local iteration; the only option on an Intel Mac). Universal (`UNIVERSAL=1`) is the macOS default; Linux is always host-arch |
| `TARGET_ARCH=arm64` / `TARGET_ARCH=x86_64` | macOS, with `UNIVERSAL=0`: build the single-arch app for the NAMED arch rather than the host's (x86_64 on Apple Silicon runs under Rosetta 2). Arch-gates the backend and the shell; the artifact always carries `-arm64` / `-x64`. Refused outside macOS or with any other value |
| `SKIP_FRONTEND=1` | Reuse an already-built `website/dist` |
| `SKIP_ELECTRON=1` | Stop after the bundled backend (no electron-builder) |
| `KIROCREW_MANAGED_INSTALL_MARKER=<file>` | Bake that JSON file into the app as the externally-managed marker; a missing or malformed file fails the build (see [Baking the marker into the app](#baking-the-marker-into-the-app-editions)) |
| `KIROCREW_AUTH_SERVER_ALLOWLIST=<list>` | Bake a comma-separated host list (`*.example.com,intranet.example.org`) into the app so its web contents, the Browser panel included, answer Kerberos/Negotiate challenges from those hosts; Electron gets it as its integrated-auth server switch before app ready. The switch is process-wide, so a page the agent drives in the Browser panel also signs in to those hosts as the user; list only hosts the agent may read as the user. Credential delegation is never enabled. A malformed list fails the build. Unset, the app appends no switch: on macOS and Linux it answers integrated auth for no host, and on Windows Chromium follows the Windows security-zone policy, answering NTLM and Negotiate for hosts in the Intranet zone or set to automatic logon. A baked list replaces that zone check on Windows |

### The shell's version

The packaged shell's version (`app.getVersion()` and the artifact names) is the
`-c.extraMetadata.version` the script hands electron-builder, taken from
`__version__` in `src/kiro_crew/__init__.py`. An edition that repackages one core
release as several builds of its own stamps its build into
`website/electron/package.json` as semver before it runs the script (`0.13.0.11`
as `0.13.0-11`), and the script carries that stamp instead, so the shell names the
build the way the backend names its `BUILD_VERSION` stamp
([platform-context](../system-specs/modules/platform-context.md#distribution-build-version)).
Only `__version__` itself, or `__version__` plus one numeric `-N` over a bare
numeric `__version__`, is accepted. Anything else (another release's build, a
prerelease stamp, a second segment, a suffix over an insider or nightly version)
is ignored with a warning, and the shell reports `__version__`. The public release
lanes stamp both files to one value, so their builds are unaffected.

The shell reads a `-N` stamp as a build of the stable release, as the backend
reads `BUILD_VERSION`, not as the semver prerelease it spells:
`channelForVersion` in `auto-update.js` classifies it `stable`, so Settings >
About (what the app menu's About item opens) shows no prerelease bug-report note,
and its App chip renders the build in the gateway's four-part spelling
(`v0.13.0.11`, `editionBuildVersion` in `website/src/utils/displayVersion.ts`). A
shell beside its own gateway therefore shows one version, and a shell beside
another build's gateway shows both. `isNewerVersion` ranks the stamp as the
backend does: `0.13.0-11` is the build `0.13.0.11`, above `0.13.0`. That is the
comparison the marker-driven managed lane makes between a `checkCommand` version
and `app.getVersion()`, and the one the feed lane's direction gate
(`shouldAutoOffer`) makes, so a `-N` build is not offered its own base release.
electron-updater's own semver still ranks `0.13.0-11` below `0.13.0`. An edition
that stamps `-N` ships it on a managed lane: electron-builder names the
update-info file after the prerelease (`11-linux.yml` rather than
`latest-linux.yml`), which only the feed lane reads. Tests:
`test/test_build_desktop_shell_version.py`,
`website/src/test/AboutPanel.editionBuild.test.tsx`, and the `-N` cases in
`website/electron/test/auto-update.test.js` and
`website/electron/test/auto-update.managed.test.js`.

## The bundled backend (python-build-standalone)

The build produces a self-contained Python interpreter with all dependencies
installed, located at `website/electron/backend-dist/kirocrew-backend/`
(per-arch mode) or `…/backend-dist/kirocrew-backend-arm64/` +
`…/kirocrew-backend-x64/` (universal mode — electron-builder ships the whole
`backend-dist/` directory as `extraResources`, so both layouts package the
same way). Key details:

- **Interpreter** is a python-build-standalone CPython 3.12 with `@executable_path`-
  relative dylib references (genuinely portable, no system Python dependency).
- **Entry point** is `bin/kirocrew` — a shell script that execs
  `bin/python3.12 -s -P -m kiro_crew "$@"`. `-s` drops the user site; `-P`
  keeps the caller's working directory off `sys.path`, so a stdlib-named
  directory there (`~/concurrent/`, `~/json/`) cannot shadow the bundled
  standard library. The Windows `bin\kirocrew.cmd` shim, the Electron
  supervisor's direct `python.exe` spawn, and the CI replicas of both
  (`.github/workflows/build.yml`'s shim, the installer test's gateway spawn)
  pass the same two flags; `test/test_stdlib_shadow.py` pins every spelling.
- **Windows `Scripts\` launchers are relocatable** — pip's `Scripts\<name>.exe`
  launchers embed the build machine's absolute `python.exe` in their `#!` line,
  and `Scripts\` is on every agent's `PATH`. Both Windows bundle writers run
  `packaging/relocate_windows_scripts.py`, which writes each one's script out as
  `<name>-script.py` and rewrites `<name>.exe` with the same stub, a `#!` naming
  `<launcher_dir>\..\python.exe`, and a bootstrap that runs that script with
  the caller's arguments as a list. It writes no `.cmd`, which cmd.exe would
  parse, splitting an argument at `&` and expanding `%NAME%` in it
  (`Scripts\kirocrew.cmd` is the `bin\` shim's copy). Native executables such as
  `uv.exe` stay as they are; a frozen launcher with no script payload fails the
  build. `test/test_build_desktop_windows_launcher.py` pins both writers.
- **Windows `bin\kirocrew.exe`** — the same script also writes this launcher
  from pip's own distlib stub (`pip/_vendor/distlib/t64.exe`; nothing new is
  compiled). It starts the bundled `python.exe` by full path with
  `-s -P -m kiro_crew`, the command line the `.cmd` beside it produces, so
  `kirocrew stop` and the desktop app recognise the gateway either way. cmd.exe
  reads the arguments of the `.cmd` first, so a caller with free text runs the
  `.exe`. `kirocrew.cmd` stays: the app finds the bundle by that name, and the
  agent shells' `.cmd` forwarder runs it.
- **macOS/Linux `bin/` console scripts are relocatable** — pip writes every
  console script in `bin/` (`httpx`, `tqdm`, `f2py`, ...) with a `#!` naming the
  build machine's absolute `bin/python3.12` (or distlib's `/bin/sh` +
  `'''exec' "<abs path>"` form for a long path), and `bin/` is on every agent's
  `PATH`. `build_backend` runs `packaging/relocate_posix_scripts.py` right after
  writing `bin/kirocrew` and before anything is signed; it swaps each such header
  for one that drops `PYTHONPATH`/`PYTHONHOME` and execs the interpreter beside
  the script with `-s -P`. Everything else in `bin/` stays byte-identical.
  `test/test_build_desktop_posix_scripts.py` pins the rewrite and its wiring.
- **Stdlib probes verified** — `stdlib_probe_gate` fails the build if any package
  the launcher's readiness check probes is missing from the pruned tree, so a
  drifted probe list breaks the build instead of every user's launch (see
  [How the app finds and launches the backend](#how-the-app-finds-and-launches-the-backend)).
- **Python notices written** — after the prune, both bundle writers run
  `packaging/python_notices.py` with the bundle's own interpreter. It writes
  `THIRD-PARTY-NOTICES.txt` at the bundle root, naming the Python runtime and
  every installed distribution with the license files it ships (paths relative
  to the bundle root), and fails the build on a distribution with no license
  text. A wheel that carries no license file (`rjieba` 0.2.1) takes its source
  distribution's license file from `packaging/python-licenses/<normalized name>-<version>/`,
  whose text the notices file includes. The runtime also links native libraries
  into its own extension modules (OpenSSL, SQLite, Tcl/Tk and others, per
  platform) and ships no license file for them: `_RUNTIME_LIBRARIES` in the
  generator names each one by the module that links it, and each one whose
  module ships is listed with its license text from
  `packaging/python-licenses/runtime/<folder>/`, copied from the license files
  of the python-build-standalone release, or from the library's own source
  release when that release ships none for it (Tk, Itcl, Thread). A library whose
  text the runtime's own `LICENSE.txt` carries (bzip2, Tcl and Tk on Windows) or
  that the OS provides (zlib, libedit and ncurses on macOS) has no entry. The
  table is read from `python/PYTHON.json` in the release's full archive; on
  Windows it also lists the modules that compile CPython's own copies of Expat,
  mpdecimal and zlib, which `PYTHON.json` gives no license data for.
  Code from other projects that Python's license documentation
  (`Doc/license.rst`) and software bill of materials (`Misc/sbom.spdx.json`)
  list as part of the runtime is listed where it ships: code compiled into the
  interpreter (`dtoa`, SipHash, cfuhash) and standard-library code (asyncio's
  uvloop code, `http.cookies`, `trace`, `uu`, `xmlrpc.client`) in the runtime's
  own entry with texts from `runtime/cpython/`, and code compiled into one
  module (the Mersenne Twister, HACL\*, libb2, SoX's G.711 code, and kqueue on
  macOS) in the table like a native library. `macholib` (`Lib/ctypes/macholib`)
  has no entry: its shipped `README.ctypes` offers it under the MIT or PSF
  terms, and the runtime's `LICENSE.txt` carries the PSF terms. The Tcl/Tk
  folders also keep the texts of the code Tcl and Tk compile in (libtommath,
  Henry Spencer's regex code, giftoppm, and on Linux and macOS NetBSD code,
  Info-ZIP code, TclX code and nanosvg). Each text is taken from
  `Doc/license.rst` at the shipped version, the upstream license file, or the
  code's own header.
  The Windows installer job in `.github/workflows/build.yml` runs the same step
  on its payload.
  `test/test_python_notices.py` pins the generator and its wiring.
- **Self-containment verified** — the build script runs
  `PYTHONNOUSERSITE=1 bin/python3.12 -s -P -m kiro_crew --version` (the
  launcher's exact argv) followed by
  `PYTHONNOUSERSITE=1 bin/python3.12 -c 'import kiro_crew.cli'` to catch any
  missing dependency before packaging. Bare `--version` is a pre-dispatch
  fast-path (see `docs/system-specs/modules/cli.md`), so the import probe is
  the half that resolves the chain.
- **Local dictation runtime bundled** — supported desktop builds include
  `pywhispercpp`, the platform's pinned audio-only FFmpeg executable
  (`stt.decoder`) used for compressed recordings, and all transitive runtime dependencies. The macOS Intel backend
  installs no decoder; the Intel app uses a system FFmpeg. The build
  imports the recognizer and executes the exact packaged decoder before
  publishing — and
  distinguishes a decoder that fails to AUTHENTICATE, which fails the build, from
  one that authenticates but will not run on the build host, which warns and
  ships (see [stt-streaming](../system-specs/modules/stt-streaming.md)). Model
  weights are deliberately excluded from the installer: the user selects a
  model and clicks **Download now**, with no package manager or separate
  dependency step. Intel macOS is the unsupported recognizer exception.
  Every bundled executable ships **uncompressed** — the Apple notary service
  decompresses archive members and rejects an unsigned executable found inside
  one, which fails the whole macOS release (see
  [stt-streaming](../system-specs/modules/stt-streaming.md) for how the runtime
  then authenticates a decoder whose bytes signing rewrote).
- **Feishu SDK installed on first use, not bundled** — `lark-oapi` is about
  11,000 files per backend that most users never load. The Feishu Settings
  panel's **Install** (`POST /api/feishu/sdk/install`, `kiro_crew.sdk_extras`)
  runs the bundle's pip with `--target --no-deps --require-hashes
  --only-binary :all:` against `sdk_extras_locks/feishu.txt`, into
  `<data home>/extras/feishu/<cpXY-platform-machine>/`, outside the signed
  bundle so updates keep it. pip compiles its bytecode there. The install
  records a hash of the lock's pins; a release that changes a pin in the lock
  makes the gateway treat the old install as missing and install the new set
  the same way. pip downloads
  from the package mirror the user set up for pip, if any, and falls back once
  to pypi.org when that mirror cannot serve the files. The gateway
  appends that directory to `sys.path` before it probes or imports the SDK. The
  `extras` leaf is READONLY in every agent sandbox and fenced from the agent's
  file tools, like `browser-harness`. Only the three distributions core lacks
  are locked (`lark-oapi`, `pycryptodome`, `requests-toolbelt`); the rest of
  its closure is already in the bundle. A channel that is already enabled when
  the SDK is missing gets it installed in the background at gateway start and
  is then started (`feishu.gateway._schedule_sdk_install`), so updating from a
  bundled build keeps Feishu working.
- **Dashboard bundled** — the SPA is staged into
  `lib/python3.12/site-packages/kiro_crew/static/dist/` inside the bundle.
- **Pruned** — `__pycache__`, test dirs, and unused stdlib (tkinter, idlelib,
  turtledemo, ensurepip, lib2to3) are removed to shrink the bundle.
- **Precompiled after the prune.** Checked-hash `.pyc` files beside their
  sources, never timestamp ones (extraction restamps sources, so a timestamp
  cache would be rewritten in place). Linux compiles the whole tree. macOS
  (`precompile_macos_backend` in `packaging/desktop-bytecode.sh`) compiles the
  standard library, the `kiro_crew` package and the traced import closure of the
  gateway, the CLI, the MCP gateway daemon and stub, and every stdio MCP server,
  and nothing else: the signing service reads the whole app on every request,
  and a cache for every module is 37% of the universal app's entries (on
  0.12.1-rc.3 this set is 9.5k of its 35.6k caches, leaving 69.7k of its 97.1k
  entries). The bundled interpreter refuses to write bytecode at all, through
  `00-kirocrew-no-bytecode-writes.pth` in its site-packages, so a module outside
  that set compiles in memory and nothing is written into the signed bundle,
  including by processes that never see the shell's `PYTHONDONTWRITEBYTECODE`.
  The build fails if a traced module lacks a valid cache, if the standard
  library or `kiro_crew` is not covered, or if an interpreter started without
  that variable would still write.
- **Windows: packed.** A Windows install creates, scans and later deletes every file of the
  app, so the number of files is most of what an install or an update costs. Four steps take
  it from about 22,200 to about 8,000. They and the ones around them are
  `finish_windows_backend` (`packaging/desktop-bytecode.sh`), which `build.yml`'s
  `build-windows-installer` runs on its own tree too, so a pull request that touches them
  installs and starts what a release would ship:
  - `packaging/pack_python_modules.py` puts most modules into two archives,
    `site-packages/_kirocrew_packed.zip` and `kiro_crew/_packed_modules.zip`, each with an
    index (`.idx`) beside it, and `kiro_crew/packed_modules.py` imports from them
    ([slack-gateway: Packed modules](../system-specs/modules/slack-gateway.md#packed-modules)).
    The archives are plain zips with every source uncompressed, and the bytecode of the
    traced closure beside it. A module stays a file when something could want it as one: it
    uses `__file__`, a string names its file, code asks for its `__file__`, it lies in a
    folder that is listed (`KEPT_FOLDERS`, each with its reason), or its package is one that
    another interpreter runs. The last is `pip` as a whole: `pip --python <another>` starts
    pip's own files with that interpreter, which knows nothing of the archives. `--list`
    changes nothing and prints the decision for every module. A tree is packed once: on a
    packed one this step and the next one stop with an error and leave the archives as they are.
  - `packaging/pack_botocore_data.py` puts botocore's service descriptions into
    `botocore/data.zip`. Every AWS service stays available: the build fails unless the packed
    botocore gives the same answer for every one of them. Each look asks which archive lies
    there now, because a managed install may lead the folder's name to another version while
    the gateway runs, also to one that has the files.
  - `prune_unread_package_files` (`packaging/desktop-bytecode.sh`) deletes headers, import
    libraries and type stubs of installed packages, and pywin32's samples.
  - The page's `.br` and `.gz` twins are left out, as on macOS and Linux, except the `.br`
    of the 14 files its document names (`drop_precompressed_dist`): Defender reads a plain
    script at its first open, which made the first start after an install 0.5 s slower.
  Everything after the packing runs the packed tree: the boot image's traced gateway start
  and the voice check. **To change a module of a finished tree, put a file at its place**: a
  real file wins over the archive. A packager that lays files over the tree needs nothing
  else than the boot image step below, which holds for files as before. **A module cannot be
  taken out of a finished tree that way.** Without a file at its place the packed one
  answers, so a package that `pip uninstall` removed can still be imported in part, and so
  can a module that a newer version of a package laid over the tree no longer has. Take
  modules out before `finish_windows_backend`; nothing in the app uninstalls from its own
  tree.
- **Boot image.** Every platform then gets one more file,
  `kiro_crew/__pycache__/gateway-boot.cpython-312.image`, with the modules a gateway
  start loads ([slack-gateway: Boot image](../system-specs/modules/slack-gateway.md#boot-image)).
  `packaging/build_boot_image.py` runs the tree's own gateway once, offline, on an
  empty temporary home, without the build's credentials and with nothing written outside
  that home, so it comes after every prune and stamp and before signing,
  and a tree whose gateway does not come up fails the build. An installed app cannot
  write this file itself. Each image adds about 28 MiB to a zip, and
  the universal macOS zip carries two of them under a size ceiling (`MAC_ZIP_MAX_MIB`).
  The app runs the image's code and never
  compares it with the tree's files, so a packager who changes a module of the finished
  tree, or installs another package into it, runs the script again. `--check` builds
  nothing and fails, with their names, when module files changed after the image was made:
  `<tree's python> -s -P packaging/build_boot_image.py --check`.

## How the app finds and launches the backend

When the app starts, [`main.js`](../../website/electron/main.js) composes the
desktop lifecycle and delegates gateway ownership to
[`gateway-supervisor.js`](../../website/electron/gateway-supervisor.js). The
supervisor first checks whether a gateway is already running. An existing
gateway that this machine runs (a Kiro Crew process or its service) is reused.
A gateway whose parent is init (PID 1) counts as service-managed, so the app
reuses it and never force-stops it, except on macOS when launchd's job list
(`launchctl print` of the user's `gui` and `user` domains and of `system`)
shows that launchd runs no job for it. That gateway is an orphan: the app or
shell that started it has exited and nothing restarts it, so the app treats it
as a plain local Kiro Crew gateway, which the failure dialog's force-retry and
wedge recovery may stop. A job list that cannot be read keeps the
service-managed verdict.
On macOS and Linux, a port check that force-retry or wedge recovery cannot run
(lsof missing, not executable or timed out) is settled with a real bind before
the gateway starts again, and a port still in use after the start wait shows the
restart-required dialog.
A port held by a process this app cannot attribute to itself, which is what a
local SSH forward to a remote gateway looks like, is reused only when a remote
crew is recorded for that port; otherwise the supervisor refuses it
(`foreign-holder`) and the gateway-failure dialog offers **Add Remote Crew**
(see [The gateway-failure dialog](#the-gateway-failure-dialog)). Adopting an
unattributed holder would post this machine's local secret to it. On Windows a
holder is attributed by the executable path the launch resolver selected. A
source or pip venv's gateway listens from the venv's base interpreter (its
`Scripts\python.exe` is a redirector), which every Python program can run, so
that interpreter counts only when it is the one the venv's `pyvenv.cfg` names,
its argv0 names that interpreter or the venv's redirector, its script is
exactly that venv's `Scripts\kirocrew.exe`, and a server subcommand follows
(`windowsVenvBaseInterpreterLaunches` in
[`windows-port.js`](../../website/electron/windows-port.js)). Like every
Windows rule here, this attributes by command line: it does not tell apart a
process of the same account that copies that exact command line. Before
reusing a same-family local gateway on a packaged POSIX install, the shell
checks whether its sole listener is running from this app's current bundled
backend path. If that bundled gateway reports an older version than the app,
it is an older gateway. On an install that keeps each version in its own
folder, the previous version's gateway is one too: its path is this app's path
with one version-named folder swapped for the version the gateway reports.
That folder is found by the swap, not by the app's own version, because a
packager may name folders by a build number (`0.12.0.4`) while the app reports
its release version (`0.12.0-rc.5`); the check then compares and names the
folder's version. A fourth build-number part decides when the first three tie
(`0.12.0.4` is newer than `0.12.0.3`). An older gateway that runs from any
other path (another install tree, a runtime copy, `kirocrew gateway` from a
terminal) counts when it is a plain local Kiro Crew listener proven to hold
this data folder's `gateway.lock` (the lock names its pid and it has the file
open).

The shell replaces an older gateway only when it is a plain local Kiro Crew
listener that holds this data folder's `gateway.lock` and that no service runs,
so nothing would start it again. A gateway that runs in its parent's process
group (the shape of a shell-script loop's or a runit-style supervisor's child,
the group half of the gateway's own restart-in-place check) is not replaced
either, and nor is one whose group `ps` cannot read; an orphan whose parent is
PID 1 is not taken for one. A loop typed at an interactive prompt gives each
run a job group of its own, so it is not seen. An older gateway from this app's
bundle or the previous version's folder that the shell does not replace (a
service or a supervisor runs it, or it does not hold this home's lock) gets the
warning it always had: the gateway is still running an older version, Continue
or Quit, with the `kirocrew stop` command and, for a service, the note about
the service that restarts it; an orphan is also offered Stop and restart. Any
other older gateway the shell may not replace is reused as it is, with no
dialog. For one it may replace, the shell first asks the gateway
itself, `POST
/api/restart/when-idle`, with the secret the gateway published for the dialed
loopback listener (sent in `X-Internal-Secret`, never the home-wide
`.local_secret`). When the gateway answers idle, the shell asks again with
`commit`, so the gateway pauses and fences new turns; that hold lasts until the
gateway stops, a `release` arrives, or the gateway's own two-minute timer ends
it. The shell uses a 40-second inactivity timeout for each `commit` request,
longer than the 30 seconds the gateway lets its drain run, because the gateway
finishes a
commit whose caller hung up and would take the hold after the shell stopped
waiting. An answer, plain or `commit`, idle or busy, that carries `held_off`
(the gateway reports a worktree removal or a cutover's writes in progress)
stops nothing: the shell sends `release` under the rule described below and
keeps using the old gateway, after the warning above when it is one from this
app's bundle, and the next launch decides again. An older gateway's idle answer does not count a cron run that is claimed
(one waiting out its start jitter included) or a cron fire still under way, and
a stop cuts such a run with nothing to rerun it; a current gateway counts every
claimed run as background work and answers busy. The fallback-page restart stops only on a commit answer whose
`cron_claims` is 0: a count above 0, or none, withdraws its stop and releases
the hold. So a committed idle answer
must also prove that no cron run would be cut. A gateway that sends
`cron_claims` on its `commit` answer proves it with 0: from before it counts,
and for as long as the hold stands, it claims no new cron run (the timer claims
none and a manual run is refused). A one-shot or interval job that falls due
meanwhile stays due and runs once the hold ends or on the next gateway; a
cron-expression minute that passes meanwhile is caught up when the hold ends,
and is missed when the gateway stops first, as at any restart; a count above 0 is
running work and gets the dialog with that count as background jobs. A gateway
that sends no such count (every release before it) cannot prove it: its job
list (`GET /api/crons`) leaves out the goal check-ins and the stale-wake job its
store still runs. It gets the dialog in its could-not-tell form, with the hold
released if the person keeps the old gateway. Only a committed idle
answer with that proof replaces the gateway with no dialog, and
only while that hold can still be in force: the shell starts such a stop no
later than 80 seconds after it sent the `commit`, which leaves a stop it
started 40 seconds to reach the gateway (`kirocrew stop` gets 30). Past the
80 seconds it starts none; it sends `release`, under the rule described below,
and decides again from the start, at most once in a launch. If the launch has already
rechecked the holder, or that second try is too slow as well, it shows the
dialog in its could-not-tell form. A stop the person chose in the dialog
has no such limit. While it replaces the gateway, the loading screen says it is
updating the gateway to the app's version. When the
gateway answers that work is running, the shell shows one dialog with the
counts the gateway gave (chats and background jobs) and two buttons: stop the
work and update (the default), or keep using the old version (also Escape),
which adopts it. A gateway that has no idle check, does not answer, or rejects
`commit` (a build that knows only the one-step check) gets the same dialog,
saying it could not tell; the shell never stops it without that choice. A
gateway that answers idle but does not count its cron runs (every release
before this check) gets the same dialog, saying no chats are running and its
scheduled jobs could not be checked. A kept
gateway is not offered again while the app runs (the choice is held in memory
only). The next launch decides again from the start: it asks only if the
gateway is still running work or cannot say. A turn that the stop cut short
reads as interrupted in its chat's transcript, and the chat offers Resume for
it when the chat can be continued.

The stop proves again that the same pid still holds this home's lock (a port
that emptied is started into, and a different holder goes back through this
decision); that check is a snapshot taken right before the stop. For every
gateway the shell replaces, orphan or not, the stop is `kirocrew stop --port
<port> --keeps-grants`, and on Linux `kirocrew stop --port <port> --expect-pid
<pid> --keeps-grants`. The shell does not send `POST /api/shutdown` itself:
that request has none of the CLI's refusals (of a gateway another running
desktop app supervises, and of one with a worktree removal or a cutover in
progress). On Linux the CLI makes those refusals, then ends the checked pid
only while it is still the port's sole listener and this home's lock holder,
through a pidfd, or where none opens or its command line is not recognised,
through the authenticated shutdown on a connection whose peer must be that
pid. A gateway that took the port after the check is refused, and the shell
goes back through this decision once; a launch that already rechecked the
holder fails the start instead. Off Linux the stop has no `--expect-pid`:
macOS has no pidfd to pin it to, and the pinned stop's shutdown arm has not
been run there. The CLI still signals only a Kiro Crew listener on
that port. While that gateway
reports a worktree removal or a cutover's writes in progress, the CLI stops
nothing and exits 75 ([cli](../system-specs/modules/cli.md) → Stop Command),
which the shell treats as a stop that left the gateway on the port. The shell
then waits
for the port to clear and, for a bounded time, for the old process to exit,
and starts the bundled backend. A stop that leaves the gateway on the port
surfaces the start-failure dialog, naming its pid. When the gateway promised
to hold new turns, or its answer to `commit` never arrived or could not be
read, and the old gateway then stays (a failed stop, or the person keeps it),
the shell sends `release`, best effort, so the old gateway takes new turns
again; it sends it only while the pid it asked still holds the port. The
gateway's answer says whether it was holding anything; the shell logs a
release that found nothing held, or that got no answer. Without
this replacement, quitting and reopening the app would find the same gateway
every time, because the app stops only a gateway it spawned.
Unknown owners, remote tunnels, a service-managed gateway (on Linux, also one
whose cgroup ends in a `.service` unit, sits in a subgroup below a `.service`
unit other than the per-user manager `user@<uid>.service`, or cannot be read,
which leaves out a gateway started from a shell that itself runs as a user
service), a gateway
that holds no lock for this home, same or newer versions, and Windows are
outside this replacement. A gateway from a moved AppImage is replaced only
when it holds this home's lock.

On Windows a gateway left running from another install folder (an older
install, or another copy of the app) reads as `foreign`, because only this
install's executable is trusted. Before refusing it, the shell checks whether
it is this data folder's Kiro Crew gateway: it is the port's one listener, the
CLI's lock probe (`kirocrew gateway-pid --port <port>`) names that same pid as
this home's `gateway.lock` holder, and its command line has a Kiro Crew server
shape. Windows' mandatory lock hides the pid stamped in `gateway.lock`, so there
the probe names the holder from the gateway's own run record for the port
(`run/gateway-<port>.pid` with a matching start token), which gateways of
earlier releases write too. A
proven holder gets a dialog naming its pid, executable path and version, with
**Stop it and restart**, **Use it** (only when the ordinary adopt decision
would reuse it, so not for the other release family) and **Quit**. The stop
re-proves the holder right before acting and requires the same pid and command
line. It then asks that gateway to shut down through its authenticated
`/api/shutdown`, as `kirocrew stop` does, and waits for the port to clear and the
process to exit. Only a gateway that refuses, or is still running after the
wait, has its process tree ended with `taskkill /T /F`, behind the same
command-line check. Then the app starts its own gateway. **Use it** re-proves the holder the same way, then adopts it as a
plain local gateway. Any holder that
is not proven keeps the `foreign-holder` refusal and is never stopped.

A first health check that every loopback address refuses means that no gateway
can be reached there, so the shell does not run lsof or netstat: it reads only
this data folder's `gateway.lock` and starts a gateway. Any other failed check
(a timeout, a server error, one address that did not refuse), and a refusal
while a live process holds that lock, takes the full listener lookup below. A
refusal does not prove that the port is free: a program on another address of
this machine refuses it too, and so does one on Windows whose backlog is full.
If the gateway then exits with a code, the shell looks the holder up once and
the failure dialog names that program.

When nothing answers the first health check but the port is still held, the
shell checks whether the sole listener is a local Kiro Crew gateway for this
app's data folder: `gateway.lock` must name its pid, and that pid must have
`gateway.lock` open. If that gateway keeps failing its health check for 15
seconds, the same dialog offers Stop and restart or Quit. Stop and restart runs
`kirocrew stop --port <port> --expect-pid <pid>` with the pid it proved, never a
raw kill. Right before the signal, the CLI re-reads the listener and this data
folder's `gateway.lock`, and refuses (signalling nothing) unless that pid still
holds both. The signal goes through a pidfd opened before the checks, so it
cannot reach a recycled pid. Only Linux has a pidfd: on macOS the same dialog
instead names the `kirocrew stop --port <port>` command and offers only Quit,
and `--expect-pid` itself refuses wherever no pidfd exists. The shell then waits for the port to clear and starts the bundled
backend. When a service
manager brings the gateway straight back, the shell re-checks the new holder
instead of starting a second one. A failed stop surfaces the start-failure
dialog, naming the pid still holding the port, instead of spawning into it. SSH
forwards, other data folders, unknown owners and Windows keep the existing spawn
path, and a gateway that answers inside the window is reused as before. When
that spawn exits and the owner probe had found a program this app did not
start on the port, the gateway-failure dialog shows the `foreign-holder`
refusal naming that program, not the bare exit code. A spawn killed by a
signal keeps its own message: the port refusal exits with code 1, never by a
signal.

With no gateway to reuse, the shell locates the backend binary via
[`find-bin.js`](../../website/electron/find-bin.js), spawns it as `kirocrew
gateway --no-open`, polls `/api/live`, and loads the dashboard once it is
healthy.

The shell adds no fixed delay to that start:

- The splash (`loading.html`) loads from the moment the window exists, beside the
  port checks and the spawn. A status line sent before it has loaded is held and
  shown when it has. An update that must be applied before the gateway starts
  still runs before both.
- A gateway this app spawned is polled every 25 ms, any other one every 500 ms.
  One probe waits at most 2 seconds, and the splash line changes at most once a
  second.
- The splash fades as soon as it is told to (80 ms, 10 ms under
  `prefers-reduced-motion`) whatever it is showing, and nothing waits for it.
- That fade starts when the app has a token. The token's exchange for a session
  runs beside it, and the dashboard loads as soon as the session exists: the load
  keeps the splash on screen until the new document commits, which is when the
  fade is over. The splash covers every step before the token (the launch hook, the
  mint, an SSH fetch), because past the fade the window is empty until the
  dashboard loads.
- Right before that exchange, the launch closes every connection the app has
  opened so far (`dropEarlyConnections` in `connect-flow.js`). The gateway pins a
  session to the address it signs in from, and `localhost` is two addresses. A
  reconnect leaves connections alone, because other windows have requests out.
- A gateway answers `/api/live` before it publishes the credential the mint
  reads. So `mintLocalTokenAtBoot` (`token-sources.js`) looks for it every 25 ms
  while the gateway this app spawned is starting, for at most one second. Time in
  which that gateway is too busy to answer does not count. A refused credential
  is not sent again until the files change, and one last attempt follows the
  wait. Each attempt makes every check of the ordinary mint.
- On macOS, the page of an everyday launch starts beside the gateway instead of
  after it (`runtime/gateway/early-page.js`). Once this app has spawned the gateway,
  the main view loads the dashboard from what earlier launches left: its service
  worker keeps the document and the HTTP cache the hashed scripts. What the page asks
  the gateway waits in the shell and goes out right after the sign-in, which is the
  same as on every other launch: the session list, the open chat and the fonts at once,
  the rest when they are drawn. Until then the view is hidden, so it takes little
  time from the gateway, and `loading.html` shows in a view of its own above it. That
  view goes when the page has drawn its sessions (`electronAPI.pageDrawn`), or one
  second after the sign-in. A desktop call from such a page waits for the sign-in
  before the shell proves who holds the port, and is refused when the page was given up
  or replaced meanwhile. A `kirocrew://` link waits for it too (`whenGatewayServes`).
- That page runs before anything has proved which gateway answers, so it is only ever
  the page of this app's own gateway. `earlyPageFor` in the store names the version pair
  of the caches (`upgrade-cache.js`), the address, and a digest of the page's text and
  content security policy. It is written five seconds after a dashboard document has
  loaded, when the worker keeps what the gateway serves and the kernel names the
  gateway this app started as the holder of the port. One launch uses it up, and a new
  document of that address in any window removes it, since the worker may keep that one:
  a Remote Crew reached through the same port, or a gateway of another version. So a
  first launch of a version or on another port, a launch that attaches to a running
  gateway and the launch after it, and a source checkout load the page after the sign-in.
- A launch ends the attempt, shows the ordinary splash and loads the page after the
  sign-in when the page is not kept after all, the gateway takes more than six seconds,
  there is no token, the sign-in fails, the launch clears the caches, or the page the
  gateway answers the sign-in with is not the noted one.
- What it is worth: the first session row 0.4 s sooner. The same build with and without
  it, on a Linux machine where the condition in `main.js` was taken out for this: 1.17 s
  against 1.58 s from the click with 20 chats, 1.24 s against 1.62 s with 2,500 (medians
  of 5 everyday starts). It stays macOS only, where its odd launches were tried.

The gateway's stdout and stderr go to `gateway-launch.log`. Off Windows the shell
passes the open log as the child's stdio. On Windows it cannot: Node adds
`CREATE_NO_WINDOW` to a `windowsHide` spawn only when no stdio entry inherits a
descriptor, and without that flag the gateway gets a console of its own, which can
show and take the focus. So on Windows the child gets the log's path in
`KIROCREW_DESKTOP_STDIO_LOG`, and both entry points (`kiro_crew/__main__.py` and
the `kirocrew` console script) re-point descriptors 1 and 2 at that file early
(`kiro_crew/desktop_stdio.py`). Until then its stdout is the null device and its
stderr is a pipe the shell copies into the log, so a traceback from an interpreter
that dies first (a half-written bundle) still reaches the log the
incomplete-bundle check reads. A pipe is not an inherited descriptor, so
`CREATE_NO_WINDOW` still applies, and the re-point closes it, so it never carries
a running gateway. The variable is removed once read, so the gateway's own
children do not inherit it. Those children inherit the gateway's windowless
console, so they open no window either.

`gateway-launch.log` is size-capped the way `chromium.log` is: when the shell is
about to spawn a fresh gateway, just before the new child opens the log, a launch
log over the cap is renamed to `gateway-launch.previous.log` and a fresh one
started, so at most one previous generation is kept on disk. The rotation is
skipped when the shell reuses a gateway that is already running, because that
gateway still holds the log open; only a fresh spawn, whose previous writer has
exited, rotates it. The failure dialogs that show the log's last lines read only
its final 256 KiB, not the whole file.

For a bundled backend, the shell removes inherited `PYTHONPATH` and `PYTHONHOME`
before spawning Python. Windows cleanup also removes mixed-case spellings of
these keys. This keeps a desktop app launched from a development shell from
importing a checkout instead of its packaged backend. Source-tree gateway
launches retain those environment variables for development. The bundled
launcher already uses `-s` to disable user-site imports for the gateway itself;
the shell does not set `PYTHONNOUSERSITE`, which would also disable user-site
dependencies in operator Python, ACP, and MCP child processes. Because the
bundled gateway's environment is what it hands to the operator Python, MCP
server, and cron child processes it spawns, those descendants no longer inherit
a shell-exported `PYTHONPATH` or `PYTHONHOME` either; a child that relied on one
to resolve its imports under the desktop app must set it for itself.

The bundled launchers themselves drop the same two variables, so the scrub also
covers every caller the shell is not: `kirocrew token` or `kirocrew stop` typed
into a development shell, the `~/.local/bin/kirocrew` symlink the gateway
plants, and the AppImage token page's bundled CLI path. The POSIX
`bin/kirocrew` script runs `unset PYTHONPATH PYTHONHOME` before it execs the
bundled `python3.12`; the Windows `bin\kirocrew.cmd` shim runs `set
"PYTHONPATH="` and `set "PYTHONHOME="` under `setlocal`, so an interactive
`cmd` window keeps its own variables after the command returns. Neither uses
`-E`, which would also discard `PYTHONUTF8` and the bytecode settings above.
The shell's own scrub stays as a second guard for the gateway it spawns, and on
Windows it is the only one on that path, because the shell unwraps the `.cmd`
and spawns `python.exe` directly.

Host-runtime discovery stays behind the same main-process ownership boundaries.
The `wsl:detect` handler in
[`ipc-registrar.js`](../../website/electron/ipc-registrar.js) fails closed unless
the sender has the fixed primary origin,
[`window-lifecycle.js`](../../website/electron/window-lifecycle.js) proves that
its window uses a local gateway rather than a configured tunnel, and
[`gateway-supervisor.js`](../../website/electron/gateway-supervisor.js)
positively identifies the primary listener as Kiro Crew or its service. A
manual SSH tunnel, foreign listener, unbound port, or unavailable owner probe is
therefore refused; only then may
[`wsl-detection.js`](../../website/electron/wsl-detection.js) run the trusted
system `wsl.exe` path. Its list contains only WSL2 user distros: Docker Desktop,
Rancher Desktop, and Podman Machine helper distros are removed before the
default distro is chosen.

The project picker's **Open system folder picker…** button rides the same gate.
`window.folderPickAPI` in [`preload.js`](../../website/electron/preload.js) has
two calls. `available()` passes nothing; it
invokes `dashboard:can-pick-folder`, which runs the three checks above and
answers a boolean without opening anything; the picker shows the button only on
`true`, so a browser tab, the PWA and a connection window pointed at a remote
gateway keep the in-app picker alone. `pick(startFolder)` invokes
`dashboard:pick-folder`, which runs the same checks and then opens Electron's own
`dialog.showOpenDialog` parented to the sender's window with fixed
`openDirectory` options. The page can only suggest where the dialog starts: the
project picker sends the folder it lists (else the chat's project folder), the
theme **Browse…** button sends the folder typed in its field, and the App Store's
**Install from Path** folder button sends the path in its box.
[`folder-pick.js`](../../website/electron/folder-pick.js) uses that suggestion
only when it is an absolute path to an existing local directory, refuses a path
that starts with two separators (a network share or a Windows device path)
before looking it up, and otherwise starts in the home folder. The page cannot
choose properties or filters. The dialog is drawn by the main process, so nothing is spawned and the
sandbox is unchanged. It answers the one absolute folder chosen, or `null` for a
cancel or a malformed result, and a second request while a dialog is open
answers `null`; a dialog that fails to open rejects, so the picker can say so
rather than read it as a cancel. The chosen path is never logged. The picker
then lists the folder through `/api/browse-dirs`, the read its path field uses,
and commits it only when that listing succeeds; a refusal, a failed dialog and
a refused gate are each told beside the button.

Settings > WakaTime's **Connect with WakaTime** rides the same gate.
`window.wakatimeConnectAPI.openInBrowser()` takes no argument and invokes
`wakatime:open-in-browser`, which runs the three checks above (a refusal rejects
and opens nothing) and then hands one fixed URL to `shell.openExternal`: the
window's own dashboard origin plus `/settings/usage?view=wakatime`, built in
the main process. It answers `true` when the OS took the URL and `false`, with
one log line, when it did not. The sign-in then finishes in the system browser,
because the WakaTime callback needs the state cookie of the browser that
started it ([wakatime-oauth-read-auth](../architecture/design-notes/wakatime-oauth-read-auth.md)).
The window's navigation guard is unchanged. The Mochi panel's
`mochi-panel:open-dashboard` is the precedent: a no-argument channel, so page
content never names the URL the shell opens. With no bridge the panel shows its
"open this dashboard in a web browser" note; on `false` or a refusal it shows the
same text as an error notice.

A window whose gateway the shell already knows is not on this machine (a
configured Remote Crew on its port, as in the client-only launch with the local
gateway off, or a non-loopback URL) does not ask in the first place. On every
load the preload asks the shell `dashboard:is-remote-gateway`, answered by the
same `isGatewayLocalForWindow` the gate reads, and then withholds every bridge
whose channels that gate refuses: `remoteCrewSetupAPI`,
`gatewayRestartAPI`, `crashReportsAPI`, `wslAPI`, `fileOpenAPI`, `folderPickAPI`,
`wakatimeConnectAPI`, `externalTerminalAPI`, `electronAPI.clearPaneHttpCache` and
`updateAPI.notifyPolicyGoverned`. The SPA treats a missing bridge as it does in
a browser tab, so the crash notice, the Host runtime card, **Open in editor**,
the native folder and terminal controls and first-run's link to a crew on
another machine are absent there, a failed pane reloads without a cache purge,
and that window's gateway never governs this install's updates. A crew
configured or cleared for the port after the window opened applies from that
window's next load. The ask is synchronous, so its listener sits on the
dashboard view's own WebContents before anything loads there and answers on
every path, remote when the store cannot be read; only an explicit local answer
exposes the bridges. The gate stays the authority; the preload only stops the
asking. `remoteCrewPaneAPI` goes the other way: a remote gateway's window is the
one that needs it (the managed tunnel forwards its Remote Crew pane ports, see
the [instances spec](../system-specs/modules/instances.md) §4), so every window
gets it, and `remote-crew:forward-pane-ports` admits only a top frame on the
launch port's dashboard origin. That page names the ports: the shell checks only
that each is a whole port in 1..65535 other than the launch port, takes at most
32 per window, and forwards each from this machine's `127.0.0.1` to the same
port on the crew host's loopback, the forward the pane's own `ssh -L` hint asks
the user to run by hand.
The in-app titlebar menu (Windows, and frameless Linux) rides the same ownership boundary, per action rather
than per channel. `app-menu:items` and `app-menu:execute` in
[`ipc-registrar.js`](../../website/electron/ipc-registrar.js) resolve whether the
sender is the local dashboard through the three checks above — the fixed primary
origin, a window on a local gateway rather than a configured tunnel, and a
positively identified primary listener — and
[`windows-menu-model.js`](../../website/electron/windows-menu-model.js) withholds
only the items that reach outside the sender's own document
(`LOCAL_ONLY_ROLES`, `LOCAL_ONLY_MENU_IDS`, `LOCAL_ONLY_ITEM_IDS`: clipboard
reads and writes, DevTools, and window or app lifecycle). `undo`, `redo` and
`selectall` act on the sender's own document and stay available, so a connection
window keeps a working menu rather than an empty one.

The two channels answer asymmetrically, by design. `app-menu:items` decides only
how a row LOOKS, so it may paint from the last positive verdict that
WebContents earned while a re-probe runs in the background, which keeps opening
the menu off the netstat and PowerShell round trip. `app-menu:execute` never
does: every click re-resolves, joins that same single-flight probe, and refuses
once it finds a foreign holder. The worst a stale paint can produce is one row
drawn enabled that declines on click — and when the probe PROVES a foreign
holder that decline is visible, not silent. `app-menu:execute` is a
request/response `invoke` whose boolean answer is the renderer's only signal
that its rows are stale, so a refusal makes the dashboard refetch the same menu
rather than collapse it. That answer exists only on a shell built with this
gate. An older shell's bridge is still a fire-and-forget `send` that returns
nothing, and the dashboard is served by the gateway it connects to, so a gateway
newer than the shell runs this bundle against that older preload. The renderer
therefore classifies the answer by SHAPE rather than value: a non-thenable
answer is the legacy bridge, whose main process has already taken the command,
and strict `true` is required only of a bridge that acknowledges. Without that
split a shell unable to answer reads as refusing every click, reporting commands
that ran as failed until the shell itself is upgraded. By then the refused click's own probe has revoked the
positive, so the rows come back greyed with the footer that names the reason, in
the popup the user is still looking at.

One refusal greys nothing, deliberately: a probe that comes back INCONCLUSIVE
inside its paint grace refuses the click but keeps the positive, so the refetch
repaints the same enabled rows and no footer appears. Greying them there is
exactly what the grace exists to prevent — a gateway restart would otherwise
strand the local user on a dead-looking menu. The click is still accounted for:
the refusal renders an `ErrorNotice` naming the row that did not run, which is
the only account available while the rows stay live, since the footer cannot
speak for a row no probe has revoked (`errors-use-error-notice` is blocking).
Once the grace lapses, or the probe names a foreign holder, the rows grey and
the footer explains them as well.
A probe that could not NAME a holder — the owner probe itself failing, the port
briefly unbound, or a holder whose command line could not be read — is
inconclusive rather than foreign *for this gate*: it authorizes no menu action,
and it does not grey the local user's rows over a transient failure. That soft
reading governs PAINTING only.

`dev-mode-changed` does not share it. It reads the gate strictly, so an
inconclusive probe refuses the visibility flip exactly as a proven foreign
holder does, and only a proven local owner may flip the row. A probe outcome is
never permission anywhere: the inconclusive mark records a WebContents, not the
document that minted it, so any path reading that mark as a pass hands one
document the verdict of the one before it — which is how a remote document came
to inherit the local user's DevTools row. The paint path is sound because it
reads the same mark to WITHHOLD, where a stale one can only be over-cautious.

What refusing costs is narrower than it looks, and the menu model is what decides
it. `app-menu.js` builds the `devtools-toggle` item with `visible: true`, so the
row is already offered before this channel is ever called, and a refusal leaves
it at that built value rather than hiding it. The dashboard's only caller sends
`true`, once on mount.

So the capability the strict read protects is the reverse of the obvious one. The
channel also accepts `false`, and a remote document allowed through could HIDE
the local user's DevTools row. That is what gating buys here, and it is why an
inconclusive probe must not pass: a probe outcome is not permission.

The residual cost falls on a desktop shell old enough to build that row hidden
and reveal it only on this call. There, a single inconclusive probe at mount
leaves the row hidden for the rest of the session, because the dashboard's sync
has empty deps and never retries and there is no grace window the way the paint
path has one. That state is **permanent wherever the owner probe cannot run at
all**, and not Windows-only: on POSIX hosts `lsofListenPids` rejects on
`ENOENT`/`EACCES` — `resolveLsof` tries absolute candidates then `PATH` — so a
machine with no `lsof` returns `"unknown"` on every call. Windows reaches the
same state through a netstat or PowerShell failure, usually transiently.

It is accepted because it is how every other host-capability channel already
fails closed. Recovering the row on such a shell wants a retrying sync in the
renderer, not a softer gate.

Gates 1 and 2 refuse it as before, and any cross-origin main-frame navigation
invalidates the verdict at once, including one that lands while a probe is still
in flight.

That reading is specific to the app-menu gate, and the three cases are not
interchangeable elsewhere. Where the probe found NOTHING holding the port — it
could not run, or the port was unbound — the boot path still adopts whatever
answers, because no holder was found to be wary of. Where it DID name a pid and
only the command line was unreadable the owner is `unidentified`, and that is
refused alongside a proven `foreign` holder everywhere adoption would disclose a
credential: adopting posts this machine's `.local_secret`, and the `ssh -L`
tunnel this classifier exists to recognise presents exactly that way on a host
where the command-line lookup is broken. Painting a row that later declines
costs the user a greyed click; handing out the secret cannot be taken back.

Identity on Windows is path-bound. The trusted set holds the bundled launcher's
own resolved interpreters plus the executables this app spawned, so a gateway run
from a source checkout's virtualenv is in neither and classifies as a foreign
holder; the main window's `LOCAL_ONLY` rows are withheld on that build.
Resolving a virtualenv back to its base prefix through `pyvenv.cfg` would close
that gap.

Before spawning a **bundled** backend the shell checks that the bundle's Python
stdlib is fully on disk
([`bundle-integrity.js`](../../website/electron/bundle-integrity.js)). A tree can
be incomplete while something else than our installer copies it, or after our
installer was ended in the middle of its switch: a launch then finds
`python.exe` present while late-alphabet stdlib packages are not — the
interpreter then dies on `from urllib.parse import …` reached through
`pathlib`, which reads as a corrupt install rather than an unfinished one. The
check probes stdlib packages spread across the alphabet — via each one's
`__init__.py`, since an extractor creates a directory before filling it and a
top-level `.py` file lands with the early batch — and, when any are missing,
reports "still being installed" through the normal gateway-failure dialog. It
stays silent for the legacy flat layout, which carries no interpreter tree to
verify.

That dialog does not wait for a click. While it is open it re-runs the same
refusal predicate (`launchBlockingBundleParts`, shared with the launcher so the
probe can never be laxer than the refusal) every five seconds, repaints the
remaining-component count in place, and — once every part is on disk — shows
"Installation finished", lingers briefly, and fires its own **Retry**. That is
the very action the button fires, resolved through the same window-closed
handshake, so it re-enters `startGateway()` exactly once by the ordinary path
and introduces no second respawn owner beside `recoverWedgedGateway` or the
liveness monitor. A click always wins over the probe, and the probe stands down
when an update install is dispatched (the updater stops the gateway on purpose)
or the app is quitting. If the probe result has not changed for five minutes,
the moment the dialog's own text tells the user to quit and reopen, the dialog
switches to the "app files missing" copy with the accent on **Quit**, keeps it
until the tree is complete, and keeps probing. Only the pre-spawn refusal arms
it; the reclassified crash below keeps the manual **Retry**, because there the
probe cannot see what is missing and a permanently truncated bundle would
otherwise respawn and crash on every tick.

That pre-spawn check cannot be complete, and does not pretend to be: extraction
order *within* a package is not the app's to control, so `import zoneinfo` can
still fail moments after `zoneinfo/__init__.py` appears. A second, sound check
backstops it. The two are not redundant — the pre-spawn probe is **preventive but
unsound**, the backstop **sound but after-the-fact**, and each covers what the
other cannot. Refusing before `spawn()` keeps a doomed interpreter from running
module-scope work against the live data home (it creates the home and
`.local_secret`, and writes bytecode caches) and from failing in messier ways than
a clean `ModuleNotFoundError` while extraction is still writing underneath it;
the backstop can only ever explain a crash that already happened.

When a spawn dies on a **stdlib** import, the launch log is read and the failure
reclassified as an unfinished install. Two traceback forms are matched, because a
half-written package does not report the obvious one:

- `ModuleNotFoundError: No module named 'urllib'` — the package (or, for a dotted
  name, a submodule of a package that did land) is absent.
- `ImportError: cannot import name '_tzpath' from partially initialized module
  'zoneinfo'` — the package's `__init__.py` arrived before its siblings. This is
  what CPython actually raises in that case, verified against the shipped
  interpreter, and it is precisely the state the pre-spawn probe cannot see.

Three conditions keep it from excusing anything else. Judgement is by the
**top-level package name**, which must be in the stdlib set, so a missing
third-party or first-party module (a genuine packaging defect) is never relabelled.
Only a **bundled** backend qualifies — a user's own install or a `PATH` `kirocrew`
failing on a stdlib import is a broken environment, and "wait for the installer"
would be misleading advice there. And only the **current launch attempt** is read:
the log is append-only across launches, so the text is sliced from the last spawn
marker (`SPAWN_MARKER`, owned by `bundle-integrity.js` and logged by
`gateway-supervisor.js` so writer and reader cannot drift). Without that, an
older traceback could relabel
this attempt's unrelated failure — a `SIGKILL`, or a bound port whose real remedy
is force-stop rather than a bare Retry — and show a reassuring dialog over a live
fault. When the marker has scrolled out of the tail, attribution is unknowable and
the check declines.

**Why not an installer-written completion sentinel?** It looks like the obviously
sounder mechanism — the installer knows exactly when extraction finished, and
`installer.nsh` could write a marker from `customInstall`. It is rejected because
`nsis.perMachine` is `false` and updates run the new version's installer **over the
existing install directory**: after the first update the tree carries a sentinel
written by the *previous* installer, which cannot be told apart from a valid one
while a newer build is still extracting. That is precisely the reported failure (an
update, not a fresh install), so a naive sentinel would assert "complete" during the
exact race it was added to close. A sound version must be version-scoped, rewritten
atomically per install, and compared against the running app's own version. It would
also be Windows-only — the DMG and the Linux packages have no `customInstall` — so
it is an addition on top of the probe, never a replacement for it.

The build enforces the other direction: **`stdlib_probe_gate`** runs after
pruning in both backend build paths and **fails the build** if any probed package
is absent from the tree just built. A probe list that drifts from the shipped
stdlib (a Python bump turning a package back into a module, a rename, or a new
prune) would otherwise refuse *every* launch of a healthy app — a permanent
failure worse than the transient one the gate prevents. Like `resolver_gate` it
needs `node`, and logs a visible SKIP rather than failing when none is on PATH,
so a `node`-less build environment still produces a bundle (unvalidated).

The gateway-hosted dashboard then checks what the default KAS harness needs:
Kiro Crew's own engine (the desktop app carries it) and Kiro Crew's own Kiro
sign-in. On a first run, before setup is finished, a missing one opens the
shared React first-run setup screens in both the desktop shell and the browser
dashboard: they show the sign-in, or the reason the engine cannot start (the
engine download or its error, the sandbox, the agent specs), and let another
configured harness finish setup instead. Outside a locked LTS gateway, an install that finished setup opens the
dashboard even when signed out; sign in again from the Kiro account settings. A
locked LTS build shows only its organization sign-in at startup, with no other
harness to pick; sign in there. kiro-cli is not needed and is not used.
Hosting setup in the gateway provides one implementation and one UI for the
desktop app, local browser, remote browser, Linux, and Windows.

The desktop app adds one exit to that screen for a user who will only use crews
on other machines: **Connect to a crew on another machine** opens the
remote-crew form, and saving it stops the gateway this app started, saves the
crew for the launch port, turns "Run a local gateway" off and reconnects the
main window to the crew, so that crew's own setup runs where its agents will
(`runtime/gateway/remote-switch.js`). The link shows only in the main window and
only while the port's gateway is this app's own child; an adopted gateway is not
the app's to stop. If the gateway does not stop, nothing is saved and the app
keeps using it. The way back is the failure dialog's Start Local Gateway, below.

### A slow gateway is not ended

Two watchers can end a gateway whose event loop is silent: the gateway's own
stall watchdog (`dashboard/loop_watchdog.py`, 25 s) and the app's liveness
monitor (`gateway-liveness.js`, six missed probes, about a minute). Both follow
one deadline, and the gateway sets it. While a silent loop still works
(`dashboard/loop_progress.py`: its callbacks move on, or the running one gets
little CPU), the watchdog moves its alarm, up to 145 s of silence, and writes
the new deadline into the header of its crash-dump file. At six missed probes
the app reads that header for the child it spawned
(`gateway-stall-deadline.js`) and waits until the deadline has passed by 15 s.
Only a probe that timed out waits: a refused connection or a 5xx does not. After
thirty missed probes, about five minutes, the app restarts the gateway anyway.
Without a readable deadline for that child the six probes decide alone. That is
always so on a Windows source install: the app starts the virtual environment's
`kirocrew.exe`, which runs the gateway as a child of its own, so the pid in the
header is not the one the app knows.

### Restart gateway in Settings → About

The desktop app's About card has its own **Restart gateway** row for the
gateway this app runs. After the confirm click the app stops that child with
liveness recovery disarmed, starts a new one through the same respawn owner
every recovery uses, and reconnects the main window to the page it was on
(`runtime/gateway/user-restart.js`, over the `gateway:can-restart` and
`gateway:restart` channels, both behind the local-dashboard gate). It does not
call the gateway's `POST /api/restart`: that replaces the process in place with
`os.execv`, so on macOS and Linux the port is down while the pid stays, and the
liveness monitor reads a rebind slower than its six missed probes as a wedge
and kills it; on Windows the exec starts a new process and exits the old one,
so the app loses its child and no longer stops the gateway on quit. Before it
stops anything the page reads `GET /api/restart`, which restarts nothing: while
work is running it shows the same "Work is still running" dialog, with the work
named, as every other restart control, and the app restarts only on "Restart
anyway" (a "no" is a quiet cancel; a read that fails asks nothing). A 409 (the policy file
cannot be read, so the new gateway would exit) is shown and stops nothing. A restart
through the app ends turns that are mid-reply the way quitting does; they keep
their Resume button.

The row shows only in the main window, connected (liveness armed) to a gateway
this app spawned. An adopted gateway, a remote crew and a connection window get
no row. While the row shows, the gateway-update body a policy-governed install
renders draws no restart control of its own, so the card never shows two; on an
adopted gateway that body keeps its own `POST /api/restart` control. This is the
control `kirocrew restart` names when it refuses a gateway the app supervises.

### When the app's own gateway dies

A gateway this app spawned that crashes or exits with an error while the
dashboard is open is started again at once, through the same respawn owner, and
the main window reconnects without being raised (`restartsAtOnce` and
`restartExitedGateway` in `gateway-supervisor.js`). The start still probes the
port first, so a gateway that took it meanwhile is adopted, not doubled. A clean
exit, `SIGTERM` or `SIGINT` is a stop somebody asked for, and a gateway that dies
again within a minute of such a restart may keep dying: both are left to the
liveness monitor's six missed probes. An exit during a quit, an update install,
the switch to a remote crew or Settings' restart starts nothing here.

### The gateway-failure dialog

When this launch ends with no usable gateway, the shell shows one dialog
(`gateway-wait.js` renders it; the supervisor's start-failure record decides
the state). It always offers **Retry**, plus the actions the state allows. While
the app waits for the gateway, the splash counts toward the deadline ("Waiting for gateway… 12s of
120s"). A timeout on a gateway this app spawned and whose process is still
running is titled "gateway is not answering" and points at the launch log;
its Retry keeps that process and waits again. The wait goes on after the dashboard has
loaded in the main window (`watchStart` in `connect-flow.js`), because a gateway shows its page
before its start is over, and the page cannot say how that start ends: the shell asks
`/api/ready` once a second until it answers 200. When the gateway this app spawned exits before
that, the dialog says so, with the exit and the launch log, as it does before the page: nothing
starts that gateway again by itself. At the same deadline, or 15 seconds after the page loaded if
that is later, the dialog says "gateway did not finish starting". Only a gateway whose start is
over, or one another program started that no longer says it is starting, gets the liveness monitor
and the restart at once above. A later connect of the window waits for itself. A gateway that
answers `/api/live`
and is gone before the dashboard loads does not leave a blank window: when the
load fails, the splash returns and the wait runs again, which ends at once on
this dialog when the gateway this app spawned has exited. The actions:

- **Add Remote Crew** / **Edit Remote Crew** opens the remote-crew form
  (`runtime/gateway/remote-crew-prompt.js`) to save or correct the crew this
  port reaches. Saving it is what makes a forwarded port adoptable next launch.
- **Start Local Gateway** is the in-app way back from the "Run a local gateway"
  opt-out ([remote-and-mobile](../guides/remote-and-mobile.md)), whose settings
  page is served by the gateway that is not running. It turns the setting back
  on. On this launch's own port it starts the gateway in place; on a port a
  recorded crew uses it re-execs the app with a free, crew-free fallback port
  pinned, because a gateway bound there would shadow that crew.

On Windows and Linux the dialog stays above the window it is about without
disabling it, so that window's **Close window** still works while the dialog
waits (`runtime/gateway/failure-dialog.js`). On macOS it is a sheet on that
window, which blocks the window until the dialog is answered.

Where the dialog shows the launch log, the tail opens folded under **Show
launch log**, and **Reveal Log** still opens the file. The tail
carries internal identifiers and boot diagnostics, so the first view is the
title, the message and the actions. Unfolding it grows the window to fit the
log pane, and never shrinks a window the user made taller.

The dialog also explains the refusals that leave this launch without a local
gateway:

- **`crew-configured`**: the local gateway is on, but a recorded crew owns this
  port, so the shell does not bind it. Start Local Gateway re-execs on a free
  port when the app can relaunch itself; otherwise the dialog names the
  terminal route (`KIROCREW_PORT` set to a port with no remote host).
- **`foreign-holder`**: a program this app did not start serves the port and no
  crew is recorded for it. The remedies are Add Remote Crew, or quitting that
  program and retrying; Start Local Gateway is not offered. The dialog names
  each process the owner probe found holding the port, by pid and command (cut
  to 120 characters), and the command that ends them: `kill -TERM <pid>`, or
  `taskkill /PID <pid> /F` on Windows. An SSH tunnel left running from an
  earlier connection, for example across a VPN reconnect, is one such holder. A
  holder whose command could not be read (its `ps` or Windows process query
  failed or ran out of time) is named by pid as unread, not as a program
  identified as someone else's; it is still refused, because adopting a holder
  no one identified would post this machine's local secret to it. This is the
  one refusal that shows the launch log and Reveal Log, because this launch
  wrote the holder's pid and command there. A holder that does not answer
  reaches this refusal too, once the gateway this launch spawned past it exits.

After a Start Local Gateway click, the record names the outcome so the next
dialog describes it: the restarted copy never served a gateway (offered again),
the fallback port was already busy (free it, then click again), or the new
gateway answered but its port holder could not be identified (the app stops it;
the terminal route is named instead of the button).

A restart through a fresh copy gives that copy the single-instance lock
(`runtime/gateway/successor-handoff.js`). When it fails, the app stops the copy
and asks for the lock back at once. If another instance still holds it, the app
asks again each time a copy it started exits, until it has the lock, so the next
launch focuses this window. It does not ask while it quits, or while a newer
restart is still running, whose copy needs the lock.

### Crash diagnostics

The shell keeps its own crash ledger beside `gateway-launch.log` in the app's
logs directory (`runtime/crash/`, driven by `crash-collector.js`). The scan runs
lazily, the first time the dashboard's crash notice asks for it. A refused ask
runs no scan, and the notice asks again after 15 s, 45 s, 2, 5 and 10 minutes,
then stops. It reads the Crashpad dump directory (`app.getPath("crashDumps")`)
and, on macOS, the user's `.ips` diagnostic reports:

- `crashes.log` records each new crash of this app, capped at 500 lines. A
  snapshot Crashpad took of this app while it kept running (exception code `0`,
  or `0x517a7ed` on Windows) is not a crash: it gets no line and no notice, and
  is deleted.
- `crashes-seen.json` acknowledges each artifact once, so a crash is reported
  once rather than on every launch, capped at 2000 keys.
- At most 25 unseen artifacts are inspected per app session, and a dump that
  reads short or unreadable on three consecutive scans is aged out.
- A minidump proven to belong to another process (a child that inherited the
  Crashpad handler) is acknowledged and deleted, since nothing else prunes it.
  Unreadable dumps, Electron-shaped strangers and this app's own crash dumps
  are never deleted.
- Minidumps that reached `crashes-seen.json` without that check (every scan
  writes off unread a dump older than the launch that first armed the
  collector) are swept: each is opened once more,
  oldest first, within what the fresh artifacts leave of the same 25-file
  budget, and deleted on the same proof. The state file lists them as swept,
  so none is opened again.

### Native window chrome

The dashboard's 42px top bar is also the window titlebar on macOS and Windows.
macOS insets the native traffic lights on the left. Windows uses Electron's
title-bar overlay to retain native minimize/maximize/close controls on the right.
The application menu rests as a compact hamburger on the left. Opening it shows
the File submenu and expands File/Edit/View/Connection/Window/Help inline;
hovering another label replaces the submenu without ending the menu session.
Escape, an outside click, selecting a command, or moving focus to another window
closes the popup and collapses the labels back to the hamburger. The menu surface
uses the dashboard theme because native Windows popups capture window input and
cannot support hover switching; a narrow IPC bridge keeps command execution and
standard Electron roles in the main process.
File > Exit (Quit on Linux) carries `CommandOrControl+Q` itself
(`app-menu.js`): Electron's `quit` role gives that chord on every platform but
Windows, so Ctrl+Q quits on both and the titlebar menu shows it beside Exit. The
key goes through Electron's native accelerator dispatch, not the `app-menu:*`
IPC, and runs the same `quit` role as a click; macOS keeps the role's own Cmd+Q.
The View submenu's **Toggle Focus Mode** flips focus mode from the native menu,
which is the way out that stays visible once focus mode has hidden the
dashboard's own top-bar toggle; it is a plain item (no check mark, no
accelerator) because the state and its rebindable chord live in the renderer.
While focus mode hides the top bar and the nav rail they are `inert` and
`aria-hidden`: off screen, out of the Tab order and out of the accessibility
tree together, so a keyboard or screen-reader user never lands on an invisible
control. Hovering an edge still peeks them; the keyboard path to a header or
rail control is to leave focus mode first, with the toggle chord (Alt+Shift+M
by default, rebindable on the shortcuts page) or this View menu item. While
keyboard shortcuts are switched off the chord is dead, so the hidden chrome
is not made inert and Tab still reveals it.
The View submenu also holds a **Content Text Size** ladder of three radio items,
Small, Medium and Large (12, 16 and 20 px; `text-size.js:TEXT_SIZE_TIERS`). A pick
sets Chromium's default font size in every open dashboard window at once
(`runtime/window/chrome.js:setFontSize`) and is saved as
`displayPreferences.fontSize`, which seeds each new window's `defaultFontSize`.
Only text whose CSS gives it no size, or a size in rem, moves; text pinned in px,
spacing, the built-in terminal and the embedded browser panel stay as they are.
A stored value that is not on the ladder is left in place and read as 16 px.
The system-wide summon hotkey (`global-hotkey.js`) is set, changed or cleared
in Settings → Shortcuts: the row records the next chord and the shell binds it
at once over IPC (`setGlobalHotkey`), with no restart. It is stored as
`globalHotkey` in the desktop store; a fresh install starts with it off (`""`),
and a chord that cannot be bound falls back to the platform default
(Cmd+Shift+K on macOS, Alt+Shift+K elsewhere).
When a remote crew is connected, the instance switcher shares the same bounded
left region as the menu: it is a single trigger naming the crew on screen (see
InstanceTabBar's SwitcherMenu), not a row of per-crew tabs, so it costs constant
width whether the menu is collapsed to a hamburger or expanded to full labels.
The centered command palette yields that region rather than the reverse — the
correct priority while the menu is open is labels > instance status > an idle
search affordance — and the palette remains reachable through its keyboard
shortcut even while hidden.
The command-palette trigger is positioned from the window midpoint rather than
the remaining flex space, so asymmetric menu and status controls do not shift it.
A framed Linux window retains the window manager's native frame and menu bar. A
frameless Linux window (a Wayland compositor that prefers client-side
decorations) has no menu bar, so it shows the same hamburger menu, but only when
the shell's preload sets `linuxAppMenu`; an older shell omits the flag and the
trigger stays off.

In macOS native fullscreen AppKit owns the top strip (pointing at it slides the
menu bar down), so the dashboard pads the app frame (`data-testid="app-frame"`)
down by `round(24 / zoomFactor)` CSS px (`MAC_FULLSCREEN_TOP_RESERVE_PX` in
`website/src/lib/electron.ts`), which keeps the header clickable below that
strip.

#### The frameless window-drag band

On every frameless platform (`IS_MAC || IS_WIN || LINUX_FRAMELESS`),
[`window-lifecycle.js`](../../website/electron/window-lifecycle.js) injects a
42px `-webkit-app-region: drag` band, `#electron-drag-bar`, as the FIRST child
of `<body>`, plus a document-wide exemption list marking
`a, button, input, select, textarea, [role="button"], [tabindex], iframe` as
`no-drag`. The band spans the full width on macOS and stops short of the caption
controls elsewhere: 138px from the right on Windows, 108px on frameless Linux.
That inset is load-bearing rather than cosmetic, because a drag rectangle over
Close moves the window instead of closing it. `body.mc-focus-mode` collapses the
band to `0` and `body.mc-focus-mode.mc-focus-chrome` restores it, so the band
exists exactly when a header does.

Two properties of it are easy to break by accident.

**The band is prepended, and a later rectangle overrides an earlier one.**
Electron accumulates the window's draggable region from element rectangles,
unioning the `drag` ones and subtracting the `no-drag` ones in the order the
renderer reports them, so the last rectangle over a pixel decides. The band goes
at the front of the body so the app's own exemptions come after it and subtract
from it; at the end it would re-add the whole strip on top of all of them. Two
in-tree notes record that ordering from real windows: `.host-drag-strip`
elements rendered after a remote pane's iframe re-add drag where the iframe's
blanket `no-drag` took it away (`InstancesViewport`), and a full-width `drag`
block following a `no-drag` button swallowed that button's lower half in the
Crew Companion's old in-tree panel card (removed in #60619; the panel now ships
from the app's own repository). Chromium contracts none of this, which is why the
check below is manual.

**The exemption list is document-wide on purpose.** `app-region` is resolved
geometrically rather than by DOM containment, so a control anywhere in the page
that merely overlaps the band needs `no-drag` to stay clickable. A list scoped
to the bar's own subtree could not express that.

Plain text is not exempt, so text under the band is unselectable and shows an
arrow cursor. That is the deliberate half of the trade, and the failure on the
other side is a window that cannot be moved. No conversation text is under the
band in practice: docked, the band covers the top bar;
in focus mode without chrome it is `0`; with the chrome peeked the transcript
scroller carries `tabIndex={-1}`
([`TranscriptScrollShell.tsx`](../../website/src/pages/chat/TranscriptScrollShell.tsx)),
matches the exemption list, and subtracts its own column from the band. So
widening the exemption to text, or narrowing the band's reach, would spend
draggability on text the band does not cover.
[`shell-contract.test.js`](../../website/electron/test/shell-contract.test.js)
pins the five parts a change could silently drop: the 42px height, the
per-platform right inset, the focus-mode collapse, the prepend, and `[tabindex]`
together with the scroller attribute it keys on.

The band costs one more thing: a native `title` tooltip never paints over it,
even on an exempt control whose hover and click still work. So a hint on a
control the band covers is an in-page bubble
([`HoverTip`](../../website/src/components/HoverTip.tsx)), not a `title`. A
browser tab shows a `title` normally, so only a native window shows the
difference.

**On macOS, Windows and frameless Linux the band alone cannot keep the bar draggable.** Because
the band is prepended, every later `no-drag` rectangle that reaches into it
wins, including ones nobody can see there: a theme pack's decoration iframes
(the exemption list covers every `iframe`, and a pack's top-bar strip and
full-window overlays sit at `top: 0`) and transcript content scrolled up under
the glass header (inside the `tabIndex={-1}` scroller, and taken from layout
without clipping to it). On Windows the header's own `drag` rule loses to the
same rectangles, since they come after it. Either one leaves the bar unable to
move or zoom the window. So whenever the local header is on screen, docked or
peeked in focus mode, `App.tsx` also renders `.host-drag-strip` divs over the
band's control-free gaps, painted after everything else. On Windows the band
they cover stops at the zoom-aware `--mc-win-drag-reserve` (falling back to
`WIN_CAPTION_OVERLAY_WIDTH`), and on frameless Linux at
`LINUX_CAPTION_CONTROLS_WIDTH` (108px, the band's own inset), so no strip
reaches the caption buttons. Being last, a strip would also turn any other surface's
control in the band into a window drag (the phone nav drawer, the image
viewer's toolbar, an in-place notice), so the gaps come from
`computeTitleBandDragGaps` in
[`dragGaps.ts`](../../website/src/lib/dragGaps.ts): it pads every visible
control whose box reaches into the band, anywhere in the document, and leaves
out only transcript content scrolled up past the top of `#main-content`, the
clipped content the strips exist to cover. A container that `[tabindex]`
matches is not a control: an ancestor of the header or of `#main-content`, and
a `tabindex="-1"` focus container with no `role` that holds controls (the main
landmark, which starts inside the band in focus mode, and the scroller) are
skipped, while the controls inside them still count. `observeHeaderLayout` re-measures on
every header reflow and `observeDocumentLayout` once per frame after any other
document change, so a control that appears later is never left under a stale
strip.

#### Focus mode: verify these seams after an Electron or Radix bump

Focus mode (hide the shell chrome behind hover) rests on five mechanisms that
key on behavior no API contract guarantees, and each fails **silently** — the
unit tests mock these seams, so a broken one still passes CI and only manual
macOS testing catches it. Run this short checklist whenever you bump Electron or
Radix (`website/electron/package.json`, `@radix-ui/*` in `website/package.json`):

1. **Toggle focus mode, then drag the revealed header to move the window.**
   Exercises the drag-region re-send in
   [`website/electron/focus-chrome.js`](../../website/electron/focus-chrome.js):
   Electron's `setWindowButtonVisibility` mutates the window styleMask and drops
   the renderer's declared `-webkit-app-region:drag` regions, so the renderer
   re-declares them by briefly adding a 1px drag element. If a bump changes when
   Chromium re-sends the region set, the revealed header selects text instead of
   moving the window.
2. **Peek the header, then move the pointer down into the content.** The header
   should close. Peek the rail, then move the pointer right past the rail track —
   it should close too. Exercises the **positional** close in
   [`website/src/shell/focus/focusChrome.ts`](../../website/src/shell/focus/focusChrome.ts) (`departWhen: clientY > topReservePx + 48`
   for the top peek, where `topReservePx` is the macOS-fullscreen offset and `0`
   otherwise; `clientX > railWidth + 12` for the rail, where the rail width
   follows its collapse toggle): the revealed header doubles
   as the drag surface and a drag region eats pointer events before hit-testing,
   so the close is driven by pointer position, not by `mouseleave`. Only one
   overlay is revealed at a time. If a bump
   changes hover/pointer-event delivery, the peek sticks open or never opens.
3. **Peek the header, then open the instance switcher.** The header must stay on
   screen while the switcher menu is open. Exercises the header-pin heuristic in
   [`website/src/shell/focus/focusChrome.ts`](../../website/src/shell/focus/focusChrome.ts): Radix portals the menu to
   `document.body`, so the pin rides on a `[aria-haspopup][aria-expanded="true"]`
   query against the header rather than DOM containment. If a Radix bump changes
   the ARIA a trigger emits (`aria-haspopup` absent, or `aria-expanded="true"`
   emitted by default with nothing open), the header either slides away under the
   open menu or pins permanently from first paint.
4. **Peek the header, then try to select conversation text in the top 42px, and
   try to drag the window from that same strip.** Exercises the drag band
   described above: peeked, it is 42px again, and the transcript scroller's
   `tabIndex={-1}` is what subtracts it over the conversation. Text there should
   select with an I-beam cursor, and the peeked header's own empty regions should
   still move the window. If a bump changes the order in which Chromium reports
   app-region rectangles, one of those two stops working: either the top strip of
   the conversation goes dead and shows an arrow cursor, or the header no longer
   drags. A headless display cannot answer this one, because the region set is
   resolved by the window rather than by the page. While the header is out, also
   hover a top-bar control such as the focus-mode toggle: its hint should open
   under it.
5. **Slam the pointer out through the top edge to reveal the header, park it
   just outside the window, then move it well away.** The header should stay
   while the pointer is parked and close once it travels away. Exercises the
   cursor-distance dismissal in
   [`website/electron/focus-cursor.js`](../../website/electron/focus-cursor.js):
   off-window the renderer gets no mouse events, so the main process polls
   `screen.getCursorScreenPoint()` and reports through the preload
   `watchCursorAway` bridge (embedded instance panes relay it with the
   `mc-cursor-away` messages, `website/src/lib/cursorAway.ts`). If a bump
   changes cursor-point or window-bounds reporting, an edge-summoned overlay
   either never dismisses or closes the moment it opens.

### `find-bin.js` — locating the binary

`findKirocrewBin()` checks well-known paths in order and returns the first
executable it finds, falling back to bare `kirocrew` on `PATH` (refused for a
packaged Windows app, step 5). The running
process's CPU architecture (`process.arch`, injected as a parameter) selects
the matching backend in a universal app:

1. `<resourcesPath>/backend-dist/kirocrew-backend-<arch>/bin/kirocrew`, then
   `<__dirname>/…` — the arch-suffixed PBS backend inside a **universal**
   packaged `.app` (or unpackaged in development), where `<arch>` is `arm64`
   or `x64` per `process.arch` (a fat Electron shell runs as exactly one
   slice, so `process.arch` is the native arch of the Mac — Apple Silicon
   loads `kirocrew-backend-arm64/`, Intel loads `kirocrew-backend-x64/`).
   Ranked above the unsuffixed layout so a universal bundle never falls back
   to a wrong-arch tree; per-arch bundles don't ship these dirs, so the
   probes miss and fall through.
2. `<resourcesPath>/backend-dist/kirocrew-backend/bin/kirocrew`, then
   `<__dirname>/…` — the unsuffixed fallback: the bundled PBS backend inside
   a **per-arch** packaged `.app` (or unpackaged in development).
3. `<__dirname>/../bin/kirocrew`
4. Well-known install paths under `$HOME` (e.g. `~/.local/bin/kirocrew`,
   `~/.kirocrew-app/.venv/bin/kirocrew`).
5. Bare `"kirocrew"` (resolved via `PATH`). A **packaged Windows** app refuses
   to spawn this fallback (`isPathFallback`, checked in
   `gateway-supervisor.js`): it means the bundled backend tree is gone, as an
   install manager leaves it mid-update, and what `PATH` names is not this app's
   backend. The launch shows the "installation still finishing" dialog instead,
   whose probe re-runs this resolution and starts the backend once a probed path
   is back. When the refusal follows a stale-asset re-resolve, the tree the app
   was running from was removed and nothing is installing, so the same dialog
   says the app files were removed and asks the user to quit and reopen the
   app (or reinstall), with the accent on Quit, and the splash behind it says
   the same; the probe stays armed without the copy promising it. This holds
   across a Retry
   and clears once a launcher resolves to a real backend. The pruned copy stays
   until the probe finds a complete tree, which paints the usual completion
   frame and starts the backend.
   Unpackaged (source checkout) launches keep the `PATH` fallback.

The function is pure — `fs`, `os`, `path`, `process.resourcesPath`,
`__dirname`, and the arch are injected — so both arch branches are
unit-testable without mocking globals.

### `gateway-supervisor.js` — owning the gateway lifecycle

The supervisor keeps every piece of gateway state in its own closure — the
child, its ownership classification, the start-failure record, the liveness
monitor and the update handoff — together with the spawn site, the port
occupancy and identity probes, the launch and connect flows, and the choice of
liveness recovery. It composes the owners under `runtime/gateway/` and hands
each only the host modules and state getters it reads, plus a setter for each
state slot it changes: `launch-preflight.js` (which backend binary to run,
whether the bundle is complete, the project directory, the AppImage sandbox
advice, the launchd `PATH`, and whether the app can relaunch itself),
`port-holders.js` (the lsof/ps/netstat probes, the macOS launchd job check,
trusted Windows gateway commands, the incumbent snapshot and exit wait, and
force-stop), `family-takeover.js` (quitting the other release family's app, or
stopping its gateway that outlived it), `token-sources.js` (the local-secret
mint and the SSH token fetch), `remote-crew-prompt.js` (the failure dialog's
remote-crew form), `home-lock.js` (whether a pid holds this data folder's
`gateway.lock`, the CLI's pid-pinned stop, its port stop of a gateway nothing
restarts and its `gateway-pid` lock probe), `holder-decision.js` (what a launch does
about a gateway already on its port), `successor-handoff.js` (restarting the
app through a successor whose gateway must finish its start first, whether the failure dialog may
offer Start Local Gateway, and the HTTP identity, responder and readiness
probes), `failure-dialog.js` (the gateway-failure and restart-required dialogs
and the reveal before them and the token prompt), `shutdown.js` (the
graceful, pre-update and tree-kill stops), `reconnect.js` (the liveness
recoveries that reconnect to an external or adopted gateway instead of killing
it), and `user-restart.js` (Settings → About's Restart gateway).

The incumbent snapshot (`snapshotGatewayPortPids`) names the port's listener
pids, or `null` when it cannot. Its callers refuse on `null`, among them the
proven Windows home-gateway check in `holder-decision.js` and the manual-quit
takeover in `family-takeover.js`. On Windows it therefore runs `netstat -ano`
through `windowsListenPidsRetrying` with two attempts of 5 s each, so one slow
or failed run does not decide; a run that names no listener is not retried, and
two failed runs still give `null`. A row is the listener's when its foreign port is
0, whatever host stands before it. The Windows owner probe
(`probeGatewayPortOwner`) reads the listener the same way
(`winListenPidsRetrying`), because the restart hand-over's successor check and
the host-capability IPC gate refuse when it answers `unknown`; two failed runs
still answer `unknown`. The local-token mint in `token-sources.js`
reads the port through `mintPortPids`: on Windows that is its own two attempts
of 5 s, which reject with how the last one failed. On macOS it first asks lsof
about the app's own child alone, because that pid settles the mint whoever else
listens and one process is several times faster to read than all of them; if the
child is not the listener it is this snapshot. On Linux it is this snapshot at
once: `lsof -p` slows down with the open-file limit there and gets no answer in
time when that limit is unbounded, as it is in many containers.

- Ensures `KIROCREW_HOME` (default `~/.kiro/crew`, overridable via the
  `KIROCREW_HOME` env var) exists, then spawns the backend with
  `["gateway", "--no-open"]`. If a real pre-move `~/.kirocrew` directory exists,
  the shell reads its startup config first while the backend performs the
  one-time migration; token lookup then falls through to the canonical home.
  A clean install never creates the legacy directory.
- Honors the **`KIROCREW_PORT`** env var for the dashboard port when it is a
  selectable port (`1–65535` except `80`, whose URL drops its port); an invalid
  value is logged as a warning and treated as unset. Unset, the port comes from
  `selectLaunchPort` (`host-config.js`), run after the legacy `remoteHost`
  setting is migrated into `remoteHosts`: with the local gateway off it takes a
  `dashboard.url` port that names a recorded crew, else the recorded crew's
  port; otherwise the `dashboard.url` port, else `5476`. `BACKEND_URL` / health
  checks target that port.
- Sets `KIROCREW_PROJECT_DIR` to the packaged tree that contains `agents/` and
  `skills/`. POSIX builds use the Electron app's parent; Windows probes one and
  two levels above the Electron sources and takes the first tree carrying both
  directories.
- On every desktop platform, pins `PYTHONUTF8=1` and
  `PYTHONIOENCODING=utf-8:backslashreplace` at the Electron-to-Gateway spawn
  boundary. This applies before CPython constructs redirected stdout/stderr and
  is inherited by the Gateway's `os.execv` successor plus its MCP/session
  children. Consequently the initial launch, Tailnet/explicit restart, update
  re-exec, and Electron liveness respawn all use the same UTF-8
  contract instead of falling back to the Windows ANSI code page or an
  incompatible inherited POSIX encoding override.
- Leaves the inherited child `PATH` unchanged on Linux and Windows. A
  GUI-launched macOS app appends only the user launchd domain's additions, after
  the inherited entries, so an existing resolution cannot be shadowed. The
  gateway prerequisite service also probes supported Kiro CLI locations
  independently — including the Windows per-user install at
  `%LOCALAPPDATA%\Kiro-Cli` — so an already-running gateway does not depend on
  inheriting an installer-updated `PATH`.
- [`window-lifecycle.js`](../../website/electron/window-lifecycle.js) hides the
  app to the tray on window close, or quits through the same path as the Quit
  menu item when the user chose that (`closeAction` in the app's own config,
  decided by [`close-action.js`](../../website/electron/close-action.js)), shows
  a one-time notice on the first such hide and words the tray quit item so it
  names the background sessions that stop with a gateway the app started,
  rebuilt whenever the supervisor's spawned child starts or goes away (both in
  [`close-hide-notice.js`](../../website/electron/close-hide-notice.js)), and
  creates or removes the tray icon to match `showTrayIcon` (decided by
  [`tray-icon.js`](../../website/electron/tray-icon.js), which keeps the icon on
  Windows and Linux while the close button hides the window), and hides a
  minimized main window to the tray when `minimizeToTray` is on (decided by
  [`minimize-to-tray.js`](../../website/electron/minimize-to-tray.js): never on
  macOS, on Linux only when the session bus has a StatusNotifier tray host, and
  only while the tray icon shows); the composition root delegates quit-time
  gateway teardown to the supervisor, which performs the graceful shutdown and
  signal escalation contract. On POSIX,
  [`gateway-stop.js`](../../website/electron/gateway-stop.js) lists the child's
  descendants before its SIGTERM, so a gateway a launcher shim forked is not
  orphaned: after the child exits, each listed pid that is still a
  `kirocrew gateway` command gets SIGTERM, then SIGKILL after a grace window.
  Identity is re-read before each signal, so a recycled pid or a `kirocrew mcp-*`
  child is never signalled.
- Windows shutdown, restart and sign-out end the app without a quit: Electron
  emits `session-end` on the main window and never `before-quit`. So that the
  gateway still gets its graceful stop,
  [`session-end-stop.js`](../../website/electron/session-end-stop.js) listens for
  `session-end` on every main window the app builds (win32 only) and starts the
  same fire-and-forget stop a tray quit makes, with no user stop and no restart.
  The launch log then reads `session end: Windows is ending the session;
  stopping the gateway` before `Stopping gateway gracefully...`. The stop is
  started early, not awaited: the session end is not held. From then on the app
  counts as quitting and as an OS session end, so the supervisor starts no new
  gateway and no update command runs. Whichever of the session end and the quit
  stops the gateway first owns the stop, so the other adds no second
  `/api/shutdown`. Pinned by
  `website/electron/test/session-end-gateway-stop.test.js`.
- On macOS and Windows a quit that puts in an update opens the app again, behind the other
  windows when it was a plain quit ([release.md](release.md), "On macOS every quit that puts
  in an update opens the app again" and "Two Windows details do not generalise"). To the
  gateway that quit stays a user stop, so the YOLO and chat trust it keeps end with it, and
  the connection windows are not reopened. The app that comes back starts its gateway as at
  any start.
- The liveness monitor's wedge kill (`killGatewayProcessTree` in
  `runtime/gateway/shutdown.js`) runs `taskkill /T /F` on Windows on the
  gateway child this app spawned without reading its command line first: the
  child is still alive and the app holds its handle, so its pid cannot have
  been reused, and a read that times out on a busy machine must not shrink the
  tree kill to the parent alone. The graceful stop (quit, update) ends the same
  child the same way, within 5 seconds. Neither runs for a child that has an
  exit code or a signal code. Every other Windows kill (a port holder, an
  adopted gateway) still goes through
  `windowsTaskkill`, which refuses unless the command line is trusted. When the
  graceful stop's tree kill rejects, the launch log gets `gateway tree kill
  failed for pid=<pid>: <code>; falling back to a single-pid kill` before that
  kill, which can leave the gateway's children running. `<code>` is taskkill's
  exit code, its spawn error code, the signal its own 5 second bound sent, or
  `refused` when the kill was refused before running taskkill; never the
  error's message, which carries taskkill's path and output. Pinned by
  `website/electron/test/gateway-stop.test.js` and
  `website/electron/test/wedge-tree-kill.test.js`.
- When the other release family's app (Kiro Crew vs Kiro Crew Nightly) holds the
  port, macOS
  offers **Quit <other> & Continue**. When the holder is that family's macOS
  orphan (a gateway that outlived its app, see
  [How the app finds and launches the backend](#how-the-app-finds-and-launches-the-backend)),
  quitting the app would free nothing, so the prompt offers **Stop and
  continue** instead, which runs the same proven `kirocrew stop --port <port>`
  as the older-gateway replacement. Other platforms cannot quit that app for
  the user, so `runtime/gateway/family-takeover.js` asks the user to quit it and
  offers **I quit it — Retry** / **Cancel** for up to three rounds, then cancels
  the launch. It refuses up front when the incumbent's PIDs cannot be captured,
  so a respawn cannot race `gateway.lock`.
- After the gateway answers and before the dashboard first loads,
  `upgrade-cache.js` (`clearCacheOnUpgrade`) clears the renderer's HTTP cache,
  service workers and cache storage once per app+gateway version pair (store key
  `lastCacheVersion`). The launch's connect runs it as its `beforeNavigate` hook,
  so the dashboard loads once. A failed clear leaves the pair unrecorded, so the
  next launch retries. The boot waits at most 60 seconds for the clear
  (`UPGRADE_CACHE_CLEAR_TIMEOUT_MS`). A session call that never returns (another
  app process holding the disk cache is one suspected cause) logs
  `upgrade cache: clear timed out ... waiting on <call>`, leaves the pair
  unrecorded and loads the dashboard. A call that returns after that starts no
  further call and records nothing, though it may still finish clearing while
  the dashboard runs; its outcome is logged on a line of its own.
  A clear marks a first or upgraded launch, and `/api/live`
  answers before a new gateway has published the credential the sign-in reads (a
  staged start holds the answer until then): a
  dashboard loaded then is signed in as nobody and shows "Sign in again to
  continue". So after a clear, the hook also waits while `/api/ready` reports the
  gateway is still starting, for up to 15 seconds (`waitWhileGatewayStarts` in
  `gateway-wait.js`). In a home with saved chats the wait ends before the start
  does, at `page_ready: true` in that answer (`classifyFirstLoadReadiness` in
  `instance-guard.js`; the field is described under
  [liveness and readiness probes](../system-specs/modules/dashboard-token-auth.md#liveness--readiness-probes-rec-6)):
  the credential is published by then, and the page lists the chats while they are
  restored. A new home has no chats, so its first load waits for ready. The launch
  log names what ended the wait (`first load: gateway page-ready after <n> ms`).
- A renderer-recovery reload
  ([`renderer-recovery.js`](../../website/electron/renderer-recovery.js)) adds
  `?safe=1` to the dashboard URL, and the token retry keeps it. The SPA strips it
  before routing (`website/src/lib/safeReload.ts`) and skips the first chat
  auto-open, so a chat that crashes the renderer is not reopened on every reload.
  If the app recovers to the dashboard without the chat you had open, that is
  this guard; open the chat again from the sidebar.
- On macOS, leaving native fullscreen is an asynchronous AppKit transition that
  can stall: the Space switches back and the real window is re-ordered in, but
  the full-display snapshot overlay AppKit animates during the exit stays on
  screen and `leave-full-screen` never fires. The overlay is not one of the
  shell's windows (no traffic lights, cannot be moved or resized, covers every
  other app), and hiding the real window underneath it leaves the user with only
  the overlay. Two guards in the shell handle this:
  [`hide-to-tray.js`](../../website/electron/hide-to-tray.js) waits for
  `leave-full-screen` plus a short settle and then hides the **application**;
  if the event never comes, its backstop takes the same app-level path. In both
  cases `app.hide()` can order the overlay out together with the real window,
  whereas `win.hide()` would leave the overlay behind;
  [`fullscreen-transition-watch.js`](../../website/electron/fullscreen-transition-watch.js)
  watches every transition from its first `resize` and, when an exit has not
  completed after four seconds, logs `fullscreen: exit transition did not
  complete` to `gateway-launch.log` and cycles `app.hide()` / `app.show()`,
  which clears the overlay and restores the real window at its normal frame.
  Both terminal fullscreen events are journaled (`fullscreen: entered` /
  `fullscreen: left`) so a stalled transition is legible after the fact.
- The same overlay is reachable without any stall, and that route is the common
  one: AppKit does **not** queue a fullscreen toggle issued while one of its own
  transitions is animating. It abandons the running transition, leaving that
  transition's overlay orphaned on screen while every terminal event still
  arrives normally, so no missing-event detector can see it. Its completion
  callback is not the all-clear either — measured on macOS 26,
  `enter-full-screen` lands well before the Space animation ends, and a close
  issued after it still orphaned an overlay in roughly a third of runs (and the
  hide itself was swallowed, so the window stayed on screen). The close path
  therefore gates its exit on **quiet time** rather than on an event:
  `fullscreen-transition-watch.js` exposes `quietFor()` (milliseconds since the
  window last moved in fullscreen terms) and `hide-to-tray.js` issues
  `setFullScreen(false)` only once that clears 700ms, then hides after the usual
  settle and re-asserts the hide once a second later. Measured on the same
  harness: 0 orphaned overlays in 20 randomized runs and the window hidden every
  time, against 7 of 20 and 10 of 20 without the gate. A transition abandoned
  some other way (a user toggling fullscreen twice inside one animation) is
  reported as `fullscreen: … transition abandoned` and repaired like a stall,
  with the unhide suppressed while a close-to-tray hide is pending so the repair
  never re-surfaces a window the user just dismissed.
- Because the fullscreen close hides the **application**, every user-intent show
  path (`showMainWindow`, `activateMainWindow`, and therefore the tray items and
  the summon hotkey) calls `app.show()` first: a hidden app ignores
  `win.show()`.
- On macOS, every sleep, wake, screen lock and unlock, and every display added,
  removed or changed writes one `display: <event>` line to `gateway-launch.log`
  ([`display-journal.js`](../../website/electron/display-journal.js)): each
  display's id, bounds and scale factor, and the main window's full-screen
  state, visibility, frame and the first display whose work area it overlaps
  by at least 80 px each way (`null` when there is none; `window=null` before
  the main window exists). A display event also names that display (`id=`),
  and a metrics change the metrics that changed (`changed=`). Writing them
  changes nothing on screen.

## Code signing & notarization (macOS)

An unsigned `.app`/DMG is quarantined by Gatekeeper and shows **"Kiro Crew is
damaged and can't be opened"** when downloaded on another Mac. To distribute a
DMG that opens cleanly you must sign it with a **Developer ID Application**
certificate and **notarize** it with Apple. (Local builds without credentials
still work — they produce an ad-hoc–signed DMG you can open on the build machine
after right-click → Open or `xattr -dr com.apple.quarantine KiroCrew.app`.)

The build is already wired for this — `website/electron/package.json` enables
`hardenedRuntime` with `build/entitlements.mac.plist`, and the
`website/electron/scripts/notarize.js` afterSign hook notarizes when credentials are present and
silently skips when they aren't. You only supply the secrets at build time via
env vars (nothing is committed):

For release builds, the unsigned Electron-built DMG is retained only as a
layout template. `packaging/signing/build-dmg.sh` converts it to a writable
image, verifies that its app name matches the signed/stapled app, replaces that
one bundle, shrinks and recompresses the image, and then the release workflow
signs and notarizes the resulting DMG. Recreating the image from a plain folder
would discard Finder's volume-bound background reference.

```bash
# 1. Signing identity — a Developer ID Application cert exported as .p12
#    (Xcode → Settings → Accounts, or developer.apple.com → Certificates).
export CSC_LINK=/abs/path/DeveloperIDApplication.p12   # or its base64
export CSC_KEY_PASSWORD='<p12 export password>'

# 2. Notarization credentials — EITHER an App Store Connect API key …
export APPLE_API_KEY=/abs/path/AuthKey_XXXXXXXXXX.p8
export APPLE_API_KEY_ID=XXXXXXXXXX
export APPLE_API_ISSUER=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
#    … OR an Apple ID + app-specific password (appleid.apple.com → Sign-In
#    & Security → App-Specific Passwords):
export APPLE_ID='you@example.com'
export APPLE_APP_SPECIFIC_PASSWORD='abcd-efgh-ijkl-mnop'
export APPLE_TEAM_ID=XXXXXXXXXX

# 3. Build — electron-builder signs, the hook notarizes + staples.
make desktop
```

Verify the result: `spctl -a -vv "KiroCrew.app"` should report
`source=Notarized Developer ID` and `codesign -dv` should show your Team ID
(not `Signature=adhoc`).

Requires a paid Apple Developer account ($99/yr) for the Developer ID cert and
notary access. Without one, distribute via Homebrew cask or instruct users to
clear the quarantine flag.

### The nested Ask app (`Contents/Applications/`)

**No build ships it now.** The owner decided on 2026-12-22 that Kiro Crew must not install
a second app that the person was not told about. `website/electron/package.json` has no
`beforePack` hook and no `mac.extraFiles` entry for it, and
`website/electron/test/ask-app-packaging.test.js` fails when either comes back. Both
signing lanes accept an app without `Contents/Applications`. The rest of this section
describes the build as it was, for the day the app is offered with the person's consent.

The macOS app carried a second, small app, Ask Kiro Crew, at
`Contents/Applications/Ask <display name>.app` (Ask Kiro Crew Nightly, Ask Kiro Crew
LTS), which shows the desktop agent's panel
([computer-use → The Ask app](../system-specs/modules/computer-use.md#the-desktop-agent-macos)).
Its source is `website/electron/native/ask-app/` (`main.m`, its decisions in plain C
in `handoff.h`, and `Info.plist`; no Xcode project).

- **Build.** Every macOS electron-builder run stages it, with no hand step:
  `packaging/build-desktop.sh`, `npm run dist:mac`, `npx electron-builder --mac --dir`
  and the OTA test's builds alike. electron-builder's `beforePack` hook,
  `scripts/ask-app-stage.js`, runs `bash packaging/desktop-ask-app.sh` with the
  pack's values at the start of the pack, and the script's last lines call
  `stage_ask_app`: `clang -fobjc-arc` for `arm64` and `x86_64` at macOS 12.0, the
  Ask app's own floor (the Xcode command line tools are needed). Then `plutil`
  stamps the id (the app's id plus `.ask`), the containing app's id
  (`AskContainerBundleIdentifier`, so the Ask app never reads the outer bundle's
  Info.plist, which in a protected folder raises a TCC prompt), the name ("Ask "
  plus the pack's display name, `mac.extendInfo.CFBundleDisplayName`), the
  version, `LSMinimumSystemVersion` 12.0, and the channel's icon as
  `AppIcon.icns`. Each value is the one electron-builder uses for the pack, its `-c`
  overrides included: the app id is `packager.appInfo.id`, so a build with
  `-c.appId=...` ships an Ask app that names the app it sits in. The bundle lands in
  `native/ask-app/build/app.noindex/`, ignored by git and emptied by every stage, so
  a bundle an earlier build left there never ships, and `mac.extraFiles` copies it
  into `Contents/Applications`. Spotlight skips a folder whose name ends in
  `.noindex`, so LaunchServices never registers the staged copy in a checkout as a
  second app with the same Ask id. The shell opens the one `.app` in
  `Contents/Applications`, the rule both signing lanes below follow, so a custom
  display name needs no other change. A universal build runs
  the hook for its x64 and its arm64 pack; the hook stages once per process for the
  same values, so both packs copy one bundle and `@electron/universal` merges
  identical files. The Ask executable is then the same Mach-O in both packs:
  `@electron/universal` passes over one that is already universal, and
  `mac.x64ArchFiles` covers it either way. Every step of the stage checks its own
  status, so a failed `rm`, `mkdir`, `clang`, `cp`, `plutil` or symbol check fails
  the stage, and a failed stage fails the build.
- **What it may import.** The build runs `nm -u` on both slices and fails on any
  symbol not in `native/ask-app/allowed-symbols.txt`, which holds no accessibility
  (`AX*`), capture, permission (`CGRequest*`, `CGPreflight*`, `AVCapture*`) or
  process (`posix_spawn`, `exec*`, `fork`, `system`, `NSTask`) symbol:
  `website/electron/test/ask-app-packaging.test.js` pins the list, the gate and
  that the build runs it. ARC's runtime calls follow the minimum macOS, so the list
  is generated from a build at 12.0, the floor the stage builds at, and the
  packaging test builds there. A compiler that emits other runtime symbols needs the
  list regenerated with the command in `desktop-ask-app.sh`, read before it is
  committed.
- **Signing, both lanes.** The Ask app holds no entitlement, which neither lane
  gives a nested bundle by default. Locally, electron-builder would sign it with
  `entitlementsInherit`, so `mac.sign` is `scripts/mac-sign.js`, which signs exactly
  as electron-builder's default (the same `@electron/osx-sign`, with retries) and
  hands every path under `Contents/Applications/` the empty
  `build/entitlements.ask-app.plist`. The release lane's
  `generate-manifest.py` lists each `.app` directly under `Contents/Applications` as
  one bundle entry under its own identifier with `AskApp.entitlements`, which
  `sign.sh` copies into `SIGNING_METADATA`, and its layout tripwire refuses any other
  Mach-O there. Both entitlement files are empty dicts, and the packaging test keeps
  them equal.
- **Verifying, both lanes.** `codesign --verify --deep --strict` on the app does
  not reach `Contents/Applications`: it passes an app whose Ask app is unsigned or
  carries entitlements. So each lane checks every `.app` there on its own after
  signing, with `codesign --verify --strict -vv` and
  `codesign -d --entitlements - --xml` (no entitlements, or an empty dict, which
  `plutil -convert json` reads as `{}`), and fails closed:
  `scripts/mac-sign.js` (`verifyNestedApps`, not retried) and the release lane's
  `packaging/signing/verify-nested-apps.sh`, where `sign.sh` exits 6 on it.
  `sign.sh` also runs `spctl --assess` on it, a warning only, as for the app,
  since the ticket is not stapled yet.
- **Updates.** The Ask app is part of the bundle, so the updater replaces it with the
  rest; it has no updater of its own. A running Ask app quits when Kiro Crew quits for
  the update, and the next click starts the new one from the same path.

## macOS folder-access (TCC) prompts

macOS gates `~/Downloads`, `~/Documents`, `~/Desktop`, `~/Pictures`, `~/Movies`,
`~/Music`, and the iCloud Drive and cloud-drive folders under `~/Library`
(`Mobile Documents`, `CloudStorage`) behind **TCC** (Transparency, Consent and
Control). The first time
an app reads one of them, macOS shows a modal *"Kiro Crew would like to access
files in your Downloads folder"*, and consent is recorded **per (app, folder)
pair** — so an operation that incidentally touches three of those folders
produces **three separate prompts**, one after another.

Nothing Kiro Crew does at startup needs those folders, and its own file walks
stay out of them:

- **`/api/file-search` has no bare-`$HOME` fallback root.** With no project it
  searches `KIROCREW_PROJECT_DIR`, then `<data_home>/workspace`. A request that
  names a root, including `?project=$HOME`, is scoped and walked in full.
- **Walks rooted at `$HOME` itself are pruned.** The `@`-mention file index
  (`dashboard/file_index.py`) and the unscoped `/api/file-search` walk call
  `platform_compat.tcc_prune_walk_dirs`. At a `$HOME` root it drops the
  TCC-protected top-level folders and all of `~/Library` (iCloud Drive, the
  cloud-drive mounts, and many Full-Disk-Access gated folders). Every other
  root and every deeper position is walked unchanged, so a project inside
  iCloud Drive or a cloud drive is opened by naming its root.

Three things worth knowing:

- **Explicit access is unaffected.** If you point Kiro Crew at a project inside
  `~/Documents` or browse to `~/Downloads` directly, that root is walked in full.
  macOS still shows its own one-time prompt for that deliberate access — that is
  the expected OS contract, and granting it once is enough.
- **Usage strings explain a prompt; they do not remove it.** Not reading the
  folders is what removes the prompts. A string in `Info.plist` changes only
  the *wording* of each prompt, never the count. Kiro Crew still declares one
  for each of these folders: `NSDesktopFolderUsageDescription`,
  `NSDocumentsFolderUsageDescription`, `NSDownloadsFolderUsageDescription`,
  `NSAppleMusicUsageDescription` (the Apple Music and media library prompt that
  `~/Music` raises) and `NSFileProviderDomainUsageDescription` (iCloud Drive and
  other cloud drives). Without a string the prompt gives no reason. With one, it
  names what can ask: opening, browsing or searching files there (the
  `@`-mention picker searches a project before anything is sent), or a command
  an agent runs, which can read or write there. The Downloads prompt also names
  saving a download or export: `download-handler.js` saves a dashboard download
  straight into Downloads with no dialog. No prompt claims which of these
  asked. Each also says that after **Don't Allow** the app keeps running but
  cannot read or save files in the folder, and the Downloads one says that
  downloads and exports from Kiro Crew fail too, until you allow it in System
  Settings. The strings live in
  `website/electron/package.json`'s `build.mac.extendInfo`, and
  `website/electron/test/privacy-usage-strings.test.js` checks their copy.
- **The agent sandbox does not hide these folders by default.** The prune
  above covers Kiro Crew's own walks, and the agent prompt tells agents to keep
  file searches out of `$HOME`. A command an agent runs that walks `$HOME`
  anyway (`find ~`, `grep -r ~`) can still reach these folders, and macOS then
  prompts once for each folder it reaches.

A signed, stable bundle identity matters here too: TCC keys consent off the
app's code-signing identity, so an ad-hoc/unsigned local build can be treated as
a *different* app after a rebuild and re-prompt for grants you already gave.
Distributing the signed + notarized DMG (above) keeps grants sticky across
updates.

### Device resources (microphone) need an ENTITLEMENT, not just a usage string

Folder access above needs only consent. A **device** resource is different: under
the hardened runtime the capability is granted by a `com.apple.security.device.*`
entitlement, and the `Info.plist` usage string only supplies the prompt's
wording. Get this wrong and the failure is deeply misleading:

> **Symptom:** voice input reports *"Microphone permission denied"* instantly,
> **no** system prompt ever appears, and there is no Kiro Crew row under System
> Settings › Privacy & Security › Microphone to switch on. The same mic works in
> Chrome at the same origin on the same machine.

Because under the hardened runtime the microphone requires
`com.apple.security.device.audio-input` **in addition to** the usage string —
without it access is refused and no prompt appears, so there is nothing to
consent to and nothing to toggle. The entitlement is a Hardened Runtime
*Resource Access* capability (Xcode's "Audio Input" checkbox), **not** an
App-Sandbox-only key: this app is not sandboxed, and neither are Chrome, Slack
or Zoom — all three are hardened-runtime, non-sandboxed, and all three ship
audio-input. The usage string is not a substitute; both are load-bearing.

It is worth being precise about *where* the capability lives, because the
intuitive answer is wrong: in Chromium the audio capture runs in the **browser
(main) process** — the renderer only requests it over IPC — and TCC attributes
access to the responsible main bundle. Chrome's and Slack's *Renderer* helper
apps carry no audio-input entitlement at all, and their microphones work. So the
main bundle's `entitlements` is what matters; `entitlementsInherit` is set to the
same file so helpers keep their JIT/library-validation keys.

Two things follow, and both are pinned by `website/electron/test/packaging.test.js`:

- **There are TWO signing lanes reading TWO different files.** electron-builder
  signs local/dev builds with `website/electron/build/entitlements.mac.plist`;
  the release lane signs with `packaging/signing/Entitlements.entitlements`. An
  entitlement added to one and not the other ships a **broken bundle on the other
  lane** — keep them in sync.
- **The camera is deliberately absent.** `permission-handler.js` denies any
  request that explicitly asks for video, so requesting the camera entitlement
  would widen the TCC surface for a capability the app never uses.

The prompt is also **one-shot**: once a user denies the mic, macOS never asks
again. So `permission-handler.js` consults
`getMediaAccessStatus('microphone')` on each request and branches —
`not-determined` asks in-context (right when the user clicks the mic, rather than
spending the single prompt at launch on an unrelated moment), while
`denied`/`restricted` opens the Privacy pane via `showMicPermissionDialog()`,
since the OS will not re-prompt on its own. Every failure mode in that probe
fails **open**, so diagnosing permissions can never itself be what breaks the mic.
The sinks (breadcrumb log, recovery dialog) are deliberately kept off the
answer path: an earlier revision had them inside the promise chain upstream of a
fail-open `.catch`, so a throwing logger turned a user's explicit **refusal into
a grant**. Auditing must never be able to change a permission verdict.

#### Developer gotcha: a stale TCC row survives a fix

TCC rows are pinned to the app's **code-signing identity (cdhash)**, not just its
bundle id — and ad-hoc local builds share one collapsed `Identifier=Electron`
identity. So a machine that ran a dev build can hold a Microphone row for
`com.amazon.kiro.crew` whose `csreq` matches a cdhash the Developer-ID release
can never satisfy. The row reads *granted* in the TCC database and is still never
honored, which looks exactly like the entitlement bug and survives fixing it.

If the mic still fails after a rebuild, clear the row and let the app re-prompt:

```bash
tccutil reset Microphone com.amazon.kiro.crew
```

This is also why distributing the signed + notarized DMG matters (above): a
stable identity is what keeps grants sticky instead of silently orphaning them.

### Local network access needs a USAGE STRING, and no entitlement exists for it

macOS 15 (Sequoia) added local-network privacy for **every** app, sandboxed or
not. The mic's lesson does not transfer: there is no `device.*` entitlement to
add here, and adding one of the neighbouring network keys makes things worse.
This resource is TCC-only, and `NSLocalNetworkUsageDescription` is the entire
declaration.

> **Symptom:** an agent's shell command connects fine to the default gateway
> (`192.168.x.1`) and to any public host, but every **other** LAN address — a NAS,
> an IoT device, another dev box — fails **instantly** with errno 65
> (`EHOSTUNREACH`, "No route to host") in ~0.000s rather than timing out. `ping`
> and ARP to the same host succeed, so it reads as a routing fault. There is no
> Kiro Crew row under System Settings › Privacy & Security › Local Network, and
> `tccutil reset LocalNetwork com.amazon.kiro.crew` fails because no TCC record
> exists to reset.

The gateway-works / everything-else-fails split is the signature of the TCC gate,
not of the network. With no declared intent macOS creates no
`kTCCServiceLocalNetwork` record, so there is no prompt to answer and no toggle to
flip — the same dead end as the mic, reached by a different mechanism.

Three neighbouring keys look like the fix and are **not**:

- `com.apple.developer.networking.multicast` covers multicast and broadcast,
  requires an Apple-granted provisioning profile, and breaks signing when
  requested unprovisioned. Plain unicast LAN access does not need it.
- `com.apple.security.network.client` only means anything under **App Sandbox**,
  which this bundle does not use.
- `NSAllowsLocalNetworking` (which the bundle already carries) is an **App
  Transport Security** key that relaxes HTTPS requirements for local hostnames.
  It has nothing to do with the TCC gate — an easy one to mistake for a fix,
  since it is already present in a bundle that cannot reach the LAN.

`website/electron/test/packaging.test.js` pins both directions: the usage string
must be declared with real copy, and neither entitlement may appear in either
signing lane.

#### Why the CLI gateway is not affected the same way

Apple exempts several launch contexts from local-network privacy: daemons started
by `launchd`, anything running as root, and **command-line tools run from Terminal
or over SSH, including every child process they spawn**. So a gateway started with
`kirocrew gateway` from a terminal reaches the LAN normally, while the same agent
command run under the desktop app is gated by the app bundle's TCC record. That
asymmetry is a useful triage question ("how did you start the gateway?") and a
usable workaround, not evidence that the app is fine.

One caveat worth knowing before concluding the usage string alone fixed it: agent
shell commands are wrapped by `sandbox_exec_argv` in `src/kiro_crew/sandbox_argv.py`,
which `exec`s the target through `/usr/bin/sandbox-exec` and replaces the process
image. The Seatbelt profile itself is `(allow default)` plus filesystem denies and
carries **no** network rules, so the sandbox does not block sockets — but whether
TCC's responsible-process attribution still lands on the app bundle across that
`exec` has to be confirmed on a real macOS 15 host rather than reasoned about.

## Updates: two updaters, one switch

The desktop app's updater replaces the whole bundle, embedded gateway included.
A gateway the app spawns carries a desktop distribution stamp and defers its
update check to the app's updater, unless an `updates` block in
`security_policy.json` names update commands, because the provider is resolved
before the deferral (on Windows those commands never run; see
[governance.md → Update pins](../system-specs/modules/governance.md#update-pins-updates--policy-only)). A gateway the app reuses defers the same
way when it runs the app's own bundled backend. A separately installed one (from
the CLI, as a service, or reached over an SSH tunnel) follows its own
`overnight_update` ([Update overnight](../../src/kiro_crew/docs/configuration.md#update-overnight)). A
container defers to its image.

Settings → About shows one automatic-update switch, **Update overnight**
(`overnight_update`), in the desktop app's window and in a browser. Where the
app's own updater owns the install, the app reads the same key (and downloads
nothing by itself until it has read it from the gateway on this computer that its
main window shows, started by the app or not, or for two minutes after start when
that gateway does not answer:
`overnight.createPreferenceGate`; with nothing read and nothing cached it is
off, the key's default), so the row is
drawn in the app's update section and is never held by the gateway's
`update_auto_effect`; a gateway the app attaches to rather than bundles shows the
gateway's row, under the same rule, `website/src/utils/updateSwitches.ts`. A
local gateway the app did not start is read with the session the main window
signed in with (the local secret goes only to the app's own gateway), over that
session's network stack, since the gateway pins a session to the loopback address
it signed in from (`gateway-arm.js` `cookieFetchImpl`), and a save
reads the switch back (`overnight.savePreference`); only while the gateway does
not answer, or answers without the switch (an older gateway), is the value set
in a window kept, and only from a window showing the main window's gateway. The
switch of a remote crew (one recorded for its port) never reaches the app, and
the overnight restart runs only for the gateway the app runs. Where
`config.local.json` sets `overnight_update`, the switch says so (the note appears
once a save, a refusal or a check reports the pin) and stays usable, since a
click is how a removed override is noticed. The app's install-on-quit is owned by
[release.md → Client auto-update](release.md#client-auto-update); the policy
floor by [governance.md → Update pins](../system-specs/modules/governance.md#update-pins-updates--policy-only). The user-facing summary is
[configuration.md → Updates](../../src/kiro_crew/docs/configuration.md#updates).

## Externally-managed installs (repackagers)

A distro or enterprise packager that redistributes the desktop app through its
own package manager owns the install's update lifecycle: the package manager
replaces the whole install, so the built-in auto-updater would fight it (each
overwriting the other's bytes) and its feed check would compare against
releases the packager never ships.

Such a packager opts out by dropping an `EXTERNALLY-MANAGED` marker file
(named after the PEP 668 precedent) into the packaged resources directory —
the same outside-asar surface that carries `package-type` and `backend-dist`
(`Contents/Resources/` on macOS, `resources/` on Linux and Windows). Its
presence takes the install off the release feed: the feed is never contacted, and
Settings → About hides the release-channel switcher (the lanes it offers are
ones the packager never reads). The body is optional JSON:

```json
{
  "managedBy": "your package manager's name",
  "checkCommand": "the command that prints an available version",
  "updateCommand": "the command that applies it",
  "relaunchPath": "optional: the executable to relaunch after a successful apply",
  "updatePrompts": "optional: \"edition\" when the edition's own update widget is the prompt"
}
```

`relaunchPath` is for an install whose launch path changes with each version,
such as a version-pinned payload behind a stable launch link. When the app
relaunches after an apply (the start-time apply, or Restart now) it normally calls `app.relaunch()`, which
re-runs the path the app was started as. A macOS app opened from the Dock is
started as its version's own payload path, so it would come back on the version
the apply just replaced, and the dashboard would keep offering Restart to update. With
`relaunchPath` set, the app relaunches that executable instead, with the same
arguments. The value must be absolute or start with `~/`, which is the
account's home read from the account entry, not from `HOME`. Anything else is
ignored. A `relaunchPath` that is not on disk at relaunch time falls back to
the bare relaunch, because relaunching a missing file brings nothing back.

`updatePrompts: "edition"` is for an edition whose own top-bar widget
(`registerTopBarWidgets`, see
[extension-seams](../../website/docs/extension-seams.md)) offers and arms the
update. The dashboard opens no update prompt of its own over that widget, with
or without the field: no update popup or dialog exists
([2026-12-08 decision](../decisions/2026-12-08-updates-install-overnight-and-never-pop-up.md)),
and `hooks/useUpdateSubscription.ts` only caches each lifecycle push and sets the
nav badge. With the field set, the reporter
(`runtime/update/state-reporter.js`) carries `updatePrompts: "edition"` on every
lifecycle push and on `getInfo()`; in `website/src` the field is only typed
(`UpdateState.updatePrompts` in `types/electron-bridge.d.ts`) and nothing reads it. Nothing
else changes: the lane checks, arms and applies on quit exactly as below, the
quit-time "Installing update" screen and an install failure still show, Settings
→ About keeps its update card, and a policy-governed install still stands down
the same way. An install with no such marker behaves the same, since the field
changes no dashboard surface.

A marker without `updateCommand` turns the updater off, and About shows the
"updates are managed by …" message naming `managedBy`. A marker with
`updateCommand` (and a `checkCommand`) runs the managed lane below instead, and
About shows the "managed by …" notice and the copyable command above the regular
update controls. An empty or unparsable body still counts as managed — an
operator who dropped the file gets the safe behavior even when the metadata is
wrong. The build script (`KIROCREW_MANAGED_INSTALL_MARKER`) rejects a marker
with `updateCommand` but no `checkCommand`: every managed-lane check would fail
with "this managed install has no checkCommand" and no update would ever be
offered or applied.

The body is only read when the marker's **provenance** can be established:
neither the marker nor its directory may be owned by the account the app runs
as, and neither may be group- or world-writable. Ownership rather than current
mode bits, because a POSIX owner can always `chmod +w` back — a marker the app's
own user owns is one a prompt-injected agent shell could have planted and then
made read-only. `updateCommand`/`checkCommand` are executed through a shell on
the managed auto-update path, so a marker in a user-owned resources directory
(Homebrew, `pip --user`, `~/Applications`) is treated as a bare marker: managed,
updater off, no metadata and nothing to run. Packagers that want the managed
commands honored must install the resources directory root-owned.

On the managed path the app treats a `checkCommand` that exits 0 and prints a
version newer than the running app as an available update. The overnight
update's later looks (`check({ installedOnly: true })`) run the same command with
`KIROCREW_UPDATE_CHECK_SCOPE=installed`, a fixed value the app's own environment
never supplies: a command that honours it reports only a version already
installed beside the running app and makes no remote lookup; one that ignores it
runs its full check. The feed lane has nothing installed to read, so such a look
does nothing there. The command prints
the bare version alone, and exits non-zero once the install is current. A
printed version equal to or older than the running one also reads as up to date,
so the build already installed is not offered, but the re-check after an apply
(below) reads that output as an install that did not change. A version
`isNewerVersion` cannot rank, or a line that is more than a bare version
(`kirocrew 0.13.0.12`), is still offered. That comparison reads an edition
shell's `0.13.0-11` stamp as the four-part build `0.13.0.11`.
**`updateCommand` runs only on the user's quit, never while the app runs** (the
rulings are in
the 2026-11-10 decision "updates never restart a running gateway"):

- **A click arms.** `install()` (the Install button, the "Restart to update"
  pill) records the armed version in the app's store (`update-arm.js`), tells a
  running gateway with `POST /api/update {"when": "next-start"}` when one is up
  (best effort, `gateway-arm.js`), registers the quit handler and answers
  `downloaded` with `armed: true`. It does not stop the gateway, run
  `updateCommand` or relaunch. The POST goes only to a gateway whose
  `/api/status` carries the `update_armed_version` key (null while idle): a
  gateway that predates the arm contract treats the same POST as "apply now"
  and restarts, so a status without the key (which is not the same as an empty
  arm) sends nothing and main keeps the arm alone. An update armed from the
  dashboard instead (the gateway's own `update_armed_version`) is adopted into
  the same record while an update is on offer, because the gateway is gone by
  the time the apply runs. The dashboard treats `downloaded` with `armed: true`
  as finished: the install control stops waiting, the copy says the update
  installs when the user quits, and a "Restart now" action calls
  `updateAPI.relaunch()` (below).
- **The quit applies.** With an armed update (or a discovered one while the
  update switch is on) the `before-quit` handler holds the quit, stops the
  gateway, waits until it has fully stopped, runs `updateCommand`, and then
  EXITS without relaunching: the user's next start is the new version. **A
  governed install is the exception: when a security policy provider owns the
  install's updates, the marker's `updateCommand` is never run for it**, whatever
  was armed before governance began. The quit is not held, the arm stays for the
  day governance lifts, and governance that arrives while the gateway is
  stopping skips the apply too. **A quit the OS sends while it ends the session
  runs no `updateCommand` either**: a macOS restart, shutdown or logout, or a
  Linux reboot or shutdown, which is when powerMonitor's `shutdown` fires. The OS
  would wait on the app for as long as the command runs, and a command it cuts
  short can leave a half-installed app. That quit is not held, the arm stays for
  the start-time apply below, and a session end that begins while the gateway is
  stopping skips the apply the same way. As on Windows (below), an update that
  was found but not armed is not armed then: a later check offers it again (pinned by
  `website/electron/test/managed-apply-session-end.test.js`). An apply already
  running when the session ends is not stopped. Electron reports no cancelled
  shutdown, so after one, a later quit in the same run also leaves the update to
  the next start. If a gateway from this bundle is still running, nothing is
  applied and the arm stays. An arm made from the dashboard
  (`POST /api/update`) is adopted into the desktop's record by a 30 second poll
  that runs whether or not main discovered a version; a governed install adopts
  nothing, because main would never apply it. Every live governance verdict is
  also recorded in the app's store (`updatePolicyGoverned`), which is what the
  start below reads. Before the dashboard has reported a verdict (a quit right
  after launch) the registrar answers `null`, not `false`: the lane then keeps
  the recorded verdict and does not overwrite it. A failed write of the arm
  record fails the Install click (the renderer shows its retryable install
  error) instead of reporting an update as armed that nothing will apply.
- **A repeated quit does not cost the apply.** The quit handler is registered
  with `app.once`, so while the gateway stops (several seconds) a second Cmd+Q,
  tray Quit or window close would find no listener and exit the app before the
  apply. The handler therefore holds every quit that arrives while the apply is
  in progress (`event.preventDefault()` and a re-arm), and the apply's own
  `app.exit` is the only exit. The feed lane holds quits for its gateway stop
  the same way. Pinned by `website/electron/test/update-second-quit-keeps-apply.test.js`.
- **An apply the quit left behind is finished at the next app start.** If the
  quit-time apply was interrupted or failed, or an OS session end left the
  update unapplied, the arm stays. The next start runs
  it in Electron main (`startup-apply.js`) before the gateway spawns and before
  the main window opens, clears the arm, and relaunches once into the new bundle.
  While the update command runs, the boot splash shows in its own window
  (`install-splash.js`) with an "Installing update <version>" line. Closing it
  only hides it (a quit of the app still quits), and launching the app again
  (on macOS, reopening it) brings it forward and logs
  `[update] a launch arrived during the start-time apply`. It is hidden when
  the apply finishes, before the relaunch or the start of the installed
  version, and destroyed once the main window opens.
  First the start-time apply checks governance: the last recorded verdict, and
  the policy file read again now (`policy-source.js`: a pinned `updates` check
  or apply command governs), so a provider installed since the last run is not
  bypassed. A
  provider-governed install, or a policy file that cannot be read, runs no
  marker command at start either; the arm stays and the outcome is `governed`.
  Then it probes whether a gateway is still running (a gateway that outlived the
  quit): this bundle's gateway, or, when that cannot be identified (Windows, a
  failed process lookup), anything listening on the launch port
  (`gateway-probe.js`). If one is, nothing is applied and the arm stays. For
  this bundle's gateway the notice names the `kirocrew stop --port <port>`
  command; any other holder is named as unidentified, with no command, because
  the app cannot tell what it is or whether that command would stop it. A probe
  that cannot answer defers the same way. If
  that apply fails too, the arm is cleared, the installed version starts and
  the error is shown as an install error. The gateway the app hosts skips its
  own boot-time apply, so exactly one side applies and the app and gateway never
  run different versions. A standalone gateway applies at its next start.
  `KIROCREW_DESKTOP_GATEWAY=1` is how a gateway knows the desktop app hosts it:
  `gateway-supervisor.js` sets it on the gateway child it spawns (and the
  Windows smoke script sets it for the same reason), the gateway's boot-time
  apply and the LTS sign-in screen (`lts_signin_gateway.DESKTOP_GATEWAY_ENV`:
  shown in the app's window, then exit 79 so the app starts the gateway
  again) both read it. It is not a user
  setting; do not export it by hand, because a gateway that carries it applies
  nothing at boot and waits for the app. On Windows it also sets
  `KIROCREW_DESKTOP_RESTARTS` to its own process id, so that gateway ends with exit code
  80 when the dashboard restarts it and the app starts it again: an exec there would make
  a gateway the app neither owns nor stops at quit
  ([learn-cron-dashboard](../system-specs/modules/learn-cron-dashboard.md)).
- **A quit waits for the gateway, without a window.** `before-quit` starts the stop of the
  gateway the app started, and `will-quit` keeps the process until that gateway has it
  (`quit-hold.js`, `stopOnQuit`). On Windows that is once the gateway is gone, because Node
  puts a child in a job that ends with its parent, which would cut the gateway's shutdown
  short, before the chats are saved and the apps have shut down. On macOS and Linux it is once the
  gateway accepted `/api/shutdown`, since it then ends itself; one that did not answer, as
  early in its start, is signalled first and waited for. The wait is at most 60 s, longer
  than a stop needs that also ends what is left of its processes, and there is none for a
  gateway the app only adopted, after an update already stopped it, or when the operating
  system ends the session. The tray icon goes when the wait starts. Opening the app during it starts it again once the old process
  has ended. On Windows that is the program the person opened (`execPath` from the second
  launch's own command line), which an update can have put in another folder than the one
  that is ending. It is one start, however often the app is opened, and none beside
  the one a restart asked for: each `app.relaunch()` starts one more copy, and the copy that
  gets the single-instance lock first, which can be the old version, would stay.
- **Restart now is a plain relaunch.** `updateAPI.relaunch()` (the
  `update:relaunch` IPC, local dashboard only) quits and relaunches with no
  `updateCommand` of its own; an armed update is applied by the quit it
  triggers, and the relaunch uses `relaunchPath` as above. While work is running
  the page asks first, as **Restart gateway** does
  (`api.confirmRestartIfWorkRunning`), and it asks too when that read fails or takes
  over 15 seconds; a "no" there is a quiet cancel. The relaunch is
  requested before the quit, so a quit-time apply that is refused (governance,
  a newer feed, a gateway still running) still brings the app back; the feed
  lane asks for it explicitly on each of those stand-downs, because only
  `quitAndInstall` honors its relaunch flag. Settings → About shows
  Restart now only where that IPC would accept the window:
  `updateAPI.canRelaunch()` (the `update:can-relaunch` IPC) runs the same
  `assertLocalDashboard` check and answers a boolean, like
  `gateway:can-restart`. `useInstallDispatch` asks it when the update arms and
  again whenever the window regains focus or becomes visible, and only the
  newest answer counts, so one transient `false` does not hide the action for
  the rest of the session. Where it answers `false` (a gateway reached through
  a port another process forwards, say), only "Install when I quit" is
  offered. A shell without `canRelaunch` offers Restart now whenever
  `relaunch` exists.
- **A .deb or .rpm never starts its next copy through Electron.** Electron's own
  `app.relaunch()` sets the kernel flag `no_new_privs` on the new copy. The flag cannot be
  taken off and every child inherits it, so `pkexec` could not become root and each later
  update failed without a password dialog, as did `sudo` in the app's terminal.
  `relaunchAsChild` (`relaunch-intent.js`) replaces `app.relaunch` at startup with an
  ordinary child process that waits for this one to end. It starts through `bash`, which
  first closes the open files and sockets that Chromium would hand on. Every caller goes
  through it, the start that electron-updater makes after it has installed the package
  included. An AppImage keeps Electron's, because its program is gone once the process
  ends. A copy that has the flag all the same (an older version restarted it) refuses to
  arm an update (`cannotBecomeRoot`, code `reopen-first`), and About says to quit the
  app and open it from the applications menu, without a Retry button. Its quit leaves the
  downloaded package out.
- **Every apply is logged to `gateway-launch.log`.** `updateCommand` writes
  `[update] managed update command started (pid N)` when it spawns and
  `... ended: <outcome>, ran N ms, N bytes of output` when it ends, on quit and
  at start alike (`managed-exec.js`). The outcome is `exit N`, `timed out after
  N ms` (the 30 minute ceiling), `killed by <signal>` or `could not run`, and the
  failure the app records and shows says the same (a timeout reads `timed out
  after 30 minutes`): a timeout is never reported as `exited 1`. The output text itself is not logged, because an update tool can
  print credential URLs or tokens. `checkCommand` runs log no such lines, so
  the 30 second poll stays quiet. On Windows a timeout ends the command's
  process tree with `taskkill /T /F`; when taskkill fails or cannot start,
  `[update] managed command tree kill failed: <code>; single kill used` is
  written first, for a check run too, and the single kill that follows ends
  `cmd.exe` alone. `<code>` is taskkill's exit code, its spawn error code or
  the signal its own 10 second bound sent, never its message or output. Pinned by
  `test/managed-apply-log.test.js`.

Windows shutdown, restart and sign-out end the app without a quit, so on Windows
the app shows a "Kiro Crew update ready" notice at session end instead. For an
armed update (Install, or an arm adopted from the dashboard), it says Kiro Crew
tries to install it when it next starts (the start-time apply above), or that a
tray quit installs it now; for a found update that was not armed, it tells the
user to quit from the tray to install. It never runs `updateCommand` then:
Windows gives the app a few seconds, and an apply cut short can leave a
half-installed app. The notice appears only while a quit would apply an update,
and not once an install has started.

**A package manager's own update pause holds only if the check command honours
it**: on this managed lane while the app's update switch is on, and on the
gateway's policy `check_command` (below), whose answer the dashboard shows as an
update notice. The gateway's check only reports; its `apply_command` runs when a
person clicks Update. The app lane re-checks after every apply
(`applyChangedNothing` in `runtime/update/managed-exec.js`): an `updateCommand`
that exits 0 while the check still offers the same version is recorded as a
failed apply ("the install did not change"). On quit the arm stays and the app
exits without relaunching; the next start's apply fails the same way, clears the
arm and shows the error, so an apply that changes nothing does not repeat on
every quit.

The commands run with a **constructed environment**, not the app's own. Only an explicit pass-through set reaches them — `USER`, `LOGNAME`, `TZ`, `TMPDIR`, the `LANG`/`LC_*` locale vars, and the proxy vars — plus a narrowed system-only `PATH` and `cwd=/`. `HOME` is deliberately excluded: Python derives its user-site directory from it, so passing it through would let a planted `sitecustomize.py` run on every `python` start. Everything else is absent by construction, because `shell: true` means a shell interprets the command and a shell reads its environment as code: the loader family (`LD_*`/`DYLD_*`), the interpreter family (`PYTHON*`, `NODE_OPTIONS`), the startup files (`BASH_ENV`, `ENV`), the tracing pair (`SHELLOPTS` plus a command-substituting `PS4`), word splitting (`IFS`), and exported shell functions (`BASH_FUNC_*`, which shadow a command name outright). A packager whose updater needs any other variable must set it inside its own command rather than relying on inheritance.

**On Windows a loose marker's commands are never honored.** There is no POSIX
owner to read and `access(W_OK)` does not model ACLs, so no honest provenance
verdict exists; the check fails closed by declaration and every loose Windows
marker is treated as bare (managed, updater off). A Windows packager either
drives updates with its own installer or bakes the marker in (next). A run of Setup
that it starts (`/S /allusers`) goes into the marked install and takes the loose marker
away with the version it replaces, so the packager puts the marker back afterwards.

### Baking the marker into the app (editions)

The provenance rule above refuses every install the app's own user owns, which
is every per-user package manager (a Toolbox, Homebrew, `~/Applications`), and
can never pass on Windows. An **edition** — a build that IS produced by the
package manager's owner — does not need to drop a file beside the app after the
fact; it declares the marker at build time:

```bash
KIROCREW_MANAGED_INSTALL_MARKER=/path/to/marker.json bash packaging/build-desktop.sh
```

`build-desktop.sh` validates the file (a JSON object of string fields
`managedBy` / `updateCommand` / `checkCommand`, plus an optional absolute or
`~/` `relaunchPath` and an optional `updatePrompts` that must be `"edition"`,
under 8 KiB, with an
`updateCommand` — a marker that disables updates while offering none fails the
build rather than shipping silently) and copies it to
`website/electron/EXTERNALLY-MANAGED`, which electron-builder packs **into
`app.asar` next to `main.js`**. The running app reads that copy first and
trusts it without any ownership probe, on every platform: it is part of the
application's own code, so anyone positioned to rewrite it is already
positioned to rewrite the code that reads it, and no file-ownership check could
add to that. On macOS the baked copy is additionally sealed by codesign. A baked
marker outranks a loose one when both exist — a build-time declaration by the
edition that produced the binary beats a file dropped next to it later.

The default build ships no baked marker (the file is gitignored and removed at
the start of every build), so a plain checkout keeps the loose-marker contract
exactly as described above.

The commands themselves still run under the constructed environment described
above: **no app environment variable reaches them** — not `HOME`, and not
anything the edition's own wrapper exported before launching the app. So a
command must not rely on `$HOME` or `~` expanding (derive the home directory
from `USER`, which is passed through, or name paths that do not depend on it),
and must not reference a variable it expects the app to have inherited. On
Windows that failure is silent: `cmd.exe` leaves an undefined `%VAR%` in the
command line **as the literal text `%VAR%`**, not as an empty string, so a
wrapper argument such as `"%SOME_VAR%"` arrives as that string. The one value
the constructed environment does derive for the command is
`KIROCREW_MANAGED_ARGV0` — the running app executable's absolute path
(`process.execPath`, taken from the process, never from the environment) — so a
wrapper that verifies its relaunch target has a trustworthy answer without any
inheritance.

For local testing, the `KIROCREW_EXTERNALLY_MANAGED` env var points at a marker
file (any other non-empty value marks the install managed with no metadata).
It is honored on unpackaged builds only — a packaged app ignores it, because
its launch environment is user-writable.

The gateway has the matching seam for its own surfaces: an operator's
`security_policy.json` `updates` block (`check_command` / `apply_command`)
routes the dashboard's update check, badge, and Update button through the
declared commands, and the gateway then reports no release channel at all.
The `check_command` runs on every gateway check
([when](../../src/kiro_crew/docs/configuration.md#when-the-gateway-checks)) and
whenever the dashboard asks for one, so it must be side-effect-free, idempotent
and quick: a check still running after 60 seconds is stopped and counts as
failed. One `apply_command` run may take 600 s (`_APPLY_TIMEOUT_SECS`), its
exit included; a command still running past that is stopped and the update
reported failed. The keys and the command contract are in
[governance.md → Update pins](../system-specs/modules/governance.md#update-pins-updates--policy-only).
If the `apply_command` installs into a new versioned tree and prunes the old one,
it deletes the interpreter the running gateway was launched from. The gateway then
has nothing to re-enter, and it says so rather than trying: the restart is refused
while every session is still answerable, and the boot-time apply of an armed
update (`update_boot_apply`) refuses to exec for the same reason, records
`pending_apply_error` and starts the version it has.
When the pruned tree also held the served dashboard bundle, the stale-asset
watchdog does not exit the gateway, because no unattended path restarts a running
gateway: it keeps serving on its loaded code, logs one CRITICAL line and shows the
"Update ready" notice so a person restarts it
([slack-gateway](../system-specs/modules/slack-gateway.md)).

What it will not do is drain first and find out afterwards. That was the old
failure. It saved, fenced, closed every session and only then found the
interpreter gone, leaving a gateway alive and serving nobody with no way back
except a manual relaunch.

Checking early cannot cover every case, though: the target can be replaced
between the check and the restart, and a present, executable file can still be an
image this kernel refuses. When that happens the gateway EXITS rather than
survive. Look for a CRITICAL line naming the target, followed by the process
ending with status 1. That is deliberate — the sessions are already closed, so a
surviving process would serve nothing while still holding the port your relaunch
needs. Repair the install and start the gateway again.

There is no policy key naming a fallback executable to re-enter instead, because
such a key cannot be validated. A pathname's bytes do not decide what the kernel
execs: a `#!` wrapper delegates to an interpreter the check never sees, and a
header that parses can still belong to a truncated binary. Learning the answer
for certain means exec'ing the candidate, which is either running an arbitrary
binary or booting a second gateway. The supported recovery is to repair the
install and let the retry finish, or to relaunch by hand.

## Remote tunnel mode

The desktop app can also connect to a gateway running on a **remote** host (e.g.
an always-on server) over an SSH tunnel, fetching a fresh token via
`ssh <host> kirocrew token` on each launch instead of starting a local backend.
See [`website/electron/README.md`](../../website/electron/README.md) and
[remote-and-mobile.md](../guides/remote-and-mobile.md) for setup.

## See also

- [install.md](../guides/install.md) — all three build/run methods and the build targets
- [README](../README.md) — project overview and Quick Start
