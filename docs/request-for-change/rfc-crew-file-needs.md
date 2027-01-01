---
title: A copied chat gets the files it needs from its hub
summary: "Nothing built; it changes no code, and it is not accepted yet; answers part of [#7577](https://github.com/kirodotdev/KiroCrew/issues/7577). A copied chat gets no project file or attachment today (`api_instances_send_session`); this proposes a consent card in the source chat, then your own Crew sends the chat's files to the Remote Crew over the tunnel and lists what it sent. Maintainers iamwhatever and bolichen97 answered most questions; still open: whether Trust and YOLO leave the card to a person, the 30 second check, and what turning the preview off stops. houtianlu's yes is still needed before code."
status: draft
author: CrysisDeu
created: 2026-12-31
last-audited: 2026-12-31
audited-at: c8361bdded
doc-pr: 63077
implementation-prs: []
tracking-issues: [7577]
supersedes: []
superseded-by: []
---

# RFC: A copied chat gets the files it needs from its hub

**Status:** `draft`. Nothing here is built or run. Code read on main `c8361bdded`.

**Job of this document.** A maintainer accepts or rejects one design: after you
send a copy of a chat to a Remote Crew, your own Crew sends that chat's files
too, once you allow it.

**Terms.**

- **Hub**: your own Crew, for example on a laptop. It holds the tunnel.
- **Crew**: the Remote Crew. It cannot reach the hub.
- **Source chat** and **copy**: the chat on the hub, and its copy on the crew.
- **Need**: a short record in which a copy says it lacks something.

## Summary

You send a copy of a chat to a crew, as today. A card in the source chat asks
whether to share that chat's files with that crew. One yes lasts 1 day. The hub
sends the files over the tunnel. If the copy lacks something later, it files a
need, the hub collects it, sends what your yes covers, and the copy goes on.
After each send, the source chat lists every file sent.

Fixed gateway code does all of this on the hub. No hub agent reads a need.

