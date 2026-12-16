---
title: An app update approves what gives the app nothing new; only Crew's sensitive grants wait
status: accepted
author: buluoray
created: 2026-12-15
last-audited: 2026-12-15
audited-at: a87c834931
doc-pr: null
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: An app update approves what gives the app nothing new

Status: accepted. The owner, buluoray, decided it on 2026-12-15, after updating Dev
Fleet from 1.0.1 to 1.1.5. The pod tools did not come back until they found "Approve new
permissions" on the app's detail page. Their words: the person has no need to approve
these new permissions, unless they are Crew's own important permission APIs. They added
the same day that every entitlement API counts as one of those.

## Problem

Every entry a new version adds to a staged grant family waits for the owner
(`manager_records._approved_grants_after_manifest_change`, `manager_install.update_app`).
Nothing reaches the app until the owner opens `/apps/detail/<app>` and presses "Approve
new permissions". Until then the new tools and routes fail. In the Dev Fleet case the
agent saw `no installed app declares the tool 'pod_ls'`: the four agent tools that 1.1.5
added waited for an approval the agent could not see.

Most of those entries add nothing. An installed app's page already runs in the dashboard
with the owner's session, so a new WebSocket event, a new link it previews or a new agent
tool of its own reaches nothing the app could not reach before. Asking about them teaches
the owner to press Approve without reading, which weakens the ask that matters.

## Decision

An update or a re-registration approves each entry its new manifest adds, unless
`apps/update_held_grants.held_on_update(app, family, entry)` holds it. A held entry waits
for the owner on the app's page, as today.

What stays held reaches past what the app can already do:

