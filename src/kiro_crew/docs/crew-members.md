# Bots

A **bot** is a named assistant you keep. It binds a workspace folder, a
memory store, an agent template and a default model. Creating one gives it a
memory store of its own, which is what keeps one bot learning your incident
runbook out of another one's notes. The other three are named bindings it points
at, so two bots can share a workspace or a template — and an older bot
can share a store too, which the crew manager says on the field. The
**Bots** page is where you see all of them and talk to each one in a standing
thread.

Earlier versions called a bot a *mate* or *crewmate*.

Bots are the same objects the rest of Kiro Crew calls *crews* or *agents*:
one entry in the `agents` map of `~/.kiro/crew/config.json`. This page is the
user-facing view of them; [agents.md](agents.md) covers the agent JSON and
markdown specs a Bot boots from.

## Where to find it

The **Bots** row sits in the left rail, under Sessions, and opens
`/members`.

On the desktop app, another program can open the page with
`kirocrew://members`, or one Bot with `kirocrew://members?member=<name>`, where
`<name>` is the Bot's `name` as `GET /api/members` lists it, next to its
`slot_key`, percent-encoded. That is the Bot's config key (an id such as
`code-reviewer` for a Bot made today), not the label the page shows. The link
opens the Bot as clicking its roster row does.

## What a Bot is made of

| Part | What it does | Empty means |
|---|---|---|
| Name | Its identity everywhere: the roster row, the thread, `crew=` on a delegation | required |
| Agent template (`kiro_agent`) | Where it starts. A new Bot starts as the built-in worker (`kirocrew`); you add tools, servers and skills from other agents in its editor | required — the crew manager and the API both refuse a crew without one, and refuse any template other than `kirocrew` |
| Workspace | The folder it reads and writes | the folder your `default_workspace` names — as does a name no workspace matches |
| Memory store | The database its learned facts, rules and briefing live in | allocated for it at creation |
| Model | Default model for its sessions | the template's pinned model, then the global default |
| Reasoning effort | How long its sessions think before answering. In the Bot's own chat it covers the messages you type; a turn nobody sent (a worker report, a work-ledger wake, a heartbeat), and a card you click there, runs at `agent.role_efforts.bot_background` when that is set | the global default, or its role effort for a background worker crew; ignored by models that do not reason |
| Description | One line about what it is for | no description shown |
| Triggers (`triggers`) | Free text saying when work should go to it | never auto-selected; naming it still delegates to it |
| Avatar | A ghost face with chosen traits, or an uploaded picture | a face derived from its name |
| Session color | Tints the sessions it starts | no color of its own |

A per-session pick wins over the Bot's model and reasoning effort, and the
Bot's values win over the global defaults. In the Bot's own chat your latest
choice wins: changing the Bot's model clears the model that chat picked for
itself (with `/model`, for example), and changing its reasoning effort clears
the chat's own effort, so the chat's next reply uses the Bot's values. Only a
change does this: saving the Bot's name, description, folder or color, or saving
the model or effort it already has, keeps the chat's own picks. A change of the
Bot's model or effort made outside the dashboard, with
`kirocrew agent update --model` or by editing `config.json`, resets them the
same way once the running Kiro Crew picks up the file; a change made while Kiro
Crew is stopped does not, so pick the model again with `/model` in the chat. A
`/model` typed in the chat after the change wins again until the Bot's model
next changes.
Other chats and the sessions the Bot starts keep their own picks.

## The roster

The member list on the left is ordered by most recent activity, or by name.
Under either sort your starred Bots come first, under a small **Starred**
label, in the same order as the left dock. Drag a starred row (on a wider
screen) or press Alt+ArrowUp/Down to move it among the starred rows. It
lists the Bots whose thread holds a message, the ones you starred, and Bot;
every other Bot stays one search away, and the list ends by naming the ones
it hides (up to three, the ones you made first, then how many more), which the
count above leaves out. It carries:

- **Search** by name.
- **Starred** — your own favourites. Install a few capability packages and the
  agent sync writes a Bot per capability, so the roster grows past what you
  drive by hand; the star filter is how you collapse it.
- **Origin** — *Mine* (you made it, in the crew manager or with `kirocrew agent
  create`), *Built-in* (ships with Kiro Crew), *From packages* (written by the
  agent sync).
- **Status** — *Working* (its thread is mid-turn), *Needs you* (parked on an
  approval or a question), *Unread*, *Scheduled check-ins* (running on a
  schedule). Picking two shows a Bot in either state.

