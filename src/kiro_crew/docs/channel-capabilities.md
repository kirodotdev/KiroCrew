# Channel capabilities

One table for the question every channel doc otherwise answers separately: does
this channel stream, does it render buttons, can it take a file, how long a reply
fits, and how long an approval prompt waits. Read it before you pick a channel,
or when a channel behaves differently from the one you are used to.

A ✅ means Kiro Crew supports that behaviour on that channel today, not that the
platform could support it.

## The matrix

| | Slack | Discord | Telegram | Teams | Webex | WeCom | Weixin | iMessage | Signal | WhatsApp | Feishu |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Streams the reply as it is written | ✅ | ✅ | ✅ | ❌ | ❌ | ✅ | ❌ | ❌ | ❌ | ✅ | ❌ |
| Edits a message it already sent | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ | ❌ |
| Adds emoji reactions | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ✅ | ✅ | ❌ |
| Accepts a file you send | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ |
| Sends a file back to you | ✅ | ✅ | ✅ | ❌ | ❌ | ✅ | ✅ | ❌ | ✅ | ❌ | ✅ |
| Sends an image the reply references | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ |
| Native widget (card, inline keyboard) | ✅ | ❌ | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Threads a conversation | ✅ | ✅ | ✅ | ❌ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Renders markdown tables natively | ❌ | ❌ | ✅ | ❌ | ❌ | ❌ | ✅ | ❌ | ❌ | ❌ | ❌ |
| Reply length before splitting | 3900 chars | 1900 chars | 4000 chars | 16000 chars | 1750 chars (7000 bytes) | 5120 chars (20480 bytes) | 4000 chars | 4000 chars | 2000 chars | 4096 chars | 4000 chars |
| Tappable choices per prompt | 10 | 125 | 25 | 5 | 5 | 0 | 0 | 0 | 0 | 0 | 0 |
| Approval prompt waits | 600s (config) | 600s (config) | 300s | 300s | 300s | — | — | — | 300s | 300s | — |
| Agent can message you first | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Dashboard link is two-way | ❌ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Answers a send with a message id | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ❌ | ✅ | ✅ | ❌ |
| Parses `@everyone`-style mentions | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

## Reading the rows

**Reply length** is where a long answer is split into more than one message.
Webex and WeCom cap in UTF-8 bytes rather than characters, so their character
figure is the byte budget divided by four — the worst case for non-ASCII text.
An ASCII-only reply on those channels fits far more than the character figure
suggests.

**Sends a file back to you** is what you receive from `file_send`. Slack has its
own upload leg; Telegram, Discord, WeCom, Feishu, Weixin and Signal deliver
through their `send_document`.
On every other channel `file_send` does not post into that chat: the file reaches
the dashboard card and, when Slack is connected, the Slack leg too (the session's
linked Slack thread, else your Slack DM with the bot). On WeCom the file arrives
as native media. On Feishu `file_send` in a direct message sends an image as an
image message and any other file as a file message; a group chat gets no file.
On Weixin an image up to 10 MB arrives as a picture and any other file as a file
message.

**Sends an image the reply references** is the inline path: when a reply names a
local image, the renderer uploads it and sends the picture instead of printing the
path. On WeCom a JPG or PNG up to 2 MB arrives as a picture and any other image as
a file. On Feishu an image in a direct-message reply arrives as an image message
(a group reply keeps the path). On Weixin an image up to 10 MB arrives as a
picture after the reply's text. Teams, Webex and WhatsApp send the
picture this way even though `file_send` has no leg on them.

