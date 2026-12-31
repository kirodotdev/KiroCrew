# A channel server's message is proven live on macOS and Windows too, under a lighter bar than on Linux

Decided by: Zezhen Xu (maintainer, @CrysisDeu), as recorded by the maintainer's agent
Date: 2026-12-30
Summary: A message that the channel server Kiro Crew itself started received from Slack or WeCom in its current run counts as proven live on Linux, macOS and Windows; macOS and Windows use a lighter check, which does not cover a program that attacks the server's memory.

## Decision

A message that the channel server process Kiro Crew itself started received from Slack or WeCom in its current run counts as proven live on Linux, macOS and Windows, with a lighter check on macOS and Windows than on Linux.

On 2026-12-31 the agent put three points to the maintainer in chat: live Slack and WeCom messages follow the chat's Trust on macOS and Windows too; the check there is lighter, so a program that can change the server's memory could pose as a listed person; and the risk is higher on Windows, where ordinary chats have no sandbox. The maintainer told the agent to add the record. The agent took that as a yes to all three. Its comment on the pull request holds the points and the quote: https://github.com/kirodotdev/KiroCrew/pull/62667#issuecomment-8255262728

That comment is the agent's. When this entry was written there was no comment in the maintainer's own words, which rule 4 of this directory's README asks for.

The rule, as an agent wrote it down on the issue:

> **macOS and Windows use a lighter check than Linux** for whether a channel message is live, for WeCom and Slack. Kiro Crew counts only messages from the channel server it started itself. A program that reads or changes that server's memory is not covered there. On Windows ordinary chats run without a sandbox, so this includes a program that a chat runs. Linux keeps its stricter check.

What a live message may do is what the earlier entries say, the same on every system.

How the pull request applies it, in the agent's words:

- **Linux:** no other process of the user can forge a message from inside the sandbox, a debugger included.
- **macOS:** the same, except by attacking the memory of the server or the gateway.
- **Windows:** no program can forge a message by using the network, the files or the keys. A program that attacks the server's memory or handles can.
- The server makes a secret at each start, hands it to the gateway over a private channel it inherited, and signs each message with it. That is the proof Linux already had. Linux keeps its extra step, which closes the server's memory to other processes of the user.
- Any doubt still means not live: no secret, a short one, a late one or a signature that does not match.
- A server that hands over no secret is believed nothing, so its messages ask. In this change that is still the Rust Slack server, on every system.

## Why

These are the reasons the agent gave for the rule, not words of the maintainer:

- With a card for each tool call and each text reply, a Bot on Slack or WeCom cannot be used from there on macOS or Windows.
- macOS and Windows have no call by which a process closes its memory to its own user's other processes.
- A program that can attack the server's memory can attack the gateway's too, which holds more than one connection does. On Windows an ordinary chat runs with no sandbox and can already get the owner's dashboard credential.
- No entry is replaced, so there is no `Supersedes:` line. The entries of 2026-12-18, 2026-12-20 and 2026-12-21, and the WeCom entry of 2026-12-30, say "proven live" and name no system.

## Evidence

- https://github.com/kirodotdev/KiroCrew/pull/62667#issuecomment-8255262728 -- the three points and the maintainer's answer, recorded by the maintainer's agent.
- https://github.com/kirodotdev/KiroCrew/issues/62585#issuecomment-8206661647 -- the rule, recorded by the maintainer's agent on the issue (its rule 2).
- `docs/guides/windows-install.md` -- what an unconfined chat on Windows can reach.
- `docs/system-specs/modules/channel-host.md`, "What the proof covers on each system".
