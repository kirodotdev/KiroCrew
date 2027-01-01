# Getting Started with Kiro Crew

Kiro Crew is an autonomous AI agent layer that runs on your own machine on top of
a Kiro agent engine: by default KAS, Kiro Crew's own pinned `@kiro/agent`
engine. It adds persistent memory, scheduled jobs,
background subagents, self-learning, and multi-session orchestration, and you
talk to it from a web dashboard, from the terminal, or from messaging channels
like Slack, Discord, and Telegram.

## Prerequisites

| Requirement | Needed for | Floor |
|-------------|------------|-------|
| **Python** + pip | Backend | `>= 3.12` |
| **Node.js** + npm | Building the dashboard from source | `>= 22.12` (24 LTS recommended) |

Node is only needed to *build* the dashboard. The prebuilt wheel, the macOS DMG,
and the Linux AppImage all ship the dashboard already bundled, so if you install
one of those you need neither Node nor a compiler.

**Platforms: macOS, Linux, and Windows.** Windows runs natively from a Python
source install and is launched as `python -m kiro_crew gateway`.

Embeddings need no setup step. They run in-process, and on first start the
gateway downloads the embedding model (about 610 MB) in the background and
verifies it against a pinned sha256. Until it lands, memory search falls back to
keyword search and picks up semantic search automatically with no restart.

## Installation

### Prebuilt wheel from the release CDN (fastest)

```bash
curl -fsSL https://download.crew.kiro.dev/cli.sh | sh
```

This installs a signed, sha256-verified `kirocrew` wheel. `stable` is the
default channel; pass `--channel insider` or `--channel nightly` to track a
faster one, or `--version X.Y.Z` to pin an exact release. The installer uses
`pipx` when available, otherwise it creates a managed venv and symlinks
`kirocrew` into `~/.local/bin`.

Kiro Crew is not published to PyPI, and a different project named `kirocrew`
is. So `pip install kirocrew` installs that project, and so does any pip setup
that adds the release channel's index beside PyPI (`--extra-index-url`): pip
takes the highest version from either index. Install from one index instead.

**uv** tracks a channel. uv's default index strategy takes `kirocrew` only from
the first index that has it, and PyPI serves only its dependencies:

```bash
umask 022
cat > kirocrew-uv.toml <<'EOF'
[[index]]
url = "https://updates.crew.kiro.dev/feed/stable/simple/"
EOF
uv tool install --config-file kirocrew-uv.toml kirocrew
```

uv records the index with the tool, so `uv tool upgrade kirocrew` upgrades from
the same channel. Swap `stable` for `nightly` to track nightly builds. The
`insider` index lists both stable and prerelease versions, and uv prefers the
stable one; use the wheel URL below for insider.

**pip** installs one exact wheel by URL. Read the channel's current wheel and
its sha256 from `latest-cli.json`, then install it:

```bash
umask 022
curl -fsS https://updates.crew.kiro.dev/feed/stable/latest-cli.json
# Copy wheel_url and sha256 from the output:
pip install "<wheel_url>#sha256=<sha256>"
```

pip checks the hash and looks up no `kirocrew` name on any index. Swap `stable`
for `insider` or `nightly` in the URL for another channel.

Create the venv and install under `umask 022`. Under umask `002`, a common
default on Ubuntu and Fedora, `python -m venv` and pip leave the venv
group-writable, and `kirocrew service install` then refuses to attach the
AppArmor profile the agent sandbox needs on hosts that restrict user namespaces.
`chmod -R g-w <venv>` repairs an existing install.

### From a source checkout

```bash
umask 022                       # see the umask note above
git clone --filter=blob:none --single-branch https://github.com/kirodotdev/KiroCrew.git
cd KiroCrew
cd website && npm install && npm run build && cd ..
pip install -e ".[voice]"       # [voice] adds the optional speech-to-text extras
```

The dashboard has to be built before the backend install, because the built
`website/dist` is staged into the package and served by the gateway. `make
build` does both steps plus a `.venv`.

### Agent backend: KAS

The default harness is KAS (`agent.acp_backend: kas`), which runs Kiro Crew's
own bundled engine; a saved `kiro` runs on it too.
Sign in to Kiro on the dashboard's **Kiro account** page, or run:

```bash
kirocrew kas login
```

