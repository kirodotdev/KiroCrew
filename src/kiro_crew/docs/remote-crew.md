# Remote Crew

A **Remote Crew** is another machine running its own Kiro Crew gateway — a
dev box, an EC2 instance, the server in your closet — that this dashboard can
reach. One dashboard becomes the hub: you switch between your own machine and
each remote one from a strip in the top header, start a session that runs over
there, and search every connected machine's history from one box.

A gateway binds its dashboard to loopback only, so nothing here opens a port on
the remote. The hub tunnels to the remote's loopback port over SSH or AWS Systems
Manager, mints a short-lived dashboard token on the remote, and embeds that
dashboard in the pane. The remote keeps running whether or not you are looking
at it; the hub only adds a way in.

The word *crew* means four different things in this product, and three of them
turn up on this page. [The four things called "crew"](#the-four-things-called-crew)
sorts them out.

## Turning it on

Remote Crew is on by default. It opens no tunnel until you add a crew and
connect it. The setting is read only at gateway startup, so turning it off
(`false`) or back on takes a restart:

```bash
kirocrew config set instances.enabled true
kirocrew restart
```

When the desktop app runs the gateway, `kirocrew restart` declines, because the
app starts the gateway again when it goes away. Restart it from the app
instead: **Settings → About → Restart gateway**.

**Settings → Remote Crew** has the same toggle (the **Use Remote Crew** switch at
the top of its Settings section) and then tells you a restart is still pending.
With the flag off, that page shows an off card, the switch stays in its Settings
section, off, and the instances API answers `403`. If the page says the feature is enabled but not
active, the flag was set after the gateway started — restart.

## SSH or SSM: which transport

Each instance records a **connection method**. Both of the two you would pick by
hand end at the same place — the remote's loopback gateway — but they get there
differently.

| | **SSH** (default) | **AWS SSM** |
|---|---|---|
| Inbound port on the remote | needs SSH reachable, directly or through a bastion | none |
| What authorizes you | an SSH key your agent holds | IAM — `ssm:StartSession` on that instance, plus `ssm:SendCommand` and `ssm:GetCommandInvocation`, which the token mint runs over. Granting only the first brings the tunnel up and then fails the mint |
| Needed on the hub | `ssh` | AWS CLI plus `session-manager-plugin`, and a working sandbox (on Ubuntu 23.10+ the AppArmor profile from `kirocrew service install`) |
| Needed on the remote | `sshd` | the SSM agent and an instance role for SSM |
| Revoking access | rotate or remove the key | edit the IAM policy |

On a Windows gateway the add form starts on **AWS SSM**, because the SSH tunnel is
not supported there. A form filled in from an add link stays on SSH.

Choose **SSH** for a machine you already `ssh` into — a dev host, a home server,
anything with an `~/.ssh/config` entry. It is the shorter path: if
`ssh <host>` works without a password prompt, so does this.

Choose **SSM** for anything in AWS you would rather not expose port 22 on, or
where you want reachability to be a policy decision rather than a key someone
holds. The [EC2 guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/remote-crew-on-ec2.md) walks both
ends of it, and
[SSM vs SSH](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/cloud-instance-ssm-vs-ssh.md) covers why a
cloud-launched machine is registered with SSM.

A third method, **Fargate**, is set for you when a crew container is launched as
an ECS task. It forwards to the task's chat API rather than a dashboard, so its
card shows a URL to copy and opens no pane.

Two prerequisites hold for the two methods you pick yourself: you can reach the
remote non-interactively (no password prompt), and the remote already has Kiro
Crew installed with its gateway running. Neither applies to Fargate — the
launcher registers that record for you, and the task runs no gateway to reach.

## Adding an instance

**Settings → Remote Crew** is the control plane. It does not embed anything
— that is the switcher's job.

1. Open the panel and add an instance.
2. Fill in the fields:

   | Field | What to put in it |
   |---|---|
   | Name | Any label. It is what the switcher, the pane and every badge call this machine. |
   | SSH host / alias | Exactly what you would type after `ssh` — a hostname, an FQDN, `user@host`, or an `~/.ssh/config` alias. Per-host details like `User`, `IdentityFile`, `Port`, `ProxyJump` stay in your SSH config. |
   | Remote port | The port the remote gateway listens on, `5476` by default. Several instances may share it; the hub allocates each one its own local port. |
   | Token TTL | How long a minted dashboard token lives, `20h` by default. |
   | Remote kirocrew path | Only when `kirocrew` lives somewhere unusual on the remote. |

   An SSM instance takes its target id (`i-…` or `mi-…`) and, optionally, an AWS
   profile name, a region, and the remote POSIX user commands should run as
   (`ec2-user` by default — an Ubuntu image usually needs `ubuntu` here).
   Only the profile **name** is stored; credentials come from the AWS CLI's own
   chain.

   For an instance that an Auto Scaling group replaces from time to time, the
   target can say where to find the current id instead: `asg:<group name>` (the
   group's one `InService` instance) or `param:<parameter name>` (an SSM
   parameter whose value is the id). The hub looks it up with the crew's own
   profile and region each time it builds the tunnel, and never saves the
   answer, so the next reconnect reaches the replacement on its own. The lookup
   needs `autoscaling:DescribeAutoScalingGroups` or `ssm:GetParameter`. While the
   group has no `InService` instance, or more than one (for a moment during a
   rolling replacement), the crew does not connect: **Connect** says why, and a
   crew whose tunnel dropped keeps retrying on its own for up to an hour.
3. Click **Connect**. The hub opens the tunnel and mints the token.

A crew that was connected when the hub gateway stopped is connected again when it
starts. If that first try fails, for example because the SSH agent or a
short-lived SSH certificate is not ready yet, the hub tries again, up to
`instances.max_recovery_attempts` tries in all with at most
`instances.recover_backoff_max_secs` between them (about 90 seconds of waiting
with the defaults), and then stops. A crew that you disconnect, disable, stop or
remove in that time stays closed. A crew that still fails keeps its last error,
and **Retry** connects it again.

The registry file (`~/.kiro/crew/instances.json`) holds connection coordinates
only. No key, password or token is ever written there.

**From a link (desktop app).** A page that lists your machines can offer a
`kirocrew://remote-crew/add?host=<ssh host>&user=<user>&port=<n>&name=<label>`
link. Opening it brings the desktop app forward on this panel with the add form
filled in and a line saying so. Only `host` is required; `user` becomes
`user@host`, and `port` is the remote gateway's port (the Remote port field),
not the port ssh dials. Nothing is saved and nothing connects until you press
**Add remote crew**, so first check that the SSH host is a machine you use:
after that click the crew is like one you typed in, and with **Auto-connect crews** on (the default) it
connects when it is added if it falls inside the `instances.warm_set_cap` Crews kept warm (the ones
you opened most recently, then the rest in the order you added them, 5 by default); otherwise it
connects when you open it. A link with any other key, a host the SSH host
field would refuse, or a malformed port or label opens nothing.

**Editing and removing** live in each row's overflow menu. Changing anything the
tunnel is built from — the host, the port, the transport — drops the live tunnel
first, so the row comes back offering **Connect** rather than quietly forwarding
the old port under a new label. Renaming or changing the TTL leaves a working
pane alone. If you started typing an edit and navigated away, the draft is still
there when you come back, and Kiro Crew refuses to open a second row's editor
while it is unsaved rather than throwing your typing away.

## The switcher strip

The top header carries the switcher. **Local** returns to your own dashboard;
every other entry is one of your machines, each naming its tunnel state in words
beside its status dot. In the desktop app, Cmd/Ctrl plus a digit jumps between
panes in switcher order.

Entries live in a dropdown because the number of machines is unbounded. Any entry
— **Local** included — can be **pinned** from the pin icon on its own row, which
lifts it out of the menu into an always-visible chip beside the trigger. Nothing
is pinned until you pin it, so a one-machine install sees no chip row at all. The
dropdown keeps an aggregate unread badge for every machine not on screen.

The hub keeps the most recently used panes **warm** — tunnel up, dashboard
loaded — and reconnects the rest on demand. A pane that dropped out of the warm
set still has its tunnel; selecting it re-warms it, which looks like a
reconnect because the token is re-minted and the remote dashboard boots again.

Each row also carries badges read off its record: **SSM** or **SSH** for the
transport, and **EC2** when the instance was provisioned by the cloud launcher.

An app that frames its own pages on an app web origin (an app that frames a
third-party editor, for example) works inside a pane too. The remote gateway
serves the app's origin on the pane's forward port once the pane has signed in,
so the app page loads from the remote machine, not from yours. Panes over SSM
are the exception: app web origins are never served there.

## Turning one crew off

Each crew in **Settings → Remote Crew** has a switch beside its status that reads
**Connections: On** or **Connections: Off**. Off closes that crew's tunnel and
keeps it closed: no click, auto-connect or gateway restart opens it again. Its
sidebar group reads **Off** with an **Enable** button, and an open pane for it
shows offline. A crew reached through it stays closed too, and connecting one
names the crew that is off. Turning it back on reconnects it. The crew's
settings are kept the whole time. Only the owner can flip the switch.

## Crews reached through another crew

A remote pane is a full dashboard, so it can list remote crews of its own. When
you connect one of those inside the pane, your dashboard adopts it as a
top-level entry in your own switcher. You do not add it twice. The connection
rides the crew that reaches it; your dashboard never dials that machine itself.

A chain is at most two hops deep (you → B → C), and one crew can carry at most
eight crews behind it. In Settings → Remote Crew such a row shows its host as
**`<host>` (reported)**: it is the address that crew reports, not one you can
reach. When a crew in the middle of a chain is down, the entries behind it read
**unreachable — `<name>` is down**, naming the hop to fix.

Removing a crew also removes every crew reached through it.

## A session that runs on another machine

**New chat on crew** creates a session ON a connected machine and opens it here in
a crew window. It is a feature preview: turn on **Settings → Developer → Feature
Previews → Chat on a crew**, then pick it from the new-chat menu and choose one of
your connected machines. Only connected ones are offered, and creating one fails
outright when the machine runs a Kiro Crew version too far from yours.

The window shows the remote's own transcript, running state and pending approval.
Send, stop, approve, continue, regenerate and rewind call the remote's own routes,
so its prompts, tools and model all run over there, against its agents and
workspace. Nothing is stored on this machine, and every reply is redacted before
it renders. When a security rule blocks a command there and the crew offers to
override it, the window offers only Reject; to run the command anyway, allow it on
that machine's own dashboard.

Two things follow from the split:

- **The remote's roster wins.** The session uses the remote machine's agents,
  models and workspaces, not this machine's. Your local default agent is not sent
  over; a name from your roster would mean nothing, or something else, over
  there. Your default memory mode is sent, so a new session does not quietly run
  in a different one.
- **The remote owns the turn.** A turn already in flight keeps running on the
  remote if you close the window or your browser goes away.

A chat an older version ran on a crew through the retired turn relay stays in your
list as a **read-only archive**. You can read it, but every action that would run
it answers `relay_archive_read_only`; open the crew's own session to keep going.

## Sharing this computer with a crew

The reverse direction is a feature preview too: a chat on a crew can run its
files and commands on **your** computer while the agent, its memory and its
approvals stay on the crew.

On the crew, start the gateway with `KIROCREW_DEV_MODE=1` (Session Environments
needs it) and turn on **Settings → Developer → Feature Previews → Connected
computers**. Without `KIROCREW_DEV_MODE` a computer can be shared but never used.

On this computer there are two ways in, both through the desktop app:

- **With Kiro Crew running here:** turn on the same **Connected computers**
  preview, then **Settings → Remote Crew → Share this computer** lists each crew
  you reach over SSH.
- **With the app only pointed at a crew:** turn the preview on for this
  computer (`kirocrew config set dashboard.feature_previews.connected_computers
  true`), reopen the app, then use **Connection → Share This Computer…** in the
  app menu. Turning it on shares nothing yet.

The desktop app reads the switch when it opens, so after turning it on in either
way, reopen the app before sharing.

Either way the app's own dialog asks you to confirm the crew, pick one folder,
and say yes or no to each local tool. A tool you turn off in this computer's MCP
settings stays off for the crew, even after you shared it. Cancel shares nothing.
A browser tab or the command line cannot share. **Stop sharing** (or
**Connection → Sharing Status…**) ends one crew's access at once, and **Turn off
all sharing** (or `kirocrew connected-computer off`) ends every one, even offline.
None of these deletes files. One crew is shared once: sharing it again through
another connection replaces the earlier share.

Sharing works on Linux only for now: commands run fenced into the shared folder
with `bwrap` (bubblewrap). macOS and Windows are not supported yet and say so. A
computer whose fence fails its check at connect is shown as unavailable and runs
nothing.

On the crew, the computer shows under **Settings → Session Environments** and in
a chat's environment menu. A chat that picked it stays on it: when the computer
is offline the chat says so and waits, and it never moves to another machine.
**Remove** there keeps the computer and its files; the computer cannot connect to
that crew again.

## Another machine's sessions in your list

The opposite direction: sessions a connected machine **owns** are listed in
this dashboard's Sessions list. The same switch holds both: **Settings →
Developer → Feature Previews → Chat on a crew**. With it off, nothing is fetched
at all.

With it on, the list is grouped per machine: **Local** first, then one
collapsible group per crew, its header badged **online**, **reconnecting**,
**error** or **offline** from the tunnel's state. A crew's group holds the
sessions it owns and any read-only relay archive that ran on it. Inside the group
the crew's own folders nest its rows, with unfiled rows last — a read-only
mirror of the crew's folder tree, edited on the crew, each space keeping its own
collapse state. A crew that
disconnects keeps its last listed rows, dimmed and without live status, until
you reload; nothing asks it again while it is down. Collapsing a group never
changes which session is open. With no crew to group, the list has no group
headers and looks as it always did. The board view groups nothing: it leaves
peer rows out and says how many it left out.

Clicking a crew's session opens it in a crew window, the same window **New
chat on crew** opens: the remote machine's own transcript, running state and any
pending approval, driven over the connection. Nothing is copied to this machine.

A peer row deliberately does less than a local one, because the other machine —
not this one — owns the session:

| Not on a peer row | Why |
|---|---|
| Rename, close, pin | They change the session, which lives on the other machine. |
| Folders and drag | Filing is local bookkeeping about local rows. |
| The `⋯` group actions | Same reason: they act on sessions this machine owns. |
| The board view | It stays local, and reports how many rows it filtered out. |

Only **live** sessions appear here. The other machine's closed ones are reachable
through search.

The same switch adds a connected machine's **Channels rooms** to the Channels
page: one section per crew, under its name, below your own rooms. Open one to
read it and post in it; it refreshes every few seconds while open. Everything
else a room offers (closing it, adding or changing members, answering an
approval, WhatsApp and Weixin setup) stays on that machine's own tab.

## Searching every machine's history

With at least one machine connected, both search surfaces — the ⌘K palette's
Sessions tab and the sidebar's Older Sessions search — answer from your own
gateway *and* every connected one. With none connected they stay local, so a
single-machine install pays nothing for the feature.

Results interleave by rank: position one is your best local hit, position two is
the best hit from the next machine, and so on. Scores are never compared across
machines, so no machine's results can crowd out another's. A machine that does
not answer in time is reported as not searched rather than silently dropped.

A remote result is badged with its machine's name, and:

- **Clicking it switches to that machine's pane**, reconnecting first if needed.
  The transcript lives over there, so this is how you get to it.
- **Delete is hidden.** It would target a local session file, which is not this
  one.
- **⌘Enter** (open in the local split grid) does nothing on a remote row.

If the federated search fails for any reason — including the feature being off —
search falls back to your local sessions, which is always the floor.

## Opening a remote Crew through the Kiro relay

Everything above reaches a machine over a tunnel you set up. There is a second
way in that needs no tunnel and no SSH key: the dashboard asks the control plane
which remote Crews your Kiro sign-in may open, and opens one through the Kiro
relay. This is the viewer side only. A Crew you open this way still needs Kiro
Relay turned on where it runs.

It needs no setting: sign in to Kiro and the list appears. The desktop app opens
a Crew as a tab in its main window. A browser on the same machine as this Crew
opens it in a new browser tab, which this Crew relays for you (see "In a browser"
below). An LTS build keeps it off.

Where a Crew opens as a tab in this window, its row in **Remote Crews** has a pin
icon, as an SSH Crew's row does. A pinned Crew keeps its chip in the header
whether or not its tab is open, and choosing the chip opens it or brings it to
the front.

The list is fetched with your Kiro sign-in, read from the gateway's own sign-in
store, from the built-in Kiro control plane for your sign-in's region. While you
are signed out, or your organization has remote access off, or your account has
no relay access, the list is hidden, with no notice, and is read again every 15
minutes (or later, when the control plane asks for longer). Signing in reads it
at once. A failed read keeps the list you already have. An IAM Identity Center
account that has no Kiro profile can't sign in today: the sign-in stops at the
profile step and nothing is saved, so the list stays hidden.

A Crew is listed, and gets its access token, only at exactly the address the
control plane gives for it, and only when that is `https://<endpoint ID>.<host>`
with no port: the Crew's own ID first, then any host name, so a new relay Region
needs no update. Any other address is left out.

### Dev settings

For testing against another control plane or relay only.
`tunnel.relay_viewer_enabled` is the switch: while it is `true`, the viewer reads
`tunnel.relay_viewer_cps_url`, `tunnel.relay_viewer_credential` and, together
with the URL, `tunnel.relay_viewer_relay_domain`. While it is off (the default)
it ignores all three, and sign-in never sends your sign-in to the dev URL, so a
value left behind changes nothing.

```bash
kirocrew config set tunnel.relay_viewer_enabled true
kirocrew config set tunnel.relay_viewer_cps_url https://<control plane host>
kirocrew config set tunnel.relay_viewer_relay_domain <relay domain>
```

With the relay domain set, a Crew is listed only at exactly
`https://<endpoint ID>.<relay domain>`. When that leaves out Crews the control
plane listed, the top bar's Crew switcher and Settings → Remote Crew say the setting hid
them, so a domain one character off does not read as "no Shared Crews". A test setup that uses
`tunnel.relay_viewer_credential` must also set the URL.

`kirocrew config set` saves through the gateway's own writer, and the gateway reads
these settings on every request, so the change takes effect at the next request with
no restart. The settings page can't change them: the dashboard's config route
refuses `tunnel.relay_viewer_enabled` as not editable.

A hand edit of `config.json` works differently. On a Linux host where the agent
sandbox seals that file, the gateway keeps serving its own last-saved copy and holds
the edit as a pending change, even across a restart, until you apply it in
**Settings → Security**. Until then it has no effect.

A set control plane URL must be `https://` (`http://` only for a loopback
port-forward). A URL that breaks that rule is ignored with a warning, and the
viewer answers that it is not set up.

### The Remote Crews group

Once a list is loaded, the Crew switcher in the top header gains a **Remote Crews**
group. It lists the Crews the control plane lists for you, each with its name,
**Shared** or **Private**, and its status. Your own Crew on this machine is not a
remote one, so it is left out here; it shows in the list on your other machines. It is one list with the SSH, SSM and
Fargate Crews this dashboard reaches itself: those sit above the relay rows under
the same heading, each reading **Private** with its source and its host. A Crew is **online**, and choosing its
row opens it, only while the relay reports its tunnel connected. A Crew whose host
still renews its lease but whose tunnel is down shows **reconnecting**, any other
shows **offline**, and either may also show when it was last seen. A row that
isn't open and isn't online is dimmed, and choosing it does nothing. The Crew in
front carries a check mark. Another Crew open in this window reads **Connected**
while it is online, and nothing but its status once it goes offline; either way
choosing it brings its tab forward. The rest read **Not connected**, and choosing
one connects it, which can take a few seconds: the window shows the Crew's name and
**Connecting…** until its page has loaded. No row has a close of its own: past the
few Crews kept loaded, the one used least recently closes by itself. While a Crew
is in front, the window around it (the top bar and anything docked) takes its dark
or light mode. With an SSH Crew in front,
that Crew's own switcher lists the same group. Rows are sorted by name, so a Crew stays in place from one read
to the next whatever order the control plane answers in. The list
is read again each time you open the switcher (unless it was read in the last
few seconds), about once a minute while it lists a Crew, and every 15 seconds
while a listed Crew isn't online for a few minutes after you open the switcher
or open a Crew; it never carries an access token. An empty list, or a read that
fails, is read again after a minute, then after twice as long each time, up to
every 15 minutes, until a read lists a Crew, you sign in or out, or you open the
switcher. Coming back to the window does not read it by itself. The control plane can
itself take a minute or two after a host connects to report its tunnel
connected, so a Crew can read offline for that long whatever the dashboard
does. The group appears once your relay list has at least one Crew, or when
the gateway names the account the list was read for.

With such an account and an empty list, the group still shows, with the empty
text, unless Remote Crew is turned off (`instances.enabled` false): then an empty
list shows no group, and no switcher when nothing else needs one.

**Settings → Remote Crew** shows the same list in a **Shared with me** card, read
from the same request, so the two can't disagree. Under its note the card shows
one muted line, **Signed in with** and the account kind, such as Builder ID. For
IAM Identity Center it adds the portal host, so a sign-in to the wrong portal is
visible. The line wraps rather than cutting the host off. It shows only when the
sign-in is the same before and after the list read, so it never names an account
that changed during the read. The switcher does not show this line, since its
group lists remote Crews that are not all reached through that sign-in. Unlike the switcher group, it
says so when it has no Crew to list. Your own machines that host on your sign-in
(**Private**) are not shared with you, so they are rows of the page's **My
Crews** section, beside the machines you added there, and in its count. When
the page has no **My Crews** section (Remote Crew management is off), they sit in
a **My Crews** card of their own above **Shared with me**, shown only when there
is one. The **Shared with me** card lists the other Crews. Choosing an online
row opens the Crew as the switcher does. A **Set up a new Shared Crew** card
under it links to the AWS Management Console, where an admin creates Shared
Crews. These cards, and your own relay Crews, are hidden while no list is loaded.

When a list read finds a **Shared** Crew you haven't been told about, the bell says
"You've been added to <name>", with **Open**, and the switcher's caret and that
Crew's row show a dot until you open the Crew or open the switcher. Two or more
new Crews in one read, which is what a first sign-in with several already granted
looks like, get one note with the count instead. Each Crew is announced once: the
Crews already announced are kept on this computer's gateway, in
`relay-viewer-crews.json` under the data home, so a new window doesn't announce
them again. A failed read, or the feature turned off, never announces anything,
and a Crew that leaves the list isn't announced as lost. Mute the **Remote Crews**
channel in Settings › Notifications to stop the notes. You only learn of a Crew
here once Kiro Crew is installed and you've signed in; telling someone sooner is
for whoever grants the access.

### What opening a Crew does

Choosing an online row sends only the Crew's endpoint ID to the desktop app's
main process. Main asks this machine's gateway for a short-lived access token,
presenting the gateway's local secret, so a web page can't make that call. The
gateway lists your Crews again, refuses one that is no longer in your list, and
only then asks the control plane for the token. If any step refuses, nothing
opens, what you had in front stays there, the switcher stays open, and the row
shows the reason in plain words.

The Crew then opens as a tab in the main window, under its top bar, with its own
session that is kept in memory and cleared when the tab closes. A desktop app too
old for tabs opens it in a window of its own instead. Opening a Crew from another
dashboard window (Connection > New Window) brings the main window forward and
opens it there.

- Main adds the access token, in the `Kiro-Relay-Authorization` header, to every
  request for that Crew's own address, WebSocket connections included, and to
  nothing else. A copy of the header set by the page is dropped.
- The page gets no preload script, so its JavaScript can't read the token.
- Permission prompts (camera, notifications and the like) are refused.
- A link to another site opens in your browser. A window the Crew opens on its own
  address, such as **Pop out to window**, opens as a desktop window with the same
  session and the same rules as its tab: the token is added the same way, and the
  page gets no preload script. When the Crew's tab closes, or the Crew is
  unloaded, its pop-out windows close too.
- One tab per Crew. Opening a Crew from its row when it is already open brings
  its tab forward.
- The five Crews you opened most recently, SSH and relay together, stay loaded
  (`instances.warm_set_cap`), and the next app start loads them again in the
  background, with **Auto-connect crews** on. A relay Crew you never opened is
  never loaded for you. Opening one more unloads the one you used least recently.
  A relay Crew's page closes and its stored data, unsent text included, is
  cleared; it stays in the Remote Crews list, and choosing it there opens it
  again. An SSH crew keeps its tunnel and reloads when you open it.
- If you choose something else while a Crew is still opening, what you chose stays
  in front; the Crew that finished opening waits as a tab.
- Reload and Force Reload in the app menu reload the relay Crew tab in front.

### In a browser

Connect opens a new browser tab. This Crew gets the access token, keeps it, and
relays the remote Crew to that tab on an address of its own,
`http://kcr-<random>.localhost:<port>`, made for that one open. The tab never
sees the token, and nothing from an earlier open or another account is ever loaded
there again.

- Only a browser on this machine can do it. An `ssh -L` forward counts when it
  uses the dashboard's own port, or a port listed in
  `KIROCREW_ALLOWED_LOOPBACK_PORTS`. From anywhere else the row says so.
- If the browser blocks the new tab, the row says so; allow pop-ups for the
  dashboard.
- Signing out, signing in or switching account closes every such tab at once: the
  tab drops the Crew's page and says it is closed. A sign-out made elsewhere (the
  CLI, another dashboard tab) is caught within about half a minute.
