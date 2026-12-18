---
title: Let a Bot's workers keep named user MCP servers, off by default
summary: "Nothing built; answers [#51501](https://github.com/kirodotdev/KiroCrew/issues/51501). Verified at `8265a01770`: `_claude_session_meta` (`acp/client_claude_session.py`) sets `strictMcpConfig` for a Bot's own chat, its workers and a session with a held MCP limit, so the user's MCP servers do not start there; this proposes a per-Bot `user_mcp_servers` allow list, empty by default, with an `mcp__<server>` ask rule for each name."
status: draft
author: tim-fin
created: 2026-12-12
last-audited: 2026-12-12
audited-at: 8265a01770
doc-pr: 51684
implementation-prs: []
tracking-issues: [51501]
supersedes: []
superseded-by: []
---

# RFC: Let a Bot's workers keep named user MCP servers, off by default

**Status:** draft. Nothing built; it changes no code. It answers
[#51501](https://github.com/kirodotdev/KiroCrew/issues/51501) (`tier:T3`, parked), as the
maintainer asked. It moves a trust boundary, so it needs a maintainer's design sign-off.
Every claim was checked at `origin/main` `8265a01770`; citations name a file and a symbol.

## Summary

On the Claude Code backend, a Bot's own chat and its workers start only the MCP servers
that Kiro Crew sends. Claude Code's strict mode drops the user's MCP servers: the
claude.ai connectors, the servers in the user's Claude Code config, and plugin servers.
This RFC keeps strict mode as the default. It proposes one owner setting, off by default:
a per-Bot allow list of user server names. Each allowed server stays behind Kiro Crew's
approval gate. Kiro Crew also tells the person which servers it dropped.

## What main does today

`_claude_session_meta` (`acp/client_claude_session.py`) sets `strictMcpConfig` for:

- a Bot's worker (`members.is_crewmate_worker_session`);
- a Bot's own chat and a conductor, by agent (`MATE_CONDUCTOR_AGENT`,
  `template_mcp_additions.INSTALLER_MERGED_TEMPLATES`);
- a session whose Bot has a held limit on MCP (`mate_held_rules.claude_holds_mcp`). The
  code says why: the held `mcp__<server>` asks name only the servers Kiro Crew sends, and
  an allow rule in the user's settings could run any other server unasked.

The rule for a Bot's own chat follows the decision record
`docs/decisions/2026-11-04-conductors-stay-simple-and-new-abilities-go-to-workers.md`.
No setting changes it. The session logs no drop, and the generated 0.15.0 release notes
have no line for it. Users who updated from 0.14.x lost their servers with no notice.

## Proposal

**1. A per-Bot allow list.** A new Bot ability, `user_mcp_servers`, holds a list of user
server names. It is empty by default, so nothing changes for anyone who does not act.
Only the owner can edit it, on the Bot's Abilities page. A Bot cannot add a name to its
own list: `request_capabilities` can only ask the owner.

**2. Workers first, the Bot's own chat only by a new decision.** The decision record says
that new abilities go to workers. So the list applies to the Bot's workers. To also apply
it to the Bot's own chat amends that record. This RFC asks for that as a separate,
explicit decision (open question 1). It does not assume it.

**3. Two delivery routes, by server kind.**

| Server kind | Route | Strict mode |
|---|---|---|
| A server in the user's Claude Code config or a plugin | Kiro Crew reads the named entry and sends a copy in the wire array | stays on |
| A claude.ai connector | Only Claude Code can start it, with its own sign-in | off for that session |

The first route keeps strict mode on and needs no new trust in Claude Code's settings.
The second route is the hard one. Phase 3 below takes it only if the checks in
"What is hard" hold.

**4. Every allowed call reaches the gate.** For each allowed server, Kiro Crew adds an
`mcp__<server>` rule to `permissions.ask` in the flag-tier settings. This is the same
method that `_bridged_server_asks` uses for Kiro Crew's own Connections today. In Claude
Code, an ask rule outranks an allow rule, so a user's allow rule cannot run the call
unasked. The call then meets Kiro Crew's own gate: the denied-command rules, governance,
the audit log and the owner's approval mode. A Bot with a held MCP limit keeps its held
asks, and the allowed names join them.

