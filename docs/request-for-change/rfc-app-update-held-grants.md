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

Status: accepted. Accepted 2026-12-15 by maintainer buluoray in
[the owner decision on #54000](https://github.com/kirodotdev/KiroCrew/pull/54000#issuecomment-7760251887). The owner decided it after updating Dev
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

Many of those entries add nothing. An installed app's page already runs in the dashboard
with the owner's session, so a new WebSocket event or a new link it previews reaches
nothing the app could not reach before. Asking about them teaches
the owner to press Approve without reading, which weakens the ask that matters.

A new `permissions.api` entry is different. An app token is deny-by-default
(`dashboard/token_auth_app_scope.py`: its own namespace plus its approved `api` entries),
so a path the app could not call before is new reach, whatever area it sits in.

## Decision

An update or a re-registration approves each entry its new manifest adds, unless
`apps/update_held_grants.held_on_update(family, entry)` holds it. A held entry
waits for the owner on the app's page, as today. An update holds exactly what an
install withholds (`manager_records._OWNER_APPROVED_FAMILIES`).

Agent tools stay held: a new or changed `agentTools` entry waits for the owner, as
[`docs/decisions/2026-12-20-a-pinned-apps-new-or-changed-agent-tools-wait-for-the-owners-approval.md`](../decisions/2026-12-20-a-pinned-apps-new-or-changed-agent-tools-wait-for-the-owners-approval.md)
decides, because a tool's text is an instruction every agent reads. So the Dev Fleet
update above still asks about its four tools.

Approved by the update: the app's own `events` (`slots:own`, `subagent` and `notification` only; `notification` also carries the gateway's Do Not Disturb state, with no note content), the chat contribution points (`linkPreview*`,
`linkOpen*`, `messageActions`, `composerActions`, `selectionActions`), `frameSources`,
`members` (the app's own bots), `reachableByUserSessions` and `workflows`.

Each of these, checked against `docs/decisions/` on main on 2026-12-23; none decides an
update must hold it:

- `events` (own scopes only): 2026-12-06 puts `session_title_ready` behind
  `permissions.events`; it is not an own scope, so it stays held.
- `linkPreviewHosts`, `linkPreviewTextPatterns`, `linkPreviewFullUrl`: no decision
  names them.
- `linkOpenHosts`, `linkOpenFullUrl`: 2026-11-25 limits what a claimed link passes (no
  query or fragment unless `fullUrl` is approved); it sets no update rule.
- `messageActions`, `composerActions`, `selectionActions`: no decision names them.
- `frameSources`: no decision names it.
- `members`: 2026-11-23 puts a reach into the owner's other bots under `permissions.bots`,
  which an update still holds.
- `reachableByUserSessions`: no decision names it.
- `workflows`: 2026-11-10 refuses a saved task plan while Task Runner is off; it sets no
  update rule.
- An automatic update: 2026-11-13 says it never installs a version that adds
  permissions; this RFC leaves that as it is.

Everything else stays held:

| What | Grant |
|---|---|
| Every added `api` entry | every entry the new manifest adds, even one under a broader approved entry: host gates read the narrower entry (`core_route_grants.entry_grants_route` reads only an entry at or under a core route's namespace, `app_holds_exact_entry` only `=<path>`) |
| Every other added `events` entry | anything but `slots:own`, `subagent` and `notification`: `*`, `log`, `log:all`, the `slots:`, `subagent:` and `notification:` scopes, and install-wide event names such as `sessions`, `panels` or `yolo` (`dashboard/ws_event_scope.py`) |
| Code outside the agent sandbox | `pods` |
| The owner's credentials and sign-ins | `awsCli`, `githubCli`, `pullRequests`, `kiroOperations`, `slack`, `hostData`, `browserSites` (the owner's browser logins), `desktopCapabilities` (the screen), `harnessRequirements` (a run may move onto another harness and its sign-in) |
| Approvals | `workerAutoApprove`, `unattended`, `browserRecipeWatch` (the run-by-itself yes of a watch recipe) |
| What an install withholds too | `browser` (verbs on the app's own slots' tabs) and `browserRecipes` (fixed clicks on the app's agent's tab): an install approves neither, so an update does not either; `agentTools`, a new or changed tool (the 2026-12-20 decision above) |
| The owner's other bots | `bots` |
| The Crew API and every entitlement | every `crewApi` entry (it reaches the Crew API, which has its own consent), among them the bot scopes and the entitlement entries `github:run` and `turns.unattended:<tool>` |

The reading fails closed: a family that is not in `ROUTINE_FAMILIES` is held, so a grant
family added later waits for the owner until someone decides otherwise there.

## What this amends

Earlier accepted RFCs say an update holds what it adds. This decision replaces that rule
for every family it approves, and leaves each one as written for a family it holds:

- `rfc-app-contribution-points.md`: an update now approves an added link-preview host or
  pattern, link-open host, message action, composer action or selection action.

## What does not change

- An install. The trust card is the consent and approves what it shows, as today.
- An entry an earlier version declared that the owner did not approve. It keeps waiting,
  even after a version that dropped it. An update reads every earlier version's entries
  from `app-grants/<app>.declared-before.json` under `<data home>/member-records/`, which
  the OS sandbox masks and the agent file tools refuse, never from the app's own
  `app.json`, which anything that can write the app tree can rewrite. Each install,
  update (an automatic one and an adoption included) and registration writes its
  version's entries there as it puts that version in place, a rollback puts the record
  back, and an uninstall removes it. An entry the owner approved before a version
  dropped it waits for them again. Only an entry no earlier version declared is
  approved.
- A replaced manifest that cannot be read. Nothing new is approved. A declared-before
  record that does not parse marks the history incomplete (below); one that cannot be
  read at all refuses the update.
- `rfc-app-agent-tools-third-party-grant.md`, item 4: an update that adds or changes a
  tool still holds it until the owner approves it on the app page.
- A built-in's owner-held entries (`builtin_owner_held`, such as Dev Fleet's
  `=/api/apps/dev-fleet/pod-relay`). They stay held.
