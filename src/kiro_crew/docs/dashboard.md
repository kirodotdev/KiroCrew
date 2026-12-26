# Web Dashboard

The dashboard is a React SPA at `http://localhost:5476` (or your configured URL). It provides chat, configuration, scheduled jobs, agent capabilities, and system/developer views.

## Accessing the Dashboard

- **Local**: open the dashboard URL after authenticating through a dashboard link; loopback requests are not exempt from token authentication.
- **SSH tunnel**: `ssh -NL 5476:localhost:5476 <host>` then open localhost:5476.
- **Remote**: type `!dashboard` in Slack to get an HMAC-SHA256-signed sign-in link. The link is valid for 5 minutes and establishes a session cookie for up to 20 hours.
- **Link expiry**: a `?token=` link is accepted for 5 minutes. A browser that already holds a valid session cookie stays signed in when it opens an older link, because the cookie is the current credential. A browser with no session gets the session-expired message instead; run `kirocrew token` for a fresh link.
- **Custom domain**: after `kirocrew setup`, optionally use `http://kirocrew.localhost:5476`.
- **Custom URL**: set `dashboard.url` in config.json for non-localhost access.

### Remote Access Troubleshooting

If the dashboard doesn't load after setup:

1. Confirm the gateway is running: `kirocrew status`.
2. Test the API: `curl http://localhost:5476/api/status`.
3. Check for port conflicts: `lsof -i :5476`.
4. On remote dev desktops, you must use an SSH tunnel — the dashboard binds to localhost by default.
5. Run `kirocrew gateway -vv` for debug output.

## Pages

### Chat (`/chat`)

Multi-session parallel chat with full Markdown rendering, syntax-highlighted code blocks, Mermaid diagrams, PlantUML diagrams (drawn when the gateway host has PlantUML 1.2023.9 or later as a `plantuml` command on `PATH`; otherwise the fence stays a code block), and clickable file paths. A confirmed local file link in an agent reply opens that file in the chat side panel; a `:line` suffix opens the file at that line instead of navigating the browser back to Chat. Right-click such a link for the same menu a clickable path has: it starts with the full path the link points at, then offers opening it in the side panel or the editor, opening it with the default app, showing it in the file manager and copying the path. A link that leaves the dashboard (a web page, or an editor or mail link) always goes where it points: when its text is a file path (a repo file linked to its GitHub page, say), clicking it opens the link, not the local file, and the path is not turned into a clickable path chip. Resting the pointer on a web or email link for a moment, or moving to it with Tab, shows the link's full address beside it, so you can check where it goes before opening it. A reply can also offer a file it wrote as a one-click **Open file** chip under the reply, with a hidden `<!-- kirocrew:open-file path="/abs/path" -->` marker (absolute paths only). The chip opens nothing by itself: a click opens the file in the side panel exactly as clicking its path does. To get one after each note, ask your agent (for example in its instructions) to add the marker for the files it writes.

