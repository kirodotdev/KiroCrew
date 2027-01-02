---
title: "Standalone app windows: launch an app from its own OS icon, without the dashboard"
summary: "Nothing built; it changes no code. Verified at `622496b5f7`: the app pop-out ([#22926](https://github.com/kirodotdev/KiroCrew/pull/22926)) renders only the app under `/popout/app/<route>`, but every page links the one dashboard manifest (`website/index.html`, `website/public/manifest.json`); the desktop window host ([#32654](https://github.com/kirodotdev/KiroCrew/pull/32654), `website/electron/app-window-host.js`) opens only the overlay, panel and background windows an app declares; and `resolveDeepLink` has no form that opens an app (`apps/detail/<name>` opens its store page). Proposes a generated manifest per app with an Install as app control, a status area in the pop-out window, and a host-owned desktop window for any app's page with OS shortcuts and a `kirocrew://apps/open/<name>` link that opens an app's page only for an app the user made a shortcut for (the concern raised on [#50122](https://github.com/kirodotdev/KiroCrew/issues/50122))."
status: draft
author: aravindpvreddy24
created: 2026-11-02
last-audited: 2026-12-15
audited-at: 622496b5f7
doc-pr:
implementation-prs: []
tracking-issues: []
supersedes: []
superseded-by: []
---

# RFC: Standalone app windows

