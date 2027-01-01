---
title: Guide links -- one link form that takes a person to a registered place
summary: "Phase 1 is open in [#47580](https://github.com/kirodotdev/KiroCrew/pull/47580), not on main. Accepted on buluoray's decisions of 2026-12-04, recorded in its section 11. Verified at `63aa18de6e7`: a guide starts only from an agent's `guide_start` in a dashboard turn and a Start press (`api_guide_agent_start` in `dashboard/handlers/guide.py`), the client API has no create call, and chat markdown drops unknown link schemes (`ALLOWED_PROTOCOLS` in `website/src/utils/urlTransform.ts`). Proposes one link form, `/go/setting/<id>` and `/go/place/<id>`, that starts the guide for a registered place in one press, falls back to the registry route, resolves only `settings.show` and `ui.show`, and never links to the agent's ceiling or a removal."
status: in-progress
author: buluoray
created: 2026-12-04
last-audited: 2026-12-04
audited-at: 63aa18de6e7
doc-pr: 47503
implementation-prs: [47580]
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Guide links

**Status:** in-progress. buluoray decided its open questions on 2026-12-04
(section 11). Phase 1 is open in
[#47580](https://github.com/kirodotdev/KiroCrew/pull/47580). Every claim
was checked at `origin/main` `63aa18de6e7`. Citations name a file and a
symbol.

## 1. Summary

UI text that sends a person somewhere becomes a link that names the place by
its registry id, never by its path: `/go/setting/browser.which-browser` or
`/go/place/chat.older-sessions`. One press starts the guide for that place in
the person's own tab, with no Start step and no agent turn. The guide handles
what stands in the way (a preview switch that is off, a bot to select first, a
closed sidebar). When the guide cannot run, the link opens the registry route
instead. A link can only **show** a place. It never fills in, creates, changes
or approves anything, and it never points at the controls that decide what an
agent may do without asking.

## 2. Problem

From the person's side:

- **Text that names a path makes them hunt.** 57 strings in the core English
  catalog (`website/src/i18n/locales/en.json`, outside `apps.*`) send a person
  somewhere in words, for example `pages.chat.errorCard.turn_limit_hint`:
  "Open Settings → Chat → Advanced → Turn Time Limit." The person reads it,
  then clicks three times, if they find the tab at all.
- **A written path goes stale.** When a control moves, nothing fails. The text
  points at the old place until someone reports it.
- **A plain route link does not handle blockers.** Each setting has a registry
  route (`src/kiro_crew/docs/settings-registry.generated.json`, for example
  `"route": "/settings/browser?highlight=key%3Abrowser.choice"`). It opens the
  tab, opens a collapsed group and flashes the control
  (`useSettingHighlight()` in `website/src/pages/SettingsPage.tsx`). If the
  control is hidden behind a preview switch, a selection or a closed panel,
  the tab opens and nothing flashes. For a registered place, the guide
  already reports those exact blockers (`GuideMissingDetail` in `website/src/api/guide.ts`: `gate_off`,
  `predicate_unmet`, `selection_empty`) and walks the person through them.
- **The guide cannot be started from text.** A guide exists only after an
  agent calls `guide_start` in a turn the person sent from the dashboard
  (`api_guide_agent_start` in `src/kiro_crew/dashboard/handlers/guide.py`;
  the refusals `no_dashboard_turn`, `channel_caller`, `subagent_caller`,
  `unattended_caller`, `app_caller` and others in `src/kiro_crew/mcp_guide.py`).
  The person then still presses Start on the offer card (`GuideOfferCard`).
  The client API has no create call (`guideApi` in `website/src/api/guide.ts`:
  pending, claim, progress, refuse, replan, observe, heartbeat, cancel,
  dismiss, replay).

## 3. Goals

1. One link form for every surface that renders a link, carrying a registry
   id.
2. One press: the guide for that place starts at once.
3. A link that cannot start the guide still gets the person to the page.
4. A build or test fails on a link whose id does not exist.
5. New text that writes a path instead of a link is flagged.

## 4. Non-goals

- No link that does anything but show a place (see section 7).
- No link to the controls of the agent's own ceiling.
- No new desktop URL scheme in this RFC (section 11, decision 6).
- No change to how an agent offers a guide today (`guide_start` stays as is).
- Built-in apps: their strings are fixed in their own repositories as they
  leave core (#26967), not here.

## 5. Design

### 5.1 The link form

A dashboard-internal path with a fixed prefix and an id:

| Form | Id comes from | Resolves to |
|---|---|---|
| `/go/setting/<setting id>` | `SETTINGS_REGISTRY` (`settingsRegistry.gen`), the ids `find_ui` returns as `setting_id` | `settings.show {setting_id}` |
| `/go/place/<location id>` | `GUIDE_PLANS` (`website/src/uiLocations/guidePlans.gen.ts`), the ids `find_ui` returns with a `ui.show` `guide_ref` | `ui.show {location_id}` |

The path after `/go/` is an id, not a page address, so a moved page needs no
text change. Today there are 373 setting entries and 94 location plans.

Why a path and not a scheme such as `guide:`: every surface that takes a link
already accepts a dashboard-internal path and nothing else.

- Chat markdown runs every `href` through `urlTransform`
  (`website/src/utils/urlTransform.ts`), which drops unknown schemes
  (`ALLOWED_PROTOCOLS` holds only `vscode:` and `vscode-insiders:`).
- The bell refuses anything but an internal path
  (`_validate_internal_url` in `src/kiro_crew/notifications/bus.py`).
- A tip action is `kind: 'route'` (`website/src/components/TipCard.tsx`).
- In a channel message the same id works as a full address,
  `https://<gateway>/go/setting/<id>`, which no scheme could do.

### 5.2 What the person sees

They press the link. In every case the press is the only step.

| Case | What happens |
|---|---|
| Normal | The guide panel opens in this tab and the walk begins: the page opens, a collapsed group opens, the control is pointed at. For a place, a blocker becomes its own step, as in a guide an agent offered (`ui.show` plans carry `gate` and `select` steps: turn this switch on first, pick a bot first, open the sidebar). The last step has Done. |
| Already on that page | The page stays, the guide points at the control. |
| A guide is already running in this tab | The new one replaces it, as a new offer does today (`start_superseding`). |
| The place is not on this screen (a desktop-only control on a phone: `location_not_on_this_screen`) | The registry route or the plan's route opens, with no guide. |
| The gateway is older or unreachable (the open call answers 404 or fails in transport) | The registry route opens, with no guide. The tab's check (B3) has already passed, and it is never looser than the gateway's. |
| The gateway refuses the action (any typed refusal) | Nothing opens. The toast of the last row shows. A refusal never falls back to the route, or a refused place would still open and flash. |
| The id is not in this build (`unknown_setting`, `unknown_location`) | Nothing opens. A short toast says the place is not in this version. The text around the link still names the place. |
| The id is refused (a ceiling control, a removal control; section 7) | Nothing opens. A short toast says this link can't open that place. |

One gap today: `settings.show` is a single step (`resolveSettingsShow`), with
no gate step. A setting hidden behind a preview switch shows the guide's
"can't find it" state instead of "turn this on first". Decision 8 closes it
in Phase 2.

A built-in UI string can only hit the last two rows if a test was skipped
(section 8), because strings and the registry ship in the same build. They
exist for agent-written and pasted text.

### 5.3 How it starts

1. The click handler (or the `/go/*` route on a page load the person made,
   B5) reads the kind and id and builds the action, `{id: "settings.show", params: {setting_id}}` or
   `{id: "ui.show", params: {location_id}}`.
2. It resolves the action in the tab with `resolveGuideAction`
   (`website/src/guide/guideActions.ts`), plus the link refusals of
   section 7. A refusal stops here (rows 5 and 6 above).
3. It calls a new owner route, `POST /api/guide/open {action}`. The gateway
   checks the action against the same catalog `guide_start` uses
   (`ACTIONS` and `guidable_settings()` in `src/kiro_crew/guide_catalog.py`)
   and the link allowlist, then stores a guide that is already claimed by
   this tab: no offer card, no Start. A link can be pressed outside any chat
   (the bell, Settings), so the record's slot is one per tab for links, not a
   chat's slot.
4. The guide layer walks it exactly as it walks an agent's guide.

Why a gateway record and not a walk that lives only in the tab: the walk is
driven by the gateway. `GuideContext.tsx` sends `claim`, `progress`,
`heartbeat`, `replan`, `refuse` and `cancel` and takes the next state from
each reply. A tab-only walk would need a second copy of that state machine.
The record also keeps what guides already have: one tab holds one guide. A
reload does not resume a link's guide: the reloaded page is a new tab, so the
guide ends when the old tab's lease lapses.

### 5.4 Surfaces

| Surface | Today | Change |
|---|---|---|
| Chat markdown | A `/`-link is first probed as a file path (`MdAnchor` in `website/src/components/MarkdownRenderer.tsx`), then stays a plain link. | `MdAnchor` claims `/go/` hrefs before the file probe and runs 5.3 on a plain click. Cmd/Ctrl-click opens a new tab on `/go/...`, which starts there. |
| UI strings (notices, cards, modals, Settings helper lines) | Words, or a button that navigates. | A `GoLink` component (5.5). |
| Toasts | Words. | `GoLink` inside the toast body. |
| Notification bell | `url` and `actions[].url` take an internal path. | No schema change: they carry `/go/...`. The bell's click runs 5.3. |
| Tips | `action.kind: 'route'` with a route. | Same kind, a `/go/...` route. `tips_curated.json` moves to it. |
| Settings status lines from an edition (`BrowserCredentialProvider.status()` in `src/kiro_crew/platform/interfaces_runtime.py`: `message`, shown as-is, plain text, at most 200 characters; other keys ignored, see `_provider_status` in `src/kiro_crew/browser_harness/credentials.py`) | Plain text, so a link inside shows as raw text. | One optional key, `go: "/go/setting/<id>"`. Core checks it is a `/go/` form with a known id and renders the message followed by a link. The message keeps naming the place in words. |
| Text that reaches the person through an agent (a refusal, a tool error) | The agent prints the path it was given. | The refusal carries the same optional `go` field beside `message`. The agent puts it in its reply as a markdown link (one press), instead of calling `guide_start` (two steps). The `find_ui` tool text says the same for its `setting_id` and `ui.show` results. |
| Channels (Slack and others) | A bare `/settings/...` is not clickable. | The agent writes `https://<gateway>/go/...` when the gateway's own address is known to that channel; otherwise words. |
| Desktop app | Loads the same SPA. | Nothing extra: `/go/` is a dashboard path. |
| Phone | Same SPA; the guide has mobile placements (`pickGuidePlacement`). | Nothing extra. A place with no mobile placement takes the route fallback. |

For editions: an edition that refuses something (for example a browser
sign-in an edition does not support on one OS) fills `go` with a core
setting id. Core renders and checks it. The edition writes no route and no
link markup, so a core page move never breaks an edition's text.

### 5.5 How authors write it

- **React UI string.** The id stays in code; the catalog holds only the
  words. `t('…turn_limit_hint')` becomes a `Trans` with
  `components={{ go: <GoLink setting="chat.turn-time-limit-seconds" /> }}` and the
  catalog value `"Raise <go>Turn Time Limit</go>."`. Translators can't break
  the id.
- **Backend text** (notifications, refusals, tips, agent-facing messages): a
  helper `go_link("setting", id)` returns the `/go/` path and raises at import
  or in a test when the id is unknown.
- **Agent-written text:** `[Which browser](/go/setting/browser.which-browser)`
  with an id `find_ui` returned.

## 6. Tests and lint

- **No dead links (frontend).** A vitest reads every `GoLink` prop in
  `website/src` and every `/go/` path in the catalogs, and fails on an id that
  is missing from `SETTINGS_REGISTRY` or `GUIDE_PLANS`, or that section 7
  refuses.
- **No dead links (backend).** A pytest reads every `go_link(...)` call and
  every `/go/` literal under `src/kiro_crew` and checks them against
  `settings-registry.generated.json` and `ui-index.generated.json`.
- **Written-path ratchet.** A test counts, per file, user-facing strings that
  match `Settings ?(>|→|›)`, `Customize ?(>|→|›)`, or "go to / open the …
  page|tab", with no `<go>` or `/go/` in the same string. A file may not go
  up; the baseline only shrinks, like the flake-pattern ratchet. A deliberate
  one (a ceiling control, section 7) carries `// path-ok: ceiling`.

## 7. Boundary

This is a convenience feature (it makes what a person expects happen), but
the rules below are a real boundary and are not relaxed for it.

**Rules**, each with its test:

| # | Rule | Test |
|---|---|---|
| B1 | A link resolves only `settings.show` and `ui.show`. `crewmate.create` (fills in a name and goal), `mcp.open_add` (opens a form) and `ui.find` (a free-text label the link author chooses) are refused, in the tab and at `/api/guide/open`. A `ui.show` link takes only a curated `GUIDE_PLANS` id: `auto:` ids are refused, because their plans exist only on a gateway record and the tab cannot check them first. | Each action id outside the two is refused by both; one `auto:` id is refused. |
| B2 | `ui.show` from a link takes `location_id` only: no `pick`, which binds a step to a named entity. The gateway's `ui.show` validator accepts `pick` for agents, so this is a check of `/api/guide/open` itself. | `pick` in a link is refused at both. |
| B3 | The ceiling gets no link. For settings the rule is the gateway's, which is wider than the tab's `isSensitiveSetting`: `guidable_settings()` in `guide_catalog.py` also excludes the `connections` tab and ids with segments such as `allowed`, `who`, `owner`, `approve`, `trust`, `key` (who may reach the agent, OAuth clients). 33 settings pass the tab's rule today and fail the gateway's. The tab runs the same rule (`guideLinkRule.ts`), and the settings generator writes its answer as a `guidable` flag on each agent registry entry, which a test pins equal to the gateway's rule, so an older gateway that answers 404 still cannot be used to open one. For places, the generator gives no plan to a trust-root control (approval prompts, the approval-mode picker, the ceiling tabs), and `isTrustRootLocationId` refuses the ceiling tabs' ids. A gate step never names a sensitive setting. Text names all of these in words only, as the guide rule already says. | The generated flag and `guidable_settings()` agree for every entry; a link to each excluded tab and to one id per excluded segment is refused; no `GUIDE_PLANS` step location sits in a `data-guide-trust-root` region or carries a ceiling key; no gate step names a sensitive setting; the dead-link tests refuse them in authored strings. |
| B4 | A link never points at a removal: a location in `GUIDE_CAUTION_LOCATIONS` (10 today) or one whose last step is `caution` is refused. | One caution location is refused. |
| B5 | Nothing moves without the person's press. Rendering a message that holds a link does nothing. In the dashboard, only a click runs 5.3. A direct load of a `/go/` address starts the guide only when the browser marked the load as the person's own (`Sec-Fetch-User: ?1`, read by the gateway when it serves `/go/*`). Page script cannot set it: `Sec-Fetch-*` are forbidden request headers, and the browser sets this one only on a navigation the person activated. A load started by script or a redirect (`window.open`, `location`, a 30x from another page) gets the registry route with no guide. | Rendering a message with a link sends no request and changes no route; a `/go/` load without `Sec-Fetch-User: ?1` starts no guide. |
| B6 | A link creates no guide by itself. The record is made only by `/api/guide/open`, behind the same owner auth and CSRF check as every dashboard POST (`security_middleware.py`). The route accepts a `tab_id` only when it names a live dashboard socket of the same authenticated caller, so one person (a Shared Crew teammate, or a local program holding owner auth) cannot start a guide in another person's tab. A request that carries the agent session identity `_resolve_agent_caller` reads is refused. | A cross-site POST is refused; a `tab_id` of another caller's socket is refused; an agent caller is refused. |
| B7 | The walk does what a guide does today: it points and waits. It never clicks, types or saves (`resolveUiShow`: "The guide never clicks anything"). | Existing `GuideLayer` tests cover the walk; one test runs it from a link. |

**Untrusted text.** A link in text written by an agent, a web page, a file or
a channel message renders like any link. Only the allowlist above resolves.
Nothing happens until the person presses it.

**Why `/api/guide/open` needs no agent-caller gate.** That gate
(`_resolve_agent_caller`) answers one question: may this agent turn put a
guide in front of this person? Here no agent is the caller; the person's own
tab is. What the route needs is what every owner route needs (owner auth,
CSRF) plus B1-B4, enforced on the gateway as well as in the tab.

**What a crafted link can do:** after the person presses it, open a
non-ceiling page and point at a non-removal control, which an ordinary
`?highlight=` route link can already do today. It can also replace a guide
that is running in that tab.

**What it cannot do:** fill in or change a value, open a form, create a bot,
add a server, approve anything, point at the ceiling or a removal, or start
anything without a press.

## 8. Migration

Counts at `63aa18de6e7`:

- `en.json`: 10,271 strings; 72 match the written-path patterns of section 6,
  15 of them under `apps.*` (built-in apps, out of scope), 57 in core. Some
  of the 57 are button labels that already navigate ("Manage in Settings");
  Phase 3 sorts them.
- Backend: 367 lines under `src/kiro_crew` (outside tests) contain
  `Settings >`, `Settings →` or `Settings ›`. That count includes comments, CLI
  output and log lines; only the ones a person reads in the dashboard or
  through an agent move.

First batch:

1. An edition's browser sign-in refusal on one OS, which today names a
   Settings path in words. It moves to the `go` field once the core seam of
   Phase 2 lands, in a separate change in that edition.
2. The notice that draft [#47349](https://github.com/kirodotdev/KiroCrew/pull/47349)
   adds about a folder's `CLAUDE.md`.
3. The Hooks page lines in draft [#47124](https://github.com/kirodotdev/KiroCrew/pull/47124):
   "Choose another bot or folder." already opens the edit form in the page,
   and "Configure via kirocrew.json." is being removed, so neither needs a
   link. That PR's other lines that name a place move.
4. The copy rows in [#45914](https://github.com/kirodotdev/KiroCrew/pull/45914)
   ("Open {{store}}", "open {{store}} to check").
5. In core: `pages.chat.errorCard.default_model_hint`,
   `pages.chat.errorCard.turn_limit_hint`,
   `pages.chat.gatewayNotice.turn_timeout_hint_global`,
   `pages.chat.gatewayNotice.kas_signed_out`,
   `components.updateFoundModal.update_failed`,
   `components.voiceDisabledModal.pick_an_installed_provider_under_settings_voice`.

## 9. Phases

| Phase | Ships | Exit criteria |
|---|---|---|
| 1 | The `/go/*` route, `GoLink`, `MdAnchor` handling, `POST /api/guide/open`, B1-B7, the two dead-link tests. | A chat link `/go/setting/browser.which-browser` starts the guide in one press on desktop and phone; each B-rule test passes; an unknown id fails the dead-link test. |
| 2 | Bell, toasts, tips and cards carry `/go/`; the optional `go` field on an edition's status and on refusals; `go_link()`; the `find_ui` tool text; the `settings.show` gate step and its registry field (decision 8). | A bell note with a `/go/` url starts the guide; an edition status with `go` renders a link in Settings; a refusal's `go` reaches the agent; a link to a setting hidden by a preview switch first points at that switch. |
| 3 | The first batch of section 8 and the written-path ratchet. | The ratchet runs in CI and its baseline is lower than at the start of the phase. |

No preview switch (decision 3). Phase 2 also adds the `settings.show` gate
step (decision 8).

## 10. Alternatives considered

- **Plain registry route links only.** Costs nothing and works today. It does
  not handle blockers, so the person lands on a tab where nothing flashes. It
  also writes a path into the text, which this RFC wants to stop.
- **An agent turn per click** (the click sends "show me X" and the agent calls
  `find_ui` then `guide_start`). Slow, costs a model turn, only works in a
  dashboard turn, and still ends at a Start press.
- **A URL scheme handled by the desktop app only** (`kirocrew://`, which today
  serves `apps/detail/<name>`). Does nothing in a browser or on a phone, and
  chat markdown drops unknown schemes.
- **A walk that lives only in the tab.** Section 5.3: it duplicates the
  gateway's state machine and loses one-guide-per-tab.

## 11. Decisions

buluoray decided all eight open questions on 2026-12-04, each as this
document recommended.

1. **Link form:** the path `/go/<kind>/<id>`, not a scheme. It works on every
   surface today, including the bell's internal-path check and a channel
   message as a full address.
2. **One press:** the press starts the guide; there is no Start step. The
   person asked for the place by pressing.
3. **No preview switch.** A link whose guide cannot run opens the same route
   the text would have had.
4. **The guide record lives on the gateway** (5.3), not only in the tab.
5. **An id unknown in this build** shows a short notice, and nothing opens.
6. **Later, not in this RFC:** `kirocrew://go/...` in the desktop app. It is
   needed only for another program to open a place.
7. **Channel messages** carry the full gateway address when the channel knows
   it, and words otherwise.
8. **`settings.show` gains a gate step**, "turn this on first", for a setting
   that a preview switch or another setting hides (5.2), in Phase 2. The
   settings registry carries no such field today (its entries have `id`,
   `label`, `tab`, `route`, `hint`, `description`, `configKey`), so the
   generator (`npm run gen:settings`) gains one.
