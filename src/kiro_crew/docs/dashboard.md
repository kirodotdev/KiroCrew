# Web Dashboard

The dashboard is a React SPA at `http://localhost:5476` (or your configured URL). It provides chat, configuration, scheduled jobs, agent capabilities, and system/developer views.

## Accessing the Dashboard

- **Local**: open the dashboard URL after authenticating through a dashboard link; loopback requests are not exempt from token authentication.
- **SSH tunnel**: `ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:5476:127.0.0.1:5476 -L "[::1]:5476:127.0.0.1:5476" <host>` then open localhost:5476. If ssh says a port is in use, free it before you open any link. On a computer with no IPv6, leave out the `[::1]` part. These commands reach a gateway on `127.0.0.1`. If it holds only `[::1]`, use the command `kirocrew doctor` prints on that host.
- **Remote**: type `!dashboard` in Slack to get an HMAC-SHA256-signed sign-in link. The link is valid for 5 minutes and establishes a session cookie for up to 20 hours.
- **Link expiry**: a `?token=` link is accepted for 5 minutes. A browser that already holds a valid session cookie stays signed in when it opens an older link, because the cookie is the current credential. A browser with no session gets the session-expired message instead; run `kirocrew token` for a fresh link.
- **Custom domain**: after `kirocrew setup`, optionally use `http://kirocrew.localhost:5476`.
- **Custom URL**: set `dashboard.url` in config.json for non-localhost access.

### Remote Access Troubleshooting

If the dashboard doesn't load after setup:

1. Confirm the gateway is running: `kirocrew status`.
2. Test the API at your gateway's own address and port. With the default ones: `curl http://localhost:5476/api/health`.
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
- **Fork session**: fork a session into a new tab with full context carried over. On a sidebar row, choose **Fork chat** from its `⋮` menu or its right-click menu, or click the fork button that shows when you hover the row. The original session shows a "Forked into" line under the message the fork was made at, linking to the new session. When the session runs on this computer and its project folder is the top folder of a git repository, a reply's **More** menu also offers **Fork into a new folder**: the new session opens in a fresh copy of the project, a git worktree in a new folder next to it, on a new branch made from the last commit, so the project needs at least one commit. Changes not yet committed stay in the original folder, and deleting the fork keeps the copy; remove it with `git worktree remove <folder>` when you are done.
- **Show or hide the side panel from the list**: on a desktop layout, clicking the row of the chat that is already open shows or hides its side panel, the same as ⌘\ (macOS) or Ctrl+\. A double-click on the title still renames the chat, and in Split View the click does nothing extra.
- **Regenerate replies**: regenerate assistant replies with variant history navigation.
- **Mark one reply as unread**: a finished agent reply's More menu and right-click menu have **Mark unread from here**, right after **Pin message**. It puts an Unread mark under that reply and lights the chat's unread dot. When you come back to the chat from another chat, it opens at the marked reply and clears the mark. The mark stays in this browser tab, as its **Only in this tab** tip says; nothing is sent to the gateway.
- **Search selected text with Google**: select text in a message and right-click it. When Kiro Crew's own message menu opens (a reply that offers **Quote**), it adds **Search with Google**, which opens a Google search for the selection in a new tab. The item is hidden when nothing in the message is selected. Where Kiro Crew's menu does not open (a streaming reply, or a finished one with no Quote), the browser's own menu opens instead: whether it has a web search depends on the browser, and the desktop app's menu has none (it offers Copy and, on macOS, Look Up). Touch devices never show this menu.
- **Prompt history**: in an empty composer, ↑/↓ arrow keys navigate through previous prompts. Once the composer holds a draft (text or a paste chip), ↑ only moves the caret. To keep the arrow keys for moving the cursor only, turn off **Recall Sent Messages with Arrow Keys** under Settings → Chat → Composer.
- **Prompt stash**: ⌘S (macOS) or Ctrl+S with a draft in the composer sets it aside and clears the composer; staged files and images go with it. In an empty composer the same key brings the only stashed draft back, or opens a list when there are several (↑/↓ move, Enter restores, Delete or Backspace discards, Esc closes). The **+** menu has **Stash draft** and **Restore stashed draft** too, on every device. Each chat keeps up to 10 stashed drafts in this browser, and they survive a reload.
- **Tool purpose pills**: tool call labels show purpose text, persisted across reloads.
- **MCP servers still connecting**: while any of a chat's MCP servers is still connecting, a small pill above the message box shows a ring with one segment per server and "N / M MCP" beside it; a segment lights as its server connects. N is the connected servers and M the connected plus the connecting ones. Click the pill to list the servers still connecting. When every server it waited for has connected, the ring shows full for a moment and the pill goes away by itself; if one of them fails instead, the pill goes away without the full ring. Servers that are not loading (failed, waiting for a sign-in, switched off, left out by policy) are not in the pill; the MCP view of the chat's session options lists them with their errors. A server's tools appear in the chat as it connects. The pill is not shown in a Bot's chat, and it shows nothing on an agent harness that does not report which servers are connecting.
- **Batch tool rejection**: reject multiple pending tool approvals at once.
- **Keep a reject reason as a lesson**: when a tool-approval card's **Reject** menu has a box for a reason, it also has a **Remember this** tick, which starts unticked and can be ticked once you type a reason short enough for a lesson (the saved lesson, call name included, is at most 500 characters); tick it before you reject. Ticked, the reason is saved as a lesson after the rejection lands, naming the call by its command or tool (`@server/tool` for an MCP tool); a Bot's chat saves it to the Bot's lessons. An incognito or temporary chat, and a relayed pane, show no tick. A lesson that cannot be saved shows an error, and the rejection still stands.
- **Cancel queued messages**: cancel button for messages waiting in the queue. With two or more queued, the collapsed stack also has a Discard all button that cancels every queued message that can still be cancelled after a confirm, without putting any of their text back in the composer. A message already in the conversation is left out and still runs, and a line above the stack says how many could not be discarded when a cancel fails.
- **Edit queued messages**: edit a message waiting in the queue in place before it runs (order preserved); automatic recovery entries stay immutable so their delivery receipts remain bound to the original message.
- **iOS-style queue stack**: queued messages displayed as a visual stack.
- **Streaming transcription**: live speech-to-text partials via WebSocket.
- **Weighted content search**: session content search with weighted ranking.
- **Search all chats**: ⌘⇧F (macOS) or Ctrl+Shift+F searches every chat, with filters for the Bot, the speaker and a date range. Enter or a click opens the chat at that message. A hit's **Copy link** button copies the same link a message's **Copy link to message** gives, without opening the chat. Opening that link later when the chat is closed shows a notice whose **Resume** reopens the chat at the linked message.
- **Memory mode**: per-session choice — persistent (default), incognito (blocks learn_add), or temporary (no memory consolidation).
- **New chat with favorite**: the caret beside New lists your saved favorites under **New chat with favorite**, after **New temporary chat**: each starts a chat on its own agent or Bot, model, reasoning effort and memory mode (`dashboard.session_favorites`). The row appears once a favorite is saved, as **New chat in folder** does once a folder exists, and ends with **Manage favorites…**, which opens the editor in Settings → Chat → **Favorite sessions**. Save the first one there, or with **Save as favorite** in a session's `⋮` menu, which starts one from that session's setup.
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

