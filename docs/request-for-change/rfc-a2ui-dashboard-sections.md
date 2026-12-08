---
title: A2UI sections on a Bot's Dashboard tab, bound to Dashboard fields
status: draft
author: unstablebrainiac
created: 2026-12-08
last-audited: 2026-12-08
audited-at: 02663651e1
doc-pr:
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: A2UI sections on a Bot's Dashboard tab

- Status: draft. Nothing is built, and this document changes no code.
  Every claim about Kiro Crew below was checked against main at `02663651e1`
  on 2026-12-08. Claims about A2UI were checked against
  [a2ui-project/a2ui](https://github.com/a2ui-project/a2ui) main at `df7e20832d`
  on the same day.
- Author: unstablebrainiac.
- Review: acceptance is requested from a maintainer. Phase 0 is a probe and
  runs before anything else is decided.

## Summary

[A2UI](https://a2ui.org) 1.0 is an open protocol in which an agent describes a
screen as JSON: a flat list of components from a catalog the renderer
registered (Card, Text, Button, TextField, List and so on), plus a data model
those components bind to. The renderer draws them with its own widgets. No
agent HTML or script crosses the wire.

[#47728](https://github.com/kirodotdev/KiroCrew/pull/47728) added a sample MCP
server that draws A2UI surfaces in chat through MCP Apps. This RFC proposes the
place where A2UI fits Kiro Crew best: a **section of a Bot's Dashboard page**.
A Dashboard page already binds declared fields to values that update on push.
A2UI's `updateDataModel` is the same idea. So a section's components come from
one field the Bot writes, its data model comes from any other declared field
(including the folds the gateway already keeps), and every push to that field
becomes an `updateDataModel` on the surface.

The renderer is the official A2UI web renderer, vendored from a pinned npm
dependency and served from the dashboard's own origin, the way the frame already
serves the Tailwind and Mermaid runtimes. The frame's `connect-src 'none'` and
its no-CDN rule do not change. A button in a section reaches the Bot through the
existing `kirocrew-dashboard:act` / `:send` replies, with the same limits and no
approval authority.

## Motivation

### Current state

- A Dashboard page is agent-written HTML, CSS and script in a frame the host
  owns (`src/kiro_crew/dashboard_frame.py`, module docstring). Values reach it
  through `data-dashboard-field` text bindings, `window.kirocrew.fields`, and
  `window.kirocrew.subscribe(name, cb)`, which calls back on every push that
  changes the field (`src/kiro_crew/builtin_skills/dashboard/references/frame-contract.md`).
- Three policies cover a page. The minted document's header policy
  (`src/kiro_crew/dashboard/handlers/sandbox_doc.py`) adds `sandbox allow-scripts` and `connect-src 'none'` and
  sets no `script-src`. The tab receives only the body half of the composed
  document (`compose_body` in `dashboard_frame.py`) and wraps it in its own head
  through `buildSrcdoc` with `offlineScripts: true`
  (`website/src/pages/members/CrewDynamicDashboard.tsx`). So the tab also runs under
  `cspFor`'s policy (`website/src/lib/widgetSrcdoc.ts`): `connect-src 'none'`,
  `img-src data: blob:`, no `unsafe-eval`, and a `script-src` of `'unsafe-inline'`
  plus one exact same-origin path, the Tailwind runtime. `offlineScripts` drops the
  two CDN origins; the comment there gives the reason: a permitted script origin
  lets a page put field values in a script URL's query string. The save-time check
  and `dashboard_snapshot` run the whole composed document offline
  (`dashboard_verify.py`), under `FRAME_CSP` in `dashboard_frame.py`, whose
  `script-src` names only the two CDN origins. So a Dashboard page loads no script
  except the host's same-origin Tailwind runtime, and a chart is drawn by inline
  script the page ships.
- Only the owning Bot writes its page or its values. `dashboard_save`,
  `dashboard_apply` and `dashboard_write` resolve their caller through
  `_resolve_dashboard_caller` (`src/kiro_crew/dashboard/handlers/agent_panel_dashboard.py`),
  which takes the crew from the session's own binding, never from the request
  body, and refuses app callers. Workers report through `work_report`, whose
  records feed the owner's folds (`builtin_skills/dashboard/SKILL.md`, section 1).
- An agentic field value is at most `DASHBOARD_VALUE_BYTES` = 8 KiB
  (`src/kiro_crew/crew_log/entry_types_surfaces.py`) and at most
  `AGENTIC_VALUE_DEPTH` = 8 levels deep (`src/kiro_crew/dashboard_agentic.py`).
  It is scrubbed of credentials before it is stored (`_redacted` in `check_write`).
  A model holds at most `MAX_MODEL_FIELDS` = 64 fields
  (`src/kiro_crew/artifact_store/dashboard_package.py`).
- A page can offer the reader a reply. `kirocrew-dashboard:act` puts text in the
  chat box. `kirocrew-dashboard:send` sends it as a turn into the Bot's own thread,
  but only while the Bot's `dashboard_card_send` setting is on, the thread is
  idle with no open approval or question, the text is at most `CARD_MAX_CHARS` =
  600 characters, and at most once per `CARD_MIN_INTERVAL_SECS` = 3 seconds. The
  turn carries the `[Dashboard card] ` prefix and no person's authority over
  session directives (`src/kiro_crew/dashboard/card_send.py`, module docstring and `CARD_TURN_PREFIX`).
- A2UI reaches Kiro Crew today only through MCP Apps. The #47728 sample
  (`docs/guides/assets/a2ui-sample-mcp-server.py`) serves a `ui://` page that
  imports `@a2ui/web_core` and `@a2ui/lit` 0.17.0 from `https://esm.sh` at render
  time, and declares `esm.sh` in both `resourceDomains` and `connectDomains`
  (the `resources/read` answer in that file). It draws in the tool-call row of one chat
  turn. Nothing in `src/` or `website/src/` recognises `application/a2ui+json`
  (`git grep` on main finds it only in the sample, its guide and its test).

### Problems

1. **Every Bot hand-writes the same kinds of UI.** Status cards, lists of items
   with a state, a small form, a set of choice buttons. Each page writes its own
   markup and script for them, and the save-time check only proves that the first
   paint raised no script error (`SKILL.md`, section 1). Theme mistakes, layout
   breaks at 320px and unescaped text are found by the reader.
2. **Interaction is hand-rolled.** A form on a page today is the page's own
   inputs plus a `postMessage` the page builds. Nothing validates the inputs or
   shapes the reply.
3. **The A2UI path that exists does not fit live state.** An MCP App renders
   once, in one chat turn, and scrolls away. A Bot's Dashboard tab is open all
   day and updates on push. A2UI's split of components and data model was built
   for the second case.
4. **The renderer the sample uses cannot load on the Dashboard tab.** The
   sample loads it from esm.sh. The tab refuses every third-party script origin,
   on purpose.

### Who this serves

- **The person reading a Bot's Dashboard tab** gets sections that follow the
  host's theme, fit a phone, and behave the same way on every Bot.
- **The Bot** writes a JSON component list once and lets its existing fields
  drive it, instead of writing and repairing HTML and script.
- **Maintainers** get a part of the page whose content cannot run code.

## Goals

- A Dashboard page can declare one or more A2UI sections. Each section draws one
  A2UI 1.0 surface from the basic catalog.
- A section's components come from one agentic field. Its data model comes from
  one declared field of any source: agentic, a fold, or `custom.latest`.
- A push that changes the data field updates the surface in place, without a
  page reload and without the Bot rewriting the components.
- A button in a section reaches the Bot as a Dashboard card reply, under the same
  limits as any other page reply.
- `FRAME_CSP`, `offlineScripts` and the no-egress rule are unchanged.

## Non-goals

- **Chat.** `<mcwidget>`, MCP Apps and the app widgets proposal
  ([#42676](https://github.com/kirodotdev/KiroCrew/pull/42676)) are untouched.
- **Channels.** No Slack, Teams or Telegram translation. The channel card catalog
  (`rfc-channel-card-catalog.md`) owns that surface.
- **Replacing the page.** A section is one element inside the page the Bot
  already writes. Pages that draw charts or scenes keep doing so.
- **Writes from the page.** A section never writes a field. The Bot remains the
  only writer.
- **A2A or AG-UI transports**, catalog extensions (`metadata.extensions`), and a
  Kiro Crew catalog. The basic catalog only, in this RFC.
- **Agent-to-renderer function calls** (`callRendererFunction`,
  `agentFunctionResponse`) and renderer-to-agent `callAgentFunction`. There is
  no live channel from the Bot into the frame other than field pushes.

## Design

### 1. How a surface maps onto the page model

| A2UI 1.0 | On a Dashboard page |
|---|---|
| A surface | A section: an element in `view.html` that names a surface id, a components field and a data field |
| `createSurface` | The page in force declares the section. The host creates the surface on first paint, with the basic catalog id. A `theme` is never sent: v1.0 calls a `createSurface` with `theme` invalid, and the host owns styling |
| `updateComponents` | The Bot writes the components field with `dashboard_write`. A change that only adds or edits components is applied as one `updateComponents` with the whole list. `updateComponents` never removes a component, so a change that drops an id recreates the surface instead: `deleteSurface`, then `createSurface` under a new internal surface id (v1.0 requires an id to be unique for the renderer's lifetime), the whole list, and the current data model. Replies always name the section's declared name, never the internal id |
| `updateDataModel` | Every push that changes the data field is applied as `updateDataModel` with `path: "/"` and the field's value, which replaces the surface's data model |
| `deleteSurface` | A new page version drops the section, or the page unloads |
| Component `{"@path": "/x"}` bindings | JSON Pointer into the data field's value, unchanged |
| `action` with an `event` | A Dashboard card reply (section 3) |
| `openUrl` (`rendererOnly`, user gesture) | The frame's existing link bridge, which checks the frame, the URL and the gesture |
| `sendDataModel: true` | Not supported. The reply carries only the event's resolved `context` |
| Function calls between agent and renderer | Not supported (Non-goals). Catalog functions that run locally (`formatNumber`, `required`, `pluralize`...) work |

A sketch of the declaration, for discussion only. The attribute names are an
open question:

```html
<section data-a2ui-surface="queue"
         data-a2ui-components="queue_ui"
         data-a2ui-data="workers"></section>
```

`queue_ui` is an agentic field the Bot writes. `workers` is the gateway's own
fold of worker sessions. The Bot writes the layout once, and the gateway keeps the
data current with no further Bot turn. That is the property no other A2UI path in
Kiro Crew has.

The model declares both fields, as it declares every field a page reads today.
The section's bootstrap reads them through `window.kirocrew.subscribe`, so a
section and a script on the same page cannot disagree about a value. When either
field is in `missing`, the section keeps what it drew and is marked "not current",
the same way a bound cell is.

### 2. Sizes

One components field is one agentic value, so it is at most 8 KiB and 8 levels
deep. A2UI's component list is flat (an adjacency list keyed by id), so depth is
not the limit; bytes are. A surface larger than 8 KiB is split into several
sections. A data field from a fold is not held to the agentic cap. The data island has no
bound of its own; the composed document is bounded only by the mint, which holds
at most 8 MiB across all the documents in flight at once (described beside
`MAX_PAGE_BYTES` in `dashboard_frame.py`). Phase 0 measures how many
components fit in 8 KiB.

### 3. Actions reach the Bot as a card reply

When the reader presses a Button whose action is an `event`, the host bootstrap
in the frame builds one line of text and posts it as a Dashboard card reply:

```text
[A2UI] queue / retry_item: {"itemId":"it_123"}
```

- The text is the section's declared name, the event name and the resolved `context`, as
  compact JSON. A `userMessage` on the event, when present, is shown to the
  reader in the section; it is not what the Bot receives.
- It goes through `kirocrew-dashboard:send` when the page opts in, and
  `kirocrew-dashboard:act` otherwise. Every rule in `card_send.py` applies: the
  600-character cap, the idle-thread rule, the refusal while an approval or
  question is open, the rate limit, and the `[Dashboard card] ` prefix. A refused
  send falls back to the chat box, as today.
- A reply over 600 characters is not sent and the section says so. It is not
  cut, because a cut JSON context is a different request.
- A reply carries no approval authority. It is a chat turn with a prefix, like
  every Dashboard card reply. It cannot answer a tool approval, a permission or a
  question card.

Inputs (TextField, CheckBox, ChoicePicker, Slider, DateTimeInput) update the
surface's local data model only. Nothing is written back to the field, and a
reload loses an unsent edit. Persisting a draft is an open question.

### 4. Who may write a surface

Nothing new. A section's components field is an agentic field, so only the
owning Bot writes it, through `dashboard_write` and its existing gate. A section
bound to a fold or to `custom.latest` is fed by the gateway or by a script cron
bound to that Bot, which can already write those records. A worker cannot write a
section; it reports through `work_report`, which may feed a fold a section draws.

`dashboard_write` gains one check for a field the model marks as A2UI
components: the value is an array of objects, each with a string `id` and a
`component` name from the basic catalog, ids are unique, and exactly one has id
`root`. Full schema validation stays in the renderer, which reports an invalid
surface in the section itself. The save-time offline run (section 5) draws the
section, so an invalid surface fails the save while the Bot is present.

### 5. Delivering the renderer without the network

The Dashboard tab refuses every script source except one exact path on the
dashboard's own origin: `cspFor` always allows
`${scriptOrigin}${TAILWIND_RUNTIME_PATH}`, with or without `offlineScripts`. The
dashboard serves two runtimes this way, both defined in
`website/src/lib/vendorPaths.ts`: `TAILWIND_RUNTIME_PATH` and
`MERMAID_RUNTIME_PATH` (the second used by the Meetings app's frame). Each is copied
at build time from a tracked npm dependency, not a committed file
(the `servePath` / `src` pairs in `website/vite.config.ts`), and `website/package-lock.json` pins its
version and integrity hash.

The A2UI renderer follows the same contract:

1. `@a2ui/web_core` and `@a2ui/lit` become pinned `website` dependencies. Both are
   Apache-2.0 and are added to `THIRD-PARTY-NOTICES`.
2. The build emits one bundle, the renderer plus the section bootstrap, at a fixed
   path such as `/vendor/a2ui-dashboard.js`. `vendorPaths.ts` gains the constant,
   and the dev middleware and build emit read it, as they do for the other two.
3. `cspFor` adds that one exact path to `script-src` for Dashboard documents,
   beside the Tailwind runtime's. No origin is added. The bundle must run under
   the tab's policy and, inlined, under `FRAME_CSP`: no `unsafe-eval`, no
   `wasm-unsafe-eval`, `connect-src 'none'`. `FRAME_CSP` itself is unchanged.
   Phase 0 proves that. The renderer's dependencies (`zod`, `lit`, `@preact/signals-core`) are
   the parts to check.
4. The page loads the bundle only when it declares a section, so a page without
   one is byte-identical to today.
5. The save-time check and `dashboard_snapshot` run the page offline. They inline
   the same built file from disk, the way `publish_sync.py` already inlines the
   Tailwind runtime (`_TAILWIND_RUNTIME_FILE` in `src/kiro_crew/publish_sync.py`).

esm.sh, as in the #47728 sample, is ruled out. It is a third-party script origin,
which is the exfiltration channel `offlineScripts` closed, and it fails offline.

### 6. Theme

The bootstrap maps the frame's theme variables (`--bg`, `--card`, `--text`,
`--accent`, `--border`, `--ok`, `--warn`, `--danger`...) onto the renderer's
`--a2ui-*` custom properties, and toggles `.a2ui-dark` / `.a2ui-light` from the
body's `data-mode` attribute. The #47728 sample's `applyTheme` toggles the same
two classes from the MCP host's theme; the variable mapping and the `data-mode`
source are new here, and Phase 0 confirms the property names against the pinned
`@a2ui/lit`. A Bot cannot style a section beyond what the page's
own CSS does to its container.

### 7. Media

The basic catalog's Image, Video and AudioPlayer take URLs. The frame allows
`img-src data: blob:` only, so a network URL draws nothing. The section draws a
placeholder with the component's text alternative instead of a broken frame. A
`data:` image works. This matches the no-network-image rule #42676 chose for app
widgets.

## Security considerations

- **No new egress.** `connect-src 'none'`, `offlineScripts` and `FRAME_CSP` are
  unchanged. The only addition to `script-src` is one exact same-origin path,
  served from a file the build produced.
- **Supply chain.** The renderer is pinned by version and integrity hash in the
  lockfile and built from it. A bump is an ordinary reviewed PR. Nothing is
  fetched at render time.
- **No new writer.** Section content is written only through `dashboard_write` by
  the owning Bot, or by the folds and bound script crons that already feed the
  page. Agentic values are credential-scrubbed as today.
- **Components cannot run code.** The catalog is the boundary: a surface names
  components and bindings, never markup or script. Text components set text, not
  HTML.
- **The page still can.** A section sits in the same frame as the page's own
  script, which can read every field and could alter the renderer. That is no
  wider than today, because that script can already read every field and post any
  reply. A2UI makes a section safe to write; it does not make the rest of the
  page safer, and this RFC does not claim so.
- **Replies have no authority.** Every action is a Dashboard card reply under
  `card_send.py`'s rules. It is visible in the transcript with its prefix, and it
  cannot resolve an approval, a permission or a question.
- **Links.** `openUrl` goes through the link bridge and needs a user gesture.
- **Same-origin query strings.** A page can already put field values in the query
  of the Tailwind runtime's URL. CSP path matching ignores the query. That request
  reaches the owner's own gateway, not a third party. The new path has the same
  property and no more.

## Alternatives considered

- **Chat widgets only** (`<mcwidget>` with A2UI, or plain HTML). A chat widget
  renders once in one turn and scrolls away. It binds to no field, so live state
  means the agent re-sends the whole surface each time. It does not reach the
  Dashboard tab.
- **MCP Apps only, as in #47728.** This works today, but only in a chat's tool-call
  row, only for an MCP server with its Share switch on, and with the renderer
  loaded from esm.sh, which the Dashboard tab refuses. Each call is a separate
  surface with no state between turns. It stays the right path for an MCP server
  that wants to draw in chat.
- **App widgets, [#42676](https://github.com/kirodotdev/KiroCrew/pull/42676).**
  Still open, not merged, last updated 2026-11-30. It proposes `<mcwidget
  use="app:id">` with a render-once `widget.render`, a 16 KB payload, and no
  actions in its Phase 1. It is a chat surface, so it does not reach the Dashboard
  tab, and render-once does not carry `updateDataModel`. The two do not conflict.
  If it lands, an `a2ui` app widget for chat could reuse the bundle this RFC
  vendors.
- **Keep hand-written page HTML.** It works and needs no change. It keeps
  problems 1 and 2.
- **A host-native renderer outside the frame** (`@a2ui/react` in the dashboard
  bundle). It would draw agent-chosen component trees in the dashboard's own DOM,
  outside the sandbox. That moves a trust boundary for no gain the frame cannot
  give, and it is a renderer in the core, against tenet 8 in `TENETS.md`.
- **The renderer supplied by an app.** Tenet 8 prefers it, but no app seam exists
  for a Dashboard frame's scripts, and an app-served script would need its own
  origin in `script-src`: the channel `offlineScripts` closed. See open
  question 1.

## Migration plan

Each phase is one PR and can be abandoned on its own.

### Phase 0: probe (no product change)

A throwaway page, run through the real Dashboard frame on a scratch gateway, with
the renderer bundle built from the pinned packages and served from a `/vendor/`
path.

Exit criteria, recorded in this document:
- the bundle draws a basic-catalog surface in the tab (`cspFor` with
  `offlineScripts: true`) and, inlined, in the save-time offline run under
  `FRAME_CSP`, with zero CSP violations in either console;
- the bundle's size after minification and compression;
- how many typical components fit in 8 KiB;
- whether `zod` or any other dependency attempts `eval` or `new Function`, and
  what it does when refused.

A failed first criterion stops the RFC.

### Phase 1: read-only sections

The vendored bundle, the `cspFor` path, the section declaration, the components
check in `dashboard_write`, field-driven `updateComponents` and `updateDataModel`,
the theme map, the media placeholder, the offline-run inlining, and a section in
the dashboard skill. Actions are drawn but do nothing.

Exit criteria:
- a page with no section composes to the same bytes as before;
- a section bound to a fold redraws on a push with no Bot turn;
- an invalid components value is refused by `dashboard_write` with a named cause,
  and a schema-invalid one fails the save-time check;
- a test pins the Dashboard document's `connect-src 'none'`, the absence of any
  CDN origin, and the one added path.

### Phase 2: actions

Event actions become card replies (section 3), and `openUrl` uses the link bridge.

Exit criteria:
- a pressed Button produces one `[Dashboard card] [A2UI] ...` turn when card send
  is on, and fills the chat box when it is off;
- a reply over 600 characters is not sent and the section says so;
- with a question card open, the send is refused and falls back, as for any card.

### Phase 3: decided after Phase 2

Candidates, each its own RFC or amendment: a Kiro Crew catalog (PR card, work
item, approval link), persisted input drafts, and reuse of the bundle by an
`a2ui` app widget if #42676 lands.

## Backward compatibility

A page without a section is unchanged, and so is every existing field, fold and
reply. The new model marker and the `/vendor/` file are additive. Reverting
Phase 1 removes sections; a stored page that declared one then shows an empty
element, and its components field stays readable data.

## Open questions

1. **Tenet 8.** Is a vendored renderer served by the Dashboard frame acceptable
   in the core, as the Tailwind and Mermaid runtimes are, or does a maintainer
   want a frame-library seam that an app can fill? The second needs a way to serve
   app code into the frame without a new script origin.
2. **Declaration form.** Data attributes on an element (as sketched), a model
   entry the host places, or a field type of its own?
3. **One field or two.** Should the components and the data model live in one
   agentic object, at the cost of the fold binding, or stay two fields?
4. **Reply text.** Is `[A2UI] <surface> / <event>: <context>` the right shape for
   the Bot to parse, and should the dashboard skill document it?
5. **Input drafts.** Should an unsent edit survive a reload, and where would it be
   kept without giving the page a write path?
6. **Catalog.** Basic only for Phases 1 and 2. When would a Kiro Crew catalog be
   worth its review cost?