On the first dashboard launch, the Set up Kiro page walks through the sign-in.
**Windows: a terminal that cannot find `kirocrew` usually lacks the shim folder on `PATH`.**
The installer puts the CLI shim in `%USERPROFILE%\.kiro\crew\kirocrew-bin`, and a fresh
terminal only picks a `PATH` change made after it opened. Call the shim by its full path,
`& "$env:USERPROFILE\.kiro\crew\kirocrew-bin\kirocrew.exe" <command>`, or add that folder to
the user `PATH` and open a new terminal.

The gateway downloads Kiro Crew's pinned engine and its Node runtime in the
background when it starts, and a chat that finds it still missing installs it;
`kirocrew kas install` does it by hand, and
`kirocrew kas route` prints which program owns the sign-in.

**Where to sign in on the Kiro Agent (KAS) harness.** KAS chats always run on
Kiro Crew's own engine and use Kiro Crew's own Kiro sign-in by default (or a
Kiro API key, below), never kiro-cli's.
Sign in from the dashboard's **Kiro account**
settings tab (a chat that needs it
offers the same sign-in above the message box), or in a terminal on the gateway host with
`kirocrew kas login`. A chat error saying "Not signed in to Kiro" or "Access
denied. Please check your authentication." is fixed there; then send the message
again. A company (IAM Identity Center) sign-in that can use several Kiro profiles
asks in the dashboard which profile, and so which credit pool, to use.
`kirocrew kas login` does not ask: it keeps the profile you are already signed in
with when it is offered, else the first, and names the one it used. To switch
later, press **Change Kiro profile** on the **Kiro account** tab: no new sign-in
is needed, and a chat on this sign-in starts a new agent on the new profile
before its next turn.

**AWS GovCloud (US).** Kiro Crew supports Kiro profiles in `us-gov-west-1` and
`us-gov-east-1`. On the **Kiro account** tab pick **Company SSO** (IAM Identity Center) and enter:

- **Start URL**: your AWS access portal URL, in either form:
  `https://start.us-gov-home.awsapps.com/directory/your-directory` or
  `https://ssoins-your-instance.us-gov-west-1.portal.amazonaws.com`.
- **AWS Region**: the Region your Identity Center is in, `us-gov-west-1` or
  `us-gov-east-1`. Left empty, Kiro Crew uses the Region the URL names, or
  `us-gov-west-1` when it names none.

In a terminal: `kirocrew kas login --provider idc --start-url <url> --region us-gov-west-1`.
With a **Work account** sign-in the Kiro sign-in page finds the Region. If your
organization also uses Kiro in a commercial Region, fill in both the GovCloud Region and
your work e-mail. If the page finds your organization in the other partition than the
Region you typed, the sign-in stops and says so.

Your GovCloud sign-in is sent only to GovCloud hosts, so these do not work with it:
Remote Control through the Kiro relay, which runs in commercial Regions only, and
features that use the Kiro web service at `app.kiro.dev`, such as settings and memory
synced from your Kiro account and apps that call it.
Use the sign-in above, not a Kiro API key, for a GovCloud profile.

**Signing in with a Kiro API key.** To set a key up, the machine owner can press
**Use a Kiro API key** on the **Kiro account** tab instead of signing in. **Save key** writes it as
`KIRO_API_KEY` to the data home's `.env` and turns on
`agent.kas_api_key_sign_in` and the Kiro Agent harness; the key is never shown
again. When the gateway's own environment already sets `KIRO_API_KEY`, the form
has no key field: its **Use this key** button turns the same settings on for that
key and writes nothing to `.env`. The form opens for such a key only when neither
machine mode nor a workload identity is in use. While you are signed in and neither machine mode nor a workload identity is in
use, the form's **Use this key instead of my sign-in** box (`agent.kas_api_key_first`) puts the key ahead of your sign-in, which is kept
for later. While the key comes first and your sign-in is still valid, **Use my
sign-in instead** puts the sign-in first again and keeps the key saved. With the
key not first, a stored sign-in wins even once it expires: the key takes over only
after **Sign out** or `kirocrew kas logout` removes it.
A saved key shows **Replace key** and **Remove key**, even while unused. A saved
key that is not in use also shows **Use this key**, unless machine mode or a
workload identity is in use: it puts the key ahead of your sign-in
(`agent.kas_api_key_first`) without replacing the key or signing you out.
**Remove key** takes it out of `.env` and turns both key settings off. A key set
in the gateway's own environment cannot be replaced or removed here: in place of
**Remove key** it shows **Stop using key** while the engine uses it, which turns
both key settings off and leaves the key set. A save that moves the engine between
your sign-in and the key lets a running turn finish and starts agents on the new
sign-in at their next turn; that next turn ends any background job still running
on the old sign-in. A save that leaves your sign-in first changes nothing for them. **Remove key** and **Stop using key** act like **Sign out**: the
running sub-agents of an idle Kiro chat are cancelled, even ones that ran on your
sign-in and never used the key. A teammate and a
relayed remote pane do not see the form.