- **Multiple tabs**: each tab runs its own agent session in parallel.
- **Agent selection**: pick an agent before starting a chat, or switch mid-session.
- **Session history**: closed sessions appear under **Older Sessions**, the collapsible footer at the bottom of the Sessions list on the left. Click the footer to expand it.
- **Resume**: click a session under Older Sessions to restore the full conversation.
- **Undo a close**: when you close a session yourself (its tab or sidebar close button, Cmd/Ctrl+W, or a session menu), a **Session closed.** notice offers **Undo** for 8 seconds, longer while your pointer or focus is on it. Undo reopens that session the way Cmd/Ctrl+Shift+T does, which reopens your most recently closed sessions one at a time. Sessions closed for you (a bulk cleanup, an app ending its session) show no notice.
- **Notifications**: click a notification to view it in the main pane.
- **Auto-titles**: sessions get auto-generated titles after a few turns.
- **Rename a session**: choose **Title** → **Rename** from a sidebar row's `⋮` menu (or right-click the row), double-click the bold title in the row, or click the title in the session header. A name you set is kept: background title refreshes skip it, and only **Regenerate title** replaces it. The agent can also rename its own session when you ask it to, or when your own instructions say how sessions should be named; background refreshes skip that name too, and the agent never replaces a name you set yourself. **Regenerate title** sits on the session header (on hover) and under **Title** in a sidebar row's `⋮` menu, so a stale name can be refreshed without opening the session.
- **Edit & resend**: edit and resend previous user messages with history preserved. From an empty composer, ⌘↑ (macOS) or Ctrl+↑ opens the last user message for editing.
- **Fork session**: fork a session into a new tab with full context carried over. On a sidebar row, choose **Fork chat** from its `⋮` menu or its right-click menu, or click the fork button that shows when you hover the row. The original session shows a "Forked into" line under the message the fork was made at, linking to the new session.
- **Show or hide the side panel from the list**: on a desktop layout, clicking the row of the chat that is already open shows or hides its side panel, the same as ⌘\ (macOS) or Ctrl+\. A double-click on the title still renames the chat, and in Split View the click does nothing extra.
- **Regenerate replies**: regenerate assistant replies with variant history navigation.
- **Mark one reply as unread**: a finished agent reply's More menu and right-click menu have **Mark unread from here**, right after **Pin message**. It puts an Unread mark under that reply and lights the chat's unread dot. When you come back to the chat from another chat, it opens at the marked reply and clears the mark. The mark stays in this browser tab, as its **Only in this tab** tip says; nothing is sent to the gateway.
- **Search selected text with Google**: select text in a message and right-click it. When Kiro Crew's own message menu opens (a reply that offers **Quote**), it adds **Search with Google**, which opens a Google search for the selection in a new tab. The item is hidden when nothing in the message is selected. Where Kiro Crew's menu does not open (a streaming reply, or a finished one with no Quote), the browser's own menu opens instead: whether it has a web search depends on the browser, and the desktop app's menu has none (it offers Copy and, on macOS, Look Up). Touch devices never show this menu.
- **Prompt history**: in an empty composer, ↑/↓ arrow keys navigate through previous prompts. Once the composer holds a draft (text or a paste chip), ↑ only moves the caret. To keep the arrow keys for moving the cursor only, turn off **Recall Sent Messages with Arrow Keys** under Settings → Chat → Composer.
- **Prompt stash**: ⌘S (macOS) or Ctrl+S with a draft in the composer sets it aside and clears the composer; staged files and images go with it. In an empty composer the same key brings the only stashed draft back, or opens a list when there are several (↑/↓ move, Enter restores, Delete or Backspace discards, Esc closes). The **+** menu has **Stash draft** and **Restore stashed draft** too, on every device. Each chat keeps up to 10 stashed drafts in this browser, and they survive a reload.
- **Tool purpose pills**: tool call labels show purpose text, persisted across reloads.
- **MCP servers still connecting**: while any of a chat's MCP servers is still connecting, a small pill above the message box shows a ring with one segment per server and "N / M MCP" beside it; a segment lights as its server connects. N is the connected servers and M the connected plus the connecting ones. Click the pill to list the servers still connecting. When every server it waited for has connected, the ring shows full for a moment and the pill goes away by itself; if one of them fails instead, the pill goes away without the full ring. Servers that are not loading (failed, waiting for a sign-in, switched off, left out by policy) are not in the pill; the MCP view of the chat's session options lists them with their errors. A server's tools appear in the chat as it connects. The pill is not shown in a Bot's chat, and it shows nothing on an agent harness that does not report which servers are connecting.
- **Batch tool rejection**: reject multiple pending tool approvals at once.
- **Cancel queued messages**: cancel button for messages waiting in the queue. With two or more queued, the collapsed stack also has a Discard all button that cancels every queued message that can still be cancelled after a confirm, without putting any of their text back in the composer. A message already in the conversation is left out and still runs, and a line above the stack says how many could not be discarded when a cancel fails.
- **Edit queued messages**: edit a message waiting in the queue in place before it runs (order preserved); automatic recovery entries stay immutable so their delivery receipts remain bound to the original message.
- **iOS-style queue stack**: queued messages displayed as a visual stack.
- **Streaming transcription**: live speech-to-text partials via WebSocket.
- **Weighted content search**: session content search with weighted ranking.
- **Search all chats**: ⌘⇧F (macOS) or Ctrl+Shift+F searches every chat, with filters for the Bot, the speaker and a date range. Enter or a click opens the chat at that message. A hit's **Copy link** button copies the same link a message's **Copy link to message** gives, without opening the chat. Opening that link later when the chat is closed shows a notice whose **Resume** reopens the chat at the linked message.
- **Memory mode**: per-session choice — persistent (default), incognito (blocks learn_add), or temporary (no memory consolidation).
- **Merge queued messages**: optionally merge queued messages into a single prompt.
- **Cooperative stop**: soft-stop sends cancel first, falls back to hard kill after budget (preserves session state).
- **Turn time limit per session**: a turn stops when it reaches the turn time limit, **Turn Time Limit** under Settings → Chat → Advanced (4 hours by default). To give one session a different limit, open its session menu (the `⋮` on its sidebar row, or right-click the row) and pick a value under **Turn time limit**. The card a stopped turn leaves has the same choice under **Change turn time limit** → **This session**, beside the link to the Settings field for all sessions. The limit applies from the session's next turn, other sessions keep the Settings value, and **Same as all sessions** returns the session to it. The card says which limit stopped the turn and where to change it.
- **Continue after a usage limit**: when a turn stops on a usage limit that names when it resets, the error card shows that time and offers **Continue automatically after <time>** beside **Resume**. Pressing it asks the gateway to continue the chat once, a minute after the reset; the card then names the instant the gateway will continue (the reset plus a minute) and offers **Cancel automatic continue**, which stays until the wait ends. Cancel works until the chat has started continuing; pressed later (the gateway remembers a started continue for five minutes), the card says the continue had already started. Nothing is scheduled until you press the button. Sending a message in the chat, or restarting the gateway, ends the wait (after a restart the card offers the button again).
- **Tool input preview**: expandable tool input display in approval cards.
- **Typing over an approval card**: sending a message while a tool approval card is open rejects the card, or cancels an open MCP question card, and your message reaches the agent in the same turn. Teammates', apps' and automations' messages leave the card open.
- **File upload**: on desktop, use **Upload file** from the `+` menu or drop a file into Chat. On a phone or other touch device, tap `+`, then **Photo or file** to open the phone's own picker (photo library, camera, files). Both paths accept images and regular files such as `.zip`, `.csv`, and `.docx`, plus saved web pages (`.html`, `.htm`), email files (`.eml`, `.msg`), meeting transcripts and subtitles (`.vtt`, `.srt`) and `.tgz` archives. A `.tgz` whose bytes are not gzip is refused.
- **Folder management**: create, rename, and organize sessions into sidebar folders with indent borders.
- **Close all sessions in a folder**: a folder's `⋮` menu has **Close all sessions** directly above **Delete folder**. It always opens a panel that lists the open sessions in the folder and its sub-folders, even when they are all idle; press **Close all sessions** there to close them. Each closed session moves to **Older Sessions** and can be reopened, and no folder is deleted. If a session stays open, the panel stays up and says so. The list is the sessions the sidebar already shows, so a session filed since the sidebar last loaded is not closed.
- **Per-channel session folders**: optional, off by default — every messaging channel's settings panel can file conversations that start there into a named sidebar folder, marked with the channel's brand mark. Config key: `<channel>.session_folder` ("" = off). The folder is created when the setting is saved, so the surfacing path only ever reads the folder store; a configured folder that no longer exists (config.json hand-edited, or the folder deleted) leaves conversations unfiled until the next save recreates it. Filing applies as each conversation is first surfaced; a session moved by hand afterwards stays where it was put.
- **Session colors**: per-session color picker for visual organization. The last custom color you give a session while its color menu is open joins a row of recent colors under the palette when the menu closes, so one click puts it on another session. The row keeps the eight most recently used, in this browser. A new chat you start in a folder that has a color starts in that color, ahead of the default color for new sessions and the agent's session color; you can still recolor it.