#### What each setting does

The pages show names and controls. This is what a name alone does not say.
It describes the dashboard in a computer's browser or the desktop app. On a phone, in Split View,
in a pop-out window or in a chat inside an app, some of it does not apply.

##### General

- **Show search in the top bar**: Show the search box in the middle of the top bar. When off,
  the controls on either side get its space and the CPU, MEM and DSK readings stay visible in
  narrower windows. The search shortcut still opens search. While keyboard shortcuts are off,
  the box stays shown.
- **Reopen where I left off**: Opening the installed web app from its icon returns to the last
  page you had open on this device, such as one crewmate's chat, instead of Sessions. A link or
  notification that names a page still opens that page.
- **Reverse trackpad swipe**: Turn this on if a two-finger swipe moves the side panel the
  opposite way to your fingers. This happens in Chrome and Firefox when macOS Natural scrolling
  is off, because those browsers do not tell the page how it is set. Safari and the desktop app
  detect it on their own. There, this switch changes nothing.
- **Use Command Bar**: The search shortcut, Cmd+K or Ctrl+K unless you changed it, opens the
  Command Bar to jump to an app, setting or session. Off, it opens the search palette.
- **Start in Focus Mode**: Hides the top bar and nav rail until the pointer reaches the window
  edge. The top bar's Focus mode button brings them back until the next reload. Applies from the
  next load. Needs the desktop layout and a mouse or trackpad.
- **Explore**: Show Explore in the top bar and a Try today card on a new chat, while there is
  something left to try.
- **Keep running in the background after closing the window**: Closing the main window hides
  Kiro Crew and keeps your sessions and jobs running. Turn this off to make the close button
  quit the app. A gateway this app started stops with it, and a gateway it only connects to
  keeps running.
- **Show tray icon**: Shows Kiro Crew in the system tray, or the menu bar on macOS. You can open
  its window or quit from there. On Windows and Linux it stays on while closing the window keeps
  the app running.
- **Minimize to tray**: Minimizing the window hides it in the system tray instead of the
  taskbar. Click the tray icon to open it again.
- **Hide pets from screen capture**: Asks the system to keep Crew Companion and Mochi out of
  screenshots, recordings and screen sharing. On a newer macOS, an app that captures the whole
  display can still show them. Turn this off if a pet does not appear on your display.
- **Export Configuration**: One zip with your settings, memory, workspace files, skills, crons
  with their env values, hooks and lessons, copied as is. Skills Kiro Crew generated are left
  out, and so are Kiro Crew's own credential files, the secrets vault and session secrets. Chats
  keep anything pasted into them. With **Include agent templates** on, the values in a tool's
  environment and headers, and its OAuth client secret, are blanked: fill them in after you
  import. A key inside a command or a web address is copied as is.
- **Import Configuration**: Restores from such a zip. Merge never overwrites: it adds the
  memories you do not have yet, keeps the settings files and named memory stores you already
  have, and does not add new skills. [Backup & Restore](snapshot-and-restore.md) says what each
  choice brings back.

##### Chat

- **Default Model**: Which model new sessions start with when their agent pins none. Set a model
  for a Bot under Customize → Bots and for a custom agent under Customize → Custom agents, or
  pick one inside a session to override it there. Agents with their own configured model ignore
  this setting. 'Default' uses the model from the agent configuration, or the system default
  when none is configured. An open chat that follows the default uses the new model from its
  next message; a chat with its own model keeps it.
- **Selectable Models**: Choose which advertised models appear in Chat model pickers. Auto and
  an active session model always remain visible.
- **Background Model**: Writes chat titles, summarizes long histories and runs heartbeat checks.
  Auto lets the provider pick, and does not follow your Default Model. A heartbeat is the
  exception: on Auto it uses the Default Model you set, except on Claude Code.
- **Background Effort**: Applies only on reasoning-capable models. 'Model default' applies no
  override: this work does not inherit your Default Reasoning Effort.
- **Subagent Model**: 'Auto' sets no model here: a subagent uses the model of its agent, or else
  your Default Model. Pick a model to run this work on it. A model named for one run comes
  first.
- **Subagent Effort**: Applies only on reasoning-capable models. 'Model default' sets no effort
  here, so your Default Reasoning Effort can apply. A set effort, and on some Agent Harnesses a
  set model, runs each subagent in its own process, about 0.55 GB of memory each. On a computer
  with 16 GB or less, this can make the computer slow.
- **Fallback model**: Used when your model stays rate-limited after its retries. Auto tries the
  provider's own Auto model, and Disabled turns this off. The chat announces the switch, and
  each new message tries your own model first again. On a Kiro harness, the fallbacks you set on
  app.kiro.dev run first, and these run only if the turn still fails.
- **Content-filter fallback model**: If a content filter declines a message, the message is
  retried once on this model. Auto uses the model the refusal names, and does not retry if it
  names none. Disabled shows the refusal.
- **Your Role**: Kiro matches vocabulary and examples to your professional background
- **Describe your role**: Kiro uses this description to adapt vocabulary and examples to your
  role.
- **Technical Comfort**: Sets how deep explanations go: plain language vs. full technical detail
- **Prevent sleep while running**: Keep the computer Kiro Crew runs on awake while a task is
  running. On some Windows laptops (Modern Standby), locking the screen can still let it sleep.
  Keep the screen on for long tasks.
- **Turn Time Limit (seconds)**: Longest one turn may run: 300 to 86,400 s, default 14,400 s (4
  h). A chat with its own limit uses that. A stopped turn keeps work already on disk; resume it
  to continue.
- **Auto-Compact Threshold**: Context usage % at which auto-compaction triggers. Lower = more
  frequent compaction, longer sessions. Kiro Agent decides on its own when to compact, so there
  this threshold does not start a compaction. A threshold set for one chat or by its agent does.
  Compact long chats in the background also uses it, in Kiro Agent chats on the dashboard with a
  threshold of 50 or more and a model window of 400K tokens or more: the summary starts 10
  points below the threshold, counted from 80 when the threshold is higher. Incognito, Temporary
  and scheduled chats get no such summary.
- **Exact Threshold (%)**: any value from 5 to 90. It saves on Enter or when the field loses
  focus.
- **Compact long chats in the background**: Kiro Crew writes a summary of a long chat ahead of
  time, so the chat pauses less often to shorten its history. Auto-Compact Threshold, above,
  says which chats it covers. Each summary is one extra request on the chat's model, which uses
  credits.
