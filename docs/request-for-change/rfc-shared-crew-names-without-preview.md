---
title: A team Crew on the Kiro relay names people without the Shared Crew preview
summary: "A team Crew on the Kiro relay shows who wrote each message while the Shared Crew preview is off. On main, except that no browser stores the last good mode answer."
status: partial
author: buluoray
created: 2026-12-09
last-audited: 2026-12-18
audited-at: 90a4aea6aa
doc-pr: 50254
implementation-prs: [51554]
tracking-issues: [50253]
supersedes: []
superseded-by: []
---
# RFC: A team Crew on the Kiro relay names people without the Shared Crew preview

**Status:** partial. The names without the preview are on main from
`0003d6bbda`: `showsTeamAttribution` holds on `previewOn || relayTeam`
(`website/src/api/sharedCrewMode.ts`). One part of §7 item 2 is not built: no
browser stores the last good mode answer. The mode-failure notices rest on a
good mode read made earlier on the same page, so they do not survive a reload.

## 1. Problem

A shared Crew set up by the public guide (https://kiro.dev/docs/crew/shared-crews/)
shows nobody's name. Step 7 of that guide, "See who did what", says that after a
teammate joins, "The session list shows who started each session" and "Messages
and approvals carry the name of the person behind them". The guide never mentions
the Shared Crew preview.

In the code those names need the preview:

- The preview is off by default. Only `KIROCREW_SHARED_CREW_PREVIEW=1` or the
  owner's switch under Settings → Developer → Feature Previews turns it on
  (`src/kiro_crew/shared_crew/preview.py`, `preview_enabled`). Nothing in the
  guide's steps, and nothing for a relay team Crew, turns it on. This is the same
  on v0.14.3 and v0.15.0-rc.6.
- One rule decides every "who did what" surface
  (`website/src/api/sharedCrewMode.ts` `showsTeamAttribution`), and its first
  term is `previewOn`.
- But a relay teammate gets in with the preview off, as the design says
  (`docs/system-specs/modules/shared-crew.md`, "a relay teammate is the team
  Crew's own access path … and does not wait on the preview").

So a relay team Crew lets people in and records who did what, and then hides it.
The close dialog shows the gap: it names the person who started a session
("<name> started this chat") with the preview off, because it reads the cached
mode answer and the session's attribution directly
(`website/src/lib/closeConfirmPrompt.ts` `otherStarter`). A user reported exactly
this: two people signed in through IAM Identity Center on a Crew connected by API
key, Health "Healthy", no names on sessions or messages, and the close dialog
naming the other person.

## 2. Change

On a team Crew on the Kiro relay, the session list's "Started by" filter and
bylines, message bylines, presence chips and the sidebar identity row show
whether the preview is on or off. Every other condition stays: the Crew can
attribute, its mode is read and not `personal`, and someone besides the owner
has joined.

- The signal is one the server already sends. The mode body's `sources` reports
  `kiro_login` as `available` exactly when the relay client holds a TEAM host
  binding (`crew_mode.sources_view`, `routes_identity._relay_team_crew`). The
  browser reads it as `relayTeamCrew(mode)`.
- `showsTeamAttribution` takes `relayTeam` and holds on `previewOn || relayTeam`.
- `useTeamAttributionState` and `useSharedCrewListView` read the mode whenever
  the `attribution` capability is usable, as `useEditRuleViewer` already does
  (same query key, so there is no new request), and read People when the preview
  is on or the Crew is a relay team Crew.
- No server change. Checked on main:
  - The `attribution` capability reads `available` with the preview off. The
    sources are installed at every start (`dashboard/server_runtime/app_platform.py`
    `_hooks_startup` → `shared_crew.wiring.install`). The forwarded source weakens
    it only with Tailscale identity trust on a loopback-only gateway
    (`shared_crew/access.py` `_forwarded_state`).
  - `GET /api/shared-crew/people` and `/mode` are registered without the preview
    gate (`dashboard/routes/shared_crew.py`) and answer a relay teammate
    (`routes_identity._refusal`). With the preview off the People answer skips
    the catalogue walk and lists the people this Crew observed on authorized
    requests (`routes_identity._build_people`; `identity.publish_actor` →
    `people.observe`, called from `token_auth`). So `someoneJoined` works.

## 3. What it does not turn on

The People tab in Settings, invites, the SSM and Tailscale sharing paths, the
typing-lease takeover, display-name edits and every other `dashboard.shared_crew`
switch still wait on the preview. A Crew that is not a relay team Crew behaves as
today. Access does not change: this decides only what is shown.

## 4. Spec edit

`docs/system-specs/modules/shared-crew.md`: the paragraph on the "who did what"
rule and the identity-row paragraph say that a relay team Crew shows them without
the preview. `docs/feature-map/README.md`, the Shared Crew collaboration row, says
the same.

## 5. Tests

- `website/src/api/sharedCrewVisibility.test.ts`: `showsTeamAttribution` holds
  with `previewOn: false, relayTeam: true` (red on main) and still hides on such
  a Crew when it cannot attribute or nobody joined. `relayTeamCrew` reads the
  `kiro_login` source.
- `website/src/pages/chat/shared-crew/MessageByline.mode.test.tsx`: a message
  names its writer on a relay team Crew with the preview off (red on main).
- `website/src/pages/chat-sidebar/CreatorFilter.test.tsx`: the filter and
  bylines show on a relay team Crew with the preview off. The "preview off" cases
  for a Crew not on the relay keep reading no People.

## 6. Limits

- The observed-people list is in memory. After a host restart the names come
  back once a teammate reconnects, as with the preview on.
- With the preview off the mode answer lists no session creators (no catalogue
  walk), so the mode's `others_seen` rests on observed people. A relay team Crew
  is `network` either way (`crew_mode.resolve_mode`).
- If the relay binding is not TEAM (a personal Crew on the relay), nothing
  changes.

## 7. Questions settled

1. Should the public guide also say how to turn the preview on? No: once this
   ships, step 7 needs no extra step. The preview stays for the People tab and
   invites.
2. Should a Crew with the preview off show a notice when the mode read fails?
   Only on a Crew known to be a relay team Crew. Attribution is reported usable
   on every install, so gating on it alone would put the notice in front of the
   owner of every ordinary personal Crew, who has no names to lose. A Crew is
   known to be a relay team Crew when the mode answer says so, or, when this
   read failed, when the last good answer this browser kept said so (stored per
   browser origin when a mode read succeeds; a relayed pane shares its hub's
   origin, so it neither keeps nor reads that answer). There the session list
   shows the existing mode notice with its Try again button, and the chat strip
   shows its notice. Everywhere else, and for a refused (403) read, there is no notice.
   Stated limit: a first read that fails before this browser has ever had a good
   answer shows no notice; the names appear when a later read succeeds.
3. The kiro.dev guide's source is not in a public repository, so this RFC
   changes no guide text.
