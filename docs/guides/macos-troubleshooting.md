# macOS Troubleshooting

Fixes for problems specific to macOS: the desktop app (`KiroCrew.app`) and the
gateway service that `kirocrew service install` sets up. For
install and build steps see [install.md](install.md); for problems that are not
macOS-specific, start with `kirocrew doctor`.

---

## A command works in Terminal but is "command not found" in the app

**Symptoms:** a CLI or MCP server binary runs fine in Terminal, but inside the
desktop app an agent shell tool or an MCP server spawn fails with
`command not found`. The binary is installed and executable; only the app
cannot find it.

### Why this happens

A GUI-launched `.app` does not start from your shell. It inherits launchd's
minimal environment, so its `PATH` is typically just:

```
/usr/bin:/bin:/usr/sbin:/sbin
```

The bundled Gateway and everything it spawns — agent shell tools, MCP servers,
ACP runtimes — inherit that value. The backend does re-add a fixed list of
well-known install locations (Apple Silicon Homebrew's `/opt/homebrew/bin`,
`~/.local/bin`, common version-manager shim directories), so CLIs there
resolve already. A CLI anywhere *outside* both the system `PATH` and that
fixed list — a custom `~/bin`, a tool-managed directory like
`~/.opencode/bin` — is unresolvable inside the app even though the same
command works in Terminal.

To recover your real `PATH`, the app reads the **launchd user domain**
(`launchctl getenv PATH`) just before it spawns the Gateway and appends the
directories found there. That domain is empty until something writes it: an
`export PATH=...` in `~/.zprofile` or `~/.zshrc` configures shells only and
never reaches launchd. That is why the general fix below is a `launchctl
setenv`, not another rc-file edit.

