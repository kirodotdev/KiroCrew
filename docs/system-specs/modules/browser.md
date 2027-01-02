## Browser Module

<!-- docs-lint: wrong-on-purpose browser_event -->

The agent browses through one driver, and the person watches it in the chat.
[Browser Harness](https://github.com/browser-use/browser-harness) (MIT) drives a
Chromium-family browser over CDP; the gateway pins it, runs its daemon, holds the
only CDP connection to the browser through a loopback relay, and streams the page
into the transcript as a live card the person can take over with one click. The
`browser` MCP tool keeps its name, its governance check and its URL gate; only
what sits behind it changed.

This document is the spec for the whole stack. The design and its measurements
are in
[rfc-browser-live-harness.md](../../request-for-change/rfc-browser-live-harness.md);
that RFC supersedes
[rfc-playwright-cli-migration.md](../../request-for-change/rfc-playwright-cli-migration.md).
The whole stack landed in one change: the driver, the stream, the tool, the card,
Settings and the removal of what they replaced, so no release carries a half of
this.

### Architecture

```
browser ◀──one CDP websocket──▶ gateway relay ◀── Harness daemon (as if it were the browser)
                                     │
                                     ├── screencast sessions ──▶ browser_frame ──▶ live card
                                     └── input sessions ◀── /api/browser/input ◀── takeover

agent turn ──MCP browser(op, args)──▶ ops ──▶ supervisor.call(<helper>) ──▶ daemon IPC
```

| Part | Where |
|---|---|
| Driver install, environment fence, browser discovery, relay, supervisor, daemon launcher, helper worker, status and install routes | the `browser_harness` package: `env.py`, `install.py`, `build_deps.py`, `chromium.py`, `discover.py`, `relay.py`, `supervisor.py`, `chromium_io_pipes.py`, `chromium_stderr.py`, `daemon_launch.py`, `helper_worker.py`; `dashboard/handlers/browser_harness_status.py` |
| Screencast, adaptive ladder, takeover input, the live hub, the card's routes and the `browser_live` event | `screencast.py`, `takeover.py`, `live_hub.py` in that package; `dashboard/handlers/browser_live.py`; the binary frame codec and common header every live view shares in the top-level `live_frames.py` |
| The `browser` MCP tool's ops, the snapshot walker and the op route that also drives the card | `mcp_tools/browser.py`, `ops.py`, `ops_walker.py` (assembles the walker source and renders its nodes as the outline; `ops` stays the import path), `snapshot_walker.js`, `html_read.py` and `snapshot_walker_html.js` (the `read` op's html reader, which `html_read.INSTALL` sends once a document apart from the walker, since the whole walker rides on every call's 64 KiB IPC line), `snapshot_walker_media.js` (the walker's `media`, which `media.INSTALL` sends the same way), `closed_slots.py` (the closed shadow roots the walker is handed) in that package; `dashboard/handlers/browser_ops.py` |
| An app page's media buttons on its own agent's tab | `media.py` in that package; `dashboard/handlers/browser_media.py` |
| Quick asks, the Secrets-vault sign-in, turn replay, decision-model help and the fast loop | `quick_ask.py`, `vault_fill.py`, `recording.py`, `decide.py`, `reflex.py`, `reflex_space.py`, `reflex_realtime.py` in that package; `dashboard/handlers/browser_ask.py`, `dashboard/handlers/browser_recordings.py` |
| The live card in the transcript | `BrowserLiveCard*.tsx` under the chat page, the `useBrowserLive*` hooks, the binary-frame branch of `useWebSocket.ts`, and the shared frame decoder and paint pump in `website/src/live/` (`liveFrame.ts`, `livePaint.ts`) |
| Settings → Browser and the Preview tab | `website/src/pages/settings/Browser*.tsx`, `config/sections_browser.py`, `website/src/components/WebPreviewPanel*.tsx` |
| What goes into Kiro's Chromium before the first op: the edition credential seam | `credentials.py` and `credential_files.py` in that package; the `browser_credentials` platform slot |
| Screenshot directory, retired keys, doctor row, Preview tab's native view | `browser_snapshots.py`, `config/resolution.py`, `doctor_checks/install.py`, `website/electron/browser-view.js` |

One supervisor per gateway owns the daemon and the relay. One relay connection
per browser. One live card per agent turn. The side panel keeps one surface,
the **Preview** tab, for the person's own local dev server; the agent never
drives it.

### The driver