- **Compaction Method**: What runs at the Auto-Compact Threshold. Soft makes no summary call and
  runs in dashboard chats only. Elsewhere, and where Soft would free too little, Native runs. On
  DeepSeek, Native restarts without a summary. Before Soft restarts the session, it holds new
  messages and waits up to 10 minutes for sub-agents that share the chat's process, then stops
  any still running.
- **Compact Idle Chats Before Cache Expiry**: A chat's cache is a short-term copy of its history
  that lasts 5 minutes to 1 hour, depending on the Agent Harness. This works only on a harness
  whose cache time Kiro Crew knows, so not on Kiro Agent or DeepSeek. Just before it expires, an
  idle chat that is at least Idle Compaction Minimum Context full is summarized once. Your next
  message then sends the summary instead of the full history. The summary keeps less early
  detail. If you return during a summary, you wait up to the Compaction Time Limit plus about 20
  seconds. Summarizes a long idle chat so your next message costs less. Each summary costs about
  one or two replies, even if you never return.
- **Idle Compaction Minimum Context (%)**: idle chats that use less of their context than this
  are not summarized.
- **Compaction Time Limit (seconds)**: Longest a compaction may run: 0 for the default (300 s),
  or 60 to 3,600 s. Past it, a compaction you started stops, and one that started on its own
  restarts the session, except on harnesses that compact by themselves, such as Kiro Agent. Kiro
  Agent gets a few minutes at the least.
- **Completion Event Truncation**: Which part of a subagent's stream to keep when injecting its
  completion event into the parent session. Head preserves the start (default). Tail keeps the
  end, where the final summary is. Both keeps a slice from each end with a marker between them.
- **Completion event characters**: the most characters kept after the truncation. 0 turns
  truncation off.
- **Send shortcut**: The key that sends a message. On a phone, Enter always starts a new line.
  While Enter sends, Shift+Enter starts a new line; with the third choice, ⌘+Enter (Ctrl+Enter)
  does too. While ⌘+Enter (Ctrl+Enter) sends, Enter starts a new line.
- **What Enter does while the agent is working**: Steer adds your message to the running turn;
  Queue waits for it to end. While Send shortcut is Enter, ⌘+Enter (Ctrl+Enter) uses the other
  one for one message. Chats where you picked a mode keep it.
- **Quick Send**: Click a suggested reply to send it instantly. Shift+Click picks it without
  sending. A suggested command goes into the message input first.
- **Send follow-ups with one click**: For follow-up suggestion cards only. When this is on,
  Start becomes Run and sends the card's prompt to the new session at once. When it is off,
  Start opens the new session with the prompt in its message box.
- **Merge Queued Messages**: Combine follow-up messages into a single labeled prompt while the
  agent is busy
- **Recall Sent Messages with Arrow Keys**: In an empty message input, ↑ brings back a message
  you sent in this chat and ↓ moves forward again. Turn it off to keep ↑ and ↓ for moving the
  cursor.
- **Spell Check Message Input**: Underline misspelled words in the message input with a red
  squiggle. Turn it off to stop the red underlines while you type.
- **Style Markdown While Typing**: Show bold, italic, strikethrough and inline code in the
  message input as you type. Turning it on also switches the message input to a rich-text editor
  that is still in beta; turn this off to go back to the plain input. The markdown markers stay
  visible and the message you send is unchanged.
- **Show Optimize Prompt**: Show “Optimize prompt” in the message input’s menu, and let
  ⌘+Shift+Enter (Ctrl+Shift+Enter) optimize what you typed. Turn it off to hide it; Optimize
  Before Sending then pauses too.
- **Optimize Before Sending**: Send runs “Optimize prompt” first and leaves the rewrite in the
  message input. Check or edit it, then press Send again to send it; ⌘+Z (Ctrl+Z) brings back
  what you typed. Slash commands, messages sent by voice and messages sent while the agent is
  working go out as typed. Each optimized message uses one extra model call.
- **Optimize Prompt Model**: The model “Optimize prompt” runs on. Unset, it runs on the
  model that Same as Background names in brackets. Pick a model to run only Optimize prompt on
  it.
- **Optimize Prompt Effort**: The reasoning effort “Optimize prompt” runs at. Unset, it uses the
  Background Effort; if that is Model default, the model’s own effort applies, and your Default
  Reasoning Effort is not used. Applies only on reasoning-capable models.
- **Show Pasted Text in Full**: Keep a long paste as editable text in the message input instead
  of folding it into a paste chip. When this is off, ⌘+Shift+V (Ctrl+Shift+V) keeps a single
  paste as text. A very large paste can make the input slow.
- **Paste Code as a Code Block**: When a paste of three lines or more is clearly code, it goes
  into a code block tagged with its language and is sent and shown as code. While this is on,
  ⌘+Shift+V (Ctrl+Shift+V) pastes once as plain text.
- **Follow-Up Bar Layout**: Multiline wraps suggestions onto multiple rows. Single line keeps
  them on one horizontally-scrollable row.
- **Soft-stop budget (seconds)**: How long Stop waits for the agent before it force-ends the
  session. A longer wait keeps the session state more often, but Stop is slower when a tool call
  hangs.
- **Interface**: Chat bubbles or CLI-style line-by-line output
- **Text Streaming Style**: Immediate mode shows raw chunks as they arrive. Smooth mode buffers
  and fades text in at a steady pace.
- **Double-click to edit your messages**: When off, a double-click on your message selects a
  word as in any text.
- **Jump to the bottom when you send**: When off, a message you send while reading further up
  leaves the transcript where it is.
- **Copy on select**: Copy text to the clipboard as soon as you select it in a reply with the
  mouse. The Quote, Ask about this and Copy row still opens.
- **Content Width**: Compact is the original view. Comfortable and Full use more screen space.
  Applies in the desktop layout.
- **Message Font Size**: Font size for the conversation, in every session: message text, code,
  tables, suggested replies and the message input. The Compact content width grows to match.
  Sidebar, session list and the rest of the interface are unaffected.
- **Minimap location**: When located on the right edge, the minimap replaces the scroll bar.
- **Show Thinking Inline**: Show the steps of a turn one by one instead of folded into one
  group. Reasoning is one row at the top of the turn.
- **Show section markers**: Draw a labelled divider where the agent marks the end of one unit of
  work.
- **Show Context Percentage** and **Show Context Tokens**: Shown beside the context progress
  bar: the share in use, and the used and total tokens.
- **Pin the latest turn**: Keep the last message sent above what you see as a banner at the top
  while you scroll.
- **Simplified Tool Call Names**: When enabled, inline tool pills show what a call is for, where
  the agent said so, instead of the exact command