Decisions under review ([some are answered](#decided)):

1. One yes per source chat and crew, for 1 day, asked right after the copy. An
   unanswered card waits 7 days.
2. Which files that yes covers, and which are asked for by name.
3. A new change card kind that Trust and YOLO do not press, and a new kind of
   turn that wakes the copy after a send and follows the copy's Trust or YOLO.
4. A need cannot name a file, folder, branch or command.
5. File contents go over the tunnel, without git history and never through a Git
   host.
6. Two exceptions in the remote dispatch design, only for a chat a person copied:
   to "uploading source", and to "any new transport" for the file upload.

## Motivation

`POST /api/instances/{id}/send-session` copies the transcript and, when it can,
the engine's record of the chat. That record can already quote file contents. No
project file, local commit or attachment goes along. The copy knows
what was done and cannot continue it. Today you move the files by hand, or push
unfinished work to a branch first.

## Goals

- The copy continues work that exists only on the hub.
- You answer once, and later sends need no answer.
- You see exactly what left your machine.
- Closing the laptop after the first send does not lose the work already sent.

## Non-goals

- Bringing the chat or its changes back. See [Bring back](#bring-back).
- Moving a chat, or a lock so that only one side runs. #9703 was closed because
  move is not needed now.
- Live file sync, or a file browser.
- Sending git history. The first version sends file contents only.
- Sending sign-ins, tools or settings.
- Updating the crew. That stays a button, since it can stop other chats there.
- Any change to when an agent may use `crew=`.

## What exists, what is new

| Part | On main | New |
|---|---|---|
| Copy a chat | `api_instances_send_session`, `SshTunnelManager.send_session_bundle`, `api_chat_slot_import` | A link between the two chats |
| Card in a chat | `propose_in_slot`, and a lifetime per kind in `card_ttl_seconds` | One kind |
| Files a chat edited | `dashboard/session_files.py`, newest 200 (`MAX_SESSION_FILES`) | Used to pick files |
| Attachments | One shared upload folder (`_upload_dir`). The path on a message proves no owner | A record of which chat an upload belongs to |
| Secret checks | `is_sensitive_path`, `redact_credentials` | A scan before a send |
| Hub to crew | Small JSON calls over the tunnel (`peer_call`), and a streamed chat upload | A needs queue, and a streamed file upload that only the gateway can call. The browser proxy does not gain it |

## Design

### 1. The flow

1. You send a copy. The hub creates a random link id and keeps it with the source
   chat, the crew and the folder. The crew keeps it with the copy.
2. The source chat shows the card. You can answer now or leave it.
3. On yes, the hub sends the first files. The copy does not start by itself: as
   today, an arrival starts no turn.
4. You continue the copy. If it lacks something, its agent files a need and ends
   its turn.
5. The hub collects the need, checks it and sends.
6. The crew's gateway then adds one fixed line to the copy, "Files arrived in
   `<folder>`", and the copy continues. Only a need that the copy filed can cause
   this turn.

**The wake turn** in step 6 is a new kind of turn: the gateway starts it, not a
person. It uses the copy's own approval settings. Under Trust or YOLO it follows
the existing table
([2026-12-21](../decisions/2026-12-21-trust-asks-once-a-session-and-yolo-asks-only-for-the-held-class-in-every-session.md)),
and adds no exception to it. The PR that builds the turn adds its rows to
`test/test_trust_yolo_rule_table.py`. bolichen97 allowed the turn for a chat a
person copied ([Decided](#decided)).

If no yes is active at step 5, the source chat shows the card again, unless one is
already waiting there. A chat never has two of these cards open.
"Don't allow" stops new cards from that source chat until you open sharing from the
chat's menu.

### 2. The card

> **Share this chat's files with *my-crew*?**
>
> This Crew will send the files this chat needs without asking again, for 1 day.
> Anyone who can steer the agent on *my-crew* can read them.
>
> Folder `shop-app`: 312 files, 14 changed · 2 attached files, 1.1 MB
>
> **Allow for this chat** · **Don't allow**

That is the card once phase 2 ships. **In phase 1** the copy cannot ask again, so one
yes sends once. The card then says: "This Crew will send these files once. Anyone who
can steer the agent on *my-crew* can read them." It has no Stop sharing, because no
later send exists. A yes given in phase 1 never becomes a lasting one.

The card counts the whole folder, because the yes covers every tracked file in it,
and new files that git does not ignore.

**After each send**, the source chat shows "Sent to *my-crew*: 16 files, 1.3 MB,
14:05". It opens to every file name and size. **Stop sharing** is on the card
and on the list. It stops later sends. It cannot take back what was sent.

**The yes ends** 1 day after you press it, on Stop sharing, when either chat is
deleted, when the crew is removed, or when the source chat's folder changes or holds another
repository. Switching branches keeps the yes. The list names the branch.

The hub checks the yes again just before the first byte. Stop sharing cancels
waiting sends. Bytes already on their way may still arrive.

**A question waits 7 days.** That is one number for the card, the card that names
files, and the need behind them. When a need raises or finds a card, both end 7
days after the need. You can send a chat on Friday, close the laptop, and still
answer on Monday. The 1 day starts when you press, not when the card appears.

**Who presses.** Whoever may send a copy of that chat today. A stricter rule would
be one row in `OWNER_RULES` (`shared_crew/teammate_rules.py`), not a check here.

**The kind.** Change cards are decided to wait for a person in every mode
([2026-12-28](../decisions/2026-12-28-every-change-to-kiro-crew-itself-is-a-card-a-person-presses-in-every-mode.md)).
But this card changes no Crew setting, and a need can raise it without a turn a
person started. A new card also needs its own decision entry
([2026-12-22](../decisions/2026-12-22-only-the-owner-adds-an-approval-card.md)).
Maintainer bolichen97 allowed the card, and the wake turn in section 1, for a chat a
person copied ([Decided](#decided)). That Trust and YOLO leave the card to a person is
[still open](#open-questions).

### 3. What "all the data this chat needs" means

Code cannot know what a chat needs. It knows where a file is and where it came
from. The rule uses that.

| File | After your yes |
|---|---|
| In the project folder: tracked by git, or new and not ignored | Sent |
| Uploaded to this chat, by the gateway's own record | Sent. Uploads from before that record are not sent |
| Edited by the chat, inside the project folder | Sent, unless git ignores it |
| On Crew's protected paths (`is_sensitive_path`), such as `~/.ssh` | Never sent, never offered |
| Looks like a password, key or `.env` | Asks by name |
| Ignored by git | Asks by name |
| Edited by the chat, outside the project folder | Asks by name |
| Only read by the chat, or used in a shell command | Not known to Crew. The need says so in words |
| Project folder without git | Only attached and edited files, since the folder could be a whole home |

"Never" wins over "asks", and "asks" wins over "sent". "Asks by name" is a
second card with the exact file names. Its yes covers those files, with that
content, once.

Files that git ignores and that the chat did not edit, such as build output, are
never offered.

### 4. Secrets

`is_sensitive_path` runs before a file is opened. A protected path, or one that
cannot be checked, is not read. It does not cover a project's own `.env` or
`key.pem`.

So two more checks run on each remaining file: names such as `.env`, `*.pem` and
`id_rsa`, and the key patterns in `redact_credentials`. The patterns only detect.
A match holds the whole file back until you allow it by name.

These checks **miss** passwords in plain words, unknown key formats, anything
inside pictures, PDFs or archives, and private data. The card and the list are
the real control. The checks catch common mistakes.

### 5. What is packed

The hub sends **file contents, not git history**. History can hold a deleted
secret, and commit messages and names that no card showed. A git bundle can
come later, with its own check of every object in it.

- **First send**: every file that differs from the newest commit it shares with a
  remote branch, plus this chat's uploads. With no remote, all tracked files.
- **The crew cannot get that commit**: its need says "no copy yet", and the hub
  sends all tracked files.
- **A file list** goes with each send: path, digest, executable or not, and which
  files were deleted since the base. It names the base commit and the host and
  path of the remote, without user name, password or query.

Submodule and LFS contents are not sent, and the list says so.

Reading follows the source chat's own file-read policy, and stops if that policy
cannot be read. It follows no links and skips symlinks and hard links. Git runs
without hooks, filters or network. #12821 has these checks, and they are not on
main. An automatic send stops at 50 MB and at 10 sends a day.

The crew unpacks into a new folder for that send, refuses a path that leaves it,
and runs nothing. Each send stays as it arrived. The agent decides how to apply it
to its working copy, and nothing there is overwritten by the gateway. The hub's
files and branches are not touched.

### 6. The need

The tool exists only in a copy with a link.

| Field | Meaning |
|---|---|
| `kind` | "this chat's files", or "something else" |
| `have` | The last commit the copy has, or "no copy yet" |
| `note` | Up to 300 characters |

"Something else" covers a login, a tool or a newer version. The hub sends
nothing. The source chat shows the note as plain text from *my-crew*, without
links, and a person handles it.

### 7. The hub pulls

While a link is live, the hub asks that crew for needs every 30 seconds.

The remote dispatch design has this accepted non-goal: "Pushing anything from the
peer to the hub, or any new transport. This includes a long-poll pull and a worker
writing back to the hub (owner decision 2026-11-20)."

- **What stays.** The crew never calls the hub. The 30 second check is an ordinary
  short request that the crew answers at once, not a long poll. Maintainer
  iamwhatever is asked to confirm that reading ([open](#open-questions)). No
  dispatched worker writes back to the hub.
- **What needs an exception.** The streamed file upload from hub to crew uses the
  existing tunnel, but it counts as a new transport. See
  [Change to the remote dispatch design](#change-to-the-remote-dispatch-design).

Before a send, the hub checks: the link id and crew match, the yes is active, the
folder and repository are the same, something is new since the last send, and the
limits hold.

Every need ends with one result, shown in the copy: sent, nothing new, not
allowed, sharing stopped, too large, daily limit reached, or expired. The crew
ends a need by itself after 7 days, so a hub that is gone cannot leave a copy
waiting. Only "sent" starts a turn.

The hub stores the packed bytes and their digest before sending, and a retry sends
the same bytes. The crew stores the files, the result and the pending wake in one
step, then wakes the copy. If a crash leaves it unclear whether the wake ran, the
copy says "Files arrived" and waits for you.

The [browse request design](rfc-remote-crew-hub-browser.md) (#49705) needs the
same thing: the crew files a request and the hub collects it. Whichever is built
first builds the queue. The other adds a kind to it.

### 8. Failure cases

| Case | What happens |
|---|---|
| Laptop asleep | The need waits. The copy says "Waiting for your computer" |
| No active yes, you are away | The card waits up to 7 days, and the copy waits too |
| The yes ends while the laptop is asleep | Nothing more goes. The next need shows the card again |
| Laptop awake, yes given, you are away | Files go. You read the list later |
| Tunnel drops during a send | The crew drops the partial folder. The hub sends again with the same send id |
| Send arrived, but the answer was lost | The same send id returns the first result. The same id with other bytes is refused |
| Either gateway restarts | Link, yes, need, packed bytes and result are on disk, and work continues |
| Over 50 MB, or 10 sends used | Nothing is sent. The copy and the source chat say which limit, and when the next send can go |
| Files conflict with work on the crew | The agent sees both and resolves it. Nothing is overwritten |
| The crew runs an older version | No card. The chat is copied as today |

## Change to the remote dispatch design

Two non-goals in
[rfc-conductor-remote-dispatch.md](rfc-conductor-remote-dispatch.md) need an
exception. Both stay for dispatched workers. Both exceptions cover only a chat
that a person copied, after the yes on the card.

1. "Uploading source to the peer, or moving any large file between machines. The
   worker clones from the repo URL in its seed." The exception: that chat's own
   project folder and files may go.
2. "Any new transport", from the non-goal quoted in [section 7](#7-the-hub-pulls).
   The exception: one streamed file upload, from hub to crew, over the existing
   tunnel. The rest of that non-goal stays.

The first implementation PR adds a line there for each, linking here. This RFC
does not edit that document while it is a draft.

## Migration plan

Implementation starts only after this RFC is accepted and the
[open questions](#open-questions) are answered. Maintainer iamwhatever also asked for a yes from
houtianlu, which is still needed before any code.

| Phase | Ships | Done when |
|---|---|---|
| 1 | Link, card right after the copy, one send per yes, the list | The card says the files go once. On two real gateways, a copy gets an uncommitted edit, a committed edit, a deletion and a new upload. A planted `.env` is held back and asked for by name. Without a yes, the new upload route gets no request. After a kill on either side of the write, a retry leaves one copy of the files |
| 2 | Need, pull, automatic later sends, the fixed line, a yes that lasts 1 day, Stop sharing | The copy files a need, gets a file changed after the first send, and continues with nobody pressing anything. After Stop sharing, the same need sends nothing and the copy says why. With the clock 25 hours after the yes, a need sends nothing and shows one card, and a yes 3 days later still sends the files and wakes the copy. A hub that stays off ends in "expired". A kill around the wake never starts two turns |

Phase 1 is useful alone. Until phase 2, a crew that cannot get the shared commit
has only the changed files, and the copy says so. Both sit behind one Feature
Preview that is off by default. What turning it off stops is an
[open question](#open-questions).

### Bring back

Bringing the chat and its changes back to the hub is a separate change. It
revives #19440 by koenvincent, and #20548 tracks its button. Neither phase above
depends on it.

## Backward compatibility

Copying a chat works as before when the preview is off, when the crew is older,
or when you do not allow sharing. Existing copies have no link and get no card.
The bundle gains one optional field, the link id.

## Security considerations

The threat is an agent on the crew that follows hostile text, for example from a
web page.

| It tries to | Result |
|---|---|
| Name a file such as an SSH key | Not possible. A need has no field for it |
| Ask again and again | The same content is sent once. 10 sends a day |
| Ask for another chat's files | The link names one source chat |
| Forge a link | The hub made the link and checks its own record. A chat file never creates one |
| Persuade you in the note | Shown as plain text from the crew, without links. The card's own words are fixed |
| Get a file through a deleted commit | No history is sent |
| Read what you allowed and send it elsewhere | **Not prevented.** The card says who can read the files |

A crew whose machine is taken over can read everything already sent and ask for
later changes until the yes ends, at most 1 day after you press.

The link id is not a permission. The files travel under the credential the hub
already uses for that crew. The yes, the link and the list are stored on the hub
where an agent's tools cannot write them. Each yes, send and stop is audited,
with file names and no content.

## Alternatives considered

| Alternative | Why not |
|---|---|
| A git bundle now | It carries history and commit messages the card does not show |
| A temporary git branch | Every reader of the repository sees it, it can start CI, commits can stay reachable after deletion, and both sides need a Git sign-in |
| An agent on the hub answers the crew | It would read crew text while holding hub tools |
| Ask only when the first need arrives | If the laptop is closed by then, no yes exists and nothing can go |
| Ask at each send | You would have to be there, which is what this avoids |
| Owner action card | Trust and YOLO can answer it, and it ends after 1 hour |
| Tool approval card, or `ask_question` | Each belongs to a running agent turn |
| Send everything the chat ever read | Crew does not record it, and it can be anywhere on the machine |

## Prior work

| Work | Author | For this design |
|---|---|---|
| [#19440](https://github.com/kirodotdev/KiroCrew/pull/19440) bring a chat back | koenvincent | Closed, idle. The separate bring back step |
| [#12821](https://github.com/kirodotdev/KiroCrew/pull/12821) sub-agents on a crew | koenvincent | Closed. Its `remote_snapshot.py` packs tracked files safely. Reuse it, with credit |
| [#54539](https://github.com/kirodotdev/KiroCrew/pull/54539) files in a crew chat | vinaytiparadi | Open design. You attach a file yourself. Share the upload path |
| [#62925](https://github.com/kirodotdev/KiroCrew/pull/62925) Bots use `crew=` | donivatamazondotcom | Open design. Not needed, since no agent acts here |
| [#7577](https://github.com/kirodotdev/KiroCrew/issues/7577) move live work between crews | timwukp | The request this answers in part |
| [#9703](https://github.com/kirodotdev/KiroCrew/pull/9703) move a chat | jeeshofone | Closed. Move is not needed now |
| [#49705](https://github.com/kirodotdev/KiroCrew/pull/49705) a crew asks its hub to browse | smeyffret | Merged draft. Same queue |

## Decided

Maintainer iamwhatever answered these on 2026-12-31
([comment](https://github.com/kirodotdev/KiroCrew/pull/63077#issuecomment-8239721538)).

| Question | Answer |
|---|---|
| The two exceptions in the remote dispatch design | Yes, both |
| Do files ignored by git, and files outside the project folder, ask by name? | Yes |
| Is the card shown right after the copy? | Yes |
| How long does one yes last? | 1 day |

Author's note, not part of that answer: the 1 day takes effect in phase 2; in phase 1
one yes sends once.

Maintainer bolichen97 answered this on 2027-01-01
([comment](https://github.com/kirodotdev/KiroCrew/pull/63077#issuecomment-8277466633)).

| Question | Answer |
|---|---|
| May this card kind exist: once after a copy, again when a need finds no active yes, and once per group of named files? May the gateway wake the copy after a send that answers its need, in a turn that follows the copy's own Trust or YOLO by the existing table? | "Question 4: yes. For a chat a person copied, both are allowed: the new consent card for sharing the files of the chat, and the automatic turn that continues the copy when the files arrive." |

## Open questions

| Who | Question | Default |
|---|---|---|
| bolichen97 | Do Trust and YOLO leave this card to a person? The answer above does not say so in words | Yes |
| iamwhatever | The remote dispatch design rules out a long-poll pull. Is the 30 second check in section 7 OK? | Yes. Each check is a short request that the crew answers at once, so it is not a long poll |
| iamwhatever | What stops when the Feature Preview is turned off? | Every yes ends. Waiting cards, needs and sends are cancelled, and no copy is woken. Files already sent stay. Turning it on again brings no yes back |
