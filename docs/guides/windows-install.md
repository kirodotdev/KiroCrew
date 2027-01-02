# Installing & Testing Kiro Crew on Windows

Kiro Crew runs **natively on Windows** through the desktop installer or a
supported Python **source install**. The cross-platform process / signal /
file-lock / metrics behavior is routed through `kiro_crew.platform_compat`, so
macOS + Linux behavior is unchanged and the same code path also runs on Windows.

Existing Memory V1 members remain usable on native Windows. New Crew Members
automatically receive private Memory V2 stores there as on the other supported
platforms; provisioning uses owner-only NTFS permissions, and SQLite's native
file handles provide the Windows protection where POSIX uses a shared store-use
lock.

## Desktop installer

CI's Windows lane (`build-windows.yml`) builds a Windows desktop app: an NSIS
`KiroCrew Setup <version>.exe` with the backend bundled (no separate Python
install needed). It has its own workflow rather than being a leg of
`build-desktop.yml` because Authenticode signing has to happen *during* the
build — the installer compresses its own already-signed executable — so that job
needs AWS credentials the shared build workflow deliberately does not hold.
Current status:

- **Published on every channel — nightly, insider and stable.** The `latest/`
  alias is the human download:
  `https://download.crew.kiro.dev/desktop/<channel>/latest/KiroCrew-Setup.exe`.
  A stable release republishes the already-signed installer it verified at
  insider time rather than rebuilding it. If a Windows build fails, that release
  simply ships without an installer instead of holding up the other platforms.
- **Authenticode-signed** — signing runs during the build through AWS Signer and
  the publish lane refuses to publish bytes whose certificate table is empty,
  whose signer is not the pinned publisher, or which carry no RFC3161
  countersignature (`scripts/verify_windows_installer.py`). Every `.exe` the app
  ships is signed, and `win.signExts` adds every `.dll`, `.pyd` and `.node`,
  the bundled backend's included: Smart App Control refuses to load an unsigned
  one. The one exception is the pinned ffmpeg decoder, whose digest the runtime
  checks before each spawn. Signing removes the unknown-publisher prompt but not
  SmartScreen's first-download interstitial:
  reputation accrues per file hash and per certificate over download volume, and
  a nightly produces a new hash daily.
- **Auto-update is live on the channels that publish** — win32 is in
  `SUPPORTED_PLATFORMS` and driven by `NsisUpdater`, which reads `latest.yml`
  from the same per-channel feed directory the other platforms use. It verifies
  the downloaded installer's Authenticode signature **fail-closed** against
  `win.signtoolOptions.publisherName`, so a mis-signed publish would break every
  client's update at once rather than degrade quietly — which is why the publish
  lane verifies the signature before the bytes become immutable.
- **Settings command hints are proved against the installed bundle**
  (`.github/scripts/test-windows-installer.ps1`). The bundled interpreter prints
  `kiro_crew.agent._resolve_kirocrew_bin()`, which must equal
  `<install>\resources\backend-dist\kirocrew-backend\bin\kirocrew.exe`, and that value
  goes to `config_set_hints_for_launcher`; the PowerShell and cmd prefixes are asserted
  exactly. The script then resets `skills.extra_paths` through the bundled CLI before each of
  three runs (Windows PowerShell 5.1, PowerShell 7, and a `.cmd` driver under `cmd /s /c`)
  and checks `config.json` holds exactly the one padded Unicode value, so a broken shell
  cannot pass on an earlier shell's write. Why one attached `--value-base64=<token>`:
  Windows PowerShell 5.1 drops a separate empty-string argument before a `.cmd` shim.
  A launcher whose path holds a `%` or a `!` gets no cmd row and keeps the PowerShell row:
  cmd.exe expands `%NAME%` inside double quotes, and a cmd.exe started with delayed
  expansion (`/v:on`) expands `!NAME!` the same way and passes that mode to the shim, so
  neither character has a quoted spelling that runs the right file in every cmd.exe.
- **Assisted installer, per user by default** — `nsis.oneClick` is false and
  `perMachine` is false, so the installer offers an install-mode page whose
  default is a per-user install into a directory named from the product name,
  with no UAC prompt. Choosing "for all users" on that page opts into an
  elevated install under Program Files instead, which takes the place of your own
  install: that one is uninstalled, its shortcuts included. This is done without
  administrator rights, because any program of yours can write into that folder. A Setup
  that you start as an administrator has no way to do that. It leaves your own install
  where it is, and says so, as it does when the uninstall did not work. Each of the two
  then updates itself. The restored native flow does
  not expose the former custom destination, desktop-shortcut, or start-with-
  Windows controls. The per-user default is what
  keeps a nightly install (`KiroCrew Nightly`) side by side with a stable one
  rather than replacing it; nightly additionally pins its own `nsis.guid` so
  the two channels do not share an uninstall registry key, and its own
  `win.appId` so they do not share a shortcut **AppUserModelID**. That last one
  is Windows-only on purpose: the shared `appId` is required on macOS, where
  Squirrel.Mac validates an update against the host's designated requirement,
  but on Windows it reaches `${APP_ID}`, which the NSIS uninstaller passes to
  `WinShell::UninstAppUserModelId`. Shared, uninstalling one channel
  deregisters the identity the *other* channel's desktop and Start Menu
  shortcuts still carry, and the shell then reports that app as relocated or
  missing even though its `.exe` is untouched. Either mode leaves
  the Kiro Crew home alone (`deleteAppDataOnUninstall` stays false, and
  `~/.kiro/crew` is outside the install directory).
- **An update is unpacked beside the running app and switched in when you quit.**
  After the download the app starts the same installer in the background with
  `--prepare`. It unpacks the new version into a folder of its own inside the
  install folder (`.0` to `.9`), has Windows write all of it to the disk, counts the
  files, checks that the app, the gateway's Python, its launcher and the archives of its
  modules are among them, and lets the new version's own programs open what its first
  start needs, so that Windows Defender is done with them. Settings → About says
  "Preparing the update." meanwhile, and only then offers the restart. Restart now, or
  your next quit, runs the installer a second time: it renames the old version out of the
  way and the new one into place, which takes about a tenth of a second, and shows no
  window. On a 4-processor machine with Defender on,
  the first session row is back about 10 seconds after Restart now. Five minutes after
  its start the new version deletes the old one. If you shut Windows down or sign out with
  the app open, the update is not installed, nothing opens by itself at the next sign-in,
  and what was unpacked serves the next day.
- **After a quit that puts in an update the app opens again by itself.** It comes back
  behind the other windows and does not take the keyboard; a window that was maximized is
  that again once you go to it. After Restart now it comes back in front, and also when you
  open the app while the update goes in. A quit without an update leaves the app closed. So
  does a run of Setup that you start yourself, which offers to open the app at its end.
- **What still shows the installer's progress window.** An install for all users, the
  first update from a release that could not prepare one, and a quit while an update
  is still being unpacked: the installer then unpacks first, or waits for the rest,
  which takes about a minute, while the old version stays in place. It waits at most five
  minutes. After that you keep the old version, and a box says that it was not updated.
  The window asks nothing, closes by itself, and the app opens. Before it updates an
  install for all users, Windows can ask for an administrator's consent. Without that the
  version you have stays, and the app stays closed until you open it. A folder of your own
  choice, outside `Programs` and `Program Files`, takes longer, because Defender scans
  there while the files are written.
- **An update downloads only what differs from the installer before it**, which is kept
  as `%LOCALAPPDATA%\<package-name>-updater\installer.exe`. The installer puts itself
  there, except for all users: with administrator rights it writes nothing into a folder
  that a person can fill with links, and the app keeps the file after each download. So
  only the first update after an install for all users is downloaded whole (about 370 MB).
- **You can open the app again while an update is unpacked.** The version you had
  opens, and the installer leaves it alone. The new one goes in at your next quit,
  within a second or two. An install for all users is unpacked again then.
- **An update that cannot go in leaves the version you have.** If another program
  holds a file of the install open, the installer tries for 10 seconds, puts
  everything back each time, and opens the old version again, after a plain quit behind the
  other windows; About then says that the update did not install. Programs of the app that
  have ended but not yet closed their files, as on a computer whose processors are all
  busy, are given the processor for that. A shell that works inside the install folder does
  not stop an update. When the next quit's update cannot go in either, the app stays closed,
  so that you can always quit it. Then, and in an update with a progress window, a box says
  for half a minute why it did not go in and what you
  can do. If the installer is ended half way, run it
  again: it always puts a whole version in place. The new version is written to the disk
  before it takes the place of the old one, so a power cut after that leaves an app that
  starts. What the installer did is in
  `%LOCALAPPDATA%\kirocrew-desktop-updater\install.log` (an install for all users
  writes no log).
- **An update needs about 2 GB of free disk space**, because the old and the new
  version are both there for a while. Leftovers of an interrupted update are deleted
  first when it is short. With less, About says so while the app runs, and nothing is
  installed. The first update from a release that cannot prepare one finds out only
  after the quit: the installer then says how much is needed and how much is free. The
  version you have stays, and opens again.
- **An install folder can be at most 81 characters long.** That is
  `%LOCALAPPDATA%\Programs\KiroCrew Nightly` with a profile folder name of 32
  characters. In a longer one the installer unpacks nothing, because Windows would
  refuse the longest file names. It says so when you run it, and after the quit when
  it is an update. The way out is to uninstall Kiro Crew and install it again, which puts
  it into the default folder and keeps your sessions and settings. Where the default
  folder is the one that is too long, install it for all users. The build keeps every packed path within what is left
  (`packaging/check_windows_path_budget.py`).
- **The installer takes over only a folder that is its own.** An update moves
  everything in the install folder out and deletes it. So when the folder you name
  with `/D=` holds something else, the app goes into a `KiroCrew` folder below it,
  for one person and for all users. What makes a folder the app's own is the file
  `LICENSE.electron.txt` together with the folder `resources\backend-dist\kirocrew-backend`,
  in it or in one of `.0` to `.9`. Another app made with Electron has only the first. The
  files that stay when you delete or uninstall the app while its gateway runs do not make it
  one, nor does an uninstaller. A
  registered install stays where it is, unless you have deleted the app from its folder
  and keep files of your own there.
- **The app does not update an install that something else manages.** That is one with
  an `EXTERNALLY-MANAGED` marker in its `resources` folder. The installer changes nothing
  there when the app starts it: `--updated` ends with exit code 2, `--prepare` with 3.
  When you or your packager runs Setup, also with `/S`, it installs there. The marker
  goes with the version it lies in, so a packager puts it back afterwards.
- **Guided Kiro Crew artwork** — the welcome and finish pages use the existing
  Kiro Crew logo and ghost family in the native NSIS sidebar, and intermediate
  pages retain a compact branded header. Buttons, progress, install-mode copy,
  keyboard behavior, and localization remain the standard Windows experience.
  On a fresh install, the Finish page offers to launch Kiro Crew; the default
  Kiro agent runs the KAS engine the app carries, so it names no Kiro CLI
  prerequisite. Auto-updates still skip this page.
  Native page boundaries use a short Win32 alpha-blended cross-fade and honor
  Windows' client-area animation setting. The fade contains no timer-driven
  bitmap swap or UI-thread sleep, so extraction keeps the native progress path;
  CI performs a real silent first install, records its duration, and fails if
  it exceeds 200 seconds.
- **Uninstall removes the app and its caches, and keeps your data.** Removed:
  the install directory, the Start Menu shortcut, the uninstall registry key,
  any “start with Windows” Run entry left by an earlier custom installer,
  the `kirocrew://` link handler when it starts this install (one that another
  channel holds stays), and — via the `customUnInstall` macro in `website/electron/build/installer.nsh`
  — this channel's electron-updater cache under
  `%LOCALAPPDATA%\<package-name>-updater`, which holds a full installer payload
  (about 370 MB) that nothing else would ever reclaim. An install for all users keeps that
  cache, because its uninstaller runs with administrator rights and deletes nothing in
  a folder that a person can fill with links. Two things scope the removal.
  It is guarded on `isUpdated`, because an installer of an earlier release runs the
  same uninstaller during an update, and the cache is what the next update diffs
  against to avoid re-downloading the whole installer. And the path is **per channel**: stable resolves
  `kirocrew-desktop-updater`, nightly `kirocrew-desktop-nightly-updater`
  (`build-desktop.sh` overrides `extraMetadata.name`), so uninstalling one
  channel cannot touch the other's pending download or window state. An install
  predating that split leaves a shared `kirocrew-electron-mac-updater` behind,
  which is deliberately NOT removed for the same reason — it may still belong to
  the other channel. **Your settings survive that rename**: the first launch after
  it carries over your update channel, remote hosts, hotkey and window position,
  so an Insider install is not quietly moved to Stable. A preference you have
  already changed is never overwritten.
  That `customUnInstall` macro deletes the app's executable before the install
  directory goes, retrying for up to 10 seconds while another program holds it
  open (a desktop shell reading its icon, for example), so an executable held
  only for a moment does not leave the directory behind.
  **Deliberately kept:** `~/.kiro/crew` — sessions, memory,
  the database and config. Delete it by hand to remove Kiro Crew's data too.
  Also kept, because it belongs to a different product:
  `%LOCALAPPDATA%\Kiro-Cli`.
