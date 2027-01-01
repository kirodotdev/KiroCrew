# Slack Setup Guide

How to create a Slack app for Kiro Crew and connect it.

> **Slack is optional**: If you don't need Slack, skip this entirely. The default `kirocrew setup` configures no messaging channels, and the gateway runs the web dashboard without any. When you are ready to connect Slack, run `kirocrew setup --slack` to enter the tokens created below.

Kiro Crew connects to Slack using **Socket Mode** by default (`slack.transport: socket`), so it runs entirely from your own machine over an outbound WebSocket: no public URL, no inbound webhooks, and no hosting required. You just need a Slack workspace where you can install an app.

---

## Choose Your Path

There are **two independent paths** to create a Slack app. Pick one, and do not mix them.

| Path | Steps | Best for |
|------|-------|----------|
| **[Setup wizard](#the-setup-wizard-in-settings)** in the dashboard | 6 screens | Most users; the same manifest as Path A, one screen per step, no restart |
| **[Path A: Manifest](#path-a-create-via-manifest-recommended)** (recommended for the CLI) | 6 steps | CLI users; auto-configures all scopes, events, and permissions in one shot |
| **[Path B: Manual](#path-b-manual-setup)** | 11 steps | If you need to customize scopes or understand each setting individually |

Both paths require a Slack workspace where you can install apps (see [Prerequisites](#prerequisites)).

---

## Prerequisites

- A **Slack workspace** where you have permission to install apps. If you don't have one, create a free workspace at <https://slack.com/get-started>. You can install your own apps in a workspace you own.
- Python and Kiro Crew installed through a [supported install path](install.md#install-paths), so you can run the `kirocrew` CLI.

> **Tip**: Use a personal or test workspace for your first run. You can always export the app manifest and recreate the app in another workspace later (see [Reusing the App in Another Workspace](#reusing-the-app-in-another-workspace)).

---

## The Setup Wizard in Settings

Open the dashboard → **Settings → Messaging Channels → Slack**. Click **Setup wizard** at the top of the panel to open the setup wizard; it never opens by itself, and **Close** hides it on any step. The panel's own **Copy manifest YAML** and setup-guide link stay available below it. It runs Path A one screen at a time, each with a picture of where to click in Slack:

1. **Workspace**: confirm you have a workspace you may install apps in.
2. **Create**: type a short name (usually your username; the field keeps it lowercase and at most 22 characters, the room Slack leaves in the slash command), click **Create Slack app**, pick the workspace in Slack and click **Create**, then **I created the app**. The app is named `KiroCrew-<name>` and its slash command `/kirocrew-<name>`, so it does not clash with anyone else's; the wizard saves that command as `slack.command`.
3. **Bot token**: install the app (**OAuth & Permissions → Install to Workspace**) and paste the `xoxb-` token. In a company workspace the button may read **Request to Install**: an admin approves the app first.
4. **App-level token**: the wizard links the app's **Basic Information** page; generate a token with `connections:write` and paste the `xapp-` token.
5. **Owner**: click **Claim in Slack**, send the bot any direct message within 10 minutes, and click **This is me** on your message; the wizard moves on once the bot is connected. Pasting your Slack member ID is the fallback: the wizard saves it and runs **Reconnect**, no gateway restart, unless the gateway already runs with a different owner. Reconnect cannot change the owner, so the step then says to restart the gateway. If Slack rejects the saved tokens, the step says to go Back to step 3 and paste them again.
6. **Test**: open the bot's DM from the wizard, send any message, and confirm you got a reply.

The settings are written only from the machine running the gateway; a remote dashboard sees the steps as text.

**Organization guide link.** An organization can link its own setup guide (for example, how to get a workspace you may install apps in) on the wizard's first step:

```bash
kirocrew config set slack.setup_guide_url https://wiki.example.com/slack-setup
```

Only an `https://` URL is shown; any other value is ignored.

---

## Path A: Create via Manifest (Recommended)

### Step 1. Generate the Manifest

```bash
kirocrew manifest --url
```

This prints a one-click URL that opens Slack's "Create New App" page with all scopes, events, and permissions pre-filled:

```
🔗 Click to create your Slack app:
https://api.slack.com/apps?new_app=1&manifest_yaml=...

   Slash command: /kirocrew-<alias> — the gateway answers it as soon as the app is installed.
   Save the name so help text and manifest updates keep it (applies live, no restart):
   kirocrew config set slack.command kirocrew-<alias>
   Slack Code switches rendered: none
```

The app's slash command is `/kirocrew-<alias>` (lowercase, cut to Slack's 32-character limit), so people with different aliases in one Enterprise Grid org register different commands. Two aliases that differ only in case, or only after their first 22 characters, still collide; pass `--alias` to pick another. The gateway answers `/kirocrew` and any `/kirocrew-<alias>` your app registers right away, with no restart. Run the printed `kirocrew config set slack.command` line too: Settings → Messaging Channels → Slack renders manifest updates from that saved name, so without it an update would rename the command back to `/kirocrew`. The change applies live. `kirocrew setup --slack` keeps offering `kirocrew` (or your configured command) as its default.

### Step 2. Create the App from the Link

1. Click (or Cmd-click) the URL printed in Step 1
2. **Select your workspace** from the workspace dropdown
3. Click **Create**

<details>
<summary><strong>Alternative: paste manifest manually</strong></summary>

If the URL doesn't work, generate the raw YAML instead:

```bash
kirocrew manifest -o ~/.kiro/crew/slack-manifest.yaml
```

Then:
1. Go to <https://api.slack.com/apps> → **Create New App** → **From a manifest**
2. Select your workspace
3. Paste the contents of `~/.kiro/crew/slack-manifest.yaml`
4. Click **Create**

</details>

### Step 3. Generate App Token

1. **Basic Information** → **App-Level Tokens** → **Generate Token and Scopes**
2. Add scope `connections:write` → **Generate**
3. Copy the `xapp-...` token. This is your **App Token**

> **Why by hand?** Slack manifests can declare `socket_mode_enabled: true`, but the App Token (`xapp-...`) must still be generated in Slack's UI. There is no API or manifest field for token generation.

### Step 4. Install to Workspace

1. Go to **Features → OAuth & Permissions** → **Install to Workspace**
2. Approve the installation
3. Copy the `xoxb-...` token. This is your **Bot Token**

> **"Install App" button greyed out?** The Settings → Install App page sometimes has the button disabled due to a Slack UI bug. Use **Features → OAuth & Permissions → Install to Workspace** instead, which does the same thing.

> **Workspace admin approval?** Some workspaces restrict who can install apps. If your install needs approval, an admin of that workspace must approve it. In a workspace you own, you can self-approve.

### Step 5. Configure Kiro Crew

Run the Slack-specific interactive setup, which prompts for both tokens:

```bash
kirocrew setup --slack
```

Paste your App Token (`xapp-...`), Bot Token (`xoxb-...`), and your Slack Member ID when prompted.

To find your Slack Member ID: open your workspace in Slack → click your profile picture → **Profile** → **⋮** → **Copy member ID**.

> ⚠️ **Your Member ID is per-workspace.** If you install the app in a different workspace, your Member ID changes, so use the ID from the workspace where Kiro Crew is installed.

### Step 6. Verify & Run

```bash
kirocrew doctor    # verify tokens and config
kirocrew gateway   # start Kiro Crew
```

Open your workspace in Slack, find your app in the Apps section, and send it a DM. The app only lives in the workspace where you installed it.

**You're done!** 🎉 Skip ahead to [After Setup](#after-setup) for next steps.

---

## Path B: Manual Setup

Use this path if you want to configure each scope and event individually, or if you need to customize the app beyond what the manifest provides.

### Step 1. Create the App

1. Go to <https://api.slack.com/apps> → **Create New App** → **From scratch**
2. Name: something unique (e.g. `kirocrew`). Generic names may conflict with existing apps in the same workspace
3. Workspace: **select your workspace**

### Step 2. Enable Socket Mode & Get App Token

1. **Settings → Socket Mode** → Toggle **ON**
2. Click **Generate Token** → add scope `connections:write` → **Generate**
3. Copy the `xapp-...` token. This is your **App Token**

### Step 3. Add Bot Scopes

Go to **Features → OAuth & Permissions → Bot Token Scopes** and add:

| Scope | Purpose |
|-------|---------|
| `app_mentions:read` | Respond when @mentioned |
| `chat:write` | Send, update, and delete messages |
| `channels:history` | Read channel messages (for @mentions) |
| `channels:read` | List public channels (the channel picker) and read channel metadata |
| `groups:read` | List private channels the bot is in and read their metadata |
| `im:history` | Read DM history |
| `im:read` | View DM metadata |
| `im:write` | Open DMs |
| `reactions:write` | Add and remove emoji reactions |
| `files:read` | Read uploaded files |
| `files:write` | Upload screenshots |
| `users:read` | Profile lookups (`users.info`) resolve a sender's real name. Without it the lookup fails and is caught: the display name falls back to the matching `slack.allowed_users` entry, then to the raw Slack member ID |
| `users:read.email` | **Share Slack access** adds a person by their email (`users.lookupByEmail`). Without it that lookup is refused with a reinstall hint, and adding by member ID still works |
| `commands` | Slash commands |

The `emoji:read` bot scope is deliberately **not** in the shipped manifest.
Add it only if you want custom workspace emojis to appear in the emoji picker.

`groups:history` (with the `message.groups` event) is offered on a commented
line, since a workspace admin may refuse an app that reads every message of a
private channel. Without it the bot still answers an @mention in a private
channel. It does not hear a thread reply there that has no @mention, cannot
read earlier messages there, and cannot read a tracked private channel. Add
both and reinstall the app to have that. The code channels switch adds them
for you, because a code channel can be private. What your app holds does
not change the manifest Settings or `kirocrew manifest` gives you, so an app that
already holds `groups:history` and `message.groups` keeps them only if you
uncomment both lines before you save the manifest in Slack.

`canvases:write` is offered on a commented line of the manifest (the code
channels switch adds it for you). Uncomment it, or add the scope in Slack, and
reinstall, if you use Conductor threads (`slack.thread_conductor`): Kiro Crew
then also keeps the work in progress of every Conductor thread of a channel in
one canvas it makes there, named **Conductor work board** and shown as a tab of
the channel, so nobody has to scroll a thread to find the work board. Each
thread's board links it. Kiro Crew writes only that canvas, never the channel's
own canvas or one a person made, and sets it to read-only for the channel.
Without the scope the work board stays a message in each thread.

> **Upgrading an existing app?** Adding a scope to the manifest does not
> retroactively grant it: Slack only grants new scopes when the app is
> **reinstalled** to the workspace. After adding scopes (or importing an
> updated manifest), go to **Settings → Install App → Reinstall to Workspace**
> and copy the new Bot Token. Importing a manifest from `kirocrew manifest`
> renames the app's slash command to `/kirocrew-<alias>`. The gateway answers
> it right away; run the `kirocrew config set slack.command` line it prints so
> later manifest updates keep that name. No restart is needed.

### Step 4. User Scopes

Add none. The Kiro Crew gateway uses only the bot token, so the generated
manifest asks for no user scope.

Turning on **Slack tools for your agents** (see
[Slack Code](#slack-code-agent-sessions-code-channels-and-slack-tools) below)
adds the 18 read-only user scopes Slack's MCP server needs, for each person's
own Slack sign-in.

An app made from an earlier manifest holds ten user scopes (`search:read` and
the like). Replacing its manifest with a current one takes them off. Nothing in
Kiro Crew uses them; if a tool of your own uses that app's `xoxp-...` token,
add the scopes it needs back under **User Token Scopes**.

### Step 5. Subscribe to Events

1. **Features → Event Subscriptions** → Toggle **ON**
2. Under **Subscribe to bot events**, add all of these:
   - `message.im`
   - `message.channels`
   - `app_mention`
   - `app_home_opened`

   Add `message.groups` too only if you added `groups:history` in Step 3.
3. Click **Save Changes**

### Step 6. Add Slash Commands

**Features → Slash Commands** → **Create New Command**:

| Field | Value |
|-------|-------|
| Command | `/kirocrew-<alias>` (for example `/kirocrew-jdoe`) |
| Short Description | Dashboard access, agent, session, and channel controls |
| Usage Hint | `dashboard [duration] \| agent [name] \| sessions \| #channel` |

Use your own alias in the name. In an Enterprise Grid org, many people's apps can register the same plain `/kirocrew`. There, Slack answers it with `invalid_service` and never delivers it, even though DMs to the bot work. Path A and the setup wizard already name the command `/kirocrew-<alias>` for this reason.

The gateway answers `/kirocrew` and any `/kirocrew-<alias>` without a restart. Save the name you register as `slack.command` (manifest updates are rendered from it); for any other name, set it as `slack.command` in `~/.kiro/crew/config.json` (default: `kirocrew`); it applies without a restart and is also the name help text shows:

```json
{
  "slack": {
    "command": "kirocrew-jdoe"
  }
}
```

When creating the command, check **Escape channels, users, and links sent to your app** so mentions resolve to `<@U1234|user>` format.

### Step 7. Enable Interactivity

**Features → Interactivity & Shortcuts** → Toggle **ON**

No Request URL needed: Socket Mode handles it. This is what makes the Block Kit
buttons work, including tool approval (approve / trust / reject), the
multiple-choice option buttons, the cron and subagent acknowledge buttons, and
the session Resume / End buttons.

### Step 8. Enable App Home

**Features → App Home**:

- Enable **Home Tab**
- Enable **Chat Tab**
- Check **"Allow users to send Slash commands and messages from the chat tab"**

### Step 9. Install to Workspace & Get Bot Token

1. **Features → OAuth & Permissions** → **Install to Workspace** → Approve
2. Copy the `xoxb-...` token. This is your **Bot Token**

> **"Install App" button greyed out?** Use **Features → OAuth & Permissions → Install to Workspace** instead (known Slack UI bug).

### Step 10. Configure Kiro Crew

Same as [Path A, Step 5](#step-5-configure-kiro-crew).

### Step 11. Verify & Run

Same as [Path A, Step 6](#step-6-verify--run).

If you add scopes to an existing app, reinstall it from **OAuth &
Permissions** before testing. Slack does not grant newly declared scopes to
tokens from an older installation.

---

## After Setup

### Manual Token Configuration

If you prefer to configure tokens manually instead of using `kirocrew setup --slack`:

```bash
mkdir -p ~/.kiro/crew
cat > ~/.kiro/crew/.env << 'EOF'
SLACK_APP_TOKEN=xapp-your-app-token-here
SLACK_BOT_TOKEN=xoxb-your-bot-token-here
KIROCREW_OWNER_ID=your-slack-member-id
EOF
chmod 600 ~/.kiro/crew/.env
```

### Changing a Setting in the Dashboard

On Settings → Messaging Channels → Slack, each control shows the value Kiro Crew is using. An
on/off switch is saved as you flip it, and **Saved** appears beside that switch. A field you
type in, a list, or a menu shows **Not saved yet** until you select **Save Slack settings**,
which can be selected only while something waits for it and then stays at the bottom of the
page. A switch that
could not be saved goes back, with the reason beside the button.

### Who Can Use It

By default only the owner (`KIROCREW_OWNER_ID`) can use Kiro Crew in Slack. To let
another person in, add them in the dashboard: Settings → Messaging Channels → Slack →
**Share Slack access**. `/<command> users` says the same in one line. Anyone else who
writes to the bot is told, in a message only they see, who the owner is and where
the owner adds people. `slack.allowed_users` and `slack.open_channels` admit nobody,
and nobody is asked to approve a person who joins a channel.

> **Setting or changing `KIROCREW_OWNER_ID` invalidates existing dashboard
> sessions.** The value is not just the Slack DM routing target — it is also the
> dashboard's authorization principal and the subject baked into every dashboard
> token at mint time. A dashboard session signed in before the value was set (or
> before it changed) keeps its old subject for its whole life, so owner-only
> actions (the Trust/YOLO switch, tool approvals, worktree creation, cloud
> setup, and the other owner-gated surfaces) are denied for it afterwards. For a
> session from before an owner was FIRST configured, the dashboard detects the
> case and shows a sign-in banner; a session signed in under a PREVIOUS owner
> value is denied with the generic response and likewise needs a fresh sign-in.
> Either way, run `kirocrew token` and open the fresh link to re-authenticate
> under the new owner.

### Opening a Thread Without an Answer

End a top-level message with the thread icon (`:thread:`, 🧵) and Kiro Crew leaves it
alone: no reply, no reaction. Use it to name a topic, then write the real request as a
reply in that thread, or start a Bot there with `!bot <name>` or a Conductor with
`!conductor`. The first reply starts the conversation, and the agent sees the opener as
the thread's first message. In a channel that needs a mention, mention the bot in the
opener; the replies in its thread then need none.

A `!` command still runs when it ends with the icon. A file attached to the opener is
not read, so attach it to a reply.

### Reaction Emojis

Kiro Crew shows that it picked up your message without a trail of reactions:

- Where Slack shows the bot's native thread status ("Kiro Crew is working on your request…", e.g. in the assistant DM), that status is the progress signal and your message gets no reaction.
- Where it does not, your message gets a single 👀 while it is being answered. It is removed when the reply lands: the reply itself is the done signal.
- A turn that fails gets 😱, on either surface.

Customize or disable:

```json
{
  "slack": {
    "reactions": {
      "queued": "hourglass_flowing_sand",
      "error": "warning"
    },
    "reactions_enabled": true
  }
}
```

Set `reactions_enabled` to `false` to disable both. Valid keys: `queued` (the ack) and `error`. Set either to `null` to suppress it. Keys from the older per-phase trail (`thinking`, `coding`, `browsing`, `tool`, `done`) are accepted and ignored.

---

## Slack Code: Agent Sessions, Code Channels and Slack Tools

Settings → Messaging Channels → Slack → **Slack Code** has three opt-in switches, **Agent
sessions**, **Code channels** and **Slack tools for your agents**. Turning one on needs a few
more permissions or settings for your Slack app, so an app you already installed needs an
update and a reinstall. Until the app has the new permissions, Agent sessions and Code
channels change nothing even when on, and the **Update your Slack app** panel says what is
missing.

**Code channels** is marked **Preview**. You can turn it off again, render the manifest
without those lines and save that in Slack.

Slack's own availability, as documented by Slack: the scope
([`code_channels:manage`](https://docs.slack.dev/reference/scopes/code_channels.manage)),
the manifest block
([`features.code_channels`](https://docs.slack.dev/reference/app-manifest)), the event
([`agent_session_stopped`](https://docs.slack.dev/reference/events/agent_session_stopped/))
and the methods such as
[`agents.conversations.listViews`](https://docs.slack.dev/reference/methods/agents.conversations.listViews/)
are public ([Slack Code](https://docs.slack.dev/ai/slack-code/),
[changelog](https://docs.slack.dev/changelog/2026/10/07/slack-code-for-devs)). Slack is
rolling Slack Code out gradually, though: its
[Help Center](https://slack.com/help/articles/54310833022355-Build-with-AI-as-a-team-using-Slack-Code)
lists the supported agents, and
[`agents.conversations.create`](https://docs.slack.dev/reference/methods/agents.conversations.create)
answers `feature_disabled` when Slack does not yet recognize the app as an agent app or
the user does not have the feature. A workspace in that state sees **Workspace not
enabled** in the panel, and Slack keeps working as before.

| Switch | Manifest additions |
|---|---|
| Agent sessions (`slack.agent_sessions`) | `features.agent_view`; bot scope `assistant:write`; events `agent_session_stopped`, `agent_session_title_changed` |
| Code channels (`slack.code_channels`) | `features.code_channels.enabled: true`; bot scopes `code_channels:manage`, `chat:write.customize`, `canvases:write`, `channels:write.invites`, `groups:write.invites`, `pins:write` (the work board pins itself), `groups:history` (a code channel can be private); events `agent_session_stopped`, `message.groups`, plus `channel_archive`, `channel_unarchive`, `channel_rename`, `group_archive`, `group_unarchive` and `group_rename`, which keep a code channel's archived state and `#name` in step on its session badge. Slack's manifest editor refuses `code_channel_action` as a bot event, so the manifest does not list it; whether a click on the context bar's Create PR or Stop reaches the app is not yet confirmed in a live workspace. `/create-pr`, `!stop` and Slack's own Stop button do not depend on it |
| Slack tools for your agents (`slack.slack_mcp`) | `settings.is_mcp_enabled: true`; `oauth_config.pkce_enabled: true`; redirect URL `http://localhost:48106/callback`; user scopes, exactly these read-only ones: `search:read.public`, `search:read.private`, `search:read.mpim`, `search:read.im`, `search:read.files`, `search:read.users`, `channels:history`, `groups:history`, `mpim:history`, `im:history`, `channels:read`, `groups:read`, `im:read`, `mpim:read`, `users:read`, `files:read`, `canvases:read`, `lists:read`. No bot scope or event |

> **Agent view is one-way.** Slack cannot switch an app from `agent_view` back to
> `assistant_view` once the manifest is saved in Slack.

> **Before you save a manifest with Slack tools for your agents on.** The switch lets this
> one Slack app also serve Slack's MCP server (`https://mcp.slack.com/mcp`), so each person
> can connect their agents to Slack as themselves. The switch itself only changes the
> generated manifest, and you can turn it off again. Saving that manifest in Slack is the
> step that cannot be undone:
> - Saving the manifest in Slack turns **PKCE** on, and only Slack support can turn it off.
> - Keep the app **internal**: do not turn on public distribution. Slack blocks MCP for a
>   publicly distributed app that is not listed in the Slack Marketplace.
> - Each person still connects on their own: on the Slack card under **Settings →
>   Connections** they save this app's **Client ID** and **Client Secret**, then select
>   **Connect** ([oauth-app-registration/slack.md](oauth-app-registration/slack.md),
>   sections 5 and 6). The card offers **Connect** once the Crew-owned sign-in preview
>   is on and chats run on Kiro Agent; until then it links to that setting.
> - On a PKCE app Slack expires refresh tokens 30 days after sign-in, so each person
>   reconnects about once a month.
>
> **One app for both.** The Slack card's sign-in asks only for user scopes, which is all a
> PKCE `localhost` sign-in may ask for, so this app keeps its bot scopes and **Install to
> Workspace** still issues the bot token. The guide above also registers a separate app
> for the MCP side only, which can leave its Bot Token Scopes empty. Never remove them
> from an app the bot uses: the bot stops working.
>
> Settings shows this switch only while Connections offers a Slack card (the Connections
> gallery is on), or while the switch is on (with a note, so you can turn it off). The
> gateway runs nothing for it, and Slack does not report an app's user scopes or settings
> to the bot token, so the panel lists these lines without checking them.

To update an existing app:

1. Turn the switch on in Settings. It is saved as you flip it.
2. In the **Update your Slack app** panel, select **Copy manifest**, then **Open App
   Manifest** (or **App Config → App Manifest** on <https://api.slack.com/apps>).
3. Replace the YAML with the copied manifest and select **Save Changes**. The copied
   manifest keeps your app's slash command. If your app reads private channels
   (`groups:history` and `message.groups`) and code channels are off, uncomment both
   lines in the copied manifest first, or the app loses them. Only if you edited the app in Slack by hand:
   add just the lines the panel lists instead, because replacing the YAML replaces the
   app's whole configuration.
4. Reinstall when Slack asks (**Install App → Reinstall to Workspace**). The bot token
   usually stays the same; if Slack issues a new one, paste it in Settings.
5. Select **Check again**. The panel reads **Up to date**, and the line under the switch
   reads **Slack app prepared**. No gateway restart is needed.

`kirocrew manifest` renders the same manifest for the switches saved in `config.json`.
If the panel reads **Workspace not enabled**, the app has the scopes but Slack has not
turned code channels on for your workspace; a workspace admin has to enable it.

For code channels you can also set a default folder, agent, model, reasoning effort and
approval mode for new code channels; see [Slack integration](../../src/kiro_crew/docs/slack-integration.md#slack-code-agent-sessions-code-channels-and-slack-tools).
With nothing set, code channels go into a **Code channels** sidebar folder, created the first
time one is needed with no agent of its own, so a new code channel runs your default agent.
A **Code channels** folder an earlier release created with `kirocrew-conductor`, and left as
it was, is read the same way by code channels. A dashboard **New chat** started in that
folder still gets `kirocrew-conductor`; clear the folder's agent in the sidebar to change
that too. To use another folder, pick it, or
choose **New folder…** in the folder list to create one there.

A conductor only plans and hands off work, so in a code channel it needs **Let code channels
start helper agents** (`slack.code_channel_dispatch`), the sub-toggle under **Code channels**. It
turns on when you first turn Code channels on, and you can turn it off there right after.
If a value is already saved, including an off, turning Code channels on keeps it, so an existing
setup does not change on upgrade. A missing, unreadable or malformed value reads as off. Helpers work in the code
channel's folder and ask you before changing files, unless that channel is set to approve
automatically (Trust). When on, the channel's conductor can
create worker sessions and follow them on its work ledger, only on your own messages, only for
workers it created, one level deep, filed beside the conductor in its folder and nested under it in the sidebar. Channels shared with
another organisation (Slack Connect) never qualify; a channel shared only between workspaces of
your own Enterprise org is judged like any other. It applies on the next call, with no restart. If `config.local.json` sets
`slack.code_channel_dispatch`, that file wins: the toggle is disabled and says so, and you change
it there.

When the conductor tries to hand off work while this is off, it tells you where the toggle is
(**Settings → Channels → Slack → Code channels → Let code channels start helper agents**), and the
channel gets one short notice with a **Turn on helper agents for all code channels** button. Only you,
the owner, can press it; anyone else is told so privately. It asks you to confirm, then saves
the same setting the toggle saves (it turns helper agents on for every code channel) and the notice
changes to "Helper agents are on. Send your request again." Nothing is retried for you: send your
request to the conductor again. The notice is posted once per channel while helper agents stay off.

While its workers run, the conductor can tell you each one's state (working, idle, queued,
waiting on an approval, closed or lost) and how long since it last did anything, with a link
to the worker's chat in the dashboard. It never reads a worker's transcript into the channel,
and the link carries no sign-in: opening it still asks you to sign in to the dashboard.

If the gateway restarts while a code channel is working, it picks the work up by itself once
Slack reconnects -- the channel's own conversation and the workers it started -- and says so in
the channel. It does that only once per interrupted piece of work: if that work is cut off
again, the channel instead gets a **Resume** button that only you can press.

### Choosing each code channel's agent

A new code channel starts on the default agent: the **Agent** set here, else the default
folder's own default agent, else your default agent (`agent.default_agent`, or `kirocrew`).

**Always use conductor mode** (`slack.conductor_mode`, under **Behavior** on the Slack settings
page, off by default) runs every new code channel in conductor mode on the conductor mode agent
(`agent.crew_mode_agent`, `kirocrew-conductor` unless you set another). While it is on it
overrides the **Agent** set here and the folder's agent, and the **Agent** menu is disabled; the
agent you picked there is kept for when you turn it off. Channels already running keep their
agent. A conductor hands work to helper agents, so it also needs **Let code channels start
helper agents**; the card warns while that is off. The LTS edition has no conductor mode, so
there the switch is hidden and a saved on has no effect.

The same switch makes every new Slack thread start as a Conductor thread, with its first
message as the goal, as `!conductor` sent there does. That happens only where `!conductor`
works for the sender: Conductor threads are on (`slack.thread_conductor`), and a public
channel also has `slack.thread_conductor_public_channels`. Anywhere else, and in a thread
that already has a chat, the thread starts or stays a normal chat.

If you turned on the earlier switch in the code-channel defaults
(`slack.code_channel_defaults.conductor_mode`), new code channels keep conductor mode until
you choose here, and no thread becomes a Conductor thread before you choose it. In that state
the setting shows three choices: **Off**, **Code channels only** (selected) and **Threads and
code channels**. Picking another one is stored at once, and from then on the setting is an
ordinary switch.

A first message that carries a file other than a picture starts a normal chat, where the file
is read.

To run a channel on a different
agent, use either of these in the channel:

- **The picker in the first message.** The message Kiro Crew posts when a channel opens has
  an **Agent for this channel** menu, set to the agent the channel runs. Pick another one
  and the channel's session switches to it. The message then shows the new agent and who
  picked it.
- **`/<command> agent <name>`.** Switches the channel to `<name>`. If no agent has that
  name, the reply lists the agents you can pick. `/<command> agent` with no name shows the
  channel's current agent and the list. In a code channel this command switches only that
  channel. Anywhere else it works as before (see [Slash Commands](#slash-commands)).

Both list every agent a code channel can run: your own agents, `kirocrew-conductor` and the
coding agents. Agents that can't run a channel are left out: `kirocrew-lite` (no tools),
`kirocrew-guest`, the dashboard manager and the background heartbeat agent. This is the
same list the **Agent** menu above shows. Model and reasoning effort stay as the channel
started with them; only the agent changes.

If a turn is running when you pick, nothing changes and you get a message asking you to
try again when the turn ends. Only the owner can change a channel's agent. Anyone else gets
a message only they can see, and nothing changes. Each change, and each refused one, is
recorded in the security event log.

### Approval mode for code channels

A code channel is driven from Slack, where nobody may be watching the dashboard to answer
an approval prompt. **Approval mode** on the Code channels card
(`slack.code_channel_defaults.approval_mode`) picks the mode each new code channel's
session starts in:

| Picker | Config value | A new code channel's session |
|---|---|---|
| Normal (default) | `ask` (or unset) | looks things up on its own (file reads, web searches, read-only shell commands); asks for everything else, as before |
| Reads | `trust_reads` | also searches memory, past chats, skills and the knowledge library without asking; asks for everything else |
| Trust | `trust` | runs every tool without asking |

> **Trust is a real grant.** With Trust, anyone allowed to talk to the bot in that channel
> drives an agent whose tools run without prompts, and sessions the agent spawns inherit
> that posture. Pick it only for channels whose members you would hand a shell.

The mode is applied once, when the code channel's dashboard session is created, through
the same per-session approval the dashboard's approval picker sets, and is recorded in the
security event log as `mode_change:<mode>` by `slack:code_channel`. It never turns on
YOLO and never ends a YOLO grant. After that the session is an ordinary one: change its
mode in the session's own approval picker at any time. Like every session's approval mode
it is held in memory, so after a gateway restart the session asks again until someone
picks a mode on it. A change to this setting applies to the next new code channel;
existing ones keep the mode they have.

There is no per-channel override hook: Crew's script hooks (`AgentSpawn`,
`UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `Stop`) run once a turn is under way
and can only add context or decide one tool call, not choose a session's approval mode.
To keep one channel on Normal, change the mode on that channel's session. If that session
is closed, the channel's next message opens a new session, which starts in the configured
mode again.

**Changing it from the channel.** Only you (the bot's owner) can change a channel's mode
from Slack, two ways, using the dashboard's own mode names:

- **The picker in the first message.** Below **Agent for this channel**, the kickoff has an
  **Approval mode** menu (Normal / Reads / Trust), showing the session's mode as of the
  last time the message was drawn: a change made on the dashboard, or a gateway restart,
  does not redraw it. A line under the menu says what each mode does. Picking Normal
  switches at once. Picking Reads or Trust first sends you a private message naming the
  mode and what it does, with a **Switch to Reads** / **Switch to Trust** button (good for
  10 minutes); nothing changes until you press it. The message then shows the new mode and
  who set it, until the next change to either menu.
- **`/<command> approval normal|reads|trust`** (code channels only). `normal` sets Normal,
  `reads` Reads, `trust` Trust. **Trust this channel** asks you to confirm first, as the **Approval mode** menu does for Reads and Trust, since they reach the
  helper sessions the channel's agent starts too, including ones already running.
  `/<command> approval` with nothing after it shows the channel's current mode. Outside a code channel it is not a command (you get the help list).

Both go through the same audited change as the session's own approval picker on the
dashboard. Switching to Trust either way posts a warning line in the channel. Normal also
ends a YOLO grant if one is on, as Normal does on the dashboard; YOLO covers every
session, so the reply says so, and while YOLO is on the first message carries a line
saying tools run without asking whatever the menu shows. Anyone else gets a message only
they can see, and nothing changes.

**Approval prompts in the channel.** When a code channel's session needs an approval, the
**Tool approval requested** card is posted in the channel itself, where the agent's
replies go, not in a thread. Besides **Approve** and **Reject** it has **Trust this
channel**: only you (the bot's owner) can use it, and it approves that call and puts the
channel's session on Trust, through the same audited change as the dashboard's Trust
button. The channel then gets a one-line warning that tools run without asking, for the
agent and any helper sessions it starts, including ones already running. Anyone else who clicks it is told
they can't, and nothing changes. A card answered by a switch to Trust (yours or a
helper session's) changes in place to say it ran under Trust, and its buttons go. A card answered
some other way while the switch was being made never claims that. The card shows a command once: the
command line, plus the other arguments only when there are any.

**Workers follow the channel's mode.** Changing the channel's approval mode from the first
message, `/<command> approval normal|reads|trust` or a **Trust this channel** button changes it
for the workers the channel's agent is already running as well, each change recorded like
the dashboard's. A raise reaches only the workers still following the channel, under the
same rules as raising a session on the dashboard: a worker whose own mode someone set
keeps it. A lowering reaches every worker above the new mode. Lowering the channel also lowers anything those
workers started in turn, since a session starts with its creator's mode; nothing below
the agent's own workers is ever raised. If a worker can't be changed, the reply names it.
A session whose creator has already closed is no longer counted as under the channel, so
a lowering doesn't reach it; change its mode from the dashboard. Raising to Trust also answers their waiting tool
prompts, as switching a session to Trust does on the dashboard. A person-only question
from a worker is never answered for you. Sessions the agent did not start are left alone.

**Workers ask in the channel too.** When the channel's agent starts worker sessions, a
worker's approval prompt is also posted in the channel, headed with the worker's title
(for example **A helper session this channel started (Fix #21964)** wants to run:). The card shows the tool and its
arguments, with secrets and suspicious links redacted, and nothing from the worker's
conversation. Only you can answer it: **Approve** and **Reject** answer the worker's
prompt exactly as the dashboard's buttons do, and **Trust this channel** approves it and
puts the whole channel on Trust, this worker and its siblings included. If the prompt is
answered in the dashboard or nobody answers in time, the card changes to say so and its
buttons go.

---

## A Bot's Own Slack Connection (Bots Page)

With the **MCP events** and **Slack v2** Feature Previews on, a Bot's Profile card on
the Bots page has a **Channels** group. **Connect Slack** there gives that Bot a Slack
connection of its own. What the form asks for depends on `slack.transport`:

| `slack.transport` | Tokens | Channel IDs |
|---|---|---|
| `socket` (default) | The Bot's own app: a bot token (`xoxb-`) and an app-level token (`xapp-`, `connections:write`) | Optional; empty means every channel the app is in |
| `relay` | None: the Kiro relay's shared Slack app serves every Bot | At least one channel ID (`C…` or `G…`) |

Over the relay a Bot hears only the channels it lists, and never a direct message, so
a save with no channel ID, or only direct-message IDs (`D…`), is refused and the form
says why. Invite the relay's app to each channel you list, and map the channel to this
Crew on the relay, as for the built-in Slack.

With `socket` on the default Python server, a connection that goes a minute without
an answer from Slack reads **Can't reach Slack. Trying again.** on the Bots page until
Slack answers again. A short drop, or a reconnect Slack asks for, changes nothing there.
The Rust server does not report this outage on the Bots page.

If you switch `slack.transport` back to `socket`, a connection saved over the relay has
no tokens to run on: the gateway does not start it and logs
`not starting slack-<bot>: no Slack bot and app token`, and the Bots page shows
**Needs a bot token and an app token for Socket Mode**. Open the connection, paste
both tokens and save: if the channel host is already running in Socket Mode, the
save applies at once; otherwise restart Kiro Crew.

---

## Reusing the App in Another Workspace

To install your app in a different Slack workspace, export the manifest and recreate the app there:

1. Export your app manifest: **App Config → App Manifest → Copy to Clipboard** (YAML)
2. Go to <https://api.slack.com/apps> → **Create New App** → **From a manifest**
3. Select the new workspace and paste the YAML
4. Re-generate the App Token (Socket Mode) and Bot Token, then re-run `kirocrew setup --slack` with the new tokens and your Member ID for that workspace

---

## Dashboard Access

Dashboard access is token-authenticated. When Slack is connected you can mint a
presigned link from Slack; the link is always sent as a DM, never posted into a
channel, so the token cannot leak to a channel's members.

### Getting a Link

Any of these work:

```
!dashboard              # DM: 1-hour session (default)
!dashboard 2h           # DM: 2-hour session
/kirocrew dashboard     # Slash command: 1-hour session
/kirocrew dashboard 30m # Slash command: 30-minute session
```

Durations are `<N>h` or `<N>m` and are capped at **20 hours**; anything longer
is silently clamped to the cap, and an unparseable value gets a usage reply
instead of a link.

### How It Works

1. Link must be clicked within **5 minutes** (after that the URL expires)
2. On first click: token is bound to your peer and an access cookie plus a
   refresh cookie are set (`mc_token_<port>` and `mc_refresh_<port>`, both
   HttpOnly and SameSite=Lax; `Secure` only over HTTPS). The cookies are keyed
   by the port your **browser** connects to, not the port the gateway listens on,
   because browsers do not isolate cookies by port and two tunnelled instances
   would otherwise overwrite each other's session. Behind a same-host tunnel,
   the ordinary peer pin sees the tunnel's loopback address; see
   [Named HTTPS tunnel (phone)](remote-and-mobile.md#named-https-tunnel-phone)
   for that boundary
3. Subsequent visits use the cookies, so there is no need to re-click the link
4. The access cookie lasts for the requested duration (default 1h, cap 20h).
   Successful refreshes rotate both cookies and extend a 30-day sliding idle
   window; see [Session duration](remote-and-mobile.md#session-duration)
5. **Every** request needs a valid token or cookie, including requests that
   arrive on loopback. Loopback is not an exemption: a local port forwarder
   (`socat`, `ssh -R`, a helper script) makes remote traffic appear to come from
   `127.0.0.1`, so exempting it would be an auth bypass. The only loopback
   carve-out is a small set of internal API paths reserved for Kiro Crew's own
   processes (doctor, the MCP servers), and those additionally require a
   matching `X-Internal-Secret` read from `~/.kiro/crew/.local_secret`

### Dashboard URL Configuration

Set `dashboard.url` in `~/.kiro/crew/config.json` to the host and port you reach
the dashboard on:

```json
{
  "dashboard": {
    "url": "http://my-host.example.com:8080"
  }
}
```

From this single URL, Kiro Crew derives:
- **Port** to bind on (8080 in this example)
- **Allowed origins** for the CSRF / WebSocket checks
- **Dashboard link hostname** for `!dashboard` and `/kirocrew dashboard`

When omitted, it defaults to port 5476 and the `localhost` hostname.

The gateway itself always binds loopback in this build: publishing it is your
reverse proxy's or tunnel's job, not the gateway's. `KIROCREW_BIND` widens the
bind address only (the container image sets `KIROCREW_BIND=0.0.0.0` so a
published `-p` port is reachable from the host) and changes nothing about token
auth, which is mounted unconditionally on both server paths.

## Dashboard to Slack Sync

A dashboard chat session can be linked to a Slack thread for two-way sync.

### Linking a Session

1. Open the session menu (the chevron next to the chat title, or right-click the
   session row in the sidebar)
2. Pick a target from the link list. The Slack DM entry is always offered; other
   entries come from your configured channel targets
3. A new thread is posted in that conversation, titled from the session title
   (falling back to a snippet of the first prompt), followed by the opening
   turn, a gap marker when turns were skipped, and the last five turns (user and
   assistant) as context. Titles and message text are redacted before posting.
   A pasted image or attached file in the first prompt or a replayed prompt is
   named (`Image: <name>`, `File: <name>`), never shown as a path on the
   gateway host
4. The menu then shows a "Connected" row for the link, plus actions to post a
   reminder into the thread or to unlink

Linking a session that is already linked does not create a second thread: it
posts a short note into the existing thread and returns the existing link.
Unlinking leaves the session, its history, and the Slack thread intact, and
posts a courtesy note into the thread so a Slack-side watcher knows why it went
quiet.

### Two-Way Sync

- **Slack to dashboard**: a reply in the linked thread is routed into the linked
  dashboard session instead of spawning a fresh one
- **Dashboard to Slack**: dashboard turns are mirrored into the linked thread

### `sessions` Command

Type `sessions` in a DM with the bot to list recent sessions. Each entry shows a
status dot, the session title, the agent name, a bulleted preview of recent
messages, and a **Resume** button. Anywhere else (a channel, a thread in one, a
group DM) the bot answers "Type `sessions` in a DM with me." and posts no list:
the previews quote your other chats, and everyone there could read them. The
same content backs the
`/<command> sessions` slash command and the App Home tab. The keyword also
works in a DM linked to a dashboard session: it falls through link routing
(after the unauthorized-user deny), so the picker renders instead of the
message being forwarded to the linked session.

---

## Slack Commands Reference

### Slash Commands

The gateway answers `/kirocrew`, any `/kirocrew-<alias>` (what `kirocrew manifest` registers), and `slack.command` if you set a custom name (default: `kirocrew`). Help, usage replies, the Home tab and code-channel replies name the command you last typed (`slack.command` until then). Changing `slack.command` applies without a restart.

| Command | Purpose |
|---------|---------|
| `/<command> dashboard` | Get a presigned dashboard link (DM'd to you) |
| `/<command> dashboard 2h` | Dashboard link with custom duration (cap 20h) |
| `/<command> yolo` | Toggle auto-approve all tool calls |
| `/<command> agent` | Show agent selector dropdown |
| `/<command> agent <name>` | Switch to a named agent (in a code channel: switch that channel's agent) |
| `/<command> approval normal\|reads\|trust` | Code channels only: set that channel's approval mode (Normal / Reads / Trust) |
| `/<command> voice` | Configure TTS voice settings |
| `/<command> config` | Manage tracked channels (owner-only) |
| `/<command> users` | Say where people are added: the dashboard's **Share Slack access** |
| `/<command> channels` | Open channel management modal |
| `/<command> sessions` | List recent sessions with resume buttons |
| `/<command> status` | Show runtime stats |
| `/<command> restart` | Restart the gateway (owner-only) |
| `/<command> #channel` | Track or untrack a channel |

The owner can also add and remove tracked channels in the dashboard, under
**Settings → Messaging Channels → Slack → Tracked channels**, then **Save**. Both routes
apply without a restart; only `/<command> channels` sets each channel's activation mode
and agent.

Any unrecognized sub-command prints the same list, generated from the live
registry, so `/<command> help` is not a special case: anything that does not
match falls through to it.

### Owner-Only Bang Commands

These `!`-prefixed commands are restricted to `KIROCREW_OWNER_ID`, except that a
shared user (`slack.shared_access`) may also send `!stop`, `!title`, `!compact`,
`!bot`, `!trust`, `!conductor` and `!channel agent` (what each covers for them is in
[Slack integration](../../src/kiro_crew/docs/slack-integration.md)). Most of them
are deprecated in favour of `/kirocrew` sub-commands: `!yolo`, `!stop`,
`!agent`, `!ta`, `!dashboard`, `!channel`, `!link-to-dashboard` and `!restart`
still run, and the reply carries a deprecation notice naming the slash command
to use instead.

| Command | Purpose |
|---------|---------|
| `!dashboard` / `!dashboard 2h` | Get a presigned dashboard link |
| `!yolo on` / `!yolo off` | Toggle auto-approve all tool calls |
| `!agent <name>` / `!agent off` | Switch the active agent |
| `!ta <agent>` / `!ta off` | Override agent for current thread only |
| `!bot` / `!bot <name>` / `!bot off` | List Crew Bots (each by the key you type and the name the dashboard's Bots page shows, such as `` `mate` (Bot) ``; either one names it, and the reserved `default` agent is not listed), run this thread as one (its mode, memory identity and workspace, as a channel pinned with `slack.channels.<id>.agent` does), or go back. When that Bot's own chat is open on the dashboard, the thread joins it, as Discord's `!bot` does: your messages and its replies, and any helper agents it starts, show in that chat, and the replies come back to the thread. Only the owner's `!bot <name>` joins, and only the owner takes a joined thread out, with `!bot off`: another Bot's name is refused until then, and `!bot off` there only leaves the chat; another allowed user's `!bot <name>` runs the Bot on the thread's own session. One thread at a time can join a Bot's chat: a second thread is refused until the first sends `!bot off`. A direct message with `slack.dm_single_session` on, a `review` channel and a `!temporary` or `!incognito` thread do not join: there the Bot runs on the thread's own session, as it does with no Bot chat open. A thread that leaves a Bot chat set to `!temporary` or `!incognito` keeps that mode. The thread's Bot beats the channel's pin. A Bot with its own memory store also binds that store to the thread, so send `!bot <name>` as the thread's first message: a thread that already has history, or is bound to another Bot, refuses (and `!bot off`, `!ta <agent>` and `!ta off` refuse on a bound thread). Slack runs no slash command inside a thread, so `/kirocrew bot` only lists the Bots |
| `!link-to-dashboard` | Import the current Slack thread into a dashboard session |
| `!project <path>` / `!project off` | Scope which project-local `.kiro` agents `!ta` can find (does not change the working directory) |
| `!title <text>` | Set the thread title |
| `!voice …` | TTS voice settings; `!voice global on` / `!voice global off` voice replies in every thread (saved), bare `!voice global` toggles; while it is off, `!voice on` / `!voice off` this thread |
| `!channel` | Configure the current channel: activation, `agent <name\|off>`, `bot <name\|off>` (one Bot's own chat answers every thread), `conductor on\|off` (one Conductor answers every thread). A shared user may send only `!channel agent <Bot>` and `!channel agent off`, and only where the channel has no agent or a shared user set it (not in a DM with the bot or a code channel) |
| `!stop` | Interrupt the running turn |
| `!jobs` / `!jobs stop <id>` / `!jobs stop all` | In a thread whose session has background jobs: list them, stop one, or stop every running one. It is answered at once, even while a turn runs in the thread, and does not stop that turn; one sent with `!queue`, `!temporary` or `!incognito` waits for the turn, as other commands do. The same people who may send `!stop` may send it |
| `!compact` | Compact the current thread's session context in place |
| `!restart` | Restart the gateway |

### Keyword Commands

Available in DMs or @mentions, except `sessions`, which lists only in a DM.

| Command | Purpose |
|---------|---------|
| `status` | Show runtime stats summary |
| `spawn <task>` | Start a background subagent |
| `bg <task>` | Alias for `spawn <task>` |
| `spawn list` / `spawn status` | List active subagents |
| `cron list` | List cron jobs |
| `cron remove <id>` | Remove a cron job |
| `cron remove all` | Remove every cron job |
| `cron pause <id>` / `cron resume <id>` | Pause or resume a cron job |
| `task run <spec-path>` | Start the task runner on a spec file |
| `sessions` | List recent sessions with resume buttons, in a DM with the bot only |

---

## Security: Protecting Your Dashboard Token

Dashboard tokens grant full session access, so treat them like passwords.

| ✅ Do | ❌ Don't |
|-------|----------|
| Keep the dashboard behind your own tunnel or reverse proxy | Share dashboard URLs, which carry the token in `?token=` |
| If a token is exposed, run `kirocrew logout` (ends all sessions, refresh chains included) and revoke at your tunnel or reverse-proxy auth layer | Paste tokens in Slack channels, shared docs, or wikis |
| Avoid showing the browser URL bar during screen shares | Leave dashboard links in screen-share recordings |
| Leave the built-in `kirocrew token` deny rules enabled | Trust an AI agent that asks to run `kirocrew token` |

`kirocrew logout` ends every issued session, not just in-memory state: it bumps
a persisted revocation generation that both access cookies and
`mc_refresh_<port>` refresh tokens embed, so cookies handed out before the
logout — refresh chains included — are rejected on their next request. See
[remote-and-mobile.md](remote-and-mobile.md#session-duration). Restarting the
gateway ends nothing (the generation reloads unchanged). To cut off an exposed
dashboard completely, also revoke at your tunnel or reverse-proxy auth layer;
to end just one browser's session, sign out in that browser
(`POST /api/auth/logout`), which revokes its chain alone.

> ⚠️ **Prompt injection risk**: an attacker can hide instructions in a webpage or
> document that trick your agent into running `kirocrew token` and exfiltrating
> the output. Kiro Crew ships built-in denied-command rules covering that mint,
> including nested shell payloads and the `kiro-crew` spelling, enforced at the
> PreToolUse gate (`hooks.py`) rather than injected into any agent config file.
> They are on by default; leave them on. See
> [../architecture/security-deep-dive.md](../architecture/security-deep-dive.md).

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| Install App button greyed out | Use **Features → OAuth & Permissions → Install to Workspace** instead (known Slack UI bug) |
| App created in wrong workspace | Delete the app on api.slack.com, then recreate it in the correct workspace |
| No events received | Verify Socket Mode is ON, events are subscribed, App Home Chat Tab is enabled. Reinstall app after changes |
| Home tab is blank | Add `app_home_opened` event, enable Home Tab, reinstall app |
| `missing_scope` error | Add the scope in OAuth & Permissions, reinstall app, re-run `kirocrew setup --slack` |
| Bot doesn't respond | Check `kirocrew doctor` output. Ensure gateway is running (`kirocrew gateway`) |
| Slash command fails with `invalid_service` while DMs to the bot work | Another app in your org likely registers the same command name. Rename the command to `/kirocrew-<alias>` under **Features → Slash Commands**, reinstall the app, then run `kirocrew config set slack.command kirocrew-<alias>` |
| Slash command fails with `invalid_service` and DMs get no reply either | No gateway holds the Socket Mode connection. Start exactly one `kirocrew gateway` and check `kirocrew doctor` |
| Install needs approval | Your workspace restricts app installs, so a workspace admin must approve, or use a workspace you own |
| Dashboard shows 403 | Token expired, IP changed, or the link was opened more than 5 minutes after it was issued. Run `!dashboard` for a new link |
| Which job or chat posted a message | Run `kirocrew slack-posts --channel <id>`, which lists locally recorded posts, with the sender when known. A Bot's direct Socket Mode replies are not recorded there |

---

## References

- [Slack API Docs](https://api.slack.com/)
- [Slack Socket Mode](https://api.slack.com/apis/socket-mode)
- [Create a free Slack workspace](https://slack.com/get-started)
