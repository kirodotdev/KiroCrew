# Installing and Running Kiro Crew

This guide covers every way to install Kiro Crew, the first-run setup, how to
verify the install, and how to troubleshoot the failures that actually happen.

Builds use plain `pip` + `npm`/Vite + `pytest`, driven by the repo-root
[`Makefile`](../../Makefile). There is no proprietary build tooling.

> **Platforms: macOS, Linux, and Windows.** macOS and Linux use the `Makefile` /
> `setup.sh` paths below. Windows supports both the signed desktop installer and
> a native Python source install (`.\make.ps1 build`, launched via
> `.\.venv\Scripts\python.exe -m kiro_crew gateway`); all POSIX-only process,
> signal, file-lock and metrics calls route through `kiro_crew.platform_compat`.
> See [windows-install.md](windows-install.md) for the Windows walkthrough.

---

- [Prerequisites](#prerequisites)
- [Install paths](#install-paths)
- [Build targets](#build-targets)
- [First run](#first-run)
- [Configuration](#configuration)
- [Verify the install](#verify-the-install)
- [Running as a service](#running-as-a-service)
- [Linux: the agent sandbox and unprivileged user namespaces](#linux-the-agent-sandbox-and-unprivileged-user-namespaces)
- [Troubleshooting](#troubleshooting)
- [Uninstalling](#uninstalling)
- [Removing user data](#removing-user-data)
- [Clean reinstall](#clean-reinstall)
- [Data retention details](#data-retention-details)
- [Next steps](#next-steps)

---

## Prerequisites

| Requirement | Needed for | Floor |
|-------------|------------|-------|
| **Python** | Backend | `>= 3.12` (`requires-python` in `pyproject.toml`; `make build` provisions a 3.12 `.venv` by default) |
| **Node.js + npm** | Building the dashboard | `>= 22.12.0` (`website/package.json` `engines`; Node 24 LTS recommended); on x86_64 Amazon Linux 2, the glibc-217 fallback installs Node 24 because official builds need a newer glibc (no glibc-217 arm64 build is available) |

Node is only needed to *build* the dashboard. The prebuilt wheel, the DMG, the
AppImage, and the Linux `.deb` / `.rpm` packages all ship the dashboard already
bundled, so end users of those artifacts need neither Node nor a compiler.

### Default agent backend: KAS

Kiro Crew drives its agent over the
[Agent Client Protocol](https://github.com/zed-industries/agent-client-protocol)
(ACP). Other ACP backends can be selected with `agent.acp_backend`. A fresh
configuration uses the KAS harness, which always runs Kiro Crew's own bundled
KAS engine, at the version this release pins. A saved `agent.acp_backend: kiro`
runs on it too, so no `kiro-cli` is needed. The `route:` line in the KAS backend
section of `kirocrew doctor` names the engine this host uses.

The engine signs in with Kiro Crew's own sign-in: sign in to Kiro on the dashboard's **Kiro account** page, or run
`kirocrew kas login` on the gateway host.
An existing `kiro-cli login` is not read. On the first dashboard launch the
**Set up Kiro** page shows the sign-in, or the reason the engine cannot start
here (the engine download or its error, the sandbox, the agent specs), and
offers a **Use other coding agents** picker so another configured harness can
finish setup instead. On a host the engine cannot run on, pick another harness.

### Embeddings: nothing to install

Semantic memory and the knowledge library need no setup step. Embeddings run
**in-process** through the vendored llama-cpp-python runtime, so there is no
separate server and no HTTP hop. On first start the gateway downloads the
Qwen3-Embedding-0.6B GGUF (about 610 MB) in the background over HTTPS, verifies
it against a pinned sha256, and installs it under `~/.kiro/crew/models/`.

While the model is absent (first boot, download in flight, or a failed
download), memory search degrades to keyword/FTS search and picks embeddings up
automatically once the model lands, with no gateway restart. Two escape
hatches exist for mirrored or airgapped installs:

- `KIROCREW_EMBED_MODEL_URL` (or `memory.embed_model_url`) points the download
  at a mirror. The sha256 pin still verifies whatever it fetches.
- `KIROCREW_EMBED_MODEL_PATH` (or `memory.embed_model_path`) runs a local GGUF
  of your own instead. In that mode the default model is never downloaded.

`memory.embedding_provider` accepts `llama_cpp` (the default, in-process) and
`ollama_http`, which sends memory and knowledge text to the Ollama server at
`memory.ollama_url` (set `memory.ollama_model` and `memory.embedding_dim` to
match its model). Any other value in an old config, `ollama` and `none`
included, is coerced to `llama_cpp` on load.

Global V1 retains its existing session-start memory retrieval. Crew Member V2
injects current persona, permanent rules and admitted project guides every turn;
facts and past experiences are retrieved through the explicit `memory_recall`
tool. All stores share one model and inference worker. The interactive
`memory.embedding_threads` default is 4, capped at one core below the CPUs the
process may run on -- which a CPU-set restriction (`--cpuset-cpus`, `taskset`)
narrows below the host's core count -- and never below one thread, so the event
loop keeps a core wherever
there is one to spare; where the process may use 12 or more CPUs the default is 6; `memory.embedding_bulk_threads` remains 1. The value 4 means that default policy, so 4 cannot be pinned
where the process may use 4 or fewer, or 12 or more CPUs (there a 4 runs 6; set 3 or 5 to stay low); any other explicit setting is
honored up to that same count. Bulk threads may be 0 to inherit the normal
setting. Background jobs share the configured bulk
duty cycle, while waiting interactive queries take priority. A full inference
queue leaves new rows pending and permits keyword retrieval, so additional
members do not create unbounded native work.

A member's memory store is chosen when the member is created and cannot be
rebound afterwards. Existing members, including the default assistant
selection, keep their declared V1 memory after upgrading. To give a Bot private
V2 memory, create a new crew member: new members receive V2 automatically,
starting empty, and V1 stores remain available for an explicit copy of selected
starting knowledge. A V2 member never falls back to V1 on failure.

## Install paths

### Which path on Linux

**Start with the one-line install below.** It is the smoothest Linux path and
the one that needs the fewest decisions: it puts `kirocrew` on your `PATH` at a
stable location, which is what makes `kirocrew service install` — and therefore
the [AppArmor profile](#linux-the-agent-sandbox-and-unprivileged-user-namespaces)
the agent sandbox needs on Ubuntu 23.10+ — reachable in the first place. You
work in the dashboard through your browser at `localhost:5476`.

Install a **desktop package** (`.deb` / `.rpm`) *in addition* when you want the
things only the Electron shell provides: an application-menu entry and icon, a
native window with persisted geometry, a dock/taskbar badge, a system-wide hotkey
to summon the dashboard, a gateway that starts and stops with the app, and
in-app updates. The packages install to a fixed path under `/opt`, so the same
PATH and AppArmor mechanics that make the one-line install work apply to them
too.

The **AppImage** stays available for hosts where you cannot install a system
package (no root, an unsupported distro). It needs FUSE present, and it provides
no `kirocrew` launcher on `PATH`. On a distro that restricts unprivileged user
namespaces, keep the AppImage at a durable path and attach the manual AppArmor
profile described in the sandbox section; moving or renaming the AppImage breaks
that path binding. Prefer a package where you can.

| You want | Use |
|---|---|
| The dashboard, a terminal, scheduled work, a server | **One-line install** (a) |
| A desktop app on Debian/Ubuntu | **`.deb`** (d) |
| A desktop app on Fedora / RHEL / CentOS Stream / Amazon Linux 2023 | **`.rpm`** (d) |
| A desktop app with no root and no package manager | **AppImage** (d) |
| A container host | **Docker** ([guide](docker.md)) |
| To work on Kiro Crew itself (follows a branch; `main` is Nightly) | **From source** (b) |

### a. One-line install (fastest)

Installs a prebuilt, sha256-verified wheel from the release CDN. No clone, no
npm, no local build:

```bash
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
```

On Linux (glibc 2.28+) and macOS 11+ the installer takes the platform wheel,
which already carries the [built-in KAS engine](#first-run) this release pins,
so there is nothing more to download. Anywhere else it takes the plain wheel and
then runs the new `kirocrew kas install` to download the engine (about 55-70 MB
for your platform). On x86_64 Linux with glibc 2.26 or 2.27, such as Amazon
Linux 2, that download is an Amazon Linux 2 build of the same engine. If that download fails, for example on a host with no access
to the CDN, a first install exits 1 with the command to retry, and the gateway
tries again when it starts; a re-run over an existing install, and an LTS install
that is not signed in yet, keep exit 0. On a host that cannot run the engine at all (no build for its
platform, or a glibc older than the engine needs), Kiro Crew stays installed and
the installer says why a chat on the default agent cannot start there in place
of its next steps. A first install then exits 3; a re-run over an existing
install, which is what `kirocrew update` does, exits 0. Pass `--no-kas` (or set
`KIROCREW_INSTALL_KAS=0`) to skip the download; nothing is saved, and the gateway
installs the engine when it starts:

```bash
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh -s -- --no-kas
```

`stable` is the default channel. Track a faster one, or pin an exact version:

```bash
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh -s -- --channel insider
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh -s -- --version 0.6.0
```

`stable` suits everyone, `insider` is for power users who want features days to
weeks early and accept the new bugs that arrive with them, and `nightly` is
untested `main` HEAD for us and contributors. The
[Release channels](../../README.md#release-channels) table has the full
comparison; re-running the installer with a different `--channel` is how a CLI
install moves between lanes.

#### Pinning an exact version

**The minimum pinnable release is `0.1.2`.** `--version` resolves an immutable
per-version signed manifest, and a pinned install fails closed when that
manifest does not exist. Manifest signing was enabled during the `0.1.x` line,
so `0.1.0` and `0.1.1` are published but carry no signed manifest and cannot be
installed by the installer. Every release from `0.1.2` onward can be pinned.

**These two releases will not be backfilled.** Signing an already-published
digest today would create a fresh attestation for bytes that no signing
pipeline produced, which asserts a provenance the project cannot re-establish
after the fact. Backfilling would also widen the trust surface for two releases
that are several minor versions behind current `stable`.
Their artifacts stay published and their `SHA256SUMS` stays fetchable for
archival inspection, but the installer has no checksum-only path, so it will
not install them.

If a rollback runbook pins `0.1.0` or `0.1.1`, change it to `0.1.2` or later,
or drop `--version` to take the current `stable` release. A pinned run that
cannot resolve a manifest prints this policy and that remedy rather than only
the URL it tried, because the same failure also covers a version string that
was never published at all.

The installer verifies the wheel's digest against the signed manifest and
refuses to install on a mismatch; there is no checksum-only fallback. It uses
`pipx` when available, otherwise it creates a managed venv **beside** the data
home (`~/.kiro/crew-venv`, override with `KIROCREW_VENV`) and symlinks
`~/.local/bin/kirocrew` at it. A relative `KIROCREW_HOME` or `KIROCREW_VENV` is
taken from the directory the installer runs in, and a `KIROCREW_HOME` of `~`
or `~/...` from your home folder. The venv is deliberately not nested
inside the data home, so no whole-home operation can ever delete the live
interpreter. The selected channel is recorded to `~/.kiro/crew/channel`.

Before it downloads anything, the installer checks free space. It stops, naming
the directory, when the disk beside the data home (where the managed venv and
Python go) has less than about 1800 MB free or the temp directory has less than
about 400 MB (set `TMPDIR` to use another). An update of a managed venv asks for
the same 1800 MB beside the data home before it downloads anything. A step that still runs out of space
says so in plain words, and a failed first install removes the managed venv it
started. The Python it downloaded to `~/.kiro/crew-python` stays, so a re-run
does not fetch it again.

Updates to a managed venv (`kirocrew update`, an approved in-app update, and the
gateway's automatic update) build each new version as its own tree beside it,
`crew-venv-<version>` (about 1100 MiB with its dependencies), and switch the
`crew-venv-current` link to it. After each update the engine keeps the current
tree, the previous one (a recovery target), and any tree a running `kirocrew`
process still uses; older ones are removed. A direct installer run still
rebuilds the fixed `crew-venv` in place (and a pipx install reinstalls into its
own venv). `kirocrew service install` run from the fixed `crew-venv` names its
launcher through `crew-venv-current` in `ExecStart`, so the next service start
after an update runs the version the update installed; it keeps the venv's own
launcher only where the sandbox profile below cannot cover the update trees too.
A unit an earlier build installed from the fixed `crew-venv` names that tree's
launcher, so after an update it keeps starting the version the installer put
there. `kirocrew service status` and `kirocrew doctor` then
print one line that names the loaded program and the fix: for the system unit,
run the `crew-venv-current/bin/kirocrew service install` it names (without
`sudo`; it asks for sudo itself); for the per-user unit, point `ExecStart=` in
the unit file at that path and run `systemctl --user daemon-reload`. A re-run and an update both install the new version with every
optional extra the install being replaced has, and a re-run whose carried extra
cannot be installed fails and keeps the previous install. Neither carries a
package that is not a declared extra (such as `faiss-cpu`): each names, once,
the packages the previous install had that the new one does not, with the
`pip install` command that adds them back (a package installed from a local
path or a URL is named without one: reinstall it from where it came from). The
update that ships this note is still built by the older running version, so
that first update prints none. A gateway that is running during the re-run keeps the old version
loaded while it reads the new files. The installer never restarts it: when it
finds one running (an active `kirocrew` systemd unit, the
`dev.kirocrew.gateway` launchd agent, or a `kirocrew gateway` process holding
the data home's `gateway.lock`), it ends with a warning that names the restart
command for that setup, such as `systemctl --user restart kirocrew`. Run it
straight away. On a host that restricts unprivileged user
namespaces and uses the `kirocrew-userns` AppArmor profile, the profile is
attached to the launcher of every `crew-venv-<version>` tree, so it keeps
applying after an update. A profile attached to one tree's exact path (one an
earlier Kiro Crew wrote, or one written where the directory holding the install
is not owned by the service's account alone) does not: run
`kirocrew service install` again after the update so the profile follows the
new launcher. The gateway's automatic update waits for you instead of applying
there, and `kirocrew doctor` reports the attachment under Sandbox.

The installer provisions its own Python by default instead of depending on the
system one: it downloads a SHA-256-pinned [uv](https://docs.astral.sh/uv/)
binary (an installed `uv` on `PATH` is deliberately never executed -- `PATH`
commonly leads with agent-writable directories), then installs a
[python-build-standalone](https://github.com/astral-sh/python-build-standalone)
CPython 3.12 into a user-owned directory beside the data home
(`~/.kiro/crew-python`, override with `KIROCREW_PYTHON_DIR`), with no
`python3.12` link added to `~/.local/bin` (`uv python install --no-bin`). No package
manager, no sudo, and the prebuilt interpreter runs on old-glibc distros
(CentOS 7) whose base repos never reach 3.10. Pass `--system-python` (or set
`KIROCREW_MANAGED_PYTHON=0`) to run on a system Python 3.12+ instead — the
choice is sticky: it is recorded in the data home (`python-mode`, next to
`channel`), so later installer runs keep it without the flag; opt back in
with `--managed-python`.
Installs that predate the managed default migrate onto it at their next
direct installer run — on a managed venv, an update applied from the
dashboard, by the CLI's update command or by the gateway's automatic update
keeps its current interpreter — unless
they recorded the `--system-python` opt-out. A re-run resolves the
interpreter through the pinned uv binary; an already-provisioned interpreter
is reused rather than re-downloaded.
If the managed
interpreter cannot be downloaded and a usable system Python 3.12+ exists, the
run falls back to it with a warning (and retries the managed default next
time); air-gapped hosts can point `KIROCREW_UV_URL` at a mirror of the uv
release tree and `UV_PYTHON_INSTALL_MIRROR` at a mirror of the interpreter
archives — the pinned SHA-256 digests are enforced either way. With no usable
system Python, a failed download stops the install, and its last line names the
download that failed and these settings. Behind a
TLS-intercepting proxy, uv's own bundled certificate roots refuse the
interpreter download (`UnknownIssuer`) even when the system trusts the proxy's
CA, so the installer retries that download once on the system certificate store
(`UV_NATIVE_TLS=1`); a `UV_NATIVE_TLS` you set yourself is left as it is. The signed
installer never pipes an unsigned third-party script into a shell: uv is
fetched as a tarball and verified against pinned digests, exactly like the
wheel itself. On a terminal the wheel download draws curl's progress bar and
the slow steps (venv creation, pip) draw a single live progress line.
`KIROCREW_INSTALL_PLAIN=1` turns that off, which is also what a piped or logged
run gets: the download is silent, a slow step prints a `still running` line
every 30 seconds, and each step ends with one `done` line. When it finishes it prints the next step: `kirocrew gateway` to
start now, or `kirocrew service install` to run it as a service.

Dependencies are installed from **prebuilt wheels only** (`pip
--only-binary=:all:`), so the install never needs a C compiler or `-dev`
headers on the host. pip picks the newest release of each dependency that
publishes a wheel the host can run; on a host where no release does (its glibc
is older than every candidate's manylinux floor, or the architecture has no
wheel), the installer stops before any build starts and names the platform and
the packages, instead of failing deep inside a compiler run. Use a newer host,
or — on a host that does have a toolchain and the headers — opt back into
compiling with `KIROCREW_ALLOW_SOURCE_BUILDS=1`. The same policy applies to
`install.sh`'s editable install (the dependency set only; the local kirocrew
tree is still built) and to the update engine that builds the shadow venv on a
managed-venv install, where an extra an update or an installer re-run carries
with no wheel for the host also fails it; uninstall the package that has no
wheel from the existing install to stop carrying that extra.
The opt-in is not remembered. To compile a dependency
during an update, run `KIROCREW_ALLOW_SOURCE_BUILDS=1 kirocrew update` from a
shell where the toolchain is on `PATH`: that command builds with the shell's own
environment, while the gateway's automatic and approved updates run their build
steps on the trusted system `PATH` only.

### b. From source (development)

Build the dashboard, install the backend into a local virtualenv (`.venv`), and
run the gateway straight out of `src/`:

```bash
make build                                   # npm build + editable backend install into .venv
PYTHONPATH=src python -m kiro_crew gateway   # -> http://localhost:5476
```

**This is the contributor layout, not an end-user install.** `make build` and
`install.sh` both build the clone they run in, so the install follows the
clone's checked-out branch rather than a release lane. On `main` that is the
Nightly lane: the version reads `0.X.0.devYYYYMMDD`, ahead of the Stable
release the desktop app and the [one-line install](#a-one-line-install-fastest)
follow. `install.sh` says which lane it is building, at its start and at its
end.

Updating follows the same branch. `kirocrew update` (and the dashboard
**Update** button) fetches `origin/<branch>` and hard-resets the clone to it
when the clone is only behind. A clone that is both ahead and behind — local
commits `origin/<branch>` lacks, plus new ones from it — is refused, because the
reset would discard the local commits; `kirocrew update --force` discards them
deliberately. A clone that is only ahead is reported up to date. A detached
checkout, such as a release tag, is on no branch: `kirocrew update` moves it to
the first of `main`, `mainline` and `master` that `origin` has, and refuses <!-- wokeignore:rule=master -->
when `origin` has none of them. When the release has commits that branch lacks, the
update is refused and names both ways on: `kirocrew update --force` moves to the
branch, and the release tag keeps the release's commits. A checkout detached exactly at a release tag can
instead take `kirocrew update --release VERSION`, which fetches only the release
tag of VERSION and moves to it, and does nothing when the checkout is already on
that release or a newer one; this is what **Update** runs on a cloud crew from a
release-build hub. After the reset the update rebuilds the
dashboard (`npm ci` + `npm run build` in `website/`) and writes that output to
`logs/frontend-build.log` in the data home; on Windows no log is written, so
that output is not kept. If the build fails, the update still installs the new
revision's dependencies, then stops before restarting, names that file (or, with
no log, says so: run `npm ci` and `npm run build` in `website/` to see the
output), and the gateway keeps running its current version: a restart would
pair the new backend with the previous dashboard bundle. Fix the cause the log
names, then run `kirocrew update` again before restarting: it builds the
dashboard when the one in place comes from another version, also when the code
is already up to date, as after a `git pull`. With uncommitted changes or local
commits it tells you to run `make build` instead; on a release tag, run
`make build` yourself, because a plain `kirocrew update` moves to a branch. A clone with no `website/` or
no `npm` skips the build and keeps the bundle it has; the update says so when
that bundle is from another version. To follow a release lane on a laptop or server,
use the one-line install: it updates from the channel's signed release feed and
has no git history to diverge.

On Windows the same targets run through `make.ps1`, because `make` is not part
of a Windows install and the Makefile's recipes are POSIX-shaped
(`.venv/bin/pip`, `rm -rf`, `bash ensure-*.sh`):

```powershell
.\make.ps1 build                             # same steps, same artifacts
$env:PYTHONPATH="src"; .\.venv\Scripts\python.exe -m kiro_crew gateway
```

The venv interpreter is named explicitly rather than a bare `python`: the
dependencies live only in `.venv`, and on Windows a bare `python` resolves to the
system interpreter (or the Microsoft Store alias stub), which would fail at
import. `.\.venv\Scripts\Activate.ps1` first is the other way, after which
`python` and `kirocrew` both resolve inside the venv.

The two drivers expose the same target set, and
`test/test_build_target_parity.py` fails the build if one gains a target the
other lacks. Differences are confined to what the platform forces: a Windows
venv puts its executables in `.venv\Scripts\`, and the macOS-only
`resign-macos-libs.sh` step has no Windows counterpart.

`make build` runs four steps:

1. **`frontend`**: `npm ci` (or `npm install`) + `npm run build` in `website/`,
   and installs `website/electron`'s own deps last — it is a separate npm
   package the `website/` install never reaches, and `npm test` in `website/`
   needs it.
2. **`backend`**: creates `.venv` and runs an editable install with the `dev`
   extra (`pip install --only-binary :all: -e ".[dev]"`). Dependencies come
   from prebuilt wheels only, as in `install.sh`, so an older host (Amazon
   Linux 2) gets the newest releases that have a wheel for it instead of a
   source build. `KIROCREW_ALLOW_SOURCE_BUILDS=1 make build` lets pip compile
   instead, on a host with a toolchain and the `-dev` headers.
3. **stage**: `.venv/bin/python -m kiro_crew.frontend stage .` makes
   `website/dist` the served `src/kiro_crew/static/dist`: a link to
   `website/dist`, or for an edition a link to a fresh private copy. It waits at
   most 30 s for the staging lock a Kiro Crew build holds. `make wheel` stages
   the same way; `make backend-bin` does not, since its bundle copies
   `website/dist` itself, so it needs no Python for this. `make frontend` alone
   does not stage either: a checkout whose `static/dist` is still a real
   directory keeps serving that old copy until a stage turns it into the link.
   A gateway already running when that happens, one whose build routes were
   resolved from the directory, needs a restart; the stage says so.
4. **engine**: `.venv/bin/kirocrew kas install --if-in-use` installs the built-in
   KAS engine this checkout pins (a no-op when it is already there). A source
   checkout prefers that engine like every other build, so the build never ends
   without it: a failed download fails `make build` with the retry command, and
   a host that cannot run the engine passes with a note, and so does a build an
   agent runs inside its sandbox, where the gateway installs the engine instead. `setup.sh`,
   `minimal_install.sh` and `install.sh` install the engine too; a failed
   download fails them at the very end, after their other steps.

Both targets bootstrap their toolchain first (`ensure-node.sh`,
`ensure-python.sh`) and fall back to whatever is on `PATH` if that fails.
`ensure-node.sh` gives each probe (`node -v`, `mise which node`) 10 seconds
(`ENSURE_NODE_PROBE_SECS` changes it). When a probe runs out, the script ends
the probe's whole process group, says which binary did not answer, and tries
the next node it knows. A version-manager shim that cannot find its tool can
otherwise run itself again forever. The
backend target refuses to build a venv from an interpreter older than 3.12,
matching `pyproject.toml`'s `requires-python`, rather than letting dependency
resolution backtrack or the package fail at import. `ensure-python.sh` also
skips any interpreter whose throwaway `--without-pip` venv cannot run python,
such as a shared-libpython build behind a launcher wrapper (Toolbox's kirocrew
Python), and moves on to the next candidate or mise.

`setup.sh` asks before it adds `~/.local/bin` to `~/.bashrc` or `~/.zshrc`; it
only ever appends to them, and on `n` leaves them untouched.

`make.ps1` resolves the same toolchain but installs none of it: the bootstrap
scripts' install paths are `curl … | sh`, so on Windows it searches (`py`
launcher first, then `PATH`, skipping the Microsoft Store alias stub) and prints
the `winget` command to run if nothing usable is found. It honors the same
`<data-home>/python-bin` and `node-bin-dir` markers those scripts record. The
`desktop` and `backend-bin` targets are the exception: they delegate to
`packaging/build-desktop.sh`, which provisions its own `uv` and
python-build-standalone interpreter on every platform.

After the backend target runs, `bin/kirocrew` resolves its real install root,
sets `KIROCREW_PROJECT_DIR`, and delegates to `.venv/bin/kirocrew`. That console
script comes from the editable package metadata (`kiro_crew._bootstrap:main`),
so the virtual environment makes `src/kiro_crew` importable without the wrapper
modifying `PYTHONPATH`; caller-provided entries pass through unchanged.

Any CLI subcommand works the same way, for example
`PYTHONPATH=src python -m kiro_crew setup` or `... doctor`.

The equivalent by hand:

```bash
git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git
cd KiroCrew
cd website && npm install && npm run build && cd ..
pip install --only-binary :all: -e ".[dev]"   # contributor tooling, matching `make backend`
kirocrew kas install                          # the built-in KAS engine, matching `make build`
```

Drop `--only-binary :all:` to let pip compile a dependency on a host with a
toolchain, as `KIROCREW_ALLOW_SOURCE_BUILDS=1` does for `make backend`.

### c. Self-contained pip wheel

Produce a wheel that bundles the pre-built dashboard, then install it anywhere
with a suitable Python:

```bash
make wheel                # builds the frontend, then python -m build --wheel -> dist/
pip install dist/*.whl
kirocrew gateway          # -> http://localhost:5476
```

The published wheel is tagged `py3-none-any` and carries the supported
platforms' vendored llama.cpp libraries in its package data, so one wheel serves
every supported OS and architecture:
`dist/kirocrew-<version>-py3-none-any.whl` (for example
`kirocrew-0.1.2-py3-none-any.whl`). The dashboard is folded in by the custom
`BuildWithFrontend` build step in [`setup.py`](../../setup.py), which also
bundles `CHANGELOG.md` so the dashboard's changelog view works on a wheel install
with no source tree.

The pip install name is **`kirocrew`**; the import package is `kiro_crew`.

#### Installing a PUBLISHED wheel with pip

Kiro Crew is not on PyPI, and a different project named `kirocrew` is. pip
pools the candidates from every index it is given and takes the highest
version, so `pip install kirocrew` and any `--extra-index-url` form that adds
the channel index beside PyPI install that project instead of Kiro Crew. Both
supported forms below take `kirocrew` from one source only:

```bash
# 1. Track a channel with uv. The channel index is a PEP 503 simple index, and
#    uv's default index strategy (first-index) takes `kirocrew` only from the
#    first index that lists it; PyPI serves only the dependencies.
cat > kirocrew-uv.toml <<'EOF'
[[index]]
url = "https://updates.crew.kiro.dev/feed/stable/simple/"
EOF
uv tool install --config-file kirocrew-uv.toml kirocrew
#    uv stores the index in the tool's receipt, so `uv tool upgrade kirocrew`
#    stays on the channel. Into a venv you manage, the same file works with
#    `uv pip install --config-file kirocrew-uv.toml kirocrew`.

# 2. Pin one exact wheel by hash, with pip or uv. The channel's latest-cli.json
#    names the current wheel_url and sha256 (every version directory also
#    publishes a SHA256SUMS file beside the wheel). pip verifies the hash and
#    consults no index for Kiro Crew itself, so there is no name to squat.
curl -fsS https://updates.crew.kiro.dev/feed/stable/latest-cli.json
pip install "https://download.crew.kiro.dev/cli/stable/<version>/kirocrew-<version>-py3-none-any.whl#sha256=<sha256>"
```

Form 1 suits `stable` and `nightly`. The `nightly` index lists only prerelease
versions, which uv then takes without a flag. The `insider` index lists stable
releases beside its release candidates, and uv takes a prerelease only when it
must, so form 1 there installs the stable release; `--prerelease allow` would
fix that but also lets uv pick prerelease versions of third-party
dependencies. Use form 2 for `insider`.

Create the venv and run either form under `umask 022`. Under umask `002`,
`python -m venv` and pip leave the venv group-writable, and `kirocrew service
install` then refuses to attach the
[AppArmor profile](#linux-the-agent-sandbox-and-unprivileged-user-namespaces);
`chmod -R g-w <venv>` repairs an existing install.

Swap `stable` for another channel in the URLs. The two names split by
class as a convention — `updates.crew.kiro.dev` for mutable pointers and indexes,
`download.crew.kiro.dev` for the bytes — and today both alias the same
distribution, which is why `KIROCREW_CDN_BASE` (or `cli.sh --cdn`) overrides both
at once. Use the documented name for each class rather than relying on the
aliasing.

Form 2 pins a byte-exact artifact and consults no index for the `kirocrew` name,
so it is also the one to use when a deployment must pin a byte-exact artifact
anyway — a locked requirements file, an airgapped mirror, or a reproducible
image build. The in-place upgrade
command Kiro Crew emits for a plain-pip install uses the form-2 pinned wheel for
exactly this reason, and when it cannot fetch or verify the signed wheel it
reports that and points at the channel's artifact directory rather than fall
back to a name-resolving pip command. Form 1 tracks a channel hands-free.

Installed console script:

| Command | Entry point |
|---------|-------------|
| `kirocrew` | `kiro_crew._bootstrap:main` |

`pyproject.toml`'s `[project.scripts]` declares `kirocrew` and nothing else.
Because a `[project]` table exists, setuptools reads the entry points from
there and ignores `setup.cfg`'s `console_scripts`, so `kirocrew` is the only
command installed on `PATH`.

Optional extras. Kiro Crew is not on PyPI, so `pip install "kirocrew[voice]"`
would fetch the unrelated PyPI project of that name — install an extra's own
distributions into the environment that runs the gateway instead (e.g. `pip install "boto3>=1.34,<2"
"amazon-transcribe>=0.6.3,<1" "pywhispercpp>=1.5.3,<2"` for `voice`). The dashboard
prints the exact command, already pointed at the right interpreter. On a
`cli.sh` managed-venv install, an update and an installer re-run keep every
extra the existing install has, and name any other package they did not carry,
with the command that adds it back.

| Extra | Adds | For |
|-------|------|-----|
| `voice-aws` | `boto3`, `amazon-transcribe` | AWS Transcribe provider without the local recognizer |
| `voice` | `voice-aws`, `pywhispercpp` | Full speech-to-text transcription |
| `otlp` | `opentelemetry-exporter-otlp-proto-http` | Kept for compatibility: the OTLP/HTTP exporter is now a base dependency at the same pin. Installing it enables no egress of its own; the built-in Kiro telemetry destination and your own collectors follow the rules in [the OTLP export guide](telemetry-otlp-export.md) |
| `perf` | `py-spy` | Out-of-process profiling (`kirocrew perf sample --pid`). The in-process sampler needs nothing extra |
| `teams` | `PyJWT[crypto]` | Microsoft Teams channel (validates the inbound Bot Framework RS256 JWT) |
| `whatsapp` | `neonize` | QR-linked WhatsApp channel |
| `feishu` | `lark-oapi` | Feishu/Lark long-connection channel |
| `bedrock` | `boto3` | Amazon Bedrock Knowledge Base source (`bedrock_kb`) |
| `dev` | pytest, black, isort, flake8, mypy, ... | Contributor tooling; what `make build` installs |

`make desktop` and `make backend-bin` need no extra: both run
`packaging/build-desktop.sh`, which provisions a python-build-standalone
interpreter and pip-installs the project into it.

### d. Bundled desktop app

A double-clickable app that embeds a python-build-standalone (PBS) interpreter
plus uv-installed deps inside an Electron shell. End users need no Python, pip,
npm, or Node:

```bash
make desktop
```

Output is a DMG (plus a zip) on macOS, an AppImage plus a `.deb` and an `.rpm`
on Linux, and an assisted NSIS Setup.exe on Windows, under
`website/electron/dist/`. The macOS DMG opens to a branded
drag-to-Applications layout carrying the opening animation's artwork. The
Windows wizard keeps native controls and its
per-user default while carrying matching Kiro Crew artwork through its sidebar
and header. Its Finish page offers to launch Kiro Crew. On macOS the default is ONE universal DMG: the Electron shell is
lipo-merged, and the backend, which cannot be lipo-merged, ships as two complete
PBS trees selected at launch by `process.arch`. The x86_64 backend is built
under Rosetta 2, so a universal build needs an Apple-Silicon host;
`UNIVERSAL=0` forces a faster host-arch-only build. Linux is always host-arch,
and the three Linux formats come from one backend tree packaged three times.

The published, signed apps ([prebuilt downloads](../../README.md#app-downloads))
update themselves, and the gateway bundled inside them, through the
app's own updater. With **Update overnight** turned on (it is off by default) a
new release downloads in the background and installs shortly after midnight in
your time zone (on macOS, Windows and a Linux AppImage; from a .deb or .rpm it
waits for your quit), or the next time you quit the app, whichever comes first;
chats that were running pick up where they stopped
(by default closing the window only hides it to the tray, and the first time it
does a notification says so; quit with **Quit Kiro Crew** (**Quit Kiro Crew and Stop Background Sessions** while the app runs a gateway it started) from the tray or the menu bar, or turn off **Keep running in the background
after closing the window** in Settings → General → Desktop app so the close button quits). With it off, the
app shows each release on the About page, and downloads it when you click
Download there.
A locally built app is stamped ahead of the stable channel, so on stable it gets
no update until a newer release ships. The updater is also off when the app runs from the DMG or
another read-only volume, from a macOS translocated copy (the app
offers to move itself to Applications, or to restart from there when it is there
already), as an AppImage in a directory it cannot write, as an unknown
package format, under a bare `EXTERNALLY-MANAGED` marker, or as an unpackaged
build; About then says automatic updates are unavailable, or managed elsewhere,
instead of showing the switch. Details:
[release.md → Client auto-update](../build/release.md#client-auto-update) and
[Updates](../../src/kiro_crew/docs/configuration.md#updates).

#### Installing a Linux desktop package

```bash
sudo apt install ./KiroCrew-x86_64.deb     # Debian, Ubuntu
sudo dnf install ./KiroCrew-x86_64.rpm     # Fedora, RHEL, CentOS Stream, AL2023
```

Either one installs to `/opt/KiroCrew`, registers the application-menu entry and
MIME database, refreshes the icon cache, links `/usr/bin/kirocrew-desktop`, and —
on a host whose AppArmor supports the bundled profile — installs and loads the
`userns` profile the agent sandbox needs, so no manual `sandbox install-profile`
step is required. The fixed install path is what makes all of that durable.

Updates arrive through the app's updater described above (or **Check for
updates** on the About page), which hands the package to `dpkg` / `rpm`. That needs root, so expect one
elevation prompt (`pkexec` or `sudo`) at install time — it is the package
manager doing the write, not the app. If that install fails, the app
quits without installing and without a message (updates never pop up). The
`sudo dpkg -i` / `sudo dnf install` command that installs the downloaded package by
hand is written to `gateway-launch.log` in the app's log folder
(`~/.config/kirocrew-desktop/logs/` for the stable app), and the same update is
offered again at the next launch. A copy that an older version restarted after an update
cannot ask for the password: About then says to quit the app and open it from the
applications menu before you install. `sudo apt remove kirocrew` /
`sudo dnf remove kirocrew` uninstalls; see
[Uninstalling](#uninstalling) for what happens to your data.

The AppImage needs no root and no package manager, which is the reason to pick
it, but it also needs FUSE present (`sudo dnf install fuse` on Amazon Linux
2023, which ships without it; `--appimage-extract-and-run` is the escape hatch)
and it runs from a randomized temporary mount, so it carries the manual
sandbox-profile step and the move-breaks-it caveat documented in the
[sandbox section](#linux-the-agent-sandbox-and-unprivileged-user-namespaces).

On first launch, the AppImage installs its freedesktop launcher and hicolor
icons under your XDG data directory. Later launches repair Kiro Crew-managed
files after an update or AppImage move. Repair requires a filesystem that
supports Linux write leases. If your XDG data directory is on NFS, FUSE, or
another filesystem that rejects leases, Kiro Crew leaves managed files
untouched and defers repair. Keep the AppImage at its prior path or use a desktop
package on that host.

If the AppImage stops with "No suitable fusermount binary found on the $PATH"
although `fuse3` is installed, its `fusermount3` is not on the `PATH`. Start the
AppImage once with `FUSERMOUNT_PROG=<full path of fusermount3>` set. The launcher
it writes keeps that setting, so menu launches and `kirocrew://` links work too.

A launcher or icon that existed before this feature, or whose contents or
metadata you changed, remains user-owned and is not replaced. Deleting a managed
launcher causes the next AppImage launch to restore it. To keep launching the
AppImage without desktop integration, set
`KIROCREW_DISABLE_DESKTOP_INTEGRATION=1` in its launch environment.

All three Linux formats are built from the same glibc floor as the build runner.
Verified requirement at the time of writing is **glibc 2.34**, which covers
Ubuntu 22.04+, Debian 12+, Fedora, CentOS Stream 9 and Amazon Linux 2023, and
excludes Ubuntu 20.04, Debian 11 and Amazon Linux 2 — on those, use the
[one-line install](#a-one-line-install-fastest) instead.

Prebuilt downloads for the release channels are linked from the
[README](../../README.md#app-downloads). The Windows NSIS installer is
published on nightly, insider, and stable when its build succeeds, is
Authenticode-signed, and participates in auto-update; SmartScreen can still show
a first-download reputation warning for a new file hash. See
[windows-install.md](windows-install.md) for the current signing, publishing,
and fallback source-install details.

See [desktop-app.md](../build/desktop-app.md) for the full pipeline (frontend,
PBS provisioning, pip install, pruning, electron-builder) and how the app
locates and launches the bundled backend.

### e. Docker

For always-on servers the gateway also ships as a public multi-arch image on
GHCR. See [docker.md](docker.md).

## Build targets

Every target has the same name on both drivers: `make <target>` on macOS and
Linux, `.\make.ps1 <target>` on Windows.

| Target | What it does |
|--------|--------------|
| `make build` | Frontend (npm/Vite) + backend into `.venv`, then stage `website/dist` as `src/kiro_crew/static/dist` |
| `make frontend` | Frontend only: npm build into `website/dist`, plus `website/electron` deps. It does not stage; run `python -m kiro_crew.frontend stage .` (or `make build`) for that |
| `make backend` | Backend only: `.venv` + editable install with the `dev` extra |
| `make wheel` | Self-contained pip wheel with the dashboard bundled, into `dist/` |
| `make backend-bin` | Frozen standalone backend binary (host arch only) |
| `make desktop` | Full desktop app: DMG on macOS, AppImage plus `.deb` and `.rpm` on Linux, NSIS installer on Windows |
| `make test` | Build, then run the whole `pytest` suite, which is CI's job: before a push run the [gate](../../AGENTS.md#the-gate-before-you-commit) instead |
| `make clean` | Remove build artifacts, dists, and caches |

Override the Python interpreter with `make PY=python3.12 build`, or
`.\make.ps1 build -Py C:\path\to\python.exe`. Either one takes precedence over
the `<data-home>/python-bin` marker `ensure-python.sh` records; a `PY` exported
in the environment does not, so the marker still wins over it.

`make wheel`, `make backend-bin` and `make desktop` take `EDITION=oss` or `EDITION=lts`, stamped into the built package's `kiro_crew/edition.py`. Only `EDITION=` on the `make` command line counts; an exported shell `EDITION` is ignored, even under `make -e`. Without it, the value comes from the `KIROCREW_BUILD_EDITION` environment variable, and then defaults to `oss`. Both set to different values, or any other value (wildcards such as `%` included), fails the build before it starts. On Windows, set `KIROCREW_BUILD_EDITION` before `.\make.ps1`. See [platform-context](../system-specs/modules/platform-context.md#build-time-edition-constant).

Both desktop targets run `packaging/build-desktop.sh` on every platform,
including Windows, where `make.ps1` invokes it through the Git for Windows bash:
the script already normalizes MSYS `uname` output and has a Windows PBS branch,
and CI's Windows lane calls it the same way. The plain `build` path needs no
bash. Note that a locally built Windows installer is **unsigned** — only CI's
signing lane has the signing identity — so SmartScreen shows an "unrecognized
app" interstitial.

## First run

After any install, the desktop app included, sign Kiro Crew in to Kiro for the
default agent, from the **Kiro sign-in** card on Settings → Kiro account or in a
terminal:

```bash
kirocrew kas login
```

The default agent runs Kiro Crew's own built-in KAS engine. No install (the
desktop app, the Docker image, a Run on AWS box, the one-line install or a source
checkout) installs kiro-cli. The desktop app and the Docker image carry the
engine (`BUNDLE_KAS=1` at build time), so there is nothing to download. The
one-line install (`cli.sh`) and `bash install.sh` download the engine version this
release pins by running `kirocrew kas install` once Kiro Crew is installed,
unless the platform wheel already carries it, and the gateway installs it when it
starts and finds none; a failed install is reported as an error by
`kirocrew kas status` and `kirocrew doctor`. To retry, run `kirocrew kas install`
yourself.

A kiro-cli you installed yourself is not used: chats run on the engine and ask
for the Kiro sign-in until Kiro Crew is signed in once. `bash install.sh
--no-kas` skips the installer's engine download; the gateway then tries it at
startup, and a Kiro chat installs it if it is still missing.

Then start Kiro Crew:

```bash
kirocrew setup            # interactive wizard
kirocrew doctor           # verify everything is wired up
kirocrew gateway          # start the server, then open http://localhost:5476
```

From a source checkout, use `PYTHONPATH=src python -m kiro_crew <subcommand>`
in place of `kirocrew`.

### What `kirocrew setup` asks

The wizard installs the agent config, then walks through the workspace
directory, timezone, dashboard URL, and (on macOS) the desktop app. Messaging
channels are opt-in: pass `--slack` for guided Slack credentials and slash
commands, or `--whatsapp` to check the optional dependency and pairing state
before enabling WhatsApp. It also does NOT install a browser: the agent's
browser engine is installed from **Settings → Browser** (see [Browser](#browser)).

**Messaging channels are optional.** The default wizard configures none, and the
web dashboard is fully functional without any messaging credentials. Connect a
channel later -- Slack (`kirocrew setup --slack` or
[slack-setup.md](slack-setup.md)),
[Discord](../../src/kiro_crew/docs/discord-integration.md),
[Telegram](../../src/kiro_crew/docs/telegram-integration.md),
[Teams](../../src/kiro_crew/docs/teams-integration.md),
[Webex](../../src/kiro_crew/docs/webex-integration.md),
[WeCom](../../src/kiro_crew/docs/wecom-integration.md),
[Weixin](../../src/kiro_crew/docs/weixin-integration.md),
[Feishu](../../src/kiro_crew/docs/feishu-integration.md),
[iMessage](../../src/kiro_crew/docs/imessage-integration.md), or
[WhatsApp](../../src/kiro_crew/docs/whatsapp-integration.md) --
when you want to reach the same agent away from your desk.

These flags narrow the wizard:

| Flag | Effect |
|------|--------|
| `--agent-only` | Install the agent config and stop, skipping the workspace and every credential prompt |
| `--slack` | Run the guided Slack credential + slash-command setup (opt-in) |
| `--whatsapp` | Check the optional WhatsApp dependency and pairing state, then enable the channel (opt-in) |
| `--clean` | Fresh agent config: ignore the existing `kirocrew.json` and regenerate from defaults instead of merging your MCP servers and tools forward |
| `--electron-only` | Install only the macOS desktop app |

The two combine: `kirocrew setup --agent-only --clean` rebuilds the agent config
from scratch and touches nothing else. That is the fix for a broken or stale MCP
configuration, because without `--clean` the existing file is used as the base
so all user customizations survive.

## Browser

Kiro Crew's `browser` tool drives one browser through
[Browser Harness](https://github.com/browser-use/browser-harness), run locally by
the gateway with its telemetry and cloud path switched off. **Settings → Browser**
shows one card for it, whose single button follows the state:

1. **The engine.** The pinned driver lives in Kiro Crew's own data home
   (`<data-home>/browser-harness`). No `npm`, no Node.js, no `sudo`. While it
   installs the card says so; if it is not installed the card offers Install,
   and a failed install offers Retry with the reason.
2. **Your own Chrome** (macOS, Linux desktop, Windows): open
   `chrome://inspect/#remote-debugging` once and turn remote debugging on; the
   first time the agent connects, Chrome asks **Allow remote debugging?** and
   you click Allow (the card turns yellow until you do). Your logins are used
   where they exist; the agent never types a password. On Windows without Chrome
   the agent uses Edge the same way. Or set **Which browser** to Kiro's Chromium,
   and under **More** turn on **Run with no window** for a server or a remote
   gateway with no display.
3. **Try it.** Ask the agent to open a page. The page appears in the chat as a
   live card; click it to take over (a CAPTCHA, a 2FA prompt, a login), press
   Esc to hand it back.

The side panel keeps a **Preview** tab for your own local dev server; the agent
does not drive it. A browser CLI directory left under the data home by an
earlier version is no longer used; `kirocrew doctor` names it and you can delete
it. Details: [browser module spec](../system-specs/modules/browser.md).

## Configuration

- Config file: `~/.kiro/crew/config.json`, managed with
  `kirocrew config get/set/edit`.
- Credentials: `~/.kiro/crew/.env` holding messaging-channel tokens (for Slack:
  `SLACK_APP_TOKEN`, `SLACK_BOT_TOKEN`, `KIROCREW_OWNER_ID`; other channels use
  their own keys). See [slack-setup.md](slack-setup.md) for creating the Slack
  app.

### Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `KIROCREW_HOME` | `~/.kiro/crew` | Data directory (config, credentials, databases). Some folders stay under `~/.kiro` whatever it is set to (see [Folders beside the data home](#folders-beside-the-data-home)) |
| `KIROCREW_PORT` | `5476` | Port the gateway / dashboard listens on |
| `KIROCREW_EMBED_MODEL_URL` | CDN default | Mirror for the embedding model download |
| `KIROCREW_EMBED_MODEL_PATH` | unset | Run a local GGUF instead of the bundled model |

Every `kirocrew` command reads `KIROCREW_HOME`, so set it in your shell profile,
not for the install command alone: a shell without it uses `~/.kiro/crew`. When
it is set, the installers' Next steps name the data home and print the
`export KIROCREW_HOME="..."` line to add. A leading `~` in `KIROCREW_HOME` is
expanded against `$HOME`, as every command does.

`KIROCREW_PORT` is an environment variable validated at CLI entry, not a config
key. `--port` on the CLI overrides it (`--port auto` binds an OS-assigned
ephemeral port). Without either, the port in the `dashboard.url` config key is
used, and 5476 when that URL names none.
For the installed service the port is baked into the unit at install time — see
[Running as a service](#running-as-a-service) for how to set and later change
it.

### The data home lives under `~/.kiro/`

Kiro Crew stores its data in `~/.kiro/crew`, sharing the `~/.kiro/` base with
other Kiro-family apps. An existing top-level `~/.kirocrew` install migrates
automatically on first launch: its data (config, credentials, session history,
databases) is copied into `~/.kiro/crew`, **overwriting** any file already at
the same relative path, then verified, then the legacy data is deleted. There is
no rollback copy and no backup of anything overwritten.

Details worth knowing before you upgrade:

- Re-downloadable bulk content (`models/`, `cache/`) is **not** copied; the new
  home regenerates it on first start, exactly as a fresh install does.
- Virtual environments at the legacy root (`venv`, `.venv`, `venvs`) are neither
  copied nor deleted, because a venv is not relocatable and may be the very
  interpreter running the migration. The legacy root survives to hold them.
- If a live gateway holds either home's `gateway.lock`, the move is skipped for
  that run and completes on the next clean cold start.
- The migration only runs on the default path. Setting `KIROCREW_HOME` skips it
  entirely, so set it **before** upgrading if you want the two homes to stay
  separate.

**There is no rollback.** Once the move completes, `~/.kirocrew` is gone, and an
older release knows nothing of `~/.kiro/crew`, so it would start empty. Back up
first if you need to be able to go back:

```bash
cp -a ~/.kirocrew ~/.kirocrew.manual-backup
```

## Verify the install

```bash
kirocrew doctor
```

`doctor` reports, section by section: the composed platform edition, the data
home (including a legacy-home conflict warning), Linux pod session bus, the
project directory, the agent config, configuration values (provider, model,
approval mode, dashboard URL), the managed MCP servers and their tool counts,
the runtime, vector memory and the in-process embedding model (including whether
the model URL is reachable), speech-to-text, the Slack integration,
loop-stall crash dumps, and connectivity.

## Running as a service

For always-on operation (channel bots, cron jobs, background tasks):

```bash
kirocrew service install    # systemd on Linux, launchd on macOS
kirocrew service status
kirocrew service uninstall
```

On Linux this writes `/etc/systemd/system/kirocrew.service` (sudo is prompted
for the unit file, the `systemctl` calls and `loginctl enable-linger`; the
gateway itself runs as your own user, never under sudo). When you are already
root — a minimal container or `root` login — no `sudo` binary is required. On
macOS it writes a launchd plist and needs no sudo. That plist is a per-user
LaunchAgent, so on a Mac the gateway starts when you log in, not at boot; see
[The gateway does not start after a reboot until someone logs in](macos-troubleshooting.md#the-gateway-does-not-start-after-a-reboot-until-someone-logs-in).

When the app of the same release family is installed in `/Applications` or
`~/Applications`, the agent starts the gateway through the app's own
executable, run as Node (`ELECTRON_RUN_AS_NODE=1`). macOS then treats the app
as the gateway's responsible process, so the access you gave the app to folders
such as Documents and Desktop also covers the gateway and the agents it starts.
A stable or insider install uses `KiroCrew.app`, a nightly install
`KiroCrew Nightly.app` and an LTS install `KiroCrew LTS.app`. The lookup never
falls back to another family's app. An app whose `Info.plist` does not set
`KiroCrewServiceShim` to true (a build too old to recognize a gateway
started through it), or one with no build this Mac can run, is skipped. On
Apple silicon an Intel-only app counts only when Rosetta is installed.
Without a usable app, the agent starts the gateway directly, as before, and
an agent already starting through an app that stops qualifying goes back to
the direct start by itself. Before each start through the app, the agent
runs the app once as Node. If that run fails, for example because the app was
replaced by a build this Mac can't run, the agent starts the gateway directly.
An agent installed before this change switches
over by itself: its next gateway start rewrites the launcher, and the start
after that runs through the app.

On a Linux host that systemd did not boot (no `/run/systemd/system`, as in a
container whose PID 1 is something else, or WSL without systemd),
`service install` refuses before anything is written, because no system unit
could start there. Run `kirocrew gateway` under that host's own supervisor or
boot script instead, and set `KIROCREW_SUPERVISED=1` in the environment it
gives the gateway so the automatic loop-stall budget uses the managed-service
default of 90 seconds instead of the 25-second desktop default. An explicit
`dashboard.loop_stall_exit_after_secs` still overrides it. On Linux and
macOS, `kirocrew restart` keeps that gateway under its supervisor when the
supervisor runs it inside its own process group with no terminal on stdin, as
a supervisor script or loop does: the gateway
restarts itself in place, with the same pid. Any other gateway is stopped and
started again detached, as before.

The gateway runs untrusted agent tools, so it must run as a **non-root** user:
the installer sets `User=` to the account behind `sudo` (`$SUDO_USER`, else
`$USER`, else `$LOGNAME`, else the account that owns the process's uid, so a
non-interactive `ssh` session with neither variable set still resolves it),
and **refuses to install a `User=root` service**. From a bare `root`
login (or `sudo` with no `$SUDO_USER`), first create or pick a normal account and
install as it, e.g. `sudo -u <user> KIROCREW_KIRO_BIN=... kirocrew service
install` (the official Docker image already runs as the `kirocrew` user).

On Linux the agent runtimes run under the service account's own user manager,
which needs linger on for that account. Without linger, systemd stops that
manager at the account's last logout: running agent runtimes die, and later
spawns start without their memory and fork-count ceilings.

`kirocrew service install` turns linger on itself, unless it is already on or
the host has no per-user systemd manager, and prints a line saying so. It does
this on every install, a re-install too. Linger also keeps that account's other
user services and timers running from boot without a login. To turn it off
again (`id -u <user>` prints the uid):

```bash
sudo loginctl disable-linger <uid>
```

If that step fails, the install still succeeds and prints the command to run by
hand, `sudo loginctl enable-linger <uid>`. `kirocrew service uninstall` leaves
linger as it is.

When a gateway you started yourself (`kirocrew gateway` in another shell) already
serves the same data home, `kirocrew service install` refuses before anything is
written and says to stop that gateway first (Ctrl+C where it runs, or
`kirocrew stop --port <port>`). On Linux it also checks that the unit stays up for
the first two seconds, and exits 1 with the journal command when it does not.

When another gateway already serves the same data home, the unit exits 78 and
goes `failed` once instead of restarting, because the unit's
`RestartPreventExitStatus=` names that code. A unit file without that directive
keeps relaunching against the refusal; re-run `kirocrew service install` to
rewrite it. A unit installed before v0.10.0 on systemd 219 (Amazon Linux 2,
RHEL 7) has the same fix: its restart cap sits where 219 does not read it, so a
gateway that fails at boot restarts without end. `kirocrew service status` and
`kirocrew doctor` name either one. See
[Service Management](../system-specs/modules/cli.md#service-management)
in the CLI spec for the details.

### SELinux-enforcing hosts with kirocrew under `$HOME`

On an SELinux-enforcing host whose kirocrew lives under `$HOME` — the default on
Bazzite, Fedora Silverblue/Kinoite and other atomic desktops — a **system**
service cannot start at all. systemd (PID 1) runs in the `init_t` domain, the
policy does not allow that domain to `execute` a file carrying a home label
(`user_home_t`), and the unit fails every start with `status=203/EXEC` until it
exhausts its restart limit.

The binary is fine. `test -x` on it succeeds, the shebang is correct, and the
permissions are right — the policy's execute check is the only thing that fails,
which is why `203/EXEC` here looks identical to a genuinely missing or
non-executable path. `kirocrew service install` therefore asks the loaded policy
before writing anything, and if the unit provably cannot start it **refuses up
front** and prints a ready-to-paste per-user unit instead of leaving a
crash-looping service enabled at every boot.

A per-user unit is not affected, because the per-user systemd manager does not
run in PID 1's domain. Follow the commands the refusal prints, then manage the
service with `systemctl --user status|restart kirocrew` and `journalctl --user -u
kirocrew -f`. `kirocrew service status` reports it as the **user scope** (the
output names both scopes: `system scope: not installed`, then `user scope: active
(running)` with the `systemctl --user status` block; it exits 0 only while the
unit is `active`, so a unit stuck in `activating (auto-restart)` exits 1 with
that state in the headline), `kirocrew stop` /
`kirocrew restart` act on it through your own manager (`restart` confirms the
unit stays up and, if it lands in `activating (auto-restart)` instead, says so and
prints that unit's own journal read, `journalctl --user -u kirocrew.service -n 50
--no-pager`, rather than a `sudo systemctl` command that
would not find the unit), `kirocrew logs` tails its
user journal, `kirocrew doctor`'s service checks read its unit file, and
`kirocrew service uninstall` removes it and says which scope it
removed. It only ever removes what it installed: the unit file it wrote, or
one carrying its `Environment="KIROCREW_SERVICE_MANAGED=1"` line (a copy of
ours you `systemctl --user link`ed loses the link and keeps the file); a unit
of your own, or a distribution's, that holds the name is left untouched and is
not stopped. Run these as your own
account, not under `sudo`: a root shell cannot reach your user manager, and the
commands then report `user scope: not reachable from this shell` rather than
guessing. `service install` itself writes a system unit. Installing kirocrew
onto a system-labelled path such as `/usr/local/bin` also avoids the problem.

### SELinux labels on files the service writes

On an SELinux host (enforcing or permissive) the system unit can carry a
`SELinuxContext=` line set to the context of the shell that ran
`kirocrew service install`, for example
`unconfined_u:unconfined_r:unconfined_t:s0-s0:c0.c1023`. A new file takes its
SELinux user from the process that creates it, so without that line the gateway
runs as `system_u` and every cache it writes under your home (`~/.npm/_cacache`,
`~/.gradle`, `~/.cache/pip`) is labelled `system_u`. Your own shell is then
refused hardlinks inside it, which npm reports as `EPERM` / `syscall link` and
"root-owned files" even though ownership is correct.

The line is written only when the loaded policy says the unit still starts with
it: PID 1 may switch into that context, and the context may start the kirocrew
binary (and the interpreter its shebang names). Otherwise it is left out and the
unit runs exactly as before (the reason is logged at INFO). On
AL2023's targeted policy, for example, a kirocrew under
`/usr/local/bin` (`bin_t`) gets the line, while one under `~/.local/bin`
(`home_bin_t`) does not and keeps the `system_u` caches; the per-user unit above
avoids them there. The line is also left out when SELinux is off, when the
context cannot be read, and when the installing shell is itself `system_u`.

A unit installed by an earlier build has no such line: re-run
`kirocrew service install`, then fix an already-poisoned cache with
`restorecon -RF ~/.npm` (or delete it).

### Setting the service port

A system service inherits none of your shell environment, so `export
KIROCREW_PORT=…` in your shell does **not** reach it. Set the port when you
install so it is baked into the unit:

```bash
KIROCREW_PORT=5477 kirocrew service install
```

To change it later without reinstalling, edit the overrides file the installer
creates and restart:

```bash
sudo sed -i 's/^#\?KIROCREW_PORT=.*/KIROCREW_PORT=5477/' /etc/kirocrew/kirocrew.env
sudo systemctl restart kirocrew
```

`/etc/kirocrew/kirocrew.env` is read by the unit via `EnvironmentFile=`, so its
values override the install-time snapshot and survive a reinstall. Use this to
move the service off the default `5476` when that port is already taken (for
example by a local crew you also run on this host — there is one
`kirocrew.service` unit, so re-running `service install` updates it in place
rather than creating a second service).

**The `EnvironmentFile=` directive only exists in units written by v0.2.0 or
later.** Upgrading the package never rewrites an already-installed unit, so a
unit installed by an older release (v0.1.3 and earlier) silently ignores
`/etc/kirocrew/kirocrew.env` — editing it changes nothing. Check which kind you
have:

```bash
grep EnvironmentFile /etc/systemd/system/kirocrew.service
```

No output means the directive is missing. Either re-run `kirocrew service
install` (it rewrites the unit in place, keeping the same service), or set
variables with a [systemd drop-in](#setting-other-environment-variables-systemd-drop-in),
which works on any unit version.

### Setting other environment variables (systemd drop-in)

For variables the seeded overrides file does not cover — proxy settings are the
common case — use a systemd drop-in. Drop-ins are systemd's own override
mechanism: they apply to the unit no matter which release wrote it, and they
survive reinstalls, `service install` re-runs, and even
`kirocrew service uninstall` (which removes the unit but never touches
`/etc/systemd/system/kirocrew.service.d/`).

```bash
sudo mkdir -p /etc/systemd/system/kirocrew.service.d
sudo tee /etc/systemd/system/kirocrew.service.d/proxy.conf > /dev/null <<'EOF'
[Service]
Environment="HTTPS_PROXY=http://proxy.example.com:3128"
Environment="HTTP_PROXY=http://proxy.example.com:3128"
Environment="NO_PROXY=localhost,127.0.0.1"
EOF
sudo systemctl daemon-reload
sudo systemctl restart kirocrew
```

A new or edited drop-in is not picked up until `systemctl daemon-reload` runs —
restarting alone is not enough. Verify what the unit resolved to with
`systemctl cat kirocrew` (drop-ins are printed below the unit) or
`systemctl show kirocrew --property=Environment`.

For remote hosts, see [remote-and-mobile.md](remote-and-mobile.md).

## Linux: the agent sandbox and unprivileged user namespaces

On Linux, Kiro Crew isolates the agent by entering a **user namespace** and then
a **mount namespace**, over-mounting credential paths with empty directories so
the agent cannot read them. Which paths depends on the tier: the default
`agent.sandbox: "auto"` runs the **standard** tier, which hides `~/.gnupg`,
`~/.docker`, `~/.azure`, `~/.config/gcloud`, Kiro Crew's own secret vault and
the desktop app's cookie jar but deliberately leaves `~/.aws`, `~/.ssh` and `~/.kube` visible so the `aws` CLI,
`credential_process`, git-over-SSH and `kubectl` keep working inside the agent.
`agent.sandbox: "strict"` additionally hides `~/.aws` (including the
`sso/cache` grant store remote-MCP OAuth uses), `~/.ssh` (except
`known_hosts`), `~/.kube`, `~/.config/gh` and the credential files `~/.npmrc`,
`~/.pypirc`, `~/.netrc` and `~/.git-credentials`, and the tools that read them
stop working inside the agent as a result; a session already running restarts
under it at its next turn. See the
[Sandbox section of the configuration guide](../../src/kiro_crew/docs/configuration.md#sandbox).
If the sandbox cannot be built,
Kiro Crew **refuses to run the agent** rather than run it unisolated: spawns fail
closed. This is deliberate and is not something to work around casually.

**Ubuntu 23.10 and newer ship `kernel.apparmor_restrict_unprivileged_userns=1`**,
which moves any process that creates a user namespace into a restricted AppArmor
profile with no `CAP_SYS_ADMIN`. The first `unshare` succeeds, the second fails
with `EPERM`, and you see:

```
sandbox: unshare(NEWNS) failed: errno 1
```

### The remedy: let `service install` add an AppArmor profile

```bash
kirocrew service install
```

Where, and only where, this mechanism is the one in play, the installer also
writes `/etc/apparmor.d/kirocrew-userns` and loads it. The profile grants
exactly one permission (`userns`) and is **attached** to the kirocrew launcher
script the unit's `ExecStart` resolves to, the same approach stock Ubuntu
already uses for `chrome` and `brave`. For the managed install the attachment
is `~/.kiro/crew-venv{,-*}/bin/kirocrew`: an update installs each version as its
own `crew-venv-<version>` tree, and the group covers the installer's
`crew-venv` and each tree's launcher (the `*` never matches a `/`), so the
profile keeps applying after an update and after an installer re-run. That form
is used only when the directory holding those trees is owned by the service's
account and writable by no other (it is `~/.kiro/crew-venv-*/bin/kirocrew`,
without the installer's `crew-venv`, when that venv's launcher does not pass the
same check); anywhere else the profile is attached to the one resolved launcher
path. The unit carries no
`AppArmorProfile=` directive: that directive labels only the unit's own
top-level process, and the gateway's sandbox probe runs in a child reached
through a fork the directive's labelling never reaches.

This uses the sudo prompt `service install` already needs for the unit file, so
it costs no additional privilege, and it **cannot fail your install**: if the
profile cannot be written, loaded, or verified, you get a warning and the
install continues. `kirocrew service uninstall` unloads and removes it, so a
host is left as it was found rather than carrying an orphaned userns permission.

**Without sudo rights**, run it anyway: when sudo refuses and no profile for Kiro Crew
is on disk yet, it prints one command that installs it, for an administrator to run, or
why there is none.

The one-line installer (`cli.sh`) reads the same sysctl. When it is `1` and
`/etc/apparmor.d/kirocrew-userns` is not there, the installer says, before its
next steps, that agents cannot run until this command installs the profile. Those
steps then name `kirocrew service install` before `kirocrew gateway`: the install
refuses while a gateway runs, and the service starts the dashboard itself.

The installer skips the profile, with a reason it can print, when AppArmor is
not an active LSM or when the sysctl is not `1`. So on Debian, Arch, RHEL and
Amazon Linux nothing changes. When the sysctl is `1` but `apparmor_parser` is
absent, unreadable or older than 4.x (the `userns` rule needs 4.x or newer),
the profile is needed and cannot be installed: `kirocrew service install`
prints a warning that names the `apparmor` package, and `kirocrew sandbox
install-profile` exits 1.

**Running the gateway outside systemd** (for example `kirocrew gateway` in a
terminal) is covered *only when the launch goes through the attached launcher
path*: the kernel applies a path-attached profile at every `execve()` of that
exact file, unit or no unit, so once `service install` has attached the profile,
a foreground `kirocrew gateway` typed at a shell that resolves to the same
launcher script runs confined too. A launch that does **not** go through that
path — `python -m kiro_crew`, a different venv's entry point, a re-created venv
the profile has not been re-pointed at — stays unconfined, and `kirocrew doctor`
reports the attachment as stale in the re-created-venv case. Prefer running the
gateway as the service: it pins `ExecStart` to the attached path and restarts on
boot. On a Toolbox install `ExecStart` runs the Toolbox launcher
`~/.toolbox/bin/kirocrew` instead, which starts the current version, so the
service keeps starting after an update. That launcher execs the version's own
`tools/kirocrew/<version>/bin/kirocrew` script, so on a Toolbox install the
profile is attached to that script in every version folder
(`tools/kirocrew/*/bin/kirocrew`), and to no other Toolbox tool's.

### The AppImage (desktop app) needs its own profile

A **`.deb` or `.rpm` install needs none of this section**: the package's
post-install step writes and loads a `userns` profile attached to its own fixed
path under `/opt`, so the sandbox works on a stock Ubuntu 23.10+ host with no
manual step and nothing to re-point later. That fixed path is the whole
difference — everything below exists because an AppImage does not have one.

The service-installed profile is attached to the resolved `kirocrew` launcher
path. An AppImage launch does not execute that path: the app starts its bundled
backend from a randomized temporary mount, so the service profile cannot match
it and agent spawns fail closed. Attach a profile to the durable AppImage path
instead:

```bash
kirocrew sandbox install-profile --path ~/Applications/kirocrew.AppImage
```

**If you only ever downloaded the AppImage, you have no `kirocrew` on your
PATH** — the CLI is bundled inside the app, which is the whole point of that
download. Use the bundled copy instead. The sandbox error message in the app
prints the exact absolute path for you; it looks like this, and it is valid while
the app is running:

```bash
'/tmp/.mount_XXXXXX/resources/backend-dist/kirocrew-backend/bin/kirocrew' \
  sandbox install-profile --path ~/Applications/kirocrew.AppImage
```

Do **not** prefix that with `sudo`. The command elevates only the three steps
that need it (`install`, `apparmor_parser`, `aa-exec`) and prompts you for a
password when it does; running the whole thing as root would execute application
code with privilege for no reason.

Then restart the app. The same restriction is why the AppImage starts the app
with Chromium's sandbox off (`--no-sandbox`); the app shows a notice with this
command when it does, and the profile turns both sandboxes back on. To check
whether the launch you are looking at is covered:

```bash
kirocrew sandbox status
```

This writes `/etc/apparmor.d/kirocrew-launcher`, granting the same single
`userns` permission — but **attached** to that executable path, which is how the
kernel can apply it at exec time with no cooperation from the process. The
backend the app spawns inherits it. It is the same mechanism stock Ubuntu uses
for `/etc/apparmor.d/chrome`, `brave`, `1password` and `Discord`.
`kirocrew sandbox remove-profile` unloads and removes it. Without sudo rights,
run `install-profile` anyway: it prints one command for an administrator to run, or
names the profile that is there already and has to be removed first.

Three things the command refuses to do, because an attachment is a permission
grant keyed on a path:

- **A path you do not own.** An AppImage you downloaded is owned by you, which is
  the case this serves. A root-owned binary in a system location is shared with
  every user of the machine, so attaching there would hand the grant to all of
  them - and no blocklist of shared runtimes can be complete (`java`, `mono`,
  `dotnet`, `php`, `wine` and friends are all in the same position as
  `/usr/bin/python3`). If you need to confine a system-wide install, ship a
  packaged profile the way the distro does for `chrome` and `brave`.
- **A world-writable location** (`/tmp`, `/var/tmp`, `/dev/shm`, `/run`, or any
  directory in the path whose permissions let others write). Anyone with a local
  account could put their own file at that path and inherit the grant. Keep the
  AppImage somewhere durable such as `~/Applications`. On Ubuntu a file or folder
  you make is group-writable, so the command refuses both and prints the one
  `chmod go-w` line that clears them. This also rules out the
  AppImage's own `/tmp/.mount_XXXXXX` runtime directory, which is a fresh random
  path on every launch and could never match twice.
- **A shared interpreter** such as `/usr/bin/python3`. That would grant
  unprivileged user namespaces to every program on the host that runs it.

Because the profile is attached to a path, **moving or renaming the AppImage
silently stops it applying** — the kernel reports no error, the profile just
never matches. `kirocrew sandbox status` detects that and names the stale path;
re-running `install-profile` re-points it. Replacing the file in place (an
in-place update) keeps working, since the path is unchanged.

**Running the gateway in a terminal** (`kirocrew gateway`) is covered only when
the shell resolves the exact launcher path to which `service install` attached
its profile. `python -m kiro_crew`, another venv's entry point, or a recreated
launcher at a different path is not covered; `kirocrew doctor` reports a stale
attachment. Do not attach the profile to a shared interpreter such as
`/usr/bin/python3`, because that would grant unprivileged user namespaces to
every program on the host that runs it.

> Do not run `aa-exec -p kirocrew-userns -- kirocrew gateway`: it does not
> apply the profile. Entering a **named** profile
> requires `aa_change_onexec`, which an unprivileged unconfined process is not
> permitted to do, and `aa-exec` does not fail loudly when it cannot transition —
> it execs the command unconfined, so the gateway appears to start under the
> profile while running without it. Running it under `sudo aa-exec` does
> transition, but then the gateway runs as root.

**Please do not "fix" this by setting the sysctl to 0.** That disables a
kernel-wide protection for every application on the machine to satisfy one
app-scoped need. The per-application profile exists precisely so you do not
have to.

### Other reasons user namespaces can be denied

The AppArmor profile addresses only the Ubuntu restriction. These are different
mechanisms with different remedies, and they report different errnos. The
sandbox probe names the failing step so you can tell them apart:

| Symptom | Mechanism | Remedy |
|---|---|---|
| `unshare(CLONE_NEWNS)` fails `EPERM`, sysctl is `1` (token `apparmor_userns`) | Ubuntu >= 23.10 AppArmor userns restriction | `kirocrew service install`, or `kirocrew sandbox install-profile` for the AppImage (this page) |
| The same failure in a container (token `container_apparmor_userns`) | The same restriction, on the host of the container | A host profile named with `--security-opt`, see [Hosts that restrict user namespaces](docker.md#hosts-that-restrict-user-namespaces) |
| `unshare(CLONE_NEWUSER)` fails `ENOSPC` / `EUSERS` and `/proc/sys/user/max_user_namespaces` reads `0` (token `userns_cap_zero`) | User namespaces are disabled: `user.max_user_namespaces=0`, a deliberate hardening setting on CIS-hardened and IT-managed hosts | Check with whoever manages the host, then raise it (`sudo sysctl -w user.max_user_namespaces=15000`) and persist it in a file under `/etc/sysctl.d/`. On ENOSPC the result is not cached, so no restart is needed once the value is raised. On EUSERS the result is cached for the life of the gateway, so restart the gateway after raising the value. |
| `unshare(CLONE_NEWUSER)` fails `ENOSPC` / `EUSERS` and that file reads non-zero or cannot be read (token `max_user_namespaces`) | The per-user cap was reached, or (`ENOSPC` only) momentary resource pressure | Retry; if it keeps happening, raise that sysctl |
| `unshare` fails and `kernel.unprivileged_userns_clone=0` | Debian-family legacy knob (defaults to 1 since Debian 11) | Set it to 1 |
| `unshare` fails `EINVAL` / `ENOSYS` (token `no_user_ns`) | Kernel built without `CONFIG_USER_NS` | None short of a different kernel |
| `unshare` fails `EINVAL` / `ENOSYS` on WSL (token `wsl_no_user_ns`) | WSL 1 has no user namespaces, or a WSL 2 custom kernel was built without `CONFIG_USER_NS` | WSL 1: back up your files, then run `wsl --set-version <distribution name> 2` in Windows PowerShell, with the name `wsl -l -v` lists. WSL 2 custom kernel: use one built with `CONFIG_USER_NS` |
| Fails inside Docker/Podman | The container's seccomp filter denies `unshare` | Container run flags, **not** host config |
| Both `unshare` steps pass, `mount(MS_REC\|MS_PRIVATE)` on `/` fails `EACCES` (or `EPERM`) | The container runtime's default AppArmor profile (`deny mount`), or a seccomp filter without `mount`; the Kubernetes default on AppArmor nodes | `--security-opt apparmor=unconfined` / Pod `appArmorProfile: Unconfined` plus a seccomp profile permitting `unshare` and `mount`, or `agent.sandbox_allow_unsandboxed_exec=true` — see [Kubernetes and AppArmor](docker.md#kubernetes-and-apparmor) |
| RHEL/Fedora/Rocky/AL2023 | SELinux, not AppArmor | userns is enabled there; the profile is inert |

To see which step is failing on your host:

```bash
python3 -c "
import kiro_crew.sandbox as sb
sb.reset_backend(); print(sb.detect_backend(), sb._last_unshare_failure)"
```

`kirocrew doctor` reports the same verdict without the one-liner, and the
dashboard's **Sandbox unavailable** screen names the mechanism and the command
for it directly — the probe classifies the failing step into one of
`apparmor_userns`, `container_apparmor_userns`, `userns_cap_zero`, `max_user_namespaces`, `userns_denied`,
`no_user_ns`, `wsl_no_user_ns` or `mount_denied`, which is the row of the table above that applies
to you.

## Troubleshooting

Always start with `kirocrew doctor`.

### `AcpTimeoutError: ACP prompt timed out`

The agent backend did not answer in time. Five common causes:

1. **The engine is not installed.** Run `kirocrew kas install`, or use the
   dashboard's **Set up Kiro** page, which shows the engine download and any
   error.
2. **Not signed in.** Sign in on the dashboard's **Kiro account** page, or run
   `kirocrew kas login`. An expired sign-in normally surfaces as a distinct,
   non-retryable sign-in error rather than a timeout, so check this even when
   the message differs.
3. **A broken or stale MCP config.** Rebuild it with
   `kirocrew setup --agent-only --clean`. A single unreachable MCP server can
   consume the whole initialization window.
4. **First launch is genuinely slow.** MCP servers can be slow to initialize,
   so the handshake allows up to 4 minutes before giving up. Later timeouts have
   their own watchdogs: a turn that streams text and then goes quiet for 90
   seconds is treated as finished, and a dispatched tool that returns nothing at
   all for 10 minutes is treated as a dead stall and the agent is killed to
   recover the slot.
5. **The host needs a proxy and the service does not have one.** On a
   corporate network, the KAS engine must reach Kiro through your proxy. A
   systemd service inherits none of your shell's `HTTPS_PROXY`/`HTTP_PROXY`
   exports, so a gateway that works when run from your terminal can still time
   out as a service. Set the proxy variables on the unit with a
   [systemd drop-in](#setting-other-environment-variables-systemd-drop-in),
   then `sudo systemctl daemon-reload && sudo systemctl restart kirocrew`.
   Agent sessions inherit the service environment, so this fixes them.

### Memory or knowledge search returns nothing

The embedding model is probably still downloading. Check the **Vector Memory**
section of `kirocrew doctor`, which reports the model state and whether the
model URL is reachable, and look for the GGUF under `~/.kiro/crew/models/`.
Search falls back to keyword matching until the model lands, then switches over
on its own with no restart. For an airgapped or firewalled host, point
`KIROCREW_EMBED_MODEL_URL` at a mirror; the sha256 pin still verifies the file.

### The gateway will not start

```bash
kirocrew doctor
kirocrew gateway --port auto   # bind an OS-assigned port if 5476 is taken
```

## Uninstalling

Uninstalling removes the Kiro Crew binary and its runtime but **preserves your
data home** (`~/.kiro/crew`) — configuration, credentials, memory, sessions,
apps, and the audit chain remain intact. This is intentional: reinstalling picks
up where you left off without re-running setup or losing history.

Before uninstalling, stop any running gateway and remove the system service if
one is installed:

```bash
kirocrew stop                # stop a running foreground gateway
kirocrew service uninstall   # removes the systemd unit / launchd plist
```

Then follow the section matching your install method.

### One-line install via `cli.sh` (pipx)

If `cli.sh` used `pipx` (the default when pipx is on `PATH`):

```bash
pipx uninstall kirocrew
```

### One-line install via `cli.sh` (managed venv)

If `pipx` was not available, `cli.sh` created a managed venv and a symlink.
Updates add versioned trees beside it (`crew-venv-<version>`), the stable link
`crew-venv-current` that names the live one, the update lock
`crew-venv.update.lock`, and, after an interrupted update, a hidden
`.crew-venv-<version>.deleting-<pid>` tree or a `crew-venv-current.<pid>.new`
link. Remove them (this works the same in `sh`, `bash` and `zsh`, and removes
nothing when a pattern matches nothing). If you installed with a relative
`KIROCREW_HOME` or `KIROCREW_VENV`, or a `~` `KIROCREW_HOME`, set it to its
absolute path first:

```bash
VENV="${KIROCREW_VENV:-${KIROCREW_HOME:-$HOME/.kiro/crew}-venv}"
VENV="${VENV%/}"
PARENT="$(cd "$(dirname "$VENV")" && pwd -P)"
NAME="$(basename "$VENV")"
rm -f ~/.local/bin/kirocrew "$VENV-current" "$VENV.update.lock"
rm -rf "$VENV"
find "$PARENT" -maxdepth 1 -type l -name "$NAME-current.*.new" -exec rm -f {} +
find "$PARENT" -maxdepth 1 -type d \( -name "$NAME-[0-9]*" -o -name ".$NAME-*.deleting-*" \) \
  -exec sh -c '
    venv=$1 real=$2; shift 2
    for tree; do
      owner="$(cat "$tree/.kirocrew-tree" 2>/dev/null)"
      if [ -n "$owner" ] && { [ "$owner" = "$venv" ] || [ "$owner" = "$real" ]; }; then
        rm -rf "$tree"
      else
        echo "left in place, check and remove by hand: $tree"
      fi
    done' sh "$VENV" "$PARENT/$NAME" {} +
```

A versioned tree is removed only when its `.kirocrew-tree` marker names this
install's venv. Any other match is listed instead: a neighbouring directory that
merely shares the name prefix (a backup, another install's trees), or a tree an
earlier release built before it wrote the marker. Remove the ones that are this
install's by hand. If you set `KIROCREW_VENV` to a custom path, verify its
contents before removing it — `cli.sh` overlays that directory with venv files,
and an `rm -rf` on a path you already used for something else will take that
too.

### pip / pip wheel install

```bash
pip uninstall kirocrew
```

If installed in a dedicated virtualenv:

```bash
rm -rf /path/to/your/venv
```

### From source (development)

Remove the editable install and the build artifacts:

```bash
# Chained so a failed `cd` (wrong path) can never run `rm -rf` in your current directory:
cd /path/to/KiroCrew \
  && pip uninstall kirocrew \
  && rm -rf .venv build dist   # editable install, local venv, and build outputs
```

### macOS desktop app (DMG / zip)

1. Quit Kiro Crew from the menu bar or Dock.
2. Drag **KiroCrew.app** from `/Applications` to the Trash (or `rm -rf`).

There is no installer package or receipt to clean — the DMG is a drag-install.

### Linux AppImage

Delete the AppImage file wherever you placed it:

```bash
rm -f ~/Applications/KiroCrew-x86_64.AppImage   # or wherever you saved it
```

The launcher the AppImage installed carries a `TryExec` key, so desktop menus
hide it once the AppImage is gone. To remove the launcher and icons as well,
run the script below. It reads the integration's manifest and deletes only the
files Kiro Crew created: a launcher or icon is removed only while its content
still matches what Kiro Crew wrote, so a file you replaced or edited is kept.
It then removes the manifest directory. For the nightly build, set
`APP=kirocrew-desktop-nightly`.

```bash
APP=kirocrew-desktop
STATE="${XDG_CONFIG_HOME:-$HOME/.config}/$APP/linux-desktop-integration"
python3 - "$STATE/state.json" <<'EOF'
import hashlib, json, os, sys
for path, rec in json.load(open(sys.argv[1]))["artifacts"].items():
    try:
        digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
        if digest in rec.get("owned", []):
            os.unlink(path)
            print("removed", path)
        else:
            print("kept (not Kiro Crew's)", path)
    except FileNotFoundError:
        pass
    pending = rec.get("pending") or {}
    sides = [(rec.get("anchorPath"), rec.get("owned", []), None),
             (pending.get("tempPath"), [pending.get("hash")], pending.get("ino"))]
    for group in (rec.get("recovery"), pending.get("previous")):
        group = group or {}
        sides += [(p, [group.get("hash")], group.get("ino"))
                  for p in group.get("paths", [])]
    for side, hashes, ino in sides:
        if not side or not side.startswith(
                (path + ".tmp-", path + ".kirocrew-displaced-")):
            continue
        try:
            same_inode = ino is None or os.lstat(side).st_ino == ino
            digest = hashlib.sha256(open(side, "rb").read()).hexdigest()
            if same_inode and digest in hashes:
                os.unlink(side)
            else:
                print("kept (changed since Kiro Crew wrote it)", side)
        except FileNotFoundError:
            pass
EOF
rm -rf "$STATE"
```

The side files the script removes are the `.tmp-` and `.kirocrew-displaced-`
copies the repair logic keeps next to a managed file. Each one is removed only
while its content, and its inode where the manifest records one, still match
what Kiro Crew wrote. Setting
`KIROCREW_DISABLE_DESKTOP_INTEGRATION=1` stops future repairs without removing
anything.

### Windows (NSIS installer)

Use **Settings → Apps → Installed apps**, find "Kiro Crew", and click
**Uninstall**. The NSIS uninstaller removes the application directory and
shortcuts but does not touch `~/.kiro/crew`.

### Docker

```bash
docker stop kirocrew && docker rm kirocrew   # graceful stop, then remove
docker rmi ghcr.io/kirodotdev/kirocrew:stable # remove the image (match the tag you pulled)
```

`docker stop` sends SIGTERM and gives the gateway time to run its shutdown
flush; `docker rm -f` sends SIGKILL immediately, which can drop up to one
5-second flush interval of recent session state.

### Folders beside the data home

Besides `~/.kiro/crew`, a host install can leave these folders under `~/.kiro`.
The commands above remove none of them:

| Folder | What it is | After uninstalling |
| --- | --- | --- |
| `~/.kiro/crew-python` | The Python runtime `cli.sh` downloads when the host has no suitable Python (moved by `KIROCREW_PYTHON_DIR`; it sits beside a custom `KIROCREW_HOME` as `<home>-python`). | Kiro Crew's. Safe to delete once the venv or pipx install that used it is gone. |
| `~/.kiro/crew-auth-staging` | The staged copy of your Kiro sign-in that agent sessions read. The gateway rebuilds it at start. | Kiro Crew's. Safe to delete; it holds sign-in material, so deleting it is the tidy choice. |
| `~/.kiro/mates` | Your crewmates' agent files (under `$KIRO_HOME` when you set it). | Kiro Crew's user data. Keep it if you plan to reinstall; remove it with the data home (see [Removing user data](#removing-user-data)). |
| `~/.kiro/agents`, `~/.kiro/settings` | Agent and MCP settings shared with Kiro CLI and other Kiro tools. | Not Kiro Crew's alone. Leave them unless you are removing every Kiro tool. |

To remove the two folders that are safe to delete after any uninstall:

```bash
rm -rf ~/.kiro/crew-python ~/.kiro/crew-auth-staging
```

If you set `KIROCREW_PYTHON_DIR` or `KIROCREW_HOME`, remove the matching
`-python` folder at that location instead.

## Removing user data

Uninstalling via any method above leaves your data home intact. To also remove
all user data:

```bash
# Back up first — this is irreversible. `kirocrew snapshot` captures memory,
# crons, config, notifications, security, workspace, skills, crew-teams,
# artifacts and uploads, but not `.env`, credentials, or installed apps,
# so a full copy of the data home is the only complete backup. Chained with
# `&&` so a failed copy (e.g. disk full) blocks the delete rather than racing
# ahead of it. Point the copy at a location you control OUTSIDE the data home:
cp -a "${KIROCREW_HOME:-$HOME/.kiro/crew}" ~/kirocrew-backup \
  && rm -rf "${KIROCREW_HOME:-$HOME/.kiro/crew}"
```

The backup is a full copy of your credentials (`.env`), signing keys, and
session data, and it does NOT inherit the agent's path protections that guard
the live data home — store it somewhere the agent cannot reach and delete it
once the reinstall is confirmed good.

This deletes configuration, credentials (`.env`), session history, memory
databases, installed apps, and the embedding model cache.

Your crewmates' agent files live outside the data home, in `~/.kiro/mates`
(under `$KIRO_HOME` when you set it). To remove them too, back the folder up
first (see [Folders beside the data home](#folders-beside-the-data-home)):

```bash
cp -a "${KIRO_HOME:-$HOME/.kiro}/mates" ~/kirocrew-backup-mates \
  && rm -rf "${KIRO_HOME:-$HOME/.kiro}/mates"
```

> **Docker:** the commands above target a host data home. A Docker install keeps
> everything in the `kirocrew-home` named volume instead, so remove that rather
> than `~/.kiro/crew`: `docker volume rm kirocrew-home` (or `docker compose down -v`).

> **Note:** App Kit data is preserved per-app by default. To remove an
> individual app's data before or instead of purging the whole home:
> `kirocrew app uninstall NAME --purge-data`

## Clean reinstall

A clean reinstall removes both the binary and the data home, then installs
fresh. Use this when `kirocrew doctor` reports issues that setup cannot fix,
or when you want a completely fresh start.

```bash
# 1. Stop any running gateway, then remove the service
kirocrew stop                        # stop a foreground gateway (service uninstall won't)
kirocrew service uninstall 2>/dev/null

# 2. Uninstall the binary: run the block for your install method from
#    "Uninstalling" above. A one-line install on a host without pipx (the usual
#    fresh machine) is the "managed venv" block; with pipx it is
#    `pipx uninstall kirocrew`; otherwise `pip uninstall kirocrew`, delete the
#    AppImage, and so on.

# 3. Back up and remove the data home (chained so a failed copy blocks the delete)
cp -a "${KIROCREW_HOME:-$HOME/.kiro/crew}" ~/kirocrew-backup \
  && rm -rf "${KIROCREW_HOME:-$HOME/.kiro/crew}"

# 3b. Remove the folders Kiro Crew keeps beside the data home (see "Folders
#     beside the data home"); crewmate files are backed up first, chained the same way
rm -rf ~/.kiro/crew-python ~/.kiro/crew-auth-staging
cp -a "${KIRO_HOME:-$HOME/.kiro}/mates" ~/kirocrew-backup-mates \
  && rm -rf "${KIRO_HOME:-$HOME/.kiro}/mates"

# 4. Reinstall
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh

# 5. Run first-time setup
kirocrew setup
kirocrew doctor
```

Replace step 4 with your preferred install method (pip wheel, source build,
desktop app) as described in the [Install paths](#install-paths) section above.

## Data retention details

For reference, the data home structure and what each uninstall path touches:

- `kirocrew service uninstall` removes only the systemd unit — the system unit
  and, when your own user manager has one loaded, the per-user unit, naming each
  scope it touched — (plus the AppArmor profile it installed) or the launchd plist.
  It leaves linger as it is; `sudo loginctl disable-linger <uid>` turns it off.
- Python and npm package removal has no `preuninstall` or `postuninstall`
  cleanup hook.
- No uninstall path removes `~/.kiro/crew-python` (the runtime `cli.sh` may
  download), `~/.kiro/crew-auth-staging` or `~/.kiro/mates`; see
  [Folders beside the data home](#folders-beside-the-data-home).
- The macOS DMG/zip and the Linux AppImage have no cleanup hook, so removing the
  application bundle or image leaves the data home intact.
- A Linux `.deb` / `.rpm` removal DOES run the package's own post-remove step,
  which drops `/usr/bin/kirocrew-desktop` and the installed AppArmor profile. It
  deliberately leaves the data home alone: `~/.kiro/crew` holds your sessions,
  memory and credentials, so it is yours to remove (see
  [Removing user data](#removing-user-data)), not the package manager's.
- App Kit uninstall preserves `apps/<name>/data/` by default. Deleting that app
  data is a separate, explicit action:
  `kirocrew app uninstall NAME --purge-data`, or unchecking **Keep app data** in
  the confirmation dialog.

**Windows NSIS uninstaller behavior.** `nsis.oneClick` is false and
`nsis.deleteAppDataOnUninstall` is left false, so the uninstaller removes only
the application install directory and its shortcuts; it never resolves or removes
the Kiro Crew home, which lives outside the install directory. Each signed Windows
installer must pass an install, create-sentinel-under-`~/.kiro/crew`,
uninstall, verify-sentinel smoke test before release. A separate Kiro-family
uninstaller could remove the parent `~/.kiro/` directory; it must exclude
`~/.kiro/crew` or prompt explicitly. Kiro Crew cannot enforce that on another
product, so it is a documented accepted risk, not a release gate
(UNINSTALLER-EXCLUDE-CREW in
[config](../system-specs/modules/config.md#data-home-location)). To keep your
data home out of reach of such a removal, set `KIROCREW_HOME` to a folder
outside `~/.kiro/` (Kiro Crew starts a new data home there; it does not move an
existing one). That does not move your crewmates' agent files in
`~/.kiro/mates` (see [Folders beside the data home](#folders-beside-the-data-home)),
so back that folder up separately. To keep your snapshots out of its reach
too, set `snapshot_dir` in `config.json` to a folder outside `~/.kiro/`: by
default `kirocrew snapshot` writes into the data home's `snapshots/` folder. A
snapshot is not a full backup; see [Removing user data](#removing-user-data).

## Next steps

- [Slack setup](slack-setup.md): create and configure the Slack app.
- Other channels: [Discord](../../src/kiro_crew/docs/discord-integration.md),
  [Telegram](../../src/kiro_crew/docs/telegram-integration.md),
  [Teams](../../src/kiro_crew/docs/teams-integration.md),
  [Webex](../../src/kiro_crew/docs/webex-integration.md),
  [WeCom](../../src/kiro_crew/docs/wecom-integration.md),
  [Weixin](../../src/kiro_crew/docs/weixin-integration.md),
  [Feishu](../../src/kiro_crew/docs/feishu-integration.md),
  [iMessage](../../src/kiro_crew/docs/imessage-integration.md), and
  [WhatsApp](../../src/kiro_crew/docs/whatsapp-integration.md).
- [Remote and mobile access](remote-and-mobile.md): 24/7 operation on a remote
  host, and reaching the dashboard from a phone.
- [Architecture overview](../architecture/overview.md): system diagrams and the
  component map.
- [Security deep dive](../architecture/security-deep-dive.md): sandbox,
  governance, and denied commands.
- [App Kit guide](../app-kit/getting-started.md): build apps that extend
  Kiro Crew.
- [CONTRIBUTING.md](../../CONTRIBUTING.md): development setup and the PR
  workflow.