- **Integrated Windows chrome** — the desktop shell uses the
  dashboard's 42px header as its titlebar. File/Edit/View/Connection/Window/Help
  open the existing native Electron menus from the left of that row, the command
  palette remains centered on the window, and native minimize/maximize/close
  controls remain on the right.
- **Precompiled Windows gateway startup** — packaging traces the real
  `kiro_crew.cli_server` import after pruning and ships hash-based (unchecked) bytecode for
  that import closure beside its sources, most of both in two archives
  ([desktop-app: Windows: packed](../build/desktop-app.md)), because every single file costs
  an install and an update time. It also traces the MCP stub
  (`kiro_crew.mcp_gateway.stub`), whose modules the gateway never imports, so a
  stub start on a per-machine install the user cannot write to compiles nothing.
  The gateway itself reads its modules from one file, the boot image the build
  puts beside them, so a start does not open thousands of small files.
  Windows consumes those caches directly,
  avoiding the thousand-file cache-population burst that otherwise overlaps
  Defender's post-install scanning. Linux consumes the checked-hash caches it
  ships for its whole tree, and macOS forbids writing any into its signed one. The Windows caches are **unchecked**-hash,
  not checked. Both modes ignore mtime, which is the property that survives
  extraction restamping the sources, but a checked-hash pyc makes the loader read
  and hash each `.py` in *addition* to reading the `.pyc`, which costs many
  extra cold file opens and seconds of boot time on a cold file cache.
  The macOS caches (its own traced closure, plus the standard library and the
  `kiro_crew` package whole) are checked-hash: a codesigned bundle that does not
  show this cost. The loading screen retains its extended
  Windows handoff window as a slow-machine fallback; a child exit or spawn error
  still fails immediately and includes the launch-log cause.
  `.github/scripts/test-windows-installer.ps1` starts the just-installed
  bundled interpreter against an isolated data home and requires `/api/ready`
  within 50 seconds, covering both the packaged caches and the full gateway
  handoff. **This runs on every qualifying PR.** `build.yml`'s installer job
  bundles a real python-build-standalone runtime carrying the wheel `build-wheel`
  produced, so the script's gateway leg has an interpreter to start and the job
  runs without `-SkipGatewayValidation`. `KIROCREW_KIRO_BIN` points at the
  fake ACP backend inside that same payload, so readiness needs no model and no
  sign-in. The job also enforces the native installer's performance ceiling
  against a real payload rather than a stub, and its install-location contract.
- **The signed-artifact smoke runs NIGHTLY, not per PR.**
  `build-windows.yml`'s `Smoke-install Windows installer (x64)` job downloads the
  installer that workflow just built, installs it silently on a clean
  `windows-latest` runner, and runs `scripts/smoke-windows-install.ps1`: it
  asserts the uninstall registration and the `InstallLocation` in its paired
  install-info key (`<hive>\Software\<GUID>`, which is where electron-builder
  writes it and where its updater reads it back), that the install
  claimed an owned subdirectory rather than the pre-existing directory it was
  pointed at, that a Start Menu shortcut targets the executable THIS install
  wrote, that the bundled CLI runs, that the staged KAS engine root is in the
  installed tree and the installed `kirocrew kas status` reports it `(built
  into the app)` when `KIROCREW_BUNDLED_KAS_DIR` names it, that the installed
  gateway answers `/api/ready`, and that a silent uninstall removes the
  registration, the install-info key and the tree. `build-windows.yml` is `workflow_call`-only from `nightly.yml` and
  `release.yml` plus a `workflow_dispatch` packaging probe, so this leg costs a
  PR nothing and a packaging change that only breaks a real install is caught by
  the next nightly — or before merge by dispatching that probe. There is **no
  `PATH` edit to check**: the installer makes none, so the CLI is exercised at
  `resources\backend-dist\kirocrew-backend\bin\kirocrew.exe` rather than by name.
- **The fail-closed sandbox opt-in contract IS checked per PR.**
  `test/test_windows_fail_closed_optin.py` runs on `windows-latest` in the
  `backend-test-windows` shards and again in a dedicated
  `Windows Fail-Closed Sandbox Contract` job that runs it by node id and greps
  the pass count, so a silent skip cannot go green. It boots a real gateway
  against the packaged fake ACP backend on a home with no `config.json` and a
  host with no `~/.kiro/settings/amazon-internal.json`, requires one session and
  one prompt turn to complete, and separately requires an unclassified spawn to
  fail closed and the same spawn to run once
  `agent.sandbox_allow_unsandboxed_exec=true` is on disk. See
  [e2e-gate.md](../ci/e2e-gate.md) for how the distribution and contract legs
  divide the work.

The source install below remains the fully supported path.

## Prerequisites

| Tool | Why | Get it |
|------|-----|--------|
| **Git for Windows** | clone the repo | https://git-scm.com/download/win |
| **kiro-cli** | the agent backend (ACP); it also relays the default KAS harness; install and sign in separately | https://kiro.dev/cli/ |
| **Python 3.12-3.13** | the venv runtime. `python_requires` is `>=3.12` and 3.13 is in the supported range, but **3.12 is the tested Windows runtime** (it is what the Windows CI shard runs, and numpy 1.x ships no 3.13 Windows wheel) | https://python.org (install user-scoped), or `winget install --source winget Python.Python.3.12`. On a Windows on ARM PC that command installs the native ARM64 build, for which no vector memory library, whisper wheel or decoder is built (see [Per-feature status](#per-feature-status-on-windows)) |
| **Node.js 22.12+** | required by `make.ps1 build` to build and stage the React dashboard; installed desktop/wheel artifacts already contain the bundle | `winget install --source winget OpenJS.NodeJS.LTS` |

No admin is required — everything installs user-scoped under `%USERPROFILE%`.

Avoid the Microsoft Store `python` alias stub: Kiro Crew's interpreter finder
(`platform_compat.find_python_interpreter`) rejects it, but a Store-only `python`
on `PATH` can still confuse other tooling. Prefer a real CPython install.

## Install (native)

From a clone, in PowerShell:

```powershell
git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git
cd KiroCrew
.\make.ps1 build
```

If that reports "running scripts is disabled on this system", Windows' default
execution policy (`Restricted`) is blocking it. Either allow your own scripts
once, or bypass the policy for a single run without changing any setting:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned   # persistent, no admin needed
powershell -ExecutionPolicy Bypass -File .\make.ps1 build   # or: one run only
```

If the script is still refused after either command, run
`Get-ExecutionPolicy -List` in the PowerShell that refused it. The one-run
command starts Windows PowerShell even from PowerShell 7. Check it with
`powershell -NoProfile -Command "Get-ExecutionPolicy -List"`. A `MachinePolicy`
or `UserPolicy` value other than `Undefined` means Group Policy sets the
execution policy, and neither command above can change it. Ask your
administrator, or use the [desktop installer](#desktop-installer) instead of
building from a clone.

`make.ps1` is the Windows counterpart of the Makefile — same target names, same
artifacts (`build`, `frontend`, `backend`, `test`, `wheel`, `backend-bin`,
`desktop`, `clean`). It exists as a separate driver because `make` is not part of
a Windows install and the Makefile's recipes are POSIX-shaped throughout;
`test/test_build_target_parity.py` fails the build if the two target sets
diverge. Unlike `ensure-python.sh` / `ensure-node.sh`, `make.ps1` itself installs
no toolchain (their install paths are `curl … | sh`): it searches — the `py`
launcher first, then `PATH`, skipping the Microsoft Store alias stub — and prints
the `winget` command if nothing usable is found. The two desktop targets are the
exception, because they hand off to `packaging/build-desktop.sh`, which does
provision what it needs: a pinned `uv` and a python-build-standalone interpreter
to embed in the app.

The equivalent by hand, if you would rather not use the driver:

```powershell
# Build the frontend first (optional but recommended) so the dashboard is bundled:
#   cd website; npm install; npm run build; cd ..

