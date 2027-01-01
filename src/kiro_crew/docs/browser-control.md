# Browser control

The agent browses with one browser, and you watch it **in the chat**. Ask it to
open a site, click through a flow, fill a form, or take a screenshot of what it
found: the turn shows a live view of the page while it works, and collapses to a
one-line record (a thumbnail, the step count, Replay) when it is done.

Click the live view at any point to **take over** with your real mouse and
keyboard; the same card grows and says "You are in control". Press Esc, or
"Hand back", to give it back. That is how a sign-in, a CAPTCHA or a two-factor
prompt gets handled: the agent stops, you do the step, it carries on. While you
hold the browser, the agent waits. If you take longer than ten minutes, it says so and stops;
when you hand back later, it goes on by itself, with nothing for you to write.

As you hand back, a bar under the page lets you **tell the agent what you did**:
pick one of a few answers (the agent's own, such as "I signed in", or Done,
Didn't work, Wrong site, Stop) and add a line of your own, then press Enter. The
agent reads it with its next step, so it can act on it straight away instead of
taking another screenshot or asking you. Esc still hands back with nothing said.
Nothing typed in that bar goes to the page. If the agent's turn is already over
(you opened the view again from the finished card), your note is sent as your
next chat message.

## Which browser

| Where Kiro Crew runs | Browser the agent drives | First run |
|---|---|---|
| A desktop with Chrome | your own Chrome, with your logins | enable **Allow remote debugging** at `chrome://inspect/#remote-debugging` once, then click **Allow** when Chrome asks |
| Windows without Chrome | Edge | same |
| A server, no display, or a remote gateway | Kiro's own Chromium, headless | none |
| Chrome's remote-debugging policy is off | Kiro's own Chromium | none |
| A desktop where none of your browsers accepts debugging (refused, or Edge's policy is off) | Kiro's own Chromium, with a window | none |

On Windows, Chrome or Edge is found in the usual install folders, in any other folder
Windows has it registered in, and in the folders of your `PATH`.

The agent acts only on tabs it opened; it never touches the ones you have open.
Kiro's own Chromium keeps its own profile (so a login you did during a takeover
stays signed in next time), and the agent cannot read that profile's files.

**Several chats browse at once.** Each chat browses in a browser window of its
own, and chats in different windows run at the same time: a slow page in one chat
does not hold up another. The steps of one chat still run one at a time, in
order, and continuing a chat goes on in its window. A subagent gets a window of
its own too; the chat that started it can list that window's tabs but never drives
them, and no chat sees another chat's window, a scheduled job's included. Taking
over one window holds only that chat. A window stays open for as long as its chat, with what you
typed in it. Up to `browser.windows.max_open` windows (12 by default) are open at once. When a
chat needs one more, or your computer is short of memory, one window that nobody needs closes:
first one in which nothing was typed or chosen, and only when there is none, one whose page shows
nothing that was not sent yet. A window that is in use, plays something or was taken over by you
stays. On your own screen a window also stays for 15 minutes after its last step, and for as long
as its page shows something that was not sent; a new tab that you opened there yourself is never
closed. When no window can close, the agent says so. Close a chat that is done browsing, or every
browser window of it, and the place is free at once; sending what is waiting in one can free it too.
While memory is short and the number is the default, closing one may not be enough: there is room
again when fewer than four windows are left or memory comes free. To have another number of windows
open at once, up to 16, run `kirocrew config set browser.windows.max_open <number>`. To have windows
close after some minutes without a step, whatever they hold, set `browser.windows.idle_minutes`. A subagent's or a
scheduled job's window closes once that run has ended, at the next browser step of
any chat.

**One sign-in per chat.** By default every chat shares the browser's sign-ins, except
that a chat of a read-only app always starts signed out in a context of its own. Set
"Browser isolation" on Settings → Browser to "Isolated browser per chat"
(`browser.isolation: per_session`) and each chat browses with its own private
cookies and site storage instead, so two chats can be signed in to two accounts
of the same site at once. A chat's set starts empty (on Kiro's own Chromium it
gets the sign-in below), lives only in memory, and is thrown away with its tabs
when the chat ends; sign in through a takeover in each chat that needs it. Switching the setting
takes effect at the chat's next browser step, which opens a new tab; the tabs
(and window) from the other mode stay open until the chat ends.

## Signed in before the first page

