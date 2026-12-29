---
title: Chat turn state file -- what changes on every turn leaves the transcript's first line, so an ordinary turn only appends
status: accepted
author: buluoray
created: 2026-12-26
last-audited: 2026-12-26
audited-at: aabdf93f9d8
doc-pr: 60524
implementation-prs: [60617]
tracking-issues: [57490]
supersedes: []
superseded-by: []
---

# RFC: Chat turn state file

**Status:** `accepted` by maintainer bolichen97 on 2026-12-27, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/60617#issuecomment-8125034285. The same maintainer
accepted the sentences on a turn that starts in an empty chat (sections 3 and 6) on 2026-12-28, in
https://github.com/kirodotdev/KiroCrew/pull/60617#issuecomment-8141724839. Step 1 of section 10
ships in [#60617](https://github.com/kirodotdev/KiroCrew/pull/60617). It
answers [#57490](https://github.com/kirodotdev/KiroCrew/issues/57490), which found the
cost, measured five layouts and recommended one, called a3. This RFC proposes a3 with two
differences (section 6). Claims about main were checked at `aabdf93f9d8`.

## 1. Problem

A chat is one file, `sessions/<stem>.jsonl`. Line 0 describes the chat, and each later
line is one message. A save can append new messages only while line 0 is unchanged.

Three facts on line 0 change on every turn: that a turn is running
(`turn_in_flight_generation`, `turn_in_flight_prompt`), when a person last wrote
(`last_user_at`), and when each participant last wrote (`participants[].last_at`). So
every turn replaces the whole file, several times. In a chat of about 50 MB of made-up
messages, one short turn writes about 207 MB. The cost grows for as long as the chat lives.

## 2. Goals and non-goals

Goals:

- An ordinary turn writes what it adds, however long the chat is. This holds for private
  chats, chats with guests and an app's chats too.
- No message is lost or saved twice, and no privacy setting is ever read as looser.

Non-goals:

- A tag, rename, pin, folder move, mute or close still replaces the file, once.
- A message queued while the agent is busy, and a tool row saved while the tool still
  runs, still replace the file. They are a later change.
- The size of the file.

## 3. Proposal

Each numbered rule is a sentence to accept or reject.

1. **Two ways to write.** A transcript is only appended to or replaced whole through a
   temporary file and a rename. It is never edited in place.
2. **The small file.** `sessions/.turn-state/<stem>.json` holds the three facts of
   section 1 and nothing else. It is replaced whole and readable by its owner only.
3. **No message text in it.** The message that opens a turn is appended to the transcript
   when the turn starts. The small file names that row by id.
4. **What stays on line 0.** Every field whose loss could hide a message, loosen privacy,
   reopen a closed chat or repeat work stays on line 0. A change to one still replaces the
   file at once.
5. **What a loss may cost.** Losing the small file, or reading an old one, may cost one
   missing or extra "interrupted" notice, or an older place in a list. Where the notice is
   missing, Kiro Crew may also not offer Resume, and may not continue the cut turn by
   itself after a restart. A person then has to ask again. It may cost nothing else.
6. **One reader and one writer.** One function reads the small file, and only the slot
   save writes it, under the transcript's lock. A test forbids any other access.
7. **No switch.** It is on for every chat, with no setting and no migration step.

### Which field goes where

| Field | Place | Why |
|---|---|---|
| running turn | small file | changes twice a turn; rule 5 says what its loss costs |
| `last_user_at`, `participants[].last_at` | both | line 0 keeps the value of its last whole write; the newer one wins |
| who the participants are | line 0 | tells a later start whether other people wrote here |
| `memory_mode`, `closed*`, creator, attribution | line 0 | privacy and access |
| memory store, execution context | line 0, written only when they change | they decide what a turn may read and run on |
| consolidation lease and progress | line 0 | an old value would repeat memories |
| `queued_prompts`, `deferred_notes` | line 0 | they hold text a person wrote |
| title, tags, folder, pin, model and the rest | line 0 | they change a few times a day |

### Order of writes

- **Turn start:** append the person's message, then write the small file, both before the
  engine is called.
- **Turn end:** append the reply, whose last row is marked `turn_end`, then clear the
  small file.
- **Turn end without that mark** (a cancel, an error), **or of a turn that started in an empty
  chat**: first write into the small file "this turn is over once row X is saved", then append
  the rows, then clear it.

A write that names a running turn is synced to disk. A write of times alone is not.

## 4. When the small file is lost, old or damaged

| State | What a reader does |
|---|---|
| missing, unreadable, too large, unknown version | uses line 0 alone |
| names another `created_at` (a chat made again under the same name) | ignores the file |
| a time over 5 s past the transcript's own modification time (a restored backup) | ignores that time |
| a turn whose rows the transcript does not hold | no notice |
| a turn whose rows are followed by `turn_end`, or by row X | no notice; the next save clears it |
| line 0 names a running turn too (an earlier release wrote it) | line 0 wins |
| the write fails | logs it; the messages are already saved |

"No notice" also means that the turn may not continue by itself. Two paths continue a cut
turn after a restart:

- A Slack code channel needs the mark (`_restart_turn` in `slack/code_channels/resume.py`).
  Without it the channel never continues the turn by itself.
- A planned restart or an update (`dashboard/restart_resume.py`) continues a chat that
  `is_turn_interrupted` calls interrupted. Without the notice, a turn cut after it saved
  some of its reply can look finished there.

The 5 seconds is a proposal. It allows for file systems with coarse clocks.

## 5. What happens to it with the chat

| Action | Small file |
|---|---|
| delete | deleted with the chat |
| move to trash | deleted, not staged; an earlier release refuses to restore a chat whose manifest lists a file it does not know |
| restore | none; the chat shows line 0's times until its next turn |
| export and import, app-host copy | left out |
| home-path rewrite on import | nothing to rewrite: it holds no path and is not in the archive |
| fork | the new chat starts without one |
| channel chat migrated to a new name | the later time is written to line 0; a running turn is dropped |
| left behind with no transcript | removed by the session sweep after one hour |

## 6. Compared with a3 in #57490

The layout, the measurements that ruled out the other four, and the idea of a conditional
clear come from #57490. There are two differences.

1. a3 keeps a copy of the opening prompt in the small file. Here the prompt goes to the
   transcript first, so no second copy of what a person wrote exists.
2. a3's conditional clear names a byte range and its checksum. Here it names a row id, and
   it is written only when the last row does not already say `turn_end`, or when the turn
   started in an empty chat. An ordinary turn therefore needs no extra write, and a whole
   rewrite of the file does not break it.

| The process dies | a3, as #57490 reports | This proposal |
|---|---|---|
| before the message is saved | not stated | the message was never taken; no notice |
| after the message, before the small file | not stated | message kept; no notice, and no automatic continue in a Slack code channel |
| while the engine answers | Resume | Resume |
| rows of the turn's end not saved | Resume | Resume |
| rows saved, clear not written | no false Resume | no false Resume, also after a cancel |

Without step X, the last case after a cancel did show one false Resume in our test. That
is why this proposal takes a3's conditional clear and does not rely on `turn_end` alone.

One gap stays, and main has it too. A periodic save that copied its rows just before the
turn ended may clear the mark just after. If the process dies before the closing save, the
end of the reply is missing, no notice says so, and the turn may not continue by itself.

## 7. Measured

A working implementation exists; it is not in a pull request yet. All runs used made-up
chats and the scripted stand-in engine on one Linux x86_64 host. Windows and macOS were
not run.

Bytes one ordinary turn writes, on the real turn runner (main `aabdf93f9d8`):

| Chat | 5 MB, before | 5 MB, after | about 50 MB, before | about 50 MB, after |
|---|---|---|---|---|
| ordinary | 15,562,998 | 868 | 154,916,013 | 868 |
| private | 10,374,994 | 868 | 103,276,928 | 868 |
| with a guest | 15,565,480 | 1,165 | 154,918,496 | 1,167 |
| an app's | 15,563,148 | 868 | 154,916,163 | 868 |

Whole-file writes on a real gateway, chat of about 50 MB (main `59e3b84bfd4`):

| Action | Before | After |
|---|---|---|
| short turn, chat already warm | 4 (206,761,340 bytes) | 0 (1,184 bytes) |
| turn with 3 quick tool calls | 4 | 0 |
| turn that streams for 15 s | 5 | 0 |
| first turn after opening, which also starts a memory pass | 6 | 6 |
| queue one message while busy | 1 | 1 |
| take a queued message off | 1 | 1 |
| tag, folder, pin, rename or mute | 1 each | 1 each |

## 8. Compatibility and rollback

There is no migration. A chat written by an earlier release is read as it is, and its first
save drops the old markers from line 0.

These were run, with the same made-up chats opened first by the new code, then by main
`59e3b84bfd4`, then by the new code again, for an ordinary and a private chat:

- **An earlier release opens a chat the new code wrote.** It ignores the small file. It
  shows every message, keeps the chat private and saves its next turn once.
- **It opens a chat whose turn was cut.** It shows the message without a reply. It does not
  add the "interrupted" notice.
- **It restores a chat the new code trashed.** The transcript comes back byte for byte.
- **The new code opens the chat again.** Every message is there once. The old small file
  adds no false notice.

One case can still add a false notice. If the earlier release answers and dies before its
next periodic save (up to 5 seconds), its reply has no `turn_end` mark, and the new code
may then show one notice for a turn that did finish. No message is lost. From reading the
code, a Slack code channel does not rerun that turn by itself: the channel's own record names
a later turn than the small file does, so the channel waits for a person.

An earlier release sorts by line 0's times, which may be older, until the next turn there.
A `git revert` therefore needs no data step. The leftover files are about 200 bytes each and
nothing reads or removes them after a revert.

Not run: a real power cut, Windows, macOS, and two releases open on one data folder at once.

## 9. Security

- The small file is less sensitive than the transcript: row ids, times and participant ids.
  It has the same owner-only permission, and it is never written or removed through a link.
- An agent that can write in the sessions folder could change it. It could then move a chat
  in a list, or add or remove one notice. In a Slack code channel it could make the last
  turn run once more after a restart. The same agent can do all of this today through
  line 0. The small file cannot change privacy, a close, an owner or a message.

## 10. Rollout

1. **One pull request:** sections 3 to 5. Exit: an ordinary turn in all four kinds of chat
   writes under 200 KB at about 5 MB and about 50 MB, and tests cover each crash row of section 6,
   retry, cancel, edit and resend, regenerate, and a Stop hook that continues. It cannot be
   cut smaller usefully: with any one part missing, the turn still replaces the whole file.
2. **Later:** queued messages and unfinished tool rows. That change needs its own answer to
   how an earlier release finds a queued message, so this RFC does not decide it.

[#57284](https://github.com/kirodotdev/KiroCrew/issues/57284) (a tool turn replaces the
file on each periodic save) does not depend on this RFC.

## 11. Alternatives

- **Edit line 0 in place, with padding.** #57490 measured torn and mixed reads of line 0,
  which also holds privacy.
- **A row for each change inside the transcript.** #57490 measured six whole rewrites after
  a restart, and a chat that does not rotate keeps the rows.
- **One SQLite table for all chats.** It lists chats faster (5.3 ms against 13.5 ms at 300
  chats in #57490) but adds one shared store to open, migrate and repair.
- **Leave it.** The cost stays proportional to the chat's length on every turn.

## 12. Questions for a maintainer

1. Is rule 5 the right limit on what a loss may cost: a missing or extra notice, a cut turn
   that waits for a person after a restart, or an older place in a list, and never a message?
   **Answer:** yes.
2. Does this count as large? A revert fully undoes the format (section 8), but
   `CONTRIBUTING.md` lists new persisted files. This RFC assumes that it does.
   **Answer:** yes, this counts as large.