py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
# tzdata: Windows has no system IANA tz database, so zoneinfo.ZoneInfo() needs it.
# (setup.cfg already declares tzdata for every platform, so a plain
#  `pip install -e .` pulls it in.)
pip install -e ".[voice]"
# Then stage the build as the served dashboard (a junction to website\dist):
python -m kiro_crew.frontend stage .
```

Then:

```powershell
kirocrew kas install   # the built-in KAS engine this release pins (optional)
kirocrew setup
kirocrew gateway
```

`kirocrew kas install` downloads the KAS engine this release pins into the data
home, so the first KAS chat starts with no further download. KAS always runs
this engine; `agent.kas_bundle` is ignored. A source build does not run it for you; the
desktop installer already carries the engine inside the app. `install.ps1` is
the cloud path's thin client and runs no gateway on this machine: the instance
it launches installs with `install.sh`, which downloads the engine by default.

Open the dashboard URL printed by the gateway. On first launch, Kiro Crew checks
that its own KAS engine can start on the **Windows gateway host** and that Kiro
is signed in. Sign in on the setup page, or run `kirocrew kas login` on the
gateway host; no `kiro-cli` is needed. Run the prerequisite steps on the
gateway machine, which may be different from the computer running the browser.

The per-user Kiro CLI install under `%LOCALAPPDATA%\Kiro-Cli` is discovered
independently of the gateway's inherited `PATH`. Installing it while the desktop
gateway is already running is therefore picked up by the setup page's next
automatic check; neither a gateway restart nor a Windows reboot is required.

`kirocrew` lands in `.venv\Scripts\`. If a launched (non-shell)
gateway can't find the built-in `kirocrew-cron` / `kirocrew-core` MCP servers,
that dir is appended to the MCP spawn `PATH` automatically
(`env.augmented_path`), and the managed-server invocation falls back to
`python -m kiro_crew <sub>` when the `kirocrew.exe` wrapper isn't resolvable.
In the desktop bundle `bin\kirocrew.exe` comes first, then the `bin\kirocrew.cmd`
shim. Both are preferred over `Scripts\kirocrew.exe` (whose embedded interpreter
path names the build machine) and are unwrapped to
`<root>\python.exe -P -s -m kiro_crew <sub>` when spawned. Call the `.exe`:
cmd.exe reads a `.cmd`'s arguments first, cuts them at the first line break and
re-reads `&`, `|`, `^` and `%NAME%`.

## Kiro sandbox delegation and the unsandboxed-exec opt-in

Windows has no Kiro Crew OS sandbox backend. When Kiro Crew still runs a
`kiro-cli` command (an agent listing or a usage read on a host that has kiro-cli),
it leaves that one command's isolation to kiro-cli's own sandbox, which Kiro Crew
does not check on Windows. No chat runs on kiro-cli.

**Every KAS chat runs UNCONFINED on Windows.** KAS, the default harness, always
runs Kiro Crew's own bundled engine, and Kiro Crew has no OS sandbox to put it in
on this platform, so it takes the same no-backend path as the other harnesses
below. It can read your home directory, including `.aws` and `.ssh`. A saved
`"acp_backend": "kiro"` runs on that same engine, so it now runs unconfined on
KAS too: no kiro-cli sandbox applies to a chat, and the one-time removal notice
says so. Kiro Crew does not refuse these chats, because that would block normal
use. A fresh desktop install still needs no config
edit before the first chat. With the opt-out below declared, a KAS chat is refused
with a message naming `sandbox_allow_unsandboxed_exec`. To keep agent chat from
running unconfined on Windows, declare that opt-out, which refuses chat instead of
confining it, or run Kiro Crew in a Linux VM, where its own Linux sandbox confines
it.

Everything else — scripts, hooks, third-party ACP backends, app backends, MCP
probes and the `gh`/`glab` provider CLIs — has no proven internal sandbox to
delegate to, and on Windows there is nothing installable that would give Kiro Crew
one: no Linux user namespace, no macOS `sandbox-exec`. **Those paths therefore run
UNCONFINED by default on Windows.** That is this platform's documented default,
not a bypass you enabled and not a failure. It means an agent-driven subprocess
can read your home directory, including `.aws` and `.ssh`, with no OS
confinement; Kiro Crew still scrubs credential environment variables and records
every such spawn in the audit log, but it cannot stop a hostile repo or document
from reading files.

To refuse them instead — accepting that MCP servers, app backends, script crons,
hooks and the Papyrus compiler will report a sandbox error — declare the opt-out
at `%USERPROFILE%\.kiro\crew\config.json`:

```json
{ "agent": { "sandbox_allow_unsandboxed_exec": false } }
```

A declared value always wins over the platform default, in either direction, and
a `sandbox.min_level` governance floor overrides both fleet-wide. The floor does
not stop the `kiro-cli` delegation above: those commands are left to kiro-cli's own
sandbox, which Kiro Crew does not check on Windows. Each one's audit record names
the floor, and so does the gateway log's delegation warning when the floor is
already set at the first delegation.

**An unconfined agent can also obtain an owner dashboard credential.** On
Windows the gateway's local sign-in route admits any process of your account
that holds the gateway's local secret, because this platform has no check that
tells your own programs from an agent's
([dashboard token auth](../system-specs/modules/dashboard-token-auth.md)). An
unconfined agent, a KAS chat's shell included, can read that secret. The same
process can read the data folder's other secrets directly, so the sign-in route
is not the only way to an owner credential. Those secrets include the browser
daemon's IPC token and Kiro's browser profile. They also include
`token_signing.key`, the key the gateway signs dashboard tokens with (a holder
can sign a token the gateway accepts), and `refresh_chains.json`, the state of
the dashboard's sign-in refresh chains. The file tools refuse both of these
files, but the tool gate does not match the paths a shell command names, so in
an unconfined dashboard chat in Normal mode, the default for a new chat, a
read-only shell command such as `type` or `Get-Content` reads either file with
no approval card. Normal mode runs read-only shell commands without asking,
except one that runs git or reads an unfamiliar network share
([`dashboard.default_approval_mode`](../../src/kiro_crew/docs/configuration.md#dashboard)).
These opt-ins narrow the agent's reach to an owner credential; none is on by
default:

- Turn on the built-in rule `credential-exfil-kirocrew-token` in **Settings →
  Security**. It is a command check on what the agent's shell runs, not a fence
  around the files, so it does not stop a read of either file.
- Use Codex, OpenCode, Copilot CLI, Pi, Strands or goose, behind the
  [harness mask](#codex-opencode-copilot-cli-pi-strands-and-goose-the-harness-mask), which keeps
  the data folder's secrets unreadable. The copy of the local secret that a
  script cron run puts in `%TEMP%` is unreadable to it too, unless its folder
  cannot be labelled; the gateway log then warns.
- Declare the opt-out above. It refuses KAS chat and the spawns listed above;
  it does not confine them.
- Run Kiro Crew in a Linux VM, or in WSL 2 with
  [Windows interop turned off](#windows-interop-in-the-wsl-install) for the
  distro.

**`kirocrew setup` surfaces this decision.** Because Windows has no OS-level
sandbox backend, the wizard detects that and states the exposure once, then offers
to refuse those spawns. It defaults to **no** — leaving the platform default in
place — and writes nothing unless you answer yes, so the choice stays yours and
the key stays undeclared. The JSON above is the manual equivalent if you skipped
the prompt or run setup non-interactively; a non-interactive run still prints the
notice, so an unattended install is told what its posture is.

`kirocrew doctor` reports the effective state under **Sandbox** — whether these
spawns are refused, unconfined because you declared it, or unconfined because of
the platform default.

Running unconfined means agent subprocesses run with your own user privileges,
which is the same posture as running the tool yourself in a shell. Config is read
live, so no gateway restart is needed after a change.

**The model picker and the credit pill follow chat's Kiro delegation.**
`/api/models`, the credit pill's `whoami` identity fetch and its `/usage` scrape
spawn the same `kiro-cli` binary chat does, at the same `agent.sandbox` tier — so
on this platform they succeed and fail together with chat, rather than one working
while the other 503s. Concretely:

- **Default install** (`agent.sandbox` unset → `"auto"`): these fixed Kiro reads,
  and a Kiro CLI chat while kiro-cli runs its v2 engine, delegate to the CLI's
  built-in sandbox. No broad opt-in is needed.
  The parent strips gateway credentials, secret/session variables and inherited
  Python runtime variables before every delegated spawn.
- **`agent.sandbox` explicitly `"off"`** (isolation deferred to kiro-cli's own
  internal sandbox): all of them run, and none of them need the opt-in. Note that
  an explicit `"off"` logs a one-time `SECURITY` warning where no OS-level
  isolation ends up active.

### Codex, OpenCode, Copilot CLI, Pi, Strands and goose: the harness mask

These six harnesses approve some of their own file reads, so Kiro Crew starts
them only where it can keep them away from your credential files. Windows still
has no Kiro Crew sandbox backend. For these six, Kiro Crew uses a narrower
mechanism, the Windows harness mask:

- The harness, and everything it starts, runs as a standard user at **Low
  integrity**, even when the gateway is elevated.
- The credential paths Kiro Crew masks on Linux and macOS (`.aws`, `.ssh`,
  `.netrc`, the Kiro Crew data folder's secrets, and the rest of that list) get a
  Windows integrity label that refuses reads from below Medium integrity. Your
  own programs run at Medium or higher and read them as before. No access list
  on a credential file is edited.
- Kiro Crew prepares these folders for the harness to write: its project folder, its
  own state folder (`%USERPROFILE%\.codex`, `.copilot`, OpenCode's four folders,
  Pi's `.pi\agent` and `.pi\pi-acp`, `.strands`, Kiro Crew's
  `%APPDATA%\Block\goose\kirocrew-data`), its session scratch and its temp
  folder. Those folders get a Low label,
  which is not per chat: another chat's harness can write them too. Your approval
  cannot make a protected folder, such as your user folder, writable. The agent
  is told this when its session starts, and the chat says it once, before the first
  approval card for a call that can write. To put a file elsewhere, move it there
  yourself or pick another project folder.

What to know before you rely on it:

- It hides the credential list and limits writes. It is not a full sandbox: the
  harness can still read the rest of your user folder and use the network.
- A credential file that another program creates or replaces at a masked path
  while a session runs can be readable for up to a quarter of a second, until
  Kiro Crew labels the new file. A file moved into a masked folder from elsewhere can
  be readable for longer, thirty seconds at most. Files that exist when the
  session starts are covered from the start.
- A project file that is a hard link stays read-only for the harness. Package
  managers such as uv and pnpm link packages from a shared store this way. The
  harness can replace such a file with a new one, but not edit it in place.
- Everything the harness starts ends when the harness does. A background
  process it leaves running is stopped, because nothing would keep new
  credential files hidden from it.
- A masked folder that holds a link (a symlink or junction, as some dotfile
  managers create) to a place outside the mask stops the session from starting:
  the harness could read through the link. Replace the link with the file, or
  keep the linked file inside a masked folder.
- Once two of these harnesses have run, each can read the other's state folder,
  sign-in file included: one integrity level cannot keep them apart.
- The session's sandbox tier must not be `"off"`. That tier is `agent.sandbox`,
  raised by the harness's own `agent.harness_sandbox` entry when that entry is
  `"auto"` or `"strict"`. To keep `agent.sandbox: "off"` for the rest of Kiro
  Crew, set `agent.harness_sandbox.pi: "auto"` (or the entry for the harness you
  use). With an `"off"` tier the six harnesses are refused, and the message
  names `agent.sandbox`.
- A session whose project folder is your user folder, the Kiro Crew data folder, a
  folder that contains either, or a drive root is refused. Start it in a folder
  below.
- So is a project folder that holds Kiro Crew's own program: the checkout Kiro Crew
  is installed from, or a folder with Kiro Crew's Python environment inside it.
  The harness could rewrite Kiro Crew there. Use another folder; a git worktree
  of the checkout works.
- So is Kiro's own folder (`%USERPROFILE%\.kiro`, or `KIRO_HOME` when it is set),
  and a project folder that is, or sits in, its `agents`, `hooks` or `settings`
  folder. Kiro runs what it loads from there outside the mask. Use another folder;
  its `skills` folder opened on its own works.
- A project folder that holds the hooks folder `agent.kiro_hooks_dir` names starts.
  The harness can read the hooks in it but not write them, in that project or any
  other. It can still rename or
  replace that folder from the project around it, as it can a default `.kiro/hooks`
  folder in a project, so keep the setting pointed outside your projects.
- Kiro Crew's own tools that call the gateway (schedules, messages to other
  sessions) are refused inside these sessions: the channel that carries their
  credential into a masked child exists on Linux and macOS only. The harness's own
  tools, its shell and the MCP servers that need no gateway work.
- **Kiro Crew writes these labels on your real files, and does not take them
  off.** The first session of one of these harnesses labels every credential path
  that exists on this machine: your own (`.aws`, `.ssh`, `.netrc` and the rest),
  other agents' sign-in files, and Kiro Crew's secrets in its data folder. The
  labels stay when the session ends, when Kiro Crew stops, after a crash and after
  an uninstall. A crash in the middle leaves some paths labelled and the rest
  untouched; the next session finishes the job. A hide label changes nothing for
  you or for any program you start normally. It does refuse other Low-integrity
  programs of your account, such as a browser's sandboxed helper. A Low label on a
  project folder means any Low-integrity program you run can write there.
- To take a label off by hand, as yourself:
  `icacls "<path>" /setintegritylevel M /T` returns a folder and everything below
  it to the default; leave out `/T` for a single file.
- If Codex, OpenCode or Copilot CLI ran on this machine before Strands joined the
  mask, they labelled Kiro Crew's `pi-gate` folder, and a Strands chat then
  reports that its gate did not load. Take that label off once, in PowerShell:
  `icacls "$env:USERPROFILE\.kiro\crew\pi-gate" /setintegritylevel M /T` (use
  your data folder's path if you moved it). Kiro Crew no longer labels this folder.
- A Strands chat cannot be given provider keys on Windows yet, from Kiro Crew's
  vault or a provider preset: another masked session could read the file that
  carries them. Use a provider that needs no key, such as a local model. For the
  same reason a Strands chat on Windows starts without its remote (URL) MCP
  servers and those whose headers or environment carry values, which can include Kiro Crew's own; its MCP
  report names each one. A private handoff for both is tracked in
  [#56055](https://github.com/kirodotdev/KiroCrew/issues/56055).
- OpenCode's own mask exposes no file in `%USERPROFILE%\.aws`, so do not rely on an
  AWS profile there for its Amazon Bedrock provider. Use a Bedrock API key: run
  `opencode auth login`, choose Amazon Bedrock and save the key, then start a new
  chat. OpenCode's own sign-in file stays readable to it. While a Codex session is
  running, `.aws\config` is readable to OpenCode too, because these sessions share
  one set of labels.
- Pi's built-in `bash` tool runs Git Bash, which cannot start at Low integrity. On
  Windows, when Pi's tool selection includes `bash` (it does unless your
  `defaultTools` leaves it out), Kiro Crew gives the model Pi's `powershell` tool
  in its place. The rest of your `defaultTools` stays as you set it, and so does
  a selection without `bash`. Deny rules read the PowerShell text as written, so
  a rule for this shell needs the PowerShell spelling, such as `Remove-Item` for
  `rm -rf`. This needs Pi 1.1.0 or newer. An older Pi whose version Kiro Crew can
  read is refused by name, and Settings reports it as not installed.
- Another Kiro Crew gateway of an older release, running at the same time under
  your account, does not know Pi's state folder and keeps hiding Pi's
  `auth.json`. Pi chats then report that Pi is not signed in. Stop that gateway,
  or set `PI_CODING_AGENT_DIR` for this gateway to a folder outside your user
  folder's `.pi`.
- A goose chat on Windows does not read goose's
  `%APPDATA%\Block\goose\config\secrets.yaml`, or `config\secrets.yaml` under an
  absolute `GOOSE_PATH_ROOT`: Kiro Crew leaves that file out of
  the goose home it builds for each session. A locally served model needs no key. For
  a hosted provider, run `goose configure` with `GOOSE_DISABLE_KEYRING` unset so goose
  keeps the key in Windows Credential Manager. Kiro Crew has not checked whether a
  masked goose session can read a key from there.
  Each goose session gets its own copies of the other files in goose's config
  folder, made in its scratch folder when it starts, so a change goose makes to one
  of them stays in that session. The subfolders of goose's config folder are
  reached through junctions there. What a killed session left behind is removed
  with its scratch folder by the gateway's hourly scratch sweep. While the chat
  still exists the sweep waits until the folder has been idle for seven days, so
  the chat can resume in it. Once the chat is deleted, an idle hour is enough.
- The sign-in of GitHub Copilot CLI lives in Windows Credential Manager, which a
  Low-integrity process of your account can read. The mask does not cover it.
- A program that reads the Windows certificate store, such as a credential
  helper written in Rust with rustls and native roots, cannot open your
  user's store at Low integrity. It finds no roots and fails TLS with
  `invalid peer certificate: UnknownIssuer`, though the same program works
  when you run it yourself. Give it a CA bundle instead: export the trusted
  roots to a PEM file in a folder the harness can read but not write, and
  point `SSL_CERT_FILE` at the file through `agent.env`. A normal folder under
  `%LOCALAPPDATA%` works. Do not use the harness's own state folder (such as
  `%USERPROFILE%\.codex`): the mask makes it writable, and a writable bundle
  would let the harness add its own CA. This runs as yourself, in PowerShell:

  ```powershell
  $dir = Join-Path $env:LOCALAPPDATA 'kirocrew-ca'
  $pem = Join-Path $dir 'ca-bundle.pem'
  New-Item -ItemType Directory -Force $dir | Out-Null
  $now = Get-Date
  $certs = foreach ($store in 'Cert:\CurrentUser\Root', 'Cert:\LocalMachine\Root',
                    'Cert:\CurrentUser\CA', 'Cert:\LocalMachine\CA') {
      Get-ChildItem $store | Where-Object { $_.NotAfter -gt $now }
  }
  $lines = foreach ($c in ($certs | Sort-Object Thumbprint -Unique)) {
      '-----BEGIN CERTIFICATE-----'
      [Convert]::ToBase64String($c.RawData, 'InsertLineBreaks')
      '-----END CERTIFICATE-----'
  }
  Set-Content -Path $pem -Value $lines -Encoding ascii

  # Windows PowerShell drops the quotes of a JSON argument, so pass it as base64.
  $json = @{ SSL_CERT_FILE = $pem } | ConvertTo-Json -Compress
  $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json))
  kirocrew config set agent.env "--value-base64=$b64"
  ```

  The last line sets `agent.env` to `{"SSL_CERT_FILE": "<that file>"}`. It
  replaces the whole map, so add any `agent.env` entries you already have to
  `$json` first. A session started afterwards gets the variable. Run the
  export again when a root certificate changes.

Every other enforced harness (MiMo Code and the rest) is still refused
on native Windows.

## Per-feature status on Windows

<!-- docs-lint: wrong-on-purpose compiler_sandbox_unavailable, git_sandbox_unavailable -->

| Feature | Status on Windows |
|---------|-------------------|
| OpenAI Codex, OpenCode, GitHub Copilot CLI, Pi, Strands and goose harnesses | work behind the Windows harness mask: Low integrity, credential files unreadable, project, state, scratch and temp folders prepared for writes (see [above](#codex-opencode-copilot-cli-pi-strands-and-goose-the-harness-mask)). Refused when the session's sandbox tier is `"off"`: `agent.sandbox` is `"off"` and the harness has no `agent.harness_sandbox` entry set to `"auto"` or `"strict"` (to allow a single harness, set that harness's entry, for example `agent.harness_sandbox.pi: "auto"`). Kiro Crew tools that call the gateway are refused inside these sessions. Every other enforced harness is refused on native Windows |
| Core gateway / chat / dashboard | works without `sandbox_allow_unsandboxed_exec`. The default KAS harness runs unconfined under this platform's default (declare `sandbox_allow_unsandboxed_exec=false` to refuse it); a saved Kiro CLI pick runs on KAS too, unconfined or refused like any KAS chat, and no chat is confined by Kiro CLI's sandbox (see [above](#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)). An unconfined agent can also obtain an owner dashboard credential; the same section lists the opt-ins that narrow it. The parent scrubs sensitive environment variables either way. A source install with a built `website/dist` is linked into `src/kiro_crew/static/dist` at gateway start via a **directory junction** (`platform_compat.symlink_or_junction`), which needs no privilege; a symlink there would need `SeCreateSymbolicLinkPrivilege` and would leave a non-elevated install serving the "not built" page |
| Project skills (`<project>/.kiro/skills`) | not yet — Python on Windows does not expose handle-relative directory traversal that can reject every reparse point before resolving it. Catalog, consent and loading fail closed before canonicalizing the project path, preventing a raced junction to a UNC share from initiating SMB authentication. Global and installed skills continue to work. |
| Theme-pack install, detail, assets, overlays, topbars, and removal | works — opened pack files are contained with `GetFinalPathNameByHandleW`; descriptor resolution fails closed instead of trusting a pathname-only check |
| LLM cron jobs (the `message` kind) | works |
| Reading a network share (`\\host\share`) | asks first in Normal and Reads where someone can answer the card, because opening a share signs in to its host; a turn with nobody to answer a card, such as a channel turn with no approval buttons, runs the read with no card. Reads under your project folder, your home folder, a mapped drive's share, a WSL distro or the gateway's own folders run as before, and a cron job that reads another share waits on its approval. A command an agent's `allowedCommands` grants asks the same way when its `<` or `>` redirect names such a share. An approved read still opens the share. Outside Kiro Crew, the *Network security: Restrict NTLM: Outgoing NTLM traffic to remote servers* policy with an exception list limits which servers get your NTLM sign-in, and blocking outbound TCP 445 and 139 with the WebClient service off blocks SMB over TCP and WebDAV, not SMB over QUIC (UDP 443) |
| Script cron jobs | run unconfined under this platform's default (declare `sandbox_allow_unsandboxed_exec=false` to refuse them) — they run through `wrap_argv`, which permits them on Windows because no backend is installable. With that opt-out declared the job fails with a message naming the setting |
| Command cron jobs (`sh -c "…"`) | not supported on Windows — the stored command is vetted under POSIX-sh semantics, and Windows ships no shell whose language matches: cmd.exe is not POSIX at all, and Git-for-Windows's `sh.exe` is bash. Routing a string vetted for one language through a shell that widens it is the hazard, so the resolver refuses rather than picking a shell. (Brace expansion is refused separately, at storage time and on every fire; the refusal here rests on the shell language being wider than the one the vet was written against.) Creating one (`cron_add`, `kirocrew cron add --command`, an app's manifest or cron SDK) is refused up front with that explanation and stores nothing; a command cron that arrives by import is kept paused, `kirocrew restore` lists it apart from the jobs you can resume, and it fails closed with the same explanation if it is resumed and fires. Use a **script cron** or an LLM `message` cron on this platform |
| Script hooks (Customize → Hooks) | run unconfined under this platform's default (declare `sandbox_allow_unsandboxed_exec=false` to refuse them) (like script crons — the hook command routes through `wrap_argv`, which permits them on Windows because no backend is installable; with that opt-out declared the hook returns that message as its `error`). They run in **cmd.exe** language: a hook `command` runs as `%ComSpec% /c "<command>"`, so write an env var as `%KIROCREW_HOOK_EVENT%` (not `$VAR`), and group arguments with double quotes only (cmd.exe gives `'…'` no meaning). The line reaches cmd.exe verbatim, so a quoted interpreter path with a space works. Read the event's text (a prompt, a reply, a tool call) from the hook-event JSON on stdin, in a Python or PowerShell script the command starts, and keep `%KIROCREW_HOOK_CONTEXT%` out of the command and out of any `.bat` or `.cmd` file: cmd.exe puts a variable's value into the line before it parses the line, so a `&` or a `"` in that text would be read as part of the command. A hook authored on macOS/Linux is not portable and must be rewritten |
| Pull-request source drawer provider fetch/check/resolve | runs unconfined under this platform's default (declare `sandbox_allow_unsandboxed_exec=false` to refuse it), like script crons and hooks. The drawer keeps its own async, sandbox-routed spawn (`source_providers.runner._run_json`); Windows has no OS sandbox backend, so it reaches the same no-backend policy, and `sandbox_allow_unsandboxed_exec` resolves true on win32. With that opt-out declared, `sandboxed_spawn_argv` refuses with a message naming the setting. The provider-CLI **trust** check applies here too (see Issue Radar below), and the allowlisted executable, env allowlist, output cap, timeout and audit still bound every call |
| Issue Radar | installs from its own repository, not from the package. Its `gh` calls run through the gateway (`ctx.github_cli`, the same runner with the same Windows ACL check in place of the POSIX `st_uid` + write-bit walk), and its `glab` and `az` go through the backend SDK's provider-binary check, so a binary any principal outside `{you, SYSTEM, Administrators, TrustedInstaller}` can replace is refused. GitHub only on this platform unless `glab` is installed. **If a `gh` you trust is refused**, `KIROCREW_GH_BIN` re-enters the same check rather than bypassing it, so the recourse is to install `gh` somewhere only you and the system can write (a per-user `%LOCALAPPDATA%` install is accepted) |
| Spec Builder | works, except **Duplicate** — crash-safe copy publication pins a staging directory and uses the platform's atomic no-replace rename (`renameat2(RENAME_NOREPLACE)` on Linux, `renameatx_np(RENAME_EXCL)` on macOS). Windows provides neither that native contract nor CPython's directory-descriptor operations, so the backend reports the capability as unavailable and the dashboard omits Duplicate instead of falling back to a check-then-rename race or a junction-prone path write. Approval, per-task runs, labels, archive/restore, chat, and whole-plan execution work normally |
| Code Review Sage | installs from its own repository, not from the package. It reviews on KAS, the default harness: each review is one of the gateway's own unattended agent turns, so it runs as the KAS harness does here (see the core gateway row), and it reviews on no other harness on any platform yet. Its `gh` calls go through the gateway's `gh` runner, under the same provider-CLI trust check as Issue Radar's |
| Dashboard terminal tab title | not on Windows — the tab keeps its default title. The live label (the running command, else the cwd basename) reads the foreground process group with POSIX `tcgetpgrp` and the shell's cwd from `/proc` (or `lsof`), and ConPTY offers neither, so `_session_title` and `_session_cwd` in `dashboard/handlers/terminal.py` return nothing here. The same cwd probe also feeds path completion, which has no cwd here, and the path on terminal output handed to chat, which falls back to the directory the terminal started in rather than the one you `cd` to. Command completion does not run here either: its probe in `dashboard/terminal_commands.py` is POSIX-only. The terminal session itself is unaffected |
| Browser automation (`browser` tool) | works (Settings → Browser installs the engine; your own Chrome or Edge via `chrome://inspect/#remote-debugging`, or Kiro's headless Chromium) |
| `kirocrew pod` (isolated worktree test gateways) | works, through **Task Scheduler**, unelevated. A pod is a per-user disposable gateway, so `sc.exe` is the wrong tool twice over (it needs `SeCreateServiceNamePrivilege` and installs a machine-wide LocalSystem service); `schtasks.exe` creates a task in your own namespace with no elevation, matching `systemd --user` and launchd's `gui/<uid>`. A task carries no environment block, so the action is a generated `.cmd` wrapper under `KIROCREW_POD_ENV_DIR` that pins the pod plane and re-enters `kirocrew pod _run <name>` — a plane path containing a double quote or a newline is refused at `pod up`, since cmd.exe cannot quote it. The task starts that wrapper through `pythonw.exe`, which has no console, so a pod shows no console window and none can be closed by mistake (with no `pythonw.exe` beside the interpreter, or a `%` in its path, which Task Scheduler would expand, `pod up` warns that the pod will show one). The memory and fork-bomb ceiling IS enforced here, by a Job object attached to the gateway while it is still suspended (the same `resource_limits` config and the same seam the agent-subprocess path uses), but it is not parity with the Linux cgroup: the process bound counts processes where `TasksMax` counts threads, and there is no CPU cap. Two limits remain, neither of them silent: **no restart on crash** (Task Scheduler retries a failed *start*, not a non-zero exit, so a crashed pod stays down; the wrapper records the boot's exit code and `pod ls` / `pod up` read it as the crash signal), and **`pod api` refuses** because its authenticated request travels over the pod's private AF_UNIX dashboard socket with no TCP fallback and CPython here has no `AF_UNIX` — use `pod token` plus your own client against the loopback port. `pod up/down/ls/status/token/url/logs/prune/provision/scenarios` all work. Two Windows-specific mechanics worth knowing: `schtasks` output is **localized**, so the backend never parses it (liveness, the pid and the last result come from files the supervised process itself writes, and `schtasks` is used only where its exit code is the answer), and Windows has no `exec`, so the gateway is supervised as the wrapper's child with its pid plus creation-time identity recorded — that is what keeps `port_owner`'s ownership proof honest here. If `pod up` reports that your user cannot create a scheduled task, that is Group Policy, a disabled `Schedule` service, or a principal without `TASK_CREATE`; there is no non-admin workaround |
| Vector memory / embeddings | works on an x64 PC — embeddings run **in-process** through the vendored llama-cpp-python (`_vendor/llama_cpp_libs/win_amd64`), which loads the Qwen3-Embedding-0.6B GGUF from `~/.kiro/crew/models`. With the default `memory.embedding_provider` (`llama_cpp`) no remote endpoint, no Docker and no Ollama server is involved on any platform; an Ollama server is used only when you set it to `ollama_http`. No vendored library is built for Windows ARM64, so with a native ARM64 Python the default provider has none to load |
| STT (whisper / optional cloud transcription) | works on an x64 PC. The prebuilt whisper wheel and the pinned decoder are not built for Windows ARM64, so a native ARM64 Python has neither |
| Voice reply | works out of the box on the default `system` provider: it drives `System.Speech` through Windows PowerShell 5.1, needs no install, and deliberately does NOT route through `wrap_argv`, so the missing sandbox backend does not block it. `polly` DOES route through `wrap_argv` and therefore runs unconfined under this platform's default; declare `sandbox_allow_unsandboxed_exec=false` and synthesis returns no audio, with the log naming that setting |
| Launching a cloud crew | `kirocrew cloud launch` works. The dashboard's **Add Crew → Set up a new Crew** launcher does not: it needs a Linux or macOS gateway, and the form says so instead of checking AWS. See [Launch a cloud crew from Windows](#launch-a-cloud-crew-from-windows) |
| `kirocrew cloud` tunnel (remote dashboard) | works — `kirocrew cloud connect` (alias `tunnel`) forwards the dashboard over an AWS Systems Manager session, not OpenSSH, so there is no SSH client requirement. It needs the AWS [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) on the machine you run `kirocrew cloud connect` from. The built-in installer covers macOS/Linux only, so on Windows install the plugin from AWS's page yourself |
| Instances SSH tunnel (`ssh -N -L` transport) | needs the OpenSSH client on `PATH`; a signal-handling audit is still open. The dashboard badges the option "Needs OpenSSH client" on a Windows gateway |
| MCP server tool listing (dashboard MCP page, `kirocrew doctor`) | **built-in servers work, no opt-in** — `kirocrew-core` / `-cron` / `-computer` are probed for real: their command line is derived entirely inside the package (never user-config text), so the first-party carve-out spawns the handshake probe unconfined (env-scrubbed, SEL-audited as `unconfined`) even with no sandbox backend. When that probe cannot run (a transient sandbox failure, a governance sandbox floor, or a customized command for the server), the listing falls back to reading the package's own tool declaration and logs a WARNING noting that `ok` then means "declared" rather than "handshake succeeded". A **third-party** server has no declaration to read and never gets the carve-out, so its listing needs the `agent.sandbox_allow_unsandboxed_exec` opt-in — its binary is named by config and spawning it is what the sandbox exists to confine. The third-party server itself is unaffected: kiro-cli launches it from the agent config without this probe, so its tools still work in chat |
| MCP gateway (on by default) | works — a named-pipe transport replaces the AF_UNIX socket, and the peer check uses `GetNamedPipeClientProcessId` + a SID comparison in place of `SO_PEERCRED`. Set `mcp_gateway.enabled` to `false` to give each session its own MCP server process instead of a shared one |
| Papyrus (LaTeX editor, App Store app) | works, and compiling and git run unconfined under this platform's default — unlike official Kiro, these processes have no proven internal sandbox, so `wrap_argv` applies the ordinary Windows no-backend policy, which permits them. With `sandbox_allow_unsandboxed_exec=false` declared, compile and clone/commit/push/pull answer a clear 422 (`compiler_sandbox_unavailable` / `git_sandbox_unavailable`) naming the remedy rather than a bare "internal error". The managed Tectonic compiler is Windows-pinned (`x86_64-pc-windows-msvc`); Windows-on-ARM has no upstream asset and keeps the manual install path |
| Computer use — **reading** (`computer_list_apps`, `computer_get_state`) | works, still behind the operator's one keystone opt-in (Settings → Computer Use). Reads the UI Automation tree of a window and can attach a `PrintWindow` screenshot. Two Windows-specific limits: a **non-elevated gateway cannot see an elevated window** (UIPI, and the secure desktop is unreachable to any application — a security property, not a gap), and a window drawn on a swapchain surface **cannot be captured**, so WindowsTerminal returns a tree with no screenshot rather than a blank image. Walking is also markedly slower than macOS — a large Chromium window costs hundreds of milliseconds at the node budget — so raise `max_tree_nodes` deliberately |
| Computer use: **input** (click, drag, type, key, set value, scroll, action) | works, behind the same keystone opt-in. **Element-addressed actions touch neither your cursor nor your focus**: they go through UI Automation control patterns, so the provider performs them inside the target application; prefer them, and they are what `click_method: "auto"` resolves to. The exceptions are forced by the platform: Windows has no per-process input delivery (no `CGEventPostToPid` analogue), so `type_text` / `press_key` TAKE your keyboard focus (the result says so). An `auto` left click at a point presses the control UI Automation finds there, or is refused, and never moves your cursor; only `click_method: "global"`, named explicitly, moves your real cursor, and `auto` never resolves onto it. Every pointer gesture is confined to the authorized window first, comparing top-level handles rather than pids (one broker process fronts many packaged apps), and a drag confines every point of its path since the release is where a drop lands |
| Remote dispatch (feature preview, OFF by default) | works, except the **CPU-load** check — the headroom reading takes CPU load from the Unix load average (`os.getloadavg`), which Windows does not have, so `GET /api/chat/headroom` answers `load_per_cpu: null` here. A missing reading never refuses, so a work-item create on a Windows crew is refused `crew_busy` naming `cpu` only when the running agents already fill the execution cap, and a hub never skips a Windows crew for CPU load. The memory and disk checks are unaffected |

