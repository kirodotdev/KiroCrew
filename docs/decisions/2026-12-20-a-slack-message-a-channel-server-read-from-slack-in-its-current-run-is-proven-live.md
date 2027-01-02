# A Slack message a Bot's channel server read from Slack itself in its current run is proven live, one read from history or sent again included

Summary: On a Bot connected to Slack through a channel server, "proven live" covers every message the Bot's own server read from Slack itself in its current run: off the socket, from an envelope Slack sent again, or from Slack's history on a backfill; a message read back from the server's own files (the journal, `inbox.json`), a `live` mark a file claims and a Stop press stay untrusted, and no time limit guards a backfill that re-reads an old message after the server's state files were changed.
Decided by: Joe Guo (maintainer, @iamwhatever)
Date: 2026-12-20

## Decision

The maintainer's text, unchanged:

> Maintainer decision, 2026-12-20 (Joe Guo, @iamwhatever), for a Bot connected to Slack through a channel server.
>
> Trust is set at the Bot level and has nothing to do with a catch-up read. A Slack message that the Bot's own server read from Slack itself in its current run is proven live: one taken off the socket, an envelope Slack sent again, and one read from Slack's history on a backfill. Posted by a person whose id is written in the Bot's allow_senders, it starts a turn that follows the chat's approval settings, as my 2026-12-18 decision says. That a backfilled or re-sent message started an untrusted turn is a bug.
>
> What stays untrusted: a message the server reads back from its own files (a journal row of an earlier run, a pending event in inbox.json), a live mark a file claims, a Stop press, and everything else the 2026-12-18 decision keeps untrusted.
>
> I accept one edge, with no time limit to guard it: the server can read an old real message of a listed sender again from Slack and treat it as proven. That happens when its state files (the backfill marks and the journal) were changed and it restarts, or when it reads a saved backfill gap again after its journal dropped that message's row. It replays a listed sender's own earlier words and names no sender Slack did not. A limit to messages newer than the server's start would leave a message sent while the server was down untrusted. Running backfill one at a time, and the handling of gaps and compaction, belong to the reconnect change.
>
> My words: "trust是bot level，和补读无关，所以这是个bug，直接修复，我可以发override"

## Why

- The maintainer's reason, from the text above: Trust is the Bot's setting, and how the server came to read a message from Slack has nothing to do with it.
- The 2026-12-18 entry says a message "the Bot's own server proved live" follows the chat's approval settings and "a message not proven live" stays untrusted. It does not say which messages are proven. The code and the channel host spec read it as a first socket delivery only. While the socket is down or reconnecting, every message arrives by a backfill or a re-sent envelope, so on a Bot set to Trust each message of a listed sender, the owner included, started an untrusted turn.
- No entry is replaced, so this entry has no `Supersedes:` line. The 2026-12-18 entry stays as written; this one says what its "proven live" covers.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/56205#issuecomment-7893492518 -- the maintainer's decision, posted on the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/pull/56205 -- the pull request that makes the change.
- https://github.com/kirodotdev/KiroCrew/issues/56202 -- the issue it answers.
- `docs/decisions/2026-12-18-a-listed-senders-live-slack-message-to-a-channel-server-bot-follows-the-chats-approval-settings.md` -- the entry whose "proven live" this one spells out.