#### Tags

Tags are labels you put on sessions. Every session shares one list of tags, so a change to a tag shows wherever that tag appears.

- **Assign tags to a session**: choose **Tags…** from the session's `⋮` menu (on its sidebar row, or right-click the row) or from the chat header menu. **Assign tags** opens with its search box ready for typing, and typing narrows the list to the tags whose names contain the text. Click a tag to add it to the session, and click it again to remove it. From the keyboard, the Up and Down arrows move the highlight through the list, and Enter adds or removes the tag you moved to. Moving the mouse over a row also moves the highlight to it. While you type, the highlight goes to the tag whose full name you typed, or else to the first tag whose name contains the text, and it skips tags the session already has. Enter then adds that tag and clears the search. If you type the full name of a tag the session already has, nothing is highlighted and Enter does nothing. Enter removes a tag only after you move the highlight to it.
- **Create a tag**: in **Assign tags**, type a name no tag has. The list shows a **Create “…”** row with that name at the top. If no tag name contains the text, or the session already has every tag whose name contains it, that row is highlighted, and Enter creates the tag and adds it to the session. Otherwise the first of those tags that the session does not have is highlighted. To create the tag, press Up until the **Create “…”** row is highlighted, then press Enter. A click on that row also creates the tag. You can also type a name in the **New tag…** box at the bottom of the **Manage tags…** panel and press Enter. A new tag gets the default gray color; change it afterwards in **Manage tags…**.
- **Manage tags**: open the `⋮` (**More options**) menu at the top of the Sessions list and choose **Manage tags…**. Each row in the panel is one tag:
  - **Recolor**: click the color square at the start of the row, then pick a color from the palette that opens below the row. Picking a color saves it, and Escape closes the palette without a change.
  - **Rename**: click the tag's name and type. Enter or clicking away saves the new name, and Escape puts the old one back. An empty name is not saved.
  - **Status tag**: click the ⚡ to flag the tag as a status tag, and click it again to make it a regular tag. A status tag marks a workflow state, such as the one a board column filters on, so a session normally carries one at a time. The ⚡ of a regular tag shows when you hover the row or move to it with Tab, and on a device without hover it is always shown while it can be used.
  - **Delete**: hover the row (or move to it with Tab) and click the ✕ at its end. The dashboard asks you to confirm first. Deleting a tag removes it from every session, folder and board column that has it. On a device without hover, such as a phone, the ✕ is always shown.
  - **Agent permissions**: below each tag, choose **Human only**, **Agent: add only** or **Agent: add & remove** to set whether agents may put the tag on sessions or take it off. An older tag shows **Set up agent permissions** instead; press it before choosing a permission or flagging the tag as a status tag.