The gateway installs `browser-harness==0.1.16` into its own virtual environment
at `<data-home>/browser-harness/venv` (`python -m venv --clear` on that
directory alone, so the Chromium beside it survives a re-install; then
`pip install --require-hashes -r browser_harness/requirements.lock`: 12 pinned
requirements, 172 sha256 hashes, compiled for Python 3.11+ on every platform).
The venv links to the base interpreter that built it, which under Toolbox is a
versioned directory Toolbox later prunes. A finished install (marker at this
`HARNESS_VERSION`) whose interpreter link dangles, built by the gateway's own
Python minor version (`pyvenv.cfg` `version`) and holding the pip it needs, is
repaired in place instead of cleared: the dangling `python*` links are unlinked
and `python -m venv --upgrade --without-pip` re-points the venv at the gateway's
interpreter, keeping site-packages, so the pip step finds every pin already
installed and needs no package index. Any other missing interpreter (no marker,
another version, another minor version, a venv filled from a runtime copy, below) is
still a `--clear` rebuild.
On 64-bit Linux `venv` also links `lib64` to `lib`, with no fallback, which a FAT
or exFAT data home refuses. `venv_links.py` tries one symlink beside the venv first;
where the filesystem refuses it, the venv child empties the venv directory itself,
makes a plain `lib64` directory and runs `venv` without `--clear`, so the venv stays
at its sealed path with its interpreter copied instead of linked. A copy does not
dangle when its base Python is removed, so for a copied `bin/python` the install
state also asks whether the `home` that `pyvenv.cfg` names still holds a `python3*`;
the in-place repair then unlinks the old copies before `venv --upgrade`. The
Strands environment (`agent_sdk/strands_python_env.py`) is created, and its missing
base read, the same way.
On Linux with a glibc older than 2.27 (Amazon Linux 2: 2.26) the locked
`pillow==13.0.0`, which `browser-harness` itself pins, has no wheel and pip has to
build its sdist. `build_deps.py` checks first, from the filesystem alone, for the C
compiler and archiver the build will run (`$CC` and `$AR`, else the interpreter's
own `CC` and `AR`; `cc`/`gcc` on `PATH` only when neither names a compiler, and no
archiver check when neither names one), the gateway
interpreter's `Python.h`, and `zlib.h` and `jpeglib.h` wherever pillow 13.0.0's
`setup.py` looks: the system include directories, `C_INCLUDE_PATH`, `CPATH`,
`INCLUDE`, a glued `-I<dir>` in `CFLAGS`/`CPPFLAGS`/`LDFLAGS`, and
`ZLIB_ROOT`/`JPEG_ROOT`. Pillow also asks pkg-config, which the check does not run,
so with `PKG_CONFIG_PATH` or `PKG_CONFIG_LIBDIR` set the headers are left to pip. A
host missing any of them is refused at `preparing`, before the marker or the venv
is touched, with what is missing and the `yum`/`apt-get` command that installs it.
A venv that already holds the locked pillow and is not being rebuilt is not
checked, since pip has nothing to build.
A runtime that already ships the harness asks no index at all. When the gateway's
own interpreter carries `browser-harness`, `cdp-use` and `fetch-use` at the
versions the lock pins (a distribution that bundles the harness beside the
gateway), the gateway reads the file records for every distribution named by the
lock. The launch directory and the working directory are not searched.
A missing harness-family distribution, a different harness-family version,
an absent RECORD or any recorded `.pth` file selects the hash-pinned pip path.
So does a runtime whose modules are packed (the Windows app,
[slack-gateway](slack-gateway.md#packed-modules)): `importlib.metadata` leaves packed
files out of a distribution's file list, and the copy would lack them.
Other lock distributions absent from the runtime are skipped. The venv is made
`--clear --without-pip` on every runtime install, and the gateway copies the
recorded files into its site-packages with content-only copies, each read from a
descriptor that must still identify the regular file checked, opening each directory
on the way without following links where descriptor-relative opens are supported
(Windows keeps the path-based identity check). Anchored paths,
paths containing `..`, and `__pycache__` entries are skipped. A recorded file that
resolves outside its distribution's directory selects the pip path. No runtime
directory is added to the venv's import path.
`<venv>/python -I -c` must import `browser_harness` and resolve those three
versions before the marker is written with `source: "runtime"`. The marker is
removed before rebuilding, so a failed copy or interpreter check reads as not
installed. A host whose index is unreachable or refuses its credentials can
therefore still install. A failed interpreter check fails the install at
`installing_harness`; it does not fall back to pip.
The copied dependencies use the runtime's releases rather than the lock's, and
nothing hash-checks this copy. Until the gateway takes it, the runtime tree has
the gateway's own exposure: only the `kiro_crew` package directory is sealed
([security](security.md), the packaged install directory). The driver's installed
code is always under the sealed prefix, so later runtime edits or pruning cannot
change it. Nothing is built, so the pillow check does not apply. The pip path
reads the marker's source, independent of the venv's Python layout, and rebuilds
a runtime-filled venv rather than repairing or reusing its packages.
Kiro's own Chromium (Chrome for Testing `154.0.8037.0`, the build Playwright's
`chromium-1244` ships, fetched from Google's bucket and then Playwright's CDN)
is downloaded into the same prefix for hosts with no usable Chrome
(`chromium.py`). Each archive's sha256 and size are pinned per version, platform
and build (`ARCHIVE_PINS`); the bytes are checked as they stream and an archive
that does not match, from either host, is refused before it is unpacked, so the
installed copy stays as it was. A version with no pin is refused before any
download, and a test fails a version bump that leaves one out. A copy already on
disk is kept as it is; it is not downloaded or checked again. When every host
fails and one failed its certificate check, the install error
(`ChromiumCertificateError`, shown as `install_job.error_detail` with no stage
prefix) leads with `CERTIFICATE_FAILURE_MESSAGE`: the cause in plain words and two
next steps (use another network, or make the gateway's computer trust the
organization's root certificate). It names no store and no file, so it holds
whichever roots the download trusts; an added root counts at the next Retry without
a restart. `Details:` and each host's raw error follow. The error is cut from its
end at `ERROR_DETAIL_CAP`, so the plain text stays; every other install error is `<stage>: <detail>`, its detail
cut from its start. The prefix is a `READONLY` crew-home leaf, so
a sandboxed process can neither replace the interpreter nor the browser the
gateway executes; the install job (`POST /api/browser/install`, one at a time,
`409` otherwise, `{"components": ["harness"|"chromium"]}` to redo one part) runs
in the gateway, outside the sandbox. Each installer subprocess is owned through
`Popen` in its own process group. Cancelling the install waits for its worker to
stop the child tree through `platform_compat.terminate_and_reap_sync` (a short TERM
grace on POSIX, then KILL and reap; tree termination on Windows). The stop flag
is checked before another stage or subprocess starts and before the marker is
written. Chromium downloads check it at progress callbacks; an in-flight network
read still has to return before the worker can settle. The gateway cancels a
running install on shutdown, before an in-place restart's exec, and before the
hard exit of a graceful shutdown that ran out of time: the same cleanup hook and
`pre_exec_stops` seam as the supervisor (below), under a registration of its own
(`Browser Harness install`), so neither stop waits on the other's time limit.

**A successful install clears the last failure.** The connection keeps the detail of
its last failed try, which often says to click Install. When an install job
succeeds, `HarnessSupervisor.forget_failed_try` sets a connection in `error` back to
`disconnected`, so Settings shows Connect and not that old text; the "being redownloaded"
text that a Redownload left goes too, and Settings drops the failed Connect it showed when
the install starts. A failed job, and a
connection that is live, starting or stopping, change nothing.

**Startup auto-install.** The owner never has to press Install: at every gateway
start, in the background task that first reclaims a stray daemon
(`server_runtime/browser_lifecycle.py`) and then takes its turn as the last job of the
quiet queue ([slack-gateway](slack-gateway.md)), at most a minute after the last saved chat
is back, `auto_setup_browser_harness`
(`handlers/browser_harness_status.py`) starts the SAME install job when the
Harness is missing or stale (`install.harness_current`:
installed AND the marker's `lock_sha256` equals the shipped lock's digest, so a
re-pin without a version bump reinstalls). A copied venv remains current when
the runtime's package tree moves, is pruned or changes versions. It adds Kiro's
Chromium only when discovery would launch it (no usable Chrome/Edge, or
`browser.choice` pins `kiro_chromium`/`headless`) and it is not on disk; a host
that drives the user's Chrome never downloads it unasked (Settings' Install still
installs both). After
a successful install it warms the connection the way Test does ONLY for a
headless Kiro Chromium: connecting the user's Chrome or Edge is what raises
Chrome's Allow sheet, and a headed Kiro Chromium would open a window, so both stay
lazy until the first `browser` call or Test. One attempt per gateway process (a
flag on the dashboard state): a failure is not retried; it stays visible as the
failed `install_job` and Install is the retry. While it runs, `GET
/api/browser/status` reports `installing: true` and `install_job.status:
"running"`, and an Install press gets the usual `409`. It never runs in a process
carrying `PYTEST_CURRENT_TEST`, `CI`, `KIROCREW_E2E_EPHEMERAL` or
`KIROCREW_FAKE_ACP_TEST_MODE` (the last marks a fake-agent test rig started outside
pytest and CI, such as the GUI user test's `gateway --test-mode`; any value but
empty/`0`/`false`/`no`/`off`); there is no config key. `KIROCREW_SKIP_MODEL_DOWNLOAD`
does not skip it: a real cloud microVM gateway sets that.

**Test.** `POST /api/browser/test` connects with a bounded wait
(`TEST_WAIT_SECS`), then counts the agent's tabs through the daemon. Its `ok` is
true only when the browser is connected AND that count answered (zero tabs
included); a count that fails answers `ok: false`, `tabs: null` and the error in
`detail`, which Settings shows.

**Repair after an update.** The venv links to the interpreter that built it. A
packaged runtime that keeps each release in its own directory can remove that
interpreter while the gateway runs, after the startup check found the install
whole, so the next status read would show Install with no reason. When a status
read (`GET /api/browser/status`) or an agent's `browser` op finds the marker but
no venv Python, `repair_browser_harness` starts the same install job unasked:
once per gateway process, never over a job that is running or did not succeed,
and under the same test/CI skip. It checks those conditions again right before
it starts the job, after its last await, so two callers at once start one job.
The op that started it, and any op while an install job runs (a repair another
caller started, or an Install press), answers `browser_repairing` ("being
installed; try again in a minute"), which the tool passes to the agent as
written. The repair and the prompt's browse gate read the break from one
predicate, `install.broke_after_install`, so a session started on such an
install keeps the Browser section. A session told that the tool refuses every op
would never make the op that starts the repair.

**No start while the venv is rebuilt.** A job that installs the Harness clears
the venv in place, so a daemon or worker spawned then would find no interpreter.
The job sets the supervisor's `installing_harness` from its `creating_venv` stage
until the first stage past `installing_harness`; while it is set, a start sets the
status to `disconnected` with "Browser Harness is being reinstalled; try again
when it finishes" (`HARNESS_REINSTALLING_DETAIL`) and raises
`HarnessNotInstalled`. A spawn whose venv interpreter vanished between the
install read and the spawn (`FileNotFoundError`) answers the same. Before either
arm that clears the venv (a rebuild, a copy from the runtime) removes the marker,
the job waits for `HarnessSupervisor.stop_for_harness_rebuild`: it sets
`installing_harness` and runs the ordinary stop, which ends the browser session
(the agent's tabs, the relay, Kiro's Chromium) with the daemon and helper worker
started from the venv's interpreter, or reclaims a daemon a previous gateway left,
waiting up to `_STOP_GRACE_SECS` for that process (by the pid its ping reply
carries) to exit, since it still runs its shutdown cleanup after its socket stops
answering. Left running, they lose their packages to the clear on POSIX, and on
Windows the clear fails part-way on the interpreter they hold. The rebuild stop
returns only after a helper call still holding the call lock lets go of it. An
install stopped while it waits keeps the marker. A repair (`venv --upgrade`) holds starts but stops
nothing; an install that keeps the venv, and the Chromium download, hold and stop
nothing.

Kiro's Chromium, the daemon and the helper workers start without the credentials
in the gateway's own environment (`env.browser_env`): the names `sandbox.scrub_env`
drops; every name in the shared credential class (`AGENT_ENV_CREDENTIAL_CLASS`), the
model sign-in keys and Chromium's optional `GOOGLE_API_KEY` among them; the
telemetry exporter's and package installers' settings (`OTEL_`, `PIP_`, `UV_`,
`npm_config_`), whose values can hold a credential; and the variables named in
`telemetry.traces_otlp_headers_env`, each `telemetry.otlp_endpoints[]` entry's
`headers_env` (a disabled entry's too) and the edition's own telemetry destinations,
compared without case on Windows. Proxy, display, locale, `HOME` and `PATH`
variables are inherited.

On top of that, the daemon starts with a scrubbed environment built by one function
and pinned by one test:

| Variable | Value | Why |
|---|---|---|
| `BH_TELEMETRY`, `BROWSER_HARNESS_TELEMETRY`, `ANONYMIZED_TELEMETRY` | `false` | the three switches the package reads |
| `BH_POSTHOG_HOST` | `http://127.0.0.1:9` | a second fence if a switch is missed |
| `BH_TELEMETRY_TIMEOUT` | `1` | a POST that never happens could not stall a helper either |
| `BH_TAB_MARKER` | `0` | no badge painted on the page |
| `BH_UPDATE_CHECK` | `0` | the CLI's PyPI probe never runs |
| `BROWSER_USE_OFFLINE`, `BROWSER_USE_ZDR` | `1` | the feedback and run-report events (`report.py`) post to their own PostHog host, which `BH_POSTHOG_HOST` does not move; offline sends neither, and ZDR withholds their texts |
| `BH_OWNER` | `kirocrew` | the gateway's own worker (status reads, tab lists); each chat window's worker is started with its own owner instead (`windows.owner_for`: `kc-` plus a hash of the hub key), so the daemon keeps one current tab per window and refuses one window's helpers on another's tab (`tab-taken`) |
| `BH_OWNER_IDLE`, `BH_OWNER_FORGET` | `inf` | an owner's tabs are never given back for being idle, so no other window's owner can take them; the gateway closes a window's tabs itself (Chat windows) |
| `BH_IPC_TIMEOUT` | `5` | navigation and JS evaluation wait 5 s, like every other call, so a page an open dialog holds answers `dialog_open` in 5 s |
| `BU_CDP_URL` | removed; the relay's URL, `http://127.0.0.1:<port>/<secret>`, goes to the daemon alone: on Linux and macOS on its stdin (`daemon_launch.py`), which sets it in its own process, on Windows in the daemon's environment; the helper worker never gets it | connects to the relay, not the browser; the per-start secret is the only credential that opens it, so on Linux and macOS it is in no exec environment, which a process of the same user can read |
| `BU_NAME` | the gateway's daemon name | a named daemon creates its OWN tab instead of attaching the first page it finds (the person's) |
| `BH_HOME`, `BH_CONFIG_DIR`, `BH_RUNTIME_DIR`, `BH_TMP_DIR`, `BH_AGENT_WORKSPACE` | under `<data-home>/browser-harness-ipc` | the socket, pid file, log and scratch never leave the hidden leaf |
| `BROWSER_USE_API_KEY`, `BU_BROWSER_ID`, `BU_CDP_WS`, `BU_AUTOSPAWN`, the cloud API/OAuth variables, `BH_AUTH_PATH`, inherited `BH_*` and `BROWSER_HARNESS_HOME` roots | removed | the only ways in to the cloud, or to a path outside the leaf |
| `BH_IDLE_TIMEOUT`, `BH_IDLE_EXIT`, `BH_OWNER_PID`, `BH_OWNS_BROWSER`, `BH_CLOSE_IDLE_TABS`, `BH_CDP_DENY` | removed | the daemon's and the browser's lifetime are the supervisor's, and the opt-in CDP deny list refuses calls the ops make |

The removed keys stay removed even when the gateway's own environment carries
them. The gateway never runs Harness's CLI, its `run.py`, its MCP server or its
update check, and never runs that MCP server's `browser_js`, `browser_cdp` or
`http_get` tools (the agent's `js`, `cdp` and `http_get` ops call Harness's
helpers of those names through the helper worker instead, see "The tool"); it
calls the daemon through Harness's own IPC (a Unix socket on POSIX, loopback TCP
with a token on Windows), whose path or token lives in a `HIDDEN` crew-home
leaf, which a Kiro Crew sandbox or the Windows harness mask hides from the
process it confines; a process neither confines can read it (see Security). A
data home so deep that the socket path would pass the AF_UNIX limit
(100 bytes) is REFUSED with a `BrowserUnavailable` naming the path: the only
shorter place is the system temp dir, which no sandbox mask covers, and the
daemon resolves symlinks before binding, so an alias cannot help (the guard
measures the RESOLVED home for the same reason). The daemon runs with
`python -I`, like the helper worker, so the gateway's working directory can never
shadow the pinned package; the INSTALLER's two spawns (`python -I -m venv`, then
`python -I -m pip --python <venv>/python` when the gateway's interpreter has pip,
else `<venv>/python -I -m pip`, or the copied venv's `-I -c` check) run the same way,
with the `PYTHON*` and `PIP_*` families scrubbed from their environment and the
prefix as their working directory, because a pod gateway's cwd is the agent's
workspace and a `pip/` package written there would otherwise run as the owner the
moment they press Install. Their environment also sets `PIP_CONFIG_FILE` to the
null device, so pip loads no config file (the user's `~/.config/pip/pip.conf` or
`~/.pip/pip.conf`, `/etc/pip.conf`, the venv's own), and
`PYTHONDONTWRITEBYTECODE=1`: `pip --python` restarts the gateway's pip under the
venv's interpreter, which does not load the write ban the Mac app's interpreter
ships, and a cache written beside that pip would break the app's code signature
(see [desktop-app](../../build/desktop-app.md)). Nor does it know of the archives the
Windows app keeps most Python modules in, so that build leaves pip as files. The one
exception to the `PIP_*` scrub is the first pip install attempt when the user has pip index
settings: its `PIP_CONFIG_FILE` stays the null device, and it carries whichever
of the five index keys (`PIP_INDEX_URL`, `PIP_EXTRA_INDEX_URL`,
`PIP_TRUSTED_HOST`, `PIP_CERT`, `PIP_CLIENT_CERT`) are set, as
`sdk_extras._configured_index_env` reads them: the gateway's own variables of
those names merged over pip's config, so a network that reaches only a mirror
can install. That read is a third spawn: `pip config list` by the interpreter
whose pip installs (the gateway's when it has pip, else the venv's after it has
its own), with a fixed argv, `-I`, `PYTHON*` scrubbed, stdin from the null
device, a 15 s timeout, read-only, in the gateway's cwd and with `PIP_*`
inherited; it runs right before the pip step, after the stage's stop check. The
first attempt adds `--only-binary :all:`, so pip builds nothing from that index:
every file it installs is a locked wheel whose sha256 the lock pins (index pages
and metadata also come from there but never run). Any failed exit of it (no
route, a 401 or 403, a hash mismatch, no wheel for this host), a timeout of it
and a spawn of it that cannot start (an index value past the OS's per-string
exec limit, or one with a NUL, which Python's `Popen` refuses) are logged, and the
step runs once more exactly as it does with no settings: pip's default index,
PyPI, sdist builds allowed, a fresh timeout. A stop is not retried. The gateway
log names each attempt's index by scheme and host only and keeps the first
attempt's pip output, or why it could not start, redacted
(`sdk_extras._redact_pip_output`), which is where a mirror's network, TLS or
proxy reason is; when the second attempt fails too, the error Settings shows is
its output plus one last line naming the index tried first. This differs from
the Feishu SDK installer, which retries only on a download failure. A host that
must build the locked pillow (glibc older than 2.27) and reaches only a mirror
still cannot install: its first attempt is certain to fail, and the error shown
is the second's. With no pip index settings the step is one run, as above; the
lock's hashes pin every file either
way. `NO_PROXY`/`no_proxy` always carry `127.0.0.1,localhost`: neither `urllib`
nor `websockets` bypasses a proxy for loopback on its own, and a shell with
`HTTPS_PROXY` set would send the relay URL (secret and all) to the proxy host. A
version bump re-reads the package's telemetry, report and auth modules before it
lands, because its usage telemetry is on by default and its feedback and run
reports post to a host of their own.

**The helper worker.** The gateway never imports `browser_harness` (its Python
carries none unless its runtime bundles the harness), so each helper call runs in
a worker the venv's interpreter executes
(`<prefix>/bin/python -I browser_harness/helper_worker.py`, JSON lines on its
pipes, one call at a time behind a lock, `CALL_TIMEOUT_SECS = 90`). A call whose
handle a stop or restart retired before it got that lock, or while it was starting
a worker under it, raises `BrowserRestarted`; a worker it was starting is stopped
first. The pipe is
read with an 8 MiB line limit (`WORKER_LINE_LIMIT`; asyncio's 64 KiB default is
smaller than an ordinary snapshot) and the worker refuses to write a reply over
4 MiB (`REPLY_CAP_BYTES`, an error reply instead); a line that still overruns is
a fatal protocol failure that discards the worker, since the rest of the line is
still in the pipe. The walker caps what it returns (1,500 nodes, 2,000 characters
per console entry). The worker's allowlist is the whole surface, and the
supervisor checks the same table before it sends (`supervisor.HELPERS`, pinned
equal by a test):

| helper | kwargs | Harness function |
|---|---|---|
| `goto` | `url` | the worker's own `cdp("Page.navigate")`, as `goto_url` sends it but waiting `NAVIGATE_RESPONSE_TIMEOUT_S` (10 s) for the daemon's reply instead of Harness's 5 s default, so a slow page is not reported as a failed navigate; every other helper keeps the default (returns `Page.navigate`'s reply, `errorText` on failure) |
| `click` | `x, y, button="left", clicks=1` | `click_at_xy` |
| `mouse_move` | `x, y` | the worker's own `Input.dispatchMouseEvent` (Harness has no hover) |
| `drag` | `x, y, to_x, to_y, path=None` | the worker's own press / stepped moves / release; `path` gives the moves themselves, the points the gateway judged |
| `type_text` | `text` | `type_text` (`Input.insertText`) |
| `fill_input` | `selector, text, clear_first` | `fill_input`: focuses the selector's element, selects all and deletes when `clear_first`, presses one key per character, then fires `input` and `change`. The `fill` op passes only `:focus`, the field it has just focused and judged |
| `dispatch_key` | `selector, key, event` | `dispatch_key`: a script-made DOM `KeyboardEvent` (`isTrusted` false) on the selector's first match, after focusing it |
| `press_key` | `key, modifiers=0` (1 Alt, 2 Ctrl, 4 Meta, 8 Shift) | `press_key` |
| `scroll` | `x, y, dy=-300, dx=0` | `scroll` |
| `screenshot` | `path, full=False, max_dim=None` | `capture_screenshot` |
| `screenshot_clip` | `path, x, y, width, height, max_dim, magnify` | the worker's own `Page.captureScreenshot` of one box (an element, or a region magnified up to `magnify`), fitted to `max_dim` device pixels |
| `page_info` | -- | `page_info` (`{url,title,w,h,sx,sy,pw,ph}` or `{dialog}`) |
| `dialog` | `action=None, text=None` | the worker's own read of the dialog `page_info` reports, and with `action` (`accept` or `dismiss`) a `Page.handleJavaScriptDialog` (`text` goes to a prompt on accept only). The `dialog` op reads it first because an open dialog holds the page: any other helper that needs the page's script times out after Harness's 5 s, and `run_op` then answers `dialog_open` instead of the helper's error |
| `wait_for_load` | `timeout=15.0` | `wait_for_load` |
| `wait_for_element` | `selector, timeout, visible` | `wait_for_element` (polls `querySelector` every 0.3 s; `visible` adds `checkVisibility`) |
| `wait_for_network_idle` | `timeout, idle_ms` | `wait_for_network_idle`: reads the daemon's event buffer (`drain_events`) for the current tab's `Network.*` events until none is in flight for `idle_ms` |
| `new_tab`, `switch_tab`, `list_tabs`, `current_tab` | `url` / `target, activate` / `include_chrome` / -- | the tab helpers; `new_tab`'s line on stdout goes to the worker's stderr, never the reply pipe |
| `close_tab` | `target` | `_local_close_tab`: `Target.closeTarget` on the tab, so a popup the chat never switched to closes too (Harness `close_tab` closes only a tab its caller switched to) |
| `js` | `expression, target_id=None` | `js`: `snapshot_walker.js` for every op that reads or writes the page, and the agent's own expression for the `js` op |
| `js_isolated` | `expression` | the worker's own `Runtime.evaluate` in an isolated world of the tab's top frame (`Page.createIsolatedWorld`), ONLY for `snapshot_walker.js` and its parts and the cover of `frame_cover.py`; before it, `_learn_closed_slots` hands that world the closed shadow roots with a slot in them |
| `frame_owner_count`, `closed_secret_count` | `coverable=False` (the first: an error where a component's style could win over one set on a frame) | the worker's own count over `DOM.getDocument` with `pierce`: every `iframe`/`frame`/`object`/`embed`, and the secret-looking fields and filled editable boxes inside closed shadow roots |
| `page_clock` | `state` (`hold`, `run`, `release`) | the worker's own event breakpoints on the page's timer and animation-frame callbacks (`reflex` `virtual_time`) |
| `cdp` | `method, params=None` | the worker's own call of Harness `cdp(method, **params)` on the daemon's current tab, for the `cdp` op; a param named `session_id` or `_response_timeout` (the helper's own arguments) is refused |
| `http_get` | `url, headers=None, timeout, addresses=None` | `_local_http_get` (Harness `http_get`'s plain `urllib` GET from the worker, a direct connection dialing only `addresses` when given, or, given an empty list, only the worker's own answers for the name when none is inward, redirects not followed, body read at most 512 KiB, no browser; `BROWSER_USE_API_KEY` is scrubbed, so never Browser Use's fetch proxy), for the `http_get` op |
| `set_files` | `expression, files, judged` | the worker's own `DOM.setFileInputFiles`: `expression` (the walker's `fileInput(ref, true)`) is evaluated in the walker's isolated world and must give a node, and `files` is 1 to 100 paths, the gateway's staged copies (the `upload` op). For a `webkitdirectory` node (read on the node in that world) it first sends `Page.bringToFront`, since the full Chrome build lists a staged folder into a folder field only for the active tab and Harness opens its tabs in the background, and, before the set, through `Runtime.callFunctionOn` on the node in that world, sets a flag on the node's wrapper there to false and adds a capture-phase `input` listener to the node's root (its document or shadow root, ahead of the page's own listeners on the field) that sets it true on the browser's own event whose target is the node (`isTrusted`; one the page dispatches is ignored) and then removes itself (the page cannot read or write the flag itself, and the reset keeps a flag an earlier upload left in the reused world from counting); it then reads that flag for up to 3 s, not the node's `files`, which the page's own `change` handler may already have cleared: a flag still false is `folder_field_unsupported`, nothing reported set; a flag read that fails because a new document replaced the page after the set (the top frame's `loaderId`, read just before the set, changed: the page navigated, as one that submits on its own `change` does) counts as filled |
| `chooser_files` | `x, y, files` or `opened, files` | the worker's own `upload via: chooser` (with no `files` it sets nothing and answers `opened`, the input and the address of its page; `opened` with the files sets them, with no click, while it is in that frame and the page there has that origin and path, else `frame_refused`): `Page.setInterceptFileChooserDialog` on for this call only, a click at `x, y`, then the first `Page.fileChooserOpened` within 3 s gets `DOM.setFileInputFiles` by its `backendNodeId`; `no_chooser`, `not_multiple` (2+ paths on `selectSingle`) and `not_folder_input` (`folder` on an input without `webkitdirectory`, read by `DOM.describeNode`) set nothing (the `upload` op itself never sends a folder this way: `_fits` refuses it first); a chooser opened in a frame that is not the tab's top frame or of its origin (`Page.getFrameTree`) is `frame_refused`; interception off in `finally` |
| `drop_files` | `x, y, files, judged` | the worker's own `upload via: drop`: no press; `Input.dispatchDragEvent` `dragEnter`, `dragOver`, `drop` at `x, y` carrying the staged paths; the browser's own hit test (`DOM.getNodeForLocation`, which counts from the top of the document, so where the view starts in it is added; through every shadow root, closed ones too, honouring `pointer-events: none` as the drop does) must find a node in the tab's top frame that is not itself a frame element (`IFRAME`, `FRAME`, `OBJECT`, `EMBED`, `PORTAL`, `FENCEDFRAME`), checked again before each of the three events (the page's own drag handlers run in between; a failed check after `dragEnter` sends `dragCancel`), else `frame_refused` |
| `landing_url` | `points, scrolls` or `ref, frame` | `[url, frame id, loader id]` of the innermost document that input at each point, or on a walker ref (of the child `frame`, when given), lands in: hit test, `DOM.describeNode` for the frame an element shows, and for a frame of another process `Target.attachToTarget` with its own frame tree, detached after the call, by the relay when the worker was stopped first (`CdpRelay.end_call`), and the remote objects it made are released. `["", "", ""]` when no page can be named there, `None` for a ref no page holds. With `scrolls` a point is followed by the documents around it; a ref always is |

`ops._page` interprets frame refs by default. Its keyword-only `frame_refs=False`
keeps arguments literal in the top document while retaining URL refusal and
isolated-world dispatch. App browser recipes use that mode for every walker call
([app-kit-platform](app-kit-platform.md), browser recipes).

`run.py`, Harness's MCP server, `upload_file` and the agent-helper loader are not
reachable through it (`fill_input` is, and only the `fill` op calls it, always on
`:focus`); the `upload` op uses the
worker's own `set_files`, `chooser_files` and `drop_files`, never Harness's `upload_file`.
With `judged` (an app's session, and a drop under a site grant) the worker compares the
destination's frame, loader, origin and path. Immediately before setting a held field,
the browser reads its current document and address together. Before each file drag event,
the browser reads the final viewport and address together in the judged document's world.
A change to the query or fragment alone does not change the judged page. A helper's failure comes back
as `HelperError` with Harness's own one-line message; `HarnessNotInstalled` and
`BrowserUnavailable` come out of `ensure()`.

**The supervisor.** `HarnessSupervisor` (one per gateway, `get_supervisor(home)`)
brings browser, relay, daemon and worker up in `ensure()` (serialised: a second
caller waits for the first), reports `status()` (`installed`, `version`,
`wanted_version`, `browser {kind, headless, reason?}`, `connection`
`connected|waiting_allow|disconnected|error`, `detail`, `agent_tabs`, `chromium`
`{version, platform, build, present, executable}`),
and stops all of it in `stop()`. `waiting_allow` has no deadline because the
connection is what keeps Chrome's Allow sheet on screen. When the relay's last
daemon websocket closes while the relay is open (a keepalive ping timeout after a
long idle or a host sleep closes it with 1011, and the daemon's CDP client does not
reconnect), the session reads `disconnected` with a detail saying so, and the gateway
logs one WARNING with the client's close code and reason (`no close frame` when it
sent none), the time since the last successful helper call and how long the browser
has been up. The next `ensure()` starts a fresh session once, as Disconnect then
Test does; a daemon that connects again before then keeps its session. The gateway
stops the supervisor on shutdown, before an in-place restart's exec, and before the hard
exit of a graceful shutdown that ran out of time (`server_runtime/browser_lifecycle.py`,
registered with `pre_exec_stops`; the cleanup hook unregisters it once its own
stop has returned; a teardown cut before its last child sets that handle aside,
never to be reused, so the next stop reaches the children it never got to
without retrying the tab close; that best-effort close is bounded at 3 s, so a
stalled CDP connection cannot spend the stop's bound before the children stop).
On Windows `terminate_and_reap` has no graceful step, so before the forced stop of
Kiro's Chromium (`_stop_handle`, `_abandon_start`, and the launchers'
`_stop_unowned`) the supervisor asks it to close and waits up to `_STOP_GRACE_SECS`
for the process to exit, so Chromium writes its profile (`exit_type` `Normal`) and
keeps recent cookies. A browser on the debugging pipe is asked when the relay closes
the pipe: Chromium closes on that exactly as on CDP `Browser.close`. One on the
fallback port is sent `Browser.close` over a connection of its own
(`relay.request_browser_close`, to the URL in `DevToolsActivePort`). A browser that
does not exit in that wait gets the forced tree kill. macOS and Linux send no close
request. A gateway that exits without this teardown leaves a fallback-port Kiro's
Chromium running on Windows (a browser on the pipe closes once the gateway's ends of
the pipe are gone), and Chromium hands a second browser on the same profile to
the first one. So before a Windows launch (`earlier_chromium.prepare_profile`) the
supervisor looks for a browser an earlier run left, and addresses it only when
the profile's `lockfile` exists, `DevToolsActivePort` names a live port, and the
endpoint at that file's browser path answers `Browser.getVersion` as Chromium. That
browser gets `Browser.close`, and the launch waits for its port to close and its
lock to go, then clears the session files so its tabs do not reopen. A browser that
still holds its port or lock at the deadline fails the start with a message naming
it, and its port file is removed. Nothing here signals a process. On macOS and Linux
the browser dies with the gateway, but Chromium's profile lock can outlive it:
`SingletonLock` is a symlink to `<host>-<pid>`, and Chromium refuses a profile whose
lock names another host (exit code 21, "in use on another computer") without checking
that pid, so a host whose name changes on restart kept its browser down until a person
removed the lock the sandbox hides. Before a POSIX launch the same `prepare_profile`
reads the lock (`earlier_chromium.clear_stale_singleton_lock`) and removes it, with the
`SingletonSocket` and `SingletonCookie` links Chromium recreates anyway, when its host
is not this one or its pid is gone here (`platform_compat.pid_exists`); it logs one line
naming the lock and the reason. A lock from this host whose pid is alive stays, as does
a target that is not `<host>-<pid>` or a regular file at the lock's path: those are
Chromium's own to judge. The gateway also
reclaims a stray daemon from a previous life at startup, then runs the startup
auto-install (see the driver section).

Each child stop writes one record, so a process that outlived a stop can be matched
to it: `child stop: what=browser_child pid=… outcome=… waited=…s` after
`_stop_process`, and `what=browser_daemon` with the pid from the ping reply when
`_shutdown_stray_daemon`'s grace loop ends. `outcome` is `exited`, `still_running`
(still answering, or its pid still exists, for the daemon), or `error:<class>` when
the reap raised. The record is DEBUG, and WARNING for `still_running`. It reports the
child only, never its descendants, and carries no command line or path.

### The browser

| Host | Browser | First run |
|---|---|---|
| macOS, Linux desktop, Windows with Chrome | the user's Chrome | enable `chrome://inspect/#remote-debugging` once, then Allow |
| Windows without Chrome | Edge | same |
| Server, no display, remote gateway | Kiro's Chromium, `--headless=new --disable-gpu --user-agent=<windowed string> --remote-debugging-pipe --user-data-dir=<data-home>/browser-profile` (on Windows plus `--remote-debugging-io-pipes=<in>,<out>`; `--remote-debugging-port=0` only where that launch fails) | none |
| Chrome's `RemoteDebuggingAllowed` policy is off | Kiro's Chromium | none |
| Windows without Chrome, Edge's own `RemoteDebuggingAllowed` policy (`SOFTWARE\Policies\Microsoft\Edge`) is off | Kiro's Chromium, with a window | none |

A snap-packaged Chromium is skipped: snap confinement breaks the debugging port.

On Windows, Chrome and Edge are each looked for under `%PROGRAMFILES%`,
`%PROGRAMFILES(X86)%` and `%LOCALAPPDATA%`, then where Windows has the program
registered (the `App Paths` key, `HKLM` before `HKCU`), then in the folders of `PATH`.
Only a full path counts: a bare name or a relative folder would be looked up in the
gateway's working directory.

On Linux the user-data directory follows the binary found: Chromium reads `chromium`,
every other reads `google-chrome`. A link goes by the name nearest the program that
tells the product: the program's own, its folder's (`/usr/lib/chromium/chrome`), then
each link's on the way back. Neither reads the other's, so "Your Chrome" never
attaches to the other product. It is looked for
under `$CHROME_CONFIG_HOME`, then `$XDG_CONFIG_HOME` (each only when absolute), then
`~/.config`. Each that exists is checked in that order, and the first with a live
debugging port that may be attached is used. `~/.config` stays in the list when a
variable is set because the variables are the gateway's own, and a browser started
from the desktop may not carry them.

**A Linux gateway started outside the login** (`browser_harness/desktop_session.py`).
The installed system service names no `DISPLAY` or `WAYLAND_DISPLAY`. Discovery then
asks the user's systemd manager for the live desktop session
(`platform_compat._user_manager_desktop_session`, the lookup "Show in file manager"
uses), and a live one counts as a display. A windowed Kiro's Chromium is started with
that session's variables where the gateway's own environment lacks them. The service
starts before anyone signs in, so its warm headless Chromium predates the desktop:
`ensure()` replaces it once discovery would pick a windowed browser, only while no chat
window has a worker, tab or browser context in it or is making one. One in use is kept;
a request still asking for the browser does not count as use. The lookup keeps
its answer for 30 s; before a start or such a replacement, `ensure()` asks again when
that answer is "no session", so a chat right after the login finds it. The startup warm
itself ignores a login that lands while it runs (`login_ignored`), so it never opens a
window or Chrome's Allow sheet; the next `browser` call or Test finds the desktop. The
startup install and the repair ignore the login too, so such a host always gets Kiro's
Chromium: Automatic falls back to it when Chrome's remote debugging is off.

**Old libcups: the headless shell.** The full Chrome for Testing build links
`libcups.so.2` and binds every symbol at load, so on a Linux host whose libcups
lacks `ippValidateAttributes`, `cupsFindDestDefault`, `cupsFindDestSupported` or
`cupsUserAgent` (Amazon Linux 2: cups-libs 1.6.3) it exits 127 before it opens
the debugging pipe. There `chromium.wanted_build` picks the same version's
`chrome-headless-shell` (the `{build}` in both download URLs), which links no
libcups, and keeps it in `chromium/154.0.8037.0-headless-shell/` beside the full
build's directory. Everything that reads or fetches Kiro's Chromium goes through
that one answer: `chromium_state` (so on such a host a full build already on
disk reads as not downloaded, and the startup auto-install fetches the shell),
`download_chromium`, and therefore the executable the supervisor launches, with
the same flags. The shell has no window, so on such a host Kiro's Chromium is
always headless: `supervisor._choose` reports a `kiro_chromium` choice as
headless even when a display and a windowed pin would otherwise give it one, so
status, the live card and the startup warm never offer a window it cannot show. `libcups.py` decides from the filesystem alone: the first
native 64-bit `libcups.so.2` in the linker's system directories (never
`LD_LIBRARY_PATH`), its ELF dynamic symbol table parsed in Python. It launches
nothing, so `install_state` and the status poll still launch nothing, and it
needs no binutils. No libcups found, or none readable, is no evidence and keeps
the full build; macOS and Windows always get the full build. A version bump
re-reads `libcups.REQUIRED_SYMBOLS` from the new build's
`nm -D --undefined-only`.
Kiro's Chromium speaks CDP over `--remote-debugging-pipe`, so it opens no port at
all. On macOS and Linux the pipes are fds 3 and 4, moved into place by `/bin/sh`
before `exec`. Python cannot hand a Windows child fds 3 and 4, so there
`--remote-debugging-io-pipes=<in>,<out>` names two pipe handles the browser
inherits; besides its standard handles they are the only handles the spawn passes
on (`_launch_chromium_io_pipes`, `chromium_io_pipes.py`). The launch is proven by
a `Browser.getVersion` reply on the pipe; a Windows browser that does not answer
is stopped, a warning is logged, and the browser is started again with an
ephemeral port, reachable by any local process (security table).
A headless launch also passes `--user-agent=<the windowed string>`
(`browser_harness/user_agent.py`): headless Chromium's user agent reads
`HeadlessChrome/<major>.0.0.0`, and some sites answer 403 to any request carrying
that token, their own sign-in script included, so the page never leaves its
loading screen. The string is Chromium's reduced user agent, built as Chromium
builds it: the frozen platform token of the build's OS (`X11; Linux x86_64` on
every Linux CPU, `Macintosh; Intel Mac OS X 10_15_7`, `Windows NT 10.0; Win64;
x64`) and `Chrome/<major>.0.0.0`, the major read from the build being launched
(`ChromiumState.version`), never written out. A platform with no token or a
version whose major is not a number adds no switch. The switch covers every
browser context, tab, popup and worker from the first request, which a per-tab
CDP override could not. The switch does not set the client hint brands. On the
full build they need nothing: `Sec-CH-UA` names `Chromium` and a GREASE brand,
never a headless one, and with the switch set Chromium leaves the high-entropy
`fullVersionList` hint empty. The headless shell still lists a `HeadlessChrome`
brand in `Sec-CH-UA` and `navigator.userAgentData` (measured on 154.0.8037.0;
#48941). A windowed Kiro's Chromium and the user's own Chrome or Edge get no
switch.
`--no-sandbox` is added only when the gateway runs as root. Kiro's Chromium is
always launched with `--use-mock-keychain --password-store=basic`: its network
service otherwise fetches the cookie-encryption key from the OS keystore, and on a
fresh Chrome for Testing that is a macOS Keychain (or Linux keyring) prompt a headless
browser can never answer, behind which every `http(s)` navigation -- loopback included
-- hangs forever while `data:` pages still load. The key stays in memory; the profile
it protects is Kiro's own hidden leaf. Kiro's profile is a
`HIDDEN` crew-home leaf: cookies from a takeover login stay there and the agent
cannot read the file. Tabs do not survive a relaunch of Kiro's Chromium: before
each launch the supervisor removes the profile's session files
(`Default/Sessions/` and the older `Current`/`Last` `Session`/`Tabs` files), so
pages from closed chats are not reopened; cookies and logins are kept. The
user's own Chrome or Edge is never touched. `browser.choice` (`auto|user_chrome|kiro_chromium|headless`)
overrides the order by hand.

**A gateway inside WSL.** WSL is a Linux host to the order: it looks for a Linux
Chrome only and never probes or drives the Windows Chrome or Edge under `/mnt/c`.
When `auto` or `user_chrome` then falls back to Kiro's Chromium with no Linux Chrome
found (with or without a display, or under a Linux Chrome policy that turns
debugging off), the choice carries `reason` (`discover.WSL_REASON`, detected with
`sandbox_probe.is_wsl`), and Settings -> Browser shows it verbatim under the main
card. Which browser is chosen does not change.

**Private-network addresses (`browser.local_network_access`, on by default).**
Chromium's Local Network Access check asks a page in the public address space for
the `local-network` permission before it fetches a private address (10.x,
172.16/12, 192.168.x) and for `loopback-network` before it fetches 127.0.0.1 or
localhost. Headless Chromium has no prompt, so both read as denied and a public
page whose API resolves to a private address fails every call. With the setting
on, `browser_harness/local_network.py` sends `Browser.setPermission`
`{name: "local-network"}` = `granted` with no origin (every origin) once at each
start of Kiro's Chromium, before the credentials and the daemon, and once into
each per-chat browser context `seed_context` fills, before its credentials.
`loopback-network` is never granted, so a page still cannot reach the gateway or
another loopback service; the `--disable-features=LocalNetworkAccessChecks`
switch is not used because it opens loopback too. Clouds serve instance metadata
and container credentials on link-local addresses (169.254.169.254, ECS
169.254.170.2, Tencent 169.254.0.23, ...) and on a few others (`host_vet`'s
metadata list, `url_gate._METADATA`: fd00:ec2::254, EKS fd00:ec2::23,
100.100.100.200, fd20:ce::254, Azure 168.63.129.16, OCI 192.0.0.192). Chromium classes all of them as local network, so the grant alone
would open them to every page and with them the host's role credentials. Every
launch of Kiro's Chromium therefore passes `--ip-address-space-overrides`
classing all of 169.254.0.0/16 and each of those addresses as
loopback, on any port (`local_network.METADATA_RANGES`, built from `host_vet`'s
list so the two cannot drift), setting on or off. Chromium matches an entry only
against the connection's own address family and ignores an unbracketed IPv6
entry, so every IPv4 range is also listed in its IPv4-mapped (`::ffff:0:0/96`)
and NAT64 (`64:ff9b::/96`) forms, and every IPv6 entry is written `[addr]/len`. IPv6 link-local (fe80::/10)
stays open, as `host_vet` keeps it: no cloud serves metadata there and LAN devices
answer mDNS names with it. A refused address needs `loopback-network`, which is
never granted. The class is taken from the
address the connection goes to, so a hostname that resolves there is refused too.
The person's own Chrome or Edge gets no grant. The setting is read when the grant is sent, so a change applies at
the next browser start, and to each per-chat context created after it; a config that cannot be read grants nothing (the
supervisor's reader marks a file that is present but did not read whole, so a saved
off is never replaced by the default), and a browser that refuses the grant keeps
its own default and starts as before. Each grant writes one SEL row
(`browser_harness.local_network_granted`, the context and `scope=all_origins`). With
the setting off, a windowed Kiro's Chromium shows Chromium's own prompt. Its switch
is Settings > Security > Browser.

Under `auto`, each start first checks that the person's Chrome or Edge accepts
debugging connections (a live `DevToolsActivePort`). When it does not (remote
debugging is off), the start moves on instead of failing: on Windows a refused
Chrome is followed by Edge, checked the same way; a refused Edge, no Edge, or
any other platform goes to Kiro's Chromium, with a window. While a browser is
held, status reports it. Otherwise status makes the same choice again, skipping
the browsers the last start refused, and every start checks the person's
browsers again. If Kiro's Chromium is not downloaded yet, the start fails
saying so, and Settings shows Install on the main card. A hand pick of
`user_chrome` never falls back: it fails with the remote-debugging step.
On Linux a live port is attached only when the program holding it runs outside
the agent's sandbox (`user_browser_proof.py` places it by user namespace); one
the sandbox started, or one whose place cannot be read, is treated as remote
debugging off, under `auto` and on a hand pick alike, but for the message of a hand
pick, which then gives the reason. On macOS the code signature of the running holder
decides (`running_signature.py`: the browser's identifier and its maker's team), since a
Chrome that stays open over its own update runs on from a copy of itself
(`.app.bundle`): neither its path nor its name tells. On Windows the holder must run one
of the files where discovery looks for that browser (`discover.windows_programs`; a
folder of `PATH` counts only where the browser was found there). On both, another
program, or one that cannot be read, is not attached. On every system the relay asks the
same of its own connection once the browser accepted it, and sends no command on one that fails
(`user_browser_proof.peer_check`), since the port can change hands in between;
each of the two decisions is one SEL row, allowed or denied.

A Kiro's Chromium that exits before its debugging port opens, or before the
daemon answers, fails the start at once
with `Kiro's Chromium exited with code <n>`, also when the start first meets the
closed connection (the local-network grant and the credentials go to the browser
before the daemon starts): it then waits up to 2 s for the exit code instead of
answering `relay is not connected`. On macOS and Linux its stderr goes
to a pipe of the gateway's own, drained for the browser's whole life (only the
oldest 4 KiB and the newest 4 KiB kept, in memory; `chromium_stderr.py`), and
its last stderr lines
follow, redacted, so a missing shared library is named by the loader's own
report rather than by a 60 s `the Harness daemon did not start in time`. When
the newest bytes had to drop the start of the stream, the first `FATAL:` lines
from the oldest bytes are quoted ahead of the tail, after a `...`, since
Chromium writes its cause first and a register and stack dump longer than the
tail buffer after it (its `ERROR:` lines are not quoted from there: every start
writes a few, and the start failures it reports at that level write no dump, so
they stay in the tail); every kept line, both buffers,
is judged by the stderr publication policy (`acp/stderr_tail.py`) before any is
quoted, so a credential anywhere in them withholds the whole excerpt. A quoted
`No usable sandbox` (Chromium's zygote got no sandbox, typically on a host whose
kernel restricts unprivileged user namespaces) carries a conditional remedy: an
AppArmor profile the operator attaches to Kiro's Chromium's own executable path,
as Chromium's documentation describes, rather than `--no-sandbox`; the
user-facing steps are in
[troubleshooting](../../../src/kiro_crew/docs/troubleshooting.md#kiros-chromium-exits-at-once-on-linux).
On Windows stderr is discarded.

Chrome 144+ asks "Allow remote debugging?" once per connection. The supervisor's
`waiting_allow` state never times out that prompt; the live card shows the one
step ("click Allow in Chrome") until it is answered.

### Credentials

Kiro's Chromium starts with an empty profile, so on a headless or remote host a
site behind a sign-in the agent cannot perform (a device-bound login, a hardware
key) is a wall the person has to climb by takeover every time. An edition that
already holds the user's session fills it (`browser_harness/credentials.py`):
`PlatformContext.browser_credentials`, a `BrowserCredentialProvider`
([platform-context](platform-context.md)). The public Default's `name()` is
`None`, so nothing is called and the public browser is unchanged.

**Opt-in.** `browser.credentials.enabled` (default unset) and
`browser.credentials.domains` (default empty) are set from Settings -> Browser
(the sign-in switch and, under More, the sign-in sites; see Settings -> Browser
below) or the config file. An unset `enabled` and an empty `domains` take the
provider's `default_settings()` (`{"enabled": bool, "domains": [...]}`), so an
edition can ship them on; a value the owner set always wins; with neither the
provider is off. While it is off only `name()`, `default_settings()` and
`fingerprint()` are called. A cookie is set only when its domain is in BOTH the
provider's `domains()` and `browser.credentials.domains` (each entry covers itself
and its subdomains; a single label, an IP, a wildcard or a port is not an entry).
The two lists scope these bulk cookies, a sign-in host's own included; signing one
origin in (below) is not narrowed by them.

**The channel is the gateway's own.** `_start` calls `_apply_credentials` after the
relay is connected and BEFORE the daemon starts: `Storage.setCookies` on the browser
target, sent with `CdpRelay.send` on the relay's own upstream connection (the one
the screencast and takeover use; the daemon's requests are renumbered beside it),
into the default browser context the daemon's tabs live in. It never goes through
the agent's `browser` tool or the helper worker, whose allowlist has no cookie
helper. One refused batch is retried cookie by cookie, so one bad cookie does not
lose the rest. Verified against Chrome for Testing 154: a cookie set at browser
level before any tab exists is read by a tab created after it, as a session cookie.

**When it is applied again.**

| Trigger | What happens |
|---|---|
| Every launch and relaunch | `_start` applies before the daemon starts |
| An agent `navigate` or `tabs` op | the op route (`dashboard/handlers/browser_ops.py`, under the chat window's lock) calls `refresh_credentials_if_source_changed()`: one `fingerprint()` call bounded at 2 s and a config read. When the fingerprint or the resolved `browser.credentials` settings differ from the last apply, or the earliest `expires` of a cookie the gateway set has passed (`PlacedCookies.next_expiry()`, a memory read), the provider is re-pulled before the page loads. A `None` fingerprint means "cannot tell" and is not a change. The re-pull is bounded at 8 s (`NAV_REFRESH_BUDGET_SECS`): past it the page loads with what the browser holds, `reason` reads `refresh_timeout` (while the settings are unchanged; after a settings change the block reads `pending`), and the old key is kept so the next navigation retries. The three bounds sum to `budgets.CREDENTIAL_WORST_S` (15 s), which the gateway's worst case and so the shim's HTTP timeout include. A failure never fails the op |
| A sign-in bounce the background signer does not sign, or a main-frame `401` | the sign-in guard (Signing one origin in, below) calls the same `refresh_credentials_if_source_changed()` before the request goes on, bounded by `budgets.CREDENTIAL_WORST_S`, so a session the person renewed on this machine is in the browser before it signs in by itself. A failure only skips it |

The navigation trigger is what both a person re-running their sign-in tool (the
tool rewrites its file, the fingerprint moves) and a switch flipped in Settings
rely on: the next page carries the change. While a start holds the supervisor's
lock (the person's Chrome can wait on its Allow sheet without deadline) the check
waits at most 5 s (`CREDENTIAL_LOCK_WAIT_SECS`) and then lets the page load; the
next navigation tries again. **The person's own Chrome or Edge is never filled**: a
start on either records `skipped` / `user_browser` and the provider is not called.

**Per-chat contexts.** Under `browser.isolation: per_session` (The relay, below)
the default context's cookies do not reach a chat's context, so each new context is
filled on its own: `seed_context` applies the same provider and settings with
`Storage.setCookies` carrying the context's `browserContextId` (target reason
`context`, one SEL row as for any apply). Every re-apply above pulls from the
provider ONCE and writes the same cookies into the default context and each open
context (`credentials.apply(contexts=...)`), so the whole refresh stays inside
the one navigation budget however many chats are open; the status's
`applied_per_context` and the SEL row's `contexts=` carry each context's landed
count, so a context the cookies missed stays visible. On the person's own
Chrome or Edge nothing is filled: the chat signs in through a takeover.

**Session cookies.** Every cookie is set WITHOUT `expires` (CDP reports it
`session: true`). Chromium can still keep a session cookie in the profile's
`Cookies` file (seen on a real machine: the row with `is_persistent=0` after
Chromium stopped), and a delete it has not yet committed is lost at its exit. So
`_stop_handle` deletes every cookie the gateway set, in every context
(`PlacedCookies.delete_all`, bounded like the tab close), and, once Kiro's
Chromium has exited, removes those rows from the profile's cookie files itself
(`credentials.purge_from_profile`: `Default/Cookies` and `Default/Network/Cookies`,
matched on name, path and host). Every stop goes through it: the gateway's exit,
Settings' Disconnect and a relaunch. A Chromium that crashes while the gateway is
down can leave them until the next start's apply overwrites or drops them. Expiry still counts: a cookie whose `expires` has
passed is dropped.

**Stale cookies are deleted.** `credentials.PlacedCookies` (one per browser, in
the supervisor's memory, reset when a new browser starts) remembers per context
each cookie the gateway set: its CDP params without the value, and the `expires`
the provider gave. Every apply passes it in. Per context it first deletes each
remembered cookie whose `expires` has passed, from memory alone, before the
provider is asked: a provider slower than the 8 s re-pull budget, or the switch
turned off, never keeps an expired cookie in the browser. After a pull that
succeeded (no error code, or `source_expired`) it deletes each remembered cookie
the pull leaves out, including one whose domain the owner removed from
`browser.credentials.domains`. A failed pull (`provider_failed`,
`provider_timeout`, a `CredentialSourceError` such as `source_missing`) deletes
nothing more, so a hiccup signs no one out. An expired cookie the pull returns
renewed is set again after its delete. A cookie is forgotten only once its delete
landed; one Chromium refused is tried again at the next apply. When an expired cookie
went and the pull is cut short by the budget or fails, a renewal is owed
(`next_expiry()` answers `0.0`) and the next navigation pulls again; only a pull
that works across the whole browser pays it, never one chat's context seed. The delete is
`Storage.setCookies` with the same name, domain, path and flags, an empty value and
`expires: 1`: Chromium drops the cookie and writes nothing to the profile (verified
against Chrome for Testing 154, in the default context and in a per-chat one, with
the profile's `Cookies` database empty after close). Only cookies the gateway set
are touched; a cookie a site set under its own name stays. A site that re-issued
the same name, domain and path itself loses that copy too, which is what the
provider's domain declaration accepts. Expiry is checked before a navigation, not
while a page sits open. The status's `removed` counts the deletes. Turning the
switch off removes only the cookies already past their `expires` (see Accepted
residuals).

Each cookie is normalised to CDP's `Network.CookieParam` (string `name`, `value`,
an explicit `domain` that is a host name, `path`; boolean `secure`, `httpOnly`; `sameSite`
`Strict|Lax|None`, anything else is Lax, and None without Secure becomes Lax because
Chromium would refuse it). A cookie with a control character (its domain lands in
the SEL row) or a non-boolean flag is dropped. A provider call runs in a worker
thread bounded at 15 s (`PROVIDER_TIMEOUT_SECS`); a raise or a timeout becomes a
fixed code (`provider_failed`, `provider_timeout`, `provider_bad_shape`) and the
browser starts without the cookies.

**A missing or expired source is a state, not an error.** A provider that raises
`credential_files.CredentialSourceError` reports its code (`source_missing`,
`source_symlink`, `source_not_owned`, `source_permissions`, `source_too_large`,
...); `source_missing`, and cookies that were all dropped (`source_expired`), put
the block in `needs_refresh`, as does the provider's own `status()` answering
`needs_refresh: true`. The provider's `status()` is read after each apply and
reduced to `{needs_refresh, message}`; `message` is edition-authored text
(printable, at most 200 characters) Settings shows as-is.

**Signing one origin in.** A provider may also have two OPTIONAL methods
(not Protocol members; read with `getattr`; the public Default has neither, so
nothing below runs there; [platform-context](platform-context.md)):
`sign_in_hosts()`, the exact hosts of the sign-in service, and `sign_in_for_origin(target, origin, sign_in_url, *, site_cookies)`.
`browser_harness/sign_in_guard.py` owns it (how it reads URLs and paused requests
lives in `sign_in_urls.py`, and its answers to a step at the sign-in service and to a
page's own sign-in request in `sign_in_guard_hop.py`; `sign_in_guard` stays the
import path). It is an
assist and never a block, under the owner's decision
`docs/decisions/2026-12-04-the-agent-browser-sign-in-guard-assists-and-never-refuses.md`:
no request is refused on account of sign-in, so every site that the browser signs
in to by itself with the edition's seeded session (as on 0.13) still does. After each
credential apply (`sign_in_guard.reconcile`) the guard is on only for Kiro's own
Chromium with `browser.credentials.enabled` on and a provider with both methods and
a valid host, and off (`Fetch.disable`) otherwise. A `domains()` call that fails or
times out keeps it on. Turning it on, off or to other hosts is `prepare`
(synchronous: the supervisor holds the guard before any await) then `converge`,
which sends each session only the `Fetch` state it does not hold yet and records it
only once the browser answered; the relay hooks stay until every session's
interception is off. A run cut short (the 8 s re-pull budget) leaves the credential
key unapplied, so the next navigation runs it again and finishes what is left (an
unsettled guard is owed that run even with no applied key). At a browser start a run
that does not land fails the start, so no op runs on a browser without its
interception. While on, every agent tab's resident relay session (the one
`set_appearance` and `resize` use, adopted once per tab; the daemon hears of a new
tab only after it) carries `Fetch.enable` with two kinds of pattern: every
`Document` response, and every request to a sign-in host on any scheme and port
(`*://<host>*`; `classify` keeps the exact host).

**The held bounce.** A main-frame 3xx whose `Location` is a sign-in host, and a
main-frame `GET` to one (a script that moved the page there), are held while the
background signer is asked for the site the tab is leaving. When it signs, the held
request is dropped (`Aborted`) and the page is opened again with the site's new
cookies. When it cannot, for ANY reason (a provider code, a fault, a timeout, a
cookie that did not land, a caller or switch that no longer allows it, a sign cut
by the op's end or a stop), the held request goes on to the sign-in host, so the
browser signs in there with its own session, which an edition's bulk `cookies()`
seeds. Every other request goes on at once and asks nothing: a frame's, a form the
page posts to a sign-in host (the signer gets only a URL, so it could never send the
form's body), the agent's own `navigate` to a sign-in host, a hop from a sign-in
host's own page, any request while the person holds the tab, a tab no chat is known
for, and any bounce of a host the signer was asked about by the same tab's same op
in that browser context within `sign_in_guard.RETRY_WINDOW_S` (30 s, signed or not;
so the request a fallen-back redirect leads to goes on, and a site that bounces again
right after a sign, with a second sign-in of its own, goes to the browser's own
sign-in rather than a second sign whose landing the site no longer takes). The op is
the one `note_caller` counts, so the agent's next `navigate` of the site, or another
tab, is asked again, at most `SIGNS_PER_WINDOW` (3) tabs' ops for one host a window.
A tab whose page the guard re-opened after a renewal `sign_in_guard.RENEWAL_REOPENS_MAX`
(3) times with no op that can move it since is not asked either, however late it bounces,
until its next such op.
The guard never fails a
request with `BlockedByClient` and never replaces a page.

**Renewing the seeded session.** Before a bounce goes on to the sign-in host, and on
every main-frame `401` answer, the guard calls the supervisor's
`refresh_credentials_if_source_changed` (bounded by `budgets.CREDENTIAL_WORST_S`;
a failure or a busy lock only skips it): when the provider's `fingerprint()` moved
(the person renewed their session on this machine) or a cookie the gateway set has
reached its `expires`, the edition's cookies are re-pulled first, so the browser
signs in with the renewed session instead of the expired one. Nothing else changes
about that re-pull (When it is applied again, above).

Pausing every document response costs one gateway round trip per page load; the
narrower choice (pausing only sign-in-host requests and reading the redirect from
`Network.requestWillBeSent`) would lose a held redirect's `Set-Cookie`, which the
provider needs. **Which origin.** The site the tab is leaving: the host that
answered with the redirect (for a request the browser makes to the URL a redirect
it was let through named, that same host; the guard keeps that URL only as a
fixed-size digest, `sign_in_urls.digest`, and the redirecting URL up to
`LANDING_MAX_CHARS`), or for a script move the page the tab is on; never the sign-in
URL. It must be `https`, not a sign-in host, and pass the caller's URL gate (the
page, or a same-origin page it already passed, such as a `/oauth2/start` hop), the
sign-in switch as it is now and the governance ceiling's browse decision (the
gateway's and the chat whose op last ran on the tab, which a popup takes from its
opener). No domain list narrows it: `domains()` and `browser.credentials.domains`
scope only the bulk cookie pull. The provider gets the origin, the sign-in URL
(always plain; `target.reason` is `navigate` during the agent's `navigate`, else
`renew`) and the site's own cookies for that host (the context's jar plus a held
redirect's `Set-Cookie`), in a worker thread bounded at 15 s. One sign runs per
context and host; a second tab that bounces for the same host meanwhile joins it,
and only the tab whose bounce started it opens its landing. Its cookies are kept
only when each names the origin's host exactly or no domain (`cross_host` when none
is left), written host-only (`url=origin`), `secure`, as session cookies into that
tab's browser context, then read back by name, host, path and value: every cookie
must have landed and an older one of the same name does not count
(`readback_missing`). The switch, the caller's URL gate, the ceiling and whether the
person holds every waiting tab are read again once the provider answers; a change
meanwhile writes nothing, and the bounce goes on.

**A page's own request.** A page's own `fetch` or XHR to a sign-in host goes on. It
signs nothing unless the provider has the optional `page_request_origin(sign_in_url)`,
which reads the bare `https://host` origin that URL would sign in (a console's API
host). Then that origin is signed for itself (`SignInGuard._sign_page_request`) when
the request is the tab's main frame's, the caller's URL gate passes both the page and
the named origin, and the origin passes the same checks as above. The provider gets
`target.reason` `page_request` and an empty sign-in URL. Its `target.start_url` is the
URL on that origin the request was redirected from (path, no query; kept from the
tab's `Network.requestWillBeSent`, matched by the paused request's `networkId`, at
most 64 kept per guard and 2,048 characters each) when the caller's URL gate passes
it, else empty: an API gateway host serves under a path and answers its root with a
403 that redirects nowhere. Each (context, host) is asked
at most once per window, signed or not, and one at a time. The guard re-opens nothing
for it; a sign that lands while the agent's `navigate` runs re-runs that navigate
(below, bounded), and otherwise the page's own retry carries the new cookie. A sign
that ran is recorded on the tab and in SEL with `via=page_request`. The public
Default has no such method, so there it signs nothing.

**A step at the sign-in service.** When the signer cannot sign a site, its bounce
goes on and the sign-in service often sends the tab, by its own server redirect, to a
second sign-in host (an identity provider's authorize step) that accepts only a
session the browser may not hold. A provider with the optional
`sign_in_hop(hop_url) -> Optional[str]` (`browser_harness/sign_in_hop.py`) is asked
for that step: a main-frame `GET` to a sign-in host the signer did not sign, whether
a sign-in host's own 3xx named it (`SignInGuard._followed`) or the site moved the tab
there itself, by its own 3xx or its page's script (`SignInGuard._hop_hosts`). Never
a form, a held tab, the agent's own `navigate` to a sign-in host, or the callback a
step was just answered with, and at most `HOPS_MAX` (6) per tab within the 30 s
window. The caller's chat, the ceiling and the switch are read before, and again
with the caller's URL gate and a takeover once it answers. A callback that is
`https`, printable ASCII with no space, has no user name and is at most 16384
characters is sent to the tab as a `302` (`Fetch.fulfillRequest`) when it is on one
of the step's hosts: for a step a sign-in host named, a sign-in host, a host whose
own redirect this tab's current chain came through (`SignInGuard._callback_hosts`),
the page it showed before or a host its op asked for; for a move the site made, only
that site. The browser then
finishes the service's own answer, the form it posts to the site and the site's
cookies on whatever domain the site sets them. Any other answer, a raise or a
timeout lets the step go on as before. It is no sign for the navigate's re-open
count. The tab and SEL get `signed_in` with `via=hop` and the step's host, never the
callback.

A page's own `fetch` or XHR `GET` to a sign-in host is the second case. A provider
with the optional `sign_in_fetch(url, origin) -> Optional[str]` is asked for it, at
most `FETCHES_MAX` per page load (below), only when the request's `Origin` is
the page the tab shows, its URL carries exactly one `https` `redirect_uri` with no
user name on that page's own host (`sign_in_hop.issued_to`), the caller's URL gate
allows that page and the person does not hold the tab. The provider answers the body
the sign-in host would have answered that page with, issued to that host only, or
`None`. The guard reads the switch, the ceiling, a takeover, the shown page and the
caller's URL gate again, then answers `200` with that body (printable ASCII, at most
16384 characters) and `Access-Control-Allow-Origin` set to that origin. Anything else
lets the request go on. The tab and SEL get `signed_in` with `via=hop_fetch` and the
page's host, never the body. Decision:
`docs/decisions/2026-12-05-the-edition-may-answer-the-browsers-own-sign-in-step.md`.

**The two caps.** `FETCHES_MAX` (12) counts per page load: a main-frame document
that lands without a redirect (`SignInGuard._note_document`) starts it again, so a
page that calls many APIs is not charged for the load before it. Across loads, a
landing included, a tab has at most `FETCHES_WINDOW_MAX` (`FETCHES_MAX` times
`HOPS_MAX`, 72) answered per 30 s, so a page that reloads itself is never signed
without bound; `HOPS_MAX` (6) per tab per 30 s still bounds the sign-in steps. When
either cap stops the provider answering, the tab and SEL get one `not_signed` row
with `reason=rate_cap`, `via=hop` or `via=hop_fetch` and the host, once per `via` per
host per tab per window (the two page-request caps share `via=hop_fetch`), instead of
nothing. A request past `FETCHES_MAX` goes on unsigned, and the sign-in step the page
then makes is answered as any other (within `HOPS_MAX`): the reload it leads to lands
and starts the count again, so it is signed when it makes at most `FETCHES_MAX`
sign-in fetches. A page that makes more than `FETCHES_MAX` on every load, the reload
included, is answered `HOPS_MAX` steps and `FETCHES_WINDOW_MAX` requests a window,
then left on the sign-in page as on main, with a `rate_cap` row for each cap.

**A landing.** A sign-in whose result is a one-time value in the URL (an `id_token`
or a `code` the site reads from its own address) sets no cookie, so an `ok` answer
may name `landing`, the `https` URL its chain ended on, with `cookies` possibly empty
(`count` 0). A landing that is not an `https` URL, or is longer than
`LANDING_MAX_CHARS` (4096, the `navigate` op's own URL cap), is `provider_bad_shape`,
refused whole, never cut. At the re-open the tab opens the landing instead of its
page, only when its host is the origin's, one the tab's op asked for, or that of the
page the tab showed before it moved (`_shown_host`), it is not a sign-in host, and
the caller's URL gate passes, judged when the sign returns and again right before the
tab opens it. A landing the tab may not open from a sign that also wrote cookies is
dropped and the page is re-opened as for any sign; from a sign that wrote none, it
signed nothing the tab can use, so it is `not_signed` and the bounce goes on (one
withdrawn after the bounce was dropped is `nav_failed`). The landing URL is never
written to the audit or security log, and the `sign_in` block names only the host.
Its one-time value is shown to the agent like any page URL (the committed URL, a tab
list, a snapshot), never masked: it is in the tab's address bar and history anyway,
and the site redeems it at load.

**The re-open.** A sign between ops (a renewal) re-opens the page in the tab, unless
the person holds the tab (`held`), an op that can move the page (not a read-only one)
started on that tab since it bounced (`moved_on`), or the bounced page was a form post
with no landing (`resubmit`: a GET would drop what it sent). It re-opens the bounced
page when the caller's URL gate allows it, else the same-origin page the tab showed;
with neither, or a page that does not load, the result is `nav_failed` and the agent
opens it. Once it has re-opened one tab's page `sign_in_guard.RENEWAL_REOPENS_MAX` (3)
times with no op that can move it started there since, each counted as the re-open is
sent, that tab's bounces are not put to the signer, so a site that keeps sending
the re-opened page back to sign in never loops through it: they go on as in "The held
bounce" above, and a step at the sign-in service may still be answered ("A step at the
sign-in service", above). A sign during the agent's `navigate` is re-opened by that op
(`browser_harness/sign_in.py`) through `navigate_to` (bounded by
`budgets.SIGN_IN_NAV_S`), so the agent gets a judged landing; only a sign whose
bounce happened during that navigate, or a page request's sign that started and
succeeded during it, re-runs it. A held bounce can outlast the helper's own wait for
the page (`Page.navigate` timing out in the daemon); when the `navigate` raises after a
sign started on its tab during it, it is opened again through the same re-open; a
re-open that raises the same way is followed by another, within the cap and budget;
an error with no sign during it is raised as before. After a re-open it re-runs again only when a host
not signed before that re-open signed during it, at most `sign_in.REOPENS_MAX` (3)
re-opens per navigate, and only while a whole re-open (`SIGN_IN_NAV_S`) still fits in
the route's sign-in budget (`budgets.SIGN_IN_WORST_S`, counted from the op's end;
each wait for a sign is cut to what is left of it). After each re-open's
`navigate_to` returns it also waits up to `sign_in.LOAD_GRACE_S` (3 s, inside that
budget) for a sign the re-opened page starts by itself. A host that only signs again,
or the last re-open's sign, is reported `signed_in` with `nav_failed`; a new host that
signed during the last allowed re-open is reported `reopen_cap` instead, and the
gateway logs one line naming the hosts (never a URL).

Nothing deletes a cookie on a sign-in host: the bulk `cookies()` pull may set one
when both domain lists allow its domain. The op result carries
`sign_in: {outcome, reason, provider, host, note}`: `outcome` is `signed_in`,
`not_signed` or `held` (the person holds the tab, or every tab waiting on the sign);
`reason` is a provider code (`not_signed_in`, `device_check_failed`, `signer_missing`,
`signer_timeout`, `refused`, `other`; anything else reads as `other`) or a core one
(`provider_timeout`, `provider_failed`, `provider_bad_shape`, `cross_host`,
`readback_missing`, `nav_failed`, `reopen_cap`, `moved_on`, `resubmit`, `rate_cap`); `note` is a
fixed sentence (for a sign that did not land, it says the browser signs in by
itself) or the provider's `message` (how an edition tells the agent that this
machine's own session has run out and what the person runs), through the
exfiltration-URL and credential redactors whole, then cut to 200 printable
characters. A renewal between ops shows on the tab's next op; a bounce that went on
unasked records nothing. The `browser` tool prints the block on every answer, a
refusal and the snapshot, screenshot and read formats included
(`mcp_tools/browser._popup_note`). Each sign writes ONE SEL row
(`browser_harness.sign_in`, caller `gateway`): provider, host, outcome, reason and
cookie count, never a URL or value. The cookies a sign set are remembered without
values in the guard's own `PlacedCookies` (keyed by the host their `url` names) and,
once `sign_in_guard.halt` has turned the guard off and cancelled every sign in
flight (an op that ends, or a takeover that cuts it, cancels its own signs the same
way, and each bounce they held goes on), deleted before Kiro's Chromium stops, and
purged from the profile after, like the bulk ones. Browser-wide as well,
`Fetch.enable` on the browser target itself (no session) holds the same sign-in-host
request patterns, so a target with no guarded session yet (a popup's first request
before the relay adopts it, a worker, a cross-process frame) goes on as it is, never
signed (`SignInGuard.on_browser_paused`; the relay hands those pauses to the guard
and to no daemon client). Not covered: a tab whose adoption failed is never signed.

**File hygiene for providers.** `browser_harness/credential_files.py` is the
generic reader an edition's provider uses for its source file:
`read_source_file(path, max_bytes=1 MiB)` opens with `O_NOFOLLOW` and checks the
OPEN descriptor (`fstat`), so a swap between check and read changes nothing: a
regular file, not a symlink, owned by the gateway's uid, no group or other bits,
within the size cap (Windows, with no POSIX owner and mode bits, keeps the
regular-file, not-a-link and size checks). `source_fingerprint(path)` is
`inode:size:mtime_ns` from `lstat`, never the contents, and is what
`fingerprint()` should return.

**Values never leave.** `GET /api/browser/status` carries a `credentials` block:
`provider` (the provider's name, or `null`), `enabled`, `domains`, `state`
(`none|pending|disabled|applied|needs_refresh|skipped|error`), `reason`,
`applied_at`, `applied` (cookies set), `removed` (stale cookies deleted) and
`provider_status`. `provider`, `enabled`
and `domains` are read from the live config on every read, so a flipped switch
reads back flipped at once; the apply's outcome (`state`, `applied`) is kept only
while the browser it filled is still up and the settings are the ones it applied,
and otherwise `state` says what comes next (`pending`, `disabled` or `none`).
Every apply that set or deleted a cookie writes ONE SEL row (`browser_harness.credentials_injected`,
caller `gateway`): provider name, reason, cookie count, at most 20 printable
domains and, when it deleted any, `removed=<n>`. Nothing here returns, logs or audits a value; the value travels only in
the `Storage.setCookies` params the relay writes to the browser. No op returns a
cookie as such, and the snapshot walker never reads `document.cookie`; the agent's
own `js` and `cdp` can read cookies the way any script or DevTools client can (see
Security, "Agent runs its own script or CDP command"). There is no dashboard route that writes or reads cookies.

**No sandbox list changes.** The provider runs in the gateway, so it needs no
sandbox access, and an edition keeps its own source files hidden with its own
sandbox policy.

**Accepted residuals.** (i) The agent can browse as the signed-in user on those
sites, and a page's own script reads non-`httpOnly` cookies as it always would;
the value is not withheld as data from the agent's own `js` and `cdp`: where the
card or an exception to it lets the call run, a `js` call can read the cookies its
page's own script can and a `cdp` call can read every site's cookies, and
redaction masks credential-shaped text, not every secret (see Security, "Agent
runs its own script or CDP command"). (ii) Where Kiro's Chromium falls back to a
debugging port on Windows (see Security), a local process that finds it can read
the cookies the same way it could already drive the browser. (iii) One browser serves
every chat on the gateway, so the provider's cookies reach every agent browsing
here, members and restricted sessions included; the opt-in and its domain
allowlist bound that exposure. Turning the switch off stops further use from the
next page load; cookies already set stay until the browser closes or their
`expires` passes, and it does not
undo a page already read. (iv) A sign-in completion URL is opened in the tab, so
the tab's address, history, the live view and a later `tabs list` may show it
while the site keeps it; this is safe only because the provider contract requires
it to be single-use.

### The relay

- **One upstream connection, one secret.** The relay listens on `127.0.0.1:0`
  and every path it serves carries a per-start secret (`/<secret>/json/version`,
  `/devtools/browser/<secret>`); the bare Chrome-shaped paths and a wrong secret
  are 404 before anything is forwarded. The sandbox does not fence loopback, so
  a process the agent runs CAN find the port by probing; the secret is what it
  does not have -- only the daemon holds it. On Linux and macOS
  `daemon_launch.py` reads it from stdin and runs the daemon in the same
  process, so it is in no exec environment (`/proc/<pid>/environ`, `ps eww`).
  On Linux it first makes itself non-dumpable, so another process of the same
  user cannot read its memory through `/proc` either; macOS has no such step,
  so there the URL is out of the exec environment but not out of reach of a
  same-user debugger. On Windows it is in the daemon's environment. The helper worker never gets it. The
  upstream is a websocket (the user's Chrome; Kiro's Chromium on the Windows
  fallback port) or the debugging pipe (Kiro's Chromium).
- **Disjoint ids.** Every daemon request is renumbered and mapped back on reply,
  so several clients never collide; the relay's own requests use ids from
  1,000,000,000 up.
- **Private sessions.** The relay attaches its own flat sessions for screencast
  and input. Replies and events on those sessions stay in the relay and never
  reach the daemon's shared event buffer.
- **The gateway opens every agent tab.** A daemon client's `Target.createTarget` is
  answered with a CDP error (`relay.CREATE_REFUSED_TEXT`) and sent nowhere: the
  daemon opens tabs on the relay's one connection, where nothing says which chat a
  create is for. An agent tab is opened only by `CdpRelay.open_agent_tab(context)`
  (`windows.open_tab`: a blank tab with `newWindow` and `background`, in the
  chat's browser context, then `switch_tab` by the chat's own worker and a `goto`),
  which records it in the ledger and returns once the relay's own session holds it,
  so the sign-in guard's interception covers its first navigation. A raw `cdp`
  `Target.createTarget` is refused the same way.
- **Agent tabs stay live.** Every agent tab the relay opens gets focus emulation,
  so a tab behind another tab keeps painting and Harness's input calls on it do
  not hang. The user's own tabs are never attached. That one relay-owned session
  per agent tab (attached once, `_adopt_once`) also carries the `set_appearance`
  and `resize` overrides (`CdpRelay.emulate`, only `EMULATE_METHODS`, refused for
  a target outside the ledger).
- **Tab ledger.** Each agent tab is recorded as the relay opens it,
  whether or not the page then loads; `tabs` lists only those and session end
  closes only those. A chat whose session ends -- its tab closed, archived as
  idle, or its open conversation deleted -- closes the ledgered tabs it owned, in
  the background and after any op still in flight (`browser_ops.close_chat_tabs`);
  every other chat keeps its own. The same close drops the chat's hub session
  (`LiveHub.forget`), so no tab is sent its card again. A chat reopened on the
  same key before that close runs keeps the tabs and the session, and one reopened
  while it runs keeps its new session. Closing the
  tab of a chat linked to a channel session (`slack:<ts>`) closes none: that
  session keeps running and shares the tab's hub key.
- **Per-chat browser contexts** (`browser.isolation: per_session`, default
  `shared`; `browser_harness/session_contexts.py`). A chat's first op creates a
  browser context for its hub key with `Target.createBrowserContext` on the
  relay's own connection, seeds it (`HarnessSupervisor.seed_context`, Credentials
  above; bounded by `NAV_REFRESH_BUDGET_SECS` like a re-pull, past which the
  context is kept unseeded rather than fail every first op on a hung provider) and
  the bind calls `ensure()` BEFORE reading the
  relay, since a helper call restarts a dead daemon onto a fresh relay that has no
  context (the tab would open in the default context with
  isolation on), and records that relay on the session (`LiveHub.bind_context`,
  `bound_relay`) as the PIN every helper of the op passes to
  `HarnessSupervisor.call(relay=)` (`caller_checked_call`): a restart between any
  two steps, the bind's own included, refuses the op (`BrowserRestarted`, route
  code `browser_restarted`) rather than drive the new browser's default context.
  The post-op follow (`follow_current_tab`) is pinned too and checks the pin
  before its `current_tab`, so an op whose own steps read the restart as a failed
  step still answers `browser_restarted` instead of streaming the new browser's
  default-context tab on the chat's card; the chat's next op makes a new context;
  the chat's first tab and each `tabs new` open in its context
  (`browser_windows.window_call` turns the `new_tab` helper into
  `windows.open_tab` with `LiveHub.context_of`), and the ledger records each tab
  with the context it opened in (`CdpRelay.context_of`). A tab the daemon would
  open on its own is refused (above), so none lands in a context no chat asked for.
  A chat's tabs are the ledgered ones it owns IN THE CONTEXT ITS BIND PUT IT IN
  (`LiveHub.context_of`, recorded by `_bind_target`: its own under `per_session`,
  the default under `shared`; the setting is read once per op, at the bind, so a
  flip mid-op cannot show `tabs list` another mode): `tabs list` shows only those, `tabs switch` accepts only those, and
  `_bind_target` keeps only such a tab, so a flip of the setting either way opens
  a new tab rather than carry one over, and a chat that chose isolation never
  slides back into the shared cookie jar through a tab it held before (the other
  side's tabs stay owned and are closed at session end). Under isolation
  `_bind_target` never adopts its window's current tab. `KiroCrewConfig.load`
  answers a present but unparseable file with defaults (a missing file is a
  clean default, `shared`), so `per_session()` reads the load's
  `_base_unreadable` / `_overlay_unreadable` marks and answers such a read with
  the LAST VALUE READ CLEANLY (`session_contexts._last_clean`): `shared`, or
  nothing ever read, keeps browsing in the shared browser as before (the default
  path is not changed by a broken file); `per_session` refuses the op
  (`IsolationUnknown`, one warning, route code `isolation_unknown`) rather than
  slide the chat into the shared jar. The map lives on the relay (`ensure_session_context`,
  `dispose_session_context`, created with `disposeOnDetach`): Chrome disposes a
  context when the connection that made it closes, so a reconnected relay starts
  with none and each chat gets a fresh one. Session end closes the chat's
  ledgered tabs, then `Target.disposeBrowserContext`. A context is in memory
  only: its sign-ins end with the chat. Headful Chrome shows a context's tabs in
  a window of their own.
  The setting is read at each op; turning it off moves a chat to a tab in the
  default context on its next op, and its context tabs close when the chat ends.
- **Popups.** A page an agent tab opens itself (`window.open`, a `target=_blank`
  link, a "Sign in with ..." window) is created by the page, so no create reply
  names it. At start the relay sends its own `Target.setDiscoverTargets`, and any
  `page` target whose `openerId` is already ledgered joins the ledger with focus
  emulation and its opener's browser context (so under `per_session` a
  popup stays in the chat's context), the relay keeping the popup-to-opener link (`CdpRelay.opener_of`,
  bounded at 1,024 links, oldest dropped). A page the person's own tab opens has
  no ledgered opener and stays out. The discovery events
  (`targetCreated` / `targetInfoChanged` / `targetDestroyed`) reach a daemon
  client only after that client sends `Target.setDiscoverTargets` itself, so the
  daemon's event buffer is unchanged. The op route binds first (which records the
  context this op browses in) and then follows a new popup only if it sits in that
  context: after a flip of `browser.isolation`, a popup opened by the chat's tab
  from the other side is still claimed (session end closes it) but never switched
  to, streamed or described.
- Late `screencastFrameAck` errors after a stop are swallowed; close is clean.

### Chat windows

Each chat browses in a browser window of its own, and chats run at the same time
(`browser_harness/windows.py`, `dashboard/handlers/browser_windows.py`; the owner's
decision `docs/decisions/2026-12-13-each-chat-browses-in-its-own-window-at-the-same-time.md`).
A window is keyed by the chat's hub key: continuing the chat reuses it, a new chat
(a sub-agent's `subagent:<id>` and a cron job's `cron:<id>` included) gets a new one.

- **One owner and worker per window.** `windows.owner_for(key)` is the window's
  daemon owner (`kc-` plus 20 hex characters of the key's SHA-256, so the daemon's
  state file names no chat). `HarnessSupervisor.call(owner=)` runs the helper on
  that owner's own worker (`HarnessHandle.workers`, started with `BH_OWNER` set to
  it, each with its own lock), so a helper acts on that window's current tab and
  calls of different windows run at the same time. The daemon keeps one current tab
  per owner and refuses a switch, attach or close on a tab another owner holds
  (`tab-taken`). `browser_windows.window_call` is the call every op context uses
  (`build_context`, `follow_current_tab`, the media routes); `owner=""` is the
  gateway's own worker (status reads, `supervisor.test`).
- **One op at a time per window.** `windows.window_lock(key)` replaces the old
  gateway-wide op lock: an op, a media request and a window close of one chat run
  one at a time and in arrival order (FIFO); different chats never wait on each
  other. A native sub-agent of the harness that posts under its parent's key shares
  the parent's window and lock, so the two never act in it at once; a `spawn_run`
  sub-agent posts under its own key and browses in its own window. Each lock is a
  `retiring_lock.RetiringLock`: it counts the ops holding or awaiting it and leaves
  its dict when that count reaches zero, so a queued op and the next arrival share
  one lock and a key done browsing keeps nothing (stateless cron runs bring a fresh
  key each time). The media gates (`browser_media._MEDIA_GATES`) and the window
  workers' locks (`HarnessSupervisor._owner_locks`) are the same kind; a busy probe
  (`windows.busy`, `browser_media.gate_busy`) reads the dict and adds no entry. The
  media hold count lives on the window entry and goes when it closes.
- **Tabs open through the relay.** `windows.open_tab` (the `new_tab` helper,
  turned into it by `window_call`) asks `CdpRelay.open_agent_tab` for a blank tab
  in a new window and the chat's context, then the chat's worker takes it
  (`switch_tab`) and loads the URL (`goto`). The relay refuses every
  `Target.createTarget` a daemon client sends (The relay), so no tab lands in a
  context or window no chat asked for. Every agent tab opens in a window of its own:
  CDP cannot add a tab to a chosen window, and a tab in the last-focused window
  could land in another chat's or the person's.
- **The cap.** `browser.windows.max_open` (default 12) windows may be open at once: a far
  bound, since memory is what has to be held, and that is looked at by itself (below). On a
  measured Linux run 12 idle windows with an ordinary page each and their browser took 2.2 GB, and
  4 took 1.1 GB.
  `browser_windows.enter` admits the chat's window (`windows.admit`) and takes its
  lock, under one deadline from arrival, `LOCK_WAIT_S`. Past the cap it closes one
  window that nobody needs (`browser_windows.make_room`, below) and goes on at once;
  while none can go it looks again every `ROOM_LOOK_S` (2 s). Past the deadline the op answers
  `browser_busy` with `windows.full_text` (how many windows are in use or may hold something not
  sent, and what the person can do; no other chat is named, since the model of the chat that
  asked reads it) or
  `windows.BUSY_TEXT` (its own chat's earlier op still holds the window). A window
  counts from its first admitted op until it closes; one on a relay that is not the
  running browser's no longer counts, and one admitted before the browser was up is
  recorded on the browser its op ran on (`windows.touch`, or the next
  `windows.admit`); until then it keeps its slot, so chats that start before the
  browser is up all count under the cap. `enter` passes `windows.admit` a reader of
  the supervisor's relay (`current`), read again on every pass, so an op that waited
  across a browser restart judges the windows against the new browser and never
  drops the windows recorded on it. A window that closed while an op waited for its lock is admitted
  again before the op runs. `browser.run.max_ops` stays per chat.
- **Closing.** A window stays for as long as its chat (the owner's decision
  `docs/decisions/2026-12-31-a-chats-browser-window-stays-for-as-long-as-its-chat.md`). It closes when the chat
  ends (`close_chat_tabs`), and earlier only in three cases: another chat needs the place
  past the cap; memory is short; or the owner set `browser.windows.idle_minutes` and that
  time passed with no op (`windows.arm_idle`, re-armed after each op; `_close_idle` skips a
  window in use or held by the person and re-arms). The first two go through `make_room`, which
  closes one window, the longest unused first in each step:

  0. one whose tabs are all gone: the person closed it;
  1. one with no note: nothing went into it since its page came;
  2. only when each has a note: one whose pages show nothing now that was put in and not sent.

  In a browser on a screen (not `CdpRelay.headless`: the person's own Chrome, or Kiro's with a
  window) the person can be at the window itself, and no note tells of it. So there both steps take
  only a window that had no op for `ACTIVE_S` (15 minutes), and both look at its pages. A new tab
  that the person opened there is not the chat's and stays (`keep_others`). Where a chat browses in
  a browser context of its own, that context goes with the window, unless it holds such a tab or
  nobody can say (`_holds_other_tab`, one `Target.getTargets`). Neither step takes a window

  - that is in use (`_in_use`): an op holds or awaits it, the person holds it (however quiet their
    card: this look ends no takeover), an ask or a step's card waits (`LiveSession.cards`), its
    chat's turn goes on and it ran an op in the last `ACTIVE_S` (15 minutes; the same for a run's
    or an app's window, whose turn nobody ends), or it is watched, for up to `KEEP_S` (2 hours)
    after its last op or the last sign that its view is on a screen. An ask that ran out and can be
    opened again on the card counts for `KEEP_S` after the window's last op;
  - that is kept (`LiveHub.kept`): while its chat is owed a turn that goes on in it by itself, and
    for 15 minutes after that turn starts;
  - that the person used since its page came: they took it over, or answered an ask in it;
  - that plays media a person can hear;
  - that gives no answer to one of these reads.

  It is judged under its lock and the takeover fence, with every tab a close would take (a new
  popup keeps it) and with whether the place is still wanted, never past the waiting op's deadline.

  **The note** (`CdpRelay.note_input`, `noted`) is one for the window as a whole: there or not, and
  whether a person was it. Every op that can leave something in a page (`op_classes.puts_in`: all
  but those that only read, open a page, go back or hover) gives it, whatever came of the op, and so
  do an ask's fill and the end of a takeover. Each tab of the window gets it, a popup of one too, so
  nobody has to know which tab, popup or frame it was, or whether that frame is still there. A tab
  drops its own only when it goes to another page: its main frame comes to a new document at
  another address (`_observe_page`, from the `Page` events of the chat's worker). A page loaded
  again keeps the note, and one gone back or forward to gets one, since the browser puts back what
  was typed there. An op is noted after it ran, so a page that was on its way before it is not the
  next one.

  **The look at the pages** (`CdpRelay.holds_unsent`) sees text, a choice or a chosen file that is
  not what the page came with. It is one fixed read per document that writes nothing, on a session
  of the relay's own for each tab, in every document the browser's own tree has (`DOM.getDocument`
  with `pierce`): closed shadow roots too, and a frame of another site on its own session. What a
  page does not show is not seen, and the owner accepted that it can go with the window: text in a
  canvas, a choice the page keeps in its script alone, sound with no player element, a sign-in kept
  for the open window alone.

  Memory is short when the macOS kernel reports pressure of WARN or worse, or elsewhere when
  the resource posture is critical (`_memory_short`). The open windows that have no idle time of
  the owner's (one set later counts from the window's last op) ask every `MEMORY_LOOK_S` (60 s), and
  at most one window a minute closes for it, none used in the last `ACTIVE_S`. A new window asks
  too where `max_open` is 12, whoever wrote it: while memory is short, one from the fifth on
  (`SHORT_MAX_OPEN` is 4) comes only in the place of one that `make_room` closed for it, and else
  the answer says that memory is in the way. So a chat that ends makes room for another one only
  when fewer than 4 windows are left or memory comes free. A chat whose every window the person
  closed on their own screen (one that ran `tabs new` has more than one) gives its place to the
  next chat that asks, or its worker goes for the memory first. An op that waits asks on every
  look (`most` of `windows.admit`, every `ROOM_LOOK_S`), so memory that gets short meanwhile, or a
  browser that starts again, holds it to four too, and memory that comes back lets it in. The
  search for a window to close asks before each page. A
  successful media request from a player page counts as use (`windows.touch`); the
  app media watch's own reads do not, and the idle close asks first whether any tab the chat owns
  plays media a person can hear (`browser_windows._playing`, any chat, app or not:
  `CdpRelay.media_playing` evaluates one fixed read on the relay's own session of
  each tab, so the chat's current tab does not move; muted, volume 0, paused or
  ended media does not count). Playback holds the window for at most
  `MEDIA_HOLD_MAX` idle periods in a row, counted again from the next op, so a page
  that plays on with nobody there cannot keep a slot for good. `close_window`
  holds the takeover fence (`LiveHub.op_fence`) for the whole close, marking the
  session `window_gone` (`LiveHub.window_closing`, cleared by the next
  `bind_target`): a claim that waited on the fence is refused `turn_over` instead
  of acknowledging a tab that is gone, and the idle close re-checks the person's
  hold under the fence and keeps a held window. A quick ask still waiting for its
  answer also keeps the window (`_asking`). A close other than the chat's end keeps the
  chat's `browser.run` count; only the chat's end starts it again
  (`browser_ops._close_tabs_of` calls `LiveHub.reset_run`). An op cancelled while it
  waits to be admitted again lets its window lock go. A tab `tabs new` opens is the
  chat's (`LiveHub.bind_target`, through the `on_open` that `windows.open_tab` hands
  `CdpRelay.open_agent_tab`) the moment the browser names it, before its adoption
  and its load, so a step that fails or is cancelled there leaves a tab its window
  close still closes. The create and that naming run as one task the op's cancel
  does not stop (`_name_agent_tab` under `asyncio.shield`), and a create whose reply
  comes after its wait timed out is closed when the reply lands (`send(on_late=)`,
  `_close_late_tab`; the late handler is set before the wait, so a reply that lands
  as the wait times out reaches it), so no window the relay asked for is left
  without an owner; a reply set in the same loop turn the wait times out is handed
  to it too. The claim is `LiveHub.tab_claimer`: taken when the open begins, it
  refuses a tab when the chat's window closed after that (`window_closes` moved, or
  the session forgotten or replaced), and the relay then closes that tab. A close
  before the open began is the window the open replaces, so an idle-closed chat
  opens its next tab. The
  window of a sub-agent or cron run that has ended closes at the next `enter` of
  any chat (`browser_windows.reap_ended`), unless an op of it holds its lock, so a
  finished run never holds a slot until somebody needs it. A window an op holds or awaits is
  skipped, read again with no await just before each close, so the caller never waits
  on another chat's op. Once the reaper holds a window's
  lock it judges it again (`_still_ended`): a window no longer open, used since the
  reaper picked it (its op count `windows.uses` moved; a count, since two clock reads
  can be equal), or whose run is in flight again (the run registry and the cron
  markers read anew) is kept, so the next run of the same job that entered while the
  reaper waited keeps its pages and cookies. A close that fails there, or in
  the idle timer, is logged and its slot is still freed; the waiting chat's op runs. A run has ended when no run in
  flight browses on its window key: a sub-agent by the session it runs on
  (`SubagentManager.running`, `conversation_key` or `subagent:<id>`, so a
  continuation keeps the window of the run it continues), a cron run by its job
  (`cron_inflight.running_since_by_job`; `cron:<job>` and every `cron:<job>:...`
  session under it). A key the slot fold shortened cannot be matched to its run and
  is left to `make_room`, and with no sub-agent registry to read none is reaped.
  `browser_windows.close_window` stops its stream, closes its ledgered tabs and
  popups, disposes its `per_session` context, stops its worker
  (`HarnessSupervisor.release_owner`) and frees its slot. A browser restart stops
  every window worker with the handle.
- **What a chat sees.** A chat's `tabs` list, switch and close cover only its own
  tabs. A parent's `tabs list` also names its running sub-agents' tabs under
  `reporting` (`browser_windows.reporting_tabs`: read from `Target.getTargets` for
  tabs the ledger holds as theirs, each URL through the caller's gate), never
  switched to or closed. No chat ever sees or drives another chat's window, a
  cron job's included.
- **Takeover is per window.** A person's claim holds only that chat's ops (the
  hold, `HOLD_TIMEOUT_S`); other chats keep running in their own windows.
- **Login.** `browser.isolation: shared` (the default) keeps one profile and
  cookie jar for every window, so a site signed in once is signed in for every chat
  and cron; `per_session` gives each window its own context, also in parallel.

### The stream

`Page.startScreencast` on a relay-owned session: JPEG, quality 60, 1280 wide.
Chrome emits a frame only when the page changes, so a still page costs nothing.
The relay acks a frame to Chrome only after the card has acked that frame's
sequence number (bounded at 2 s, so a card that stopped acking slows the stream
instead of freezing it, and the bounded wait counts as a late frame), on a fixed
time grid (`due = max(_last_ack_due + period, now - period)`), so transit time counts
toward the interval. Measured in the RFC: 57.6 fps headed and 57.8 fps headless
at cap 60 on macOS (53.5 under ack-after-sleep; headed Chrome tops out near 95
fps on a 120 Hz display, headless Chromium's compositor is clocked at 60, and
lifting the cap reaches 81-84 fps at about 450% CPU, so the product does not).

Once a second the stream picks a frame rate and a picture, as two axes:

| Axis | Steps | Changing it |
|---|---|---|
| fps | 60, 45, 30, 20, 15, 10, 5 | pacing only, Chrome untouched |
| picture (quality / width) | 60 / 1280, 45 / 960, 40 / 800, 30 / 640 | restarts the screencast on the same session |

A slow link costs frame rate first. The fps drops at once when more than 20% of
frames arrive later than 1.5 periods or the link cannot carry it, as far as the
measured rate needs, and climbs after 2 calm seconds to the best step the link
covers with 30% headroom. The picture drops one step (or as far as the measured
frame time needs) only when, at 5 fps, one frame has taken over 0.5 s to reach
the card for 2 windows in a row; it climbs one step after 5 windows in a row in
which the sharper picture's frame would land in time with 30% to spare. Frames are
acked one at a time, so a high round trip alone only slows the frame rate: on
2 Mbit/s with a 150 ms round trip the stream runs at about 2.5 fps and keeps the
1280-wide picture. The link is read from the faster frames of a window (its upper
quarter of per-frame rates): a busy card delays some acks, a slow link delays all,
and while that link carries 30 fps late acks never take the rate below 30 fps. A
window with no frame (a still page, the agent thinking) counts as calm against the
link last measured, so a rate stepped down climbs back while nothing moves; the
first frame after 0.3 s of stillness, and any input, puts the stream on its fastest
step at once. The hub's `rung` is `picture * 7 + fps step`.

**Link memory.** A stream starts where the last stream of the same card on the
same relay stood when it ticked or stopped, within 10 minutes, so a new turn or a
tab switch does not re-learn a slow link from the top. The memory is weakly keyed
on the relay, so a closed browser forgets it.

**Settle frame.** When no frame has come for 400 ms (and none since the last
settle), the screencast restarts once at JPEG quality 85 and 1280 wide; Chrome
answers a `startScreencast` with one frame of the current page, which is masked
and sent like any frame and is not ladder evidence. A frame within 250 ms of that
one still belongs to it; the next one after is a page change and restarts the
cast at the ladder's picture. At most one settle per 2 s (a blinking text cursor
changes the page every half second), none while the person holds the
browser, none with a fixed `medium` or `low` quality. `Page.captureScreenshot`
was measured and rejected for this: on Chromium it makes the running screencast
emit two more frames at the ladder's picture, which would cover the sharp still.

An off-screen or collapsed card stops the screencast (the card reports
visibility), unless the turn replay records: then the cast keeps running for
the recorder only (see Turn replay). Input sent with no frame for 3 s restarts it. While the person holds
the browser the frame rate may reach 60 fps (a slow link still steps it down); the picture stays. `browser.live.*` holds the knobs: `enabled`, `quality`
(`auto|high|medium|low`), `max_fps` (15|30|60), `mask_passwords`; `max_fps` caps the
fps axis and a fixed `quality` caps the picture axis. They are read per stream start from the
live config snapshot, so a Settings change applies to the next turn, never to a
cast under the person's hands. With `mask_passwords` (default on) the page is
asked, at most every 250 ms, for the boxes of visible `input[type=password]`
(a read-only `querySelectorAll` + `getBoundingClientRect` on the relay's own
session, walking open shadow roots to the same depth the snapshot walker does),
scaled from CSS to frame pixels; a failed query keeps the last boxes rather than
unmasking. While the person's input is under 1 s old the card's frame goes with the
boxes the last query read and the next query runs beside it, so a frame never waits
for the page; a secret field that appears mid-gesture can show unmasked in the card
until that query answers (the recorder never takes such a frame, see Turn replay). A
query run that way voids the recorder's proof that the fields stood still, so the
first held frame after a drive needs two fresh matching queries. The query runs in an isolated world made on the frame it reads
(`screencast.MASK_WORLD`), so a page script cannot replace those functions to
report no secret field; no world means a failed query. The world is made when
the stream starts; a query that has to make it again (a navigation destroyed it,
as a submitted one-time code does between the capture and the query) read a
document the frame may not show, so the recorder never keeps that frame. A
recorded frame also needs its query and the one before it to find the same
boxes (`_mask_prev`; a recording stream runs one query when it starts): a page
that drops a filled one-time-code field in the same document, after the capture
and before the query, shows the field in neither, so that frame is not kept. A query that
could not place all of it counts as none for the next frame. The opaque
boxes of cross-origin frames are part of what must agree, so a frame that held a code
form and was removed in that window is not kept either. The boxes are kept in CSS pixels and scaled per frame, so a frame at
another width (a picture change, the settle frame) is masked at its own scale.
Every clock read and sleep is injected, so the ladder and the settle frame are
tested on a fake clock.

**Wire.** Owner websockets only. State changes are the JSON event
`browser_live` (`session_key`, `turn_id`, `state`, `url`, `title`, `browser`,
`headless`, `step`, `steps`, `rung`, `fps`, `turn_over`, `tab`, `loop`,
`handback_options`, `ask`, `aim` once something aimed, and
`started_at_ms`/`ended_at_ms`, the turn's wall-clock start and end in epoch ms, 0
while not yet). `title` is the page's own title; a page without one, which Chrome
titles with its address and so with a GET form's fields, is titled with its
address as `clean_url` keeps it, `http://` left out (`recording.shown_title`),
whatever the credential redaction setting and `mask_passwords` say. A newly
connected owner socket is sent each open chat's last published event
(`LiveHub.snapshot_events`, from `dashboard/ws.py`), so a reloaded tab shows the
card, a waiting quick ask included, without waiting for a change. The card takes
its turn times from those two fields on first sight, so a restored card still
binds to its own turn's tool rows (the bind window compares the row's timestamp
with them), however long ago the turn ran. A running card whose record already finished takes it only when its anchor row sits inside that window; otherwise
it stays unbound until its own turn's record arrives. With the gateway's start the window
opens only 10 s before it (`BIND_LEAD_MS`): the row is the call that opened the
turn, so an earlier turn's row, mounted first after a reload, cannot claim it. It closes
at the gateway's end: a call after that belongs to a later turn. On a side where the
gateway sent no time there is a slack of two minutes (`BIND_SLACK_MS`): both sides for an
older gateway, the end for a turn that ended while the person holds the browser. Frames are BINARY messages in the
shared live-frame shape (`live_frames.py`, read by `website/src/live/liveFrame.ts`): a
4-byte big-endian header length, a UTF-8 JSON header
(`{"type":"browser_frame","session_key","stream","seq","w","h","mask":[[x,y,w,h],...]}`),
then the JPEG bytes. `stream` names the screencast the frame came from and `seq`
restarts at 1 with every stream (a new turn, a tab switch, a gateway restart),
so the card scopes its once-per-frame ack to `(stream, seq)` and a new stream is
never held behind an old stream's high-water mark; the ack body names the stream
too, and the hub ignores an ack for a stream that is no longer the session's. `mask` holds the boxes of
focused or visible password fields, asked of the page before the frame is sent,
clipped to the frame (a full-width field must not produce a box the card's
decoder would refuse) and painted over by the card.
The gateway's event carries no `detail` (`live_hub.live_event` never sets it); the card renders one verbatim when an event has it. At the hub's
JSON publish boundary every textual value, including nested quick-ask labels,
summary and reason, passes the platform-aware credential and exfiltration-URL
redactor. A redactor failure drops the event rather than sending raw text. This
changes neither browser state nor pixel frames.

**The hub and the turn.** `live_hub.LiveHub` holds one `LiveSession` per slot
key: turn id, steps, state (`waiting_allow | live | in_control | done |
login_needed | error`), input lock and stream. The glue is in the op route
(`dashboard/handlers/browser_ops.py`), the one place that knows both the session
and the browser: the FIRST `browser` op of a turn opens the hub's turn with a
fresh `turn_id` (stable until the chat runner closes it from `_end_turn_tail`,
`chat_turn/queue_cycle.py`, when the agent's turn ends -- except while the person
holds the browser: an agent that cannot wait for the hand-back ends its turn
mid-takeover, and folding the card then would stop the stream under their hands,
so the card stays theirs and the hand-back itself folds it), every op is a step, and
after each op the card follows the daemon's current tab -- one cheap
`current_tab` helper call; a new target (first op, `tabs new`, `tabs switch`)
starts or restarts the screencast on it, the same target only refreshes the
address pill. One daemon serves every chat, at the same time: each chat browses
in a window of its own (Chat windows, below), every op runs under that window's
lock and is preceded by a tab bind: the session keeps the agent tab it was bound
to while the browser still has it (`switch_tab` back to it if its window moved),
adopts its window's current tab when that is an agent tab no other session owns,
and otherwise opens a tab of its own in a new window. A fresh window has no
current tab (the relay refuses the blank tab the daemon would open for a new
owner), so a new chat never lands on another chat's tab or the person's; a window
whose current tab was closed (one the person closed) counts as having none. The ledger alone
does not prove the browser still has the bound tab: when the `switch_tab` back
to it fails, the bind asks the browser (`Target.getTargets` through the relay,
`browser_ops._browser_has_target`), and a tab the browser no longer lists -- a
close whose `targetDestroyed` never reached the relay -- leaves the ledger
(`CdpRelay.forget_target`) and the bind takes the opener / adopt / new-tab path,
so one missed event does not fail every op of the chat until a restart rebuilds
the ledger; a switch that fails while the browser still lists the tab, or when
the browser cannot be asked, fails the op and keeps the binding. Chat B therefore
never clicks on chat A's page, `tabs` lists and switches only the caller's own
tabs, and a takeover in chat A fences A's tab while B keeps browsing. A popup
belongs to the chat that owns its nearest owned ancestor by opener links, which
outlive a closed popup, and the walk stops at another chat's tab
(`browser_ops.claim_popups`): before the
bind and again after the op, a popup that chat has not claimed yet becomes its
current tab (`follow_popup`, `switch_tab` with `activate=False`), and the op's
answer carries `popup: {target_id, url, title, hint}`, with `url` and `title`
left out when the navigate gate refuses the address, and capped at 2048 and 300
characters by the popup answer's own caps when it admits them. After a `click` or
`press_key` (`POPUP_LATE_OPS`), a popup the first look after the op missed (a
`window.open` after a fetch) gets `POPUP_LATE_READS` (3) more looks,
`POPUP_LATE_POLL_S` (0.15 s) apart, stopping when one is found or the person
holds the tab (asked again after each wait, and before the card follows the tab); a click that opens nothing therefore answers up to about 0.45 s
later, still under the op's locks. A tab whose url is still `""` (a popup before its first document
commits) is left to load: neither the op's own gate (`_refuse_current_url`) nor
the card's follow (`follow_current_tab`) sends it to `about:blank`. The card does
not stream it either: the follow stops the session's stream, so no frame of the
page it lands on is published or recorded before a later follow judges that
committed URL. Only the exact string passes: an answer with no url, or a url that is not a string, is
still judged and refused. When the bound tab is gone
and it was a popup, the bind walks the opener links back to the nearest tab the
chat still has instead of opening a blank one, so a sign-in window that closes
itself returns the agent to the page that opened it. When the op's own action
closes the popup (a "Log in" button that calls `window.close()`), the daemon loses
its session mid-op; if the bound tab was a popup and leaves the ledger within
`POPUP_CLOSE_GRACE_S` (1 s), the route returns the session to the opener and the
op answers `ok` with `popup_closed: {target_id, returned_to, hint}` instead of
`browser_error`. A bind whose bound popup closed under it binds again onto the
opener. Every popup move of the chat's tab (following a popup, or going back to
a closed popup's opener) is kept on the live session until an answer reports it
(`LiveHub.note_tab_moved`); the route adds it to the next answer it returns, as
`popup` or `popup_closed` with a hint, whether that answer succeeded, refused or
failed (the browser tool prints it after the error text too), and a HOLD, an
interrupted op, a quick ask's answer or a governance deny leaves it pending,
because their text cannot carry it. While it is pending, an
op that acts on an element or point of the page (`click`, `drag`, `scroll`,
`type`, `paste`, `press_key`, `hover`, `select_option`, `dialog`, `reflex`) is refused
with `popup_opened` or `popup_closed` and `ok: false`, because a ref or coordinate
belongs to the page it came from; every other op still runs on the new tab. A failure caused by the op's own action
closing its popup is answered `ok` with `popup_closed`. If following the opener then hits the navigate gate (the popup sent the opener to a refused address as it closed), the answer is that refusal, audited `denied`. Any other failure stays an error. `tabs list` claims first,
and a chat's end claims before it closes its tabs, so its popups close with it.
With `browser.live.enabled` off
the hub publishes no event at all, so no card is mounted; the ops still run. While the owner's Chrome shows its Allow sheet the op route tells
the hub `waiting_allow`, bounded at 60 s per op (the Allow sheet itself outlasts
the op). The session key the shim resolves (`dashboard:<slot>` or the bare slot)
and the key the card posts (`activeSlot`) meet through
`state_parts.slot_directory._normalize_slot_key`.

