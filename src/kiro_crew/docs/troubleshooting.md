# Troubleshooting

When something is wrong, start with `kirocrew doctor` rather than guessing: it
checks the whole chain end to end and repairs the parts it can. The rest of this
page covers the failures the doctor reports but cannot fix by itself.

## Quick Diagnostics

```bash
kirocrew doctor
```

Reports the resolved platform edition, the KAS engine and the Kiro sign-in,
git, the project directory, the agent config and its managed MCP entries,
credentials, gateway status, and the embedding runtime and model file. Where a
check fails it prints a specific fix command.

## Diagnostics bundle

To report a problem, collect a bundle instead of pasting logs by hand:

```bash
kirocrew doctor --bundle
```

This writes a zip to `~/.kiro/crew/diagnostics/` holding the gateway logs (the
current run and up to four earlier ones, `gateway.log.prev` and `logs/gateway-boots/`), the
chat logs (`kiro-chat.log` and the per-process logs under `kiro-chat/`), crash reports,
`versions.txt` and `manifest.json`, among other files. Every text file in it passes
through the credential redaction first, and the command prints how many secrets it
removed. The bundle also removes these values, which that redaction does not find
by name:

- a header whose name starts with `X-` and ends in `auth`, `authorization`, `key`,
  `token`, `secret`, `password` or `signature`, such as `X-Acme-Key`;
- an `env` or `headers` object written on one line (or one whose name ends in
  `_headers`, such as `http_headers`), replaced after its `{` to the end of its
  log entry, the way an MCP server's settings are written;
- an upper-case variable whose name ends in `_KEY`, `_PASS`, `_PASSWD`,
  `_PASSWORD`, `_PASSPHRASE`, `_SECRET`, `_TOKEN`, `_CREDENTIAL`, `_CREDENTIALS`
  or `_AUTH`, such as `ACME_CLIENT_KEY=...` or `os.environ["ACME_CLIENT_KEY"] = ...`
  (a lower-case field such as `pool_key=` stays as it is);
- a JSON field named `passphrase` or ending in `_secret`, `_password`, `_passwd`
  or `_token`;
- the `key=` URL parameter.

After a quoted name, a value that is one quoted string (not empty, with no quote or
backslash in it) or one number, `null`, `true` or `false` is replaced on its own in two
cases: only blanks, commas and closing brackets follow it to the line end, and then, past
any lines that hold only brackets and commas, the file ends or the next line that is not
blank starts a new log entry or starts a field (after any `{` or `[`; a field is a quoted
name, also in escaped quotes, then a `:`, after any blanks, and a blank, the line end or
the end; any other next line continues the value); or the name is a field of the JSON
that its line holds from its first `{` or `[` to the line end. An empty (`""`) or `null`
value after such a name also shows as `[REDACTED]`.
Any other value is replaced to the end of its log entry: up to the next line that starts
with a time, a date, a `[LEVEL]` tag, a kiro-cli event or the line of `=` that opens a
`crash.log` report, or to the end of the file. An `env` or `headers` object that starts
on a line is replaced after its `{` to the end of its log entry; one whose `{` ends its line is
checked only by its members' names. A `key=` value is replaced, whatever it holds, up to
the next blank, `"` or escaped `"`, or the end. A value of any other rule that
the shared redaction reads whole as an identifier, such as an AWS access key ID, stays
as it is unless it is a URL or a Git object name; inside an object or an entry replaced to
its end, such an identifier written as a whole quoted string, such as an ARN, stays too.
A log entry that holds a redacted value can lose the rest of that line or entry in the
bundle copy, and so can the note you write, which counts as one entry. A file over 5 MiB
keeps about its last 4 MiB: the 1 MiB before that is read and redacted with it, then left
out, so a value or a private key that begins there is still found. Only one that goes on for
more than 1 MiB can leave its last lines, so look through a large log before you share it.
Such a file with no line that starts an entry, such as a crash dump, keeps only the line
that says it was cut. A private key whose last line is missing is replaced to the end of the
file. The logs on disk are unchanged. A secret written in prose, a value with
no name in front of it, or one written after its name and a comma, such as
`setdefault("ACME_TOKEN", ...)` or a `("X-Acme-Key", ...)` pair, can remain.
Chat text and personal details such as e-mail addresses are kept, apart
from the paths and names below. Home-directory paths are shortened to `~` (on Windows also where they
are written with the 8.3 short name, such as `JONATH~1`), your login name becomes
`<user>` wherever it stands as a word of its own (so a login that is also an
ordinary word, such as `dev`, or the product's own name, as the `kirocrew` user
of the container image, is replaced as that word too), and this machine's
current host name is replaced with `<host>`, including its escaped,
percent-encoded and IDNA spellings. A login joined into a longer name by `-`, `_`
or `.`, a login written escaped or percent-encoded, a profile folder named
differently from the login, a name the machine had before, the domain after a
short name, a name followed by `-`, `_` or a digit, or a less common spelling of
the name can remain, so look through the zip before you attach it. Where your login
still ends a longer name (`dev-<login>`), the command and the issue text say how
many such occurrences remain and in which files.
It then prints a GitHub new-issue link on the bug-report form; drag the
zip into that issue. The link fills in the version and the release channel from
the build's own release record. When the build cannot prove its channel, the
channel field reads `Not sure` and no `channel:` label is attached, so a human
sets it. The link printed in the terminal leaves out the free-text fields; the
dashboard's **Report problem** button uses the same collector and fills those in
too.

## Common Issues

### Codex replies in chat, but shell commands fail

Codex can reply in chat even when shell commands fail. Look for this notice:

> Shell commands fail in this Codex chat until Codex asks to run them outside its own sandbox. Avoid Trust mode in Codex chats: a command that runs can read every file Codex reads, including ~/.codex/auth.json.

A command may report `bwrap: Failed to make / …: Operation not permitted` on
Linux, or `sandbox-exec: sandbox_apply: Operation not permitted` on macOS. Codex
may then ask to run the command outside its own sandbox; Crew asks you first,
and the command still runs inside Crew's sandbox. A command you approve can read
every file Codex reads, including `~/.codex/auth.json`. Avoid Trust mode in
Codex chats.

`agent.codex_external_sandbox` fixes it on macOS and Linux. It is off by default. In
Settings it is called "Codex: use codex-acp's external-sandbox mode", and you turn it on from
a terminal:

1. Run `kirocrew doctor` where the gateway runs (under WSL, in Ubuntu). Its `codex-acp:`
   row shows the copy that Crew uses. Crew checks `CODEX_ACP_BIN`, project-local
   `node_modules`, mise, then `PATH`. `command -v codex-acp` checks only `PATH` and can
   report a different copy.
2. Update that copy to 2.17.0 or later. For a global npm copy, run
   `npm i -g @agentclientprotocol/codex-acp@2`. If the row shows no version, Crew cannot
   read it and keeps `read-only`. This happens when `codex-acp` only starts the real one, as
   pnpm's global command and the shims of asdf and mise do. Set `CODEX_ACP_BIN` to
   `dist/index.js` in the package folder, in the gateway's own environment and not in
   `agent.env`. The path is
   `$(npm root -g)/@agentclientprotocol/codex-acp/dist/index.js` for a global npm copy, and
   `$(pnpm root -g)/@agentclientprotocol/codex-acp/dist/index.js` for a pnpm one.
3. Run `kirocrew config get agent.codex_external_sandbox`. If it says `False`, run
   `kirocrew config set agent.codex_external_sandbox true`. This needs no restart.
4. Unset `CODEX_CONFIG` and `CODEX_PATH` in the gateway's environment and in `agent.env`, if
   you set them.
5. If you updated codex-acp or changed the gateway's environment, restart the gateway with
   `kirocrew restart`, or however you run it. Until then a new chat can get a Codex process
   that started before the change.
6. Start a new chat. A chat that is already open can keep its old Codex process.

Under WSL, if the row points under `/mnt/c/`, Crew may be picking up the Windows npm
installation. Run `npm i -g @agentclientprotocol/codex-acp@2` in Ubuntu, then
run `kirocrew doctor` again and verify that the row shows a Linux path. Then go on with
step 3.

### Claude models missing on Windows when using a proxy

On Windows, Kiro Crew may show fewer models than Kiro IDE or
Kiro Web, even when signed in with the same Kiro account.