- Status: draft. Nothing in this document is built. It builds on the app pop-out
  window ([#22926](https://github.com/kirodotdev/KiroCrew/pull/22926)) and the
  desktop window host ([#32654](https://github.com/kirodotdev/KiroCrew/pull/32654)).
- Author: aravindpvreddy24
- Created: 2026-11-02. Revised 2026-12-15 against main `622496b5f7`.
- Related: `rfc-everything-is-an-app.md` (apps as the unit of features),
  `rfc-local-notification-bus.md` (approval notifications),
  `docs/app-kit/manifest-reference.md` (the `iconPath` field and the `desktop`
  block this reuses).

## Summary

Today a user reaches an app by opening Kiro Crew and clicking the app in the
sidebar, or by popping the app out into a window that shows only the app. This
RFC lets the user launch that window directly from its own OS icon (Dock, Start
menu, taskbar, desktop shortcut), without opening the dashboard first.

Underneath, nothing about the app changes. The window is the existing pop-out
page at `/popout/app/<route>`, served by the same gateway, signed in the same way,
and running the same agents, memory and app backend. App authors change nothing.

The work has three parts:

1. **Browser install.** Each app's pop-out page gets its own web-app manifest, so
   Chrome and Edge can install it as a separate app with its own name and icon.
2. **Status in the window.** The pop-out window shows when the gateway is
   unreachable, when sign-in has expired, and when a session is waiting on the
   user.
3. **Desktop app launch.** The desktop app opens any app's pop-out page as a
   normal window through its existing window host, from a new
   `kirocrew://apps/open/<name>` link and an OS shortcut that points at it.

## Motivation

### Current state

1. **The pop-out window shows only the app.** Its path starts with
   `APP_POPOUT_PREFIX` (`website/src/utils/appPopoutRoute.ts`), the shell fixes
   `isPopout` and `appPopoutRoute` at document load (`useAppShell` in
   `website/src/shell/appShell.tsx`), and `App.tsx` mounts only `AppPopoutFrame`.
   Links that leave the app go to a main dashboard window through `forwardToMain`
   (`website/src/utils/appPopout.ts`), or to a new tab when none is open.
2. **Apps can declare desktop windows.** Since #32654, an app's `desktop` block
   declares up to five windows (`overlay`, `panel` or `background`) and global
   keyboard shortcuts. The desktop app's window host
   (`website/electron/app-window-host.js`) creates each window with fixed web
   preferences, loads `/popout/desktop/<app>/<id>` with the dashboard's credential
   chain, and mounts the window's own `entry` module. With the `gatewayChoice`
   capability, it loads the windows from a remote gateway reached over SSH or SSM.
3. **The desktop app accepts six `kirocrew://` forms** (`resolveDeepLink` in
   `website/electron/deep-link.js`). The newest app form,
   `kirocrew://apps/detail/<name>` (#26281), opens an app's App Store detail page
   inside the dashboard. It checks the name with `isAppName` and refuses every
   other `apps/` path. On [#50122](https://github.com/kirodotdev/KiroCrew/issues/50122),
   which asks for a link to an app's own page, a maintainer noted that this is
   deliberate: an app's own page is where the app's code runs, so a program
   outside Kiro Crew can only point the window at the page that describes an app.
4. **Approvals already reach the OS.** The notification bus marks
   `system.approval` as critical (`src/kiro_crew/notifications/bus.py`), and Web
   Push (#23333) can show it as an OS notification once the user allows
   notifications. Clicking it opens the dashboard.

### Problems

1. **There is one web-app manifest, and it is the dashboard's.** Every page,
   pop-outs included, links `/manifest.json` (`website/index.html`), whose
   `start_url` is the dashboard root (`website/public/manifest.json`). Installing
   from a pop-out installs the dashboard, and the icon opens the dashboard.
2. **Desktop windows do not cover this.** A declared window is opt-in per app,
   loads a separate `entry` module instead of the app's page, and is an overlay,
   a frameless always-on-top panel or a hidden page. It opens only on enable, from
   a global shortcut or from another of the app's windows. None of these is an
   ordinary app window with a launcher icon, and an app that declares nothing gets
   no window.
3. **No link opens an app.** `kirocrew://apps/detail/<name>` opens the store page,
   not the app, so an OS shortcut has nothing to point at.
4. **The pop-out window shows no status.** `AppPopoutFrame` and
   `AppPopoutTitleBar` mount no approval card, question card or connection
   banner. With no dashboard window open, an approval notification opens the
   dashboard instead of the app, and a dropped gateway or expired sign-in shows
   only as an app that stops responding.

## Goals

1. A user can install any enabled app that has a page as its own browser app, with
   the app's name and icon.
2. The desktop app can open any such app as a normal window, from an OS shortcut,
   without showing the dashboard.
3. Either window tells the user when the gateway is unreachable, when sign-in has
   expired, and when a session is waiting on them.
4. No app has to change its `app.json` or code.

## Non-goals

1. **A separate process or gateway per app.** Every window talks to the one
   gateway, and apps stay in its trust model.
2. **Full chat in the app window.** Exits to chat keep going to the dashboard.
3. **Apps with no page.** Command Bar has no page and gets no window.
4. **Replacing the `desktop` block.** Overlays, panels and shortcuts stay as they
   are. This RFC adds a host-owned window for an app's existing page.
5. **Links to a page inside an app.** The link in §3 opens an app at its start
   page only. A link that carries a route inside the app is #50122's request.

## Design

### 1. A manifest per app

The gateway serves a generated manifest for each enabled app with a page, at
`/popout/app/<route>/manifest.webmanifest`:

| Field | Value |
|---|---|
| `id`, `scope` | `./`, which resolves to `/popout/app/<route>/` |
| `start_url` | `./` |
| `name`, `short_name` | the app's display name |
| `display` | `standalone` |
| `icons` | the app's `iconPath` store icon, then its sidebar `iconUrl`, then the Kiro Crew icon |
| `theme_color`, `background_color` | the values in `/manifest.json` |

URLs are relative, so a sub-path build (`KIROCREW_BASE_PATH`) works, as #39925 did
for `/manifest.json`. The dashboard's `share_target` (#37700) is not copied: shared
content still goes to the dashboard. A disabled, unknown or page-less app returns
404. The endpoint needs the dashboard session, unlike `/manifest.json`, so it does
not tell an anonymous caller which apps are installed.

`main.tsx` already reads the pop-out route at load to set the router basename. At
the same point it points `<link rel="manifest">` at the app's manifest. If Phase 0
shows Chrome reads the link before that runs, the SPA fallback rewrites the link
in `index.html` for `/popout/app/*` instead.

The pop-out title bar gets an **Install as app** control. It calls the browser's
install prompt where one is offered, shows the browser's menu path where not, and
hides when the page already runs installed.

The installed dashboard's reopen-last-page behaviour (`restoreStandaloneLastRoute`
in `website/src/lib/standaloneLastRoute.ts`) acts only on a launch at `/` and never
records a `/popout` path, so an app's icon always opens the app.

### 2. Status in the pop-out window

The pop-out title bar gets a status area, empty in the normal case:

1. **Gateway unreachable**, from the `connected` flag the pop-out's own socket
   already keeps.
2. **Sign-in expired**, from the `authRequired` state, with a **Sign in** action.
3. **Waiting on you**, a count of pending approvals and questions. Clicking it
   opens a sheet that reuses `ApprovalCard`, with **Open in Kiro Crew** for
   anything the sheet cannot answer.

Open question 1 decides which pending items count.

### 3. Desktop app launch

The desktop window host gains one host-owned window kind for every enabled app
with a page. It needs no `desktop` declaration. It is a normal framed, resizable
window that loads the app's existing `/popout/app/<route>` page with the same
fixed web preferences and credential chain as declared windows. Because it uses
the host's gateway routing, an app on a remote gateway opens the same way the
host already loads declared windows from one.

`resolveDeepLink` accepts `kirocrew://apps/open/<name>` beside `apps/detail`,
with the same `isAppName` check and the route rebuilt from the name. It carries no
path, query or fragment, so it opens the app at its start page and nowhere else.

Any program on the computer can hand the desktop app a `kirocrew://` link, so the
link alone does not open an app's page. The desktop app keeps, per computer, the
set of apps the user made a shortcut for (below). For an app in that set, the link
opens or focuses the app's window without raising the dashboard. For any other
app, it opens `apps/detail/<name>` as today. A program outside Kiro Crew can then
open an app's page only after the user has chosen, from inside Kiro Crew, to
launch that app from outside it.

In the desktop app, the sidebar's pop-out action for each app
(`website/src/shell/nav/appRowPopoutAction.tsx`) gets **Create desktop shortcut**, which
writes a shortcut to that link: a `.desktop` file on Linux, a `.lnk` with its own
AppUserModelID on Windows, and an alias on macOS. The same click adds the app to
the set above, and **Remove desktop shortcut** takes it out again. On macOS one Electron process has
one Dock icon, so a separate Dock icon per app comes from the browser install in §1.

## Migration plan

Each phase is one PR and can ship or stop on its own.

### Phase 0: probe (no product change)

Install a hand-written per-app manifest in Chrome and Edge on macOS, Windows and
Linux, with and without the dashboard installed. Record the verdict here.

Exit criteria:
1. The verdict says whether a nested-scope app installs beside the dashboard and
   whether its icon opens the app rather than the dashboard.
2. The verdict picks the client-side or server-side manifest link.

### Phase 1: per-app manifest and Install as app

Exit criteria:
1. The endpoint returns the fields in §1 for an enabled app with a page, 404 for
   any other name, and refuses a request without a dashboard session.
2. A pop-out page links its app's manifest. Every other page still links
   `/manifest.json`.
3. In Chrome, installing from the Meetings pop-out creates an app named Meetings
   whose icon opens Meetings with no dashboard shell.

### Phase 2: status in the pop-out window

Blocked on open question 1.

Exit criteria:
1. With the gateway stopped, the window shows it within the socket's reconnect
   interval.
2. With an expired session, the window shows **Sign in**, and signing in restores
   the app without a reload.
3. An approval the window counts can be answered from the sheet, and the session
   continues.

### Phase 3: desktop app window, link and shortcut

Exit criteria:
1. `kirocrew://apps/open/<name>` opens that app's window for an enabled app the
   user made a shortcut for, opens `apps/detail/<name>` for any other valid name,
   and is refused for any other path, query or fragment.
2. With the desktop app closed, the link starts it and shows only the app window.
3. An app on a remote gateway opens from the same link.
4. **Create desktop shortcut** writes a working shortcut on each of the three OSes.

## Backward compatibility

The pop-out page, its button and its forwarding do not change. `/manifest.json`,
the dashboard install, the existing `kirocrew://` forms and the `desktop` block do
not change.

## Security considerations

1. **No new trust.** Both windows load the same page, origin, credential and app
   code as today's pop-out.
2. **The manifest endpoint needs a session**, as §1 says.
3. **The link carries no credential**, and its route is rebuilt from a checked
   name, as `apps/detail` does. It opens an app's page only for an app the user
   made a shortcut for from inside Kiro Crew (§3), so another program cannot use
   it to run an app's page the user never chose to launch that way.
4. **The desktop window runs no app code in the main process.** It uses the
   window host's fixed web preferences, as declared windows do.
5. **Approvals use the existing card and endpoints.** The sheet is a new place to
   answer one, not a new way to grant one.

## Alternatives considered

1. **Ask each app to declare a `desktop` panel.** Every app would need new work and
   a second entry module, and a panel is frameless, fixed-size and always on top,
   with no launcher icon.
2. **A separate Electron app per Kiro Crew app.** Gives each its own macOS Dock
   icon, but costs one runtime, one package and one update path per app.
3. **Only document Chrome's `--app` flag for the pop-out URL.** This works today
   with no code, but the icon is generic, the window shows no status, and it breaks
   when a tunnelled port changes.

## Open questions

1. **Which pending items does the status area count?** Only sessions the app
   started, which needs the gateway to record the launching app on the session, or
   every pending item, which never hides a stall but shows other sessions' items
   in the app's window. Phase 2 is blocked on this.
2. **Should an app be able to opt out?** An optional `ui.standalone: false` would
   hide **Install as app** and the desktop window for that app. No app is known to
   need it today.
3. **How should a browser-installed app behave when the port changes?** It is bound
   to its origin, port included, so a tunnel to a remote gateway must keep the same
   local port. The desktop path in §3 does not have this problem.
