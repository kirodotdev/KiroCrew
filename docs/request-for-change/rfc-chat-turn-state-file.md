---
title: Chat turn state file -- what changes on every turn leaves the transcript's first line, so an ordinary turn only appends
summary: "Accepted 2026-12-27 by maintainer bolichen97 in [the decision on #60617](https://github.com/kirodotdev/KiroCrew/pull/60617#issuecomment-8125034285); the two sentences on a turn that starts in an empty chat were accepted 2026-12-28 in [a second decision](https://github.com/kirodotdev/KiroCrew/pull/60617#issuecomment-8141724839). Its first rollout step ships in [#60617](https://github.com/kirodotdev/KiroCrew/pull/60617), the change that sets this row; queued messages and unfinished tool rows are open. Answers [#57490](https://github.com/kirodotdev/KiroCrew/issues/57490). Verified at `aabdf93f9d8`: a running turn, `last_user_at` and participants' `last_at` are on a transcript's first line, so every turn replaces the whole file."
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

> *Accepted by maintainer bolichen97 on 2026-12-29, as recorded in
> https://github.com/kirodotdev/KiroCrew/pull/61550#issuecomment-8182093748:*
> section 13 would take the close and the queued message out of
> this list.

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

> *Accepted by maintainer bolichen97 on 2026-12-29, as recorded in
> https://github.com/kirodotdev/KiroCrew/pull/61550#issuecomment-8182093748:*
> section 13 would change rule 4. `closed`, `closed_at`,
> `closed_id` and `queued_prompts` could also stand on a later line of the same transcript.
> They never leave the transcript. A change to them would then not replace the file, and
> their rows in the table below would change too.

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

> *Accepted by maintainer bolichen97 on 2026-12-29, as recorded in
> https://github.com/kirodotdev/KiroCrew/pull/61550#issuecomment-8182093748:*
> section 13 answers step 2 for queued messages.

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

> *Accepted by maintainer bolichen97 on 2026-12-29, as recorded in
> https://github.com/kirodotdev/KiroCrew/pull/61550#issuecomment-8182093748:*
> section 13 uses a row inside the transcript for two changes only,
> which an ordinary turn does not make, and says why the reasons above do not hold for them.

## 12. Questions for a maintainer

1. Is rule 5 the right limit on what a loss may cost: a missing or extra notice, a cut turn
   that waits for a person after a restart, or an older place in a list, and never a message?
   **Answer:** yes.
2. Does this count as large? A revert fully undoes the format (section 8), but
   `CONTRIBUTING.md` lists new persisted files. This RFC assumes that it does.
   **Answer:** yes, this counts as large.

## 13. Closing a chat, and its queue

Accepted by maintainer bolichen97 on 2026-12-29, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/61550#issuecomment-8182093748. Two changes came
later and were accepted by maintainer buluoray on 2026-12-29, as recorded in
https://github.com/kirodotdev/KiroCrew/pull/62434#issuecomment-8198283067: rule 12, which is
new, and in the first point of "Done when" the text after "200 KB". Before, that text was
"The first save after a restart may still replace the file once."

Today a close, a reopen and each change to the queue replace the whole chat file, because
they change line 0. In a chat of about 50 MB each one writes about 51.6 MB.

Each numbered rule is a sentence to accept or reject.

1. **One appended line.** A change to `closed`, `closed_at`, `closed_id` or
   `queued_prompts` that does not replace the file must append one state line to the
   transcript: `{"_type": "metadata", "after": "...", "state": {...}}`. `state` holds all
   four fields as they are after the change. A field that is not set is left out. `after` is
   a checksum of line 0 as it was at that moment.
2. **The last whole line is right.** A reader must use the last state line that ends in a
   newline, in place of these four fields on line 0. If its `after` does not match line 0,
   an older release changed line 0 later, and the reader must use line 0. A chat without a
   state line is read from line 0, as today.
3. **A torn line never counts, also not later.** If the process dies while it writes the
   line, the state before it must still hold. The next writer that finds a state line
   without its newline at the end must replace the file whole and leave that line out, so
   that no later append can complete it. If the disk has no room for that, its write fails
   and the file stays as it is. A message without its newline is kept, as today.
4. **Order.** The new messages of a save must be synced to disk before its state line is
   written. A message that leaves the queue because it starts is then never lost, but a kill
   between the two can leave it in both places. A state line speaks for the whole chat, so
   messages after it do not change it. One exception stays as it is today: activity in a
   channel after the close brings a channel chat's tab back. This is judged by the file's
   modification time, so the save that closes the chat must leave that time as it was before
   the save, its own messages included.