Kiro's own Chromium can start already signed in, so a headless or remote browser
reaches a site behind your sign-in without a takeover. Your organisation's edition
does this if it provides sign-in for its own sites and
`browser.credentials.enabled` is on, for the domains in
`browser.credentials.domains` (an edition may turn both on by default). The gateway
applies it before the agent's first step and again whenever the browser restarts.
When you sign in again with your organisation's tool, or change either setting, the
next page the agent opens picks it up. These cookies last only until the browser
closes. One that expires, or that your organisation's sign-in leaves out,
is removed from the browser before the next page the agent opens.

If your organisation's provider can sign a site in by itself, the gateway tries
that first. When a page sends the browser to your organisation's sign-in page, the
gateway holds that step, asks the provider to sign in for that one
site, puts that site's cookies in, and opens the page again. The same happens when
a site's sign-in runs out while a page is open, when the page moves itself to
another site that sends it there, and when a page calls a site that does. Each site
is signed in for itself only, and gets only its own cookies; the sign-in sites
setting does not limit which ones, so a page the agent opens can lead to another
site being signed in. If it cannot sign in, nothing is
blocked: the browser goes on to the sign-in page with the session your organisation's sign-in gave it, and the agent is told why
(for example, that you need to sign in again).

Your own Chrome is never filled this way: it already has your logins, and the
gateway does not write into your profile. No tool result, page outline, log or
audit record carries a cookie value, but the `cdp` op, which asks you each time unless you trust all
tools or YOLO is on, can read the browser's cookies. The sign-in reaches
every agent browsing on this gateway, including the members and temporary sessions
it serves.

## What the agent can do to a page

Navigate to a URL, go back, read the page as a structured outline of its
elements, click (by element or by position, single, double or triple), drag,
scroll, type, fill a field with real key presses (for forms that ignore typed
text), press a key (function keys included), send a key event to an element,
hover, choose from a dropdown, upload files into a file field, wait for text,
for the page to load, for an element to appear or for its network requests to
finish, read the browser console, take a screenshot (saved as a PNG it can show
you in the chat), and list, switch or close its own tabs. Like typing, filling
never reaches a password field.

A read can also return the page's HTML structure instead of its words
(`read` with `format: "html"`): the tags of the top document, or of one
element's subtree, with only a fixed set of attributes (ids, classes, roles,
links, image sources). Every text between tags is shown as `…`, but a kept
attribute can still carry words: an image's `alt` text, a field's `name`, an
`id` or a `class` can name a person or a caption. Field values are left
out, and `data-*`, `style` and `title` attributes, nested shadow roots and
frames are left out too. An `http` or `https` link or image address keeps its
scheme, host and path but loses its query and fragment; any other address,
such as `mailto:`, keeps only its scheme, and recognized credentials are
redacted from the result. A path can still hold something private, such as
the access code of an "anyone with the link" share, so the agent can see it.
The agent reads the words with the ordinary text read.

When the agent reads a page, what a field marked as secret holds is left out: a
password box, and a field whose name, id or autocomplete says it takes a password,
passcode, one-time code, card code or token. The agent still sees that the field is
there. A button, a link or a heading keeps its text whatever it is called (a hidden
`value` on it is left out), and so do the choices a page's own select offers; the one it
marks as chosen is left out, wherever the page lists the choices. It can miss a field: one the page does not mark this way is read like the
rest of the page, and a script the agent runs with `js`, or a screenshot of a field
the page built itself, can still show what it holds.

An app's own agent works only on the pages you approved for that app. A frame from
another page inside one of them is off limits too: the agent's clicks, scrolls, drags,
choices, uploads and typing do not go into it, and it is told so. In an approved page
that is shown inside such a page the agent can click by position only: typing, scrolling and
acting on a listed element could move the page around it. The agent can open the approved
page itself in the tab and work there.

A screenshot takes optional arguments: `full` for the whole scrollable page,
`ref` for one element, `region` (`[x, y, width, height]`, the same pixels a
click uses) for a box magnified up to four times so small text is readable, and
`max_dim` for the longest side in pixels (64 to 4096). Give at most one of
`full`, `ref` and `region`. With none, the visible page is saved as before. An
option that is not valid, or that conflicts with another, is skipped and named in
a warning on the result, and the screenshot is still saved. With `inline`
set to true the agent also gets the picture in the same step instead of opening
the file, at the cost of carrying it in the conversation from then on; the path
is still returned, and without `inline` nothing changes. The
same checks for passwords and filled fields apply to every form. A frame from another site that
cannot be checked for a password is left blank in the picture, and the result says so. In the
browser's window it is blank for that moment too.