A board column's **Filter & manage tags** view lists the same tags. There you can rename and delete a tag, but clicking its color square adds it to or removes it from the column's filter rather than recoloring it. Agents work with tags through their own tag tools, described in [Session control](session-control.md#tags); those tools cannot delete a tag.

### Settings (`/settings/*`)

Settings uses tabbed panels for Kiro account, General (language, the top bar, the command bar, the desktop window, and Import / Export), Usage (sessions and messages; the WakaTime report opens here from Settings → Secrets), Agent Harness, Chat, Display, Voice, Notifications, Shortcuts, Skills, Memory, Messaging Channels, Browser, Computer Use, Webhooks, Remote Crew, People, Privacy, Security, Connections, Secrets, Session Environments, Developer, and About (which also holds the release notes). Kiro account shows when the build offers Kiro sign-in or has a credit reading; Session Environments shows only with its feature preview on; People shows only while the gateway runs the Shared Crew preview. Display opens on Appearance (the theme, light or dark, Translucent panels, zoom and font), then Sidebar, Terminal and Remote editor. Session colors sit at the foot of Chat > Sessions, which the sessions list's ⋯ menu also opens. About starts with the gateway's health. `/overview` redirects to `/settings/about`, and the old Overview, Import / Export and Display page addresses forward to where those settings now are.

#### Mouse haptics

A Logitech MX Master 4 can buzz whenever a notification sound plays, which helps when the computer is muted. The dashboard sends each alert to the Kiro Crew plugin for Logi Options+, and Options+ plays the vibration. The dashboard needs no access to the mouse and no Input Monitoring permission. <!-- wokeignore:rule=master -->

1. Build the plugin file, `KiroCrew.lplug4`. Until it is in the Logi Marketplace, it is built from a checkout of the Kiro Crew repository. Install the .NET 8 SDK and Logitech's packaging tool with `dotnet tool install --global LogiPluginTool --version 6.1.4.22672`. If Logi Plugin Service is not installed, create `packages/kirocrew-logi-plugin/lib/` and copy `PluginApi.dll` into it from `~/.dotnet/tools/.store/logiplugintool/6.1.4.22672/logiplugintool/6.1.4.22672/tools/net8.0/any/`. Then, in `packages/kirocrew-logi-plugin`, run `dotnet build src/KiroCrewPlugin.csproj -c Release` and `logiplugintool pack ./bin/Release ./KiroCrew.lplug4`.
2. In Logi Options+, open MX Master 4 → Haptic feedback → Install and uninstall plugins. <!-- wokeignore:rule=master -->
3. With that page showing, open `KiroCrew.lplug4`. Opening the file from any other Options+ page does nothing.
4. In Kiro Crew, open Settings → Notifications → Sound and turn on **Logitech mouse haptics**. The switch starts off, and it needs **Play sound on new notifications** on. Under it, the line says "Plugin connected".

Choose the vibration for each kind of alert in Options+, under Haptic feedback: a finished conversation, a question, an approval or a turn that stopped on an error, and every other notification. The **Play sound on new notifications** switch and the categories set to Silent apply to the buzz too. The volume does not, so at 0% you feel alerts without hearing them. Haptics work only when the dashboard is open at `localhost` or `127.0.0.1` on the computer running Options+, which includes the desktop app. Turn **Logitech mouse haptics** off to stop the buzz without uninstalling the plugin.

### Customize (`/capabilities`)

Tabbed management for Bots, custom agents, MCP connections, skills, the knowledge library, steering, hooks, prompts, and workflow libraries. `/agents`, `/connections` and `/knowledge` redirect here.

### Schedule (`/schedule`)

Create and manage cron jobs, organize them in folders, and switch between list, calendar, and execution views.

### Developer (`/settings/developer`)

**Settings → Developer** lists its pages beside the content: Feature Previews first, then the developer views for logs, system metrics, telemetry, storage, configuration, debug tools, and the session archive (`/settings/developer/<page>`, e.g. `/settings/developer/system`). Every page is always listed, except Debug tools, which an LTS build hides. An old `/developer?tab=<page>` link redirects to the same page here, `/developer?tab=agent-backend` forwards to **Settings → Agent Harness**, and the old memory graph page (`/settings/developer/memory`) opens the Graph tab of **Settings → Memory**. MCP Management is no longer a Developer page: `/developer?tab=mcp-pool` and `/settings/developer/mcp-pool` redirect to **MCP Servers**, where it sits at the top, above the Servers and Sharing views.

**Telemetry → Spend** ranks sessions by what they cost. When a session made commits or opened pull requests, its row also shows what it delivered: commits, lines added and removed, pull requests, how many are merged, and the session's spend per merged pull request. The gateway reads these from the session's own transcript for the 50 costliest sessions in the window, and counts a commit only when git printed its summary line for it, so a quiet commit (`git commit -q`) is not counted, and a pull request only when its link was printed, so amended commits and commits whose output was mixed with other text are missed and the figures are minimums. A commit preview (`git commit --dry-run` and the formats that imply it) is not a commit, and an incognito or temporary session gives no figures. A pull request the gateway has not looked up yet is not counted as merged; a `≥` before the merged count means more may be merged. A session with nothing found shows `—`, not zero. The tab also lists up to two recommendations, each with the share of the window's spend it applies to: turns above 600K tokens of context, and the model that costs the most per turn when a model at most half its price per turn was also used (each model needs at least 5 recorded turns). A recommendation that applies to less than 10% of the spend is not listed. Once a session with spend sits in a sidebar folder, the tab also shows **Credits by folder** (**Cost by folder** for a dollar-billed window): spend by the folder each session is in now. Each row counts only sessions filed directly in that folder, not in its subfolders. A session in no folder, or whose folder can't be read, counts as **Unfiled**, and so do sessions past the number the view tracks.

### Logs (`/logs`)

Live gateway log stream with level selection, filtering, wrapping, ordering, and tail controls.

### Hooks (`/hooks`)

Create, edit, test, enable, and delete chat lifecycle hooks; provider hooks are displayed read-only when supported.

### Apps (`/apps`)

Browse discoverable apps, manage the installed-app library, and open app detail or migration views.

### Other shipped routes

`/knowledge` redirects to the Knowledge Library at `/capabilities?tab=knowledge`, `/notifications` opens notifications, `/artifacts` opens artifact management, and `/deploy` opens artifact deployment. Built-in app routes are registered dynamically.

## Real-Time Updates

The dashboard uses a single WebSocket connection for all real-time events: chat streaming, status updates, notifications, slot changes, and log streaming. Reconnects automatically with exponential backoff — no page reload needed.

## Terminal

Terminal tabs in the chat side panel host a real shell (PTY) bound to the chat's working directory. Each session has its own WebSocket at `/api/ws/terminal/{sessionId}`. Binary frames carry raw PTY I/O; JSON text frames carry control messages:

| Frame | Direction | Payload | Meaning |
|---|---|---|---|
| `resize` | client → server | `{cols, rows}` | Viewport size change |
| `title` | server → client | `{text}` | Live tab title: foreground command name while one runs, else the shell cwd basename (polled ~1/s, pushed on change) |
| `cwd` | server → client | `{path}` | The shell's full live working directory (same poll, pushed on change) |
| `size` | server → client | `{cols, rows}` | The PTY's size, sent right before a reconnect replays the saved output; a tab that cannot measure itself yet (still opening, or hidden) resizes to it so the replay is drawn at that size |
| `error` | server → client | `{message, code?}` | Session-level failure. `code: "displaced"` marks the one frame sent to a socket a newer connection has just replaced |
| `pong` | server → client | — | Keepalive reply |

Terminal routes are available only to the dashboard owner. When another window
belonging to that owner reconnects to the same terminal session, the newest
connection becomes its input and resize owner. The displaced connection can no
longer write to or resize the PTY; the server sends it one `error` frame
(`code: "displaced"`, `Another connection owns this terminal session`) and
closes that displaced WebSocket with bounded cleanup. The displaced window does
not redial on its own — an automatic redial would take the terminal straight
back and the two windows would displace each other in a loop — so it shows a
neutral banner reading "Another window took over this terminal" whose button reads "Use terminal here" (it takes the PTY back from the other window, which then parks the same way), and waits for
that button; network and tab-focus revives leave a displaced session
parked. Live `title`, `cwd` and `pong` frames are delivered only to the current
owner, and a frame that could not be delivered is retried on the next change
rather than marked sent. A reconnect that cannot replay current output or
receive its ready frame leaves the existing owner in place and also closes the
failed candidate without waiting indefinitely on its transport; a reconnect
with no live owner (a reload) always converges, even while the shell is
streaming output continuously.

**Detached shells.** A shell keeps running while no browser is attached, through
a reload, a dropped network or a sleeping laptop, and the next connection
reattaches to it. Once it has been detached for `dashboard.terminal.orphan_timeout_s`
seconds (default `43200`, 12 hours; values below `60` count as `60`), the gateway
ends the shell and every process it started, logs a warning, records a
`terminal.session.reap` security event and posts a "Terminal closed" bell note.
Shells that expire in the same sweep share one note that counts them.
When a new terminal would exceed `dashboard.terminal.max_sessions`, the shell
that has had no browser attached the longest (at least a minute) is ended the
same way to make room, so shells left behind on another device cannot block new
terminals. With no such shell the new one is refused with an `error` frame
(`code: "terminal_max_sessions"`); its tab says the server is at its limit,
and offers Reconnect for after you close another terminal. The dashboard sets no tab count of its own. A gateway restart also ends every shell. Run work that must outlive either inside
`tmux` or `screen`.

**Selection toolbar.** Highlighting text in a terminal shows a floating toolbar with **Send to chat** and **Copy**. Send to chat appends the selection to the chat composer draft (never overwrites the draft, never auto-sends), annotated with a `Terminal output (path):` header — using the live `cwd` value when the backend has reported one, else the terminal's spawn directory — and wrapped in a code fence so the agent reads it as literal output. Copy places the raw selection on the clipboard. The toolbar stays where it is while you use it, and steps aside when the browser's own menu opens on a right-click.

**Copy all output.** The dock's **More actions** menu has **Copy all output**, which puts the active terminal's whole scrollback on the clipboard (while a full-screen program such as `vim` or `less` runs, its screen) and confirms with a "Copied from terminal" note in the pane.

**Ctrl+C and Ctrl+V.** On Windows and Linux the terminal sends Ctrl+C to the shell as an interrupt and Ctrl+V as a raw `^V`, so copy and paste use Ctrl+Shift+C and Ctrl+Shift+V. To use the plain keys, turn on **Ctrl+C and Ctrl+V copy and paste** under Settings → Display → Terminal (off by default, saved per browser, not shown on macOS). With it on, Ctrl+C copies and clears a selection and still stops the running command when nothing is selected, and Ctrl+V pastes instead of reaching the shell.

**Touch key bar.** On a phone or tablet (only on a touch device), a key bar under the terminal adds the keys a touch keyboard lacks: `esc`, `tab`, the four arrows, `ctrl-c`, **Select**, **Copy** and **Paste**. Its `ctrl` key is sticky: tap it and its label reads `ctrl +`, and the next character you type goes to the shell as a Ctrl chord (letters, `@ [ \ ] ^ _` and space). Tapping one of the bar's arrows instead sends Ctrl+arrow; an arrow key on a physical keyboard is sent plain and keeps the latch. The latch clears once used; tap `ctrl` again to cancel it.

**Close all terminals.** With two or more terminals open in the dock, its **More actions** menu lists them, then the panel's actions, then **Close all terminals**, which closes every one after a single confirmation.

**Credential redaction.** The terminal shows exactly what your shell wrote. The live stream is not scanned, so a token you printed on purpose (`gh auth token`), a device-code login or presigned URL you are mid-flow on, and high-entropy build output such as an npm `integrity sha512-…` line all render as themselves. Nothing is gained by hiding them here: this panel is your own interactive shell, and anything that could read it could read the terminal app next to it.

The scan runs where the output actually leaves your machine's screen: the selection hand-off above, and the Run in terminal report below, the two paths by which terminal output reaches the agent. That re-scan is unconditional, has no setting to disable it, and reads the whole contiguous selection rather than one 4096-byte read at a time, so a credential split across a read boundary cannot slip past it.

**Run in terminal.** Running a command from a chat in a terminal (a Bot's shell block, a run-it-yourself card, or a `!` command typed in the message box) opens a new terminal tab and types the command you confirmed into it. Kiro Crew then watches that one tab until the command ends or the tab closes, for up to a day, and sends the chat what it printed (up to your first key if you type into the tab, so the answer to a prompt and what follows it are not sent): the last 200 lines and at most 16,384 characters of output from the command on, with escape sequences, the command's echo and the prompts dropped, credentials and exfiltration links scrubbed, and fenced as data. It names the exit code when the shell reports one or the command exits the shell. The terminal's own Bash reports it for every command: Kiro Crew adds one line to that shell's `PROMPT_COMMAND`, in memory only, and changes none of your files. Any other shell does when it writes an OSC 133 mark. When the command ends the agent continues by itself, with no message from you. In Bash that holds for loops, `$(...)`, `read` and blocks of several lines too (in Bash older than 5.1, as on macOS, not for a loop spread over several lines). A command that leaves work behind (`cmd &`, `make > >(tee log)`) starts no turn by itself: its output goes with your next message. It waits for a running turn to finish, commands that end together share one turn, and a message you send first carries the output instead. The turn uses the chat's own approval mode, and nothing a command prints approves anything. A command still running after 120 seconds is noted for the chat's next turn, and the agent continues when it really ends. After you press Stop, at a usage limit, or when you close the tab before the command ends, no turn starts: the chat says the output goes with your next message. A Bot's own chat gets it as the note on what you did, once the chat is idle; there it comes once, when the command ends, after 120 seconds or at your first key. When that chat's queue for these reports is full, or the credential check refuses the report, nothing is queued and the chat shows a notice asking you to paste the output yourself if the agent needs it. On Windows or in a Session Environment tab, nothing is read: a Bot's own chat then gets only a note that a shell block or run-it-yourself card ran, and any other chat says the agent cannot see the output, as it does for a command that was copied or did not run.

## Focus Mode

Focus mode hides the top bar and the nav rail; they come back while the pointer is at the window edge. Turn it on or off with **⌥⇧M** (**Alt+Shift+M**; Settings → Shortcuts → **Toggle focus mode** changes the key) or the **Focus mode** button in the top bar. The button is not drawn, and focus mode is not offered, in the phone layout (a window under 768 px wide) or when the main pointer is coarse or cannot hover (a phone or tablet used by touch), since nothing could bring the hidden bars back. A touchscreen laptop driven by its trackpad or mouse still gets it.

**Start in Focus Mode** (Settings → General → Controls, `dashboard.focus_mode_default`, off by default) turns focus mode on once when a dashboard window loads; a change applies from the next load. The shortcut and the button still turn it off until the next reload. It does nothing where focus mode is not offered (above), in a pop-out window, or in a pane embedded in another window, and it does not override a toggle you made before the setting was read.

## Dark/Light Theme

Toggle via the theme button in the topbar. Persists across sessions.

## Self-Update

The topbar shows the current version. When a newer version is available, a badge appears. Click to view the changelog and update with one click.
