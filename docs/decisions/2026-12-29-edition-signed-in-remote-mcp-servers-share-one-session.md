# An edition-signed-in remote MCP server is reached over one shared session

Summary: A remote MCP server an edition sign-in provider serves is reached by every runtime eligible for shared backends (not a session confined beyond `standard`) over one upstream session the gateway keeps, bound to the signed-in account; other remote servers stay per chat, and the sharing switches keep the per-chat bridge. Supersedes in part the 2026-11-27 sharing entry (its remote-server sentence).
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-29
Supersedes: 2026-11-27-mcp-server-sharing-has-no-launch-approval.md (in part: the "a remote server stays per chat" sentence, for edition-signed-in remote servers only)

## Decision

A remote MCP server whose url an edition sign-in provider serves (the gateway
person's own sign-in) is reached by every agent runtime eligible for shared
backends over ONE upstream session that the gateway keeps. A session confined
beyond the default `standard` sandbox tier keeps its per-chat bridge, as the
2026-11-27 entry says for every shared backend. Every other remote server stays per chat: a
proxy-only url, a legacy `sse` entry and an entry with static headers.

The operator's switches apply unchanged. Sharing off for the whole Kiro Crew, or
that server turned off or kept one per chat, keeps the per-chat bridge.

The share is bound to the signed-in account. When the person switches account,
the gateway ends the old upstream session, drops its bearer and opens a new one
as the new account before it admits the next call.

## Why

- The hosted server caps sessions per account. With one session per runtime, 13
  runtimes opened 13 sessions and the runtimes past the cap were refused with 429.
- One gateway is one person, so one session is the right number.
- The sharing switches are the operator's only control over sharing; a share that
  ignored them would take that control away.
- A bearer is kept until it expires, so without the account binding a switch of
  account would keep calling as the previous account.

## Scope

- Only a url an edition sign-in provider serves, and only when the gateway is
  reachable by the runtime's bridge; otherwise the per-chat bridge runs as before.
- The runtime holds no token. It sends its own session key with each request, read
  fresh, so a chat that claims a warm runtime is the one the gateway sees.
- Stdio servers and their sharing are unchanged.

## Evidence

- Maintainer decision restated on the pull request that adds this entry: https://github.com/kirodotdev/KiroCrew/pull/62019#issuecomment-8197124647
- The change it records: https://github.com/kirodotdev/KiroCrew/pull/60025