A page can open a JavaScript dialog (an alert, a confirm, a prompt, or a
"leave this page?" question). While one is open the page's script is held, so the
agent's other steps fail with `dialog_open`, which says what the dialog asks. The
`dialog` step reports the open dialog, and with `action` set to `accept` or
`dismiss` answers it; `text` is the answer to a prompt. With no `action` the
dialog is only reported. An `action` or `text` that is not valid is skipped and
named in a warning on the result.

**What a step changed.** With `browser.report_changes` on (off by default), a
`click`, `type` or `select_option` answer also carries `changes`, so the agent
does not need a page read after each step to see the result. It lists what the
step changed in the page's own document: the new address (without its query, path parameters or
fragment) and title, a dialog that opened or closed, new alert or status text,
which fields failed validation, and the controls that appeared or went away. A
field that failed validation is named, but its message is not quoted, because a
message can repeat what was typed; take a `snapshot` to read the message. A JavaScript
dialog the step opened is reported as `js_dialog`; `{"no_change_seen": true}`
means none of those moved. Every piece of page text is redacted and then cut to
one short line; text too long to read whole (a name past 240 characters, a
message past 640, any string past 2,000) is left out rather than cut, so no
credential is split before redaction. A message left out that way still reads
as `a message too long to show`. Text is read as the page shows it: pieces of one
word in neighbouring inline elements (a token that syntax highlighting splits)
stay one word, so redaction sees it whole, and text the page does not draw
(`display: none`, `visibility: hidden` or `collapse`) is not read. Text that
holds a token once its white space is removed (a line break or a positioned
span inside it), by a rule that starts with a fixed prefix or by any token
format the credential detectors know (a Google API key among them), is left out
too, and a message left out that way reads as
`a message that could not be shown`. Nothing a field holds is read: a native field, an editable region, an
element with a text box, search box, combobox, spin button or slider role, and a
custom element whose shadow root holds a field all count as fields, and the text
of an alert, dialog or label leaves out every field inside it. An element inside
a field (a chip in an editor) is left out with its text and attributes. A name
built from the elements `aria-labelledby` lists is read whole or not at all: a
list of more than four, or one with a piece inside a field or too long, gives no
name. A field
is named by its label, never by its value, and a password or other secret field
is left out. Content inside frames is not compared, and a page with
more than 600 elements has its controls left uncompared. The same goes for the
dialogs, messages and invalid fields when the page shows more than ten of one
kind: that list is reported as not compared, never as unchanged. Each step waits a third
of a second for the page to react, and the reads around it are bounded, so a slow
page costs the report and never the step: the step's own result stands, with a
`warning`.