### Takeover

Clicking the frame posts `POST /api/browser/input/claim`. Every live-view and
input route (`/api/browser/live/visibility`, `/api/browser/live/ack`,
`/api/browser/input/claim`, `/api/browser/input/release`,
`/api/browser/input/event`, `/api/browser/input/selection`,
`/api/browser/live/open-in-browser`,
`/api/browser/live/reopen`, `/api/browser/live/close`) accepts the
dashboard owner's cookie or token and refuses the internal secret with 403, so
an agent cannot claim input for itself, and validates that the caller owns the
session. While claimed, mouse, wheel and key events from the card go to
`Input.dispatchMouseEvent` / `Input.dispatchKeyEvent` on the relay's input
session; keystrokes are never logged and never enter the transcript. The event
body is `{type: mouse|wheel|key, action: down|up|move, x, y, w, button, clicks, dx,
dy, key, code, text, modifiers}` in frame pixels (`action` is what lets the card
drag and hold keys; without it a mouse event with a `button` is a click and one
without is a move; a move carries `clicks: 0` and the held button, so a drag
stays a drag), every field bounded before it is sent (`InputEventError`
`invalid_input_event` otherwise). CDP takes viewport CSS pixels and the JPEG is
narrower than the viewport whenever the picture is below the top one, so
positions and wheel deltas are divided by `frame width / deviceWidth` at the one
place the event becomes CDP. The frame width is the card's: a pointer or wheel
event carries `w`, the width of the frame the card drew and mapped against
(`takeover.frame_scale`). Consecutive frames differ in width (a lower rung, then
the sharp settle still, and frames the card never drew at all), so the stream's
own latest `frame width / deviceWidth` can belong to another frame: over a slow
link that put a click on a 1280-wide frame at twice its place, off the field or
off the page, while every request answered 200. The stream's latest ratio is
only the fallback for an event without `w`. A hand back the gateway
refuses puts the card back in control with the gateway's text in an inline
`ErrorNotice`; the lock is still held, and Hand back is the retry. A take over the
gateway refuses leaves the card live with the same notice, and Take over is the
retry. The claim and the op route share one per-session fence
(`LiveHub.op_fence`): the route holds it from the tab bind to the op's end, the
claim takes the lock first (so no new op starts), cancels the op in flight and is
confirmed only once the route has left the fence, so a takeover never lands
inside an op; `in_control` is published only if the lock is still held after the
claim's own awaits (an Esc in between has already said `live`). Only a lock
release leaves `in_control`: a supervisor state reported while the person holds
the browser (`waiting_allow`, `error`), and a non-`live` state the claim took over,
is queued on the session and published by the hand-back instead of `live`; the
turn's fold, a new turn and a started stream drop it. A claim on a
finished card (`done`, `error`) is refused (409 `turn_over`). **An agent op is
not lost while the person is in control: it waits for the hand-back and then
runs**, which is how the agent resumes by itself after a sign-in. The wait lives in
the TOOL, not in one HTTP call: the op route answers at once with
`user_in_control` and `hold: true`, and the `browser` tool parks itself as a
`DeferredTool` (the shim runs one worker thread, and the call has its own silence
timer on the ACP side, `acp-client.md` "Per-call silence timer") that every `HANDBACK_POLL_S` (5 s) posts
`/api/browser/handback` -- a short long-poll of at most `HANDBACK_WAIT_S` (3 s) on
`LiveHub.wait_for_release`, the awaitable the release sets -- and every 30 s pings
the session keepalive with the call's heartbeat (`tool_call_id`, phase
`waiting_for_handback`), beside the MCP progress note the stdio loop sends. On `released` the op is posted again and runs. Bounded by
`HOLD_TIMEOUT_S` (10 minutes) from each park, owned by the gateway's hub
(`LiveSession.parked_until`, one per session, so every call parked there hears
the end; a re-posted op held again starts a new hold on both sides): a poll after it
answers `hold_over: true`, and the shim's own deadline is `HOLD_GRACE_S` later,
only for a gateway that stopped answering. Either way the agent is told
`user_in_control` ("held for 10 minutes; tell them you are waiting and end your
turn"), and **its chat goes on by itself later** (`dashboard/browser_continue.py`): the poll
that answers `hold_over` owes the chat one turn (`continues: true`, which the tool's text
repeats). Once the person handed the browser back and the chat is idle
(`gateway_wake.start_when_idle`, the wait every
gateway turn of a chat shares), the gateway starts one hidden turn of its own (`dispatch_hidden_turn`, no user authority, the chat's own approval mode)
that says the step did not run. Only a hand-back does that. A card with no sign for
`TAKEOVER_IDLE_S` does not, as they may be at work in the real window (**Open in Chrome**), which
gives the card none: this wait reads `LiveHub.handed_back`, which ends no quiet takeover, so the
hand-back is still there when they come back. A takeover that ends another way (the idle bound
that another look runs into, "Close live view") drops the turn. Nothing starts when the person's
own message comes first, one they steered into the running turn included, and one in the Slack,
Discord or other conversation the chat runs on or was resumed in, as its turn starts
(`browser_continue.channel_message`, which the start-up registers with
`turn_ceiling.set_person_message_sink` and `turn_ceiling.gate` calls: every channel's received
message passes it last, with fair admission on or off; not a message that was refused, nor text a
person did not write: a nudge, a monitor's wake, a trusted Slack bot. One steered straight into
a turn the channel itself runs passes no gate and calls nothing off), after a Stop in the chat or
its linked channel since the step began (`gateway_wake.stopped_since`; one that comes as the turn
has just ended drops it in `stop_slot_turn`), while a usage limit holds, in a closed chat, or
once the agent took another browser step, which waits for them itself. Words they
gave at the hand-back (`LiveSession.chat_words`, counted from the hold's start) are such a
message: the page sends it, and it calls the turn off as the chat takes it in. Where it does not
come within a minute (`_WORDS_SECONDS`, the send failed), the turn starts and tells the agent to
ask for the words that did not arrive. A hold starts one turn at most
(`LiveSession.hold_settled`). A person who takes the browser again before the chat is idle is
waited for again. A reset of the conversation drops it, and the ask it could open again, in every
tab that shares the conversation. It is in memory (`LiveSession.owed`), so a restart starts
nothing.

**It never has more rights than the turn it goes on with.** The turn that follows takes the chat's
approval mode, so one is owed only where the running turn takes that mode too:
`grant_answers.takes_answers`, the rule the approval cards use. It is read as a step arrives
(`browser_continue.began`, on `LiveSession.goes_on`), as the hold or the ask runs out, and at the
turn's end (`browser_continue.turn_ends`), since another's text can come into a turn: one that was
narrowed by its end leaves no turn owed and no ask to open again. Everyone whose words the turn
ran must still be admitted right before the turn that follows starts, and that turn rests on them
(`dispatch_hidden_turn`'s `rests_on`): a revoke while it runs, or while a workflow it started
runs, reaches the next call. So none for a Dashboard card's turn, an app's, a
channel's, another person's, one read back from the disk after a restart, or a background job's
wake that takes no grant, also one whose turn has not marked the chat yet
(`background_tasks.takes_no_grant_now`). A session with no chat of its own (a sub-agent, a
scheduled run), and a step whose turn is not known, are owed none. The same answer decides whether
an ask that ran out is offered again: `LiveSession.offer_again` alone sets `ask_lapsed`, and the
card, the agent's answer and the press all read that.

A hand-back that finds an op parked (`LiveSession.parked`) inside the hold,
sending no words to chat, resumes every call parked there, one polling after the
end too (`LiveSession.hold_handed_back`, kept until the next claim or turn, or a
hand-back whose words go to chat). An op the claim cut short mid-flight
answers `interrupted` with `hold`:
the tool waits for the hand-back and then tells the agent to snapshot first; the op
is never re-run blind. A cancelled tool call stops stepping. The turn's thinking
line reads "Waiting for you to hand the browser back". Esc or "Hand back"
releases; the turn's end releases too unless the person holds the browser then
(the card stays theirs and the hand-back folds it). The claim is plain HTTP, so a
card closed mid-takeover sends no release: a claim that outlived the turn it was
taken in (held past the turn's end, or taken on a reopened view) is handed back,
and the card folded, once the card has shown no sign of being open (a claim, an
input event, a frame ack, scrolling into view) for `TAKEOVER_IDLE_S` (5 minutes).
While it holds the browser on screen the card re-posts its visibility every
`TAKEOVER_HEARTBEAT_MS` (60 s, `useBrowserLive.ts`), since a static page sends no
frames to ack.
It is checked wherever the agent side asks who holds the browser
(`in_control`, the hand-back poll, a new turn's first op), so the next op frees
the chat. A claim inside its own running turn is bounded by the hold instead. A
held claim never sits on a window lock, so other chats keep browsing in their
own windows; only the claimed chat's ops wait (the hold). One waiting behind its
own chat's earlier op, or for a free window under the cap, answers
`browser_busy` after `LOCK_WAIT_S`. Keystrokes typed into the
frame stop at the canvas (`stopPropagation`): the dashboard's window-level
shortcuts (Alt+digit switches session) never fire mid-takeover. A pointer
release outside the drawn frame is clamped to its edge, never dropped, so the
page's button is released where the drag ended. "Open in Chrome"
(`Target.activateTarget`, plus `Page.bringToFront` while a stream session is
attached) focuses the real tab for what the frame cannot carry (a password
manager's autofill popup, a file picker), and still works from the finished
card: the tab outlives the screencast. That window comes to the front on the
gateway host, so the card offers "Open in Chrome" only when the dashboard is
served from a loopback origin (`gatewayScreenIsHere` in
`BrowserLiveCardViews.tsx`, over `isLoopbackHost(window.location.hostname)`):
a phone or another computer reading the dashboard by its tailnet or LAN name
gets no such control in any face, nor the big view's Open real window. The
origin stands in for the machine, in both directions: a tunnel (the desktop
shell's remote gateways, `ssh -L`) reads as loopback and keeps it, and a person
at the gateway host who reads the dashboard by a non-loopback name (a reverse
proxy, the tailnet name) loses it. The nine routes refuse the
internal secret (403 `internal_secret_required`), require the dashboard owner
(403 `owner_only`) and accept only a `session_key` naming a slot this dashboard
owns (404 `unknown_session`). For a slot an app owns while that app is turned off,
every route that starts or keeps a view (visibility, ack, take over, input, reopen,
open in browser) answers 403 `app_disabled` and first ends what still runs: the
takeover is handed back and the stream is told no one watches. Hand back and close
always work, and a person's own chat has no app. Only an app's slot reads that
app's record, on a worker thread, on every such call; a person's own chat answers
them, the per-frame ack included, without that hop. Turning an app off from the
gateway ends its slots' views at once and broadcasts `app_state`
(`{"app", "enabled": false, "seq", "boot"}`; turning it on sends `true`), both while
it still holds the app's lifecycle lock, so one app's frames go out in the order the
changes committed and an enable from another tab cannot be overtaken by a late "off".
`seq` grows strictly within one process (the monotonic clock, bumped by one when two
frames read the same tick) and `boot` a random id drawn once per gateway
process (a pid can repeat after a restart, and the clock can restart lower): a tab
keeps the newest frame per app, drops an older `seq` from the same `boot`, and takes
any `seq` from a new `boot`. Every dashboard re-reads
the app list on it, and `useWebSocket` relays it as `mc:app-state`, which a mounted
`BrowserView` follows directly (`app-sdk/appState.ts`), because an app page reads its
app once.

**The person's clipboard.** The page's browser has a clipboard of its own, so a
forwarded Ctrl+V pastes nothing of theirs. The text itself crosses
(`browser_harness/page_edit.py`), and the clipboard of the browser's computer, which other
chats and the person at that computer share, is never read or written for it:

* **Paste.** The card leaves the person's paste keys (Cmd+V on a Mac, Ctrl+V or Shift+Insert
  elsewhere) to their own browser, which raises a `paste` event on the card's hidden field: no
  permission is asked and a plain-HTTP dashboard works. The text goes as ONE event, `{type:
  paste, text}`, at most `MAX_PASTE_CHARS` (100,000; more is 400 `paste_too_long`, said on the
  card, never cut). The page gets a `paste` event on what holds focus (a code split over six
  boxes, an editor), and when it does not cancel it, the text goes into that same field, line
  breaks inside, so a paste never presses Enter. Both are one script in a world of ours, so
  neither the page nor a second view can move the focus in between; a listener that moved it
  gets nothing more. Focus in a frame of another origin is followed into that frame, in the
  tab's process or its own. A page or frame that cannot be asked, because it is being replaced, gets
  nothing: the text was for the page the person saw. Then, and when the field refuses it, the
  answer is `sent: 0` and the card says the page did not take the text. A one-line box whose page
  cancels the event refused it when nothing shows for it within about 0.3 s: no value, no focus and
  no part of the surrounding control changed. A paste during IME composition follows the committed word.
* **Copy and cut.** Ctrl/Cmd+C and X (Ctrl+Insert and Shift+Delete too, off a Mac) post `/api/browser/input/selection`, whose `{text, id}` is what
  is selected where focus is (at most `MAX_COPY_CHARS`, 1,000,000; more answers `""` with the id `too_long`, said on
  the card) and, with `cut: true`, a name for it that the page keeps for a minute, and the card writes it to the person's clipboard. All of it is one job
  on the card's input chain, so input after a cut waits for it (at most `COPY_WAIT_MS`, 3 s, the read and the write
  together), and a paste right after it pastes what was cut, or nothing when that failed. With
  a selection the page never has the key, since its browser would fill the clipboard of its own
  computer; once the text is copied, a cut sends `{type: cut, id}`, a `cut` event and then
  the deletion, only while the same text in the same place is selected, and takes nothing away
  when the copy failed. Clipboard permission granted after 3 s still permits deletion until the id
  expires; after that the text is copied but stays on the page. Older cards omit `cut` even when
  cutting, so their reads also get the bounded, one-minute id. A failed copy
  sends no key either. With nothing selected Ctrl+C is the page's (a web terminal), a cut does
  nothing, and the clipboard stays as it was. A field the live card masks (`boxes`)
  always answers `""` with the id `masked`, and the page does not get the key. One that only the
  replay masks, by its name (`named`), is in plain sight on the card and can be copied, as a new
  token must be; a selection that cannot be
  read is refused (409 `selection_unreadable`), never answered as empty. The text is neither
  logged nor recorded, and the route is the owner's while they hold the browser (409
  `not_in_control`).
* **Right click and long press** open Paste, Copy and Select all over the frame
  (`BrowserLiveEditMenu.tsx`), above the point where there is room, so a menu of the page's own stays
  in sight, and never under the chat's title row. Both (`LONG_PRESS_MS` for the press) send `{type: focus,
  x, y, w}`: the field there, in whichever frame, takes focus and nothing is clicked, so no link is
  followed. The press names the field (`id`), and a Paste from the menu carries the name, so the text goes
  to that field or nowhere. When no field took it (`sent: 0`), or its frame is drawn scaled, the menu has no Paste: the text would land in
  whatever had focus before. Where the clipboard cannot be read, Paste becomes a small box to paste
  into by hand.
* **Shortcut keys.** A chord on the person's own shortcut key carries `primary: true`, and
  `takeover.cdp_calls` sends it on the shortcut key of the computer the browser runs on: Cmd+A on a
  Mac selects all in a browser on Linux. On a Mac the key carries its editing command too, except
  copy and cut, and a PC's Ctrl becomes Cmd for editing shortcuts only (`_MAC_KEYS`): Ctrl+C in
  a web terminal stays Ctrl+C.

In a `human_check` takeover only the widget's box takes input, so none of this is offered, a
paste is dropped and the selection reads `""`.

**The hand-back note.** While the person holds the browser, the card, the side
panel's big view and the phone sheet show a hand-back bar
(`pages/chat/BrowserLiveHandback.tsx`) under the picture: two to four choices
and a one-line note. The choices are the ones the agent's parked op offered
(the tool's optional `handback_options`, at most four strings of at most 40
characters, sent on every `/api/browser/handback` poll and published as the
event's `handback_options`, cleared by the hand-back and a new turn), else the
card's own Done, Didn't work, Wrong site, Stop (`pages.chat.browserLiveHandback.*`).
A choice is a single-choice toggle; Enter in the note (or its send button) hands
back with the choice and the note; Esc in the note, Esc on the picture and the
header's Hand back hand back with nothing said. The bar keeps its current choice
and note in the store per slot and turn (`rememberHandBack`), so Expand (card to
big view) and Bring back (big view to card), which each mount a fresh bar, show
them again, as does a hand-back that failed to send; leaving control by any
route (a hand-back from here or another device, the gateway reading the person
as gone, the turn ending) clears them, so the next takeover starts empty, and a
kept choice the agent no longer offers is dropped. The bar is outside the canvas,
which forwards only keys that reach its own element, and the note field stops
propagation, so nothing typed there reaches the page. `POST
/api/browser/input/release` takes `{session_key, note?, choice?}`: the note is the
person's own words, at most `HANDBACK_NOTE_MAX` (500) characters, the choice at
most `HANDBACK_CHOICE_MAX` (40); anything longer or not a string is 400
`invalid_note` / `invalid_choice` and nothing is handed back; control characters
are dropped. The answer's `delivered` says where it went:

* `agent`: an agent op of this turn is parked on this takeover: the op route
  answered it `hold` (`LiveHub.park`, `LiveSession.parked`), so the tool polls
  `/api/browser/handback` until the hand-back. The flag is cleared by the
  hand-back, the turn's start and its end, and it lapses when the hub's hold
  ends: a hand-back after that goes to chat, never to the turn's next op, and
  the op's poll answers `hold_over` so the op is not run behind words the agent
  never sees (`LiveHub.hold_over`). A claim before the poll saw a hand-back parks
  the op again on the same end, so that earlier hand-back resumes nothing; a note
  it carried rides on the `hold_over` answer instead. The hub keeps `{choice, note}` on the
  session (`LiveHub.take_handback` takes it once; a second note while one is
  untaken goes to chat); the poll answers `released` with `handed_back`, and the
  tool appends one line to the op's result (or to the `interrupted` text):
  `handed_back: {"choice", "note"}`, marked as the user's own words, not page
  content. Should a poll that was still inside its hold go away without taking
  it, the turn's next op answer carries it.
* `chat`: no op is parked -- the turn is between ops (it may end without
  another), a view was reopened after its turn, or the turn ended under the
  takeover. The live-view store (`browserLiveStore.release`) sends `choice: note`
  as the person's next message to that slot, text alone, on every surface that
  shows the view (the chat card, a crewmate pane, an app's `BrowserView`), so it
  goes out once (queued behind a running turn). Unless the gateway confirms the
  send, the note is kept in the slot's composer draft and the view says so. So a note is never held for an op that may not come.

The note never carries page content, is never logged on the input path, and is
recorded on the turn replay as the person's event (`actor: user`, label
`You handed back: <choice> - <note>`), cleaned like every label.

**A hand-back ends a waiting quick ask.** When the person folds an ask's sheet,
takes over with the card's own Take over and hands back, the release route settles
the ask `passed` before it opens the lock (`browser_ask.handed_back`), so the sheet
does not return and the agent looks at the page. Past the ask's deadline it settles
`timed_out` instead. A `confirm` ask stays open: only
the person's Confirm presses its button. A takeover started from the ask itself is
settled by the ask's poll (`browser_ask._tick`).

**An ask ends with the page it was about.** The gateway looks at a waiting ask's page every
`WATCH_S` (0.5 s, `browser_ask._watch`; the agent's own poll is seconds apart), and ends the ask
once enough looks in a row agree (`quick_ask_watch.ended`: two, or four when the page shows no
field at all, whose next step may still be drawn by script), so a sheet does not go on asking after a passkey, an
approval on a phone, or a sign-in typed in the page. A sign-in walk stays while a field it was made
for is drawn (`QuickAsk.seen`) and still serves the sign-in. If that field itself gains the
`new-password` autocomplete token after the ask was made, the watch scans the page again. It ends `passed` when no frame shows a
sign-in field (one that is covered, scrolled off or disabled still counts; a page that never showed
one must have gone on to another address first), and `origin_changed` when another site asks, in the tab or in a
frame. An email or phone box counts only with words of a sign-in on it, its form or the address, so a
profile page ends the ask. A one-time code box does not count:
the sheet has no place for a code, and `passed` sends the agent to look at the page. Nor does a read-only or disabled name
beside an editable code box, the old password in a form for a new one, or a field in a frame that
is hidden itself or by any frame around it. Where a page can be read both ways the sheet stays, as it did
before there was a watch, since the person can close it and a sheet that ends early cannot be answered: a
new password shown beside the field the ask was made for ends nothing, and a name to type counts also in a
form with a new password (a sign-up, or a sign-in whose password is marked new against autofill). An ask bound to fields
ends `origin_changed` when its document, its frame or a field is gone. A page whose scripts have not
run yet, or one that cannot be read, ends nothing (a picture still loading does not count), and
an answer under way settles the ask itself. A sign-in on its way (the walk can take many seconds)
shows one line, "Signing in…", in place of the sheet; a refusal brings the sheet back.

**An ask waits ten minutes and can be opened again.** Every kind has `ASK_TIMEOUT_S`, and a
takeover starts that time again, by the ask's own button or the card's bar
(`browser_ask.taken_over`; not a `confirm`'s, which waits for a press). The bound itself stays: a step that waits holds the
agent's turn. One that ran out stays on the card, also after its
turn (`LiveSession.ask_lapsed`, the event's `ask_lapsed` `{id, kind}`, sent only while there is
one, so an older page sees the event it always had; `kind` is an op for a `js`, `cdp`,
`http_get` or `upload` card). The card offers one button (`QuickAskLapsedRow.tsx`), which answers
`/api/browser/ask/answer` with the action `reopen`. The gateway does not put the old ask back: the
page has moved on and nobody would read its outcome. It owes the chat one turn
(`browser_continue.ask_again`, as after a hand-back) in which the agent looks at the page and asks
with fresh refs. The next ask, that turn and the next browser turn drop it; while a usage limit
holds no turn can start, so the press is refused and the button stays.

### The live card

One card per turn, attached to the turn's first `browser` call (anchor =
`tool_call_id`, else `ts`), rendered after the turn's last browser row and never
folded. A turn that was cut and goes on (a `recovery` or `user_replay` row,
`startsNewTurnPart`) has a record for each part, since the cut ends the record. Its card
is attached to the first `browser` call of the newest part that has one; what the agent
browsed before the cut stays in the big view's turn list. In a Bot's chat such a row ends
the card, as an answer does, and the next `browser` call gets a new one; the ended card
then claims no record any more and keeps the one it has. The end of a run (`meta.turn_end`,
`endsRunTurn`) starts a part too, and ends a Bot's card, as a turn that the agent or the
gateway starts shows no row before its first. A browser row is recognised by the stamped `tool_name` when there is one
(`browser` or a server-qualified `…/browser`, `…::browser`, `…___browser`) and
otherwise by its pill text, which for the managed-MCP tool reads
`Tool: @kirocrew-core/browser` (or the older wrench lead) -- the `@server/tool` form every MCP call arrives in; a new `turn_id` closes the previous record as done. Takeover grows the
same element; it never swaps in another component. Frames are decoded from the
binary message (`decodeBrowserFrame`: the shared `decodeLiveFrame` for `browser_frame`, then the
mask; every field checked), acked ONCE
per `(stream, seq)` even when no live turn shows them (so the relay never
stalls), kept in a ring (1800 frames / 48 MB; only the newest two turns of a
session keep theirs; an older finished card shows its turn's last recorded frame,
found in the session's recordings list, which every such card shares with the big
view as one cached read; the app SDK embed mounts no query client, so there each
card reads the list itself) and painted to a `<canvas>` outside React's render
cycle (`createImageBitmap` through the shared newest-wins pump in `livePaint.ts`, mask boxes
after the image); the
first frame is the one React render, later frames none. While the person holds the
takeover, the mask box under a click or tap whose reply names a focused password
field also shows a ring, a still caret and one dot per character the card sent to it
(a Backspace takes one off), drawn inside the box over its fill. The card's keyboard
blurring hides it, and a click back into the same box shows it again with its count;
a Tab, a click whose reply names anything else, an Enter, a wheel or swipe from the
card, or the hand back forgets the count. The count is the card's own: never read
from the page or sent.
Visibility is posted only
on a change of (any card instance showing the CURRENT turn intersecting) AND
(document visible): a finished turn's card still on screen does not keep a later
turn's screencast running while that turn's card is scrolled off. A new turn
reports its visibility again, since the gateway may hold a fresh session for it
(a chat reopened on its key). A visibility
write the gateway refused is sent again on the next change, except a 404
`unknown_session`: that chat is closed, and resending it would fail on every tab
switch. A turn no card
shows (another slot's browsing, a card the virtualised transcript has not
mounted) is reported hidden after 30 of its frames, so its screencast stops
instead of streaming into memory nobody looks at, and resumes when a card mounts. A claim is optimistic and reverts on a
refused POST; so does a hand back (see Takeover); Esc releases and is never
forwarded; nothing on the input path is logged. Replay plays the frames the
stream already sent, kept in memory for the life of the page, original spacing
capped at 500 ms per gap. Strings live at `pages.chat.browserLiveCard.*`.

**The loop line.** While a loop op (`reflex`) runs, the event carries `loop`:
`{moves, rate, steps, max_steps, seconds, max_seconds, stop}` (every key present,
a counter the op did not send is `null`, `stop` is `null` while it runs and then
the loop's own short token: `done`, `until`, `stuck`, `risk`, `budget`,
`user_in_control`, or a rarer one it names), otherwise `loop: null`. The reflex
loop reports once as it starts, after every move and once with its stop
(`OpContext.loop` -> `LiveHub.loop`); the line belongs to the op that ran the
loop, so the next op and a new turn clear it. The card and the big view show
"Fast mode: 37 moves · 6.2/s", a thin bar for the larger of `steps/max_steps`
and `seconds/max_seconds`, and once stopped one short sentence per token
(`pages.chat.browserLiveLoop.stop_*`, `stop_other` for any other). Stopping it
early is Take over (the loop checks for the person at every step). A step
reported while a loop runs carries `loop: true`; a run of them in the big view's
step list shows its newest three behind one "N earlier steps
folded" control that opens the run, and a run never folds the step the replay is
on. The card renders these fields only: no loop-specific copy or op name lives in
the card.

**The big view.** Expand (first item of the live card's menu, and of the
in-control header's) and the done card's Replay open `useBrowserLive.stage`: on a desktop chat page the side panel's
Preview tab switches to **Agent browser** (`components/PreviewTabBody.tsx`), the
chat card folds to one line ("Live/Replaying · host · Showing in side panel" and
Bring back to chat), and the stage (`pages/chat/BrowserLiveStage.tsx`) shows the
picture big; on a phone, or a page with no side panel, it is a full-screen sheet
(`BrowserLiveSheet.tsx`), whose header row clears the macOS desktop window's
traffic lights (`overlayTrafficLightInsetPx` in `lib/electron.ts`). The sheet
loads in its own chunk the first time the
stage opens as one, as the Preview tab's stage does; while it loads nothing shows
under the folded card, and a chunk that will not load shows the stage's failure
notice there with Try Again. A Bot's page also hands its Preview tab the Bot's own
sessions (`followKeys`), whose browsing its thread draws no card for: the tab
shows a stage opened for any of them, names that session in the stage's header
(`followTitles`), and its Agent browser switch opens on the one browsing now, else
the turn that started last. The Bot's own card keeps its full-screen sheet there
(see [crew-mode](crew-mode.md)). Local preview on the Preview tab's mode row, the Bring
back button on that row, the panel closing or leaving the tab all bring the
picture back to the chat; the local preview stays mounted (hidden) throughout, so
its page and annotation survive. The stage has a Full screen toggle
(Fullscreen API, hidden where it is unsupported), Take over and Hand back as on
the card, and the replay timeline (`BrowserLiveTimeline.tsx`): a scrubber with one
marker per action, play/pause, previous/next step, 1x/2x/4x, Live while the turn
runs, and the step list. The head moves on every player tick while it plays;
the markers are built again only when the recording, the track's width, the
step under the head or the language changes, and the step list only when the
recording, that step or the language does.
Replay from the done card starts at 0:00; clicking a
marker or a step pauses there; scrubbing a running turn leaves Live and Live
returns. Markers that would cover each other (centres under 20 px apart) share one
marker with a count, placed at the group's first action and seeking to exactly
that action. Overlays draw the action at the play head for 1.2 s: a ripple at a
click, the drag path, a scroll arrow, a type/key chip, the URL on a navigation,
in the pixels of the frame that is showing; while an action with a point is drawn,
the first frame recorded at most 1 s after it is shown (its point belongs to the
page after the target was scrolled into view). Recordings come from the routes in
[Turn replay](#turn-replay); with none (an older gateway's 404) the stage plays
the card's in-memory frames and step log, which it builds only while the gateway's
recording has no frame. Recording-index and recording-list
request failures appear through `ErrorNotice` without disabling that fallback;
the intentional 404 (no recording) stays quiet.

| State | Shows |
|---|---|
| Waiting for Allow | which browser, the one step, no timeout |
| Live | address, a Copy URL control, live dot, which browser, Take over, frame, current action (no step list: the side panel's big view lists the steps). Copy URL sits inside the address pill and counts as part of the pill, so the header still holds two controls (Take over and the overflow menu). The live hub keeps the URL through the browser operation's 4096-character URL bound, and Copy URL copies that complete value as the gateway sent it (already scrubbed) through `useCopyAck`, which resets when the page changes. A refused copy shows an `ErrorNotice` under the header with the full scrubbed address to select by hand. The overflow menu also carries Open in new tab (below the table) |
| Hover | "Click to take over" |
| In control | grown card, accent border, "You are in control", Hand back (Esc), a menu with Expand and Open in Chrome (loopback dashboards only) |
| Done | one line: thumbnail, the host with the same Copy URL control and refused-copy notice as the live view and an Open in new tab icon (disabled with its reason for an address it cannot open), step count, duration, Open live (tab still open) or Open in Chrome, Replay; "tab closed" once it is gone |
| Reopened | the Live and In control faces under the finished turn's id, plus Close live view in the menu |
| Login needed | "Take over to sign in" |
| Error | the thumbnail and `detail` through `ErrorNotice` |

The Allow face's "Use Kiro's own browser instead" opens `/settings/browser`.

**Reopening a finished card.** A turn's end stops the screencast, but the agent's
tab stays open (headless and Kiro's own Chromium as much as the person's Chrome),
so the done line offers **Open live** (the button, or a click on the thumbnail)
while that tab is still there. `POST /api/browser/live/reopen`
`{session_key, turn_id}` calls `LiveHub.reopen`: it restarts the screencast on the
tab the card last showed (`LiveSession.shown_target`), through the running
supervisor's relay (read, never started: a browser that is not running has no such
tab), under the session's op fence, and the SAME card goes `live` again under the
SAME `turn_id`, with the fit-to-view of the live form, Take over and Hand back
exactly as during a turn. It runs no op and moves no daemon tab, so it does not
take the chat window's lock; the url gate is untouched (the person's own input
was never behind it). Refused: a `turn_id` that is not the session's newest card
(409 `stale_turn`; only the newest card shows Open live), a running turn (409
`turn_running`, the agent's ops own the stream), `browser.live.enabled` off (409
`live_off`), and a tab the relay's ledger no longer lists, a relay that hung up, or
a tab another session owns (409 `tab_gone`). The event carries `turn_over` (the
card's turn has ended; with a live state this is a reopened view) and `tab`
(`open`, `closed`, or `""` when the card showed no tab); `tab: closed` puts "tab
closed" on the done line and drops Open live, and Replay stays. A reopened view is
the person's: a later turn that never browses ends without folding it
(`turn_ended` on a session whose turn already ended is a no-op), Hand back keeps it
live, and **Close live view** in its menu (`POST /api/browser/live/close`,
`LiveHub.close_view`) folds it back to the done line. A turn that browses after a
reopen opens a NEW turn (`_open_turn` checks `turn_over`), the running stream
carries over to it, and that turn's end folds it as usual. The card opens that
turn with no picture and Chrome sends no frame of a still page, so `turn_started`
publishes the new turn and then restarts the cast (`LiveStream.restart`), which
Chrome answers with the current picture at once; a view no card sees is left
stopped. Chrome draws no frame at all of a tab it hides (a background tab, a
covered or minimised window) and says so with `Page.screencastVisibilityChanged`,
which the stream logs at info; an agent op while the
person holds the reopened tab is held for the hand-back like any other. The done
line keeps two actions: Open live and Replay when the tab is open (Open in Chrome
moves into the live view's menu), else Replay and Open in Chrome.
Open in new tab opens the page URL in the browser the dashboard is read in
(`openExternal`, which the desktop app hands to the system browser), so unlike
Open in Chrome it shows for a headless browser and on a dashboard read off the
gateway host. For a non-http(s) URL, an address with a `[REDACTED` marker, an
address at the 4096-character bound, which the hub may have cut, or a loopback
page (`canOpenInNewTab`), it shows disabled with the reason "This address can't
be opened here" and opens nothing, so the control stays where people look for
it. It is `aria-disabled`, not `disabled`, so it stays focusable and its reason
readable: the menu row is dimmed, carries the reason as a second line and its
tooltip, and keeps the menu open when chosen; the done line's icon names the
action and carries the reason as its tooltip and accessible description. It is
hidden only when the turn has no URL. The gateway scrubs the URL on the wire, and
a scrubbed address would not load the page. A loopback page (a Local preview
origin) is the gateway host's own, and a loopback dashboard can be a tunnel from
another machine, so it never opens for one. Copy URL stays in every case. On the
done line it is an icon beside Copy URL on the host line, so the line still keeps
two action buttons.
An app's `BrowserView` with `stayLive` sends this same reopen by itself when its
slot's current turn folds with `tab: open` and the view is on screen in a visible
dashboard document, once per `turn_id` while it stays mounted. A hidden document
defers that attempt without consuming it until visible, if the current turn is
still folded with its tab open: a refusal shows as the button's refusal does and
is not retried, Close live view on the reopened turn leaves it folded, and the next
turn that folds gets its own reopen. While that reopen is due or unanswered the
view keeps its live face on the last frame, with no Take over, instead of the
done face; a refusal or a closed tab ends the hold. The `turn_id` is the one the
view already holds for its Show the live page button; the route and its checks
are unchanged. A view reports on screen for each new turn in one write, never
off and on again: the gateway may take two such writes in either order, and an
off taken last stops the cast under a view that is on screen. Below the picture
the view lists the turn's `steps` (the chat card lists none), the latest five,
newest last, behind a toggle that counts them all; nothing is listed while the
person is in control.

**Sign-in from the Secrets vault** (`browser_harness/vault_fill.py`). The agent's
side does not change:
the same `ask` op, the same outcome words, and `type` into a password field stays
refused. For a `credentials` ask (targeted or the sign-in walk), `run_ask` reads
the vault in the gateway and puts each matching login item's entry name and
username on the card (`ask.vault = {items: [{name, username}], more?}`, never a
password; a name and a username at most 120 plain characters, else not offered;
at most `MAX_OFFERED` = 50 items, and `more` counts any past that, which the card
says once all are shown); `vault` is absent when the vault cannot be
read. A login matches by base domain, as 1Password's and Bitwarden's defaults do:
its stored URL's host and the ask's host have the same registrable domain (eTLD+1)
by the Public Suffix List with its private section (the `publicsuffixlist` wheel's
bundled copy, pinned exactly, never fetched), port ignored. A host with no
registrable domain (an IP, `localhost`, one label, a public suffix itself) matches
only the same host and port. An http page is offered only logins stored for http;
an http login on an https page is offered. Hosts compare in punycode; a URL that
does not parse, or a host that will not encode, matches nothing. Per-URL match
modes and linked sites (`apple.com` with `icloud.com`) need a vault schema change
and are not offered.

Of the matching logins for one account (the same non-empty full username under the
same stored URLs, a site root counting as its origin, with a password the card can
fill), only the newest
store entry is offered, so a new password typed and saved for an account the
vault already holds is the one its button fills; an edit does not reorder, and
the older items stay in Secrets.

The card shows one button per match, labelled by the login's username (the
person is already on the site, so the entry name adds nothing); a login with no
username shows its entry name, and two offered logins sharing a username also show
each entry name, muted. The first 3 show; a **More** row shows the rest in place.
With a match, the typed fields sit behind an **Other account** row. A click on a
login posts `{action: "fill", vault_item: <name>}` and nothing else (no `values`, no
`save`); the gateway refuses a name the card was not offered (400 `bad_action`),
re-reads the item and re-matches it against the bound origin (an item edited,
moved or deleted since the card was drawn is 409 `vault_unusable`, the ask stays
open), keeps the password and, where the ask has a place for one, the username,
checks them with `check_values` like typed values, and fills through the same
bound, re-verified `fill` / `sign_in`. No fill happens without that click.
Typing (no match, or **Other account** opened beside one) offers **Save to Secrets store**,
ticked by default and untickable (`save: true` on the typed answer while ticked), so a second account can be saved
from the card. Only after a fill that landed does the gateway store a NEW login item named after
the host (`github.com`, then `github.com (2)`... on a clash: an existing item is
never overwritten, and a name the Secrets write route would refuse this caller is
skipped too: a Connections client secret, the WakaTime OAuth tokens and, for a
remote caller, a channel credential; `secrets.reserved_name_check`), with the typed username and password and
`urls = [the bound origin]`. The answer carries `saved` back to the card; a save
that failed is said in an `ErrorNotice` after the sheet is gone, by the session's
current card in every view (live or finished) and by the big view in live and
replay alike, until the person dismisses it; the turn ending does not hide it. One
SEL row per vault fill and per save names the item and the origin. No password
reaches anything but the page. The offered usernames reach only the owner's live
card (the owner-only live event); no username or password reaches a log, the SEL,
the replay, the poll or the tool result, so the agent sees neither.

### Turn replay

`browser_harness/recording.py` keeps one recording per (session, turn) so the
card can play a finished turn back: what the page looked like, and what the agent
(or the person, during a takeover) clicked, typed, dragged and scrolled, and when.

**Capture.** The hub attaches the gateway's one `LiveRecorder` at startup
(`bind_live_hub`). `turn_started` opens the turn's recording (a reopened view
reopens the same turn), `_fold` ends it. Frames come from the stream through the
sink's recorder seam (`_StreamSink.records` / `wants_frame` / `record`). When the
recorder's 5 fps gate is open (`wants_frame`) and the person's input is over 1 s
old (`RECORD_INPUT_QUIET_S`), the stream runs a box query FOR THAT FRAME, bypassing the card's 250 ms cache and even with
`browser.live.mask_passwords` off (the card's header then still carries no mask),
and hands the recorder the JPEG with those boxes and `mask_ok`. `mask_ok` is true
only when the query ran for the frame, answered `{boxes, frames, partial}` (or a
bare box list), was not `partial` (nesting past the walker's depth cap), and
reported at most `MASK_BOX_LIMIT` (32) boxes, and, when Chrome stamped the
frame with its scroll offset (`scrollOffsetX/Y`), read the page at that same
offset (`sx`/`sy` in the reply, within `MASK_SCROLL_TOLERANCE_PX`, 1 CSS px): a
wheel scroll between the capture and the query would otherwise put every box
in the wrong place or off the frame; a throw, another shape or a page
exception is unknown. A secret field is `input[type=password]`, an input whose
`autocomplete` names `current-password`, `new-password` or `one-time-code` (a
"show password" toggle usually keeps it), or one styled with
`-webkit-text-security`. The query walks open shadow roots and same-origin iframes
(offset by the iframe's content box: border plus padding); every visible embedded
document it cannot read or place exactly (cross-origin, a scaled or transformed
iframe, any `object`/`embed`/`fencedframe`/`portal`) is reported in `frames`,
which the recorder paints over and the card ignores. A frame that arrives while
the person's input is under 1 s old is never recorded: no query brackets it, so
it drops any held frame and the proof that the fields stood still, and recording
resumes once two fresh queries agree. A frame that arrives while the gate is shut
is held; the stream's once-a-second tick offers it (`flush_held`) once input is
quiet, only when no newer frame replaced it, it is under 1.5 s old, its size matches, and
a fresh query finds exactly the boxes the query before it found, so the password
fields provably stood still across its window; otherwise it is dropped. A held
frame from before the turn began is dropped by the recorder. The stream also keeps casting while the card is hidden, sending nothing to
the card and acking Chrome at most every 200 ms (`HIDDEN_RECORD_PERIOD_S`), so a
turn nobody watched is still recorded. A box query that answers with something
other than the expected shape keeps the last boxes for the card, like a query that
throws.
Agent actions come from the op route generically: `LiveHub.op_mark` before the op,
`LiveHub.record_op` after it, which takes the label of the step the op reported
and the point from the op's own result (`x`/`y`, or `from`/`to` for a drag),
multiplied by the stream's `scale` onto frame pixels. An action a loop op runs
inside itself (each `reflex` move) is its own event, through `OpContext.mark` /
`OpContext.record` (`LiveHub.inner_mark` / `record_op(..., loop=True)`), tagged
`loop: true`; the loop op then records no summary event of its own. The person's
takeover input is recorded from the validated `InputEvent` after it was
dispatched, and a hand-back note as their event.

**Hard rules.** A frame is kept only with `mask_ok`, and its boxes, grown by
`MASK_PAD_PX` (4) on every side for a field that moved between capture and query,
are painted into the JPEG itself (Pillow) before it is written; an unknown mask, a box that
does not fit the frame, a JPEG that does not decode at its header size, or no
Pillow drops the frame, and an unknown mask also drops a frame held for the rate
gate. Frames are kept only when they differ from the last kept one, at most 5 fps
(`MIN_FRAME_INTERVAL_MS`): a burst collapses onto its latest frame, kept at the
next frame past the interval, the next action or the turn's end. Event args pass
an allowlist (refs, coordinates, buttons, keys, bounded strings); every URL, in
args, `url`, `start_url` and inside labels, keeps scheme, host, port and path only
(no userinfo, query, fragment or `;` path parameters, where sign-in codes and
tokens ride), and a scheme other than http(s), ws(s), file, about or chrome keeps
only `scheme:` (`javascript:` and `data:` carry their payload in the URL); a label
is cut from its first URL to that URL cleaned, and at any `?` or `#`; a `type`,
`paste` or `fill` (a `type` event, its `html` never kept) whose args or result say
`secret` (the result does when the text landed in a field the walker's secret rule
names), or that did not succeed (a password-field refusal, a stale ref, an
interruption), keeps `chars` and `secret: true` only, and a
`press_key` that did not succeed keeps no single-character key; the person's typed characters are only
ever counted (one `type` event of `chars` when the typing stops), named keys are
`key` events, a press-move-release is a `click` (under 4 px) or a `drag` with its
path (at most 64 points). Ops fold onto `click|type|key|drag|scroll|navigate|other`
by a generic name table; an unknown op is `other`.

**Storage.** `<data home>/browser-recordings/<sha256(slot key)[:32]>/<turn_id>/`
with `meta.json` (atomic rewrite), `frames.jsonl`, `events.jsonl` and
`frames/<i>.jpg`; directories 0700, files 0600, every file opened `O_NOFOLLOW`.
The root is a `HIDDEN` crew-home leaf (sandbox-masked, precreated, and on the
file-tool sensitive list), so another chat's agent cannot read or forge it
outside the owner-only routes.
`browser.recording.max_session_mb` (200) and `max_total_mb` (1024) cap the bytes;
before each frame and each action the oldest finished turns go first (the
session's, then any session's), never the turn that just ended; a running turn
that alone cannot fit stops keeping frames and is marked `truncated`, and its
action log continues while it fits (at most 5000 events). A write that fails
(disk full) removes its JPEG and cuts the index back, so the next frame, which
reuses the number, is kept once the disk recovers. An eviction does not wait for a
held file (on Windows, one another program holds open): it skips that turn, which
stays indexed and counted with `meta.json` removed last so a restart finds it, and a
later eviction that reaches it removes it once the file is closed. A chat delete
waits about 3 s for a holder, removes the rest of the turn, and otherwise leaves the
held turn indexed (and listed under that chat's key) the same way. The index is
read back from the `meta.json` files on first use; a turn that was running when
the gateway went away reads as ended at its last frame or event. Deleting a chat
(`slot_teardown._remove_browser_recordings`) removes the recordings of every
spelling of its slot key that no live slot still holds; the writer queue of that
session is drained first so a late frame cannot recreate it. `browser.recording.enabled`
off records nothing.

**Routes.** Owner-only GETs in `dashboard/handlers/browser_recordings.py`, same
trust class as the card's POSTs: the internal secret is 403
`internal_secret_required`, a non-owner is 403 `owner_only` before the path is
parsed (so a refusal never says whether a session or turn exists), and any miss
is 404 `not_found`. The session must be a slot this dashboard owns; every segment
is matched against a strict pattern (`TURN_ID_RE`, `<digits>.jpg`) and the files
are looked up through the store, never by joining the parameter onto a path.
Every answer is `Cache-Control: no-store`, `nosniff`, `Cross-Origin-Resource-Policy:
same-origin`.

* `GET /api/browser/live/{session}/recordings` ->
  `{"turns":[{turn_id, started_ts, ended_ts|null, live, frame_count, event_count,
  bytes, start_url, truncated}]}`, oldest first.
* `GET /api/browser/live/{session}/recordings/{turn_id}` -> `{turn_id, started_ts,
  ended_ts, live, width, height, start_url, truncated, frames:[{i, ts, w, h}],
  events:[{id, ts, op, label, args, point:{x,y}|null, path:[{x,y}]|null,
  url|null, status: ok|error, actor: agent|user, loop?: true}]}`. Times are epoch ms,
  coordinates frame pixels; `args.name` is the tool's op name.
* `GET /api/browser/live/{session}/recordings/{turn_id}/frames/{i}.jpg` -> the
  masked JPEG.

### The tool

`browser` is one MCP tool in the `kirocrew-core` shim whose ops are
`browser_harness.ops.OPS`, not a tool namespace. The shim runs two gates before
anything leaves the process: `capabilities.browse` governance (a denial refuses
outright; there is no other browser) and the navigate gate (public http(s) only,
plus the exact `host:port` entries of `dashboard.browser_local_origins`,
never the gateway's port; an address the owner may have named in the chat is left to the
gateway; applied to `navigate`, to `http_get`'s URL and to the
URL a new tab opens with). It then posts `{session_key, op, args}` to `POST /api/browser/op` (strict,
internal-secret only) and renders the gateway's answer. It holds no state.

An op's arguments are read only from `args`, here and by the approval card and the
site grants. A call that puts them beside `op` runs without them, and its result names
the ones nothing read and shows the call's shape (`_beside_op_note`; keys only, never
values). A `navigate` or `http_get` whose URL stood there gets that note instead of the
URL gate's refusal, because no page was refused.

#### One door: `run_browser_op`

The route's body is `dashboard/handlers/browser_ops.run_browser_op(session_key, op,
args, *, state, caller)`, which answers `(body, http_status)`. The route only
authenticates and validates the body, then calls it; an app's `PagePort`
(`apps/browser_page_port.py`, handed out by `ctx.browser.page(slot)`) calls the same function with the slot's own
runtime key (`dashboard:<slot>`), so the Bot and an app share every gate from one
copy (all but the gateway's own origins, which only the route's request carries;
an app's ops carry the trusted front's origins alone),
in this order: the `capabilities.browse` check for that key, then for each agent
the key runs as that has a `task` profile, under that profile alone (it can refuse,
never permit; [governance.md](governance.md) "Profile resolution + binding"); the navigate gate
on the address the op asks to open (`navigate`, and `tabs new` with a URL), which
answers `url_blocked` before the browser starts, so a refused address is never
requested even by a caller inside the gateway that skips the shim; an app slot's
approved `browserSites`; the takeover hold; the chat's window (a slot under
`browser.windows.max_open`, then the window's lock: an app's op queues behind the
Bot's of the same slot, never behind another chat's); the second browse check; the per-session
fence; the tab binding; the chat's `browser.run` step limits (`run_budget.check`, refusal code `run_budget`); and the per-caller checks of every helper and frame send.

An in-gateway caller is audited as a `GatewayCaller` (`app:<name>`, path
`app.browser`). When the person holds the page it is answered `user_in_control`
without parking the slot: it has no hand-back poll to wait on. It never takes the
note the person left for the Bot at a hand-back, so that note reaches the Bot's next
op, and it opens no card turn (it joins one the Bot has open), since only the Bot's
turn end folds a card.

`LiveHub.aim(key, x, y, label)` sets the cursor an app draws over the live view: the
`aim` field of the `browser_live` event (`{x, y, label, seq}`, viewport CSS px,
label at most `MAX_AIM_LABEL` characters), sent only once something aimed and only
while a stream shows the session. It is for the live view to draw over the frame (the
component that draws it is the RFC's step 1c), and it never enters the page.

`browser_harness.ops.run_op(op, args, ctx)` runs in the gateway. It reaches the
browser only through `ctx.helper(name, **kwargs)` -- one allowlisted Harness
helper over the daemon's IPC -- and the `js` helper is given `snapshot_walker.js`
plus one method call, except for the `js` op, which passes the agent's own
expression. The walker is sent without its comment lines and indents
(`ops.WALKER_SOURCE`): Harness writes each call as one line to its daemon, which
reads at most 64 KiB a line, and `test_browser_walker_ipc_line.py` keeps the call
8 KiB under that. The html read's reader (`snapshot_walker_html.js`) has no room on
that line: `ops._read` evaluates `html_read.INSTALL` in the walker's isolated world
when the walker's `read` refuses `html_absent`, which leaves the reader at
`window[Symbol.for("kc.html")]` for the rest of that document (a page element's
name cannot shadow a symbol), and reads again once; the same test keeps that line
8 KiB under the limit too. The walker's `media` goes the same way: `media._media`
evaluates `media.INSTALL` (`snapshot_walker_media.js`) when it refuses `media_absent`. Harness's `fill_input`, `dispatch_key` and
`wait_for_element` evaluate their own fixed expressions in the page's world, with the
selector passed as JSON data; the walker's `selectorBlocked` (its secret-probe guard,
`probeSelectorBlocked`) is asked first, so a selector testing a value attribute or
using an escape while a filled secret is on the page is `bad_selector`. Every method but three runs through
`js_isolated`: the same walker call, evaluated in an isolated world of the tab's
top frame (`helper_worker._local_js_isolated`), so a page script that replaces
`document.querySelectorAll`, `getAttribute` or a property getter in its own world
changes neither what the walker reads nor which fields it calls secret, and
cannot force the screenshot guards' counts (`askedValues`, `passwordBoxes`) to 0.
Only `stamp`, `state` and `consoleMessages` stay in the page's own world
(`ops.PAGE_WORLD_METHODS`): they need its `window` and `console`. The refs live
in the isolated world, which has one fixed name (`frames.TOP_WALKER_WORLD`, equal
to the helper worker's); Chrome hands every session the same world for the same
name, so the stream's session reads the refs the helper made (the quick ask's
targets, the frame slots). A count
that cannot be taken refuses: `screenshot` answers `secret_check_failed`, and a
decision-hook capture is skipped. Any frame, `object` or `embed` the top
document cannot read (`unreadableFrames`), hidden or not, refuses too when no live
view holds the tab, unless the picture can leave it blank (below): `screenshot` answers
`unreadable_frame_on_page`. With the live
view, the stream attaches every out-of-process frame at every depth (auto-attach
is turned on inside each attached frame's session), and the refusal is lifted only
when `FrameOps.coverage` proves every unreadable frame was checked: at the top and
inside each attached frame, the frames its walk cannot read (plus any frame owner
the walk missed) must equal the frames attached directly under that document, with
no secret-looking field or uninspected frame in a closed shadow root. Each attached
frame's committed URL must also pass the browse gate (`_frame_url_allowed`, the
check snapshot applies before it reads a frame) before that frame is read, so a
frame from a refused site keeps the refusal standing, before and after the
capture. A same-site
frame (cross-origin, but kept in the tab's process, so it never gets a session of its own) directly under the tab is read through the tab's
session instead, in its own isolated world, under the same URL rule, when the top page's walker world cannot read its document (the walk's own
test, not the frame tree's origin: an `about:blank` frame takes its creator's origin, and the top walk reads it): it counts as one of the frames the top walk cannot read, and so does each frame its own
walk read inside it (the browser's frame-owner count holds that frame's whole document; an out-of-process frame inside it attaches to the tab's session).
A frame inside it that neither its walk nor a session reads, a same-site frame nested deeper, a count that cannot be taken, or more than
`frames.FRAME_COVERAGE_CAP` (32) frames to read leave the refusal standing, and
it names what was not checked, by frame host only. Once covered, the inspector
(`FrameOps.count`) adds every attached frame's counts, nested ones included, and each same-site frame's, so a
value in a nested or same-site frame still refuses the capture; the decision hooks read the
same counts, so a covered page can also reach the decision model. The live view
and the recorder mask a secret field in a nested frame by painting the whole
top-level frame that holds it, since a nested viewport cannot be placed exactly in
page pixels. A hidden frame counts because a page can show it for the moment the
image is taken. An `object` or `embed` always counts: the field counts walk only
into iframe and frame documents, so a PDF opened in the tab refuses too. A frame
in a closed shadow root is out of the walk's reach, so the browser's own count
of `iframe`/`frame`/`object`/`embed` elements (`frame_owner_count`:
`DOM.getDocument` with `pierce`, read by the helper worker, which also sees
out-of-process frames) is compared with the ones the walk reached
(`framesSeen`); any it missed count, and more seen than the browser holds means
the page changed between the reads and refuses as well.

**A frame that cannot be checked is left blank in a `screenshot`, not a reason to refuse it**
(`browser_harness/frame_cover.py`; decision of 2026-12-31). For the capture, each frame the walk
cannot read, checked by the live view or not, gets an opacity of 0 and a clip that leaves nothing of it,
both with `!important`, on its own element, so none of its pixels is painted anywhere, also where the
page draws it once more (a reflection, a filter) and while it moves. The clip is for a frame of another
site under an element with an SVG filter or a reflection: Chromium 154 draws it past that effect, and
past its own opacity too. The page runs on. A frame that has the focus keeps it, and what is
typed into it arrives. The result's `warning` says how many frames are blank.

- **Nothing of the page can show the frame unseen.** A declaration on the element wins over every
  style sheet of the page. What is left is seen by a `MutationObserver` in the walker's
  isolated world: a change of that one attribute, a frame that comes, and a hidden frame, or what is
  around one, that is taken out of its place (a component made around the frame can show it, and
  only a move takes the frame out of one again). A frame that was read has to show the same document
  after the capture. If anything of this happened, one new picture is taken, checks and all, and
  then it is refused (`unreadable_frame_on_page`).
- **All else is judged as for every picture**, before the capture and again after it: the address,
  the fields that hold a secret (with the live view, also those in the frames it reads, blank or
  not: `unreadable_frame_on_page`, as before), and the browser's own count of the frames.
  The second time is while the frames are still blank, so that a field the page shows only for that
  time is found too.
  So what comes and goes between the two where no script can look, a frame in a closed shadow root
  or in one made in that moment, is not noticed. That was so before frames were left blank.
- **Only a page whose address was judged is touched.** The script that hides the frames, and each
  walk of the page from then on, looks at the address first and does nothing at another one. So a
  page that a link brought meanwhile keeps its frames and is not read. It gets a picture of its own,
  or is refused as every landing is (`redirect_refused`).
- **The frames come back** right after the capture, with the style they had, or by a timer in the
  page after `LIMIT_MS` (10 s) when the gateway went away. What the page changed of their style
  meanwhile stays. Each frame gets a number of its own below 0, which the browser takes as 0, and a
  clip of its own far above 100%, so a copy that the page makes of one meanwhile gets back the style of that one.
- **Still refused**, because it is not certain that the style wins or that every frame was
  reached: a frame handed to a component (its parent has a shadow root, whose style sheet wins
  over the frame's own style), a frame in or under a closed shadow root, one of a frameset, one
  the page is just fading with a transition of `opacity` or `clip-path`, a page in a view transition (it paints a
  picture of the page from before), and frames that could not be counted. So is a frame that stands
  in an editor (an editable element around it, a locked part of one included, or a document in
  design mode), judged in the same step that hides it: an editor that saves itself meanwhile would
  save our style with the frame, and the video would stay invisible for good. Typing into a frame
  that cannot be checked stays refused, and the decision hooks still take no picture of such a page.

A secret-looking field (a password, one-time-code or quick-ask field, or one
the walker's `secretish` names) inside a closed shadow root is out of every
page-side walk, so the browser's own DOM is asked (`closed_secret_count`, and
the live stream's replay mask asks the same through its session): any such
field refuses the screenshot (`secret_field_on_page`) and the decision capture,
and keeps that replay frame from being recorded as masked. So does an editable box with a
secret name and a text in it, where a closed root hides the box, the component that names it or
what it draws, and so does a field or a frame in a slot of one (`dom_census._boxed_secrets`). What the box names by
`aria-owns` or `aria-activedescendant` is in it, and of a list there, or of one it names by `aria-controls`,
what is chosen or active, as for the walker (`boxTexts`). The tree does not say which option of a native
`select` is chosen, so one that such a box leads to counts as soon as an option of it shows a text or a label. An empty box
there refuses nothing, since the DOM gives its text, though not whether that text is hidden. A frame owner in a
closed root whose document the browser did not hand back inline runs out of
process and nothing looked inside it, so it counts as one such field. `press_key` refuses
select, copy and cut chords on a focused, filled field `secretish` names, as it
already does on a quick-ask field. A box that is typed into and is no native field (an
editable region, or an element with a text box's role) has no value: it is filled when a text
is drawn in it. One question, `filledSecret`, is asked of both kinds by these keys, by
`secretValues` and `passwordBoxes`, and by the replay mask (`heldParts`), which paints over the
box and over its text, wherever that is drawn. Hidden text does not count. Such a box is also text of the page, so
selecting the page takes it along: while one is filled, the same keys but Tab and Enter are
refused from anywhere in its document but a text field or an editor that does not hold it
(`boxed`). An empty box, one with an ordinary name and a list that is only chosen from take
keys and screenshots. It refuses them too while focus is anywhere in a frame
that a secret field holds, of the page's own origin or another, the frame's body with no
field focused included. While the census finds any secret field in a closed root, or cannot
be taken, every modified key is refused, since focus inside a closed root reads
as its host. Where focus is in a frame of another process, that frame's own census is
asked too (`frame_check.closed_secrets`). The replay also paints over filled fields the walker's secret rule
names (`named` in the mask query), which the owner's live card leaves visible. A
follow-up is to restore live-view screenshots behind a check that every frame
was inspected. A filled field the walker's secret rule names (`secretValues`: an
OTP, card code or token typed into a text field during a takeover, which carries
no quick-ask marker; a password input and `type=hidden` are left out) refuses the
screenshot too (`secret_value_on_page`). The secret rule (`secretish`, the closed-root
census and the replay mask share it) answers two questions apart. *Is this element's own
machine value a secret?* Yes for any element with a secret name (`secretish`): its
`value` is no name, and a probe of its `value` or of any attribute is null. A submit,
button or reset input draws its value as its label, so that one stays its name. *Is the
text inside it what a person typed or chose?* Only for a field with a secret name
(`secretField`): a value input, a `<textarea>`, a `<select>`, the host of an editable
region or an editable role. So a button, a link, a heading, a custom element or an
element inside an ordinary editor keeps its text whatever it is called, and an input that
is only pressed or ticked (`NO_VALUE_TYPES`: checkbox, radio, submit, button, reset,
image) counts in no screenshot guard. The rule names a field by its type, a quick-ask mark,
an `autocomplete` token (`current-password`, `new-password`, `one-time-code`,
`cc-csc`), or a secret word in its name, id or autocomplete, with camelCase split
into words first (`otpCode` reads as `otp Code`); the words include `passcode`,
`passphrase` and one-time code, and a word of several parts (`api key`, `one time
code`) counts joined or with a dash, an underscore or a space between them. The
desktop annotation overlay (`website/electron/browser-page-helpers.js`) keeps an equal
copy of the word list. `screenshot` writes the image into the hidden IPC leaf first, judges the
page again after the capture (URL gate, frames, filled fields), and only then
moves the image into the screenshot directory; a rejected image is deleted, and
a delete that fails is named in the refusal. The decision hooks' capture is taken
into the same hidden leaf, read there and deleted, so it never sits in the
screenshot directory. A page can still edit its own DOM (remove
`data-kc-asked`, change an input's type), which no isolated world prevents.
The walker installs `window.__kcWalker`
per document; it mints `eN` refs into `window.__kcRefs` of its isolated world
(dropped when the element leaves the DOM). **What a secret field holds is left
out of the text its readers return.** The outline, the element table, the visible text,
the `read` probes and op, `grid` cells, `locate`, and the yes or no of a text wait or
`until_text` all take text through one rule: `insideSecretEditable` for a text node,
`openText` for an element. A form is read through `plain`, since a control of the form
hides the form's own member of the same name (`matches`, `parentNode`), in the isolated
world too; a name cannot hide a member of the document there. **A secret field changes
nothing in the text beside it.** The page is not touched to read it (an animation or a
style that hides the field would restyle the page, and a page's `!important` wins over
it). Every box that holds no secret gives the browser's own `innerText`, and so does one whose
only secrets are native inputs and textareas: what those hold is in no `innerText`. Only the boxes
around another secret are read node by node (`renderedText`), by the plainest of the rules
`innerText` follows: blocks, line breaks, table cells and rows, each way to keep or collapse white space, hidden
text, masked text (`-webkit-text-security`), and the case of `text-transform` with the word
breaks of the browser and the capitals of Turkish, Greek and Lithuanian. There white space can
differ, as can a rare capital (one in a word that empty boxes or a pair letter split),
and a space can stand where the browser draws none; no word does. Two words join only
beside a `<ruby>` out of the line or table parts out of their table.
An image skipped by `content-visibility` gives its text. A frame whose document has
no body gives nothing. What is typed into inside a custom element with a secret
name takes that name where it has none of its own: no `name`, no `id` and no `autocomplete` (`on`,
`off` and blank are none). On an `<input>` or `<textarea>`, a `name` or `id` that is only the word
`value`, `input` or `field` counts as blank; any other word, as in `username`, is a name. A one-letter box takes it always. A field with a name of its own is
judged by that name alone, and a list to choose from never takes one. A label is no name, since a
code box often has one: so an ordinary field with only a label, in an element with a secret name,
gives no value either; its label and ref stay, and `type` works. Every reader decides so from the
field and its way up, by one table (`test/test_browser_walker_shells.py`): the walker, the
annotation overlay, the replay mask and, for a closed root, the census. A field slotted into such
an element that itself stands in a closed root looks to every script like a field with nothing
around it. So the browser is asked (`closed_slots.closed_slot_calls`): its own search counts the
`<slot>` elements, closed roots included, and where that is not what a script reaches, the whole
document is read once and each closed root with a slot in it is handed to the walker's isolated
world, under `window[Symbol.for("kc.closed")]`. From then on the walker reads the slots of those roots anew on
each call and goes up through them as through open ones (`holds`, `boxParent`). The search runs
before every walker call, in the tab and in each cross-origin frame, and once more after a method
that only reads, which is asked again where a component came meanwhile, and gives no answer
where one came after each of four (`REREADS`). Each time it adds 1 to 3 ms on a page of
1,000 elements and 6 to 28 ms on one of 50,000, where an outline takes 20 and 285 ms; reading the
whole document adds 25 to 650 ms, and happens again only when a new such root appears or while
the page holds a slot that no script reaches otherwise (a frame of another site in the tab's own
process). The annotation overlay runs in the page's world
and is not told. The rule drops the text of a custom field (an editable
region or an input role), a `<textarea>` or a `<select>` that the secret rule names,
through child elements, slots, shadow roots and same-origin frames, so a label or a
focusable box around the field gives its own words only. An option that a custom
select offers (`role="option"` in a `role="combobox"` that is not editable) is the page's
own text and still reads; the one marked chosen (`aria-selected`, `aria-checked` or the
field's `aria-activedescendant`) is the value and does not, also in a list that stands
elsewhere and that the field, or a part of it, names by `aria-controls` or `aria-owns`, as a native select's table row lists the others only. One walk
decides (`holds`), up the tree the page draws: from a node through its slot, its shadow
host, the frame around its document and what points at it, by id or as an element a script
gave (`ariaActiveDescendantElement` and its like), from the element's own root or an open
root in it, at any depth. An ARIA value is read as the browser reads it: any but an empty one, `false` and
`undefined`, in any case, is true. An option of a native select is judged by itself too,
for a field elsewhere can name it, and a value or label the browser makes of text (an
`<output>`, an option) is withheld where that text holds a secret's. A page
that marks no option as chosen leaves the walker no way to tell. What the field, or a
part of it, owns by `aria-owns` is in it as a child is, wherever it stands and through
any number of owners, but for a choice it only offers; what it only controls is not. A
choice counts as offered in its own document only, and what is ticked inside it is taken. An
element that the field holds has no name from any source, its labels and attributes
included, whatever its tag; only a native field in it, as the box a custom combobox is
typed into, keeps the label that stands outside and names it, since that is what `type`
fills.
**A frame inside a secret field** is part of its value, whatever
its origin and with every choice in it: the walker of a cross-origin frame starts in that
frame and cannot see the field, so the page that holds the frame decides. The outline shows it as one `iframe` line
with no name and a ref, no reader goes into it, and a click on the ref then `type` still
puts text in it. It counts as a filled secret field for the screenshot guards, and the
replay paints it over whole. The owner's live card masks no such frame, only the password,
one-time-code and quick-ask boxes inside it, as in any other frame. The replay mask takes
that answer from the walker itself: a
mask world gets the rule once, when its page first has a frame the mask could enter or a
filled input (`screencast.mask_rule`), so an input that has its secret
name from that element is painted over too. `test/test_browser_walker_held_frames.py` compares what is read,
counted, masked in the live card and painted in the replay for each way a field can hold a
frame, with real frames of each origin. The field itself stays
listed with its label and its ref, and `type` still fills it. An element with several
roles has the first one known, and is typed into when any of them says so. The rule goes by the
mark the page puts on the field: a page that marks nothing (a box named by its
visible label alone, or a code printed as plain text) is read like any other text.
Tables: `test/fixtures/walker_secret_fields.json`, page shapes by readers, and
`test/fixtures/walker_secret_cells.js`, each element kind by where the name and the secret
sit by each reader, both run in happy-dom and in a real Chromium;
`walker_secret_sources.js`, each kind of element by each source of a text by each way a
field holds it. One table asks the walker, the census, the worker, the replay mask and the
overlay about the same fields and fails where two of them differ.
`test/fixtures/walker_secret_pairs.js` puts ordinary content beside, around and in a page
with a secret field, and `walker_text_fuzz.js` builds random pages from a seed: Chromium
compares each with `innerText`, and happy-dom, on every CI host, checks the words each
reader finds and that a value in the field changes nothing. `walker_text_cases.json`
holds the smallest page of every difference a rule was written for, and letters that
change length in each case. The `console` hook is installed in the page's own world,
by `navigate` and by each `snapshot`, so `console` returns in-page messages since
the last navigate or snapshot.

| Op | Behaviour |
|---|---|
| `navigate`, `back` | stamp the old document and wait for a new one (or a matching href) with an injected clock |
| `snapshot` | the accessibility walker, run in the page; refs are per snapshot. An outline longer than `SNAPSHOT_OUTLINE_CAP` (`TEXT_CAP` 20,000 less 2,000, the room `read` also leaves for the tool shim's header) keeps whole lines only (`fit_outline`), so no line ends inside a ref, and `partial` says how many elements were left out, after any message of the walker's own. A check box, a radio button and a switch read `[checked]` while they are on, by the native box (a `role="switch"` on one included), else by `aria-checked`. Redaction runs on the whole text before the cut, and an outline that fits comes back unchanged. When the shim's header still pushes the text past its cap, the shim cuts whole lines again and ends the result with a line saying how many more elements that cut left out |
| `read` | the page's content in the walker's isolated world: `format` `text` (default) is the root's `innerText`, the whole page and not only the viewport, followed by the text of each open shadow root and same-origin frame `innerText` skips (Chromium's `innerText` does not enter a shadow root); an element with a box gives its `innerText`; any other element, and a shadow root, is read child by child, and a text node counts only when its range draws a box, so a `display:none` ref, a hidden frame's body and an unassigned slottable give no text while a `display: contents` element's children still do (an element with no box would fall back to `textContent`, script bodies included). So an unselected tab panel (`hidden` or `display:none`) and the body of a closed `details` are left out of the text (checked in headless Chromium); click the tab or open the section first. A frame this world cannot read (cross-origin, or an `object` / `embed`) is counted as `scanFrames` counts it, in a `note`, never read. `html` serializes a copy imported into a document with no window, so nothing in it loads, runs or upgrades and the live DOM is untouched. It is the structure of one tree only, no shadow root inside it and no other frame document: the top document's light DOM, or under a `ref`, the tree holding the ref (a same-origin frame's document, or an open shadow root, when the ref is in one), and its `note` says which, with the count of frames left out (the `iframe`, `frame`, `object` and `embed` elements of the tree it serializes; the text read keeps `scanFrames`), and that the text format gives the words; its `title` is empty, and its `url` is the page address cut as `scrubUrl` cuts a URL attribute; a popup notice on an html read, ok or refused, has no `title`, and its address is cut by `recording.clean_url_cut`, or left out once it reached `POPUP_URL_CAP`, where the cut may end inside its user part. No text of the page is in it: every text node of the copy that is not empty, a CDATA section and white space included, becomes one `…`; comments and processing instructions go (each through its own `remove`); `textarea`, `script`, `style`, `xmp`, `iframe`, `noembed`, `noframes`, `noscript` and `plaintext` bodies, every `template`'s content and every `selectedcontent` (the engine's copy of the chosen option) are empty. A root whose parent is in what a secret field holds reads as nothing; every node whose slot, or else parent, is in it goes whole, attributes too, judged on the live node before the copy loses an attribute by the text read's own rule (`insideSecretEditable`), so every text the text read leaves out as a secret field's is left out of the html too (`snapshotWalker.secretFields.test.ts` reads each shape of `walker_secret_fields.json` both ways), and a copy whose nodes do not pair node for node with the live ones comes back as an empty root; neither walk enters a `selectedcontent`, which the copy's select fills from its default option rather than the one the person chose, and which is emptied anyway. An element keeps only the attributes whose full lowercased name is on a fixed list in `snapshot_walker_html.js`, never a pattern (docs/decisions/2026-12-15-an-html-browser-read-is-a-read-and-keeps-only-a-fixed-list-of-attributes.md): structure and identity (`KEPT_ATTRS`: `id`, `class`, `role`, `name`, `type`, `alt`, a fixed set of `aria-*` names and the like, but, apart from `alt`, none that holds label or hint text, a value, or which item is checked, selected, pressed or active (states such as `aria-expanded`, `aria-invalid`, `disabled` and `open` stay): no `title`, `placeholder`, `label`, `aria-label`, `aria-description`, `aria-valuenow`, `aria-valuetext`, `aria-valuemin`, `aria-valuemax` (a two-thumb slider gives each thumb the other's value), `checked`, `selected`, `aria-checked`, `aria-selected`, `aria-pressed` or `aria-activedescendant`); and the URL attributes `href`, `src`, `action`, `formaction`, `poster`, `cite` and `xlink:href` (never a `base`'s `href`), each read by the browser's own URL parser against the base URL of the read root's own document and rewritten absolute (an empty value stays empty): an `http:` or `https:` URL keeps only its scheme, host and path, and loses its userinfo, query, fragment, each `;` path-parameter value and everything after a percent-encoded `?` or `#` in the path; any other scheme keeps only the scheme and its colon, and a value the parser refuses is blanked. Every other attribute is removed: every `data-*`, `style`, `on*`, `srcdoc`, `srcset`, `imagesrcset`, `value`, a `meta`'s `content` and custom name; an `is` is emptied instead, since with none the serializer writes the element's own `is` value, which the parser took from it and no DOM member reads back (an element whose `is` value has no `is` attribute, which only a page script makes, keeps that value, a string the script chose). A kept value holding a character the serializer writes as a reference in an attribute (`"`, `&`, `<`, `>`, U+00A0) is removed too, since `&quot;` would hide a JSON-shaped credential from the redactor; a `class` first loses only its tokens that hold one, and goes when none is left. The html reader reads the members of an element or a document, live or copied, through native getters and methods (`attributes`, `localName`, `outerHTML`, `querySelectorAll`, `matches` and `assignedSlot` of `Element`; `assignedSlot` of `Text`; `nodeType`, `parentNode` and `baseURI` of `Node`; `documentElement` and `implementation` of `Document`), the element's attribute map and a Range of the copy's document, and walks the live tree with a walker of that windowless document, so neither a form's named control nor a document's named element (`<img name="documentElement">`) shadows them; whether a node is in what a secret field holds is the walker's own rule, which reads a form past its controls (`plain`), as the text read does, so a form's named control does not change what is protected. A `template`'s `content` is read as it is. Only a copy whose nodes really do not pair with the live ones comes back as an empty root. The kept free text (`alt`, `aria-roledescription` and `aria-keyshortcuts`), and a field's value a page script copies into a kept attribute or a URL path, get only the gateway's redaction, as page text does. The gateway redacts credentials and exfiltration URLs and neutralizes fence look-alikes in the whole content, of either format, before it pages it, so a token cannot straddle two pages and the shim never grows a page past its cap; the shim puts the page, and the page title, between the untrusted-page fences (`context_assembly/markers.py`) with every fence look-alike neutralized, so a forged note or hand-back line stays inside; the URL in the header is neutralized too. `ref` scopes it to one element (`ref_stale` when gone; a cross-origin frame ref is `bad_ref`); `offset` pages it, `READ_CONTENT_CAP` characters a result so the shim's header still fits its 20,000 cap, with `total`, `next_offset` while more remains, and `digest`, a hash of the whole redacted content that changes when the page changed between calls. The page side stops at 2,000,000 characters, or sooner once the JSON-escaped content (6 bytes per non-ASCII unit) would pass 3.5 MiB under the worker's 4 MiB reply cap, and says `truncated`. A `format` other than absent, `text` or `html` is refused with `bad_format`; a negative, non-integer or past-the-end `offset` is `bad_offset` |
| `click` | a ref or `x`,`y`; `clicks: 2` is a double click and `clicks: 3` a triple click (Harness `click_at_xy` sends one press and release with that `clickCount`; on real Chromium it selects the paragraph). A ref is scrolled into view once, then re-measured without scrolling every 0.1 s until two reads in a row agree within 1 px (at most 6 re-reads), so a page that moves its layout on scroll is clicked where the target settled; a ref that measures empty to the end is refused `ref_stale` |
| `drag`, `hover`, `scroll` | ref or coordinates (`mouse_move` / `drag` helpers); a ref settles as for `click`. These and `click` are in `browser_harness/pointer_ops.py`, reached from `ops.py` by a call-time import |
| `type` | refuses a password field twice: by the ref's type and by whatever holds focus when the text would land. `type {ref?, steps: [{text} | {key, modifiers?}]}` (`browser_harness/type_steps.py`, reached from `ops.py` by a call-time import) runs its steps in order in one op: `ref` is focused once, each text step runs the focused-field checks above and each key step `press_key`'s guards, and the first refusal, a `dialog_open` included, ends it with the step's 0-based index as `step` and at the front of its `error`. A malformed list (not 1 to `STEPS_CAP` (50) steps, a step that is neither shape, a key step whose key `press_key` would refuse as unknown, `text` or a truthy `submit` beside `steps`) is refused `bad_steps` before anything runs; `TEXT_CAP` bounds the text of all steps together. When focus is in a rich editor (`isContentEditable`) holding a non-empty selection inside it (`activeField().selected`), a Delete key clears the selection before `Input.insertText`, for a plain `type` and for each text step alike: Word on the web keeps only as many inserted characters as the selection held. A `\t` in `text` inserts a tab character, not the Tab key. Harness's daemon reads each request as one line of at most 64 KiB, and a character costs its JSON-escaped size there (six bytes when non-ASCII), so a text longer than `daemon_line.TYPE_CHUNK_BYTES` (the line less a 1 KiB envelope) encoded is typed in several `type_text` calls, in order (`browser_harness/daemon_line.py`); a text within it is still one call. The focused-field checks run again before each later piece (on `ref` focused again when given), and a refusal there ends the op with `chars_typed`, a count its `error` names too. When the field a plain `type` (no `steps`) typed into is one the walker's secret rule names, filled or not (`activeField().secretish`, beside `secret`, which is that rule on a filled field), its ok answer also carries `secret: true`, and the turn replay keeps the text's length only; a `steps` answer carries no text the replay could keep |
| `paste` | `text` plus optional `html`, behind the same focus refusals as `type`. The walker dispatches one `paste` event on the field carrying both as `text/html` and `text/plain`, so the page's own editor builds the table or headings as it would from a clipboard paste; the clipboard itself is never written, and nothing on Kiro Crew's side parses or inserts the HTML. A script's paste event inserts nothing by itself, so when the page does not cancel it the focus refusals run again (on `ref` focused again, or on whatever then holds focus when no `ref` was given), the plain `text` is typed (`type_text`) and the result says `handled: false`. Focus inside a cross-origin frame is reached only through the field's frame ref (`f<n>e<n>`), else `focus_in_frame`. Both arguments ride the walker's own request line to the daemon, so besides `TEXT_CAP` characters each, once the focus refusals pass, the walker call is measured as the daemon receives it (`daemon_line.expression_fits`: the expression JSON-encoded, plus `ENVELOPE_BYTES` for the request around it) and refused `bad_text` when it passes 64 KiB, before the paste reaches the page. A frame ref's paste goes through the gateway's session, not the daemon, and is not measured. Its ok answer carries `secret: true` as `type`'s does, when either focus judgment names the field secret |
| `fill` | `{ref, text, clear?}` (`browser_harness/helper_ops.py`): `ref` is focused and judged with `type`'s refusals (`password_field`, `asked_field`, `focus_in_frame`; a cross-origin frame ref is `bad_ref`), then the `fill_input` helper runs on `:focus`, so it reaches exactly that field. `clear` (default true) empties it first. Real key events, then `input` and `change`, so a framework-managed field (React, Vue) sees the value `type` may not deliver. `:focus` needs the tab to hold focus, which the relay's focus emulation gives every agent tab. At most `FILL_CAP` (1,000) characters, one key press each (about 6 ms a key on a plain page in headless Chromium); a slow op. In a same-origin frame or a shadow root the `input` and `change` events go to the frame or host element. Its ok answer carries `secret: true` as `type`'s does |
| `press_key`, `select_option`, `wait_for` (text / textGone / time / load), `console` | as named. `press_key`'s named keys (`browser_harness/keys.py`) include F1-F12, Insert and ContextMenu; Harness has no key code for them, so the page sees `key` and `code` with `keyCode` 0, and ContextMenu opens no menu (a right click does). Any other key, a DOM code name such as `BracketLeft` included, is refused `bad_key` by `press_key`, `dispatch_key` and `reflex` `keys`, and `bad_steps` by a `type` step, with one error text (`keys.unknown_key_error`) that lists the named keys and says a character is sent as itself (`[`) |
| `dispatch_key` | `{selector, key, event?}` (`helper_ops.py`): a script-made `keydown`, `keypress` (default) or `keyup` on the first element a CSS selector of at most 500 characters matches. It types no text. `not_found` when nothing matches within 0.5 s (`wait_for_element` first) |
| `wait_for_element`, `wait_for_network_idle` | `{selector, visible?, timeout?}` and `{timeout?, idle_ms?}` (`helper_ops.py`): Harness's waits of the same names, `timeout` in seconds as `wait_for` reads it (default 5, at most 30), `idle_ms` 50 to 10,000 (default 500); `wait_timeout` when the time runs out. Both are read-only |
| `upload` | `{ref, path, via?}` (`browser_harness/upload.py`, reached from `ops.py` by a call-time import) gives a page local files. `via` is `input` (the default, described here), `chooser` or `drop`, below. The walker's `fileInput` first checks that `ref` is a visible, enabled `<input type=file>` (`not_file_input`, `disabled`, `not_visible`, `ref_stale`); the snapshot marks such an input `[file]`. A field in a cross-origin frame is given by its frame ref (see "An `upload` into a cross-origin frame" below). Then the chat's own side checks `path` (see "Who reads an `upload`'s files" below): absolute (`bad_path`), and `lstat` must find one regular file, not a link (`path_symlink`), a folder or a device (`path_not_file`), that exists (`path_missing`), is readable (`path_unreadable`) and is at most `UPLOAD_MAX_BYTES` (200 MiB, `file_too_large`: what the chat's side can read and seal in its 20 seconds at 10 MiB/s; the browser reads the staged files itself). It opens the file with `hooks.open_file_nolink`, which opens it once without following a final link, refuses it unless the descriptor holds a regular file with one link whose OPENED real path is outside every sensitive location (`path_refused`, so a folder swapped for a link between the check and the open is caught), and streams that descriptor into a sealed copy, which the gateway unseals into a fresh owner-only folder under the hidden IPC leaf (`OpContext.upload_dir`, `<ipc>/uploads/<random>/<name>`), so the page sees the original file name and the browser reads only the bytes that were checked; the newest `UPLOAD_KEEP` (20) copies are kept for a form that submits later, and those older than ten minutes are together at most `UPLOAD_KEEP_BYTES` (500 MiB): the bytes of their files are counted once a copy reached its page, again ten minutes later, and as the gateway starts (`prune_behind`), and a younger copy, still on its way or with its form open, is neither counted nor dropped for its size; each upload first prunes copies past 24 hours. The `set_files` helper hands the copy to `DOM.setFileInputFiles`, which fires the page's own `input` and `change` events. One SEL `api_access` row per attempt that reaches the path check (`operation=browser.upload`, the path, the size, an outcome word), never the content. `path` may also be a list of 1 to `UPLOAD_MAX_FILES` (100) paths for an input the walker reports `multiple` (else `not_multiple`, before any file is read); it stays under `path` so the tool gate's path keystone judges every one. Each passes the same checks, all are copied into ONE staging folder, each in a numbered sub-folder of its own so two names the disk treats as one (case, Unicode normalization) never replace each other (`stage`; nothing is staged when any is refused), two with one name (compared without case) are `duplicate_name`, the shared path screen (`hooks.validate_file_path`) runs before any disk probe, so a network path is never touched, and together they are at most 200 MiB. One SEL row per file. A `path` entry may also be a folder or a glob (owner's decision `docs/decisions/2026-11-20-browser-upload-takes-folders-globs-pickers-and-drops.md`). A leading `~` is the user's home; the entry must then be absolute. Folders and globs share one expander (`upload._Walk`): it lists one folder at a time with `os.scandir`, screens each folder before listing it (so a refusal names that folder, never a child of it), and skips and counts in the answer's `skipped` every dot entry, link, Windows name-surrogate reparse point (`platform_compat.lstat_is_name_surrogate`) and anything not a regular file or folder, never following one; the entry budget is charged as each folder is read, so a huge folder stops at the cap. A folder expands to every regular file under it, keeps its layout under its own name (`<stage>/<n>/<folder>/<rel>`), and is handed to the browser as that one staged folder: onto a drop zone (`via: drop`), or, alone, into a field the walker reports `directory` (`webkitdirectory`), where the browser lists it and each file's `webkitRelativePath` is `<folder>/<path inside>` (`photos/a.png`, `photos/sub/b.png`); the answer's `files` lists the same paths. A folder field whose own `input` event the browser does not fire (the `set_files` read-back of a flag its armed listener sets, not of the field's `files`) is `folder_field_unsupported`: the staged copy is dropped and each file's SEL row carries that outcome. A folder for a plain field is `not_folder_input`; a chooser refuses a folder too, since its input is never read back. Each names `via: drop` or a glob such as `<folder>/*`. An entry that exists is always itself, so `photo [1].png` is that file; only an entry that does not exist is read as a glob (`*`, `?`, `[` in any part after a fixed folder, on Windows the path `normpath`ed first so forward slashes split, as Windows itself folds `..`; on POSIX the fixed folder is kept as written, so `link/..` is the link target's parent, as the kernel opens it; `**`, a `..` after a pattern part that does not exist as written (on Windows, any) and a pattern that folds to no part are `bad_path`; a `..` after literal parts only is a real folder) matches each part with `fnmatch` and gives the matching regular files, sorted; a matched folder in the last part is skipped and counted; none is `no_match`. Every file found is first asked of the governance ceiling's `filesystem.read` for the caller, and so is every folder before it is listed, so no later refusal names a file, folder or size under a denied path; it then passes the same `_check_path` and copy as a listed one. That check is `OpContext.read_allowed` (fail-closed, naming the caller as the tool gate does: session, the slot's agent and app; the gate judged only the entries as written), and one protected or denied file or folder refuses the whole call (`path_refused`, naming no file under a denied path). One call is at most `UPLOAD_MAX_TREE_FILES` (100) files (`too_many_files`, as are fewer files whose names pass the browser daemon's 64 KiB line, `daemon_line.expression_fits`) and 200 MiB together, summed by `lstat` before any copy (`file_too_large`), reads at most 10,000 entries across all its folders and globs and walks at most 64 folders deep (`too_deep`; the walk keeps its own stack), and delivered names, and every folder inside a folder, are unique without case or Unicode form (`duplicate_name`). An upload with no card (below) answers `needs_card` for any path in the strict sandbox's hidden folders (the platform seam's `strict_dirs()`: `~/.config/gh`, all of `~/.docker` and `~/.kube`, and the rest, plus gh's and gcloud's Windows folders `%APPDATA%\GitHub CLI` and `%APPDATA%\gcloud` when `APPDATA` is an absolute path, and the kernel's `/proc`, `/sys` and `/dev`, where `/proc/self/environ` reads as a regular file holding the gateway's environment; each root and each path taken both as spelled and resolved, so a home that is a link is covered), compared without case, judged by the gateway on every file the chat's copy lists. It also re-reads the tab's host after staging and right before the files go (`trust_scope_changed`), since a chooser or a drop acts on whatever page is then there. `via: chooser`: the ref is resolved like a click target and the `chooser_files` helper clicks it with file-chooser interception on, then answers the chooser it opens (a hidden input, or one the page made and never attached), so no native dialog shows; `no_chooser`, `not_multiple` and `not_folder_input` come from what the chooser reports, and a chooser that opens in a frame of another origin is `frame_refused` (a ref wrapping a cross-origin iframe would otherwise hand a third party the files). `via: chooser` and `via: drop` also take `x`, `y` (the pixels `click` takes, `ops._point`) instead of a ref, because a drop zone is often a plain element with listeners that the snapshot gives no ref; the answer then carries `at` instead of `ref`, and the card names the point ("the point (x, y) on the page"). `via: drop`: the `drop_files` helper drops the staged paths on the ref's centre (a staged folder arrives as a folder entry), and a point over a frame is `frame_refused`. The card names the `via` and marks an entry that is a folder ("folder: every file inside except hidden files and links") or a pattern ("pattern: every matching file"). Before it asks, the card lists the files as the op would, from the same copy and with the same governance read check (`upload.card_preview`; a refusal there is answered at once, with no card) and ends with one line naming what goes: "Sends N files, X KB: " and the first `upload.CARD_NAMES` (5) names, the rest counted as "and M more" (`upload.card_summary`). The ask record keeps that list, and the Allow hands it down as `OpContext.upload_groups` (`browser_card_ask.approved_upload`, read before the answer is spent), so the op sends exactly the files the person saw, as the chat read them before the card: a file added to a folder after that is not sent. Before staging, each listed file is asked of `read_allowed` again (`upload._still_allowed`), since the policy may change while the card waits; staging still checks the seal and the listed sizes. The cap (`SHOWN_MAX`) is on the call as written; the summary line, bounded by its 5 names of at most 60 characters, is added after it. An approved upload whose card kept no list is `approval_mismatch`. `upload` is an acting op (`op_classes._ACT_OPS`): it is never in the shim's read-only set, and the `app-browser-sites` grant never approves it (`browser_sites.gate_grants` names it). It waits on the op route's own Allow / Deny card, which lists the field and every entry as given (`browser_card_ask`) and, on a person's slot where the Trust menu would offer one, a third choice, "Trust <host> for this chat: read, click, type, upload and run scripts" (`browser_card_ask.trust_label`, naming the `js` the `act` grant also lifts, `_trust_host`: never in a Dashboard card's turn, when an operator `hooks.confirm_tools` pattern names the `browser` tool, or on a strict-hidden re-card), which runs the call like Allow and, only once the step ran (`ok`, and not the popup recovery's `popup_closed` answer), past the tab's re-check on that host (any refusal or error, `trust_scope_changed` included, stores nothing), stores the Trust menu's own `act` grant for the session with a `browser_card:trust_site` SEL row (`browser_card_ask.grant_site`), so it asks on the default spec too, except in a session Trust or a live YOLO answers for (`browser_card_ask.trusts_all_tools`, the `js` row below; the op then gets `OpContext.upload_strict`, so a strict-tier hidden path still answers `needs_card` and goes on the card) and where the caller's slot (never an app's slot) holds a live `act` site grant for the host the chat is on (`browser_card_ask.approved_host`): that grant covers it, the route hands that host down to the op, which re-reads the bound tab's host before the files go (`trust_scope_changed`), and the op answers `needs_card` for a strict-tier hidden path (`OpContext.upload_strict`, the one flag the op reads for every upload with no card), which the route turns into the person's card, whose Allow says the file is in a folder the sandbox hides so it asks whatever the person trusted (`browser_card_ask.HIDDEN_NOTICE`), so the grant never covers those folders and never strands the call either. The route decides from the caller's session key and slot, not `browser_host_trust._eligible`: a subagent or a native child posting under the chat's own key acts on the chat's own tab, the page the grant names, and the host re-check holds it there |
| `screenshot` | writes a PNG under the screenshot directory below and returns its absolute path. `inline: true` is the `browser` tool's own option, ignored by the gateway: after the op succeeds, `mcp_tools/browser.py` reads that file back with `hooks.safe_read_file_bytes_nolink`: only a regular file whose real path is inside the screenshot directory, the directory spelled literally (its parent resolved) so one replaced by a link fails the pin, because the agent's sandbox can write it while the shim runs outside it. It fits the image to the inline-image budget (`imaging.downscale_image_block`) and answers with a `validation.TextWithImage`, so one image block follows the path text, on the direct answer and after a hand-back alike; a file it cannot read or fit leaves the path text with a warning, and so does an `inline` other than true, false or null (null reads as absent). Without `inline` the answer is the path text alone |
| `tabs` | lists, switches and closes `relay.agent_targets()` only, the popups the caller's tabs opened included (`browser_harness/tabs_op.py`). `close` runs the `close_tab` helper; when it closed the tab the daemon was on, the daemon moves to the newest other agent tab, or to a new blank one when none is left, and the answer names it as `current` |
| `dialog` | reports the page's open JavaScript dialog (kind, text, default answer) and, with `action` `accept` or `dismiss`, answers it (`text` goes to a prompt on accept only) |
| `ask` | a quick ask the person answers on the live card; served by the route (`dashboard/handlers/browser_ask.run_ask`), and `run_op` refuses it |
| `reflex` | a loop of the ops above over a closed move set, judged by the decision seam, in `step`, `realtime` or `virtual_time` mode; `not_available` when it is off ("The fast loop" below) |
| `js`, `cdp`, `http_get` | Harness's own helpers, called as they are (`browser_harness/raw_ops.py`, reached from `ops.py` by a call-time import; the owner's decision `docs/decisions/2026-11-19-the-browser-tool-runs-harness-js-cdp-and-http-get.md`). `js {expression, target_id?}` evaluates the expression in the bound tab, or in `target_id`, which must be one of the caller's tabs (`agent_targets`) or an out-of-process iframe whose `Target.getTargets` `parentId` chain reaches one of them (`raw_ops._frames_of`) and that is still in the browser, else `not_agent_tab`; that target's own URL must pass the navigate gate (empty or `about:blank` passes), before the script and again after it (a value read from a target that moved is withheld), else `url_blocked`, since the committed-URL checks judge only the bound tab and a background tab or popup can have moved; `bad_expression` past `TEXT_CAP`; a current-tab script approved for one host (a site grant, or its card) starts with a check of `(this||window).location.host` (`raw_ops._js_on_host`; not of a bare `location`, which a script with a top-level `return` may declare for itself), so a page that moves after the route's own re-check still runs nothing and answers `trust_scope_changed`. `cdp {method, params?}` sends one `Domain.method` (`bad_method`) on the bound tab's session: it takes no session id (`session_id` or `params.sessionId` is `not_agent_tab`, since no ledger says whose tab a session is on), a `params.targetId` must be one of the caller's tabs (`not_agent_tab`), a `params.browserContextId` that another chat holds as its own browser context (`browser.isolation: per_session`; `OpContext.other_contexts`, the relay's `session_context_ids` without the caller's own `session_context`) is `not_agent_tab` too and writes one SEL row of outcome `denied` (`method=` and `code=not_agent_tab`, never the id or the params), while the caller's own context, an id no chat holds and a command with no id are sent as written, and `params` may not carry the helper's own argument names (`bad_params`); a method that hands the browser a path on this computer (`DOM.setFileInputFiles`, `Input.dispatchDragEvent`, `Network.loadNetworkResource`, `Page.setDownloadBehavior`, `Browser.setDownloadBehavior`, and the tunnels `Target.sendMessageToTarget` and `Target.exposeDevToolsProtocol`, whose inner commands this list never sees) is `local_path`, since the browser runs outside the agent's sandbox and `upload` is the checked way to give a page a file. `http_get {url, headers?, timeout?}` fetches a public http(s) URL with no browser and answers a redirect as `{status, location}` without following it: the navigate gate reads its `url` in the shim and the route (`browser_sites.browser_call_url`, so an app slot's sites hold it too) and `ctx.url_allowed` once more (`url_blocked`); at most 32 headers with no line break (`bad_headers`); `timeout` is capped at 15 s, under the route's 20 s budget. All three are acting ops (`op_classes._ACT_OPS`), so the shim's hand-back wait holds them and a site's `read` grant never covers them. `js`, `cdp` and `http_get` ask a person on their own card every call, whatever the agent's spec auto-approves, except in a session Trust or a live YOLO answers for (`browser_card_ask.trusts_all_tools`, which reads what the permission path reads: a person's dashboard slot's `_slot_is_trusted` and `is_yolo_active` with `yolo_reaches`, and for a sub-agent run, a workflow's step and a cron run what `dashboard/answering_mode.py` says answers for it (a cron run's own mode through `cron_service/run_mode.py`, or the gateway's YOLO, whoever made the job), and neither for a run an app started itself; the owner's decisions `docs/decisions/2026-12-07-browser-steps-need-no-card-under-yolo-or-trust-all-tools.md` and `docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`), and `js` also in the current tab of a host that slot holds an `act` grant for (`browser_card_ask.site_grant_host`, re-checked against the bound tab's real host, `trust_scope_changed`), never on an app's slot or in a Dashboard card's turn (`card_send.card_turn_seen`, the turn's live mark or the request's arrival mark, as the permission path's `_card_turn`) (the owner's decision `docs/decisions/2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md`). A current-tab `js` card on a person's slot, where the Trust menu would offer one (`browser_card_ask._trust_host`: not in a Dashboard card's turn, not when an operator `hooks.confirm_tools` pattern names the `browser` tool, not on an app's slot), offers the same third choice the `upload` card does (`trust_label`, with `trust_notice(host, "js")` under it), which runs the script like Allow and, once it ran past the tab's re-check on that host, stores the same `act` grant (`approved_trust_host`, `grant_site`; owner decision 2026-12-11). A `js` that names a `target_id`, `cdp` and `http_get` never offer it. The op route opens an Allow / Deny agent ask on the caller's dashboard slot and answers `needs_approval` with its `ask_id`, the tool parks on that ask (`mcp_tools/browser._CardWait`) and posts the call again with `approval`, and the route runs it only on an Allow given for that same session and call digest, spending the answer (`dashboard/handlers/browser_card_ask.py`; `approval_mismatch`, `not_allowed`; `needs_person` with no dashboard slot or window (a Task Runner result chat `task-review-<token>` and a workflow result tab `workflow-<run>` are refused here on purpose, since whether a result tab may raise this approval card is the owner's decision), or for a Crew Mode worker; a sub-agent run (spawn_run, spawn_sub_agents or an app's) that neither mode answers for, whose `subagent:` key has no slot, is told to report the step to whoever started it, `browser_card_ask.RUN_TEXT`). A message the person types in chat while the card waits retires it (`composer`, or `queued` when the message waits for the turn to end): that is not a Deny, nothing is run, and the tool tells the agent the person replied in chat, to read the message and call the step again for a new card (`mcp_tools/browser._CHAT_REPLY_TEXT`), the same split `ask_question` makes. The same holds for an `upload` card. The card draws no answer box: its question carries `choicesOnly` (`browser_card_ask.CHOICES_ONLY`), which only the gateway sets, since `validate_ask_user_question` rebuilds an agent's own `ask_question` payload without it, and `QuestionCard` then draws no text input and drops a restored draft's words. The desktop agent's panel (`CompactQuestionCard`) shows each choice with a round mark and, in place of its description, its `short`: one sentence under Allow and nothing under the trust choice, so that all are in sight in its small window. It draws no Dismiss there, since Deny says no. Words posted to the ask some other way (an older tab, an app, a direct answer post) run nothing either: `take_approval` refuses them `typed_answer` with the words in `answer` (any pick that is not Allow, the site-trust choice or Deny), and the tool hands the agent those words instead of a Deny (`mcp_tools/browser._typed_answer`, `_TYPED_ANSWER_TEXT`), so typed text never runs a step or stores a site grant. The card shows the whole call (the script, the method and its params, or the address with its query and headers), refused past `SHOWN_MAX` (20,200 characters: the longest `js` script and the words before it; the card scrolls and keeps the line breaks; `too_long_for_card`). The answer route takes a question that long for such a card alone (`ask_question._is_step_card`), and the remote inbox offers a one-tap Allow for a step only when its title there is the whole call: at most 280 characters, one line, no hidden character. Every other step is answered in the card. The choices stay in sight: the call's box gives way to them and scrolls inside itself. Five lines or more in a row with nothing on them, not even a space, are drawn as one marked row with their number, so what follows stands right below it; the text, and a copy of it, keeps every line. While the box, or the pane around the card, hides any of the call, the line under it says how many lines follow, and "Show more" gives the box more height ("Show less" takes it back); the opened box can still be shorter than the call, so the count stays. Opened in the chat, the box takes the room the choices leave; opened on the desktop panel's small card, it takes the card's height, and the choices are reached by scrolling the card. A window too low for the box and the choices keeps the chat card at a readable height and scrolls it as a whole, down to its buttons (`ExactCommand.StepScript`, on the box a tool approval shows its command in). The Allow choice says what the step can do (Security, "Agent runs its own script or CDP command"), and no site grant names `cdp` or `http_get` (`op_classes.card_only`), nor a `js` that names a `target_id`. Each writes one SEL `api_access` row (`operation=browser.<op>`, outcome `invoked`; `method=` for `cdp`, `url=` cut to scheme, host and path for `http_get`), never the expression, params, headers or result. The result is `{result}`: JSON text (a string as it is) with every cookie value masked (`raw_ops._mask_cookies`: a `name`/`value` object carrying `domain` and `path`, a `name`/`value` object in a `cookies` list, a `Cookie` or `Set-Cookie` header value under that key or in a `{name, value}` header entry (a `Set-Cookie` keeps an empty first value and its `Domain`, `Path`, `Expires`, `Max-Age`, `SameSite` and `Priority` values unless one holds `=`), and, when the call's own expression or params name `cookie`, every string except, in a `cdp` response only, the protocol ids at its top level, `type`, `subtype`, `className` and `objectId` of its top-level `result`, `object` and `exceptionDetails.exception`, and the name, domain and path fields of its top-level `cookies` records, read as `document.cookie` with each `;` entry's value masked, a nameless or bare-padded (`abc=`) entry whole; any other `name=value` text, such as a form body or a query, is kept; a walk that raises withholds the whole result as `raw_ops.MASK_FAILED`), redacted for credentials and exfiltration URLs and fence-neutralized whole, then cut at `READ_CONTENT_CAP`, with `truncated` and `total` past it; the shim puts it between the untrusted-page fences. A `js` or `cdp` reply past Harness's own 64 KiB IPC line fails as Harness's error. The pre- and post-op committed-URL checks below run as for any op, so a `cdp` `Page.navigate` that lands off the gate is blanked |
| `iframe_target` | `{url_substr}` (`browser_harness/raw_ops.py`): Harness's `iframe_target`, held to the caller. It lists the browser's targets with `Target.getTargets` (through the worker's `cdp` helper) and answers the first `iframe` target whose URL contains `url_substr` and whose `parentId` chain, through other iframes, reaches one of the caller's tabs (`agent_targets`): `{target_id, url}` (the URL cut to scheme, host and path), or `target_id: null`. A frame of the person's own tabs is never answered, nor a frame whose URL the navigate gate refuses. A same-site frame has no target of its own (the snapshot's frame refs reach it). A read op (`op_classes.READ_ONLY_OPS`); `bad_url_substr` past 2,048 characters |
| `set_appearance`, `resize` | `{scheme: light \| dark \| reset}` and `{width, height}` or `{reset: true}` (`browser_harness/emulation.py`; the owner's decision `docs/decisions/2026-11-23-the-browser-tool-sets-dark-mode-and-viewport-size.md`). `set_appearance` sets `prefers-color-scheme` with `Emulation.setEmulatedMedia` (`reset` sends no features); `resize` sets the viewport in CSS pixels with `Emulation.setDeviceMetricsOverride` (`deviceScaleFactor` 0, `mobile` false), width 320 to 3,840 and height 240 to 2,160 whole numbers, and `reset` alone sends `Emulation.clearDeviceMetricsOverride` (`bad_scheme`, `bad_size`). The bound tab (`current_tab`) must be in `agent_targets`, else `not_agent_tab`. Neither goes through Harness: Chrome keeps an Emulation override per CDP session and a reset from another session leaves it (checked on Chromium 154), and Harness attaches a new session on every `switch_tab` without detaching the old one, so the route's `OpContext.emulate` sends on the relay's own session of the tab (`CdpRelay.emulate`, through `_GatedRelay`, which asks the ceiling first), the one every set and reset of that tab share. Closing the tab, which a chat's end does, drops every override with that session; the person's own tabs have no such session. Host class `read` (`op_classes._OPEN_OPS`, beside `scroll`): they press, type and send nothing, but the page's own script may react, so they are not `READ_ONLY_OPS` and the hand-back wait holds them. Not in `_PAGE_TARGETED_OPS`: they name no ref or point, so after a popup they run on the new tab like `navigate` |

**Who reads an `upload`'s files.** The gateway runs outside the chat's sandbox, so the
chat's own side reads them. `upload.pack` expands the entries, reads each file in pieces
and seals them, with a list of what they are, into one file in `<data home>/mcp_spill/`
(`browser_harness/upload_copy.py`).

- A `kirocrew-core` the chat runs for itself packs in the tool. For a shared one, the
  chat's stub does it in a short-lived child before it forwards the call
  ([mcp](../../architecture/mcp.md), "Files a call names").
- The seal is AES-GCM under a key made from a random token drawn for the call. The token
  travels with the op (`upload_copy.COPY_ARG`) and is never written to disk. The route
  takes it out of the arguments first, so no card, digest or recording holds it. An
  Allow sends a copy only when it holds the files its card listed, each at the same size.
- The copy's name starts with a dot, so a pattern on `mcp_spill/` never picks one.
- The chat's side reads nothing for a call whose arguments the tool refuses.
- No side holds a whole file in memory. The 200 MiB cap is the one above. The copy is a
  second one on disk while the call runs.
- The list is the chat's word. The gateway bounds its counts and sizes, refuses a name
  that would leave its staging folder, asks the policy of every path the chat looked at,
  and uses no staged file unless the seal holds.
- A file the chat cannot open is refused with the chat's own reason. The exception is a
  file in a folder the strict sandbox hides: it goes on the person's card as before, and
  the gateway reads it once the person allows it, and only from such a folder. The list
  also carries the real path of each file the chat opened, and one in such a folder is
  owed the card whatever name it was asked for by.
- With no usable copy the op answers `not_copied` and opens nothing.
- The tool removes the copy when the call ends, a parked one included. The cleanup of
  `mcp_spill/` removes one whose call never ended after 24 hours.

**An `upload` into a cross-origin frame.** With `via: input`, a frame ref (`f<n>e<n>`) names a
`[file]` field in a frame from another site. The files are then for that frame's site and not
for the page around it.

- `upload.frame_of` reads the frame's address before the card. The route keeps it in
  `OpContext.upload_frame`, and everything that asks "which site" uses its host: the site
  grant (`site_grant_host`), the host the card offers to trust, and the host an Allow counts
  for. An `act` grant on the page around the frame does not cover the frame. The card's last
  line says `To <host>, in a frame of the page`.
- A harness that asks before each step gets its card before the route runs, where nothing can
  wait for the browser. That card's site is the frame's address as the last snapshot read it
  (`FrameRegistry.seen`, `browser_host_trust.page_url_for`), and the route compares an approval
  that rested on it with the frame's address now (`recheck`).
- The path checks, the size and count limits and the staged copy are those of any `upload`.
- `upload._give_frame` gives the field the copy on the frame's own session. It holds the field
  first and judges the document that owns it (`upload._refuse_frame`): the host the card or
  grant named (`trust_scope_changed`) and the committed-URL gate with an app's sites
  (`frame_refused`). The frame, loader, origin and path must still match at delivery.
- The browser's record of where a document came from (`CdpRelay._note_document`) can miss one
  that loaded before the relay was on its frame. So a site whose name the gateway
  cannot look up is `frame_refused`, where the tab's own page would be judged by that record.
- Once the field has the files the op waits for nothing more: a takeover that cut such a wait
  short would drop the staged copy, which the form still reads when it is sent.
- Refused before the card, and before the gateway makes a copy (the tool has read the files
  into the chat's own copy by then): `via: chooser` or `via: drop` with a frame ref
  (`bad_ref`), a frame that is gone or that no live stream reads (`ref_stale`), and a frame
  with no http(s) site such as `about:srcdoc` or on a site the browser may not open
  (`frame_refused`). A folder field is refused after the card and before that copy
  (`folder_field_unsupported`: Chrome lists a folder only for the tab in front, and only the
  worker's `set_files` reads that back).
- The frame walker can name fields in its same-origin child documents. A child without an
  address of its own uses its containing document's address and its own frame and loader.

Every op calls `live_hub.step`; `run_op`'s own `in_control` check is the backstop
under the route's fence (the route holds the op until the hand-back, see Takeover).
Before each page read or input and before the card follows a tab, the current URL
passes the same committed-URL gate; a refused link landing is blanked and answers
`redirect_refused`, while an empty `about:blank` recovery tab remains usable.
A refusal is a value (`{ok: false, code}`); a transport
failure is the route's `browser_error`; `timeout` is the route's budget (20 s, 75 s
for the slow ops, each plus the decision hooks' 12 s headroom, and a `navigate`
also plus the 35 s a sign-in completion may take, `budgets.SIGN_IN_WORST_S`; see
Credentials); `browser_busy` is the bounded wait, from arrival, for a free chat
window under `browser.windows.max_open` (`windows.full_text`) and then for this
chat's own earlier op on its window lock (`windows.BUSY_TEXT`), together at most
`LOCK_WAIT_S` (75 s plus the sign-in's 35 s plus the hooks' 12 s headroom); `not_installed` comes from `browsing_available(home)`.
The budgets live in one module (`browser_harness/budgets.py`) that both the route
and the tool shim import: the shim's HTTP timeout is DERIVED as the route's worst
case (browser start + lock wait + credential re-pull + bind + op + the hooks' headroom) plus a margin, so the tool never
reports an op failed while the gateway is still landing it -- a retry of a click
that landed is a double click. The focus checks (`type` and `paste` without a ref,
printable `press_key`) and the frame mask resolve the deepest active element
through open shadow roots (`document.activeElement` is the shadow HOST for a
web-component login form). The
`{{BROWSER_BEGIN}}..{{BROWSER_END}}` section of `config/prompt.md` and every
builtin skill that drove a browser (`web-browse`, `web-verify`, `web-preview`,
`browser-auth`, and the rest) speak only of this tool; `browser-auth` is "take
over to sign in". That section keeps the decision, gate, takeover and ref rules
and an op index naming every op in `ops.OPS` (`test_prompt_compact_contract.py`);
each op's mechanics are the tool's own description, which reaches the model whole
once the tool is loaded (Claude Code 2.1.356 through `ToolSearch`, checked against
a local mock). Claude Code with Tool Search off (`ENABLE_TOOL_SEARCH=false`, which
Kiro Crew never sets) cuts an MCP description at 4,096 characters: the `read`,
`fill`, `upload` and `wait_for` details sit before that cut, and the index keeps
the args of each op whose signature sits past it (`tabs`, `set_appearance`,
`resize`, `js`, `cdp`, `iframe_target`, `http_get`). Three are left out, as the
prompt always left them: `dialog`, whose `dialog_open` refusal names its args
when a dialog holds the page, and `reflex` and `ask`, whose arg tables only the
description holds. The test computes the past-the-cut set from the description,
so an op the description moves past the cut has to join the index.

**What the outline walks.** A `display: contents` wrapper, and a 0 x 0 box that
hides nothing (not `display: none` or `visibility: hidden`, no clipping overflow,
`contain` or clip), are walked through: they emit nothing and each child judges
its own visibility. A password field an ask would refuse has no ref and says why
(`[covered]` or `[not usable yet]`); a text box something lies over keeps its ref
and is marked `[covered]`. A cross-origin iframe is a slot the gateway reads
itself (`browser_harness/frames.py`): an out-of-process one through its child
session, a same-site one Chrome keeps in the tab's process through the tab's
session, in both cases in a fixed isolated world of that frame, and only directly
under the tab and named `f<tag>e<n>`. Before reading a child's outline or acting
on one of its refs, the op applies the same `OpContext.url_allowed` predicate to
the child's current URL. Refused children stay marked unread; a refused frame-ref
action answers `redirect_refused` through the existing blank-tab refusal path, or, in a
session with its own `sites`, a pointer action, selection or upload answers
`site_not_allowed` first and the tab stays (below).
Input that goes by focus is judged the same way (`FrameOps.focused`): the browser names
the frame that holds focus, and its committed URL must pass before anything is asked of it
and again after it answered, whatever session it has and however it was read before, since
a frame can have moved. So `type`, `paste`, `fill`, a printable key and a modified key
answer `focus_in_frame` there, and in a session with its own `sites` a named key does too,
but for Tab and Escape, which leave a field. Where the frame passes and no field in it has
focus, its page takes the keys and `type` answers `no_focus`. A frame nested in another
cross-origin frame is never judged from inside its parent, so focus in one is refused
whatever it shows. A frame in a closed shadow root reads as that root's host to every
script, so a session with its own `sites` asks the browser which frame holds focus, through
closed roots too (`FrameOps.focus_frame`), and the replay keeps the length only of what is
typed there. With no live stream on the tab no frame can be
judged: focus in one is refused, and so is such a session's input while the page holds a
frame its walk does not reach. A page in an `object` or `embed` is asked in every session, since
the page around it cannot tell what is focused in there. A document the parent wrote itself (`about:blank`, `srcdoc`)
has no site and passes. A frame of its page's own origin is read as part of that page, and
still has an address: in a session with its own `sites`, input by focus goes to a document
only where its own URL passes and that of each one around it (below), for a grant can name
one path of a site. An
`object` that shows an image holds no page, so the keys stay the page's own. The check ends
when the answer comes back: a frame that moves in the moment before the input event leaves
the browser is not caught.
**A click, hover, scroll, drag, selection and upload** are judged by where they land, in a
session with its own `sites`. A file drop or picker under a site grant also checks its
destination; other actions in an ordinary session make no extra landing call. One worker
helper, `landing_url`, answers the address, frame id and loader id of the innermost document, and
`_all_allowed` judges each distinct document (`frame_check.py`). The relay then compares both the
loader id and the address with what the browser shows, so a page that took another origin or path while
it was judged is refused too. An initial landing refusal is `site_not_allowed` and no event
is sent. A click or pointer drag is judged before its first event. A file drop also checks its
destination before each drag event. If a later check fails, it stops with `frame_refused`
and cancels the drag without files.
At a *point* (`frame_check.aim`, right before the input; a scroll with no place named for
the middle of the view, a drag for its start and each of its eight moves, in one call and
before the press, and those very points are sent) the browser's own hit test decides,
not what was aimed at: an element of the page over a frame takes the click, a frame at the
middle of an element does too, and the border of a frame is the page's. The point is mapped
through the four corners of a frame's box, so a scaled or turned frame is followed; one
drawn in perspective is refused, and so is a point outside the view. When a page scrolled
while it was asked, it is asked again; one that does not come to rest within about 0.5 s
gets no input. The browser is asked in whole pixels, so there the input
is sent in whole pixels too. For a *ref* (`frame_check.refuse_refs`) every
page is judged: the one that the element shows (a frame, `object` or `embed`), the one it
stands in, and each one around that. This is one rule for all that can scroll: an action,
selection, upload or screenshot by `ref`, text and keys by focus
(`frame_check.focused_field`), and a `scroll` at a point. The browser brings an element or a
caret into view through all the pages around it, and a wheel at the end of a page's range
moves the next one, so in a frame that stands inside a page outside the grant each of them is
refused. The way out: the agent opens the frame's own page in the tab. A click, hover or drag
by coordinate scrolls nothing and is judged by where it lands. A ref takes no geometry, so a
hidden select in a scaled frame works; an element that left its page is `ref_stale`. A drag
between two refs is measured again once both were brought into view, and is `bad_target` when
they are not in view together or the middle of one hits something else, as when the list
around it hides it. The middle of a ref, of a `reflex` step and of the player a media button
clicks is a point of what a pinch leaves in view, as the
points a caller gives are. A `screenshot` of a ref that is refused takes no picture. The files of an `upload` are judged again after they were
copied, and for a file picker by the page its input is in, which need not be the page of the
button: `chooser_files` first answers what opened, its document's loader id included, and sets
nothing. A document its parent
wrote has the address of that parent, not of the tab, and so has the
browser's PDF viewer. A `data:` or `blob:` page has no address a grant can name and is
refused, as for the keyboard. Each address is read after every point was hit, or the ref's
frame was found, since a frame can have moved on; one that goes away at any moment of the
question has no address and is refused, and a ref in it is `ref_stale`. A frame of another process is asked in a session opened for
the call and closed after it, so no live stream is needed. As above, a page that moves a
frame in the moment before the input is not caught.
**A frame that a secret field takes later.** The page around a cross-origin frame is asked
again (`FrameOps.held`): after a snapshot read the frame, whose text is then dropped, and
before and after a `select_option` in it, whose `selected` values are then empty, as they
are when no live view is left to ask.
A frame still loading or attaching reads as unread too, so the snapshot's note
tells the agent to wait for the load and snapshot again before working by
coordinates.

The quick ask's hit test at a field in a
frame passes when the browser's topmost node there is the frame's `<iframe>`, or,
for a same-process frame, a node of that same frame.

**What a step changed.** With `browser.report_changes` on (off by default), a
`click`, `type` or `select_option` result also carries `changes`
(`browser_harness/change_report.py`, reached from `ops.py`): the walker's `glance`
reads the page's own document before and after the step, and `diff` names a new address or
title, dialogs that opened or closed, new alert or status text, fields that failed
validation, and controls that appeared or went away; a JavaScript dialog the step
opened reads `js_dialog`, and `{"no_change_seen": true}` means none moved. Frames are
not compared. The reads around the step are bounded by `budgets.CHANGE_BEFORE_S`
(4 s) and `CHANGE_AFTER_S` (8 s), and while the setting is on the route adds their sum
(`CHANGE_REPORT_S`) to those ops' budget, so a slow read costs the report and never the
step's own answer. The user-facing rules (redaction, length caps, what counts as a
field) are in `src/kiro_crew/docs/browser-control.md`.

### Decision-model help (`browser.step`)

An optional add-on: with no decision model, or with any of its gates closed, every
op runs exactly as the table above says. `browser_harness/decide.py`
(`BrowserDecisions`, set on `OpContext.decisions` by the op route with the caller's
own session key) is the only browser module that reaches the decision seam, and it
imports `kiro_crew.decisions` inside functions only and names no provider: every
request goes through `decisions.gate.decide` and the provider registry
(`docs/system-specs/modules/decisions.md`, section 15, owns the point, its scopes
and its gates). Three uses, and a fourth on `reflex` ("Judged loops and site notes" below):

| Use | Ops | Request | Used when | Otherwise |
|---|---|---|---|---|
| pick | `click`, `hover`, `type`, `select_option` with `target` (a description) and no `ref`/`x`/`y` | one Choice over the outline's refs, each option's words (`role "name"` plus the nearest heading above it) in the state as `pick_options`, never in the question (at most 100, the ones sharing most words with `target`), with Nouls `present`, `error_shown`, `not_found`, `bot_check` | `present > 0.7`, the pick's p >= 0.6, no risk Noul > 0.7: the op runs on that ref and the result carries `picked`: the `ref` and the element's first characters as the page wrote them, so two links that start alike differ by `ref` only | refused `needs_ref` |
| verify | `click`, `type`, `navigate` that succeeded | before/after outlines, or before/after screenshots with the image scope; Nouls `as_expected`, `changed`, `error_shown` | any valid answer: the result carries `verify` `{as_expected, changed, error_shown: yes/no/unsure, by: outline/screenshot}` | the result is today's, byte for byte |
| box | `click`, `hover` whose pick found no control (`present < 0.3`) on a page with a visible `<canvas>` (`canvasRects`) | one screenshot, Noul `present` + Box `where` | `present > 0.7`, confidence >= 0.6 and the box centre inside a canvas: the op runs on that pixel | refused `needs_ref` |

The outline a request carries (`decide._snapshot`) is cut to `TEXT_CAP` (20,000)
characters by `credential_cut.cut_head` ([decisions](decisions.md)): page text is not
redacted, and a cut at whole lines can part a credential from the line that names it.

**No request hides a key from the gate.** The gate reads some keys only at the start of a
line or after a command word that starts one (`docker login -p ...`). A request is JSON, so
a quote stands before each text, and a name also goes inside `button "..."` or an option:
each hides such a key, and the request passes with the key in it. Two places decide it for
every browser request, with one helper (`credential_cut.without_unread_keys`), which asks
the gate's own scan about the text in the forms it is sent in and replaces by `…` each key
that one of them hides. `frames.cut_text` does it for an element's name, value and option
label and the page title, before any label, option, outline line, risk move or judge step
is built from them. `decide._ask`, which every request of the module goes through, does it
for every string of the state: the visible text, `read` answers, grid cells, the goal, the
facts and the kept notes. It reads the names of a mapping too, since the agent names its own
`read` answers: one that holds such a key is `name_<i>` in the request, a name no other entry
has, and the agent's result keeps the name it gave. A key the scan still reads stays, and
refuses the request. All of it runs off the event loop.

**What a page read costs.** A page can have 1,500 names of 1,144 characters, so only what a
request can hold is scanned. The outline is built from the first nodes until it is full. The
100 options of a pick are chosen from the whole page by its own words, in this process, and
then those names are scanned. Short names are scanned as one text. A long name is decided from
its first 120 characters and 64 more: the detector's own stream says when nothing there can
still become a key, and the rest of the name is then not read. Only a name with a hit, or one
left open, is read whole. A name the page repeats is read once. `frames.cut_text` spends at
most `SCAN_CHARS` (600,000 characters given to the detector) on one page read; a name past
that is `…` in the request, never sent unread, and the pick runs on the others.

The page script folds each run of white space in an element's name to one space, and the
browser does the same to an option's label and the page title. Some keys are read only at
the start of a line: a line of a diff (`+AWS_SECRET_ACCESS_KEY=...`) and an entry of a YAML
file (`password: ...`). `frames.cut_text` is the one place where page text becomes request
text, so it reads each `name`, `label`, `value` and `title` again with a space read as a
line break, and replaces by `…` each key only that reading finds
(`credential_cut.without_folded_keys`). It reads twice: with every space a break, and with
a break only before a word that ends in `:`, so a label keeps its value beside it. The
second reading takes a value only when it has a run of 8 or more letters and digits with
both in it, since "Sign in password: see-the-handbook" reads as a YAML entry too. So one
shape is still sent: a YAML entry after other words of a name, with a value that has no
such run. The agent's own results keep the name as the page wrote it.

A `target` with no hook to resolve it (`OpContext.decisions` unset, or every gate
closed) is refused `needs_ref` without touching the page, so the agent is told to
pass a `ref` rather than having text typed into whatever holds focus.

A provider that typically answers after the 500 ms text wait (its declared
`latency_ms` above it, read through `decide.capabilities`; a local preset declares
its own measured median where that is slower, `decisions.md` section 16) is not
asked for a pick or a check either: the op takes a timeout's path at once, with no
outline read and no request. `reflex` still runs, its wait sized from the same
figure.

Cost when off: no network, no governance probe and no page call. Only the ops above
pay one keystone read off the event loop (`gate.is_enabled`), and none when the
configured provider is `none`. Each request is capped at 500 ms (text) or 800 ms
(image), and by `provider.timeout_ms`; the hook's own page work is bounded too
(everything before the op -- outline, pick, canvas locator, before-frame -- 6 s,
one frame with its two checks 3 s, the whole check after the op 6 s), and past any of them the op's own result is returned as it is. The
route adds their sum (`budgets.DECISION_HEADROOM_S`, 12 s) to every op's budget, and
the lock wait and the shim's derived timeouts include it, so a slow hook never eats
into the op's own time and a finished op is never reported as a timeout. It all
runs under the op lock, so these caps are also the longest it holds the lock.

What leaves: the `target`, the page title and the walker's outline (without what a
field marked secret holds, by the walker's rule above, which can miss a field the page
does not mark; no cookies, no URL), scrubbed by the gate. A screenshot under the `browser_images` scope -- on by default once consent
stands, off for an explicit no, and off until the owner says yes when the consent
is bound to a `sagemaker://` endpoint -- and only to a provider that declares images: taken with `max_dim` 1568 into the hidden IPC leaf (the screenshot directory when
no leaf is configured), read and deleted at once, never sent while the walker's `passwordBoxes` is not 0 --
the live view's mask rule (any `input[type=password]` with a box, open shadow roots
included) plus same-origin frame documents and any filled field the walker treats
as secret, and a page whose roots nest past 8 levels counts as holding one -- or while the person holds the browser (`ctx.in_control`). Both are
checked before AND after the capture, and a frame that fails the second check is
discarded. A cross-origin frame cannot be read, as for the live view; a password
input renders as bullets there too. When a frame cannot be taken the step check
falls back to the outlines. The box is scaled by the viewport size `canvasRects`
returns with the canvas boxes, so it lands in the CSS pixels `click` uses. Tests:
`test/test_browser_decisions.py`.

#### The fast loop (`reflex`)

`reflex` is one op that runs many actions with no LLM turn between them
(`browser_harness/reflex.py`, with `reflex_space.py` for the action space and
`reflex_realtime.py` for the timed modes, reached from `ops.py` by a call-time
import). Each decision is ONE request built and sent by `decide.reflex_step`, so
`decide.py` stays the only browser module that reaches the seam, and it speaks
only the seam's own question types. The agent gives a `goal` and a CLOSED move
set: `keys` (named keys or single characters), `drag` (`"eA>eB"` or
`"x,y>x,y"`), `scroll: true`, `type` (`"eN=value"`), and `targets` -- the
operations (`click`, `hover`, `type`, `select`) whose target the model picks from
the page's own element table, limited to `click` refs when those are named and,
for `type`, filled only with `values`.

| Part | What the code does | What the model answers |
|---|---|---|
| Observation | ONE walker call, `observe(opts)`: the indexed element table (visible, enabled, in-viewport controls with role, name, current value, checked/selected/expanded state, select options, each with its ref and a guard -- a hash of the element, its name and value whole (past what the table shows of them too), its state, and its row/form/dialog text), the visible text, declarative `read` probes (`name=css@text\|value\|checked\|box\|count\|attr:NAME`, at most 16, 4 KB, a password or secret-named field reads as null; no script), a mutation counter, an animation-frame counter and a fingerprint, all limited to `region` when given. `grid` (+ `grid_items`) adds the cells read by `cells(selector)`. `see: true` adds a masked frame under `browser_images` with the frame rules above | -- |
| Request | one per decision, `extra.kind = "reflex"`: Choice `operation` over the moves offered (key presses, scrolls, drags, bound typing, WAIT, and one option per targeted operation); per targeted operation a speculative Choice `<op>_target` over the elements that operation fits (a select's options as `eN:i`), at most 100 options in page order, counting only the options offered (a risky or withdrawn one takes no room), a dropdown that still does not fit skipped whole; Choice `value` over `values` (at most 20) when there are several, so with at most 40 moves a request carries at most 465 options, within Laya's 512; Nouls `done`, `stuck`, `off_path`, the agent's `until_noul`, and `risk_i` for at most 8 moves not yet judged. Page words (target option words, risk move labels) ride the fenced state as `target_options` and `risk_moves`; the questions name them by key only | the judgments |
| Use | only the target head matching the picked operation is read; the others are discarded unread, so a target never meets an operation it does not fit | -- |
| Executor | before input the walker's `check(ref, kind, guard)` re-reads the target: the same guard, enabled, visible, inside the viewport, not covered at its centre (`elementFromPoint`), editable and not secret for typing, the option still offered for a select. A failed check drops that answer (`stale`) and nothing is input. Typing replaces the field's text (`selectText`, then the `type` op). The model's answer is never a selector, a coordinate or script | -- |
| Settle | after an action, two animation frames (at most 50 ms), or after typing into a combobox until its suggestions show (at most 200 ms); `settle_ms` overrides | -- |
| Stop | `done`/`stuck`/`off_path`/`until` above 0.7; a move whose risk is at least 0.5 is not offered, and a pick of one stops with `risk` and a `handoff`; a picked move not yet judged is judged by the next request before it may run; `until_text` or `until_url`; `max_steps` (applied actions, default 60, at most 300), `max_seconds` (default 20, at most 45), `max_decisions` (requests, default 600, at most 2000); a takeover (`in_control`, before each read and each action); nothing left to offer (`no_actions_left`) | -- |
| Risk by code | arrows, Tab, Escape, Home, End, the page keys, scrolls, hover and typing (a replaced value) are judged safe by code and never asked about | -- |
| Values | every value to type must appear verbatim in the goal, a fact or the page (text and element names and values), read once before the loop; the goal and the facts are searched whole, as the agent gave them, though a request holds them cut, else `bad_value` before anything runs | never writes text |
| Cuts | `goal` and each fact at 500 characters, `until_noul` at 300 and a Move label or a Choice option (`reflex_space.describe`) at 240 are cut by `credential_cut.cut_head`, which parts no credential ([decisions](decisions.md)). A value over 200 characters is never cut: the call is refused `bad_value` ("each of `values` is at most 200 characters"), since a cut value is not the one meant and its ellipsis can be on the page, which would let it be typed. A `read` name over 40 characters (in the flat form `name=css@prop` too) is replaced by the first `r<i>` no other probe has, so two long names cannot become one and none takes a name the agent gave. A grid cell longer than 16 characters is sent as its first words, cut by `cut_head`, or as the ellipsis alone where that keeps nothing. The walker reads at most 40 characters of a cell, so one that reaches 40 may hold the start of a key and is the ellipsis alone too. An occupied cell is never sent as `""`, which is an empty slot. The fingerprint is taken from the cells as read, so a press that changes one is still a change. The page cannot run the credential detector, so the walker never cuts an element name, a field value, an option label, a frame title (120 characters each), the visible text (3,000) or a `read` answer (200) itself: a longer one is sent as `cutHead`, the text up to its cap, and `cutAfter`, the 1,024 characters after it (`cut` in `snapshot_walker.js`; the detector's `stream.CONTEXT`). Every walker answer, the top document's and a cross-origin frame's, passes `frames.walker_answer`, which cuts each such field and drops `cutAfter`: that text is read to find keys and never sent, also where a key replaced before the cut makes the field shorter. A cap that falls inside a surrogate pair leaves half of it on each side; the two are joined again before the cut (`credential_cut.rejoined`), and the pair is not kept. The keys of a `read` answer are the agent's own names, so each answer in it is decoded for itself, whatever its name. A caller that also shows the text to the agent asks for `frames.LongText` instead: not a string, and the ellipsis alone when it is rendered as it is, it becomes text through `cut_text` for a request (which also reads a folded name again, as above) or `shown_text` for the agent. So the agent's own `snapshot`, the `reflex` result (`state`, `recent`, `actions`, the handoff), a pick's `picked` and the live card keep the first characters of a long text as the page wrote them, and the local check that a value is on the page looks through all the walker sent (`whole_text`); nothing of that is in a request. The `cutAfter` texts of one call take at most 1,500,000 bytes as JSON escapes them (6 for each character past ASCII), so the reply stays under the worker's 4 MiB. Only a text the reply holds takes from that: a container the outline does not list is not named. A field whose text does not fit comes without one, and a request holds the ellipsis alone for it. Measured on a page of 1,500 links with Chinese names, 1,388 fit at 300 characters a name, 520 at 600 and 244 at 1,144 or more; in English all fit up to 600 characters, and 1,464 at 1,144 or more. Every cut text ends in an ellipsis, and a run of printable ASCII with no space that crosses the cap (a long URL) comes out as the ellipsis alone. The fingerprint counts the text after a cut too, and a risk answer is kept only while the walker's hash of the element's uncut words (`w`) is the same, since two long names can read the same in a label. The size of a `read` answer counts the text up to the cap | -- |
| Landing | after every action the href goes through `url_allowed`; a refused one moves the tab to `about:blank` and stops with `redirect_refused` | -- |

Three modes, one op:

| `mode` | Loop | For |
|---|---|---|
| `step` (default) | observe, decide, act, settle; a move whose state did not change the fingerprint is withdrawn until the state changes; WAIT only with `wait: true` (100 ms) | forms, menus, grids |
| `realtime` | a question every `tick_ms` (at least 50) without waiting, at most `max_in_flight` (default 6, never more than the provider declares) in flight. After an applied action every question asked before it is `superseded` (with `supersede: "change"`, also every one asked before the mutation counter moved); a WAIT supersedes nothing. With `lead` the state carries `lead_ms`, the recent p90 round trip, and an answer that lands sooner waits until then; a late one is used when it lands. After an applied action the loop settles (two frames) and asks again at once. Superseded answers are counted, never put on the card | pages that move on their own |
| `virtual_time` | hold the page (`page_clock` `hold`: a break on its next timer or animation-frame callback), read it and decide, let it run (`run`), act, run `step_ms` (default 50); `release` in a `finally`, so a takeover's cancellation lets the page go | a moving page with a slow or one-at-a-time model |

The loop reads the provider's capabilities (`decide.capabilities`, which is
`gate.capabilities`), never its name: a provider that takes one request at a time
runs `realtime` as `virtual_time`, one with no image support runs `see` on state
only, and a slow one gets a per-call ceiling of three times its declared latency
(a local preset's own median where that is slower; still clamped by the gate).
Each is said in `notes`. The timed modes open the provider's connection first
(`decide.warm`, which is `gate.warm`).

`virtual_time` is not CDP virtual time. Chromium's `Emulation.setVirtualTimePolicy`
cannot be handed back: `advance` without a budget fast-forwards an idle page
(measured: about 9,000 s of page time in 0.5 s), `pause` leaves the tab frozen with
navigation hung, and detaching the session does not undo it; and it does not stop
animation frames. A bare `Debugger.pause` is no better: on an idle page it lands in
the next script, which is the walker's own call, and that call never returns. The
callback breakpoints (`EventBreakpoints.setInstrumentationBreakpoint` for
`requestAnimationFrame.callback`, `setTimeout.callback`, `setInterval.callback`)
stop timers and frames, leave the walker able to read the page, and are undone by
removing them and resuming. What a hold does not stop: CSS animations and
transitions, network callbacks, and the page's wall clock (`performance.now`,
`Date`, frame timestamps), so a page integrating unclamped elapsed time sees each
hold as one long frame; most animation loops clamp their frame step. A held page
drops input, so the page runs before the input and the target check happens after
that. A tab whose browser refuses the hold runs the call as `step` and says so; the
extension-attached user Chrome cannot open a CDP session at all, so
`virtual_time` is measured on Kiro's Chromium only.

The result is a summary: `stop`, `mode`, `steps`, `moves`, `recent` (last 20),
`actions` (count per label), `decisions`, `decision_ms_avg`, `seconds`, `rate`
(moves per second), `see`, `notes`, the final `state` (the grid, the reads, or the
text cut to 1,500 characters) and, in `realtime`, `applied`, `waits`,
`superseded`, `stale`, `unjudged`, `in_flight_max`, `in_flight_cap`,
`rtt_p50_ms`, `lead_ms` and `held_ms_avg`. Each APPLIED action is one live-card
step labelled `Reflex <n>: <label> (<rate>/s)`, and the loop ends with
`Reflex <stop>: <moves> moves, <rate>/s`; no new field is added to the step
payload.

Off is free: with no hooks, a closed gate (the same probe as the hooks above), or a
first decision that fails (in `realtime`, three with none answered), the op answers
`not_available` before it has touched the page and with no provider call when gated
off; a later failure ends the loop with `decision_unavailable` (in `realtime`, ten
in a row) and the summary. `reflex` is in `SLOW_OPS`, so its route budget (75 s
plus the decision headroom) covers the 45 s ceiling and the loop always ends with
its own summary. It holds the gateway op lock for its whole run, like any op.

The element table, the guard, the occlusion re-check, the combobox settle and the
operation-plus-target heads follow browser-use/jev-ultrafast (MIT); the pipelined
clock, supersession and held early answers follow hosseintoussi/jev-flappy-bird
(MIT). Neither is a dependency; see `NOTICE`. Tests:
`test/test_browser_reflex.py`, `test/test_browser_reflex_realtime.py`.

#### Judged loops and site notes (`browser.task_judge`)

Off by default (`browser.task_judge`), and with it on still only where the point is
armed: with either closed nothing below sends a request, reads a page or touches a
file. `browser_harness/judge.py` owns it; its one request is built and sent by
`decide.judge_run`, so `decide.py` stays the only browser module that reaches the
seam. It follows browser-use's run judge (browser-use/browser-use, MIT): its verdict,
failure reason, bot-block and prompt-injection labels and its five gotchas; neither
its prompt nor its code is used.

| Part | What happens |
|---|---|
| When | once, after a `reflex` loop ended with its summary, unless it ended `redirect_refused` or `user_in_control`, under the URL gate and the takeover check again; a `not_available` loop is not judged |
| Request | one, `extra.kind = "judge"` with the stop and the step count: Nouls `success`, `bot_block`, `told_how_to_answer` about the final page, Choice `failure` over `element_missing`, `error_shown`, `not_found`, `sign_in_required`, `bot_block`, `no_progress`, `other` and `none` (with their criteria), and one `lesson_<i>` Noul per step for the last 12 steps. State: the goal, the final title and outline, the page's visible text as the loop's `observe` reads it (the outline names controls and headings only), cut to 4,000 characters with the rest scanned by the gate and never sent, the stop word, the steps (`s<i>`: the move's label cut to 160 characters by `credential_cut.cut_head`, `-> ok`, `no_change` or the refusal code), and the notes earlier runs kept. The outline is the one a browser decision carries (`decide._snapshot`). With the loop's image scope the masked final frame goes along, under every frame rule above. The page words ride the fenced state; the questions name them by key |
| Verdict | code, from the answers: `told_how_to_answer` above 0.3 is `unsure` and keeps no note, with `injection: true` above 0.7; else `bot_block` above 0.7 is `bot_block`; else `success` above 0.7 is `success` unless the loop stopped `stuck`, `off_path` or `risk`; else `success` below 0.3 is `failure` with the Choice's reason when its p is at least 0.6 (otherwise `other`); else `unsure`. The result gains `judge` `{verdict, failure_reason, bot_block, injection, notes, kept, by}`; nothing else in it changes |
| Notes | at most 5 per site: the fixed line for a `bot_block`, `sign_in_required` or `not_found` ending, then the steps whose lesson Noul is above 0.7 and that ran on the final page's site (each step records the site the page was on), highest first, each as `<label> ran`, `<label> ran, but the page did not change` or `<label> was refused (<code>)`, where the label is the move's own with the element named by `reflex_space.note_words` (`Move.note`): a control that holds a value (a field, a dropdown, anything with a value or the `type` op) by its role alone, since its accessible name can fall back to what it holds, and any other element by its role and name. Never model text (the model answers only typed questions) and never the goal. Each line goes through `change_report.clean` (control characters, the credential and exfiltration-URL redactor, split tokens), then loses field values, e-mail addresses, links, runs of six or more digits, token-like strings of 24 or more characters and element refs, and is cut to 120 characters by `credential_cut.cut_head`, since a note goes out again with later requests |
| Store | one JSON file per memory store and site (`host` or `host:port`, the file named by the first 32 hex of the SHA-256 of the store name and the host) under `<home>/browser-harness-ipc/site-notes/`, inside the hidden IPC leaf, so no sandboxed process reads or writes it; owner-only, written atomically under one lock, newest first, deduplicated, at most 5 notes and 200 sites (the oldest file dropped first), a file over 16 KB or a link read as no notes |
| Memory mode and store | the op route resolves the calling chat's memory mode and memory store (`judge.notes_scope`, through `resolve_session_memory_mode` and the session's recorded store binding): an Incognito chat keeps no note (`kept: 0`), a Temporary chat neither reads nor keeps one, notes are kept per store (a chat bound to a named store reads and writes only that store's notes), and a mode or store that cannot be read counts as Temporary. The verdict is given in every mode |
| Recall | a `reflex` loop on a site with notes carries them in each request's state (`earlier_runs_on_this_site`) while the page is still on that site, and the judge request too, only while the keystone's recalled-memory scope `memory_text` is granted (notes are retained text): such a request names `memory_text` as a request scope, so the gate checks it again on the send, and without it the notes stay out of the state and the loop runs as before; a `navigate` that succeeded carries them as `site_notes` `{notes, about}`, inside the post-op bound (6 s, shared with the step check), so it never adds to the route budget. Off, unarmed, or past the bound: the result is today's |
| Bounds | the whole judge, page reads included, 6 s (`budgets.DECISION_POST_OP_S`); the request waits 500 ms (800 ms with a frame), or the loop's own longer wait for a slow provider, clamped by the gate. Past the bound, a refusal, an unclear answer or any failure of the judge, the loop's result is today's and no note is kept; a notes file that cannot be written gives `kept: 0` and keeps the verdict |

Tests: `test/test_browser_judge.py`.

### Capability model

**An installed driver is availability, not approval.** The tool is always
advertised and checks `capabilities.browse` governance on every call; a
governance denial refuses outright and never falls back to another driver,
because a fallback would let browsing continue and defeat the control
(`mcp_core_parts/governance.py`). The browser-not-installed case is a plain
refusal that points at Settings → Browser.

**One deny turns the whole browser off.** The shim's check is not the only one:
the gateway asks the same row, fail-closed, wherever it drives, shows or
installs the browser (`browser_harness/governance.py`, refusals shaped by
`dashboard/handlers/browser_policy.py`):

| Entry point | Where it is checked |
|---|---|
| `POST /api/browser/op` and every op, reflex loops included | the route (the key, then each agent it runs as that has a `task` profile), then `HarnessSupervisor.call` before each helper |
| the engine starting (browser, relay, daemon, credential apply) | `HarnessSupervisor._start` |
| hand-back and quick-ask polls of a parked tool call | the two poll routes; the tool ends its wait on `policy_denied` |
| takeover claim and input, visibility, frame acks, "Open in browser", "Open live" | `handlers/browser_live._run` |
| quick-ask answer (fill, fill from the vault, take over, done) | `handlers/browser_ask.api_browser_ask_answer` |
| turn replay (list, detail, frames) | `handlers/browser_recordings._gate` |
| Settings → Browser status, Install, Connect | `handlers/browser_harness_status` |
| startup auto-install and warm connect | `auto_setup_browser_harness` (`policy_denied` outcome) |

Hand back, Close and Disconnect stay open, because each only ends something. A
refusal is 403 `policy_denied`, and the first one also stops a browser that is
still running. An agent's own `task` profile is the one exception: the route asks
it once, at the op's start, and its refusal ends that op only, with no stop. The engine itself reads the ceiling with no surface (the policy);
a surface-bound profile is enforced where the caller is known (the shim, the op
route with the shim's session key, and the owner routes on `dashboard:ui`). The op
route asks for that session key again once it holds the browser lock (before the
credential refresh), before every helper the op runs (`browser_ops.caller_checked_call`),
before every CDP send into a cross-origin frame (`browser_ops._GatedRelay`, which asks
the engine's key as well) and before it answers, so a deny in the caller's own profile
that lands while the op is queued or running ends it with `policy_denied` and stops the
browser, as the route's first refusal does. The
dashboard reads `browse_enabled` from `GET /api/dashboard/config`: Settings →
Browser and the live card then show "Browsing is turned off by your
organization's policy" with no install or takeover control. Computer use is not
governed by this row.

`navigate` auto-drives only public HTTP(S) targets. Literal loopback, private,
link-local, reserved, cloud metadata (`url_gate._METADATA`, the Azure wire server
`168.63.129.16` included though it is a global address), alternate- or
percent-encoded IP or host name, non-ASCII
host, parser-differential (a port the URL parser cannot read included) and non-HTTP
forms are refused. A host ending in two or more dots is a host name, as a browser
reads it, and is refused when the address it spells is; otherwise, with its trailing
dot dropped, an unbracketed host is an IPv4 literal only when each part is a number as
a browser reads one (decimal, `0x` hex or leading-zero octal), and any other spelling,
such as `1_2.0.0.1`, is a host name. A host NAME the gate
admits is then resolved in the gateway (`browser_harness/host_vet.py`: one lookup,
5 s timeout, answers reused for 30 s, on its own 4-thread pool with one lookup in
flight per host, so a hanging resolver never holds the loop's default executor)
and refused when any address it answers with
is loopback, unspecified, IPv4 link-local or one of the few cloud metadata addresses
outside those ranges (AWS and GCP over IPv6, Alibaba Cloud, Azure, OCI) (`host_vet._answer_is_inward`, which also
judges the IPv4 inside a `::ffff:0:0/96` or `64:ff9b::/96` answer), before the
request (`url_blocked`) and on every landing, frame read, `tabs list` and named `js`
target (`ops.url_passes`). That keeps a page from steering the agent onto this
computer or the cloud metadata service. Private, CGNAT `100.64.0.0/10`, ULA,
IPv6 link-local `fe80::/10` (Bonjour and Windows mDNS answer a `.local` name with
one), benchmark `198.18.0.0/15` and NAT64 answers are admitted: a fake-ip TUN proxy
(Clash, Surge, sing-box) answers every name from `198.18.0.0/15`, DNS64 answers
`64:ff9b::/96`, and intranet, VPN and Tailscale names answer private addresses, so
refusing them refused almost every site on such networks. A literal private IP in
the URL is still refused by the spelling gate, but that is a check on how the URL
is written: a name that answers the same private address opens, so neither check
is an intranet fence. A name that does not resolve there (or not
within the timeout) is admitted, as before the lookup existed. The page of every
admitted name, resolved or not, is also judged once it loads: the relay enables `Network` on its
own session of each agent tab and of each out-of-process frame in it, and keeps which documents
came from an inward address (the same rule) on any port of a known direct connection (`CdpRelay._note_document`), by
loader id. Without a known route, only the URL's port counts. A cached page uses the last
route for its host, address and port. A popup whose initial named document was not observed
stays unread until its source is known. The relay reloads it once if its history identifies
a non-form navigation and it holds nothing typed and not sent; otherwise an op on it is refused and the page is left as it is. A listed origin stays open in a blank page too. A blank frame inherits its nearest nonblank ancestor; a blank top page counts only frames of its effective origin, read in an isolated world.
An opaque origin matches nothing. If the origin is unavailable and a frame needs a source check,
the page stays unread and in place. In a session with its own sites clicks check the frame and loader the browser hit, including
frames inside another process. A quick ask and a sign-in bind by the URL gate and the origin. Tab rows and navigation
results name the document that was checked. For a tracked tab the relay asks which documents it shows now
(`CdpRelay.came_from_inward`). A confirmed inward landing or a refused URL is blanked (`host_vet.landing_inward`), and a frame,
a `tabs list` row or a named `js` target with one is left out or refused (`ops.landing_passes`); `http_get` has no page to judge, so its worker holds its own lookup of such a name to the same rule (`helper_worker._checked_answers`). A failed lookup is reused for 30 s like
an answer (a host longer than 253 characters is never looked up or kept), and `tabs list` and frame reads look their hosts up at once. No proxy
setting of this computer is consulted for the browser, since Chrome routes by its
own. Behind a proxy a connection's remote address is the proxy's, so such a page is not judged
by it, on whatever port the proxy listens: Chrome reports the address space `Unknown` for it
(`Network.responseReceivedExtraInfo`, `CdpRelay._note_route`). Through a proxy, Chrome's or `http_get`'s, the
proxy looks the name up again, so this rule holds there only as far as the proxy's own
destination rules (the `http_get` row under [Security](#security)).

**A local address the owner names** opens in the chat they name it in. The repository owner
decided this on 2026-12-30; until then every such address had to be put on the list below first.
What counts (`url_gate.named_origins`): `localhost`, `127.0.0.1`, `[::1]` or an RFC 1918 IPv4
address in canonical dotted-quad, in one of three forms on one line: with its port, as
`localhost:5173` (also with the full-width colon), a whole URL, or a port after the host, which is
how speech is written down: `localhost 5173` with 4 or 5 digits, `localhost port 80` with 2 to 5. A
URL that ends at its host without a port keeps its default unless a port word follows in the same
sentence (`http://localhost port 5173`). A port word without a valid port names nothing. A
number said so has to end there, at a space, a sentence's mark or a letter of a script without
spaces, so `localhost 80%` is a load and no port. A host without a port names nothing, and the agent
asks for it. Host and port are read whole, from one space to the next, by the parser the listed
origins go through, so a part of either is none: not `localhost:5173` in `dev。localhost:5173`, nor
port 8 in `localhost:8,080`. Only a quote or a bracket before an address, and such a mark or a
sentence's after it, is not its own, and a Chinese, Japanese or Korean letter ends one as a space
does, unless a `.`, `-` or `_` before it says that a host goes on (`dev.例localhost:5173`). What follows the `/` of an address is that address's, whatever it holds, so one inside another
URL names nothing. Never a host name: one that answers an ordinary private address opens anyway, and one that
answers loopback or a metadata address needs the list below. So no naming opens the metadata service,
and the gateway's own port and origins stay refused as for a listed origin (one predicate,
`url_gate.url_allowed`).

Who names it (`dashboard/named_addresses.py`): the owner of this computer, with what they typed,
pasted or dictated in a composer or the desktop panel, wherever it stands in their text, also in a
quote or a block of code. The page sends the composer's text beside the message, as `typed`
(`sendTurn.ts`), only while the field shows what the person put in and nothing else. Each mounted field
keeps that for itself (`chat-core/composer/ownDraft.ts`), and what made an edit decides: typing, a
paste, a drop, a correction and a deletion are the person's (the `insert…` and `delete…` input types),
a set by the page, an undo and a redo are not. Once the field shows text that is not theirs, the draft
stays so, whatever they add or take away, until the field is empty and they write anew.
So a follow-up option, a widget's or a link's text, a picked mention, a rewritten prompt and any draft
the page or an undo brings back bring none. The click on an option, a
card's answer and a launch never carry the field, and neither does a text of more than 10,000
characters. What the page adds to a message (collapsed pastes, quotes, references,
files) is not in it. The chat's send route is the one reader. It takes the field from the owner's own
dashboard request alone, not from a pane relayed from another machine, and keeps what it names once
the send is accepted for a turn of its own (`send_race.commit_request`): a refused send, the repeat of
an old one and words into a running turn name nothing. A message sent with `steer` while no turn
runs (only sub-agents work) carries the field too, and the gateway keeps what it names only when the
message gets a turn of its own. One steered while the page shows a running turn carries none, so when
that turn ends first the agent asks. So that the agent does not ask in a circle, the
refusal has it end its turn with the question: the answer is a new turn then. So a channel, an app, a teammate, a scheduled job, another agent and a model have no way in.
The field is no new authority: the same session may write the list below. A chat keeps the 32 named
last, in memory (`_ChatSlot._named_origins`), each with the session key that the chat had then
(`effective_session_key`), and only a turn in that session has them: another chat, a sub-agent, a
session the chat is bound to later and a restarted gateway do not. Each change is audited
(`browser_address_named`) with the origins and without the words.

They travel with the gateway's own origins as `url_gate.Named` (`named_addresses.chat_origins`), so
every check of an op has them: the address asked for, each landing, the look at the tab after the op,
popups, frames and a quick ask. A redirect or a link is judged anew where it lands, so an address
nobody named is refused also when a named one leads there. The shim, which hears no person, leaves
such an address to the gateway (`url_gate.may_be_named`) and refuses the rest itself. The refusal asks
for the address to be written in the chat only where that would open it (`how_to_open`).

The other exception is `dashboard.browser_local_origins`, an
operator-written list of exact local origins: `localhost`, `127.0.0.1` or
`[::1]`, or a host name the operator typed (a dev name that answers loopback, such
as `myapp.test`, `app.lvh.me` or `kubernetes.docker.internal`), plus a required
port, e.g. `localhost:5173` or `myapp.test:80`. A name is dot-separated lowercase
labels whose last one starts with a letter, so no IP in any spelling and no
`*.localhost` name; there are no wildcards. An entry may also be a private-network
IPv4 address in an RFC 1918 block (`10.0.0.0/8`, `172.16.0.0/12`,
`192.168.0.0/16`) in canonical dotted-quad, such as `10.0.0.1:80` for a router's
admin page: an address, so it is never mapped to loopback and never looked up.
Link-local (the metadata service), CGNAT, public addresses and alternate IPv4
spellings (`010.0.0.1`, `0x0a000001`) are not listable. The config coercer drops
every other shape; the tool admits a `navigate` whose own `host:port` equals an
entry byte for byte, after the same refusals and with userinfo refused outright;
a listed name is not resolved by `host_vet` (`browser_ops.check_listed_host`);
the gateway's own API port is refused even when listed, and an unreadable gateway
port refuses every local target. Those two refusals return their own text
(`url_gate.local_refusal_reason`), which says why and does not suggest listing
the origin, since listing it cannot help; every other refusal returns the
generic text that points at the setting. A listed name on an origin the gateway
trusts as itself is refused too. Kiro's own Chromium is launched
with `--host-resolver-rules` mapping each listed host name that resolves nowhere on
the gateway's host to `127.0.0.1` (`supervisor.host_resolver_rules`); a name that
resolves keeps its own answer. The running browser records the names it maps
(`HarnessSupervisor.loopback_names`), and an op that judges a URL by them pins its
helpers to that browser (`browser_ops.build_context`), so a restart mid-op refuses
the op (`browser_restarted`). For
a mapped name the gate allows only a listed `host:port`, pinned to `127.0.0.1` for
`http_get`; any other port on it, and a name removed from the list since launch, is
refused before the request and on landing. `navigate` and `tabs new` run that check
again inside the op (`ops.refuse_before_open`), because the route checks the
request before the browser is up. A change to the list's names restarts Kiro's
Chromium (`config_watch`); the person's own Chrome or Edge gets no mapping. The Preview tab frames only the
loopback entries. The list is read fresh
per call and fails closed to empty. The agent cannot extend it: `config.json` is
read-only inside the sandbox and `PUT /api/dashboard/config` does not accept the
key. Nothing shows a chat what the list holds, so the prompt's Browser section and
the `web-browse` skill have the agent try `navigate` instead of guessing, and the
refusal names the setting. Link and history landings are checked again before a
page read, input or live-card follow with the same gate, so an unlisted private
destination is blanked and refused rather than being operated through a link.

The dashboard is refused under every name the gateway trusts as itself, not only
its loopback port: a public URL whose origin (scheme, host, port, compared after
the gate's own host folding) is in the gateway's live `allowed_origins` is
refused. That set holds whichever of these the gateway trusts at the time:
`dashboard.url` (and its host on the served port), a connected tunnel, the tailnet
name, `KIROCREW_CORS_ORIGINS` entries, and the machine host name in a build that
is not local-only; governance may drop any of them (an LTS build keeps only the
ones a policy names). That set is what the CSRF and WebSocket checks accept as the
owner's dashboard, and the agent's browser may be the person's own signed-in
Chrome, so such a tab would act as the owner. Only the gateway knows that set (a
tunnel or tailnet name joins at runtime), so the gateway judges the URL
`navigate`, `tabs new` or `http_get` asks for (`url_blocked`) before it is
requested, as well as every landing. An operator-listed loopback origin keeps its
own rule above. The trusted front's origins
([dashboard-token-auth.md](dashboard-token-auth.md), `KIROCREW_TRUSTED_FRONT_ORIGINS`)
are not in that set and are refused beside it; no listed loopback origin stands for
one of them: when its host is loopback or the unspecified address, in any spelling
the gate reads as one of the two, its port is refused under every listed loopback
spelling
(`url_gate.NeverLocal`). The set comes from the route's request, so it is the Bot's: an
app's own `PagePort` ops (one door, above) do not carry it, since an app's
in-gateway code runs trusted and this gate is no boundary against it. They do carry
the trusted front's origins, read off the gateway's Application an app's browser SDK
is built with (`gateway_app`), so the navigate gate refuses a front origin for an
app's page port as it does for a route request. That is no boundary against an app
either. With no front origin configured an app's ops carry nothing. **Accepted
residual:** an address that reaches the gateway but is not one of those origins
(another scheme or port on a trusted host, say, or a listed host name on a trusted
front's port) passes the gate, on the request and on every landing.

Passwords never pass the model: `type` and `paste` refuse a password field, the
frame masks one, and logins happen during takeover.

**An app's own sites.** A session an app owns whose app holds owner-approved
`permissions.browserSites` ([app-kit-platform §45](app-kit-platform.md)) gets its
`browser` calls approved by the gate's `app-browser-sites` row instead of a card, and
the op route narrows its page gate to those pages (`browser_ops.session_sites`, read
fresh per op): a `navigate` or `tabs new` off them answers `site_not_allowed` before the
browser is touched, and a page that lands off them is moved to `about:blank` by the same
landing checks above. The owner's media buttons on that app's page reach the tab through
`POST /api/browser/media` (`handlers/browser_media.py`; the state read is a `GET`), which runs the walker's `media`
method (play, pause, seek, volume, state of the main `<video>`/`<audio>`) in the
isolated world after the same page check (`browser_harness/media.py`). When the app
declares `backend.hooks.on_browser_media_ended`, `handlers/browser_media_watch.py` makes
that same `state` read every 3 s on the slot's tab after the agent's first successful op,
never queueing for the op lock (a busy tick is skipped), and hands each ending the
walker counted (a new `endId`; the walker's `mediaEnds` also counts a source taken away
at the end) to the owning app's backend ([app-kit-platform §45](app-kit-platform.md)).

**A person's site grant.** A chat's own `browser` card offers, inside its Trust
menu, a grant on the site the call acts on: "Trust reading pages on `<host>`" on a
reading op, "Trust reading, clicking, typing and uploading on `<host>`" on an acting op, each
for this session only: a site grant has no lifetime choice, and the approve route
refuses one with `ttl_unsupported`. Which ops are which is
`browser_harness/op_classes.host_trust_class` (`read`: the read-only ops,
`navigate`, `tabs new`, `scroll`, `set_appearance`, `resize`; `act`: `click`, `type`, `paste`,
`press_key`, `fill`, `dispatch_key`, `hover`, `select_option`, `drag`, `dialog`,
`back`, `tabs switch`, `upload`; `tabs list` and `iframe_target`, which answer from every tab the agent owns, `ask`, `reflex`
and every call of `op_classes.card_only`: `cdp`, `http_get` and `tabs close`, and a `js` that names a `target_id`, never; a `js` in the current tab is `act`). An `act` grant also lifts the in-band card of `upload` (for a field in a cross-origin frame, the frame's host counts) and of a current-tab `js` on that host, outside a Dashboard card's turn (`browser_card_ask.site_grant_host`); "Trust all tools" or a live YOLO lifts it for `js`, `cdp`, `http_get` and `upload` on any host (`docs/decisions/2026-12-07-browser-steps-need-no-card-under-yolo-or-trust-all-tools.md`), an `upload` with no card still answering `needs_card` for a strict-hidden folder (`OpContext.upload_strict`). The grant rides the command trust tier, and its
rules, the host source and the route's `trust_scope_changed` re-check are in
[security](security.md) ("A browser site grant"). "Trust all tools" stays offered.

### Screenshot directory

`browser_snapshots.py` names the one directory the `screenshot` op writes to:
`<data-home>/browser-snapshots` (`snapshot_dir()`), derived from `config_dir()`
so an isolated `KIROCREW_HOME` stays isolated. Each `screenshot` first prunes the
directory's `shot-*.png` past a day or past the newest 200, sparing any younger
than five minutes (`prune()`); the gateway is its only writer. It is never inside a working
directory by construction, which is why `messaging/outbound_files.py` admits it
as the second approved root for an inline image in a channel reply: a
screenshot the agent just took can be sent, and admitting the directory grants
nothing the `file_send` tool does not already deliver from it. The read is
pinned to the directory's canonical spelling with the leaf kept literal, so a
link planted at that name resolves the file elsewhere and fails the pin.

### Settings → Browser

One card and three controls; everything else is under a collapsed More group.

- **Main card** (`BrowserStatusCard.tsx`): the browser, a status dot and line, and
  ONE button that follows `primaryState` (`browserStatus.ts`): `installing`
  (an install job runs -- the gateway's own at startup or one this page asked
  for; disabled spinner, indeterminate bar, `install_job.stage` as its
  `aria-valuetext`; the line reads "Installing"), `install_failed` (not installed and the last job failed or
  was interrupted; red, `install_job.error_detail` verbatim in an `ErrorNotice`,
  Retry re-posts the install),
  `not_installed` (no job ran; Install), `waiting_allow` (yellow; "Allow in
  Chrome" re-posts the attach, which brings Chrome's prompt back), `error` (red;
  the gateway's `detail`, or the last attach's, verbatim in an `ErrorNotice`;
  Retry re-posts the attach), `disconnected`
  (Connect) and `connected` (Disconnect). "Not installed" is `needsInstall`:
  the engine is missing, or `browser.kind` is `kiro_chromium` and
  `chromium.downloaded` is false. A failed job or install request while no
  install is needed (a Redownload) is an `ErrorNotice` on the Engine row, not
  the card. A button whose request is in flight is disabled and `aria-busy`.
- **Which browser** (`browser.choice`) offers `auto`, `user_chrome`,
  `kiro_chromium`. **Browser isolation** (`browser.isolation`) offers Shared
  browser and Isolated browser per chat, the gateway's `shared` and `per_session`; the
  picker's value list is `ISOLATIONS` in `browserStatus.ts`, in the gateway's
  order, and a stored value outside it reads as `shared`, the gateway's own
  resolution. A new mode is one entry there plus its label key; the `Record` of
  labels refuses to compile without it. **Show the live view in chat**
  (`browser.live.enabled`).
- **Use \<provider\> sign-in** (`browser.credentials.enabled`), under Show the
  live view in chat and shown only when `status.credentials.provider` is non-null
  (an edition supplies a sign-in provider; the public build never renders it). It
  reads the EFFECTIVE `credentials.enabled` (the edition's default while the key is
  unset); its line says the agent may be able to read the sign-in's cookies. That the
  sign-in goes to Kiro's own browser only, never the person's Chrome, is in the guide.
  The status line under it follows `credentials.state`: `applied` is
  "N cookies applied" (`credentials.applied`) and no line at all when that count
  is 0, because a provider that signs each site as it opens sets no cookie up
  front and "0" would read as a sign-in that did nothing; `needs_refresh` is the provider's
  own `provider_status.message` verbatim (a catalog line when it gave none),
  `pending`, `disabled` and `skipped` are catalog lines; `error` is an
  `ErrorNotice` with the reason code. Its label names the provider, so search does
  not index it (recorded in `settingsCoverage.test.ts`); its `configKey` still
  anchors key links.
  A write to any `browser.credentials.*` path re-reads the status: turned on
  or changed it reads `pending` until the next page Kiro's Chromium opens
  applies it, turned off it reads `disabled` (cookies already set stay until
  the browser closes or their `expires` passes; see Credentials). No cookie value is ever shown.
- **More** (a collapsible `SettingsSection`, which a deep link opens): Quality
  (`browser.live.quality`), Max frame rate (`browser.live.max_fps`), the Preview
  tab's local addresses (`dashboard.browser_local_origins`, editable chips), the
  sign-in sites (`browser.credentials.domains`, editable chips, only with a
  provider; an entry must be two or more lowercase DNS labels with no port,
  wildcard or IP, the PATCH route's `item_pattern`; empty follows the provider's
  own list), Engine
  (Harness and Chromium versions; Redownload posts `{components: ["chromium"],
  refresh: true}` so a Chromium already on disk is REPLACED, the repair for a
  damaged copy; the ordinary install keeps a whole one. The route reserves the
  job and closes the start gate at once; the job's first step,
  `HarnessSupervisor.stop_for_chromium_replace`, stops Kiro's own Chromium if it
  runs (never the person's Chrome) before anything is installed, and every start
  that would launch it is refused until the job ends, with the detail "Kiro's
  Chromium is being redownloaded".
  `chromium._swap_in` moves the installed copy aside (a `.previous-*` directory
  beside the version directories) before moving the new one in and puts it back
  if that fails, so a copy is never half-deleted, and a copy a failed restore left
  there is put back by the next install first; on Windows a copy still in use
  refuses the move and the redownload fails with nothing changed), and **Run with
  no window**.
- One "Learn more" link at the foot opens the guide (`browser-control.md`), which also
  states the privacy fence (no usage data, no cloud browser).

A row explains itself only where its choice has a consequence. Which browser and
Browser isolation show one line per option in the open menu, on whose logins that
option uses (`optionSublines`); the provider sign-in says its cookie risk on the row.
The rest is in the guide, per [the Settings text rule](../../../website/docs/frontend-conventions.md#settings-pages-a-name-and-a-control).
The one info tip is on the sign-in sites.

`browser.choice` keeps four values and the CLI may write any of them. The page
splits it: the picker reads `headless` as `kiro_chromium`, and picking
`kiro_chromium` while `headless` writes nothing; the no-window switch writes
`headless` on and `kiro_chromium` off (the same browser, with a window) -- it never
guesses an earlier pick. `browser.live.mask_passwords` has no control (it stays
on) and stays in the schema. There is no first-run step list: the gateway
installs on its own. The pre-release `browser.first_run_dismissed` flag that hid
the old list is retired: a config carrying it loads and drops it on the next
save (`_SECTION_KEYS_DELIBERATELY_DROPPED`).

Every failure is an `ErrorNotice`, with the Ask-agent hand-off except on a rejected
config save (the origins add field may hold a draft): a rejected request,
an attach that answers `ok: false`, and an install job that failed. Data comes from
`GET /api/browser/status` (polled every 2 s while a job runs or Chrome waits for
Allow, else every 15 s; `supervisor.status()` plus `installing`, `install_job
{status: running|succeeded|failed|interrupted, stage, error_detail}`,
`chromium.downloaded` and `platform`) and `POST /api/browser/install|test|disconnect`,
all owner-only and refusing the internal secret; writes go through
`PATCH /api/config/kirocrew` one path at a time. Every control carries its
`configKey` except Run with no window, the second view of `browser.choice`: it
anchors by label, so a `key:browser.choice` link lands on the Which browser
picker only. Every string is in the i18n catalog (`pages.settings.browserPanel.*`).

The config section is `browser`: `choice`, `isolation`, `report_changes`, `task_judge`,
`local_network_access`,
`live.enabled`, `live.quality`, `live.max_fps`, `live.mask_passwords`,
`credentials.enabled`, `credentials.domains`, `recording.enabled`,
`recording.max_session_mb`, `recording.max_total_mb`, and `run.max_ops` /
`run.max_repeats` / `run.max_minutes` (0, the default, sets no limit; past a limit the
chat's next op is refused `run_budget`, and a takeover or a new chat counts again from
zero; the minutes run from the run's first op on a monotonic clock), and
`windows.max_open` (default 12, 1 to 16) / `windows.idle_minutes` (unset by default: the
window stays with its chat; else 1 to 1440, and 0 reads as unset), read fresh at each op (Chat
windows). Unset is saved as `null`, which a build before it reads as its own 15 minutes; a stored
15 or 4 of such a build is adopted once ([config](config.md), superseded defaults).
`dashboard.browser_local_origins` stays where it is.

#### Retired keys

`dashboard.use_builtin_browser` and `dashboard.browser_view_port` configured the
agent browser this stack replaced. They are no longer fields. A `config.json`
that still carries them loads, logs ONE warning naming each one whose value
differs from the default older builds wrote into every config they saved
(`use_builtin_browser: true`, `browser_view_port: 0`; `config/resolution.py`,
`warn_retired_section_keys`), and drops them on the next save or locked write
to `config.json` (`_SECTION_KEYS_DELIBERATELY_DROPPED`, `update_config_locked`).
`PUT /api/dashboard/config`
no longer accepts `use_builtin_browser`, and the change-card catalog no longer
offers `browser.use-the-built-in-browser`.

### The Preview tab

The side panel's Browser tab is the **Preview** tab: the person's own local dev
server, for front-end work that wants page annotation. It keeps the native
embedded Chromium view (`website/electron/browser-view.js`), the element
annotation overlay (`website/electron/browser-annotate.js`, splicing the shared
page helpers in `website/electron/browser-page-helpers.js`) and
`WebPreviewPanel`. A picked element reaches the panel and the chat draft as a number, a
ref, its tag, role and name and a selector, never as its raw text. What a secret field
holds, by the page walker's rule, is in none of them: a name leaves it out, and a click
inside the field picks the field, but for a choice a combobox only offers, which is an
element of its own (`test/fixtures/walker_secret_overlay.js`). It opens only the origins in
`dashboard.browser_local_origins`; an outside URL answers "Open this in your
Chrome, or ask Kiro". The list is judged on the URL the user chose; the
cookie-isolation host swap (`localhost` framed as `127.0.0.1`, so the dashboard's
host-scoped cookie never reaches the dev server) is applied only to the URL the
frame, the liveness probe and the native view load, never to what is shown,
persisted or checked. The list is LIVE: a change to `dashboard.browser_local_origins`
or any `browser.*` key that reaches the gateway from outside this dashboard (the
CLI, another window, `config.json` in an editor) is noticed by the live config
watcher, whose `browser.settings` applier pushes a `refresh` frame; the frame
invalidates the dashboard's config query, so an open Preview tab and Settings ->
Browser re-read without a reload. The agent does not drive it: the Electron main process
exposes `open`, `navigate`, `setBounds`, `setOverlayActive`, `setInactive`,
`close`, `getState` and `annotate` on the `browserAPI` preload bridge, plus the
`onDidNavigate` and `onTitleUpdated` listeners, and nothing else (`website/electron/preload.js`, `website/electron/ipc-registrar.js`,
`website/electron/runtime/window/browser-panels.js`).

The view renders arbitrary untrusted web content, so it is the most locked-down
`WebContentsView` in the app: a persistent partition isolated from the
dashboard's cookie jar, `contextIsolation`, no `nodeIntegration`, `sandbox`,
no `webviewTag`, and the shared right-click menu only.

#### Native view focus

In the desktop app keyboard focus belongs to exactly one child view of the
window, and hiding the focused view does not move it. So when the native view
leaves the screen while it holds focus (an overlay, an inactive tab, a collapsed
panel, close), the manager in `website/electron/browser-view.js` hands focus
back to the dashboard view (`focusHost`), and on window focus `reclaimFocus`
does the same for a hidden view that still holds it. Without this every
dashboard text input would look alive and receive no keystrokes. A hand-back
writes one `[browser-panel]` line naming its trigger, and nothing about the page:
to the console every time, and to `gateway-launch.log` at most once a minute per
trigger per panel (`website/electron/runtime/window/browser-panels.js`), so a
hidden page that keeps taking focus cannot flood the file.

Two more records tell that failure apart from a composer lock that never
cleared. Each focus and blur of a dashboard window writes one `window focus:`
or `window blur:` line to `gateway-launch.log`
(`website/electron/window-focus-log.js`): the window (`main` or `connection`),
whether the dashboard view holds keyboard focus, and which view does
(`dashboard`, `embedded` for a browser panel or crew pane, or `none`), never a
URL or title. The chat composer writes one `[pane] composer editable=<bool>
reason=<word> id=<id> seq=<n>` line each time whether it takes keystrokes, or
the reason, changes (`website/src/components/chat-input/editableLog.ts`), which
the main window's frame-load forwarder copies into the same log. `disabled`,
`optimizing` and `typing_locked` make the box read-only;
`voice_recording` and `voice_transcribing` hold sending but leave it typeable,
and `none` means no lock. `id` names one mounted composer in one page load. A
composer writes at most 20 of these lines a minute and still writes the state
it settled in once the minute frees up; `seq` counts every change, so a gap
shows how many the cap skipped. No line carries typed text, a key or a slot id.

### Doctor

`kirocrew doctor` prints one informational row (`_doctor_browser_leftover` in
`doctor_checks/install.py`) when the prefix an earlier version's browser CLI
installer wrote (`_LEFTOVER_BROWSER_CLI_LEAF` under the data home) is still on
disk: it names the directory and says it can be deleted. Doctor never deletes or
modifies it, and the row is silent when the directory is absent.

### Security

| Risk | Control |
|---|---|
| The relay can reach the user's whole Chrome | the agent gets only the listed ops, on tabs it created; the relay never attaches the user's tabs. **Accepted residual:** CDP is browser-wide, so a bug in the tab filter would let the agent act on a tab the user opened; tests pin the filter and the card always shows which tab is live |
| Agent runs its own script or CDP command | `js`, `cdp` and `http_get` (the owner's decision, 2026-11-19: "改成这三个每次都弹卡") ask a person on a card every call, except where Trust or YOLO answers the session's other tool calls, a sub-agent's and a cron run's included (`docs/decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md`; the owner's decision, 2026-12-07: "remove any approval when session is in trust or yolo for browser use", `docs/decisions/2026-12-07-browser-steps-need-no-card-under-yolo-or-trust-all-tools.md`), and `js` (the owner's decision, 2026-11-25, `docs/decisions/2026-11-25-browser-js-runs-with-no-card-under-yolo-trust-or-site-trust.md`) also in the current tab of a site that chat holds an `act` grant for, and the card does not come from the host: the default spec auto-approves the whole `@kirocrew-core` server (`allowedTools`), so no permission request is raised for a `browser` call. Every call of the three reaches `run_browser_op`, whatever surface or approval let the tool call through, and the route opens its own Allow / Deny card there and runs the call only on an Allow for that session and call digest, once (`browser_card_ask`), and a step in the current tab (`js` with no `target_id`, `cdp` except a `Target.` or `Browser.` method with a `params.targetId`, `Target.getTargets` and `Browser.getVersion`, `upload`) only while the tab is still on the host it was on when the card opened (`allowed_page_host`, read from the browser as the card opens, `_page_url`, since a page can move by itself after the last step; else `trust_scope_changed`, and the agent is told to look at the page and ask again): for `cdp` and `http_get` no site grant, trust-reads, trusted pattern, hook auto-approve or app `browserSites` grant answers it, and only the exceptions above do, and a session with no dashboard slot or window to answer (the heartbeat, a channel, an unattended task, a Crew Mode worker, a Task Runner result chat `task-review-<token>` and a workflow result tab `workflow-<run>`) is refused. Those two result tabs are refused on purpose: the card folds the session key with `dashboard_slot_key`, which names no slot for either, and whether a result tab may raise this approval card is the owner's decision. The card shows the whole call, redacted as every question card is, and refuses one too long to show (`too_long_for_card`), and says what the op can do (`cdp`: every site's cookies, every tab); `capabilities.browse` holds them at the route and every helper; a named tab must be the caller's (`js` `target_id`, `cdp` `params.targetId`), a `js` target's own URL passes the navigate gate, and `cdp` takes no session id, so neither attaches the user's tabs by name; the committed-URL check runs before and after; SEL records the op and the `cdp` method, never the script, params or result; the result is redacted and capped. **Accepted residual:** CDP is browser-wide. A `cdp` command that names no tab still reaches the whole browser: `Storage.getCookies` reads every site's cookies in the user's own Chrome, `Target.getTargets` lists the user's tabs, `Browser.close` closes it, `Target.setAutoAttach` can pause new tabs; a `js` expression reads what its page holds, a filled password field included. Redaction masks credential-shaped text, not every secret. **Accepted residual** (owner's decision): under "Trust all tools", YOLO or a site's `act` grant, a page that injects instructions can make the agent run any script in its own tab without asking, and under "Trust all tools" or YOLO also send any `cdp` command, fetch any public URL, or upload any file outside the strict-hidden folders without asking |
| Agent fetches a URL outside the browser | `http_get` is plain HTTP from the helper worker with none of the browser's cookies; the navigate gate reads its URL in the shim, at the route and in the op, so loopback, private, link-local and non-http(s) URLs are refused, and an app slot's sites hold it; SEL records the URL without its query, never headers or body. A host name is resolved and vetted in the gateway (`host_vet`), and the worker's direct connection dials only the approved addresses (`helper_worker._PinnedOpen`), so the name cannot be re-pointed between the check and the socket. An IP literal, in any spelling the gate admits, is pinned the same way to the address the gate judged it as (`url_gate.literal_address`), so the worker never dials the host text, which `http.client` and the OS resolver can read as another host. The direct connection's `Host` header carries only the URL's host and port, and its TLS server name only the host, never the URL's user and password (a `Host` the caller sets is kept). A host ending in two or more dots is judged as the name a browser reads it as. A name that did not resolve there is looked up once by the worker itself, refused (`url_blocked`) when any answer is inward by the same rule (`helper_worker._checked_answers`), and otherwise dialed only at those checked answers. The worker itself drops the pin for a request its urllib sends to a proxy (its own proxy settings and bypass list), so the gateway never guesses the route. **Accepted residual:** the proxy then looks the name up itself, so the inward-answer rule holds only as far as the proxy's own destination rules: a proxy that forwards to an address that rule refuses (a local cntlm or px, a debugging proxy, a sidecar) can be reached by a name whose lookup here answered a public address or failed. Mitigation: configure the proxy to refuse the same destinations: loopback, `0.0.0.0/8` and `::`, `169.254.0.0/16`, and `fd00:ec2::254`, `fd00:ec2::23`, `fd20:ce::254`, `100.100.100.200`, `168.63.129.16` and `192.0.0.192`, and the IPv4 ones in IPv4-mapped and NAT64 form too. A redirect is not followed (`helper_worker._local_http_get`): the answer is its `status` and `location`, so the next hop is another `http_get`, gated and asked again. At most 512 KiB of the body is read |
| Harness sends data out | five environment fences, a pinned version, a test on the fence; no CLI, MCP server or update check runs |
| Agent claims input | `/api/browser/input/*` and `/api/browser/live/*` refuse the internal secret |
| Agent types a password | `type`, `paste` and printable `press_key` refuse password fields, resolved through open shadow roots; the frame masks them (boxes clipped to the frame, shadow roots walked) |
| Agent sends a local file to a page | `upload` takes 1 to 100 entries (files, folders or globs; at most 100 files once expanded) into a visible `<input type=file>`, the chooser a click on the ref opens, or a drop on the ref, each entry judged by the path keystone and every file checked as one file is; inside a folder or a glob links are skipped, never followed, and one protected file refuses the call. The gate's path keystone (`param-paths`) reads `args.path` before the card; the chat's own side checks it again (absolute, a regular file with one link not reached through a final link, 200 MiB cap, and `hooks.open_file_nolink`'s sensitive-path check on the real path of the descriptor it opened, so a swapped folder link is caught) and reads it through that descriptor into a sealed copy, which the gateway unseals into the hidden IPC leaf, so a link or file swapped in after the check never reaches the page. It is an acting op, and an app's `browserSites` grant never covers it: the person approves it on the op route's own card, which lists every entry (`browser_card_ask`), so the default spec's `@kirocrew-core` grant does not skip it, unless Trust or a live YOLO answers for the session, or the person gave this session an `act` site grant on the host the chat is on (never on an app's slot); the route re-reads the bound tab's host before the files go. Folders and globs skip dot entries and links, and a path in the strict sandbox's hidden folders (`~/.config/gh`, `~/.docker`, `~/.kube`, cloud credentials) never goes without a card: on a grant, trust or YOLO it is put on the card (`needs_card`, `OpContext.upload_strict`), and the floor's sensitive paths stay refused. `via: chooser` and `via: drop` never deliver into a frame of another origin (`frame_refused`); `via: input` does by the field's own frame ref, and then the card, the grant and the re-check are about the frame's site, never the page's. SEL records the path and size, never the content. **Accepted residual:** an approved upload can send any ordinary file the chat can read to the page that is open, as a person choosing that file would. **Accepted residual (owner's decision 2026-11-20):** after an `act` grant on a site, a page on that site that injects an instruction can make the agent upload, with no card, any ordinary file outside those folders that the chat can read, up to 100 files and 200 MiB a call; the session-only grant, the tab re-check, the caps and the SEL row per file bound it. **Accepted residual (owner's decision 2026-12-07):** under "Trust all tools" or YOLO the same holds on any site, with no tab re-check |
| Agent-written HTML reaches a page | `paste` hands it to the page's own paste handler as clipboard data; Kiro Crew never parses or inserts it. **Accepted residual:** a page whose paste handler puts pasted markup into its DOM unsanitised runs it, exactly as it would for markup a person pastes |
| Frames show logged-in pages | owner websockets only; never written to disk except as a requested `screenshot` |
| Another local process uses the relay | loopback, ephemeral port, AND a per-start secret on every path (404 without it); the URL with the secret is given only to the daemon (on Linux and macOS on its stdin, on Linux the daemon non-dumpable before it reads it; on Windows in its environment), never to the helper worker. The sandbox does not fence loopback, so the secret, not the port, is the control |
| Another local process reaches the browser's own debugging endpoint | Kiro's Chromium has none: it speaks CDP over `--remote-debugging-pipe` (on Windows over two inherited pipe handles, `--remote-debugging-io-pipes`). **Accepted residual, Windows fallback:** where that pipe launch fails, Kiro's Chromium is started with `--remote-debugging-port=0` so the browser tool keeps working, and a warning is logged; while that browser runs, any local process can drive it. **Accepted residual, the user's own Chrome/Edge:** its debugging port is the user's, enabled by them (on Linux a port held by a program the agent's sandbox started is never attached); Chrome 144+ raises a fresh "Allow remote debugging?" sheet for every new connection, so a second client needs a second click the person would see |
| The daemon's socket leaves the hidden leaf | a data home too deep for the AF_UNIX path limit is refused, never relocated to system temp |
| Another chat drives the tab a person has taken over | every op binds to the calling session's own tab in its own window, with its own daemon owner (the daemon refuses one owner's helpers on another's tab, `tab-taken`), under that window's lock; a takeover fences that session's tab, and a tab another session owns is never streamed to this session's card |
| One chat drives or reads another chat's window, a cron job's included | a chat's ops see only its own tabs (`agent_targets`); `tabs switch`/`close`, `js target_id` and a `cdp` `targetId` refuse any other tab (`not_agent_tab`), and a `cdp` `browserContextId` refuses any other chat's browser context the same way; each window's worker is its own daemon owner, so the daemon refuses a switch, attach or close on another owner's tab too; the one widening is read-only: a parent's `tabs list` names its running sub-agents' tabs under `reporting` |
| Windows pile up and leak memory | at most `browser.windows.max_open` are open (an op past it closes one that nobody needs, else waits `LOCK_WAIT_S`, then `browser_busy`), and with the default no more than 4 are added while memory is short; a window closes when its chat ends, while memory is short, and after `browser.windows.idle_minutes` with no op where the owner set it (stream, tabs, per-chat context, worker, slot); a window on a browser that went away no longer counts |
| A takeover lands inside an agent op | the claim and the op route share a per-session fence: the claim cancels the op in flight and is confirmed only once the route has left it |
| An agent-written `pip/` or `venv/` package in the gateway's cwd runs on Install or the startup auto-install | the venv and pip spawns run `python -I` with `PYTHON*`/`PIP_*` scrubbed (`PIP_CONFIG_FILE` the null device; the first pip attempt adds only whichever of the five index keys the user's pip settings set) and the prefix as cwd; the `pip config list` read that finds those keys runs `-I` with `PYTHON*` scrubbed, so a package in the cwd cannot shadow pip there either |
| An agent writes a pip config file the owner's pip reads | **Accepted residual, both in-app installers (the browser harness and the Feishu SDK).** A sandboxed agent can write a pip config file (pip's user files `~/.config/pip/pip.conf`, `~/.pip/pip.conf`, macOS `~/Library/Application Support/pip/pip.conf`, Windows `%APPDATA%\pip\pip.ini`, and an unsealed site file `<interpreter prefix>/pip.conf`; pip also reads global files such as `/etc/pip.conf`) and so choose, for the first attempt of an install that runs as the owner outside the sandbox (the startup auto-install too), the index host, extra indexes, `trusted-host`, the CA bundle and the client-certificate path. It cannot change what is installed or run: every file is checked against the shipped hash lock, that attempt installs wheels only, and the fallback is the run with no settings. For the harness installer it can make the first attempt fail (one wasted attempt) or stall it until the 15-minute timeout (then the fallback: a delay, never a failure the run with no settings would not also have; on a network that reaches only the user's mirror, a config pointed elsewhere leaves only that run, which cannot reach pypi.org); point `cert`/`client-cert` at owner files, which the owner's pip loads without printing; with a `client-cert`, make the owner's pip authenticate as the owner (mutual TLS) to a host and URL path the agent picks, for the GET requests pip makes for index pages and files, which the hash lock does not limit (this matters where the agent cannot read that certificate itself, such as a folder the sandbox hides); and with a `file://` index whose link is named like a locked wheel, make the owner's pip hash a file the agent cannot read and print that sha256 in pip's hash-mismatch line ("Got <sha256>"), which reaches the gateway log for both installers (never the harness's install error). The OS sandbox does not fence network egress, so the index host is not a new egress path. The Feishu SDK installer differs in one way: `sdk_extras._lay_down` falls back only on a download failure and not after its 10-minute timeout, so the same settings can make its install fail outright (a hash mismatch, a stall); the harness installer reading the same settings does not change that. [Agents ask before changing gateway-trusted files](../../decisions/2026-11-20-agents-ask-before-changing-gateway-trusted-files.md) covers other files the gateway launches from or trusts; this residual does not supersede it, for the reasons [the decision](../../decisions/2026-11-24-the-browser-harness-installer-tries-the-users-pip-index-first.md) gives |
| The relay URL (and its secret) goes to a corporate proxy | `NO_PROXY` always carries the loopback names |
| Agent spells a password one key at a time | `press_key` with a printable key runs the same focused-password-field refusal as `type`; named keys and Ctrl/Meta chords stay allowed so the agent can leave the field |
| Agent reads Kiro's profile cookies or the daemon's IPC credential | `HIDDEN` leaves, wherever Kiro Crew's own sandbox wraps the spawn, and behind the Windows harness mask, whose credential mask holds them; the agent's file tools refuse both. A Kiro CLI spawn delegated to kiro-cli's own sandbox gets none of these leaves and is left to that sandbox: on Windows, where Kiro Crew has no sandbox backend and does not check kiro-cli's sandbox ([Kiro sandbox delegation](../../guides/windows-install.md#kiro-sandbox-delegation-and-the-unsandboxed-exec-opt-in)), and on macOS while kiro-cli's internal sandbox is on. **Accepted residual:** a shell that runs unconfined (under `agent.sandbox: "off"` when no floor, lock or delegation confines it, or on native Windows, where the default KAS chat runs unconfined) can read both leaves and reach the daemon's IPC: its socket on POSIX, its token file on Windows |
| Agent reads injected credentials | the gateway applies them over the relay before the daemon starts; no route reads or writes cookies; status, logs and SEL carry counts and codes only; the person's own Chrome is never written to. An edition keeps its own source files hidden with its sandbox policy |
| A provider widens what it may set | off unless `browser.credentials.enabled`; cookies outside BOTH its declared domains and `browser.credentials.domains` are dropped; every cookie is a session cookie; the provider adds no launch switch |
| A page picks which host the agent's browser signs in | **Accepted residual (owner decisions 2026-12-02, 2026-12-03 and 2026-12-04).** The browser reaches the sign-in hosts and holds the edition's own sign-in session there (seeded by its bulk `cookies()` and re-pulled when its source changes), so a page in the agent's browser may use that session as any browser's page can, as on 0.13. No request is refused on account of sign-in: a bounce the background signer does not sign goes on to the sign-in host. No domain list narrows a per-origin sign: a page the agent opened may move the tab, or call an API host, so that host is signed for itself, and the provider gets the sign-in URL the page or the redirect named as it is. A sign-in whose result is a one-time value in the URL lands the tab on it (on the origin's host, one the op asked for, or the page the tab showed before it moved, through the caller's URL gate), so that value is in the tab's address and history. Kept: each cookie the signer writes is host-only for that origin, no cookie value or landing URL is written to the audit log, and the switch, the caller's URL gate and the governance ceiling are read before and after the provider answers |
| A provider sends the tab somewhere the agent did not ask for | only after an agent `navigate` landed on a page of the provider's own (both domain lists, `https`, Kiro's Chromium, the opt-in on); the URL it returns must be `https`, in both domain lists and pass the committed-URL gate, and its landing is gated again; one try per op; the agent, the live card and the SEL see hosts and outcome codes, never the URL's path or query. A sign-in provider's `landing` is the other case: it is opened only on the origin's host, a host the op asked for, or the page the tab showed before it moved, with no domain-list condition, through the caller's URL gate, and the agent sees it as the tab's committed URL, its one-time value included (owner decisions `docs/decisions/2026-12-03-a-page-built-sign-in-url-may-start-its-own-origins-sign-in.md`, kept by `docs/decisions/2026-12-04-the-agent-browser-sign-in-guard-assists-and-never-refuses.md`); the `sign_in` block and the SEL row name only its host. **Accepted residual:** the single-use URL is visible in the tab's own address and history (Credentials, residual iv) |
| A provider reads a file the agent planted | `credential_files.read_source_file`: `O_NOFOLLOW`, `fstat` on the open descriptor, owner uid, no group/other bits, size cap |
| A page in Kiro's Chromium reaches private-network addresses | **Accepted trade-off (a maintainer's decision, 2026-12-08).** With `browser.local_network_access` on (the default), every page, any origin, may send requests to private-network addresses this host reaches, with the browser's cookies for those hosts, as a desktop Chrome does once its prompt is allowed. That includes a public name that re-resolves to a private address (DNS rebinding), whose page is then same-origin with the private service and reads its responses, and a service on this host that listens beyond loopback (on 0.0.0.0, or a LAN, container-bridge or tailnet address), reached as a private address. `loopback-network` is never granted, so 127.0.0.1 and localhost (the gateway) stay blocked, and every IPv4 link-local address plus `host_vet`'s other metadata addresses (`local_network.METADATA_RANGES`, any port) are classed as loopback at launch, so they stay blocked too (a maintainer's decision, 2026-12-08); the person's own Chrome or Edge is unchanged; the setting off sends no grant (Settings > Security > Browser) |
| Local addresses | `navigate` keeps the public-only gate plus `dashboard.browser_local_origins` and the exact `host:port` the owner's own words named in that chat, applied by one shared predicate (`browser_harness/url_gate.py`): in the shim to the URL asked for, and in the gateway to the URL asked for and the URL the navigation (or `back`) committed on, so a public page that redirects to loopback, private or link-local is refused (`redirect_refused`) and the tab moved to `about:blank`. The gateway adds the origins it trusts as itself (`allowed_origins`), so the dashboard is refused under a tunnel, tailnet or `dashboard.url` name too (`url_blocked` before the request). **Accepted residuals:** a public page that redirects to a loopback, private or link-local address has already sent that request when the landing is refused, because no hop is judged before it is sent (the request-stage navigation guard was removed under the owner's decision `docs/decisions/2026-12-04-the-agent-browser-sign-in-guard-assists-and-never-refuses.md`, so sites that work on 0.13 are not refused mid-redirect); a name that resolves to a private address that is not inward is admitted, so neither check is an intranet fence. An address that reaches the gateway but is not one of its trusted origins passes |
| Governance | `capabilities.browse` is checked on every call and a denial never falls back; the gateway asks it again, fail-closed, at every browser route, the engine start and every helper, so a direct POST or a policy pushed mid-session cannot keep a browser running |
| Page content | treated as untrusted input; a URL, instruction or form target read off a page never decides the next navigation |
| Agent obtains a vault login through a quick ask | the agent's `ask` and its outcome words are unchanged; the owner's card shows each login's entry name and username, never a password; a vault fill needs the person's click on the owner-only answer route (which refuses the internal secret) and goes through the same bound, re-verified fill; the item is re-read and re-matched against the bound origin at answer time; values never reach a log, the SEL, the replay, the live event, the poll or the tool result |
| A typed password is kept | only when "Save to Secrets store" was still ticked (on by default, the person can untick it) while typing, and only after the fill landed; the save is a new item (never an overwrite) for the bound origin |
| A saved login is offered on the wrong site | base-domain match by the bundled Public Suffix List (private section included); exact host and port where there is no registrable domain; never an https login on an http page. **Accepted residual:** every host under one registrable domain is treated as one site, as in 1Password's and Bitwarden's defaults |
| Preview tab | native view, deny-all partition, no agent channel, local origins only |
| An app's own agent browses without a card per step | only for a session an app owns, while the app is enabled, trusted and holds owner-approved `permissions.browserSites` (the tool gate's `app-browser-sites` row), except `upload`, `js` and a call of `op_classes.card_only`: `cdp`, `http_get` and `tabs close`, which always ask; the op route holds that session to those pages: a request off them is `site_not_allowed`, a landing off them is blanked (`redirect_refused`). **Accepted residual:** the agent types and clicks unasked in a browser holding the owner's logins on those pages; a stronger sandbox is a follow-up |
| A read-only app's agent never acts on a page | It covers every session of an app declaring `permissions.browserReadOnly`: its dashboard slots, a subagent it spawned, and a non-slot session (`browser_session_app.prefix_app`, the `ctx.turns` and cron shape), which also gets its `browserSites` confinement and the bare context. The session map's recorded app owns a non-slot session; without a recorded owner, the longest covering installed `<app>-` prefix wins. If ownership is pending or unreadable, a covering app that cannot act takes precedence. A page's own script still runs after a `navigate` (a form that submits itself on load does, signed out). The op route refuses non-read ops (including `ctx.browser` calls) before the card and refuses reads and actions alike if the mode cannot be read or changes while waiting for the window lock. Neither refusal replaces the chat’s context. Its subagents get no browser, and a slot with no approved sites may open no page. Its chat starts each new card turn in a fresh bare context, replacing any ordinary context and closing the old tabs. The relay marks the context before setup; it receives the configured local-network permission but no credential seed, refresh, or edition sign-in. Downloads are denied and the relay answers page dialogs (cancel, or leave on `beforeunload`). Claim, input, open-in-browser and reopen are refused. The live event carries `read_only: true` for such a chat (`LiveHub.set_read_only`, set before the turn opens), so the chat card, the big view and the app SDK's `BrowserView` show no Take over, frame click, Open in or Open live (`BrowserLiveTurn.readOnly`). On a person's own Chrome the window can still receive manual input; its document, cookies and origin storage are not reused on the next turn. |
| A person's site grant covers more than the site | the key is the host of the page the op acts on (a `navigate`'s own URL, else the chat's current page); a `read` grant never covers an acting op; `ask`, `reflex` and every call of `op_classes.card_only`: `cdp`, `http_get` and `tabs close`, and a `js` that names a `target_id`, always ask, and an `act` grant also covers `upload` and a current-tab `js` on that host (decided at the op route from the chat's key, so a child posting under that key acts only on the chat's own tab, re-checked against the granted host); a subagent's call or a harness whose subagent calls are not told apart gets no key; the op route re-reads the tab's address before the op and refuses `trust_scope_changed` off the granted host; a Unicode host is keyed in punycode, as Chromium reports it, so the card cannot show a look-alike; host keys are a namespace of their own, so neither `*` nor a command grant approves a browser call, and a shell command naming `browser-trust:v1:` gets no key; only a call approved by a site grant (the trusted-pattern rung, or the card click that made it) is re-checked, a plain "Allow once" on a permission card runs as before (an Allow on the route's own `js`, `cdp` or `upload` card is re-checked, see that row). A note is never dropped to make room: when a session already holds 16 pending notes (or the store 4096 sessions) the grant does not auto-approve the call, which goes to its card. **Accepted residual:** an `act` grant lets the agent click and type unasked on that site while the browser holds the owner's logins there, as an app's sites do; a `read` grant lets it open any URL on that host, including a GET link that changes something; the host is re-checked once, before the op, so a page that redirects to another public host while the op is starting can take that one step there, as a click approved on its card can today |
| An app page's media buttons | `POST /api/browser/media` refuses the internal secret, non-owners and app tokens, asks `capabilities.browse`, acts only on the tab of a session an app with approved sites owns, never starts the browser, leaves a taken-over tab alone (`user_in_control`, under the takeover fence), and reads only the media element's playback state |

### What this stack replaced

The browser CLI shell path (Playwright's CLI, installed per host by `npm`), the
gateway's `show` live-view supervisor and its `/browser-view` same-origin relay,
the Browser panel's address-bar launcher (`POST /api/browser/open`), the
native-panel command bus (`/api/browser/command`, `/api/browser/command-drain`,
`/api/browser/command-result`) and the Electron control plane behind it, the
per-agent browser-session environment and the stranded-daemon orphan class that
reaped it, the `dashboard.use_builtin_browser` and `dashboard.browser_view_port`
keys, the `browser_event` websocket event nothing emitted, and the daily
banner workflow that checked the CLI's install script are gone. No migration and
no flag: one change removed what it replaced. An installed CLI prefix is left on
disk and reported by doctor; its sandbox leaves went with it (nothing the gateway
executes lives there), while the retired CLI's session-material leaves stay
masked because a leftover file still holds the owner's sessions.

### Related

- [web-browse](../../../src/kiro_crew/builtin_skills/web-browse/SKILL.md) for
  opening a page so the user can see it.
- [web-verify](../../../src/kiro_crew/builtin_skills/web-verify/SKILL.md) for
  screenshotting a front-end change as evidence.
- [web-preview](../../../src/kiro_crew/builtin_skills/web-preview/SKILL.md) for
  the Preview tab.
- [computer-use](computer-use.md) for the screencast pattern the live view
  follows (`computer_use_frame` to owner websockets).
- [config](config.md) for how a retired key is dropped on save.
- [mcp](../../architecture/mcp.md) for MCP registration, transport, and trust
  boundaries.
