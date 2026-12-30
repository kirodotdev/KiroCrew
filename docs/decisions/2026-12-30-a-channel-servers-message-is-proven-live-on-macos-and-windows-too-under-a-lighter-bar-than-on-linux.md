# A channel server's message is proven live on macOS and Windows too, under a lighter bar than on Linux

Decided by: DECIDER_PLACEHOLDER
Date: 2026-12-30

## Decision

A message that the channel server process Kiro Crew itself started received from Slack or WeCom in its current run counts as proven live on Linux, macOS and Windows. What such a message may do is what the earlier entries say, the same on every system.

The maintainer's words: "QUOTE_PLACEHOLDER"

What the proof covers on each system:

- **Linux:** no other process of the user can forge a message from inside the sandbox, a debugger included.
- **macOS:** the same, except by attacking the memory of the server or the gateway.
- **Windows:** no program can forge a message by using the network, the files or the keys. A program that attacks the server's memory or handles can.

How the pull request applies it:

- The server makes a secret at each start, hands it to the gateway over a private channel it inherited, and signs each message with it. That is the proof Linux already had. Linux keeps its extra step, which closes the server's memory to other processes of the user.
- Any doubt still means not live: no secret, a short one, a late one or a signature that does not match.
- The Rust Slack server hands over no secret, so its messages still ask on every system.

## Why

- With a card for each tool call and each text reply, a Bot on Slack or WeCom cannot be used from there on macOS or Windows.
- macOS and Windows have no call by which a process closes its memory to its own user's other processes. Waiting for one would leave those systems out for good.
- A program that can attack the server's memory can attack the gateway's too, which holds more than one connection does. On Windows an ordinary chat runs with no sandbox and can already get the owner's dashboard credential.
- No entry is replaced, so there is no `Supersedes:` line. The entries of 2026-12-18, 2026-12-20, 2026-12-21 and 2026-12-29 say "proven live" and name no system.

## Evidence

- EVIDENCE_LINK -- the record of this decision on GitHub.
- `docs/guides/windows-install.md` -- what an unconfined chat on Windows can reach.
- `docs/system-specs/modules/channel-host.md`, "What the proof covers on each system".