| What | Grant |
|---|---|
| Code outside the agent sandbox | `pods`, an `api` entry under `/api/terminal`, `/api/pods`, `/api/remote-control`, `/api/computer-use`, `/api/file-write`, `/api/deploy` and similar |
| The owner's credentials and sign-ins | `awsCli`, `githubCli`, `pullRequests`, `kiroOperations`, `slack`, `hostData`, `browserSites` (the owner's browser logins), `desktopCapabilities` (the screen), `harnessRequirements` (a run may move onto another harness and its sign-in), and `api` under the sign-in, secret, connection and messaging-channel areas |
| Security settings and gateway config | `api` under `/api/security`, `/api/governance`, `/api/hooks`, `/api/config`, `/api/mcp`, `/api/agent` (its config carries MCP server env and headers), `/api/agents`, `/api/apps`, `/api/webhooks`, `/api/skills/-/trust` and similar |
| Every session at once | `api` under `/api/session` and `/api/sessions` (the archive's transcripts, clearing all sessions, restarting them) |
| Approvals | `workerAutoApprove`, `unattended`, `browserRecipeWatch` (the run-by-itself yes of a watch recipe), and `api` under `/api/approvals`, `/api/session-control`, `/api/agent-ask` |
| The owner's other bots and their memory | `bots`, and `api` under `/api/memory`, `/api/members`, `/api/lessons`, `/api/knowledge` |
| The Crew API and every entitlement | every `crewApi` entry (it reaches the Crew API, which has its own consent), among them the bot scopes `bots:chat` and `bots:read` and the entitlement entries `github:run` (`github.run`) and `turns.unattended:<tool>` (`turns.unattended`); `api` under `/v1` and under the `/api` areas of the other entitlements (`/api/notifications`, `/api/crons`, `/api/workflows`, `/api/memory`, `/api/knowledge`, `/api/members`) |

The full `api` list is `HELD_API_PREFIXES`. An `api` entry is held when it covers, or lies
inside, one of them, so `/`, `/api` and a wildcard over them are held too. That includes
the app's own `/api/apps/<app>` namespace: the app reaches it with no entry, so an entry
there is one a built-in's host-grants row can hold for the owner.

Approved by the update: `events`, the chat contribution points (`linkPreview*`,
`linkOpen*`, `messageActions`, `composerActions`, `selectionActions`), `frameSources`,
`browser` (the app's own slots), `browserRecipes` (only on sites the owner approved),
`members` (the app's own bots), `reachableByUserSessions`,
`workflows`, `agentTools`, and every other `api` path. No `crewApi` entry is
approved by the update: each reaches the Crew API, which has its own consent.

The reading fails closed: a family that is not in `ROUTINE_FAMILIES` is held, so a grant
family added later waits for the owner until someone decides otherwise there.

## What this amends

Earlier accepted RFCs say an update holds what it adds. This decision replaces that rule
for every family it approves, and leaves each one as written for a family it holds:

- `rfc-app-agent-tools-third-party-grant.md`, item 4 ("an update that adds or changes a tool
  holds that tool back until the owner approves it on the app page"): an update now
  approves an added or changed tool, except one the owner turned off.
- `rfc-app-contribution-points.md`: an update now approves an added link-preview host or
  pattern, link-open host, message action, composer action or selection action.
- `rfc-app-sdk-browser.md`: an update now approves an added `permissions.browser` verb.
  `browserSites` stays held.

## What does not change

- An install. The trust card is the consent and approves what it shows, as today.
- An entry the replaced manifest already declared that the owner never approved. It keeps
  waiting. Only an entry the new manifest adds is approved.
- A replaced manifest that cannot be read. Nothing new is approved.
- An agent tool the owner turned off on the app's page. It stays off when a new version
  changes it.
- A built-in's owner-held entries (`builtin_owner_held`, such as Dev Fleet's
  `=/api/apps/dev-fleet/pod-relay`). They stay held.
- An adoption of a built-in record. It approves nothing new.
- An automatic update. It still refuses every widening (`update_consent`), because no
  person pressed anything. A follow-up can let it pass what a manual update approves.
- `sessionApproval` and `memberThreads`. An update that adds one still turns the app off
  until the owner enables it again.

## Where the person sees a held grant

The app's page, its Library tile, its sidebar row and the bell note already show it
(`apps/permissions_waiting_note.py`). An app token's refusal of an `api` path names the
page (`dashboard/app_scope_refusal.py`). This change adds the page to the `ctx.pods`
refusal, which is what an agent sees when a pod tool is refused:
`not_approved: approve it on /apps/detail/<app>`.

## Numbers

Measured on 2026-12-15 against main `a87c834931` and the official catalog
(`https://apps.crew.kiro.dev/official-registry.json`, 53 apps; 49 measured at their pinned
commit, plus the 4 built-ins on main; 3 catalog rows are built-ins with no source).

Grant entries declared today:

| Family | Apps | Entries |
|---|---:|---:|
| `api` | 49 | 202 |
| `events` | 16 | 39 |
| `githubCli` | 2 | 48 |
| `agentTools` | 6 | 25 |
| `awsCli` | 1 | 19 |
| `browserSites` | 1 | 13 |
| `kiroOperations` | 1 | 8 |
| `hostData` | 1 | 6 |
| other 10 families | 1-2 each | 16 |
| **all** | 49 with any | 376 |

Updates since 2026-09-01 (catalog repositories' `app.json` history, and the built-ins'
history on main): 333 version bumps across 42 apps. 37 of them added at least one grant
entry against the previous release, across 20 apps. Under this RFC, 12 of those 37 would
no longer ask the owner anything, and 25 still would, each for a held grant:

| Still asks | Because of |
|---|---:|
| a sensitive `api` path (`/api/apps` and `/api/sessions` included) | 14 |
| `githubCli`, `awsCli`, `hostData`, `kiroOperations` or `slack` | 7 |
| `unattended`, `workerAutoApprove` or `browserRecipeWatch` | 6 |
| `browserSites` | 2 |
| `pods` | 2 |

(A bump can count in more than one row.) The Dev Fleet update that started this, 1.1.0 to
1.1.5, added four agent tools and nothing else, so it no longer asks.

## Open questions

None. The automatic-update follow-up is out of scope.