- `*.localhost` names need a browser that resolves them itself (Chrome, Edge and
  Firefox do).

### Keeping the token fresh

Main renews the access token before it runs out. When the token's answer names a
renewal time, main uses it, with a few seconds of random spread so open windows
don't renew in step.
While a tab is behind another, or the window is minimized or hidden, it renews
once and then pauses until you show it again.

- If the relay answers the Crew's page with 401 or 403, main gets a new token once
  and reloads. A second refusal soon after stops renewal for that Crew, and the
  tab says the Crew refused access, with **Check again**.
- If access is refused (no longer granted, remote access off, or the Crew
  offline), renewal stops and the tab shows a notice saying which, in place of
  the Crew's page. The tab sends no token from then on. **Check again** (where
  the notice has it), reloading, or opening that Crew from its row again tries a
  fresh token and reloads. When the Crew is offline, the tab also tries by
  itself, about every half a minute, and reconnects once the Crew is back.
- If your Kiro sign-in has ended, main stops every renewal and closes every relay
  Crew tab when a renewal or opening a Crew from its row gets the signed-out
  answer. Sign out and Switch account in any desktop dashboard window close every
  relay Crew tab at once; a sign-out made anywhere else is still caught at the
  next renewal or when a Crew is opened from its row. Nothing opens by itself after
  you sign in again.