**Tappable choices** is the total number of interactive options one prompt may
present. Above the cap, the remainder degrades to a numbered list in the message
body rather than being dropped. A channel showing `0` renders no widget at all —
see [Choices on a channel with no buttons](#choices-on-a-channel-with-no-buttons).

**Native widget** gates whether a channel builds its own platform control for a
tool approval or a choice list — a Block Kit block on Slack, an Adaptive Card on
Teams and Webex, an inline keyboard on Telegram. It is not the same question
as buttons: Discord shows ❌ here and still renders Approve/Deny buttons and
tappable `[OPTIONS:]` buttons and menus, which is what its `125` in the row below means.

**Dashboard link is two-way** means connecting the channel from the dashboard
marks the binding as an inbound target, so your reply in the channel continues
the same session. Where it is ❌ the link is outbound only — the dashboard can
push to the channel, but a reply there starts its own session. Slack is a special
case: it routes inbound traffic through its own thread index rather than this
marker, so a Slack thread does continue its session.

**Answers a send with a message id** (`returns_message_id`) is plumbing rather
than a feature you use: it says which convention the channel follows when a send
does not go out. Most platforms hand back an id, so an empty id there means
refused or dropped, and a multi-part reply stops instead of posting the rest
after a hole. WeCom's unprompted send and Feishu's reply carry no id at all, and
iMessage's bridge reports one only best-effort, so on those three an empty id is
the SUCCESS value and a real failure raises instead.
Kiro Crew reads the declaration wherever it has to judge delivery — a
dashboard-addressed send, an owner DM, a quoted inbound copy — so a ❌ here is a
different convention, not a missing capability.

**Parses `@everyone`-style mentions** (`mention_grammars`) decides whether text
the agent did not write gets a defang first: a zero-width space after every `@`
and every `<!`, so a quoted or model-authored `@everyone` cannot mass-notify a
room. Every channel gets it except Webex, which parses no broadcast grammar at
all and whose allow-list *is* email addresses — defanging there would make every
address the agent prints uncopyable.

## Choices on a channel with no buttons

Six channels show `0` tappable choices: WeCom, Weixin, iMessage, Signal, WhatsApp
and Feishu. On five of them the choices still arrive in full. WeCom, Weixin,
iMessage, Signal and Feishu turn the whole `[OPTIONS:]` list into numbered lines
in the message body, and you answer by typing the number as an ordinary message —
nothing to configure, nothing to tap, nothing dropped with the trailer. It is the same helper
that handles overflow on a channel that does have buttons
(`render_options_as_text` numbers every choice through `format_overflow`), so the
numbering reads the same everywhere.

**WhatsApp drops the list instead**, and that is a gap rather than a setting. Its
renderer removes a completed `[OPTIONS:]` trailer from the reply rather than
numbering it, so a question whose choices live only in that trailer arrives with
the choices missing. Nothing you can configure changes it today.

Tool approval is a separate question from choices, and it takes a different path.
WeCom, Weixin, iMessage and Feishu install no approval decider at all, so
in `interactive` mode a tool needing permission is refused rather than asked about.
WhatsApp and Signal do install one, so an approval — unlike a choice list on
WhatsApp — does reach you, as a numbered prompt you answer by typing `1`, `2` or
`3`, with the usual 300-second window.

## Approval timeouts

Only seven channels ask you at all. Slack, Discord, Telegram, Teams, Webex,
WhatsApp and Signal install an approval decider, so a tool that needs permission
produces a prompt and waits:

- **Slack and Discord: `agent.tool_approval_timeout_secs`** (default 600
  seconds), read through the same resolver the dashboard uses.
- **Telegram, Teams, Webex, WhatsApp, Signal: 300 seconds.**

An unanswered prompt is **denied**, never approved — the timeout never means yes.

The agent does not stop for that time. After 30 seconds (or after the whole window,
when you set your own `agent.tool_approval_timeout_secs`) it goes on with work that
does not need the call, and the prompt stays open. When you approve, the agent makes
the same call again, which then runs. On Slack, Discord and Telegram the prompt stays
open for up to 2 hours; past the time above it closes when you send the next message,
so your message does not wait for it. On Teams, Webex and WhatsApp it closes after the
300 seconds. On WhatsApp, answer with the number once the agent has gone on: a "yes"
is then a message to the agent. A gateway restart closes open prompts.

**WeCom, Weixin, iMessage and Feishu never prompt.** None of them can render
approve/deny controls, so in `interactive` mode a tool needing permission is
refused straight away: nothing is posted and there is no window to answer in. The
`—` in that row means exactly this, not "unlimited". To run tools on those
channels, set the approval mode to `auto` or `trust` — see the channel's own
guide.

`agent.tool_approval_timeout_secs` (default 600) governs the dashboard chat
path, Slack and Discord only. Changing it will not lengthen or shorten the window on any
other messaging channel.

In a dashboard chat, whoever or whatever wrote the message (you, a teammate, an app, a
linked channel), an unanswered card does not end anything: after 30
seconds (or after the whole window, when you set your own value) the agent goes on
with work that does not need the call, and the card stays open until you answer it.
If you approve, the agent makes the same call again, which then runs; the approval is for
that request alone, not for a message someone else sent. A turn that a second person wrote
in while it ran still waits for the whole window. If you
reject, your next message tells the agent. A gateway restart closes open cards, and the
chat says so; the call did not run, and the agent's next try draws a new card. A question
an MCP server asks itself still ends with the window.

## Owner DM targets

`send_message` has two different routes, and they differ in what they can reach.

The **owner-DM route** (`session=<channel>`) infers a recipient: it needs exactly
one allow-listed destination configured on that channel, and it needs the channel
to be able to send unprompted. **WeCom** and **Weixin** cannot use it: both fold
identities learned from inbound traffic into their send roster, so "the owner"
could resolve to any peer who once messaged the bot, and guessing is worse than
refusing.

In both cases the call falls back to a dashboard notification and says so
rather than reporting success. An ambiguous allow-list or a channel that is not
connected falls back the same way.

The **conversation route** (`channel_type`) addresses the conversation you are
already in rather than inferring a recipient, so it *does* work on WeCom and
Weixin. Add a destination id to aim it somewhere specific; the channel's
allow-list is re-checked when the message is sent.

## iMessage: when a reply goes out as SMS

`imessage.service` picks the service outbound replies use: `imessage` (the
default), `sms`, or `auto`. It is one channel-wide setting, not a per-conversation
one — every outbound reply uses it, whichever service the incoming message
arrived over. Any other value falls back to `imessage` when the config loads.

On the default, Kiro Crew names no service on the send at all, so the bridge uses
iMessage and the SMS path is never exercised. `sms` and `auto` are passed through
to the `imsg` bridge verbatim, and the bridge decides from there: `auto` is its
own per-send fallback to SMS when it cannot deliver over iMessage. Kiro Crew does
not probe the handle, so it cannot tell you in advance which service a given
number will get, and the reply carries no marker saying which one was used.

## Related docs

Per-channel setup, access control, and behaviour live in each channel's own
guide: [Slack](slack-integration.md), [Discord](discord-integration.md),
[Telegram](telegram-integration.md), [Teams](teams-integration.md),
[Webex](webex-integration.md), [WeCom](wecom-integration.md),
[Weixin](weixin-integration.md), [iMessage](imessage-integration.md),
[Signal](signal-integration.md), [WhatsApp](whatsapp-integration.md),
[Feishu](feishu-integration.md).

The contracts these values come from are described in
[`docs/system-specs/modules/messaging.md`](https://github.com/kirodotdev/KiroCrew/blob/main/docs/system-specs/modules/messaging.md),
the spec that owns
the channel-neutral transport contracts.