If **only an MCP server launcher** is missing, prefer the narrower
`mcp.extra_path_dirs` config list. It extends MCP resolution without changing GUI
applications' general `PATH`; entries must be absolute. The directories are also
appended last to the `PATH` of each agent child process, read at every spawn, so
the next session picks up an edit and agent shell commands find a name there only
when it is on no earlier `PATH` entry. The MCP gateway daemon inherits its `PATH`
when it starts, so it needs a gateway restart. When other tools are missing too,
either add the directories as a `PATH=` line in `~/.kiro/crew/.env`
([Credentials](../../src/kiro_crew/docs/configuration.md#credentials)), which is
appended behind the app's `PATH`, or use the launchd fix below.

### The fix

1. From a Terminal window whose `PATH` is correct (one where the command
   resolves), copy that `PATH` into the launchd user domain:

   ```bash
   launchctl setenv PATH "$PATH"
   ```

   Note the scope: the launchd user domain is shared, so every GUI app
   launchd starts for your user afterwards inherits this `PATH` — not just
   Kiro Crew. You are copying the same value your shells already use, but if
   you prefer to keep the change minimal, set a `PATH` that starts with the
   system directories and appends only the directories you need.

2. **Fully quit and relaunch the app** — quit from the menu bar or with Cmd+Q,
   not just the window close button. The Gateway keeps the environment it was
   started with, and so do its MCP server and agent children, so nothing picks
   up the new value until the app respawns the Gateway.

To verify: `launchctl getenv PATH` in Terminal prints the full value, and the
command now resolves inside the app (an agent shell tool running
`command -v <name>` prints its path).

### The setting does not survive a reboot

`launchctl setenv` writes in-memory launchd state, so after a reboot or logout
the domain is empty again and the app is back to the minimal `PATH` until the
command is re-run. Either re-run it when the symptom reappears, or automate it
with a LaunchAgent that runs at login. Save the following as
`~/Library/LaunchAgents/dev.kirocrew.path.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>dev.kirocrew.path</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/launchctl</string>
    <string>setenv</string>
    <string>PATH</string>
    <string>/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict>
</plist>
```

A LaunchAgent does not run your shell rc files, so `$PATH` is not available
inside it: write the literal value (print yours with `echo "$PATH"`) into the
last `<string>`. Keep the system directories first and append your own, as in
the example. If a directory name contains an XML-reserved character, escape
it (`&` as `&amp;`, `<` as `&lt;`) — a raw `&` makes the file unparseable and
the agent silently fails to load. Load it once with
`launchctl load ~/Library/LaunchAgents/dev.kirocrew.path.plist`; from then on
it runs at every login. If the app auto-starts at login, launch order is not
guaranteed on the first login after adding the agent — quit and relaunch the
app once if a command is still missing.

### What the app does with the launchd `PATH`

- Directories read from the launchd domain are **appended after** the app's
  inherited `PATH`. Inside Kiro Crew they can make a name resolve that
  resolved nowhere before, but can never shadow a system binary that already
  resolves. (This guarantee is about the app's own merge — the
  `launchctl setenv` step above is governed by whatever ordering you set.)
- Only absolute entries are added: a relative entry, or one containing a `..`
  segment, is ignored.
- A Gateway started from a terminal (`kirocrew gateway`) is unaffected — it
  inherits the shell's `PATH` directly and needs none of this.

---

## An MCP server's `${VAR}` works from Terminal but not from the app

**Symptoms:** an MCP server whose `env` uses a reference, such as
`"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_PAT}"`, works when the app or gateway is
started from Terminal. When the app is opened from Finder or the Dock, the server
still starts, but every call fails, typically with an authorization error such as
`401 Bad credentials`.

### Why this happens

An app opened from Finder or the Dock inherits launchd's environment, as above, and
it does not run your shell profile (`~/.zprofile`, `~/.zshrc`). A variable you
export there is not set in the gateway, so `${GITHUB_PAT}` stays the literal text
and the server receives `${GITHUB_PAT}` as its token. Running `open` from Terminal
is not a test of this: it passes that Terminal's environment to the app.

### How to tell

At the start of each session the gateway log (`~/.kiro/crew/gateway.log`) names
the server and the variable, never a value:

```
stdio MCP server env references a variable that is not set: ... servers=github ('GITHUB_PAT'). ...
```

The session's MCP problem summary carries the same entry, so the log line for a
run nobody is watching (a task step, a webhook run, a subagent) names it too.

### The fix

Supply the value in a way that does not depend on how the app was started, then
quit the app fully and open it again:

- **The encrypted vault (recommended for a credential).** Store the value in
  **Settings → Secrets** (here as `GITHUB_PAT`), change the server's value to
  `"secret://GITHUB_PAT"`, and turn routing on for the server in
  **MCP Servers**. Routing is required: an unrouted
  server with a `secret://` value is not started. Changing the value changes what
  the server launches, so approve the launch again on that page when it asks. The
  secret reaches that server's environment alone. See
  [secrets-env.md](secrets-env.md).
- **The data home's `.env` file.** A line `GITHUB_PAT=...` in `~/.kiro/crew/.env`
  (mode `600`) is loaded into the gateway's environment at start, so `${GITHUB_PAT}`
  resolves whether the server is routed or not. The log then warns that the key is
  not a recognised credential: it reaches every process the gateway starts, the
  agent included, which is why the vault is the better home for a token. See
  [Credentials](../../src/kiro_crew/docs/configuration.md#credentials).

---

## The gateway does not start after a reboot until someone logs in

**Symptoms:** on a Mac with automatic login off (a headless Mac mini reached
over SSH or Tailscale, say), the gateway is down after a reboot. Nothing
answers on the gateway port (5476 by default) until someone logs in at the Mac's login window. Then it
comes up on its own.

This is expected. `kirocrew service install` sets up a **per-user
LaunchAgent** (`~/Library/LaunchAgents/dev.kirocrew.gateway.plist`), not a
system daemon. launchd loads it into your login session, the `gui/<uid>`
domain, and that domain exists only once you log in at the Mac itself. An SSH
login does not create it. Running in your login session means the gateway
sees what your Terminal sees, such as the login Keychain, which is normally
unlocked only after a login at the Mac. Before that login, it does not run.

To check from SSH:

```bash
launchctl print "gui/$(id -u)/dev.kirocrew.gateway"
lsof -nP -iTCP:5476 -sTCP:LISTEN
```

Before anyone logs in, the first command says it cannot find the `gui`
domain, and the second prints nothing. After a login, the first shows the job
with a `pid`, and the second shows the gateway listening. If your gateway uses
another port (set by `dashboard.url` in the config or by `KIROCREW_PORT`), put
yours in place of 5476. If you ran `kirocrew service install` over SSH while nobody
was logged in, the job went into `user/<uid>` for that boot instead; check it
with `launchctl print "user/$(id -u)/dev.kirocrew.gateway"`.

If you need the gateway up after every reboot, turn on automatic login for
that user (System Settings > Users & Groups), or log in once after each
reboot.

**A `gateway.lock` left over from the last boot is safe.** The file
`~/.kiro/crew/gateway.lock` (or `$KIROCREW_HOME/gateway.lock`) keeps the pid of
the gateway that last ran, but the lock itself is held by a running process,
and a reboot drops it. The next gateway takes the file over and writes its own
pid. Do not delete it. If a start is refused because the lock is held, some
process really holds it, usually a running gateway, sometimes a leftover child
of one. `lsof ~/.kiro/crew/gateway.lock` names it, and the refusal message says
which case it found.

---

## Agents get "Operation not permitted" in Documents or Desktop

**Symptoms:** with the gateway running as a service (`kirocrew service
install`), agent reads and shell commands in a project under `~/Documents`,
`~/Desktop` or `~/Downloads` fail with `Operation not permitted (os error 1)`.
The same project works outside those folders.

macOS decides folder access by the process responsible for the reader. When
the app of your install's release family is in `/Applications` or
`~/Applications` (`KiroCrew.app` for stable or insider, `KiroCrew Nightly.app`
for nightly, `KiroCrew LTS.app` for LTS), the service starts the gateway
through the app, so the app is that process and the access you gave it
applies. Check which launch the running service used:

```bash
pid="$(launchctl print "gui/$(id -u)/dev.kirocrew.gateway" | awk '$1 == "pid" {print $3}')"; ps -o command= -p "$pid"
```

If `launchctl` can't find the service, it may have been installed while nobody
was logged in at the desktop (for example over SSH). Use `user/$(id -u)` in
place of `gui/$(id -u)`.

A command that starts with the app's `Contents/MacOS` executable means the
gateway runs through the app. Anything else means it started without the app.
That is the case when your family's app is not installed in either folder, when
it moved after the service last wrote its launcher, or when the gateway has not
restarted since it switched the launcher to the app. Install the app, then run
`kirocrew restart`, wait for the dashboard to come back, and run it again: the
first start switches the launcher to the app, and the second runs through it. If
the second restart says a cutover is in progress, the switch is still running,
so wait a moment and run it again. Granting Full Disk Access to the gateway's Python is
not needed and gives it more access than it needs.

---

## Chat shows "Connection unstable — please try again." behind a corporate proxy

**Symptoms:** every chat turn fails with a "Connection unstable — please try
again." banner (the error card reads "Could not reach the model backend"), while `kiro-cli` in a Terminal window and the
Kiro IDE on the same machine work fine. The log shows `dispatch failure …
error sending request for url (https://q.us-east-1.amazonaws.com/)`.

Your Mac reaches the internet only through an HTTP proxy, and `HTTP_PROXY` /
`HTTPS_PROXY` are set in your shell — but a Finder- or Dock-launched app
inherits launchd's minimal environment, not your shell profile (the same gap
as [a command works in Terminal but is "command not found" in the
app](#a-command-works-in-terminal-but-is-command-not-found-in-the-app)).
The gateway spawns its bundled `kiro-cli-chat` with the
environment it was started with, so the child has no proxy variables, tries to
reach the model backend directly, and the proxy-only network blocks it.

The app recovers this on its own: when the gateway environment carries none of the standard proxy variables, the
app reads the system proxy (System Settings → Network → Proxies, which GUI
applications use directly) via `scutil --proxy` and injects
`HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` for the gateway and every child.
That covers the gateway's own outbound traffic too, such as channel
connectors, not only chat.
A manual HTTP or HTTPS proxy you configured in System Settings therefore needs
no extra step. `NO_PROXY` always includes `localhost`, `127.0.0.1` and `::1`;
the System Settings bypass list is copied with `*.example` rewritten to
`.example`, and the default link-local entry `169.254/16` is left out because
`NO_PROXY` readers do not understand ranges. A bypass list with a bare `*`
means "connect directly", so nothing is set. Anything else `NO_PROXY` cannot
express also sets nothing: a wildcard such as `*.*` or `10.*`, any other
range such as `10/8`, or "Bypass proxy settings for simple hostnames". That
way traffic the system sends direct is never forced through the proxy; set
`HTTPS_PROXY` and `NO_PROXY` yourself with `launchctl setenv` in that case. Only the uppercase names are
set, so a proxy you put in `agent.env` (written in uppercase) fully replaces
the discovered one for agents. Any proxy variable already in the
environment (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` or `NO_PROXY`, in either
case) always wins, and the system proxy is then not read at all.

**Turning it off.** If your Mac has a System Settings proxy but the app works
better connecting directly (for example, the proxy needs a password the app
cannot read from System Settings, or it is meant only for browsers), set any proxy
variable for launchd. A `NO_PROXY` that names only the loopback is enough to
stop the discovery:

```bash
launchctl setenv NO_PROXY localhost,127.0.0.1
```

Then fully quit and relaunch the app. `launchctl unsetenv NO_PROXY` turns
discovery back on.

If your proxy is not in System Settings (a `.pac` auto-config script, or a
variable only your shell exports), tell launchd directly — the same mechanism
the PATH fix uses:

```bash
launchctl setenv HTTP_PROXY http://proxy.corp.example:7890
launchctl setenv HTTPS_PROXY http://proxy.corp.example:7890
```

then fully quit and relaunch the app. As with `PATH`, this writes in-memory
launchd state: re-run after a reboot/logout, or automate it with a LaunchAgent
like the one above.

---

## The agent's git/cr commands are killed by security software

**Symptoms:** the agent's `git` or `cr` commands (even a read-only
`git branch`) are blocked with "A process was blocked because malicious behavior
was detected" from your endpoint-security product, while the same commands run
fine when you type them in Terminal yourself.

This is not macOS-specific — it affects any OS with a behavioral sensor — so it
has its own guide:
[endpoint-security-blocking-spawned-tools.md](endpoint-security-blocking-spawned-tools.md).
In short: it is a false positive on the way the agent spawns tools, the durable
fix is an exception scoped to the specific detection id and the exact image path
that was blocked — the Python interpreter Kiro Crew runs under (owned by whoever
administers endpoint security on the device) — and the interim workaround is to
run `git`/`cr` from your own terminal.