The not-yet items are tracked as Windows feature-parity follow-ups.

## Launch a cloud crew from Windows

The dashboard's cloud launcher (**Settings → Remote Crew → Add Crew → Set up a new Crew**)
needs a Linux or macOS gateway. On a Windows gateway that form says so and runs no
AWS check, so it never reports your AWS profile as wrong. There are two ways to
launch from a Windows PC.

**From PowerShell, without WSL.** `kirocrew cloud launch` is the same launcher as
a terminal wizard, and it runs on Windows. It needs the AWS CLI v2 and the AWS
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
on this PC. From a clone, `install.ps1` installs both and then starts the wizard.
The AWS CLI installer is a per-machine install, so adding it usually needs
administrator rights; with both already installed, the launch itself needs none.
The desktop installer does not add `kirocrew` to `PATH`, so from a desktop install
call the bundled launcher by its full path:

```powershell
& "<install dir>\resources\backend-dist\kirocrew-backend\bin\kirocrew.exe" cloud launch
```

The crew it launches joins your Remote Crew list like one launched from the
dashboard.

**From the dashboard, inside WSL.** This runs a second, Linux install of Kiro Crew
next to the Windows one. The Windows install, its data and its saved crews stay as
they are.

1. In PowerShell run as administrator, run `wsl --install`, then restart Windows.
   This installs WSL 2 with Ubuntu, and it is the step that needs administrator
   rights and a restart.
