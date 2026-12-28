---
title: WeCom file batching -- several files sent together become one turn
summary: "Nothing on main; it changes no code. Requested by a maintainer on [#43465](https://github.com/kirodotdev/KiroCrew/issues/43465): several files sent together on WeCom become one turn, where today `WeComDispatcher.handle_message` refuses a file that arrives while a turn runs and the WeCom channel server queues one event per message."
status: draft
author: yingyingzux
created: 2026-12-27
last-audited: 2026-12-27
audited-at: 700bf231cc
doc-pr: null
implementation-prs: []
tracking-issues: [43465]
supersedes: []
superseded-by: []
---

# RFC: WeCom file batching

- Status: draft. A maintainer asked for this design on [#43465](https://github.com/kirodotdev/KiroCrew/issues/43465) before any code.
- Related: #59291 (WeCom v2, one-to-one chats, merged), #51563 (WeCom group chats), #57887 (a DM steered into another person's turn under `dm_scope = "unified"`).
- Measured at `700bf231cc` (main, 2026-12-28 UTC). Statements about WeCom v2 come from reading its code and spec, not from a run against a real bot.

## 1. Summary

WeCom sends every file as its own message. When a person selects five files and presses send once, Kiro Crew receives five messages. The built-in channel answers the first and refuses the other four. WeCom v2 keeps all five but gives each its own turn.

This RFC proposes one rule for both: **files a person sends together reach the agent together, in one turn, and none is lost.** It has three phases. Each can ship or be dropped on its own.

1. Built-in channel: hold a file that arrives during a turn, instead of refusing it.
2. Built-in channel: wait briefly after a file, so files sent together share one turn.
3. WeCom v2: the same wait, producing one event that lists all the files.

## 2. Motivation

### 2.1 What a person sees today

Example: Ana selects five invoices on her phone, sends them, then types "add these up".

| | Built-in WeCom | WeCom v2 (preview) |
|---|---|---|
| Invoice 1 | Starts a turn | Starts a turn |
| Invoices 2 to 5 | Refused: "附件无法并入，请稍后重新发送" (cannot be added, please resend) | Kept, then one turn each |
| "add these up" | Steered into the turn about invoice 1, or refused | A sixth turn |
| Result | A total of one invoice | Up to six replies, the first five without the question |

In v2 today each reply also waits for a yes on the dashboard, so one send can ask the owner up to six times. #59835 proposes removing that wait for replies.

### 2.2 Current state in the code

- **Built-in, busy path.** `WeComDispatcher.handle_message` in `src/kiro_crew/wecom/transport_dispatch.py` clears `inbound.attachments` and asks for a resend when `sessions.is_busy(session_key)`. Steering carries text only.
- **Why it does not queue.** `docs/system-specs/modules/messaging.md` ("Mid-turn routing, queue receipts & cancel") says a held message would have to be answered against a request that was already answered.
- **A push path now exists.** `WeComClient.send_proactive` sends with its own request id and waits for WeCom to confirm it. `WeComClient.say` already tries it first, and every WeCom v2 reply is a push. A held turn can be answered this way.
- **v2 intake.** `on_message` in `src/kirocrew_channel_wecom/server.py` takes one chat's messages in order, fetches each file into memory, and calls `queue.add` once per message. The `files` field of an event is already a list.
- **v2 turns.** `src/kiro_crew/channel_host/deliver.py` holds an event while the session is busy. `docs/system-specs/modules/channel-host.md` states "one event per turn".

### 2.3 Evidence from daily use

The author has run a local patch of the built-in channel since 2026-11-27 (0.13 to 0.17). It holds and batches files as phases 1 and 2 describe. From the save times of the 133 files it received in 31 days:

- 45 files were saved within 3 minutes of the one before.
- 32 of those 45 (71%) came within 15 seconds, and 38 (84%) within 30 seconds.
- The largest group, split at 15 seconds, had 8 files.

This is one small installation. The times are when each download finished, not when the message arrived.

## 3. Goals

- G1. No file from an allowed sender is refused because a turn is running.
- G2. Files sent together, and text sent with them, reach the agent in one turn.
- G3. The person gets one short receipt per batch, not one per file.
- G4. A file that cannot be read is named, with the reason, and the others still go through.
- G5. A text message with no files is as fast as it is today.

## 4. Non-goals

- Group chats. They belong to #51563. Section 5.1 only keeps the batch key safe for them.
- Other channels.
- Larger limits. The 10 MB image, 20 MB file and 10-item limits stay.
- `/queue` for text on WeCom. Phase 1 would make it possible, but it is a separate decision.
- A new setting. The times below are constants until someone needs to change them.

## 5. Design

### 5.1 The batch

A batch belongs to one sender in one conversation, never to a session key. Under `dm_scope = "unified"` several people share a session key, and one person's files must not join another's (#57887 describes that problem for text). The same key keeps two people's files apart in a group later.

| Event | What happens |
|---|---|
| A file arrives, no batch open | Open a batch and start the download at once, because WeCom links expire after about 5 minutes |
| Another file arrives | Add it and restart the 15 s quiet timer |
| Text arrives while a batch is open | Add it, and shorten the wait to 5 s: text after files usually means "that is all" |
| The timer ends, or 3 minutes have passed since the first file | Close the batch and run one turn |
| An 11th file arrives | Close this batch. The file opens the next one |
| A turn is running when the batch closes | Hold the batch and run it when that turn ends |
| A command such as `/new` or `/stop` arrives | Runs at once, as today (Q3 covers the open batch) |

Files keep the order they were sent in, even when a later one finishes downloading first.

### 5.2 What the person sees

Copy stays short and says what will happen next.

| Moment | Message | Meaning |
|---|---|---|
| First file, nothing running | 📎 收到。还有文件可以接着发，发完我一起看。 | Got it. Send more if you have them; I will read them together. |
| First file, a turn is running | 📎 收到，不用重发。我回完上一条就看。 | Got it, no need to resend. I will read it after this reply. |
| Some files could not be read | 有 1 个文件没收到：report.pdf（超过 20 MB）。其他文件已收到。 | One file did not arrive: report.pdf (over 20 MB). The others did. |

There is one receipt per batch. This also matters for WeCom's limit of 30 messages a minute per chat.

### 5.3 Phase 1: hold instead of refuse (built-in)

A file that arrives during a turn is downloaded and held with any text sent beside it. When the turn ends, everything held from that sender runs as one turn, answered by push. No idle message waits longer than today.

In the example, invoice 1 is one turn and invoices 2 to 5 are the next. This alone fixes the loss in #43465.

**Exit criteria**

- With a turn running, four files sent by one person produce exactly one further turn that contains all four.
- Two people sharing a unified session never have files in the same turn.
- A failed download is named in the reply, and the other files are still in the turn.
- A cancelled turn or a gateway shutdown leaves no decrypted temporary file behind.
- One run on a real WeCom AI bot shows the held turn's reply arriving.

### 5.4 Phase 2: the quiet timer (built-in)

The first file also waits, using the times in 5.1. This is the product decision in this RFC: **a single file starts up to 15 seconds later than today**, in exchange for one answer about all the files. Typing a question after the file cuts the wait to 5 seconds.

**Exit criteria**

- Five files sent together, then a question, produce one receipt and one turn with five files and the question.
- One file alone produces one turn, no more than 15 s after it arrived plus any remaining download time.
- A text with no batch open starts its turn with no added wait.

### 5.5 Phase 3: WeCom v2

The WeCom server collects the batch before `queue.add`, and adds one event whose `files` list holds every file. The host does not change: it is still one event per turn. Sender and policy checks still run on each message before anything is fetched.

v2 already loses a message if the server restarts during a file's fetch (a known limit in #59291). Waiting 15 s makes that window longer. This phase is therefore blocked on saving the message before its files are ready, so a restart leaves a record instead of silence.

**Exit criteria**

- Five files and a question from one listed sender produce one event and one turn.
- A restart while a batch is open loses no message without a trace.
- Messages from two chats never share an event.

## 6. Backward compatibility

Phase 1 replaces a refusal with an answer. Phase 2 adds the wait described in 5.4. Phase 3 applies only where the `wecom_v2` preview is on. No stored data or config key changes, so each phase can be reverted. `src/kiro_crew/docs/wecom-integration.md` and `messaging.md` change with the code.

## 7. Security considerations

- Authorization comes first, as today. Nothing is fetched for a sender who is not allowed.
- Held files stay in the channel's existing temporary storage and are deleted after the turn, on cancel and on shutdown.
- A batch holds at most 10 files. The implementation must also cap how many closed batches one sender can have waiting, and tell the sender when the cap is reached.
- A member admitted only by `allow_all_users` still gets a turn with no tools.

## 8. Alternatives considered

- **Phase 1 only.** No added wait, and nothing is lost. The first file is still answered alone, often before the question arrives. This is the fallback if the wait is not acceptable.
- **Steer files into the running turn.** Steering carries text only, and the files may have nothing to do with that turn.
- **Let the host merge waiting events (v2).** This would change "one event per turn" for every channel, and the first file would still start alone.
- **Save files and pass their paths.** The local patch does this and allows 30 files. A turn with no tools cannot open a path, and the largest group seen was 8, so the existing limit of 10 is enough.
- **Recognize words such as "好了" (done).** The local patch does this too. It depends on language, and any text already shortens the wait.
- **Ask people to zip files.** Awkward on a phone.

## 9. Open questions

- **Q1. Which channel first?** The built-in channel is where files are lost today. If maintainers expect WeCom v2 to replace it soon, phase 3 could come first and phases 1 and 2 could be dropped.
- **Q2. Is a 15 s wait acceptable for a single file?** In the data above, 10 s would have covered 27 of the 45 close pairs, and 15 s covers 32.
- **Q3. What should `/stop` and `/new` do to files that are waiting?** Proposal: drop them and say how many were dropped.
- **Q4. Should a text wait a moment in case files follow it?** The local patch waits 3 s. This RFC leaves it out because it would slow every text message.