- If the control plane can't be reached or answers with an error, main retries
  with a growing wait. When it asks to slow down, main waits as asked once.

Renewal keeps new requests signed in, but it doesn't extend a WebSocket that is
already open. The relay closes an open socket with code 4401 about 30 seconds after
the token it opened with runs out, whatever renewals landed in the meantime. The
Crew's page then reconnects, and main adds the newest token it holds to the new
connection.

Main can't see the relay closing a WebSocket, so a Crew whose remote access was
turned off is noticed at the next renewal.

### What stays local

The gateway routes behind this (`GET /api/relay-viewer/crews`,
`POST /api/relay-viewer/crews/seen`, `POST /api/relay-viewer/redact`,
`POST /api/relay-viewer/token` and `POST /api/relay-viewer/browser-open`) answer 404 in
an LTS build, and the relay refuses them, so nobody can reach them through it. Only the owner's dashboard reads
the list. Only the desktop app's own main process can get a token, from this
machine. No token, sign-in or credential is logged.

`tunnel.relay_viewer_credential` is for testing only, and read only while
`tunnel.relay_viewer_enabled` is on. It names where a test credential is kept, as
`secret://NAME` or the absolute path of a file, and the viewer then uses that
credential instead of your Kiro sign-in. Leave it empty.

### Hosting this Crew on the relay