If Claude models appear in Kiro IDE only when a VPN or proxy
is enabled, check whether Kiro Crew and its Gateway inherit
the same proxy configuration.

The desktop app reads a manual proxy set in Windows
Settings > Network & internet > Proxy and gives it to the
Gateway as `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` (with
`localhost`, `127.0.0.1` and `::1` added), unless a proxy
variable is already set. It reads only the manual proxy. With
a setup script alone, a SOCKS-only proxy, or a bypass list
`NO_PROXY` cannot express ("Don't use the proxy server for
local (intranet) addresses", `*`, a wildcard such as `10.*`,
or a name listed without its `*.` form, such as `example.com`
without `*.example.com` or the reverse), it sets nothing; use
the workaround below.

For an HTTP-compatible local proxy, try this workaround:

1. Enable your proxy and identify its local HTTP port.
2. Fully exit Kiro Crew, including the system tray instance
   and any existing Gateway process.
3. Open PowerShell and run:

```powershell
$env:HTTP_PROXY = "http://127.0.0.1:10080"
$env:HTTPS_PROXY = "http://127.0.0.1:10080"
$env:NO_PROXY = "localhost,127.0.0.1"

$crew = "$env:LOCALAPPDATA\Programs\KiroCrew\KiroCrew.exe"
Start-Process -FilePath $crew
```

Replace `10080` with your own HTTP or mixed proxy port.
A SOCKS-only proxy may require different configuration.

After launching Crew, refresh the model list and verify that
the desired Claude model can actually respond.

These environment variables apply to the launched process
and its children, not globally to future desktop launches.
An existing Gateway may need to be stopped first.

This workaround restored Claude Opus 5.5 on one Windows 11
installation with Kiro Pro. It does not establish the
underlying root cause and may not resolve every model
entitlement issue.

### Kiro is not signed in, or the engine does not start

`agent.provider` is fixed to ACP, while `agent.acp_backend` selects the ACP
harness. The default KAS harness, and a saved `kiro` pick, always run Kiro
Crew's own bundled engine with Kiro Crew's own sign-in (the `route:` line under KAS backend in `kirocrew doctor` names the
engine). If you selected another ACP backend, `kirocrew doctor` reports that
backend's executable and setup instead.

```bash
kirocrew kas whoami   # who Kiro Crew is signed in as
kirocrew kas login    # sign in with a device code
kirocrew kas install  # install the engine this release pins
```

`kirocrew doctor` reports the engine and the sign-in on separate lines, so
check both.

**macOS desktop app:** if a command resolves in Terminal but not inside the
app, the cause is usually launchd's minimal `PATH`, which a shell rc file
never changes. The fix is `launchctl setenv PATH "$PATH"` plus a full quit and
relaunch — see the
[macOS troubleshooting guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/macos-troubleshooting.md)
for the recipe and how to persist it across reboots.
To add only a few directories, a `PATH=` line in `~/.kiro/crew/.env` does it
without touching launchd; see [Credentials](configuration.md#credentials).

### Dashboard asks for sign-in on a host that signs in with an API key

Typical on a headless host that signs in with `KIRO_API_KEY` rather than a
device login. `kirocrew doctor` prints a signed-in state while the
dashboard's setup gate still asks for a device login, and `/api/models` plus
usage polling answer 503.

The engine reads `KIRO_API_KEY` only from the **gateway's own** environment. Exporting it in a shell after the gateway is
running does not reach it, and neither launchd nor systemd passes the installing
shell's environment to the service. Put it where the gateway reads it at boot:

```bash
P=~/.kiro/crew/.env
# echo ends a last line that has no newline; && stops if chmod fails
touch "$P" && chmod 600 "$P" && echo >> "$P" &&
  printf '%s\n' "KIRO_API_KEY=$KIRO_API_KEY" >> "$P"
kirocrew restart           # or restart however you run the gateway
```

The `chmod` comes first on purpose: under a standard `022` umask a file created
by the append alone is `0644`, and the gateway only forces `0600` the next time
it reads it — so the key would be readable by other local users until then. The
quoting matters for the same reason if your crew home contains a space. Every
key in `~/.kiro/crew/.env` is loaded into the gateway's environment at startup;
a bare `KIRO_API_KEY=` with no value does not count, because falsy values are
skipped. Do not put the key in the systemd unit or in
`/etc/kirocrew/kirocrew.env` — both are readable by any local user.
`kirocrew service install` warns when it sees a key in your shell that the
service will not inherit.

Kiro Agent's built-in engine uses the key while `agent.kas_api_key_sign_in` is on (the
default) and no Kiro Crew sign-in is stored. If the setting is `false`, the Kiro account
tab in Settings says so: turn it on with `kirocrew config set agent.kas_api_key_sign_in true`
and restart the gateway. A `false` that a 0.17.0-rc.3 or older release wrote on its own is removed
once when the configuration loads. A stored Kiro Crew sign-in is used first, even an expired one. When
that keeps the key out, the chat's sign-in error and `kirocrew doctor` say so: run
`kirocrew kas logout`, then `kirocrew restart`, to sign in with the key. With the
key as the sign-in, Sign out does not turn it off (it is not
a stored sign-in): to stop using the key, set `agent.kas_api_key_sign_in` back to
`false` and restart. The credit counter shows the balance of the key's account.
If it says Kiro Crew is running on a `KIRO_API_KEY` and shows no balance, Kiro
gave no reading for that key (a plan without API keys, or an admin switch that
is off, for example); chats are not affected.

### A service-started gateway lacks AWS container credentials, region or the ssh-agent

A gateway started by `kirocrew service install` does not inherit the installing
shell's environment either. On a host whose AWS credentials come from a container
endpoint (`AWS_CONTAINER_CREDENTIALS_FULL_URI` or
`AWS_CONTAINER_CREDENTIALS_RELATIVE_URI`, with
`AWS_CONTAINER_AUTHORIZATION_TOKEN` or `AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE`),
whose region comes from `AWS_REGION` or `AWS_DEFAULT_REGION`, or whose ssh-agent
listens at a fixed `SSH_AUTH_SOCK` path, MCP servers, cron scripts and agent
sessions then fail to reach AWS or to use git over ssh under the service, while
the same setup works from a gateway started in a shell.

`kirocrew service install` and `kirocrew doctor` name the variables your shell
sets that the service lacks, and print the commands to fix it. Add those names to
`~/.kiro/crew/.env`, which the gateway reads at boot, for example:

```bash
P=~/.kiro/crew/.env
# echo ends a last line that has no newline; && stops if chmod fails
touch "$P" && chmod 600 "$P" && echo >> "$P" &&
  printf '%s\n' "AWS_REGION=$AWS_REGION" "SSH_AUTH_SOCK=$SSH_AUTH_SOCK" >> "$P"
kirocrew restart           # or the restart command the warning prints
```

Do not put them in the systemd unit or in `/etc/kirocrew/kirocrew.env`: both are
readable by any local user, and `AWS_CONTAINER_AUTHORIZATION_TOKEN` is a bearer
credential. At each start the gateway log names each of them as a key that is not
a recognised credential; it still reaches the processes the gateway starts.

A copied value does not follow later changes on the host:

- When the host sets `AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE`, copy that and not
  the token. The AWS SDKs read the file in preference to the token, so a rotated
  token still reaches them; the warning leaves the token out in that case.
- Copy `SSH_AUTH_SOCK` only when the agent socket has a fixed path. Agent sessions
  find a socket at `/tmp/ssh-*/agent.*`, `/run/user/<uid>/ssh-agent.socket` or
  `/run/user/<uid>/keyring/ssh` themselves, so the warning does not name one
  there. OpenSSH 10.1 and later put `ssh-agent`'s socket under `~/.ssh/agent/`
  instead of `/tmp/ssh-*/`, where that search does not look. On macOS the warning
  does not name `SSH_AUTH_SOCK`, because sessions find launchd's agent socket
  themselves and its path changes at each boot.

MCP servers that Kiro Crew's shared MCP gateway runs for every session do not
receive `SSH_AUTH_SOCK` wherever it is set: it is removed from their environment.

### ssh says `Permission denied (publickey)` in a Pi session

