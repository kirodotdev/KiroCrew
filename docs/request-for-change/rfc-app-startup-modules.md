---
title: App Startup Modules, app UI that runs while the dashboard is open
summary: "Phase 1 is on main from [#33832](https://github.com/kirodotdev/KiroCrew/pull/33832) (`95a459b03f4`); Phase 2 is not built: trust revocation (`dashboard/handlers/security_trusted_apps.py`) still calls `disable_app` and broadcasts no `app_state`. Maintainer sign-off PR #24058 review 6033876637. Section 4.4 amended 2026-12-24 (section 10): an embedded instance pane mounts the startup modules its own gateway admits. Before Phase 1, verified at `5128cdb12f`: installed-app code enters the dashboard document only through the dynamic imports in `importAppBundle`, which `AppHost` calls, and `SessionControlHost`; the sandboxed frames from [#26479](https://github.com/kirodotdev/KiroCrew/pull/26479) run app code only on a host trigger and cannot reach the dashboard DOM; `resolveSlotOverlays` refuses host overlays to non-builtin apps; `UIConfig.from_dict` keeps no `ui` key beyond `entry`, `pages`, `overlays`, `sidebar` and `loading`; and the gateway broadcasts `app_state` on enable/disable (`_announce_app_state` in `src/kiro_crew/apps/routes_enable.py`, handled by the `'app_state'` case in `website/src/hooks/useWebSocket.ts`) and `app_reload` on install/update/dev-mode, but trust revocation reaches `disable_app` directly and broadcasts nothing. Adds an optional `ui.startup` component that a host in `App` mounts on every dashboard route for builtin apps and for third-party apps whose `app.json` passes a browser-only key allowlist, once the owner approves the entry, with owner-only approval kept outside the app's folder, admission recomputed on every `/api/apps` read, none mounted on a `?safe=1` load, and reuses the existing `app_state` broadcast (wiring trust revocation to emit it) so every open tab unmounts it on disable, uninstall, update or trust revocation, in two phases. Explains why the contribution-points frame model cannot carry it."
status: partial
author: presidentarrow
created: 2026-10-25
last-audited: 2026-11-10
audited-at: ed80c1d0f2
doc-pr:
implementation-prs: [33832]
tracking-issues: [24057]
supersedes: []
superseded-by: []
---
# RFC: App Startup Modules, app UI that runs while the dashboard is open