A personal Crew hosts on the Kiro relay by default, with no `remote-control on`:
once it connects, your own Kiro account can reach it from your other devices, and
nobody else can. The first time it connects, the log and the bell say once who can
reach it (only your own Kiro account), what that reaches (your chats and settings)
and both ways to turn it off. To keep it off, choose **Turn off** on the Remote
Control card in **Settings → Remote Crew**, or run this where the Crew runs; a
stored off sticks across restarts and upgrades:

```bash
kirocrew remote-control off
```

`kirocrew remote-control on`, then `kirocrew restart`, turns it back on.
`kirocrew remote-control status` says whether it is on.

A personal Crew needs nothing else. A Crew is personal when it sets no
`tunnel.relay_lease_token_type` and its host has no agent workload identity. It
holds its lease with the Crew's own Kiro
sign-in, which must be IAM Identity Center or your organization's identity
provider with a Kiro profile. Builder ID and social sign-ins can't host a Crew.
While the sign-in can't be used, the tunnel status says why and tries again, so
signing in resumes hosting without another restart. A Crew with no sign-in, a
sign-in with no Kiro profile, and a Builder ID or social sign-in are held quietly:
the log says so once (at INFO when the Crew was never signed in), and the Crew
checks again every minute. While a personal Crew that is on only by default can't
host yet, the status on Settings → About shows nothing for it; `/api/tunnel/status` still names
the reason. That covers a gateway bound to one address other than loopback, which
the relay can't reach: the Crew stays stopped until it restarts on a loopback or
wildcard bind. While such a Crew waits on its sign-in or on its organization, the
Remote Control card says that Remote Control is waiting for a company SSO
sign-in that allows remote access, names the **Kiro account** tab in Settings,
and says that until then nothing can reach this Crew, with **Turn off** beside
it. `kirocrew remote-control status` says "no hosting sign-in found" in place of
"on" when this terminal finds no stored sign-in that can host (none, a Builder ID
or social sign-in, or one that names no Kiro profile), and its `--json` then
carries `hosting_sign_in_found: false`. It reads only the stored sign-in and does
not see what a running Kiro Crew is connected to; the Remote Control card shows
that. So an expired sign-in, an organization's refusal and a bind the relay
can't reach still read "on" there. A
fault on the way, such as a lease service that times out or refuses the
connection, still shows on the Tunnel tile, and so does a failure it can't recover from by itself, such as a relay that refuses this version. A Crew
you turned on with `remote-control on` shows every reason on the Tunnel tile in
Settings → About.