5. **On disk before "saved".** Kiro Crew must not answer that a chat is closed or reopened,
   or that a message is queued or cancelled, before the line is synced to disk. If the disk
   refuses, the action must still take effect in the running Kiro Crew, the answer must say
   that it is not saved yet, and the save must be tried again, also for a chat that is
   closed by then. Today a queued message is answered before it is written, and a close that
   cannot be saved fails and leaves the tab open. A queued message that today is kept only in
   memory, such as one past the limit for a saved queue, stays so, and this rule does not
   cover it.
6. **A whole write folds it.** Whoever replaces the file, also to change line 0 alone, must
   hold the transcript's lock, read the state from the file, apply its own unsaved change,
   put the result on line 0 and leave out every state line. An archive segment must never
   hold a state line.
7. **Nothing old comes back.** After a fold no older close and no cancelled message may be
   in the file. The save of an open chat that finds a message or a state line that it did
   not write must replace the file whole, as today. A single appended message need not. One
   case stays as it is today and is an exception to rule 6: the save of a chat that is open
   here writes it as open, also if another process closed it.
8. **It is never a message.** No screen, export, search, count, app or agent prompt may show
   a state line or count it. The raw view of an archive file shows that file as it is, and
   rule 6 keeps state lines out of it, apart from the exception in rule 9.
9. **Cancelled text stays until the next whole write.** The words of a cancelled message
   stay in the owner's own chat file until then. That is at the latest the first save after
   the chat is opened following a restart, or its deletion. In a chat that nobody opens
   again they stay. Today they go with the next save, normally within 5 seconds. One
   exception: a release that does not know the line can move it into an archive file when it
   drops lines from the chat file, for example to shorten a long chat or to rewind one. The
   words then stay there until that file is deleted. A backup, or the copy that is kept of a
   damaged chat file, holds what the chat file held, as today.
10. **Private and temporary chats.** What they do not write to disk today must stay off the
    disk.
11. **Two releases.** The first release must read and fold the line and must never write it.
    Only the next release may write it. There is no switch and no migration.
12. **Where the line is may be remembered.** Kiro Crew may keep one small file beside the
    index of its chat list. For each chat file it holds the name, the size, times and file
    number, how far the chat file was searched, a checksum of the last bytes before that
    point, and where the last state line begins, or that none was found. It must never hold
    the state itself or any words of a chat. It must leave out private and temporary chats,
    and drop the entry of a chat that becomes one or is deleted. Entries of chats that
    another release deleted go at the next start. It must not be written whole for each
    change. An update of Kiro Crew must keep it, unless its format or the format of the
    state line changed.

    It is only a shortcut. The searched point must be the end of a whole line. A reader may
    use an entry only if the chat file's size, times and file number are unchanged, or if it
    has the same file number, is not shorter, and the checksum matches. A remembered state
    line must also be whole and begin a line. The reader must then search everything after
    the searched point. In every other case it must search the chat file from the start.

    This file must be protected as the chat files are. Whoever can write it can hide a state
    line, as they can by changing the chat file itself. As an exception to rule 2, a reader
    may miss a state line that somebody writes by hand before the searched point.

### Measured for the two later changes

These are facts about code that is not released yet, not rules. They come from one Linux host
with a real gateway, a stand-in engine and made-up chats, one run each.

- *A memory pass.* It still replaces the chat file for its own marks on line 0. That write
  is not part of a change to the queue. Around such a pass, on a chat of about 50 MB, a
  queued message wrote 587 bytes and cancelling it wrote 112.
- *The first search.* Rule 12 sets no limit for it. It runs in the background, and its cost
  grows with the size of all chats together. With 12,000 chats of about 1.24 GB together,
  all saved chats were back after 17.1 s at the first start, against 11.8 s on main.
- *The place of the small file.* "Beside the index" names the folder only. The small file is
  saved also when there are too many chats for the index to keep rows.

### Why section 11 does not rule this out

Section 11 turned down a row for each change for two reasons. Both are about a row on every
turn.

- *Six whole rewrites after a restart.* They came from rows that sat in the part of the file
  a save copies unchanged. Here the first whole write folds them, so none stays there.
- *A chat that does not rotate keeps the rows.* The same fold removes them.

An ordinary turn writes no such line. A close is rare. The queue changes when a person, an
app, another chat or a heartbeat sends while the chat is busy, and again when that message
starts. The three facts of section 1 stay in the small file.

A second small file was considered. If somebody deleted it, a closed chat would open again
and queued messages would be lost. Deleting a file cannot remove a line in the transcript
alone. Only an older release can drop it, as the table below says.