- Status: partial. Accepted (maintainer sign-off, PR #24058 review 6033876637). Phase 1 is on
  main from PR #33832 (`95a459b03f4`). Phase 2 is not built: the trust-revocation path in
  `dashboard/handlers/security_trusted_apps.py` calls `disable_app` and broadcasts no `app_state`.
- Amended 2026-12-24 in section 4.4, with a matching item in section 7: an embedded
  instance pane mounts the startup modules its own gateway admits. That is not on main yet;
  [#56239](https://github.com/kirodotdev/KiroCrew/pull/56239) builds it. Section 10 records
  what changed and why. Nothing else in the design changed.
- Author: presidentarrow
- Created: 2026-10-25
- Related: `rfc-app-session-controls.md` (a manifest field that landed with its reader),
  `rfc-federated-app-platform.md` (the app UI loading path this rides),
  `rfc-app-contribution-points.md` (the sandboxed frame model, which section 4.6 weighs),
  `rfc-everything-is-an-app.md` (it gates third-party replacement of host surfaces on
  sandboxing, which section 7 weighs), `rfc-app-sandbox-isolation.md`,
  `docs/app-kit/manifest-reference.md` (the manifest contract this extends)

## Summary

Add an optional `ui.startup` entry to the app manifest: a module whose default export is a
React component that renders nothing. The dashboard mounts it on every load, on every
route, for each enabled app whose startup entry the owner has approved, and unmounts it in
every open tab when the app is disabled, uninstalled, updated or loses trust. A
third-party app qualifies only if all of its code runs in the browser. Today an installed
app's code runs in the dashboard's page only while one of its surfaces is open, and the
sandboxed frames that contribution points use cannot change the page around them, so an
app that changes the whole dashboard has to be reopened after every reload.

## 1. Problem

An enabled app that adds something to the whole dashboard, such as a companion that
replaces a resting pointer, a keyboard layer or an ambient status indicator, should be
present whenever the dashboard is open and gone once the app is disabled.

What happens instead, verified on main `ed80c1d0f2` (2026-11-10):

- Installed-app code enters the dashboard's own document through two dynamic imports
  only: the one in `importAppBundle` (`website/src/components/appBundleImport.ts`), which
  `AppHost` (`website/src/components/AppHost.tsx`) calls to render an app page or
  side-panel tab, and the one in `SessionControlHost`
  (`website/src/components/SessionControlHost.tsx`), which renders an open composer
  popover. No other non-test `import(/* @vite-ignore */ ...)` exists in `website/src`, and
  `resolveSlotOverlays` (`website/src/apps/overlaySlots.ts`) refuses host overlay slots to
  non-builtin apps.
- App code can also run in a sandboxed frame since
  [#26479](https://github.com/kirodotdev/KiroCrew/pull/26479). `App` mounts
  `LinkPreviewLayer` on every load, and a hover on a claimed link creates a frame with
  `sandbox="allow-scripts"` and an opaque origin (`FRAME_SANDBOX` in
  `website/src/appFrame/sandboxFrame.ts`), whose document the gateway serves
  (`src/kiro_crew/apps/app_frame.py`) and which imports the app's entry. That code
  starts only on the host's trigger and cannot reach the dashboard's DOM, so it cannot
  change the page around it (section 4.6).
- So dashboard-wide behaviour starts when the user opens the app's page and ends at the
  next reload. A prototype idle-pointer companion has to ask its user to reopen its page
  after every reload; a keyboard layer or a status indicator has the same shape.
- Disabling the app does not fully stop that code. `AppHost` swaps a disabled app's page
  for `AppDisabled`, and React runs the page's effect cleanups, but anything created
  outside React effects, for example at module evaluation, stays until the tab reloads.
- Other tabs hear about the change late. The shell refreshes its app list on a local
  `mc:apps-changed` event (its listener is in `website/src/shell/appShell.tsx`), which
  only the acting tab dispatches (for example `announceAppsChanged` in
  `website/src/pages/apps/useAppsData.ts`), on a WebSocket reconnect, and, since
  [#29246](https://github.com/kirodotdev/KiroCrew/pull/29246), when the tab regains focus
  or becomes visible. A tab that stays visible without focus, such as a second window
  beside the one where the user disabled the app, keeps the old list until the user
  returns to it. The gateway does broadcast app lifecycle: enable and disable send an
  `app_state` frame (`_announce_app_state` -> `broadcast("app_state", ...)` in
  `src/kiro_crew/apps/routes_enable.py`, on enable and on disable,
  handled by the `'app_state'` case in `website/src/hooks/useWebSocket.ts`), and install
  and update send `app_reload` (the `app_reload` broadcast in
  `src/kiro_crew/apps/routes_lifecycle.py`), as the
  dev-mode file watcher also does (`src/kiro_crew/apps/dev_mode.py`). The gap this builds
  on is narrower: trust revocation reaches `disable_app` directly (a pure metadata write)
  without the route that broadcasts, so it tells no other tab.
- An update needs a reload, because importing the same module URL again returns the copy
  the browser already holds.

The closest workaround is a contributed side-panel tab. Open app tabs are restored after
a reload (`useAllAppTabs` in `website/src/hooks/usePanelTabs.ts`) and keep the side panel
mounted (`shouldMountSidePanel` in `website/src/pages/chat/sidePanelMount.ts`), so the
tab's entry runs again. It does so only on the chat page, and only after the user has
opened the tab and left it open.

## 2. Goals

1. An enabled builtin app, or a third-party app whose code all runs in the browser, can
   mount one declared component on every dashboard load, on every route, without the user
   opening anything.
2. The component unmounts in every open tab, without a reload, when the gateway
   disables, uninstalls or updates its app or stops trusting it. Code that outlives the
   unmount stops at a reload the tab prompts for.
3. It runs only after the owner approves that app's startup entry, approval is asked
   again when the app's version changes or its startup entry is added or changed, and a
   safe reload starts none.

## 3. Non-goals

- New data reach. The component receives the same SDK context as the app's pages.
- Isolating app UI code. Page code already runs in the dashboard's origin; this RFC
  changes when it runs, not what it can reach.
- Ordering between apps' startup components.
- Changes to builtin overlays or host slots.

## 4. Design

### 4.1 Manifest

```json
"ui": {
  "entry": "page.mjs",
  "startup": "startup.mjs",
  "pages": [{ "route": "/apps/pointer-pal", "label": "Pointer Pal" }]
}
```

This RFC spells the field `ui.startup`. The rule "a contribution is data, never code"
in `docs/app-kit/manifest-reference.md` covers the command launcher, not every
contribution: `contributes.panelTabs[].entry` and `contributes.sessionControls[].entryPoint`
already name ESM modules the dashboard runs in its own origin. So the field could equally
be a `contributes` point; section 4.6 weighs the two and open question 5 asks maintainers
to pick. Either way it is a path under the app's `ui/` directory, served by the same
static route as `ui.entry`. It gets
the containment check `ui.entry` gets (`validate` in `src/kiro_crew/apps/manifest.py`)
plus a new `.mjs` or `.js` check, since that route also serves `.css` and `.json`. Unlike
`backend.hooks.on_startup`, it runs in the browser, not in the gateway.

### 4.2 Module contract

```js
// ui/startup.mjs
import { useEffect } from 'react'

export default function PointerPal() {
  useEffect(() => {
    const onKey = event => { /* ... */ }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  return null
}
```

The host renders the default export inside the same `AppApiProvider`, error boundary and
`Suspense` that `AppHost` wraps around a page, so the component uses the existing hooks
(`useAppApi`, `useAppEvents`) and cleans up through its effects. Work done at module
evaluation cannot be undone, so it belongs in an effect. One instance runs per tab, and
StrictMode mounts it twice in development, as it does every page.

### 4.3 Admission and approval

`/api/apps` reports each app's startup state, computed on every read rather than stored at
enable time, so a later trust or governance change applies on the next load:

- `admitted`: the app is enabled, passes the current execution and governance checks,
  meets the eligibility rule below, and the owner approved its `ui.startup` at its current
  version.
- `needs-approval`: the entry is new, or the entry or the app's version changed since the
  owner last approved it.
- `denied`, with the reason.

The per-read execution check is `third_party_ceiling_closed`
(`src/kiro_crew/apps/execution.py`), which takes a name only and writes no audit row. Its
docstring gives both reasons: a path resolved at re-check time comes from files the app
can write, and an `allowed` row per app per read would bury the decisions the audit trail
exists to show. Builtin status is decided once on the vetted path, as
`AppProcess.admitted_builtin` is, and an audit row is written through
`app_execution_denied` when an app's startup state changes.

A third-party app is eligible only when all of its code runs in the browser. The check is
an allowlist over the raw `app.json`, not over the parsed manifest, because
`AppManifest.from_dict` (`src/kiro_crew/apps/manifest.py`) keeps only the keys it knows
and does not read `openCommand` at all. An app is eligible when:

- every top-level key is one of `name`, `version`, `displayName`, `description`,
  `author`, `license`, `tags`, `links`, `iconPath`, `jobFamilies`, `minKiroCrewVersion`,
  `platform`, `permissions`, `notifications`, `config_keys`, `credentialMasks`, `l10n`,
  `repo`, `iconPathDark`, `icon`, `screenshots`, `screenshotsDark`, `heroImage`,
  `heroImageDark`, `heroImageDetail`, `heroImageDetailDark`, `highlights`, `useCases`,
  `configuration`, `ui`, `desktop`, `contributes`, `signature` and `signer`. The
  store-page keys are text, a glyph name and image paths the registry copies into its
  listing (`src/kiro_crew/apps/registry_pipeline/manifests.py`),
  `credentialMasks` only names files the sandbox hides, and `desktop` asks the desktop
  shell for windows it creates itself and fills from a host route that mounts the app's
  module the way `AppHost` mounts a panel tab (`src/kiro_crew/apps/desktop_manifest.py`);
- every `contributes` key is one of `commands`, `sessionControls`, `panelTabs`,
  `linkPreviews`, `messageActions`, `linkOpen`, `composerActions` and
  `selectionActions`, which `Contributes.from_dict`
  (`src/kiro_crew/apps/manifest_contributes.py`) reads as browser UI;
- `ui.overlays` is empty, as `resolveSlotOverlays` already requires; and
- the installed record is not self-managed (`resources: "app"`,
  `src/kiro_crew/apps/manager_external.py`).

So `backend` and its `hooks`, `setup`, `crons`, `agents`, `skills`, `sops`, `mcpServers`,
`dependencies`, `openCommand`, `agentTools`, `publishProvider` and
`contributes.fileMenuItems` (the last three name an app route the host calls) each deny,
and so does any key added after this list. `backend.hooks` run inside the gateway
with its full privileges (`load_app_module` in `src/kiro_crew/apps/module_loader.py`), and
this RFC does not rely on every process launch path being confined, so the rule admits no
process at all. A new key joins the list only in a change that says why it starts no
process. Open question 1 records when the rule may widen. An ineligible app is reported
`denied`, naming the first key that denied it, before any approval is asked.

Approval is the owner's consent to running on every load, not a review of the code. It is
keyed to the app's name, its version and its `ui.startup` path, so an install that adds
the entry and an update that changes the version or the entry hold it back until the
owner approves. Page code also runs an update's new code without a new consent.
Startup approval is asked again because a startup module runs that code on the next
load, without the click that opens a page. Only the owner can approve
(`require_owner_dashboard_request`, as for `app_enable`), under its own audit operation.
The record cannot live in the app's own folder, which code the app runs can write,
`app.json` included. It is `member-records/app-startup/<app>.json`, beside the owner's
other decisions about the app, the approved permission set and the disable
(`src/kiro_crew/apps/protected_app_state.py`). The OS sandbox masks `member-records/` in
every mode, and an uninstall snapshots, forgets and on failure restores the record with
the others. The mask binds only processes a sandbox confines, and code the gateway runs
unconfined can write the record like any other file; an eligible third-party app runs no
such code.

If open question 3 keeps approval in the dashboard, the approve action goes on the app's
detail page, beside a line such as "Runs its own code in every dashboard tab, from the
moment the dashboard opens". The trust dialog cannot carry this line: `capabilities()` in
`website/src/components/appstore/TrustAppModal.tsx` is a fixed list, and the dialog opens
only when an enable is refused, so an app trusted earlier would never show it. Builtin
apps need no approval and stay subject to governance; dev-mode apps count as third-party.

### 4.4 Host

`App` (`website/src/App.tsx`) renders a `StartupModules` component in its main dashboard
layout. `main.tsx` mounts `App` on every route except `/worlds-popout`, inside the router
and behind `KiroPrerequisiteGate` (through `DashboardBootstrap` in
`website/src/components/DashboardBootstrap.tsx`), so startup components run on every dashboard route and
never before the dashboard's prerequisites pass. The host renders nothing in the pop-out
and embed frames `App` also serves, or in a non-owner session, such as one a Telegram,
Teams or Webex allowlist link opens
(`src/kiro_crew/dashboard/websocket_hub.py`). It reads the installed-app list through
`useInstalledApps` (`website/src/hooks/panelTabRegistry.ts`) and renders one component per
admitted app, keyed by name and version:

- When an app becomes admitted, the host imports `/apps/<name>/ui/<startup>` through
  `withBase` and mounts its component.
- When it stops being admitted, the host unmounts it, which runs its cleanups. Code that
  does not clean up in an effect, such as work done at module evaluation or a listener it
  never removes, stops only when the tab reloads. So a tab that imported the module of an
  app that was uninstalled, lost trust or was denied prompts for a reload, as it does for
  a version change.
- When its version changes, the app needs approval again, so the host unmounts it and
  shows that the new version starts once the owner approves it and the tab reloads.
  Importing the same URL returns the cached module, and versioning the entry URL
  alone would still resolve its relative imports to cached modules.
- A failed import or a render error is caught by that app's boundary, logged with the
  app's name, and shown on its app page beside the startup state. Other apps and the
  shell keep running.
- A dev-mode `app_reload` for the app reloads the tab, as `AppHost` does on
  `mc:app-reload`.
- A safe reload mounts no startup component. `?safe=1` already exists
  (`captureSafeReload` in `website/src/lib/safeReload.ts`), and the desktop app adds it
  after a renderer crash or hang.
- An embedded instance pane (`isEmbeddedPane`) mounts what its own gateway admits, as a
  top-level tab of that crew does. The pane is that crew's full dashboard in a
  cross-origin frame, signed in as that crew's owner, so the owner's approval there is
  the same decision a tab of that crew honours. The pane mounts only once the framing
  dashboard's `mc-host-model` carries `paneStartup: true`. A framing dashboard sends that
  field only if it also passes `safe=1` into every pane URL it builds on a `?safe=1` load
  (`website/src/utils/instancePaneRelayUrl.ts`), so its recovery reload does not import a
  module that froze a pane a second time. Under an older framing dashboard a pane mounts
  nothing. The framing dashboard's own startup modules never enter a pane.

### 4.5 Every tab hears about changes

The gateway already tells every tab when an installed app's enabled state changes: enable
and disable broadcast the `app_state` frame (`_announce_app_state` ->
`broadcast("app_state", ...)` in `src/kiro_crew/apps/routes_enable.py`), and install
and update broadcast `app_reload` (the `app_reload` broadcast in `src/kiro_crew/apps/routes_lifecycle.py`). This
feature reuses `app_state` rather than adding a frame type: the `'app_state'` case in `website/src/hooks/useWebSocket.ts`
already handles it in every tab by firing `mc:apps-changed`, so each tab refetches the
list and renders from the newest response, and React runs a removed component's cleanups
before a replacement's effects. The one path that changes an app's state without that
broadcast is trust revocation, whose handlers call `disable_app` directly
(`api_trusted_app_revoke` and `_stop_apps_running_on_blanket_trust` in
`src/kiro_crew/dashboard/handlers/security_trusted_apps.py`), a pure metadata write that
does not run the route's broadcast; Phase 2 is only to make that path emit the existing
`app_state` frame too. The per-socket gate, `_ws_client_allowed` in
`src/kiro_crew/dashboard/websocket_hub.py`, denies by default and passes a dashboard
socket every frame except two kinds: the per-member event log's (`MEMBER_LOG_EVENTS` in
`src/kiro_crew/dashboard/ws_event_scope.py`), which reach only the owner's socket, and an
app's own output (`app_origin_frame` there), which a relayed teammate's socket never
receives. `app_state` is neither, so every dashboard tab receives it. The focus and
visibility re-read does not make the broadcast redundant: a tab that stays visible without
focus fires neither event, and Goal 2 asks for the unmount without the user returning to
that tab.

So `kirocrew app disable <name>` unmounts the component in every open tab when the CLI
reaches the running gateway. A change the gateway does not make applies at each tab's next
`/api/apps` read, on load, on reconnect, or when the tab regains focus or becomes visible
(the re-read #29246 added to `website/src/shell/appShell.tsx`): an edit to `agent.apps_trusted` or
`agent.apps_allow_third_party` in the config file, a setting `_revoke_if_ceiling_closed`
in `src/kiro_crew/apps/backend_runtime/supervision.py` notes has writers besides the
dashboard, or an app rewriting its own `app.json`. A disable written only to disk
(`_print_file_only_app_result` in `src/kiro_crew/cli_commands_app.py`) takes effect at the
next gateway start.

### 4.6 Relation to contribution points

[#26859](https://github.com/kirodotdev/KiroCrew/pull/26859) merged
`rfc-app-contribution-points.md`, which runs the UI for a contribution point in the
sandboxed frame #26479 shipped. Its section 2.1 keeps three trust zones apart: the frame,
the app backend, and in-process pages (`ui.pages`, `panelTabs`, `sessionControls`), which
"share the dashboard origin". A startup component belongs in the third zone, because the
case that motivates it cannot be built in a frame:

- A replaced pointer is the page's own `cursor` style, resolved on the element under the
  pointer. A frame sets the cursor only over its own box, and its opaque origin cannot
  style the dashboard's elements.
- Following a resting pointer across the page needs the page's pointer events. That RFC's
  section 5 refuses raw mouse, keyboard and scroll streams to a frame, for the reason it
  gives there: such a stream is a keylogger.
- An overlay-mode frame is clipped to the regions the app reports. It receives the
  pointer only inside those regions, and there the dashboard loses it.
- Choosing which pointers to replace ("only the arrow", "all but the text cursor") reads
  the computed cursor of the element under the pointer, and section 5 also refuses DOM
  access, including the hovered element.

This RFC does not ask to relax any of those limits. It adds one more in-process entry,
admitted and approved more strictly than a panel tab (section 4.3).

The field could still be declared as a `contributes` point. `panelTabs` and
`sessionControls` are `contributes` points whose entries run in-process, so the precedent
exists, and that RFC's section 9 checklist mostly applies: the trigger is a dashboard load
the host controls; the data given is the SDK context an app page already has, and nothing
else; the grant is the startup approval in section 4.3; the dataclass goes in
`manifest_contributes.py`; and the docs go in the manifest reference and the
app-kit-platform spec. Its items 5 and 6, a protocol feature and host-owned effects, are
frame rules and do not apply. The shape would be one entry per app:

```json
"contributes": { "startup": { "entry": "startup.mjs" } }
```

Compatibility is the same either way. `Contributes.from_dict` reads only the point names
it knows, so a gateway without Phase 1 drops the field, and `signing_payload` covers
`contributes.to_dict()`, so the signed-manifest refusal in section 6 applies unchanged.
The `ui` spelling keeps all of an app's own-origin entry modules in one section; the
`contributes` spelling keeps every host-mounted entry in the section reviewers already
audit for code. This RFC keeps `ui.startup` and open question 5 asks maintainers to
choose; either answer changes only section 4.1 and the manifest reference.

## 5. Migration plan

**Phase 1: the field, admission, approval, host and safe reload together.** `UIConfig`
carries `startup`, validation covers it, `/api/apps` reports the startup state, the app
page shows that state and any startup error, and `StartupModules` mounts admitted
components. Exit criteria: an approved `ui.startup` mounts once per tab on every dashboard
route and not on `/worlds-popout`, in a pop-out or embed frame, or in a non-owner session;
an unapproved one does not mount, and a non-owner session cannot approve it; an update
that changes the app's version or its `ui.startup` stops it until approved again;
disabling the app in the same tab unmounts it; a component that throws leaves the shell
rendering and its error on the app page; a load with `?safe=1` mounts none; a third-party
app that declares a process, `backend.hooks`, an agent, an MCP server or a skill, or is
self-managed, or carries a top-level or `contributes` key outside section 4.3's
allowlist, is reported `denied` and never mounts. Phase 1 ships section 4.3's rule unless
the answer to open question 1 changes it, and Phase 1 builds the approve action only once
open question 3 says where approval is taken.

**Phase 2: cross-tab changes.** Enable and disable already broadcast `app_state`
(`_announce_app_state` in `src/kiro_crew/apps/routes_enable.py`); Phase 2 makes the trust-revocation path emit
the same frame, since it calls `disable_app` directly without the route that broadcasts.
Exit criteria: in
a pod, disabling an app or revoking its trust in one tab unmounts its component in a
second tab without a reload, and revoking trust prompts that second tab to reload.

Phase 2 depends only on Phase 1, and the two ship in the same release, so every release
that mounts startup components also unmounts them in every open tab when another tab
disables the app or revokes its trust, as Goal 2 requires. Open question 2 blocks neither
phase. Rolling back Phase 1 removes the host and the startup state; manifests that declare
the field keep working as page-only apps, as they do on gateways that predate it.

## 6. Backward compatibility

The field is optional and additive. A gateway without Phase 1 drops it, because
`UIConfig.from_dict` in `src/kiro_crew/apps/manifest_sections.py` keeps only `entry`,
`pages`, `overlays`, `sidebar` and `loading`, so the app installs and works as a page-only
app. The exception is a signed manifest on a gateway that requires signatures:
`signing_payload` in `src/kiro_crew/apps/manifest.py` covers `ui.to_dict()`, which on that
gateway drops `startup`, so the signature no longer matches and `app_admission_denied` in
`src/kiro_crew/apps/admission.py` refuses the app as unsigned or invalid.
`install_from_registry` in `src/kiro_crew/apps/registry_pipeline/install.py` runs that
admission before it checks `minKiroCrewVersion`, so an install or update from the registry
gets the signature refusal whatever version the manifest declares. An install or update
from a local path checks the version first, in `_validate_source_path`
(`src/kiro_crew/apps/manager_tree.py`). An app that depends on startup behaviour sets
`minKiroCrewVersion` to the release that ships Phase 1, so a gateway without Phase 1 that
reaches the version check refuses it with a version message instead of installing it as a
page-only app.

## 7. Security considerations

- **Reach over time.** A startup component is page code, in the same origin and with the
  same SDK scope, that now runs on every load without a click. A malicious or broken app
  therefore reaches every session sooner. Owner-only approval, admission recomputed on
  every read and the safe reload answer a broken app and let the owner withdraw a
  malicious one.
- **Self-approval.** Section 4.3 admits only third-party apps whose code all runs in the
  browser, so an eligible app has no background code that could write its own approval
  record. Approval is consent, not a boundary against the app's page code: once its page
  is open, that code shares the dashboard's origin and can call the approve route as the
  owner, since dashboard routes cannot tell an app's page from the operator (the dev-mode
  toggle in `src/kiro_crew/apps/dev_mode.py` notes the same). The boundary against such an
  app is trust.
- **Host UI.** A startup component can change host UI that `resolveSlotOverlays` withholds
  from non-builtin apps; `website/src/apps/overlayRegistry.ts` says a host slot is not "a
  licence to displace arbitrary host UI", and `rfc-everything-is-an-app.md` blocks
  third-party replacement of a core surface on `rfc-app-sandbox-isolation.md` Phases 1 to
  3. Page code can already do the same while its page is open; a startup component makes
  it last. This RFC proposes accepting that for approved third-party apps whose code all
  runs in the browser, since a trusted app's page code already runs in the dashboard's
  origin whenever its page is open. Open question 1 asks whether to widen that rule.
- **The static route.** No new exposure. `handle_app_ui_file` in
  `src/kiro_crew/apps/routes_static.py` already serves any allowed file under an app's
  `ui/` without authentication or an enabled check. Admission decides what the dashboard
  runs, not what the route serves.
- **The main thread.** Boundaries catch thrown errors, not a hang. A component that
  freezes its tab never handles `app_state`; the way out is a safe reload, then
  disabling the app.
- **Instance panes.** A pane runs the remote crew's admitted modules inside the framing
  page, in the pane's frame. A direct pane loads from the loopback forward port, another
  origin than the framing dashboard, and a relayed pane is an opaque-origin sandbox, so
  the module cannot read the framing dashboard's DOM, storage or token. The pane frame
  delegates `microphone`, `fullscreen`, `clipboard-write` and `display-capture`
  (`PANE_FRAME_ALLOW` in `website/src/components/InstancesViewport.tsx`). The same app's
  page code already gets them once the operator opens it in a pane; a startup module gets
  them on every pane load without that click. The pane relay forwards only the routes
  listed in `src/kiro_crew/dashboard/instance_pane_allow_data.py`, which has no
  `/apps/<name>/api/` route, so a startup module that calls its own backend fails in a
  relayed pane, as its page does there.

## 8. Alternatives considered

- **Persisted side-panel tabs.** Available today, but limited to the chat page and
  dependent on a tab the user opened and left open.
- **Theme packs.** They load at start, but their overlays run in sandboxed iframes
  (`sandbox="allow-scripts"` in `website/src/components/ThemeExperienceLayer.tsx`) that
  cannot reach the dashboard's DOM, and a pack is not an app.
- **A frame-backed contribution point.** It isolates the app from the dashboard's
  session, which is its purpose, and so cannot change the page's pointer, read its pointer
  events or see the element under the pointer (section 4.6).
- **A host idle-pointer state**, an attribute such as `data-pointer-idle` that theme CSS
  can target. It runs no third-party code and is worth doing for cursor themes, but it
  serves one case and not a keyboard layer or a status indicator.
- **A named export on `ui.entry`.** It needs no new field, but the host would import every
  enabled app's full page bundle on every load.
- **A `start(app)` function that returns a stop function.** It needs a non-hook form of
  the SDK and its own error and teardown handling, which `AppHost`'s component path
  already provides.
- **Keep-alive pages.** Keeping a page mounted after navigating away does not survive a
  reload.

## 9. Open questions

1. Is section 4.3's allowlist the Phase 1 rule? Decided yes (maintainer sign-off, PR
   #24058 review 6033876637): builtin apps,
   plus third-party apps whose `app.json` carries only the listed keys. It proposes two
   later steps, each a change to this document. The rule widens to apps whose every
   process runs in the OS sandbox only after `rfc-app-sandbox-isolation.md` Phase 3 lands
   and a test enumerates every process launch path and shows each confined. It does not
   widen to every trusted app while code the gateway runs unconfined can write the
   approval record. Owner:
   maintainers.
2. Should an update restart the component in place? That needs versioned URLs for every
   file a module imports, not only its entry. Owner: app-kit maintainers.
3. Should approval be taken where an app's page code cannot reach it, such as the CLI or
   the desktop app, and should it also cover `ui.entry`, whose code already runs in the
   page? Owner: security reviewers.
4. Approval keyed to the version does not see startup code that changes while the version
   stays the same, as a dev-mode app's code does. Should approval follow the code itself?
   That needs a hash over every file the module imports, not only its entry, for the
   reason open question 2 gives. Owner: maintainers.
5. Should the field be `ui.startup` or `contributes.startup`? Section 4.6 weighs the two;
   the answer changes only section 4.1 and the manifest reference. Owner: app-kit
   maintainers.

## 10. Amendments

- 2026-12-24: section 4.4 amended to let an embedded instance pane mount startup modules,
  with a matching "Instance panes" item in section 7. Proposed by @presidentarrow, this
  RFC's author. It takes effect with a maintainer's approving review of the pull request
  that adds this entry. Why it changes: section 4.4 skipped panes as a conservative
  default, and no review thread or entry in `docs/decisions/` gives a reason. A pane is
  the remote crew's own dashboard signed in as its owner, so the skip made an app that
  owner approved run in a top-level tab of that crew and do nothing in a pane of it
  ([#56238](https://github.com/kirodotdev/KiroCrew/issues/56238)). New consequence: a
  pane mounts what its own gateway admits, only under a framing dashboard that advertises
  `paneStartup` and carries `safe=1` into its pane URLs. The code is
  [#56239](https://github.com/kirodotdev/KiroCrew/pull/56239).