While Remote Control is connected, the Remote Control card shows this Crew's relay
**Endpoint ID** with a copy button. A relay admin maps a Slack channel to that id.
The row is hidden while Remote Control is stopped or locked, and after any failed
read of the card's status, since the id it last read may be stale.
`/api/remote-control` carries it as `endpoint_id` only while connected.

A Shared Crew on the Kiro relay leases with its crew API key. Store the key under
**Settings → Secrets**, then name it:

```bash
kirocrew config set tunnel.relay_lease_credential secret://<name>
kirocrew config set tunnel.relay_lease_token_type API_KEY
```

Without the token type the Crew does not host by default. Turned on with
`kirocrew remote-control on`, it sends the key, and the lease service takes it for
a person's sign-in and refuses it; the Tunnel tile and the Remote Control card in
**Settings → Remote Crew** then name `tunnel.relay_lease_token_type`. A running
Kiro Crew picks up either setting only after a restart: `kirocrew config set` says
so, and the card offers the restart.

#### Crew key or personal key

Two Kiro API keys look alike, and only one of them can host a Shared Crew:

| Key | Starts with | Comes from | Use it for |
|---|---|---|---|
| Crew API key | `kck_` | The admin who set up the Shared Crew | `tunnel.relay_lease_credential` |
| Personal API key | `ksk_` | Your own Kiro account | **Use a Kiro API key** on the **Kiro account** tab |