- An adoption of a built-in record. It approves nothing new.
- An automatic update. It still refuses every widening (`update_consent`), because no
  person pressed anything. A follow-up can let it pass what a manual update approves.
- `sessionApproval` and `memberThreads`. An update that adds one still turns the app off
  until the owner enables it again.

## The first update after this ships

An app installed before this change has no declared-before record. Its first update
seeds the record once from what the install already knows: the manifest being replaced,
which names every entry now waiting for the owner. Then the normal rule applies, so that
update approves its routine entries and asks only about held ones. No prompt comes back
for apps that only gain routine entries. Once an update or a re-registration commits,
the record alone is read; one that rolls back leaves the app to be seeded again.

Stated limits, both for that one seed only:

- An entry the owner left waiting, which a later version then dropped, both before this
  ships, is in no manifest the install still has. A later version that brings it back
  gets it approved like a new entry. Nothing records it, so nothing can hold it.
- The seed reads the installed `app.json`, which something that can write the app tree
  could have rewritten without a waiting entry before that first update. Such a writer
  can already change the app's own code and pages, which run with the grants the owner
  approved. So the first update after the seed may approve entries the owner left
  waiting and has not pressed yet, in families an update approves anyway.

## When what came before is lost

A pre-change app whose installed `app.json` cannot be read has nothing to seed from,
and a record that no longer parses names nothing. Either way the update marks the whole
record `historyIncomplete` (`protected_app_state.HISTORY_INCOMPLETE`, value
`HISTORY_LOST`), and from then on no update of that app approves an added entry by
itself: each one waits for the owner, as before this change. The mark stays until an
uninstall, because no later update can bring back what was lost. This case is rare, so
a prompt there is fine.

The record is bounded where it stores. An entry longer than `MAX_DECLARED_ENTRY_CHARS`
is stored and compared as its `sha256:` digest (`declared_key`), so a long entry in a
routine family keeps its history like any other entry; a long entry in a held family,
such as a browser recipe's whole definition, is held anyway and no longer marks the
record. A family keeps at most `MAX_DECLARED_ENTRIES` entries over every version. Once
a version would push it past that, the record keeps what is stored, leaves out the rest
and puts that family's name under `historyIncomplete`: the owner then sees every entry a
later update adds to that family waiting on the app's page, and the update still
approves the other families.

## The audit row

When an update or a re-registration approves entries itself, it writes a SEL row:
`operation="grants_approved"`, `outcome="auto_on_update"`, caller `app_update` or
`app_register`, naming the families and the entries
(`update_held_grants.approved_by_update`). The owner's approval on the app's page writes
`grants_approved` too, so every approval of a grant is in the SEL.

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

Updates since 2026-09-01, re-measured on 2026-12-23 with agent tools held, with
[`assets/app-update-held-grants/measure.py`](assets/app-update-held-grants/measure.py)
(it reads the same 53-app catalog, `catalog/official-registry.json` at KiroCrewApps
`6ed7c3cdfc`, each app's `app.json` history up to its catalog ref as of
2026-12-15T22:19:25Z, and the 4 built-ins on main up to `a87c834931`; a release is the
last commit of a version): 234 version bumps across 41 apps. 20 of them added at least
one grant entry against the previous release, across 13 apps. Under this RFC, 1 of those
20 would no longer ask the owner anything (Auto Improvement 1.0.3), and 19 still would,
each for a held grant:

| Held family in the bump | Bumps |
|---|---:|
| `api` | 13 |
| `agentTools` | 2 |
| `githubCli` | 2 |
| `unattended` | 2 |
| `browserSites` | 2 |
| `awsCli`, `hostData`, `slack`, `workerAutoApprove`, `browserRecipeWatch`, `browser`, `browserRecipes`, `events` beyond the app's own, `pods` | 1 each |

(A bump can count in more than one row.) The script prints these numbers; run it with
`--replaced-only` for the rule that read only the replaced manifest. The first count, on
2026-12-15, came from a script that was not kept and reported 333 bumps and 37 that added
grants; this rebuilt one reads the same sources and is the one to check against. The Dev
Fleet update that started this, 1.1.0 to 1.1.5, added four agent tools and nothing else,
so it still asks, about those tools only.

## Open questions

None. The automatic-update follow-up is out of scope.