On a host with no dashboard, `kirocrew kas login --api-key-stdin` saves a key the
same way: it reads one line from standard input (`< keyfile`, or a pipe) and, on a
terminal, asks for the key without showing it. A remote crew you launch can sign
in with the key you saved on this computer, with no device code: the launch hands
it to the new machine sealed, so AWS never stores it.

**Changing the Kiro sign-in while work is running.** Kiro Crew's own sign-in
holds one Kiro account at a time, and every chat, sub-agent and cron job on the
Kiro Agent that uses Kiro Crew's sign-in uses that account. **Switch account**
and **Sign out** on the **Kiro account** tab, and `kirocrew kas logout`, apply to
all of that work without asking first; **Change Kiro profile** says what it will
do before you confirm. What happens next:

- After **Switch account** or **Change Kiro profile**, an idle chat or cron job
  moves to the new account on its next message or run. Its transcript is kept;
  the agent starts a new conversation. After **Sign out** or `kirocrew kas
  logout` it is retired the same way, and what replaces it is described below.
- A reply or cron run that is already running is not stopped. It keeps the
  access token it already holds until that token expires, then is given the new
  account's (after **Sign out**, it is told it is not signed in), so one long
  run can be billed partly to each account. It may also fail at that point;
  Kiro Crew does not test what happens when the account changes mid-reply. It
  is replaced at its next turn.
- After **Switch account**, sub-agents that are already running keep running
  and are not cancelled, and are given the new account the same way. A
  sub-agent that a still-replying chat starts, or one queued before the switch,
  can run inside the chat's agent process and so on the old account. Other new
  sub-agents usually start on the new account, but one can still be handed an
  older sub-agent process that is busy and has no record of its account.
- After **Sign out**, the running sub-agents of an idle chat are cancelled.
  Those of a chat that is still replying keep running until that reply ends;
  the next account check that sweeps after that cancels the rest. Then nothing
  more runs on the Kiro Agent until you sign in again, except: Kiro Crew's own helper prompts
  (such as chat titles) can still use a helper process from before the sign-out
  until it is retired; when Kiro Crew runs its own engine with `agent.kas_api_key_sign_in`
  on and `KIRO_API_KEY` set, new work runs on the key's account; and an agent in
  a container that runs Kiro Crew's own engine and borrows its host's Kiro
  sign-in uses the host's.

Kiro Crew checks the account before a chat turn, a cron run, a channel reply, a
task step, a workflow task or a finished sub-agent's report. The check is
best-effort: if it fails (or, for anything other than a chat turn, takes more
than 30 seconds), the work goes ahead on the process it already has, which can
still be on the old account.

To keep work on one account, change the sign-in only when no chat is replying
and no sub-agent, task, workflow or cron job is running. Pause the cron jobs that
belong to the old account first (`kirocrew cron pause <id>`), because later
runs use whichever account is signed in then. Signing out and then in again, as
`kirocrew kas logout` then `kirocrew kas login` does, is treated as a sign-out if
an account check runs in between, so prefer **Switch account** when sub-agents
are running.

Already a kiro-cli user? [Coming from kiro-cli](coming-from-kiro-cli.md) covers
what carries over (agents, MCP servers, steering), why a Crew chat
behaves differently from `kiro-cli chat`, and how to get CLI-style behaviour.
Coming from Claude Code? [Coming from Claude Code](coming-from-claude-code.md)
says what Kiro Crew adds around it and how to run Claude Code as the harness.

## First-Time Setup

```bash
kirocrew setup
```

This interactive wizard says whether Kiro is signed in, saves the project
directory so Kiro Crew works from any working directory, installs the agent
config to `~/.kiro/agents/kirocrew.json`, and walks through the workspace
directory, timezone, dashboard URL, and the `http://kirocrew.localhost:5476`
custom domain. It configures no messaging channels: connect them after setup
from the dashboard, or run `kirocrew setup --slack` for the guided Slack setup.