2. Open **Ubuntu** from the Start menu and create the Linux user it asks for.
3. Inside Ubuntu, install the AWS CLI v2 and the Session Manager plugin for Linux,
   then set up your profile there with `aws configure sso` or `aws configure`.
   Ubuntu has its own `~/.aws` and does not read the Windows one.
4. Install Kiro Crew inside Ubuntu with the
   [one-line installer](install.md#a-one-line-install-fastest), then run
   `kirocrew setup` and `kirocrew gateway`, and sign in to Kiro as
   [First run](install.md#first-run) describes.
5. Open the dashboard URL the gateway prints in your Windows browser. WSL 2
   forwards `localhost` to Windows by default. Then open **Settings → Remote Crew
   → Add Crew → Set up a new Crew**.

The WSL gateway listens on port 5476, the same default as the Windows desktop
app. Quit the desktop app first, or start the WSL gateway on another port with
`KIROCREW_PORT=5477 kirocrew gateway`.

Each install keeps its own data home by default. If you point both at one folder on a
Windows drive with `KIROCREW_HOME`, only one gateway can run at a time. The second one
does not start, and says which system has the folder. Stop the first gateway to change
over, or give each install its own folder. A WSL service that gave up while Windows had
the folder stays stopped until you start it again. Update both installs: an older one does not
check. This was tested with WSL 2 on Windows Server 2025, not on Windows 11.

### Windows interop in the WSL install

WSL 2 lets Linux programs start Windows programs. The sandbox of the Linux
install does not turn that off, so a Windows program started from an agent
shell runs as your Windows user, outside the sandbox
([Known gaps](../architecture/security-deep-dive.md#known-gaps)). To stop that,
turn interop off for the distro. Inside Ubuntu, add this to `/etc/wsl.conf`
(editing it needs `sudo`):

```ini
[interop]
enabled = false
```

Then run `wsl --shutdown` in PowerShell, open Ubuntu again and start
`kirocrew gateway` again. Interop is then off for every shell in the distro,
yours included: `explorer.exe`, `code` and other Windows commands no longer start
from Ubuntu. Set `enabled = true` and run `wsl --shutdown` again to turn it back
on. Neither the gap nor this setting has been tested with Kiro Crew on a WSL 2
host yet.

## Secret-at-rest posture on Windows

Files that hold auth material are locked down to the current user with an
owner-only NTFS DACL: inheritance stripped, and two full-control grants. Owner
Rights (`S-1-3-4`) covers the file's current owner. The invoking user's own SID
keeps the file readable by that user when another principal created it (an
elevated first run, a backup restore, a `SYSTEM` service); with Owner Rights
alone, that user would be locked out of their own file (the token signing key,
for example).

The user's SID is read from the process's own access token. When it cannot be
read, the lockdown raises `OSError` and applies nothing; it never falls back to
Owner Rights alone.

Which files get it is a rule, not a list: every file passed to
`platform_compat.restrict_to_owner` or written by
`atomic_write(restrict_to_owner=True)`, which `.env`'s writer
`hidden_leaf_staging.publish_env` uses. Under `%USERPROFILE%\.kiro\crew` that
includes the token signing key, refresh-token state, per-app secrets, snapshot
tarballs, `.env` (chat-channel tokens), and the vault's key `.vault\.vault_key`
and store `.vault\secrets.enc`. The cron internal-secret temp file gets it
too. It sits in a folder of its own in `%TEMP%` (`kirocrew_secret_*`, there
only while a script cron runs), whose integrity label refuses reads from below
Medium integrity, as the harness mask's labels do.
The remote-workspace relay token file (`<name>.relay`, in the session's scratch
directory) gets the same two grants, applied directly rather than through those
helpers.

`restrict_to_owner` routes to `os.chmod(..., 0o600)` on POSIX and, on Windows,
builds the descriptor in-process through `advapi32` (`SetNamedSecurityInfoW` with
`PROTECTED_DACL_SECURITY_INFORMATION`), replacing the file's whole DACL. For a
new file, whose entries are all inherited, the equivalent command, with your SID
from `whoami /user`, is:

```text
icacls <file> /inheritance:r /grant:r "*S-1-3-4:F" /grant:r "*<your-user-SID>:F"
```

On a file that already carries an explicit entry for another account, that
command keeps the entry, while the in-process lockdown removes it.
`icacls <file>` on a locked-down file lists two `(F)` entries, Owner Rights
(`OWNER RIGHTS` on an English system, `S-1-3-4` or a translated name elsewhere)
and your own account, and no inherited `(I)` entry.

The lockdown is a direct API call rather than a subprocess, far cheaper than
spawning `icacls`, so it is safe to call on the gateway's event loop. Failure
is fail-loud so the security-warning handlers in each caller fire — a naive
`if IS_POSIX: os.chmod` guard would silently no-op on Windows, leaving secrets
group/world-readable under NTFS.

`restrict_to_owner` is file-shaped by design: its grants are deliberately
non-inheritable (inheritance flags mean nothing on a file). A **directory**
holding secrets must instead go through `platform_compat.restrict_dir_to_owner`
— the directory twin — whose grants carry `(OI)(CI)` so files and
subdirectories created inside it inherit the owner-only DACL, and which uses
`0o700` on POSIX (a directory needs the execute bit to be traversable, which
the file helper's `0o600` drops). `make_owner_only_dir` wraps creation
(with parents) plus a best-effort tighten for the common case. Calling the
file helper on a directory tightens only the directory node itself and leaves
every file later created inside on the creating token's default DACL — the
runtime logs a warning when it detects that misuse. Inheritance governs only
what is created from then on: a file that already existed inside keeps its own
DACL and — because Windows grants *Bypass Traverse Checking* to Everyone by
default — stays reachable through the tightened parent, so repairing an
existing install needs a per-file pass, not a parent tighten.

Startup runs that pass for the trust-root files right after it locks the data
home: the files the agent sandbox keeps read-only (`security_policy.json`,
`admission_policy.json`, `denied_commands.json`, `computer_use.json`,
`config.json`, the consent records, ...) and `profiles\` with the files in it.
An entry your account owns whose DACL grants anyone but Owner Rights and you
gets the owner-only DACL above. One whose only entries are those two grants,
inherited from the locked folder, is already right and is not written, so a
start with nothing to repair writes nothing. An entry another account owns is
left as it is: on a relocated `KIROCREW_HOME` on a local volume, the gateway log
and `kirocrew doctor` name it and say to move your data to a new folder your own
account created, copying only files you trust. An entry owned by SYSTEM, the
local Administrators group (an elevated run) or TrustedInstaller is left as it
is, without a warning. Create a relocated home empty, or let Kiro Crew create it.

### A workspace folder outside your profile

On a local NTFS drive, a workspace folder outside your profile is open only to SYSTEM,
Administrators, the folder's owner and your account. The files and folders in it take that
access, except one that does not take its access from the folder above it or whose access
your account may not change (often one another account made there): that one keeps what it
had. An entry set by hand on one of them stays. The gateway gives a folder that
already exists this list at its next start, in the background. When the workspace folder
is set to a link, the gateway gives the list to the folder the link points to.
After that, another account that could open the folder only because a folder above it
gives access cannot open it.

To give one account access again, give it access on the workspace folder itself:

```text
icacls <folder> /grant "<account>:(OI)(CI)M"
```

Kiro Crew keeps this grant, and the gateway logs one warning about it at each start. A
folder whose own list already gives another account access (a folder shared on purpose)
is left as it is in the same way.

To give the folder its parent's access again, run `icacls <folder> /reset /t`. Kiro Crew
keeps this change too, and logs one warning about it at each start, while its data folder
keeps the record of the first pass. A gateway with another data folder (`KIROCREW_HOME`)
closes the folder again: use the grant above for an account that must keep access.

The gateway also logs one warning and uses the folder as it is when another account owns
the folder, when the folder's list denies an account some access, when the folder is a
reparse point that is not a link (such as a cloud-files folder), when the folder is on a
network drive, and when it cannot change the folder's list. The full list is in the
[config module spec](../system-specs/modules/config.md).

### The memory store: why a per-file pass, not just the directory

`memory.db` (semantic/episodic memories and their embeddings) is the first
caller to need that repair pass, and it names every memory-bearing file rather
than only the `.db`. It runs under `journal_mode=WAL`, so SQLite keeps
`memory.db-wal` and `memory.db-shm` beside it, and a *committed* row lives in
the `-wal` until a checkpoint moves it — locking the `.db` alone would leave
committed memories readable under whatever DACL a pre-lockdown sidecar carries.
The pass covers the `.db`, its `-wal`/`-shm` sidecars, and `memory.faiss` /
`memory.ids.json` (the embedding index and its id map).

`VectorMemoryStore.init()` calls `make_owner_only_dir` on the parent first, so
everything SQLite and FAISS create from then on inherits owner-only access on
both platforms. The per-file pass is for what already exists — a restored
backup, a home migration, a manual edit, or simply an install predating this
lockdown. It therefore runs on **every** init rather than only when init created
the files: gating on creation would leave every pre-existing install permanently
readable, which is most of them.

It runs **twice**, once before `sqlite3.connect` and once after. The first call
is what stops the schema migrations running against a file another local user
can still write; the second covers whatever SQLite has just created.

The Windows cost is up to 11 in-process DACL operations per init — one for the
directory plus one per file on each of the two passes; a file that does not
exist is skipped by an existence check rather than paid for. Each per-file
write costs roughly 0.24 ms. The directory write is priced differently: its
inheritable grants propagate to every descendant object, so a directory whose
DACL does not yet match pays about 0.24 ms per object in the tree — seconds on
a large data home — once, to repair it. On every later boot the descriptor
already matches and the write is skipped after an O(1) probe
(`windows_acl.owner_only_dacl_matches`). That is cheap in context: once per
workspace per process, beside the `sqlite3.connect`, the migrations and the
FAISS index load already in that function — and `context.get_memory_for`
caches the store and is reached from a worker thread, not the gateway event
loop.

It is fail-soft (warn, keep going), which is the contract `restrict_to_owner`
documents for its callers: memory being unavailable is a supported degraded
state, so a read-only filesystem must not take init down.

> **Scope note.** With the default `db_path`, "the directory" *is* the data home
> (`config_dir()`), so a memory init tightens the whole home to owner-only. That
> direction is right — the home also holds the security policy, sessions and
> lessons, all private on the same boundary — but it is wider than memory and it
> is the only place in the tree that does it today. `memory.py`'s FTS index
> (`memory_index.db`) and its sidecars carry the same secrets; `memory.py` runs
> an owner-only pass on them in `MemoryStore._restrict_index_files`.

## File locking on Windows

`platform_compat.file_lock` / `acquire_lock` provide a genuine *blocking*
acquire on Windows, not a best-effort one. The catch is that `msvcrt.locking`'s
own "blocking" codes (`LK_LOCK` / `LK_RLCK`) are **not** the equivalent of
POSIX `fcntl.flock(LOCK_EX)`: they retry ~10 times at 1-second intervals and
then raise `EDEADLOCK`, so a naive wrapper would silently give up after ~10s
and run its read-modify-write with no exclusion — losing writes (this was the
root cause of the concurrent-memory-append data loss). The shim instead spins
on the non-blocking code (`LK_NBLCK`), with two behaviors by context. On the
asyncio **event-loop thread** the acquire is single-shot — a spin-sleep there
would freeze chat/heartbeat, so it takes the lock if free and otherwise fails
immediately. **Off the loop** (cron, home migration, app backends) it polls up
to a generous `_LOCK_TIMEOUT_SECS` ceiling — long enough to wait out a
legitimately long holder such as a data-home migration, rather than racing it,
yet bounded so a truly stuck/permission-denied fd still fails. Only `EACCES`
and `EDEADLOCK`, what a held byte reports, are retried; any other errno (a
closed fd's `EBADF`, a pipe's `EINVAL`) is about the fd itself and raises at
once with that errno. Either way, if the lock cannot be taken the acquire
**fails closed**: it raises rather than entering the critical section
unserialized, since proceeding lock-less is the exact fail-open that loses
writes. Non-blocking `try_acquire_lock` already used
`LK_NBLCK` and is unchanged.

### The ceiling is not Windows-only

`fcntl.flock` takes no timeout, so a bare POSIX acquire waits on a holder without
limit. That is not a wait but a **hang**, and on the boot path it cannot be told
apart from a slow start: `agents_spec_lock` → `file_lock(wait=True)` → `flock`
leaves the gateway alive with no port bound, no `KIROCREW_READY` line and nothing
logged at WARNING or ERROR, so an operator and a health check both keep waiting.

POSIX therefore polls `LOCK_NB` up to the same `_LOCK_TIMEOUT_SECS` and raises
the same named refusal, naming the ceiling and the reason. The bound costs the
common case nothing, because the ceiling is far longer than any in-tree critical
section (a sub-second read plus an atomic rename), so only a wait that has
stopped being a wait is refused. Retries cover contention only: `EAGAIN`,
`EACCES` and `EWOULDBLOCK` mean another holder has it, while any other errno is
about the fd itself and surfaces at once rather than being reported as a stuck
holder five minutes later. The sleep backs off to `_LOCK_POLL_MAX_SECS`, since a
kernel-blocking acquire wakes not at all and a flat 10ms poll would wake ~30k
times across the full ceiling.

One agent-spec rebuild, boot's included, waits that ceiling out once. The boot
rebuild takes `agents_spec_lock` at several install sites and each one treats a
refusal as best-effort work, so after the first refusal every later acquire in the
same rebuild refuses at once (`one_spec_lock_wait`). A stuck holder therefore
delays boot by one ceiling rather than one per site.

That polling happens only off the event-loop thread. On the loop, POSIX does
what Windows does: it makes one non-blocking attempt and refuses at once when the
lock is held, because a poll-sleep there would freeze chat and heartbeat. Off the
loop the two branches differ only in the poll interval: Windows polls every
`_LOCK_POLL_SECS` (10ms), and POSIX backs off from 10ms to `_LOCK_POLL_MAX_SECS`
(250ms). Bounding the wait does not change which caller wins it.

Failing closed is what makes the failure *reportable*: the gateway boot path logs
an install failure at ERROR, prints the repair command and verifies what landed
on disk, then binds its port regardless. A hang reaches none of that.
`_WIN_LOCK_TIMEOUT_SECS` and `_WIN_LOCK_POLL_SECS` are aliases of the
platform-neutral names.

### The five-whys log lock follows the same rule

`src/kiro_crew/builtin_skills/five-whys/scripts/five_whys.py` serializes each
mutating command on a `<log>.lock` sidecar, and it cannot import
`platform_compat`: a skill script is copied out of
the package and run as a bare `python3` file, so `kiro_crew` is usually not on
its path. Its `_flock` therefore applies the rule above itself, with the
helper's poll interval and ceiling. On Windows it polls
`LK_NBLCK` every `_LOCK_POLL_SECS` until the holder lets go, so a second
command against the same log serializes behind the first instead of failing
with `EDEADLOCK` after about ten seconds. Only `EACCES` and `EDEADLOCK` are
read as "held"; any other errno is about the descriptor and surfaces at once.
Past `_LOCK_TIMEOUT_SECS` it exits with "refusing to proceed unserialized"
rather than appending without the lock, and `_log_lock` unlocks only a lock it
took, because unlocking a range this process never held fails `EACCES` on
Windows and would replace that message. POSIX keeps its kernel-blocking
`flock`.

`test/test_five_whys_windows_lock.py` pins the wait against a fake CRT that
gives up on the blocking code as `_locking` does, pins the poll interval and
ceiling to the helper's, and its source scan fails any module under
`src/kiro_crew` that passes `LK_LOCK` or `LK_RLCK`.

## `os.kill(pid, 0)` is a process killer here, not a liveness probe

On POSIX, `os.kill(pid, 0)` is the idiomatic "does this pid exist?" test: signal 0
runs the permission and existence check without delivering anything. On Windows
CPython maps `os.kill(pid, sig)` onto `TerminateProcess(handle, sig)` for every
signal except `CTRL_C_EVENT` and `CTRL_BREAK_EVENT`, so the same expression
**terminates the process it is asking about** and then reports it alive. This is
not a portability wart that degrades to "unavailable" — it is a silent process
killer, and because pids are recycled the damage lands on whatever happens to own
that number now.

Route liveness through `platform_compat.pid_exists`, or `pid_liveness` when the
caller has to tell "gone" apart from "alive but not signallable by us". Both
preserve the POSIX semantics callers depend on — notably that EPERM means the
process EXISTS and must never be conflated with `ProcessLookupError` — and on
Windows they ask `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` instead of
signalling anything.

`test/test_windows_kill_probe_audit.py` enforces this as a tripwire rather than a
convention: it walks the AST of every module under `src/kiro_crew` and fails on a
raw signal-0 probe until the author either routes it through the shim or records
the site in `GATED_PROBES` with a justification for why it can never execute on
Windows. A second test rejects allowlist entries whose code has since moved or
gone, so an exemption cannot outlive what it covered.

The scope is deliberately only the signal-0 *probe* form. The tree contains many
raw POSIX call sites — `fcntl`, `resource`, `os.killpg`, `pty`, `termios` — and
nearly all are legitimately POSIX-gated implementation detail, so auditing them
here would bury the signal in noise; those are governed by the shim table in
[platform-compat](../system-specs/common/platform-compat.md) and by review. What makes signal-0 worth its own gate is that getting
it wrong is destructive rather than merely unavailable, and that the added-line CI
check cannot see a probe which arrives by a file move or a rebase. This test reads
the whole tree on every run.

## The agent tree gets a Job object ceiling, not a cgroup scope

On Linux, `sandbox.cgroup_scope_argv` bounds an agent subprocess and every
descendant it spawns as one cgroup: `TasksMax` is the fork-bomb ceiling and
`MemoryMax` the RSS-balloon ceiling. There is no systemd on Windows, so that
wrapper returns argv unchanged and logs a one-time loud
`SECURITY: cgroup v2 scope enforcement unavailable (not Linux)`. On its own that
would leave the agent and every MCP server it spawned with **no fork-bomb and no
memory ceiling at all**, a warning at boot rather than an enforced limit.

A **Job object** is the native equivalent: limits apply to every process in the
job, and a member's descendants join automatically.
`platform_compat.apply_job_limits` sets `ActiveProcessLimit` against the same
budget as `TasksMax` and `JobMemoryLimit` against `MemoryMax`, and
`sandbox.apply_windows_resource_ceiling` reads the **same** `resource_limits`
config as the cgroup path, but the Job object enforces only two of its keys:
`max_processes` and `max_memory_mb`. The others — `cpu_weight`,
`max_address_space_mb`, `max_cpu_percent`, `max_cpu_seconds`, `max_open_files`,
`max_total_memory_mb`,
`max_total_processes`, `max_user_processes`, `scope_memory_high_pct` and `slice_reclaim_trigger_pct` — are accepted but inert on Windows, and the gateway
logs one warning naming each one that is set. The memory limits count different memory:
`MemoryMax` charges resident pages, while `JobMemoryLimit` counts committed memory,
so on Windows an allocation is refused once the tree's commitments pass
`max_memory_mb`, even when little of it is in RAM. Size the key from commit charge
(Task Manager's "Commit size" column), not working set. Each key is accepted up
to the width of its Job field, 4294967295 for `max_processes` and 2^44 - 1 for
`max_memory_mb`; a larger value is refused with one warning and the default
ceiling applies. The process limits are not one-for-one, because
`TasksMax` counts every thread while `ActiveProcessLimit` counts processes — the
same number is therefore a looser bound here, though it still bounds a fork
bomb. The memory default is derived from `GlobalMemoryStatusEx` rather than the
POSIX `os.sysconf` probe, so it scales with the host on Windows too instead of
collapsing to a flat cap that a small machine could exceed. Enforcement is by denial, matching the cgroup
tier in practice: past the process limit the member's `CreateProcess` fails with
`ERROR_NOT_ENOUGH_QUOTA` (1816), and an allocation past the memory limit fails.

Two details are load-bearing rather than incidental:

- **The child is created suspended.** A Job object cannot be an argv prefix, so
  unlike the cgroup wrapper it has to be attached to a live pid — and job
  membership covers a member's *future* descendants only. Attaching to an
  already-running child would leave a window in which it could spawn descendants
  that escape the ceiling. Both ACP spawn sites and the source-monitor provider
  CLI transport therefore pass
  `creationflags |= CREATE_SUSPENDED`, apply the job, then call
  `platform_compat.resume_process_main_thread`. A process created suspended has
  executed no instructions, so it provably has no descendants: the window is
  closed by construction rather than merely made small. kernel32 has no
  `ResumeProcess`, so the resume enumerates the Toolhelp thread snapshot and
  resumes every thread owned by that pid.
- **`KILL_ON_JOB_CLOSE` is deliberately not set.** It would terminate the agent
  tree as soon as the last job handle closed, turning a resource ceiling into a
  process-lifecycle change (a gateway exit would kill running agents). Leaving it
  off also means the limits do not depend on a held handle: a job stays alive
  while processes are assigned to it. The agent tree's cleanup state keeps the
  handle, and ending that runtime ends the job after the exact-handle drain, so a
  member whose parent exited first goes too; a gateway exit just closes it.

### Sub-agent work as background work (opt-in)

With `agent.windows_background_qos` set to `true` (off by default), two
separate processes are marked as background work while still suspended, through
the same `apply_windows_resource_ceiling` seam: the process a chat's task runs
use, and the shared sub-agent runtime a chat's sub-agents use when the chat
cannot host them in its own process
(`session_allocation_parts.companions`). The process's Job object gets a
weight-based CPU share of 3 (Windows' default is 5), it moves to
`BELOW_NORMAL_PRIORITY_CLASS`, which the git, build and test processes it
starts inherit, and it gets EcoQoS (`SetProcessInformation(ProcessPowerThrottling)`,
what Task Manager's Efficiency mode sets). The priority class and the weight
only matter when the CPU is contended, so the chat you are in gets the CPU
first; EcoQoS asks Windows to lower clocks and prefer efficiency cores whether
or not it is, so it can slow that work on an idle machine too. A process a
person's own task run started (`FOREGROUND` start priority) is not marked, but
the process is cached per chat, so a person's task run that reuses one that
background work started runs marked until that process is replaced. Each
call fails soft: a build without EcoQoS logs once and keeps the other two.

Sub-agents that share the chat's own kiro-cli process, the default while
`agent.session_sharing` is on, are not marked: the chat runs in that process,
and a process-level hint cannot tell the two apart. Not covered yet: dedicated
sub-agent processes (session sharing off, `keep`, a remote workspace), the
`_bg` helper runtime, MCP gateway backends and cron scripts.

Windows pod teardown does not infer a clean stop from the gateway PID record
vanishing. Before `/End`, it opens an exact handle to the recorded gateway and
validates that handle's creation identity against the record, then retains exact
handles for attributed descendants. Toolhelp preserves the PPID on a living
direct child after its parent exits, so teardown performs a final snapshot of
the root after it becomes inactive. This catches the reported direct-child race
when creation follows the pre-signal snapshot and the root exits before the next
poll; every descendant already retained by exact handle receives the same final
scan. It does not claim to reconstruct a lineage through an intermediary that
was never observed and is already gone. A root that cannot be anchored, an
incomplete snapshot sequence, or a still-live retained handle fails closed: the
scheduled task and pod HOME are preserved. The refusal distinguishes the two
kinds of survivor: a process still active at the deadline is reported by pid
(with its `tasklist` line), while "enumeration failed" is reserved for the case
where nothing is live but a terminal snapshot never completed. There is no
token-only fallback in this backend; it is dispatched only on win32, and the
exact-handle primitives fail closed everywhere else. The existing Job object
remains a resource ceiling; `KILL_ON_JOB_CLOSE` is still deliberately unset, so
normal restart semantics do not change.


Failure modes are asymmetric on purpose. The **ceiling** fails soft — any Win32
error logs a SECURITY warning and returns `False`, because a missing ceiling must
not break the gateway. The **resume** is fatal when the pid still exists: a
process that is alive but frozen would masquerade as a running agent and hang the
session on the ACP handshake with no diagnosis, so it is killed and the spawn
fails loudly. If the pid is already gone there is nothing frozen, and the
handshake reports the real error instead.

`CREATE_SUSPENDED` is 0 on POSIX and both helpers return `False` there, so the
POSIX path is a plain unsuspended spawn with the cgroup scope doing the work.

## Win32 struct layouts live at module scope

Every `ctypes.Structure` subclass the Win32 helpers need is declared **once at
module scope** — `_ProcessEntry32`, `_ProcessMemoryCounters`, `_MemoryStatusEx`,
`_SidAndAttributes`, `_TokenUser`, and the Job object layouts `_IoCounters`,
`_JobObjectBasicLimitInformation`, `_JobObjectExtendedLimitInformation` and
`_ThreadEntry32` in `platform_compat_native` (read through `platform_compat`), plus
`_SecurityAttributes` in `mcp_gateway/transport.py` and `_VMStatistics64` in
`platform_compat_metrics` (read through `platform_compat`).
Declaring one inside the function that uses it is a **memory
leak**, not a style question: `ctypes.POINTER(T)` memoises `T -> POINTER(T)` in a
module-level dict inside ctypes that is never evicted, so a locally-declared
Structure pins a brand-new pair of type objects on every call. The affected
helpers are all polled — the dashboard's system-metrics endpoint, the RSS-recycle
watchdog, the process-tree walk behind `kill_process_tree`, the MCP pipe's
per-connection peer check, and the per-spawn Job object ceiling — so the gateway
would grow without bound on Windows alone, never reclaimed. POSIX is unaffected because those
branches read `/proc`, `sysctl` or `resource` instead of calling Win32.

Taking `ctypes.POINTER()` is what pins the type, so a struct that is only ever
instantiated (never pointed at) does not leak — but the distinction is too subtle
to rely on, and `test_platform_compat_windows_tree.py::TestCtypesStructsAreModuleScoped`
enforces the blanket rule by parsing each helper's source. That check runs on the
POSIX fleet too, where the Windows branches never execute.

## The RSS-recycle ceiling measures real trees on Windows

`session.watchdog_rss_max_mb` (default `4096`) recycles a
non-busy session whose process tree grows past the ceiling; a tree found
already over it is held at its own size. Its measurement is
`/proc`-based on POSIX. On Windows `get_session_rss_mb` delegates to
`platform_compat.proc_rss_tree_mb_for_pid`; a `/proc` read there would measure
every tree as 0 MiB, so the ceiling could never be reached.

That helper, **not** a Toolhelp parent->child walk, is the only safe route.
`th32ParentProcessID` is never cleared when a parent exits and Windows recycles
PIDs aggressively, so a raw walk can attach an unrelated subtree to a recycled
PID — which for this watchdog means recycling a *healthy* session. The helper
validates every parent->child edge against exact creation/exit times across two
snapshots, and treats an unreadable tree as `None` → 0 MiB so the ceiling never
fires on a guess. The cost is one enumeration per candidate instead of the single
shared `/proc` scan the POSIX sweep does per tick; `_build_child_map` therefore
deliberately has no Windows branch.

A process whose parent exited (a server a `cmd.exe` wrapper started, then left) is
out of that walk's reach, but it is still in the runtime's Job object, which
allows no breakaway. So the tick's reading adds the working sets of the job's
members outside the tree: one job query (`JobObjectBasicProcessIdList`) per
candidate on top of its one enumeration, still one enumeration per candidate. The
same members are the session's leftovers: a turn over the ceiling because of them
logs them with pid, size and name and posts one notice per turn, and ending the
runtime ends them with its job. Nothing ends one during a turn on Windows. A
runtime whose ceiling was not applied has no job, and is measured by its tree
alone. macOS sums each process's footprint over
libproc's live child lists (`platform_compat.darwin_footprint_tree_mb`).

## Directory links on Windows

`os.symlink` needs `SeCreateSymbolicLinkPrivilege`, which an ordinary
(non-elevated, non-Developer-Mode) Windows account does NOT hold, so it raises
`OSError [WinError 1314]`. Every feature that links a *directory* into place
therefore routes through `platform_compat.symlink_or_junction`, which falls
back to a directory **junction** — a reparse point that needs no privilege and
is followed transparently by reads and by `resolve()`/`realpath` (so
containment/escape checks still hold). Affected paths: app skill registration
(`apps/bridges_skills.py`), boot-time skill reconcile, and the dev-mode frontend dist
link (`frontend.ensure_dev_dist_symlink`). Because a junction is not reported by
`os.path.islink`/`Path.is_symlink`, code that must *detect or remove* such a
link uses `platform_compat.is_link_or_junction` / `unlink_link_or_junction` (an
app's backend asks it through the backend SDK, as the Notes app's `.trash`
guard does, whose refusal would otherwise be POSIX-only and let a Windows
junction redirect a trashed note out of the vault).
A *file* symlink has no junction equivalent, so the few tests that plant one
stay Windows-skipped in `test/windows-expected-failures.txt`.

## Running the gateway without the desktop app

The desktop app is a window around the gateway, not the gateway itself. On a
host where that window cannot render — a VMware or VirtualBox guest reached over
RDP, a VDI session, a server nobody signs in to — `kirocrew gateway` runs the
same server and dashboard with no Electron process at all, and you use the
dashboard from a browser. Try this when the desktop window still fails after the
software-rendering relaunch described under [Troubleshooting](#troubleshooting).

1. **Start the gateway.** From a source install, run `kirocrew gateway`. The
   desktop installer does not add the CLI to `PATH`, so from a desktop install
   call the bundled launcher by its full path:

   ```powershell
   & "<install dir>\resources\backend-dist\kirocrew-backend\bin\kirocrew.exe" gateway
   ```

   Leave that window open; closing it stops the gateway.
2. **Open the dashboard.** In a second shell on the same host, run
   `kirocrew token` (the same shim, with `token` in place of `gateway`) and open
   the link it prints within five minutes.
3. **Stay signed in.** The link sets an access cookie and a 30-day refresh
   cookie, and the dashboard rotates both before the access cookie expires, so
   you do not need a new link every 20 hours. You need one again only after
   30 days without opening the dashboard. The clocks are described under
   [Session duration](remote-and-mobile.md#session-duration).

Only one gateway listens on a port (`5476` by default). If you open the desktop
app while this gateway is serving, the app reuses it instead of starting a
second one, so you can switch between the browser and the app without stopping
anything.

What this does **not** give you is supervision. `kirocrew service install` has
no Windows backend: it exits 2 and points you to the desktop app or this
section. A gateway started this way stops when you sign out or close
its window, does not start at boot, and is not restarted if it exits.

### Updating a gateway that runs without the desktop app

A gateway started this way checks the same release feed the desktop app reads
and offers the update in Settings > About and in `kirocrew update`. Nothing
installs while it runs:

- **From the dashboard:** choose Update, then Restart. The restart verifies the
  signed installer (the feed's sha512, a valid Authenticode signature from the
  publisher the app pins, and a release feed offering a version newer than the
  one running), stops the gateway, installs the new version silently into the
  app's folder in the scope the app was installed in (all users or just you),
  and starts the gateway again on the same port. If the installer's own record
  of that folder is missing from the registry (rare; reinstalling the app once
  repairs it), the installer may put the new version in a subfolder or the
  default folder instead.
  `kirocrew restart` returns as soon as the installer takes over; the gateway
  answers again a few minutes later. Close other shells that run the bundled
  `kirocrew.exe` or `kirocrew.cmd` first: the install waits for them.
- **From a shell:** run `kirocrew update` (the bundled launcher). With the gateway
  running it verifies the release and arms it for the next `kirocrew restart`;
  with no gateway running it installs at once. `kirocrew stop` also installs an
  armed update, and leaves the gateway stopped.

While the desktop app itself is running on the host, none of this installs
anything: the app runs the gateway then and updates itself, so `kirocrew update`
points you at the app's own updater instead.

It follows the update channel you chose in the desktop app's Settings > About
(stable unless you picked insider), read from the app's settings for the same
Windows account; a channel your organization's policy requires wins. Change the
channel in the app: the dashboard of a gateway running without it does not.

An install whose updates someone else manages (it carries an `EXTERNALLY-MANAGED`
marker, beside the app or built into it) is not updated this way either: update it
the way its owner provides.

An install made for all users needs the gateway to run as an administrator to
update it. Any failed check leaves the old version in place: the dashboard
shows the reason, `kirocrew update` exits non-zero, and the installer's own log
is `desktop-update.log` in the data home.

## Troubleshooting

- **The desktop app starts and exits within seconds, no window** — on a host
  where Chromium cannot run a GPU process (VDI, a remote session, a driver it
  cannot use), `chromium.log` (next to `gateway-launch.log`) shows `GPU process
  exited unexpectedly` and ends with `GPU process isn't usable. Goodbye.`, and
  `gateway-launch.log` shows `renderer died` up to its reload limit. The app now
  relaunches itself once with software rendering
  (`--in-process-gpu --use-angle=swiftshader`) when the GPU process dies
  before the dashboard has loaded, and keeps that choice for the installed
  version under `gpuSoftwareFallback` in `%APPDATA%\kirocrew-desktop\config.json`; a
  new version tries hardware rendering again once. The launch log then reads
  `gpu: software rendering ACTIVE`. `--no-sandbox` is never applied: if the
  relaunched app still cannot start, every Chromium child is being blocked
  (typically an endpoint-security DLL injected into every process), which is a
  different failure and needs a process exclusion for the app, not a rendering
  switch.
- **A gray/blank window that exits, while `kirocrew gateway` plus a browser
  work fine** — that "different failure" above, seen from the other side:
  Chromium cannot start a sandboxed child process on this device at all, so the
  software-rendering relaunch does not help, because rendering is not what is
  failing.

  The app now says so on screen: once its reloads are spent, a native error
  dialog reports how many times the window process exited and with which code,
  and on Windows, when that code is `-2147483645` and no dashboard page had
  loaded yet, it also names this cause, states that the sandbox is not turned
  off, and has a button that opens this section. An older version shows only
  the black window; the log lines below are the same either way.

  `gateway-launch.log` (in `%APPDATA%\kirocrew-desktop\logs\`; a nightly install
  uses `kirocrew-desktop-nightly`) shows `renderer died` lines up to the reload
  limit. The exit code they carry is commonly `-2147483645`, which
  `chromium.log` beside it echoes as `exit_code=-2147483645`; that value is
  `0x80000003` (`STATUS_BREAKPOINT`) in hex, and Event Viewer may show it as
  unsigned `2147483651`. A different code does not rule this failure out — the
  launch check below settles it, not the number. It is not a graphics fault and
  not a shortcut or gateway problem: it is usually software that injects a DLL
  into every process (endpoint security, or a display driver such as
  DisplayLink), which the sandbox then refuses to admit.

  The same exit code also appears when a renderer loads and *later* crashes,
  which is an ordinary V8 abort and unrelated. What separates them is that this
  failure never renders anything, not even the brief boot splash: a window that
  showed the splash or the dashboard before dying is the V8 case, not this one,
  and the launch check below does not rescue it either.

  **First, confirm the sandbox is the failing component:** launch once with
  `--no-sandbox`. If the dashboard loads, continue below. If it still fails the
  sandbox is *not* the cause — try `KIROCREW_DISABLE_GPU=1` for a failing
  GPU/rendering path, then a reinstall for a damaged install; an
  endpoint-security exclusion cannot fix either. Do not keep `--no-sandbox`
  either way: it removes renderer, GPU and utility isolation for every child
  process, and it is a diagnostic rather than a setting.

  <details>
  <summary>How to pass a flag or set the variable on Windows</summary>

  **Fully exit Kiro Crew first.** This step is not optional: the app is
  single-instance, and a second launch hands its arguments to the instance
  already running and then exits, so the flag is silently ignored while the
  broken window still appears. Close it from the tray icon, then confirm no
  `KiroCrew.exe` remains in Task Manager > Details.

  **A one-off launch with a flag** — open Command Prompt and run the executable
  with the flag, so nothing about the installed shortcut changes. To get the
  exact path for *your* install, right-click the Start-menu entry and choose
  **Open file location**, then copy the target; a nightly or side-by-side build
  has a different product name, so do not assume the one below. On a normal
  stable per-user install (`perMachine: false`, no choice of directory) it is:

  ```
  "%LOCALAPPDATA%\Programs\KiroCrew\KiroCrew.exe" --no-sandbox
  ```

  **A one-off launch with the variable**, in the same Command Prompt window, so
  it applies to that launch only:

  ```
  set KIROCREW_DISABLE_GPU=1
  "%LOCALAPPDATA%\Programs\KiroCrew\KiroCrew.exe"
  ```

  To keep `KIROCREW_DISABLE_GPU` for a host that genuinely has no usable GPU,
  make it durable with `setx KIROCREW_DISABLE_GPU 1` (no elevation needed; it
  applies to new processes, so restart the app) or through **System Properties >
  Environment Variables**. Do **not** make `--no-sandbox` durable this way —
  editing the shortcut's Target keeps an isolation downgrade in place
  permanently: the installer preserves an existing shortcut on every update,
  arguments included, so the edit outlives each new version until you undo it
  by hand.

  </details>

  **The fix is a process exclusion for the Kiro Crew executable** in the
  endpoint security product managing the device. That addresses the cause and
  leaves the sandbox intact. To identify what to exclude, open Event Viewer >
  Windows Logs > Application and read the faulting module name in the
  `AppCrash` entry for the child process that died. Microsoft Edge uses the same
  Chromium sandbox, so if Edge renders normally the sandbox itself works on that
  device and the difference is that Edge is already excluded.

  **There is deliberately no supported way to make the sandbox opt-out
  durable.** A persistent switch would let anything running as the user disable
  process isolation invisibly, and the narrower Chromium hardening switches are
  not a usable substitute: their names are version-specific and silently ignored
  when wrong, and the most-cited one
  (`--disable-features=RendererCodeIntegrity`) has been a no-op since Chromium
  118 even though the Chrome enterprise *policy* of the same name still works.

  If instead the symptom is the agent's **commands** (`git`, `cr`, a build, a
  test run) being blocked, or failing with `EPERM`, while the app window itself
  is fine, that is a different case. On the default backend (KAS) the agent's
  shell is started by the KAS engine's `node.exe`, not by Kiro Crew's Python, so
  a rule against a script host starting PowerShell matches every shell call.
  Read the detection entry in your security console for the exact image path and
  detection id, then ask whoever administers endpoint security to scope an
  exception to that pair.
  [endpoint-security-blocking-spawned-tools.md](endpoint-security-blocking-spawned-tools.md)
  names which `node.exe` that is for each KAS route.
- **Desktop gateway recovery refuses to force-stop the port** - the Electron
  launcher uses `netstat -ano` to identify the listener, PowerShell
  (a cmdlet-free `[wmisearcher]` query of `Win32_Process`) with a WMIC
  fallback to read its command line, and
  `taskkill /F /PID` only after confirming a Kiro Crew executable or
  `python -m kiro_crew` process. Localized listener-state text is ignored.
  SSH forwards and unrelated processes are never terminated, and a failed or
  timed-out `netstat` probe is treated as unknown rather than as a free port:
  the launcher then tries to bind the port itself and starts the gateway only
  when that bind succeeds.
- **`port-owner: :5476 held by NON-KiroCrew pid=...` naming our own
  `python.exe`** - the launcher binds Windows gateway identity to the executable
  path it resolved. An install reached through a directory junction (a Toolbox
  `current` link) spells that path one way while Windows reports the running
  process by the directory the junction resolved to, and a version directory
  swapped under a running shell leaves a backend at a path the shell never
  resolved. Both are recognised: every trusted path is compared after
  `realpath` (junctions followed) on both sides, and the executables the
  CURRENT child was spawned from stay trusted after the resolver moves on. A
  `python.exe` the resolver never selected, at any other location, stays
  foreign: the shell still adopts a same-family gateway there, but never claims
  or kills it. Update to a build that includes this fix; until then, end every
  `kirocrew` process in Task Manager and relaunch the app.
- **`ModuleNotFoundError: No module named 'fcntl'`** — you installed a
  branch/commit that predates the Windows port. `fcntl` is a Unix-only Python
  stdlib module; it cannot be pip-installed on Windows. Update to a build that
  routes locking through `platform_compat`.
- **`ZoneInfoNotFoundError` / "No time zone found"** — install `tzdata`
  (`pip install tzdata`); Windows has no system IANA tz database.
- **"Python was not found" (Microsoft Store)** — a bare `python`/`python3` was
  resolving the Store alias stub; install a real CPython and ensure it precedes
  the stub on `PATH`.
- **`kirocrew stop` reports "No Kiro Crew gateway currently running"** — a
  localized Windows edition is *not* the cause: `find_listening_pids` identifies
  a listening row by its wildcard foreign address (`0.0.0.0:0` / `[::]:0`), which
  no edition translates, and treats the English `LISTENING` literal only as a
  defensive second signal. If it still finds nothing while the dashboard answers,
  locate the PID by hand with `netstat -ano | findstr :5476` and stop it with
  `taskkill /F /PID <pid>`.
- **Interactive SSO login panels** — not part of the open-source build on any
  platform, so this is not a Windows limit: `/api/sso-login` answers
  `{"error": "not available in OSS"}` unless an edition supplies its own
  handler. The web terminal itself works here on a
  ConPTY shell; only its tab title, completions and the live cwd handed to chat are POSIX-only (see
  the per-feature table).
- **A lesson or cron message lost its double quotes** — Windows PowerShell 5.1
  drops the embedded double quotes of a native command's argument before Kiro
  Crew starts, so `kirocrew learn add 'say "hi" now'` stores `say hi now` and
  nothing can tell. Pipe the text instead and pass `-` in its place:
  `'say "hi" now' | kirocrew learn add -`. The same `-` works for the `cron add`
  message (not for a `--command` job, which keeps `-` as typed), `cron update
  --message`, `cron preview --message` and `chat -m`. A
  pipe sends the text in `$OutputEncoding`, so for text beyond ASCII set
  `$OutputEncoding = [System.Text.UTF8Encoding]::new()` first.

## Related

- [README](../../README.md) — quick-start Platforms note
- [install](install.md) — the build-target table shared with macOS and Linux
- [platform-compat](../system-specs/common/platform-compat.md) — the cross-platform shim table
- `src/kiro_crew/platform_compat.py` — the cross-platform shim
- `make.ps1` — the Windows build driver