- **Tool calls start expanded**: Open tool call rows with their input or output showing, instead
  of collapsed. Rows you open or close by hand keep your choice until you leave the chat.
- **Reasoning starts expanded**: Open reasoning rows with their text showing, instead of
  collapsed. Rows you open or close by hand keep your choice until you leave the chat.
- **File Change Chips**: How the chips of changed files look below a reply.
- **Plain diffs**: Show diffs as plain text, without syntax colours. Uses less memory on large
  diffs.
- **Split (side-by-side) diffs**: Show old and new code in two columns; off shows one unified
  column. Changing it here or on any diff sets it everywhere.
- **Link Previews**: Show a favicon and page title instead of the raw URL. The computer Kiro
  Crew runs on then fetches the web links in your messages and in the replies, and each linked
  site sees a request from that computer's IP address.
- **Text Link Patterns**: Turn matching text such as ticket ids into links. In the URL template,
  the placeholder receives the matched text, percent-encoded. Rendering only: code blocks and
  existing links are skipped.
- **Widget Density**: How aggressively the agent uses inline widgets for visual content
- **Response Verbosity**: How terse the agent's prose is. Concise trims filler and narration.
  Answer only gives just the answer in the plainest words, with detail when you ask. At every
  level, code, commands and error strings stay verbatim, security warnings still appear, and
  multi-step instructions stay complete.
- **Preferred Reply Language**: Code, commit messages and PR text keep the project's own
  language.
- **Favorite sessions**: Saved ways to start a chat, listed under New chat with favorite in the
  Sessions create menu. Each one starts with the agent or Bot, model, reasoning effort and
  memory mode saved in it. What it leaves out follows your defaults.
- **MCP Apps in Side Panel**: Render interactive MCP Apps (such as Excalidraw diagrams) in the
  right side panel instead of inline in the chat. The panel opens automatically.
- **Auto-Open Git in Side Panel**: Expand the side panel to the Git tab the first time a chat
  uses a git project. The Git tab is created either way.
- **Keep Side Panel Open**: Opens the side panel in every chat, including new chats and after a
  reload. Closing it hides it until you switch chats. This setting does not apply on a phone.
- **Swipe to Open and Close Side Panel**: On a desktop, a two-finger sideways trackpad swipe
  over a chat or the Bots page opens and closes the side panel. Turn this off to stop it; the
  panel button and keyboard shortcut still work. This setting does not apply on a phone.
- **Click Active Session to Open and Close Side Panel**: On a desktop, a click on the session
  that is already open in the session list opens and closes the side panel. Turn this off to
  stop it; the panel button and keyboard shortcut still work.
- **Pin Summary in Side Panel**: Shows Summary as the first side panel tab. Whenever the panel
  opens, it shows Summary. Opening a file or another item still shows that item. Needs Session
  summaries on.
- **Auto-Open Board in Side Panel**: Opens the side panel on the Board the first time you open a
  conductor mode chat. When this is off, the chat opens like any other chat. Turning on
  conductor mode in a chat still opens the Board. This setting does not apply on a phone.
- **Feature Tips**: Show occasional feature discovery tips above the composer while the agent is
  working
- **Split View (Session Grid)**: Opt-in: split the chat into resizable session panes (⌘ or
  Ctrl+D). Experimental.
- **Dim Inactive Panes**: In split view, fade every pane except the one you used last. When off,
  all panes stay at full brightness and the accent border marks that one.
- **Open Sessions in Their Own Tab**: A session you open from the sidebar, or a new chat, opens
  in its own tab instead of replacing the active tab's session.
- **Compact Empty Folders**: A folder with no chats or subfolders takes one row instead of two,
  and its New chat button moves onto the folder's own row
- **Hide Empty Folders**: In List view, folders with no open sessions stay hidden until a
  session is created or moved into them, and show while you drag a session
- **Include Subfolder Contents in Folder Counts**: A folder's count includes everything in its
  subfolders. A collapsed folder shows how much it holds.
- **Show Full Titles While Scrolling**: While you scroll the session list, cut-off titles show
  in full
- **Quick Reply Card on Hover**: Resting on a session that waits on you, or pressing → on it,
  opens a card to reply without leaving this chat.
- **Title-Only Session Cards**: Show only each session title and its status marks in the
  sidebar. This hides metadata, activity previews, and linked source chips.
- **Default Memory Mode**: Persistent uses what it knows and saves new memory. Incognito uses
  what it knows but saves no new memory. Temporary uses no memory and saves none. Every chat
  still appears in History. You can change the mode of a new chat before its first message.
- **Start New Chats in conductor mode**: Conductor mode runs each task in its own chat and
  reports on the Board. You can turn it off before the first message. Not for Incognito,
  Temporary or other-agent chats.
- **Use the Previous Chat's Working Directory for New Chats**: New opens in the working
  directory of the chat you opened last, also with New Session Folders on. It skips chats with a
  Bot, and chats an agent, app, schedule or channel started. A folder you pick that is linked to
  a project keeps its project.
- **New Session Folders**: Full path of an existing folder. Each new chat without a project gets
  its own folder inside it, named by date. ~ is your home folder. Leave empty to turn this off.
- **Tail-only Fork**: Fork keeps only the messages after the chosen point instead of those up to
  it.
- **Pin forks of pinned sessions**: A fork of a pinned session is pinned too.
- **Restore Sessions**: When Kiro Crew starts, it also reopens the sessions that were active
  within the Restore Window. Pinned sessions and sessions in a folder come back either way.
- **Restore Window**: How recently a session was active to come back at the start. It also
  limits which conversations from chat apps the session list shows.
- **Session summaries**: Summarize each session by intent.
- **Since you left briefs**: Posts a catch-up brief when you return to a conductor mode chat or
  bot thread that has an open task, after 30 minutes away. Applies on your next return.
- **Refresh auto titles**: Re-checks an auto-generated session title as the chat goes on and
  renames the session when its topic has moved. Off keeps the title made from your first
  message. A title that is only a link, a long number or the start of your first message still
  gets one check early in the chat. A title you renamed yourself never changes.
- **Auto-title refresh interval (turns)**: Default re-checks at turns 8 and 24. A number re-checks
  every that many of your turns, 4 at the least. Each refresh uses tokens.
- **Topic tags**: Tags each new session in the sidebar with up to two topics, like "debugging".
  Uses one background-model call per new session.
- **PR and Issue Chips on Session Cards**: Show chips on each session's sidebar card for the pull
  requests, merge requests and issues mentioned in that session: up to three, pull requests
  first, and the rest behind "+N". Turning it off also stops the periodic calls to the provider,
  made with your account there, that keep the pull and merge request chips up to date.
- **Show linked items expanded on session cards**: Each session card starts with its linked pull
  requests and issues shown under it. Pressing the count on a card still folds or opens that
  card.