A personal `ksk_` key in `tunnel.relay_lease_credential` is refused by the lease
service, and the Crew does not connect:

```text
This operation can only be called by a Crew host.
```

Put the crew `kck_` key in its place and restart. The personal key signs in a
person; it never holds a Crew's lease.

The key names no Region, so the Crew leases from us-east-1. A Crew registered
outside us-east-1 needs one more line, naming its Region (`eu-central-1` or
`eu-west-1`):

```bash
kirocrew config set tunnel.relay_lease_region eu-central-1
```

Without that line, such a Crew's key goes to us-east-1 and the lease is refused there;
the refusal in the log and the tunnel status suggests the setting. Set it with
`kirocrew config set`; **Settings** shows it but does not change it. A value
outside that list keeps Remote Control from starting, and `kirocrew
remote-control status` says "can't start" and why, as does
**Settings → Remote Crew**. A host with a workload identity leases from
`tunnel.relay_lease_region` too, whether its `tunnel.relay_lease_credential` names
its JWT-SVID file or a crew key; the profile ARN does not pick the Region.

A value the person did not give (absent, null, empty or blank) leases from us-east-1;
any value they gave must be a known Region, or the relay refuses and sends nothing.

A Shared Crew with its key set hosts by default after the next restart, with no
`remote-control on`: setting the key is the choice to host. A host with a workload
identity whose `tunnel.relay_lease_credential` names its credential does too. The
first time such a Crew connects, the log and the bell say once that people the relay
lets open it can now reach it. Without the key, a Shared Crew does not connect, and
the tunnel status names `tunnel.relay_lease_credential`. A host with a workload
identity never falls back to the sign-in.

The lease key does not run the Crew's chats. For the Crew's model turns to use
the same key, put it in the data home's `.env` as `KIRO_API_KEY` and restart.
`agent.kas_api_key_sign_in` is on by default; if it is `false`, turn it on first:

```bash
kirocrew config set agent.kas_api_key_sign_in true
kirocrew restart
```

With the setting `false`, Kiro Crew's own engine ignores the key and a chat asks for a
Kiro sign-in. A stored Kiro Crew
sign-in, even an expired one, still wins over the key (`kirocrew kas logout`
removes it). On this route the agent's commands do not inherit the key, but they
run as the same user as the engine and can read its process environment, so anyone
who can chat on the Crew can still read it.