Pi, and the other harnesses that depend on Kiro Crew's OS sandbox to hide your
credential files, start with `~/.ssh` (all but `known_hosts`) and some of the
data home's directories hidden, `~/.kiro/crew/run/` among them, because it holds
the gateway's credential. Under `agent.sandbox="strict"` every agent sees
`~/.ssh` that way. On Linux, a socket, or a symlink to one, placed inside one of
those directories does not exist in the session, even though `SSH_AUTH_SOCK`
still names it. ssh then finds no agent and reports
`Permission denied (publickey)`, which looks like an expired key; in the
session, `ssh-add -l` cannot connect to the agent.

Point `SSH_AUTH_SOCK` at a socket outside those directories. On Linux that can
be a systemd user agent's `/run/user/<uid>/ssh-agent.socket`, or one you start
yourself, such as `ssh-agent -a /run/user/<uid>/my-agent.sock`. The socket
`ssh-agent` creates by default depends on the OpenSSH version. Before 10.1 it is
`/tmp/ssh-*/agent.*`, which works. From 10.1 it is under `~/.ssh/agent/`, which
these harnesses hide, so start the agent on an explicit path as above or with
`ssh-agent -T`, which puts the socket back in `/tmp`. A symlink works when it and
the socket it points to are both outside the hidden directories. These
harnesses, and every agent under `strict`, receive `SSH_AUTH_SOCK` only once you
allow it in Settings → Security → SSH agent.

### Git over SSH fails in a Coder workspace

In a Coder workspace, git over SSH can run `coder gitssh`, which needs
`CODER_AGENT_TOKEN`. Kiro Crew does not pass the `CODER_AGENT_*` variables to
agents, because that token can fetch your Coder Git SSH key. Fetching and
pushing through `coder gitssh` then fails in a session, while it still works in
your own terminal. Git then prints this line:

```
error: create agent client: CODER_AGENT_URL must be set
```

Other SSH errors, such as a key the server refuses, have another cause, and
allowing the token does not fix them.

To bring it back, the dashboard owner presses **Allow Coder token** in
Settings → Security → SSH agent, then starts a new session. Or add
`"coder_agent_env": true` to `~/.kiro/crew/ssh_auth_sock_consent.json` from a
terminal outside Kiro Crew, keeping what the file already holds. Anything a
session runs could then copy the token. Git over HTTPS does not need it. An MCP
server shared between sessions never gets these variables.

### Agent config missing or stale

```bash
kirocrew setup --agent-only
```

This regenerates `~/.kiro/agents/kirocrew.json` while preserving your own
customizations in it.

### Pod commands report Permission denied on the user bus

`kirocrew pod` uses per-user service-manager units. On Linux it must connect to
`$XDG_RUNTIME_DIR/bus`. Pod verb entry and the Pods row in `kirocrew doctor` run
`systemctl --user is-system-running` once to test that connection. Low-level unit
queries do not repeat the probe before each command.

If doctor reports the bus as `sandboxed away`, the socket exists but an outer
sandbox, such as a container or launcher shim, blocks the current process:

```text
Failed to connect to bus: Permission denied
```

Run pod commands from a host shell instead of that sandboxed process:

```bash
kirocrew doctor
kirocrew pod status <worktree>
kirocrew pod up <worktree>
```

If doctor reports `no user session bus`, or reports the address as stale because
the socket it names holds nothing, no per-user systemd instance is running for
this uid, and pods are `systemd --user` units. Start it with the
`loginctl enable-linger <user>` command doctor prints. That command talks to the
**system** bus, so it is not self-service on a host that cannot reach a bus at
all: if it answers `Failed to create bus connection: Permission denied`, run it
from a host shell, or have an administrator run
`sudo loginctl enable-linger <uid>` — the numeric uid resolves where a name
lookup answers `Failed to look up user <user>: No such process`. A Cloud Dev
Desktop reaches the stale case by exporting `DBUS_SESSION_BUS_ADDRESS` from a
login session whose manager has since stopped. A Linux host not booted with
systemd at all (a plain Docker or hosted dev container) needs none of this:
pods run there as detached processes, with no memory or CPU ceiling and no
restart on crash. That needs a kernel with pidfd (5.3 or later) and a host that
allows `pidfd_send_signal`; a seccomp profile that denies it makes every pod
start refuse. To preview a worktree without pods, or when that check refuses,
use `./dev-backend.sh` from the root of a Kiro Crew source checkout; it is a
repository script and is not installed with the package.