- **Title Lines on Session Cards**: How many lines a session title can use before it is cut off
- **Show Agent Name on Session Cards**: Turn off to drop the agent name; where the rest of that
  line fits, it moves up beside the title
- **Preview Lines on Session Cards**: How many lines the latest-message preview can use before
  it is cut off
- **Highlight recent sessions**: Highlight the N most-recently-active sessions with a graded
  accent stripe (0 = off). Saved to your Kiro Crew config.
- **Palette**, **Intensity** and **Display Mode**: The colors of the sessions in the sidebar, how
  strong the tint of a row is, and how the row shows the color.
- **Color the thread header**: Tint the chat's title bar with the session color. Off keeps only
  the color dot.
- **Folder suggestions**: Offer to file a new session into a matching folder once it has a
  title.
- **Apply folder suggestions automatically**: File a new session into the matching folder
  without asking. A card says where it went, with an undo.
- **Project tags**: Tags each new session that has a project with the name of the project
  folder, like "my-app".
- **Default Approval Mode**: New chats start on this mode. Apply to open chats changes them all,
  even ones you or other people set by hand. Chats of Bots, apps, schedules and chat channels
  don't change, and neither does a chat that follows the chat that opened it. Chats that can't
  use Approve for me get Normal.
- **Default Sidebar Folder for New Chats**: The sidebar folder new chats are filed into when you
  start one without choosing a folder. It groups chats in the sidebar; it is not a folder on
  disk. The chat uses the folder's linked project and agent, as New chat in folder does, unless
  you pick an agent yourself.
- **Chats With Their Own Model**: Older chats can keep the model they first ran on and ignore a
  new default. Chats that bots, apps, schedules or channels started keep their model. You see
  how many will change and confirm before anything changes. Only chats a person started are
  counted, which can include a teammate's.
- **Optimize Prompt Instructions**: The rules and examples “Optimize prompt” follows when it
  rewrites a draft. Edit them to change how it rewrites. The framing shown under See the full
  prompt stays fixed: it tells the model to keep paste placeholders and @ mentions.
- **Sessions per creator**: The most sessions one chat of a Bot or agent can keep open at once:
  10 to 450, default 50. Chats you open yourself do not count. All sessions together stop at
  500.
- **Show every bot's sessions in Sessions**: Sessions your bots open for their work also show on
  the Sessions page, each in its bot's folder.
- **Move long commands to the background automatically**: Off: each long command stays in its
  turn until you move it. Applies to Kiro Agent chats started or resumed after you change it.
  Scheduled jobs and subagents can still move them.
- **Default Reasoning Effort**: Higher is slower and costs more. Only available on
  reasoning-capable models.
- **Title Instructions**: How an auto title should read, for example “Start with the repo name,
  then a verb”. A title is not used when it is a sentence or runs past 12 words (24 characters
  in Chinese, Japanese or Thai, or 40 in Slack and Telegram), and it is cut at 80 characters.

##### Display

- **Contrast**: Normal keeps your chosen theme. Follow system paints the High Contrast theme
  while your operating system asks for more contrast. Always high uses it all the time. Your
  chosen theme comes back when you switch it off.
- **Zoom Level**: In the desktop app, zooms the window from 50% to 300%, as ⌘ (Ctrl) with + or −
  does, and is remembered across launches. On a phone or tablet it scales the page from 100% to
  200%. In a desktop browser, use the browser's own zoom.
- **Font Family**: UI font family for the dashboard. Code font follows the active theme, except
  OpenDyslexic and Atkinson Hyperlegible, which supply their own.
- **Custom font**: The font for the text of the dashboard, including chat, the composer, and
  sidebar session and folder names. Pick one installed on the machine you view the dashboard
  from, or type any font name: a Nerd Font renders its glyphs and a programming font shows its
  ligatures when Enable ligatures is on. Code in messages keeps its own font.
- **Enable ligatures**: Render programming ligatures (=>, !=, ->) when the custom font has them.
  Code and diffs in messages are unaffected.
- **Light from and Dark from (without a location)**: Sunrise and sunset decides here. This time
  applies where no location is set, such as other browsers, and here when Fixed times is chosen.
- **Light from**: Scheduled mode switches to light at this time, in this device's time zone.
- **Dark from**: Scheduled mode switches to dark at this time, in this device's time zone.
- **Translucent panels**: Content shows through the top bar and the message box, like frosted
  glass.
- **Bot status mark**: Moving dot circles the face while a Bot is on watch. Colored dot stays
  still, and its color shows what the Bot is doing: working, needs you, failed or on watch.
  Point at the dot to read its state. Saved on this browser only.
- **Show Discover in the sidebar**: Off takes Discover off the left rail in this browser. Open
  it with Discover apps on the Library page or from Search Everywhere. While it’s off, the count
  of app updates shows on Library.
- **Show Task Runner**: Off hides Task Runner and stops new task runs. Plans, past runs and
  running ones are kept.
- **Show Channels**: Off hides Channels from the rail and search. Channels and their agents keep
  running.
- **Font**: Font for the built-in terminal. Pick one installed on the machine you view the
  dashboard from, or type any font name: a Nerd Font renders Powerline and prompt-theme glyphs.
- **Font size**: Text size in the built-in terminal, in pixels.
- **Cursor style**: Shape of the terminal cursor. Bar and underline leave the character under it
  visible.
- **Copy on select**: Copy text to the clipboard as soon as you select it in the terminal with
  the mouse. The selection toolbar still opens.
- **Ctrl+C and Ctrl+V copy and paste**: On Windows and Linux, Ctrl+C copies the selected text;
  with nothing selected, it still stops the running command. Ctrl+V pastes instead of reaching
  the shell.
- **Default shell**: The shell the built-in terminal starts: an absolute path or a command on
  PATH. Empty uses $SHELL on macOS and Linux, and Windows PowerShell on Windows.
- **Command completion**: Show the completion popup while typing in the Terminal. Enter runs the
  line you typed; to take a suggestion, press ↑/↓ then Enter, or Tab. Off hides the popup; your
  shell's own Tab completion still works. Not available on a Windows gateway: the Terminal
  cannot list commands or paths there.
- **Reuse the current terminal**: Run in terminal copies the command and focuses your selected
  terminal tab. Paste it there to run it with that tab's directory and sign-ins. It is never run
  for you.
- **External terminal app**: Adds an option to the Files tab’s ⋯ menu that opens this app in the
  project’s folder. Lists only supported apps installed on this computer.
- **Editor**: Adds a row to a side-panel file's ⋯ menu that opens it in this editor on the SSH
  host below. Needs this editor with Remote-SSH on this computer.
- **SSH host**: The Host name from ~/.ssh/config on the computer you use, like dev-box. Each
  computer you use needs it.

##### Notifications