**5. A notice in the Bot's chat.** When a session starts, Kiro Crew names each user server
that it kept out, and says why: not on the list, or strict mode. The record follows
`rfc-worker-mcp-withhold-record.md`: a new reason code, `not_on_bot_list`, in the
`withheld` bucket, and the same three Bot surfaces read it. A server that Kiro Crew
cannot name (see below) gets one general line instead.

**6. Docs and notes.** A release-note line says that Bot chats and Bot workers on Claude
Code start only the servers that Kiro Crew sends. A new section in `src/kiro_crew/docs/connections.md`
explains the allow list, the two routes, and how to add a server on the MCP Servers page.

## What is hard

- **Kiro Crew does not know connector names before the start.** Claude Code fetches the
  claude.ai connectors from the account. An ask rule needs the name, and the tool prefix
  (`mcp__claude_ai_<Name>`) comes from Claude Code's own name normalization. The design
  uses only names the owner typed, so an ask exists for each allowed name. But Kiro Crew
  must spell the prefix as Claude Code does, and a test must pin that spelling.
- **Strict mode is all or nothing.** With strict mode off, Claude Code also starts every
  other user, project and plugin server. `disabledMcpjsonServers` covers project servers
  only. We have not confirmed that a flag-tier setting can switch off a user-scope server
  or an unlisted connector. If none can, Phase 3 must fail closed: after the start, Kiro
  Crew reads the host's MCP status frame and ends the session before its first turn when
  a server outside the list is live.
- **Kiro Crew becomes a second reader of Claude Code's files.** Phase 2 copies each
  allowed entry into the wire array. It reads two sources only: the user-scope
  `mcpServers` map in `~/.claude.json`, and the `.mcp.json` file of an installed plugin.
  It reads no project or local scope. Claude Code owns these files, and their format can
  change. The default is to refuse a missing or malformed entry. Kiro Crew then keeps
  out that one server, and the `withheld` notice names it. The session still starts
  without that server.
- **Auto approval.** The default approval mode approves calls automatically. An ask rule
  makes the call reach the gate. It does not make a person approve it. Open question 3
  asks whether these calls should always wait for a person.

## Alternatives considered

| Option | Cost |
|---|---|
| Keep the status quo | Safe, but claude.ai connectors cannot reach a Bot by any route. Users get no notice. |
| Add the server as a Kiro Crew Connection (`crew_oauth`) | Needs a separate OAuth app per vendor and a preview flag. It is a second sign-in, and some vendors are not in the catalogue. |
| Send the step to a plain chat | Works today, but the Bot loses its memory and its goal for that step. A person must copy the result back. |
| One global switch for all Bots | Simple, but it opens every user server to every Bot. A per-Bot list is narrower and easier to audit. We prefer the list. |

## Phases

1. Notice, release-note line and docs section. No behaviour change. These can ship as
   bug fixes, without this RFC.
2. The allow list for config and plugin servers on workers, with strict mode kept on.
3. Claude.ai connectors on workers, only if the checks above hold.
4. The Bot's own chat, only if a maintainer amends the decision record.

## Risks

- This moves a trust boundary. A Bot gains servers that can read and write in outside
  systems, with the user's own sign-in. A wrong list can expose data to a Bot that the
  owner did not mean to trust.
- A spelling mismatch in the ask rule lets a call run on the user's allow rule. The test
  in "What is hard" must guard it.
- Each worker starts its own copy of a stdio server. The host memory guard must count it.

## Open questions

1. Will a maintainer allow the list on a Bot's own chat, or only on its workers?
2. Can a flag-tier Claude Code setting switch off a user-scope server or a connector by
   name? If not, is the post-start fail-closed check enough? That check runs only after
   the start. An unlisted server is live before Kiro Crew ends the session, so its
   startup side effects have already run. This window is part of the decision.
3. Should a call to an allowed user server always wait for a person, whatever the
   approval mode? A yes conflicts with the rule that YOLO and Trust stay unbound. Only a
   new decision entry that supersedes
   `docs/decisions/2026-12-08-yolo-and-trust-all-answer-override-cards-and-confirm-asks.md`
   and `docs/decisions/2026-12-12-yolo-also-answers-the-held-override-rules.md` can
   change that rule.
4. Should the notice and the release-note line ship now, as a fix for the 0.15.0 change?