### Measured for this section

A throwaway prototype, a real gateway with a stand-in engine, one Linux x86_64 host, one
run, about 50 MB of made-up messages. Windows and macOS were not run.

| Action | Bytes written today | Bytes written by the prototype |
|---|---|---|
| close | 51,638,749 | 115 |
| reopen | 51,638,667 | 35 |
| queue a message | 51,639,560 | 504 |
| queue a second one | 51,640,011 | 955 |
| cancel one | 51,639,560 | 504 |

Finding the line: 0.1 ms when there is one. When there is none, about 21 ms the first time
and under 0.2 ms after that. These runs had the file in memory already.

The prototype did not have `after`, the extra sync of rule 4, or the kept modification
time. `after` makes each line about 80 bytes longer.

### Going back to an earlier release

| Case | Back by one release (it reads the line) | Back by two or more (it does not) |
|---|---|---|
| a chat closed since the last whole write | closed | shown as open |
| a chat reopened since the last whole write | open | shown as closed, but open in the Slack session list |
| a message queued and saved since then, not sent | shown, and waits for a person | not shown |
| a message cancelled or sent since then | gone from the queue | waits for a person again if line 0 still has it |
| then the new release again | the same state | what line 0 says; if line 0 and the state line are both unchanged, the state from before going back |
| saved messages | all there, once | all there, once |

A release that does not know the line does not show it as a message. Its Slack session list
reads `closed` from the last metadata line, so it shows any chat with a state line as open.
Its own writes may delete the line or keep it. `after` is what stops a kept line from
overruling a later change. If such a release appends to a file that ends in a torn state
line, it completes that line, and an action that was never confirmed may then take effect in
the new release.

"Waits for a person" has one exception, as today: with the Shared Crew preview on, a restart
can start a waiting message by itself. After going back by two or more releases that can be
a message that was cancelled.

### Killed at each step

| Killed | After the restart |
|---|---|
| before the line is written | the state before it; the action was not answered as saved |
| in the middle of the line, or before its newline | the state before it, also after more appends |
| after the row of a queued message that started, before the line | the message is in the chat and also waits again |
| after the line | the new state; a closed channel chat may come back if the file's time was not put back yet, as today |
| in a whole write, before the rename | the old file with its line: the same state |
| in a whole write, after the rename | the new line 0: the same state |

### Done when

- On a chat of about 50 MB a close, a reopen, a queued message and a cancelled one each
  write under 200 KB. The first save after a restart, or after a chat is opened again, may
  still replace the file once, as today, also when that save is a close. The line that
  records the reopening does not count as that save.
- A test runs every row of "Going back to an earlier release" and of "Killed at each step".
  Each cell of the "back by one release" column must hold: the new release writes, the
  release before it opens the chat and saves, and the new release opens it again.
- A test asks every reader about one chat saved both ways, with the state on line 0 and on a
  later line, and the answers must be the same.
- A test fails when new code reads a transcript line by line and is not on the known list.
- Tests cover the other promises:
  - rule 2: line 0 changed by a release that does not know the line;
  - rule 3: a whole message without its newline is kept, and a full disk;
  - rule 4: the row of a queued message that starts is synced before the line that takes it
    off the queue, and a channel chat closed with unsaved messages stays closed after a
    restart;
  - rule 5: the sync comes before the answer, and a full disk gives "not saved yet", then a
    save, also when the chat is closed by then;
  - rules 6 and 7: after each way to replace the file or cut an archive, no state line and
    nothing old is left, also when a cancel could not be saved before; a message that another
    process wrote is kept; a chat that is open here stays open;
  - rule 9: cancelled words are gone after the first save following a restart;
  - rule 10: private and temporary chats;
  - rule 11: the first release never writes the line.

### Questions for a maintainer

1. May the words of a cancelled message stay in the owner's own chat file until the next
   whole write (rule 9)? In a chat that nobody opens again they stay. After going back by two
   or more releases they can also stay in an archive file until that file is deleted.
2. May going back by two or more releases show the chat as it was at the last whole write?
   A closed chat can then be open, a reopened one closed, a queued message missing, and a
   cancelled or sent one waiting again. The Slack session list then shows every chat with a
   state line as open. With the Shared Crew preview on, a cancelled message that waits again
   can be sent by itself. Going back by one release must do none of this.
3. May a kill or a power cut between two writes leave a message in the chat and also waiting
   in the queue (rule 4)? Today one file replace holds both, so this happens only in a Bot
   chat, which saves the row of a message while it still waits.
