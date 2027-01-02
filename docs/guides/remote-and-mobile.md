# Remote Hosts and Mobile Access

Run Kiro Crew on an always-on host (a VPS, a cloud VM, a Linux desktop, a spare
box) so the chat bot, cron jobs, and task runner keep working while your laptop
sleeps. Then reach the dashboard from wherever you are: an SSH tunnel for a
laptop, a named HTTPS tunnel for a phone.

Four parts, in the order you will need them:

1. [Run 24/7 on a remote host](#1-run-247-on-a-remote-host): host setup and install
2. [Reach it from a laptop or phone](#2-reach-it-from-a-laptop-or-phone): SSH
   tunnels, HTTPS tunnels, session lifetimes, installing as an app
3. [Keep it alive as a service](#3-keep-it-alive-as-a-service): systemd /
   launchd, plus the awkward-host recipe
4. [Troubleshooting](#4-troubleshooting)

---

## 1. Run 24/7 on a remote host

### Host requirements

- **OS**: any modern Linux distribution (Ubuntu 22.04+, Debian 12+, Fedora,
  CentOS Stream / RHEL 8+, CentOS 7, Amazon Linux 2 / 2023). macOS works too,
  with launchd instead of systemd.
- **Python**: 3.12 or newer (`setup.cfg` sets `python_requires = >=3.12`).
- **Node.js**: needed to build the dashboard bundle. `website/package.json`
  declares `"node": ">=22.12.0"`; `kirocrew doctor` fails below Node 22.12.0,
  unless it can tell that no harness you picked uses the Node on your `PATH`;
  then it warns. Startup logs a warning.
- **RAM**: there is no single published floor, because the footprint scales with
  concurrent sessions, spawned subagents, and MCP servers. Two figures from the
  code give you the shape of it: `session_background.py` recycles the shared
  background runtime once its process tree grows past 1536 MiB RSS
  (`BACKGROUND_RSS_FALLBACK_MB`), and the embedding model is loaded in-process
  from a ~610MB GGUF file. Measure your own steady state, then leave headroom:
  MCP cold starts and heavy tool calls spike well above it.
- **CPU**: a couple of vCPUs is fine for a single user; extra cores help with
  CPU-intensive tool calls and parallel subagent execution.
- **Architecture**: x86_64 or arm64.

### Install the basics

```bash
# Debian / Ubuntu (python3-venv is a separate package here)
sudo apt-get update && sudo apt-get install -y git tmux python3 python3-pip python3-venv

# Fedora / CentOS Stream / RHEL 8+ / Amazon Linux 2023 (python3 may be 3.9;
# python3.12 gives the 3.12+ the backend needs)
sudo dnf install -y git tmux python3.12 python3.12-pip

# CentOS 7 / RHEL 7 (yum; base repos ship only Python 3.6, which is too old —
# install a newer interpreter yourself first, e.g. with mise)
sudo yum install -y git tmux
curl https://mise.run | sh && mise use -g python@3.12
```

The Python packages above, and the mise step on CentOS 7, are for the
[from-source install](#install-kiro-crew) below; keep git and tmux either way.
The one-line `curl … | sh` installer needs none of them: it provisions its own
Python 3.12, with no package manager or sudo, and that interpreter runs on
old-glibc distros such as CentOS 7. To run it on a system Python 3.12+ instead,
pass `--system-python` (see
[One-line install](install.md#a-one-line-install-fastest)). Install Node.js from your
distro, [nodejs.org](https://nodejs.org/), or a
version manager such as [nvm](https://github.com/nvm-sh/nvm). `tmux` is handy
for a first smoke test before you install the service.

Set your git identity if you plan to let the agent work on repos on this host:

```bash
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
```

### Install the agent backend

Kiro Crew drives its agent over ACP (`agent.provider = acp` is the only
provider). The default harness is KAS, which runs Kiro Crew's own bundled
engine; `agent.acp_backend` selects another one (see
[local-and-hosted-models.md](local-and-hosted-models.md) and
[custom-llm-backend.md](custom-llm-backend.md)). No `kiro-cli` is needed: sign in to Kiro on the dashboard's **Kiro account** page, or run
`kirocrew kas login` on the gateway host.

The credentials Kiro Crew itself reads from `~/.kiro/crew/.env` are chat-platform
and owner-identity credentials (`SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`,
`KIROCREW_OWNER_ID`, and the equivalents for Discord / Telegram / Teams / WeCom
/ Webex). On the default harness there is no model API key to configure: Kiro
Crew's own sign-in owns the model credential.

Two channels do not travel to an arbitrary remote host. **iMessage** needs the
gateway on a Mac running macOS 14 or newer, with Full Disk Access and Automation
granted to whatever launched it, so a Linux VPS cannot serve it at all
([imessage-integration.md](../../src/kiro_crew/docs/imessage-integration.md)).
**WhatsApp** runs anywhere, but it is not in the base install: it needs the
optional `neonize` dependency (`pip install ".[whatsapp]"`) and a one-time device
pairing from **Settings → Messaging Channels → WhatsApp**, so reach the remote dashboard
first (part 2 below) and scan the rotating code from there
([whatsapp-integration.md](../../src/kiro_crew/docs/whatsapp-integration.md)).

### Install Kiro Crew

Same two steps as a local machine (Python backend plus the React dashboard
bundle). See the [install guide](install.md) for the full walkthrough:

```bash
git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git
cd KiroCrew

# Build the frontend bundle and stage it into the package
cd website && npm install && npm run build && cd ..
PYTHONPATH=src python3 -m kiro_crew.frontend stage .

# Install the backend (ships the bundled dashboard)
pip install .

# Configure
kirocrew setup
kirocrew doctor            # verify everything, including kiro-cli and Node
```

`kirocrew setup` writes the resolved project directory to
`~/.kiro/crew/project_dir` so the CLI works from any working directory.

Embeddings need no setup step at all: they are always on and run in-process from
a bundled llama-cpp-python, and the model file downloads in the background on
first gateway start. There is no separate embedding service to install.

### Smoke test in tmux

Before you commit to a service unit, confirm the gateway actually boots:

```bash
tmux new -s kirocrew
kirocrew gateway
# Ctrl+B, D to detach; reattach with: tmux attach -t kirocrew
```

tmux survives an SSH disconnect but does **not** auto-restart on crash or
auto-start on reboot. Move to [a real service](#3-keep-it-alive-as-a-service)
once the smoke test passes, and **kill the tmux session first**: only one
gateway can own the dashboard port, which defaults to `5476`
(`src/kiro_crew/config/loader_credentials.py` `_DEFAULT_PORT`, overridable with the `KIROCREW_PORT`
environment variable). Two gateways on one port means the second one fails to
bind.

```bash
tmux kill-session -t kirocrew
```

### Move your state to the new host

A fresh install starts with no memories, preferences, lessons, or custom agent
configuration. After installing and running setup on the remote host,
`scripts/sync-to-remote.sh` copies selected Kiro Crew state from your local
machine. It does **not** copy `~/.kiro/agents/`; review and recreate any custom
agent specs separately. Run the helper **from the local machine**:

```bash
# Standard gateway port (the script's checked-in DEFAULT_PORT is 7779)
scripts/sync-to-remote.sh user@your-host.example.com 5476

# Or choose another dashboard port for a multi-host setup
scripts/sync-to-remote.sh user@your-host.example.com 7779

# Preview without transferring
scripts/sync-to-remote.sh --dry-run

scripts/sync-to-remote.sh --help
```

If you omit the port, the script uses its `DEFAULT_PORT` value, currently
`7779`; pass `5476` explicitly for the normal gateway port.

It is one-way (local overwrites remote). When `sqlite3` is available, it takes
an atomic SQLite `.backup` of `memory.db` rather than copying a live WAL, which
would land a torn database. Without `sqlite3` it warns and falls back to copying
the database plus its WAL/SHM sidecars, which is less safe while the local
gateway is writing. It also patches the remote `config.json` to
`dashboard.url = http://localhost:<port>` with `auto_open_browser` off (a
headless host has no browser to open), and syncs `sessions/` so your chat history
shows up on the remote dashboard. `--dry-run` prints every transfer without
performing it. Set `DEFAULT_HOST` at the top of the script if you do not want to
pass the target every time.

What matters, and where it lives:

| Category | Path | Why |
|---|---|---|
| Structured memory | `~/.kiro/crew/workspace/memory/` | `preferences.md`, `projects.md`, daily `history/` |
| Vector + FTS databases | `~/.kiro/crew/memory.db`, `memory_index.db` | Semantic/episodic memory (`vector_memory.py`) and the FTS5 index (`memory.py`) |
| Lessons | `~/.kiro/crew/memory.db`; legacy `lessons.jsonl` | Native lesson writes live in the vector store; copy a legacy JSONL separately |
| Workspace content | `~/.kiro/crew/workspace/knowledge/`, `kb-strategy/`, `kb-docs/`, `kiro-agents/`, `scripts/`, top-level `*.md`/`*.yaml`/`*.json` | Knowledge files, agent definitions and workspace scripts |
| Config | `~/.kiro/crew/config.json` | Model preferences, dashboard settings, and integration config. The sync overwrites the remote copy, then patches `dashboard.url`; inspect it for legacy inline credentials before copying |
| Skills | `~/.kiro/crew/skills/` | Custom skill definitions |
| Tasks | `~/.kiro/crew/tasks/` | Task runner state |
| Webhook hooks | `~/.kiro/crew/hooks.json`, `hooks/` | Script-hook definitions (`hook_runtime/script_hooks.py` `ScriptHookStore`) and their scripts |
| Cron jobs | `~/.kiro/crew/crons.json` | Scheduled recurring jobs (`cron.py`). Once copied, the jobs run on both hosts unless you pause them on one |
| Dashboard metadata | `~/.kiro/crew/folders.json`, `tags.json`, `tag_boards.json`, `autonudge.json`, `.vault/autonudge-row-digests.json` | Sidebar folders, tag vocabulary, kanban columns and auto-nudge state. The auto-nudge record goes with `autonudge.json` so the copied loops keep running; when this machine has none, the remote's is removed. A plain dashboard loop runs on the quiet-time schedule (`channel-host/scheduling-store/`), which is not copied: its old row arrives stopped `moved_to_schedule`, so it does not run on the remote |

> **Where lessons actually live.** Both stores exist and the vector store wins
> when it holds anything. Current `learn` writes go through
> `vector_memory.write_lesson()` into `memory.db`; `lessons.jsonl` is the legacy
> fallback and migration source. The sync helper copies `memory.db` but does
> **not** copy `lessons.jsonl`. If that legacy file exists, transfer it separately:
>
> ```bash
> rsync -az ~/.kiro/crew/lessons.jsonl user@your-host.example.com:~/.kiro/crew/
> ```
>
> Copying both preserves native lessons and any rows that have not yet migrated.

What NOT to carry over:

- `~/.kiro/crew/kiro_pids.txt`, `kiro_session_pids.txt`, and the
  `session_pid_<pid>.txt` / `.sig` sidecars: live PID tracking
  (`session_pid_tracking.py`), meaningless on another host and actively misleading if
  copied.
- `~/.kiro/crew/security_events.jsonl`: the tamper-evident SEL audit chain
  (`sel.py`); it belongs to the host that wrote it.
- `~/.kiro/crew/.env`, `.local_secret`, `trust/sel_hmac.key`: secrets. Re-enter
  channel credentials from the dashboard (or use `kirocrew setup --slack` for
  Slack); the other two are regenerated.

Keeping two hosts loosely in sync afterwards is just rsync (replace the SSH
target):

```bash
alias mc-sync='rsync -avz ~/.kiro/crew/workspace/memory/ user@your-host.example.com:~/.kiro/crew/workspace/memory/ \
  && rsync -avz ~/.kiro/crew/memory.db ~/.kiro/crew/memory_index.db user@your-host.example.com:~/.kiro/crew/'
```

Run it only while both gateways are stopped, or you will copy a live WAL-mode
database out from under a writer.

---

## 2. Reach it from a laptop or phone

The gateway binds `127.0.0.1` and stays there. `is_local_only()` in
`dashboard/urls.py` always returns `True` in this build, so **setting
`dashboard.url` does not widen the bind**: it only changes the host used in
generated links and adds that origin to the CSRF/WebSocket allowlist. The one
bind override is `KIROCREW_BIND` (an IP address, validated by
`bind_address_for()`), which exists for containers where published ports map to
a bridge interface; the official Docker image sets it. Both server paths mount
the token-auth middleware unconditionally, so a wider bind never exposes an
unauthenticated surface beyond the three token-free liveness probes
(`/api/health`, `/api/live`, `/api/ready`).

A governance policy can narrow both: the `bind_address` list refuses a
`KIROCREW_BIND` address it does not name (the gateway then binds `127.0.0.1`;
when a policy refresh stops permitting the address a running gateway listens
on, the gateway restarts once nothing is running, so the narrowed address
applies), and the `dashboard_origins` list drops an extra origin it does not name. An
LTS build allows neither until a policy names it. Tailnet access there
follows the policy's `capabilities.tailnet_origin` alone: until a policy turns it
on, `kirocrew tailnet up` and the dashboard card say "Tailnet is off by policy".

Everything below therefore works by putting something in front of loopback.

### SSH tunnel (laptop)

```bash
ssh -o ExitOnForwardFailure=yes -L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476" user@your-host.example.com
```

Then open `http://localhost:5476` locally. Your browser may try `localhost` on
either `127.0.0.1` or `[::1]`, so the command takes both and exits if it cannot:
another program on the one ssh missed would receive your sign-in link. If ssh
says a port is in use, free it and run the command again before you open any
link. On a computer with no IPv6, leave out the `[::1]` part. For a non-default
remote port, match both sides, and add `-N` (no shell) or `-fN` (background).
The commands in this guide reach a gateway listening on `127.0.0.1`, the normal
case. `kirocrew doctor`, run over SSH on the host, prints the command for the
address the gateway actually holds.

Pass `-C` to enable SSH transport compression. A hand-rolled tunnel gets no
compression by default, while Kiro Crew's own tunnel manager turns it on for
exactly this traffic (`src/kiro_crew/instances/ssh_tunnel_manager_child_text.py`): the
forwarded stream carries the dashboard SPA bundle plus all API/WS payloads,
which are highly compressible, and the gateway does not gzip at the HTTP layer.

To keep the forward in `~/.ssh/config`, give it a name of its own, so ordinary
shells to the host are not affected, then run `ssh -N kirocrew-tunnel`:

```
Host kirocrew-tunnel
    HostName your-host.example.com
    User user
    ExitOnForwardFailure yes
    LocalForward 127.0.0.1:5476 127.0.0.1:5476
    LocalForward [::1]:5476 127.0.0.1:5476
```

Works on macOS, Linux, and Windows (OpenSSH ships with Windows 10+; the config
file is at `%USERPROFILE%\.ssh\config`).

When the tunnel drops, the dashboard says it can't reach the gateway. Run the
`ssh` line again and the page reconnects by itself; if it then asks you to
sign in, open a new link from `kirocrew token` on the remote host.

A hand-rolled tunnel dies whenever the laptop sleeps. The desktop app can hold
it for you instead: **Keep an SSH tunnel to this crew open** starts ticked when
you add a crew in the **Add/Edit Remote Crew** form the "no gateway is answering"
dialog opens, or in **Set Remote Host…** on the app's own launch tab (where you
can also turn it off later), and the app keeps the forward up and rebuilds it
after sleep (macOS and Linux; see `website/electron/README.md`). With the local
gateway off, the app also opens it for a crew saved unticked when nothing else
answers or listens on that port at launch, until you quit or save the crew
unticked again.

If your browser reaches the dashboard on a *different* local port than the
remote one (`ssh -L 8777:localhost:5476`), the browser sends Origin
`http://localhost:8777`, which is not in the default allowlist. Opt that port in
with `KIROCREW_ALLOWED_LOOPBACK_PORTS` on the gateway host; the CSRF check
deliberately does not blanket-trust every loopback port, because a malicious
local page on an arbitrary port would otherwise pass it.

**Remote Crew panes through a forwarded dashboard.** The gateway reaches each
Remote Crew over its own forward on a local port of the *gateway* host, and the
pane loads `http://localhost:<that port>/` in your browser. When the browser is
on another machine and you forwarded only the dashboard port, nothing answers on
that port on your machine: the crew reads `connected`, but its pane times out.
The pane's error then says it cannot reach the port and names it. It also gives
an `ssh` line that forwards that pane's port, with the same number on both
sides. Run it beside your dashboard forward, with your gateway
host in place of `<gateway-host>`, or open the dashboard on the gateway host
itself. The desktop app does this for you when it holds the tunnel (**Keep an SSH
tunnel to this crew open**, above): it forwards each pane's port as the pane
opens, and again after Retry moves it.

### Named HTTPS tunnel (phone)

A phone cannot open an SSH port-forward, so put a tunnel provider in front of
the loopback port and point the bot's links at it. Use a **named** tunnel, not
an ephemeral one: a named tunnel keeps the same URL across restarts, so
`dashboard.url` stays correct and you do not have to re-edit config and restart
the gateway every time the tunnel reconnects. An ephemeral tunnel mints a fresh
random hostname on each start, which silently invalidates both `dashboard.url`
and the origin allowlist derived from it.

With [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/):

```bash
cloudflared tunnel login
cloudflared tunnel create kirocrew
cloudflared tunnel route dns kirocrew kirocrew.example.com
cloudflared tunnel --url http://localhost:5476 run kirocrew
```

With [ngrok](https://ngrok.com/docs) the equivalent is
`ngrok http --domain=kirocrew.example.com 5476`.

**If you use Tailscale, prefer `tailscale serve` over Funnel.** The two are not
the same and the difference is the whole security story:

- [`tailscale serve`](https://tailscale.com/kb/1242/tailscale-serve) publishes the
  dashboard **only inside your tailnet** — nothing is reachable from the public
  internet, you get TLS and a stable MagicDNS hostname, and who can reach it is
  governed by your tailnet ACLs. This is the better answer for the phone case.

  The guided path is in **Settings → Remote Crew → Phone access**. It supports
  Windows, macOS, and Linux gateway hosts, but it does not pretend that
  tailnet-wide administrator consent is a local setting. Before the one-click
  action appears, Tailscale must be installed and signed in, MagicDNS must be on,
  and the current MagicDNS name must appear in Tailscale's `CertDomains`. On a
  new tailnet the card links to the Tailscale HTTPS settings for the one-time
  administrator approval, then waits for **Re-check**. On a tailnet that
  requires device approval, a signed-in machine waits for an admin to approve
  it: the card says so and links to the Tailscale machines page instead of
  asking you to sign in again.

  Once those prerequisites hold, click **Set up & show QR** once. The dashboard
  enables its daemon-derived origin, which the running gateway trusts as soon as
  the setting is saved (it restarts through the gateway's formal single-flight
  restart path, and waits for the replacement listener, only when the running
  gateway still cannot hold the phone session), publishes through Tailscale Serve, verifies
  the mapping on `dashboard.tailscale.https_port` (443 unless set), and only then
  displays a short-lived sign-in QR. Tailscale creates and renews the private
  certificate after HTTPS is enabled; there is no certificate file to create or
  install manually. The action still refuses to replace a different service
  already mounted at `/` on that port.

  **Port 443 already taken.** When another service owns port 443 on this tailnet
  name, set `dashboard.tailscale.https_port` (for example `kirocrew config set
  dashboard.tailscale.https_port 8443`). The running gateway moves its trusted
  origin to `https://<name>:<port>` in place of `https://<name>` as soon as the
  setting is saved, and Kiro Crew then publishes, checks and withdraws only that
  port. Run `kirocrew tailnet down` before changing the port: Kiro Crew manages only
  the port it is set to, so a handler left on the old port stays until you remove
  it. Cookies are scoped by host name, not port, so every service on the same
  tailnet name receives the dashboard's cookies, as it already does on 443.

  The same click enrolls this machine's daemon-reported Tailscale login in the
  explicit allowlist and makes the phone session survive gateway restarts and
  application updates. Each request still has to resolve through the local
  Tailscale daemon as that allowed identity; persistence does not turn the QR
  into a tailnet-wide bearer session.

  If `config.local.json` overrides one of those settings, setup stops and names
  the key. **Fix this** shows each override next to the value that would apply;
  confirm it and only those keys are removed from `config.local.json`, then
  setup runs again.

  The basic CLI equivalent is:
  ```bash
  kirocrew config set dashboard.tailscale.enabled true   # once per machine
  kirocrew tailnet up
  kirocrew token                                         # the link to open on the phone
  ```
  This manual sequence keeps the config's selected session policy. The guided
  card is the path that safely discovers the local login and atomically enables
  identity-bound restart persistence without asking you to hand-edit an
  allowlist.
  `kirocrew tailnet up` runs `tailscale serve` for you — HTTPS on
  `dashboard.tailscale.https_port` (443 unless set) in front of the dashboard's
  loopback port — and prints the URL to open on your phone.

  The URL `tailnet up` prints carries **no session**, so opening it alone lands on a
  login you cannot complete from the phone. `kirocrew token` is the step that hands you
  one: with the setting on it prints a `https://<your-tailnet-name>/?token=…` line
  alongside the loopback one. Run it once the setting is on: the running gateway trusts
  the origin as soon as the local daemon names this machine.

  It prints that line only when **this** dashboard is the verified service behind that
  name — `tailscale serve` must be proxying `dashboard.tailscale.https_port`, the port the
  line carries, to this gateway's port. That URL carries a session, so handing it out
  while some other service holds the name would deliver your session to it. Since
  `tailnet up` refuses to overwrite a foreign handler on that port, a host
  can legitimately have the setting on and a resolvable name while the mount belongs to
  something else; in that case `token` says so instead of printing the line.

  It **checks** `dashboard.tailscale.enabled` rather than setting it, and refuses
  when the flag is off. Two reasons. Publishing a dashboard the gateway will not
  trust only puts a URL on your tailnet that answers 403, which is the confusing
  state this command exists to remove — so the check comes before the publish, not
  after it. And writing that flag from a second process means a read-modify-write of
  your config file that can silently drop a settings change the dashboard saved a
  moment earlier; the flag is one-time setup, so paying for it once with an explicit
  `config set` is cheaper than carrying that risk on every run.

  `tailnet up` also needs to know which port to publish, and it will not guess: it
  takes `--port`, `KIROCREW_PORT`, or the run marker of a gateway that is actually
  listening. With none of those it refuses rather than publishing whatever happens to
  hold the configured port, because `tailscale serve` will expose an unrelated local
  service to every device on your tailnet just as readily as the dashboard.

  Changing serve configuration is daemon state. On Linux it usually needs root
  or a one-time grant (`sudo tailscale set --operator=$USER`); on Windows the
  Tailscale CLI may need an Administrator terminal. These operating-system
  permissions cannot be silently escalated by the dashboard. If the publish is
  refused, the card and command print what Tailscale itself said rather than a
  generic failure.

  The Tailscale CLI is run only from its standard install locations, and only
  when the binary and its folder need administrator rights to change, so no
  other program can swap in a fake one. A Homebrew install on macOS usually
  belongs to your own account, so it is refused: the card says Tailscale is
  installed but will not be run, and `tailnet up` and `tailnet status` name the
  refused binary. For that setup, publish the dashboard with `tailscale serve`
  yourself, set `dashboard.url` to the exact address your browser opens, and
  restart Kiro Crew.

  `kirocrew tailnet status` shows the three things that are independently
  required — whether the setting is on, whether a MagicDNS name resolves right
  now, and whether serve is actually pointing at this dashboard. Any one of them
  being wrong looks identical from your phone. It also prints the HTTPS port it
  read (`Port: 8443 (dashboard.tailscale.https_port)`), so a value that fell back
  to 443 is visible. `kirocrew tailnet down` stops
  publishing and leaves the setting alone, since the trusted origin is unreachable
  without serve anyway.

  Both directions refuse rather than clobber: `tailscale serve` **replaces**
  whatever handler is at `/` on `dashboard.tailscale.https_port` (443 unless
  set), and `off` removes it — so if you published
  something else there by hand, `up` and `down` both stop and print the command
  instead of overwriting or deleting your mapping.

  A serve configuration that sits entirely on **other** ports — another project
  on this machine published on port 80 or 8443, say — blocks neither direction.
  Publishing touches only `/` on the configured HTTPS port, so when Tailscale's
  own status shows every mapping on some other port, the card and `tailnet up`
  treat that port as free and proceed, and `down` leaves the other mappings
  alone. Only a serve entry naming the configured port, or a status this build
  cannot read or attribute, triggers the refusal.

  At startup, and when it is turned on while the gateway runs, the setting reads
  your own MagicDNS name from the local Tailscale daemon and trusts
  `https://<that name>` as an origin (`https://<that name>:<port>` when
  `dashboard.tailscale.https_port` is not 443), so you do **not** have to look the
  name up and hand-write `dashboard.url`. Turning it off withdraws that origin at
  once. If Tailscale is absent, stopped, or MagicDNS is off at that moment, the
  dashboard carries on exactly as before and retries in the background, with a
  delay that grows to one minute. Once the daemon returns a validated name, the
  running gateway accepts it without another restart. This does not widen the
  network bind or change authentication — every request still needs a dashboard
  session.

  If you would rather do it by hand, the equivalent is:
  ```bash
  tailscale serve --bg --https 443 http://127.0.0.1:5476   # 443: dashboard.tailscale.https_port
  kirocrew config set dashboard.tailscale.enabled true
  ```
  `dashboard.tailscale.enabled` reads your own MagicDNS name from the local
  Tailscale daemon and trusts `https://<that name>` as an origin, so you do **not**
  have to look the name up and hand-write `dashboard.url`. A failed startup read
  contributes nothing initially and is retried in the background; the validated
  origin is added to the running gateway when Tailscale becomes ready. It does
  not widen the network bind or change authentication — every request still
  needs a dashboard session.

  Under the Shared Crew preview with `dashboard.shared_crew.tailnet_direct` on and the
  identity trust below, opening `https://<your-tailnet-name>/` from **another** device
  signed in to your own Tailscale user needs no token: the daemon names you, you are the
  owner, and nothing is stored, so it keeps working across gateway restarts and token
  rotation. The machine running the gateway still needs a sign-in link, and so does
  any request the kernel cannot prove came through the daemon. A teammate's device and
  a tagged node need a link too, and must also pass the identity and allowlist checks.
  Anyone who holds a device signed in to your Tailscale user is you, so lock the devices
  you own. This works on macOS only for now: on Linux the kernel proof names only the
  socket owner's user, so serve keeps asking for a token there. On Linux and Windows use
  the HTTPS direct link in [Share one Crew with teammates](#share-one-crew-with-teammates) below instead.

  Optionally, opt in to **identity-pinned sessions** so the session pin binds to
  your device's daemon-verified tailnet identity instead of the tunnel's shared
  loopback address (and the audit trail names your login instead of
  `127.0.0.1`):
  ```json
  {
    "dashboard": {
      "tailscale": {
        "enabled": true,
        "trust_identity": true,
        "allowed_logins": ["you@example.com"],
        "pin_scope": "node"
      }
    }
  }
  ```
  `allowed_logins` is mandatory — `trust_identity` with an empty list is refused
  at startup (identity trust stays off and the error is logged), and a verified
  peer who is not allowed is denied. Under the Shared Crew preview, who is
  allowed comes from the Shared Crew access set (you and accepted invites; see
  [Share one Crew with teammates](#share-one-crew-with-teammates)), and this list
  is read once, at the first start, as its starting point. The
  identity is resolved from the local `tailscale whois` daemon, never from a
  header. When identity cannot be resolved (daemon stopped, Tailscale absent,
  Windows — where resolution is not yet verified), a NEW login falls back to
  the ordinary token path, while a session already pinned to a tailnet
  identity is refused ("tailnet identity unverified") until the daemon
  answers again — an unverified proxied request can never satisfy an
  identity pin. `pin_scope: "node"` (the default) means a leaked session cookie is
  usable only from the original device; `"login"` relaxes that to any device
  carrying your Tailscale identity. An ACL-tagged node is always pinned at node
  scope regardless of `pin_scope`, because every tagged device shares the
  literal `tagged-devices` login. Identity trust does **not** unlock the
  config-write or secret-reveal surfaces: a tailnet request is still a proxied
  request and those stay read-only.
- [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) does the opposite: it
  puts the service **on the public internet**, like cloudflared and ngrok. Use it
  only if you actually want public ingress.

A shared corporate tailnet is not a private network — every member who can reach
the Serve endpoint is inside your trust boundary, so keep the ACL narrow.

For the tunnel providers above (cloudflared / ngrok / Funnel) set the URL in
`~/.kiro/crew/config.json` and restart:

```json
{
  "dashboard": {
    "url": "https://kirocrew.example.com"
  }
}
```

```bash
kirocrew restart
```

`dashboard.url` does two things: chat-platform links are generated against that
host instead of `localhost`, and its origin is added to the allowed-origin set
so the CSRF check and the WebSocket handshake accept requests arriving through
the tunnel. Keep the tunnel process running (tmux, or the provider's own
service installer such as `cloudflared service install`).

> **A tunnel puts your dashboard on the public internet.** Token auth is always
> mounted, tokens are HMAC-signed, and the DNS-rebinding `Host` barrier applies to
> every non-probe request.
>
> **Do not count on IP pinning here.** A token is pinned to the address that first
> used it — but every tunnel above runs on *this* host and connects to the gateway
> from loopback, so the address it pins to is the tunnel process, not your phone.
> One pin is then satisfied by anyone who reaches the dashboard through that same
> tunnel, for the life of the session — up to 20 hours per access cookie, and
> indefinitely if the browser keeps rotating its refresh cookie. For the same
> reason the audit trail records the caller as `127.0.0.1` rather than a client
> address. **Settings → Security → Live Security Posture → Dashboard Token Auth** reports which of the two states
> you are actually in. The one exception is `tailscale serve` **with
> `trust_identity` configured** (see above): there the pin binds to the
> daemon-verified peer identity and is per-client again. For cloudflared, ngrok,
> and Funnel the pin is always shared.
>
> So the real control for a tunnelled dashboard is the provider's own auth layer
> (Cloudflare Access, or `tailscale serve`, which keeps the service inside your
> tailnet instead of publishing it) — not the pin, and **not** short session
> lifetimes either. Refresh cookies deliberately trade the 20-hour ceiling for a
> 30-day sliding window (see [Session duration](#session-duration)), so a
> tunnelled browser that keeps rotating stays authenticated for as long as it
> keeps being used.
>
> **`kirocrew logout` ends those sessions.** It bumps a persisted revocation
> generation that both access and refresh tokens embed, so established access
> cookies and refresh chains alike are rejected on their next request. The
> dashboard's own sign-out (`POST /api/auth/logout`) is the narrower control:
> it revokes only the chain belonging to the browser that calls it. Restarting
> the gateway ends nothing: cookies are self-contained, signed with the
> persistent `token_signing.key`, and the revocation generation is reloaded
> unchanged. **To cut off remote access entirely, also revoke at the provider's
> auth layer or tear the tunnel down** — logout ends Kiro Crew's sessions, not
> the tunnel itself.
> Note also that config-write and secret-reveal endpoints refuse requests that
> carry forwarding headers: `is_direct_local_request()` treats any request
> carrying `Forwarded` / `X-Forwarded-*` / `X-Real-IP` as remote, and cloudflared,
> ngrok, `tailscale serve` and standard reverse proxies attach those. An SSH `-L`
> forward or a socat relay adds no such header, so it looks local and is not
> refused.

### Behind a reverse proxy

Your own nginx, Caddy or similar works the same way as a tunnel: it terminates
TLS on a public name and forwards to the loopback port.

1. Serve the whole dashboard (page, API and WebSocket) from one host name, at
   the root path. The dashboard's Content-Security-Policy admits `'self'` for
   `connect-src`, so the browser accepts `wss://<that name>` sockets. It admits
   no other `wss://` host, and no setting adds one. A split setup, with the
   socket on a second host, is refused by the browser.
2. Set `dashboard.url` to that public URL, as shown above, and restart. This
   adds the origin to the allowed-origin set, so the CSRF check, the
   WebSocket handshake and the DNS-rebinding `Host` barrier accept it.
3. Pass these headers to the gateway:
   - `Host`: the public name (or `localhost:<port>`). Any other value is
     refused by the `Host` barrier.
   - `X-Forwarded-Proto: https`. Without it the auth cookie is set without
     `Secure`, and mobile browsers drop it from the `wss://` upgrade.
   - `Upgrade` and `Connection`, so WebSocket upgrades pass through.

nginx:

```nginx
server {
    listen 443 ssl;
    server_name kirocrew.example.com;
    # ssl_certificate / ssl_certificate_key ...

    location / {
        proxy_pass http://127.0.0.1:5476;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 1h;
        proxy_buffering off;
    }
}
```

Caddy forwards `Host`, `X-Forwarded-Proto` and WebSocket upgrades by default:

```
kirocrew.example.com {
    reverse_proxy 127.0.0.1:5476
}
```

The public-internet notes above apply here too: put an auth layer in front of
the proxy, and change settings over SSH, since proxied requests stay
read-only.

To expose only the Crew API (no dashboard page, no cookie), point the proxy at
the entry port instead: set `dashboard.entry_port` to a port from 1024 to 65535
with `kirocrew config set` and restart. The gateway then also listens on that
port on `127.0.0.1` and `::1`. It serves Crew API routes only, and treats every
request as forwarded. It refuses Owner routes, except the few that a credential
made with `kirocrew grants create-remote` may use, such as answering a tool
approval. A program that runs Bot turns with nobody at the gateway needs both
`--scope responses:write` and `--scope approvals:answer`: a tool that needs
approval waits for an answer and is declined after 10 minutes without one
(`agent.tool_approval_timeout_secs`). Its turns follow
Trust and YOLO as your own chats do: a Bot on Trust, which a Bot with no approval
mode set is, uses ordinary tools without asking, and while YOLO is on whoever
holds the credential can have nearly every tool used without asking, also with
`responses:write` alone. That can include running commands and reading files, so
what a Bot can read may be sent out. Give it the fewest scopes and days that do,
and run `kirocrew grants revoke` when you stop using it.

The proxy must send a `Host` of
`127.0.0.1`, `[::1]` or `localhost`; any other `Host` gets `400`. Linux and
macOS only for now. See
[dashboard-token-auth.md](../system-specs/modules/dashboard-token-auth.md)
(*Entry port*).

### Getting a link on your phone

1. In your Kiro Crew DM, send `/kirocrew dashboard` (or `/kirocrew dashboard 6h`).
2. The bot DMs you `https://<tunnel-url>/?token=...`.
3. Tap it. The link exchanges the token for an access cookie **and** a 30-day
   refresh cookie, so this is not a daily ritual — see
   [Session duration](#session-duration).

`kirocrew token` does the same thing from a shell on the gateway host.

### Using Chat on a phone or tablet

In the Chat composer, tap `+` to open the device's native Files picker and
attach an image or a regular file. This direct touch path does not open the
desktop-style command menu first.

On a phone, Return starts a new line in the chat composers (the Chat page, a
mate's chat, the side panel), in a mate thread reply and in Edit & Resend.
Tap Send to send. A phone's on-screen keyboard has no Shift+Return, so a
Return that sent would leave no way to write a second line. This holds in a
phone browser that draws the page at desktop width or names no phone in its
user agent, such as an enterprise in-app browser: the phone's own screen size
decides, not the page width or the user agent. On a tablet or a
desktop, **Settings → Chat → Composer → Send shortcut** decides what Return
does.

### Session duration

Three clocks. The first two are signed into the access token payload
(`dashboard/token_auth_tokens.py`), the third into the refresh cookie
(`dashboard/refresh_tokens.py`):

| Clock | Value | What it governs |
|---|---|---|
| Link click window (`exp`) | 5 minutes (`LINK_WINDOW_SECS = 300`) | The presigned URL must be **opened** within this window |
| Access session TTL (`session_exp`) | 1 hour by default, 20 hours maximum (`MAX_SESSION_TTL_SECS = 20 * 3600`) | How long the access cookie the link mints stays valid |
| Refresh TTL | 30 days (`MAX_REFRESH_TTL_SECS = 30 * 86400`) | How long the dashboard can silently mint a new access cookie without a new link |

**You re-run `/kirocrew dashboard` or `kirocrew token` roughly once per 30 _idle_
days — not every 20 hours.** Opening the link sets two cookies, not one: the
access cookie plus an `mc_refresh_<port>` refresh cookie (HttpOnly,
path-restricted to `/api/auth`). The dashboard schedules a
`POST /api/auth/refresh` one hour before the access cookie expires (`LEAD_MS` in
`website/src/hooks/useRefreshScheduler.ts`), which rotates **both** cookies. If
the tab is hidden when that timer fires, the refresh defers until it is visible
again. If the access cookie has already expired by the time you open the
dashboard, `GET /api/auth/me` is denied (403 with `X-Auth-Required: true`) and the
frontend refreshes once and retries before any login UI appears — so a phone left
closed overnight still opens straight into a working session.

Each rotation mints a fresh refresh cookie with a **new** 30-day window, carrying
the same `chain_id` forward, and validation never consults the chain's original
creation time. The 30 days is therefore a **sliding idle window, not a hard
expiry**: open the dashboard at least once a month and you need never mint
another link.

The access-session numbers still govern the initial mint. The chat-command
default is 1 hour (`ttl = 3600` in `slack/events_slash.py` and `slack/handler_runtime/commands.py`);
pass a duration to raise it (`/kirocrew dashboard 6h`,
`/kirocrew dashboard 20h`). `parse_duration` accepts `<N>h` or `<N>m` and clamps
to the 20-hour ceiling, so asking for more silently gets you 20 hours rather than
an error. `kirocrew token` defaults straight to `20h`. The 5-minute click window
is not the session length: it only means a link left sitting in a DM overnight is
dead and you need a fresh one.

**When you do need a fresh link.** Five things end a refresh chain:

- **30 days idle** — nothing opened the dashboard inside the window.
- **Signing out in the dashboard** (`POST /api/auth/logout`) — revokes that
  browser's chain and denylists its access cookie, leaving other browsers'
  sessions alive.
- **`kirocrew logout`** — ends **all** sessions globally, refresh chains
  included: it bumps a persisted revocation generation that every access and
  refresh token embeds, so tokens minted before the logout are rejected.
  **`kirocrew logout --link <url or token>`** ends only that one dashboard
  link, every session it opened and their refresh chains; other sessions stay
  signed in. A link minted before per-link revocation is refused with
  `legacy_link`; use plain `kirocrew logout` for it.
- **Reuse detection** — a consumed refresh token replayed outside a 60-second
  same-IP grace window (`REFRESH_GRACE_SECS`) auto-revokes the entire chain
  (RFC 6819 §5.2.2.3). The frontend reports `refresh_chain_revoked` and stops
  scheduling refreshes; the mint screen appears once the remaining access session
  runs out.
- **Turning tailnet identity trust off**, for a chain that was opened under it.
  See device binding below; the chain is refused rather than revoked, so one
  fresh link restores you.

**Device binding (tailnet identity trust only).** With
`dashboard.tailscale.trust_identity` on, a chain is bound to the tailnet peer
that opened it and only that peer can renew it, so a stolen refresh cookie
cannot be replayed from another one of your allowed machines. What counts as
"that peer" is `pin_scope`: at the default `node` it is the one device, at
`login` it is your Tailscale identity, so one session follows you between your
own devices. If you need one session to roam between devices at `node` scope, set
`dashboard.tailscale.bind_refresh_chains: false` — the tradeoff is that a stolen
refresh cookie then renews from any allowed node, which is what the binding
exists to stop. Sessions that already exist keep whatever binding they were
opened with; a chain bound this way stops renewing if you later turn identity
trust off, and a fresh `kirocrew token` link gets you going again.

Chains persist in `~/.kiro/crew/refresh_chains.json` (mode `0600`) — including
the device binding above — so they survive a gateway restart. When
`GET /api/auth/me` returns 404 (a gateway without refresh support), the
frontend logs once and falls back to the 20-hour URL-mint behaviour.

### Install as an app (PWA)

The dashboard ships a web app manifest
([`website/public/manifest.json`](../../website/public/manifest.json)) and
registers a service worker, so a phone can install it to the home screen and
launch it without browser chrome. Nothing needs enabling. The manifest link sets
`crossorigin="use-credentials"`, so the manifest fetch carries cookies and the
install also works behind a cookie-gated tunnel or auth proxy.

**HTTPS is what the service worker needs** — the install itself is looser.
Service workers only register in a secure context, so over a plain
`http://<host>:5476` from another device on the LAN you get the manifest but no
service worker. On **iOS Safari** that still installs and still launches
standalone; you only lose the offline shell described below. On **Android
Chrome** the promoted install flow expects a secure origin, so use HTTPS there
rather than relying on whatever manual shortcut path the current version offers.
Any option in [Named HTTPS tunnel (phone)](#named-https-tunnel-phone) provides a
secure context, and loopback counts as one too, which is why it works untunnelled
on the gateway host itself.

**On iOS Safari**, open the dashboard, tap Share → *Add to Home Screen*, then
launch from the new icon. The manifest's `"display": "standalone"` is what drops
Safari's address bar.

**The installed app can reopen the last page it showed.** iOS opens the
manifest's `/`, not the page you added, so the app opens at Sessions. To change
that on one device, turn on **Settings > General > Reopen where I left off**.
The switch is off by default and shows only in the installed app. With it on, a
launch at `/` replaces it with the last dashboard page the app was on on that
device, such as one crewmate's chat. A link or notification that names a page
still opens that page. Only same-origin dashboard pages are reopened, and
parameters that look like credentials are never stored. A normal browser tab
always opens the URL you typed.

**The service worker provides a limited offline shell.**
[`website/public/sw.js`](../../website/public/sw.js) caches exactly `/` and
`/index.html`. Every other same-origin `GET` falls into one of two buckets: a
small set of **boot-critical assets** the worker takes over only so a transient
`5xx` can be retried (never cached — the HTTP immutable cache still owns them),
and the paths it **declines** and hands straight to the network. Only the shell is
ever cached.

Retried (intercepted so one transient `5xx` cannot dead-page the boot):

| Path | Why it earns a retry |
|---|---|
| `/assets/` | Vite content-hashed bundles a document cannot boot without; one 502 leaves a dark skeleton no reload clears |
| `/vendor/` | Bare-specifier module stubs the import map depends on; boot-critical on standalone app-window documents |
| `/pcm-worklet.js` | The dictation/STT worklet, fetched once by `addModule` with no retry of its own; the fetch handler routes it through `fetchAssetWithRetry`, giving it the same bounded retry as `/assets/` and `/vendor/` so one transient `5xx` cannot reject `addModule`, and the response is never cached |

Declined (handed straight to the network, never intercepted):

| Path | Why it is not intercepted |
|---|---|
| any URL with a `token` query parameter (the `/?token=...` sign-in link) | Never answers from the cached shell and never caches it, so the gateway's token exchange always runs |
| `/api`, `/v1/`, `/apps/` | Gateway, Crew API and app-backend responses must never be served stale |
| `/fonts/`, `/sprites/` | Cost looks, not boot — a failed font or sprite does not stop the page running, so it earns no retry |
| `/logo.png`, `/static/` | Gateway-served brand assets; intercepting them strands a broken image across a gateway restart |
| `/sandbox-doc/`, `/app-windows/`, navigations into a widget frame | One-shot credentialed URLs, standalone app-window documents, and the shell fallback must not render into a widget frame |

Everything not listed above is intercepted network-first, but only the shell is
ever cached. So offline you get the shell and its reconnecting state — and only
while the browser's own HTTP cache still holds the hashed `/assets/` bundles, which
the worker never caches. After a build that changes those hashes, the cached shell
references bundle URLs nothing has downloaded yet. A tab that booted this cached
shell while the gateway was down compares it with the live shell once the
gateway's first status frame arrives, and reloads onto the new build when they
differ. Sessions, history, and notifications are never served from disk.

**The worker's retry covers only a page it already controls.** It registers once
the page has started loading, so a first visit, a fresh browser profile and the
load after **Clear cache and reload** reach the network without it. For those the
shell in `index.html` recovers on its own: when a boot module fails to load on a
top-level page (a dropped connection, or Chromium's `ERR_NETWORK_CHANGED` while a
network interface comes or goes), it reloads the page after a short, jittered
delay, up to three times, counting each reload in `sessionStorage` so it can never
loop. If the page still does not start, it shows **Kiro Crew did not load** with a
**Clear cache and reload** button. A dashboard embedded in another page does not
reload itself; it reports the failure to the page around it.

**Two current limits**, documented here so they read as boundaries rather than
bugs:

- **A closed app gets notifications only through Web Push.** Turn on
  Settings → Notifications → Desktop alerts → **Notify me even when Kiro Crew is
  closed** on each
  device. The dashboard then registers a Web Push subscription, and every
  delivered note that is not muted or passive also arrives while the installed
  app is closed or backgrounded. Web Push needs the dashboard served over HTTPS;
  on iOS it needs iOS 18.4 or later and the app added to the Home Screen. With
  the toggle off, notifications need the app open. In page banners go through
  `ServiceWorkerRegistration.showNotification()`, which an installed iOS PWA
  and Android Chrome require.
- **Pinch zoom is off.** The installed app behaves like an application, not a
  web page: two-finger pinch and double-tap do not scale the shell. **To
  magnify, use the OS display-zoom setting** (iOS: Settings → Display &
  Brightness → Display Zoom; Android: Settings → Display → Display size and
  text), which still enlarges everything; in a browser tab Safari's Aa
  text-size control works too, but it is **not** reachable from the
  installed app, which has no Safari toolbar. Pinch is off because magnifying a
  fixed-height layout whose scrollers are all inner leaves no way to reach the
  topbar and composer it pushes off-screen. The surfaces that need magnifying
  keep it — the image viewer and the diagram viewer both zoom on their own pinch,
  the diagram viewer also on a double-tap, and code blocks scroll sideways. On a
  laptop or desktop those two viewers also zoom on a **trackpad pinch**, and on
  **`ctrl`+scroll** with a mouse; a plain scroll still scrolls.

Installing changes nothing about authentication: the app carries the same cookies
the browser holds, on the same clocks as [Session duration](#session-duration).

### Persistent SSH tunnel on macOS (LaunchAgent)

A terminal-held tunnel dies with the terminal. A LaunchAgent survives reboots
and reconnects after sleep.

If the desktop app should act only as a client for this remote gateway, turn off
**Settings → Developer → Gateway → Run a local gateway**, then quit the app so
its supervised gateway releases port 5476. Start the tunnel, verify the health
probe below, and only then reopen the app. Turning the switch off does not create
or supervise a tunnel; on the next launch the app expects a gateway to already
answer on port 5476. A connected entry on the Remote Crew page does not satisfy
this requirement because those tunnels are supervised by the local gateway
itself and use separate loopback ports.

A ready-made plist is at
[`assets/com.kirocrew.tunnel.plist`](assets/com.kirocrew.tunnel.plist):

```bash
cp docs/guides/assets/com.kirocrew.tunnel.plist ~/Library/LaunchAgents/
sed -i '' 's|ALIAS@DEV_DESKTOP_HOSTNAME|user@your-host.example.com|g' \
  ~/Library/LaunchAgents/com.kirocrew.tunnel.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kirocrew.tunnel.plist
```

Verify with the token-free liveness probe (`/api/status` needs a token,
`/api/health` does not):

```bash
curl -s http://localhost:5476/api/health     # {"ok": true, ...}
```

Manage it:

```bash
tail -f /tmp/kirocrew-tunnel.log /tmp/kirocrew-tunnel.err   # ssh writes connection errors to .err
launchctl kickstart -k gui/$(id -u)/com.kirocrew.tunnel                            # restart
launchctl bootout gui/$(id -u)/com.kirocrew.tunnel                                 # stop
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.kirocrew.tunnel.plist  # start
```

The plist sets `ServerAliveInterval=30`, `ServerAliveCountMax=3`,
`ExitOnForwardFailure=yes`, and `KeepAlive`, so macOS restarts the tunnel after
a sleep/wake or network change; reconnect takes roughly 30 seconds. Use SSH
key-based authentication so the reconnect is passwordless.

### Raycast script (macOS, zsh)

Opens the tunnel if needed, mints a token on the remote, and opens the browser.

```zsh
#!/bin/zsh -e
# Required parameters:
# @raycast.schemaVersion 1
# @raycast.title Open Kiro Crew
# @raycast.mode compact
# Optional parameters:
# @raycast.packageName Kiro Crew Utils
# Documentation:
# @raycast.description Get a token and open the dashboard
REMOTE_HOST="user@your-host.example.com"
REMOTE_CMD='source ~/.zshrc; kirocrew token'
DEBUG_LOG="/tmp/kirocrew_debug.log"

# Reuse only a tunnel this shortcut opened: another listener on port 5476 would
# receive the link. The control socket is how it knows its own.
CTL="$HOME/.ssh/kc-%C"
FORWARDS=(-L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476")
if ssh -S "$CTL" -O forward "${FORWARDS[@]}" "${REMOTE_HOST}" 2>/dev/null; then
  echo "Tunnel already open"
else
  ssh -fNT -M -S "$CTL" -o ExitOnForwardFailure=yes "${FORWARDS[@]}" "${REMOTE_HOST}" || exit 1
  echo "Tunnel opened"
fi

# `kirocrew token` prints only URL(s) on stdout (failures go to stderr). Keep the
# localhost one: that is what routes through the SSH tunnel opened above.
URL="$(ssh -o ConnectTimeout=10 "${REMOTE_HOST}" "${REMOTE_CMD}" 2>"${DEBUG_LOG}" | grep -m1 'localhost:5476')"

if [[ -z "$URL" ]]; then
  echo "ERROR: no token URL. Check ${DEBUG_LOG}"
  exit 1
fi

open "$URL"
```

### Behind a reverse proxy at a sub-path

The stock dashboard expects to sit at the root of its origin. To serve it under
a prefix such as `https://gateway.example.com/proxy/kirocrew/`, build the
frontend for that prefix:

```bash
cd website
KIROCREW_BASE_PATH=/proxy/kirocrew npm run build
cd .. && PYTHONPATH=src python -m kiro_crew.frontend stage .
```

`KIROCREW_BASE_PATH` is read only at build time. It becomes the prefix of every
asset URL, the router base, and the path of the dashboard's own API, stream and
WebSocket calls. The gateway serves the built page unchanged and does not read
the variable, so a sub-path deployment is its own build. Unset, or `/`, builds
the stock root dashboard. A value with a scheme, a host, a query, or a `.`/`..`
segment stops the build.

The proxy strips the prefix before forwarding, relays cookies, and rewrites
`Location` headers on redirects. It does not need to rewrite the JavaScript.

Set `dashboard.url` to the public URL including the prefix
(`https://gateway.example.com/proxy/kirocrew`) and restart. The gateway then sets
the refresh cookie at that prefix plus `/api/auth` itself, so sign-in renewal and
sign-out work through the proxy. A proxy rule that adds the prefix to cookie paths
must leave a path that already starts with the prefix alone; in nginx, put
`proxy_cookie_path /proxy/kirocrew/ /proxy/kirocrew/;` before
`proxy_cookie_path / /proxy/kirocrew/;`. A dashboard served at the root keeps
`dashboard.url` free of a path, since any path there moves the refresh cookie.

---

### Share one Crew with teammates

Sharing is a preview: turn on Shared Crew in Feature Previews and restart the
gateway, or set `KIROCREW_SHARED_CREW_PREVIEW=1` in the gateway's environment.
Without it, Settings > People and the direct link do not appear.

Several people can use one Crew over Tailscale. With the direct link turned on
(it is off by default) and Tailscale running on the Crew's machine, the gateway
also listens on that machine's own Tailscale addresses, and Settings > People
shows a plain link to share:

```text
http://<this-machine>.<your-tailnet>.ts.net:<port>/
```

The link carries no token. Tailscale tells the gateway who is connecting. Any
verified, untagged person whom the Tailscale access rules let reach this machine
can open the Crew, even without a Crew invite. Tailscale decides who gets in:
Crew has no waiting list and nothing to approve. Manage who can connect through
Tailscale's users and access rules. Settings > People names each person by their
Tailscale account in its **People** list.
The machine's own Tailscale account has owner rights, including settings,
the API key and invites; irreversible actions still require confirmation.

Before the first invite, while nobody else has access, Crew asks once:
teammates will see every session and Crew memory, with real counts. This
warning does not gate direct-link access; check Tailscale's access rules before
turning on the direct listener.
On a laptop the warning adds that teammates lose the Crew while it sleeps;
while a teammate is connected or their work is running, Crew keeps the machine
awake (`caffeinate` on macOS, `systemd-inhibit` on Linux, the system's own
keep-awake request on Windows) and lets it sleep again when they leave. Nothing
is installed for this; `GET /api/shared-crew/capabilities` reports `keep_awake`
with its state and reason.

The easiest way to add a teammate is to invite them from Crew:

1. In the Tailscale admin console, signed in as an Owner, Admin or IT admin, open
   [Settings > Keys](https://login.tailscale.com/admin/settings/keys) and generate
   an **API access key**. An OAuth client will not work: Tailscale only lets a
   user's own key create share invites. The key expires (you choose 1 to 90 days);
   Crew warns a week before.
2. In Crew, open **Settings > People**, select **Invite…**, paste the key and
   select **Connect**. Crew stores it in its protected vault and never shows it
   again. **Remove key** deletes it.
3. Type one or more email addresses and select **Send invite**, or switch to
   **Invite link** for a single-use link (or a reusable one, up to 1,000 people).
   You can add a name and picture to show for that person.
4. When the teammate accepts, Crew lets in the Tailscale login they accepted
   with. That may be a different account than the email you typed. They open the
   direct link without a token right away. (For `tailscale serve`, the first
   accepted invite also turns on identity trust, which applies at once.)
5. **Revoke** removes the share in Tailscale. Tailscale determines whether the
   person still has another way to reach the machine; Crew itself does not close
   their tabs or stop their work.

Without a key, the card links the admin console's Machines page, where you can
share this machine by hand (**Share**). The direct link follows Tailscale's
access rules.

`dashboard.tailscale.allowed_logins` is not how you add people. At its first
start under the Shared Crew preview, the gateway carries the logins and `tag:`
entries already in that list over once. After that, adding a login admits
nobody, and removing one removes that person at the next start. A tagged device (a CI runner, a server)
gets in only when one of its tags was carried over that way.

Removing the Tailscale API key and deleting every stored session cannot be
undone, so even you, signed in through Tailscale, confirm them once more in the
dashboard. Each person is named by
their Tailscale account, on Linux, macOS and Windows alike. Tailscale names the
owner of a device, not whoever is typing on it: people who share one device
show as one person, and each of them can sign in with their own dashboard link
instead.

The direct link is off by default. To turn it on:

```bash
kirocrew config set dashboard.shared_crew.tailnet_direct true
```

Set it back to `false` to keep only the loopback listener.

**HTTPS on the direct link (macOS, Linux and Windows).** The plain link is `http`, so a
phone browser withholds the microphone, the clipboard, QR scanning and web push on it.
To serve the same listener over HTTPS with a certificate Tailscale issues for your
MagicDNS name, turn on HTTPS for your tailnet in the Tailscale admin console, then:

```bash
kirocrew config set dashboard.shared_crew.tailnet_direct_https_port 8444
```

Restart the gateway and open `https://<your-machine>.<your-tailnet>.ts.net:8444/` from
any other device on your tailnet. You are signed in without a token, exactly as on the
plain link: Tailscale names the connection's own device, so this works the same on every
operating system and across gateway restarts. The port has to differ from the
dashboard's own and from any port `tailscale serve` already uses (443 and the
`dashboard.tailscale.https_port`); `0` turns it off. On Linux `tailscale cert` needs root
or `tailscale set --operator=$USER`, the same grant `tailscale serve` takes. The gateway host opening its own
name is refused here too (use `localhost` there). The gateway asks Tailscale for the
certificate again every day and moves the HTTPS link to a new certificate when Tailscale
issues one. The key is kept in the data home's `tailnet-tls` folder, which an agent child
running under an OS sandbox that enforces the mask cannot read; on Windows with the sandbox
mode off, any child running as the gateway's account can read it. If the certificate cannot
be issued, or the HTTPS port cannot be bound on every tailnet address, the plain link keeps
working and `kirocrew gateway` logs why. On Windows an HTTPS listener that stops accepting
stays down until the gateway restarts.

The gateway binds only the Tailscale addresses (`100.x` and `fd7a:`), never your
LAN or every interface. It does not start beside `KIROCREW_BIND`, or when
Tailscale is not running; `GET /api/shared-crew/capabilities` then reports
`tailnet_direct.state` and the reason.

Check what the Mac sees (the second form is for the Tailscale app with no CLI
on `PATH`):

```bash
which tailscale
tailscale version
tailscale ip -4
tailscale whois --help
tailscale whois <teammate-tailscale-ip>
/Applications/Tailscale.app/Contents/MacOS/Tailscale version
/Applications/Tailscale.app/Contents/MacOS/Tailscale whois <teammate-tailscale-ip>
```

The same commands are in `scripts/tailnet-direct-check.sh`.

`tailscale serve` still works. Through it the gateway sees only a local
connection, so it needs identity trust and a dashboard token, and it names each
person only where the operating system can prove that connection came from the
Tailscale daemon:

```bash
kirocrew config set dashboard.tailscale.trust_identity true
```

| Host | Direct Tailscale link | Through `tailscale serve` |
|---|---|---|
| Linux, `tailscaled` as root | Each person is named | Each person is named |
| Linux, `tailscaled` as any other user | Each person is named | Allowed people get in, shown as Unattributed |
| macOS, Tailscale app from tailscale.com (root network extension), `netstat -anv` with a `process:pid` column | Each person is named | Each person is named |
| macOS, daemon running as your own user, the App Store build, or a `netstat` without that column | Each person is named | Allowed people get in, shown as Unattributed |
| Windows | Each person is named | Allowed people get in, shown as Unattributed |

Through `tailscale serve` on a Mac whose Tailscale daemon runs as your own user or whose
`netstat -anv` has no `process:pid` column, or on Windows, teammates who were invited get in but their sessions and messages read
Unattributed, and Settings > People points at the direct link.
`GET /api/shared-crew/capabilities` reports the serve-only case as
`attribution` `unavailable` with reason `platform_unprovable` (Windows, or a macOS
whose `netstat` has no `process:pid` column) or `daemon_same_user`, and `degraded` with `daemon_not_found` when no
`tailscaled` was running when the gateway started; with the direct link active
it reports `available` and `attribution_via: tailscale_direct`.

Where people are named, each session shows its creator (You for yourself), each
message its author, and the People settings page lists who has connected. The
session list shows All sessions by default; the filter above it narrows to Mine,
one person or Unattributed, and remembers your choice for this Crew. A session a
schedule or a webhook started reads `Scheduled: <job name>` or `Webhook: <name>`,
never a person. Until anyone else connects and no sharing path is set up, the
Crew is personal: the list shows no creator names and no filter.

A teammate can do what you can on the Crew, with two exceptions that stay yours:

- **Security settings:** inviting people, connecting channels, deny rules and the
  other Settings > Security controls, credentials, the whole-Crew export and import,
  the Terminal, and signing the Crew in to Kiro.
- **Deleting your things for good:** sessions you or anyone else started, Bots,
  artifacts, skills, prompts, steering files, knowledge, remote crews, and emptying
  the session trash. A teammate can delete a
  session they started.

Only one person types in a session at a time. When a teammate starts typing,
your message box turns read-only and its buttons give way to "<name> is
typing…". Anything you had already written stays in the box. It unlocks the
moment they send, clear their draft, or pause for 10 seconds, and you can carry
on where you were. Stop and Steer still work on a turn that is running. Your own
tabs never lock each other, and a personal Crew never locks. The pause length is
a setting (3 to 60 seconds). A new value applies after a restart:

```bash
kirocrew config set dashboard.shared_crew.typing_idle_seconds 15
```

Direct-link access follows Tailscale's rules. The owner-only Invite… dialog shares
the machine through Tailscale. There are no approval or collaborator role
controls. Teammates who reach a cloud-hosted Crew through AWS Systems Manager
use the invite-only SSM link instead, described in
[Share one Crew over AWS SSM](#share-one-crew-over-aws-ssm). A teammate who
instead forwards the dashboard port itself arrives as a local connection and
needs a dashboard token, which makes them the person who runs the Crew: give a
dashboard token only to people who may act as that person. An unreadable access
configuration shows its reason in Settings > People; it is not presented as a
personal Crew.

To give every
person a fair share of the host, turn on fair admission:

```bash
kirocrew config set dashboard.shared_crew.admission_enabled true
```

Limits, profiles, rollback and troubleshooting are in the
[Shared Crew operations runbook](../system-specs/modules/shared-crew.md#operations).

### Share one Crew over AWS SSM

Also a preview (see above). Use it when the Crew runs on an AWS machine that
teammates already reach with AWS Systems Manager Session Manager, and Tailscale
is not an option. Each teammate is named by a Crew invite, not by their AWS
identity: a Session Manager port forward reaches the gateway as a plain local
connection, so the gateway cannot see who opened it.

The gateway therefore listens on a second loopback port,
`dashboard.shared_crew.ssm_port` (default `5477`), only for the SSM link. A
connection on that port is never the owner, whatever it carries: only a Crew
invite opens it, and neither the owner's dashboard token nor the internal secret
means anything there. The dashboard's own port is unchanged.

On the Crew's machine:

1. Make it an SSM managed node: the SSM Agent running, and an instance profile
   (or hybrid activation) that lets it register. Crew reads the node id and
   region from the instance metadata service. Off EC2, or where metadata is not
   reachable, set `KIROCREW_SSM_TARGET` (an `i-` or `mi-` id) and, optionally,
   `KIROCREW_SSM_REGION` in the gateway's environment.
2. Turn on **Settings > People > Advanced > Let teammates join over AWS SSM** and restart the
   gateway. Crew never reads or changes your AWS configuration, credentials or
   profiles.
3. Create the Session document the invite command names, once per SSM port, and
   allow it in IAM (see [The Session document](#the-session-document) below).
4. In **Invite**, choose the **AWS SSM** tab (it is the only view when Tailscale
   invites are not on), give the teammate a name and select **Make link**, then
   copy the invite message. The link in it is shown once; a link you did not copy
   cannot be shown again, so remove it and make another.

Each teammate needs the AWS CLI and the
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html),
and IAM permission to start a session on that node with the Session document
below. The message tells them to run:

```bash
aws ssm start-session --target <node-id> \
  --document-name Kiro-Crew-Shared-Crew-5477 \
  --parameters localPortNumber=5477
```

and then open `http://127.0.0.1:5477/?ssm_invite=<invite>`. The browser keeps the
invite in an `HttpOnly` cookie and drops it from the address.

#### The Session document

The command names a custom Session document, `Kiro-Crew-Shared-Crew-<ssm_port>`,
not `AWS-StartPortForwardingSession`: the AWS-managed document lets its holder
forward any port on the machine, and Session Manager's shell document gives a
shell, which is already as much access as the Crew's owner has. The custom
document fixes `portNumber` to the SSM port, so a teammate who holds only it can
reach only the invite-gated listener. Create it once, with your SSM port in the
name and in `portNumber` (`5477` by default):

```bash
aws ssm create-document --name Kiro-Crew-Shared-Crew-5477 --document-type Session \
  --content '{
    "schemaVersion": "1.0",
    "description": "Forward one local port to the Kiro Crew SSM link",
    "sessionType": "Port",
    "parameters": {
      "localPortNumber": {
        "type": "String",
        "description": "Local port to listen on",
        "allowedPattern": "^[0-9]{4,5}$"
      }
    },
    "properties": {
      "portNumber": "5477",
      "type": "LocalPortForwarding",
      "localPortNumber": "{{ localPortNumber }}"
    }
  }'
```

Then allow `ssm:StartSession` on the node and on that document only, and not on
`AWS-StartPortForwardingSession`:

```json
{
  "Effect": "Allow",
  "Action": "ssm:StartSession",
  "Resource": [
    "arn:aws:ec2:<region>:<account>:instance/<node-id>",
    "arn:aws:ssm:<region>:<account>:document/Kiro-Crew-Shared-Crew-5477"
  ]
}
```

Forwarding the dashboard's main port instead gains nothing without a dashboard
token.

A link is permanent until you remove it, one link is one person, and a removed
link stops at the next request; connections already open close within 15
seconds. To stop sharing, remove them in Settings > People.

## 3. Keep it alive as a service

### The built-in installer

```bash
kirocrew service install
```

On Linux this writes a **system-level** systemd unit at
`/etc/systemd/system/kirocrew.service` and enables it, so the gateway survives
SSH disconnects, restarts on failure, and starts on boot
(`WantedBy=multi-user.target`). On macOS it writes a launchd LaunchAgent at
`~/Library/LaunchAgents/dev.kirocrew.gateway.plist` with `RunAtLoad`,
`KeepAlive=true`, and a finite `ExitTimeOut`, so it starts at login, relaunches
after exit, and force-kills only after the graceful stop deadline. An explicit
`kirocrew stop` unloads the agent so it stays down for the current login session.

```bash
kirocrew service status      # service state
kirocrew logs -f             # tail live logs
kirocrew stop                # stop until the next boot or login
kirocrew service disable     # stop and keep it stopped (stays installed)
kirocrew service enable      # turn it back on
kirocrew restart             # restart (service-aware)
kirocrew service uninstall   # remove the unit / plist
```

**Sudo scope on Linux:** the install shells out to `sudo install` (to place the
unit as root-owned `0644`), `sudo systemctl` (daemon-reload, enable,
restart) and, unless linger is already on or the host has no per-user
manager, `sudo loginctl enable-linger` for your account. No kirocrew, MCP, or
LLM code path runs under sudo. Once started the
gateway runs as `User=$USER Group=$(id -gn)`, not root. The unit also caps
crash-looping with `StartLimitBurst=3` / `StartLimitIntervalSec=300` and pins
`LimitNOFILE=65536`, because a stock 1024 FD limit fails the frontend
production build with `EMFILE`. It sets `LimitCORE=0` too: where crashes go
to `systemd-coredump`, a core of the multi-GB gateway can hold a crashed
gateway's exit, and its restart, for up to 5 minutes. Processes the gateway
starts inherit that limit; for core files, set `LimitCORE=infinity` in a
drop-in (`sudo systemctl edit kirocrew`, or `systemctl --user edit kirocrew`
for a user unit). An installed unit keeps its text until
`kirocrew service install` re-renders it.

The install also seeds `/etc/kirocrew/kirocrew.env`, which the unit reads as its
`EnvironmentFile=`, so a port or environment change needs no reinstall (see
[Setting the service port](install.md#setting-the-service-port)). On an
SELinux-enforcing host whose kirocrew lives under `$HOME`, the install refuses
before writing anything and prints a per-user unit to use instead (see
[SELinux-enforcing hosts](install.md#selinux-enforcing-hosts-with-kirocrew-under-home)).

**Why system-level rather than `systemctl --user`:** older distros (systemd 219
era) have no working per-user manager, and `systemctl --user` there fails with
`Failed to get D-Bus connection`. A system unit behaves the same on every
systemd since 2015.

### Hosts without a working `systemd --user`

If you specifically want a **user** unit and `systemctl --user status` errors
out, the per-user manager is not running. Enable it once (needs sudo), then
install the user unit:

```bash
sudo tee /etc/systemd/system/user@$(id -u).service << 'EOF'
[Unit]
Description=User Manager for UID %i
After=systemd-user-sessions.service
After=user-runtime-dir@%i.service
Wants=user-runtime-dir@%i.service

[Service]
LimitNOFILE=infinity
LimitNPROC=infinity
User=%i
PAMName=systemd-user
Type=notify
PermissionsStartOnly=true
ExecStartPre=/bin/loginctl enable-linger %i
ExecStart=/usr/lib/systemd/systemd --user
Slice=user-%i.slice
KillMode=mixed
Delegate=yes
TasksMax=infinity
Restart=always
RestartSec=15

[Install]
WantedBy=default.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable user@$(id -u).service
sudo systemctl start user@$(id -u).service
```

`ExecStartPre=/bin/loginctl enable-linger` is the load-bearing line: without
lingering, the user manager (and everything under it) is torn down when your
last login session ends, which defeats the entire point of running 24/7.

Verify with `systemctl --user status`, then install the user unit with the helper
script [`assets/setup.sh`](assets/setup.sh). It resolves the `kirocrew` binary
and the Node version, renders [`assets/kirocrew.service`](assets/kirocrew.service)
into `~/.config/systemd/user/`, and enables it. It reads the template from its
own directory, so run it from there, and it refuses to proceed if a gateway is
already running (that port conflict again):

```bash
cd docs/guides/assets && ./setup.sh
```

Either way, read the rendered `Environment=PATH=` line before you start the
service and drop any entry that does not exist on your host, then add whatever
does: the unit gets exactly this `PATH` and nothing from your shell profile.

Or do it by hand:

```bash
mkdir -p ~/.config/systemd/user
cp docs/guides/assets/kirocrew.service ~/.config/systemd/user/
sed -i "s|KIROCREW_BIN|$(command -v kirocrew)|g" ~/.config/systemd/user/kirocrew.service
sed -i "s/%u/$(whoami)/g" ~/.config/systemd/user/kirocrew.service
sed -i "s/NVM_NODE_VERSION/$(node --version)/g" ~/.config/systemd/user/kirocrew.service
systemctl --user daemon-reload
systemctl --user enable kirocrew
systemctl --user start kirocrew
```

`systemctl --user status kirocrew` should report `active (running)`.

> **`Failed to get D-Bus connection` while running `systemctl --user`?** Your
> shell has no `XDG_RUNTIME_DIR`, which is how the client finds the per-user bus
> socket. This is normal in a non-login shell, in a `cron` job, and inside an
> agent-spawned subprocess. Export it and retry:
> `export XDG_RUNTIME_DIR=/run/user/$(id -u)`.

Manage a user unit:

| Action | Command |
|---|---|
| Status | `systemctl --user status kirocrew` |
| Restart | `systemctl --user restart kirocrew` |
| Logs | `journalctl --user -u kirocrew -f` |
| Uninstall | `systemctl --user disable --now kirocrew` |

### Hand-rolled system unit

If you want to customize the unit rather than let `kirocrew service install`
generate it:

```bash
KIROCREW_BIN=$(command -v kirocrew 2>/dev/null || echo "$HOME/.local/bin/kirocrew")

sudo tee /etc/systemd/system/kirocrew.service << EOF
[Unit]
Description=Kiro Crew AI Agent Gateway
After=network-online.target
Wants=network-online.target
StartLimitBurst=3
StartLimitIntervalSec=300

[Service]
Type=simple
User=$(whoami)
ExecStart=$KIROCREW_BIN gateway
Restart=always
RestartSec=10
LimitNOFILE=65536
LimitCORE=0
SyslogLevelPrefix=no
WorkingDirectory=$HOME
Environment=HOME=$HOME
Environment=PATH=$(dirname $KIROCREW_BIN):$HOME/.local/bin:$HOME/.nvm/versions/node/$(node -v 2>/dev/null || echo v20.0.0)/bin:/usr/local/bin:/usr/bin

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now kirocrew
```

Tail it with `sudo journalctl -u kirocrew -f`. Getting `PATH` right matters:
the unit does not inherit your interactive shell's environment, so `kiro-cli`,
`node`, and `npx` must all be reachable from the `PATH` you set here or MCP
servers and tool calls fail with ENOENT.

---

## 4. Troubleshooting

| Symptom | Fix |
|---|---|
| `kirocrew: command not found` after install | Put pip's script dir on `PATH` (often `~/.local/bin`), then `source ~/.bashrc` or re-login |
| Agent backend errors or timeouts | Confirm Kiro is signed in (`kirocrew kas whoami`, or sign in with `kirocrew kas login`); `kirocrew doctor` reports the engine and sign-in status |
| Service will not start | `sudo journalctl -u kirocrew -n 50` (system unit) or `journalctl --user -u kirocrew -n 50` (user unit) |
| Service restart-loops then gives up | `StartLimitBurst=3` within 5 minutes stops the loop on purpose. Read the logs, fix the cause, then `sudo systemctl reset-failed kirocrew` |
| `systemctl --user` says `Failed to get D-Bus connection` | `export XDG_RUNTIME_DIR=/run/user/$(id -u)` |
| Gateway will not bind the port | Something else already owns it, usually a tmux gateway. `tmux kill-session -t kirocrew`, then `ss -ltnp \| grep 5476` |
| SSH tunnel connection refused | Confirm the gateway is running and listening: `ss -ltnp \| grep 5476` on the remote host |
| Dashboard loads over the tunnel but the live view flaps online/offline | The TLS-terminating proxy must forward `X-Forwarded-Proto: https`; without it the auth cookie is set without `Secure` and mobile browsers withhold it from the `wss://` upgrade. Refresh itself keeps working (the refresh cookie is `SameSite=Lax`, so it still rides ordinary HTTPS requests), but both cookies then lack `Secure` and could be sent over plain HTTP — fix the header rather than living with it |
| Chat link still points at `localhost` | Set `dashboard.url` in `config.json` and restart the gateway |
| Link opens to "token expired" | The presigned URL must be opened within 5 minutes. Request a fresh link |
| Session drops sooner than you expect | You should be refreshed silently for 30 sliding days. If you are re-minting every ~20 hours instead, the refresh cookie is not reaching `/api/auth/refresh` — confirm the browser is sending an `mc_refresh_<port>` cookie whose port suffix matches the port the gateway resolved for the request, and check the browser console for `[refresh]` warnings. Raising the initial mint (`/kirocrew dashboard 20h`) only widens the access cookie; it does not repair a broken refresh |
| Phone cannot reach the tunnel URL | Verify the tunnel process is running and connected on the gateway host |
| Settings will not save over the tunnel | By design. Config-write and secret-reveal endpoints require a direct-local request, and the forwarding headers a tunnel or reverse proxy adds mark the request as remote. Change these over an SSH session on the host, or through an `ssh -L` forward, which adds no forwarding header |
| "Embeddings not ready" in the dashboard | The ~610MB model downloads in the background over HTTPS on gateway start. `kirocrew doctor` probes the resolved URL; set `KIROCREW_EMBED_MODEL_URL` for a mirror. Memory falls back to keyword search until it lands, and the agent keeps working |

## See also

- [install.md](install.md): all build and install methods
- [docker.md](docker.md): container deployment, including `KIROCREW_BIND`
- [slack-setup.md](slack-setup.md): chat app creation and configuration
- [../system-specs/modules/dashboard-token-auth.md](../system-specs/modules/dashboard-token-auth.md): the full access + refresh cookie design
- [../architecture/security-deep-dive.md](../architecture/security-deep-dive.md): token auth, origin checks, the local-request gate