- **Sources**: Mute notification sources or override their priority. Muted notifications stay in
  history but never badge, sound, or banner. Tool approvals cannot be muted.
  **Don't remind me about this** on a notification mutes its source in one press. When an app says
  the same thing again before you read it, the notification counts up (3 times) and alerts at most
  once an hour.
- **Smart notification**: The bell lists only what waits on you from every chat, such as
  approvals, questions and choices. You can answer most of them there. What a scheduled job
  itself sends to a chat app still arrives. Hides and silences what needs nothing from you and
  is not critical, including failed scheduled jobs and failed tasks. Failures still show on the
  Schedule and Task Runner pages, and turning this off shows the hidden notifications again.
- **Include remote crews**: Each crew needs its own Smart notification on.
- **Show a banner while this window is open**: A card slides in under the top bar when a
  notification arrives, then tucks into the bell. A critical one stays until you deal with it.
- **Notify when a background chat finishes**: Shows a system notification naming the chat that
  finished, but only while you are in another tab, window or app.
- **Only notify for longer turns**: Skips the notification for a turn that finishes faster than
  this. A turn that stops to ask you something or fails still notifies.
- **Mark sessions unread only when they need you**: A background session is marked unread when
  its agent finishes or waits on your answer, instead of on every new message.
- **Mute sounds**: Silences the dashboard's notification sounds for a while, then turns them
  back on by itself. Notifications still arrive, and a push notification can still make a sound.
- **Play sounds only during set hours**: Choose, for each day of the week, the hours the
  dashboard may make a sound. Outside them, notifications still arrive, without sound.
- **App sessions**: Sessions from an app you mute make no sound, toast or unread mark, and their
  notifications arrive silenced. Tool approvals, questions and failed turns still reach you.
- **Do not disturb**: Holds badges, banners, sounds, push and notifications sent on to chat
  apps, on every device, for everyone on this install. Held notifications wait in the bell,
  under Show muted. Critical notifications, approvals, and a chat that asks you something or
  fails still come through.
- **Custom sounds**: Make your own sound so you can tell your Kiro Crew apart from others
  nearby. Each sound you save appears in every sound list under Per-category sounds. An audio
  file stays in this browser and is never uploaded. When you build one from tones, each tone is
  one note: a higher pitch sounds sharper, Start and Length are in seconds, and Volume goes up
  to 1. The tones you see first are an example to change.
- **Per-category sounds**: Default (all categories) plays where a category has no sound of its
  own. Conversation handoffs plays when a chat finishes and hands control back to you. A turn
  that stops on a question or an error plays Approvals and questions instead. Interrupted
  dictation plays when dictation stops before you end it. Proactive agent messages are those an
  agent sends you outside a chat. Cron, Heartbeat, Subagent and Tasks play when such a run
  finishes, and Webhook when an outside service triggers one. A new skill that waits for your
  approval makes no sound.
- **Silence chats opened by Bots and scheduled jobs**: Chats that Bots and scheduled jobs open
  make no sound and raise no desktop notification in this browser. They still show in the bell
  and the in-app banner. A question, a failed turn or a tool approval from one still alerts you.
  Push notifications are not affected.

##### Skills

- **Auto-generate skills from sessions**: Drafts a reusable skill when a finished session shows
  a procedure worth repeating. The approval setting below decides when a draft can publish.
- **Require approval before generated skills go live**: On: every generated skill waits in the
  pending queue until you approve it. Off: new text-only skills can publish automatically. A new
  skill with a script always waits. An update to an existing skill waits too. Automatic
  refinement, when it is on, changes the text of generated skills without asking.
- **Extra skill paths**: Folders to load extra skills from, one path per line. Spaces around a
  path and blank lines are ignored. Skills found there are read-only, and a skill in your own
  skills folder wins on a duplicate name. Changes apply without a restart.

##### Agent

- **Default harness**: The harness for new chats. A bot without a harness of its own follows it
  where it can, unless `agent.member_acp_backend` names one for bots.
- **Bot harnesses**: A bot's own choice covers its own chat and the work it hands off to its own
  worker. Slack threads, other chats, work it gives to another agent, and scheduled runs of bots
  on a shared template use the default. A run that names a harness of its own uses that one.
- **Kiro Memory**: Your personal Kiro Agent chats can read memories saved by other Kiro clients,
  read-only. Start a new chat after you turn it on. While other people can reach this Crew, an
  agent that starts gets none of them. After you turn it off, new Kiro Agent chats read none of
  them, and an open chat stops when its agent next starts. Kiro Crew's own memory stays the same.
- **Kept Ready**: How many agents to keep started and waiting, so that a new chat can start
  faster. 0 turns this off. A change is saved when you press Enter or leave the field.
- **Uses bot**: The waiting agents start with this bot's agent template. Empty uses the default
  template for new chats.
- **Retire After**: A waiting agent older than this many seconds is replaced. 0 turns this off.
- **Max Concurrent Subagents**: The most subagents that run at once. 0 lets Kiro Crew decide, up
  to Auto-Size Max. A fixed number is 3 or more, up to the saved Auto-Size Max. Press Save. A
  change applies to subagents that start after it. See [Dynamic subagent
  sizing](dynamic-subagent-sizing.md).
- **Auto-Size Max**: The most that 0 allows: 3 to 64, 32 at first. It is also the highest fixed
  number you can save. The row shows while Max Concurrent Subagents is 0.

##### Security