**Judged fast loops and site notes.** With `browser.task_judge` on (off by
default; the Decisions card calls it the browser's run check) and the decision model allowed to help the browser, the end of a
`reflex` loop is judged once more and its answer also carries `judge`: `verdict`
(`success`, `failure`, `bot_block` or `unsure`), `failure_reason` (one of
`element_missing`, `error_shown`, `not_found`, `sign_in_required`, `bot_block`,
`no_progress`, `other`), `bot_block`, `injection` (the page held text telling an
AI how to answer; the verdict then reads `unsure` and no note is kept) and
`notes`. Up to five short notes per site, such as "Click button "Search" ran,
but the page did not change", are kept on this computer, and the next `reflex`
loop or `navigate` on that site gets them (`site_notes`, marked as data). Notes
are built from the loop's own steps, never from the goal or what the model
writes, and lose typed values, links, e-mail addresses, long numbers and
token-like strings first. The judge's request carries the loop's goal, the page's
title, its outline and the loop's last 12 steps. It reads the page text on screen
itself, up to 3,000 characters, so it sends that text even after a loop that read
only the parts the agent named. After a loop the agent asked to see, it also sends a
screenshot, but only if the screenshot switch is on, the decision model takes
images and the page may be captured (no password box showing, for example). The
loop's own answer is never changed.

**Help with one step.** With the decision model allowed to help the browser, it does two
things. When the agent describes an element instead of naming it, the model picks it on the
page. After a click, a typed entry or a page load, it can say whether the page changed as
expected. When the model is off, slow or unsure, the agent names the element itself, and the
step has no such note.

**Uploading a file.** The `upload` step puts local files into a file field
on the page (an `<input type=file>`, shown as `[file]` in the outline), given
the field's ref and each file's absolute path (or a folder or pattern, below).
It asks you on its own card in the chat with **Allow** and **Deny** that lists
every entry, marking a folder or a pattern, even on the default agent, unless you
trust all tools or YOLO is on. To skip that card on one site, pick "Trust <site>
for this chat: read, click, type, upload and run scripts" on the upload card
(or a script card) itself, or "Trust reading, clicking, typing and uploading on" that site from the
**Trust** menu of an approval card when your agent asks before each step (see
"Trust one site" below). Both store the same grant for the session; uploads
there then run without a card while the tab stays on that site.
The field can also be inside a frame that the page shows from another site, such as
an upload box from a file service. The files then go to that other site, so the card
names it ("To files.example.com, in a frame of the page") and offers to trust it.
Trusting the page around the frame does not cover the frame.
With either, a file in a folder the strict sandbox hides (such as `~/.config/gh` or
`~/.kube`) still asks, on Trust and YOLO too; in a run with nobody to ask, the step is
refused. The field must be shown and enabled, and each
file must be an ordinary file (not a link), at most 200 MiB, outside
the protected locations the agent can never read (credential folders, Kiro
Crew's own keys and policy). The browser gets a copy taken at the moment the
step was checked, kept in a folder only Kiro Crew can read, so the page sees the
file's own name and the bytes that were checked. The security log records the
path and size, never the content. A field that takes several files
(`multiple`) can get up to 100 in one step, 200 MiB in all; each file is checked the
same way, and two files with the same name are refused.

The step also takes a folder or a pattern. A folder (such as `~/Pictures/trip`)
sends every ordinary file inside it, keeping its sub-folders, to a field that
picks a folder, where each file keeps its path under the folder's name, or to
a drop zone; hidden files and folders (names starting with
a dot) and links inside are skipped, never followed. A
pattern such as `~/Pictures/*.png` sends the files it matches, as if each were
listed. Either way one step is at most 100 files and 200 MiB, and a protected
file anywhere inside stops the whole step. For a page with no file field, the
agent can ask for the file picker a button opens (`via: chooser`: it presses
the button and fills the picker, which you never see) or drop the files on a
drop zone (`via: drop`), naming either by its ref or, for a zone the outline
gives no ref, by its position on the page. A folder goes into a field that
picks a folder or onto a drop zone, never into a plain file field or through
a file picker a button opens. Inside a frame from another site only a plain file
field works, not a folder, a file picker or a drop zone.

**Dark mode and screen size.** To check how a page looks, the agent can show
its tab as if your computer were in dark or light mode (`set_appearance`), or
give the tab another screen size, from 320 x 240 up to 3840 x 2160 CSS pixels
(`resize`). Each has a reset. Both change only a tab the agent opened, never
one of yours, and end when that tab closes, which happens when the chat ends.
They count as reading steps: "Trust reading pages on" a site covers them there.

**Scripts, DevTools commands and plain fetches.** When no step above fits, the
agent can run the browser engine's own three tools: `js` runs a piece of
JavaScript in its tab and returns the value, `cdp` sends one Chrome DevTools
Protocol command to its tab and returns the answer, and `http_get` fetches a
public web address as plain HTTP, without the browser's cookies, and returns the
page (a redirect comes back as its new address, which takes another step). Each one asks you on its own card in the chat with
**Allow** and **Deny**, even on the default agent, which runs other browser steps
without asking. All three, and `upload`, run without a card when you trust all tools or
YOLO is on, in every kind of session: your chat, a conductor's worker, a Bot, a turn
that a finished background job starts, a sub-agent run, a workflow's step, and a scheduled job.
A sub-agent run or a workflow's step follows the chat or job that started it, also after the job's own
turn ended, and a scheduled job follows its own approval mode, or YOLO for the whole gateway, whoever made
the job. With neither mode on, those two have
nobody to show a card to, so the step is refused, and a sub-agent run is told to report
it to whoever started it. A sub-agent run that an app started itself never runs these four steps. Outside
Trust and YOLO, `cdp` and `http_get` ask every time, whatever site you trusted,
and `js` also runs without a card in the agent's current tab on a site you trusted
for reading, clicking, typing and uploading; a page that tells the agent to run a
script or a DevTools command can then make it run one without asking. A `js` card
for the agent's current tab also offers "Trust <site> for this chat: read, click,
type, upload and run scripts", the same choice the upload card offers: it runs
the script and stores that grant, so later scripts in the current tab and uploads
on that site run without a card. A `js` that names another tab or frame, `cdp`
and `http_get` never offer it. These cards have no box to type an answer in:
press one of the choices. A long script scrolls in the card, up to about 20,000 characters,
and the line under it says how many lines are still to come. A long run of empty lines
is drawn as one marked row with their number.
One Allow runs that one step. A `js`, `cdp` or `upload` step in the
current tab also runs only while that tab is still on the site it was on when the card opened. With no dashboard window open to
answer it, the step is not run. The card says what the step can do:
`cdp` can read every site's cookies and control every tab. They work only on the agent's own tabs: naming one of your tabs is
refused, and a DevTools command that would hand the browser a file on your computer is
refused too (use `upload`). `iframe_target` finds an embedded frame from another site inside the
agent's tab, so `js` can run in it. The security log records which one ran, the DevTools command's name or
the fetched address without its query, and never the script, the values sent or
what came back. The answer has every cookie value masked, is redacted like page text and is cut at
18,000 characters. A DevTools command can still do anything the protocol allows in the
whole browser, such as read every site's cookies or close the browser, so only
approve one when you would trust the agent with your browser itself.

It **never types a password**. A password field is refused, and the live view
masks one, so a sign-in is always your step through takeover. While you type into it,
the masked box shows a ring, a caret and one dot per character, never the page's own picture.

**You came back late.** When the agent asks you for something on the live card (a sign-in, a
code, a robot check, a confirm), it waits ten minutes. After that the card says that there was
no answer in time and offers **Ask me again**: press it, and the agent looks at the page and asks
once more, then goes on.

**Trust one site instead of every tool.** The default agent runs browser steps
without asking. When your agent asks before each one, there is more than
"Trust all tools". Under **Trust** on that card you can trust the browser on the site the
step is on (its host name, such as `www.example.com`), for this session. A
reading step (open a page, read it, take a
screenshot) offers "Trust reading pages on" that site. A clicking, typing or
upload step offers "Trust reading, clicking, typing and uploading on" it, which
also covers reading. The
agent is asked again for any other site, when it asks you a question, when it
runs a series of steps on its own, for closing a tab, for `js` in another tab, for
`cdp` and `http_get`, and when the page has moved to another site since you
trusted it. "Trust all tools
for this session" is still there when you want it.

Reading a page it can already reach is cheaper than driving it, so a request that
only needs the text of a public page may be answered without the browser at all.
Driving it is for the cases that need interaction, a logged-in session, or a page
whose content only exists once its scripts have run.

## Local addresses open when you name them

Write or say the address in the chat, such as "open localhost:5173" or "look at
10.0.0.1:8080", with its port, and the agent's browser opens it there. The exact host and port
count, for that chat, until you close it or Kiro Crew restarts. What you write or paste counts, also in a code block
or a quote. Only you, on your own computer, can name one. A page, a file, a scheduled job, a
teammate, an app or the agent itself cannot do it for you: when
the message field holds text you did not write, such as an option you clicked or a draft brought
back, the agent asks you to write the address yourself. It asks too when your words went into the
turn that was still running (Steer); answer once it has stopped. Once named, the address is open to every turn of
that chat, also one that a teammate, a linked Slack chat or a scheduled job starts, and to the turn
that already runs while your message waits.

Otherwise the agent cannot navigate to `localhost`, a loopback address, or a literal
private-network, link-local or cloud metadata IP address. Those are where your own control
planes live, this dashboard among them, so driving one would let the agent reach
an interface it is not supposed to operate. Without your word only public HTTP(S) targets open,
plus the exact `host:port` origins you list under **Local addresses for the Preview tab
and Kiro’s browser** in **Settings → Browser → More** (a dev server you want it to check, say). The dashboard's own
port is refused even when named or listed, and so is every other non-loopback origin
(scheme, host and port) the gateway trusts as itself at the time, such as its
`dashboard.url` (and that host on the dashboard's port), a connected tunnel, its
tailnet name or a `KIROCREW_CORS_ORIGINS` entry. An address that reaches the
dashboard without being one of those (a private DNS alias, say) is not
recognised.

A host name is also looked up before it opens, and refused when an answer is
loopback, unspecified (`0.0.0.0/8`, `::`), IPv4 link-local (`169.254.0.0/16`) or
one of the cloud metadata addresses outside that range (`fd00:ec2::254`,
`fd00:ec2::23`, `fd20:ce::254`, `100.100.100.200`, `168.63.129.16`,
`192.0.0.192`), including the IPv4 address inside an
IPv4-mapped or NAT64 answer. A listed local preview origin is not looked up.
Other private, CGNAT, ULA, IPv6 link-local, `198.18.0.0/15` (fake-ip) and NAT64
answers are admitted, so this is not an intranet fence, and a successful
navigation is not proof that the destination is public. Through a proxy, the
proxy looks the name up itself, so the rule holds only as far as the proxy's own
destination rules: if the browser or `http_get` goes through one, set it to
refuse those same destinations.

## The live view

Frames stream only to your own dashboard session, over the connection it already
has, at up to 60 frames per second on a fast link. The stream adapts to the
link: on a slow one it drops the frame rate and quality first, then the size,
and climbs back when the link recovers. A page that is not changing costs
nothing, and so does a card that has scrolled off screen.

**Watch it big.** Expand (in the live card's menu) moves the view into the side
panel's **Preview** tab, with a Full screen button; on a phone it opens full
screen. The chat card folds to one line with **Bring back to chat**.

**Copy the address.** The copy button in the card's address bar copies the
page's full address, with any token in it already hidden. If your browser
refuses the copy, the card shows the address under its header to select by hand.

**Replay.** Each browsing turn is recorded so you can play it back: Replay on the
finished card opens the same big view at the start, with a timeline of what was
clicked, typed, scrolled and opened, and when. Click a marker or a step to jump
there, step forward and back, play at 1x, 2x or 4x, and go back to Live while
the turn is still running. Clicks, drags, scrolls and typing are drawn over the
picture where they happened. Recordings stay on this machine, readable only from
your own dashboard, under the data home in `browser-recordings/` (folders 0700,
files 0600). Password fields are painted over in every recorded frame, and a
frame whose password fields could not be located is not kept at all; what you
type during a takeover is kept only as a character count, and so is text the
agent types into a field the page names as secret, such as a one-time code or
a token field. Deleting a chat
deletes its recordings. `browser.recording.enabled`, `max_session_mb` and
`max_total_mb` turn recording off or cap its size.

**Stopping a task that runs on.** `browser.run.max_ops` (off by default) caps the
browser steps one chat runs; past it the next step is not run and the agent is told to
stop and say where it got to. `browser.run.max_repeats` (also off) caps how many times
in a row the same step runs with the same details (the same click on the same element,
the same scroll distance). Past it the next step is not run: the agent gets an
`Error (run_budget)` answer and tries something else. Any different step, typing
different text into one field, taking over the browser or starting a new chat counts
again from zero. A step held while you hold the browser is not counted.
`browser.run.max_minutes` (also off) caps how long one run lasts, counted from its first
step and including time between turns, as the step count does; past it the next step is
not run and the agent is told to stop and say where it got to. Set them with `kirocrew config set browser.run.max_ops 100`, `browser.run.max_repeats 5`
or `browser.run.max_minutes 30`.

**Fast mode.** When browser help is on (the **Browser steps: pick and check** row
on the Decisions card, under Settings → Developer → Feature Previews), the agent
can run a quick loop of many small moves (a game, a long form). The live view
then shows "Fast mode: N moves · rate", a bar for how much of its step or time
budget it has used, and, when it stops, why. Take over stops it at the next
move. Its many steps fold to the last few in the step list. Each decision of the
loop sends the decision model what the agent gave the loop (the goal, any facts,
the moves and values it may use and when to stop), the page's title and up to
3,000 characters of the page text on screen, the parts of the page the agent
names, or both, under **Send outlines of the agent's browser tab**. A loop that
picks the elements it acts on also sends the page's controls with what its form
fields hold. Kiro Crew tries to leave out passwords and codes typed in form
fields, but can miss one, such as a code box the page builds without a real form
field. A loop the agent asks to see also sends a screenshot with each decision,
under **Also send screenshots of the agent's browser tab**, and a screenshot
shows whatever is on screen. Text that holds an API key or token in a known
format keeps its request from being sent, but a key the page shows in pieces, or
that a cut to a set length splits, can be sent in part.

**Settings → Browser → Show the live view in chat** turns the view off; under
**More**, **Quality** and **Max frame rate** set the picture. Password boxes are
always masked in the live view: `browser.live.mask_passwords` has no control on
the page and stays on unless set with `kirocrew config set`.

## Preview tab

The side panel keeps one browser surface of its own: the **Preview** tab, for a
local dev server the agent started for you. It opens only the origins listed
under **Local addresses for the Preview tab and Kiro’s browser** (Settings → Browser → More), and the agent does not drive it; an outside URL
there answers "Open this in your Chrome, or ask Kiro". An origin listed for
the tab is open to the agent's browser too, in every chat. A dev name you list there, such as
`myapp.test:80`, is for the agent's browser alone; the tab frames the `localhost`,
`127.0.0.1` and `[::1]` entries. Kiro's own Chromium is started with each listed
name that resolves nowhere on this computer (one mapped only in the hosts file of the
machine you browse from) resolved to `127.0.0.1`, so it still opens, by that name;
only its listed port is reachable. A listed name this computer resolves keeps its own
answer. Changing the host names in the list restarts Kiro's Chromium.
Your own Chrome or Edge is not started by Kiro and keeps resolving names itself.
Once the chat has browsed,
the tab has two modes, **Agent browser** (the expanded live view and replay) and
**Local preview**; switching to Local preview brings the live view back to the
chat. On a Bot's page the Agent browser shows the browsing of the Bot's own
sessions, one at a time with that session's name in its header, and a browsing
row in the **Sessions** tab offers **Live**, which opens that browser there.

In the desktop app you can add notes to a page in this tab. A note names the element
you pick, without what a field marked as secret holds. The picture attached with your
notes still shows the page as you see it, so remove it before you send if it shows a
code or a password you do not want in the chat.

## Settings → Browser

| Part | What it holds |
|---|---|
| Status card | which browser is connected and its state, Test, Disconnect |
| Main rows | **Which browser** (Automatic, Your Chrome, Kiro's Chromium), **Browser isolation** (shared, or isolated per chat), **Show the live view in chat**, and **Use <provider> sign-in** when your edition has a sign-in provider |
| **More** (collapsed) | **Quality**, **Max frame rate**, **Local addresses for the Preview tab and Kiro’s browser**, **Sign-in sites** (with a sign-in provider), **Engine** (versions, Download or Redownload), **Run with no window** |

What the rows do not say on the page:

- **Automatic** tries your Chrome, then Edge on Windows, then Kiro's Chromium. Picking
  one skips that order. **Your Chrome** also falls back to Kiro's Chromium when Chrome is
  not installed, when an organization's policy blocks remote debugging in it, and on a
  computer with no display.
- **Show the live view in chat** adds a live card to a turn that uses the browser. Click
  the picture to take over. On a slow link, **Quality** on Auto lowers the frame rate
  before the sharpness, and nothing is sent while the card is off screen.
- **Run with no window** is for a machine with no display. Turning it off picks Kiro's
  Chromium, which opens a window when the machine has a display, except in the headless
  build some Linux machines get. On **Automatic** the switch reads off too, and Kiro's
  Chromium can still run without a window.
- **Use <provider> sign-in** signs in Kiro's own browser only, never your Chrome. The agent
  may be able to read that sign-in's cookies there. **Sign-in sites** limits where it is
  used when the browser starts; `example.com` covers its subdomains.
- **Engine**: Browser Harness drives the browser, and Kiro's Chromium is used when no
  browser of yours can be. Both stay in Kiro's own folder.
- Chrome's Allow prompt never times out, and Chrome asks again after it restarts.
- Browser Harness's usage data and cloud browser are off, and no setting turns them on.

On a first visit the card at the top has the one next step, such as installing the engine or
connecting your Chrome. To use Kiro's own Chromium instead, pick **Kiro's Chromium** under
**Which browser**.

## Related docs

- [Dashboard](dashboard.md): the side panel and where its tabs live
- [Computer use](computer-use.md): driving native desktop apps rather than a web page
- [Artifacts](artifacts.md): keeping a screenshot or a page the agent produced