To browse, open **Settings ÔåÆ Browser**. The agent browses through one driver that
the gateway runs for it, and the page is shown in the chat as a live card you can
take over with one click. Install the engine (one click, no Node.js), then either
connect your own Chrome (turn on `chrome://inspect/#remote-debugging` once and
click **Allow** when Chrome asks) or skip that and let the agent use Kiro's own
headless Chromium. Logins happen when you take the card over, which is also how
you complete a CAPTCHA or a 2FA prompt; the agent never types a password. A
browser CLI directory left under the data home by an earlier version is no
longer used; `kirocrew doctor` names it so you can delete it.

Use `kirocrew setup --agent-only` to reinstall just the agent config and skip
the other wizard steps. `--electron-only` installs only the desktop app (macOS),
and `--clean` treats the run as a fresh install rather than merging MCP servers
and tools from an existing config.

### Messaging channels (optional)

The default wizard configures no messaging channels ÔÇö the dashboard and CLI need
none. Two channels have a guided terminal setup: `kirocrew setup --slack`, and
`kirocrew setup --whatsapp`, which reports the optional `whatsapp` extra and the
pairing state before enabling the channel. Both are ignored with `--agent-only`.

`--slack` prompts for:

- `SLACK_APP_TOKEN` starts with `xapp-`
- `SLACK_BOT_TOKEN` starts with `xoxb-`
- `KIROCREW_OWNER_ID` is your Slack user ID (starts with `U`)

Use the user ID from the workspace where the bot is installed: your user ID is
different in every Slack workspace. Only the owner is authorized to interact
over Slack.

These are stored in `~/.kiro/crew/.env`.

Every other messaging channel is connected from the dashboard ÔÇö the roster is in
[the documentation index](index.md#chat-channels), and each channel has its own
doc there.

## Starting Kiro Crew

### Gateway mode (dashboard + messaging channels)

```bash
kirocrew gateway
```

This starts the full server: web dashboard, listeners for every configured
messaging channel, cron scheduler, heartbeat, and update checker. The dashboard
is at `http://localhost:5476`.

### Chat mode (CLI only)

```bash
kirocrew chat                            # interactive REPL
kirocrew chat -m "what's the weather like?"   # single message
kirocrew chat --continue                 # reopen your last chat in this folder
kirocrew chat --resume <id>              # reopen one of the chats --list shows
kirocrew chat --continue --or-new -m "next step"   # continue, or start a chat if there is none
kirocrew chat --list                     # your recent terminal chats
```

Lightweight mode: no messaging channels, no dashboard, just a terminal
conversation. The agent works in a folder of its own, whatever folder you start
the chat in. The interactive chat names it at the start.

## Verifying Your Setup

```bash
kirocrew doctor
```

Reports, among other checks, the resolved platform edition, the KAS engine
and the Kiro sign-in, the project directory, the agent config and its MCP entries,
confinement and the sandbox, services, channels and access, workload, Slack
credentials, gateway status, and the embedding runtime and model. It repairs
missing MCP entries where it can, and prints a specific fix hint for anything it
cannot. `kirocrew doctor --help` lists its options.

## Updating

```bash
kirocrew update
```

For a source checkout this updates the checkout and rebuilds it. Restart the gateway with `kirocrew restart` to use the new version. Clicking "Update Available" in the dashboard topbar runs the same path.

## Running in the Background

```bash
kirocrew service install     # launchd LaunchAgent on macOS, systemd unit on Linux
kirocrew service status
kirocrew service uninstall
```

The service survives an SSH disconnect, restarts on crash, and starts on boot.
On Linux the install prompts for `sudo` once to write the unit; the gateway
itself then runs as your own user. macOS needs no `sudo`.

Tail its output with `kirocrew logs -f`.

## Dev Mode

```bash
export KIROCREW_HOME=.kirocrew-dev
export KIROCREW_PORT=6777
kirocrew gateway
```

`KIROCREW_HOME` gives the instance its own data directory, so dev memory, crons,
and sessions never touch your real `~/.kiro/crew`. `KIROCREW_PORT` lets a second
gateway run alongside the first. The two together are what make it safe to run
several Kiro Crew instances at once.