To write the key into `.env`, follow
[Troubleshooting](troubleshooting.md#dashboard-asks-for-sign-in-on-a-host-that-signs-in-with-an-api-key).

A Shared Crew pod under the Restricted Pod Security Standard has no inner sandbox;
set `agent.sandbox_allow_unsandboxed_exec=true` and the container is the only
boundary; `agent.sandbox_allow_no_isolation=true` quiets the per-process warning
(see the Docker guide, "A Shared Crew pod: the container is the boundary").

`kirocrew remote-control off` turns hosting off and stops the relay within a few
seconds, with no restart. It writes `tunnel.relay_enabled: false`, which wins over
any credential, so it stays off. A Crew set up before this default keeps a value it
already stores; one with a team key and no stored value hosts after the upgrade. A gateway started with `--test-mode` or `--seed` never
hosts. **Settings → Remote Crew** shows the state and a **Turn off** button on this
machine; opened through the relay, it shows the state only, because a Crew turned
off there can only be turned back on at its machine.

### Behind a firewall or proxy

The relay is reached by name over HTTPS and WebSocket on port 443. On a network
that only lets listed names out, allow these. Allow them by name, not by IP
address: the addresses change. Do not allow all of `*.on.aws`.

| Machine | Names to allow |
|---|---|
| The one opening a Crew (viewer) | `*.kiro-relay.us-east-1.on.aws`, `*.kiro-relay.eu-central-1.on.aws` |
| The viewer, for the list of Crews | `management.us-east-1.kiro.dev`, `management.eu-central-1.kiro.dev` |
| The viewer, for Crews still on the old address | `*.us-east-1.relay.kiro.dev` |
| The one running a Crew (host) | `host.us-east-1.relay.kiro.dev`, `management.us-east-1.kiro.dev`, `authproxy.us-east-1.kiroservice.kiro.aws.dev` |
| A host in Frankfurt | `host.eu-central-1.relay.kiro.dev`, `management.eu-central-1.kiro.dev`, `authproxy.eu-central-1.kiroservice.kiro.aws.dev` |

A host whose Region is `eu-west-1` leases from Frankfurt, so it needs the Frankfurt
names.

A proxy must pass WebSocket upgrades through: the Crew page and the host's lease
both stay open as WebSockets. The host finds a proxy only in the `HTTPS_PROXY`,
`ALL_PROXY` and `NO_PROXY` environment variables of the process that runs Kiro
Crew, never in the operating system's proxy settings.

The host needs the `authproxy` name to check who is calling. When the relay hands
the host a request that carries the person's Kiro access token, the host checks
the token's signature itself, against the key set its issuer publishes at
`https://authproxy.<Region>.kiroservice.kiro.aws.dev/.well-known/jwks.json`. It
fetches the key set the first time a token arrives, and again only for a key it
does not hold, at most once every 10 seconds, with a 5-second timeout. When the
fetch fails, the host refuses the request, and its log shows:

```text
relay issuer key set fetch failed: <key set URL> (<error type>)
relay_access_check=refused reason=key_set_unreachable refused=<count> key_set=<key set URL> error=<error type>
```

A firewall that rejects the connection fails the fetch at once (for example
`ClientConnectorError`). A path that drops or stalls the traffic instead ends in
the 5-second timeout (`TimeoutError`): the first request through the relay after
an idle spell waits about 5 seconds and is then refused, and the ones after it are
refused at once until the next try 10 seconds later.

The local dashboard and model calls do not use this name, so a host that cannot
reach it looks healthy on its own machine; only requests through the relay fail.
While the last fetch failed, `kirocrew doctor` prints a `relay keys:` row that
names the URL and the host to allow, and `/api/tunnel/status` carries an
`access_check` object with the same URL and error type. Both clear on the next
fetch that succeeds, with no restart. An earlier Crew logs
`relay issuer key set fetch failed (<error type>)` and `reason=unknown_key` for the
same failure, and shows it nowhere else.
To check by hand, run this where the Crew runs, with the host's Region:

```bash
curl -v https://authproxy.us-east-1.kiroservice.kiro.aws.dev/.well-known/jwks.json
```

A JSON document with a `keys` list means the host can reach it.

## The four things called "crew"

The product's own name is in three of these, which is exactly why they get
confused. They are unrelated.

| What you see | What it is | Where it lives |
|---|---|---|
| **Kiro Crew** | The product. | Everywhere |
| **Remote Crew** — spelled `instance` in config, routes and code (`instances.json`, `/api/instances`) | Another machine running its own gateway, reached over a tunnel. This page. | Settings → Remote Crew, the header switcher |
| **Bot** (earlier called Crew Member or mate) | An always-on AI agent with its own workspace, memory, agent template and model, with a standing thread. Not a machine. | The Bots page — see [crew-members.md](crew-members.md) |
| **Issue Radar crew** | An automation worker configured on a repository that claims an issue and moves it through the triage phases. Not a machine and not an assistant you chat with. | The Issue Radar app's Pipeline tab |

The short test: a Remote Crew is a **host**, a Bot is an **assistant**,
an Issue Radar crew is a **worker on a repo**.

## Tuning

Everything below is optional. The defaults are sized for a handful of machines
over a normal link.

| Setting | Default | What it does |
|---|---|---|
| `instances.enabled` | `true` | The main switch; `false` turns Remote Crew off. Read at startup, so changing it needs a restart. |
| `instances.crew_reads_enabled` | `false` | Lets the agent read a connected crew's sessions through the `crew` argument of `search_chat_history`, `list_sessions` and `get_chat_session`. Off by default, because a peer's transcripts enter the agent's context as untrusted text. Read per call, so no restart. |
| `instances.pane_relay` | `false` | Opens a remote crew's pane from a dashboard reached over an HTTPS tunnel or Tailscale Serve. It cannot work when that address asks for its own sign-in on every request (an SSO-gated tunnel or an authenticating proxy): a relayed pane's requests carry no cookie, so that front refuses them. The dashboard checks for such a front and then says so instead of offering the relay; open the dashboard on `localhost` there, on this machine or through an SSH forward of the dashboard's and the crew's ports. Such a dashboard cannot load the pane from the crew's loopback forward port, so with this on the hub serves the pane through its own origin (`/instance-pane/<capability>/`), forwarding each request over the forward it already holds. The owner's browser mints a short-lived, pane-scoped capability (renewed automatically, with a one-hour hard limit) and the pane loads under it; the relay forwards only the routes a pane needs and never a credential-minting one, and every mint, renewal and refusal is audited. A dashboard opened on this machine (`localhost`) is unchanged either way; a pod's dashboard opened from its own link (`kc-pod-<port>.localhost`) needs the setting on in that pod. Be aware that a relayed pane has the crew owner's dashboard access for as long as its capability lives. Widgets, artifact previews and downloads load under their own one-document link, so they never see the pane's. The remote crew must run the same version as this dashboard. The desktop app and the CLI of one release count as the same version, although an Insider release shows it differently in each (`0.16.0-rc.1` in the app, `0.16.0rc1` in the CLI). After the one-hour limit, or when the crew's connection is rebuilt, the pane shows a Reconnect bar: copy any unsent text first, because reconnecting reloads the pane. A relayed pane runs in a locked-down frame, so dictation and QR scanning do not work there, it has no terminal, a project file cannot be downloaded raw from it, everything it reads has credentials hidden, the MCP server, agent detail and export views are not available there, and it is for using the crew's chats: you can read the dashboard and send, stop, approve and organize chats there, but every other change (files, settings, MCP servers, agents, plugins, hooks, scheduled jobs, apps, installs) is refused, and the hook list is not shown; open the dashboard on this machine for those. Turning the setting off also closes relayed panes that are already open. If the relay refuses a pane (for example the remote runs another version), the pane says why and offers Retry. Off by default: nothing is minted and the relay answers 404. Read per call, so no restart. |
| `instances.warm_set_cap` | `0` | How many remote Crews stay warm at once, SSH and relay together: the ones you opened most recently. `0` means 5. A number you set is honoured exactly. |
| `instances.default_destination` | `""` | The crew **Send a copy to** lists first, marked as the default. Empty means no default. A folder's own **Default destination crew** (Folder settings) overrides it for sessions in that folder. Nothing is sent until you click. |
| `instances.tunnel_base_port` | `7778` | The first local loopback port handed out for a tunnel. |
| `instances.ssh_compression` | `true` | Compresses the tunnel. The whole remote dashboard travels over it, so this usually wins; turn it off on a fast local link. |
| `instances.connect_timeout_secs` | SSH 15s, SSM 25s | How long to wait for a tunnel to start accepting connections. Raise it for a host behind a jump host or `ProxyCommand`. |
| `instances.mint_timeout_secs` | SSH 30s, SSM 90s | How long to wait for the remote to mint a token. |
| `instances.max_recovery_attempts` | `8` | How many times a dropped tunnel retries itself before it gives up. A crew that the hub reconnects at startup gets the same number of tries. |
| `instances.recover_backoff_max_secs` | `30.0` | Cap on the wait between those retries. Must be more than 0: `kirocrew config set` and Settings refuse 0 or less and write nothing. |
| `instances.probe_failure_threshold` | `3` | How many failed health probes tear down a tunnel that has stopped forwarding. |

```bash
kirocrew config set instances.warm_set_cap 3
kirocrew config set instances.connect_timeout_secs 45
```

`instances.enabled` and `instances.tunnel_base_port` both need a restart: the
first is read once at startup, and the second only reaches tunnels built after
it changes, since the live ones already hold ports from the old base. The rest
apply to the running gateway.

## When something is wrong

Each row has a **Diagnose** button. It walks the path from the outside in and
reports the first broken link, which is usually the whole answer.

| What you see | What it means |
|---|---|
| `ssh_unreachable` / `ssm_unreachable` | The hub cannot reach the machine at all. Check the host alias and your key, or that the SSM agent is online. |
| `ssh_unreachable` or a connect error that names a refused `session-manager-plugin` | The host's `ProxyCommand` runs the plugin, and the hub will not run the installed copy, for example one that AWS's macOS package left owned by another account. Apply the fix the message names, then reconnect. Each connect checks the plugin again, so no restart is needed. |
| `ssh_client_missing` | The machine running Kiro Crew has no usable `ssh`, so nothing reached the remote host. Install the OpenSSH client (on Windows, the optional OpenSSH Client feature) or put `ssh` on the gateway's PATH, then reconnect. |
| `ssm_target_missing` | SSM lists no managed node with this crew's `ssm_target`. If the instance was terminated or replaced (an Auto Scaling instance refresh gives it a new id), edit the crew and set `ssm_target` to the new id, or name its group with `asg:` (see [Adding an instance](#adding-an-instance)); for an `asg:` or `param:` crew, wait until the new instance's agent registers, or update the parameter. Otherwise check the AWS profile and region, and that the instance has registered with SSM (agent running, instance profile granting `AmazonSSMManagedInstanceCore`). |
| `ssm_target_unresolved` | The crew's `asg:` or `param:` target did not name exactly one instance: the reason says whether the group or parameter is missing, the group has no or several `InService` instances, the parameter holds something other than an instance id, or the read was refused (the profile needs `autoscaling:DescribeAutoScalingGroups` or `ssm:GetParameter`). |
| `ssm_access_denied` | Your AWS profile was refused `ssm:SendCommand` on the instance. Add the three SSM permissions under [SSH or SSM](#ssh-or-ssm-which-transport) to the profile's IAM policy. |
| `ssm_user_unknown` | The **Remote user** does not exist on the instance (Ubuntu images use `ubuntu`, not `ec2-user`). Set **Remote user** in **Edit settings**. |
| `remote_wrong_port` | A Kiro Crew gateway answers on the instance, on another port than the one you configured. Set **Remote port** to the port the reason names. |
| `remote_not_installed` | No `kirocrew` launcher for the **Remote user** where the token mint looks for one, and no sign a gateway ever ran there. Install Kiro Crew there as that user (the message names the Session Manager shell, `sudo -iu <user>`, the one-line install and `kirocrew service install`; see the [EC2 guide](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/remote-crew-on-ec2.md)), or set **Remote kirocrew path**. |
| `remote_down` | The machine is reachable but no gateway is listening on the port you configured. |
| `not_connected` | Everything is fine; this instance just has no tunnel yet. Click **Connect**. |
| `tunnel_down` | The forward died. Reconnect. |
| "Sandbox backend unavailable" (Diagnose on an SSM crew, or a token mint that fails) | The hub's own sandbox refused to start `aws`, so no SSM call ran. On Ubuntu 23.10+ run `kirocrew service install` to add the AppArmor profile and start the gateway through it, then reconnect. |
| An SSH auth error on connect | Re-add your key to `ssh-agent`. Kiro Crew never prompts for a password, so a missing credential fails immediately — and the tunnel heals itself once the key is back. |
| A blank or black pane | The embedded dashboard never announced itself. Use **Retry** on the error panel. |
| "local port N was taken while connecting" | Something grabbed the port first. Retry, or move `instances.tunnel_base_port` somewhere quieter. |
| A machine that keeps dropping | The tunnel already healed itself before giving up and running a diagnosis: about two minutes when the tunnel cannot be rebuilt, or roughly attempts × (probe window + backoff), about 6 minutes at the default 8 `instances.max_recovery_attempts`, when the forward re-binds but the far end stays dead. Check the remote gateway and the link itself. |
| "the SSM session … was closed by AWS after a period with no activity" (or "AWS ended the SSM session") | AWS closed the SSM or Fargate forward. Open a new one with **Connect** on the crew's card in Settings. To allow longer idle periods, raise the Session Manager idle-timeout preference for that account and region. |
| **unreachable — `<name>` is down** on a chained crew | The crew it is reached through is down. Fix that crew's row first; the chained one comes back with it. |
| Every token mint fails on one machine, whose gateway is healthy | The remote's `kirocrew` on `PATH` probably points at an install that is not the one running. Reinstall it there. |

## Next

- [Setting up Remote Crew on an EC2 instance](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/remote-crew-on-ec2.md) — both transports end to end, plus the EC2 gotchas.
- [Native SSM vs legacy SSH](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/cloud-instance-ssm-vs-ssh.md) — how a cloud-launched machine is reached.
- [Remote and mobile access](https://github.com/kirodotdev/KiroCrew/blob/main/docs/guides/remote-and-mobile.md) — installing and running a gateway on the far machine in the first place.
- [dashboard.md](dashboard.md) — the dashboard the switcher sits in.
- [crew-members.md](crew-members.md) — Bots, which are not machines.