- **Irreversible cloud commands**: In Normal, Kiro Crew asks before a cloud command that a rule on
  this page covers, unless you turned the rule off or chose Always allow for it. In Trust, one yes
  covers that service, such as `aws ec2`, for the session. YOLO, cron jobs, the task runner and
  workflows do not ask for these commands. See [Cloud commands that ask
  once](blocked-commands.md#cloud-commands-that-ask-once).
- **How long auto-approve stays on**: Used when auto-approve is turned on from the dashboard,
  Slack or the API without a time of its own. Your organization's policy can shorten it.
- **Trust this machine's tailnet name**: Lets a dashboard reached through `tailscale serve` pass
  the origin check, if your organization's policy allows it. It doesn't start Tailscale, open a
  port or share the dashboard. You set up `tailscale serve` separately.
- **Third-party apps**: A trusted app can run its own code on this computer. A third-party app
  that you do not trust cannot, unless you trust all of them.
- **Trust every third-party app**: Off by default. When on, every third-party app you install can
  run its own code without asking you to trust it first.
- **Registries trusted with your Git credentials**: If you trust a registry you added, Kiro Crew
  can use your Git credentials for the repositories it lists. It can then show the pictures of
  apps in private repositories and install them, where your Git account has access.
- **Redact credentials**: Hides the keys, tokens and passwords that Kiro Crew recognizes in chats,
  messaging channels, the chat history sent to the agent, files the dashboard shows, and logs.
- **Message body fields**: An MCP tool argument over 20,480 characters is normally refused. A
  field listed here is a message or document body for the exact server and tool its row names. It
  can hold up to 262,144 characters, and a sensitive path in it is refused. Over 20,480
  characters, these credentials are refused too, in plain text or in a link: tokens of services
  such as GitHub, Slack, Stripe or Anthropic, labelled AWS secret keys and private keys. Other
  findings are only logged as a warning. When you allow a field, the refused message is not sent
  again.
- **Let the agent’s browser reach your local network**: When on, any page that Kiro's own browser
  opens can reach devices and services on your network, with the browser's cookies for them. That
  includes services on this computer that listen on a network address. It does not open services
  that listen only on this computer's loopback (such as Kiro Crew itself) or cloud metadata
  services. Your own Chrome or Edge is not changed. Turn it off if the agent browses sites you
  don't trust. Internal sites that load data from your network can then stop loading. After you
  turn it off, a browser that is already running can keep this access until it restarts.
- **Let sessions use your SSH keys**: New sessions on macOS and Linux can use the keys in this
  computer's SSH agent to reach GitHub and your own servers. Turn it on if `git push`, `git fetch`
  over SSH or commit signing fails in a session, then start a new session. It matters where the
  sandbox hides your SSH keys: in every session at the strict level, and for some harnesses, such
  as Codex, at the standard level too. The others already get your SSH agent, and this setting
  does not change that.
- **Governance Policy**: Shows the limits for this host: your organization's policy combined with
  the host profile. An app or a task can have a profile of its own. It is read-only here. You set
  it in `security_policy.json` and the files in `profiles/`, both in the data folder
  (`~/.kiro/crew` by default). A change to `security_policy.json` takes effect after a restart. A
  changed profile takes effect without one. If Kiro Crew starts and cannot fetch a policy that
  your administrator publishes centrally, it uses its saved copy while that copy is still valid.
  Otherwise your administrator's setting decides: it does not start, or it uses the next policy it
  has. If a profile turns on a capability this version does not know, the page lists it, and it
  has no effect.

##### Developer

- **Shared Crew**: Adds the People tab, where you invite people, and shared sessions. Takes effect
  after a gateway restart.
- **Chat on a crew**: Connect another machine under Settings → Remote Crew. The create menu then
  has “New chat on crew”, which starts a chat on that machine. A crew's sessions get their own
  group in the Sessions list.
- **Folder conductor**: Moves the chat that started most of a folder's other chats, itself or
  through the chats it started, to the top of that folder, with a conductor tag.
- **Worker status under the reply**: One line under a conductor's latest finished reply says
  whether its workers run, wait or need you. Click it to open Workers. A Bot's chat does not show
  it.
- **Artifacts via Crew API**: Loads the Artifacts list, an artifact's list of versions and its
  comments through the Crew API, and uses it for recent finished replies and tool calls in the
  open chat. Turn this off if artifacts fail to load.
- **Automations tab**: Adds an Automations tab to Customize. It lists what starts work on its own,
  read-only, with links to where you control it.
- **Three starter cards on a new chat**: A click on a prompt card sends its text at once. Some
  pages also show a page guide, which says what the page is for.
- **Decision cards**: A Bot can ask you to choose between up to four answers. The card waits for
  up to 7 days: in a tray at the bottom of the dashboard, or behind a count near the top on a
  phone. The tray also shows a tool call that waits for your yes, with the same choices as in
  its chat; a Crew Mode worker's request is not there, since you answer it on its conductor's
  card. It also shows a command a chat's last reply hands you to run yourself: that card says it
  comes from the reply's text, and where the dashboard terminal is on, its **Run in terminal**
  opens the same confirm dialog as in the chat and the card goes once the command ran. Without
  the terminal it offers **Copy**; after you run the copy elsewhere, put the card away yourself.
  Only you see it, not a teammate in a chat you share.
- **Kiro Managed Environments**: Adds Kiro-managed remote machines to Add Crew in Settings →
  Remote Crew. While you use their company sign-in, chats on this computer can't use Kiro Agent.
- **Give each bot its own Slack app and full Slack tools**: Slack under Messaging Channels is one
  Slack app that all bots share. With this on, you can connect a separate Slack app to each bot.
- **Give each Bot its own WeCom Bot ID and full WeCom tools**: WeCom under Messaging Channels is
  one connection all Bots share. With this on, you can enter a separate Bot ID for each Bot.
- **Bot messaging**: Channels and DMs where your bots and people talk. Restart Kiro Crew after
  turning it on or off.
- **Channels tab on a Bot's card**: A Bot's chat app connections move from its Profile tab to a
  Channels tab, with a page for each one. Nobody can reach a new connection until you add a person.
- **Explore**: Adds Explore to the top bar: features to try and your progress. A new chat can also
  show a Try today card. Both also need the Explore switch under Settings → General.
- **Ask Kiro Crew**: Lets the Mac desktop app open a small panel over the app you are using, where
  you tell Kiro Crew what to do in it.
- **Send pending approvals to chat apps**: When a tool needs approval, or a question waits on a
  card in the dashboard, sends a note to the chat apps your notification bridge is set to use. On
  Slack, answer with the note's buttons. On Telegram, Discord or Webex, reply to the note with
  approve, deny or the number of an answer. Answer anything else in the dashboard.
- **App browser access**: Approve each part on the app's page: showing, reading, or clicking and
  typing in its own chats' browser tabs. While this is off, no app gets this access, even an app
  you approved.
- **Let installed Apps chat with your Bots**: Through the Crew API, an installed App can use only
  the Bots you tick on its page, and Bots it made if you let it make Bots. Turn this switch off to
  pause installed Apps' Crew API grants.
- **Phone widgets**: Bots can save home-screen widgets with their Dashboard. The Kiro Mobile app
  can't show them yet.
- **Visual refresh**: A new look for the dashboard. Nothing is restyled yet.
- **Link peeks**: In a finished reply of a chat on this Crew, a link to a local text file with a
  line reference shows those lines when the pointer rests on it. Kiro Crew reads them on the
  gateway host.
- **MCP events**: Events from MCP servers can wake Bots whose harness cannot listen for events
  itself. Each event can start a Bot turn, which uses credits.
- **Agent Harness for worker chats**: A main chat can start a worker chat on a different Agent
  Harness, such as Claude or Codex.
- **Session Environments**: Shows the Session Environments settings. To run a chat remotely, pick
  a profile before its first message. A local chat that already has messages stays on this
  machine.
- **ACP runtime sharing**: On a harness that is on in its list, new chats can share one background
  program to save memory. They can reply at the same time. If the program stops, it interrupts all
  its chats. On a harness that is off, each new chat runs its own program.
- **Kiro Agent sub-agents**: In Kiro Agent chats, the agent can run quick sub-agents inside its
  turn. A sub-agent runs without approval only what its chat runs without approval. A
  `denyByDefault` list still applies when the shell is pre-approved. In a chat started with this
  off, sub-agents run as their own sessions in the Subagents panel.
- **App tools in bot chats**: Apps you allow can add their tools to a bot's chat, and each call
  follows the bot's approval setting. Untick a bot on the app's page to stop it.
- **Connected computers**: Chats on this server can work in a folder you approve on another
  computer that you connect. Turning this off stops sharing and never removes files.
- **Use Kiro Workflows**: Turns on Kiro Workflows: the Workflows tab, the Task Runner, workflows
  started from a chat, and recovery of interrupted runs when the gateway starts. It is saved for
  the whole gateway, not for one device. A chat picks up a change with its next message. It has no
  effect until the agent backend is Kiro Agent. With it on, a chat's live Kiro Agent runs
  show in a dock above the message box. A run the agent started with its `run_workflow` tool
  also gets a card in the transcript; one started with `/workflow-run` or the launch form has
  its controls in the dock only. The dock is not drawn with no live run, or when the only live
  run's card is already in the transcript. The side panel's Workflows tab lists the chat's runs
  and opens a run's steps, each with its own chat: you can read it, reply while the step waits
  for input, and mark it done or failed when the step offers that. The message box offers `/workflow-run`,
  `/workflow-resume`, `/workflow-status` and `/workflow-cancel`, and shows a run's permission
  requests.
- **Artifact Deploy**: Publishes an artifact to a public HTTPS URL in your own AWS account. Off by
  default: a deploy can cost money in your account, and anyone on the internet can open the page.
- **MCP sign-in by Kiro Crew**: Chats on a supported harness, such as Kiro Agent, Claude or
  Codex, can use MCP servers that Kiro Crew signs in to.
- **Let Dev Fleet test machines use this computer's sign-in**: A Dev Fleet test machine that runs
  Kiro Agent and has no sign-in of its own can sign in as you. Its chats then use your plan. Your
  long-term sign-in stays on this computer. Test machines that run the Kiro CLI or have their own
  sign-in keep signing in on their own. The company sign-in of Kiro Managed Environments is not
  shared.
- **Reply threads on bot chat messages**: A message in a bot's chat can carry its own reply
  thread, opened in the side panel. Off, the Reply in thread control is not offered and existing
  threads are hidden, not deleted.
- **Remote dispatch**: Your Conductor chat can run tasks on machines you connected in Settings →
  Remote Crew.
- **Automatic cards for all sessions**: Writes the recent work and next steps of your chats for
  the All Dashboards page, but not of the workers a chat started. Until the next restart, at most
  one attempt per chat every 2 minutes, and 60 an hour across all chats. This uses model credits.
- **Agent MCP servers**: With `kirocrew-dashboard`, the default agent can organize sidebar folders
  and tags, and open, read, send to or stop your other sessions. With `kirocrew-debug`, it can
  read which code the gateway runs, why a call was refused, and the gateway's process and recorded
  host state. Adding them approves nothing: each call follows the approval mode of its chat. A
  change can restart your open chats.
- **Let agents control your other sessions**: On, an agent with the dashboard tools can open
  sessions, and read, message, stop or close your other sessions in this workspace. A change
  applies at once, also to running sessions. Turning it off stops none of your sessions, and your
  bots and Conductor can normally still drive the sessions they started. See [Session
  control](session-control.md).
- **Run a local gateway**: Starts a gateway on this machine when the app opens, if none is
  running. A change applies the next time the app opens. With this off, the app needs another
  gateway. For one on another machine, save it first with “Set Remote Host…” in the Connection
  menu. Then tick “Keep an SSH tunnel to this crew open” there (macOS and Linux), or run your own
  SSH tunnel. Settings → Remote Crew connections do not count, because they run in the local
  gateway.
- **Let tools on this computer message a chat on their own**: A chat's agent can ask a tool to
  report back to the chat later. The chat then acts on the report with no one watching. Off, tools
  stop sending new reports, and what chats asked for is kept for when you turn this back on.
- **Tell a chat when a file or page it follows changes**: A chat's agent can follow a file or a
  page that a tool server offers, and hear when it changes. The chat then acts on it with no one
  watching. Off, nothing new is followed and current follows stop. They are kept, and can start
  again when you turn this back on.
- **File and page updates wait safely for a busy chat**: On, a file or page update that waits for
  a busy chat survives a restart. Off, a restart loses it. It needs the switch above, and an inbox
  set up. The row says when one is missing.
- **Messages from other programs wait safely for a busy chat**: A webhook message is one another
  program, such as a build server, sends to Kiro Crew. On, one that waits for a busy chat or Bot
  survives a restart. Off, a restart loses it. A change takes effect after a restart.
  - **Keep waiting messages with the chat's scheduled wake-ups** (under it, the owner's only): a
    choice of where those messages wait. On, with the switch above on too, they wait in the same
    inbox as the chat's schedules instead of a separate store; a restart keeps the same messages
    either way. It needs a chat inbox on this computer, and the row says when one is missing.
    With either switch off, nothing new waits there, and what already does still runs. A change
    takes effect after a restart.