Each row shows the Bot's face, the last message in its thread, and a
**Stopped** chip when you stopped that turn yourself. A Bot shows an
**on watch** mark — a faint accent ring with one dot orbiting its avatar,
and the words **On watch** in its chat header — while a live monitor or
goal loop runs in its own thread, or while its **Heartbeat** is on. So a
Bot with the Heartbeat on keeps the mark while it is idle between wakes.
The mark goes once the loop stops and the Heartbeat is off; the Heartbeat
is the first switch under [Proactive](#proactive) on the Bot's
**Schedules** tab.
**Settings → Display → Appearance → Bot status mark** swaps the moving dot for a
**Colored dot**: one still dot on the face's corner whose color says what the Bot
is doing (working, needs you, last turn failed, on watch), with the state named
when you point at it. The choice is saved on this browser only.

On a wide screen, opening a chat on the Bots page folds the roster into the
switcher at the top of the thread. Point at the switcher (or Tab onto it) to
see the Bot list; press ArrowDown to search it. Click the switcher, or choose
**Show the full roster** in its list, to bring the column back beside the chat.
This browser remembers it: the roster stays open after a reload and in new tabs
until you close it with its own close button.

## The standing thread

Opening a Bot opens one durable, pinned thread with it — not a new chat.
The thread is derived from the Bot's identity, so it is the same thread
every time: closing it, restarting the gateway, or coming back a week later
reopens the same conversation with its history. That is the point of a Bot
over an ordinary session — the context you built up with it is where you left it.

Member threads are deliberately kept out of the Sessions list; the Bots
page is their only home. The right-hand side panel is the chat page's panel with
two standing tabs: **Dashboard** (the page the Bot publishes itself) and
**Files** (its workspace). The Dashboard's **Download as HTML** button saves the
page as it looks now as one file you can open anywhere, offline, or send to
someone; it does not update after it is saved. Its **Refresh** button asks the
Bot, in its own thread, to update its page: at once when **Send replies in one
click** is on for the Bot, or put in your chat box to send when it is off. The
button spins until the Bot's turn ends, and a line above the page says when
the Bot last updated it. In the tab, a link on the page
to a saved artifact or to a file in the Bot's workspace opens in this side
panel, as the same link in the Bot's chat does. A link to another dashboard page
opens in place, and any other link opens in your browser. A link to a file
outside the workspace opens nothing and says so. File links need a workspace
path that starts with `/`, as on macOS and Linux: when the Bot's workspace is a
Windows folder (`C:\...`), a file link, inside the workspace or not, does not
open in this side panel and shows no notice, while a link to a saved artifact
still does.
Links on the page do not open from the saved file: the page runs with the same
limits it has in the tab, where links open through the dashboard, and a saved
file has no dashboard. The Artifacts list is not offered here, though an artifact
a link opens shows as its own panel tab; Terminal, Browser and
the other views open from the panel's **+** menu. The Preview tab shows the
live browser of the Bot's workers too: it opens on the session browsing now,
and a Sessions row whose worker is browsing offers **Live** to show that
browser there.

The identity pill in the thread header opens the Bot's **Profile** card,
with four tabs: **Profile**, **Schedules**, **Sessions** (the ones it is driving)
and **Goals**. **Notes** — what it learned, its own standing notes — opens from
the Profile tab as a read-only page pushed over the card.

What a Bot spends is one **Credits used** row on the Profile tab, in its own
box under the Memory and Workspace tiles, with the figure before its arrow.
Tapping it opens a page with two cards:

- **Credits used.** The credits reported by the sessions doing the Bot's
  tasks, each session counted once. The Bot's own chat turns are not in the
  number. It reads **Not reported** when no session reported a charge,
  **At least** when part of the count was dropped, and **Still counting**
  while the count is being read. Saving on the Goals tab or the Heartbeat row
  keeps the figure shown.
- **Usage.** What the Bot used over **Today**, **7 days** (the default) or
  **30 days**: its own chat, with its heartbeat and check-ins, the sessions
  doing its tasks, and its scheduled jobs' runs and the replies typed in their
  chats. A schedule counts under the Bot it runs as, which is fixed when the
  schedule is made. It shows credits (or the dollar cost, on an agent
  that bills in dollars), model calls and input and output tokens. Credits
  read 0.00 for a period with no charge, as on the Daily History; any other
  figure no agent reported reads **Not reported**, never 0. **At least** means
  some task sessions may be missing or the schedules could not be read, and
  **Still counting** shows while the count is read the first time or another
  period is being read. Not counted: a removed job's runs, workers its
  scheduled runs start, channel threads and sub-agent turns. The count starts
  again when the Bot's chat moves to a new memory store. **Last used** shows
  when the newest counted turn of the period was recorded; it is left out
  when the period has none and while the figures read **At least**. While you
  have paused the Bot, you (its owner) also see **Paused since**, when the
  current pause began (a Resume that could not hand the Bot's own turn back
  starts it again). A turn the pause stops records its usage as it stops, so
  Last used can fall just after Paused since, and what the card does not count
  can run without moving Last used. **By model** lists every model the counted
  turns ran on, with its credits and, on an agent that bills in dollars, its
  dollar cost (both when a model has both); a turn that recorded no model reads
  **Model not reported**. Models with credits come first, most credits first,
  then the ones billed only in dollars. One model can show under two names when
  its turns were recorded by different agents. The list is left out while the
  figures read **At least**.

The sessions a Bot opens are listed in its **Sessions** tab. To see them on
the Sessions page too, turn on **Show {name}'s sessions in Sessions** at the
top of that tab (the Bot's `show_sessions_in_list`, off by default).
**Show every bot's sessions in Sessions**
(`dashboard.show_bot_sessions_in_list`, off by default, in
Settings > Chat > Sessions) lists every Bot's. While that Settings switch is on,
no Bot's own switch applies, and the Bot's switch says so.
A listed session sits in its Bot's folder on the Sessions page.

A few situations make Kiro Crew refuse to open a thread rather than guess:

| What you see | What happened |
|---|---|
| bound to a crew the registry no longer names | The Bot was renamed or deleted while its thread survived. Restore the name, or delete the thread from Older Sessions in the Sessions list. |
| this thread's history exists but its binding is gone | The transcript is on disk with nothing claiming it. Handing it to whoever holds the name now would show one Bot another's conversation. |
| shares its short name with … | Two Bots fold to the same short name and therefore the same thread. Renaming changes only the name a Bot shows, never its short name, so delete the Bot that shows this notice, not the one it names, and create it again under a name that folds differently. Deleting the named one leaves its thread bound to a Bot that is gone, and the other is refused instead. |

A Bot whose agent file is gone shows **Agent missing** on its row, and its
thread says it cannot reply and names the missing agent. This happens when the
package or app that supplied the agent was uninstalled or turned off, or the
file was deleted. Kiro Crew never deletes such a Bot for you, because it still
holds its memory, chats and schedules. To fix it, bring the agent back: if an
app provided it, enable that app in **Apps › Library**, or disable and re-enable
it; otherwise reinstall what provided it, or put its file back. Or use **Delete
bot…** on the notice, which opens the Bot's editor on its Danger zone; deleting
removes the Bot with its picture and goal check-ins, pauses its other schedules, and
keeps its memory and past chats. The default Bot has no Delete bot button, because it cannot be
deleted.

### Pause a Bot

**Pause** in the Bot's profile card head (beside **Fresh start**) stops what it is
doing now: its current turn and every worker it started. A turn waiting on you (an
approval or a question card) is left as it is. Until you press **Resume** nothing
it owns starts on its own: its Heartbeat and goal check-ins skip, every schedule
that runs as this Bot alone skips (a schedule due only once is set aside, and
you can run it again from **Schedule**), and messages you send and
worker reports wait. The card head shows **Paused**, the Bots page row shows a
**Paused** chip, and its **Schedules** tab says what skips and shows each schedule
that skips as **Paused**. The pause survives a reload and a restart (worker
reports that were waiting still wait, and Resume sends them; a report that
did not fit in the saved record is lost on restart) and deletes nothing. **Resume** continues exactly what Pause stopped and sends what waited;
skipped runs are not made up.

A pause does not hold a scheduled run already going, a schedule that runs several
agents in turn, or chats that run the Bot elsewhere (the agent picker, a folder
default, a channel thread run as the Bot). The confirm says so before you pause.

To pause or resume several Bots at once, use the **Pause or resume bots** button
at the right end of the Bots page's count line ("3 bots"): **Pause bots…** or
**Resume bots…** (each offered only while a listed Bot is in that state; the menu
is the owner's). The dialog lists the Bots the page lists in that state, in the
page's order, read fresh when it opens, with nothing ticked; tick the ones you
want (or **Select all**) and press
**Pause N bots** or **Resume N bots**. That press is the confirmation, and each
ticked Bot gets the same pause its profile card gives, one Bot after another. The
dialog then names which Bots were paused (or resumed), which were paused but are
still finishing a turn the stop could not end, and which could not be; the
roster shows each **Paused** chip. A Bot on another crew is not listed.

## Creating and editing

**New Bot** — the hero button on an empty roster, or the **+** menu in the
roster header once one exists (its one row is **New Bot**)
— opens an in-page form on the Bots page. It asks for a **Name** and
shows the Bot's picture (press its pencil to pick an icon and a colour);
press
**Create** and the Bot is made at once. Below the avatar, **Advanced
settings** unfolds the rest of the form in the same card: an optional
**Goal**, and the workspace,
model, triggers and session color. Folding it again keeps whatever you set
there. When a Bot suggests a new Bot, its link opens this same form
with the suggested name and goal already filled in; nothing is created until
you press **Create**. Creating opens the new Bot's chat, and the Bot
starts it by introducing itself and asking what you would like it to do (or
confirming the job you wrote); that opening question comes from Kiro Crew, so no
message appears as if you had typed it. Once you tell it the goal (or confirm
the one you wrote), it puts the goal on a card for you to press, and after the
goal is saved it suggests its check-ins. The name is
free-form display text — spaces, punctuation, any script, emoji (`Dr. Eggbot 🥚`
is a name) — and the dialog only refuses a blank name or one already on the
roster before the request leaves the browser; the server owns every other rule
(a credential-shaped name, hidden characters, the length cap) and its answer is
shown in the dialog. The stable member id, path-safe slug and slot key are
derived by the server and stay bounded identifiers. Every new Bot starts as
the built-in worker, with nothing added. A free-form name is kept as the Bot's `display_name`, the label
the dashboard shows, on a config key the server derives from it; an id-shaped
name is used as the key itself. Creating is refused when that key is taken, or
when another Bot already shows the same name. Two Bots whose names
share a slug (`on_call` and `on-call`, say) are allowed: the server gives the
second its own identity, so each keeps its own chat and memory.

### Teams

Teams group the roster: a team's Bots are listed under its header, and
opening the team shows the team view. Creating a team is not offered on the
page for now (the **+** menu has no **New team** row); an existing team is
renamed, re-membered or deleted from its view's **Edit team**. When a
Bot there asks a question, an answer option drafts a reply in that
Bot's chat; nothing is sent until you send it. Deleting a team keeps its
Bots' chats.

### Editing

Beyond creating, the page edits Bots in place. The Profile card's pencil,
**Permissions** and **Model** controls open the shared crew editor dialog on the
Bots page itself, and every configuration write goes through that dialog.
The crew manager — **Customize → Bots** (`/capabilities?tab=crews`) —
remains an alternative editor for an existing Bot's name, template, model,
reasoning effort, workspace, triggers, avatar and session color.

From the CLI:

```bash
kirocrew agent list
kirocrew agent create --name oncall --kiro-agent kirocrew --workspace default
kirocrew agent create --name oncall-2 --display-name "On-call 2" --kiro-agent kirocrew
kirocrew agent update oncall --workspace incidents
kirocrew agent update oncall --display-name "On-call"
kirocrew agent update oncall --model <model-id>
kirocrew agent update oncall --model=
kirocrew agent update oncall --backend claude
kirocrew agent update oncall --backend=
kirocrew agent delete oncall
```

`--backend` (on `create` and `update`) pins the agent harness the Bot's own
chat and its workers run on (`agents.<name>.acp_backend`), and `--backend=`
clears the pin so the Bot inherits the harness Settings names for Bots again.
It applies the same rule as the Bot's harness picker and refuses any other
harness. The command runs outside the gateway, so a harness the gateway has
found it cannot start on this machine is refused when the Bot's next session
starts, with the reason. Changing the harness re-checks the Bot's stored
model and worker model against it with the same offline checks `--model`
runs. A chat that is already running keeps its harness; the new pin applies
from the Bot's next new session.

`--model` (on `create` and `update`) sets the Bot's default model, and
`--model=` or `--model auto` clears it so the Bot inherits again;
`agent list` shows the pin, or `(inherit)`. The CLI refuses an id that is not
shaped like a model id, and a registry spelling kiro-cli does not serve (it
names the served one). It cannot check whether your account serves an id, since
that needs a running session; the crew editor in the dashboard does check.

Click the face on the Profile card to change the Bot's avatar there:
pick in the avatar builder, and **Apply** saves it, with no editor to open.

Each Bot has its own **Focus**, in the crew editor's Focus section: what the
Bot pays attention to and how it replies, in your words, up to 4,000
characters. It is added to the Bot's prompt as a description, not a rule, so
the Bot's permanent rules come first. With **Use this in place of the reply
style** on, the Bot replies the way its Focus says instead of the reply style
in Settings; your reply language still applies. Off, it uses the Settings
reply style like every other chat. Only you can write a Bot's Focus; empty
text removes it. (This section was called Soul before; what you saved there
is kept.)

Each Bot can also keep your **writing style**, in the crew editor's Writing style
section: a short description of how you write, up to 2,000 characters, and up to
three example lines you wrote, 40 to 280 characters each (put placeholders in
place of names, numbers and links). Nothing is read from your messages; you write
it yourself. With **Use my writing style** on, when the Bot drafts an email or a
message you will send under your own name, it passes the draft to its
`restyle_as_owner` tool, and you get the draft back in your style. The rewrite
runs in a separate step with no tools, which sends the description, the examples
and the draft to the model; the Bot sees only the rewritten text. Nothing checks
the names, numbers and links in the rewritten draft, so read it before it goes
out. It works only
in the Bot's own chat, on a message you sent there, while no channel is linked to
that chat, no Slack app or other channel server delivers to it, Bot Messaging does
not serve the Bot (its home channel's posts arrive in the Bot's chat, whichever chat
that is now), and no one
else wrote in the chat, on a Crew only you use, with Kiro Agent or Claude Code as the
harness. Who wrote is read from the names the gateway stamps on
the messages it has loaded, which after a restart are the newest 500, and from the
chat's saved list of the people who wrote in it, which keeps older writers too: the
rewrite is refused when either names anyone besides you or the list cannot be read.
Both count only your own identities as you, so a Tailscale login that
`dashboard.tailscale.allowed_logins` lets in is someone else unless it is this
computer's own Tailscale login. A message that came in through a channel
server carries no name and is not on that list, so messages a colleague
sent that way can stay in the chat after the server stops delivering to it; once a
server delivers to the chat again, the rewrite is refused again.
Anywhere else, the Bot keeps its own draft. Off, the description is kept and not used;
**Delete** removes it, and deleting the Bot removes it too. **Delete** is hidden while you have
unsaved changes, so it removes only the saved style you see, and **Discard changes**
drops those changes without touching the Bot's other settings. When it changed in another
tab or window after you opened it, Save and Delete change nothing and say so. After a
refused Save your text is kept: pressing Save again replaces the saved style with it, and
Discard changes shows the saved style instead, or nothing when the section could not read
it. After a refused Delete the section shows
what is saved. The delete keeps it only while
another Bot uses the same short name or the Bot list cannot be read whole, and
`kirocrew agent delete` then prints `Kept writing style`. Only the owner of the computer
the gateway runs on can see or change a Bot's writing style, and it is never
exported with the Bot. A relayed remote pane and a Shared Crew teammate's editor do
not show the section. A Bot's
chat that is already open picks up the switch change on its next turn.

Renaming changes only the name a Bot shows: its agent name, short name,
chat, schedules and memory stay where they are, and `--display-name=` goes
back to showing the agent name. A name another Bot already shows is
refused, as is one with line breaks or hidden characters. A Bot can also
take a new name itself: tell it in its own chat what to call it, and it renames
itself with the `update_self` tool, under the same rules. The same tool lets it
change its description and its ghost face when you ask it to ("wear a cap",
"describe yourself as the build watcher"): the change is applied at once and the
chat shows one line saying what changed, with an **Undo** that puts the old
value back. A name or description keeps an emoji newer than Kiro Crew's
Unicode version, as a conversation starter does, and the tool's answer names
each control character, joiner or bidi control taken out, by its code point.
The undo is yours alone; the Bot has no tool for it, and it
lasts as long as the gateway runs. A Bot wearing an uploaded picture or an
appearance pack keeps that face; only the crew editor changes those. It cannot
change another Bot, and nothing but a message you send in the dashboard
can make it change itself.

Everything else about a Bot stays yours to grant. In its own chat a
Bot can ask for a different model or reasoning effort (`set_model`), a
different approval mode for that chat (`set_approval_mode`), or a change to its
tools, MCP servers and skills (`request_capabilities`); each ask is a change
card with a button, and nothing changes until you press it. Its workspace,
memory store and template are not the Bot's to ask for.

When its worker needs a tool or a skill it does not have, the Bot looks up
what this gateway or the MCP registry offers and asks you for the addition on a
card. The card says where each server comes from and exactly which of its tools
would run without asking. Pressing it adds the server or skill to this
Bot's own settings only, not to your MCP config. A worker that is already
running is reloaded with it, keeping its conversation, as soon as it is idle;
adding one yourself in the Bot's advanced settings does the same.

Every Bot can ask for tools this way; there is no switch to turn on first.
Each tool still needs your approval on its own card, and you can always add
what its worker needs in its advanced settings instead.

### Conversation starters

A Bot's empty chat can offer up to four prompts as buttons, so a new person sees
what the Bot is for. Open the Bot's **Profile**, then **Settings**, and type
one prompt per line under **Conversation starters**. Pressing a button sends
that prompt as the first message. They show only while the chat has nothing in
it, and a Bot with none shows the empty chat as before.

Each starter is one line of at most 120 characters. A line that is blank, too
long, repeated, past the fourth, or shaped like a credential is left out, and
the rest are saved. A starter keeps any code point of the emoji blocks U+1F000
to U+1FAFF that Kiro Crew's Python does not know yet, so an emoji newer than its
Unicode version saves as typed. Whitespace such as a tab becomes a space. Any
other character a starter cannot keep, such as a control character, a zero-width
joiner, a bidi override or the tag characters of a flag such as Scotland's, is
taken out of its line, as it is from a display name. After the save the box
shows only the saved starters, and a note under **Save** says how many were
saved and lists each line that was left out with its reason. Each control
character, joiner or bidi control taken out is named there too, in its line's
entry, as an invisible character with its code point, such as U+202E, whether
the line was saved or left empty; any other character taken out goes without a
word. A line left out for another reason, a repeat included, is named by that
reason alone.
In `config.json` the same list is `agents.<name>.starters`, and a value there
that is not a list of text is ignored with a warning in the log. A Bot cannot
change its own starters, and a `.kirobot` file does not carry them.

### Its worker

A Bot hands longer work to a **worker** from its own thread: a session it
opens with `session_create`, which runs on the Bot's own memory and workspace with
the worker's built-in tools plus whatever that Bot's settings add. To see
what it can do, open the crew editor and choose **Abilities**. **Comes with**
lists what every worker has; you cannot change it. **Added to** lists what was
added to this Bot, and **Remove** takes one out. A new Bot starts with
nothing added. To add more, pick an agent under **Add abilities** on the same
page: it shows at once which connections, skills and auto-approvals would be
added and which the Bot already has, then **Add** writes them and says so.
Only what is missing is added and nothing already there is replaced. The
agent's hooks and permission rules come too, and the worker runs them on KAS;
an agent's allow for sub-agents or skills becomes the worker's auto-approval
for them. If the agent has its own instructions, they become the Bot's **behavior
directions**, which its worker follows after its built-in instructions. A Bot
has one set: adding another agent that has directions replaces them (the
preview says **Replaces current**), and **Remove** clears them. Later edits to that agent do not reach the
Bot. Nothing added can lift the worker past your security policy and
profile. **Add abilities** appears for a Bot that owns its own config.
What you add reaches only the worker, its permission rules included. The
Bot's own chat runs on an agent built from Kiro Crew's default agent, which
pre-approves Kiro Crew's own tools (sending messages, the browser, memory and
the rest), `web_fetch` and `web_search`, among others. On the Kiro CLI and KAS
those run there without asking whatever the Bot's **Permissions** mode;
[Security model](security-model.md#interactive-approval) lists them and how to
make them ask.

### Goals

A Bot's **Goals** tab (Profile card) holds what it works toward. Its
check-ins and Heartbeat are on its Schedules tab ([Proactive](#proactive)).

- **Goals.** As many as you like, each one paragraph, numbered and coloured on
  the tab. A new goal starts as a conversation: **Create a goal** (the last
  row of the list) explains in a few words how the Bot uses a goal and offers
  one button, **Tell {name} what to aim for**, which sends an opening message
  to its chat; the Bot asks what matters, writes the goal down and puts it on
  a card (`set_goal`) for you to confirm. Open an existing goal to edit or
  remove its text. The Bot is
  encouraged to keep the list short and to suggest merging goals that overlap;
  you decide.
- **Milestones.** Key results that show how far it is from its goals, one
  shared set, each showing the numbers of the goals it serves. The Bot
  works them out, links each to its goals, and proposes them on one card
  (`set_key_results`); after you confirm, it records readings itself
  (`key_result_progress`). A reading is a number or a short note of up to 120
  characters, and the tool's answer names each control character, joiner or
  bidi control taken out of it. A goal that cannot be measured has none. You can edit or remove
  any of them; a removal can be undone right after, readings included.

A goal or milestone saved on the tab names each control character, joiner or
bidi control the save took out, by its code point, and the answer to the Bot's
`set_goal` or `set_key_results` card names the ones its card's text left out.
- **Reports.** The newest weekly reports and monthly reviews, each linking its
  artifact. With none yet, a link to **Schedules** shows where to turn them on;
  the Check-ins card there links back here.
  When the monthly review finds the goal or its key results no longer fit the
  work, it puts a card in the chat proposing new ones; nothing changes until you
  press it, unless you turned on `self_apply` for it (below).

The goal is stored in the Bot's goal record,
`member-records/member-goals/<slug>.json` in Kiro Crew's data folder, apart
from its rules, with the same protection as its rules: nothing the Bot runs
can read or change that folder, so it changes the goal or its key results only
through a card you press. The one exception is yours to turn on: list `goal`
(new text for a goal it already has; a goal it adds stays a card) or
`key_results` (add, change or remove its milestones) in
`agents.<name>.self_apply` in `config.json`. Then, in one of the Bot's own
check-ins (the Heartbeat, or a daily, weekly or monthly check-in) that nobody
steered into, you included, that change is applied at once, written to the
security log first, and shown in its chat on a card, which offers Undo when
Crew could read the saved change back and save the card. Every other turn still
puts it on a card, and so does a goal or milestone change that would end or
thin an Undo of a removal you still have open: that one waits on a card for
you to press. The list is empty by default, any other entry is left out
with a warning, the Bot cannot change it, and an organisation policy can turn
it off (`capabilities.bot_self_apply`). That policy row is on by default, but
off in the LTS baseline: there the list alone does nothing, and every change
stays a card until a policy turns the row on. Undo of a card that added a goal is
refused while a milestone serves that goal; remove the goal on the Goals tab instead,
which keeps those links for its own Undo. A Bot made from chat on a **Create Bot** card starts with the
card's goal as its goal; its description stays empty until it or you write one.
What the Bot is working on right now is its task list on the Crew board,
not part of the goal.

Creating a Bot allocates its memory store for it, unless it takes over a
deleted Bot's kept memory (below). That store cannot later
be pointed somewhere else or shared with another Bot — `kirocrew agent
update --memory-store` refuses it — because a Bot's memory is its identity.
Deleting a Bot removes it, along with its picture and its goal check-ins. Its other
schedules are paused and stay on the Schedule page. A schedule cannot move to another Bot:
make a new one for that Bot, then delete the paused one. A reminder, a script and a command
need no Bot, so they stay on, and so does a schedule that runs an installed agent of the same
name. A wake-up the Bot set in its own chat comes as a notification with its text; one that
repeats does so once and then ends. The Bot's workspace, its memory and its past chats are
kept. A new Bot can take that
memory over: pick it under **Memory** in the New Bot dialog's **Advanced
settings**, and the new Bot owns that store and its past chats.

### Proactive

The first section of a Bot's **Schedules** tab (Profile card), **Proactive**,
holds what wakes the Bot on its own rather than a schedule you wrote. With no
goal set, its switches are off and it says **Set a goal to turn these on.**

- **Heartbeat.** The first switch, off by default and only available once a goal
  is set. While it is on,
  the Bot wakes in its own chat every 10 minutes, 30 minutes, hour (the
  default), 2 hours or 4 hours, looks for what it can move forward toward
  its goals,
  and does it. Under the interval, **Only between** limits the wakes to a
  window of whole hours (for example 08:00 to 20:00), in the zone the
  schedule runs in, so the Bot does not wake all night. The
  whole day is the default; the window does not cross midnight and has no
  weekdays, and it is set only here, not by the Bot's card. It works quietly: what it did shows on its **Dashboard** tab and
  its task list, and it writes in the chat only when it needs your decision,
  when something you asked for is done, or when something needs your attention
  now. When it has nothing to move, it ends the wake without a word. Anything
  it does write during a wake shows in the chat. A wake is skipped while the chat is busy or a monitor loop is running in it. Each run uses credits. The
  Bot can suggest turning it on with a card; only you can press it.
  A wake cannot reset the bot's conversation, because no person sent it. A long
  chat is still kept small: when it is over 200K tokens and idle for 5 minutes
  or more, its next turn starts on a new session with its newest messages, the
  same context cap a goal conductor has (`session.context_cap`, on by default).
  Its Focus, rules, goals, memory and schedules stay. To keep it smaller still,
  set **Summarize old messages at** under **Settings** on the bot's **Profile**
  tab.
- **Check-ins.** The card under the Heartbeat shows three tiles, each saying
  on or off and when it runs; tap them to open the **Check-ins** page with the
  three switches, each off by default and only available once a goal is set,
  sharing one time of day: **Daily Goal Reminder** (the Bot
  takes fresh readings, then carries on with its next task), **Weekly report** (on
  a weekday you pick) and **Monthly review** (on a day of the month you pick).
  The Daily Goal Reminder has no random delay after that time; the other two
  start up to an hour later. A check-in that finds the Bot busy is skipped, but one
  that comes due while you resume a paused Bot waits for the resumed work first.
  These check-ins do not appear on the Schedule page or in the Bot's list of
  schedules; the switches are their only control.
  The weekly report and the monthly review cover the readings and the tasks the
  Bot finished in the period, and are saved as reports under
  `Crewmates/<name>/Reports` in Artifacts, with a notification linking each.
  A report reads like a printed document: A4 pages with a header, numbered
  sections and a footer, the conclusion first, and charts drawn from the
  readings. To keep a PDF, choose **Download** in the report's **More actions**
  menu, open the file in your browser and print it.

## Memory

Each Bot reads and writes its own store, so what it learns from you stays
with it. Two Bots pointed at one store can read each other's files and
memory, and the crew manager says so on the field when that is the case.
[memory-and-learning.md](memory-and-learning.md) covers what a member's database
holds, what is injected at the start of a conversation, and how backup and
restore treat it.

A bot also has its own knowledge library for longer documents, which other bots'
knowledge searches leave out. The `knowledge.auto_add_documents` setting does not
cover it: a bot can add documents there even when that setting is off. See
[knowledge-library-how-it-works.md](knowledge-library-how-it-works.md).

To give another Bot some of what one Bot remembers, select memories in its
memory list or graph and press **Copy to…**, then pick the Bot. The gateway
copies them a group at a time with no page open, and picks up again after a
restart. The copy's row counts what was copied, what was already there and
what the other Bot kept as its own. **Undo** removes only the copies that are
still unchanged. A copy stops if the other Bot's memory is restored from a
backup or the Bot is deleted.

A chat can also offer a set of its memories to another Bot on a card (the
`memory.send` kind of `propose_change`, up to 100 rows). Every row starts
ticked; untick what should stay, then press **Send** to run the same copy. A row
edited after the card showed it is not copied. When the copy ends, the other
Bot is told once, with counts only. **Undo** is the copy's own.

## Three things called "crew"

| | What it is |
|---|---|
| Bot | A named assistant of yours: template + workspace + memory + model. Picking one runs work as that Bot, on its memory. |
| Agent template | A shared spec in `~/.kiro/agents/`. Picking a template runs it on your default Bot's workspace and memory and creates nothing new. The chat agent picker lists templates separately, under **Custom agents**, for exactly this reason. |
| Remote crew | Another Kiro Crew gateway this dashboard can reach, under **Settings → Remote Crew**. A different machine, not a different assistant. |

## Where you can pick a Bot

The same roster is offered wherever work starts: the agent picker in chat and on
the welcome screen, the schedule form, the Projects task runner, and an agent
channel. Kiro Crew remembers the Bot a session committed to across a
restart, so a Bot pick stays a Bot pick and does not decay into a bare
template.

A bot that owns its own config (the kind with **Add abilities**) hands work to
its worker only from its own thread on the **Bots** page. A chat that runs it
anywhere else (from the agent picker in chat or on the welcome screen, as a chat
folder's default agent, or in a channel bound to it, such as a Slack channel)
runs on its memory and workspace but has no worker and no sub-agents, so the bot
does that work in the chat itself. Abilities added to the bot are not available
there, because they reach only its worker. A scheduled turn runs on its worker,
so it cannot message other sessions; its result comes back to the bot's thread
as a worker report. That report is the run's delivery, so the result is not
also posted to your Slack DM; give the job a `channel` when it should post to
Slack too. To hand work to another session at a set time, have the
scheduled turn report back, and send the message from the bot's thread when
that report arrives.

From a Discord DM, `!bot` connects the conversation to the bot's own thread
instead of opening a new chat, so the bot keeps its worker there
([discord-integration.md](discord-integration.md)).

In Slack, send `!bot <name>` as a thread's first message to run that thread as
the Bot, as a channel bound to it does (`!bot off` goes back, unless the Bot keeps
its own memory;
[slack-integration.md](slack-integration.md)). Slack's other per-thread command,
`!ta <name>` (`!ta off` clears it), resolves the name against the agent spec
files in `~/.kiro/agents/`, not against your roster, so it picks a **template**.
A Bot whose name has no spec file of its own comes back as `Unknown agent`.

On Telegram, `/bots` lists your Bots, marked 🤖, and a pick runs that DM or
forum Topic as the Bot, as Slack's `!bot` does, so each Topic of one forum
can talk to its own Bot ([telegram-integration.md](telegram-integration.md)).

## Routing work to a Bot

This section is for an agent deciding where a task belongs. Two tools read the
same roster and answer different questions.

`select_crew` with no argument returns the roster: every Bot with non-empty
triggers except the configured `default_agent`, each with its triggers, plus that
`default_agent` name as a top-level field. A roster entry, a `route_crew` match
and an `unavailable` row also carry `display_name` when the Bot's dashboard
label differs from its key. Pass the key, not the label, to `crew=`. The omission is of that one configured
name, not of whoever is calling — a Bot with triggers can see itself in
the list, so check the name you picked against your own. You judge the fit.

`select_crew(crew="<name>")` binds one and returns its `bound` block —
`kiro_agent`, `workspace`, `memory_store`, `model` — and records the routing
decision in that Bot's activity log. The first three are resolved values,
so they name the template, the folder and the store the run will really use.
`model` is the Bot's configured pin verbatim, so an empty string there means
it pins nothing and the run inherits.

`route_crew(task="<the task>")` ranks the same triggers mechanically and returns
each match with a score, a description and a memory store, best first. Use it
when the same task should reach the same Bot every time; use the roster when
the task is prose and you intend to judge.

Acting on either answer means `spawn_run(crew="<name>")`. `crew=` is the only
argument that moves the run onto that Bot's memory store and template.
`agent=` names an installed agent template and nothing else: a name with no
template is refused outright, and a name that does resolve to one runs on the
memory the caller already has. So `agent="<a Bot name>"` never *selects*
that Bot's memory, it only inherits the caller's — from a default-crew
orchestrator that is the default store, which is how one Bot's work ends up
somewhere it does not belong.

### How triggers are matched

Triggers are comma-separated phrases. A phrase scores as the fraction of its own
words present in the task text, and a Bot scores as its best phrase, so a
specific multi-word phrase has to match more completely than a generic one-word
phrase to reach the same score. Chinese, Japanese, Thai, Lao, Khmer and Burmese
are written without spaces, so a trigger word in one of them matches anywhere
inside the task text:
`周报` matches "帮我总结一下这周的周报". A phrase prefixed with `!` is a negative: if all
of its words appear, that Bot is excluded whatever else it scored.
Negatives are applied after every positive, so the order you write them in
cannot change the outcome. Anything below a 0.7 overlap is not a match at all,
and ties keep the order the Bots appear in your config. Case is ignored,
except in a phrase prefixed with `=`, which must appear exactly as written:
`=Excel` fires on "Excel" but not on "excel".

The same matcher picks [skills](skills.md), so "this phrasing matches" means one
thing across the product.

### When not to route

- **No match.** When `route_crew` returns nothing in either `matches` or
  `unavailable`, no Bot claims the task: handle it on the default crew
  rather than picking the least-bad row.
- **A weak match.** The roster's own guidance is to select only on a clear,
  specific, high-confidence match. One shared word is not one.
- **No triggers.** A Bot with empty triggers is never picked
  automatically: it is omitted from the roster and never ranked. It can still be
  delegated to by name with `spawn_run(crew=...)`. Triggers steer automatic
  routing only; there is no separate "accept delegated tasks" switch.
- **Memory unavailable.** A Bot whose memory binding cannot be resolved
  comes back under `unavailable` with a reason. Report the refusal; running it on
  the default store instead is the one substitution never to make.

An unknown name returns an error listing the Bots that do exist. Binding is
a decision, not an obligation — it records intent and changes nothing until you
spawn.

## Related

- [agents.md](agents.md) — agent templates, switching agents, mapping skills
- [agent-spec-fields.md](agent-spec-fields.md) — every field in an agent spec
- [memory-and-learning.md](memory-and-learning.md) — what a Bot remembers
- [subagents.md](subagents.md) — `spawn_run` and parallel background work
- [cron-and-scheduling.md](cron-and-scheduling.md) — giving a Bot a schedule