If doctor reports `session bus: not applicable (no systemd per-user manager on
this host)`, the host's systemd ships without `user@.service` — Enterprise
Linux 7 derivatives such as RHEL 7, CentOS 7 and Amazon Linux 2 do — or an
administrator masked it (`systemctl unmask` reverses that). There is no
per-user manager for linger to start, so `loginctl enable-linger` cannot help.
Run a worktree gateway with `./dev-backend.sh` from a source checkout, or have an
administrator hand-install a `user@$(id -u).service` unit as described under
"Hosts without a working `systemd --user`" in the
[remote and mobile guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/remote-and-mobile.md#hosts-without-a-working-systemd---user).

Probe and unit operations resolve
`systemctl` only from trusted system directories and ignore same-named PATH entries. A
missing trusted executable, missing interpreter, or other failure while executing the
resolved command is reported as an operational error, not as an absent backend.
Destructive Dev Fleet cleanup then refuses to remove the worktree. Other Kiro Crew
features do not depend on the pod service manager.

### MCP tools not working

Start at **MCP Servers**
(`/mcp`): it shows whether each server is on
and answering, and it is where a server is added or turned on. Kiro Crew
rebuilds `~/.kiro/agents/kirocrew.json` from your MCP sources on every gateway
start, so do not add a server by editing that file. A server whose program is
not found on this computer is dropped at the rebuild; the gateway log names it
(`Dropping MCP server ...: command not found`). Once the program is installed
where the gateway already searches, start a new chat: the next default-agent
session start rebuilds the spec with the server. A program found only through the
server's own `env.PATH`, or under a Node version installed after the gateway
started, needs a gateway restart. A scheduled job whose runs used such a server
names it on its row on the Schedule page, in the answer when the job is changed,
and in one bell note after an update. The agent's `diagnose_settings` check names a
server dropped this way, so you can ask the agent why a server is missing. A
server whose command is `npx`, `npm` or `node` needs Node.js: install Node.js
22.12 or later, then restart the gateway.

`kirocrew doctor` auto-appends missing `tools` entries for managed servers and
rewrites the file. It may also repair `allowedTools` for always-on servers, but
it deliberately does not blanket-auto-approve `kirocrew-computer` or other
opt-in servers. It cannot auto-add a missing `mcpServers` entry, because the
command path is install-specific. If tools still fail:

1. Read (do not edit) `~/.kiro/agents/kirocrew.json` for `kirocrew-core` and
   `kirocrew-cron` under `mcpServers`, plus `kirocrew-computer` only when
   Computer Use is enabled and supported; check for matching `@`-prefixed
   entries under `tools`
2. Check that your own server is listed and on under **MCP Servers**,
   which also lists the servers in
   `~/.kiro/settings/mcp.json`
3. Re-run `kirocrew setup --agent-only`

The doctor also runs a live handshake probe against each managed server and
prints the child's stderr tail on failure, which is usually where the real cause
(an import error, a bad path) shows up.

If a session is refused with `kirocrew-core is withheld by <source>:
<restriction>; <remedy> ...`, a declaration of `kirocrew-core` carries a setting
that a per-session copy of the server cannot keep — `disabled: true`, a
`disabledTools` list, a `type` other than stdio, or another key only kiro-cli
reads. `<source>` names where it lives:
the agent spec, the global MCP settings (`~/.kiro/settings/mcp.json`), or the
project's MCP settings. Session-scoped tools such as skill search need that
per-session copy, so the session is refused instead of silently losing them.
Remove the restriction the way the message names, then start a new session.

### A server's tools are not there yet on a chat's first message

A new chat's first message is sent as soon as Kiro Crew's own MCP servers are
ready. The first message after you re-open a saved chat is sent the same way.
Neither message waits for the servers you added, so one that is slow to start
may still be connecting while the agent works on that message. (The few servers
Kiro Crew attaches to the session itself, a Connection's bridge for example, get
a wait of at most 5 seconds.) On the Codex harness a new chat's first message
waits for all of the chat's servers, yours included, for up to 30 seconds, and so
does the first message after you re-open a saved chat: Codex offers a message
only the tools of the servers that are ready when it starts.

The agent is told which of the chat's servers it cannot use and why: still
starting, failed to start, waiting for a sign-in, switched off, or left out by
your organization's MCP registry. It is told on every message while a server is
still starting, with each such server by name (up to 256 of them), and once when
a server settles in one of the other states. When your request needs a server
that is still starting, the agent waits for that server
with the `mcp_server_wait` tool (up to 90 seconds in one call), then uses its
tool and finishes the request in the same reply. If the server is still not
ready after that, the agent says so and you can ask again a moment later. (On
the Codex harness a server that finishes starting during a message is offered
from your next message, not in that reply.) For a
server in any other state it does not wait: it tells you what is true of the
server and does what it can without it. For one that failed to start, it tells
you that **Reconnect** on that server's row of the **MCP Servers** page shows its error
if the page lists the server (one only a custom agent declares has no row there),
and that in a dashboard chat the chat menu's **MCP servers** list shows the error
from this chat's session. The error itself is never passed to the agent.

A first message that cannot carry that note still waits for your servers, for at
most 5 seconds, as every first message did before: `kirocrew chat` in a
terminal, a Side Chat question, a reply thread under a Bot's message, a slash
command sent as a chat's first message, and an agent with more than 256 servers
of its own. A server that will not start (switched off, or left out by your
organization's registry) is never waited for.

A server that failed to start usually stays failed for that chat. (One that
failed over a missing or refused credential may be tried again.) If the
**MCP Servers** page lists it, check its row and its command there. Then start a
new chat.

A sub-agent and an unattended run (a schedule, a webhook) still wait briefly for
the agent's servers before their first prompt, because such a run may have only
one turn. On an agent harness that reports no server states, the agent is told
nothing about them.

### An MCP tool says a path under `$KIROCREW_SCRATCH` does not exist

A chat stages a file or folder in its scratch directory (`$KIROCREW_SCRATCH`)
and passes that path to a tool of an MCP server you added, which the MCP
gateway shares across chats. The tool answers that the path does not exist or
is not a directory, while the same call on a copy outside the scratch directory
works.

On Linux and macOS this is by design. Each session's scratch is private: the
sandbox hides the whole scratch root and opens only that session's own folder
inside it. A shared server runs once for every chat, in a sandbox of its own
with no such folder, so it cannot see any session's scratch. Kiro Crew's own
tools are not affected.

Copy the file or folder into a new folder under `~/.kiro/crew/workspace/`, pass
that path to the tool, and delete the copy when you are done with it. The
agent's instructions say to do this.

### MCP tools missing on an enterprise (work) account

If the probe above reports every server healthy but the tools are still absent in
sessions — no `spawn_run`, no `cron_add`, no `learn_add` — and your Kiro account
is a work account signed in through IAM Identity Center, your administrator has
almost certainly allow-listed MCP servers through an MCP registry. In that mode
the agent engine connects only to servers marked `"type": "registry"`, and it
drops the rest without an error. Before registry mode is declared, a Kiro Agent
chat whose required managed server the registry filters refuses to start and
names that server instead. The local probe cannot see this because it spawns the
servers directly.

```bash
kirocrew config set agent.mcp_registry_mode true
kirocrew restart
```

Your administrator also has to add `kirocrew-core`, `kirocrew-cron` and
`kirocrew-computer` to the registry under those exact names. `kirocrew doctor`
prints an `MCP Governance (enterprise)` section on Identity Center hosts with the
current state. Full walkthrough, including the registry JSON your administrator
needs: `docs/guides/enterprise-mcp-governance.md`.

### A server from your organization's MCP registry shows "Not checked"

A server you installed from your organization's MCP registry (through Kiro IDE or
the Kiro CLI) shows **Not checked** on the **MCP Servers** page, with no
command. That is expected. The Kiro CLI wrote it into `~/.kiro/settings/mcp.json`
as a pointer, `{"type": "registry"}`, and loads the real server from the registry
when a session starts. Kiro Crew cannot read the registry, so the dashboard does
not start or check that server itself.

Kiro Crew passes the pointer on unchanged. To see whether it connected, ask an
agent to use one of its tools. Sessions on the Claude backend do not load registry servers. On the KAS
backend the engine starts the server once your organization's registry lists
it, but only for an agent that loads it. The `kirocrew` agent does. Any other
agent needs the server in its own `mcpServers` or `"includeMcpJson": true` in
its file (or `"useLegacyMcpJson": true` if it has that key; never both), and
`tools` that reach it. Details: "Your own MCP servers in registry mode" in
`docs/guides/enterprise-mcp-governance.md`.

### A remote MCP server shows "Not checked"

Remote MCP servers that authenticate with OAuth — Atlassian, for example — can
show **Not checked** on the **MCP Servers** page while working perfectly in
chat. Nothing is wrong with the server. The status describes what the dashboard
can see, not what the server can do.

The agent engine runs the OAuth flow. On KAS, Kiro Crew keeps the resulting grant
in its own encrypted vault (`agent.kas_persist_mcp_sign_in`, on by default; off, the
grant stays in the engine's memory). The dashboard's status probe connects without
a token, so the server answers `401`, and the page then checks separately whether a
grant is held: it shows **Signed in** when one is, and **Sign in needed** when
none is. A **Sign in needed** row that says it can't be signed in to from here
cannot sign that entry in as it is set up (its details say why). **Not checked**
means that check could not answer, for example because
the entry sends its own headers or the vault could not be read; it does not
tell you whether a chat can sign the server in. With persistence
off, the page cannot see a grant held only in the engine's memory.

To find out which one you have, first try one of the server's tools in a Kiro
Agent chat: if it works, the server is authorized. If it fails, act on what the
server's row on **MCP Servers** (or its card under **Settings → Connections & MCP**)
shows:

| The row or card shows | What to do |
|---|---|
| A card under **Settings → Connections & MCP** | Follow the card: **Connect**, or **Disconnect** then **Connect** when its sign-in was refused. If the card says chats sign in separately, use the chat row below. |
| A note that Kiro Agent chats do not use a sign-in made there | Skip the row's buttons and sign in from the chat (last row). |
| **Sign in needed** or **Can't connect**, with **Sign in** | Click **Sign in**. |
| **Sign in again** in the server's details | Click it. For a sign-in Kiro CLI or Kiro Agent saved, it checks that sign-in first and asks for consent only when it stopped working. For one Kiro Crew holds, it always asks for consent and replaces the refused sign-in; the details can show it next to an error such as `tools/list: HTTP 401`. Then retry one of the server's tools in a Kiro Agent chat: that is what uses the renewed sign-in. **Check all** checks without a sign-in, so a server that answers it reads **Connected** again, and one whose anonymous `tools/list` fails can keep showing **Can't connect**. |
| **Signed in**, no button, and tool calls fail with a reconnect error | Kiro Crew holds that sign-in and the provider refused it. The row offers a new sign-in once a tool call has been refused since the gateway started, so retry the tool once, then press **Reconnect** in the server's details. A chat cannot renew this sign-in. |
| "It can't be signed in to from here." | The row cannot sign that entry in as it is set up; its details say why. |
| No button and none of the above | Send a message in a Kiro Agent chat that names the server. A browser sign-in shows an **Authorize** banner; approve it, then try the tools again in that chat. An entry set to `oauth.mode: client-credentials` asks for no consent: check its configured client secret, then retry the tool. Other harnesses show no such banner. |

A server that is genuinely broken reads **Can't connect** or **Can't start** with
the reason under it, not **Not checked**.

### A remote MCP server cannot be reached on a network with a proxy

Where the only way out is an HTTP proxy, Kiro Crew uses it for remote MCP servers: for
the **Check** on the MCP Servers page and for the tools in a chat with the Kiro Agent.
It reads `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` from the environment the gateway
starts with. If none is set, it uses the proxy in the Windows or macOS settings.

- A server on your computer or in your private network is reached directly.
- A host in `NO_PROXY` is reached directly.
- **"The HTTP proxy ... answered HTTP 407"** means that the proxy asks for a user name and
  a password. Put them in the variable: `HTTPS_PROXY=http://user:password@proxy.example.com:8080`.
- **"answered HTTP 403" or "502"** comes from the proxy: ask who runs it to allow the host.
  If your computer can look the host up itself, the proxy is asked for the host's address,
  not its name. A proxy that allows by name only can refuse that.
- Only an `https://` address goes through the proxy. An `http://` address is reached directly.
- A value without a scheme, such as `proxy.example.com:8080`, is used as `http://proxy.example.com:8080`.
- A setup (PAC) script or a SOCKS proxy alone is not used. Set `HTTPS_PROXY` instead.

Restart the gateway after a change to a variable, then start a new chat.

### Atlassian says "Access denied: Your organization admin"

These messages come from Atlassian, not Kiro Crew: the organization's admin has
limited Atlassian's MCP server and this install is not allowed yet. The wording
below is quoted from Atlassian's docs; the fixes are made in Atlassian
Administration under **Connectors → Atlassian MCP server**.

- **"Access denied: Your organization admin must authorize access from
  [redirect URI] to cloudId: [cloudId]."** The redirect address this install
  signs in with is not on the organization's Domains list. The admin adds it
  with **Add domain**. The Atlassian card shows the address under the warning
  triangle beside **Connect**.
- **"Access denied: Your organization admin has not authorized the [permission
  name] permission."** The Read, Write or Search permission that call needs is
  blocked for that app. The admin allows it on the **Permissions** tab; Atlassian
  says the change applies at once, with no reconnect.

The full list to hand the admin, including the IP allowlist and what the sign-in
asks for, is the
[Atlassian organization admin checklist](connections.md#atlassian-organization-admin-checklist).
When the card instead says Atlassian refused the sign-in because it was either
declined or not allowed by the organization's admin, start with the same
checklist: Atlassian's `access_denied` answer means either.

### Dashboard not loading

```bash
kirocrew status                          # is the gateway running?
kirocrew logs -n 200                     # what did it log before it stopped?
curl http://localhost:5476/api/health    # is it answering? (default address: use your gateway's own address and port)
```

If the port is taken by something else, either stop that process or run Kiro Crew
on another port with `KIROCREW_PORT`.

### Slack not responding

- Verify `~/.kiro/crew/.env` has current `SLACK_APP_TOKEN` and
  `SLACK_BOT_TOKEN` values
- Check that `KIROCREW_OWNER_ID` is your user ID **in the workspace where the
  bot is installed**. Only the owner is authorized, so a user ID copied from a
  different workspace silently matches nobody
- Confirm the Slack app has Socket Mode enabled
- Run `kirocrew gateway -vv` for debug output

### Context window filling up

To compact a chat yourself, open the context meter under the message box and
press **Compact now**, or send `/compact`. Your messages stay on screen; the
agent continues from a summary of them. The button is not shown on a backend
that has no manual compaction, and it waits while a response is running.

Kiro Crew auto-compacts at `session.autocompact_pct` context usage (70% by
default for a new install — an existing `config.json` keeps whatever value it
already stores, which for installs created before this default changed is
`90.0`; check with `kirocrew config get session.autocompact_pct`). The KAS
backend is the exception: at this global setting it decides when to compact
on its own. A threshold set for one chat (its context meter) or by its agent
makes Crew compact the chat at that threshold with `session.compaction_method`
(below), when the KAS engine offers the compact command. Background compaction (`session.background_compaction`, on by default)
can take over instead, only for a KAS dashboard chat that is not a cron,
Incognito or Temporary chat, whose model window is known and at least 400,000
tokens, and whose effective auto-compact setting (the chat's, its agent's or
this one) is 50% or more. Then, with that setting capped at 80% as the switch
line, Crew writes a summary in the background from ten points below it. At the
start of a later turn whose usage is at or over the line, once that summary is
ready, it switches the chat to a fresh session seeded with the summary; a turn
that starts while the summary is still being written runs on the old session. A chat outside those limits, or a session whose summary was
dropped, compacts as an ordinary KAS chat does (above). If compaction fires often:

- Reduce always-on skills, which consume context in every session
- Check memory size: large preferences and project files eat into the budget
- Keep `skills.lazy_load` on (the default) so a large skills set injects only a ranked top-K
  instead of the whole catalog
- Lower `session.timeout_secs` to recycle sessions more often
- If one compaction takes minutes on a large window, set
  `session.compaction_method` to `soft` (Settings → Chat → Advanced →
  **Compaction Method**): when a dashboard chat crosses the auto-compact
  threshold, it then first tries a fresh session that carries only its recent
  turns, with no summary call. Older turns leave the agent's memory; the
  transcript on screen stays whole. It does not change a Claude Code chat,
  which always compacts in place, an idle compaction, which always runs
  native, a KAS chat that follows the global threshold, where KAS summarizes on its
  own (see above), or a KAS chat background compaction covers,
  where Crew writes a summary in the background and switches sessions between
  turns. When the fresh session would not free enough context, or is not
  allowed (another chat type, held background work), native compaction runs
  instead; if the fresh session fails to start, the chat keeps its old session
  and context and tries again later

### Build failures

Building and testing apply to a Kiro Crew source checkout, not to an installed
package. The backend's test tools live in the `dev` extra, so a plain
`pip install -e .` has no `pytest`. Install with `pip install -e ".[dev]"` and run
the tests your change can break with `python3 scripts/local-gate.py`; the
[install guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/install.md#b-from-source-development)
and
[CONTRIBUTING.md](https://github.com/kirodotdev/KiroCrew/blob/main/CONTRIBUTING.md#tests)
have the full recipe.

Frontend:

```bash
cd website && npm install && npm run build 2>&1 | tail -20
```

Node must be `>= 22.12`, the floor Vite and Rolldown declare in
`website/package-lock.json`; an older Node fails the Vite build. Python must be
`>= 3.12`.

### Embedding model download failed

The embedding model (about 610 MB) downloads in the background over HTTPS from
the Kiro Crew CDN on gateway startup and is sha256-verified. A failed download
retries with exponential backoff (up to 6 attempts) and again on every gateway
start. If it keeps failing:

- Run `kirocrew doctor`, which probes the resolved model URL and reports
  reachability
- Check outbound HTTPS connectivity. No git or cloud SDK is involved
- Mirrored or airgapped hosts: point `KIROCREW_EMBED_MODEL_URL` (or
  `memory.embed_model_url`) at a mirror hosting the GGUF. The sha256 pin still
  verifies whatever is downloaded
- To run a different model entirely, set `memory.embed_model_path` (see below).
  The default model is then never downloaded at all
- Click **Retry** beside the error on the Embedding Model card (the **Settings**
  tab of **Settings → Memory**), or do nothing: it retries on the next gateway
  start
- Coming from an install that used Ollama for embeddings? The download is
  usually skipped: Kiro Crew finds the identical model in the local Ollama blob
  store and copies it (sha256-verified) instead of re-downloading

### Embeddings not working

- Run `kirocrew doctor`, which checks the bundled embedding runtime and whether
  the model file is present. Embeddings themselves are always on and cannot be
  disabled, so there is no switch to check
- If `KIROCREW_SKIP_MODEL_DOWNLOAD=1` is set, the model never downloads. Unset
  it, or copy the model in from a machine where it is not set
- While the model is absent, memory falls back to keyword search. That is
  expected rather than an error, and semantic search resumes once the model
  lands, with no restart

### Using your own embedding model

Point `memory.embed_model_path` (or `KIROCREW_EMBED_MODEL_PATH`) at an absolute
path to a local GGUF, and set `memory.embedding_dim` to that model's output
width:

```json
{
  "memory": {
    "embed_model_path": "/home/you/models/bge-m3-q8_0.gguf",
    "embedding_dim": 1024
  }
}
```

What changes when a custom model is configured:

- The bundled model is never downloaded or installed, so your model survives a
  default-model version change.
- Stored embeddings are regenerated automatically, because the model change
  alters the vector space. Vector memory clears its stale vectors and re-embeds
  in the background; the Knowledge Library re-embeds items whose signature no
  longer matches on its next watcher sweep. Affected entries stay
  keyword-searchable throughout, and an interrupted re-embed resumes on the next
  sweep.
- The Embedding Model card (the **Settings** tab of **Settings → Memory**)
  reports `custom` as the model source and shows the path. It does not offer a
  retry, since retrying would fetch the bundled model, which is not the one in
  use.

You can also set the path from the dashboard (Memory → Embedding Model), which
validates it, refuses protected locations, probes the model's real width, and
re-embeds stored vectors in the background with no restart. While
`KIROCREW_EMBED_MODEL_PATH` is set, the dashboard refuses to change the model,
because a config write could not take effect.

Common problems:

- **The doctor says the custom model is unusable.** The path is relative,
  missing, a directory, or too small to be model weights, and the exact reason is
  printed. A broken path deliberately does **not** fall back to the bundled
  model: doing so would silently swap your vector space and re-embed your whole
  corpus because of a typo. Embeddings stay unavailable (keyword search still
  works) until the path is fixed.
- **Embedding-model dimension mismatch.** Set `memory.embedding_dim` to the output width named in the error. The width is checked at load so a mismatch is a loud refusal rather than an unexplained loss of semantic search.
- **You swapped models but nothing re-embedded.** The vector-space identity
  is `<label>:sha256:<digest>` of the model file's bytes, so a different model
  under the same name and size is detected on its own; `memory.embed_model_id`
  is only the label and cannot pin the old space. Applying the model from the
  dashboard (Memory → Embedding Model) records the new digest together with
  `memory.embed_model_stamp`, and an unchanged file reuses that digest at
  startup without re-reading the weights. A file replaced behind a stale stamp
  is re-hashed off the event loop. Status reports the model as unverified while
  that check runs and recovers automatically after it succeeds; applying the
  model again is not required.
- **Status warns about inherited legacy vectors.** Older model identities used
  the file name and size, so they cannot prove which weights produced the
  vectors. If you changed weights before upgrading, reapply the same file in
  Memory settings to rebuild inherited vectors while keeping memory text.

### High memory usage with embeddings

About 700 MB of RSS is expected while the embedding model is loaded. One copy is
shared by vector memory and the Knowledge Library. The model loads lazily on
first use and stays resident afterwards.

### A chat with many MCP servers uses several GB

Each local MCP server is a process of its own, so a chat with many of them is
large from its first reply: measured on Windows, about 0.6 GB plus 0.11 GB for
each local server, which is 7 GB with 57 servers and 10.6 GB with 93. Linux and
macOS count memory differently, so the same chat reads a different size there.

The memory watchdog (`session.watchdog_rss_max_mb`, default 4096) recycles an
idle chat that grows past the limit. It takes a chat's size at its second
reading of the chat's process, about five minutes after the first. A chat that
is above the limit then is that large by design: it is left running, with no
notice in the chat, and recycled only once it passes twice that size. Such a
chat can therefore hold twice its starting size before it is recycled (14 GB
and 21 GB in the two examples). The gateway log has one `RSS footprint` WARNING
for each chat left running this way.

Once the watchdog has recycled a chat, it judges that chat by the limit alone
for the next 24 hours: if the fresh process is over the limit again it is
recycled again, and after three recycles in a row the watchdog stops, leaves
the chat running, and says so in the chat with the name of the setting.

To use less memory, turn off the local MCP servers the chat does not need.

### `~/.kiro/crew/scratch/` is using a lot of disk

Every agent process gets a directory under `~/.kiro/crew/scratch/` for its
temp files and its `$KIROCREW_SCRATCH` work products (clones, build logs,
screenshots). A directory is reclaimed automatically once every process
recorded in its `.owner` file has exited and nothing in it has been touched for
an hour, so short-lived sessions clean up on their own. A file dated more than a
day in the future (a test fixture can set one) counts as touched when that date
was set, not on that date, except on Windows, where it keeps the directory until
that date. On Linux a directory is also kept while any other running process
still uses it as its temp directory, as its working directory or through an open
file. The gateway log names it and that process in a WARNING line when a sweep
first keeps it for that process, then about once a day while it stays kept:
`agent-scratch: keeping '<name>': its owners are dead, but live pid <pid> still uses it`.
On a Linux host whose `/proc` is mounted with `hidepid=2`, a process can use the directory
without being listed, so there each such directory is kept until three weeks with no write,
unless the gateway holds `CAP_SYS_PTRACE` (root normally does, root in a container
often does not) or is in the mount's `gid=` group. In a user namespace neither counts.
A Codex runtime's private database directory goes sooner: when Kiro Crew stops
that runtime and finds none of its processes left, it deletes the directory at
once with the same checks, and leaves anything it cannot delete to the hourly
sweep.

A directory that holds a git repository (a clone, a linked worktree, a workspace of checkouts, a bare repository) keeps only its work. Before the sweep deletes it, it runs git on each repository in it:

| Repository | What is saved |
|---|---|
| Clean, every commit on a remote-tracking branch | nothing; the directory is just deleted |
| Commits no remote-tracking branch has (no remote: every commit) | a `git bundle` of those commits |
| Staged, unstaged or untracked changes | two patches: what is staged against `HEAD`, and the work tree against the index with untracked text files; untracked binary files are listed, not saved; ignored files (`.gitignore`, `.git/info/exclude`, and your own global `core.excludesFile`) are not kept |
| A linked worktree | its patch, and a detached commit no branch has; then `git worktree remove` in its repository, so that repository lists no stale worktree |

The saved work goes to `<data home>/rescue/<UTC time>-<its own name>/`: `manifest.json` (the source path, each repository's path, branch, `head` and `patch_base` commit, and how to restore), plus `<n>.bundle`, `<n>.staged.patch` and `<n>.patch`. No sandbox tier hides this folder, so you, a conductor or a Bot can list, read and delete it. Every agent session can read it too, so one session's uncommitted changes are open to the others; scratch kept them private to their session. Each WARNING line names it: `agent-scratch: saved the unpushed and uncommitted work of <path> to <entry> and deleted the rest`. A directory with nothing to save logs `agent-scratch: deleted <path>: its <n> git repositories held no unpushed or uncommitted work`.

To restore, start in a clone of the same remote (a new `git init --object-format=<object_format>` when the manifest lists no remotes; for a linked worktree, the repository the manifest names in `repository`, restored first from its own record in the same entry when `repository_in_this_entry` is true). Run `git fetch <entry>/<n>.bundle 'refs/*:refs/rescued/*'` (a repository with more than one remote gets a self-contained bundle, `bundle_self_contained`, that a new `git init` can fetch), adding `'HEAD:refs/rescued/HEAD'` when the manifest says `bundle_has_head`. Commits that only a reflog still named (made on a detached `HEAD` and left, or a branch tip a reset replaced) are in `<n>.reflog.bundle`: fetch it with `'refs/rescued/*:refs/rescued/*'`. Check out the commit named in `patch_base` (for a linked worktree, `git -C <repository> worktree add <new dir> <patch_base>` and work there; when it is null, run `git switch --orphan <unused branch>` first; a new `git init` is already on one, and for a linked worktree run `git -C <repository> worktree add --orphan <new dir>`), run `git apply --index <entry>/<n>.staged.patch` when it exists, then `git apply <entry>/<n>.patch` when it exists. `git apply` skips a submodule's commit, so then run `git checkout <head>` inside each submodule with the `head` its own record names.

An entry is deleted 14 days after its time. While the folder is larger than `agent.scratch_rescue_cap_gb` (default 10 GB), the oldest entries are deleted first (never one the same sweep saved: work that does not fit in what is left is kept whole in `.quarantine` instead), each with a WARNING line `agent-scratch: deleted <entry> to keep <rescue> under its <n> GB cap`. Copy out what you want to keep.

Git runs inside Kiro Crew's sandbox, with system and global config off, every hook, filesystem monitor, pager, diff driver and filter the repository names switched off, no network, and a 10-minute limit per command. On a host with no sandbox (Windows, or a Linux without user namespaces) git cannot run there, so every such directory is kept whole in `.quarantine`, as before.

When git is missing, fails or times out, when a repository's git directory, objects or refs lead outside the directory (through a link, for example), when a linked worktree's repository does not list it, when a repository holds more than one stash, an untracked file the gateway cannot read, a merge, rebase, cherry-pick, revert or bisect in progress, files marked assume-unchanged or skip-worktree, local Git LFS objects, a submodule repository with no checkout, a linked worktree outside the directory, a git directory inside it whose checkout is elsewhere (or `core.worktree` pointing elsewhere), a tracked file replaced by a directory, or is a bare repository with worktrees inside it, when something writes into the directory while git reads it, or when the work alone is larger than the cap, the whole directory is moved into the `.quarantine` directory beside the others instead, as before, and the log says why: `agent-scratch: could not save only the work of <path> (<reason>); keeping it whole`. A quarantined tree is named `<UTC time of the move>-<its own
name>`, and deleted from there 14 days after the move (later, if something was
written into it in the last hour). The gateway log names every move in one
WARNING line, so it is written at the default log level: `agent-scratch: moved
<name> to <path in .quarantine> instead of deleting it`, with the date it will
be deleted. The delete at that date logs a WARNING line too: `agent-scratch:
deleted <path>, whose quarantine expired`. `.quarantine` is inside the scratch folder, which sandboxed agents cannot see.

Each hourly sweep also converts what is already in `.quarantine` (from an older version, or one a gateway restart lets it try again): a tree that holds a git repository and has had no write for an hour gets its work saved in `rescue` the same way and is deleted. The sweep removes `.quarantine` once it is empty.

A directory with no `.owner` file has no process to check, so it is never
deleted in place either: once nothing in it has been written for 7 days it is
handled the same way: its work is saved in `rescue` when it holds a git
repository, and otherwise it is moved into `.quarantine`, whose WARNING line says it has no owner
record. This happens only in the default scratch directory, and only to a
directory named the way Kiro Crew names one: eight hex characters, such as
`0123abcd`, or, from older versions, a label, a dash and eight hex characters
with at least one letter (`runtime-0123abcd`). A folder you made or cloned
there under any other name is left alone (a dated name such as
`backup-20261105` is not a Kiro Crew name), as is any folder with no `.owner`
file under `KIROCREW_SCRATCH_ROOT` (Windows only, below), which can hold folders
of your own.
`kirocrew doctor` counts the ownerless folders the sweep keeps this way, under
**Unowned scratch folders**, with their total size and how long ago the oldest was
last written. It deletes nothing: remove the ones you no longer need yourself.
On Linux such a directory is also kept while a running process still uses it,
as above; macOS and Windows have no such check, so a process that uses one
without writing to it for a week finds it moved.

The quarantine keeps the work, not what tools rebuild from it. Each kept
directory loses its `node_modules`, `__pycache__`, `.pytest_cache`,
`.mypy_cache`, `.ruff_cache`, `.tox` and `.nox` directories, its Python
virtual environments (any directory holding a `pyvenv.cfg` file and no git
repository) and its pytest temp directories (`pytest-of-*` at its top), on
every hourly sweep. It also loses native build output: SwiftPM `.build`
beside a `Package.swift`, Gradle `.gradle` and `build` beside a
`build.gradle(.kts)` or `settings.gradle(.kts)`, Cargo `target` beside a
`Cargo.toml`, and Xcode DerivedData (a folder named `DerivedData`, or directly inside one,
holding only `info.plist` and Xcode's own folders, at least one `Build`, `Index.noindex`, `Logs` or `SourcePackages` folder). And it loses tool caches: npm's
`_cacache` (holding `content-v2` or `index-v5`), Node's `node-compile-cache`,
and any directory holding a valid `CACHEDIR.TAG` file (one that starts with
`Signature: 8a477f597d28d172789f06886806bc55`). So edits under
`node_modules` are not kept and a
dependency installed inside `.quarantine` is removed again. Nothing inside a
`.git` directory is touched. A repository that sits only inside one of those, such as
the throwaway ones a test suite creates, does not count, so a directory whose
only repositories are there is deleted at once. Run `npm ci`, recreate the
venv or rebuild after restoring one. To keep the work, move the
directory out of `.quarantine` before that date (copying files out of it does
not delay the delete), or commit and push it from there; to restore it for its
session, move it back beside the others under its original name.

Git records a linked worktree (one made with `git worktree add`) and its
repository by their full paths, so moving the directory breaks that link. Git
fails with `fatal: not a git repository` in a worktree whose repository moved
with it, and in a worktree elsewhere whose repository is in it; a worktree in
it whose repository is elsewhere still works, but that repository lists it as
`prunable`, and a `git worktree prune` there drops it. Before you commit or
push from such a worktree, in `.quarantine` or after you move the directory
out, run `git -C <repository> worktree repair <worktree>` with the paths they
have now, once for each worktree; the move line in the gateway log names this
command. A directory moved back under its original name needs no repair,
unless you already ran the repair in `.quarantine`: then run it again.

One directory is never reclaimed this way: the background runtime's tree is shared by every
dashboard session and is handed on from one runtime to its replacement, so it
lives as long as the gateway does and is never pruned while a session might
still need it. It is usually the oldest and largest directory there, and its
`.owner` names a process that is still running. The other directories belong to
ordinary agent processes and are reclaimed by the normal rule above. If the
shared tree grows large, the fix is a gateway restart (a fresh tree is
started and the old one is reclaimed by the hourly sweep once its processes are
gone), or deleting large work products inside it that you know are finished.
Do not delete a directory whose `.owner` names a live process.

```bash
du -sh ~/.kiro/crew/scratch/*/ | sort -h | tail
```

#### Moving scratch off the system drive

On Windows the scratch tree lives on `C:` by default and can hold bulky,
disposable data (staged self-update installers, clones, build logs) that fills
the system drive. To relocate the whole managed scratch root to a data drive,
set `KIROCREW_SCRATCH_ROOT` to a real directory and restart the gateway:

```bash
# Windows (PowerShell), persisted for the user:
setx KIROCREW_SCRATCH_ROOT "D:\kirocrew-scratch"
```

The path is used as the scratch root itself. A value naming a drive/filesystem
root or a known system directory is refused and logged
(`KIROCREW_SCRATCH_ROOT=… is a system directory, ignoring`), falling back to the
default `~/.kiro/crew/scratch`. Redirecting the directory with an NTFS junction
or symlink is refused for safety, so this env var is the supported way to move
it. The target must be on a drive with access control (NTFS); a FAT/exFAT volume
is refused (`KIROCREW_SCRATCH_ROOT=… volume has no access control (FAT/exFAT)`)
because it cannot be locked to your account. `KIROCREW_SCRATCH_ROOT` is honoured on Windows only; it is ignored on Linux
and macOS, where scratch stays at the default `~/.kiro/crew/scratch`. Note
`KIROCREW_SCRATCH` (no `_ROOT`) is unrelated — it is an output written
for child processes, and setting it yourself does nothing.

Setting `KIROCREW_HOME` to a data drive relocates the whole data home,
scratch included, if you want it off `C:` rather than scratch alone. Some
folders stay under `~/.kiro` on `C:` whatever it is set to (see
[Folders beside the data home](../../../docs/guides/install.md#folders-beside-the-data-home)).

### Subagent completion event seems cut off

The completion event injected into the parent session is a bounded copy of the
subagent's transcript: `agent.completion_keep` defaults to `"head"`, keeping the
first `agent.completion_keep_chars` characters (3000 by default). When that cap
drops content, the event carries a short preview plus the full transcript's file
path, and the parent is told to read the rest on demand (the `read` tool with
offset/limit, `grep`, or the `spawn_status` MCP tool) rather than re-running the
subagent.

To change how much is previewed and which end is kept:

```bash
kirocrew config set agent.completion_keep tail        # keep the conclusion
kirocrew config set agent.completion_keep_chars 5000  # 0 disables truncation
```

The full transcript lives at `~/.kiro/crew/subagents/<agent_id>/result.txt` and
is retained for a grace window (1 hour by default) after delivery so
`spawn_status`, `read`, and `grep` can pull the full text before the reaper
prunes it. Raise the window if you routinely read transcripts long after the
subagent finished:

```bash
kirocrew config set agent.subagent_result_ttl_secs 21600   # 6 hours
```

See [Subagents](subagents.md#completion-event-truncation) for the full
reference.

### "This conversation hit its turn limit and is paused"

A chat-channel conversation that drives too many turns inside one window is
latched, and every later message in it is refused with this text. It stops a
channel that has started answering its own replies. The default is 90 turns per
hour per conversation; dashboard, cron and subagent turns are not counted.

To continue, reset that conversation from the dashboard. Every reset verb
releases the latch, and so does a gateway restart. To change the limit, set
`KIROCREW_CHANNEL_TURN_CEILING` (turns; `0` turns the limit off) or
`KIROCREW_CHANNEL_TURN_WINDOW_SECS` (seconds) in `~/.kiro/crew/.env` and restart
the gateway.

### `kirocrew restart`: "Replacement gateway ... did not become ready within"

The replacement gateway is still running but did not pass its readiness check in
time, so nothing serves the dashboard yet. A slow host
can need longer than the default 60 seconds; set `KIROCREW_RESTART_READY_TIMEOUT`
to a number of seconds (clamped to 15–180) for the shell running
`kirocrew restart`. A replacement that dies early is reported at once and is not
helped by a longer wait: run `kirocrew logs -f` to see its startup.

### `kirocrew stop` / `kirocrew restart`: "The Kiro Crew desktop app ... runs this gateway"

The desktop app started this gateway and starts it again when it goes away, so
the CLI does not kill it: a stop would be undone and a restart would race the
app. Nothing is signalled. Restart it from the app (Settings → About → Restart
gateway), or quit the app to stop it. After the app has quit, both commands work
as usual.

### "Refusing to start: the Python standard library is shadowed."

Kiro Crew exits with status 2 when a file or directory on the import path has
the name of a standard-library module (an `asyncio/` folder or a `queue.py` in
the directory you launched from, for example). The message names the module,
where it resolved and which `sys.path` entry provided it. Move or rename that
module, or launch from another directory. The `import path:` row of
`kirocrew doctor` reports the same check.

### Kiro's Chromium exits at once on Linux

A browser step fails with `Kiro's Chromium exited with code <n>` followed by
the browser's own last stderr lines (redacted). When the cause scrolled past
those lines, the first `FATAL:` line is quoted ahead of them, after a `...`.
The common cause on Linux is a sandbox the kernel refuses:

**`No usable sandbox!`** -- the kernel refuses Chromium an unprivileged user
namespace. Ubuntu 23.10 and newer ship
`kernel.apparmor_restrict_unprivileged_userns=1`, which blocks Chromium's own
sandbox unless an AppArmor profile grants `userns` to that executable. Do not
reach for `--no-sandbox`: it runs the browser without its sandbox. On such a
host, follow Chromium's own instructions instead and attach a profile to the
exact path of Kiro's Chromium executable, which lives under Kiro Crew's data
home at `browser-harness/chromium/<version>/` (`~/.kiro/crew` by default;
`KIROCREW_HOME` overrides it):
<https://chromium.googlesource.com/chromium/src/+/main/docs/security/apparmor-userns-restrictions.md>.
The grant covers whatever file is at that path, and a browser update installs
a new `<version>` directory, so re-point the profile after one. The agent
sandbox's own profile
(`kirocrew service install`, `kirocrew sandbox install-profile`) covers the
gateway's launcher, not the browser; see
[the sandbox section of the install guide](../../../docs/guides/install.md#linux-the-agent-sandbox-and-unprivileged-user-namespaces).

**Exit 21, the profile in use on another computer** -- Chromium refuses a profile
whose `SingletonLock` symlink (under the profile directory, next to its
`SingletonSocket` and `SingletonCookie` siblings) names another host, without
checking that the process named is alive. A host whose name changes on restart
(a cloud VM, a container) leaves such a lock behind. Before every Linux and
macOS launch Kiro Crew reads that lock and removes it, with the two siblings,
when it names another host or a process on this host that is gone, and logs one
line naming the lock and the reason. A lock a live process on this host holds
stays, as does one whose target is not Chromium's `<host>-<pid>`: those are
Chromium's own to judge. So an exit 21 that remains means a browser on this
host still holds the profile: close it, then retry. (Windows uses a different
lock, `lockfile`, which only a running process can hold; there a start first
asks a Kiro's Chromium that an earlier gateway run left on the profile to close,
and fails naming it when it does not.)

### Voice input stays off after a crash

If the gateway died while loading the speech-to-text model, the next start does
not try again with the same speech runtime: voice input stays refused and the
reason names a marker file, `.load-in-progress.json` in the models directory
(`~/.kiro/crew/models/whisper/`). It clears when the speech runtime changes (a
reinstall). To try once more with the same runtime, remove that file. To stop
the attempts, turn `stt.enabled` off.

### Doctor warns about run directories without a marker

`run dirs: ... carry no .kirocrew-run-dir marker` counts run directories under
the workspace root that an older build left without a marker. The gateway only
reclaims marked directories, so these stay; above 1000 the row becomes a warning
and prints the manual move to do with the gateway stopped. Doctor itself deletes
nothing.

### Doctor warns that Windows long paths are off

On Windows, `kirocrew doctor` prints a `long paths:` row. It shows `off` unless
the registry value `LongPathsEnabled` is a DWORD of `1`, and Windows leaves it
at `0` by default. While it is off, a file whose full path passes 259
characters can fail to open or show as missing, for example a deep file in a
Bot's git worktree. To turn it on, open PowerShell as administrator, run the
command the row prints, then restart Kiro Crew:

```powershell
New-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem -Name LongPathsEnabled -Value 1 -PropertyType DWord -Force
```

This fixes it only in part: Windows lifts the limit just for programs built to
use long paths, such as Python 3.6 and later from python.org. Other programs
may still stop at 259 characters, and git needs its own `core.longpaths`
setting. The row is a warning only: it does not make doctor fail.

### Kiro Crew files belong to another account

`kirocrew doctor`, the gateway log, a refused `kirocrew gateway` start, Settings
and the New Bot dialog say that some files in your data home (`~/.kiro/crew`
unless you set `KIROCREW_HOME`) belong to another account, usually `root`, so
Kiro Crew can't read them. When the notice says the files "can't be used by this
account" instead, they are already yours but their permissions keep you out:
skip to step 6.

This almost always means Kiro Crew was started as root once, for example with
`sudo kirocrew ...`. `sudo` keeps your `HOME`, so that run wrote root-owned files
into your own data home. Kiro Crew refuses such a run, but it does not change
the owner of files back by itself: doing that as root inside a folder an agent can
write is not safe to automate.

To fix it yourself:

1. Stop running Kiro Crew as root. Start it as your normal account.
2. Stop Kiro Crew and every agent first, so nothing writes into the folder while
   you change it: `kirocrew stop`, then quit the desktop app if you use it, and
   check that no `kirocrew` or `kiro-cli` process is still running.
3. Find the folder to fix: use the folder the notice names (`kirocrew doctor`
   prints it too). Below it is written `<folder>`; put that path in its place.
   Use that real folder, not a link to it.
4. Check for files that have a second hard link. An agent could have linked a
   system file into the folder earlier, and stopping the agent does not remove
   that link:

   ```bash
   sudo find -P <folder> -xdev -type f -links +1
   ```

   It only lists files, and it runs as root so it can look inside folders the
   earlier root run left unreadable to you. This must print nothing. If it prints
   anything, stop here and do not run the next step.
5. Give the folder back to your account. This is your own action, run in your own
   terminal, as root, with Kiro Crew and every agent stopped:

   ```bash
   sudo find -P <folder> -xdev ! -user "$(id -un)" \( -type d -o -links 1 \) -execdir chown -h "$(id -un)" {} \;
   ```

   It changes only folders and single-link files on that folder's own disk that
   another account owns, and it never follows a link out of the folder. Do not run
   it while an agent is running: anything that can write the folder during the
   change can point it at files outside the folder.
6. Give your account read and write access to its own files again. Run this as
   your normal account, without `sudo`; it can only change files you own:

   ```bash
   chmod -R u+rwX <folder>
   ```
7. Run `kirocrew doctor` again. The data home owner check should now pass.

## Log Levels

```bash
kirocrew gateway          # WARNING only (default)
kirocrew gateway -v       # INFO: session lifecycle, context %
kirocrew gateway -vv      # DEBUG: full ACP events, message traces
```

`agent.log_level` sets the persistent default; `--verbose` overrides it for one
run. You can also change the level at runtime from the dashboard Logs page.

Tail a background gateway's output with `kirocrew logs -f`.

## Emergency Recovery

1. Stop the gateway: Ctrl+C, or `kirocrew stop` if it is running detached
2. Check the logs for the actual error: `kirocrew logs -n 200`
3. Reset sessions: delete `~/.kiro/crew/session_map.json`
4. Fix or reset config: `kirocrew config edit`, or delete
   `~/.kiro/crew/config.json` to fall back to defaults
5. Reconfigure from scratch: `kirocrew setup`

None of these touch `memory.db`, so your memory survives all five. To roll back
memory too, restore a snapshot: see
[Backup & Restore](snapshot-and-restore.md).