- **Keep a chat's loops running through a restart**: A loop is the check-in Start loop in the
  Loop popover sets: the chat waking itself when quiet. A change takes effect after a restart.
  Running loops can switch then. Only plain loops switch, not PR, gated, judged, work-ledger,
  patrol or channel loops. Off, a restart can pause a new loop until you press Resume loop in the
  Loop popover; loops that already switched keep running.
- **Recheck scheduled messages that wait**: These are messages a chat scheduled for itself. On,
  each is checked again when it reaches the chat, also while the chat is closed, and one that is
  no longer allowed does not run. Off, they are checked only when they are sent. A change takes
  effect after a restart, for messages sent after it.
- **Default bot**: Which bot gets the Default badge on the Bots page and can't be deleted. It
  does not pick what a new chat runs. The agent picker's “Set … as the default for new sessions”
  does that.
- **Agents, workspaces and memory stores**: The Config page lists the named bots, which bind an
  agent, a workspace and a memory store together, the workspace folders and the memory stores.
  Edit `config.json` to add or change one. A memory setting that a store leaves out comes from the
  `memory` section.
- **Sandbox**: `auto` sandboxes the agent and hides some credential files. `strict` also hides
  cloud, SSH, kube and registry credential files, so tools that need those files stop working
  inside the agent. Both apply on Linux, and on a Mac except where kiro-cli's own sandbox does it.
  `off` skips Kiro Crew's sandbox, unless your organization's policy requires one. Some harnesses,
  such as Codex, do not start with `off`. A harness can have a stricter level of its own in
  `agent.harness_sandbox`. A looser setting, and a harness's own level, apply to sessions started
  after the change. A stricter setting restarts an open chat on its next message. See
  [Sandbox](configuration.md#sandbox).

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
